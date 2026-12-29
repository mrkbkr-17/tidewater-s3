"""Who on Give access as a search: the bucket's form and an access point's list
Identity Center's groups and people (when the Owner list is on), then IAM roles, then single IAM users; a refused
listing leaves the typed box; a pick is checked by the plan as a typed value is; nothing is kept on the disk.
Offline: the made-up account, and a stand-in IAM answer where the account's own will not do."""

from __future__ import annotations

from dataclasses import replace

import pytest

from kept_people import who as who_is
from tidewater_s3 import web, who_list as WHO
from tidewater_s3.page_words import explain
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.sample import Sample, SampleError
from tidewater_s3.settings import Settings
from tidewater_s3.web import REQUEST_TYPE, BucketsTool
from tidewater_toolkit.serve import Person

SALES = "crm-prod-use1-k3x9"       # the sample's read-only access point sales-finance is on it
ME = Person("sam-rivera", "Sam", ("admin",))
ACCOUNT = "111122223333"           # made up, as in AWS's own examples
FORMS = ((f"{REQUEST_TYPE}_access", {"bucket": SALES}),
         (f"{REQUEST_TYPE}_access_point_grant", {"bucket": SALES, "point": "sales-finance"}))


@pytest.fixture
def sm(tmp_path):
    s = Sample(Settings(), folder=tmp_path / "state")
    yield s
    s.close()


@pytest.fixture
def tool(sm):
    return BucketsTool(sm.settings, sm.aws, sm.state)


class Iam:
    """A stand-in for IAM's two listings, in pages as AWS answers them; or its refusal."""

    def __init__(self, roles=(), users=(), refuse=""):
        self.roles, self.users, self.refuse, self.asked = list(roles), list(users), refuse, []

    def get_paginator(self, name):
        iam = self

        class Pages:
            def paginate(self, **kw):
                iam.asked.append(name)
                if iam.refuse:
                    raise SampleError(iam.refuse, "made-up refusal")
                key, rows = ("Roles", iam.roles) if name == "list_roles" else ("Users", iam.users)
                return [{key: rows[:2]}, {key: rows[2:]}]
        return Pages()


def role(name, path="/", account=ACCOUNT):
    return {"RoleName": name, "Path": path, "Arn": f"arn:aws:iam::{account}:role{path}{name}"}


def user(name, account=ACCOUNT):
    return {"UserName": name, "Path": "/", "Arn": f"arn:aws:iam::{account}:user/{name}"}


def listed(tool, monkeypatch):
    """The stand-in answers with two roles and one single user of the made-up account."""
    return with_iam(tool, monkeypatch, Iam(roles=[role("reports-app"), role("partner-analysts")], users=[user("backup-script")]))


def with_iam(tool, monkeypatch, iam):
    real = tool.aws

    class Aws:
        def client(self, service, region):
            return iam if service == "iam" else real.client(service, region)
    monkeypatch.setattr(tool, "_guarded", lambda: Aws())
    return iam


def who_of(tool, key=FORMS[0][0], query=FORMS[0][1]):
    return next(f for f in tool.form(key, dict(query), ME)["fields"] if f["key"] == "who")


# ------------------------------------------------------------------ the listing

def test_the_listing_is_roles_and_users_by_name_without_service_roles_or_the_tools_own():
    iam = Iam(roles=[role("zeta-app"), role("AWSServiceRoleForSupport", "/aws-service-role/support.amazonaws.com/"),
                     role("tidewater-s3"), role("Alpha-app", "/apps/"), {"RoleName": "no-arn"}, {"Arn": "x"}],
              users=[user("mia"), user("Ben")])
    got = WHO.read(iam, "tidewater-s3")
    assert [r["name"] for r in got["roles"]] == ["Alpha-app", "zeta-app"]
    assert got["roles"][0]["arn"] == f"arn:aws:iam::{ACCOUNT}:role/apps/Alpha-app"
    assert [u["name"] for u in got["users"]] == ["Ben", "mia"] and got["cut"] is False
    assert iam.asked == ["list_roles", "list_users"]


def test_a_very_long_listing_is_cut_and_says_so(monkeypatch):
    monkeypatch.setattr(WHO, "MAX_EACH", 3)
    got = WHO.read(Iam(roles=[role(f"app-{i}") for i in range(9)]))
    assert len(got["roles"]) == 3 and got["cut"] is True
    assert WHO.help_words(False, got) == WHO.help_words(True, got) == "Search by name, or type one that is not listed."


def test_a_refusal_is_raised_for_the_form_to_fall_back():
    with pytest.raises(SampleError):
        WHO.read(Iam(refuse="AccessDenied"))


# ------------------------------------------------------------------ the two forms

@pytest.mark.parametrize("key,query", FORMS)
def test_with_identity_center_groups_come_first_then_people_roles_and_single_users(tool, monkeypatch, key, query):
    listed(tool, monkeypatch)
    who = who_of(tool, key, query)
    assert who["kind"] == "choice" and who["search"] is True and who["required"] is True and not who.get("allow_other")
    assert who["placeholder"] == "Search groups, people, roles and users"
    kinds = [c["label"].rsplit(" · ", 1)[1] for c in who["choices"]]
    assert kinds == sorted(kinds, key=["Identity Center group", "Identity Center person", "Role", "User"].index)
    assert set(kinds) == {"Identity Center group", "Identity Center person", "Role", "User"}
    by_label = {c["label"]: c["value"] for c in who["choices"]}
    assert by_label["Data engineers · Identity Center group"] == "group/data-engineers"
    assert by_label["Ana Ruiz (ana.ruiz) · Identity Center person"] == who_is("ana.ruiz")
    assert by_label["partner-analysts · Role"] == f"arn:aws:iam::{ACCOUNT}:role/partner-analysts"
    assert by_label["backup-script · User"] == f"arn:aws:iam::{ACCOUNT}:user/backup-script"
    assert who["help"] == "Groups and people are from AWS's sign-in list."
    served = next(f for f in explain(tool.form(key, dict(query), ME))["fields"] if f["key"] == "who")
    assert served["help"] == who["help"]                  # no explanation of a term is added after it: one line


@pytest.mark.parametrize("key,query", FORMS)
def test_without_identity_center_the_search_is_roles_then_users(tool, monkeypatch, key, query):
    tool.s = replace(tool.s, owner_directory="")
    with_iam(tool, monkeypatch, Iam(roles=[role("reports-app"), role(tool.s.role_name),
                                           role("AWSServiceRoleForSupport", "/aws-service-role/support.amazonaws.com/")],
                                    users=[user("mia")]))
    who = who_of(tool, key, query)
    assert who["search"] is True and who["placeholder"] == "Search roles and users" and not who.get("allow_other")
    assert [c["label"] for c in who["choices"]] == ["reports-app · Role", "mia · User"]
    assert who["help"] == "Search by name: a role or user in your account."
    served = next(f for f in explain(tool.form(key, dict(query), ME))["fields"] if f["key"] == "who")
    assert served["help"] == who["help"]


def test_the_line_under_the_search_is_the_same_with_and_without_single_users(tool, monkeypatch):
    tool.s = replace(tool.s, owner_directory="")
    with_iam(tool, monkeypatch, Iam(roles=[role("reports-app")]))
    assert who_of(tool)["help"] == "Search by name: a role or user in your account."


@pytest.mark.parametrize("key,query", FORMS)
def test_the_note_about_a_single_user_is_in_the_plan_of_a_grant_to_one(tool, monkeypatch, key, query):
    """It was under the search for everybody (and cut there); now the plan says it, when the pick is a single user."""
    listed(tool, monkeypatch)
    note = "A single user's access has to be given again if you later move people to IAM Identity Center or Entra."
    choices = {c["label"]: c["value"] for c in who_of(tool, key, query)["choices"]}
    assert note in plan(tool, key, query, choices["backup-script · User"])["notes"]
    for label in ("partner-analysts · Role", "Ana Ruiz (ana.ruiz) · Identity Center person"):
        assert note not in plan(tool, key, query, choices[label])["notes"]


@pytest.mark.parametrize("words", [WHO.HELP, WHO.HELP_DIRECTORY, WHO.HELP_CUT])
def test_each_line_under_who_is_short_enough_for_one_line(words):
    """Half of the card at 1280 wide holds about 50 letters (measured in the console; the browser test measures it too)."""
    assert len(words) <= 48 and words.endswith(".")


@pytest.mark.parametrize("refusal", ["AccessDenied", "Throttling"])
@pytest.mark.parametrize("key,query", FORMS)
def test_when_the_listing_is_refused_or_fails_the_typed_box_is_as_before(tool, monkeypatch, key, query, refusal):
    with_iam(tool, monkeypatch, Iam(refuse=refusal))
    who = who_of(tool, key, query)                       # the Owner list is on: its people, and Other… for the rest
    assert who["kind"] == "choice" and who["allow_other"] is True and "search" not in who
    assert who["help"] == web.WHO_HELP_LIST and who_is("ana.ruiz") in [c["value"] for c in who["choices"]]
    tool.s = replace(tool.s, owner_directory="")
    who = who_of(tool, key, query)
    assert who["kind"] == "text" and who["help"] == web.WHO_HELP_ARN
    assert f"arn:aws:iam::{ACCOUNT}:role/reports-app" in who["help"]     # a full example, a made-up account number


def test_an_account_with_nothing_to_list_keeps_the_typed_box(tool, monkeypatch):
    tool.s = replace(tool.s, owner_directory="")
    with_iam(tool, monkeypatch, Iam())
    assert who_of(tool)["kind"] == "text"


# ------------------------------------------------------------------ the link to AWS's page for users and roles

LINK = {"label": "Add a user or role in AWS", "url": "https://console.aws.amazon.com/iam/"}


@pytest.mark.parametrize("directory", ["identity-center", ""])
@pytest.mark.parametrize("key,query", FORMS)
def test_who_has_a_link_to_awss_page_for_users_and_roles_however_it_is_drawn(tool, monkeypatch, key, query, directory):
    tool.s = replace(tool.s, owner_directory=directory)
    for iam in (Iam(roles=[role("reports-app")]), Iam(), Iam(refuse="AccessDenied")):
        with_iam(tool, monkeypatch, iam)
        form = explain(tool.form(key, dict(query), ME))
        assert [f["key"] for f in form["fields"] if "help_link" in f] == ["who"]
        who = next(f for f in form["fields"] if f["key"] == "who")
        assert who["help_link"] == LINK
        # An older console draws the help alone: the same whole sentences as before, which do not speak of a link.
        assert who["help"].startswith((WHO.HELP, WHO.HELP_DIRECTORY, web.WHO_HELP_LIST, web.WHO_HELP_ARN))
        assert "link" not in who["help"].lower() and LINK["label"] not in who["help"]


@pytest.mark.parametrize("domain", ["console.amazonaws-us-gov.com", "console.amazonaws.cn"])
def test_no_link_where_awss_console_has_another_address(tool, monkeypatch, domain):
    listed(tool, monkeypatch)
    tool.s = replace(tool.s, aws_console_domain=domain)
    for key, query in FORMS:
        who = who_of(tool, key, query)
        assert "help_link" not in who and who["help"] == WHO.HELP_DIRECTORY


# ------------------------------------------------------------------ a pick is checked as a typed value is

def plan(tool, key, query, who):
    form = tool.form(key, dict(query), ME)
    return tool.plan({**form["submit"]["plan"], "fields": {**form["submit"]["plan"].get("fields", {}),
                                                           "who": who, "level": "read"}}, ME)


@pytest.mark.parametrize("key,query", FORMS)
def test_a_role_or_user_picked_from_the_list_is_planned(tool, monkeypatch, key, query):
    listed(tool, monkeypatch)
    choices = {c["label"]: c["value"] for c in who_of(tool, key, query)["choices"]}
    for label in ("partner-analysts · Role", "backup-script · User", "Ana Ruiz (ana.ruiz) · Identity Center person"):
        assert plan(tool, key, query, choices[label])["status"] == "planned"


@pytest.mark.parametrize("key,query", FORMS)
def test_a_listed_name_is_trusted_no_more_than_a_typed_one(tool, monkeypatch, key, query):
    """The stand-in lists another account's role and the account itself: the plan refuses both, as when typed."""
    tool.s = replace(tool.s, owner_directory="")
    with_iam(tool, monkeypatch, Iam(roles=[role("elsewhere", account="444455556666")]))
    listed = who_of(tool, key, query)["choices"][0]["value"]
    for who in (listed, f"arn:aws:iam::{tool.aws.account_id()}:root", "mia"):
        with pytest.raises(PlanRefused) as e:
            plan(tool, key, query, who)
        assert "who" in e.value.problems


@pytest.mark.parametrize("key,query", FORMS)
def test_continue_with_nothing_picked_asks_for_a_pick(tool, monkeypatch, key, query):
    listed(tool, monkeypatch)
    with pytest.raises(PlanRefused) as e:
        plan(tool, key, query, "")
    assert e.value.problems["who"] == "Choose a group, person, role or user from the list first."
    tool.s = replace(tool.s, owner_directory="")
    with_iam(tool, monkeypatch, Iam(roles=[role("reports-app")]))
    with pytest.raises(PlanRefused) as e:
        plan(tool, key, query, "")
    assert e.value.problems["who"] == "Choose a role or user from the list first."
    with_iam(tool, monkeypatch, Iam(refuse="AccessDenied"))       # the typed box again: its own words again
    with pytest.raises(PlanRefused) as e:
        plan(tool, key, query, "")
    assert e.value.problems["who"] == web.WHO_HELP_ARN


# ------------------------------------------------------------------ kept in memory only

def test_the_names_are_read_each_time_the_form_opens_and_never_written(tool, sm, monkeypatch, tmp_path):
    tool.s = replace(tool.s, owner_directory="")
    iam = with_iam(tool, monkeypatch, Iam(roles=[role("only-in-memory-app")], users=[user("only-in-memory-user")]))
    who_of(tool)
    who_of(tool, *FORMS[1])
    assert iam.asked == ["list_roles", "list_users"] * 2
    kept = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert kept and not [p for p in kept if b"only-in-memory" in p.read_bytes()]


# ------------------------------------------------------------------ the tool's own list of allowed calls

def test_the_real_guarded_client_lets_both_listings_through_and_nothing_more_of_iam():
    """Behind the tool's own list of allowed calls (aws.ALLOWED, the kit's guarded client), with a stand-in AWS
    answer: the listing comes back, where iam ListUsers was refused before anything was sent."""
    from tidewater_s3.aws import ALLOWED, AwsAccess
    from tidewater_toolkit.aws import CallRefused

    iam = Iam(roles=[role("reports-app")], users=[user("backup-script")])

    class Session:
        def client(self, service, region_name=None):
            assert service == "iam"
            return iam

    guarded = AwsAccess(session_factory=lambda **kw: Session()).client("iam", "us-east-1")
    got = WHO.read(guarded, "tidewater-s3")
    assert [r["name"] for r in got["roles"]] == ["reports-app"] and [u["name"] for u in got["users"]] == ["backup-script"]
    assert iam.asked == ["list_roles", "list_users"]
    assert ALLOWED["iam"] == ("ListRoles", "ListUsers", "GetRole", "GetAccountAuthorizationDetails", "SimulatePrincipalPolicy")
    for other in ("list_groups", "list_access_keys", "list_attached_user_policies"):
        with pytest.raises(CallRefused):
            guarded.get_paginator(other)
    with pytest.raises(CallRefused):
        guarded.get_user
    assert iam.asked == ["list_roles", "list_users"]
