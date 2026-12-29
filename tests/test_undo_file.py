"""tw-s3 undo FILE: every kind of apply writes an undo file, and tw-s3 undo
plans and makes the way back from it. With stand-in AWS (sample mode's made-up account): apply, undo, and the account
is as it was; undo the undo, and it is as the apply left it; the same after an apply that failed half-way. A file that
is damaged, old, of another account, or out of date is refused in one plain line and nothing is changed. Offline:
boto3 and the network fail the tests."""

from __future__ import annotations

import copy
import io
import json
import shutil
import time
from dataclasses import replace
from pathlib import Path

import pytest

import tidewater_s3.cli as cli
from tidewater_s3 import undo as UNDO
from tidewater_s3.apply import apply_plan
from tidewater_s3.grants import plan_access
from tidewater_s3.plan import ACTIONS, Plan
from test_partial_failure_replay import (CAMPAIGNS, CASES, CHEN, CRM, GRANT, LEDGER, POINT, STEPS, _apply_first,  # noqa: F401
                                         apply, differences, failed_half_way, made, no_aws, notes, plan, run, world)

QUEUE = "arn:aws:sqs:us-east-1:111122223333:incoming"
SITE = "https://app.example.com"
ANA = "person:111122223333:ana-ruiz"
LAKE = {"action": "tables", "fields": {"do": "new", "name": "web-lake", "region": "us-east-1", "owner": "web",
                                       "environment": "dev", "sensitivity": "internal", "namespaces": "a",
                                       "file_removal": "on"}}


def body(action, bucket=CHEN, **fields):
    return {"action": action, "bucket": bucket, "fields": fields}


def tables(**fields):
    return {"action": "tables", "fields": {"region": "us-east-1", **fields}}


def after(*bodies):
    def setup(tool):
        for b in bodies:
            _apply_first(b)(tool)
    return setup


CORS = body("cors", shape="read", origins=[SITE])
TIERS = body("tiering", choice="on", folder="raw", archive_days="90", deep_days="180")
DAILY = body("inventory", frequency="daily")
# Applies of one call, and more shapes of the others. id: (setup before it, the plan's body)
MORE = {
    "limit-on": (None, body("limit", limit_gb="500")),
    "limit-changed": (after(body("limit", limit_gb="500")), body("limit", limit_gb="900")),
    "limit-off": (after(body("limit", limit_gb="500")), body("limit", limit_gb="off")),
    "metrics-on": (None, {**body("metrics"), "on": True}),
    "metrics-off": (after({**body("metrics"), "on": True}), {**body("metrics"), "on": False}),
    "cors-on": (None, CORS),
    "cors-changed": (after(CORS), body("cors", shape="read-upload", origins=[SITE, "https://b.example.com"])),
    "cors-off": (after(CORS), body("cors", shape="off")),
    "tiering-on": (None, TIERS),
    "tiering-off": (after(TIERS), body("tiering", choice="off", folder="raw")),
    "inventory-on": (None, DAILY),
    "inventory-changed": (after(DAILY), body("inventory", frequency="weekly", versions="all")),
    "inventory-off": (after(DAILY), body("inventory", frequency="off")),
    "notify-queue": (None, body("notify", target=QUEUE, event="created", folder="incoming")),
    "notify-second": (after(body("notify", target=QUEUE, event="created", folder="incoming")),
                      body("notify", target=QUEUE, event="removed", folder="incoming")),
    "backup-changed": (None, body("backup", LEDGER, schedule="monthly", days="90")),
    "replicate-off": (after({**CASES["replicate"][1], "fields": {"destination": CASES["replicate"][1]["fields"]["destination"]}}),
                      body("replicate", destination="off")),
    "empty-stop": (after(body("empty")), body("empty", stop=True)),
    "change-everything": (None, body("change", CRM, owner="web", description="Made-up words", retention="400",
                                     add_folders=["landing=7"], tags={"Team": "blue"})),
    "scan-folder": (after(body("scan", CAMPAIGNS, choice="on")), body("scan", CAMPAIGNS, choice="on", folder="incoming")),
    "grant-on-point": (after(POINT), body("access-point", do="grant", point="chen-li-dev-team",
                                          principal=GRANT["fields"]["principal"], mode="read")),
    "grant-person": (None, body("grant", principal=ANA, mode="read")),
    "grant-person-raised": (after(body("grant", principal=ANA, mode="read")), body("grant", principal=ANA, mode="read-write")),
    "tables-maintenance-off": (after(LAKE), {**tables(do="maintenance", choice="off"), "bucket": "web-lake"}),
    "tables-analytics-on": (None, tables(do="analytics", choice="on", region="eu-west-1")),
}
# No way back, and the words that say why.
NO_WAY = {
    "lock": "object lock can never be turned off again",
    "adopt": "taking an adoption back would loosen the bucket",
    "stop-managing": "only Tidewater's own tags were removed",
    "fix": "taking a repair back would loosen the bucket",
    "change-sensitivity": "confidential to internal would loosen the bucket",
}
ROUND = {**{k: (s, b) for k, (s, b, _ops) in CASES.items() if k not in NO_WAY}, **MORE}
# What an undo cannot put back, named in its plan: the key's statement, the started copy job.
LEFT = {"tables-new-kms": "/key_policies", "replicate": "/jobs"}


def check_record(path, action):
    note = json.loads(path.read_text())
    plan = Plan.from_dict(note["plan"])
    assert note["action"] == plan.action == action
    assert note["status"] == "done" and note["finished"] and note["undo"]
    assert note["before"] == plan.before
    assert plan.calls
    assert [(c["operation"], c["made"]) for c in note["calls"]] == [
        (call.operation, "yes") for call in plan.calls]


def done(make, case, name="a"):
    """The case applied with nothing failing: (sample, aws, tool, the world before, its undo file)."""
    setup, b = ROUND[case] if case in ROUND else CASES[case][:2]
    sm, aws, tool = make(name)
    if setup:
        setup(tool)
    shutil.rmtree(UNDO.folder_for(sm.settings.state_dir), ignore_errors=True)
    before = world(sm)
    doc = plan(tool, b)
    answer = apply(tool, doc)
    assert answer["status"] == "done", answer["result"]["message"]
    [path] = notes(sm)
    check_record(path, "change" if b["action"] == "storage" else b["action"])
    assert json.loads(path.read_text())["plan"]["checksum"] == doc["plan"]["checksum"]
    aws.seen.clear()
    return sm, aws, tool, before, path


def tidy(w):
    """The world without the ids AWS hands out: a backup or scan plan made again has a new one."""
    w = _full(copy.deepcopy(w))
    for part in ("backup_plans", "scans"):
        rows = w.get(part)
        rows = list(rows.values()) if isinstance(rows, dict) else list(rows or [])
        w[part] = sorted(json.dumps(_no_ids(r), sort_keys=True, default=str) for r in rows)
    return w


def _full(v):
    """Without empty settings: the sample keeps {} or [] where one was taken out, which reads as never set."""
    if isinstance(v, dict):
        return {k: f for k, f in ((k, _full(x)) for k, x in v.items()) if f not in ({}, [])}
    return [_full(x) for x in v] if isinstance(v, (list, tuple)) else v


def _no_ids(v):
    if isinstance(v, dict):
        return {k: _no_ids(x) for k, x in v.items() if not str(k).lower().endswith("id") and "arn" not in str(k).lower()}
    return [_no_ids(x) for x in v] if isinstance(v, list) else v


def undo(path, aws, *more):
    """tw-s3 undo FILE --apply, the bucket's name typed back."""
    name = json.loads(path.read_text())["bucket"]
    return run(["undo", str(path), "--apply", "--confirm", name, *more], aws)


def left(case, before, sm):
    return [d for d in differences(tidy(before), tidy(world(sm))) if not (case in LEFT and d.startswith(LEFT[case]))]


# ------------------------------------------------------------ the round trip

def test_every_kind_of_apply_is_covered():
    seen = {b["action"] for _s, b in ROUND.values()} | {CASES[c][1]["action"] for c in NO_WAY} | {"delete"}
    assert seen | {"lens"} == set(ACTIONS)       # lens and delete: their own tests below


@pytest.mark.parametrize("case", ROUND)
def test_undo_puts_the_account_back_and_can_itself_be_undone(made, case):
    sm, aws, _tool, before, path = done(made, case)
    applied = world(sm)
    code, text = run(["undo", str(path)], aws)                 # a dry run first
    assert code == 0 and "Dry run: nothing was changed in AWS." in text and "Takes back the apply of " in text, text
    assert aws.writes() == [] and world(sm) == applied and notes(sm) == [path]
    code, text = undo(path, aws)
    assert code == 0, text
    assert left(case, before, sm) == []
    again = [p for p in notes(sm) if p != path]                # the undo wrote its own undo file
    assert len(again) == 1, text
    if case.startswith(("create", "tables-new")):
        return                                                 # what it deleted cannot be brought back
    code, text = undo(again[0], aws)
    assert code == 0, text
    assert [d for d in differences(tidy(applied), tidy(world(sm))) if not (case in LEFT and d.startswith(LEFT[case]))] == []


@pytest.mark.parametrize("case, k", [p for p in STEPS if p.values[0] not in NO_WAY])
def test_undo_after_an_apply_that_failed_half_way(made, case, k):
    sm, aws, _tool, before, _doc, _answer = failed_half_way(made, case, k)
    [path] = notes(sm)
    code, text = undo(path, aws)
    if case == "tables-new-kms" and k == 2:      # only the key's statement was made: there is no table bucket
        assert code == 1 and "that apply left no table bucket web-lake" in text
        return
    assert code == 0, text
    assert left(case, before, sm) == []


def test_the_free_daily_report_round_trip(made):
    sm, aws, tool = made()
    first = plan(tool, {"action": "lens", "on": True})
    on = not first["plan"]["calls"]          # already on in the sample: turn it off instead
    before = world(sm)
    doc = plan(tool, {"action": "lens", "on": False}) if on else first
    assert apply(tool, doc)["status"] == "done"
    [path] = notes(sm)
    check_record(path, "lens")
    assert world(sm) != before
    code, text = undo(path, aws)
    assert code == 0, text
    assert differences(before, world(sm)) == []


@pytest.mark.parametrize("case", NO_WAY)
def test_no_way_back_is_said_plainly(made, case):
    sm, aws, _tool, _before, path = done(made, case)
    refused(path, aws, sm, NO_WAY[case])


def test_a_deletion_cannot_be_undone(made):
    sm, aws, _tool, _before, path = done(made, "create")
    assert undo(path, aws)[0] == 0
    gone = next(p for p in notes(sm) if p != path)
    check_record(gone, "delete")
    refused(gone, aws, sm, "a deleted bucket cannot be brought back")


# ------------------------------------------------------------ refusals

def refused(path, aws, sm, words, argv=()):
    """One plain line, exit 1, no write, no new undo file; the same words with --json."""
    aws.seen.clear()
    was, files = world(sm), notes(sm)
    try:
        name = json.loads(path.read_text())["bucket"]
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        name = CHEN
    for extra in ([], ["--json"]):
        code, text = run(["undo", str(path), "--apply", "--confirm", name, *argv, *extra], aws)
        said = json.loads(text)["message"] if extra else text
        assert code == 1, text
        assert words in said, said
        assert len(said.strip().splitlines()) == 1 and "Traceback" not in said
        if extra:
            assert json.loads(text)["error"] == "refused"
    assert aws.writes() == [] and world(sm) == was and notes(sm) == files


DAMAGE = {
    "empty": lambda raw, doc: "",
    "cut short": lambda raw, doc: raw[: len(raw) // 2],
    "not text": lambda raw, doc: b"\xff\xfe\x00",
    "a list": lambda raw, doc: "[]",
    "nested too deep": lambda raw, doc: "[" * 200_000,
    "no version": lambda raw, doc: {k: v for k, v in doc.items() if k != "version"},
    "no plan": lambda raw, doc: {k: v for k, v in doc.items() if k != "plan"},
    "no calls": lambda raw, doc: {k: v for k, v in doc.items() if k != "calls"},
    "no start": lambda raw, doc: {**doc, "started": "yesterday"},
    "a changed plan": lambda raw, doc: {**doc, "plan": {**doc["plan"], "bucket": CRM}},
    "a changed before": lambda raw, doc: {**doc, "before": {**doc["before"], "tags": {}}},
    "a changed before in both": lambda raw, doc: {**doc, "before": {}, "plan": {**doc["plan"], "before": {}}},
    "another bucket": lambda raw, doc: {**doc, "bucket": CRM},
    "another action": lambda raw, doc: {**doc, "action": "cors"},
    "other calls": lambda raw, doc: {**doc, "calls": [{"operation": "DeleteBucket", "made": "yes"}]},
    "an unknown outcome": lambda raw, doc: {**doc, "status": "perhaps"},
    "a call neither made nor not": lambda raw, doc: {**doc, "calls": [{**c, "made": "maybe"} for c in doc["calls"]]},
}


@pytest.mark.parametrize("damage", DAMAGE)
def test_a_damaged_file_is_refused(made, damage):
    sm, aws, _tool, _before, path = done(made, "limit-on")
    raw = path.read_text()
    bad = DAMAGE[damage](raw, json.loads(raw))
    path.write_bytes(bad if isinstance(bad, bytes) else (bad if isinstance(bad, str) else json.dumps(bad)).encode())
    refused(path, aws, sm, "the undo file is damaged")


def rewritten(path, **changes):
    path.write_text(json.dumps({**json.loads(path.read_text()), **changes}))
    return path


def test_old_new_and_other_files_are_refused(made, tmp_path):
    sm, aws, _tool, _before, path = done(made, "limit-on")
    note = json.loads(path.read_text())
    refused(rewritten(path, version=0), aws, sm, "in an old format (0) this version does not read")
    refused(rewritten(path, version=2), aws, sm, "written by a newer tw-s3 (format 2); upgrade tw-s3")
    refused(rewritten(path, version=1, kind="something/else"), aws, sm, "that is not an undo file of this tool")
    refused(rewritten(path, **{**note, "action": "old-kind", "plan": {**note["plan"], "action": "old-kind"}}), aws, sm,
            "of a kind of apply (old-kind) this version does not make")
    plan_file = tmp_path / "plan.json"
    plan_file.write_text(json.dumps(note["plan"]))
    refused(plan_file, aws, sm, "that is a plan file, not an undo file; make it with tw-s3 apply")
    refused(tmp_path / "nowhere.json", aws, sm, "there is no undo file")
    refused(tmp_path, aws, sm, "is a folder; name one undo file in it")


def test_a_file_that_cannot_be_used_is_refused_before_aws_is_asked(made, tmp_path):
    made()

    class NoAws:
        def __getattr__(self, name):
            raise AssertionError(f"asked AWS ({name})")
    bad = tmp_path / "bad.json"
    bad.write_text("{")
    code, text = run(["undo", str(bad)], NoAws())
    assert code == 1 and "damaged" in text


def test_another_accounts_file_is_refused(made):
    sm, aws, _tool, _before, path = done(made, "limit-on")
    aws.account_id = lambda: "444455556666"
    refused(path, aws, sm, "made in another AWS account; sign in to that account")


def test_an_apply_that_changed_nothing_or_still_runs_is_refused(made):
    sm, aws, tool, before, path = done(made, "limit-on")
    note = json.loads(path.read_text())
    nothing = [{**c, "made": "failed"} for c in note["calls"]]
    refused(rewritten(path, status="failed", calls=nothing), aws, sm, "that apply changed nothing")
    running = [{**c, "made": "no"} for c in note["calls"]]
    now = UNDO._iso(time.time())
    refused(rewritten(path, status="applying", calls=running, started=now), aws, sm, "may still be running")
    # Killed long ago with no outcome written: what it made is found by reading the bucket.
    code, text = undo(rewritten(path, started="2026-12-01T10:00:00Z"), aws)
    assert code == 0 and "apply that did not finish" in text, text
    assert left("limit-on", before, sm) == []


def test_an_out_of_date_file_never_overwrites_a_later_change(made):
    sm, aws, tool, before, first = done(made, "limit-on")
    assert apply(tool, plan(tool, body("limit", limit_gb="900")))["status"] == "done"
    second = next(p for p in notes(sm) if p != first)
    refused(first, aws, sm, "out of date: changed since that apply: tags. Undo the later apply first")
    assert undo(second, aws)[0] == 0 and undo(first, aws)[0] == 0       # newest first, each as it was
    assert left("limit-on", before, sm) == []


def test_undoing_twice_says_there_is_nothing_to_undo(made):
    sm, aws, _tool, _before, path = done(made, "cors-on")
    assert undo(path, aws)[0] == 0
    refused(path, aws, sm, "everything is already as it was before that apply")


def test_a_change_that_also_repaired_the_bucket_leaves_the_repair(made):
    sm, aws, tool = made()
    sm.aws.world.buckets[CHEN]["config"]["versioning"] = {"Status": "Suspended"}
    assert apply(tool, plan(tool, body("change", description="Made-up")))["status"] == "done"
    [path] = notes(sm)
    code, text = undo(path, aws)
    assert code == 0 and "Not as before that apply, but as the recipe says: versioning" in text, text
    assert sm.aws.world.buckets[CHEN]["config"]["versioning"]["Status"] == "Enabled"


def test_a_grant_on_a_point_and_one_taken_back_name_the_other_command_not_a_new_point(made):
    """The note's first line after a grant on a point read "Add the point again", as after a removed point (seen on the
    sample's own page). The command it names now is the one tw-s3 undo
    plans."""
    sm, aws, tool = made()
    after(POINT)(tool)
    who = GRANT["fields"]["principal"]
    for do, other in (("grant", "revoke"), ("revoke", "grant")):
        if do == "revoke":       # the undo above took the grant back: given again, to be taken back by a revoke
            assert apply(tool, plan(tool, body("access-point", do="grant", point="chen-li-dev-team", principal=who, mode="read")))["status"] == "done"
        shutil.rmtree(UNDO.folder_for(sm.settings.state_dir))
        assert apply(tool, plan(tool, body("access-point", do=do, point="chen-li-dev-team", principal=who, mode="read")))["status"] == "done"
        [path] = notes(sm)
        first = json.loads(Path(path).read_text())["undo"][0]
        assert first == f"Take it back with tw-s3 {other} {CHEN} {who} read --access-point chen-li-dev-team --apply.", first
        code, text = undo(path, aws)
        assert code == 0 and "chen-li-dev-team" in text, text


def test_the_samples_own_notes_never_say_add_the_point_again(made):
    """The sample seeds a point and a grant on it; nothing it seeds removes a point."""
    from tidewater_s3.sample import Sample
    from tidewater_s3.settings import Settings
    sm = Sample(Settings())
    try:
        lines = [json.loads(p.read_text())["undo"][0] for p in sorted(Path(UNDO.folder_for(sm.settings.state_dir)).glob("*.json"))]
    finally:
        sm.close()
    assert lines and not [x for x in lines if "again" in x and "point" in x], lines
    assert sum("--access-point sales-finance --apply." in x for x in lines) == 1, lines


def test_a_removed_points_grants_are_named(made):
    sm, aws, tool = made()
    after(POINT, MORE["grant-on-point"][1])(tool)
    shutil.rmtree(UNDO.folder_for(sm.settings.state_dir))
    assert apply(tool, plan(tool, CASES["access-point-remove"][1]))["status"] == "done"
    [path] = notes(sm)
    code, text = undo(path, aws)
    who = GRANT["fields"]["principal"]
    assert code == 0 and f"tw-s3 grant {CHEN} {who} read --access-point chen-li-dev-team --apply" in text, text


def test_hand_made_cors_rules_are_not_guessed(made):
    sm, aws, tool = made()
    sm.aws.world.buckets[CHEN]["config"]["cors"] = {"CORSRules": [{"AllowedMethods": ["GET"], "AllowedOrigins": ["*"]}]}
    found = plan(tool, CORS)
    assert found["plan"]["before"]["cors"]
    assert apply(tool, found)["status"] == "done"
    refused(notes(sm)[0], aws, sm, "replaced CORS rules made by hand")


def test_access_given_to_several_people_names_each_command(made):
    sm, aws, _tool = made()
    ben = ANA.replace("ana-ruiz", "ben-okoro")
    many = plan_access(aws.s3, "111122223333", sm.settings, CHEN, [ANA, ben], "read")
    assert apply_plan(many, aws.s3(many.region), "111122223333", settings=sm.settings).status == "done"
    [path] = notes(sm)
    account = aws.account_id()
    expected = f"run each with --apply: tw-s3 revoke {CHEN} {ANA} read, then tw-s3 revoke {CHEN} {ben} read"
    refused(path, aws, sm, expected.replace(account, "[redacted]"))


def test_settings_changed_since_are_refused_when_the_way_back_is_not_exact(made, monkeypatch):
    sm, aws, _tool, _before, path = done(made, "cors-off")
    other = replace(sm.settings, cors_max_age_seconds=sm.settings.cors_max_age_seconds + 60)
    monkeypatch.setattr(cli.LAST_GOOD, "load", lambda p=None, **k: (other, "", []))
    refused(path, aws, sm, "it cannot be put back exactly as it was (cors)")


# ------------------------------------------------------------ the command

def test_the_name_is_typed_back_where_the_plan_needs_it(made):
    sm, aws, _tool, _before, path = done(made, "create")
    code, text = run(["undo", str(path)], aws)
    assert code == 0 and "Add --apply and --confirm with the bucket name." in text
    code, text = run(["undo", str(path), "--apply"], aws)
    assert code == 1 and "Give --confirm" in text and aws.writes() == []


def test_a_file_by_its_name_and_a_saved_plan(made, tmp_path):
    sm, aws, _tool, before, path = done(made, "limit-on")
    saved = tmp_path / "back.json"
    for name in (path.name, path.stem, f"undo/{path.name}"):
        assert run(["undo", name, "--plan-file", str(saved)], aws)[0] == 0
    code, text = run(["apply", str(saved)], aws)
    assert code == 0, text
    assert left("limit-on", before, sm) == []


def test_json_is_one_plan_document(made):
    _sm, aws, _tool, _before, path = done(made, "limit-on")
    code, text = run(["undo", str(path), "--json"], aws)
    doc = json.loads(text)
    assert code == 0 and doc["status"] == "planned" and doc["plan"]["action"] == "limit"


def test_request_numbers_undone_show_on_the_pages(made):
    sm, aws, _tool, _before, path = done(made, "metrics-on")
    assert CHEN in sm.state.metrics_on()
    assert undo(path, aws)[0] == 0
    assert CHEN not in sm.state.metrics_on()
