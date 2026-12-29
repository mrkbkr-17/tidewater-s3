"""The console and this tool together through Connect AWS in one visit (the setup step aws-connect): the console's own
server, its signed calls, and this tool's service. Needs the console's package beside this one, so it is skipped without it:

    PYTHONPATH=<console repository> pytest tests/test_setup_steps_console.py

Offline: made-up answers for AWS, its documentation account, and the real openssl command on files in a temporary folder.
Each side alone: tests/test_connect_routes.py here, tests/test_tool_steps_connect.py in the console."""

from __future__ import annotations

import importlib.util
import json
import os
from urllib.parse import urlsplit

import pytest

pytest.importorskip("tidewater_console", reason="needs the console's package")
from fastapi.testclient import TestClient  # noqa: E402
from standin_aws import Account  # noqa: E402
from test_connect import ACCOUNT, REGION, S3, VALUE_TEXT, denied  # noqa: E402
from test_connect_routes import KEY, aws  # noqa: E402
from test_setup_steps import TOKEN, Computer  # noqa: E402
from tidewater_console import session  # noqa: E402
from tidewater_console.app import create_app  # noqa: E402
from tidewater_console.plugins.client import Caller  # noqa: E402
from tidewater_console.settings import Settings  # noqa: E402
from tidewater_s3 import connect as C  # noqa: E402
from tidewater_s3 import identity as ID  # noqa: E402
from tidewater_s3.connect import routes as ROUTES  # noqa: E402

# A console that turns S3 on from its own page (setup_page in the manifest) leaves this step out, by its contract.
pytestmark = [pytest.mark.skipif(not ID.shutil.which("openssl"), reason="needs the openssl command"),
              pytest.mark.skipif(importlib.util.find_spec("tidewater_console.tool_steps.tool_page") is not None,
                                 reason="for a console from before the tool's own page")]
STEP = "/api/v1/setup/steps/buckets/aws-connect"
DIGITS = ACCOUNT[-4:]
EC2_PORT = 21102


class Owner:
    def phase(self):
        return "ready"

    def is_owner(self, person):
        return person.get("id") == "owner"


class Console:
    """The console on one computer, with this tool plugged in; presses what a person would press."""

    def __init__(self, pc: Computer, folder) -> None:
        self.pc, self.folder = pc, folder
        (folder / "plugins.d").mkdir(parents=True)
        (folder / "web").mkdir()
        (folder / "web" / "index.html").write_text("<html>app</html>")
        (folder / "token").write_text(TOKEN)
        os.chmod(folder / "token", 0o600)
        (folder / "plugins.d" / "buckets.json").write_text(json.dumps(
            {"id": "buckets", "base_url": "http://127.0.0.1:21101", "token_file": str(folder / "token")}))
        self.start()

    def beside_ec2(self, region) -> None:
        """Another tool was here first, connected to AWS in that region."""
        self.ec2 = {
            "/v1/plugin.json": {"contract": "v1", "id": "ec2", "name": "Amazon EC2", "version": "1.0.0", "tabs": [], "setup_steps": [
                {"id": "turn-on", "title": "Turn on", "description": "Made up.", "endpoint": "/v1/setup/turn-on"}]},
            "/v1/setup/connect/where": {
                "connected": True, "state": "on", "account": ACCOUNT, "region": region, "stack": "tidewater-ec2", "role": "tidewater-ec2",
                "link": f"https://{region}.console.aws.amazon.com/cloudformation/home?region={region}#/stacks"}}
        (self.folder / "plugins.d" / "ec2.json").write_text(json.dumps(
            {"id": "ec2", "base_url": f"http://127.0.0.1:{EC2_PORT}", "token_file": str(self.folder / "token")}))
        self.start()

    def start(self) -> None:
        settings = Settings(mode="live", provider="identity-center", web_dir=str(self.folder / "web"),
                            state_dir=str(self.folder / "data"))
        app = create_app(settings, key=b"k" * 40, folder=self.folder / "plugins.d", caller=Caller(self.send), owner=Owner(),
                         provider=object())
        self.web = TestClient(app, base_url="https://console.test")
        self.web.cookies.set(session.COOKIE, app.state.sessions.issue("owner", "Owner", ["edw_admin"], 6000))

    def send(self, method, url, headers, body, timeout):
        if urlsplit(url).port == EC2_PORT:
            return 200, json.dumps(self.ec2[urlsplit(url).path]).encode()
        self.pc.here()
        status, doc = self.pc.service.handle(method, urlsplit(url).path, dict(headers), body or b"")
        return status, json.dumps(doc).encode()

    def steps(self):
        r = self.web.get("/api/v1/setup/steps")
        assert r.status_code == 200, r.text
        return [(s["id"], s["state"]) for s in r.json()["steps"]], r.json()["phase"]

    def look(self):
        return self.web.get(STEP).json()["state"]

    def press(self, action, status=200, **values):
        r = self.web.post(STEP, json={"action": action, "input": values}, headers={"Origin": "https://console.test"})
        assert r.status_code == status, r.text
        return r.json()

    def to_aws(self):
        self.press("choose", path="have")
        assert self.press("details", region=REGION)["state"]["page"] == "aws"

    def on_disk(self):
        return "\n".join(p.read_text(errors="replace") for p in self.folder.rglob("*") if p.is_file())


@pytest.fixture
def one(tmp_path, monkeypatch):
    for var in list(os.environ):
        if var.startswith(("TW_S3_", "BUCKETS_", "AWS_")):
            monkeypatch.delenv(var)
    monkeypatch.setattr(ROUTES, "WAIT_SECONDS", 0.0)
    aws(monkeypatch, S3(["photos"], opens=denied("GetObject")))
    return Console(Computer(tmp_path / "one", Account(), monkeypatch), tmp_path / "console-one")


def test_one_visit_through_the_console(one):
    assert one.steps()[0] == [("aws-connect", "pending")]
    one.to_aws()
    opened = one.press("link")["open"]
    assert opened.startswith(f"https://{REGION}.console.aws.amazon.com/cloudformation/")
    setup_file = one.web.get(STEP + "/file")
    assert setup_file.status_code == 200 and "BEGIN CERTIFICATE" in setup_file.text and "PRIVATE" not in setup_file.text
    back = one.press("returned", value=VALUE_TEXT)
    assert back["state"]["page"] == "confirm" and ACCOUNT not in json.dumps(back)      # not shown before the digits match
    wrong = "0000" if DIGITS != "0000" else "1111"
    assert "digits" in one.press("test", digits=wrong)["field_errors"] and not one.pc.settings().role_arn
    tested = one.press("test", digits=DIGITS)["state"]
    assert tested["page"] == "done" and [c["ok"] for c in tested["checks"]] == [True, True, True]
    assert not one.pc.settings().role_arn                               # tested, and nothing saved yet
    one.press("finish")
    saved, connection = one.pc.settings(), C.parse(VALUE_TEXT)
    assert (saved.role_arn, saved.account_id, saved.regions) == (connection.role_arn, ACCOUNT, (REGION,))
    assert one.steps() == ([("aws-connect", "done")], "done") and one.pc.steps.ready()
    assert "PRIVATE" not in one.on_disk()


def test_both_restarting_in_the_middle_lose_nothing(one):
    one.to_aws()
    one.press("link")
    one.press("returned", value=VALUE_TEXT)
    one.pc.restart()
    one.start()
    assert one.look()["page"] == "confirm"
    assert one.press("test", digits=DIGITS)["state"]["page"] == "done"
    one.press("finish")
    assert one.steps()[1] == "done"


def test_an_access_key_in_the_box_is_cleared_and_kept_nowhere(one):
    one.to_aws()
    one.press("link")
    refused = one.press("returned", value=KEY)
    assert "access key" in refused["field_errors"]["value"] and refused["state"]["returned"] is None
    assert KEY not in one.on_disk() + one.pc.everything_on_disk()


def test_a_refused_sign_in_connects_nothing_and_can_be_tested_again(one, monkeypatch):
    one.to_aws()
    one.press("link")
    one.press("returned", value=VALUE_TEXT)
    s3 = S3(["photos"], opens=denied("GetObject"))
    aws(monkeypatch, s3, post=lambda url, headers, body: (403, b'{"message": "Untrusted certificate"}', ""))
    state = one.press("test", digits=DIGITS)["state"]
    assert [c["ok"] for c in state["checks"]] == [False, False, False] and "Untrusted certificate" in state["aws_answer"]
    one.press("finish", status=409)
    assert not one.pc.settings().role_arn and one.steps()[0] == [("aws-connect", "pending")]
    aws(monkeypatch, s3)
    one.press("test")
    one.press("finish")
    assert one.steps()[1] == "done"


@pytest.mark.xfail(strict=True, reason="the console marks the step done only by its own Finish and never "
                                       "asks the tool, so a computer that signs in already is asked to connect again")
def test_an_install_that_is_connected_already_asks_nothing(one):
    one.pc.etc.write_text(one.pc.etc.read_text() + f'role_arn = "{C.parse(VALUE_TEXT).role_arn}"\n')
    one.pc.restart()
    assert one.pc.steps.ready()                                         # the tool knows
    one.look()
    assert one.steps() == ([("aws-connect", "done")], "done")


def test_added_after_ec2_s3_starts_in_the_region_in_use_and_awss_answer_wins(one):
    pytest.importorskip("tidewater_console.tool_steps.known", reason="needs a console that hands the region over")
    one.beside_ec2("eu-west-1")
    assert one.look()["region"] == "eu-west-1"
    one.press("choose", path="have")
    one.press("details", region=one.look()["region"])                   # kept as filled in
    assert one.press("link")["open"].startswith("https://eu-west-1.console.aws.amazon.com/cloudformation/")
    assert 'Default: "eu-west-1"' in one.web.get(STEP + "/file").text
    one.press("details", region="ca-central-1")                         # changed by the person
    assert one.press("link")["open"].startswith("https://ca-central-1.console.aws.amazon.com/cloudformation/")
    one.press("returned", value=VALUE_TEXT)                             # the stack is in REGION: AWS says so
    one.press("test", digits=DIGITS)
    one.press("finish")
    assert one.pc.settings().regions == (REGION,) and one.pc.settings().role_arn.endswith("role/tidewater-buckets")
