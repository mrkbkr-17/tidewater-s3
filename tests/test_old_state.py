"""Plans, undo notes and readings written by earlier versions still work after an upgrade, or are refused in plain words.
tests/fixtures/old_state/ holds what eight versions wrote, from 0.1.0 to the day
before this job, made by their own source out of Git (tests/make_old_state.py). With stand-in AWS (sample mode's made-up
account). Offline: boto3 and the network fail the tests."""

from __future__ import annotations

import copy
import io
import json
import os
import shutil
from dataclasses import replace
from functools import lru_cache
from pathlib import Path

import pytest
from tidewater_s3 import trouble as TR
from tidewater_s3 import undo as UNDO
from tidewater_s3.cli import main
from tidewater_s3.history import History
from tidewater_s3.plan import ACTIONS, Call, MadeOtherwise, Plan, PlanError, check_again
from tidewater_s3.settings import MARK, OLD_MARK
from tidewater_s3.state import SNOOZED_AT, State
from tidewater_s3.web import BucketsTool
from tidewater_toolkit import plan as kit
from tidewater_toolkit.apply import method_name

from make_old_state import CASES, NOW, OUT, VERSIONS, drift, load
from test_partial_failure_replay import PERSON, made, no_aws, run, world  # noqa: F401
from test_undo_file import LEFT, tidy


@lru_cache
def _file(version):
    return load(version)


def old(version):
    return copy.deepcopy(_file(version))


ALL = [(v, c) for v in VERSIONS for c in _file(v)["cases"]]
NOTES = [(v, c) for v, c in ALL if "note" in _file(v)["cases"][c]]
READINGS = [v for v in VERSIONS if _file(v)["state"]]
# Plans today's version makes in another way, so the old file is refused: before 12-17 an inventory plan did not say how
# the reports are encrypted, nor a replication plan who owns the copies.
OTHERWISE = {("2026-12-15", c) for c in ("inventory-on", "inventory-off", "replicate-on", "replicate-off")}
# No way back, whatever version made the change (undo.NO_WAY), and the words that say so.
NO_WAY = {"change-sensitivity": "would loosen the bucket", "adopt": "would loosen the bucket", "fix": "would loosen the bucket",
          "delete": "a deleted bucket cannot be brought back", "lock": "object lock can never be turned off again"}


# What an undo makes again gets today's ManagedBy mark, not the one it had (tidewater_s3/mark.py).
MADE_AGAIN = {"backup-off": "backup_plans", "point-remove": "access_points"}


def todays_mark(v):
    """The same with today's mark in its ManagedBy tags (tidy keeps backup plans as JSON text)."""
    if isinstance(v, str):
        return v.replace(f'"ManagedBy": "{OLD_MARK}"', f'"ManagedBy": "{MARK}"')
    if isinstance(v, list):
        return [todays_mark(x) for x in v]
    if not isinstance(v, dict):
        return v
    marked = {("Key", "ManagedBy"), ("Value", OLD_MARK)} <= {(k, x) for k, x in v.items() if isinstance(x, str)}
    return {k: MARK if (marked and k == "Value") or (k == "ManagedBy" and x == OLD_MARK) else todays_mark(x) for k, x in v.items()}


def test_the_files_cover_every_version_and_kind_of_plan():
    assert {p.stem for p in OUT.glob("*.json")} == set(VERSIONS)
    for v, commit in VERSIONS.items():
        assert (old(v)["version"], old(v)["commit"]) == (v, commit)
    kinds = {p.get("action", "create") for v in VERSIONS for p in old(v)["plans"].values()}
    assert kinds | {"storage", "stop-managing"} == set(ACTIONS)     # a storage plan is a change plan; stop-managing is newer than these
    assert {c for _v, c in ALL} == set(CASES)


@pytest.mark.parametrize("version", VERSIONS)
def test_every_old_plan_loads_as_it_was_written(version):
    for checksum, doc in old(version)["plans"].items():
        plan = Plan.from_dict(doc)
        assert plan.checksum == checksum and plan.to_dict() == doc


# ------------------------------------------------------------ applied, and taken back

def _apply(doc, aws, folder):
    f = folder / "old-plan.json"
    f.write_text(json.dumps(doc))
    return run(["apply", str(f), "--confirm", doc["bucket"]], aws)


def _by_hand(doc, aws):
    """The plan's calls as the old version made them."""
    for c in Plan.from_dict(doc).calls:
        getattr(aws.client(c.service, doc["region"]), method_name(c.operation))(**c.parameters)


def keys_by_alias(sm):
    """The made-up buckets' encryption as those versions set it: the region's key by its alias (since 2026-12-23 by its ARN)."""
    for b in sm.aws.world.buckets.values():
        for rule in (b["config"].get("encryption") or {}).get("Rules", []):
            default = rule["ApplyServerSideEncryptionByDefault"]
            if default.get("KMSMasterKeyID"):
                default["KMSMasterKeyID"] = sm.settings.kms_keys[default["KMSMasterKeyID"].split(":")[3]]


def up_to(make, version, case, tmp_path):
    """The made-up account with everything before the case's last plan applied, and that plan."""
    sm, aws, tool = make()
    keys_by_alias(sm)
    doc = old(version)
    *first, last = (doc["plans"][c] for c in doc["cases"][case]["steps"])
    for step in first:
        code, text = _apply(step, aws, tmp_path)
        if code and TR.MADE_OTHERWISE in text:
            _by_hand(step, aws)
        else:
            assert code == 0, text
    if case == "fix":
        drift(sm.aws.world, last["bucket"])
    shutil.rmtree(UNDO.folder_for(sm.settings.state_dir), ignore_errors=True)
    aws.seen.clear()
    return sm, aws, tool, last


@pytest.mark.parametrize("version, case", ALL)
def test_an_old_plan_is_applied_or_refused_in_plain_words(made, version, case, tmp_path):
    sm, aws, _tool, doc = up_to(made, version, case, tmp_path)
    was = world(sm)
    code, text = _apply(doc, aws, tmp_path)
    if (version, case) in OTHERWISE:
        assert code == 1 and TR.MADE_OTHERWISE in text
        assert aws.writes() == [] and world(sm) == was
    else:
        assert code == 0, text
        assert len(aws.writes()) == len(doc["calls"]) and tidy(world(sm)) != tidy(was)


def _old_note(sm, version, case, which="note"):
    row = old(version)["cases"][case]
    folder = UNDO.folder_for(sm.settings.state_dir)
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    path = folder / row["note_name"]
    path.write_text(json.dumps({**row[which], "plan": old(version)["plans"][row["steps"][-1]]}))
    return path


@pytest.mark.parametrize("version, case", NOTES)
def test_an_old_undo_note_takes_its_apply_back(made, version, case, tmp_path):
    sm, aws, _tool, doc = up_to(made, version, case, tmp_path)
    was = tidy(world(sm))
    if (version, case) in OTHERWISE:
        _by_hand(doc, aws)
    else:
        assert _apply(doc, aws, tmp_path)[0] == 0
    path = _old_note(sm, version, case)
    left = world(sm)
    aws.seen.clear()
    code, text = run(["undo", path.name, "--apply", "--confirm", doc["bucket"]], aws)
    if case in NO_WAY:
        assert code == 1 and NO_WAY[case] in text and aws.writes() == [] and world(sm) == left
        return
    assert code == 0, text
    now = tidy(world(sm))
    if case in MADE_AGAIN:
        was[MADE_AGAIN[case]] = todays_mark(was[MADE_AGAIN[case]])
    for part in was:
        assert f"/{part}" in LEFT.values() or now[part] == was[part], part


def test_a_bucket_made_from_the_first_version_s_plan_is_taken_back(made, tmp_path):
    """0.1.0 wrote no folder in its rules; the bucket was made and then called not as planned."""
    sm, aws, _tool, doc = up_to(made, "0.1.0", "create", tmp_path)
    assert "prefix" not in doc["expected"]["lifecycle"]["expire-objects"]
    code, text = _apply(doc, aws, tmp_path)
    assert code == 0 and "differs" not in text, text
    [note] = UNDO.folder_for(sm.settings.state_dir).glob("*.json")
    code, text = run(["undo", note.name, "--apply", "--confirm", doc["bucket"]], aws)
    assert code == 0, text
    assert doc["bucket"] not in sm.aws.world.buckets


@pytest.mark.parametrize("version", [v for v, c in NOTES if c == "change"])
def test_an_old_note_of_a_killed_apply_is_settled_and_taken_back(made, version, tmp_path):
    """The tool was stopped in the middle of an apply, then upgraded."""
    sm, aws, tool, doc = up_to(made, version, "change", tmp_path)
    was = tidy(world(sm))
    first = Plan.from_dict(doc).calls[0]
    getattr(aws.client(first.service, doc["region"]), method_name(first.operation))(**first.parameters)
    path = _old_note(sm, version, "change", "cut")
    os.utime(path, (NOW.timestamp() - 7200,) * 2)
    tool.needs(PERSON, "someone")       # any page looks for applies that were cut short
    [note] = UNDO.settle(path.parent, lambda: NOW.timestamp()) or [json.loads(path.read_text())]
    assert note["status"] == "stopped" and [c["made"] for c in note["calls"]] == ["yes", "unknown"]
    code, text = run(["undo", path.name, "--apply", "--confirm", doc["bucket"]], aws)
    assert code == 0, text
    assert tidy(world(sm)) == was


@pytest.mark.parametrize("version", VERSIONS)
def test_a_plan_the_old_service_showed_is_applied_by_the_new_one(made, version):
    """The service is upgraded between the look at a plan and Apply."""
    sm, _aws, tool = made()
    doc = old(version)["plans"][old(version)["cases"]["create"]["steps"][0]]
    tool.state.remember_preview(doc["checksum"])        # previewed.json, in the same form since 12-18
    assert tool.apply({"plan": doc, "confirm": None}, PERSON)["status"] == "done"
    assert doc["bucket"] in sm.aws.world.buckets


# ------------------------------------------------------------ which words

def test_a_bucket_that_did_change_is_still_said_to_have_changed(made, tmp_path):
    sm, aws, _tool, doc = up_to(made, "0.6.0", "notify", tmp_path)
    tagging = sm.aws.world.buckets[doc["bucket"]]["config"]
    tagging["cors"] = {"CORSRules": []}
    sm, aws, _tool, doc = up_to(lambda: made("b"), "2026-12-19", "cors-on", tmp_path)
    aws.s3(doc["region"]).put_bucket_cors(Bucket=doc["bucket"], ExpectedBucketOwner=doc["account_id"], CORSConfiguration={
        "CORSRules": [{"AllowedMethods": ["GET"], "AllowedOrigins": ["https://other.example.com"]}]})
    code, text = _apply(doc, aws, tmp_path)
    assert code == 1 and "changed after the plan was made" in text and "an earlier version" not in text


def _plan(**changes):
    call = Call("PutBucketCors", {"Bucket": "b", "X": 1}, "Let browsers on 1 website(s) read")
    return replace(Plan("b", "us-east-1", "111122223333", {}, (call,), {"cors": [1]}, action="cors",
                        before={"cors": [], "tags": {"a": "1"}}), **changes)


def test_what_counts_as_the_same_plan():
    plan = _plan()
    call = plan.calls[0]
    check_again(_plan(calls=(replace(call, purpose="Let browsers on 1 website read"),)), plan)      # said otherwise, the same call
    ends = Call("DeleteBackupSelection", {"SelectionId": "s1"}, "stop backing up ['arn:aws:s3:::b']", "backup")
    check_again(_plan(calls=(replace(ends, purpose="stop backing up b"),)), _plan(calls=(ends,)))
    with pytest.raises(MadeOtherwise):      # the IDs do not show whose backups end: the words must be for the same bucket
        check_again(_plan(calls=(replace(ends, purpose="stop backing up other"),)), _plan(calls=(ends,)))
    more = {"cors": [], "tags": {"a": "1"}, "owner": None}
    for now in (_plan(calls=(replace(call, parameters={"Bucket": "b", "X": 2}),)), _plan(calls=()),
                _plan(expected={"cors": [2]}), _plan(before=more)):
        with pytest.raises(MadeOtherwise):
            check_again(now, plan)
    check_again(_plan(before=more), plan, before=False)
    for before in ({"cors": [], "tags": {"a": "2"}}, {"cors": [1], "tags": {"a": "1"}}, {**more, "cors": [3]}):
        with pytest.raises(ValueError) as e:
            check_again(_plan(before=before), plan)
        assert not isinstance(e.value, MadeOtherwise)


def _sealed(**changes):
    doc = old("0.6.0")["plans"][old("0.6.0")["cases"]["change"]["steps"][-1]]
    return kit.seal({k: v for k, v in {**doc, **changes}.items() if k != "checksum"})


@pytest.mark.parametrize("changes, words", [
    ({"version": 2}, "made by a newer tw-s3, in a format this one does not read (format 2); make the plan again with this tw-s3, "
                     "or upgrade it"),
    ({"version": 0}, "made by an earlier tw-s3, in a format this one does not read (format 0); make the plan again"),
    ({"action": "old-kind"}, "this tw-s3 does not make this kind of plan (old-kind): another version made the file"),
])
def test_a_plan_of_another_version_is_refused_with_a_way_on(made, changes, words, tmp_path):
    _sm, aws, _tool = made()
    doc = _sealed(**changes)
    with pytest.raises(PlanError):
        Plan.from_dict(doc)
    code, text = _apply(doc, aws, tmp_path)
    assert code == 1 and words in text and aws.seen == []


# ------------------------------------------------------------ readings

PAGES = ("overview", "overview/charts", "buckets", "regions", "tables", "accounts")


def upgraded(make, version):
    """The service on a state folder the old version left."""
    sm, aws, _tool = make()
    folder = Path(sm.settings.state_dir)
    for p in folder.glob("*.json"):
        p.unlink()
    for name, doc in old(version)["state"].items():
        (folder / name).write_text(json.dumps(doc))
    return sm, folder, BucketsTool(sm.settings, aws, State(folder, clock=lambda: NOW.timestamp()), clock=lambda: NOW.timestamp())


@pytest.mark.parametrize("version", READINGS)
def test_old_readings_open_every_page_and_command(made, version, monkeypatch):
    sm, folder, tool = upgraded(made, version)
    json.dumps([tool.status(), tool.needs(PERSON, "someone"), tool.agents()])
    first = old(version)["state"]["last-check.json"]["result"]["buckets"][0]["bucket"]
    for page in (*PAGES, f"buckets/{first}", f"buckets/{first}/storage", f"buckets/{first}/access"):
        assert tool.page(page, {}, PERSON), page
    assert first in json.dumps(tool.page("buckets", {}, PERSON))
    for command in ("doctor", "sizes", "tips", "reads", "history"):
        out, err = io.StringIO(), io.StringIO()
        assert main([command, "--json"], aws=sm.aws, out=out, err=err) in (0, 1, 3), err.getvalue()
        assert json.loads(out.getvalue()), command


@pytest.mark.parametrize("version", READINGS)
def test_nothing_in_old_readings_is_lost(made, version):
    _sm, folder, _tool = upgraded(made, version)
    was, state = old(version)["state"], State(folder, clock=lambda: NOW.timestamp())

    def same_as_written():
        check = state.last_check()
        assert check["at"] == was["last-check.json"]["at"]
        assert [(b["bucket"], b["region"], b["status"]) for b in check["result"]["buckets"]] == [
            (b["bucket"], b["region"], b["status"]) for b in was["last-check.json"]["result"]["buckets"]]
    same_as_written()
    assert state.snoozes() == {k: v for k, v in was["snoozed.json"].items() if k != SNOOZED_AT}
    assert state.snoozed("differs:chen-li-dev-use1-a9r4") and state.snoozed("needs:made-up")
    assert state.local_activity() == was.get("activity.json", [])
    if "stats.json" in was:
        assert set(state.stats()["stats"]["per_bucket"]) == set(was["stats.json"]["stats"]["per_bucket"])
    if "request-metrics.json" in was:
        assert state.metrics_on() == was["request-metrics.json"]
    days = {b: e["days"] for b, e in was.get("history.json", {"buckets": {}})["buckets"].items()}
    assert {b: e["days"] for b, e in History(folder).read()["buckets"].items()} == days
    # The new version's first writes keep what was there.
    state.add_activity("Made a change", "ok")
    state.snooze("another:item", "next-check")
    assert state.local_activity()[:-1] == was.get("activity.json", []) and len(state.snoozes()) == len(was["snoozed.json"]) + 1 - (
        SNOOZED_AT in was["snoozed.json"])
    History(folder).merge({"new-bucket": {"2026-12-15": [1, 1, 0.02]}})
    after = History(folder).read()["buckets"]
    assert all(after[b]["days"] == d for b, d in days.items()) and "new-bucket" in after
    same_as_written()
