"""Files with a checksum other than SHA-256, or none: shown, compared after a download, and kept and compared through every copy;
one that does not match is said in plain words.

Offline only, on the made-up files of the stand-in AWS (SampleFiles): no network, no Moto. Parts are made a few bytes.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import zlib
from datetime import datetime, timezone

import pytest
from botocore.exceptions import ClientError
from tidewater_toolkit.testing import ACCOUNT

from conftest import typed_in
from tidewater_s3 import checksums as SUMS
from tidewater_s3 import files as F
from tidewater_s3.cli import main
from tidewater_s3.sample import SampleError

BUCKET, KEY = "example-checksums", "data/a.bin"
NOW = datetime(2026, 12, 22, 12, tzinfo=timezone.utc)
BODY = b"0123456789abcdefgh"      # 18 bytes: in parts of 4, 4, 4, 4 and 2
WORKED_OUT = ["SHA256", "SHA512", "SHA1", "MD5", "CRC32", "CRC32C", "CRC64NVME"]
XX = ["XXHASH64", "XXHASH3", "XXHASH128"]
IN_PARTS = [a for a in WORKED_OUT if a != "CRC64NVME"]
KMS_KEY = "arn:aws:kms:us-east-1:" + ACCOUNT + ":key/made-up"


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


class Place:
    """The stand-in with one empty bucket. bend[method]: what to make of S3's answer. calls: what was asked."""

    def __init__(self):
        self.access = F.SampleFilesAccess(ACCOUNT, [BUCKET], NOW)
        self.raw, self.bend, self.calls = self.access.files, {}, []
        self.raw.files.clear()
        place = self

        class Watched:
            now = NOW

            def __getattr__(self, name):
                fn = getattr(place.raw, name)
                if not callable(fn):
                    return fn

                def call(*args, **kw):
                    place.calls.append((name, kw))
                    if name in place.bend:
                        return place.bend[name](lambda: fn(*args, **kw), kw)
                    return fn(*args, **kw)
                return call
        self.access.client = lambda service, region: Watched()

    def put(self, algorithm="SHA256", body=BODY, **kw):
        return self.raw.put_object(Bucket=BUCKET, Key=KEY, Body=body, ChecksumAlgorithm=algorithm, **kw)["VersionId"]

    def put_parts(self, algorithm, *parts, kind=None):
        up = self.raw.create_multipart_upload(Bucket=BUCKET, Key=KEY, ChecksumAlgorithm=algorithm,
                                              **({"ChecksumType": kind} if kind else {}))["UploadId"]
        done = [{"PartNumber": n, **self.raw.upload_part(UploadId=up, PartNumber=n, Body=p)} for n, p in enumerate(parts, 1)]
        return self.raw.complete_multipart_upload(Bucket=BUCKET, Key=KEY, UploadId=up, MultipartUpload={"Parts": done})["VersionId"]

    def newest(self):
        return self.raw.files[(BUCKET, KEY)][-1]

    def kept(self):
        return SUMS.kept(self.newest().sums())

    def asked(self, name):
        return [kw for n, kw in self.calls if n == name]

    def run(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        code = main(list(argv), out=out, err=err, inp=typed_in(""), files=self.access)
        return code, out.getvalue(), err.getvalue()

    def ok(self, *argv):
        code, out, err = self.run(argv[0], "--json", *argv[1:])
        assert code == 0, (argv, out, err)
        return json.loads(out)


@pytest.fixture
def place(monkeypatch):
    monkeypatch.setattr(F, "PART_MIN", 1)
    monkeypatch.setattr(F, "COPY_PART_SIZE", 4)
    return Place()


@pytest.fixture
def small_limit(monkeypatch):
    """A copy over 10 bytes goes in parts of 4."""
    monkeypatch.setattr(F, "COPY_MAX_BYTES", 10)


def halves(body=BODY):
    return body[:9], body[9:]


# ---------------------------------------------------------------------------------------------- the checksums themselves

@pytest.mark.parametrize("algorithm, value", [      # each algorithm's published check value, of "123456789"
    ("CRC32", "cbf43926"), ("CRC32C", "e3069283"), ("CRC64NVME", "ae8b14860a799888"),
    ("MD5", "25f9e794323b453885f5181f1b624d0b"), ("SHA1", "f7c3bc1d808e04732adf679965ccc34ca7ae3441")])
def test_each_checksum_is_the_published_one(algorithm, value):
    assert SUMS.digest(algorithm, b"123456789").hex() == value
    f = io.BytesIO(b"123456789rest")
    assert SUMS.read(algorithm, f, 9).hex() == value and f.read() == b"rest"


def test_a_checksum_of_parts_is_that_of_the_parts_own():
    crcs = b"".join(zlib.crc32(p).to_bytes(4, "big") for p in (b"abc", b"de"))
    assert SUMS.of_parts("CRC32", [SUMS.digest("CRC32", b"abc"), SUMS.digest("CRC32", b"de")]) == \
        b64(zlib.crc32(crcs).to_bytes(4, "big")) + "-2"


@pytest.mark.parametrize("answer, parts", [
    ({"ChecksumCRC32": "AAAAAA==", "ChecksumType": "FULL_OBJECT", "ETag": '"x-3"'}, False),
    ({"ChecksumCRC32": "AAAAAA==-3", "ETag": '"x-3"'}, True), ({"ChecksumSHA1": "AA==", "ChecksumType": "COMPOSITE"}, True),
    ({"ChecksumSHA1": "AA==", "ETag": '"x-3"'}, True), ({"ChecksumSHA1": "AA==", "ETag": '"x"'}, False),
    ({"ChecksumCRC64NVME": "AAAAAAAAAAA=", "ETag": '"x-3"'}, False)])
def test_whole_file_or_parts_is_read_from_the_answer(answer, parts):
    assert SUMS.kept(answer).parts is parts


# ---------------------------------------------------------------------------------------------------------------- shown

@pytest.mark.parametrize("algorithm", [*WORKED_OUT, *XX])
def test_files_shows_the_checksum_of_the_whole_file(place, algorithm):
    place.put(algorithm)
    [row] = place.ok("files", "--checksums", BUCKET, "data/")["files"]
    assert row["s3_checksum"] == {"algorithm": algorithm, "value": place.kept().value, "of": "whole"}
    assert place.asked("head_object") == [{"Bucket": BUCKET, "Key": KEY, "ExpectedBucketOwner": ACCOUNT, "ChecksumMode": "ENABLED"}]
    _, out, _ = place.run("files", "--checksums", BUCKET, "data/")
    assert f"{SUMS.NAMES[algorithm]} {place.kept().value} of the whole file" in out and "in other parts" not in out


def test_files_shows_a_checksum_of_parts_and_what_it_means(place):
    place.put_parts("CRC32", *halves())
    value = SUMS.of_parts("CRC32", [SUMS.digest("CRC32", p) for p in halves()])
    [row] = place.ok("files", "--checksums", BUCKET, "data/")["files"]
    assert row["s3_checksum"] == {"algorithm": "CRC32", "value": value, "of": "parts"} and value.endswith("-2")
    _, out, _ = place.run("files", "--checksums", BUCKET, "data/")
    assert f"CRC32 {value} of its parts" in out and "two that differ do not mean that the files do" in out


def test_each_version_has_its_own_and_a_delete_marker_none(place):
    for hour, write in enumerate((lambda: place.put(""), lambda: place.put("CRC32"),
                                  lambda: place.raw.delete_object(Bucket=BUCKET, Key=KEY))):
        place.raw.now = NOW.replace(hour=hour)
        write()
    [row] = place.ok("files", "--checksums", "--versions", BUCKET, "data/")["files"]
    assert [v["s3_checksum"] and v["s3_checksum"]["algorithm"] for v in row["versions"]] == [None, "CRC32", None]
    assert row["versions"][0]["s3_checksum"] is None                                                       # the delete marker
    assert row["versions"][2]["s3_checksum"] == {"algorithm": None, "value": None, "of": None}             # S3 keeps none
    _, out, _ = place.run("files", "--checksums", "--versions", BUCKET, "data/")
    assert out.count("no checksum in S3") == 1 and out.count("CRC32 ") == 1


def test_no_request_and_no_field_without_the_flag(place):
    place.put("CRC32")
    assert "s3_checksum" not in place.ok("files", BUCKET, "data/")["files"][0] and not place.asked("head_object")
    place.ok("files", "--metadata", BUCKET, "data/")
    assert "ChecksumMode" not in place.asked("head_object")[0]


def refusing(code):
    """S3 when the file's KMS key may not be used (403) or does not work (400): only the checksum needs it."""
    def head(real, kw):
        if kw.get("ChecksumMode"):
            raise ClientError({"Error": {"Code": code, "Message": "no reason given"}}, "HeadObject")
        return real()
    return head


@pytest.mark.parametrize("code", ["403", "400"])
def test_without_the_kms_key_only_the_checksum_is_missing(place, code):
    place.put("CRC32", ContentType="text/csv")
    place.bend["head_object"] = refusing(code)
    [row] = place.ok("files", "--checksums", "--metadata", BUCKET, "data/")["files"]
    assert row["s3_checksum"] is None and row["metadata"]["content_type"] == "text/csv"
    _, out, _ = place.run("files", "--checksums", BUCKET, "data/")
    assert "checksum not read (your sign-in may not read this file, its KMS key cannot be used" in out


def test_a_file_with_its_uploaders_key_says_why(place):
    place.put(SSECustomerAlgorithm="AES256")
    _, out, _ = place.run("files", "--checksums", BUCKET, "data/")
    assert "checksum not read (S3 describes the file only with its uploader's key)" in out and "SSE-C: S3 lists" in out


# ------------------------------------------------------------------------------------------------------------ downloads

@pytest.fixture(params=["one request", "byte ranges"])
def way(request, monkeypatch):
    monkeypatch.setattr(F, "GET_PART_SIZE", 5 if request.param == "byte ranges" else 1000)


def spoiled(real, kw):
    """S3's answer with its last byte damaged; its length and checksum as they were."""
    answer = real()
    data = answer["Body"].read()
    end = kw.get("Range", "").endswith(f"-{len(BODY) - 1}") or "Range" not in kw
    return {**answer, "Body": io.BytesIO(data[:-1] + b"X" if end else data)}


def get(place, tmp_path):
    doc = place.ok("get", "--overwrite", BUCKET, KEY, str(tmp_path / "x"))
    assert (tmp_path / "x").read_bytes() == BODY and doc["sha256"] == b64(hashlib.sha256(BODY).digest())
    return doc, place.run("get", "--overwrite", BUCKET, KEY, str(tmp_path / "x"))[1]


@pytest.mark.parametrize("algorithm", WORKED_OUT)
def test_a_download_is_compared_with_the_checksum_s3_has(place, way, tmp_path, algorithm):
    place.put(algorithm)
    doc, out = get(place, tmp_path)
    assert doc["checked"] == ("sha256" if algorithm == "SHA256" else "checksum")
    assert doc["s3_checksum"] == {"algorithm": algorithm, "value": place.kept().value, "of": "whole"}
    assert f"{SUMS.NAMES[algorithm]} matches the one S3 keeps" in out


@pytest.mark.parametrize("algorithm", WORKED_OUT)
def test_a_damaged_download_is_refused_and_not_kept(place, way, tmp_path, algorithm):
    """In byte ranges only SHA-256 was compared: a damaged file with another checksum was kept."""
    place.put(algorithm)
    place.bend["get_object"] = spoiled
    code, out, err = place.run("get", BUCKET, KEY, str(tmp_path / "x"))
    assert code == 1 and not out and "do not match the checksum S3 keeps" in err and list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("algorithm", IN_PARTS)
@pytest.mark.parametrize("parts", [halves(), (BODY[:5], BODY[5:7], BODY[7:])], ids=["even", "uneven"])
def test_a_file_in_parts_is_compared_part_by_part(place, way, tmp_path, algorithm, parts):
    place.put_parts(algorithm, *parts)
    doc, out = get(place, tmp_path)
    assert doc["checked"] == "parts" and doc["s3_checksum"]["of"] == "parts"
    assert f"the {SUMS.NAMES[algorithm]} S3 keeps for its parts matches" in out
    (tmp_path / "x").unlink()
    place.bend["get_object"] = spoiled
    code, _, err = place.run("get", BUCKET, KEY, str(tmp_path / "x"))
    assert code == 1 and "do not match the checksum S3 keeps" in err and list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("algorithm", SUMS.WHOLE_CRCS)
def test_a_file_in_parts_with_a_checksum_of_the_whole_file(place, way, tmp_path, algorithm):
    place.put_parts(algorithm, *halves(), kind="FULL_OBJECT")
    assert place.kept().value == b64(SUMS.digest(algorithm, BODY))
    assert get(place, tmp_path)[0]["checked"] == "checksum"


@pytest.mark.parametrize("algorithm, words", [("", "S3 gave no checksum to compare"),
                                              ("XXHASH3", "S3 keeps an XXHash3, which tw-s3 cannot work out")])
def test_what_cannot_be_compared_is_said(place, way, tmp_path, algorithm, words):
    place.put(algorithm)
    doc, out = get(place, tmp_path)
    assert doc["checked"] == "length" and "length matches; " + words in out


@pytest.mark.parametrize("algorithm", list(SUMS.SLOW))
def test_a_slow_checksum_is_not_worked_out_for_a_big_file(place, way, tmp_path, monkeypatch, algorithm):
    monkeypatch.setattr(SUMS, "SLOW_MAX", len(BODY) - 1)
    place.put(algorithm)
    doc, out = get(place, tmp_path)
    assert doc["checked"] == "length" and doc["s3_checksum"]["algorithm"] == algorithm
    assert f"S3 keeps a {algorithm}, which tw-s3 works out only for files up to" in out
    monkeypatch.setattr(SUMS, "SLOW_MAX", len(BODY))
    assert get(place, tmp_path)[0]["checked"] == "checksum"


def test_parts_of_unknown_size_are_said(place, way, tmp_path):
    place.put_parts("CRC32", *halves())
    place.bend["head_object"] = lambda real, kw: {k: v for k, v in real().items() if k != "PartsCount"}
    doc, out = get(place, tmp_path)
    assert doc["checked"] == "length" and "the CRC32 S3 keeps is of the file's parts, and S3 did not say how large" in out


@pytest.mark.parametrize("named", [True, False], ids=["this version's record", "an earlier version's"])
def test_a_download_carried_on_is_compared_too(place, tmp_path, monkeypatch, named):
    monkeypatch.setattr(F, "GET_PART_SIZE", 5)
    place.put("CRC32" if named else "SHA256")

    def cut(real, kw):
        if kw.get("Range", "").startswith("bytes=5-"):
            raise KeyboardInterrupt
        return real()
    place.bend["get_object"] = cut
    code, _, err = place.run("get", BUCKET, KEY, str(tmp_path / "x"))
    assert code == 1 and "were kept" in err
    if not named:
        [record] = (tmp_path / F.PARTIAL_DIR).glob("*.json")
        info = json.loads(record.read_text())
        del info["checksum_algorithm"]
        record.write_text(json.dumps(info))
    del place.bend["get_object"]
    doc = place.ok("get", BUCKET, KEY, str(tmp_path / "x"))
    assert doc["checked"] == ("checksum" if named else "sha256") and "Carried on" in doc["notes"][0]


# --------------------------------------------------------------------------------------------------------------- copies

def restore(place, version, *flags):
    return place.run("restore", *flags, BUCKET, KEY, version)


def move(place, *flags):
    return place.run("class", "--apply", *flags, BUCKET, KEY, "STANDARD_IA")


@pytest.mark.parametrize("algorithm", [*WORKED_OUT, *XX])
def test_a_copy_keeps_the_checksum(place, algorithm):
    old = place.put(algorithm)
    was = place.kept()
    place.put(body=b"newer")
    assert restore(place, old)[0] == 0 and place.kept() == was
    assert move(place)[0] == 0 and place.kept() == was and place.newest().storage_class == "STANDARD_IA"
    assert all("ChecksumAlgorithm" not in kw for kw in place.asked("copy_object"))       # S3 keeps it by itself


@pytest.mark.parametrize("algorithm, kind", [("CRC32", "FULL_OBJECT"), ("CRC32C", "FULL_OBJECT"), ("CRC64NVME", "FULL_OBJECT"),
                                             ("CRC32", "COMPOSITE"), ("SHA256", "COMPOSITE"), ("SHA1", "COMPOSITE"),
                                             ("XXHASH64", "COMPOSITE")])
def test_a_copy_in_parts_keeps_the_kind_of_checksum(place, small_limit, algorithm, kind):
    """It had a SHA-256 of its parts, whatever the file had."""
    old = place.put_parts(algorithm, *halves(), kind=kind)
    was = place.kept()
    place.put(body=b"newer")
    for made in (lambda: restore(place, old), lambda: move(place)):
        code, _, err = made()
        assert code == 0, err
        now = place.kept()
        assert (now.algorithm, now.parts) == (algorithm, kind == "COMPOSITE") and place.newest().body == BODY
        assert len(place.newest().part_sizes) == 5
        assert now.value == was.value if kind == "FULL_OBJECT" else now.value.endswith("-5")


def test_a_copy_in_parts_of_a_file_without_a_checksum_gets_a_sha_256(place, small_limit):
    old = place.put("")
    place.put(body=b"newer")
    assert restore(place, old)[0] == 0
    assert place.kept().algorithm == "SHA256" and place.kept().parts


def test_a_small_copy_of_a_file_in_parts_gets_one_of_the_whole_file_and_is_not_called_different(place):
    old = place.put_parts("CRC32", *halves())
    place.put(body=b"newer")
    assert restore(place, old)[0] == 0
    assert place.kept() == SUMS.Kept("CRC32", b64(SUMS.digest("CRC32", BODY)), False)


def wrong(field):
    def bend(real, kw):
        answer = real()
        holds = answer.get("CopyObjectResult", answer)
        holds[field] = "AAAAAA==" if "-" not in holds[field] else "AAAAAA==-5"
        return answer
    return bend


@pytest.mark.parametrize("what, words", [(restore, "The restore of"), (move, "The storage class change of")])
def test_a_copy_that_differs_is_said_with_the_way_back(place, what, words):
    old = place.put("CRC32")
    if what is restore:
        place.put(body=b"newer")
    place.bend["copy_object"] = wrong("ChecksumCRC32")
    code, out, err = what(place, *([old] if what is restore else []))
    assert code == 1 and not out and words in err and "does not count as done" in err
    assert "the CRC32 it keeps is not the one of the version it copied, so do not use that copy" in err
    assert f"tw-s3 restore {BUCKET} {KEY} {old}" in err


@pytest.mark.parametrize("kind, words", [("FULL_OBJECT", "the CRC32 it keeps is not the one of the version it copied"),
                                         ("COMPOSITE", "the CRC32 it keeps is not that of the parts it copied")])
def test_a_copy_in_parts_that_differs_is_said(place, small_limit, kind, words):
    old = place.put_parts("CRC32", *halves(), kind=kind)
    place.put(body=b"newer")
    place.bend["complete_multipart_upload"] = wrong("ChecksumCRC32")
    code, out, err = restore(place, old)
    assert code == 1 and not out and words in err and f"tw-s3 restore {BUCKET} {KEY} {old}" in err


@pytest.mark.parametrize("parts, differs", [(["AAAA"] * 5, False), ([], True)], ids=["in parts", "in one go"])
def test_a_sha_256_of_parts_that_does_not_say_so_is_not_called_different(parts, differs):
    source, made = SUMS.Kept("SHA256", "AAAA", False), SUMS.kept({"ChecksumSHA256": "BBBB", "ETag": '"x"'})
    assert bool(SUMS.copy_differs(source, made, parts)) is differs


def test_a_folder_brought_back_names_the_file_whose_copy_differs(place, tmp_path):
    place.put("CRC32")
    code, out, err = place.run("rm", "--json", "--folder", "--confirm", "data/", BUCKET, "data/")
    assert code == 0, err
    place.bend["copy_object"] = wrong("ChecksumCRC32")
    code, out, _ = place.run("restore", "--json", BUCKET, "--deleted", json.loads(out)["undo_note"])
    [failed] = json.loads(out)["failed"]
    assert code == 1 and failed["key"] == KEY and "is not the one of the version it copied" in failed["reason"]


def test_a_kms_key_that_is_off_is_named_and_not_taken_for_a_wrong_id(place):
    """HeadObject with the checksum is refused without a reason then, as for a mistyped ID."""
    old = place.put("CRC32")
    place.put(body=b"newer")
    place.raw.encryption[BUCKET] = {"algorithm": "aws:kms", "kms_key": KMS_KEY}
    place.raw.key_states[KMS_KEY] = {"KeyState": "Disabled"}
    for made in (lambda: restore(place, old), lambda: move(place)):
        code, out, err = made()
        assert code == 1 and not out and "disabled" in err and "mistyped" not in err and "SSE-C" not in err, err


def test_a_copy_goes_on_when_the_checksum_may_not_be_read(place):
    old = place.put("CRC32")
    place.put(body=b"newer")
    place.bend["head_object"] = refusing("403")
    assert restore(place, old)[0] == 0 and place.kept().algorithm == "CRC32"


# -------------------------------------------------------------------------------------------------------------- uploads

def test_an_upload_over_a_file_with_another_checksum_has_a_sha_256(place, tmp_path):
    place.put("CRC32")
    (tmp_path / "a.bin").write_bytes(b"new bytes")
    doc = place.ok("put", BUCKET, str(tmp_path / "a.bin"), KEY)
    [row] = place.ok("files", "--checksums", BUCKET, "data/")["files"]
    assert doc["checked"] == "sha256" and row["s3_checksum"] == {"algorithm": "SHA256", "value": doc["sha256"], "of": "whole"}


# ------------------------------------------------------------------------------------------- the stand-in refuses as S3 does

def test_the_stand_in_refuses_bytes_that_do_not_fit_their_checksum(place):
    good = b64(SUMS.digest("CRC32", BODY))
    place.raw.put_object(Bucket=BUCKET, Key=KEY, Body=BODY, ChecksumCRC32=good)
    with pytest.raises(SampleError) as refused:
        place.raw.put_object(Bucket=BUCKET, Key=KEY, Body=BODY + b"!", ChecksumCRC32=good)
    assert refused.value.response["Error"]["Code"] == "BadDigest" and place.kept() == SUMS.Kept("CRC32", good, False)
    up = place.raw.create_multipart_upload(Bucket=BUCKET, Key=KEY, ChecksumAlgorithm="CRC32")["UploadId"]
    with pytest.raises(SampleError):
        place.raw.upload_part(UploadId=up, PartNumber=1, Body=BODY + b"!", ChecksumCRC32=good)


@pytest.mark.parametrize("algorithm, kind", [("SHA256", "FULL_OBJECT"), ("MD5", "FULL_OBJECT"), ("CRC64NVME", "COMPOSITE")])
def test_the_stand_in_refuses_kinds_s3_does_not_have(place, algorithm, kind):
    with pytest.raises(SampleError) as refused:
        place.raw.create_multipart_upload(Bucket=BUCKET, Key=KEY, ChecksumAlgorithm=algorithm, ChecksumType=kind)
    assert refused.value.response["Error"]["Code"] == "InvalidRequest"
