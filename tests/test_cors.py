"""S4 CORS: one fixed, safe CORS rule per managed bucket. Offline: every client is stubbed."""

import io
import json

import pytest

from conftest import ACCOUNT, owner, stub_calls
from tidewater_s3 import cli
from tidewater_s3.apply import apply_plan, needs_name
from tidewater_s3.cors import ALLOWED_HEADERS, RULE_ID, check_origins, describe_cors, plan_cors, rule as cors_rule
from tidewater_s3.plan import Call, Plan
from tidewater_s3.recipe import BucketRequest, PlanRefused, build_plan
from tidewater_s3.settings import Settings, SettingsError, from_dict
from tidewater_s3.state import State
from tidewater_s3.web import BucketsTool
from tidewater_toolkit.serve import Person

REGION = "us-east-1"
S = Settings()
BASE = build_plan(BucketRequest("sales", "reports", "dev", "internal", 90, REGION), S, ACCOUNT)
BUCKET = BASE.bucket
APP = "https://app.example.com"
TAGS = {"TagSet": [{"Key": k, "Value": v} for k, v in BASE.expected["tags"].items()]}
HAND_MADE = [{"ID": "by-hand", "AllowedOrigins": ["*"], "AllowedMethods": ["GET", "POST", "DELETE"]}]


def read(aws, rules=None, tags=TAGS, located=True):
    """The reads a CORS plan makes: where the bucket is, its tags, its CORS rules."""
    stub = aws.stub()
    if located:
        stub.add_response("get_bucket_location", {}, owner(BASE))
    stub.add_response("get_bucket_tagging", tags, owner(BASE))
    if tags is TAGS:
        read_cors(aws, rules)


def read_cors(aws, rules):
    if rules:
        aws.stub().add_response("get_bucket_cors", {"CORSRules": rules}, owner(BASE))
    else:
        aws.stub().add_client_error("get_bucket_cors", service_error_code="NoSuchCORSConfiguration",
                                    http_status_code=404, expected_params=owner(BASE))


def roundtrip(plan):
    return Plan.from_dict(json.loads(json.dumps(plan.to_dict())))


def test_read_shape_plans_one_fixed_rule_and_applies_with_read_back(aws):
    read(aws)
    plan = roundtrip(plan_cors(aws, ACCOUNT, S, BUCKET, "read", [APP + "/", "HTTPS://Admin.Example.com"]))
    assert plan.action == "cors" and [c.operation for c in plan.calls] == ["PutBucketCors"]
    (rule,) = plan.calls[0].parameters["CORSConfiguration"]["CORSRules"]
    assert rule == {"ID": RULE_ID, "AllowedOrigins": [APP, "https://admin.example.com"],
                    "AllowedMethods": ["GET", "HEAD"], "AllowedHeaders": list(ALLOWED_HEADERS),
                    "ExposeHeaders": ["ETag"], "MaxAgeSeconds": 3600}
    assert not needs_name(plan)
    assert any("does not make anything public" in n for n in plan.notes)
    # Apply: located, then the plan made again from what is there, the call, the read-back.
    aws.stub().add_response("get_bucket_location", {}, owner(BASE))
    read(aws, located=False)
    stub_calls(aws.stub(), plan)
    read_cors(aws, [rule])
    result = apply_plan(plan, aws.s3(REGION), ACCOUNT, settings=S)
    assert result.status == "done", result.message
    aws.stub().assert_no_pending_responses()
    # Asked again: nothing to do.
    read(aws, [rule])
    assert not plan_cors(aws, ACCOUNT, S, BUCKET, "read", [APP, "https://admin.example.com"]).calls


@pytest.mark.parametrize("shape,methods", [("upload", ["PUT"]), ("read-upload", ["GET", "PUT", "HEAD"])])
def test_shapes_allow_only_get_put_head(aws, shape, methods):
    read(aws)
    plan = plan_cors(aws, ACCOUNT, S, BUCKET, shape, [APP])
    assert plan.calls[0].parameters["CORSConfiguration"]["CORSRules"][0]["AllowedMethods"] == methods


def test_off_deletes_cors(aws):
    rule = cors_rule([APP], "read", 3600)
    read(aws, [rule])
    plan = plan_cors(aws, ACCOUNT, S, BUCKET, "off")
    assert [c.operation for c in plan.calls] == ["DeleteBucketCors"] and plan.expected == {"cors": []}
    assert not needs_name(plan)
    aws.stub().add_response("get_bucket_location", {}, owner(BASE))
    read(aws, [rule], located=False)
    stub_calls(aws.stub(), plan)
    read_cors(aws, [])
    assert apply_plan(plan, aws.s3(REGION), ACCOUNT, settings=S).ok
    aws.stub().assert_no_pending_responses()


@pytest.mark.parametrize("origin", ["*", "http://app.example.com", "https://*.example.com",
                                    "https://app.example.com/path", "app.example.com", "https://app",
                                    "https://app.example.com:443/x", "ftp://app.example.com"])
def test_unsafe_origins_refused(origin):
    with pytest.raises(PlanRefused):
        check_origins([origin], S)


def test_localhost_and_ports_allowed():
    assert check_origins(["http://localhost:3000", "https://app.example.com:8443", "http://127.0.0.1"], S) == [
        "http://localhost:3000", "https://app.example.com:8443", "http://127.0.0.1"]
    with pytest.raises(PlanRefused):
        check_origins([f"https://a{i}.example.com" for i in range(21)], S)


def test_any_origin_needs_the_setting_and_the_name(aws):
    with pytest.raises(PlanRefused, match="cors_any_origin"):
        check_origins(["*"], S)
    open_ = from_dict({"cors_any_origin": True})
    with pytest.raises(PlanRefused, match="alone"):
        check_origins(["*", APP], open_)
    read(aws)
    plan = plan_cors(aws, ACCOUNT, open_, BUCKET, "read", ["*"])
    assert needs_name(plan) and any("typed back" in n for n in plan.notes)
    result = apply_plan(plan, aws.s3(REGION), ACCOUNT, settings=open_)
    assert result.status == "refused" and "typed back" in result.message


def test_hand_made_rules_are_shown_and_replaced_only_with_the_name(aws):
    read(aws, HAND_MADE)
    plan = plan_cors(aws, ACCOUNT, S, BUCKET, "read", [APP])
    assert needs_name(plan)
    assert any("not made by this tool" in n and "GET/POST/DELETE from any website (*)" in n for n in plan.notes)
    assert apply_plan(plan, aws.s3(REGION), ACCOUNT, settings=S).status == "refused"
    aws.stub().add_response("get_bucket_location", {}, owner(BASE))
    read(aws, HAND_MADE, located=False)
    stub_calls(aws.stub(), plan)
    read_cors(aws, plan.expected["cors"])
    assert apply_plan(plan, aws.s3(REGION), ACCOUNT, settings=S, confirm=BUCKET).ok


def test_apply_refuses_when_cors_changed_since_the_plan(aws):
    read(aws)
    plan = plan_cors(aws, ACCOUNT, S, BUCKET, "read", [APP])
    aws.stub().add_response("get_bucket_location", {}, owner(BASE))
    read(aws, [{"ID": RULE_ID, "AllowedOrigins": ["https://other.example.com"], "AllowedMethods": ["GET"]}],
         located=False)
    result = apply_plan(plan, aws.s3(REGION), ACCOUNT, settings=S)
    assert result.status == "refused" and "changed after the plan" in result.message
    aws.stub().assert_no_pending_responses()


def test_cors_calls_only_in_cors_plans(aws):
    sneaky = Plan(BUCKET, REGION, ACCOUNT, {}, (Call("PutBucketCors", {"Bucket": BUCKET}, "sneak"),), {}, action="change")
    assert apply_plan(sneaky, aws.s3(REGION), ACCOUNT).status == "refused"
    mixed = Plan(BUCKET, REGION, ACCOUNT, {"shape": "off", "origins": []},
                 (Call("PutBucketPolicy", {"Bucket": BUCKET}, "mixed"),), {}, action="cors")
    assert apply_plan(mixed, aws.s3(REGION), ACCOUNT).status == "refused"


def test_unmanaged_bucket_and_missing_origins_refused(aws):
    with pytest.raises(PlanRefused, match="at least one"):
        plan_cors(aws, ACCOUNT, S, BUCKET, "read", [])
    with pytest.raises(PlanRefused, match="one of"):
        plan_cors(aws, ACCOUNT, S, BUCKET, "write", [APP])
    read(aws, tags={"TagSet": []})
    with pytest.raises(PlanRefused, match="managed bucket"):
        plan_cors(aws, ACCOUNT, S, BUCKET, "read", [APP])


def test_settings_checked():
    assert from_dict({"cors_max_age_seconds": 600}).cors_max_age_seconds == 600
    for bad in (-1, 86_401, True):
        with pytest.raises(SettingsError):
            from_dict({"cors_max_age_seconds": bad})


def test_describe_for_the_bucket_page():
    assert describe_cors([]) == "off"
    assert describe_cors([cors_rule([APP], "read", 3600)]) == f"read from {APP}"


def test_cli_dry_run_and_saved_plan(aws, tmp_path):
    read(aws)
    out = io.StringIO()
    path = tmp_path / "cors.json"
    assert cli.main(["cors", BUCKET, "read-upload", APP, "--details", "--plan-file", str(path)], aws=aws, out=out) == 0
    text = out.getvalue()
    assert text.startswith(f"CORS for {BUCKET}") and "PutBucketCors" in text and "Dry run" in text
    assert Plan.read(path).action == "cors"


def test_console_form_and_plan(aws, tmp_path):
    tool = BucketsTool(S, aws, State(tmp_path / "state"))
    person = Person("pat")
    form = tool.form("s3_bucket_cors", {"bucket": BUCKET}, person)
    assert [f["key"] for f in form["fields"]] == ["shape", "origins"]
    read(aws)
    doc = tool.plan({"type": "s3_bucket", "action": "cors", "bucket": BUCKET,
                     "fields": {"shape": "read", "origins": APP}}, person)
    assert "PutBucketCors" in json.dumps(doc)
