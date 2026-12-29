"""Public reach and Block Public Access on made-up readings: the bucket's own block (every mix of its four switches,
damaged readings), policy statements for anyone in every shape (lists, NotPrincipal, Deny, conditions), a bucket
block that stops a public policy (mixed), Access Analyzer saying public, How to access, the Access card, and the
account's own block in tw-s3 setup. No AWS calls."""

from __future__ import annotations

import itertools
import json

import pytest

from tidewater_s3 import access as A
from tidewater_s3 import reach as R
from tidewater_s3.settings import from_dict
from tidewater_s3.setup import plan_setup

from test_access_tab import plain, sample, svc, tool  # noqa: F401  (fixtures: sample mode, nothing reaches AWS)
from test_setup_coverage import ACCOUNT, S as SETUP_S, FakeAws, err, ops

S = from_dict({})
B = "made-up-bucket"
REGION = "us-east-1"
KEYS = [k for k, _ in R.SWITCHES]
ALL_ON = {k: True for k in KEYS}
OPEN = {"Sid": "Open", "Effect": "Allow", "Principal": "*", "Action": "s3:GetObject",
        "Resource": f"arn:aws:s3:::{B}/*"}
OTHER = f"arn:aws:iam::{'9' * 12}:root"


def doc(pab=None, *statements, analyzer=None, **extra):
    found = {"public_access_block": pab, "policy": {"Statement": list(statements)} if statements else None, **extra}
    return R.reach_from(found, B, REGION, S, analyzer)


def combos():
    for bits in itertools.product((True, False), repeat=4):
        yield dict(zip(KEYS, bits))


# ------------------------------------------------------------ the bucket's own block

@pytest.mark.parametrize("pab", list(combos()), ids=lambda p: "".join("1" if v else "0" for v in p.values()))
def test_every_mix_of_the_four_switches(pab):
    d = doc(pab)
    off = [k for k in KEYS if not pab[k]]
    assert d["public_off"] == off
    assert d["public"] == ("blocked" if not off else "not fully blocked")
    assert R.fully_blocked(pab) is (not off)
    note = [n for n in d["notes"] if "Block Public Access" in n]
    if not off:
        assert note == []
    elif len(off) == 4:
        assert note[0].startswith("Block Public Access is not set on this bucket;")
    else:
        assert note[0].startswith("Block Public Access on this bucket does not stop ")
        for k, words in R.SWITCHES:
            assert (words in note[0].split(";")[0].split("stop ", 1)[1].split(", ")) is (k in off)
    if off:
        assert "account's own Block Public Access" in note[0] and "not read here" in note[0]


@pytest.mark.parametrize("pab", [None, {}, [], "on", 7, {k: "true" for k in KEYS}, {k: 1 for k in KEYS},
                                 {k: "false" for k in KEYS}, {**ALL_ON, "RestrictPublicBuckets": None},
                                 {"BlockPublicAcls": True}])
def test_damaged_or_missing_block_is_never_taken_as_blocking(pab):
    d = doc(pab)
    assert d["public"] == "not fully blocked" and d["public_off"]
    assert R.fully_blocked(pab) is False


def test_extra_keys_beside_all_four_still_block():
    assert doc({**ALL_ON, "Later": False})["public"] == "blocked"


def test_switches_are_listed_in_s3s_order():
    assert R.switches_off({"RestrictPublicBuckets": True, "BlockPublicAcls": True}) == [
        "IgnorePublicAcls", "BlockPublicPolicy"]


# ------------------------------------------------------------ statements for anyone

@pytest.mark.parametrize("principal,who,public", [
    ("*", "anyone", True),
    ({"AWS": "*"}, "anyone", True),
    ({"AWS": ["*"]}, "anyone", True),
    (["*"], "anyone", True),
    ({"AWS": ["*", OTHER]}, f"anyone, {OTHER}", True),
    ({"AWS": [OTHER, "*"]}, f"{OTHER}, anyone", True),
    ({"AWS": OTHER, "Service": "*"}, f"{OTHER}, anyone", True),
    ({"AWS": OTHER}, OTHER, False),
    ({"AWS": [OTHER]}, OTHER, False),
    ({"Service": "logging.s3.amazonaws.com"}, "Service logging.s3.amazonaws.com", False),
    ([], "no one", False),
])
def test_principal_shapes(principal, who, public):
    entry = doc(None, {**OPEN, "Principal": principal})["entries"][0]
    assert entry["who"] == who and entry["public"] is public
    assert R.is_anyone(principal) is public


def test_not_principal_with_allow_is_anyone_except():
    st = {k: v for k, v in OPEN.items() if k != "Principal"} | {"NotPrincipal": {"AWS": OTHER}}
    d = doc(None, st)
    assert d["entries"][0]["who"] == f"anyone except {OTHER}" and d["entries"][0]["public"] is True
    assert d["notes"][0].startswith("Something here is open to anyone")


def test_not_principal_with_deny_is_not_public():
    st = {k: v for k, v in OPEN.items() if k != "Principal"} | {"NotPrincipal": {"AWS": OTHER}, "Effect": "Deny"}
    d = doc(None, st)
    assert d["entries"][0]["who"] == f"anyone except {OTHER}" and d["entries"][0]["public"] is False
    assert R.text(d).splitlines()[1].startswith(f"  anyone except {OTHER} denied read")


def test_deny_to_anyone_and_a_conditioned_allow_are_not_public():
    d = doc(None, {**OPEN, "Effect": "Deny"},
            {**OPEN, "Sid": "Ip", "Condition": {"IpAddress": {"aws:SourceIp": "192.0.2.0/24"}}})
    assert [e["public"] for e in d["entries"]] == [False, False]
    assert not any(n.startswith(("Something here", "A policy statement")) for n in d["notes"])
    assert "only when" in R.text(d)


def test_statement_without_effect_reads_as_allow_and_public():
    st = {k: v for k, v in OPEN.items() if k != "Effect"}
    assert doc(None, st)["entries"][0]["public"] is True


def test_not_resource_reads_as_all_but():
    st = {k: v for k, v in OPEN.items() if k != "Resource"} | {"NotResource": f"arn:aws:s3:::{B}/private/*"}
    assert doc(None, st)["entries"][0]["where"] == "all but private/"
    assert doc(None, {**OPEN, "Resource": f"arn:aws:s3:::{B}"})["entries"][0]["where"] == "the bucket"
    assert doc(None, {k: v for k, v in OPEN.items() if k != "Resource"})["entries"][0]["where"] == "the bucket"


def test_one_statement_policy_is_read():
    d = R.reach_from({"policy": {"Statement": OPEN}}, B, REGION, S, None)
    assert d["entries"][0]["public"] is True


# ------------------------------------------------------------ mixed: a public policy and the bucket's block

@pytest.mark.parametrize("pab", list(combos()), ids=lambda p: "".join("1" if v else "0" for v in p.values()))
def test_public_policy_with_every_block(pab):
    d = doc(pab, OPEN)
    if pab["RestrictPublicBuckets"]:
        assert d["notes"][0].startswith("A policy statement is written for anyone, but this bucket's Block "
                                        "Public Access stops it")
    else:
        assert d["notes"][0].startswith("Something here is open to anyone")
    assert d["entries"][0]["public"] is True   # the statement itself is still listed as it is written


def test_analyzer_saying_public_wins_over_the_block():
    class Analyzer:
        def list_analyzers(self, **kw):
            return {"analyzers": [{"arn": "a", "name": "made-up", "type": "ACCOUNT", "status": "ACTIVE"}]}

        def list_findings_v2(self, **kw):
            return {"findings": [{"id": "f1"}]}

        def get_finding_v2(self, **kw):
            return {"findingDetails": [{"externalAccessDetails": {"isPublic": True, "action": ["s3:GetObject"]}}]}

    d = doc(ALL_ON, OPEN, analyzer=Analyzer())
    assert d["public"] == "blocked"
    assert d["notes"][0].startswith("Something here is open to anyone")


# ------------------------------------------------------------ How to access

@pytest.mark.parametrize("pab,blocked", [(ALL_ON, True), ({**ALL_ON, "IgnorePublicAcls": False}, False),
                                         (None, False), ({k: "true" for k in KEYS}, False), ("junk", False)])
def test_how_to_access_says_signed_only_when_fully_blocked(pab, blocked):
    found = {"public_access_block": pab}
    d = A.access_doc(found, B, REGION, S, R.reach_from(found, B, REGION, S, None))
    https = next(c for c in d["copies"] if c["key"] == "https")
    assert ("signed requests only" in https["details"]) is blocked
    who = next(n for n in d["notes"] if n["key"] == "who")
    assert who["value"].endswith("public access " + ("blocked" if blocked else "not fully blocked"))


TLS = {"Sid": "TlsOnly", "Effect": "Deny", "Principal": "*", "Action": "s3:*",
       "Condition": {"Bool": {"aws:SecureTransport": "false"}}}


@pytest.mark.parametrize("policy,tls", [
    ({"Statement": [TLS]}, True),
    ({"Statement": TLS}, True),                                     # one statement, no list
    ({"Statement": [{**TLS, "Condition": {"Bool": {"aws:SecureTransport": False}}}]}, True),
    ({"Statement": [{**TLS, "Effect": "Allow"}]}, False),
    ({"Statement": [{**TLS, "Condition": "junk"}]}, False),
    ({"Statement": [{**TLS, "Condition": {"Bool": "junk"}}]}, False),
    ({"Statement": ["junk", TLS]}, True),
    ("junk", False), (None, False), ({"Statement": "junk"}, False),
])
def test_how_to_access_reads_tls_only_from_any_policy_shape(policy, tls):
    d = A.access_doc({"policy": policy}, B, REGION, S, None)
    https = next(c for c in d["copies"] if c["key"] == "https")
    assert ("HTTPS only" in https["details"]) is tls


# ------------------------------------------------------------ the Access card (sample mode)

@pytest.mark.parametrize("pab,status,tone", [
    (ALL_ON, "Closed to the public", "ok"),
    ({**ALL_ON, "BlockPublicPolicy": False}, "Not fully closed to the public", "attention"),
    ({k: "true" for k in KEYS}, "Not fully closed to the public", "attention"),
])
def test_access_card_status(sample, svc, pab, status, tone):  # noqa: F811
    name = plain(sample)
    sample.aws.world.account_block = None        # the bucket's own block alone (test_account_block_agrees.py: both)
    sample.aws.world.buckets[name]["config"]["pab"] = pab
    code, page = svc("GET", f"/v1/pages/buckets/{name}/who")
    assert code == 200
    assert page["status"] == status and page["tone"] == tone
    who = next(f for f in page["facts"] if f["label"] == "Public access")
    assert ("on this bucket does not stop" in who["details"]) is (tone == "attention" and pab.get("BlockPublicAcls") is True)
    # A plain "Off." is said only with the block fully on.
    assert (who["value"] == "Off. This bucket's own settings don't share it with anyone outside your AWS account.") is (tone == "ok")
    assert who["value"].startswith("Off now, but S3's switch that keeps the public out is not fully on. ") is (tone == "attention")


def test_access_card_with_no_block_at_all(sample, svc):  # noqa: F811
    name = plain(sample)
    sample.aws.world.account_block = None
    sample.aws.world.buckets[name]["config"].pop("pab", None)
    code, page = svc("GET", f"/v1/pages/buckets/{name}/who")
    assert code == 200 and page["tone"] == "attention"
    who = next(f for f in page["facts"] if f["label"] == "Public access")
    assert "Block Public Access is not set on this bucket" in who["details"] and who["value"].startswith("Off now, but ")


# ------------------------------------------------------------ the account's own block (tw-s3 setup)

def account_plan(aws):
    return plan_setup(SETUP_S, aws.client, ACCOUNT, block_public_access=True)


def block_call(plan):
    return next((c for c in plan.calls if c.operation == "PutPublicAccessBlock" and c.service == "s3control"), None)


def test_account_block_not_set_is_planned_without_a_now_off_list():
    call = block_call(account_plan(FakeAws()))
    assert call.parameters["PublicAccessBlockConfiguration"] == ALL_ON
    assert call.parameters["AccountId"] == ACCOUNT and "now off" not in call.purpose


@pytest.mark.parametrize("pab", [p for p in combos() if not all(p.values()) and any(p.values())],
                         ids=lambda p: "".join("1" if v else "0" for v in p.values()))
def test_account_block_partly_on_names_what_is_off(pab):
    aws = FakeAws()
    aws.public_block = dict(pab)
    call = block_call(account_plan(aws))
    off = [k for k in KEYS if not pab[k]]
    assert call.purpose.endswith(f"(now off: {', '.join(off)})")
    assert call.parameters["PublicAccessBlockConfiguration"] == ALL_ON


def test_account_block_all_off_is_planned_as_new():
    aws = FakeAws()
    aws.public_block = {k: False for k in KEYS}
    assert "now off" not in block_call(account_plan(aws)).purpose


def test_account_block_on_is_already_done_even_with_extra_keys():
    aws = FakeAws()
    aws.public_block = {**ALL_ON, "Later": False}
    plan = account_plan(aws)
    assert block_call(plan) is None and "All public access blocked across the account" in plan.already


@pytest.mark.parametrize("answer", [{}, {"PublicAccessBlockConfiguration": None},
                                    {"PublicAccessBlockConfiguration": "junk"},
                                    {"PublicAccessBlockConfiguration": {k: "true" for k in KEYS}}])
def test_account_block_answer_damaged_is_planned_not_a_crash(answer, monkeypatch):
    from test_setup_coverage import _Client
    monkeypatch.setattr(_Client, "_s3control_get_public_access_block", lambda self, AccountId: answer)
    call = block_call(account_plan(FakeAws()))
    assert call is not None and call.parameters["PublicAccessBlockConfiguration"] == ALL_ON


def test_account_block_offline_plans_it():
    call = block_call(plan_setup(SETUP_S, None, None, block_public_access=True))
    assert call is not None and "now off" not in call.purpose


def test_account_block_read_refused_stops_the_plan():
    from botocore.exceptions import ClientError
    aws = FakeAws()
    aws.fail[("s3control", "get_public_access_block")] = "AccessDenied"
    with pytest.raises(ClientError):
        account_plan(aws)


def test_account_block_left_out_without_the_option():
    assert "PutPublicAccessBlock" not in [c.operation for c in plan_setup(SETUP_S, FakeAws().client, ACCOUNT).calls
                                          if c.service == "s3control"]


def test_reach_never_reads_the_account_block():
    class Found(dict):
        pass
    d = R.reach_from(Found(public_access_block=ALL_ON), B, REGION, S, None)
    assert d["public"] == "blocked" and json.dumps(d)
