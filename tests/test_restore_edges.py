"""Restoring where it goes wrong: a delete marker's ID, an ID that is not there, versioning paused or off, and an undo line
that says all that can and cannot be undone.

Runs on the made-up files of sample mode, and on Moto in the extra run (TW_S3_TEST_MOTO=1). What S3 answers while
versioning is paused is stubbed, as Moto differs there. Offline either way.
"""

import shlex
from datetime import datetime, timedelta, timezone

import pytest
from tidewater_toolkit.testing import ACCOUNT

from tidewater_s3 import files as F
from tidewater_s3 import many as M

from test_files import BUCKET, access, head_bucket
from test_s3_round_trip import backend  # noqa: F401  (the fixture: Moto, or the sample with no network)
from test_versioned_objects import KEY, ids, ok, row, store, tw  # noqa: F401  (store is a fixture)

NOW = datetime(2026, 12, 19, 4, 0, tzinfo=timezone.utc)
WHERE = {"Bucket": BUCKET, "Key": KEY, "ExpectedBucketOwner": ACCOUNT}


def suggested(text):
    """The tw-s3 restore command a refusal gives, as words."""
    return shlex.split(text.partition("bring it back with: tw-s3 ")[2].partition(" (all of them")[0])


def listed(*entries, more=False, key=KEY):
    """S3's answer to a listing. entries, newest first: an ID, or (ID,) for a delete marker."""
    out = {"IsTruncated": more, "Versions": [], "DeleteMarkers": []}
    for n, e in enumerate(entries):
        entry = {"Key": key, "VersionId": e if isinstance(e, str) else e[0], "IsLatest": n == 0,
                 "LastModified": NOW - timedelta(hours=n)}
        out["Versions" if isinstance(e, str) else "DeleteMarkers"].append({**entry, "Size": 3} if isinstance(e, str) else entry)
    return out


def refused(listing, code="404", version="gone", status=None):
    """What restore says when S3 does not describe the version; nothing but reads is sent (the stub has no more)."""
    fa, stub, _ = access()
    head_bucket(stub)
    stub.add_client_error("head_object", code, http_status_code=int(code), expected_params={**WHERE, "VersionId": version, "ChecksumMode": "ENABLED"})
    if code == "400":       # asked again without the checksum, which a KMS key that does not work refuses the same way
        stub.add_client_error("head_object", code, http_status_code=400, expected_params={**WHERE, "VersionId": version})
    if listing is None:
        stub.add_client_error("list_object_versions", "AccessDenied", http_status_code=403)
    else:
        stub.add_response("list_object_versions", listing)
    if status is not None:
        stub.add_response("get_bucket_versioning", {"Status": status} if status else {})
    got, out, err = tw(fa, "restore", BUCKET, KEY, version)
    stub.assert_no_pending_responses()
    assert got == 1 and not out and "Nothing was changed" in err, (out, err)
    return err


# ------------------------------------------------------------ a delete marker, or an ID that is not there

@pytest.mark.parametrize("which", ["marker", "unknown"])
def test_the_refusal_gives_the_command_that_works(store, which):  # noqa: F811
    store.put(b"one")
    store.put(b"two")
    marker = ok(store.files, "rm", BUCKET, KEY, "--confirm", KEY)["delete_marker"]
    before = ids(row(store.files))
    code, _, err = tw(store.files, "restore", BUCKET, KEY, marker if which == "marker" else "no-such-version")
    assert code == 1 and ("is a delete marker" in err) == (which == "marker"), err
    assert ids(row(store.files)) == before
    argv = suggested(err)
    assert argv[:3] == ["restore", BUCKET, KEY] and argv[3] in before and argv[3] != marker, err
    assert tw(store.files, *argv)[0] == 0 and not row(store.files)["deleted"]


def test_the_command_rm_gives_brings_the_same_file_back(store, tmp_path):  # noqa: F811
    """What the README says: delete a file, run the restore command that rm gives, and the file is back, byte for byte."""
    store.put(b"older")
    store.put(b"the newest words")
    code, out, err = tw(store.files, "rm", BUCKET, KEY, typed=KEY)
    assert code == 0, err
    argv = shlex.split(out.partition("lists them, tw-s3 ")[2].partition(" brings it back")[0])
    assert argv[:3] == ["restore", BUCKET, KEY], out
    assert tw(store.files, *argv)[0] == 0
    ok(store.files, "get", BUCKET, KEY, str(tmp_path / "back"))
    assert (tmp_path / "back").read_bytes() == b"the newest words"


def test_a_marker_in_the_middle_is_still_a_marker(store):  # noqa: F811
    first = store.put(b"one")
    marker = ok(store.files, "rm", BUCKET, KEY, "--confirm", KEY)["delete_marker"]
    store.put(b"two")
    _, _, err = tw(store.files, "restore", BUCKET, KEY, marker)
    assert f"{marker} is a delete marker of {KEY}" in err and suggested(err)[3] == first


def test_a_marker_is_known_by_s3s_own_answer_when_versions_cannot_be_listed():
    err = refused(None, code="405", version="dm")
    assert "dm is a delete marker" in err and "take the ID of one with a size: tw-s3 versions" in err


def test_an_unknown_id_names_the_newest_version_that_is_not_the_current_one():
    err = refused(listed("v3", ("dm",), "v2", "v1"))
    assert f"{KEY} has no version gone. Check the ID" in err and suggested(err)[3] == "v2"


def test_only_the_files_own_versions_are_named():
    assert "S3 has no version of a file with this name" in refused(listed("v1", "v0", key=KEY + ".bak"))


def test_only_markers_left():
    assert "Only delete markers are left of this file" in refused(listed(("dm2",), ("dm1",)))


@pytest.mark.parametrize("version, status, says", [
    ("v1", None, "The only version S3 has is the file as it is now"),
    ("null", "", f"Versioning is off for {BUCKET}"),
    ("null", "Suspended", "The only version S3 has is the file as it is now")])
def test_nothing_older_is_there(version, status, says):
    err = refused(listed(version), status=status)
    assert says in err and "nothing older to bring back" in err and "tw-s3 restore" not in err


def test_the_id_null_is_explained():
    err = refused(listed("v2", "v1"), version="null")
    assert "has no version null. That is S3's name for a version without an ID" in err and suggested(err)[3] == "v1"


@pytest.mark.parametrize("listing, version, says, not_says", [
    (listed("v2", "v1"), "v1", "is encrypted with a key its uploader keeps (SSE-C)", "mistyped"),
    (listed("v2", "v1"), "v9", "has no version v9. Check the ID", "SSE-C"),
    (listed("v2", "v1", more=True), "v9", "Either the ID is mistyped, or the file is encrypted", "has no version"),
    (None, "v1", "Either the ID is mistyped, or the file is encrypted", "has no version")])
def test_a_bare_400_is_told_apart_by_the_list_of_versions(listing, version, says, not_says):
    err = refused(listing, code="400", version=version)
    assert says in err and not_says not in err


# ------------------------------------------------------------ versioning paused or off

def restored(version, before, made):
    """A restore as S3 answers it; before: the newest version's ID, "" when the file is deleted."""
    fa, stub, _ = access()
    head_bucket(stub)
    stub.add_response("head_object", {"ContentLength": 5, "VersionId": version}, {**WHERE, "VersionId": version, "ChecksumMode": "ENABLED"})
    if before:
        stub.add_response("head_object", {"ContentLength": 6, "VersionId": before}, WHERE)
    else:
        stub.add_client_error("head_object", "404", http_status_code=404)
    if version != "null":       # while paused, what the copy would replace is looked for; here the list may not be read
        stub.add_response("get_bucket_versioning", {"Status": "Suspended" if made == "null" else "Enabled"})
        if made == "null":
            stub.add_client_error("list_object_versions", "AccessDenied", http_status_code=403)
    stub.add_response("copy_object", {"VersionId": made} if made else {})
    # The newest one without an ID would go for good, so that has to be asked for (test_versioning_suspended_edges.py).
    gone = made == "null" and before == "null"
    code, out, err = tw(fa, "restore", BUCKET, KEY, version, *(["--for-good"] if gone else []))
    stub.assert_no_pending_responses()
    assert code == 0, err
    return out


def test_a_deleted_file_brought_back_while_paused_has_a_way_back():
    out = restored("v1", "", "null")
    assert f"To undo this: tw-s3 rm {BUCKET} {KEY} --for-good" in out and "removes the copy for good" in out
    assert "cannot be brought back" in out and "nothing was removed" not in out


@pytest.mark.parametrize("version, before, made, says", [
    ("v1", "v2", "null", "If the file had a version without an ID, the copy replaced it"),
    ("v2", "v2", "null", "If the file had a version without an ID, the copy replaced it"),
    ("v1", "null", "null", "This cannot be undone"),
    ("null", "v2", "null", "replaces the version you just brought back, for good")])
def test_what_is_lost_while_paused_is_said(version, before, made, says):
    assert says in restored(version, before, made)


@pytest.mark.parametrize("version, before", [("v1", "v2"), ("null", "v2"), ("v1", "null")])
def test_nothing_is_called_lost_where_versioning_is_on(version, before):
    out = restored(version, before, "v9")
    assert out.rstrip().endswith(f"To undo this: tw-s3 restore {BUCKET} {KEY} {before}") and "nothing was removed" in out


def test_the_version_without_an_id_is_not_copied_onto_itself():
    """S3 refuses such a copy in words of its own; here it is refused before it is sent."""
    fa, stub, _ = access()
    head_bucket(stub)
    for _ in range(2):      # a bucket without versioning gives no ID at all
        stub.add_response("head_object", {"ContentLength": 5})
    stub.add_response("list_object_versions", listed("null"))
    stub.add_response("get_bucket_versioning", {})
    code, _, err = tw(fa, "restore", BUCKET, KEY, "null")
    assert code == 1 and "as it is now: leave it" in err and "Versioning is off" in err
    stub.assert_no_pending_responses()


# ------------------------------------------------------------ a whole folder, from its undo note

class Paused(F.SampleFiles):
    """Every copy gets the ID "null", as while versioning is paused."""

    def copy_object(self, **kw):
        return {**super().copy_object(**kw), "VersionId": "null"}


def folder(kind, *versions):
    s3 = kind([BUCKET], NOW)
    s3.files.clear()
    note = {"bucket": BUCKET, "account_id": ACCOUNT, "folder": "in/", "files": {}}
    for n, version in enumerate(versions):
        key = f"in/{n}"
        s3.files[(BUCKET, key)] = [F._SampleVersion(version, b"x", NOW), F._SampleVersion(f"dm{n}", None, NOW)]
        note["files"][key] = {"version_id": version, "bytes": 1, "deleted": "yes"}
    return s3, note


@pytest.mark.parametrize("kind, versions, lost", [(Paused, ["v1", "v2"], True), (Paused, ["null"], False),
                                                  (F.SampleFiles, ["v1", "null"], False)])
def test_a_folder_brought_back_says_when_versions_were_replaced(kind, versions, lost):
    s3, note = folder(kind, *versions)
    doc = M.restore_files(s3, BUCKET, ACCOUNT, "note.jsonl", note)
    assert doc["status"] == "restored" and doc["notes"] == ([M.REPLACED] if lost else [])
    text = M.restore_text(doc)
    assert (M.REPLACED in text) == lost and ("nothing was removed" in text) != lost


def test_a_folder_brought_back_says_whose_tags_were_not_read(monkeypatch):
    s3, note = folder(F.SampleFiles, "v1", "v2")
    real = F.restore_file
    monkeypatch.setattr(F, "restore_file", lambda *a, **kw: {**real(*a, **kw), "notes": [F.TAGS_NOT_READ]})
    doc = M.restore_files(s3, BUCKET, ACCOUNT, "note.jsonl", note)
    assert doc["notes"] == ["2 files: " + F.TAGS_NOT_READ] and doc["notes"][0] in M.restore_text(doc)


def test_a_version_gone_from_a_folder_is_named_without_more_calls(monkeypatch):
    s3, note = folder(F.SampleFiles, "v1", "v2")
    s3.files[(BUCKET, "in/0")].pop(0)
    monkeypatch.setattr(s3, "list_object_versions", None)       # thousands can be gone: no listing for each
    doc = M.restore_files(s3, BUCKET, ACCOUNT, "note.jsonl", note)
    assert doc["status"] == "partly" and [f["key"] for f in doc["failed"]] == ["in/0"]
    assert "in/0 has no version v1" in doc["failed"][0]["reason"] and "removed for good" in doc["failed"][0]["reason"]
