"""S9 Size alerts: a size limit per bucket; over it the Overview and Needs you say so; nothing blocked. Offline."""

import io
import json

import pytest

from conftest import ACCOUNT, FakeAws, owner, stub_calls, stub_describe
from tidewater_s3 import cli
from tidewater_s3 import limits as L
from tidewater_s3.apply import apply_plan, needs_name
from tidewater_s3.change import plan_change
from tidewater_s3.check import check
from tidewater_s3.plan import Call, Plan
from tidewater_s3.recipe import BucketRequest, PlanRefused, build_plan
from tidewater_s3.settings import Settings, SettingsError, from_dict
from tidewater_s3.state import State
from tidewater_s3.web import BucketsTool, openapi_doc
from tidewater_toolkit import serve
from tidewater_toolkit.testing import SECRET, console_header

REGION = "us-east-1"
NOW = 1_800_000_000.0
S = Settings()
BASE = build_plan(BucketRequest("sales", "reports", "dev", "internal", 90, REGION), S, ACCOUNT)
BUCKET = BASE.bucket


def tags_of(plan):
    return {t["Key"]: t["Value"] for t in
            next(c for c in plan.calls if c.operation == "PutBucketTagging").parameters["Tagging"]["TagSet"]}


def tagged(gb):
    tags = {**BASE.expected["tags"], L.TAG_SIZE_LIMIT: str(gb)}
    return {"get_bucket_tagging": {"TagSet": [{"Key": k, "Value": v} for k, v in tags.items()]}}


def at(stub):
    stub.add_response("get_bucket_location", {}, owner(BASE))


def stats(**sizes):
    return {"per_bucket": {b: {"size_gb": gb, "objects": 10, "region": REGION} for b, gb in sizes.items()},
            "metrics_on": [], "days": [], "objects": [], "cost": [], "size_gb": {}, "requests": {}, "errors": []}


def check_doc(*entries):
    return {"clean": True, "managed": len(entries), "counts": {"ok": len(entries)}, "unmanaged_skipped": 0,
            "buckets": [{"region": REGION, "status": "ok", "message": "m", "differences": [], **e} for e in entries],
            "errors": []}


# ------------------------------------------------------------ the numbers

def test_parse_limit_takes_whole_gb_only():
    assert L.parse_limit("500") == 500 and L.parse_limit(7) == 7
    for bad in ("0", "-1", "1.5", "lots", "", None, True, 10_000_001, "9" * 12):
        assert L.parse_limit(bad) is None


def test_the_bucket_tag_wins_then_size_limits_then_size_limit_gb():
    s = from_dict({"size_limit_gb": 1000, "size_limits": {"bkt-b": 200}})
    assert L.limit_for("a", {"size_limit_gb": 50}, s) == (50, "bucket tag")
    assert L.limit_for("bkt-b", {}, s) == (200, "settings (size_limits)")
    assert L.limit_for("c", None, s) == (1000, "settings (size_limit_gb)")
    assert L.limit_for("c", None, S) == (None, "")


def test_sizes_over_near_ok_and_buckets_without_a_limit_or_a_number_left_out():
    s = from_dict({"size_limits": {"over": 100, "near": 100, "fine": 100, "nonum": 100}})
    found = L.sizes(stats(over=120.0, near=95.0, fine=10.0, free=5000.0),
                    check_doc(*({"bucket": b} for b in ("fine", "near", "over", "free", "nonum"))), s)
    assert [(a["bucket"], a["state"]) for a in found] == [("over", "over"), ("near", "near"), ("fine", "ok")]
    assert found[0]["percent"] == 120.0 and L.over(found) == found[:1]
    assert "1 bucket over its size limit, 1 near it" in L.text(found, "2026-12-15T02:30:00Z")
    assert "Nothing is blocked" in L.text(found, None)
    assert L.sizes(None, None, s) == []


def test_settings_are_checked():
    assert from_dict({"size_limit_gb": 0}).size_limit_gb == 0
    for bad in ({"size_limit_gb": -1}, {"size_limits": {"b": 0}}, {"size_warn_percent": 0},
                {"size_warn_percent": 101}, {"size_limit_gb": True}):
        with pytest.raises(SettingsError):
            from_dict(bad)


# ------------------------------------------------------------ the plan

def test_set_a_limit_is_one_tag_call_no_name_and_applies(aws):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, BASE)
    plan = Plan.from_dict(json.loads(json.dumps(L.plan_limit(aws.s3, ACCOUNT, S, BUCKET, 500).to_dict())))
    assert plan.action == "limit" and plan.request["limit_gb"] == 500
    assert [c.operation for c in plan.calls] == ["PutBucketTagging"]
    assert tags_of(plan)[L.TAG_SIZE_LIMIT] == "500" and tags_of(plan)["ManagedBy"] == S.managed_by
    assert not needs_name(plan) and any("nothing is blocked" in n for n in plan.notes)
    stub.assert_no_pending_responses()

    at(stub)
    stub_describe(stub, BASE)
    stub_calls(stub, plan)
    stub_describe(stub, BASE, change=tagged(500))
    result = apply_plan(plan, aws.s3(REGION), ACCOUNT, sleep=lambda s: None)
    assert result.status == "done", result.message
    stub.assert_no_pending_responses()


def test_other_drift_is_left_to_the_repair_plan(aws):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, BASE, change={"get_bucket_versioning": {"Status": "Suspended"}})
    plan = L.plan_limit(aws.s3, ACCOUNT, S, BUCKET, 10)
    assert [c.operation for c in plan.calls] == ["PutBucketTagging"] and set(plan.expected) == {"tags"}


def test_off_removes_the_tag_and_says_what_applies_instead(aws):
    s = from_dict({"size_limit_gb": 2000})
    stub = aws.stub()
    at(stub)
    stub_describe(stub, BASE, change=tagged(500))
    plan = L.plan_limit(aws.s3, ACCOUNT, s, BUCKET, None)
    assert L.TAG_SIZE_LIMIT not in tags_of(plan) and plan.request["limit_gb"] is None
    assert any("2,000 GB applies instead" in n for n in plan.notes)
    at(stub)
    stub_describe(stub, BASE)
    # Off when already off is nothing to do, like the other "off" plans.
    again = L.plan_limit(aws.s3, ACCOUNT, s, BUCKET, None)
    assert again.calls == () and again.notes == (
        "Nothing to do: it has no size limit of its own; the settings (size_limit_gb) limit of 2,000 GB applies.",)


def test_same_limit_again_is_nothing_to_do_and_other_plans_keep_the_tag(aws):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, BASE, change=tagged(500))
    assert L.plan_limit(aws.s3, ACCOUNT, S, BUCKET, 500).calls == ()
    at(stub)
    stub_describe(stub, BASE, change=tagged(500))
    change = plan_change(aws.s3, ACCOUNT, S, BUCKET, retention_days=30)
    assert tags_of(change)[L.TAG_SIZE_LIMIT] == "500"


def test_change_will_not_set_or_remove_the_limit_tag(aws):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, BASE)
    with pytest.raises(PlanRefused, match="tw-s3 limit"):
        plan_change(aws.s3, ACCOUNT, S, BUCKET, set_tags={L.TAG_SIZE_LIMIT: "5"})
    at(stub)
    stub_describe(stub, BASE, change=tagged(5))
    with pytest.raises(PlanRefused, match="tw-s3 limit NAME off"):
        plan_change(aws.s3, ACCOUNT, S, BUCKET, remove_tags=[L.TAG_SIZE_LIMIT])


def test_a_limit_plan_makes_only_tag_calls(aws):
    sneaky = Plan(BUCKET, REGION, ACCOUNT, {}, (Call("PutBucketVersioning", {
        "Bucket": BUCKET, "VersioningConfiguration": {"Status": "Suspended"}}, "x"),), {}, action="limit")
    result = apply_plan(sneaky, aws.s3(REGION), ACCOUNT)
    assert result.status == "refused" and "only sets the bucket's tags" in result.message


def test_check_reports_the_tag_limit(aws):
    stub = aws.stub()
    tags = tagged(500)["get_bucket_tagging"]
    stub.add_response("list_buckets", {"Buckets": [{"Name": BUCKET, "BucketRegion": REGION}]}, {"MaxBuckets": 1000})
    stub.add_response("get_bucket_tagging", tags, owner(BASE))
    stub_describe(stub, BASE, change=tagged(500))
    entry = check(aws.s3, ACCOUNT, S).buckets[0]
    assert entry["status"] == "ok" and entry["size_limit_gb"] == 500


# ------------------------------------------------------------ the service

@pytest.fixture
def world(tmp_path):
    aws = FakeAws()
    state = State(tmp_path / "state", clock=lambda: NOW)
    s = from_dict({"size_limits": {"other-bucket": 100}})
    tool = BucketsTool(s, aws, state, clock=lambda: NOW)
    service = serve.Service(tool, SECRET, tool_id="buckets", openapi_doc=openapi_doc(), clock=lambda: NOW)

    def call(method, path, body=None):
        data = json.dumps(body).encode() if body is not None else b""
        return service.handle(method, path, console_header(SECRET, "pat", (), "buckets", now=NOW), data)

    state.save_check(check_doc({"bucket": BUCKET, "size_limit_gb": 100}, {"bucket": "other-bucket"}))
    state.save_stats(stats(**{BUCKET: 150.0, "other-bucket": 95.0}))
    return state, call


def test_over_the_limit_shows_in_needs_you_with_the_limit_form(world):
    state, call = world
    items = call("GET", "/v1/needs")[1]["items"]
    assert [i["id"] for i in items] == [f"size:{BUCKET}"]
    item = items[0]
    assert "over its size limit" in item["title"] and "Nothing is blocked" in item["why"]
    assert "150.0 GB of 100 GB" in item["why"]
    assert item["action"]["form"] == f"/v1/forms/s3_bucket_limit?bucket={BUCKET}"
    assert call("POST", f"/v1/needs/size:{BUCKET}/answer", {"choice": "later"})[0] == 422
    assert call("POST", "/v1/needs/size:nope/answer", {"snooze_until": "2030-01-01T00:00:00Z"})[0] == 404
    code, doc = call("POST", f"/v1/needs/size:{BUCKET}/answer", {"snooze_until": "2030-01-01T00:00:00Z"})
    assert code == 200 and doc["status"] == "snoozed"
    assert call("GET", "/v1/needs")[1]["items"] == []


def test_the_overview_says_so(world):
    _, call = world
    d = call("GET", "/v1/pages/overview")[1]
    card = next(c for c in d["cards"] if c["label"] == "Over size limit")
    assert card["value"] == 1 and card["of"] == 2 and card["tone"] == "attention" and BUCKET in card["context"]
    chk = next(c for c in d["checks"] if c["label"] == "Size limits")
    assert chk["tone"] == "attention" and chk["line"] == "1 of 2 over their limit, 1 near it"
    assert "limit comes from the settings (size_limits)" in chk["details"]


def test_the_limit_form_and_a_bad_value(world):
    _, call = world
    code, form = call("GET", f"/v1/forms/s3_bucket_limit?bucket={BUCKET}")
    assert code == 200 and form["submit"]["plan"]["action"] == "limit"
    assert [f["key"] for f in form["fields"]] == ["limit_gb"]
    code, doc = call("POST", "/v1/plan", {"type": "s3_bucket", "action": "limit", "bucket": BUCKET,
                                          "fields": {"limit_gb": "lots"}})
    assert code == 422


def test_a_service_plan_and_apply_updates_the_kept_limit(tmp_path):
    aws = FakeAws()
    state = State(tmp_path / "state", clock=lambda: NOW)
    state.save_check(check_doc({"bucket": BUCKET, "size_limit_gb": 100, "retention_days": 90}))
    tool = BucketsTool(S, aws, state, clock=lambda: NOW)
    from tidewater_toolkit.serve import Person
    stub = aws.stub()
    at(stub)
    stub_describe(stub, BASE, change=tagged(100))
    doc = tool.plan({"type": "s3_bucket", "action": "limit", "bucket": BUCKET, "fields": {"limit_gb": "250"}},
                    Person("pat"))
    assert doc["confirm_name"] is None and doc["action"] == "limit"
    plan = Plan.from_dict(doc["plan"])
    at(stub)
    stub_describe(stub, BASE, change=tagged(100))
    stub_calls(stub, plan)
    stub_describe(stub, BASE, change=tagged(250))
    assert tool.apply({"plan": doc["plan"]}, Person("pat"))["status"] == "done"
    entry = state.entry(BUCKET)
    assert entry["size_limit_gb"] == 250 and entry["retention_days"] == 90
    assert "Set the size limit of" in state.activity()[-1]["what"]


# ------------------------------------------------------------ the command line

def test_cli_sizes_reads_only_the_state_folder(tmp_path):
    state = State(tmp_path / "state")
    state.save_check(check_doc({"bucket": BUCKET, "size_limit_gb": 100}))
    state.save_stats(stats(**{BUCKET: 150.0}))
    settings = tmp_path / "s.toml"
    settings.write_text(f'state_dir = "{tmp_path / "state"}"\n')
    out = io.StringIO()
    assert cli.main(["sizes", "--settings", str(settings)], out=out) == 0
    assert "1 bucket over its size limit" in out.getvalue() and "150.0 GB of 100 GB" in out.getvalue()
    out = io.StringIO()
    assert cli.main(["sizes", "--json", "--settings", str(settings)], out=out) == 0
    assert json.loads(out.getvalue())["over"] == 1


def test_cli_limit_dry_run_and_a_bad_value(aws):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, BASE)
    out = io.StringIO()
    assert cli.main(["limit", BUCKET, "500"], aws=aws, out=out) == 0
    assert out.getvalue().startswith(f"Size limit for {BUCKET}") and "Dry run" in out.getvalue()
    assert "--confirm" not in out.getvalue()
    out = io.StringIO()
    assert cli.main(["limit", BUCKET, "lots"], aws=aws, out=out, err=io.StringIO()) != 0
