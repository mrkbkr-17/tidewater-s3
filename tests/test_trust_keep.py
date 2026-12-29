"""The narrow role's trust keeps machine sign-in's two extra actions when the live role has them; never adds them."""

import json
from urllib.parse import quote

import pytest
from tidewater_s3.settings import from_dict
from tidewater_s3.setup import (
    KEPT_TRUST_ACTIONS, POLICY_NAME, SETUP_ALLOWED, kept_trust_actions, plan_setup, role_policy, trust_policy,
)
from tidewater_toolkit import testing as kit

ACCOUNT = kit.ACCOUNT
S = from_dict({"regions": ["us-east-1"]})
ROOT = f"arn:aws:iam::{ACCOUNT}:root"


def plan_with_trust(trust, settings=S):
    """Plan setup (role only) against a live role whose trust is `trust` (a dict, or IAM's encoded text)."""
    aws = kit.FakeAws(ACCOUNT, allow=SETUP_ALLOWED)
    iam = aws.stubber("iam")
    role = {"Path": "/", "RoleName": "tidewater-buckets", "RoleId": "AROAEXAMPLEROLEID0001",
            "Arn": f"arn:aws:iam::{ACCOUNT}:role/tidewater-buckets", "CreateDate": "2026-01-01",
            "AssumeRolePolicyDocument": trust if isinstance(trust, str) else json.dumps(trust)}
    iam.add_response("get_role", {"Role": role}, {"RoleName": "tidewater-buckets"})
    iam.add_response("get_role_policy", {"RoleName": "tidewater-buckets", "PolicyName": POLICY_NAME,
                                         "PolicyDocument": json.dumps(role_policy())},
                     {"RoleName": "tidewater-buckets", "PolicyName": POLICY_NAME})
    return plan_setup(settings, aws.client, ACCOUNT)


def machine_trust(actions, principal=ROOT):
    return {"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Principal": {"AWS": principal}, "Action": actions}]}


def trust_calls(plan):
    return [c for c in plan.calls if c.operation in ("CreateRole", "UpdateAssumeRolePolicy")]


def test_plain_trust_is_unchanged():
    assert trust_policy(S, ACCOUNT)["Statement"][0]["Action"] == "sts:AssumeRole"
    assert trust_policy(S, ACCOUNT, keep=["sts:PassRole", "iam:*"])["Statement"][0]["Action"] == "sts:AssumeRole"


def test_offline_and_new_role_never_get_the_extras():
    plan = plan_setup(S, None, ACCOUNT)
    (create,) = trust_calls(plan)
    assert json.loads(create.parameters["AssumeRolePolicyDocument"])["Statement"][0]["Action"] == "sts:AssumeRole"
    assert not any("machine sign-in" in a for a in plan.already)


@pytest.mark.parametrize("actions", [
    ["sts:AssumeRole", "sts:SetSourceIdentity", "sts:TagSession"],
    ["sts:TagSession", "sts:AssumeRole", "sts:SetSourceIdentity"],      # any order
    ["STS:AssumeRole", "sts:tagsession", "sts:SETSOURCEIDENTITY"],      # IAM action names ignore case
])
def test_live_trust_with_both_is_left_alone(actions):
    plan = plan_with_trust(machine_trust(actions))
    assert trust_calls(plan) == []
    assert "role tidewater-buckets: there, trusted as set" in plan.already
    assert any("keeps sts:SetSourceIdentity, sts:TagSession" in a and "machine sign-in" in a for a in plan.already)


def test_iam_encoded_text_is_read():
    text = quote(json.dumps(machine_trust(["sts:AssumeRole", "sts:SetSourceIdentity", "sts:TagSession"])))
    assert trust_calls(plan_with_trust(text)) == []


@pytest.mark.parametrize("extra", list(KEPT_TRUST_ACTIONS))
def test_only_the_one_it_has_is_kept(extra):
    plan = plan_with_trust(machine_trust(["sts:AssumeRole", extra]))
    assert trust_calls(plan) == []
    other = next(a for a in KEPT_TRUST_ACTIONS if a != extra)
    assert not any(other in a for a in plan.already)


def test_other_principal_is_put_back_and_the_extras_kept():
    plan = plan_with_trust(machine_trust(["sts:AssumeRole", "sts:SetSourceIdentity", "sts:TagSession"],
                                         principal=f"arn:aws:iam::{ACCOUNT}:role/someone-else"))
    (update,) = trust_calls(plan)
    assert update.operation == "UpdateAssumeRolePolicy"
    st = json.loads(update.parameters["PolicyDocument"])["Statement"]
    assert st == [{"Effect": "Allow", "Principal": {"AWS": ROOT},
                   "Action": ["sts:AssumeRole", "sts:SetSourceIdentity", "sts:TagSession"]}]


def test_plain_live_trust_is_not_given_the_extras():
    plan = plan_with_trust(trust_policy(S, ACCOUNT))
    assert trust_calls(plan) == [] and not any("machine sign-in" in a for a in plan.already)


def test_wider_trust_is_narrowed_but_nothing_else_is_kept():
    # Anything beyond the two (a wildcard, other sts actions) goes; a Deny naming them does not count.
    live = {"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Principal": {"AWS": ROOT}, "Action": ["sts:*", "sts:AssumeRoleWithWebIdentity"]},
        {"Effect": "Deny", "Principal": {"AWS": ROOT}, "Action": ["sts:TagSession", "sts:SetSourceIdentity"]}]}
    (update,) = trust_calls(plan_with_trust(live))
    assert json.loads(update.parameters["PolicyDocument"]) == trust_policy(S, ACCOUNT)


def test_extras_in_a_second_allow_statement_are_kept():
    live = {"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Principal": {"AWS": ROOT}, "Action": "sts:AssumeRole"},
        {"Effect": "Allow", "Principal": {"AWS": ROOT}, "Action": "sts:TagSession"}]}
    (update,) = trust_calls(plan_with_trust(live))
    assert json.loads(update.parameters["PolicyDocument"])["Statement"][0]["Action"] == ["sts:AssumeRole", "sts:TagSession"]


def test_kept_with_several_trusted_arns():
    s = from_dict({"regions": ["us-east-1"], "role_trusted": [ROOT, f"arn:aws:iam::{ACCOUNT}:role/runner"]})
    live = machine_trust(["sts:AssumeRole", "sts:TagSession"], principal=list(s.role_trusted))
    assert trust_calls(plan_with_trust(live, s)) == []


@pytest.mark.parametrize("live", [{}, "", "not json", {"Statement": "x"}, {"Statement": [None, 3]},
                                  {"Statement": {"Effect": "Allow", "Action": "sts:TagSession"}}])
def test_odd_documents_do_not_break(live):
    kept = kept_trust_actions(live)
    assert kept in ([], ["sts:TagSession"])
