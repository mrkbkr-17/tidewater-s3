"""The setup file's role against build 10's (0.8.0-7): what changed, action by action. Build 10's list was taken from its
own code (commit dea946b) into tests/fixtures/build10-role-actions.json. A new permission is
added here on purpose, after the owner agreed to it: one that only slips into the role fails this test."""

from __future__ import annotations

import json
from pathlib import Path

from tidewater_s3.connect import tpl

BUILD10 = Path(__file__).parent / "fixtures" / "build10-role-actions.json"
# ec2:DescribeVpcs fills the VPC pull-down on Add access point; the two lists of IAM are for the Who search.
ADDED = {("Allow", "ec2:DescribeVpcs"), ("Allow", "iam:ListRoles"), ("Allow", "iam:ListUsers")}
# Two gaps of the setup file's role, closed since: request numbers on and off for any bucket, and the four reads of the
# Owner list. In the setup file's role only; tests/test_role_setup_file.py holds the four statements word for word. Not read-only all of them, so they are held apart from ADDED.
ADDED_TO_THE_FILE_ONLY = {("Allow", "s3:PutMetricsConfiguration"), ("Allow", "sso:ListInstances"),
                          ("Allow", "identitystore:ListUsers"), ("Allow", "identitystore:ListGroups"),
                          ("Allow", "identitystore:ListGroupMemberships")}

# The read-only permissions "Who can open this bucket" needs to give a true answer. The key reads were there for the tool's own key already (the same action names), and
# of the four access point reads only this one was missing; tests/test_role_setup_file.py holds the statements.
ADDED_WHO_CAN_OPEN = {("Allow", "iam:GetAccountAuthorizationDetails"), ("Allow", "iam:SimulatePrincipalPolicy"),
                      ("Allow", "s3:GetAccessPointPolicyStatus")}

# The role never opens a session on a high-speed bucket, as a session can read the files in it. A Deny only.
NEVER_SINCE = {("Deny", "s3express:CreateSession")}


def actions() -> set[tuple[str, str]]:
    doc = tpl.document()
    role = next(r for r in doc["Resources"].values() if r["Type"] == "AWS::IAM::Role")
    out: set[tuple[str, str]] = set()
    for policy in role["Properties"].get("Policies", []):
        for st in policy["PolicyDocument"]["Statement"]:
            listed = st["Action"] if isinstance(st["Action"], list) else [st["Action"]]
            out |= {(st["Effect"], a) for a in listed}
    return out


def test_the_setup_file_differs_from_build_10_by_exactly_the_rights_mark_agreed():
    before = {tuple(x) for x in json.loads(BUILD10.read_text())}
    now = actions()
    assert now - before == ADDED | ADDED_TO_THE_FILE_ONLY | ADDED_WHO_CAN_OPEN | NEVER_SINCE and before - now == set()
    assert ADDED.isdisjoint(ADDED_TO_THE_FILE_ONLY)


def test_the_rights_only_the_file_has_are_four_reads_and_one_switch_on_buckets():
    doc = tpl.document()
    role = next(r for r in doc["Resources"].values() if r["Type"] == "AWS::IAM::Role")
    names = {a for _, a in ADDED_TO_THE_FILE_ONLY}
    seen = set()
    for policy in role["Properties"].get("Policies", []):
        for st in policy["PolicyDocument"]["Statement"]:
            listed = set(st["Action"] if isinstance(st["Action"], list) else [st["Action"]])
            if listed & names:
                seen |= listed
                assert listed <= names and st["Effect"] == "Allow"
                # Only request numbers have a condition, and it narrows them to the stack's own account.
                assert st.get("Condition") == ({"StringEquals": {"s3:ResourceAccount": {"Fn::Sub": "${AWS::AccountId}"}}}
                                               if listed == {"s3:PutMetricsConfiguration"} else None)
                if listed == {"s3:PutMetricsConfiguration"}:
                    assert st["Resource"] == "arn:aws:s3:::*"
                else:
                    assert all(a.split(":")[1].startswith("List") for a in listed)
    assert seen == names


def test_each_new_right_reads_only_and_is_on_everything():
    doc = tpl.document()
    role = next(r for r in doc["Resources"].values() if r["Type"] == "AWS::IAM::Role")
    for policy in role["Properties"].get("Policies", []):
        for st in policy["PolicyDocument"]["Statement"]:
            listed = set(st["Action"] if isinstance(st["Action"], list) else [st["Action"]])
            if listed & {a for _, a in ADDED}:
                assert listed <= {a for _, a in ADDED} and st["Resource"] == "*" and "Condition" not in st
                assert all(a.split(":")[1].startswith(("Describe", "List")) for a in listed)


def test_the_role_and_user_names_are_one_statement_always_there_and_said_in_plain_words():
    from tidewater_s3 import setup, setup_words
    from tidewater_s3.settings import Settings
    want = {"Sid": "ListRolesAndUsers", "Effect": "Allow", "Resource": "*", "Action": ["iam:ListRoles", "iam:ListUsers"]}
    for settings in (None, Settings(), Settings(owner_directory="identity-center", group_grants=True)):
        having = [st for st in setup.role_policy(settings)["Statement"]
                  if {"iam:ListRoles", "iam:ListUsers"} & set(st["Action"] if isinstance(st["Action"], list) else [st["Action"]])]
        assert having == [want]
    import inspect
    assert "See the names of the roles and users in the account, never change them" in inspect.getsource(setup_words.role_words)
    guide = (Path(__file__).parent.parent / "docs" / "connect-aws.md").read_text()
    assert "names of the roles\nand users in the account and can't change them" in guide
