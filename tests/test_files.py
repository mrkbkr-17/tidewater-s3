"""Files on the person's own sign-in (plan G1): list, get, put, link, rm, restore.

Every client is a real boto3 client behind botocore's Stubber (made-up keys, no network): each call's exact
parameters are checked, and FilesAccess's own allow-list stands in front of it.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import boto3
import pytest
from botocore.stub import ANY, Stubber
from tidewater_toolkit.aws import CallRefused

from conftest import typed_in
from tidewater_s3 import files as F
from tidewater_s3.cli import main
from tidewater_s3.grants import Grant
from tidewater_s3.settings import Settings, SettingsError, from_dict
from tidewater_s3.setup import plan_setup

ACCOUNT = "111122223333"   # AWS's own documentation example
BUCKET = "crm-prod-use1-k3x9"
RESTORES = {"OptionalObjectAttributes": ["RestoreStatus"]}     # every listing asks whether archived files are restored
PERSON_ARN = f"arn:aws:sts::{ACCOUNT}:assumed-role/AWSReservedSSO_Work_0123/dana"
NOW = datetime(2026, 12, 18, 4, 0, tzinfo=timezone.utc)


def sha(data: bytes) -> str:
    return base64.b64encode(hashlib.sha256(data).digest()).decode()


class StubSession:
    """A boto3 session whose clients are stubbed (made-up keys); the stubbers are kept by service."""

    def __init__(self, ends: datetime | None = None) -> None:
        self.stubbers: dict[str, Stubber] = {}
        self.ends = ends

    def client(self, service, region_name=None, config=None):
        raw = boto3.client(service, region_name=region_name, aws_access_key_id="testing",
                           aws_secret_access_key="testing", aws_session_token="testing", config=config)
        stub = Stubber(raw)
        stub.activate()
        self.stubbers[service] = stub
        return raw

    def get_credentials(self):
        class C:
            pass
        c = C()
        if self.ends is not None:
            c._expiry_time = self.ends
        return c


def access(settings: Settings | None = None, ends: datetime | None = None, arn: str = PERSON_ARN):
    """FilesAccess on a stubbed session, with STS saying who it is and HeadBucket the region queued."""
    s = settings or Settings()
    session = StubSession(ends)
    fa = F.FilesAccess("me", s, session=session)
    fa.client("sts", "us-east-1")
    sts = session.stubbers["sts"]
    sts.add_response("get_caller_identity", {"Arn": arn, "Account": ACCOUNT, "UserId": "AROAEXAMPLE:dana"})
    fa.client("s3", "us-east-1")
    return fa, session.stubbers["s3"], sts


def head_bucket(stub: Stubber, region: str = "us-east-1") -> None:
    stub.add_response("head_bucket", {"BucketRegion": region,
                                      "ResponseMetadata": {"HTTPHeaders": {"x-amz-bucket-region": region}}},
                      {"Bucket": BUCKET, "ExpectedBucketOwner": ACCOUNT})


def run(argv, fa, typed: str = ""):
    out, err = io.StringIO(), io.StringIO()
    code = main(argv, out=out, err=err, inp=typed_in(typed), files=fa)
    return code, out.getvalue(), err.getvalue()


# ---------------------------------------------------------------------------------- never the tool's role

@pytest.mark.parametrize("role", ["tidewater-buckets", "tidewater-buckets-backup", "tidewater-s3-replication"])
def test_the_tools_own_roles_are_refused_by_role_name(role):
    with pytest.raises(F.FilesRefused, match="never reads or writes files"):
        F.refuse_tool_role(f"arn:aws:sts::{ACCOUNT}:assumed-role/{role}/tidewater-buckets", Settings())
    with pytest.raises(F.FilesRefused):
        F.refuse_tool_role(f"arn:aws:iam::{ACCOUNT}:role/{role}", Settings())


def test_a_renamed_tool_role_is_refused_and_a_persons_sign_in_is_not():
    s = Settings(role_name="home-s3")
    with pytest.raises(F.FilesRefused):
        F.refuse_tool_role(f"arn:aws:sts::{ACCOUNT}:assumed-role/home-s3/x", s)
    F.refuse_tool_role(f"arn:aws:sts::{ACCOUNT}:assumed-role/tidewater-buckets/x", s)   # not this install's
    F.refuse_tool_role(PERSON_ARN, Settings())
    F.refuse_tool_role(f"arn:aws:iam::{ACCOUNT}:user/dana", Settings())


@pytest.mark.parametrize("command", [["files", BUCKET], ["get", BUCKET, "a.txt"], ["put", BUCKET, "x"],
                                     ["link", BUCKET, "a.txt"], ["rm", BUCKET, "a.txt"],
                                     ["restore", BUCKET, "a.txt", "v1"]])
def test_every_files_command_refuses_the_tools_role_before_any_s3_call(command):
    fa, stub, sts = access(arn=f"arn:aws:sts::{ACCOUNT}:assumed-role/tidewater-buckets/tidewater-buckets")
    code, out, err = run(command + ["--json"], fa)
    assert code == 1
    doc = json.loads(out)
    assert doc["error"] == "refused" and "tool's own role tidewater-buckets" in doc["message"]
    stub.assert_no_pending_responses()   # nothing was queued, and nothing was asked of S3
    sts.assert_no_pending_responses()


def test_files_access_never_takes_the_tools_role_arn():
    fa = F.FilesAccess("me", Settings(role_arn=f"arn:aws:iam::{ACCOUNT}:role/tidewater-buckets"),
                       session=StubSession())
    assert not hasattr(fa, "role_arn")


def test_only_the_files_calls_can_be_made():
    fa = F.FilesAccess("me", Settings(), session=StubSession())
    s3 = fa.client("s3", "us-east-1")
    for refused in ("delete_bucket", "put_bucket_policy", "put_object_acl", "put_bucket_versioning"):
        with pytest.raises(CallRefused):
            getattr(s3, refused)
    with pytest.raises(CallRefused):
        fa.client("iam", "us-east-1").list_roles
    assert "DeleteObjectVersion" not in F.FILES_ALLOWED["s3"]


def test_a_missing_profile_is_said_plainly(monkeypatch):
    from botocore.exceptions import ProfileNotFound

    def factory(**kw):
        raise ProfileNotFound(profile=kw.get("profile_name"))
    fa = F.FilesAccess("nobody", Settings(), session_factory=factory)
    code, out, err = run(["files", BUCKET, "--profile", "nobody"], fa)
    assert code == 1 and "AWS profile not found" in err
    fa = F.FilesAccess("YOUR-PROFILE", Settings(), session_factory=factory)
    code, out, err = run(["files", BUCKET, "--profile", "YOUR-PROFILE"], fa)
    assert code == 1 and "YOUR-PROFILE stands for the name of your own AWS sign-in" in err
    assert "aws configure sso --profile tidewater" in err and "--profile tidewater" in err


# ------------------------------------------------------------------------------------------------ listing

def test_files_lists_folders_and_files_of_one_folder(capsys):
    fa, stub, _ = access()
    head_bucket(stub)
    stub.add_response("list_objects_v2", {
        "IsTruncated": True, "NextContinuationToken": "tok2", "KeyCount": 3,
        "CommonPrefixes": [{"Prefix": "reports/archive/"}],
        "Contents": [{"Key": "reports/", "Size": 0, "StorageClass": "STANDARD", "LastModified": NOW},
                     {"Key": "reports/2026-11.csv", "Size": 2048, "StorageClass": "INTELLIGENT_TIERING",
                      "LastModified": NOW}]},
        {"Bucket": BUCKET, "Prefix": "reports/", "Delimiter": "/", "MaxKeys": 1000, "ExpectedBucketOwner": ACCOUNT, **RESTORES})
    code, out, _ = run(["files", BUCKET, "reports", "--json"], fa)
    assert code == 0
    doc = json.loads(out)
    assert doc["prefix"] == "reports/" and doc["up"] == "" and doc["next"] == "tok2" and doc["count"] == 2
    assert doc["folders"] == [{"name": "archive/", "key": "reports/archive/", "kind": "folder"}]
    assert doc["files"] == [{"name": "2026-11.csv", "key": "reports/2026-11.csv", "kind": "file", "size": 2048,
                             "storage_class": "INTELLIGENT_TIERING", "archive": None,
                             "modified": "2026-12-18T04:00:00Z"}]
    assert doc["example"] is False
    stub.assert_no_pending_responses()


def test_files_text_names_sizes_classes_and_the_next_page():
    doc = F._page(BUCKET, "", [{"name": "a/", "key": "a/", "kind": "folder"}],
                  [{"name": "b.csv", "key": "b.csv", "kind": "file", "size": 3 * 1024 * 1024,
                    "storage_class": "GLACIER_IR", "modified": "2026-12-18T04:00:00Z"}], "t", "", versions=False)
    text = F.list_text(doc)
    assert "a/" in text and "3.0 MB" in text and "Glacier Instant Retrieval" in text
    assert 'add --after "t"' in text
    assert doc["up"] is None


def test_paging_and_search_and_limit_are_sent_and_checked():
    fa, stub, _ = access()
    head_bucket(stub)
    stub.add_response("list_objects_v2", {"IsTruncated": False, "Contents": [
        {"Key": "x-report.csv", "Size": 1, "LastModified": NOW}, {"Key": "y.png", "Size": 1, "LastModified": NOW}]},
        {"Bucket": BUCKET, "Prefix": "", "Delimiter": "/", "MaxKeys": 50, "ContinuationToken": "tok2",
         "ExpectedBucketOwner": ACCOUNT, **RESTORES})
    code, out, _ = run(["files", BUCKET, "--limit", "50", "--after", "tok2", "--search", "REPORT", "--json"], fa)
    doc = json.loads(out)
    assert code == 0 and [f["key"] for f in doc["files"]] == ["x-report.csv"] and doc["next"] is None
    fa, stub, _ = access()
    head_bucket(stub)
    code, out, err = run(["files", BUCKET, "--limit", "5000"], fa)
    assert code == 1 and "Give --limit from 1 to 1000." in err


def test_versions_lists_every_version_and_delete_marker():
    fa, stub, _ = access()
    head_bucket(stub)
    stub.add_response("list_object_versions", {
        "IsTruncated": True, "NextKeyMarker": "notes/z.md", "NextVersionIdMarker": "v9",
        "Versions": [{"Key": "notes/plan.md", "VersionId": "v1", "IsLatest": False, "Size": 10,
                      "StorageClass": "STANDARD", "LastModified": NOW - timedelta(days=3)},
                     {"Key": "notes/a.md", "VersionId": "v3", "IsLatest": True, "Size": 5,
                      "StorageClass": "STANDARD", "LastModified": NOW}],
        "DeleteMarkers": [{"Key": "notes/plan.md", "VersionId": "v2", "IsLatest": True, "LastModified": NOW}]},
        {"Bucket": BUCKET, "Prefix": "notes/", "Delimiter": "/", "MaxKeys": 1000, "ExpectedBucketOwner": ACCOUNT, **RESTORES})
    code, out, _ = run(["files", BUCKET, "notes/", "--versions", "--json"], fa)
    doc = json.loads(out)
    plan = next(f for f in doc["files"] if f["key"] == "notes/plan.md")
    assert plan["deleted"] is True and plan["version_count"] == 2 and plan["size"] is None
    assert [v["version_id"] for v in plan["versions"]] == ["v2", "v1"]
    assert doc["next"] == "notes/z.md\nv9"
    text = F.list_text(doc)
    assert "delete marker  (current)" in text and "deleted (restore an older version" in text
    # The next page sends both marks back.
    fa, stub, _ = access()
    head_bucket(stub)
    stub.add_response("list_object_versions", {"IsTruncated": False},
                      {"Bucket": BUCKET, "Prefix": "notes/", "Delimiter": "/", "MaxKeys": 1000,
                       "ExpectedBucketOwner": ACCOUNT, **RESTORES, "KeyMarker": "notes/z.md", "VersionIdMarker": "v9"})
    assert run(["files", BUCKET, "notes/", "--versions", "--after", "notes/z.md\nv9"], fa)[0] == 0


def test_a_refused_listing_says_ask_the_owner_and_nothing_changed():
    fa, stub, _ = access()
    head_bucket(stub)
    stub.add_client_error("list_objects_v2", "AccessDenied", http_status_code=403)
    code, out, err = run(["files", BUCKET], fa)
    assert code == 1 and "Your own sign-in may not do that" in err and "Nothing was changed" in err


def test_the_region_comes_from_s3_even_when_head_bucket_is_refused():
    fa, stub, _ = access()
    stub.add_client_error("head_bucket", "403", http_status_code=403,
                          response_meta={"HTTPHeaders": {"x-amz-bucket-region": "eu-west-1"}})
    assert F.bucket_region(fa.client("s3", "us-east-1"), BUCKET, ACCOUNT) == "eu-west-1"
    stub.add_client_error("head_bucket", "404", http_status_code=404)
    with pytest.raises(F.FilesRefused, match="no bucket"):
        F.bucket_region(fa.client("s3", "us-east-1"), BUCKET, ACCOUNT)


# ----------------------------------------------------------------------------------------------- download

def body(data: bytes):
    from botocore.response import StreamingBody
    return StreamingBody(io.BytesIO(data), len(data))


def test_get_checks_the_sha256_and_writes_the_file(tmp_path):
    data = b"made-up report\n" * 100
    fa, stub, _ = access()
    head_bucket(stub)
    stub.add_response("get_object", {"Body": body(data), "ContentLength": len(data), "ChecksumSHA256": sha(data),
                                     "VersionId": "v7"},
                      {"Bucket": BUCKET, "Key": "reports/a.csv", "ExpectedBucketOwner": ACCOUNT, "ChecksumMode": "ENABLED"})
    code, out, _ = run(["get", BUCKET, "reports/a.csv", str(tmp_path), "--json"], fa)
    doc = json.loads(out)
    assert code == 0 and doc["checked"] == "sha256" and doc["bytes"] == len(data) and doc["version_id"] == "v7"
    assert (tmp_path / "a.csv").read_bytes() == data
    assert not list(tmp_path.glob("*.tw-s3-part"))


def test_get_keeps_nothing_when_the_bytes_do_not_match(tmp_path):
    fa, stub, _ = access()
    head_bucket(stub)
    stub.add_response("get_object", {"Body": body(b"changed"), "ContentLength": 7, "ChecksumSHA256": sha(b"other")})
    code, _, err = run(["get", BUCKET, "a.csv", str(tmp_path / "a.csv")], fa)
    assert code == 1 and "do not match" in err
    assert list(tmp_path.iterdir()) == []


def test_get_keeps_nothing_when_the_download_stops_early(tmp_path):
    fa, stub, _ = access()
    head_bucket(stub)
    stub.add_response("get_object", {"Body": body(b"half"), "ContentLength": 4})
    real = F.get_file

    def short(*a, **k):   # S3 said 4 bytes; pretend it promised 8
        client = a[0]
        orig = client.get_object

        def get_object(**kw):
            answer = orig(**kw)
            answer["ContentLength"] = 8
            return answer
        client.get_object = get_object
        try:
            return real(*a, **k)
        finally:
            del client.get_object
    F.get_file = short
    try:
        code, _, err = run(["get", BUCKET, "a.csv", str(tmp_path / "a.csv")], fa)
    finally:
        F.get_file = real
    assert code == 1 and "stopped early" in err and list(tmp_path.iterdir()) == []


def test_get_of_a_multipart_file_counts_the_length_and_names_how(tmp_path):
    fa, stub, _ = access()
    head_bucket(stub)
    stub.add_response("get_object", {"Body": body(b"abc"), "ContentLength": 3, "ChecksumSHA256": "xyz-3",
                                     "VersionId": "v1"})
    code, out, _ = run(["get", BUCKET, "a.csv", str(tmp_path / "b.csv")], fa)
    assert code == 0 and "length matches; the SHA-256 S3 keeps is of the file's parts, and S3 did not say" in out and (tmp_path / "b.csv").read_bytes() == b"abc"


def test_get_refuses_to_overwrite_unless_asked_and_takes_a_version(tmp_path):
    (tmp_path / "a.csv").write_text("mine")
    fa, stub, _ = access()
    head_bucket(stub)
    code, _, err = run(["get", BUCKET, "a.csv", str(tmp_path)], fa)
    assert code == 1 and "--overwrite" in err and (tmp_path / "a.csv").read_text() == "mine"
    fa, stub, _ = access()
    head_bucket(stub)
    stub.add_response("get_object", {"Body": body(b"old"), "ContentLength": 3, "ChecksumSHA256": sha(b"old")},
                      {"Bucket": BUCKET, "Key": "a.csv", "ExpectedBucketOwner": ACCOUNT, "ChecksumMode": "ENABLED",
                       "VersionId": "v1"})
    code, _, _ = run(["get", BUCKET, "a.csv", str(tmp_path), "--version", "v1", "--overwrite"], fa)
    assert code == 0 and (tmp_path / "a.csv").read_text() == "old"


@pytest.mark.parametrize("code_, words", [("NoSuchKey", "no file"), ("InvalidObjectState", "archived")])
def test_get_of_a_missing_or_archived_file_is_plain(tmp_path, code_, words):
    fa, stub, _ = access()
    head_bucket(stub)
    stub.add_client_error("get_object", code_, http_status_code=404 if code_ == "NoSuchKey" else 403)
    code, _, err = run(["get", BUCKET, "a.csv", str(tmp_path / "x")], fa)
    assert code == 1 and words in err


def test_get_of_a_folder_is_refused(tmp_path):
    with pytest.raises(F.FilesRefused, match="folder"):
        F._target("reports/", None)


# ------------------------------------------------------------------------------------------------- upload

def test_put_sends_a_sha256_and_names_the_key(tmp_path):
    src = tmp_path / "notes.md"
    src.write_bytes(b"hello")
    fa, stub, _ = access()
    head_bucket(stub)
    stub.add_response("put_object", {"VersionId": "v2"},
                      {"Bucket": BUCKET, "Key": "notes/notes.md", "Body": b"hello", "ExpectedBucketOwner": ACCOUNT,
                       "ChecksumAlgorithm": "SHA256", "ChecksumSHA256": sha(b"hello")})
    code, out, _ = run(["put", BUCKET, str(src), "notes/", "--json"], fa)
    doc = json.loads(out)
    assert code == 0 and doc == {"bucket": BUCKET, "key": "notes/notes.md", "bytes": 5, "parts": 1, "resumed_parts": 0,
                                 "sha256": sha(b"hello"), "checked": "arrival", "version_id": "v2", "example": False}
    stub.assert_no_pending_responses()


def test_put_of_a_large_file_goes_in_checked_parts(tmp_path, monkeypatch):
    monkeypatch.setattr(F, "PART_SIZE", 4)
    data = b"abcdefghij"   # parts of 4, 4 and 2
    src = tmp_path / "big.bin"
    src.write_bytes(data)
    session = StubSession()
    s3 = session.client("s3", "us-east-1")
    stub = session.stubbers["s3"]
    client = F.FilesClient(s3, "s3", F.allow_list(F.FILES_ALLOWED)["s3"])
    stub.add_response("create_multipart_upload", {"UploadId": "up1"},
                      {"Bucket": BUCKET, "Key": "big.bin", "ExpectedBucketOwner": ACCOUNT, "ChecksumAlgorithm": "SHA256"})
    parts = [data[0:4], data[4:8], data[8:]]
    for n, p in enumerate(parts, 1):
        stub.add_response("upload_part", {"ETag": f'"e{n}"'},
                          {"Bucket": BUCKET, "Key": "big.bin", "UploadId": "up1", "PartNumber": n, "Body": p,
                           "ExpectedBucketOwner": ACCOUNT, "ChecksumAlgorithm": "SHA256", "ChecksumSHA256": sha(p)})
    composite = base64.b64encode(hashlib.sha256(b"".join(hashlib.sha256(p).digest() for p in parts)).digest()).decode()
    stub.add_response("complete_multipart_upload", {"VersionId": "v3", "ChecksumSHA256": composite + "-3"},
                      {"Bucket": BUCKET, "Key": "big.bin", "UploadId": "up1", "ExpectedBucketOwner": ACCOUNT,
                       "MultipartUpload": {"Parts": [{"PartNumber": n, "ETag": f'"e{n}"', "ChecksumSHA256": sha(p)}
                                                     for n, p in enumerate(parts, 1)]}})
    doc = F.put_file(client, BUCKET, ACCOUNT, str(src), threshold=5)
    assert doc["parts"] == 3 and doc["sha256"] == sha(data) and doc["version_id"] == "v3"
    assert "in 3 parts" in F.put_text(doc)
    stub.assert_no_pending_responses()


def test_an_upload_s3_refuses_part_way_is_stopped(tmp_path, monkeypatch):
    monkeypatch.setattr(F, "PART_SIZE", 4)
    src = tmp_path / "big.bin"
    src.write_bytes(b"abcdefghij")
    session = StubSession()
    s3 = session.client("s3", "us-east-1")
    stub = session.stubbers["s3"]
    client = F.FilesClient(s3, "s3", F.allow_list(F.FILES_ALLOWED)["s3"])
    stub.add_response("create_multipart_upload", {"UploadId": "up1"})
    stub.add_response("upload_part", {"ETag": '"e1"'})
    stub.add_client_error("upload_part", "AccessDenied", http_status_code=403)
    stub.add_response("abort_multipart_upload", {},
                      {"Bucket": BUCKET, "Key": "big.bin", "UploadId": "up1", "ExpectedBucketOwner": ACCOUNT})
    with pytest.raises(Exception):
        F.put_file(client, BUCKET, ACCOUNT, str(src), threshold=5)
    stub.assert_no_pending_responses()


def test_put_parts_size_keeps_under_ten_thousand_parts():
    assert F._parts(1024) == F.PART_SIZE
    big = 4 * 1024 ** 4
    assert -(-big // F._parts(big)) <= F.MAX_PARTS


def test_put_of_a_missing_file_is_refused(tmp_path):
    fa, stub, _ = access()
    head_bucket(stub)
    code, _, err = run(["put", BUCKET, str(tmp_path / "nope")], fa)
    assert code == 1 and "is not a file" in err


# -------------------------------------------------------------------------------------------- share links

def test_link_is_a_presigned_get_of_one_file_for_its_hours():
    fa, stub, _ = access()
    head_bucket(stub)
    stub.add_response("head_object", {"ContentLength": 5},
                      {"Bucket": BUCKET, "Key": "reports/a.csv", "ExpectedBucketOwner": ACCOUNT})
    code, out, _ = run(["link", BUCKET, "reports/a.csv", "--hours", "6", "--json"], fa)
    doc = json.loads(out)
    assert code == 0 and doc["hours"] == 6
    q = parse_qs(urlsplit(doc["url"]).query)
    assert q["X-Amz-Expires"] == ["21600"] and q["X-Amz-Algorithm"] == ["AWS4-HMAC-SHA256"]
    assert urlsplit(doc["url"]).path.endswith("/reports/a.csv")
    assert any("bucket stays private" in n for n in doc["notes"])


def test_link_defaults_to_24_hours_and_keeps_to_the_setting():
    fa, stub, _ = access()
    head_bucket(stub)
    stub.add_response("head_object", {"ContentLength": 5})
    doc = json.loads(run(["link", BUCKET, "a.csv", "--json"], fa)[1])
    assert doc["hours"] == 24
    s = Settings(share_link_max_hours=12)
    client = F.FilesClient(StubSession().client("s3", "us-east-1"), "s3", F.allow_list(F.FILES_ALLOWED)["s3"])
    assert F.share_link(client, BUCKET, ACCOUNT, "a", None, s, now=NOW, check=False)["hours"] == 12
    for bad in (0, 13, 169, -1):
        with pytest.raises(F.FilesRefused, match="1 to 12 hours"):
            F.share_link(client, BUCKET, ACCOUNT, "a", bad, s, now=NOW, check=False)
    with pytest.raises(F.FilesRefused, match="1 to 168"):
        F.share_link(client, BUCKET, ACCOUNT, "a", 169, Settings(), now=NOW, check=False)


def test_link_says_when_the_sign_in_runs_out_first():
    fa, stub, _ = access(ends=datetime.now(timezone.utc) + timedelta(hours=2))
    head_bucket(stub)
    stub.add_response("head_object", {"ContentLength": 5})
    code, out, _ = run(["link", BUCKET, "a.csv", "--hours", "24"], fa)
    assert code == 0 and "Your sign-in runs out at" in out
    client = F.FilesClient(StubSession().client("s3", "us-east-1"), "s3", F.allow_list(F.FILES_ALLOWED)["s3"])
    doc = F.share_link(client, BUCKET, ACCOUNT, "a", 24, Settings(), now=NOW, sign_in_ends=NOW + timedelta(hours=2),
                       check=False)
    assert doc["works_until"] == "2026-12-18T06:00:00Z" and doc["ends"] == "2026-12-19T04:00:00Z"


def test_no_link_is_made_for_a_file_that_is_not_there():
    fa, stub, _ = access()
    head_bucket(stub)
    stub.add_client_error("head_object", "404", http_status_code=404)
    code, out, err = run(["link", BUCKET, "gone.csv"], fa)
    assert code == 1 and "no link was made" in err and "https://" not in out


@pytest.mark.parametrize("value", [0, 169, True, "24"])
def test_share_link_max_hours_setting_is_1_to_168(value):
    with pytest.raises(SettingsError, match="share_link_max_hours"):
        from_dict({"share_link_max_hours": value})
    assert from_dict({"share_link_max_hours": 1}).share_link_max_hours == 1


# ---------------------------------------------------------------------------------- delete and restore

def test_rm_adds_a_delete_marker_after_the_name_is_typed_back():
    fa, stub, _ = access()
    head_bucket(stub)
    stub.add_response("head_object", {"ContentLength": 5, "VersionId": "v1"},
                      {"Bucket": BUCKET, "Key": "a.csv", "ExpectedBucketOwner": ACCOUNT})
    stub.add_response("get_bucket_versioning", {"Status": "Enabled"}, {"Bucket": BUCKET, "ExpectedBucketOwner": ACCOUNT})
    stub.add_response("delete_object", {"DeleteMarker": True, "VersionId": "dm1"},
                      {"Bucket": BUCKET, "Key": "a.csv", "ExpectedBucketOwner": ACCOUNT})
    code, out, err = run(["rm", BUCKET, "a.csv"], fa, typed="a.csv\n")
    assert code == 0 and "delete marker" in out and "Type the file's name" in err
    stub.assert_no_pending_responses()


def test_rm_stops_without_the_name_and_with_a_wrong_one():
    for typed, words in (("\n", "Stopped: nothing was deleted."), ("b.csv\n", "is not a.csv")):
        fa, stub, _ = access()
        head_bucket(stub)
        stub.add_response("head_object", {"ContentLength": 5})
        stub.add_response("get_bucket_versioning", {"Status": "Enabled"})
        code, out, err = run(["rm", BUCKET, "a.csv"], fa, typed=typed)
        assert code == 1 and words in out + err
        stub.assert_no_pending_responses()   # no delete was sent


def test_rm_with_json_needs_confirm_and_never_sends_a_version():
    fa, stub, _ = access()
    head_bucket(stub)
    stub.add_response("head_object", {"ContentLength": 5})
    stub.add_response("get_bucket_versioning", {"Status": "Enabled"})
    code, out, _ = run(["rm", BUCKET, "a.csv", "--json"], fa)
    assert code == 1 and "--confirm a.csv" in json.loads(out)["message"]
    fa, stub, _ = access()
    head_bucket(stub)
    stub.add_response("head_object", {"ContentLength": 5})
    stub.add_response("get_bucket_versioning", {"Status": "Enabled"})
    stub.add_response("delete_object", {"VersionId": "dm1"},
                      {"Bucket": BUCKET, "Key": "a.csv", "ExpectedBucketOwner": ACCOUNT})   # exact: no VersionId
    code, out, _ = run(["rm", BUCKET, "a.csv", "--confirm", "a.csv", "--json"], fa)
    assert code == 0 and json.loads(out)["delete_marker"] == "dm1"


def test_rm_of_a_file_already_deleted_says_so():
    fa, stub, _ = access()
    head_bucket(stub)
    stub.add_client_error("head_object", "404", http_status_code=404)
    code, _, err = run(["rm", BUCKET, "a.csv", "--confirm", "a.csv"], fa)
    assert code == 1 and "deleted already" in err


def test_restore_copies_the_old_version_on_top():
    fa, stub, _ = access()
    head_bucket(stub)
    stub.add_response("head_object", {"ContentLength": 5, "StorageClass": "STANDARD_IA", "VersionId": "v1"},
                      {"Bucket": BUCKET, "Key": "a.csv", "ExpectedBucketOwner": ACCOUNT, "VersionId": "v1", "ChecksumMode": "ENABLED"})
    stub.add_response("head_object", {"ContentLength": 6, "VersionId": "v3"},
                      {"Bucket": BUCKET, "Key": "a.csv", "ExpectedBucketOwner": ACCOUNT})
    stub.add_response("get_bucket_versioning", {"Status": "Enabled"}, {"Bucket": BUCKET, "ExpectedBucketOwner": ACCOUNT})
    stub.add_response("copy_object", {"VersionId": "v4"},
                      {"Bucket": BUCKET, "Key": "a.csv", "ExpectedBucketOwner": ACCOUNT,
                       "ExpectedSourceBucketOwner": ACCOUNT, "StorageClass": "STANDARD_IA",
                       "CopySource": {"Bucket": BUCKET, "Key": "a.csv", "VersionId": "v1"}})
    code, out, _ = run(["restore", BUCKET, "a.csv", "v1", "--json"], fa)
    doc = json.loads(out)
    assert code == 0 and doc["status"] == "restored" and doc["version_id"] == "v4"


@pytest.mark.parametrize("head, words", [
    ({"ContentLength": 5, "StorageClass": "DEEP_ARCHIVE"}, "archived"),
])
def test_restore_refuses_what_one_copy_cannot_do(head, words):
    fa, stub, _ = access()
    head_bucket(stub)
    stub.add_response("head_object", head)
    code, _, err = run(["restore", BUCKET, "a.csv", "v1"], fa)
    assert code == 1 and words in err
    stub.assert_no_pending_responses()


def test_restore_of_a_delete_marker_or_unknown_version_is_refused():
    fa, stub, _ = access()
    head_bucket(stub)
    stub.add_client_error("head_object", "404", http_status_code=404)
    code, _, err = run(["restore", BUCKET, "a.csv", "dm1"], fa)
    assert code == 1 and "no version dm1" in err
    with pytest.raises(F.FilesRefused, match="Name the version"):
        F.restore_file(None, BUCKET, ACCOUNT, "a.csv", "")


# ----------------------------------------------------------------------------------------- sample mode

def test_sample_mode_has_made_up_files_and_never_aws(monkeypatch, tmp_path):
    def refused(*a, **k):
        raise AssertionError("reached for AWS")
    monkeypatch.setattr(boto3, "Session", refused)
    monkeypatch.setattr(boto3, "client", refused)
    monkeypatch.chdir(tmp_path)
    out, err = io.StringIO(), io.StringIO()
    assert main(["files", BUCKET, "--sample", "--json"], out=out, err=err) == 0
    doc = json.loads(out.getvalue())
    assert doc["example"] is True and {f["key"] for f in doc["folders"]} >= {"reports/", "images/"}
    out = io.StringIO()
    assert main(["link", BUCKET, "README.txt", "--sample"], out=out, err=err) == 0
    assert "made-up" in out.getvalue() and "Example: made-up files" in out.getvalue()
    out = io.StringIO()
    assert main(["get", BUCKET, "README.txt", "--sample"], out=out, err=err) == 0
    assert (tmp_path / "README.txt").read_text().startswith("made-up example file")


def test_sample_files_never_delete_a_version():
    sf = F.SampleFiles([BUCKET], NOW)
    with pytest.raises(AssertionError):
        sf.delete_object(Bucket=BUCKET, Key="README.txt", VersionId="v0a")


def test_the_tools_own_role_gains_nothing_for_files():
    from tidewater_s3.setup import role_policy
    actions = {a for s in role_policy(Settings())["Statement"] if s["Effect"] == "Allow"
               for a in ([s["Action"]] if isinstance(s["Action"], str) else s["Action"])}
    assert not actions & {"s3:PutObject", "s3:DeleteObject", "sts:SetSourceIdentity"}


# ------------------------------------------------------------------------------------ the console's Files card

from tidewater_s3.sample import Sample  # noqa: E402
from tidewater_s3.web import BucketsTool  # noqa: E402
from tidewater_toolkit.serve import HttpError, Person  # noqa: E402
import dataclasses  # noqa: E402


@pytest.fixture
def sample(tmp_path):
    sm = Sample(Settings(token_file=str(tmp_path / "t"), tag_rules_file=str(tmp_path / "tags.toml")),
                now=lambda: NOW, folder=tmp_path / "state")
    yield sm
    sm.close()


class LiveLike:
    """The sample's made-up AWS, but not marked as sample (so the tool takes its live paths)."""

    sample = False
    profile = None

    def __init__(self, aws):
        self._aws = aws

    def __getattr__(self, name):
        return getattr(self._aws, name)


@pytest.mark.usefixtures("end_user_services")
def test_no_page_of_s3_leads_to_the_files_page(sample):
    """Files are in the console's User self-service only, as this console is for admins; the page itself still answers there."""
    tool = BucketsTool(sample.settings, sample.aws, sample.state, clock=lambda: NOW.timestamp())
    for label in ("", "analytics"):
        assert "files" not in [link["key"] for link in tool._links(BUCKET, "us-east-1", label)]
    for key in ("overview", "buckets", f"buckets/{BUCKET}", f"buckets/{BUCKET}/access", f"buckets/{BUCKET}/storage", f"buckets/{BUCKET}/who"):
        page = json.dumps(tool.page(key, {}, Person("dana")))
        assert "/files?" not in page and '/files"' not in page and '"label": "Files", "open"' not in page, key
    assert tool.page(f"buckets/{BUCKET}/files", {}, Person("dana"))["rows"]


@pytest.mark.usefixtures("end_user_services")
def test_files_card_in_sample_mode_lists_made_up_files_as_an_example(sample):
    tool = BucketsTool(sample.settings, sample.aws, sample.state, clock=lambda: NOW.timestamp())
    page = tool.page(f"buckets/{BUCKET}/files", {}, Person("dana"))
    assert page["kind"] == "list" and page["example"] is True
    titles = [r["title"] for r in page["rows"]]
    assert "reports/" in titles and "README.txt" in titles
    folder = next(r for r in page["rows"] if r["title"] == "reports/")
    inner = tool.page(f"buckets/{BUCKET}/files", {"prefix": "reports/"}, Person("dana"))
    assert folder["open"].endswith("?prefix=reports/") and inner["rows"][0]["title"] == "Up one folder"
    assert tool.page(f"buckets/{BUCKET}/files", {"q": "readme"}, Person("dana"))["rows"][0]["title"] == "README.txt"


@pytest.mark.usefixtures("end_user_services")
def test_files_card_shows_the_commands_and_asks_aws_nothing(sample):
    tool = BucketsTool(sample.settings, LiveLike(sample.aws), sample.state, clock=lambda: NOW.timestamp())

    def no(*a, **k):
        raise AssertionError("asked AWS")
    tool.aws = type("NoAws", (), {"sample": False, "profile": None, "client": no, "s3": no, "account_id": no})()
    page = tool.page(f"buckets/{BUCKET}/files", {"prefix": "reports"}, Person("dana"))
    assert page["kind"] == "detail"
    copies = {f["label"]: f["value"] for f in page["facts"] if f.get("copy")}
    # Every command names the profile that the first one makes; none has a stand-in for it.
    assert next(iter(copies.values())) == "aws configure sso --profile tidewater --use-device-code"
    assert copies["List files"] == f"tw-s3 files {BUCKET} reports/ --profile tidewater"
    assert all(v.endswith("--profile tidewater") for v in copies.values() if v.startswith("tw-s3 "))
    assert "YOUR-PROFILE" not in json.dumps(page)
    assert copies["Move the file to another storage class"] == f"tw-s3 class {BUCKET} KEY CLASS --profile tidewater"
    link, = page["links"]
    assert link["url"].startswith(f"https://us-east-1.console.aws.amazon.com/s3/buckets/{BUCKET}?") and link["new_window"]
    west = tool.page(f"buckets/{BUCKET}/files", {"region": "us-west-2"}, Person("dana"))["links"][0]["url"]
    assert west.startswith("https://us-west-2.console.aws.amazon.com/")
    odd = tool.page(f"buckets/{BUCKET}/files", {"region": "evil.test/"}, Person("dana"))["links"][0]["url"]
    assert odd == link["url"]
    assert any("signs no one in" in f["value"] for f in page["facts"])
    with pytest.raises(Exception):
        tool.page(f"buckets/{BUCKET}/files", {"account": "analytics"}, Person("dana"))


@pytest.fixture
def made_up():
    return F.SampleFilesAccess(ACCOUNT, [BUCKET], NOW)


@pytest.mark.parametrize("name", ["two words", "雪 + %23?#", "a'b\"c", "line\nbreak", "tab\tend",
                                  "colour\x1b[31m", "right\u202eleft", "a\\b", "-dash", " trailing "])
def test_odd_names_round_trip(made_up, tmp_path, name):
    from urllib.parse import unquote

    source = tmp_path / "source"
    source.write_bytes(b"\x00example")
    key = "odd/" + name
    for command in (["put", BUCKET, str(source), key], ["files", BUCKET, "odd"],
                    ["get", BUCKET, key, str(tmp_path / "copy")]):
        code, text, err = run(command, made_up)
        assert code == 0 and not err
        assert all(c.isprintable() for c in text.rstrip("\n").replace("\n", ""))
        assert (name in text) if name.isprintable() else (name not in text)
    assert (tmp_path / "copy").read_bytes() == source.read_bytes()
    listing = json.loads(run(["files", BUCKET, "odd", "--json"], made_up)[1])
    assert listing["files"][0]["key"] == key
    link = json.loads(run(["link", BUCKET, key, "--json"], made_up)[1])
    assert unquote(urlsplit(link["url"]).path) == "/" + key


@pytest.mark.parametrize("versions", [False, True])
@pytest.mark.parametrize("limit", [199, 1000])
def test_large_folder_cli(versions, limit):
    fa = F.SampleFilesAccess(ACCOUNT, [BUCKET], NOW, {BUCKET: 2137})
    args = ["files", BUCKET, "logs", "--limit", str(limit), "--json"]
    if versions:
        args.append("--versions")
    after, names = [], []
    for _ in range((2137 + limit - 1) // limit):
        code, out, err = run(args + after, fa)
        assert code == 0 and not err
        page = json.loads(out)
        assert page["count"] == min(limit, 2137 - len(names))
        names.extend(row["name"] for row in page["files"])
        after = ["--after", page["next"]] if page["next"] else []
    assert not after
    assert names == [f"event-{i:04d}.json" for i in range(2137)]


@pytest.mark.parametrize("version", ["", "v3"])
def test_newline_in_version_page_boundary(version):
    from unittest.mock import Mock

    client = Mock()
    name = "odd/first\nsecond"
    client.list_object_versions.side_effect = [
        {"IsTruncated": True, "NextKeyMarker": name, "NextVersionIdMarker": version}, {}]
    page = F.list_files(client, BUCKET, ACCOUNT, "odd", versions=True)
    F.list_files(client, BUCKET, ACCOUNT, "odd", versions=True, after=page["next"])
    sent = client.list_object_versions.call_args.kwargs
    assert sent["KeyMarker"] == name
    assert sent.get("VersionIdMarker", "") == version


@pytest.mark.parametrize("overwrite", [False, True])
def test_download_leaves_existing_side_file_alone(made_up, tmp_path, overwrite):
    side = tmp_path / "out.tw-s3-part"
    side.write_bytes(b"keep")
    made_up.files.put_object(BUCKET, "data", b"new")
    F.get_file(made_up.files, BUCKET, ACCOUNT, "data", str(tmp_path / "out"), overwrite=overwrite)
    assert side.read_bytes() == b"keep"


def test_download_does_not_replace_file_created_during_read(made_up, tmp_path, monkeypatch):
    dest = tmp_path / "out"

    def read(**kwargs):
        dest.write_bytes(b"keep")
        return {"Body": io.BytesIO(b"new"), "ContentLength": 3}

    monkeypatch.setattr(made_up.files, "get_object", read)
    with pytest.raises(F.FilesRefused, match="overwrite"):
        F.get_file(made_up.files, BUCKET, ACCOUNT, "data", str(dest))
    assert dest.read_bytes() == b"keep"
    assert list(tmp_path.iterdir()) == [dest]


@pytest.mark.parametrize("command", ["files", "get", "put", "link"])
@pytest.mark.parametrize("as_json", [False, True])
def test_files_access_denied(command, as_json, tmp_path):
    fa, stub, _ = access()
    head_bucket(stub)
    operation = {"files": "list_objects_v2", "get": "get_object", "put": "put_object", "link": "head_object"}
    stub.add_client_error(operation[command], "AccessDenied", "private service message")
    source = tmp_path / "source"
    source.write_bytes(b"")
    args = {"files": [], "get": ["missing", str(tmp_path / "out")], "put": [str(source)], "link": ["missing"]}
    code, out, err = run([command, BUCKET, *args[command]] + (["--json"] if as_json else []), fa)
    stub.assert_no_pending_responses()
    assert code == 1 and "Ask the bucket" in (out + err)
    assert "private service message" not in out + err
    assert (json.loads(out) and not err) if as_json else not out
    assert list(tmp_path.iterdir()) == [source]


def test_link_signs_selected_version_for_a_browser():
    fa, stub, _ = access()
    head_bucket(stub)
    stub.add_response("head_object", {"ContentLength": 0},
                      {"Bucket": BUCKET, "Key": "a #?.csv", "ExpectedBucketOwner": ACCOUNT, "VersionId": "v+2"})
    code, out, _ = run(["link", BUCKET, "a #?.csv", "--version", "v+2", "--json"], fa)
    assert code == 0
    url = urlsplit(json.loads(out)["url"])
    assert url.path.endswith("/a%20%23%3F.csv")
    query = parse_qs(url.query)
    assert query["versionId"] == ["v+2"]
    assert query["X-Amz-SignedHeaders"] == ["host"]


def test_sample_link_keeps_selected_version(made_up):
    version = made_up.files.put_object(BUCKET, "a", b"")["VersionId"]
    made_up.files.put_object(BUCKET, "a", b"new")
    doc = json.loads(run(["link", BUCKET, "a", "--version", version, "--json"], made_up)[1])
    assert parse_qs(urlsplit(doc["url"]).query)["versionId"] == [version]


@pytest.mark.parametrize("days", [0, -1])
def test_expired_sign_in_never_signs(made_up, days):
    with pytest.raises(F.FilesRefused, match="sign in again"):
        F.share_link(made_up.files, BUCKET, ACCOUNT, "file", 1, Settings(), now=NOW,
                     sign_in_ends=NOW + timedelta(days=days), check=False)


def test_failed_download_closes_stream_and_preserves_original(tmp_path, monkeypatch, made_up):
    dest = tmp_path / "out"
    dest.write_bytes(b"original")
    stream = io.BytesIO(b"short")
    monkeypatch.setattr(made_up.files, "get_object", lambda **kw: {"Body": stream, "ContentLength": 100})
    with pytest.raises(F.FilesRefused, match="stopped early"):
        F.get_file(made_up.files, BUCKET, ACCOUNT, "data", str(dest), overwrite=True)
    assert stream.closed and dest.read_bytes() == b"original"
    assert list(tmp_path.iterdir()) == [dest]


def test_version_page_hint_quotes_names_for_bash():
    mark = "odd/$report's\\file\nv2"
    page = F._page(BUCKET, "", [], [], mark, "", versions=True)
    assert F.list_text(page).endswith(r"add --after $'odd/$report\'s\\file\nv2'")
