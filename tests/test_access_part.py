"""The Access card as one part, `access`: one row for each grant with its level as a
list, one line on public access, and what the list does not show. The facts an older console draws are in
test_access_card.py. Offline: made-up readings, and the sample account."""

from __future__ import annotations

import json

import pytest

from schema_check import against
from test_access_card import ME, NO_INSIDE, NO_OUTSIDE, OTHER, ROLE, SSO, entry, reading
from test_access_tab import PERSON, add, apply, card, kms_bucket, plain, sample, tool  # noqa: F401
from kept_people import who as who_is
from tidewater_s3 import access_card as CARD
from tidewater_s3 import web
from tidewater_s3.grants import Grant

NOT_PUBLIC = "Not public. This bucket's own settings don't share it with anyone outside your AWS account."


def texts(doc, items=(), asked=True, points=(), rest=()):
    more = CARD.more_part(items, ME, doc, asked, list(points), list(rest))
    assert more["title"] == "What this list doesn't show"
    return {i["title"]: i["text"] for i in more["items"]}


# ------------------------------------------------------------ public access: one line, never more than was read

def test_closed():
    part = CARD.public_part([Grant.parse(SSO, "read")], ME, reading())
    assert (part["state"], part["line"]) == ("closed", NOT_PUBLIC)
    assert CARD.OFF_BASIS in part["details"]


def test_public_says_so_and_names_the_rule_under_details():
    doc = reading([entry("policy", "anyone", public=True)], public="not fully blocked",
                  off=["BlockPublicAcls", "IgnorePublicAcls", "BlockPublicPolicy", "RestrictPublicBuckets"])
    part = CARD.public_part([], ME, doc)
    assert (part["state"], part["line"]) == ("open", "Public. Anyone on the internet can open this bucket.")
    assert any("anyone can read on all objects" in d for d in part["details"])
    assert "other accounts can too" in texts(doc)["Access from other AWS accounts"]


@pytest.mark.parametrize("items,entries", [
    ([], [entry("policy", f"arn:aws:iam::{OTHER}:role/partner")]),
    ([Grant.parse(f"arn:aws:iam::{OTHER}:role/partner", "read")], []),
])
def test_shared_with_another_account(items, entries):
    doc = reading(entries)
    part = CARD.public_part(items, ME, doc)
    assert (part["state"], part["line"]) == ("open", f"Not public. It is shared outside your AWS account, with AWS account {OTHER}.")
    assert f"It is shared outside your AWS account, with AWS account {OTHER}." in texts(doc, items)["Access from other AWS accounts"]


def test_shared_and_not_all_known_says_both():
    line = CARD.public_part([], ME, reading([entry("policy", f"arn:aws:iam::{OTHER}:role/partner"),
                                             entry("access-points", "access points of this account")]))["line"]
    assert line == (f"Not public. It is shared outside your AWS account, with AWS account {OTHER}. Whether anyone else outside it can "
                    "open this bucket is not known: it has access points, and each has rules of its own.")


def test_not_readable():
    part = CARD.public_part([], ME, None)
    assert part["state"] == "unknown" and part["line"] == CARD.UNREAD_LINE and all(part["details"])
    other = texts(None)["Access from other AWS accounts"]
    assert "could not be read just now" in other and "could not be asked just now" in other and "don't share" not in other


def test_a_principal_this_tool_cannot_place_is_not_known():
    doc = reading([entry("policy", "AROAEXAMPLEID")])
    part = CARD.public_part([], ME, doc)
    assert part["state"] == "unknown" and "is not known: a rule in its policy names someone" in part["line"]
    assert any("AROAEXAMPLEID" in d for d in part["details"]) and "don't share" not in part["line"]
    assert "is not known" in texts(doc)["Access from other AWS accounts"]


def test_the_switch_not_fully_on_is_not_closed_and_a_stopped_rule_is():
    part = CARD.public_part([], ME, reading(public="not fully blocked", off=["BlockPublicPolicy"]))
    assert part["state"] == "unknown" and part["line"].startswith("Not public now, but S3's switch")
    part = CARD.public_part([], ME, reading([entry("policy", "anyone", public=True)]))
    assert part["state"] == "closed" and part["line"] == "Not public. " + CARD.STOPPED


# ------------------------------------------------------------ Remove, and another level: what their plans say

def test_a_removal_never_says_what_they_can_still_see(tool, sample):  # noqa: F811
    name = plain(sample)
    apply(tool, add(tool, name, ROLE, "read-write"))
    row = card(tool, name)["access"]["rows"][0]
    said = json.dumps(tool.plan(row["remove"]["plan"], PERSON))
    assert "loses Read/write access in the whole bucket." in said and "Access given some other way is not changed." in said
    assert "can see the names" not in said


# ------------------------------------------------------------ what the list does not show

def test_the_analyzer_on_off_and_not_askable():
    key = "Access from other AWS accounts"
    on = texts(reading(notes=[NO_INSIDE]) | {"region": "eu-west-1"})
    assert list(on) == ["People with wider AWS permissions", key]        # two lines when nothing else was found
    assert on[key] == ("This bucket's settings don't share it with another account. AWS's free check, Access Analyzer, is on in "
                       "eu-west-1 and was asked too.")
    off = texts(reading(notes=[NO_INSIDE, NO_OUTSIDE]) | {"region": "eu-west-1"})[key]
    assert "is not set up in this account in eu-west-1" in off and "To turn it on" in off
    for doc, asked in ((reading(), False), (reading(notes=["Could not read IAM Access Analyzer in eu-west-1. Why."]), True)):
        said = texts(doc, asked=asked)[key]
        assert "could not be asked just now" in said and "is on in" not in said and "not set up" not in said
    cut = "Could not read findings of analyzer outside."
    assert texts(reading(notes=[cut]))[key].endswith(cut)
    assert "paid" not in json.dumps([on, off])


def test_everything_else_the_old_card_said_has_a_line():
    doc = reading([entry("policy", f"arn:aws:iam::{ME}:role/by-hand"), entry("analyzer-internal", f"arn:aws:iam::{ME}:role/wide"),
                   entry("network", "anyone not from vpce-1", effect="Deny", access="everything", where="the bucket, all objects")])
    said = texts(doc, points=["sales: no one granted yet"], rest=[("Encryption key", CARD.KEY_LINE)])
    assert list(said) == ["People with wider AWS permissions", "Access from other AWS accounts", "Network", "Access points",
                          "Other rules on this bucket", "Encryption key"]
    assert "role/by-hand" in said["Other rules on this bucket"] and "role/wide" in said["People with wider AWS permissions"]
    assert "vpce-1" in said["Network"] and said["Access points"] == "sales: no one granted yet."
    many = texts(reading([entry("policy", f"arn:aws:iam::{ME}:role/r{i}") for i in range(14)]))["Other rules on this bucket"]
    assert many.endswith("and 4 more, which tw-s3 who lists.")


# ------------------------------------------------------------ the rows

def rows(items, accounts=(), can_give=True, missing=None):
    return CARD.rows(items, ME, [""] * len(items), accounts, missing or [None] * len(items), can_give)


def test_a_row_has_the_short_name_the_kind_the_reach_and_awss_full_name_under_details():
    [row] = rows([Grant.parse(SSO, "r")])
    assert (row["name"], row["about"], row["details"]) == ("AdministratorAccess", "Sign-in role · whole bucket", [SSO])
    assert row["level"] == "read" and [l["label"] for l in row["levels"]] == ["Read", "Write", "Read/write", "Admin"]
    assert "note" not in row


def test_a_folder_grant_is_its_own_row_without_admin():
    whole, folder = rows([Grant.parse(ROLE, "r"), Grant.parse(ROLE, "rw", "reports")])
    assert (folder["about"], folder["level"]) == ("Role · folder reports/", "read-write")
    assert [l["value"] for l in folder["levels"]] == ["read", "write", "read-write"]
    assert "note" not in whole and "note" not in folder and whole["key"] != folder["key"]


def test_a_kept_second_level_is_its_own_row_and_says_what_another_level_replaces():
    first, second = rows([Grant.parse(ROLE, "r"), Grant.parse(ROLE, "admin")])
    assert (first["level"], second["level"]) == ("read", "admin")
    assert first["note"] == "They also have Admin here. Choosing another level replaces both."
    assert second["note"] == "They also have Read here. Choosing another level replaces both."


def test_an_older_level_stands_first_and_todays_can_be_picked():
    [row] = rows([Grant.parse(ROLE, "read")])
    assert row["level"] == row["levels"][0]["value"] == "now" and row["levels"][0]["label"] == "Read, can't list"
    assert [l["label"] for l in row["levels"][1:]] == ["Read", "Write", "Read/write", "Admin"]


def test_who_gets_no_list_or_a_shorter_one():
    away = Grant.parse(f"arn:aws:iam::{OTHER}:role/partner", "r")
    assert [l["value"] for l in rows([away], (OTHER,))[0]["levels"]] == ["read", "write", "read-write"]
    for row in (*rows([away]), *rows([Grant.parse(ROLE, "replicate")]),
                *rows([Grant.parse(ROLE, "r")], can_give=False)):
        assert "levels" not in row and row["level"] in ("Read", "Replicate")


def test_two_of_one_name_are_told_apart_and_a_missing_statement_is_said():
    a, b = rows([Grant.parse(f"arn:aws:iam::{ME}:role/{p}/export", "r") for p in ("one", "two")],
                missing=[None, "recorded but missing from the policy; tw-s3 check repairs it"])
    assert a["about"] == "Role, one/export · whole bucket" and b["about"] == "Role, two/export · whole bucket"
    assert "note" not in a and b["note"] == "Recorded but missing from the policy; tw-s3 check repairs it."


# ------------------------------------------------------------ the page, and the plans its levels send

def test_the_page_sends_both_and_follows_its_schema(tool, sample):  # noqa: F811
    doc = card(tool, plain(sample))
    part = doc["access"]
    assert (part["title"], part["sub"], part["rows"]) == ("Who has access", plain(sample), [])
    assert part["empty"] == "No one is on this list right now." and part["add"] == doc["actions"][0]
    assert doc["facts"] and part["public"]["state"] == "closed"
    assert against(json.loads(json.dumps(doc)), "pages/bucket-who.json") == []


@pytest.mark.parametrize("who,folder", [(who_is("ana.ruiz"), ""), ("group/data-engineers", ""), ("role", "reports")])
def test_every_level_and_remove_of_a_row_is_a_plan_that_works(tool, sample, who, folder):  # noqa: F811
    name = plain(sample)
    who = f"arn:aws:iam::{sample.aws.account_id()}:role/reports-app" if who == "role" else who
    apply(tool, add(tool, name, who, "read", folder))
    doc = card(tool, name)
    assert against(json.loads(json.dumps(doc)), "pages/bucket-who.json") == []
    row = doc["access"]["rows"][0]
    assert row["level"] == "read" and row["remove"] in doc["actions"]
    offered = {l["value"]: l.get("action") for l in row["levels"]}
    assert offered.pop("read") is None and set(offered) == {"write", "read-write", *([] if folder else ["admin"])}
    for value, action in offered.items():
        plan = tool.plan(action["plan"], PERSON)
        assert plan["status"] == "planned" and plan["confirm_label"] == "Change access", value
        assert any("This replaces" in n and "Read access there" in n for n in plan["plan"]["notes"]), plan["plan"]["notes"]
    assert tool.plan(row["remove"]["plan"], PERSON)["status"] == "planned"
    # Nothing was changed by asking; after the yes the row shows the new level.
    assert card(tool, name)["access"]["rows"][0]["level"] == "read"
    apply(tool, tool.plan(offered["write"]["plan"], PERSON))
    assert next(r for r in card(tool, name)["access"]["rows"] if r["key"])["level"] == "write"


def test_another_level_on_a_kept_pair_leaves_one_row(tool, sample):  # noqa: F811
    name, who = plain(sample), f"arn:aws:iam::{sample.aws.account_id()}:role/reports-app"
    apply(tool, add(tool, name, who, "read"))
    apply(tool, tool.plan({"action": "grant", "bucket": name,
                           "fields": {"who": who, "level": "write", "other_levels": "keep"}}, PERSON))
    pair = card(tool, name)["access"]["rows"]
    assert sorted(r["level"] for r in pair) == ["read", "write"] and all("replaces both" in r["note"] for r in pair)
    up = next(l["action"] for l in pair[0]["levels"] if l["value"] == "read-write")
    apply(tool, tool.plan(up["plan"], PERSON))
    [row] = card(tool, name)["access"]["rows"]
    assert row["level"] == "read-write" and "note" not in row


def test_a_bucket_with_its_own_key_says_so(tool, sample):  # noqa: F811
    items = {i["title"]: i["text"] for i in card(tool, kms_bucket(sample))["access"]["more"]["items"]}
    assert items["Encryption key"] == f"{CARD.KEY_LINE} {CARD.KEY_SMALL}"


def test_tags_changed_by_hand_are_not_nobody(tool, sample, monkeypatch):  # noqa: F811
    def bad(tags):
        raise web.PlanRefused({"tags": "bad"})
    monkeypatch.setattr(web, "grants", bad)
    part = card(tool, plain(sample))["access"]
    assert part["rows"] == [] and "can't be read" in part["empty"] and "No one" not in part["empty"]


def test_in_another_account_every_action_names_it(tool):  # noqa: F811
    from test_web_coverage import MEMBER_BUCKET
    part = tool.page(f"buckets/{MEMBER_BUCKET}/who", {"account": "analytics"}, PERSON)["access"]
    assert part["sub"] == f"{MEMBER_BUCKET} · analytics" and part["add"]["form"].endswith("&account=analytics")
    for row in part["rows"]:
        for action in [row["remove"], *(l["action"] for l in row.get("levels", []) if "action" in l)]:
            assert action["plan"]["account"] == "analytics"
