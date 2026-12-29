"""Big downloads come in byte ranges and a cut one goes on from where it stopped; a file that changes between parts
is not mixed and is said plainly.

Runs on the made-up files of the stand-in AWS (`SampleFiles`), and on Moto in the extra run (TW_S3_TEST_MOTO=1), where
real boto3 requests (Range, IfMatch, ChecksumMode) are encoded and parsed. Offline either way. With GET_PART_SIZE made
4 bytes, the files are 18 bytes (parts of 4, 4, 4, 4 and 2).
"""

from __future__ import annotations

import hashlib
import io
import json
import os
from datetime import datetime, timezone

import pytest
from botocore.exceptions import EndpointConnectionError, ReadTimeoutError
from tidewater_toolkit.testing import ACCOUNT

import schema_check as SC
from tidewater_s3 import cli
from tidewater_s3 import files as F
from tidewater_s3.sample import SampleError
from tidewater_s3.settings import Settings

from test_s3_round_trip import backend  # noqa: F401  (the fixture: Moto, or no network)

BUCKET, KEY = "example-range-downloads", "big files/a+b é.bin"
BODY = b"0123456789abcdefgh"      # 18 bytes: ranges 0-3, 4-7, 8-11, 12-15, 16-17
NEW = b"ABCDEFGHIJKLMNOPQR"       # same length, another file
OTHER = b"new shorter file"       # 16 bytes
NO_LINE = EndpointConnectionError(endpoint_url="https://made-up.example.com")
TIMEOUT = ReadTimeoutError(endpoint_url="https://made-up.example.com")
MOTO = os.environ.get("TW_S3_TEST_MOTO") == "1"


def whole(data):
    return F.b64_sha256(hashlib.sha256(data).digest())


class CutBody(io.BytesIO):
    """S3's body for one range, cut after `after` bytes read: the next read raises `error`."""

    def __init__(self, data: bytes, after: int, error: BaseException | None = None) -> None:
        super().__init__(data)
        self.after, self.error, self.sent = after, error, 0

    def read(self, n: int = -1) -> bytes:
        if self.sent >= self.after:
            raise self.error or EOFError("connection closed")
        take = self.after - self.sent if n is None or n < 0 else min(self.after - self.sent, n)
        chunk = super().read(take)
        self.sent += len(chunk)
        return chunk


class Place:
    """A bucket on the stand-in AWS, with get_object calls recorded and a hook to bend its answers."""

    def __init__(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setattr(F, "GET_PART_SIZE", 4)
        monkeypatch.setattr(F, "GET_RETRIES", 3)
        self.tmp = tmp_path
        if MOTO:        # inside the backend fixture's mock_aws
            import boto3
            monkeypatch.setattr("moto.s3.models.S3_UPLOAD_PART_MIN_SIZE", 1)
            self.raw = boto3.client("s3", region_name="us-east-1")
            self.raw.create_bucket(Bucket=BUCKET)
            self.raw.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
            self.files = F.FilesAccess(None, Settings())
        else:
            self.files = F.SampleFilesAccess(ACCOUNT, [BUCKET], datetime.now(timezone.utc))
            self.raw = self.files.files
        self.calls: list[dict] = []
        self.hook = None
        real = self.files.client
        place = self

        def client(service, region):
            made = real(service, region)
            if service != "s3":
                return made

            class Watched:
                def __getattr__(self_, name):
                    fn = getattr(made, name)
                    if name != "get_object":
                        return fn

                    def call(**kw):
                        place.calls.append(dict(kw))
                        answer = fn(**kw)
                        return place.hook(kw, answer, len(place.calls)) if place.hook else answer
                    return call
            return Watched()
        self.files.client = client

    def put(self, body: bytes = BODY, key: str = KEY) -> str:
        extra = {"ChecksumAlgorithm": "SHA256"} if MOTO else {}     # the stand-in keeps a SHA-256 by itself
        return self.raw.put_object(Bucket=BUCKET, Key=key, Body=body, **extra)["VersionId"]

    def ranges(self) -> list[str]:
        return [c["Range"] for c in self.calls if "Range" in c]

    def get(self, *flags, dest_name: str = "out.bin", as_json: bool = False):
        dest = self.tmp / dest_name
        argv = ["get", BUCKET, KEY, str(dest), *flags]
        if as_json:
            argv.append("--json")
        out, err = io.StringIO(), io.StringIO()
        code = cli.main(argv, out=out, err=err, inp=io.StringIO(), files=self.files)
        return code, out.getvalue(), err.getvalue(), dest

    def partial_dir(self):
        return self.tmp / F.PARTIAL_DIR

    def partial_files(self):
        folder = self.partial_dir()
        return sorted(folder.iterdir()) if folder.is_dir() else []


@pytest.fixture
def place(backend, tmp_path, monkeypatch):  # noqa: F811
    p = Place(tmp_path, monkeypatch)
    p.put()
    return p


# ------------------------------------------------------------------------------------------------- normal download

def test_a_big_file_comes_in_byte_ranges_and_is_checked(place):
    code, out, err, dest = place.get(as_json=True)
    assert code == 0 and not err, err
    doc = json.loads(out)
    assert doc["bytes"] == len(BODY) and doc["sha256"] == whole(BODY) and doc["checked"] == "sha256"
    assert dest.read_bytes() == BODY
    assert "Range" not in place.calls[0] and place.calls[0]["ChecksumMode"] == "ENABLED"
    assert place.ranges() == ["bytes=0-3", "bytes=4-7", "bytes=8-11", "bytes=12-15", "bytes=16-17"]
    etag = place.raw.head_object(Bucket=BUCKET, Key=KEY)["ETag"]
    assert all(c["IfMatch"] == etag and "ChecksumMode" not in c for c in place.calls[1:])
    assert not place.partial_dir().exists()
    assert sorted(p.name for p in place.tmp.iterdir()) == ["out.bin"]


def test_a_file_that_fits_in_one_request_is_not_sent_in_ranges(backend, tmp_path, monkeypatch):  # noqa: F811
    p = Place(tmp_path, monkeypatch)
    p.put(b"1234")      # exactly GET_PART_SIZE: not over it
    code, out, err, dest = p.get(as_json=True)
    assert code == 0 and dest.read_bytes() == b"1234"
    assert len(p.calls) == 1 and "Range" not in p.calls[0]


def test_a_stream_that_stops_once_goes_on_by_byte_range_in_the_same_command(place):
    first = True

    def hook(kw, answer, number):
        nonlocal first
        if kw.get("Range") == "bytes=0-3" and first:
            first = False
            answer["Body"] = CutBody(answer["Body"].read(), 2, TIMEOUT)
        return answer
    place.hook = hook
    code, out, err, dest = place.get()
    assert code == 0, err
    assert dest.read_bytes() == BODY
    assert place.ranges() == ["bytes=0-3", "bytes=2-5", "bytes=6-9", "bytes=10-13", "bytes=14-17"]
    assert not place.partial_dir().exists()


def test_a_part_that_ends_short_goes_on_from_the_next_byte(place):
    def hook(kw, answer, number):
        if kw.get("Range") == "bytes=0-3":
            answer["Body"] = io.BytesIO(answer["Body"].read()[:2])
        return answer
    place.hook = hook
    code, out, err, dest = place.get()
    assert code == 0, err
    assert dest.read_bytes() == BODY
    assert place.ranges()[:2] == ["bytes=0-3", "bytes=2-5"]


def test_a_range_call_that_cannot_reach_s3_is_tried_again(place):
    def hook(kw, answer, number):
        if kw.get("Range") == "bytes=4-7" and number == 3:
            raise NO_LINE
        return answer
    place.hook = hook
    code, out, err, dest = place.get()
    assert code == 0, err and dest.read_bytes() == BODY or not err
    assert dest.read_bytes() == BODY
    assert place.ranges().count("bytes=4-7") == 2
    assert place.calls[3]["Range"] == "bytes=4-7"      # the call that could not go is asked again


# ----------------------------------------------------------------------------------------------- cut and resume

def cut_after(place, keep: int = 2):
    """Make the first range give `keep` bytes and every try after it fail with no progress: the command cuts."""
    state = {"done": False}

    def hook(kw, answer, number):
        if "Range" not in kw:
            return answer
        if not state["done"]:
            state["done"] = True
            data = answer["Body"].read()
            answer["Body"] = CutBody(data, keep, TIMEOUT)
        else:
            answer["Body"] = CutBody(b"", 0, TIMEOUT)
        return answer
    place.hook = hook


def test_a_cut_download_keeps_what_came_and_goes_on_from_there(place):
    cut_after(place, 2)
    code, out, err, dest = place.get()
    assert code == 1 and not out
    assert "stopped early, after 2 of 18 bytes" in err and "2 bytes received so far were kept" in err
    assert "run the same command again to carry on" in err
    assert not dest.exists()
    files = place.partial_files()
    assert len(files) == 2 and any(p.suffix == ".part" and p.stat().st_size == 2 for p in files)

    place.hook = None
    started = len(place.calls)
    code, out, err, dest = place.get(as_json=True)
    assert code == 0 and not err, err
    doc = json.loads(out)
    assert doc["checked"] == "sha256" and doc["bytes"] == 18
    assert doc["notes"] == ["Carried on from 2 bytes downloaded earlier."]
    assert dest.read_bytes() == BODY
    assert all("Range" in c for c in place.calls[started:])   # no plain request again
    assert place.calls[started]["Range"] == "bytes=2-5"       # straight on from the byte after those kept
    assert not place.partial_dir().exists()


def test_the_text_of_a_carried_on_download_says_so(place):
    cut_after(place, 2)
    place.get()
    place.hook = None
    code, out, err, dest = place.get()
    assert code == 0 and "Carried on from 2 bytes downloaded earlier." in out


def test_a_cut_download_keeps_an_existing_file_for_overwrite_until_done(place):
    dest = place.tmp / "out.bin"
    dest.write_bytes(b"original")
    cut_after(place, 2)
    code, out, err, _ = place.get("--overwrite")
    assert code == 1 and dest.read_bytes() == b"original"
    place.hook = None
    code, out, err, _ = place.get("--overwrite")
    assert code == 0 and dest.read_bytes() == BODY


def test_a_stop_before_any_byte_is_kept_leaves_nothing(place):
    def hook(kw, answer, number):
        if "Range" in kw:
            answer["Body"] = CutBody(b"", 0, TIMEOUT)
        return answer
    place.hook = hook
    code, out, err, dest = place.get()
    assert code == 1 and "before any bytes came; nothing was kept" in err
    assert not dest.exists() and not place.partial_dir().exists()


def test_ctrl_c_stops_clearly_and_keeps_the_bytes_so_far(place):
    def hook(kw, answer, number):
        if kw.get("Range") == "bytes=4-7":
            answer["Body"] = CutBody(answer["Body"].read(), 2, KeyboardInterrupt())
        return answer
    place.hook = hook
    code, out, err, dest = place.get()
    assert code == 1 and "was stopped, after 6 of 18 bytes" in err
    assert "6 bytes received so far were kept" in err and not dest.exists()
    assert err.startswith("Error (stopped): ") and "refused" not in err.lower(), err     # no refusal: its own kind
    place.hook = None
    code, out, err, dest = place.get()
    assert code == 0 and dest.read_bytes() == BODY
    assert place.ranges()[-1] == "bytes=14-17"


def test_ctrl_c_is_its_own_kind_for_scripts_too(place):
    def hook(kw, answer, number):
        if kw.get("Range") == "bytes=4-7":
            answer["Body"] = CutBody(answer["Body"].read(), 2, KeyboardInterrupt())
        return answer
    place.hook = hook
    code, out, err, dest = place.get(as_json=True)
    doc = json.loads(out)
    assert code == 1 and not err and doc["status"] == "error" and doc["error"] == "stopped", doc
    assert "was stopped, after 6 of 18 bytes" in doc["message"] and SC.against(doc, "cli/error.json") == []


def test_ctrl_c_before_any_byte_is_stopped_too_and_leaves_nothing(place):
    def hook(kw, answer, number):
        if "Range" in kw:
            answer["Body"] = CutBody(b"", 0, KeyboardInterrupt())
        return answer
    place.hook = hook
    code, out, err, dest = place.get()
    assert code == 1 and err.startswith("Error (stopped): ") and "was stopped before any bytes came; nothing was kept" in err, err
    assert not dest.exists() and not place.partial_dir().exists()


def test_a_cut_that_is_no_ctrl_c_keeps_its_kind(place):
    cut_after(place, 2)
    code, out, err, dest = place.get()
    assert code == 1 and "stopped early" in err and err.startswith("Error (refused): "), err


def test_a_partial_of_another_file_with_the_same_name_is_not_used(place):
    cut_after(place, 2)
    place.get()
    place.hook = None
    place.put(OTHER, key="another.bin")
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(["get", BUCKET, "another.bin", str(place.tmp / "out.bin")], out=out, err=err,
                    inp=io.StringIO(), files=place.files)
    assert code == 0, err.getvalue()
    assert (place.tmp / "out.bin").read_bytes() == OTHER
    assert not place.partial_dir().exists()


# ------------------------------------------------------------------------------------------- file changed

def test_a_file_overwritten_between_parts_is_said_plainly_and_nothing_is_kept(place):
    def hook(kw, answer, number):
        if kw.get("Range") == "bytes=4-7":
            place.put(NEW)      # written over after the first part had come
        return answer
    place.hook = hook
    code, out, err, dest = place.get()
    assert code == 1 and not out
    assert "changed while it was being downloaded" in err
    assert "do not belong to the same file" in err and "nothing was kept" in err
    assert "Run the same command again" in err
    assert not dest.exists() and not place.partial_dir().exists()


def test_a_file_overwritten_with_one_of_another_length_is_said_the_same_way(place):
    def hook(kw, answer, number):
        if kw.get("Range") == "bytes=4-7":
            place.put(OTHER)
        return answer
    place.hook = hook
    code, out, err, dest = place.get()
    assert code == 1 and "changed while it was being downloaded" in err and "nothing was kept" in err
    assert not dest.exists() and not place.partial_dir().exists()


def test_a_partial_from_before_is_dropped_when_the_file_changed_and_the_download_starts_again(place):
    cut_after(place, 2)
    place.get()
    place.hook = None
    place.put(NEW)      # changed after the download stopped part-way
    code, out, err, dest = place.get(as_json=True)
    assert code == 0 and not err, err
    doc = json.loads(out)
    assert doc["sha256"] == whole(NEW) and dest.read_bytes() == NEW
    assert doc["notes"] == ["The file big files/a+b é.bin in example-range-downloads changed since an earlier download stopped "
                            "part-way (2 bytes of 18 bytes had come), so those bytes were not used; the download started "
                            "again from the beginning."]
    assert not place.partial_dir().exists()


def test_a_changed_file_of_another_length_is_also_downloaded_again(place):
    cut_after(place, 2)
    place.get()
    place.hook = None
    place.put(OTHER)    # now 16 bytes (still over the made-up 4-byte part size)
    code, out, err, dest = place.get()
    assert code == 0 and dest.read_bytes() == OTHER
    assert "changed since an earlier download stopped part-way" in out


def test_a_file_changed_in_the_middle_of_a_resumed_download_keeps_nothing(place):
    cut_after(place, 2)
    place.get()
    place.hook = None
    state = {"n": 0}

    def hook(kw, answer, number):
        if "Range" in kw:
            state["n"] += 1
            if state["n"] == 2:          # one resumed range has come, then the file is written over
                place.put(NEW)
        return answer
    place.hook = hook
    code, out, err, dest = place.get()
    assert code == 1 and "changed while it was being downloaded" in err and "nothing was kept" in err
    assert not dest.exists() and not place.partial_dir().exists()


def test_downloading_a_named_old_version_goes_on_although_the_latest_changed(place):
    old = place.put(BODY)
    place.put(NEW)
    cut_after(place, 2)
    code, out, err, dest = place.get("--version", old, "--overwrite")
    assert code == 1 and not dest.exists()
    place.hook = None
    code, out, err, dest = place.get("--version", old, "--overwrite", as_json=True)
    assert code == 0 and dest.read_bytes() == BODY and json.loads(out)["version_id"] == old
    assert all(c.get("VersionId") == old for c in place.calls if "Range" in c)


# ----------------------------------------------------------------------------------------------- checks

def test_bytes_that_do_not_match_the_checksum_drop_the_partial_and_keep_nothing(place):
    def hook(kw, answer, number):
        if kw.get("Range") == "bytes=8-11":
            answer["Body"] = io.BytesIO(b"XXXX")
        return answer
    place.hook = hook
    code, out, err, dest = place.get()
    assert code == 1 and "do not match the checksum S3 keeps" in err
    assert not dest.exists() and not place.partial_dir().exists()


def test_a_resumed_download_is_checked_from_the_first_byte_it_kept(place):
    cut_after(place, 2)
    place.get()
    place.hook = None
    # corrupt the bytes kept on disk: the final SHA-256 must notice, and nothing is kept
    part = next(p for p in place.partial_files() if p.suffix == ".part")
    part.write_bytes(b"ZZ")
    code, out, err, dest = place.get()
    assert code == 1 and "do not match the checksum S3 keeps" in err
    assert not dest.exists() and not place.partial_dir().exists()


def test_a_big_file_in_parts_is_compared_with_the_parts_s3_kept(place, monkeypatch):
    monkeypatch.setattr(F.SampleFiles, "PART_FLOOR", 1)      # parts of a few bytes, as S3 takes from 5 MB
    place.raw.put_object(Bucket=BUCKET, Key=KEY, Body=b"old")
    extra = {"ChecksumAlgorithm": "SHA256"} if MOTO else {}
    upload = place.raw.create_multipart_upload(Bucket=BUCKET, Key=KEY, **extra)["UploadId"]
    parts = []
    for n, chunk in enumerate([BODY[:4], BODY[4:8], BODY[8:12], BODY[12:16], BODY[16:]], 1):
        answer = place.raw.upload_part(Bucket=BUCKET, Key=KEY, UploadId=upload, PartNumber=n, Body=chunk, **extra)
        parts.append({"PartNumber": n, "ETag": answer["ETag"], "ChecksumSHA256": answer["ChecksumSHA256"]})
    place.raw.complete_multipart_upload(Bucket=BUCKET, Key=KEY, UploadId=upload, MultipartUpload={"Parts": parts})
    code, out, err, dest = place.get(as_json=True)
    assert code == 0 and not err, err
    doc = json.loads(out)
    assert doc["checked"] == "parts" and doc["bytes"] == 18 and dest.read_bytes() == BODY
    assert not place.partial_dir().exists()


def test_a_cut_download_resumed_more_than_once_goes_on_from_the_newest_byte(place):
    cut_after(place, 2)
    assert place.get()[0] == 1
    place.hook = None
    cut_after(place, 2)                 # the resumed download cuts again after 2 more bytes
    state_before = len(place.calls)
    code, out, err, dest = place.get()
    assert code == 1 and "after 4 of 18 bytes" in err and "4 bytes received so far were kept" in err
    assert place.calls[state_before]["Range"] == "bytes=2-5"
    place.hook = None
    started = len(place.calls)
    code, out, err, dest = place.get(as_json=True)
    assert code == 0 and dest.read_bytes() == BODY
    assert place.calls[started]["Range"] == "bytes=4-7" and place.calls[-1]["Range"] == "bytes=16-17"
    assert json.loads(out)["notes"] == ["Carried on from 4 bytes downloaded earlier."]


def test_a_stale_partial_that_became_a_small_file_starts_again_whole(place, monkeypatch):
    cut_after(place, 2)
    assert place.get()[0] == 1
    place.hook = None
    monkeypatch.setattr(F, "GET_PART_SIZE", 100)   # the changed file now fits in one plain request
    place.put(OTHER)
    code, out, err, dest = place.get(as_json=True)
    assert code == 0 and not err, err
    doc = json.loads(out)
    assert doc["checked"] == "sha256" and dest.read_bytes() == OTHER
    assert "changed since an earlier download stopped part-way" in doc["notes"][0]
    assert not place.partial_dir().exists()


def test_a_partial_of_one_version_is_not_used_for_another(place):
    old = place.put(BODY)
    cut_after(place, 2)
    assert place.get("--version", old, "--overwrite")[0] == 1
    place.hook = None
    place.put(NEW)
    code, out, err, dest = place.get(as_json=True)
    assert code == 0 and not err, err
    assert dest.read_bytes() == NEW and json.loads(out)["version_id"] != old
    assert not place.partial_dir().exists()


# ------------------------------------------------------------------------------------------ the stand-in AWS

def test_the_stand_in_answers_ranges_and_ifmatch_as_s3_does():
    files = F.SampleFiles(["b"], datetime.now(timezone.utc))
    files.put_object(Bucket="b", Key="k", Body=BODY)
    whole_get = files.get_object(Bucket="b", Key="k")
    assert whole_get["ETag"] == '"' + hashlib.md5(BODY).hexdigest() + '"' and whole_get["ChecksumSHA256"] == whole(BODY)
    part = files.get_object(Bucket="b", Key="k", Range="bytes=2-5")
    assert part["Body"].read() == BODY[2:6] and part["ContentLength"] == 4
    assert part["ContentRange"] == "bytes 2-5/18" and "ChecksumSHA256" not in part
    tail = files.get_object(Bucket="b", Key="k", Range="bytes=16-17")
    assert tail["ContentRange"] == "bytes 16-17/18" and tail["Body"].read() == BODY[16:]
    with pytest.raises(SampleError, match="made-up file changed"):
        files.get_object(Bucket="b", Key="k", Range="bytes=0-3", IfMatch='"not-it"')
    with pytest.raises(SampleError, match="past the end"):
        files.get_object(Bucket="b", Key="k", Range="bytes=99-100")
