"""Bucket policies near S3's 20 KB limit: the size shown, and a plan that would pass it refused with what to merge.
Offline: the made-up account, and Moto in the extra run."""

import json

import pytest
from tidewater_toolkit.testing import ACCOUNT

from tidewater_s3 import policy_size as PS
from tidewater_s3 import setup as SETUP
from tidewater_s3.access_points import Point
from tidewater_s3.grants import Grant, access_plan, policy, with_grants
from tidewater_s3.network import plan_network
from tidewater_s3.recipe import BucketRequest, PlanRefused, build_plan
from tidewater_s3.settings import Settings

from test_bucket_policy_read import B, S, bucket, but, statements  # noqa: F401  (the fixture: a managed bucket)
from test_s3_round_trip import backend  # noqa: F401  (the fixture: Moto, or the sample with no network)

REGION = "us-east-1"


def person(name, mode="read", folder=""):
    return Grant.parse(f"person:{ACCOUNT}:{name}", mode, folder)


def role(name, mode="read", folder=""):
    return Grant.parse(f"arn:aws:iam::{ACCOUNT}:role/{name}", mode, folder)


def crowd(n, mode="read-write"):
    return [person(f"made-up-person-{i:02}", mode) for i in range(n)]


def found(items=()):
    """What describe() gives for a managed bucket with these grants."""
    p = build_plan(BucketRequest("sales", "ledger", "dev", "internal", 90), Settings(), ACCOUNT, name="b")
    tags = {**p.expected["tags"], **{g.sid: g.value for g in items}}
    return {**p.expected, "tags": tags, "policy": policy("b", items)}


def add(items, g):
    return access_plan(ACCOUNT, Settings(), "b", REGION, found(items), g, False, None)


def fill(limit=PS.LIMIT):
    """As many people as fit under the limit."""
    n = 1
    while PS.size(policy("b", crowd(n + 1))) <= limit:
        n += 1
    return n


# ------------------------------------------------------------ sizes

def test_the_size_is_of_what_is_sent():
    plan = add(crowd(2), crowd(3)[2])
    sent = plan.calls[-1].parameters["Policy"]
    assert json.loads(sent) == plan.expected["policy"] and PS.size(plan.expected["policy"]) == len(sent.encode())
    assert PS.size(None) == 0 and PS.words(None) == "no policy"


@pytest.mark.parametrize("n, says", [(1, "0.1 KB"), (1024, "1 KB"), (1536, "1.5 KB"), (20480, "20 KB"), (20481, "20.1 KB")])
def test_sizes_are_rounded_up(n, says):
    assert PS.kb(n) == says


def test_letters_outside_ascii_count_as_s3_counts_them():
    assert PS.size({"a": "é"}) == len('{"a":"é"}'.encode())


# ------------------------------------------------------------ the limit

def test_exactly_the_limit_is_sent_and_one_more_byte_is_refused():
    pad = PS.LIMIT - PS.size({"Sid": ""})
    assert len(PS.checked({"Sid": "x" * pad})) == PS.LIMIT
    with pytest.raises(PlanRefused) as e:
        PS.checked({"Sid": "x" * (pad + 1)})
    assert e.value.problems == {"grants": "the policy would be 20.1 KB, over the 20 KB S3 allows. Make room first: take "
                                          "out access no one needs (tw-s3 revoke), then try again."}


def test_a_grant_too_many_is_refused_with_what_to_merge():
    n = fill()
    assert n < 45      # the policy is full before the bucket's 50 tags are
    assert add(crowd(n - 1), crowd(n)[-1]).calls
    with pytest.raises(PlanRefused) as e:
        add(crowd(n), person("one-more", "read-write"))
    words = e.value.problems["grants"]
    assert "over the 20 KB S3 allows. Make room first: merge Read/write on the whole bucket for " in words
    assert f"and {n + 1 - PS.SHOWN} more ({n + 1} grants) into one for a group they share (setting group_grants)" in words
    assert words.endswith("Revoke those (tw-s3 revoke), then add what replaces them.") and "\n" not in words


def test_a_grant_that_fills_the_policy_says_so():
    quiet, loud = fill(PS.NEAR - 1), fill()
    assert not any("filling up" in n for n in add(crowd(quiet - 1), crowd(quiet)[-1]).notes)
    [note] = [n for n in add(crowd(loud - 1), crowd(loud)[-1]).notes if "filling up" in n]
    assert "of the 20 KB S3 allows. To make room: merge" in note


def test_taking_access_away_works_on_a_full_policy():
    items = crowd(fill())
    plan = access_plan(ACCOUNT, Settings(), "b", REGION, found(items), items[0], True, None)
    assert plan.calls[0].operation == "PutBucketPolicy" and not any("filling up" in n for n in plan.notes)


def test_a_rebuilt_recipe_over_the_limit_is_refused_too():
    items = crowd(fill() + 1)
    base = build_plan(BucketRequest("sales", "ledger", "dev", "internal", 90), Settings(), ACCOUNT, name="b")
    with pytest.raises(PlanRefused, match="Make room first: merge"):
        with_grants(base, {**base.expected["tags"], **{g.sid: g.value for g in items}}, Settings())


# ------------------------------------------------------------ which grants to merge

def texts(items):
    return [m.text for m in PS.merges(policy("b", items), items)]


def test_a_grant_another_one_covers_can_go():
    items = [role("etl", "read-write"), role("etl", "read", "in/"), role("other", "read", "in/")]
    # These are saved words: an older Read/write for a role (no delete), named as it is shown since 2026-12-23.
    assert texts(items) == ["etl's Read, can't list on in/ can go: their Read/write, can't delete on the whole bucket covers it"]
    today = [role("etl", "rw"), role("etl", "r", "in/"), role("other", "r", "in/")]
    assert texts(today) == ["etl's Read on in/ can go: their Read/write on the whole bucket covers it"]
    # Today's Read lists file names; an older Read/write never did, so it does not cover it.
    assert texts([role("etl", "read-write"), role("etl", "r", "in/")]) == []


def test_a_narrower_level_covers_nothing():
    assert texts([role("etl", "read"), role("etl", "write", "in/")]) == []


def test_folders_of_one_person_are_merged_above_them_and_it_says_what_that_opens():
    [text] = texts([person("ana", "read", f"data/{x}/") for x in "abc"])
    assert text == "merge ana's Read on data/a/, data/b/ and data/c/ into one on data/, which also opens what else is there"
    [text] = texts([role("etl", "read", "in/"), role("etl", "read", "input/")])
    assert "into one on the whole bucket" in text      # in/ and input/ share letters, not a folder


def test_people_and_roles_are_not_merged_with_each_other_or_across_accounts_and_levels():
    other = Grant.parse("arn:aws:iam::444455556666:role/etl", "read")
    assert texts([person("ana"), role("etl"), other, role("load", "write"), Grant.parse("444455556666", "read")]) == []
    [text] = texts([role("etl"), role("load")])
    assert text == "merge Read, can't list on the whole bucket for etl and load (2 grants) into one for a role they share"


def test_nothing_is_named_twice_and_the_biggest_saving_comes_first():
    items = [person(f"p{i}", "read", "a/") for i in range(6)] + [person("p0", "read", "b/"), person("p0", "read", "c/")]
    found_ = PS.merges(policy("b", items), items)
    assert [m.saves for m in found_] == sorted((m.saves for m in found_), reverse=True)
    assert sum(len(m.parts) for m in found_) == len(frozenset().union(*(m.parts for m in found_)))


def test_the_saving_is_what_the_merge_really_saves():
    before = [role("etl", "read", "a/"), role("etl", "read", "b/")]
    [m] = PS.merges(policy("b", before), before)
    real = PS.size(policy("b", before)) - PS.size(policy("b", [role("etl")]))
    assert abs(m.saves - real) <= 2


# ------------------------------------------------------------ statements made by hand

def test_statements_that_differ_in_one_thing_are_named():
    doc = statements(*[but(Sid=f"S{i}", Principal={"AWS": "444455556666"}, Resource=f"arn:aws:s3:::b/{i}/*") for i in range(3)],
                     but(Sid="Else", Principal={"AWS": "444455556666"}, Effect="Deny", Resource="arn:aws:s3:::b/9/*"))
    assert [m.text for m in PS.merges(doc)] == ["merge statements S0, S1 and S2 into one (only their resources differ)"]


def test_statements_that_differ_in_two_things_are_not():
    assert PS.merges(statements(but(Sid="A", Action="s3:GetObject", Resource="arn:aws:s3:::b/1/*"),
                                but(Sid="B", Action="s3:PutObject", Resource="arn:aws:s3:::b/2/*"))) == []


@pytest.mark.parametrize("doc", [None, {}, {"Statement": None}, {"Statement": ["x", 7, {}, {}]},
                                 {"Statement": {"Effect": "Allow", "Principal": "*"}},
                                 {"Statement": [{"Principal": "*", "Action": "s3:Get*"}, {"Principal": {"AWS": ["1"]}, "Action": 5}]}])
def test_an_odd_policy_is_measured_not_a_crash(doc):
    assert isinstance(PS.size(doc), int) and isinstance(PS.advice(doc), str) and PS.near(doc) is None


# ------------------------------------------------------------ the other plans that write a policy

def test_an_access_points_own_policy_has_the_same_limit():
    people = tuple(Grant.parse(g.principal, g.mode, "in/") for g in crowd(45, "read"))
    doc = Point("in-read", "b", "in/", "read", "", people).policy(REGION, ACCOUNT)
    assert PS.size(doc) > PS.LIMIT
    with pytest.raises(PlanRefused) as e:
        PS.checked(doc, people, "principal")
    assert "merge Read on in/ for" in e.value.problems["principal"]


class Log:
    """The access-log bucket, with statements somebody added."""

    def __init__(self, n):
        self.doc = statements(*[but(Sid=f"Team{i}", Principal={"AWS": "444455556666"},
                                    Resource=f"arn:aws:s3:::logs/{i:04}/*") for i in range(n)])

    def get_bucket_policy(self, **kw):
        return {"Policy": json.dumps(self.doc)}


def test_setup_refuses_to_overfill_the_log_bucket_and_names_the_statements():
    n = 1
    while PS.size(Log(n + 1).doc) < PS.LIMIT - 200:
        n += 1
    plan = SETUP.SetupPlan.__new__(SETUP.SetupPlan)
    plan.calls, plan.already, plan.refused, plan.policies_read = [], [], [], {}
    SETUP._plan_inventory_writes(plan, Settings(), lambda *a: Log(n), ACCOUNT, REGION, "logs")
    [words] = plan.refused
    assert not plan.calls and words.startswith("logs: the policy would be ")
    assert "merge statements Team0, Team1, Team2 and" in words and words.endswith("then try again.")
    plan.refused = []
    SETUP._plan_inventory_writes(plan, Settings(), lambda *a: Log(3), ACCOUNT, REGION, "logs")
    assert plan.calls and not plan.refused


# ------------------------------------------------------------ shown, on the made-up account and on Moto

def test_the_size_is_on_the_pages_and_in_who(bucket):
    code, out, _ = bucket.run("who", B)
    assert code == 0 and "Bucket policy: " in out and " KB of the 20 KB S3 allows." in out and "filling up" not in out
    held = json.loads(bucket.run("who", B, "--json")[1])["policy_bytes"]
    assert 0 < held < 2000
    [f] = [f for f in bucket.tool.page(f"buckets/{B}", {}, None)["facts"] if f["label"] == "Policy size"]
    assert f["value"] == f"{PS.kb(held)} of the 20 KB S3 allows" and "To make room" not in f["details"]
    # The Access card has a row for the size only above three quarters of the limit, where it starts to matter;
    # the bucket's own page, above, shows it always.
    assert "Policy size" not in [f["label"] for f in bucket.tool.page(f"buckets/{B}/who", {}, None)["facts"]]


def test_a_policy_that_is_filling_up_says_what_to_merge(bucket):
    def teams(n):
        return statements(*[but(Sid=f"Team{i}", Principal={"AWS": "444455556666"}, Resource=f"arn:aws:s3:::{B}/{i:04}/*")
                            for i in range(n)])
    n = next(n for n in range(1, 400) if PS.size(teams(n)) >= PS.NEAR + 500)
    assert PS.size(teams(n)) < PS.LIMIT
    bucket.put(teams(n))
    out = bucket.run("who", B)[1]
    assert "Note: The bucket policy is filling up: " in out and f"merge statements Team0, Team1, Team2 and {n - 3} more" in out
    for page in ("", "/who"):
        [f] = [f for f in bucket.tool.page(f"buckets/{B}{page}", {}, None)["facts"] if f["label"] == "Policy size"]
        assert "To make room: merge statements" in f["details"]


# ------------------------------------------------------------ the check

def checked(bucket, *argv):  # noqa: F811
    return bucket.run("check", *argv)[:2]


def entry(bucket):  # noqa: F811
    code, out = checked(bucket, "--json")
    [found] = [e for e in json.loads(out)["buckets"] if e["bucket"] == B]
    return code, found


def teams(n):
    return statements(*[but(Sid=f"Team{i}", Principal={"AWS": "444455556666"}, Resource=f"arn:aws:s3:::{B}/{i:04}/*")
                        for i in range(n)])


FULL = next(n for n in range(1, 400) if PS.size(teams(n)) >= PS.NEAR)    # the first number of statements from 16 KB on


def test_the_check_is_silent_while_the_policy_has_room(bucket):  # noqa: F811
    assert "policy_size" not in entry(bucket)[1]
    out = checked(bucket)[1]
    assert "Policy size" not in out and "filling up" not in out
    bucket.put(teams(FULL - 1))
    assert "policy_size" not in entry(bucket)[1] and "Policy size" not in checked(bucket)[1]


def test_the_check_says_a_policy_is_filling_up_and_counts_no_difference(bucket):  # noqa: F811
    bucket.put(teams(FULL - 1))
    code, before = entry(bucket)                 # a policy made by hand is a difference already; its size adds none
    bucket.put(teams(FULL))
    after_code, after = entry(bucket)
    said = after.pop("policy_size")
    assert said.startswith("The bucket policy is filling up: ") and " KB of the 20 KB S3 allows. To make room: " in said
    assert f"merge statements Team0, Team1, Team2 and {FULL - 3} more" in said
    assert after_code == code and after["status"] == before["status"] and after["message"] == before["message"]
    assert len(after["differences"]) == len(before["differences"])
    out = checked(bucket)[1]
    assert f"      Policy size: {said}" in out and "A policy that is filling up is no difference" in out
    assert said in bucket.run("who", B)[1]       # the words tw-s3 who has


def test_the_kept_check_keeps_the_warning(bucket, tmp_path):  # noqa: F811
    bucket.put(teams(FULL))
    bucket.run("check", "--save", "--json")      # what the nightly timer runs
    kept = "".join(p.read_text() for p in (tmp_path / "state").rglob("*") if p.is_file() and p.suffix == ".json")
    assert "The bucket policy is filling up: " in kept
