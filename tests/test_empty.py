"""S8 Empty a bucket: S3 removes everything by lifecycle; the tool never touches objects. Offline: Stubber only."""

import io
import json

import pytest

from conftest import ACCOUNT, owner, stub_calls, stub_describe
from tidewater_s3 import cli
from tidewater_s3.apply import apply_plan, needs_name
from tidewater_s3.change import plan_change
from tidewater_s3.check import check
from tidewater_s3.empty import plan_empty
from tidewater_s3.plan import Call, Plan
from tidewater_s3.recipe import (EMPTY_RULE_ID, TAG_EMPTYING, BucketRequest, PlanRefused, build_plan, empty_rules,
                                 emptying)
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
OBJECT_CALLS = ("PutObject", "DeleteObject", "DeleteObjects", "GetObject", "CopyObject")


def at(stub, plan=BASE):
    stub.add_response("get_bucket_location", {}, owner(plan))


def roundtrip(plan):
    return Plan.from_dict(json.loads(json.dumps(plan.to_dict())))


def rules_of(plan):
    return next(c for c in plan.calls if c.operation == "PutBucketLifecycleConfiguration").parameters[
        "LifecycleConfiguration"]["Rules"]


def tags_of(plan):
    return {t["Key"]: t["Value"] for t in
            next(c for c in plan.calls if c.operation == "PutBucketTagging").parameters["Tagging"]["TagSet"]}


def test_rules_remove_everything_by_lifecycle():
    current, markers = empty_rules()
    assert current["Filter"] == {"Prefix": ""} and current["Expiration"] == {"Days": 1}
    assert current["NoncurrentVersionExpiration"] == {"NoncurrentDays": 1}
    assert current["AbortIncompleteMultipartUpload"] == {"DaysAfterInitiation": 1}
    # S3 refuses Days and ExpiredObjectDeleteMarker in one rule.
    assert markers["Expiration"] == {"ExpiredObjectDeleteMarker": True} and markers["Filter"] == {"Prefix": ""}


def test_start_plans_the_rules_and_the_tag_and_applies_only_with_the_name(aws):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, BASE)
    plan = roundtrip(plan_empty(aws.s3, ACCOUNT, S, BUCKET, day=DAY))
    assert plan.action == "empty" and plan.request["stop"] is False
    assert [c.operation for c in plan.calls] == ["PutBucketLifecycleConfiguration", "PutBucketTagging"]
    assert not any(c.operation in OBJECT_CALLS for c in plan.calls)
    assert rules_of(plan) == empty_rules() and tags_of(plan)[TAG_EMPTYING] == DAY
    assert tags_of(plan)["ManagedBy"] == S.managed_by  # still managed, guardrails untouched
    assert needs_name(plan)
    assert any("EVERYTHING IN THE BUCKET WILL BE REMOVED" in n for n in plan.notes)
    assert any("delete it as usual" in n for n in plan.notes)
    stub.assert_no_pending_responses()

    refused = apply_plan(plan, aws.s3(REGION), ACCOUNT, confirm="wrong-name")
    assert refused.status == "refused" and "typed back" in refused.message

    at(stub)
    stub_describe(stub, BASE)
    stub_calls(stub, plan)
    stub_describe(stub, EMPTIED)
    result = apply_plan(plan, aws.s3(REGION), ACCOUNT, confirm=BUCKET, sleep=lambda s: None)
    assert result.status == "done", result.message
    assert "S3 now empties the bucket" in result.message
    stub.assert_no_pending_responses()


def test_asked_again_while_emptying_nothing_to_do(aws):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, EMPTIED)
    plan = plan_empty(aws.s3, ACCOUNT, S, BUCKET, day="2026-12-20")
    assert plan.calls == () and any(f"since {DAY}" in n for n in plan.notes)


def test_stop_puts_the_recipe_lifecycle_back_without_the_name(aws):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, EMPTIED)
    plan = plan_empty(aws.s3, ACCOUNT, S, BUCKET, stop=True)
    assert plan.request["stop"] is True and not needs_name(plan)
    assert rules_of(plan) == rules_of(BASE) and TAG_EMPTYING not in tags_of(plan)
    assert any("stops emptying" in n for n in plan.notes)
    at(stub)
    stub_describe(stub, EMPTIED)
    stub_calls(stub, plan)
    stub_describe(stub, BASE)
    assert apply_plan(plan, aws.s3(REGION), ACCOUNT, sleep=lambda s: None).ok
    stub.assert_no_pending_responses()


def test_stop_when_not_emptying_and_unmanaged_buckets_refused(aws):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, BASE)
    with pytest.raises(PlanRefused, match="not being emptied"):
        plan_empty(aws.s3, ACCOUNT, S, BUCKET, stop=True)
    at(stub)
    stub_describe(stub, BASE, change={"get_bucket_tagging": {"TagSet": [{"Key": "Owner", "Value": "x"}]}})
    with pytest.raises(PlanRefused, match="only buckets it manages"):
        plan_empty(aws.s3, ACCOUNT, S, BUCKET)


def test_check_keeps_the_empty_rules_and_its_fix_puts_them_back(aws):
    stub = aws.stub()
    stub.add_response("list_buckets", {"Buckets": [{"Name": BUCKET, "BucketRegion": REGION}]}, {"MaxBuckets": 1000})
    stub.add_response("get_bucket_tagging", {"TagSet": [{"Key": k, "Value": v} for k, v in tags_of(EMPTIED).items()]},
                      owner(BASE))
    stub_describe(stub, EMPTIED)
    result = check(aws.s3, ACCOUNT, S)
    entry = result.buckets[0]
    assert entry["status"] == "ok" and entry["emptying"] == DAY and "S3 is emptying it" in entry["message"]

    # Someone put the old lifecycle back by hand: check says so, and the fix plan empties again (name needed).
    stub.add_response("list_buckets", {"Buckets": [{"Name": BUCKET, "BucketRegion": REGION}]}, {"MaxBuckets": 1000})
    stub.add_response("get_bucket_tagging", {"TagSet": [{"Key": k, "Value": v} for k, v in tags_of(EMPTIED).items()]},
                      owner(BASE))
    stub_describe(stub, EMPTIED, change={"get_bucket_lifecycle_configuration": {"Rules": rules_of(BASE)}})
    result = check(aws.s3, ACCOUNT, S, fix_plans=True)
    fix = result.plans[BUCKET]
    assert [d["setting"] for d in result.buckets[0]["differences"]] == ["lifecycle"]
    assert fix.action == "fix" and rules_of(fix) == empty_rules() and needs_name(fix)
    stub.assert_no_pending_responses()


def test_change_refused_while_emptying_and_the_tag_is_the_tools(aws):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, EMPTIED)
    with pytest.raises(PlanRefused, match="stop emptying first"):
        plan_change(aws.s3, ACCOUNT, S, BUCKET, retention_days=30)
    at(stub)
    stub_describe(stub, BASE)
    with pytest.raises(PlanRefused, match="set by the tool"):
        plan_change(aws.s3, ACCOUNT, S, BUCKET, set_tags={TAG_EMPTYING: DAY})


def test_the_empty_rule_only_in_an_empty_or_fix_plan(aws):
    sneaky = Plan(BUCKET, REGION, ACCOUNT, {}, (Call("PutBucketLifecycleConfiguration", {
        "Bucket": BUCKET, "ExpectedBucketOwner": ACCOUNT, "LifecycleConfiguration": {"Rules": empty_rules()}}, "x"),),
        {}, action="change")
    result = apply_plan(sneaky, aws.s3(REGION), ACCOUNT, confirm=BUCKET)
    assert result.status == "refused" and "Only a plan to empty" in result.message
    assert rules_of(sneaky)[0]["ID"] == EMPTY_RULE_ID


def test_object_lock_and_transitions_are_explained(aws):
    req = BucketRequest("sales", "vault", "dev", "internal", 90, REGION, transitions=("STANDARD_IA:30",),
                        object_lock="governance", lock_days=60)
    locked = build_plan(req, S, ACCOUNT)
    stub = aws.stub()
    at(stub, locked)
    stub_describe(stub, locked)
    plan = plan_empty(aws.s3, ACCOUNT, S, locked.bucket, day=DAY)
    assert any("up to 60 days" in n for n in plan.notes)
    assert any("minimum storage time" in n for n in plan.notes)
    assert [c.operation for c in plan.calls] == ["PutBucketLifecycleConfiguration", "PutBucketTagging"]


def test_cli_dry_run_says_the_name_is_needed(aws, tmp_path):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, BASE)
    out = io.StringIO()
    path = tmp_path / "empty.json"
    assert cli.main(["empty", BUCKET, "--plan-file", str(path)], aws=aws, out=out) == 0
    text = out.getvalue()
    assert text.startswith(f"Empty {BUCKET}") and "Dry run" in text and "--confirm" in text
    assert Plan.read(path).action == "empty"
    at(stub)
    stub_describe(stub, EMPTIED)
    out = io.StringIO()
    assert cli.main(["empty", BUCKET, "--stop"], aws=aws, out=out) == 0
    assert out.getvalue().startswith(f"Stop emptying {BUCKET}")


def test_console_plan_asks_for_the_name(aws, tmp_path):
    tool = BucketsTool(S, aws, State(tmp_path / "state"))
    stub = aws.stub()
    at(stub)
    stub_describe(stub, BASE)
    doc = tool.plan({"type": "s3_bucket", "action": "empty", "bucket": BUCKET}, Person("pat"))
    assert doc["action"] == "empty" and doc["confirm_name"] == BUCKET
    with pytest.raises(PlanRefused, match="type the bucket name back"):
        tool.apply({"plan": doc["plan"]}, Person("pat", roles=()))
