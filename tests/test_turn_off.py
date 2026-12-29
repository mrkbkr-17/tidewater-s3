"""Turn off for now and Connect again for S3 (connect/routes.py: pause, resume; paused.py, door.py): nothing goes to AWS while it
is off, whoever asks (the service, after a restart, a command, the nightly check, the sign-in helper), the key stays as it is,
and Connect again asks AWS once.

Offline: the connected computer of tests/test_disconnect_now.py, whose AWS is a stand-in at the end of the wire that notes every
request. Nothing here was run in AWS."""
from __future__ import annotations

import io
import json
import os
import threading

import pytest
from test_connect import ACCOUNT, ANSWER, REGION, VALUE_TEXT
from test_connect_routes import call, good, pc  # noqa: F401 (pc is the fixture)
from test_disconnect_now import apply, connect, on, plan, wire  # noqa: F401 (on, wire are fixtures)
from tidewater_toolkit.serve import Person

from tidewater_s3 import cli
from tidewater_s3 import door as DOOR
from tidewater_s3 import identity as ID
from tidewater_s3 import nightly as NIGHTLY
from tidewater_s3 import paused as PAUSED
from tidewater_s3 import setup_steps as STEPS
from tidewater_s3.connect import again as AGAIN
from tidewater_s3.connect import routes as ROUTES

pytestmark = pytest.mark.skipif(not ID.shutil.which("openssl"), reason="needs the openssl command")


@pytest.fixture
def helper(on, wire, monkeypatch):  # noqa: F811
    """The key's own way to AWS (IAM Roles Anywhere), counted on the same wire. answer: what AWS says to it."""
    def post(url, headers, body):
        wire.sent.append("CreateSession")
        if isinstance(post.answer, Exception):
            raise post.answer
        return post.answer
    post.answer = (201, ANSWER, "")
    monkeypatch.setattr(ID, "_post", post)
    monkeypatch.setattr("socket.socket.connect", lambda *_: pytest.fail("a test reached for the network"))
    monkeypatch.setattr("socket.getaddrinfo", lambda *_, **__: pytest.fail("a test reached for the network"))
    DOOR.off_when(lambda: PAUSED.is_off(on.tool.s))     # as cli._main does for the service
    wire.sent.clear()
    return post


def kept(on) -> dict[str, tuple[bytes, int, int]]:  # noqa: F811
    """The key and the settings: every file's content, owner and rights."""
    folder = ID.folder_of(on.settings())
    files = [*(p for p in folder.iterdir() if p.is_file()), on.etc, on.steps.aws_config]
    return {str(p): (p.read_bytes(), p.stat().st_uid, p.stat().st_mode) for p in files if p.name != ".lock"}


def restart(on) -> None:  # noqa: F811
    """The service (or the computer) starts again: nothing held in memory, only what is saved."""
    DOOR.open_again()
    on.restart()
    on.steps.service_access = STEPS._service_access
    on.tool.aws = STEPS._service_access(None, on.tool.s)
    DOOR.only_with(on.steps.saved)
    DOOR.off_when(lambda: PAUSED.is_off(on.tool.s))


def run(on, *argv):  # noqa: F811
    on.here()
    out, err = io.StringIO(), io.StringIO()
    code = cli.main([*argv], out=out, err=err, inp=io.StringIO(""))
    return code, out.getvalue(), err.getvalue()


# ------------------------------------------------------------ off

def test_pause_keeps_the_key_drops_the_access_and_says_paused(on, wire, helper):  # noqa: F811
    assert plan(on)[0] == 200 and good(on, "where")["state"] == "on"
    held, client, before = on.tool.aws, on.tool.aws.s3(REGION), kept(on)
    wire.sent.clear()
    assert good(on, "pause") == {"state": "paused"} == good(on, "pause")
    assert on.tool.aws is not held and DOOR.is_shut() and kept(on) == before
    where = good(on, "where")
    assert (where["state"], where["connected"], where["account"], where["stack"]) == ("paused", True, ACCOUNT, "tidewater")
    status, doc = plan(on)
    assert (status, doc["message"]) == (409, DOOR.OFF)
    for ask in (client.list_buckets, lambda: on.tool.aws.s3(REGION).list_buckets()):
        with pytest.raises(DOOR.OffForNow):
            ask()
    assert wire.sent == []


def test_the_status_says_off_for_now_and_does_not_lead_to_setup(on, wire, helper):  # noqa: F811
    good(on, "pause")
    status = on.ask("GET", "/v1/status")[1]
    assert status["line"] == "S3 is off for now. Nothing is sent to AWS. This computer keeps its key."
    assert status["off_for_now"] is True and "setup_step" not in status and on.tool._lost() is None
    assert on.ask("GET", "/v1/status", person=Person("sam-rivera", "Sam Rivera", ("viewer",)))[0] == 403
    for path in ("/v1/pages/overview", "/v1/pages/needs"):
        on.ask("GET", path)
    assert wire.sent == []


def test_new_bucket_in_the_search_leads_to_connect_again_while_off_for_now(on, wire, helper):  # noqa: F811
    def opens():
        m = on.ask("GET", "/v1/plugin.json")[1]
        return [t["opens"] for t in m["tasks"] if t["key"] == "new-bucket"], len(m["tasks"]), len(m["request_types"])
    form = ([{"form": "/v1/forms/s3_bucket"}], opens()[1], 1)
    assert opens() == form and form[1] > 1
    good(on, "pause")
    assert opens() == ([{"page": "/v1/pages/buckets"}], 1, 0)
    assert wire.sent == []
    good(on, "resume")
    assert opens() == form


def test_it_stays_off_after_a_restart_of_the_service(on, wire, helper):  # noqa: F811
    good(on, "pause")
    restart(on)
    assert not DOOR.is_shut() and good(on, "where")["state"] == "paused"     # by the mark alone
    assert plan(on)[0] == 409
    with pytest.raises(DOOR.OffForNow):
        on.tool.aws.s3(REGION).list_buckets()
    assert wire.sent == []


def test_the_nightly_check_and_the_storage_numbers_wait(on, wire, helper):  # noqa: F811
    ran = []
    nightly = NIGHTLY.Nightly(on.tool, lambda *_: ran.append(1) or True)
    nightly.now()
    good(on, "pause")
    assert not nightly.look() and ran == [] and nightly.waiting() is NIGHTLY.OFF
    looked, stop = threading.Event(), threading.Event()
    on.tool.recover, on.tool._stats = looked.set, lambda: ran.append("stats")
    thread = on.tool.keep_stats_fresh(stop, every_seconds=0.01, at_once=True)
    assert looked.wait(5)
    stop.set()
    thread.join(5)
    assert ran == [] and wire.sent == []
    good(on, "resume")
    assert nightly.look() and ran == [1]        # made up for


@pytest.mark.parametrize("argv", [("who", "crm-dev-use1-ab12"), ("check",), ("check", "--save"), ("files", "crm-dev-use1-ab12"), ("setup",),
                                  ("access", "crm-dev-use1-ab12"), ("export", "crm-dev-use1-ab12"), ("tables", "list"),
                                  ("delete", "crm-dev-use1-ab12", "--confirm", "crm-dev-use1-ab12"), ("owners", "--refresh"),
                                  ("link", "crm-dev-use1-ab12", "a.txt"), ("setup", "--kms")], ids=" ".join)
def test_a_command_says_so_in_one_sentence_and_sends_nothing(on, wire, helper, argv):  # noqa: F811
    good(on, "pause")
    code, out, err = run(on, *argv)
    assert code == 1 and out == "" and err.strip() == f"Error (off): {DOOR.OFF}"
    code, out, _ = run(on, *argv, "--json")
    assert code == 1 and json.loads(out) == {"status": "error", "error": "off", "message": DOOR.OFF}
    assert wire.sent == [] and on.tool.state.last_check() is None


def test_a_command_with_another_sign_in_and_settings_of_its_own_is_off_too(on, wire, helper, tmp_path, monkeypatch):  # noqa: F811
    good(on, "pause")
    own = tmp_path / "mine.toml"
    own.write_text(f'state_dir = "{tmp_path / "mine"}"\n', encoding="utf-8")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "OTHERKEY")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "made-up")
    code, _, err = run(on, "check", "--settings", str(own))
    assert code == 1 and DOOR.OFF in err and wire.sent == []


def test_a_command_under_way_elsewhere_stops_at_its_next_call(on, wire, helper):  # noqa: F811
    """Another process has a door of its own, never shut: the mark stops it."""
    client = on.tool.aws.s3(REGION)
    client.list_buckets()
    PAUSED.mark(on.tool.s)
    wire.sent.clear()
    with pytest.raises(DOOR.OffForNow):
        client.list_buckets()
    assert wire.sent == [] and not DOOR.is_shut()


def test_doctor_does_not_ask_aws(on, wire, helper):  # noqa: F811
    good(on, "pause")
    parts = {p["id"]: p for p in json.loads(run(on, "doctor", "--json")[1])["parts"]}
    assert parts["sign-in"]["state"] == "not checked" and "S3 is off for now" in parts["sign-in"]["words"]
    assert wire.sent == []


def test_the_sign_in_helper_gives_no_keys(on, wire, helper):  # noqa: F811
    folder = ID.folder_of(on.tool.s)
    arns = ID.config_arns(folder)
    argv = ["credentials", "--folder", str(folder), "--region", arns["region"], "--trust-anchor-arn", arns["trust_anchor_arn"],
            "--profile-arn", arns["profile_arn"], "--role-arn", arns["role_arn"]]
    good(on, "pause")
    out, err = io.StringIO(), io.StringIO()
    assert ID.main(argv, out, err) == 1 and out.getvalue() == "" and DOOR.OFF in err.getvalue() and ID.OFF == DOOR.OFF
    assert wire.sent == []
    good(on, "resume")
    assert ID.main(argv, out, err) == 0


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs file rights that count")
def test_a_mark_that_cannot_be_read_is_off(on, wire, helper):  # noqa: F811
    good(on, "pause")
    folder = on.data / "state"
    mark = folder / PAUSED.MARK
    mark.write_bytes(b"\xff\x00")
    mark.chmod(0)
    assert PAUSED.is_off(on.tool.s)
    mark.unlink()
    mark.symlink_to(folder / "nowhere")
    assert PAUSED.is_off(on.tool.s)
    mark.unlink()
    assert not PAUSED.is_off(on.tool.s)
    folder.chmod(0)             # it cannot be told whether the mark is there
    try:
        assert PAUSED.is_off(on.tool.s)
        with pytest.raises(DOOR.OffForNow):
            on.tool.aws.s3(REGION).list_buckets()
    finally:
        folder.chmod(0o711)
    assert wire.sent == []


def test_a_mark_that_cannot_be_saved_changes_nothing(on, wire, helper, monkeypatch):  # noqa: F811
    held = on.tool.aws
    with monkeypatch.context() as m:
        m.setattr(PAUSED, "_to_disk", lambda path: (_ for _ in ()).throw(OSError(28, "No space left on device")))
        status, doc = call(on, "pause")
    assert (status, doc["error"]) == (500, ROUTES.NOT_OFF)
    assert good(on, "where")["state"] == "on" and on.tool.aws is held and not DOOR.is_shut() and plan(on)[0] == 200


def test_pause_and_resume_need_a_connection(on, wire, helper):  # noqa: F811
    good(on, "disconnect")
    for name in ("pause", "resume"):
        status, doc = call(on, name)
        assert (status, doc["error"]) == (409, ROUTES.NOTHING_ON)


# ------------------------------------------------------------ on again

def test_connect_again_asks_aws_once_and_the_old_access_stays_shut(on, wire, helper):  # noqa: F811
    old, made, before = on.tool.aws.s3(REGION), plan(on)[1], kept(on)
    good(on, "pause")
    wire.sent.clear()
    assert good(on, "resume") == {"state": "on"}
    assert wire.sent == ["CreateSession", "GetCallerIdentity"] and kept(on) == before
    assert good(on, "resume") == {"state": "on"} and len(wire.sent) == 2        # on already: AWS is not asked
    assert good(on, "where")["state"] == "on" and plan(on)[0] == 200 and apply(on, made)[0] == 200
    with pytest.raises(DOOR.OffForNow):
        old.list_buckets()


def test_connect_again_after_a_restart(on, wire, helper):  # noqa: F811
    good(on, "pause")
    restart(on)
    assert good(on, "resume") == {"state": "on"} and plan(on)[0] == 200


def test_refused_by_aws_is_gone_and_stays_off(on, wire, helper):  # noqa: F811
    good(on, "pause")
    helper.answer = (403, b'{"message": "no"}', "")
    status, doc = call(on, "resume")
    assert (status, doc["reason"], doc["error"]) == (409, "gone", AGAIN.REFUSED.format(stack="tidewater"))
    helper.answer, wire.refuse = (201, ANSWER, ""), "InvalidClientTokenId"
    assert call(on, "resume")[1]["reason"] == "gone"
    wire.refuse = ""
    assert good(on, "where")["state"] == "paused" and plan(on)[0] == 409
    assert good(on, "resume") == {"state": "on"}        # Try again, once the stack is right


@pytest.mark.parametrize("answer, words", [
    (OSError("no network"), AGAIN.NOT_REACHED), ((503, b"", ""), AGAIN.BUSY),
    ((403, b"{}", "Mon, 01 Jan 2001 00:00:00 GMT"), AGAIN.CLOCK)], ids=["network", "busy", "clock"])
def test_no_answer_from_aws_is_not_gone(on, wire, helper, answer, words):  # noqa: F811
    good(on, "pause")
    helper.answer = answer
    status, doc = call(on, "resume")
    assert (status, doc["error"]) == (503, words) and "reason" not in doc and good(on, "where")["state"] == "paused"


def test_another_role_or_account_is_not_taken(on, wire, helper, monkeypatch):  # noqa: F811
    good(on, "pause")
    monkeypatch.setattr(AGAIN, "_who", lambda keys, region: {"Arn": "arn:aws:sts::444455556666:assumed-role/tidewater-buckets/x"})
    assert call(on, "resume")[1]["reason"] == "gone" and good(on, "where")["state"] == "paused"


def test_a_mark_that_cannot_be_taken_away_stays_off(on, wire, helper, monkeypatch):  # noqa: F811
    good(on, "pause")
    with monkeypatch.context() as m:
        m.setattr(PAUSED, "clear", lambda settings: (_ for _ in ()).throw(PermissionError("no")))
        status, doc = call(on, "resume")
    assert (status, doc["error"]) == (500, ROUTES.NOT_ON) and plan(on)[0] == 409 and DOOR.is_shut()
    assert good(on, "resume") == {"state": "on"} and plan(on)[0] == 200


# ------------------------------------------------------------ disconnect and a new stack, from off

def test_disconnect_from_off_deletes_the_key_and_the_mark_without_aws(on, wire, helper):  # noqa: F811
    good(on, "pause")
    folder = ID.folder_of(on.settings())
    assert good(on, "disconnect")["was"]["stack"] == "tidewater"
    assert ID.config_arns(folder) is None and not PAUSED.is_off(on.tool.s) and wire.sent == []
    assert good(on, "where")["state"] == "left"
    connect(on)
    assert good(on, "where")["state"] == "on" and plan(on)[0] == 200


def test_a_disconnect_that_fails_from_off_leaves_it_off(on, wire, helper, monkeypatch):  # noqa: F811
    good(on, "pause")
    with monkeypatch.context() as m:
        m.setattr(ID, "remove", lambda folder: (_ for _ in ()).throw(PermissionError("no")))
        assert call(on, "disconnect")[0] == 500
    assert good(on, "where")["state"] == "paused" and wire.sent == []


def test_set_up_again_turns_it_on(on, wire, helper):  # noqa: F811
    good(on, "pause")
    good(on, "save", {"value": VALUE_TEXT})
    assert good(on, "where")["state"] == "on" and plan(on)[0] == 200


def test_no_answer_holds_the_key_or_a_code(on, wire, helper):  # noqa: F811
    good(on, "pause")
    helper.answer = (403, json.dumps({"message": f"arn:aws:iam::{ACCOUNT}:role/x"}).encode(), "")
    said = json.dumps([call(on, "resume")[1], good(on, "where")])
    assert "PRIVATE" not in said and "arn:" not in said and "PRIVATE" not in (on.data / "state" / PAUSED.MARK).read_text()
