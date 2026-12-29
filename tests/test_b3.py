"""B3: the /v1/ service (console plug-in contract v1), check --save, the nightly timer. All through Stubber."""

import io
import json
import threading
import urllib.request
from pathlib import Path

import pytest
import signed_note
from conftest import ACCOUNT, FakeAws, owner, stub_calls, stub_describe
from tidewater_s3 import cli
from tidewater_s3.plan import Plan
from tidewater_s3.recipe import BucketRequest, build_plan
from tidewater_s3.settings import SettingsError, from_dict
from tidewater_s3.state import State, iso
from tidewater_s3.web import BucketsTool, S3Service, openapi_doc
from tidewater_toolkit import serve
from tidewater_toolkit.testing import SECRET, console_header

ROOT = Path(__file__).resolve().parents[1]
NOW = 1_800_000_000.0
S = from_dict({"regions": ["us-east-1", "eu-west-1"], "layouts": {"lake": ["landing=30", "curated"]}})
REQ = BucketRequest("sales", "exports", "dev", "internal", 90, "us-east-1")
PLAN = build_plan(REQ, S, ACCOUNT)
# What the New bucket form and tw-s3 new make with no storage choice: Intelligent-Tiering from day 0 (storage tiers job).
SMART_PLAN = build_plan(BucketRequest("sales", "exports", "dev", "internal", 90, "us-east-1",
                                      transitions=("INTELLIGENT_TIERING:0",)), S, ACCOUNT)
NAME = PLAN.bucket


def entry(status="ok", name=NAME, diffs=()):
    return {"bucket": name, "region": "us-east-1", "status": status, "message": "m", "differences": list(diffs)}


def check_doc(*entries):
    counts = {}
    for e in entries:
        counts[e["status"]] = counts.get(e["status"], 0) + 1
    clean = all(e["status"] == "ok" for e in entries)
    return {"status": "clean" if clean else "differences", "clean": clean, "managed": len(entries), "counts": counts,
            "unmanaged_skipped": 2, "buckets": list(entries), "errors": []}


@pytest.fixture
def world(tmp_path):
    aws = FakeAws()
    clock = [NOW]
    state = State(tmp_path / "state", clock=lambda: clock[0])
    tool = BucketsTool(S, aws, state, clock=lambda: clock[0])
    service = serve.Service(tool, SECRET, tool_id="buckets", openapi_doc=openapi_doc(), clock=lambda: clock[0])

    class World:
        pass

    w = World()
    w.aws, w.clock, w.state, w.tool, w.service = aws, clock, state, tool, service

    def call(method, path, body=None, roles=(), person="pat"):
        data = json.dumps(body).encode() if body is not None else b""
        return service.handle(method, path, console_header(SECRET, person, roles, "buckets", now=clock[0]), data)

    w.call = call
    return w


# ------------------------------------------------------------ manifest and contract

def test_manifest_follows_the_contract(world):
    m = world.service.handle("GET", "/v1/plugin.json")[1]
    assert serve.check_manifest(m) == []
    assert m["id"] == "buckets" and m["base_url"] == "http://127.0.0.1:21101"
    assert m["section"] == {"label": "Amazon S3", "group": "AWS"} and all("section" not in t for t in m["tabs"])
    assert [t["label"] for t in m["tabs"]] == ["Overview", "Buckets", "Clean up", "Regions", "Tables"]
    assert m["request_types"] == [{"key": "s3_bucket", "label": "New bucket", "form": "/v1/forms/s3_bucket"}]
    assert set(m) <= {"contract", "id", "name", "version", "base_url", "openapi", "section", "tabs", "request_types",
                      "agents", "now_checks", "home", "settings", "naming", "needs_you", "tasks"}  # nothing beyond the contract
    assert m["home"] == {"lead": "buckets-overview"}  # a summary tab of its own
    for tab in m["tabs"]:
        code, page = world.call("GET", tab["page"]["source"])
        assert code == 200 and page["kind"] == tab["page"]["kind"]


def test_manifest_follows_the_settings(world):
    s = from_dict({"plugin_id": "s3", "menu_label": "Storage", "serve_url": "https://buckets.example.com"})
    m = BucketsTool(s, world.aws, world.state).manifest()
    assert (m["id"], m["base_url"], m["section"]["label"]) == ("s3", "https://buckets.example.com", "Storage")
    for bad in ({"menu_label": ""}, {"plugin_id": "Not Ok"}, {"check_time": "25:00"}, {"serve_url": "ftp://x"}):
        with pytest.raises(SettingsError):
            from_dict(bad)


def test_the_openapi_file_is_current():
    assert json.loads((ROOT / "openapi.json").read_text()) == openapi_doc(), "run: tw-s3 openapi > openapi.json"


def test_without_the_console_header_only_open_endpoints_answer(world):
    assert world.service.handle("GET", "/v1/health")[0] == 200
    assert world.service.handle("GET", "/v1/status")[0] == 401
    assert world.service.handle("POST", "/v1/plan", {}, b"{}")[0] == 401


# ------------------------------------------------------------ status, needs, agents

def test_status_follows_the_last_check(world):
    code, st = world.call("GET", "/v1/status")
    assert code == 200 and st["tone"] == "attention" and "No check has run" in st["line"]
    world.state.save_check(check_doc(entry()))
    st = world.call("GET", "/v1/status")[1]
    assert (st["tone"], st["line"]) == ("ok", "1 bucket checked, as set up.")
    assert [n["label"] for n in st["numbers"]] == ["Buckets", "Differ", "Could not check", "Hours since the last check"]
    world.clock[0] += 40 * 3600
    assert "40 hours old" in world.call("GET", "/v1/status")[1]["line"]
    world.state.save_check(check_doc(entry(), entry("differs", "other-bucket")))
    st = world.call("GET", "/v1/status")[1]
    assert (st["tone"], st["line"]) == ("attention", "2 buckets checked, 1 no longer matches your rules.")
    world.state.save_check(None, error="could not reach AWS (sign-in?)")
    assert world.call("GET", "/v1/status")[1]["tone"] == "broken"


def test_needs_offer_a_repair_plan_or_later(world):
    diff = {"setting": "versioning", "expected": "Enabled", "found": "Suspended"}
    world.state.save_check(check_doc(entry("differs", diffs=[diff])))
    items = world.call("GET", "/v1/needs")[1]["items"]
    assert len(items) == 1
    item = items[0]
    assert item["id"] == f"differs:{NAME}" and "versioning" in item["why"]
    assert [(c["key"], c["suggested"]) for c in item["choices"]] == [("repair", True), ("later", False)]
    assert item["own_words"] is False and item["snooze"] is True and "Suspended" in item["details"]

    # repair: the exact plan, nothing applied; the item stays, as only a plan was shown
    stub = world.aws.stub()
    stub.add_response("get_bucket_location", {}, owner(PLAN))
    stub_describe(stub, PLAN, change={"get_bucket_versioning": {"Status": "Suspended"}})
    code, doc = world.call("POST", f"/v1/needs/differs:{NAME}/answer", {"choice": "repair"})
    stub.assert_no_pending_responses()
    assert code == 200 and doc["status"] == "plan" and doc["action"] == "fix"
    assert [c["operation"] for c in doc["plan"]["calls"]] == ["PutBucketVersioning"]
    assert len(world.call("GET", "/v1/needs")[1]["items"]) == 1

    # later: hidden for a day
    assert world.call("POST", f"/v1/needs/differs:{NAME}/answer", {"choice": "later"})[1]["status"] == "snoozed"
    assert world.call("GET", "/v1/needs")[1]["items"] == []
    world.clock[0] += 86401
    assert len(world.call("GET", "/v1/needs")[1]["items"]) == 1
    # snooze_until, own words, unknown items
    until = iso(world.clock[0] + 3600)
    assert world.call("POST", f"/v1/needs/differs:{NAME}/answer", {"snooze_until": until})[1]["until"] == until
    assert world.call("POST", f"/v1/needs/differs:{NAME}/answer", {"own_words": "hi"})[0] == 422
    assert world.call("POST", f"/v1/needs/differs:{NAME}/answer", {"snooze_until": "soon"})[0] == 422
    assert world.call("POST", "/v1/needs/differs:nope/answer", {"choice": "later"})[0] == 404


def test_agent_row(world):
    row = world.call("GET", "/v1/agents")[1]["agents"][0]
    assert (row["key"], row["tone"], row["last_run"]) == ("buckets-check", "idle", None)
    assert row["next_run"] > iso(NOW)
    world.state.save_check(check_doc(entry(), entry(name="b-two")))
    row = world.call("GET", "/v1/agents")[1]["agents"][0]
    assert row["tone"] == "ok" and row["last_run"] == iso(NOW) and row["count"]["value"] == 2


# ------------------------------------------------------------ pages and forms

def test_pages(world):
    enc = {"setting": "encryption", "expected": "a", "found": "b"}
    world.state.save_check(check_doc(entry(), entry("differs", "b-two", diffs=[enc])))
    over = world.call("GET", "/v1/pages/overview")[1]   # CloudWatch does not answer here: no stats cards
    cards = {c["label"]: (c["value"], c.get("of")) for c in over["cards"]}
    # Encrypted and Public access blocked left the Overview (2026-12-16 brief): they stay in the health checks.
    assert over["kind"] == "summary" and cards == {"Buckets": (2, None)}
    checks = {c["label"]: c for c in over["checks"]}
    assert over["checks"][0]["label"] == "Encryption" and checks["Encryption"]["details"] == "b-two"
    assert checks["Earlier versions kept"]["tone"] == "ok" and over["activity"][-1]["what"].startswith("Check: 1 of 2")
    lst = world.call("GET", "/v1/pages/buckets")[1]
    assert lst["kind"] == "list" and [r["key"] for r in lst["rows"]] == ["b-two", NAME]   # by name
    assert lst["rows"][0]["action"]["plan"] == {"type": "s3_bucket", "action": "fix", "bucket": "b-two",
                                                "refusal": "plain"}
    assert lst["actions"][0]["form"] == "/v1/forms/s3_bucket" and "2 other buckets" in lst["line"]
    regions = world.call("GET", "/v1/pages/regions")[1]
    assert [r["key"] for r in regions["rows"]] == ["us-east-1", "eu-west-1"]
    assert world.call("GET", "/v1/pages/elsewhere")[0] == 404


def test_detail_page_reads_the_bucket_live(world):
    world.state.save_check(check_doc(entry()))
    stub = world.aws.stub()
    stub.add_response("get_bucket_location", {}, owner(PLAN))
    stub_describe(stub, PLAN, change={"get_bucket_versioning": {"Status": "Suspended"}})
    stub.add_client_error("get_bucket_metrics_configuration", service_error_code="NoSuchConfiguration",
                          http_status_code=404, expected_params={"Bucket": NAME, "Id": "EntireBucket",
                                                                 "ExpectedBucketOwner": ACCOUNT})
    stub.add_client_error("get_bucket_cors", service_error_code="NoSuchCORSConfiguration", http_status_code=404,
                          expected_params={"Bucket": NAME, "ExpectedBucketOwner": ACCOUNT})
    stub.add_client_error("get_bucket_replication", service_error_code="ReplicationConfigurationNotFoundError",
                          http_status_code=404, expected_params={"Bucket": NAME, "ExpectedBucketOwner": ACCOUNT})
    stub.add_response("list_bucket_intelligent_tiering_configurations", {"IsTruncated": False},
                      {"Bucket": NAME, "ExpectedBucketOwner": ACCOUNT})
    stub.add_response("list_bucket_inventory_configurations", {"IsTruncated": False},
                      {"Bucket": NAME, "ExpectedBucketOwner": ACCOUNT})
    world.aws.stubber("backup").add_response("list_backup_plans", {"BackupPlansList": []}, {})
    world.aws.stubber("accessanalyzer").add_response("list_analyzers", {"analyzers": []}, {})
    code, d = world.call("GET", f"/v1/pages/buckets/{NAME}")
    assert code == 200 and d["kind"] == "detail" and d["tone"] == "attention"
    reach = next(f for f in d["facts"] if f["label"] == "Who can reach it")
    assert reach["value"] == "0 grants by this tool, 0 other entries" and "Access Analyzer" in reach["details"]
    world.aws.stubber("accessanalyzer").assert_no_pending_responses()
    facts = {f["label"]: f["value"] for f in d["facts"]}
    assert facts["Region"] == "us-east-1" and facts["Owner"] == "sales" and facts["Objects kept"] == "90 days"
    assert "Differs: versioning" in facts
    stub.assert_no_pending_responses()
    assert facts["Request metrics"] == "off" and facts["Backups"] == "off" and facts["CORS"] == "off"
    assert facts["Replication"] == "off" and facts["Archive tiers"] == "off" and facts["Inventory"] == "off"
    keys = [a["key"] for a in d["actions"]]
    assert keys == ["change", "repair", "metrics-on", "empty", "delete", "stop-managing", "notify", "backup", "cors", "scan", "network",
                    "replicate", "tiering", "inventory", "limit"]
    assert "4.80" in d["actions"][2]["undo"] and d["actions"][2]["plan"]["on"] is True
    assert d["actions"][3]["confirm_name"] == NAME
    # Actions that open straight on their plan ask for a plain refusal.
    assert all(a["plan"]["refusal"] == "plain" for a in d["actions"] if "plan" in a)


def test_backup_plan_through_the_service_needs_the_backup_role(world):
    stub = world.aws.stub()
    stub.add_response("get_bucket_location", {}, owner(PLAN))
    stub.add_response("get_bucket_tagging", {"TagSet": [{"Key": k, "Value": v} for k, v in PLAN.expected["tags"].items()]},
                      owner(PLAN))
    code, doc = world.call("POST", "/v1/plan", {"type": "s3_bucket", "action": "backup", "bucket": NAME,
                                                "fields": {"schedule": "daily", "days": "35"}})
    assert code == 422 and "setup --backups" in json.dumps(doc)


def test_detail_page_falls_back_to_the_last_check(world):
    world.state.save_check(check_doc(entry()))
    world.aws.account = None  # no sign-in
    code, d = world.call("GET", f"/v1/pages/buckets/{NAME}")
    assert code == 200 and d["tone"] == "ok" and any("last check" in str(f["value"]) for f in d["facts"])
    # Not in the last check and no sign-in: the sign-in is named (503), not "no managed bucket".
    code, d = world.call("GET", "/v1/pages/buckets/unknown-bucket")
    assert code == 503 and "account" in d["message"]


def test_forms(world):
    f = world.call("GET", "/v1/forms/s3_bucket")[1]
    assert f["kind"] == "form" and f["submit"]["plan"] == {"type": "s3_bucket", "action": "create"}
    fields = {x["key"]: x for x in f["fields"]}
    assert list(fields) == ["name", "project", "owner", "environment", "region", "sensitivity", "storage", "tags",
                            "versioning", "object_lock", "lock_days", "kind",
                            "zone", "retention", "description", "layout", "folders", "code", "personal"]
    # Layout hints: headings in order, rare fields folded, chips.
    groups = [x.get("group") for x in f["fields"] if x["kind"] != "hidden" and x["key"] != "name"]
    assert list(dict.fromkeys(groups)) == ["Basics", "Storage", "Tags", "Data protection", None, "Folders"]
    assert fields["layout"]["more"] and fields["folders"]["more"] and fields["kind"]["more"]
    assert "more" not in fields["lock_days"] and fields["versioning"]["locked"]["key"] == "protection_locked"   # its own locked box
    assert fields["storage"]["more"] is False and fields["tags"]["more"] is False     # kept in the main window
    assert [c["label"] for c in f["chips"]] == ["Public access blocked", "ACLs off", "Encrypted", "Versioned (standard buckets)",
                                                "Encrypted connections only"]
    assert "fixed guardrails" in f["line"]   # older consoles
    # One Project pull-down: Personal first, a new name through allow_other.
    project = fields["project"]
    assert project["kind"] == "choice" and project["allow_other"] and "vary" not in project and "other" in project
    assert project["choices"][0]["label"].startswith("Personal: just for you")
    assert fields["owner"]["help"] == "Who is responsible for this data."
    assert [c["value"] for c in fields["region"]["choices"]] == ["us-east-1", "eu-west-1"]
    assert fields["retention"]["allow_other"] is True
    c = world.call("GET", f"/v1/forms/s3_bucket_change?bucket={NAME}")[1]
    assert c["submit"]["plan"] == {"type": "s3_bucket", "action": "change", "bucket": NAME}
    assert world.call("GET", "/v1/forms/s3_bucket_change")[0] == 422
    b = world.call("GET", f"/v1/forms/s3_bucket_backup?bucket={NAME}")[1]
    assert b["submit"]["plan"] == {"type": "s3_bucket", "action": "backup", "bucket": NAME}
    assert [x["key"] for x in b["fields"]] == ["schedule", "days"]
    assert world.call("GET", "/v1/forms/other")[0] == 404


# ------------------------------------------------------------ plan and apply

def new_body(**fields):
    return {"type": "s3_bucket", "action": "create", "fields": {
        "owner": "sales", "purpose": "exports", "environment": "dev", "sensitivity": "internal",
        "retention": 90, "region": "us-east-1", **fields}}


def test_plan_then_apply_a_new_bucket(world):
    world.state.save_check(check_doc())
    code, planned = world.call("POST", "/v1/plan", new_body())
    assert code == 200 and planned["status"] == "planned" and planned["bucket"] == NAME
    assert planned["plan"]["checksum"] == SMART_PLAN.checksum  # the same plan as the command line makes
    assert planned["summary"][:2] == ["What this plan does:", "  - Create the bucket in us-east-1"]
    # the exact call is listed still, under the technical details, and no longer in the box in view (2026-12-23)
    assert "  1. CreateBucket: Create the bucket in us-east-1" in planned["details"] and planned["confirm_name"] is None
    assert not [x for x in planned["summary"] if "CreateBucket" in x or "parameters:" in x or "Details" in x]
    assert planned["steps"][0] == "Create the bucket in us-east-1" and planned["details"][0].startswith("  1. CreateBucket")

    stub = world.aws.stub()
    stub.add_client_error("get_bucket_location", service_error_code="NoSuchBucket", http_status_code=404,
                          expected_params=owner(SMART_PLAN))
    stub_calls(stub, SMART_PLAN)
    stub_describe(stub, SMART_PLAN)
    code, done = world.call("POST", "/v1/apply", {"plan": planned["plan"]})
    stub.assert_no_pending_responses()
    assert code == 200 and done["status"] == "done", done
    # the new bucket shows on the pages straight away
    assert [r["key"] for r in world.call("GET", "/v1/pages/buckets")[1]["rows"]] == [NAME]


def test_plan_refusals_are_per_field(world):
    code, doc = world.call("POST", "/v1/plan", new_body(environment="moon", retention="forever"))
    assert code == 422 and "retention" in doc["problems"]
    code, doc = world.call("POST", "/v1/plan", new_body(environment="moon"))
    assert code == 422 and "environment" in doc["problems"]
    assert world.call("POST", "/v1/plan", {"type": "other"})[0] == 422
    assert world.call("POST", "/v1/plan", {"action": "change"})[1]["problems"] == {"bucket": "name the bucket"}
    world.aws.account = None
    assert world.call("POST", "/v1/plan", new_body())[0] == 503


def test_plan_with_layout_and_folders(world):
    planned = world.call("POST", "/v1/plan", new_body(purpose="lake", layout="lake", folders="raw=7\nshared"))[1]
    assert planned["plan"]["expected"]["tags"]["Folders"] == "landing=30 curated raw=7 shared"


def test_apply_refuses_an_edited_plan_and_checks_roles(world, tmp_path):
    planned = world.call("POST", "/v1/plan", new_body())[1]
    edited = json.loads(json.dumps(planned["plan"]))
    edited["calls"] = edited["calls"][:1]
    code, doc = world.call("POST", "/v1/apply", {"plan": edited})
    assert code == 422 and "changed after it was made" in doc["problems"]["plan"]
    assert world.call("POST", "/v1/apply", {})[0] == 422
    svc = S3Service(world.tool, SECRET, tool_id="buckets", clock=lambda: world.clock[0])
    hdr = signed_note.console_header(SECRET, "pat", ["viewer"], "buckets", now=world.clock[0])
    assert svc.handle("POST", "/v1/apply", hdr, json.dumps({"plan": planned["plan"]}).encode())[0] == 403
    assert svc.handle("POST", "/v1/plan", hdr, json.dumps(new_body()).encode())[0] == 403


def test_delete_needs_the_name_typed_back(world):
    world.state.save_check(check_doc(entry()))
    stub = world.aws.stub()
    stub.add_response("get_bucket_location", {}, owner(PLAN))
    tags = PLAN.expected["tags"]
    stub.add_response("get_bucket_tagging", {"TagSet": [{"Key": k, "Value": v} for k, v in tags.items()]}, owner(PLAN))
    stub.add_response("list_object_versions", {}, {**owner(PLAN), "MaxKeys": 1})
    stub.add_response("list_multipart_uploads", {}, {**owner(PLAN), "MaxUploads": 1})
    planned = world.call("POST", "/v1/plan", {"action": "delete", "bucket": NAME})[1]
    assert planned["confirm_name"] == NAME and planned["action"] == "delete"
    code, doc = world.call("POST", "/v1/apply", {"plan": planned["plan"]})
    assert code == 422 and "type the bucket name back" in doc["problems"]["confirm"]

    stub.add_response("get_bucket_location", {}, owner(PLAN))
    stub.add_response("get_bucket_tagging", {"TagSet": [{"Key": k, "Value": v} for k, v in tags.items()]}, owner(PLAN))
    stub.add_response("list_object_versions", {}, {**owner(PLAN), "MaxKeys": 1})
    stub.add_response("list_multipart_uploads", {}, {**owner(PLAN), "MaxUploads": 1})
    stub.add_response("delete_bucket", {}, owner(PLAN))
    stub.add_client_error("get_bucket_location", service_error_code="NoSuchBucket", http_status_code=404,
                          expected_params=owner(PLAN))
    code, doc = world.call("POST", "/v1/apply", {"plan": planned["plan"], "confirm": NAME})
    stub.assert_no_pending_responses()
    assert code == 200 and doc["status"] == "done"
    assert world.call("GET", "/v1/pages/buckets")[1]["rows"] == []

def test_delete_with_grants_says_why_on_the_card(world):
    """Delete opens straight on its plan (no form): a refusal comes back as one plain sentence and no per-field
    problems, so a console keeps its pop-up card open and shows the reason."""
    from tidewater_s3.grants import Grant
    from tidewater_s3.web import ON_CARD
    g = Grant.parse(f"arn:aws:iam::{ACCOUNT}:role/reports-reader", "read", "")
    tags = {**PLAN.expected["tags"], g.sid: g.value}
    stub = world.aws.stub()

    def reads():
        stub.add_response("get_bucket_location", {}, owner(PLAN))
        stub.add_response("get_bucket_tagging", {"TagSet": [{"Key": k, "Value": v} for k, v in tags.items()]},
                          owner(PLAN))

    reads()
    code, doc = world.call("POST", "/v1/plan", {"type": "s3_bucket", "action": "delete", "bucket": NAME, **ON_CARD})
    assert code == 422 and "problems" not in doc
    assert doc["message"] == ("It still gives access through 1 grant; remove it on its Access card first "
                              "(tw-s3 revoke on the command line), then delete the bucket.")
    # Without the mark (the command line, a form, another caller): per-field problems as before.
    reads()
    code, doc = world.call("POST", "/v1/plan", {"type": "s3_bucket", "action": "delete", "bucket": NAME})
    assert code == 422 and doc["problems"]["grants"].startswith("it still gives access through 1 grant")
    stub.assert_no_pending_responses()


def test_plain_reason_reads_as_one_sentence():
    from tidewater_s3.web import plain_reason
    assert plain_reason({"bucket": "name the bucket.", "x": "and more"}) == "Name the bucket; and more."
    assert plain_reason({}) == "This plan cannot be made."


# ------------------------------------------------------------ the command line

def run(argv, aws=None, env=None):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(argv, aws=aws or FakeAws(), out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def settings_file(tmp_path, **extra):
    f = tmp_path / "s.toml"
    lines = [f'state_dir = "{tmp_path / "state"}"', f'token_file = "{tmp_path / "console.token"}"']
    lines += [f"{k} = {json.dumps(v)}" for k, v in extra.items()]
    f.write_text("\n".join(lines) + "\n")
    return str(f)


def test_check_save_keeps_the_result(tmp_path):
    aws = FakeAws()
    aws.stub().add_response("list_buckets", {"Buckets": []}, {"MaxBuckets": 1000})
    aws.stub().add_response("list_directory_buckets", {"Buckets": []}, {})
    code, out, _ = run(["check", "--save", "--json", "--settings", settings_file(tmp_path)], aws)
    assert code == 0
    last = State(tmp_path / "state").last_check()
    assert last["result"]["clean"] is True and last["error"] is None
    assert oct((tmp_path / "state" / "last-check.json").stat().st_mode & 0o777) == "0o600"
    code, _, _ = run(["check", "--save", "--settings", settings_file(tmp_path)], FakeAws(account=None))
    assert code == 1 and "Sign in again" in State(tmp_path / "state").last_check()["error"]
    code, out, _ = run(["check", "--save", "--region", "us-east-1", "--json", "--settings", settings_file(tmp_path)])
    assert code == 1 and "--save" in out


def test_serve_needs_the_token_or_open_on_this_machine(tmp_path, monkeypatch):
    s = settings_file(tmp_path)
    code, _, err = run(["serve", "--settings", s])
    assert code == 1 and "no token file" in err and "--open" in err
    code, _, err = run(["serve", "--open", "--host", "0.0.0.0", "--settings", s])
    assert code == 1 and "this machine only" in err

    serve.make_token_file(tmp_path / "console.token")
    token = serve.read_token(tmp_path / "console.token")
    seen = {}

    def fake_run(server):
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            with urllib.request.urlopen(f"{base}/v1/plugin.json") as r:
                seen["manifest"] = json.load(r)
            req = urllib.request.Request(f"{base}/v1/status", headers=signed_note.console_header(token, roles=("admin",), audience="buckets"))
            with urllib.request.urlopen(req) as r:
                seen["status"] = json.load(r)
        finally:
            server.shutdown()
            server.server_close()

    monkeypatch.setattr(cli, "run_server", fake_run)
    code, out, _ = run(["serve", "--port", "0", "--settings", s])
    assert code == 0 and "console token required" in out
    assert seen["manifest"]["id"] == "buckets" and seen["status"]["tone"] == "attention"


def test_schedule_shows_the_timer_and_installs_nothing(tmp_path):
    s = settings_file(tmp_path, check_time="03:15")
    code, out, _ = run(["schedule", "--settings", s])
    assert code == 0 and "OnCalendar=*-*-* 03:15:00" in out and "tw-s3 check --save --json --settings" in out
    assert "SuccessExitStatus=3" in out and "Nothing written" in out
    code, out, _ = run(["schedule", "--kind", "cron", "--dir", str(tmp_path / "t"), "--json", "--settings", s])
    doc = json.loads(out)
    assert doc["files"]["buckets-check.cron"].startswith("15 3 * * * mkdir -p ")   # the log's folder first
    assert " tw-s3 check --save" in doc["files"]["buckets-check.cron"]
    assert (tmp_path / "t" / "buckets-check.cron").exists()


def test_openapi_command_prints_the_document():
    code, out, _ = run(["openapi"])
    assert code == 0 and json.loads(out) == openapi_doc()


def test_examples_match_the_schedule_command():
    """The shipped examples are what `tw-s3 schedule` writes with the default settings."""
    ex = ROOT / "examples"
    code, out, _ = run(["schedule", "--json"])
    files = json.loads(out)["files"]
    for name, text in files.items():
        assert (ex / "systemd" / name).read_text() == text
    code, out, _ = run(["schedule", "--kind", "cron", "--json"])
    for name, text in json.loads(out)["files"].items():
        assert (ex / "cron" / name).read_text() == text


def test_the_form_says_where_a_key_is_missing(world):
    form = world.tool.form("s3_bucket", {}, None)
    sens = next(f for f in form["fields"] if f["key"] == "sensitivity")
    assert "own encryption key" in sens["help"] and "kms" not in sens["help"].lower()


def test_a_bucket_can_have_its_own_name(world):
    stub = world.aws.stub()
    # S3 is asked whose each name is (name_free.py): the first is free, the second this account's.
    stub.add_client_error("get_bucket_location", service_error_code="NoSuchBucket", http_status_code=404)
    code, planned = world.call("POST", "/v1/plan", new_body(name="mark-exports"))
    assert code == 200 and planned["bucket"] == "mark-exports"
    assert "suggested one was" in " ".join(planned["plan"]["notes"])
    stub.add_response("get_bucket_location", {"LocationConstraint": "us-east-2"})
    code, doc = world.call("POST", "/v1/plan", new_body(name="taken-by-me"))
    assert code == 422 and "already have" in doc["problems"]["name"]
    for bad in ("Made", "ab", "a--b", "xn--abc", "-abc", "x" * 64):
        code, doc = world.call("POST", "/v1/plan", new_body(name=bad))
        assert code == 422 and "name" in doc["problems"], bad


def test_the_name_field_suggests_the_pattern(world):
    fields = {f["key"]: f for f in world.call("GET", "/v1/forms/s3_bucket")[1]["fields"]}
    assert fields["name"]["suggest"] == "{project}-{environment}-use1-ab12"
    assert fields["code"]["kind"] == "hidden" and fields["code"]["default"] == "ab12"
    assert "suggest" not in fields["project"] and "scope" not in fields
    assert fields["project"]["default"] == fields["personal"]["default"] == fields["project"]["choices"][0]["value"]
    world.aws.account = None   # the default pattern has no account number: no AWS needed to suggest
    fields = {f["key"]: f for f in world.call("GET", "/v1/forms/s3_bucket")[1]["fields"]}
    assert fields["name"]["suggest"] == "{project}-{environment}-use1-ab12"


def test_a_new_bucket_shows_before_any_check_has_run(world):
    assert world.state.last_check() is None  # a fresh install: the nightly check has not run yet
    entry = {"bucket": NAME, "region": "us-east-1", "status": "ok", "message": "As the recipe says.", "differences": []}
    world.state.refresh(NAME, entry)
    assert [r["key"] for r in world.call("GET", "/v1/pages/buckets")[1]["rows"]] == [NAME]
    world.state.refresh(NAME, None)
    assert world.call("GET", "/v1/pages/buckets")[1]["rows"] == []


def test_grant_form_and_revoke_action(world):
    code, form = world.call("GET", f"/v1/forms/s3_bucket_grant?bucket={NAME}")
    assert code == 200
    stub = world.aws.stub()
    stub.add_response("get_bucket_location", {}, owner(PLAN))
    stub_describe(stub, PLAN)
    fields = {"principal": f"arn:aws:iam::{ACCOUNT}:user/example", "mode": "write", "folder": "incoming"}
    code, doc = world.call("POST", "/v1/plan", {**form["submit"]["plan"], "fields": fields})
    assert code == 200
    plan = Plan.from_dict(doc["plan"])
    stub.add_response("get_bucket_location", {}, owner(PLAN))
    change = {"get_bucket_tagging": plan.calls[0].parameters["Tagging"],
              "get_bucket_policy": {"Policy": plan.calls[1].parameters["Policy"]}}
    stub_describe(stub, PLAN, change=change)
    stub.add_response("get_bucket_metrics_configuration", {})
    code, page = world.call("GET", f"/v1/pages/buckets/{NAME}")
    assert code == 200 and any(f["label"] == "Access" for f in page["facts"])
    assert any(l["key"] == "who" and l["open"] == f"/v1/pages/buckets/{NAME}/who" for l in page["links"])
    stub.add_response("get_bucket_location", {}, owner(PLAN))
    stub_describe(stub, PLAN, change=change)
    code, card = world.call("GET", f"/v1/pages/buckets/{NAME}/who")
    assert code == 200 and card["actions"][0]["form"].startswith("/v1/forms/s3_bucket_access")
    stub.add_response("get_bucket_location", {}, owner(PLAN))
    stub_describe(stub, PLAN, change=change)
    code, doc = world.call("POST", "/v1/plan", card["actions"][-1]["plan"])
    assert code == 200 and doc["action"] == "revoke"


@pytest.fixture
def members(world, monkeypatch):
    world.aws.profile = "example-project"
    numbers = {"east": ACCOUNT, "west": "4" * 12, "empty": "5" * 12}
    world.tool.s = from_dict({"org_accounts": numbers, "role_name": "example-role"}, S)
    clients = {label: FakeAws(number) for label, number in numbers.items()}
    roles = {f"arn:aws:iam::{number}:role/example-role": label for label, number in numbers.items()}

    def assume(profile, role):
        assert profile == "example-project"
        return clients[roles[role]]

    monkeypatch.setattr("tidewater_s3.web.AwsAccess", assume)
    return clients


def test_account_inventory(world, members):
    tab = next(t for t in world.tool.manifest()["tabs"] if t["label"] == "All accounts")
    stub = members["east"].stub()
    stub.add_response("list_buckets", {"Buckets": [{"Name": NAME}], "ContinuationToken": "more"},
                      {"MaxBuckets": 1000})
    stub.add_response("list_buckets", {"Buckets": [{"Name": "example-two", "BucketRegion": "eu-west-1"}]},
                      {"MaxBuckets": 1000, "ContinuationToken": "more"})
    members["west"].stub().add_client_error("list_buckets", service_error_code="AccessDenied")
    members["empty"].stub().add_response("list_buckets", {})
    code, page = world.call("GET", tab["page"]["source"])
    assert code == 200 and "1 account could not be read" in page["line"]
    second, first, failed, empty = page["rows"]   # by name within the account
    assert first["title"] == NAME and second["details"] == "eu-west-1"
    assert failed["tone"] == "broken" and empty["status"] == "No buckets"
    stub.add_response("get_bucket_location", {}, owner(PLAN))
    stub_describe(stub, PLAN)
    code, detail = world.call("GET", first["open"])
    assert code == 200
    for action in detail["actions"]:
        if "form" in action:
            code, form = world.call("GET", action["form"])
            assert code == 200 and form["submit"]["plan"]["account"] == "east"
        else:
            assert action["plan"]["account"] == "east"
    stub.assert_no_pending_responses()


def test_member_apply_uses_plan_account(world, members, monkeypatch):
    monkeypatch.setattr("tidewater_s3.mark._kept", lambda s: [s.role_arn])      # its role allows the new mark
    world.state.save_check(check_doc())
    code, planned = world.call("POST", "/v1/plan", {**new_body(), "account": "east"})
    assert code == 200 and planned["plan"]["account_id"] == ACCOUNT
    stub = members["east"].stub()
    stub.add_client_error("get_bucket_location", service_error_code="NoSuchBucket", http_status_code=404,
                          expected_params=owner(SMART_PLAN))
    stub_calls(stub, SMART_PLAN)
    stub_describe(stub, SMART_PLAN)
    code, done = world.call("POST", "/v1/apply", {"plan": planned["plan"], "account": "west"})
    assert code == 200 and done["status"] == "done"
    stub.assert_no_pending_responses()
    assert world.state.entry(NAME) is None


def test_no_member_fallback(world, members):
    members["west"] = FakeAws(ACCOUNT)
    for label, expected in [("west", 502), ("unknown", 422), ("", 422)]:
        assert world.call("POST", "/v1/plan", {**new_body(), "account": label})[0] == expected


@pytest.mark.parametrize("accounts", [{"bad/label": ACCOUNT}, {"east": "short"}, {"east": 123}, {"a": ACCOUNT, "b": ACCOUNT}])
def test_invalid_member_settings(accounts):
    with pytest.raises(SettingsError):
        from_dict({"org_accounts": accounts})


def test_transition_preview_from_overview(world):
    world.state.save_stats({"per_bucket": {NAME: {"standard_gb": 100, "standard_day": "2026-12-14",
                                                 "size_gb": 400}}})
    stub = world.aws.stub()
    stub.add_response("get_bucket_location", {}, owner(PLAN))
    stub_describe(stub, PLAN)
    code, doc = world.call("POST", "/v1/plan", {"action": "change", "bucket": NAME,
                                               "fields": {"transitions": ["ia"]}})
    assert code == 200 and doc["confirm_name"] == NAME
    assert any("$1.05/month" in note for note in doc["notes"])
    assert world.call("POST", "/v1/apply", {"plan": doc["plan"]})[0] == 422


def test_notification_form_and_confirmation(world):
    code, form = world.call("GET", f"/v1/forms/s3_bucket_notify?bucket={NAME}")
    assert code == 200
    target = f"arn:aws:sns:us-east-1:{ACCOUNT}:example"
    stub = world.aws.stub()

    def read():
        stub.add_response("get_bucket_location", {}, owner(PLAN))
        stub.add_response("get_bucket_tagging", {"TagSet": [{"Key": k, "Value": v}
                          for k, v in PLAN.expected["tags"].items()]}, owner(PLAN))
        world.aws.stubber("sns").add_response("get_topic_attributes", {"Attributes": {"TopicArn": target}},
                                               {"TopicArn": target})
        stub.add_response("get_bucket_notification_configuration", {}, owner(PLAN))

    read()
    code, doc = world.call("POST", "/v1/plan", {**form["submit"]["plan"], "fields": {
        "target": target, "folder": "exports", "event": "created"}})
    assert code == 200 and not doc.get("confirm_name")       # added beside the others: no typed name (2026-12-24)
    plan = Plan.from_dict(doc["plan"])
    read()
    stub_calls(stub, plan)
    stub.add_response("get_bucket_notification_configuration", plan.expected["notifications"], owner(PLAN))
    code, done = world.call("POST", "/v1/apply", {"plan": doc["plan"]})
    assert code == 200 and done["status"] == "done"
    stub.assert_no_pending_responses()


def test_personal_bucket_is_named_with_your_short_name(world):
    """Naming rule: a Personal bucket's name starts with the person's
    short name from the form (filled in with the signed-in person's), a Project bucket's with the project."""
    world.state.save_check(check_doc())
    code, a = world.call("POST", "/v1/plan", new_body(scope="personal", project="ana-ruiz", code="k2m4"))
    assert code == 200 and a["plan"]["bucket"].startswith("ana-ruiz-dev-"), a
    code, b = world.call("POST", "/v1/plan", new_body(scope="personal", code="k2m4"))
    assert code == 200 and b["plan"]["bucket"].startswith("sales-dev-")   # none given: the owner, as before
    code, c = world.call("POST", "/v1/plan", new_body(scope="personal", project="Bad Name", code="k2m4"))
    assert code == 422 and "project" in c["problems"]


def test_partial_history_counts_as_a_thing_that_needs_a_look(world):
    world.state.save_check(check_doc(entry()))
    world.state.save_outside("us-east-1", None)
    overview = world.tool._overview()
    assert overview["asks"]["line"] == "1 thing needs a look: see Health checks." and overview["head"]["needs"] == 0
    pill = overview["head"]["check"]
    assert pill["tone"] == "attention" and pill["text"] == ("Check not complete: AWS's change history (CloudTrail) could "
                                                            "not all be read")
    assert world.tool.status()["tone"] == "attention"
    world.state.save_outside("us-east-1", [])
    assert world.tool.status()["tone"] == "ok"
    world.state.save_check(None, error="Check stopped")
    assert world.tool.status()["tone"] == "attention"
    assert world.tool._overview()["head"]["check"]["tone"] == "attention"


def test_slow_search_tags_cannot_erase_drift_and_repair_explains_new_count(world):
    state = world.state
    others = [entry(name=f"example-{i}") for i in range(3)]
    state.save_check(check_doc(entry(), *others))
    old = state.entry(NAME)
    state.save_check(check_doc(entry("differs"), *others))
    state.fill_search_fields(old, {"tags": {}})
    rows = world.tool._list()["rows"]
    assert len(rows) == 4 and sum(r["tone"] == "attention" for r in rows) == 1
    assert "4 buckets checked, 1 no longer matches your rules" in world.tool.status()["line"]
    state.refresh(NAME, entry())
    page = world.tool._list()
    assert all(r["tone"] == "ok" for r in page["rows"])
    assert "1 of 4 buckets no longer matches your rules" in page["line"] and "changes made since then" in page["line"]
    state.save_check(check_doc(entry(), *others))
    assert "later changes" not in world.tool._list()["line"]
