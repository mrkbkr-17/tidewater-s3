"""Owner picker: known people and groups on the New bucket and Change forms, typed name as fallback. Offline."""

from __future__ import annotations

import io
import json
from datetime import datetime, timezone

import pytest
from tidewater_s3 import cli
from tidewater_s3 import owners as O
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings, SettingsError, from_dict
from tidewater_s3.state import State
from tidewater_s3.web import BucketsTool, openapi_doc
from tidewater_toolkit import serve
from tidewater_toolkit.serve import Person

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)


@pytest.fixture
def sample(tmp_path, monkeypatch):
    import boto3

    def no_session(*a, **k):
        raise AssertionError("made a boto3 session")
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

    def call(method: str, path: str, body: dict | None = None):
        status, doc = service.handle(method, path, {}, json.dumps(body).encode() if body is not None else b"")
        assert status == 200, (path, doc)
        return doc
    return call


def owner_field(form):
    return next(f for f in form["fields"] if f["key"] == "owner")


def bucket(sample, prefix):
    return next(n for n in sample.aws.world.buckets if n.startswith(prefix + "-"))


def test_person_slug():
    assert O.person_slug("Ana Ruiz") == "ana-ruiz"
    assert O.person_slug("  Zoë O'Neil ") == "zoe-o-neil"   # accents folded
    assert O.person_slug("42 Jane") == "jane"
    assert O.person_slug("x") is None and O.person_slug("") is None and O.person_slug("4242") is None
    assert len(O.person_slug("A very long display name indeed")) <= 20


def test_known_owners_people_groups_buckets_and_you():
    s = Settings(owner_people={"ana-ruiz": "Ana Ruiz"}, owner_groups={"sales": "Sales team"})
    last = {"at": "x", "result": {"buckets": [{"bucket": "a", "owner": "sales"}, {"bucket": "b", "owner": "sales"},
                                             {"bucket": "c", "owner": "ops"}, {"bucket": "d"}]}}
    rows = O.known_owners(s, last, "Ben Okafor", "id-1")
    assert [r["value"] for r in rows] == ["ben-okafor", "ana-ruiz", "ops", "sales"]
    labels = {r["value"]: r["label"] for r in rows}
    assert labels["ben-okafor"] == "Ben Okafor (you) · person · ben-okafor"
    assert labels["sales"] == "Sales team · group · sales · 2 buckets"
    assert labels["ops"] == "ops · 1 bucket"
    assert labels["ana-ruiz"] == "Ana Ruiz · person · ana-ruiz"
    # A listed person is matched by name, not given a second slug.
    rows = O.known_owners(s, last, "ana ruiz", "id-2")
    assert rows[0]["value"] == "ana-ruiz" and rows[0]["you"] and len(rows) == 3
    # The machine itself is nobody; owners_from_buckets off leaves only the settings.
    assert [r["value"] for r in O.known_owners(Settings(owners_from_buckets=False, owner_groups={"sales": "S"}),
                                               last, "This machine", "local")] == ["sales"]


def test_owner_settings_are_checked():
    ok = from_dict({"owner_people": {"ana-ruiz": "Ana Ruiz"}, "owner_groups": {"sales": "Sales team"}})
    assert ok.owner_groups == {"sales": "Sales team"}
    for bad in ({"owner_people": {"Ana": "Ana"}}, {"owner_groups": {"s": "too short"}},
                {"owner_groups": {"sales": "<b>x</b>"}}, {"owner_groups": {"sales": "x" * 81}},
                {"owner_people": {"sales": "A"}, "owner_groups": {"sales": "B"}}):
        with pytest.raises(SettingsError):
            from_dict(bad)


def test_new_bucket_form_offers_a_searchable_list_with_typed_fallback(svc, tool):
    f = owner_field(svc("GET", "/v1/forms/s3_bucket"))
    assert f["kind"] == "choice" and f["allow_other"] is True and f["search"] is True and f["required"] is True
    assert f["pattern"] == "^[a-z][a-z0-9-]*$" and f["placeholder"]
    labels = {c["value"]: c["label"] for c in f["choices"]}
    assert labels["sales"] == "Sales team · group · sales · 1 bucket"
    assert labels["finance"].endswith("2 buckets")             # two sample buckets carry it
    assert labels["eli-moreau"] == "Eli Moreau · person · eli-moreau"   # a person who owns none yet
    assert labels["marketing"] == "marketing · 1 bucket"       # only on a bucket
    # The signed-in person comes first.
    f = owner_field(tool.form("s3_bucket", {}, Person("u1", "Dana Kowal", ("data_owner",))))
    assert f["choices"][0] == {"value": "dana-kowal", "label": "Dana Kowal (you) · person · dana-kowal · 1 bucket"}
    assert f["default"] == "dana-kowal"                        # filled in with the signed-in person, editable
    assert "default" not in owner_field(tool.form("s3_bucket_change", {"bucket": "some-bucket"}, Person("u1", "Dana Kowal", ())))


def test_a_missing_owner_is_asked_for_in_plain_words(sample, tool):
    service = serve.Service(tool, open=True, tool_id=sample.settings.plugin_id, openapi_doc=openapi_doc())
    status, doc = service.handle("POST", "/v1/plan", {}, json.dumps({"type": "s3_bucket", "action": "create", "fields": {
        "owner": "", "purpose": "x1", "environment": "prod", "sensitivity": "internal", "retention": "long"}}).encode())
    assert status == 422 and "Please pick an Owner (who is responsible for this bucket)." in json.dumps(doc)
    assert "--tag" not in json.dumps(doc)


def test_a_typed_owner_and_a_picked_one_both_plan(svc):
    for owner in ("hr", "chen-li"):
        planned = svc("POST", "/v1/plan", {"type": "s3_bucket", "action": "create", "fields": {
            "owner": owner, "purpose": "payslips", "environment": "prod", "sensitivity": "internal",
            "retention": "long", "region": "eu-west-1"}})
        assert planned["plan"]["bucket"].startswith(f"{owner}-prod-euw1-")


def test_change_form_shows_the_owner_now(svc, sample):
    name = bucket(sample, "crm-prod-use1")
    f = owner_field(svc("GET", f"/v1/forms/s3_bucket_change?bucket={name}"))
    assert f["required"] is False and f["search"] is True
    assert f["help"] == "Now: sales. Leave empty to keep it."      # one line; the plan says the name stays (next test)


def test_change_owner_plans_the_tag_keeps_the_name_and_applies(svc, sample):
    name = bucket(sample, "crm-prod-use1")
    planned = svc("POST", "/v1/plan", {"type": "s3_bucket", "action": "change", "bucket": name,
                                       "fields": {"owner": "ana-ruiz"}})
    plan = planned["plan"]
    assert plan["bucket"] == name
    assert any("Owner changes from Sales team to Ana Ruiz (ana.ruiz). The Owner tag will say ana-ruiz." in n and "cannot rename" in n for n in plan["notes"])
    tagging = [c for c in plan["calls"] if c["operation"] == "PutBucketTagging"]
    assert tagging and {"Key": "Owner", "Value": "ana-ruiz"} in tagging[0]["parameters"]["Tagging"]["TagSet"]
    done = svc("POST", "/v1/apply", {"plan": plan})
    assert done["status"] == "done", done
    tags = {t["Key"]: t["Value"] for t in sample.aws.s3("us-east-1").get_bucket_tagging(Bucket=name)["TagSet"]}
    assert tags["Owner"] == "ana-ruiz"
    assert sample.state.entry(name)["owner"] == "ana-ruiz"       # the picker knows at once
    page = svc("GET", f"/v1/pages/buckets/{name}")
    assert any(f["label"] == "Owner" and f["value"] == "Ana Ruiz (ana.ruiz)" for f in page["facts"])


def test_a_bad_owner_is_refused_on_change(sample, tool):
    name = bucket(sample, "crm-prod-use1")
    service = serve.Service(tool, open=True, tool_id=sample.settings.plugin_id, openapi_doc=openapi_doc())
    status, doc = service.handle("POST", "/v1/plan", {}, json.dumps(
        {"type": "s3_bucket", "action": "change", "bucket": name, "fields": {"owner": "Not A Slug"}}).encode())
    assert status == 422 and "owner" in json.dumps(doc), doc


def test_the_check_records_each_buckets_owner(sample):
    owners = {b["bucket"]: b.get("owner") for b in sample.state.last_check()["result"]["buckets"]}
    assert owners[bucket(sample, "crm-prod-use1")] == "sales"


def test_no_known_owner_is_a_plain_text_field(tmp_path):
    tool = BucketsTool(Settings(state_dir=str(tmp_path)), None, State(str(tmp_path)))
    f = owner_field(tool.form("s3_bucket", {}, Person("u", "", ())))
    assert f["kind"] == "text" and "search" not in f and f["help"] == "Who owns the data, like sales"
    assert "default" not in f
    f = owner_field(tool.form("s3_bucket", {}, Person("u", "Ana Ruiz", ())))
    assert f["default"] == "ana-ruiz"


def test_cli_owners(tmp_path):
    toml = tmp_path / "s.toml"
    toml.write_text(f'state_dir = "{tmp_path}"\n[owner_groups]\nsales = "Sales team"\n')
    out = io.StringIO()
    assert cli.main(["owners", "--settings", str(toml), "--json"], out=out) == 0
    assert json.loads(out.getvalue())[0]["value"] == "sales"
    out = io.StringIO()
    assert cli.main(["owners", "--settings", str(toml)], out=out) == 0
    assert "Sales team · group · sales" in out.getvalue()
