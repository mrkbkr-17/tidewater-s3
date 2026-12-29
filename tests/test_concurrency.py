"""Two applies at once, or a page opened during an apply: the state, undo and cache files stay whole and keep every
writer's change. Writers in threads and in separate processes share one
state folder; the made-up account of sample mode stands in for AWS; boto3 and the network fail the tests."""

from __future__ import annotations

import json
import multiprocessing
import os
import shutil
import socket
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

import tidewater_s3.cli as cli
from tidewater_s3 import console_settings as CS
from tidewater_s3 import history as HISTORY
from tidewater_s3 import undo as UNDO
from tidewater_s3.history import History
from tidewater_s3.plan import Plan
from tidewater_s3.sample import Sample, SampleAws
from tidewater_s3.settings import Settings, read_console_file, write_console_file
from tidewater_s3.state import ACTIVITY_FILE, CHECK_FILE, LENS_FILE, State
from tidewater_s3.web import BucketsTool
from tidewater_toolkit.serve import Person

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
PERSON = Person("someone", "admin")
CTX = multiprocessing.get_context("fork" if hasattr(os, "fork") else "spawn")


def _day(n: int) -> str:
    return f"2026-11-{n:02d}"


# ------------------------------------------------------------ helpers run in other processes (module level)

def _add_activity(folder: str, tag: str, n: int, start) -> None:
    start.wait(10)
    s = State(folder)
    for i in range(n):
        s.add_activity(f"{tag} {i}")


def _merge_history(folder: str, bucket: str, n: int, start) -> None:
    start.wait(10)
    h = History(folder)
    for i in range(1, n + 1):
        h.merge({bucket: {_day(i): [float(i), i, 0.01]}}, today=_day(n))


def _hold_lock(folder: str, held, release) -> None:
    with State(folder).locked():
        held.set()
        release.wait(10)


def _rewrite_check(folder: str, n: int, start) -> None:
    start.wait(10)
    s = State(folder)
    for i in range(n):
        s.save_check({"managed": i + 1, "buckets": [{"bucket": f"b{j}", "status": "ok"} for j in range(i % 40 + 1)]})


def _undo_notes(folder: str, plan_doc: dict, at: float, n: int, start, out) -> None:
    start.wait(10)
    plan = Plan.from_dict(plan_doc)
    for _ in range(n):
        note = UNDO.UndoNote(folder, plan, clock=lambda: at)
        note.start()
        note.call({"operation": plan.calls[0].operation, "ok": True})
        out.put(note.finish("done", "ok"))


def _run_all(target, argses) -> None:
    start = CTX.Event()
    procs = [CTX.Process(target=target, args=(*a, start)) for a in argses]
    for p in procs:
        p.start()
    start.set()
    for p in procs:
        p.join(60)
        assert p.exitcode == 0, f"a writer process failed ({p.exitcode})"


# ------------------------------------------------------------ state files: the lock across processes and threads

def test_two_processes_adding_activity_keep_every_record(tmp_path):
    _run_all(_add_activity, [(str(tmp_path), "first", 20), (str(tmp_path), "second", 20)])
    what = [a["what"] for a in State(tmp_path).local_activity()]
    assert sorted(what) == sorted([f"first {i}" for i in range(20)] + [f"second {i}" for i in range(20)])
    assert [w for w in what if w.startswith("first")] == [f"first {i}" for i in range(20)]     # each in its order


def test_threads_adding_activity_keep_every_record(tmp_path):
    s = State(tmp_path)
    threads = [threading.Thread(target=lambda t=t: [s.add_activity(f"t{t} {i}") for i in range(10)]) for t in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(s.local_activity()) == 40


def test_a_writer_in_another_process_waits_for_the_lock(tmp_path):
    held, release = CTX.Event(), CTX.Event()
    p = CTX.Process(target=_hold_lock, args=(str(tmp_path), held, release))
    p.start()
    try:
        assert held.wait(10)
        done = threading.Event()
        t = threading.Thread(target=lambda: (State(tmp_path).add_activity("waited"), done.set()))
        t.start()
        assert not done.wait(0.3)          # blocked while the other process holds the folder
        assert State(tmp_path).local_activity() == []
    finally:
        release.set()
        p.join(10)
    t.join(10)
    assert done.is_set() and [a["what"] for a in State(tmp_path).local_activity()] == ["waited"]


def test_a_reader_never_sees_a_half_written_check(tmp_path):
    s = State(tmp_path)
    s.save_check({"managed": 1, "buckets": [{"bucket": "b0", "status": "ok"}]})
    start = CTX.Event()
    p = CTX.Process(target=_rewrite_check, args=(str(tmp_path), 150, start))
    p.start()
    start.set()
    reads = 0
    while p.is_alive() or reads < 50:
        doc = json.loads((tmp_path / CHECK_FILE).read_text(encoding="utf-8"))    # raises on a partial file
        assert isinstance(doc["result"]["buckets"], list)
        assert s.last_check() is not None
        reads += 1
    p.join(30)
    assert p.exitcode == 0
    assert not list(tmp_path.glob(".*.tmp"))                     # no temp file left behind


def test_lens_on_is_not_put_back_by_a_report_saved_at_the_same_time(tmp_path, monkeypatch):
    s = State(tmp_path)
    s.set_lens(False)
    real = State.lens
    inside = threading.Event()

    def slow_lens(self):
        doc = real(self)
        if threading.current_thread().name == "report":
            inside.set()
            time.sleep(0.2)                # the report has read the file, not yet written it back
        return doc
    monkeypatch.setattr(State, "lens", slow_lens)
    t = threading.Thread(target=lambda: s.save_lens_report({"total_gb": 1.0}), name="report")
    t.start()
    assert inside.wait(5)
    s.set_lens(True)                       # waits for the report, then turns it on
    t.join(5)
    doc = json.loads((tmp_path / LENS_FILE).read_text(encoding="utf-8"))
    assert doc["on"] is True


def test_stats_and_their_problem_are_saved_together(tmp_path):
    s = State(tmp_path)
    errors: list[BaseException] = []

    def good():
        try:
            for _ in range(30):
                s.save_stats({"per_bucket": {}})
        except BaseException as e:       # noqa: BLE001
            errors.append(e)

    def bad():
        try:
            for _ in range(30):
                s.save_stats_problem("Throttling")
        except BaseException as e:       # noqa: BLE001
            errors.append(e)
    ts = [threading.Thread(target=good), threading.Thread(target=bad)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errors
    s.save_stats({"per_bucket": {}})
    assert s.stats_problem() is None and s.stats() is not None


# ------------------------------------------------------------ the daily history

def test_two_processes_merging_history_keep_both_buckets_days(tmp_path):
    _run_all(_merge_history, [(str(tmp_path), "alpha-made-up", 15), (str(tmp_path), "beta-made-up", 15)])
    doc = History(tmp_path).read()
    assert sorted(doc["buckets"]) == ["alpha-made-up", "beta-made-up"]
    for b in doc["buckets"].values():
        assert sorted(b["days"]) == [_day(i) for i in range(1, 16)]


def test_history_merges_in_two_threads_do_not_lose_a_bucket(tmp_path, monkeypatch):
    real = History.read
    both_read = threading.Barrier(2, timeout=0.5)

    def read(self):
        doc = real(self)
        try:
            both_read.wait()               # without the lock both would read the empty file, then each write
        except threading.BrokenBarrierError:
            pass                           # with it, the second waits here alone: the barrier times out
        return doc
    monkeypatch.setattr(History, "read", read)
    h = History(tmp_path)
    ts = [threading.Thread(target=h.merge, args=({b: {_day(1): [1.0, 1, 0.01]}},)) for b in ("one", "two")]
    for t in ts:
        t.start()
    for t in ts:
        t.join(10)
    monkeypatch.setattr(History, "read", real)
    assert sorted(History(tmp_path).read()["buckets"]) == ["one", "two"]


# ------------------------------------------------------------ undo notes

@pytest.fixture
def no_aws(monkeypatch):
    import boto3

    def refused(*a, **k):
        raise AssertionError("reached for AWS or the network")
    monkeypatch.setattr(boto3, "Session", refused)
    monkeypatch.setattr(boto3, "client", refused)
    monkeypatch.setattr(socket.socket, "connect", refused)
    monkeypatch.setattr(socket, "create_connection", refused)


@pytest.fixture
def sample(no_aws, tmp_path, monkeypatch):
    sm = Sample(Settings(token_file=str(tmp_path / "console.token"), tag_rules_file=str(tmp_path / "tags.toml"),
                         state_dir=str(tmp_path / "state")),
                now=lambda: NOW, folder=tmp_path / "state")
    monkeypatch.setattr(cli.LAST_GOOD, "load", lambda path=None, **k: (sm.settings, "", []))
    shutil.rmtree(UNDO.folder_for(sm.settings.state_dir), ignore_errors=True)
    yield sm
    sm.close()


@pytest.fixture
def tool(sample):
    return BucketsTool(sample.settings, SampleAws(sample.aws.world, sample.aws.members), sample.state,
                       clock=lambda: NOW.timestamp())


def _plan(tool, bucket: str, description: str) -> dict:
    doc = tool.plan({"action": "change", "bucket": bucket, "fields": {"description": description}}, PERSON)
    assert doc["status"] == "planned", doc
    return doc["plan"]


def _two_buckets(sample) -> list[str]:
    """Two made-up buckets a description change can be planned for (not emptying, not Express)."""
    probe = BucketsTool(sample.settings, SampleAws(sample.aws.world, sample.aws.members),
                        State(sample.state.folder / "probe"), clock=lambda: NOW.timestamp())
    names = []
    for b in (sample.state.last_check() or {})["result"]["buckets"]:
        if b.get("status") != "ok" or b["bucket"].endswith("--x-s3"):
            continue
        try:
            if probe.plan({"action": "change", "bucket": b["bucket"],
                           "fields": {"description": "probe"}}, PERSON)["status"] == "planned":
                names.append(b["bucket"])
        except Exception:     # noqa: BLE001 - a bucket this change cannot be planned for
            continue
        if len(names) == 2:
            return names
    raise AssertionError("the sample has no two buckets to change")


def test_two_notes_of_one_plan_in_one_millisecond_each_keep_their_own(tmp_path, sample, tool):
    plan = Plan.from_dict(_plan(tool, _two_buckets(sample)[0], "Made-up scratch"))
    a = UNDO.UndoNote(tmp_path, plan, clock=lambda: 1_000.0)
    b = UNDO.UndoNote(tmp_path, plan, clock=lambda: 1_000.0)
    assert a.path == b.path                          # both picked the same free name before either wrote
    a.start()
    b.start()
    assert a.path != b.path and a.path.exists() and b.path.exists()
    a.call({"operation": plan.calls[0].operation, "ok": True})
    b.call({"operation": plan.calls[0].operation, "ok": False, "error": "AccessDenied"})
    assert json.loads(a.path.read_text())["calls"][0]["made"] == "yes"
    assert json.loads(b.path.read_text())["calls"][0]["made"] == "failed"


def test_notes_from_two_processes_at_the_same_moment_are_all_kept(tmp_path, sample, tool):
    plan = _plan(tool, _two_buckets(sample)[0], "Made-up scratch")
    out = CTX.Queue()
    start = CTX.Event()
    procs = [CTX.Process(target=_undo_notes, args=(str(tmp_path), plan, 2_000.0, 10, start, out)) for _ in range(2)]
    for p in procs:
        p.start()
    start.set()
    paths = [out.get(timeout=30) for _ in range(20)]
    for p in procs:
        p.join(30)
        assert p.exitcode == 0
    assert len(set(paths)) == 20
    for path in paths:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
        assert doc["status"] == "done" and doc["calls"][0]["made"] == "yes"
    assert not list(tmp_path.glob(".undo-*.tmp"))


def test_two_applies_pruning_at_once_keep_their_own_notes(tmp_path, sample, tool, monkeypatch):
    monkeypatch.setattr(UNDO, "KEEP", 5)
    for i in range(30):
        (tmp_path / f"2000{i:02d}-old.json").write_text("{}")
    plan = Plan.from_dict(_plan(tool, _two_buckets(sample)[0], "Made-up scratch"))
    notes = [UNDO.UndoNote(tmp_path, plan, clock=lambda: 3_000_000_000.0) for _ in range(2)]
    for n in notes:
        n.start()
        n.call({"operation": plan.calls[0].operation, "ok": True})
    real_unlink = Path.unlink

    def unlink(self, *a, **k):          # the other apply pruned it first
        if self.name.startswith("200000"):
            raise FileNotFoundError(self)
        return real_unlink(self, *a, **k)
    monkeypatch.setattr(Path, "unlink", unlink)
    ts = [threading.Thread(target=n.finish, args=("done", "ok")) for n in notes]
    for t in ts:
        t.start()
    for t in ts:
        t.join(10)
    assert all(n.path.exists() for n in notes)
    assert len(list(tmp_path.glob("*.json"))) <= 6        # the rest pruned, one held back by the stand-in


# ------------------------------------------------------------ the console's settings file

def test_console_file_written_from_two_threads_is_always_one_whole_file(tmp_path):
    errors: list[BaseException] = []

    def writer(n: int) -> None:
        try:
            for i in range(40):
                write_console_file(str(tmp_path), {"monthly_budget_dollars": n * 1000 + i})
        except BaseException as e:   # noqa: BLE001
            errors.append(e)
    ts = [threading.Thread(target=writer, args=(n,)) for n in (1, 2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errors
    assert read_console_file(str(tmp_path))["monthly_budget_dollars"] in {1039, 2039}
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]


def test_settings_save_and_answer_hold_the_state_folder_lock(tmp_path, monkeypatch):
    s = State(tmp_path)
    seen: list[bool] = []

    def probe(*a, **k):
        got = []
        t = threading.Thread(target=lambda: got.append(_try_lock(tmp_path)))
        t.start()
        t.join(5)
        seen.append(got == [False])
        return Settings(), "Saved."
    monkeypatch.setattr(CS, "_save", probe)
    monkeypatch.setattr(CS, "_answer", probe)
    CS.save(Settings(), s, {}, PERSON)
    CS.answer(Settings(), s, "setting:x", {})
    assert seen == [True, True]


def _try_lock(folder: Path) -> bool:
    """Whether another holder could take the folder's lock now (a separate open file, as another process would)."""
    import fcntl
    fd = os.open(folder / ".lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False
    finally:
        os.close(fd)


# ------------------------------------------------------------ the service: two applies, and pages during one

def test_two_applies_at_once_keep_both_records(sample, tool):
    first, second = _two_buckets(sample)
    plans = {first: _plan(tool, first, "Made-up one"), second: _plan(tool, second, "Made-up two")}
    results: dict[str, dict] = {}
    errors: list[BaseException] = []
    gate = threading.Barrier(2)

    def go(bucket: str) -> None:
        try:
            gate.wait(5)
            results[bucket] = tool.apply({"plan": plans[bucket]}, PERSON)
        except BaseException as e:   # noqa: BLE001
            errors.append(e)
    ts = [threading.Thread(target=go, args=(b,)) for b in plans]
    for t in ts:
        t.start()
    for t in ts:
        t.join(30)
    assert not errors and {r["status"] for r in results.values()} == {"done"}
    notes = {r["result"]["undo_file"] for r in results.values()}
    # The service names each note inside the state folder (undo/...json).
    assert len(notes) == 2 and all((sample.state.folder / n).exists() for n in notes)
    acts = [a for a in sample.state.local_activity() if a.get("kind") == "change" and a.get("bucket") in plans]
    assert sorted(a["bucket"] for a in acts[-2:]) == sorted(plans)
    entries = {b: sample.state.entry(b) for b in plans}
    assert entries[first]["description"] == "Made-up one" and entries[second]["description"] == "Made-up two"


def test_pages_opened_during_an_apply_answer_and_every_state_file_reads_whole(sample, tool):
    bucket = _two_buckets(sample)[0]
    plan = _plan(tool, bucket, "Made-up scratch")
    pages: list[dict] = []
    problems: list[str] = []
    folder = Path(sample.state.folder)

    def look() -> None:
        for key in ("overview", "buckets"):
            pages.append(tool.page(key, {}, PERSON))
        for p in folder.rglob("*.json"):
            try:
                json.loads(p.read_text(encoding="utf-8"))
            except ValueError as e:
                problems.append(f"{p.name}: {e}")

    class Watching(SampleAws):
        def client(self, service, region):
            real = super().client(service, region)

            class W:
                def __getattr__(self, name):
                    fn = getattr(real, name)
                    if callable(fn) and name.startswith(("put_", "delete_")):
                        def call(*a, **k):
                            t = threading.Thread(target=look)      # another request, mid-apply
                            t.start()
                            t.join(30)
                            return fn(*a, **k)
                        return call
                    return fn
            return W()
    tool.aws = Watching(sample.aws.world, sample.aws.members)
    doc = tool.apply({"plan": plan}, PERSON)
    assert doc["status"] == "done"
    assert pages and not problems
    note = json.loads((tool.state.folder / doc["result"]["undo_file"]).read_text(encoding="utf-8"))
    assert note["status"] == "done" and all(c["made"] == "yes" for c in note["calls"])
    assert ACTIVITY_FILE in {p.name for p in folder.iterdir()}
