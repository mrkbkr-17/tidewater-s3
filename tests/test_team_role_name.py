"""The console's team role may have any name: S3 knows only the word admin. So a console that names its
team role anew, a January console (0.3.0-18) that still says edw_admin, and settings saved by an earlier S3 change nothing
in who may use it. A team role's name sent as somebody's role is an unknown word, and gives no right."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest
from signed_note import signed
from tidewater_toolkit.testing import SECRET

from tidewater_s3 import web
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings, load_settings
from tidewater_s3.web import UNKNOWN_ROLE, BucketsTool, S3Service, openapi_doc

NOW = datetime(2026, 12, 15, 12, tzinfo=timezone.utc)
AT = int(NOW.timestamp())
OLD, NEW = "edw_admin", "tidewater_admin"       # the console's team role: up to now, and as proposed
SAVE = {"section": "check", "values": {"stale_check_hours": 30}}


def note(role, team):
    """What the console signs, 0.3.0-18 and newer: its seven fields, with one role for this tool."""
    return signed({"sub": "sam-rivera", "name": "Sam", "roles": [role], "team": team, "aud": "s3", "iat": AT, "exp": AT + 120})


def service(settings, folder):
    sm = Sample(settings, now=lambda: NOW, folder=folder)
    tool = BucketsTool(sm.settings, sm.aws, sm.state, clock=lambda: NOW.timestamp())
    return sm, S3Service(tool, SECRET, tool_id="s3", openapi_doc=openapi_doc(), clock=lambda: NOW.timestamp())


def rights(svc, who):
    """(looks, changes a bucket, saves a setting): each 200, or the words of the refusal."""
    def ask(method, path, doc=None):
        status, said = svc.handle(method, path, who, b"" if doc is None else json.dumps(doc).encode())
        return status if status == 200 else said["message"]
    name = svc.tool.state.last_check()["result"]["buckets"][0]["bucket"]
    plan = {"type": "s3_bucket", "action": "limit", "bucket": name, "fields": {"limit_gb": "7"}}
    return ask("GET", "/v1/pages/buckets"), ask("POST", "/v1/plan", plan), ask("PUT", "/v1/settings", SAVE)


THEIRS = {"viewer": (UNKNOWN_ROLE,) * 3, "editor": (UNKNOWN_ROLE,) * 3, "admin": (200, 200, 200)}


# Settings an earlier S3 saved: with no word on roles, and with the retired setting naming the team role, old or new.
@pytest.mark.parametrize("saved", ["", "change_roles = []\n", f'change_roles = ["{OLD}"]\n', f'change_roles = ["{NEW}"]\n',
                                   'change_roles = ["viewer"]\n'])
def test_nobody_loses_or_gains_a_right_with_settings_saved_before(tmp_path, saved):
    path = tmp_path / "settings.toml"
    path.write_text(saved + "stale_check_hours = 20\n", encoding="utf-8")
    sm, svc = service(load_settings(path), tmp_path / "state")
    try:
        assert {r: rights(svc, note(r, r == "admin")) for r in THEIRS} == THEIRS
        for word in (OLD, NEW, "house_admin"):
            for team in (True, False):
                assert rights(svc, note(word, team)) == (UNKNOWN_ROLE,) * 3, (word, team)
    finally:
        sm.close()


def test_the_code_names_no_team_role():
    assert web.ADMIN == "admin"
    for path in Path(web.__file__).parent.rglob("*.py"):
        assert not re.search(rf"\b({OLD}|{NEW}|TEAM_ROLE)\b", path.read_text(encoding="utf-8")), path.name
