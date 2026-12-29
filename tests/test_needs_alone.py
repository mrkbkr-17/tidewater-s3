"""What S3 tells the console while no page is open, its kinds, and that the console's own header opens nothing else. Made-up data;
no call to AWS."""

from __future__ import annotations

import copy
import json
from datetime import datetime, timezone

import pytest
from test_exposure import good
from test_who_may_change import ADMIN, AT, OURS, SECRET, VIEWER, addresses, ask, svc  # noqa: F401
from tidewater_toolkit import serve
from tidewater_toolkit.serve import PERSON_HEADER, LOCAL_PERSON, check_manifest
from tidewater_toolkit.testing import alone_header

from tidewater_s3 import console_settings as CS
from tidewater_s3 import exposure as EXPOSURE
from tidewater_s3 import key_health as KEYS
from tidewater_s3 import grants as GRANTS
from tidewater_s3 import need_kinds as KINDS
from tidewater_s3 import replication_health as COPIES
from tidewater_s3.web import SignedPerson, _cut_need

ALONE = alone_header(SECRET, OURS, now=AT)
METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "MADE-UP", "get")


class NoAws:
    """Any use of AWS fails the test; what the tool knows of a lost sign-in without asking is there."""

    lost = None

    def connection_lost(self):
        return self.lost

    def connection_back(self):
        return None

    def __getattr__(self, name):
        raise AssertionError(f"AWS was used: {name}")


def items(svc):  # noqa: F811
    status, doc = ask(svc, ALONE, "GET", "/v1/needs")
    assert status == 200, doc
    return doc["items"]


def signed(**claims):
    said = {"sub": "console", "aud": OURS, "iat": AT, "exp": AT + 60, **claims}
    return {PERSON_HEADER: serve._sign(SECRET, serve.ALONE_FORM, said)}


def test_it_gets_an_admins_items_from_the_last_check_and_asks_aws_nothing(svc):  # noqa: F811
    svc.tool.aws = NoAws()
    status, doc = ask(svc, ALONE, "GET", "/v1/needs")
    admins = svc.tool.needs(SignedPerson("u", "U", ("admin",), "admin"), "u")
    assert status == 200 and admins and doc["asked_aws"] is False and doc["read_at"] == svc.tool.state.last_check()["at"]
    assert doc["items"] == [{"id": KINDS.alone_id(n), "kind": n["kind"], "title": n["title"], "why": n["why"]} for n in admins]
    svc.tool.answer(admins[0]["id"], {"snooze_until": "2099-01-01T00:00:00Z"}, LOCAL_PERSON)
    assert len(items(svc)) == len(admins) - 1


def test_the_manifest_names_the_kinds_and_says_aws_is_not_asked(svc):  # noqa: F811
    said = svc.tool.manifest()
    assert check_manifest(said) == [] and said["needs_you"]["asks_aws"] is False and len(said["needs_you"]["kinds"]) == 10
    # The console suggests this one by its key, and shows the approved page's words.
    assert said["needs_you"]["kinds"][0] == {"key": "backup-failed", "name": "A backup failed", "one": "failed backup", "many": "failed backups"}


def test_every_item_has_a_kind_of_the_list_and_every_kind_an_item(svc, monkeypatch):  # noqa: F811
    """One of each, put in what the tool keeps."""
    tool = svc.tool
    last = tool.state.last_check()
    plain = copy.deepcopy(next(b for b in last["result"]["buckets"] if b["status"] == "differs"))
    facts = {**plain["exposure"], "public_policy": False, "public_off": []}
    diff = {"setting": "tags", "expected": "a", "found": "b"}

    def bucket(name, setting="tags", **more):
        return {**plain, "bucket": name, "differences": [{**diff, "setting": setting}], "exposure": {**facts, **more}}
    last["result"]["buckets"] = [
        bucket("changed"), bucket("open", public_policy=True, public_off=["RestrictPublicBuckets"]), bucket("key", KEYS.SETTING),
        bucket("old", GRANTS.OLD_KEY), bucket("uncopied", COPIES.SETTING),
        {**plain, "bucket": "marked", "status": "ok", "differences": [], "scan": {"scans": 84, "threats": 1}}]
    aws = NoAws()
    aws.lost = {"at": datetime.fromtimestamp(AT, timezone.utc), "words": "AWS refused the sign-in."}
    tool.aws = aws
    monkeypatch.setattr(tool.state, "last_check", lambda: last)
    monkeypatch.setattr(tool, "_cut_items", lambda: {"cut:x": {"bucket": "b", "action": "change", "started": last["at"], "calls": []}})
    monkeypatch.setattr(tool, "_size_items", lambda: {"size:b": {"bucket": "b", "gb": 2.0, "limit_gb": 1, "limit": 1, "source": "tag", "at": last["at"]}})
    monkeypatch.setattr("tidewater_s3.limits.line", lambda a: "2 GB of 1 GB")
    key = next(k for k, (_, f) in CS._all_fields(tool.s).items() if f.kind == "toggle")
    monkeypatch.setattr(CS, "_waiting", lambda state: {key: {"value": True}})
    found = {i["id"] if i["id"].startswith("differs:") else i["id"].partition(":")[0]: i["kind"] for i in items(svc)}
    assert found == {"aws-lost": KINDS.LOST, "setting": KINDS.SETTING, "cut": KINDS.CUT, "size": KINDS.SIZE, "differs:changed": KINDS.CHANGED,
                     "differs:open:open": KINDS.PUBLIC, "differs:key": KINDS.KEY, "differs:old": KINDS.OLD_ACCESS,
                     "differs:uncopied:backup": KINDS.BACKUP, "threat": KINDS.THREAT}
    assert set(found.values()) == {k["key"] for k in KINDS.KINDS}
    # What a row on Home shows. Only the lost sign-in and the key S3 cannot use do not work now.
    listed = ask(svc, ADMIN, "GET", "/v1/needs")[1]["items"]
    assert {i["kind"]: (i["button"], i["tone"]) for i in listed} == {
        KINDS.THREAT: ("See what to do", "broken"), KINDS.LOST: ("Check the sign-in again", "broken"), KINDS.SETTING: ("Answer yes or no", "attention"),
        KINDS.CUT: ("See what was made", "attention"), KINDS.SIZE: ("Change the size limit", "attention"),
        KINDS.CHANGED: ("See the repair plan", "attention"), KINDS.PUBLIC: ("See the repair plan", "attention"),
        KINDS.BACKUP: ("See what is wrong", "broken"), KINDS.KEY: ("See what is wrong", "broken"), KINDS.OLD_ACCESS: ("Remove the old permission", "attention")}
    assert all(len(i["button"]) <= 40 for i in listed)
    assert _cut_need("cut:x", {"action": "create", "calls": []})["button"] == "See the plan again"
    assert _cut_need("cut:x", {"calls": []})["kind"] == KINDS.CUT


@pytest.mark.parametrize("found, broken", [("disabled", True), ("not there (deleted?)", True), ("another AWS account's, disabled", True),
                                           ("another AWS account's", False)])
def test_a_key_is_broken_only_when_s3_cannot_use_it(found, broken):
    key = {"setting": KEYS.SETTING, "expected": KEYS.WANTED, "found": found}
    assert KEYS.broken({"differences": [key]}) is broken
    assert KEYS.broken({"differences": [{"setting": "tags", "expected": "a", "found": "b"}, key]}) is broken
    assert KEYS.broken({"differences": [{"setting": "tags", "expected": "a", "found": "b"}]}) is False


def test_a_bucket_told_as_changed_and_then_opened_is_told_again():
    changed, opened = ({"id": "differs:b", "kind": k} for k in (KINDS.CHANGED, KINDS.PUBLIC))
    assert KINDS.alone_id(changed) == "differs:b" and KINDS.alone_id(opened) == "differs:b:open"


ROLE_GONE = "The role S3 copies with is gone (r), so every copy fails"
NOT_COPIED = {"setting": COPIES.SETTING, "expected": COPIES.WANTED, "found": "1 cause that stops copies"}
BY_ALIAS = {"setting": COPIES.KEY_SETTING, "expected": COPIES.BY_ARN, "found": COPIES.BY_ALIAS}
TAGS = {"setting": "tags", "expected": "a", "found": "b"}
OPENED = {**good(), "public_policy": True, "public_off": ["RestrictPublicBuckets"]}


@pytest.mark.parametrize("diffs, exposure, kind, button", [
    ([NOT_COPIED], good(), KINDS.BACKUP, "See what is wrong"), ([NOT_COPIED, BY_ALIAS], good(), KINDS.BACKUP, "See what is wrong"),
    ([TAGS, NOT_COPIED], good(), KINDS.BACKUP, "See the repair plan"), ([NOT_COPIED], OPENED, KINDS.PUBLIC, "See the repair plan"),
    ([BY_ALIAS], good(), KINDS.CHANGED, "See the repair plan"), ([TAGS], good(), KINDS.CHANGED, "See the repair plan")])
def test_a_backup_failed_is_said_only_while_a_check_finds_what_stops_the_copies(svc, monkeypatch, diffs, exposure, kind, button):  # noqa: F811
    tool = svc.tool
    tool.aws = NoAws()
    last = copy.deepcopy(tool.state.last_check())
    words = "Its settings." + "".join(f" Replication: {s}" for s in (f"{ROLE_GONE}. Make it again.", "Its copies work now.") if NOT_COPIED in diffs)
    entry = {"bucket": "b", "region": "us-east-1", "status": "differs", "message": words, "differences": diffs, "exposure": exposure}
    last["result"]["buckets"] = [entry]
    monkeypatch.setattr(tool.state, "last_check", lambda: last)
    monkeypatch.setattr(tool, "_size_items", dict)
    item = ask(svc, ADMIN, "GET", "/v1/needs")[1]["items"][0]
    assert (item["kind"], item["button"]) == (kind, button)
    assert (item["tone"] == "broken") is (NOT_COPIED in diffs) is (ROLE_GONE in item["why"]) and "work now" not in item["why"]
    if button == "See what is wrong":       # no repair plan of the bucket would fix it, so none is offered
        assert [c["key"] for c in item["choices"]] == ["wait", "later"]
        assert ask(svc, ADMIN, "POST", "/v1/needs/differs:b/answer", {"choice": "repair"})[0] == 422
        assert ask(svc, ADMIN, "POST", "/v1/needs/differs:b/answer", {"choice": "wait"})[0] == 200 and items(svc) == []
    # The next check finds it well, or could not look: nothing is said.
    entry.update(status="ok", differences=[], message="As the recipe says. Its replication could not be looked at just now.")
    assert items(svc) == []


BLOCK, IGNORE = "RestrictPublicBuckets", "IgnorePublicAcls"


@pytest.mark.parametrize("more, is_open", [
    ({}, False), ({"public_off": [BLOCK, IGNORE]}, False), ({"public_policy": True}, False),
    ({"public_policy": True, "public_off": [IGNORE]}, False), ({"public_policy": True, "public_off": [BLOCK]}, True),
    ({"public_policy": True, "public_off": [BLOCK], "account_off": []}, False),
    ({"public_policy": True, "public_off": [BLOCK], "account_off": [BLOCK]}, True),
    ({"public_acl": True, "public_off": [BLOCK]}, False), ({"public_acl": True, "public_off": [IGNORE]}, True),
    ({"open_points": 1}, True), ({"other_accounts": 3, "public_off": [BLOCK, IGNORE]}, False)])
def test_open_to_everyone_is_said_only_when_no_block_stops_it(more, is_open):
    assert EXPOSURE.lets_anyone_in({**good(), **more}) is is_open


@pytest.mark.parametrize("damaged", [None, {}, [], "x", {"public_policy": True}])
def test_facts_that_are_not_there_say_nothing(damaged):
    assert EXPOSURE.lets_anyone_in(damaged) is False


# ------------------------------------------------------------ the header opens nothing else

@pytest.fixture
def nothing_reached(svc, monkeypatch):  # noqa: F811
    """Whatever the tool can do but the one answer fails the test. The setup routes are there, as on a packaged install."""
    svc.tool.setup, svc.tool.aws = object(), NoAws()
    for name in ("plan", "apply", "answer", "save_settings", "settings_doc", "form", "page", "status", "agents", "manifest", "catalog",
                 "unused", "tags_in_use", "user_self_service", "my_access", "every_group", "group_people"):
        monkeypatch.setattr(svc.tool, name, lambda *a, name=name, **k: pytest.fail(f"{name} was reached"))
    monkeypatch.setattr(type(svc), "_route", lambda *a: pytest.fail("a route was reached"))


def test_every_other_address_and_method_is_refused(svc, nothing_reached):  # noqa: F811
    known = [*addresses(), *serve.OPEN_PATHS]
    assert len(known) > 28 and "/v1/needs" in known
    others = ["/v1/needs/", "/v1//needs", "/v1/needs?user=pat", "/v1/needs?", "/v1/needs#x", "/v1/%6eeds", "/V1/needs", "/v1/pages/../needs",
              "/v1/needs/../apply", " /v1/needs", "/", "/v1/", "/elsewhere"]
    for target in [*known, *others]:
        for method in METHODS:
            if (method, target) != ("GET", "/v1/needs"):
                status, doc = ask(svc, ALONE, method, target, {"action": "delete", "bucket": "b"})
                assert (status, doc["message"]) == (403, serve.ALONE_ONLY), (method, target)
    assert ask(svc, ALONE, "GET", "/v1/needs")[0] == 200


@pytest.mark.parametrize("more", [{"roles": ["admin"], "team": True}, {"roles": ["admin"]}, {"roles": ["editor"], "team": False}, {"team": True},
                                  {"name": "Pat"}, {"sub": "pat"}, {"aud": "costs"}, {"exp": AT + 9999}, {"exp": AT - 60}])
def test_an_admins_role_put_in_opens_nothing_at_all(svc, nothing_reached, more):  # noqa: F811
    for target in (*addresses(), *serve.OPEN_PATHS):
        for method in ("GET", "POST", "PUT"):
            assert ask(svc, signed(**more), method, target, {})[0] == 401, (method, target)


def test_neither_header_can_be_turned_into_the_other(svc, nothing_reached):  # noqa: F811
    _, body, seal = ALONE[PERSON_HEADER].split(".")
    person = ADMIN[PERSON_HEADER].split(".")
    for value in (f"v1-needs.{person[1]}.{person[2]}", f"v1-needs.{body}.{person[2]}", f"v1-needs.{person[1]}.{seal}"):
        for target in ("/v1/needs", "/v1/apply", "/v1/settings"):
            assert ask(svc, {PERSON_HEADER: value}, "POST", target, {})[0] == 401, value


def test_as_a_persons_header_it_is_refused(svc):  # noqa: F811
    _, body, seal = ALONE[PERSON_HEADER].split(".")
    for method, target in (("GET", "/v1/needs"), ("GET", "/v1/status"), ("POST", "/v1/apply"), ("PUT", "/v1/settings")):
        assert ask(svc, {PERSON_HEADER: f"v1.{body}.{seal}"}, method, target, {})[0] == 401


def test_people_get_what_they_got_and_the_kind(svc):  # noqa: F811
    listed = ask(svc, ADMIN, "GET", "/v1/needs")[1]
    assert set(listed) == {"items"} and all(i["kind"] and ("choices" in i or "action" in i) for i in listed["items"])
    assert ask(svc, VIEWER, "GET", "/v1/needs")[0] == 403


# ------------------------------------------------------------ before a check, and with damaged files

def test_before_the_first_check(svc, monkeypatch):  # noqa: F811
    for kept in (None, {"at": "2026-12-15T02:30:00Z", "result": None, "error": "no sign-in"}):
        monkeypatch.setattr(svc.tool.state, "last_check", lambda kept=kept: kept)
        assert ask(svc, ALONE, "GET", "/v1/needs")[1]["read_at"] is None


def test_damaged_files_name_no_folder(svc):  # noqa: F811
    folder = svc.tool.state.folder
    for path in folder.glob("*.json"):
        path.write_text("{", encoding="utf-8")
    status, doc = ask(svc, ALONE, "GET", "/v1/needs")
    assert status in (200, 500) and str(folder) not in json.dumps(doc)


@pytest.mark.parametrize("diffs, status, repair", [
    ([NOT_COPIED], "Its replication needs a look", False), ([NOT_COPIED, BY_ALIAS], "Its replication needs a look", False),
    ([BY_ALIAS], "No longer matches your rules", False), ([TAGS, NOT_COPIED], "No longer matches your rules", True), ([TAGS], "No longer matches your rules", True)])
def test_the_buckets_tab_offers_a_repair_plan_only_where_it_has_steps(svc, monkeypatch, diffs, status, repair):  # noqa: F811
    tool = svc.tool
    last = copy.deepcopy(tool.state.last_check())
    last["result"]["buckets"] = [{"bucket": "b", "region": "us-east-1", "status": "differs", "message": "", "tags": {}, "differences": diffs,
                                  "exposure": good()}]
    monkeypatch.setattr(tool.state, "last_check", lambda: last)
    doc = ask(svc, ADMIN, "GET", "/v1/pages/buckets")[1]
    row, = doc["rows"]
    assert (row["status"], "action" in row, row["open"]) == (status, repair, "/v1/pages/buckets/b")
    assert status in next(f for f in doc["filters"] if f["key"] == "status")["values"]


@pytest.mark.parametrize("diffs, repair", [([NOT_COPIED], False), ([BY_ALIAS], False), ([TAGS, NOT_COPIED], True)])
def test_a_page_that_shows_the_last_check_offers_no_repair_plan_without_steps(svc, monkeypatch, diffs, repair):  # noqa: F811
    tool = svc.tool
    last = copy.deepcopy(tool.state.last_check())
    entry = next(b for b in last["result"]["buckets"] if b["status"] == "differs")
    entry["differences"] = diffs
    monkeypatch.setattr(tool.state, "last_check", lambda: last)

    def unread(*a, **kw):
        raise ConnectionError("no answer")
    monkeypatch.setattr("tidewater_s3.web.describe", unread)
    status, doc = ask(svc, ADMIN, "GET", f"/v1/pages/buckets/{entry['bucket']}")
    assert status == 200 and any("showing the last check" in str(f["value"]) for f in doc["facts"])
    assert ("repair" in {a["key"] for a in doc["actions"]}) is repair
