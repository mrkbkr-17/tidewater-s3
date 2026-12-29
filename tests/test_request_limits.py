"""S3's own limits are met before the call: refused in plain words or split, never half-done.

1,000 names in one delete, 5 GB in one PUT, 10,000 parts, 2 KB of metadata, 10 tags and 8 KB of headers on a file, 1,024
bytes of name. Every AWS call is recorded, so a refusal is shown to come before the first one that could change or ask
anything. Offline, on the stand-in AWS (`SampleFiles`) only.
"""

from __future__ import annotations

import io
import json
import os
from datetime import datetime, timezone

import pytest
from tidewater_toolkit.testing import ACCOUNT

from tidewater_s3 import files as F
from tidewater_s3 import many as M
from tidewater_s3 import old_versions as OLD
from tidewater_s3 import trouble as TR
from tidewater_s3 import uploads as U
from tidewater_s3.cli import main
from tidewater_s3.sample import Sample, SampleError
from tidewater_s3.settings import Settings
from tidewater_s3.web import BucketsTool, HttpError, Person

BUCKET = "example-request-limits"
NOW = datetime(2026, 12, 22, 12, tzinfo=timezone.utc)
KEY = "docs/big.bin"
BODY = b"0123456789abcdefgh"      # 18 bytes: in parts of 4, 4, 4, 4 and 2


class Recorded:
    """The files client, with the name and arguments of every call kept."""

    def __init__(self, inner):
        self.inner, self.calls = inner, []

    def __getattr__(self, name):
        found = getattr(self.inner, name)
        if not callable(found) or name.startswith("_"):
            return found

        def call(*args, **kw):
            self.calls.append((name, kw))
            return found(*args, **kw)
        return call

    def named(self, name):
        return [kw for n, kw in self.calls if n == name]


@pytest.fixture
def place():
    access = F.SampleFilesAccess(ACCOUNT, [BUCKET], NOW)
    raw = access.client("s3", "us-east-1")
    raw.files.clear()
    client = Recorded(raw)
    access.client = lambda service, region: client
    return access, raw, client


def run(access, *argv):
    out, err = io.StringIO(), io.StringIO()
    code = main(list(argv), out=out, err=err, inp=io.StringIO(), files=access)
    return code, out.getvalue(), err.getvalue()


def code_of(caught):
    return caught.value.response["Error"]["Code"]


# ------------------------------------------------------------------------------------------ names: 1,024 bytes

LONG = {"letters": "x" * 1024, "accents": "é" * 512, "with its slash": "x" * 1024 + "/"}      # 1,025 bytes with the slash


@pytest.mark.parametrize("folder", LONG.values(), ids=LONG)
@pytest.mark.parametrize("command", [("files",), ("files", "--versions"), ("uploads",), ("old-versions",),
                                     ("rm", "--folder", "--confirm", "x")], ids=" ".join)
def test_a_folder_no_name_could_start_with_is_refused_before_any_call(place, command, folder):
    access, _, client = place
    code, out, err = run(access, *command, BUCKET, folder)
    assert code == 1 and "folder's name with its slashes is 1,025 bytes" in err and "at most 1,024" in err, err
    assert client.calls == []


@pytest.mark.parametrize("ask", [
    lambda c, folder: F.list_files(c, BUCKET, ACCOUNT, folder),
    lambda c, folder: U.list_uploads(c, BUCKET, ACCOUNT, "us-east-1", folder),
    lambda c, folder: OLD.look(c, BUCKET, ACCOUNT, "us-east-1", folder, days=30),
    lambda c, folder: M.find(c, BUCKET, ACCOUNT, folder)], ids=["files", "uploads", "earlier versions", "rm --folder"])
@pytest.mark.parametrize("folder, words", [("x" * 1024, "1,025 bytes"), ("bad" + chr(0xDCFF), "not valid text")], ids=["long", "bytes"])
def test_the_listings_themselves_refuse_it_too(place, ask, folder, words):
    _, _, client = place
    with pytest.raises(F.FilesRefused, match=words):
        ask(client, folder)
    assert client.calls == []


def test_a_folder_of_exactly_1024_bytes_is_asked_for(place):
    access, _, client = place
    code, _, err = run(access, "files", BUCKET, "x" * 1023)
    assert code == 0, err
    assert len(client.named("list_objects_v2")[0]["Prefix"]) == 1024


@pytest.mark.usefixtures("end_user_services")
@pytest.mark.parametrize("sample", [True, False], ids=["the list", "the commands to copy"])
def test_the_consoles_files_card_refuses_it_as_a_wrong_address(tmp_path, sample):
    made = Sample(Settings(token_file=str(tmp_path / "t"), tag_rules_file=str(tmp_path / "tags.toml")), folder=tmp_path / "state")
    try:
        tool = BucketsTool(made.settings, made.aws, made.state)
        tool.sample = sample
        bucket = sorted(made.aws.world.buckets)[0]
        with pytest.raises(HttpError) as e:
            tool.page(f"buckets/{bucket}/files", {"prefix": "é" * 600}, Person("dana"))
        assert e.value.status == 400 and "S3 takes at most 1,024" in str(e.value)
    finally:
        made.close()


# ------------------------------------------------------------------------------------ deletes: 1,000 in a request

@pytest.mark.parametrize("count, batches", [(1000, [1000]), (1001, [1000, 1]), (2500, [1000, 1000, 500])])
def test_deletes_are_split_at_1000_names(place, count, batches):
    _, raw, client = place
    for i in range(count):
        raw.put_object(Bucket=BUCKET, Key=f"many/{i:05d}", Body=b"")
    folder, files = M.find(client, BUCKET, ACCOUNT, "many")
    doc = M.delete_files(client, BUCKET, ACCOUNT, folder, files, None)
    assert doc["deleted_count"] == count and doc["status"] == "deleted"
    assert [len(c["Delete"]["Objects"]) for c in client.named("delete_objects")] == batches


# ------------------------------------------------------------------- uploads: 5 GB in one PUT, 10,000 parts, growing

def growing(monkeypatch, path, more):
    """The file gets longer once its first part is on its way."""
    real, state = F.SampleFiles.upload_part, {"grown": False}

    def upload_part(self, *args, **kw):
        if not state["grown"]:
            state["grown"] = True
            with open(path, "ab") as f:
                f.write(more)
        return real(self, *args, **kw)
    monkeypatch.setattr(F.SampleFiles, "upload_part", upload_part)


def small_parts(monkeypatch, most):
    for name, value in {"PART_THRESHOLD": 4, "PART_SIZE": 4, "PART_MIN": 4, "MAX_PARTS": most}.items():
        monkeypatch.setattr(F, name, value)
    monkeypatch.setattr(F.SampleFiles, "PART_COUNT", most)


def test_a_file_that_grows_meanwhile_never_passes_the_most_parts(place, tmp_path, monkeypatch):
    _, raw, client = place
    small_parts(monkeypatch, 5)
    source = tmp_path / "log.txt"
    source.write_bytes(BODY)
    growing(monkeypatch, source, b"more of it, well past five parts")
    said = []
    doc = F.put_file(client, BUCKET, ACCOUNT, str(source), KEY, threshold=4, say=said.append)
    assert raw.get_object(Bucket=BUCKET, Key=KEY)["Body"].read() == BODY
    assert (doc["bytes"], doc["parts"]) == (18, 5)
    assert len(said) == 1 and "grew while it was sent" in said[0] and "first 18 bytes" in said[0]
    assert raw.list_multipart_uploads(Bucket=BUCKET, Prefix=KEY)["Uploads"] == []


def test_a_file_cut_shorter_just_before_it_is_opened_is_sent_and_said_at_its_new_size(place, tmp_path, monkeypatch):
    """Its size is asked of the open file: asked before, a cut in between was uploaded short and said with the old size."""
    _, raw, client = place
    small_parts(monkeypatch, 5)
    source = tmp_path / "cut.txt"
    source.write_bytes(BODY)
    real = open

    def opened(path, *args, **kw):
        if str(path) == str(source):
            os.truncate(source, 6)
        return real(path, *args, **kw)
    monkeypatch.setattr("builtins.open", opened)
    said = []
    doc = F.put_file(client, BUCKET, ACCOUNT, str(source), KEY, threshold=4, say=said.append)
    assert raw.get_object(Bucket=BUCKET, Key=KEY)["Body"].read() == BODY[:6]
    assert (doc["bytes"], doc["parts"]) == (6, 2) and said == []
    assert raw.list_multipart_uploads(Bucket=BUCKET, Prefix=KEY).get("Uploads", []) == []


def test_a_file_that_stays_as_it_is_says_nothing(place, tmp_path, monkeypatch):
    _, _, client = place
    small_parts(monkeypatch, 5)
    source = tmp_path / "still.txt"
    source.write_bytes(BODY)
    said = []
    F.put_file(client, BUCKET, ACCOUNT, str(source), KEY, threshold=4, say=said.append)
    assert said == []


def test_no_upload_ever_reaches_the_size_of_one_put():
    assert F.PART_THRESHOLD < F.PUT_MAX_BYTES == 5 * 1024 ** 3


# ------------------------------------------------------------- a copy in parts: 2 KB of metadata, 8 KB of headers

@pytest.fixture
def in_parts(monkeypatch):
    monkeypatch.setattr(F, "COPY_MAX_BYTES", 10)
    monkeypatch.setattr(F, "COPY_PART_SIZE", 4)


WRITES = {"create_multipart_upload", "upload_part_copy", "copy_object", "put_object", "complete_multipart_upload"}


def two_versions(raw, **kw):
    old = raw.put_object(Bucket=BUCKET, Key=KEY, Body=BODY, **kw)["VersionId"]
    raw.put_object(Bucket=BUCKET, Key=KEY, Body=b"newer")
    return old


def tagging(length):
    """A Tagging header of exactly this many bytes: ten tags at most."""
    pairs = [f"k{i}=" + "%E9%9B%AA" * 200 for i in range(length // 1804)]
    whole = "&".join(pairs)
    while (left := length - len(whole)):        # the rest in tags of at most 200 letters, never leaving too little for one
        take = left if left <= 200 else min(200, left - 10)
        whole += "&" + f"z{len(whole)}=".ljust(take - 1, "x")
    assert len(whole) == length
    return whole


def test_tags_and_metadata_that_only_together_are_too_long_are_refused_before_any_copy_call(place, in_parts):
    access, raw, client = place
    tags = tagging(5600)
    old = two_versions(raw, Tagging=tags, Metadata={"note": "m" * 2000})
    assert len(tags) < F.TAGGING_HEADER_MAX      # each fits alone
    code, _, err = run(access, "restore", BUCKET, KEY, old)
    assert code == 1 and "together too long to carry through the restore in parts" in err and "(5,600 of them tags)" in err, err
    assert "Nothing was changed" in err
    assert not WRITES & {name for name, _ in client.calls}
    assert len(raw.files[(BUCKET, KEY)]) == 2


def test_a_class_change_in_parts_is_held_to_the_same_limit(place, in_parts):
    access, raw, client = place
    raw.put_object(Bucket=BUCKET, Key=KEY, Body=BODY, Tagging=tagging(5600), Metadata={"note": "m" * 2000})
    code, _, err = run(access, "class", BUCKET, KEY, "STANDARD_IA", "--apply")
    assert code == 1 and "through the storage class change in parts" in err, err
    assert not WRITES & {name for name, _ in client.calls}


def test_long_headers_without_tags_do_not_say_to_shorten_tags(place, in_parts):
    access, raw, _ = place
    old = two_versions(raw, ContentDisposition="attachment; filename=" + "n" * 6200)
    code, _, err = run(access, "restore", BUCKET, KEY, old)
    assert code == 1 and "Upload the file again with shorter headers" in err and "Shorten or remove" not in err


def test_the_largest_that_fits_is_copied_and_one_byte_more_is_not(place, in_parts):
    access, raw, _ = place
    kept = {"ContentType": "text/plain", "Metadata": {"note": "m" * 2000}}
    room = F.TAGGING_HEADER_MAX - F._header_bytes(kept)
    fits = two_versions(raw, Tagging=tagging(room), **kept)
    code, _, err = run(access, "restore", BUCKET, KEY, fits)
    assert code == 0, err
    assert raw.files[(BUCKET, KEY)][-1].part_sizes == (4, 4, 4, 4, 2)
    over = two_versions(raw, Tagging=tagging(room + 1), **kept)
    code, _, err = run(access, "restore", BUCKET, KEY, over)
    assert code == 1 and "take 6,145 bytes" in err, err


def test_metadata_over_2_kb_is_refused_before_any_copy_call(place, in_parts):
    """S3 gives metadata in other scripts back encoded, which can be longer than what it took."""
    access, raw, client = place
    old = two_versions(raw)
    raw.files[(BUCKET, KEY)][0].headers["Metadata"] = {"note": "m" * 2045}
    code, _, err = run(access, "restore", BUCKET, KEY, old)
    assert code == 1 and "metadata on this version is too long" in err and "2,049 bytes" in err and "Nothing was changed" in err, err
    assert not WRITES & {name for name, _ in client.calls}


def test_one_copy_carries_them_inside_s3_with_no_such_limit(place):
    access, raw, client = place
    old = two_versions(raw, Tagging=tagging(5600), Metadata={"note": "m" * 2000})
    code, _, err = run(access, "restore", BUCKET, KEY, old)
    assert code == 0, err
    assert len(client.named("copy_object")) == 1


# ----------------------------------------------------------- the stand-in refuses as S3 does, and the words for it

def test_the_stand_in_refuses_what_is_over_s3s_limits(place):
    _, raw, _ = place
    long = "k" * 1025
    for call in (lambda: raw.put_object(Bucket=BUCKET, Key=long, Body=b""),
                 lambda: raw.create_multipart_upload(Bucket=BUCKET, Key=long),
                 lambda: raw.get_object(Bucket=BUCKET, Key=long),
                 lambda: raw.delete_object(Bucket=BUCKET, Key=long),
                 lambda: raw.list_objects_v2(Bucket=BUCKET, Prefix=long),
                 lambda: raw.list_object_versions(Bucket=BUCKET, Prefix=long)):
        with pytest.raises(SampleError) as e:
            call()
        assert code_of(e) == "KeyTooLongError"
    raw.put_object(Bucket=BUCKET, Key="k" * 1024, Body=b"")
    with pytest.raises(SampleError) as e:
        raw.delete_objects(Bucket=BUCKET, Delete={"Objects": [{"Key": str(i)} for i in range(1001)]})
    assert code_of(e) == "MalformedXML"
    with pytest.raises(SampleError) as e:
        raw.create_multipart_upload(Bucket=BUCKET, Key="k", Tagging=tagging(7000), Metadata={"note": "m" * 2000})
    assert code_of(e) == "RequestHeaderSectionTooLarge"


@pytest.mark.parametrize("code, words", [("KeyTooLongError", "1,024 bytes"), ("EntityTooLarge", "5 GB"), ("MetadataTooLarge", "2 KB"),
                                         ("RequestHeaderSectionTooLarge", "8 KB")])
def test_s3s_own_answers_about_its_limits_have_plain_words(code, words):
    said = TR.own_code_words(code)
    assert words in said and code not in said and said != TR.UNKNOWN
