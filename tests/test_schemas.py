"""Every --json output and plug-in page has a schema file, and real outputs follow it.

schemas/ holds one file per command, per service address and per page. The files are closed: an output with a key its
file does not name, without one it needs, or with another kind of value is drift. Here: no command, page or address is
without a file and no file is left over; the files are sound; the made-up sample's real outputs reach every one of
them; and each way an output can drift is caught. Besides, conftest.py holds every output of every other test to the
same files (schema_check.watch). Offline: no AWS calls, no network, and no new package (schema_check.py reads them)."""

from __future__ import annotations

import copy
import json
import re
import shutil
from pathlib import Path

import pytest
import schema_check as SC
import tidewater_s3.cli as cli
import tidewater_s3.web as web
from test_cli_output_coverage import no_aws, sample, sample_buckets  # noqa: F401
from test_exit_codes import B, COMMANDS, argv_for, places, run, strict_json, subcommands  # noqa: F401
from test_openapi_drift import crawl, service  # noqa: F401
from tidewater_s3.web import openapi_doc
from tidewater_toolkit import console as kit_console

ROOT = Path(__file__).resolve().parents[1]
FILES = sorted(str(p.relative_to(SC.SCHEMAS)) for p in SC.SCHEMAS.rglob("*.json"))
OUTPUTS = [f for f in FILES if f != "common.json"]


def doc_of(name: str):
    return SC.load(SC.SCHEMAS / name)


def walk(schema, at="$"):
    """Every schema inside a schema, with where it is."""
    if not isinstance(schema, dict):
        return
    yield at, schema
    for key in ("properties", "patternProperties", "$defs"):
        for k, sub in schema.get(key, {}).items():
            yield from walk(sub, f"{at}.{k}")
    for key in ("anyOf", "oneOf", "prefixItems"):
        for i, sub in enumerate(schema.get(key, [])):
            yield from walk(sub, f"{at}.{key}[{i}]")
    for key in ("items", "additionalProperties"):
        yield from walk(schema.get(key), f"{at}.{key}")


# ------------------------------------------------------------ a file for everything, and nothing left over

def test_every_command_has_a_schema_file_and_every_file_a_command():
    assert {f"cli/{name}.json" for name in subcommands()} | {"cli/error.json"} == \
        {f for f in FILES if f.startswith("cli/")}


def documented() -> set[str]:
    """The schema file of every operation openapi.json names, with every listed page, form and card."""
    out = {"service/error.json", SC.ALONE}
    for path, ops in openapi_doc()["paths"].items():
        if path.startswith(SC.CONNECT):
            out.add(SC.service_schema("POST", path, 422))
        for method, op in ops.items():
            enums = {p["name"]: p["schema"]["enum"] for p in op.get("parameters", [])
                     if p["in"] == "path" and "enum" in p["schema"]}
            urls = [path]
            for name, values in enums.items():
                urls = [u.replace("{" + name + "}", v) for u in urls for v in values]
            for url in urls:
                url = re.sub(r"\{[a-z_]+\}", "some-name", url)
                found = SC.service_schema(method.upper(), url)
                assert found, f"{method.upper()} {url} has no schema file"
                out.add(found)
    return out


def test_every_page_and_service_address_has_a_schema_file_and_every_file_an_address():
    assert documented() - {"cli/openapi.json"} == {f for f in FILES if f.startswith(("service/", "pages/"))}


def test_the_readme_lists_every_schema_file():
    text = (SC.SCHEMAS / "README.md").read_text(encoding="utf-8")
    named = set(re.findall(r"\x60((?:(?:cli|service|pages)/)?[a-z-]+\.json)\x60", text))
    assert {f for f in FILES if not f.startswith("cli/")} | {"cli/error.json"} <= named
    assert named <= {*FILES, "openapi.json"}


# ------------------------------------------------------------ the files themselves

@pytest.mark.parametrize("name", FILES)
def test_a_schema_file_is_sound(name):
    """Keywords the reader knows, references that lead somewhere, required keys that are described, and every object
    closed or said to be open."""
    doc = doc_of(name)
    assert doc["$schema"] == "https://json-schema.org/draft/2020-12/schema" and doc["title"]
    for at, s in walk(doc):
        assert set(s) <= SC.KEYWORDS, (at, set(s) - SC.KEYWORDS)
        if "$ref" in s:
            SC._target(s["$ref"], SC.SCHEMAS / name)
        if "pattern" in s:
            re.compile(s["pattern"])
        if "properties" in s:
            assert set(s.get("required", [])) <= set(s["properties"]), at
        if "object" in s.get("type", "") and name != "cli/openapi.json":
            assert "additionalProperties" in s, f"{at}: says nothing about other keys"


def test_every_shared_part_is_used():
    text = "".join((SC.SCHEMAS / f).read_text(encoding="utf-8") for f in FILES)
    unused = [d for d in doc_of("common.json")["$defs"] if f'#/$defs/{d}"' not in text]
    assert not unused


# The objects whose values are not described, only that they are there: AWS's own structures and what an action asks.
OPEN = {("common.json", "parameters"), ("common.json", "request"), ("common.json", "expected"), ("common.json", "before"),
        ("common.json", "fields"),
        ("cli/setup.json", "settings"),
        ("cli/cors.json", "items")}     # tw-s3 cors NAME: each CORS rule as S3 holds it


def test_only_awss_own_structures_are_left_open():
    found = {(name, at.rsplit(".", 1)[1]) for name in FILES for at, s in walk(doc_of(name))
             if s.get("additionalProperties") == {}}
    assert found == OPEN


# ------------------------------------------------------------ real outputs

@pytest.mark.parametrize("name", sorted(COMMANDS))
def test_every_command_follows_its_schema(name, places):
    argv = argv_for(name, places)
    _, out, _ = run([*argv, "--json"], places.sample.aws)
    doc = strict_json(out)
    assert SC.against(doc, SC.command_schema(name, doc)) == []


def test_every_page_the_sample_console_shows_follows_its_schema(crawl):
    wrong = {}
    for url, (status, doc) in crawl["answers"].items():
        doc = json.loads(json.dumps(doc, allow_nan=False))      # as the console reads it
        if found := SC.against(doc, SC.service_schema("GET", url, status)):
            wrong[url] = found[:3]
    assert not wrong, json.dumps(wrong, indent=1)


@pytest.mark.parametrize("nothing", [False, True], ids=["buckets", "no buckets, nothing kept"])
def test_the_overview_follows_its_schema_with_and_without_buckets(nothing, sample):
    if nothing:
        sample.aws.world.buckets.clear()
        shutil.rmtree(sample.settings.state_dir, ignore_errors=True)
    service = web.S3Service(web.BucketsTool(sample.settings, sample.aws, sample.state), open=True,
                            tool_id=sample.settings.plugin_id)
    for url in ("overview", "overview/charts", "buckets", "regions", "tables", "tips", "cleanup", "request-metrics"):
        name, doc = call(service, "GET", f"/v1/pages/{url}")
        assert name != "service/error.json" and SC.against(doc, name) == [], url


def call(service, method, url, body=None):
    status, doc = service.handle(method, url, {}, b"" if body is None else json.dumps(body).encode())
    return SC.service_schema(method, url, status), json.loads(json.dumps(doc, allow_nan=False))


@pytest.fixture(scope="module")
def kept():
    return {}


@pytest.fixture
def real(places, crawl, kept, monkeypatch):
    """One real output for each schema file: the commands, every page, and the service's other answers (made once)."""
    if kept:
        return kept
    docs = {}

    def keep(name, doc):
        assert SC.against(doc, name) == [], name
        docs.setdefault(name, doc)
    aws = places.sample.aws
    for name in COMMANDS:
        doc = strict_json(run([*argv_for(name, places), "--json"], aws)[1])
        keep(SC.command_schema(name, doc), doc)
    for name, argv in more(places).items():
        for bucket in sample_buckets(places.sample):      # the first bucket it is not refused for
            doc = strict_json(run([name, *[bucket if a == "@B" else a for a in argv], "--json"], aws)[1])
            keep(SC.command_schema(name, doc), doc)
            if f"cli/{name}.json" in docs:
                break
    result = kit_console.EnsureResult("planned", "http://127.0.0.1:1", [kit_console.Step("plug-in file", "would")])
    monkeypatch.setattr(kit_console, "ensure", lambda *a, **k: result)
    doc = strict_json(run(["install", "--json"], aws)[1])
    keep(SC.command_schema("install", doc), doc)
    for url, (status, doc) in crawl["answers"].items():
        keep(SC.service_schema("GET", url, status), json.loads(json.dumps(doc)))
    sm = places.sample      # a service of its own, as this one is changed
    service = web.S3Service(web.BucketsTool(sm.settings, sm.aws, sm.state), open=True, tool_id=sm.settings.plugin_id,
                            openapi_doc=openapi_doc())
    for path in ("health", "status", "needs", "agents", "unused", "grew", "pages/broke", "catalog", "tags", "unmanaged",
                 "settings"):
        keep(*call(service, "GET", f"/v1/{path}"))
    _many(service, keep)
    keep(*call(service, "GET", "/v1/groups"))
    keep(*call(service, "GET", "/v1/group-people?group=Finance"))
    keep(*call(service, "GET", "/v1/pages/request-metrics"))     # no button opens it now: they open the card's form
    keep(*call(service, "GET", "/v1/nothing"))
    need = next(i for i in saved_needs(service) if any(c["key"] == "later" for c in i.get("choices", [])))
    keep(*call(service, "POST", f"/v1/needs/{web.quote(need['id'], safe='')}/answer", {"choice": "later"}))
    shown = next(p for p in crawl["plans"] if p.get("action") == "fix")
    keep(*call(service, "POST", "/v1/plan", shown))
    sealed = service.handle("POST", "/v1/plan", {}, json.dumps(shown).encode())[1]["plan"]
    keep(*call(service, "POST", "/v1/apply", {"plan": sealed}))
    saved = service.handle("GET", "/v1/settings", {}, b"")[1]
    keep(*call(service, "PUT", "/v1/settings", {"section": "metrics", "values": {"size_warn_percent": 70},
                                                "base": saved["base"]}))
    kept.update(docs)
    return kept


def _many(service, keep):
    """The pages for managing many buckets: each answer once."""
    fields, many = {"owner": "alex-rivera", "project": "older-buckets", "environment": "prod"}, "/v1/manage-many"
    everything = {"all": {"q": ""}}
    keep(*call(service, "GET", f"{many}/list?filter=cant"))
    keep(*call(service, "POST", f"{many}/form", {"pick": everything}))
    keep(*call(service, "PUT", f"{many}/later", {"mode": "manage", "fields": fields}))
    name, plan = call(service, "POST", f"{many}/plan", {"pick": everything, "fields": fields})
    service.tool.many_tool().many.join()
    plan = call(service, "GET", f"{many}/plan/{plan['plan']}")[1]
    keep("service/manage-many-plan.json", plan)
    keep(*call(service, "GET", f"{many}/plan/{plan['plan']}/left-out"))
    name, run = call(service, "POST", f"{many}/run", {"plan": plan["plan"], "count": plan["count"]})
    service.tool.many_tool().many.join()
    keep(*call(service, "GET", f"{many}/run"))
    keep(*call(service, "GET", many))
    keep(*call(service, "GET", f"{many}/notes"))
    keep(*call(service, "GET", "/v1/pages/manage-many/notes"))


def saved_needs(service):
    return service.handle("GET", "/v1/needs", {}, b"")[1]["items"]


def more(places) -> dict[str, list[str]]:
    """Command lines for the commands whose everyday one is refused on the sample (@B: each bucket in turn)."""
    aws, tmp = places.sample.aws, places.tmp
    granted = next(b for b in strict_json(run(["check", "--json"], aws)[1])["buckets"] if b.get("grants"))
    principal, mode, folder = granted["grants"][0].split(" ")
    listing = strict_json(run(["files", B, "--versions", "--sample", "--json"], aws)[1])
    made = strict_json(run([*COMMANDS["new"][:-1], "--apply", "--json"], aws)[1])["plan"]["bucket"]      # empty, so it can go
    old = next(f for f in listing["files"] if f["versions"][0]["size"] is not None)
    return {"adopt": ["@B", "--owner", "sales", "--purpose", "web", "--environment", "dev", "--sensitivity", "internal",
                      "--retention", "365"],
            "delete": [made, "--confirm", made],
            "stop-managing": ["campaigns-qa-use1-m4q1"],
            "revoke": [granted["bucket"], principal, mode, *([] if folder == "/" else ["--folder", folder])],
            "get": [B, "README.txt", str(tmp / "dl"), "--sample"],
            "link": [B, "README.txt", "--sample"],
            "class": [B, "README.txt", "GLACIER", "--sample"],
            "rm": [B, "README.txt", "--confirm", "README.txt", "--sample"],
            "restore": [B, old["key"], old["versions"][0]["version_id"], "--sample"]}


def test_the_sample_reaches_every_schema_file(real):
    # Connect AWS is served on a packaged install only (tests/test_connect_routes.py holds its six calls and their refusals to their files).
    # The console's own header is not sent to a service in open mode (tests/test_needs_alone.py holds its answer to its file).
    assert set(OUTPUTS) - set(real) == {SC.ALONE, "service/setup-connect.json",
                                        "service/setup-connect-refused.json", "service/setup-page.json",
                                            # the rule's old address, which no page links to (tests/test_clean_up.py asks it)
                                            "pages/clean-up-rule.json",
                                            # no bucket of the sample has MFA delete on (tests/test_aws_steps.py asks it)
                                            "pages/bucket-mfa-delete.json"}


def drifts(doc, schema, path):
    """(what, changed copy) for each way the top of an output can drift: a new key, a key gone, another kind of value."""
    while "$ref" in schema:
        schema, path = SC._target(schema["$ref"], path)
    if isinstance(doc, list):
        yield "an object for a list", {"items": doc}
        return
    yield "a new key", {**doc, "brand_new_key": 1}
    for key in schema.get("required", []):
        yield f"{key} gone", {k: v for k, v in doc.items() if k != key}
    for key in doc:
        yield f"{key} of another kind", {**doc, key: "text" if isinstance(doc[key], (dict, list)) else {"surprise": [None]}}


def test_every_kind_of_drift_is_caught(real):
    missed = []
    for name, doc in real.items():
        if name == "cli/openapi.json":      # OpenAPI's own shape; test_openapi_drift.py holds its content
            continue
        path = SC.SCHEMAS / name
        for what, changed in drifts(doc, SC.load(path), path):
            if not SC.problems(changed, SC.load(path), path):
                missed.append((name, what))
    assert not missed


def test_drift_deep_in_a_page_is_caught_and_named(real):
    page = copy.deepcopy(real["pages/overview.json"])
    tile = page["board"][0]["panels"][-1]
    assert tile["kind"] == "tile"
    tile["value"] = 28
    assert SC.against(page, "pages/overview.json") == [f"$.board[0].panels[{len(page['board'][0]['panels']) - 1}].value: int '28', expected string"]
    tile["value"], tile["kind"] = "28", "dial"
    assert SC.against(page, "pages/overview.json")
    bucket = copy.deepcopy(real["pages/bucket.json"])
    bucket["actions"][0].update(form="/v1/forms/s3_bucket_change", plan={"type": "s3_bucket"})
    assert "expected exactly one" in SC.against(bucket, "pages/bucket.json")[0]       # a button does one thing
    bucket = copy.deepcopy(real["pages/bucket.json"])
    bucket["facts"][0]["value"] = None
    assert SC.against(bucket, "pages/bucket.json") == ["$.facts[0].value: NoneType 'None', expected string"]


# ------------------------------------------------------------ the reader and the watch

def test_the_reader_reads_the_keywords():
    here = SC.SCHEMAS / "common.json"

    def bad(value, schema):
        return bool(SC.problems(value, schema, here))
    assert bad(True, {"type": "integer"}) and bad(1.5, {"type": "integer"}) and not bad(3, {"type": "number"})
    assert bad(float("nan"), {"type": "number"}) and bad(True, {"type": "number"})
    assert bad(1, {"const": True}) and bad("x", {"enum": ["y"]}) and not bad(None, {"type": ["string", "null"]})
    assert bad({"a": 1}, {"additionalProperties": False}) and bad({}, {"required": ["a"]})
    assert bad({"g_x": 1}, {"patternProperties": {"^g_": {"type": "string"}}, "additionalProperties": False})
    assert not bad({"g_x": "1"}, {"patternProperties": {"^g_": {"type": "string"}}, "additionalProperties": False})
    point = {"type": "array", "prefixItems": [{"type": "string"}], "items": False, "minItems": 1}
    assert bad(["a", 1], point) and bad([], point) and not bad(["a"], point)
    assert bad(["a", "b"], {"maxItems": 1}) and bad("http://x", {"pattern": "^https://"})
    assert bad(1, {"anyOf": [{"type": "string"}, {"type": "null"}]}) and not bad(1, {"anyOf": [{}, {"type": "null"}]})
    assert bad({"a": 1, "b": 1}, {"oneOf": [{"required": ["a"]}, {"required": ["b"]}]})
    assert bad("fine", {"$ref": "#/$defs/tone"}) and not bad("ok", {"$ref": "#/$defs/tone"})
    with pytest.raises(ValueError, match="does not read"):
        SC.problems(1, {"minimum": 3}, here)


def test_the_watch_notices_a_surprise_in_any_test(sample, service, monkeypatch):
    """What conftest.py relies on: an output changed in the code is noted without the test asking."""
    real_table, real_status = cli.region_table, service.tool.status
    monkeypatch.setattr(cli, "region_table", lambda s: [{**r, "colour": "blue"} for r in real_table(s)])
    run(["regions", "--json"], sample.aws)
    assert [s for s in SC.surprises if "regions[0].colour: not in the schema" in s]
    SC.surprises.clear()
    monkeypatch.setattr(service.tool, "status", lambda *a, **k: {**real_status(*a, **k), "tone": "fine"})
    service.handle("GET", "/v1/status", {}, b"")
    assert [s for s in SC.surprises if "tone: 'fine' is not one of" in s]
    SC.surprises.clear()
    SC.note(None, "GET /v1/pages/new", {})
    SC.note("pages/new.json", "GET /v1/pages/new", {})
    assert len(SC.surprises) == 2
    SC.surprises.clear()


def test_an_overview_tile_says_its_line_or_what_is_missing():
    """With no storage numbers to read, a tile says why (missing) in place of its line. Whether a test met that
    depended on how fast the background reading failed, so the full check failed now and then."""
    path = SC.SCHEMAS / "common.json"
    tile = {"kind": "tile", "key": "forecast", "label": "Month forecast"}

    def check(doc):
        return SC.problems(doc, {"$ref": "#/$defs/panel_tile"}, path, "$")
    assert not check({**tile, "line": "Cost not known yet"})
    assert not check({**tile, "missing": {"line": "AWS (CloudWatch) refused to give the storage numbers the last time", "settings": True}})
    assert check(tile)
