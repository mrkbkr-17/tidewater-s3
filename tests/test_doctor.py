"""tw-s3 doctor, and the first messages a new machine sees.
Offline: each missing piece is taken away in turn, and doctor names it with its next step and changes nothing."""

from __future__ import annotations

import io
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from conftest import ACCOUNT
from tidewater_s3 import cli
from tidewater_s3 import doctor as DOCTOR
from tidewater_toolkit.aws import RoleSwitchFailed
from tidewater_toolkit.cli import NoAws

ROLE = f"arn:aws:iam::{ACCOUNT}:role/tidewater-buckets"
IDS = ["program", "path", "settings", "aws-cli", "sign-in", "role", "kms-keys", "log-buckets", "state", "console", "check"]


class Signed:
    def account_id(self):
        return ACCOUNT


class NoSignIn:
    def account_id(self):
        raise type("NoCredentialsError", (Exception,), {})("Unable to locate credentials")


def run(*argv, aws=None):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(list(argv), aws=aws, out=out, err=err, inp=io.StringIO(""))
    return code, out.getvalue(), err.getvalue()


def doctor(*argv, aws=None):
    code, out, err = run("doctor", "--json", *argv, aws=aws)
    doc = json.loads(out)
    assert err == "" and doc["kind"] == DOCTOR.KIND and code == (1 if doc["missing"] else 0)
    assert doc["status"] == ("missing" if doc["missing"] else "ready")
    return doc, {p["id"]: p for p in doc["parts"]}


@pytest.fixture
def box(tmp_path, monkeypatch):
    """A clean machine: an empty home, no settings and nothing on the PATH. box(name) puts a program there."""
    import socket
    for name in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE", "TW_S3_SETTINGS", "BUCKETS_SETTINGS", "TIDEWATER_CONSOLE_PLUGINS_DIR"):
        monkeypatch.delenv(name, raising=False)
    home, bin_ = tmp_path / "home", tmp_path / "bin"
    home.mkdir()
    bin_.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", str(bin_))
    monkeypatch.chdir(tmp_path)

    def no_network(*a, **k):
        raise AssertionError("doctor reached for the network")
    monkeypatch.setattr(socket.socket, "connect", no_network)

    def put(name):
        (bin_ / name).write_text("#!/bin/sh\n")
        (bin_ / name).chmod(0o755)
    put.home = home
    return put


def test_a_clean_box_names_each_piece_and_makes_nothing(box):
    doc, parts = doctor(aws=NoSignIn())
    assert list(parts) == IDS
    assert doc["missing"] == ["aws-cli", "sign-in"]
    assert doc["not_set_up"] == ["path", "settings", "kms-keys", "log-buckets", "console", "check"]
    assert parts["role"]["state"] == "not checked"
    assert all(p["steps"] for p in parts.values() if p["state"] in ("missing", "not set up"))
    assert list(box.home.rglob("*")) == []


def test_the_text_says_what_first_and_what_works_meanwhile(box):
    code, out, err = run("doctor", aws=NoSignIn())
    assert code == 1 and err == ""
    assert "MISSING      AWS CLI: " in out and "MISSING      AWS sign-in: No AWS sign-in found." in out
    assert "Missing: AWS CLI, AWS sign-in. Start with the first" in out
    assert "tw-s3 setup --offline" in out and "First time here?" not in out
    assert "None" not in out and "Error" not in out and "Traceback" not in out


def test_every_tw_s3_step_is_a_real_command(box):
    _, gone = doctor(aws=NoSignIn())
    _, signed = doctor(aws=Signed())
    steps = {s.split("   #")[0] for p in (*gone.values(), *signed.values()) for s in p["steps"]}
    ours = [s for s in steps if s.startswith("tw-s3 ")]
    assert len(ours) > 6
    for step in ours:
        cli._parser().parse_args(step.split()[1:])


def test_signed_in_without_the_cli_or_a_role_is_ready(box):
    doc, parts = doctor(aws=Signed())
    assert doc["missing"] == [] and parts["aws-cli"]["state"] == parts["role"]["state"] == "not set up"
    assert parts["sign-in"]["words"].endswith(ACCOUNT[-4:]) and ACCOUNT not in json.dumps(doc)


def test_no_network_says_so_not_to_sign_in_again(box):
    from botocore.exceptions import EndpointConnectionError

    class Cut:
        def account_id(self):
            raise EndpointConnectionError(endpoint_url="https://sts.amazonaws.com")
    doc, parts = doctor(aws=Cut())
    assert "sign-in" in doc["missing"] and "no network" in parts["sign-in"]["words"]
    assert parts["sign-in"]["steps"] == ["Check the network, then run tw-s3 doctor again"]


def test_serve_with_no_token_says_what_makes_it(box):
    code, out, err = run("serve")
    assert code == 1 and "no token file at" in err and "tw-s3 install --apply makes it" in err


def test_offline_asks_aws_nothing(box):
    class Never:
        def __getattr__(self, name):
            raise AssertionError("doctor --offline reached for AWS")
    doc, parts = doctor("--offline", aws=Never())
    assert parts["sign-in"]["state"] == parts["role"]["state"] == "not checked"
    assert doc["missing"] == ["aws-cli"]
    box("aws")
    assert doctor("--offline", aws=Never())[0]["missing"] == []
    assert "Run it without --offline" in run("doctor", "--offline", aws=Never())[1]


def test_everything_there_is_all_ok(box, tmp_path):
    box("aws")
    box("tw-s3")
    state, token = tmp_path / "state", tmp_path / "t.token"
    state.mkdir()
    token.write_text("made-up\n")
    plugins = box.home / ".config" / "tidewater-console" / "plugins.d"
    plugins.mkdir(parents=True)
    (plugins / "buckets.json").write_text("{}")
    s = tmp_path / "s.toml"
    s.write_text(f'role_arn = "{ROLE}"\nstate_dir = "{state}"\ntoken_file = "{token}"\n'
                 f'kms_keys = {{ us-east-1 = "arn:aws:kms:us-east-1:{ACCOUNT}:alias/made-up" }}\n'
                 'access_log_buckets = { us-east-1 = "made-up-logs" }\n')
    from tidewater_s3.state import CHECK_FILE
    now = datetime.now(timezone.utc)

    def checked(at, error=None):
        (state / CHECK_FILE).write_text(json.dumps({"at": at.isoformat(), "result": {"buckets": []}, "error": error}))
    checked(now)
    doc, parts = doctor("--settings", str(s), aws=Signed())
    assert {p["state"] for p in parts.values()} == {"ok"}, parts
    assert "What is not set up can wait" not in run("doctor", "--settings", str(s), aws=Signed())[1]
    for at, error in ((now - timedelta(hours=40), None), (now, "could not list the buckets")):
        checked(at, error)
        assert doctor("--settings", str(s), aws=Signed())[0]["not_set_up"] == ["check"]


def test_a_role_that_cannot_be_switched_to_is_missing(box, tmp_path, monkeypatch):
    s = tmp_path / "s.toml"
    s.write_text(f'role_arn = "{ROLE}"\n')

    class Role:
        def account_id(self):
            raise RoleSwitchFailed(ROLE, Exception("made up"))
    monkeypatch.setattr(cli, "_aws", lambda args, settings, err: Role() if settings.role_arn else Signed())
    doc, parts = doctor("--settings", str(s))
    assert parts["sign-in"]["state"] == "ok" and doc["missing"] == ["role"]
    assert "could not switch" in parts["role"]["words"]


def test_the_wrong_account_is_the_sign_ins_trouble(box, tmp_path):
    s = tmp_path / "s.toml"
    s.write_text('account_id = "444455556666"\n')
    doc, parts = doctor("--settings", str(s), aws=Signed())
    assert "sign-in" in doc["missing"] and "6666" in parts["sign-in"]["words"]


@pytest.mark.parametrize("body, says", [(None, "settings file not found"), ("regionz = 1\n", "line 1"), ("a = = 1\n", "s.toml")])
def test_settings_that_cannot_be_read_are_one_of_the_pieces(box, tmp_path, body, says):
    s = tmp_path / "s.toml"
    if body is not None:
        s.write_text(body)
    doc, parts = doctor("--settings", str(s), aws=NoSignIn())
    assert doc["missing"] == ["settings", "aws-cli", "sign-in"] and says in parts["settings"]["words"]
    assert parts["rest"]["state"] == "not checked" and "kms-keys" not in parts


def test_a_state_folder_that_cannot_be_used_is_missing(box, tmp_path):
    (tmp_path / "file").write_text("")
    s = tmp_path / "s.toml"
    s.write_text(f'state_dir = "{tmp_path / "file" / "state"}"\n')
    assert doctor("--settings", str(s), aws=Signed())[0]["missing"] == ["state"]


# ------------------------------------------------------------ the other first messages

def test_tw_s3_alone_says_where_to_start(box, capsys):
    with pytest.raises(SystemExit) as ended:
        run()
    said = capsys.readouterr().err
    assert ended.value.code == 2 and said.startswith("usage: tw-s3 ") and "New here?" in said
    for line in re.findall(r"^  tw-s3 (\S+(?: --\S+)?)  ", said, re.M):
        if line != "--help":
            cli._parser().parse_args(line.split())


def test_a_settings_file_that_is_not_there_says_to_check_the_path(box):
    code, out, err = run("settings", "--settings", "nowhere.toml")
    assert code == 1 and err.count("\n") == 1
    assert "settings file not found: nowhere.toml. Check the path" in err and "Fix it in" not in err


@pytest.mark.parametrize("argv, offline", [(["setup"], True), (["setup", "--apply"], False), (["check"], False)])
def test_no_sign_in_points_at_doctor_and_the_offline_preview(box, argv, offline):
    code, out, err = run(*argv, aws=NoSignIn())
    assert code == 1 and "tw-s3 doctor" in err and ("--offline" in err) == offline


def test_the_setup_preview_needs_nothing(box, monkeypatch):
    monkeypatch.setitem(sys.modules, "boto3", None)   # importing it fails
    code, out, err = run("setup", "--offline", "--kms", "--log-buckets")
    assert code == 0 and err == "" and "The role tidewater-buckets." in out
    assert NoAws is cli.NoAws and not Path(box.home / ".local").exists()
