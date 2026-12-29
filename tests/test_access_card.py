"""The words of a bucket's Access card (access_card.py): who can open it
first, by a short name; "Public access", which says "own settings don't share it with anyone outside your AWS
account" only when that was read; what was
not checked, with no fact about it left out; the network rule in plain words; Remove naming who loses access while the
plan underneath names the grant exactly. Offline: made-up readings, and sample mode for the card as a whole."""

from __future__ import annotations

import json

import pytest
from test_access_tab import PERSON, add, apply, card, kms_bucket, plain, sample, tool  # noqa: F401

from kept_people import who as who_is
from tidewater_s3 import access_card as CARD
from tidewater_s3 import policy_size as PS
from tidewater_s3 import reach as R
from tidewater_s3.grants import Grant

ME, OTHER = "111122223333", "444455556666"
SSO = f"arn:aws:iam::{ME}:role/aws-reserved/sso.amazonaws.com/AWSReservedSSO_AdministratorAccess_9f8e7d6c5b4a3921"
ROLE = f"arn:aws:iam::{ME}:role/service/nightly-export"
NO_INSIDE = R.NOT_LISTED + "are not listed: that needs an internal-access analyzer (paid, per resource checked)."
NO_OUTSIDE = (R.NO_OUTSIDE + "eu-west-1, so access from other accounts through anything but this policy is not checked. "
              "It is free: turn it on in the IAM console, Access Analyzer, Create analyzer (zone of trust: account or "
              "organization).")
OFF = "BucketOwnerEnforced"       # ACLs off


def reading(entries=(), notes=(), public="blocked", off=(), ownership=OFF):
    """A reading as reach.reach_from gives it, made up."""
    return {"public": public, "public_off": list(off), "entries": list(entries), "notes": list(notes),
            "object_ownership": ownership}


def entry(source, who, **more):
    return {"source": source, "who": who, "access": "read", "where": "all objects", "effect": "Allow", "condition": "",
            "public": False, **more}


# ------------------------------------------------------------ Public access: never more than was read (round 3b)

OFF_LINE = "Off. This bucket's own settings don't share it with anyone outside your AWS account."
BLOCK_ON = "Block Public Access, S3's switch that keeps the public out, is fully on."


def test_off_and_not_shared_is_said_when_policy_and_grants_were_read_and_name_nobody_outside():
    line, small = CARD.public_fact([Grant.parse(SSO, "read")], ME, reading(notes=[NO_INSIDE, NO_OUTSIDE]))
    assert line == OFF_LINE
    # What it rests on is said under it; the analyzer's notes belong to "Not checked", not here.
    assert small == (f"{BLOCK_ON} Read for this: the bucket's policy and the access given here; neither names anyone "
                     "outside this account. S3's old permissions (ACLs) are switched off for this bucket.")
    # Also with statements for this account only, a refusal, a finding inside the account and the network rule.
    line, _ = CARD.public_fact([], ME, reading(
        [entry("policy", f"arn:aws:iam::{ME}:role/etl"), entry("policy", f"arn:aws:iam::{OTHER}:root", effect="Deny"),
         entry("analyzer-internal", f"arn:aws:iam::{ME}:user/x"), entry("acl", "S3's log delivery service"),
         entry("network", "anyone not from VPC endpoint vpce-0a1b2c3d4e5f60718", effect="Deny")]))
    assert line == OFF_LINE


def test_a_rule_written_for_anyone_that_the_block_stops_is_said_and_not_called_not_shared():
    stopped = "A policy statement is written for anyone, but this bucket's Block Public Access stops it."
    line, small = CARD.public_fact([], ME, reading([entry("policy", "anyone", public=True)], [stopped]))
    assert line == "Off. A rule here is written for anyone, but S3's switch that keeps the public out stops it."
    assert "don't share it" not in line and small == f"{BLOCK_ON} {stopped}"


@pytest.mark.parametrize("off", [["BlockPublicPolicy"], ["BlockPublicAcls", "IgnorePublicAcls", "BlockPublicPolicy", "RestrictPublicBuckets"]])
def test_a_block_not_fully_on_is_never_called_plainly_off(off):
    note = "Block Public Access on this bucket does not stop new public policies; the account's own was not read here."
    line, small = CARD.public_fact([], ME, reading(public="not fully blocked", off=off, notes=[note]))
    assert line == ("Off now, but S3's switch that keeps the public out is not fully on. This bucket's own settings don't "
                    "share it with anyone outside your AWS account.")
    assert not line.startswith("Off.") and small.startswith("Block Public Access, S3's switch that keeps the public out, is not fully on. Read for this: ")
    assert small.endswith(note)


def test_open_says_on():
    doc = reading([entry("policy", "anyone", public=True)], ["Something here is open to anyone."],
                  public="not fully blocked", off=["RestrictPublicBuckets"])
    assert R.is_open(doc)
    line, small = CARD.public_fact([], ME, doc)
    assert line == "On. Anyone on the internet can open this bucket." and "Something here is open to anyone." in small
    assert CARD.status(doc) == "Open to anyone"


def test_not_read_says_not_checked():
    line, small = CARD.public_fact([], ME, None)
    assert line == "Not checked just now. Whether this bucket is shared outside your AWS account could not be read."
    assert "Off" not in line and small and CARD.status(None) == "Public access not read"


@pytest.mark.parametrize("items,entries,who", [
    ([Grant.parse(f"arn:aws:iam::{OTHER}:role/reporting-reader", "read")], [], f"AWS account {OTHER}"),   # given here
    ([Grant.parse(f"arn:aws:iam::{OTHER}:root", "read")], [], f"AWS account {OTHER}"),
    ([], [entry("policy", f"arn:aws:iam::{ME}:role/etl, arn:aws:iam::{OTHER}:role/partner")], f"AWS account {OTHER}"),   # by hand
    ([], [entry("analyzer-external", f"arn:aws:iam::{OTHER}:root")], f"AWS account {OTHER}"),            # a finding
    ([], [entry("analyzer-external", "a federated sign-in")], "a federated sign-in"),
    ([], [entry("acl", "another AWS account (canonical ID 0a1b2c3d…)")], "another AWS account (canonical ID 0a1b2c3d…)"),
], ids=["grant to a role", "grant to an account", "policy statement", "analyzer finding", "finding with no account", "ACL"])
def test_who_outside_is_named_instead_of_not_shared(items, entries, who):
    line, small = CARD.public_fact(items, ME, reading(entries))
    assert line == f"Off. But it is shared outside your AWS account, with {who}; see the rows of this card."
    assert "don't share it" not in line and CARD.OFF_BASIS not in small


def test_several_outside_are_named_once_each_and_counted_beyond_three():
    items = [Grant.parse(f"arn:aws:iam::{n}:role/r", "read") for n in ("444455556666", "444455556666", "123456789012")]
    line, _ = CARD.public_fact(items, ME, reading())
    assert line == ("Off. But it is shared outside your AWS account, with AWS account 444455556666 and AWS account "
                    "123456789012; see the rows of this card.")
    # Five outside, from three readings (a finding, an ACL entry, three grants): the first three named, the rest counted.
    many = [Grant.parse(f"arn:aws:iam::{n}:root", "read") for n in ("444455556666", "123456789012", "777788889999")]
    found = [entry("analyzer-external", "a federated sign-in"), entry("acl", "another AWS account (canonical ID 0a1b2c3d…)")]
    assert ("with a federated sign-in, another AWS account (canonical ID 0a1b2c3d…), AWS account 444455556666 and 2 more; see"
            in CARD.public_fact(many, ME, reading(found))[0])


BROKEN = ("This tool cannot read all of the bucket's policy: it is not JSON that reads one way only. What is listed here "
          "may not be everything; look at it in the AWS console (the bucket, Permissions, Bucket policy).")
ACL_UNREAD = "ACLs are on for this bucket and its ACL could not be read. AWS said no. It may give access that is not listed."
OWN_ACLS = "single files can carry old permissions (ACLs) of their own, which are not read here"


@pytest.mark.parametrize("items,doc,why", [
    ([], reading([entry("policy", "Service delivery.logs.amazonaws.com")]),          # a service that may pass files on
     "its policy lets in an AWS service, which may pass files on"),
    ([], reading([entry("policy", "anyone")]),                                    # for anyone, limited by a condition only
     "a rule in its policy is for anyone who meets its condition"),
    ([], reading([entry("policy", "no one named")]), "a rule in its policy names someone this tool cannot place"),
    ([], reading([entry("policy", f"arn:aws:iam::{ME}:role/etl", note="this tool cannot read all of it: its condition")]),
     "this tool cannot read all of a rule in its policy"),
    ([], reading([entry("access-points", "access points of this account")]),      # each point's own policy says who
     "it has access points, and each has rules of its own"),
    ([], reading([entry("acl", "an address nobody knows")], ownership="BucketOwnerPreferred"),
     f"its old permissions (ACL) name someone this tool cannot place; {OWN_ACLS}"),
    ([], reading(ownership="BucketOwnerPreferred"), OWN_ACLS),                     # ACLs on: single files may be shared
    ([], reading(ownership=None), OWN_ACLS),
    ([], reading(notes=[ACL_UNREAD], ownership="ObjectWriter"), f"its old permissions (ACL) could not be read; {OWN_ACLS}"),
    ([], reading(notes=["Statement 2: this tool cannot read its Principal."]), "this tool cannot read all of its policy"),
    ([], reading(notes=[BROKEN]), "this tool cannot read all of its policy"),          # the policy as a whole
    (None, reading(), "the access given here could not be listed (its tags were changed by hand)"),
], ids=["service", "anyone with a condition", "no one named", "statement not read whole", "access points", "odd ACL entry",
        "ACLs on", "ownership never set", "ACL not read", "a note on what is not read", "policy not read", "tags changed by hand"])
def test_what_could_not_be_read_is_said_and_never_called_not_shared(items, doc, why):
    line, small = CARD.public_fact(items, ME, doc)
    assert line == f"Off. Whether it is shared with another AWS account is not known: {why}."
    assert CARD.OFF_BASIS not in small


def test_the_note_of_a_policy_that_cannot_be_read_is_the_one_unread_py_writes():
    from tidewater_s3 import unread as U
    assert U.view_notes({U.UNREADABLE: "{"}) == [BROKEN]


def test_outside_access_and_what_is_not_known_are_both_said_also_when_the_block_is_not_fully_on():
    line, _ = CARD.public_fact([Grant.parse(f"arn:aws:iam::{OTHER}:role/r", "read")], ME,
                               reading([entry("access-points", "access points of this account")],
                                       public="not fully blocked", off=["BlockPublicAcls"]))
    assert line == (f"Off now, but S3's switch that keeps the public out is not fully on. But it is shared outside your "
                    f"AWS account, with AWS account {OTHER}; see the rows of this card. Whether it is shared with another "
                    "AWS account is not known: it has access points, and each has rules of its own.")


# ------------------------------------------------------------ Not checked, and the free extra check (round 3)

IN_ACCOUNT = ("People and roles in your AWS account may also have access through their own AWS permissions. You can look "
              "them up in IAM, AWS's permissions page.")
FREE_LINE = ("AWS can also look for access from other accounts. This account has none set up in eu-west-1. Turn it on in "
             "IAM, under Access Analyzer.")


def test_not_checked_and_the_free_check_as_rows_with_no_fact_about_what_is_not_checked_lost():
    rows = CARD.unchecked_facts(reading(notes=[NO_OUTSIDE, NO_INSIDE]), True)
    assert [r[:2] for r in rows] == [("Not checked", IN_ACCOUNT), ("Free extra check", FREE_LINE)]
    assert rows[0][2] is None
    # Under the free check: what is not checked until it is on, where it was looked for, and how to turn it on.
    for fact in ("access from other AWS accounts through anything but this bucket's policy is not checked",
                 "No analyzer for outside access was found in this account in eu-west-1",
                 "Create analyzer, zone of trust: account or organization"):
        assert fact in rows[1][2], fact
    # AWS's paid analyzer is not named on the card.
    assert not any(word in json.dumps(rows) for word in ("paid", "internal-access", "per resource"))


def test_the_free_check_is_a_row_only_when_that_analyzer_was_looked_for_and_is_off():
    assert CARD.unchecked_facts(reading(notes=[NO_INSIDE]), True) == [("Not checked", IN_ACCOUNT, None)]
    unread = R.NOT_READ + "eu-west-1. AWS was busy. Only the bucket's own policy is listed."
    for doc, asked in ((reading(notes=[unread]), True), (reading(), False), (None, True), (reading(), True)):
        assert "Free extra check" not in [r[0] for r in CARD.unchecked_facts(doc, asked)]
        assert "none set up" not in json.dumps(CARD.unchecked_facts(doc, asked))


def test_only_outside_access_unchecked_and_both_checked():
    rows = CARD.unchecked_facts(reading(notes=[NO_OUTSIDE]), True)
    assert [r[:2] for r in rows] == [("Also checked", "IAM Access Analyzer was asked too: people and roles in your AWS account."),
                                     ("Free extra check", FREE_LINE)]
    assert "in this account in eu-west-1" in rows[1][2] and "People and roles" not in rows[1][1]
    cut = "Analyzer org has more than 200 findings for this bucket; the first are listed."
    assert CARD.unchecked_facts(reading(notes=[cut]), True) == [("Also checked", CARD.BOTH_CHECKED, cut)]
    assert CARD.unchecked_facts(reading(), True) == [("Also checked", CARD.BOTH_CHECKED, None)]


def test_an_analyzer_that_could_not_be_read_or_asked_checks_nothing():
    unread = R.NOT_READ + "eu-west-1. AWS was busy. Only the bucket's own policy is listed."
    [(label, line, small)] = CARD.unchecked_facts(reading(notes=[unread]), True)
    assert (label, line) == ("Not checked", IN_ACCOUNT) and unread in small
    assert "Access from other AWS accounts through anything but this bucket's policy is not checked either." in small
    [(label, line, small)] = CARD.unchecked_facts(reading(), False)
    assert label == "Not checked" and "IAM Access Analyzer could not be asked just now. Only the bucket's own policy is listed." in small
    assert "Access from other AWS accounts through anything but this bucket's policy is not checked either." in small
    [(label, line, small)] = CARD.unchecked_facts(None, True)
    assert (label, line) == ("Not checked", IN_ACCOUNT) and "could not be read just now" in small
    failed = "Could not read findings of analyzer acct. AWS was busy."
    assert failed in CARD.unchecked_facts(reading(notes=[failed, NO_INSIDE]), True)[0][2]


def test_every_note_is_under_public_or_under_not_checked():
    notes = [NO_OUTSIDE, NO_INSIDE, "Block Public Access is not set on this bucket; the account's own stops all of it.",
             "ACLs are on, so a single file can also be shared.", "Analyzer a has more than 200 findings for this bucket; the first are listed."]
    doc = reading(notes=notes)
    shown = CARD.public_fact([], ME, doc)[1] + " " + " ".join(f"{r[1]} {r[2] or ''}" for r in CARD.unchecked_facts(doc, True))
    # The two analyzer notes are said in the card's own words: in your account "may also have access" (not listed),
    # and outside access "not checked" with the region; every other note is there word for word.
    assert all(n in shown for n in notes[2:]) and "in this account in eu-west-1" in shown
    assert "may also have access through their own AWS permissions" in shown and "is not checked" in shown


# ------------------------------------------------------------ the rows of the grants, and Remove

def test_a_sign_in_role_shows_by_its_permission_set_and_others_by_name_and_kind():
    items = [Grant.parse(SSO, "r"), Grant.parse(ROLE, "w", "exports"), Grant.parse(f"arn:aws:iam::{ME}:user/ops/bo", "r"),
             Grant.parse(f"arn:aws:iam::{OTHER}:root", "r"), Grant.parse(f"person:{ME}:hana.sato", "read-write", "reports")]
    rows = CARD.lines(items, ME, ["", "", "", "", "Hana Sato"])
    assert [r["line"] for r in rows] == [
        "AdministratorAccess (sign-in role): Read, whole bucket", "nightly-export (role): Write, folder exports/",
        "bo (user): Read, whole bucket", f"AWS account {OTHER} (another AWS account, all of it): Read, whole bucket",
        "Hana Sato (person): Read/write, folder reports/"]
    assert [r["button"] for r in rows] == [
        "Remove AdministratorAccess (Read)", "Remove nightly-export (Write)", "Remove bo (Read)",
        f"Remove AWS account {OTHER} (Read)", "Remove Hana Sato (Read/write)"]
    assert [r["name"] for r in rows][:2] == ["AdministratorAccess", "nightly-export"]
    # The small print: AWS's full name only; a remark only when the grant is not as it was made here.
    assert CARD.small_print(items[0], None) == SSO and "tw-s3" not in CARD.small_print(items[4], None)
    assert CARD.small_print(items[1], "recorded but missing from the policy; tw-s3 check repairs it") == \
        f"{ROLE}; recorded but missing from the policy; tw-s3 check repairs it"
    assert CARD.confirm_label("AdministratorAccess", "r") == "Remove AdministratorAccess (Read)"


def test_rows_and_buttons_that_would_read_the_same_say_what_makes_them_different():
    same_name = [Grant.parse(f"arn:aws:iam::{ME}:role/etl", "r"), Grant.parse(f"arn:aws:iam::{ME}:role/team/etl", "r")]
    rows = CARD.lines(same_name, ME, ["", ""])
    # Their buttons would still read the same, so row and button carry the same number.
    assert [r["line"] for r in rows] == ["Grant 1 · etl (role, etl): Read, whole bucket", "Grant 2 · etl (role, team/etl): Read, whole bucket"]
    assert [r["button"] for r in rows] == ["Remove grant 1: etl (Read, whole bucket)", "Remove grant 2: etl (Read, whole bucket)"]
    folders = [Grant.parse(ROLE, "r", "a"), Grant.parse(ROLE, "r", "b")]
    assert [r["button"] for r in CARD.lines(folders, ME, ["", ""])] == [
        "Remove nightly-export (Read, folder a/)", "Remove nightly-export (Read, folder b/)"]
    long = CARD.lines([Grant.parse(f"arn:aws:iam::{ME}:role/{'x' * 60}", "r")], ME, [""])[0]
    assert len(long["button"]) < 50 and "…" in long["button"] and "x" * 60 in long["line"]


# ------------------------------------------------------------ the network rule and the policy's size

def test_the_network_rule_is_in_plain_words_with_no_condition_text():
    cond = {"ArnNotLike": {"aws:PrincipalArn": [f"arn:aws:iam::{ME}:role/tidewater-buckets", f"arn:aws:iam::{ME}:role/tidewater-buckets-backup"]},
            "BoolIfExists": {"aws:PrincipalIsAWSService": "false"}, "StringNotEquals": {"aws:SourceVpce": "vpce-0a1b2c3d4e5f60718"}}
    e = entry("network", "anyone not from VPC endpoint vpce-0a1b2c3d4e5f60718", access="everything", where="the bucket, all objects",
              effect="Deny", condition=json.dumps(cond, sort_keys=True, separators=(",", ":")))
    line, small = CARD.network_fact(e)
    assert line == "Only through your private network (VPC endpoint vpce-0a1b2c3d4e5f60718)"
    assert small == ("Everyone else is refused, for everything in the bucket. Never refused: AWS services and the roles "
                     "tidewater-buckets and tidewater-buckets-backup. A rule made by tw-s3 (tw-s3 network). tw-s3 who shows it whole.")
    assert not any(c in line + small for c in '{}[]"') and "aws:" not in line + small
    # Changed by hand: said, and still no condition text; where the whole rule can be read stays.
    by_hand = {**e, "condition": json.dumps({**cond, "IpAddress": {"aws:SourceIp": "203.0.113.0/24"}})}
    for odd in (by_hand, {**e, "condition": "{cut short…"}, {**e, "condition": ""}):
        line, small = CARD.network_fact(odd)
        assert "its condition is not as the tool writes it" in small and "tw-s3 who shows it whole" in small
        assert not any(c in line + small for c in '{}[]"') and "203.0.113" not in small


def test_the_size_is_a_row_only_above_three_quarters():
    fact = ("Policy size", "15.1 KB of the 20 KB S3 allows", "S3 refuses a bucket policy over this; each grant adds to it")
    edge = PS.LIMIT * 3 // 4
    assert CARD.size_fact(fact, edge + 1) == fact and CARD.size_fact(fact, PS.LIMIT + 1) == fact
    # At three quarters and below, and with no policy: no row at all.
    assert CARD.size_fact(fact, edge) is None and CARD.size_fact(fact, 0) is None
    assert edge < PS.NEAR      # so the advice on what to merge (from 80%) is always in a row that shows


# ------------------------------------------------------------ the card as a whole (sample mode)

def labels(doc):
    return [f["label"] for f in doc["facts"]]


def by_label(doc, label):
    return next(f["value"] for f in doc["facts"] if f["label"] == label)


def test_the_rows_come_in_order_who_first_then_public_then_not_checked_then_the_rest(tool, sample):
    name = kms_bucket(sample)      # its own key and a network rule
    apply(tool, tool.plan({"action": "grant", "bucket": name, "fields": {"principal": SSO, "mode": "read", "folder": ""}}, PERSON))
    apply(tool, add(tool, name, who_is("hana.sato"), "read-write", "reports"))
    doc = card(tool, name)
    # The sample's free analyzer is on, so no "Free extra check"; its policy is small, so no "Policy size".
    assert labels(doc) == ["Has access", "Has access", "Public access", "Not checked", "Network", "Encryption key"]
    assert by_label(doc, "Not checked") == IN_ACCOUNT and "paid" not in json.dumps(doc["facts"])
    by = {f["label"]: f for f in doc["facts"]}
    assert doc["facts"][0]["value"] == "AdministratorAccess (sign-in role): Read, whole bucket" and doc["facts"][0]["details"] == SSO
    assert by["Public access"]["value"] == OFF_LINE
    assert by["Network"]["value"].startswith("Only through your private network (VPC endpoint vpce-")
    assert by["Encryption key"]["value"] == ("This bucket has its own encryption key. People and roles you add here can use "
                                             "it, and lose that when you remove them.")
    shown = json.dumps(doc["facts"])
    assert "grant made by tw-s3" not in shown and "aws:PrincipalArn" not in shown and "StringNotEquals" not in shown
    assert doc["status"] == "Closed to the public" and doc["tone"] == "ok"


def test_remove_names_who_loses_access_and_the_plan_names_the_grant_exactly(tool, sample):
    name = kms_bucket(sample)
    apply(tool, tool.plan({"action": "grant", "bucket": name, "fields": {"principal": SSO, "mode": "read", "folder": ""}}, PERSON))
    remove = next(a for a in card(tool, name)["actions"] if a["key"].startswith("remove-"))
    assert remove["label"] == "Remove AdministratorAccess (Read)"
    # Underneath: the grant by AWS's full name, its level and folder, as before; who is only the name to show.
    assert remove["plan"]["fields"] == {"principal": SSO, "mode": "r", "folder": "", "who": "AdministratorAccess"}
    assert remove["key"] == "remove-" + Grant.parse(SSO, "r").sid.lower()
    planned = tool.plan(remove["plan"], PERSON)
    assert planned["action"] == "revoke" and planned["confirm_label"] == "Remove AdministratorAccess (Read)"
    # who is words for that button and nothing else: whatever it holds, the same grant goes, by the same calls.
    other = tool.plan({**remove["plan"], "fields": {**remove["plan"]["fields"], "who": "<b>*\x00" + "x" * 300}}, PERSON)
    assert other["plan"]["calls"] == planned["plan"]["calls"] and len(other["confirm_label"]) < 50
    assert planned["plan"]["request"]["principal"] == SSO and planned["plan"]["request"]["mode"] == "r"
    # "People and roles ... lose that when you remove them": a role's use of the bucket's own key goes with the grant.
    assert "RevokeGrant" in [c["operation"] for c in planned["plan"]["calls"]]
    assert apply(tool, planned)["status"] == "done"
    assert [f["value"] for f in card(tool, name)["facts"] if f["label"] == "Has access"] == ["No one is on this list right now."]


def test_with_nobody_given_access_the_card_still_starts_with_who(tool, sample):
    doc = card(tool, plain(sample))
    assert labels(doc) == ["Has access", "Public access", "Not checked"]
    assert doc["facts"][0]["value"] == "No one is on this list right now." and [a["label"] for a in doc["actions"]] == ["Add access"]


def test_the_owners_case_one_sign_in_role_and_the_free_analyzer_off(tool, sample, monkeypatch):
    from tidewater_s3.sample import FakeService
    monkeypatch.setattr(FakeService, "list_analyzers", lambda self, **kw: {"analyzers": []})
    name = plain(sample)
    apply(tool, tool.plan({"action": "grant", "bucket": name, "fields": {"principal": SSO, "mode": "read", "folder": ""}}, PERSON))
    doc = card(tool, name)
    assert [(f["label"], f["value"]) for f in doc["facts"]] == [
        ("Has access", "AdministratorAccess (sign-in role): Read, whole bucket"),
        ("Public access", OFF_LINE),
        ("Not checked", IN_ACCOUNT), ("Free extra check", FREE_LINE.replace("eu-west-1", "us-east-1"))]   # the bucket's region
    assert "paid" not in json.dumps(doc["facts"]) and [a["label"] for a in doc["actions"]][-1] == "Remove AdministratorAccess (Read)"
