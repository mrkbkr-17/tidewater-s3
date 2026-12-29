"""S5 Replication: one rule per managed bucket, S3 does the copying. Offline: every client is stubbed."""

import io
import json

import pytest

from conftest import ACCOUNT, owner, stub_calls, stub_describe
from tidewater_s3 import cli
from tidewater_s3.apply import apply_plan, needs_name
from tidewater_s3.grants import Grant
from tidewater_s3.plan import Call, Plan
from tidewater_s3.recipe import BucketRequest, PlanRefused, build_plan
from tidewater_s3.replication import RULE_ID, describe_replication, plan_replication, replication_needs_name
from tidewater_s3.settings import Settings, SettingsError, from_dict
from tidewater_s3.setup import (REPLICATION_POLICY_NAME, REPLICATION_SERVICES, plan_setup, replication_policy,
                                role_policy)
from tidewater_s3.state import State
from tidewater_s3.web import BucketsTool
from tidewater_toolkit.serve import Person

REGION = "us-east-1"
ROLE = f"arn:aws:iam::{ACCOUNT}:role/tidewater-s3-replication"
S = from_dict({"replication_role_arn": ROLE, "regions": ["us-east-1", "eu-west-1"]})
OTHER = "444455556666"
SRC = build_plan(BucketRequest("sales", "reports", "dev", "internal", 90, REGION), S, ACCOUNT, code="src1")
DEST = build_plan(BucketRequest("sales", "copies", "dev", "internal", 90, "eu-west-1"), S, ACCOUNT, code="dst1")
NEAR = build_plan(BucketRequest("sales", "nearby", "dev", "internal", 90, REGION), S, ACCOUNT, code="nea1")
BUCKET = SRC.bucket
KEY = "arn:aws:kms:us-east-1:" + ACCOUNT + ":key/src-key-example"
DEST_KEY = "arn:aws:kms:eu-west-1:" + ACCOUNT + ":key/dest-key-example"


def kms(key):
    return {"get_bucket_encryption": {"ServerSideEncryptionConfiguration": {"Rules": [
        {"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "aws:kms", "KMSMasterKeyID": key},
         "BucketKeyEnabled": True}]}}}


def src_reads(aws, config=None, change=None, located=True):
    """The reads a replication plan makes on the source: where it is, its settings, its rules."""
    stub = aws.stub()
    if located:
        stub.add_response("get_bucket_location", {}, owner(SRC))
    stub_describe(stub, SRC, change=change)
    read_rules(aws, config)


def read_rules(aws, config):
    if config:
        aws.stub().add_response("get_bucket_replication", {"ReplicationConfiguration": config}, owner(SRC))
    else:
        aws.stub().add_client_error("get_bucket_replication", service_error_code="ReplicationConfigurationNotFoundError",
                                    http_status_code=404, expected_params=owner(SRC))


def dest_reads(aws, dest=DEST, change=None):
    region = dest.region
    aws.stub().add_response("get_bucket_location", {"LocationConstraint": region} if region != REGION else {},
                            owner(dest))
    stub_describe(aws.stub(region), dest, change=change)


def roundtrip(plan):
    return Plan.from_dict(json.loads(json.dumps(plan.to_dict())))


def apply_reads(aws, config=None, change=None, dest=DEST, dest_change=None):
    """What apply reads before writing: the bucket's region, then the plan made again."""
    aws.stub().add_response("get_bucket_location", {}, owner(SRC))
    src_reads(aws, config, change, located=False)
    dest_reads(aws, dest, dest_change)


def apply(aws, plan, **kw):
    return apply_plan(plan, aws.s3(REGION), ACCOUNT, settings=kw.pop("settings", S),
                      target_for=lambda service, r: aws.client(service, r), **kw)


def test_cross_region_rule_planned_applied_and_read_back(aws):
    src_reads(aws)
    dest_reads(aws)
    plan = roundtrip(plan_replication(aws, ACCOUNT, S, BUCKET, DEST.bucket, storage_class="STANDARD_IA"))
    assert plan.action == "replicate" and [c.operation for c in plan.calls] == ["PutBucketReplication"]
    config = plan.calls[0].parameters["ReplicationConfiguration"]
    assert config["Role"] == ROLE
    assert config["Rules"] == [{"ID": RULE_ID, "Priority": 1, "Status": "Enabled", "Filter": {"Prefix": ""},
                                "DeleteMarkerReplication": {"Status": "Disabled"},
                                "Destination": {"Bucket": f"arn:aws:s3:::{DEST.bucket}", "StorageClass": "STANDARD_IA"}}]
    assert not needs_name(plan)
    assert any("From us-east-1 to eu-west-1" in n for n in plan.notes)
    assert any("data transfer" in n for n in plan.notes) and any("Deletes are not copied" in n for n in plan.notes)
    apply_reads(aws)
    stub_calls(aws.stub(), plan)
    read_rules(aws, config)
    result = apply(aws, plan)
    assert result.status == "done", result.message
    aws.stub().assert_no_pending_responses()
    aws.stub("eu-west-1").assert_no_pending_responses()
    # Asked again: nothing to do.
    src_reads(aws, config)
    dest_reads(aws)
    assert not plan_replication(aws, ACCOUNT, S, BUCKET, DEST.bucket, storage_class="STANDARD_IA").calls


def test_folder_and_one_time_copy_start_a_batch_replication_job(aws):
    src_reads(aws)
    dest_reads(aws, NEAR)
    overview = {"size_gb": 10.0, "objects": 2_000_000}
    plan = roundtrip(plan_replication(aws, ACCOUNT, S, BUCKET, NEAR.bucket, folder="raw/2026", deletes=True,
                                      existing=True, overview=overview))
    assert [c.operation for c in plan.calls] == ["PutBucketReplication", "CreateJob"]
    rule = plan.calls[0].parameters["ReplicationConfiguration"]["Rules"][0]
    assert rule["Filter"] == {"Prefix": "raw/2026/"} and rule["DeleteMarkerReplication"] == {"Status": "Enabled"}
    job = plan.calls[1]
    assert job.service == "s3control" and job.parameters["RoleArn"] == ROLE
    assert job.parameters["Operation"] == {"S3ReplicateObject": {}}
    gen = job.parameters["ManifestGenerator"]["S3JobManifestGenerator"]
    assert gen["SourceBucket"] == f"arn:aws:s3:::{BUCKET}"
    assert gen["Filter"]["KeyNameConstraint"] == {"MatchAnyPrefix": ["raw/2026/"]}
    assert any("$2.25 for 2,000,000 objects" in n for n in plan.notes)
    assert not any("data transfer" in n for n in plan.notes)          # same region
    # The same request on the same state asks AWS for the same job (started once).
    src_reads(aws)
    dest_reads(aws, NEAR)
    again = plan_replication(aws, ACCOUNT, S, BUCKET, NEAR.bucket, folder="raw/2026/", deletes=True, existing=True)
    assert again.calls[1].parameters["ClientRequestToken"] == job.parameters["ClientRequestToken"]
    # Apply: the rule, its read-back, then the job.
    apply_reads(aws, dest=NEAR)
    stub_calls(aws.stub(), Plan(BUCKET, REGION, ACCOUNT, {}, plan.calls[:1], {}))
    read_rules(aws, plan.calls[0].parameters["ReplicationConfiguration"])
    aws.stubber("s3control", REGION).add_response("create_job", {"JobId": "job-1"}, job.parameters)
    result = apply(aws, plan)
    assert result.status == "done" and "job-1" in result.message, result.message
    assert result.calls[-1] == {"operation": "CreateJob", "ok": True, "job_id": "job-1"}
    aws.stubber("s3control", REGION).assert_no_pending_responses()


def test_kms_bucket_copies_with_the_destination_key(aws):
    src_reads(aws, change=kms(KEY))
    dest_reads(aws, change=kms(DEST_KEY))
    plan = plan_replication(aws, ACCOUNT, S, BUCKET, DEST.bucket)
    rule = plan.calls[0].parameters["ReplicationConfiguration"]["Rules"][0]
    assert rule["Destination"]["EncryptionConfiguration"] == {"ReplicaKmsKeyID": DEST_KEY}
    assert rule["SourceSelectionCriteria"] == {"SseKmsEncryptedObjects": {"Status": "Enabled"}}
    src_reads(aws, change=kms(KEY))
    dest_reads(aws)
    with pytest.raises(PlanRefused, match="destination must too"):
        plan_replication(aws, ACCOUNT, S, BUCKET, DEST.bucket)


def test_off_needs_the_name_and_keeps_the_copies(aws):
    config = {"Role": ROLE, "Rules": [{"ID": RULE_ID, "Priority": 1, "Status": "Enabled", "Filter": {"Prefix": ""},
                                       "DeleteMarkerReplication": {"Status": "Disabled"},
                                       "Destination": {"Bucket": f"arn:aws:s3:::{DEST.bucket}"}}]}
    src_reads(aws, config)
    plan = plan_replication(aws, ACCOUNT, S, BUCKET, "off")
    assert [c.operation for c in plan.calls] == ["DeleteBucketReplication"] and plan.expected == {"replication": None}
    assert needs_name(plan) and any("stay in the destination" in n for n in plan.notes)
    assert apply(aws, plan).status == "refused"
    aws.stub().add_response("get_bucket_location", {}, owner(SRC))
    src_reads(aws, config, located=False)
    stub_calls(aws.stub(), plan)
    read_rules(aws, None)
    result = apply(aws, plan, confirm=BUCKET)
    assert result.status == "done" and "off" in result.message
    aws.stub().assert_no_pending_responses()
    # Already off: nothing to do and nothing to type.
    src_reads(aws)
    plan = plan_replication(aws, ACCOUNT, S, BUCKET, "off")
    assert not plan.calls and not needs_name(plan)
    with pytest.raises(PlanRefused, match="needs replication on"):
        src_reads(aws)
        plan_replication(aws, ACCOUNT, S, BUCKET, "off", existing=True)


def test_refusals(aws):
    with pytest.raises(PlanRefused, match="one of"):
        plan_replication(aws, ACCOUNT, S, BUCKET, DEST.bucket, storage_class="REDUCED_REDUNDANCY")
    with pytest.raises(PlanRefused, match="replication_accounts"):
        plan_replication(aws, ACCOUNT, S, BUCKET, DEST.bucket, dest_account=OTHER)
    src_reads(aws)
    with pytest.raises(PlanRefused, match="setup --replication"):
        plan_replication(aws, ACCOUNT, Settings(), BUCKET, DEST.bucket)
    src_reads(aws)
    with pytest.raises(PlanRefused, match="itself"):
        plan_replication(aws, ACCOUNT, S, BUCKET, BUCKET)
    src_reads(aws)
    dest_reads(aws, change={"get_bucket_tagging": {"TagSet": []}})
    with pytest.raises(PlanRefused, match="manages"):
        plan_replication(aws, ACCOUNT, S, BUCKET, DEST.bucket)
    aws.stub().add_response("get_bucket_location", {}, owner(SRC))
    stub_describe(aws.stub(), SRC, change={"get_bucket_tagging": {"TagSet": []}})
    with pytest.raises(PlanRefused, match="managed bucket"):
        plan_replication(aws, ACCOUNT, S, BUCKET, DEST.bucket)
    src_reads(aws)
    with pytest.raises(PlanRefused, match="literal folder"):
        plan_replication(aws, ACCOUNT, S, BUCKET, DEST.bucket, folder="raw/*")


def test_another_account_needs_the_setting_and_the_name(aws):
    s = from_dict({"replication_role_arn": ROLE, "replication_accounts": [OTHER]})  # us-east-1 only
    src_reads(aws)
    plan = plan_replication(aws, ACCOUNT, s, BUCKET, "their-copies", dest_account=OTHER)
    dest = plan.calls[0].parameters["ReplicationConfiguration"]["Rules"][0]["Destination"]
    assert dest["Account"] == OTHER and dest["AccessControlTranslation"] == {"Owner": "Destination"}
    assert needs_name(plan) and replication_needs_name(plan)
    assert any(f"tw-s3 grant their-copies {ROLE} replicate" in n for n in plan.notes)
    src_reads(aws, change=kms(KEY))
    with pytest.raises(PlanRefused, match="KMS"):
        plan_replication(aws, ACCOUNT, s, BUCKET, "their-copies", dest_account=OTHER)


def test_hand_made_rules_are_listed_and_replaced_only_with_the_name(aws):
    hand = {"Role": ROLE, "Rules": [{"ID": "by-hand", "Priority": 9, "Status": "Enabled", "Filter": {"Prefix": "x/"},
                                     "DeleteMarkerReplication": {"Status": "Enabled"},
                                     "Destination": {"Bucket": "arn:aws:s3:::somewhere"}}]}
    src_reads(aws, hand)
    dest_reads(aws)
    plan = plan_replication(aws, ACCOUNT, S, BUCKET, DEST.bucket)
    assert needs_name(plan)
    assert any("not made by this tool" in n and "somewhere" in n for n in plan.notes)


def test_apply_refuses_when_rules_changed_since_the_plan(aws):
    src_reads(aws)
    dest_reads(aws)
    plan = plan_replication(aws, ACCOUNT, S, BUCKET, DEST.bucket)
    other = {"Role": ROLE, "Rules": [{"ID": "by-hand", "Status": "Enabled", "Destination": {"Bucket": "arn:aws:s3:::x"}}]}
    aws.stub().add_response("get_bucket_location", {}, owner(SRC))
    src_reads(aws, other, located=False)
    result = apply(aws, plan)
    assert result.status == "refused" and "changed after the plan" in result.message
    assert apply_plan(plan, aws.s3(REGION), ACCOUNT, settings=S).status == "refused"  # no destination access


def test_replication_calls_only_in_replication_plans(aws):
    sneaky = Plan(BUCKET, REGION, ACCOUNT, {}, (Call("PutBucketReplication", {"Bucket": BUCKET}, "sneak"),), {},
                  action="change")
    assert apply_plan(sneaky, aws.s3(REGION), ACCOUNT).status == "refused"
    job = Plan(BUCKET, REGION, ACCOUNT, {}, (Call("CreateJob", {}, "sneak", "s3control"),), {}, action="cors")
    assert apply_plan(job, aws.s3(REGION), ACCOUNT).status == "refused"
    mixed = Plan(BUCKET, REGION, ACCOUNT, {"destination": "off"}, (Call("PutBucketPolicy", {"Bucket": BUCKET}, "x"),),
                 {}, action="replicate")
    assert apply_plan(mixed, aws.s3(REGION), ACCOUNT).status == "refused"


def test_setup_makes_the_replication_role_and_the_tool_may_only_pass_it_to_s3():
    plan = plan_setup(S, None, None, replication=True)
    made = [c for c in plan.calls if c.parameters.get("RoleName") == "tidewater-s3-replication"]
    assert [c.operation for c in made] == ["CreateRole", "PutRolePolicy"]
    trust = json.loads(made[0].parameters["AssumeRolePolicyDocument"])["Statement"][0]
    assert trust["Principal"] == {"Service": list(REPLICATION_SERVICES)}
    assert "aws:SourceAccount" in trust["Condition"]["StringEquals"]
    assert made[1].parameters["PolicyName"] == REPLICATION_POLICY_NAME
    assert plan.settings_lines["replication_role_arn"].endswith(":role/tidewater-s3-replication")
    actions = {a for st in replication_policy()["Statement"] for a in st["Action"]}
    assert not actions & {"s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:DeleteObjectVersion",
                          "s3:PutBucketPolicy", "s3:PutBucketVersioning"}
    kms_st = next(st for st in replication_policy()["Statement"] if st["Sid"] == "KeysThroughS3Only")
    assert kms_st["Condition"] == {"StringLike": {"kms:ViaService": "s3.*.amazonaws.com"}}
    passing = next(st for st in role_policy(S)["Statement"] if st.get("Sid") == "PassReplicationRole")
    assert passing["Resource"].endswith(":role/tidewater-s3-replication")
    assert passing["Condition"]["StringEquals"]["iam:PassedToService"] == list(REPLICATION_SERVICES)
    assert "CreateRole" not in [c.operation for c in plan_setup(S, None, None).calls[1:]]


def test_replicate_grant_lets_another_accounts_role_write_copies():
    g = Grant.parse(f"arn:aws:iam::{OTHER}:role/tidewater-s3-replication", "replicate", "raw")
    st = g.statements("their-copies")[0]
    assert st["Resource"] == "arn:aws:s3:::their-copies/raw/*"
    assert set(st["Action"]) == {"s3:ReplicateObject", "s3:ReplicateDelete", "s3:ReplicateTags",
                                 "s3:ObjectOwnerOverrideToBucketOwner"}


def test_settings_checked():
    assert from_dict({"replication_accounts": [OTHER]}).replication_accounts == (OTHER,)
    for bad in ({"replication_accounts": ["12"]}, {"replication_transfer_cents_per_gb": 101},
                {"replication_transfer_cents_per_gb": True}):
        with pytest.raises(SettingsError):
            from_dict(bad)


def test_describe_for_the_bucket_page():
    assert describe_replication(None) == "off"
    config = {"Role": ROLE, "Rules": [{"ID": RULE_ID, "Status": "Enabled", "Filter": {"Prefix": "raw/"},
                                       "DeleteMarkerReplication": {"Status": "Disabled"},
                                       "Destination": {"Bucket": "arn:aws:s3:::copies", "StorageClass": "GLACIER_IR"}}]}
    assert describe_replication(config) == "to copies (folder raw/), stored as Glacier Instant"


def test_cli_dry_run_and_saved_plan(aws, tmp_path, monkeypatch):
    src_reads(aws)
    dest_reads(aws)
    path = tmp_path / "s.toml"
    path.write_text(f'replication_role_arn = "{ROLE}"\nregions = ["us-east-1", "eu-west-1"]\nstate_dir = "{tmp_path}/state"\n')
    out = io.StringIO()
    plan_file = tmp_path / "rep.json"
    assert cli.main(["replicate", BUCKET, DEST.bucket, "--details", "--settings", str(path), "--plan-file",
                     str(plan_file)],
                    aws=aws, out=out) == 0
    text = out.getvalue()
    assert text.startswith(f"Replication for {BUCKET}") and "PutBucketReplication" in text and "Dry run" in text
    assert Plan.read(plan_file).action == "replicate"


def test_console_form_and_plan(aws, tmp_path):
    tool = BucketsTool(S, aws, State(tmp_path / "state"))
    person = Person("pat")
    form = tool.form("s3_bucket_replicate", {"bucket": BUCKET}, person)
    assert [f["key"] for f in form["fields"]] == ["destination", "folder", "account", "storage_class", "deletes",
                                                  "existing"]
    src_reads(aws)
    dest_reads(aws)
    doc = tool.plan({"type": "s3_bucket", "action": "replicate", "bucket": BUCKET,
                     "fields": {"destination": DEST.bucket, "deletes": "no", "existing": "no"}}, person)
    assert "PutBucketReplication" in json.dumps(doc)
