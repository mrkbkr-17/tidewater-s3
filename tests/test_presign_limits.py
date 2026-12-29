"""Share link limits on the sample and Moto. Moto does not enforce signed expiry."""
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

import pytest
from botocore.exceptions import ClientError

from tidewater_s3 import files as F
from tidewater_s3.settings import Settings

from test_s3_round_trip import backend  # noqa: F401
from test_versioned_objects import BUCKET, KEY, ok, store, tw  # noqa: F401


@pytest.mark.parametrize("hours", [1, 168])
def test_signed_limit_and_unknown_session(store, monkeypatch, hours):
    store.put(b"one")
    monkeypatch.setattr(store.files, "sign_in_ends", lambda: None)
    monkeypatch.setattr(store.files, "sign_in_kind", lambda: None)
    doc = ok(store.files, "link", BUCKET, KEY, "--hours", str(hours))
    field = "X-Amz-Expires" if store.moto else "expires"
    assert parse_qs(urlsplit(doc["url"]).query)[field] == [str(hours * 3600)]
    assert doc["ends"] == doc["works_until"]
    assert any("unknown" in note for note in doc["notes"])
    assert any("sync the clock" in note for note in doc["notes"])


@pytest.mark.parametrize("hours", ["0", "169"])
def test_bad_hours(store, hours):
    code, out, err = tw(store.files, "link", BUCKET, KEY, "--hours", hours)
    assert code and not out and "1 to 168 hours" in err and "7 days" in err


def test_sign_in_cuts_link_short(store, monkeypatch):
    store.put(b"one")
    end = datetime.now(timezone.utc) + timedelta(minutes=30)
    monkeypatch.setattr(store.files, "sign_in_ends", lambda: end)
    doc = ok(store.files, "link", BUCKET, KEY)
    assert doc["works_until"] == end.strftime("%Y-%m-%dT%H:%M:%SZ") < doc["ends"]
    code, out, _ = tw(store.files, "link", BUCKET, KEY)
    assert code == 0 and "Requested 24 hours. Ends sooner" in out and "Your sign-in runs out" in out


ARN = "arn:aws:sts::111122223333:"
USER = "arn:aws:iam::111122223333:user/dana"


@pytest.mark.parametrize("arn, temporary, kind", [
    (ARN + "assumed-role/AWSReservedSSO_Work_0123/dana", True, F.SSO_SIGN_IN),
    (ARN + "assumed-role/reports/dana", True, F.ROLE_SIGN_IN),
    (ARN + "assumed-role/reports/dana", None, F.ROLE_SIGN_IN),
    (ARN + "federated-user/dana", True, F.TEMPORARY_SIGN_IN),
    (USER, True, F.TEMPORARY_SIGN_IN),
    (USER, False, F.PERMANENT_KEY),
    ("arn:aws:iam::111122223333:root", False, F.PERMANENT_KEY),
    (USER, None, None),
    ("", False, None),
])
def test_kind_of_sign_in(arn, temporary, kind):
    assert F.kind_of_sign_in(arn, temporary) is kind


@pytest.mark.parametrize("token, kind", [("made-up", F.TEMPORARY_SIGN_IN), (None, F.PERMANENT_KEY)])
def test_a_users_keys_are_temporary_when_they_have_a_token(monkeypatch, token, kind):
    class Session:
        def get_credentials(self):
            return type("C", (), {"token": token})()

    files = F.FilesAccess(None, Settings(), session=Session())
    monkeypatch.setattr(files, "who", lambda: {"arn": USER, "account": "111122223333"})
    assert files.sign_in_kind() is kind


@pytest.mark.parametrize("kind, most", [(F.SSO_SIGN_IN, 12), (F.ROLE_SIGN_IN, 12), (F.TEMPORARY_SIGN_IN, 36)])
def test_a_link_ends_by_the_longest_its_kind_of_sign_in_lasts(store, monkeypatch, kind, most):
    store.put(b"one")
    monkeypatch.setattr(store.files, "sign_in_ends", lambda: None)
    monkeypatch.setattr(store.files, "sign_in_kind", lambda: kind)
    doc = ok(store.files, "link", BUCKET, KEY, "--hours", "168")
    ends, until = (datetime.fromisoformat(doc[k].replace("Z", "+00:00")) for k in ("ends", "works_until"))
    assert ends - until == timedelta(hours=168 - most)
    assert f"{kind.words} lasts at most {most} hours" in doc["notes"][0]
    doc = ok(store.files, "link", BUCKET, KEY, "--hours", str(most))     # within the limit: not cut
    assert doc["ends"] == doc["works_until"] and "unknown" in doc["notes"][0]


def test_a_permanent_key_gives_the_full_seven_days(store, monkeypatch):
    store.put(b"one")
    monkeypatch.setattr(store.files, "sign_in_ends", lambda: None)
    monkeypatch.setattr(store.files, "sign_in_kind", lambda: F.PERMANENT_KEY)
    doc = ok(store.files, "link", BUCKET, KEY, "--hours", "168")
    assert doc["ends"] == doc["works_until"] and "does not run out by itself" in doc["notes"][0]
    assert not any("unknown" in note for note in doc["notes"])
    code, out, _ = tw(store.files, "link", BUCKET, KEY, "--hours", "168")
    assert code == 0 and "Up to 168 hours (until " in out


def test_a_known_end_wins_and_signing_in_for_longer_is_not_advised_past_the_limit(store, monkeypatch):
    store.put(b"one")
    end = datetime.now(timezone.utc) + timedelta(hours=8)
    monkeypatch.setattr(store.files, "sign_in_ends", lambda: end)
    monkeypatch.setattr(store.files, "sign_in_kind", lambda: F.SSO_SIGN_IN)
    long, short = (ok(store.files, "link", BUCKET, KEY, "--hours", h) for h in ("168", "10"))
    assert long["works_until"] == short["works_until"] == end.strftime("%Y-%m-%dT%H:%M:%SZ")
    assert "at most 12 hours" in long["notes"][0] and "sign in for longer" not in long["notes"][0]
    assert "sign in for longer" in short["notes"][0]


def test_over_seven_days_is_refused_plainly_for_every_kind(store, monkeypatch):
    for kind in (F.SSO_SIGN_IN, F.ROLE_SIGN_IN, F.TEMPORARY_SIGN_IN, F.PERMANENT_KEY, None):
        monkeypatch.setattr(store.files, "sign_in_kind", lambda kind=kind: kind)
        code, out, err = tw(store.files, "link", BUCKET, KEY, "--hours", "169")
        assert code == 1 and not out
        assert "S3 allows no link over 7 days (168 hours), whatever the sign-in. No link was made." in err


def test_clock_error(store, monkeypatch):
    def skew(*args, **kwargs):
        raise ClientError({"Error": {"Code": "RequestTimeTooSkewed"}}, "HeadObject")

    monkeypatch.setattr(store.files.client("s3", "us-east-1"), "head_object", skew)
    code, out, err = tw(store.files, "link", BUCKET, KEY)
    assert code and not out and "Sync the clock" in err and "No link was made" in err
