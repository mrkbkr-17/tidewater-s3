"""Exercise both bucket lifecycles in memory, with Moto in the extra CI run."""

import io
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest
from botocore import xform_name
from botocore.client import BaseClient
from tidewater_toolkit.testing import ACCOUNT

from tidewater_s3.change import plan_metrics, request_metrics_on
from tidewater_s3.cors import cors_rules
from tidewater_s3.events import notifications
from tidewater_s3.lens import plan_lens, lens_statement, current
from tidewater_s3.plan import ACTIONS, Plan
from tidewater_s3.replication import replication
from tidewater_s3.sample import World, SampleAws
from tidewater_s3.settings import load_settings
from tidewater_s3.tiering import tiering_configs, inventory_configs, inventory_statement
from tidewater_s3.undo import NO_WAY


@pytest.fixture
def backend(monkeypatch):
    def reject_network(*args, **kwargs):
        pytest.fail("unexpected network request in offline S3 test")

    monkeypatch.setattr("botocore.httpsession.URLLib3Session.send", reject_network)
    if os.environ.get("TW_S3_TEST_MOTO") == "1":
        from moto import mock_aws

        for key in tuple(os.environ):
            if key.startswith("AWS_"):
                monkeypatch.delenv(key)
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        with mock_aws():
            yield None
    else:
        yield World(ACCOUNT, lambda: datetime.now(timezone.utc))


def run(aws, *argv):
    from tidewater_s3.cli import main
    out, err = io.StringIO(), io.StringIO()
    code = main([*argv, "--json"], aws=aws, out=out, err=err)
    return code, json.loads(out.getvalue() or "{}"), err.getvalue()


def supplement_moto(monkeypatch, account, bucket):
    """Moto lacks backup selections, scan plans, table maintenance and some S3 configurations.
    Keep the CLI and real plans. Route only those API families to the sample account."""
    world = World(account, lambda: datetime.now(timezone.utc))
    world.add(bucket, "us-east-1")
    sample = SampleAws(world)
    original = BaseClient._make_api_call

    def call(client, operation, params):
        service = client.meta.service_model.service_name
        if service == "s3tables":
            # Moto owns the bucket. Keep its missing settings in the sample alongside it.
            if operation in ("CreateTableBucket", "DeleteTableBucket", "CreateNamespace", "DeleteNamespace"):
                result = original(client, operation, params)
                getattr(sample.client(service, client.meta.region_name), xform_name(operation))(**params)
                return result
            if operation in ("GetTableBucket", "ListTableBuckets", "ListTables", "ListNamespaces"):
                return original(client, operation, params)
        if service in ("backup", "guardduty", "glue", "s3tables") or operation == "CreateJob" or (
            service == "s3" and any(kind in operation for kind in (
                "BucketMetrics", "BucketIntelligentTiering", "BucketInventory"))
        ):
            target = sample.client(service, client.meta.region_name)
            return getattr(target, xform_name(operation))(**params)
        return original(client, operation, params)

    monkeypatch.setattr(BaseClient, "_make_api_call", call)
    return world


CHANGES = {
    "backup": ["daily", "--confirm", "{bucket}"],
    "scan": ["on", "--confirm", "{bucket}"],
    "tiering": ["on", "--confirm", "{bucket}"],
    "inventory": ["weekly"],
    "replicate": ["example-copy", "--confirm", "{bucket}"],
    "access-point": ["add", "reports", "--folder", "reports/"],
    "change": ["--old-version-days", "3", "--confirm", "{bucket}"],
    "storage": ["GLACIER:90", "--confirm", "{bucket}"],
    "grant": ["arn:aws:iam::{account}:role/reports", "read"],
    "notify": ["created", "arn:aws:sqs:us-east-1:{account}:incoming", "--confirm", "{bucket}"],
    "limit": ["500"],
    "cors": ["read", "https://app.example.com"],
    "network": ["only", "--vpce", "vpce-0123456789abcdef0", "--confirm", "{bucket}"],
    "empty": ["--confirm", "{bucket}"],
}

COMMANDS = [*CHANGES, "metrics", "lens", "tables", "lock", "delete", "adopt", "fix", "stop-managing"]


def test_every_action_has_replay_coverage():
    # Each case creates a bucket. Undoing grant exercises revoke and its own undo.
    assert set(ACTIONS) == {"create", "revoke", *COMMANDS}


@pytest.fixture
def cli(tmp_path, monkeypatch, backend):
    settings = tmp_path / "settings.toml"
    settings.write_text(f'regions = ["us-east-1"]\nstate_dir = "{tmp_path / "state"}"\n',
                        encoding="utf-8")
    monkeypatch.setenv("TW_S3_SETTINGS", str(settings))
    aws = SampleAws(backend) if backend else None
    folder = tmp_path / "state" / "undo"

    def recorded(action, *args):
        previous = set(folder.glob("*.json"))
        code, doc, err = run(aws, *args)
        if action == "lock" and backend is None and code == 3:
            # Moto adds Years=0 to a days-only retention. Accept only that discrepancy.
            assert "object_lock" in doc["result"]["message"]
            import boto3
            lock = boto3.client("s3").get_object_lock_configuration(Bucket=args[1])
            assert lock["ObjectLockConfiguration"] == {
                "ObjectLockEnabled": "Enabled",
                "Rule": {"DefaultRetention": {"Mode": "GOVERNANCE", "Days": 30, "Years": 0}},
            }
        else:
            assert code == 0, (doc, err)
        [path] = set(folder.glob("*.json")) - previous
        note = json.loads(path.read_text())
        saved = Plan.from_dict(note["plan"])
        assert note["action"] == saved.action == action
        assert note["before"] == saved.before and note["undo"] and saved.calls
        plan = json.loads(Path(args[1]).read_text()) if args[0] == "apply" else doc["plan"]
        assert note["plan_checksum"] == saved.checksum == plan["checksum"]
        assert note["status"] == ("done" if code == 0 else "differs") and note["finished"]
        assert [(c["operation"], c["made"]) for c in note["calls"]] == [
            (c["operation"], "yes") for c in plan["calls"]]
        return path, doc

    return aws, recorded, settings


def prepare(command, settings, account, s3, recorded, backend):
    if command == "notify" and backend is None:
        import boto3
        boto3.client("sqs").create_queue(QueueName="incoming")
    log = "example-log-bucket"
    with settings.open("a") as stream:
        if command in ("backup", "replicate"):
            role = "backup" if command == "backup" else "replication"
            stream.write(f'{role}_role_arn = "arn:aws:iam::{account}:role/example-role"\n')
        if command in ("inventory", "lens"):
            stream.write(f'access_log_buckets = {{ us-east-1 = "{log}" }}\n')
    config = load_settings(settings)
    if command in ("inventory", "lens"):
        s3.create_bucket(Bucket=log)
        statement = (inventory_statement(log, account, config.inventory_prefix) if command == "inventory"
                     else lens_statement(log, account, "us-east-1", config.storage_lens_prefix))
        s3.put_bucket_policy(Bucket=log, Policy=json.dumps({"Version": "2012-10-17", "Statement": [statement]}))
    if command == "replicate":
        s3.create_bucket(Bucket="example-copy")
        recorded("adopt", "adopt", "example-copy", "--owner", "ci", "--project", "lstest",
                 "--environment", "dev", "--sensitivity", "internal", "--retention", "365", "--apply", "--confirm", "example-copy")

    return config, log


@pytest.mark.parametrize("command", COMMANDS)
def test_tw_s3_round_trip(tmp_path, monkeypatch, cli, backend, command):
    aws, recorded, settings = cli
    created, doc = recorded("create", "new", "--owner", "ci", "--project", "lstest", "--environment", "dev", "--sensitivity",
                            "internal", "--retention", "365", "--code", "ab12", "--apply")
    name = doc["plan"]["bucket"]
    account = doc["plan"]["account_id"]
    checked, doc, err = run(aws, "check")
    assert checked == 0, (doc, err)
    world = backend
    if backend is None:
        import boto3
        if command in ("backup", "scan", "tables", "metrics", "tiering", "inventory"):
            world = supplement_moto(monkeypatch, account, name)
        s3 = boto3.client("s3")
        control = boto3.client("s3control")
    else:
        s3 = aws.s3("us-east-1")
        control = aws.client("s3control", "us-east-1")

    if command == "tables":
        table = "example-lake"
        path, _ = recorded("tables", "tables", "new", table, "--owner", "ci", "--environment", "dev",
                           "--sensitivity", "internal", "--apply")
        tables = boto3.client("s3tables") if backend is None else aws.client("s3tables", "us-east-1")
        assert [b["name"] for b in tables.list_table_buckets()["tableBuckets"]] == [table]
        recorded("tables", "undo", str(path), "--apply", "--confirm", table)
        assert not tables.list_table_buckets()["tableBuckets"]
        return

    if command in ("adopt", "fix", "lock", "stop-managing"):
        if command == "adopt":
            name = "example-unmanaged-bucket"
            s3.create_bucket(Bucket=name)
            path, _ = recorded("adopt", "adopt", name, "--owner", "ci", "--project", "lstest",
                               "--environment", "dev", "--sensitivity", "internal", "--retention", "365",
                               "--apply", "--confirm", name)
        elif command == "fix":
            s3.put_bucket_versioning(Bucket=name, VersioningConfiguration={"Status": "Suspended"})
            code, doc, err = run(aws, "check", "--fix-plan", "--plan-dir", str(tmp_path / "plans"))
            assert code == 3, (doc, err)
            path, _ = recorded("fix", "apply", doc["plan_files"][name], "--confirm", name)
        elif command == "stop-managing":
            path, _ = recorded("stop-managing", "stop-managing", name, "--apply")
        else:
            path, _ = recorded("lock", "lock", name, "--lock-days", "30", "--apply", "--confirm", name)
        code, doc, err = run(aws, "undo", str(path), "--apply", "--confirm", name)
        assert code != 0 and NO_WAY[command] in str(doc) + err
        return

    config, log = prepare(command, settings, account, s3, recorded, backend)

    def snapshot():
        rules = s3.get_bucket_lifecycle_configuration(Bucket=name)["Rules"]
        tags = s3.get_bucket_tagging(Bucket=name)["TagSet"]
        policy = json.loads(s3.get_bucket_policy(Bucket=name)["Policy"])
        extra = {
            "access-point": lambda: control.list_access_points(AccountId=account, Bucket=name)["AccessPointList"],
            "tiering": lambda: tiering_configs(s3, name, account),
            "inventory": lambda: inventory_configs(s3, name, account),
            "replicate": lambda: replication(s3, name, account),
            "backup": lambda: sorted(world.backup_plans),
            "scan": lambda: sorted(world.scans),
            "metrics": lambda: request_metrics_on(s3, name, account),
            "lens": lambda: current(control, account),
        }.get(command, lambda: None)
        return (rules, {t["Key"]: t["Value"] for t in tags}, cors_rules(s3, name, account), policy,
                notifications(s3, name, account), extra())

    if command == "delete":
        gone, _ = recorded("delete", "delete", name, "--confirm", name)
    else:
        before = snapshot()
        action = "change" if command == "storage" else command
        if command in ("metrics", "lens"):
            plan = (plan_metrics(lambda region: s3, account, config, name, True) if command == "metrics"
                    else plan_lens(control, s3, account, config, True))
            file = plan.write(tmp_path / "plan.json")
            path, _ = recorded(action, "apply", str(file), "--confirm", plan.bucket)
        else:
            args = [arg.format(bucket=name, account=account) for arg in CHANGES[command]]
            path, _ = recorded(action, command, name, *args, "--apply")
        applied = snapshot()
        assert applied != before
        if command == "change":
            assert any(r.get("NoncurrentVersionExpiration", {}).get("NoncurrentDays") == 3 for r in applied[0])
            checked, doc, err = run(aws, "check")
            assert checked == 0, (doc, err)
        inverse = "revoke" if command == "grant" else action
        back, _ = recorded(inverse, "undo", str(path), "--apply", "--confirm", log if command == "lens" else name)
        if command == "grant":
            assert snapshot() == before
            again, _ = recorded("grant", "undo", str(back), "--apply", "--confirm", name)
            assert snapshot() == applied
            recorded("revoke", "undo", str(again), "--apply", "--confirm", name)
        assert snapshot() == before
        gone, _ = recorded("delete", "undo", str(created), "--apply", "--confirm", name)
    assert name not in {bucket["Name"] for bucket in s3.list_buckets()["Buckets"]}
    code, doc, err = run(aws, "undo", str(gone), "--apply", "--confirm", name)
    assert code != 0 and "a deleted bucket cannot be brought back" in str(doc) + err
