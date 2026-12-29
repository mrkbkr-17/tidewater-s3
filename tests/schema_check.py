"""The schema files in schemas/ against real outputs.

A small JSON Schema (2020-12) reader for the keywords those files use, so the tests need no new package; a keyword it
does not know is an error, never ignored. Also which schema file belongs to which command and service address, and
the watch tests/conftest.py puts on every --json output and /v1 answer any test makes."""

from __future__ import annotations

import json
import math
import re
from functools import cache
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

SCHEMAS = Path(__file__).resolve().parents[1] / "schemas"
LATER = Path(__file__).resolve().parent / "later_schemas"     # End user services' files, while offered.END_USER_SERVICES is off
WORDS_ONLY = {"$schema", "$defs", "title", "description"}
KEYWORDS = WORDS_ONLY | {"$ref", "type", "const", "enum", "anyOf", "oneOf", "properties", "patternProperties",
                         "required", "additionalProperties", "items", "prefixItems", "minItems", "maxItems", "pattern"}


def file_of(name: str) -> Path:
    """The schema file of this name: in schemas/, or beside the tests while what it describes is switched off."""
    return LATER / name if (LATER / name).is_file() else SCHEMAS / name


@cache
def load(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _is(value: Any, kind: str) -> bool:
    if kind == "null":
        return value is None
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "integer":     # True is not a count
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "number":      # NaN and Infinity are not JSON
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    return isinstance(value, {"string": str, "array": (list, tuple), "object": dict}[kind])


def _same(a: Any, b: Any) -> bool:
    return a == b and isinstance(a, bool) == isinstance(b, bool)


def _target(ref: str, path: Path) -> tuple[Any, Path]:
    name, _, pointer = ref.partition("#")
    where = (path.parent / name).resolve() if name else path
    if LATER in where.parents:      # a file kept there refers to common.json as it did in schemas/
        where = file_of(str(where.relative_to(LATER)))
    schema: Any = load(where)
    for part in pointer.strip("/").split("/") if pointer.strip("/") else []:
        schema = schema[part]
    return schema, where


def _kind(schema: Any, path: Path) -> Any:
    """The one value a schema allows for "kind" (a panel's), to name the right choice in an error."""
    while isinstance(schema, dict) and "$ref" in schema:
        schema, path = _target(schema["$ref"], path)
    return schema.get("properties", {}).get("kind", {}).get("const") if isinstance(schema, dict) else None


def problems(value: Any, schema: Any, path: Path, at: str = "$") -> list[str]:
    """Where value does not follow the schema ([] when it does). path: the file the schema is in."""
    if schema is True or schema is False:
        return [] if schema else [f"{at}: not in the schema"]
    if unknown := set(schema) - KEYWORDS:
        raise ValueError(f"{path.name} uses {sorted(unknown)}, which tests/schema_check.py does not read")
    out: list[str] = []
    if "$ref" in schema:
        target, where = _target(schema["$ref"], path)
        out += problems(value, target, where, at)
    if "type" in schema:
        kinds = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_is(value, k) for k in kinds):
            return [*out, f"{at}: {type(value).__name__} {str(value)[:40]!r}, expected {' or '.join(kinds)}"]
    if "const" in schema and not _same(value, schema["const"]):
        out.append(f"{at}: {str(value)[:40]!r}, expected {schema['const']!r}")
    if "enum" in schema and not any(_same(value, v) for v in schema["enum"]):
        out.append(f"{at}: {str(value)[:40]!r} is not one of {schema['enum']}")
    if isinstance(value, str) and "pattern" in schema and not re.search(schema["pattern"], value):
        out.append(f"{at}: {value[:60]!r} does not match {schema['pattern']}")
    if "anyOf" in schema:
        tries = [problems(value, s, path, at) for s in schema["anyOf"]]
        if all(tries):
            named = [t for s, t in zip(schema["anyOf"], tries)
                     if isinstance(value, dict) and "kind" in value and _kind(s, path) == value["kind"]]
            out += named[0] if named else min(tries, key=len)
    if "oneOf" in schema:
        fits = sum(not problems(value, s, path, at) for s in schema["oneOf"])
        if fits != 1:
            out.append(f"{at}: follows {fits} of {json.dumps(schema['oneOf'])}, expected exactly one")
    if isinstance(value, dict):
        props, patterns = schema.get("properties", {}), schema.get("patternProperties", {})
        out += [f"{at}.{k}: missing" for k in schema.get("required", []) if k not in value]
        for k, v in value.items():
            if not isinstance(k, str):
                out.append(f"{at}: key {k!r} is not text")
                continue
            fitting = ([props[k]] if k in props else []) + [s for p, s in patterns.items() if re.search(p, k)]
            for s in fitting or [schema.get("additionalProperties", True)]:
                out += problems(v, s, path, f"{at}.{k}")
    if isinstance(value, (list, tuple)):
        first = schema.get("prefixItems", [])
        for i, v in enumerate(value):
            out += problems(v, first[i] if i < len(first) else schema.get("items", True), path, f"{at}[{i}]")
        if len(value) < schema.get("minItems", 0) or len(value) > schema.get("maxItems", len(value)):
            out.append(f"{at}: {len(value)} items, expected {schema.get('minItems', 0)} to {schema.get('maxItems', 'any')}")
    return out


def against(value: Any, name: str) -> list[str]:
    """value against schemas/NAME."""
    path = file_of(name)
    return problems(value, load(path), path)


# ------------------------------------------------------------ which file describes what

def command_schema(command: str, doc: Any) -> str:
    """The schema file of a command's --json document (an error has the same one for every command)."""
    error = isinstance(doc, dict) and doc.get("status") == "error"
    return "cli/error.json" if error else f"cli/{command}.json"


SERVICE = {("GET", "/v1/health"): "service/health.json", ("GET", "/v1/plugin.json"): "service/plugin.json",
           ("GET", "/v1/openapi.json"): "cli/openapi.json", ("GET", "/v1/status"): "service/status.json",
           ("GET", "/v1/needs"): "service/needs.json", ("GET", "/v1/agents"): "service/agents.json",
           ("GET", "/v1/user-self-service"): "service/user-self-service.json", ("GET", "/v1/my-access"): "service/user-self-service.json",
           ("GET", "/v1/unused"): "service/unused.json", ("GET", "/v1/catalog"): "service/catalog.json",
           ("GET", "/v1/tags"): "service/tags.json",
           ("GET", "/v1/unmanaged"): "service/unmanaged.json",
           ("GET", "/v1/manage-many"): "service/manage-many.json",
           ("POST", "/v1/manage-many/check"): "service/manage-many.json", ("GET", "/v1/manage-many/list"): "service/manage-many-list.json",
           ("GET", "/v1/manage-many/notes"): "service/manage-many-notes.json",
           ("GET", "/v1/pages/manage-many/notes"): "service/manage-many-notes-file.json",
           ("POST", "/v1/manage-many/form"): "service/manage-many-form.json", ("POST", "/v1/manage-many/plan"): "service/manage-many-plan.json",
           ("GET", "/v1/manage-many/run"): "service/manage-many-run.json", ("POST", "/v1/manage-many/run"): "service/manage-many-run.json",
           ("POST", "/v1/manage-many/run/again"): "service/manage-many-run.json",
           ("PUT", "/v1/manage-many/later"): "service/manage-many-later.json",
           ("GET", "/v1/grew"): "service/grew.json", ("GET", "/v1/pages/broke"): "service/broke.json", ("GET", "/v1/groups"): "service/groups.json",
           ("GET", "/v1/group-people"): "service/group-people.json",
           ("GET", "/v1/settings"): "service/settings.json", ("PUT", "/v1/settings"): "service/settings-saved.json",
           ("POST", "/v1/plan"): "service/plan.json", ("POST", "/v1/apply"): "service/apply.json",
           ("GET", "/v1/pages/overview/charts"): "pages/overview-charts.json",
           # The Files card's buttons (file_buttons.py).
           ("POST", "/v1/files/download"): "service/files-download.json",
           ("POST", "/v1/files/upload/start"): "service/files-upload-start.json",
           ("PUT", "/v1/files/upload/part"): "service/files-upload-part.json",
           ("POST", "/v1/files/upload/finish"): "service/files-upload-finish.json",
           ("POST", "/v1/files/upload/stop"): "service/files-upload-stop.json"}
ALONE = "service/needs-alone.json"      # GET /v1/needs with the console's own header
CONNECT = "/v1/setup/connect/"
SETUP_PAGE = "/v1/setup/page"
PATTERNS = [("POST", r"/v1/needs/[^/]+/answer", "service/needs-answer.json"),
            ("GET", r"/v1/manage-many/plan/[^/]+/left-out", "service/manage-many-left-out.json"),
            ("(?:GET|POST)", r"/v1/manage-many/plan/[^/]+(?:/leave-out)?", "service/manage-many-plan.json"),
            ("GET", r"/v1/forms/[^/]+", "pages/form.json"),
            ("GET", r"/v1/pages/buckets/-/choose/[^/]+", "pages/bucket-cannot.json"),
            ("GET", r"/v1/pages/buckets/[^/]+/access-points/[^/]+", "pages/access-point.json"),
            ("GET", r"/v1/pages/buckets/[^/]+/([a-z-]+)", r"pages/bucket-\1.json"),
            ("GET", r"/v1/pages/buckets/[^/]+", "pages/bucket.json"),
            ("GET", r"/v1/pages/tables/[^/]+", "pages/table-bucket.json"),
            ("GET", r"/v1/pages/([a-z-]+)", r"pages/\1.json")]


def service_schema(method: str, target: str, status: int = 200) -> str | None:
    """The schema file of a service answer; None for an address no file describes."""
    path = urlsplit(target).path.rstrip("/")
    if path.startswith(CONNECT):      # Connect AWS: a refusal there has its own shape (error is the sentence)
        return "service/setup-connect.json" if status == 200 else "service/setup-connect-refused.json"
    if path.startswith(SETUP_PAGE):   # S3's own page and its seven steps: the same shape for a refusal
        return "service/setup-page.json" if status == 200 else "service/setup-connect-refused.json"
    if status != 200:
        return "service/error.json"
    if (method, path) in SERVICE:
        return SERVICE[method, path]
    for m, pattern, name in PATTERNS:
        if re.fullmatch(m, method) and (found := re.fullmatch(pattern, path)):
            return found.expand(name)
    return None


# ------------------------------------------------------------ the watch on every test's outputs

surprises: list[str] = []     # what the outputs of the test under way got wrong (conftest.py fails the test on any)


def note(name: str | None, what: str, doc: Any) -> None:
    if name is None:
        surprises.append(f"{what}: no schema file describes this answer")
    elif not file_of(name).is_file():
        surprises.append(f"{what}: schemas/{name} is missing")
    else:
        surprises.extend(f"{what} (schemas/{name}): {p}" for p in against(doc, name)[:5])


def watch(cli: Any, web: Any) -> None:
    """Check every --json document cli.main writes and every answer of the S3 service against its schema file."""
    real_main, real_handle = cli.main, web.S3Service.handle
    commands = set(next(a for a in cli._parser()._actions if a.dest == "command").choices)

    def main(argv=None, aws=None, out=None, *args, **kwargs):
        start = out.tell() if hasattr(out, "getvalue") else None
        try:
            return real_main(argv, aws, out, *args, **kwargs)
        finally:
            words = list(argv or [])
            command = next((w for w in words if w in commands), "")
            if start is not None and ("--json" in words or command == "openapi"):
                try:
                    doc = json.loads(out.getvalue()[start:])
                except ValueError:
                    doc = None      # --help, or nothing written: test_exit_codes.py holds that it is one document
                if doc is not None:
                    note(command_schema(command, doc), "tw-s3 " + " ".join(map(str, words))[:80], doc)

    def handle(self, method, target, headers=None, body=b""):
        status, doc = real_handle(self, method, target, headers, body)
        if isinstance(self.tool, web.BucketsTool):     # not a test's stand-in tool
            alone = status == 200 and any(str(v).startswith("v1-needs.") for v in (headers or {}).values()) and not self.open
            note(ALONE if alone else service_schema(method.upper(), target, status), f"{method} {target[:80]} {status}", doc)
        return status, doc

    main.__wrapped__, handle.__wrapped__ = real_main, real_handle
    cli.main, web.S3Service.handle = main, handle
