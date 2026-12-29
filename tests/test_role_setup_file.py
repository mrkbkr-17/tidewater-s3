"""The role the setup file makes, against every call the tool can send.
Offline: no AWS, no sign-in.

Why this file: a normal install, connected with the setup file, ended "Requests and
errors, Turn on for a bucket" in a refusal. The action, s3:PutMetricsConfiguration, is in no statement of that role.
test_permissions_least.py did not see it: it holds the calls against the fullest role tw-s3 setup can write (every
optional setting on, and a managed bucket named), by action name only. The setup file's role is made with the plain
settings and no bucket names, and test_connect.py only holds the file equal to that.

Here the role is read out of the setup file itself, and each call found in the source (the same reading of the code
as test_permissions_least.py, not the tool's own list) is held against it: its action, a resource of the kind the
call is made on, and the Deny entries. A call the file's role does not allow fails this test and is named, unless it
is on one of the two lists below, each line with its reason.

When it fails with "not allowed, on no list": a new call needs its right in the role (setup.py, the owner's yes), or
a line in ON_PURPOSE with the source that says so. When it fails with "on a list, but allowed now": take the line out.
"""

from __future__ import annotations

import json
from dataclasses import replace
from fnmatch import fnmatchcase
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_permissions_least import actions_for, tool_calls
from test_own_account_more import older
from test_role_narrower import older as before_narrower
from tidewater_s3 import grants, malware, offered, setup
from tidewater_s3.apply import apply_plan
from tidewater_s3.aws import ACCESS_POINTS, BATCH, GUARDDUTY, LENS
from tidewater_s3.check import check
from tidewater_s3.connect import tpl
from tidewater_s3.malware import ROLE as SCAN_ROLE
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.sample import ACCOUNT as SAMPLE_ACCOUNT
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings
from tidewater_s3.web import BucketsTool
from tidewater_toolkit import testing as kit
from tidewater_toolkit.serve import Person

ACCOUNT, REGION = kit.ACCOUNT, "us-east-1"
WAITS = "found by the audit, waits for the owner's decision"

# Not allowed by the setup file's role, and nobody has decided that yet (found by the
# audit of the role). Keyed by the action and the kind of resource. Take a line out when the role, or the page, is changed.
# Gaps 1 (request numbers) and 3 (the four reads of the Owner list) were taken out: the setup file's role
# has them now (setup.SETUP_FILE_ONLY and RequestNumbersAnyBucket).
KNOWN_GAPS = {
    # Gap 2: Set malware scanning is offered; the scan statements are written only with scan_buckets set.
    ("guardduty:ListMalwareProtectionPlans", "scan plan"): WAITS,
    ("guardduty:GetMalwareProtectionPlan", "scan plan"): WAITS,
    ("guardduty:CreateMalwareProtectionPlan", "scan plan"): WAITS,
    ("guardduty:UpdateMalwareProtectionPlan", "scan plan"): WAITS,
    ("guardduty:DeleteMalwareProtectionPlan", "scan plan"): WAITS,
    ("guardduty:TagResource", "scan plan"): WAITS,
    ("iam:PassRole", "scanner role"): WAITS,
}
# Not allowed, and meant to be.
ON_PURPOSE = {
    ("s3:ListBucket", "log bucket"): "the only object reads there are, written only when the settings name a log "
                                     "bucket (setup._report_reads); without one the cards say what they need",
    ("s3:GetObject", "log file"): "the same; and refused for every object by NeverObjectsOrAcls (setup._never_objects)",
}
# Not allowed since 2026-12-26, and still asked: only a role made by an earlier setup file has it. Nothing offers it.
OLDER_CONNECTIONS_ONLY = {
    ("budgets:ViewBudget", "budget"): "the setup files of 2026-12-25 and 26 gave it (setup._read_budget); with a later file "
                                      "the answer to the console says that AWS refused (budget.REFUSED)",
}
# Gap 4: the role lets a key grant carry these operations only; a grant in this mode asks for more (every install).
GRANT_MODES_REFUSED = {"replicate": WAITS}


# ------------------------------------------------------------ the role, out of the setup file

def _plain(value):
    """Template text back to a policy: AWS's own names for the account and the region filled in."""
    if isinstance(value, dict):
        if set(value) == {"Fn::Sub"} and isinstance(value["Fn::Sub"], str):
            return value["Fn::Sub"].replace("${AWS::AccountId}", ACCOUNT).replace("${BucketRegion}", REGION)
        return {k: _plain(v) for k, v in value.items()}
    return [_plain(v) for v in value] if isinstance(value, list) else value


def file_role() -> dict:
    made = tpl.document()["Resources"][tpl.ROLE]["Properties"]["Policies"]
    assert [p["PolicyName"] for p in made] == [setup.POLICY_NAME]
    role = _plain(made[0]["PolicyDocument"])
    assert "Fn::" not in json.dumps(role) and "${" not in json.dumps(role)
    return role


def _all(value) -> list:
    return [value] if isinstance(value, str) else list(value or [])


def _hit(patterns, value: str) -> bool:
    return any(fnmatchcase(value.lower(), str(p).lower()) for p in _all(patterns))


def verdict(role: dict, action: str, resource: str) -> str:
    """"allowed", "refused" (a Deny entry that names the action and the resource, whatever its condition) or
    "missing" (no Allow names both). Conditions on an Allow are held apart, below."""
    for st in role["Statement"]:
        if st["Effect"] == "Deny" and "Condition" not in st and _hit(st["Action"], action):
            if _hit(st["Resource"], resource) if "Resource" in st else not _hit(st["NotResource"], resource):
                return "refused"
    for st in role["Statement"]:
        if st["Effect"] == "Allow" and _hit(st["Action"], action) and _hit(st["Resource"], resource):
            return "allowed"
    return "missing"


# ------------------------------------------------------------ what each call is made on

def _role(name: str) -> str:
    return f"arn:aws:iam::{ACCOUNT}:role/{name}"


# The sign-in list's store, as a member account meets it: it belongs to the organisation's main account, not this one.
STORE = "arn:aws:identitystore::444455556666:identitystore/d-1234567890"
# A value that is a tuple: AWS checks the call on every one of them, so the role must allow each.
RESOURCES = {
    # What AWS's Service Authorization Reference names for each list call (read 2026-12-23), each required.
    "people list": (STORE, "arn:aws:identitystore:::user/*"),
    "group list": (STORE, "arn:aws:identitystore:::group/*"),
    "group members": (STORE, "arn:aws:identitystore:::group/a1b2c3d4-example", "arn:aws:identitystore:::membership/*"),
    "bucket": "arn:aws:s3:::example-data",
    "directory bucket": f"arn:aws:s3express:{REGION}:{ACCOUNT}:bucket/example--use1-az4--x-s3",
    "log bucket": "arn:aws:s3:::example-logs",
    "log file": "arn:aws:s3:::example-logs/s3/example-data/2026-12-23-00-00-00-EXAMPLE",
    "access point": f"arn:aws:s3:{REGION}:{ACCOUNT}:accesspoint/example",
    "copy job": f"arn:aws:s3:{REGION}:{ACCOUNT}:job/example",
    "storage report": f"arn:aws:s3:{REGION}:{ACCOUNT}:storage-lens/{setup.LENS_ID}",
    "the file's key": f"arn:aws:kms:{REGION}:{ACCOUNT}:key/1234abcd-12ab-34cd-56ef-1234567890ab",
    "table bucket": f"arn:aws:s3tables:{REGION}:{ACCOUNT}:bucket/example",
    "catalog": f"arn:aws:glue:{REGION}:{ACCOUNT}:catalog/s3tablescatalog",
    "tables connection": f"arn:aws:glue:{REGION}:{ACCOUNT}:connection/aws:s3tables",
    "scan plan": f"arn:aws:guardduty:{REGION}:{ACCOUNT}:malware-protection-plan/example",
    "replication role": _role(Settings().replication_role_name),
    "backup role": _role(Settings().backup_role_name),
    "scanner role": _role(SCAN_ROLE),
    "budget": f"arn:aws:budgets::{ACCOUNT}:budget/tidewater-budget",
    "any": "*",
}
NO_NARROWER = {"s3:ListAllMyBuckets", "s3express:ListAllMyDirectoryBuckets", "s3:ListAccessPoints",
               "s3:ListMultiRegionAccessPoints", "s3:GetAccountPublicAccessBlock", "s3tables:ListTableBuckets"}


def kind_of(action: str, service: str, op: str) -> str:
    """The kind of resource this call is made on, as a key of RESOURCES."""
    prefix = action.split(":")[0]
    if action in NO_NARROWER:
        return "any"
    if action == "iam:PassRole":
        return {"backup": "backup role", "guardduty": "scanner role"}.get(service, "replication role")
    if action == "iam:GetRole":
        return "replication role"       # replication_health.py, the one place it is asked
    if action == "s3:GetObject":
        return "log file"
    if action == "s3:ListBucket":
        return "log bucket"
    if action == "glue:PassConnection":
        return "tables connection"
    if prefix == "identitystore":
        return {"identitystore:ListUsers": "people list", "identitystore:ListGroups": "group list",
                "identitystore:ListGroupMemberships": "group members"}[action]
    if prefix == "s3" and service == "s3control":
        return ("copy job" if op in BATCH else "storage report" if op in LENS else
                "access point" if op in ACCESS_POINTS else "any")
    return {"s3": "bucket", "s3express": "directory bucket", "kms": "the file's key", "s3tables": "table bucket",
            "glue": "catalog", "guardduty": "scan plan", "budgets": "budget"}.get(prefix, "any")


def asked() -> dict[tuple[str, str], set[str]]:
    """(action, kind of resource): the calls that need it, as "file operation"."""
    out: dict[tuple[str, str], set[str]] = {}
    for (service, op), files in tool_calls().items():
        for file in files:
            for action in actions_for(service, op, file):
                out.setdefault((action, kind_of(action, service, op)), set()).add(f"{file} {op}")
    return out


def verdict_on(role: dict, action: str, kind: str) -> str:
    """The verdict on a kind of resource; where AWS checks several resources, the worst of them."""
    found = {verdict(role, action, resource) for resource in _all(RESOURCES[kind])}
    return next(v for v in ("refused", "missing", "allowed") if v in found)


def not_allowed(role: dict) -> dict[tuple[str, str], str]:
    return {need: found for need in asked() if (found := verdict_on(role, *need)) != "allowed"}


# ------------------------------------------------------------ the tests

def test_the_setup_files_role_allows_every_call_the_tool_can_send_or_the_gap_is_listed():
    need, gaps = asked(), not_allowed(file_role())
    listed = {**KNOWN_GAPS, **ON_PURPOSE, **OLDER_CONNECTIONS_ONLY}
    new = [f"{action} on a {kind} is {gaps[action, kind]} in the setup file's role, on no list (needed by "
           f"{', '.join(sorted(need[action, kind]))})" for action, kind in sorted(set(gaps) - set(listed))]
    assert new == [], "not allowed, on no list:\n" + "\n".join(new)
    stale = sorted(set(listed) - set(gaps))
    assert stale == [], f"on a list, but allowed now (take the line out): {stale}"


def test_no_gap_is_on_both_lists_and_each_has_a_reason():
    assert set(KNOWN_GAPS).isdisjoint(ON_PURPOSE)
    assert all(isinstance(why, str) and len(why) > 20 for why in [*KNOWN_GAPS.values(), *ON_PURPOSE.values()])


def test_the_role_read_from_the_file_is_the_one_setup_writes_for_it():
    """So the comparison above is with the file, and with what the package scans counted."""
    assert file_role() == setup.role_policy(tpl.settings_for(ACCOUNT, REGION), setup_file=True)


# What the setup file's role has that tw-s3 setup's role for the same settings has not: written out here in full, so
# a right cannot join or leave the file's role, or change its resource, without this text changing too.
THE_FILE_ADDS = [
    {"Sid": "FindOwnerDirectory", "Effect": "Allow", "Resource": "*", "Action": ["sso:ListInstances"]},
    {"Sid": "ReadOwnerDirectory", "Effect": "Allow",
     "Resource": ["arn:aws:identitystore::*:identitystore/*", "arn:aws:identitystore:::group/*",
                  "arn:aws:identitystore:::user/*"],
     "Action": ["identitystore:ListGroups", "identitystore:ListUsers"]},
    # Everything kept in a store (users, groups, who is in which group): one step wider than AWS's narrowest for this
    # call, because the narrowest form holds a word the tool's code may not (setup.py says why; the owner's call).
    {"Sid": "ReadGroupMembers", "Effect": "Allow",
     "Resource": ["arn:aws:identitystore::*:identitystore/*", "arn:aws:identitystore:::*"],
     "Action": ["identitystore:ListGroupMemberships"]},
    {"Sid": "RequestNumbersAnyBucket", "Effect": "Allow", "Action": ["s3:PutMetricsConfiguration"],
     "Resource": "arn:aws:s3:::*", "Condition": {"StringEquals": {"s3:ResourceAccount": ACCOUNT}}},
]


def test_the_files_role_is_setups_role_with_exactly_four_statements_more():
    """Nothing else added, removed, changed or moved: with the four taken out, the two are the same document."""
    role, plain = file_role(), setup.role_policy(tpl.settings_for(ACCOUNT, REGION))
    assert [st for st in role["Statement"] if st not in plain["Statement"]] == THE_FILE_ADDS
    assert [st for st in role["Statement"] if st not in THE_FILE_ADDS] == plain["Statement"]
    assert {k: v for k, v in role.items() if k != "Statement"} == {k: v for k, v in plain.items() if k != "Statement"}
    assert setup.allowed_actions(role) - setup.allowed_actions(plain) == {
        "s3:PutMetricsConfiguration", "sso:ListInstances", "identitystore:ListUsers", "identitystore:ListGroups",
        "identitystore:ListGroupMemberships"}
    assert all(st["Effect"] == "Allow" for st in THE_FILE_ADDS)
    # One condition, and it only narrows: request numbers on this account's own buckets (finding 5 of the role read).
    assert [st["Sid"] for st in THE_FILE_ADDS if "Condition" in st] == ["RequestNumbersAnyBucket"]
    # No Sid twice, also with the Owner list on in the settings the file's role is made from.
    for s in (tpl.settings_for(ACCOUNT, REGION),
              tpl.settings_for(ACCOUNT, REGION, Settings(owner_directory="identity-center", group_grants=True))):
        sids = [st["Sid"] for st in setup.role_policy(s, ["example-data"], setup_file=True)["Statement"] if "Sid" in st]
        assert len(sids) == len(set(sids)) and "ManagedBucketsOnly" not in sids


def test_tw_s3_setups_own_role_is_as_it_was():
    """The two additions are the file's alone: setup's role still gives request numbers bucket by bucket, and the
    reads of the Owner list only with the setting on, on the resource it always had."""
    s = tpl.settings_for(ACCOUNT, REGION)
    assert "PutMetricsConfiguration" not in json.dumps(setup.role_policy(s))
    assert "identitystore" not in json.dumps(setup.role_policy(s)) and "sso:" not in json.dumps(setup.role_policy(s))
    named = setup.role_policy(s, ["example-data"])
    assert verdict(named, "s3:PutMetricsConfiguration", RESOURCES["bucket"]) == "allowed"
    assert verdict(named, "s3:PutMetricsConfiguration", "arn:aws:s3:::someone-elses") == "missing"
    on = setup.role_policy(tpl.settings_for(ACCOUNT, REGION, Settings(owner_directory="identity-center")))
    assert [(st["Sid"], st["Resource"]) for st in on["Statement"] if "identitystore" in json.dumps(st)] == [
        ("ReadOwnerDirectory", "*"), ("ReadGroupMembers", "*")]


# ------------------------------------------------------------ who can open this bucket

WHO_CAN_OPEN = [
    {"Sid": "ReadPermissions", "Effect": "Allow", "Resource": "*",
     "Action": ["iam:GetAccountAuthorizationDetails", "iam:SimulatePrincipalPolicy"]},
    {"Sid": "ReadKeyRules", "Effect": "Allow", "Resource": f"arn:aws:kms:*:{ACCOUNT}:key/*",
     "Action": ["kms:DescribeKey", "kms:GetKeyPolicy", "kms:ListGrants"]},
]
POINT_READ = "s3:GetAccessPointPolicyStatus"        # the one of the four access point reads the role did not have
WHO_SETTINGS = {
    "default": (Settings(), ()), "two managed buckets": (Settings(), ("example-a", "example-b")),
    "owner list and groups": (Settings(owner_directory="identity-center", group_grants=True), ()),
    "a key": (tpl.settings_for(ACCOUNT, REGION), ()), "scanning": (Settings(scan_buckets=("example-a",)), ()),
}


def before_express_reads(role: dict) -> dict:
    """The role before it could read the settings of every high-speed bucket: the three reads of a high-speed bucket's
    settings were in ManagedDirectoryBuckets, so only where Tidewater's tag is on the bucket."""
    out = []
    for st in role["Statement"]:
        if st.get("Sid") == "ReadDirectoryBuckets":
            continue
        if st.get("Sid") == "ManagedDirectoryBuckets":
            assert not any(":Get" in a for a in st["Action"])
            st = {**st, "Action": ["s3express:" + op for op in (
                "GetBucketPolicy", "PutBucketPolicy", "GetEncryptionConfiguration", "PutEncryptionConfiguration",
                "GetLifecycleConfiguration", "PutLifecycleConfiguration", "DeleteBucket")]}
        out.append(st)
    return {**role, "Statement": out}


def _before(role: dict) -> dict:
    """The role with what the yes added taken out again, the account limit of test_own_account_more.py and the refused
    session on a high-speed bucket, which came later and only narrow."""
    out = []
    for st in before_narrower(older(before_express_reads(role)))["Statement"]:
        if st in WHO_CAN_OPEN:
            continue
        if st.get("Sid") == "NeverObjectsOrAcls":
            st = {**st, "Action": [a for a in st["Action"] if a != "s3express:CreateSession"]}
        out.append({**st, "Action": [a for a in st["Action"] if a != POINT_READ]} if st.get("Sid") == "ManageAccessPoints" else st)
    # The one mark (2026-12-26): the same statements, which took only the old mark then.
    return json.loads(json.dumps({**role, "Statement": out}).replace('["tidewater-s3", "tidewater-buckets"]', '"tidewater-buckets"'))


@pytest.mark.parametrize("setup_file", [False, True])
@pytest.mark.parametrize("name", list(WHO_SETTINGS))
def test_the_yes_added_these_reads_and_nothing_else_in_every_setting(name, setup_file):
    settings, managed = WHO_SETTINGS[name]
    role = setup.role_policy(settings, managed, setup_file=setup_file, account=ACCOUNT)
    assert [st for st in role["Statement"] if st in WHO_CAN_OPEN] == WHO_CAN_OPEN
    points = next(st for st in role["Statement"] if st.get("Sid") == "ManageAccessPoints")
    assert points["Action"].count(POINT_READ) == 1 and points["Resource"] == "arn:aws:s3:*:*:accesspoint/*"
    # tests/fixtures/role-before-who.json: the same roles, written by the code of the release line at 963aa29f.
    before = json.loads((Path(__file__).parent / "fixtures" / "role-before-who.json").read_text(encoding="utf-8"))
    assert _before(role) == before[f"{name}, {'the setup file' if setup_file else 'tw-s3 setup'}"]


def test_every_added_action_only_reads():
    """Each added action with its access level as AWS classes actions (written down here by hand; not looked up again
    for this job). A new action must be added with its level, and none but Read or List passes."""
    level = {"iam:GetAccountAuthorizationDetails": "Read", "iam:SimulatePrincipalPolicy": "Read", "kms:DescribeKey": "Read",
             "kms:GetKeyPolicy": "Read", "kms:ListGrants": "List", POINT_READ: "Read"}
    added = {a for st in WHO_CAN_OPEN for a in st["Action"]} | {POINT_READ}
    assert added == set(level) and set(level.values()) <= {"Read", "List"}
    assert all(a.split(":")[1].startswith(("Get", "List", "Describe", "Simulate")) and "*" not in a for a in added)
    role = file_role()
    other_key = f"arn:aws:kms:eu-west-1:{ACCOUNT}:key/other"
    for action in ("kms:PutKeyPolicy", "kms:CreateGrant", "kms:RevokeGrant", "kms:Decrypt", "kms:ScheduleKeyDeletion"):
        assert verdict(role, action, other_key) != "allowed"
    for action in ("iam:PutRolePolicy", "iam:AttachRolePolicy", "iam:CreateUser", "iam:SimulateCustomPolicy"):
        assert verdict(role, action, _role("someone")) == "missing"


def test_the_refusal_the_owner_met_is_gone_and_reaches_no_further_than_buckets():
    role = file_role()
    assert verdict(role, "s3:PutMetricsConfiguration", RESOURCES["bucket"]) == "allowed"
    assert verdict(role, "s3:PutMetricsConfiguration", "arn:aws:s3:::someone-elses") == "allowed"   # any bucket: the plan's words
    assert verdict(role, "s3:GetMetricsConfiguration", RESOURCES["bucket"]) == "allowed"
    assert tpl.template().count("PutMetricsConfiguration") == 1
    need = asked()["s3:PutMetricsConfiguration", "bucket"]
    assert {"change.py PutBucketMetricsConfiguration", "change.py DeleteBucketMetricsConfiguration"} <= need
    # Buckets only: not an access point, a job, a storage report or a table bucket.
    for kind in ("access point", "copy job", "storage report", "table bucket", "directory bucket"):
        assert verdict(role, "s3:PutMetricsConfiguration", RESOURCES[kind]) == "missing"


def test_the_owner_lists_four_reads_are_allowed_and_nothing_else_of_the_sign_in_list():
    role = file_role()
    for action, kind in (("sso:ListInstances", "any"), ("identitystore:ListUsers", "people list"),
                         ("identitystore:ListGroups", "group list"),
                         ("identitystore:ListGroupMemberships", "group members")):
        assert verdict_on(role, action, kind) == "allowed"
        assert (action, kind) in asked()
    # Each of the resources AWS names is needed: with one left out of the statement the call is not allowed.
    for sid, kinds in (("ReadOwnerDirectory", ("people list", "group list")), ("ReadGroupMembers", ("group members",))):
        whole = next(st for st in role["Statement"] if st.get("Sid") == sid)
        for left_out in whole["Resource"]:
            less = {"Statement": [{**whole, "Resource": [r for r in whole["Resource"] if r != left_out]}]}
            assert "missing" in {verdict_on(less, a, k) for a in whole["Action"] for k in kinds}
    # "Everything kept in a store" does not reach the store itself, in this account or another: it is named apart.
    members = next(st for st in role["Statement"] if st.get("Sid") == "ReadGroupMembers")
    assert not _hit("arn:aws:identitystore:::*", STORE) and _hit(members["Resource"], STORE)
    # Read only, and only these: nothing of the list can be changed, and no single person or group looked up.
    granted = {a for a in setup.allowed_actions(role) if a.split(":")[0] in ("sso", "identitystore", "sso-directory")}
    assert granted == {"sso:ListInstances", "identitystore:ListUsers", "identitystore:ListGroups",
                       "identitystore:ListGroupMemberships"}
    for action in ("identitystore:CreateUser", "identitystore:DeleteGroup", "identitystore:DescribeUser",
                   "identitystore:GetUserId", "sso:ListPermissionSets", "sso:CreateAccountAssignment"):
        assert verdict(role, action, STORE) == "missing" and verdict(role, action, "*") == "missing"


def test_a_new_call_with_no_right_would_fail_here():
    role = file_role()
    assert verdict(role, "s3:PutAccelerateConfiguration", RESOURCES["bucket"]) == "missing"
    assert verdict(role, "s3:GetObject", RESOURCES["log file"]) == "refused"
    assert verdict(role, "s3:DeleteBucketPolicy", RESOURCES["bucket"]) == "refused"
    # Allowed, but not on this resource: a key that is not the file's, a role that is not the replication role.
    # (Its rules can be read, for Who can open this bucket; nothing else can be done with it.)
    assert verdict(role, "kms:CreateGrant", f"arn:aws:kms:eu-west-1:{ACCOUNT}:key/other") == "missing"
    assert verdict(role, "kms:DescribeKey", "arn:aws:kms:eu-west-1:444455556666:key/other") == "missing"
    assert verdict(role, "iam:GetRole", _role("some-other-role")) == "missing"
    assert verdict(role, "iam:PassRole", RESOURCES["scanner role"]) == "missing"


def test_every_kind_of_resource_is_used_and_every_call_has_one():
    kinds = {kind for _, kind in asked()}
    assert kinds <= set(RESOURCES)
    assert set(RESOURCES) - kinds == set()


# The conditions on the role's Allow statements, each with why the tool's own call meets it. A condition that is new,
# changed or gone fails here, so it is read again against the call: a condition is as able to refuse as a missing right.
CONDITIONS = {
    "kms:ResourceAliases": "the file makes the key with this alias (tpl.KEY_ALIAS), and the settings name it by it",
    "kms:GrantConstraintType": "grants.key_spec always gives EncryptionContextSubset, the bucket's ARN",
    "kms:GrantOperations": "grants.key_spec's operations, held below mode by mode",
    "aws:RequestTag/ManagedBy": "express.create gives the bucket its tags, ManagedBy among them, in the create itself; "
                                "backups.backup_plan does the same for a backup plan",
    "aws:ResourceTag/ManagedBy": "the tool changes only a directory bucket, or a backup plan, it tagged at the create",
    "s3:ResourceAccount": "the tool changes request metrics only on buckets of the account it is set up for: every call "
                          "names it as ExpectedBucketOwner; access points are asked for in that account only (AccountId)",
    "s3express:ResourceAccount": "express.arn names the account the tool is set up for",
    "aws:ResourceAccount": "tables.py takes table buckets from the account's own list, or makes them there",
    "iam:PassedToService": "the role is handed to the one service its own plan names (S3, Batch Operations, AWS Backup)",
}


def test_every_condition_on_an_allow_is_one_that_was_read_against_the_call():
    found = {key for st in file_role()["Statement"] if st["Effect"] == "Allow"
             for test in (st.get("Condition") or {}).values() for key in test}
    assert found == set(CONDITIONS)


def test_a_key_grant_asks_only_for_operations_the_role_lets_it_carry():
    allowed = {op for st in file_role()["Statement"] if st["Effect"] == "Allow" and "kms:CreateGrant" in _all(st["Action"])
               for op in st["Condition"]["ForAllValues:StringEquals"]["kms:GrantOperations"]}
    assert allowed
    refused = set()
    for mode in ("read", "write", "read-write", "replicate"):
        spec = grants.key_spec("example-data", SimpleNamespace(mode=mode, sid="x", principal=_role("someone")))
        assert spec["Constraints"] == {"EncryptionContextSubset": {"aws:s3:arn": RESOURCES["bucket"]}}
        if not set(spec["Operations"]) <= allowed:
            refused.add(mode)
    assert refused == set(GRANT_MODES_REFUSED)


# ------------------------------------------------------------ gap 2: its calls are out of reach on such an install

SCAN_CALLS = {(a, k) for a, k in KNOWN_GAPS if a.startswith("guardduty:") or k == "scanner role"}


@pytest.fixture
def scan_sample(tmp_path, monkeypatch):
    """The sample account, and every call the tool makes to GuardDuty in it, by name."""
    sample = Sample(Settings(), folder=tmp_path)
    asked_for: list[str] = []
    real = sample.aws.client

    class Watched:
        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, name):
            asked_for.append(name)
            return getattr(self._inner, name)

    def client(service, region):
        found = real(service, region)
        return Watched(found) if service == "guardduty" else found
    monkeypatch.setattr(sample.aws, "client", client)
    yield sample, asked_for
    sample.close()


def _every_way_to_scan(sample, settings) -> list[str]:
    """The check, tw-s3 scan (on, off, and applying a plan made elsewhere), and the page's own plan: what each said."""
    bucket, said = "crm-prod-use1-k3x9", []
    done = check(sample.aws.s3, SAMPLE_ACCOUNT, settings, scan_for=sample.aws.client)
    said.append(f"checked {len(done.buckets)}, {len(done.errors)} not")
    for choice in ("on", "off"):
        try:
            said.append(malware.plan_scan(sample.aws, SAMPLE_ACCOUNT, settings, bucket, choice).action)
        except PlanRefused as e:
            said.append(e.problems["bucket"].split(". ")[0])      # without what to do about it
    tool = BucketsTool(settings, sample.aws, sample.state)
    try:
        tool.plan({"action": "scan", "bucket": bucket, "fields": {"choice": "on"}}, Person(id="someone"))
        said.append("planned")
    except PlanRefused as e:
        said.append(next(iter(e.problems)))
    return said


def test_gap_2s_calls_cannot_be_reached_on_an_install_connected_with_the_setup_file(scan_sample, monkeypatch):
    sample, asked_for = scan_sample
    assert {op for (service, op) in tool_calls() if service == "guardduty"} == set(GUARDDUTY)
    assert len(SCAN_CALLS) == 7
    plain = replace(sample.settings, scan_buckets=())
    monkeypatch.setattr(offered, "by_setup_file", lambda settings: False)     # a plan made where it may, brought as a file
    elsewhere = malware.plan_scan(sample.aws, SAMPLE_ACCOUNT, plain, "crm-prod-use1-k3x9", "on")
    monkeypatch.setattr(offered, "by_setup_file", lambda settings: True)
    asked_for.clear()
    outside = "this bucket is outside scan_buckets in setup"
    said = _every_way_to_scan(sample, plain)
    assert said[1:] == [outside, outside, "action"] and said[0].endswith(", 0 not")      # every bucket still checked
    result = apply_plan(elsewhere, sample.aws.s3(elsewhere.region), SAMPLE_ACCOUNT, confirm=elsewhere.bucket,
                        settings=plain, target_for=sample.aws.client)
    assert result.status == "refused" and not result.calls
    assert asked_for == []      # not one call to GuardDuty, and so no scanner role handed to it


def test_an_install_made_with_tw_s3_setup_and_scan_buckets_scans_as_before(scan_sample, monkeypatch):
    sample, asked_for = scan_sample
    monkeypatch.setattr(offered, "by_setup_file", lambda settings: False)
    for named in ((), ("crm-prod-use1-k3x9",)):
        asked_for.clear()
        said = _every_way_to_scan(sample, replace(sample.settings, scan_buckets=named))
        assert said[1:] == ["scan", "scan", "planned"]
        assert "list_malware_protection_plans" in asked_for
    role = setup.role_policy(replace(tpl.settings_for(ACCOUNT, REGION), scan_buckets=("example-data",)))
    assert all(verdict(role, action, RESOURCES[kind]) == "allowed" for action, kind in SCAN_CALLS)


def test_scan_buckets_named_on_a_setup_file_install_is_left_to_the_command(scan_sample, monkeypatch):
    """Naming a bucket there means tw-s3 setup was run for it by hand: the check and tw-s3 scan work, no page offers it."""
    sample, _ = scan_sample
    monkeypatch.setattr(offered, "by_setup_file", lambda settings: True)
    said = _every_way_to_scan(sample, replace(sample.settings, scan_buckets=("crm-prod-use1-k3x9",)))
    assert said[1:] == ["scan", "scan", "action"]
