"""The sign-in runs out in the middle of long work: a big upload or download, a folder deleted, many files brought back, a
copy in parts. The command says what was done and what was not, as it is in the bucket, and the command it gives carries
on once the person has signed in again.

From the call where it ends, every call is refused, as AWS does. Runs on the made-up files of sample mode, and on Moto in
the extra run (TW_S3_TEST_MOTO=1). Offline either way.
"""

import io
import json
import os
import re
import shlex
from datetime import datetime, timezone

import pytest
from botocore.exceptions import TokenRetrievalError
from tidewater_toolkit.testing import ACCOUNT

from conftest import typed_in
from tidewater_s3 import cli
from tidewater_s3 import files as F
from tidewater_s3 import many as M
from tidewater_s3.sample import SampleError
from tidewater_s3.settings import Settings

from test_multipart_resume import WithSums
from test_s3_round_trip import backend  # noqa: F401  (the fixture: Moto, or no network)

BUCKET, KEY = "example-long-work", "big files/a+b é.bin"
MOTO = os.environ.get("TW_S3_TEST_MOTO") == "1"
BODY = b"0123456789abcdefgh"        # 18 bytes: parts of 4, 4, 4, 4 and 2
PROFILE = "my work"
NAMES = [f"in/{n}.txt" for n in range(8)]      # batches of 3, 3 and 2
ENDED = [SampleError("ExpiredToken"), SampleError("ExpiredTokenException"), TokenRetrievalError(provider="sso", error_msg="made up")]
ended = pytest.mark.parametrize("error", ENDED, ids=["s3-says-so", "expired-exception", "sso-not-renewed"])


class SignIn:
    """The files client; from call number at of one method on, every call of any is refused, until sign_in()."""

    def __init__(self, inner, place):
        self.inner, self.place = inner, place

    def __getattr__(self, name):
        fn = getattr(self.inner, name)
        if not callable(fn):
            return fn

        def call(*args, **kw):
            p = self.place
            p.calls.append((name, kw))
            if p.over or (p.ends and p.ends[0] == name and sum(n == name for n, _ in p.calls) >= p.ends[1]):
                p.over = True
                raise p.error
            return fn(*args, **kw)
        return call


class Place:
    def __init__(self, files, raw, tmp):
        self.files, self.raw, self.tmp = files, raw, tmp
        self.calls, self.ends, self.error, self.over = [], None, None, False
        self.source, self.dest = tmp / "big file.bin", tmp / "back.bin"
        self.source.write_bytes(BODY)
        sums, real = {}, files.client
        files.client = lambda service, region: (
            SignIn(WithSums(real(service, region), sums) if MOTO else real(service, region), self) if service == "s3"
            else real(service, region))

    def run(self, *argv, ends=None, error=ENDED[0], typed=""):
        """One command, signed in at its start. ends: (method, the call of it at which the sign-in runs out)."""
        self.calls, self.ends, self.error, self.over = [], ends, error, False
        out, err = io.StringIO(), io.StringIO()
        code = cli.main(list(argv), out=out, err=err, inp=typed_in(typed), files=self.files)
        return code, out.getvalue() + err.getvalue()

    def go_on(self, said, typed=""):
        """The command it gave, run exactly as it was printed, after signing in again."""
        return self.run(*shlex.split(command(said))[1:], typed=typed)

    def sent(self, name):
        return [kw for n, kw in self.calls if n == name]

    def put(self, *keys, body=b"x"):
        return [self.raw.put_object(Bucket=BUCKET, Key=k, Body=body)["VersionId"] for k in keys]

    def body(self, key=KEY):
        return self.raw.get_object(Bucket=BUCKET, Key=key)["Body"].read()

    def there(self):
        page = self.raw.list_object_versions(Bucket=BUCKET, Prefix="in/")
        return sorted(v["Key"] for v in page.get("Versions", []) if v["IsLatest"])

    def versions(self):
        return [v["VersionId"] for v in self.raw.list_object_versions(Bucket=BUCKET, Prefix=KEY)["Versions"]]

    def unfinished(self):
        return self.raw.list_multipart_uploads(Bucket=BUCKET).get("Uploads", [])


def command(said):
    """The one command to carry on with, from the words."""
    found = re.findall(r"(?:arry on with|carry on from there|goes on with the rest|deletes what is still there|to start over): (tw-s3 .+)", said)
    assert len(found) == 1, said
    return found[0]


def signs_in_with(said, profile=f"'{PROFILE}'"):
    """The sign-in is said once, with the profile to copy, and not as a second try of what is carried on."""
    assert said.count("sign-in has run out") == 1 and f"aws sso login --profile {profile})" in said, said
    assert "try once more" not in said and "--profile NAME" not in said, said


@pytest.fixture
def place(backend, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setenv("TW_S3_STATE_DIR", str(tmp_path / "state"))
    for name in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    for name, value in (("PART_SIZE", 4), ("PART_MIN", 1), ("GET_PART_SIZE", 4), ("COPY_MAX_BYTES", 10), ("COPY_PART_SIZE", 4),
                        ("COPY_AT_ONCE", 1)):     # one at a time, so it is known which call is refused
        monkeypatch.setattr(F, name, value)
    monkeypatch.setattr(F.put_file, "__kwdefaults__", {**F.put_file.__kwdefaults__, "threshold": 5})
    monkeypatch.setattr(M, "BATCH", 3)
    if not MOTO:
        files = F.SampleFilesAccess(ACCOUNT, [BUCKET], datetime.now(timezone.utc))
        files.files.files.clear()
        files.files._started.clear()
        yield Place(files, files.files, tmp_path)
        return
    import boto3
    monkeypatch.setattr("moto.s3.models.S3_UPLOAD_PART_MIN_SIZE", 1)
    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket=BUCKET)
    s3.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
    yield Place(F.FilesAccess(None, Settings()), s3, tmp_path)


# ------------------------------------------------------------------------------------------------ a big upload

@ended
@pytest.mark.parametrize("ends, there", [(("upload_part", 2), 1), (("upload_part", 5), 4), (("complete_multipart_upload", 1), 5)])
def test_an_upload_says_what_s3_has_and_goes_on_with_the_rest(place, error, ends, there):
    place.put(KEY, body=b"before")
    code, said = place.run("put", "--profile", PROFILE, BUCKET, str(place.source), KEY, ends=ends, error=error)
    assert code == 1 and "The file in the bucket is as it was." in said and place.body() == b"before"
    assert f"S3 keeps the {there} part{'' if there == 1 else 's'} it has" in said and len(place.unfinished()) == 1
    signs_in_with(said)
    code, said = place.go_on(said)
    assert code == 0, said
    assert [p["PartNumber"] for p in place.sent("upload_part")] == list(range(there + 1, 6))
    assert place.body() == BODY and not place.unfinished()


@ended
def test_an_upload_cut_before_its_first_part_speaks_of_no_parts(place, error):
    code, said = place.run("put", "--part-size", "5", "--profile", PROFILE, BUCKET, str(place.source), KEY,
                           ends=("upload_part", 1), error=error)
    assert code == 1 and "before S3 had any of it" in said and "no parts are left to pay for" in said
    assert "could not be cleared" not in said and "read from AWS" not in said
    signs_in_with(said)
    assert "--resume" not in command(said) and "--part-size 5" in command(said)      # nothing to resume; its options stay
    code, said = place.go_on(said)
    assert code == 0 and place.body() == BODY


@pytest.mark.parametrize("ends", [("list_multipart_uploads", 1), ("list_parts", 1), ("upload_part", 1)])
def test_a_second_end_while_going_on_keeps_the_parts(place, ends):
    _, said = place.run("put", BUCKET, str(place.source), KEY, ends=("upload_part", 4))
    code, said = place.run(*shlex.split(command(said))[1:], ends=ends)
    assert code == 1 and re.search(r"S3 keeps (the 3|any) parts it has", said), said
    assert place.go_on(said)[0] == 0 and [p["PartNumber"] for p in place.sent("upload_part")] == [4, 5]
    assert place.body() == BODY


# ------------------------------------------------------------------------------------------------ a big download

@ended
@pytest.mark.parametrize("at, kept", [(3, 4), (6, 16)])      # call 1 asks what the file is, 2 to 6 bring its ranges
def test_a_download_keeps_what_came(place, error, at, kept):
    place.put(KEY, body=BODY)
    code, said = place.run("get", "--profile", PROFILE, BUCKET, KEY, str(place.dest), ends=("get_object", at), error=error)
    assert code == 1 and f"after {kept} of 18 bytes" in said and "received so far were kept" in said, said
    assert not place.dest.exists()
    signs_in_with(said)
    code, said = place.go_on(said)
    assert code == 0 and place.dest.read_bytes() == BODY
    assert place.sent("get_object")[0]["Range"].startswith(f"bytes={kept}-")      # not from the beginning


def test_a_download_also_keeps_what_came_when_aws_turns_busy(place):
    place.put(KEY, body=BODY)
    code, said = place.run("get", BUCKET, KEY, str(place.dest), ends=("get_object", 4), error=SampleError("SlowDown"))
    assert code == 1 and "after 8 of 18 bytes" in said and "were kept" in said
    assert place.go_on(said)[0] == 0 and place.dest.read_bytes() == BODY


def test_a_download_s3_refuses_part_way_keeps_nothing(place):
    place.put(KEY, body=BODY)
    code, said = place.run("get", BUCKET, KEY, str(place.dest), ends=("get_object", 4), error=SampleError("AccessDenied"))
    assert code == 1 and "were kept" not in said and sorted(p.name for p in place.tmp.iterdir() if p.name != "state") == ["big file.bin"]


def test_a_download_keeps_its_options(place):
    [old] = place.put(KEY, body=BODY)
    place.put(KEY, body=b"newer")
    place.dest.write_bytes(b"mine")
    _, said = place.run("get", "--overwrite", "--version", old, BUCKET, KEY, str(place.dest), ends=("get_object", 3))
    assert place.dest.read_bytes() == b"mine"
    assert place.go_on(said)[0] == 0 and place.dest.read_bytes() == BODY


# ------------------------------------------------------------------------------------------------ a folder deleted

@ended
@pytest.mark.parametrize("at, gone", [(2, 3), (3, 6)])
def test_a_folder_delete_counts_what_went_and_goes_on(place, error, at, gone):
    place.put(*NAMES)
    code, said = place.run("rm", "--profile", PROFILE, "--folder", BUCKET, "in/", typed="in/\n", ends=("delete_objects", at), error=error)
    assert code == 1 and f"Deleted {gone} of 8 files in in/" in said, said
    assert f"Not deleted, as it stopped before them: {8 - gone} files." in said and "May or may not" not in said
    assert place.there() == NAMES[gone:]
    signs_in_with(said)
    undo = [re.search(r"To bring them back: (.+)", said)[1]]
    assert "keep both" in said
    code, said = place.go_on(said, typed="in/\n")      # it asks for the name again before it deletes
    assert code == 0 and f"Deleted {8 - gone} files" in said and place.there() == [] and "keep both" not in said
    undo.append(re.search(r"To bring them back: (.+)", said)[1])
    for line in undo:
        assert f"--profile '{PROFILE}'" in line and place.run(*shlex.split(line)[1:])[0] == 0
    assert place.there() == NAMES


@ended
@pytest.mark.parametrize("ends", [("list_object_versions", 2), ("get_bucket_versioning", 1), ("delete_objects", 1)])
def test_a_folder_delete_that_had_not_begun_says_nothing_was_deleted(place, monkeypatch, error, ends):
    monkeypatch.setattr(F, "PAGE_MAX", 5)       # the list of 8 files takes two pages
    place.put(*NAMES)
    code, said = place.run("rm", "--profile", PROFILE, "--folder", BUCKET, "in/", typed="in/\n", ends=ends, error=error)
    assert code == 1 and "Nothing was deleted." in said and "Undo note" not in said, said
    assert place.there() == NAMES and not list((place.tmp / "state").rglob("*.jsonl"))
    signs_in_with(said)
    assert place.go_on(said, typed="in/\n")[0] == 0 and place.there() == []


# ------------------------------------------------------------------------------------------------ many files brought back

@ended
@pytest.mark.parametrize("ends, back", [(("copy_object", 1), 0), (("copy_object", 4), 3), (("head_object", 6), None)])
def test_many_restores_count_what_is_back_and_go_on(place, error, ends, back):
    place.put(*NAMES)
    _, said = place.run("rm", "--folder", BUCKET, "in/", typed="in/\n")
    restore = shlex.split(re.search(r"To bring them back: (.+)", said)[1])[1:]
    code, said = place.run(*restore, "--profile", PROFILE, ends=ends, error=error)
    there = len(place.there())
    assert code == 1 and there == (there if back is None else back) and 0 <= there < 8
    assert f"Restored {there} of 8 files" in said and f"as it stopped before them: {8 - there} files." in said, said
    signs_in_with(said)
    code, said = place.go_on(said)
    assert code == 0 and place.there() == NAMES and f"Restored {8 - there} of 8 files" in said


@pytest.mark.parametrize("what", ["rm", "restore"])
def test_json_has_the_command_and_null_when_all_is_done(place, what):
    place.put(*NAMES)
    rm = ["rm", "--json", "--folder", "--confirm", "in/", BUCKET, "in/"]
    if what == "rm":
        argv, ends = rm, ("delete_objects", 2)
    else:
        done = json.loads(place.run(*rm)[1])
        assert done["carry_on"] is None
        argv, ends = ["restore", "--json", "--deleted", os.path.basename(done["undo_note"]), BUCKET], ("copy_object", 2)
    code, said = place.run(*argv, "--profile", PROFILE, ends=ends)
    doc = json.loads(said)
    assert code == 1 and doc["status"] == "partly" and doc["carry_on"].startswith(f"tw-s3 {what} ")
    signs_in_with(doc["stopped"])
    code, said = place.run(*shlex.split(doc["carry_on"])[1:], "--json", *(["--confirm", "in/"] if what == "rm" else []))
    assert code == 0 and json.loads(said)["carry_on"] is None


# ------------------------------------------------------------------------------------------------ one large copy

@ended
@pytest.mark.parametrize("ends", [("upload_part_copy", 1), ("upload_part_copy", 3), ("complete_multipart_upload", 1)])
@pytest.mark.parametrize("what", ["class", "restore"])
def test_a_copy_in_parts_leaves_the_file_and_says_its_parts_stay(place, error, ends, what):
    [old] = place.put(KEY, body=BODY)
    if what == "restore":
        place.put(KEY, body=b"newer")
    before, now = place.versions(), place.body()
    argv = ["class", "--apply", BUCKET, KEY, "STANDARD_IA"] if what == "class" else ["restore", BUCKET, KEY, old]
    code, said = place.run(argv[0], "--profile", PROFILE, *argv[1:], ends=ends, error=error)
    assert code == 1 and "The file is as it was." in said and (place.versions(), place.body()) == (before, now)
    if ends == ("upload_part_copy", 1):     # nothing to go on with, and no sign-in to clear it with
        assert "could not be cleared. They cost storage until they are: tw-s3 uploads" in said
    else:
        assert "which cost storage until the copy is finished" in said and "to carry on from there: tw-s3 " in said
    assert len(place.unfinished()) == 1
    signs_in_with(said)
    code, said = place.go_on(said)
    assert code == 0 and place.body() == BODY and len(place.versions()) == len(before) + 1, said
    if what == "class":
        assert place.raw.head_object(Bucket=BUCKET, Key=KEY)["StorageClass"] == "STANDARD_IA"


# ------------------------------------------------------------------------------------------------ the commands to copy

def test_a_small_change_that_did_not_happen_says_so(place):
    [old] = place.put("in/a.txt")
    for argv, method, nothing in (
            (["put", BUCKET, str(place.source), "in/b.txt", "--part-size", "5"], "create_multipart_upload", "Nothing was uploaded."),
            (["get", BUCKET, "in/a.txt", str(place.dest)], "get_object", "Nothing was downloaded."),
            (["rm", BUCKET, "in/a.txt", "--confirm", "in/a.txt"], "delete_object", "Nothing was deleted."),
            (["restore", BUCKET, "in/a.txt", old], "copy_object", "Nothing was changed."),
            (["class", "--apply", BUCKET, "in/a.txt", "GLACIER_IR"], "copy_object", "Nothing was changed.")):
        code, said = place.run(*argv, ends=(method, 1))
        assert code == 1 and nothing in said and command(said).startswith(f"tw-s3 {argv[0]} "), said
        assert place.there() == ["in/a.txt"] and not place.dest.exists()


@pytest.mark.skipif(MOTO, reason="boto3 itself looks the made-up profile up")
def test_the_profile_comes_from_the_environment_too_and_the_settings_file_is_kept(place, monkeypatch):
    mine = place.tmp / "my settings.toml"
    mine.write_text("")
    place.put(*NAMES)
    argv = ["rm", "--settings", str(mine), "--folder", BUCKET, "in/"]
    monkeypatch.setenv("AWS_PROFILE", "from-env")
    _, said = place.run(*argv, typed="in/\n", ends=("delete_objects", 2))
    signs_in_with(said, "from-env")
    assert command(said) == f"tw-s3 rm --folder --settings '{mine}' {BUCKET} in/"     # the environment still names it
    assert f"tw-s3 restore --deleted " in said and said.count(f"--settings '{mine}'") == 2
    monkeypatch.delenv("AWS_PROFILE")
    _, said = place.run(*argv, typed="in/\n", ends=("delete_objects", 2))
    assert "aws sso login --profile NAME)" in said       # no profile is known, so none is made up


def test_a_name_that_starts_with_a_dash_is_a_name_in_the_command_too(place):
    place.put("-in/1", "-in/2", "-in/3", "-in/4")
    _, said = place.run("rm", "--folder", "--", BUCKET, "-in/", typed="-in/\n", ends=("delete_objects", 2))
    assert command(said) == f"tw-s3 rm --folder -- {BUCKET} -in/"
    assert place.go_on(said, typed="-in/\n")[0] == 0
