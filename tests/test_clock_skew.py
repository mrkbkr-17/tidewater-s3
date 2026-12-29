"""Plans, undo, schedules and kept readings when this computer's clock jumps, or is hours off AWS's.
A jump is a clock handed to the code, or a file dated as that clock would have dated it. With
stand-in AWS (sample mode's made-up account). Offline: boto3 and the network fail the tests."""

from __future__ import annotations

import argparse
import json
import os
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import pytest
from botocore.exceptions import ClientError
from tidewater_s3 import alive as ALIVE
from tidewater_s3 import cli, doctor
from tidewater_s3 import goback as GOBACK
from tidewater_s3 import trouble as TR
from tidewater_s3 import undo as UNDO
from tidewater_s3.plan import Plan
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.settings import Settings
from tidewater_s3.state import CLOCK_MOVED, UNTIL_NEXT_CHECK, State, iso
from tidewater_s3.web import BucketsTool
from tidewater_toolkit.cli import NoAws

from test_partial_failure_replay import made, no_aws, notes, run, world  # noqa: F401
from test_partial_failure_replay import apply as send
from test_plan_tamper import NoAws as NobodyAsked
from test_plan_tamper import apply_file, ready, save
from test_undo_file import undo

HOUR, DAY = 3600, 86400
NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc).timestamp()


class Clock:
    def __init__(self, now=NOW):
        self.now = now

    def __call__(self):
        return self.now


def dated(path, at):
    os.utime(path, (at, at))


def redated(path, at):
    """An undo note as an apply on a clock showing `at` would have written it."""
    doc = json.loads(path.read_text())
    stamp = time.strftime("%Y%m%dT%H%M%S000Z", time.gmtime(at))
    new = path.with_name("-".join([stamp, *path.name.split("-")[1:]]))
    path.unlink()
    new.write_text(json.dumps({**doc, "started": iso(at)}))
    return new


# ------------------------------------------------------------ a plan is made once

@pytest.mark.parametrize("case", ["change", "grant", "limit-on", "cors-on"])
def test_a_plan_saved_before_the_clock_was_set_back_is_still_made_once(made, case, tmp_path):
    """Its undo note is dated before the file, which read as a file planned again since."""
    sm, aws, _tool, doc = ready(made, case)
    f = save(tmp_path, doc)
    dated(f, time.time() + 5 * HOUR)
    assert apply_file(f, aws)[0] == 0
    [note] = notes(sm)
    assert undo(note, aws)[0] == 0
    was = world(sm)
    code, text = apply_file(f, NobodyAsked())
    assert code == 1 and "already applied" in text and world(sm) == was


def test_a_plan_made_again_after_the_clock_was_set_back_applies(made, tmp_path):
    sm, aws, _tool, doc = ready(made, "limit-on")
    f = save(tmp_path, doc)
    dated(f, time.time() + 5 * HOUR)
    assert apply_file(f, aws)[0] == 0
    [note] = notes(sm)
    assert undo(note, aws)[0] == 0
    time.sleep(0.01)
    again = save(tmp_path, doc, "again.json")
    code, text = apply_file(again, aws)
    assert code == 0, text


def test_a_note_dated_ahead_says_it_is_the_clock_and_the_way_on(made, tmp_path):
    sm, aws, _tool, doc = ready(made, "limit-on")
    assert apply_file(save(tmp_path, doc), aws)[0] == 0
    [note] = notes(sm)
    assert undo(note, aws)[0] == 0
    redated(note, time.time() + 5 * HOUR)
    was = world(sm)
    code, text = apply_file(save(tmp_path, doc, "again.json"), NobodyAsked())
    assert code == 1 and world(sm) == was
    for words in ("ahead of this computer's clock", "Check that the clock is right", "--apply", "Nothing was changed"):
        assert words in " ".join(text.split()), text


def test_the_service_makes_a_plan_once_also_when_its_clock_steps_back(made, monkeypatch):
    """The note of the apply just made is known by not having been there before, not by its time."""
    sm, _aws, tool, doc = ready(made, "limit-on")
    real = UNDO.UndoNote
    monkeypatch.setattr(UNDO, "UndoNote", lambda *a, **k: real(*a, **{**k, "clock": lambda: time.time() - 5 * HOUR}))
    shown = {"plan": doc, "confirm_name": doc["bucket"]}
    assert send(tool, shown)["status"] == "done"
    assert not tool.state.previewed(doc["checksum"])
    with pytest.raises(PlanRefused, match="already applied"):
        send(tool, shown)


# ------------------------------------------------------------ undo notes: their order, and applies cut short

@pytest.fixture
def some_plan(made):
    sm, _aws, _tool, doc = ready(made, "limit-on")
    return Plan.from_dict(doc), UNDO.folder_for(sm.settings.state_dir)


def noted(plan, folder, at, status="done"):
    n = UNDO.UndoNote(folder, plan, clock=lambda: at)
    n.start()
    if status == "killed":          # no outcome, and the system dropped its lock
        os.close(n._held.fd)
        n._held.fd = -1
        n.call({"operation": plan.calls[0].operation, "ok": True})
    else:
        n.call({"operation": plan.calls[0].operation, "ok": True})
        n.finish(status, "")
    return n.path


def test_notes_keep_the_order_the_applies_were_made_in(some_plan):
    plan, folder = some_plan
    made_in_order = [noted(plan, folder, NOW + h * HOUR) for h in (0, 1, -5, -4, 30, 2)]
    assert [p for p, _ in UNDO._all(folder)] == made_in_order


def test_clearing_old_notes_never_takes_the_newest_after_the_clock_went_back(some_plan, monkeypatch):
    plan, folder = some_plan
    monkeypatch.setattr(UNDO, "KEEP", 3)
    made_in_order = [noted(plan, folder, NOW + h * HOUR) for h in (10, 11, 12, -5, -4, -3)]
    assert set(folder.glob("*.json")) == set(made_in_order[-3:])


def test_notes_of_an_older_version_come_first(some_plan):
    plan, folder = some_plan
    old = [noted(plan, folder, NOW + h * HOUR) for h in (0, 5)]
    for p in old:
        p.write_text(json.dumps({k: v for k, v in json.loads(p.read_text()).items() if k != "turn"}))
    new = noted(plan, folder, NOW - 9 * HOUR)
    assert [p for p, _ in UNDO._all(folder)] == [*old, new]


def test_finishing_a_cut_short_apply_after_the_clock_went_back_clears_it(some_plan):
    plan, folder = some_plan
    noted(plan, folder, NOW, "killed")
    assert len(UNDO.settle(folder, lambda: NOW + 60)) == 1 and len(UNDO.cut_short(folder)) == 1
    noted(plan, folder, NOW - 5 * HOUR)
    assert UNDO.cut_short(folder) == {}


@pytest.mark.parametrize("jump", [-30 * DAY, -5 * HOUR, 5 * HOUR, 30 * DAY])
def test_an_apply_cut_short_is_found_whatever_the_clock_says(some_plan, jump):
    plan, folder = some_plan
    path = noted(plan, folder, NOW, "killed")
    UNDO._running_file(path).unlink()         # as an older version's, which left no lock file
    dated(path, NOW)
    assert len(UNDO.settle(folder, lambda: NOW + jump)) == 1
    assert json.loads(path.read_text())["status"] == "stopped"


@pytest.mark.parametrize("jump", [-30 * DAY, -5 * HOUR, 5 * HOUR, 30 * DAY])
def test_an_apply_under_way_is_left_alone_whatever_the_clock_says(some_plan, jump):
    plan, folder = some_plan
    n = UNDO.UndoNote(folder, plan, clock=lambda: NOW)
    n.start()
    dated(n.path, NOW)
    try:
        assert UNDO.settle(folder, lambda: NOW + jump) == [] and not UNDO.ended(n.path)
    finally:
        n.finish("done", "")
    assert UNDO.ended(n.path)


def test_where_no_lock_tells_a_note_dated_ahead_is_waited_for(some_plan, monkeypatch):
    plan, folder = some_plan
    path = noted(plan, folder, NOW, "killed")
    UNDO._running_file(path).unlink()
    dated(path, NOW)
    monkeypatch.setattr(ALIVE, "claim", lambda *a, **k: (ALIVE.FREE, None))
    assert UNDO.settle(folder, lambda: NOW - 5 * HOUR) == [] and not UNDO.ended(path)


def test_looking_leaves_no_file_behind(some_plan):
    _plan, folder = some_plan
    folder.mkdir(parents=True, exist_ok=True)
    assert UNDO._takes_locks(folder) and not list(folder.glob(".look-*"))


def test_undo_of_an_apply_with_no_outcome_dated_ahead(made, tmp_path):
    sm, aws, _tool, doc = ready(made, "limit-on")
    assert apply_file(save(tmp_path, doc), aws)[0] == 0
    [path] = notes(sm)
    path = redated(path, time.time() + 5 * HOUR)
    path.write_text(json.dumps({**json.loads(path.read_text()), "status": "applying", "finished": None}))
    note, done = GOBACK.read_note(str(path), sm.settings.state_dir)
    with pytest.raises(PlanRefused, match="ahead of this computer's clock") as e:
        GOBACK.plan_undo(aws, done.account_id, sm.settings, note, done)
    assert "Check that the clock is right" in e.value.problems["file"]
    code, text = undo(path, aws)                # no process holds it, so it is over: the command goes on
    assert code == 0, text


# ------------------------------------------------------------ the service: a plan cut short, planned again

@pytest.mark.parametrize("before, after", [(0, -5), (0, 5), (5, 0), (-5, 0), (30 * 24, 0)])
def test_a_plan_cut_short_needs_planning_again_whatever_the_clock_says(made, before, after):
    """before, after: the service's clock, in hours, when the plan was shown and when it was shown again."""
    sm, aws, tool, doc = ready(made, "limit-on")
    clock = Clock(NOW + before * HOUR)
    sm.state.clock = clock
    tool = BucketsTool(sm.settings, aws, sm.state, clock=clock)
    sm.state.remember_preview(doc["checksum"])
    folder = UNDO.folder_for(sm.settings.state_dir)
    noted(Plan.from_dict(doc), folder, NOW, "killed")
    assert UNDO.settle(folder, lambda: NOW)
    clock.now = NOW + after * HOUR
    plan = Plan.from_dict(doc)
    with pytest.raises(PlanRefused, match="a restart stopped this plan part-way"):
        tool._not_again(plan)
    tool._planned(plan)
    tool._not_again(plan)
    assert sm.state.previewed(plan.checksum)


def test_a_plan_shown_stays_good_over_a_jump_of_hours_but_not_for_months(tmp_path):
    clock = Clock()
    state = State(tmp_path, clock=clock)
    state.remember_preview("sha256:a")
    for hours, good in ((-5, True), (5, True), (-23, True), (-25, False), (8 * 24, False), (-300 * 24, False)):
        clock.now = NOW + hours * HOUR
        assert state.previewed("sha256:a") is good, hours
    clock.now = NOW - 300 * DAY
    state.remember_preview("sha256:b")
    assert set(state.previews()) == {"sha256:b"}


# ------------------------------------------------------------ what waits for a time: the check, snoozes, readings

def test_a_check_dated_ahead_says_the_clock_was_changed(made):
    sm, aws, _tool, _doc = ready(made, "limit-on")
    sm.state.clock = Clock(NOW + 5 * HOUR)
    sm.state.save_check({"buckets": [], "errors": [], "unmanaged_skipped": 0})
    sm.state.clock = Clock()
    tool = BucketsTool(sm.settings, aws, sm.state, clock=Clock())
    (sm.state.folder / "outside.json").unlink(missing_ok=True)
    tone, line = tool._check_tone()
    assert tone == "attention" and CLOCK_MOVED in line and "tw-s3 check --save" in line
    assert not any(n["label"] == "Hours since the last check" for n in tool.status()["numbers"])
    part = doctor._check(sm.settings, datetime.fromtimestamp(NOW, timezone.utc))
    assert part.state == doctor.NOT_SET_UP and CLOCK_MOVED in part.words


@pytest.mark.parametrize("seconds", [-120, 0, 120])
def test_two_clocks_a_little_apart_are_no_news(made, seconds):
    sm, aws, _tool, _doc = ready(made, "limit-on")
    sm.state.clock = Clock(NOW + seconds)
    sm.state.save_check({"buckets": [], "errors": [], "unmanaged_skipped": 0})
    tool = BucketsTool(sm.settings, aws, sm.state, clock=Clock())
    assert CLOCK_MOVED not in tool._check_tone()[1]
    assert [n["value"] for n in tool.status()["numbers"] if n["label"] == "Hours since the last check"] == [0.0]


def test_an_item_hidden_while_the_clock_was_ahead_comes_back(tmp_path):
    clock = Clock(NOW + 30 * DAY)
    state = State(tmp_path, clock=clock)
    state.snooze("differs:a", iso(clock() + DAY))
    state.snooze("differs:b", UNTIL_NEXT_CHECK)
    assert state.snoozed("differs:a") and state.snoozed("differs:b")
    clock.now = NOW
    assert not state.snoozed("differs:a") and state.snoozed("differs:b")
    state.snooze("differs:a", iso(clock() + DAY))
    assert state.snoozed("differs:a")
    assert set(state.snoozes()) == {"differs:a", "differs:b"}
    state.save_check({"buckets": [], "errors": [], "unmanaged_skipped": 0})
    assert set(state.snoozes()) == {"differs:a"} and state.snoozed("differs:a")


def test_a_snooze_kept_by_an_older_version_still_counts(tmp_path):
    (tmp_path / "snoozed.json").write_text(json.dumps({"differs:a": iso(NOW + DAY)}))
    assert State(tmp_path, clock=Clock()).snoozed("differs:a")


@pytest.mark.parametrize("ahead", [False, True])
def test_storage_numbers_read_while_the_clock_was_ahead_are_read_again(made, monkeypatch, ahead):
    sm, aws, _tool, _doc = ready(made, "limit-on")
    sm.state.clock = Clock()
    tool = BucketsTool(sm.settings, aws, sm.state, clock=sm.state.clock)
    tool.sync_stats = True
    tool._stats()
    kept = sm.state.stats()
    sm.state._write("stats.json", {**kept, "at": iso(NOW + (40 * DAY if ahead else 0))})
    reads = []
    real = tool._refresh_stats
    monkeypatch.setattr(tool, "_refresh_stats", lambda *a: reads.append(1) or real(*a))
    tool._stats()
    tool._stats()
    assert len(reads) == ahead and sm.state.stats()["at"] == iso(NOW)


def test_the_next_night_is_at_the_same_wall_time_when_summer_time_ends(made, monkeypatch):
    if not hasattr(time, "tzset"):
        pytest.skip("needs tzset")
    sm, aws, _tool, _doc = ready(made, "limit-on")
    settings = replace(sm.settings, check_time="04:30")
    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    try:
        for now, expected in (("2026-10-31T16:00:00Z", "2026-11-01T09:30:00Z"), ("2027-03-13T17:00:00Z", "2027-03-14T08:30:00Z"),
                              ("2026-12-15T15:00:00Z", "2026-12-16T09:30:00Z")):
            at = datetime.fromisoformat(now.replace("Z", "+00:00")).timestamp()
            assert BucketsTool(settings, aws, sm.state, clock=Clock(at)).next_run() == expected
    finally:
        monkeypatch.undo()
        time.tzset()


# ------------------------------------------------------------ AWS refuses a request over the time

def refusal(code, off=None, operation="GetCallerIdentity", message="secret words"):
    """AWS's refusal, its answer dated so this computer's clock is off by `off` seconds (above 0: ahead)."""
    headers = {} if off is None else {
        "date": format_datetime(datetime.now(timezone.utc) - timedelta(seconds=off), usegmt=True)}
    return ClientError({"Error": {"Code": code, "Message": message},
                        "ResponseMetadata": {"HTTPHeaders": headers}}, operation)


CODES = sorted(TR.CLOCK_CODES | TR.MAYBE_CLOCK)


@pytest.mark.parametrize("code", CODES)
@pytest.mark.parametrize("off, words", [(3 * HOUR, "about 3 hours ahead of AWS's"), (-3 * HOUR, "about 3 hours behind AWS's"),
                                        (-20 * 60, "about 20 minutes behind AWS's"), (40 * DAY, "about 40 days ahead of AWS's")])
def test_a_wrong_clock_is_named_with_how_far_it_is_off(code, off, words):
    e = refusal(code, off)
    for said in (TR.why(e), TR.words(e), TR.sign_in_trouble(e)):
        assert words in said and "Set the clock right" in said and "secret" not in said and code not in said


@pytest.mark.parametrize("code", CODES)
@pytest.mark.parametrize("off", [None, 0, 60])
def test_the_clock_is_not_blamed_without_a_sign_of_it(code, off):
    assert TR.clock_words(refusal(code, off)) == (TR.CLOCK if code in TR.CLOCK_CODES else None)


@pytest.mark.parametrize("code", ["InvalidSignatureException", "SignatureDoesNotMatch"])
@pytest.mark.parametrize("message", ["Signature expired: secret words", "Signature not yet current: secret words"])
def test_a_signature_refused_for_its_time_is_the_clock_without_a_date(code, message):
    """The toolkit (0.7) reads it from the first words of AWS's message; they are never shown."""
    assert TR.clock_words(refusal(code, message=message)) == TR.CLOCK
    assert "secret" not in TR.why(refusal(code, message=message))


@pytest.mark.parametrize("date", ["", "not a date", "Tue, 99 Foo 2026 00:00:00 GMT", 5])
def test_a_damaged_date_is_no_date(date):
    e = ClientError({"Error": {"Code": "RequestTimeTooSkewed"}, "ResponseMetadata": {"HTTPHeaders": {"date": date}}}, "X")
    assert TR.clock_words(e) == TR.CLOCK


def test_other_refusals_never_speak_of_the_clock():
    for code in ("AccessDenied", "NoSuchBucket", "ExpiredToken"):
        assert "clock" not in TR.why(refusal(code, 3 * HOUR))


class Skewed:
    """A sign-in that AWS refuses because of the time."""
    profile = None

    def account_id(self):
        raise refusal("SignatureDoesNotMatch", -3 * HOUR)


def test_a_command_names_the_clock_and_not_the_sign_in():
    with pytest.raises(NoAws) as e:
        TR.account(Skewed())
    said = cli._aws_message(argparse.Namespace(profile=None, command="check", apply=False), e.value)
    assert "about 3 hours behind AWS's" in said and "sso login" not in said


def test_doctor_names_the_clock_and_its_own_step():
    parts = doctor._sign_in(Settings(), lambda role: Skewed(), TR.why, "tw-s3 doctor")
    assert parts[0].state == doctor.MISSING and "behind AWS's" in parts[0].words
    assert parts[0].steps == ["Set this computer's clock right, then run tw-s3 doctor again"]
