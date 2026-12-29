"""Sample mode, every page and form: each answers with no AWS (no session, no network) and shows made-up data only.

Crawls the sample service from its manifest the way the console does: every page and form linked from any answer,
every form sent with its own defaults, every button that opens straight on a plan. Everything said is scanned
for account numbers, emails, hosts and network addresses that are not the sample's made-up ones. A second run starts
from a real install's settings (made-up here, but shaped like real ones) and checks none of them reach a page.
Offline.
"""

from __future__ import annotations

import json
import re
import socket
from datetime import datetime, timezone
from urllib.parse import quote

import pytest
from tidewater_s3.sample import ACCOUNT, MEMBERS, Sample
from tidewater_s3.settings import Settings
from tidewater_s3.web import FORM_KEYS, BucketsTool, S3Service, openapi_doc

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
START = ["/v1/plugin.json", "/v1/health", "/v1/status", "/v1/needs", "/v1/agents", "/v1/settings", "/v1/openapi.json"]
LINK = re.compile(r"^/v1/(pages|forms)/")

# What the sample may say: its own made-up account numbers, example.com websites, AWS's own service and console
# hosts, and the loopback address the service listens on.
MADE_UP_ACCOUNTS = {ACCOUNT, *MEMBERS.values()}
SAFE_HOST = re.compile(r"(^|\.)(example\.(com|org|net)|amazonaws\.com|aws\.amazon\.com|localhost)$", re.I)
ACCOUNT_NO = re.compile(r"(?<![\w.])\d{12}(?![\w.])")     # not inside a checksum or a longer number
EMAIL = re.compile(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)+)")
HOST = re.compile(r"\b((?:[a-z0-9-]+\.)+(?:com|net|org|io|dev|app|co|uk|de|cloud|internal|local|lan|test|corp|home))\b",
                  re.I)
IP = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?![\d.])")
SAFE_IP = {"127.0.0.1", "0.0.0.0"}


@pytest.fixture
def no_aws(monkeypatch):
    """Any AWS session, boto3 client or network connection fails the test."""
    import boto3

    def refused(*a, **k):
        raise AssertionError("sample mode reached for AWS or the network")
    monkeypatch.setattr(boto3, "Session", refused)
    monkeypatch.setattr(boto3, "client", refused)
    monkeypatch.setattr(socket.socket, "connect", refused)
    monkeypatch.setattr(socket, "create_connection", refused)
    monkeypatch.setattr(socket, "getaddrinfo", refused)


def service(base: Settings, folder):
    sm = Sample(base, now=lambda: NOW, folder=folder)
    tool = BucketsTool(sm.settings, sm.aws, sm.state, clock=lambda: NOW.timestamp())
    svc = S3Service(tool, open=True, tool_id=sm.settings.plugin_id, openapi_doc=openapi_doc())

    def call(method: str, path: str, body: dict | None = None):
        return svc.handle(method, path, {}, json.dumps(body).encode() if body is not None else b"")
    return sm, call


def links(doc, found: list, plans: list, forms: list) -> None:
    if isinstance(doc, dict):
        if isinstance(doc.get("plan"), dict) and "form" not in doc and doc.get("key") is not None:
            plans.append(doc["plan"])         # a button that opens straight on its plan
        if doc.get("kind") == "form":
            forms.append(doc)
        for v in doc.values():
            links(v, found, plans, forms)
    elif isinstance(doc, list):
        for v in doc:
            links(v, found, plans, forms)
    elif isinstance(doc, str) and LINK.match(doc):
        found.append(doc)


def crawl(call):
    """Every answer reachable from the manifest: {path: (status, doc)}, the straight-to-plan buttons, the forms."""
    seen: dict[str, tuple[int, object]] = {}
    queue, plans, forms = list(START), [], []
    while queue:
        path = queue.pop(0)
        if path in seen:
            continue
        seen[path] = call("GET", path)
        found: list[str] = []
        links(seen[path][1], found, plans, forms)
        queue += [p for p in found if p not in seen]
    return seen, plans, forms


def form_body(form: dict, answers: dict | None = None) -> dict:
    """Replace submit.plan.fields with defaults, required first choices and typed answers."""
    fields = {}
    for f in form.get("fields", []):
        value = f.get("default")
        if value in (None, "", []) and f.get("required") and f.get("choices"):
            value = f["choices"][0]["value"]
        if value not in (None, "", []):
            fields[f["key"]] = value
        elif answers is not None:
            fields[f["key"]] = ""
    return {**form["submit"]["plan"], "fields": fields | (answers or {})}


def not_made_up(text: str, extra: tuple[str, ...] = ()) -> list[str]:
    bad = [f"account {n}" for n in ACCOUNT_NO.findall(text) if n not in MADE_UP_ACCOUNTS]
    bad += [f"email {m.group(0)}" for m in EMAIL.finditer(text) if not SAFE_HOST.search(m.group(1))]
    bad += [f"host {h}" for h in HOST.findall(text) if not SAFE_HOST.search(h)]
    bad += [f"address {a}" for a in IP.findall(text) if a not in SAFE_IP]
    bad += [f"setting value {x}" for x in extra if x in text]
    return sorted(set(bad))


def walk_everything(call, extra: tuple[str, ...] = ()):
    seen, plans, forms = crawl(call)
    failed = {p: (s, d) for p, (s, d) in seen.items() if s != 200}
    assert not failed, failed
    said = [json.dumps(d) for _, d in seen.values()]
    # Every form, sent as it opens: a plan, or a refusal naming the fields; never a crash.
    for form in forms:
        status, doc = call("POST", "/v1/plan", form_body(form))
        assert status in (200, 422), (form["title"], status, doc)
        if status == 200:
            assert doc["status"] in ("planned", "nothing to do"), (form["title"], doc)
            assert doc["plan"]["calls"] or doc["status"] == "nothing to do", (form["title"], doc)
        else:
            assert doc.get("problems") or doc.get("message"), (form["title"], doc)
        said.append(json.dumps(doc))
    # Every button that opens straight on its plan: a plan, or one plain sentence saying why not.
    for body in plans:
        status, doc = call("POST", "/v1/plan", body)
        assert status in (200, 422), (body, status, doc)
        if status == 422:
            assert doc.get("message") and not doc.get("problems"), (body, doc)
        else:
            assert doc["status"] in ("planned", "nothing to do"), (body, doc)
        said.append(json.dumps(doc))
    leaks = {}
    for text, where in zip(said, [*seen, *(f["title"] for f in forms), *(json.dumps(b) for b in plans)]):
        if bad := not_made_up(text, extra):
            leaks[where] = bad
    return seen, plans, forms, leaks


def test_every_page_form_and_button_answers_with_made_up_data_only(no_aws, tmp_path):
    _, call = service(Settings(), tmp_path / "state")
    seen, plans, forms, leaks = walk_everything(call)
    assert leaks == {}
    # The walk really reached everything: every tab, all nine bucket pages and their cards, every kind of form.
    pages = [p for p in seen if p.startswith("/v1/pages/")]
    assert len(pages) >= 50 and len(forms) >= 100 and len(plans) >= 20
    for tab in ("overview", "buckets", "accounts", "regions"):
        assert f"/v1/pages/{tab}" in seen
    for card in ("access", "who", "storage"):
        assert sum(p.split("?")[0].endswith("/" + card) for p in pages) >= 9, card
    kinds = {p.split("?")[0].removeprefix("/v1/forms/") for p in seen if p.startswith("/v1/forms/")}
    assert {"s3_bucket", "s3_bucket_change", "s3_bucket_access", "s3_bucket_storage", "s3_bucket_notify",
            "s3_bucket_backup", "s3_bucket_cors", "s3_bucket_replicate", "s3_bucket_tiering",
            "s3_bucket_inventory", "s3_bucket_limit", "s3_bucket_lock"} <= kinds
    assert seen["/v1/settings"][1]
    # Every page says it is example data (was only the Overview, Access and Storage cards).
    assert [p for p in pages if seen[p][1].get("example") is not True] == []


# A real install's settings: every value that names a real account, person's email, host or AWS resource.
# Built from parts so the repository's own privacy scan does not take them for real ones.
REAL_ACCOUNT, REAL_MEMBER = "2109" + "87654321", "2098" + "76543210"
REAL_EMAIL, REAL_IP = "ops" + "@" + "realco.corp", ".".join(["10", "20", "30", "40"])
REAL = Settings(
    regions=("ap-southeast-2",), kms_keys={"ap-southeast-2": f"arn:aws:kms:ap-southeast-2:{REAL_ACCOUNT}:key/real-key-1"},
    access_log_buckets={"ap-southeast-2": "realco-access-logs"}, role_arn=f"arn:aws:iam::{REAL_ACCOUNT}:role/tw",
    org_accounts={"realco-prod": REAL_MEMBER}, event_accounts=(REAL_MEMBER,), grant_accounts=(REAL_MEMBER,),
    replication_accounts=(REAL_MEMBER,), role_trusted=(f"arn:aws:iam::{REAL_ACCOUNT}:user/{REAL_EMAIL}",),
    serve_url="http://tw-s3.realco.corp:21101", console_url="https://console.realco.corp",
    backup_role_arn=f"arn:aws:iam::{REAL_ACCOUNT}:role/realco-backup",
    replication_role_arn=f"arn:aws:iam::{REAL_ACCOUNT}:role/realco-replication",
    identity_store_id="d-9876543210", identity_center_region="ap-southeast-2",
    group_roles={"realco-admins": "AWSReservedSSO_RealcoAdmin_ffffeeeeddddcccc"},
    extra_tags={"CostCenter": "realco-cc-4471"}, size_limits={"realco-ledger": 100},
)
REAL_VALUES = (REAL_ACCOUNT, REAL_MEMBER, "realco", "ap-southeast-2", "d-9876543210", "ffffeeeeddddcccc")


def test_the_scan_itself_catches_real_looking_data():
    assert not_made_up(f"arn:aws:iam::{ACCOUNT}:role/x https://shop.example.com s3.us-east-1.amazonaws.com") == []
    assert not_made_up(f"arn:aws:iam::{REAL_ACCOUNT}:root") == [f"account {REAL_ACCOUNT}"]
    assert not_made_up(f"{REAL_EMAIL}") == [f"email {REAL_EMAIL}", "host realco.corp"]
    assert not_made_up("console at https://tw.lab.internal:8080") == ["host tw.lab.internal"]
    assert not_made_up(f"at {REAL_IP}") == [f"address {REAL_IP}"]
    assert not_made_up("1.5 GB, 123456789.0 bytes, 2026-12-15T15:00:00Z, sha256:93ae" + "3566" * 3 + "b9f8") == []


def test_a_real_installs_settings_never_reach_a_sample_page(no_aws, tmp_path):
    sm, call = service(REAL, tmp_path / "state")
    assert sm.aws.world.seed_errors == []
    seen, _, _, leaks = walk_everything(call, extra=REAL_VALUES)
    # The one exception: the manifest's base_url is where the console reaches this sample service itself
    # (serve_url), not data shown on a page; it must stay the install's own address or the console cannot connect.
    assert seen["/v1/plugin.json"][1]["base_url"] == REAL.serve_url
    assert leaks.pop("/v1/plugin.json") == ["host tw-s3.realco.corp", "setting value realco"]
    assert leaks == {}
    # Found by this test: a real install's group roles hid the sample's groups from Add access.
    who = next(f for f in call("GET", "/v1/forms/s3_bucket_access?bucket=" + quote("crm-prod-use1-k3x9"))[1]["fields"]
               if f["key"] == "who")
    assert {"group/data-engineers", "group/platform-admins"} <= {c["value"] for c in who["choices"]}


SALES_QUERY = "?bucket=crm-prod-use1-k3x9"
LAKE_QUERY = "?bucket=analytics-lake&region=us-east-1"
# Only answers a person can enter. Fixed values must come from the rendered form.
FORM_CASES = {
    "s3_bucket": ("", {}),
    "s3_bucket_adopt": ("?bucket=old-website-backup-2019", {"owner": "sales", "project": "crm", "environment": "prod"}),
    "s3_bucket_change": (SALES_QUERY, {"description": "Updated sales reports"}),
    "s3_bucket_notify": (SALES_QUERY, {"target": f"arn:aws:sqs:us-east-1:{ACCOUNT}:reports"}),
    "s3_bucket_cors": (SALES_QUERY, {"origins": "https://app.example.com"}),
    "s3_bucket_scan": (SALES_QUERY, {}),
    "s3_bucket_network": (SALES_QUERY, {"ids": "vpce-0123456789abcdef0"}),
    "s3_bucket_access_point": (SALES_QUERY, {"point": "reports", "folder": "raw"}),
    "s3_bucket_access_point_grant": (SALES_QUERY + "&point=sales-finance", {}),
    "s3_bucket_table_bucket": ("", {"name": "reports-lake"}),
    "s3_bucket_table_namespace": (LAKE_QUERY, {"namespaces": "reports"}),
    "s3_bucket_table_maintenance": (LAKE_QUERY, {"unreferenced_days": "14"}),
    "s3_bucket_replicate": ("?bucket=ledger-prod-use1-f2a8", {"destination": "off"}),
    "s3_bucket_tiering": (SALES_QUERY, {}),
    "s3_bucket_storage": (SALES_QUERY, {"upload_days": "12"}),
    "s3_bucket_inventory": (SALES_QUERY, {}),
    "s3_bucket_clean_up": ("?bucket=shop-prod-use1-w7c2&kind=old", {}),
    "s3_bucket_lock": (SALES_QUERY, {}),
    "s3_bucket_limit": (SALES_QUERY, {"limit_gb": "123"}),
    "s3_bucket_metrics": ("", {"bucket": "shop-prod-use1-w7c2"}),
    "s3_bucket_backup": (SALES_QUERY, {}),
    "s3_bucket_access": (SALES_QUERY, {}),
    "tags": ("?id=" + SALES_QUERY.partition("=")[2], {"own_tags": [{"key": "team", "value": "blue"}]}),
    "s3_bucket_grant": (SALES_QUERY, {"principal": f"arn:aws:iam::{ACCOUNT}:role/reports"}),
}


@pytest.mark.parametrize("key", FORM_KEYS)
def test_console_answers_produce_a_plan(no_aws, tmp_path, key):
    _, call = service(Settings(), tmp_path)
    query, answers = FORM_CASES[key]
    status, form = call("GET", f"/v1/forms/{key}{query}")
    assert status == 200, form
    assert answers.keys() <= {f["key"] for f in form["fields"] if f["kind"] != "hidden"}
    body = form_body(form, answers)
    for name, value in form["submit"]["plan"].get("fields", {}).items():
        assert body["fields"][name] == value
    status, result = call("POST", "/v1/plan", body)
    assert status == 200 and result["status"] == "planned", result
    assert result["plan"]["calls"]
