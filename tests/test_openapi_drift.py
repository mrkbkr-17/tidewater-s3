"""The OpenAPI document against the service it describes.

openapi.json must name every /v1 address the service answers, with its methods, its path values and its query, and
the POST /v1/plan schema must take every body the console's forms and cards send and every field plan() reads. Each
test fails on drift either way: something the service does that the document leaves out, or something the document
promises that the service does not answer. Offline: the made-up sample account; no AWS calls."""

from __future__ import annotations

import ast
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlsplit

import pytest
import tidewater_s3.web as web
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings
from tidewater_s3.web import BucketsTool, S3Service, openapi_doc, plan_request_schema

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "src" / "tidewater_s3" / "web.py"
NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
METHODS = ("GET", "POST", "PUT", "DELETE", "PATCH")
PER_SHAPE = 6          # links of one shape followed (a bucket's page, a form for a bucket, ...): enough, and quick


# ------------------------------------------------------------------ matching an address to the document

def _template(path: str) -> re.Pattern[str]:
    return re.compile("^" + re.sub(r"\\{([a-z_]+)\\}", r"(?P<\1>[^/]+)", re.escape(path)) + "$")


def find(doc: dict[str, Any], method: str, url: str) -> list[str]:
    """What is wrong with this request by the document: [] when it names the address, the method, every path value
    (enums included) and every query name."""
    parts = urlsplit(url)
    path = parts.path.rstrip("/") or "/"
    found = [(p, m) for p in doc["paths"] if (m := _template(p).match(path))]
    if not found:
        return [f"{path}: no path in the document"]
    fewest = min(len(m.groupdict()) for _, m in found)       # a plain address goes before one with values in it, as OpenAPI says
    found = [(p, m) for p, m in found if len(m.groupdict()) == fewest]
    p, m = found[0]
    if len(found) > 1:
        return [f"{path}: matches {', '.join(f for f, _ in found)}"]
    op = doc["paths"][p].get(method.lower())
    if op is None:
        return [f"{method} {p}: not in the document (it has {', '.join(sorted(doc['paths'][p])).upper()})"]
    params = {(x["in"], x["name"]): x for x in op.get("parameters", [])}
    out = []
    for name, value in m.groupdict().items():
        x = params.get(("path", name))
        if x is None:
            out.append(f"{p}: path value {name} not described")
        elif "enum" in x["schema"] and unquote(value) not in x["schema"]["enum"]:
            out.append(f"{p}: {name} {unquote(value)!r} is not in its list {x['schema']['enum']}")
    for name in parse_qs(parts.query, keep_blank_values=True):
        if ("query", name) not in params:
            out.append(f"{method} {p}: query {name!r} not described")
    return out


def takes(schema: dict[str, Any], value: Any) -> bool:
    """A small JSON Schema reader for what plan_request_schema uses. An object with properties takes no others
    (unless additionalProperties says what they are), so a body key or field the schema leaves out is drift."""
    if "const" in schema:
        return value == schema["const"]
    if "enum" in schema:
        return value in schema["enum"]
    if "oneOf" in schema:
        return any(takes(s, value) for s in schema["oneOf"])
    kind = schema.get("type")
    if kind == "string":
        return isinstance(value, str)
    if kind == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "array":
        return isinstance(value, list) and all(takes(schema.get("items", {}), v) for v in value)
    if kind == "object":
        if not isinstance(value, dict):
            return False
        props, extra = schema.get("properties", {}), schema.get("additionalProperties")
        for k, v in value.items():
            if k in props:
                if not takes(props[k], v):
                    return False
            elif extra is not None:
                if not takes(extra, v):
                    return False
            elif props:
                return False
        return True
    return True


# ------------------------------------------------------------------ the sample console, followed link by link

@pytest.fixture(scope="module")
def service(tmp_path_factory):
    import boto3

    def no_session(*a, **k):
        raise AssertionError("sample mode made a boto3 session")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(boto3, "Session", no_session)
        mp.setattr(boto3, "client", no_session)
        sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path_factory.mktemp("openapi") / "state")
        tool = BucketsTool(sm.settings, sm.aws, sm.state, clock=lambda: NOW.timestamp())
        yield S3Service(tool, open=True, tool_id=sm.settings.plugin_id, openapi_doc=openapi_doc())
        sm.close()


def _shape(url: str) -> str:
    parts = urlsplit(url).path.split("/")
    if parts[2:3] == ["pages"]:       # the bucket and the access point are names; the rest is the address's shape
        parts = ["*" if i in (4, 6) else p for i, p in enumerate(parts)]
    return "/".join(parts) + "?" + ",".join(sorted(parse_qs(urlsplit(url).query)))


@pytest.fixture(scope="module")
def crawl(service):
    """Every /v1 link the sample console shows (open, source, form), from the manifest on, a few of each shape,
    with what each answered; and every plan body a page or form carries."""
    answers: dict[str, tuple[int, Any]] = {}
    plans: list[dict[str, Any]] = []
    forms: list[dict[str, Any]] = []
    queue = ["/v1/plugin.json", "/v1/pages/overview/charts?range=30d", "/v1/pages/tips", "/v1/pages/cleanup"]
    shapes: dict[str, int] = {}

    def walk(o: Any) -> None:
        if isinstance(o, dict):
            if o.get("kind") == "form" and "submit" in o:
                forms.append(o)
            for k, v in o.items():
                if k in ("open", "source", "form", "page") and isinstance(v, str) and v.startswith("/v1/"):
                    queue.append(v)
                elif k == "plan" and isinstance(v, dict) and "type" in v:
                    plans.append(v)
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    while queue:
        url = queue.pop(0)
        if url in answers:
            continue
        shapes[_shape(url)] = shapes.get(_shape(url), 0) + 1
        if shapes[_shape(url)] > PER_SHAPE:
            continue
        answers[url] = service.handle("GET", url, {}, b"")
        walk(answers[url][1])
    return {"answers": answers, "plans": plans, "forms": forms}


def _bucket(crawl, part: str = "") -> str:
    """A managed bucket of the sample's own account (one with a page of this part, when given)."""
    for url in crawl["answers"]:
        m = re.fullmatch(r"/v1/pages/buckets/([^/?]+)" + (f"/{part}" if part else "") + r"(\?.*)?", url)
        if m and "account=" not in url:
            return unquote(m.group(1))
    raise AssertionError(f"the sample console shows no bucket page {part!r}")


# ------------------------------------------------------------------ the file and the code

def test_the_openapi_file_is_the_document_the_service_serves(service):
    assert json.loads((ROOT / "openapi.json").read_text()) == openapi_doc(), "run: tw-s3 openapi > openapi.json"
    status, doc = service.handle("GET", "/v1/openapi.json", {}, b"")
    assert status == 200 and doc == openapi_doc()


def test_every_link_the_console_shows_is_in_the_document(crawl):
    doc = openapi_doc()
    assert len(crawl["answers"]) > 100, "the sample console should show many links"
    wrong = {url: why for url in crawl["answers"] if (why := find(doc, "GET", url))}
    assert not wrong, "addresses the service answers but openapi.json leaves out:\n" + json.dumps(wrong, indent=1)
    failed = {url: status for url, (status, _) in crawl["answers"].items() if status != 200}
    assert not failed, failed


def test_the_crawl_reached_every_page_shape(crawl):
    """So the link test above covers the g1 to g12 pages: access points, tables, export, who, storage."""
    paths = {urlsplit(u).path for u in crawl["answers"]}
    for part in set(web.BUCKET_PAGE_PARTS) - {"mfa-delete", "files"}:      # files: End user services is off; no bucket of the sample has MFA delete on (tests/test_aws_steps.py)
        assert any(re.fullmatch(rf"/v1/pages/buckets/[^/]+/{part}", p) for p in paths), part
    assert any(re.fullmatch(r"/v1/pages/buckets/[^/]+/access-points/[^/]+", p) for p in paths)
    assert any(re.fullmatch(r"/v1/pages/tables/[^/]+", p) for p in paths)
    shown = {urlsplit(u).path.split("/")[3] for u in crawl["answers"] if u.startswith("/v1/forms/")}
    assert set(web.FORM_KEYS) - shown <= {f"{web.REQUEST_TYPE}_grant", web.TAGS_FORM}, set(web.FORM_KEYS) - shown


def _many_plan(service) -> str:
    """A plan for many buckets, and a run: their addresses answer only for one that was made."""
    def send(path: str, doc: dict[str, Any]) -> dict[str, Any]:
        return service.handle("POST", f"/v1/manage-many/{path}", {}, json.dumps(doc).encode())[1]
    fields = {"owner": "alex-rivera", "project": "older-buckets", "environment": "prod"}
    made = [send("plan", {"pick": {"ids": [name]}, "fields": fields}) for name in ("crm-logs-2021", "crm-logs-2022")]
    send("run", {"plan": made[0]["plan"], "count": 1})
    service.tool.many_tool().many.join()
    return made[1]["plan"]


def test_every_documented_address_answers(service, crawl):
    """Each documented operation, with each value of each listed path value: never 404 or 405."""
    bucket = _bucket(crawl)
    point_url = next(u for u in crawl["answers"] if re.fullmatch(r"/v1/pages/buckets/[^/]+/access-points/[^/?]+", u))
    table_url = next(u for u in crawl["answers"] if re.match(r"/v1/pages/tables/[^/?]+\?", u))
    items = service.handle("GET", "/v1/needs", {}, b"")[1]["items"]
    assert items, "the sample shows Needs you items"
    names = {"bucket": bucket, "id": quote(items[0]["id"], safe=""), "point": point_url.rsplit("/", 1)[1]}
    names["plan"] = _many_plan(service)
    doc = openapi_doc()
    tried = 0
    for path, ops in doc["paths"].items():
        if path.startswith("/v1/setup/"):       # served on a packaged install only (tests/test_setup_steps.py)
            continue
        for method, op in ops.items():
            enums = {x["name"]: x["schema"]["enum"] for x in op.get("parameters", [])
                     if x["in"] == "path" and "enum" in x["schema"]}
            values = [{}]
            for name, choices in enums.items():
                values = [{**v, name: c} for v in values for c in choices]
            for v in values:
                given = {**names, **v}
                url = re.sub(r"\{([a-z_]+)\}", lambda m: given[m.group(1)], path)
                if path == "/v1/group-people":
                    url += "?group=Data%20engineers"
                if path == "/v1/pages/tables/{bucket}":
                    url = table_url
                elif path == "/v1/forms/{key}":     # the query the console sends that form, or a bucket
                    url = next((u for u in crawl["answers"] if urlsplit(u).path == url), url + f"?{'id' if given['key'] == web.TAGS_FORM else 'bucket'}={bucket}")
                body = b"{}" if method in ("post", "put") else b""
                status, answer = service.handle(method.upper(), url, {}, body)
                assert status not in (404, 405), (method, url, answer)
                if method == "get" and path not in ("/v1/needs/{id}/answer",):
                    assert status == 200, (method, url, answer)
                tried += 1
    assert tried > len(web.PAGE_KEYS) + len(web.FORM_KEYS) + len(web.BUCKET_PAGE_PARTS) - 1        # without files


def test_methods_the_document_leaves_out_are_refused(service, crawl):
    doc = openapi_doc()
    bucket = _bucket(crawl)
    for path, ops in doc["paths"].items():
        url = re.sub(r"\{([a-z_]+)\}", lambda m: {"key": "overview" if "pages" in path else web.REQUEST_TYPE,
                                                 "part": "access", "bucket": bucket, "id": "x",
                                                 "point": "x", "plan": "x"}[m.group(1)], path)
        for method in METHODS:
            if method.lower() not in ops:
                status, _ = service.handle(method, url, {}, b"{}")
                assert status in (404, 405), (method, url, status)


@pytest.mark.parametrize("url", [
    "/v1/nothing", "/v1/pages", "/v1/pages/no-such-page", "/v1/pages/overview/other", "/v1/forms/no_such_form",
    "/v1/pages/buckets/some-bucket/no-such-card", "/v1/pages/tables/a/b", "/v1/forms/s3_bucket/extra",
    "/v1/status/extra", "/v1/needs/x/other"])
def test_addresses_outside_the_document_are_not_found(service, url):
    doc = openapi_doc()
    assert find(doc, "GET", url), f"{url} should not be in the document"
    status, _ = service.handle("GET", url, {}, b"")
    assert status in (404, 405), (url, status)


def _keys_in(func: str, pattern: str) -> set[str]:
    """String constants a function of web.py compares its key with."""
    tree = ast.parse(WEB.read_text())
    node = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == func)
    return set(re.findall(pattern, ast.get_source_segment(WEB.read_text(), node) or ""))


def test_the_page_lists_match_page():
    keys = _keys_in("_page", r'key == "([a-z/-]+)"')
    parts = _keys_in("_page", r'key\.endswith\("/([a-z-]+)"\)')
    assert keys == {*web.PAGE_KEYS, "overview/charts"}
    assert parts == set(web.BUCKET_PAGE_PARTS)
    assert _keys_in("_page", r'key\.startswith\("([a-z]+)/"\)') == {"buckets", "tables"}


def test_the_form_list_matches_form():
    found = {web.REQUEST_TYPE + s for s in _keys_in("_form", r'f"\{REQUEST_TYPE\}(_[a-z_]+)"')}
    found |= {web.REQUEST_TYPE} if "key == REQUEST_TYPE" in WEB.read_text() else set()
    found |= {web.TAGS_FORM} if "key == TAGS_FORM" in WEB.read_text() else set()
    assert found == set(web.FORM_KEYS)


# ------------------------------------------------------------------ the POST /v1/plan body

FIELD_READS = (r'_(?:text|days|yes)\(fields, "([a-z_]+)"', r'fields\.get\("([a-z_]+)"', r'"([a-z_]+)" (?:not )?in fields',
               r'fields\["([a-z_]+)"\]')


def fields_read(source: str) -> set[str]:
    return {name for p in FIELD_READS for name in re.findall(p, source)}


def test_every_field_plan_reads_is_in_the_schema_and_back():
    described = set(plan_request_schema()["properties"]["fields"]["properties"])
    read = fields_read(WEB.read_text())
    assert read - described == set(), "fields plan() reads that the schema leaves out"
    assert described - read == set(), "fields the schema describes that plan() never reads"


def test_every_body_key_plan_reads_is_in_the_schema():
    described = set(plan_request_schema()["properties"])
    src = WEB.read_text()
    start = src.index("    def plan(self, body")
    read = set(re.findall(r'body\.get\("([a-z_]+)"', src[start:src.index("\n    def ", start + 10)]))
    read |= set(re.findall(r'"([a-z_]+)" in body', src[start:src.index("\n    def ", start + 10)]))
    assert read and read <= described, read - described


def test_every_form_sends_bodies_the_schema_takes(crawl):
    schema = plan_request_schema()
    fields = schema["properties"]["fields"]["properties"]
    assert len(crawl["forms"]) > 20
    wrong = set()
    for form in crawl["forms"]:
        base = form["submit"]["plan"]
        if not takes(schema, base):
            wrong.add(("form plan", json.dumps(base)))
        for f in form["fields"]:
            if f["key"].startswith("analytics-"):       # New table bucket with several regions asks it once for each
                f = {**f, "key": "analytics"}
            if f["key"] not in fields:
                wrong.add(("field not in the schema", base.get("action"), f["key"]))
                continue
            for v in [c["value"] for c in f.get("choices") or []] + ([f["default"]] if "default" in f else []):
                if not takes(schema, {**base, "fields": {**base.get("fields", {}), f["key"]: v}}):
                    wrong.add(("value not in the schema", base.get("action"), f["key"], repr(v)))
    assert not wrong, sorted(wrong)


def test_every_card_plan_is_a_body_the_schema_takes(crawl):
    schema = plan_request_schema()
    assert crawl["plans"]
    wrong = [p for p in crawl["plans"] if not takes(schema, p)]
    assert not wrong, wrong[:5]
    actions = {p.get("action") for p in crawl["plans"] + [f["submit"]["plan"] for f in crawl["forms"]]}
    assert actions <= set(web.ACTIONS)


def test_the_action_list_is_the_one_plan_takes():
    assert plan_request_schema()["properties"]["action"]["enum"] == list(web.ACTIONS)


# ------------------------------------------------------------------ the checks above can fail

def test_find_names_what_is_missing():
    doc = openapi_doc()
    assert find(doc, "GET", "/v1/pages/overview") == []
    assert find(doc, "GET", "/v1/pages/buckets/b/access-points?after=x&q=y") == []
    less = json.loads(json.dumps(doc))
    del less["paths"]["/v1/pages/tables/{bucket}"]
    assert find(less, "GET", "/v1/pages/tables/t?region=r") == ["/v1/pages/tables/t: no path in the document"]
    assert "not in its list" in find(doc, "GET", "/v1/pages/secret")[0]
    assert "query 'zone' not described" in find(doc, "GET", "/v1/pages/tables/t?zone=1")[0]
    assert "not in the document" in find(doc, "DELETE", "/v1/plan")[0]
    less["paths"]["/v1/pages/{key}"]["get"]["parameters"][0]["schema"]["enum"].remove("tips")
    assert find(less, "GET", "/v1/pages/tips")


def test_takes_refuses_what_the_schema_leaves_out():
    schema = plan_request_schema()
    assert takes(schema, {"type": web.REQUEST_TYPE, "action": "network", "bucket": "b",
                          "fields": {"choice": "only", "kind": "vpc", "ids": ["vpc-0a1b2c3d"]}})
    assert not takes(schema, {"type": web.REQUEST_TYPE, "fields": {"no_such_field": "x"}})
    assert not takes(schema, {"type": web.REQUEST_TYPE, "something": 1})
    assert not takes(schema, {"type": web.REQUEST_TYPE, "fields": {"choice": "maybe"}})
    assert not takes(schema, {"type": "other"})
    assert fields_read('x = _text(fields, "new_one") or fields.get("other")') == {"new_one", "other"}
