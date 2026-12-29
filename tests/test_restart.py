"""tw-s3 serve restarted mid-apply or mid-reading: the next start finds
the half-done work, says what was made, what may have been and what never was, and repeats no write. Sample mode's
made-up account stands in for AWS; a kill is a real SIGKILL of another process, or a call that never returns with the
outcome never written; boto3 and the network fail the tests."""

from __future__ import annotations

import io
import itertools
import json
import multiprocessing
import os
import signal
import threading
import time
from datetime import datetime, timezone

import pytest

import tidewater_s3.cli as cli
from test_apply_safety import NOW, PERSON, SIMPLE, Faulty, account, aws, no_aws, note, notes, sample, S  # noqa: F401
from tidewater_s3 import alive as ALIVE
from tidewater_s3 import goback as GOBACK
from tidewater_s3 import undo as UNDO
from tidewater_s3.plan import Plan
from tidewater_s3.recipe import BucketRequest, PlanRefused, build_plan
from tidewater_s3.state import CUT_SHORT, READING_FILE, State, iso
from tidewater_s3.web import BucketsTool, SignedPerson
from tidewater_toolkit.serve import HttpError, NotFound, Person

T = NOW.timestamp()
fork_only = pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")


class Killed(BaseException):
    """The process is gone: nothing after this runs."""


@pytest.fixture
def tool(sample, aws):
    sample.state.clock = lambda: T
    return BucketsTool(sample.settings, aws, sample.state, clock=lambda: T)


@pytest.fixture
def kill(monkeypatch, aws):
    """kill(n, landed): the n-th write from now is the last thing the process does; landed: AWS made it."""
    def arm(n: int, landed: bool = False) -> None:
        aws.seen.clear()
        real_client = Faulty.client

        def client(self, service, region):
            real = real_client(self, service, region)

            class Dying:
                def __getattr__(self, name):
                    fn = getattr(real, name)

                    def call(*a, **k):
                        before = len(aws.writes())
                        if before == n - 1 and name.startswith(("put_", "create_", "delete_")):
                            if landed:
                                fn(*a, **k)
                            raise Killed
                        return fn(*a, **k)
                    return call if callable(fn) and not name.startswith("_") else fn
            return Dying()

        def gone(self, *a, **k):              # the dead process writes no outcome; the system drops its lock
            if self._held is not None:
                os.close(self._held.fd)
                self._held = None
            raise Killed
        monkeypatch.setattr(Faulty, "client", client)
        monkeypatch.setattr(Faulty, "s3", lambda self, region: self.client("s3", region))
        monkeypatch.setattr(UNDO.UndoNote, "finish", gone)

    yield arm


@pytest.fixture
def restart(monkeypatch, sample, aws):
    """A new process: the real code again, the same AWS and state folder."""
    real = (Faulty.client, Faulty.s3, UNDO.UndoNote.finish)

    def again() -> BucketsTool:
        monkeypatch.setattr(Faulty, "client", real[0])
        monkeypatch.setattr(Faulty, "s3", real[1])
        monkeypatch.setattr(UNDO.UndoNote, "finish", real[2])
        aws.seen.clear()
        ticks = itertools.count(T + 60)               # a second later each time it is asked
        return BucketsTool(sample.settings, aws, State(sample.state.folder, clock=lambda: next(ticks)),
                           clock=lambda: next(ticks))
    return again


def planned(tool, sensitivity: str = "confidential") -> dict:
    doc = tool.plan({"action": "change", "bucket": SIMPLE, "fields": {"sensitivity": sensitivity}}, PERSON)
    assert doc["plan"]["calls"], doc
    return doc


def send(tool, doc: dict):
    return tool.apply({"plan": doc["plan"], "confirm": doc["plan"]["bucket"]}, PERSON)


def new_bucket(tool, S, account) -> dict:
    plan = build_plan(BucketRequest("sales", "exports", "dev", "internal", 90), S, account, code="t3st")
    return tool._planned(plan)


def cut_items(tool) -> list[dict]:
    return [n for n in tool.needs(PERSON, "someone") if n["id"].startswith("cut:")]


# ------------------------------------------------------------ an apply cut short

@pytest.mark.parametrize("landed", [False, True])
def test_restart_mid_change_is_found_said_and_not_repeated(tool, kill, restart, aws, S, landed):
    doc = planned(tool)
    total = len(doc["plan"]["calls"])
    assert total >= 2
    kill(2, landed)
    with pytest.raises(Killed):
        send(tool, doc)
    [path] = notes(S)
    assert note(path)["status"] == "applying"

    tool = restart()
    [found] = tool.recover()
    assert aws.seen == []                                  # finding it asks AWS nothing
    kept = note(path)
    assert kept == found and kept["status"] == "stopped" and kept["interrupted"] is True
    assert [c["made"] for c in kept["calls"]] == ["yes", "unknown"] + ["no"] * (total - 2)
    assert f"1 of {total} calls made" in kept["message"] and "may or may not" in kept["message"]

    [item] = cut_items(tool)
    assert SIMPLE in item["title"] and f"1 of {total} steps was made" in item["why"]
    assert "Nothing is made again by itself" in item["why"] and "tw-s3 undo" in item["details"]
    status = tool.status()
    assert "A restart stopped 1 change partway" in status["line"] and status["tone"] != "ok"
    assert any(a.get("bucket") == SIMPLE and a["what"] == f"A restart stopped a change to {SIMPLE} part-way" for a in tool.state.activity())

    with pytest.raises(PlanRefused) as e:                  # the console sends the same plan again
        send(tool, doc)
    assert e.value.problems["plan"] == (
        "a restart stopped this plan part-way the last time, so part of it may already be done. Make the plan again, check it, "
        "then apply it. This time nothing was changed") and aws.writes() == []

    assert tool.recover() == []                            # found once, said once
    assert len([a for a in tool.state.activity() if "part-way" in a["what"]]) == 1


def test_planning_again_finishes_a_change_and_clears_the_item(tool, kill, restart):
    kill_at = planned(tool)
    kill(2)
    with pytest.raises(Killed):
        send(tool, kill_at)
    tool = restart()
    tool.recover()
    assert send(tool, planned(tool))["status"] == "done"
    assert cut_items(tool) == []


@pytest.mark.parametrize("n, landed", [(1, False), (1, True), (3, False), (3, True)])
def test_a_new_bucket_is_finished_without_being_made_twice(tool, kill, restart, aws, S, account, n, landed):
    doc = new_bucket(tool, S, account)
    kill(n, landed)
    with pytest.raises(Killed):
        send(tool, doc)
    tool = restart()
    tool.recover()
    [item] = cut_items(tool)
    again = tool.answer(item["id"], {"choice": "finish"}, PERSON)
    assert again["status"] == "plan" and again["plan"]["checksum"] == doc["plan"]["checksum"] and aws.writes() == []
    assert send(tool, again)["status"] == "done"
    there = n > 1 or landed
    assert aws.writes().count("create_bucket") == (0 if there else 1)
    assert cut_items(tool) == []


def test_all_made_but_not_read_back(tool, kill, restart, S, monkeypatch):
    doc = planned(tool)
    kill(99)
    with pytest.raises(Killed):        # killed as it writes the outcome
        send(tool, doc)
    tool = restart()
    [found] = tool.recover()
    assert {c["made"] for c in found["calls"]} == {"yes"} and "not read back" in found["message"]
    assert "were made, but the result was not read back" in cut_items(tool)[0]["why"]
    assert UNDO.MAYBE_MORE not in cut_items(tool)[0]["why"] + found["message"]      # nothing left to be in doubt


def test_undo_works_straight_after_the_restart(tool, kill, restart, sample, aws, S, account):  # noqa: F811
    plan = build_plan(BucketRequest("sales", "exports", "dev", "internal", 90), S, account, code="t3st")
    kill(3)
    with pytest.raises(Killed):
        send(tool, tool._planned(plan))
    tool = restart()
    tool.recover()
    [path] = notes(S)
    # The note has this computer's time, the made-up account its own day: S3 lists the bucket as made while the apply ran.
    sample.aws.world.buckets[plan.bucket]["created"] = datetime.now(timezone.utc)
    doc, done = GOBACK.read_note(path.name, S.state_dir)
    back = GOBACK.plan_undo(aws, account, S, doc, done, clock=lambda: T + 60)
    assert back.action == "delete" and back.bucket == plan.bucket


def test_item_answers(tool, kill, restart):
    doc = planned(tool)
    kill(2)
    with pytest.raises(Killed):
        send(tool, doc)
    tool = restart()
    tool.recover()
    [item] = cut_items(tool)
    for bad in ({"choice": "finish"}, {"choice": "x"}, {}, {"own_words": "ok"}):      # finish: a new bucket's only
        with pytest.raises(PlanRefused):
            tool.answer(item["id"], bad, PERSON)
    with pytest.raises(HttpError) as e:
        tool.answer(item["id"], {"choice": "dealt"}, SignedPerson("visitor", "", ("viewer",), "viewer"))
    assert e.value.status == 403
    assert tool.answer(item["id"], {"choice": "later"}, PERSON)["status"] == "snoozed" and cut_items(tool) == []
    assert tool.answer(item["id"], {"choice": "dealt"}, PERSON)["status"] == "done"
    assert "A restart stopped" not in tool.status()["line"]
    with pytest.raises(NotFound):
        tool.answer(item["id"], {"choice": "dealt"}, PERSON)


# ------------------------------------------------------------ still running, or not ours to judge

def a_note(folder, S, account, clock=lambda: T) -> UNDO.UndoNote:
    plan = build_plan(BucketRequest("sales", "exports", "dev", "internal", 90), S, account, code="t3st")
    n = UNDO.UndoNote(folder, plan, clock=clock)
    n.start()
    return n


def test_an_apply_still_running_is_left_alone_and_not_started_twice(tool, S, account, aws):
    doc = new_bucket(tool, S, account)
    running = UNDO.UndoNote(UNDO.folder_for(S.state_dir), Plan.from_dict(doc["plan"]), clock=lambda: T)
    running.start()
    assert tool.recover() == [] and note(running.path)["status"] == "applying"
    with pytest.raises(PlanRefused) as e:
        send(tool, doc)
    assert "being applied right now" in e.value.problems["plan"] and aws.writes() == []
    running.finish("failed", "x", [{"operation": "CreateBucket", "ok": True}])
    assert list(running.folder.glob(".*.running")) == []


def test_a_note_with_no_lock_goes_by_age(tmp_path, S, account):
    n = a_note(tmp_path, S, account)
    n._let_go()
    assert UNDO.settle(tmp_path, lambda: n.path.stat().st_mtime + 60) == []
    assert len(UNDO.settle(tmp_path, lambda: n.path.stat().st_mtime + UNDO.RUNNING_SECONDS + 1)) == 1


def test_after_a_refused_call_nothing_else_is_in_doubt(tmp_path, S, account):
    n = a_note(tmp_path, S, account)
    n.call({"operation": n.plan.calls[0].operation, "ok": False, "error": "AccessDenied"})
    os.close(n._held.fd)
    [doc] = UNDO.settle(tmp_path, lambda: T)
    assert {c["made"] for c in doc["calls"]} == {"failed", "no"} and doc["undo"] == [UNDO.NOTHING]
    assert not UNDO.maybe_more(doc) and "the rest never made" in doc["message"] and UNDO.MAYBE_MORE not in doc["message"]
    assert UNDO.cut_short(tmp_path) == {}


def test_empty_damaged_and_leftover_files(tmp_path):
    (tmp_path / "empty.json").touch()
    (tmp_path / ".empty.running").touch()
    (tmp_path / "bad.json").write_text("{")
    (tmp_path / ".gone.running").touch()
    assert UNDO.settle(tmp_path) == []
    assert sorted(p.name for p in tmp_path.iterdir()) == ["bad.json"]


def _apply_and_wait(folder: str, plan: dict, ready) -> None:
    n = UNDO.UndoNote(folder, Plan.from_dict(plan))
    n.start()
    n.call({"operation": n.plan.calls[0].operation, "ok": True})
    ready.set()
    time.sleep(60)


@fork_only
def test_a_process_really_killed(tmp_path, S, account):
    plan = build_plan(BucketRequest("sales", "exports", "dev", "internal", 90), S, account, code="t3st")
    ctx = multiprocessing.get_context("fork")
    ready = ctx.Event()
    p = ctx.Process(target=_apply_and_wait, args=(str(tmp_path), plan.to_dict(), ready))
    p.start()
    try:
        assert ready.wait(20)
        assert UNDO.settle(tmp_path) == [] and UNDO.under_way(tmp_path, plan.checksum)
    finally:
        os.kill(p.pid, signal.SIGKILL)
        p.join(20)
    assert not UNDO.under_way(tmp_path, plan.checksum)
    [doc] = UNDO.settle(tmp_path)
    assert [c["made"] for c in doc["calls"]][:3] == ["yes", "unknown", "no"]
    assert list(tmp_path.glob(".*.running")) == []


# ------------------------------------------------------------ a reading of the storage numbers cut short

def cut_reading(state) -> None:
    held = ALIVE.hold(state.folder / READING_FILE)
    os.close(held.fd)                  # its process is gone; the file stays


def test_a_reading_cut_short_is_said_and_made_again(tool, sample):
    kept = sample.state.stats()
    cut_reading(sample.state)
    tool.recover()
    assert not (sample.state.folder / READING_FILE).exists()
    assert sample.state.stats() == kept and sample.state.stats_problem() == CUT_SHORT
    assert "stopped while it was reading" in tool._stats_problem() and "refused" not in tool._stats_problem()
    assert "reading again" in json.dumps(tool.page("overview", {}, PERSON))
    buckets = [{"bucket": b["bucket"], "region": b["region"]} for b in sample.state.last_check()["result"]["buckets"]]
    assert tool._refresh_stats(buckets, sample.state.metrics_on())
    assert sample.state.stats_problem() is None
    assert not (sample.state.folder / READING_FILE).exists()


def test_a_whole_reading_since_then_clears_it(tool, sample):
    cut_reading(sample.state)
    sample.state._write("stats.json", {**sample.state.stats(), "at": iso(time.time() + 60)})
    tool.recover()
    assert sample.state.stats_problem() is None


def test_a_reading_under_way_is_left_alone(tool, sample):
    held = ALIVE.hold(sample.state.folder / READING_FILE)
    tool.recover()
    assert sample.state.stats_problem() is None and (sample.state.folder / READING_FILE).exists()
    held.release()


def test_at_once_looks_before_the_first_wait(tool, monkeypatch):
    looked, stop = threading.Event(), threading.Event()
    monkeypatch.setattr(tool, "_stats", looked.set)
    tool.keep_stats_fresh(stop, every_seconds=600, at_once=True)
    assert looked.wait(10)
    stop.set()


def test_old_temp_files_go_and_young_ones_stay(sample):
    old, young = sample.state.folder / ".stats.json.a.tmp", sample.state.folder / ".stats.json.b.tmp"
    for p in (old, young):
        p.write_text("{")
    os.utime(old, (time.time() - 7200,) * 2)
    sample.state.tidy()
    assert not old.exists() and young.exists()


# ------------------------------------------------------------ tw-s3 serve

def test_serve_says_what_it_found_before_the_first_request(sample, S, account, monkeypatch):
    n = a_note(UNDO.folder_for(S.state_dir), S, account)
    n.call({"operation": "CreateBucket", "ok": True})
    os.close(n._held.fd)
    cut_reading(sample.state)
    seen = {}
    monkeypatch.setattr(BucketsTool, "keep_stats_fresh", lambda self, stop, **k: seen.update(k))
    monkeypatch.setattr(cli, "run_server", lambda server: (seen.update(status=note(n.path)["status"]), server.server_close()))
    out, err = io.StringIO(), io.StringIO()
    assert cli.main(["serve", "--open", "--port", "0", "--json"], aws=sample.aws, out=out, err=err) == 0
    assert json.loads(out.getvalue())["status"] == "serving"
    assert "Cut short earlier: create on" in err.getvalue() and "Nothing is made again" in err.getvalue()
    assert seen == {"at_once": True, "status": "stopped"}
