"""What the install walk of 2026-12-24 found: the empty Access card, one count for what needs a look, a
deleted role noticed in the background, and a running change that finishes before the service stops. Offline."""
from __future__ import annotations

import http.client
import json
import os
import signal
import threading
import time
from types import SimpleNamespace

import pytest
from test_sign_gone import ME, an_hour_passes, ask, aws, pc, pytestmark, says_gone, says_well  # noqa: F401
from tidewater_s3 import access_card as CARD
from tidewater_s3 import cli
from tidewater_s3 import stopping as STOPPING
from tidewater_s3.web import make_server
from tidewater_toolkit import schedule


def test_an_empty_access_card_is_true_before_the_first_and_after_the_last():
    assert CARD.EMPTY == CARD.NOBODY == "No one is on this list right now."


# ------------------------------------------------------------ one count

def test_a_health_check_that_needs_a_look_is_said_and_waits_for_nobody(pc, monkeypatch):  # noqa: F811
    monkeypatch.setattr(type(pc.state), "outside_partial", lambda self: True)
    page = ask(pc, "GET", "/v1/pages/overview")[1]
    bad = [c for c in page["checks"] if c["tone"] in ("attention", "broken")]
    assert [c["label"] for c in bad] == ["Outside changes"] and pc.needs(ME, ME.id) == []
    assert page["head"]["needs"] == page["asks"]["count"] == 0
    assert page["asks"]["line"] == "1 thing needs a look: see Health checks." and page["asks"]["tone"] == "attention"
    assert ask(pc, "GET", "/v1/pages/buckets")[1]["head"]["needs"] == 0


# ------------------------------------------------------------ a deleted role

def background(pc, looks: int) -> None:  # noqa: F811
    """The service's own timer, that many looks of it."""
    stop, seen, inner = threading.Event(), [], pc.look_at_connection

    def look():
        inner()
        seen.append(1)
        if len(seen) >= looks:
            stop.set()
    pc.look_at_connection = look
    thread = pc.keep_stats_fresh(stop, every_seconds=0.01)
    thread.join(20)
    del pc.look_at_connection
    assert not thread.is_alive()


def test_the_background_look_notices_a_deleted_role_and_marks_the_pages_old(pc, aws):  # noqa: F811
    pc.nightly = SimpleNamespace(ready=lambda: True, waiting=lambda: None)
    background(pc, 1)
    says_well(pc)
    aws.stack = False
    an_hour_passes(pc)
    says_well(pc)                   # opening pages asked AWS nothing
    background(pc, 1)
    says_gone(pc)
    asked = list(aws.asked)
    for page in ("overview", "buckets", "regions"):
        fresh = ask(pc, "GET", f"/v1/pages/{page}")[1]["head"]["fresh"]
        assert fresh["text"].startswith("Old: from ") and fresh["tone"] == "attention"
    assert aws.asked == asked and set(asked) == {"GetCallerIdentity"}
    aws.stack = True                # back again: the next look clears it
    background(pc, 1)
    says_well(pc)


def test_no_look_without_the_packaged_service_or_before_it_is_connected(pc, aws):  # noqa: F811
    pc.look_at_connection()
    pc.nightly = SimpleNamespace(ready=lambda: False, waiting=lambda: None)
    pc.look_at_connection()
    assert aws.asked == []


# ------------------------------------------------------------ stopping

class Slow:
    """A tool whose apply takes as long as the test says."""
    def __init__(self) -> None:
        self.begun, self.go_on, self.done = threading.Event(), threading.Event(), []

    def apply(self, body, person):
        self.begun.set()
        self.go_on.wait(20)
        self.done.append(body)
        return {"status": "done"}

    def status(self):
        return {"tone": "ok"}


def call(port, method, path, body=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    c.request(method, path, body=json.dumps(body) if body is not None else None, headers={"Content-Type": "application/json"})
    r = c.getresponse()
    return r.status, json.loads(r.read())


@pytest.fixture
def slow():
    from tidewater_s3.web import S3Service
    tool = Slow()
    server = make_server(S3Service(tool, open=True, tool_id="buckets"), "127.0.0.1", 0)
    yield tool, server, server.server_address[1]
    tool.go_on.set()


@pytest.mark.skipif(os.name == "nt", reason="no stop signal from another thread there")
def test_a_running_change_finishes_and_a_new_one_is_refused(slow):
    tool, server, port = slow
    said, before = {}, signal.getsignal(signal.SIGTERM)

    def person():
        first = threading.Thread(target=lambda: said.update(first=call(port, "POST", "/v1/apply", {"n": 1})))
        first.start()
        assert tool.begun.wait(20)
        os.kill(os.getpid(), signal.SIGTERM)
        until = time.monotonic() + 20
        while not server.changes.stopping and time.monotonic() < until:
            time.sleep(0.01)
        said["second"] = call(port, "POST", "/v1/apply", {"n": 2})
        said["page"] = call(port, "GET", "/v1/status")
        tool.go_on.set()
        first.join(20)
    helper = threading.Thread(target=person)
    helper.start()
    cli.run_server(server)
    helper.join(20)
    assert said["first"] == (200, {"status": "done"}) and tool.done == [{"n": 1}]
    assert said["second"][0] == 503 and "S3 is stopping, so nothing was changed" in said["second"][1]["message"] and said["page"][0] == 200
    assert signal.getsignal(signal.SIGTERM) is before


@pytest.mark.skipif(os.name == "nt", reason="no stop signal from another thread there")
def test_a_change_that_takes_too_long_does_not_hold_the_stop(slow, monkeypatch, capsys):
    tool, server, port = slow
    monkeypatch.setattr(STOPPING, "LIMIT", 0.2)

    def person():
        def left():
            try:
                call(port, "POST", "/v1/apply", {"n": 1})
            except (OSError, http.client.HTTPException):
                pass
        threading.Thread(target=left, daemon=True).start()
        assert tool.begun.wait(20)
        os.kill(os.getpid(), signal.SIGTERM)
    threading.Thread(target=person).start()
    cli.run_server(server)
    assert tool.done == [] and "The next start says what was made" in capsys.readouterr().out


def test_systemd_waits_longer_than_the_service_does():
    assert STOPPING.LIMIT < 90 < STOPPING.UNIT_SECONDS          # 90: systemd's own, for a unit without the lines
    from tidewater_toolkit import deb as kit_deb
    packaged = (kit_deb.TEMPLATES / "service").read_text(encoding="utf-8")
    for text in (packaged, *schedule.service_unit("x-serve", ["tw-s3", "serve"], "x").values()):
        unit = STOPPING.unit(text)
        service = unit.split("[Service]")[1].split("[Install]")[0]
        assert f"\nTimeoutStopSec={STOPPING.UNIT_SECONDS}\n" in service and "\nKillMode=mixed\n" in service
        with pytest.raises(ValueError):
            STOPPING.unit(unit)
