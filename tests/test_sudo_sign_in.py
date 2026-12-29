"""sudo tw-s3 ... signs in as the person who typed sudo, and root never opens that person's files (sudo_sign_in.py). The
change of user itself needs root, so here it only changes the home folder. Made-up keys, no AWS calls."""

from __future__ import annotations

import io
import json
import os
import pwd
import subprocess
from types import SimpleNamespace

import pytest
from botocore.session import Session

from tidewater_s3 import setup_steps as STEPS
from tidewater_s3 import sudo_sign_in as SUDO
from tidewater_s3.cli import main

PROFILES = {"default": {"region": "eu-west-1", "signs_in": False}, "dev": {"region": "us-east-1", "signs_in": True}}


@pytest.fixture
def as_root(monkeypatch):
    """This process as root behind sudo; env is what sudo leaves of the environment."""
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(pwd, "getpwuid", lambda uid: SimpleNamespace(pw_uid=uid, pw_name="ann", pw_gid=uid, pw_dir="/nowhere/ann"))
    monkeypatch.setattr(SUDO, "made", "")
    monkeypatch.setattr(SUDO, "_profiles", lambda uid: PROFILES)
    return {"SUDO_UID": "1234", "HOME": "/root"}


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A person's home; the second process "becomes" them by looking there."""
    for name in SUDO.CHOSEN + ("AWS_PROFILE", "AWS_DEFAULT_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    monkeypatch.setattr(SUDO, "become", lambda uid: monkeypatch.setenv("HOME", str(tmp_path)))
    (tmp_path / ".aws").mkdir()
    return tmp_path


def test_the_sdk_gets_the_persons_profiles_and_a_command_that_signs_in_as_them(as_root, monkeypatch):
    SUDO.use(as_root)
    for name in ("AWS_CONFIG_FILE", "AWS_SHARED_CREDENTIALS_FILE"):
        monkeypatch.setenv(name, as_root[name])
    found = Session().full_config["profiles"]
    assert found["default"] == {"region": "eu-west-1"}      # no sign-in in it, so "No AWS sign-in found" stays true
    assert found["dev"]["region"] == "us-east-1"
    assert found["dev"]["credential_process"].endswith("-I -m tidewater_s3.sudo_sign_in keys 1234 dev")
    # The service's own sign-in is still looked for where it was.
    assert STEPS.service_aws_config(as_root) == STEPS.service_aws_config({})


@pytest.mark.parametrize("change", [{name: "x"} for name in SUDO.CHOSEN] + [
    {"SUDO_UID": ""}, {"SUDO_UID": "0"}, {"SUDO_UID": "-1"}, {"SUDO_UID": "12 34"}])
def test_a_sign_in_chosen_by_hand_and_a_plain_root_are_left_alone(as_root, change):
    env = {**as_root, **change}
    SUDO.use(env)
    assert env == {**as_root, **change}


def test_without_root_or_without_a_sign_in_nothing_changes(as_root, monkeypatch):
    before = dict(as_root)
    monkeypatch.setattr(SUDO, "_profiles", lambda uid: {"default": {"region": "eu-west-1", "signs_in": False}})
    SUDO.use(as_root)
    monkeypatch.setattr(os, "geteuid", lambda: 1234)
    monkeypatch.setattr(SUDO, "_profiles", lambda uid: pytest.fail("asked without root"))
    SUDO.use(as_root)
    assert as_root == before


def test_nothing_of_the_persons_file_gets_into_roots_but_names_and_regions():
    text = SUDO.config_text(1234, {"a]\ncredential_process = evil": {"region": "", "signs_in": True},
                                   "ok": {"region": "x\ncredential_process = evil", "signs_in": True}})
    assert "evil" not in text and "[profile ok]" in text


def test_the_second_process_names_profiles_and_signs_in(home, capsys):
    (home / ".aws" / "config").write_text("[default]\nregion = eu-west-1\n[profile dev]\nregion = us-east-1\n")
    (home / ".aws" / "credentials").write_text("[dev]\naws_access_key_id = MADEUP\naws_secret_access_key = made-up\n")
    assert SUDO.main(["profiles", "1234"]) == 0
    assert json.loads(capsys.readouterr().out) == PROFILES
    assert SUDO.main(["keys", "1234", "dev"]) == 0
    assert json.loads(capsys.readouterr().out) == {"Version": 1, "AccessKeyId": "MADEUP", "SecretAccessKey": "made-up"}


def test_a_sign_in_that_fails_says_its_kind_only(home, capsys):
    (home / ".aws" / "config").write_text("[profile dev]\ncredential_process = sh -c 'echo a-secret >&2; exit 1'\n")
    assert SUDO.main(["keys", "1234", "dev"]) == 1
    said = capsys.readouterr()
    assert (said.out, said.err) == ("", "CredentialRetrievalError\n")


def test_files_that_cannot_be_read_are_one_plain_line(as_root, monkeypatch, tmp_path):
    monkeypatch.undo()
    monkeypatch.setenv("TW_S3_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(SUDO, "person", lambda env: SimpleNamespace(pw_uid=1234))
    monkeypatch.setattr(SUDO.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(subprocess.CalledProcessError(1, "x")))
    for name in SUDO.CHOSEN:
        monkeypatch.delenv(name, raising=False)
    out, err = io.StringIO(), io.StringIO()
    assert main(["files", "some-bucket"], out=out, err=err) == 1
    assert "Your own AWS sign-in could not be read." in err.getvalue()
