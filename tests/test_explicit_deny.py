"""An explicit deny for the tool's own role, told apart from a missing permission: the words name the action and where the
deny sits, and a plan that would meet one in a policy the tool can read says so before any change. Offline only, on the
sample's made-up account; no network."""

from __future__ import annotations

import io
import json
from dataclasses import replace
from datetime import datetime, timezone

import pytest
from tidewater_toolkit.testing import ACCOUNT

from tidewater_s3 import denies as D
from tidewater_s3 import trouble as TR
from tidewater_s3.apply import apply_plan
from tidewater_s3.change import plan_change, plan_metrics
from tidewater_s3.cli import main
from tidewater_s3.plan import Call, Plan
from tidewater_s3.sample import Sample, SampleError
from tidewater_s3.settings import Settings

NOW = datetime(2026, 12, 22, 9, 0, tzinfo=timezone.utc)
ROLE = f"arn:aws:iam::{ACCOUNT}:role/tidewater-buckets"
BUCKET = "made-up-deny"
ARN = f"arn:aws:s3:::{BUCKET}"
KEY = f"arn:aws:kms:us-east-1:{ACCOUNT}:key/00000000-1111-2222-3333-44444444abc1"
SCP = "service control policy"


def says(tail: str, action: str = "s3:PutBucketTagging", code: str = "AccessDenied") -> SampleError:
    """AWS's refusal, word for word as its pages show it, with made-up names."""
    return SampleError(code, f"User: arn:aws:sts::{ACCOUNT}:assumed-role/tidewater-buckets/someone@example.com is not authorized to "
                             f'perform: {action} on resource: "{ARN}" {tail}')


# ------------------------------------------------------------------ what AWS's refusal says

@pytest.mark.parametrize("tail, action, place", [
    ("with an explicit deny in a resource-based policy", "s3:PutBucketTagging", "the bucket's policy"),
    ("with an explicit deny in a resource-based policy", "s3:PutAccessPointPolicy", "the access point's or the bucket's policy"),
    ("with an explicit deny in a resource-based policy", "kms:PutKeyPolicy", "the KMS key's policy"),
    ("with an explicit deny in a service control policy", "s3:PutBucketTagging", "(SCP) in AWS Organizations"),
    ("with an explicit deny in a service control policy: arn:aws:organizations::444455556666:policy/o-x/p-x", "s3:DeleteBucket",
     "(SCP) in AWS Organizations"),
    ("with an explicit deny in a resource control policy", "s3:PutBucketTagging", "(RCP) in AWS Organizations"),
    ("with an explicit deny in an identity-based policy", "s3:PutBucketTagging", "a policy on the tool's role in IAM"),
    ("with an explicit deny in a permissions boundary", "s3:PutBucketTagging", "the permissions boundary of the tool's role"),
    ("with an explicit deny in a session policy", "s3:PutBucketTagging", "the policy this session was started with"),
    ("with an explicit deny in a VPC endpoint policy", "s3:PutBucketTagging", "the policy of the VPC endpoint"),
    ("with an explicit deny", "s3:PutBucketTagging", "AWS did not say where"),
])
def test_an_explicit_deny_is_named_with_its_action_and_place(tail, action, place):
    said = TR.why(says(tail, action))
    assert "explicitly denies the tool's role " + action in said and place in said
    assert "setup again" not in said                                  # setup cannot mend a deny
    for private in (ACCOUNT, "444455556666", "someone@example.com", BUCKET, "AccessDenied", "arn:"):
        assert private not in said


def test_a_missing_permission_is_named_and_says_nothing_denies_it():
    said = TR.why(says("because no identity-based policy allows the s3:PutBucketTagging action"))
    assert "missing the permission s3:PutBucketTagging" in said and "nothing denies it" in said and "setup again" in said


def test_an_organization_policy_that_does_not_allow_is_not_called_a_deny_or_a_setup_fault():
    said = TR.why(says("because no service control policy allows the s3:PutBucketTagging action"))
    assert "does not allow s3:PutBucketTagging" in said and "SCP" in said
    assert "explicitly denies" not in said and "setup" not in said


def test_a_bare_refusal_is_read_as_neither():
    bare = SampleError("AccessDenied", "Access Denied")
    assert D.read(bare) is None and TR.why(bare) == TR.NO_PERMISSION


def test_a_file_named_like_a_deny_is_not_read_as_one():
    e = SampleError("AccessDenied", 'User: x is not authorized to perform: s3:GetObject on resource: "arn:aws:s3:::b/with an explicit '
                                    'deny in a service control policy" because no identity-based policy allows the s3:GetObject action')
    assert D.read(e) == D.Refusal(False, "s3:GetObject", "identity-based policy")


def test_other_trouble_is_never_a_deny_and_causes_are_looked_through():
    assert D.read(says("with an explicit deny in a service control policy", code="NoSuchBucket")) is None
    assert D.read(RuntimeError("with an explicit deny")) is None and D.read(None) is None
    try:
        try:
            raise says("with an explicit deny in a service control policy")
        except SampleError as e:
            raise RuntimeError("wrapped") from e
    except RuntimeError as e:
        assert D.read(e).explicit


def test_the_persons_own_sign_in_is_named_as_that():
    assert "denies your sign-in s3:GetObject" in TR.own_why(says("with an explicit deny in an identity-based policy", "s3:GetObject"))
    said = TR.own_why(says("because no identity-based policy allows the s3:GetObject action", "s3:GetObject"))
    assert said.startswith("Your own sign-in has no permission for s3:GetObject") and "tw-s3 grant" in said


def test_a_file_command_refused_by_a_deny_does_not_send_the_person_to_the_owner_for_a_grant(sample, monkeypatch):
    from tidewater_s3 import cli

    def refused(*a, **k):
        raise says("with an explicit deny in a service control policy", "s3:GetObject")
    monkeypatch.setattr(cli, "_files_run", refused)
    code, out, err = run(sample, "get", managed(sample), "README.txt")
    assert code == 1 and "denies your sign-in s3:GetObject" in err and "(SCP)" in err and "tw-s3 grant" not in err
    code, out, err = run(sample, "link", managed(sample), "README.txt")
    assert code == 1 and "No link was made." in err and "tw-s3 grant" not in err


# ------------------------------------------------------------------ whether a statement is about this call

def deny(**kw):
    return {"Sid": "LockTags", "Effect": "Deny", "Principal": "*", "Action": "s3:PutBucketTagging", "Resource": ARN, **kw}


def judged(st, role=ROLE, action="s3:PutBucketTagging", region="us-east-1"):
    return D.judge(st, action, ARN, role, ACCOUNT, region)


@pytest.mark.parametrize("change, wanted", [
    ({}, True),
    ({"Effect": "Allow"}, False),
    ({"Principal": {"AWS": ROLE}}, True),
    ({"Principal": {"AWS": [f"arn:aws:iam::{ACCOUNT}:root"]}}, True),
    ({"Principal": {"AWS": f"arn:aws:iam::{ACCOUNT}:role/another"}}, False),
    ({"Principal": {"Service": "logging.s3.amazonaws.com"}}, False),
    ({"Action": "s3:putbucket*"}, True),
    ({"Action": ["s3:GetObject", "s3:DeleteBucket"]}, False),
    ({"Action": "s3:PutBucketTaggin[g]"}, False),
    ({"Resource": f"{ARN}/*"}, False),
    ({"Resource": "arn:aws:s3:::made-up-*"}, True),
    ({"Condition": {"Bool": {"aws:SecureTransport": "false"}}}, False),
    ({"Condition": {"NumericLessThan": {"s3:TlsVersion": 1.2}}}, False),
    ({"Condition": {"StringEquals": {"aws:PrincipalAccount": ACCOUNT}}}, True),
    ({"Condition": {"StringNotEquals": {"aws:PrincipalAccount": ACCOUNT}}}, False),
    ({"Condition": {"ArnNotLike": {"aws:PrincipalArn": [ROLE, "arn:aws:iam::*:role/backup"]}}}, False),
    ({"Condition": {"ArnNotLike": {"aws:PrincipalArn": "arn:aws:iam::*:role/backup"}}}, True),
    ({"Condition": {"StringNotEquals": {"aws:SourceVpce": "vpce-0a1b2c3d"}}}, None),
    ({"Condition": {"StringNotEquals": {"aws:SourceVpce": "vpce-0a1b2c3d"}, "ArnNotLike": {"aws:PrincipalArn": ROLE}}}, False),
    ({"Condition": {"StringNotEquals": {"aws:RequestedRegion": ["eu-west-1", "us-east-1"]}}}, False),
    ({"Condition": {"StringNotEquals": {"aws:RequestedRegion": "eu-west-1"}}}, True),
])
def test_a_statement_is_judged_as_iam_reads_it(change, wanted):
    assert judged(deny(**change)) is wanted


def test_the_not_forms_are_read_the_other_way_round():
    st = deny()
    st.pop("Action")
    assert judged({**st, "NotAction": "s3:Get*"}) is True and judged({**st, "NotAction": "s3:Put*"}) is False
    st = deny()
    st.pop("Resource")
    assert judged({**st, "NotResource": "arn:aws:s3:::other"}) is True and judged({**st, "NotResource": ARN}) is False
    st = deny()
    st.pop("Principal")
    assert judged({**st, "NotPrincipal": {"AWS": f"arn:aws:iam::{ACCOUNT}:role/another"}}) is True
    assert judged({**st, "NotPrincipal": {"AWS": ROLE}}) is None         # AWS wants the session named too


def test_without_a_role_in_the_settings_only_everyone_or_the_account_counts():
    assert judged(deny(), role="") is True and judged(deny(Principal={"AWS": ROLE}), role="") is False


# ------------------------------------------------------------------ a plan, before anything is sent

def tag_plan(policy, *calls, **kw) -> Plan:
    calls = calls or (Call("PutBucketTagging", {"Bucket": BUCKET, "Tagging": {"TagSet": []}}, "Set the tags"),)
    return Plan(BUCKET, "us-east-1", ACCOUNT, {}, tuple(calls), {}, ("An older note.",), action="change",
                before={"policy": policy}, **kw)


def policy_of(*statements):
    return {"Version": "2012-10-17", "Statement": list(statements)}


SET = Settings(role_arn=ROLE)


def test_a_plan_says_first_that_the_bucket_policy_denies_it():
    plan = D.note_plan(tag_plan(policy_of(deny())), SET, None, None)
    assert plan.notes[1] == "An older note."
    assert "AWS would refuse this plan: the bucket's policy explicitly denies the tool's role s3:PutBucketTagging" in plan.notes[0]
    assert "(statement LockTags)" in plan.notes[0]
    assert D.note_plan(plan, SET, None, None) == plan                       # said once


def test_a_condition_the_tool_cannot_check_is_a_may():
    st = deny(Condition={"IpAddress": {"aws:SourceIp": "203.0.113.0/24"}})
    plan = tag_plan(policy_of(st))
    noted = D.note_plan(plan, SET, None, None)
    assert "AWS may refuse this plan" in noted.notes[0] and D.stops(plan, SET, None, None) == ""


def test_a_plan_no_deny_touches_is_left_as_it_is():
    plan = tag_plan(policy_of(deny(Action="s3:DeleteBucket")))
    assert D.note_plan(plan, SET, None, None) is plan


def test_a_policy_the_plan_writes_counts_for_the_calls_after_it():
    tags = Call("PutBucketTagging", {"Bucket": BUCKET, "Tagging": {"TagSet": []}}, "Set the tags")
    clean = Call("PutBucketPolicy", {"Bucket": BUCKET, "Policy": json.dumps(policy_of())}, "Set the policy")
    assert D.foresee(tag_plan(policy_of(deny()), clean, tags), ROLE, None, None) == []
    assert [h.action for h in D.foresee(tag_plan(policy_of(deny()), tags, clean), ROLE, None, None)] == ["s3:PutBucketTagging"]
    held = deny(Action=["s3:PutBucketTagging", "s3:PutBucketPolicy"])         # the policy cannot be rewritten either
    assert [h.action for h in D.foresee(tag_plan(policy_of(held), clean, tags), ROLE, None, None)] == [
        "s3:PutBucketPolicy", "s3:PutBucketTagging"]


def test_a_key_policy_that_denies_the_role_is_seen():
    class Kms:
        def get_key_policy(self, KeyId, PolicyName):
            return {"Policy": json.dumps(policy_of(deny(Action="kms:PutKeyPolicy", Resource="*", Principal={"AWS": ROLE})))}
    call = Call("PutKeyPolicy", {"KeyId": KEY, "PolicyName": "default", "Policy": "{}"}, "Let them use the key", "kms")
    noted = D.note_plan(tag_plan(None, call), SET, None, lambda region: Kms())
    assert "the KMS key's policy explicitly denies the tool's role kms:PutKeyPolicy" in noted.notes[0]


def test_a_policy_that_cannot_be_read_says_nothing():
    def refused():
        raise SampleError("AccessDenied", "Access Denied")
    assert D.foresee(replace(tag_plan(None), before={}), ROLE, refused, None) == []
    assert D.foresee(tag_plan("not json"), ROLE, None, None) == []


# ------------------------------------------------------------------ on the made-up account, end to end

@pytest.fixture
def sample(monkeypatch, tmp_path):
    import boto3
    import socket

    import tidewater_s3.cli as cli

    def refused(*a, **k):
        raise AssertionError("reached for AWS or the network")
    for where, name in ((boto3, "Session"), (boto3, "client"), (socket.socket, "connect"), (socket, "create_connection")):
        monkeypatch.setattr(where, name, refused)
    sm = Sample(Settings(token_file=str(tmp_path / "console.token"), tag_rules_file=str(tmp_path / "tags.toml")),
                now=lambda: NOW, folder=tmp_path / "state")
    sm.settings = replace(sm.settings, role_arn=ROLE)
    sm.aws.world.role_arn = ROLE
    monkeypatch.setattr(cli.LAST_GOOD, "load", lambda path=None, **k: (sm.settings, "", []))
    yield sm
    sm.close()


def managed(sm) -> str:
    return next(n for n in sorted(sm.aws.world.buckets) if n.startswith("ledger-prod-use1-"))


def add_deny(sm, name: str, action, **kw) -> None:
    config = sm.aws.world.buckets[name]["config"]
    doc = json.loads(config["policy"])
    doc["Statement"].append({"Sid": "LockTags", "Effect": "Deny", "Principal": {"AWS": ROLE}, "Action": action,
                             "Resource": f"arn:aws:s3:::{name}", **kw})
    config["policy"] = json.dumps(doc)


def run(sm, *argv):
    out, err = io.StringIO(), io.StringIO()
    code = main(list(argv), aws=sm.aws, out=out, err=err, inp=io.StringIO(""))
    return code, out.getvalue(), err.getvalue()


def test_a_preview_names_the_deny_and_apply_changes_nothing(sample):
    name = managed(sample)
    add_deny(sample, name, "s3:PutMetricsConfiguration")
    before = json.dumps(sample.aws.world.buckets[name], default=str, sort_keys=True)
    plan = plan_metrics(sample.aws.s3, ACCOUNT, sample.settings, name, on=True)
    noted = D.note_plan(plan, sample.settings, lambda: sample.aws.s3(plan.region), None)
    assert "explicitly denies the tool's role s3:PutMetricsConfiguration" in noted.notes[0]
    result = apply_plan(plan, sample.aws.s3(plan.region), ACCOUNT, settings=sample.settings)
    assert result.status == "refused" and result.calls == [] and result.message.endswith("Nothing was changed.")
    assert "s3:PutMetricsConfiguration" in result.message
    assert json.dumps(sample.aws.world.buckets[name], default=str, sort_keys=True) == before


def test_the_command_line_shows_it_before_the_change(sample):
    name = managed(sample)
    add_deny(sample, name, "s3:PutBucketTagging")
    code, out, err = run(sample, "change", name, "--description", "made up words")
    assert code == 0 and "AWS would refuse this plan" in out and "s3:PutBucketTagging" in out, (out, err)
    code, out, err = run(sample, "change", name, "--description", "made up words", "--apply")
    assert code == 1 and "Nothing was changed." in out + err


def test_the_console_shows_it_in_the_plan(sample):
    from tidewater_s3.web import BucketsTool
    name = managed(sample)
    add_deny(sample, name, "s3:PutMetricsConfiguration")
    tool = BucketsTool(sample.settings, sample.aws, sample.state)
    doc = tool._planned(plan_metrics(sample.aws.s3, ACCOUNT, sample.settings, name, on=True))
    assert "AWS would refuse this plan" in doc["notes"][0] and "s3:PutMetricsConfiguration" in doc["notes"][0]


def test_an_scp_deny_stops_the_apply_with_its_own_words_and_the_undo_note_has_them(sample, tmp_path):
    name = managed(sample)
    sample.aws.world.denied["s3:PutBucketTagging"] = SCP
    plan = plan_change(sample.aws.s3, ACCOUNT, sample.settings, name, description="made up words")
    assert D.note_plan(plan, sample.settings, lambda: sample.aws.s3(plan.region), None) is plan    # not in sight beforehand
    result = apply_plan(plan, sample.aws.s3(plan.region), ACCOUNT, settings=sample.settings, undo_dir=tmp_path / "undo")
    assert result.status == "failed" and result.calls[-1]["error"] == "AccessDenied"
    assert "explicitly denies the tool's role s3:PutBucketTagging" in result.message
    assert "(SCP)" in result.message and "setup again" not in result.message
    assert "Nothing was changed" in result.message
    kept = "".join(p.read_text() for p in (tmp_path / "undo").glob("*.json"))
    assert "(SCP)" in kept


def test_request_metrics_refused_by_an_scp_does_not_send_the_admin_to_setup(sample):
    name = managed(sample)
    sample.aws.world.denied["s3:PutMetricsConfiguration"] = SCP
    plan = plan_metrics(sample.aws.s3, ACCOUNT, sample.settings, name, on=True)
    result = apply_plan(plan, sample.aws.s3(plan.region), ACCOUNT, settings=sample.settings)
    assert "(SCP)" in result.message and "setup" not in result.message and "Nothing was changed." in result.message


def test_a_read_refused_by_an_scp_while_planning_says_so(sample):
    name = managed(sample)
    sample.aws.world.denied["s3:GetBucketTagging"] = SCP
    code, out, err = run(sample, "change", name, "--description", "made up words")
    assert code == 1 and "explicitly denies the tool's role s3:GetBucketTagging" in err and "(SCP)" in err, (out, err)


def test_the_tools_own_policies_never_deny_its_own_plans(sample):
    """Every made-up bucket, with and without a role in the settings: TLS, network and scan rules are no deny for the tool."""
    for settings in (sample.settings, replace(sample.settings, role_arn="")):
        for name, b in sample.aws.world.buckets.items():
            if "policy" not in b["config"]:
                continue
            calls = tuple(Call(op, {"Bucket": name}, "x") for op in ("PutBucketTagging", "PutBucketPolicy", "DeleteBucket"))
            plan = Plan(name, b["region"], ACCOUNT, {}, calls, {}, action="change", before={"policy": b["config"]["policy"]})
            assert D.foresee(plan, settings.role_arn, None, None) == [], name
