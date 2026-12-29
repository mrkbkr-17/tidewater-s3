"""Least permission, both ways. Offline: no AWS, no sign-in.

Two lists are compared. What the code calls: every AWS call found in the source (a client method such as
client.get_bucket_policy, a method named by its text, a paginator, or a planned Call("PutBucketPolicy", ...)).
What setup grants: the actions the role policies of setup.py allow. A call with no grant, or a grant no call
needs, fails here and is named.

When it fails: give a new call its action in setup.py (and the allow-list in aws.py), or take the grant out.

Not compared: the replication, backup and scanner roles, which AWS's own services use (checked below to be
trusted by services only)."""

from __future__ import annotations

import ast
import functools
import json
import re
from fnmatch import fnmatchcase
from pathlib import Path

import botocore.session
import pytest
from botocore import xform_name
from tidewater_s3 import image, setup
from tidewater_s3.aws import ALLOWED
from tidewater_s3.files import FILES_ALLOWED
from tidewater_s3.settings import from_dict
from tidewater_toolkit import testing as kit

ACCOUNT = kit.ACCOUNT
SRC = Path(setup.__file__).parent
# Whose sign-in each file's calls run on; every file not named here runs on the tool's role.
SETUP_FILES = {"setup.py", "image.py"}        # the person's own sign-in, limited to SETUP_ALLOWED
FILES_FILES = {"files.py", "many.py", "class_moves.py", "old_versions.py", "uploads.py", "whose.py",
               "key_health.py", "tag_filter.py", "file_acl.py", "file_buttons.py"}         # the person's own sign-in, FILES_ALLOWED (key_health reads a key on it)
NOT_AWS = {"sample.py", "metric_shapes.py"}   # the made-up account and a table of names
NOT_CALLS = {"aws.py"}                        # the allow-lists; its sts calls are the role switch itself
TOOL_FILES = sorted(p.name for p in SRC.glob("*.py") if p.name not in SETUP_FILES | FILES_FILES | NOT_AWS | NOT_CALLS)
# Two services have an operation of this name: which one each file means.
MEANS = {("access_points.py", "ListTagsForResource"): "s3control", ("access_points.py", "TagResource"): "s3control",
         ("express.py", "ListTagsForResource"): "s3control",
         ("tables.py", "ListTagsForResource"): "s3tables", ("tables.py", "TagResource"): "s3tables",
         # The bucket's own block (s3) and the account's (s3control).
         ("verify.py", "GetPublicAccessBlock"): "s3", ("access_points.py", "GetPublicAccessBlock"): "s3",
         ("public_why.py", "GetPublicAccessBlock"): "s3control",
         # Identity Center's people (identitystore) and the account's single users (iam, the Who search).
         ("directory.py", "ListUsers"): "identitystore", ("who_list.py", "ListUsers"): "iam",
         # The account's own block (s3control) and the log bucket's (s3).
         ("setup.py", "PutPublicAccessBlock"): "s3control s3"}
# Names that only look like a call: the tag form's field remove_tags (CloudTrail has a RemoveTags).
LOOKS_LIKE = {("web.py", "RemoveTags")}
# The readers of reports and logs (aws.report_reader, aws.inventory_reader, aws.log_reader): the only object reads, outside ALLOWED.
READERS = {("s3", "GetObject"), ("s3", "ListObjectsV2")}
READER_FILES = {"lens.py", "forgotten.py"}

_session = botocore.session.get_session()


def operations(service: str) -> list[str]:
    return _session.get_service_model(service).operation_names


# ------------------------------------------------------------ what the code calls

def calls_in(name: str, text: str, allowed: dict) -> set[tuple[str, str]]:
    """(service, operation) of every AWS call in one source file, whether or not it is allowed."""
    return set(_calls_in(name, text, tuple((service, frozenset(ops)) for service, ops in allowed.items())))


@functools.cache       # each file is read once for the same allow-list: two dozen tests ask for all of them
def _calls_in(name: str, text: str, allow_list: tuple) -> set[tuple[str, str]]:
    allowed = dict(allow_list)
    known: dict[str, set[str]] = {}
    for service in allowed:
        for op in operations(service):
            known.setdefault(op, set()).add(service)
    methods = {xform_name(op): op for op in known}
    found: set[str] = set()
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Attribute) and "_" in node.attr and node.attr in methods:
            found.add(methods[node.attr])
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and "_" in node.value and node.value in methods:
            found.add(methods[node.value])
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("Call", "SetupCall") and node.args:
            found |= {c.value for c in ast.walk(node.args[0]) if isinstance(c, ast.Constant) and c.value in known}
    out = set()
    for op in found:
        if (name, op) in LOOKS_LIKE:
            continue
        services = {s for s in known[op] if op in allowed[s]} or known[op]
        if (name, op) in MEANS:
            services = set(MEANS[name, op].split())
        else:
            assert len(services) == 1, f"{name} calls {op}: {' or '.join(sorted(services))}? Say which in MEANS."
        out |= {(service, op) for service in services}
    return out


def calls_of(names, allowed: dict) -> dict[tuple[str, str], set[str]]:
    """Every call of these files, with the files that make it."""
    out: dict[tuple[str, str], set[str]] = {}
    for name in names:
        for call in calls_in(name, (SRC / name).read_text(), allowed):
            out.setdefault(call, set()).add(name)
    return out


def listed(allowed: dict) -> set[tuple[str, str]]:
    return {(service, op) for service, ops in allowed.items() for op in ops}


# ------------------------------------------------------------ the IAM actions a call needs

PREFIX = {"sso-admin": "sso", "s3control": "s3"}
# Actions AWS also checks for a call as this tool makes it (tags given on create, a role handed over).
ALSO = {("backup", "CreateBackupPlan"): {"backup:TagResource"}, ("backup", "CreateBackupSelection"): {"iam:PassRole"},
        ("guardduty", "CreateMalwareProtectionPlan"): {"guardduty:TagResource", "iam:PassRole"},
        ("guardduty", "UpdateMalwareProtectionPlan"): {"iam:PassRole"},
        ("s3", "PutBucketReplication"): {"iam:PassRole"}, ("s3control", "CreateJob"): {"iam:PassRole"},
        ("s3control", "CreateAccessPoint"): {"s3:TagResource"}}


def actions_for(service: str, op: str, file: str) -> set[str]:
    if file == "express.py":     # directory buckets: the same calls, checked as s3express actions
        if op == "ListDirectoryBuckets":
            return {"s3express:ListAllMyDirectoryBuckets"}
        own = {"s3express:" + (op if service == "s3control" else setup.IAM_ACTION[op].split(":")[1])}
        return own | ({"s3express:TagResource"} if op == "CreateBucket" else set())
    if (service, op) in READERS:
        return {"s3:GetObject" if op == "GetObject" else "s3:ListBucket"}
    if service == "s3":
        main = {setup.IAM_ACTION.get(op, f"s3:{op}")}
    elif service == "s3control" and op in setup.ACCOUNT_IAM_ACTION:
        main = {setup.ACCOUNT_IAM_ACTION[op]}
    elif service in ("s3tables", "glue"):
        main = set(setup.TABLES_IAM_ACTION.get(op, [f"{service}:{op}"]))
    elif service == "accessanalyzer":
        main = {setup.ANALYZER_IAM_ACTION.get(op, f"access-analyzer:{op}")}
    elif service == "budgets":      # AWS has one permission for every read of a budget
        main = {"budgets:ViewBudget"}
    else:
        main = {f"{PREFIX.get(service, service)}:{op}"}
    return main | ALSO.get((service, op), set())


def needed(calls: dict[tuple[str, str], set[str]]) -> dict[str, set[str]]:
    """action: the calls that need it, as "file operation"."""
    out: dict[str, set[str]] = {}
    for (service, op), files in calls.items():
        for file in files:
            for action in actions_for(service, op, file):
                out.setdefault(action, set()).add(f"{file} {op}")
    return out


def drift(need: dict[str, set[str]], granted: set[str]) -> list[str]:
    """One line per call with no grant and per grant with no call; empty when the two lists agree."""
    return ([f"not granted by setup: {a} (needed by {', '.join(sorted(need[a]))})" for a in sorted(set(need) - granted)]
            + [f"granted by setup, used by no call: {a}" for a in sorted(granted - set(need))])


# Every setting that adds permissions, on.
KEY = f"arn:aws:kms:us-east-1:{ACCOUNT}:key/example"
OPTIONS = {
    "kms_keys": {"kms_keys": {"us-east-1": KEY}},
    "owner_directory": {"owner_directory": "identity-center"},
    "group_grants": {"owner_directory": "identity-center", "group_grants": True},
    "scan_buckets": {"scan_buckets": ["example-uploads"]},
    "access_log_buckets": {"access_log_buckets": {"us-east-1": "example-logs"}},
}
BASE = {"regions": ["us-east-1"]}
EVERYTHING = {**BASE, **{k: v for option in OPTIONS.values() for k, v in option.items()}}


def role_actions(options: dict, managed=("example-data",)) -> set[str]:
    return setup.allowed_actions(setup.role_policy(from_dict(options), managed))


def tool_calls() -> dict[tuple[str, str], set[str]]:
    """The tool role's calls: all but the organization's account list, which the org read role makes."""
    return {c: files for c, files in calls_of(TOOL_FILES, ALLOWED).items() if c[0] != "organizations"}


def setups_calls() -> dict[tuple[str, str], set[str]]:
    """What the role tw-s3 setup writes is for: all but the monthly budget (budget.py), which only a role
    made by a setup file of 2026-12-25 or 26 may read; no role made now may."""
    return {c: files for c, files in tool_calls().items() if c[0] != "budgets"}


# ------------------------------------------------------------ the tool's role

def test_the_role_is_granted_what_the_code_calls_and_nothing_more():
    assert drift(needed(setups_calls()), role_actions(EVERYTHING)) == []


def test_the_allow_list_is_what_the_code_calls():
    made = calls_of(TOOL_FILES, ALLOWED)
    assert {c: f for c, f in made.items() if c in READERS and not f <= READER_FILES} == {}
    assert set(made) - READERS == listed(ALLOWED)


def test_no_used_action_is_denied_everywhere():
    """A Deny on every resource with no condition would beat the grant."""
    policy = setup.role_policy(from_dict(EVERYTHING), ("example-data",))
    denied = [a for st in policy["Statement"] if st["Effect"] == "Deny" and st.get("Resource") == "*"
              and "Condition" not in st for a in st["Action"]]
    assert denied
    assert [a for a in needed(tool_calls()) for d in denied if fnmatchcase(a, d)] == []


@pytest.mark.parametrize("option,adds", [
    # The three key reads are no longer here: the role has them always, on every key of the account (ReadKeyRules,
    # for Who can open this bucket; test_role_setup_file.py).
    ("kms_keys", {"kms:CreateGrant", "kms:RevokeGrant", "kms:PutKeyPolicy"}),
    ("owner_directory", {"sso:ListInstances", "identitystore:ListUsers", "identitystore:ListGroups",
                         "identitystore:ListGroupMemberships"}),
    # iam:ListRoles is no longer here: the role has it always, with iam:ListUsers (ListRolesAndUsers).
    ("group_grants", {"sso:ListInstances", "identitystore:ListUsers", "identitystore:ListGroups",
                      "identitystore:ListGroupMemberships"}),
    ("scan_buckets", {"guardduty:" + a for a in ("ListMalwareProtectionPlans", "GetMalwareProtectionPlan",
                      "CreateMalwareProtectionPlan", "UpdateMalwareProtectionPlan", "DeleteMalwareProtectionPlan",
                      "TagResource")}),
    ("access_log_buckets", {"s3:GetObject", "s3:ListBucket"}),
])
def test_a_feature_that_is_off_is_not_granted(option, adds):
    assert role_actions({**BASE, **OPTIONS[option]}) - role_actions(BASE) == adds


def test_request_metrics_are_granted_only_with_a_managed_bucket():
    assert role_actions(BASE) - role_actions(BASE, ()) == {"s3:PutMetricsConfiguration"}


# ------------------------------------------------------------ the action names, against AWS's own words

def test_action_names_are_the_ones_aws_documents():
    """AWS's description of a call (shipped with botocore) often names the action it needs. Where it names any of
    the service's own, ours is one of them: ListFindingsV2 is allowed by access-analyzer:ListFindings, so a made-up
    ...V2 action (granted until this job) allowed nothing."""
    wrong, checked = [], 0
    for (service, op), files in tool_calls().items():
        text = re.sub(r"<[^>]+>", "", _session.get_service_model(service).operation_model(op).documentation or "")
        for file in files:
            ours = actions_for(service, op, file) - ALSO.get((service, op), set())
            prefixes = {a.split(":")[0] for a in ours}
            said = {a for a in re.findall(r"\b([a-z0-9-]+:[A-Z][A-Za-z0-9]+)", text) if a.split(":")[0] in prefixes}
            if said:
                checked += 1
                if not ours & said:
                    wrong.append(f"{file} {op}: we grant {sorted(ours)}, AWS names {sorted(said)}")
    assert wrong == []
    assert checked > 40      # the descriptions are there and still name actions


# ------------------------------------------------------------ the other sign-ins

def test_setup_makes_only_the_calls_it_lists_and_lists_no_more():
    allowed = {**setup.SETUP_ALLOWED, "sts": ("AssumeRole",)}    # image.py tries the new key by switching once
    assert set(calls_of(sorted(SETUP_FILES), allowed)) == listed(allowed)


def test_files_makes_only_the_calls_it_lists_and_lists_no_more():
    assert set(calls_of(sorted(FILES_FILES), FILES_ALLOWED)) == listed(FILES_ALLOWED)


def test_the_org_role_may_only_make_the_org_call():
    calls = {c: f for c, f in calls_of(TOOL_FILES, ALLOWED).items() if c[0] == "organizations"}
    assert set(calls) == {("organizations", "ListAccounts")}
    assert drift(needed(calls), setup.allowed_actions(setup.org_policy())) == []


def test_the_runner_may_only_switch_to_the_role():
    policy = image.runner_policy(f"arn:aws:iam::{ACCOUNT}:role/example")
    assert setup.allowed_actions(policy) == {"sts:AssumeRole"}


def test_the_roles_left_out_are_used_by_aws_services_only():
    """Every other role setup makes is trusted by a service, never by a person or the tool: no tw-s3 call runs on it."""
    s = from_dict(EVERYTHING)
    plan = setup.plan_setup(s, None, ACCOUNT, backups=True, replication=True)
    trusts = {c.parameters["RoleName"]: json.loads(c.parameters["AssumeRolePolicyDocument"])
              for c in plan.calls if c.operation == "CreateRole"}
    compared = {s.role_name}
    assert compared < set(trusts)
    for name, trust in trusts.items():
        kinds = {kind for st in trust["Statement"] for kind in st["Principal"]}
        assert kinds == ({"AWS"} if name in compared else {"Service"}), name


# ------------------------------------------------------------ the check itself fails on drift

@pytest.mark.parametrize("source,action", [
    ("client.get_bucket_policy_status(Bucket=b)", "s3:GetBucketPolicyStatus"),
    ("getattr(client, 'put_bucket_acl')(Bucket=b)", "s3:PutBucketAcl"),
    ("client.get_paginator('list_backup_jobs')", "backup:ListBackupJobs"),
    ("Call('PutBucketRequestPayment' if off else 'PutBucketPolicy', {}, '')", "s3:PutBucketRequestPayment"),
])
def test_a_new_call_with_no_grant_is_named(source, action):
    calls = {c: {"new.py"} for c in calls_in("new.py", source, ALLOWED)}
    (line,) = drift({**needed(setups_calls()), **needed(calls)}, role_actions(EVERYTHING))
    assert line.startswith(f"not granted by setup: {action} (needed by new.py ")


def test_a_grant_nothing_uses_is_named():
    calls = setups_calls()
    del calls["s3", "GetBucketCors"]
    # s3:GetJobTagging: a made-up extra grant.
    assert drift(needed(calls), role_actions(EVERYTHING) | {"s3:GetJobTagging"}) == [
        "granted by setup, used by no call: s3:GetBucketCORS", "granted by setup, used by no call: s3:GetJobTagging"]
