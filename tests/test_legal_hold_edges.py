"""Legal holds on and off, with and without retention, on current and older versions and on deletes: rm, restore, class,
the folder commands and the plans say what is blocked and until when, and do what they say. Offline: the made-up files
of sample mode, or Moto (TW_S3_TEST_MOTO=1), which refuses to delete a held version as S3 does."""

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from tidewater_s3 import files as F
from tidewater_s3.change import plan_change
from tidewater_s3.empty import lock_wait, plan_empty
from tidewater_s3.recipe import BucketRequest, lock_notes
from tidewater_s3.sample import ACCOUNT as SAMPLE_ACCOUNT
from tidewater_s3.sample import SampleError
from tidewater_s3.settings import Settings

from conftest import ACCOUNT
from test_files import access, head_bucket
from test_lock_existing import bucket, sample  # noqa: F401  (the fixture: the made-up account)
from test_s3_round_trip import backend  # noqa: F401  (the fixture: Moto, or the sample with no network)
from test_versioned_objects import BUCKET, KEY, tw

NOW = datetime.now(timezone.utc)
SOON, PAST = NOW + timedelta(days=30), NOW - timedelta(days=1)
HOLD_ENDS = "someone with s3:PutObjectLegalHold removes the hold"
BYPASS = "s3:BypassGovernanceRetention"
NO_LOCK_SEEN = "S3 shows no lock on the copy"


@pytest.fixture
def store(backend):  # noqa: F811
    """A bucket with object lock on and no default retention."""
    if backend is None:
        import boto3
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET, ObjectLockEnabledForBucket=True)
        files = F.FilesAccess(None, Settings())
    else:
        files = F.SampleFilesAccess(ACCOUNT, [BUCKET], NOW)
        client = files.files
        client.files.clear()
        client.locks[BUCKET] = None

    def put(body=b"one", key=KEY, **lock):
        return client.put_object(Bucket=BUCKET, Key=key, Body=body, **lock)["VersionId"]

    def hold(status, version, key=KEY):
        client.put_object_legal_hold(Bucket=BUCKET, Key=key, VersionId=version, LegalHold={"Status": status})

    def default(mode, days):
        client.locks[BUCKET] = (mode, days)

    return SimpleNamespace(files=files, client=client, moto=backend is None, put=put, hold=hold, default=default,
                           head=lambda v: client.head_object(Bucket=BUCKET, Key=KEY, VersionId=v))


def retention(mode="GOVERNANCE", until=SOON):
    return {"ObjectLockMode": mode, "ObjectLockRetainUntilDate": until}


def ok(store, *argv):
    code, out, err = tw(store.files, *argv)
    assert code == 0, (argv, out, err)
    return " ".join(out.split())


# ------------------------------------------------------------ the words

@pytest.mark.parametrize("head, says, silent", [
    ({"ObjectLockLegalHoldStatus": "ON"}, [HOLD_ENDS], ["both", "retention ends", BYPASS]),
    (retention(), ["until its retention ends (", BYPASS], [HOLD_ENDS, "both"]),
    (retention("COMPLIANCE"), ["until its retention ends ("], [HOLD_ENDS, BYPASS]),
    ({**retention(), "ObjectLockLegalHoldStatus": "OFF"}, ["until its retention ends (", BYPASS], [HOLD_ENDS]),
    # The bypass permission does not get past a hold, so it is not named as a way out.
    ({**retention(), "ObjectLockLegalHoldStatus": "ON"}, ["until both its retention ends (", HOLD_ENDS], [BYPASS]),
    ({**retention(until=PAST), "ObjectLockLegalHoldStatus": "ON"}, ["until " + HOLD_ENDS, "retention ended"], ["both", BYPASS]),
])
def test_the_note_says_what_is_blocked_and_until_when(head, says, silent):
    note = F._lock_note(head)
    assert "deleting that version for good is blocked, for clean-up rules too" in note
    assert all(s in note for s in says) and not any(s in note for s in silent), note


@pytest.mark.parametrize("head", [{}, {"ObjectLockLegalHoldStatus": "OFF"}, retention(until=PAST),
                                  {**retention("COMPLIANCE", PAST), "ObjectLockLegalHoldStatus": "OFF"}])
def test_nothing_is_blocked_once_the_hold_is_off_and_the_retention_over(head):
    assert F._lock_note(head) == ""


# ------------------------------------------------------------ rm

def test_rm_of_a_held_file_goes_on_and_the_version_stays_held(store):
    version = store.put(ObjectLockLegalHoldStatus="ON")
    said = ok(store, "rm", BUCKET, KEY, "--confirm", KEY)
    assert "every version is kept" in said and HOLD_ENDS in said
    assert store.head(version)["ObjectLockLegalHoldStatus"] == "ON"
    assert "legal hold on" in ok(store, "files", BUCKET, "notes", "--versions", "--object-lock")


def test_rm_after_the_hold_is_removed_says_nothing_of_it(store):
    version = store.put(ObjectLockLegalHoldStatus="ON")
    store.hold("OFF", version)
    assert "Object Lock" not in ok(store, "rm", BUCKET, KEY, "--confirm", KEY)


def test_removing_the_hold_leaves_the_retention(store):
    version = store.put(ObjectLockLegalHoldStatus="ON", **retention("COMPLIANCE"))
    store.hold("OFF", version)
    said = ok(store, "rm", BUCKET, KEY, "--confirm", KEY)
    assert "legal hold off" in said and "its retention ends" in said and HOLD_ENDS not in said


def test_what_the_note_says_is_blocked_is_refused(store):
    """The claim itself, against Moto: a held version cannot be deleted for good, also by someone who bypasses governance
    mode, and goes once the hold is off."""
    if not store.moto:
        pytest.skip("the sample never removes a version")
    from botocore.exceptions import ClientError
    version = store.put(ObjectLockLegalHoldStatus="ON", **retention())
    ok(store, "rm", BUCKET, KEY, "--confirm", KEY)
    one = {"Bucket": BUCKET, "Key": KEY, "VersionId": version, "BypassGovernanceRetention": True}
    with pytest.raises(ClientError) as e:
        store.client.delete_object(**one)
    assert F.error_code(e.value) == "AccessDenied"
    store.hold("OFF", version)
    store.client.delete_object(**one)
    assert f"no version {version}" in tw(store.files, "restore", BUCKET, KEY, version)[2]


# ------------------------------------------------------------ restore and class

def test_restore_of_a_held_older_version_says_the_copy_is_not_held(store):
    old = store.put(b"one", ObjectLockLegalHoldStatus="ON")
    store.put(b"two")
    said = ok(store, "restore", BUCKET, KEY, old)
    assert HOLD_ENDS in said and NO_LOCK_SEEN in said and "have a hold set on it" in said
    assert store.head(old)["ObjectLockLegalHoldStatus"] == "ON"
    new = json.loads(tw(store.files, "files", BUCKET, "notes", "--versions", "--object-lock", "--json")[1])["files"][0]["versions"][0]
    assert new["latest"] and new["object_lock"]["legal_hold"] != "ON"


def test_restore_says_which_default_lock_the_copy_got(store):
    if store.moto:
        pytest.skip("Moto refuses CopyObject into a bucket with default retention without a checksum header")
    store.default("GOVERNANCE", 7)
    old = store.put(b"one", ObjectLockLegalHoldStatus="ON")
    store.put(b"two")
    said = ok(store, "restore", BUCKET, KEY, old)
    assert "The copy has the bucket's default lock: Object Lock governance mode, retention ends" in said
    assert NO_LOCK_SEEN not in said


COPY_LOCKED = "The copy has the bucket's default lock: Object Lock"
COPY_KEPT = "Deleting the copy for good is blocked, for clean-up rules too, until its retention ends."


@pytest.mark.parametrize("mode, sooner", [("GOVERNANCE", True), ("COMPLIANCE", False)])
def test_restore_of_an_unlocked_version_says_the_copy_got_the_default_lock(store, mode, sooner):
    """The older version was written before the bucket had a default lock, so nothing protects it; the copy is locked."""
    if store.moto:
        pytest.skip("Moto refuses CopyObject into a bucket with default retention without a checksum header")
    old = store.put(b"one")
    store.put(b"two")
    store.default(mode, 7)
    said = ok(store, "restore", BUCKET, KEY, old)
    assert f"{COPY_LOCKED} {mode.lower()} mode, retention ends" in said and COPY_KEPT in said
    assert (BYPASS in said) == sooner
    assert "The original version keeps its protection" not in said and "Legal hold" not in said and "To undo this" in said
    doc = json.loads(tw(store.files, "restore", BUCKET, KEY, old, "--json")[1])
    assert any(n.startswith(COPY_LOCKED) for n in doc["notes"])
    new = json.loads(tw(store.files, "files", BUCKET, "notes", "--versions", "--object-lock", "--json")[1])["files"][0]["versions"][0]
    assert new["latest"] and new["object_lock"]["mode"] == mode, "what restore says is what the listing shows"


def test_restore_in_a_bucket_with_no_default_lock_says_nothing_of_a_lock(store):
    old = store.put(b"one")
    store.put(b"two")
    said = ok(store, "restore", BUCKET, KEY, old)
    assert "lock" not in said.lower() and "To undo this" in said


def test_a_copy_of_an_unlocked_version_that_cannot_be_looked_at_is_still_restored():
    fa, stub, _ = access()
    head_bucket(stub)
    stub.add_response("head_object", {"VersionId": "v1", "ContentLength": 3})
    stub.add_response("head_object", {"VersionId": "v2", "ContentLength": 3})
    stub.add_response("get_bucket_versioning", {"Status": "Enabled"})
    stub.add_response("copy_object", {"VersionId": "v3"})
    stub.add_client_error("head_object", "403", http_status_code=403)
    code, out, err = tw(fa, "restore", BUCKET, KEY, "v1")
    assert code == 0 and "lock" not in out.lower() and "To undo this" in out, err
    stub.assert_no_pending_responses()


def test_restore_of_a_version_whose_hold_was_removed_is_as_usual(store):
    old = store.put(b"one", ObjectLockLegalHoldStatus="ON")
    store.put(b"two")
    store.hold("OFF", old)
    said = ok(store, "restore", BUCKET, KEY, old)
    assert "Object Lock" not in said and "Legal hold" not in said


def test_a_copy_that_cannot_be_looked_at_is_still_restored():
    fa, stub, _ = access()
    head_bucket(stub)
    stub.add_response("head_object", {"VersionId": "v1", "ContentLength": 3, "ObjectLockLegalHoldStatus": "ON"})
    stub.add_response("head_object", {"VersionId": "v2", "ContentLength": 3})
    stub.add_response("get_bucket_versioning", {"Status": "Enabled"})
    stub.add_response("copy_object", {"VersionId": "v3"})
    stub.add_client_error("head_object", "403", http_status_code=403)
    code, out, err = tw(fa, "restore", BUCKET, KEY, "v1")
    assert code == 0 and "Legal holds do not transfer" in out and NO_LOCK_SEEN not in out, err
    stub.assert_no_pending_responses()


def test_a_class_change_of_a_held_file_says_the_older_version_stays_held(store):
    version = store.put(ObjectLockLegalHoldStatus="ON")
    for more in ((), ("--apply",)):
        said = ok(store, "class", BUCKET, KEY, "STANDARD_IA", *more)
        assert HOLD_ENDS in said and "The change is not blocked" in said and "Legal holds do not transfer" in said
    assert store.head(version)["ObjectLockLegalHoldStatus"] == "ON"


# ------------------------------------------------------------ a whole folder

def test_a_folder_with_a_held_file_is_deleted_and_brought_back(store, tmp_path):
    conf = tmp_path / "s.toml"
    conf.write_text(f'state_dir = "{tmp_path / "state"}"\n')
    held = store.put(ObjectLockLegalHoldStatus="ON")
    store.put(key="notes/b.txt")
    code, out, _ = tw(store.files, "rm", BUCKET, "notes", "--folder", "--settings", str(conf), typed="\n")
    assert "legal holds do not stop this" in out and "nothing was deleted" in out
    ok(store, "rm", BUCKET, "notes", "--folder", "--confirm", "notes/", "--settings", str(conf))
    [note] = (tmp_path / "state" / "deleted-files").iterdir()
    said = ok(store, "restore", BUCKET, "--deleted", str(note), "--settings", str(conf))
    assert "Restored 2 of 2 files" in said and "1 file: the older version is under object lock or a legal hold" in said
    assert store.head(held)["ObjectLockLegalHoldStatus"] == "ON"


# ------------------------------------------------------------ plans

def test_a_plan_that_locks_a_bucket_names_legal_holds():
    for mode in ("governance", "compliance"):
        assert "legal hold" in " ".join(lock_notes(mode, 30))


@pytest.mark.parametrize("locked", [True, False])
def test_a_shorter_life_for_old_versions_says_the_lock_comes_first(sample, locked):  # noqa: F811
    name = bucket(sample, "ledger-prod-use1" if locked else "crm-prod-use1")
    plan = plan_change(lambda region: sample.aws.s3(region), SAMPLE_ACCOUNT, sample.settings, name, old_version_days=1)
    said = " ".join(plan.notes)
    assert "They cannot be brought back" in said and ("under a legal hold only after someone removes the hold" in said) == locked


def test_emptying_a_bucket_locked_by_hand_names_the_lock_and_holds(sample):  # noqa: F811
    """Its tags record no lock, so the plan said nothing of it."""
    name = bucket(sample, "crm-prod-use1")
    assert "legal hold" not in " ".join(plan_empty(sample.aws.s3, SAMPLE_ACCOUNT, sample.settings, name).notes)
    sample.aws.s3("us-east-1").put_object_lock_configuration(Bucket=name, ObjectLockConfiguration={
        "ObjectLockEnabled": "Enabled", "Rule": {"DefaultRetention": {"Mode": "GOVERNANCE", "Days": 5}}})
    said = " ".join(plan_empty(sample.aws.s3, SAMPLE_ACCOUNT, sample.settings, name).notes)
    assert "up to 5 days" in said and "legal hold stays until someone removes the hold" in said


def test_the_wait_of_a_lock_set_by_hand_is_not_the_buckets_retention():
    unlocked = BucketRequest("sales", "ledger", "dev", "internal", 90)
    assert "up to 5 days" in lock_wait(unlocked, {"object_lock": {"mode": "GOVERNANCE", "days": 5}})


# ------------------------------------------------------------ the stand-in answers as S3 does

def test_the_sample_refuses_what_s3_refuses(store):
    if store.moto:
        pytest.skip("the sample's own")
    version = store.put()
    with pytest.raises(SampleError, match="not ON or OFF"):
        store.hold("MAYBE", version)
    with pytest.raises(SampleError, match="versioning"):
        store.client.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Suspended"})
    store.client.locks.clear()
    with pytest.raises(SampleError, match="missing Object Lock"):
        store.hold("ON", version)
    with pytest.raises(SampleError, match="missing Object Lock"):
        store.put(ObjectLockLegalHoldStatus="ON")
