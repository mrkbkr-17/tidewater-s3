"""Lifecycle rules in plans: expiry, old versions, unfinished uploads, folders, storage moves, object lock, emptying
and the clashes between them, on made-up buckets (the sample's made-up account and plain requests). Every plan's
rules are checked against what S3 accepts; change, adopt and fix are planned, applied and read back. boto3 and the
network fail the tests; no AWS calls."""

from __future__ import annotations

import socket
from datetime import datetime, timezone

import pytest

from tidewater_s3 import protection as PROTECTION
from tidewater_s3.apply import apply_plan
from tidewater_s3.change import plan_adopt, plan_change, plan_fix
from tidewater_s3.recipe import (EMPTY_MARKERS_RULE_ID, EMPTY_RULE_ID, BucketRequest, PlanRefused, build_plan,
                                 check_request, empties, empty_rules, emptying, lifecycle_summary, request_from_tags,
                                 storage_notes, tags_for)
from tidewater_s3.sample import Sample
from tidewater_s3.settings import NEVER, Settings
from tidewater_s3.verify import describe, differences

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
S0 = Settings()
SIMPLE = "chen-li-dev-use1-a9r4"           # 30 days, nothing else
FOLDERS = "crm-prod-use1-k3x9"             # 365 days, landing/ 30 days, a grant
MOVES = "ledger-prod-use1-f2a8"            # 2555 days, Glacier Instant after 90
EMPTYING = "campaigns-qa-use1-m4q1"
UNMANAGED = "old-website-backup-2019"
ADOPTED = "after they were added."           # in the adopt plan's sentence about a folder with days, and only there
BASE_IDS = ["expire-objects", "expire-old-versions", "abort-unfinished-uploads"]


def req(**k) -> BucketRequest:
    base = dict(owner="made-up-team", purpose="data", environment="dev", sensitivity="internal", retention_days=365)
    return BucketRequest(**{**base, **k})


def rules_of(plan) -> list[dict]:
    calls = [c for c in plan.calls if c.operation == "PutBucketLifecycleConfiguration"]
    assert len(calls) <= 1
    return calls[0].parameters["LifecycleConfiguration"]["Rules"] if calls else []


def purpose_of(plan) -> str:
    return next(c.purpose for c in plan.calls if c.operation == "PutBucketLifecycleConfiguration")


def by_id(rules) -> dict[str, dict]:
    return {r["ID"]: r for r in rules}


def s3_accepts(rules: list[dict]) -> None:
    """What S3's PutBucketLifecycleConfiguration refuses, as far as these plans can reach it."""
    assert 1 <= len(rules) <= 1000
    ids = [r["ID"] for r in rules]
    assert len(set(ids)) == len(ids), "rule IDs must be unique"
    for r in rules:
        assert 1 <= len(r["ID"]) <= 255
        assert r["Status"] in ("Enabled", "Disabled")
        assert "Filter" in r and "Prefix" not in r     # one or the other; the tool uses Filter
        exp = r.get("Expiration") or {}
        assert not ("Days" in exp and "ExpiredObjectDeleteMarker" in exp), "Days and the marker flag in one rule"
        assert exp.get("Days", 1) >= 1
        assert (r.get("NoncurrentVersionExpiration") or {}).get("NoncurrentDays", 1) >= 1
        assert (r.get("AbortIncompleteMultipartUpload") or {}).get("DaysAfterInitiation", 1) >= 1
        if "AbortIncompleteMultipartUpload" in r:
            assert "Tag" not in r["Filter"] and "And" not in r["Filter"]   # S3: uploads have no tags
        assert any(k in r for k in ("Expiration", "NoncurrentVersionExpiration", "AbortIncompleteMultipartUpload",
                                    "Transitions", "NoncurrentVersionTransitions")), "a rule must do something"
        days = [t["Days"] for t in r.get("Transitions") or ()]
        assert days == sorted(days) and len(set(days)) == len(days)
        for t in r.get("Transitions") or ():
            assert t["Days"] >= (30 if t["StorageClass"] == "STANDARD_IA" else 0)
        if exp.get("Days") is not None and days:
            assert max(days) < exp["Days"]


# ------------------------------------------------------------ new bucket: the three rules

def test_new_bucket_has_the_three_rules_for_every_object():
    rules = rules_of(build_plan(req(), S0))
    assert [r["ID"] for r in rules] == BASE_IDS
    assert all(r["Filter"] == {"Prefix": ""} and r["Status"] == "Enabled" for r in rules)
    r = by_id(rules)
    assert r["expire-objects"]["Expiration"] == {"Days": 365}
    assert r["expire-old-versions"]["NoncurrentVersionExpiration"] == {"NoncurrentDays": S0.old_version_days}
    assert r["expire-old-versions"]["Expiration"] == {"ExpiredObjectDeleteMarker": True}
    assert r["abort-unfinished-uploads"]["AbortIncompleteMultipartUpload"] == {
        "DaysAfterInitiation": S0.unfinished_upload_days}
    s3_accepts(rules)


def test_expected_lifecycle_is_the_summary_of_the_rules_sent():
    plan = build_plan(req(folders=("landing=30", "raw"), transitions=("GLACIER_IR:90",)), S0)
    assert plan.expected["lifecycle"] == lifecycle_summary(rules_of(plan))


@pytest.mark.parametrize("o,u", [(1, 1), (3, 14), (30, 2), (3650, 3650)])
def test_own_old_version_and_upload_days_go_in_the_rules_and_tags(o, u):
    plan = build_plan(req(old_version_days=o, upload_days=u), S0)
    r = by_id(rules_of(plan))
    assert r["expire-old-versions"]["NoncurrentVersionExpiration"]["NoncurrentDays"] == o
    assert r["abort-unfinished-uploads"]["AbortIncompleteMultipartUpload"]["DaysAfterInitiation"] == u
    assert plan.expected["tags"]["TwOldVersionDays"] == str(o)
    assert plan.expected["tags"]["TwUploadDays"] == str(u)
    s3_accepts(rules_of(plan))


def test_zero_days_mean_the_settings_and_leave_no_tag():
    s = Settings(old_version_days=11, unfinished_upload_days=4)
    plan = build_plan(req(old_version_days=0, upload_days=0), s)
    r = by_id(rules_of(plan))
    assert r["expire-old-versions"]["NoncurrentVersionExpiration"]["NoncurrentDays"] == 11
    assert r["abort-unfinished-uploads"]["AbortIncompleteMultipartUpload"]["DaysAfterInitiation"] == 4
    assert "TwOldVersionDays" not in plan.expected["tags"] and "TwUploadDays" not in plan.expected["tags"]


@pytest.mark.parametrize("key", ["old_version_days", "upload_days"])
@pytest.mark.parametrize("bad", [-1, 3651, True, 2.5, "7", None])
def test_kept_days_out_of_range_or_not_whole_are_refused(key, bad):
    with pytest.raises(PlanRefused) as e:
        build_plan(req(**{key: bad}), S0)
    assert key in e.value.problems and "1 to 3650" in e.value.problems[key]


def test_both_kept_days_wrong_are_both_named():
    with pytest.raises(PlanRefused) as e:
        build_plan(req(old_version_days=-1, upload_days=99999), S0)
    assert {"old_version_days", "upload_days"} <= set(e.value.problems)


def test_one_day_is_said_as_one_day():
    plan = build_plan(req(retention_days=1, old_version_days=1, upload_days=1), S0)
    assert purpose_of(plan) == "Objects expire after 1 day; earlier versions after 1 day; unfinished uploads after 1 day"
    assert "1 days" not in purpose_of(plan)


def test_purpose_names_every_rule():
    plan = build_plan(req(retention_days=400, folders=("landing=30", "raw"), transitions=("STANDARD_IA:30",),
                          old_version_days=9, upload_days=2), S0)
    words = purpose_of(plan)
    assert "Objects expire after 400 days; earlier versions after 9 days; unfinished uploads after 2 days" in words
    assert "folders landing/ (30 days), raw/" in words
    assert "Whole bucket: Standard-IA after 30 days" in words


@pytest.mark.parametrize("days", [0, -1, 3651, True, 3.5])
def test_retention_out_of_range_is_refused(days):
    with pytest.raises(PlanRefused) as e:
        build_plan(req(retention_days=days), S0)
    assert "retention_days" in e.value.problems


@pytest.mark.parametrize("days", [1, 3650])
def test_retention_at_the_edges_is_one_expiry_rule(days):
    rules = rules_of(build_plan(req(retention_days=days), S0))
    assert by_id(rules)["expire-objects"]["Expiration"] == {"Days": days}
    s3_accepts(rules)


# ------------------------------------------------------------ folders

def test_a_folder_with_days_gets_its_own_expiry_rule_and_one_without_none():
    rules = rules_of(build_plan(req(folders=("landing=30", "raw", "raw2/sales:10")), S0))
    r = by_id(rules)
    assert r["expire-folder:landing/"] == {"ID": "expire-folder:landing/", "Status": "Enabled",
                                           "Filter": {"Prefix": "landing/"}, "Expiration": {"Days": 30}}
    assert r["expire-folder:raw2/sales/"]["Expiration"] == {"Days": 10}
    assert not any("raw/" == x["Filter"]["Prefix"] for x in rules)
    s3_accepts(rules)


def test_folder_expiry_equal_to_retention_is_allowed():
    rules = rules_of(build_plan(req(retention_days=30, folders=("landing=30",)), S0))
    assert by_id(rules)["expire-folder:landing/"]["Expiration"] == {"Days": 30}


def test_folder_expiry_longer_than_retention_is_refused():
    with pytest.raises(PlanRefused) as e:
        build_plan(req(retention_days=30, folders=("landing=31",)), S0)
    assert "no longer than the bucket's own retention" in e.value.problems["folders"]


@pytest.mark.parametrize("folders,words", [
    (("landing=30", "landing=10"), "listed twice"),
    (("raw=40", "raw/sales=30"), "inside another folder"),
    (("raw/sales=30", "raw"), "inside another folder"),
    (("landing=0",), "expires after 0 days"),
    (("Landing=5",), "is not a folder"),
])
def test_folder_clashes_are_refused(folders, words):
    with pytest.raises(PlanRefused) as e:
        build_plan(req(folders=folders), S0)
    assert words in e.value.problems["folders"]


def test_as_many_folders_as_the_tag_holds_stay_within_s3s_limits():
    folders = tuple(f"f{i:02d}={i + 1}" for i in range(40))
    with pytest.raises(PlanRefused) as e:
        build_plan(req(folders=folders), S0)
    assert "too long to record" in e.value.problems["folders"]
    folders = folders[:36]
    rules = rules_of(build_plan(req(folders=folders), S0))
    assert len(rules) == 3 + 36
    s3_accepts(rules)


def test_longest_folder_name_keeps_the_rule_id_short_enough():
    name = "a" * 20 + "/" + "b" * 19 + "/" + "c" * 19
    assert len(name) == 60
    rules = rules_of(build_plan(req(folders=(f"{name}=5",)), S0))
    s3_accepts(rules)


# ------------------------------------------------------------ storage moves with expiry

def test_moves_come_after_the_expiry_rules_with_their_own_ids():
    rules = rules_of(build_plan(req(folders=("logs=200",), transitions=("logs=STANDARD_IA:30+GLACIER:90",
                                                                         "raw=GLACIER_IR:60")), S0))
    assert [r["ID"] for r in rules] == [*BASE_IDS, "expire-folder:logs/", "transition:logs", "transition:raw"]
    assert by_id(rules)["transition:logs"]["Transitions"] == [{"StorageClass": "STANDARD_IA", "Days": 30},
                                                               {"StorageClass": "GLACIER", "Days": 90}]
    s3_accepts(rules)


@pytest.mark.parametrize("retention,move", [(90, "GLACIER_IR:90"), (90, "GLACIER_IR:120"), (30, "STANDARD_IA:30")])
def test_a_move_at_or_after_expiry_is_refused_with_the_days(retention, move):
    with pytest.raises(PlanRefused) as e:
        build_plan(req(retention_days=retention, transitions=(move,)), S0)
    assert f"objects expire after {retention} days" in e.value.problems["transitions"]


@pytest.mark.parametrize("move", ["logs=GLACIER_IR:30", "logs/app=GLACIER_IR:45"])
def test_a_folder_move_at_or_after_the_folders_expiry_is_refused(move):
    with pytest.raises(PlanRefused) as e:
        build_plan(req(folders=("logs=30",), transitions=(move,)), S0)
    assert "folder logs expires objects after 30 days" in e.value.problems["transitions"]


@pytest.mark.parametrize("moves", [("GLACIER_IR:90", "logs=GLACIER:120"), ("logs=GLACIER_IR:90", "logs/a=GLACIER:120"),
                                   ("logs=GLACIER_IR:90", "logs=GLACIER:120")])
def test_overlapping_moves_are_refused(moves):
    with pytest.raises(PlanRefused) as e:
        build_plan(req(transitions=moves), S0)
    assert "cover the same files" in e.value.problems["transitions"]


def test_whole_bucket_move_with_a_short_folder_expiry_names_the_catch():
    notes = storage_notes(check_request(req(folders=("tmp=45",), transitions=("STANDARD_IA:30",)), S0), S0)
    assert any("tmp" in n and "30 days" in n for n in notes), notes


def test_folder_move_over_a_subfolder_with_its_own_expiry_names_the_catch():
    # raw/ moves to Standard-IA at 30; raw/sales/ is removed at 45: billed 30 days in IA for 15 there.
    r = check_request(req(folders=("raw/sales=45",), transitions=("raw=STANDARD_IA:30",)), S0)
    notes = storage_notes(r, S0)
    assert any("raw/sales" in n for n in notes), notes
    alone = storage_notes(check_request(req(transitions=("raw=STANDARD_IA:30",)), S0), S0)
    assert not any("raw/sales" in n for n in alone)


def test_a_subfolder_that_expires_before_the_move_says_nothing_extra():
    r = check_request(req(folders=("raw/sales=20",), transitions=("raw=STANDARD_IA:30",)), S0)
    assert not any("raw/sales" in n for n in storage_notes(r, S0))


def test_a_sibling_folder_is_not_caught_by_a_folders_moves():
    r = check_request(req(folders=("rawer=45",), transitions=("raw=STANDARD_IA:30",)), S0)
    assert not any("rawer" in n for n in storage_notes(r, S0))


# ------------------------------------------------------------ object lock and old versions

def test_lock_longer_than_old_version_days_says_old_versions_wait_for_it():
    plan = build_plan(req(retention_days=60, object_lock="governance", lock_days=30, old_version_days=3), S0)
    assert any(n.startswith("Earlier versions are kept 30 days, not 3 days") for n in plan.notes), plan.notes
    s3_accepts(rules_of(plan))


def test_lock_days_default_to_retention_and_the_note_follows():
    plan = build_plan(req(retention_days=60, object_lock="compliance"), S0)
    assert any(n.startswith(f"Earlier versions are kept 60 days, not {S0.old_version_days} days") for n in plan.notes)


def test_lock_no_longer_than_old_version_days_has_no_such_note():
    plan = build_plan(req(retention_days=60, object_lock="governance", lock_days=5, old_version_days=10), S0)
    assert not any(n.startswith("Earlier versions are kept") for n in plan.notes)


def test_lock_longer_than_retention_is_refused():
    with pytest.raises(PlanRefused) as e:
        build_plan(req(retention_days=30, object_lock="governance", lock_days=31), S0)
    assert "no longer than the bucket keeps objects" in e.value.problems["lock_days"]


# ------------------------------------------------------------ every plan S3 would accept

@pytest.mark.parametrize("k", [
    {},
    {"retention_days": 1},
    {"retention_days": 3650, "old_version_days": 3650, "upload_days": 3650},
    {"folders": ("a=1", "b", "c/d=364")},
    {"transitions": ("smart",)},
    {"transitions": ("STANDARD_IA:30+GLACIER_IR:60+GLACIER:150+DEEP_ARCHIVE:300",)},
    {"folders": ("logs=200",), "transitions": ("logs=INTELLIGENT_TIERING:0", "img=GLACIER:120")},
    {"object_lock": "governance", "lock_days": 10, "old_version_days": 2, "upload_days": 1},
])
def test_every_plan_is_one_s3_accepts(k):
    plan = build_plan(req(**k), S0)
    s3_accepts(rules_of(plan))
    assert plan.expected["lifecycle"] == lifecycle_summary(rules_of(plan))


# ------------------------------------------------------------ reading rules back

def summary1(rule):
    return lifecycle_summary([{"ID": "r", "Status": "Enabled", **rule}])["r"]


def test_whole_bucket_filter_forms_read_the_same():
    a = summary1({"Filter": {}, "Expiration": {"Days": 5}})
    b = summary1({"Filter": {"Prefix": ""}, "Expiration": {"Days": 5}})
    c = summary1({"Prefix": "", "Expiration": {"Days": 5}})                  # the old form, no Filter
    assert a == b == c and a["prefix"] == ""


def test_marker_flag_false_reads_as_left_out():
    a = summary1({"Filter": {"Prefix": ""}, "Expiration": {"Days": 5, "ExpiredObjectDeleteMarker": False}})
    b = summary1({"Filter": {"Prefix": ""}, "Expiration": {"Days": 5}})
    assert a == b and a["remove_delete_markers"] is None


def test_filter_with_tags_or_size_is_not_the_whole_bucket():
    a = summary1({"Filter": {"And": {"Prefix": "", "Tags": [{"Key": "k", "Value": "v"}]}}, "Expiration": {"Days": 5}})
    b = summary1({"Filter": {"ObjectSizeGreaterThan": 10}, "Expiration": {"Days": 5}})
    assert a["prefix"] is None and b["prefix"] is None


def test_fields_added_by_hand_show():
    s = summary1({"Filter": {"Prefix": ""}, "Expiration": {"Date": "2030-01-01T00:00:00Z"},
                  "NoncurrentVersionExpiration": {"NoncurrentDays": 7, "NewerNoncurrentVersions": 3},
                  "NoncurrentVersionTransitions": [{"NoncurrentDays": 30, "StorageClass": "GLACIER"}]})
    assert s["expire_date"].startswith("2030") and s["newer_versions_kept"] == 3 and s["old_version_moves"]


def test_rule_order_does_not_matter():
    rules = rules_of(build_plan(req(folders=("landing=30",)), S0))
    assert lifecycle_summary(rules) == lifecycle_summary(list(reversed(rules)))


def test_aws_extra_fields_are_not_a_difference():
    plan = build_plan(req(), S0)
    back = [{**r, "Filter": {} if r["Filter"] == {"Prefix": ""} else r["Filter"]} for r in rules_of(plan)]
    back[0]["Expiration"] = {**back[0]["Expiration"], "ExpiredObjectDeleteMarker": False}
    assert lifecycle_summary(back) == plan.expected["lifecycle"]


def test_kept_days_tags_read_back():
    r = check_request(req(old_version_days=5, upload_days=6), S0)
    back = request_from_tags(tags_for(r, S0), "us-east-1")
    assert (back.old_version_days, back.upload_days) == (5, 6)


@pytest.mark.parametrize("raw,days", [("-5", 0), ("0", 0), ("", 0), ("12", 12)])
def test_kept_days_tags_below_one_mean_the_settings(raw, days):
    tags = {**tags_for(check_request(req(), S0), S0), "TwOldVersionDays": raw, "TwUploadDays": raw}
    back = request_from_tags(tags, "us-east-1")
    assert (back.old_version_days, back.upload_days) == (days, days)
    plan = build_plan(back, S0, name="made-up-bucket")
    r = by_id(rules_of(plan))
    assert r["expire-old-versions"]["NoncurrentVersionExpiration"]["NoncurrentDays"] == (days or S0.old_version_days)


def test_kept_days_tag_that_is_not_a_number_is_unreadable():
    tags = {**tags_for(check_request(req(), S0), S0), "TwUploadDays": "seven"}
    assert request_from_tags(tags, "us-east-1") is None


# ------------------------------------------------------------ emptying

def test_empty_rules_are_ones_s3_accepts_and_cover_everything():
    rules = empty_rules()
    s3_accepts(rules)
    r = by_id(rules)
    assert r[EMPTY_RULE_ID]["Expiration"] == {"Days": 1}
    assert r[EMPTY_RULE_ID]["NoncurrentVersionExpiration"] == {"NoncurrentDays": 1}
    assert r[EMPTY_RULE_ID]["AbortIncompleteMultipartUpload"] == {"DaysAfterInitiation": 1}
    assert r[EMPTY_MARKERS_RULE_ID]["Expiration"] == {"ExpiredObjectDeleteMarker": True}


def test_emptying_swaps_only_the_lifecycle_and_tags():
    plan = build_plan(req(folders=("landing=30",), transitions=("GLACIER_IR:90",)), S0)
    e = emptying(plan, "2026-12-15")
    assert [c.operation for c in e.calls] == [c.operation for c in plan.calls]
    assert rules_of(e) == empty_rules()
    assert e.expected["lifecycle"] == lifecycle_summary(empty_rules())
    assert e.expected["tags"]["TwEmptying"] == "2026-12-15"
    for a, b in zip(plan.calls, e.calls):
        if a.operation not in ("PutBucketLifecycleConfiguration", "PutBucketTagging"):
            assert a == b
    assert empties(e) and not empties(plan)


# ------------------------------------------------------------ existing buckets (sample's made-up account)

@pytest.fixture
def no_aws(monkeypatch):
    import boto3

    def refused(*a, **k):
        raise AssertionError("reached for AWS or the network")
    monkeypatch.setattr(boto3, "Session", refused)
    monkeypatch.setattr(boto3, "client", refused)
    monkeypatch.setattr(socket.socket, "connect", refused)
    monkeypatch.setattr(socket, "create_connection", refused)


@pytest.fixture
def sm(no_aws, tmp_path):
    s = Sample(Settings(token_file=str(tmp_path / "console.token"), tag_rules_file=str(tmp_path / "tags.toml")),
               now=lambda: NOW, folder=tmp_path / "state")
    yield s
    s.close()


@pytest.fixture
def aws(sm):
    return sm.aws


@pytest.fixture
def acct(aws):
    return aws.account_id()


@pytest.fixture
def S(sm):
    return sm.settings


def cf(aws):
    return lambda region: aws.s3(region)


def live_rules(aws, bucket):
    return (aws.world.buckets[bucket]["config"].get("lifecycle") or {}).get("Rules", [])


def run(plan, aws, acct, S, confirm=None):
    apply_plan(plan, aws.s3(plan.region), acct, settings=S, confirm=confirm, target_for=lambda service, r: aws.client(service, r),
               kms_for=lambda r: aws.client("kms", r), sleep=lambda s: None)
    return differences(plan.expected, describe(aws.s3(plan.region), plan.bucket, acct))


def test_sample_buckets_rules_are_ones_s3_accepts(aws):
    seen = 0
    for name, b in aws.world.buckets.items():
        if b["config"].get("lifecycle"):
            s3_accepts(b["config"]["lifecycle"]["Rules"])
            seen += 1
    assert seen >= 8


def test_change_upload_days_rewrites_only_the_lifecycle_and_tags(aws, acct, S):
    plan = plan_change(cf(aws), acct, S, SIMPLE, upload_days=3)
    assert sorted(c.operation for c in plan.calls) == ["PutBucketLifecycleConfiguration", "PutBucketTagging"]
    assert by_id(rules_of(plan))["abort-unfinished-uploads"]["AbortIncompleteMultipartUpload"] == {
        "DaysAfterInitiation": 3}
    assert any("cleared after 3 days instead of 7" in n for n in plan.notes)
    assert run(plan, aws, acct, S, SIMPLE) == []
    assert plan_change(cf(aws), acct, S, SIMPLE, upload_days=3).calls == ()


@pytest.mark.parametrize("days,words", [(1, "kept 1 day instead of 7: S3 removes older ones"),
                                        (30, "kept 30 days instead of 7: more safety")])
def test_change_old_version_days_says_which_way(aws, acct, S, days, words):
    plan = plan_change(cf(aws), acct, S, SIMPLE, old_version_days=days)
    assert any(words in n for n in plan.notes), plan.notes
    assert run(plan, aws, acct, S, SIMPLE if days == 1 else None) == []     # keeping them longer asks for no name
    assert by_id(live_rules(aws, SIMPLE))["expire-old-versions"]["NoncurrentVersionExpiration"] == {
        "NoncurrentDays": days}


def test_change_back_to_the_settings_drops_the_tag(aws, acct, S):
    run(plan_change(cf(aws), acct, S, SIMPLE, old_version_days=20, upload_days=2), aws, acct, S, SIMPLE)
    plan = plan_change(cf(aws), acct, S, SIMPLE, old_version_days=0, upload_days=0)
    assert "TwOldVersionDays" not in plan.expected["tags"] and "TwUploadDays" not in plan.expected["tags"]
    assert run(plan, aws, acct, S, SIMPLE) == []
    r = by_id(live_rules(aws, SIMPLE))
    assert r["expire-old-versions"]["NoncurrentVersionExpiration"]["NoncurrentDays"] == S.old_version_days


@pytest.mark.parametrize("key", ["old_version_days", "upload_days"])
def test_change_kept_days_out_of_range_is_refused_with_no_call(aws, acct, S, key):
    with pytest.raises(PlanRefused) as e:
        plan_change(cf(aws), acct, S, SIMPLE, **{key: -3})
    assert key in e.value.problems


def test_change_retention_below_a_folders_days_is_refused(aws, acct, S):
    with pytest.raises(PlanRefused) as e:
        plan_change(cf(aws), acct, S, FOLDERS, retention_days=20)
    assert "folder 'landing' expires after 30 days; use 1 to 20" in e.value.problems["folders"]


def test_change_to_a_move_after_expiry_is_refused(aws, acct, S):
    with pytest.raises(PlanRefused) as e:
        plan_change(cf(aws), acct, S, SIMPLE, transitions=("GLACIER_IR:60",))
    assert "objects expire after 30 days" in e.value.problems["transitions"]


def test_change_retention_below_the_lock_is_refused(aws, acct, S):
    # The made-up ledger bucket locks each version for its whole 2555 days; lifecycle could not remove them sooner.
    with pytest.raises(PlanRefused) as e:
        plan_change(cf(aws), acct, S, MOVES, retention_days=60)
    assert "set the retention to 2555 days or more" in e.value.problems["retention_days"]


def test_change_retention_down_and_folder_days_say_what_s3_removes(aws, acct, S):
    plan = plan_change(cf(aws), acct, S, FOLDERS, retention_days=100, add_folders=["tmp=1"])
    assert any("Retention goes down from 365 to 100 days" in n for n in plan.notes)
    assert any("Files in tmp/ older than 1 day will be removed" in n for n in plan.notes)
    rules = rules_of(plan)
    s3_accepts(rules)
    assert by_id(rules)["expire-folder:tmp/"]["Expiration"] == {"Days": 1}
    assert run(plan, aws, acct, S, FOLDERS) == []


def test_change_removing_a_folder_drops_its_rule(aws, acct, S):
    plan = plan_change(cf(aws), acct, S, FOLDERS, remove_folders=["landing"])
    assert "expire-folder:landing/" not in by_id(rules_of(plan))
    assert run(plan, aws, acct, S) == []
    assert "expire-folder:landing/" not in by_id(live_rules(aws, FOLDERS))


def test_change_of_an_emptying_bucket_is_refused(aws, acct, S):
    with pytest.raises(PlanRefused) as e:
        plan_change(cf(aws), acct, S, EMPTYING, upload_days=3)
    assert "emptying" in e.value.problems["bucket"]


def test_change_names_a_rule_added_by_hand_it_removes(aws, acct, S):
    live_rules(aws, SIMPLE).append({"ID": "my-tmp", "Status": "Enabled", "Filter": {"Prefix": "tmp/"},
                                    "Expiration": {"Days": 2}})
    plan = plan_change(cf(aws), acct, S, SIMPLE, upload_days=3)
    assert "Lifecycle rules not in the recipe are removed: my-tmp (files in tmp/: expire after 2 days)." in plan.notes
    assert run(plan, aws, acct, S, SIMPLE) == []
    assert "my-tmp" not in by_id(live_rules(aws, SIMPLE))


def test_fix_names_a_rule_added_by_hand_it_removes(aws, acct, S):
    live_rules(aws, SIMPLE).append({"ID": "keep-me", "Status": "Enabled", "Filter": {"Prefix": "x/"},
                                    "Expiration": {"Days": 3}})
    plan = plan_fix(aws.s3("us-east-1"), acct, S, SIMPLE, "us-east-1")
    assert [c.operation for c in plan.calls] == ["PutBucketLifecycleConfiguration"]
    assert "Lifecycle rules not in the recipe are removed: keep-me (files in x/: expire after 3 days)." in plan.notes


def test_fix_puts_back_a_rule_switched_off_or_changed_by_hand(aws, acct, S):
    r = by_id(live_rules(aws, SIMPLE))
    r["expire-old-versions"]["Status"] = "Disabled"
    r["abort-unfinished-uploads"]["AbortIncompleteMultipartUpload"]["DaysAfterInitiation"] = 300
    plan = plan_fix(aws.s3("us-east-1"), acct, S, SIMPLE, "us-east-1")
    assert [c.operation for c in plan.calls] == ["PutBucketLifecycleConfiguration"]
    assert not any("not in the recipe are removed" in n for n in plan.notes)
    assert run(plan, aws, acct, S, SIMPLE) == []


def test_fix_puts_back_a_lifecycle_removed_by_hand(aws, acct, S):
    del aws.world.buckets[SIMPLE]["config"]["lifecycle"]
    plan = plan_fix(aws.s3("us-east-1"), acct, S, SIMPLE, "us-east-1")
    assert [c.operation for c in plan.calls] == ["PutBucketLifecycleConfiguration"]
    assert run(plan, aws, acct, S, SIMPLE) == []


def test_a_rule_read_back_with_the_marker_flag_false_is_no_difference(aws, acct, S):
    by_id(live_rules(aws, SIMPLE))["expire-objects"]["Expiration"]["ExpiredObjectDeleteMarker"] = False
    del by_id(live_rules(aws, SIMPLE))["expire-objects"]["Filter"]["Prefix"]
    plan = plan_fix(aws.s3("us-east-1"), acct, S, SIMPLE, "us-east-1")
    assert plan.calls == ()


def test_fix_of_an_emptying_bucket_keeps_the_empty_rules(aws, acct, S):
    plan = plan_fix(aws.s3("us-east-1"), acct, S, EMPTYING, "us-east-1")
    assert all(c.operation != "PutBucketLifecycleConfiguration" for c in plan.calls)
    assert plan.expected["lifecycle"] == lifecycle_summary(empty_rules())


def test_adopt_names_rules_it_removes_once(aws, acct, S):
    aws.world.buckets[UNMANAGED]["config"]["lifecycle"] = {"Rules": [
        {"ID": "old-site", "Status": "Enabled", "Filter": {"Prefix": ""}, "Expiration": {"Days": 9}}]}
    plan = plan_adopt(cf(aws), acct, S, UNMANAGED, req(retention_days=30))
    removed = [n for n in plan.notes if "old-site" in n]
    assert removed == ["This cleanup rule is removed: old-site. Files it used to delete stay."]
    s3_accepts(rules_of(plan))


def test_adopt_says_first_which_files_in_a_folder_go(aws, acct, S):
    plan = plan_adopt(cf(aws), acct, S, UNMANAGED, req(retention_days=NEVER, folders=("landing=30", "raw", "tmp=1")))
    assert plan.notes[:2] == ("Files in the folder landing/ are deleted 30 days after they were added. Files that are already "
                              "older are deleted too, and that can start right away.",
                              "Files in the folder tmp/ are deleted 1 day after they were added. Files that are already "
                              "older are deleted too, and that can start right away.")
    assert sum(ADOPTED in n for n in plan.notes) == 2 and not any("will be removed by S3" in n for n in plan.notes)
    plain = plan_adopt(cf(aws), acct, S, UNMANAGED, req(retention_days=NEVER, folders=("landing", "raw")))
    assert not any(ADOPTED in n for n in plain.notes)


LOCK_FIRST = ("Object lock comes first: S3 removes a locked version only after its lock runs out, and one under a legal hold only "
              "after someone removes the hold, whatever these rules say.")


def test_the_object_lock_note_stays_with_change_and_adopt_says_it_too(aws, acct, S):
    """Change adds it when its own sentence says that a folder's files go; adopt says the same words, once, after its folders."""
    lock = "Object lock comes first"
    changed = plan_change(cf(aws), acct, S, MOVES, add_folders=["tmp=100"])
    at = changed.notes.index("Files in tmp/ older than 100 days will be removed by S3.")
    assert changed.notes[at + 1] == LOCK_FIRST and sum(lock in n for n in changed.notes) == 1
    assert not any(ADOPTED in n for n in changed.notes)
    assert not any(lock in n for n in plan_change(cf(aws), acct, S, MOVES, add_folders=["tmp"]).notes)
    tagging = aws.world.buckets[MOVES]["config"]["tagging"]
    tagging["TagSet"] = [t for t in tagging["TagSet"] if t["Key"] != "DataSensitivity"]
    again = plan_adopt(cf(aws), acct, S, MOVES, BucketRequest("", "", "", "confidential", 0, folders=("logs=90", "tmp=100")))
    assert again.request["object_lock"] and ADOPTED in again.notes[0] and ADOPTED in again.notes[1]
    assert again.notes[2] == LOCK_FIRST and sum(lock in n for n in again.notes) == 1
    plain = plan_adopt(cf(aws), acct, S, MOVES, BucketRequest("", "", "", "confidential", 0, folders=("tmp",)))
    assert plain.request["object_lock"] and not any(lock in n for n in plain.notes)


def test_adopt_asks_for_a_lock_made_by_hand_only_when_a_folders_files_go(aws, acct, S, monkeypatch):
    """A bucket from elsewhere has no tag that names its lock, so S3 is asked; without a lock, or an answer, no note."""
    world, asked = aws.world.buckets[UNMANAGED], []
    real = PROTECTION.read_lock
    monkeypatch.setattr(PROTECTION, "read_lock", lambda *a: asked.append(a[1]) or real(*a))
    days, none = req(retention_days=NEVER, folders=("landing=30",)), req(retention_days=NEVER, folders=("landing",))
    assert LOCK_FIRST not in plan_adopt(cf(aws), acct, S, UNMANAGED, days).notes and asked == [UNMANAGED]
    world["config"]["object_lock"] = {"ObjectLockEnabled": "Enabled"}     # on, with no rule of its own: files may be locked one by one
    plan = plan_adopt(cf(aws), acct, S, UNMANAGED, days)
    assert ADOPTED in plan.notes[0] and plan.notes[1] == LOCK_FIRST and plan.notes.count(LOCK_FIRST) == 1
    assert "PutObjectLockConfiguration" not in [c.operation for c in plan.calls]
    asked.clear()
    assert LOCK_FIRST not in plan_adopt(cf(aws), acct, S, UNMANAGED, none).notes and not asked

    def refused(*a):
        raise RuntimeError("no answer")
    monkeypatch.setattr(PROTECTION, "read_lock", refused)
    silent = plan_adopt(cf(aws), acct, S, UNMANAGED, days)
    assert LOCK_FIRST not in silent.notes and silent.calls == plan.calls


def test_adopting_again_says_it_too_but_not_for_a_bucket_being_emptied(aws, acct, S):
    says = ("Files in the folder landing/ are deleted 30 days after they were added. Files that are already older are deleted "
            "too, and that can start right away.")
    for bucket in (FOLDERS, EMPTYING):
        there = aws.world.buckets[bucket]["config"]["tagging"]["TagSet"]
        aws.world.buckets[bucket]["config"]["tagging"] = {"TagSet": [t for t in there if t["Key"] != "DataSensitivity"]}
    again = plan_adopt(cf(aws), acct, S, FOLDERS, BucketRequest("", "", "", "internal", 0))
    assert again.notes[0] == says and again.notes.count(says) == 1
    emptied = plan_adopt(cf(aws), acct, S, EMPTYING, BucketRequest("", "", "", "internal", 0, folders=("landing=3",)))
    assert EMPTY_RULE_ID in emptied.expected["lifecycle"] and not any(ADOPTED in n for n in emptied.notes)


def test_adopt_keeps_kept_days_and_moves_from_the_tags(aws, acct, S):
    tags = {"Owner": "made-up-team", "Environment": "dev", "DataSensitivity": "internal", "RetentionDays": "400",
            "TwOldVersionDays": "21", "TwUploadDays": "2", "TwTransitions": "GLACIER_IR:90"}
    aws.world.buckets[UNMANAGED]["config"]["tagging"] = {"TagSet": [{"Key": k, "Value": v} for k, v in tags.items()]}
    plan = plan_adopt(cf(aws), acct, S, UNMANAGED, BucketRequest("", "", "", "", 0))
    r = by_id(rules_of(plan))
    assert r["expire-objects"]["Expiration"] == {"Days": 400}
    assert r["expire-old-versions"]["NoncurrentVersionExpiration"] == {"NoncurrentDays": 21}
    assert r["abort-unfinished-uploads"]["AbortIncompleteMultipartUpload"] == {"DaysAfterInitiation": 2}
    assert r["transition:/"]["Transitions"] == [{"StorageClass": "GLACIER_IR", "Days": 90}]
    assert plan.expected["tags"]["TwOldVersionDays"] == "21"


def test_adopt_request_wins_over_the_tags(aws, acct, S):
    tags = {"Owner": "made-up-team", "Environment": "dev", "DataSensitivity": "internal", "RetentionDays": "400",
            "TwOldVersionDays": "21", "TwUploadDays": "2"}
    aws.world.buckets[UNMANAGED]["config"]["tagging"] = {"TagSet": [{"Key": k, "Value": v} for k, v in tags.items()]}
    plan = plan_adopt(cf(aws), acct, S, UNMANAGED, BucketRequest("", "", "", "", 0, old_version_days=3,
                                                                 upload_days=1))
    r = by_id(rules_of(plan))
    assert r["expire-old-versions"]["NoncurrentVersionExpiration"] == {"NoncurrentDays": 3}
    assert r["abort-unfinished-uploads"]["AbortIncompleteMultipartUpload"] == {"DaysAfterInitiation": 1}


def test_adopt_with_a_move_after_the_tags_retention_is_refused(aws, acct, S):
    tags = {"Owner": "made-up-team", "Environment": "dev", "DataSensitivity": "internal", "RetentionDays": "60",
            "TwTransitions": "GLACIER_IR:90"}
    aws.world.buckets[UNMANAGED]["config"]["tagging"] = {"TagSet": [{"Key": k, "Value": v} for k, v in tags.items()]}
    with pytest.raises(PlanRefused) as e:
        plan_adopt(cf(aws), acct, S, UNMANAGED, BucketRequest("", "", "", "", 0))
    assert "transitions" in e.value.problems
