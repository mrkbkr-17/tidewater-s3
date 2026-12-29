"""A saved plan edited by hand, swapped between buckets or applied again later is refused,
for every kind of plan. Three doors: the checksum finds any edit; a file whose checksum was
worked out again is refused when its parts do not belong together (sealed.py), before AWS is asked, or at the latest when
apply plans it again, before any change; and a plan that was made once is not made again, even when the change was
taken back. With stand-in AWS (sample mode's made-up account). Offline: boto3 and the network fail the tests."""

from __future__ import annotations

import copy
import json
import os
import shutil
from dataclasses import replace

import pytest
from tidewater_s3 import sealed as SEALED
from tidewater_s3 import undo as UNDO
from tidewater_s3 import undo_name as UNDO_NAME
from tidewater_s3.apply import apply_plan
from tidewater_s3.change import SETTING_CALLS
from tidewater_s3.plan import ACTIONS, Call, Plan, PlanError
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.sample import ACCOUNT
from tidewater_toolkit import plan as kit

from test_partial_failure_replay import (CASES, CHEN, CRM, NEW, PERSON, _apply_first, apply, failed_half_way,  # noqa: F401
                                         made, no_aws, notes, plan, run, world)
from test_undo_file import MORE, undo

EXPORTS = "exports-dev-use1-t3st"
ALL = {**{k: (s, b) for k, (s, b, _ops) in CASES.items()}, **MORE,
       "lens": (None, {"action": "lens", "on": True}),
       "delete": (_apply_first({"action": "create", "fields": NEW}), {"action": "delete", "bucket": EXPORTS})}
# Kinds apply plans again from the bucket as it is, and compares whole; sealed.CALLS holds the others.
PLANNED_AGAIN = {"grant", "revoke", "notify", "backup", "cors", "tiering", "inventory", "replicate", "lens",
                 "access-point", "network", "scan", "tables"}


class NoAws:
    """Any question to AWS, even who is signed in, fails the test."""

    def __getattr__(self, name):
        raise AssertionError(f"asked AWS ({name})")


def ready(make, case, name="a"):
    """The case up to its plan: (sample, aws, tool, the plan as the file holds it)."""
    setup, body = ALL[case]
    sm, aws, tool = make(name)
    if setup:
        setup(tool)
    doc = plan(tool, body)
    if case == "lens" and not doc["plan"]["calls"]:     # on already in the sample
        doc = plan(tool, {"action": "lens", "on": False})
    assert doc["plan"]["calls"]
    shutil.rmtree(UNDO.folder_for(sm.settings.state_dir), ignore_errors=True)      # the setup's own notes
    aws.seen.clear()
    return sm, aws, tool, doc["plan"]


def save(tmp_path, doc, name="plan.json"):
    f = tmp_path / name
    f.write_text(json.dumps(doc))
    return f


def apply_file(f, aws, *more):
    doc = json.loads(f.read_text())
    return run(["apply", str(f), "--confirm", str(doc["bucket"]), *more], aws)


def resealed(doc, **changes):
    """The plan edited, with a checksum that fits again: what somebody who knows how it is made could write."""
    return kit.seal({k: v for k, v in {**copy.deepcopy(doc), **changes}.items() if k != "checksum"})


def edits(value, path=()):
    """Every place in a plan, with another value of the same kind there."""
    if isinstance(value, dict):
        for k, v in value.items():
            yield from edits(v, (*path, k))
        yield (*path, "added by hand"), "x"
    elif isinstance(value, list):
        for i, v in enumerate(value):
            yield from edits(v, (*path, i))
        if value:
            yield path, value[:-1]
    else:
        yield path, (not value if isinstance(value, bool) else value + 1 if isinstance(value, int) else f"{value or ''}x")


def edited(doc, path, value):
    doc = copy.deepcopy(doc)
    at = doc
    for key in path[:-1]:
        at = at[key]
    at[path[-1]] = value
    return doc


def test_every_kind_of_plan_is_covered():
    assert {b["action"] for _s, b in ALL.values()} == set(ACTIONS)
    assert set(SEALED.CALLS) | PLANNED_AGAIN == set(ACTIONS) and not set(SEALED.CALLS) & PLANNED_AGAIN
    assert SEALED.CALLS["change"] == set(SETTING_CALLS.values())


# ------------------------------------------------------------ edited by hand

@pytest.mark.parametrize("case", ALL)
def test_any_edit_by_hand_is_refused(made, case, tmp_path):
    _sm, _aws, _tool, doc = ready(made, case)
    assert Plan.from_dict(copy.deepcopy(doc)).checksum == doc["checksum"]
    tried = 0
    for path, value in edits(doc):
        with pytest.raises(PlanError):
            Plan.from_dict(edited(doc, path, value))
            pytest.fail(f"{path} changed to {value!r} was let through")
        tried += 1
    assert tried > 20
    # On the command line, before AWS is asked even who is signed in.
    for path, value in ((("bucket",), CRM if doc["bucket"] != CRM else CHEN), (("calls",), []),
                        (("calls", 0, "parameters", "added by hand"), "x"), (("calls", 0, "added by hand"), "x")):
        code, text = apply_file(save(tmp_path, edited(doc, path, value)), NoAws())
        assert code == 1 and "the plan file was changed after it was made" in text, text


def test_a_number_for_a_name_is_an_edit(made):
    """Reading turns it into text, and the checksum was worked out over the text: let through before."""
    _sm, _aws, _tool, doc = ready(made, "limit-on")
    twelve = resealed(doc, created_by="12")
    with pytest.raises(PlanError, match="changed after it was made"):
        Plan.from_dict({**twelve, "created_by": 12})


# ------------------------------------------------------------ swapped between buckets, the checksum worked out again

def swapped(doc):
    """The plan with another bucket's name: in its calls, at its top, and everywhere."""
    other = CRM if doc["bucket"] != CRM else CHEN

    def put(part):
        return json.loads(json.dumps(part).replace(doc["bucket"], other))
    return {"its calls": resealed(doc, calls=put(doc["calls"])), "its name": resealed(doc, bucket=other),
            "both": resealed(put(doc))}


@pytest.mark.parametrize("case", ALL)
def test_a_plan_swapped_to_another_bucket_changes_nothing(made, case, tmp_path):
    sm, aws, _tool, doc = ready(made, case)
    was = world(sm)
    for what, bad in swapped(doc).items():
        if bad == doc or (what == "both" and doc["request"].get("do") == "new"):
            continue        # its calls name no bucket; or a plan for a new table bucket of that name, whole in itself
        if what == "both" and case == "metrics-off":
            continue        # whole in itself too: request metrics are on there, and turning them off holds nothing else
        if what == "both" and doc.get("action", "create") == "create":
            continue        # a new bucket's plan under another name: that name is taken, tested below
        code, text = apply_file(save(tmp_path, bad), aws)
        assert code == 1, (what, text)
        assert aws.writes() == [] and world(sm) == was and notes(sm) == [], (what, text)


@pytest.mark.parametrize("case", [c for c, (_s, b) in ALL.items() if b["action"] in SEALED.CALLS])
def test_calls_for_another_bucket_are_refused_before_aws_is_asked(made, case, tmp_path):
    """Found by this job: a change, adopt, fix, empty, limit, lock, metrics or delete plan whose calls named another bucket
    had its own bucket checked, then changed (or deleted) the other."""
    _sm, _aws, _tool, doc = ready(made, case)
    for what in ("its calls", "its name"):
        code, text = apply_file(save(tmp_path, swapped(doc)[what]), NoAws())
        assert code == 1 and "call is for another bucket" in text, text


def test_a_delete_plan_never_deletes_another_bucket(made):
    sm, aws, _tool, doc = ready(made, "delete")
    sm.aws.world.buckets["other-empty-bucket"] = copy.deepcopy(sm.aws.world.buckets[EXPORTS])
    good = Plan.from_dict(doc)
    bad = replace(good, calls=(Call("DeleteBucket", {**good.calls[0].parameters, "Bucket": "other-empty-bucket"}, "x"),))
    result = apply_plan(bad, aws.s3(good.region), ACCOUNT, confirm=EXPORTS, settings=sm.settings)   # handed over in a program
    assert result.status == "refused" and "do not belong together" in result.message
    assert "other-empty-bucket" in sm.aws.world.buckets and aws.writes() == []


def test_a_new_buckets_plan_under_a_taken_name_is_refused(made, tmp_path):
    sm, aws, _tool, doc = ready(made, "create")
    was = world(sm)
    code, text = apply_file(save(tmp_path, swapped(doc)["both"]), aws)
    assert code == 1 and "already exists" in text
    assert aws.writes() == [] and world(sm) == was


def test_another_accounts_calls_are_refused(made, tmp_path):
    _sm, _aws, _tool, doc = ready(made, "change")
    calls = json.loads(json.dumps(doc["calls"]).replace(ACCOUNT, "444455556666"))
    code, text = apply_file(save(tmp_path, resealed(doc, calls=calls)), NoAws())
    assert code == 1 and "call is for another AWS account" in text


S3 = {"service": "s3", "purpose": "x"}
PAUSE = {**S3, "operation": "PutBucketVersioning",
         "parameters": {"Bucket": CRM, "VersioningConfiguration": {"Status": "Suspended"}}}
OPEN = {**S3, "operation": "PutPublicAccessBlock", "parameters": {"Bucket": CRM, "PublicAccessBlockConfiguration": {
    "BlockPublicAcls": True, "IgnorePublicAcls": True, "BlockPublicPolicy": False, "RestrictPublicBuckets": True}}}
METRICS = {**S3, "operation": "PutBucketMetricsConfiguration", "parameters": {"Bucket": CRM, "Id": "EntireBucket"}}
KEY = {"service": "kms", "purpose": "x", "operation": "PutKeyPolicy", "parameters": {"KeyId": "k", "Policy": "{}"}}


@pytest.mark.parametrize("call, words", [
    (PAUSE, "its PutBucketVersioning call turns a guardrail off"),
    (OPEN, "its PutPublicAccessBlock call turns a guardrail off"),
    (METRICS, "this kind of plan never makes a PutBucketMetricsConfiguration call"),
    (KEY, "this kind of plan never makes a PutKeyPolicy call"),
    (None, "it makes the PutBucketTagging call twice"),
])
def test_a_call_added_to_a_plan_is_refused_before_aws_is_asked(made, tmp_path, call, words):
    _sm, _aws, _tool, doc = ready(made, "change")
    bad = resealed(doc, calls=[*doc["calls"], call or doc["calls"][0]])
    code, text = apply_file(save(tmp_path, bad), NoAws())
    assert code == 1 and words in text, text


# ------------------------------------------------------------ applied again later

AGAIN = "this plan was already applied"


@pytest.mark.parametrize("case", ALL)
def test_a_plan_file_is_made_once(made, case, tmp_path):
    """Again straight away, and again once the change was taken back (the bucket is then as the plan found it)."""
    sm, aws, _tool, doc = ready(made, case)
    f = save(tmp_path, doc)
    code, text = apply_file(f, aws)
    assert code == 0, text
    [note] = notes(sm)
    was = world(sm)
    for more in ([], ["--resume"], ["--json"]):
        code, text = apply_file(f, NoAws(), *more)
        assert code == 1 and AGAIN in text and note.name.replace(ACCOUNT, "[redacted]") in text, text
    assert world(sm) == was and notes(sm) == [note]
    if undo(note, aws)[0] != 0:
        return                                  # a kind with no way back
    was, files = world(sm), notes(sm)
    aws.seen.clear()
    code, text = apply_file(f, NoAws())
    assert code == 1 and AGAIN in text, text
    assert world(sm) == was and notes(sm) == files


@pytest.mark.parametrize("fails", [False, True])
def test_an_undo_files_name_that_ends_in_digits_is_shown_whole(made, monkeypatch, tmp_path, fails):
    """In both messages that show it: a change that failed part-way, and a plan that was already applied."""
    digits, stem = "444455556666", UNDO_NAME.stem
    monkeypatch.setattr(UNDO_NAME, "stem", lambda *a: stem(*a)[:-12] + digits)
    _sm, aws, _tool, doc = ready(made, "create")
    f = save(tmp_path, doc)
    aws.fail = (3, "AccessDenied") if fails else None
    code, text = apply_file(f, aws)
    [note] = notes(_sm)
    assert note.name.endswith(f"-{digits}.json") and (code != 0) == fails
    if not fails:
        code, text = apply_file(f, NoAws())
        assert code == 1 and AGAIN in text
    assert note.name in text, text


@pytest.mark.parametrize("case", ["change", "grant", "limit-on", "cors-on"])
def test_the_same_plan_made_again_applies(made, case, tmp_path):
    """Its checksum is the old one's, as nothing differs: the file's time tells a new plan from an old file."""
    sm, aws, tool, doc = ready(made, case)
    f = save(tmp_path, doc)
    assert apply_file(f, aws)[0] == 0
    [note] = notes(sm)
    assert undo(note, aws)[0] == 0
    again = plan(tool, ALL[case][1])["plan"]
    assert again["checksum"] == doc["checksum"]
    code, text = apply_file(Plan.from_dict(again).write(f), aws)
    assert code == 0, text


def test_a_plan_made_without_the_account_is_made_once_too(made, tmp_path):
    sm, aws, _tool = made()
    shutil.rmtree(UNDO.folder_for(sm.settings.state_dir), ignore_errors=True)
    f = tmp_path / "p.json"
    code, text = run(["new", "--owner", "sales", "--environment", "dev", "--sensitivity", "internal", "--retention", "90",
                      "--offline", "--plan-file", str(f)], aws)
    assert code == 0 and kit.ACCOUNT_PLACEHOLDER in f.read_text(), text
    assert apply_file(f, aws)[0] == 0
    aws.seen.clear()
    code, text = apply_file(f, aws)
    assert code == 1 and AGAIN in text and aws.writes() == []


def test_a_half_made_bucket_is_still_finished_then_never_again(made, tmp_path):
    sm, aws, _tool, _before, doc, _answer = failed_half_way(made, "create", 3)
    f = save(tmp_path, doc["plan"])
    os.utime(f, (1, 1))
    code, text = apply_file(f, aws, "--resume")
    assert code == 0, text
    code, text = apply_file(f, NoAws(), "--resume")
    assert code == 1 and AGAIN in text


def test_a_plan_whose_first_call_was_refused_may_be_applied_again(made, tmp_path):
    sm, aws, _tool, doc = ready(made, "change")
    f = save(tmp_path, doc)
    aws.fail = (1, "AccessDenied")
    assert apply_file(f, aws)[0] != 0
    aws.fail = None
    code, text = apply_file(f, aws)
    assert code == 0, text


@pytest.mark.parametrize("case", ALL)
def test_the_service_makes_a_plan_once(made, case):
    sm, aws, tool, doc = ready(made, case)
    sent = {"plan": doc, "confirm": doc["bucket"]}
    assert tool.apply(copy.deepcopy(sent), PERSON)["status"] == "done"
    [note] = notes(sm)
    for back in (False, True):
        if back and undo(note, aws)[0] != 0:
            return
        was = world(sm)
        aws.seen.clear()
        with pytest.raises(PlanRefused) as e:
            tool.apply(copy.deepcopy(sent), PERSON)
        assert AGAIN in e.value.problems["plan"]
        assert aws.writes() == [] and world(sm) == was


def test_the_service_makes_the_same_plan_once_it_is_shown_again(made):
    sm, aws, tool, doc = ready(made, "limit-on")
    assert tool.apply({"plan": doc}, PERSON)["status"] == "done"
    [note] = notes(sm)
    assert undo(note, aws)[0] == 0
    again = plan(tool, ALL["limit-on"][1])
    assert again["plan"]["checksum"] == doc["checksum"]
    assert apply(tool, again)["status"] == "done"
