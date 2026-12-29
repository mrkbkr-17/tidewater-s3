"""Exercise the CLI through the toolkit's session boundary, entirely offline."""
import json
from io import StringIO

import pytest

from tidewater_s3 import cli


class FakeSession:
    def __init__(self, failure):
        self.failure = failure

    def client(self, service):
        assert service == "sts"
        return self

    def get_caller_identity(self):
        raise self.failure


FIRST_TIME = "No AWS sign-in found. Run aws sso login --profile NAME then retry with --profile NAME. " \
             "First time here? tw-s3 doctor shows what is missing"


@pytest.mark.parametrize("command", ["setup", "check"])
@pytest.mark.parametrize("kind, profile, expected", [
    ("NoCredentialsError", None, FIRST_TIME),
    ("ProfileNotFound", "missing", "AWS profile not found. List available profiles with aws configure list-profiles, "
                                   "or make one with aws configure sso"),
    ("TokenRetrievalError", "example", "AWS sign-in is missing or expired. Run aws sso login --profile example"),
])
def test_signin_line(monkeypatch, command, kind, profile, expected):
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.delenv("AWS_DEFAULT_PROFILE", raising=False)
    failure = type(kind, (Exception,), {})("hidden details")

    def session(profile_name=None):
        assert profile_name == profile
        if kind == "ProfileNotFound":
            raise failure
        return FakeSession(failure)

    if kind == "NoCredentialsError" and command == "setup":
        expected += "; --offline previews without AWS"
    access = cli.SetupAccess if command == "setup" else cli.AwsAccess
    args = [command] + (["--profile", profile] if profile else [])
    out, err = StringIO(), StringIO()
    assert cli.main(args, access(profile, session_factory=session), out, err) == 1
    assert out.getvalue() == ""
    assert err.getvalue() == f"Error (aws): {expected}\n"


def test_expired_environment_profile_json(monkeypatch):
    monkeypatch.delenv("AWS_DEFAULT_PROFILE", raising=False)
    monkeypatch.setenv("AWS_PROFILE", "example")
    failure = Exception("hidden details")
    failure.response = {"Error": {"Code": "ExpiredToken"}}
    aws = cli.SetupAccess(session_factory=lambda: FakeSession(failure))
    out, err = StringIO(), StringIO()
    assert cli.main(["setup", "--json"], aws, out, err) == 1
    assert err.getvalue() == ""
    assert json.loads(out.getvalue()) == {
        "status": "error", "error": "aws",
        "message": "AWS sign-in is missing or expired. Run aws sso login --profile example",
    }
