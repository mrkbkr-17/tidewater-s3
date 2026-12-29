"""Empty-bucket and protection checks coverage: starting and stopping emptying, deleting an empty bucket, and
the guardrails around both (refusals, object lock, dry runs, name typed back, plans changed in between).
Offline: made-up buckets behind botocore's Stubber; no AWS calls."""

from __future__ import annotations

import io
import json

import pytest

import tidewater_s3.empty as E
from conftest import ACCOUNT, FakeAws, owner, stub_calls, stub_describe, typed_in
from tidewater_s3 import cli
from tidewater_s3.apply import apply_plan, needs_name
from tidewater_s3.change import emptiness, plan_delete
from tidewater_s3.check import check
from tidewater_s3.empty import empty_notes, plan_empty
from tidewater_s3.grants import Grant
from tidewater_s3.limits import plan_limit
from tidewater_s3.lock import plan_lock
from tidewater_s3.plan import Call, Plan
from tidewater_s3.protection import offer_lock
from tidewater_s3.recipe import (EMPTY_RULE_ID, TAG_EMPTYING, TAG_OBJECT_LOCK, BucketRequest, PlanRefused,
                                 build_plan, empty_rules, emptying, request_from_tags)
from tidewater_s3.settings import Settings
from tidewater_s3.state import State
from tidewater_s3.web import BucketsTool
from tidewater_toolkit.serve import Person

REGION = "us-east-1"
DAY = "2026-12-15"
S = Settings()
BASE = build_plan(BucketRequest("sales", "reports", "dev", "internal", 90, REGION), S, ACCOUNT)
BUCKET = BASE.bucket
EMPTIED = emptying(BASE, DAY)
NO_SLEEP = {"sleep": lambda s: None}
GRANT = Grant.parse(f"arn:aws:iam::{ACCOUNT}:role/Analyst", "read", "")
GRANT2 = Grant.parse(f"arn:aws:iam::{ACCOUNT}:role/Auditor", "read", "")


def at(stub, plan=BASE):
    stub.add_response("get_bucket_location", {}, owner(plan))


def error(stub, method, code, plan=BASE, params=None, status=404):
    stub.add_client_error(method, service_error_code=code, http_status_code=status,
                          expected_params=params if params is not None else owner(plan))


def tag_set(tags):
    return {"TagSet": [{"Key": k, "Value": v} for k, v in tags.items()]}


def tags_of(plan):
    return {t["Key"]: t["Value"] for t in
            next(c for c in plan.calls if c.operation == "PutBucketTagging").parameters["Tagging"]["TagSet"]}


def rules_of(plan):
    return next(c for c in plan.calls if c.operation == "PutBucketLifecycleConfiguration").parameters[
        "LifecycleConfiguration"]["Rules"]


def ops(plan):
    return [c.operation for c in plan.calls]


def roundtrip(plan):
    return Plan.from_dict(json.loads(json.dumps(plan.to_dict())))


def nothing_inside(stub, plan=BASE, versions=None, uploads=None):
    stub.add_response("list_object_versions", versions or {}, {**owner(plan), "MaxKeys": 1})
    if not versions:
        stub.add_response("list_multipart_uploads", uploads or {}, {**owner(plan), "MaxUploads": 1})


def tags_read(stub, tags, plan=BASE):
    stub.add_response("get_bucket_tagging", tag_set(tags), owner(plan))


def locked(mode="governance", days=60, transitions=()):
    req = BucketRequest("sales", "vault", "dev", "internal", 90, REGION, transitions=transitions,
                        object_lock=mode, lock_days=days)
    return build_plan(req, S, ACCOUNT)


def lock_answer(mode, days):
    rule = {"Rule": {"DefaultRetention": {"Mode": mode, "Days": days}}} if mode else {}
    return {"ObjectLockConfiguration": {"ObjectLockEnabled": "Enabled", **rule}}


# ------------------------------------------------------------ starting: refusals before anything is planned

def test_a_name_s3_would_refuse_is_refused_before_aws_is_read(aws):
    aws.stub()  # nothing queued: any read would fail the test
    with pytest.raises(PlanRefused):
        plan_empty(aws.s3, ACCOUNT, S, "Not_A_Bucket")


def test_a_bucket_that_is_not_there_is_refused(aws):
    stub = aws.stub()
    error(stub, "get_bucket_location", "NoSuchBucket")
    with pytest.raises(PlanRefused, match="no bucket of this name"):
        plan_empty(aws.s3, ACCOUNT, S, BUCKET)


def test_a_bucket_of_another_account_is_refused(aws):
    stub = aws.stub()
    error(stub, "get_bucket_location", "AccessDenied", status=403)
    with pytest.raises(PlanRefused, match="another account"):
        plan_empty(aws.s3, ACCOUNT, S, BUCKET)


@pytest.mark.parametrize("managed_by", [None, "someone-else", ""])
def test_only_buckets_this_tool_manages_are_emptied(aws, managed_by):
    tags = {k: v for k, v in tags_of(BASE).items() if k != "ManagedBy"}
    if managed_by is not None:
        tags["ManagedBy"] = managed_by
    stub = aws.stub()
    at(stub)
    stub_describe(stub, BASE, change={"get_bucket_tagging": tag_set(tags)})
    with pytest.raises(PlanRefused, match="only buckets it manages"):
        plan_empty(aws.s3, ACCOUNT, S, BUCKET)
    stub.assert_no_pending_responses()


def test_a_bucket_whose_recipe_tags_were_removed_by_hand_is_refused(aws):
    tags = {k: v for k, v in tags_of(BASE).items() if k != "RetentionDays"}
    stub = aws.stub()
    at(stub)
    stub_describe(stub, BASE, change={"get_bucket_tagging": tag_set(tags)})
    with pytest.raises(PlanRefused, match="adopt it again"):
        plan_empty(aws.s3, ACCOUNT, S, BUCKET)


def test_a_failing_read_is_not_taken_for_an_answer(aws):
    stub = aws.stub()
    at(stub)
    error(stub, "get_public_access_block", "AccessDenied", status=403)
    with pytest.raises(Exception) as e:
        plan_empty(aws.s3, ACCOUNT, S, BUCKET)
    assert not isinstance(e.value, PlanRefused)


# ------------------------------------------------------------ starting: what the plan holds

def test_the_day_defaults_to_today_in_utc(aws, monkeypatch):
    monkeypatch.setattr(E, "today", lambda: "2027-01-02")
    stub = aws.stub()
    at(stub)
    stub_describe(stub, BASE)
    plan = plan_empty(aws.s3, ACCOUNT, S, BUCKET)
    assert tags_of(plan)[TAG_EMPTYING] == "2027-01-02"


def test_today_is_an_iso_day():
    day = E.today()
    assert len(day) == 10 and day[4] == "-" and day[7] == "-"


def test_people_tags_and_grants_are_kept_while_emptying(aws):
    tags = {**tags_of(BASE), "CostCenter": "cc-7", GRANT.sid: GRANT.value}
    stub = aws.stub()
    at(stub)
    stub_describe(stub, BASE, change={"get_bucket_tagging": tag_set(tags)})
    plan = plan_empty(aws.s3, ACCOUNT, S, BUCKET, day=DAY)
    after = tags_of(plan)
    assert after["CostCenter"] == "cc-7" and after[GRANT.sid] == GRANT.value and after[TAG_EMPTYING] == DAY
    assert "PutBucketLifecycleConfiguration" in ops(plan)
    # describe answered the recipe's policy without the grant, so the plan writes the grant's statement too.
    assert "PutBucketPolicy" in ops(plan)


def test_folders_and_their_own_expiry_give_way_to_the_two_empty_rules(aws):
    req = BucketRequest("sales", "lake", "dev", "internal", 90, REGION, folders=("landing=7", "curated"))
    made = build_plan(req, S, ACCOUNT)
    stub = aws.stub()
    at(stub, made)
    stub_describe(stub, made)
    plan = plan_empty(aws.s3, ACCOUNT, S, made.bucket, day=DAY)
    assert rules_of(plan) == empty_rules()
    assert {r["ID"] for r in rules_of(plan)} == {EMPTY_RULE_ID, empty_rules()[1]["ID"]}


def test_a_bucket_that_drifted_is_put_back_while_it_empties(aws):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, BASE, change={"get_bucket_versioning": {"Status": "Suspended"}})
    plan = plan_empty(aws.s3, ACCOUNT, S, BUCKET, day=DAY)
    assert "PutBucketVersioning" in ops(plan) and "PutBucketLifecycleConfiguration" in ops(plan)
    assert needs_name(plan)


def test_the_plan_never_touches_objects(aws):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, BASE)
    plan = plan_empty(aws.s3, ACCOUNT, S, BUCKET, day=DAY)
    assert all("Object" not in op or op == "PutObjectLockConfiguration" for op in ops(plan))
    assert not any(op.startswith("Delete") for op in ops(plan))


def test_started_by_hand_half_way_still_needs_the_name(aws):
    """An apply that stopped after the lifecycle call (tagging failed) leaves the empty rules without the tag.
    Planning again only adds the tag, but that tag is what keeps S3 emptying (check and fix keep the rules),
    so it still needs the name typed back, as the plan's own note says."""
    stub = aws.stub()
    at(stub)
    stub_describe(stub, BASE, change={"get_bucket_lifecycle_configuration": {"Rules": empty_rules()}})
    plan = plan_empty(aws.s3, ACCOUNT, S, BUCKET, day=DAY)
    assert ops(plan) == ["PutBucketTagging"]
    assert any("typed back" in n for n in plan.notes)
    assert needs_name(plan)
    refused = apply_plan(plan, aws.s3(REGION), ACCOUNT)
    assert refused.status == "refused" and "typed back" in refused.message and refused.calls == []


def test_asked_again_while_emptying_with_the_rules_changed_by_hand_puts_them_back(aws):
    recipe_rules = rules_of(BASE)
    stub = aws.stub()
    at(stub)
    stub_describe(stub, EMPTIED, change={"get_bucket_lifecycle_configuration": {"Rules": recipe_rules}})
    plan = plan_empty(aws.s3, ACCOUNT, S, BUCKET, day="2026-12-30")
    assert ops(plan) == ["PutBucketLifecycleConfiguration"] and rules_of(plan) == empty_rules()
    assert any(f"since {DAY}" in n for n in plan.notes)
    assert needs_name(plan)


def test_asked_again_while_emptying_keeps_the_first_day(aws):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, EMPTIED)
    plan = plan_empty(aws.s3, ACCOUNT, S, BUCKET, day="2026-12-30")
    assert plan.calls == () and plan.expected["tags"][TAG_EMPTYING] == DAY
    assert not needs_name(plan)


# ------------------------------------------------------------ notes: object lock and storage classes

def test_the_plain_notes_alone_for_a_plain_bucket(aws):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, BASE)
    plan = plan_empty(aws.s3, ACCOUNT, S, BUCKET, day=DAY)
    text = " ".join(plan.notes)
    assert "Object lock" not in text and "minimum storage" not in text
    for words in ("EVERYTHING IN THE BUCKET WILL BE REMOVED", "cannot be brought back", "no request charge",
                  "Stop at any time", "delete it as usual", "AWS Backup recovery points", "does not replicate"):
        assert words in text


@pytest.mark.parametrize("mode", ["governance", "compliance"])
def test_a_locked_bucket_says_emptying_waits_for_the_locks(aws, mode):
    made = locked(mode, 60)
    stub = aws.stub()
    at(stub, made)
    stub_describe(stub, made)
    plan = plan_empty(aws.s3, ACCOUNT, S, made.bucket, day=DAY)
    assert any("up to 60 days" in n for n in plan.notes)
    assert ops(plan) == ["PutBucketLifecycleConfiguration", "PutBucketTagging"]  # the lock itself is left alone
    assert needs_name(plan)


def test_a_lock_for_as_long_as_objects_are_kept_says_how_long(aws):
    made = locked("governance", 0)        # 0: as long as the bucket keeps objects (90 days)
    assert made.expected["object_lock"]["days"] == 90
    stub = aws.stub()
    at(stub, made)
    tags = {**tags_of(made), TAG_OBJECT_LOCK: "governance=0"}
    stub_describe(stub, made, change={"get_bucket_tagging": tag_set(tags)})
    plan = plan_empty(aws.s3, ACCOUNT, S, made.bucket, day=DAY)
    lock_note = next(n for n in plan.notes if "emptying can take" in n)
    assert "up to 90 days" in lock_note and " 0 days" not in lock_note


def test_a_lock_made_longer_in_s3_says_the_longer_wait(aws):
    made = locked("governance", 60)
    stub = aws.stub()
    at(stub, made)
    stub_describe(stub, made, change={"get_object_lock_configuration": lock_answer("GOVERNANCE", 400)})
    plan = plan_empty(aws.s3, ACCOUNT, S, made.bucket, day=DAY)
    assert any("up to 400 days" in n for n in plan.notes)


def test_a_lock_with_no_default_says_versions_locked_one_by_one_wait(aws):
    made = locked("governance", 60)
    stub = aws.stub()
    at(stub, made)
    stub_describe(stub, made, change={"get_object_lock_configuration": lock_answer(None, None)})
    plan = plan_empty(aws.s3, ACCOUNT, S, made.bucket, day=DAY)
    lock_note = next(n for n in plan.notes if "emptying can take" in n)
    assert "its own lock runs out" in lock_note


@pytest.mark.parametrize("moves, warned", [
    (("STANDARD_IA:30",), True),
    (("GLACIER_IR:90",), True),
    (("STANDARD_IA:30", "GLACIER:60"), True),
    (("INTELLIGENT_TIERING:0",), False),
])
def test_the_minimum_storage_note_only_for_classes_that_have_one(moves, warned):
    req = BucketRequest("sales", "cold", "dev", "internal", 365, REGION, transitions=moves)
    notes = empty_notes(req, {"tags": {}})
    assert any("minimum storage time" in n for n in notes) is warned


# ------------------------------------------------------------ starting: apply

def test_apply_refused_when_someone_started_emptying_meanwhile(aws):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, BASE)
    plan = plan_empty(aws.s3, ACCOUNT, S, BUCKET, day=DAY)
    at(stub)
    stub_describe(stub, emptying(BASE, "2026-12-14"))
    result = apply_plan(plan, aws.s3(REGION), ACCOUNT, confirm=BUCKET, **NO_SLEEP)
    assert result.status == "refused" and "changed after the plan" in result.message and result.calls == []
    stub.assert_no_pending_responses()


def test_apply_refused_when_a_grant_was_added_meanwhile(aws):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, BASE)
    plan = plan_empty(aws.s3, ACCOUNT, S, BUCKET, day=DAY)
    at(stub)
    stub_describe(stub, BASE, change={"get_bucket_tagging": tag_set({**tags_of(BASE), GRANT.sid: GRANT.value})})
    result = apply_plan(plan, aws.s3(REGION), ACCOUNT, confirm=BUCKET, **NO_SLEEP)
    assert result.status == "refused" and result.calls == []


def test_apply_stops_at_the_first_failing_call(aws):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, BASE)
    plan = plan_empty(aws.s3, ACCOUNT, S, BUCKET, day=DAY)
    at(stub)
    stub_describe(stub, BASE)
    first = plan.calls[0]
    error(stub, "put_bucket_lifecycle_configuration", "AccessDenied", params=first.parameters, status=403)
    result = apply_plan(plan, aws.s3(REGION), ACCOUNT, confirm=BUCKET, **NO_SLEEP)
    assert result.status == "failed" and "missing a permission" in result.message
    assert [c["operation"] for c in result.calls] == ["PutBucketLifecycleConfiguration"]
    stub.assert_no_pending_responses()   # the tagging call was never made


def test_apply_says_so_when_s3_keeps_the_old_rules(aws):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, BASE)
    plan = plan_empty(aws.s3, ACCOUNT, S, BUCKET, day=DAY)
    at(stub)
    stub_describe(stub, BASE)
    stub_calls(stub, plan)
    stub_describe(stub, EMPTIED, change={"get_bucket_lifecycle_configuration": {"Rules": rules_of(BASE)}})
    result = apply_plan(plan, aws.s3(REGION), ACCOUNT, confirm=BUCKET, **NO_SLEEP)
    assert result.status == "differs" and "lifecycle" in result.message
    assert "S3 now empties" not in result.message


def test_apply_says_so_when_the_bucket_cannot_be_read_back(aws):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, BASE)
    plan = plan_empty(aws.s3, ACCOUNT, S, BUCKET, day=DAY)
    at(stub)
    stub_describe(stub, BASE)
    stub_calls(stub, plan)
    error(stub, "get_public_access_block", "SlowDown", status=503)
    result = apply_plan(plan, aws.s3(REGION), ACCOUNT, confirm=BUCKET, **NO_SLEEP)
    assert result.status == "failed" and "could not be read back" in result.message


def test_apply_of_a_bucket_gone_meanwhile(aws):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, BASE)
    plan = plan_empty(aws.s3, ACCOUNT, S, BUCKET, day=DAY)
    error(stub, "get_bucket_location", "NoSuchBucket")
    result = apply_plan(plan, aws.s3(REGION), ACCOUNT, confirm=BUCKET, **NO_SLEEP)
    assert result.status == "refused" and "not there any more" in result.message


def test_the_name_typed_back_must_be_exact(aws):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, BASE)
    plan = plan_empty(aws.s3, ACCOUNT, S, BUCKET, day=DAY)
    for typed in (None, "", BUCKET.upper(), BUCKET + " ", " " + BUCKET, BUCKET[:-1]):
        result = apply_plan(plan, aws.s3(REGION), ACCOUNT, confirm=typed)
        assert result.status == "refused" and result.calls == [], typed
    stub.assert_no_pending_responses()


def test_a_saved_plan_file_keeps_the_need_for_the_name(aws, tmp_path):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, BASE)
    plan = plan_empty(aws.s3, ACCOUNT, S, BUCKET, day=DAY)
    path = plan.write(tmp_path / "empty.json")
    again = Plan.read(path)
    assert again.action == "empty" and needs_name(again) and rules_of(again) == empty_rules()


def test_a_saved_plan_edited_to_stop_is_refused(aws, tmp_path):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, BASE)
    plan = plan_empty(aws.s3, ACCOUNT, S, BUCKET, day=DAY)
    path = plan.write(tmp_path / "empty.json")
    doc = json.loads(path.read_text())
    doc["request"]["stop"] = True
    path.write_text(json.dumps(doc))
    with pytest.raises(Exception, match="(?i)checksum|changed|edited"):
        Plan.read(path)


# ------------------------------------------------------------ the empty rules only in their own plans

@pytest.mark.parametrize("action", ["change", "adopt", "limit", "lock", "grant", "delete", "notify"])
def test_the_empty_rule_is_refused_in_any_other_plan(aws, action):
    call = Call("PutBucketLifecycleConfiguration", {"Bucket": BUCKET, "ExpectedBucketOwner": ACCOUNT,
                                                    "LifecycleConfiguration": {"Rules": empty_rules()}}, "x")
    plan = Plan(BUCKET, REGION, ACCOUNT, {}, (call,), {}, action=action)
    result = apply_plan(plan, aws.s3(REGION), ACCOUNT, confirm=BUCKET)
    assert result.status == "refused" and result.calls == []


def test_the_markers_rule_alone_is_not_the_empty_rule():
    markers = empty_rules()[1]
    call = Call("PutBucketLifecycleConfiguration", {"Bucket": BUCKET, "ExpectedBucketOwner": ACCOUNT,
                                                    "LifecycleConfiguration": {"Rules": [markers]}}, "x")
    plan = Plan(BUCKET, REGION, ACCOUNT, {}, (call,), {}, action="change")
    assert not needs_name(plan)


# ------------------------------------------------------------ stopping

def test_stop_keeps_people_tags_grants_and_folders(aws):
    req = BucketRequest("sales", "lake", "dev", "internal", 90, REGION, folders=("landing=7",))
    made = build_plan(req, S, ACCOUNT)
    tags = {**tags_of(emptying(made, DAY)), "CostCenter": "cc-7", GRANT.sid: GRANT.value}
    from tidewater_s3.grants import with_grants
    with_access = with_grants(emptying(made, DAY), tags, S)
    stub = aws.stub()
    at(stub, made)
    stub_describe(stub, with_access, change={"get_bucket_tagging": tag_set(tags)})
    plan = plan_empty(aws.s3, ACCOUNT, S, made.bucket, stop=True)
    after = tags_of(plan)
    assert TAG_EMPTYING not in after and after["CostCenter"] == "cc-7" and after[GRANT.sid] == GRANT.value
    assert rules_of(plan) == rules_of(made) and not needs_name(plan)
    assert "PutBucketPolicy" not in ops(plan)
    assert any("it started on " + DAY in n and "90 days" in n for n in plan.notes)


def test_stop_refused_on_a_bucket_not_managed(aws):
    tags = {k: v for k, v in tags_of(EMPTIED).items() if k != "ManagedBy"}
    stub = aws.stub()
    at(stub)
    stub_describe(stub, EMPTIED, change={"get_bucket_tagging": tag_set(tags)})
    with pytest.raises(PlanRefused, match="only buckets it manages"):
        plan_empty(aws.s3, ACCOUNT, S, BUCKET, stop=True)


def test_stop_with_rules_changed_by_hand_meanwhile_still_puts_the_recipe_back(aws):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, EMPTIED, change={"get_bucket_lifecycle_configuration": {"Rules": [empty_rules()[1]]}})
    plan = plan_empty(aws.s3, ACCOUNT, S, BUCKET, stop=True)
    assert rules_of(plan) == rules_of(BASE) and TAG_EMPTYING not in tags_of(plan)


def test_stop_after_someone_else_stopped_is_refused_at_apply(aws):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, EMPTIED)
    plan = plan_empty(aws.s3, ACCOUNT, S, BUCKET, stop=True)
    at(stub)
    stub_describe(stub, BASE)
    result = apply_plan(plan, aws.s3(REGION), ACCOUNT, **NO_SLEEP)
    assert result.status == "refused" and result.calls == []


def test_stop_message_does_not_say_s3_empties(aws):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, EMPTIED)
    plan = plan_empty(aws.s3, ACCOUNT, S, BUCKET, stop=True)
    at(stub)
    stub_describe(stub, EMPTIED)
    stub_calls(stub, plan)
    stub_describe(stub, BASE)
    result = apply_plan(plan, aws.s3(REGION), ACCOUNT, **NO_SLEEP)
    assert result.status == "done" and "S3 now empties" not in result.message


# ------------------------------------------------------------ other plans while S3 empties the bucket

def test_a_size_limit_while_emptying_keeps_the_empty_rules(aws):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, EMPTIED)
    plan = plan_limit(aws.s3, ACCOUNT, S, BUCKET, 500)
    assert ops(plan) == ["PutBucketTagging"]
    assert tags_of(plan)[TAG_EMPTYING] == DAY and tags_of(plan)["TwSizeLimitGB"] == "500"


def test_object_lock_is_refused_while_emptying(aws):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, EMPTIED)
    stub.add_client_error("get_object_lock_configuration", service_error_code="ObjectLockConfigurationNotFoundError",
                          http_status_code=404, expected_params=owner(BASE))
    with pytest.raises(PlanRefused, match="stop emptying first"):
        plan_lock(aws.s3, ACCOUNT, S, BUCKET, "governance", 30)


def test_the_bucket_page_offers_no_lock_while_emptying():
    facts = [{"value": "on"}, {"value": "off"}]
    assert offer_lock({"versioning": "Enabled", "tags": {}}, facts)
    assert not offer_lock({"versioning": "Enabled", "tags": {TAG_EMPTYING: DAY}}, facts)
    assert not offer_lock({"versioning": "Suspended", "tags": {}}, facts)
    assert not offer_lock({"versioning": "Enabled", "tags": {}}, [{"value": "on"}, {"value": "governance mode"}])


def test_check_of_a_missing_bucket_while_listed(aws):
    stub = aws.stub()
    stub.add_response("list_buckets", {"Buckets": [{"Name": BUCKET, "BucketRegion": REGION}]}, {"MaxBuckets": 1000})
    stub.add_response("get_bucket_tagging", tag_set(tags_of(EMPTIED)), owner(BASE))
    error(stub, "get_public_access_block", "NoSuchBucket")
    result = check(aws.s3, ACCOUNT, S)
    assert result.buckets[0]["status"] == "missing"


# ------------------------------------------------------------ emptiness

@pytest.mark.parametrize("versions, uploads, words", [
    (None, None, None),
    ({"Versions": [{"Key": "a", "VersionId": "1"}]}, None, "objects or earlier versions"),
    ({"Versions": [{"Key": "a", "VersionId": "1"}], "DeleteMarkers": [{"Key": "b", "VersionId": "2"}]}, None,
     "objects or earlier versions"),
    ({"DeleteMarkers": [{"Key": "a", "VersionId": "1"}]}, None, "delete markers"),
    ({"IsTruncated": True}, {"Uploads": [{"Key": "a", "UploadId": "1"}]}, "unfinished uploads"),
    ({"Versions": [], "DeleteMarkers": []}, {"Uploads": []}, None),
])
def test_emptiness_reads_one_entry_at_most(aws, versions, uploads, words):
    stub = aws.stub()
    held = versions if versions and (versions.get("Versions") or versions.get("DeleteMarkers")) else None
    stub.add_response("list_object_versions", versions or {}, {**owner(BASE), "MaxKeys": 1})
    if not held:
        stub.add_response("list_multipart_uploads", uploads or {}, {**owner(BASE), "MaxUploads": 1})
    found = emptiness(aws.s3(REGION), BUCKET, ACCOUNT)
    assert (found is None) if words is None else (words in found)
    stub.assert_no_pending_responses()


# ------------------------------------------------------------ delete: planning

def test_delete_refused_while_a_grant_gives_access(aws):
    stub = aws.stub()
    at(stub)
    tags_read(stub, {**tags_of(BASE), GRANT.sid: GRANT.value})
    with pytest.raises(PlanRefused) as e:
        plan_delete(aws.s3, ACCOUNT, S, BUCKET)
    assert "through 1 grant;" in e.value.problems["grants"] and "remove it on its Access card" in \
        e.value.problems["grants"]


def test_delete_refused_while_grants_give_access(aws):
    stub = aws.stub()
    at(stub)
    tags_read(stub, {**tags_of(BASE), GRANT.sid: GRANT.value, GRANT2.sid: GRANT2.value})
    with pytest.raises(PlanRefused) as e:
        plan_delete(aws.s3, ACCOUNT, S, BUCKET)
    assert "through 2 grants;" in e.value.problems["grants"] and "remove them" in e.value.problems["grants"]


def test_delete_refused_when_an_access_tag_was_changed_by_hand(aws):
    stub = aws.stub()
    at(stub)
    tags_read(stub, {**tags_of(BASE), GRANT.sid: "arn:aws:iam::111122223333:role/Other read /"})
    with pytest.raises(PlanRefused, match="changed by hand"):
        plan_delete(aws.s3, ACCOUNT, S, BUCKET)


def test_delete_refused_for_a_missing_or_foreign_bucket(aws):
    stub = aws.stub()
    error(stub, "get_bucket_location", "NoSuchBucket")
    with pytest.raises(PlanRefused, match="no bucket of this name"):
        plan_delete(aws.s3, ACCOUNT, S, BUCKET)
    error(stub, "get_bucket_location", "AccessDenied", status=403)
    with pytest.raises(PlanRefused, match="another account"):
        plan_delete(aws.s3, ACCOUNT, S, BUCKET)


def test_delete_of_an_emptied_bucket_still_tagged_emptying(aws):
    stub = aws.stub()
    at(stub)
    tags_read(stub, tags_of(EMPTIED))
    nothing_inside(stub)
    plan = plan_delete(aws.s3, ACCOUNT, S, BUCKET)
    assert ops(plan) == ["DeleteBucket"] and needs_name(plan)
    assert plan.before == {"tags": tags_of(EMPTIED)}
    assert any("cannot be undone" in n for n in plan.notes)


def test_delete_of_a_managed_bucket_whose_recipe_tags_are_gone(aws):
    stub = aws.stub()
    at(stub)
    tags_read(stub, {"ManagedBy": S.managed_by})
    nothing_inside(stub)
    plan = plan_delete(aws.s3, ACCOUNT, S, BUCKET)
    assert plan.request == {} and ops(plan) == ["DeleteBucket"]
    assert roundtrip(plan).checksum == plan.checksum


def test_delete_of_a_locked_bucket_that_is_empty(aws):
    made = locked("compliance", 30)
    stub = aws.stub()
    at(stub, made)
    tags_read(stub, tags_of(made), made)
    nothing_inside(stub, made)
    plan = plan_delete(aws.s3, ACCOUNT, S, made.bucket)
    assert ops(plan) == ["DeleteBucket"]


def test_delete_while_s3_is_still_emptying_says_what_is_left(aws):
    stub = aws.stub()
    at(stub)
    tags_read(stub, tags_of(EMPTIED))
    nothing_inside(stub, versions={"DeleteMarkers": [{"Key": "a", "VersionId": "1"}]})
    with pytest.raises(PlanRefused) as e:
        plan_delete(aws.s3, ACCOUNT, S, BUCKET)
    # Being emptied already: wait for S3, not "run tw-s3 empty" again.
    said = e.value.problems["bucket"]
    assert "delete markers" in said and "S3 has been emptying it since" in said and "tw-s3 empty" not in said


def test_cli_delete_when_the_contents_cannot_be_listed_says_so_plainly():
    aws = FakeAws()
    stub = aws.stub()
    at(stub)
    tags_read(stub, tags_of(BASE))
    error(stub, "list_object_versions", "AccessDenied", params={**owner(BASE), "MaxKeys": 1}, status=403)
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(["delete", BUCKET, "--json"], aws=aws, out=out, err=err)
    assert code != 0
    text = out.getvalue() + err.getvalue()
    assert "Traceback" not in text and "missing a permission" in text


# ------------------------------------------------------------ delete: apply

def delete_plan(aws, tags=None):
    stub = aws.stub()
    at(stub)
    tags_read(stub, tags or tags_of(BASE))
    nothing_inside(stub)
    return stub, plan_delete(aws.s3, ACCOUNT, S, BUCKET)


def test_delete_apply_refused_when_tags_changed_meanwhile(aws):
    stub, plan = delete_plan(aws)
    at(stub)
    tags_read(stub, {**tags_of(BASE), "CostCenter": "cc-9"})
    result = apply_plan(plan, aws.s3(REGION), ACCOUNT, confirm=BUCKET, **NO_SLEEP)
    assert result.status == "refused" and "changed after the plan" in result.message and result.calls == []
    stub.assert_no_pending_responses()


def test_delete_apply_refused_when_a_grant_was_added_meanwhile(aws):
    stub, plan = delete_plan(aws)
    at(stub)
    tags_read(stub, {**tags_of(BASE), GRANT.sid: GRANT.value})
    result = apply_plan(plan, aws.s3(REGION), ACCOUNT, confirm=BUCKET, **NO_SLEEP)
    assert result.status == "refused" and result.calls == []


def test_delete_apply_when_emptiness_cannot_be_read(aws):
    stub, plan = delete_plan(aws)
    at(stub)
    tags_read(stub, tags_of(BASE))
    error(stub, "list_object_versions", "AccessDenied", params={**owner(BASE), "MaxKeys": 1}, status=403)
    result = apply_plan(plan, aws.s3(REGION), ACCOUNT, confirm=BUCKET, **NO_SLEEP)
    assert result.status == "failed" and "Could not confirm the bucket is empty" in result.message
    assert result.calls == []


@pytest.mark.parametrize("versions, uploads", [
    ({"DeleteMarkers": [{"Key": "a", "VersionId": "1"}]}, None),
    (None, {"Uploads": [{"Key": "a", "UploadId": "1"}]}),
])
def test_delete_apply_refused_when_something_arrived_meanwhile(aws, versions, uploads):
    stub, plan = delete_plan(aws)
    at(stub)
    tags_read(stub, tags_of(BASE))
    nothing_inside(stub, versions=versions, uploads=uploads)
    result = apply_plan(plan, aws.s3(REGION), ACCOUNT, confirm=BUCKET, **NO_SLEEP)
    assert result.status == "refused" and "never deletes objects" in result.message and result.calls == []


def test_delete_apply_when_s3_refuses_because_an_object_just_arrived(aws):
    stub, plan = delete_plan(aws)
    at(stub)
    tags_read(stub, tags_of(BASE))
    nothing_inside(stub)
    error(stub, "delete_bucket", "BucketNotEmpty", status=409)
    result = apply_plan(plan, aws.s3(REGION), ACCOUNT, confirm=BUCKET, **NO_SLEEP)
    assert result.status == "failed" and "still holds files" in result.message
    assert "Nothing was changed" in result.message and "Calls before it" not in result.message


def test_delete_apply_when_gone_cannot_be_confirmed(aws):
    stub, plan = delete_plan(aws)
    at(stub)
    tags_read(stub, tags_of(BASE))
    nothing_inside(stub)
    stub.add_response("delete_bucket", {}, owner(BASE))
    error(stub, "get_bucket_location", "SlowDown", status=503)
    result = apply_plan(plan, aws.s3(REGION), ACCOUNT, confirm=BUCKET, **NO_SLEEP)
    assert result.status == "failed" and "could not confirm it is gone" in result.message


def test_delete_apply_when_s3_still_lists_the_bucket(aws):
    from tidewater_s3.apply import RETRIES
    stub, plan = delete_plan(aws)
    at(stub)
    tags_read(stub, tags_of(BASE))
    nothing_inside(stub)
    stub.add_response("delete_bucket", {}, owner(BASE))
    for _ in range(RETRIES):
        at(stub)
    waits = []
    result = apply_plan(plan, aws.s3(REGION), ACCOUNT, confirm=BUCKET, sleep=waits.append)
    assert result.status == "failed" and "still shows the bucket" in result.message
    assert len(waits) == RETRIES - 1
    stub.assert_no_pending_responses()


def test_delete_apply_gone_after_a_moment(aws):
    stub, plan = delete_plan(aws)
    at(stub)
    tags_read(stub, tags_of(BASE))
    nothing_inside(stub)
    stub.add_response("delete_bucket", {}, owner(BASE))
    at(stub)
    error(stub, "get_bucket_location", "NoSuchBucket")
    result = apply_plan(plan, aws.s3(REGION), ACCOUNT, confirm=BUCKET, **NO_SLEEP)
    assert result.status == "done" and "gone" in result.message


def test_delete_apply_of_a_bucket_already_gone(aws):
    stub, plan = delete_plan(aws)
    error(stub, "get_bucket_location", "NoSuchBucket")
    result = apply_plan(plan, aws.s3(REGION), ACCOUNT, confirm=BUCKET, **NO_SLEEP)
    assert result.status == "refused" and "not there any more" in result.message


@pytest.mark.parametrize("typed", [None, "", BUCKET.upper(), BUCKET + "x"])
def test_delete_apply_needs_the_exact_name(aws, typed):
    stub, plan = delete_plan(aws)
    result = apply_plan(plan, aws.s3(REGION), ACCOUNT, confirm=typed)
    assert result.status == "refused" and "typed back" in result.message
    stub.assert_no_pending_responses()


# ------------------------------------------------------------ DeleteBucket only in a delete plan

@pytest.mark.parametrize("action", ["change", "fix", "adopt", "empty", "limit"])
def test_delete_bucket_is_refused_in_any_other_plan(aws, action):
    call = Call("DeleteBucket", {"Bucket": BUCKET, "ExpectedBucketOwner": ACCOUNT}, "x")
    plan = Plan(BUCKET, REGION, ACCOUNT, {}, (call,), {}, action=action)
    aws.stub()   # nothing queued: no read, no call
    result = apply_plan(plan, aws.s3(REGION), ACCOUNT, confirm=BUCKET)
    assert result.status == "refused" and "Only a delete plan" in result.message and result.calls == []


def test_a_delete_plan_makes_only_the_delete_call(aws):
    extra = Call("PutBucketPolicy", {"Bucket": BUCKET, "ExpectedBucketOwner": ACCOUNT, "Policy": "{}"}, "x")
    call = Call("DeleteBucket", {"Bucket": BUCKET, "ExpectedBucketOwner": ACCOUNT}, "x")
    for calls in ((extra, call), (extra,), ()):
        plan = Plan(BUCKET, REGION, ACCOUNT, {}, calls, {"exists": False}, action="delete")
        aws.stub()
        result = apply_plan(plan, aws.s3(REGION), ACCOUNT, confirm=BUCKET)
        assert result.status == "refused" and "only that one call" in result.message, calls


# ------------------------------------------------------------ CLI: dry runs and the name

def run(argv, aws, inp=""):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(argv, aws=aws, out=out, err=err, inp=typed_in(inp))
    return code, out.getvalue(), err.getvalue()


def test_cli_empty_dry_run_reads_only(aws):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, BASE)
    code, out, _ = run(["empty", BUCKET], aws)
    assert code == 0 and "Dry run: nothing was changed in AWS" in out and "--confirm" in out
    assert "EVERYTHING IN THE BUCKET WILL BE REMOVED" in out
    stub.assert_no_pending_responses()


def test_cli_empty_json_dry_run(aws):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, BASE)
    code, out, _ = run(["empty", BUCKET, "--json"], aws)
    doc = json.loads(out)
    assert code == 0 and doc["status"] == "planned" and doc["plan"]["action"] == "empty"


def test_cli_empty_apply_without_or_with_a_wrong_name_changes_nothing(aws):
    for extra in ([], ["--confirm", "wrong"]):
        stub = aws.stub()
        at(stub)
        stub_describe(stub, BASE)
        code, out, _ = run(["empty", BUCKET, "--apply", *extra], aws)
        assert code != 0 and "typed back" in out
        stub.assert_no_pending_responses()


def test_cli_empty_apply_with_the_name(aws):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, BASE)
    plan = plan_empty(aws.s3, ACCOUNT, S, BUCKET, day=E.today())
    at(stub)
    stub_describe(stub, BASE)
    at(stub)
    stub_describe(stub, BASE)
    stub_calls(stub, plan)
    stub_describe(stub, emptying(BASE, E.today()))
    code, out, _ = run(["empty", BUCKET, "--apply", "--confirm", BUCKET], aws)
    assert code == 0 and "S3 now empties the bucket" in out
    stub.assert_no_pending_responses()


def test_cli_stop_applies_without_the_name(aws):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, EMPTIED)
    plan = plan_empty(aws.s3, ACCOUNT, S, BUCKET, stop=True)
    at(stub)
    stub_describe(stub, EMPTIED)
    at(stub)
    stub_describe(stub, EMPTIED)
    stub_calls(stub, plan)
    stub_describe(stub, BASE)
    code, out, _ = run(["empty", BUCKET, "--stop", "--apply"], aws)
    assert code == 0 and out.startswith(f"Stop emptying {BUCKET}")


def test_cli_stop_on_a_bucket_not_emptying_is_refused(aws):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, BASE)
    code, out, err = run(["empty", BUCKET, "--stop"], aws)
    assert code != 0 and "not being emptied" in out + err


def test_cli_empty_asked_again_says_nothing_to_do(aws):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, EMPTIED)
    code, out, _ = run(["empty", BUCKET, "--apply", "--json"], aws)
    assert code == 0 and json.loads(out)["status"] == "nothing to do"


def test_cli_delete_dry_run_with_a_plan_file_reads_only(aws, tmp_path):
    stub = aws.stub()
    at(stub)
    tags_read(stub, tags_of(BASE))
    nothing_inside(stub)
    path = tmp_path / "delete.json"
    code, out, _ = run(["delete", BUCKET, "--plan-file", str(path)], aws)
    assert code == 0 and "Dry run" in out and "--confirm" in out and Plan.read(path).action == "delete"
    stub.assert_no_pending_responses()


def test_cli_delete_wrong_name_typed_deletes_nothing(aws):
    stub = aws.stub()
    at(stub)
    tags_read(stub, tags_of(BASE))
    nothing_inside(stub)
    code, out, err = run(["delete", BUCKET], aws, inp="not-it\n")
    assert code != 0
    stub.assert_no_pending_responses()


# ------------------------------------------------------------ console

def test_console_stop_plan_needs_no_name(aws, tmp_path):
    tool = BucketsTool(S, aws, State(tmp_path / "state"))
    stub = aws.stub()
    at(stub)
    stub_describe(stub, EMPTIED)
    doc = tool.plan({"type": "s3_bucket", "action": "empty", "bucket": BUCKET, "stop": "yes"}, Person("pat"))
    assert doc["action"] == "empty" and not doc.get("confirm_name")


def test_console_delete_with_grants_says_why(aws, tmp_path):
    tool = BucketsTool(S, aws, State(tmp_path / "state"))
    stub = aws.stub()
    at(stub)
    tags_read(stub, {**tags_of(BASE), GRANT.sid: GRANT.value})
    with pytest.raises(PlanRefused) as e:
        tool.plan({"type": "s3_bucket", "action": "delete", "bucket": BUCKET}, Person("pat"))
    assert "grant" in str(e.value.problems)


def test_cli_a_bug_while_planning_is_not_dressed_up_as_an_aws_refusal(aws, monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("bug")
    monkeypatch.setattr(cli, "plan_empty", broken)
    code, out, err = run(["empty", BUCKET], aws)
    assert code == 1 and not out and "RuntimeError" in err and "bug" not in err


def test_cli_an_aws_refusal_while_planning_empty_is_said_plainly(aws):
    stub = aws.stub()
    at(stub)
    error(stub, "get_public_access_block", "AccessDenied", status=403)
    code, out, err = run(["empty", BUCKET], aws)
    assert code != 0 and "missing a permission" in out + err and "Nothing was changed" in out + err


def test_a_size_limit_refused_on_unmanaged_or_unreadable_recipe(aws):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, EMPTIED, change={"get_bucket_tagging": tag_set({"Owner": "x"})})
    with pytest.raises(PlanRefused, match="only on buckets made or adopted with it"):
        plan_limit(aws.s3, ACCOUNT, S, BUCKET, 10)
    at(stub)
    stub_describe(stub, EMPTIED, change={"get_bucket_tagging": tag_set({"ManagedBy": S.managed_by})})
    with pytest.raises(PlanRefused, match="adopt it again"):
        plan_limit(aws.s3, ACCOUNT, S, BUCKET, 10)
