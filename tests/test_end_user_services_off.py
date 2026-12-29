"""End user services is not in the first release (offered.END_USER_SERVICES is off): nothing served, listed or written names it."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest
from signed_note import signed
from tidewater_toolkit.testing import SECRET

from tidewater_s3 import file_buttons as BUTTONS
from tidewater_s3 import offered as OFFERED
from tidewater_s3 import web
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)
NAMED = re.compile(r"end[ -]user[ -]services?|user[-_ ]self[-_ ]service|my[-_]access|/v1/files\b|files-buttons", re.IGNORECASE)
NOTES = ("handoff", "review", "plans", "status.md", "decisions.md", "plain-words")        # what was done and decided, not a guide


@pytest.fixture
def svc(tmp_path):
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path / "state")
    tool = web.BucketsTool(sm.settings, sm.aws, sm.state, clock=lambda: NOW.timestamp())
    yield web.S3Service(tool, SECRET, tool_id="s3", openapi_doc=web.openapi_doc(), clock=lambda: NOW.timestamp())
    sm.close()


def ask(svc, method, path, **claims):
    now = int(NOW.timestamp())
    who = signed({"sub": "sam", "name": "Sam", "aud": "s3", "iat": now, "exp": now + 60, **claims}, SECRET)
    return svc.handle(method, path, {**who, BUTTONS.DRAWS_HEADER: "files"}, b"" if method == "GET" else b"{}")


def test_it_is_off():
    assert OFFERED.END_USER_SERVICES is False


def test_its_addresses_answer_like_one_that_is_not_there(svc):
    bucket = svc.tool.state.last_check()["result"]["buckets"][0]["bucket"]
    calls = [("GET", web.SELF_SERVICE), ("GET", web.MY_ACCESS), ("GET", web.SELF_SERVICE + "?again=1"),
             ("GET", f"/v1/pages/buckets/{bucket}/files"), ("GET", f"/v1/pages/buckets/{bucket}/files?account=other"),
             *(("PUT" if path == BUTTONS.PART else "POST", path) for path in BUTTONS.PATHS)]
    end_user = {"roles": [], "team": False, "username": "sam.rivera", "groups": [], "groups_complete": True, "user_self_service_on": True}
    for method, path in calls:
        assert ask(svc, method, path, roles=["admin"], team=True)[0] == 404, path
        assert ask(svc, method, path, **end_user) == ask(svc, method, "/v1/no-such-address", **end_user), path
        assert ask(svc, method, path, **end_user)[1]["message"] == "S3 is only for admins of Tidewater."


def test_nothing_served_names_it(svc):
    served = {path: ask(svc, "GET", path, roles=["admin"], team=True) for path in
              ("/v1/plugin.json", "/v1/openapi.json", "/v1/settings", "/v1/pages/overview", "/v1/pages/buckets")}
    assert {status for status, _ in served.values()} == {200}
    assert not [path for path, (_, doc) in served.items() if NAMED.search(json.dumps(doc))]
    assert "groups" not in served["/v1/settings"][1]      # the count the console's page shows


def test_nothing_written_names_it():
    docs = [p for p in (ROOT / "docs").rglob("*.md") if p.relative_to(ROOT / "docs").parts[0] not in NOTES]
    schemas = [p for p in (ROOT / "schemas").rglob("*") if p.is_file()]
    files = [ROOT / "README.md", ROOT / "CHANGELOG.md", ROOT / "openapi.json", *docs, *schemas]
    assert not [str(p.relative_to(ROOT)) for p in files if NAMED.search(p.read_text(encoding="utf-8"))]
