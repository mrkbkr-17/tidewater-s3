"""People are shown and saved by their sign-in name (owners.shown_name): namesakes, sign-in names that make one tag,
addresses, a person and a group of one name, a list that changed after the form was opened, and hostile names. Offline:
the sample account and a stand-in Identity Center with made-up people."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timezone

import pytest
from kept_people import kept, who
from tidewater_s3 import directory as D
from tidewater_s3 import owners as O
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings
from tidewater_s3.state import State
from tidewater_s3.web import BucketsTool, SignedPerson
from tidewater_toolkit.serve import Person

NOW = datetime(2026, 12, 29, 15, 0, tzinfo=timezone.utc)
SAM = SignedPerson("sam.rivera" + "@" + "example.com", "Samantha Rivera", (), role="admin", short_name="sam.rivera")
AT, ORG = "@" + "example.com", "@" + "example.org"


class Ids:
    """Identity Center with the people given now: change .people to change the directory."""

    def __init__(self, *people, groups=()):
        self.people, self.groups = list(people), list(groups)

    def get_paginator(self, name):
        pages = {"list_users": [{"Users": [{"DisplayName": n, "UserName": u, "UserId": f"id-of-{u}"} for n, u in self.people]}],
                 "list_groups": [{"Groups": [{"DisplayName": g, "GroupId": f"id-of-{g}"} for g in self.groups]}]}[name]
        return type("Pages", (), {"paginate": lambda self, **kw: pages})()


@pytest.fixture
def tool(tmp_path, monkeypatch):
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path / "state")
    t = BucketsTool(sm.settings, sm.aws, sm.state, clock=lambda: NOW.timestamp())
    t.sm = sm
    yield t
    sm.close()


def listed(tool, monkeypatch, *people, groups=()):
    """The tool with the Owner list on and these people in it; the settings name nobody."""
    ids = Ids(*people, groups=groups)
    tool.s = replace(tool.s, owner_people={}, owner_groups={}, identity_store_id="d-1234567890")
    real = tool.aws.client
    monkeypatch.setattr(tool.aws, "client", lambda service, region=None: ids if service == "identitystore" else real(service, region))
    monkeypatch.setattr(D, "refresh", lambda s, state, client_for=None, force=False: D.cached(state))
    tool.state._write(D.DIRECTORY_FILE, {**D.read_identity_center(lambda service: ids, "d-1234567890"), "at": "2026-12-29T15:00:00Z"})
    return ids


def owner_field(tool, person=SAM, form="s3_bucket"):
    return next(f for f in tool.form(form, {}, person)["fields"] if f["key"] == "owner")


def a_bucket(tool, start="crm-prod-use1"):
    return next(n for n in tool.sm.aws.world.buckets if n.startswith(start))


def give(tool, pick, bucket=None, level="read"):
    return tool.plan({"action": "grant", "bucket": bucket or a_bucket(tool), "fields": {"who": pick, "level": level}}, SAM)["plan"]


# ------------------------------------------------------------ the one function

@pytest.mark.parametrize("name, sign_in, you, shown", [
    ("Ana Ruiz", "ana.r", False, "Ana Ruiz (ana.r)"), ("Samantha Rivera", "sam-rivera", True, "Samantha Rivera (sam-rivera, you)"),
    ("", "ana.r", False, "ana.r"), ("ana.r", "ana.r", False, "ana.r"), ("Ana.R", "ana.r", True, "Ana.R (you)"),
    ("Ana Ruiz", "", False, "Ana Ruiz"), ("Ana Ruiz", "", True, "Ana Ruiz (you)")])
def test_the_shown_name(name, sign_in, you, shown):
    assert O.shown_name(name, sign_in, you=you) == shown


def test_an_address_shows_its_start_unless_two_people_share_it():
    def shown(*people):
        return [O.shown_name(p["name"], p["sign_in"]) for p in kept(*people)["people"]]
    assert shown(("Ana Ruiz", "ana.r" + AT)) == ["Ana Ruiz (ana.r)"]
    two = shown(("Ana Ruiz", "ana.r" + AT), ("Ann Reed", "Ana.R" + ORG), ("Ben Okafor", "ben" + AT))
    assert two == [f"Ana Ruiz (ana.r{AT})", f"Ann Reed (Ana.R{ORG})", "Ben Okafor (ben)"]
    # An address and a plain sign-in name with the same start are told apart too.
    assert shown(("Ana Ruiz", "ana.r" + AT), ("Ann Reed", "ana.r")) == [f"Ana Ruiz (ana.r{AT})", "Ann Reed (ana.r)"]


# ------------------------------------------------------------ namesakes, in both orders, and after one left

@pytest.mark.parametrize("order", [1, -1])
def test_two_anas_each_get_their_own_tag_and_their_own_access(tool, monkeypatch, order):
    ids = listed(tool, monkeypatch, *[("Ana Ruiz", "ana.r"), ("Ana Ruiz", "aruiz2")][::order])
    offered = {c["value"]: c["label"] for c in owner_field(tool)["choices"]}
    assert offered["ana-r"].startswith("Ana Ruiz (ana.r) · person") and offered["aruiz2"].startswith("Ana Ruiz (aruiz2) · person")
    for sign_in in ("ana.r", "aruiz2"):
        plan = give(tool, who(sign_in))
        assert plan["request"]["principal"].endswith(f":{sign_in}")
        assert f"Ana Ruiz ({sign_in}) can list and read objects, in the whole bucket." in plan["notes"]
    with pytest.raises(PlanRefused, match="(?i)more than one person"):
        give(tool, "Ana Ruiz")
    # The first one leaves after the form was opened: her row gives nobody else, and the other row is still hers.
    ids.people = [("Ana Ruiz", "aruiz2")]
    with pytest.raises(PlanRefused, match="(?i)no one in Identity Center"):
        give(tool, who("ana.r"))
    assert give(tool, who("aruiz2"))["request"]["principal"].endswith(":aruiz2")


def test_a_new_person_does_not_take_a_picked_row(tool, monkeypatch):
    ids = listed(tool, monkeypatch, ("Ben Okafor", "ben"), ("Chen Li", "chen.li"))
    ids.people = [("Aaron Ito", "aaron"), ("Ben Okafor", "aben"), ("Chen Li", "chen.li"), ("Ben Okafor", "ben")]
    assert give(tool, who("ben"))["request"]["principal"].endswith(":ben")


# ------------------------------------------------------------ one tag for two

SAME = [(("Ana Ruiz", "ana.r"), ("Ann Reed", "ana_r")), (("Ana Ruiz", "ana.r" + AT), ("Ann Reed", "ana.r" + ORG))]


@pytest.mark.parametrize("people", SAME)
def test_two_people_with_one_tag_are_two_rows_that_save_it_and_no_page_guesses(tool, monkeypatch, people):
    listed(tool, monkeypatch, *people)
    rows = [c for c in owner_field(tool)["choices"] if c["label"].startswith(("Ana Ruiz", "Ann Reed"))]
    assert len({c["value"] for c in rows}) == 2 and [O.picked_tag(c["value"]) for c in rows] == ["ana-r", "ana-r"]
    name = a_bucket(tool)
    for row in rows:
        plan = tool.plan({"action": "change", "bucket": name, "fields": {"owner": row["value"]}}, SAM)["plan"]
        [tags] = [c["parameters"]["Tagging"]["TagSet"] for c in plan["calls"] if c["operation"] == "PutBucketTagging"]
        assert {t["Key"]: t["Value"] for t in tags}["Owner"] == "ana-r"
        assert any(" to ana-r. The Owner tag will say ana-r." in n for n in plan["notes"])
        assert "--" not in json.dumps(plan["request"])
    assert "ana-r" not in tool._owner_names()


def test_a_picked_row_never_reaches_a_new_buckets_name_or_tags(tool, monkeypatch):
    listed(tool, monkeypatch, *SAME[0])
    row = next(c for c in owner_field(tool)["choices"] if c["label"].startswith("Ana Ruiz"))
    tag = row["value"]
    got = O.read_pick({"owner": tag, "name": f"{tag}-dev-use1-ab12", "tags": [{"key": "Owner", "value": tag}], "days": 3})
    assert got == {"owner": "ana-r", "name": "ana-r-dev-use1-ab12", "tags": [{"key": "Owner", "value": "ana-r"}], "days": 3}
    plain = {"owner": "ana-r", "name": "x--0a1b2c3d"}
    assert O.read_pick(plain) is plain


def test_a_person_and_a_group_of_one_name(tool, monkeypatch):
    listed(tool, monkeypatch, ("Finance", "finance"), groups=["Finance"])
    rows = [c["label"] for c in owner_field(tool)["choices"] if c["label"].startswith("Finance")]
    assert sorted(rows) == ["Finance · group · finance", "Finance · person"]
    assert "finance" not in tool._owner_names()
    assert give(tool, who("finance"))["request"]["principal"].endswith(":finance")


# ------------------------------------------------------------ you, with the list on and off

def test_you_with_the_list_on_and_off(tool, monkeypatch):
    listed(tool, monkeypatch, ("Samantha Rivera", "sam.rivera" + AT), ("Samantha Rivera", "srivera"))
    f = owner_field(tool)
    assert f["default"] == "sam-rivera" and f["choices"][0]["label"].startswith("Samantha Rivera (sam.rivera, you) · person")
    tool.s = replace(tool.s, owner_directory="")
    f = owner_field(tool)
    assert f["default"] == "sam-rivera" and f["choices"][0]["label"].startswith("Samantha Rivera (sam.rivera, you) · person")
    f = owner_field(tool, Person("u-1", "Samantha Rivera", ()))          # a console that sends no sign-in name: as before
    assert f["default"] == "samantha-rivera" and f["choices"][0]["label"].startswith("Samantha Rivera (you) · person")


def test_a_sign_in_name_that_makes_no_tag_falls_back_to_the_name():
    people = kept(("Ana Ruiz", "10442"), ("Ben Okafor", "李雷"), ("", "77"))["people"]
    assert {p["sign_in"]: p["tag"] for p in people} == {"10442": "ana-ruiz", "李雷": "ben-okafor", "77": ""}


def test_owner_stands_right_under_project_and_is_filled_in(tool):
    me = SignedPerson("sam-rivera", "Samantha Rivera", (), role="admin", short_name="sam-rivera")
    fields = tool.form("s3_bucket", {}, me)["fields"]
    keys = [f["key"] for f in fields]
    owner = fields[keys.index("owner")]
    assert keys.index("owner") == keys.index("project") + 1 and "row" not in owner and not owner.get("more")
    assert owner["default"] == "sam-rivera"


# ------------------------------------------------------------ an own-key bucket, the kept file, hostile names

def test_an_own_key_bucket_names_the_person_in_the_key_line(tool, monkeypatch):
    listed(tool, monkeypatch, ("Ana Ruiz", "ana.r"))
    notes = give(tool, who("ana.r"), a_bucket(tool, "ledger-prod-use1-"))["notes"]
    assert any("the key's policy gets one statement for Ana Ruiz (ana.r), usable only through S3" in n for n in notes)


def test_an_older_kept_file_is_read_again(tmp_path):
    state = State(tmp_path, clock=lambda: NOW.timestamp())
    state._write(D.DIRECTORY_FILE, {"at": "2026-12-29T14:59:00Z", "people": {"ana-ruiz": "Ana Ruiz"}, "groups": {}, "match": {}})
    assert D.cached(state) is None
    on = Settings(state_dir=str(tmp_path), owner_directory="identity-center", identity_store_id="d-1234567890")
    assert [p["sign_in"] for p in D.refresh(on, state, lambda service: Ids(("Ana Ruiz", "ana.r")))["people"]] == ["ana.r"]


@pytest.mark.parametrize("sign_in", ["*", "ana*", "ana?", "<b>ana</b>", "ana ruiz", "a\u202ena"])
def test_a_hostile_sign_in_name_is_no_markup_and_no_wildcard(tool, monkeypatch, sign_in):
    listed(tool, monkeypatch, ("<img src=x> Eve *", sign_in))
    form = json.dumps(tool.form("s3_bucket", {}, SAM), ensure_ascii=False)
    assert "<img" not in form and "<b>" not in form and "\u202e" not in form
    with pytest.raises(PlanRefused):
        give(tool, who(sign_in))                                          # never a statement for *:ana*


def test_a_hostile_display_name_is_only_words(tool, monkeypatch):
    listed(tool, monkeypatch, ("<script>x</script> * ? Ana", "ana.r"))
    plan = give(tool, who("ana.r"))
    [policy] = [c["parameters"]["Policy"] for c in plan["calls"] if c["operation"] == "PutBucketPolicy"]
    policy = policy if isinstance(policy, str) else json.dumps(policy)
    assert "*:ana.r" in policy and "Ana" not in policy and "<script" not in json.dumps(plan)
