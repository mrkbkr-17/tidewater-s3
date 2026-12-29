"""The account's own Block Public Access counts wherever the tool says whether a bucket is open: tw-s3 who, the Access
card, How to access, access points and the Exposure score, so they agree with the bucket page (public_why.py).

S3 takes the stricter of the account's block and the bucket's, switch by switch. An account block that cannot be read
is never taken as blocking. Runs on the made-up account of sample mode, and on Moto in the extra run
(TW_S3_TEST_MOTO=1). Offline either way.
"""

import json

import pytest

from tidewater_s3 import access as ACCESS
from tidewater_s3 import access_points as AP
from tidewater_s3 import acl as A
from tidewater_s3 import exposure as E
from tidewater_s3 import public_why as W
from tidewater_s3 import reach as R

from test_access_points_view import ACCOUNT as POINT_ACCOUNT, B as POINT_B, here as points  # noqa: F401
from test_access_points_view import statement
from test_acl_ownership_view import ALL_USERS, B, OFF, ON, REGION, S, bucket, fact, group  # noqa: F401
from test_public_why import OPEN, here  # noqa: F401
from test_s3_round_trip import backend  # noqa: F401

KEYS = [k for k, _ in R.SWITCHES]
STOPS_POLICIES = {**OFF, "RestrictPublicBuckets": True}
STOPS_ACLS = {**OFF, "IgnorePublicAcls": True}


def refuse_control(aws, monkeypatch, code="AccessDenied"):
    real = aws.client

    def client(service, region):
        if service == "s3control":
            e = Exception(code)
            e.response = {"Error": {"Code": code}}
            raise e
        return real(service, region)
    monkeypatch.setattr(aws, "client", client)


def who(here):  # noqa: F811
    return json.loads(here.run("who", B, "--json"))


def card(here):  # noqa: F811
    return here.tool.page(f"buckets/{B}/who", {}, None)


# ------------------------------------------------------------ tw-s3 who

def test_who_counts_the_accounts_block_for_a_policy_written_for_anyone(here):  # noqa: F811
    here.policy(OPEN)
    here.put("BucketOwnerEnforced", block=OFF)
    doc = who(here)
    assert (doc["public"], doc["public_off"], doc["account_off"]) == ("not fully blocked", KEYS, KEYS)
    assert R.is_open(doc) and "Something here is open to anyone" in doc["notes"][0]
    assert "the account's own does not stop all of it either" in " ".join(doc["notes"])
    here.account_block(ON)
    doc = who(here)
    assert (doc["public"], doc["public_off"], doc["account_off"]) == ("blocked", KEYS, [])     # public_off: the bucket's own
    assert not R.is_open(doc) and "the account's Block Public Access stops it" in doc["notes"][0]
    assert "the account's own stops all of it" in " ".join(doc["notes"])
    assert f"Who can reach {B} ({REGION}); public access blocked:" in here.run("who", B)


def test_who_counts_the_accounts_block_for_an_acl_grant_for_everyone(here):  # noqa: F811
    here.put("ObjectWriter", group(ALL_USERS, "READ"), OFF)
    [grant] = [e for e in who(here)["entries"] if e["source"] == "acl"]
    assert grant["note"] == "open to anyone: no Block Public Access stops it" and R.is_open(who(here))
    here.account_block(STOPS_ACLS)
    doc = who(here)
    [grant] = [e for e in doc["entries"] if e["source"] == "acl"]
    assert grant["note"] == "the account's own Block Public Access stops it" and not R.is_open(doc)
    assert doc["public"] == "not fully blocked" and doc["account_off"] == [k for k in KEYS if k != "IgnorePublicAcls"]


def test_each_switch_is_judged_by_itself(here):  # noqa: F811
    """An account block that only ignores public ACLs does not stop a policy written for anyone."""
    here.policy(OPEN)
    here.put("BucketOwnerEnforced", block=OFF)
    here.account_block(STOPS_ACLS)
    assert R.is_open(who(here))
    here.account_block(STOPS_POLICIES)
    assert not R.is_open(who(here))


def test_an_account_block_that_cannot_be_read_is_never_taken_as_blocking(here, monkeypatch):  # noqa: F811
    here.policy(OPEN)
    here.put("ObjectWriter", group(ALL_USERS, "READ"), OFF)
    here.account_block(ON)
    real = here.aws.client
    monkeypatch.setattr(here.aws, "client", lambda service, region: (
        Refusing() if service == "s3control" else real(service, region)))
    doc = R.who_can_reach(here.aws, here.aws.account_id(), S, B, analyzer_for=lambda region: None)
    assert "account_off" not in doc and doc["public"] == "not fully blocked" and R.is_open(doc)
    assert any("may still stop public access, and was not read here" in n for n in doc["notes"])
    [grant] = [e for e in doc["entries"] if e["source"] == "acl"]
    assert grant["note"] == "open to anyone, unless the account's own Block Public Access stops it"


class Refusing:
    def get_public_access_block(self, **kw):
        e = Exception("Access Denied")
        e.response = {"Error": {"Code": "AccessDenied"}}
        raise e


def test_who_without_a_way_to_ask_s3_control_reads_as_before():
    assert W.account_off(object(), REGION, "111122223333") is None
    doc = R.reach_from({"public_access_block": None}, B, REGION, S, None)
    assert "account_off" not in doc and doc["public"] == "not fully blocked"


@pytest.mark.parametrize("bucket_block,account,public", [
    (ON, None, "blocked"), (ON, KEYS, "blocked"), (OFF, None, "not fully blocked"), (OFF, [], "blocked"),
    (OFF, KEYS, "not fully blocked"), (STOPS_ACLS, ["IgnorePublicAcls"], "blocked"),
    (STOPS_ACLS, ["RestrictPublicBuckets"], "not fully blocked")])
def test_public_is_the_stricter_of_the_two(bucket_block, account, public):
    doc = R.reach_from({"public_access_block": bucket_block}, B, REGION, S, None, account_off=account)
    assert doc["public"] == public and doc["public_off"] == R.switches_off(bucket_block)
    assert doc.get("account_off") == account


def test_the_acl_note_names_the_block_that_stops_it():
    acl = {"on": True, "error": None, "grants": [{"who": "anyone", "principal": ALL_USERS, "can": ["list"], "public": True}]}

    def note(off, account=None):
        return A.entries(acl, off, account)[0]["note"]
    assert note([]) == note([], KEYS) == "this bucket's Block Public Access stops it"
    assert note(KEYS) == "open to anyone, unless the account's own Block Public Access stops it"
    assert note(KEYS, []) == "the account's own Block Public Access stops it"
    assert note(KEYS, KEYS) == "open to anyone: no Block Public Access stops it"


# ------------------------------------------------------------ the Access card and How to access

def test_the_access_card_agrees_with_the_bucket_page(here):  # noqa: F811
    here.policy(OPEN)
    here.put("BucketOwnerEnforced", block=OFF)
    assert (card(here)["status"], card(here)["tone"]) == ("Open to anyone", "attention")
    assert here.shown()[W.ANSWER].startswith("Yes")
    here.account_block(ON)
    page = card(here)
    assert (page["status"], page["tone"]) == ("Closed to the public", "ok")
    # "Public" in the folded part, once everyone who can open the bucket is listed (access_card.folded).
    public = next(f for f in page["facts"] if f["label"] in ("Public access", "Public"))
    assert public["details"].startswith("Block Public Access, S3's switch that keeps the public out, is fully on. ")
    assert here.shown()[W.ANSWER] == "No"


def test_the_access_card_when_the_accounts_block_cannot_be_read(here, monkeypatch):  # noqa: F811
    here.put("BucketOwnerEnforced", block=OFF)
    here.account_block(ON)
    refuse_control(here.aws, monkeypatch)
    page = card(here)
    assert (page["status"], page["tone"]) == ("Not fully closed to the public", "attention")


def test_how_to_access_says_signed_requests_only_when_either_block_is_fully_on(here):  # noqa: F811
    def https():
        return next(c for c in json.loads(here.run("access", B, "--json"))["copies"] if c["key"] == "https")["details"]
    assert "signed requests only" in https()
    here.put("BucketOwnerEnforced", block=OFF)
    assert "signed requests only" not in https()
    here.account_block(STOPS_POLICIES)
    assert "signed requests only" not in https()
    here.account_block(ON)
    assert "signed requests only (public access is blocked)" in https()
    line = next(n for n in json.loads(here.run("access", B, "--json"))["notes"] if n["key"] == "who")["value"]
    assert line.endswith("public access blocked")


def test_how_to_access_from_readings():
    found = {"public_access_block": OFF}
    assert "signed requests" in ACCESS.access_doc(found, B, REGION, S, {"entries": [], "notes": [], "public": "blocked"})["copies"][1]["details"]
    assert "signed requests" not in ACCESS.access_doc(found, B, REGION, S, None)["copies"][1]["details"]


# ------------------------------------------------------------ access points

def set_account(points, backend, block):  # noqa: F811
    if backend is None:
        import boto3
        boto3.client("s3control", region_name=REGION).put_public_access_block(
            AccountId=POINT_ACCOUNT, PublicAccessBlockConfiguration=block)
    else:
        backend.account_block = block


def test_a_point_open_to_anyone_is_stopped_by_the_accounts_block(points, backend):  # noqa: F811
    points.make("wide", statement("wide"), block=OFF)
    points.unblock()
    assert points.points()["wide"]["anyone"] == "yes"
    set_account(points, backend, STOPS_ACLS)          # not the switch that stops a policy written for anyone
    assert points.points()["wide"]["anyone"] == "yes"
    set_account(points, backend, ON)
    assert points.points()["wide"]["anyone"] == "blocked"
    assert "Block Public Access stops it" in points.text()
    page = points.page()
    assert page["rows"][0]["status"] != "Open to anyone" and "none lets anyone in" in page["line"]
    assert points.page("/wide")["status"] != "Open to anyone"
    assert not any("lets anyone in" in f["value"] for f in points.card())


def test_the_accounts_block_is_asked_only_when_the_buckets_does_not_stop_it():
    class Client:
        def __init__(self, block):
            self.block = block

        def get_public_access_block(self, **kw):
            if self.block is None:
                raise RuntimeError("no answer")
            return {"PublicAccessBlockConfiguration": self.block}

    class Control:
        asked = 0

        def __init__(self, block):
            self.block = block

        def get_public_access_block(self, AccountId):
            Control.asked += 1
            if self.block is None:
                raise RuntimeError("no answer")
            return {"PublicAccessBlockConfiguration": self.block}

    def stops(bucket_block, *account):
        return AP.bucket_block(Client(bucket_block), POINT_B, POINT_ACCOUNT, *map(Control, account))().get("RestrictPublicBuckets") is True
    assert stops(ON, OFF) and Control.asked == 0
    assert stops(OFF, ON) and stops(OFF, STOPS_POLICIES) and stops(None, ON) and Control.asked == 3
    assert not stops(OFF, OFF) and not stops(OFF, STOPS_ACLS) and not stops(OFF, None) and not stops(OFF)
    with pytest.raises(RuntimeError):
        stops(None)           # as before: settle_open then says the point is open, so somebody looks


# ------------------------------------------------------------ the Exposure score

def facts(off, account=None, **more):
    return {"public_off": off, "public_policy": False, "other_accounts": 0, "other_by_grant": 0, "tls_only": True,
            "encryption": "AES256", "kms_expected": False, **({} if account is None else {"account_off": account}), **more}


@pytest.mark.parametrize("off,account,ok,line", [
    ([], None, True, "Block Public Access on"),
    ([], KEYS, True, "Block Public Access on"),
    (KEYS, None, False, "Block Public Access off"),
    (KEYS, KEYS, False, "Block Public Access off"),
    (KEYS, [], True, "Block Public Access on for the whole account; the bucket's own is off"),
    (KEYS[:1], [], True, "Block Public Access on for the whole account; the bucket's own is partly on"),
    (KEYS[:2], KEYS[1:], False, f"Block Public Access: 1 switch off ({KEYS[1]}), on the bucket and for the account"),
    (KEYS[:2], KEYS, False, f"Block Public Access: 2 switches off ({KEYS[0]}, {KEYS[1]})"),
    (KEYS, "junk", False, "Block Public Access off"),
])
def test_public_access_blocked_takes_the_stricter_of_the_two(off, account, ok, line):
    check = E.checks(facts(off, account))[0]
    assert (check["key"], check["ok"], check["line"]) == ("public_blocked", ok, line)
    assert E.score_of(E.checks(facts(off, account)), E.DEFAULT_WEIGHTS) == (100 if ok else 60)


def test_a_policy_for_anyone_that_the_accounts_block_stops_is_said():
    line = E.checks(facts(KEYS, [], public_policy=True))[0]["line"]
    assert line == ("Block Public Access on for the whole account (a policy statement is written for anyone; the block "
                    "stops it); the bucket's own is off")


def test_points_are_counted_with_the_stricter_of_the_two():
    open_point = [{"anyone": "yes"}]
    assert E.open_points(open_point, E.effective_off(facts(KEYS))) == 1
    assert E.open_points(open_point, E.effective_off(facts(KEYS, KEYS))) == 1
    assert E.open_points(open_point, E.effective_off(facts(KEYS, []))) == 0
    assert E.open_points(open_point, E.effective_off(facts(KEYS, ["IgnorePublicAcls"]))) == 0


def test_the_check_keeps_the_accounts_block_only_with_a_bucket_whose_own_has_a_switch_off(points, backend, monkeypatch):  # noqa: F811
    asked = []
    real = points.aws.client

    def client(service, region):
        found = real(service, region)
        if service == "s3control":
            ask = found.get_public_access_block

            def counted(**kw):
                asked.append(kw)
                return ask(**kw)
            if not getattr(ask, "counts", False):       # the same client is handed out each time: wrap it once
                counted.counts = True
                found.get_public_access_block = counted
        return found
    if backend is not None:
        monkeypatch.setattr(points.aws, "client", client)

    def kept():
        [entry] = [b for b in json.loads(points.run("check", "--json"))["buckets"] if b["bucket"] == POINT_B]
        return entry["exposure"]

    def score():
        points.run("check", "--save")
        [row] = [r for r in json.loads(points.run("exposure", "--json"))["rows"] if r["bucket"] == POINT_B]
        return row["score"], {c["key"]: c for c in row["checks"]}

    set_account(points, backend, ON)
    assert "account_off" not in kept() and asked == []          # every switch of the bucket's is on: nothing more is asked
    points.make("wide", statement("wide"), block=OFF)
    points.unblock()
    found = kept()
    assert found["account_off"] == [] and len(found["public_off"]) == 4 and "open_points" not in found
    if backend is not None:
        assert len(asked) == 1
    value, checks = score()
    assert value == 100 and checks["public_blocked"]["line"].startswith("Block Public Access on for the whole account")
    set_account(points, backend, OFF)
    found = kept()
    assert found["account_off"] == KEYS and found["open_points"] == 1
    value, checks = score()
    assert value == 35 and not checks["public_blocked"]["ok"] and not checks["own_account"]["ok"]


def test_the_check_leaves_out_an_accounts_block_it_cannot_read(points, backend, monkeypatch):  # noqa: F811
    set_account(points, backend, ON)
    points.unblock()
    real = points.aws.client
    monkeypatch.setattr(points.aws, "client", lambda service, region: (
        Lacking(real(service, region)) if service == "s3control" else real(service, region)))
    [entry] = [b for b in json.loads(points.run("check", "--json"))["buckets"] if b["bucket"] == POINT_B]
    assert "account_off" not in entry["exposure"] and len(entry["exposure"]["public_off"]) == 4
    assert not E.checks(entry["exposure"])[0]["ok"]


class Lacking:
    """S3 Control as a role without s3:GetAccountPublicAccessBlock sees it."""

    def __init__(self, real):
        self.real = real

    def __getattr__(self, name):
        return getattr(self.real, name)

    def get_public_access_block(self, **kw):
        e = Exception("Access Denied")
        e.response = {"Error": {"Code": "AccessDenied"}}
        raise e
