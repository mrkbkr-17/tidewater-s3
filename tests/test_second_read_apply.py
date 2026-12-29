"""Attacks on the one way of making a change (_Making in apply.py) and of making a role (_plan_a_role in setup.py), written by
a second reader. Each says what must never happen, for every kind of plan, where test_every_way_of_change.py holds what is
said today: nothing is sent after a call that was refused, lost or cut short; an apply that is cut short never leaves a
note that says done; nothing is sent when the plan no longer fits; a role somebody else changed is not written over.
Made-up account; offline."""

from __future__ import annotations

import json

import pytest
from test_every_way_of_change import BODIES, CHEN, Case, Watched
from test_partial_failure_replay import NOW, PERSON, WRITES, _sample
from test_partial_failure_replay import no_aws  # noqa: F401  (a fixture)
from test_setup_roles_one_way import ACCOUNT, OTHER, ROLES, Iam, _right

from tidewater_s3 import setup as SETUP
from tidewater_s3 import undo as UNDO
from tidewater_s3.apply import apply_plan
from tidewater_s3.web import BucketsTool
from tidewater_toolkit.serve import HttpError


def _notes(case):
    return [json.loads(p.read_text(encoding="utf-8")) for p in UNDO.folder_for(case.sm.settings.state_dir).glob("*.json")]


def _sent(aws):
    return [name for _service, _region, name, _params in aws.log if name.startswith(WRITES)]


class CutShort(Watched):
    """The process is stopped (Ctrl-C, a restart) while the K-th change is under way. on_disk: the notes at each change, as a
    power cut would leave them."""

    def __init__(self, case, which):
        super().__init__(case.sm.aws, ("done", 0))
        self.case, self.which, self.on_disk = case, which, []

    def trouble(self, name):
        super().trouble(name)
        if name.startswith(WRITES):
            self.on_disk.append(_notes(self.case))
            if self.writes == self.which:
                raise KeyboardInterrupt
        return False


def _apply(case, aws, **more):
    return apply_plan(case.plan, aws.client("s3", case.plan.region), case.sm.aws.account_id(), settings=case.tool.s,
                      sleep=lambda _s: None, confirm=case.confirm, kms_for=lambda r: aws.client("kms", r),
                      target_for=aws.client, **more)


@pytest.fixture(params=BODIES)
def case(request, no_aws, tmp_path):  # noqa: F811
    made = Case(request.param, tmp_path)
    yield made
    made.sm.close()


def test_nothing_is_sent_after_a_change_that_failed_or_was_lost(case):
    total = case.run()[1].writes
    for what in ("refused", "no-answer"):
        for k in range(1, total + 1):
            case.back(case.start)
            result, aws = case.run(what, k)
            assert len(_sent(aws)) == k, f"{what} {k}: sent again, or went on"
            assert result["status"] != "done", f"{what} {k}"
            if what == "no-answer":
                assert "othing was changed" not in result["message"], f"{what} {k}: {result['message']}"


def test_an_apply_cut_short_never_leaves_a_note_that_says_done(case):
    total = case.run()[1].writes
    for k in range(1, total + 1):
        case.back(case.start)
        for old in UNDO.folder_for(case.sm.settings.state_dir).glob("*.json"):
            old.unlink()
        aws = CutShort(case, k)
        with pytest.raises(KeyboardInterrupt):
            _apply(case, aws)
        assert all(len(notes) == 1 and notes[0].get("status") != "done" for notes in aws.on_disk), k
        [note] = _notes(case)
        assert note["status"] == "stopped", k
        assert [c["made"] for c in note["calls"]] == ["yes"] * (k - 1) + ["unknown"] + ["no"] * (total - k), k


def test_a_bucket_that_went_or_an_unreadable_one_gets_no_change(case):
    aws = case.run()[1]
    first = next((i for i, (_s, _r, name, _p) in enumerate(aws.log) if name.startswith(WRITES)), 0)     # "lens" makes none
    for n in range(1, first + 1):
        case.back(case.start)
        result, aws = case.run("read", n)
        assert result["status"] == "done" or not _sent(aws), f"read {n}"
    if case.plan.bucket in case.start["buckets"]:
        case.back(case.start)
        case.sm.aws.world.buckets.pop(case.plan.bucket)
        result, aws = case.run()
        assert result["status"] == "refused" and _sent(aws) == []


def test_a_made_plan_has_every_change_in_its_note(case):
    result, aws = case.run()
    [note] = _notes(case)
    assert result["status"] == note["status"] == "done"
    assert [c["made"] for c in note["calls"]] == ["yes"] * len(_sent(aws))


@pytest.mark.parametrize("name", ["replicate"])
def test_the_copy_job_starts_once_and_only_after_the_rule_was_read_back(name, no_aws, tmp_path):  # noqa: F811
    case = Case(name, tmp_path)
    try:
        for way in (("refused", 1), ("no-answer", 1), ("lost", 1), ("no-look", 1)):
            case.back(case.start)
            result, aws = case.run(*way)
            assert result["status"] != "done" and "create_job" not in _sent(aws), way
        for way in (("refused", 2), ("no-answer", 2)):
            case.back(case.start)
            result, aws = case.run(*way)
            assert result["status"] == "failed" and _sent(aws).count("create_job") == 1, way
    finally:
        case.sm.close()


@pytest.mark.parametrize("name", ["replication", "organization"])
def test_a_role_changed_since_the_plan_is_not_written_over(name):
    trust, may = _right(name)
    iam = Iam(OTHER, may)
    iam.update_assume_role_policy = lambda **kw: iam.log.append(["update_assume_role_policy", kw])
    plan = ROLES[name](lambda _service, _region: iam)
    assert [c.operation for c in plan.calls if c.service == "iam"] == ["UpdateAssumeRolePolicy"]
    assert json.loads(plan.calls[0].parameters["PolicyDocument"]) == trust      # setup's own trust, nobody added
    iam.trust = {**OTHER, "Statement": OTHER["Statement"] * 2}                 # somebody changed it meanwhile
    result = SETUP.apply_setup(plan, lambda _service, _region: iam, ACCOUNT)
    assert result.status == "failed" and "update_assume_role_policy" not in [name for name, _kw in iam.log]


def test_the_access_points_page_says_that_s3_is_off_when_that_happens_while_it_reads(no_aws, tmp_path):  # noqa: F811
    sm = _sample(tmp_path)
    try:
        tool = BucketsTool(sm.settings, sm.aws, sm.state, clock=lambda: NOW.timestamp())

        def off(*_a, **_k):
            raise HttpError(503, "made-up: S3 is off")
        tool._describe = off
        with pytest.raises(HttpError, match="made-up: S3 is off") as e:
            tool.page(f"buckets/{CHEN}/access-points", {}, PERSON)
        assert e.value.status == 503
    finally:
        sm.close()
