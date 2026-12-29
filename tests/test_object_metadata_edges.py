"""Object metadata end to end: content type, content encoding, cache control and user metadata show and survive a copy,
a move to another storage class, and both when the copy goes in parts.

Offline only, on the made-up files of the stand-in AWS (`SampleFiles`): no network, no Moto.
"""

from __future__ import annotations

import hashlib
import io
import json
from datetime import datetime, timezone

import pytest
from botocore.exceptions import ParamValidationError
from tidewater_toolkit.apply import error_code
from tidewater_toolkit.testing import ACCOUNT

from conftest import typed_in
from tidewater_s3 import class_moves as CLASSES
from tidewater_s3 import files as F
from tidewater_s3.cli import main
from tidewater_s3.sample import SampleError

BUCKET = "example-metadata"
NOW = datetime(2026, 12, 21, 12, tzinfo=timezone.utc)
KEY = "docs/report é.csv"
BODY = b"0123456789abcdefgh"      # 18 bytes: in parts of 4, 4, 4, 4 and 2
# User metadata is ASCII only: boto3 refuses anything else before it sends. What was written another way (the S3 console)
# S3 hands back encoded as RFC 2047, and that text is what a copy is given again. "café 雪", as S3 answers it:
ENCODED = "=?UTF-8?Q?caf=C3=A9_=E9=9B=AA?="
HEADERS = {
    "ContentType": "Text/CSV; Charset=UTF-8",
    "ContentEncoding": "GZip",
    "CacheControl": "No-Store, max-age=0",
    "ContentDisposition": 'attachment; filename="café.csv"',
    "ContentLanguage": "pt-BR",
    "Metadata": {"Made-By": "example", "note": ENCODED, "TEAM": "Blue"},
}
EXPECTED = {
    "ContentType": "Text/CSV; Charset=UTF-8",
    "ContentEncoding": "GZip",
    "CacheControl": "No-Store, max-age=0",
    "ContentDisposition": 'attachment; filename="café.csv"',
    "ContentLanguage": "pt-BR",
    "Metadata": {"made-by": "example", "note": ENCODED, "team": "Blue"},
}


def at_limit(extra: int = 0) -> dict[str, str]:
    """User metadata whose key and value are exactly F.METADATA_LIMIT + extra bytes (ASCII, as boto3 sends only that)."""
    return {"k": "x" * (F.METADATA_LIMIT - 1 + extra)}


def made(bucket: str = BUCKET):
    """The stand-in AWS with one empty bucket, and the raw client tests use to put files with any headers."""
    access = F.SampleFilesAccess(ACCOUNT, [bucket], NOW)
    raw = access.client("s3", "us-east-1")
    raw.files.clear()
    return access, raw


def put(raw, key: str = KEY, body: bytes = BODY, bucket: str = BUCKET, **kw) -> str:
    return raw.put_object(Bucket=bucket, Key=key, Body=body, **kw)["VersionId"]


def run(access, *argv, typed: str = ""):
    out, err = io.StringIO(), io.StringIO()
    code = main(list(argv), out=out, err=err, inp=typed_in(typed), files=access)
    return code, out.getvalue(), err.getvalue()


def tw(access, *argv):
    code, out, err = run(access, argv[0], "--json", *argv[1:])
    return code, (json.loads(out) if out else {}), err


def ok(access, *argv):
    code, doc, err = tw(access, *argv)
    assert code == 0 and not err, (argv, doc, err)
    return doc


def shown(head: dict, *names: str) -> dict:
    return {name: head.get(name) for name in names}


# ------------------------------------------------------------ the stand-in AWS keeps object metadata as S3 does

def test_the_stand_in_keeps_content_headers_and_user_metadata():
    _, raw = made()
    put(raw, **HEADERS)
    head = raw.head_object(Bucket=BUCKET, Key=KEY)
    assert shown(head, *EXPECTED) == EXPECTED


def test_the_stand_in_keeps_s3s_default_content_type_and_empty_metadata():
    _, raw = made()
    put(raw, key="plain.bin")
    head = raw.head_object(Bucket=BUCKET, Key="plain.bin")
    assert head["ContentType"] == F.DEFAULT_CONTENT_TYPE == "binary/octet-stream"
    assert "Metadata" not in head
    assert all(head.get(name) is None for name in ("ContentEncoding", "CacheControl", "ContentDisposition", "ContentLanguage"))


def test_metadata_keys_are_lower_case_and_values_keep_their_case():
    _, raw = made()
    put(raw, Metadata={"Made-By": "Example", "X-NOTE": "Cafe", "made-by": "Second"})
    assert raw.head_object(Bucket=BUCKET, Key=KEY)["Metadata"] == {"made-by": "Second", "x-note": "Cafe"}


def test_exact_header_case_and_non_ascii_content_headers_are_kept_as_written():
    _, raw = made()
    headers = {"ContentType": "Application/X-Custom; Name=\"Café 雪\"", "ContentEncoding": "Identity",
               "CacheControl": "Public, Max-Age=3600", "Metadata": {"note": "Naive, As Written"}}
    put(raw, **headers)
    head = raw.head_object(Bucket=BUCKET, Key=KEY)
    assert shown(head, *headers) == headers


@pytest.mark.parametrize("meta", [{"note": "café"}, {"note": "雪"}, {"note": "😀"}, {"Clé": "value"},
                                  {"fine": "plain", "note": "naïve"}])
def test_non_ascii_user_metadata_is_refused_before_it_is_sent_as_boto3_does(meta):
    _, raw = made()
    put(raw, key="there", Metadata={"note": "kept"})
    uploads = raw.list_multipart_uploads(Bucket=BUCKET).get("Uploads")
    for send in (lambda: put(raw, Metadata=meta),
                 lambda: raw.create_multipart_upload(Bucket=BUCKET, Key=KEY, Metadata=meta),
                 lambda: raw.copy_object(Bucket=BUCKET, Key=KEY, CopySource={"Bucket": BUCKET, "Key": "there"},
                                         MetadataDirective="REPLACE", Metadata=meta),
                 lambda: raw.copy_object(Bucket=BUCKET, Key=KEY, CopySource={"Bucket": BUCKET, "Key": "there"},
                                         Metadata=meta)):         # boto3 checks it even where S3 would not read it
        with pytest.raises(ParamValidationError) as caught:
            send()
        assert "S3 metadata can only contain ASCII characters" in str(caught.value)
        assert error_code(caught.value) == "ParamValidationError"
    assert not raw.files.get((BUCKET, KEY)) and raw.list_multipart_uploads(Bucket=BUCKET).get("Uploads") == uploads


def test_the_refusal_has_the_words_of_botocores_own_check():
    from botocore.handlers import validate_ascii_metadata
    _, raw = made()
    meta = {"Note": "café"}
    with pytest.raises(ParamValidationError) as real:
        validate_ascii_metadata({"Metadata": meta})
    with pytest.raises(ParamValidationError) as stand_in:
        put(raw, Metadata=meta)
    assert str(stand_in.value) == str(real.value)


def test_a_value_s3_hands_back_rfc_2047_encoded_is_kept_and_shown_as_that_text():
    access, raw = made()
    quoted, based = ENCODED, "=?UTF-8?B?Y2Fmw6kg6Zuq?="
    put(raw, Metadata={"note": quoted, "Other": based})
    assert raw.head_object(Bucket=BUCKET, Key=KEY)["Metadata"] == {"note": quoted, "other": based}
    [file] = ok(access, "files", BUCKET, "docs/", "--metadata")["files"]
    assert file["metadata"]["user_metadata"] == {"note": quoted, "other": based}


def test_user_metadata_may_be_exactly_2kb_keys_and_values_together():
    _, raw = made()
    meta = at_limit()
    assert sum(len(k.encode()) + len(v.encode()) for k, v in meta.items()) == F.METADATA_LIMIT
    put(raw, Metadata=meta)
    assert raw.head_object(Bucket=BUCKET, Key=KEY)["Metadata"] == meta


def test_user_metadata_one_byte_over_2kb_is_refused():
    _, raw = made()
    meta = at_limit(1)
    assert len(next(iter(meta.values()))) == F.METADATA_LIMIT      # the value alone would fit: the key counts too
    with pytest.raises(SampleError) as caught:
        put(raw, Metadata=meta)
    assert caught.value.response["Error"]["Code"] == "MetadataTooLarge"
    assert not raw.files.get((BUCKET, KEY))


def test_a_multipart_start_and_a_replacing_copy_check_the_same_limit():
    _, raw = made()
    over = at_limit(1)
    with pytest.raises(SampleError) as caught:
        raw.create_multipart_upload(Bucket=BUCKET, Key="up", Metadata=over)
    assert caught.value.response["Error"]["Code"] == "MetadataTooLarge"
    put(raw)
    with pytest.raises(SampleError) as caught:
        raw.copy_object(Bucket=BUCKET, Key="copy", CopySource={"Bucket": BUCKET, "Key": KEY},
                        MetadataDirective="REPLACE", Metadata=over)
    assert caught.value.response["Error"]["Code"] == "MetadataTooLarge"


def test_a_multipart_upload_keeps_the_headers_it_started_with():
    _, raw = made()
    upload = raw.create_multipart_upload(Bucket=BUCKET, Key="big", **HEADERS)["UploadId"]
    first = raw.upload_part(Bucket=BUCKET, Key="big", UploadId=upload, PartNumber=1, Body=b"0123456789")["ETag"]
    raw.complete_multipart_upload(Bucket=BUCKET, Key="big", UploadId=upload,
                                  MultipartUpload={"Parts": [{"PartNumber": 1, "ETag": first, "ChecksumSHA256":
                                                               F.b64_sha256(hashlib.sha256(b"0123456789").digest())}]})
    assert shown(raw.head_object(Bucket=BUCKET, Key="big"), *EXPECTED) == EXPECTED


def test_copy_carries_metadata_by_default_and_replaces_only_when_asked():
    _, raw = made()
    first = put(raw, **HEADERS)
    raw.copy_object(Bucket=BUCKET, Key="copy", CopySource={"Bucket": BUCKET, "Key": KEY, "VersionId": first},
                    ContentType="ignored/type", Metadata={"ignored": "yes"})
    assert shown(raw.head_object(Bucket=BUCKET, Key="copy"), *EXPECTED) == EXPECTED
    raw.copy_object(Bucket=BUCKET, Key="replaced", CopySource={"Bucket": BUCKET, "Key": KEY, "VersionId": first},
                    MetadataDirective="REPLACE", ContentType="text/plain", Metadata={"New-Key": "new"})
    head = raw.head_object(Bucket=BUCKET, Key="replaced")
    assert head["ContentType"] == "text/plain" and head["Metadata"] == {"new-key": "new"}
    assert all(head.get(name) is None for name in ("ContentEncoding", "CacheControl", "ContentDisposition", "ContentLanguage"))


# ------------------------------------------------------------ showing them: tw-s3 files --metadata

def test_files_metadata_shows_content_headers_and_user_metadata_in_json():
    access, raw = made()
    put(raw, **HEADERS)
    put(raw, key="docs/plain.bin", body=b"x")
    files = {f["key"]: f for f in ok(access, "files", BUCKET, "docs/", "--metadata")["files"]}
    assert files[KEY]["metadata"] == {
        "content_type": "Text/CSV; Charset=UTF-8", "content_encoding": "GZip",
        "cache_control": "No-Store, max-age=0",
        "user_metadata": {"made-by": "example", "note": ENCODED, "team": "Blue"}}
    assert files["docs/plain.bin"]["metadata"] == {
        "content_type": "binary/octet-stream", "content_encoding": None, "cache_control": None, "user_metadata": {}}


def test_files_metadata_shows_them_in_plain_words_without_escaping_printable_unicode():
    access, raw = made()
    put(raw, **HEADERS)
    code, out, err = run(access, "files", BUCKET, "docs/", "--metadata")
    assert code == 0 and not err
    line = next(line for line in out.splitlines() if "report é.csv" in line)
    assert "metadata type" in line and "Text/CSV; Charset=UTF-8" in line
    assert "encoding GZip" in line and "cache" in line and "No-Store, max-age=0" in line
    assert "made-by=example" in line and "team=Blue" in line
    assert f"note={ENCODED}" in line


def test_files_metadata_is_not_shown_unless_asked_for():
    access, raw = made()
    put(raw, **HEADERS)
    [file] = ok(access, "files", BUCKET, "docs/")["files"]
    assert "metadata" not in file
    code, out, err = run(access, "files", BUCKET, "docs/")
    assert code == 0 and not err
    assert "metadata type" not in out and "made-by" not in out and "ContentEncoding" not in out


def test_files_metadata_shows_each_version_and_nulls_a_delete_marker():
    access, raw = made()
    first = put(raw, **HEADERS)
    second = put(raw, ContentType="text/plain", CacheControl="no-cache", Metadata={"note": "second"})
    raw.delete_object(Bucket=BUCKET, Key=KEY)
    [file] = ok(access, "files", BUCKET, "docs/", "--versions", "--metadata")["files"]
    versions = {v["version_id"]: v["metadata"] for v in file["versions"]}
    assert versions[first] == {
        "content_type": "Text/CSV; Charset=UTF-8", "content_encoding": "GZip", "cache_control": "No-Store, max-age=0",
        "user_metadata": {"made-by": "example", "note": ENCODED, "team": "Blue"}}
    assert versions[second] == {
        "content_type": "text/plain", "content_encoding": None, "cache_control": "no-cache",
        "user_metadata": {"note": "second"}}
    markers = [v for v in file["versions"] if v["deleted"]]
    assert markers and markers[0]["metadata"] is None
    code, out, err = run(access, "files", BUCKET, "docs/", "--versions", "--metadata")
    assert code == 0 and not err
    assert f"{first}  " in out and "encoding GZip" in out
    marker_line = next(line for line in out.splitlines() if markers[0]["version_id"] + "  " in line)
    assert "delete marker" in marker_line and "metadata" not in marker_line


def test_files_metadata_shares_the_one_head_request_with_the_other_details():
    class Counting(F.SampleFiles):
        heads = 0

        def head_object(self, *args, **kw):
            Counting.heads += 1
            return super().head_object(*args, **kw)

    access = F.SampleFilesAccess(ACCOUNT, [BUCKET], NOW)
    access.files = Counting([BUCKET], NOW)
    raw = access.files
    raw.files.clear()
    put(raw, **HEADERS)
    ok(access, "files", BUCKET, "docs/", "--metadata", "--encryption", "--object-lock", "--replication")
    assert Counting.heads == 1
    Counting.heads = 0
    ok(access, "files", BUCKET, "docs/", "--versions", "--metadata", "--encryption", "--object-lock", "--replication")
    assert Counting.heads == 1


def test_files_metadata_says_when_a_file_cannot_be_read():
    class Hidden(F.SampleFiles):
        def head_object(self, Bucket, Key, VersionId="", **kw):
            if Key == "secret.txt":
                raise SampleError("AccessDenied", "made-up refusal")
            return super().head_object(Bucket, Key, VersionId, **kw)

    access = F.SampleFilesAccess(ACCOUNT, [BUCKET], NOW)
    access.files = Hidden([BUCKET], NOW)
    raw = access.files
    raw.files.clear()
    put(raw, key="secret.txt")
    put(raw, key="open.txt")
    doc = ok(access, "files", BUCKET, "--metadata")
    files = {f["key"]: f for f in doc["files"]}
    assert files["secret.txt"]["metadata"] is None and files["open.txt"]["metadata"] is not None
    code, out, err = run(access, "files", BUCKET, "--metadata")
    assert code == 0 and "metadata not read" in out


def test_files_metadata_covers_a_folder_marker():
    access, raw = made()
    put(raw, key="docs/", body=b"", ContentType="application/x-directory", Metadata={"Marker": "yes"})
    doc = ok(access, "files", BUCKET, "docs/", "--metadata")
    assert doc["folder_marker"]["metadata"]["content_type"] == "application/x-directory"
    assert doc["folder_marker"]["metadata"]["user_metadata"] == {"marker": "yes"}


# ------------------------------------------------------------ surviving a copy (restore) and a move (class)

def test_restore_single_copy_keeps_content_headers_and_user_metadata():
    access, raw = made()
    old = put(raw, **HEADERS)
    put(raw, key=KEY, body=b"newer")
    doc = ok(access, "restore", BUCKET, KEY, old)
    head = raw.head_object(Bucket=BUCKET, Key=KEY)
    assert shown(head, *EXPECTED) == EXPECTED and head["VersionId"] == doc["version_id"]
    assert raw.files[(BUCKET, KEY)][-1].part_sizes == ()
    assert shown(raw.head_object(Bucket=BUCKET, Key=KEY, VersionId=old), *EXPECTED) == EXPECTED


def test_restore_single_copy_keeps_metadata_at_the_2kb_limit():
    access, raw = made()
    meta = at_limit()
    old = put(raw, Metadata=meta, ContentType="text/plain")
    put(raw, body=b"newer")
    ok(access, "restore", BUCKET, KEY, old)
    head = raw.head_object(Bucket=BUCKET, Key=KEY)
    assert head["Metadata"] == meta and head["ContentType"] == "text/plain"


def test_restore_over_5gb_keeps_headers_and_metadata_in_parts(monkeypatch):
    monkeypatch.setattr(F, "COPY_MAX_BYTES", 10)
    monkeypatch.setattr(F, "COPY_PART_SIZE", 4)
    access, raw = made()
    old = put(raw, **HEADERS)
    put(raw, body=b"newer")
    ok(access, "restore", BUCKET, KEY, old)
    made_version = raw.files[(BUCKET, KEY)][-1]
    assert made_version.part_sizes == (4, 4, 4, 4, 2)
    assert shown(raw.head_object(Bucket=BUCKET, Key=KEY), *EXPECTED) == EXPECTED


def test_restore_in_parts_keeps_metadata_at_the_2kb_limit(monkeypatch):
    monkeypatch.setattr(F, "COPY_MAX_BYTES", 10)
    monkeypatch.setattr(F, "COPY_PART_SIZE", 4)
    access, raw = made()
    meta = at_limit()
    old = put(raw, Metadata=meta, ContentType="text/plain", CacheControl="no-store")
    put(raw, body=b"newer")
    ok(access, "restore", BUCKET, KEY, old)
    made_version = raw.files[(BUCKET, KEY)][-1]
    head = raw.head_object(Bucket=BUCKET, Key=KEY)
    assert made_version.part_sizes and head["Metadata"] == meta
    assert (head["ContentType"], head["CacheControl"]) == ("text/plain", "no-store")


def test_restore_deleted_keeps_headers_and_metadata(tmp_path):
    access, raw = made()
    old = put(raw, **HEADERS)
    raw.delete_object(Bucket=BUCKET, Key=KEY)
    note = tmp_path / "deleted.jsonl"
    note.write_text("\n".join(json.dumps(doc) for doc in (
        {"kind": "tidewater-s3/deleted-files", "version": 1, "bucket": BUCKET, "account_id": ACCOUNT,
         "region": "us-east-1", "folder": "docs/", "count": 1},
        {"sending": [{"key": KEY, "version_id": old, "bytes": len(BODY)}]},
        {"answered": [{"key": KEY, "deleted": "yes"}]})) + "\n", encoding="utf-8")
    doc = ok(access, "restore", BUCKET, "--deleted", str(note))
    assert doc["status"] == "restored"
    assert shown(raw.head_object(Bucket=BUCKET, Key=KEY), *EXPECTED) == EXPECTED


def test_class_change_single_copy_keeps_headers_and_metadata():
    access, raw = made()
    first = put(raw, **HEADERS)
    doc = ok(access, "class", BUCKET, KEY, "GLACIER_IR", "--apply")
    assert doc["status"] == "changed" and doc["version_id"]
    head = raw.head_object(Bucket=BUCKET, Key=KEY)
    assert head["StorageClass"] == "GLACIER_IR"
    assert shown(head, *EXPECTED) == EXPECTED
    assert raw.files[(BUCKET, KEY)][-1].part_sizes == ()
    assert shown(raw.head_object(Bucket=BUCKET, Key=KEY, VersionId=first), *EXPECTED) == EXPECTED


def test_class_change_in_parts_keeps_headers_and_metadata_at_the_2kb_limit(monkeypatch):
    monkeypatch.setattr(F, "COPY_MAX_BYTES", 10)
    monkeypatch.setattr(F, "COPY_PART_SIZE", 4)
    access, raw = made()
    meta = at_limit()
    first = put(raw, Metadata=meta, ContentType="Text/Plain", ContentEncoding="gzip", CacheControl="Private")
    doc = ok(access, "class", BUCKET, KEY, "STANDARD_IA", "--apply")
    made_version = raw.files[(BUCKET, KEY)][-1]
    head = raw.head_object(Bucket=BUCKET, Key=KEY)
    assert made_version.part_sizes == (4, 4, 4, 4, 2)
    assert head["StorageClass"] == "STANDARD_IA"
    assert head["Metadata"] == meta
    assert (head["ContentType"], head["ContentEncoding"], head["CacheControl"]) == ("Text/Plain", "gzip", "Private")
    old_head = raw.head_object(Bucket=BUCKET, Key=KEY, VersionId=first)
    assert (old_head["StorageClass"], old_head["Metadata"]) == ("STANDARD", meta)


def test_upload_through_put_keeps_the_default_content_type_and_no_user_metadata(tmp_path):
    access, raw = made()
    upload = tmp_path / "upload.txt"
    upload.write_text("made up\n", encoding="utf-8")
    ok(access, "put", BUCKET, str(upload), "notes/upload.txt")
    head = raw.head_object(Bucket=BUCKET, Key="notes/upload.txt")
    assert head["ContentType"] == "binary/octet-stream" and "Metadata" not in head
    [file] = ok(access, "files", BUCKET, "notes/", "--metadata")["files"]
    assert file["metadata"]["content_type"] == "binary/octet-stream" and file["metadata"]["user_metadata"] == {}
