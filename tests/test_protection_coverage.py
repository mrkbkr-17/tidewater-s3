"""Versioning, object lock and backups checks on made-up readings: on, off, partial (versioning suspended or never
on, a lock with no default rule or set in years, a backup plan made or changed by hand) and refusals, including
readings S3 or AWS Backup would not send (a hand-made stand-in, a damaged answer). Offline: small stand-ins and
sample mode's made-up account; every name and number here is made up."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from conftest import ACCOUNT
from test_backup_coverage import BACKUP_ROLE, BUCKET, MANAGED, REGION, S, FakeBackup, FakeS3, err
from tidewater_s3 import protection as PR
from tidewater_s3.apply import ApplyResult
from tidewater_s3.backups import MAX_DAYS, apply_backup, backup_plan, cost_note, describe_backup, find
from tidewater_s3.lock import plan_lock
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.sample import ACCOUNT as SAMPLE_ACCOUNT, Sample
from tidewater_s3.settings import Settings, from_dict
from tidewater_s3.verify import describe, object_lock

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)


def refused(fn, *a, **k):
    with pytest.raises(PlanRefused) as e:
        fn(*a, **k)
    return e.value.problems


# ------------------------------------------------------------------ object lock: reading what S3 answers

class LockAnswer:
    """An S3 client whose object lock answer is given (or raises the given error code)."""

    def __init__(self, answer=None, code=None):
        self.answer, self.code = answer, code

    def get_object_lock_configuration(self, Bucket, ExpectedBucketOwner):
        if self.code:
            raise err(self.code)
        return self.answer


def enabled(rule=None, **config):
    body = {"ObjectLockEnabled": "Enabled", **config}
    if rule is not None:
        body["Rule"] = rule
    return {"ObjectLockConfiguration": body}


def retention(**r):
    return {"DefaultRetention": r}


@pytest.mark.parametrize("answer, want", [
    (enabled(retention(Mode="GOVERNANCE", Days=30)), {"mode": "GOVERNANCE", "days": 30}),
    (enabled(retention(Mode="COMPLIANCE", Days=1)), {"mode": "COMPLIANCE", "days": 1}),
    (enabled(retention(Mode="GOVERNANCE", Years=2)), {"mode": "GOVERNANCE", "days": 730}),
    (enabled(), {"mode": None, "days": None}),                                   # on, no default rule
    (enabled({}), {"mode": None, "days": None}),
    (enabled(retention()), {"mode": None, "days": None}),
    # parts S3 would not send are not read as a length (was: "2" * 365, a 365-digit "number of days")
    (enabled(retention(Mode="GOVERNANCE", Years="2")), {"mode": "GOVERNANCE", "days": None}),
    (enabled(retention(Mode="GOVERNANCE", Days="30")), {"mode": "GOVERNANCE", "days": None}),
    (enabled(retention(Mode="GOVERNANCE", Days=True)), {"mode": "GOVERNANCE", "days": None}),
    (enabled(retention(Mode="GOVERNANCE", Days=0)), {"mode": "GOVERNANCE", "days": None}),
    (enabled(retention(Mode="GOVERNANCE", Days=-5)), {"mode": "GOVERNANCE", "days": None}),
    (enabled(retention(Mode="GOVERNANCE", Days=1.5)), {"mode": "GOVERNANCE", "days": None}),
    (enabled(retention(Mode=7, Days=3)), {"mode": None, "days": 3}),
    # damaged shapes (were AttributeError)
    (enabled(["not", "a", "rule"]), {"mode": None, "days": None}),
    (enabled({"DefaultRetention": "GOVERNANCE"}), {"mode": None, "days": None}),
])
def test_read_lock_every_shape(answer, want):
    assert PR.read_lock(LockAnswer(answer), "b", ACCOUNT) == want


@pytest.mark.parametrize("answer", [None, {}, [], "Enabled", {"ObjectLockConfiguration": None},
                                    {"ObjectLockConfiguration": ["Enabled"]},
                                    {"ObjectLockConfiguration": {"ObjectLockEnabled": "Disabled"}},
                                    {"ObjectLockConfiguration": {"ObjectLockEnabled": True}}])
def test_read_lock_reads_off(answer):
    assert PR.read_lock(LockAnswer(answer), "b", ACCOUNT) is None


def test_read_lock_not_configured_is_off_and_other_errors_are_passed_on():
    assert PR.read_lock(LockAnswer(code="ObjectLockConfigurationNotFoundError"), "b", ACCOUNT) is None
    with pytest.raises(Exception, match="AccessDenied"):
        PR.read_lock(LockAnswer(code="AccessDenied"), "b", ACCOUNT)


@pytest.mark.parametrize("lock, text", [
    (None, "off"),
    ({}, "off"),
    ({"mode": None, "days": None}, "on, no default lock (only objects locked one by one)"),
    ({"mode": "", "days": 30}, "on, no default lock (only objects locked one by one)"),
    ({"mode": "GOVERNANCE", "days": 30}, "governance mode, 30 days"),
    ({"mode": "COMPLIANCE", "days": 1}, "compliance mode, 1 day"),
    # describe() keeps a retention set in years as years (was "governance mode, None days")
    ({"mode": "GOVERNANCE", "days": None, "years": 1}, "governance mode, 1 year"),
    ({"mode": "COMPLIANCE", "days": None, "years": 7}, "compliance mode, 7 years"),
    # a length that cannot be read is said so (was "None days" or the text as it was)
    ({"mode": "GOVERNANCE", "days": None}, "governance mode, lock length not readable"),
    ({"mode": "GOVERNANCE", "days": "lots"}, "governance mode, lock length not readable"),
    ({"mode": "GOVERNANCE", "days": 0}, "governance mode, lock length not readable"),
    ({"mode": "GOVERNANCE", "days": True, "years": "2"}, "governance mode, lock length not readable"),
])
def test_lock_words(lock, text):
    assert PR.lock_text(lock) == text


def test_a_lock_set_in_years_by_hand_reads_its_years_on_the_bucket_page():
    lock = object_lock(enabled(retention(Mode="GOVERNANCE", Years=2)))
    facts = PR.facts({"versioning": "Enabled", "tags": {}}, lock, "governance=730")
    assert facts[1]["value"] == "governance mode, 2 years"
    assert facts[1]["details"].startswith("never off again")


@pytest.mark.parametrize("status, text", [("Enabled", "on"), ("Suspended", "suspended (expected on)"),
                                          (None, "never turned on (expected on)"),
                                          ("", "never turned on (expected on)")])
def test_versioning_words(status, text):
    assert PR.versioning_text(status) == text


def test_facts_off_expected_on_unread_and_partial():
    on = {"versioning": "Enabled"}
    assert [f["value"] for f in PR.facts(on, None, None)] == ["on", "off"]
    assert PR.facts(on, None, "governance=30")[1]["value"] == "off (expected on)"
    assert PR.facts(on, {"mode": None, "days": None}, None)[1]["value"].startswith("on, no default lock")
    unread = PR.facts({"versioning": "Suspended"}, "unread", "governance=30")
    assert [f["value"] for f in unread] == ["suspended (expected on)", "could not read just now"]
    assert all(f["group"] == PR.GROUP for f in unread)


def test_detail_facts_reads_the_lock_once_and_says_when_it_cannot():
    found = {"versioning": "Enabled", "tags": {}}
    assert PR.detail_facts(LockAnswer(enabled(retention(Mode="GOVERNANCE", Days=9))), "b", ACCOUNT,
                           found)[1]["value"] == "governance mode, 9 days"
    assert PR.detail_facts(LockAnswer(code="AccessDenied"), "b", ACCOUNT, found)[1]["value"] == \
        "could not read just now"
    # describe already read it (a bucket made with a lock): no second read
    told = {**found, "object_lock": {"mode": "COMPLIANCE", "days": None, "years": 1}}
    assert PR.detail_facts(None, "b", ACCOUNT, told)[1]["value"] == "compliance mode, 1 year"


@pytest.mark.parametrize("found, value, offered", [
    ({"versioning": "Enabled", "tags": {}}, "off", True),
    ({"versioning": "Enabled"}, "off", True),
    ({"versioning": "Enabled", "tags": None}, "off", True),
    ({"versioning": "Suspended", "tags": {}}, "off", False),
    ({"tags": {}}, "off", False),
    ({"versioning": "Enabled", "tags": {"TwEmptying": "1"}}, "off", False),
    ({"versioning": "Enabled", "tags": {}}, "off (expected on)", False),
    ({"versioning": "Enabled", "tags": {}}, "could not read just now", False),
    ({"versioning": "Enabled", "tags": {}}, "governance mode, 1 day", False),
])
def test_offer_lock(found, value, offered):
    assert PR.offer_lock(found, [{"value": "on"}, {"value": value}]) is offered


@pytest.mark.parametrize("value", [None, "", "on", True])
def test_versioning_on_or_left_out_is_taken(value):
    PR.check_versioning(value)


@pytest.mark.parametrize("value", ["off", "On", "ON", "suspended", False, 0, "yes", [], {}])
def test_versioning_anything_else_is_refused(value):
    assert refused(PR.check_versioning, value) == {"versioning": "versioning is always on for a managed bucket. Leave it on; to keep earlier versions for less time, change earlier version days (tw-s3 storage)."}


# ------------------------------------------------------------------ object lock on an existing bucket (sample mode)

@pytest.fixture
def sample(tmp_path, monkeypatch):
    import boto3

    def no_session(*a, **k):
        raise AssertionError("sample mode made a boto3 session")
    monkeypatch.setattr(boto3, "Session", no_session)
    monkeypatch.setattr(boto3, "client", no_session)
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path / "state")
    yield sm
    sm.close()


def sample_bucket(sample, prefix):
    return next(n for n in sample.aws.world.buckets if n.startswith(prefix + "-"))


def lock(sample, name, mode="governance", days=None):
    return plan_lock(sample.aws.s3, SAMPLE_ACCOUNT, sample.settings, name, mode, days)


def test_a_lock_already_on_in_years_is_named_in_years(sample):
    name = sample_bucket(sample, "crm-prod-use1")
    b = sample.aws.world.buckets[name]
    b["lock_enabled"] = True
    b["config"]["object_lock"] = {"ObjectLockEnabled": "Enabled",
                                  "Rule": {"DefaultRetention": {"Mode": "GOVERNANCE", "Years": 1}}}
    problem = refused(lock, sample, name)["object_lock"]
    assert "governance mode, 365 days" in problem and "None" not in problem


def test_a_lock_already_on_with_no_default_rule_is_refused_too(sample):
    name = sample_bucket(sample, "crm-prod-use1")
    b = sample.aws.world.buckets[name]
    b["lock_enabled"] = True
    b["config"]["object_lock"] = {"ObjectLockEnabled": "Enabled"}
    assert "already on (on, no default lock" in refused(lock, sample, name)["object_lock"]


def test_a_tool_lock_in_years_reads_its_years_on_the_bucket_page(sample):
    name = sample_bucket(sample, "ledger-prod-use1")
    b = sample.aws.world.buckets[name]
    b["config"]["object_lock"] = {"ObjectLockEnabled": "Enabled",
                                  "Rule": {"DefaultRetention": {"Mode": "COMPLIANCE", "Years": 7}}}
    client = sample.aws.s3(b["region"])
    found = describe(client, name, SAMPLE_ACCOUNT)
    facts = PR.detail_facts(client, name, SAMPLE_ACCOUNT, found)
    assert facts[1]["value"] == "compliance mode, 7 years"
    # and a lock on such a bucket is refused, naming what is there
    assert "compliance mode, 7 years" in refused(lock, sample, name)["object_lock"]


@pytest.mark.parametrize("days", [10 ** 6, 99999])
def test_lock_days_longer_than_objects_are_kept_are_refused(sample, days):
    assert "lock_days" in refused(lock, sample, sample_bucket(sample, "crm-prod-use1"), days=days)


@pytest.mark.parametrize("mode", ["GOVERNANCE", "Compliance", "", None, "off"])
def test_lock_mode_is_one_of_the_two_as_written(sample, mode):
    assert "object_lock" in refused(lock, sample, sample_bucket(sample, "crm-prod-use1"), mode)


# ------------------------------------------------------------------ backups: the bucket page

@pytest.mark.parametrize("rules, text", [
    ([{"name": "daily", "schedule": "cron(0 5 ? * * *)", "days": 1}], "daily, kept 1 day"),
    ([{"name": "weekly", "schedule": "cron(0 5 ? * SUN *)", "days": 90}], "weekly, kept 90 days"),
    # made by hand without a lifecycle: AWS Backup keeps the recovery points until someone deletes them
    ([{"name": "x", "schedule": "cron(0 1 * * ? *)", "days": None}], "cron(0 1 * * ? *), kept until deleted"),
    ([{"name": "x", "schedule": None, "days": 7}], "no schedule, kept 7 days"),
    ([{"name": "x", "schedule": "", "days": True}], "no schedule, kept until deleted"),
    ([{"name": "a", "schedule": "cron(0 5 1 * ? *)", "days": 400},
      {"name": "b", "schedule": "cron(0 5 ? * * *)", "days": None}], "monthly, kept 400 days; daily, kept until deleted"),
])
def test_bucket_page_wording_partial_and_hand_made(rules, text):
    assert describe_backup({"id": "p1", "rules": rules, "selections": []}) == text


def test_a_hand_made_rule_without_lifecycle_is_read_as_kept_until_deleted():
    b = FakeBackup()
    ident = b.add_plan(BUCKET)
    del b.plans[ident]["Rules"][0]["Lifecycle"]
    assert describe_backup(find(b, BUCKET)) == "daily, kept until deleted"


# ------------------------------------------------------------------ backups: cost words

@pytest.mark.parametrize("overview, words", [
    ({"size_gb": 200.0}, "About $10.00/month for one full copy of 200 GB (Overview size)."),
    ({"size_gb": 1000}, "About $50/month for one full copy of 1,000 GB (Overview size)."),
    # sizes as the Overview reads them (was "2e+06 GB" and "$100000.00")
    ({"size_gb": 2_000_000.0}, "About $100,000/month for one full copy of 1,953.12 TB (Overview size)."),
    ({"size_gb": 0.0001}, "Less than a cent a month for one full copy of under 0.01 GB (Overview size)."),
    ({"size_gb": 0}, "Nothing to copy yet: the bucket is empty (Overview size)."),
    (None, "Bucket size not read yet (see the Overview), so no monthly figure."),
    ({}, "Bucket size not read yet (see the Overview), so no monthly figure."),
])
def test_cost_words(overview, words):
    note = cost_note(S, overview, 35)
    assert words in note and "Changes kept for 35 days" in note


@pytest.mark.parametrize("overview", [{"size_gb": "200"}, {"size_gb": -3.0}, {"size_gb": float("nan")},
                                      {"size_gb": float("inf")}, {"size_gb": True}, {"size_gb": [1]},
                                      ["size_gb"], "200 GB", 200])
def test_a_damaged_size_gives_no_figure_instead_of_a_crash(overview):
    note = cost_note(S, overview, 7)
    assert "no monthly figure" in note and "$-" not in note and "−" not in note


def test_one_day_is_one_day():
    assert "Changes kept for 1 day add to it" in cost_note(S, None, 1)


def test_a_free_price_reads_zero_dollars():
    assert "About $0/month for one full copy of 10 GB" in cost_note(from_dict({"backup_cents_per_gb_month": 0}),
                                                                     {"size_gb": 10.0}, 7)


# ------------------------------------------------------------------ backups: days and refusals

def plan_on(s3, b, schedule="daily", days=35, settings=S, overview=None):
    return backup_plan(s3, b, ACCOUNT, settings, BUCKET, REGION, schedule, days, overview)


@pytest.mark.parametrize("days", ["٣٥", "３５", "³⁵", "1e2", "+7", "-7", "0x10", "7.0", 7.0, True, False, [7],
                                  {"days": 7}, "7 days", "1_000", "0", "0000000", str(MAX_DAYS + 1), 10 ** 9])
def test_days_that_are_not_ascii_whole_numbers_in_range_are_refused(days):
    assert refused(plan_on, FakeS3(), FakeBackup(), "daily", days) == {
        "days": f"give a whole number of days, 1 to {MAX_DAYS}"}


@pytest.mark.parametrize("days, want", [(" 35 ", 35), ("007", 7), (1, 1), ("\t90\n", 90), (str(MAX_DAYS), MAX_DAYS)])
def test_days_taken(days, want):
    assert plan_on(FakeS3(), FakeBackup(), "weekly", days).request["days"] == want


@pytest.mark.parametrize("schedule", ["Daily", "hourly", "", None, ["daily"], 1])
def test_schedule_is_one_of_the_choices(schedule):
    assert "schedule" in refused(plan_on, FakeS3(), FakeBackup(), schedule)


@pytest.mark.parametrize("status, words", [("Suspended", "versioning is suspended"),
                                           (None, "versioning is never turned on")])
def test_backups_refused_while_versioning_is_not_on(status, words):
    s3 = FakeS3()
    s3.versioning = status
    b = FakeBackup()
    problem = refused(plan_on, s3, b)["schedule"]
    assert words in problem and "AWS Backup" in problem and "repair plan first" in problem
    # nothing was read from AWS Backup, and turning backups off still works
    assert b.made == []
    b.add_plan(BUCKET)
    assert [c.operation for c in plan_on(s3, b, "off").calls] == ["DeleteBackupSelection", "DeleteBackupPlan"]


def test_a_failing_versioning_read_is_not_hidden():
    s3 = FakeS3()
    s3.fail["get_bucket_versioning"] = "AccessDenied"
    with pytest.raises(Exception, match="AccessDenied"):
        plan_on(s3, FakeBackup())


def test_unmanaged_and_role_refusals_come_before_the_versioning_read():
    s3 = FakeS3(tags={"ManagedBy": "someone-else"})
    s3.fail["get_bucket_versioning"] = "AccessDenied"
    assert "adopt it first" in refused(plan_on, s3, FakeBackup())["bucket"]
    s3 = FakeS3()
    s3.fail["get_bucket_versioning"] = "AccessDenied"
    assert "backup_role_arn" in refused(plan_on, s3, FakeBackup(), settings=from_dict({}))


# ------------------------------------------------------------------ backups: partial plans

def test_a_second_rule_added_by_hand_is_planned_away():
    b = FakeBackup()
    ident = b.add_plan(BUCKET)
    b.plans[ident]["Rules"].append({"RuleName": "extra", "TargetBackupVaultName": "elsewhere",
                                    "ScheduleExpression": "cron(0 1 * * ? *)"})
    assert describe_backup(find(b, BUCKET)) == "daily, kept 35 days; cron(0 1 * * ? *), kept until deleted"
    plan = plan_on(FakeS3(), b)
    assert [c.operation for c in plan.calls] == ["UpdateBackupPlan"]
    assert len(plan.calls[0].parameters["BackupPlan"]["Rules"]) == 1


def test_turning_off_names_the_buckets_not_a_list():
    b = FakeBackup()
    b.add_plan(BUCKET, selections=2)
    words = [c.purpose for c in plan_on(FakeS3(), b, "off").calls]
    assert words == [f"stop backing up {BUCKET}"] * 2 + ["remove the backup plan"]


def test_turning_off_a_selection_for_two_buckets_names_both():
    b = FakeBackup()
    b.add_plan(BUCKET, resources=[f"arn:aws:s3:::{BUCKET}", "arn:aws:s3:::example-other-bucket"])
    assert plan_on(FakeS3(), b, "off").calls[0].purpose == \
        f"stop backing up example-other-bucket, {BUCKET}"


def test_turning_off_a_selection_with_no_resources_says_nothing():
    b = FakeBackup()
    ident = b.add_plan(BUCKET)
    next(v for v in b.selections.values() if v["plan"] == ident)["Resources"] = []
    assert plan_on(FakeS3(), b, "off").calls[0].purpose == "stop backing up nothing"


# ------------------------------------------------------------------ backups: apply on partial answers

def result():
    return ApplyResult(BUCKET, REGION, "failed")


class NoIdBackup(FakeBackup):
    """AWS Backup making the plan but answering without its id."""

    def create_backup_plan(self, BackupPlan, BackupPlanTags):
        super().create_backup_plan(BackupPlan, BackupPlanTags)
        return {}


def test_a_new_plan_answered_without_its_id_stops_and_planning_again_finishes():
    s3, b = FakeS3(), NoIdBackup()
    plan = plan_on(s3, b)
    seen = []
    r = apply_backup(plan, s3, b, ACCOUNT, S, result(), seen.append)
    assert r.status == "failed" and "did not say its id" in r.message
    assert r.calls == seen == [{"operation": "CreateBackupPlan", "ok": True}]
    assert b.made == ["CreateBackupPlan"]
    # the plan is there without a selection: planning again adds only the selection
    again = plan_on(s3, b)
    assert [c.operation for c in again.calls] == ["CreateBackupSelection"]
    assert apply_backup(again, s3, b, ACCOUNT, S, result()).status == "done"


def test_apply_refuses_when_versioning_was_suspended_after_the_plan():
    s3, b = FakeS3(), FakeBackup()
    plan = plan_on(s3, b)
    s3.versioning = "Suspended"
    r = apply_backup(plan, s3, b, ACCOUNT, S, result())
    assert r.status == "refused" and r.calls == [] and b.made == []


def test_apply_off_works_while_versioning_is_suspended():
    s3, b = FakeS3(), FakeBackup()
    b.add_plan(BUCKET)
    s3.versioning = "Suspended"
    plan = plan_on(s3, b, "off")
    r = apply_backup(plan, s3, b, ACCOUNT, S, result())
    assert r.status == "done" and find(b, BUCKET) is None


def test_on_off_on_again_reads_back_each_time():
    s3, b = FakeS3(), FakeBackup()
    for schedule, days in (("daily", 1), ("off", None), ("monthly", MAX_DAYS)):
        r = apply_backup(plan_on(s3, b, schedule, days), s3, b, ACCOUNT, S, result())
        assert r.status == "done", r.message
    assert describe_backup(find(b, BUCKET)) == f"monthly, kept {MAX_DAYS} days"
    assert MANAGED and BACKUP_ROLE  # the stand-ins' made-up names
