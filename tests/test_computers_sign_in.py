"""sudo tw-s3 on a computer that Tidewater connected: S3's settings go through the computer's own sign-in, files through the
person's (setup_steps.computers_sign_in). Made-up keys, a stand-in for the second process, no AWS calls."""

from __future__ import annotations

import io
import json
import os
import shlex
import sys
from datetime import datetime, timedelta, timezone

import pytest
from conftest import ACCOUNT
from test_on_package import ROLE, NoSignIn, Signed, package  # noqa: F401 (a fixture)

from tidewater_s3 import cli
from tidewater_s3 import files as FILES
from tidewater_s3 import gone as GONE
from tidewater_s3 import identity as ID
from tidewater_s3 import settings as S
from tidewater_s3 import setup_steps as STEPS
from tidewater_s3 import sudo_sign_in as SUDO

pytestmark = pytest.mark.skipif(not hasattr(os, "memfd_create"), reason="the Debian package is for Linux")
SERVICE = 4321
ANCHOR = f"arn:aws:rolesanywhere:us-east-1:{ACCOUNT}:trust-anchor/made-up"
PROFILE = f"arn:aws:rolesanywhere:us-east-1:{ACCOUNT}:profile/made-up"
PERSON = {"default": {"region": "us-east-1", "signs_in": True}}


def keys_command(what: str, *_: str) -> list[str]:
    """In place of the second process: made-up keys that say whose they are ("run": the computer's; "keys": the person's)."""
    keys = {"Version": 1, "AccessKeyId": "COMPUTER" if what == "run" else "PERSON", "SecretAccessKey": "made-up",
            "SessionToken": "made-up", "Expiration": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}
    return [sys.executable, "-c", f"print({json.dumps(keys)!r})", *_]


@pytest.fixture
def connected(package, monkeypatch):  # noqa: F811
    """The package on a connected computer, and root there through sudo, whose person has a sign-in of their own."""
    package.set_up()
    config = package.data / "state" / "aws" / "config"
    config.parent.mkdir()
    config.write_text(ID.aws_config_text(package.data / "state" / ID.FOLDER_NAME, "us-east-1", ANCHOR, PROFILE, ROLE, profile="default"))
    monkeypatch.setattr(S, "_owner", lambda folder: SERVICE)
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(SUDO, "person", lambda env: type("Person", (), {"pw_uid": 1234}))
    monkeypatch.setattr(SUDO, "_profiles", lambda uid: PERSON)
    monkeypatch.setattr(SUDO, "made", "")
    for name in ("AWS_CONFIG_FILE", "AWS_SHARED_CREDENTIALS_FILE"):     # what use() sets goes away after the test
        monkeypatch.setenv(name, "made up")
        monkeypatch.delenv(name)
    return config


def access(*argv: str):
    args = cli._parser().parse_args(argv or ["check"])
    return cli._aws(args, S.load_settings(), io.StringIO())


def key(session) -> str:
    return session.get_credentials().get_frozen_credentials().access_key


def test_settings_go_through_the_computer_and_files_through_the_person(connected, monkeypatch):
    monkeypatch.setattr(SUDO, "_command", keys_command)
    aws = access()
    own = aws.own_session()
    assert key(own) == "COMPUTER"
    # The computer's sign-in is the role already: it is asked who it is, and never switches to itself.
    sts = type("Sts", (), {"get_caller_identity": lambda self: {"Arn": f"arn:aws:sts::{ACCOUNT}:assumed-role/tidewater-buckets/x"}})()
    assert aws._already_the_role(own, sts)["access_key"] == "COMPUTER"
    assert key(FILES.FilesAccess(None, S.load_settings()).session()) == "PERSON"
    assert key(access().own_session()) == "COMPUTER"        # a second access of the same command too


def test_a_person_without_an_aws_sign_in_needs_none_for_the_settings(connected, monkeypatch):
    monkeypatch.setattr(SUDO, "_command", keys_command)
    monkeypatch.setattr(SUDO, "_profiles", lambda uid: {})
    aws = access()
    monkeypatch.setattr(aws, "role_keys", lambda own: aws.own_keys)
    assert key(aws.session()) == "COMPUTER" and aws.session().region_name == "us-east-1"


def test_the_command_runs_as_the_services_user_and_is_known_as_our_own(connected):
    text = STEPS.computers_sign_in({})
    line = text.partition("credential_process = ")[2]
    words = shlex.split(line)
    assert words[1:6] == ["-I", "-m", "tidewater_s3.sudo_sign_in", "run", str(SERVICE)]
    assert words[7:11] == ["-P", "-m", "tidewater_s3.identity", "credentials"]
    assert GONE.own_command(access().own_session()) == S.SERVICE_STATE / ID.FOLDER_NAME     # so its trouble is said as that


@pytest.mark.parametrize("env", [{name: "x"} for name in (*SUDO.CHOSEN, "AWS_PROFILE", "AWS_DEFAULT_PROFILE")])
def test_a_sign_in_chosen_by_hand_comes_first(connected, env):
    assert STEPS.computers_sign_in(env) == ""


def test_a_profile_named_on_the_command_line_comes_first(connected):
    aws = access("check", "--profile", "mine")
    assert (aws.profile, aws.config_file) == ("mine", "")


def test_doctor_with_sudo_says_that_the_computer_signs_in(connected, package):  # noqa: F811
    parts = package.doctor(aws=Signed())[1]
    assert parts["role"]["words"] == "this computer signs in with the role in role_arn"
    alone = package.doctor(aws=NoSignIn())[1]["sign-in"]
    assert alone["state"] == "not set up" and alone["words"].endswith(". Only needed for files and tw-s3 setup. Everything else works without it.")
    chosen = package.doctor("--profile", "mine", aws=Signed())[1]       # a sign-in chosen by hand is the person's again
    assert chosen["role"]["words"] == "your sign-in can switch to the role in role_arn"


def test_nobody_but_root_and_nothing_but_our_own_command(connected, monkeypatch):
    ours = connected.read_text()
    for other in ("[default]\ncredential_process = /bin/evil tidewater_s3\n", "[default]\naws_access_key_id = x\n", ""):
        connected.write_text(other)
        assert STEPS.computers_sign_in({}) == ""
    connected.write_text(ours.replace("us-east-1", "us-east-1;evil"))
    assert STEPS.computers_sign_in({}) == ""
    connected.unlink()                                      # S3 was disconnected
    assert STEPS.computers_sign_in({}) == ""
    connected.write_text(ours)
    assert STEPS.computers_sign_in({}) != ""
    monkeypatch.setattr(os, "geteuid", lambda: 1234)
    assert STEPS.computers_sign_in({}) == ""
    assert access().config_file == ""


def test_run_gives_up_root_before_the_command_starts(monkeypatch):
    seen = []

    def execv(program, words):          # the real one never comes back either
        seen.append((program, words))
        raise SystemExit(0)

    monkeypatch.setattr(SUDO, "become", seen.append)
    monkeypatch.setattr(os, "execv", execv)
    with pytest.raises(SystemExit):
        SUDO.main(["run", "4321", "/bin/x", "a"])
    assert seen == [4321, ("/bin/x", ["/bin/x", "a"])]
