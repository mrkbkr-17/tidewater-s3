"""The Sign-in status line (Settings > S3): the service's AWS session age, so the stopgap watchdog that
restarted tw-s3 serve after a run-out sign-in can be switched off. Offline: the same made-up machine
sign-in and before-send fake as test_signin_refresh.py."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from tidewater_s3 import console_settings as CS
from tidewater_s3.aws import AwsAccess
from tidewater_s3.web import _sign_in_status

from test_signin_refresh import ROLE, FakeAws, an_hour_passes, boto3_hooked, list_buckets, machine, make  # noqa: F401

NOW = datetime(2026, 12, 18, 6, 30, tzinfo=timezone.utc)


def test_role_session_age_and_renewals_are_noted(machine, monkeypatch):
    fake = FakeAws()
    boto3_hooked(monkeypatch, fake)
    access = make(AwsAccess, fake, ROLE)
    info = access.sign_in_status()
    assert info["kind"] == "role" and info["keys_at"] is None and info["renewals"] == 0
    assert CS.sign_in_line(info)["tone"] == "idle"

    list_buckets(access)
    info = access.sign_in_status()
    assert info["keys_at"] is not None and info["started"] == info["keys_at"]
    assert info["until"] - info["keys_at"] > timedelta(minutes=50)
    line = CS.sign_in_line(info)
    assert line["tone"] == "ok" and "keys for AWS are" in line["line"] and "Renewed 0 times" in line["line"]

    machine("OWNKEY2")
    fake.run_out.add("OWNKEY1")
    an_hour_passes(access)
    list_buckets(access)
    info = access.sign_in_status()
    assert info["renewals"] == 1 and info["started"] < info["keys_at"]
    assert "Renewed 1 time since" in CS.sign_in_line(info)["line"]


def test_a_failed_renewal_shows_broken_in_plain_words_then_mends(machine, monkeypatch):
    fake = FakeAws()
    boto3_hooked(monkeypatch, fake)
    access = make(AwsAccess, fake, ROLE)
    list_buckets(access)
    fake.run_out.add("OWNKEY1")
    an_hour_passes(access)
    with pytest.raises(Exception):
        list_buckets(access)
    info = access.sign_in_status()
    line = CS.sign_in_line(info)
    assert line["tone"] == "broken" and "sign-in has run out" in line["line"]
    assert "OWNKEY" not in str(line) and "made-up" not in str(line) and "111122223333" not in str(line)
    machine("OWNKEY2")
    list_buckets(access)
    info = access.sign_in_status()
    assert info["error"] is None and CS.sign_in_line(info)["tone"] == "ok"


def test_own_sign_in_without_a_role(machine, monkeypatch):
    fake = FakeAws()
    boto3_hooked(monkeypatch, fake)
    access = make(AwsAccess, fake, None)
    list_buckets(access)
    info = access.sign_in_status()
    assert info["kind"] == "own"
    assert "own sign-in was read again" in CS.sign_in_line(info)["line"]


def test_line_wording_by_age():
    base = {"kind": "role", "started": NOW - timedelta(hours=26, minutes=3), "renewals": 25,
            "keys_at": NOW - timedelta(minutes=12), "until": NOW + timedelta(minutes=48), "failed_at": None, "error": None}
    line = CS.sign_in_line(base, NOW)
    assert line["tone"] == "ok"
    assert line["line"].startswith("The tool's keys for AWS are 12 minutes old, good until 07:18 UTC.")
    assert "Renewed 25 times since the first sign-in 26 hours 3 minutes ago, with no restart." in line["line"]
    old = {**base, "keys_at": NOW - timedelta(hours=1, minutes=5), "until": NOW - timedelta(minutes=5)}
    line = CS.sign_in_line(old, NOW)
    assert line["tone"] == "attention" and "1 hour 5 minutes old and ran out at 06:25 UTC" in line["line"]
    failed = {**base, "failed_at": NOW - timedelta(seconds=30), "error": "The AWS sign-in has run out."}
    line = CS.sign_in_line(failed, NOW)
    assert line["tone"] == "broken" and "failed 30 seconds ago" in line["line"] and "still work until 07:18 UTC" in line["line"]
    assert CS._ago(3 * 86400 + 4 * 3600) == "3 days 4 hours" and CS._ago(60) == "1 minute"


def test_no_line_for_sample_stand_ins_or_nothing():
    assert CS.sign_in_line(None) is None
    assert CS.sign_in_line({"kind": "fixed"}) is None
    assert _sign_in_status(object()) is None

    class Broken:
        def sign_in_status(self):
            raise RuntimeError("no")
    assert _sign_in_status(Broken()) is None


def test_status_lines_put_sign_in_after_the_role_and_keep_eight():
    class St:
        def _read(self, _):
            return None
    info = {"kind": "own", "started": NOW, "renewals": 0, "keys_at": NOW, "until": None, "failed_at": None, "error": None}
    from tidewater_s3.settings import Settings
    lines = CS.status_lines(Settings(), St(), sign_in=info)
    assert [x["label"] for x in lines][:2] == ["Tool's role", "Sign-in"]
    assert len(lines) <= 8
