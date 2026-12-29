"""Two tw-s3 commands, or tw-s3 serve and a command, on one state folder at the same time: undo notes and plan files stay
whole, each apply keeps its own note, and one plan is made once. The other side
is a process of its own (forked), as in real use; the made-up account of sample mode stands in for AWS. What two
threads of the service do is in test_concurrent_serve.py, the state files under two writers in test_concurrency.py."""

from __future__ import annotations

import io
import json
import multiprocessing
import os
import shutil
import signal
import stat
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import boto3
import pytest

import tidewater_s3.cli as cli
from tidewater_s3 import alive as ALIVE
from tidewater_s3 import directory as DIRECTORY
from tidewater_s3 import goback as GOBACK
from tidewater_s3 import image
from tidewater_s3 import undo as UNDO
from tidewater_s3.plan import Plan
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.sample import Sample, SampleAws
from tidewater_s3.settings import Settings
from tidewater_s3.state import State
from tidewater_s3.web import BucketsTool
from tidewater_toolkit.serve import Person

pytestmark = pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
PERSON = Person("someone", "admin")
A, B = "crm-prod-use1-k3x9", "ledger-prod-use1-f2a8"
CTX = multiprocessing.get_context("fork") if hasattr(os, "fork") else multiprocessing


@pytest.fixture
def sample(tmp_path, monkeypatch):
    def refused(*a, **k):
        raise AssertionError("reached for AWS")
    monkeypatch.setattr(boto3, "Session", refused)
    monkeypatch.setattr(boto3, "client", refused)
    sm = Sample(Settings(token_file=str(tmp_path / "console.token"), tag_rules_file=str(tmp_path / "tags.toml"),
                         state_dir=str(tmp_path / "state")), now=lambda: NOW, folder=tmp_path / "state")
    monkeypatch.setattr(cli.LAST_GOOD, "load", lambda path=None, **k: (sm.settings, "", []))
    shutil.rmtree(UNDO.folder_for(sm.settings.state_dir), ignore_errors=True)
    yield sm
    sm.close()


@pytest.fixture
def tool(sample):
    return BucketsTool(sample.settings, SampleAws(sample.aws.world, sample.aws.members), sample.state,
                       clock=lambda: NOW.timestamp())


@pytest.fixture
def undo(sample) -> Path:
    return UNDO.folder_for(sample.settings.state_dir)


def run(argv, aws):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main([str(a) for a in argv], aws=aws, out=out, err=err, inp=io.StringIO(""))
    return code, out.getvalue() + err.getvalue()


def saved_plan(sample, path: Path, words: str, bucket: str = A) -> Path:
    code, said = run(["change", bucket, "--description", words, "--plan-file", path], sample.aws)
    assert code == 0 and Plan.read(path).calls, said
    return path


def slow(aws, writing, go_on):
    """The same made-up AWS, whose first write says it is under way and then waits."""
    real = aws.s3

    def s3(region):
        client = real(region)

        class Slow:
            def __getattr__(self, name):
                fn = getattr(client, name)
                if not name.startswith("put_"):
                    return fn

                def call(*a, **k):
                    if not writing.is_set():
                        writing.set()
                        assert go_on.wait(60)
                    return fn(*a, **k)
                return call
        return Slow()
    aws.s3 = s3
    return aws


def child(work, *args):
    """work(*args) in a process of its own; its answer comes through the queue."""
    answers = CTX.Queue()
    p = CTX.Process(target=lambda: answers.put(work(*args)))
    p.start()
    return p, answers


def ended(p, answers):
    got = answers.get(timeout=60)
    p.join(30)
    assert p.exitcode == 0
    return got


def notes(undo: Path) -> list[dict]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(undo.glob("*.json"))]


# ------------------------------------------------------------ one plan, two applies

def test_a_plan_applied_in_two_terminals_is_made_once(sample, tmp_path, undo):
    path = saved_plan(sample, tmp_path / "plan.json", "Made-up words")
    writing, go_on = CTX.Event(), CTX.Event()
    p, answers = child(lambda: run(["apply", path], slow(sample.aws, writing, go_on)))
    try:
        assert writing.wait(30)
        code, said = run(["apply", path], sample.aws)
        assert code == cli.EXIT_FAILED and "being applied right now" in said
        [only] = notes(undo)                         # the refused one leaves no note and does not touch the other's
        assert only["status"] == "applying"
    finally:
        go_on.set()
    assert ended(p, answers)[0] == 0
    [only] = notes(undo)
    assert only["status"] == "done" and not list(undo.glob(".*"))


@pytest.mark.parametrize("first", ["service", "command"])
def test_a_plan_sent_to_the_service_and_applied_in_a_terminal_is_made_once(sample, tool, tmp_path, undo, first):
    shown = tool.plan({"action": "change", "bucket": A, "fields": {"description": "Made-up words"}}, PERSON)["plan"]
    path = Plan.from_dict(shown).write(tmp_path / "plan.json")
    writing, go_on = CTX.Event(), CTX.Event()

    def service():
        slow(tool.aws, writing, go_on)
        return tool.apply({"plan": shown, "confirm": A}, PERSON)["status"]

    def command():
        return run(["apply", path], slow(sample.aws, writing, go_on))[0]
    p, answers = child(service if first == "service" else command)
    try:
        assert writing.wait(30)
        if first == "service":
            code, said = run(["apply", path], sample.aws)
            assert code == cli.EXIT_FAILED and "being applied right now" in said
        else:
            with pytest.raises(PlanRefused, match="being applied right now"):
                tool.apply({"plan": shown, "confirm": A}, PERSON)
        assert tool.recover() == []                  # the service's look leaves the other process's apply alone
    finally:
        go_on.set()
    assert ended(p, answers) in ("done", 0)
    assert [n["status"] for n in notes(undo)] == ["done"]


def test_a_killed_apply_does_not_hold_its_plan(sample, tmp_path, undo):
    path = saved_plan(sample, tmp_path / "plan.json", "Made-up words")
    writing, go_on = CTX.Event(), CTX.Event()
    p, _ = child(lambda: run(["apply", path], slow(sample.aws, writing, go_on)))
    assert writing.wait(30)
    os.kill(p.pid, signal.SIGKILL)
    p.join(30)
    assert len(list(undo.glob(".*.claim"))) == 2           # its plan's and its bucket's
    [cut] = UNDO.settle(undo)
    assert cut["status"] == "stopped" and not list(undo.glob(".*"))
    assert run(["apply", path], sample.aws)[0] == 0
    assert [n["status"] for n in notes(undo)] == ["stopped", "done"]


def test_where_no_lock_can_be_made_the_apply_goes_on(sample, tmp_path, monkeypatch, undo):
    path = saved_plan(sample, tmp_path / "plan.json", "Made-up words")

    def none(fd):
        raise OSError(95, "Operation not supported")
    monkeypatch.setattr(ALIVE, "_lock", none)
    assert run(["apply", path], sample.aws)[0] == 0 and notes(undo)[0]["status"] == "done"


def test_a_running_apply_is_not_undone_however_long_it_takes(sample, tmp_path, undo):
    note = UNDO.UndoNote(undo, Plan.read(saved_plan(sample, tmp_path / "plan.json", "Made-up words")),
                         clock=lambda: 1_000_000.0)       # began far more than 15 minutes ago
    note.start()
    with pytest.raises(PlanRefused, match="still running"):
        GOBACK.read_note(note.path.name, sample.settings.state_dir)
    assert UNDO.running(note.path)                        # looking did not let go of it
    note.finish("done", "ok", [{"operation": c.operation, "ok": True} for c in note.plan.calls])
    assert GOBACK.read_note(note.path.name, sample.settings.state_dir)[0]["status"] == "done"


# ------------------------------------------------------------ the undo notes

def test_the_services_look_never_takes_a_note_that_is_just_starting(sample, tmp_path, undo):
    """settle() in one process while another starts and ends applies: it could lock the new lock file between its making
    and its locking, remove the note, and leave the apply running with nothing to show for it."""
    plan = Plan.read(saved_plan(sample, tmp_path / "plan.json", "Made-up words"))
    stop = CTX.Event()

    def look():
        found = 0
        while not stop.is_set():
            found += len(UNDO.settle(undo))
        return found
    undo.mkdir(parents=True, exist_ok=True)
    lookers = [child(look) for _ in range(2)]
    try:
        for _ in range(150):
            note = UNDO.UndoNote(undo, plan)
            note.start()
            assert note._held is not None and note.path.exists()
            assert note.finish("done", "ok", [{"operation": c.operation, "ok": True} for c in plan.calls])
    finally:
        stop.set()
    assert [ended(*c) for c in lookers] == [0, 0]
    kept = notes(undo)
    assert len(kept) == 150 and {n["status"] for n in kept} == {"done"}


def test_a_look_between_making_and_locking_the_lock_file(sample, tmp_path, undo, monkeypatch):
    """The same at its worst moment, every time: the look comes after the lock file is made and before it is locked."""
    note = UNDO.UndoNote(undo, Plan.read(saved_plan(sample, tmp_path / "plan.json", "Made-up words")))
    real, looks = ALIVE._lock, []

    def lock(fd):
        if not looks:
            looks.append(1)
            assert UNDO.settle(undo) == []
        real(fd)
    monkeypatch.setattr(ALIVE, "_lock", lock)
    note.start()
    assert looks and note.path.exists()
    assert UNDO.under_way(undo, note.plan.checksum) and UNDO.settle(undo) == []      # seen as running, and left alone
    note.finish("done", "ok", [{"operation": c.operation, "ok": True} for c in note.plan.calls])
    assert [n["status"] for n in notes(undo)] == ["done"] and not list(undo.glob(".*"))


@pytest.mark.parametrize("begun", ["name taken", "first note written"])
def test_a_look_while_an_apply_begins_and_the_clock_is_behind(sample, tmp_path, undo, monkeypatch, begun):
    """The computer's clock is days behind the note's file date, so the note's age says nothing: an apply that makes its
    lock file just after settle() found none is still running, and its note is left as it is."""
    note = UNDO.UndoNote(undo, Plan.from_dict(json.loads(saved_plan(sample, tmp_path / "a.json", "Begins").read_text())))
    real_claim, real_take = note._claim, ALIVE.take
    begin, on, looked = threading.Event(), threading.Event(), []

    def claim():
        real_claim()
        begin.set()
        assert on.wait(30)

    def take(path):
        out = real_take(path)
        if path == UNDO._running_file(note.path) and not looked:
            looked.append(out[0])
            on.set()                    # the apply goes on now that the look has found no lock file
            if begun == "first note written":
                until = time.monotonic() + 30
                while UNDO._empty(note.path) and time.monotonic() < until:
                    time.sleep(0.005)
        return out
    monkeypatch.setattr(note, "_claim", claim)
    monkeypatch.setattr(ALIVE, "take", take)
    applying = threading.Thread(target=note.start)
    applying.start()
    try:
        assert begin.wait(30)
        assert UNDO.settle(undo, clock=NOW.timestamp) == [] and looked == [ALIVE.FREE]
    finally:
        on.set()
        applying.join(30)
    assert UNDO.settle(undo, clock=NOW.timestamp) == []
    assert json.loads(note.path.read_text())["status"] == "applying" and UNDO.running(note.path)
    note.finish("done", "Applied and read back: matches the plan.")
    [only] = notes(undo)
    assert only["status"] == "done" and "interrupted" not in only


def test_a_lock_on_a_file_already_removed_does_not_count(tmp_path, monkeypatch):
    """Opened just before its holder let go, locked just after: the name is free again, so another may hold it."""
    path, real = tmp_path / ".x.claim", ALIVE._lock
    for ask in (ALIVE.take, ALIVE.claim):
        first = ALIVE.hold(path)

        def late(fd):
            if first.fd >= 0:
                first.release()
            real(fd)
        monkeypatch.setattr(ALIVE, "_lock", late)
        state, held = ask(path)
        monkeypatch.setattr(ALIVE, "_lock", real)
        if ask is ALIVE.take:
            assert (state, held) == (ALIVE.FREE, None)
        else:
            assert state == ALIVE.MINE and path.exists() and ALIVE.claim(path) == (ALIVE.HELD, None)
            held.release()


def test_pruning_keeps_the_note_of_an_apply_still_running(sample, tmp_path, undo, monkeypatch):
    monkeypatch.setattr(UNDO, "KEEP", 3)
    plan = Plan.read(saved_plan(sample, tmp_path / "plan.json", "Made-up words"))
    running = UNDO.UndoNote(undo, plan, clock=lambda: 1_000.0)
    running.start()
    made = [{"operation": c.operation, "ok": True} for c in plan.calls]
    for i in range(6):
        other = UNDO.UndoNote(undo, plan, clock=lambda: 2_000.0 + i)
        other.start()
        other.finish("done", "ok", made)
    assert running.path.exists() and len(notes(undo)) == 4
    running.finish("done", "ok", made)
    assert running.path.exists()


def test_the_service_and_commands_changing_buckets_at_once(sample, tool, tmp_path, undo):
    """Six applies in the service, six in a terminal, and the service's look for cut-short applies all the while."""
    def commands():
        codes = []
        for i in range(6):
            path = saved_plan(sample, tmp_path / "cli.json", f"Terminal {i}", B)
            codes.append(run(["apply", path], sample.aws)[0])
            State(sample.settings.state_dir).add_activity(f"Terminal {i}")
        return codes
    stop, found = threading.Event(), []

    def look():
        while not stop.is_set():
            found.extend(tool.recover())
            for p in undo.glob("*.json"):
                text = p.read_text(encoding="utf-8")
                assert not text or json.loads(text)["kind"] == UNDO.KIND      # empty: its name was just taken
    p, answers = child(commands)
    failed = []

    def safely():
        try:
            look()
        except BaseException as e:      # noqa: BLE001 - said in the test's own thread
            failed.append(e)
    looking = threading.Thread(target=safely)
    looking.start()
    try:
        for i in range(6):
            shown = tool.plan({"action": "change", "bucket": A, "fields": {"description": f"Service {i}"}}, PERSON)["plan"]
            assert tool.apply({"plan": shown, "confirm": A}, PERSON)["status"] == "done"
        assert ended(p, answers) == [0] * 6
    finally:
        stop.set()
        looking.join(30)
    assert failed == [] and found == []
    kept = notes(undo)
    assert sorted((n["bucket"], n["status"]) for n in kept) == [(A, "done")] * 6 + [(B, "done")] * 6
    for path in undo.glob("*.json"):
        GOBACK.read_note(path.name, sample.settings.state_dir)                 # each can be used to go back
    said = [a["what"] for a in sample.state.local_activity()]
    assert all(f"Terminal {i}" in said for i in range(6)) and said.count(f"Changed {A}") >= 6
    assert not list(undo.glob(".*"))


# ------------------------------------------------------------ plan files

def test_two_runs_saving_one_plan_file_leave_a_whole_plan(sample, tmp_path):
    path = tmp_path / "plan.json"
    plans = [Plan.read(saved_plan(sample, path, words)) for words in ("Short", "A much longer description " * 8)]
    start = CTX.Event()

    def save(plan):
        start.wait(30)
        for _ in range(300):
            plan.write(path)
        return True
    writers = [child(save, p) for p in plans]
    start.set()
    reads = 0
    while any(p.is_alive() for p, _ in writers) and reads < 100_000:
        assert Plan.read(path).checksum in {p.checksum for p in plans}        # one or the other, never half of one
        reads += 1
    assert all(ended(*w) for w in writers) and reads
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".plan-")] == []


def test_a_plan_file_is_written_as_before_otherwise(sample, tmp_path):
    plan = Plan.read(saved_plan(sample, tmp_path / "plan.json", "Made-up words"))
    was = os.umask(0o027)
    try:
        assert stat.S_IMODE(plan.write(tmp_path / "new.json").stat().st_mode) == 0o640      # as the umask says
    finally:
        os.umask(was)
    (tmp_path / "new.json").chmod(0o600)
    link = tmp_path / "link.json"
    link.symlink_to("new.json")
    assert plan.write(link) == link and link.is_symlink()                                   # through it, not over it
    assert stat.S_IMODE((tmp_path / "new.json").stat().st_mode) == 0o600 and Plan.read(link) == plan
    pipe, got = tmp_path / "pipe", []
    os.mkfifo(pipe)
    t = threading.Thread(target=lambda: got.append(pipe.read_text(encoding="utf-8")))
    t.start()
    plan.write(pipe)
    t.join(10)
    assert json.loads(got[0]) == plan.to_dict() and stat.S_ISFIFO(pipe.stat().st_mode)
    with pytest.raises(FileNotFoundError) as e:
        plan.write(tmp_path / "none" / "plan.json")
    assert e.value.filename == str(tmp_path / "none" / "plan.json")                          # the name the person gave


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root writes anywhere")
def test_a_plan_file_or_folder_that_may_not_be_changed(sample, tmp_path):
    plan = Plan.read(saved_plan(sample, tmp_path / "plan.json", "Made-up words"))
    kept = tmp_path / "kept.json"
    kept.write_text("mine")
    kept.chmod(0o400)
    with pytest.raises(PermissionError):
        plan.write(kept)
    assert kept.read_text() == "mine"
    folder = tmp_path / "folder"
    folder.mkdir()
    (folder / "plan.json").write_text("{}")
    folder.chmod(0o500)
    try:
        assert Plan.read(plan.write(folder / "plan.json")) == plan          # no new file there: in place
    finally:
        folder.chmod(0o700)


def test_a_plan_file_that_fails_half_way_leaves_the_old_one(sample, tmp_path, monkeypatch):
    path = saved_plan(sample, tmp_path / "plan.json", "Made-up words")
    plan = Plan.read(path)
    import tidewater_s3.plan as module

    def full(tmp, doc):
        Path(tmp).write_text('{"half')
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(module.kit, "write_file", full)
    with pytest.raises(OSError, match="No space left"):
        plan.write(path)
    assert Plan.read(path) == plan and not list(tmp_path.glob(".plan-*"))


# ------------------------------------------------------------ other files kept between runs

@pytest.mark.parametrize("which", ["people", "roles"])
def test_a_failed_read_never_puts_back_an_older_list(tmp_path, which):
    """One process's read of Identity Center or IAM fails while another's, begun later, has already been kept."""
    state = State(tmp_path, clock=lambda: NOW.timestamp())
    people = which == "people"
    name = DIRECTORY.DIRECTORY_FILE if people else DIRECTORY.ROLES_FILE
    empty = {"people": {}, "groups": {}} if people else {"roles": []}
    state._write(name, {"at": "2026-12-01T00:00:00Z", **empty})

    def fails(*a):
        State(tmp_path)._write(name, {"at": "2026-12-15T14:59:00Z", **empty})
        raise RuntimeError("made up")
    settings = SimpleNamespace(owner_directory=DIRECTORY.IDENTITY_CENTER, directory_refresh_hours=1, group_grants=True,
                               identity_store_id="d-0000000000", role_name="made-up")
    got = (DIRECTORY.refresh if people else DIRECTORY.refresh_roles)(settings, state, fails)
    assert got["at"] == "2026-12-15T14:59:00Z" and "error" not in got
    assert json.loads((tmp_path / name).read_text())["at"] == "2026-12-15T14:59:00Z"


def test_private_files_written_at_once_are_whole(tmp_path):
    path = tmp_path / "data" / "credentials"
    texts = ["a" * 50_000, "b" * 20_000]

    def save(text):
        for _ in range(100):
            image.write_private(path, text)
        return True
    writers = [child(save, t) for t in texts]
    while any(p.is_alive() for p, _ in writers):
        if path.exists():
            assert path.read_text() in texts
    assert all(ended(*w) for w in writers)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600 and [p.name for p in path.parent.iterdir()] == ["credentials"]
