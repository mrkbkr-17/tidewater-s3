"""Encryption as it is, for each bucket and each file: SSE-S3, KMS (your key or AWS's), dual-layer KMS, SSE-C and none.

Runs on the made-up account of sample mode, and on Moto in the extra run (TW_S3_TEST_MOTO=1). Offline either way. What
Moto does not do as S3 does (files from before 2023, SSE-C without its key, refusals) is stubbed.
"""

import io
import json
import threading
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from tidewater_toolkit.testing import ACCOUNT

from tidewater_s3 import encryption as ENC
from tidewater_s3 import files as F
from tidewater_s3.cli import main
from tidewater_s3.settings import Settings
from tidewater_s3.verify import describe

from test_files import access
from test_page_api import get, service  # noqa: F401  (the fixture: the service over Moto or the sample account)
from test_s3_round_trip import backend  # noqa: F401  (the fixture: Moto, or the sample with no network)

BUCKET = "enc-dev-use1-a7f3"
KEY = f"arn:aws:kms:us-east-1:{ACCOUNT}:key/00000000-1111-2222-3333-44444444abcd"
AWS_ALIAS = f"arn:aws:kms:us-east-1:{ACCOUNT}:alias/aws/s3"
NOW = datetime(2026, 12, 19, 1, 0, tzinfo=timezone.utc)

# (the bucket's default, what the bucket page says, a word of its details, how the How to access note starts)
BUCKETS = {
    "SSE-S3": ({"SSEAlgorithm": "AES256"}, "Standard encryption", None, "Not used"),
    "your KMS key": ({"SSEAlgorithm": "aws:kms", "KMSMasterKeyID": KEY}, "Your own encryption key", KEY, "Readers also need kms:Decrypt"),
    "dual-layer": ({"SSEAlgorithm": "aws:kms:dsse", "KMSMasterKeyID": KEY}, "Dual-layer KMS", KEY,
                   "Readers also need kms:Decrypt"),
    "AWS's KMS key, not named": ({"SSEAlgorithm": "aws:kms"}, "KMS key", "aws/s3", "AWS's own key for S3"),
    "AWS's KMS key, by alias": ({"SSEAlgorithm": "aws:kms", "KMSMasterKeyID": AWS_ALIAS}, "KMS key", "aws/s3",
                                "AWS's own key for S3"),
    "dual-layer, AWS's key": ({"SSEAlgorithm": "aws:kms:dsse"}, "Dual-layer KMS", "aws/s3", "AWS's own key for S3"),
}


def facts(doc):
    return {f["label"]: f for f in doc["facts"]}


@pytest.fixture
def bucket(service):  # noqa: F811
    s3 = service.tool.aws.s3("us-east-1")
    raw = getattr(s3, "_client", s3)
    raw.create_bucket(Bucket=BUCKET)
    raw.put_bucket_tagging(Bucket=BUCKET, Tagging={"TagSet": [{"Key": "ManagedBy", "Value": service.tool.s.managed_by}]})
    return SimpleNamespace(s3=s3, raw=raw)


def set_default(bucket, default):
    bucket.raw.put_bucket_encryption(Bucket=BUCKET, ServerSideEncryptionConfiguration={
        "Rules": [{"ApplyServerSideEncryptionByDefault": default}]})


@pytest.mark.parametrize("case", BUCKETS)
def test_each_bucket_setting_reads_as_what_it_is(case, service, bucket):  # noqa: F811
    default, value, details, note = BUCKETS[case]
    set_default(bucket, default)
    shown = facts(get(service, f"buckets/{BUCKET}", 200))["Encryption"]
    assert shown["value"] == value
    assert details in shown["details"] if details else not shown.get("details")
    kms = facts(get(service, f"buckets/{BUCKET}/access", 200))["KMS key"]
    assert kms["value"].startswith(note), kms
    assert ("other accounts cannot read" in " ".join(kms["value"].split())) is ("AWS's" in case)


def test_a_bucket_with_no_default_says_so(service, bucket, backend):  # noqa: F811
    if backend is None:
        bucket.raw.delete_bucket_encryption(Bucket=BUCKET)
    found = describe(bucket.s3, BUCKET, ACCOUNT)
    assert found["encryption"] == {"algorithm": None, "kms_key": None} and "bucket_key" not in found
    shown = facts(get(service, f"buckets/{BUCKET}", 200))["Encryption"]
    assert (shown["value"], shown["details"]) == ("No default set", "S3 still encrypts new files, with its own keys")


def test_an_algorithm_the_tool_does_not_know_is_shown_as_s3_names_it():
    assert ENC.bucket_words({"algorithm": "aws:new", "kms_key": None}) == ("aws:new", None)
    assert ENC.of_file({"ServerSideEncryption": "aws:new"})["kind"] == "other"


def test_who_can_reach_it_tells_your_key_from_the_one_aws_keeps(service, bucket):  # noqa: F811
    for default, words in (({"SSEAlgorithm": "aws:kms", "KMSMasterKeyID": KEY}, "This bucket has its own "),
                           ({"SSEAlgorithm": "aws:kms"}, "other accounts cannot read its files")):
        set_default(bucket, default)
        said = facts(get(service, f"buckets/{BUCKET}/who", 200))["Encryption key"]["value"]
        assert words in said and "key" in said and ("its own " in said) is ("KMSMasterKeyID" in default), said
    set_default(bucket, {"SSEAlgorithm": "AES256"})
    shown = facts(get(service, f"buckets/{BUCKET}/who", 200))
    assert "Encryption key" not in shown and "KMS key" not in shown


# ------------------------------------------------------------ each file

def tw(files, *argv):
    out, err = io.StringIO(), io.StringIO()
    code = main(list(argv), out=out, err=err, files=files)
    assert code == 0, (argv, out.getvalue(), err.getvalue())
    return out.getvalue()


def listed(files, *argv):
    return {f["key"]: f for f in json.loads(tw(files, "files", BUCKET, "--encryption", "--json", *argv))["files"]}


def test_files_keep_the_encryption_they_were_written_with(backend):  # noqa: F811
    """One bucket whose default changed: each file and each version says its own, not the bucket's of today."""
    if backend is not None:
        pytest.skip("the made-up files have one encryption for each bucket; Moto keeps each file's own")
    import boto3
    s3 = boto3.client("s3", region_name="us-east-1")
    key = boto3.client("kms", region_name="us-east-1").create_key()["KeyMetadata"]["Arn"]
    s3.create_bucket(Bucket=BUCKET)
    s3.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})

    def default(**kw):
        s3.put_bucket_encryption(Bucket=BUCKET, ServerSideEncryptionConfiguration={"Rules": [
            {"ApplyServerSideEncryptionByDefault": kw, "BucketKeyEnabled": "KMSMasterKeyID" in kw}]})
    default(SSEAlgorithm="AES256")
    first = s3.put_object(Bucket=BUCKET, Key="a.txt", Body=b"one")["VersionId"]
    s3.put_object(Bucket=BUCKET, Key="old.txt", Body=b"old")
    default(SSEAlgorithm="aws:kms", KMSMasterKeyID=key)
    second = s3.put_object(Bucket=BUCKET, Key="a.txt", Body=b"two")["VersionId"]
    s3.put_object(Bucket=BUCKET, Key="asked.txt", Body=b"x", ServerSideEncryption="AES256")
    files = F.FilesAccess(None, Settings())
    found = {k: (f["encrypted_with"]["kind"], f["encrypted_with"]["kms_key"]) for k, f in listed(files).items()}
    assert found == {"a.txt": ("kms", key), "old.txt": ("s3", None), "asked.txt": ("s3", None)}
    s3.delete_object(Bucket=BUCKET, Key="a.txt")
    versions = {v["version_id"]: v["encrypted_with"] for v in listed(files, "--versions")["a.txt"]["versions"]}
    marker = next(v for k, v in versions.items() if k not in (first, second))
    assert versions[first]["kind"] == "s3" and versions[second]["kms_key"] == key and marker is None
    text = tw(files, "files", BUCKET, "--versions", "--encryption")
    assert f"KMS key {key}" in text and text.count("S3 managed") == 3


def test_made_up_files_follow_their_bucket():
    files = F.SampleFilesAccess(ACCOUNT, [BUCKET, "plain"], NOW, None, {BUCKET: {"algorithm": "aws:kms", "kms_key": KEY}})
    assert {f["encrypted_with"]["kms_key"] for f in listed(files).values()} == {KEY}
    plain = json.loads(tw(files, "files", "plain", "--encryption", "--json"))["files"]
    assert {f["encrypted_with"]["kind"] for f in plain} == {"s3"}
    old = listed(files, "notes", "--versions")["notes/plan.md"]["versions"]
    assert [v["encrypted_with"] and v["encrypted_with"]["kind"] for v in old] == [None, "kms", "kms"]
    assert "KMS key " + KEY in tw(files, "files", BUCKET, "notes", "--versions", "--encryption")


def test_without_the_option_nothing_more_is_asked():
    files = F.SampleFilesAccess(ACCOUNT, [BUCKET], NOW)
    files.files.head_object = None      # any call fails
    doc = json.loads(tw(files, "files", BUCKET, "--json"))
    assert doc["files"] and not any("encrypted_with" in f for f in doc["files"])


class Refused(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code, "Message": ""}}


HEADS = {
    "s3": ({"ServerSideEncryption": "AES256"}, "s3", "S3 managed"),
    "kms": ({"ServerSideEncryption": "aws:kms", "SSEKMSKeyId": KEY, "BucketKeyEnabled": True}, "kms", f"KMS key {KEY}"),
    "dual": ({"ServerSideEncryption": "aws:kms:dsse", "SSEKMSKeyId": KEY}, "kms-dual-layer", f"Dual-layer KMS {KEY}"),
    "before 2023": ({}, "none", "not encrypted"),
    "SSE-C": (Refused("400"), "customer-key", "a key its uploader keeps (SSE-C)"),
    "refused": (Refused("403"), "not-read", "encryption not read"),
    "gone since": (Refused("404"), "not-read", "encryption not read"),
}


def a_listing(*names):
    return {"bucket": BUCKET, "prefix": "", "versions": False, "folders": [], "count": len(names), "next": None, "files": [
        {"name": n, "key": n, "kind": "file", "size": 1, "storage_class": "STANDARD", "modified": ""} for n in names]}


def test_every_answer_s3_can_give_for_a_file():
    class S3:
        def head_object(self, Bucket, Key, ExpectedBucketOwner):
            assert (Bucket, ExpectedBucketOwner) == (BUCKET, ACCOUNT)
            answer = HEADS[Key][0]
            if isinstance(answer, Exception):
                raise answer
            return answer
    doc = a_listing(*HEADS)
    F.add_details(S3(), BUCKET, ACCOUNT, doc, encryption=True, object_lock=False)
    text = F.list_text(doc).splitlines()
    lines = text[1:1 + len(HEADS)]
    assert text[1 + len(HEADS):] == [F.SSE_C_LISTED]     # the SSE-C file says why tw-s3 cannot read it
    for f, line, (_, kind, words) in zip(doc["files"], lines, HEADS.values(), strict=True):
        assert f["encrypted_with"]["kind"] == kind and kind in ENC.KINDS and words in line, (f, line)
    assert [f["encrypted_with"]["bucket_key"] for f in doc["files"]] == [None, True, None, None, None, None, None]


def test_an_aws_fault_is_an_error_not_an_encryption():
    class S3:
        def head_object(self, **kw):
            raise Refused("SlowDown")
    with pytest.raises(Refused):
        F.add_details(S3(), BUCKET, ACCOUNT, a_listing("a"), encryption=True, object_lock=False)


def test_files_are_asked_a_few_at_a_time():
    now, most, lock, gate = [0], [0], threading.Lock(), threading.Barrier(F.HEADS_AT_ONCE, timeout=10)

    class S3:
        def head_object(self, **kw):
            with lock:
                now[0] += 1
                most[0] = max(most[0], now[0])
            gate.wait()
            with lock:
                now[0] -= 1
            return {"ServerSideEncryption": "AES256"}
    doc = a_listing(*map(str, range(F.HEADS_AT_ONCE * 3)))
    F.add_details(S3(), BUCKET, ACCOUNT, doc, encryption=True, object_lock=False)
    assert most[0] <= F.HEADS_AT_ONCE and all(f["encrypted_with"]["kind"] == "s3" for f in doc["files"])


def test_the_files_allow_list_lets_the_one_call_through():
    files, stub, _ = access()
    stub.add_response("head_object", {"ServerSideEncryption": "aws:kms", "SSEKMSKeyId": KEY},
                      {"Bucket": BUCKET, "Key": "a", "ExpectedBucketOwner": ACCOUNT})
    doc = a_listing("a")
    F.add_details(files.client("s3", "us-east-1"), BUCKET, ACCOUNT, doc, encryption=True, object_lock=False)
    assert doc["files"][0]["encrypted_with"] == {"kind": "kms", "kms_key": KEY, "bucket_key": False}
