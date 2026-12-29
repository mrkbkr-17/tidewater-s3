"""S3 change history and verify coverage: the state folder's records
(last check, drift, snoozes, activity, refresh after an apply), the bucket page's history and undo hints, missing
and damaged state files, the daily history store, and reading a bucket's settings back. Temp folders and made-up
readings only; no AWS calls."""

from __future__ import annotations

import json
import os
import stat
import threading
from datetime import datetime, timezone

import pytest
from tidewater_s3 import state as STATE
from tidewater_s3.history import HISTORY_FILE, History, totals
from tidewater_s3.state import (ACTIVITY_FILE, CHECK_FILE, DRIFT_FILE, MAX_ACTIVITY, SNOOZE_FILE, UNTIL_NEXT_CHECK,
                                State, iso, parse_iso)
from tidewater_s3.verify import describe, differences, object_lock

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc).timestamp()


def st(folder, t=NOW):
    return State(folder, clock=lambda: t)


def names(folder):
    """The folder's files, without the lock file."""
    return sorted(p.name for p in folder.iterdir() if p.name != STATE.LOCK_FILE)


def ok(name, status="ok", **extra):
    return {"bucket": name, "region": "us-east-1", "status": status, **extra}


def result(*buckets, errors=()):
    return {"buckets": list(buckets), "managed": len(buckets), "errors": list(errors)}


# ------------------------------------------------------------ a missing state folder

def test_a_missing_folder_reads_as_nothing_and_is_not_made_by_reading(tmp_path):
    s = st(tmp_path / "nope")
    assert s.last_check() is None and s.entry("a") is None and s.snoozes() == {} and not s.snoozed("x")
    assert s.activity() == [] and s.drift_since() == {} and s.stats() is None and s.stats_problem() is None
    assert s.lens() == {} and s.metrics_on() == []
    assert not (tmp_path / "nope").exists()


def test_the_first_write_makes_the_folder_owner_only(tmp_path):
    s = st(tmp_path / "a" / "b")
    s.add_activity("x")
    assert stat.S_IMODE((tmp_path / "a" / "b").stat().st_mode) == 0o700
    assert stat.S_IMODE((tmp_path / "a" / "b" / ACTIVITY_FILE).stat().st_mode) == 0o600
    assert names(tmp_path / "a" / "b") == [ACTIVITY_FILE]   # no temp file left


@pytest.mark.parametrize("name", [CHECK_FILE, SNOOZE_FILE, ACTIVITY_FILE, DRIFT_FILE, STATE.STATS_FILE,
                                  STATE.STATS_PROBLEM_FILE, STATE.LENS_FILE, STATE.METRICS_FILE])
@pytest.mark.parametrize("body", [b"{not json", b"\xff\xfe\x00garbage", b"", b"null", b"42", b'"text"'])
def test_a_damaged_file_reads_as_missing(tmp_path, name, body):
    (tmp_path / name).write_bytes(body)
    s = st(tmp_path)
    assert s.last_check() is None and s.entry("a") is None and s.snoozes() == {} and s.activity() == []
    assert s.drift_since() == {} and s.stats() is None and s.stats_problem() is None and s.lens() == {}
    assert s.metrics_on() == []


def test_a_folder_where_a_file_should_be_reads_as_missing(tmp_path):
    (tmp_path / CHECK_FILE).mkdir()
    (tmp_path / ACTIVITY_FILE).mkdir()
    s = st(tmp_path)
    assert s.last_check() is None and s.activity() == []


def test_a_damaged_activity_file_is_started_again_by_the_next_record(tmp_path):
    (tmp_path / ACTIVITY_FILE).write_bytes(b"\xff\xfe")
    s = st(tmp_path)
    s.add_activity("Made a-bucket", "ok", kind="change")
    assert [a["what"] for a in s.activity()] == ["Made a-bucket"]


# ------------------------------------------------------------ the last check

def test_save_check_keeps_the_result_and_writes_one_record(tmp_path):
    s = st(tmp_path)
    s.save_check(result(ok("a"), ok("b")), started=NOW - 300)
    last = s.last_check()
    assert last["at"] == iso(NOW) and last["error"] is None and last["result"]["managed"] == 2
    [a] = s.activity()
    assert a == {"at": iso(NOW), "what": "Check: 2 buckets, all as set up", "tone": "ok", "kind": "check",
                 "from": iso(NOW - 300)}
    assert s.entry("b")["status"] == "ok" and s.entry("c") is None


@pytest.mark.parametrize("buckets,what,tone", [
    ([], "Check: no buckets to check yet", "ok"),
    ([ok("a")], "Check: 1 bucket, as set up", "ok"),
    ([ok("a", "differs")], "Check: 1 bucket no longer matches your rules", "attention"),
    ([ok("a", "differs"), ok("b")], "Check: 1 of 2 buckets no longer matches your rules", "attention"),
    ([ok("a", "differs"), ok("b", "missing"), ok("c")], "Check: 1 of 3 buckets no longer matches your rules, 1 bucket gone", "attention"),
    ([ok("a", "unreadable"), ok("b")], "Check: 1 bucket whose tags no longer say how it was set up", "attention"),
])
def test_the_check_record_counts_buckets(tmp_path, buckets, what, tone):
    s = st(tmp_path)
    s.save_check(result(*buckets))
    assert (s.activity()[-1]["what"], s.activity()[-1]["tone"]) == (what, tone)


def test_a_check_that_could_not_read_some_buckets_is_not_called_all_as_the_recipe_says(tmp_path):
    s = st(tmp_path)
    s.save_check(result(ok("a"), errors=[{"bucket": "b", "region": "eu-west-1", "error": "AccessDenied"}]))
    a = s.activity()[-1]
    assert a["tone"] == "attention" and "as the recipe says" not in a["what"] and "could not be read" in a["what"]


def test_a_check_that_could_not_run_keeps_its_reason_and_the_old_drift(tmp_path):
    s = st(tmp_path, NOW - 86400)
    s.save_check(result(ok("a", "differs")))
    s = st(tmp_path)
    s.save_check(None, error="could not reach AWS (sign-in?)", started=NOW - 10)
    last = s.last_check()
    # The last full check's buckets stay, with that check's time.
    assert last["result"]["buckets"][0]["bucket"] == "a" and last["at"] == iso(NOW - 86400)
    assert last["error"] == "could not reach AWS (sign-in?)" and last["failed_at"] == iso(NOW)
    a = s.activity()[-1]
    assert (a["what"], a["tone"], a["details"], a["kind"]) == ("The check could not run", "broken",
                                                              "could not reach AWS (sign-in?)", "check")
    assert s.drift_since() == {"a": iso(NOW - 86400)}         # the Overview's "drifted since" is not lost


def test_drift_since_keeps_the_first_day_and_clears_once_it_matches(tmp_path):
    st(tmp_path, NOW - 2 * 86400).save_check(result(ok("a", "differs"), ok("b")))
    st(tmp_path, NOW - 86400).save_check(result(ok("a", "differs"), ok("b", "differs")))
    assert st(tmp_path).drift_since() == {"a": iso(NOW - 2 * 86400), "b": iso(NOW - 86400)}
    st(tmp_path).save_check(result(ok("a"), ok("b", "differs")))
    assert st(tmp_path).drift_since() == {"b": iso(NOW - 86400)}


def test_drift_since_drops_values_that_are_not_times(tmp_path):
    (tmp_path / DRIFT_FILE).write_text(json.dumps({"a": "2026-12-01T00:00:00Z", "b": 5, "c": None}))
    assert st(tmp_path).drift_since() == {"a": "2026-12-01T00:00:00Z"}


@pytest.mark.parametrize("doc", [
    {"at": "x", "result": [1, 2]}, {"at": "x", "result": {"buckets": "abc"}},
    {"at": "x", "result": {"buckets": [1, None, "a", {"no": "name"}]}}, {"at": "x", "result": "text"},
])
def test_a_last_check_of_the_wrong_shape_finds_no_bucket(tmp_path, doc):
    (tmp_path / CHECK_FILE).write_text(json.dumps(doc))
    assert st(tmp_path).entry("a") is None


@pytest.mark.parametrize("doc", [
    {"at": "x", "result": [1, 2]}, {"at": "x", "result": {"buckets": "abc"}},
    {"at": "x", "result": {"buckets": [1, None, {"bucket": "z"}]}}, {"at": "x", "result": "text"},
])
def test_refresh_over_a_last_check_of_the_wrong_shape_keeps_the_good_entries(tmp_path, doc):
    (tmp_path / CHECK_FILE).write_text(json.dumps(doc))
    s = st(tmp_path)
    s.refresh("a", ok("a"))
    buckets = s.last_check()["result"]["buckets"]
    assert all(isinstance(b, dict) and "bucket" in b for b in buckets)
    # Added after a check with a list, it is marked so; without one the record begins with it.
    assert {k: v for k, v in s.entry("a").items() if k != "added"} == ok("a")


def test_a_check_with_an_entry_without_a_status_saves(tmp_path):
    s = st(tmp_path)
    s.save_check(result({"bucket": "a"}))
    s.refresh("b", ok("b"))
    r = s.last_check()["result"]
    assert r["managed"] == 2 and not r["clean"]


# ------------------------------------------------------------ refresh after an apply

def test_refresh_with_no_check_yet_starts_the_list(tmp_path):
    s = st(tmp_path)
    s.refresh("a", ok("a"))
    last = s.last_check()
    assert last["at"] == iso(NOW) and last["error"] is None
    r = last["result"]
    assert r["buckets"] == [ok("a")] and r["managed"] == 1 and r["counts"] == {"ok": 1}
    assert r["clean"] and r["status"] == "clean"


def test_refresh_of_a_deleted_bucket_with_no_check_writes_nothing(tmp_path):
    s = st(tmp_path)
    s.refresh("a", None)
    assert not tmp_path.joinpath(CHECK_FILE).exists()


def test_refresh_after_a_failed_check_keeps_the_reason(tmp_path):
    s = st(tmp_path)
    s.save_check(None, error="could not list the buckets")
    s.refresh("a", ok("a", "differs"))
    last = s.last_check()
    assert last["error"] == "could not list the buckets"
    assert last["result"]["counts"] == {"differs": 1} and last["result"]["status"] == "differences"


def test_refresh_replaces_removes_counts_and_sorts(tmp_path):
    s = st(tmp_path)
    s.save_check(result(ok("c"), ok("a", "differs"), errors=[]))
    s.refresh("b", ok("b"))
    s.refresh("a", ok("a"))
    r = s.last_check()["result"]
    assert [b["bucket"] for b in r["buckets"]] == ["a", "b", "c"] and r["clean"] and r["counts"] == {"ok": 3}
    s.refresh("c", None)
    r = s.last_check()["result"]
    assert [b["bucket"] for b in r["buckets"]] == ["a", "b"] and r["managed"] == 2


def test_refresh_keeps_a_check_with_read_errors_unclean(tmp_path):
    s = st(tmp_path)
    s.save_check(result(ok("a"), errors=[{"bucket": "z", "error": "AccessDenied"}]))
    s.refresh("a", ok("a"))
    r = s.last_check()["result"]
    assert not r["clean"] and r["status"] == "differences"


def test_refresh_does_not_record_activity_or_move_the_check_time(tmp_path):
    st(tmp_path, NOW - 3600).save_check(result(ok("a")))
    s = st(tmp_path)
    s.refresh("a", ok("a", "differs"))
    assert s.last_check()["at"] == iso(NOW - 3600) and len(s.activity()) == 1


# ------------------------------------------------------------ snoozes

def test_snoozes_until_a_time_and_until_the_next_check(tmp_path):
    s = st(tmp_path)
    s.snooze("repair:a", iso(NOW + 60))
    s.snooze("repair:b", iso(NOW - 60))
    s.snooze("repair:c", UNTIL_NEXT_CHECK)
    s.snooze("repair:d", "not a time")
    s.snooze("repair:e", "2026-12-16T00:00:00")          # no zone
    assert [s.snoozed(f"repair:{x}") for x in "abcdef"] == [True, False, True, False, False, False]
    s.save_check(result(ok("a")))
    assert "repair:c" not in s.snoozes() and s.snoozed("repair:a")


def test_a_failed_check_keeps_until_next_check_snoozes(tmp_path):
    # A check that could not run read nothing: the snooze waits for one that ran
    # (it used to end here).
    s = st(tmp_path)
    s.snooze("x", UNTIL_NEXT_CHECK)
    s.save_check(None, error="no")
    assert s.snoozed("x")
    s.save_check(result(ok("a")))
    assert not s.snoozed("x")


def test_snoozes_of_the_wrong_shape(tmp_path):
    (tmp_path / SNOOZE_FILE).write_text(json.dumps({"a": 5, "b": None, "c": [1]}))
    s = st(tmp_path)
    assert not s.snoozed("a") and not s.snoozed("b") and not s.snoozed("c")
    s.snooze("d", UNTIL_NEXT_CHECK)
    assert s.snoozed("d")


# ------------------------------------------------------------ the activity records

def test_records_keep_only_what_was_given(tmp_path):
    s = st(tmp_path)
    s.add_activity("Made a", "ok", "by Dana (made up)", kind="change", started=NOW - 90)
    s.add_activity("Plain")
    assert s.activity() == [
        {"at": iso(NOW), "what": "Made a", "tone": "ok", "details": "by Dana (made up)", "kind": "change",
         "from": iso(NOW - 90)},
        {"at": iso(NOW), "what": "Plain"}]


def test_a_record_names_its_bucket_when_given(tmp_path):
    s = st(tmp_path)
    s.add_activity("Made a", "ok", kind="change", bucket="a")
    assert s.activity()[-1]["bucket"] == "a"


def test_records_keep_the_newest_fifty(tmp_path):
    s = st(tmp_path)
    for i in range(MAX_ACTIVITY + 7):
        State(tmp_path, clock=lambda i=i: NOW + i).add_activity(f"r{i}")
    got = s.activity()
    assert len(got) == MAX_ACTIVITY and got[0]["what"] == "r7" and got[-1]["what"] == f"r{MAX_ACTIVITY + 6}"


def test_records_of_the_wrong_shape_are_left_out(tmp_path):
    (tmp_path / ACTIVITY_FILE).write_text(json.dumps([
        {"at": iso(NOW), "what": "good"}, "text", 5, None, [1], {"what": "no time"}, {"at": iso(NOW)},
        {"at": 5, "what": "number time"}, {"at": iso(NOW), "what": 7}]))
    assert [a["what"] for a in st(tmp_path).activity()] == ["good"]


def test_records_from_two_writers_at_once_are_all_kept(tmp_path):
    def write(n):
        s = State(tmp_path, clock=lambda: NOW)
        for i in range(20):
            s.add_activity(f"w{n}-{i}")
    threads = [threading.Thread(target=write, args=(n,)) for n in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    got = {a["what"] for a in st(tmp_path).activity()}
    assert len(got) == 40
    assert names(tmp_path) == [ACTIVITY_FILE]


# ------------------------------------------------------------ stats, lens and request metrics records

def test_a_stats_problem_is_cut_and_cleared_by_the_next_good_reading(tmp_path):
    s = st(tmp_path)
    s.save_stats_problem("x" * 500)
    assert s.stats_problem() == "x" * 200
    s.save_stats({"per_bucket": {}})
    assert s.stats_problem() is None and s.stats() == {"at": iso(NOW), "stats": {"per_bucket": {}}}


def test_lens_on_off_and_reports(tmp_path):
    s = st(tmp_path)
    s.set_lens(True)
    s.save_lens_report(None, problem="AccessDenied")
    assert s.lens() == {"on": True, "at": iso(NOW), "read_at": iso(NOW), "problem": "AccessDenied"}
    s.save_lens_report({"day": "2026-12-14"})
    assert s.lens()["report"] == {"day": "2026-12-14"} and s.lens()["problem"] is None
    s.save_lens_report(None, problem="Throttling")
    assert s.lens()["report"] == {"day": "2026-12-14"}           # the last good report stays
    s.set_lens(False)
    assert s.lens() == {"on": False}


def test_request_metrics_list(tmp_path):
    s = st(tmp_path)
    s.set_metrics("b", True)
    s.set_metrics("a", True)
    s.set_metrics("a", True)
    s.set_metrics("c", False)
    assert s.metrics_on() == ["a", "b"]
    s.set_metrics("b", False)
    assert s.metrics_on() == ["a"]
    (tmp_path / STATE.METRICS_FILE).write_text(json.dumps(["a", 5, None]))
    assert s.metrics_on() == ["a"]


# ------------------------------------------------------------ times

@pytest.mark.parametrize("text,want", [
    ("2026-12-15T15:00:00Z", NOW), ("2026-12-15T16:00:00+01:00", NOW), ("2026-12-15T15:00:00.000Z", NOW)])
def test_parse_iso(text, want):
    assert parse_iso(text) == want


@pytest.mark.parametrize("text", ["2026-12-15T15:00:00", "yesterday", "", None, 5])
def test_parse_iso_refuses(text):
    with pytest.raises(ValueError):
        parse_iso(text)


# ------------------------------------------------------------ the daily history store

def test_history_missing_damaged_or_of_the_wrong_shape_reads_empty(tmp_path):
    assert History(tmp_path / "none").read() == {"buckets": {}} and History(tmp_path / "none").span() == 0
    for body in (b"\xff\xfe", b"{", b"[]", b'{"buckets": []}'):
        (tmp_path / HISTORY_FILE).write_bytes(body)
        assert History(tmp_path).read() == {"buckets": {}}


def test_history_with_a_damaged_bucket_entry_keeps_the_good_ones(tmp_path):
    (tmp_path / HISTORY_FILE).write_text(json.dumps({"buckets": {
        "a": {"days": {"2026-12-14": [1.0, 2, 0.1]}}, "b": "text", "c": {"days": [1]}, "d": {},
        "e": {"days": {"2026-12-14": [1.0, 2], "not-a-day": [1, 1, 1], "2026-12-13": [2.0, 3, 0.2]}}}}))
    h = History(tmp_path)
    doc = h.read()
    assert set(doc["buckets"]) == {"a", "e"}
    assert doc["buckets"]["e"]["days"] == {"2026-12-13": [2.0, 3, 0.2]}
    assert totals(doc, ["2026-12-13", "2026-12-14"]) == [2.0, 1.0]
    h.merge({"f": {"2026-12-15": [3.0, 1, 0.3]}})
    assert set(h.read()["buckets"]) == {"a", "e", "f"} and h.span() == 3


def test_history_file_is_owner_only_and_leaves_no_temp_file(tmp_path):
    folder = tmp_path / "state"
    History(folder).merge({"a": {"2026-12-15": [1.0, 1, 0.1]}})
    assert stat.S_IMODE((folder / HISTORY_FILE).stat().st_mode) == 0o600
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert [p.name for p in folder.iterdir() if p.name != STATE.LOCK_FILE] == [HISTORY_FILE]   # the lock file stays


# ------------------------------------------------------------ reading a bucket back (verify)

class Reads:
    """A made-up S3 that answers the read calls verify makes, from a dict; a missing answer raises S3's not-found."""

    def __init__(self, answers, missing_codes=None):
        self.answers = answers
        self.calls = []

    def __getattr__(self, method):
        def call(**kw):
            self.calls.append((method, kw))
            answer = self.answers.get(method)
            if isinstance(answer, Exception):
                raise answer
            if answer is None:
                raise _client_error(NOT_FOUND.get(method, "NoSuchThing"))
            return answer
        return call


NOT_FOUND = {"get_public_access_block": "NoSuchPublicAccessBlockConfiguration",
             "get_bucket_ownership_controls": "OwnershipControlsNotFoundError",
             "get_bucket_encryption": "ServerSideEncryptionConfigurationNotFoundError",
             "get_bucket_lifecycle_configuration": "NoSuchLifecycleConfiguration",
             "get_bucket_policy": "NoSuchBucketPolicy", "get_bucket_tagging": "NoSuchTagSet",
             "get_object_lock_configuration": "ObjectLockConfigurationNotFoundError"}


def _client_error(code):
    from botocore.exceptions import ClientError
    return ClientError({"Error": {"Code": code, "Message": "made up"}}, "Op")


BARE = {"get_bucket_versioning": {}, "get_bucket_logging": {}}


def test_describe_a_bare_bucket(tmp_path):
    c = Reads(dict(BARE))
    found = describe(c, "a", "111122223333")
    assert found == {"public_access_block": None, "object_ownership": None,
                     "encryption": {"algorithm": None, "kms_key": None}, "versioning": None, "lifecycle": {},
                     "policy": None, "tags": {}, "logging": None}
    assert all(kw == {"Bucket": "a", "ExpectedBucketOwner": "111122223333"} for _, kw in c.calls)
    assert "get_object_lock_configuration" not in [m for m, _ in c.calls]


def test_describe_raises_what_is_not_a_missing_setting():
    c = Reads({**BARE, "get_bucket_policy": _client_error("AccessDenied")})
    with pytest.raises(Exception) as e:
        describe(c, "a", "111122223333")
    assert "AccessDenied" in str(e.value)


def test_describe_kms_bucket_key_and_logging():
    c = Reads({**BARE,
               "get_bucket_encryption": {"ServerSideEncryptionConfiguration": {"Rules": [
                   {"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "aws:kms", "KMSMasterKeyID": "k"}}]}},
               "get_bucket_logging": {"LoggingEnabled": {"TargetBucket": "logs"}},
               "get_bucket_versioning": {"Status": "Suspended"}})
    found = describe(c, "a", "111122223333")
    assert found["bucket_key"] is False and found["encryption"] == {"algorithm": "aws:kms", "kms_key": "k"}
    assert found["logging"] == {"bucket": "logs", "prefix": ""} and found["versioning"] == "Suspended"


def test_describe_an_encryption_answer_with_no_rules():
    c = Reads({**BARE, "get_bucket_encryption": {"ServerSideEncryptionConfiguration": {"Rules": []}}})
    assert describe(c, "a", "111122223333")["encryption"] == {"algorithm": None, "kms_key": None}


def test_describe_reads_object_lock_only_for_the_tools_locked_buckets():
    c = Reads({**BARE, "get_bucket_tagging": {"TagSet": [{"Key": "TwObjectLock", "Value": "governance"}]},
               "get_object_lock_configuration": {"ObjectLockConfiguration": {
                   "ObjectLockEnabled": "Enabled",
                   "Rule": {"DefaultRetention": {"Mode": "GOVERNANCE", "Days": 30}}}}})
    assert describe(c, "a", "111122223333")["object_lock"] == {"mode": "GOVERNANCE", "days": 30}
    c = Reads({**BARE, "get_bucket_tagging": {"TagSet": [{"Key": "TwObjectLock", "Value": "governance"}]}})
    assert describe(c, "a", "111122223333")["object_lock"] is None


@pytest.mark.parametrize("answer,want", [
    (None, None), ({}, None), ({"ObjectLockConfiguration": {"ObjectLockEnabled": "Disabled"}}, None),
    ({"ObjectLockConfiguration": {"ObjectLockEnabled": "Enabled"}}, {"mode": None, "days": None}),
    ({"ObjectLockConfiguration": {"ObjectLockEnabled": "Enabled", "Rule": {}}}, {"mode": None, "days": None}),
    ({"ObjectLockConfiguration": {"ObjectLockEnabled": "Enabled",
                                  "Rule": {"DefaultRetention": {"Mode": "COMPLIANCE", "Days": 7}}}},
     {"mode": "COMPLIANCE", "days": 7}),
])
def test_object_lock_reading(answer, want):
    assert object_lock(answer) == want


def test_object_lock_set_in_years_by_hand_is_read_as_years():
    got = object_lock({"ObjectLockConfiguration": {"ObjectLockEnabled": "Enabled",
                                                   "Rule": {"DefaultRetention": {"Mode": "GOVERNANCE", "Years": 1}}}})
    assert got == {"mode": "GOVERNANCE", "days": None, "years": 1}
    assert differences({"object_lock": {"mode": "GOVERNANCE", "days": 365}}, {"object_lock": got}) == [
        {"setting": "object_lock", "expected": {"mode": "GOVERNANCE", "days": 365}, "found": got}]


def test_differences_tags():
    want = {"tags": {"TwManagedBy": "tw", "Owner": "dana"}}
    assert differences(want, {"tags": {"TwManagedBy": "tw", "Owner": "dana", "Theirs": "x"}}) == []
    assert differences(want, {"tags": {"TwManagedBy": "tw", "Owner": "sam", "TwGrantZ": "read"}}) == [
        {"setting": "tag TwGrantZ", "expected": None, "found": "read"},
        {"setting": "tag Owner", "expected": "dana", "found": "sam"}]
    assert differences(want, {}) == [{"setting": "tag Owner", "expected": "dana", "found": None},
                                     {"setting": "tag TwManagedBy", "expected": "tw", "found": None}]
    assert differences({"tags": {"TwGrantZ": "read"}}, {"tags": {"TwGrantZ": "read"}}) == []


def test_differences_logging_bucket_key_and_others():
    assert differences({"logging": None}, {"logging": {"bucket": "x", "prefix": ""}}) == []
    assert differences({"logging": {"bucket": "x", "prefix": "a/"}}, {"logging": None}) == [
        {"setting": "logging", "expected": {"bucket": "x", "prefix": "a/"}, "found": None}]
    kms = {"algorithm": "aws:kms", "kms_key": "k"}
    assert differences({"encryption": kms, "bucket_key": True}, {"encryption": kms, "bucket_key": False}) == [
        {"setting": "bucket_key", "expected": True, "found": False}]
    assert [d["setting"] for d in differences({"encryption": kms, "bucket_key": True},
                                              {"encryption": {"algorithm": "AES256", "kms_key": None}})] == ["encryption"]
    assert differences({"versioning": "Enabled"}, {}) == [{"setting": "versioning", "expected": "Enabled", "found": None}]
    assert differences({}, {"versioning": None}) == []


# ------------------------------------------------------------ the bucket page's history and undo hints (sample mode)

from tidewater_s3.sample import Sample  # noqa: E402
from tidewater_s3.settings import Settings  # noqa: E402
from tidewater_s3.web import BUCKET_HISTORY, BucketsTool, openapi_doc  # noqa: E402
from tidewater_toolkit import serve  # noqa: E402


@pytest.fixture
def sample(tmp_path, monkeypatch):
    import boto3

    def no_session(*a, **k):
        raise AssertionError("made a boto3 session")
    monkeypatch.setattr(boto3, "Session", no_session)
    sm = Sample(Settings(), now=lambda: datetime.fromtimestamp(NOW, timezone.utc), folder=tmp_path / "state")
    yield sm
    sm.close()


def service_for(sample, state=None, clock=lambda: NOW):
    tool = BucketsTool(sample.settings, sample.aws, state or sample.state, clock=clock)
    return tool, serve.Service(tool, open=True, tool_id=tool.s.plugin_id, openapi_doc=openapi_doc())


def get(service, path):
    status, doc = service.handle("GET", path, {}, b"")
    assert status == 200, (path, doc)
    return doc


def named(sample, start):
    return next(n for n in sample.aws.world.buckets if n.startswith(start))


def test_a_bucket_page_lists_its_changes_and_the_last_check_newest_first(sample):
    _, svc = service_for(sample)
    name = named(sample, "finance-ledgers-") if any(n.startswith("finance-ledgers-") for n in sample.aws.world.buckets) \
        else next(a["bucket"] for a in sample.state.activity() if a.get("bucket"))
    page = get(svc, f"/v1/pages/buckets/{name}")
    whats = [h["what"] for h in page["history"]]
    mine = [a for a in sample.state.activity() if a.get("bucket") == name]
    assert mine and all(a["what"] in whats for a in mine)
    assert any(w.startswith("Nightly check: ") for w in whats)
    times = [parse_iso(h["at"]) for h in page["history"]]
    assert times == sorted(times, reverse=True)
    assert all(serve_ok for serve_ok in [set(h) <= {"at", "what", "tone", "details"} for h in page["history"]])


def test_the_sample_records_name_their_bucket(sample):
    changes = [a for a in sample.state.activity() if a.get("kind") == "change"]
    assert changes and all(a["bucket"] in sample.aws.world.buckets for a in changes)
    assert all(a["what"].endswith(" " + a["bucket"]) for a in changes)


def test_an_apply_is_recorded_with_its_bucket_and_shows_on_its_page(sample):
    tool, svc = service_for(sample)
    name = named(sample, "dana-kowal-dev-")
    status, plan = svc.handle("POST", "/v1/plan", {}, json.dumps({"type": "s3_bucket", "action": "fix",
                                                                    "bucket": name}).encode())
    assert status == 200, plan
    status, done = svc.handle("POST", "/v1/apply", {}, json.dumps({"plan": plan["plan"]}).encode())
    assert status == 200 and done["status"] in ("done", "differs"), done
    last = sample.state.activity()[-1]
    assert last["bucket"] == name and last["what"] == f"Repaired {name}" and last["kind"] == "change"
    assert get(svc, f"/v1/pages/buckets/{name}")["history"][0]["what"] == f"Repaired {name}"


def test_a_failed_apply_is_recorded_on_its_bucket(sample, monkeypatch):
    import tidewater_s3.web as web
    from tidewater_s3.apply import ApplyResult
    tool, svc = service_for(sample)
    name = named(sample, "dana-kowal-dev-")
    status, plan = svc.handle("POST", "/v1/plan", {}, json.dumps({"type": "s3_bucket", "action": "fix",
                                                                    "bucket": name}).encode())
    monkeypatch.setattr(web, "apply_plan", lambda *a, **k: ApplyResult(bucket=name, region="us-east-1", status="failed",
                                                                     message="AccessDenied"))
    status, done = svc.handle("POST", "/v1/apply", {}, json.dumps({"plan": plan["plan"]}).encode())
    assert status == 200 and done["status"] == "failed"
    last = sample.state.activity()[-1]
    assert (last["what"], last["tone"], last["bucket"], last["details"]) == (
        f"Could not apply to {name}", "broken", name, "AccessDenied")
    h = get(svc, f"/v1/pages/buckets/{name}")["history"][0]
    assert h["what"] == f"Could not apply to {name}" and h["tone"] == "broken"


def test_records_kept_before_buckets_were_named_match_by_the_last_word_only(sample):
    tool, svc = service_for(sample)
    name = named(sample, "dana-kowal-dev-")
    sample.state._write(ACTIVITY_FILE, [
        {"at": iso(NOW - 60), "what": f"Changed {name}", "kind": "change"},
        {"at": iso(NOW - 50), "what": f"Changed {name}x", "kind": "change"},          # another bucket
        {"at": iso(NOW - 40), "what": f"Made {name[:-1]}", "kind": "change"},         # a shorter one
        {"at": iso(NOW - 30), "what": "Check: 1 bucket differs " + name, "kind": "check"},
        {"at": iso(NOW - 20), "what": f"Changed {name}", "kind": "change", "bucket": "someone-else"},
    ])
    whats = [h["what"] for h in get(svc, f"/v1/pages/buckets/{name}")["history"]]
    assert [w for w in whats if not w.startswith("Nightly check")] == [f"Changed {name}"]


def test_a_bucket_page_history_is_short(sample):
    tool, svc = service_for(sample)
    name = named(sample, "dana-kowal-dev-")
    for i in range(BUCKET_HISTORY + 5):
        State(sample.state.folder, clock=lambda i=i: NOW - 1000 + i).add_activity(
            f"Changed {name}", "ok", kind="change", bucket=name)
    hist = get(svc, f"/v1/pages/buckets/{name}")["history"]
    assert len(hist) == BUCKET_HISTORY and hist[0]["at"] == iso(NOW - 1000 + BUCKET_HISTORY + 4)


def test_every_bucket_page_action_asks_first_or_says_how_to_undo(sample):
    _, svc = service_for(sample)
    for name in sorted(sample.aws.world.buckets):
        status, page = svc.handle("GET", f"/v1/pages/buckets/{name}", {}, b"")
        if status != 200:
            continue
        for a in page.get("actions", []):
            assert a.get("ask_first") or a.get("undo"), (name, a)
            if a["key"] in ("delete", "empty"):
                assert a["confirm_name"] == name and "cannot be" in a["undo"].lower()
            if a["key"] == "empty-stop":
                assert "gone" in a["undo"]
            if a["key"] == "metrics-on":
                assert "a month" in a["undo"] and "turn them off" in a["undo"]


def test_needs_items_each_have_an_undo_line(sample):
    tool, svc = service_for(sample)
    from tidewater_toolkit.serve import Person
    for item in tool.needs(Person(id="dana"), "dana"):
        assert item.get("undo"), item


# ------------------------------------------------------------ pages over a missing or damaged state folder

def test_pages_with_a_missing_state_folder(sample, tmp_path):
    empty = State(tmp_path / "fresh", clock=lambda: NOW)
    tool, svc = service_for(sample, empty)
    overview = get(svc, "/v1/pages/overview")
    assert overview["activity"] == [] if "activity" in overview else True
    name = named(sample, "dana-kowal-dev-")
    page = get(svc, f"/v1/pages/buckets/{name}")
    assert page["history"] == []
    assert tool._timeline()["totals"] == [{"label": "Changes applied", "value": 0}, {"label": "Checks run", "value": 0}]
    assert ACTIVITY_FILE not in names(tmp_path / "fresh") and CHECK_FILE not in names(tmp_path / "fresh")


@pytest.mark.parametrize("body", [b"\xff\xfe", b"{", b'[1, "x", {"what": "no time"}]', b'{"a": 1}'])
def test_pages_with_a_damaged_activity_file(sample, body):
    (sample.state.folder / ACTIVITY_FILE).write_bytes(body)
    tool, svc = service_for(sample)
    get(svc, "/v1/pages/overview")
    name = named(sample, "dana-kowal-dev-")
    hist = get(svc, f"/v1/pages/buckets/{name}")["history"]
    assert all(h["what"].startswith("Nightly check") for h in hist)
    assert tool._timeline()["totals"][0]["value"] == 0


@pytest.mark.parametrize("body", [b"\xff\xfe", b'{"at": "x", "result": [1]}', b'{"at": "x", "result": {"buckets": 5}}',
                                  b'{"at": "x", "result": {"buckets": [1, {"bucket": 2}]}}'])
def test_pages_with_a_damaged_last_check(sample, body):
    (sample.state.folder / CHECK_FILE).write_bytes(body)
    tool, svc = service_for(sample)
    get(svc, "/v1/pages/overview")
    get(svc, "/v1/pages/buckets")
    name = named(sample, "dana-kowal-dev-")
    page = get(svc, f"/v1/pages/buckets/{name}")
    assert not any(h["what"].startswith("Nightly check") for h in page["history"])


# ------------------------------------------------------------ a write that fails part-way

def test_a_failed_write_keeps_the_old_file_and_leaves_no_temp_file(tmp_path):
    s = st(tmp_path)
    s.add_activity("kept")
    with pytest.raises(TypeError):
        s._write(ACTIVITY_FILE, [{"at": iso(NOW), "what": object()}])
    assert [a["what"] for a in s.activity()] == ["kept"] and names(tmp_path) == [ACTIVITY_FILE]


def test_a_failed_history_write_keeps_the_old_file(tmp_path):
    h = History(tmp_path)
    h.merge({"a": {"2026-12-15": [1.0, 1, 0.1]}})
    with pytest.raises(TypeError):
        h.merge({"a": {"2026-12-14": [object(), 1, 0.1]}})
    assert h.read()["buckets"]["a"]["days"] == {"2026-12-15": [1.0, 1, 0.1]}
    assert [p.name for p in tmp_path.iterdir() if p.name != STATE.LOCK_FILE] == [HISTORY_FILE]
