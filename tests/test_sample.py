"""Sample mode: made-up data for every tab, the Home feed, Needs you, plan and apply, with no AWS. Offline."""

from __future__ import annotations

import io
import json
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import pytest
from tidewater_s3 import cli
from tidewater_s3.sample import ACCOUNT, MEMBERS, Sample, SampleAws
from tidewater_s3.settings import Settings, load_settings
from tidewater_s3.web import BucketsTool, openapi_doc
from tidewater_toolkit import serve

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)



def recent(page: dict) -> list[dict]:
    """The Overview's recent activity, newest first (the console draws it below the board)."""
    return sorted(page["activity"], key=lambda a: a["at"], reverse=True)

@pytest.fixture
def sample(tmp_path, monkeypatch):
    # Any attempt to make a real AWS session fails the test.
    import boto3

    def no_session(*a, **k):
        raise AssertionError("sample mode made a boto3 session")
    monkeypatch.setattr(boto3, "Session", no_session)
    monkeypatch.setattr(boto3, "client", no_session)
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path / "state")
    yield sm
    sm.close()


@pytest.fixture
def svc(sample):
    tool = BucketsTool(sample.settings, sample.aws, sample.state, clock=lambda: NOW.timestamp())
    service = serve.Service(tool, open=True, tool_id=sample.settings.plugin_id, openapi_doc=openapi_doc())

    def call(method: str, path: str, body: dict | None = None):
        status, doc = service.handle(method, path, {}, json.dumps(body).encode() if body is not None else b"")
        return status, doc
    return call


def get(svc, path):
    status, doc = svc("GET", path)
    assert status == 200, (path, doc)
    return doc


def bucket(sample, prefix):
    return next(n for n in sample.aws.world.buckets if n.startswith(prefix + "-"))


def test_the_made_up_account_is_built_by_the_tools_own_plans(sample):
    assert sample.aws.world.seed_errors == []
    assert sample.aws.account_id() == ACCOUNT
    with pytest.raises(RuntimeError):
        sample.aws.session()
    names = sorted(sample.aws.world.buckets)
    assert len(names) == 14       # ten managed, two others, two access-log buckets
    assert sample.settings.plugin_id == "s3-sample"
    assert sample.settings.role_arn == ""
    assert set(sample.settings.org_accounts.values()) == set(MEMBERS.values())


def test_a_call_off_the_allow_list_is_still_refused(sample):
    with pytest.raises(PermissionError):
        sample.aws.s3("us-east-1").get_object(Bucket="x", Key="y")


def test_manifest_follows_the_contract_and_says_sample(svc):
    m = get(svc, "/v1/plugin.json")
    assert serve.check_manifest(m) == []
    assert m["name"] == "S3 buckets (sample data)"
    assert m["id"] == "s3-sample"
    assert [t["label"] for t in m["tabs"]] == ["Overview", "Buckets", "Clean up", "All accounts", "Regions", "Tables"]


def test_home_feed_hero_timeline_and_needs_you(svc):
    ov = get(svc, "/v1/pages/overview")
    assert ov["kind"] == "summary" and ov["example"] is True
    hero = ov["cards"][0]
    assert hero["label"] == "Total size" and hero["unit"] == "TB" and 1 < hero["value"] < 2
    assert len([v for v in hero["series"] if v is not None]) >= 28 and hero["tone"] == "attention"
    assert "this week" in hero["context"]
    # The last 24 hours of activity, newest first, the nightly check among them.
    assert len(recent(ov)) >= 6
    assert any(a["what"].startswith("Check: 1 of 10") for a in recent(ov))
    # Needs you: the questions card and the header count the open items, as the console's own badge does.
    items = get(svc, "/v1/needs?user=sample")["items"]
    assert ov["asks"] == {"count": 3, "title": "Needs you", "tone": "attention", "line": "3 questions about your buckets."}
    assert ov["head"]["needs"] == len(items) == 3
    assert sorted(i["id"].split(":")[0] for i in items) == ["differs", "size", "threat"]
    labels = {c["label"] for c in ov["cards"]}
    assert {"Buckets", "Objects", "Est. monthly cost", "Possible saving", "Over size limit"} <= labels
    kinds = [p["kind"] for r in ov["board"] for p in r["panels"]]
    assert kinds == ["stat", "stat", "stat", "tile", "note", "hero", "ranked", "split", "figures", "bars", "kpis", "trend", "figures",
                     "note", "stat", "tile", "kpis", "timeline"]
    assert "attention" in {c["tone"] for c in ov["checks"]}


def test_now_box_and_agent_row(svc):
    st = get(svc, "/v1/status")
    assert st["tone"] == "attention" and st["line"] == "10 buckets checked, 1 no longer matches your rules."
    agent = get(svc, "/v1/agents")["agents"][0]
    assert agent["last_run"] == "2026-12-15T02:30:00Z" and agent["count"]["value"] == 10


def test_every_tab_and_every_bucket_page_answers(svc, sample):
    rows = get(svc, "/v1/pages/buckets")["rows"]
    assert len(rows) == 10
    assert [r["tone"] for r in rows].count("attention") == 1
    assert len(get(svc, "/v1/pages/regions")["rows"]) == 2
    every = get(svc, "/v1/pages/accounts")["rows"]
    # G9: the made-up organization adds the home account and names one suspended and one closed account, left out.
    accounts = [r for r in every if not r["key"].startswith("left-out/")]
    assert {r["status"] for r in accounts} == {"analytics", "sandbox", "example-shop"}
    assert sorted(r["title"] for r in every if r["key"].startswith("left-out/")) == ["old-marketing", "retired-test"]
    for r in rows:
        d = get(svc, r["open"])
        assert d["kind"] == "detail" and d["facts"]
        facts = {f["label"]: f["value"] for f in d["facts"]}
        assert "could not read just now" not in facts.values(), (r["key"], facts)
    for r in accounts:
        d = get(svc, r["open"])
        assert d["kind"] == "detail"
    member = next(r for r in accounts if "/warehouse-prod-" in r["key"])
    assert get(svc, member["open"])["status"] == "As set up"
    # Pages that show what the sample set up.
    facts = lambda prefix: {f["label"]: f["value"] for f in get(svc, "/v1/pages/buckets/" + bucket(sample, prefix))["facts"]}
    assert facts("ledger-prod-use1")["Backups"].startswith("daily")
    assert facts("ledger-prod-use1")["Replication"] != "off"
    assert facts("shop-prod-use1")["CORS"] == "read from https://shop.example.com"
    assert facts("models-prod-euw1")["Archive tiers"] != "off"
    assert facts("crm-prod-use1")["Request metrics"] == "on"
    assert "Emptying" in facts("campaigns-qa-use1")
    assert get(svc, "/v1/pages/buckets/" + bucket(sample, "campaigns-qa-use1"))["status"] == "As set up"


def test_every_form_answers(svc, sample):
    name = bucket(sample, "crm-prod-use1")
    form = get(svc, "/v1/forms/s3_bucket")
    name_field = next(f for f in form["fields"] if f["key"] == "name")
    assert name_field["suggest"] == "{project}-{environment}-use1-ab12"
    for key in ("change", "notify", "grant", "backup", "cors", "replicate", "tiering", "inventory", "limit"):
        assert get(svc, f"/v1/forms/s3_bucket_{key}?bucket={name}")["kind"] == "form"


def test_new_bucket_plan_and_apply_change_only_the_made_up_account(svc, sample):
    body = {"type": "s3_bucket", "action": "create", "fields": {
        "owner": "hr", "purpose": "payslips", "environment": "prod", "sensitivity": "restricted",
        "retention": "long", "region": "eu-west-1"}}
    status, planned = svc("POST", "/v1/plan", body)
    assert status == 200 and planned["plan"]["calls"][0]["operation"] == "CreateBucket"
    status, done = svc("POST", "/v1/apply", {"plan": planned["plan"]})
    assert status == 200 and done["status"] == "done", done
    made = "hr-prod-euw1-ab12"
    assert made in sample.aws.world.buckets
    rows = get(svc, "/v1/pages/buckets")["rows"]
    assert any(r["key"] == made and r["tone"] == "ok" for r in rows)
    assert recent(get(svc, "/v1/pages/overview"))[0]["what"] == f"Made {made}"


def test_repair_from_needs_you_then_apply_clears_it(svc, sample):
    item = next(i for i in get(svc, "/v1/needs")["items"] if i["id"].startswith("differs:"))
    # Versioning was turned off by hand, so S3 copies none of its files: a backup failed. The repair plan turns it on.
    assert item["kind"] == "backup-failed" and "S3 cannot copy the bucket's files. Versioning is off" in item["why"]
    status, answer = svc("POST", f"/v1/needs/{quote(item['id'])}/answer", {"choice": "repair"})
    assert status == 200 and answer["status"] == "plan"
    ops = [c["operation"] for c in answer["plan"]["calls"]]
    assert ops == ["PutBucketVersioning", "PutBucketPolicy"]
    status, done = svc("POST", "/v1/apply", {"plan": answer["plan"]})
    assert status == 200 and done["status"] == "done"
    assert get(svc, "/v1/status")["tone"] == "ok"
    assert get(svc, "/v1/pages/overview")["asks"]["count"] == 2      # the found threat and the size limit


def test_snooze_takes_an_item_off_the_feed(svc):
    item = next(i for i in get(svc, "/v1/needs")["items"] if i["id"].startswith("size:"))
    # The sample's state folder keeps the real clock, so the snooze must end after today, not after NOW.
    until = (max(NOW, datetime.now(timezone.utc)) + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert svc("POST", f"/v1/needs/{quote(item['id'])}/answer", {"snooze_until": until})[0] == 200
    assert all(not i["id"].startswith("size:") for i in get(svc, "/v1/needs")["items"])
    # Put off: it no longer waits. Health checks still says the size limit needs a look.
    assert get(svc, "/v1/pages/overview")["asks"]["count"] == 2      # the found threat and the bucket whose files are not copied


def test_a_plan_for_every_action_is_made_offline(svc, sample):
    sales, web = bucket(sample, "crm-prod-use1"), bucket(sample, "shop-prod-use1")
    scratch, ml = bucket(sample, "dana-kowal-dev-use1"), bucket(sample, "models-prod-euw1")
    bodies = [
        {"action": "change", "bucket": sales, "fields": {"retention": "long"}},
        {"action": "fix", "bucket": scratch},
        {"action": "metrics", "bucket": sales, "on": False},
        {"action": "grant", "bucket": web, "fields": {"principal": MEMBERS["analytics"], "mode": "read"}},
        {"action": "notify", "bucket": sales, "fields": {"event": "created", "target": f"arn:aws:sqs:us-east-1:{ACCOUNT}:new-exports"}},
        {"action": "backup", "bucket": sales, "fields": {"schedule": "weekly", "days": "90"}},
        {"action": "cors", "bucket": web, "fields": {"shape": "read-upload", "origins": ["https://shop.example.com"]}},
        {"action": "replicate", "bucket": ml, "fields": {"destination": bucket(sample, "prod-support-attachments")}},
        {"action": "tiering", "bucket": sales, "fields": {"choice": "on"}},
        {"action": "inventory", "bucket": sales, "fields": {"frequency": "weekly"}},
        {"action": "limit", "bucket": ml, "fields": {"limit_gb": "800"}},
        {"action": "empty", "bucket": scratch},
    ]
    for b in bodies:
        status, doc = svc("POST", "/v1/plan", {"type": "s3_bucket", **b})
        assert status == 200, (b, doc)
        assert doc["plan"]["calls"], b
    # A member account's managed bucket plans through the same route.
    status, doc = svc("POST", "/v1/plan", {"type": "s3_bucket", "account": "analytics", "action": "fix",
                                           "bucket": "warehouse-prod-use1-u2h7"})
    assert status == 200
    # Deleting a bucket with objects is refused, as in AWS.
    status, doc = svc("POST", "/v1/plan", {"type": "s3_bucket", "action": "delete", "bucket": sales})
    assert status == 422


def test_cli_serve_sample_needs_no_aws(tmp_path, monkeypatch):
    seen = {}

    def fake_run(server):
        seen["address"] = server.server_address
        server.server_close()
    monkeypatch.setattr(cli, "run_server", fake_run)

    class NoAws:
        def __getattr__(self, name):
            raise AssertionError(f"sample serve used the real AWS access ({name})")
    settings = tmp_path / "s.toml"
    settings.write_text(f'state_dir = "{tmp_path / "real-state"}"\n')
    out = io.StringIO()
    code = cli.main(["serve", "--sample", "--open", "--port", "0", "--settings", str(settings)], aws=NoAws(), out=out)
    assert code == 0, out.getvalue()
    assert "sample data (plug-in id s3-sample), no AWS" in out.getvalue()
    assert not (tmp_path / "real-state").exists()   # the real state folder is never touched


def test_the_sample_setting_turns_it_on(tmp_path):
    s = load_settings(None, environ={"TW_S3_SAMPLE": "true"})
    assert s.sample is True
    assert isinstance(Sample(s, now=lambda: NOW, folder=tmp_path).aws, SampleAws)


def test_the_metrics_card_keeps_long_bucket_names_whole_in_the_list_and_plan(svc):
    form = get(svc, "/v1/forms/s3_bucket_metrics")
    long = [c for c in form["fields"][0]["choices"] if len(c["value"]) > 24 and "already on" not in c["label"]]
    assert long
    for choice in long:
        assert choice["label"] == choice["value"]
        status, planned = svc("POST", "/v1/plan", {**form["submit"]["plan"], "fields": {"bucket": choice["value"]}})
        assert status == 200 and choice["value"] in " ".join(planned["summary"])


def test_free_daily_report_sample_round_trip(svc, sample):
    # On by default, as the report is free: no turn-on button on any page; the plan still works through the API.
    page = get(svc, "/v1/pages/cleanup")
    assert not [a for a in page.get("actions", []) if (a.get("plan") or {}).get("action") == "lens"]
    for on in (True, False):
        body = {"type": "s3_bucket", "action": "lens", "refusal": "plain", "on": on}
        status, planned = svc("POST", "/v1/plan", body)
        assert status == 200 and planned["status"] == "planned"
        status, done = svc("POST", "/v1/apply", {"plan": planned["plan"]})
        assert status == 200 and done["status"] == "done"
        assert bool(sample.aws.world.lens_configs) is on


def test_outside_change_on_overview(sample, svc):
    name = next(iter(sample.aws.world.buckets))
    sample.state.save_outside("us-east-1", [
        {"at": "2026-12-15T14:59:59Z", "what": f"Outside Tidewater · PutBucketPolicy · {name}",
         "kind": "change", "outside": True, "bucket": name, "tone": "attention"}])
    page = get(svc, "/v1/pages/overview")
    assert recent(page)[0]["what"].startswith("Outside Tidewater")
    assert recent(page)[0]["tone"] == "attention"
    changes = next(p for r in page["board"] for p in r["panels"] if p["key"] == "changes")
    assert changes["line"].endswith("1 outside it")


def test_express_form_list_and_overview(svc):
    fields = {"kind": "express", "zone": "use1-az4", "owner": "example", "environment": "dev",
              "sensitivity": "internal", "retention": "30", "region": "us-east-1", "storage": "standard"}
    status, preview = svc("POST", "/v1/plan", {"type": "s3_bucket", "action": "create", "fields": fields})
    assert status == 200, preview
    status, result = svc("POST", "/v1/apply", {"plan": preview["plan"]})
    assert status == 200 and result["status"] == "done", result
    rows = get(svc, "/v1/pages/buckets")["rows"]
    row = next(r for r in rows if r["key"] == preview["bucket"])
    assert row["facets"]["kind"] == "express"
    assert "Express" in get(svc, row["open"])["facts"][0]["value"]
    also = next(p for r in get(svc, "/v1/pages/overview")["board"] for p in r["panels"] if p["key"] == "also")
    assert also["rows"] == [{"label": "S3 Express One Zone, the fastest class", "figure": "2 buckets"}]
