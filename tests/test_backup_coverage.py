"""Backup and replication coverage: every plan, refusal, apply and read-back path, with small in-memory
stand-ins for AWS Backup, S3 and S3 Batch Operations (no AWS calls; made-up names only)."""

import copy

import pytest
from tidewater_toolkit.aws import BUSY
from botocore.exceptions import ClientError

from conftest import ACCOUNT
from tidewater_s3 import apply as apply_mod
from tidewater_s3 import backups, replication as rep
from tidewater_s3.apply import ApplyResult, apply_plan
from tidewater_s3.backups import (MAX_DAYS, NEW_PLAN, SCHEDULES, apply_backup, backup_plan, describe_backup, find,
                                  plan_name, summary)
from tidewater_s3.plan import Call
from tidewater_s3.recipe import PlanRefused, TAG_MANAGED_BY
from tidewater_s3.replication import RULE_ID, describe_replication, replication_needs_name, replication_plan
from tidewater_s3.settings import from_dict
from tidewater_s3.trouble import code_words

REGION = "us-east-1"
BUCKET = "example-sales-reports-dev"
DEST = "example-sales-copies-dev"
BACKUP_ROLE = f"arn:aws:iam::{ACCOUNT}:role/tidewater-buckets-backup"
REPL_ROLE = f"arn:aws:iam::{ACCOUNT}:role/tidewater-s3-replication"
OTHER = "444455556666"
NOT_ACCEPTED = code_words("InvalidRequest")     # and InvalidParameterValueException
S = from_dict({"backup_role_arn": BACKUP_ROLE, "replication_role_arn": REPL_ROLE,
               "regions": ["us-east-1", "eu-west-1"], "replication_accounts": [OTHER]})
MANAGED = {TAG_MANAGED_BY: S.managed_by}


def err(code):
    return ClientError({"Error": {"Code": code, "Message": "made up"}}, "Op")


class FakeS3:
    """Just enough S3 for backups (tags) and replication (the rule); fail names methods that raise."""

    def __init__(self, tags=None, config=None):
        self.tags = MANAGED if tags is None else tags
        self.config = config
        self.fail: dict[str, str] = {}
        self.store_as = None  # what S3 keeps when a rule is put (None: as sent)
        self.made: list[str] = []

    def _maybe_fail(self, name):
        if name in self.fail:
            raise err(self.fail[name])

    versioning = "Enabled"

    def get_bucket_versioning(self, Bucket, ExpectedBucketOwner):
        self._maybe_fail("get_bucket_versioning")
        return {"Status": self.versioning} if self.versioning else {}

    def get_bucket_tagging(self, Bucket, ExpectedBucketOwner):
        self._maybe_fail("get_bucket_tagging")
        if not self.tags:
            raise err("NoSuchTagSet")
        return {"TagSet": [{"Key": k, "Value": v} for k, v in self.tags.items()]}

    def get_bucket_request_payment(self, Bucket, ExpectedBucketOwner):
        return {"Payer": "BucketOwner"}

    def get_bucket_replication(self, Bucket, ExpectedBucketOwner):
        self._maybe_fail("get_bucket_replication")
        if not self.config:
            raise err("ReplicationConfigurationNotFoundError")
        return {"ReplicationConfiguration": copy.deepcopy(self.config)}

    def put_bucket_replication(self, Bucket, ExpectedBucketOwner, ReplicationConfiguration):
        self.made.append("PutBucketReplication")
        self._maybe_fail("put_bucket_replication")
        self.config = copy.deepcopy(self.store_as or ReplicationConfiguration)
        return {}

    def delete_bucket_replication(self, Bucket, ExpectedBucketOwner):
        self.made.append("DeleteBucketReplication")
        self.config = None
        return {}


class FakeBackup:
    """AWS Backup's plans and selections, listed one per page so paging is used."""

    def __init__(self):
        self.plans: dict[str, dict] = {}
        self.selections: dict[str, dict] = {}
        self.fail: dict[str, str] = {}
        self.keep_days = None  # AWS keeping another retention than asked (for read-back)
        self.made: list[str] = []
        self._n = 0

    def _id(self, prefix):
        self._n += 1
        return f"{prefix}{self._n}"

    def _maybe_fail(self, name):
        if name in self.fail:
            raise err(self.fail[name])

    @staticmethod
    def _page(items, key, token):
        start = int(token or 0)
        page = {key: items[start:start + 1]}
        if start + 1 < len(items):
            page["NextToken"] = str(start + 1)
        return page

    def add_plan(self, bucket, schedule="daily", days=35, role=BACKUP_ROLE, resources=None, deleted=False,
                 selections=1, rules=True):
        ident = self._id("p")
        rule_list = [{"RuleName": schedule, "TargetBackupVaultName": S.backup_vault,
                      "ScheduleExpression": SCHEDULES.get(schedule, schedule),
                      "Lifecycle": {"DeleteAfterDays": days}}] if rules else []
        self.plans[ident] = {"BackupPlanName": plan_name(bucket), "Rules": rule_list,
                             **({"DeletionDate": "2026-12-01"} if deleted else {})}
        for _ in range(selections):
            self.selections[self._id("s")] = {"plan": ident, "SelectionName": "bucket", "IamRoleArn": role,
                                              "Resources": resources or [f"arn:aws:s3:::{bucket}"]}
        return ident

    def list_backup_plans(self, NextToken=None):
        self._maybe_fail("list_backup_plans")
        items = [{"BackupPlanName": "someone-elses-plan", "BackupPlanId": "zz"}] + [
            {"BackupPlanName": p["BackupPlanName"], "BackupPlanId": i,
             **({"DeletionDate": p["DeletionDate"]} if "DeletionDate" in p else {})} for i, p in self.plans.items()]
        return self._page(items, "BackupPlansList", NextToken)

    def get_backup_plan(self, BackupPlanId):
        return {"BackupPlan": copy.deepcopy(self.plans[BackupPlanId])}

    def list_backup_selections(self, BackupPlanId, NextToken=None):
        items = [{"SelectionId": i} for i, s in self.selections.items() if s["plan"] == BackupPlanId]
        return self._page(items, "BackupSelectionsList", NextToken)

    def get_backup_selection(self, BackupPlanId, SelectionId):
        s = self.selections[SelectionId]
        return {"BackupSelection": {k: v for k, v in s.items() if k != "plan"}}

    def _rules(self, plan):
        rules = copy.deepcopy(plan["Rules"])
        if self.keep_days:
            for r in rules:
                r["Lifecycle"] = {"DeleteAfterDays": self.keep_days}
        return rules

    def create_backup_plan(self, BackupPlan, BackupPlanTags):
        self.made.append("CreateBackupPlan")
        self._maybe_fail("create_backup_plan")
        ident = self._id("p")
        self.plans[ident] = {"BackupPlanName": BackupPlan["BackupPlanName"], "Rules": self._rules(BackupPlan)}
        return {"BackupPlanId": ident}

    def update_backup_plan(self, BackupPlanId, BackupPlan):
        self.made.append("UpdateBackupPlan")
        self.plans[BackupPlanId]["Rules"] = self._rules(BackupPlan)
        return {}

    def create_backup_selection(self, BackupPlanId, BackupSelection):
        self.made.append("CreateBackupSelection")
        self._maybe_fail("create_backup_selection")
        assert BackupPlanId in self.plans, BackupPlanId  # the new plan's id, not the placeholder
        ident = self._id("s")
        self.selections[ident] = {"plan": BackupPlanId, **BackupSelection}
        return {"SelectionId": ident}

    def delete_backup_selection(self, BackupPlanId, SelectionId):
        self.made.append("DeleteBackupSelection")
        del self.selections[SelectionId]
        return {}

    def delete_backup_plan(self, BackupPlanId):
        self.made.append("DeleteBackupPlan")
        del self.plans[BackupPlanId]
        return {}


def result():
    return ApplyResult(BUCKET, REGION, "failed")


def plan_on(s3, b, schedule="daily", days=35, settings=S, overview=None):
    return backup_plan(s3, b, ACCOUNT, settings, BUCKET, REGION, schedule, days, overview)


# --- backups: reading what is there ---------------------------------------------------------------------------

def test_find_pages_through_plans_and_selections_and_skips_deleted_plans():
    b = FakeBackup()
    b.add_plan(BUCKET, deleted=True, selections=0)
    b.add_plan("another-bucket")
    ident = b.add_plan(BUCKET, "weekly", 90, selections=2)
    found = find(b, BUCKET)
    assert found["id"] == ident
    assert found["rules"] == [{"name": "weekly", "vault": S.backup_vault, "schedule": SCHEDULES["weekly"],
                               "days": 90}]
    assert len(found["selections"]) == 2 and all(s["role"] == BACKUP_ROLE for s in found["selections"])
    assert summary(None) is None
    assert find(FakeBackup(), BUCKET) is None


def test_bucket_page_wording():
    assert describe_backup(None) == "off"
    assert describe_backup({"rules": []}) == "plan with no rule"
    assert describe_backup({"rules": [{"schedule": SCHEDULES["monthly"], "days": 400}]}) == "monthly, kept 400 days"
    # a schedule made by hand is shown as AWS has it
    assert describe_backup({"rules": [{"schedule": "cron(0 1 * * ? *)", "days": 7},
                                      {"schedule": SCHEDULES["daily"], "days": 35}]}) == \
        "cron(0 1 * * ? *), kept 7 days; daily, kept 35 days"


# --- backups: plans and refusals --------------------------------------------------------------------------------

@pytest.mark.parametrize("days", [None, "", "seven", 0, MAX_DAYS + 1, 1.5])
def test_days_must_be_a_whole_number_in_range(days):
    with pytest.raises(PlanRefused) as e:
        plan_on(FakeS3(), FakeBackup(), "daily", days)
    assert e.value.problems == {"days": f"give a whole number of days, 1 to {MAX_DAYS}"}


def test_days_typed_with_spaces_and_the_largest_allowed_are_taken():
    assert plan_on(FakeS3(), FakeBackup(), "daily", " 7 ").request["days"] == 7
    assert plan_on(FakeS3(), FakeBackup(), "monthly", MAX_DAYS).request["days"] == MAX_DAYS


def test_off_ignores_days_and_a_bucket_with_no_tags_is_refused():
    plan = plan_on(FakeS3(), FakeBackup(), "off", "anything")
    assert plan.request == {"schedule": "off", "days": None}
    with pytest.raises(PlanRefused, match="adopt it first"):
        plan_on(FakeS3(tags={}), FakeBackup())
    with pytest.raises(PlanRefused, match="adopt it first"):
        plan_on(FakeS3(tags={TAG_MANAGED_BY: "someone-else"}), FakeBackup(), "off")


def test_off_needs_no_backup_role_and_says_already_off():
    plan = plan_on(FakeS3(), FakeBackup(), "off", settings=from_dict({}))
    assert plan.calls == () and plan.expected == {"backup": None}
    assert plan.notes == ("Backups are already off.", "Nothing to do: backups are already as asked.")


def test_off_removes_every_selection_then_the_plan():
    b = FakeBackup()
    ident = b.add_plan(BUCKET, selections=2)
    plan = plan_on(FakeS3(), b, "off")
    assert [c.operation for c in plan.calls] == ["DeleteBackupSelection", "DeleteBackupSelection", "DeleteBackupPlan"]
    assert all(c.parameters["BackupPlanId"] == ident for c in plan.calls)


def test_a_second_matching_selection_is_removed_and_the_first_kept():
    b = FakeBackup()
    b.add_plan(BUCKET, selections=2)
    plan = plan_on(FakeS3(), b)
    assert [c.operation for c in plan.calls] == ["DeleteBackupSelection"]
    assert plan.calls[0].purpose == "remove a selection the tool did not make"


def test_a_plan_with_no_selection_gets_one_and_a_selection_for_more_buckets_is_replaced():
    b = FakeBackup()
    ident = b.add_plan(BUCKET, selections=0)
    plan = plan_on(FakeS3(), b)
    assert [(c.operation, c.parameters["BackupPlanId"]) for c in plan.calls] == [("CreateBackupSelection", ident)]
    b = FakeBackup()
    b.add_plan(BUCKET, resources=[f"arn:aws:s3:::{BUCKET}", "arn:aws:s3:::example-extra"])
    assert [c.operation for c in plan_on(FakeS3(), b).calls] == ["DeleteBackupSelection", "CreateBackupSelection"]


def test_a_plan_with_no_rule_is_updated():
    b = FakeBackup()
    b.add_plan(BUCKET, rules=False)
    assert [c.operation for c in plan_on(FakeS3(), b).calls] == ["UpdateBackupPlan"]


def test_cost_note_with_and_without_a_size():
    with_size = plan_on(FakeS3(), FakeBackup(), overview={"size_gb": 12.5})
    assert any("for one full copy of 12.5 GB" in n for n in with_size.notes)
    assert any("no monthly figure" in n for n in plan_on(FakeS3(), FakeBackup(), overview={}).notes)


def test_reads_that_fail_are_not_hidden():
    s3 = FakeS3()
    s3.fail["get_bucket_tagging"] = "AccessDenied"
    with pytest.raises(ClientError):
        plan_on(s3, FakeBackup())
    b = FakeBackup()
    b.fail["list_backup_plans"] = "AccessDeniedException"
    with pytest.raises(ClientError):
        plan_on(FakeS3(), b)


# --- backups: apply and read-back -------------------------------------------------------------------------------

def test_apply_turns_on_with_the_new_plan_id_and_reports_each_call():
    b, s3, seen = FakeBackup(), FakeS3(), []
    plan = plan_on(s3, b)
    assert plan.calls[1].parameters["BackupPlanId"] == NEW_PLAN
    r = apply_backup(plan, s3, b, ACCOUNT, S, result(), seen.append)
    assert (r.status, r.message) == ("done", "Backups set, read back and as planned.")
    assert seen == r.calls == [{"operation": "CreateBackupPlan", "ok": True},
                               {"operation": "CreateBackupSelection", "ok": True}]
    assert summary(find(b, BUCKET)) == plan.expected["backup"]
    # planned again: nothing to do
    assert plan_on(s3, b).calls == ()


def test_apply_off_reads_back_off():
    b, s3 = FakeBackup(), FakeS3()
    b.add_plan(BUCKET)
    plan = plan_on(s3, b, "off")
    r = apply_backup(plan, s3, b, ACCOUNT, S, result())
    assert (r.status, r.message) == ("done", "Backups are off, read back.")
    assert b.made == ["DeleteBackupSelection", "DeleteBackupPlan"] and find(b, BUCKET) is None


def test_apply_refuses_when_the_plan_cannot_be_made_again():
    b, s3 = FakeBackup(), FakeS3()
    plan = plan_on(s3, b)
    s3.fail["get_bucket_tagging"] = "AccessDenied"
    r = apply_backup(plan, s3, b, ACCOUNT, S, result())
    assert r.status == "refused" and "could not be read" in r.message and b.made == []


def test_apply_stops_at_the_first_failed_call_and_says_which():
    b, s3, seen = FakeBackup(), FakeS3(), []
    plan = plan_on(s3, b)
    b.fail["create_backup_selection"] = "InvalidParameterValueException"
    r = apply_backup(plan, s3, b, ACCOUNT, S, result(), seen.append)
    assert r.status == "failed"
    assert r.message == (f"Adding the bucket to the backup plan failed. Calls before it were made; plan again to finish. {NOT_ACCEPTED}")
    assert seen == r.calls == [{"operation": "CreateBackupPlan", "ok": True},
                               {"operation": "CreateBackupSelection", "ok": False,
                                "error": "InvalidParameterValueException"}]
    # planned again, only the missing selection is left
    assert [c.operation for c in plan_on(s3, b).calls] == ["CreateBackupSelection"]


def test_apply_first_call_failing_without_progress_callback():
    b, s3 = FakeBackup(), FakeS3()
    plan = plan_on(s3, b)
    b.fail["create_backup_plan"] = "LimitExceededException"
    r = apply_backup(plan, s3, b, ACCOUNT, S, result())
    assert r.status == "failed" and r.message.startswith("Making the backup plan failed")
    assert b.plans == {}


def test_apply_says_when_read_back_fails():
    b, s3 = FakeBackup(), FakeS3()
    plan = plan_on(s3, b)

    real = b.list_backup_plans
    calls = {"n": 0}

    def list_then_fail(**kw):  # the rebuild reads twice (two pages); read-back fails
        calls["n"] += 1
        if b.made:
            raise err("ThrottlingException")
        return real(**kw)

    b.list_backup_plans = list_then_fail
    r = apply_backup(plan, s3, b, ACCOUNT, S, result())
    assert r.status == "failed"
    assert r.message == "The calls were made but the backup plan could not be read back." + " " + BUSY
    assert b.made == ["CreateBackupPlan", "CreateBackupSelection"]


def test_apply_says_when_aws_kept_something_else():
    b, s3 = FakeBackup(), FakeS3()
    plan = plan_on(s3, b, "weekly", 90)
    b.keep_days = 30
    r = apply_backup(plan, s3, b, ACCOUNT, S, result())
    assert (r.status, r.message) == ("differs", "Read back, and the backup plan is not as planned.")
    [d] = r.differences
    assert d["setting"] == "backup" and d["expected"]["rules"][0]["days"] == 90 and d["found"]["rules"][0]["days"] == 30


# --- apply_plan: no access given ---------------------------------------------------------------------------------

class Located(FakeS3):
    def get_bucket_location(self, Bucket, ExpectedBucketOwner):
        return {}


def test_apply_plan_refuses_backup_and_replication_without_access():
    s3 = Located()
    plan = plan_on(s3, FakeBackup())
    r = apply_plan(plan, s3, ACCOUNT, settings=S)
    assert (r.status, r.message) == ("refused", "No AWS Backup access was given. Nothing was changed.")
    rplan = repl_plan(Located(), monkeypatch=None)
    r = apply_plan(rplan, Located(), ACCOUNT, settings=S)
    assert r.status == "refused" and r.message.startswith("No access to the destination")


# --- replication: refusals --------------------------------------------------------------------------------------

def bucket_state(versioning="Enabled", kms_key=None, lock=None, tags=None):
    return {"tags": MANAGED if tags is None else tags, "versioning": versioning,
            "encryption": {"kms_key": kms_key}, "object_lock": lock}


@pytest.fixture
def world(monkeypatch):
    """Source and destination as describe() would read them; the destination is in eu-west-1."""
    state = {BUCKET: bucket_state(), DEST: bucket_state()}
    monkeypatch.setattr(rep, "describe", lambda client, bucket, account: state[bucket])
    monkeypatch.setattr(rep, "locate", lambda client_for, settings, bucket, account: ("eu-west-1", FakeS3()))
    return state


def repl_plan(s3, monkeypatch=None, destination=DEST, settings=S, **kw):
    if monkeypatch is None:  # used outside the world fixture: patch for this call only
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(rep, "describe", lambda client, bucket, account: bucket_state())
            mp.setattr(rep, "locate", lambda *a: ("eu-west-1", FakeS3()))
            return replication_plan(None, s3, ACCOUNT, settings, BUCKET, REGION, destination, **kw)
    return replication_plan(None, s3, ACCOUNT, settings, BUCKET, REGION, destination, **kw)


@pytest.mark.parametrize("change,kw,field,words", [
    ({}, {"destination": ""}, "destination", "name the bucket"),
    ({}, {"dest_account": "12345"}, "account", "twelve-digit"),
    ({}, {"dest_account": "4444-5555-66"}, "account", "twelve-digit"),
    ({BUCKET: bucket_state(versioning="Suspended")}, {}, "bucket", "versioning is off"),
    ({DEST: bucket_state(versioning="Suspended")}, {}, "destination", "versioning is off"),
    ({DEST: bucket_state(tags={})}, {}, "destination", "manages"),
    ({BUCKET: bucket_state(kms_key="arn:aws:kms:us-east-1:111122223333:key/made-up")}, {}, "destination",
     "KMS key"),
    ({BUCKET: bucket_state(lock={"mode": "COMPLIANCE", "days": 30})}, {}, "destination", "object lock"),
    ({BUCKET: bucket_state(kms_key="arn:aws:kms:us-east-1:111122223333:key/made-up")}, {"dest_account": OTHER},
     "account", "not offered yet"),
    ({}, {"folder": "raw/../secret"}, "folder", "literal folder"),
    ({}, {"folder": "./raw"}, "folder", "literal folder"),
    ({}, {"destination": "off", "existing": True}, "existing", "replication on"),
])
def test_replication_refusals(world, change, kw, field, words):
    world.update(change)
    kw = {"destination": DEST, **kw}
    with pytest.raises(PlanRefused) as e:
        replication_plan(None, FakeS3(), ACCOUNT, S, BUCKET, REGION, kw.pop("destination"), **kw)
    assert words in e.value.problems[field]


def test_replication_role_must_be_in_the_buckets_account(world):
    other_role = from_dict({"replication_role_arn": REPL_ROLE.replace(ACCOUNT, OTHER)})
    with pytest.raises(PlanRefused) as e:
        replication_plan(None, FakeS3(), ACCOUNT, other_role, BUCKET, REGION, DEST)
    assert e.value.problems == {"replication_role_arn": "the replication role must be in the bucket's account. Use a role in the bucket's account (tw-s3 setup plans one)."}


def test_off_needs_no_role_and_a_failing_read_is_not_hidden(world):
    plan = replication_plan(None, FakeS3(), ACCOUNT, from_dict({}), BUCKET, REGION, "off")
    assert plan.calls == () and "Replication is already off." in plan.notes and not replication_needs_name(plan)
    s3 = FakeS3()
    s3.fail["get_bucket_replication"] = "AccessDenied"
    with pytest.raises(ClientError):
        replication_plan(None, s3, ACCOUNT, S, BUCKET, REGION, DEST)


def test_locked_source_to_a_locked_destination_is_planned(world):
    world[BUCKET] = bucket_state(lock={"mode": "COMPLIANCE", "days": 30})
    world[DEST] = bucket_state(lock={"mode": "COMPLIANCE", "days": 30})
    plan = replication_plan(None, FakeS3(), ACCOUNT, S, BUCKET, REGION, DEST, folder="/raw/2026/")
    assert plan.request["folder"] == "raw/2026/"
    assert any(n.startswith("From us-east-1 to eu-west-1: new objects in raw/2026/") for n in plan.notes)


def test_one_time_copy_cost_with_and_without_a_count(world):
    counted = replication_plan(None, FakeS3(), ACCOUNT, S, BUCKET, REGION, DEST, existing=True,
                               overview={"objects": 2_000_000, "size_gb": 4.0})
    assert any("about $2.25 for 2,000,000 objects" in n for n in counted.notes)
    assert any("(about $" in n and "for all 4 GB there now" in n for n in counted.notes)
    unknown = replication_plan(None, FakeS3(), ACCOUNT, S, BUCKET, REGION, DEST, existing=True,
                               overview={"objects": "many"})
    assert any("objects not counted yet" in n for n in unknown.notes)


# --- replication: how the bucket page shows rules ----------------------------------------------------------------

def test_bucket_page_wording_for_rules():
    assert describe_replication(None) == describe_replication({"Rules": []}) == "off"
    config = {"Role": REPL_ROLE, "Rules": [
        {"ID": RULE_ID, "Status": "Enabled", "Filter": {"Prefix": "raw/"},
         "DeleteMarkerReplication": {"Status": "Enabled"},
         "Destination": {"Bucket": f"arn:aws:s3:::{DEST}", "Account": OTHER, "StorageClass": "GLACIER_IR"}},
        {"ID": "by-hand", "Status": "Disabled", "Prefix": "old/", "Destination": {}},
        {"ID": "tagged", "Status": "Enabled", "Filter": {"Tag": {"Key": "k", "Value": "v"}},
         "Destination": {"Bucket": f"arn:aws:s3:::{DEST}"}}]}
    assert describe_replication(config) == (  # paused rules last, else by rule ID
        f"to {DEST} (tagged k=v), stored as Standard (not made by this tool); "
        f"to {DEST} in account {OTHER} (folder raw/), stored as Glacier Instant, deletes too; "
        "to ? (folder old/), stored as Standard, deletes too (paused) (not made by this tool)")
    found = rep.summary(config)
    assert [r["folder"] for r in found["rules"]] == ["old/", None, "raw/"]  # sorted by ID; a tag filter has no folder


# --- replication: apply and read-back -----------------------------------------------------------------------------

class FakeControl:
    def __init__(self, fail=None):
        self.fail, self.jobs = fail, []

    def create_job(self, **job):
        if self.fail:
            raise err(self.fail)
        self.jobs.append(job)
        return {"JobId": "job-made-up-1"}


def run_apply(plan, s3, control=None, seen=None):
    control = control or FakeControl()
    return apply_mod._apply_replication(plan, s3, ACCOUNT, result(), lambda _s: None,
                                        seen.append if seen is not None else None, S, REGION,
                                        lambda service, region: control)


@pytest.fixture
def rebuilt_as_planned(monkeypatch, world):
    """apply makes the plan again with the source and destination as the world fixture reads them."""
    def again(client_for, client, *a):
        return replication_plan(client_for, client, *a)
    monkeypatch.setattr(apply_mod, "replication_plan", again)
    return world


def test_apply_sets_the_rule_reads_it_back_and_starts_the_copy(rebuilt_as_planned):
    s3, control, seen = FakeS3(), FakeControl(), []
    plan = repl_plan(s3, True, existing=True)
    r = run_apply(plan, s3, control, seen)
    assert r.status == "done"
    assert r.message == ("Replication set, read back and as planned. "
                         "One-time copy started by S3 (Batch Operations job job-made-up-1).")
    assert seen == r.calls == [{"operation": "PutBucketReplication", "ok": True},
                               {"operation": "CreateJob", "ok": True, "job_id": "job-made-up-1"}]
    assert len(control.jobs) == 1


def test_apply_with_the_rule_already_there_only_starts_the_copy(rebuilt_as_planned):
    s3 = FakeS3()
    s3.config = rep.replication_plan(None, s3, ACCOUNT, S, BUCKET, REGION, DEST).calls[0].parameters[
        "ReplicationConfiguration"]
    plan = repl_plan(s3, True, existing=True)
    assert [c.operation for c in plan.calls] == ["CreateJob"]
    r = run_apply(plan, s3)
    assert r.status == "done" and r.message.startswith("Rule already as planned. One-time copy started")
    assert s3.made == []


def test_replication_apply_off_reads_back_off(rebuilt_as_planned):
    s3 = FakeS3()
    s3.config = rep.replication_plan(None, s3, ACCOUNT, S, BUCKET, REGION, DEST).calls[0].parameters[
        "ReplicationConfiguration"]
    plan = repl_plan(s3, True, destination="off")
    assert replication_needs_name(plan)
    r = run_apply(plan, s3)
    assert (r.status, r.message) == ("done", "Replication is off, read back.")


def test_apply_refuses_when_the_destination_changed_since(rebuilt_as_planned):
    s3 = FakeS3()
    plan = repl_plan(s3, True)
    rebuilt_as_planned[DEST] = bucket_state(versioning="Suspended")
    r = run_apply(plan, s3)
    assert r.status == "refused" and "changed after the plan was made" in r.message and s3.made == []


def test_apply_refuses_when_the_rules_changed_since(rebuilt_as_planned):
    s3 = FakeS3()
    plan = repl_plan(s3, True, deletes=True)
    s3.config = {"Role": REPL_ROLE, "Rules": [{"ID": "by-hand", "Status": "Enabled", "Prefix": "",
                                                "Destination": {"Bucket": "arn:aws:s3:::example-other"}}]}
    r = run_apply(plan, s3)
    assert r.status == "refused" and s3.made == []


def test_apply_says_which_call_failed(rebuilt_as_planned):
    s3, control = FakeS3(), FakeControl()
    plan = repl_plan(s3, True, existing=True)
    s3.fail["put_bucket_replication"] = "AccessDenied"
    r = run_apply(plan, s3, control)
    assert r.status == "failed"
    assert r.message == ("Setting the replication failed. AWS refused this: the tool's role is missing a "
                         "permission for it. Run the tool's setup again, or ask whoever manages the AWS account. "
                         "Nothing was changed.")
    assert control.jobs == []


def test_replication_apply_says_when_read_back_fails(rebuilt_as_planned):
    s3 = FakeS3()
    plan = repl_plan(s3, True)
    real = s3.get_bucket_replication

    def read(**kw):
        if s3.made:
            raise err("SlowDown")
        return real(**kw)

    s3.get_bucket_replication = read
    r = run_apply(plan, s3)
    assert r.status == "failed"
    assert r.message == "The call was made but replication could not be read back." + " " + BUSY


def test_apply_says_when_s3_kept_something_else_and_does_not_start_the_copy(rebuilt_as_planned):
    s3, control = FakeS3(), FakeControl()
    plan = repl_plan(s3, True, existing=True)
    kept = copy.deepcopy(plan.calls[0].parameters["ReplicationConfiguration"])
    kept["Rules"][0]["Destination"]["StorageClass"] = "STANDARD_IA"
    s3.store_as = kept
    r = run_apply(plan, s3, control)
    assert r.status == "differs"
    assert r.message == "Read back, and replication is not as planned. The one-time copy was not started."
    assert r.differences and control.jobs == []


@pytest.mark.parametrize("seen", [None, []])
def test_apply_says_when_the_copy_job_does_not_start(rebuilt_as_planned, seen):
    s3 = FakeS3()
    plan = repl_plan(s3, True, existing=True)
    r = run_apply(plan, s3, FakeControl(fail="InvalidRequest"), seen)
    assert r.status == "failed"
    assert r.message == ("Replication is set and read back, but the one-time copy did not start. "
                         f"Plan again with the copy to retry. {NOT_ACCEPTED}")
    assert r.calls[-1] == {"operation": "CreateJob", "ok": False, "error": "InvalidRequest"}
    if seen is not None:
        assert seen == r.calls


def test_no_job_without_existing_and_a_plan_with_a_job_keeps_its_token(rebuilt_as_planned):
    s3 = FakeS3()
    once = repl_plan(s3, True, existing=True)
    again = repl_plan(s3, True, existing=True)
    token = [c.parameters["ClientRequestToken"] for c in (once.calls[1], again.calls[1])]
    assert token[0] == token[1] and token[0].startswith("tw-s3-")
    assert [c.operation for c in repl_plan(s3, True).calls] == ["PutBucketReplication"]
    assert isinstance(once.calls[1], Call) and once.calls[1].service == "s3control"


def test_reordered_backup_pages_keep_the_reviewed_selection():
    b, s3 = FakeBackup(), FakeS3()
    ident = b.add_plan(BUCKET, selections=3)
    rules = b.plans[ident]["Rules"]
    rules.append(dict(rules[0], RuleName="extra"))
    plan = plan_on(s3, b)
    kept = min(b.selections)
    b.selections = dict(reversed(list(b.selections.items())))
    rules.reverse()
    assert apply_backup(plan, s3, b, ACCOUNT, S, result()).status == "done"
    assert list(b.selections) == [kept]
