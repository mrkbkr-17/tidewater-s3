"""Odd and large bucket policies: every view reads them without a crash and says plainly when anyone gets in.

Runs on the made-up account of sample mode, and on Moto in the extra run (TW_S3_TEST_MOTO=1), where the policy goes
through real requests and comes back as text. Offline either way. Both keep policies S3 itself would refuse, which is
the point: what a view cannot make sense of must be shown, never hidden or fatal.
"""

import io
import json
import os
from types import SimpleNamespace

import pytest
from botocore import xform_name
from tidewater_toolkit.testing import ACCOUNT

from tidewater_s3 import exposure as E
from tidewater_s3 import openness as O
from tidewater_s3 import reach as R
from tidewater_s3.aws import AwsAccess
from tidewater_s3.change import plan_adopt
from tidewater_s3.cli import main
from tidewater_s3.grants import DELEGATE_SID, delegation_statement
from tidewater_s3.lens import lens_allowed
from tidewater_s3.network import SID as NETWORK_SID
from tidewater_s3.recipe import BucketRequest, PlanRefused, build_plan, tls_only_policy
from tidewater_s3.sample import SampleAws
from tidewater_s3.settings import Settings
from tidewater_s3.state import State
from tidewater_s3.tiering import inventory_allowed
from tidewater_s3.web import BucketsTool

from test_s3_round_trip import backend  # noqa: F401  (the fixture: Moto, or the sample with no network)

MOTO = os.environ.get("TW_S3_TEST_MOTO") == "1"
REGION = "us-east-1"
OTHER = "9" * 12
S = Settings(regions=(REGION,))
WANTED = BucketRequest("sales", "reports", "dev", "internal", 90, REGION)
PLAN = build_plan(WANTED, S, ACCOUNT)
B = PLAN.bucket
OPEN = {"Sid": "Open", "Effect": "Allow", "Principal": "*", "Action": "s3:GetObject", "Resource": f"arn:aws:s3:::{B}/*"}
TLS = tls_only_policy(B)["Statement"]
OFF = {k: False for k, _ in R.SWITCHES}


def but(**changes):
    """OPEN with some parts changed; a part set to None is left out."""
    return {k: v for k, v in {**OPEN, **changes}.items() if v is not None}


@pytest.fixture
def bucket(backend, tmp_path, monkeypatch):  # noqa: F811
    """A bucket the tool made, whose policy a test then replaces by hand."""
    aws = AwsAccess() if backend is None else SampleAws(backend)
    if backend is not None:
        aws.sample = False
    client = aws.s3(REGION)
    if backend is None:
        import boto3
        client = boto3.client("s3", region_name=REGION)    # the tool's own client may not do everything a person can
    for call in PLAN.calls:
        getattr(client, xform_name(call.operation))(**call.parameters)
    settings = tmp_path / "settings.toml"
    settings.write_text(f'regions = ["{REGION}"]\nstate_dir = "{tmp_path.as_posix()}/state"\n')
    monkeypatch.setenv("TW_S3_SETTINGS", str(settings))

    def put(policy, block=None):
        client.put_bucket_policy(Bucket=B, Policy=policy if isinstance(policy, str) else json.dumps(policy))
        if block is not None:
            client.put_public_access_block(Bucket=B, PublicAccessBlockConfiguration=block)

    def run(*argv):
        out, err = io.StringIO(), io.StringIO()
        code = main(list(argv), aws=aws, out=out, err=err)
        return code, out.getvalue(), err.getvalue()

    def forget():
        """As a bucket someone else made: none of the tool's tags."""
        client.put_bucket_tagging(Bucket=B, Tagging={"TagSet": [{"Key": "Team", "Value": "made-up"}]})

    return SimpleNamespace(aws=aws, forget=forget, put=put, run=run, tool=BucketsTool(S, aws, State(tmp_path / "pages")))


def statements(*items):
    return {"Version": "2012-10-17", "Statement": list(items)}


ODD = {
    "one statement, not a list": {"Version": "2012-10-17", "Statement": OPEN},
    "no statements": statements(),
    "no statement key": {"Version": "2012-10-17"},
    "statements that are not objects": statements("junk", 7, None, ["x"], OPEN),
    "a list for a name": statements(but(Sid=["a", "b"])),
    "a number for a name": statements(but(Sid=7)),
    "no principal": statements(but(Principal=None)),
    "empty principal": statements(but(Principal={})),
    "every kind of principal": statements(but(Principal={
        "AWS": [f"arn:aws:iam::{OTHER}:root", OTHER, "AIDAMADEUPMADEUP"], "Service": ["a.amazonaws.com", "b.amazonaws.com"],
        "Federated": "cognito-identity.amazonaws.com", "CanonicalUser": "ab" * 32})),
    "numbers for actions and resources": statements(but(Action=7, Resource=8)),
    "objects for actions and resources": statements(but(Action={"a": 1}, Resource={"b": 2})),
    "no action, no resource": statements(but(Action=None, Resource=None)),
    "text for a condition": statements(but(Condition="junk")),
    "a list for a condition": statements(but(Condition=["junk"])),
    "odd parts in a condition": statements(but(Condition={"StringEquals": "x", "Bool": ["y"], "IpAddress": {"aws:SourceIp": {}}})),
    "a list for an effect": statements(but(Effect=["Allow"])),
    "the network rule's name, damaged": statements(*[but(Sid=NETWORK_SID, Effect="Deny", Condition=c) for c in (
        None, "junk", ["x"], {"StringNotEquals": "x"}, {"StringNotEquals": {"aws:SourceVpce": 7}})]),
    "other letters": statements(but(Sid="Ünïcode 文", Resource=f"arn:aws:s3:::{B}/été 文/*")),
}


@pytest.mark.parametrize("policy", ODD.values(), ids=ODD)
def test_every_view_reads_an_odd_policy(bucket, policy):
    bucket.put(policy)
    for argv in (["who", B], ["access", B], ["check"], ["check", "--fix-plan"], ["network", B]):
        for extra in ([], ["--json"]):
            code, out, err = bucket.run(*argv, *extra)
            assert code in (0, 3) and out.strip() and "Traceback" not in err, (argv, code, out, err)
            assert "could not be read just now" not in out
            if extra:
                json.loads(out)
    _, out, _ = bucket.run("check", "--json")
    [entry] = [b for b in json.loads(out)["buckets"] if b["bucket"] == B]
    assert entry["status"] == "differs" and any(d["setting"] == "policy" for d in entry["differences"])
    for page in ("", "/who", "/access"):
        doc = bucket.tool.page(f"buckets/{B}{page}", {}, None)
        unread = [f for f in doc["facts"] if "could not" in f["value"] or "policy could not" in (f.get("details") or "")]
        # Moto has no IAM Access Analyzer, so the card rightly says that part is not checked; the policy itself is read.
        unread = [f for f in unread if not (MOTO and f["label"] == "Not checked"
                                            and f["value"].startswith("Could not read IAM Access Analyzer in ")
                                            and "policy could not" not in (f.get("details") or ""))]
        assert not unread, (page, unread)
    bucket.forget()
    if policy in (ODD["statements that are not objects"], ODD["the network rule's name, damaged"]):
        with pytest.raises(PlanRefused, match="in the AWS console first"):      # never written over (test_policy_edges.py)
            plan_adopt(bucket.aws.s3, ACCOUNT, S, B, WANTED)
    else:
        assert plan_adopt(bucket.aws.s3, ACCOUNT, S, B, WANTED).calls


def test_a_statement_that_is_no_list_is_named_when_the_bucket_is_adopted(bucket):
    bucket.put({"Version": "2012-10-17", "Statement": OPEN})
    bucket.forget()
    assert "This access rule is removed: Open." in " ".join(plan_adopt(bucket.aws.s3, ACCOUNT, S, B, WANTED).notes)


# ------------------------------------------------------------ large

def test_a_policy_at_s3s_limit_is_read_whole_and_shown_short(bucket):
    people = [f"arn:aws:iam::{OTHER}:user/made-up-{i:04}" for i in range(300)]
    big = statements(but(Sid="Big", Principal={"AWS": [*people, "*"]}),
                     *[but(Sid=f"S{i}", Principal={"AWS": OTHER}, Resource=f"arn:aws:s3:::{B}/{i}/*") for i in range(20)])
    size = len(json.dumps(big))
    assert 15_000 < size <= 20_480
    bucket.put(big, OFF)
    code, out, _ = bucket.run("who", B)
    assert code == 0 and max(map(len, out.splitlines())) < 700
    lines = out.splitlines()        # who can open it comes first, then the policy's own entries
    [at] = [i for i, line in enumerate(lines) if line.startswith("  anyone, arn:")]
    assert "and 296 more can read on all objects" in lines[at]
    assert "open to anyone" in lines[at + 1]
    found = json.loads(bucket.run("who", B, "--json")[1])
    assert len(found["entries"]) == 21 and all(p in found["entries"][0]["who"] for p in people)
    facts = bucket.tool.page(f"buckets/{B}/who", {}, None)["facts"]
    # But for the folded explanation of how the list was made, a fixed text with nothing of the policy in it.
    assert max(len(f["value"]) for f in facts if f["label"] != "How Tidewater worked this out") < 500


def test_many_statements_are_all_listed(bucket):
    bucket.put(statements(*[but(Sid=f"S{i}", Resource=f"arn:aws:s3:::{B}/{i}/*") for i in range(120)], *TLS))
    assert len(json.loads(bucket.run("who", B, "--json")[1])["entries"]) == 120


# ------------------------------------------------------------ open to anyone, said plainly

def test_an_open_policy_is_flagged_everywhere(bucket):
    bucket.put(statements(*TLS, but(Condition={"Bool": {"aws:SecureTransport": "true"}})), OFF)
    out = bucket.run("who", B)[1]
    assert "anyone can read on all objects" in out and "Something here is open to anyone" in out
    assert "note: open to anyone, unless Block Public Access stops it; its condition does not limit who gets in" in out
    page = bucket.tool.page(f"buckets/{B}/who", {}, None)
    assert page["status"] == "Open to anyone" and page["tone"] == "attention"
    notes = json.loads(bucket.run("access", B, "--json")[1])["notes"]
    assert any("open to anyone" in (n.get("details") or "") for n in notes if n["key"] == "reach")
    [entry] = [b for b in json.loads(bucket.run("check", "--json")[1])["buckets"] if b["bucket"] == B]
    assert entry["exposure"]["public_policy"] is True


def test_the_bucket_block_still_stops_it(bucket):
    bucket.put(statements(*TLS, OPEN))
    page = bucket.tool.page(f"buckets/{B}/who", {}, None)
    assert page["status"] == "Closed to the public"
    assert "this bucket's Block Public Access stops it" in bucket.run("who", B)[1]


@pytest.mark.parametrize("sid", [s["Sid"] for s in TLS] + [DELEGATE_SID, NETWORK_SID])
def test_the_tools_own_statement_name_hides_nothing(bucket, sid):
    """A statement under one of the tool's names was left out (or called harmless) whatever it said."""
    bucket.put(statements(but(Sid=sid)), OFF)
    [entry] = json.loads(bucket.run("who", B, "--json")[1])["entries"]
    assert entry["source"] == "policy" and entry["who"] == "anyone" and entry["public"] is True


def test_the_tools_own_statements_are_still_known(bucket):
    bucket.put(statements(*TLS, delegation_statement(B, ACCOUNT)))
    [entry] = json.loads(bucket.run("who", B, "--json")[1])["entries"]
    assert entry["source"] == "access-points" and entry["public"] is False


NOBODY_NAMED = [
    {}, None, "junk", {"Bool": {"aws:SecureTransport": "true"}}, {"StringLike": {"aws:Referer": "https://example.com/*"}},
    {"StringEquals": {"aws:UserAgent": "made-up"}}, {"StringEquals": {"s3:prefix": "public/"}},
    {"IpAddress": {"aws:SourceIp": "0.0.0.0/0"}}, {"IpAddress": {"aws:SourceIp": ["192.0.2.0/24", "::/0"]}},
    {"IpAddress": {"aws:SourceIp": ["0.0.0.0/1", "128.0.0.0/1"]}}, {"IpAddress": {"aws:SourceIp": "junk"}},
    {"NotIpAddress": {"aws:SourceIp": "192.0.2.0/24"}}, {"StringNotEquals": {"aws:PrincipalAccount": OTHER}},
    {"StringLike": {"aws:PrincipalOrgID": "o-*"}}, {"StringLike": {"aws:PrincipalAccount": "*"}},
    {"StringEquals": {"aws:PrincipalAccount": "${aws:PrincipalAccount}"}}, {"ArnLike": {"aws:PrincipalArn": "arn:aws:iam::*:role/x"}},
    {"StringEqualsIfExists": {"aws:PrincipalOrgID": "o-madeup"}}, {"ForAllValues:StringEquals": {"aws:PrincipalOrgID": "o-madeup"}},
    {"Null": {"aws:PrincipalOrgID": "true"}}, {"StringEquals": {"aws:PrincipalTag/team": "x"}},
    {"DateGreaterThan": {"aws:CurrentTime": "2026-01-01T00:00:00Z"}}, {"ArnLike": {"aws:SourceArn": "arn:aws:s3:::*"}},
    {"StringLike": {"aws:userid": "*:made-up"}},
]
SOMEBODY = [
    {"StringEquals": {"aws:PrincipalOrgID": "o-madeup"}}, {"stringequals": {"AWS:principalorgid": ["o-a", "o-b"]}},
    {"StringEquals": {"aws:SourceVpce": "vpce-0madeup"}}, {"StringEquals": {"aws:SourceVpc": "vpc-0madeup"}},
    {"IpAddress": {"aws:SourceIp": ["192.0.2.0/24", "2001:db8::/32"]}}, {"IpAddress": {"aws:SourceIp": "192.0.2.7"}},
    {"StringEquals": {"aws:PrincipalAccount": OTHER}}, {"ArnLike": {"aws:PrincipalArn": f"arn:aws:iam::{OTHER}:role/*"}},
    {"StringEquals": {"s3:DataAccessPointAccount": OTHER}}, {"ArnLike": {"aws:SourceArn": "arn:aws:s3:::made-up"}},
    {"ForAnyValue:StringLike": {"aws:PrincipalOrgPaths": "o-madeup/r-ab12/*"}}, {"StringLike": {"aws:userid": "AROAMADEUP:*"}},
    {"Bool": {"aws:PrincipalIsAWSService": "true"}},
    {"Bool": {"aws:SecureTransport": "true"}, "StringEquals": {"aws:PrincipalOrgID": "o-madeup"}},
]


@pytest.mark.parametrize("condition", NOBODY_NAMED, ids=json.dumps)
def test_a_condition_that_names_nobody_is_open(condition):
    st = but(Condition=condition)
    assert O.open_to_anyone(st) is True
    assert R.reach_from({"policy": statements(st)}, B, REGION, S, None)["entries"][0]["public"] is True
    assert E.facts({"policy": statements(st)}, ACCOUNT)["public_policy"] is True


@pytest.mark.parametrize("condition", SOMEBODY, ids=json.dumps)
def test_a_condition_that_names_somebody_is_not_open(condition):
    st = but(Condition=condition)
    assert O.open_to_anyone(st) is False
    assert R.reach_from({"policy": statements(st)}, B, REGION, S, None)["entries"][0]["public"] is False
    assert E.facts({"policy": statements(st)}, ACCOUNT)["public_policy"] is False


def test_not_principal_and_deny():
    turned = but(Principal=None, NotPrincipal={"AWS": OTHER})
    assert O.open_to_anyone(turned) and not O.open_to_anyone({**turned, "Effect": "Deny"})
    assert not O.open_to_anyone(but(Principal=None, NotPrincipal="*"))      # everyone but everyone: nobody
    assert not O.open_to_anyone(but(Principal={"AWS": OTHER})) and not O.open_to_anyone(but(Principal=None))


# ------------------------------------------------------------ the Exposure checks on the same policies

@pytest.mark.parametrize("condition", [
    {"ArnLike": {"aws:PrincipalArn": f"arn:aws:iam::{OTHER}:role/*"}}, {"StringLike": {"aws:PrincipalAccount": OTHER}},
    {"StringEquals": {"s3:DataAccessPointAccount": OTHER}}])
def test_another_account_named_only_in_a_condition_is_counted(condition):
    assert E.facts({"policy": statements(but(Condition=condition))}, ACCOUNT)["other_accounts"] == 1


@pytest.mark.parametrize("change", [
    {"Resource": f"arn:aws:s3:::{B}/one-folder/*"}, {"Resource": f"arn:aws:s3:::{B}"},
    {"Condition": {"Bool": {"aws:SecureTransport": "false"}, "StringEquals": {"aws:PrincipalAccount": OTHER}}},
    {"Condition": {"Bool": {"aws:SecureTransport": "false", "aws:ViaAWSService": "true"}}}])
def test_a_narrower_denial_is_not_tls_only(change):
    assert E.facts({"policy": statements(TLS[0])}, ACCOUNT)["tls_only"] is True
    assert E.facts({"policy": statements({**TLS[0], **change})}, ACCOUNT)["tls_only"] is False


# ------------------------------------------------------------ the other readers of a policy

def test_log_bucket_readers_take_one_statement_or_junk():
    st = {"Effect": "Allow", "Principal": {"Service": "s3.amazonaws.com"}, "Action": "s3:PutObject",
          "Resource": "arn:aws:s3:::made-up-logs/*"}
    assert inventory_allowed({"Statement": st}, "made-up-logs", "inventory") and lens_allowed({"Statement": st}, st)
    assert not inventory_allowed({"Statement": ["junk", 7]}, "made-up-logs", "inventory")
