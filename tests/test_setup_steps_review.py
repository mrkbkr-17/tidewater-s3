"""The security review of setup on a packaged install, for what is still there: each test
failed before its fix. Offline: a made-up account in memory (standin_aws.py) and the real openssl command."""

from __future__ import annotations

import io
import os
import stat

import pytest
from standin_aws import ACCOUNT, Access, Machine
from test_setup_steps import ROLE, ROLE_ARN, Computer, pc, world  # noqa: F401 (pc and world are fixtures)

from tidewater_s3 import cli
from tidewater_s3 import identity as ID
from tidewater_s3 import settings as S
from tidewater_s3 import setup_steps as STEPS
from tidewater_s3.setup import apply_setup, machine_statement, plan_machine_undo

pytestmark = pytest.mark.skipif(not ID.shutil.which("openssl"), reason="needs the openssl command")


# ------------------------------------------------------------ 4. only the service's own user offers setup

def test_a_service_run_by_someone_else_does_not_offer_setup(pc, tmp_path, monkeypatch):  # noqa: F811
    import argparse
    made = []
    monkeypatch.setattr("tidewater_s3.web.make_server", lambda service, host, port: made.append(service) or (_ for _ in ()).throw(ValueError("stop")))
    args = argparse.Namespace(sample=False, sample_buckets=0, host=None, port=None, open=True, settings=str(pc.etc), json=False,
                              command="serve")
    settings = pc.settings()
    for owner, offered in ((os.getuid() + 1, False), (os.getuid(), True)):
        monkeypatch.setattr(S, "_owner", lambda folder, owner=owner: owner)
        cli._serve(args, settings, Machine(pc.w), io.StringIO(), io.StringIO())
        assert (made[-1].tool.setup is not None) is offered


def test_the_services_user_is_known_before_its_state_folder_is_there(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "SERVICE_STATE", tmp_path / "s3" / "state")
    assert not STEPS.is_service_user()          # nothing of the package here
    (tmp_path / "s3").mkdir()
    assert STEPS.is_service_user()


# ------------------------------------------------------------ 5. the settings file can always be read

def test_the_settings_file_is_never_closed_to_everyone_for_a_moment(tmp_path, monkeypatch):
    p = tmp_path / "s.toml"
    p.write_text("# mine\n")
    p.chmod(0o644)
    seen, real = [], os.replace
    def replace(a, b):
        real(a, b)
        seen.append(stat.S_IMODE(os.stat(b).st_mode))
    monkeypatch.setattr(os, "replace", replace)
    STEPS.add_settings(p, {"role_arn": ROLE_ARN})
    assert seen == [0o644]


# ------------------------------------------------------------ 6. the command another user is given is the one they typed

def test_the_command_for_the_services_user_keeps_what_was_asked(pc, world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(S, "_owner", lambda folder: os.getuid() + 1)
    monkeypatch.setattr(S, "own_state", lambda folder: folder)
    def said(*argv):
        out, err = io.StringIO(), io.StringIO()
        assert cli.main(["setup", "--settings", str(pc.etc), *argv], Access(world), out, err) != 0
        return out.getvalue() + err.getvalue()
    assert "tw-s3 setup --remove-machine-identity --disable-only --machine 0a1b2c3d --apply" in said(
        "--remove-machine-identity", "--machine", "0a1b2c3d", "--disable-only", "--apply")
    assert "tw-s3 setup --machine-identity --kms" in said("--machine-identity", "--kms")
    assert "'0a; reboot'" in said("--remove-machine-identity", "--machine", "0a; reboot")


# ------------------------------------------------------------ 7. two computers at the same moment

def another(world):  # noqa: F811
    """Another computer's statement, put in the role's trust."""
    st = machine_statement(f"arn:aws:rolesanywhere:us-east-1:{ACCOUNT}:trust-anchor/{'b' * 36}", f"{ROLE}-machine-0b0b0b0b")
    doc = world.roles[ROLE]["AssumeRolePolicyDocument"]
    world.roles[ROLE]["AssumeRolePolicyDocument"] = {**doc, "Statement": [*doc["Statement"], st]}
    return st


def test_a_computer_added_while_the_changes_are_made_is_not_cut_off(pc, world, tmp_path, monkeypatch):  # noqa: F811
    pc.set_up()
    two = Computer(tmp_path / "two", world, monkeypatch)
    plan, _ = two.plan()
    added = []

    # The third computer comes in right after this one's trust anchor is made, before the role's trust is written.
    def client(service, region):
        if world.asked[-1:] == ["create_trust_anchor"] and not added:
            added.append(another(world))
        return world.client(service, region)
    stopped = apply_setup(plan, client, ACCOUNT)
    assert added and added[0] in world.roles[ROLE]["AssumeRolePolicyDocument"]["Statement"]
    assert stopped.status == "failed" and "changed" in stopped.message
    two.set_up()
    trust = world.roles[ROLE]["AssumeRolePolicyDocument"]["Statement"]
    assert added[0] in trust and len([s for s in trust if "Machine" in s.get("Sid", "")]) == 3


def test_an_undo_does_not_cut_off_a_computer_added_meanwhile(pc, world):  # noqa: F811
    pc.set_up()
    world.roles[ROLE]["AssumeRolePolicyDocument"]["Statement"].append(
        {"Effect": "Allow", "Principal": {"AWS": f"arn:aws:iam::{ACCOUNT}:role/people"}, "Action": "sts:AssumeRole"})
    undo = plan_machine_undo(pc.settings(), world.client, ACCOUNT)
    st = another(world)
    result = apply_setup(undo, world.client, ACCOUNT)
    assert result.status == "failed" and "changed" in result.message and len(world.anchors) == 1
    assert st in world.roles[ROLE]["AssumeRolePolicyDocument"]["Statement"]
    assert apply_setup(plan_machine_undo(pc.settings(), world.client, ACCOUNT), world.client, ACCOUNT).status == "done"
    assert st in world.roles[ROLE]["AssumeRolePolicyDocument"]["Statement"]
