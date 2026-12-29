"""One file to another storage class (tw-s3 class): the minimum days and early-delete fee first, a restore from Glacier explained,
the whole way back, and nothing changed without --apply. Bucket rules: the same order, and an undo note that says moved files stay.

Runs on the made-up files of sample mode, and on Moto in the extra run (TW_S3_TEST_MOTO=1). Offline either way.
"""

import shlex
from datetime import datetime, timedelta, timezone

import pytest

from tidewater_s3 import class_moves as M
from tidewater_s3 import files as F
from tidewater_s3 import transitions as T
from tidewater_s3 import undo as UNDO
from tidewater_s3.plan import Call, Plan

from test_cli_output_coverage import no_aws, sample  # noqa: F401  (fixtures places needs)
from test_exit_codes import B, places, run  # noqa: F401  (places: a fixture)
from test_files import BUCKET
from test_s3_round_trip import backend  # noqa: F401  (the fixture: Moto, or the sample with no network)
from test_storage_class_view import put, restored
from test_versioned_objects import ok, store, tw  # noqa: F401  (store: a fixture)

KEY = "a b.txt"
NOW = datetime(2026, 12, 19, tzinfo=timezone.utc)
GB = 1024 ** 3
COLD = ("GLACIER", "DEEP_ARCHIVE")


def versions(store):  # noqa: F811
    return ok(store.files, "files", BUCKET, "--versions")["files"][0]["versions"]


@pytest.mark.parametrize("cls", [c for c in M.CHOICES if c != "STANDARD"])
def test_the_preview_changes_nothing_and_says_the_minimum_first(store, cls):  # noqa: F811
    first = put(store, KEY, "STANDARD")
    doc = ok(store.files, "class", BUCKET, KEY, cls)
    assert (doc["status"], doc["from_class"], doc["to_class"], doc["version_id"]) == ("planned", "STANDARD", cls, None)
    assert doc["minimum_days"] == T.MIN_DAYS[cls] and doc["from_version"] == first
    assert ("no minimum days" if not T.MIN_DAYS[cls] else f"at least {T.MIN_DAYS[cls]} days") in doc["notes"][0]
    assert ("early-delete fee" in doc["notes"][0]) and [v["version_id"] for v in versions(store)] == [first]
    words = " ".join(doc["notes"])
    assert ("until it is restored from the archive" in words) is (cls in COLD)
    code, out, _ = tw(store.files, "class", BUCKET, KEY, cls)
    assert code == 0 and out.startswith("Would move") and "Nothing was changed. To do it: tw-s3 class --apply " in out
    assert out.index(doc["notes"][0]) < out.index("To undo this")


@pytest.mark.parametrize("cls", [c for c in M.CHOICES if c != "STANDARD"])
def test_the_change_is_made_and_its_undo_line_brings_the_file_back(store, tmp_path, cls):  # noqa: F811
    first = put(store, KEY, "STANDARD")
    planned = ok(store.files, "class", BUCKET, KEY, cls)
    doc = ok(store.files, "class", BUCKET, KEY, cls, "--apply")
    assert doc["status"] == "changed" and (doc["notes"], doc["undo"]) == (planned["notes"], planned["undo"])
    now = versions(store)
    assert {v["version_id"]: v["storage_class"] for v in now} == {first: "STANDARD", doc["version_id"]: cls}
    assert now[0]["latest"] and now[0]["version_id"] == doc["version_id"]
    command = doc["undo"].removeprefix("To undo this: ").split(". It brings")[0]
    ok(store.files, *shlex.split(command)[1:])
    ok(store.files, "get", BUCKET, KEY, str(tmp_path / "copy"))
    assert (tmp_path / "copy").read_bytes() == b"one" and versions(store)[0]["storage_class"] == "STANDARD"


def test_an_archived_file_is_refused_until_it_is_restored(store):  # noqa: F811
    version = put(store, KEY, "GLACIER")
    code, out, err = tw(store.files, "class", BUCKET, KEY, "STANDARD", "--apply")
    assert code == 1 and not out and "restore-object" in err and "Nothing was changed." in err
    restored(store, KEY, version)
    doc = ok(store.files, "class", BUCKET, KEY, "standard", "--apply")
    assert versions(store)[0]["storage_class"] == "STANDARD" and "must be restored from the archive first" in doc["undo"]


def test_the_same_class_a_missing_file_and_an_unknown_class(store):  # noqa: F811
    put(store, KEY, "STANDARD_IA")
    code, _, err = tw(store.files, "class", BUCKET, KEY, "standard-ia")
    assert code == 1 and "has the storage class Infrequent Access already" in err
    code, _, err = tw(store.files, "class", BUCKET, "none.txt", "GLACIER")
    assert code == 1 and "There is no file none.txt" in err
    with pytest.raises(SystemExit, match="2"):
        tw(store.files, "class", BUCKET, KEY, "FROZEN")


class Client:
    """One file as HeadObject tells it, and what is sent."""

    def __init__(self, status="Enabled", made="v2", error=None, **head):
        self.head, self.status, self.made, self.error, self.sent = {"VersionId": "v1", "ContentLength": GB, **head}, status, made, error, []

    def head_object(self, **kw):
        return self.head

    def get_bucket_versioning(self, **kw):
        if not self.status:
            raise refused("AccessDenied")
        return {"Status": self.status} if self.status != "off" else {}

    def copy_object(self, **kw):
        self.sent.append(kw)
        if self.error:
            raise refused(self.error)
        return {"VersionId": self.made} if self.made else {}


def refused(code):
    from botocore.exceptions import ClientError
    return ClientError({"Error": {"Code": code, "Message": ""}, "ResponseMetadata": {"HTTPStatusCode": 400}}, "CopyObject")


def preview(client, cls, region="us-east-1", bucket="b"):
    return M.preview(client, bucket, "1", "k", cls, region, NOW)


def test_the_fees_are_worked_out_for_the_file():
    doc = preview(Client(ContentLength=1000 * GB), "GLACIER")
    assert doc["early_delete_cost"] == pytest.approx(1000 * 0.0036 * 3) and "at most $10.80." in doc["notes"][0]
    old = Client(ContentLength=1000 * GB, StorageClass="GLACIER_IR", LastModified=NOW - timedelta(days=30))
    words = " ".join(preview(old, "STANDARD")["notes"])
    assert "after 30 days of its minimum of 90. The older version stays there" in words and "at most $8.00." in words
    assert "The copy costs $30.00 once, with the fee to read it out of Glacier Instant Retrieval." in words
    old.status, old.head["VersionId"] = "off", None
    assert "S3 charges the other 60 days as an early-delete fee, at most $8.00." in " ".join(preview(old, "STANDARD")["notes"])
    old.head["LastModified"] = NOW - timedelta(days=200)
    assert "S3 does not say when that was" in " ".join(preview(old, "STANDARD")["notes"])
    small = " ".join(preview(Client(ContentLength=10), "STANDARD_IA", "ap-southeast-2")["notes"])
    assert "as 128 KB" in small and "us-east-1's prices" in small


@pytest.mark.parametrize("status, was, made, kept, undo", [
    ("Enabled", "v1", "v2", "stays as an older version", "tw-s3 restore b k v1."),
    ("Enabled", "null", "v2", "stays as an older version", "tw-s3 restore b k null."),
    ("Suspended", "v1", "null", "replaces any version without an ID", "tw-s3 restore b k v1."),
    ("Suspended", "null", "null", "does not stay as an older version", "restore the file from the archive first"),
    ("off", None, None, "no older version stays", "tw-s3 class --apply b k STANDARD."),
    ("", None, None, "may not read whether versioning is on", "tw-s3 class --apply b k STANDARD.")])
def test_the_way_back_for_every_state_of_versioning(status, was, made, kept, undo):
    client = Client(status, made, VersionId=was)
    doc = preview(client, "GLACIER")
    assert kept in " ".join(doc["notes"]) and undo in doc["undo"] and "at least 90 days" in doc["undo"]
    done = M.change(client, "b", "1", doc)
    assert done["undo"] == doc["undo"] and done["version_id"] == made
    assert client.sent[0]["CopySource"] == {"Bucket": "b", "Key": "k", **({"VersionId": was} if was else {})}


def test_a_file_written_over_meanwhile_is_left_alone():
    client = Client(error="PreconditionFailed", ETag='"e"')
    with pytest.raises(F.FilesRefused, match="written over while this ran"):
        M.change(client, "b", "1", preview(client, "GLACIER"))
    assert client.sent[0]["CopySourceIfMatch"] == '"e"'


def test_a_directory_bucket_is_refused():
    with pytest.raises(F.FilesRefused, match="Express One Zone"):
        preview(Client(), "GLACIER", bucket="x--use1-az4--x-s3")


def test_a_large_file_goes_in_parts_under_its_own_name(monkeypatch):
    seen = {}

    def parts(client, bucket, owner, key, version, found, storage, say, *, what, again, keep):
        seen.update(version=version, storage=storage, what=what)
        return {"VersionId": "v2"}, [F.TAGS_NOT_READ]
    monkeypatch.setattr(F, "_copy_in_parts", parts)
    client = Client(ContentLength=F.COPY_MAX_BYTES + 1)
    doc = M.change(client, "b", "1", preview(client, "DEEP_ARCHIVE"))
    assert seen == {"version": "v1", "storage": {"StorageClass": "DEEP_ARCHIVE"}, "what": "storage class change"}
    assert F.TAGS_NOT_READ in doc["notes"] and not client.sent


# ------------------------------------------------------------ the bucket's rules

def lifecycle(rules):
    return Plan(bucket="b", region="us-east-1", account_id="1", request={}, calls=(Call(
        "PutBucketLifecycleConfiguration", {"Bucket": "b", "LifecycleConfiguration": {"Rules": rules}}, "rules"),),
        expected={}, notes=(), action="change")


def test_the_undo_note_of_a_bucket_rule_says_that_moved_files_stay():
    [line] = [x for x in UNDO.steps(lifecycle(list(T.rules(["GLACIER:90"]))), True) if "stay there" in x]
    assert "minimum days" in line and "tw-s3 class b KEY STANDARD --apply" in line and "restored from the archive" in line
    assert not [x for x in UNDO.steps(lifecycle([{"ID": "x", "Expiration": {"Days": 9}}]), True) if "stay there" in x]


def test_a_bucket_plan_says_the_minimum_days_before_the_saving(places):  # noqa: F811
    code, text, err = run(["storage", B, "STANDARD_IA:30+GLACIER:90"], places.sample.aws)
    assert code == 0, err
    assert text.index("must be restored before reading") < text.index("Saves $") < text.index("ceilings from list prices")


# ------------------------------------------------------------ what a copy of a file onto itself does not bring along

class BucketSays:
    """The bucket's own settings, as S3 answers them; None: the sign-in may not read them."""

    def __init__(self, ownership="BucketOwnerEnforced", algorithm="AES256", key=None):
        self.ownership, self.algorithm, self.key = ownership, algorithm, key

    def get_bucket_ownership_controls(self, **kw):
        if self.ownership is None:
            raise PermissionError("made up")
        return {"OwnershipControls": {"Rules": [{"ObjectOwnership": self.ownership}]}}

    def get_bucket_encryption(self, **kw):
        if self.algorithm is None:
            raise PermissionError("made up")
        rule = {"SSEAlgorithm": self.algorithm, **({"KMSMasterKeyID": self.key} if self.key else {})}
        return {"ServerSideEncryptionConfiguration": {"Rules": [{"ApplyServerSideEncryptionByDefault": rule}]}}


WITH_KEY = {"ServerSideEncryption": "aws:kms", "SSEKMSKeyId": "key-1"}


@pytest.mark.parametrize("bucket, found, said", [
    (BucketSays(), {"ServerSideEncryption": "AES256"}, False),
    (BucketSays(algorithm="aws:kms", key="key-1"), WITH_KEY, False),     # the bucket's key, no access list
    (BucketSays(), WITH_KEY, True),                                      # a key of its own
    (BucketSays(algorithm="aws:kms", key="key-2"), WITH_KEY, True),
    (BucketSays(algorithm=None), WITH_KEY, True),                        # may have one
    (BucketSays(ownership="ObjectWriter"), {"ServerSideEncryption": "AES256"}, True),
    (BucketSays(ownership=None), {"ServerSideEncryption": "AES256"}, True)])
def test_the_copy_says_when_it_leaves_the_files_own_key_or_access_list_behind(bucket, found, said):
    assert F.new_copy_note(bucket, "b", "111122223333", found) == (
        "The new copy uses the bucket's encryption and access, not the file's own." if said else "")


def test_the_plan_and_the_restore_say_it(store, monkeypatch):  # noqa: F811
    first = put(store, KEY, "STANDARD")
    assert F.NEW_COPY not in ok(store.files, "class", BUCKET, KEY, "STANDARD_IA")["notes"]
    monkeypatch.setattr(F.WHOSE, "on", lambda *a: True)
    assert F.NEW_COPY in ok(store.files, "class", BUCKET, KEY, "STANDARD_IA")["notes"]
    put(store, KEY, "STANDARD")
    assert F.NEW_COPY in ok(store.files, "restore", BUCKET, KEY, first)["notes"]
