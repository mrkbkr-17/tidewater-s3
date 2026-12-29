"""Deleting a folder: batches of at most 1,000, the answer for each file reported, and an undo note that names every file
that was or may have been deleted, whenever it stops.

Runs on the made-up files of sample mode, and on Moto in the extra run (TW_S3_TEST_MOTO=1), where real boto3 requests are
encoded and parsed. Offline either way.
"""

import errno
import io
import json
import os
import stat
from datetime import datetime, timezone

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError, ReadTimeoutError
from tidewater_toolkit.testing import ACCOUNT

from conftest import typed_in
from tidewater_s3 import files as F
from tidewater_s3 import many as M
from tidewater_s3.cli import main
from tidewater_s3.settings import Settings

from test_s3_round_trip import backend  # noqa: F401  (the fixture: Moto, or the sample with no network)

BUCKET = "example-many-files"
URL = "https://made-up.example.com"


def refused(code, status=403):
    return ClientError({"Error": {"Code": code, "Message": "made up"}, "ResponseMetadata": {"HTTPStatusCode": status}}, "DeleteObjects")


class Between:
    """The files client with S3's delete answers changed. hook(number of the batch, its names): an error to raise before
    it is sent, or {name: code} for the names S3 refuses (None: left out of the answer, though deleted)."""

    def __init__(self, inner, place):
        self.inner, self.place = inner, place

    def __getattr__(self, name):
        fn = getattr(self.inner, name)

        def call(**kw):
            self.place.calls.append((name, kw))
            if error := self.place.errors.get(name):
                raise error
            return fn(**kw)
        return call

    def delete_objects(self, **kw):
        names = [o["Key"] for o in kw["Delete"]["Objects"]]
        self.place.calls.append(("delete_objects", kw))
        said = self.place.hook(len(self.place.batches()), names) or {}
        send = [{"Key": k} for k in names if said.get(k, None) is None]
        answer = self.inner.delete_objects(**{**kw, "Delete": {**kw["Delete"], "Objects": send}}) if send else {}
        return {"Deleted": [d for d in answer.get("Deleted", []) if d["Key"] not in said],
                "Errors": [{"Key": k, "Code": c, "Message": "made up"} for k, c in said.items() if c]}


class Place:
    def __init__(self, files, raw, state):
        self.files, self.raw, self.state = files, raw, state
        self.calls, self.errors, self.hook = [], {}, lambda number, names: None
        real = files.client
        files.client = lambda service, region: Between(real(service, region), self) if service == "s3" else real(service, region)

    def batches(self):
        return [[o["Key"] for o in kw["Delete"]["Objects"]] for n, kw in self.calls if n == "delete_objects"]

    def put(self, *keys, body=b"x"):
        return [self.raw.put_object(Bucket=BUCKET, Key=k, Body=body)["VersionId"] for k in keys]

    def there(self, prefix=""):
        return {v["Key"] for v in self.versions(prefix) if v["IsLatest"]}

    def versions(self, prefix="", what="Versions"):
        found, marks = [], {}
        while True:
            page = self.raw.list_object_versions(Bucket=BUCKET, Prefix=prefix, **marks)
            found += page.get(what, [])
            if not page["IsTruncated"]:
                return found
            marks = {"KeyMarker": page["NextKeyMarker"],
                     **({"VersionIdMarker": page["NextVersionIdMarker"]} if page.get("NextVersionIdMarker") else {})}

    def run(self, *argv, typed=""):
        out, err = io.StringIO(), io.StringIO()
        code = main(list(argv), out=out, err=err, inp=typed_in(typed), files=self.files)
        return code, out.getvalue(), err.getvalue()

    def json(self, *argv):
        code, out, err = self.run(argv[0], "--json", *argv[1:])
        return code, json.loads(out)

    def rm(self, folder="in/"):
        return self.json("rm", BUCKET, folder, "--folder", "--confirm", folder)

    def notes(self):
        return sorted((self.state / M.FOLDER).glob("*")) if (self.state / M.FOLDER).exists() else []

    def outcomes(self, name=None):
        return {k: f["deleted"] for k, f in M.read_note(name or self.notes()[-1].name, str(self.state))["files"].items()}


@pytest.fixture
def place(backend, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TW_S3_STATE_DIR", str(tmp_path / "state"))
    if backend is None:
        import boto3
        raw = boto3.client("s3", region_name="us-east-1")
        raw.create_bucket(Bucket=BUCKET)
        raw.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
        files = F.FilesAccess(None, Settings())
    else:
        files = F.SampleFilesAccess(ACCOUNT, [BUCKET], datetime(2026, 12, 19, 4, 0, tzinfo=timezone.utc))
        raw = files.client("s3", "us-east-1")
        raw.files.clear()
    return Place(files, raw, tmp_path / "state")


@pytest.fixture
def small(monkeypatch):
    """Batches of 3, so a few files make several."""
    monkeypatch.setattr(M, "BATCH", 3)


def names(n, folder="in/"):
    return [f"{folder}{i:04d}.txt" for i in range(n)]


# ------------------------------------------------------------ batches, and all the way back

def test_more_than_1000_files_go_in_batches_and_all_come_back(place):
    inside, outside = names(2300) + ["in/deeper/a+b é & <c>.txt"], ["in-other/a.txt", "top.txt"]
    place.put(inside[0], body=b"older")
    place.put(*inside, *outside)
    code, doc = place.rm()
    assert code == 0 and doc["status"] == "deleted" and doc["deleted_count"] == doc["file_count"] == 2301
    assert (doc["failed"], doc["unclear"], doc["not_sent"], doc["stopped"]) == ([], [], 0, None)
    assert [len(b) for b in place.batches()] == [1000, 1000, 301] and M.BATCH == 1000
    assert all(set(o) == {"Key"} for n, kw in place.calls if n == "delete_objects" for o in kw["Delete"]["Objects"])
    assert all(kw["ExpectedBucketOwner"] == place.files.who()["account"] for n, kw in place.calls)
    assert place.there() == set(outside) and len(place.versions("in/")) == 2302      # every version is kept
    assert place.outcomes(doc["undo_note"]) == dict.fromkeys(inside, "yes")

    code, back = place.json("restore", BUCKET, "--deleted", os.path.basename(doc["undo_note"]))
    assert code == 0 and back["status"] == "restored" and back["restored_count"] == 2301 and back["failed"] == []
    assert place.there() == {*inside, *outside}
    assert place.raw.get_object(Bucket=BUCKET, Key=inside[0])["Body"].read() == b"x"      # the newest, not the older one


def test_files_deleted_before_are_left_out_and_a_second_run_finds_nothing(place, small):
    place.put(*names(2))
    place.raw.delete_object(Bucket=BUCKET, Key=names(1)[0])
    assert place.rm()[1]["file_count"] == 1
    code, doc = place.rm()
    assert code == 1 and "There is no file in the folder in/" in doc["message"]
    assert len(place.versions("in/", "DeleteMarkers")) == 2 and len(place.notes()) == 1


def test_progress_and_the_way_back_are_said(place, small):
    place.put(*names(7))
    code, out, err = place.run("rm", BUCKET, "in", "--folder", typed="in/\n")
    assert code == 0 and "Delete everything in the folder in/" in out and "7 files" in out
    assert "3 of 7 files done." in err and "7 of 7 files done." in err
    note = place.notes()[0]
    assert str(note) in out and f"tw-s3 restore --deleted {note.name} {BUCKET}" in out
    code, out, _ = place.run("restore", BUCKET, "--deleted", str(note))
    assert code == 0 and "Restored 7 of 7 files" in out


# ------------------------------------------------------------ what S3 says of each file

def test_each_file_s3_refuses_is_named_and_the_others_go(place, small):
    place.put(*names(8))
    bad = {"in/0001.txt": "AccessDenied", "in/0004.txt": "InternalError", "in/0005.txt": None}
    place.hook = lambda number, batch: {k: c for k, c in bad.items() if k in batch}
    code, doc = place.rm()
    assert code == 1 and doc["status"] == "partly" and doc["deleted_count"] == 5 and doc["not_sent"] == 0
    assert [(f["key"], f["code"]) for f in doc["failed"]] == [("in/0001.txt", "AccessDenied")]
    assert {f["key"]: f["code"] for f in doc["unclear"]} == {"in/0004.txt": "InternalError", "in/0005.txt": M.NO_ANSWER}
    assert all(f["reason"] and "made up" not in f["reason"] for f in doc["failed"] + doc["unclear"])
    assert len(place.batches()) == 3                                # the ones after it went on
    said = place.outcomes()
    assert said["in/0001.txt"] == "no" and said["in/0004.txt"] == said["in/0005.txt"] == "unknown"
    assert sorted(said) == names(8)

    # 0004 was not deleted after all: it is left as it is, and 0005, which was, comes back.
    code, back = place.json("restore", BUCKET, "--deleted", place.notes()[0].name)
    assert code == 0 and (back["restored_count"], back["there_count"]) == (6, 1) and place.there() == set(names(8))
    assert len(place.versions("in/0001.txt")) == len(place.versions("in/0004.txt")) == 1


def test_the_text_names_the_refused_files_and_stays_short(place):
    place.put(*names(30))
    place.hook = lambda number, batch: dict.fromkeys(batch[:25], "AccessDenied")
    code, out, _ = place.run("rm", BUCKET, "in/", "--folder", "--confirm", "in/")
    assert code == 1 and "Deleted 5 of 30 files" in out and "S3 refused 25 files:" in out
    assert "in/0000.txt: Your own sign-in may not do that here." in out and "in/0020.txt" not in out and "and 5 more (--json" in out
    assert "The same command again" in out


def test_every_file_refused_leaves_no_note(place):
    place.put(*names(2))
    place.hook = lambda number, batch: dict.fromkeys(batch, "AccessDenied")
    code, doc = place.rm()
    assert code == 1 and doc["status"] == "not-deleted" and len(doc["failed"]) == 2 and doc["undo_note"] is None
    assert place.notes() == []


# ------------------------------------------------------------ a whole batch fails

@pytest.mark.parametrize("error, maybe", [
    (ReadTimeoutError(endpoint_url=URL), True), (refused("InternalError", 500), True), (KeyboardInterrupt(), True),
    (RuntimeError("an answer that cannot be read"), True),
    (EndpointConnectionError(endpoint_url=URL), False), (refused("ExpiredToken", 400), False), (refused("SlowDown", 503), False)])
def test_a_batch_without_a_clear_answer_stops_the_run_and_is_not_sent_again(place, small, error, maybe):
    place.put(*names(8))

    def hook(number, batch):
        if number == 2:
            raise error
    place.hook = hook
    code, doc = place.rm()
    assert code == 1 and doc["status"] == "partly" and doc["deleted_count"] == 3 and doc["stopped"]
    assert len(place.batches()) == 2
    assert [f["key"] for f in doc["unclear"]] == (names(6)[3:] if maybe else []) and doc["not_sent"] == (2 if maybe else 5)
    said = place.outcomes()
    assert list(said) == names(6) and [said[k] for k in names(6)[3:]] == ["unknown" if maybe else "no"] * 3
    place.hook = lambda number, batch: None
    assert place.rm()[1]["deleted_count"] == 5 and place.there() == set()       # the same command again does the rest
    for note in place.notes():
        assert place.json("restore", BUCKET, "--deleted", str(note))[0] == 0
    assert place.there() == set(names(8))


def test_a_first_batch_that_is_refused_changes_nothing_and_leaves_no_note(place):
    place.put(*names(2))

    def hook(number, batch):
        raise refused("AccessDenied")
    place.hook = hook
    code, doc = place.rm()
    assert code == 1 and doc["status"] == "error" and "Nothing was changed" in doc["message"]
    assert place.there() == set(names(2)) and place.notes() == []


def test_it_stops_when_versioning_is_turned_off_meanwhile(place, small, monkeypatch):
    place.put(*names(5))
    real = Between.delete_objects
    monkeypatch.setattr(Between, "delete_objects", lambda self, **kw: {
        "Deleted": [{"Key": d["Key"]} for d in real(self, **kw)["Deleted"]]})
    code, doc = place.rm()
    assert code == 1 and "versioning may have been turned off" in doc["stopped"] and doc["not_sent"] == 2


# ------------------------------------------------------------ the undo note is whole

def test_the_note_names_a_batch_before_it_is_sent(place, small):
    place.put(*names(5))
    seen = []
    place.hook = lambda number, batch: seen.append((batch, place.outcomes()))
    versions = {v["Key"]: v["VersionId"] for v in place.versions("in/")}
    place.rm()
    assert [list(said)[-len(batch):] == batch and {said[k] for k in batch} == {"unknown"} for batch, said in seen] == [True, True]
    note = M.read_note(str(place.notes()[0]), "")
    assert {k: f["version_id"] for k, f in note["files"].items()} == versions and note["count"] == 5
    if os.name != "nt":
        assert stat.S_IMODE(place.notes()[0].stat().st_mode) == 0o600


def test_a_killed_run_leaves_a_note_that_brings_the_files_back(place, small):
    class Killed(BaseException):
        pass
    place.put(*names(5))

    def hook(number, batch):
        if number == 2:
            place.raw.delete_object(Bucket=BUCKET, Key=batch[0])     # S3 had begun
            raise Killed
    place.hook = hook
    with pytest.raises(Killed):
        place.rm()
    [note] = place.notes()
    assert set(place.outcomes().values()) == {"yes", "unknown"} and len(place.outcomes()) == 5
    with note.open("ab") as f:
        f.write(b'{"answered":[{"key":"in/00')                       # the last line was cut short
    code, back = place.json("restore", BUCKET, "--deleted", note.name)
    assert code == 0 and (back["restored_count"], back["there_count"]) == (4, 1) and place.there() == set(names(5))


@pytest.mark.parametrize("at", [1, 2, 3])
def test_a_note_that_cannot_be_written_stops_before_the_next_batch(place, small, monkeypatch, at):
    """1: the first line, 2: before the first batch, 3: the answers of the first batch."""
    place.put(*names(5))
    real, count = os.fsync, []

    def full(fd):
        count.append(fd)
        if len(count) >= at:
            raise OSError(errno.ENOSPC, "No space left on device", "made-up-note")
        real(fd)
    monkeypatch.setattr(M.os, "fsync", full)
    code, doc = place.rm()
    assert code == 1 and len(place.batches()) == (1 if at == 3 else 0)
    assert len(place.there()) == (2 if at == 3 else 5) and len(place.notes()) == (1 if at == 3 else 0)
    assert "the disk is full" in (doc["message"] if at == 1 else doc["stopped"])


def test_two_runs_in_one_second_write_two_notes(place, monkeypatch):
    monkeypatch.setattr(M.time, "strftime", lambda *a: "20261219T040000Z")
    place.put("in/a", "out/b")
    assert place.rm("in/")[1]["undo_note"] != place.rm("out/")[1]["undo_note"] and len(place.notes()) == 2


def test_a_damaged_or_wrong_note_is_refused_and_changes_nothing(place, small, tmp_path):
    place.put(*names(4))
    place.rm()
    good = place.notes()[0].read_bytes().splitlines(keepends=True)
    other = tmp_path / "note.jsonl"

    def says(words, data):
        other.write_bytes(data)
        code, doc = place.json("restore", BUCKET, "--deleted", str(other))
        assert code == 1 and words in doc["message"], doc
        assert place.there() == set()
    says("line 2 is not whole", good[0] + b"{cut\n" + b"".join(good[2:]))
    says("does not hold what it should", good[0] + b"".join(good[2:]))           # the batch's names are gone
    says("does not hold what it should", good[0] + good[1] + good[1])
    says("does not hold what it should", good[0] + b"[1]\n")
    says("not an undo note", b"".join(good[1:]))
    says("not an undo note", b"")
    says("upgrade tw-s3", good[0].replace(b'"version":1', b'"version":2'))
    says("for the bucket another-bucket", good[0].replace(BUCKET.encode(), b"another-bucket") + b"".join(good[1:]))
    says("in another account", good[0].replace(place.files.who()["account"].encode(), b"another-account") + b"".join(good[1:]))
    says("names no file", good[0])
    assert "There is no undo note" in place.json("restore", BUCKET, "--deleted", "nothing-here")[1]["message"]


# ------------------------------------------------------------ bringing back

def test_a_file_put_there_since_is_left_and_failures_are_named(place, small):
    place.put(*names(5))
    place.rm()
    place.put(names(5)[0], body=b"newer")
    [gone] = [v["VersionId"] for v in place.versions(names(5)[1])]
    if place.files.__class__ is F.SampleFilesAccess:
        place.raw.files[(BUCKET, names(5)[1])].pop(0)
    else:
        place.raw.delete_object(Bucket=BUCKET, Key=names(5)[1], VersionId=gone)
    code, doc = place.json("restore", BUCKET, "--deleted", place.notes()[0].name)
    assert code == 1 and doc["status"] == "partly" and (doc["restored_count"], doc["there_count"]) == (3, 1)
    assert [f["key"] for f in doc["failed"]] == [names(5)[1]] and "has no version" in doc["failed"][0]["reason"]
    assert place.raw.get_object(Bucket=BUCKET, Key=names(5)[0])["Body"].read() == b"newer"


def test_a_restore_that_is_cut_stops_and_goes_on_when_run_again(place, monkeypatch):
    monkeypatch.setattr(F, "COPY_AT_ONCE", 1)
    place.put(*names(5))
    place.rm()
    place.errors["copy_object"] = EndpointConnectionError(endpoint_url=URL)
    code, doc = place.json("restore", BUCKET, "--deleted", place.notes()[0].name)
    assert code == 1 and doc["status"] == "not-restored" and doc["not_sent"] == 5 and "Check the network" in doc["stopped"]
    assert sum(n == "copy_object" for n, _ in place.calls) == 1
    code, out, _ = place.run("restore", BUCKET, "--deleted", place.notes()[0].name)
    assert code == 1 and "Stopped early." in out and "goes on with the rest" in out
    place.errors.clear()
    assert place.json("restore", BUCKET, "--deleted", place.notes()[0].name)[1]["restored_count"] == 5


@pytest.mark.parametrize("more", [["KEY"], ["KEY", "VERSION"]])
def test_restore_takes_a_file_or_a_note_not_both(place, more):
    for argv in (["restore", BUCKET, *more, "--deleted", "n"], ["restore", BUCKET, *more[:1]], ["restore", BUCKET]):
        with pytest.raises(SystemExit) as e:
            place.run(*argv)
        assert e.value.code == 2


# ------------------------------------------------------------ what is refused before anything is sent

def test_the_folders_name_is_typed_back(place):
    place.put(*names(2))
    for typed, words in (("\n", "Stopped: nothing was deleted"), ("out/\n", "is not in/")):
        code, out, err = place.run("rm", BUCKET, "in/", "--folder", typed=typed)
        assert code == 1 and words in out + err
    assert place.run("rm", BUCKET, "in/", "--folder", "--json")[0] == 1
    assert place.run("rm", BUCKET, "in/", "--folder", "--confirm", "in/0000.txt")[0] == 1
    assert place.batches() == [] and place.notes() == []


@pytest.mark.parametrize("folder", ["", "/"])
def test_the_whole_bucket_is_not_a_folder(place, folder):
    place.put("a.txt")
    code, doc = place.json("rm", BUCKET, folder, "--folder", "--confirm", folder)
    assert code == 1 and "tw-s3 empty" in doc["message"] and place.there() == {"a.txt"}


def test_for_good_never_takes_a_folder(place):
    place.put(*names(1))
    code, doc = place.json("rm", BUCKET, "in/", "--folder", "--for-good", "--confirm", "in/")
    assert code == 1 and "one file at a time" in doc["message"] and place.there() == set(names(1))


@pytest.mark.parametrize("status, words", [("Suspended", "paused"), (None, "off")])
def test_it_is_refused_where_versioning_is_not_on(place, monkeypatch, status, words):
    place.put(*names(2))
    monkeypatch.setattr(Between, "get_bucket_versioning", lambda self, **kw: {"Status": status} if status else {}, raising=False)
    code, doc = place.rm()
    assert code == 1 and f"Versioning is {words}" in doc["message"] and place.batches() == []


def test_versioning_that_cannot_be_read_needs_an_id_on_every_file(place, monkeypatch):
    place.put(*names(2))
    place.errors["get_bucket_versioning"] = refused("AccessDenied")
    real = Between.__getattr__

    def listed(self, name):
        fn = real(self, name)
        if name != "list_object_versions":
            return fn
        return lambda **kw: {**(page := fn(**kw)), "Versions": [{**v, "VersionId": "null"} for v in page["Versions"]]}
    with monkeypatch.context() as m:
        m.setattr(Between, "__getattr__", listed)
        code, doc = place.rm()
        assert code == 1 and "no version ID" in doc["message"] and place.batches() == []
    assert place.rm()[0] == 0


def test_a_listing_that_repeats_a_page_is_refused(place, monkeypatch):
    place.put(*names(2))
    monkeypatch.setattr(Between, "list_object_versions", lambda self, **kw: {
        "Versions": [], "IsTruncated": True, "NextKeyMarker": "in/a"}, raising=False)
    code, doc = place.rm()
    assert code == 1 and "same page" in doc["message"] and place.batches() == []


def test_names_a_batch_cannot_hold_go_one_by_one(place):
    odd = ["in/line\nbreak", "in/tab\there"]
    place.put(*odd, "in/plain")
    code, doc = place.rm()
    assert code == 0 and doc["deleted_count"] == 3 and place.batches() == [["in/plain"]]
    assert sorted(kw["Key"] for n, kw in place.calls if n == "delete_object") == odd
    assert place.there() == set() and set(place.outcomes()) == {*odd, "in/plain"}


def test_sample_mode_writes_no_note(tmp_path, monkeypatch):
    monkeypatch.setenv("TW_S3_STATE_DIR", str(tmp_path / "state"))
    out = io.StringIO()
    code = main(["rm", "crm-prod-use1-k3x9", "reports/", "--folder", "--confirm", "reports/", "--sample"], out=out, err=io.StringIO())
    assert code == 0 and "No undo note is written" in out.getvalue() and not (tmp_path / "state" / M.FOLDER).exists()


def test_a_folder_that_may_not_be_listed_never_becomes_another_one():
    from tidewater_s3 import many

    class Files:
        def list_object_versions(self, Prefix, **kw):
            if Prefix.startswith("/"):
                raise refused("AccessDenied")
            return {"Versions": [{"Key": "reports/a.csv", "VersionId": "1", "IsLatest": True, "Size": 1}]}

        def get_bucket_versioning(self, **kw):
            return {"Status": "Enabled"}

    with pytest.raises(Exception) as e:
        many.find(Files(), "b", "111122223333", "/reports/")
    assert "AccessDenied" in str(e.value)
