"""E4 Backups: an opt-in AWS Backup plan per bucket, with its cost in the plan (offline, stubbed)."""

import io
import json

import pytest

from conftest import ACCOUNT, owner
from tidewater_s3 import cli
from tidewater_s3.apply import apply_plan, needs_name
from tidewater_s3.backups import NEW_PLAN, SCHEDULES, backup_plan, plan_backup, plan_name
from tidewater_s3.plan import Plan
from tidewater_s3.recipe import BucketRequest, PlanRefused, build_plan
from tidewater_s3.settings import SettingsError, from_dict
from tidewater_s3.setup import BACKUP_POLICIES, plan_setup, role_policy

REGION = "us-east-1"
ROLE = f"arn:aws:iam::{ACCOUNT}:role/tidewater-buckets-backup"
S = from_dict({"backup_role_arn": ROLE})
BASE = build_plan(BucketRequest("sales", "reports", "dev", "internal", 90, REGION), S, ACCOUNT)
BUCKET = BASE.bucket
ARN = f"arn:aws:s3:::{BUCKET}"
TAGS = {"TagSet": [{"Key": k, "Value": v} for k, v in BASE.expected["tags"].items()]}


def bucket(aws, located=True, versioning="Enabled"):
    """Answer the bucket's reads: where it is, its tags and (turning backups on) its versioning."""
    stub = aws.stub()
    if located:
        stub.add_response("get_bucket_location", {}, owner(BASE))
    stub.add_response("get_bucket_tagging", TAGS, owner(BASE))
    if versioning:
        stub.add_response("get_bucket_versioning", {"Status": versioning}, owner(BASE))


def existing(aws, schedule="daily", days=35, role=ROLE, plan_id="p1"):
    """Answer find(): a backup plan with one rule and one selection (or none when schedule is None)."""
    b = aws.stubber("backup")
    if schedule is None:
        b.add_response("list_backup_plans", {"BackupPlansList": []}, {})
        return
    b.add_response("list_backup_plans", {"BackupPlansList": [
        {"BackupPlanName": "someone-else", "BackupPlanId": "zz"},
        {"BackupPlanName": plan_name(BUCKET), "BackupPlanId": plan_id}]}, {})
    b.add_response("get_backup_plan", {"BackupPlan": {"BackupPlanName": plan_name(BUCKET), "Rules": [
        {"RuleName": schedule, "TargetBackupVaultName": "tidewater-buckets",
         "ScheduleExpression": SCHEDULES[schedule], "Lifecycle": {"DeleteAfterDays": days}}]}},
        {"BackupPlanId": plan_id})
    b.add_response("list_backup_selections", {"BackupSelectionsList": [{"SelectionId": "s1"}]},
                   {"BackupPlanId": plan_id})
    b.add_response("get_backup_selection", {"BackupSelection": {
        "SelectionName": "bucket", "IamRoleArn": role, "Resources": [ARN]}},
        {"BackupPlanId": plan_id, "SelectionId": "s1"})


def test_turn_on_shows_cost_and_applies_with_the_new_plan_id(aws):
    bucket(aws)
    existing(aws, None)
    plan = plan_backup(aws, ACCOUNT, S, BUCKET, "daily", 35, {"size_gb": 200.0})
    plan = Plan.from_dict(json.loads(json.dumps(plan.to_dict())))
    assert [c.operation for c in plan.calls] == ["CreateBackupPlan", "CreateBackupSelection"]
    assert all(c.service == "backup" for c in plan.calls)
    rule = plan.calls[0].parameters["BackupPlan"]["Rules"][0]
    assert rule["Lifecycle"] == {"DeleteAfterDays": 35} and rule["ScheduleExpression"] == SCHEDULES["daily"]
    assert plan.calls[1].parameters["BackupPlanId"] == NEW_PLAN
    assert plan.calls[1].parameters["BackupSelection"]["Resources"] == [ARN]
    assert any("$10.00/month" in n and "200 GB" in n for n in plan.notes)
    assert not needs_name(plan)

    bucket(aws)
    bucket(aws, located=False)
    existing(aws, None)
    b = aws.stubber("backup")
    b.add_response("create_backup_plan", {"BackupPlanId": "p9"}, plan.calls[0].parameters)
    b.add_response("create_backup_selection", {"SelectionId": "s1"},
                   {**plan.calls[1].parameters, "BackupPlanId": "p9"})
    existing(aws, "daily", 35, plan_id="p9")
    result = apply_plan(plan, aws.s3(REGION), ACCOUNT, settings=S, target_for=aws.client)
    assert result.status == "done", result.message
    assert [c["operation"] for c in result.calls] == ["CreateBackupPlan", "CreateBackupSelection"]
    b.assert_no_pending_responses()


def test_change_updates_only_the_rule_and_cost_unknown_without_overview(aws):
    bucket(aws)
    existing(aws, "daily", 35)
    plan = plan_backup(aws, ACCOUNT, S, BUCKET, "weekly", 90)
    assert [c.operation for c in plan.calls] == ["UpdateBackupPlan"]
    assert plan.calls[0].parameters["BackupPlanId"] == "p1"
    assert any("no monthly figure" in n for n in plan.notes)
    bucket(aws)
    existing(aws, "weekly", 90)
    assert plan_backup(aws, ACCOUNT, S, BUCKET, "weekly", 90).calls == ()


def test_a_selection_changed_by_hand_is_replaced(aws):
    bucket(aws)
    existing(aws, "daily", 35, role=f"arn:aws:iam::{ACCOUNT}:role/other")
    plan = plan_backup(aws, ACCOUNT, S, BUCKET, "daily", 35)
    assert [c.operation for c in plan.calls] == ["DeleteBackupSelection", "CreateBackupSelection"]


def test_off_needs_the_name_and_keeps_recovery_points(aws):
    bucket(aws, versioning=None)
    existing(aws)
    plan = plan_backup(aws, ACCOUNT, S, BUCKET, "off")
    assert [c.operation for c in plan.calls] == ["DeleteBackupSelection", "DeleteBackupPlan"]
    assert needs_name(plan)
    assert any("never deletes them" in n for n in plan.notes)
    assert apply_plan(plan, aws.s3(REGION), ACCOUNT, settings=S, target_for=aws.client).status == "refused"
    bucket(aws, versioning=None)
    bucket(aws, located=False, versioning=None)
    existing(aws)
    b = aws.stubber("backup")
    b.add_response("delete_backup_selection", {}, {"BackupPlanId": "p1", "SelectionId": "s1"})
    b.add_response("delete_backup_plan", {}, {"BackupPlanId": "p1"})
    existing(aws, None)
    result = apply_plan(plan, aws.s3(REGION), ACCOUNT, settings=S, target_for=aws.client, confirm=BUCKET)
    assert result.status == "done", result.message


def test_apply_refuses_when_the_backup_plan_changed_since(aws):
    bucket(aws)
    existing(aws, None)
    plan = plan_backup(aws, ACCOUNT, S, BUCKET, "daily", 35)
    bucket(aws)
    bucket(aws, located=False)
    existing(aws, "daily", 7)
    result = apply_plan(plan, aws.s3(REGION), ACCOUNT, settings=S, target_for=aws.client)
    assert result.status == "refused" and result.calls == []


def test_backup_calls_only_in_backup_plans(aws):
    bucket(aws)
    existing(aws, None)
    plan = plan_backup(aws, ACCOUNT, S, BUCKET, "daily", 35)
    sneaky = Plan(**{**plan.__dict__, "action": "change"})
    assert apply_plan(sneaky, aws.s3(REGION), ACCOUNT, settings=S, target_for=aws.client).status == "refused"


@pytest.mark.parametrize("schedule,days,settings,field", [
    ("hourly", 35, S, "schedule"), ("daily", 0, S, "days"), ("daily", "x", S, "days"),
    ("daily", 35, from_dict({}), "backup_role_arn"),
    ("daily", 35, from_dict({"backup_role_arn": ROLE.replace(ACCOUNT, "1" * 12)}), "backup_role_arn")])
def test_refused(aws, schedule, days, settings, field):
    aws.stub().add_response("get_bucket_tagging", TAGS, owner(BASE))
    with pytest.raises(PlanRefused) as e:
        backup_plan(aws.s3(REGION), aws.client("backup", REGION), ACCOUNT, settings, BUCKET, REGION, schedule, days)
    assert field in e.value.problems


def test_unmanaged_bucket_refused(aws):
    aws.stub().add_response("get_bucket_tagging", {"TagSet": []}, owner(BASE))
    with pytest.raises(PlanRefused):
        backup_plan(aws.s3(REGION), aws.client("backup", REGION), ACCOUNT, S, BUCKET, REGION, "daily", 35)


def test_settings_checked():
    for bad in ({"backup_role_arn": "role/x"}, {"backup_vault": "a"}, {"backup_cents_per_gb_month": -1},
                {"backup_role_name": "bad name"}):
        with pytest.raises(SettingsError):
            from_dict(bad)


def test_setup_makes_backup_role_and_vaults_and_role_may_pass_it():
    s = from_dict({"regions": ["us-east-1", "eu-west-1"],
                   "kms_keys": {"eu-west-1": f"arn:aws:kms:eu-west-1:{ACCOUNT}:key/abc"}})
    plan = plan_setup(s, None, ACCOUNT, backups=True)
    ops = [(c.operation, c.region) for c in plan.calls]
    assert ("CreateBackupVault", "us-east-1") in ops and ("CreateBackupVault", "eu-west-1") in ops
    attached = [c.parameters["PolicyArn"] for c in plan.calls if c.operation == "AttachRolePolicy"]
    assert attached == list(BACKUP_POLICIES)
    eu = next(c for c in plan.calls if c.operation == "CreateBackupVault" and c.region == "eu-west-1")
    assert eu.parameters["EncryptionKeyArn"].endswith(":key/abc")
    trust = json.loads(next(c for c in plan.calls if c.operation == "CreateRole"
                            and c.parameters["RoleName"] == s.backup_role_name).parameters["AssumeRolePolicyDocument"])
    assert trust["Statement"][0]["Principal"] == {"Service": "backup.amazonaws.com"}
    assert plan.settings_lines["backup_role_arn"] == f"arn:aws:iam::{ACCOUNT}:role/{s.backup_role_name}"
    passing = next(st for st in role_policy(s)["Statement"] if st.get("Sid") == "PassBackupRole")
    assert passing["Condition"] == {"StringEquals": {"iam:PassedToService": "backup.amazonaws.com"}}
    assert passing["Resource"].endswith(":role/" + s.backup_role_name)


def test_cli_dry_run(aws, tmp_path):
    bucket(aws)
    existing(aws, None)
    settings = tmp_path / "s.toml"
    settings.write_text(f'backup_role_arn = "{ROLE}"\nstate_dir = "{tmp_path}"\n')
    out = io.StringIO()
    assert cli.main(["backup", BUCKET, "weekly", "--days", "60", "--details", "--settings", str(settings)], aws=aws, out=out) == 0
    text = out.getvalue()
    assert "Backups for" in text and "CreateBackupPlan" in text and "Cost:" in text and "Dry run" in text
