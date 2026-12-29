"""Why a bucket is or is not public: the answer and one line each for the account's block, the bucket's block, the
policy and the ACL, on the bucket page.

Runs on the made-up account of sample mode, and on Moto in the extra run (TW_S3_TEST_MOTO=1). Offline either way.
"""

import itertools
import json
from types import SimpleNamespace

import pytest
from tidewater_toolkit.testing import ACCOUNT

from tidewater_s3 import acl as A
from tidewater_s3 import public_why as W
from tidewater_s3 import reach as R
from tidewater_s3.setup import role_policy

from test_acl_ownership_view import ALL_USERS, B, OFF, ON, REGION, S, account, bucket, fact, group  # noqa: F401
from test_s3_round_trip import backend  # noqa: F401

OPEN = {"Sid": "Anyone", "Effect": "Allow", "Principal": "*", "Action": "s3:GetObject", "Resource": f"arn:aws:s3:::{B}/*"}
NAMED = {**OPEN, "Principal": {"AWS": "arn:aws:iam::444455556666:root"}}
ALL_OFF = tuple(k for k, _ in R.SWITCHES)
NO_ACL = {"on": False, "grants": [], "error": None}
EVERYONE = [{"who": "anyone", "principal": ALL_USERS, "can": ["list"], "public": True}]


def acl(grants=(), error=None):
    return {"on": True, "grants": list(grants), "error": error}


def lines(policy=(), acl=NO_ACL, block=None, off=(), finding=False):  # noqa: A002
    """The five lines from readings: label -> value. off: the account's switches that are off, None for not read."""
    found = {"policy": {"Statement": list(policy)} if policy else None, "public_access_block": block}
    account_block = W.AccountBlock(off, "AWS answered AccessDenied." if off is None else "")
    got = W.explain(found, acl, account_block, B, finding)
    assert [label for label, _, _ in got] == [W.ANSWER, W.ACCOUNT, W.BUCKET, W.POLICY, W.GRANTS]
    assert all("\n" not in value and len(value) < 130 for _, value, _ in got)
    return {label: value for label, value, _ in got}


@pytest.fixture
def here(bucket, backend):  # noqa: F811
    def account_block(block):
        if backend is None:
            import boto3
            boto3.client("s3control", region_name=REGION).put_public_access_block(
                AccountId=bucket.aws.account_id(), PublicAccessBlockConfiguration=block)
        else:
            backend.account_block = block

    def policy(*statements):
        bucket.client.put_bucket_policy(Bucket=B, Policy=json.dumps({"Version": "2012-10-17", "Statement": list(statements)}))

    def shown():
        page = bucket.page()
        return {label: fact(page, label)["value"] for label in (W.ANSWER, W.ACCOUNT, W.BUCKET, W.POLICY, W.GRANTS)}
    return SimpleNamespace(**vars(bucket), account_block=account_block, policy=policy, shown=shown)


# ------------------------------------------------------------ on the page

def test_a_bucket_as_made_is_not_public_and_every_line_says_why(here):
    assert here.shown() == {
        W.ANSWER: "No", W.ACCOUNT: "Off: stops nothing", W.BUCKET: "On: stops public policies and public ACLs",
        W.POLICY: "Not written for anyone", W.GRANTS: "Off: ACLs let no one in"}
    assert [f["label"] for f in here.page()["facts"]].count(W.ANSWER) == 1


def test_an_open_policy_is_named_and_so_is_the_block_that_stops_it(here):
    here.policy(OPEN)
    assert here.shown()[W.ANSWER] == "No"
    assert here.shown()[W.POLICY] == "Written for anyone, but the bucket's block stops it"
    here.put("BucketOwnerEnforced", block=OFF)
    assert here.shown()[W.ANSWER] == "Yes: the bucket policy lets anyone in"
    assert here.shown()[W.POLICY] == "Written for anyone, and nothing stops it"
    assert fact(here.page(), W.POLICY)["details"] == "What it gives: read on all objects"
    here.account_block(ON)
    assert here.shown()[W.ANSWER] == "No"
    assert here.shown()[W.ACCOUNT] == "On: stops public policies and public ACLs"
    assert here.shown()[W.POLICY] == "Written for anyone, but the account's block stops it"


def test_an_acl_grant_for_everyone_is_named_and_so_is_the_block_that_stops_it(here):
    here.put("ObjectWriter", group(ALL_USERS, "READ"), OFF)
    assert here.shown()[W.ANSWER] == "Yes: the bucket ACL lets anyone in"
    assert here.shown()[W.GRANTS] == "Has a grant for everyone, and nothing stops it"
    assert fact(here.page(), W.GRANTS)["details"] == "anyone can list"
    here.account_block({**OFF, "IgnorePublicAcls": True})
    assert here.shown()[W.ANSWER] == "No"
    assert here.shown()[W.ACCOUNT] == "Partly on: does not stop new public ACLs, new public policies, public policies"
    assert here.shown()[W.GRANTS] == "Has a grant for everyone, but the account's block stops it"


def test_the_rest_of_the_page_agrees_with_the_answer(here):
    here.policy(OPEN)
    here.put("BucketOwnerEnforced", block=OFF)
    assert "Something here is open to anyone" in fact(here.page(), "Who can reach it")["details"]
    here.account_block(ON)
    notes = fact(here.page(), "Who can reach it")["details"]
    assert "Something here is open" not in notes and "the account's Block Public Access stops it" in notes
    assert "the account's own stops all of it" in notes and "not read here" not in notes


def test_an_account_block_that_cannot_be_read_is_said_and_the_page_still_shows(here, monkeypatch):
    here.policy(OPEN)
    here.put("BucketOwnerEnforced", block=OFF)
    real = here.aws.client

    def client(service, region):
        if service == "s3control":
            e = Exception("Access Denied")
            e.response = {"Error": {"Code": "AccessDenied"}}
            raise e
        return real(service, region)
    monkeypatch.setattr(here.aws, "client", client)
    assert here.shown()[W.ACCOUNT] == "Could not be read"
    assert here.shown()[W.ANSWER] == "Yes, unless the account's block stops it"


# ------------------------------------------------------------ reading the account's block

class Control:
    def __init__(self, answer):
        self.answer = answer

    def get_public_access_block(self, AccountId):
        assert AccountId == ACCOUNT
        if isinstance(self.answer, str):
            e = Exception(self.answer)
            e.response = {"Error": {"Code": self.answer}}
            raise e
        return self.answer


def test_the_account_block_as_s3_answers_it():
    assert W.account_block(Control({"PublicAccessBlockConfiguration": ON}), ACCOUNT) == W.AccountBlock(())
    assert W.account_block(Control({"PublicAccessBlockConfiguration": OFF}), ACCOUNT).off == ALL_OFF
    assert W.account_block(Control(W.NOT_SET), ACCOUNT) == W.AccountBlock(ALL_OFF)
    for damaged in (None, [], {}, {"PublicAccessBlockConfiguration": {k: "true" for k in ALL_OFF}}):
        assert W.account_block(Control(damaged), ACCOUNT).off == ALL_OFF      # never taken as blocked


def test_a_refused_read_names_the_permission_and_another_failure_does_not():
    refused = W.account_block(Control("AccessDenied"), ACCOUNT)
    assert refused.off is None and "s3:GetAccountPublicAccessBlock" in refused.error and "tw-s3 setup" in refused.error
    busy = W.account_block(Control("SlowDown"), ACCOUNT)
    assert busy.off is None and "AWS was busy" in busy.error and "tw-s3 setup" not in busy.error


def test_the_role_may_read_the_account_block_and_never_change_it():
    allowed = {a for st in role_policy(managed=[B])["Statement"] if st["Effect"] == "Allow" for a in st["Action"]}
    assert "s3:GetAccountPublicAccessBlock" in allowed and "s3:PutAccountPublicAccessBlock" not in allowed


# ------------------------------------------------------------ every mix of the two blocks

MIXES = list(itertools.product((True, False), repeat=4))


@pytest.mark.parametrize("ours,theirs", list(itertools.product(MIXES, repeat=2)))
def test_s3_takes_the_stricter_of_the_two_blocks_switch_by_switch(ours, theirs):
    block = dict(zip(ALL_OFF, ours))
    off = tuple(k for k, on in zip(ALL_OFF, theirs) if not on)
    policy_stopped = block["RestrictPublicBuckets"] or "RestrictPublicBuckets" not in off
    acl_stopped = block["IgnorePublicAcls"] or "IgnorePublicAcls" not in off
    got = lines([OPEN], acl(EVERYONE), block, off)
    assert ("nothing stops it" in got[W.POLICY]) is (not policy_stopped)
    assert ("nothing stops it" in got[W.GRANTS]) is (not acl_stopped)
    names = [n for n, stopped in (("bucket policy", policy_stopped), ("bucket ACL", acl_stopped)) if not stopped]
    assert got[W.ANSWER].startswith("Yes: ") is bool(names) and all(n in got[W.ANSWER] for n in names)
    if not names:
        assert got[W.ANSWER] == "No"


def test_both_blocks_are_named_when_both_stop_it():
    assert lines([OPEN], block=ON)[W.POLICY] == "Written for anyone, but the account's block and the bucket's block stop it"
    both = lines([OPEN], acl(EVERYONE), OFF, ALL_OFF)
    assert both[W.ANSWER] == "Yes: the bucket policy and the bucket ACL let anyone in"


# ------------------------------------------------------------ the policy and the ACL

def test_the_policy_line():
    assert lines()[W.POLICY] == "No policy, so it lets no one in"
    assert lines([NAMED])[W.POLICY] == lines([{**OPEN, "Effect": "Deny"}])[W.POLICY] == "Not written for anyone"
    fixed = {**OPEN, "Condition": {"StringEquals": {"aws:PrincipalOrgID": "o-example123"}}}
    https = {**OPEN, "Condition": {"Bool": {"aws:SecureTransport": "true"}}}
    assert lines([fixed], off=ALL_OFF)[W.ANSWER] == "No"
    assert lines([https], off=ALL_OFF)[W.ANSWER] == "Yes: the bucket policy lets anyone in"


def test_the_policy_line_says_what_an_open_statement_gives():
    others = {"Effect": "Allow", "Principal": "*", "NotAction": "s3:DeleteObject", "NotResource": f"arn:aws:s3:::{B}/private/*"}
    found = {"policy": {"Statement": [OPEN, OPEN, others]}}
    [details] = [d for label, _, d in W.explain(found, NO_ACL, W.AccountBlock(()), B) if label == W.POLICY]
    assert details == "What it gives: read on all objects; everything except delete on all but private/"


def test_the_acl_line():
    assert lines(acl=acl(), off=ALL_OFF)[W.GRANTS] == "No grant for everyone"
    unread = lines(acl=acl(error="(AccessDenied)."), off=ALL_OFF)
    assert unread[W.GRANTS] == "Could not be read" and unread[W.ANSWER] == "Not known: its ACL could not be read"
    stopped = lines(acl=acl(error="(AccessDenied)."), block=ON, off=ALL_OFF)
    assert stopped[W.GRANTS] == "Could not be read, but the bucket's block stops public ACLs" and stopped[W.ANSWER] == "No"


def test_a_file_shared_by_an_acl_of_its_own_is_not_ruled_out():
    assert lines(acl=acl(), off=ALL_OFF)[W.ANSWER] == lines(acl=acl(), off=None)[W.ANSWER] == "No, but a single file may be"
    assert lines(acl=acl(), block=ON, off=ALL_OFF)[W.ANSWER] == lines(acl=acl())[W.ANSWER] == "No"


def test_an_account_block_not_read_is_never_taken_as_blocking_or_as_off():
    got = lines([OPEN], acl(EVERYONE), OFF, None)
    assert got[W.ANSWER] == "Yes, unless the account's block stops it" and got[W.ACCOUNT] == "Could not be read"
    for label in (W.POLICY, W.GRANTS):
        assert got[label].endswith("unless the account's block stops it, which could not be read")
    assert lines([OPEN], block=ON, off=None)[W.ANSWER] == "No"     # the bucket's own block is enough


def test_an_access_analyzer_finding_is_not_contradicted():
    assert lines(finding=True)[W.ANSWER] == "Perhaps: IAM Access Analyzer says anyone can reach it"
    assert lines([OPEN], off=ALL_OFF, finding=True)[W.ANSWER].startswith("Yes: ")
