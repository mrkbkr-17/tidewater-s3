"""tw-s3 doctor and tw-s3 uninstall on a computer with the Debian package.
Offline: the package's folders are made up in a temporary folder, and nothing is asked of AWS or systemd."""

from __future__ import annotations

import io
import json
import os
import shlex
from pathlib import Path

import pytest
from conftest import ACCOUNT
from test_setup_steps import pc, world  # noqa: F401 (fixtures)

from tidewater_s3 import cli
from tidewater_s3 import doctor as DOCTOR
from tidewater_s3 import identity as ID
from tidewater_s3 import settings as S
from tidewater_s3 import uninstall as U
from tidewater_s3.setup import machine_sid
from tidewater_s3.state import State

ROLE = f"arn:aws:iam::{ACCOUNT}:role/tidewater-buckets"
RUNS = {"LoadState": "loaded", "ActiveState": "active", "UnitFileState": "enabled"}
RESULT = {"buckets": [{"bucket": "crm-dev-use1-ab12", "status": "ok"}, {"bucket": "gone-dev-use1-ab12", "status": "missing"}],
          "errors": [], "managed": 2, "unmanaged_skipped": 0}
needs_openssl = pytest.mark.skipif(not ID.shutil.which("openssl"), reason="needs the openssl command")
pytestmark = pytest.mark.skipif(os.name == "nt", reason="the Debian package is for Linux")


class Signed:
    def account_id(self):
        return ACCOUNT


class NoSignIn:
    def account_id(self):
        raise type("NoCredentialsError", (Exception,), {})("Unable to locate credentials")


class NoAws:
    def __getattr__(self, name):
        raise AssertionError(f"reached AWS ({name})")


class Package:
    """The package's folders, looked at by its service's user or by a person."""

    def __init__(self, root: Path, mp) -> None:
        self.root, self.mp = root, mp
        self.etc, self.data, self.people = root / "etc/s3/settings.toml", root / "lib/s3", root / "people/s3"
        self.shipped, self.plugins = root / "share", root / "plugins.d"
        for folder in (self.etc.parent, self.data / "state", self.people, self.shipped, self.plugins, root / "home", root / "bin"):
            folder.mkdir(parents=True)
        self.settings()
        for folder in (self.shipped, self.plugins):
            (folder / "buckets.json").write_text("{}")
        for name in [n for n in os.environ if n.startswith(("TW_S3_", "BUCKETS_", "AWS_", "TIDEWATER_CONSOLE"))]:
            mp.delenv(name)
        mp.setenv("AWS_CONFIG_FILE", "made up")     # so the test's own environment comes back after
        mp.delenv("AWS_CONFIG_FILE")
        mp.setenv("HOME", str(root / "home"))
        mp.setenv("PATH", str(root / "bin"))
        self.program("tw-s3")
        mp.setattr(S, "PACKAGED", self.etc)
        mp.setattr(S, "SERVICE_STATE", self.data / "state")
        mp.setattr(S, "PEOPLE", self.people)
        mp.setattr(DOCTOR, "SHIPPED_PLUGINS", self.shipped)
        mp.setattr(DOCTOR, "PLUGINS", self.plugins)
        self.unit(RUNS)
        self.as_person()

    def settings(self, more: str = "") -> None:
        self.etc.write_text(f'state_dir = "{self.data / "state"}"\n{more}', encoding="utf-8")

    def set_up(self, more: str = "") -> None:
        self.settings(f'role_arn = "{ROLE}"\n{more}')

    def program(self, name: str) -> None:
        (self.root / "bin" / name).write_text("#!/bin/sh\n")
        (self.root / "bin" / name).chmod(0o755)

    def unit(self, found) -> None:
        self.mp.setattr(DOCTOR, "_systemctl", lambda: found)

    def as_person(self) -> None:
        self.mp.setattr(S, "_owner", lambda folder: os.getuid() + 1)

    def as_service(self) -> None:
        self.mp.setattr(S, "_owner", lambda folder: os.getuid())

    def run(self, *argv, aws=None):
        out, err = io.StringIO(), io.StringIO()
        code = cli.main(list(argv), aws=aws, out=out, err=err, inp=io.StringIO(""))
        assert err.getvalue() == ""
        return code, out.getvalue()

    def doctor(self, *argv, aws=None):
        code, out = self.run("doctor", "--json", *argv, aws=aws)
        doc = json.loads(out)
        assert code == (1 if doc["missing"] else 0)
        return doc, {p["id"]: p for p in doc["parts"]}

    def uninstall(self, *argv):
        code, out = self.run("uninstall", "--json", *argv, aws=NoAws())
        assert code == 0
        doc = json.loads(out)
        return doc, {p["id"]: p for p in doc["parts"]}


@pytest.fixture
def package(tmp_path, monkeypatch) -> Package:
    return Package(tmp_path, monkeypatch)


# ------------------------------------------------------------ doctor

def test_a_person_after_setup_is_told_nothing_is_missing(package):
    package.set_up()
    doc, parts = package.doctor(aws=NoSignIn())
    assert doc["status"] == "ready" and doc["missing"] == []
    assert [parts[i]["state"] for i in ("settings", "service", "machine", "console")] == ["ok"] * 4
    assert str(package.etc) in parts["settings"]["words"] and "tidewater-buckets" in parts["machine"]["words"]
    assert parts["sign-in"]["what"] == "Your own AWS sign-in" and parts["sign-in"]["state"] == "not set up"
    assert "Only for tw-s3 commands you type yourself" in parts["sign-in"]["words"]
    assert parts["check"]["state"] == "not checked" and parts["check"]["steps"] == ["sudo -u tidewater-s3 tw-s3 doctor"]
    everything = json.dumps(doc)
    for wrong in ("tw-s3 install", "uv tool", "tw-s3 schedule", "defaults count", ACCOUNT):
        assert wrong not in everything


def test_before_setup_the_console_is_the_one_step(package):
    doc, parts = package.doctor(aws=NoSignIn())
    assert doc["missing"] == ["machine"] and parts["machine"]["steps"][0].startswith("sudo tidewater-console address")
    assert parts["role"]["state"] == "not checked" and "tw-s3 setup --apply" not in json.dumps(doc)
    assert "tw-s3 setup --apply" not in json.dumps(package.doctor(aws=Signed())[0])


@pytest.mark.parametrize("found, state, step", [
    ({**RUNS, "ActiveState": "failed"}, "missing", "sudo systemctl enable --now tidewater-s3.service"),
    ({**RUNS, "UnitFileState": "disabled"}, "not set up", "sudo systemctl enable tidewater-s3.service"),
    ({"LoadState": "not-found", "ActiveState": "inactive"}, "missing", "sudo apt install --reinstall tidewater-s3"),
    (None, "not checked", "systemctl status tidewater-s3.service"),
])
def test_the_service_and_what_to_do(package, found, state, step):
    package.set_up()
    package.unit(found)
    part = package.doctor(aws=Signed())[1]["service"]
    assert part["state"] == state and part["steps"][0] == step


def test_the_plug_in_taken_out_or_out_of_sight(package, monkeypatch):
    package.set_up()
    (package.plugins / "buckets.json").unlink()
    part = package.doctor(aws=Signed())[1]["console"]
    assert part["state"] == "missing" and part["steps"] == ["sudo apt install --reinstall tidewater-s3"]
    real = Path.stat

    def closed(self, **kw):
        if self.parent == package.plugins:
            raise PermissionError(13, "Permission denied")
        return real(self, **kw)
    monkeypatch.setattr(Path, "stat", closed)
    assert package.doctor(aws=Signed())[1]["console"]["state"] == "ok"


def test_as_the_services_user_it_looks_at_the_check_and_the_services_sign_in(package):
    package.set_up()
    package.as_service()
    parts = package.doctor(aws=Signed())[1]
    assert "aws-cli" not in parts and parts["sign-in"]["state"] == parts["role"]["state"] == "ok"
    assert parts["check"]["state"] == "not set up" and "02:30" in parts["check"]["steps"][0]
    State(package.data / "state").save_check(RESULT)
    assert package.doctor(aws=Signed())[1]["check"]["state"] == "ok"
    doc, parts = package.doctor(aws=NoSignIn())
    assert doc["missing"] == ["sign-in"] and "aws configure" not in json.dumps(parts["sign-in"]["steps"])


def test_a_command_as_the_services_user_signs_in_as_the_service(package):
    package.set_up()
    package.as_service()
    config = package.data / "state" / "aws" / "config"
    config.parent.mkdir()
    config.write_text("[default]\n")
    package.doctor("--offline")
    assert "AWS_CONFIG_FILE" not in os.environ
    args = cli._parser().parse_args(["check"])
    cli._aws(args, S.load_settings(), io.StringIO())
    assert os.environ["AWS_CONFIG_FILE"] == str(config)


def test_a_settings_file_of_ones_own_is_not_the_package(package, tmp_path):
    own = tmp_path / "own.toml"
    own.write_text(f'state_dir = "{tmp_path / "own"}"\n')
    parts = package.doctor("--settings", str(own), aws=Signed())[1]
    assert "service" not in parts and "machine" not in parts and parts["aws-cli"]["what"] == "AWS CLI"


def test_systemctl_is_only_read(monkeypatch):
    asked = []

    def run(args, **kw):
        asked.append(args)
        return DOCTOR.subprocess.CompletedProcess(args, 0, "LoadState=loaded\nActiveState=active\nUnitFileState=enabled\n", "")
    monkeypatch.setattr(DOCTOR.subprocess, "run", run)
    assert DOCTOR._systemctl() == RUNS and asked[0][:2] == ["systemctl", "show"]
    monkeypatch.setattr(DOCTOR.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError()))
    assert DOCTOR._systemctl() is None


# ------------------------------------------------------------ uninstall

def test_the_package_goes_last_and_apt_takes_what_is_on_this_machine(package):
    package.set_up()
    doc, parts = package.uninstall()
    ids = list(parts)
    assert ids[:3] == ["service", "buckets", "machine"] and ids[-1] == "program"
    assert ids.index("machine") < ids.index("role") and not {"console", "settings", "state", "runner-user"} & set(ids)
    assert [s.split("   #")[0] for s in parts["program"]["steps"]] == ["sudo apt remove tidewater-s3", "sudo apt purge tidewater-s3"]
    assert "uv tool" not in json.dumps(doc) and "systemctl --user" not in json.dumps(doc) and "stays" not in doc


def test_every_tw_s3_command_in_it_is_one(package):
    package.set_up()
    for part in package.uninstall()[1].values():
        for step in part["steps"]:
            words = shlex.split(step.split("   #")[0])
            if "tw-s3" in words:
                cli._parser().parse_args(words[words.index("tw-s3") + 1:])


def test_a_person_who_may_not_read_the_ids_is_told_how(package):
    package.set_up()
    machine = package.uninstall("--stays-in-aws")[1]["machine"]
    assert "sudo -u tidewater-s3 tw-s3 uninstall" in machine["note"]
    assert any("list-trust-anchors" in s and "reads only" in s for s in machine["steps"])


def test_nothing_set_up_says_nothing_is_there(package):
    package.as_service()
    code, out = package.run("uninstall", "--stays-in-aws", aws=NoAws())
    assert code == 0 and "deletes nothing in AWS" in out and "AWS was never set up here" in out and "1." not in out


def test_a_setup_that_stopped_partway_names_what_it_made(package):
    package.as_service()
    (package.data / "state" / "setup-steps.json").write_text(json.dumps({"stage": "changes", "made": ["The role tidewater-buckets"]}))
    out = package.run("uninstall", "--stays-in-aws", aws=NoAws())[1]
    assert "stopped partway. It had made: The role tidewater-buckets." in out and "never set up" not in out


def test_a_key_and_log_bucket_are_listed_only_when_setup_made_them(package):
    package.set_up()
    assert list(package.uninstall("--stays-in-aws")[1]) == ["buckets", "machine", "role"]
    package.set_up(f'[kms_keys]\nus-east-1 = "arn:aws:kms:us-east-1:{ACCOUNT}:alias/tidewater-buckets"\n'
                   '[access_log_buckets]\nus-east-1 = "made-up-logs"\n')
    assert list(package.uninstall("--stays-in-aws")[1]) == ["buckets", "machine", "role", "kms-keys", "log-buckets", "storage-lens"]


def test_from_source_it_leaves_out_this_machine(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    out = io.StringIO()
    assert cli.main(["uninstall", "--stays-in-aws", "--json"], aws=NoAws(), out=out, err=io.StringIO()) == 0
    doc = json.loads(out.getvalue())
    assert doc["half_made"] == [] and {p["where"] for p in doc["parts"]} == {"AWS", "AWS (management account)"}


@needs_openssl
def test_after_the_web_setup_each_part_has_its_exact_command(pc, world, capsys):  # noqa: F811
    """The names and IDs are the ones setup made, and following the commands by hand leaves none of them."""
    pc.set_up()
    pc.tool.state.save_check(RESULT)
    before = {p: p.read_bytes() for p in pc.folder.rglob("*") if p.is_file()}
    asked = len(world.asked)
    out = io.StringIO()
    assert cli.main(["uninstall", "--stays-in-aws"], aws=NoAws(), out=out, err=io.StringIO()) == 0
    text = out.getvalue()
    (anchor,), (profile,) = world.anchors.values(), world.profiles.values()
    assert f"--trust-anchor-id {anchor['trustAnchorId']} --region us-east-1" in text
    assert f"--profile-id {profile['profileId']} --region us-east-1" in text
    assert machine_sid(pc.machine()) in text and pc.machine() in text
    assert "aws iam delete-role --role-name tidewater-buckets" in text
    assert "aws s3 rb s3://crm-dev-use1-ab12" in text and "gone-dev-use1-ab12" not in text
    assert not [line for line in text.splitlines() if line.startswith("     tw-s3")]      # it is gone by then
    assert "PRIVATE KEY" not in text and "role_arn out of the settings" not in text
    assert {p: p.read_bytes() for p in pc.folder.rglob("*") if p.is_file()} == before and len(world.asked) == asked
