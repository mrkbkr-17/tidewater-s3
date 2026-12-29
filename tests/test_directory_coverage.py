"""The owners listing and the Buckets list, deeper: sorting, the
search chips, an empty account, the longest names, and damaged kept lists. Pure functions, temp state folders and
a stand-in Identity Center on made-up names; no AWS calls."""

from __future__ import annotations

import io
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from kept_people import kept as kept_list
from tidewater_s3 import cli
from tidewater_s3 import directory as D
from tidewater_s3 import owners as O
from tidewater_s3.settings import Settings
from tidewater_s3.state import State, kept_seconds
from tidewater_s3.web import CHIP_TEXT, STATUS_UNKNOWN, BucketsTool, _distinct_names, _search_bits
from tidewater_toolkit.serve import Person

NOW = datetime(2026, 12, 17, 6, 0, tzinfo=timezone.utc).timestamp()
AT = "2026-12-17T06:00:00Z"
AT_WORDS = "2026-12-17 06:00 UTC"  # AT as the Buckets line writes it
NOBODY = Person("u", "", ())
LONGEST = "a" + "b" * 61 + "c"      # 63 characters, the longest bucket name S3 allows


def labels(rows):
    return [r["label"] for r in rows]


def values(rows):
    return [r["value"] for r in rows]


def check(*buckets, skipped=0):
    return {"at": AT, "result": {"buckets": list(buckets), "unmanaged_skipped": skipped}}


def entry(name, status="ok", **more):
    return {"bucket": name, "status": status, "region": "us-east-1", "tags": {}, **more}


def world(tmp_path, last=None, directory=None, **settings):
    folder = tmp_path / "state"
    folder.mkdir(exist_ok=True)
    if last is not None:
        (folder / "last-check.json").write_text(json.dumps(last))
    if directory is not None:
        (folder / D.DIRECTORY_FILE).write_text(json.dumps(directory))
    s = Settings(state_dir=str(folder), **settings)
    return BucketsTool(s, None, State(str(folder), clock=lambda: NOW), clock=lambda: NOW)


def buckets_page(tool):
    return tool.page("buckets", {}, NOBODY)


# ------------------------------------------------------------------ person_slug: every kind of name

@pytest.mark.parametrize("name, slug", [
    ("Ana García", "ana-garcia"), ("Émile Roy", "emile-roy"), ("Zoë O'Neil", "zoe-o-neil"),
    ("ÅSA LUNDQVIST", "asa-lundqvist"), ("Jean-Luc  Picard", "jean-luc-picard"), ("  ana   ruiz  ", "ana-ruiz"),
    ("Data_Platform", "data-platform"), ("ops@team", "ops"), ("ana.ruiz@example.com", "ana-ruiz"), ("--ops--", "ops"), ("2nd Floor IT", "nd-floor-it"),
    ("Maximiliana Alexandrovna Konstantinopoulou", "maximiliana-alexandr"),
    ("Alexandrovna-Konstantinopoulou", "alexandrovna-konstan"),
    ("abcdefghijklmnopqrs-tuvw", "abcdefghijklmnopqrs"),     # cut at 20 never ends on a hyphen
    ("Ab", "ab"),
])
def test_person_slug_reads_every_kind_of_name(name, slug):
    assert O.person_slug(name) == slug
    assert 2 <= len(slug) <= O.MAX_SLUG


@pytest.mark.parametrize("name", ["", None, "x", "42", "4242 99", "李雷", "Ωμέγα", "---", "!!", "é"])
def test_names_that_make_no_slug_are_none(name):
    assert O.person_slug(name) is None


# ------------------------------------------------------------------ the owner list: sorting

def test_owners_sort_by_name_ignoring_case_and_accents_with_you_first():
    s = Settings(owner_people={"zed": "Zed", "emile": "Émile", "adam": "adam", "bea": "Bea"},
                 owner_groups={"data": "data team"})
    rows = O.known_owners(s, None, "Zed", "id-1")
    assert values(rows) == ["zed", "adam", "bea", "data", "emile"]
    assert rows[0]["you"] and rows[0]["label"].startswith("Zed (you)")
    assert [r["you"] for r in rows[1:]] == [False] * 4


def test_owners_with_the_same_label_sort_by_slug():
    rows = O.known_owners(Settings(), check(entry("b2", owner="ops"), entry("b1", owner="ab"), entry("b3", owner="ab")))
    assert values(rows) == ["ab", "ops"] and labels(rows) == ["ab · 2 buckets", "ops · 1 bucket"]


def test_a_long_owner_list_comes_back_in_order():
    people = {f"p{i:03d}": f"Person {i:03d}" for i in range(400, 0, -1)}
    rows = O.known_owners(Settings(owner_people=people))
    assert len(rows) == 400 and values(rows) == sorted(people)


def test_sort_key_folds_accents_and_case():
    assert O.sort_key("Émile") == O.sort_key("emile") == "emile"
    assert sorted(["Zed", "Émile", "anna", "Ölaf"], key=O.sort_key) == ["anna", "Émile", "Ölaf", "Zed"]


# ------------------------------------------------------------------ the owner list: what it takes from where

def test_an_empty_account_has_no_owners():
    assert O.known_owners(Settings()) == []
    assert O.known_owners(Settings(), check()) == []
    assert O.known_owners(Settings(), {"at": AT, "result": None}) == []
    assert O.known_owners(Settings(), None, "", "") == []


def test_owners_from_buckets_can_be_switched_off():
    last = check(entry("b", owner="ops"))
    assert values(O.known_owners(Settings(), last)) == ["ops"]
    assert O.known_owners(Settings(owners_from_buckets=False), last) == []


@pytest.mark.parametrize("owner", ["a" * 21, "a", "Ops", "ops_team", "-ops", "ops-", "1ops", "", None, 5, ["ops"]])
def test_owner_tags_a_form_would_refuse_are_not_offered(owner):
    # An Owner tag set by hand to something the form refuses: picking it would only be refused.
    assert O.owner_counts(check(entry("b", owner=owner), entry("c", owner="ops"))) == {"ops": 1}


def test_the_longest_owner_a_form_takes_is_offered():
    longest = "a" * 20
    rows = O.known_owners(Settings(), check(entry("b", owner=longest)))
    assert values(rows) == [longest] and rows[0]["label"] == f"{longest} · 1 bucket"


@pytest.mark.parametrize("last", [
    None, {}, {"result": None}, {"result": []}, {"result": {"buckets": None}}, {"result": {"buckets": "x"}},
    {"result": {"buckets": ["x", 3, None]}}, "text", 7,
])
def test_owner_counts_read_damaged_checks_as_none(last):
    assert O.owner_counts(last) == {}


@pytest.mark.parametrize("directory", [
    {"people": ["ana"], "groups": "ops"}, {"people": {"ana": None, 3: "Three"}, "groups": {"ops": ["x"]}},
    {"people": None}, {}, "text", ["x"],
])
def test_damaged_directory_tables_are_left_out_not_a_crash(directory):
    s = Settings(owner_groups={"ops": "Operations"})
    assert values(O.known_owners(s, None, "Ana", "id-1", directory=directory)) == ["ana", "ops"]
    assert O.owner_names(s, directory) == {"ops": "Operations"}


def test_damaged_fingerprints_do_not_hide_you():
    d = kept_list(("Ana Ruiz", "ana.ruiz"))
    for keys in ("x", [["x"]], None):
        d["people"][0]["keys"] = keys
        [row] = O.known_owners(Settings(), None, "Ana Ruiz", "ana.ruiz", directory=d)
        assert row["value"] == "ana-ruiz" and row["you"]


def test_settings_win_over_the_directory_and_a_blank_name_does_not():
    d = kept_list(("Ana Ruiz", "ana.ruiz"), ("Lee Park", "lee"), groups={"ops": "Ops team"})
    s = Settings(owner_people={"ana-ruiz": "Ana R.", "lee": "   "}, owner_groups={"ops": "Operations"})
    rows = {r["value"]: r["label"] for r in O.known_owners(s, None, directory=d)}
    assert rows == {"ana-ruiz": "Ana R. (ana.ruiz) · person", "lee": "Lee Park (lee) · person", "ops": "Operations · group · ops"}
    assert O.owner_names(s, d) == {"ana-ruiz": "Ana R. (ana.ruiz)", "lee": "Lee Park (lee)", "ops": "Operations"}


def test_you_with_a_long_or_accented_name():
    rows = O.known_owners(Settings(), None, "Maximiliana Alexandrovna Konstantinopoulou", "id-9")
    assert rows == [{"value": "maximiliana-alexandr", "kind": "person", "buckets": 0, "you": True,
                     "label": "Maximiliana Alexandrovna Konstantinopoulou (you) · person · maximiliana-alexandr"}]
    assert values(O.known_owners(Settings(), None, "Zoë O'Neil", "id-9")) == ["zoe-o-neil"]
    # A name that makes no slug, and the local person, add nobody.
    assert O.known_owners(Settings(), None, "李雷", "id-9") == []
    assert O.known_owners(Settings(), None, "Ana", "local") == []


def test_you_found_by_name_in_any_case_is_one_row():
    s = Settings(owner_people={"ana": "Ana Ruiz"})
    rows = O.known_owners(s, check(entry("b", owner="ana")), "ANA RUIZ", "id-1")
    assert rows == [{"value": "ana", "label": "Ana Ruiz (you) · person · ana · 1 bucket", "kind": "person",
                     "buckets": 1, "you": True}]


# ------------------------------------------------------------------ the directory: slugs, sorting, long names

def test_slugs_for_numbers_duplicates_even_at_the_longest():
    longest = "Abcdefghij Klmnopqrst"       # makes a 20-character slug
    out = D.slugs_for([longest] * 12, set())
    assert list(out)[:3] == ["abcdefghij-klmnopqrs", "abcdefghij-klmnopq-2", "abcdefghij-klmnopq-3"]
    assert list(out)[-1] == "abcdefghij-klmnop-12"
    assert all(len(s) <= 20 and O.person_slug(s) == s for s in out)


def test_slugs_for_skip_taken_and_names_without_a_slug():
    out = D.slugs_for(["Ops", "李雷", "Ops", "42"], {"ops", "ops-2"})
    assert out == {"ops-3": "Ops", "ops-4": "Ops"}


def test_display_names_are_cut_and_cleaned():
    assert D._plain("A" * 200) == "A" * 80
    assert D._plain("  Ana\t\nRuiz  ") == "Ana Ruiz"
    assert D._plain("<i>Zed</i>\x07 Q") == "Zed Q"


class Pages:
    def __init__(self, pages):
        self.pages = pages

    def paginate(self, **kw):
        return self.pages


class Store:
    """An identitystore / sso-admin stand-in with made-up users and groups."""

    def __init__(self, users, groups):
        self.users, self.groups = users, groups

    def get_paginator(self, name):
        return Pages({"list_instances": [{"Instances": [{"IdentityStoreId": "d-1234567890"}]}],
                      "list_users": [{"Users": self.users[i:i + 2]} for i in range(0, len(self.users), 2)] or [{}],
                      "list_groups": [{"Groups": self.groups}]}[name])


def read(users, groups=()):
    store = Store(list(users), list(groups))
    return D.read_identity_center(lambda service: store)


def test_an_empty_directory_reads_as_empty_lists():
    out = read([])
    assert out["people"] == [] and out["groups"] == {} and out["cut"] is False and out["store"] == "d-1234567890"


def test_directory_sorts_people_and_groups_by_name_in_any_case():
    users = [{"UserName": u, "DisplayName": n, "UserId": u} for u, n in
             [("z", "zed quinn"), ("a", "Ana Ruiz"), ("b", "ben okafor"), ("e", "Émile Roy")]]
    out = read(users, [{"DisplayName": "sales", "GroupId": "g-1"}, {"DisplayName": "Finance", "GroupId": "g-2"}])
    assert [p["name"] for p in out["people"]] == ["Ana Ruiz", "ben okafor", "Émile Roy", "zed quinn"]
    assert list(out["groups"]) == ["finance", "sales"]


def test_directory_long_names_are_cut():
    long = "Maximiliana Alexandrovna Konstantinopoulou the Third of Many Names and Even More Words Here"
    users = [{"UserName": f"u{i}", "DisplayName": long, "UserId": f"u{i}"} for i in range(3)]
    out = read(users)
    assert [(p["name"], p["sign_in"]) for p in out["people"]] == [(long[:80].strip(), f"u{i}") for i in range(3)]


def test_a_group_keeps_its_slug_beside_a_person_of_that_name():
    out = read([{"UserName": "u", "DisplayName": "Finance", "UserId": "u"}],
               [{"DisplayName": "Finance", "GroupId": "g"}])
    assert out["groups"] == {"finance": "Finance"} and [p["tag"] for p in out["people"]] == ["finance"]


def test_directory_entries_without_a_name_are_left_out():
    out = read([{"UserName": "", "UserId": "u1"}, {"UserName": "x", "DisplayName": "<b></b>", "UserId": "u2"}],
               [{"DisplayName": "", "GroupId": "g"}, {"GroupId": "g2"}])
    assert [(p["name"], p["sign_in"], p["tag"]) for p in out["people"]] == [("", "x", "")] and out["groups"] == {}
    assert O.known_owners(Settings(), None, directory=out) == []       # no name and no tag: in Who only


def test_a_big_directory_is_cut_and_says_so(monkeypatch):
    monkeypatch.setattr(D, "MAX_ENTRIES", 5)
    users = [{"UserName": f"u{i}", "DisplayName": f"Person {chr(97 + i)}", "UserId": f"u{i}"} for i in range(10)]
    out = read(users, [{"DisplayName": "Ops", "GroupId": "g"}])
    assert out["cut"] is True and len(out["people"]) + len(out["groups"]) <= 5 and out["groups"] == {"ops": "Ops"}


# ------------------------------------------------------------------ tw-s3 owners: listing

def owners_cli(tmp_path, *args, settings="", last=None, directory=None):
    folder = tmp_path / "state"
    folder.mkdir(exist_ok=True)
    if last is not None:
        (folder / "last-check.json").write_text(json.dumps(last))
    if directory is not None:
        (folder / D.DIRECTORY_FILE).write_text(json.dumps(directory))
    toml = tmp_path / "s.toml"
    toml.write_text(f'state_dir = "{folder}"\n{settings}')
    out = io.StringIO()
    code = cli.main(["owners", "--settings", str(toml), *args], out=out)
    return code, out.getvalue()


def test_cli_owners_on_an_empty_account(tmp_path):
    code, text = owners_cli(tmp_path)
    assert code == 0 and text.startswith("No known owners yet")
    assert owners_cli(tmp_path, "--json") == (0, "[]\n")
    code, text = owners_cli(tmp_path, last=check())
    assert code == 0 and text.startswith("No known owners yet")


def test_cli_owners_lists_sorted_aligned_rows(tmp_path):
    settings = '[owner_people]\nemile = "Émile Roy"\nzed = "Zed"\n[owner_groups]\n"data-platform-team1" = "Data"\n'
    last = check(entry("b", owner="a" * 20), entry("c", owner="a" * 30), entry("d", owner="zed"))
    code, text = owners_cli(tmp_path, settings=settings, last=last)
    lines = text.splitlines()
    assert code == 0 and [line.split()[0] for line in lines] == ["a" * 20, "data-platform-team1", "emile", "zed"]
    assert all(line[20:22] == "  " and line[22] != " " for line in lines)     # one column, even for the longest slug
    assert lines[-1].endswith("Zed · person · zed · 1 bucket")
    code, text = owners_cli(tmp_path, "--json", settings=settings, last=last)
    assert [r["value"] for r in json.loads(text)] == ["a" * 20, "data-platform-team1", "emile", "zed"]


@pytest.mark.parametrize("directory", [{"at": AT, "people": ["x"], "groups": {"ops": 3}}, "oops", [1], {"at": 5}])
def test_cli_owners_reads_past_a_damaged_kept_directory(tmp_path, directory):
    code, text = owners_cli(tmp_path, settings='owner_directory = "identity-center"\n',
                            last=check(entry("b", owner="ops")), directory=directory)
    assert code == 0 and text.splitlines()[-1] == f"{'ops':<20}  ops · 1 bucket"


def test_cli_owners_names_a_failed_read_and_lists_the_kept_one(tmp_path):
    kept = {**kept_list(("Ana Ruiz", "ana.ruiz")), "at": AT, "tried": AT,
            "error": "could not read Identity Center", "why": "AWS was busy."}
    code, text = owners_cli(tmp_path, settings='owner_directory = "identity-center"\n', directory=kept)
    assert code == 0 and text.splitlines() == [
        f"Note: could not read Identity Center; showing the list from {AT_WORDS}. AWS was busy.",
        f"{'ana-ruiz':<20}  Ana Ruiz (ana.ruiz) · person"]


# ------------------------------------------------------------------ the Buckets list: empty account, no check

def test_buckets_list_before_any_check(tmp_path):
    page = buckets_page(world(tmp_path))
    assert page["rows"] == [] and page["empty"].startswith("Waiting for the first check")
    assert "No check has run yet" in page["line"]
    assert page["filters"][0]["values"] == list(CHIP_TEXT.values())


@pytest.mark.parametrize("skipped, words", [(0, "no other buckets in the account"),
                                            (1, ("Tidewater doesn't manage 1 other bucket in this account, "
                                                 "so it doesn't check it")),
                                            (7, "Tidewater doesn't manage 7 other buckets in this account, so it doesn't check them"),
                                            ("x", "no other buckets in the account"),
                                            (-3, "no other buckets in the account")])
def test_buckets_list_on_an_empty_account(tmp_path, skipped, words):
    page = buckets_page(world(tmp_path, check(skipped=skipped)))
    assert page["rows"] == [] and page["line"] == f"As of the check at {AT_WORDS}; {words}."
    assert page["actions"][0]["key"] == "new"


def test_buckets_list_after_a_failed_check(tmp_path):
    page = buckets_page(world(tmp_path, {"at": AT, "result": None, "error": "AccessDenied"}))
    assert page["rows"] == [] and "As of the check" not in page["line"]


# ------------------------------------------------------------------ the Buckets list: sorting and long names

def test_buckets_list_sorts_by_name(tmp_path):
    names = ["zeta-logs", LONGEST, "alpha.reports", "m-1", "alpha-reports"]
    page = buckets_page(world(tmp_path, check(*(entry(n) for n in names))))
    assert [r["key"] for r in page["rows"]] == sorted(names)


def test_buckets_list_keeps_the_longest_names_whole(tmp_path):
    description = "D" * 256                                  # the longest tag value AWS takes
    tool = world(tmp_path, check(entry(LONGEST, owner="a" * 20, description=description, environment="prod",
                                       region="ap-southeast-2", tags={"k" * 128: "v" * 256})))
    row = buckets_page(tool)["rows"][0]
    assert row["key"] == row["title"] == LONGEST and row["open"] == f"/v1/pages/buckets/{LONGEST}"
    assert row["line"] == description and row["rich"]["facets"] == ["owner", "environment", "region"] and row["tags"] == {"k" * 128: "v" * 256}
    assert row["facets"] == {"region": "ap-southeast-2", "environment": "prod", "owner": "a" * 20}


def test_a_dotted_bucket_name_opens_its_page(tmp_path):
    row = buckets_page(world(tmp_path, check(entry("logs.example.v2"))))["rows"][0]
    assert row["open"] == "/v1/pages/buckets/logs.example.v2"


# ------------------------------------------------------------------ the Buckets list: chips

def test_every_status_reads_in_words_and_an_unknown_one_can_be_picked(tmp_path):
    last = check(entry("a", "ok"), entry("b", "differs"), entry("c", "missing"), entry("d", "unreadable"),
                 entry("e", "weird"), entry("f", None), {"bucket": "g"})
    page = buckets_page(world(tmp_path, last))
    by = {r["key"]: r for r in page["rows"]}
    assert [by[k]["status"] for k in "abcd"] == list(CHIP_TEXT.values())[:4]
    assert by["e"]["status"] == by["f"]["status"] == by["g"]["status"] == STATUS_UNKNOWN
    assert by["e"]["tone"] == "attention" and "action" not in by["e"] and "action" in by["b"]
    statuses = page["filters"][0]["values"]
    assert statuses == [*CHIP_TEXT.values(), STATUS_UNKNOWN]
    assert {r["status"] for r in page["rows"]} <= set(statuses)


def test_the_unknown_status_chip_only_when_a_row_has_it(tmp_path):
    assert buckets_page(world(tmp_path, check(entry("a"))))["filters"][0]["values"] == list(CHIP_TEXT.values())


def test_the_environment_chip_lists_settings_first_then_any_a_bucket_has(tmp_path):
    last = check(entry("a", environment="prod"), entry("b", environment="Staging"), entry("c", environment="edge"),
                 entry("d", environment="staging"), entry("e"), entry("f", environment=7))
    page = buckets_page(world(tmp_path, last))
    chip = page["filters"][1]
    assert chip["values"] == ["dev", "qa", "prod", "edge", "Staging", "staging"]
    assert {r["facets"]["environment"] for r in page["rows"] if "environment" in r.get("facets", {})} <= set(chip["values"])


def test_the_environment_chip_with_no_environments_in_the_settings(tmp_path):
    tool = world(tmp_path, check(entry("a", environment="dev")))
    tool.s = Settings(state_dir=tool.s.state_dir, environments=())
    chip = buckets_page(tool)["filters"][1]
    assert chip == {"key": "environment", "label": "Environment", "values": ["dev"]}
    tool = world(tmp_path, check())
    tool.s = Settings(state_dir=tool.s.state_dir, environments=())
    assert buckets_page(tool)["filters"][1] == {"key": "environment", "label": "Environment"}


def test_two_owners_with_the_same_name_stay_apart_in_the_owner_chip(tmp_path):
    last = check(entry("a", owner="ana"), entry("b", owner="ana-ruiz"), entry("c", owner="ops"), entry("d", owner="x1"))
    tool = world(tmp_path, last, owner_people={"ana": "Ana Ruiz"}, owner_groups={"ops": "Operations"},
                 owner_directory="identity-center",
                 directory={"at": AT, **kept_list(("ana ruiz", "ana.ruiz"))})
    rows = {r["key"]: r for r in buckets_page(tool)["rows"]}
    assert rows["a"]["facets"]["owner"] == "Ana Ruiz" and rows["a"]["rich"]["facets"] == ["owner", "region"]
    assert rows["b"]["facets"]["owner"] == "ana ruiz (ana.ruiz)" and rows["b"]["words"] == "ana-ruiz"
    assert rows["c"]["facets"]["owner"] == "Operations" and rows["d"]["facets"]["owner"] == "x1"


def test_distinct_names():
    assert _distinct_names({}) == {}
    assert _distinct_names({"a": "Data", "b": "data", "c": "Ops"}) == {"a": "Data (a)", "b": "data (b)", "c": "Ops"}
    # A name that is its own slug needs nothing beside it.
    assert _distinct_names({"ops": "ops", "ops-team": "ops"}) == {"ops": "ops", "ops-team": "ops (ops-team)"}


def test_a_damaged_time_is_none_not_a_crash():
    assert kept_seconds("yesterday") is None and kept_seconds(AT) > 0


def test_search_bits_leave_out_values_of_the_wrong_kind():
    assert _search_bits({"bucket": "b", "owner": 3, "region": None, "environment": [], "description": 5,
                         "tags": ["x"]}, {}) == {}


def test_the_region_shown_only_when_it_is_text(tmp_path):
    row = buckets_page(world(tmp_path, check(entry("a", region=5))))["rows"][0]
    assert "details" not in row and "facets" not in row


# ------------------------------------------------------------------ All accounts

def accounts_tool(tmp_path, accounts, found, monkeypatch):
    tool = world(tmp_path)
    tool.s = Settings(state_dir=tool.s.state_dir, org_accounts=accounts, role_name="example-role")
    monkeypatch.setattr(tool, "_inventory", lambda label, number=None: found[label])
    return tool


@pytest.mark.parametrize("n, words", [(1, "1 account"), (2, "2 accounts")])
def test_all_accounts_counts_in_words(tmp_path, monkeypatch, n, words):
    accounts = {"east": "1" * 12, "west": "2" * 12}
    accounts = dict(list(accounts.items())[:n])
    tool = accounts_tool(tmp_path, accounts, {"east": [], "west": "Could not switch."}, monkeypatch)
    page = tool._accounts()
    assert page["line"].startswith(f"The buckets in {words}, read from AWS just now; 1 account could not be read." if n == 2 else
                                   f"The buckets in {words}, read from AWS just now. Open")


def test_all_accounts_rows_empty_failed_and_long_names(tmp_path, monkeypatch):
    found = {"east": [{"name": LONGEST, "region": "eu-west-1"}, {"name": "b", "region": ""}], "empty": [], "gone": "Could not switch."}
    tool = accounts_tool(tmp_path, {"east": "1" * 12, "empty": "2" * 12, "gone": "3" * 12}, found, monkeypatch)
    rows = tool._accounts()["rows"]
    assert [r["key"] for r in rows] == [f"east/{LONGEST}", "east/b", "empty", "gone"]
    assert rows[0]["open"] == f"/v1/pages/buckets/{LONGEST}?account=east" and rows[0]["details"] == "eu-west-1"
    assert rows[2]["status"] == "No buckets" and rows[3]["tone"] == "broken"
