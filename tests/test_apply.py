from conftest import ACCOUNT, owner, stub_calls, stub_describe
from tidewater_s3 import undo as UNDO
from tidewater_s3.apply import apply_plan
from tidewater_s3.recipe import BucketRequest, build_plan
from tidewater_s3.settings import Settings, from_dict

REQ = BucketRequest("sales", "exports", "dev", "internal", 90)


def made_by_an_earlier_apply(plan, settings=None):
    """The undo note of an apply of this plan that stopped after it made the bucket."""
    note = UNDO.UndoNote(UNDO.folder_for((settings or Settings()).state_dir), plan)
    note.start()
    note.finish("failed", "stopped", [{"operation": "CreateBucket", "ok": True},
                                      {"operation": plan.calls[1].operation, "ok": False, "error": "AccessDenied"}])


def location_missing(stub, plan):
    stub.add_client_error("get_bucket_location", service_error_code="NoSuchBucket", http_status_code=404,
                          expected_params=owner(plan))


def test_create_read_back_and_prove(aws):
    plan = build_plan(REQ, Settings(), ACCOUNT)
    stub = aws.stub()
    location_missing(stub, plan)
    stub_calls(stub, plan)
    stub_describe(stub, plan)
    seen = []
    result = apply_plan(plan, aws.s3("us-east-1"), ACCOUNT, sleep=lambda s: None, on_call=seen.append)
    assert result.status == "done", result.message
    assert [c["operation"] for c in result.calls] == [c.operation for c in plan.calls]
    assert len(seen) == len(plan.calls)
    stub.assert_no_pending_responses()


def test_plan_without_account_is_bound_at_apply(aws):
    plan = build_plan(REQ, Settings(), None)
    bound = plan.with_account(ACCOUNT)
    stub = aws.stub()
    location_missing(stub, bound)
    stub_calls(stub, bound)
    stub_describe(stub, bound)
    result = apply_plan(plan, aws.s3("us-east-1"), ACCOUNT, sleep=lambda s: None)
    assert result.ok and result.bucket == bound.bucket and result.plan_checksum == bound.checksum


def test_existing_name_is_refused_and_nothing_changes(aws):
    plan = build_plan(REQ, Settings(), ACCOUNT)
    stub = aws.stub()
    stub.add_response("get_bucket_location", {}, owner(plan))
    result = apply_plan(plan, aws.s3("us-east-1"), ACCOUNT)
    assert result.status == "refused" and "already exists" in result.message and result.calls == []
    stub.assert_no_pending_responses()


def test_someone_elses_bucket_is_refused(aws):
    plan = build_plan(REQ, Settings(), ACCOUNT)
    stub = aws.stub()
    stub.add_client_error("get_bucket_location", service_error_code="AccessDenied", http_status_code=403,
                          expected_params=owner(plan))
    result = apply_plan(plan, aws.s3("us-east-1"), ACCOUNT)
    assert result.status == "refused" and "missing a permission" in result.message


def test_a_new_bucket_not_yet_visible_is_retried(aws):
    plan = build_plan(REQ, Settings(), ACCOUNT)
    stub = aws.stub()
    location_missing(stub, plan)
    stub.add_response("create_bucket", {}, plan.calls[0].parameters)
    stub.add_client_error("put_public_access_block", service_error_code="NoSuchBucket", http_status_code=404,
                          expected_params=plan.calls[1].parameters)
    for call in plan.calls[1:]:
        from tidewater_toolkit.apply import method_name
        stub.add_response(method_name(call.operation), {}, call.parameters)
    stub_describe(stub, plan)
    sleeps = []
    result = apply_plan(plan, aws.s3("us-east-1"), ACCOUNT, sleep=sleeps.append)
    assert result.ok and sleeps == [1.5]


def test_a_failed_call_stops_and_says_resume(aws):
    plan = build_plan(REQ, Settings(), ACCOUNT)
    stub = aws.stub()
    location_missing(stub, plan)
    stub.add_response("create_bucket", {}, plan.calls[0].parameters)
    stub.add_client_error("put_public_access_block", service_error_code="AccessDenied", http_status_code=403,
                          expected_params=plan.calls[1].parameters)
    result = apply_plan(plan, aws.s3("us-east-1"), ACCOUNT, sleep=lambda s: None)
    assert result.status == "failed" and "resume" in result.message
    assert result.calls[-1] == {"operation": "PutPublicAccessBlock", "ok": False, "error": "AccessDenied"}


def test_resume_skips_create_and_finishes(aws):
    s = from_dict({"regions": ["eu-west-1"]})
    plan = build_plan(BucketRequest("sales", "exports", "dev", "internal", 90), s, ACCOUNT)
    made_by_an_earlier_apply(plan)
    stub = aws.stub("eu-west-1")
    stub.add_response("get_bucket_location", {"LocationConstraint": "eu-west-1"}, owner(plan))
    stub_calls(stub, plan, skip_create=True)
    stub_describe(stub, plan)
    result = apply_plan(plan, aws.s3("eu-west-1"), ACCOUNT, resume=True, sleep=lambda s: None)
    assert result.ok and result.calls[0] == {"operation": "CreateBucket", "ok": True, "skipped": True}


def test_resume_never_takes_over_a_bucket_this_plan_did_not_make(aws):
    plan = build_plan(REQ, Settings(), ACCOUNT)
    stub = aws.stub()
    stub.add_response("get_bucket_location", {}, owner(plan))
    result = apply_plan(plan, aws.s3("us-east-1"), ACCOUNT, resume=True, sleep=lambda s: None)
    assert result.status == "refused" and result.calls == [] and "No undo note says" in result.message
    assert "with resume" not in result.message
    stub.assert_no_pending_responses()


def test_resume_needs_the_bucket_in_the_planned_region(aws):
    plan = build_plan(REQ, Settings(), ACCOUNT)
    stub = aws.stub()
    stub.add_response("get_bucket_location", {"LocationConstraint": "eu-west-1"}, owner(plan))
    assert "not in us-east-1" in apply_plan(plan, aws.s3("us-east-1"), ACCOUNT, resume=True).message
    location_missing(stub, plan)
    assert apply_plan(plan, aws.s3("us-east-1"), ACCOUNT, resume=True).status == "refused"


def test_read_back_differences_are_reported(aws):
    plan = build_plan(REQ, Settings(), ACCOUNT)
    stub = aws.stub()
    location_missing(stub, plan)
    stub_calls(stub, plan)
    stub_describe(stub, plan, change={"get_bucket_versioning": {"Status": "Suspended"}})
    result = apply_plan(plan, aws.s3("us-east-1"), ACCOUNT, sleep=lambda s: None)
    assert result.status == "differs"
    assert result.differences == [{"setting": "versioning", "expected": "Enabled", "found": "Suspended"}]


class _SignedOut:
    """A client whose role switch fails because the person's own sign-in ran out."""

    def __init__(self):
        from tidewater_toolkit.aws import RoleSwitchFailed

        class TokenRetrievalError(Exception):
            pass
        self.error = RoleSwitchFailed(f"arn:aws:iam::{ACCOUNT}:role/tidewater-buckets",
                                      TokenRetrievalError("Token has expired and refresh failed"))

    def get_bucket_location(self, **kwargs):
        raise self.error


def test_run_out_sign_in_is_named_in_plain_words():
    plan = build_plan(REQ, Settings(), ACCOUNT)
    result = apply_plan(plan, _SignedOut(), ACCOUNT)
    assert result.status == "refused" and result.calls == []
    assert "sign-in has run out" in result.message and "aws sso login" in result.message
    assert "RoleSwitchFailed" not in result.message and "Nothing was changed" in result.message
