"""A restore of a version over S3's 5 GB limit for one copy goes in parts inside S3, and is one whole new version or none.

The limits are made a few bytes, so the files are too. Runs on an in-memory stand-in, and on Moto in the extra run
(TW_S3_TEST_MOTO=1), where real boto3 requests are encoded, retried and parsed. Offline either way.
"""

import hashlib
import io
import os
from datetime import datetime, timezone
from urllib.parse import parse_qsl

import pytest
from botocore.exceptions import ReadTimeoutError
from tidewater_toolkit.testing import ACCOUNT

from tidewater_s3 import cli
from tidewater_s3 import files as F
from tidewater_s3.sample import SampleError
from tidewater_s3.settings import Settings

from test_files import BUCKET as STUB_BUCKET
from test_files import access, head_bucket
from test_object_names import tw
from test_s3_round_trip import backend  # noqa: F401  (the fixture: Moto, or no network)

BUCKET, KEY = "example-large-copies", "big files/a+b é.bin"
MOTO = os.environ.get("TW_S3_TEST_MOTO") == "1"
LIMIT, PART = 10, 4
OLD = b"0123456789abcdefgh"      # 18 bytes: parts of 4, 4, 4, 4 and 2


class InParts(F.SampleFiles):
    """The made-up files, with the calls of a copy in parts as S3 answers them."""

    def __init__(self):
        super().__init__([BUCKET], datetime.now(timezone.utc))
        self.uploads = {}

    def put_object(self, Bucket, Key, Body, Tagging="", StorageClass="STANDARD", **kw):
        answer = super().put_object(Bucket, Key, Body)
        v = self.files[(Bucket, Key)][-1]
        v.storage_class, v.tagging = StorageClass, Tagging
        v.kept = {k: kw[k] for k in F.COPIED_HEADERS if k in kw}
        return answer

    def head_object(self, Bucket, Key, VersionId="", **kw):
        v = self._latest(Bucket, Key, VersionId)
        etag = '"' + hashlib.md5(v.body).hexdigest() + '"'
        return {**super().head_object(Bucket, Key, VersionId), **v.kept, "ETag": etag}

    def get_object_tagging(self, Bucket, Key, VersionId="", **kw):
        return {"TagSet": [{"Key": k, "Value": w} for k, w in parse_qsl(self._latest(Bucket, Key, VersionId).tagging)]}

    def create_multipart_upload(self, **kw):
        self.uploads["up"] = (kw, {})
        return {"UploadId": "up"}

    def upload_part_copy(self, Bucket, Key, UploadId, PartNumber, CopySource, CopySourceRange, CopySourceIfMatch, **kw):
        if self.head_object(**CopySource)["ETag"] != CopySourceIfMatch:
            raise SampleError("PreconditionFailed")
        first, last = map(int, CopySourceRange.removeprefix("bytes=").split("-"))
        body = self._latest(**CopySource).body
        assert 0 <= first <= last < len(body)
        self.uploads[UploadId][1][PartNumber] = body[first:last + 1]
        return {"CopyPartResult": {"ETag": f'"e{PartNumber}"', "ChecksumSHA256": self.part_sum(body[first:last + 1])}}

    @staticmethod
    def part_sum(body):
        return F.b64_sha256(hashlib.sha256(body).digest())

    def complete_multipart_upload(self, Bucket, Key, UploadId, MultipartUpload, **kw):
        started, parts = self.uploads.pop(UploadId)
        assert MultipartUpload["Parts"] == [{"PartNumber": n, "ETag": f'"e{n}"', "ChecksumSHA256": self.part_sum(parts[n])}
                                            for n in range(1, len(parts) + 1)]
        bodies = [parts[n] for n in sorted(parts)]
        return {**self.put_object(**started, Body=b"".join(bodies)),
                "ChecksumSHA256": self.part_sum(b"".join(hashlib.sha256(b).digest() for b in bodies)) + f"-{len(bodies)}"}

    def list_parts(self, UploadId, **kw):
        if UploadId not in self.uploads:
            raise SampleError("NoSuchUpload")
        return {"IsTruncated": False, "Parts": [{"PartNumber": n, "Size": len(b), "ETag": f'"e{n}"', "ChecksumSHA256": self.part_sum(b)}
                                                for n, b in sorted(self.uploads[UploadId][1].items())]}

    def abort_multipart_upload(self, UploadId, **kw):
        if self.uploads.pop(UploadId, None) is None:
            raise SampleError("NoSuchUpload")
        return {}

    def list_multipart_uploads(self, Bucket):
        return {"Uploads": list(self.uploads)} if self.uploads else {}


class Watched:
    """A files client that notes its calls; fail: {method: (the call it starts at, the error)}."""

    def __init__(self, inner, fail):
        self.inner, self.fail, self.calls = inner, fail, []

    def __getattr__(self, name):
        fn = getattr(self.inner, name)

        def call(**kw):
            self.calls.append((name, kw))
            at, error = self.fail.get(name, (0, None))
            if error and sum(n == name for n, _ in self.calls) >= at:
                raise error
            return fn(**kw)
        return call

    def named(self, name):
        return [kw for n, kw in self.calls if n == name]


class Place:
    """One bucket with files in it, the own sign-in the commands get, and a raw client to look at the result with."""

    def __init__(self, files, raw):
        self.files, self.raw, self.fail, self.last = files, raw, {}, None
        real = files.client

        def client(service, region):
            made = real(service, region)
            if service == "s3":
                self.last = made = Watched(made, self.fail)
            return made
        files.client = client

    def put(self, body, **kw):
        return self.raw.put_object(Bucket=BUCKET, Key=KEY, Body=body, **kw)["VersionId"]

    def body(self):
        return self.raw.get_object(Bucket=BUCKET, Key=KEY)["Body"].read()

    def versions(self):
        page = self.raw.list_object_versions(Bucket=BUCKET, Prefix=KEY)
        return [v["VersionId"] for v in page["Versions"]]

    def unfinished(self):
        return self.raw.list_multipart_uploads(Bucket=BUCKET).get("Uploads", [])

    def restore(self, version, *flags):
        out, err = io.StringIO(), io.StringIO()
        code = cli.main(["restore", *flags, BUCKET, KEY, version], out=out, err=err, inp=io.StringIO(), files=self.files)
        return code, out.getvalue(), err.getvalue()


@pytest.fixture
def place(backend, monkeypatch):  # noqa: F811
    monkeypatch.setattr(F, "COPY_MAX_BYTES", LIMIT)
    monkeypatch.setattr(F, "COPY_PART_SIZE", PART)
    if not MOTO:
        files = F.SampleFilesAccess(ACCOUNT, [BUCKET], datetime.now(timezone.utc))
        files.files = InParts()
        yield Place(files, files.files)
        return
    import boto3
    monkeypatch.setattr("moto.s3.models.S3_UPLOAD_PART_MIN_SIZE", 1)
    monkeypatch.setattr("botocore.endpoint.time.sleep", lambda seconds: None)
    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket=BUCKET)
    # as S3 makes a new bucket; Moto leaves it out, and then a copy may leave an access list behind
    s3.put_bucket_ownership_controls(Bucket=BUCKET, OwnershipControls={"Rules": [{"ObjectOwnership": "BucketOwnerEnforced"}]})
    s3.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
    yield Place(F.FilesAccess(None, Settings()), s3)


@pytest.mark.parametrize("size, parts", [(LIMIT - 1, 0), (LIMIT, 0), (LIMIT + 1, 3), (12, 3), (13, 4), (100, 25)])
def test_every_byte_comes_back_and_only_over_the_limit_in_parts(place, size, parts):
    body = bytes(range(size))
    old = place.put(body)
    new = place.put(b"newer")
    code, doc, err = tw(place.files, "restore", BUCKET, KEY, old)
    assert code == 0 and not err, doc
    assert place.body() == body
    assert doc["bytes"] == size and doc["from_version"] == old
    assert doc["notes"] == [f"To undo this: tw-s3 restore {BUCKET} '{KEY}' {new}"]
    assert set(place.versions()) == {old, new, doc["version_id"]}      # nothing removed, one version added
    assert len(place.last.named("upload_part_copy")) == parts
    assert len(place.last.named("copy_object")) == (0 if parts else 1)
    assert not place.unfinished()


def test_the_copy_keeps_what_one_copy_would(place):
    old = place.put(OLD, ContentType="text/csv", CacheControl="no-store", ContentDisposition="attachment",
                    ContentLanguage="pl", Metadata={"made-by": "example"}, StorageClass="STANDARD_IA",
                    Tagging="team=a%3Db%20c&stage=x%2By")
    place.put(b"newer")
    assert place.restore(old)[0] == 0
    head = place.raw.head_object(Bucket=BUCKET, Key=KEY)
    assert {k: head.get(k) for k in ("ContentType", "CacheControl", "ContentDisposition", "ContentLanguage", "Metadata",
                                     "StorageClass")} == {
        "ContentType": "text/csv", "CacheControl": "no-store", "ContentDisposition": "attachment", "ContentLanguage": "pl",
        "Metadata": {"made-by": "example"}, "StorageClass": "STANDARD_IA"}
    tags = place.raw.get_object_tagging(Bucket=BUCKET, Key=KEY)["TagSet"]
    assert {t["Key"]: t["Value"] for t in tags} == {"team": "a=b c", "stage": "x+y"}


def test_a_person_is_told_before_the_wait_and_json_stays_one_document(place):
    old = place.put(OLD)
    code, out, err = place.restore(old)
    assert code == 0 and out.startswith("Restored ")
    assert err == "Copying 18 bytes inside S3 in 5 parts; this can take a while.\n"


def test_tags_the_sign_in_may_not_read_are_said(place):
    old = place.put(OLD, Tagging="team=a")
    place.fail["get_object_tagging"] = (1, SampleError("AccessDenied"))
    code, doc, _ = tw(place.files, "restore", BUCKET, KEY, old)
    assert code == 0 and doc["notes"][0] == F.TAGS_NOT_READ and place.body() == OLD
    assert F.TAGS_NOT_READ in place.restore(old)[1]


def test_tags_that_could_not_be_read_for_another_reason_stop_it_before_it_starts(place):
    old = place.put(OLD)
    place.fail["get_object_tagging"] = (1, SampleError("SlowDown"))
    code, _, err = place.restore(old)
    assert code == 1 and "Nothing was changed" in err
    assert not place.last.named("create_multipart_upload")


@pytest.mark.parametrize("method, at, where", [
    ("upload_part_copy", 1, "part 1 of 5"), ("upload_part_copy", 3, "part 3 of 5"),
    ("complete_multipart_upload", 1, "putting the parts together")])
def test_a_copy_s3_is_too_busy_for_leaves_the_file_as_it_was_and_goes_on(place, monkeypatch, method, at, where):
    monkeypatch.setattr(F, "COPY_AT_ONCE", 1)      # so it is known which part fails
    old = place.put(OLD)
    new = place.put(b"newer")
    place.fail[method] = (at, SampleError("SlowDown"))
    code, out, err = place.restore(old)
    assert code == 1 and not out
    assert f"stopped at {where}. " in err and "The file is as it was." in err, err
    assert "Run the same command again" in err and set(place.versions()) == {old, new} and place.body() == b"newer"
    kept = {"part 1 of 5": 0, "part 3 of 5": 2}.get(where, 5)      # what S3 has stays (tests/test_long_runs.py)
    assert ("parts already copied were cleared" in err) is (kept == 0) and len(place.unfinished()) == (1 if kept else 0)
    assert not kept or f"S3 keeps the {kept} parts it has" in err, err
    place.fail.clear()
    code, _, err = place.restore(old)      # the same command again
    assert code == 0 and place.body() == OLD and not place.unfinished()
    # Moto lists parts without their checksums: such parts are not trusted, and copied again.
    assert len(place.last.named("upload_part_copy")) == (5 if MOTO else 5 - kept)


def test_after_a_failed_part_the_rest_is_not_copied(place, monkeypatch):
    monkeypatch.setattr(F, "COPY_AT_ONCE", 2)
    old = place.put(bytes(200) * 10)      # 500 parts
    place.fail["upload_part_copy"] = (3, SampleError("AccessDenied"))
    code, doc, _ = tw(place.files, "restore", BUCKET, KEY, old)
    assert code == 1 and doc["error"] == "aws" and "Your own sign-in may not do that here." in doc["message"]
    assert len(place.last.named("upload_part_copy")) <= 4      # the one that failed, and one beside it
    assert place.last.calls[-1][0] == "abort_multipart_upload"      # after the parts on their way


def test_parts_that_could_not_be_cleared_are_said(place):
    old = place.put(OLD)
    for method in ("upload_part_copy", "abort_multipart_upload"):
        place.fail[method] = (1, SampleError("ExpiredToken"))
    code, _, err = place.restore(old)
    assert code == 1 and "could not be cleared. " in err and "They cost storage until" in err
    assert "were cleared" not in err and "The file is as it was." in err


def test_no_answer_at_the_end_says_it_may_have_been_made(place):
    old = place.put(OLD)
    place.fail["complete_multipart_upload"] = (1, ReadTimeoutError(endpoint_url="https://made-up.example.com"))
    code, _, err = place.restore(old)
    assert code == 1 and "may or may not have been made" in err and "tw-s3 versions" in err
    assert "as it was" not in err and len(place.last.named("complete_multipart_upload")) == 1


def test_ctrl_c_clears_the_parts(place):
    old = place.put(OLD)
    place.fail["upload_part_copy"] = (2, KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        F.restore_file(place.files.client("s3", "us-east-1"), BUCKET, ACCOUNT, KEY, old)
    assert not place.unfinished() and place.versions() == [old]


def test_the_largest_files_stay_within_ten_thousand_parts(place, monkeypatch):
    monkeypatch.setattr(F, "MAX_PARTS", 3)
    old = place.put(OLD)
    assert place.restore(old)[0] == 0 and place.body() == OLD
    assert [p["CopySourceRange"] for p in sorted(place.last.named("upload_part_copy"), key=lambda p: p["PartNumber"])] == [
        "bytes=0-5", "bytes=6-11", "bytes=12-17"]


def test_the_real_limits():
    assert F.COPY_MAX_BYTES == 5 * 1024 ** 3
    assert 5 * 1024 ** 2 <= F.COPY_PART_SIZE <= F.COPY_MAX_BYTES      # what S3 takes as one part
    assert F.MAX_PARTS == 10_000


def test_the_calls_for_a_real_six_gb_version(monkeypatch):
    """The exact requests, checked by botocore against S3's own description; sizes as they are."""
    monkeypatch.setattr(F, "COPY_AT_ONCE", 1)
    monkeypatch.setattr(F, "COPY_PART_SIZE", 4 * 1024 ** 3)
    fa, stub, _ = access()
    head_bucket(stub)
    where = {"Bucket": STUB_BUCKET, "Key": "a.csv", "ExpectedBucketOwner": ACCOUNT}
    stub.add_response("head_object", {"ContentLength": 6 * 1024 ** 3, "ETag": '"old"'},
                      {**where, "VersionId": "v1", "ChecksumMode": "ENABLED"})
    stub.add_response("head_object", {"ContentLength": 7, "VersionId": "v2"}, where)      # what the undo note names
    stub.add_response("get_bucket_versioning", {"Status": "Enabled"}, {"Bucket": STUB_BUCKET, "ExpectedBucketOwner": ACCOUNT})
    stub.add_response("get_object_tagging", {"TagSet": []}, {**where, "VersionId": "v1"})
    stub.add_response("create_multipart_upload", {"UploadId": "up"}, {**where, "ChecksumAlgorithm": "SHA256"})
    for n, span in ((1, "bytes=0-4294967295"), (2, "bytes=4294967296-6442450943")):
        stub.add_response("upload_part_copy", {"CopyPartResult": {"ETag": f'"e{n}"', "ChecksumSHA256": f"c{n}"}},
                          {**where, "UploadId": "up", "PartNumber": n, "CopySourceRange": span,
                           "CopySource": {"Bucket": STUB_BUCKET, "Key": "a.csv", "VersionId": "v1"},
                           "CopySourceIfMatch": '"old"', "ExpectedSourceBucketOwner": ACCOUNT})
    stub.add_response("complete_multipart_upload", {"VersionId": "v9"},
                      {**where, "UploadId": "up", "MultipartUpload": {"Parts": [
                          {"PartNumber": n, "ETag": f'"e{n}"', "ChecksumSHA256": f"c{n}"} for n in (1, 2)]}})
    out, err = io.StringIO(), io.StringIO()
    assert cli.main(["restore", STUB_BUCKET, "a.csv", "v1"], out=out, err=err, files=fa) == 0
    assert "Copying 6.0 GB inside S3 in 2 parts" in err.getvalue()
    assert f"To undo this: tw-s3 restore {STUB_BUCKET} a.csv v2" in out.getvalue()
    stub.assert_no_pending_responses()


# ------------------------------------------- how far it is, what cannot be copied, and the way back

@pytest.fixture
def clock(monkeypatch):
    """Ten seconds pass each time the copy looks at the clock."""
    class Clock:
        now = 0

        def monotonic(self):
            self.now += 10
            return self.now
    monkeypatch.setattr(F, "time", Clock())


def test_a_long_copy_says_how_far_it_is_now_and_then(place, clock):
    old = place.put(OLD)
    code, out, err = place.restore(old)
    first, *lines = err.splitlines()
    assert code == 0 and first.startswith("Copying 18 bytes") and out.startswith("Restored ")
    # 5 parts, a line at most every 15 seconds and none for the last part, which "Restored" follows
    assert lines == ["Copied 8 bytes of 18 bytes (44%).", "Copied 16 bytes of 18 bytes (88%)."]


def test_a_quick_copy_and_json_say_nothing_on_the_way(place, clock, monkeypatch):
    old = place.put(OLD)
    code, _, err = tw(place.files, "restore", BUCKET, KEY, old)
    assert code == 0 and err == ""
    monkeypatch.setattr(F, "PROGRESS_SECONDS", 10_000)
    assert len(place.restore(old)[2].splitlines()) == 1


@pytest.mark.parametrize("large", [True, False])
def test_the_undo_note_brings_back_what_was_there(place, large):
    old, new = place.put(OLD if large else b"old"), place.put(b"newer" * (5 if large else 1))
    _, out, _ = place.restore(old)
    note = out.splitlines()[1]
    assert note == f"To undo this: tw-s3 restore {BUCKET} '{KEY}' {new}"
    import shlex
    argv = shlex.split(note.partition(": tw-s3 ")[2])
    assert cli.main(argv, out=io.StringIO(), err=io.StringIO(), inp=io.StringIO(), files=place.files) == 0
    assert place.body() == b"newer" * (5 if large else 1)


def test_the_undo_note_of_a_deleted_file_deletes_it_again(place):
    old = place.put(OLD)
    place.raw.delete_object(Bucket=BUCKET, Key=KEY)
    code, out, _ = place.restore(old)
    assert code == 0 and f"To undo this (the file was deleted before): tw-s3 rm {BUCKET} '{KEY}'" in out


def test_the_newest_version_again_has_nothing_to_undo(place):
    assert "the newest already, so there is nothing to undo" in place.restore(place.put(OLD))[1]


@pytest.mark.parametrize("before, made, says", [
    (None, "v9", "your sign-in could not read which that was: tw-s3 versions"),
    ({}, "v9", "tw-s3 rm b k"), ({}, "null", "tw-s3 rm b k --for-good"), ({}, None, "tw-s3 rm b k --for-good"),
    ({"VersionId": "v2"}, "v9", "To undo this: tw-s3 restore b k v2"),
    ({"VersionId": "v2"}, "null", "To undo this: tw-s3 restore b k v2"),
    ({"VersionId": "null"}, "v9", "To undo this: tw-s3 restore b k null"),      # older than versioning: it stays
    ({"VersionId": "null"}, "null", "This cannot be undone"), ({"ContentLength": 1}, None, "This cannot be undone"),
    ({"VersionId": "v2", "StorageClass": "DEEP_ARCHIVE"}, "v9", "restored from the archive first")])
def test_the_undo_note_for_every_kind_of_version_before(before, made, says):
    note = F._way_back("b", "k", "v1", before, made)
    assert says in note


@pytest.mark.parametrize("code", ["403", "400"])
def test_a_newest_version_that_cannot_be_read_does_not_stop_the_restore(code):
    fa, stub, _ = access()
    head_bucket(stub)
    stub.add_response("head_object", {"ContentLength": 5})
    stub.add_client_error("head_object", code, http_status_code=int(code))
    stub.add_response("get_bucket_versioning", {"Status": "Enabled"})
    stub.add_response("copy_object", {"VersionId": "v9"})
    out = io.StringIO()
    assert cli.main(["restore", STUB_BUCKET, "a.csv", "v1"], out=out, err=out, files=fa) == 0
    assert "could not read which that was" in out.getvalue()
    stub.assert_no_pending_responses()


def test_a_key_its_uploader_keeps_is_refused_plainly():
    """S3 answers a bare 400 for such a file, and for an ID it cannot read (stubbed: Moto does not)."""
    fa, stub, _ = access()
    head_bucket(stub)
    for _ in range(2):      # with the file's checksum, then without
        stub.add_client_error("head_object", "400", http_status_code=400)
    stub.add_client_error("list_object_versions", "AccessDenied", http_status_code=403)
    err = io.StringIO()
    assert cli.main(["restore", STUB_BUCKET, "a.csv", "v1"], out=err, err=err, files=fa) == 1
    said = err.getvalue()
    assert "SSE-C" in said and "mistyped" in said and "Nothing was changed" in said and "sign in again" not in said
    stub.assert_no_pending_responses()


def test_a_directory_bucket_is_refused_before_any_call():
    with pytest.raises(F.FilesRefused, match="keeps no older versions"):
        F.restore_file(None, "example--use1-az4--x-s3", ACCOUNT, KEY, "v1")


def test_a_version_written_over_meanwhile_says_so(place):
    old = place.put(OLD)
    place.fail["upload_part_copy"] = (1, SampleError("PreconditionFailed"))
    code, _, err = place.restore(old)
    assert code == 1 and "was written over while it was copied" in err and "The file is as it was." in err
    assert not place.unfinished()


@pytest.mark.parametrize("method, at, says", [
    ("upload_part_copy", 2, "The file is as it was. No parts are left behind."),
    ("complete_multipart_upload", 1, "may or may not have been made; look with: tw-s3 versions")])
def test_ctrl_c_says_what_became_of_the_file(place, method, at, says):
    old = place.put(OLD)
    place.fail[method] = (at, KeyboardInterrupt())
    said = []
    with pytest.raises(KeyboardInterrupt):
        F.restore_file(place.files.client("s3", "us-east-1"), BUCKET, ACCOUNT, KEY, old, said.append)
    assert "The copy was stopped. " in said[-1] and says in said[-1]
    assert not place.unfinished()


@pytest.mark.skipif(not MOTO, reason="needs Moto (TW_S3_TEST_MOTO=1)")
@pytest.mark.parametrize("status, code, times, works", [
    (503, "SlowDown", 2, True), (500, "InternalError", 2, True), (200, "InternalError", 2, True),
    (503, "SlowDown", 99, False)])
def test_a_part_s3_was_too_busy_for_is_sent_again(place, monkeypatch, status, code, times, works):
    """Real requests: a part is safe to send twice. S3 can also say 200 and put the error in the answer."""
    from botocore.awsrequest import AWSResponse
    monkeypatch.setattr(F, "COPY_AT_ONCE", 1)
    old = place.put(OLD)
    left = [times]

    class Raw:
        def stream(self, **_):
            yield f"<Error><Code>{code}</Code><Message>made up</Message></Error>".encode()

    def busy(request, **_):
        if left[0]:
            left[0] -= 1
            return AWSResponse(request.url, status, {}, Raw())
    place.files.client("s3", "us-east-1").inner._client.meta.events.register_first("before-send.s3.UploadPartCopy", busy)
    got, _, err = place.restore(old)
    assert (got == 0) is works, err
    assert not place.unfinished()
    if works:
        assert left == [0] and place.body() == OLD
    else:
        assert "stopped at part 1 of 5" in err and place.versions() == [old]
