"""Sample mode's made-up account, line by line: every remove and turn-off path planned and applied through the
service, the made-up AWS's own refusals, seed steps that fail, and no real names in the made-up data. Offline:
boto3 and the network fail the test."""

from __future__ import annotations

import json
import re
import socket
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from tidewater_s3 import sample as S
from tidewater_s3.sample import ACCOUNT, MEMBERS, FakeS3, FakeService, Sample, SampleAws, SampleError, World
from tidewater_s3.settings import Settings
from tidewater_s3.web import BucketsTool, openapi_doc
from tidewater_toolkit import serve

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)


@pytest.fixture
def no_aws(monkeypatch):
    import boto3

    def refuse(*a, **k):
        raise AssertionError("sample mode reached for AWS or the network")
    monkeypatch.setattr(boto3, "Session", refuse)
    monkeypatch.setattr(boto3, "client", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)


@pytest.fixture
def sample(no_aws, tmp_path):
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path / "state")
    yield sm
    sm.close()


@pytest.fixture
def svc(sample):
    tool = BucketsTool(sample.settings, sample.aws, sample.state, clock=lambda: NOW.timestamp())
    service = serve.Service(tool, open=True, tool_id=sample.settings.plugin_id, openapi_doc=openapi_doc())

    def call(method, path, body=None):
        return service.handle(method, path, {}, json.dumps(body).encode() if body is not None else b"")
    return call


def name(key: str) -> str:
    return S._name(next(b for b in S.BUCKETS if b["key"] == key), ACCOUNT)


def plan_and_apply(svc, body):
    status, planned = svc("POST", "/v1/plan", {"type": "s3_bucket", **body})
    assert status == 200, (body, planned)
    assert planned["plan"]["calls"], (body, planned)
    plan = planned["plan"]
    status, done = svc("POST", "/v1/apply", {"plan": plan, "confirm": plan.get("bucket", "")})
    assert status == 200 and done["status"] == "done", (body, done)
    return [c["operation"] for c in plan["calls"]]


# ------------------------------------------------------------------ turning things off, through the service

def test_turning_off_what_the_seed_turned_on(svc, sample):
    w = sample.aws.world
    sales, web, ledgers, ml = name("sales-exports"), name("web-assets"), name("finance-ledgers"), name("ml-training")
    assert "EntireBucket" in w.buckets[sales]["by_id"]["metrics"]
    assert plan_and_apply(svc, {"action": "metrics", "bucket": sales, "on": False}) == ["DeleteBucketMetricsConfiguration"]
    assert w.buckets[sales]["by_id"]["metrics"] == {}

    assert "cors" in w.buckets[web]["config"]
    assert plan_and_apply(svc, {"action": "cors", "bucket": web, "fields": {"shape": "off"}}) == ["DeleteBucketCors"]
    assert "cors" not in w.buckets[web]["config"]

    assert "replication" in w.buckets[ledgers]["config"]
    assert plan_and_apply(svc, {"action": "replicate", "bucket": ledgers, "fields": {"destination": "off"}}) \
        == ["DeleteBucketReplication"]
    assert "replication" not in w.buckets[ledgers]["config"]

    assert w.buckets[ml]["by_id"].get("tiering")
    assert "DeleteBucketIntelligentTieringConfiguration" in plan_and_apply(
        svc, {"action": "tiering", "bucket": ml, "fields": {"choice": "off", "folder": "datasets"}})
    assert not w.buckets[ml]["by_id"]["tiering"]


def test_backups_changed_then_turned_off(svc, sample):
    w = sample.aws.world
    ledgers = name("finance-ledgers")
    assert len(w.backup_plans) == 1
    ops = plan_and_apply(svc, {"action": "backup", "bucket": ledgers, "fields": {"schedule": "weekly", "days": "90"}})
    assert "UpdateBackupPlan" in ops
    (plan,) = w.backup_plans.values()
    assert json.dumps(plan["body"]).count("90")
    ops = plan_and_apply(svc, {"action": "backup", "bucket": ledgers, "fields": {"schedule": "off"}})
    assert ops[-1] == "DeleteBackupPlan" and "DeleteBackupSelection" in ops
    assert w.backup_plans == {}


def test_access_granted_and_removed_on_a_kms_bucket(svc, sample):
    w = sample.aws.world
    ledgers = name("finance-ledgers")
    role = f"arn:aws:iam::{MEMBERS['analytics']}:role/ledger-reader"
    before = len(w.grants)
    ops = plan_and_apply(svc, {"action": "grant", "bucket": ledgers, "fields": {"principal": role, "mode": "read"}})
    assert "CreateGrant" in ops and len(w.grants) == before + 1
    ops = plan_and_apply(svc, {"action": "revoke", "bucket": ledgers, "fields": {"principal": role, "mode": "read"}})
    assert "RevokeGrant" in ops and len(w.grants) == before


def test_a_one_time_copy_makes_a_batch_job(svc, sample):
    ml, dest = name("ml-training"), name("support-attachments")
    ops = plan_and_apply(svc, {"action": "replicate", "bucket": ml, "fields": {"destination": dest, "existing": True}})
    assert "CreateJob" in ops
    (jid,) = sample.aws.world.jobs
    assert sample.aws.world.jobs[jid]["Status"] == "Active"


def test_every_kind_of_notification_target_is_found(sample):
    from tidewater_s3.events import plan_notify
    sales = name("sales-exports")
    for target in (f"arn:aws:sns:us-east-1:{ACCOUNT}:exports-done",
                   f"arn:aws:lambda:us-east-1:{ACCOUNT}:function:load-exports",
                   f"arn:aws:sqs:us-east-1:{ACCOUNT}:new-exports"):
        plan = plan_notify(sample.aws, ACCOUNT, sample.settings, sales, target, "created")
        assert plan.calls, target


# ------------------------------------------------------------------ the made-up AWS's own refusals

def test_made_up_s3_refuses_like_s3(sample):
    w = sample.aws.world
    s3 = FakeS3(w, "us-east-1")
    sales, scratch = name("sales-exports"), name("data-scratch")
    with pytest.raises(SampleError, match="Access Denied"):
        s3.get_bucket_location(Bucket=sales, ExpectedBucketOwner=MEMBERS["sandbox"])
    with pytest.raises(SampleError) as e:
        s3.create_bucket(Bucket=sales)
    assert e.value.response["Error"]["Code"] == "BucketAlreadyOwnedByYou"
    with pytest.raises(SampleError) as e:
        s3.delete_bucket(Bucket=scratch, ExpectedBucketOwner=ACCOUNT)
    assert e.value.response["Error"]["Code"] == "BucketNotEmpty"
    with pytest.raises(AttributeError):
        s3._private
    with pytest.raises(SampleError) as e:
        s3.get_object
    assert e.value.response["Error"]["Code"] == "NotImplemented"
    # A bucket with no objects goes; deleting a configuration that is not there is not an error (as in S3).
    s3.create_bucket(Bucket="made-up-empty", CreateBucketConfiguration={"LocationConstraint": "eu-west-1"})
    assert s3.get_bucket_location(Bucket="made-up-empty")["LocationConstraint"] == "eu-west-1"
    assert s3.delete_bucket_cors(Bucket="made-up-empty") == {}
    assert s3.delete_bucket_inventory_configuration(Bucket="made-up-empty", Id="none") == {}
    assert s3.delete_bucket(Bucket="made-up-empty") == {}
    assert "made-up-empty" not in w.buckets


def test_made_up_services_refuse_like_aws(sample):
    w = sample.aws.world
    backup, kms = FakeService(w, "backup", "us-east-1"), FakeService(w, "kms", "us-east-1")
    with pytest.raises(SampleError, match="no sample paginator"):
        backup.get_paginator("list_everything")
    (pid,) = w.backup_plans
    with pytest.raises(SampleError):
        backup.get_backup_selection(BackupPlanId=pid, SelectionId="none")
    with pytest.raises(SampleError, match="does not exist"):
        backup.get_backup_plan(BackupPlanId="none")
    with pytest.raises(SampleError, match="not an alias"):
        kms.get_key_policy(KeyId=f"arn:aws:kms:us-east-1:{ACCOUNT}:alias/tidewater-buckets")
    key = kms.describe_key(KeyId="alias/tidewater-buckets")["KeyMetadata"]["Arn"]
    policy = json.loads(kms.get_key_policy(KeyId=key)["Policy"])
    with pytest.raises(SampleError, match="lockout"):
        kms.put_key_policy(KeyId=key, Policy=json.dumps(policy), BypassPolicyLockoutSafetyCheck=True)
    with pytest.raises(SampleError, match="lock the account out"):
        kms.put_key_policy(KeyId=key, Policy=json.dumps({"Version": "2012-10-17", "Statement": []}))
    with pytest.raises(SampleError):
        FakeService(w, "accessanalyzer", "us-east-1").get_finding_v2(id="no-such-finding")
    with pytest.raises(AttributeError):
        kms._private
    with pytest.raises(SampleError, match="sample mode does not answer kms encrypt"):
        kms.encrypt
    assert FakeService(w, "events", "us-east-1").describe_rule(Name="r")["State"] == "ENABLED"
    with pytest.raises(SampleError) as e:
        sample.aws.for_account("777788889999")
    assert e.value.response["Error"]["Code"] == "AccessDenied"
    assert sample.aws.for_account(MEMBERS["analytics"]).account_id() == MEMBERS["analytics"]


def test_a_request_number_the_bucket_does_not_have_is_missing():
    assert S._metric_fn({"requests": {"GetRequests": 100}}, "PutRequests", {}) is None
    assert S._metric_fn({"requests": {"GetRequests": 100}}, "GetRequests", {})(1) > 0


# ------------------------------------------------------------------ seed steps that fail

def test_a_seed_step_that_fails_is_noted_and_the_sample_still_starts(no_aws, tmp_path, monkeypatch):
    import tidewater_s3.backups as backups
    import tidewater_s3.grants as grants

    def broken(*a, **k):
        raise RuntimeError("made-up failure")
    monkeypatch.setattr(grants, "plan_access", broken)
    monkeypatch.setattr(backups, "plan_backup", broken)
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path / "state")
    try:
        assert sm.aws.world.seed_errors == ["grant: made-up failure", "_seed_backup: made-up failure"]
        assert sm.aws.world.backup_plans == {}
    finally:
        sm.close()


def test_an_apply_that_does_not_finish_fails_its_seed_step(no_aws, tmp_path, monkeypatch):
    import tidewater_s3.apply as apply
    monkeypatch.setattr(apply, "apply_plan", lambda *a, **k: SimpleNamespace(status="failed"))
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path / "state")
    try:
        errors = sm.aws.world.seed_errors
        assert len(errors) == 10 and all("failed" in e for e in errors), errors
        assert errors[0].startswith("copies: ") and errors[1].startswith("grant: ") and errors[2].startswith("access point: ")
        assert errors[3].startswith("_seed_backup: ")
    finally:
        sm.close()


# ------------------------------------------------------------------ no real names

def test_the_made_up_data_names_only_made_up_things():
    # Account numbers are AWS documentation examples; websites are example.com; people in the activity list say so.
    assert ACCOUNT == "111122223333" and set(MEMBERS.values()) == {"444455556666", "123456789012"}
    text = json.dumps([S.BUCKETS, S.UNMANAGED, S.MEMBER_BUCKETS, S.MEMBER_MANAGED, S.ACTIVITY, S.SAMPLE_ROLES],
                      default=str)
    assert set(re.findall(r"\b\d{12}\b", text)) <= {ACCOUNT, *MEMBERS.values()}
    assert not re.search(r"@|https?://(?!shop\.example\.com)", text)
    for _, _, _, details in S.ACTIVITY:
        if details.startswith("by "):
            assert details.endswith("(made up)"), details


def test_every_tab_answers_after_everything_is_turned_off(svc, sample):
    test_turning_off_what_the_seed_turned_on(svc, sample)
    for page in ("overview", "buckets", "regions", "cleanup", "request-metrics"):
        status, doc = svc("GET", f"/v1/pages/{page}")
        assert status == 200, (page, doc)
        assert doc.get("example") is True, page      # the console shows Example data
