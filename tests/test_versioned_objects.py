"""Versioned buckets: listing, restoring and deleting show and keep every version and delete marker.

Runs on the made-up files of sample mode, and on Moto in the extra run (TW_S3_TEST_MOTO=1). Offline either way. Moto
removes every version on a delete while versioning is paused, which S3 does not, so what S3 answers there is stubbed.
"""

import io
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from tidewater_toolkit.testing import ACCOUNT

from conftest import typed_in
from tidewater_s3 import files as F
from tidewater_s3.change import emptiness
from tidewater_s3.cli import main
from tidewater_s3.settings import Settings

from test_files import BUCKET, access, head_bucket
from test_s3_round_trip import backend  # noqa: F401  (the fixture: Moto, or the sample with no network)

NOW = datetime(2026, 12, 18, 4, 0, tzinfo=timezone.utc)
KEY = "notes/a.txt"


@pytest.fixture
def store(backend):  # noqa: F811
    if backend is None:
        import boto3
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        # as S3 makes a new bucket; Moto leaves it out, and then a copy may leave an access list behind
        client.put_bucket_ownership_controls(Bucket=BUCKET, OwnershipControls={"Rules": [{"ObjectOwnership": "BucketOwnerEnforced"}]})
        client.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
        files = F.FilesAccess(None, Settings())
    else:
        files = F.SampleFilesAccess(ACCOUNT, [BUCKET], NOW)
        client = files.client("s3", "us-east-1")
        files.files.files.clear()
    return SimpleNamespace(files=files, client=client, moto=backend is None, put=lambda body, key=KEY: client.put_object(
        Bucket=BUCKET, Key=key, Body=body)["VersionId"])


def tw(files, *argv, typed=""):
    out, err = io.StringIO(), io.StringIO()
    code = main(list(argv), out=out, err=err, inp=typed_in(typed), files=files)
    return code, out.getvalue(), err.getvalue()


def ok(files, *argv):
    code, out, err = tw(files, argv[0], "--json", *argv[1:])
    assert code == 0, (argv, out, err)
    return json.loads(out)


def row(files, *argv):
    [found] = [f for f in ok(files, "files", BUCKET, "notes", "--versions", *argv)["files"] if f["key"] == KEY]
    return found


def ids(found):
    return [v["version_id"] for v in found["versions"]]


def test_overwrite_delete_and_restore_keep_every_version(store, tmp_path):
    first, second = store.put(b"one"), store.put(b"two, longer")
    found = row(store.files)
    assert set(ids(found)) == {first, second} and not found["deleted"] and found["size"] == 11
    assert [v["version_id"] for v in found["versions"] if v["latest"]] == [second] == ids(found)[:1]

    marker = ok(store.files, "rm", BUCKET, KEY, "--confirm", KEY)["delete_marker"]
    found = row(store.files)
    assert found["deleted"] and found["size"] is None and set(ids(found)) == {first, second, marker}
    assert found["versions"][0] == {**found["versions"][0], "version_id": marker, "latest": True, "deleted": True}
    assert ok(store.files, "files", BUCKET, "notes")["files"] == []       # the plain listing hides a deleted file
    text = tw(store.files, "files", BUCKET, "notes", "--versions")[1]
    assert "2 versions, 1 delete marker  deleted (restore an older version" in text and "delete marker  (current)" in text

    back = ok(store.files, "restore", BUCKET, KEY, first)["version_id"]
    found = row(store.files)
    assert set(ids(found)) == {first, second, marker, back} and ids(found)[0] == back
    assert not found["deleted"] and found["size"] == 3
    for version, body in ((first, b"one"), (second, b"two, longer"), (back, b"one")):
        ok(store.files, "get", BUCKET, KEY, str(tmp_path / "copy"), "--version", version, "--overwrite")
        assert (tmp_path / "copy").read_bytes() == body


def test_a_second_delete_adds_no_second_marker(store):
    store.put(b"one")
    ok(store.files, "rm", BUCKET, KEY, "--confirm", KEY)
    code, _, err = tw(store.files, "rm", BUCKET, KEY, "--confirm", KEY)
    assert code == 1 and "deleted already" in err
    assert len(ids(row(store.files))) == 2


@pytest.mark.parametrize("which", ["marker", "unknown"])
@pytest.mark.parametrize("command", ["get", "link", "restore"])
def test_a_delete_marker_or_unknown_version_is_refused_plainly(store, tmp_path, monkeypatch, command, which):
    monkeypatch.chdir(tmp_path)
    store.put(b"one")
    marker = ok(store.files, "rm", BUCKET, KEY, "--confirm", KEY)["delete_marker"]
    version = marker if which == "marker" else "no-such-version"
    argv = [command, BUCKET, KEY, *([version] if command == "restore" else ["--version", version])]
    code, out, err = tw(store.files, *argv)
    words = f"{version} is a delete marker of {KEY}" if which == "marker" else f"{KEY} has no version {version}"
    assert code == 1 and words in err, err
    assert not out and not list(tmp_path.iterdir())
    assert len(ids(row(store.files))) == 2


@pytest.mark.parametrize("deleted", [False, True])
def test_a_file_split_over_pages_keeps_its_current_state(store, deleted):
    """The second page showed an old version as if it were the file: not deleted, with the old size."""
    put = [store.put(b"x" * n) for n in range(1, 5)]
    if deleted:
        put.append(ok(store.files, "rm", BUCKET, KEY, "--confirm", KEY)["delete_marker"])
    store.put(b"other", "notes/b.txt")
    after, seen, texts = [], [], []
    while True:
        argv = ["files", BUCKET, "notes", "--versions", "--limit", "2", *after]
        doc = ok(store.files, *argv)
        texts.append(tw(store.files, *argv)[1])
        for f in doc["files"]:
            if f["key"] == KEY:
                assert f["deleted"] is deleted and f["size"] == (None if deleted else 4)
                seen += ids(f)
        if not doc["next"]:
            break
        after = ["--after=" + doc["next"]]
    assert sorted(seen) == sorted(put)
    assert "on this page" in texts[0] and "on this page" in texts[1]
    assert "no version is left" not in "".join(texts)
    assert sum("(current)" in line for text in texts for line in text.splitlines()) == 2     # a.txt's and b.txt's


def test_the_current_one_comes_first_when_written_in_the_same_second():
    fa, stub, _ = access()
    head_bucket(stub)
    stub.add_response("list_object_versions", {
        "IsTruncated": False,
        "Versions": [{"Key": KEY, "VersionId": "v1", "IsLatest": False, "Size": 3, "LastModified": NOW}],
        "DeleteMarkers": [{"Key": KEY, "VersionId": "dm", "IsLatest": True, "LastModified": NOW}]})
    assert ids(row(fa)) == ["dm", "v1"]


def test_a_marker_left_alone_says_there_is_nothing_to_restore():
    """Lifecycle removed the old versions and the marker is still there."""
    fa, stub, _ = access()
    head_bucket(stub)
    stub.add_response("list_object_versions", {
        "IsTruncated": False,
        "DeleteMarkers": [{"Key": KEY, "VersionId": "dm", "IsLatest": True, "LastModified": NOW}]})
    code, out, _ = tw(fa, "files", BUCKET, "notes", "--versions")
    assert code == 0 and "1 delete marker  deleted (no version is left to restore)" in out


def test_a_bucket_with_only_old_versions_or_markers_is_not_empty(store):
    if not store.moto:
        pytest.skip("the sample never removes a version")
    version = store.put(b"one")
    marker = ok(store.files, "rm", BUCKET, KEY, "--confirm", KEY)["delete_marker"]
    assert emptiness(store.client, BUCKET, ACCOUNT)
    store.client.delete_object(Bucket=BUCKET, Key=KEY, VersionId=version)
    assert emptiness(store.client, BUCKET, ACCOUNT) == "it holds delete markers left from deleted objects"
    store.client.delete_object(Bucket=BUCKET, Key=KEY, VersionId=marker)
    assert emptiness(store.client, BUCKET, ACCOUNT) is None


# ------------------------------------------------------------ versioning off, paused or unknown

@pytest.mark.parametrize("status, word, put_while", [("Suspended", "paused", "paused"), (None, "off", None)])
def test_rm_is_refused_where_a_delete_is_for_good(store, status, word, put_while):
    """The file's only version has no ID (written while versioning was paused, or it was never on): S3's delete marker
    would replace it, so rm refuses without --for-good."""
    if not store.moto:
        pytest.skip("the sample's buckets always have versioning on")
    bucket = "example-not-versioned"
    store.client.create_bucket(Bucket=bucket)
    if status:
        store.client.put_bucket_versioning(Bucket=bucket, VersioningConfiguration={"Status": "Enabled"})
        store.client.put_bucket_versioning(Bucket=bucket, VersioningConfiguration={"Status": status})
    store.client.put_object(Bucket=bucket, Key=KEY, Body=b"one")
    code, _, err = tw(store.files, "rm", bucket, KEY, "--confirm", KEY)
    assert code == 1 and f"Versioning is {word} for {bucket}" in err and "nothing was deleted" in err
    assert store.client.get_object(Bucket=bucket, Key=KEY)["Body"].read() == b"one"


def test_rm_while_paused_keeps_a_version_that_has_an_id(store):
    """Written while versioning was on, then paused: the delete marker has no ID but replaces nothing, so rm deletes
    without --for-good and the version stays (here on Moto as on S3)."""
    if not store.moto:
        pytest.skip("the sample's buckets always have versioning on")
    bucket = "example-paused-kept"
    store.client.create_bucket(Bucket=bucket)
    store.client.put_bucket_versioning(Bucket=bucket, VersioningConfiguration={"Status": "Enabled"})
    version = store.client.put_object(Bucket=bucket, Key=KEY, Body=b"one")["VersionId"]
    store.client.put_bucket_versioning(Bucket=bucket, VersioningConfiguration={"Status": "Suspended"})
    code, out, _ = tw(store.files, "rm", bucket, KEY, "--confirm", KEY)
    assert version and code == 0 and "every version is kept" in out and "FOR GOOD" not in out
    # What Moto keeps afterwards is not checked: Moto 5 removes every version on a plain delete while paused, which S3
    # does not (S3 user guide, "Deleting objects from versioning-suspended buckets": a delete marker without an ID is
    # added and the versions with IDs stay). tests/test_versioning_suspended_edges.py checks the versions kept.


def test_rm_for_good_deletes_only_after_the_name_is_typed(store):
    if not store.moto:
        pytest.skip("the sample's buckets always have versioning on")
    bucket = "example-not-versioned"
    store.client.create_bucket(Bucket=bucket)
    for key in (KEY, "notes/b.txt"):
        store.client.put_object(Bucket=bucket, Key=key, Body=b"one")

    def left():
        return [f["Key"] for f in store.client.list_objects_v2(Bucket=bucket).get("Contents", [])]

    code, _, err = tw(store.files, "rm", bucket, KEY, "--confirm", KEY)
    assert code == 1 and "add --for-good" in err and "cannot be brought back" in err
    code, out, _ = tw(store.files, "rm", bucket, KEY, "--for-good", typed="\n")
    assert code == 1 and "FOR GOOD" in out and "Stopped: nothing was deleted" in out
    for wrong in (dict(typed="notes/b.txt\n"), dict(typed="yes\n")):
        code, _, err = tw(store.files, "rm", bucket, KEY, "--for-good", **wrong)
        assert code == 1 and "nothing was deleted" in err
    code, _, err = tw(store.files, "rm", bucket, KEY, "--for-good", "--confirm", "notes")
    assert code == 1 and "nothing was deleted" in err
    assert tw(store.files, "rm", bucket, KEY, "--for-good")[0] == 1         # nobody to type it, no --confirm
    assert tw(store.files, "rm", bucket, KEY, "--for-good", "--json")[0] == 1
    assert left() == [KEY, "notes/b.txt"]

    code, out, err = tw(store.files, "rm", bucket, KEY, "--for-good", typed=KEY + "\n")
    assert code == 0 and "cannot be brought back" in out and "to delete it for good" in err
    assert "gone for good" in out and "every version is kept" not in out
    assert left() == ["notes/b.txt"]
    assert ok(store.files, "rm", bucket, "notes/b.txt", "--for-good", "--confirm", "notes/b.txt")["delete_marker"] is None
    assert left() == []


def test_rm_for_good_is_refused_where_versioning_is_on(store):
    version = store.put(b"one")
    code, _, err = tw(store.files, "rm", BUCKET, KEY, "--for-good", "--confirm", KEY)
    assert code == 1 and "Versioning is on" in err and "nothing was deleted" in err
    found = row(store.files)
    assert ids(found) == [version] and not found["deleted"]


@pytest.mark.parametrize("status, marker", [("Suspended", "null"), (None, None)])
@pytest.mark.parametrize("for_good", [True, False])
def test_rm_where_versioning_is_paused_or_off_as_s3_answers(status, marker, for_good):
    """The call sent names no version, and nothing is sent without --for-good (S3's answers, stubbed)."""
    fa, stub, _ = access()
    head_bucket(stub)
    stub.add_response("head_object", {"ContentLength": 5, **({"VersionId": "null"} if status else {})})
    stub.add_response("get_bucket_versioning", {"Status": status} if status else {})
    if for_good:
        stub.add_response("delete_object", {"DeleteMarker": True, "VersionId": marker} if marker else {},
                          {"Bucket": BUCKET, "Key": KEY, "ExpectedBucketOwner": ACCOUNT})
    code, out, err = tw(fa, "rm", BUCKET, KEY, *(["--for-good"] if for_good else []), typed=KEY + "\n")
    if for_good:
        assert code == 0 and f"versioning is {'paused' if status else 'off'}" in out and "gone for good" in out
        assert ("from before the pause, stay" in out) == bool(status)
    else:
        assert code == 1 and "add --for-good" in err and "Type the file's name" not in err
    stub.assert_no_pending_responses()


@pytest.mark.parametrize("version", ["v1", "null", None])
def test_rm_for_good_is_refused_when_versioning_cannot_be_read(version):
    fa, stub, _ = access()
    head_bucket(stub)
    stub.add_response("head_object", {"ContentLength": 5, **({"VersionId": version} if version else {})})
    stub.add_client_error("get_bucket_versioning", "AccessDenied", http_status_code=403)
    code, _, err = tw(fa, "rm", BUCKET, KEY, "--for-good", "--confirm", KEY)
    assert code == 1 and "may not read whether versioning is on" in err and "nothing was deleted" in err
    stub.assert_no_pending_responses()


def test_a_file_older_than_versioning_is_deleted_with_a_marker_and_comes_back(store):
    if not store.moto:
        pytest.skip("the sample has no files older than versioning")
    bucket = "example-turned-on-later"
    store.client.create_bucket(Bucket=bucket)
    store.client.put_object(Bucket=bucket, Key=KEY, Body=b"old")
    store.client.put_bucket_versioning(Bucket=bucket, VersioningConfiguration={"Status": "Enabled"})
    ok(store.files, "rm", bucket, KEY, "--confirm", KEY)
    [found] = ok(store.files, "files", bucket, "notes", "--versions")["files"]
    assert found["deleted"] and ids(found)[1:] == ["null"]
    ok(store.files, "restore", bucket, KEY, "null")
    assert store.client.get_object(Bucket=bucket, Key=KEY)["Body"].read() == b"old"


@pytest.mark.parametrize("version, sent", [("v1", True), ("null", False), (None, False)])
def test_rm_without_the_right_to_read_versioning(version, sent):
    """A sign-in with read and write access to files only: a version ID shows that versioning was on."""
    fa, stub, _ = access()
    head_bucket(stub)
    stub.add_response("head_object", {"ContentLength": 5, **({"VersionId": version} if version else {})})
    stub.add_client_error("get_bucket_versioning", "AccessDenied", http_status_code=403)
    if sent:
        stub.add_response("delete_object", {"DeleteMarker": True, "VersionId": "dm"})
    code, _, err = tw(fa, "rm", BUCKET, KEY, "--confirm", KEY)
    assert code == (0 if sent else 1) and ("could remove it for good; nothing was deleted" in err) != sent
    stub.assert_no_pending_responses()


@pytest.mark.parametrize("answer", ["null", None])
def test_no_change_claims_old_versions_were_kept_when_s3_gave_no_id(answer, tmp_path):
    given = {"VersionId": answer} if answer else {}
    fa, stub, _ = access()
    head_bucket(stub)
    stub.add_response("put_object", given)
    (tmp_path / "a.txt").write_bytes(b"one")
    code, out, _ = tw(fa, "put", BUCKET, str(tmp_path / "a.txt"))
    assert code == 0 and "Versioning is not on" in out and "kept as an older version" not in out
    fa, stub, _ = access()
    head_bucket(stub)
    stub.add_response("head_object", {"ContentLength": 5, "VersionId": "v1"})
    stub.add_response("head_object", {"ContentLength": 6, **given})
    stub.add_response("get_bucket_versioning", {"Status": "Suspended"} if answer else {})
    if answer:      # paused: what the copy would replace is looked for; here the list may not be read
        stub.add_client_error("list_object_versions", "AccessDenied", http_status_code=403)
    stub.add_response("copy_object", given)
    # Paused, the file as it is now would go for good, so that has to be asked for (test_versioning_suspended_edges.py).
    code, out, _ = tw(fa, "restore", BUCKET, KEY, "v1", *(["--for-good"] if answer else []))
    assert code == 0 and "nothing was removed" not in out
    assert ("versioning is paused" in out and "had no ID of its own, and was replaced" in out) if answer else "versioning is not on" in out
    fa, stub, _ = access()
    head_bucket(stub)
    stub.add_response("head_object", {"ContentLength": 5, "VersionId": "v1"})
    stub.add_client_error("get_bucket_versioning", "AccessDenied", http_status_code=403)
    stub.add_response("delete_object", given)
    code, out, _ = tw(fa, "rm", BUCKET, KEY, "--confirm", KEY)
    assert code == 0 and "versioning is not on" in out and "every version is kept" not in out


def test_object_lock_versions_and_marker(backend):  # noqa: F811
    if backend is not None:
        pytest.skip("Object Lock needs Moto")
    import boto3
    client = boto3.client("s3", region_name="us-east-1")
    client.create_bucket(Bucket=BUCKET, ObjectLockEnabledForBucket=True)
    client.put_bucket_ownership_controls(Bucket=BUCKET, OwnershipControls={"Rules": [{"ObjectOwnership": "BucketOwnerEnforced"}]})
    files = F.FilesAccess(None, Settings())
    version = client.put_object(Bucket=BUCKET, Key=KEY, Body=b"kept", ObjectLockMode="COMPLIANCE",
                                ObjectLockRetainUntilDate=datetime(2099, 1, 1, tzinfo=timezone.utc),
                                ObjectLockLegalHoldStatus="ON")["VersionId"]
    code, out, err = tw(files, "files", BUCKET, "notes", "--object-lock", "--encryption")
    assert code == 0 and "compliance mode" in out and "legal hold on" in out, (out, err)
    code, out, err = tw(files, "rm", BUCKET, KEY, typed=KEY)
    assert code == 0 and "delete marker" in out and "retention ends" in out, (out, err)
    rows = ok(files, "files", BUCKET, "notes", "--object-lock", "--versions")["files"][0]["versions"]
    assert next(v for v in rows if v["deleted"])["object_lock"] is None
    assert next(v for v in rows if v["version_id"] == version)["object_lock"] == {
        "mode": "COMPLIANCE", "retain_until": "2099-01-01T00:00:00Z", "legal_hold": "ON"}
    restored = ok(files, "restore", BUCKET, KEY, version)
    assert restored["version_id"] != version and "legal hold on" in restored["notes"][0]
    assert client.head_object(Bucket=BUCKET, Key=KEY, VersionId=version)["ObjectLockMode"] == "COMPLIANCE"


def test_missing_lock_headers_are_inconclusive(store):
    store.put(b"plain")
    code, out, err = tw(store.files, "files", BUCKET, "notes", "--object-lock", "--versions")
    assert code == 0 and "Object Lock details unavailable" in out, (out, err)


@pytest.mark.parametrize("command", ["rm", "restore"])
def test_explicit_lock_refusal(command):
    fa, stub, _ = access()
    head_bucket(stub)
    stub.add_response("head_object", {"VersionId": "v1", "ContentLength": 3})
    if command == "rm":
        stub.add_response("get_bucket_versioning", {"Status": "Enabled"})
    else:
        stub.add_response("head_object", {"VersionId": "v2", "ContentLength": 3})
        stub.add_response("get_bucket_versioning", {"Status": "Enabled"})
    stub.add_client_error("delete_object" if command == "rm" else "copy_object", "AccessDenied",
                          service_message="Object Lock retention", http_status_code=403)
    args = ["--confirm", KEY] if command == "rm" else ["v1"]
    code, out, err = tw(fa, command, BUCKET, KEY, *args)
    assert code and "Object Lock" in err and "legal hold" in err, (out, err)
    stub.assert_no_pending_responses()
