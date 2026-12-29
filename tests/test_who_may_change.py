"""S3 is only for the console's admins: its signed note says so. Everybody else is refused, also the viewer and editor an older
console sends, but for User self-service. Every request goes through the service's door with a note signed here."""

from __future__ import annotations

import dataclasses
import inspect
import json
import re
from datetime import datetime, timezone

import pytest
from signed_note import LEFT_OUT, signed
from tidewater_toolkit import serve
from tidewater_toolkit.serve import Person
from tidewater_toolkit.testing import SECRET

from tidewater_s3 import web
from tidewater_s3.connect import routes as ROUTES
from tidewater_s3.file_buttons import DOWNLOAD, FINISH, PART, START, STOP
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings
from tidewater_s3.web import (ACTIONS, MY_ACCESS, SELF_SERVICE, ADMINS_ONLY, UNKNOWN_ROLE, BucketsTool, S3Service, SignedPerson,
                              admins_only, is_admin, openapi_doc)

NOW = datetime(2026, 12, 15, 12, tzinfo=timezone.utc)
AT = int(NOW.timestamp())
OURS = "s3"
WRITES = ("POST", "PUT", "PATCH", "DELETE", "OPTIONS", "MADE-UP")


def note(**changed):
    """An admin's note, with these fields changed or left out."""
    return signed({"sub": "sam-rivera", "name": "Sam", "roles": ["admin"], "team": True, "aud": OURS, "iat": AT,
                   "exp": AT + 120, **changed})


ADMIN = note()
VIEWER, EDITOR = note(roles=["viewer"], team=False), note(roles=["editor"], team=False)       # as an older console sends them
# Not an admin, by the console's contract: when in doubt, refuse.
REFUSED = {
    "an older console's viewer": VIEWER, "an older console's editor": EDITOR,
    "no role": note(roles=[], team=False), "no roles field": note(roles=LEFT_OUT), "nothing as roles": note(roles=None),
    "another word": note(roles=["owner"], team=False), "an older console's admin": note(roles=["edw_admin"], team=True),
    "an older console's reader": note(roles=["reader"]), "a capital": note(roles=["Admin"], team=True),
    "two roles": note(roles=["viewer", "editor"]), "a role twice": note(roles=["editor", "editor"]),
    "a known role and another": note(roles=["admin", "edw_admin"], team=True), "a role as text": note(roles="editor"),
    "a list in the list": note(roles=[["editor"]]), "an object": note(roles={"editor": True}),
    "no team, viewer": note(roles=["viewer"], team=LEFT_OUT), "admin twice": note(roles=["admin", "admin"]),
    "no team, admin": note(roles=["admin"], team=LEFT_OUT), "admin without team": note(roles=["admin"], team=False),
    "viewer with team": note(roles=["viewer"]), "editor with team": note(roles=["editor"]),
    "team as text": note(roles=["admin"], team="true"), "team as a number": note(roles=["admin"], team=1),
    "no team value": note(team=None),
}


@pytest.fixture
def svc(tmp_path):
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path / "state")
    tool = BucketsTool(sm.settings, sm.aws, sm.state, clock=lambda: NOW.timestamp())
    yield S3Service(tool, SECRET, tool_id=OURS, openapi_doc=openapi_doc(),
                    clock=lambda: NOW.timestamp())
    sm.close()


def ask(svc, who, method, path, doc=None):
    return svc.handle(method, path, who, b"" if doc is None else json.dumps(doc).encode())


def bucket(svc):
    return svc.tool.state.last_check()["result"]["buckets"][0]["bucket"]


# ------------------------------------------------------------ the routes, taken from the code

def addresses():
    """Every address under /v1/ the service knows: its OpenAPI document, and each one written in the door's own code and in
    the toolkit's (also one nobody described), less the three open ones."""
    found = set(openapi_doc()["paths"]) | set(ROUTES.PATHS)
    code = inspect.getsource(web.S3Service) + inspect.getsource(serve.Service)
    found |= set(re.findall(r'"(/v1/[a-z][a-z0-9/_-]*)"', code)) | {f"/v1/{h}" for h in re.findall(r'head == "([a-z-]+)"', code)}
    found |= {v for m in (web, serve) for v in vars(m).values() if isinstance(v, str) and re.fullmatch(r"/v1/[a-z/-]+", v)}
    found |= set(getattr(serve, "FILE_CALLS", ()))
    return sorted({re.sub(r"{\w+}", "x", p).rstrip("/") for p in found} - set(serve.OPEN_PATHS))


def changing():
    """Every address with every method that is not a read, and the forms, which are only for a change. Not the two a
    role does not decide: User self-service is everybody's own list, and a download is a read sent as POST."""
    return [(m, p) for p in addresses() for m in WRITES if p not in (MY_ACCESS, SELF_SERVICE) and (m, p) != ("POST", DOWNLOAD)] + [
        ("GET", p) for p in addresses() if p.startswith(("/v1/forms", "/v1/setup", "/v1/group"))]


def test_the_walk_knows_the_routes():
    assert {("POST", "/v1/plan"), ("POST", "/v1/apply"), ("PUT", "/v1/settings"), ("POST", "/v1/needs/x/answer"),
            ("GET", "/v1/forms/x"), ("GET", "/v1/groups"), ("GET", "/v1/group-people"), ("POST", "/v1/setup/connect/disconnect")} <= set(changing())
    assert len(addresses()) > 25


@pytest.fixture
def nothing_reached(svc, monkeypatch):
    svc.tool.setup = object()       # as on a packaged install: the setup routes are there
    for name in ("plan", "apply", "answer", "save_settings", "form", "every_group", "group_people"):
        monkeypatch.setattr(svc.tool, name, lambda *a, name=name, **k: pytest.fail(f"{name} was reached"))


def test_an_admin_is_refused_nothing_for_a_role(svc):
    for method, path in changing():
        status, doc = ask(svc, ADMIN, method, path, None if method == "GET" else {})
        assert status != 403, (method, path, doc)


@pytest.mark.parametrize("who", REFUSED)
def test_no_known_role_gets_nothing_not_even_a_read(svc, nothing_reached, who):
    reads = [("GET", p) for p in addresses() if p not in (MY_ACCESS, SELF_SERVICE)] + [("GET", f"/v1/pages/buckets/{bucket(svc)}/files")]
    want = ADMINS_ONLY if who in ("no role", "no roles field", "nothing as roles") else UNKNOWN_ROLE
    for method, path in reads + changing():
        status, doc = ask(svc, REFUSED[who], method, path, None if method == "GET" else {})
        assert status in (401, 403) and (status == 401 or doc["message"] == want), (method, path, doc)
    for method, path in (("GET", "/v1/status"), ("DELETE", "/v1/pages/buckets"), ("PATCH", "/v1/a-new-route"), ("POST", "/v1/a-new/route"),
                         ("GET", "/v1/%66orms/s3_bucket"), ("GET", "/v1/group%2Dpeople"), ("GET", "/v1/%67roups"), ("PUT", "/v1/%73ettings"),
                         ("GET", "/v1/%73etup/page"), ("POST", "/v1/plan/"), ("POST", "/v1//plan")):
        assert ask(svc, REFUSED[who], method, path)[0] in (401, 403), (method, path)
    for action in ACTIONS:
        assert ask(svc, REFUSED[who], "POST", "/v1/plan", {"type": "s3_bucket", "action": action, "bucket": "b"})[0] in (401, 403)
    assert ask(svc, {}, "GET", "/v1/health")[0] == ask(svc, {}, "GET", "/v1/plugin.json")[0] == 200


@pytest.mark.parametrize("aud", ["", "ec2", None, LEFT_OUT])
def test_a_note_for_another_tool_or_for_none_is_refused(svc, aud):
    assert ask(svc, note(roles=["admin"], team=True, aud=aud), "GET", "/v1/status")[0] == 401


# ------------------------------------------------------------ what an admin gets

def test_an_admin_plans_and_applies(svc):
    who = ADMIN
    assert ask(svc, who, "GET", "/v1/forms/s3_bucket")[0] == 200
    status, doc = ask(svc, who, "POST", "/v1/plan", {"type": "s3_bucket", "action": "limit", "bucket": bucket(svc),
                                                     "fields": {"limit_gb": "7"}})
    assert status == 200, doc
    status, done = ask(svc, who, "POST", "/v1/apply", {"plan": doc["plan"]})
    assert status == 200 and done["status"] == "done", done


def test_an_admin_saves_the_settings_and_answers_for_them(svc):
    save = {"section": "check", "values": {"stale_check_hours": 30}}
    assert ask(svc, EDITOR, "PUT", "/v1/settings", save)[0] == 403 and svc.tool.s.stale_check_hours != 30
    assert ask(svc, ADMIN, "PUT", "/v1/settings", save)[0] == 200 and svc.tool.s.stale_check_hours == 30
    for item in ("setting:default_region", "setting%3Adefault_region"):
        assert ask(svc, ADMIN, "POST", f"/v1/needs/{item}/answer", {"choice": "yes"})[0] == 404      # none waits


def test_a_setting_that_waits_shows_in_needs_you(svc, monkeypatch):
    waits = {"id": "setting:x", "title": "Use the new x?", "body": "", "choices": []}
    monkeypatch.setattr(web.CS, "need_docs", lambda *a: [waits])
    ids = {r: [i["id"] for i in svc.tool.needs(SignedPerson("u", "U", (r,), r), "u")] for r in ("admin", "")}
    assert "setting:x" in ids["admin"] and ids[""] == []


def buttons(doc):
    if isinstance(doc, dict):
        own = [doc["label"]] if "label" in doc and (isinstance(doc.get("plan"), dict) or isinstance(doc.get("form"), str)) else []
        return own + [b for v in doc.values() for b in buttons(v)]
    return [b for v in doc for b in buttons(v)] if isinstance(doc, list) else []


def counts(svc, who):
    """Every number of what needs this person: the header of each tab and Home's card; and what the pages list."""
    svc.tool.s = dataclasses.replace(svc.tool.s, org_accounts=svc.tool.s.org_accounts or {"analytics": "111122223333"})
    pages = {p: ask(svc, who, "GET", f"/v1/pages/{p}")[1] for p in ("overview", "buckets", "accounts", "regions", "tables")}
    looks = [c for c in pages["overview"]["checks"] if c["tone"] in ("attention", "broken")]
    return ({**{p: doc["head"]["needs"] for p, doc in pages.items()}, "home": pages["overview"]["asks"]["count"]},
            len(ask(svc, who, "GET", "/v1/needs")[1]["items"]), len(looks), pages["overview"]["asks"]["line"])


def test_an_admin_sees_one_number_what_waits_for_them(svc):
    shown, items, looks, line = counts(svc, ADMIN)
    assert set(shown.values()) == {items} and 0 < items != looks and line == f"{items} questions about your buckets."


def test_one_number_also_when_nothing_waits(svc):
    for item in ask(svc, ADMIN, "GET", "/v1/needs")[1]["items"]:
        ask(svc, ADMIN, "POST", f"/v1/needs/{item['id']}/answer", {"snooze_until": "2099-01-01T00:00:00Z"})
    shown, items, _, _ = counts(svc, ADMIN)
    assert set(shown.values()) == {items} == {0}


def test_no_console_person_works_as_before(svc):
    """--open on this machine, the command line and the timers have no console person."""
    svc.open = True
    assert not isinstance(svc.person({}), SignedPerson) and is_admin(svc.person({}))
    assert is_admin(None) and is_admin(Person("local"))
    assert ask(svc, {}, "GET", "/v1/forms/s3_bucket")[0] == 200
    assert buttons(ask(svc, {}, "GET", f"/v1/pages/buckets/{bucket(svc)}")[1])
    svc.open = False
    assert svc.person(ADMIN).role == "admin" and ask(svc, {}, "GET", "/v1/status")[0] == 401


def test_a_signed_person_without_a_known_role_may_do_nothing():
    for role in ("", "owner", "Admin", "viewer", "editor"):
        person = SignedPerson("u", "U", ("admin",), role)
        assert not is_admin(person)
        with pytest.raises(serve.HttpError) as refused:
            admins_only(person)
        assert (refused.value.status, refused.value.message) == (403, ADMINS_ONLY)


# ------------------------------------------------------------ the buttons of the Files card, the catalog's list, User self-service

UPLOADS = [("POST", START), ("PUT", PART), ("POST", FINISH), ("POST", STOP)]


SELF = {"username": "sam.rivera", "groups": [], "groups_complete": True, "user_self_service_on": True}
USER = note(roles=[], team=False, **SELF)           # in Tidewater users only: no role for this tool, and User self-service is on
FILES_PAGE = "/v1/pages/buckets/{}/files"


@pytest.mark.usefixtures("end_user_services")
def test_admins_and_users_may_use_all_five_files_calls_as_aws_decides(svc, monkeypatch):
    reached = []

    def past_the_door(tool, method, path, query, body, read):
        reached.append(path)
        raise serve.NotFound("past the door")
    monkeypatch.setattr(web.BUTTONS, "answer", past_the_door)
    calls = [("POST", DOWNLOAD), *UPLOADS]
    assert {a for a in addresses() if a.startswith(web.BUTTONS.BASE + "/")} == {p for _, p in calls}
    for method, path in calls:
        assert [ask(svc, who, method, path, {})[0] for who in (ADMIN, USER)] == [404] * 2
        assert reached == [path] * 2
        reached.clear()
        for who in (*REFUSED.values(), {}):
            assert ask(svc, who, method, path, {})[0] in (401, 403) and not reached


@pytest.mark.usefixtures("end_user_services")
def test_someone_without_a_role_reaches_the_files_and_nothing_else(svc):
    b, draws = bucket(svc), {web.BUTTONS.DRAWS_HEADER: "files"}
    doc = ask(svc, USER | draws, "GET", FILES_PAGE.format(b))
    assert doc[0] == 200 and doc[1]["kind"] == "files"
    assert ask(svc, USER | draws, "GET", SELF_SERVICE)[0] == 200
    others = [("GET", a.replace("{", "").replace("}", "")) for a in openapi_doc()["paths"] if a not in serve.OPEN_PATHS] + changing()
    others += [("GET", f"/v1/pages/buckets/{b}{x}") for x in ("", "/who", "/access", "/storage", "/files/x", "/growth")]
    others += [("GET", f"/v1/pages/{x}") for x in ("overview", "buckets", "accounts", "clean-up", "check")]
    others += [("POST", FILES_PAGE.format(b)), ("GET", f"/v1/pages/buckets/{b}/%66iles"), ("GET", f"/v1//pages/buckets/{b}/files"),
               ("GET", FILES_PAGE.format(b) + "?account=other"), ("POST", "/v1/files/%64ownload"), ("POST", "/v1/files/delete")]
    for method, path in others:
        if path in (MY_ACCESS, SELF_SERVICE, *web.BUTTONS.PATHS) or path == FILES_PAGE.format("bucket"):
            continue
        status, said = ask(svc, USER | draws, method, path, None if method == "GET" else {})
        assert (status, said["message"]) == (403, ADMINS_ONLY), (method, path)
    assert ask(svc, USER, "GET", FILES_PAGE.format(b))[0] == 403          # a console that does not draw the page gets no other one


@pytest.mark.usefixtures("end_user_services")
@pytest.mark.parametrize("changed", [{"user_self_service_on": False}, {"user_self_service_on": LEFT_OUT}, {"user_self_service_on": "yes"},
                                     {"username": None}, {"username": LEFT_OUT}, {"groups": LEFT_OUT}, {"roles": LEFT_OUT}, {"roles": ["owner"]}])
def test_without_all_that_the_console_signs_no_role_opens_no_files(svc, changed):
    who = note(**{"roles": [], "team": False, **SELF, **changed}) | {web.BUTTONS.DRAWS_HEADER: "files"}
    assert ask(svc, who, "GET", FILES_PAGE.format(bucket(svc)))[0] == 403
    assert ask(svc, who, "POST", DOWNLOAD, {"bucket": bucket(svc), "key": "README.txt"})[0] == 403


def test_only_an_admin_reads_the_list_for_the_catalog(svc):
    assert [ask(svc, who, "GET", "/v1/catalog")[0] for who in (VIEWER, EDITOR, ADMIN)] == [403, 403, 200]


@pytest.mark.usefixtures("end_user_services")
def test_user_self_service_is_the_one_thing_that_no_role_closes(svc):
    """These notes say nothing of the person in AWS, so each is refused for that, never for its role (the list itself is in
    test_user_self_service.py)."""
    said = {ask(svc, h, "GET", p)[1]["message"] for h in (*REFUSED.values(), ADMIN) for p in (MY_ACCESS, SELF_SERVICE)}
    assert said <= {"the console did not say who this person is in AWS; a newer console may be needed", "the person header is malformed"}


# ------------------------------------------------------------ who is in a group

def test_an_admin_reads_who_is_in_a_group(svc):
    status, doc = ask(svc, ADMIN, "GET", "/v1/group-people?group=Data%20engineers")
    assert status == 200 and doc["group"] == "Data engineers" and doc["complete"] is True
    assert len(doc["people"]) == 3 and all(p["name"] and p["user_name"] for p in doc["people"])
    assert ask(svc, ADMIN, "GET", "/v1/group-people?group=g-data-engineers") == (200, doc)


def test_a_group_that_is_not_there_and_no_group(svc):
    status, doc = ask(svc, ADMIN, "GET", "/v1/group-people?group=data%20engineers")       # the exact name only
    assert (status, doc["message"]) == (404, "Identity Center has no group with that name")
    for path in ("/v1/group-people", "/v1/group-people?group=", "/v1/group-people?group=%20"):
        assert ask(svc, ADMIN, "GET", path)[0] == 400
    assert ask(svc, ADMIN, "POST", "/v1/group-people?group=x", {})[0] == 405


@pytest.mark.parametrize("call", ["list_groups", "list_users", "list_group_memberships"])
def test_aws_refusing_the_group_read_is_said_plainly(svc, monkeypatch, call):
    class Denied(Exception):
        response = {"Error": {"Code": "AccessDeniedException", "Message": "User: arn:aws:sts::111122223333:x is not authorized"}}

    real = svc.tool.aws.client

    def client(service, region=None):
        found = real(service, region)
        if service != "identitystore":
            return found

        class Refusing:
            def get_paginator(self, name):
                if name == call:
                    raise Denied("no")
                return found.get_paginator(name)
        return Refusing()

    monkeypatch.setattr(svc.tool.aws, "client", client)
    status, doc = ask(svc, ADMIN, "GET", "/v1/group-people?group=Data%20engineers")
    assert status == 502 and "people" not in doc
    assert doc["message"].startswith("Could not read who is in this group. ") and "permission" in doc["message"], doc
    assert "111122223333" not in json.dumps(doc)


# ------------------------------------------------------------ every group, for the console's People page

class Refused(Exception):
    response = {"Error": {"Code": "AccessDeniedException", "Message": "User: arn:aws:sts::111122223333:x is not authorized"}}


def directory(svc, monkeypatch, pages, stores=("d-1234567890",)):
    """An Identity Center with these pages of groups; the calls made to it. A page that is an exception is raised."""
    calls = []

    class Client:
        def get_paginator(self, name):
            class Pages:
                def paginate(self, **kw):
                    calls.append(name)
                    if name == "list_instances":
                        yield {"Instances": [{"IdentityStoreId": s} for s in stores]}
                        return
                    assert name == "list_groups" and kw == {"IdentityStoreId": stores[0]}
                    for page in pages:
                        if isinstance(page, Exception):
                            raise page
                        calls.append("page")
                        yield {"Groups": [{"GroupId": i, "DisplayName": n} for i, n in page]}
            return Pages()

    real = svc.tool.aws.client
    monkeypatch.setattr(svc.tool.aws, "client", lambda service, region=None: Client() if service in (
        "identitystore", "sso-admin") else real(service, region))
    return calls


def test_an_admin_lists_every_group_and_asks_for_one_by_its_id(svc):
    status, doc = ask(svc, ADMIN, "GET", "/v1/groups")
    assert status == 200 and set(doc) == {"groups", "complete"} and doc["complete"] is True
    assert {"id": "g-data-engineers", "name": "Data engineers"} in doc["groups"]
    for g in doc["groups"]:
        assert set(g) == {"id", "name"}
        assert ask(svc, ADMIN, "GET", f"/v1/group-people?group={g['id']}")[1]["group"] == g["name"]


@pytest.mark.parametrize("who", ["an older console's editor", "no role"])
def test_nobody_else_gets_groups_and_aws_is_not_asked(svc, monkeypatch, who):
    calls = directory(svc, monkeypatch, [[("g-1", "Finance")]])
    status, doc = ask(svc, REFUSED[who], "GET", "/v1/groups")
    assert (status, calls) == (403, []) and "groups" not in doc


def test_groups_on_every_page_are_listed_by_name_and_nobody_is_read(svc, monkeypatch):
    calls = directory(svc, monkeypatch, [[("g-3", "Sales"), ("g-2", "finance")], [], [("g-1", "Finance"), ("g-4", "<b>")]])
    status, doc = ask(svc, ADMIN, "GET", "/v1/groups")
    assert status == 200 and doc["complete"] is True
    assert [g["id"] for g in doc["groups"]] == ["g-1", "g-2", "g-4", "g-3"]      # two of one name both stay
    assert {"id": "g-4", "name": "g-4"} in doc["groups"]                         # no name to show: its ID
    assert set(calls) <= {"list_instances", "list_groups", "page"}
    assert ask(svc, ADMIN, "GET", "/v1/groups") == (200, doc) and calls.count("list_groups") == 2      # live, not kept


@pytest.mark.parametrize("pages, complete, read", [([["a", "b"], ["c"]], True, 2), ([["a", "b"], ["c", "d"], ["e"]], False, 2)])
def test_more_groups_than_are_read_says_not_complete(svc, monkeypatch, pages, complete, read):
    monkeypatch.setattr(web.DIRECTORY, "MAX_ENTRIES", 3)
    calls = directory(svc, monkeypatch, [[(f"g-{n}", n) for n in page] for page in pages])
    status, doc = ask(svc, ADMIN, "GET", "/v1/groups")
    assert (status, len(doc["groups"]), doc["complete"], calls.count("page")) == (200, 3, complete, read)


@pytest.mark.parametrize("pages", [[Refused("no")], [[("g-1", "Finance")], Refused("no")]], ids=["at once", "on page two"])
def test_aws_refusing_the_groups_is_said_plainly_with_no_part_of_the_list(svc, monkeypatch, pages):
    directory(svc, monkeypatch, pages)
    status, doc = ask(svc, ADMIN, "GET", "/v1/groups")
    assert status == 502 and "groups" not in doc
    assert doc["message"].startswith("Could not read the groups in Identity Center. ") and "permission" in doc["message"], doc
    assert "111122223333" not in json.dumps(doc)


def test_no_identity_center_and_a_wrong_method(svc, monkeypatch):
    assert ask(svc, ADMIN, "POST", "/v1/groups", {})[0] == 405
    directory(svc, monkeypatch, [], stores=())
    status, doc = ask(svc, ADMIN, "GET", "/v1/groups")
    assert status == 404 and doc["message"].startswith("no Identity Center in this account and region"), doc
    assert ask(svc, ADMIN, "GET", "/v1/group-people?group=x") == (404, doc)      # the same words


# ------------------------------------------------------------ addresses: names only for an admin, and one spelling of each

def group_fields(sections):
    return [f["key"] for s in sections if s["key"] == "groups" for f in s["fields"] if f["key"].startswith("group_role_")]


def test_the_manifest_names_groups_and_roles_to_an_admin_only(svc, monkeypatch):
    svc.tool.s = dataclasses.replace(svc.tool.s, owner_directory="identity-center", group_grants=True)
    full = ask(svc, ADMIN, "GET", "/v1/plugin.json")[1]
    assert group_fields(full["settings"]["sections"])
    assert ask(svc, ADMIN, "GET", "/v1/settings")[1]["sections"] == full["settings"]["sections"]       # where a console takes them from
    monkeypatch.setattr(svc.tool, "_sign_in_roles", lambda: pytest.fail("the roles were read for somebody unknown"))
    for who in ({}, VIEWER, note(aud="ec2")):
        status, doc = ask(svc, who, "GET", "/v1/plugin.json")
        assert status == 200 and not group_fields(doc["settings"]["sections"])
        assert "Data engineers" not in json.dumps(doc) and "AWSReservedSSO" not in json.dumps(doc)
        assert [s["key"] for s in doc["settings"]["sections"]] == [s["key"] for s in full["settings"]["sections"]]


@pytest.mark.parametrize("path", ["/v1/pages/buckets/%63rm-prod/files", "/v1/%70ages/buckets", "/v1/%70ages/buckets%2Fcrm-prod%2Ffiles",
                                  "/v1/pages/buckets/crm%2dprod", "/v1/%5Aebra", "/v1/%50ages/overview", "/v1/user%2Dself-service"])
def test_an_address_with_an_encoded_letter_is_refused(svc, path):
    assert ask(svc, ADMIN, "GET", path) == (400, {"status": "error", "message": "the address is not valid; open the page from the console again"})
    assert ask(svc, {}, "GET", path)[0] == 401


def test_what_a_right_address_encodes_still_goes_through():
    from urllib.parse import quote
    for text in ("a b", "a/b", "a:b", "é", "a%b", "a@b", "a+b", "[x]", "a|b"):
        assert not web.ENCODED_PLAIN.search(quote(text, safe="")), text
    for char in "azAZ09-._~":
        assert web.ENCODED_PLAIN.search(f"%{ord(char):02x}") and web.ENCODED_PLAIN.search(f"%{ord(char):02X}"), char


@pytest.mark.usefixtures("end_user_services")
@pytest.mark.parametrize("aud", ["", "ec2", None, LEFT_OUT])
def test_end_user_services_take_no_note_for_another_tool_or_for_none(svc, aud):
    aws = {"username": "sam", "groups": [], "groups_complete": True}
    for path in (SELF_SERVICE, MY_ACCESS):
        assert ask(svc, note(roles=[], team=False, aud=aud, **aws), "GET", path)[0] == 401
        assert ask(svc, note(roles=[], team=False, **aws), "GET", path)[0] == 200
