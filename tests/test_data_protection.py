"""Data protection group: versioning and object lock together on New bucket and the bucket page. Offline:
sample mode (made-up account) and stubbed clients only."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from conftest import ACCOUNT
from tidewater_s3 import protection as PR
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings
from tidewater_s3.web import BucketsTool, openapi_doc
from tidewater_toolkit import serve
from tidewater_toolkit.serve import Person

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
PERSON = Person("someone", "admin")
FIELDS = {"owner": "sales", "scope": "project", "project": "crm", "environment": "dev", "sensitivity": "internal",
          "retention": 90, "region": "us-east-1"}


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


def group(doc, key):
    return [x for x in doc[key] if x.get("group") == PR.GROUP]


# ------------------------------------------------------------------ New bucket form

def test_new_bucket_has_one_data_protection_group(tool):
    form = tool.form("s3_bucket", {}, PERSON)
    keys = [f["key"] for f in form["fields"]]
    grouped = [f["key"] for f in group(form, "fields")]
    # Encryption sits with Basics and retention leads Advanced settings; the group is its
    # own locked box in the main window: no `more` on any of the three.
    assert grouped == ["versioning", "object_lock", "lock_days"] and all("more" not in f for f in group(form, "fields"))
    start = keys.index("versioning")
    assert keys[start:start + 3] == grouped  # together, so a console without groups still shows them side by side
    fields = {f["key"]: f for f in form["fields"]}
    assert fields["versioning"]["default"] == "on" and [c["value"] for c in fields["versioning"]["choices"]] == ["on"]
    assert fields["versioning"]["group_line"] == PR.GROUP_LINE
    assert [c["value"] for c in fields["object_lock"]["choices"]] == ["off", "governance", "compliance"]
    assert fields["object_lock"]["default"] == "off"
    # The mockup's short names; what a mode means stands under the buttons and follows the answer.
    assert [c["label"] for c in fields["object_lock"]["choices"]] == ["Off", "Governance mode", "Compliance mode"]
    said = fields["object_lock"]["vary"]
    assert said["field"] == "object_lock" and all(v["default"] == k for k, v in said["values"].items())
    assert said["values"]["off"]["help"] == fields["object_lock"]["help"]
    assert said["values"]["governance"]["help"].startswith("Only a special permission can remove a lock. ")
    assert said["values"]["compliance"]["help"].startswith("No one can remove a lock, not even the root user. ")
    assert fields["lock_days"]["pattern"] == "^[0-9]{0,5}$"


def test_versioning_on_or_left_out_plans_the_same(tool):
    a = tool.plan({"action": "create", "fields": {**FIELDS, "code": "ab12"}}, PERSON)
    b = tool.plan({"action": "create", "fields": {**FIELDS, "code": "ab12", "versioning": "on"}}, PERSON)
    assert a["plan"]["calls"] == b["plan"]["calls"]
    assert any(c["operation"] == "PutBucketVersioning" for c in a["plan"]["calls"])


@pytest.mark.parametrize("value", ["off", "suspended", "no"])
def test_versioning_cannot_be_turned_off(tool, value):
    with pytest.raises(PlanRefused) as e:
        tool.plan({"action": "create", "fields": {**FIELDS, "versioning": value}}, PERSON)
    assert "always on" in e.value.problems["versioning"]


def test_governance_lock_with_days_plans_without_a_typed_name(tool):
    answer = tool.plan({"action": "create", "fields": {**FIELDS, "object_lock": "governance", "lock_days": "30"}},
                       PERSON)
    calls = {c["operation"]: c["parameters"] for c in answer["plan"]["calls"]}
    assert calls["CreateBucket"]["ObjectLockEnabledForBucket"] is True
    assert calls["PutObjectLockConfiguration"]["ObjectLockConfiguration"]["Rule"]["DefaultRetention"] == {
        "Mode": "GOVERNANCE", "Days": 30}
    assert answer["confirm_name"] is None


def test_compliance_asks_for_the_name_typed_back_and_apply_refuses_without_it(svc):
    status, answer = svc("POST", "/v1/plan", {"type": "s3_bucket", "action": "create",
                                              "fields": {**FIELDS, "object_lock": "compliance", "lock_days": "1"}})
    assert status == 200, answer
    name = answer["plan"]["bucket"]
    assert answer["confirm_name"] == name
    assert any("CANNOT BE UNDONE" in n for n in answer["plan"]["notes"])
    status, doc = svc("POST", "/v1/apply", {"plan": answer["plan"]})
    assert status == 422 and "confirm" in json.dumps(doc)
    status, doc = svc("POST", "/v1/apply", {"plan": answer["plan"], "confirm": "wrong-name"})
    assert status == 422
    status, doc = svc("POST", "/v1/apply", {"plan": answer["plan"], "confirm": name})
    assert status == 200, doc
    status, page = svc("GET", f"/v1/pages/buckets/{name}")
    facts = {f["label"]: f["value"] for f in group(page, "facts")}
    assert facts == {"Versioning": "on", "Object lock": "compliance mode, 1 day"}


@pytest.mark.parametrize("fields, key", [
    ({"object_lock": "forever"}, "object_lock"),
    ({"object_lock": "governance", "lock_days": "91"}, "lock_days"),
    ({"object_lock": "governance", "lock_days": "ten"}, "lock_days"),
    ({"object_lock": "off", "lock_days": "5"}, "lock_days"),
])
def test_bad_lock_answers_name_their_field(tool, fields, key):
    with pytest.raises(PlanRefused) as e:
        tool.plan({"action": "create", "fields": {**FIELDS, **fields}}, PERSON)
    assert key in e.value.problems


# ------------------------------------------------------------------ bucket page: the current state

def test_bucket_page_shows_the_current_state(svc, sample):
    def facts(prefix):
        status, page = svc("GET", "/v1/pages/buckets/" + bucket(sample, prefix))
        assert status == 200, page
        labels = [f["label"] for f in page["facts"]]
        g = group(page, "facts")
        assert [f["label"] for f in g] == ["Versioning", "Object lock"]
        assert labels.count("Object lock") == 1
        i = labels.index("Versioning")
        assert labels[i + 1] == "Object lock"  # side by side for consoles without groups
        return {f["label"]: f["value"] for f in g}
    assert facts("ledger-prod-use1") == {"Versioning": "on", "Object lock": "governance mode, 2555 days"}
    assert facts("crm-prod-use1") == {"Versioning": "on", "Object lock": "off"}
    assert facts("dana-kowal-dev-use1")["Versioning"] == "suspended (expected on)"


def test_lock_is_read_on_a_bucket_made_without_the_tool_lock(svc, sample):
    # A bucket with a lock the tool did not set (for example adopted): the page still shows it.
    name = bucket(sample, "crm-prod-use1")
    w = sample.aws.world.buckets[name]
    w["lock_enabled"] = True
    w["config"]["object_lock"] = {"ObjectLockEnabled": "Enabled",
                                  "Rule": {"DefaultRetention": {"Mode": "COMPLIANCE", "Years": 1}}}
    status, page = svc("GET", "/v1/pages/buckets/" + name)
    assert {f["label"]: f["value"] for f in group(page, "facts")}["Object lock"] == "compliance mode, 365 days"


class Refuses:
    def get_object_lock_configuration(self, **kw):
        from botocore.exceptions import ClientError
        raise ClientError({"Error": {"Code": "AccessDenied", "Message": "no"}}, "GetObjectLockConfiguration")


class NotSet:
    def get_object_lock_configuration(self, **kw):
        from botocore.exceptions import ClientError
        raise ClientError({"Error": {"Code": "ObjectLockConfigurationNotFoundError", "Message": "none"}},
                          "GetObjectLockConfiguration")


class OnNoRule:
    def get_object_lock_configuration(self, **kw):
        assert kw == {"Bucket": "b", "ExpectedBucketOwner": ACCOUNT}
        return {"ObjectLockConfiguration": {"ObjectLockEnabled": "Enabled"}}


def test_read_lock_answers():
    assert PR.read_lock(NotSet(), "b", ACCOUNT) is None
    assert PR.read_lock(OnNoRule(), "b", ACCOUNT) == {"mode": None, "days": None}
    with pytest.raises(Exception):
        PR.read_lock(Refuses(), "b", ACCOUNT)


def test_detail_facts_in_plain_words():
    on = {"versioning": "Enabled", "tags": {}}
    assert PR.detail_facts(Refuses(), "b", ACCOUNT, on)[1]["value"] == "could not read just now"
    assert PR.detail_facts(OnNoRule(), "b", ACCOUNT, on)[1]["value"].startswith("on, no default lock")
    assert PR.detail_facts(NotSet(), "b", ACCOUNT, {"versioning": None, "tags": {}})[0]["value"] == \
        "never turned on (expected on)"
    # A bucket the tool made with a lock: describe already read it, so no second read; a lost lock says so.
    tagged = {"versioning": "Enabled", "tags": {"TwObjectLock": "governance=30"}, "object_lock": None}
    assert PR.detail_facts(Refuses(), "b", ACCOUNT, tagged)[1]["value"] == "off (expected on)"


def test_the_page_makes_no_changes(svc, sample):
    before = json.dumps(sample.aws.world.buckets, default=str, sort_keys=True)
    for prefix in ("ledger-prod-use1", "crm-prod-use1"):
        svc("GET", "/v1/pages/buckets/" + bucket(sample, prefix))
    assert json.dumps(sample.aws.world.buckets, default=str, sort_keys=True) == before
