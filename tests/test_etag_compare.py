"""A file is called the same or different only when S3 keeps a SHA-256 that can be compared: an ETag of parts or of a KMS key is
no checksum, the SHA-256 of a file's parts is not the whole file's, and some files have none.

The parts are made a few bytes, so the files are too. Runs on the made-up files of sample mode, and on Moto in the extra
run (TW_S3_TEST_MOTO=1), where real boto3 requests are encoded and parsed. Offline either way.
"""

import hashlib
import io
import json
import shlex

import pytest

from tidewater_s3 import checksums as SUMS
from tidewater_s3 import class_moves as M
from tidewater_s3 import files as F
from tidewater_s3.sample import SampleError

from test_files import BUCKET as STUBBED
from test_files import access, head_bucket
from test_files import run as run_stub
from test_large_copy import BUCKET as COPIES
from test_large_copy import KEY as COPIED
from test_large_copy import MOTO, OLD
from test_large_copy import place as copies  # noqa: F401  (a bucket where a copy over 10 bytes goes in parts of 4)
from test_multipart_resume import BODY, BUCKET, KEY, place  # noqa: F401  (a bucket, a file of 18 bytes, parts of 4)
from test_s3_round_trip import backend  # noqa: F401  (the fixture: Moto, or no network)
from test_upload_checksums import PARTS, composite

MD5 = '"' + hashlib.md5(BODY).hexdigest() + '"'
KMS = '"0123456789abcdef0123456789abcdef"'                     # looks like an MD5 and is not the file's
ETAGS = [MD5, KMS, KMS[:-1] + '-5"', None]


def whole(data):
    return F.b64_sha256(hashlib.sha256(data).digest())


def bend(files, monkeypatch):
    """changes[method] = what to make of S3's answer: a function of it, or an error to raise."""
    changes, real = {}, files.client

    def client(service, region):
        made = real(service, region)

        class Bent:
            def __getattr__(self, name):
                fn = getattr(made, name)
                if name not in changes:
                    return fn

                def call(**kw):
                    if isinstance(changes[name], Exception):
                        raise changes[name]
                    return changes[name](dict(fn(**kw)))
                return call
        return Bent() if service == "s3" else made
    monkeypatch.setattr(files, "client", client)
    return changes


def without(answer, *names, **new):
    return {**{k: v for k, v in answer.items() if k not in names and k not in new}, **{k: v for k, v in new.items() if v}}


@pytest.fixture
def s3(place, monkeypatch):  # noqa: F811
    place.changes = bend(place.files, monkeypatch)
    return place


def in_parts(s3, *parts):
    """A file another program uploaded in these parts."""
    upload = s3.start(parts=parts, ChecksumAlgorithm="SHA256")
    s3.raw.complete_multipart_upload(Bucket=BUCKET, Key=KEY, UploadId=upload, MultipartUpload={"Parts": [
        {"PartNumber": p["PartNumber"], "ETag": p["ETag"], "ChecksumSHA256": p["ChecksumSHA256"]}
        for p in s3.raw.list_parts(Bucket=BUCKET, Key=KEY, UploadId=upload)["Parts"]]})


def get(s3, tmp_path, *flags):
    folder = tmp_path / "down"
    folder.mkdir(exist_ok=True)
    code, out, err = s3.run("get", *flags, BUCKET, KEY, str(folder / "x"))
    return code, out, err, {p.name: p.read_bytes() for p in folder.iterdir()}


# ------------------------------------------------------------------------------------------------------- downloads

@pytest.mark.parametrize("parts", [[BODY], [BODY[:4], BODY[4:8], BODY[8:12], BODY[12:16], BODY[16:]], [BODY[:9], BODY[9:]],
                                   [BODY[:5], BODY[5:7], BODY[7:]], [BODY[:3], BODY[3:9], BODY[9:]]],
                         ids=["one part", "even", "two halves", "uneven", "uneven, larger later"])
def test_a_file_in_parts_is_compared_part_by_part(s3, tmp_path, parts):
    in_parts(s3, *parts)
    code, out, err, there = get(s3, tmp_path)
    assert code == 0 and there == {"x": BODY}, err
    assert "the SHA-256 S3 keeps for its parts matches" in out
    code, out, _, _ = get(s3, tmp_path, "--json", "--overwrite")
    assert json.loads(out)["checked"] == "parts" and json.loads(out)["sha256"] == whole(BODY)


@pytest.mark.parametrize("parts", [[BODY], [BODY[:9], BODY[9:]], [BODY[:5], BODY[5:7], BODY[7:]]],
                         ids=["one part", "even", "uneven"])
def test_a_damaged_file_in_parts_is_refused_and_not_kept(s3, tmp_path, parts):
    """It was kept before, as "S3 checked each part on the way out"."""
    in_parts(s3, *parts)
    s3.changes["get_object"] = lambda a: {**a, "Body": io.BytesIO(BODY[:-1] + b"X")}
    code, out, err, there = get(s3, tmp_path)
    assert code == 1 and not out and "do not match the checksum S3 keeps" in err and there == {}


def test_the_parts_asked_about_are_those_of_the_version_that_came(s3, tmp_path):
    in_parts(s3, BODY[:9], BODY[9:])
    version = s3.raw.head_object(Bucket=BUCKET, Key=KEY)["VersionId"]
    s3.changes["get_object"] = lambda a: {**a, "ETag": KMS}
    s3.changes["head_object"] = lambda a: a
    assert get(s3, tmp_path)[0] == 0
    asked = [kw for kw in s3.last.named("head_object") if "PartNumber" in kw]
    assert asked and all((kw["VersionId"], kw["IfMatch"]) == (version, KMS) for kw in asked)


@pytest.mark.parametrize("change", [
    SampleError("AccessDenied"), SampleError("PreconditionFailed"),
    lambda a: without(a, "PartsCount"), lambda a: {**a, "PartsCount": 3},
    lambda a: {**a, "ContentLength": 5}], ids=["refused", "written over", "no count", "another count", "sizes that do not add up"])
def test_parts_that_cannot_be_told_are_neither_the_same_nor_different(s3, tmp_path, change):
    in_parts(s3, BODY[:9], BODY[9:])
    s3.changes["head_object"] = change
    code, out, err, there = get(s3, tmp_path)
    assert code == 0 and there == {"x": BODY}, err
    assert "length matches; the SHA-256 S3 keeps is of the file's parts, and S3 did not say how large they are" in out
    assert json.loads(get(s3, tmp_path, "--json", "--overwrite")[1])["checked"] == "length"


@pytest.mark.parametrize("said", [{"ChecksumType": "COMPOSITE"}, {"ChecksumType": None}],
                         ids=["type", "ETag"])
def test_a_checksum_of_parts_without_their_number_is_not_taken_for_the_whole_files(s3, tmp_path, said):
    in_parts(s3, BODY[:9], BODY[9:])
    s3.changes["get_object"] = lambda a: without(a, ChecksumSHA256=a["ChecksumSHA256"].partition("-")[0],
                                                 **{"ETag": a.get("ETag") or KMS[:-1] + '-2"', **said})
    code, out, err, there = get(s3, tmp_path)
    assert code == 0 and "for its parts matches" in out and there == {"x": BODY}, err


@pytest.mark.parametrize("etag", ETAGS)
def test_without_a_checksum_the_etag_decides_nothing(s3, tmp_path, etag):
    s3.raw.put_object(Bucket=BUCKET, Key=KEY, Body=BODY)
    s3.changes["get_object"] = lambda a: without(a, "ChecksumSHA256", "ChecksumCRC32", "ChecksumType", ETag=etag)
    code, out, err, there = get(s3, tmp_path)
    assert code == 0 and there == {"x": BODY}, err
    assert "length matches; S3 gave no checksum to compare" in out


@pytest.mark.parametrize("etag", ETAGS)
def test_with_the_whole_files_checksum_the_etag_changes_nothing(s3, tmp_path, etag):
    s3.raw.put_object(Bucket=BUCKET, Key=KEY, Body=BODY)
    s3.changes["get_object"] = lambda a: without(a, ChecksumSHA256=whole(BODY), ETag=etag)
    assert "SHA-256 matches the one S3 keeps" in get(s3, tmp_path)[1]
    s3.changes["get_object"] = lambda a: without(a, ChecksumSHA256=whole(b"other"), ChecksumType="FULL_OBJECT", ETag=etag)
    code, _, err, there = get(s3, tmp_path, "--overwrite")
    assert code == 1 and "do not match" in err and there == {"x": BODY}      # the file from before


@pytest.mark.parametrize("header, value", [("x-amz-checksum-sha256", whole(b"other")), ("x-amz-checksum-crc32", "AAAAAA==")])
def test_what_botocore_finds_damaged_by_itself_is_said_in_plain_words(tmp_path, header, value):
    """On a real sign-in botocore compares a whole file's checksum first, and its error had no words here."""
    import botocore.session
    from botocore.awsrequest import AWSResponse

    class Raw(io.BytesIO):
        def stream(self, amount=1024, **kw):
            while chunk := self.read(amount):
                yield chunk

    real = botocore.session.Session().create_client("s3", region_name="us-east-1", aws_access_key_id="made-up",
                                                    aws_secret_access_key="made-up")
    real.meta.events.register("before-send.s3.GetObject", lambda request, **kw: AWSResponse(
        request.url, 200, {"content-length": "7", header: value}, Raw(b"changed")))
    fa, stub, _ = access()
    head_bucket(stub)
    client = fa.client("s3", "us-east-1")
    client.get_object = real.get_object
    code, out, err = run_stub(["get", STUBBED, "a.csv", str(tmp_path / "a.csv")], fa)
    assert code == 1 and not out and "do not match the checksum S3 keeps" in err, err
    assert list(tmp_path.iterdir()) == []


# --------------------------------------------------------------------------------------------------------- uploads

@pytest.mark.parametrize("etag", ETAGS[:3])
@pytest.mark.parametrize("kept, checked", [
    (composite(*PARTS)[:-2], "parts"), (whole(BODY), "sha256"), (None, "arrival")],
    ids=["no number of parts", "whole file", "none"])
def test_an_upload_in_parts_is_not_called_different_for_how_s3_writes_it(s3, etag, kept, checked):
    s3.changes["complete_multipart_upload"] = lambda a: without(a, ChecksumSHA256=kept, ETag=etag)
    code, out, err = s3.put("--json")
    assert code == 0 and json.loads(out)["checked"] == checked and s3.body() == BODY, err


def test_parts_without_a_checksum_are_not_taken_for_the_files(s3):
    s3.start(parts=[BODY[:4], BODY[4:8]])
    s3.changes["list_parts"] = lambda a: {**a, "Parts": [without(p, "ChecksumSHA256") for p in a["Parts"]]}
    code, out, err = s3.put("--resume")
    assert code == 0 and "only when S3 keeps the SHA-256 of its first part" in err and s3.sent() == [1, 2, 3, 4, 5]
    assert s3.body() == BODY and len(s3.unfinished()) == 1


# ---------------------------------------------------------------------------------------------------------- copies

OTHER = composite(*[b"other"] * 5)


@pytest.fixture
def copied(copies, monkeypatch):  # noqa: F811
    copies.changes = bend(copies.files, monkeypatch)
    copies.old = copies.put(OLD, ChecksumAlgorithm="SHA256")       # boto3 would send a CRC32
    copies.put(b"newer")
    if MOTO:        # it leaves out the SHA-256 S3 gives for each part; any will do, as it does not look at it
        copies.changes["upload_part_copy"] = lambda a: {"CopyPartResult": {**a["CopyPartResult"], "ChecksumSHA256": whole(b"part")}}
    return copies


@pytest.mark.parametrize("etag", ETAGS[:3])
@pytest.mark.parametrize("kept", [lambda a: a.get("ChecksumSHA256"), lambda a: None, lambda a: whole(OLD), lambda a: OTHER[:-2]],
                         ids=["as it is", "none", "whole file", "unknown kind"])
def test_a_copy_is_not_called_different_for_another_etag_or_kind_of_checksum(copied, etag, kept):
    copied.changes["complete_multipart_upload"] = lambda a: without(a, ChecksumSHA256=kept(a), ETag=etag)
    code, _, err = copied.restore(copied.old)
    assert code == 0 and copied.body() == OLD, err


@pytest.mark.parametrize("sums, differs", [
    ([""] * 5, False), (["not base64"] * 5, False), (["YWJj"] * 5, False), ([whole(b"other")] * 4 + [""], False),
    ([whole(b"other")] * 5, False), ([whole(b"other")] * 4, True), ([whole(b"part")] * 5, True)])
def test_a_copy_is_called_different_only_by_whole_checksums_of_every_part(sums, differs):
    assert SUMS.differs_from_parts("SHA256", OTHER, sums) is differs


def test_a_restore_that_differs_is_said_and_its_command_puts_it_right(copied):
    copied.changes["complete_multipart_upload"] = lambda a: {**a, "ChecksumSHA256": OTHER}
    before = copied.versions()
    code, out, err = copied.restore(copied.old)
    assert code == 1 and not out and "The restore of" in err and "does not count as done" in err
    made = (set(copied.versions()) - set(before)).pop()
    assert f"do not use that copy (version {made})" in err and set(before) < set(copied.versions())      # nothing deleted
    copied.changes.clear()
    command = shlex.split(err.strip().split("again with: ")[1])
    assert command == ["tw-s3", "restore", COPIES, COPIED, copied.old]
    assert copied.restore(command[-1])[0] == 0 and copied.body() == OLD


def test_a_class_change_that_differs_is_said(copied):
    version = copied.put(OLD, ChecksumAlgorithm="SHA256")
    copied.changes["complete_multipart_upload"] = lambda a: {**a, "ChecksumSHA256": OTHER}
    client = copied.files.client("s3", "us-east-1")
    from datetime import datetime, timezone
    from tidewater_toolkit.testing import ACCOUNT
    doc = M.preview(client, COPIES, ACCOUNT, COPIED, "STANDARD_IA", "us-east-1", datetime.now(timezone.utc))
    with pytest.raises(F.FilesMismatch, match="The storage class change of .* does not count as done") as caught:
        M.change(client, COPIES, ACCOUNT, doc)
    assert str(caught.value).endswith(version)


@pytest.mark.parametrize("source, made, words", [
    ("", None, "took the place of the file"), ("null", "null", "took the place of the file"),
    ("null", "v2", "tw-s3 restore b k null"), ("v1", "null", "tw-s3 restore b k v1")])
def test_the_way_on_fits_what_is_left(source, made, words):
    with pytest.raises(F.FilesMismatch) as caught:
        F._refuse_wrong_copy("b", "k", source, made, "restore", "the SHA-256 it keeps is not that of the parts it copied")
    assert words in str(caught.value)
