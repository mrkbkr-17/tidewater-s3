"""An upload in parts that is cut can go on where it stopped, the parts left behind are listed with their cost, and what S3's
part limits do not allow is refused before anything is sent.

The parts are made a few bytes, so the files are too. Runs on the made-up files of sample mode, and on Moto in the extra
run (TW_S3_TEST_MOTO=1), where real boto3 requests are encoded and parsed. Offline either way.
"""

import hashlib
import io
import os
import shlex
from datetime import datetime, timedelta, timezone

import pytest
from botocore.exceptions import EndpointConnectionError, ReadTimeoutError
from tidewater_toolkit.testing import ACCOUNT

from tidewater_s3 import cli
from tidewater_s3 import files as F
from tidewater_s3 import uploads as U
from tidewater_s3.sample import SampleError
from tidewater_s3.settings import Settings

from test_files import BUCKET as STUB_BUCKET
from test_files import access, head_bucket
from test_large_copy import Watched
from test_object_names import tw
from test_s3_round_trip import backend  # noqa: F401  (the fixture: Moto, or no network)

BUCKET, KEY = "example-big-uploads", "big files/a+b é.bin"
MOTO = os.environ.get("TW_S3_TEST_MOTO") == "1"
BODY = b"0123456789abcdefgh"      # 18 bytes: parts of 4, 4, 4, 4 and 2
NO_LINE = EndpointConnectionError(endpoint_url="https://made-up.example.com")
GB, TB = 1024 ** 3, 1024 ** 4


class WithSums:
    """Moto's client, with the SHA-256 of each part that S3 lists and Moto leaves out."""

    def __init__(self, inner, sums):
        self.inner, self.sums = inner, sums

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def upload_part(self, **kw):
        answer = self.inner.upload_part(**kw)
        self.sums[(kw["UploadId"], kw["PartNumber"])] = F.b64_sha256(hashlib.sha256(kw["Body"]).digest())
        return answer

    def upload_part_copy(self, **kw):
        answer = self.inner.upload_part_copy(**kw)
        read = self.inner.get_object(**kw["CopySource"], Range=kw["CopySourceRange"])["Body"].read()
        self.sums[(kw["UploadId"], kw["PartNumber"])] = F.b64_sha256(hashlib.sha256(read).digest())
        return answer

    def list_parts(self, **kw):
        page = self.inner.list_parts(**kw)
        for p in page.get("Parts", []):
            assert "ChecksumSHA256" not in p, "Moto lists it now: take this class out"
            p["ChecksumSHA256"] = self.sums[(kw["UploadId"], p["PartNumber"])]
        return page


class Place:
    def __init__(self, files, raw, source):
        sums = {}
        raw = WithSums(raw, sums) if MOTO else raw
        self.files, self.raw, self.source, self.fail, self.last = files, raw, source, {}, None
        real = files.client

        def client(service, region):
            made = real(service, region)
            if service == "s3":
                self.last = made = Watched(WithSums(made, sums) if MOTO else made, self.fail)
                made.now = datetime.now(timezone.utc)
            return made
        files.client = client

    def run(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        code = cli.main(list(argv), out=out, err=err, inp=io.StringIO(), files=self.files)
        return code, out.getvalue(), err.getvalue()

    def put(self, *flags):
        return self.run("put", *flags, BUCKET, str(self.source), KEY)

    def cut(self, at, error=NO_LINE):
        """An upload that stops at this part; the line is back afterwards."""
        self.fail["upload_part"] = (at, error)
        answer = self.put()
        self.fail.clear()
        return answer

    def sent(self):
        return [p["PartNumber"] for p in self.last.named("upload_part")]

    def body(self):
        return self.raw.get_object(Bucket=BUCKET, Key=KEY)["Body"].read()

    def start(self, key=KEY, parts=(), **kw):
        """An upload another program left behind."""
        upload = self.raw.create_multipart_upload(Bucket=BUCKET, Key=key, **kw)["UploadId"]
        for n, part in enumerate(parts, 1):
            self.raw.upload_part(Bucket=BUCKET, Key=key, UploadId=upload, PartNumber=n, Body=part, ChecksumAlgorithm="SHA256")
        return upload

    def unfinished(self):
        return [u["UploadId"] for u in self.raw.list_multipart_uploads(Bucket=BUCKET).get("Uploads", [])]


@pytest.fixture
def place(backend, monkeypatch, tmp_path):  # noqa: F811
    for name, value in (("PART_SIZE", 4), ("PART_MIN", 1), ("PART_THRESHOLD", 5)):
        monkeypatch.setattr(F, name, value)
    monkeypatch.setattr(F.put_file, "__kwdefaults__", {**F.put_file.__kwdefaults__, "threshold": 5})
    source = tmp_path / "big file.bin"
    source.write_bytes(BODY)
    if not MOTO:
        files = F.SampleFilesAccess(ACCOUNT, [BUCKET], datetime.now(timezone.utc))
        files.files._started.clear()
        yield Place(files, files.files, source)
        return
    import boto3
    monkeypatch.setattr("moto.s3.models.S3_UPLOAD_PART_MIN_SIZE", 1)
    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket=BUCKET)
    s3.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
    yield Place(F.FilesAccess(None, Settings()), s3, source)


# ------------------------------------------------------------------------------------------------ after a cut

def test_an_upload_that_is_cut_goes_on_with_only_what_is_missing(place):
    code, out, err = place.cut(4)
    assert code == 1 and not out
    assert "was cut at part 4 of 5" in err and "as it was" in err
    assert "S3 keeps the 3 parts it has (12 bytes), which cost storage" in err
    assert len(place.unfinished()) == 1
    # The line it gives is one that works as it is.
    line = err.strip().split("Carry on with: ")[1]
    argv = shlex.split(line)
    assert argv[:3] == ["tw-s3", "put", "--resume"]
    code, out, err = place.run(*argv[1:])
    assert code == 0, err
    assert "Carrying on an upload S3 has 3 of 5 parts of" in err
    assert "in 5 parts (3 of them were there from the upload that was cut)" in out
    assert place.sent() == [4, 5] and place.body() == BODY and not place.unfinished()


def test_the_line_it_gives_keeps_the_options(place, tmp_path):
    place.fail["upload_part"] = (2, NO_LINE)
    mine = tmp_path / "my settings.toml"
    mine.write_text("")
    _, _, err = place.put("--profile", "me", "--settings", str(mine))
    assert f"tw-s3 put --resume --profile me --settings '{mine}' {BUCKET} " in err


def test_json_says_how_many_parts_were_there(place):
    place.cut(3)
    code, doc, err = tw(place.files, "put", "--resume", BUCKET, str(place.source), KEY)
    assert code == 0 and not err and (doc["parts"], doc["resumed_parts"]) == (5, 2)


@pytest.mark.parametrize("error", [ReadTimeoutError(endpoint_url="https://x.example"), SampleError("ExpiredToken"),
                                   SampleError("SlowDown"), OSError(5, "made up"), KeyboardInterrupt()],
                         ids=["no-answer", "sign-in-ended", "busy", "file-not-read", "ctrl-c"])
def test_every_kind_of_cut_keeps_the_parts(place, error):
    code, _, err = place.cut(3, error)
    assert code == 1 and "S3 keeps the 2 parts" in err and "--resume" in err
    assert ("was stopped at part 3 of 5. " in err) is isinstance(error, KeyboardInterrupt)
    assert len(place.unfinished()) == 1
    assert place.put("--resume")[0] == 0 and place.sent() == [3, 4, 5] and place.body() == BODY


def test_an_upload_s3_refuses_leaves_no_parts(place):
    code, _, err = place.cut(3, SampleError("AccessDenied"))
    assert code == 1 and "--resume" not in err and not place.unfinished()


def test_a_cut_at_the_first_part_leaves_nothing_to_pay_for(place):
    assert place.cut(1)[0] == 1 and not place.unfinished()


def test_parts_that_could_not_be_cleared_are_said(place):
    place.fail.update(upload_part=(3, SampleError("AccessDenied")), abort_multipart_upload=(1, SampleError("AccessDenied")))
    code, _, err = place.put()
    assert code == 1 and "could not be cleared. Your own sign-in may not do that here." in err and f"They cost storage until they are: tw-s3 uploads {BUCKET}" in err


def test_a_second_cut_and_a_refusal_while_going_on_keep_the_earlier_parts(place):
    place.cut(3)
    for at, error, kept in ((2, NO_LINE, 3), (1, SampleError("AccessDenied"), 3)):
        place.fail["upload_part"] = (at, error)
        code, _, err = place.put("--resume")
        place.fail.clear()
        assert code == 1 and f"S3 keeps the {kept} parts" in err and len(place.unfinished()) == 1
    assert place.put("--resume")[0] == 0 and place.sent() == [4, 5] and place.body() == BODY


def test_no_answer_at_the_end_keeps_the_parts_until_it_is_known(place):
    place.fail["complete_multipart_upload"] = (1, ReadTimeoutError(endpoint_url="https://x.example"))
    code, _, err = place.put()
    assert code == 1 and "may or may not have been made" in err and "its parts are kept; carry on with: tw-s3 put --resume" in err
    place.fail.clear()
    assert len(place.unfinished()) == 1
    assert place.put("--resume")[0] == 0 and place.sent() == [] and place.body() == BODY


# ------------------------------------------------------------------------------------------ which upload it is

def test_a_file_changed_since_the_cut_still_arrives_whole(place):
    place.cut(5)
    changed = BODY[:5] + b"XX" + BODY[7:]      # in the second part
    place.source.write_bytes(changed)
    assert place.put("--resume")[0] == 0
    assert place.sent() == [2, 5] and place.body() == changed


def test_another_files_parts_are_left_alone(place):
    other = place.start(parts=[b"else", b"4567"])
    near = place.start(KEY + ".old", parts=[BODY[:4]])
    code, _, err = place.put("--resume")
    assert code == 0 and "no unfinished upload of this file" in err and "from the beginning" in err
    assert place.sent() == [1, 2, 3, 4, 5] and place.body() == BODY
    assert set(place.unfinished()) == {other, near}


def test_it_keeps_the_part_size_the_upload_had(place):
    place.start(parts=[BODY[:7], BODY[7:14]], ChecksumAlgorithm="SHA256")
    code, doc, _ = tw(place.files, "put", "--resume", BUCKET, str(place.source), KEY)
    assert code == 0 and (doc["parts"], doc["resumed_parts"]) == (3, 2) and place.body() == BODY


def test_nothing_to_go_on_with_is_an_ordinary_upload(place):
    place.source.write_bytes(b"abc")
    code, out, err = place.put("--resume")
    assert code == 0 and "no unfinished upload" in err and place.body() == b"abc"


def test_parts_cleared_while_it_goes_on_are_said(place):
    place.cut(3)
    place.fail["upload_part"] = (1, SampleError("NoSuchUpload"))
    code, _, err = place.put("--resume")
    assert code == 1 and "S3 no longer has its parts" in err and "leave out --resume" in err


@pytest.mark.parametrize("call", ["list_multipart_uploads", "list_parts"])
def test_a_sign_in_that_may_not_look_is_told_what_it_needs(place, call):
    place.cut(3)
    place.fail[call] = (1, SampleError("AccessDenied"))
    code, _, err = place.put("--resume")
    assert code == 1 and "s3:ListBucketMultipartUploads" in err and "s3:ListMultipartUploadParts" in err
    assert "Nothing was sent" in err and not place.sent()


def test_the_exact_calls_of_going_on(tmp_path, monkeypatch):
    """Checked by botocore against S3's own description, over two pages of uploads and of parts."""
    monkeypatch.setattr(F, "PART_MIN", 1)
    source = tmp_path / "a.csv"
    source.write_bytes(b"abcdefghij")
    sums = [F.b64_sha256(hashlib.sha256(p).digest()) for p in (b"abcd", b"efgh", b"ij")]
    fa, stub, _ = access()
    head_bucket(stub)
    bucket = {"Bucket": STUB_BUCKET, "ExpectedBucketOwner": ACCOUNT}
    one = {**bucket, "Key": "a.csv", "UploadId": "up"}
    old = datetime(2026, 12, 1, tzinfo=timezone.utc)
    stub.add_response("list_multipart_uploads", {
        "IsTruncated": True, "NextKeyMarker": "a.csv", "NextUploadIdMarker": "up",
        "Uploads": [{"Key": "a.csv", "UploadId": "up", "Initiated": old, "StorageClass": "STANDARD", "ChecksumAlgorithm": "SHA256"}]},
        {**bucket, "MaxUploads": 1000, "Prefix": "a.csv"})
    stub.add_response("list_multipart_uploads", {"IsTruncated": False, "Uploads": [
        {"Key": "a.csv", "UploadId": "another-tools", "Initiated": old, "ChecksumAlgorithm": "CRC64NVME"},
        {"Key": "a.csv.bak", "UploadId": "other", "Initiated": old, "ChecksumAlgorithm": "SHA256"}]},
        {**bucket, "MaxUploads": 1000, "Prefix": "a.csv", "KeyMarker": "a.csv", "UploadIdMarker": "up"})
    stub.add_response("list_parts", {"IsTruncated": True, "NextPartNumberMarker": 1, "Parts": [
        {"PartNumber": 1, "Size": 4, "ETag": '"e1"', "ChecksumSHA256": sums[0]}]}, {**one, "MaxParts": 1000})
    stub.add_response("list_parts", {"IsTruncated": False, "Parts": [
        {"PartNumber": 2, "Size": 4, "ETag": '"e2"', "ChecksumSHA256": sums[1]}]}, {**one, "MaxParts": 1000, "PartNumberMarker": 1})
    stub.add_response("upload_part", {"ETag": '"e3"'}, {**one, "PartNumber": 3, "Body": b"ij", "ChecksumAlgorithm": "SHA256",
                                                        "ChecksumSHA256": sums[2]})
    stub.add_response("complete_multipart_upload", {"VersionId": "v2"}, {**one, "MultipartUpload": {"Parts": [
        {"PartNumber": n, "ETag": f'"e{n}"', "ChecksumSHA256": s} for n, s in enumerate(sums, 1)]}})
    out, err = io.StringIO(), io.StringIO()
    assert cli.main(["put", "--resume", STUB_BUCKET, str(source)], out=out, err=err, files=fa) == 0, err.getvalue()
    stub.assert_no_pending_responses()


# ------------------------------------------------------------------------------------------------- part limits

def test_the_real_limits():
    assert (F.PART_MIN, F.PART_MAX, F.MAX_PARTS) == (5 * 1024 ** 2, 5 * GB, 10_000)
    assert F.PART_MIN <= F.PART_SIZE <= F.PART_MAX
    for size in (0, 1, 156 * GB, 157 * GB, 5 * TB, 48 * TB, F.MAX_PARTS * F.PART_MAX):
        step = F._part_size("x", size, None)
        assert F.PART_MIN <= step <= F.PART_MAX and -(-size // step) <= F.MAX_PARTS


@pytest.mark.parametrize("size, flags, words", [
    (F.MAX_PARTS * F.PART_MAX + 1, [], ["S3 takes files up to 48.8 TB (10,000 parts of 5 GB)", "Split the file"]),
    (100 * GB, ["--part-size", "5"], ["in parts of 5 MB that is 20,480 parts", "at most 10,000", "--part-size 11 or more"]),
    (GB, ["--part-size", "4"], ["parts of 5 MB to 5 GB", "from 5 to 5120"]),
    (GB, ["--part-size", "0"], ["from 5 to 5120"]), (GB, ["--part-size", "-1"], ["from 5 to 5120"]),
    (GB, ["--part-size", "5121"], ["from 5 to 5120"]),
    (GB, ["--part-size", "16", "--resume"], ["keeps the size of its parts", "leave out --part-size"])])
def test_what_s3_does_not_take_is_refused_before_anything_is_sent(tmp_path, monkeypatch, size, flags, words):
    source = tmp_path / "huge.bin"
    source.write_bytes(b"")
    real = F.Path.stat

    def stat(self, **kw):
        found = real(self, **kw)
        return os.stat_result((*found[:6], size, *found[7:10])) if self.name == "huge.bin" else found
    monkeypatch.setattr(F.Path, "stat", stat)
    files = F.SampleFilesAccess(ACCOUNT, [BUCKET], datetime.now(timezone.utc))
    files.files.create_multipart_upload = files.files.put_object = None      # would fail if called
    out, err = io.StringIO(), io.StringIO()
    assert cli.main(["put", *flags, BUCKET, str(source)], out=out, err=err, files=files) == 1
    assert "Nothing was sent" in err.getvalue() and all(w in err.getvalue() for w in words), err.getvalue()


def test_part_size_is_used_also_below_the_usual_threshold(tmp_path):
    source = tmp_path / "a.bin"
    source.write_bytes(bytes(11 * F.MB))
    files = F.SampleFilesAccess(ACCOUNT, [BUCKET], datetime.now(timezone.utc))
    _, doc, _ = tw(files, "put", "--part-size", "5", BUCKET, str(source))
    assert doc["parts"] == 3
    _, doc, _ = tw(files, "put", BUCKET, str(source))
    assert doc["parts"] == 1


# ------------------------------------------------------------------------------------------- what is left behind

def test_abandoned_uploads_are_listed_with_their_cost(place):
    place.start("b/small.bin", [b"1234"])
    place.start("b/large.bin", [b"1234", b"5678"])
    place.start("c/none.bin")
    code, doc, _ = tw(place.files, "uploads", BUCKET)
    assert code == 0 and (doc["count"], doc["bytes"], doc["more"]) == (3, 12, False)
    assert [(u["key"], u["parts"], u["bytes"], u["storage_class"]) for u in doc["uploads"]] == [
        ("b/large.bin", 2, 8, "STANDARD"), ("b/small.bin", 1, 4, "STANDARD"), ("c/none.bin", 0, 0, "STANDARD")]
    assert set(place.unfinished()) == {u["upload_id"] for u in doc["uploads"]}      # it only looks
    for folder in ("b", "b/", "/b"):
        assert tw(place.files, "uploads", BUCKET, folder)[1]["count"] == 2
    code, doc, _ = tw(place.files, "uploads", "--limit", "1", BUCKET)
    assert doc["count"] == 1 and doc["more"] is True
    assert "Stopped at --limit 1; there are more" in place.run("uploads", "--limit", "1", BUCKET)[1]
    assert place.run("uploads", "--limit", "0", BUCKET)[0] == 1


def test_no_abandoned_uploads_says_so(place):
    assert "none: no parts are left behind to pay for" in place.run("uploads", BUCKET)[1]


class Listed:
    """Uploads and parts with real sizes, a page at a time, as S3 answers."""

    def __init__(self, uploads, parts, page=2):
        self.uploads, self.parts, self.page = uploads, parts, page

    def list_multipart_uploads(self, Prefix="", KeyMarker="", UploadIdMarker="", **_):
        rest = [u for u in self.uploads if (u["Key"], u["UploadId"]) > (KeyMarker, UploadIdMarker) and u["Key"].startswith(Prefix)]
        now = rest[:self.page]
        more = len(rest) > len(now)
        return {"Uploads": now, "IsTruncated": more,
                **({"NextKeyMarker": now[-1]["Key"], "NextUploadIdMarker": now[-1]["UploadId"]} if more else {})}

    def get_bucket_lifecycle_configuration(self, **_):
        return {"Rules": []}

    def list_parts(self, UploadId, PartNumberMarker=0, **_):
        if isinstance(self.parts[UploadId], Exception):
            raise self.parts[UploadId]
        sizes = self.parts[UploadId][PartNumberMarker:PartNumberMarker + self.page]
        end = PartNumberMarker + len(sizes)
        return {"Parts": [{"PartNumber": PartNumberMarker + i, "Size": s} for i, s in enumerate(sizes, 1)],
                "IsTruncated": end < len(self.parts[UploadId]), "NextPartNumberMarker": end}


NOW = datetime(2026, 12, 19, 12, tzinfo=timezone.utc)


def upload(n, cls="STANDARD", days=10):
    return {"Key": f"{n}.bin", "UploadId": f"u{n}", "StorageClass": cls, "Initiated": NOW - timedelta(days=days)}


def test_cost_by_class_over_many_pages():
    client = Listed([upload(1), upload(2, "GLACIER"), upload(3, "STANDARD_IA", 0), upload(4, "GLACIER_IR", 1), upload(5), upload(6)],
                    {"u1": [GB] * 5, "u2": [GB] * 100, "u3": [GB] * 100, "u4": [GB] * 100, "u5": SampleError("AccessDenied"),
                     "u6": SampleError("NoSuchUpload")})
    doc = U.list_uploads(client, BUCKET, ACCOUNT, "us-east-1", now=NOW)
    # Parts on their way to Glacier wait in Standard, at Standard's price.
    assert [(u["upload_id"], u["parts"], u["monthly_cost"], u["days"]) for u in doc["uploads"]] == [
        ("u2", 100, 2.3, 10), ("u3", 100, 1.25, 0), ("u4", 100, 0.4, 1), ("u1", 5, 0.115, 10), ("u5", None, None, 10)]
    assert doc["monthly_cost"] == 4.065 and doc["bytes"] == 305 * GB
    text = U.uploads_text(doc)
    assert "100 parts, 100.0 GB, Glacier Flexible Retrieval, $2.30 a month" in text
    assert "(today)" in text and "(1 day ago)" in text and "size not read" in text and "s3:ListMultipartUploadParts" in text
    assert "Together: 5 uploads, 305.0 GB" in text and "without the 1 whose cost is not known" in text


def test_the_words_for_small_and_unknown_costs():
    assert [U.cost_words(c) for c in (None, 0, 0.004, 0.01, 35.2)] == [
        "cost not known", "$0 a month", "under $0.01 a month", "$0.01 a month", "$35 a month"]
    assert U.monthly_cost("us-east-1", "SOMETHING_NEW", GB) is None
    assert U.monthly_cost("us-east-1", "EXPRESS_ONEZONE", GB) == 0.11


def test_sample_mode_has_one_left_behind():
    out, err = io.StringIO(), io.StringIO()
    assert cli.main(["uploads", "crm-prod-use1-k3x9", "--sample"], out=out, err=err) == 0
    assert "videos/launch.mp4" in out.getvalue() and "75 parts, 1.2 GB, Standard, $0.03 a month" in out.getvalue()
    assert F.SAMPLE_NOTE in out.getvalue() and "(3 days ago)" in out.getvalue()
