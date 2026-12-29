"""Data protection coverage: versioning, object lock (new and existing buckets) and public access blocking,
on the paths the other tests did not reach. Offline: sample mode's made-up account (boto3 and the network fail
the tests) and small stand-ins; every name and number here is made up."""

from __future__ import annotations

import copy
import json
from datetime import datetime, timezone

import pytest
from botocore.exceptions import ClientError

from tidewater_s3 import protection as PR
from tidewater_s3.apply import apply_plan, compliance_lock, needs_name
from tidewater_s3.lock import plan_lock
from tidewater_s3.plan import Plan
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.sample import ACCOUNT, Sample
from tidewater_s3.settings import Settings
from tidewater_s3.web import BucketsTool
from tidewater_toolkit.serve import Person

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
PERSON = Person("someone", "admin")
OPEN = {"BlockPublicAcls": True, "IgnorePublicAcls": True, "BlockPublicPolicy": True, "RestrictPublicBuckets": True}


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


@pytest.fixture
def tool(sample):
    return BucketsTool(sample.settings, sample.aws, sample.state, clock=lambda: NOW.timestamp())


def bucket(sample, prefix):
    return next(n for n in sample.aws.world.buckets if n.startswith(prefix + "-"))


def world(sample, name):
    return sample.aws.world.buckets[name]


def tag_set(sample, name):
    return world(sample, name)["config"]["tagging"]["TagSet"]


def lock(sample, name, mode="governance", days=None):
    return plan_lock(sample.aws.s3, ACCOUNT, sample.settings, name, mode, days)


def refused(fn, *a, **k):
    with pytest.raises(PlanRefused) as e:
        fn(*a, **k)
    return e.value.problems


def error(code):
    return ClientError({"Error": {"Code": code, "Message": "made up"}}, "Op")


class Flaky:
    """An S3 client that fails one call (from its nth time) or answers another way; the rest go to sample mode."""

    def __init__(self, inner, op, nth=1, code="InternalError", answer=None):
        self.inner, self.op, self.nth, self.code, self.answer, self.seen = inner, op, nth, code, answer, 0

    def __getattr__(self, name):
        real = getattr(self.inner, name)
        if name != self.op:
            return real

        def call(**kw):
            self.seen += 1
            if self.seen >= self.nth:
                if self.answer is not None:
                    return self.answer(real, kw)
                raise error(self.code)
            return real(**kw)
        return call


# ------------------------------------------------------------------ turning object lock on: refusals

@pytest.mark.parametrize("days", [-1, True, False, 3.5, "7"])
def test_lock_days_must_be_a_whole_number(sample, days):
    assert "lock_days" in refused(lock, sample, bucket(sample, "crm-prod-use1"), days=days)


def test_lock_mode_must_be_one_of_the_two(sample):
    assert "governance or compliance" in refused(lock, sample, bucket(sample, "crm-prod-use1"), "forever")["object_lock"]


def test_lock_refused_on_a_bucket_the_tool_does_not_manage(sample):
    name = bucket(sample, "crm-prod-use1")
    for t in tag_set(sample, name):
        if t["Key"] == "ManagedBy":
            t["Value"] = "another-tool"
    assert "buckets it manages" in refused(lock, sample, name)["bucket"]


def test_lock_refused_when_the_tool_lock_was_lost(sample):
    name = bucket(sample, "crm-prod-use1")
    tag_set(sample, name).append({"Key": "TwObjectLock", "Value": "governance=30"})
    problem = refused(lock, sample, name)["object_lock"]
    assert "expected on" in problem and "repair plan puts it back" in problem


@pytest.mark.parametrize("state, words", [(None, "never turned on"), ({"Status": "Suspended"}, "suspended")])
def test_lock_refused_while_versioning_is_not_on(sample, state, words):
    name = bucket(sample, "crm-prod-use1")
    if state is None:
        world(sample, name)["config"].pop("versioning", None)
    else:
        world(sample, name)["config"]["versioning"] = state
    problem = refused(lock, sample, name)["versioning"]
    assert words in problem and "repair plan first" in problem


def test_lock_refused_when_tags_no_longer_say_what_the_bucket_is(sample):
    name = bucket(sample, "crm-prod-use1")
    world(sample, name)["config"]["tagging"]["TagSet"] = [t for t in tag_set(sample, name)
                                                          if t["Key"] == "ManagedBy"]
    assert "adopt it again" in refused(lock, sample, name)["bucket"]


def test_lock_refused_over_fifty_tags(sample):
    name = bucket(sample, "crm-prod-use1")
    have = len(tag_set(sample, name))
    tag_set(sample, name).extend({"Key": f"made-up-{i}", "Value": "x"} for i in range(50 - have))
    assert "50 tags" in refused(lock, sample, name)["object_lock"]


def test_lock_refused_when_the_bucket_is_gone_or_another_accounts(sample):
    assert "bucket" in refused(lock, sample, "no-such-made-up-bucket")
    name = bucket(sample, "crm-prod-use1")
    with pytest.raises(PlanRefused):
        plan_lock(sample.aws.s3, ACCOUNT[::-1], sample.settings, name, "governance")


def test_lock_plan_with_zero_days_means_the_retention_and_only_two_calls(sample):
    name = bucket(sample, "crm-prod-use1")
    p = lock(sample, name, days=0)
    kept = int({t["Key"]: t["Value"] for t in tag_set(sample, name)}["RetentionDays"])
    assert [c.operation for c in p.calls] == ["PutObjectLockConfiguration", "PutBucketTagging"]
    assert p.expected["object_lock"]["days"] == kept and p.expected["versioning"] == "Enabled"
    assert needs_name(p) and not compliance_lock(p)
    assert compliance_lock(lock(sample, name, "compliance", 1))


# ------------------------------------------------------------------ turning object lock on: apply

def apply_lock(sample, p, client=None, confirm="same"):
    return apply_plan(p, client or sample.aws.s3(p.region), ACCOUNT,
                      confirm=p.bucket if confirm == "same" else confirm, sleep=lambda s: None,
                      settings=sample.settings)


@pytest.mark.parametrize("confirm", [None, "", "crm-prod", "CRM-PROD-USE1"])
def test_apply_without_the_exact_name_changes_nothing(sample, confirm):
    name = bucket(sample, "crm-prod-use1")
    p = lock(sample, name, days=5)
    before = json.dumps(world(sample, name), default=str, sort_keys=True)
    r = apply_lock(sample, p, confirm=confirm)
    assert r.status == "refused" and "typed back exactly" in r.message and not r.calls
    assert json.dumps(world(sample, name), default=str, sort_keys=True) == before


def test_apply_refuses_a_lock_plan_with_no_calls(sample):
    p = lock(sample, bucket(sample, "crm-prod-use1"))
    empty = Plan(bucket=p.bucket, region=p.region, account_id=p.account_id, request=p.request, calls=(),
                 expected=p.expected, notes=p.notes, action="lock", before=p.before)
    r = apply_lock(sample, empty)
    assert r.status == "refused" and "only the lock" in r.message


def test_apply_refused_when_versioning_was_suspended_after_the_plan(sample):
    name = bucket(sample, "crm-prod-use1")
    p = lock(sample, name, days=5)
    world(sample, name)["config"]["versioning"] = {"Status": "Suspended"}
    r = apply_lock(sample, p)
    assert r.status == "refused" and "changed after the plan" in r.message
    assert not world(sample, name)["lock_enabled"]


def test_apply_refused_when_a_lock_appeared_after_the_plan(sample):
    name = bucket(sample, "crm-prod-use1")
    p = lock(sample, name, days=5)
    world(sample, name)["lock_enabled"] = True
    world(sample, name)["config"]["object_lock"] = {"ObjectLockEnabled": "Enabled"}
    r = apply_lock(sample, p)
    assert r.status == "refused" and "changed after the plan" in r.message
    assert "Rule" not in world(sample, name)["config"]["object_lock"]


def test_apply_lock_call_fails_nothing_else_made(sample):
    name = bucket(sample, "crm-prod-use1")
    p = lock(sample, name, days=5)
    client = Flaky(sample.aws.s3(p.region), "put_object_lock_configuration", code="AccessDenied")
    r = apply_lock(sample, p, client)
    assert r.status == "failed" and "Setting the object lock failed" in r.message
    assert not world(sample, name)["lock_enabled"]
    assert "TwObjectLock" not in {t["Key"] for t in tag_set(sample, name)}


def test_apply_tag_call_fails_after_the_lock_is_on(sample):
    name = bucket(sample, "crm-prod-use1")
    p = lock(sample, name, days=5)
    client = Flaky(sample.aws.s3(p.region), "put_bucket_tagging")
    r = apply_lock(sample, p, client)
    assert r.status == "failed" and "Writing the bucket's tags failed" in r.message and "Calls before it were made" in r.message
    assert world(sample, name)["lock_enabled"]   # the lock is on: the page shows it, and a new plan is refused
    assert "already on" in refused(lock, sample, name)["object_lock"]


def test_apply_read_back_fails(sample):
    name = bucket(sample, "crm-prod-use1")
    p = lock(sample, name, days=5)
    # Reads before the calls: the before check; the failure comes on the read after them.
    client = Flaky(sample.aws.s3(p.region), "get_bucket_versioning", nth=2)
    r = apply_lock(sample, p, client)
    assert r.status == "failed" and "could not be read back" in r.message
    assert world(sample, name)["lock_enabled"]


def test_apply_s3_keeps_another_lock_says_it_differs(sample):
    name = bucket(sample, "crm-prod-use1")
    p = lock(sample, name, days=5)

    def other(real, kw):
        kw = copy.deepcopy(kw)
        kw["ObjectLockConfiguration"]["Rule"]["DefaultRetention"]["Days"] = 1
        return real(**kw)
    client = Flaky(sample.aws.s3(p.region), "put_object_lock_configuration", answer=other)
    r = apply_lock(sample, p, client)
    assert r.status == "differs" and "object_lock" in r.message
    assert [d["setting"] for d in r.differences] == ["object_lock"]


def test_apply_bucket_gone_after_the_plan(sample):
    name = bucket(sample, "crm-prod-use1")
    p = lock(sample, name, days=5)
    del sample.aws.world.buckets[name]
    r = apply_lock(sample, p)
    assert r.status in ("refused", "failed") and "Nothing was changed" in r.message


def test_compliance_new_bucket_needs_the_name_and_governance_does_not(tool, sample):
    fields = {"owner": "made-up-team", "purpose": "ledger", "environment": "dev", "sensitivity": "internal",
              "retention": "30", "region": "us-east-1", "lock_days": "1"}
    for mode in ("governance", "compliance"):
        try:
            answer = tool.plan({"action": "create", "fields": {**fields, "object_lock": mode}}, PERSON)
        except PlanRefused as e:   # the form's required fields differ: name the problem so the test is fixed
            raise AssertionError(e.problems)
        p = Plan.from_dict(answer["plan"])
        assert compliance_lock(p) == (mode == "compliance") and needs_name(p) == (mode == "compliance")
        if mode == "compliance":
            r = apply_plan(p, sample.aws.s3(p.region), ACCOUNT, confirm="wrong", sleep=lambda s: None,
                           settings=sample.settings)
            assert r.status == "refused" and "compliance mode cannot be undone" in r.message
            assert p.bucket not in sample.aws.world.buckets
            r = apply_plan(p, sample.aws.s3(p.region), ACCOUNT, confirm=p.bucket, sleep=lambda s: None,
                           settings=sample.settings)
            assert r.status == "done", r.message
            assert world(sample, p.bucket)["lock_enabled"]


# ------------------------------------------------------------------ versioning and public access: drift and repair

def fix(tool, name):
    return tool.plan({"action": "fix", "bucket": name}, PERSON)


@pytest.mark.parametrize("state", [{"Status": "Suspended"}, None])
def test_versioning_off_is_repaired_and_read_back(tool, sample, state):
    name = bucket(sample, "crm-prod-use1")
    if state is None:
        world(sample, name)["config"].pop("versioning", None)
    else:
        world(sample, name)["config"]["versioning"] = state
    answer = fix(tool, name)
    calls = answer["plan"]["calls"]
    assert [c["operation"] for c in calls] == ["PutBucketVersioning"]
    assert calls[0]["parameters"]["VersioningConfiguration"] == {"Status": "Enabled"}
    done = tool.apply({"plan": answer["plan"]}, PERSON)
    assert done["status"] == "done", done
    assert world(sample, name)["config"]["versioning"] == {"Status": "Enabled"}
    assert fix(tool, name)["status"] == "nothing to do"


@pytest.mark.parametrize("pab", [
    None,
    {**OPEN, "BlockPublicPolicy": False},
    {k: False for k in OPEN},
    {**OPEN, "RestrictPublicBuckets": False, "IgnorePublicAcls": False},
])
def test_public_access_loosened_or_removed_is_blocked_again(tool, sample, pab):
    name = bucket(sample, "crm-prod-use1")
    if pab is None:
        world(sample, name)["config"].pop("pab", None)
    else:
        world(sample, name)["config"]["pab"] = pab
    answer = fix(tool, name)
    calls = answer["plan"]["calls"]
    assert [c["operation"] for c in calls] == ["PutPublicAccessBlock"]
    assert calls[0]["parameters"]["PublicAccessBlockConfiguration"] == OPEN
    assert not answer.get("confirm_name")   # blocking again needs no typed name
    done = tool.apply({"plan": answer["plan"]}, PERSON)
    assert done["status"] == "done", done
    assert world(sample, name)["config"]["pab"] == OPEN


def test_public_access_repair_that_s3_does_not_keep_says_it_differs(sample):
    from tidewater_s3.change import plan_fix
    name = bucket(sample, "crm-prod-use1")
    world(sample, name)["config"]["pab"] = {k: False for k in OPEN}
    client = sample.aws.s3("us-east-1")
    p = plan_fix(client, ACCOUNT, sample.settings, name, world(sample, name)["region"])

    def half(real, kw):
        kw = copy.deepcopy(kw)
        kw["PublicAccessBlockConfiguration"]["BlockPublicPolicy"] = False
        return real(**kw)
    r = apply_plan(p, Flaky(client, "put_public_access_block", answer=half), ACCOUNT, sleep=lambda s: None, settings=sample.settings)
    assert r.status == "differs" and [d["setting"] for d in r.differences] == ["public_access_block"]


def test_public_access_repair_refused_when_it_changed_again(sample):
    from tidewater_s3.change import plan_fix
    name = bucket(sample, "crm-prod-use1")
    world(sample, name)["config"]["pab"] = {k: False for k in OPEN}
    client = sample.aws.s3("us-east-1")
    p = plan_fix(client, ACCOUNT, sample.settings, name, world(sample, name)["region"])
    world(sample, name)["config"]["pab"] = {**OPEN, "BlockPublicAcls": False}
    r = apply_plan(p, client, ACCOUNT, sleep=lambda s: None, settings=sample.settings)
    assert r.status == "refused" and "changed after the plan" in r.message
    assert world(sample, name)["config"]["pab"]["BlockPublicAcls"] is False


def test_public_access_repair_call_fails(sample):
    from tidewater_s3.change import plan_fix
    name = bucket(sample, "crm-prod-use1")
    world(sample, name)["config"]["pab"] = {k: False for k in OPEN}
    client = sample.aws.s3("us-east-1")
    p = plan_fix(client, ACCOUNT, sample.settings, name, world(sample, name)["region"])
    r = apply_plan(p, Flaky(client, "put_public_access_block", code="AccessDenied"), ACCOUNT, sleep=lambda s: None, settings=sample.settings)
    assert r.status == "failed" and "Blocking public access failed" in r.message


def test_bucket_page_shows_public_access_drift_and_versioning(tool, sample):
    from tidewater_s3.web import openapi_doc
    from tidewater_toolkit import serve
    name = bucket(sample, "crm-prod-use1")
    world(sample, name)["config"]["pab"] = {k: False for k in OPEN}
    world(sample, name)["config"]["versioning"] = {"Status": "Suspended"}
    service = serve.Service(tool, open=True, tool_id=sample.settings.plugin_id, openapi_doc=openapi_doc())
    status, doc = service.handle("GET", "/v1/pages/buckets/" + name, {}, b"")
    assert status == 200, doc
    facts = {f["label"]: f["value"] for f in doc["facts"]}
    assert facts["Versioning"] == "suspended (expected on)"
    assert "lock" not in {a["key"] for a in doc.get("actions", [])}   # no lock offered while versioning is off
    assert doc["tone"] != "ok"


def test_lock_plan_from_an_older_copy_still_refused_when_a_lock_appeared(sample):
    # A plan saved before apply learnt to check: its before has no object_lock, apply still reads the lock.
    name = bucket(sample, "crm-prod-use1")
    p = lock(sample, name, days=5)
    old = Plan(bucket=p.bucket, region=p.region, account_id=p.account_id, request=p.request, calls=p.calls,
               expected=p.expected, notes=p.notes, action="lock",
               before={k: v for k, v in p.before.items() if k != "object_lock"})
    world(sample, name)["lock_enabled"] = True
    world(sample, name)["config"]["object_lock"] = {"ObjectLockEnabled": "Enabled",
                                                   "Rule": {"DefaultRetention": {"Mode": "COMPLIANCE", "Days": 99}}}
    r = apply_lock(sample, old)
    assert r.status == "refused" and "changed after the plan" in r.message
    assert world(sample, name)["config"]["object_lock"]["Rule"]["DefaultRetention"]["Days"] == 99


def test_lock_apply_cannot_read_the_lock_changes_nothing(sample):
    name = bucket(sample, "crm-prod-use1")
    p = lock(sample, name, days=5)
    r = apply_lock(sample, p, Flaky(sample.aws.s3(p.region), "get_object_lock_configuration", code="AccessDenied"))
    assert r.status == "failed" and "Could not read the bucket's settings" in r.message
    assert not world(sample, name)["lock_enabled"]


# ------------------------------------------------------------------ reading and wording

class Answers:
    def __init__(self, answer=None, code=None):
        self.answer, self.code = answer, code

    def get_object_lock_configuration(self, **kw):
        assert kw == {"Bucket": "b", "ExpectedBucketOwner": ACCOUNT}
        if self.code:
            raise error(self.code)
        return self.answer


@pytest.mark.parametrize("answer, lock", [
    (None, None),
    ({}, None),
    ({"ObjectLockConfiguration": {}}, None),
    ({"ObjectLockConfiguration": {"ObjectLockEnabled": "Disabled"}}, None),
    ({"ObjectLockConfiguration": {"ObjectLockEnabled": "Enabled", "Rule": {}}}, {"mode": None, "days": None}),
    ({"ObjectLockConfiguration": {"ObjectLockEnabled": "Enabled",
                                  "Rule": {"DefaultRetention": {"Mode": "GOVERNANCE", "Days": 9}}}},
     {"mode": "GOVERNANCE", "days": 9}),
    ({"ObjectLockConfiguration": {"ObjectLockEnabled": "Enabled",
                                  "Rule": {"DefaultRetention": {"Mode": "COMPLIANCE", "Years": 2}}}},
     {"mode": "COMPLIANCE", "days": 730}),
])
def test_read_lock_every_shape(answer, lock):
    assert PR.read_lock(Answers(answer), "b", ACCOUNT) == lock


@pytest.mark.parametrize("code", ["AccessDenied", "NoSuchBucket", "InternalError"])
def test_read_lock_passes_on_other_errors(code):
    with pytest.raises(ClientError):
        PR.read_lock(Answers(code=code), "b", ACCOUNT)
    assert PR.detail_facts(Answers(code=code), "b", ACCOUNT, {"versioning": "Enabled"})[1]["value"] == \
        "could not read just now"


def test_wording():
    assert [PR.versioning_text(s) for s in ("Enabled", "Suspended", None, "")] == [
        "on", "suspended (expected on)", "never turned on (expected on)", "never turned on (expected on)"]
    assert PR.lock_text(None) == "off" and PR.lock_text({}) == "off"
    assert PR.lock_text({"mode": "GOVERNANCE", "days": 1}) == "governance mode, 1 day"
    on = PR.facts({"versioning": "Enabled"}, {"mode": "COMPLIANCE", "days": 3}, "compliance=3")
    assert on[1]["value"] == "compliance mode, 3 days" and "never off again" in on[1]["details"]
    assert all(f["group"] == PR.GROUP for f in on)
    off = PR.facts({"versioning": "Enabled"}, None, None)
    assert off[1]["value"] == "off" and "Turn on object lock" in off[1]["details"]


@pytest.mark.parametrize("found, offered", [
    ({"versioning": "Enabled", "tags": {}}, True),
    ({"versioning": "Enabled"}, True),
    ({"versioning": "Enabled", "tags": None}, True),
    ({"versioning": "Suspended", "tags": {}}, False),
    ({"versioning": None, "tags": {}}, False),
    ({"versioning": "Enabled", "tags": {"TwEmptying": "2026-12-14"}}, False),
])
def test_offer_lock(found, offered):
    assert PR.offer_lock(found, PR.facts(found, None, None)) is offered
    assert PR.offer_lock(found, PR.facts(found, {"mode": "GOVERNANCE", "days": 1}, None)) is False


@pytest.mark.parametrize("value", [None, "", "on", True])
def test_versioning_on_or_left_out_is_taken(value):
    PR.check_versioning(value)


@pytest.mark.parametrize("value", ["off", "suspended", False, 0, "On"])
def test_versioning_anything_else_refused(value):
    with pytest.raises(PlanRefused) as e:
        PR.check_versioning(value)
    assert e.value.problems == {"versioning": "versioning is always on for a managed bucket. Leave it on; to keep earlier versions for less time, change earlier version days (tw-s3 storage)."}


def test_an_empty_lock_box_is_refused_on_a_bucket_that_never_deletes_files(sample):
    """What the form's help says: "If files are never deleted, enter a number of days"."""
    name = bucket(sample, "crm-prod-use1")
    next(t for t in tag_set(sample, name) if t["Key"] == "RetentionDays")["Value"] = "never"
    assert "enter how many days each version stays locked, like 30." in refused(lock, sample, name)["lock_days"]
    assert lock(sample, name, days=30).expected["object_lock"]["days"] == 30


def test_existing_bucket_form_offers_no_off():
    fields = PR.existing_fields()
    assert [f["key"] for f in fields] == ["object_lock", "lock_days"]
    assert "off" not in [c["value"] for c in fields[0]["choices"]]
    assert "never be turned off" in fields[0]["group_line"]
