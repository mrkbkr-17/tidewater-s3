"""tw-s3 setup --machine-identity and --remove-machine-identity, tw-s3 on a packaged install, and the service noticing that
it already is the role (never switching to it again). Offline: a made-up account in memory (standin_aws.py)."""

from __future__ import annotations

import io
import json
import os
import sys

import pytest
from standin_aws import ACCOUNT, Access, Account

from tidewater_s3 import cli
from tidewater_s3 import identity as ID
from tidewater_s3 import settings as S
from tidewater_s3 import setup_steps as STEPS
from tidewater_s3.aws import AwsAccess
from tidewater_s3.setup import machine_name

pytestmark = pytest.mark.skipif(not ID.shutil.which("openssl"), reason="needs the openssl command")
ROLE_ARN = f"arn:aws:iam::{ACCOUNT}:role/tidewater-buckets"


@pytest.fixture
def world():
    return Account()


@pytest.fixture
def mine(tmp_path, monkeypatch):
    """An ordinary install: a settings file and a state folder of the person's own."""
    for var in list(os.environ):
        if var.startswith(("TW_S3_", "BUCKETS_", "AWS_")):
            monkeypatch.delenv(var)
    path = tmp_path / "settings.toml"
    path.write_text(f'state_dir = "{tmp_path / "state"}"\nregions = ["us-east-1"]\n')
    return path


@pytest.fixture
def package(mine, tmp_path, monkeypatch):
    monkeypatch.setattr(S, "PACKAGED", mine)
    monkeypatch.setattr(S, "SERVICE_STATE", tmp_path / "state")
    monkeypatch.setattr(S, "_owner", lambda folder: os.getuid())
    return mine


def run(path, world, *argv):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(["setup", "--settings", str(path), *argv], Access(world), out, err)
    return code, out.getvalue() + err.getvalue()


def test_a_plan_then_the_sign_in_then_undo_only_with_apply(mine, world, tmp_path):
    code, text = run(mine, world, "--machine-identity")
    assert code == 0 and "Dry run" in text and world.changes() == [] and not (tmp_path / "state" / ID.FOLDER_NAME).exists()
    code, text = run(mine, world, "--machine-identity", "--apply")
    assert code == 0 and "Result: done" in text and f'role_arn = "{ROLE_ARN}"' in text
    assert mine.read_text().count("role_arn") == 0           # an ordinary install: the lines are printed, as before
    before = world.changes()
    code, text = run(mine, world, "--remove-machine-identity")
    assert code == 0 and "Dry run" in text and world.changes() == before
    code, _ = run(mine, world, "--remove-machine-identity", "--disable-only", "--apply")
    assert code == 0 and [a["enabled"] for a in world.anchors.values()] == [False] and len(world.profiles) == 1
    code, _ = run(mine, world, "--remove-machine-identity", "--apply")
    assert code == 0 and world.anchors == world.profiles == {} and (tmp_path / "state" / ID.FOLDER_NAME).exists()
    code, _ = run(mine, world, "--remove-machine-identity", "--delete-machine-keys", "--apply")
    assert code == 0 and not (tmp_path / "state" / ID.FOLDER_NAME).exists()


def test_a_lost_computer_is_taken_away_by_its_id(mine, world, tmp_path):
    run(mine, world, "--machine-identity", "--apply")
    own = ID.machine_id(tmp_path / "state" / ID.FOLDER_NAME)
    other = tmp_path / "other.toml"
    other.write_text(f'state_dir = "{tmp_path / "other"}"\nregions = ["us-east-1"]\n')
    code, text = run(other, world, "--remove-machine-identity")
    assert code == 0 and "no identity of its own here" in text and own in text and world.anchors
    assert run(other, world, "--remove-machine-identity", "--machine", own, "--delete-machine-keys", "--apply")[0] != 0
    assert run(other, world, "--remove-machine-identity", "--machine", "../../x", "--apply")[0] != 0 and world.anchors
    assert run(other, world, "--remove-machine-identity", "--machine", own, "--apply")[0] == 0
    assert world.anchors == {} and (tmp_path / "state" / ID.FOLDER_NAME / ID.MACHINE_KEY).exists()


@pytest.mark.parametrize("argv,words", [
    (["--delete-machine-keys"], "go with --remove-machine-identity"),
    (["--disable-only", "--machine-identity"], "go with --remove-machine-identity"),
    (["--remove-machine-identity", "--disable-only", "--delete-machine-keys"], "leave out --delete-machine-keys"),
    (["--remove-machine-identity", "--kms"], "leave out --kms"),
    (["--remove-machine-identity", "--offline"], "leave out --offline"),
    (["--machine-identity", "--org-role"], "leave out the machine identity"),
])
def test_switches_that_do_not_go_together_are_said(mine, world, argv, words):
    code, text = run(mine, world, *argv)
    assert code != 0 and words in text and world.asked == []


def test_offline_shows_the_machines_steps(mine, world):
    code, text = run(mine, world, "--machine-identity", "--offline", "--details")
    assert code == 0 and "CreateTrustAnchor" in text and world.asked == []


def test_on_a_packaged_install_another_user_is_told_how(package, world, monkeypatch):
    monkeypatch.setattr(S, "_owner", lambda folder: os.getuid() + 1)
    monkeypatch.setattr(S, "own_state", lambda folder: folder)
    for flag in ("--machine-identity", "--remove-machine-identity"):
        code, text = run(package, world, flag, "--apply")
        assert code != 0 and f"-u tidewater-s3 tw-s3 setup {flag}" in text and world.asked == []
    assert run(package, world)[0] == 0                       # setup without it is for anyone, as before


def test_on_a_packaged_install_the_services_files_follow(package, world, tmp_path):
    config = tmp_path / "state" / "aws" / "config"
    code, text = run(package, world, "--machine-identity", "--kms", "--apply")
    assert code == 0 and "systemctl restart tidewater-s3" in text
    s = S.load_settings(package)
    assert s.role_arn == ROLE_ARN and s.kms_keys and "credential_process" in config.read_text()
    code, text = run(package, world, "--machine-identity", "--kms")
    assert code == 0 and "Dry run" not in text               # one run made it all, the key's permissions too
    code, text = run(package, world, "--remove-machine-identity", "--delete-machine-keys", "--apply")
    assert code == 0 and not config.exists() and world.anchors == {} and "taken away too" in text


def test_undo_leaves_a_config_made_by_hand(package, world, tmp_path):
    run(package, world, "--machine-identity", "--apply")
    config = tmp_path / "state" / "aws" / "config"
    config.write_text(config.read_text() + "\n[profile mine]\nregion = eu-west-1\n")
    run(package, world, "--remove-machine-identity", "--apply")
    assert "[profile mine]" in config.read_text()


# ------------------------------------------------------------ the service already is the role

class Sts:
    def __init__(self, arn):
        self.arn, self.asked = arn, []

    def get_caller_identity(self):
        self.asked.append("GetCallerIdentity")
        return {"Arn": self.arn, "Account": ACCOUNT}

    def assume_role(self, **kwargs):
        self.asked.append("AssumeRole")
        return {"Credentials": {"AccessKeyId": "SWITCHED", "SecretAccessKey": "made-up", "SessionToken": "made-up",
                                "Expiration": __import__("datetime").datetime(2099, 1, 1, tzinfo=__import__("datetime").timezone.utc)}}


def keys(monkeypatch, tmp_path, arn, by_command=True, role=ROLE_ARN):
    """The keys the tool works with, given who the own sign-in is and how it was found."""
    for var in list(os.environ):
        if var.startswith("AWS_"):
            monkeypatch.delenv(var)
    doc = {"Version": 1, "AccessKeyId": "MACHINE", "SecretAccessKey": "made-up", "SessionToken": "made-up",
           "Expiration": "2099-01-01T00:00:00Z"}
    (tmp_path / "keys.json").write_text(json.dumps(doc))
    (tmp_path / "say.py").write_text(f"print(open({str(tmp_path / 'keys.json')!r}).read())\n")
    how = f"credential_process = {sys.executable} {tmp_path / 'say.py'}" if by_command \
        else "aws_access_key_id = PERSON\naws_secret_access_key = made-up"
    (tmp_path / "config").write_text(f"[default]\nregion = us-east-1\n{how}\n")
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "config"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "none"))
    sts, real = Sts(arn), AwsAccess._new_session

    def new_session(self, **kw):
        session = real(self, **kw)
        class Fake:
            def client(self, service, *a, **k):
                assert service == "sts"
                return sts
            def __getattr__(self, name):
                return getattr(session, name)
        return Fake()
    monkeypatch.setattr(AwsAccess, "_new_session", new_session)
    found = AwsAccess(None, role).role_keys(None)()
    return found, sts.asked


def test_a_machine_that_is_the_role_does_not_switch_to_it(monkeypatch, tmp_path):
    found, asked = keys(monkeypatch, tmp_path, f"arn:aws:sts::{ACCOUNT}:assumed-role/tidewater-buckets/0f0f")
    assert found["access_key"] == "MACHINE" and asked == ["GetCallerIdentity"]
    assert found["expiry_time"].startswith("2099-01-01")     # asked again only when these run out


@pytest.mark.parametrize("arn", [
    f"arn:aws:sts::{ACCOUNT}:assumed-role/tidewater-buckets-2/x", f"arn:aws:sts::{'9' * 12}:assumed-role/tidewater-buckets/x",
    f"arn:aws:iam::{ACCOUNT}:user/tidewater-buckets", ""])
def test_any_other_sign_in_switches_as_before(monkeypatch, tmp_path, arn):
    found, asked = keys(monkeypatch, tmp_path, arn)
    assert found["access_key"] == "SWITCHED" and asked == ["GetCallerIdentity", "AssumeRole"]


def test_a_persons_own_sign_in_switches_with_no_call_more(monkeypatch, tmp_path):
    found, asked = keys(monkeypatch, tmp_path, f"arn:aws:sts::{ACCOUNT}:assumed-role/tidewater-buckets/x", by_command=False)
    assert found["access_key"] == "SWITCHED" and asked == ["AssumeRole"]


def test_the_package_needs_openssl():
    import tomllib
    from pathlib import Path
    doc = tomllib.loads((Path(__file__).resolve().parents[1] / "pyproject.toml").read_text())
    assert "openssl" in doc["tool"]["tidewater"]["deb"]["depends"]


def test_a_machines_name_fits_whatever_the_role_is_called(tmp_path):
    from tidewater_s3.settings import from_dict
    s = from_dict({"role_name": "r" * 64})
    name = machine_name(s, ID.new_id())
    assert ID.check_name(name) is None or ID.check_name(name) == name
    assert STEPS.is_own_machine(s, None)
