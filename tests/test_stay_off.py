"""Off survives a restart: on a package install the service signs in to AWS only with what was saved for it (Connect AWS,
tw-s3 setup, or the owner's own settings), never with the role of the cloud machine it runs on.

Offline: the packaged computer of tests/test_setup_steps.py, its service started as `tw-s3 serve` starts it, a stand-in
role of the computer that notes when it is asked for, and every request answered before it is sent."""
from __future__ import annotations

import io
import json

import pytest
from botocore.credentials import Credentials, InstanceMetadataProvider
from test_connect_routes import call, good, pc  # noqa: F401 (pc is the fixture)
from test_disconnect_now import ALL, BUCKET, connect, wire  # noqa: F401 (wire is the fixture)
from test_setup_steps import TOKEN

from tidewater_s3 import cli
from tidewater_s3 import door as DOOR
from tidewater_s3 import identity as ID
from tidewater_s3 import nightly as NIGHTLY
from tidewater_s3 import setup_steps as STEPS

pytestmark = pytest.mark.skipif(not ID.shutil.which("openssl"), reason="needs the openssl command")
ROLE = "arn:aws:iam::111122223333:role/by-hand"


@pytest.fixture
def machine(pc, wire, monkeypatch):  # noqa: F811
    """A cloud machine with a role of its own; .asked counts how often its keys were asked for."""
    pc.asked = []

    def load(self):
        pc.asked.append(1)
        return Credentials("COMPUTERKEY", "made-up", "made-up", method="iam-role")
    monkeypatch.setattr(InstanceMetadataProvider, "load", load)
    monkeypatch.setenv("AWS_CONFIG_FILE", str(pc.data / "aws" / "config"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(pc.data / "aws" / "credentials"))
    monkeypatch.setattr(NIGHTLY.Nightly, "start", lambda self: None)
    token = pc.data / "console.token"
    token.write_text(TOKEN + "\n", encoding="utf-8")
    token.chmod(0o600)
    pc.etc.write_text(pc.etc.read_text(encoding="utf-8") + f'token_file = "{token}"\n', encoding="utf-8")
    pc.wire = wire
    return pc


def serve(pc, work, *more):  # noqa: F811
    """A fresh start of the service, as systemd starts it; work() is done while it runs."""
    pc.here()
    DOOR.open_again()       # a new process: nothing of the last one is remembered
    pc.asked.clear()
    pc.wire.sent.clear()
    done = []

    class Server:
        server_address = ("127.0.0.1", 0)

        def server_close(self):
            pass

    def make(service, host, port):
        pc.service, pc.tool, pc.steps = service, service.tool, service.tool.setup
        return Server()
    pc.mp.setattr("tidewater_s3.web.make_server", make)
    pc.mp.setattr(cli, "run_server", lambda server: done.append(work()))
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(["serve", "--settings", str(pc.etc), *more], out=out, err=err, inp=io.StringIO(""))
    assert (code, len(done)) == (0, 1), err.getvalue()


def plan(pc):  # noqa: F811
    return pc.ask("POST", "/v1/plan", {**ALL, "fields": BUCKET})


def refused(pc) -> None:  # noqa: F811
    assert plan(pc)[0] != 200
    for ask in (pc.tool._account, lambda: pc.tool.aws.s3("us-east-1").list_buckets(), lambda: pc.tool.aws.account_id()):
        with pytest.raises(DOOR.NotConnected):
            ask()
    assert not pc.steps.ready() and not pc.tool.nightly.look()
    assert pc.asked == [] and pc.wire.sent == []


def sign_in_file(pc, monkeypatch) -> None:  # noqa: F811
    """What Connect AWS saves signs in through this tool's command; here its keys are made up."""
    from botocore.credentials import ProcessProvider
    monkeypatch.setattr(ProcessProvider, "load", lambda self: Credentials("SAVEDKEY", "made-up", method="custom-process")
                        if self._credential_process else None)


def test_never_connected_the_computers_own_role_is_not_used(machine):
    serve(machine, lambda: refused(machine))


def test_disconnected_and_started_again_it_stays_off_until_connected_again(machine, monkeypatch):
    sign_in_file(machine, monkeypatch)

    def on_and_off():
        connect(machine)
        assert plan(machine)[0] == 200
        good(machine, "disconnect")
        assert plan(machine)[1]["message"] == DOOR.WORDS
    serve(machine, on_and_off)
    serve(machine, lambda: refused(machine))

    def again():
        refused(machine)
        connect(machine)
        status, doc = plan(machine)
        assert status == 200, doc
    serve(machine, again)
    assert machine.asked == []
    serve(machine, lambda: plan(machine)[0] == 200 or pytest.fail("connected, and refused after a restart"))
    assert machine.wire.sent and machine.asked == []


def test_a_service_set_up_by_hand_to_use_the_computers_role_goes_on(machine):
    machine.etc.write_text(machine.etc.read_text(encoding="utf-8") + f'role_arn = "{ROLE}"\n', encoding="utf-8")

    def works():
        machine.tool.aws.s3("us-east-1").list_buckets()
        assert machine.asked and "AssumeRole" in machine.wire.sent
    serve(machine, works)


def test_localstack_and_sample_mode_are_left_alone(machine):
    serve(machine, lambda: machine.tool._account(), "--sample")
    assert machine.asked == []
    machine.etc.write_text(machine.etc.read_text(encoding="utf-8") + 'endpoint_url = "http://localhost:4566"\n', encoding="utf-8")
    serve(machine, lambda: machine.tool.aws.s3("us-east-1").list_buckets())


def check(machine, *more):
    machine.here()
    machine.asked.clear()
    machine.wire.sent.clear()
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(["check", "--json", "--settings", str(machine.etc), *more], out=out, err=err, inp=io.StringIO(""))
    return code, out.getvalue() + err.getvalue()


def test_a_command_as_the_services_user_is_held_to_the_same_and_a_persons_own_is_not(machine, monkeypatch):
    code, said = check(machine)
    assert code == 1 and DOOR.NOT_CONNECTED in said and machine.asked == [] and machine.wire.sent == []
    here = machine.here

    def as_a_person():
        here()
        monkeypatch.setattr(STEPS, "is_service_user", lambda: False)
    machine.here = as_a_person
    assert DOOR.NOT_CONNECTED not in check(machine)[1] and machine.asked


@pytest.mark.parametrize("name, text, counts", [
    ("config", "[default]\nregion = us-east-1\n", False), ("config", "", False), ("config", "not a config", False),
    ("config", "[profile other]\ncredential_process = x\n", False),
    ("config", "[default]\ncredential_process = x\n", True),
    ("config", "[default]\nrole_arn = x\ncredential_source = Ec2InstanceMetadata\n", True),
    ("credentials", "[default]\naws_access_key_id = X\naws_secret_access_key = y\n", True)])
def test_only_a_sign_in_in_the_services_aws_files_counts(pc, name, text, counts):  # noqa: F811
    folder = pc.data / "aws"
    folder.mkdir()
    (folder / name).write_text(text, encoding="utf-8")
    assert STEPS.has_sign_in(pc.settings(), folder / "config", environ={}) is counts


def test_the_sentence_is_plain():
    assert not any(word in json.dumps(DOOR.NOT_CONNECTED) for word in ("role", "arn", "credential", "IMDS"))
