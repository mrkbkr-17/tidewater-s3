"""Apply safety with stand-in AWS: no apply without a matching preview,
an undo note always written before the first change, and a partial failure that leaves a clear state (calls made,
failed and never made) and the steps that undo it. Sample mode's made-up account behind a wrapper that keeps every
call and fails chosen ones; boto3 and the network fail the tests; no AWS calls."""

from __future__ import annotations

import io
import json
import os
import shutil
import socket
import time
from dataclasses import replace
from datetime import datetime, timezone

import pytest

import tidewater_s3.cli as cli
from tidewater_s3 import undo as UNDO
from tidewater_s3.apply import apply_plan
from tidewater_s3.change import plan_change, plan_delete, plan_metrics
from tidewater_s3.cli import EXIT_OK, main
from tidewater_s3.network import plan_network
from tidewater_s3.plan import ACTIONS, Call, Plan
from tidewater_s3.recipe import BucketRequest, PlanRefused, build_plan
from tidewater_s3.sample import Sample, SampleAws, SampleError
from tidewater_s3.settings import Settings
from tidewater_s3.state import PREVIEW_FILE, PREVIEW_MAX, State, iso
from tidewater_s3.web import BucketsTool
from tidewater_toolkit.serve import Person

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
PERSON = Person("someone", "admin")
WRITES = ("put_", "create_", "delete_", "update_", "revoke_", "start_")
SIMPLE = "chen-li-dev-use1-a9r4"           # personal, internal, 30 days, nothing else
REQ = BucketRequest("sales", "exports", "dev", "internal", 90)
VPCE = "vpce-0a1b2c3d4e5f60718"


class Faulty(SampleAws):
    """The made-up AWS with a recorder. fail_nth_write = (n, code): the n-th write (1-based) fails;
    stop_at_write = n: the n-th write raises KeyboardInterrupt (the process stopped part-way)."""

    def __init__(self, inner: SampleAws) -> None:
        super().__init__(inner.world, inner.members)
        self.seen: list[tuple[str, str]] = []
        self.fail_nth_write: tuple[int, str] | None = None
        self.stop_at_write: int | None = None
        self.before_write = None

    def client(self, service, region):
        real, me = super().client(service, region), self

        class Watched:
            def __getattr__(self, name):
                fn = getattr(real, name)
                if not callable(fn) or name.startswith("_"):
                    return fn

                def call(*a, **k):
                    if name.startswith(WRITES):
                        if me.before_write:
                            me.before_write(name)
                        n = len(me.writes()) + 1
                        me.seen.append((service, name))
                        if me.stop_at_write == n:
                            raise KeyboardInterrupt
                        if me.fail_nth_write and me.fail_nth_write[0] == n:
                            raise SampleError(me.fail_nth_write[1])
                    else:
                        me.seen.append((service, name))
                    return fn(*a, **k)
                return call
        return Watched()

    def writes(self) -> list[str]:
        return [m for _, m in self.seen if m.startswith(WRITES)]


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
    shutil.rmtree(UNDO.folder_for(sm.settings.state_dir), ignore_errors=True)   # the sample's own seeding notes
    yield sm
    sm.close()


@pytest.fixture
def aws(sample):
    return Faulty(sample.aws)


@pytest.fixture
def account(sample):
    return sample.aws.account_id()


@pytest.fixture
def S(sample):
    return sample.settings


def apply(plan, aws, account, S, **kw):
    return apply_plan(plan, aws.s3(plan.region), account, settings=S, sleep=lambda s: None,
                      target_for=lambda service, r: aws.client(service, r), kms_for=lambda r: aws.client("kms", r),
                      **kw)


def notes(S):
    folder = UNDO.folder_for(S.state_dir)
    return sorted(folder.glob("*.json")) if folder.exists() else []


def note(path):
    return json.loads(open(path, encoding="utf-8").read())


def new_plan(account, S):
    return build_plan(REQ, S, account, code="t3st")


def run(argv, aws):
    out, err = io.StringIO(), io.StringIO()
    code = main(argv, aws=aws, out=out, err=err, inp=io.StringIO(""))
    return code, out.getvalue() + err.getvalue()


# ------------------------------------------------------------ the undo note is written before the first change

def test_the_note_is_on_disk_before_the_first_write_and_lists_every_call_not_made_yet(aws, account, S):
    plan = new_plan(account, S)
    seen = []

    def look(_name):
        if not seen:
            [p] = notes(S)
            seen.append(note(p))
    aws.before_write = look
    result = apply(plan, aws, account, S)
    assert result.status == "done"
    first = seen[0]
    assert first["status"] == "applying" and first["finished"] is None
    assert [c["made"] for c in first["calls"]] == ["no"] * len(plan.calls)
    assert [c["operation"] for c in first["calls"]] == [c.operation for c in plan.calls]
    assert first["undo"] == ["Nothing was changed, so there is nothing to undo."]
    assert first["plan"]["checksum"] == plan.checksum and first["plan_checksum"] == plan.checksum


def test_a_done_apply_leaves_a_finished_owner_only_note_with_its_undo(aws, account, S):
    plan = new_plan(account, S)
    result = apply(plan, aws, account, S)
    assert result.status == "done"
    [p] = notes(S)
    assert result.undo_file == str(p) and result.to_dict()["undo_file"] == str(p)
    doc = note(p)
    assert doc["kind"] == UNDO.KIND and doc["status"] == "done" and doc["finished"]
    assert all(c["made"] == "yes" for c in doc["calls"])
    assert doc["undo"][0].startswith(f"Delete the new bucket once it holds nothing: tw-s3 delete {plan.bucket}")
    assert oct(os.stat(p).st_mode & 0o777) == "0o600"
    assert oct(os.stat(p.parent).st_mode & 0o777) == "0o700"
    assert Plan.from_dict(doc["plan"]) == plan     # the note holds the plan as applied, sealed


@pytest.mark.parametrize("make, undo", [
    (lambda aws, a, S: plan_change(aws.s3, a, S, SIMPLE, retention_days=60), "Plan the old values back"),
    (lambda aws, a, S: plan_metrics(aws.s3, a, S, SIMPLE, on=True), "Turn request metrics off again"),
    (lambda aws, a, S: plan_network(aws, a, S, SIMPLE, "only", VPCE), f"tw-s3 network {SIMPLE} any --apply"),
])
def test_every_kind_of_apply_writes_a_note_with_the_before_settings(aws, account, S, make, undo):
    plan = make(aws, account, S)
    assert plan.calls
    result = apply(plan, aws, account, S, confirm=SIMPLE)
    assert result.status in ("done", "differs"), result.message
    [p] = notes(S)
    doc = note(p)
    assert doc["action"] == plan.action and doc["before"] == plan.before
    assert any(undo in line for line in doc["undo"]), doc["undo"]


def test_a_note_that_cannot_be_written_stops_apply_before_any_change(aws, account, S, tmp_path):
    blocked = tmp_path / "not-a-folder"
    blocked.write_text("a file where the undo folder goes")
    plan = new_plan(account, S)
    result = apply(plan, aws, account, S, undo_dir=blocked)
    assert result.status == "refused" and "Could not write the undo note" in result.message
    assert "Nothing was changed" in result.message
    assert aws.writes() == [] and aws.seen == []
    assert plan.bucket not in aws.world.buckets


def test_a_refused_apply_leaves_no_note(aws, account, S):
    plan = plan_change(aws.s3, account, S, SIMPLE, retention_days=60)
    aws.world.buckets[SIMPLE]["config"]["versioning"] = {"Status": "Suspended"}   # changed by hand since the plan
    result = apply(plan, aws, account, S)
    assert result.status == "refused" and "changed after the plan was made" in result.message
    assert aws.writes() == [] and notes(S) == [] and result.undo_file == ""


def test_a_new_bucket_whose_name_is_taken_leaves_no_note(aws, account, S):
    plan = new_plan(account, S)
    assert apply(plan, aws, account, S).status == "done"
    for p in notes(S):
        p.unlink()
    again = apply(plan, aws, account, S)
    assert again.status == "refused" and notes(S) == []


# ------------------------------------------------------------ partial failure: a clear state and its undo

@pytest.mark.parametrize("nth", [1, 2, 4])
def test_a_failed_call_part_way_says_what_was_made_failed_and_never_made(aws, account, S, nth):
    plan = new_plan(account, S)
    ops = [c.operation for c in plan.calls]
    aws.fail_nth_write = (nth, "SlowDown")
    result = apply(plan, aws, account, S)
    assert result.status == "failed"
    assert [c["operation"] for c in result.calls] == ops[:nth]
    assert result.not_made == ops[nth:] and result.to_dict()["not_made"] == ops[nth:]
    assert len(aws.writes()) == nth           # nothing after the failed call
    [p] = notes(S)
    doc = note(p)
    assert doc["status"] == "failed" and doc["message"] == result.message
    assert [c["made"] for c in doc["calls"]] == ["yes"] * (nth - 1) + ["failed"] + ["no"] * (len(ops) - nth)
    assert doc["calls"][nth - 1]["error"] == "SlowDown"
    if nth == 1:   # CreateBucket itself was refused: no bucket, nothing to undo (the note still says what failed)
        assert doc["undo"] == ["Nothing was changed, so there is nothing to undo."]
    else:
        assert f"tw-s3 delete {plan.bucket}" in doc["undo"][0]


def test_resume_after_a_failure_finishes_and_writes_its_own_note(aws, account, S):
    plan = new_plan(account, S)
    aws.fail_nth_write = (3, "InternalError")
    assert apply(plan, aws, account, S).status == "failed"
    aws.fail_nth_write = None
    result = apply(plan, aws, account, S, resume=True)
    assert result.status == "done"
    first, second = notes(S)
    assert note(first)["status"] == "failed" and str(second) == result.undo_file
    doc = note(result.undo_file)
    assert doc["calls"][0] == {"operation": "CreateBucket", "made": "skipped", "service": "s3"}


def test_a_process_stopped_part_way_leaves_a_stopped_note(aws, account, S):
    plan = new_plan(account, S)
    aws.stop_at_write = 2
    with pytest.raises(KeyboardInterrupt):
        apply(plan, aws, account, S)
    [p] = notes(S)
    doc = note(p)
    assert doc["status"] == "stopped" and "stopped part-way" in doc["message"]
    assert doc["calls"][0]["made"] == "yes"
    assert doc["calls"][1]["made"] == "unknown"        # under way when it stopped
    assert all(c["made"] == "no" for c in doc["calls"][2:])
    assert f"tw-s3 delete {plan.bucket}" in doc["undo"][0]


def test_stopped_during_the_first_call_says_it_may_have_been_made(aws, account, S):
    plan = new_plan(account, S)
    aws.stop_at_write = 1
    with pytest.raises(KeyboardInterrupt):
        apply(plan, aws, account, S)
    [p] = notes(S)
    doc = note(p)
    assert doc["calls"][0] == {"operation": "CreateBucket", "service": "s3", "made": "unknown"}
    assert f"tw-s3 delete {plan.bucket}" in doc["undo"][0]


def test_a_change_failing_part_way_keeps_its_before_settings_for_the_undo(aws, account, S):
    plan = plan_change(aws.s3, account, S, SIMPLE, retention_days=60, description="Made-up scratch")
    assert len(plan.calls) >= 2
    aws.fail_nth_write = (2, "SlowDown")
    result = apply(plan, aws, account, S)
    assert result.status == "failed" and result.not_made == [c.operation for c in plan.calls][2:]
    doc = note(result.undo_file)
    assert doc["before"] == plan.before and doc["before"]
    assert "Plan the old values back with tw-s3 change" in doc["undo"][0]


def test_the_command_line_names_calls_not_made_and_the_note(aws, account, S, tmp_path):
    plan = new_plan(account, S)
    f = plan.write(tmp_path / "p.json")
    aws.fail_nth_write = (2, "InternalError")
    code, text = run(["apply", str(f)], aws)
    assert code != EXIT_OK
    for op in [c.operation for c in plan.calls][2:]:
        assert f"  {op}: not made" in text
    [p] = notes(S)
    assert f"Undo note (what was made, and how to go back): {p}" in text


def test_old_notes_are_pruned_to_the_newest(aws, account, S, monkeypatch):
    monkeypatch.setattr(UNDO, "KEEP", 2)
    folder = UNDO.folder_for(S.state_dir)
    folder.mkdir(parents=True)
    for i in range(3):
        (folder / f"2000010{i}T000000Z-old.json").write_text("{}")
    apply(new_plan(account, S), aws, account, S)
    names = [p.name for p in notes(S)]
    assert len(names) == 2 and "20000102T000000Z-old.json" in names and not any("20000100" in n for n in names)


@pytest.mark.parametrize("action", ACTIONS)
@pytest.mark.parametrize("request_", [{}, {"choice": "off", "schedule": "off", "shape": "off", "frequency": "off",
                                          "destination": "off", "on": False, "stop": True, "do": "remove",
                                          "principal": "111122223333", "mode": "read", "folder": "f/",
                                          "access_point": "ap"},
                                      {"choice": "only", "do": "add", "point": "ap", "on": True}])
def test_every_action_has_plain_undo_steps(action, request_):
    plan = Plan("made-up-bucket", "us-east-1", "111122223333", request_, (), {}, action=action,
                before={"tags": {"TwSizeLimitGB": "50"}})
    lines = UNDO.steps(plan, True)
    assert lines and all(isinstance(x, str) and x.strip() and "None" not in x and len(x) <= 240 for x in lines)
    assert UNDO.steps(plan, False) == ["Nothing was changed, so there is nothing to undo."]


# ------------------------------------------------------------ the service applies only a plan it showed

@pytest.fixture
def tool(sample, aws):
    return BucketsTool(sample.settings, aws, sample.state, clock=lambda: NOW.timestamp())


def planned(tool, body):
    doc = tool.plan(body, PERSON)
    assert doc["status"] == "planned", doc
    return doc["plan"]


def test_a_plan_the_service_showed_applies(tool, aws):
    plan = planned(tool, {"action": "change", "bucket": SIMPLE, "fields": {"description": "Made-up scratch"}})
    doc = tool.apply({"plan": plan}, PERSON)
    assert doc["status"] == "done" and doc["result"]["undo_file"]


def test_a_plan_the_service_never_showed_is_refused_with_nothing_changed(tool, aws, account, S):
    plan = plan_change(aws.s3, account, S, SIMPLE, description="Made-up scratch")   # good checksum, never shown
    aws.seen.clear()
    with pytest.raises(PlanRefused) as e:
        tool.apply({"plan": plan.to_dict()}, PERSON)
    assert "not shown by this service" in e.value.problems["plan"]
    assert aws.writes() == [] and notes(S) == []


def test_a_shown_plan_resealed_with_another_call_is_refused(tool, aws, S):
    shown = Plan.from_dict(planned(tool, {"action": "change", "bucket": SIMPLE,
                                          "fields": {"description": "Made-up scratch"}}))
    extra = Call("PutBucketPolicy", {"Bucket": SIMPLE, "Policy": "{}"}, "added after the preview")
    forged = replace(shown, calls=(*shown.calls, extra))
    with pytest.raises(PlanRefused) as e:
        tool.apply({"plan": forged.to_dict()}, PERSON)
    assert "not shown by this service" in e.value.problems["plan"]
    edited = {**shown.to_dict(), "notes": ["changed by hand"]}
    with pytest.raises(PlanRefused) as e:
        tool.apply({"plan": edited}, PERSON)
    assert "changed after it was made" in e.value.problems["plan"]
    assert aws.writes() == []


def test_a_preview_older_than_seven_days_is_refused(tool, aws, sample):
    plan = planned(tool, {"action": "change", "bucket": SIMPLE, "fields": {"description": "Made-up scratch"}})
    later = State(sample.state.folder, clock=lambda: time.time() + 8 * 86400)
    assert sample.state.previewed(plan["checksum"]) and not later.previewed(plan["checksum"])
    tool.state = later
    with pytest.raises(PlanRefused, match="plan"):
        tool.apply({"plan": plan}, PERSON)
    assert aws.writes() == []


def test_the_plans_shown_are_kept_to_a_number_and_the_oldest_goes_first(tmp_path):
    state, now = State(tmp_path), time.time()
    full = {f"sha256:{n}": iso(now - PREVIEW_MAX + n) for n in range(PREVIEW_MAX)}
    (tmp_path / PREVIEW_FILE).write_text(json.dumps(full))
    state.remember_preview("sha256:new")
    kept = state.previews()
    assert len(kept) == PREVIEW_MAX and "sha256:new" in kept and set(full) - set(kept) == {"sha256:0"}


def test_nothing_to_do_is_not_remembered_and_a_damaged_preview_file_refuses(tool, aws, sample):
    plan = planned(tool, {"action": "change", "bucket": SIMPLE, "fields": {"description": "Made-up scratch"}})
    (sample.state.folder / "previewed.json").write_text("not json")
    with pytest.raises(PlanRefused):
        tool.apply({"plan": plan}, PERSON)
    assert aws.writes() == []
