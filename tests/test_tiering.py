"""S7 Intelligent-Tiering archive tiers and inventory reports. Offline: every client is stubbed."""

import io
import json

import pytest

from conftest import ACCOUNT, owner, stub_calls
from tidewater_s3 import cli
from tidewater_s3.apply import apply_plan, needs_name
from tidewater_s3.plan import Call, Plan
from tidewater_s3.recipe import BucketRequest, PlanRefused, build_plan
from tidewater_s3.settings import Settings, SettingsError, from_dict
from tidewater_s3.setup import plan_setup
from tidewater_s3.state import State
from tidewater_s3.tiering import (INVENTORY_FIELDS, INVENTORY_ID, TIERING_ID, describe_inventory, describe_tiering,
                                  inventory_statement, plan_inventory, plan_tiering, tiering_id)
from tidewater_s3.web import BucketsTool
from tidewater_toolkit import testing as kit
from tidewater_toolkit.serve import Person

REGION = "us-east-1"
LOG = "s3-access-logs-111122223333-us-east-1"
S = from_dict({"access_log_buckets": {REGION: LOG}})
BASE = build_plan(BucketRequest("sales", "reports", "dev", "internal", 90, REGION), S, ACCOUNT)
BUCKET = BASE.bucket
TAGS = {"TagSet": [{"Key": k, "Value": v} for k, v in BASE.expected["tags"].items()]}
HAND_TIERING = {"Id": "by-hand", "Status": "Enabled", "Filter": {"Prefix": "raw/"},
                "Tierings": [{"Days": 365, "AccessTier": "DEEP_ARCHIVE_ACCESS"}]}
LOG_POLICY = {"Version": "2012-10-17", "Statement": [inventory_statement(LOG, ACCOUNT, "inventory")]}


def roundtrip(plan):
    return Plan.from_dict(json.loads(json.dumps(plan.to_dict())))


def read_tiering(aws, configs=(), located=True, tags=TAGS):
    stub = aws.stub()
    if located:
        stub.add_response("get_bucket_location", {}, owner(BASE))
    stub.add_response("get_bucket_tagging", tags, owner(BASE))
    if tags is TAGS:
        stub.add_response("list_bucket_intelligent_tiering_configurations",
                          {"IsTruncated": False, "IntelligentTieringConfigurationList": list(configs)}, owner(BASE))


def read_inventory(aws, configs=(), located=True, policy=LOG_POLICY, tags=TAGS):
    stub = aws.stub()
    if located:
        stub.add_response("get_bucket_location", {}, owner(BASE))
    stub.add_response("get_bucket_tagging", tags, owner(BASE))
    if tags is not TAGS:
        return
    stub.add_response("list_bucket_inventory_configurations",
                      {"IsTruncated": False, "InventoryConfigurationList": list(configs)}, owner(BASE))
    if policy is None:
        return
    if policy == "missing":
        stub.add_client_error("get_bucket_policy", service_error_code="NoSuchBucketPolicy", http_status_code=404,
                              expected_params={"Bucket": LOG, "ExpectedBucketOwner": ACCOUNT})
    else:
        stub.add_response("get_bucket_policy", {"Policy": json.dumps(policy)},
                          {"Bucket": LOG, "ExpectedBucketOwner": ACCOUNT})


# ------------------------------------------------------------ archive tiers

def test_archive_tiers_for_the_bucket_need_the_name_and_read_back(aws):
    read_tiering(aws)
    plan = roundtrip(plan_tiering(aws, ACCOUNT, S, BUCKET, "on"))
    assert plan.action == "tiering" and [c.operation for c in plan.calls] == ["PutBucketIntelligentTieringConfiguration"]
    config = plan.calls[0].parameters["IntelligentTieringConfiguration"]
    assert config == {"Id": TIERING_ID, "Status": "Enabled", "Tierings": [
        {"Days": 90, "AccessTier": "ARCHIVE_ACCESS"}, {"Days": 180, "AccessTier": "DEEP_ARCHIVE_ACCESS"}]}
    assert needs_name(plan) and any("cannot be read until" in n for n in plan.notes)
    assert any("stored in Intelligent-Tiering" in n for n in plan.notes)
    refused = apply_plan(plan, aws.s3(REGION), ACCOUNT, settings=S)
    assert refused.status == "refused" and "typed back" in refused.message
    aws.stub().add_response("get_bucket_location", {}, owner(BASE))
    read_tiering(aws, located=False)
    stub_calls(aws.stub(), plan)
    aws.stub().add_response("list_bucket_intelligent_tiering_configurations",
                            {"IsTruncated": False, "IntelligentTieringConfigurationList": [config]}, owner(BASE))
    result = apply_plan(plan, aws.s3(REGION), ACCOUNT, settings=S, confirm=BUCKET)
    assert result.status == "done", result.message
    aws.stub().assert_no_pending_responses()
    read_tiering(aws, [config])
    assert not plan_tiering(aws, ACCOUNT, S, BUCKET, "on").calls


def test_folder_gets_its_own_id_and_filter_and_only_the_tiers_asked(aws):
    read_tiering(aws, [HAND_TIERING])
    plan = plan_tiering(aws, ACCOUNT, S, BUCKET, "on", "/raw/2026", deep_days=200)
    config = plan.calls[0].parameters["IntelligentTieringConfiguration"]
    assert config["Id"] == tiering_id("raw/2026/") != TIERING_ID and config["Id"].startswith(TIERING_ID + "-")
    assert len(config["Id"]) <= 64
    assert config["Filter"] == {"Prefix": "raw/2026/"}
    assert config["Tierings"] == [{"Days": 200, "AccessTier": "DEEP_ARCHIVE_ACCESS"}]
    assert any("made by hand (by-hand)" in n for n in plan.notes)


def test_overlapping_tool_scopes_refused(aws):
    whole = {"Id": TIERING_ID, "Status": "Enabled", "Tierings": [{"Days": 90, "AccessTier": "ARCHIVE_ACCESS"}]}
    read_tiering(aws, [whole])
    with pytest.raises(PlanRefused, match="overlaps"):
        plan_tiering(aws, ACCOUNT, S, BUCKET, "on", "raw")


@pytest.mark.parametrize("archive,deep,key", [(89, None, "archive_days"), (731, None, "archive_days"),
                                              (None, 179, "deep_days"), (200, 200, "deep_days"),
                                              (True, None, "archive_days")])
def test_bad_days_refused_before_aws(archive, deep, key):
    with pytest.raises(PlanRefused) as e:
        plan_tiering(None, ACCOUNT, S, BUCKET, "on", archive_days=archive, deep_days=deep)
    assert key in e.value.args[0]


def test_bad_folder_and_choice_refused():
    with pytest.raises(PlanRefused):
        plan_tiering(None, ACCOUNT, S, BUCKET, "on", "raw/*")
    with pytest.raises(PlanRefused):
        plan_tiering(None, ACCOUNT, S, BUCKET, "maybe")


def test_off_deletes_only_the_tools_config_without_the_name(aws):
    mine = {"Id": TIERING_ID, "Status": "Enabled", "Tierings": [{"Days": 90, "AccessTier": "ARCHIVE_ACCESS"}]}
    read_tiering(aws, [mine, HAND_TIERING])
    plan = plan_tiering(aws, ACCOUNT, S, BUCKET, "off")
    assert [(c.operation, c.parameters["Id"]) for c in plan.calls] == [
        ("DeleteBucketIntelligentTieringConfiguration", TIERING_ID)]
    assert not needs_name(plan) and plan.expected == {"tiering": None}
    aws.stub().add_response("get_bucket_location", {}, owner(BASE))
    read_tiering(aws, [mine, HAND_TIERING], located=False)
    stub_calls(aws.stub(), plan)
    aws.stub().add_response("list_bucket_intelligent_tiering_configurations",
                            {"IsTruncated": False, "IntelligentTieringConfigurationList": [HAND_TIERING]}, owner(BASE))
    assert apply_plan(plan, aws.s3(REGION), ACCOUNT, settings=S).ok
    read_tiering(aws)
    assert not plan_tiering(aws, ACCOUNT, S, BUCKET, "off").calls


def test_apply_refuses_when_tiering_changed_since_the_plan(aws):
    read_tiering(aws)
    plan = plan_tiering(aws, ACCOUNT, S, BUCKET, "on")
    aws.stub().add_response("get_bucket_location", {}, owner(BASE))
    read_tiering(aws, [HAND_TIERING], located=False)
    result = apply_plan(plan, aws.s3(REGION), ACCOUNT, settings=S, confirm=BUCKET)
    assert result.status == "refused" and "changed after the plan" in result.message


def test_unmanaged_bucket_refused(aws):
    read_tiering(aws, tags={"TagSet": []})
    with pytest.raises(PlanRefused, match="managed bucket"):
        plan_tiering(aws, ACCOUNT, S, BUCKET, "on")


def test_describe_tiering():
    assert describe_tiering([]) == "off"
    mine = {"Id": TIERING_ID, "Status": "Enabled", "Tierings": [{"Days": 90, "AccessTier": "ARCHIVE_ACCESS"}]}
    assert describe_tiering([mine]) == "on: archive after 90 days (whole bucket)"
    assert describe_tiering([HAND_TIERING]) == "on: deep archive after 365 days (folder raw/) (not made by this tool)"


# ------------------------------------------------------------ inventory

def test_weekly_inventory_to_the_log_bucket_and_read_back(aws):
    read_inventory(aws)
    plan = roundtrip(plan_inventory(aws, ACCOUNT, S, BUCKET, "weekly", overview={"objects": 4_000_000}))
    assert plan.action == "inventory" and [c.operation for c in plan.calls] == ["PutBucketInventoryConfiguration"]
    config = plan.calls[0].parameters["InventoryConfiguration"]
    assert config["Destination"]["S3BucketDestination"] == {
        "AccountId": ACCOUNT, "Bucket": f"arn:aws:s3:::{LOG}", "Format": "CSV", "Prefix": "inventory",
        "Encryption": {"SSES3": {}}}
    assert config["Schedule"] == {"Frequency": "Weekly"} and config["IncludedObjectVersions"] == "Current"
    assert config["OptionalFields"] == list(INVENTORY_FIELDS) and config["IsEnabled"] is True
    assert not needs_name(plan)
    assert any("$0.04 a month" in n for n in plan.notes)   # 4 million objects x $0.0025 x 4.35 runs
    assert any(f"s3://{LOG}/inventory/{BUCKET}/{INVENTORY_ID}/" in n for n in plan.notes)
    aws.stub().add_response("get_bucket_location", {}, owner(BASE))
    read_inventory(aws, located=False)
    stub_calls(aws.stub(), plan)
    aws.stub().add_response("list_bucket_inventory_configurations",
                            {"IsTruncated": False, "InventoryConfigurationList": [config]}, owner(BASE))
    result = apply_plan(plan, aws.s3(REGION), ACCOUNT, settings=S)
    assert result.status == "done", result.message
    aws.stub().assert_no_pending_responses()
    read_inventory(aws, [config])
    assert not plan_inventory(aws, ACCOUNT, S, BUCKET, "weekly").calls


def test_daily_all_versions(aws):
    read_inventory(aws)
    config = plan_inventory(aws, ACCOUNT, S, BUCKET, "daily", "all").calls[0].parameters["InventoryConfiguration"]
    assert config["Schedule"] == {"Frequency": "Daily"} and config["IncludedObjectVersions"] == "All"


def test_inventory_needs_a_log_bucket_that_lets_s3_write(aws):
    with pytest.raises(PlanRefused, match="no access-log bucket"):
        read_inventory(aws, policy=None)
        plan_inventory(aws, ACCOUNT, Settings(), BUCKET, "daily")
    aws.stub().assert_no_pending_responses()
    read_inventory(aws, policy="missing")
    with pytest.raises(PlanRefused, match="setup --log-buckets"):
        plan_inventory(aws, ACCOUNT, S, BUCKET, "daily")
    logs_only = {"Statement": [{"Effect": "Allow", "Principal": {"Service": "logging.s3.amazonaws.com"},
                                "Action": "s3:PutObject", "Resource": f"arn:aws:s3:::{LOG}/*"}]}
    read_inventory(aws, policy=logs_only)
    with pytest.raises(PlanRefused, match="does not let S3 write"):
        plan_inventory(aws, ACCOUNT, S, BUCKET, "daily")


def test_inventory_off_leaves_hand_made_reports(aws):
    hand = {"Id": "by-hand", "IsEnabled": True, "IncludedObjectVersions": "All", "Schedule": {"Frequency": "Daily"},
            "Destination": {"S3BucketDestination": {"Bucket": "arn:aws:s3:::elsewhere", "Format": "ORC"}}}
    mine = {"Id": INVENTORY_ID, "IsEnabled": True, "IncludedObjectVersions": "Current",
            "Schedule": {"Frequency": "Weekly"},
            "Destination": {"S3BucketDestination": {"Bucket": f"arn:aws:s3:::{LOG}", "Format": "CSV",
                                                    "Prefix": "inventory"}}}
    read_inventory(aws, [hand, mine], policy=None)
    plan = plan_inventory(aws, ACCOUNT, S, BUCKET, "off")
    assert [(c.operation, c.parameters["Id"]) for c in plan.calls] == [("DeleteBucketInventoryConfiguration", INVENTORY_ID)]
    assert any("not made by this tool" in n and "elsewhere" in n for n in plan.notes)
    assert describe_inventory([mine]) == f"weekly to {LOG}/inventory, CSV, current versions"


def test_inventory_frequency_checked_and_unmanaged_refused(aws):
    with pytest.raises(PlanRefused, match="one of"):
        plan_inventory(None, ACCOUNT, S, BUCKET, "hourly")
    with pytest.raises(PlanRefused, match="one of"):
        plan_inventory(None, ACCOUNT, S, BUCKET, "daily", "some")
    read_inventory(aws, tags={"TagSet": []})
    with pytest.raises(PlanRefused, match="managed bucket"):
        plan_inventory(aws, ACCOUNT, S, BUCKET, "daily")


# ------------------------------------------------------------ guards, setup, settings, CLI, console

@pytest.mark.parametrize("action,op", [("change", "PutBucketIntelligentTieringConfiguration"),
                                       ("cors", "PutBucketInventoryConfiguration"),
                                       ("tiering", "PutBucketInventoryConfiguration"),
                                       ("inventory", "DeleteBucketIntelligentTieringConfiguration"),
                                       ("tiering", "PutBucketPolicy")])
def test_calls_only_in_their_own_plans(aws, action, op):
    sneaky = Plan(BUCKET, REGION, ACCOUNT, {"choice": "off", "folder": "", "frequency": "off", "shape": "off",
                                            "origins": []},
                  (Call(op, {"Bucket": BUCKET}, "sneak"),), {}, action=action)
    assert apply_plan(sneaky, aws.s3(REGION), ACCOUNT, confirm=BUCKET).status == "refused"


class SetupFake(kit.FakeAws):
    def __init__(self):
        from tidewater_s3.setup import SETUP_ALLOWED
        super().__init__(ACCOUNT, allow=SETUP_ALLOWED)


def test_setup_adds_the_inventory_statement_to_an_older_log_bucket():
    aws = SetupFake()
    s = from_dict({"regions": [REGION]})
    s3 = aws.stubber("s3", REGION)
    s3.add_response("get_bucket_tagging", {"TagSet": [{"Key": "ManagedBy", "Value": "tidewater-buckets/setup"}]},
                    {"Bucket": LOG, "ExpectedBucketOwner": ACCOUNT})
    old = {"Version": "2012-10-17", "Statement": [{"Sid": "S3ServerAccessLogs", "Effect": "Allow"}]}
    s3.add_response("get_bucket_policy", {"Policy": json.dumps(old)}, {"Bucket": LOG, "ExpectedBucketOwner": ACCOUNT})
    from tidewater_s3.setup import _plan_log_bucket, SetupPlan
    plan = SetupPlan(ACCOUNT)
    assert _plan_log_bucket(plan, s, aws.client, ACCOUNT, REGION) == LOG
    (call,) = plan.calls
    assert call.operation == "PutBucketPolicy" and call.region == REGION
    statements = json.loads(call.parameters["Policy"])["Statement"]
    assert statements[0]["Sid"] == "S3ServerAccessLogs" and statements[1] == inventory_statement(LOG, ACCOUNT, "inventory")


def test_setup_leaves_a_log_bucket_it_did_not_make():
    aws = SetupFake()
    s = from_dict({"regions": [REGION], "access_log_buckets": {REGION: "my-logs"}})
    aws.stubber("s3", REGION).add_response("get_bucket_tagging", {"TagSet": []},
                                           {"Bucket": "my-logs", "ExpectedBucketOwner": ACCOUNT})
    from tidewater_s3.setup import _plan_inventory_writes, SetupPlan
    plan = SetupPlan(ACCOUNT)
    _plan_inventory_writes(plan, s, aws.client, ACCOUNT, REGION, "my-logs", named=True)
    assert plan.calls == []
    assert any("not made by this setup" in a and "inventory" in a for a in plan.already)


def test_new_log_bucket_policy_lets_s3_write_inventory():
    plan = plan_setup(from_dict({"regions": [REGION]}), None, ACCOUNT, log_buckets=True)
    policy = next(json.loads(c.parameters["Policy"]) for c in plan.calls if c.operation == "PutBucketPolicy")
    assert any(st.get("Sid") == "S3InventoryReports" and st["Resource"].endswith("/inventory/*")
               for st in policy["Statement"])


def test_settings_checked():
    s = from_dict({"tiering_archive_days": 120, "tiering_deep_days": 365, "inventory_prefix": "reports"})
    assert (s.tiering_archive_days, s.tiering_deep_days, s.inventory_prefix) == (120, 365, "reports")
    for bad in ({"tiering_archive_days": 30}, {"tiering_deep_days": 900}, {"tiering_archive_days": 300},
                {"inventory_prefix": "a/b"}, {"inventory_prefix": ""}):
        with pytest.raises(SettingsError):
            from_dict(bad)


def test_cli_dry_runs(aws, tmp_path):
    read_tiering(aws)
    out = io.StringIO()
    path = tmp_path / "t.json"
    argv = ["tiering", BUCKET, "on", "--archive", "120", "--plan-file", str(path),
            "--settings", str(_settings_file(tmp_path))]
    assert cli.main(argv, aws=aws, out=out) == 0
    assert out.getvalue().startswith(f"Archive tiers for {BUCKET}") and "Dry run" in out.getvalue()
    assert Plan.read(path).calls[0].parameters["IntelligentTieringConfiguration"]["Tierings"] == [
        {"Days": 120, "AccessTier": "ARCHIVE_ACCESS"}]
    read_inventory(aws)
    out = io.StringIO()
    argv = ["inventory", BUCKET, "daily", "--details", "--settings", str(_settings_file(tmp_path))]
    assert cli.main(argv, aws=aws, out=out) == 0
    assert out.getvalue().startswith(f"Inventory for {BUCKET}") and "PutBucketInventoryConfiguration" in out.getvalue()


def _settings_file(tmp_path):
    path = tmp_path / "settings.toml"
    path.write_text(f'state_dir = "{tmp_path / "state"}"\n[access_log_buckets]\n"{REGION}" = "{LOG}"\n')
    return path


def test_console_forms_and_plans(aws, tmp_path):
    tool = BucketsTool(S, aws, State(tmp_path / "state"))
    person = Person("pat")
    form = tool.form("s3_bucket_tiering", {"bucket": BUCKET}, person)
    assert [f["key"] for f in form["fields"]] == ["choice", "folder", "archive_days", "deep_days"]
    form = tool.form("s3_bucket_inventory", {"bucket": BUCKET}, person)
    assert [f["key"] for f in form["fields"]] == ["frequency", "versions"]
    read_tiering(aws)
    doc = tool.plan({"type": "s3_bucket", "action": "tiering", "bucket": BUCKET,
                     "fields": {"choice": "on", "archive_days": "", "deep_days": "400"}}, person)
    assert '"Days": 400' in json.dumps(doc) and "ARCHIVE_ACCESS\"" not in json.dumps(doc).replace("DEEP_ARCHIVE_ACCESS", "")
    read_inventory(aws)
    doc = tool.plan({"type": "s3_bucket", "action": "inventory", "bucket": BUCKET,
                     "fields": {"frequency": "weekly"}}, person)
    assert "PutBucketInventoryConfiguration" in json.dumps(doc)
