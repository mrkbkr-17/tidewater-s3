"""Buckets with MFA delete on: shown on the bucket page and in check, plans that would delete versions or change
versioning refused plainly with the root MFA step, a saved plan refused at apply if MFA delete was turned on, and
the stand-in AWS refusing as S3 does (versioning changes without the MFA header, lifecycle rules on such a bucket,
permanent version deletes). Offline only, on the stand-in AWS (the sample's made-up account and SampleFiles); no
AWS, no network."""

from __future__ import annotations

import copy
import io
import json
from datetime import datetime, timedelta, timezone

import pytest
from tidewater_toolkit.testing import ACCOUNT

from tidewater_s3 import files as F
from tidewater_s3 import protection as PR
from tidewater_s3.cli import main
from tidewater_s3.empty import plan_empty
from tidewater_s3.sample import Sample, SampleError
from tidewater_s3.settings import Settings
from tidewater_s3.web import BucketsTool, S3Service, openapi_doc

NOW = datetime(2026, 12, 22, 9, 0, tzinfo=timezone.utc)
FILES_BUCKET = "made-up-mfa-files"


@pytest.fixture
def no_aws(monkeypatch):
    import boto3
    import socket

    def refused(*a, **k):
        raise AssertionError("reached for AWS or the network")
    monkeypatch.setattr(boto3, "Session", refused)
    monkeypatch.setattr(boto3, "client", refused)
    monkeypatch.setattr(socket.socket, "connect", refused)
    monkeypatch.setattr(socket, "create_connection", refused)


@pytest.fixture
def sample(no_aws, monkeypatch, tmp_path):
    import tidewater_s3.cli as cli
    sm = Sample(Settings(token_file=str(tmp_path / "console.token"), tag_rules_file=str(tmp_path / "tags.toml")),
                now=lambda: NOW, folder=tmp_path / "state")
    monkeypatch.setattr(cli.LAST_GOOD, "load", lambda path=None, **k: (sm.settings, "", []))
    yield sm
    sm.close()


def bucket(sm, prefix: str) -> str:
    return next(n for n in sorted(sm.aws.world.buckets) if n.startswith(prefix + "-"))


def mfa_on(sm, name: str, status: str = "Enabled", keep_lifecycle: bool = False) -> None:
    """The made-up bucket as S3 would have it with MFA delete on: no lifecycle configuration unless asked."""
    w = sm.aws.world.buckets[name]
    if not keep_lifecycle:
        w["config"].pop("lifecycle", None)
    w["config"]["versioning"] = {"Status": status, "MFADelete": "Enabled"}


def run(sm, *argv, files=None):
    out, err = io.StringIO(), io.StringIO()
    code = main(list(argv), aws=sm.aws, out=out, err=err, inp=io.StringIO(""), files=files)
    return code, out.getvalue(), err.getvalue()


def refused_json(sm, *argv) -> dict:
    code, out, err = run(sm, *argv, "--json")
    assert code == 1, (argv, out, err)
    doc = json.loads(out)
    assert doc["error"] == "refused" and "root MFA step" in doc["message"], doc
    return doc


# ------------------------------------------------------------------ the stand-in AWS answers as S3 does

def test_the_stand_in_refuses_mfa_delete_with_a_lifecycle_configuration(sample):
    name = bucket(sample, "chen-li")
    s3 = sample.aws.s3("us-east-1")
    with pytest.raises(SampleError) as e:
        s3.put_bucket_versioning(Bucket=name, VersioningConfiguration={"Status": "Enabled", "MFADelete": "Enabled"},
                                 MFA="made-up 123456")
    assert e.value.response["Error"]["Code"] == "InvalidBucketState"
    assert "lifecycle configuration" in e.value.response["Error"]["Message"]


def test_the_stand_in_asks_for_mfa_to_change_versioning_and_refuses_lifecycle(sample):
    name = bucket(sample, "chen-li")
    sample.aws.world.buckets[name]["config"].pop("lifecycle", None)
    s3 = sample.aws.s3("us-east-1")
    with pytest.raises(SampleError) as e:
        s3.put_bucket_versioning(Bucket=name, VersioningConfiguration={"Status": "Enabled", "MFADelete": "Enabled"})
    assert e.value.response["Error"]["Code"] == "InvalidRequest"
    s3.put_bucket_versioning(Bucket=name, VersioningConfiguration={"Status": "Enabled", "MFADelete": "Enabled"},
                             MFA="made-up 123456")
    assert s3.get_bucket_versioning(Bucket=name) == {"Status": "Enabled", "MFADelete": "Enabled"}
    with pytest.raises(SampleError) as e:
        s3.put_bucket_versioning(Bucket=name, VersioningConfiguration={"Status": "Suspended"})
    assert e.value.response["Error"]["Code"] == "InvalidRequest"
    s3.put_bucket_versioning(Bucket=name, VersioningConfiguration={"Status": "Suspended"}, MFA="made-up 123456")
    assert s3.get_bucket_versioning(Bucket=name)["Status"] == "Suspended"
    with pytest.raises(SampleError) as e:
        s3.put_bucket_lifecycle_configuration(Bucket=name, LifecycleConfiguration={"Rules": []})
    assert e.value.response["Error"]["Code"] == "InvalidBucketState"


def test_sample_files_stand_in_asks_for_mfa_for_versioning_and_version_deletes():
    with pytest.raises(SampleError) as e:
        F.SampleFiles([FILES_BUCKET], NOW, lifecycle={FILES_BUCKET: {"Rules": [{"ID": "x", "Status": "Enabled"}]}}) \
            .put_bucket_versioning(Bucket=FILES_BUCKET,
                                   VersioningConfiguration={"Status": "Enabled", "MFADelete": "Enabled"},
                                   MFA="made-up 123456")
    assert e.value.response["Error"]["Code"] == "InvalidBucketState"
    sf = F.SampleFiles([FILES_BUCKET], NOW)
    with pytest.raises(SampleError) as e:
        sf.put_bucket_versioning(Bucket=FILES_BUCKET,
                                 VersioningConfiguration={"Status": "Enabled", "MFADelete": "Enabled"})
    assert e.value.response["Error"]["Code"] == "InvalidRequest"
    sf.put_bucket_versioning(Bucket=FILES_BUCKET,
                             VersioningConfiguration={"Status": "Enabled", "MFADelete": "Enabled"}, MFA="made-up 123456")
    assert sf.get_bucket_versioning(Bucket=FILES_BUCKET) == {"Status": "Enabled", "MFADelete": "Enabled"}
    with pytest.raises(SampleError) as e:
        sf.delete_object(Bucket=FILES_BUCKET, Key="README.txt", VersionId="v0a")
    assert e.value.response["Error"]["Code"] == "InvalidRequest"
    assert sf.delete_object(Bucket=FILES_BUCKET, Key="README.txt", VersionId="v0a", MFA="made-up 123456") == {
        "VersionId": "v0a"}
    assert (FILES_BUCKET, "README.txt") not in sf.files
    sf.put_bucket_versioning(Bucket=FILES_BUCKET, VersioningConfiguration={"Status": "Suspended"}, MFA="made-up 123456")
    sf.put_object(Bucket=FILES_BUCKET, Key="README.txt", Body=b"null version")
    with pytest.raises(SampleError) as e:
        sf.delete_object(Bucket=FILES_BUCKET, Key="README.txt")
    assert e.value.response["Error"]["Code"] == "InvalidRequest"
    with pytest.raises(SampleError) as e:
        sf.put_bucket_versioning(Bucket=FILES_BUCKET, VersioningConfiguration={"Status": "Enabled"})
    assert e.value.response["Error"]["Code"] == "InvalidRequest"


# ------------------------------------------------------------------ shown on the bucket page and in check

def test_the_bucket_page_shows_mfa_delete_when_it_is_on(sample):
    tool = BucketsTool(sample.settings, sample.aws, sample.state, clock=lambda: NOW.timestamp())
    svc = S3Service(tool, open=True, tool_id=sample.settings.plugin_id, openapi_doc=openapi_doc())
    name = bucket(sample, "chen-li")
    status, page = svc.handle("GET", f"/v1/pages/buckets/{name}", {}, b"")
    assert status == 200
    assert "MFA delete" not in [f["label"] for f in page["facts"] if f.get("group") == PR.GROUP]
    mfa_on(sample, name)
    status, page = svc.handle("GET", f"/v1/pages/buckets/{name}", {}, b"")
    assert status == 200
    facts = {f["label"]: f for f in page["facts"] if f.get("group") == PR.GROUP}
    assert list(facts) == ["Versioning", "MFA delete", "Object lock"]
    assert facts["MFA delete"]["value"] == "on"
    assert "root MFA step" in facts["MFA delete"]["details"] and "root user" in facts["MFA delete"]["details"]


def test_check_says_mfa_delete_is_on_and_its_fix_plan_is_refused(sample):
    name = bucket(sample, "chen-li")
    mfa_on(sample, name)
    code, out, err = run(sample, "check", "--fix-plan", "--json")
    assert code == 3, (out, err)
    doc = json.loads(out)
    row = next(b for b in doc["buckets"] if b["bucket"] == name)
    assert "MFA delete is on" in row["message"] and "root user" in row["message"]
    assert "root MFA step" in row["fix_plan_error"]
    assert "fix_plan" not in row


# ------------------------------------------------------------------ plans that would delete versions

@pytest.mark.parametrize("argv, says", [
    (["empty"], "delete object versions"),
    (["change", "--owner", "sales"], "delete object versions"),
    (["change", "--retention", "7"], "delete object versions"),
    (["storage", "--old-version-days", "1"], "delete object versions"),
])
def test_a_plan_that_would_delete_versions_says_it_needs_the_root_mfa_step(sample, argv, says):
    name = bucket(sample, "chen-li")
    mfa_on(sample, name)
    before = copy.deepcopy(sample.aws.world.buckets[name]["config"])
    doc = refused_json(sample, argv[0], name, *argv[1:])
    assert "lifecycle" in doc["problems"]
    assert "MFA delete is on" in doc["message"] and "root user" in doc["message"] and says in doc["message"]
    assert sample.aws.world.buckets[name]["config"] == before


def test_the_text_refusal_is_one_line_with_the_root_mfa_step(sample):
    name = bucket(sample, "chen-li")
    mfa_on(sample, name)
    code, out, err = run(sample, "empty", name)
    assert code == 1 and out == ""
    lines = err.splitlines()
    assert len(lines) == 1 and lines[0].startswith("Refused: lifecycle: ")
    assert "root MFA step" in lines[0] and "root user" in lines[0]


def test_empty_apply_is_refused_before_any_call(sample):
    name = bucket(sample, "chen-li")
    mfa_on(sample, name)
    before = copy.deepcopy(sample.aws.world.buckets[name]["config"])
    doc = refused_json(sample, "empty", name, "--apply", "--confirm", name)
    assert "lifecycle" in doc["problems"]
    assert sample.aws.world.buckets[name]["config"] == before


def test_a_plan_that_would_change_versioning_says_it_needs_the_root_mfa_step(sample):
    name = bucket(sample, "shop-prod")
    mfa_on(sample, name, status="Suspended", keep_lifecycle=True)
    before = copy.deepcopy(sample.aws.world.buckets[name]["config"])
    doc = refused_json(sample, "change", name, "--owner", "sales")
    assert set(doc["problems"]) == {"versioning"}
    assert "changing versioning needs the root MFA step" in doc["message"]
    assert sample.aws.world.buckets[name]["config"] == before


def test_the_console_refuses_plans_on_an_mfa_delete_bucket_plainly(sample):
    name = bucket(sample, "chen-li")
    mfa_on(sample, name)
    tool = BucketsTool(sample.settings, sample.aws, sample.state, clock=lambda: NOW.timestamp())
    svc = S3Service(tool, open=True, tool_id=sample.settings.plugin_id, openapi_doc=openapi_doc())
    for action in ("empty", "change"):
        body = {"type": "s3_bucket", "action": action, "bucket": name,
                "fields": {"owner": "sales"} if action == "change" else {}}
        status, doc = svc.handle("POST", "/v1/plan", {"content-type": "application/json"}, json.dumps(body).encode())
        assert status == 422, doc
        assert "root MFA step" in doc["message"] and "lifecycle" in doc["problems"]


def test_a_saved_plan_is_refused_at_apply_when_mfa_delete_was_turned_on(sample, tmp_path):
    name = bucket(sample, "chen-li")
    plan = plan_empty(sample.aws.s3, sample.aws.account_id(), sample.settings, name)
    assert any(c.operation == "PutBucketLifecycleConfiguration" for c in plan.calls)
    path = tmp_path / "empty.json"
    plan.write(path)
    mfa_on(sample, name)
    before = copy.deepcopy(sample.aws.world.buckets[name]["config"])
    code, out, err = run(sample, "apply", str(path), "--confirm", name, "--json")
    assert code == 1, (out, err)
    doc = json.loads(out)
    assert doc["status"] == "refused" and doc["result"]["status"] == "refused"
    assert doc["result"]["calls"] == [] and "root MFA step" in doc["result"]["message"]
    assert "Nothing was changed" in doc["result"]["message"]
    assert sample.aws.world.buckets[name]["config"] == before


def test_a_plan_that_deletes_no_versions_and_changes_no_versioning_still_works(sample):
    name = bucket(sample, "chen-li")
    mfa_on(sample, name)
    code, out, err = run(sample, "limit", name, "5", "--apply", "--json")
    assert code == 0, (out, err)
    assert json.loads(out)["status"] == "done"
    tags = {t["Key"]: t["Value"] for t in sample.aws.world.buckets[name]["config"]["tagging"]["TagSet"]}
    assert tags["TwSizeLimitGB"] == "5"


# ------------------------------------------------------------------ files on your own sign-in

def test_rm_for_good_while_paused_with_mfa_delete_on_is_refused():
    access = F.SampleFilesAccess(ACCOUNT, [FILES_BUCKET], NOW - timedelta(days=5))
    raw = access.client("s3", "us-east-1")
    raw.put_bucket_versioning(Bucket=FILES_BUCKET,
                              VersioningConfiguration={"Status": "Enabled", "MFADelete": "Enabled"}, MFA="made-up 123456")
    raw.put_bucket_versioning(Bucket=FILES_BUCKET, VersioningConfiguration={"Status": "Suspended"}, MFA="made-up 123456")
    raw.put_object(Bucket=FILES_BUCKET, Key="README.txt", Body=b"null version")
    before = list(raw.files[(FILES_BUCKET, "README.txt")])
    out, err = io.StringIO(), io.StringIO()
    code = main(["rm", FILES_BUCKET, "README.txt", "--for-good", "--confirm", "README.txt", "--json"],
                out=out, err=err, inp=io.StringIO(""), files=access)
    assert code == 1, (out.getvalue(), err.getvalue())
    doc = json.loads(out.getvalue())
    assert doc["error"] == "refused"
    assert "root MFA step" in doc["message"] and "nothing was deleted" in doc["message"]
    assert raw.files[(FILES_BUCKET, "README.txt")] == before
