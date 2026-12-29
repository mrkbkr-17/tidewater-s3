"""Object lock, the edges: what governance and compliance mode mean wherever a lock is shown, a lock longer than the bucket
keeps its files refused in words, legal holds shown and named where they hold things up, and undo notes that say what
no undo takes back. Offline; the last test runs on Moto only (TW_S3_TEST_MOTO=1)."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from tidewater_s3 import files as F
from tidewater_s3 import protection as PR
from tidewater_s3 import undo as UNDO
from tidewater_s3.empty import lock_wait
from tidewater_s3.lock import plan_lock
from tidewater_s3.recipe import BucketRequest, PlanRefused, build_plan
from tidewater_s3.sample import ACCOUNT as SAMPLE_ACCOUNT
from tidewater_s3.settings import Settings

from conftest import ACCOUNT
from test_lock_existing import bucket, sample  # noqa: F401  (the fixture: the made-up account)
from test_s3_round_trip import backend  # noqa: F401  (the fixture: Moto, or the sample with no network)
from test_versioned_objects import BUCKET, KEY, tw

BYPASS = "only someone with the special permission s3:BypassGovernanceRetention"
NOBODY = "not even the account's root user"
VERSIONED = {"versioning": "Enabled"}


def req(mode="governance", days=30, retention=90):
    return BucketRequest("sales", "ledger", "dev", "internal", retention, object_lock=mode, lock_days=days)


def lock(mode="GOVERNANCE", days=1, hold=None):
    until = datetime.now(timezone.utc) + timedelta(days=days)
    return {"ObjectLockMode": mode, "ObjectLockRetainUntilDate": until, "ObjectLockLegalHoldStatus": hold}


# ------------------------------------------------------------ the two modes, on the bucket page

@pytest.mark.parametrize("mode, says, not_says", [("GOVERNANCE", BYPASS, NOBODY), ("COMPLIANCE", NOBODY, BYPASS)])
def test_the_bucket_page_says_what_the_mode_means(mode, says, not_says):
    details = PR.facts(VERSIONED, {"mode": mode, "days": 30}, None)[1]["details"]
    assert details.startswith("never off again") and says in details and not_says not in details
    assert "legal hold" in details and "--object-lock" in details


@pytest.mark.parametrize("mode", [None, "", "SOMETHING-NEW"])
def test_a_mode_that_is_missing_or_unknown_is_not_explained(mode):
    details = PR.facts(VERSIONED, {"mode": mode, "days": None}, None)[1]["details"]
    assert BYPASS not in details and NOBODY not in details and "legal hold" in details


def test_no_lock_says_nothing_about_holds():
    assert "legal hold" not in PR.facts(VERSIONED, None, None)[1]["details"]


# ------------------------------------------------------------ longer than allowed

def test_a_lock_longer_than_the_retention_is_refused_with_the_reason():
    with pytest.raises(PlanRefused) as e:
        build_plan(req(days=91), Settings(), ACCOUNT)
    words = e.value.problems["lock_days"]
    assert "1 to 90 days" in words and "a lock of 91 days would keep files too long" in words


def test_a_lock_as_long_as_the_retention_is_taken():
    assert build_plan(req(days=90), Settings(), ACCOUNT).expected["object_lock"]["days"] == 90


# ------------------------------------------------------------ files: retention that ran out, legal holds

def test_retention_that_ran_out_is_not_called_protection():
    over = F._lock(lock("COMPLIANCE", days=-1))
    assert "retention ended" in F._lock_words(over) and F._locks_explained([over]) == []
    assert F._lock_note(lock("COMPLIANCE", days=-1)) == ""


def test_a_legal_hold_outlasts_the_retention():
    head = lock("GOVERNANCE", days=-1, hold="ON")
    assert "legal hold on" in F._lock_note(head) and "keeps its protection" in F._lock_note(head)
    [line] = F._locks_explained([F._lock(head)])
    assert line.startswith("Legal hold") and "no end date" in line


def test_each_mode_is_explained_once():
    lines = F._locks_explained([F._lock(lock("GOVERNANCE")), F._lock(lock("GOVERNANCE")), F._lock(lock("COMPLIANCE", hold="OFF"))])
    assert len(lines) == 2 and BYPASS in lines[0] and NOBODY in lines[1]


@pytest.mark.parametrize("found", [{"object_lock": {"mode": None, "days": None}}, {"object_lock": {"mode": "GOVERNANCE", "days": 30}}])
def test_emptying_names_legal_holds(found):
    assert "legal hold stays until someone removes the hold" in lock_wait(req(), found)


# ------------------------------------------------------------ undo notes

@pytest.mark.parametrize("mode, says", [("governance", BYPASS), ("compliance", NOBODY)])
def test_the_undo_note_of_a_new_locked_bucket_says_what_stays(mode, says):
    lines = UNDO.steps(build_plan(req(mode), Settings(), ACCOUNT), made=True)
    assert lines[0].startswith("Delete the new bucket")
    said = " ".join(lines)
    assert "cannot be turned off again" in said and "What cannot be undone" in said and says in said
    assert "locked for 30 days" in said and "legal hold" in said


def test_the_undo_note_of_a_bucket_without_a_lock_is_as_before():
    plan = build_plan(BucketRequest("sales", "ledger", "dev", "internal", 90), Settings(), ACCOUNT)
    assert len(UNDO.steps(plan, made=True)) == 1


@pytest.mark.parametrize("mode, says", [("governance", BYPASS), ("compliance", NOBODY)])
def test_locking_an_existing_bucket_leaves_a_note_that_says_what_stays(sample, mode, says):
    name = bucket(sample, "crm-prod-use1")
    plan = plan_lock(sample.aws.s3, SAMPLE_ACCOUNT, sample.settings, name, mode, 3)
    lines = UNDO.steps(plan, made=True)
    said = " ".join(lines)
    assert lines[0].startswith("Object lock cannot be turned off again") and "locked for 3 days" in said and says in said
    assert "before the lock was turned on are not locked" in lines[-1]
    assert UNDO.no_way(plan)


def test_a_repair_that_puts_a_lock_back_says_what_stays():
    made = build_plan(req("compliance", 30), Settings(), ACCOUNT)
    with_lock = replace(made, action="fix")
    without = replace(with_lock, calls=tuple(c for c in made.calls if c.operation != "PutObjectLockConfiguration"))
    assert NOBODY in UNDO.steps(with_lock, made=True)[-1]
    assert "What cannot be undone" not in " ".join(UNDO.steps(without, made=True))


def test_nothing_made_is_nothing_to_undo():
    assert UNDO.steps(build_plan(req(), Settings(), ACCOUNT), made=False) == [UNDO.NOTHING]


# ------------------------------------------------------------ the whole way, on Moto

def test_holds_and_modes_in_a_listing(backend):  # noqa: F811
    if backend is not None:
        pytest.skip("Object Lock needs Moto")
    import boto3
    client = boto3.client("s3", region_name="us-east-1")
    client.create_bucket(Bucket=BUCKET, ObjectLockEnabledForBucket=True)
    client.put_object(Bucket=BUCKET, Key=KEY, Body=b"kept", **lock("GOVERNANCE", hold="ON"))
    files = F.FilesAccess(None, Settings())
    for more in ((), ("--versions",)):
        code, out, err = tw(files, "files", BUCKET, "notes", "--object-lock", *more)
        assert code == 0, err
        assert "legal hold on" in out and "Governance mode: the version is kept" in out and "Legal hold: the version" in out
        assert "Compliance mode:" not in out
    code, out, err = tw(files, "files", BUCKET, "notes")
    assert code == 0 and "Legal hold" not in out
