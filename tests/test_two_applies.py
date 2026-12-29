"""Two applies, or an apply and an undo, on one bucket at the same time: the second is
refused in one plain message that names the first, and their calls never mix. The made-up account of sample mode stands
in for AWS. Threads share that account, so the end state can be looked at; forked processes show that the claim holds
between two terminals. The same plan twice is in test_concurrent_state.py and test_concurrent_serve.py."""

from __future__ import annotations

import copy
import json
import os
import signal
import threading
import time

import pytest

import tidewater_s3.cli as cli
from test_concurrent_state import A, B, CTX, NOW, PERSON, child, ended, notes, run, sample, saved_plan, slow, tool, undo  # noqa: F401
from tidewater_s3 import alive as ALIVE
from tidewater_s3 import undo as UNDO
from tidewater_s3.apply import apply_plan
from tidewater_s3.plan import ACTIONS, Plan
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.verify import describe

pytestmark = pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
BUSY = f"nother change to {A} is being made right now"
WRITES = ("put_", "delete_", "create_")


class Watched:
    """The made-up S3 that notes who made each write, and can stop before one until it is told to go on."""

    def __init__(self, client, log, before=lambda: None):
        self._client, self._log, self._before = client, log, before

    def __getattr__(self, name):
        fn = getattr(self._client, name)
        if not name.startswith(WRITES):
            return fn

        def call(*a, **k):
            self._before()
            self._log.append((threading.current_thread().name, name))
            return fn(*a, **k)
        return call


def two_step_plan(sample, tmp_path, words, days):
    """A change of several calls: tags (the description and the days) and the lifecycle."""
    path = tmp_path / f"{words}.json"
    code, said = run(["change", A, "--description", words, "--retention", days, "--plan-file", path], sample.aws)
    assert code == 0, said
    plan = Plan.read(path)
    assert len(plan.calls) >= 2, said
    return plan


def make(plan, sample, log, before=lambda: None):
    return apply_plan(plan, Watched(sample.aws.s3(plan.region), log, before), sample.aws.account_id(), confirm=plan.bucket,
                      settings=sample.settings, sleep=lambda s: None, target_for=sample.aws.client,
                      kms_for=lambda r: sample.aws.client("kms", r))


def state_of(sample, bucket=A):
    return copy.deepcopy(sample.aws.world.buckets[bucket])


def held_up(sample, plan, log):
    """An apply of plan in a thread, stopped after its first write: (the thread, its result, let it go on)."""
    half, go_on, result = threading.Event(), threading.Event(), []

    def before():
        if any(who == "first" for who, _ in log):
            half.set()
            assert go_on.wait(60)
    t = threading.Thread(target=lambda: result.append(make(plan, sample, log, before)), name="first")
    t.start()
    assert half.wait(30)
    return t, result, go_on


def let_go(t, go_on):
    go_on.set()
    t.join(60)
    assert not t.is_alive()


# ------------------------------------------------------------ two applies

def test_a_second_plan_for_the_bucket_is_refused_and_names_the_first(sample, tmp_path, undo):
    one, two = two_step_plan(sample, tmp_path, "One", 30), two_step_plan(sample, tmp_path, "Two", 60)
    log = []
    t, result, go_on = held_up(sample, one, log)
    try:
        second = make(two, sample, log)
    finally:
        let_go(t, go_on)
    assert second.status == "refused" and second.calls == [] and second.undo_file == ""
    assert BUSY in second.message and "(changing its settings, begun 20" in second.message
    assert "Nothing of this one was made" in second.message
    assert result[0].status == "done" and {who for who, _ in log} == {"first"}
    assert [n["status"] for n in notes(undo)] == ["done"] and not list(undo.glob(".*"))
    # Afterwards it says that the bucket changed, and a fresh plan is made as always.
    late = make(two, sample, log)
    assert late.status == "refused" and "changed after the plan was made" in late.message
    assert make(two_step_plan(sample, tmp_path, "Three", 90), sample, log).status == "done"


@pytest.mark.parametrize("rounds,pace,said", [(25, 0.001, "changed after the plan was made"), (3, 0.3, BUSY)])
def test_two_started_at_the_same_moment_leave_one_of_them_done_fully(sample, tmp_path, rounds, pace, said):
    """Whoever comes second finds the first under way, or, when that took no longer than a moment, already done."""
    start = state_of(sample)
    plans = {w: two_step_plan(sample, tmp_path, w, d) for w, d in (("One", 30), ("Two", 60))}
    alone = {}
    for name, plan in plans.items():
        assert make(plan, sample, []).status == "done"
        alone[name] = state_of(sample)
        sample.aws.world.buckets[A] = copy.deepcopy(start)
    for _ in range(rounds):
        log, results, gate = [], {}, threading.Barrier(2)

        def go(name):
            gate.wait(30)
            results[name] = make(plans[name], sample, log, lambda: time.sleep(pace))
        ts = [threading.Thread(target=go, args=(n,), name=n) for n in plans]
        for t in ts:
            t.start()
        for t in ts:
            t.join(60)
        done = [n for n, r in results.items() if r.status == "done"]
        [other] = [r for r in results.values() if r.status != "done"]
        assert len(done) == 1 and {who for who, _ in log} == set(done)
        assert other.status == "refused" and (said in other.message or (pace < 0.1 and BUSY in other.message))
        assert state_of(sample) == alone[done[0]]
        sample.aws.world.buckets[A] = copy.deepcopy(start)


def test_two_terminals(sample, tmp_path, undo):
    one = saved_plan(sample, tmp_path / "one.json", "One")
    two = saved_plan(sample, tmp_path / "two.json", "Two")
    writing, go_on = CTX.Event(), CTX.Event()
    p, answers = child(lambda: run(["apply", one], slow(sample.aws, writing, go_on)))
    try:
        assert writing.wait(30)
        before = state_of(sample)
        for argv in (["apply", two], ["change", A, "--description", "Three", "--apply"]):
            code, said = run(argv, sample.aws)
            assert code == cli.EXIT_FAILED and BUSY in said and "changing its settings" in said
        assert state_of(sample) == before
        assert run(["change", B, "--description", "Another bucket", "--apply"], sample.aws)[0] == 0
    finally:
        go_on.set()
    assert ended(p, answers)[0] == 0


@pytest.mark.parametrize("first", ["service", "command"])
def test_the_console_and_a_terminal(sample, tool, tmp_path, first):
    shown = tool.plan({"action": "change", "bucket": A, "fields": {"description": "From the page"}}, PERSON)["plan"]
    path = saved_plan(sample, tmp_path / "plan.json", "From a terminal")
    writing, go_on = CTX.Event(), CTX.Event()

    def service():
        slow(tool.aws, writing, go_on)
        return tool.apply({"plan": shown, "confirm": A}, PERSON)["status"]
    p, answers = child(service if first == "service" else lambda: run(["apply", path], slow(sample.aws, writing, go_on))[0])
    try:
        assert writing.wait(30)
        if first == "service":
            code, said = run(["apply", path], sample.aws)
            assert code == cli.EXIT_FAILED and BUSY in said
        else:
            answer = tool.apply({"plan": shown, "confirm": A}, PERSON)
            assert answer["status"] == "refused" and BUSY in answer["result"]["message"]
            assert tool.state.previewed(shown["checksum"])       # it can be sent again as it is
    finally:
        go_on.set()
    assert ended(p, answers) in ("done", 0)


# ------------------------------------------------------------ an apply and an undo

def changed_once(sample, tmp_path, undo):
    assert make(two_step_plan(sample, tmp_path, "Zero", 45), sample, []).status == "done"
    [note] = undo.glob("*.json")
    return note


def test_an_undo_during_an_apply_is_refused_and_names_it(sample, tmp_path, undo):
    note = changed_once(sample, tmp_path, undo)
    back = tmp_path / "back.json"
    assert run(["undo", note, "--plan-file", back], sample.aws)[0] == 0
    one = two_step_plan(sample, tmp_path, "One", 30)
    log = []
    t, result, go_on = held_up(sample, one, log)
    try:
        half = state_of(sample)
        for argv in (["undo", note], ["undo", note, "--apply"], ["apply", back]):
            code, said = run(argv, sample.aws)
            assert code != 0 and BUSY in said and "(changing its settings, begun 20" in said, said
        assert state_of(sample) == half
    finally:
        let_go(t, go_on)
    assert result[0].status == "done" and state_of(sample) != half and {who for who, _ in log} == {"first"}
    assert [n["status"] for n in notes(undo)] == ["done", "done"]


def test_an_apply_during_an_undo_is_refused_and_names_it(sample, tmp_path, undo):
    def settings():
        return describe(sample.aws.s3("us-east-1"), A, sample.aws.account_id())
    start = settings()
    note = changed_once(sample, tmp_path, undo)
    assert settings() != start
    back, one = tmp_path / "back.json", two_step_plan(sample, tmp_path, "One", 30)
    assert run(["undo", note, "--plan-file", back], sample.aws)[0] == 0
    log = []
    t, result, go_on = held_up(sample, Plan.read(back), log)
    try:
        second = make(one, sample, log)
    finally:
        let_go(t, go_on)
    assert second.status == "refused" and BUSY in second.message and "(an undo, changing its settings, begun 20" in second.message
    assert result[0].status == "done" and {who for who, _ in log} == {"first"}
    assert settings() == start


# ------------------------------------------------------------ the claim itself

def test_a_killed_apply_holds_nobody_up(sample, tmp_path, undo):
    writing, go_on = CTX.Event(), CTX.Event()
    one = saved_plan(sample, tmp_path / "one.json", "One")
    p, _ = child(lambda: run(["apply", one], slow(sample.aws, writing, go_on)))
    assert writing.wait(30)
    os.kill(p.pid, signal.SIGKILL)
    p.join(30)
    assert UNDO.other_change(undo, Plan.read(one)) is None
    assert run(["apply", saved_plan(sample, tmp_path / "two.json", "Two")], sample.aws)[0] == 0


def test_an_apply_that_breaks_off_lets_go(sample, tmp_path, undo):
    def stop():
        raise KeyboardInterrupt
    plan = two_step_plan(sample, tmp_path, "One", 30)
    with pytest.raises(KeyboardInterrupt):
        make(plan, sample, [], stop)
    assert not list(undo.glob(".*")) and UNDO.other_change(undo, plan) is None


def test_where_no_lock_can_be_made_an_undo_still_reads_its_note(sample, tmp_path, undo, monkeypatch):
    note = changed_once(sample, tmp_path, undo)

    def none(fd):
        raise OSError(95, "Operation not supported")
    monkeypatch.setattr(ALIVE, "_lock", none)
    assert run(["undo", note, "--apply"], sample.aws)[0] == 0


def test_every_kind_of_change_has_its_words(sample, tmp_path, undo):
    assert set(UNDO.AT_WORK) == set(ACTIONS)
    undo.mkdir(parents=True, exist_ok=True)
    plan = two_step_plan(sample, tmp_path, "One", 30)
    path = UNDO._bucket_claim(undo, plan)
    for damaged in ("", "[]", "{}", '{"action": "change"}', '{"action": [], "began": 1}', "\x00"):
        path.write_text(damaged)
        assert UNDO._first(path) == ""                       # the message then goes without the brackets
    first, held = UNDO.only_bucket(undo, plan)               # what the file held before goes
    assert first is None and set(json.loads(path.read_text())) == {"action", "undo", "began"}
    held.release()
    assert UNDO.only_bucket(undo, plan)[1] is not None and path.stat().st_mode & 0o077 == 0
    path.unlink()
    assert not path.exists()
