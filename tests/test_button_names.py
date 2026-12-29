"""Every S3 plan names its last button (2026-12-23): a thing being made
says what is made, a plain edit says Save changes, a delete says Delete and the kind of thing (never its name: a long
one is wider than a small screen), giving access says Give access and taking it away Remove access. A plan that removes
files or turns off a protection says what it does, never Save changes.
The console's "Make these changes" is only its fallback. Sample mode only: the made-up account, no AWS calls."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone

import pytest
from kept_people import who as who_is
from tidewater_s3.plan import Call, Plan
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings
from tidewater_s3 import web as WEB
from tidewater_s3.web import BucketsTool
from tidewater_toolkit.serve import Person

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
PERSON = Person("sam-rivera", "admin")
BUCKET = "chen-li-dev-use1-a9r4"
POINT_BUCKET, POINT = "crm-prod-use1-k3x9", "sales-finance"
TABLE_BUCKET = "analytics-lake"
SAVE = "Save changes"
ROLE = "arn:aws:iam::111122223333:role/reports"

# Every form the tool draws: its key, what it is drawn for, what a person fills in, and its plan's last button.
FORMS = [
    ("s3_bucket", {}, {"sensitivity": "internal"}, "Create bucket"),
    ("s3_bucket_notify", {"bucket": BUCKET}, {"target": "arn:aws:sqs:us-east-1:111122223333:orders", "event": "created"}, SAVE),
    ("s3_bucket_cors", {"bucket": BUCKET}, {"origins": ["https://app.example.com"]}, SAVE),
    ("s3_bucket_scan", {"bucket": BUCKET}, {}, SAVE),
    ("s3_bucket_network", {"bucket": BUCKET}, {"ids": ["vpce-0a1b2c3d4e5f60718"]}, SAVE),
    ("s3_bucket_access_point", {"bucket": BUCKET}, {"point": "reports"}, "Create access point"),
    ("s3_bucket_access_point_grant", {"bucket": POINT_BUCKET, "point": POINT}, {"who": who_is("ana.ruiz")}, "Give access"),
    ("s3_bucket_table_bucket", {}, {"name": "sales-tables", "environment": "dev"}, "Create table bucket"),
    ("s3_bucket_table_namespace", {"bucket": TABLE_BUCKET, "region": "us-east-1"}, {"namespaces": ["finance"]}, "Add namespace"),
    ("s3_bucket_table_namespace", {"bucket": TABLE_BUCKET, "region": "us-east-1"}, {"namespaces": ["finance", "hr"]},
     "Add namespaces"),
    ("s3_bucket_table_maintenance", {"bucket": TABLE_BUCKET, "region": "us-east-1"}, {"choice": "off"}, SAVE),
    ("s3_bucket_tiering", {"bucket": BUCKET}, {}, SAVE),
    ("s3_bucket_storage", {"bucket": BUCKET}, {"storage": "smart"}, SAVE),
    ("s3_bucket_clean_up", {"bucket": "shop-prod-use1-w7c2", "kind": "old"}, {}, "Delete earlier versions"),
    ("s3_bucket_inventory", {"bucket": BUCKET}, {}, SAVE),
    ("s3_bucket_lock", {"bucket": BUCKET}, {}, SAVE),
    ("s3_bucket_limit", {"bucket": BUCKET}, {"limit_gb": "5"}, SAVE),
    ("s3_bucket_metrics", {}, {"bucket": "campaigns-qa-use1-m4q1"}, "Turn on for $4.80 a month"),
    ("s3_bucket_access", {"bucket": BUCKET}, {"who": who_is("ana.ruiz")}, "Give access"),
    ("s3_bucket_grant", {"bucket": BUCKET}, {"principal": ROLE, "mode": "read"}, "Give access"),
    ("s3_bucket_adopt", {"bucket": "old-website-backup-2019"}, {"owner": "sales", "project": "crm", "environment": "prod"}, "Manage bucket"),
    ("s3_bucket_change", {"bucket": BUCKET}, {"description": "notes"}, SAVE),
    ("s3_bucket_replicate", {"bucket": BUCKET}, {"destination": "crm-prod-use1-k3x9"}, SAVE),
    ("s3_bucket_backup", {"bucket": BUCKET}, {}, SAVE),
]

# The buttons that open straight on a plan, with no form.
BUTTONS = [
    ({"action": "delete", "bucket": "example-cache--use1-az4--x-s3"}, "Delete bucket"),
    ({"action": "empty", "bucket": BUCKET}, "Empty bucket"),
    ({"action": "fix", "bucket": "dana-kowal-dev-use1-s5p2"}, "Repair"),
    ({"action": "access-point", "bucket": POINT_BUCKET, "fields": {"do": "remove", "point": POINT}}, "Delete access point"),
    ({"action": "metrics", "bucket": "campaigns-qa-use1-m4q1"}, "Turn on for $4.80 a month"),     # these two keep their words
    ({"action": "lens"}, "Turn on (free)"),
]


# Plans that take something away, delete, remove files or turn off a protection: none says Save changes.
ADOPT = {"owner": "sam-rivera", "environment": "dev", "sensitivity": "internal", "retention": "never", "purpose": "templates"}
TAKES_AWAY = [
    ({"action": "revoke", "bucket": POINT_BUCKET,
      "fields": {"principal": "arn:aws:iam::444455556666:role/reporting-reader", "mode": "read", "folder": "curated/"}},
     "Remove access"),
    ({"action": "empty", "bucket": "campaigns-qa-use1-m4q1", "fields": {"stop": True}}, "Stop emptying"),
    ({"action": "adopt", "bucket": "old-website-backup-2019", "fields": ADOPT}, "Manage bucket"),
    ({"action": "backup", "bucket": "ledger-prod-use1-f2a8", "fields": {"schedule": "off"}}, "Turn off backups"),
    ({"action": "scan", "bucket": "prod-support-attachments-111122223333-eu-west-1", "fields": {"choice": "off"}},
     "Turn off malware scanning"),
    ({"action": "network", "bucket": "ledger-prod-use1-f2a8", "fields": {"choice": "any"}}, "Turn off network-only access"),
    ({"action": "replicate", "bucket": "ledger-prod-use1-f2a8", "fields": {"destination": "off"}}, "Turn off replication"),
    ({"action": "change", "bucket": BUCKET, "fields": {"retention": "7"}}, "Save and delete old files"),
    ({"action": "change", "bucket": BUCKET, "fields": {"add_folders": ["tmp=3"]}}, "Save and delete old files"),
    ({"action": "storage", "bucket": BUCKET, "fields": {"old_version_days": "1"}}, "Delete earlier versions"),
    ({"action": "tables", "bucket": TABLE_BUCKET,
      "fields": {"do": "maintenance", "choice": "on", "unreferenced_days": "1", "noncurrent_days": "1", "region": "us-east-1"}},
     "Save and delete files sooner"),
    ({"action": "tables", "fields": {"do": "analytics", "choice": "off", "region": "us-east-1"}}, "Turn off analytics"),
]
# The same forms asked for the safe way round: files kept longer, removal turned off. A plain edit.
KEEPS = [
    {"action": "change", "bucket": BUCKET, "fields": {"retention": "60"}},
    {"action": "change", "bucket": BUCKET, "fields": {"retention": "never"}},
    {"action": "storage", "bucket": BUCKET, "fields": {"old_version_days": "30"}},
    {"action": "tables", "bucket": TABLE_BUCKET, "fields": {"do": "maintenance", "choice": "off", "region": "us-east-1"}},
]


@pytest.fixture
def tool(tmp_path, monkeypatch):
    import boto3

    def no_session(*a, **k):
        raise AssertionError("sample mode made a boto3 session")
    monkeypatch.setattr(boto3, "Session", no_session)
    monkeypatch.setattr(boto3, "client", no_session)
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path / "state")
    yield BucketsTool(sm.settings, sm.aws, sm.state, clock=lambda: NOW.timestamp())
    sm.close()


def test_the_list_holds_every_form_the_tool_draws():
    import inspect
    import re
    drawn = set(re.findall(r'f"\{REQUEST_TYPE\}(_[a-z_]+)"', inspect.getsource(WEB.BucketsTool._form)))
    assert {key for key, *_ in FORMS} == {"s3_bucket", *(f"s3_bucket{k}" for k in drawn)}


@pytest.mark.parametrize("key,query,typed,label", FORMS, ids=[f"{f[0]}:{f[3]}" for f in FORMS])
def test_every_forms_plan_names_its_button(tool, key, query, typed, label):
    form = tool.form(key, query, PERSON)
    body = dict(form["submit"]["plan"])
    fields = {f["key"]: f["default"] for f in form["fields"] if f.get("default") not in (None, "")}
    answer = tool.plan({**body, "fields": {**fields, **body.get("fields", {}), **typed}}, PERSON)
    assert answer["status"] == "planned" and answer["confirm_label"] == label


@pytest.mark.parametrize("body,label", BUTTONS, ids=[b[1] for b in BUTTONS])
def test_every_buttons_plan_names_its_button(tool, body, label):
    answer = tool.plan({"type": "s3_bucket", **body}, PERSON)
    assert answer["status"] == "planned" and answer["confirm_label"] == label


@pytest.mark.parametrize("body,label", TAKES_AWAY, ids=[f"{b[0]['action']}:{b[1]}" for b in TAKES_AWAY])
def test_a_plan_that_takes_away_or_turns_off_says_so(tool, body, label):
    answer = tool.plan({"type": "s3_bucket", **body}, PERSON)
    assert answer["status"] == "planned" and answer["confirm_label"] == label and label != SAVE


@pytest.mark.parametrize("body", KEEPS, ids=[f"{b['action']}:{sorted(b['fields'].items())[0][1]}" for b in KEEPS])
def test_the_safe_way_round_is_a_plain_edit(tool, body):
    answer = tool.plan({"type": "s3_bucket", **body}, PERSON)
    assert answer["status"] == "planned" and answer["confirm_label"] == SAVE


def test_no_button_holds_a_name_so_none_is_wider_than_a_small_screen(tool):
    """The console's button does not wrap: about 40 letters fit a 320-pixel screen beside Cancel, a bucket's name can
    have 63. Every label the tool gives, for the longest names it could meet, stays short and holds no name."""
    long = "a" * 63
    labels = [WEB.confirm_label(plan_of(action, bucket=long)) for action in WEB.ACTIONS]
    labels += [WEB.confirm_label(plan_of("access-point", {"do": do, "point": long[:50]}, bucket=long)) for do in WEB.AP.DOS]
    labels += [WEB.confirm_label(plan_of("tables", {"do": do, "name": long}, bucket=long)) for do in WEB.TABLES.DOS]
    labels += [label for _, label in TAKES_AWAY] + [label for *_, label in FORMS] + [label for _, label in BUTTONS]
    for label in labels:
        assert len(label) <= 30 and "aaa" not in label, label


def test_file_removal_turned_on_for_a_table_bucket_says_so():
    def maintenance(new, was):
        plan = plan_of("tables", {"do": "maintenance", "name": "lake", "removal": new}, bucket="lake")
        return WEB.confirm_label(replace(plan, before={"bucket": {"removal": was}}))
    on = {"status": "enabled", "unreferenced_days": 3, "noncurrent_days": 10}
    off = {"status": "disabled"}
    assert maintenance(on, off) == "Turn on file removal"
    assert maintenance({**on, "noncurrent_days": 5}, on) == "Save and delete files sooner"
    assert maintenance({**on, "noncurrent_days": 30}, on) == maintenance(off, on) == maintenance(on, on) == SAVE


def test_a_lifecycle_that_removes_sooner_is_named_and_one_that_keeps_longer_is_not():
    def lifecycle(new, was, action="change"):
        call = Call("PutBucketLifecycleConfiguration", {"Bucket": "b", "LifecycleConfiguration": {"Rules": []}}, "x")
        return WEB.confirm_label(Plan("b", "us-east-1", "111122223333", {}, (call,), {"lifecycle": new}, action=action,
                                      before={"lifecycle": was}))
    rule = {"expire_days": 30, "old_version_days": 7}
    assert lifecycle({"r": {**rule, "expire_days": 7}}, {"r": rule}) == "Save and delete old files"
    assert lifecycle({"r": rule}, {"r": {**rule, "expire_days": None}}) == "Save and delete old files"
    assert lifecycle({"r": rule, "folder": {"expire_days": 3}}, {"r": rule}) == "Save and delete old files"
    assert lifecycle({"r": {**rule, "old_version_days": 1}}, {"r": rule}, "storage") == "Delete earlier versions"
    assert lifecycle({"r": {**rule, "expire_days": None}}, {"r": rule}) == SAVE
    assert lifecycle({"r": {**rule, "expire_days": 90, "old_version_days": 30}}, {"r": rule}) == SAVE
    assert lifecycle({"r": rule}, {"r": rule}, "tiering") == SAVE
    # No lifecycle call in the plan: nothing is removed, whatever the bucket's rules say beside it.
    assert WEB.confirm_label(replace(plan_of("change"), expected={"lifecycle": {"r": rule}}, before={"lifecycle": {}})) == SAVE


def test_a_protection_is_named_only_when_it_is_turned_off():
    for action, (key, off, label) in WEB.OFF_LABELS.items():
        assert WEB.confirm_label(plan_of(action, {key: off})) == label != SAVE
        assert WEB.confirm_label(plan_of(action, {key: "on"})) == SAVE
    assert set(WEB.OFF_LABELS) == {"backup", "scan", "network"}
    off = replace(plan_of("replicate"), expected={"replication": None})
    assert WEB.confirm_label(off) == "Turn off replication"
    assert WEB.confirm_label(replace(off, expected={"replication": {"rules": []}})) == SAVE
    assert WEB.confirm_label(plan_of("empty", {"stop": False})) == "Empty bucket"
    assert WEB.confirm_label(plan_of("empty", {"stop": True})) == "Stop emptying"


def test_a_plan_with_nothing_to_do_has_no_button_to_name(tool):
    answer = tool.plan({"type": "s3_bucket", "action": "change", "bucket": BUCKET, "fields": {}}, PERSON)
    assert answer["status"] == "nothing to do" and "confirm_label" not in answer


def plan_of(action, request=None, bucket="some-bucket"):
    return Plan(bucket, "us-east-1", "111122223333", request or {}, (Call("PutBucketTagging", {"Bucket": bucket}, "x"),),
                {}, action=action)


def test_every_action_has_a_button_name_and_none_is_the_consoles_fallback():
    for action in WEB.ACTIONS:
        label = WEB.confirm_label(plan_of(action))
        assert label and label != "Make these changes", action
    own = {"create": "Create bucket", "grant": "Give access", "revoke": "Remove access", "adopt": "Manage bucket",
           "fix": "Repair", "delete": "Delete bucket", "empty": "Empty bucket",
           "stop-managing": "Stop managing"}
    for action in WEB.ACTIONS:
        if action in ("access-point", "tables"):
            continue
        assert WEB.confirm_label(plan_of(action)) == own.get(action, SAVE), action
    for action, label in own.items():     # none of these is ever a plain edit
        assert label != SAVE and WEB.confirm_label(plan_of(action, bucket="old-reports")) == label


def test_an_access_point_or_table_plan_is_named_by_what_it_does():
    point = {"add": "Create access point", "remove": "Delete access point", "grant": "Give access", "revoke": "Remove access"}
    for do, label in point.items():
        assert WEB.confirm_label(plan_of("access-point", {"do": do, "point": "some-bucket-reports"})) == label
    assert set(point) == set(WEB.AP.DOS)
    tables = {"new": "Create table bucket", "namespace": "Add namespaces", "maintenance": SAVE, "analytics": SAVE,
              "delete": "Delete table bucket"}
    for do, label in tables.items():
        assert WEB.confirm_label(plan_of("tables", {"do": do, "name": "lake"}, bucket="lake")) == label
    assert set(tables) == set(WEB.TABLES.DOS)
    assert WEB.confirm_label(plan_of("tables", {"do": "namespace", "namespaces": ["sales"]}, bucket="lake")) == "Add namespace"
