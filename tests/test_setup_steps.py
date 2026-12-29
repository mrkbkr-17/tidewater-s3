"""What setup writes on a packaged install, and the running service that goes on with it (setup_steps.py): the settings,
the service's own AWS sign-in, a second machine, the note an earlier version's setup pages left.
Offline: a made-up account in memory (standin_aws.py) and the real openssl command."""

from __future__ import annotations

import json
import os
import stat
import time
from dataclasses import replace
from pathlib import Path

import pytest
from signed_note import console_header
from standin_aws import ACCOUNT, Account, Machine
from tidewater_toolkit.serve import Person

from tidewater_s3 import identity as ID
from tidewater_s3 import settings as S
from tidewater_s3 import setup_steps as STEPS
from tidewater_s3.setup import TRUST_LIMIT, apply_setup, machine_name, plan_machine_undo, plan_setup, trust_size
from tidewater_s3.state import State
from tidewater_s3.web import BucketsTool, S3Service, openapi_doc

pytestmark = pytest.mark.skipif(not ID.shutil.which("openssl"), reason="needs the openssl command")
TOKEN = "made-up-token-" + "z" * 40
ROLE = "tidewater-buckets"
ROLE_ARN = f"arn:aws:iam::{ACCOUNT}:role/{ROLE}"


class Computer:
    """One machine with the package installed: its files, and its service (started again with restart())."""

    def __init__(self, folder: Path, world: Account, monkeypatch) -> None:
        self.folder, self.w, self.mp = folder, world, monkeypatch
        self.etc, self.data = folder / "etc" / "settings.toml", folder / "lib"
        self.etc.parent.mkdir(parents=True)
        self.data.mkdir()
        self.etc.write_text(f'# kept words\nstate_dir = "{self.data / "state"}"\n', encoding="utf-8")
        self.etc.chmod(0o644)
        self.restart()

    def here(self) -> None:
        self.mp.setattr(S, "PACKAGED", self.etc)
        self.mp.setattr(S, "SERVICE_STATE", self.data / "state")
        self.mp.setattr(S, "_owner", lambda folder: os.getuid())

    def restart(self) -> None:
        self.here()
        settings = S.load_settings(self.etc)
        self.tool = BucketsTool(settings, Machine(self.w, settings), State(settings.state_dir))
        self.steps = self.tool.setup = STEPS.SetupSteps(
            self.tool, self.etc, self.data / "aws" / "config", service_access=lambda old, s: Machine(self.w, s))
        self.service = S3Service(self.tool, TOKEN, tool_id="buckets", openapi_doc=openapi_doc())

    def ask(self, method: str, path: str, body=None, person=Person("owner", "Owner", ("admin",))):
        self.here()
        headers = console_header(TOKEN, person.id, person.roles, "buckets", now=time.time()) if person else {}
        return self.service.handle(method, path, headers, json.dumps(body).encode() if body is not None else b"")

    def plan(self, region="us-east-1", **options):
        """What tw-s3 setup --machine-identity plans here, and the settings it plans for."""
        s = self.settings()
        s = replace(s, regions=(region, *(r for r in s.regions if r != region)) if self.regions_chosen else (region,))
        return plan_setup(s, self.w.client, ACCOUNT, machine_identity=True, settled=True, **options), s

    def set_up(self, region="us-east-1", **options):
        """tw-s3 setup --machine-identity --apply on this machine; the running service goes on with it, as after Connect AWS."""
        plan, s = self.plan(region, **options)
        result = apply_setup(plan, self.w.client, ACCOUNT)
        assert result.status == "done", result.message
        STEPS.write_machine_files(s, plan.settings_lines, self.etc, self.steps.aws_config)
        self.steps._pick_up()
        self.steps.on_done()
        return plan

    @property
    def regions_chosen(self) -> bool:
        return "regions" in S.read_console_file(str(self.data / "state"))

    def settings(self):
        self.here()
        return S.load_settings(self.etc)

    def machine(self) -> str:
        s = self.settings()
        return machine_name(s, ID.machine_id(ID.folder_of(s)))

    def everything_on_disk(self) -> str:
        return "\n".join(p.read_text(errors="replace") for p in self.folder.rglob("*") if p.is_file())


@pytest.fixture
def world() -> Account:
    return Account()


@pytest.fixture
def pc(tmp_path, world, monkeypatch) -> Computer:
    for var in list(os.environ):
        if var.startswith(("TW_S3_", "BUCKETS_", "AWS_")):
            monkeypatch.delenv(var)
    return Computer(tmp_path / "one", world, monkeypatch)


# ------------------------------------------------------------ where setup is offered

def test_only_the_packages_own_settings_file_asks_for_setup(pc, tmp_path):
    assert STEPS.packaged(str(pc.etc)) and not STEPS.packaged(None) and not STEPS.packaged(tmp_path / "data/settings.toml")
    assert [s["id"] for s in pc.ask("GET", "/v1/plugin.json", person=None)[1]["setup_steps"]] == ["aws-connect"]
    assert pc.ask("POST", "/v1/setup/connect/where", {})[0] == 200
    pc.tool.setup = None        # Docker, a source install, a live dev console
    assert "setup_steps" not in pc.ask("GET", "/v1/plugin.json", person=None)[1]
    assert pc.ask("POST", "/v1/setup/connect/where", {})[0] == 404


def test_the_two_earlier_steps_are_gone(pc):
    for method in ("GET", "POST"):
        for step in ("aws-signin", "aws-changes"):
            assert pc.ask(method, f"/v1/setup/{step}", {} if method == "POST" else None)[0] == 404
    assert not [p for p in openapi_doc()["paths"] if "aws-" in p]


def test_serve_asks_for_setup_on_a_packaged_install_only(pc, tmp_path, monkeypatch):
    import argparse
    import io
    from tidewater_s3 import cli
    made = []
    monkeypatch.setattr("tidewater_s3.web.make_server", lambda service, host, port: made.append(service) or (_ for _ in ()).throw(ValueError("stop here")))
    for path, there in ((pc.etc, True), (tmp_path / "other.toml", False)):
        path.touch()
        args = argparse.Namespace(sample=False, sample_buckets=0, host=None, port=None, open=True, settings=str(path), json=False,
                                  command="serve")
        cli._serve(args, pc.settings(), Machine(pc.w), io.StringIO(), io.StringIO())
        assert (made[-1].tool.setup is not None) is there


# ------------------------------------------------------------ the whole way through

def test_setup_ends_with_a_service_that_signs_in_by_itself(pc, world):
    assert not pc.steps.ready()
    pc.set_up("eu-west-1")
    assert "create_user" not in world.asked and "create_access_key" not in world.asked and world.buckets == {}
    # The settings: read by everyone, the words in the file kept; the service's own sign-in: its own only.
    text = pc.etc.read_text()
    assert text.startswith("# kept words\n") and stat.S_IMODE(pc.etc.stat().st_mode) == 0o644
    s = pc.settings()
    assert s.role_arn == ROLE_ARN and s.regions == ("eu-west-1",)
    config = pc.data / "aws" / "config"
    assert stat.S_IMODE(config.stat().st_mode) == 0o600 and stat.S_IMODE(config.parent.stat().st_mode) == 0o700
    assert "[default]" in config.read_text() and "credential_process = " in config.read_text()
    # The running service goes on with them, without a restart.
    assert pc.tool.s.role_arn == ROLE_ARN and pc.tool._account() == ACCOUNT and pc.steps.ready()
    pc.restart()
    assert pc.steps.ready() and pc.tool._account() == ACCOUNT


def test_your_own_key_and_the_log_bucket_are_made_in_one_go(pc, world):
    pc.set_up(kms=True, log_buckets=True)
    s = pc.settings()
    (bucket,) = world.buckets
    assert s.kms_keys == {"us-east-1": f"arn:aws:kms:us-east-1:{ACCOUNT}:alias/tidewater-buckets"}
    assert s.access_log_buckets == {"us-east-1": bucket} and len(world.keys) == 1
    # The role covers them already: the same setup again has nothing to do.
    again = plan_setup(s, world.client, ACCOUNT, kms=True, log_buckets=True, machine_identity=True)
    assert again.calls == [], [c.operation for c in again.calls]


# ------------------------------------------------------------ the note an earlier version's setup pages left

@pytest.mark.parametrize("stage, ready", [("changes", False), ("check", False), ("done", True), ("odd", True)])
def test_an_earlier_versions_note_still_counts(pc, stage, ready):
    pc.set_up()
    note = pc.data / "state" / STEPS.RECORD
    note.write_text(json.dumps({"version": 1, "stage": stage, "region": "us-east-1", "account": ACCOUNT, "made": []}))
    pc.restart()
    assert pc.steps.ready() is ready and pc.steps.saved()
    STEPS.forget_setup(pc.settings())
    pc.restart()
    assert pc.steps.ready() and not note.exists()


# ------------------------------------------------------------ a second machine

def test_a_second_machine_never_cuts_the_first_one_off(pc, world, tmp_path, monkeypatch):
    pc.set_up()
    first = pc.machine()
    kept = json.dumps([world.anchors, world.profiles])
    two = Computer(tmp_path / "two", world, monkeypatch)
    assert two.set_up().others == [first]
    assert two.machine() != first and len(world.anchors) == len(world.profiles) == 2
    assert all(json.dumps(v) in kept for v in (world.anchors["ta-0001"], world.profiles["pr-0001"]))
    for c in (pc, two):
        c.here()
        s = c.settings()
        assert Machine(world).signs_in(ID.folder_of(s), ID.config_arns(ID.folder_of(s))) == ""
    # Undo on the second one takes only its own.
    s = two.settings()
    undo = plan_machine_undo(s, world.client, ACCOUNT, remove_keys=True)
    assert undo.others == [first] and apply_setup(undo, world.client, ACCOUNT).status == "done"
    assert [a["name"] for a in world.anchors.values()] == [first] == [p["name"] for p in world.profiles.values()]
    s = pc.settings()
    assert Machine(world).signs_in(ID.folder_of(s), ID.config_arns(ID.folder_of(s))) == ""


def test_a_role_with_no_room_for_another_machine_says_so_before_anything_is_made(pc, world, tmp_path, monkeypatch):
    done = 0
    for n in range(12):
        c = Computer(tmp_path / f"pc{n}", world, monkeypatch)
        plan, _ = c.plan()
        if plan.blocked:
            break
        c.set_up()
        done += 1
    assert 2 <= done < 12 and "no room for another computer" in plan.blocked[0]
    before = json.dumps([world.anchors, world.roles])
    assert apply_setup(plan, world.client, ACCOUNT).status == "refused" and json.dumps([world.anchors, world.roles]) == before
    assert trust_size(world.roles[ROLE]["AssumeRolePolicyDocument"]) <= TRUST_LIMIT


# ------------------------------------------------------------ the settings file

def test_settings_are_added_above_the_tables_and_the_rest_stays(tmp_path):
    p = tmp_path / "s.toml"
    p.write_text('# mine\nregions = ["us-east-1"]\n\n[retention_presets]\n# short\nweek = 7\n')
    p.chmod(0o644)
    STEPS.add_settings(p, {"role_arn": ROLE_ARN, "kms_keys": {"us-east-1": "k"}})
    text = p.read_text()
    assert "# mine" in text and "# short" in text and text.index("role_arn") < text.index("[retention_presets]")
    assert S.read_toml(p) == {"regions": ["us-east-1"], "retention_presets": {"week": 7}, "role_arn": ROLE_ARN,
                              "kms_keys": {"us-east-1": "k"}}
    before = p.read_text()
    STEPS.add_settings(p, {"role_arn": ROLE_ARN})
    assert p.read_text() == before and len(list(tmp_path.iterdir())) == 1


def test_a_setting_that_must_change_keeps_a_copy_of_the_file(tmp_path):
    p = tmp_path / "s.toml"
    old = '# mine\nrole_arn = "old"\nkms_keys = { "eu-west-1" = "e" }\n'
    p.write_text(old)
    p.chmod(0o644)
    STEPS.add_settings(p, {"role_arn": ROLE_ARN, "kms_keys": {"us-east-1": "k"}})
    assert S.read_toml(p) == {"role_arn": ROLE_ARN, "kms_keys": {"eu-west-1": "e", "us-east-1": "k"}}
    (copy,) = [f for f in tmp_path.iterdir() if f != p]
    assert copy.read_text() == old and stat.S_IMODE(p.stat().st_mode) == 0o644


def test_an_aws_config_made_by_hand_is_copied_first(pc):
    config = pc.data / "aws" / "config"
    config.parent.mkdir()
    config.write_text("[default]\nregion = eu-west-1\n")
    pc.set_up()
    copies = [f for f in config.parent.iterdir() if f != config]
    assert [f.read_text() for f in copies] == ["[default]\nregion = eu-west-1\n"]


def test_regions_saved_on_the_settings_page_follow(pc):
    S.write_console_file(str(pc.data / "state"), {"regions": ["eu-west-1"]})
    pc.restart()
    pc.set_up("us-west-2")
    assert pc.settings().regions == ("us-west-2", "eu-west-1")
