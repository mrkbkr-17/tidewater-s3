"""Sample mode has one made-up file under retention and a legal hold, in each made-up bucket with object lock on, so
tw-s3 files --object-lock has something to show. Offline: sample mode only, no AWS."""

import io
import json
from datetime import datetime, timedelta, timezone

import pytest
from tidewater_s3 import files as F
from tidewater_s3.cli import main

LOCKED = "ledger-prod-euw1-r6d3"     # a made-up bucket with object lock on (governance, 2555 days by default)
PLAIN = "crm-prod-use1-k3x9"         # a made-up bucket without
NOW = datetime(2026, 12, 22, tzinfo=timezone.utc)


def tw(*argv):
    out, err = io.StringIO(), io.StringIO()
    code = main([*argv, "--sample"], out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def test_the_locked_sample_bucket_shows_a_file_under_retention_and_a_hold():
    code, out, err = tw("files", LOCKED, "closed", "--object-lock")
    assert code == 0, err
    [line] = [x for x in out.splitlines() if "2026-q3-ledger.csv" in x]
    assert "Object Lock governance mode, retention ends " in line and line.endswith("legal hold on")
    assert "Governance mode: the version is kept until its retention ends" in out
    assert "Legal hold: the version is kept until someone with s3:PutObjectLegalHold removes the hold" in out


def test_json_has_the_mode_the_end_and_the_hold():
    code, out, err = tw("files", LOCKED, "closed", "--object-lock", "--json")
    assert code == 0, err
    [found] = json.loads(out)["files"]
    lock = found["object_lock"]
    assert found["key"] == F.SAMPLE_HELD and lock["mode"] == "GOVERNANCE" and lock["legal_hold"] == "ON"
    assert datetime.fromisoformat(lock["retain_until"].replace("Z", "+00:00")) > datetime.now(timezone.utc) + timedelta(days=2000)


def test_a_bucket_without_object_lock_has_no_such_file():
    code, out, err = tw("files", PLAIN, "--json")
    assert code == 0, err
    assert "closed/" not in [f["key"] for f in json.loads(out)["folders"]]


def test_lock_as_takes_the_lock_from_the_samples_own_bucket():
    # What the command line does for every made-up bucket, and what the pages' Files card can do for its one bucket.
    from tidewater_s3.sample import Sample
    from tidewater_s3.settings import Settings
    sample = Sample(Settings())
    try:
        world = sample.aws.world
        files = F.SampleFiles([LOCKED, PLAIN], NOW)
        assert files.lock_as(LOCKED, world.buckets[LOCKED]) is True
        assert files.locks[LOCKED] == ("GOVERNANCE", 2555)
        assert files.head_object(Bucket=LOCKED, Key=F.SAMPLE_HELD)["ObjectLockLegalHoldStatus"] == "ON"
        assert files.lock_as(PLAIN, world.buckets[PLAIN]) is False and files.lock_as(PLAIN, None) is False
        assert PLAIN not in files.locks and (PLAIN, F.SAMPLE_HELD) not in files.files
    finally:
        sample.close()


def test_the_stand_in_answers_for_the_held_file_and_the_default_lock():
    files = F.SampleFiles([LOCKED], NOW)
    files.lock_on(LOCKED, ("GOVERNANCE", 2555))
    head = files.head_object(Bucket=LOCKED, Key=F.SAMPLE_HELD)
    assert head["ObjectLockLegalHoldStatus"] == "ON" and head["ObjectLockRetainUntilDate"] > NOW
    # An upload gets the bucket's default retention, as in S3; a bucket with no default gives the file a year.
    files.put_object(Bucket=LOCKED, Key="new.txt", Body=b"x")
    assert files.head_object(Bucket=LOCKED, Key="new.txt")["ObjectLockMode"] == "GOVERNANCE"
    files.lock_on(LOCKED)
    assert files.locks[LOCKED] is None
    assert files.head_object(Bucket=LOCKED, Key=F.SAMPLE_HELD)["ObjectLockRetainUntilDate"] == NOW + timedelta(days=345)


@pytest.mark.usefixtures("end_user_services")
def test_the_files_card_of_the_sample_lists_the_held_file(tmp_path):
    from tidewater_s3 import file_buttons as B
    from tidewater_s3.sample import Sample
    from tidewater_s3.settings import Settings
    from tidewater_s3.web import BucketsTool, S3Service, openapi_doc
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path / "state")
    try:
        tool = BucketsTool(sm.settings, sm.aws, sm.state, clock=lambda: NOW.timestamp())
        service = S3Service(tool, open=True, tool_id=sm.settings.plugin_id, openapi_doc=openapi_doc())
        for headers in ({B.DRAWS_HEADER: "files"}, {}):         # with the buttons, and an older console's list
            def keys(bucket, folder=""):
                status, doc = service.handle("GET", f"/v1/pages/buckets/{bucket}/files{folder}", headers, b"")
                assert status == 200, doc
                return [r["key"] for r in doc["rows"]]
            assert "closed/" in keys(LOCKED) and F.SAMPLE_HELD in keys(LOCKED, "?prefix=closed/")
            assert "closed/" not in keys(PLAIN)
    finally:
        sm.close()
