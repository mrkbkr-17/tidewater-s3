"""Replication as it is shown: the rules on the bucket page, and for each file whether S3 copied it, failed ones too.

Runs on the made-up account of sample mode, and on Moto in the extra run (TW_S3_TEST_MOTO=1). Offline either way. Moto
copies nothing and keeps no copy status, so the status header is put on its files by hand; it also gives every rule back
without its filter, so what filters read as is tested on S3's documented answers.
"""

import io
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from tidewater_toolkit.testing import ACCOUNT

from tidewater_s3 import copy_status as C
from tidewater_s3 import files as F
from tidewater_s3.cli import main
from tidewater_s3.replication import RULE_ID, SHOWN, copy_roles, describe_replication, replication_details
from tidewater_s3.settings import Settings

from test_page_api import get, service  # noqa: F401  (the fixture: the service over Moto or the sample account)
from test_replicate_coverage import FakeS3, plan, run_apply, world  # noqa: F401  (made-up bucket readings)
from test_s3_round_trip import backend  # noqa: F401  (the fixture: Moto, or the sample with no network)

BUCKET, DEST = "rep-dev-use1-a7f3", "rep-copy-use1-b8g4"
ROLE = f"arn:aws:iam::{ACCOUNT}:role/tidewater-s3-replication"
KEY = f"arn:aws:kms:us-east-1:{ACCOUNT}:key/00000000-1111-2222-3333-44444444abcd"
STATES = {"done.txt": "COMPLETED", "wait.txt": "PENDING", "bad.txt": "FAILED", "twin.txt": "REPLICA", "old.txt": None}
KINDS = {"done.txt": "completed", "wait.txt": "pending", "bad.txt": "failed", "twin.txt": "copy", "old.txt": "none"}


def rule(ident=RULE_ID, status="Enabled", dest=DEST, **more):
    return {"ID": ident, "Priority": 1, "Status": status, "Filter": {"Prefix": ""},
            "DeleteMarkerReplication": {"Status": "Disabled"},
            "Destination": {"Bucket": f"arn:aws:s3:::{dest}"}, **more}


def config(*rules):
    return {"Role": ROLE, "Rules": list(rules)}


# ------------------------------------------------------------ the rules

@pytest.mark.parametrize("more, words", [
    ({"Filter": {"Prefix": "raw/"}}, f"to {DEST} (folder raw/), stored as Standard"),
    ({"Filter": {"Prefix": "raw/2026-"}}, f"to {DEST} (names starting with raw/2026-), stored as Standard"),
    ({"Filter": {"Tag": {"Key": "team", "Value": "sales"}}}, f"to {DEST} (tagged team=sales), stored as Standard"),
    ({"Filter": {"And": {"Prefix": "x/", "Tags": [{"Key": "a", "Value": "1"}, {"Key": "b", "Value": "2"}]}}},
     f"to {DEST} (folder x/, tagged a=1 and b=2), stored as Standard"),
    ({"DeleteMarkerReplication": {"Status": "Enabled"}}, f"to {DEST}, stored as Standard, deletes too"),
    ({"Status": "Disabled"}, f"to {DEST}, stored as Standard (paused)"),
    ({"ID": "by-hand"}, f"to {DEST}, stored as Standard (not made by this tool)"),
    ({"Destination": {}}, "to ?, stored as Standard"),
])
def test_a_rule_in_words(more, words):
    assert describe_replication(config({**rule(), **more})) == words


def test_the_older_form_of_a_rule_copies_deletes():
    old = {"ID": "old", "Status": "Enabled", "Prefix": "a/", "Destination": {"Bucket": f"arn:aws:s3:::{DEST}"}}
    assert "(folder a/), stored as Standard, deletes too" in describe_replication(config(old))


def test_many_rules_are_shortened_paused_ones_last():
    rules = [rule(f"r{i:03}", "Disabled" if i < 50 else "Enabled") for i in range(100)]
    text = describe_replication(config(*rules))
    assert text.startswith("100 rules: ") and text.endswith(f"and {100 - SHOWN} more") and "paused" not in text
    assert describe_replication(None) == describe_replication(config()) == "off"


def test_what_is_left_out_is_said():
    kms_rule = rule(SourceSelectionCriteria={"SseKmsEncryptedObjects": {"Status": "Enabled"}})
    look = f"tw-s3 files {BUCKET} --replication"
    assert look not in replication_details(None, BUCKET, True)
    assert "Paused: new files are not copied." in replication_details(config(rule(status="Disabled")), BUCKET, False)
    for rules, kms, words in (((rule(),), True, "KMS key are not copied, and"), ((rule(), kms_rule), True, "by 1 of 2 rules"),
                              ((kms_rule,), True, None), ((rule(),), False, None)):
        text = replication_details(config(*rules), BUCKET, kms)
        assert look in text and (words in text if words else "not copied" not in text)


def test_a_plan_says_when_it_takes_off_a_filter_set_by_hand(world):  # noqa: F811
    s3 = FakeS3()
    run_apply(plan(s3), s3)
    assert not any("narrowed by hand" in n for n in plan(s3).notes)
    s3.config["Rules"][0]["Filter"] = {"And": {"Prefix": "raw/", "Tags": [{"Key": "k", "Value": "v"}]}}
    p = plan(s3)
    assert p.calls and any("narrowed by hand" in n and "folder raw/, tagged k=v" in n for n in p.notes)


def test_the_bucket_page_shows_the_rules(service):  # noqa: F811
    s3 = service.tool.aws.s3("us-east-1")
    raw = getattr(s3, "_client", s3)
    raw.create_bucket(Bucket=BUCKET)
    raw.put_bucket_tagging(Bucket=BUCKET, Tagging={"TagSet": [{"Key": "ManagedBy", "Value": service.tool.s.managed_by}]})
    raw.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})

    def fact():
        return next(f for f in get(service, f"buckets/{BUCKET}", 200)["facts"] if f["label"] == "Replication")
    assert fact()["value"] == "off"
    raw.put_bucket_replication(Bucket=BUCKET, ReplicationConfiguration=config(rule(), rule("by-hand", "Disabled")))
    shown = fact()
    assert shown["value"] == (f"to {DEST}, stored as Standard; to {DEST}, stored as Standard (paused) (not made by this tool)")
    assert "--replication" in shown["details"] and "not copied" not in shown["details"]
    raw.put_bucket_encryption(Bucket=BUCKET, ServerSideEncryptionConfiguration={"Rules": [
        {"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "aws:kms", "KMSMasterKeyID": KEY}}]})
    assert "KMS key are not copied" in fact()["details"]


# ------------------------------------------------------------ each file

@pytest.fixture
def store(backend):  # noqa: F811
    """A bucket with one file in each state."""
    if backend is None:
        import boto3
        from moto.s3.models import s3_backends
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        client.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
        files = F.FilesAccess(None, Settings())

        def mark(key, status):
            s3_backends[ACCOUNT]["aws"].get_object(BUCKET, key).metadata["x-amz-replication-status"] = status
    else:
        files = F.SampleFilesAccess(ACCOUNT, [BUCKET], datetime(2026, 12, 19, tzinfo=timezone.utc))
        client = files.client("s3", "us-east-1")
        client.files.clear()

        def mark(key, status):
            client.files[(BUCKET, key)][-1].copied = status
    for key, status in STATES.items():
        client.put_object(Bucket=BUCKET, Key=key, Body=b"one")
        if status:
            mark(key, status)
    return SimpleNamespace(files=files, client=client, mark=mark)


def tw(files, *argv):
    out, err = io.StringIO(), io.StringIO()
    code = main(["files", BUCKET, *argv], out=out, err=err, files=files)
    assert code == 0, (argv, out.getvalue(), err.getvalue())
    return out.getvalue()


def test_each_state_is_shown(store):
    doc = json.loads(tw(store.files, "--replication", "--json"))
    assert {f["key"]: f["replication"] for f in doc["files"]} == KINDS
    text = tw(store.files, "--replication")
    lines = {line.split()[0]: line for line in text.splitlines() if line.split()[0] in KINDS}
    assert all(lines[k].endswith(C.WORDS[kind]) for k, kind in KINDS.items())


def test_failed_files_are_explained_with_the_way_out(store):
    text = tw(store.files, "--replication")
    assert "Copy failed (1 here)" in text and "does not try again by itself" in text
    assert f"tw-s3 replicate {BUCKET} DEST --existing" in text and "Waiting to be copied:" in text
    for key in ("bad.txt", "wait.txt"):
        store.mark(key, "COMPLETED")
    text = tw(store.files, "--replication")
    assert "failed" not in text.lower() and "Waiting" not in text and "Not set to be copied:" in text


def test_each_version_has_its_own_state(store):
    newer = store.client.put_object(Bucket=BUCKET, Key="bad.txt", Body=b"two")["VersionId"]
    store.mark("bad.txt", "COMPLETED")
    marker = store.client.delete_object(Bucket=BUCKET, Key="bad.txt")["VersionId"]
    found = next(f for f in json.loads(tw(store.files, "--versions", "--replication", "--json"))["files"] if f["key"] == "bad.txt")
    states = {v["version_id"]: v["replication"] for v in found["versions"]}
    assert (states.pop(marker), states.pop(newer), *states.values()) == (None, "completed", "failed")
    assert "replication" not in found
    assert "COPY FAILED" in tw(store.files, "--versions", "--replication")


def test_without_the_option_nothing_is_asked_or_said(store):
    doc = json.loads(tw(store.files, "--json"))
    assert not any("replication" in f for f in doc["files"]) and "copied" not in tw(store.files)


class Refused(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code, "Message": ""}}


@pytest.mark.parametrize("answer, kind", [
    ({"ReplicationStatus": "COMPLETE"}, "completed"), ({"ReplicationStatus": "NEW"}, "other"), ({}, "none"),
    (Refused("403"), "not-read"), (Refused("404"), "not-read"), (Refused("400"), "not-read")])
def test_every_other_answer(answer, kind):
    class S3:
        calls = 0

        def head_object(self, **kw):
            self.calls += 1
            if isinstance(answer, Exception):
                raise answer
            return answer
    s3 = S3()
    doc = {"bucket": BUCKET, "prefix": "", "versions": False, "folders": [], "count": 1, "next": None, "files": [
        {"name": "a", "key": "a", "kind": "file", "size": 1, "storage_class": "STANDARD", "modified": ""}]}
    F.add_details(s3, BUCKET, ACCOUNT, doc, encryption=True, object_lock=True, replication=True)
    assert s3.calls == 1 and doc["files"][0]["replication"] == kind and kind in C.KINDS
    assert C.WORDS[kind] in F.list_text(doc)


def test_the_sample_has_both_ends_of_a_copy():
    assert copy_roles({"a": config(rule(dest="b")), "b": None, "c": None}) == {"a": "from", "b": "to"}
    files = F.SampleFilesAccess(ACCOUNT, [BUCKET, DEST], datetime(2026, 12, 19, tzinfo=timezone.utc), copies={BUCKET: "from"})
    assert {f["replication"] for f in json.loads(tw(files, "reports", "--replication", "--json"))["files"]} == {"none", "failed"}
