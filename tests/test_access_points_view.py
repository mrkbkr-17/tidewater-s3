"""Access points shown as they are: the list, each point's policy in words and its network origin, VPC-only too.

Runs on the made-up account of sample mode, and on Moto in the extra run (TW_S3_TEST_MOTO=1), where points are made
and read through real requests. Offline either way.
"""

import io
import json
import os
from types import SimpleNamespace

import pytest
from botocore import xform_name
from tidewater_toolkit.testing import ACCOUNT as SAMPLE_ACCOUNT

from tidewater_s3 import access_points as AP
from tidewater_s3 import grants as GRANTS
from tidewater_s3 import point_words as PW
from tidewater_s3.aws import AwsAccess
from tidewater_s3.cli import main
from tidewater_s3.network import Rule
from tidewater_s3.recipe import BucketRequest, build_plan
from tidewater_s3.sample import SampleAws, SampleError
from tidewater_s3.settings import Settings
from tidewater_s3.state import State
from tidewater_s3.trouble import NO_PERMISSION
from tidewater_s3.web import BucketsTool

from test_s3_round_trip import backend  # noqa: F401  (the fixture: Moto, or the sample with no network)

REGION = "us-east-1"
ACCOUNT = "123456789012" if os.environ.get("TW_S3_TEST_MOTO") == "1" else SAMPLE_ACCOUNT     # Moto's own account
S = Settings(regions=(REGION,))
PLAN = build_plan(BucketRequest("sales", "reports", "dev", "internal", 90, REGION), S, ACCOUNT)
B = PLAN.bucket
VPC, OTHER_VPC = "vpc-0a1b2c3d4e5f60718", "vpc-0f0e0d0c0b0a09080"
OFF = {k: False for k in AP.ALL_ON}
ONLY_STOPS_NEW = {**OFF, "BlockPublicPolicy": True}


def arn(name):
    return AP.point_arn(REGION, ACCOUNT, name)


def statement(name, principal="*", action="s3:GetObject", path="/object/*", **more):
    return {"Effect": "Allow", "Principal": principal, "Action": action, "Resource": arn(name) + path, **more}


@pytest.fixture
def here(backend, tmp_path, monkeypatch):  # noqa: F811
    """A bucket the tool made, and a hand that makes access points on it."""
    aws = AwsAccess() if backend is None else SampleAws(backend)
    if backend is None:
        import boto3
        client, control = (boto3.client(s, region_name=REGION) for s in ("s3", "s3control"))
    else:
        aws.sample = False
        client, control = aws.s3(REGION), aws.client("s3control", REGION)
    for call in PLAN.calls:
        getattr(client, xform_name(call.operation))(**call.parameters)
    settings = tmp_path / "settings.toml"
    settings.write_text(f'regions = ["{REGION}"]\nstate_dir = "{tmp_path.as_posix()}/state"\n')
    monkeypatch.setenv("TW_S3_SETTINGS", str(settings))

    def make(name, *statements, vpc="", block=None):
        control.create_access_point(AccountId=ACCOUNT, Name=name, Bucket=B,
                                    PublicAccessBlockConfiguration=block or dict(AP.ALL_ON),
                                    **({"VpcConfiguration": {"VpcId": vpc}} if vpc else {}))
        if statements:
            control.put_access_point_policy(AccountId=ACCOUNT, Name=name, Policy=json.dumps(
                {"Version": "2012-10-17", "Statement": list(statements)}))

    def run(*argv):
        out, err = io.StringIO(), io.StringIO()
        code = main(list(argv), aws=aws, out=out, err=err)
        assert code in (0, 3) and "Traceback" not in err.getvalue(), (argv, code, out.getvalue(), err.getvalue())
        return out.getvalue()

    def points():
        return {p["name"]: p for p in json.loads(run("access-point", B, "list", "--json"))["access_points"]}

    tool = BucketsTool(S, aws, State(tmp_path / "pages"))
    return SimpleNamespace(aws=aws, client=client, control=control, make=make, run=run, points=points,
                           text=lambda: run("access-point", B, "list"),
                           tags=lambda: {t["Key"]: t["Value"] for t in client.get_bucket_tagging(Bucket=B)["TagSet"]},
                           page=lambda p="": tool.page(f"buckets/{B}/access-points{p}", {}, None),
                           card=lambda: [f for f in tool.page(f"buckets/{B}/who", {}, None)["facts"]
                                         if f["label"].startswith("Access point")],
                           unblock=lambda: client.put_public_access_block(
                               Bucket=B, PublicAccessBlockConfiguration=dict(OFF)))


def facts(doc, label):
    return [f["value"] for f in doc["facts"] if f["label"] == label]


def test_the_tools_own_vpc_only_point_is_made_listed_and_explained(here):
    here.run("access-point", B, "add", "lab", "--folder", "raw", "--vpc", VPC, "--apply")
    [(name, p)] = here.points().items()
    assert (p["status"], p["network"], p["vpc"], p["anyone"]) == ("ok", "VPC", VPC, "no")
    text = here.text()
    assert f"{name}: read only, folder raw/, only from VPC {VPC}, 0 grants" in text
    assert PW.VPC_MEANS in text and PW.ANY_MEANS not in text and "Policy:" not in text
    [row] = here.page()["rows"]
    assert row["facets"]["network"] == "VPC only" and row["status"] == "As recorded"
    doc = here.page("/" + name)
    assert facts(doc, "Network") == [f"Only from VPC {VPC}"] and facts(doc, "Policy") == []
    details = next(f["details"] for f in doc["facts"] if f["label"] == "Network")
    assert "S3 endpoint" in details and "bucket's own address is not limited" in details


def test_a_hand_made_vpc_only_point_names_its_vpc(here):
    here.make("by-hand", vpc=VPC)
    p = here.points()["by-hand"]
    assert (p["managed"], p["network"], p["vpc"], p["allows"]) == (False, "VPC", VPC, [PW.NO_POLICY])
    text = here.text()
    assert f"by-hand: made by hand, only from VPC {VPC} (listed only)" in text and f"Policy: {PW.NO_POLICY}" in text
    assert VPC in here.page()["rows"][0]["details"]
    doc = here.page("/by-hand")
    assert facts(doc, "Network") == [f"Only from VPC {VPC}"] and facts(doc, "Policy") == [PW.NO_POLICY]


def test_the_access_card_shows_hand_made_points_where_the_tool_has_made_none(here):
    """Before: the card read points only while the bucket had one of the tool's own, so these were not on it."""
    assert here.card() == []                                   # no points: nothing about them on the card
    here.make("by-hand", vpc=VPC)
    here.make("wide", statement("wide"), block=ONLY_STOPS_NEW)
    here.unblock()
    assert GRANTS.TAG_ACCESS_POINTS not in here.tags()         # the bucket has no record of points
    shown = {f["value"]: f["details"] for f in here.card()}
    assert set(shown) == {"by-hand: made by hand (listed only)", "wide: open to anyone, made by hand"}
    assert VPC in shown["by-hand: made by hand (listed only)"]


def test_the_access_card_shows_hand_made_points_beside_the_tools_own(here):
    here.make("by-hand")
    here.run("access-point", B, "add", "lab", "--folder", "raw", "--apply")
    assert here.tags()[GRANTS.TAG_ACCESS_POINTS] == "on"
    shown = sorted(f["value"] for f in here.card())
    assert shown[0] == "by-hand: made by hand (listed only)" and shown[1].endswith("no one granted yet") and len(shown) == 2


def test_the_access_card_says_when_points_cannot_be_read_also_without_a_record(here, monkeypatch):
    def refuse(*args, **kwargs):
        raise RuntimeError("made up")
    monkeypatch.setattr(AP, "describe_points", refuse)
    assert [(f["label"], f["value"]) for f in here.card()] == [("Access points", "could not be read just now")]


def test_internet_is_explained_and_is_not_called_public(here):
    here.make("open-net", statement("open-net", {"AWS": f"arn:aws:iam::{ACCOUNT}:role/app"}, ["s3:GetObject", "s3:PutObject"],
                                    "/object/raw/*"))
    assert here.points()["open-net"]["anyone"] == "no"
    text = here.text()
    assert "open-net: made by hand, any network (listed only)" in text and PW.ANY_MEANS in text
    assert f"Policy: arn:aws:iam::{ACCOUNT}:role/app can read, write on raw/" in text
    doc = here.page("/open-net")
    assert facts(doc, "Network") == ["Any network"] and doc["status"].startswith("Made by hand")
    assert "none lets anyone in" in here.page()["line"]


@pytest.mark.parametrize("condition", [None, {"Bool": {"aws:SecureTransport": "true"}},
                                       {"StringEquals": {"s3:DataAccessPointAccount": ACCOUNT}},
                                       {"ArnLike": {"s3:DataAccessPointArn": f"arn:aws:s3:*:{ACCOUNT}:accesspoint/*"}}])
def test_a_policy_for_anyone_is_open_only_where_no_block_stops_it(here, condition):
    here.make("wide", statement("wide", **({"Condition": condition} if condition else {})), block=ONLY_STOPS_NEW)
    assert here.points()["wide"]["anyone"] == "blocked"          # the bucket's own block stops it
    assert facts(here.page("/wide"), "Block Public Access") == ["Partly on"]
    here.unblock()
    assert here.points()["wide"]["anyone"] == "yes"
    assert PW.ANYONE_WORDS["yes"] in here.text() and "anyone can read on all objects" in here.text()
    page = here.page()
    assert page["rows"][0]["status"] == "Open to anyone" and page["rows"][0]["tone"] == "attention"
    assert "Look first at wide" in page["line"]
    doc = here.page("/wide")
    assert doc["status"] == "Open to anyone" and facts(doc, "Attention")[-1] == PW.ANYONE_WORDS["yes"]
    assert "lets anyone in" in here.run("check", "--json")


def test_a_point_open_to_anyone_counts_in_the_exposure_score(here):
    def kept():
        [entry] = [b for b in json.loads(here.run("check", "--json"))["buckets"] if b["bucket"] == B]
        return entry["exposure"]

    def own():
        here.run("check", "--save")
        [row] = [r for r in json.loads(here.run("exposure", "--json"))["rows"] if r["bucket"] == B]
        return {c["key"]: c for c in row["checks"]}["own_account"]

    here.make("wide", statement("wide"), block=OFF)
    here.make("inside", statement("inside"), vpc=VPC, block=OFF)
    assert "open_points" not in kept() and own()["ok"]         # the bucket's own block stops the first; a VPC is not anyone
    here.unblock()
    assert kept()["open_points"] == 1
    assert own() == {"key": "own_account", "label": "Only your AWS account", "ok": False, "line": "An access point lets anyone in"}
    assert "NOT An access point lets anyone in" in here.run("exposure")


def test_the_points_own_block_stops_a_policy_for_anyone(here):
    here.unblock()
    here.make("shut", statement("shut"))
    assert here.points()["shut"]["anyone"] == "blocked" and "Block Public Access stops it" in here.text()


def test_in_a_vpc_only_point_a_policy_for_anyone_is_for_everyone_in_the_vpc(here):
    """S3 never counts such a point as public, so Block Public Access, on here, does not stop it."""
    here.make("inside", statement("inside"), vpc=VPC)
    assert here.points()["inside"]["anyone"] == "in the VPC"
    assert PW.ANYONE_WORDS["in the VPC"] in here.text()
    assert here.page("/inside")["status"] == here.page()["rows"][0]["status"] == "Open to anyone in its VPC"


def test_a_condition_on_somebody_is_not_anyone_and_is_shown(here):
    here.unblock()
    here.make("org", statement("org", Condition={"StringEquals": {"aws:PrincipalOrgID": "o-madeup12345"}}), block=OFF)
    assert here.points()["org"]["anyone"] == "no"
    assert 'anyone can read on all objects, only when {"StringEquals":{"aws:PrincipalOrgID":"o-madeup12345"}}' in here.text()


def test_the_buckets_own_network_rule_counts_for_its_points(here):
    here.make("by-hand", vpc=VPC)
    here.make("other", vpc=OTHER_VPC)
    here.run("network", B, "only", "--vpc", VPC, "--apply", "--confirm", B)
    got = here.points()
    assert "counts here too: only from VPC " + VPC in got["by-hand"]["bucket_network"]
    assert "no one gets through this point" in got["other"]["bucket_network"] and got["other"]["bucket_network"] in here.text()
    details = next(f["details"] for f in here.page("/other")["facts"] if f["label"] == "Network")
    assert "no one gets through this point" in details


# ------------------------------------------------------------ the words, on made-up answers

def test_an_endpoint_rule_or_a_point_for_any_network_is_not_called_useless():
    endpoints = Rule.parse("vpce", "vpce-0a1b2c3d4e5f60718")
    assert "nobody" not in PW.with_bucket_rule({"vpc": VPC}, endpoints)
    assert "nobody" not in PW.with_bucket_rule({"vpc": ""}, Rule.parse("vpc", VPC))
    assert PW.with_bucket_rule({"vpc": VPC}, None) == ""


def test_a_network_s3_does_not_name_is_not_guessed():
    assert PW.network({"network": "VPC", "vpc": ""}) == "only from a VPC (S3 did not say which)"
    assert PW.network({"network": "", "vpc": ""}) == "network not known"
    assert PW.network({"network": "Something", "vpc": ""}) == "Something"
    assert PW.network_means({"network": ""}) == PW.FIXED


def test_odd_policies_are_read_without_a_crash():
    a = arn("x")
    assert PW.allows({"policy": {"unreadable": "{"}}, a) == [PW.UNREADABLE]
    assert PW.allows({"policy": {"Statement": []}}, a) == ["its policy has no statements: it lets no one in by itself"]
    [line] = PW.allows({"policy": {"Statement": {"Effect": "Deny", "NotPrincipal": {"AWS": "me"}, "NotAction": "s3:GetObject",
                                                 "NotResource": [a, a + "/object/raw/*"]}}}, a)
    assert line == "anyone except me denied everything except read on all but the point, raw/"
    many = [statement("x", {"AWS": f"role-{i}"}) for i in range(40)] + [statement("x")]
    lines = PW.allows({"policy": {"Statement": many}}, a)
    assert lines[0].startswith("anyone can") and len(lines) == 41
    assert len(PW.shown(lines)) == PW.SHOWN_LINES + 1 and PW.shown(lines)[-1] == "and 31 more"


class Refusing:
    """Two points: one this role may not read, and one removed, readable or refused as well."""

    def __init__(self, second):
        self.second = second

    def list_access_points(self, **kw):
        return {"AccessPointList": [{"Name": n, "Bucket": B, "NetworkOrigin": "VPC", "VpcConfiguration": {"VpcId": VPC}}
                                    for n in ("aaa", "bbb")]}

    def get_access_point(self, Name, **kw):
        if Name == "aaa" or self.second != "ok":
            raise SampleError("AccessDenied" if Name == "aaa" else self.second)
        return {"Bucket": B, "NetworkOrigin": "Internet"}

    def get_access_point_policy(self, **kw):
        raise SampleError("NoSuchAccessPointPolicy")

    def list_tags_for_resource(self, **kw):
        return {"Tags": []}


def test_one_point_that_cannot_be_read_does_not_hide_the_others():
    first, second = AP.describe_points(Refusing("ok"), ACCOUNT, REGION, B, S)
    assert first["status"] == "not read" and second["status"] == "by hand"
    assert AP.point_line(first) == f"aaa: only from VPC {VPC}; could not be read: {NO_PERMISSION[:-1]}"
    assert "could not be read" in AP.check_points(Refusing("ok"), ACCOUNT, REGION, B, S, {})[0]["found"]


@pytest.mark.parametrize("second", ["AccessDenied", "NoSuchAccessPoint", "SlowDown"])
def test_when_none_can_be_read_the_refusal_is_raised(second):
    with pytest.raises(SampleError):
        AP.describe_points(Refusing(second), ACCOUNT, REGION, B, S)


def test_a_block_that_cannot_be_read_leaves_the_point_called_open():
    def refused():
        raise SampleError("AccessDenied")
    [p] = AP.settle_open([{"anyone": PW.YES}], refused)
    assert p["anyone"] == PW.YES


def test_a_multi_region_point_says_when_its_block_is_not_on():
    m = {"status": "READY", "regions": [{"bucket": B, "region": REGION}], "public_blocked": False}
    assert "not fully on" in AP.multi_line(m) and "not fully on" not in AP.multi_line({**m, "public_blocked": True})
