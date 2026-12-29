"""Files encrypted with a key their uploader keeps (SSE-C): listed as S3 lists them, and get, link, restore, class
change and rm say plainly that the key is needed (or, for rm, that none is), never S3's bare answer.

S3 gives HeadObject on such a file without its key a bare 400 (no body, so no reason), and GetObject, CopyObject and
UploadPartCopy an InvalidRequest. tw-s3 never takes or keeps keys. Offline only, on the made-up files of the stand-in
AWS (`SampleFiles`): no network, no Moto.
"""

from __future__ import annotations

import io
import json
from datetime import datetime, timezone

import pytest
from tidewater_toolkit.testing import ACCOUNT

from conftest import typed_in
from tidewater_s3 import class_moves as CLASSES
from tidewater_s3 import encryption as ENC
from tidewater_s3 import files as F
from tidewater_s3.cli import main
from tidewater_s3.sample import SampleError

BUCKET = "example-sse-c"
NOW = datetime(2026, 12, 21, 12, tzinfo=timezone.utc)
KEY = "secret/plan é.txt"
PLAIN = "secret/open.txt"
BODY = b"0123456789abcdefgh"      # 18 bytes
RAW_WORDS = ("InvalidRequest", "Server Side Encryption", "correct parameters", "Bad Request", "Traceback")


def made():
    """The stand-in AWS with one bucket holding an SSE-C file and a plain one."""
    access = F.SampleFilesAccess(ACCOUNT, [BUCKET], NOW)
    raw = access.client("s3", "us-east-1")
    raw.files.clear()
    raw.put_object(Bucket=BUCKET, Key=KEY, Body=BODY, SSECustomerAlgorithm="AES256")
    raw.put_object(Bucket=BUCKET, Key=PLAIN, Body=b"open")
    return access, raw


def run(access, *argv, typed: str = ""):
    out, err = io.StringIO(), io.StringIO()
    code = main(list(argv), out=out, err=err, inp=typed_in(typed), files=access)
    return code, out.getvalue(), err.getvalue()


def ok(access, *argv):
    code, out, err = run(access, argv[0], "--json", *argv[1:])
    assert code == 0 and not err, (argv, out, err)
    return json.loads(out)


def refused(access, *argv, typed: str = "") -> str:
    """The refusal's words: exit 1, plain, and none of S3's own."""
    code, out, err = run(access, *argv, typed=typed)
    assert code == 1, (argv, code, out, err)
    assert not any(word in err for word in RAW_WORDS), err
    return err


def plain_said(err: str, file: str = KEY) -> None:
    assert f"{file} is encrypted with a key its uploader keeps (SSE-C)" in err
    assert "tw-s3 does not take or keep keys" in err


def versions(raw, key: str = KEY) -> list:
    return raw.files[(BUCKET, key)]


# ------------------------------------------------------------------ the stand-in AWS answers as S3 does

def test_the_stand_in_answers_head_with_a_bare_400():
    _, raw = made()
    with pytest.raises(SampleError) as e:
        raw.head_object(Bucket=BUCKET, Key=KEY)
    assert e.value.response["Error"] == {"Code": "400", "Message": "Bad Request"}


@pytest.mark.parametrize("call", ["get", "copy", "part copy"])
def test_the_stand_in_refuses_a_read_or_copy_without_the_key_in_s3s_words(call):
    _, raw = made()
    upload = raw.create_multipart_upload(Bucket=BUCKET, Key="x")["UploadId"]
    calls = {"get": lambda: raw.get_object(Bucket=BUCKET, Key=KEY),
             "copy": lambda: raw.copy_object(Bucket=BUCKET, Key="x", CopySource={"Bucket": BUCKET, "Key": KEY}),
             "part copy": lambda: raw.upload_part_copy(Bucket=BUCKET, Key="x", UploadId=upload, PartNumber=1,
                                                      CopySource={"Bucket": BUCKET, "Key": KEY}, CopySourceRange="bytes=0-3")}
    with pytest.raises(SampleError) as e:
        calls[call]()
    assert e.value.response["Error"] == {"Code": "InvalidRequest", "Message": F.SSE_C_SAID}
    assert F.needs_customer_key(e.value)


def test_the_stand_in_answers_with_the_key_and_lists_and_tags_without_it():
    _, raw = made()
    head = raw.head_object(Bucket=BUCKET, Key=KEY, SSECustomerAlgorithm="AES256")
    assert head["SSECustomerAlgorithm"] == "AES256" and "ServerSideEncryption" not in head
    assert ENC.of_file(head)["kind"] == ENC.CUSTOMER
    assert raw.get_object(Bucket=BUCKET, Key=KEY, SSECustomerAlgorithm="AES256")["Body"].read() == BODY
    assert raw.get_object_tagging(Bucket=BUCKET, Key=KEY) == {"TagSet": []}
    listed = {c["Key"]: c["Size"] for c in raw.list_objects_v2(Bucket=BUCKET, Prefix="secret/")["Contents"]}
    assert listed == {KEY: len(BODY), PLAIN: 4}


def test_only_its_own_kind_of_invalid_request_is_read_as_the_key_missing():
    other = SampleError("InvalidRequest", "The storage class you specified is not valid")
    assert not F.needs_customer_key(other)
    assert not F.needs_customer_key(SampleError("400", "Bad Request"))     # HeadObject's: told apart by the listing
    assert not F.needs_customer_key(ValueError("no response"))


# ------------------------------------------------------------------------------------- listed right

def test_a_plain_listing_shows_the_file_as_s3_lists_it_with_no_extra_request():
    access, raw = made()
    raw.head_object = None      # any HeadObject fails
    doc = ok(access, "files", BUCKET, "secret/")
    file = next(f for f in doc["files"] if f["key"] == KEY)
    assert (file["size"], file["storage_class"]) == (len(BODY), "STANDARD")
    assert "encrypted_with" not in file
    code, out, err = run(access, "files", BUCKET, "secret/")
    assert code == 0 and not err and "plan é.txt" in out and "SSE-C" not in out


def test_versions_list_every_version_whatever_its_encryption():
    access, raw = made()
    raw.put_object(Bucket=BUCKET, Key=KEY, Body=b"newer, not SSE-C")
    doc = ok(access, "files", BUCKET, "secret/", "--versions")
    file = next(f for f in doc["files"] if f["key"] == KEY)
    assert [v["size"] for v in file["versions"]] == [16, len(BODY)]


def test_encryption_names_the_customer_key():
    access, _ = made()
    doc = ok(access, "files", BUCKET, "secret/", "--encryption")
    kinds = {f["key"]: f["encrypted_with"]["kind"] for f in doc["files"]}
    assert kinds == {KEY: "customer-key", PLAIN: "s3"}
    code, out, _ = run(access, "files", BUCKET, "secret/", "--encryption")
    line = next(x for x in out.splitlines() if "plan é.txt" in x)
    assert "a key its uploader keeps (SSE-C)" in line
    assert F.SSE_C_LISTED in out


@pytest.mark.parametrize("option", ["--metadata", "--object-lock", "--replication"])
def test_other_details_say_why_they_are_missing(option):
    access, _ = made()
    doc = ok(access, "files", BUCKET, "secret/", option)
    files = {f["key"]: f for f in doc["files"]}
    assert files[KEY]["encrypted_with"] == {"kind": "customer-key", "kms_key": None, "bucket_key": None}
    assert "encrypted_with" not in files[PLAIN]        # nothing more than asked for a file S3 described
    code, out, err = run(access, "files", BUCKET, "secret/", option)
    assert code == 0 and not err
    assert F.SSE_C_LISTED in out
    if option == "--metadata":
        assert files[KEY]["metadata"] is None
        line = next(x for x in out.splitlines() if "plan é.txt" in x)
        assert "metadata not read (S3 describes it only with its uploader's key)" in line
        assert "your sign-in may not read" not in line


def test_each_version_says_its_own_encryption():
    access, raw = made()
    raw.put_object(Bucket=BUCKET, Key=KEY, Body=b"newer, not SSE-C", ContentType="text/plain")
    doc = ok(access, "files", BUCKET, "secret/", "--versions", "--metadata")
    file = next(f for f in doc["files"] if f["key"] == KEY)
    newer, older = file["versions"]
    assert "encrypted_with" not in newer and newer["metadata"]["content_type"] == "text/plain"
    assert older["encrypted_with"]["kind"] == "customer-key" and older["metadata"] is None
    _, out, _ = run(access, "files", BUCKET, "secret/", "--versions", "--metadata")
    assert f"{older['version_id']}  " in out and "S3 describes it only with its uploader's key" in out


def test_a_refused_detail_is_still_not_called_sse_c():
    access, raw = made()

    def head_object(**kw):
        raise SampleError("AccessDenied", "Access Denied")
    raw.head_object = head_object
    doc = ok(access, "files", BUCKET, "secret/", "--metadata")
    assert not any("encrypted_with" in f for f in doc["files"])
    _, out, _ = run(access, "files", BUCKET, "secret/", "--metadata")
    assert F.SSE_C_LISTED not in out


# ---------------------------------------------------------------------------------------------- get

def test_get_says_the_key_is_needed_and_keeps_nothing(tmp_path):
    access, _ = made()
    err = refused(access, "get", BUCKET, KEY, str(tmp_path))
    plain_said(err)
    assert "Nothing was downloaded." in err
    assert "aws s3api get-object" in err and "--sse-customer-key fileb://KEY-FILE" in err
    assert list(tmp_path.iterdir()) == []


def test_get_of_an_sse_c_version_names_the_version(tmp_path):
    access, raw = made()
    old = versions(raw)[-1].version_id
    raw.put_object(Bucket=BUCKET, Key=KEY, Body=b"newer, not SSE-C")
    err = refused(access, "get", BUCKET, KEY, str(tmp_path), "--version", old)
    assert f"Version {old} of {KEY} is encrypted with a key its uploader keeps (SSE-C)" in err
    assert f"--version-id={old}" in err
    doc = ok(access, "get", BUCKET, KEY, str(tmp_path / "now.txt"))
    assert doc["bytes"] == 16


def test_get_of_a_big_file_in_ranges_says_so_too_and_leaves_no_partial(tmp_path, monkeypatch):
    monkeypatch.setattr(F, "GET_PART_SIZE", 4)
    access, _ = made()
    err = refused(access, "get", BUCKET, KEY, str(tmp_path))
    plain_said(err)
    assert list(tmp_path.iterdir()) == []


def test_get_json_gives_the_plain_words(tmp_path):
    access, _ = made()
    code, out, err = run(access, "get", "--json", BUCKET, KEY, str(tmp_path))
    assert code == 1
    said = out + err
    assert "SSE-C" in said and not any(word in said for word in RAW_WORDS)


def test_get_refused_by_a_range_after_the_first_answer_says_so(tmp_path, monkeypatch):
    """A later byte range refused for the key (as when the file was written over by one encrypted with its uploader's
    key): plain words, and nothing kept."""
    monkeypatch.setattr(F, "GET_PART_SIZE", 4)
    access, raw = made()
    raw.put_object(Bucket=BUCKET, Key=PLAIN, Body=b"open, long enough for ranges")
    real = raw.get_object

    def get_object(**kw):
        if kw.get("Range"):
            raise SampleError("InvalidRequest", F.SSE_C_SAID)
        return real(**kw)
    raw.get_object = get_object
    err = refused(access, "get", BUCKET, PLAIN, str(tmp_path))
    plain_said(err, PLAIN)
    assert list(tmp_path.iterdir()) == []


# ---------------------------------------------------------------------------------------------- link

def test_link_is_refused_as_a_link_cannot_carry_the_key():
    access, _ = made()
    err = refused(access, "link", BUCKET, KEY)
    plain_said(err)
    assert "no link was made" in err and "https://" not in err


def test_link_to_a_file_that_is_not_listed_keeps_the_general_words():
    access, raw = made()

    def head_object(**kw):
        raise SampleError("400", "Bad Request")
    raw.head_object = head_object
    code, out, err = run(access, "link", BUCKET, "secret/nothing-here.txt")
    assert code != 0 and "SSE-C" not in err


# ------------------------------------------------------------------------------------------- restore

def test_restore_of_an_sse_c_version_is_refused_plainly():
    access, raw = made()
    old = versions(raw)[-1].version_id
    raw.put_object(Bucket=BUCKET, Key=KEY, Body=b"newer, not SSE-C")
    before = len(versions(raw))
    err = refused(access, "restore", BUCKET, KEY, old)
    plain_said(err)
    assert f"Version {old} of {KEY}" in err and "Nothing was changed." in err
    assert "--copy-source-sse-customer-key" in err
    assert len(versions(raw)) == before


def test_restore_over_an_sse_c_newest_version_works():
    """Only the version copied must be readable: the newest one is left as an older version."""
    access, raw = made()
    raw.files[(BUCKET, KEY)][-1].customer_key = False
    old = versions(raw)[-1].version_id
    raw.put_object(Bucket=BUCKET, Key=KEY, Body=b"sealed", SSECustomerAlgorithm="AES256")
    doc = ok(access, "restore", BUCKET, KEY, old)
    assert doc["status"] == "restored" and versions(raw)[-1].body == BODY


class Described(F.SampleFiles):
    """S3 described the file (as for one that changed to SSE-C between the look and the copy)."""

    def head_object(self, *args, **kw):
        return super().head_object(*args, **{**kw, "SSECustomerAlgorithm": "AES256"})


def described():
    access = F.SampleFilesAccess(ACCOUNT, [BUCKET], NOW)
    access.files = Described([BUCKET], NOW)
    raw = access.files
    raw.files.clear()
    raw.put_object(Bucket=BUCKET, Key=KEY, Body=BODY, SSECustomerAlgorithm="AES256")
    return access, raw


def test_restore_whose_copy_is_refused_for_the_key_says_so():
    access, raw = described()
    old = versions(raw)[-1].version_id
    raw.put_object(Bucket=BUCKET, Key=KEY, Body=b"newer")
    err = refused(access, "restore", BUCKET, KEY, old)
    plain_said(err)
    assert "Nothing was changed." in err


def test_restore_in_parts_stops_with_plain_words_and_no_parts_left(monkeypatch):
    monkeypatch.setattr(F, "COPY_MAX_BYTES", 10)
    monkeypatch.setattr(F, "COPY_PART_SIZE", 4)
    access, raw = described()
    old = versions(raw)[-1].version_id
    raw.put_object(Bucket=BUCKET, Key=KEY, Body=b"newer")
    before = len(versions(raw))
    code, out, err = run(access, "restore", BUCKET, KEY, old)
    assert code != 0 and not any(word in err for word in RAW_WORDS), err
    assert F.SSE_C_WHY in err and "The file is as it was." in err
    assert "Run the same command again" not in err
    assert len(versions(raw)) == before
    assert not [u for u in raw._started.values() if u["key"] == KEY]


def test_restore_deleted_names_the_file_it_could_not_bring_back(tmp_path):
    access, raw = made()
    old = versions(raw)[-1].version_id
    plain = versions(raw, PLAIN)[-1].version_id
    raw.delete_object(Bucket=BUCKET, Key=KEY)
    raw.delete_object(Bucket=BUCKET, Key=PLAIN)
    note = tmp_path / "deleted.jsonl"
    note.write_text("\n".join(json.dumps(doc) for doc in (
        {"kind": "tidewater-s3/deleted-files", "version": 1, "bucket": BUCKET, "account_id": ACCOUNT,
         "region": "us-east-1", "folder": "secret/", "count": 2},
        {"sending": [{"key": KEY, "version_id": old, "bytes": len(BODY)},
                     {"key": PLAIN, "version_id": plain, "bytes": 4}]},
        {"answered": [{"key": KEY, "deleted": "yes"}, {"key": PLAIN, "deleted": "yes"}]})) + "\n", encoding="utf-8")
    code, out, err = run(access, "restore", BUCKET, "--deleted", str(note), "--json")
    said = out + err
    assert "SSE-C" in said and not any(word in said for word in RAW_WORDS), said
    assert versions(raw, PLAIN)[-1].body == b"open"         # the other file came back
    assert versions(raw)[-1].body is None                   # this one is still deleted


# --------------------------------------------------------------------------------------------- class

@pytest.mark.parametrize("apply", [False, True])
def test_class_change_is_refused_plainly(apply):
    access, raw = made()
    before = len(versions(raw))
    err = refused(access, "class", BUCKET, KEY, "GLACIER_IR", *(["--apply"] if apply else []))
    plain_said(err)
    assert "Nothing was changed." in err and "--sse-customer-key" in err
    assert len(versions(raw)) == before and versions(raw)[-1].storage_class == "STANDARD"


def test_class_change_whose_copy_is_refused_for_the_key_says_so():
    access, raw = described()
    before = len(versions(raw))
    err = refused(access, "class", BUCKET, KEY, "GLACIER_IR", "--apply")
    plain_said(err)
    assert len(versions(raw)) == before


def test_class_change_in_parts_stops_with_plain_words(monkeypatch):
    monkeypatch.setattr(F, "COPY_MAX_BYTES", 10)
    monkeypatch.setattr(F, "COPY_PART_SIZE", 4)
    access, raw = described()
    before = len(versions(raw))
    code, out, err = run(access, "class", BUCKET, KEY, "GLACIER_IR", "--apply")
    assert code != 0 and F.SSE_C_WHY in err and not any(word in err for word in RAW_WORDS), err
    assert "Run the same command again" not in err
    assert len(versions(raw)) == before


def test_a_bare_400_for_a_file_not_listed_is_not_called_sse_c():
    """Where the bucket does not list the file either, a 400 is more likely the sign-in or region: S3's general words."""
    access, raw = made()

    def head_object(**kw):
        raise SampleError("400", "Bad Request")

    def listing(**kw):
        raise SampleError("400", "Bad Request")
    raw.head_object = head_object
    raw.list_object_versions = listing
    raw.list_objects_v2 = listing
    with pytest.raises(SampleError):
        CLASSES.preview(raw, BUCKET, ACCOUNT, KEY, "GLACIER_IR", "us-east-1", NOW)
    assert F.sealed(raw, BUCKET, ACCOUNT, KEY) is None


def test_sealed_falls_back_to_the_plain_listing():
    _, raw = made()

    def no_versions(**kw):
        raise SampleError("AccessDenied", "Access Denied")
    raw.list_object_versions = no_versions
    found = F.sealed(raw, BUCKET, ACCOUNT, KEY)
    assert found and found["size"] == len(BODY) and found["version_id"] is None
    assert F.sealed(raw, BUCKET, ACCOUNT, KEY, "some-version") is None
    assert F.sealed(raw, BUCKET, ACCOUNT, "secret/plan") is None       # a longer name is another file


# ------------------------------------------------------------------------------------------------ rm

def test_rm_deletes_it_as_a_delete_needs_no_key():
    access, raw = made()
    doc = ok(access, "rm", BUCKET, KEY, "--confirm", KEY)
    assert doc["status"] == "deleted" and versions(raw)[-1].body is None
    assert any("deleting it needs no key" in n and "delete marker in the S3 console" in n for n in doc.get("notes", []))


def test_rm_text_does_not_offer_a_restore_that_cannot_work():
    access, raw = made()
    code, out, err = run(access, "rm", BUCKET, KEY, typed=KEY + "\n")
    assert code == 0, err
    said = out + err
    assert "tw-s3 restore cannot copy it back" in said
    assert "can be brought back with tw-s3 restore" not in said and "tw-s3 restore brings one back" not in said


def test_rm_preview_takes_the_size_from_the_listing():
    _, raw = made()
    doc = F.delete_preview(raw, BUCKET, ACCOUNT, KEY)
    assert doc["bytes"] == len(BODY) and doc["version_id"] == versions(raw)[-1].version_id
