"""S3's level View (src/tidewater_s3/connect/level.py, view_only.py): its role is a strict part of Manage's and only reads, its stack
has no key unless it had one, the connection remembers it, and the service refuses and hides everything that changes something.

Offline: made-up data and the stand-ins of the setup page's tests. Nothing here was run in AWS."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest
from test_connect import ADDRESS, CERT, KEY, REGION, VALUE_TEXT, Stack
from test_sample_pages import crawl, service
from test_setup_page import ASKED, good, pc  # noqa: F401 (pc is the fixture)

from tidewater_s3 import connect as C
from tidewater_s3 import identity as ID
from tidewater_s3 import view_only as VIEW
from tidewater_s3.connect import level as L
from tidewater_s3.connect import part as PART
from tidewater_s3.connect import saved as SAVED
from tidewater_s3.connect import tpl as T
from tidewater_s3.settings import Settings

ROOT = Path(__file__).resolve().parents[1]

needs_openssl = pytest.mark.skipif(not ID.shutil.which("openssl"), reason="needs the openssl command")
# The setup file of the day View was made: Manage is that file, word for word. A change to Manage's role changes it on purpose, after the
# owner agreed to the permission; then the new value goes here. The last ones: three reads of every high-speed bucket's settings
# (ReadDirectoryBuckets), so that one Tidewater didn't make can be looked at too. Then two that only take away:
# the role may never open a session on a high-speed bucket (s3express:CreateSession), and it trusts this computer, not the whole account.
# Then one text and nothing else: "Open this link" where the Outputs said "Click this link", as on a phone nobody clicks.
TODAY = "7082280fbd4c673cdb0e3c7c5246005cb4ec201e366a28f92ec39b57bfdf6152"
VIEW_VALUE = VALUE_TEXT.replace("connect:2:", "connect:3:") + ":look"
WITH_KEY = VIEW_VALUE + "-key"
LOOK = {**ASKED, "level": "look"}


# ------------------------------------------------------------ the role

def pieces(level: str) -> set[tuple[str, str, str]]:
    """Every allowed (action, resource, limit) of a level."""
    def texts(resource):
        return [json.dumps(r) for r in (resource if isinstance(resource, list) else [resource])]
    return {(a, r, json.dumps(s.get("Condition"), sort_keys=True)) for s in T.role_rules(level)["Statement"] if s["Effect"] == "Allow"
            for a in s["Action"] for r in texts(s["Resource"])}


def test_manage_is_todays_file_word_for_word():
    assert hashlib.sha256(C.template().encode()).hexdigest() == TODAY
    assert T.document(level=L.FULL) == T.document() and T.makes() == T.MAKES


def test_views_role_is_a_strict_part_of_manages():
    assert pieces(L.LOOK) < pieces(L.FULL)
    look, full = (T.role_rules(level)["Statement"] for level in L.LEVELS)
    denied = [s for s in look if s["Effect"] == "Deny"]
    assert [s["Sid"] for s in denied] == ["NeverObjectsOrAcls", "NeverTableData"] and all(s in full for s in denied)
    assert L.READS == {a for a, _, _ in pieces(L.LOOK)}         # no name in the list that Manage does not have


def test_both_levels_read_every_high_speed_buckets_settings_and_change_only_tagged_ones():
    """A bucket Tidewater didn't make can be looked at, never changed. Exactly three reads, in this account, without the tag."""
    for level in L.LEVELS:
        role = {st.get("Sid"): st for st in T.role_rules(level)["Statement"]}
        st = role["ReadDirectoryBuckets"]
        assert st["Action"] == ["s3express:GetBucketPolicy", "s3express:GetEncryptionConfiguration", "s3express:GetLifecycleConfiguration"]
        assert st["Resource"] == "arn:aws:s3express:*:*:bucket/*--x-s3"
        assert st["Condition"] == {"StringEqualsIfExists": {"s3express:ResourceAccount": {"Fn::Sub": "${AWS::AccountId}"}}}
    kept = role["ManagedDirectoryBuckets"]      # Manage is the last
    assert kept["Action"] == ["s3express:PutBucketPolicy", "s3express:PutEncryptionConfiguration",
                              "s3express:PutLifecycleConfiguration", "s3express:DeleteBucket"]
    assert "aws:ResourceTag/ManagedBy" in kept["Condition"]["StringEquals"]


def test_nothing_in_view_changes_anything_or_opens_a_file():
    actions = {a for a, _, _ in pieces(L.LOOK)}
    assert all(re.match("(Get|List|Describe|Lookup)[A-Z]", a.split(":")[1]) or a == "iam:SimulatePrincipalPolicy" for a in actions)
    assert not any("*" in a for a in actions)
    assert not {"s3:GetObject", "s3:ListBucket", "s3:ListBucketVersions", "s3:ListBucketMultipartUploads", "iam:PassRole"} & actions
    assert {a for a in actions if a.startswith("kms:")} == {"kms:DescribeKey", "kms:GetKeyPolicy", "kms:ListGrants"}


# ------------------------------------------------------------ the stack and its value

def test_views_stack_has_the_same_names_trust_and_checks_and_no_key():
    values = C.parameters(REGION, ADDRESS, CERT, key=KEY)
    look, full = T.document(values, level=L.LOOK), T.document(values)
    assert set(full["Resources"]) - set(look["Resources"]) == {T.KEY, T.KEY_ALIAS} and look["Rules"] == full["Rules"]
    for name in (T.ANCHOR, T.PROFILE):
        assert look["Resources"][name] == full["Resources"][name]
    a, b = (d["Resources"][T.ROLE]["Properties"] for d in (look, full))
    assert {k for k in b if a[k] != b[k]} == {"Policies", "Description"}
    text = T.to_yaml(look, T.head(level=L.LOOK))
    assert "alias/" not in text and T.KEY not in text
    assert Stack(look, {}).output(T.CONNECTION) == VIEW_VALUE


def test_a_stack_that_has_the_key_keeps_it_and_its_alias_at_view():
    kept, full = T.document(level=L.LOOK, keep_key=True), T.document()
    for name in (T.KEY, T.KEY_ALIAS):
        assert kept["Resources"][name] == full["Resources"][name]
    assert T.KEY_ALIAS in "\n".join(T.head(level=L.LOOK, keep_key=True))


def test_the_value_says_the_level_and_older_ones_are_manage():
    for text, level, key in ((VIEW_VALUE, "look", False), (WITH_KEY, "look", True), (VALUE_TEXT, "full", True)):
        found = C.parse(text)
        assert (found.level, found.key, found.value) == (level, key, text)
    for bad in (VIEW_VALUE + "x", VALUE_TEXT + ":look", VIEW_VALUE.removesuffix(":look")):
        with pytest.raises(C.ConnectError, match="isn’t the value"):
            C.parse(bad)


@pytest.mark.parametrize("key", [False, True])
def test_the_part_for_the_one_stack_follows_the_level(key):
    part = PART.part(CERT, L.LOOK, key)
    names = ["S3Role", "S3ThisComputer", "S3ThisComputerProfile", *(["S3BucketKey", "S3BucketKeyAlias"] if key else [])]
    assert sorted(part["resources"]) == sorted(names) and [m.split(":")[0] for m in part["makes"]] == names
    assert json.dumps(part["value"]).endswith(':look-key"}' if key else ':look"}')


# ------------------------------------------------------------ the page and the connection

def test_the_page_sends_both_levels_within_the_contracts_limits(pc):  # noqa: F811
    doc = good(pc)
    assert [(v["value"], v["title"], v.get("suggested", False)) for v in doc["levels"]] == [("look", "View", False), ("full", "Manage", True)]
    for v in doc["levels"]:
        assert all(0 < len(v[k]) <= 400 for k in ("text", "allows", "lead")) and len(v.get("end", "")) <= 400
        assert 1 <= len(v["list"]) <= 12 and all(set(x) == {"name", "text"} and x["name"] for x in v["list"])
    assert len(doc["never"]) == 3 and 1 <= len(doc["aws"]) <= 6 and all(len(x) <= 400 for x in doc["aws"])


def at_view(pc, value=VIEW_VALUE):  # noqa: F811
    good(pc, "file", LOOK)
    assert good(pc, "save", {"value": value, "level": "look"}) == {"saved": True}


@needs_openssl
def test_a_view_connection_is_remembered_and_needs_no_key(pc):  # noqa: F811
    assert "BucketKey" not in good(pc, "file", LOOK)["text"]
    at_view(pc)
    assert good(pc)["level"] == "look" and C.connected(pc.settings()).level == "look"
    assert not pc.settings().kms_keys and "kms_keys" not in pc.etc.read_text()
    assert not any("key" in m["what"].lower() for m in good(pc)["does"]["made"])
    pc.restart()
    assert good(pc)["level"] == "look" and pc.steps.ready()
    assert SAVED.kept_stack(pc.settings()) == (C.parse(VIEW_VALUE).stack, False)
    assert pc.ask("POST", "/v1/setup/connect/disconnect", {})[0] == 200
    assert good(pc)["on"] is False and SAVED.left(pc.settings())[-1]["key"] == ""


@needs_openssl
def test_the_values_level_wins_over_the_pick(pc):  # noqa: F811
    good(pc, "file", ASKED)
    assert good(pc, "parse", {"value": VIEW_VALUE})["level"] == "look"
    good(pc, "save", {"value": VIEW_VALUE, "level": "full"})
    assert good(pc)["level"] == "look"


@needs_openssl
def test_down_to_view_and_back_is_the_same_stack_and_keeps_the_key(pc):  # noqa: F811
    good(pc, "file", ASKED)
    good(pc, "save", {"value": VALUE_TEXT, "level": "manage"})          # the earlier word
    assert good(pc)["level"] == "full"
    down = good(pc, "file", {**LOOK, "change": True})["text"]
    assert "  BucketKey:\n" in down and "  BucketKeyAlias:\n" in down and "RetainExceptOnCreate" in down
    assert "s3:CreateBucket" not in down and "stack named tidewater." in down
    good(pc, "save", {"value": WITH_KEY, "level": "look"})
    assert good(pc)["level"] == "look" and list(pc.settings().kms_keys) == [REGION]
    assert "  BucketKey:\n" in good(pc, "file", {**LOOK, "change": True})["text"]        # asked for again: still kept
    up = good(pc, "file", {**ASKED, "change": True})["text"]
    assert "s3:CreateBucket" in up and "  BucketKey:\n" in up
    good(pc, "save", {"value": VALUE_TEXT, "level": "full"})
    assert good(pc)["level"] == "full" and VIEW.on(pc.tool) is False


@needs_openssl
def test_from_view_without_a_key_up_makes_one_and_down_makes_none(pc):  # noqa: F811
    at_view(pc)
    assert "BucketKey" not in good(pc, "file", {**LOOK, "change": True})["text"]
    assert "  BucketKey:\n" in good(pc, "file", {**ASKED, "change": True})["text"]
    good(pc, "save", {"value": VALUE_TEXT, "level": "full"})
    assert list(pc.settings().kms_keys) == [REGION]


# ------------------------------------------------------------ the service at View

@needs_openssl
def test_the_server_refuses_every_change_with_one_sentence(pc):  # noqa: F811
    at_view(pc)
    asked = [("POST", "/v1/plan", {"type": "s3_bucket", "action": a}) for a in ("create", "change", "adopt", "fix", "delete", "tables")]
    asked += [("POST", "/v1/apply", {"plan": {}}), ("GET", "/v1/forms/s3_bucket", None), ("GET", "/v1/forms/tags", None),
              ("POST", "/v1/needs/differs:x/answer", {"choice": "repair"}), ("PUT", "/v1/something-new", {})]
    for method, path, body in asked:
        status, doc = pc.ask(method, path, body)
        assert (status, doc["error"], doc["message"]) == (403, VIEW.WORDS, VIEW.WORDS), path
    assert pc.ask("POST", "/v1/plan", {}, person=None)[0] == 401              # who is asking comes first
    manifest = pc.ask("GET", "/v1/plugin.json", person=None)[1]
    assert manifest["request_types"] == [] and [t["key"] for t in manifest["tasks"]] == ["who-can-open"]
    assert pc.ask("GET", "/v1/settings")[0] == 200


@needs_openssl
def test_at_manage_nothing_is_refused_or_hidden(pc):  # noqa: F811
    good(pc, "file", ASKED)
    good(pc, "save", {"value": VALUE_TEXT, "level": "full"})
    assert pc.ask("GET", "/v1/plugin.json", person=None)[1]["request_types"]
    status, doc = pc.ask("POST", "/v1/plan", {"type": "s3_bucket", "action": "fix", "bucket": ""})
    assert doc.get("message") != VIEW.WORDS


def test_no_page_has_a_button_or_form_that_changes_something(tmp_path, monkeypatch):
    monkeypatch.setattr(VIEW, "on", lambda tool: True)
    _, call = service(Settings(), tmp_path)
    seen = crawl(call)[0]
    pages = {p: doc for p, (status, doc) in seen.items() if p.startswith(("/v1/pages/", "/v1/needs", "/v1/plugin.json"))}
    assert len(pages) > 100 and all(seen[p][0] == 200 for p in pages)

    def changing(v):
        if isinstance(v, dict):
            if VIEW._changes(v):
                yield v
            for x in v.values():
                yield from changing(x)
        elif isinstance(v, list):
            for x in v:
                yield from changing(x)
    assert {p: found for p, doc in pages.items() if (found := list(changing(doc)))} == {}
    assert "/v1/forms/" not in json.dumps(pages)
    who = [d for p, d in pages.items() if p.endswith("/who")]
    assert who and all(d["access"]["add"] is None and all(r["remove"] is None and "levels" not in r for r in d["access"]["rows"]) for d in who)


def test_the_words_view_changes_are_still_the_pages_words():
    source = "".join(p.read_text() for p in (ROOT / "src" / "tidewater_s3").glob("*.py") if p.name != "view_only.py")
    assert all(f'"{words}"' in source for words in VIEW.EMPTY) and "Tap to see the repair plan." in source


def test_a_question_can_only_be_hidden(tmp_path, monkeypatch):
    monkeypatch.setattr(VIEW, "on", lambda tool: True)
    _, call = service(Settings(), tmp_path)
    items = call("GET", "/v1/needs")[1]["items"]
    assert items
    for n in items:
        assert {c["key"] for c in n["choices"]} <= {"wait", "later"} and len(n["choices"]) == 2 and "action" not in n
        assert call("POST", f"/v1/needs/{n['id']}/answer", {"choice": "repair"})[0] == 403
        status, doc = call("POST", f"/v1/needs/{n['id']}/answer", {"choice": n["choices"][0]["key"]})
        assert (status, doc["status"]) == (200, "snoozed")
    assert call("GET", "/v1/needs")[1]["items"] == []

