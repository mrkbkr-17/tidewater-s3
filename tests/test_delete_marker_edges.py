"""Delete markers said plainly: a bucket or folder where every file is deleted, a file whose newest version is a marker, a
marker's own ID, and previews that count what is deleted already.

Offline: on the made-up files of sample mode, and the ones that take `store` on Moto too (TW_S3_TEST_MOTO=1).
"""

import shlex
from datetime import datetime, timedelta, timezone

import pytest
from tidewater_toolkit.testing import ACCOUNT

from tidewater_s3 import files as F
from tidewater_s3 import many as MANY
from tidewater_s3.sample import SampleError

from test_directory_coverage import check, world
from test_files import BUCKET
from test_s3_round_trip import backend  # noqa: F401  (the fixture: Moto, or the sample with no network)
from test_versioned_objects import KEY, ids, ok, row, store, tw  # noqa: F401  (store is a fixture)

NOW = datetime(2026, 12, 22, 6, 0, tzinfo=timezone.utc)
MEANS = "A delete marker only says that the file was deleted then"


def rm(files, key=KEY):
    return ok(files, "rm", BUCKET, key, "--confirm", key)["delete_marker"]


def command(text, before):
    """The tw-s3 command that follows these words, as the words a shell would pass."""
    assert before in text, text
    return shlex.split(text.partition(before)[2].splitlines()[0].partition(" (all of them")[0])


@pytest.fixture
def made():
    access = F.SampleFilesAccess(ACCOUNT, [BUCKET], NOW)
    raw = access.client("s3", "us-east-1")
    raw.files.clear()
    return access, raw


def put(raw, *keys, body=b"x"):
    return [raw.put_object(Bucket=BUCKET, Key=k, Body=body)["VersionId"] for k in keys]


# ------------------------------------------------------------ listings

def test_a_bucket_whose_files_are_all_deleted_is_not_just_empty(made):
    files, raw = made
    assert ok(files, "files", BUCKET)["only_deleted"] is False
    assert "still keeps" not in tw(files, "files", BUCKET)[1]
    put(raw, KEY)
    assert ok(files, "files", BUCKET)["only_deleted"] is None         # something is listed: not asked
    rm(files)
    doc = ok(files, "files", BUCKET)
    assert (doc["files"], doc["folders"], doc["count"], doc["only_deleted"]) == ([], [], 0, True)
    text = tw(files, "files", BUCKET)[1]
    assert "(empty)" in text and "No file is here now, but S3 still keeps something of files deleted from here" in text
    code, out, _ = tw(files, *command(text, "To see them: tw-s3 "))
    assert code == 0 and "notes/" in out


def test_a_folder_whose_files_are_all_deleted(store):  # noqa: F811
    store.put(b"one")
    rm(store.files)
    doc = ok(store.files, "files", BUCKET, "notes")
    assert doc["files"] == [] and doc["only_deleted"] is True
    seen = tw(store.files, *command(tw(store.files, "files", BUCKET, "notes")[1], "To see them: tw-s3 "))[1]
    assert "1 version, 1 delete marker  deleted" in seen and MEANS in seen
    assert "Every file listed here is deleted, so without --versions none of them is shown." in seen
    assert f"To bring a deleted file back: tw-s3 restore {BUCKET} KEY VERSION" in seen


def test_a_folder_with_its_own_marker_file_and_deleted_files(made):
    files, raw = made
    put(raw, "new/", body=b"")
    assert ok(files, "files", BUCKET, "new")["only_deleted"] is False     # the folder's own empty file is no deleted one
    put(raw, "new/a.txt")
    rm(files, "new/a.txt")
    doc = ok(files, "files", BUCKET, "new")
    assert doc["only_deleted"] is True and doc["folder_marker"]["key"] == "new/"


def test_a_search_or_a_later_page_does_not_ask(made, monkeypatch):
    files, raw = made
    put(raw, KEY)
    rm(files)
    monkeypatch.setattr(raw, "list_object_versions", lambda **kw: pytest.fail("asked"))
    assert F.list_files(raw, BUCKET, ACCOUNT, search="zzz")["only_deleted"] is None
    assert F.list_files(raw, BUCKET, ACCOUNT, after="made-up-next:zzz")["only_deleted"] is None
    assert F.list_files(F.Agreed(raw), BUCKET, ACCOUNT)["only_deleted"] is None


def test_a_sign_in_that_may_not_list_versions_sees_the_plain_words(made, monkeypatch):
    files, raw = made
    put(raw, KEY)
    rm(files)

    def denied(**kw):
        raise SampleError("AccessDenied")
    monkeypatch.setattr(raw, "list_object_versions", denied)
    assert ok(files, "files", BUCKET)["only_deleted"] is None
    assert "(empty)" in tw(files, "files", BUCKET)[1]
    code, _, err = tw(files, "get", BUCKET, KEY)
    assert code == 1 and "or it was deleted" in err


def test_a_marker_under_newer_versions_is_explained_without_calling_the_file_deleted(store):  # noqa: F811
    store.put(b"one")
    rm(store.files)
    store.put(b"two")
    text = tw(store.files, "files", BUCKET, "notes", "--versions")[1]
    assert MEANS in text and "To bring a deleted file back" not in text and "Every file listed" not in text


def test_versions_without_a_marker_say_nothing_of_one(store):  # noqa: F811
    store.put(b"one")
    assert MEANS not in tw(store.files, "files", BUCKET, "notes", "--versions")[1]


def test_the_files_card_says_it_too(made, tmp_path):
    files, raw = made
    put(raw, KEY)
    tool = world(tmp_path, check())

    def words(prefix):
        return str(tool._files_list(BUCKET, raw, ACCOUNT, prefix, {}, example=True))
    assert "still keeps" not in words("") + words("nothing/")
    rm(files)
    assert "This bucket is empty. No file is here now, but S3 still keeps" in words("")
    assert "This folder is empty. No file is here now, but S3 still keeps" in words("notes/")


# ------------------------------------------------------------ a file whose newest version is a marker

@pytest.mark.parametrize("argv, nothing", [
    (["get", BUCKET, KEY], "Nothing was downloaded."), (["link", BUCKET, KEY], "No link was made."),
    (["rm", BUCKET, KEY, "--confirm", KEY], "Nothing was changed."), (["class", BUCKET, KEY, "STANDARD_IA"], "Nothing was changed.")])
def test_a_deleted_file_is_said_to_be_deleted_with_the_way_back(store, tmp_path, monkeypatch, argv, nothing):  # noqa: F811
    monkeypatch.chdir(tmp_path)
    store.put(b"one")
    second = store.put(b"two")
    rm(store.files)
    code, out, err = tw(store.files, *argv)
    assert code == 1 and not out and not list(tmp_path.iterdir())
    assert f"There is no file {KEY} in {BUCKET} now: it is deleted already, since " in err and nothing in err
    assert ("add --version" in err) == (argv[0] in ("get", "link"))
    back = command(err, "bring it back with: tw-s3 ")
    assert back[:4] == ["restore", BUCKET, KEY, second]
    assert len(ids(row(store.files))) == 3                             # nothing was added by the refusal
    assert tw(store.files, *back)[0] == 0
    ok(store.files, "get", BUCKET, KEY, str(tmp_path / "back"))
    assert (tmp_path / "back").read_bytes() == b"two"


def test_a_file_that_was_never_there_keeps_its_words(store):  # noqa: F811
    store.put(b"one", KEY + ".bak")
    rm(store.files, KEY + ".bak")                                      # another file's marker is not this one's
    for argv in (["get", BUCKET, KEY], ["link", BUCKET, KEY], ["rm", BUCKET, KEY, "--confirm", KEY]):
        code, _, err = tw(store.files, *argv)
        assert code == 1 and f"There is no file {KEY} in {BUCKET}" in err and "deleted already, since" not in err


def test_only_markers_left_offers_no_command(made):
    files, raw = made
    raw.files[(BUCKET, KEY)] = [F._SampleVersion("m1", None, NOW)]
    code, _, err = tw(files, "get", BUCKET, KEY)
    assert code == 1 and "Only delete markers are left of this file" in err
    assert "tw-s3 restore" not in err and "add --version" not in err


def test_a_first_page_of_only_markers_does_not_say_nothing_is_left(made, monkeypatch):
    files, raw = made
    page = {"IsTruncated": True, "Versions": [], "DeleteMarkers": [
        {"Key": KEY, "VersionId": f"m{n}", "IsLatest": n == 0, "LastModified": NOW - timedelta(hours=n)} for n in range(3)]}
    monkeypatch.setattr(raw, "list_object_versions", lambda **kw: page)
    for argv in (["get", BUCKET, KEY], ["restore", BUCKET, KEY, "m1"], ["get", BUCKET, KEY, "--version", "m1"]):
        code, _, err = tw(files, *argv)
        assert code == 1 and "Only delete markers are left" not in err and "take the ID of one with a size" in err, err


@pytest.mark.parametrize("verb, nothing", [("get", "Nothing was downloaded."), ("link", "No link was made.")])
def test_a_markers_own_id_names_the_version_to_take(store, tmp_path, monkeypatch, verb, nothing):  # noqa: F811
    monkeypatch.chdir(tmp_path)
    first = store.put(b"one")
    marker = rm(store.files)
    code, _, err = tw(store.files, verb, BUCKET, KEY, "--version", marker)
    assert code == 1 and f"{marker} is a delete marker of {KEY}" in err and nothing in err
    assert f"use --version {first} (all of them" in err
    assert tw(store.files, verb, BUCKET, KEY, "--version", first)[0] == 0


# ------------------------------------------------------------ previews

def test_the_rm_preview_and_answer_give_the_command_that_brings_it_back(store):  # noqa: F811
    version = store.put(b"one")
    code, out, _ = tw(store.files, "rm", BUCKET, KEY, typed=KEY + "\n")
    assert code == 0
    assert out.count(f"tw-s3 restore {BUCKET} {KEY} {version}") == 2     # before it is typed back, and after
    assert tw(store.files, "restore", BUCKET, KEY, version)[0] == 0
    assert not row(store.files)["deleted"]


@pytest.mark.parametrize("n, said", [(0, None), (1, "1 file in it is deleted already; this leaves it as it is"),
                                     (2, "2 files in it are deleted already; this leaves them as they are")])
def test_the_folder_preview_sets_apart_what_is_deleted_already(made, n, said):
    files, raw = made
    put(raw, "in/a", "in/b", "in/c")
    for key in ("in/a", "in/b")[:n]:
        rm(files, key)
    gone = []
    folder, found = MANY.find(raw, BUCKET, ACCOUNT, "in", gone)
    assert len(gone) == n and len(found) == 3 - n
    code, out, _ = tw(files, "rm", BUCKET, "in", "--folder", typed="\n")
    assert code == 1 and "nothing was deleted" in out
    assert (said in out) if said else ("deleted already" not in out)


def test_a_folder_of_only_deleted_files(made):
    files, raw = made
    put(raw, "in/a", "in/b")
    rm(files, "in/a"), rm(files, "in/b")
    code, _, err = tw(files, "rm", BUCKET, "in", "--folder", "--confirm", "in")
    assert code == 1 and f"There is no file in the folder in/ of {BUCKET} now: 2 files in it are deleted already" in err
    code, out, _ = tw(files, *command(err, "brought back: tw-s3 "))
    assert code == 0 and out.count("  deleted (restore") == 2
    assert all(len(v) == 2 for v in raw.files.values())


# ------------------------------------------------------------ the stand-in answers as S3 does

def test_the_stand_in_answers_for_markers_as_s3_does(made):
    _, raw = made
    put(raw, KEY)
    marker = raw.delete_object(Bucket=BUCKET, Key=KEY)["VersionId"]
    for call in (raw.head_object, raw.get_object):
        with pytest.raises(SampleError) as e:
            call(Bucket=BUCKET, Key=KEY, VersionId=marker)
        assert e.value.response["Error"]["Code"] == "MethodNotAllowed"
        with pytest.raises(SampleError) as e:
            call(Bucket=BUCKET, Key=KEY)
        assert e.value.response["Error"]["Code"] == "NoSuchKey"
    assert raw.delete_object(Bucket=BUCKET, Key=KEY)["DeleteMarker"]                 # a second marker
    assert raw.delete_object(Bucket=BUCKET, Key="never/there")["DeleteMarker"]
    assert [v.body for v in raw.files[(BUCKET, KEY)]] == [b"x", None, None]
