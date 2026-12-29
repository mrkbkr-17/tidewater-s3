"""Coverage of the account list from AWS Organizations (org.py, G9): the settings table as fallback, suspended and
closed accounts, refusals and plain words, and the kept list. Made-up accounts and names only; no AWS calls."""

from __future__ import annotations

import json

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError
from test_cli_coverage import no_aws, run  # noqa: F401 (no_aws: a fixture)
from test_org import HIDDEN, NOW, Clock, CliAws, FakeOrg, OrgWorld, aws_error, number, org_of, settings_file
from tidewater_s3 import org as ORG
from tidewater_s3.refusals import fix_for
from tidewater_s3.settings import SLUG_RE
from tidewater_s3.state import State
from tidewater_s3.trouble import UNKNOWN

ROLE = f"arn:aws:iam::{number(0)}:role/org-read"
OTHER_ROLE = f"arn:aws:iam::{number(50)}:role/org-read"
HOUR = 3600
ESC, BEL, ZWSP = chr(27), chr(7), chr(0x200B)


def reader(fake):
    return lambda: ORG.read_accounts(fake)


def active(i, name=None):
    return {"id": number(i), "name": name if name is not None else f"Team {i}", "state": "ACTIVE"}



# ------------------------------------------------------------------ reading the list

class Pages:
    """ListAccounts answers given one by one."""

    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    def list_accounts(self, **kw):
        self.calls.append(kw)
        return self.answers[len(self.calls) - 1]


def test_a_page_token_given_twice_stops_at_once():
    fake = Pages({"Accounts": [{"Id": number(1)}], "NextToken": "a"},
                 {"Accounts": [{"Id": number(2)}], "NextToken": "b"},
                 {"Accounts": [{"Id": number(3)}], "NextToken": "a"})
    with pytest.raises(ORG.OrgReadError, match="same page of accounts twice") as caught:
        ORG.read_accounts(fake)
    assert len(fake.calls) == 3                       # not MAX_PAGES (1000) calls
    assert fix_for(str(caught.value)) == "Try again later; if it stays, name the accounts in the setting org_accounts."


def test_more_pages_than_the_most_stops_with_a_step(monkeypatch):
    monkeypatch.setattr(ORG, "MAX_PAGES", 4)

    class Endless:
        calls = 0

        def list_accounts(self, **kw):
            self.calls += 1
            return {"Accounts": [{"Id": number(self.calls)}], "NextToken": f"page-{self.calls}"}
    fake = Endless()
    with pytest.raises(ORG.OrgReadError, match="more than 4 pages") as caught:
        ORG.read_accounts(fake)
    assert fake.calls == 4 and fix_for(str(caught.value)) == "Name the accounts in the setting org_accounts instead."


def test_a_label_with_every_form_taken_is_refused():
    taken = {"x", "x-0007", f"x-{number(7)}"}
    with pytest.raises(ORG.OrgReadError, match="same number"):
        ORG.label_for("X", number(7), taken)


def test_a_page_token_that_is_not_text_stops():
    with pytest.raises(ORG.OrgReadError):
        ORG.read_accounts(Pages({"Accounts": [], "NextToken": 5}))


@pytest.mark.parametrize("answer", [{}, {"Accounts": None}, {"Accounts": []}, {"Accounts": [], "NextToken": ""}])
def test_an_empty_organization_reads_as_no_accounts(answer):
    assert ORG.read_accounts(Pages(answer)) == []


def test_names_lose_terminal_codes_and_control_characters():
    fake = Pages({"Accounts": [{"Id": number(1), "Name": f"Data{ESC}[31m lake{BEL}" + chr(0), "State": f"ACT{ESC}IVE"},
                               {"Id": number(2), "Name": f"Tab\tand{ZWSP}space", "State": "suspended"}]})
    found = ORG.read_accounts(fake)
    assert found[0] == {"id": number(1), "name": "Data [31m lake", "state": "ACTIVE"}
    assert found[1] == {"id": number(2), "name": "Tab and space", "state": "SUSPENDED"}
    assert all(c.isprintable() for a in found for c in a["name"])


@pytest.mark.parametrize("state,want", [(None, "ACTIVE"), ("", "ACTIVE"), (7, "7"), ("!!", "UNKNOWN"),
                                        ("pending_closure", "PENDING_CLOSURE"), ("X" * 60, "X" * 30)])
def test_odd_states_read_in_capitals(state, want):
    found = ORG.read_accounts(Pages({"Accounts": [{"Id": number(1), "State": state}]}))
    assert found[0]["state"] == want


def test_an_account_number_with_other_digits_or_spaces_is_skipped():
    wide = "".join(chr(0xFF10 + int(d)) for d in number(5))          # full-width digits
    fake = Pages({"Accounts": [{"Id": " " + number(1)}, {"Id": number(2) + "\n"}, {"Id": wide},
                               {"Id": int(number(3))}, {"Id": number(4)}]})
    assert [a["id"] for a in ORG.read_accounts(fake)] == [number(4)]


# ------------------------------------------------------------------ labels

def test_left_out_is_never_a_label_from_a_name():
    # The All accounts page keys left-out rows "left-out/LABEL"; an account called "Left out" must not share it.
    assert ORG.label_for("Left out", number(7), set()) == "left-out-0007"
    found = ORG.merge({}, [active(7, "Left out"), {"id": number(8), "name": "Team 8", "state": "CLOSED"}])
    assert list(found.accounts) == ["left-out-0007"] and found.left_out[0]["label"] == "team-8"


@pytest.mark.parametrize("name", ["9 lives", "-x-", "a" * 39 + "-b", "_", "Ä", "Équipe données", "a" * 80,
                                  "x-" * 30, "123", "Team 001 (prod) / EU", ESC + "[31m"])
def test_every_label_is_a_settings_slug(name):
    label = ORG.label_for(ORG._clean(name), number(7), set())
    assert SLUG_RE.fullmatch(label) and len(label) <= 40


def test_labels_stay_distinct_across_many_same_names():
    org = [active(i, "Shared") for i in range(5)]
    found = ORG.merge({"shared": number(99)}, org)
    assert len(found.accounts) == 6 and len(set(found.accounts.values())) == 6
    assert all(SLUG_RE.fullmatch(label) for label in found.accounts)


# ------------------------------------------------------------------ the settings table as fallback

def test_the_table_alone_when_never_read_keeps_its_order_and_origin():
    table = {"zeta": number(3), "alpha": number(1)}
    found = ORG.merge(table, None)
    assert list(found.accounts) == ["zeta", "alpha"] and found.origin == {"zeta": "settings", "alpha": "settings"}
    assert found.org_total is None and found.left_out == [] and found.names == {}
    assert found.to_dict()["accounts"][0] == {"label": "zeta", "id": number(3), "from": "settings"}


def test_an_empty_organization_leaves_the_table_and_counts_none():
    found = ORG.merge({"main": number(1)}, [])
    assert found.accounts == {"main": number(1)} and found.org_total == 0
    assert found.origin == {"main": "settings"}


def test_the_table_label_wins_for_a_suspended_account_and_it_is_left_out():
    found = ORG.merge({"billing": number(4)}, [{"id": number(4), "name": "Billing old", "state": "SUSPENDED"}])
    assert found.accounts == {} and found.left_out == [
        {"label": "billing", "id": number(4), "name": "Billing old", "state": "SUSPENDED", "words": "Suspended"}]
    assert found.names == {"billing": "Billing old"} and "billing" not in found.origin


def test_an_account_without_a_name_keeps_no_name():
    found = ORG.merge({}, [active(5, ""), {"id": number(6), "name": "", "state": "CLOSED"}])
    assert found.names == {} and found.to_dict()["accounts"] == [
        {"label": "account-0005", "id": number(5), "from": "organizations"}]
    out = ORG.text(found)
    assert "left out: closed" in out and "()" not in out


def test_a_state_left_missing_in_a_merge_is_active():
    found = ORG.merge({}, [{"id": number(5), "name": "N"}])
    assert found.accounts == {"n": number(5)}


@pytest.mark.parametrize("state,words", [("SUSPENDED", "Suspended"), ("CLOSED", "Closed"),
                                         ("PENDING_CLOSURE", "Being closed"), ("UNKNOWN", "Unknown"),
                                         ("PENDING_ACTIVATION", "Pending activation")])
def test_every_state_but_active_is_left_out_in_words(state, words):
    found = ORG.merge({"main": number(1)}, [active(1), {"id": number(2), "name": "X", "state": state}])
    assert list(found.accounts) == ["main"] and found.left_out[0]["words"] == words
    assert f"left out: {words.lower()}" in ORG.text(found)


def test_summary_counts_left_out_accounts():
    one = ORG.merge({}, [{"id": number(2), "name": "", "state": "CLOSED"}])
    one.read_at = "2027-01-15T08:00:00Z"
    two = ORG.merge({}, [{"id": number(i), "name": "", "state": "SUSPENDED"} for i in (2, 3)])
    two.read_at = one.read_at
    assert "1 suspended or closed account is left out." in ORG.summary_line(one)
    assert "2 suspended or closed accounts are left out." in ORG.summary_line(two)
    assert "left out" not in ORG.summary_line(ORG.merge({}, [active(1)]))


# ------------------------------------------------------------------ kept, read again, fallback

def test_a_kept_list_without_accounts_is_read_again(tmp_path):
    state = State(tmp_path)
    state.save_org_accounts({"read_at": "2027-01-15T08:00:00Z", "tried_at": "2027-01-15T08:00:00Z"})
    fake = FakeOrg(org_of(2))
    found = ORG.listing({}, "organizations", state, reader(fake), Clock())
    assert len(fake.calls) == 1 and len(found.accounts) == 2


def test_an_account_kept_twice_is_listed_once(tmp_path):
    state = State(tmp_path)
    state.save_org_accounts({"read_at": "2027-01-15T08:00:00Z", "tried_at": "2027-01-15T08:00:00Z",
                             "accounts": [{"id": number(4), "name": "X"},
                                          {"id": number(4), "name": "X", "state": "CLOSED"}]})
    found = ORG.listing({}, "organizations", state, reader(FakeOrg([])), Clock())
    assert found.accounts == {} and [a["label"] for a in found.left_out] == ["x"] and found.org_total == 1


def test_a_list_kept_from_another_role_is_never_used(tmp_path):
    state, clock = State(tmp_path), Clock()
    ORG.listing({"main": number(1)}, "organizations", state, reader(FakeOrg(org_of(4))), clock, via=ROLE)
    assert json.loads((tmp_path / "org-accounts.json").read_text())["via"] == ROLE
    # The role is changed to another organization's: read again at once, and a refusal never shows the old list.
    broken = FakeOrg([], error=aws_error("AccessDeniedException"))
    found = ORG.listing({"main": number(1)}, "organizations", state, reader(broken), clock, via=OTHER_ROLE)
    assert len(broken.calls) == 1 and found.accounts == {"main": number(1)} and found.read_at is None
    assert found.org_total is None and "main account" in found.problem
    fresh = FakeOrg(org_of(2))
    clock.t += 2 * HOUR
    found = ORG.listing({"main": number(1)}, "organizations", state, reader(fresh), clock, via=OTHER_ROLE)
    assert len(found.accounts) == 2 and found.problem is None and found.origin["main"] == "both"


def test_a_list_kept_before_roles_were_noted_is_still_used(tmp_path):
    state = State(tmp_path)
    state.save_org_accounts({"read_at": "2027-01-15T08:00:00Z", "tried_at": "2027-01-15T08:00:00Z",
                             "accounts": [active(1)]})
    fake = FakeOrg(org_of(3))
    found = ORG.listing({}, "organizations", state, reader(fake), Clock(), via=ROLE)
    assert fake.calls == [] and list(found.accounts.values()) == [number(1)]


def test_a_clock_set_back_reads_again(tmp_path):
    state, clock, fake = State(tmp_path), Clock(), FakeOrg(org_of(1))
    ORG.listing({}, "organizations", state, reader(fake), clock)
    clock.t -= HOUR
    ORG.listing({}, "organizations", state, reader(fake), clock)
    assert len(fake.calls) == 2


def test_a_failure_with_a_kept_time_in_the_future_is_tried_again(tmp_path):
    state = State(tmp_path)
    state.save_org_accounts({"tried_at": "2099-01-01T00:00:00Z", "problem": "old"})
    fake = FakeOrg(org_of(1))
    found = ORG.listing({}, "organizations", state, reader(fake), Clock())
    assert len(fake.calls) == 1 and found.problem is None


def test_a_failure_waits_an_hour_even_with_no_list_read(tmp_path):
    state, clock = State(tmp_path), Clock()
    broken = FakeOrg([], error=aws_error("TooManyRequestsException"))
    for step in (0, HOUR - 1):
        clock.t = NOW + step
        found = ORG.listing({"main": number(1)}, "organizations", state, reader(broken), clock)
    assert len(broken.calls) == 1 and "busy" in found.problem and found.accounts == {"main": number(1)}
    clock.t = NOW + HOUR
    ORG.listing({"main": number(1)}, "organizations", state, reader(broken), clock)
    assert len(broken.calls) == 2


def test_an_odd_answer_from_the_reader_is_a_plain_failure(tmp_path):
    def read():
        raise TypeError("an odd answer with " + HIDDEN)
    found = ORG.listing({"main": number(1)}, "organizations", State(tmp_path), read, Clock())
    assert found.problem == f"AWS Organizations' account list could not be read. {UNKNOWN}"
    assert HIDDEN not in json.dumps(found.to_dict())


def test_a_hand_edited_problem_or_time_that_is_not_text_is_ignored(tmp_path):
    state = State(tmp_path)
    state.save_org_accounts({"read_at": 5, "tried_at": ["x"], "problem": ["x"],
                             "accounts": [active(1)]})
    fake = FakeOrg(org_of(2))
    found = ORG.listing({}, "organizations", state, reader(fake), Clock())
    # No readable read time: read again; the new list replaces the old.
    assert len(fake.calls) == 1 and found.problem is None and len(found.accounts) == 2


# ------------------------------------------------------------------ refusals in plain words

@pytest.mark.parametrize("code,said", [
    ("AccessDenied", "main account"),
    ("AccessDeniedException", "delegated administrator"),
    ("AWSOrganizationsNotInUseException", "not in an organization"),
    ("TooManyRequestsException", "within the hour"),
    ("ServiceException", "could not be read"),
])
def test_refusals_in_plain_words_never_aws_text(code, said):
    words = ORG.words(aws_error(code))
    assert said in words and HIDDEN not in words


def test_no_network_and_other_errors_in_plain_words():
    assert "network" in ORG.words(EndpointConnectionError(endpoint_url="https://example.invalid"))
    assert ORG.words(Exception(HIDDEN)) == f"AWS Organizations' account list could not be read. {UNKNOWN}"

    class Odd(Exception):
        response = "not a dict"
    assert ORG.words(Odd(HIDDEN)) == f"AWS Organizations' account list could not be read. {UNKNOWN}"
    no_code = ClientError({"Error": {"Message": HIDDEN}}, "ListAccounts")
    assert HIDDEN not in ORG.words(no_code)


# ------------------------------------------------------------------ the All accounts page and tw-s3 accounts

def test_the_page_uses_the_role_to_key_the_kept_list(tmp_path, monkeypatch):
    w = OrgWorld(tmp_path, monkeypatch, FakeOrg(org_of(3)), table={"home": number(0)})
    w.tool.page("accounts", {}, None)
    assert json.loads((tmp_path / "state" / "org-accounts.json").read_text())["via"] == w.settings.org_role_arn


def test_the_page_never_shows_terminal_codes_or_email_addresses(tmp_path, monkeypatch):
    org = FakeOrg([{"Id": number(1), "Name": f"Red{ESC}[31m", "State": "ACTIVE", "Email": "x@example.com"},
                   {"Id": number(2), "Name": f"Gone{BEL}", "State": "CLOSED"}])
    doc = OrgWorld(tmp_path, monkeypatch, org).tool.page("accounts", {}, None)
    text = json.dumps(doc, ensure_ascii=False)
    assert ESC not in text and BEL not in text and "example.com" not in text
    assert {r["key"] for r in doc["rows"]} == {"red-31m", "left-out/gone"}


def test_accounts_refresh_after_a_role_change(tmp_path, no_aws):
    fake = FakeOrg(org_of(3))
    path = settings_file(tmp_path, org_accounts_from="organizations", org_role_arn=ROLE)
    code, out, _ = run(["accounts", "--json", "--settings", path], aws=CliAws(fake))
    assert code == 0 and len(json.loads(out)["accounts"]) == 3 and len(fake.calls) == 1
    path = settings_file(tmp_path, org_accounts_from="organizations", org_role_arn=OTHER_ROLE)
    other = FakeOrg(org_of(5))
    code, out, _ = run(["accounts", "--json", "--settings", path], aws=CliAws(other))
    assert code == 0 and len(json.loads(out)["accounts"]) == 5 and len(other.calls) == 1


def test_accounts_text_strips_terminal_codes(tmp_path, no_aws):
    fake = FakeOrg([{"Id": number(1), "Name": f"Evil{ESC}]0;title{BEL}name", "State": "ACTIVE"}])
    path = settings_file(tmp_path, org_accounts_from="organizations")
    code, out, _ = run(["accounts", "--settings", path], aws=CliAws(fake))
    assert code == 0 and ESC not in out and BEL not in out and "(Evil ]0;title name)" in out


def test_accounts_refresh_refused_exits_failed_but_lists_the_table(tmp_path, no_aws):
    path = settings_file(tmp_path, org_accounts_from="organizations")
    with open(path, "a") as f:
        f.write(f'[org_accounts]\nhome = "{number(0)}"\n')
    broken = FakeOrg([], error=aws_error("AWSOrganizationsNotInUseException"))
    code, out, _ = run(["accounts", "--refresh", "--json", "--settings", path], aws=CliAws(broken))
    doc = json.loads(out)
    assert code != 0 and doc["accounts"] == [{"label": "home", "id": "[redacted]", "from": "settings"}]
    assert number(0) not in out
    assert doc["problem"].startswith("This account is not in an organization (AWS Organizations groups accounts together). ") and doc["read_at"] is None
    # Without --refresh, a kept failure is shown and the exit is fine (the page still works).
    code, out, _ = run(["accounts", "--settings", path], aws=CliAws(broken))
    assert code == 0 and "The last read failed" in out and len(broken.calls) == 1
