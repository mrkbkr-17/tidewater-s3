"""The one-time copies replicate --existing starts (S3 Batch Operations jobs), as they show and plan while they run, wait for a
yes, stopped part way, finished or have no report: tw-s3 copy-jobs, the bucket page
and the replication plans. Offline, on the made-up account of sample mode, whose jobs are set by hand to what S3 documents."""

import io
import json
from datetime import datetime, timedelta, timezone

import pytest

from tidewater_s3 import batch_jobs as J
from tidewater_s3 import cli
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.sample import ACCOUNT, FakeService, SampleError
from test_partial_failure_replay import CHEN, CRM, PERSON, SUPPORT, apply, made, no_aws, plan  # noqa: F401

COPY = {"action": "replicate", "bucket": CHEN, "fields": {"destination": SUPPORT, "existing": True}}
RULE_ONLY = {"action": "replicate", "bucket": CHEN, "fields": {"destination": SUPPORT}}
OFF = {"action": "replicate", "bucket": CHEN, "fields": {"destination": "off"}}


def counts(total, done, failed):
    return {"TotalNumberOfTasks": total, "NumberOfTasksSucceeded": done, "NumberOfTasksFailed": failed}


@pytest.fixture
def started(made):  # noqa: F811
    """(sample, aws, tool, the job): a one-time copy was applied, and its job is there to be changed by hand."""
    sm, aws, tool = made()
    assert apply(tool, plan(tool, COPY))["status"] == "done"
    [job] = sm.aws.world.jobs.values()
    return sm, aws, tool, job


def shown(aws, *more):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(["copy-jobs", CHEN, *more], aws=aws, out=out, err=err, inp=io.StringIO(""))
    assert (code, err.getvalue()) == (0, "")
    return out.getvalue()


def facts(tool):
    page = tool.page(f"buckets/{CHEN}", {}, PERSON)
    return [f for f in page["facts"] if f["label"] == J.SETTING], json.dumps(page)


def notes(doc):
    return " ".join(doc["plan"]["notes"])


# ------------------------------------------------------------ what each job says

STATES = [
    ("New", counts(0, 0, 0), "S3 is still listing the files to copy"),
    ("Preparing", counts(0, 0, 0), "S3 is still listing the files to copy"),
    ("Ready", counts(10, 0, 0), "running, 0 of 10 files copied"),
    ("Active", counts(1200, 700, 3), "running, 700 of 1,200 files copied, 3 failed"),
    ("Completing", counts(1, 1, 0), "running, 1 of 1 file copied"),
    ("Paused", counts(10, 4, 0), "paused by S3 while a job that goes first runs; it goes on by itself. So far 4 of 10"),
    ("Suspended", counts(10, 0, 0), "waiting for a yes. S3 does not start it until someone confirms it in the S3 console"),
    ("Failed", counts(4000, 300, 900), "stopped part way, 300 of 4,000 files copied, 900 failed"),
    ("Failed", counts(0, 0, 0), "stopped before it copied anything"),
    ("Cancelled", counts(10, 4, 0), "cancelled, 4 of 10 files copied"),
    ("Complete", counts(10, 10, 0), "finished, all 10 files copied"),
    ("Complete", counts(1, 1, 0), "finished, all 1 file copied"),
    ("Complete", counts(10, 8, 2), "finished, 8 of 10 files copied, 2 failed"),
    ("Complete", counts(0, 0, 0), "finished, there was nothing to copy"),
    ("Hibernating", counts(10, 1, 0), "S3 says Hibernating about it, a state this tool does not know"),
]


@pytest.mark.parametrize("status, progress, words", STATES)
def test_each_state_reads_plainly_on_the_command_line_and_the_page(started, status, progress, words):
    _, aws, tool, job = started
    job.update(Status=status, ProgressSummary=progress)
    text = shown(aws)
    assert words in text and f"S3 status {status}" in text
    [fact], _ = facts(tool)
    assert words in fact["value"] and job["JobId"] in fact["details"]
    [doc] = json.loads(shown(aws, "--json"))["jobs"]
    assert doc["status"] == status and doc["words"] == fact["value"]
    assert doc["file_count"] == doc["copied_count"] + doc["failed_count"] + doc["left_count"]


def test_every_status_s3_has_is_known():
    import botocore.session
    shape = botocore.session.get_session().get_service_model("s3control").shape_for("JobStatus")
    assert set(shape.enum) == set(J.STATE)


def test_a_copy_that_failed_says_why_in_s3s_words_and_the_half_rule_only_when_it_applies(started):
    _, aws, _, job = started
    job.update(Status="Failed", ProgressSummary=counts(4000, 300, 900),
               FailureReasons=[{"FailureCode": "X", "FailureReason": "Job failure rate is above 50%."}])
    text = shown(aws)
    assert "S3 says: Job failure rate is above 50%. S3 stops a copy once over half" in text
    job.update(ProgressSummary=counts(4000, 900, 300), FailureReasons=[{"FailureCode": "RoleGone"}])
    text = shown(aws)
    assert "S3 says: RoleGone." in text and "over half" not in text


def test_times_are_utc_whatever_zone_they_come_in(started):
    _, aws, _, job = started
    job["CreationTime"] = datetime(2026, 12, 15, 23, 30, tzinfo=timezone(timedelta(hours=-5)))
    assert "(started 2026-12-16 04:30 UTC)" in shown(aws)


# ------------------------------------------------------------ the report

def test_no_report_was_asked_for_so_the_files_say_what_failed(started):
    _, aws, _, job = started
    job.update(Status="Complete", ProgressSummary=counts(10, 8, 2))
    text = shown(aws)
    assert "asked for no report" in text and f"tw-s3 files {CHEN} --replication" in text


@pytest.mark.parametrize("status, progress, words", [
    ("Active", counts(10, 1, 1), "S3 writes its report at the end, under s3://logs-made-up/jobs/job-"),
    ("Failed", counts(10, 0, 0), "S3 wrote no report, as it stopped before copying anything"),
    ("Failed", counts(10, 2, 8), "if it is not there (deleted, or never written)"),
    ("Complete", counts(10, 8, 2), "S3's report should be under s3://logs-made-up/jobs/job-")])
def test_a_report_asked_for_is_never_said_to_be_there(started, status, progress, words):
    _, aws, _, job = started
    job.update(Status=status, ProgressSummary=progress,
               Report={"Enabled": True, "Bucket": "arn:aws:s3:::logs-made-up", "Prefix": "jobs/"})
    assert words in shown(aws)
    [doc] = json.loads(shown(aws, "--json"))["jobs"]
    assert doc["report"] is True and doc["report_at"] == f"s3://logs-made-up/jobs/job-{job['JobId']}/results/"


# ------------------------------------------------------------ plans while a job is there

@pytest.mark.parametrize("status", J.RUNNING)
def test_a_second_copy_is_refused_while_one_runs(started, status):
    _, _, tool, job = started
    job["Status"] = status
    with pytest.raises(PlanRefused, match="is still running") as e:
        plan(tool, COPY)
    assert job["JobId"] in str(e.value) and "plan without --existing" in str(e.value)
    assert plan(tool, RULE_ONLY)["plan"]["calls"] == []


def test_a_second_copy_is_refused_while_one_waits_for_a_yes(started):
    _, _, tool, job = started
    job["Status"] = "Suspended"
    with pytest.raises(PlanRefused, match="already waiting for a yes"):
        plan(tool, COPY)


def test_a_copy_to_another_bucket_does_not_stand_in_the_way(started):
    _, _, tool, job = started
    job["Description"] = J.description(CHEN, CRM)
    assert [c["operation"] for c in plan(tool, COPY)["plan"]["calls"]] == ["CreateJob"]


@pytest.mark.parametrize("status, progress, words", [
    ("Failed", counts(10, 2, 8), "did not copy everything: 2 of 10 files copied, 8 failed"),
    ("Cancelled", counts(10, 2, 0), "did not copy everything"),
    ("Complete", counts(10, 9, 1), "did not copy everything"),
    ("Complete", counts(10, 10, 0), "A one-time copy already finished")])
def test_copying_again_after_one_that_ended_starts_a_new_job(started, status, progress, words):
    """S3 answers a request token it knows with the job it made then. From the second retry on the token was the same (the rule
    no longer changes), so the apply said "started" and nothing was copied."""
    sm, _, tool, job = started
    for tries in (2, 3, 4):
        job.update(Status=status, ProgressSummary=progress, CreationTime=datetime(2026, 12, 1, tries, tzinfo=timezone.utc))
        again = plan(tool, COPY)
        assert words in notes(again) and "charged again" in notes(again)
        assert apply(tool, again)["status"] == "done" and len(sm.aws.world.jobs) == tries
        job = list(sm.aws.world.jobs.values())[-1]


def test_a_copy_that_started_after_the_plan_stops_the_apply(started):
    sm, _, tool, job = started
    job.update(Status="Failed", ProgressSummary=counts(10, 2, 8))
    first, second = plan(tool, COPY), plan(tool, COPY)
    assert apply(tool, first)["status"] == "done"
    try:
        answer = apply(tool, second)
    except PlanRefused:
        answer = {"status": "refused"}
    assert answer["status"] == "refused" and len(sm.aws.world.jobs) == 2


def test_progress_between_plan_and_apply_does_not_make_the_plan_out_of_date(started):
    _, _, tool, job = started
    job.update(Status="Active", ProgressSummary=counts(10, 2, 0))
    off = plan(tool, OFF)
    assert "running, 2 of 10 files copied" in notes(off) and "With replication off" in notes(off)
    job["ProgressSummary"] = counts(10, 7, 0)
    assert apply(tool, off)["status"] == "done"


def test_turning_off_says_nothing_of_a_copy_that_ended(started):
    _, _, tool, job = started
    job.update(Status="Complete", ProgressSummary=counts(10, 10, 0))
    assert "One-time copy" not in notes(plan(tool, OFF))


# ------------------------------------------------------------ which jobs are looked at, and when they cannot be

def add(world, n, status="Complete", description=None):
    world.jobs[f"extra-{n}"] = {
        "JobId": f"extra-{n}", "Status": status, "Description": description or J.description(CHEN, SUPPORT), "Priority": 10,
        "CreationTime": datetime(2026, 11, 1, tzinfo=timezone.utc) + timedelta(seconds=n), "ProgressSummary": counts(1, 1, 0)}


def test_only_this_tools_jobs_of_this_bucket_are_shown(started):
    sm, aws, _, job = started
    add(sm.aws.world, 1, description=J.description(CRM, SUPPORT))
    add(sm.aws.world, 2, description="someone's own job")
    add(sm.aws.world, 3, description=J.description(CHEN + "-2", SUPPORT))
    assert [d["job_id"] for d in json.loads(shown(aws, "--json"))["jobs"]] == [job["JobId"]]


def test_newest_first_to_the_second_and_an_old_waiting_one_is_never_left_out(started):
    sm, aws, tool, _ = started
    sm.aws.world.jobs.clear()
    add(sm.aws.world, 0, status="Suspended")
    for n in range(1, 16):
        add(sm.aws.world, n)
    found = [d["job_id"] for d in json.loads(shown(aws, "--json"))["jobs"]]
    assert found == [f"extra-{n}" for n in range(15, 5, -1)] + ["extra-0"]
    assert [f["details"].split(",")[0] for f in facts(tool)[0]] == ["Job extra-15", "Job extra-0"]
    with pytest.raises(PlanRefused, match="extra-0"):
        plan(tool, COPY)


def test_every_page_of_the_list_is_read(started, monkeypatch):
    sm, aws, _, _ = started
    for n in range(7):
        add(sm.aws.world, n)
    real = FakeService.list_jobs
    monkeypatch.setattr(FakeService, "list_jobs", lambda self, **kw: real(self, **{**kw, "MaxResults": 3}))
    assert len(json.loads(shown(aws, "--json"))["jobs"]) == 8


def test_no_jobs_reads_plainly_and_a_page_without_rules_asks_nothing(made, monkeypatch):  # noqa: F811
    _, aws, tool = made()
    assert "None in the last 90 days." in shown(aws)

    def never(*a, **k):
        raise AssertionError("asked for jobs")
    monkeypatch.setattr(FakeService, "list_jobs", never)
    assert facts(tool)[0] == []


@pytest.mark.parametrize("code, words", [("AccessDenied", "run tw-s3 setup again"), ("SlowDown", "could not be looked at")])
def test_jobs_that_cannot_be_read_are_said_and_stop_nothing(started, monkeypatch, code, words):
    _, aws, tool, _ = started

    def refuse(*a, **k):
        raise SampleError(code)
    monkeypatch.setattr(FakeService, "list_jobs", refuse)
    text = shown(aws)
    assert words in text and "None in the last" not in text and "Error" not in text
    assert json.loads(shown(aws, "--json"))["unread"]
    found, page = facts(tool)
    assert found == [] and words in page
    again = notes(plan(tool, COPY))
    assert words in again and "a second is charged again" in again


def test_a_job_gone_between_the_list_and_the_read_is_left_out(started, monkeypatch):
    _, aws, _, _ = started

    def gone(*a, **k):
        raise SampleError("NotFoundException")
    monkeypatch.setattr(FakeService, "describe_job", gone)
    assert "None in the last 90 days." in shown(aws)


def test_jobs_are_read_in_the_buckets_own_region_and_account(started, monkeypatch):
    _, aws, _, _ = started
    asked = []
    real = FakeService.list_jobs
    monkeypatch.setattr(FakeService, "list_jobs", lambda self, **kw: asked.append((self.region, kw["AccountId"])) or real(self, **kw))
    shown(aws)
    assert asked == [("us-east-1", ACCOUNT)]
