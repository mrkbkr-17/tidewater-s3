"""Object lock on an existing managed bucket: the bucket page's Turn on object lock (Data protection) and
`tw-s3 lock`. Offline: sample mode (made-up account) only."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from tidewater_s3 import protection as PR
from tidewater_s3.apply import apply_plan, needs_name
from tidewater_s3.lock import NEVER_OFF, plan_lock
from tidewater_s3.plan import Call, Plan
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings
from tidewater_s3.web import BucketsTool, openapi_doc
from tidewater_toolkit import serve
from tidewater_toolkit.serve import Person

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
PERSON = Person("someone", "admin")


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


@pytest.fixture
def svc(tool, sample):
    service = serve.Service(tool, open=True, tool_id=sample.settings.plugin_id, openapi_doc=openapi_doc())

    def call(method, path, body=None):
        return service.handle(method, path, {}, json.dumps(body).encode() if body is not None else b"")
    return call


def bucket(sample, prefix):
    return next(n for n in sample.aws.world.buckets if n.startswith(prefix + "-"))


def page(svc, name):
    status, doc = svc("GET", "/v1/pages/buckets/" + name)
    assert status == 200, doc
    return doc


def actions(doc):
    return {a["key"]: a for a in doc.get("actions", [])}


def lock_fact(doc):
    return next(f["value"] for f in doc["facts"] if f["label"] == "Object lock")


def plan(svc, name, **fields):
    return svc("POST", "/v1/plan", {"type": "s3_bucket", "action": "lock", "bucket": name, "fields": fields})


# ------------------------------------------------------------------ the bucket page offers it

def test_versioned_unlocked_bucket_offers_turn_on_object_lock(svc, sample):
    name = bucket(sample, "crm-prod-use1")
    doc = page(svc, name)
    assert lock_fact(doc) == "off"
    a = actions(doc)["lock"]
    assert a["label"] == "Turn on object lock" and a["form"] == f"/v1/forms/s3_bucket_lock?bucket={name}"
    details = next(f for f in doc["facts"] if f["label"] == "Object lock")["details"]
    assert "never be turned off" in details


@pytest.mark.parametrize("prefix", ["ledger-prod-use1", "dana-kowal-dev-use1"])
def test_not_offered_when_locked_or_versioning_not_on(svc, sample, prefix):
    # ledger: made with a lock; dana-kowal: versioning suspended.
    assert "lock" not in actions(page(svc, bucket(sample, prefix)))


def test_the_form_is_the_data_protection_group_with_the_never_off_line(svc, sample):
    name = bucket(sample, "crm-prod-use1")
    status, form = svc("GET", f"/v1/forms/s3_bucket_lock?bucket={name}")
    assert status == 200, form
    fields = {f["key"]: f for f in form["fields"]}
    assert list(fields) == ["object_lock", "lock_days"]
    assert all(f["group"] == PR.GROUP for f in form["fields"])
    assert [c["value"] for c in fields["object_lock"]["choices"]] == ["governance", "compliance"]
    assert fields["object_lock"]["default"] == "governance"
    assert "never be turned off" in form["line"] and "typed back" in form["line"]
    assert form["submit"]["plan"] == {"type": "s3_bucket", "action": "lock", "bucket": name}


# ------------------------------------------------------------------ the plan

def test_governance_plan_two_calls_never_off_warning_and_typed_name(svc, sample):
    name = bucket(sample, "crm-prod-use1")
    status, answer = plan(svc, name, object_lock="governance", lock_days="30")
    assert status == 200, answer
    calls = answer["plan"]["calls"]
    assert [c["operation"] for c in calls] == ["PutObjectLockConfiguration", "PutBucketTagging"]
    assert calls[0]["parameters"]["ObjectLockConfiguration"] == {
        "ObjectLockEnabled": "Enabled", "Rule": {"DefaultRetention": {"Mode": "GOVERNANCE", "Days": 30}}}
    tags = {t["Key"]: t["Value"] for t in calls[1]["parameters"]["Tagging"]["TagSet"]}
    assert tags["TwObjectLock"] == "governance=30"
    before = {t["Key"]: t["Value"] for t in sample.aws.world.buckets[name]["config"]["tagging"]["TagSet"]}
    assert {k: v for k, v in tags.items() if k != "TwObjectLock"} == before  # the other tags are kept as they are
    notes = answer["plan"]["notes"]
    assert notes[0] == NEVER_OFF and "CANNOT BE TURNED OFF" in notes[0]
    assert not any("COMPLIANCE MODE" in n for n in notes)
    assert any("already in the bucket are not locked" in n for n in notes)
    assert answer["confirm_name"] == name


def test_compliance_keeps_its_extra_warning(svc, sample):
    name = bucket(sample, "crm-prod-use1")
    status, answer = plan(svc, name, object_lock="compliance", lock_days="1")
    assert status == 200, answer
    notes = answer["plan"]["notes"]
    assert notes[0] == NEVER_OFF
    assert any("COMPLIANCE MODE CANNOT BE UNDONE" in n for n in notes)
    assert answer["confirm_name"] == name


def test_empty_days_means_the_retention(tool, sample):
    name = bucket(sample, "crm-prod-use1")
    kept = int({t["Key"]: t["Value"] for t in sample.aws.world.buckets[name]["config"]["tagging"]["TagSet"]}
               ["RetentionDays"])
    answer = tool.plan({"action": "lock", "bucket": name, "fields": {"object_lock": "governance"}}, PERSON)
    lock = answer["plan"]["calls"][0]["parameters"]["ObjectLockConfiguration"]["Rule"]["DefaultRetention"]
    assert lock == {"Mode": "GOVERNANCE", "Days": kept}


@pytest.mark.parametrize("fields, key", [
    ({"object_lock": "off"}, "object_lock"),
    ({}, "object_lock"),
    ({"object_lock": "forever"}, "object_lock"),
    ({"object_lock": "governance", "lock_days": "ten"}, "lock_days"),
    ({"object_lock": "governance", "lock_days": "99999"}, "lock_days"),
])
def test_bad_answers_name_their_field(tool, sample, fields, key):
    with pytest.raises(PlanRefused) as e:
        tool.plan({"action": "lock", "bucket": bucket(sample, "crm-prod-use1"), "fields": fields}, PERSON)
    assert key in e.value.problems


def test_refused_when_already_locked(tool, sample):
    with pytest.raises(PlanRefused) as e:
        tool.plan({"action": "lock", "bucket": bucket(sample, "ledger-prod-use1"),
                   "fields": {"object_lock": "governance"}}, PERSON)
    assert "already on" in e.value.problems["object_lock"]


def test_refused_when_a_lock_was_set_outside_the_tool(tool, sample):
    name = bucket(sample, "crm-prod-use1")
    w = sample.aws.world.buckets[name]
    w["lock_enabled"] = True
    w["config"]["object_lock"] = {"ObjectLockEnabled": "Enabled"}
    with pytest.raises(PlanRefused) as e:
        tool.plan({"action": "lock", "bucket": name, "fields": {"object_lock": "governance"}}, PERSON)
    assert "already on" in e.value.problems["object_lock"]


def test_refused_when_versioning_is_not_on(tool, sample):
    with pytest.raises(PlanRefused) as e:
        tool.plan({"action": "lock", "bucket": bucket(sample, "dana-kowal-dev-use1"),
                   "fields": {"object_lock": "governance"}}, PERSON)
    assert "repair plan" in e.value.problems["versioning"]


def test_refused_while_emptying_or_replicating(tool, sample):
    name = bucket(sample, "crm-prod-use1")
    w = sample.aws.world.buckets[name]
    w["config"]["replication"] = {"Role": "arn:aws:iam::111122223333:role/r", "Rules": [
        {"ID": "x", "Status": "Enabled", "Priority": 1, "Filter": {"Prefix": ""},
         "DeleteMarkerReplication": {"Status": "Disabled"},
         "Destination": {"Bucket": "arn:aws:s3:::somewhere"}}]}
    with pytest.raises(PlanRefused) as e:
        tool.plan({"action": "lock", "bucket": name, "fields": {"object_lock": "governance"}}, PERSON)
    assert "replication off first" in e.value.problems["object_lock"]
    del w["config"]["replication"]
    w["config"]["tagging"]["TagSet"].append({"Key": "TwEmptying", "Value": "2026-12-14"})
    with pytest.raises(PlanRefused) as e:
        tool.plan({"action": "lock", "bucket": name, "fields": {"object_lock": "governance"}}, PERSON)
    assert "emptying" in e.value.problems["bucket"]


# ------------------------------------------------------------------ apply

def test_apply_needs_the_typed_name_then_locks_and_the_page_shows_it(svc, sample):
    name = bucket(sample, "crm-prod-use1")
    before = json.dumps(sample.aws.world.buckets[name], default=str, sort_keys=True)
    status, answer = plan(svc, name, object_lock="governance", lock_days="7")
    assert status == 200, answer
    status, doc = svc("POST", "/v1/apply", {"plan": answer["plan"]})
    assert status == 422 and "confirm" in json.dumps(doc)
    status, doc = svc("POST", "/v1/apply", {"plan": answer["plan"], "confirm": "not-" + name})
    assert status == 422
    assert json.dumps(sample.aws.world.buckets[name], default=str, sort_keys=True) == before  # nothing changed
    status, doc = svc("POST", "/v1/apply", {"plan": answer["plan"], "confirm": name})
    assert status == 200 and doc["status"] == "done", doc
    after = page(svc, name)
    assert lock_fact(after) == "governance mode, 7 days"
    assert "lock" not in actions(after)
    assert after["tone"] == "ok"   # the nightly check's recipe now includes the lock: nothing differs


def test_compliance_apply_through_the_service(svc, sample):
    name = bucket(sample, "crm-prod-use1")
    status, answer = plan(svc, name, object_lock="compliance", lock_days="1")
    status, doc = svc("POST", "/v1/apply", {"plan": answer["plan"], "confirm": name})
    assert status == 200 and doc["status"] == "done", doc
    assert lock_fact(page(svc, name)) == "compliance mode, 1 day"


def test_repair_and_change_keep_the_lock_afterwards(tool, sample):
    name = bucket(sample, "crm-prod-use1")
    answer = tool.plan({"action": "lock", "bucket": name, "fields": {"object_lock": "governance", "lock_days": "5"}},
                       PERSON)
    assert tool.apply({"plan": answer["plan"], "confirm": name}, PERSON)["status"] == "done"
    fix = tool.plan({"action": "fix", "bucket": name}, PERSON)
    assert fix["status"] == "nothing to do"


def test_sample_refuses_a_lock_while_versioning_is_off(sample):
    from tidewater_s3.sample import SampleError
    name = bucket(sample, "dana-kowal-dev-use1")
    with pytest.raises(SampleError):
        sample.aws.s3("us-east-1").put_object_lock_configuration(
            Bucket=name, ObjectLockConfiguration={"ObjectLockEnabled": "Enabled"})


def test_apply_refuses_lock_plans_with_other_calls_and_other_plans_turning_lock_on(tool, sample):
    name = bucket(sample, "crm-prod-use1")
    doc = tool.plan({"action": "lock", "bucket": name, "fields": {"object_lock": "governance"}}, PERSON)["plan"]
    p = Plan.from_dict(doc)
    client = sample.aws.s3(p.region)
    extra = Call("PutBucketVersioning", {"Bucket": name, "VersioningConfiguration": {"Status": "Enabled"}}, "x")
    sneaky = Plan(bucket=p.bucket, region=p.region, account_id=p.account_id, request=p.request,
                  calls=(*p.calls, extra), expected=p.expected, notes=p.notes, action="lock", before=p.before)
    r = apply_plan(sneaky, client, p.account_id, confirm=name)
    assert r.status == "refused" and "only the lock" in r.message
    as_change = Plan(bucket=p.bucket, region=p.region, account_id=p.account_id, request=p.request,
                     calls=p.calls, expected=p.expected, notes=p.notes, action="change", before=p.before)
    r = apply_plan(as_change, client, p.account_id, confirm=name)
    assert r.status == "refused" and "Only an object lock plan" in r.message
    assert needs_name(p)
    assert not sample.aws.world.buckets[name]["lock_enabled"]


# ------------------------------------------------------------------ command line

def test_cli_dry_run_then_apply_with_confirm(sample, monkeypatch):
    import io
    from tidewater_s3 import cli
    monkeypatch.setattr(cli.LAST_GOOD, "load", lambda path, **k: (sample.settings, "", []))
    name = bucket(sample, "crm-prod-use1")
    out = io.StringIO()
    assert cli.main(["lock", name, "--lock-days", "3"], aws=sample.aws, out=out) == 0
    text = out.getvalue()
    assert text.startswith(f"Object lock for {name}") and "Dry run" in text and "--confirm" in text
    assert "CANNOT BE TURNED OFF" in text and not sample.aws.world.buckets[name]["lock_enabled"]
    out = io.StringIO()
    assert cli.main(["lock", name, "compliance", "--lock-days", "1", "--apply"], aws=sample.aws, out=out,
                    err=io.StringIO()) != 0
    assert not sample.aws.world.buckets[name]["lock_enabled"]
    out = io.StringIO()
    assert cli.main(["lock", name, "--lock-days", "3", "--apply", "--confirm", name], aws=sample.aws, out=out) == 0
    assert sample.aws.world.buckets[name]["lock_enabled"]


def test_cli_without_lock_days_on_a_bucket_that_never_deletes_files(sample, monkeypatch, capsys):
    """`tw-s3 lock NAME` with no --lock-days: refused, asking for the days, and nothing changes where files are never
    deleted; with days it plans. The help of `lock` and `new` and the README say so."""
    import io
    from pathlib import Path
    from tidewater_s3 import cli
    monkeypatch.setattr(cli.LAST_GOOD, "load", lambda path, **k: (sample.settings, "", []))
    name = bucket(sample, "crm-prod-use1")
    tags = sample.aws.world.buckets[name]["config"]["tagging"]["TagSet"]
    next(t for t in tags if t["Key"] == "RetentionDays")["Value"] = "never"
    out, err = io.StringIO(), io.StringIO()
    assert cli.main(["lock", name, "--apply", "--confirm", name], aws=sample.aws, out=out, err=err) != 0
    assert "enter how many days each version stays locked, like 30." in out.getvalue() + err.getvalue()
    assert not sample.aws.world.buckets[name]["lock_enabled"]
    assert cli.main(["lock", name, "--lock-days", "3"], aws=sample.aws, out=io.StringIO()) == 0
    for command in ("lock", "new"):
        with pytest.raises(SystemExit):
            cli.main([command, "--help"])
        assert "needed if files are never deleted" in " ".join(capsys.readouterr().out.split())
    readme = (Path(__file__).parents[1] / "README.md").read_text(encoding="utf-8")
    part = readme.split("### Object lock on an existing bucket", 1)[1].split("\n### ", 1)[0]
    assert "if files are never deleted, enter a number of days" in " ".join(part.split())
