"""The machine sign-in is renewed on disk while tw-s3 serve runs: the session must read it again.

Fully offline: a made-up credentials file in a temp folder, and every request answered by a hook
before it is sent (botocore's before-send), which also notes the key that signed it. Times are moved
by setting the kept credentials' end, as an hour passing would.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import boto3
import pytest
from botocore.awsrequest import AWSResponse

from tidewater_s3.aws import AwsAccess
from tidewater_toolkit.aws import AwsAccess as KitAwsAccess
from tidewater_toolkit.aws import RoleSwitchFailed, aws_trouble

ROLE = "arn:aws:iam::111122223333:role/tidewater-buckets"
EMPTY_LIST = (b'<ListAllMyBucketsResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/"><Buckets/>'
              b"<Owner><ID>made-up</ID></Owner></ListAllMyBucketsResult>")
EXPIRED = (b"<ErrorResponse><Error><Type>Sender</Type><Code>ExpiredToken</Code>"
           b"<Message>The security token included in the request is expired</Message></Error>"
           b"<RequestId>1</RequestId></ErrorResponse>")


class Raw:
    def __init__(self, body: bytes) -> None:
        self.body = body

    def stream(self, **_):
        yield self.body


class FakeAws:
    """Answers STS AssumeRole and S3 ListBuckets; notes which key signed each request."""

    def __init__(self) -> None:
        self.signed: list[tuple[str, str]] = []  # (operation, access key)
        self.run_out: set[str] = set()  # own keys AWS no longer takes
        self.switches = 0

    def answer(self, request, event_name, **_):
        key = re.search(r"Credential=([^/]+)/", request.headers["Authorization"].decode()).group(1)
        operation = event_name.rsplit(".", 1)[-1]
        self.signed.append((operation, key))
        if key in self.run_out:
            return AWSResponse(request.url, 400, {}, Raw(EXPIRED))
        if operation == "AssumeRole":
            self.switches += 1
            end = (datetime.now(timezone.utc) + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
            body = (f'<AssumeRoleResponse xmlns="https://sts.amazonaws.com/doc/2011-06-15/"><AssumeRoleResult>'
                    f"<Credentials><AccessKeyId>ROLEKEY{self.switches}</AccessKeyId>"
                    f"<SecretAccessKey>made-up-secret</SecretAccessKey><SessionToken>made-up-token</SessionToken>"
                    f"<Expiration>{end}</Expiration></Credentials><AssumedRoleUser>"
                    f"<AssumedRoleId>AROAMADEUP:tidewater-buckets</AssumedRoleId>"
                    f"<Arn>arn:aws:sts::111122223333:assumed-role/tidewater-buckets/tidewater-buckets</Arn>"
                    f"</AssumedRoleUser></AssumeRoleResult><ResponseMetadata><RequestId>1</RequestId>"
                    f"</ResponseMetadata></AssumeRoleResponse>").encode()
            return AWSResponse(request.url, 200, {}, Raw(body))
        return AWSResponse(request.url, 200, {}, Raw(EMPTY_LIST))


@pytest.fixture
def machine(tmp_path, monkeypatch):
    """A made-up machine sign-in profile in a temp credentials file; renew(key) rewrites it."""
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_PROFILE",
                 "AWS_DEFAULT_PROFILE", "AWS_ROLE_ARN", "AWS_WEB_IDENTITY_TOKEN_FILE", "AWS_CONTAINER_CREDENTIALS_FULL_URI",
                 "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI"):
        monkeypatch.delenv(name, raising=False)
    config, credentials = tmp_path / "config", tmp_path / "credentials"
    config.write_text("[profile machine]\nregion = us-east-1\n")
    monkeypatch.setenv("AWS_CONFIG_FILE", str(config))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(credentials))
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")

    def renew(key: str) -> None:
        credentials.write_text(f"[machine]\naws_access_key_id = {key}\naws_secret_access_key = made-up-secret\n"
                               f"aws_session_token = made-up-token-{key}\n")
    renew("OWNKEY1")
    return renew


def boto3_hooked(monkeypatch, fake: FakeAws) -> None:
    """Sessions made anywhere (the kit, this tool) are answered by the fake."""
    real = boto3.Session

    def hooked(*args, **kwargs):
        session = real(*args, **kwargs)
        session.events.register("before-send", fake.answer)
        return session
    monkeypatch.setattr(boto3, "Session", hooked)


def an_hour_passes(access) -> None:
    """The kept keys are within botocore's last ten minutes: the next call must renew them."""
    access.session().get_credentials()._expiry_time = datetime.now(timezone.utc) + timedelta(minutes=5)


def list_buckets(access) -> str:
    access.client("s3", "us-east-1").list_buckets()
    return access._fake.signed[-1][1]


def make(cls, fake: FakeAws, role: str | None):
    access = cls("machine", role) if cls is AwsAccess else cls("machine", role, allow={"s3": ["ListBuckets"]})
    access._fake = fake
    return access


def test_role_switch_reads_the_renewed_machine_sign_in(machine, monkeypatch):
    fake = FakeAws()
    boto3_hooked(monkeypatch, fake)
    access = make(AwsAccess, fake, ROLE)
    assert list_buckets(access) == "ROLEKEY1"
    assert fake.signed[0] == ("AssumeRole", "OWNKEY1")

    machine("OWNKEY2")  # the machine's helper renews the sign-in on disk; the first one runs out
    fake.run_out.add("OWNKEY1")
    an_hour_passes(access)
    assert list_buckets(access) == "ROLEKEY2"
    assert ("AssumeRole", "OWNKEY2") in fake.signed
    assert ("AssumeRole", "OWNKEY1") not in fake.signed[1:]


def test_the_kit_alone_reads_the_renewed_sign_in_too(machine, monkeypatch):
    """Until 0.7 the kit's session kept the sign-in read at start (the service needed a restart): why this file exists."""
    fake = FakeAws()
    boto3_hooked(monkeypatch, fake)
    access = make(KitAwsAccess, fake, ROLE)
    assert list_buckets(access) == "ROLEKEY1"
    machine("OWNKEY2")
    fake.run_out.add("OWNKEY1")
    an_hour_passes(access)
    assert list_buckets(access) == "ROLEKEY2"
    assert fake.signed[-2] == ("AssumeRole", "OWNKEY2")


def test_expired_session_mends_itself_once_the_sign_in_is_renewed(machine, monkeypatch):
    """The sign-in runs out before the machine renews it: calls fail in plain words, then work
    again with no restart once the renewed sign-in is on disk."""
    fake = FakeAws()
    boto3_hooked(monkeypatch, fake)
    access = make(AwsAccess, fake, ROLE)
    list_buckets(access)
    fake.run_out.add("OWNKEY1")
    an_hour_passes(access)
    for _ in range(2):
        with pytest.raises(RoleSwitchFailed) as failed:
            list_buckets(access)
        assert "sign-in has run out" in aws_trouble(failed.value)
        assert "OWNKEY" not in str(failed.value) and "made-up" not in str(failed.value)
    machine("OWNKEY2")
    assert list_buckets(access) == "ROLEKEY2"
    assert fake.signed[-2] == ("AssumeRole", "OWNKEY2")


def test_without_a_role_the_own_sign_in_is_read_again(machine, monkeypatch):
    fake = FakeAws()
    boto3_hooked(monkeypatch, fake)
    access = make(AwsAccess, fake, None)
    assert list_buckets(access) == "OWNKEY1"
    machine("OWNKEY2")
    # Read again about once a minute, not on every call.
    end = access.session().get_credentials()._expiry_time - datetime.now(timezone.utc)
    assert timedelta(minutes=15) < end <= timedelta(minutes=16)
    assert list_buckets(access) == "OWNKEY1"
    fake.run_out.add("OWNKEY1")
    an_hour_passes(access)
    assert list_buckets(access) == "OWNKEY2"
    assert "AssumeRole" not in {operation for operation, _ in fake.signed}


def test_profile_region_and_missing_profile(machine, monkeypatch):
    fake = FakeAws()
    boto3_hooked(monkeypatch, fake)
    assert make(AwsAccess, fake, None).session().region_name == "us-east-1"
    from botocore.exceptions import ProfileNotFound
    with pytest.raises(ProfileNotFound):
        AwsAccess("not-there").session()


def test_no_sign_in_at_all(machine, monkeypatch, tmp_path):
    fake = FakeAws()
    boto3_hooked(monkeypatch, fake)
    (tmp_path / "credentials").write_text("[machine]\n")
    access = make(AwsAccess, fake, None)
    from botocore.exceptions import NoCredentialsError
    with pytest.raises(NoCredentialsError):
        list_buckets(access)


def test_profile_removed_while_running(machine, monkeypatch, tmp_path):
    fake = FakeAws()
    boto3_hooked(monkeypatch, fake)
    access = make(AwsAccess, fake, ROLE)
    list_buckets(access)
    (tmp_path / "config").write_text("")
    (tmp_path / "credentials").write_text("")
    an_hour_passes(access)
    with pytest.raises(RoleSwitchFailed) as failed:
        list_buckets(access)
    assert "not in the AWS config" in str(failed.value)
    assert fake.signed[-1][0] == "ListBuckets"  # the role switch was not even tried
