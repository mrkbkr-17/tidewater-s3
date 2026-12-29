"""E5: cost allocation tags (setup, dry run first) and savings tips from the kept numbers. Offline, made-up data."""

from __future__ import annotations

import io
import json
from datetime import datetime, timedelta, timezone

import pytest
from botocore.stub import ANY
from conftest import ACCOUNT
from test_b3 import NAME, NOW, check_doc, world  # noqa: F401 (fixture)
from test_b4 import SetupFake
from test_stats import answers
from tidewater_s3 import cli
from tidewater_s3 import stats as ST
from tidewater_s3 import tips as T
from tidewater_s3.settings import SettingsError, from_dict
from tidewater_s3.setup import SetupPlan, _plan_cost_tags, apply_setup, plan_setup

S = from_dict({})
NOW_DT = datetime.fromtimestamp(NOW, timezone.utc)
LIST = {"TagKeys": ["Owner", "Project"], "Type": "UserDefined"}


def run(argv, aws=None):
    out = io.StringIO()
    code = cli.main(argv, aws=aws, out=out, err=io.StringIO())
    return code, out.getvalue()


def entry(transitions=(), retention=365, name="b1"):
    return {"bucket": name, "region": "us-east-1", "status": "ok", "message": "m", "differences": [],
            "retention_days": retention, "transitions": list(transitions)}


def reading(standard=200.0, size=None, first=None, objects=1000, first_objects=1000, days=20):
    last = NOW_DT.date()
    return {"size_gb": size if size is not None else standard, "objects": objects, "region": "us-east-1",
            "standard_gb": standard, "standard_day": str(last),
            "first_day": str(last - timedelta(days=days)), "last_day": str(last),
            "first_size_gb": first if first is not None else standard, "first_objects": first_objects}


def stats(**per):
    return {"days": [], "size_gb": {}, "objects": [], "cost": [], "per_bucket": per, "requests": {}, "errors": []}


# ------------------------------------------------------------ the numbers behind the tips

def test_collect_keeps_each_buckets_first_reading():
    from conftest import FakeAws
    aws = FakeAws()
    stub = aws.stubber("cloudwatch", "us-east-1")
    stub.add_response("get_metric_data", answers(days=10), {"MetricDataQueries": ANY, "StartTime": ANY, "EndTime": ANY})
    st = ST.collect(lambda r: aws.client("cloudwatch", r), [{"bucket": NAME, "region": "us-east-1"}], NOW_DT)
    pb = st["per_bucket"][NAME]
    assert pb["first_size_gb"] == 1.1 and pb["first_objects"] == 100 and pb["last_day"] == str(NOW_DT.date())
    assert pb["first_day"] == str((NOW_DT - timedelta(days=9)).date())


# ------------------------------------------------------------ tips

def test_cold_data_in_standard_suggests_the_ia_preset_with_its_saving():
    found = T.tips(stats(b1=reading()), {"buckets": [entry()]}, S)
    assert [t["kind"] for t in found] == ["cold"]
    assert found[0]["saving"] == round(200 * (0.023 - 0.0125), 2)
    assert found[0]["how"] == "tw-s3 change b1 --transition ia --confirm b1"


@pytest.mark.parametrize("ent,read", [
    (entry(transitions=["STANDARD_IA:30"]), reading()),     # already moves
    (entry(retention=30), reading()),                       # gone before it could move
    (entry(), reading(standard=50.0)),                      # saving under a dollar
])
def test_no_cold_tip(ent, read):
    assert T.tips(stats(b1=read), {"buckets": [ent]}, S) == []


def test_a_bucket_from_an_old_check_without_the_tag_facts_gets_no_cold_tip():
    old = {k: v for k, v in entry().items() if k not in ("transitions", "retention_days")}
    assert T.tips(stats(b1=reading()), {"buckets": [old]}, S) == []


def test_growth_with_a_flat_object_count_points_at_old_versions():
    read = reading(standard=10.0, size=150.0, first=100.0, objects=1010)
    found = T.tips(stats(b1=read), {"buckets": [entry()]}, S)
    assert [t["kind"] for t in found] == ["old-versions"]
    assert found[0]["saving"] == round(50 * 0.023, 2) and "7 days" in found[0]["why"]
    assert "owner" in found[0]["how"]   # old_version_days is already short
    long = from_dict({"old_version_days": 90})
    assert "Keep earlier versions for" in T.tips(stats(b1=read), {"buckets": [entry()]}, long)[0]["how"]


@pytest.mark.parametrize("read", [
    reading(standard=10.0, size=150.0, first=100.0, objects=2000),          # more objects: new data
    reading(standard=10.0, size=150.0, first=100.0, days=5),                # too short a window
    reading(standard=10.0, size=110.0, first=100.0),                        # grew under 20 %
])
def test_no_old_version_tip(read):
    assert T.tips(stats(b1=read), {"buckets": [entry()]}, S) == []


def test_request_metrics_left_on_and_biggest_saving_first():
    found = T.tips(stats(b1=reading(), b2=reading(standard=1.0)), {"buckets": [entry(), entry(name="b2")]}, S,
                   metrics_on=["b2"])
    assert [(t["bucket"], t["kind"]) for t in found] == [("b2", "request-metrics"), ("b1", "cold")]
    assert T.total(found) == round(4.80 + 2.1, 2)
    assert T.tips(None, None, from_dict({"tip_min_saving_cents": 500}), metrics_on=["b2"]) == []


def test_buckets_no_longer_managed_are_left_out():
    assert T.tips(stats(gone=reading()), {"buckets": [entry()]}, S) == []


def test_tips_command_reads_only_the_state_folder(tmp_path):
    from tidewater_s3.state import State
    state = State(tmp_path)
    settings = tmp_path / "s.toml"
    settings.write_text(f'state_dir = "{tmp_path}"\n')
    code, out = run(["tips", "--settings", str(settings)])
    assert code == 0 and "no storage numbers kept yet" in out
    state.save_check(check_doc(entry()))
    state.save_stats(stats(b1=reading()))
    code, out = run(["tips", "--settings", str(settings), "--json"])
    doc = json.loads(out)
    assert code == 0 and doc["total_saving"] == 2.1 and doc["tips"][0]["kind"] == "cold"
    code, out = run(["tips", "--settings", str(settings)])
    assert "up to $2.10 a month" in out and "How: tw-s3 change b1" in out


def test_overview_and_bucket_page_show_the_tips(world):
    world.state.save_check(check_doc(entry(name=NAME)))
    world.state.save_stats(stats(**{NAME: reading()}))
    over = world.call("GET", "/v1/pages/overview")[1]
    cards = {c["label"]: c for c in over["cards"]}
    assert cards["Possible saving"]["value"] == 2.1
    # A saving tip is no failed health check: it stands under Possible saving, with its button.
    assert "Savings tips" not in {c["label"] for c in over["checks"]}
    saving = next(p for r in over["board"] for p in r["panels"] if p["key"] == "saving")
    assert saving["line"] == "1 tip" and saving["button"]["label"] == "See the tips"
    world.aws.account = None   # the page falls back to the last check
    detail = world.call("GET", f"/v1/pages/buckets/{NAME}")[1]
    assert any(f["label"] == "Savings tip" and "$2.10" in f["value"] for f in detail["facts"])


def test_overview_says_when_there_is_nothing_to_save(world):
    world.state.save_check(check_doc(entry(name=NAME, transitions=["STANDARD_IA:30"])))
    world.state.save_stats(stats(**{NAME: reading()}))
    over = world.call("GET", "/v1/pages/overview")[1]
    assert "Possible saving" not in {c["label"] for c in over["cards"]}
    saving = next(p for r in over["board"] for p in r["panels"] if p["key"] == "saving")
    assert saving["line"] == "Nothing to save found"


# ------------------------------------------------------------ cost allocation tags

def test_offline_setup_plans_turning_both_tags_on():
    plan = plan_setup(S, None, None, cost_tags=True)
    call = next(c for c in plan.calls if c.service == "ce")
    assert call.operation == "UpdateCostAllocationTagsStatus" and call.region == "us-east-1"
    assert call.parameters == {"CostAllocationTagsStatus": [{"TagKey": "Owner", "Status": "Active"},
                                                            {"TagKey": "Project", "Status": "Active"}]}


def billing(aws):
    plan = SetupPlan(ACCOUNT)
    _plan_cost_tags(plan, S, aws.client)
    return plan


def test_setup_reads_billing_and_plans_only_what_is_off():
    aws = SetupFake()
    aws.stubber("ce").add_response("list_cost_allocation_tags", {"CostAllocationTags": [
        {"TagKey": "Owner", "Type": "UserDefined", "Status": "Active"}]}, LIST)
    plan = billing(aws)
    assert not any(c.service == "ce" for c in plan.calls)
    assert "cost tag Owner: on in billing" in plan.already
    assert any("Project" in r and "not seen it" in r for r in plan.refused)

    aws = SetupFake()
    aws.stubber("ce").add_response("list_cost_allocation_tags", {"CostAllocationTags": [
        {"TagKey": "Owner", "Type": "UserDefined", "Status": "Active"},
        {"TagKey": "Project", "Type": "UserDefined", "Status": "Inactive"}]}, LIST)
    plan = billing(aws)
    ce = [c for c in plan.calls if c.service == "ce"]
    assert ce[0].parameters["CostAllocationTagsStatus"] == [{"TagKey": "Project", "Status": "Active"}]


def test_a_member_account_is_told_to_run_it_in_the_management_account():
    aws = SetupFake()
    aws.stubber("ce").add_client_error("list_cost_allocation_tags", service_error_code="AccessDeniedException",
                                       http_status_code=400, expected_params=LIST)
    plan = billing(aws)
    assert not any(c.service == "ce" for c in plan.calls)
    assert any("management account" in r for r in plan.refused)


def test_apply_stops_when_billing_turns_a_tag_down():
    plan = plan_setup(S, None, ACCOUNT, cost_tags=True)
    plan.calls = [c for c in plan.calls if c.service == "ce"]
    aws = SetupFake()
    aws.stubber("ce").add_response("update_cost_allocation_tags_status", {"Errors": [
        {"TagKey": "Project", "Code": "TagKeysNotFoundException", "Message": "made up"}]}, plan.calls[0].parameters)
    result = apply_setup(plan, aws.client, ACCOUNT)
    assert result.status == "failed" and "Project" in result.message and result.calls[0]["error"] == "TagKeysNotFoundException"
    aws = SetupFake()
    aws.stubber("ce").add_response("update_cost_allocation_tags_status", {"Errors": []}, plan.calls[0].parameters)
    assert apply_setup(plan, aws.client, ACCOUNT).status == "done"


def test_setup_command_dry_run_with_cost_tags():
    code, out = run(["setup", "--offline", "--cost-tags", "--details"])
    assert code == 0 and "UpdateCostAllocationTagsStatus" in out and "Dry run" in out


def test_cost_tag_settings_are_checked():
    assert from_dict({"cost_tags": ["Owner", "Environment"]}).cost_tags == ("Owner", "Environment")
    for bad in ({"cost_tags": ["aws:createdBy"]}, {"cost_tags": ["no,comma"]}, {"tip_growth_percent": 0},
                {"tip_min_saving_cents": -1}):
        with pytest.raises(SettingsError):
            from_dict(bad)
