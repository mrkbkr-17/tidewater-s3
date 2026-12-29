"""Offline export contracts and optional local syntax checks."""

import io
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from tidewater_s3 import export
from tidewater_s3.cli import main
from tidewater_s3.recipe import BucketRequest, build_plan
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings
from tidewater_s3.web import BucketsTool

SNAPSHOTS = Path(__file__).parent / "export_snapshots"


def example():
    req = BucketRequest("sales", "exports", "dev", "internal", 90, "us-east-1", folders=("incoming=7",))
    return build_plan(req, Settings(), name="example-project")


@pytest.mark.parametrize("fmt", export.FORMATS)
def test_saved_plan_snapshot(tmp_path, fmt):
    path = tmp_path / "plan.json"
    example().write(path)
    out = io.StringIO()
    assert main(["export", "--plan-file", str(path), "--format", fmt], aws=object(), out=out) == 0
    filename = "template.json" if fmt == "cloudformation" else "main.tf.json"
    assert out.getvalue() == (SNAPSHOTS / filename).read_text()


def test_optional_settings_and_literal_templates():
    plan = example()
    data = plan.expected
    data["tags"]["Label"] = "${example} %{literal}"
    data["policy"]["Statement"].append({"Sid": "ExampleGrant", "Effect": "Allow"})
    data.update(logging={"bucket": "example-logs", "prefix": "logs/"},
                object_lock={"mode": "GOVERNANCE", "days": 30},
                encryption={"algorithm": "aws:kms", "kms_key": "alias/example"}, bucket_key=True,
                cors=[dict(AllowedMethods=["GET"], AllowedOrigins=["*"], ExposeHeaders=["ETag"], MaxAgeSeconds=60)],
                notifications={"EventBridgeConfiguration": {}, "QueueConfigurations": [
                    dict(QueueArn="example", Events=["a", "b"], Filter={"Key": {
                        "FilterRules": [{"Name": "prefix", "Value": "logs/"}]}})]},
                replication=dict(Role="example", Rules=[dict(ID="copy", Status="Enabled", Priority=1,
                    Filter={"Prefix": "logs/"}, DeleteMarkerReplication={"Status": "Disabled"},
                    Destination={"Bucket": "arn:aws:s3:::example-copy",
                                 "EncryptionConfiguration": {"ReplicaKmsKeyID": "alias/copy"}})]))
    args = plan.bucket, plan.region, data
    tf = json.loads(export.render(*args, "tofu"))
    assert len(tf["import"]) == len(tf["resource"]) == 12
    assert tf["resource"]["aws_s3_bucket"]["this"]["tags"]["Label"] == "$${example} %%{literal}"
    assert tf["resource"]["aws_s3_bucket_notification"]["this"]["queue"][0]["filter_prefix"] == "logs/"
    assert "ExampleGrant" in tf["resource"]["aws_s3_bucket_policy"]["this"]["policy"]
    rules = tf["resource"]["aws_s3_bucket_replication_configuration"]["this"]["rule"]
    assert rules[0]["destination"][0]["encryption_configuration"][0]["replica_kms_key_id"] == "alias/copy"
    resources = json.loads(export.render(*args, "cloudformation"))["Resources"]
    props = resources["Bucket"]["Properties"]
    assert all(r["DeletionPolicy"] == "Retain" for r in resources.values())
    assert props["CorsConfiguration"]["CorsRules"][0]["ExposedHeaders"] == ["ETag"]
    assert props["ReplicationConfiguration"]["Rules"][0]["Id"] == "copy"
    assert len(props["NotificationConfiguration"]["QueueConfigurations"]) == 2
    assert props["ObjectLockConfiguration"]["Rule"]["DefaultRetention"]["Days"] == 30


def test_sample_cli_and_card(tmp_path, monkeypatch):
    sample = Sample(Settings(), folder=tmp_path)
    monkeypatch.setattr("tidewater_s3.last_good.load", lambda _, **k: (sample.settings, "", []))
    root = tmp_path / "modules"
    out = io.StringIO()
    assert main(["export", "--all", "--out", str(root), "--json"], aws=sample.aws, out=out) == 0
    modules = json.loads(out.getvalue())["modules"]
    assert len(modules) > 1
    for name, content in modules.items():
        assert (root / name / "main.tf.json").read_text() == content
        assert json.loads(content)["resource"]["aws_s3_bucket"]["this"]["tags"]["ManagedBy"]
    name = next(iter(modules))
    tool = BucketsTool(sample.settings, sample.aws, sample.state)
    card = tool.page(f"buckets/{name}/export", {}, None)
    assert "Example" in card["details"] and card["facts"][0]["value"] == modules[name]
    assert all(f["copy"] for f in card["facts"])
    path = tmp_path / "bucket.json"
    args = ["export", name, "--out", str(path)]
    assert main(args, aws=sample.aws) == 0
    assert main(args, aws=sample.aws) != 0
    assert path.read_text() == modules[name]


@pytest.mark.parametrize("fmt", export.FORMATS)
def test_optional_validator(tmp_path, fmt):
    if fmt == "cloudformation":
        if not shutil.which("cfn-lint"):
            pytest.skip("cfn-lint unavailable")
        subprocess.run(["cfn-lint", str(SNAPSHOTS / "template.json")], check=True)
        return
    if not shutil.which(fmt):
        pytest.skip(f"{fmt} unavailable")
    shutil.copy(SNAPSHOTS / "main.tf.json", tmp_path)
    # Use a prepopulated mirror in CI. Never contact a registry during offline tests.
    mirror = os.environ.get("S3_EXPORT_PROVIDER_MIRROR")
    if mirror:
        subprocess.run([fmt, "init", "-backend=false", "-input=false", "-plugin-dir=" + mirror],
                       cwd=tmp_path, check=True)
    result = subprocess.run([fmt, "validate", "-no-color"], cwd=tmp_path, capture_output=True, text=True)
    if not mirror and "Missing required provider" in result.stderr and "hashicorp/aws" in result.stderr:
        pytest.skip("AWS provider unavailable offline")
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("args", [[], ["example-project", "--all"], ["--all", "--plan-file", "plan.json"]])
def test_ambiguous_or_missing_input_refused_before_reads(args):
    out = io.StringIO()
    assert main(["export", "--json", *args], aws=object(), out=out) == 1
    assert json.loads(out.getvalue())["error"] == "refused"


def test_partial_plan_refused(tmp_path):
    from dataclasses import replace

    path = tmp_path / "partial.json"
    replace(example(), expected={"notifications": {}}, action="notify").write(path)
    assert main(["export", "--plan-file", str(path)], aws=object()) == 1
