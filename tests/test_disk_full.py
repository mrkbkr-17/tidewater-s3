"""A state folder on a full or read-only disk, or one that is someone else's: the person gets a plain message, and no plan,
undo note, check or reading is ever left half-written or lost for a worse one. The
disk is made up: writes below one folder stop, part-way through a file, once the room given is used. No AWS."""

from __future__ import annotations

import errno
import io
import json
import os
import pathlib
import shutil
from datetime import datetime, timezone
from pathlib import Path

import boto3
import pytest

import tidewater_s3.cli as cli
from tidewater_s3 import console_settings as CS
from tidewater_s3 import directory as DIRECTORY
from tidewater_s3 import doctor, keep
from tidewater_s3 import history as HISTORY
from tidewater_s3 import many as MANY
from tidewater_s3 import org as ORG
from tidewater_s3 import undo as UNDO
from tidewater_s3.files import FilesRefused
from tidewater_s3.plan import Plan
from tidewater_s3.sample import Sample, SampleAws
from tidewater_s3.settings import Settings, console_path
from tidewater_s3.state import State
from tidewater_s3.web import BucketsTool, S3Service
from tidewater_toolkit.serve import Person

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
PERSON = Person("someone", "admin")
A = "crm-prod-use1-k3x9"
owner_only = pytest.mark.skipif(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                                reason="needs folder permissions that count")


class Disk:
    """The disk under one folder. room: bytes left from now on (None: no limit); read_only: nothing at all."""

    def __init__(self, root: Path) -> None:
        self.root, self.cap, self.read_only = root, None, False

    def used(self) -> int:
        return sum(p.stat().st_size for p in self.root.rglob("*") if p.is_file())

    def leave(self, room: int | None) -> None:
        self.cap = None if room is None else self.used() + room

    def has(self, path) -> bool:
        return not isinstance(path, int) and Path(path).absolute().is_relative_to(self.root)


class Small:
    """An open file on the made-up disk: the part that fits is written, then the write fails, as a real one does."""

    def __init__(self, f, disk):
        self.f, self.disk = f, disk

    def write(self, data):
        self.f.flush()
        raw = data.encode() if isinstance(data, str) else data
        free = max(0, self.disk.cap - self.disk.used())
        if len(raw) <= free:
            return self.f.write(data)
        self.f.write(data[:free])
        self.f.flush()
        raise OSError(errno.ENOSPC, "No space left on device")

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.f.close()

    def __getattr__(self, name):
        return getattr(self.f, name)


@pytest.fixture
def disk(tmp_path, monkeypatch):
    d = Disk(tmp_path)
    real_fdopen, real_open, real_io = os.fdopen, os.open, io.open
    real_write = os.write
    real_replace, real_unlink = os.replace, os.unlink

    def refuse(*paths):
        if d.read_only and any(d.has(p) for p in paths):
            raise OSError(errno.EROFS, "Read-only file system", str(paths[0]))

    def fdopen(fd, *a, **k):
        f = real_fdopen(fd, *a, **k)
        return f if d.cap is None else Small(f, d)

    def open_fd(path, flags, *a, **k):
        if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT):
            refuse(path)
        return real_open(path, flags, *a, **k)

    def opened(self, data, *a, **k):
        refuse(self)
        with real_io(self, "wb") as f:
            (f if d.cap is None or not d.has(self) else Small(f, d)).write(data if isinstance(data, bytes) else data.encode())

    def write(fd, data):
        if d.cap is not None and d.used() + len(data) > d.cap:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real_write(fd, data)

    monkeypatch.setattr(os, "fdopen", fdopen)
    monkeypatch.setattr(os, "open", open_fd)
    monkeypatch.setattr(os, "write", write)
    monkeypatch.setattr(pathlib.Path, "write_text", opened)
    monkeypatch.setattr(pathlib.Path, "write_bytes", opened)
    monkeypatch.setattr(os, "replace", lambda a, b, **k: (refuse(b), real_replace(a, b, **k))[1])
    monkeypatch.setattr(os, "unlink", lambda p, **k: (refuse(p), real_unlink(p, **k))[1])
    return d


@pytest.fixture(autouse=True)
def nothing_owed():
    """Each test starts as a process just started: no outcome kept in memory for a note that could not be written."""
    UNDO._OWED.clear()
    yield
    UNDO._OWED.clear()


@pytest.fixture
def sample(tmp_path, monkeypatch, disk):
    def refused(*a, **k):
        raise AssertionError("reached for AWS")
    monkeypatch.setattr(boto3, "Session", refused)
    monkeypatch.setattr(boto3, "client", refused)
    sm = Sample(Settings(token_file=str(tmp_path / "console.token"), tag_rules_file=str(tmp_path / "tags.toml"),
                         state_dir=str(tmp_path / "state")), now=lambda: NOW, folder=tmp_path / "state")
    monkeypatch.setattr(cli.LAST_GOOD, "load", lambda path=None, **k: (sm.settings, "", []))
    shutil.rmtree(UNDO.folder_for(sm.settings.state_dir), ignore_errors=True)
    yield sm
    disk.cap, disk.read_only = None, False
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
    return code, out.getvalue(), err.getvalue()


def stop(disk, how):
    if how == "full":
        disk.leave(0)
    else:
        disk.read_only = True


def files(folder: Path) -> dict[str, bytes]:
    return {str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob("*") if p.is_file() and p.name != ".lock"}


def plan_of(sample, words="Made-up words") -> dict:
    code, out, err = run(["change", A, "--description", words, "--json"], sample.aws)
    assert code == 0, err
    return json.loads(out)["plan"]


WORDS = {"full": "the disk is full", "read-only": "the disk is read-only"}
both = pytest.mark.parametrize("how", list(WORDS))


# ------------------------------------------------------------ the state folder's files

@both
def test_a_file_that_cannot_be_written_stays_as_it_was(disk, tmp_path, how):
    state = State(tmp_path / "state")
    state.save_stats({"per_bucket": {A: {"size_gb": 1.0}}})
    HISTORY.History(state.folder).merge({A: {"2026-12-14": [1.0, 2, 0.1]}})
    was = files(state.folder)
    stop(disk, how)
    for write in (lambda: state.save_stats({"per_bucket": {A: {"size_gb": 2.0}}}), lambda: state.save_check({"buckets": []}),
                  lambda: state.snooze("x", "next-check"), lambda: state.set_metrics(A, True), state.room,
                  lambda: HISTORY.History(state.folder).merge({A: {"2026-12-15": [2.0, 2, 0.1]}})):
        with pytest.raises(keep.StateFolderError) as e:
            write()
        assert WORDS[how] in e.value.words and str(state.folder) in e.value.words
        assert str(tmp_path) not in e.value.on_page and "Errno" not in e.value.words
    assert files(state.folder) == was and state.trouble is not None
    disk.cap, disk.read_only = None, False
    state.room()
    assert state.trouble is None and files(state.folder) == was


@owner_only
def test_a_folder_that_is_not_yours_says_so(tmp_path):
    """It said that the lock file's folder does not exist."""
    folder = tmp_path / "state"
    folder.mkdir(mode=0o500)
    try:
        with pytest.raises(keep.StateFolderError, match="Permission denied") as e:
            State(folder).set_metrics(A, True)
        assert "permission denied. Make that folder yours" in e.value.words
    finally:
        folder.chmod(0o700)


def test_a_file_where_the_folder_should_be(tmp_path):
    (tmp_path / "state").write_text("not a folder")
    with pytest.raises(keep.StateFolderError) as e:
        State(tmp_path / "state").set_metrics(A, True)
    assert "part of the path is a file, not a folder" in e.value.words


# ------------------------------------------------------------ plan files

@both
def test_no_half_plan_file(sample, disk, tmp_path, how):
    stop(disk, how)
    path = tmp_path / "plan.json"
    code, _out, err = run(["change", A, "--description", "Made-up", "--plan-file", path], sample.aws)
    assert code == 1 and f"Could not use {path}: {WORDS[how]}." in err
    assert not path.exists() and not list(tmp_path.glob(".plan-*"))


@both
def test_a_plan_file_that_was_there_stays_whole(sample, disk, tmp_path, how):
    path = tmp_path / "plan.json"
    assert run(["change", A, "--description", "First", "--plan-file", path], sample.aws)[0] == 0
    was = path.read_bytes()
    stop(disk, how)
    assert run(["change", A, "--description", "Second", "--plan-file", path], sample.aws)[0] == 1
    assert path.read_bytes() == was and Plan.read(path).calls


def test_a_disk_without_room_for_one_more_file_does_not_empty_the_plan(sample, disk, tmp_path, monkeypatch):
    """Not even an empty file can be made: it wrote over the old plan in place, which emptied it first."""
    path = tmp_path / "plan.json"
    assert run(["change", A, "--description", "First", "--plan-file", path], sample.aws)[0] == 0
    was, real = path.read_bytes(), os.open

    def no_new(p, flags, *a, **k):
        if flags & os.O_CREAT and ".plan-" in str(p):
            raise OSError(errno.ENOSPC, "No space left on device", str(p))
        return real(p, flags, *a, **k)
    monkeypatch.setattr(os, "open", no_new)
    disk.leave(0)
    code, _out, err = run(["change", A, "--description", "Second", "--plan-file", path], sample.aws)
    assert code == 1 and "the disk is full" in err and path.read_bytes() == was


@owner_only
def test_a_plan_written_in_place_is_put_back(sample, disk, tmp_path):
    """The folder takes no new files, but the plan file there may be changed."""
    folder = tmp_path / "plans"
    folder.mkdir()
    path = folder / "plan.json"
    assert run(["change", A, "--description", "First", "--plan-file", path], sample.aws)[0] == 0
    was = path.read_bytes()
    folder.chmod(0o500)
    try:
        disk.leave(0)
        longer = "Second " * 30
        assert run(["change", A, "--description", longer.strip(), "--plan-file", path], sample.aws)[0] == 1
        assert path.read_bytes() == was
    finally:
        folder.chmod(0o700)


# ------------------------------------------------------------ undo notes

@both
def test_an_apply_without_room_for_its_undo_note_changes_nothing(sample, disk, tmp_path, undo, how):
    path = tmp_path / "plan.json"
    assert run(["change", A, "--description", "Made-up", "--plan-file", path], sample.aws)[0] == 0
    undo.mkdir(parents=True, exist_ok=True)
    stop(disk, how)
    code, out, err = run(["apply", path], sample.aws)
    assert code == 1 and f"Could not write the undo note ({WORDS[how]})" in out + err and "Nothing was changed" in out + err
    assert files(undo) == {}                      # no empty note, no temp file
    disk.cap, disk.read_only = None, False
    code, out, err = run(["apply", path], sample.aws)
    assert code == 0, out + err                   # the same file still applies


def test_room_for_the_note_but_not_for_its_later_writes_changes_nothing(sample, disk, tmp_path, undo):
    path = tmp_path / "plan.json"
    assert run(["change", A, "--description", "Made-up", "--plan-file", path], sample.aws)[0] == 0
    disk.leave(UNDO.SPARE_BYTES)
    code, out, err = run(["apply", path], sample.aws)
    assert code == 1 and "the disk is full" in out + err and files(undo) == {}


def during(holder, act):
    """act() once the first change reached AWS. holder: the sample, or the service's tool."""
    real, done = holder.aws.s3, []

    def s3(region):
        client = real(region)

        class Watched:
            def __getattr__(self, name):
                fn = getattr(client, name)
                if not name.startswith("put_"):
                    return fn

                def call(*a, **k):
                    if not done:
                        done.append(1)
                        act()
                    return fn(*a, **k)
                return call
        return Watched()
    holder.aws.s3 = s3


def test_a_disk_that_fills_up_during_an_apply_still_gets_the_whole_note(sample, disk, tmp_path, undo):
    path = tmp_path / "plan.json"
    assert run(["change", A, "--description", "Made-up", "--plan-file", path], sample.aws)[0] == 0
    during(sample, lambda: disk.leave(0))
    code, out, err = run(["apply", path], sample.aws)
    assert code == 0 and "not be brought up to date" not in out, out + err
    [name] = files(undo)
    note = json.loads((undo / name).read_text())
    assert note["status"] == "done" and {c["made"] for c in note["calls"]} == {"yes"}
    disk.leave(None)
    assert run(["undo", undo / name, "--apply"], sample.aws)[0] == 0


def test_a_disk_that_turns_read_only_during_an_apply_is_told(sample, disk, tmp_path, undo):
    path = tmp_path / "plan.json"
    assert run(["change", A, "--description", "Made-up", "--plan-file", path], sample.aws)[0] == 0
    during(sample, lambda: setattr(disk, "read_only", True))
    code, out, err = run(["apply", path], sample.aws)
    assert code == 0 and "Result: done" in out, out + err
    assert "could not be brought up to date (the disk is read-only)" in out and "To go back: Plan the old values back" in out
    assert "tw-s3 undo " not in out
    [note] = [json.loads(p.read_text()) for p in undo.glob("*.json")]      # whole, as it was before the first change
    assert note["status"] == "applying"


def test_no_spare_file_is_left(sample, tmp_path, undo):
    path = tmp_path / "plan.json"
    assert run(["change", A, "--description", "Made-up", "--plan-file", path], sample.aws)[0] == 0
    assert run(["apply", path], sample.aws)[0] == 0
    assert [p.suffix for p in undo.iterdir()] == [".json"]


@both
def test_a_folder_of_files_is_not_deleted_without_its_note(disk, tmp_path, how):
    stop(disk, how)
    with pytest.raises(FilesRefused) as e:
        MANY.Note(tmp_path / "deleted-files", A, "1" * 12, "us-east-1", "in/", 2)
    assert WORDS[how] in str(e.value) and "nothing was deleted" in str(e.value)
    assert files(tmp_path) == {}


# ------------------------------------------------------------ the check

@both
def test_a_check_that_cannot_be_kept_still_says_what_it_found(sample, disk, how):
    was = files(sample.state.folder)
    stop(disk, how)
    code, out, err = run(["check", "--save", "--json"], sample.aws)
    doc = json.loads(out)
    assert code == 1 and doc["managed"] and WORDS[how] in doc["not_kept"] and WORDS[how] in err
    assert files(sample.state.folder) == was
    code, out, err = run(["check", "--save"], sample.aws)
    assert code == 1 and A in out and "not kept for the pages" in err


def test_a_check_that_cannot_run_names_aws_and_not_the_disk_alone(sample, disk):
    class Gone:
        def __getattr__(self, name):
            raise cli.NoAws("made-up: no sign-in")
    disk.leave(0)
    code, out, err = run(["check", "--save"], Gone())
    assert code == 1 and "Could not find the signed-in account" in err and "the disk is full" in err


# ------------------------------------------------------------ the service

@pytest.fixture
def ask(tool):
    service = S3Service(tool, None, open=True, tool_id="s3")

    def go(method, path, body=None):
        status, doc = service.handle(method, path, {}, json.dumps(body).encode() if body is not None else b"")
        return status, doc
    return go


CHANGE = {"type": "bucket", "action": "change", "bucket": A, "fields": {"description": "Made-up words"}}


@both
def test_pages_still_open_and_say_so(tool, ask, disk, tmp_path, how):
    stop(disk, how)
    tool.recover()
    for page in ("overview", "buckets", "regions", "cleanup", f"buckets/{A}"):
        status, doc = ask("GET", f"/v1/pages/{page}")
        assert status == 200, (page, doc)
    status, doc = ask("GET", "/v1/status")
    assert status == 200 and WORDS[how] in doc["line"] and doc["tone"] != "ok" and str(tmp_path) not in json.dumps(doc)
    disk.cap, disk.read_only = None, False
    tool.recover()
    assert WORDS[how] not in ask("GET", "/v1/status")[1]["line"]


@both
def test_a_plan_that_cannot_be_kept_is_refused_in_words(tool, disk, sample, tmp_path, how):
    stop(disk, how)
    plan = Plan.from_dict(plan_of(sample))
    with pytest.raises(keep.StateFolderError):
        tool._planned(plan)
    service = S3Service(tool, None, open=True, tool_id="s3")
    service._route_one = lambda *a: tool._planned(plan)
    status, doc = service.handle("POST", "/v1/plan", {}, b"{}")
    assert status == 503 and WORDS[how] in doc["message"] and "Nothing was changed in AWS" in doc["message"]
    assert str(tmp_path) not in doc["message"] and "StateFolderError" not in doc["message"]


def test_a_change_that_was_made_is_never_told_as_a_failure(tool, disk, sample, undo):
    doc = tool._planned(Plan.from_dict(plan_of(sample)))["plan"]
    during(tool, lambda: setattr(disk, "read_only", True))
    answer = tool.apply({"plan": doc}, PERSON)
    message = answer["result"]["message"]
    assert answer["status"] == "done" and "pages could not note this (the disk is read-only" in message
    assert "undo note could not be brought up to date" in message


def test_needs_you_says_more_may_be_made_than_the_note_has(tool, disk, sample, undo):
    """The note stopped with the disk while the apply went on."""
    simple = "chen-li-dev-use1-a9r4"         # a bucket with no grants, so its sensitivity can change: more than one call
    plan = tool.plan({"action": "change", "bucket": simple, "fields": {"sensitivity": "confidential"}}, PERSON)["plan"]
    assert len(plan["calls"]) >= 2
    during(tool, lambda: setattr(disk, "read_only", True))
    assert tool.apply({"plan": plan, "confirm": simple}, PERSON)["status"] == "done"      # every call was made
    disk.read_only = False
    UNDO._OWED.clear()                       # the service was started again: what it knew in memory is gone
    tool.clock = lambda: NOW.timestamp() + 10 * 365 * 86400       # past the age a note without a lock goes by
    [found] = tool.recover()
    assert [c["made"] for c in found["calls"]] == ["unknown"] + ["no"] * (len(plan["calls"]) - 1)
    [item] = [n for n in tool.needs(PERSON, "someone") if n["id"].startswith("cut:")]
    for words in (found["message"], item["why"]):
        assert UNDO.MAYBE_MORE in words and "as far as" in words and "never made" not in words
    assert "never made" not in item["details"] and "as far as the undo note says" in item["details"]


SIMPLE = "chen-li-dev-use1-a9r4"         # a bucket with no grants, so its sensitivity can change: more than one call
LATER = NOW.timestamp() + 10 * 365 * 86400       # past the age a note without a lock goes by


def several(tool) -> dict:
    plan = tool.plan({"action": "change", "bucket": SIMPLE, "fields": {"sensitivity": "confidential"}}, PERSON)["plan"]
    assert len(plan["calls"]) >= 2
    return plan


def cut_items(tool) -> list:
    return [n for n in tool.needs(PERSON, "someone") if n["id"].startswith("cut:")]


def test_a_service_that_lives_on_writes_the_true_outcome_once_the_disk_works(tool, disk, sample, undo):
    """The apply ended while the disk took no files; the service knows what it made."""
    plan = several(tool)
    during(tool, lambda: setattr(disk, "read_only", True))
    assert tool.apply({"plan": plan, "confirm": SIMPLE}, PERSON)["status"] == "done"
    tool.clock = lambda: LATER
    assert tool.recover() == []                  # the disk still takes nothing: the note waits, and nothing is guessed
    [path] = undo.glob("*.json")
    assert json.loads(path.read_text())["status"] == "applying" and path in UNDO._OWED
    disk.read_only = False
    assert tool.recover() == []                  # not an apply cut short
    note = json.loads(path.read_text())
    assert note["status"] == "done" and [c["made"] for c in note["calls"]] == ["yes"] * len(plan["calls"])
    assert note["written_later"] and "interrupted" not in note and UNDO.MAYBE_MORE not in note["message"]
    assert "could not be brought up to date" not in note["message"] and any("tw-s3 undo " in line for line in note["undo"])
    assert cut_items(tool) == [] and not UNDO._OWED
    assert not list(undo.glob(".*.running")) and not list(undo.glob(".*.spare"))
    before = path.read_bytes()
    assert tool.recover() == [] and path.read_bytes() == before        # written once


def test_the_true_outcome_goes_over_a_guess_written_meanwhile(tool, disk, sample, undo):
    """Another process (a command in a terminal) settled the note as cut short before the service looked."""
    plan = several(tool)
    during(tool, lambda: setattr(disk, "read_only", True))
    assert tool.apply({"plan": plan, "confirm": SIMPLE}, PERSON)["status"] == "done"
    disk.read_only = False
    known = dict(UNDO._OWED)
    UNDO._OWED.clear()                           # the other process knows nothing of this apply
    [guess] = UNDO.settle(undo, lambda: LATER)
    assert guess["status"] == "stopped" and guess["interrupted"] is True
    UNDO._OWED.update(known)
    [stem] = [p.stem for p in undo.glob("*.json")]
    assert [n["id"] for n in cut_items(tool)] == [f"cut:{stem}"]
    UNDO.set_seen(undo, stem, "2026-12-15T15:01:00Z")
    [written] = UNDO.owed(undo, lambda: LATER)
    note = json.loads((undo / f"{stem}.json").read_text())
    assert note == written and note["status"] == "done" and {c["made"] for c in note["calls"]} == {"yes"}
    assert note["seen"] == "2026-12-15T15:01:00Z" and "interrupted" not in note and cut_items(tool) == []


def test_a_call_refused_while_the_disk_took_nothing_is_written_as_refused(tool, disk, sample, undo):
    plan = Plan.from_dict(several(tool))
    note = UNDO.UndoNote(undo, plan, clock=NOW.timestamp)
    note.start()
    first, second = plan.calls[0].operation, plan.calls[1].operation
    note.call({"operation": first, "ok": True})
    disk.read_only = True
    note.call({"operation": second, "ok": False, "error": "AccessDenied"})
    assert note.finish("failed", "Made-up: AWS refused the second call.") and note.behind == "the disk is read-only"
    disk.read_only = False
    assert UNDO.settle(undo, lambda: LATER) == []
    [doc] = [json.loads(p.read_text()) for p in undo.glob("*.json")]
    assert doc["status"] == "failed" and doc["message"] == "Made-up: AWS refused the second call."
    assert [c["made"] for c in doc["calls"]][:2] == ["yes", "failed"] and not UNDO.maybe_more(doc)
    assert {c["made"] for c in doc["calls"][2:]} <= {"no"} and UNDO.cut_short(undo) == {}


def test_a_note_of_an_apply_that_made_nothing_goes_once_the_disk_works(tool, disk, sample, undo):
    """Refused before its first call while the disk took nothing: no call is then said to be in doubt."""
    note = UNDO.UndoNote(undo, Plan.from_dict(several(tool)), clock=NOW.timestamp)
    note.start()
    disk.read_only = True
    assert note.finish("refused", "Made-up: refused before any call.") is None
    assert len(list(undo.glob("*.json"))) == 1           # it could not be removed
    disk.read_only = False
    assert UNDO.settle(undo, lambda: LATER) == [] and list(undo.glob("*.json")) == [] and not UNDO._OWED


def test_a_note_that_is_gone_or_another_applys_is_left_alone(tool, disk, sample, undo):
    plan = Plan.from_dict(several(tool))
    note = UNDO.UndoNote(undo, plan, clock=NOW.timestamp)
    note.start()
    disk.read_only = True
    note.call({"operation": plan.calls[0].operation, "ok": True})
    note.finish("stopped", "Made-up.", cut=False)
    disk.read_only = False
    other = {**json.loads(note.path.read_text()), "started": "2026-12-16T00:00:00Z", "status": "done"}
    note.path.write_text(json.dumps(other))
    assert UNDO.owed(undo) == [] and json.loads(note.path.read_text()) == other and not UNDO._OWED
    UNDO._owe(note.path, note.doc)
    note.path.unlink()
    assert UNDO.owed(undo) == [] and not note.path.exists() and not UNDO._OWED


def test_only_so_many_outcomes_are_kept_in_memory(tmp_path):
    for n in range(UNDO.OWED_KEEP + 5):
        UNDO._owe(tmp_path / "nowhere" / f"{n}.json", {"n": n})
    try:
        assert len(UNDO._OWED) == UNDO.OWED_KEEP and tmp_path / "nowhere" / "4.json" not in UNDO._OWED
    finally:
        UNDO._OWED.clear()


def test_what_the_note_kept_free_is_there_for_the_pages_too(tool, disk, sample, undo):
    doc = tool._planned(Plan.from_dict(plan_of(sample)))["plan"]
    during(tool, lambda: disk.leave(0))
    assert tool.apply({"plan": doc}, PERSON)["status"] == "done"
    [note] = [json.loads(p.read_text()) for p in undo.glob("*.json")]
    assert note["status"] == "done"


@both
def test_no_paid_reading_that_could_not_be_kept(tool, disk, monkeypatch, how):
    asked = []
    monkeypatch.setattr(tool, "_read_stats", lambda *a: asked.append(a))
    stop(disk, how)
    assert tool._refresh_stats([{"bucket": A, "region": "us-east-1"}], []) is None and not asked
    disk.cap, disk.read_only = None, False
    tool._refresh_stats([{"bucket": A, "region": "us-east-1"}], [])
    assert len(asked) == 1


def test_settings_are_saved_whole_or_not_at_all(sample, disk, monkeypatch):
    s, state = sample.settings, sample.state
    path = console_path(s.state_dir)
    was = path.read_bytes() if path.exists() else None
    waiting = CS._waiting(state)
    monkeypatch.setattr(CS, "write_console_file", lambda *a: (_ for _ in ()).throw(
        keep.StateFolderError(state.folder, OSError(errno.ENOSPC, "No space left on device"))))
    sections = {x.key: x for x in CS.sections(s, None)}
    saved = 0
    for key, sec in sections.items():
        for f in sec.fields:
            if f.kind not in ("number", "int") or f.needs_aws:
                continue
            value = CS._current(s, f)
            try:
                CS.save(s, state, {"section": key, "values": {f.key: value + 1}}, PERSON)
            except keep.StateFolderError:
                saved += 1
            except Exception:  # noqa: BLE001 - a value this field does not take
                continue
    assert saved and (path.read_bytes() if path.exists() else None) == was and CS._waiting(state) == waiting


# ------------------------------------------------------------ lists kept from AWS, and doctor

def test_a_list_read_from_aws_is_used_though_it_cannot_be_kept(disk, tmp_path):
    state = State(tmp_path / "state")
    state.room()
    disk.leave(0)
    found = ORG.listing({}, ORG.FROM_ORGANIZATIONS, state, lambda: [{"id": "1" * 12, "name": "Made up", "status": "ACTIVE"}],
                        lambda: NOW.timestamp())
    assert found.problem is None and found.read_at
    s = Settings(state_dir=str(state.folder), owner_directory=DIRECTORY.IDENTITY_CENTER)

    def refused(*a):
        raise OSError("made up")
    assert DIRECTORY.refresh(s, state, refused, force=True)["error"]


@both
def test_doctor_finds_it(sample, disk, how):
    stop(disk, how)
    assert doctor._cannot_write(sample.state.folder) == WORDS[how]
    code, out, _err = run(["doctor", "--offline"], sample.aws)
    assert code == 1 and f"cannot be written ({WORDS[how]})" in out
    assert ("Make room on that disk" in out) == (how == "full")


def test_the_words():
    for number, said in ((errno.ENOSPC, "the disk is full"), (errno.EDQUOT, "your disk quota is used up"),
                         (errno.EROFS, "the disk is read-only"), (errno.EACCES, "permission denied"),
                         (errno.ENOTDIR, "part of the path is a file, not a folder"), (errno.EIO, "input/output error")):
        assert keep.why(OSError(number, os.strerror(number))) == said


def test_a_file_is_on_the_disk_before_it_gets_its_name(tmp_path, monkeypatch):
    done, sync, rename = [], os.fsync, os.replace
    monkeypatch.setattr(os, "fsync", lambda fd: done.append(("sync", os.fstat(fd).st_size)) or sync(fd))
    monkeypatch.setattr(os, "replace", lambda a, b: done.append(("rename", 0)) or rename(a, b))
    keep.write_whole(tmp_path / "plan.json", "made up")
    assert done[:2] == [("sync", 7), ("rename", 0)]       # and after it the folder, so that the new name outlives a power cut
