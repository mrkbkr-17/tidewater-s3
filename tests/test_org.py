"""G9 All accounts from AWS Organizations (org.py, the All accounts page, tw-s3 accounts, tw-s3 setup --org-role).

A made-up organization of 300 accounts for the list's paging, suspended and closed accounts, the settings table as
fallback (its labels win), the kept list read again daily, a failed read, the allowed calls and the read-only role's
plan. Made-up accounts and names only; no AWS calls."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest
from botocore.exceptions import ClientError
from conftest import FakeAws
from test_cli_coverage import no_aws, run  # noqa: F401 (no_aws: a fixture)
from tidewater_s3 import org as ORG
from tidewater_s3.aws import ALLOWED
from tidewater_s3.sample import ACCOUNT, MEMBERS, Sample
from tidewater_s3.settings import Settings, SettingsError, from_dict
from tidewater_s3.setup import ORG_POLICY_NAME, SETUP_ALLOWED, org_policy, plan_org_role
from tidewater_s3.state import State
from tidewater_s3.web import BucketsTool
from tidewater_toolkit.aws import CallRefused, GuardedClient, allow_list

NOW = 1_800_000_000.0
DAY = 86400
HIDDEN = "made-up-aws-detail-never-shown"


def number(i: int) -> str:
    return f"{9 * 10 ** 11 + i:012d}"


def org_of(n: int, states: dict[int, str] | None = None) -> list[dict[str, str]]:
    states = states or {}
    return [{"Id": number(i), "Name": f"Team {i:03d}", "State": states.get(i, "ACTIVE"),
             "Email": f"owner{i}@example.com", "Arn": f"arn:aws:organizations::{number(0)}:account/o-x/{number(i)}"}
            for i in range(n)]


class FakeOrg:
    """ListAccounts as Organizations answers it: at most 20 a page, chained by NextToken."""

    def __init__(self, accounts, page=20, error=None):
        self.accounts, self.page, self.error = accounts, page, error
        self.calls: list[dict] = []

    def list_accounts(self, **kw):
        self.calls.append(kw)
        if self.error:
            raise self.error
        start = int(kw.get("NextToken", "0"))
        answer = {"Accounts": self.accounts[start:start + self.page]}
        if start + self.page < len(self.accounts):
            answer["NextToken"] = str(start + self.page)
        return answer


def aws_error(code):
    return ClientError({"Error": {"Code": code, "Message": HIDDEN}}, "ListAccounts")


# ------------------------------------------------------------------ reading the list

def test_a_made_up_organization_of_300_accounts_is_read_page_by_page():
    fake = FakeOrg(org_of(300))
    found = ORG.read_accounts(fake)
    assert len(found) == 300 and len(fake.calls) == 15
    assert fake.calls[0] == {} and fake.calls[1] == {"NextToken": "20"} and fake.calls[-1] == {"NextToken": "280"}
    assert found[0] == {"id": number(0), "name": "Team 000", "state": "ACTIVE"}
    # Only number, name and state are kept: never the email address or ARN.
    assert "example.com" not in json.dumps(found) and "arn:" not in json.dumps(found)


def test_odd_entries_are_skipped_and_an_account_listed_twice_is_kept_once():
    accounts = [{"Id": "12", "Name": "short"}, {"Name": "no id"}, "junk",
                {"Id": number(1), "Name": "  Data\n  lake  ", "Status": "SUSPENDED"},
                {"Id": number(1), "Name": "Data lake", "State": "ACTIVE"},
                {"Id": number(2), "Name": "x" * 80}, {"Id": number(3)}]
    found = ORG.read_accounts(FakeOrg(accounts, page=3))
    assert [a["id"] for a in found] == [number(1), number(2), number(3)]
    assert found[0] == {"id": number(1), "name": "Data lake", "state": "ACTIVE"}      # State wins, last kept
    assert len(found[1]["name"]) == 50 and found[2] == {"id": number(3), "name": "", "state": "ACTIVE"}


def test_older_answers_with_status_only_are_read():
    found = ORG.read_accounts(FakeOrg([{"Id": number(5), "Name": "Old", "Status": "PENDING_CLOSURE"}]))
    assert found[0]["state"] == "PENDING_CLOSURE"


def test_an_endless_listing_stops(monkeypatch):
    monkeypatch.setattr(ORG, "MAX_PAGES", 3)

    class Endless:
        def list_accounts(self, **kw):
            return {"Accounts": [], "NextToken": "again"}
    with pytest.raises(ORG.OrgReadError):
        ORG.read_accounts(Endless())


# ------------------------------------------------------------------ labels and merging

@pytest.mark.parametrize("name,taken,want", [
    ("Data Lake (prod)", set(), "data-lake-prod"),
    ("2024 archive", set(), "account-2024-archive"),
    ("", set(), "account-0007"),
    ("!!!", set(), "account-0007"),
    ("Analytics", {"analytics"}, "analytics-0007"),
    ("Analytics", {"analytics", "analytics-0007"}, f"analytics-{number(7)}"),
    ("Ünïcode Team", set(), "n-code-team"),
])
def test_labels_from_account_names(name, taken, want):
    assert ORG.label_for(name, number(7), taken) == want


def test_long_names_make_short_labels():
    label = ORG.label_for("a" * 50, number(7), set())
    assert len(label) == 40 and from_dict({"org_accounts": {label: number(7)}})


def test_the_settings_table_wins_and_suspended_and_closed_accounts_are_left_out():
    org = [{"id": number(1), "name": "Analytics", "state": "ACTIVE"},
           {"id": number(2), "name": "Zeta", "state": "ACTIVE"},
           {"id": number(3), "name": "Alpha", "state": "ACTIVE"},
           {"id": number(4), "name": "Old marketing", "state": "SUSPENDED"},
           {"id": number(5), "name": "Retired", "state": "CLOSED"},
           {"id": number(6), "name": "Going", "state": "PENDING_CLOSURE"},
           {"id": number(7), "name": "Was listed", "state": "SUSPENDED"}]
    table = {"main": number(9), "stats": number(1), "kept": number(7)}
    found = ORG.merge(table, org)
    # The table first in its order (its labels), then the organization's others by label.
    assert list(found.accounts.items()) == [("main", number(9)), ("stats", number(1)), ("alpha", number(3)),
                                            ("zeta", number(2))]
    assert found.origin == {"main": "settings", "stats": "both", "alpha": "organizations", "zeta": "organizations"}
    assert [(a["label"], a["words"]) for a in found.left_out] == [
        ("going", "Being closed"), ("kept", "Suspended"), ("old-marketing", "Suspended"), ("retired", "Closed")]
    assert found.org_total == 7 and found.names["stats"] == "Analytics"
    doc = found.to_dict()
    assert doc["accounts"][1] == {"label": "stats", "id": number(1), "from": "both", "name": "Analytics"}


def test_an_organization_name_that_clashes_with_a_settings_label_gets_its_digits():
    found = ORG.merge({"analytics": number(1)}, [{"id": number(2), "name": "Analytics", "state": "ACTIVE"}])
    assert list(found.accounts) == ["analytics", "analytics-0002"]


def test_an_unknown_state_is_left_out_in_words():
    found = ORG.merge({}, [{"id": number(2), "name": "X", "state": "SOMETHING_NEW"}])
    assert found.accounts == {} and found.left_out[0]["words"] == "Something new"


# ------------------------------------------------------------------ kept, read again daily

class Clock:
    def __init__(self, t=NOW):
        self.t = t

    def __call__(self):
        return self.t


def reader(fake):
    return lambda: ORG.read_accounts(fake)


def test_settings_source_never_reads_organizations(tmp_path):
    def read():
        raise AssertionError("read Organizations")
    found = ORG.listing({"main": number(1)}, "settings", State(tmp_path), read, Clock())
    assert found.source == "settings" and found.accounts == {"main": number(1)} and found.read_at is None
    assert ORG.summary_line(found) == "Accounts from the settings (org_accounts)."


def test_the_list_is_kept_and_read_again_daily(tmp_path):
    state, clock, fake = State(tmp_path), Clock(), FakeOrg(org_of(45))
    found = ORG.listing({}, "organizations", state, reader(fake), clock)
    assert len(found.accounts) == 45 and len(fake.calls) == 3 and found.read_at == "2027-01-15T08:00:00Z"
    saved = (tmp_path / "org-accounts.json").read_text()
    assert "example.com" not in saved and "Team 044" in saved
    clock.t += DAY - 60
    ORG.listing({}, "organizations", state, reader(fake), clock)
    assert len(fake.calls) == 3                                   # kept for a day
    clock.t += 120
    ORG.listing({}, "organizations", state, reader(fake), clock)
    assert len(fake.calls) == 6                                   # read again
    ORG.listing({}, "organizations", state, reader(fake), clock, force=True)
    assert len(fake.calls) == 9                                   # on request
    ORG.listing({}, "organizations", state, reader(fake), clock, refresh_hours=1)
    assert len(fake.calls) == 9


def test_a_failed_read_keeps_the_last_list_and_is_tried_again_after_an_hour(tmp_path):
    state, clock = State(tmp_path), Clock()
    ORG.listing({"main": number(1)}, "organizations", state, reader(FakeOrg(org_of(3))), clock)
    clock.t += 2 * DAY
    broken = FakeOrg([], error=aws_error("AccessDeniedException"))
    found = ORG.listing({"main": number(1)}, "organizations", state, reader(broken), clock)
    assert len(found.accounts) == 3 and found.read_at == "2027-01-15T08:00:00Z"
    assert "main account" in found.problem and HIDDEN not in json.dumps(found.to_dict())
    assert "The list read before is used." in ORG.summary_line(found)
    clock.t += 3000
    ORG.listing({"main": number(1)}, "organizations", state, reader(broken), clock)
    assert len(broken.calls) == 1                                 # not again within the hour
    clock.t += 700
    ORG.listing({"main": number(1)}, "organizations", state, reader(broken), clock)
    assert len(broken.calls) == 2
    healed = ORG.listing({"main": number(1)}, "organizations", state, reader(FakeOrg(org_of(5))), clock, force=True)
    assert healed.problem is None and len(healed.accounts) == 5


def test_never_read_falls_back_to_the_settings_table(tmp_path):
    broken = FakeOrg([], error=aws_error("AWSOrganizationsNotInUseException"))
    found = ORG.listing({"main": number(1)}, "organizations", State(tmp_path), reader(broken), Clock())
    assert found.accounts == {"main": number(1)} and found.read_at is None and found.org_total is None
    assert found.problem.startswith("This account is not in an organization (AWS Organizations groups accounts together). ")
    assert ORG.summary_line(found).startswith("AWS Organizations has not been read yet")


def test_a_damaged_kept_file_is_read_again(tmp_path):
    (tmp_path / "org-accounts.json").write_text("{not json")
    fake = FakeOrg(org_of(2))
    assert len(ORG.listing({}, "organizations", State(tmp_path), reader(fake), Clock()).accounts) == 2
    state = State(tmp_path)
    state.save_org_accounts({"read_at": "2027-01-15T08:00:00Z", "tried_at": "bad",
                             "accounts": [{"id": "x"}, "junk", {"id": number(4), "name": 5, "state": None}]})
    found = ORG.listing({}, "organizations", state, reader(fake), Clock())
    assert found.accounts == {"account-0004": number(4)}


@pytest.mark.parametrize("error,words", [
    (aws_error("TooManyRequestsException"), "busy"),
    (aws_error("SomethingOdd"), "could not be read"),
    (ORG.OrgReadError("stopped"), "stopped"),
    (aws_error("ExpiredToken"), "sign"),
])
def test_why_in_plain_words(error, words):
    said = ORG.words(error)
    assert words in said.lower() and HIDDEN not in said


def test_the_text_names_every_account_and_why_some_are_left_out():
    found = ORG.merge({"main": number(9)}, [{"id": number(1), "name": "Data", "state": "ACTIVE"},
                                            {"id": number(9), "name": "Home", "state": "ACTIVE"},
                                            {"id": number(2), "name": "Old", "state": "CLOSED"}])
    found.read_at = "2027-01-15T08:00:00Z"
    out = ORG.text(found)
    assert "main" in out and "from settings and Organizations" in out and "left out: closed" in out
    assert "1 suspended or closed account is left out." in out
    assert "No accounts are set up." in ORG.text(ORG.Listing("settings"))


# ------------------------------------------------------------------ allowed calls and settings

def test_only_list_accounts_is_allowed():
    assert ALLOWED["organizations"] == ("ListAccounts",)
    assert SETUP_ALLOWED["organizations"] == ("DescribeOrganization",)

    class Raw:
        def list_accounts(self, **kw):
            return {"Accounts": []}

        def describe_account(self, **kw):
            raise AssertionError("sent")
    guarded = GuardedClient(Raw(), "organizations", allow_list(ALLOWED)["organizations"])
    assert guarded.list_accounts() == {"Accounts": []}
    for refused in ("describe_account", "list_accounts_for_parent", "create_account", "close_account"):
        with pytest.raises(CallRefused):
            getattr(guarded, refused)()


@pytest.mark.parametrize("values,problem", [
    ({"org_accounts_from": "both"}, "org_accounts_from"),
    ({"org_role_arn": "arn:aws:iam::12:role/x"}, "org_role_arn"),
    ({"org_refresh_hours": 0}, "org_refresh_hours"),
    ({"org_refresh_hours": 169}, "org_refresh_hours"),
    ({"org_refresh_hours": True}, "org_refresh_hours"),
    ({"org_role_name": "bad name"}, "org_role_name"),
    ({"org_trusted": ["root"]}, "org_trusted"),
])
def test_settings_refused(values, problem):
    with pytest.raises(SettingsError, match=problem):
        from_dict(values)


def test_settings_taken():
    s = from_dict({"org_accounts_from": "organizations", "org_role_arn": f"arn:aws:iam::{number(0)}:role/org-read",
                   "org_refresh_hours": 6, "org_trusted": [f"arn:aws:iam::{number(1)}:role/svc"]})
    assert s.org_accounts_from == "organizations" and s.org_refresh_hours == 6


# ------------------------------------------------------------------ the All accounts page

class OrgWorld:
    """The service with org_accounts_from = "organizations": the org read role answers with a FakeOrg, each member
    account's tool role with its own FakeAws listing no buckets (or refuses)."""

    def __init__(self, tmp_path, monkeypatch, org, table=None, **more):
        self.settings = from_dict({"org_accounts_from": "organizations", "org_accounts": table or {},
                                   "org_role_arn": f"arn:aws:iam::{number(0)}:role/org-read", "role_name": "tool",
                                   **more})
        self.aws = FakeAws()
        self.aws.profile = "example-profile"
        self.state = State(tmp_path / "state", clock=lambda: NOW)
        self.tool = BucketsTool(self.settings, self.aws, self.state, clock=lambda: NOW)
        self.org = org
        self.roles: list[str] = []
        world = self

        class Access:
            def __init__(self, profile, role, **kw):
                assert profile == "example-profile"
                self.role = role
                world.roles.append(role)

            def client(self, service, region):
                assert (service, region, self.role) == ("organizations", "us-east-1", world.settings.org_role_arn)
                return world.org

            def account_id(self):
                return self.role.split(":")[4]

            def s3(self, region):
                return self.client("s3", region)
        monkeypatch.setattr("tidewater_s3.web.AwsAccess", Access)
        monkeypatch.setattr(BucketsTool, "_inventory", lambda self, label, number=None: [])


def test_the_tab_is_there_with_organizations_and_no_settings_table(tmp_path, monkeypatch):
    w = OrgWorld(tmp_path, monkeypatch, FakeOrg(org_of(3)))
    assert any(t["label"] == "All accounts" for t in w.tool.manifest()["tabs"])
    assert w.roles == []                                          # the manifest reads nothing


def test_the_page_lists_300_accounts_and_names_the_left_out(tmp_path, monkeypatch):
    org = FakeOrg(org_of(300, {7: "SUSPENDED", 8: "CLOSED"}))
    w = OrgWorld(tmp_path, monkeypatch, org, table={"home": number(0)})
    doc = w.tool.page("accounts", {}, None)
    rows = doc["rows"]
    assert len(org.calls) == 15
    read = [r for r in rows if not r["key"].startswith("left-out/")]
    assert len(read) == 298 and read[0]["key"] == "home" and read[1]["key"] == "team-001"
    left = {r["title"]: r for r in rows if r["key"].startswith("left-out/")}
    assert left["team-007"]["status"] == "Suspended in AWS Organizations; left out"
    assert left["team-008"]["status"] == "Closed in AWS Organizations; left out" and left["team-008"]["tone"] == "idle"
    assert left["team-008"]["details"] == "Team 008"
    assert doc["line"].startswith("The buckets in 298 accounts, read from AWS just now.")
    assert "Accounts from AWS Organizations, read at" in doc["line"] and "2 suspended or closed accounts" in doc["line"]
    assert "example.com" not in json.dumps(doc)
    w.tool.page("accounts", {}, None)
    assert len(org.calls) == 15                                   # kept: not read again on the next view


def test_a_refused_read_shows_the_settings_table_and_why(tmp_path, monkeypatch):
    w = OrgWorld(tmp_path, monkeypatch, FakeOrg([], error=aws_error("AccessDeniedException")),
                 table={"home": number(0)})
    doc = w.tool.page("accounts", {}, None)
    assert [r["key"] for r in doc["rows"]] == ["home"]
    assert "has not been read yet" in doc["line"] and "main account" in doc["line"]
    assert HIDDEN not in json.dumps(doc)


def test_an_empty_organization_says_so(tmp_path, monkeypatch):
    w = OrgWorld(tmp_path, monkeypatch, FakeOrg([{"Id": number(3), "Name": "Gone", "State": "CLOSED"}]))
    doc = w.tool.page("accounts", {}, None)
    assert doc["line"].startswith("No accounts to read.")
    assert [r["title"] for r in doc["rows"]] == ["gone"]


def test_a_left_out_account_cannot_be_opened_or_planned(tmp_path, monkeypatch):
    from tidewater_s3.recipe import PlanRefused
    w = OrgWorld(tmp_path, monkeypatch, FakeOrg(org_of(3, {2: "SUSPENDED"})))
    w.tool.page("accounts", {}, None)
    with pytest.raises(PlanRefused):
        w.tool._member("team-002")
    member = w.tool._member("team-001")
    assert member.s.role_arn == f"arn:aws:iam::{number(1)}:role/tool"
    assert member.s.org_accounts_from == "settings" and member.s.org_accounts == {}


def test_the_sample_shows_a_made_up_organization(tmp_path):
    from datetime import datetime, timezone
    sample = Sample(Settings(), now=lambda: datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc), folder=tmp_path / "s")
    doc = BucketsTool(sample.settings, sample.aws, sample.state).page("accounts", {}, None)
    keys = {r["key"].split("/")[0] for r in doc["rows"]}
    assert {"analytics", "sandbox", "example-shop", "left-out"} <= keys
    assert sample.settings.org_accounts_from == "organizations" and ACCOUNT and MEMBERS
    assert "2 suspended or closed accounts are left out." in doc["line"]


# ------------------------------------------------------------------ tw-s3 accounts

def settings_file(tmp_path, **values):
    lines = [f'state_dir = "{tmp_path / "state"}"'] + [f"{k} = {json.dumps(v)}" for k, v in values.items()]
    path = tmp_path / "s.toml"
    path.write_text("\n".join(lines) + "\n")
    return str(path)


class CliAws:
    def __init__(self, org):
        self.org = org

    def client(self, service, region):
        assert service == "organizations"
        return self.org


def test_accounts_from_the_settings(tmp_path, no_aws):
    path = settings_file(tmp_path)
    code, out, _ = run(["accounts", "--settings", path])
    assert code == 0 and "Accounts from the settings" in out and "No accounts are set up." in out
    code, out, err = run(["accounts", "--refresh", "--settings", path])
    assert code == 0 and "nothing was read" in err


def test_accounts_from_organizations_as_json(tmp_path, no_aws):
    path = settings_file(tmp_path, org_accounts_from="organizations")
    fake = FakeOrg(org_of(41, {40: "CLOSED"}))
    code, out, _ = run(["accounts", "--json", "--settings", path], aws=CliAws(fake))
    doc = json.loads(out)
    assert code == 0 and doc["source"] == "organizations" and len(doc["accounts"]) == 40
    assert doc["left_out"][0]["state"] == "CLOSED" and doc["organization_accounts"] == 41
    assert len(fake.calls) == 3
    code, out, _ = run(["accounts", "--settings", path], aws=CliAws(fake))
    assert len(fake.calls) == 3 and "team-040" in out and "left out: closed" in out
    broken = FakeOrg([], error=aws_error("AccessDeniedException"))
    code, out, _ = run(["accounts", "--refresh", "--settings", path], aws=CliAws(broken))
    assert code != 0 and "The last read failed" in out and "team-039" in out


# ------------------------------------------------------------------ tw-s3 setup --org-role

TRUSTED = f"arn:aws:iam::{number(1)}:role/service"


def test_the_read_only_role_planned_offline():
    plan = plan_org_role(replace(Settings(), org_trusted=(TRUSTED,)), None, None)
    assert [c.operation for c in plan.calls] == ["CreateRole", "PutRolePolicy"]
    trust = json.loads(plan.calls[0].parameters["AssumeRolePolicyDocument"])
    assert trust["Statement"][0]["Principal"] == {"AWS": TRUSTED}
    assert json.loads(plan.calls[1].parameters["PolicyDocument"]) == org_policy()
    assert org_policy()["Statement"][0]["Action"] == "organizations:ListAccounts"
    assert plan.settings_lines["org_accounts_from"] == "organizations"
    assert plan.settings_lines["org_role_arn"].endswith(":role/tidewater-buckets-org-read")
    assert any("management account" in t for t in plan.then)


def test_role_trusted_is_used_and_nobody_to_trust_plans_nothing():
    plan = plan_org_role(replace(Settings(), role_trusted=(TRUSTED, TRUSTED)), None, number(0))
    assert json.loads(plan.calls[0].parameters["AssumeRolePolicyDocument"])["Statement"][0]["Principal"] == {"AWS": TRUSTED}
    empty = plan_org_role(Settings(), None, number(0))
    assert empty.calls == [] and "org_trusted" in empty.refused[0] and empty.then


class Iam:
    def __init__(self, role=None, policy=None, org=None, org_error=None):
        self.role, self.policy, self.org, self.org_error = role, policy, org, org_error

    def __call__(self, service, region):
        return self

    def describe_organization(self):
        if self.org_error:
            raise self.org_error
        return {"Organization": {"MasterAccountId": self.org}}

    def get_role(self, RoleName):
        if self.role is None:
            raise ClientError({"Error": {"Code": "NoSuchEntity", "Message": ""}}, "GetRole")
        return {"Role": self.role}

    def get_role_policy(self, RoleName, PolicyName):
        assert PolicyName == ORG_POLICY_NAME
        if self.policy is None:
            raise ClientError({"Error": {"Code": "NoSuchEntity", "Message": ""}}, "GetRolePolicy")
        return {"PolicyDocument": self.policy}


def test_read_from_the_management_account():
    s = replace(Settings(), org_trusted=(TRUSTED,))
    from tidewater_s3.setup import org_trust
    done = plan_org_role(s, Iam(role={"AssumeRolePolicyDocument": org_trust(s)}, policy=org_policy(), org=number(0)),
                         number(0))
    assert done.calls == [] and "management account" in done.already[0] and len(done.already) == 3
    other = plan_org_role(s, Iam(role={"AssumeRolePolicyDocument": {}}, policy={"x": 1}, org=number(5)), number(0))
    assert [c.operation for c in other.calls] == ["UpdateAssumeRolePolicy", "PutRolePolicy"]
    assert "delegated administrator" in other.refused[0]
    none = plan_org_role(s, Iam(org_error=ClientError({"Error": {"Code": "AWSOrganizationsNotInUseException",
                                                                 "Message": ""}}, "DescribeOrganization")), number(0))
    assert "not in an organization" in none.refused[0] and len(none.calls) == 2


def test_setup_org_role_on_the_command_line(tmp_path, no_aws):
    path = settings_file(tmp_path, org_trusted=[TRUSTED])
    code, out, _ = run(["setup", "--org-role", "--offline", "--details", "--settings", path])
    assert code == 0 and "CreateRole" in out and 'org_accounts_from = "organizations"' in out
    assert "tidewater-buckets-org-read" in out and "tidewater-buckets\n" not in out
    code, out, _ = run(["setup", "--org-role", "--kms", "--offline", "--settings", path])
    assert code != 0 and "--kms" in out + _
