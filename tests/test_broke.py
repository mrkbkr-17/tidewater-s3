"""What broke in 7 days and since when, for the console's Weekly summary (broke.py). Made-up data; no call to AWS."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from test_exposure import good
from test_needs_alone import NoAws
from test_who_may_change import ADMIN, ask, svc  # noqa: F401

from tidewater_s3 import broke as BROKE
from tidewater_s3 import door as DOOR
from tidewater_s3 import key_health as KEYS
from tidewater_s3 import need_kinds as KINDS
from tidewater_s3 import replication_health as COPIES
from tidewater_s3.aws import AwsAccess
from tidewater_s3.grants import OLD_KEY
from tidewater_s3.state import BROKE_FILE, State, iso

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc).timestamp()
DAY = 86400


def entry(name, *off, status=None, message="", **more):
    diffs = [{"setting": s, "expected": "x", "found": f} for s, f in off]
    return {"bucket": name, "region": "us-east-1", "status": status or ("differs" if diffs else "ok"), "differences": diffs,
            "message": message, **more}


OFF = (KEYS.SETTING, "disabled")
STUCK = (COPIES.SETTING, "1 cause that stops copies")


def check(folder, days_ago, *entries, error=None, errors=()):
    State(folder, clock=lambda: NOW - days_ago * DAY).save_check(
        None if error else {"buckets": list(entries), "managed": len(entries), "errors": list(errors)}, error)


def at(days_ago):
    return iso(NOW - days_ago * DAY)


def said(folder, now=NOW, sees_sign_in=False):
    state = State(folder)
    return BROKE.answer(state.broke(), state.last_check(), now, 36, sees_sign_in)


def short(doc):
    return [(i["kind"], i["thing"], i["start"], i["end"]) for i in doc["items"]]


# ------------------------------------------------------------ what the checks note

def test_a_key_that_broke_and_works_again_and_copies_that_still_stop(tmp_path):
    check(tmp_path, 9, entry("a"), entry("b"))
    check(tmp_path, 4, entry("a", OFF), entry("b"))
    check(tmp_path, 3, entry("a", OFF), entry("b", STUCK))
    check(tmp_path, 0.5, entry("a"), entry("b", STUCK))
    doc = said(tmp_path)
    assert short(doc) == [("copies", "b", at(3), None), ("key", "a", at(4), at(0.5))]
    assert [i["why"] for i in doc["items"]] == ["The check found 1 cause that stops copies.", "The check found its key disabled."]
    assert all(i["start_or_before"] for i in doc["items"]) and [i["end_or_before"] for i in doc["items"]] == [False, True]
    assert (doc["first"], doc["read_at"], doc["unread"]) == (at(9), at(0.5), None) and doc["looks_for"] == ["key", "copies"]


def test_older_than_seven_days_only_while_it_is_still_broken(tmp_path):
    check(tmp_path, 20, entry("a", OFF), entry("b", OFF))
    check(tmp_path, 10, entry("a"), entry("b", OFF))
    check(tmp_path, 0.5, entry("a"), entry("b", OFF))
    assert short(said(tmp_path)) == [("key", "b", at(20), None)]


def test_after_the_update_it_began_by_the_check_kept_until_then(tmp_path):
    check(tmp_path, 2, entry("a", OFF))
    (tmp_path / BROKE_FILE).unlink()        # as an older version left the folder
    assert said(tmp_path)["first"] is None and said(tmp_path)["items"] == []
    check(tmp_path, 1, entry("a", OFF))
    assert short(said(tmp_path)) == [("key", "a", at(2), None)] and said(tmp_path)["first"] == at(1)


@pytest.mark.parametrize("second", [
    entry("a", message="As the recipe says. Its KMS key could not be looked at just now."),
    entry("a", (KEYS.SETTING, KEYS.FOREIGN), message="KMS key: another account's; this tool may not see whether it is on"),
    entry("a", status="unknown")])
def test_what_a_check_could_not_look_at_does_not_work_again(tmp_path, second):
    check(tmp_path, 2, entry("a", OFF))
    check(tmp_path, 1, second)
    assert short(said(tmp_path)) == [("key", "a", at(2), None)]


def test_a_bucket_not_read_stays_broken_and_the_answer_says_so(tmp_path):
    check(tmp_path, 2, entry("a", OFF), entry("b", STUCK))
    check(tmp_path, 1, entry("b", message=" Its replication could not be looked at just now."),
          errors=[{"bucket": "a", "region": "us-east-1", "error": "no answer"}])
    doc = said(tmp_path)
    assert {i["thing"]: i["end"] for i in doc["items"]} == {"a": None, "b": None}
    assert "(1 not read)" in doc["unread"] and "of 1 bucket could not be checked" in doc["unread"]


def test_a_bucket_that_is_gone_is_neither_broken_nor_working_again(tmp_path):
    check(tmp_path, 2, entry("a", OFF), entry("b"))
    State(tmp_path).refresh("a", None)
    assert said(tmp_path)["items"] == []
    check(tmp_path, 1, entry("b"))
    assert said(tmp_path)["items"] == [] and State(tmp_path).broke()["rows"] == []


def test_settings_changed_or_another_accounts_working_key_did_not_break(tmp_path):
    check(tmp_path, 1, entry("a", ("tags", "b")), entry("b", (KEYS.SETTING, KEYS.FOREIGN)), entry("c", (OLD_KEY, "arn:x")))
    assert said(tmp_path)["items"] == []


# ------------------------------------------------------------ what is not known is said

def test_no_check_a_failed_one_and_an_old_one(tmp_path):
    none = said(tmp_path)
    assert none["first"] is none["read_at"] is None and none["unread"].startswith("S3 has not checked its buckets yet")
    check(tmp_path, 3, entry("a"))
    assert said(tmp_path)["unread"] == "The last check was on Tuesday 22 December, 12:00 UTC, so something that broke since may be missing."
    check(tmp_path, 1, error="no sign-in")
    doc = said(tmp_path)
    assert doc["read_at"] == at(3) and doc["unread"].startswith("The last check could not run, so something that broke since Tuesday")


@pytest.mark.parametrize("text", ["{", "[]", '{"from": 1, "rows": 2}', '{"from": {"check": "x"}, "rows": [1, {"kind": "key"}, {"kind": "key", '
                                  '"bucket": "a", "detail": "x", "start": "soon", "end": null}]}'])
def test_a_damaged_file_says_nothing_and_stops_no_check(tmp_path, text):
    check(tmp_path, 1, entry("a"))
    (tmp_path / BROKE_FILE).write_text(text, encoding="utf-8")
    assert said(tmp_path)["items"] == [] and said(tmp_path)["first"] is None
    check(tmp_path, 0, entry("a", OFF))
    assert len(said(tmp_path)["items"]) == 1


def test_a_long_list_says_how_many_are_left_out(tmp_path):
    check(tmp_path, 0, *(entry(f"b{n}", OFF) for n in range(BROKE.MOST + 5)))
    doc = said(tmp_path)
    assert len(doc["items"]) == BROKE.MOST and doc["unread"] == "5 more are not listed here."


# ------------------------------------------------------------ the sign-in

def when(hours_ago):
    return datetime.fromtimestamp(NOW, timezone.utc) - timedelta(hours=hours_ago)


def lost(hours_ago):
    return {"at": when(hours_ago), "words": "AWS refused the sign-in."}


def sign_ins(doc):
    return [(r["start"], r["end"]) for r in doc["rows"]]


def test_a_lost_sign_in_ends_only_when_a_call_worked():
    doc = BROKE.after_look(None, lost(5), None, NOW)
    began = iso(when(5).timestamp())
    assert sign_ins(doc) == [(began, None)]
    assert sign_ins(BROKE.after_look(doc, None, None, NOW)) == [(began, None)]          # a restart: nothing asked of AWS yet
    assert sign_ins(BROKE.after_look(doc, lost(1), None, NOW)) == [(began, None)]       # a restart, and still refused
    assert sign_ins(BROKE.after_look(doc, None, when(9), NOW)) == [(began, None)]       # what worked before it says nothing
    assert sign_ins(BROKE.after_look(doc, None, when(2), NOW)) == [(began, iso(when(2).timestamp()))]
    assert sign_ins(BROKE.after_look(doc, lost(1), when(2), NOW)) == [(began, iso(when(2).timestamp())), (iso(when(1).timestamp()), None)]


def test_aws_access_says_when_a_call_worked_again():
    class Ok:
        status_code = 200
    aws = AwsAccess()
    assert aws.connection_back() is None
    aws._answered(Ok())
    first = aws.connection_back()
    aws._answered(Ok())
    assert first is not None and aws.connection_back() is first
    aws._lost = {"at": first, "words": "x"}
    aws._answered(Ok())
    assert aws.connection_lost() is None and aws.connection_back() >= first and aws.connection_back() is not first


# ------------------------------------------------------------ the address

def real(svc, monkeypatch, **aws):  # noqa: F811
    """The service as with a real account: no sample words, and an AWS access that fails the test when it is used."""
    svc.tool.aws, svc.tool.sample = NoAws(), False
    svc.tool.aws.__dict__.update(aws)
    monkeypatch.setattr(DOOR, "check", lambda: None)
    return svc.tool


def test_an_admin_reads_it_and_aws_is_not_asked(svc, monkeypatch):  # noqa: F811
    tool = real(svc, monkeypatch, lost=lost(3))
    status, doc = ask(svc, ADMIN, "GET", "/v1/pages/broke")
    assert status == 200 and doc["looks_for"] == ["sign-in", "key", "copies"] and "sample" not in doc
    assert [(i["kind"], i["thing"], i["end"]) for i in doc["items"]] == [
        ("sign-in", "AWS sign-in", None), ("copies", "dana-kowal-dev-use1-s5p2", None)] and doc["first"] is None
    tool.recover()
    assert ask(svc, ADMIN, "GET", "/v1/pages/broke")[1]["first"] is not None and tool.state.broke()["rows"][-1]["kind"] == "sign-in"
    assert ask(svc, ADMIN, "POST", "/v1/pages/broke", {})[0] == 405 and ask(svc, {}, "GET", "/v1/pages/broke")[0] == 401


def test_turned_off_or_not_set_up_is_not_nothing_broke(svc, monkeypatch):  # noqa: F811
    tool = real(svc, monkeypatch)
    tool.setup = type("Setup", (), {"ready": lambda self: False})()
    assert ask(svc, ADMIN, "GET", "/v1/pages/broke")[0] == 409

    def off():
        raise DOOR.OffForNow()
    tool.setup = None
    monkeypatch.setattr(DOOR, "check", off)
    assert ask(svc, ADMIN, "GET", "/v1/pages/broke")[0] == 409


def test_the_sample_has_a_week_and_both_examples(svc):  # noqa: F811
    def get(more=""):
        return ask(svc, ADMIN, "GET", f"/v1/pages/broke{more}")[1]
    assert get()["sample"] is True and [i["kind"] for i in get()["items"]] == ["key", "copies"] and all(i["end"] for i in get()["items"])
    assert get("?example=empty")["items"] == [] and get("?example=wrong")["items"][0]["kind"] == "sign-in"


# ------------------------------------------------------------ since when, under Needs you

def test_over_its_limit_since_the_first_day_of_this_stretch():
    days = {"2026-12-20": [9, 1, 0], "2026-12-21": [12, 1, 0], "2026-12-22": [9, 1, 0], "2026-12-23": [11, 1, 0], "2026-12-24": [12, 1, 0]}
    assert BROKE.over_since(days, 10) == {"since": "2026-12-23T00:00:00Z", "since_or_before": False}
    assert BROKE.over_since(days, 5) == {"since": "2026-12-20T00:00:00Z", "since_or_before": True}
    del days["2026-12-22"]
    assert BROKE.over_since(days, 10) == {"since": "2026-12-23T00:00:00Z", "since_or_before": True}
    assert BROKE.over_since(days, 20) == BROKE.over_since({}, 1) == {}


def test_each_kind_says_since_when_or_nothing():
    rows = [{"kind": k, "bucket": b, "start": at(n), "end": None, "detail": "x"}
            for k, b, n in ((BROKE.KEY, "key", 1), (BROKE.OLD, "old", 2), (BROKE.OPEN, "open", 3))]
    rows.append({"kind": BROKE.SIGN_IN, "start": at(4), "end": None, "detail": "x"})
    items = [{"id": i, "kind": k} for i, k in (
        ("aws-lost:x", KINDS.LOST), ("differs:key", KINDS.KEY), ("differs:old", KINDS.OLD_ACCESS), ("differs:open", KINDS.PUBLIC),
        ("differs:changed", KINDS.CHANGED), ("setting:regions", KINDS.SETTING), ("cut:n", KINDS.CUT), ("size:big", KINDS.SIZE),
        ("differs:new", KINDS.KEY), ("cut:none", KINDS.CUT))]
    out = BROKE.with_since(items, {"from": {}, "rows": rows}, {"changed": at(5), "new": at(9)}, {"regions": {"at": at(6)}},
                           {"cut:n": {"finished": at(7)}, "cut:none": {}}, {"size:big": {"limit_gb": 1}},
                           lambda: {"buckets": {"big": {"days": {"2026-12-23": [0.5, 1, 0], "2026-12-24": [2, 1, 0]}}}})
    assert [(i.get("since"), i.get("since_or_before")) for i in out] == [
        (at(4), True), (at(1), True), (at(2), True), (at(3), True), (at(5), True), (at(6), False), (at(7), True),
        ("2026-12-24T00:00:00Z", False), (None, None), (None, None)]


def test_needs_you_has_it_and_an_open_bucket_is_noted(svc, tmp_path):  # noqa: F811
    listed = ask(svc, ADMIN, "GET", "/v1/needs")[1]["items"]
    differs = [i for i in listed if i["kind"] == KINDS.BACKUP]
    assert differs and all(i["since"] == svc.tool.state.last_check()["at"] and i["since_or_before"] is True for i in differs)
    opened = entry("o", ("policy", "x"), exposure={**good(), "public_policy": True, "public_off": ["RestrictPublicBuckets"]})
    check(tmp_path / "other", 1, opened)
    assert State(tmp_path / "other").broke()["rows"][0]["kind"] == BROKE.OPEN and said(tmp_path / "other")["items"] == []
