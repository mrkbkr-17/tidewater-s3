"""Empty files and files near S3's size limits: 0 bytes, 5 GB (one PutObject, one CopyObject), 5 TB (S3's largest file
before December 2025, no limit now) and 48.8 TB (10,000 parts of 5 GB, S3's largest file now; S3 calls it 50 TB).

They list, size, copy (restore), move (class) and plan as S3 has them, and a plan says when a copy must go in parts.
Offline only, on the stand-in AWS (`SampleFiles`), which now keeps S3's own size limits and holds made-up files of any
size without their bytes (`_Sparse`): no network, no Moto.
"""

from __future__ import annotations

import io
import json
import os
from datetime import datetime, timedelta, timezone

import pytest
from tidewater_toolkit.testing import ACCOUNT

from conftest import typed_in
from tidewater_s3 import files as F
from tidewater_s3.cli import main
from tidewater_s3.sample import SampleError

BUCKET = "example-sizes"
NOW = datetime(2026, 12, 21, 12, tzinfo=timezone.utc)
MB, GB, TB = 1024 ** 2, 1024 ** 3, 1024 ** 4
FIVE_GB, FIVE_TB = 5 * GB, 5 * TB
LARGEST = 10_000 * FIVE_GB      # 53,687,091,200,000 bytes: 48.8 TB


def made():
    access = F.SampleFilesAccess(ACCOUNT, [BUCKET], NOW)
    raw = access.client("s3", "us-east-1")
    raw.files.clear()
    return access, raw


def sized(raw, key: str, size: int, *versions_before: int) -> list[str]:
    """A made-up file of size bytes (zeros, never held in memory), after older versions of the given sizes."""
    ids = []
    for n, length in enumerate((*versions_before, size)):
        v = F._SampleVersion(f"v{n}-{key}", F._Sparse(length), NOW - timedelta(days=40 - n))
        raw.files.setdefault((BUCKET, key), []).append(v)
        ids.append(v.version_id)
    return ids


def run(access, *argv):
    out, err = io.StringIO(), io.StringIO()
    code = main(list(argv), out=out, err=err, inp=typed_in(""), files=access)
    return code, out.getvalue(), err.getvalue()


def ok(access, *argv):
    code, out, err = run(access, argv[0], "--json", *argv[1:])
    assert code == 0, (argv, out, err)
    return json.loads(out)


class Counted:
    """Counts the stand-in's copy calls, so a test can say which way a copy went."""

    def __init__(self, raw):
        self.raw, self.calls = raw, []
        for name in ("copy_object", "upload_part_copy", "create_multipart_upload", "put_object", "upload_part"):
            real = getattr(raw, name)
            setattr(raw, name, self._count(name, real))

    def _count(self, name, real):
        def call(*a, **kw):
            self.calls.append((name, kw.get("CopySourceRange")))
            return real(*a, **kw)
        return call

    def names(self, name):
        return [c for c in self.calls if c[0] == name]


# ------------------------------------------------------------------------------------------------ sizes in words

@pytest.mark.parametrize("n, words", [
    (0, "0 bytes"), (1, "1 byte"), (1023, "1023 bytes"), (1024, "1.0 KB"), (FIVE_GB - 1, "5.0 GB"), (FIVE_GB, "5.0 GB"),
    (TB - 1, "1024.0 GB"), (TB, "1.0 TB"), (FIVE_TB, "5.0 TB"), (FIVE_TB + 1, "5.0 TB"), (None, "-")])
def test_sizes_read_in_the_largest_unit_up_to_tb(n, words):
    assert F.size_words(n) == words


def test_the_limits_are_s3s_own():
    assert (F.PUT_MAX_BYTES, F.COPY_MAX_BYTES, F.OBJECT_MAX_BYTES) == (5_368_709_120, 5_368_709_120, 53_687_091_200_000)
    assert F.OBJECT_MAX_BYTES == F.MAX_PARTS * F.PART_MAX == LARGEST
    s = F.SampleFiles
    assert (s.PUT_LIMIT, s.COPY_LIMIT, s.PART_FLOOR, s.PART_CEILING, s.PART_COUNT, s.OBJECT_LIMIT) == (
        F.PUT_MAX_BYTES, F.COPY_MAX_BYTES, F.PART_MIN, F.PART_MAX, F.MAX_PARTS, F.OBJECT_MAX_BYTES)


@pytest.mark.parametrize("size, parts", [
    (0, 1), (1, 1), (FIVE_GB - 1, 1), (FIVE_GB, 1), (FIVE_GB + 1, 21), (20 * 256 * MB, 1), (6 * GB, 24),
    (10_000 * 256 * MB, 10_000), (10_000 * 256 * MB + 1, 10_000), (FIVE_TB, 10_000), (FIVE_TB + 1, 10_000),
    (LARGEST - 1, 10_000), (LARGEST, 10_000)])
def test_how_many_parts_a_copy_inside_s3_takes(size, parts):
    assert F.copy_parts(size) == parts
    if parts > 1:
        step = F.copy_step(size)
        assert F.PART_MIN <= step <= F.PART_MAX and -(-size // step) == parts <= F.MAX_PARTS


# ------------------------------------------------------------------------------------------------ the stand-in

def test_the_stand_in_refuses_what_s3_refuses():
    _, raw = made()
    sized(raw, "big.bin", FIVE_GB + 1)
    with pytest.raises(SampleError) as e:
        raw.copy_object(Bucket=BUCKET, Key="big.bin", CopySource={"Bucket": BUCKET, "Key": "big.bin"})
    assert e.value.response["Error"]["Code"] == "InvalidRequest"
    with pytest.raises(SampleError) as e:
        raw.put_object(Bucket=BUCKET, Key="x", Body=F._Sparse(FIVE_GB + 1))
    assert e.value.response["Error"]["Code"] == "EntityTooLarge"
    up = raw.create_multipart_upload(Bucket=BUCKET, Key="x")["UploadId"]
    for number in (0, 10_001, True):
        with pytest.raises(SampleError) as e:
            raw.upload_part(Bucket=BUCKET, Key="x", UploadId=up, PartNumber=number, Body=b"a")
        assert e.value.response["Error"]["Code"] == "InvalidArgument"
    with pytest.raises(SampleError) as e:
        raw.upload_part(Bucket=BUCKET, Key="x", UploadId=up, PartNumber=1, Body=F._Sparse(FIVE_GB + 1))
    assert e.value.response["Error"]["Code"] == "EntityTooLarge"
    with pytest.raises(SampleError) as e:
        raw.upload_part_copy(Bucket=BUCKET, Key="x", UploadId=up, PartNumber=1, CopySource={"Bucket": BUCKET, "Key": "big.bin"},
                             CopySourceRange=f"bytes=0-{FIVE_GB}")
    assert e.value.response["Error"]["Code"] == "InvalidArgument"
    raw.upload_part(Bucket=BUCKET, Key="x", UploadId=up, PartNumber=1, Body=b"small")
    raw.upload_part(Bucket=BUCKET, Key="x", UploadId=up, PartNumber=2, Body=b"last")
    parts = {"Parts": [{"PartNumber": 1, "ETag": '"e1"'}, {"PartNumber": 2, "ETag": '"e2"'}]}
    with pytest.raises(SampleError) as e:
        raw.complete_multipart_upload(Bucket=BUCKET, Key="x", UploadId=up, MultipartUpload=parts)
    assert e.value.response["Error"]["Code"] == "EntityTooSmall"


def test_the_stand_in_takes_a_file_over_the_old_5_tb_limit_put_together_from_parts():
    _, raw = made()
    up = raw.create_multipart_upload(Bucket=BUCKET, Key="x")["UploadId"]
    raw.upload_part(Bucket=BUCKET, Key="x", UploadId=up, PartNumber=1, Body=F._Sparse(FIVE_GB))
    raw._started[up]["bodies"].update({n: F._Sparse(FIVE_GB) for n in range(2, 1025)})
    raw._started[up]["bodies"][1025] = F._Sparse(1)
    raw.complete_multipart_upload(Bucket=BUCKET, Key="x", UploadId=up,
                                  MultipartUpload={"Parts": [{"PartNumber": n} for n in range(1, 1026)]})
    assert raw.head_object(Bucket=BUCKET, Key="x")["ContentLength"] == FIVE_TB + 1


def test_the_stand_in_refuses_a_file_over_the_largest():
    _, raw = made()
    limit = F.SampleFiles.OBJECT_LIMIT
    up = raw.create_multipart_upload(Bucket=BUCKET, Key="x")["UploadId"]
    raw._started[up]["bodies"].update({n: F._Sparse(FIVE_GB) for n in range(1, 10_001)})
    raw.OBJECT_LIMIT = limit - 1         # one byte under 10,000 parts of 5 GB: the parts are one too many
    with pytest.raises(SampleError) as e:
        raw.complete_multipart_upload(Bucket=BUCKET, Key="x", UploadId=up,
                                      MultipartUpload={"Parts": [{"PartNumber": n} for n in range(1, 10_001)]})
    assert e.value.response["Error"]["Code"] == "EntityTooLarge"
    raw.OBJECT_LIMIT = limit
    raw.complete_multipart_upload(Bucket=BUCKET, Key="x", UploadId=up,
                                  MultipartUpload={"Parts": [{"PartNumber": n} for n in range(1, 10_001)]})
    assert raw.head_object(Bucket=BUCKET, Key="x")["ContentLength"] == LARGEST


# ------------------------------------------------------------------------------------------------ zero bytes

def test_an_empty_file_uploads_in_one_put_and_lists_as_0_bytes(tmp_path):
    access, raw = made()
    counted = Counted(raw)
    empty = tmp_path / "empty.txt"
    empty.write_bytes(b"")
    doc = ok(access, "put", BUCKET, str(empty), "notes/empty.txt")
    assert (doc["bytes"], doc["parts"], doc["checked"]) == (0, 1, "sha256")
    assert [c[0] for c in counted.calls] == ["put_object"]
    [file] = ok(access, "files", BUCKET, "notes/")["files"]
    assert (file["size"], file["kind"]) == (0, "file")
    code, out, _ = run(access, "files", BUCKET, "notes/")
    assert code == 0 and "0 bytes" in out


def test_an_empty_file_with_a_part_size_still_goes_in_one_put(tmp_path):
    access, raw = made()
    counted = Counted(raw)
    empty = tmp_path / "empty.bin"
    empty.write_bytes(b"")
    doc = ok(access, "put", "--part-size", "5", BUCKET, str(empty))
    assert (doc["bytes"], doc["parts"]) == (0, 1)
    assert not counted.names("upload_part") and len(counted.names("put_object")) == 1


def test_an_empty_file_downloads_as_an_empty_file(tmp_path):
    access, raw = made()
    raw.put_object(Bucket=BUCKET, Key="empty.txt", Body=b"")
    dest = tmp_path / "got.txt"
    doc = ok(access, "get", BUCKET, "empty.txt", str(dest))
    assert (doc["bytes"], doc["checked"]) == (0, "sha256") and dest.read_bytes() == b""
    assert not (tmp_path / F.PARTIAL_DIR).exists()


def test_an_empty_version_is_restored_with_one_copy_and_stays_empty():
    access, raw = made()
    old = raw.put_object(Bucket=BUCKET, Key="a.txt", Body=b"")["VersionId"]
    raw.put_object(Bucket=BUCKET, Key="a.txt", Body=b"written later")
    counted = Counted(raw)
    doc = ok(access, "restore", BUCKET, "a.txt", old)
    assert (doc["bytes"], doc["parts"]) == (0, 1)
    assert len(counted.names("copy_object")) == 1 and not counted.names("upload_part_copy")
    assert raw.head_object(Bucket=BUCKET, Key="a.txt")["ContentLength"] == 0
    [file] = ok(access, "files", BUCKET, "", "--versions")["files"]
    assert sorted(v["size"] for v in file["versions"]) == [0, 0, 13] and not file["deleted"]


def test_an_empty_file_is_moved_with_one_copy_and_charged_as_128_kb():
    access, raw = made()
    raw.put_object(Bucket=BUCKET, Key="a.txt", Body=b"")
    plan = ok(access, "class", BUCKET, "a.txt", "STANDARD_IA")
    assert (plan["status"], plan["bytes"], plan["parts"]) == ("planned", 0, 1)
    assert any("as 128 KB" in n for n in plan["notes"]) and not any("parts of" in n for n in plan["notes"])
    counted = Counted(raw)
    doc = ok(access, "class", BUCKET, "a.txt", "STANDARD_IA", "--apply")
    assert (doc["status"], doc["parts"]) == ("changed", 1)
    assert len(counted.names("copy_object")) == 1 and not counted.names("upload_part_copy")
    head = raw.head_object(Bucket=BUCKET, Key="a.txt")
    assert (head["ContentLength"], head["StorageClass"]) == (0, "STANDARD_IA")


def test_an_empty_file_deleted_lists_a_0_byte_version_and_a_marker():
    access, raw = made()
    raw.put_object(Bucket=BUCKET, Key="a.txt", Body=b"")
    ok(access, "rm", BUCKET, "a.txt", "--confirm", "a.txt")
    [file] = ok(access, "files", BUCKET, "", "--versions")["files"]
    assert file["deleted"] and [(v["deleted"], v["size"]) for v in file["versions"]] == [(True, None), (False, 0)]


# ------------------------------------------------------------------------------------------------ near 5 GB

def test_a_move_plan_at_exactly_5_gb_is_one_copy_and_says_nothing_of_parts():
    access, raw = made()
    sized(raw, "big.bin", FIVE_GB)
    plan = ok(access, "class", BUCKET, "big.bin", "GLACIER_IR")
    assert (plan["bytes"], plan["parts"]) == (FIVE_GB, 1)
    assert not any("parts of" in n for n in plan["notes"])


def test_a_move_plan_one_byte_over_5_gb_says_it_goes_in_parts_with_the_exact_bytes():
    access, raw = made()
    sized(raw, "big.bin", FIVE_GB + 1)
    plan = ok(access, "class", BUCKET, "big.bin", "GLACIER_IR")
    assert (plan["bytes"], plan["parts"]) == (FIVE_GB + 1, 21)
    [note] = [n for n in plan["notes"] if "parts of" in n]
    assert "5,368,709,121 bytes" in note and "5,368,709,120 bytes" in note and "21 parts of 256.0 MB" in note
    assert "8 at a time" in note and "at most 10,000" in note and "the file stays as it was" in note
    code, out, _ = run(access, "class", BUCKET, "big.bin", "GLACIER_IR")
    assert code == 0 and "copied inside S3 in 21 parts" in out and "Nothing was changed." in out
    assert raw.files[(BUCKET, "big.bin")][-1].storage_class == "STANDARD"     # a plan changes nothing


def test_a_move_at_exactly_5_gb_is_one_copy_object():
    access, raw = made()
    sized(raw, "big.bin", FIVE_GB)
    counted = Counted(raw)
    doc = ok(access, "class", BUCKET, "big.bin", "STANDARD_IA", "--apply")
    assert (doc["status"], doc["parts"]) == ("changed", 1)
    assert len(counted.names("copy_object")) == 1 and not counted.names("upload_part_copy")
    head = raw.head_object(Bucket=BUCKET, Key="big.bin")
    assert (head["ContentLength"], head["StorageClass"]) == (FIVE_GB, "STANDARD_IA")


def test_a_move_one_byte_over_5_gb_goes_in_parts_with_a_last_part_of_one_byte():
    access, raw = made()
    sized(raw, "big.bin", FIVE_GB + 1)
    counted = Counted(raw)
    code, out, err = run(access, "class", BUCKET, "big.bin", "STANDARD_IA", "--apply")
    assert code == 0, err
    assert not counted.names("copy_object")
    ranges = sorted((c[1] for c in counted.names("upload_part_copy")), key=lambda r: int(r[6:].split("-")[0]))
    assert len(ranges) == 21 and ranges[0] == f"bytes=0-{256 * MB - 1}" and ranges[-1] == f"bytes={FIVE_GB}-{FIVE_GB}"
    made_version = raw.files[(BUCKET, "big.bin")][-1]
    assert made_version.part_sizes == (256 * MB,) * 20 + (1,)
    assert (len(made_version.body), made_version.storage_class) == (FIVE_GB + 1, "STANDARD_IA")
    assert "Copying 5.0 GB inside S3 in 21 parts" in err and "Moved big.bin (5.0 GB)" in out


@pytest.mark.parametrize("size, parts, way", [(FIVE_GB, 1, "copy_object"), (FIVE_GB + 1, 21, "upload_part_copy")])
def test_a_restore_either_side_of_5_gb_says_how_many_parts(size, parts, way):
    access, raw = made()
    old, _ = sized(raw, "big.bin", 7, size)      # the older version is the big one: bring it back
    counted = Counted(raw)
    doc = ok(access, "restore", BUCKET, "big.bin", old)
    assert (doc["bytes"], doc["parts"]) == (size, parts)
    assert len(counted.names(way)) == parts
    assert raw.head_object(Bucket=BUCKET, Key="big.bin")["ContentLength"] == size


def test_an_upload_of_exactly_5_gb_is_planned_in_parts_never_one_put():
    step = F._part_size("x", FIVE_GB, None)
    assert step == F.PART_SIZE and FIVE_GB // step == 320
    assert F._part_size("x", FIVE_GB + 1, 5120) == FIVE_GB      # parts of 5 GB: one full part and one of a byte


# ------------------------------------------------------------------------------------------------ near 5 TB

def test_a_5_tb_file_lists_and_counts_in_tb():
    access, raw = made()
    sized(raw, "huge/at-limit.bin", FIVE_TB)
    sized(raw, "huge/just-under.bin", FIVE_TB - 1)
    doc = ok(access, "files", BUCKET, "huge/")
    assert sorted(f["size"] for f in doc["files"]) == [FIVE_TB - 1, FIVE_TB]
    code, out, _ = run(access, "files", BUCKET, "huge/")
    assert code == 0 and out.count("5.0 TB") == 2 and "5120.0 GB" not in out


def test_a_move_plan_of_a_5_tb_file_says_10000_parts():
    access, raw = made()
    sized(raw, "huge.bin", FIVE_TB)
    plan = ok(access, "class", BUCKET, "huge.bin", "DEEP_ARCHIVE")
    assert (plan["bytes"], plan["parts"]) == (FIVE_TB, 10_000)
    [note] = [n for n in plan["notes"] if "parts of" in n]
    assert "At 5.0 TB (5,497,558,138,880 bytes)" in note and "10,000 parts of 524.3 MB" in note


def test_a_5_tb_file_is_moved_in_10000_parts_none_over_5_gb():
    access, raw = made()
    sized(raw, "huge.bin", FIVE_TB)
    counted = Counted(raw)
    doc = ok(access, "class", BUCKET, "huge.bin", "STANDARD_IA", "--apply")
    assert (doc["status"], doc["parts"], doc["bytes"]) == ("changed", 10_000, FIVE_TB)
    assert not counted.names("copy_object") and len(counted.names("upload_part_copy")) == 10_000
    made_version = raw.files[(BUCKET, "huge.bin")][-1]
    assert len(made_version.part_sizes) == 10_000 and sum(made_version.part_sizes) == FIVE_TB
    assert max(made_version.part_sizes) <= F.PART_MAX and min(made_version.part_sizes[:-1]) >= F.PART_MIN


def test_a_restore_of_a_5_tb_version_goes_in_10000_parts():
    access, raw = made()
    old, _ = sized(raw, "huge.bin", 1, FIVE_TB)
    doc = ok(access, "restore", BUCKET, "huge.bin", old)
    assert (doc["bytes"], doc["parts"]) == (FIVE_TB, 10_000)
    assert raw.head_object(Bucket=BUCKET, Key="huge.bin")["ContentLength"] == FIVE_TB


def _pretend_size(monkeypatch, size):
    real = F.Path.stat

    def stat(self, **kw):
        found = real(self, **kw)
        return os.stat_result((*found[:6], size, *found[7:10])) if self.name == "huge.bin" else found
    monkeypatch.setattr(F.Path, "stat", stat)


def test_an_upload_one_byte_over_the_largest_is_refused_before_anything_is_sent(tmp_path, monkeypatch):
    access, raw = made()
    counted = Counted(raw)
    source = tmp_path / "huge.bin"
    source.write_bytes(b"")
    _pretend_size(monkeypatch, LARGEST + 1)
    code, out, err = run(access, "put", BUCKET, str(source))
    assert code == 1 and not counted.calls
    assert "S3 takes files up to 48.8 TB (10,000 parts of 5 GB), 53,687,091,200,000 bytes" in err
    assert "(1 byte too many)" in err
    assert "Nothing was sent" in err


@pytest.mark.parametrize("size", [FIVE_TB, FIVE_TB + 1, LARGEST - 1, LARGEST])
def test_an_upload_over_the_old_5_tb_limit_up_to_the_largest_is_planned_in_10000_parts_or_fewer(size):
    step = F._part_size("huge.bin", size, None)
    assert F.PART_MIN <= step <= F.PART_MAX and -(-size // step) <= F.MAX_PARTS


@pytest.mark.parametrize("flags", [[], ["--part-size", "5120"], ["--part-size", "550"]])
def test_an_upload_of_exactly_5_tb_is_taken_in_10000_parts_or_fewer_with_any_part_size_that_fits(flags):
    size_mb = int(flags[1]) if flags else None
    step = F._part_size("huge.bin", FIVE_TB, size_mb)
    assert F.PART_MIN <= step <= F.PART_MAX and -(-FIVE_TB // step) <= F.MAX_PARTS


def test_an_upload_of_5_tb_in_parts_too_small_says_the_smallest_that_fits():
    with pytest.raises(F.FilesRefused) as e:
        F._part_size("huge.bin", FIVE_TB, 524)
    assert "--part-size 525 or more" in str(e.value)


def test_a_move_plan_of_the_largest_file_says_10000_parts_of_5_gb():
    access, raw = made()
    sized(raw, "largest.bin", LARGEST)
    plan = ok(access, "class", BUCKET, "largest.bin", "STANDARD_IA")
    assert (plan["bytes"], plan["parts"]) == (LARGEST, 10_000)
    [note] = [n for n in plan["notes"] if "parts of" in n]
    assert "At 48.8 TB (53,687,091,200,000 bytes)" in note and "10,000 parts of 5.0 GB" in note


def test_the_largest_file_is_moved_in_10000_parts_of_exactly_5_gb():
    access, raw = made()
    sized(raw, "largest.bin", LARGEST)
    doc = ok(access, "class", BUCKET, "largest.bin", "STANDARD_IA", "--apply")
    assert (doc["status"], doc["parts"]) == ("changed", 10_000)
    assert raw.files[(BUCKET, "largest.bin")][-1].part_sizes == (FIVE_GB,) * 10_000
