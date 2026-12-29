"""Storage classes as they are, Glacier among them: listings name each class and say what is archived, and a download, share
link or restore of an archived file says that it must be restored from the archive first.

Runs on the made-up files of sample mode, and on Moto in the extra run (TW_S3_TEST_MOTO=1). Offline either way. What Moto
does not do as S3 does (RestoreStatus in listings, Intelligent-Tiering's archive tiers) is stubbed.
"""

import json
from datetime import datetime, timedelta, timezone

import pytest
from tidewater_toolkit.testing import ACCOUNT

from tidewater_s3 import archive as ARCH
from tidewater_s3 import files as F

from test_files import BUCKET, access, head_bucket
from test_s3_round_trip import backend  # noqa: F401  (the fixture: Moto, or the sample with no network)
from test_versioned_objects import ok, store, tw  # noqa: F401  (store: a fixture)

CLASSES = {"STANDARD": "Standard", "STANDARD_IA": "Infrequent Access", "ONEZONE_IA": "One Zone-IA",
           "INTELLIGENT_TIERING": "Intelligent-Tiering", "GLACIER_IR": "Glacier Instant Retrieval",
           "GLACIER": "Glacier Flexible Retrieval", "DEEP_ARCHIVE": "Glacier Deep Archive",
           "REDUCED_REDUNDANCY": "Reduced Redundancy"}
COLD = ("GLACIER", "DEEP_ARCHIVE")
ARCHIVED = {"state": "archived", "until": None}
UNTIL = datetime(2027, 1, 5, tzinfo=timezone.utc)
MUST = "archived, must be restored before it can be read"


def put(store, key, cls):  # noqa: F811
    return store.client.put_object(Bucket=BUCKET, Key=key, Body=b"one", StorageClass=cls)["VersionId"]


def restored(store, key, version):  # noqa: F811
    """Restored from the archive, as the owner would have it done."""
    if store.moto:
        store.client.restore_object(Bucket=BUCKET, Key=key, RestoreRequest={"Days": 2})
    else:
        store.client._latest(BUCKET, key, version).restore = {
            "IsRestoreInProgress": False, "RestoreExpiryDate": datetime.now(timezone.utc) + timedelta(days=2)}


def test_every_class_is_listed_by_name_and_only_archived_ones_say_so(store):  # noqa: F811
    for cls in CLASSES:
        put(store, cls, cls)
    for options in ((), ("--versions",)):
        doc = ok(store.files, "files", BUCKET, *options)
        assert {f["key"]: f["storage_class"] for f in doc["files"]} == {c: c for c in CLASSES}
        assert {f["key"]: f["archive"] for f in doc["files"]} == {c: ARCHIVED if c in COLD else None for c in CLASSES}
        for f in doc["files"]:
            assert all(v["archive"] == f["archive"] for v in f.get("versions", []))
        text = tw(store.files, "files", BUCKET, *options)[1]
        assert text.count(MUST) == len(COLD)
        for cls, words in CLASSES.items():
            [line] = [x for x in text.splitlines() if x.startswith(f"  {cls} ")]
            assert words in line


@pytest.mark.parametrize("cls", CLASSES)
def test_a_download_works_or_says_a_restore_is_needed(store, tmp_path, cls):  # noqa: F811
    version = put(store, "a b.txt", cls)
    dest = tmp_path / "copy"
    for options in ((), ("--version", version)):
        code, out, err = tw(store.files, "get", BUCKET, "a b.txt", str(dest), "--overwrite", *options)
        if cls not in COLD:
            assert code == 0 and dest.read_bytes() == b"one"
            continue
        assert code == 1 and not out and not list(tmp_path.iterdir())
        assert f"is archived ({CLASSES[cls]}) and cannot be read until it is restored" in err
        assert ("3 to 5 hours" if cls == "GLACIER" else "up to 12 hours") in err and "Nothing was downloaded." in err
        assert f"aws s3api restore-object --bucket {BUCKET} '--key=a b.txt'" in err
        assert (f"--version-id={version}" in err) is bool(options)


@pytest.mark.parametrize("cls", COLD)
def test_a_share_link_or_restore_of_an_archived_version_is_refused(store, cls):  # noqa: F811
    version = put(store, "a.txt", cls)
    for argv, nothing in ((("link", BUCKET, "a.txt"), "No link was made."),
                          (("restore", BUCKET, "a.txt", version), "Nothing was changed.")):
        code, out, err = tw(store.files, *argv)
        assert code == 1 and not out and "is archived" in err and nothing in err, err
    assert len(ok(store.files, "files", BUCKET, "--versions")["files"][0]["versions"]) == 1


def test_a_file_restored_from_the_archive_reads_links_and_restores(store, tmp_path, monkeypatch):  # noqa: F811
    # a permanent key: the restored copy, not the sign-in, is what ends the long link
    monkeypatch.setattr(store.files, "sign_in_kind", lambda: F.PERMANENT_KEY)
    version = put(store, "a.txt", "GLACIER")
    restored(store, "a.txt", version)
    ok(store.files, "get", BUCKET, "a.txt", str(tmp_path / "copy"))
    assert (tmp_path / "copy").read_bytes() == b"one"
    short, long = (ok(store.files, "link", BUCKET, "a.txt", "--hours", h) for h in ("1", "168"))
    assert short["works_until"] == short["ends"]
    assert long["works_until"] < long["ends"] and "restored copy is kept until" in long["notes"][0]
    ok(store.files, "restore", BUCKET, "a.txt", version)
    now = ok(store.files, "files", BUCKET)["files"][0]
    assert (now["storage_class"], now["archive"]) == ("STANDARD", None)      # the copy on top is an ordinary file


# ------------------------------------------------------------------------------- what Moto does not do

ASKED = {"Bucket": BUCKET, "Key": "a.csv", "ExpectedBucketOwner": ACCOUNT}


@pytest.mark.parametrize("head, words", [
    ({"StorageClass": "DEEP_ARCHIVE", "Restore": 'ongoing-request="true"'},
     ("(Glacier Deep Archive) and its restore from the archive is still under way", "Try again later")),
    ({"StorageClass": "INTELLIGENT_TIERING", "ArchiveStatus": "ARCHIVE_ACCESS"},
     ("(Intelligent-Tiering, Archive Access)", "3 to 5 hours.", "--restore-request 'GlacierJobParameters={Tier=Standard}'")),
    ({"StorageClass": "INTELLIGENT_TIERING", "ArchiveStatus": "DEEP_ARCHIVE_ACCESS"},
     ("(Intelligent-Tiering, Deep Archive Access)", "up to 12 hours.")),
    ({"StorageClass": "INTELLIGENT_TIERING", "ArchiveStatus": "DEEP_ARCHIVE_ACCESS", "Restore": 'ongoing-request="true"'},
     ("still under way",)),
])
@pytest.mark.parametrize("command", ["get", "link", "restore"])
def test_each_archived_state_is_told_apart(tmp_path, command, head, words):
    files, stub, _ = access()
    head_bucket(stub)
    if command == "get":
        stub.add_client_error("get_object", "InvalidObjectState", http_status_code=403)
    version = {"VersionId": "v1", "ChecksumMode": "ENABLED"} if command == "restore" else {}
    stub.add_response("head_object", {"ContentLength": 5, **head}, {**ASKED, **version})
    last = {"get": [str(tmp_path / "a")], "link": [], "restore": ["v1"]}[command]
    code, out, err = tw(files, command, BUCKET, "a.csv", *last)
    assert code == 1 and not out and all(w in err for w in words), err
    stub.assert_no_pending_responses()


def test_a_download_still_says_it_when_the_file_cannot_be_asked_about(tmp_path):
    files, stub, _ = access()
    head_bucket(stub)
    stub.add_client_error("get_object", "InvalidObjectState", http_status_code=403, modeled_fields={
        "StorageClass": "INTELLIGENT_TIERING", "AccessTier": "DEEP_ARCHIVE_ACCESS"})
    stub.add_client_error("head_object", "403", http_status_code=403)
    code, _, err = tw(files, "get", BUCKET, "a.csv", str(tmp_path / "a"))
    assert code == 1 and "(Intelligent-Tiering, Deep Archive Access) and cannot be read until" in err


STATUS = {"cold": (None, ARCHIVED, MUST),
          "warming": ({"IsRestoreInProgress": True}, {"state": "restoring", "until": None}, "its restore is under way"),
          "warm": ({"IsRestoreInProgress": False, "RestoreExpiryDate": UNTIL},
                   {"state": "restored", "until": "2027-01-05T00:00:00Z"}, "restored, readable until ")}


@pytest.mark.parametrize("versions", [False, True])
def test_listings_ask_for_and_show_the_state_of_a_restore(versions):
    files, stub, _ = access()
    entries = [{"Key": k, "Size": 1, "StorageClass": "GLACIER", "LastModified": UNTIL, **({"RestoreStatus": s} if s else {}),
                **({"VersionId": "v1", "IsLatest": True} if versions else {})} for k, (s, _, _) in STATUS.items()]
    stub.add_response("list_object_versions" if versions else "list_objects_v2",
                      {"IsTruncated": False, "Versions" if versions else "Contents": entries},
                      {"Bucket": BUCKET, "Prefix": "", "Delimiter": "/", "MaxKeys": 1000, "ExpectedBucketOwner": ACCOUNT,
                       "OptionalObjectAttributes": ["RestoreStatus"]})
    doc = F.list_files(files.client("s3", "us-east-1"), BUCKET, ACCOUNT, versions=versions)
    text = F.list_text(doc)
    for f in doc["files"]:
        _, archive, words = STATUS[f["key"]]
        assert f["archive"] == archive and words in text


def test_directory_buckets_are_not_asked_about_restores():
    assert F._asking_restores("fast--use1-az4--x-s3") == {} != F._asking_restores(BUCKET)


def test_a_restore_header_without_a_readable_date_is_still_restored():
    head = {"StorageClass": "GLACIER", "Restore": 'ongoing-request="false"'}
    assert ARCH.of_head(head) == {"state": "restored", "until": None}
    assert ARCH.words(ARCH.of_head(head)) == "restored, readable for now"


def test_the_files_card_says_what_is_archived(tmp_path):
    from test_empty_states import world
    files = F.SampleFiles([BUCKET], UNTIL)
    files.files.clear()
    files.put_object(BUCKET, "a.txt", b"one", StorageClass="DEEP_ARCHIVE")
    page = world(tmp_path)._files_list(BUCKET, files, ACCOUNT, "", {}, example=True)
    assert f"Glacier Deep Archive; {MUST}; modified" in json.dumps(page)
