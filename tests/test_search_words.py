"""What the console's search finds of S3 (search_words.py): the tasks, and everyday words for tabs and settings.
Offline: the sample account and made-up names, no AWS."""

from __future__ import annotations

import dataclasses
from datetime import datetime, timezone

import pytest
from signed_note import console_header
from tidewater_s3 import offered as OFFERED
from tidewater_s3 import search_words as SEARCH
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings
from tidewater_s3.web import REQUEST_TYPE, BucketsTool, S3Service, openapi_doc
from tidewater_toolkit.testing import SECRET

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
# The form a person reaches next, on the bucket they pick, for the tasks that open the list.
NEXT_FORM = {"own-key": "change", "malware-scanning": "scan", "give-access": "access", "size-limit": "limit"}


@pytest.fixture
def world(tmp_path, monkeypatch):
    import boto3

    def no_session(*a, **k):
        raise AssertionError("made a boto3 session")
    monkeypatch.setattr(boto3, "Session", no_session)
    monkeypatch.setattr(boto3, "client", no_session)
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path / "state")
    tool = BucketsTool(sm.settings, sm.aws, sm.state, clock=lambda: NOW.timestamp())
    svc = S3Service(tool, SECRET, tool_id=sm.settings.plugin_id, openapi_doc=openapi_doc(), clock=lambda: NOW.timestamp())

    def get(path: str, role: str):
        return svc.handle("GET", path, console_header(SECRET, "sam", (role,), sm.settings.plugin_id, now=NOW.timestamp()))
    yield tool, get
    sm.close()


def words_ok(words):
    assert 0 < len(words) <= 20 and len(set(words)) == len(words)
    assert all(isinstance(w, str) and w == w.strip().lower() and 0 < len(w) <= 40 for w in words), words


def test_the_tasks_keep_to_the_shape_and_the_words_agreed(world):
    tool, _ = world
    found = tool.manifest()["tasks"]
    assert [(t["label"], t["line"]) for t in found] == [
        ("New bucket", "Make a bucket that follows your rules."),
        ("Find old files to delete", "Opens Clean up."),
        ("See who can open a bucket", "Everyone with access, and why."),
        ("Encrypt a bucket with your own key", "Choose the bucket, then Encryption."),
        ("Turn on malware scanning", "AWS charges about $0.09 for each GB scanned."),
        ("Give someone access to a bucket", "For one person or a group."),
        ("Set a size limit for a bucket", "Tidewater warns you when the bucket is over it."),
    ]
    assert len({t["key"] for t in found}) == len(found) <= 30
    assert [t["key"] for t in found if t.get("common")] == ["new-bucket", "old-files", "who-can-open"]
    for t in found:
        assert set(t) <= {"key", "label", "line", "words", "common", "who", "opens"}
        assert len(t["label"]) <= 60 and len(t["line"]) <= 120 and len(t["opens"]) == 1
        words_ok(t["words"])


def test_each_task_is_an_admins_and_opens_something(world):
    tool, get = world
    m = tool.manifest()
    tabs = {t["key"]: t["page"] for t in m["tabs"]}
    for t in m["tasks"]:
        (kind, target), = t["opens"].items()
        assert t["who"] == ["admin"]
        status, doc = get(tabs[target]["source"] if kind == "tab" else target, "admin")
        assert status == 200 and doc["kind"] == (tabs[target]["kind"] if kind == "tab" else "form"), (t["key"], doc)
        if t["key"] in NEXT_FORM:
            bucket = tool.state.last_check()["result"]["buckets"][0]["bucket"]
            status, doc = get(f"/v1/forms/{REQUEST_TYPE}_{NEXT_FORM[t['key']]}?bucket={bucket}", "admin")
            assert status == 200, (t["key"], doc)


def test_the_scan_price_is_the_settings_own(world):
    tool, _ = world
    tool.s = dataclasses.replace(tool.s, scan_cents_per_gb=12)
    line = next(t["line"] for t in tool.manifest()["tasks"] if t["key"] == "malware-scanning")
    assert line == "AWS charges about $0.12 for each GB scanned."


def test_no_scanning_task_where_no_page_offers_it(world, monkeypatch):
    tool, _ = world
    monkeypatch.setattr(OFFERED, "by_setup_file", lambda s: True)
    assert not tool._offers("malware-scanning")
    assert "malware-scanning" not in [t["key"] for t in tool.manifest()["tasks"]]


@pytest.mark.parametrize("plugin_id", ["s3", "s3-team"])
def test_every_tab_and_setting_has_everyday_words(world, plugin_id):
    tool, _ = world
    tool.s = dataclasses.replace(tool.s, plugin_id=plugin_id)
    m = tool.manifest()
    assert "All accounts" in [t["label"] for t in m["tabs"]]
    for tab in m["tabs"]:
        words_ok(tab["words"])
    keys = {t["key"] for t in m["tabs"]}
    assert all(t["opens"].get("tab", plugin_id) in keys for t in m["tasks"])
    fields = [f for s in m["settings"]["sections"] for f in s["fields"]]
    for f in fields:
        words_ok(f["words"])
        assert f["key"] in SEARCH.FIELDS or f["key"].startswith("group_role_"), f"{f['key']} has no words of its own"


def test_the_one_label_that_changed(world):
    tool, _ = world
    fields = {f["key"]: f for s in tool.manifest()["settings"]["sections"] for f in s["fields"]}
    assert fields["kms_everywhere"]["label"] == "Own encryption key for every bucket"
