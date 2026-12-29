"""GET /v1/unused: the buckets nobody read, for Costs. Made-up data; an AWS access that fails the test when it is used."""

from __future__ import annotations

import dataclasses
import json
from datetime import datetime, timedelta, timezone

import pytest
from tidewater_toolkit import costs, unused
from tidewater_toolkit.testing import SECRET

from test_who_may_change import ADMIN, REFUSED
from tidewater_s3 import not_in_use as N
from tidewater_s3.history import History
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings, from_dict
from tidewater_s3.state import State, iso
from tidewater_s3.web import BucketsTool, S3Service, openapi_doc

NOW = datetime(2026, 12, 15, 12, tzinfo=timezone.utc)
AT = "2026-12-15T07:10:00+00:00"
OLD, NEVER_READ, NEW, USED = "ledger-old-use1-q2w8", "crm-old-use1-k3x9", "shop-prod-use1-w7c2", "models-prod-euw1-t8n5"


def day(n):
    return (NOW - timedelta(days=n)).date().isoformat()


def bucket(name, **more):
    return {"bucket": name, "region": "us-east-1", "status": "ok", "owner": "finance", "tags": {"Owner": "finance"}, "differences": [], **more}


READS = {OLD: {"from": day(300), "through": day(0), "last_read": day(120), "days": {}},
         NEVER_READ: {"from": day(200), "through": day(0), "days": {}},
         NEW: {"from": day(12), "through": day(0), "days": {}},
         USED: {"from": day(300), "through": day(0), "last_read": day(1), "days": {}}}
SIZES = {OLD: (900.0, 20.7), NEVER_READ: (10.0, 0.3), USED: (5.0, 0.1)}


def listed(buckets=None, reads=None, sizes=SIZES, **doc):
    kept = {"at": AT, "buckets": READS if reads is None else reads, "errors": [], **doc}
    buckets = [bucket(n) for n in (OLD, NEVER_READ, NEW, USED)] if buckets is None else buckets
    return unused.check(N.listed(unused.same_as, "buckets", kept, buckets, sizes, 90))


def one(**more):
    return listed([bucket(OLD, **more)])["things"][0]


def test_the_buckets_nobody_read_dearest_first():
    doc = listed()
    assert (doc["from"], doc["state"], doc["words"], doc["read_at"]) == ("s3", "ok", "", AT)
    assert [(t["name"], t["why"], t["amount"]) for t in doc["things"]] == [
        (OLD, "Last read 120 days ago", "20.70"), (NEVER_READ, "No reads in the 200 days its logs cover", "0.30")]
    assert doc["things"][0] == {
        "id": f"s3:{OLD}", "same_as": [unused.same_as(f"arn:aws:s3:::{OLD}")], "name": OLD, "kind": "Bucket",
        "why": "Last read 120 days ago", "region": "us-east-1", "project": None, "owner": "finance", "amount": "20.70",
        "url": f"/p/buckets/buckets?open={OLD}"}


@pytest.mark.parametrize("more, says", [
    ({"status": "unchecked"}, "the last check could not read this bucket"),
    ({"differences": [{"setting": "logging", "expected": {}, "found": None}]}, "its access logs are not set up as they should be")])
def test_a_bucket_that_is_only_little_known_says_so_and_has_no_amount(more, says):
    thing = one(**more)
    assert thing["why"] == f"Not sure: {says}. Last read 120 days ago" and thing["amount"] is None


def test_logs_that_were_not_read_to_the_end_say_so_too():
    says = "Not sure: its newest access logs are not read yet. Last read 120 days ago"
    cut = listed([bucket(OLD)], {OLD: {**READS[OLD], "cut": True}})
    refused = listed([bucket(OLD)], errors=[{"bucket": OLD, "region": "us-east-1", "error": "AccessDenied"}])
    for doc in (cut, refused):
        assert [(t["why"], t["amount"]) for t in doc["things"]] == [(says, None)]


def test_no_size_is_no_amount_and_never_zero():
    for sizes in ({}, {OLD: (900.0, None)}):
        thing = listed([bucket(OLD)], sizes=sizes)["things"][0]
        assert thing["amount"] is None and thing["why"] == "Last read 120 days ago. Its size is not known yet"


@pytest.mark.parametrize("dollars, text", [(0, "0.00"), (16, "16.00"), (0.004, "0.0040000000"), (None, None),
                                           (float("nan"), None), (float("inf"), None), (-1, None), (True, None), ("5", None)])
def test_the_amount_as_text(dollars, text):
    assert N.amount(dollars) == text


def test_kept_on_purpose_gone_and_high_speed_buckets_are_left_out():
    for more in ({"tags": {"Keep": ""}}, {"tags": {"Keep": "yes"}}, {"status": "missing"}, {"kind": "express"}):
        assert listed([bucket(OLD, **more), bucket(USED)])["things"] == []


@pytest.mark.parametrize("owner", [None, "", "  ", "a\nb", "arn:aws:iam::111122223333:user/sam", 7, "x" * 257])
def test_an_owner_the_list_cannot_take_is_not_known(owner):
    assert one(owner=owner)["owner"] is None


def test_days_are_counted_to_the_last_pass_not_to_now():
    # The pass stopped 100 days ago: a bucket read the day before it is not unused for that.
    old = (NOW - timedelta(days=100)).isoformat()
    assert listed([bucket(USED)], {USED: {**READS[USED], "last_read": day(101)}}, at=old)["things"] == []


def test_nothing_known_is_never_an_empty_list():
    def said(doc):
        assert doc["things"] == [] and doc["read_at"] is None
        return doc["state"], doc["words"]
    everything = [bucket(OLD)]
    for kept in ({}, None, {"at": "yesterday"}, {"at": "2026-12-15T07:10:00", "buckets": READS}):
        assert said(unused.check(N.listed(unused.same_as, "buckets", kept, everything, {}, 90))) == ("never", N.NO_PASS)
    assert said(listed([bucket(NEW)])) == ("never", N.TOO_SHORT)
    assert said(listed(everything, {OLD: {"days": {}, "logged": False}})) == ("never", N.NO_LOGS)
    assert said(listed(everything, {})) == ("never", N.NO_PASS)
    assert said(listed(everything, {OLD: {"days": {}}}, errors=[{"bucket": OLD, "error": "AccessDenied"}])) == ("failed", N.NOT_READ)
    assert listed([])["state"] == "ok"      # looked, and there is no bucket


def test_no_more_than_the_toolkit_takes_and_the_dearest_stay():
    names = [f"made-up-{n:04d}" for n in range(N.MAX_THINGS + 5)]
    doc = listed([bucket(n) for n in names], {n: READS[OLD] for n in names}, {n: (1.0, float(i + 1)) for i, n in enumerate(names)})
    assert len(doc["things"]) == N.MAX_THINGS == unused.MAX_THINGS and doc["things"][0]["name"] == names[-1]


# ------------------------------------------------------------------ the mark of the account

MINE, OTHER = "111122223333", "444455556666"


def is_of(doc, account):
    return unused.same_account(doc["account"], costs.fingerprint(account))


def marked(reads_mark, check_mark):
    kept = {"at": AT, "buckets": READS, "errors": [], "account": reads_mark}
    return unused.check(N.listed(unused.same_as, "buckets", kept, [bucket(OLD)], SIZES, 90, check_mark))


def test_the_list_says_its_account_by_a_mark_and_never_by_the_number():
    mark = N.account_mark(MINE)
    doc = marked(mark, mark)
    assert doc["things"] and is_of(doc, MINE) and not is_of(doc, OTHER) and MINE not in json.dumps(doc)


def test_what_was_kept_before_the_mark_makes_the_list_of_before():
    for old in (None, 7, MINE, "1.ab.cd"):
        doc = marked(old, N.account_mark(MINE))
        assert doc["things"] and "account" not in doc


def test_a_check_and_a_pass_of_two_accounts_make_no_list():
    for check_mark in (N.account_mark(OTHER), None):
        doc = marked(N.account_mark(MINE), check_mark)
        assert (doc["state"], doc["words"], doc["things"]) == ("never", N.MOVED, []) and "account" not in doc


def test_one_account_keeps_its_mark_and_another_gets_its_own(tmp_path):
    state = State(tmp_path / "state")
    first = N.account_mark(MINE, state)
    state.save_check({"buckets": []}, mark=first)
    unused._new_mark.cache_clear()          # as after a restart: a new mark would be another
    assert N.account_mark(MINE, state) == first != N.account_mark(OTHER, state)
    state.save_check(None, error="could not reach AWS")         # the last good check's buckets stay, and so does their mark
    assert state.last_check()["account"] == first


def test_a_mark_that_cannot_be_made_is_left_out(monkeypatch):
    monkeypatch.delattr(unused, "account_mark")
    assert N.account_mark(MINE) is None


# ------------------------------------------------------------------ the address

class NoAws:
    """Any use of AWS fails the test."""

    def __getattr__(self, name):
        raise AssertionError(f"AWS was asked: {name}")


def service(tmp_path, settings=None):
    state = State(tmp_path / "state", clock=lambda: NOW.timestamp())
    tool = BucketsTool.__new__(BucketsTool)
    settings = settings or from_dict({"regions": ["us-east-1"], "access_log_buckets": {"us-east-1": "made-up-logs"}})
    quiet = type("Quiet", (), {"sample": False})()
    BucketsTool.__init__(tool, settings, quiet, state, clock=lambda: NOW.timestamp())
    tool.aws = NoAws()
    return S3Service(tool, SECRET, openapi_doc=openapi_doc(), clock=lambda: NOW.timestamp())


def ask(svc, who, method="GET"):
    return svc.handle(method, "/v1/unused", who, b"")


def test_the_address_answers_from_what_is_kept_without_aws(tmp_path):
    svc = service(tmp_path)
    status, doc = ask(svc, ADMIN)
    assert (status, doc["state"], doc["words"]) == (200, "never", N.NO_PASS)
    state = svc.tool.state
    state.save_check({"buckets": [bucket(OLD), bucket(USED)]})
    state.save_access_reads({"at": AT, "buckets": READS, "errors": []})
    History(state.folder).merge({OLD: {day(1): [900.0, 5, 20.7]}}, {OLD: "us-east-1"})
    status, doc = ask(svc, ADMIN)
    assert status == 200 and doc == unused.check(doc)
    assert [(t["name"], t["amount"]) for t in doc["things"]] == [(OLD, "20.70")]


def test_who_gets_an_answer(tmp_path):
    svc = service(tmp_path)
    assert ask(svc, ADMIN)[0] == 200
    assert {ask(svc, who)[0] for who in REFUSED.values()} <= {401, 403}
    assert ask(svc, {})[0] == 401 and ask(svc, ADMIN, "POST")[0] in (400, 405)


def test_turned_off_says_so(tmp_path):
    s = from_dict({"regions": ["us-east-1"], "access_log_reads": False})
    assert ask(service(tmp_path, s), ADMIN)[1]["words"] == N.OFF


def test_the_sample_s_list_is_right_and_agrees_with_the_overview(tmp_path):
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path / "state")
    try:
        tool = BucketsTool(sm.settings, sm.aws, sm.state, clock=lambda: NOW.timestamp())
        doc = unused.check(tool.unused(None))
        buckets = sm.state.last_check()["result"]["buckets"]
        tile = tool.forgotten(buckets, History(sm.state.folder).read(), NOW)
        assert doc["state"] == "ok" and doc["things"] and is_of(doc, sm.aws.account_id())
        assert {t["name"] for t in doc["things"]} == set(tile["forgotten"])
        rows = {r["key"] for r in tool._list()["rows"]}         # the link opens a row that is there
        assert {t["url"].partition("?open=")[2] for t in doc["things"]} <= rows
        assert "111122223333" not in json.dumps([t for t in doc["things"] if "111122223333" not in t["name"]])
    finally:
        sm.close()
