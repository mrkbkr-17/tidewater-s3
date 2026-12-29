"""The Access card's "Who can open this bucket" (who_card.py): the mockup's four states, counts
worked out once, the rows and what they say when opened, the folded part, and the sample's large and small accounts.
Offline: the made-up accounts of serve --sample."""

from __future__ import annotations

import json
import threading
from types import SimpleNamespace

import pytest
from test_access_tab import NOW, PERSON

from tidewater_s3 import access_card as CARD
from tidewater_s3 import who_card as WHO
from tidewater_s3 import who_read as READ
from tidewater_s3 import who_words as WORDS
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings
from tidewater_s3.web import BucketsTool

LEDGERS, SMALL = "ledger-prod-use1-f2a8", "warehouse-prod-use1-u2h7"


@pytest.fixture
def sample(tmp_path):
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path / "state", people=True)
    yield sm
    sm.close()


@pytest.fixture
def tool(sample):
    t = BucketsTool(sample.settings, sample.aws, sample.state)
    t.who_lists.wait = 60       # a busy machine changes nothing here
    return t


def card(tool, name=LEDGERS, **query):
    return tool.page(f"buckets/{name}/who", query, PERSON)


def of(doc, name):
    return next(r for r in doc["who"]["rows"] if r["name"] == name)


def test_the_large_account_lists_everyone_with_counts_that_agree_with_the_rows(tool, sample):
    assert sample.aws.world.seed_errors == []
    doc = card(tool)
    who = doc["who"]
    assert who["state"] == "full" and who["title"] == "Who can open this bucket" and who["line"].endswith("Press a row to see why.")
    counts = {c["key"]: c["value"] for c in who["counts"]}
    assert counts == {key: sum(key in r["in"] for r in who["rows"]) for key in counts} and counts["not_sure"] == 4
    assert "Looked at all 214 users and roles" in who["checked"] and who["others"].startswith("The other 170 users and roles")
    assert [r["status"] for r in who["rows"]][:5] == ["not_sure"] * 4 + ["can"]       # the unsure ones first
    assert who["find"]["placeholder"] == "Type a name, like nightly or Hana" and who["page_size"] == 10
    # The same numbers and people in what today's console draws.
    assert [f["value"] for f in doc["facts"][:5]] == [str(c["value"]) for c in who["counts"]]
    drawn = {f["label"]: f for f in doc["facts"] if f.get("group") in ("Not sure", "Can open it")}
    assert set(drawn) == {f"{r['name']} {r['kind_label']}" for r in who["rows"]}
    # Closed, a row says its level and reason; opened, why.
    assert drawn["etl-loader (role)"]["fold"] and drawn["etl-loader (role)"]["details"] == "Read/write, can't delete · Own AWS permissions"
    assert "A permission called etl-loader-s3 does it." in drawn["etl-loader (role)"]["value"]


def test_a_row_says_level_reason_and_what_the_mockup_says_when_opened(tool):
    doc = card(tool)
    admin, both, unsure = of(doc, "ci-deploy"), of(doc, "mei.tanaka"), of(doc, "dana.wu")
    assert (admin["level"], admin["reason"], admin["remove"]) == ("Admin", "Own AWS permissions", [])
    assert [(x["head"], x["text"]) for x in admin["lines"]] == [
        ("Admin.", "Can read, write and delete files, and change the bucket's settings."),
        ("Own AWS permissions.", "No one added this here. A permission called AdministratorAccess does it. It lets this role do "
                                 "everything in this AWS account."),
        ("To change it:", "Tidewater can't take this away. It is changed in IAM, AWS's permission system."),
        ("Who uses this role:", "A job or program in your account.")]
    assert both["reason"] == "Both" and not any("No one added" in x["text"] for x in both["lines"])
    assert (unsure["level"], unsure["reason"], unsure["lines"][0]["head"]) == ("Not sure", "Might have access", "Why not sure.")
    assert of(doc, "etl-loader")["partial"] == "can't delete"


def test_remove_on_a_row_is_the_cards_own_remove_for_that_grant(tool):
    doc = card(tool)
    actions = {a["key"]: a for a in doc["actions"]}
    for name, principal in (("luis.ortega", "user/luis.ortega"), ("Hana Sato (hana.sato)", "person:"), ("Data engineers", "group:")):
        [remove] = of(doc, name)["remove"]
        assert remove["label"] == "Remove what was added here"
        plan = actions[remove["action"]]["plan"]
        assert plan["action"] == "revoke" and principal in plan["fields"]["principal"]
    assert doc["actions"][0]["label"] == "Add access"
    on_rows = [r["action"] for row in doc["who"]["rows"] for r in row["remove"]]
    assert sorted(on_rows) == sorted(k for k in actions if k != "add")


def test_the_folded_part_holds_the_rest_and_not_checked_is_gone(tool):
    doc = card(tool)
    folded = {f["label"]: f for f in doc["who"]["folded"]["facts"]}
    assert list(folded) == ["Public", "Network", "Encryption key", "Room for more"]
    assert folded["Public"]["value"] == "Closed. No one outside your AWS account can open this bucket."
    assert folded["Network"]["value"] == "Only through your private network." and "vpce-" in folded["Network"]["details"]
    assert folded["Room for more"]["value"].startswith("Plenty. The bucket's rules use ")
    assert [f["label"] for f in doc["facts"] if f.get("group") == "Public access, network and encryption key"] == list(folded)


@pytest.mark.parametrize("notes, outside", [([CARD.REACH.NO_OUTSIDE + "eu-west-1, so"], False), ([CARD.REACH.NOT_READ], False), ([], True)])
def test_nobody_outside_is_only_said_when_that_was_checked(notes, outside):
    rows = [{"label": "Public access", "value": CARD.OFF_LINE}, {"label": "Not checked", "value": CARD.IN_ACCOUNT}]
    [public] = CARD.folded(rows, {}, {"notes": notes}, True, outside)
    assert public == {"label": "Public", "value": CARD.OFF_LINE}


def test_what_is_still_not_checked_stays_also_with_a_complete_list():
    rows = [{"label": "Not checked", "value": CARD.IN_ACCOUNT, "details": "the analyzer was not read"}]
    assert CARD.folded(rows, {}, {}, True, False) == [{"label": "Not checked", "value": "the analyzer was not read"}]
    assert CARD.folded(rows, {}, {}, False, False) == rows


def test_somebody_used_from_another_account_counts_as_outside():
    def who(*used, why=None):
        return {"rows": [{"why_unsure": why, "used_by": [{"kind": k, "name": n} for k, n in used]}]}
    assert not WHO.lets_outside_in(who(("service", "lambda.amazonaws.com"), ("account", "111122223333")), "111122223333")
    for kind, name in (("account", "444455556666"), ("federated", "x"), ("anyone", ""), ("unknown", "")):
        assert WHO.lets_outside_in(who((kind, name)), "111122223333")
    assert WHO.lets_outside_in(who(why="other_account"), "111122223333")
    # This account's number in the name of another account's role does not make it one of this account.
    assert WHO.lets_outside_in(who(("role", "arn:aws:iam::444455556666:role/from-111122223333")), "111122223333")
    assert not WHO.lets_outside_in(who(("role", "arn:aws:iam::111122223333:role/from-444455556666")), "111122223333")


def test_the_small_account_in_a_member_account(tool):
    doc = card(tool, SMALL, account="analytics")
    who = doc["who"]
    assert {r["name"]: r["level"] for r in who["rows"]} == {
        "alex.rivera": "Admin", "hana.sato": "Read", "backup-nightly": "Read", "photo-resize": "Read/write"}
    assert "Looked at all 6 users and roles" in who["checked"] and "find" not in who
    assert who["check_again"]["open"].endswith("/who?again=1&account=analytics")
    assert {f["label"] for f in doc["facts"]} >= {"Account", "alex.rivera (person)"}


def test_the_services_own_account_under_all_accounts_keeps_no_second_copy(tool, sample):
    """It was read twice and kept twice, and the nightly check read only one of the two anew."""
    here, listed = card(tool), card(tool, account="example-shop")
    assert listed["who"]["state"] == "full" and len(listed["who"]["rows"]) == len(here["who"]["rows"])
    card(tool, SMALL, account="analytics")
    assert sorted(str(p.relative_to(sample.state.folder)) for p in sample.state.folder.rglob(READ.FILE)) == [
        READ.FILE, f"accounts/444455556666/{READ.FILE}"]


def test_before_the_new_permissions_the_card_says_people_may_be_missing(tool, sample):
    sample.aws.world.permissions = None
    doc = card(tool)
    who = doc["who"]
    assert who["state"] == "before" and who["line"] == "6 added here. There may be more." and len(who["rows"]) == 6
    assert who["notice"]["title"] == "This list may be missing people" and who["notice"]["lines"] == list(WORDS.MISSING)
    assert "counts" not in who and "busy" not in doc
    assert doc["facts"][0]["label"] == "Has access" and WORDS.MISSING[0] in doc["facts"][0]["group_line"]
    assert "Not checked" in [f["label"] for f in doc["facts"]]


def test_while_it_checks_the_card_shows_what_was_added_here_and_is_read_again(tool, monkeypatch):
    go, real = threading.Event(), WHO.READ.listing
    monkeypatch.setattr(WHO.READ, "listing", lambda *a, **kw: go.wait(60) and real(*a, **kw))
    tool.who_lists.wait = 0.05
    doc = card(tool)
    assert doc["who"]["state"] == "checking" and doc["busy"] == "Checking now" and len(doc["who"]["rows"]) == 6
    assert doc["who"]["line"] == "Checking now. The 6 added here are shown already."
    go.set()
    tool.who_lists.wait = 60
    assert card(tool)["who"]["state"] == "full"


def test_a_check_that_breaks_is_said_and_never_an_error_page(tool, monkeypatch):
    def broken(*a, **kw):
        raise RuntimeError("made up")
    monkeypatch.setattr(WHO.READ, "listing", broken)
    doc = card(tool)
    assert doc["who"]["state"] == "failed" and doc["who"]["notice"]["lines"] == [WORDS.HALF_NOTHING]
    assert "made up" not in json.dumps(doc) and doc["facts"][0]["label"] == "Has access"


def test_check_again_reads_once_for_each_press_and_not_for_each_look(tool, monkeypatch):
    pressed, real = [], WHO.READ.listing
    monkeypatch.setattr(WHO.READ, "listing", lambda *a: pressed.append(a[6]) or real(*a))
    assert card(tool)["who"]["check_again"]["open"].endswith("again=1")
    card(tool)
    assert pressed == [False]
    for _ in range(3):
        doc = card(tool, again="1")
    assert pressed == [False, True] and doc["links"][0]["open"].endswith("again=2")
    assert doc["links"][0]["details"] == "opens this card again with today's answer from AWS"
    card(tool, again="not a number")
    assert pressed == [False, True]
    # Two addresses in turn, never a new one each time: whoever follows every link comes to an end.
    assert card(tool, again="2")["links"][0]["open"].endswith("again=1") and pressed == [False, True, True]


def test_a_list_is_worked_out_again_when_what_it_rests_on_changed():
    now, made = [0.0], []
    lists = WHO.Lists(wait=60, clock=lambda: now[0])

    def work(pressed):
        made.append(pressed)
        return {"state": "ready", "read_at": "2026-12-15T10:00:00Z"}
    for rests_on, read_at in (("a", ""), ("a", "2026-12-15T10:00:00Z"), ("b", ""), ("b", "2026-12-16T10:00:00Z")):
        lists.ask("k", rests_on, work, read_at=read_at)
    assert len(made) == 3
    now[0] = WHO.KEEP_SECONDS + 1
    lists.ask("k", "b", work)
    assert len(made) == 4


def test_what_a_policy_does_is_said_only_when_the_name_is_awss():
    def copy(*arns):
        return {"document": {"Policies": [{"Arn": a} for a in arns], "UserDetailList": [], "GroupDetailList": [], "RoleDetailList": []}}
    aws, own = "arn:aws:iam::aws:policy/AdministratorAccess", "arn:aws:iam::111122223333:policy/AdministratorAccess"
    assert WHO.policies_of_aws(copy(aws)) == {"AdministratorAccess"}
    assert WHO.policies_of_aws(copy(aws, own)) == WHO.policies_of_aws(None) == frozenset()


def test_a_long_list_is_cut_for_todays_console_and_says_so():
    one = {"key": "x", "name": "x", "kind_label": "(role)", "status": "can", "level": "Read", "partial": "", "reason": "Both", "lines": [],
           "small": ""}
    doc = {"counts": [], "rows": [one] * (WHO.FACT_ROWS + 3), "line": "", "checked": "",
           "how": {"title": "h", "steps": [], "cant_see_title": "c", "cant_see": [], "end": ""}}
    facts = WHO.facts(doc)
    assert facts[WHO.FACT_ROWS]["label"] == "3 more" and SimpleNamespace(**facts[WHO.FACT_ROWS]).value == WORDS.MORE_WHERE
