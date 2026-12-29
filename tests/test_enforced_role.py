"""The judge that holds the setup file's role against the made-up AWS account (tests/enforced_role.py), and what a normal
install meets with it at the service's own door, with no console and no browser.
Offline: no AWS, no sign-in.

The browser walk (tests/test_press_b.py) needs a built console; this file runs everywhere. It holds the judge itself
(the role it reads, each kind of verdict, the conditions) and the two presses that started it: request numbers can be
turned on with the setup file's role, and what this install cannot do is not offered.
"""

from __future__ import annotations

import json
from dataclasses import replace

import enforced_role as ER
import pytest
import test_role_setup_file as AUDIT
from kept_people import who as who_is
from tidewater_s3 import denies
from tidewater_s3 import offered as OFFERED
from tidewater_s3.sample import SampleError
from tidewater_s3.settings import Settings
from tidewater_s3.web import S3Service, openapi_doc

ACCOUNT, REGION = ER.ACCOUNT, ER.REGION
BUCKET = "arn:aws:s3:::example-data"
KEY = f"arn:aws:kms:{REGION}:{ACCOUNT}:key/1234abcd"
ALIASED = {"kms:ResourceAliases": [Settings().kms_alias]}


@pytest.fixture(scope="module")
def install():
    """A normal install with the role enforced: (the service's handle, the judge)."""
    made, tool, judge = ER.build()
    service = S3Service(tool, None, open=True, tool_id=tool.s.plugin_id, openapi_doc=openapi_doc())

    def call(method: str, path: str, body: dict | None = None):
        return service.handle(method, path, {}, json.dumps(body).encode() if body is not None else b"")
    yield call, judge, made
    judge.on = False        # the hooks stay in the process: off, they judge nothing, so tests after these meet plain sample mode
    made.close()


def not_allowed(judge: ER.Judge, since: int = 0) -> set[str]:
    return {c["action"] for c in judge.calls[since:] if c.get("verdict") not in (None, "allowed")}


# ------------------------------------------------------------ the role and the settings are the shipped ones

def test_the_role_is_the_one_read_out_of_the_setup_file_and_nothing_more():
    """The same document the role audit reads, for the made-up account: no bucket names, nothing added."""
    assert ER.file_role(AUDIT.ACCOUNT, AUDIT.REGION) == AUDIT.file_role()
    role = ER.file_role()
    assert ACCOUNT in json.dumps(role) and "ManagedBucketsOnly" not in json.dumps(role)
    assert not [st for st in role["Statement"] if st["Effect"] == "Allow" and "example" in json.dumps(st)]


def test_the_settings_are_what_connect_aws_saves():
    s, plain = ER.install_settings(), Settings()
    assert s.regions == (REGION,) and list(s.kms_keys) == [REGION] and s.role_arn.endswith(f":role/{plain.role_name}")
    # Nothing a normal install does not have: no log bucket, no scanning, no backups or replication role, no Owner list.
    assert (s.access_log_buckets, s.scan_buckets, s.backup_role_arn, s.replication_role_arn, s.grant_accounts) == (
        plain.access_log_buckets, plain.scan_buckets, plain.backup_role_arn, plain.replication_role_arn, plain.grant_accounts)
    assert s.owner_directory == plain.owner_directory and s.group_grants == plain.group_grants


# ------------------------------------------------------------ the verdicts

@pytest.mark.parametrize("action, resource, ctx, wanted", [
    ("s3:PutBucketPolicy", BUCKET, {"s3:ResourceAccount": ACCOUNT}, "allowed"),
    ("s3:PutBucketPolicy", BUCKET, {"s3:ResourceAccount": "444455556666"}, "missing"),   # own account only
    ("s3:PutMetricsConfiguration", BUCKET, {"s3:ResourceAccount": ACCOUNT}, "allowed"),   # the product owner's refusal, mended in the role
    ("s3:PutMetricsConfiguration", BUCKET, {"s3:ResourceAccount": "444455556666"}, "missing"),   # role checks: own account only
    ("s3:PutAccelerateConfiguration", BUCKET, {}, "missing"),
    ("s3:GetObject", BUCKET + "/a.csv", {}, "refused"),
    ("s3:DeleteBucketPolicy", BUCKET, {}, "refused"),
    ("guardduty:ListMalwareProtectionPlans", f"arn:aws:guardduty:{REGION}:{ACCOUNT}:malware-protection-plan/*", {}, "missing"),
    ("kms:DescribeKey", KEY, ALIASED, "allowed"),
    ("kms:RevokeGrant", KEY, ALIASED, "allowed"),
    ("kms:RevokeGrant", KEY, {"kms:ResourceAliases": ["alias/some-other"]}, "missing"),      # the condition
    ("kms:RevokeGrant", KEY.replace(REGION, "eu-west-1"), ALIASED, "missing"),               # the resource
    ("kms:DescribeKey", KEY.replace(REGION, "eu-west-1"), {}, "allowed"),                    # any key of the account can be read
    ("kms:DescribeKey", KEY.replace(ACCOUNT, "444455556666"), ALIASED, "missing"),           # another account's cannot
    ("kms:CreateGrant", KEY, {**ALIASED, "kms:GrantConstraintType": "EncryptionContextSubset",
                              "kms:GrantOperations": ["Decrypt", "GenerateDataKey"]}, "allowed"),
    ("kms:CreateGrant", KEY, {**ALIASED, "kms:GrantConstraintType": "EncryptionContextSubset",
                              "kms:GrantOperations": ["Encrypt", "GenerateDataKey"]}, "missing"),
    ("kms:PutKeyPolicy", KEY, {**ALIASED, "kms:BypassPolicyLockoutSafetyCheck": "false"}, "allowed"),
    ("kms:PutKeyPolicy", KEY, {**ALIASED, "kms:BypassPolicyLockoutSafetyCheck": "true"}, "refused"),
    ("iam:PassRole", f"arn:aws:iam::{ACCOUNT}:role/{Settings().replication_role_name}", {"iam:PassedToService": "s3.amazonaws.com"}, "allowed"),
    ("iam:PassRole", f"arn:aws:iam::{ACCOUNT}:role/{Settings().replication_role_name}", {"iam:PassedToService": "ec2.amazonaws.com"}, "missing"),
    ("iam:PassRole", f"arn:aws:iam::{ACCOUNT}:role/some-other", {"iam:PassedToService": "s3.amazonaws.com"}, "missing"),
    ("s3express:CreateBucket", f"arn:aws:s3express:{REGION}:{ACCOUNT}:bucket/a--use1-az4--x-s3",
     {"aws:RequestTag/ManagedBy": Settings().managed_by}, "allowed"),
    ("s3express:CreateBucket", f"arn:aws:s3express:{REGION}:{ACCOUNT}:bucket/a--use1-az4--x-s3", {"aws:RequestTag/ManagedBy": None}, "missing"),
    ("sts:AssumeRole", f"arn:aws:iam::{ACCOUNT}:role/anything", {}, "missing"),
])
def test_a_verdict_is_the_action_the_resource_and_the_conditions(action, resource, ctx, wanted):
    assert ER.verdict(ER.file_role(), action, resource, ctx)[0] == wanted


def test_a_condition_the_judge_cannot_read_does_not_hold():
    """So a new condition in the role is never passed over without a word: the call is not allowed until it is read here."""
    role = {"Statement": [{"Effect": "Allow", "Action": "s3:GetBucketTagging", "Resource": "*",
                           "Condition": {"StringLike": {"aws:SomethingNew": "x*"}}}]}
    assert ER.verdict(role, "s3:GetBucketTagging", BUCKET, {"aws:SomethingNew": "xy"})[0] == "missing"
    # Every condition the shipped role has is one the judge reads.
    known = {"StringEquals", "StringEqualsIfExists", "Bool", "ForAnyValue:StringEquals", "ForAllValues:StringEquals"}
    assert {op for st in ER.file_role()["Statement"] for op in st.get("Condition") or {}} <= known


def test_what_aws_checks_for_a_call(install):
    _, _, made = install
    world = made.aws.world

    def need(service, method, **kw):
        return [(a, r) for a, r, _ in ER.needs(world, service, REGION, method, kw)]

    assert need("s3", "put_bucket_metrics_configuration", Bucket="b") == [("s3:PutMetricsConfiguration", ["arn:aws:s3:::b"])]
    assert need("s3", "list_buckets") == [("s3:ListAllMyBuckets", ["*"])]
    assert need("s3control", "create_access_point", Name="p", Bucket="b") == [
        ("s3:CreateAccessPoint", [f"arn:aws:s3:{REGION}:{ACCOUNT}:accesspoint/p"]),
        ("s3:TagResource", [f"arn:aws:s3:{REGION}:{ACCOUNT}:accesspoint/p"])]
    assert need("accessanalyzer", "list_findings_v2") == [("access-analyzer:ListFindings", ["*"])]
    assert need("s3", "put_bucket_replication", Bucket="b", ReplicationConfiguration={"Role": "arn:aws:iam::1:role/r"})[1] == (
        "iam:PassRole", ["arn:aws:iam::1:role/r"])
    assert [a for a, _ in need("s3tables", "create_table_bucket", name="lake")] == [
        "s3tables:CreateTableBucket", "s3tables:PutTableBucketEncryption", "s3tables:PutTableBucketStorageClass", "s3tables:TagResource"]
    assert need("s3", "create_bucket", Bucket="a--use1-az4--x-s3")[0][0] == "s3express:CreateBucket"
    # A helper of the client is no call to AWS.
    judge = ER.Judge(ER.file_role())
    judge.on = True
    judge.judge(world, "iam", REGION, "get_paginator", {})
    assert judge.calls == []


def test_a_refused_call_reads_as_awss_own_refusal(install):
    """The tool tells a missing permission from an explicit deny by AWS's words: the judge's are read the same way."""
    _, judge, made = install
    for service, method, kw, explicit, action, code in (
            ("guardduty", "list_malware_protection_plans", {}, False, "guardduty:ListMalwareProtectionPlans", "AccessDeniedException"),
            ("s3", "delete_bucket_policy", {"Bucket": "shop-prod-use1-w7c2"}, True, "s3:DeleteBucketPolicy", "AccessDenied")):
        with pytest.raises(SampleError) as refused:
            judge.judge(made.aws.world, service, REGION, method, kw)
        read = denies.read(refused.value)
        assert read is not None and (read.explicit, read.action, read.kind) == (explicit, action, "identity-based policy")
        assert refused.value.response["Error"]["Code"] == code


# ------------------------------------------------------------ a normal install, at the service's door

def test_the_first_check_with_this_role_is_refused_only_what_is_known(install):
    """The check a normal install runs right after setup: the role refuses nothing of it. GuardDuty is not asked at all."""
    _, judge, _ = install
    upto = next(n for n, c in enumerate(judge.calls) if c.get("marker") == "check")
    assert judge.calls[upto]["ran"] is True
    assert not_allowed(judge)  # the judge was on
    assert {c["action"] for c in judge.calls[:upto] if c.get("verdict") not in (None, "allowed")} == set()
    # A key of another region too, as the role may read the rules of every key of the account.
    assert "eu-west-1" in {c["resource"].split(":")[3] for c in judge.calls[:upto] if c.get("action") == "kms:DescribeKey"}


def test_request_numbers_can_be_turned_on_with_the_setup_files_role(install):
    """The press that ended in a refusal on a normal install once: planned, made and read back."""
    call, judge, _ = install
    status, form = call("GET", "/v1/forms/s3_bucket_metrics")
    assert status == 200 and "shop-prod-use1-w7c2" in [c["value"] for c in form["fields"][0]["choices"]]
    since = len(judge.calls)
    status, planned = call("POST", "/v1/plan", {**form["submit"]["plan"], "fields": {"bucket": "shop-prod-use1-w7c2"}})
    assert status == 200 and planned["status"] == "planned", planned
    status, done = call("POST", "/v1/apply", {"plan": planned["plan"]})
    assert status == 200 and done["status"] == "done", done
    asked = {c["action"] for c in judge.calls[since:] if "action" in c}
    assert "s3:PutMetricsConfiguration" in asked and not_allowed(judge, since) == set()


@pytest.mark.parametrize("key, form, fields", [
    ("scan", "s3_bucket_scan", {"choice": "on", "folder": ""}), ("backup", "s3_bucket_backup", {"schedule": "daily"}),
    ("replicate", "s3_bucket_replicate", {"destination": "crm-prod-use1-k3x9"})])
def test_what_this_install_cannot_do_has_no_button_no_form_and_no_plan(install, key, form, fields):
    """Set malware scanning (the role has no right for it), Set backups and Set replication (until their roles are set):
    not on the page, and not there by address either, so nothing is asked of AWS and nothing ends in a refusal."""
    call, judge, made = install
    bucket = "shop-prod-use1-w7c2"
    assert OFFERED.by_setup_file(made.settings)
    status, page = call("GET", f"/v1/pages/buckets/{bucket}")
    assert status == 200 and key not in [a["key"] for a in page["actions"]] and "network" in [a["key"] for a in page["actions"]]
    since = len(judge.calls)
    assert call("GET", f"/v1/forms/{form}?bucket={bucket}")[0] == 404
    status, answer = call("POST", "/v1/plan", {"type": "s3_bucket", "action": key, "bucket": bucket, "fields": fields})
    assert status == 422 and set(answer["problems"]) == {"action"} and "tw-s3" not in answer["message"], answer
    assert not_allowed(judge, since) == set()


@pytest.mark.parametrize("key, setting, role", [("backup", "backup_role_arn", "tidewater-backup"),
                                                ("replicate", "replication_role_arn", "tidewater-replication")])
def test_backups_and_replication_come_back_once_their_role_is_set(install, key, setting, role):
    call, _, _ = install
    service = next(c.cell_contents for c in call.__closure__ if isinstance(c.cell_contents, S3Service))
    before = service.tool.s
    service.tool.s = replace(before, **{setting: f"arn:aws:iam::{ACCOUNT}:role/{role}"})
    try:
        keys = [a["key"] for a in call("GET", "/v1/pages/buckets/shop-prod-use1-w7c2")[1]["actions"]]
        assert key in keys and {"backup": "replicate", "replicate": "backup"}[key] not in keys
    finally:
        service.tool.s = before


def test_the_control_refuses_nothing_and_writes_the_same_down():
    made, tool, judge = ER.build(refuse=False, connected=False)
    try:
        assert {c["action"] for c in judge.calls if c.get("verdict") not in (None, "allowed")} >= {"guardduty:ListMalwareProtectionPlans"}
        service = S3Service(tool, None, open=True, tool_id=tool.s.plugin_id, openapi_doc=openapi_doc())
        status, form = service.handle("GET", "/v1/forms/s3_bucket_scan?bucket=shop-prod-use1-w7c2", {}, b"")
        body = {**form["submit"]["plan"], "fields": {"choice": "on", "folder": ""}}
        status, answer = service.handle("POST", "/v1/plan", {}, json.dumps(body).encode())
        assert status == 200 and answer["status"] == "planned", answer
    finally:
        judge.on = False
        made.close()


# Last, as the control above: each builds an install of its own, and only the newest judge is the one asked.

@pytest.mark.parametrize("who", ["role/partner-analysts", who_is("backup.script")])
@pytest.mark.parametrize("level", ["read", "write", "read-write", "admin"])
def test_every_level_can_be_given_on_a_bucket_with_its_own_key(level, who):
    """Fault 3 of the press-b walk: Admin for a role or single user on such a bucket stopped with a KeyError before any
    plan. Each level is planned from the form, made and read back; the role holds the key grant (Decrypt and
    GenerateDataKey), and its own key (us-east-1) is all it needs."""
    made, tool, judge = ER.build(check=False)
    try:
        service = S3Service(tool, None, open=True, tool_id=tool.s.plugin_id, openapi_doc=openapi_doc())

        def call(method, path, body=None):
            return service.handle(method, path, {}, json.dumps(body).encode() if body is not None else b"")
        status, form = call("GET", "/v1/forms/s3_bucket_access?bucket=ledger-prod-use1-f2a8")
        assert status == 200
        since = len(judge.calls)
        status, planned = call("POST", "/v1/plan", {**form["submit"]["plan"], "fields": {
            "who": f"arn:aws:iam::{ACCOUNT}:{who}", "level": level, "folder": ""}})
        assert status == 200 and planned["status"] == "planned", planned
        assert "CreateGrant" in [c["operation"] for c in planned["plan"]["calls"]]
        status, done = call("POST", "/v1/apply", {"plan": planned["plan"]})
        assert status == 200 and done["status"] == "done", done
        assert {(c["action"], c["resource"].split(":")[3]) for c in judge.calls[since:]
                if c.get("verdict") not in (None, "allowed")} <= {("kms:DescribeKey", "eu-west-1")}
    finally:
        judge.on = False
        made.close()
