"""S6 Object lock: only for new buckets; the default mode is S3's "governance" mode; compliance mode
needs the bucket name typed back. Offline: every client is stubbed."""

import io
import json

import pytest

from conftest import ACCOUNT, FakeAws, owner, stub_calls, stub_describe
from tidewater_s3 import cli
from tidewater_s3.apply import apply_plan, needs_name
from tidewater_s3.change import plan_change, plan_fix
from tidewater_s3.check import check
from tidewater_s3.plan import Plan
from tidewater_s3.recipe import TAG_OBJECT_LOCK, BucketRequest, PlanRefused, build_plan, request_from_tags
from tidewater_s3.settings import Settings
from tidewater_s3.setup import IAM_ACTION
from tidewater_s3.state import State
from tidewater_s3.web import BucketsTool
from tidewater_toolkit.serve import Person

S = Settings()
REQ = BucketRequest("sales", "ledger", "dev", "internal", 90)


def lock_req(mode="governance", days=0, retention=90):
    return BucketRequest("sales", "ledger", "dev", "internal", retention, object_lock=mode, lock_days=days)


def lock_call(plan):
    return next(c for c in plan.calls if c.operation == "PutObjectLockConfiguration")


def roundtrip(plan):
    return Plan.from_dict(json.loads(json.dumps(plan.to_dict())))


def missing(stub, plan):
    stub.add_client_error("get_bucket_location", service_error_code="NoSuchBucket", http_status_code=404,
                          expected_params=owner(plan))


def test_no_lock_leaves_the_plan_exactly_as_before():
    plan = build_plan(REQ, S, ACCOUNT)
    assert "object_lock" not in plan.request and "object_lock" not in plan.expected
    assert "ObjectLockEnabledForBucket" not in plan.calls[0].parameters
    assert not any(c.operation == "PutObjectLockConfiguration" for c in plan.calls)
    assert TAG_OBJECT_LOCK not in plan.expected["tags"] and not needs_name(plan)


def test_lock_defaults_to_the_retention_and_is_switched_on_at_creation():
    plan = roundtrip(build_plan(lock_req(), S, ACCOUNT))
    assert plan.calls[0].parameters["ObjectLockEnabledForBucket"] is True
    assert lock_call(plan).parameters["ObjectLockConfiguration"] == {
        "ObjectLockEnabled": "Enabled", "Rule": {"DefaultRetention": {"Mode": "GOVERNANCE", "Days": 90}}}
    assert plan.expected["object_lock"] == {"mode": "GOVERNANCE", "days": 90}
    assert plan.expected["tags"][TAG_OBJECT_LOCK] == "governance=90"
    assert plan.request["object_lock"] == "governance" and plan.request["lock_days"] == 90
    assert any("BypassGovernanceRetention" in n for n in plan.notes)
    assert any("stays on this bucket for good" in n for n in plan.notes)
    assert not needs_name(plan)
    # the tag gives the request back, so check and change keep the lock
    assert request_from_tags(plan.expected["tags"], "us-east-1").object_lock == "governance"


def test_compliance_says_it_cannot_be_undone_and_needs_the_name():
    plan = build_plan(lock_req("compliance", 30), S, ACCOUNT)
    assert lock_call(plan).parameters["ObjectLockConfiguration"]["Rule"]["DefaultRetention"] == {
        "Mode": "COMPLIANCE", "Days": 30}
    assert plan.notes[0].startswith("COMPLIANCE MODE CANNOT BE UNDONE") or any(
        n.startswith("COMPLIANCE MODE CANNOT BE UNDONE") for n in plan.notes)
    assert any("root user" in n for n in plan.notes)
    assert needs_name(plan)


@pytest.mark.parametrize("req, field", [
    (lock_req("forever"), "object_lock"),
    (lock_req(days=91), "lock_days"),
    (lock_req(days=-1), "lock_days"),
    (BucketRequest("sales", "ledger", "dev", "internal", 90, lock_days=5), "lock_days"),
])
def test_bad_lock_requests_are_refused(req, field):
    with pytest.raises(PlanRefused) as e:
        build_plan(req, S, ACCOUNT)
    assert field in e.value.problems


def test_governance_lock_is_made_and_read_back(aws):
    plan = build_plan(lock_req(days=30), S, ACCOUNT)
    stub = aws.stub()
    missing(stub, plan)
    stub_calls(stub, plan)
    stub_describe(stub, plan)
    result = apply_plan(plan, aws.s3("us-east-1"), ACCOUNT, sleep=lambda s: None)
    assert result.status == "done", result.message
    stub.assert_no_pending_responses()


def test_lock_read_back_wrong_is_a_difference(aws):
    plan = build_plan(lock_req(days=30), S, ACCOUNT)
    stub = aws.stub()
    missing(stub, plan)
    stub_calls(stub, plan)
    stub_describe(stub, plan, change={"get_object_lock_configuration": {
        "ObjectLockConfiguration": {"ObjectLockEnabled": "Enabled"}}})
    result = apply_plan(plan, aws.s3("us-east-1"), ACCOUNT, sleep=lambda s: None)
    assert result.status == "differs"
    assert result.differences == [{"setting": "object_lock", "expected": {"mode": "GOVERNANCE", "days": 30},
                                   "found": {"mode": None, "days": None}}]


def test_compliance_apply_without_the_name_changes_nothing(aws):
    plan = build_plan(lock_req("compliance", 30), S, ACCOUNT)
    result = apply_plan(plan, aws.s3("us-east-1"), ACCOUNT, confirm="not-the-name")
    assert result.status == "refused" and "cannot be undone" in result.message and result.calls == []
    aws.stub().assert_no_pending_responses()


def test_compliance_apply_with_the_name(aws):
    plan = build_plan(lock_req("compliance", 30), S, ACCOUNT)
    stub = aws.stub()
    missing(stub, plan)
    stub_calls(stub, plan)
    stub_describe(stub, plan)
    result = apply_plan(plan, aws.s3("us-east-1"), ACCOUNT, confirm=plan.bucket, sleep=lambda s: None)
    assert result.ok, result.message


def test_only_a_create_plan_may_create_a_bucket(aws):
    plan = build_plan(lock_req(), S, ACCOUNT)
    sneaky = Plan(bucket=plan.bucket, region=plan.region, account_id=ACCOUNT, request=plan.request,
                  calls=plan.calls, expected=plan.expected, action="change", before={})
    result = apply_plan(sneaky, aws.s3("us-east-1"), ACCOUNT)
    assert result.status == "refused" and result.calls == []


def test_a_change_keeps_the_lock_and_cannot_shorten_retention_below_it(aws):
    plan = build_plan(lock_req(days=60), S, ACCOUNT)
    stub = aws.stub()
    stub.add_response("get_bucket_location", {}, owner(plan))
    stub_describe(stub, plan)
    changed = plan_change(aws.s3, ACCOUNT, S, plan.bucket, retention_days=120)
    assert [c.operation for c in changed.calls] == ["PutBucketTagging", "PutBucketLifecycleConfiguration"]
    assert changed.expected["object_lock"] == {"mode": "GOVERNANCE", "days": 60}
    stub.add_response("get_bucket_location", {}, owner(plan))
    stub_describe(stub, plan)
    with pytest.raises(PlanRefused) as e:
        plan_change(aws.s3, ACCOUNT, S, plan.bucket, retention_days=30)
    assert "never shortens a lock; set the retention to 60 days or more" in e.value.problems["retention_days"]


def test_fix_puts_back_a_default_retention_changed_by_hand(aws):
    plan = build_plan(lock_req(days=60), S, ACCOUNT)
    stub = aws.stub()
    stub_describe(stub, plan, change={"get_object_lock_configuration": {"ObjectLockConfiguration": {
        "ObjectLockEnabled": "Enabled", "Rule": {"DefaultRetention": {"Mode": "GOVERNANCE", "Days": 1}}}}})
    fix = plan_fix(aws.s3("us-east-1"), ACCOUNT, S, plan.bucket, "us-east-1")
    assert [c.operation for c in fix.calls] == ["PutObjectLockConfiguration"]
    assert not needs_name(fix)


def test_a_bucket_without_the_tag_costs_no_extra_read(aws):
    plan = build_plan(REQ, S, ACCOUNT)
    stub = aws.stub()
    stub_describe(stub, plan)  # would fail on an unexpected get_object_lock_configuration
    from tidewater_s3.verify import describe
    assert "object_lock" not in describe(aws.s3("us-east-1"), plan.bucket, ACCOUNT)
    stub.assert_no_pending_responses()


def test_the_role_may_set_the_bucket_lock_but_never_lock_objects():
    assert IAM_ACTION["PutObjectLockConfiguration"] == "s3:PutBucketObjectLockConfiguration"
    assert IAM_ACTION["GetObjectLockConfiguration"] == "s3:GetBucketObjectLockConfiguration"
    assert "PutObjectRetention" not in IAM_ACTION and "PutObjectLegalHold" not in IAM_ACTION


def run(argv, aws=None):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(argv, aws=aws or FakeAws(), out=out, err=err)
    return code, out.getvalue(), err.getvalue()


NEW = ["new", "--owner", "sales", "--purpose", "ledger", "--environment", "dev", "--sensitivity", "internal",
       "--retention", "90", "--offline", "--json"]


def test_cli_object_lock_defaults_to_governance_mode():
    code, out, _ = run([*NEW, "--object-lock", "--lock-days", "30"])
    assert code == 0
    doc = json.loads(out)
    calls = {c["operation"]: c["parameters"] for c in doc["plan"]["calls"]}
    assert calls["PutObjectLockConfiguration"]["ObjectLockConfiguration"]["Rule"]["DefaultRetention"] == {
        "Mode": "GOVERNANCE", "Days": 30}


def test_cli_compliance_apply_needs_confirm():
    argv = [a for a in NEW if a != "--offline"]
    code, out, err = run([*argv, "--object-lock", "compliance", "--apply"])
    assert code != 0 and "--confirm" in (out + err)


def test_web_form_and_plan_carry_the_lock(tmp_path):
    aws = FakeAws()
    tool = BucketsTool(S, aws, State(tmp_path))
    person = Person("someone", "admin")
    form = tool.form("s3_bucket", {}, person)
    keys = [f["key"] for f in form["fields"]]
    assert keys[keys.index("object_lock"):keys.index("object_lock") + 2] == ["object_lock", "lock_days"]
    fields = {"owner": "sales", "purpose": "ledger", "environment": "dev", "sensitivity": "internal",
              "retention": 90, "object_lock": "compliance", "lock_days": "30"}
    answer = tool.plan({"action": "create", "fields": fields}, person)
    assert answer["confirm_name"] == answer["plan"]["bucket"]
    off = tool.plan({"action": "create", "fields": {**fields, "object_lock": "off", "lock_days": ""}}, person)
    assert off["confirm_name"] is None
    with pytest.raises(PlanRefused):
        tool.plan({"action": "create", "fields": {**fields, "object_lock": "off"}}, person)
