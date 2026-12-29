"""The role made smaller: backup plans only with the tool's tag, the Glue catalog only in the role's own
account, and seven statements of reads written as one. Nothing is added, and the role it replaces goes on working. Offline."""

from __future__ import annotations

import copy
import json
from dataclasses import replace

import enforced_role as ER
import pytest
from test_role_size import ONE_KEY, names
from test_setup_keeps_file_role import plan_with
from tidewater_s3 import policy_size, setup
from tidewater_s3.backups import plan_backup
from tidewater_s3.connect import tpl
from tidewater_s3.settings import Settings
from tidewater_s3.setup import allowed_actions, role_policy, setup_file_statements
from tidewater_toolkit import testing as kit

ACCOUNT, REGION, OTHER = ER.ACCOUNT, ER.REGION, ER.OTHER_ACCOUNT
ROLES = {"the setup file's": lambda: ER.file_role(), "setup's own": lambda: role_policy(tpl.settings_for(ACCOUNT, REGION))}
OURS = ["tidewater-s3", "tidewater-buckets"]
MAKES = ("backup:CreateBackupPlan", "backup:TagResource")
CHANGES = ("backup:UpdateBackupPlan", "backup:DeleteBackupPlan", "backup:DeleteBackupSelection")
CATALOG = ("glue:CreateCatalog", "glue:DeleteCatalog", "glue:GetCatalog")


def _any(sid: str, *actions: str) -> dict:
    return {"Sid": sid, "Effect": "Allow", "Resource": "*", "Action": list(actions)}


def older(role: dict) -> dict:
    """The same role as it was before this job, statement for statement and in its order."""
    out = []
    for st in copy.deepcopy(role["Statement"]):
        sid = st.get("Sid")
        if sid == "DirectoryTags":
            out += [_any("CheckEventTargets", "sqs:GetQueueUrl", "sns:GetTopicAttributes", "lambda:GetFunctionConcurrency",
                         "events:DescribeRule"),
                    _any("ListDirectoryBuckets", "s3express:ListAllMyDirectoryBuckets")]
        if sid == "ListAccessPoints":
            out.append(_any("ReadAccountPublicAccessBlock", "s3:GetAccountPublicAccessBlock"))
        if sid == "TableBuckets":
            out.append(_any("TableBucketsList", "s3tables:ListTableBuckets"))
        if sid == "LookUps":
            out += [_any("ListBuckets", "s3:ListAllMyBuckets"),
                    _any("ReadAccessFindings", "access-analyzer:GetFinding", "access-analyzer:ListAnalyzers", "access-analyzer:ListFindings")]
            continue
        if sid == "BucketBackupPlans":
            st["Action"] = sorted([*st["Action"], "backup:CreateBackupPlan", *CHANGES]) + ["backup:TagResource"]
        if sid in ("MakeBackupPlans", "ChangeOwnBackupPlans"):
            continue
        if sid in ("TablesAnalyticsCatalog", "TablesAnalyticsConnection"):
            one = isinstance(st["Resource"], str)
            wide = [":".join([*r.split(":")[:4], "*", *r.split(":")[5:]]) for r in ([st["Resource"]] if one else st["Resource"])]
            st["Resource"] = wide[0] if one else wide
        out.append(st)
        if sid == "ReadStorageNumbers":
            out.append(_any("ReadChangeHistory", "cloudtrail:LookupEvents"))
    return {**role, "Statement": out}


@pytest.mark.parametrize("which", list(ROLES))
def test_no_action_was_added_or_lost(which):
    role = ROLES[which]()
    assert allowed_actions(role) == allowed_actions(older(role)) and role != older(role)
    sids = [st["Sid"] for st in role["Statement"] if "Sid" in st]
    assert len(sids) == len(set(sids))


@pytest.mark.parametrize("which", list(ROLES))
def test_the_one_statement_of_reads_holds_what_the_seven_held(which):
    role = ROLES[which]()
    (reads,) = [st for st in role["Statement"] if st.get("Sid") == "LookUps"]
    seven = {"CheckEventTargets", "ListDirectoryBuckets", "ListBuckets", "ReadAccessFindings", "ReadAccountPublicAccessBlock",
             "ReadChangeHistory", "TableBucketsList"}
    before = [st for st in older(role)["Statement"] if st.get("Sid") in seven]
    assert {st["Sid"] for st in before} == seven and all(st["Resource"] == "*" and "Condition" not in st for st in before)
    assert sorted(reads["Action"]) == sorted(a for st in before for a in st["Action"])
    assert reads["Resource"] == "*" and set(reads) == {"Sid", "Effect", "Resource", "Action"}
    assert all(a.split(":")[1].startswith(("Get", "List", "Describe", "Lookup")) for a in reads["Action"])


@pytest.mark.parametrize("which", list(ROLES))
def test_a_backup_plan_is_made_changed_and_deleted_only_with_the_tools_tag(which):
    role = ROLES[which]()
    for actions, key in ((MAKES, "aws:RequestTag/ManagedBy"), (CHANGES, "aws:ResourceTag/ManagedBy")):
        for action in actions:
            for ours in OURS:
                assert ER.verdict(role, action, "*", {key: ours})[0] == "allowed", action
            for ctx in ({}, {key: "somebody-else"}):
                assert ER.verdict(role, action, "*", ctx)[0] == "missing", action
                assert ER.verdict(older(role), action, "*", ctx)[0] == "allowed", action       # what it takes away
    # Reading, and putting the bucket in the plan just made, have no limit (setup.role_policy says why).
    for op in ("ListBackupPlans", "GetBackupPlan", "ListBackupSelections", "GetBackupSelection", "CreateBackupSelection"):
        assert ER.verdict(role, f"backup:{op}", "*", {})[0] == "allowed", op


def test_a_mark_of_your_own_is_the_one_in_the_role_setup_writes():
    role = role_policy(Settings(managed_by="platform-team"), account=ACCOUNT)
    assert ER.verdict(role, "backup:UpdateBackupPlan", "*", {"aws:ResourceTag/ManagedBy": "platform-team"})[0] == "allowed"
    assert ER.verdict(role, "backup:UpdateBackupPlan", "*", {"aws:ResourceTag/ManagedBy": OURS[0]})[0] == "missing"


@pytest.mark.parametrize("which", list(ROLES))
def test_the_catalog_is_the_own_accounts(which):
    role = ROLES[which]()
    for action, ends in [(a, ("catalog", "catalog/s3tablescatalog", "catalog/s3tablescatalog/example")) for a in CATALOG] + [
            ("glue:PassConnection", ("connection/aws:s3tables",))]:
        for end in ends:
            assert ER.verdict(role, action, f"arn:aws:glue:{REGION}:{ACCOUNT}:{end}")[0] == "allowed", (action, end)
            assert ER.verdict(role, action, f"arn:aws:glue:{REGION}:{OTHER}:{end}")[0] == "missing", (action, end)
            assert ER.verdict(older(role), action, f"arn:aws:glue:{REGION}:{OTHER}:{end}")[0] == "allowed", (action, end)


def test_no_managed_bucket_loses_its_place_in_setups_own_role():
    every = names(400, 19)
    fit = setup.managed_that_fit(ONE_KEY, every, ACCOUNT)
    before = older(role_policy(ONE_KEY, fit, account=ACCOUNT))
    assert policy_size.size(role_policy(ONE_KEY, fit, account=ACCOUNT)) <= policy_size.size(before)


@pytest.mark.parametrize("setup_file", [True, False])
def test_a_role_in_the_older_form_is_known_and_setup_writes_todays(setup_file):
    s = Settings()
    today = role_policy(s, setup_file=setup_file, account=kit.ACCOUNT)
    assert setup_file_statements(older(today), kit.ACCOUNT).the_files is setup_file
    plan = plan_with(older(today), s)
    (put,) = [c for c in plan.calls if c.operation == "PutRolePolicy" and c.parameters["PolicyName"] == setup.POLICY_NAME]
    assert plan.blocked == [] and json.loads(put.parameters["PolicyDocument"]) == today
    assert plan.role_check == {"exists": True, "adds": [], "drops": []}


@pytest.mark.parametrize("which", ["today's role", "the role before this job"])
def test_backups_are_set_changed_and_turned_off_with_the_role_enforced(which):
    """The whole round on the made-up account, each call held against the role; and a plan somebody else made is left alone."""
    from tidewater_s3 import sample as SAMPLE
    made, tool, judge = ER.build(check=False)
    try:
        if which == "the role before this job":
            judge.role = older(judge.role)
        world, s = made.aws.world, made.settings
        s = s if s.backup_role_arn else replace(
            s, backup_role_arn=f"arn:aws:iam::{world.account}:role/{s.backup_role_name}")
        (plan,) = world.backup_plans.values()       # the one the made-up account starts with
        (selection,) = plan["selections"].values()
        bucket = selection["Resources"][0].removeprefix("arn:aws:s3:::")
        for schedule, days in (("off", None), ("daily", 35), ("weekly", 90), ("off", None)):
            since = len(judge.calls)
            SAMPLE._run(world, plan_backup(made.aws, world.account, s, bucket, schedule, days), s)
            asked = [c for c in judge.calls[since:] if c.get("service") == "backup"]
            assert asked and {c["verdict"] for c in asked} == {"allowed"}
        world.backup_plans["theirs"] = {"region": REGION, "BackupPlanName": "theirs", "body": {}, "selections": {}, "tags": {}}
        client = made.aws.client("backup", REGION)
        if which == "today's role":
            with pytest.raises(SAMPLE.SampleError):
                client.delete_backup_plan(BackupPlanId="theirs")
            assert "theirs" in world.backup_plans
        else:
            client.delete_backup_plan(BackupPlanId="theirs")
            assert "theirs" not in world.backup_plans
    finally:
        judge.on = False
        made.close()
