"""Buckets with versioning paused (suspended) or never turned on: versions without an ID (null), old versions kept,
delete markers. They list, delete, restore, change class, count old versions and plan emptying as S3 does then, said
plainly, and nothing that would be lost for good goes without --for-good.

While versioning is paused S3 writes every upload, copy and delete marker as the version "null", which takes the place of
the file's version "null" there was (S3 keeps at most one), for good; versions with an ID of their own stay. Offline
only, on the made-up files of the stand-in AWS (`SampleFiles`): no network, no Moto.
"""

from __future__ import annotations

import io
import json
from datetime import datetime, timedelta, timezone

import pytest
from tidewater_toolkit.testing import ACCOUNT

from conftest import FakeAws, owner, stub_describe, typed_in
from tidewater_s3 import files as F
from tidewater_s3 import many as MANY
from tidewater_s3 import old_versions as OLD
from tidewater_s3.cli import main
from tidewater_s3.empty import OFF_NOTE, PAUSED_NOTE, plan_empty
from tidewater_s3.recipe import BucketRequest, build_plan
from tidewater_s3.sample import SampleError
from tidewater_s3.settings import Settings

BUCKET = "example-paused"
NOW = datetime(2026, 12, 21, 12, tzinfo=timezone.utc)
RAW_WORDS = ("NoSuchKey", "NoSuchVersion", "InvalidArgument", "Traceback", "null version")


def made():
    """The stand-in AWS with one empty bucket, versioning on."""
    access = F.SampleFilesAccess(ACCOUNT, [BUCKET], NOW - timedelta(days=10))
    raw = access.client("s3", "us-east-1")
    raw.files.clear()
    return access, raw


def put(raw, key: str, body: bytes) -> str:
    """An upload a little later than the one before, so the newest is plain to see."""
    raw.now += timedelta(hours=1)
    return raw.put_object(Bucket=BUCKET, Key=key, Body=body).get("VersionId", "")


def pause(raw, on: bool = False) -> None:
    raw.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled" if on else "Suspended"})


def ids(raw, key: str) -> list[tuple[str, bytes | None]]:
    """The file's versions and delete markers, oldest first, as (ID, bytes; None for a marker)."""
    return [(v.version_id, v.body) for v in raw.files.get((BUCKET, key), [])]


def paused_bucket():
    """kept.csv: two versions with an ID, written before the pause. now.csv: an ID'd version under a version without an
    ID (written during the pause). older.csv: a version without an ID under one with an ID (paused, on again, paused)."""
    access, raw = made()
    put(raw, "r/kept.csv", b"kept one")
    put(raw, "r/kept.csv", b"kept two")
    put(raw, "r/now.csv", b"before")
    put(raw, "r/older.csv", b"o1")
    pause(raw)
    put(raw, "r/older.csv", b"older null")
    pause(raw, on=True)
    put(raw, "r/older.csv", b"o3 with id")
    pause(raw)
    put(raw, "r/now.csv", b"written while paused")
    return access, raw


def run(access, *argv, typed: str = ""):
    out, err = io.StringIO(), io.StringIO()
    code = main(list(argv), out=out, err=err, inp=typed_in(typed), files=access)
    return code, out.getvalue(), err.getvalue()


def ok(access, *argv, typed: str = "") -> str:
    code, out, err = run(access, *argv, typed=typed)
    assert code == 0, (argv, out, err)
    assert not any(w in out + err for w in RAW_WORDS), out + err
    return out


def refused(access, *argv, typed: str = "") -> str:
    code, out, err = run(access, *argv, typed=typed)
    assert code == 1, (argv, code, out, err)
    assert not any(w in err for w in RAW_WORDS), err
    return " ".join(err.split())


def said(text: str) -> str:
    return " ".join(text.split())


# ------------------------------------------------------------------ the stand-in AWS answers as S3 does

def test_paused_uploads_are_the_version_null_and_take_the_place_of_the_last_one():
    _, raw = made()
    first = put(raw, "a.txt", b"one")
    pause(raw)
    assert put(raw, "a.txt", b"two") == "null"
    assert put(raw, "a.txt", b"three") == "null"
    assert ids(raw, "a.txt") == [(first, b"one"), ("null", b"three")]
    assert raw.get_bucket_versioning(Bucket=BUCKET) == {"Status": "Suspended"}


def test_a_paused_delete_is_a_marker_without_an_id_that_replaces_the_version_null():
    _, raw = made()
    first = put(raw, "a.txt", b"one")
    pause(raw)
    put(raw, "a.txt", b"two")
    answer = raw.delete_object(Bucket=BUCKET, Key="a.txt")
    assert answer == {"VersionId": "null", "DeleteMarker": True}
    assert ids(raw, "a.txt") == [(first, b"one"), ("null", None)]
    listed = raw.list_object_versions(Bucket=BUCKET, Prefix="a.txt")
    assert [m["VersionId"] for m in listed["DeleteMarkers"]] == ["null"]
    assert [(v["VersionId"], v["IsLatest"]) for v in listed["Versions"]] == [(first, False)]


def test_on_again_after_a_pause_keeps_the_version_null_as_an_old_one():
    _, raw = made()
    pause(raw)
    put(raw, "a.txt", b"null one")
    pause(raw, on=True)
    newer = put(raw, "a.txt", b"with id")
    assert newer.startswith("new") and ids(raw, "a.txt") == [("null", b"null one"), (newer, b"with id")]


def test_a_bucket_never_versioned_answers_without_ids_and_deletes_for_good():
    _, raw = made()
    raw.versioning[BUCKET] = ""
    assert raw.get_bucket_versioning(Bucket=BUCKET) == {}
    assert "VersionId" not in raw.put_object(Bucket=BUCKET, Key="a.txt", Body=b"one")
    raw.put_object(Bucket=BUCKET, Key="a.txt", Body=b"two")
    assert "VersionId" not in raw.head_object(Bucket=BUCKET, Key="a.txt")
    assert [v["VersionId"] for v in raw.list_object_versions(Bucket=BUCKET)["Versions"]] == ["null"]
    assert raw.delete_object(Bucket=BUCKET, Key="a.txt") == {}
    assert (BUCKET, "a.txt") not in raw.files


def test_the_stand_in_takes_only_on_or_paused():
    _, raw = made()
    with pytest.raises(SampleError):
        raw.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Off"})
    assert raw.get_bucket_versioning(Bucket=BUCKET) == {"Status": "Enabled"}


def test_a_paused_batch_delete_answers_markers_without_an_id():
    _, raw = made()
    put(raw, "a.txt", b"one")
    pause(raw)
    answer = raw.delete_objects(Bucket=BUCKET, Delete={"Objects": [{"Key": "a.txt"}]})
    assert answer == {"Deleted": [{"Key": "a.txt", "DeleteMarker": True, "DeleteMarkerVersionId": "null"}]}


# ------------------------------------------------------------------ files --versions

def test_versions_list_null_and_say_what_it_is():
    access, _ = paused_bucket()
    out = ok(access, "files", BUCKET, "r/", "--versions")
    assert "      null  " in out and "(current)" in out
    assert F.NULL_LISTED in out
    assert "the next upload, copy or delete of that file replaces it for good" in said(out)


def test_versions_without_a_null_say_nothing_of_it():
    access, raw = made()
    put(raw, "a.txt", b"one")
    out = ok(access, "files", BUCKET, "--versions")
    assert F.NULL_LISTED not in out
    assert F.NULL_LISTED not in ok(access, "files", BUCKET)


def test_versions_json_names_null_as_s3_does():
    access, _ = paused_bucket()
    doc = json.loads(ok(access, "files", "--json", BUCKET, "r/", "--versions"))
    now = next(f for f in doc["files"] if f["name"] == "now.csv")
    assert [v["version_id"] for v in now["versions"]][0] == "null"


# ------------------------------------------------------------------ rm

def test_rm_while_paused_of_a_file_whose_versions_all_have_ids_adds_a_marker_and_keeps_them():
    access, raw = paused_bucket()
    before = ids(raw, "r/kept.csv")
    out = ok(access, "rm", BUCKET, "r/kept.csv", typed="r/kept.csv")
    assert "every version of this file has an ID of its own" in said(out)
    assert "FOR GOOD" not in out and "gone for good" not in out
    assert "every version is kept" in out
    assert ids(raw, "r/kept.csv") == [*before, ("null", None)]


def test_rm_while_paused_json_says_the_marker_has_no_id():
    access, raw = paused_bucket()
    doc = json.loads(ok(access, "rm", "--json", BUCKET, "r/kept.csv", "--confirm", "r/kept.csv"))
    assert doc["status"] == "deleted" and doc["delete_marker"] == "null"


def test_rm_while_paused_refuses_to_replace_the_current_version_without_an_id():
    access, raw = paused_bucket()
    before = ids(raw, "r/now.csv")
    err = refused(access, "rm", BUCKET, "r/now.csv", "--confirm", "r/now.csv")
    assert "Versioning is paused for example-paused" in err
    assert "its version without an ID (the file as it is now, 20 bytes) for good" in err
    assert "nothing was deleted" in err and "--for-good" in err
    assert ids(raw, "r/now.csv") == before


def test_rm_while_paused_refuses_to_replace_an_older_version_without_an_id():
    access, raw = paused_bucket()
    before = ids(raw, "r/older.csv")
    err = refused(access, "rm", BUCKET, "r/older.csv", "--confirm", "r/older.csv")
    assert "its version without an ID (an older version from" in err and "10 bytes" in err
    assert ids(raw, "r/older.csv") == before


def test_rm_for_good_while_paused_names_what_is_lost_and_keeps_the_versions_with_an_id():
    access, raw = paused_bucket()
    with_id = ids(raw, "r/now.csv")[0]
    out = ok(access, "rm", BUCKET, "r/now.csv", "--for-good", typed="r/now.csv")
    assert "FOR GOOD: versioning is paused, so S3 replaces its version without an ID (the file as it is now, 20 bytes)" in said(out)
    assert "Versions with an ID of their own, from before the pause, stay." in said(out)
    assert ids(raw, "r/now.csv") == [with_id, ("null", None)]


def test_rm_for_good_while_paused_of_a_file_with_only_ids_is_a_plain_marker():
    access, raw = paused_bucket()
    out = ok(access, "rm", BUCKET, "r/kept.csv", "--for-good", typed="r/kept.csv")
    assert "every version is kept" in out and "gone for good" not in out
    assert len(ids(raw, "r/kept.csv")) == 3


def test_rm_while_paused_without_the_version_listing_keeps_the_earlier_refusal():
    access, raw = paused_bucket()

    def no_listing(**kw):
        raise SampleError("AccessDenied", "made-up refusal")
    raw.list_object_versions = no_listing
    err = refused(access, "rm", BUCKET, "r/kept.csv", "--confirm", "r/kept.csv")
    assert "Versioning is paused for example-paused, so a delete could remove r/kept.csv for good" in err


def test_rm_where_versioning_was_never_on_still_says_off():
    access, raw = made()
    raw.versioning[BUCKET] = ""
    raw.put_object(Bucket=BUCKET, Key="a.txt", Body=b"one")
    err = refused(access, "rm", BUCKET, "a.txt", "--confirm", "a.txt")
    assert "Versioning is off for example-paused" in err
    out = ok(access, "rm", BUCKET, "a.txt", "--for-good", "--confirm", "a.txt")
    assert "gone for good" in out and (BUCKET, "a.txt") not in raw.files


def test_rm_folder_while_paused_is_still_refused():
    access, raw = paused_bucket()
    before = {k: list(v) for k, v in raw.files.items()}
    err = refused(access, "rm", BUCKET, "r/", "--folder", "--confirm", "r/")
    assert "Versioning is paused for example-paused" in err and "Turn versioning on first" in err
    assert {k: list(v) for k, v in raw.files.items()} == before


# ------------------------------------------------------------------ restore

def test_restore_while_paused_refuses_to_replace_the_version_without_an_id():
    access, raw = paused_bucket()
    first = ids(raw, "r/now.csv")[0][0]
    before = ids(raw, "r/now.csv")
    err = refused(access, "restore", BUCKET, "r/now.csv", first)
    assert f"a copy of version {first} on top of r/now.csv would replace its version without an ID" in err
    assert "(the file as it is now, 20 bytes) for good. Nothing was changed." in err
    assert "tw-s3 get example-paused r/now.csv --version null" in err and "--for-good" in err
    assert ids(raw, "r/now.csv") == before


def test_restore_while_paused_refuses_to_replace_an_older_version_without_an_id():
    access, raw = paused_bucket()
    first = ids(raw, "r/older.csv")[0][0]
    err = refused(access, "restore", BUCKET, "r/older.csv", first)
    assert "its version without an ID (an older version from" in err


def test_restore_for_good_while_paused_says_exactly_what_it_replaced():
    access, raw = paused_bucket()
    first = ids(raw, "r/now.csv")[0][0]
    out = ok(access, "restore", BUCKET, "r/now.csv", first, "--for-good")
    assert "it replaced the version without an ID, for good" in out
    assert "This cannot be undone: the version that was the newest before had no ID of its own, and was replaced." in said(out)
    assert ids(raw, "r/now.csv") == [(first, b"before"), ("null", b"before")]


def test_restore_while_paused_over_a_marker_without_an_id_loses_nothing():
    access, raw = paused_bucket()
    raw.delete_object(Bucket=BUCKET, Key="r/kept.csv")      # a marker without an ID
    first = ids(raw, "r/kept.csv")[0][0]
    out = ok(access, "restore", BUCKET, "r/kept.csv", first)
    assert "no version with bytes was replaced" in out
    assert "the copy replaced it" not in out and "If the file had" not in out
    assert ids(raw, "r/kept.csv")[-1] == ("null", b"kept one")


def test_restore_json_says_whether_a_version_without_an_id_was_replaced():
    access, raw = paused_bucket()
    first = ids(raw, "r/now.csv")[0][0]
    doc = json.loads(ok(access, "restore", "--json", BUCKET, "r/now.csv", first, "--for-good"))
    assert doc["replaced_without_id"] is True and doc["version_id"] == "null"
    raw.delete_object(Bucket=BUCKET, Key="r/kept.csv")
    kept = ids(raw, "r/kept.csv")[0][0]
    doc = json.loads(ok(access, "restore", "--json", BUCKET, "r/kept.csv", kept))
    assert doc["replaced_without_id"] is False


def test_restore_of_the_older_version_null_itself_needs_no_for_good():
    access, raw = paused_bucket()
    out = ok(access, "restore", BUCKET, "r/older.csv", "null")
    assert ids(raw, "r/older.csv")[-1] == ("null", b"older null")
    assert "Restored r/older.csv" in out


def test_restore_where_versioning_is_on_never_asks():
    access, raw = paused_bucket()
    pause(raw, on=True)
    first = ids(raw, "r/now.csv")[0][0]
    out = ok(access, "restore", BUCKET, "r/now.csv", first)
    assert "nothing was removed" in out
    assert ids(raw, "r/now.csv")[1] == ("null", b"written while paused")


def test_restore_for_good_is_not_for_an_undo_note(capsys):
    access, _ = paused_bucket()
    with pytest.raises(SystemExit) as e:
        run(access, "restore", BUCKET, "--deleted", "note", "--for-good")
    assert e.value.code == 2 and "--for-good: not allowed with argument --deleted" in capsys.readouterr().err


def test_restore_deleted_while_paused_brings_back_what_loses_nothing_and_names_the_rest():
    access, raw = paused_bucket()
    pause(raw, on=True)
    kept, older = ids(raw, "r/kept.csv")[-1][0], ids(raw, "r/older.csv")[-1][0]
    raw.delete_object(Bucket=BUCKET, Key="r/kept.csv")
    raw.delete_object(Bucket=BUCKET, Key="r/older.csv")
    pause(raw)
    note = {"bucket": BUCKET, "account_id": ACCOUNT, "folder": "r/", "files": {
        "r/kept.csv": {"version_id": kept, "bytes": 8, "deleted": "yes"},
        "r/older.csv": {"version_id": older, "bytes": 10, "deleted": "yes"}}}
    doc = MANY.restore_files(raw, BUCKET, ACCOUNT, "note", note)
    assert doc["restored_count"] == 1 and doc["status"] == "partly"
    assert [f["key"] for f in doc["failed"]] == ["r/older.csv"]
    assert "would replace its version without an ID (an older version from" in doc["failed"][0]["reason"]
    assert ids(raw, "r/older.csv")[1] == ("null", b"older null")
    text = MANY.restore_text(doc)
    assert "Not restored, 1 file" in text


# ------------------------------------------------------------------ class

def test_class_while_paused_of_a_file_without_an_id_says_it_is_replaced():
    access, raw = paused_bucket()
    out = said(ok(access, "class", BUCKET, "r/now.csv", "STANDARD_IA"))
    assert "Versioning is paused and the file as it is now has no ID of its own, so the copy replaces it" in out
    assert "Older versions with an ID stay." in out
    assert len(ids(raw, "r/now.csv")) == 2


def test_class_while_paused_names_an_older_version_without_an_id_it_would_replace():
    access, _ = paused_bucket()
    out = said(ok(access, "class", BUCKET, "r/older.csv", "STANDARD_IA"))
    assert "Versioning is paused, so the copy has no ID of its own and replaces its version without an ID (an older " \
           "version from" in out


def test_class_while_paused_of_a_file_with_only_ids_says_none_is_lost():
    access, raw = paused_bucket()
    out = said(ok(access, "class", BUCKET, "r/kept.csv", "STANDARD_IA"))
    assert "the file has no other version without an ID, so none is lost" in out
    ok(access, "class", BUCKET, "r/kept.csv", "STANDARD_IA", "--apply")
    assert [i for i, _ in ids(raw, "r/kept.csv")][-1] == "null" and len(ids(raw, "r/kept.csv")) == 3


# ------------------------------------------------------------------ old-versions

def test_old_versions_while_paused_say_new_changes_add_none():
    access, _ = paused_bucket()
    out = said(ok(access, "old-versions", BUCKET))
    assert said(OLD.PAUSED) in out
    doc = json.loads(ok(access, "old-versions", "--json", BUCKET))
    assert doc["versioning"] == "Suspended"
    # kept.csv's first version, now.csv's first, older.csv's first two (one without an ID)
    assert doc["count"] == 4 and "null" in {r["version_id"] for r in doc["old_versions"]}


def test_old_versions_where_versioning_was_never_on():
    access, raw = made()
    raw.versioning[BUCKET] = ""
    raw.put_object(Bucket=BUCKET, Key="a.txt", Body=b"one")
    out = said(ok(access, "old-versions", BUCKET))
    assert said(OLD.OFF) in out and "A rule that trims them" not in out


def test_old_versions_where_versioning_is_on_say_nothing_of_a_pause():
    access, raw = made()
    put(raw, "a.txt", b"one")
    put(raw, "a.txt", b"two")
    out = said(ok(access, "old-versions", BUCKET))
    assert said(OLD.PAUSED) not in out and said(OLD.OFF) not in out
    assert json.loads(ok(access, "old-versions", "--json", BUCKET))["versioning"] == "Enabled"


# ------------------------------------------------------------------ empty

PLAN = build_plan(BucketRequest("sales", "reports", "dev", "internal", 90, "us-east-1"), Settings(), ACCOUNT)


@pytest.mark.parametrize("found, note", [({"Status": "Suspended"}, PAUSED_NOTE), ({}, OFF_NOTE), (None, None)])
def test_empty_says_versioning_is_paused_or_off_and_turns_it_on(found, note):
    aws = FakeAws()
    stub = aws.stub()
    stub.add_response("get_bucket_location", {}, owner(PLAN))
    stub_describe(stub, PLAN, change=None if found is None else {"get_bucket_versioning": found})
    plan = plan_empty(aws.s3, ACCOUNT, Settings(), PLAN.bucket, day="2026-12-21")
    ops = [c.operation for c in plan.calls]
    if note:
        assert note in plan.notes and "PutBucketVersioning" in ops
    else:
        assert PAUSED_NOTE not in plan.notes and OFF_NOTE not in plan.notes and "PutBucketVersioning" not in ops


def test_restore_while_paused_is_refused_when_the_versions_cannot_be_listed_but_the_file_now_has_no_id(monkeypatch):
    """The file as it is now would be replaced for good, which its own answer tells without the list."""
    access, raw = paused_bucket()
    first = ids(raw, "r/now.csv")[0][0]
    was = ids(raw, "r/now.csv")
    monkeypatch.setattr(F, "kept_without_id", lambda *a: None)
    with pytest.raises(F.FilesRefused, match="the file as it is now.* for good. Nothing was changed"):
        F.restore_file(raw, BUCKET, ACCOUNT, "r/now.csv", first)
    assert ids(raw, "r/now.csv") == was
    doc = F.restore_file(raw, BUCKET, ACCOUNT, "r/now.csv", first, for_good=True)
    assert doc["replaced_without_id"] is True
