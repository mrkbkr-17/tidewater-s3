"""Large pages one after the other (in_turn.py), and the service's own memory limit. Offline, made-up files."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from tidewater_s3 import in_turn as TURN
from tidewater_s3 import web
from tidewater_s3.history import HISTORY_FILE
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings
from tidewater_toolkit import deb


@pytest.fixture
def large(tmp_path):
    (tmp_path / HISTORY_FILE).write_bytes(b" " * TURN.LARGE_BYTES)
    return tmp_path


def _other(folder: Path) -> tuple[threading.Thread, threading.Event]:
    """Another request that begins a large page: its thread, and whether it got as far as reading."""
    reads = threading.Event()

    def work() -> None:
        with TURN.asked():
            TURN.take(folder)
            reads.set()
    t = threading.Thread(target=work, daemon=True)
    t.start()
    return t, reads


def test_a_large_page_waits_for_the_one_before_it(large):
    with TURN.asked():
        TURN.take(large)
        TURN.take(large)                    # a page made of parts that each ask: one turn, not two
        t, reads = _other(large)
        assert not reads.wait(0.2)
    assert reads.wait(10)                   # the first request ended
    t.join(10)
    assert not TURN._TURN.locked()


def test_the_turn_ends_with_a_request_that_fails(large):
    with pytest.raises(RuntimeError), TURN.asked():
        TURN.take(large)
        raise RuntimeError
    assert not TURN._TURN.locked()


def test_a_page_is_slow_at_worst_never_stuck(large, monkeypatch):
    monkeypatch.setattr(TURN, "WAIT_SECONDS", 0.05)
    with TURN.asked():
        TURN.take(large)
        t, reads = _other(large)
        assert reads.wait(10)
        t.join(10)
        assert TURN._TURN.locked()          # the one that went ahead did not give away this one's turn


def test_small_accounts_and_the_command_line_never_wait(large, tmp_path_factory):
    with TURN.asked():
        TURN.take(tmp_path_factory.mktemp("small"))
        assert not TURN._TURN.locked()
    TURN.take(large)                        # outside a request: nothing would end the turn
    assert not TURN._TURN.locked()


def test_every_page_over_all_buckets_takes_its_turn_and_gives_it_back(tmp_path, monkeypatch):
    monkeypatch.setattr(TURN, "LARGE_BYTES", 1)
    sample = Sample(Settings(token_file=str(tmp_path / "console.token")), folder=tmp_path / "state")
    tool = web.BucketsTool(sample.settings, sample.aws, sample.state)
    service = web.S3Service(tool, open=True, tool_id=tool.s.plugin_id, openapi_doc={})
    had = []
    real = web.S3Service._route_one

    def look(self, *a):
        try:
            return real(self, *a)
        finally:
            had.append(TURN._TURN.locked())
    monkeypatch.setattr(web.S3Service, "_route_one", look)
    for path, waits in (("pages/overview", True), ("pages/overview/charts", True), ("pages/buckets", True), ("pages/regions", True),
                        ("pages/tables", True), ("unused", True), ("tags", True), ("status", False), ("needs", False)):
        had.clear()
        assert service.handle("GET", "/v1/" + path)[0] == 200, path
        assert had == [waits], path
        assert not TURN._TURN.locked(), path


def test_the_package_gives_s3_its_own_memory_limit():
    tool = deb.load(Path(__file__).resolve().parents[1])
    assert tool.memory_limit == {"high": "1512M", "max": "1536M"}
    lines = deb.render("service", deb.values(tool)).splitlines()
    assert "MemoryHigh=1512M" in lines and "MemoryMax=1536M" in lines


def test_a_page_of_many_parts_waits_once_not_for_each_part(large, monkeypatch):
    waits = []

    class Taken:
        def acquire(self, timeout):
            waits.append(timeout)
            return False
    monkeypatch.setattr(TURN, "_TURN", Taken())
    for _ in range(2):
        with TURN.asked():
            TURN.take(large)
            TURN.take(large)
    assert len(waits) == 2          # once for each request
