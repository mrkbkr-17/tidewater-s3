"""Who can open this bucket, the evaluator (who_opens.py, levels.py): table tests, one case per rule.

Offline, made-up accounts only. The expected answers are written from AWS's documentation, not from the code:
IAM User Guide "Policy evaluation logic" (an explicit Deny wins; in one account an Allow in an identity policy or in
the resource policy is enough), "Permissions boundaries" (a boundary limits a bucket-policy allow that names a role
ARN; not one that names an IAM user ARN or a role session ARN, and not one for everyone narrowed by aws:PrincipalArn),
"Condition operators" (a key that is absent: false, true for a negated operator, true with IfExists), "NotPrincipal";
KMS Developer Guide "Default key policy" (the key policy must allow; the account as principal hands over to IAM);
S3 User Guide, access points (the point and the bucket must both allow) and SSE-KMS (Decrypt to read,
GenerateDataKey to add).
"""

import json
import time
from urllib.parse import quote

import pytest

from tidewater_s3 import grants as G
from tidewater_s3 import levels as L
from tidewater_s3 import network as NET
from tidewater_s3 import who_opens as W
from tidewater_s3.access_points import Point, point_arn
from tidewater_s3.recipe import tls_only_policy
from tidewater_s3.settings import from_dict

A = "111122223333"
OTHER = "9" * 12
B = "ledger-prod-use1-f2a8"
REGION = "us-east-1"
ARN = f"arn:aws:s3:::{B}"
OBJ = ARN + "/*"
KEY = f"arn:aws:kms:{REGION}:{A}:key/1234abcd-12ab-34cd-56ef-1234567890ab"
USER = f"arn:aws:iam::{A}:user/hana"
ROLE = f"arn:aws:iam::{A}:role/etl"
VARIABLE = "$" + "{aws:username}"
YES, NO, UNSURE = "yes", "no", "unsure"
S = from_dict({})


def allow(action, resource="*", **more):
    return {"Effect": "Allow", "Action": action, "Resource": resource, **more}


def deny(action, resource="*", **more):
    return {"Effect": "Deny", "Action": action, "Resource": resource, **more}


def doc(*statements):
    return {"Version": "2012-10-17", "Statement": list(statements)}


def named(principal, action, resource=OBJ, effect="Allow", **more):
    """A bucket-policy statement naming a principal (an ARN, "*" or an account)."""
    who = "*" if principal == "*" else {"AWS": principal}
    return {"Effect": effect, "Principal": who, "Action": action, "Resource": resource, **more}


def user(*statements, name="hana", attached=(), groups=(), boundary=None):
    out = {"UserName": name, "Arn": f"arn:aws:iam::{A}:user/{name}", "UserId": "AIDAEXAMPLE" + name.upper().ljust(9, "0"),
           "Path": "/", "GroupList": list(groups),
           "UserPolicyList": [{"PolicyName": "inline", "PolicyDocument": doc(*statements)}] if statements else [],
           "AttachedManagedPolicies": [{"PolicyName": a, "PolicyArn": f"arn:aws:iam::{A}:policy/{a}"} for a in attached]}
    if boundary:
        out["PermissionsBoundary"] = {"PermissionsBoundaryType": "Policy",
                                      "PermissionsBoundaryArn": f"arn:aws:iam::{A}:policy/{boundary}"}
    return out


def role(*statements, name="etl", path="/", attached=(), boundary=None, trust=None):
    out = {"RoleName": name, "Arn": f"arn:aws:iam::{A}:role{path}{name}", "RoleId": "AROAEXAMPLE" + name.upper()[:9].ljust(9, "0"),
           "Path": path, "AssumeRolePolicyDocument": trust or doc({"Effect": "Allow", "Action": "sts:AssumeRole",
                                                                   "Principal": {"Service": "glue.amazonaws.com"}}),
           "RolePolicyList": [{"PolicyName": "inline", "PolicyDocument": doc(*statements)}] if statements else [],
           "AttachedManagedPolicies": [{"PolicyName": a, "PolicyArn": f"arn:aws:iam::{A}:policy/{a}"} for a in attached]}
    if boundary:
        out["PermissionsBoundary"] = {"PermissionsBoundaryType": "Policy",
                                      "PermissionsBoundaryArn": f"arn:aws:iam::{A}:policy/{boundary}"}
    return out


def managed(name, *statements):
    return {"PolicyName": name, "Arn": f"arn:aws:iam::{A}:policy/{name}", "PolicyVersionList": [
        {"VersionId": "v1", "IsDefaultVersion": False, "Document": doc(allow("*"))},
        {"VersionId": "v2", "IsDefaultVersion": True, "Document": doc(*statements)}]}


def group(name, *statements, attached=()):
    return {"GroupName": name, "Arn": f"arn:aws:iam::{A}:group/{name}",
            "GroupPolicyList": [{"PolicyName": name + "-inline", "PolicyDocument": doc(*statements)}] if statements else [],
            "AttachedManagedPolicies": [{"PolicyName": a, "PolicyArn": f"arn:aws:iam::{A}:policy/{a}"} for a in attached]}


def account(*entries, groups=(), policies=()):
    return {"UserDetailList": [e for e in entries if "UserName" in e], "RoleDetailList": [e for e in entries if "RoleName" in e],
            "GroupDetailList": list(groups), "Policies": list(policies)}


def bucket(policy=None, **more):
    found = {"policy": policy, "encryption": more.pop("encryption", {"algorithm": "AES256", "kms_key": None}),
             "bucket_key": more.pop("bucket_key", False)}
    return W.bucket_of(B, A, found, region=REGION, **more)


def row_of(entry, policy=None, groups=(), policies=(), **more):
    """The first identity's row."""
    return W.who_can_open(bucket(policy, **more), account(entry, groups=groups, policies=policies))["identities"][0]


def short(row):
    """read list add delete settings, as five words."""
    return " ".join(row["answers"][cap]["answer"] for cap in ("read", "list", "add", "delete", "settings"))


READ = allow("s3:GetObject", OBJ)
NOTHING = "no no no no no"
EVERYTHING = "yes yes yes yes yes"
ONLY_READ = "yes no no no no"
NO_BOUNDARY_ALLOW = managed("OnlyEc2", allow("ec2:*"))
S3_BOUNDARY = managed("S3Boundary", allow("s3:*"))
TLS = tls_only_policy(B)["Statement"]
NETWORK = NET.statement(B, NET.Rule.parse("vpce", ["vpce-0a1b2c3d4e5f60718"]), A, S)
TAGGED = {"StringEquals": {"aws:PrincipalTag/project": "ledger"}}


# name, the identity, the bucket's policy statements, more of the account, the five answers, and what else must hold
# for the read answer.
CASES = [
    # --- the two places an allow can be
    ("nothing allows", user(), [], {}, NOTHING, {"reason": None}),
    ("own permissions allow", user(READ), [], {}, ONLY_READ, {"reason": "own_permissions", "policy": "inline"}),
    ("the bucket policy names the user", user(), [named(USER, "s3:GetObject", Sid="ByHand")], {}, ONLY_READ,
     {"reason": "added_here", "sid": "ByHand", "policy": None}),
    ("both allow", user(READ), [named(USER, "s3:GetObject")], {}, ONLY_READ, {"reason": "both"}),
    ("everything on everything", user(allow("*")), [], {}, EVERYTHING, {}),
    ("a managed policy, its default version", user(attached=["S3ReadEverything"]), [],
     {"policies": [managed("S3ReadEverything", allow(["s3:GetObject", "s3:ListBucket"]))]}, "yes yes no no no",
     {"policy": "S3ReadEverything"}),
    ("a policy of the user's IAM group", user(groups=["auditors"]), [], {"groups": [group("auditors", READ)]}, ONLY_READ,
     {"policy": "auditors-inline", "group": "auditors"}),
    ("an allow for another bucket", user(allow("s3:*", "arn:aws:s3:::other-bucket/*")), [], {}, NOTHING, {}),
    ("the bucket policy names somebody else", user(), [named(ROLE, "s3:GetObject")], {}, NOTHING, {}),
    # --- an explicit Deny wins
    ("a Deny of the user's own beats the bucket's allow", user(deny("s3:GetObject")), [named(USER, "s3:GetObject")], {},
     NOTHING, {}),
    ("a Deny in the bucket policy beats the user's own allow", user(allow("s3:*")),
     [named(USER, "s3:GetObject", effect="Deny")], {}, "no yes yes yes yes", {}),
    ("a Deny in the boundary wins", user(READ, boundary="Stop"), [named(USER, "s3:GetObject")],
     {"policies": [managed("Stop", allow("*"), deny("s3:GetObject"))]}, NOTHING, {}),
    ("a Deny of another action changes nothing", user(READ, deny("s3:PutObject")), [], {}, ONLY_READ, {}),
    # --- permission boundaries
    ("boundary without the allow limits own permissions", user(READ, boundary="OnlyEc2"), [],
     {"policies": [NO_BOUNDARY_ALLOW]}, NOTHING, {}),
    ("boundary with the allow lets own permissions count", user(READ, boundary="S3Boundary"), [],
     {"policies": [S3_BOUNDARY]}, ONLY_READ, {}),
    ("boundary does not limit a bucket policy that names the user", user(boundary="OnlyEc2"),
     [named(USER, "s3:GetObject")], {"policies": [NO_BOUNDARY_ALLOW]}, ONLY_READ, {"reason": "added_here"}),
    ("boundary limits a bucket policy that names the role", role(boundary="OnlyEc2"), [named(ROLE, "s3:GetObject")],
     {"policies": [NO_BOUNDARY_ALLOW]}, NOTHING, {}),
    ("a role named by the bucket policy needs no policy of its own", role(), [named(ROLE, "s3:GetObject")], {}, ONLY_READ,
     {"reason": "added_here"}),
    ("a role named by the bucket policy, boundary allows", role(boundary="S3Boundary"), [named(ROLE, "s3:GetObject")],
     {"policies": [S3_BOUNDARY]}, ONLY_READ, {}),
    ("boundary does not limit everyone narrowed by aws:PrincipalArn", role(boundary="OnlyEc2"),
     [named("*", "s3:GetObject", Condition={"ArnEquals": {"aws:PrincipalArn": ROLE}})], {"policies": [NO_BOUNDARY_ALLOW]},
     ONLY_READ, {}),
    ("everyone, plain, against a boundary without the allow: AWS's guide does not say", role(boundary="OnlyEc2"),
     [named("*", "s3:GetObject")], {"policies": [NO_BOUNDARY_ALLOW]}, "unsure no no no no", {"unsure": "pattern"}),
    ("a boundary that is not in the document", user(READ, boundary="Missing"), [], {}, "unsure no no no no",
     {"unsure": "pattern"}),
    # --- who the bucket policy names
    ("everyone, in the same account", user(), [named("*", "s3:GetObject")], {}, ONLY_READ, {}),
    ("the account itself named: AWS's guide does not say it is enough", user(),
     [named(f"arn:aws:iam::{A}:root", "s3:GetObject")], {}, "unsure no no no no", {"unsure": "pattern"}),
    ("the account by its number, with an allow of the user's own", user(READ), [named(A, "s3:GetObject")], {}, ONLY_READ, {}),
    ("another account named", user(), [named(f"arn:aws:iam::{OTHER}:root", "s3:GetObject")], {}, NOTHING, {}),
    ("the user by IAM's own ID", user(), [named("AIDAEXAMPLEHANA00000", "s3:GetObject")], {}, ONLY_READ, {}),
    ("a service named", user(), [{"Effect": "Allow", "Principal": {"Service": "logging.s3.amazonaws.com"},
                                  "Action": "s3:GetObject", "Resource": OBJ}], {}, NOTHING, {}),
    ("NotPrincipal with Deny, somebody else exempt", user(READ),
     [{"Effect": "Deny", "NotPrincipal": {"AWS": ROLE}, "Action": "s3:*", "Resource": [ARN, OBJ]}], {}, NOTHING, {}),
    ("NotPrincipal with Deny, the user exempt: depends on how AWS reads the list", user(READ),
     [{"Effect": "Deny", "NotPrincipal": {"AWS": [USER, f"arn:aws:iam::{A}:root"]}, "Action": "s3:*", "Resource": [ARN, OBJ]}],
     {}, "unsure no no no no", {"unsure": "pattern"}),
    ("NotPrincipal with Deny always denies an identity with a boundary", user(READ, boundary="S3Boundary"),
     [{"Effect": "Deny", "NotPrincipal": {"AWS": [USER, f"arn:aws:iam::{A}:root"]}, "Action": "s3:*", "Resource": [ARN, OBJ]}],
     {"policies": [S3_BOUNDARY]}, NOTHING, {}),
    # --- wildcards, NotAction, NotResource
    ("s3:Get* reads", user(allow("s3:Get*")), [], {}, ONLY_READ, {}),
    ("any case in an action", user(allow("S3:GETOBJECT")), [], {}, ONLY_READ, {}),
    ("a question mark in an action", user(allow("s3:GetObjec?")), [], {}, ONLY_READ, {}),
    ("s3:* on the bucket alone is the bucket, not its files", user(allow("s3:*", ARN)), [], {}, "no yes no no yes", {}),
    ("a star in the bucket's name runs on into its files", user(allow("s3:*", "arn:aws:s3:::ledger-*")), [], {},
     EVERYTHING, {"folder": None}),
    ("NotAction leaves only that out", user({"Effect": "Allow", "NotAction": "s3:Delete*", "Resource": "*"}), [], {},
     "yes yes yes no yes", {}),
    ("NotAction with Deny denies the rest", user(allow("*"), {"Effect": "Deny", "NotAction": ["s3:Get*", "s3:List*"],
                                                           "Resource": "*"}), [], {}, "yes yes no no no", {}),
    ("NotResource naming another bucket", user({"Effect": "Allow", "Action": "s3:GetObject",
                                                "NotResource": "arn:aws:s3:::other/*"}), [], {}, ONLY_READ, {}),
    ("NotResource naming this bucket's files", user({"Effect": "Allow", "Action": "s3:GetObject", "NotResource": OBJ}), [],
     {}, NOTHING, {}),
    # --- folders
    ("an allow for one folder", user(allow("s3:GetObject", ARN + "/reports/*")), [], {}, ONLY_READ, {"folder": "reports/"}),
    ("names that start with some letters", user(allow("s3:GetObject", ARN + "/rep*")), [], {}, ONLY_READ,
     {"folder": None, "pattern": "rep*"}),
    ("a Deny for one folder leaves the rest", user(READ, deny("s3:GetObject", ARN + "/secret/*")), [], {}, ONLY_READ,
     {"folder": None}),
    ("a Deny for the folder above covers the allow", user(allow("s3:GetObject", ARN + "/reports/2026/*"),
                                                         deny("s3:GetObject", ARN + "/reports/*")), [], {}, NOTHING, {}),
    ("a Deny for another folder is apart", user(allow("s3:GetObject", ARN + "/reports/*"),
                                               deny("s3:GetObject", ARN + "/secret/*")), [], {}, ONLY_READ,
     {"folder": "reports/"}),
    ("a Deny by a pattern that may cover everything", user(READ, deny("s3:GetObject", ARN + "/*.csv")), [], {},
     "unsure no no no no", {"unsure": "pattern"}),
    ("a Deny of everything but one folder narrows the allow",
     user(READ, {"Effect": "Deny", "Action": "s3:GetObject", "NotResource": ARN + "/reports/*"}), [], {}, ONLY_READ,
     {"folder": "reports/"}),
    ("the user's own name in a folder", user(allow("s3:GetObject", f"{ARN}/home/{VARIABLE}/*")), [], {}, ONLY_READ,
     {"folder": "home/hana/"}),
    ("a variable that is not followed", role(allow("s3:GetObject", f"{ARN}/home/{VARIABLE}/*")), [], {},
     "unsure no no no no", {"unsure": "pattern"}),
    # --- conditions
    ("the tool's TLS-only Deny stops nobody who uses TLS", user(READ), TLS, {}, ONLY_READ, {"network": False}),
    ("an allow only with TLS", user(allow("s3:GetObject", OBJ, Condition={"Bool": {"aws:SecureTransport": "true"}})), [],
     {}, ONLY_READ, {}),
    ("the tool's network rule: yes, through that network", user(READ), TLS + [NETWORK], {}, ONLY_READ, {"network": True}),
    ("an allow from an address range", user(allow("s3:GetObject", OBJ, Condition={
        "IpAddress": {"aws:SourceIp": "203.0.113.0/24"}})), [], {}, ONLY_READ, {"network": True}),
    ("a label on the person", user(allow("s3:GetObject", OBJ, Condition=TAGGED)), [], {}, "unsure no no no no",
     {"unsure": "label", "reason": "own_permissions"}),
    ("a label on the files", user(allow("s3:GetObject", OBJ, Condition={
        "StringEquals": {"s3:ExistingObjectTag/project": "ledger"}})), [], {}, "unsure no no no no", {"unsure": "label"}),
    ("a Deny by label over a plain allow", user(READ, deny("s3:GetObject", Condition=TAGGED)), [], {}, "unsure no no no no",
     {"unsure": "label"}),
    ("a Deny by label with no allow at all is still a no", user(deny("s3:GetObject", Condition=TAGGED)), [], {}, NOTHING, {}),
    ("only after a second sign-in step", user(allow("s3:GetObject", OBJ, Condition={
        "Bool": {"aws:MultiFactorAuthPresent": "true"}})), [], {}, "unsure no no no no", {"unsure": "second_step"}),
    ("a Deny without the second step", user(READ, deny("s3:*", Condition={
        "BoolIfExists": {"aws:MultiFactorAuthPresent": "false"}})), [], {}, "unsure no no no no", {"unsure": "second_step"}),
    ("only inside the organization", user(), [named("*", "s3:GetObject", Condition={
        "StringEquals": {"aws:PrincipalOrgID": "o-exampleorgid"}})], {}, "unsure no no no no", {"unsure": "organization"}),
    ("a condition on the time", user(allow("s3:GetObject", OBJ, Condition={
        "DateLessThan": {"aws:CurrentTime": "2030-01-01T00:00:00Z"}})), [], {}, "unsure no no no no", {"unsure": "pattern"}),
    ("a set operator", user(allow("s3:GetObject", OBJ, Condition={
        "ForAnyValue:StringEquals": {"aws:PrincipalArn": [USER]}})), [], {}, "unsure no no no no", {"unsure": "pattern"}),
    ("aws:PrincipalArn that is the user's", user(), [named("*", "s3:GetObject", Condition={
        "StringEquals": {"aws:PrincipalArn": USER}})], {}, ONLY_READ, {}),
    ("aws:PrincipalArn that is somebody else's", user(), [named("*", "s3:GetObject", Condition={
        "StringEquals": {"aws:PrincipalArn": ROLE}})], {}, NOTHING, {}),
    ("aws:PrincipalAccount of this account", user(), [named("*", "s3:GetObject", Condition={
        "StringEquals": {"aws:PrincipalAccount": A}})], {}, ONLY_READ, {}),
    ("aws:PrincipalAccount of another", user(), [named("*", "s3:GetObject", Condition={
        "StringEquals": {"aws:PrincipalAccount": OTHER}})], {}, NOTHING, {}),
    ("a Deny for all but the named role, asked of that role", role(READ), [named("*", "s3:*", [ARN, OBJ], "Deny", Condition={
        "ArnNotLike": {"aws:PrincipalArn": f"arn:aws:iam::{A}:role/et?"}})], {}, ONLY_READ, {}),
    ("a Deny for all but the named role, asked of a user", user(READ), [named("*", "s3:*", [ARN, OBJ], "Deny", Condition={
        "ArnNotLike": {"aws:PrincipalArn": ROLE}})], {}, NOTHING, {}),
    ("a negated operator on a key that is absent is true", user(READ), [named("*", "s3:*", [ARN, OBJ], "Deny", Condition={
        "StringNotEquals": {"s3:DataAccessPointAccount": A}})], {}, NOTHING, {}),
    ("a plain operator on a key that is absent is false", role(), [named("*", "s3:GetObject", Condition={
        "StringEquals": {"aws:username": "etl"}})], {}, NOTHING, {}),
    ("IfExists on a key that is absent is true", role(), [named("*", "s3:GetObject", Condition={
        "StringEqualsIfExists": {"aws:username": "etl"}})], {}, ONLY_READ, {}),
    ("Null true on a key that is absent", role(), [named("*", "s3:GetObject", Condition={
        "Null": {"aws:username": "true"}})], {}, ONLY_READ, {}),
    ("Null true on a key that is there", user(), [named("*", "s3:GetObject", Condition={
        "Null": {"aws:username": "true"}})], {}, NOTHING, {}),
    ("aws:username of the user", user(allow("s3:GetObject", OBJ, Condition={"StringLike": {"aws:username": "han*"}})), [], {},
     ONLY_READ, {}),
    ("two conditions, one false", user(allow("s3:GetObject", OBJ, Condition={
        "StringEquals": {"aws:PrincipalAccount": A, "aws:username": "luis"}})), [], {}, NOTHING, {}),
    ("several values: any one is enough", user(allow("s3:GetObject", OBJ, Condition={
        "StringEquals": {"aws:username": ["luis", "hana"]}})), [], {}, ONLY_READ, {}),
    # --- one session of a role
    ("a role session named, asked of the role at large", role(), [named(f"arn:aws:sts::{A}:assumed-role/etl/hana",
                                                                        "s3:GetObject")], {}, NOTHING, {"session": True}),
    ("a role's every session by aws:userid", role(), [named("*", "s3:GetObject", Condition={
        "StringLike": {"aws:userid": "AROAEXAMPLEETL000000:*"}})], {}, ONLY_READ, {}),
    ("one session by aws:userid, asked of the role at large", role(), [named("*", "s3:GetObject", Condition={
        "StringLike": {"aws:userid": "*:hana"}})], {}, NOTHING, {"session": True}),
    ("an allow for every session but one is the role's", role(), [named("*", "s3:GetObject", Condition={
        "StringNotLike": {"aws:userid": "*:hana"}})], {}, ONLY_READ, {"session": True}),
    ("a Deny for every session but one stops the role", role(READ), [named("*", "s3:*", [ARN, OBJ], "Deny", Condition={
        "StringNotEquals": {"aws:userid": "AROAEXAMPLEETL000000:hana"}})], {}, NOTHING, {"session": True}),
    ("a Deny for one session leaves the role", role(READ), [named("*", "s3:*", [ARN, OBJ], "Deny", Condition={
        "StringEquals": {"aws:userid": "AROAEXAMPLEETL000000:hana"}})], {}, ONLY_READ, {"session": True}),
    ("another role's sessions by aws:userid", role(), [named("*", "s3:GetObject", Condition={
        "StringLike": {"aws:userid": "AROAEXAMPLEOTHER0000:*"}})], {}, NOTHING, {"session": False}),
]


@pytest.mark.parametrize("name,entry,statements,more,want,also", CASES, ids=[c[0] for c in CASES])
def test_one_case_per_rule(name, entry, statements, more, want, also):
    row = row_of(entry, doc(*statements) if statements else None, **more)
    assert short(row) == want
    for key, value in also.items():
        assert row["answers"]["read"][key] == value, key


def test_every_answer_has_the_same_keys_and_a_known_kind():
    for _, entry, statements, more, _, _ in CASES:
        row = row_of(entry, doc(*statements) if statements else None, **more)
        for answer in row["answers"].values():
            assert set(answer) == {"answer", "reason", "policy", "group", "sid", "unsure", "folder", "pattern", "access_point",
                                   "network", "key", "session"}
            assert answer["answer"] in (YES, NO, UNSURE)
            assert (answer["unsure"] in W.UNSURE_KINDS) == (answer["answer"] == UNSURE)
            assert answer["reason"] in (None, "added_here", "own_permissions", "both")
            assert (answer["reason"] is None) == (answer["answer"] == NO)


# ------------------------------------------------------------ one session of a role

def test_a_role_session_named_in_the_bucket_policy_is_not_limited_by_the_boundary():
    people, _, _ = W.identities(account(role(boundary="OnlyEc2"), policies=[NO_BOUNDARY_ALLOW]), A)
    who = people[0]
    b = bucket(doc(named(f"arn:aws:sts::{A}:assumed-role/etl/hana", "s3:GetObject")))
    assert W.answers_for(who, b)["read"]["answer"] == NO                  # the role at large
    who.session = "hana"
    assert W.answers_for(who, b)["read"]["answer"] == YES                 # that session
    who.session = "luis"
    assert W.answers_for(who, b)["read"]["answer"] == NO


# ------------------------------------------------------------ the tool's own grants (grants.py)

def granted(*items, extra=()):
    policy = G.policy(B, list(items))
    policy["Statement"] += list(extra)
    return policy


@pytest.mark.parametrize("mode,level,partial", [("read", "read", ""), ("write", "write", "cant_delete"),
                                                ("read-write", "read-write", "cant_delete"), ("admin", "admin", "")])
def test_a_grant_to_a_role_reads_as_its_own_level(mode, level, partial):
    grant = G.Grant.parse(ROLE, mode)
    row = row_of(role(), granted(grant))
    assert (row["level"], row["partial"], row["reason"], row["unsure"]) == (level, partial, "added_here", False)
    assert (level, partial) == L.of_grant(mode)
    assert row["answers"]["read" if mode != "write" else "add"]["sid"] == grant.sid


def test_a_grant_for_a_folder_says_the_folder():
    row = row_of(role(), granted(G.Grant.parse(ROLE, "read", "reports")))
    assert row["answers"]["read"]["folder"] == "reports/" and row["level"] == "read"


def test_a_group_grant_reaches_its_sign_in_role_only():
    grant = G.Grant.parse(f"group:{A}:1234567890-example:role:AWSReservedSSO_DataTeam_0123456789abcdef", "read-write")
    sso = role(name="AWSReservedSSO_DataTeam_0123456789abcdef", path="/aws-reserved/sso.amazonaws.com/")
    found = W.who_can_open(bucket(granted(grant)), account(sso, role()),
                           {"data-team": "AWSReservedSSO_DataTeam_0123456789abcdef", "gone": "no-such-role"})
    by_name = {r["name"]: r for r in found["identities"]}
    assert short(by_name["AWSReservedSSO_DataTeam_0123456789abcdef"]) == "yes yes yes yes no"
    assert by_name["AWSReservedSSO_DataTeam_0123456789abcdef"]["sign_in"] == "DataTeam"
    assert short(by_name["etl"]) == NOTHING and by_name["etl"]["sign_in"] == ""
    groups = {g["name"]: g for g in found["groups"]}
    assert groups["data-team"]["source"] == "identity_center" and groups["data-team"]["level"] == "read-write"
    assert groups["data-team"]["role_found"] is True and groups["data-team"]["reason"] == "added_here"
    # A group whose sign-in role is not in the account's document: not sure, never a no.
    assert groups["gone"]["role_found"] is False and short(groups["gone"]) == "unsure unsure unsure unsure unsure"
    assert groups["gone"]["level"] is None and groups["gone"]["level_if"] == "admin" and groups["gone"]["unsure"] is True


def test_a_grant_to_a_person_is_for_their_session_not_for_the_sign_in_role():
    grant = G.Grant.parse(f"person:{A}:hana", "read")
    sso = role(name="AWSReservedSSO_DataTeam_0123456789abcdef", path="/aws-reserved/sso.amazonaws.com/")
    b = bucket(granted(grant))
    people, _, _ = W.identities(account(sso), A)
    at_large = W.answers_for(people[0], b)
    assert at_large["read"]["answer"] == NO and at_large["read"]["session"] is True
    people[0].session = "hana"
    assert [W.answers_for(people[0], b)[cap]["answer"] for cap in ("read", "list", "add")] == [YES, YES, NO]


def test_the_levels_are_one_list_shared_with_the_grants():
    assert set(L.ORDER) == set(L.LABELS) <= set(G.MODES)
    assert L.LABELS == {"read": "Read", "write": "Write", "read-write": "Read/write", "admin": "Admin"}   # the mockup's
    assert L.PARTIAL_LABELS == {"cant_delete": "can't delete", "cant_add": "can't add"}
    assert [L.of_grant(m, True) for m in L.ORDER] == [("read", ""), ("write", "cant_delete"), ("read-write", ""), ("admin", "")]


@pytest.mark.parametrize("read,add,delete,settings,level,partial", [
    (0, 0, 0, 0, None, ""), (1, 0, 0, 0, "read", ""), (0, 1, 1, 0, "write", ""), (0, 1, 0, 0, "write", "cant_delete"),
    (1, 1, 1, 0, "read-write", ""), (1, 1, 0, 0, "read-write", "cant_delete"), (1, 1, 1, 1, "admin", ""),
    (0, 0, 0, 1, "admin", ""), (1, 1, 0, 1, "admin", "cant_delete"), (0, 0, 1, 0, "write", "cant_add"),
    (1, 0, 1, 0, "read-write", "cant_add")])
def test_levels_from_the_four_answers(read, add, delete, settings, level, partial):
    assert L.level_of(bool(read), bool(add), bool(delete), bool(settings)) == (level, partial)


def test_a_row_that_is_not_sure_says_what_it_would_be():
    row = row_of(user(READ, allow("s3:PutObject", OBJ, Condition=TAGGED)))
    assert (row["level"], row["level_if"], row["partial_if"], row["unsure"]) == ("read", "read-write", "cant_delete", True)


# ------------------------------------------------------------ access points

POINT = "ledger-reports"
POINT_ARN = point_arn(REGION, A, POINT)


def point(grants=(), folder="reports/", mode="read", vpc="", **more):
    p = Point(POINT, B, folder, mode, vpc, tuple(grants))
    return {"name": POINT, "exists": True, "bucket": B, "network": "VPC" if vpc else "Internet", "vpc": vpc,
            "policy": p.policy(REGION, A), **more}


DELEGATING = granted(extra=[G.delegation_statement(B, A)])


def test_through_an_access_point_of_the_tools_with_a_grant():
    row = row_of(role(), DELEGATING, points=[point([G.Grant.parse(ROLE, "read")])])
    read = row["answers"]["read"]
    assert short(row) == ONLY_READ
    assert (read["access_point"], read["folder"], read["reason"], read["network"]) == (POINT, "reports/", "added_here", False)


def test_a_read_only_point_stops_adding_whatever_its_grant_says():
    row = row_of(role(), DELEGATING, points=[point([G.Grant.parse(ROLE, "read-write")], mode="read")])
    assert short(row) == ONLY_READ
    row = row_of(role(), DELEGATING, points=[point([G.Grant.parse(ROLE, "read-write")], mode="read-write")])
    assert short(row) == "yes no yes no no" and row["partial"] == "cant_delete"


def test_a_point_that_does_not_name_the_role_gives_nothing():
    assert short(row_of(role(), DELEGATING, points=[point()])) == NOTHING


def test_a_points_allow_counts_only_if_the_bucket_allows_too():
    assert short(row_of(role(), granted(), points=[point([G.Grant.parse(ROLE, "read")])])) == NOTHING


def test_a_point_in_a_vpc_says_network():
    row = row_of(role(), DELEGATING, points=[point([G.Grant.parse(ROLE, "read")], vpc="vpc-0a1b2c3d")])
    assert row["answers"]["read"]["answer"] == YES and row["answers"]["read"]["network"] is True


def test_a_point_that_was_not_read_is_not_sure():
    row = row_of(role(), DELEGATING, points=[{"name": POINT, "status": "not read"}])
    assert short(row) == "unsure unsure unsure unsure no"
    assert short(row_of(role(), DELEGATING, points=["?"])) == "unsure unsure unsure unsure no"
    assert short(row_of(role(), DELEGATING, points="?")) == "unsure unsure unsure unsure no"


def test_own_permissions_naming_the_point_are_not_sure():
    # AWS's guide on access points speaks of the point's policy and the bucket's; not of an identity's own allow.
    row = row_of(role(allow("s3:GetObject", POINT_ARN + "/object/*")), DELEGATING, points=[point()])
    assert short(row) == "unsure no no no no"


def test_a_bucket_reached_only_through_points_denies_the_direct_way():
    only_points = named("*", "s3:*", [ARN, OBJ], "Deny", Condition={"StringNotEquals": {"s3:DataAccessPointAccount": A}})
    policy = granted(extra=[G.delegation_statement(B, A), only_points])
    assert short(row_of(role(READ), policy)) == NOTHING
    assert short(row_of(role(READ), policy, points=[point([G.Grant.parse(ROLE, "read")])])) == ONLY_READ


# ------------------------------------------------------------ the bucket's own KMS key

KMS = {"algorithm": "aws:kms", "kms_key": KEY}
HANDS_OVER = {"Sid": "Enable IAM User Permissions", "Effect": "Allow", "Principal": {"AWS": f"arn:aws:iam::{A}:root"},
              "Action": "kms:*", "Resource": "*"}
USE_KEY = allow(["kms:Decrypt", "kms:GenerateDataKey"], KEY)
READ_ADD = allow(["s3:GetObject", "s3:PutObject", "s3:ListBucket"], [ARN, OBJ])


def key(*statements, grants=(), **more):
    return {"arn": KEY, "manager": "CUSTOMER", "policy": doc(*statements), "grants": list(grants), **more}


KEY_CASES = [
    ("S3's own keys need nothing", user(READ_ADD), {"encryption": {"algorithm": "AES256", "kms_key": None}}, "yes yes yes", None),
    ("AWS's own KMS key for S3", user(READ_ADD), {"encryption": {"algorithm": "aws:kms", "kms_key": None}}, "yes yes yes", None),
    ("AWS's own key, named by its alias", user(READ_ADD), {"encryption": {
        "algorithm": "aws:kms", "kms_key": f"arn:aws:kms:{REGION}:{A}:alias/aws/s3"}}, "yes yes yes", None),
    ("own allow for the key, but the key's policy does not hand over to IAM", user(READ_ADD, USE_KEY),
     {"encryption": KMS, "key": key(named(ROLE, "kms:*", "*"))}, "no yes no", "stops"),
    ("the key hands over to IAM and the user's own policy allows", user(READ_ADD, USE_KEY),
     {"encryption": KMS, "key": key(HANDS_OVER)}, "yes yes yes", None),
    ("the key hands over to IAM but the user's own policy does not allow", user(READ_ADD),
     {"encryption": KMS, "key": key(HANDS_OVER)}, "no yes no", "stops"),
    ("the key hands over only Decrypt", user(READ_ADD, USE_KEY),
     {"encryption": KMS, "key": key({**HANDS_OVER, "Action": "kms:Decrypt"})}, "yes yes no", None),
    ("the key's policy names the user", user(READ_ADD), {"encryption": KMS, "key": key(named(USER, "kms:Decrypt", "*"))},
     "yes yes no", None),
    ("a Deny of the user's own on the key still counts", user(READ_ADD, USE_KEY, deny("kms:Decrypt")),
     {"encryption": KMS, "key": key(HANDS_OVER)}, "no yes yes", "stops"),
    ("a KMS grant for the user", user(READ_ADD), {"encryption": KMS, "key": key(HANDS_OVER, grants=[
        {"GranteePrincipal": USER, "Operations": ["Decrypt"]}])}, "yes yes no", None),
    ("a KMS grant for somebody else", user(READ_ADD), {"encryption": KMS, "key": key(HANDS_OVER, grants=[
        {"GranteePrincipal": ROLE, "Operations": ["Decrypt", "GenerateDataKey"]}])}, "no yes no", "stops"),
    ("a KMS grant, but the user's own policy denies", user(READ_ADD, deny("kms:*")), {"encryption": KMS, "key": key(
        HANDS_OVER, grants=[{"GranteePrincipal": USER, "Operations": ["Decrypt"]}])}, "no yes no", "stops"),
    ("the grants were not read", user(READ_ADD), {"encryption": KMS, "key": {"arn": KEY, "policy": doc(HANDS_OVER),
                                                                           "grants": None}}, "unsure yes unsure", "unsure"),
    ("a key of another account", user(READ_ADD, allow("kms:*")), {"encryption": {
        "algorithm": "aws:kms", "kms_key": f"arn:aws:kms:{REGION}:{OTHER}:key/1234abcd-12ab-34cd-56ef-1234567890ab"}},
     "unsure yes unsure", "unsure"),
    ("a key whose rules were not read", user(READ_ADD, USE_KEY), {"encryption": KMS}, "unsure yes unsure", "unsure"),
    ("no allow in S3 at all: the key is not even asked", user(USE_KEY), {"encryption": KMS, "key": key(HANDS_OVER)},
     "no no no", None),
]


@pytest.mark.parametrize("name,entry,more,want,key_says", KEY_CASES, ids=[c[0] for c in KEY_CASES])
def test_the_key_must_allow_too(name, entry, more, want, key_says):
    row = row_of(entry, None, **more)
    assert " ".join(row["answers"][cap]["answer"] for cap in ("read", "list", "add")) == want
    assert row["answers"]["read"]["key"] == key_says
    if key_says == "unsure":
        assert row["answers"]["read"]["unsure"] == "other_key"


@pytest.mark.parametrize("grant", [{"Operations": ["Decrypt", "GenerateDataKey"]},
                                   {"GranteePrincipal": USER, "Operations": [7]}, {"GranteePrincipal": USER}, "?"])
def test_a_kms_grant_that_cannot_be_read_is_not_sure(grant):
    row = row_of(user(READ_ADD), None, encryption=KMS, key=key(HANDS_OVER, grants=[grant]))
    assert short(row) == "unsure yes unsure no no"
    assert (row["answers"]["read"]["key"], row["answers"]["read"]["unsure"]) == ("unsure", "pattern")


def test_the_tools_key_grant_for_a_role_counts_with_a_bucket_key():
    grant = G.Grant.parse(ROLE, "read")
    with_key = {"encryption": KMS, "key": key(HANDS_OVER, grants=[G.key_spec(B, grant)])}
    assert short(row_of(role(), granted(grant), bucket_key=True, **with_key)) == ONLY_READ
    # Without an S3 Bucket Key the context is each file's own ARN, which this grant's limit does not cover for sure.
    assert short(row_of(role(), granted(grant), **with_key)) == "unsure no no no no"


def test_the_tools_key_statement_for_a_person_counts_for_their_session():
    grant = G.Grant.parse(f"person:{A}:hana", "read-write")
    sso = role(name="AWSReservedSSO_DataTeam_0123456789abcdef", path="/aws-reserved/sso.amazonaws.com/")
    b = bucket(granted(grant), encryption=KMS, key=key(HANDS_OVER, G.key_statement(B, REGION, grant)))
    people, _, _ = W.identities(account(sso), A)
    people[0].session = "hana"
    found = W.answers_for(people[0], b)
    assert [found[cap]["answer"] for cap in ("read", "list", "add", "delete")] == [YES, YES, YES, YES]
    people[0].session = "luis"
    assert W.answers_for(people[0], b)["read"]["answer"] == NO


# ------------------------------------------------------------ groups, roles' users, the document

def test_an_iam_group_shows_what_the_group_gives():
    found = W.who_can_open(bucket(), account(
        user(name="priya", groups=["platform"]), user(READ, name="tom", groups=["platform", "empty-handed"]),
        user(deny("s3:*"), name="mei", groups=["platform"]),
        groups=[group("platform", allow(["s3:GetObject", "s3:PutObject", "s3:DeleteObject"], OBJ)), group("empty-handed"),
                group("nobody-yet", attached=["S3ReadEverything"])],
        policies=[managed("S3ReadEverything", allow("s3:Get*"))]))
    groups = {g["name"]: g for g in found["groups"]}
    assert groups["platform"]["people"] == ["mei", "priya", "tom"] and groups["platform"]["level"] == "read-write"
    assert groups["platform"]["reason"] == "own_permissions" and groups["platform"]["answers"]["read"]["group"] == "platform"
    assert groups["empty-handed"]["people"] == ["tom"] and groups["empty-handed"]["level"] is None     # tom's own allow is not the group's
    assert groups["nobody-yet"]["people"] == [] and groups["nobody-yet"]["level"] == "read"
    people = {r["name"]: r for r in found["identities"]}
    assert people["priya"]["level"] == "read-write" and people["priya"]["groups"] == ["platform"]
    assert people["mei"]["level"] is None                    # her own Deny wins
    assert found["complete"] is True and found["version"] == 1 and found["bucket"] == B


def test_a_group_nobody_is_in_is_not_sure_where_the_person_matters():
    found = W.who_can_open(bucket(), account(groups=[group("later", allow("s3:GetObject", f"{ARN}/home/{VARIABLE}/*"))]))
    assert found["groups"][0]["answers"]["read"]["answer"] == UNSURE


def test_who_uses_a_role():
    trust = doc({"Effect": "Allow", "Action": "sts:AssumeRole", "Principal": {
        "Service": ["lambda.amazonaws.com", "glue.amazonaws.com"], "AWS": [A, f"arn:aws:iam::{A}:user/hana",
                                                                             f"arn:aws:iam::{OTHER}:role/partner", "*"],
        "Federated": [f"arn:aws:iam::{A}:saml-provider/AWSSSO_0123456789abcdef_DO_NOT_DELETE",
                      f"arn:aws:iam::{A}:oidc-provider/token.actions.example.com"]}},
        {"Effect": "Deny", "Action": "sts:AssumeRole", "Principal": {"AWS": OTHER}})
    assert W.who_uses(trust) == [
        {"kind": "service", "name": "lambda.amazonaws.com"}, {"kind": "service", "name": "glue.amazonaws.com"},
        {"kind": "account", "name": A}, {"kind": "user", "name": f"arn:aws:iam::{A}:user/hana"},
        {"kind": "role", "name": f"arn:aws:iam::{OTHER}:role/partner"}, {"kind": "anyone", "name": ""},
        {"kind": "sign_in", "name": f"arn:aws:iam::{A}:saml-provider/AWSSSO_0123456789abcdef_DO_NOT_DELETE"},
        {"kind": "federated", "name": f"arn:aws:iam::{A}:oidc-provider/token.actions.example.com"}]
    assert W.who_uses(None) == W.who_uses("?") == [{"kind": "unknown", "name": ""}]
    assert row_of(role())["used_by"] == [{"kind": "service", "name": "glue.amazonaws.com"}]


def test_documents_as_iam_hands_them_over_url_encoded():
    entry = user(READ)
    entry["UserPolicyList"][0]["PolicyDocument"] = quote(json.dumps(doc(READ)))
    assert short(row_of(entry)) == ONLY_READ
    entry["UserPolicyList"][0]["PolicyDocument"] = json.dumps(doc(READ))
    assert short(row_of(entry)) == ONLY_READ


def test_identities_of_another_account_are_left_out_and_a_broken_entry_is_said():
    other = user(READ, name="visitor")
    other["Arn"] = f"arn:aws:iam::{OTHER}:user/visitor"
    found = W.who_can_open(bucket(), account(other, user(READ)))
    assert [r["name"] for r in found["identities"]] == ["hana"] and found["complete"] is True
    broken = account(user(READ))
    broken["RoleDetailList"] = [{"RoleName": "half"}, "?"]
    assert W.who_can_open(bucket(), broken)["complete"] is False
    assert W.who_can_open(bucket(), None) == {"version": 1, "bucket": B, "complete": False, "identities": [], "groups": []}


def test_an_access_grants_instance_turns_a_no_into_not_sure():
    row = row_of(user(), access_grants=True)
    assert short(row) == "unsure unsure unsure unsure no"
    assert short(row_of(user(deny("s3:*")), access_grants=True)) == "unsure unsure unsure unsure no"


PUBLIC = {"who": "anyone", "can": ["list", "write"], "public": True}
STRANGER = {"who": "another AWS account", "can": ["list"], "public": False}
NOT_IGNORED, IGNORED = {"IgnorePublicAcls": False}, {"IgnorePublicAcls": True}
MAYBE_BY_ACL = "no unsure unsure unsure no"     # a bucket's ACL gives listing and writing, never reading


@pytest.mark.parametrize("name,ownership,block,acl,want", [
    ("ACLs off", "BucketOwnerEnforced", None, None, NOTHING),
    ("ACLs on, open to everyone", "ObjectWriter", None, {"grants": [PUBLIC], "error": None}, MAYBE_BY_ACL),
    ("never set is on", None, NOT_IGNORED, {"grants": [PUBLIC], "error": None}, MAYBE_BY_ACL),
    ("open, but public ACLs are ignored", None, IGNORED, {"grants": [PUBLIC], "error": None}, NOTHING),
    ("on, for another account only", "ObjectWriter", None, {"grants": [STRANGER], "error": None}, NOTHING),
    ("on, and it gives nobody anything", "ObjectWriter", None, {"grants": [], "error": None}, NOTHING),
    ("on, and it could not be read", "ObjectWriter", None, {"grants": [], "error": "refused"}, MAYBE_BY_ACL),
    ("on, and it was not asked for", "ObjectWriter", None, None, MAYBE_BY_ACL),
    ("on, in a shape not known", "ObjectWriter", None, {"grants": [{"who": "?"}]}, MAYBE_BY_ACL),
], ids=lambda v: v if isinstance(v, str) and " " in v else "")
def test_an_open_acl_of_the_bucket_turns_a_no_into_not_sure(name, ownership, block, acl, want):
    b = W.bucket_of(B, A, {"policy": None, "encryption": None, "object_ownership": ownership, "public_access_block": block},
                    region=REGION, acl=acl)
    assert short(W.who_can_open(b, account(user()))["identities"][0]) == want


# ------------------------------------------------------------ the safety rule: never a no on a guess

ODD = [None, 7, True, "?", [], {}, [None], [7], {"x": 1}, [{"x": 1}], [[]], "$" + "{", 3.5]


def no_no(entry, policy=None, **more):
    row = row_of(entry, policy, **more)
    assert NO not in short(row).split(), (short(row), entry, policy)
    return row


@pytest.mark.parametrize("odd", ODD, ids=[repr(o) for o in ODD])
def test_unknown_shapes_never_give_a_no(odd):
    """Each odd value stands where a policy, a statement or one of its parts should be, with every other part
    matching. Whatever comes out, it is never "no"."""
    everything = {"Effect": "Allow", "Action": "*", "Resource": "*"}
    entry = user()
    entry["UserPolicyList"] = [{"PolicyName": "odd", "PolicyDocument": odd}]
    no_no(entry)                                                             # the document itself
    no_no(user(), odd if odd is not None else "?")                           # the bucket's policy (None: it has none)
    if odd != []:
        entry["UserPolicyList"] = [{"PolicyName": "odd", "PolicyDocument": {"Statement": odd}}]
        no_no(entry)                                                         # its statements ([]: it has none)
    plain = isinstance(odd, (str, int, float)) or (isinstance(odd, list) and odd and all(isinstance(o, (str, int, float)) for o in odd))
    for part in ("Effect", "Action", "Resource", "Condition"):
        if part == "Condition" and odd == {}:
            continue                                                         # an empty condition asks nothing
        if part in ("Action", "Resource") and isinstance(odd, str):
            continue                                                         # a name that is read, and is another one
        entry["UserPolicyList"] = [{"PolicyName": "odd", "PolicyDocument": {"Statement": [{**everything, part: odd}]}}]
        no_no(entry)
        no_no(user(), doc({**everything, "Principal": "*", part: odd}))
    for principal in ("Principal", "NotPrincipal"):
        no_no(user(), doc({**everything, principal: odd}))
        no_no(user(), doc({**everything, principal: {"AWS": odd}}))
        no_no(user(), doc({**everything, principal: {"CanonicalUser": "0123abcd"}}))
    for where in ({"StringEquals": odd}, {"StringEquals": {"aws:PrincipalArn": odd}},
                  {odd if isinstance(odd, str) else "Odd": {"aws:PrincipalArn": USER}}, {"StringEquals": {"aws:odd": "x"}},
                  {"NumericLessThan": {"aws:PrincipalArn": odd}}):
        if where == {"StringEquals": {}} or (plain and VARIABLE[:2] not in str(odd) and where == {"StringEquals": {"aws:PrincipalArn": odd}}):
            continue                                                         # no key: nothing asked; a plain value: read, and not this user
        entry["UserPolicyList"] = [{"PolicyName": "odd", "PolicyDocument": {"Statement": [{**everything, "Condition": where}]}}]
        no_no(entry)
    # One more key than a statement has, both forms of a part at once, a broken list, an unknown attached policy,
    # group or boundary.
    entry["UserPolicyList"] = [{"PolicyName": "odd", "PolicyDocument": {"Statement": [{**everything, "Odd": odd}]}}]
    no_no(entry)
    entry["UserPolicyList"] = [{"PolicyName": "odd", "PolicyDocument": {"Statement": [{**everything, "NotAction": odd}]}}]
    no_no(entry)
    entry["UserPolicyList"] = odd if odd not in (None, []) else "?"
    no_no(entry)
    entry = user()
    entry["AttachedManagedPolicies"] = [odd]
    no_no(entry)
    entry = user()
    entry["GroupList"] = [odd]
    no_no(entry)
    entry = user(allow("*"))
    entry["PermissionsBoundary"] = odd if odd is not None else "?"
    no_no(entry)
    # A Deny that cannot be read, over a plain allow.
    no_no(user(allow("*"), {"Effect": "Deny", "Action": "*", "Resource": "*", "Condition": {"Odd": {"aws:x": odd}}}))
    no_no(user(allow("*"), {"Effect": "Deny", "Action": odd, "Resource": "*"}))
    # The key's policy, its grants, the key itself, the encryption setting, the points.
    with_key = user(READ_ADD, USE_KEY)
    for k in (odd, {"arn": KEY, "policy": odd if odd is not None else "?", "grants": []},
              {"arn": KEY, "policy": doc(HANDS_OVER, odd), "grants": odd}, {"arn": odd, "policy": doc(HANDS_OVER)}):
        assert row_of(with_key, None, encryption=KMS, key=k)["answers"]["read"]["answer"] != NO, k
    if odd is not None:
        if not isinstance(odd, dict):
            assert row_of(user(READ), None, encryption=odd)["answers"]["read"]["answer"] == UNSURE
        row = row_of(with_key, None, encryption={"algorithm": odd, "kms_key": odd}, key=key(HANDS_OVER))
        assert row["answers"]["read"]["answer"] != NO
    no_no(role(allow("s3:*")), DELEGATING, points=[odd])
    row = row_of(role(), DELEGATING, points=[{"name": POINT, "policy": odd if odd is not None else "?"}])
    assert row["answers"]["read"]["answer"] != NO


def test_a_real_no_is_still_a_no_beside_things_that_cannot_be_read():
    # An unreadable statement for somebody else, or about another bucket, is nobody's business here.
    assert short(row_of(user(), doc(named(ROLE, "s3:GetObject", Condition="?")))) == NOTHING
    assert short(row_of(user({"Effect": "Allow", "Action": "s3:*", "Resource": "arn:aws:s3:::other/*", "Condition": "?"}))) \
        == NOTHING
    # A Deny read whole wins over whatever cannot be read.
    entry = user(deny("s3:*"))
    entry["UserPolicyList"].append({"PolicyName": "odd", "PolicyDocument": "?"})
    assert short(row_of(entry)) == NOTHING


# ------------------------------------------------------------ a large account

def large_account(roles=220):
    policies = [managed("AdministratorAccess", allow("*")), managed("ReadOnlyAccess", allow(["s3:Get*", "s3:List*", "ec2:Describe*"])),
                managed("S3Boundary", allow("s3:*")), managed("LedgerBuckets", allow(
                    ["s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:ListBucket"],
                    ["arn:aws:s3:::ledger-*", "arn:aws:s3:::ledger-*/*"]))]
    entries = []
    for i in range(roles):
        own = [allow(["logs:CreateLogStream", "logs:PutLogEvents"], f"arn:aws:logs:*:{A}:log-group:/jobs/job-{i}:*"),
               allow(["s3:GetObject", "s3:PutObject"], [f"arn:aws:s3:::job-{i}-scratch/*", f"arn:aws:s3:::job-{i}-out/*"]),
               allow("sqs:*", f"arn:aws:sqs:*:{A}:job-{i}-*", Condition={"Bool": {"aws:SecureTransport": "true"}}),
               deny("s3:DeleteBucket")]
        attached = ["AdministratorAccess"] if i % 40 == 0 else ["ReadOnlyAccess"] if i % 10 == 1 else \
            ["LedgerBuckets"] if i % 10 == 2 else []
        entries.append(role(*own, name=f"job-{i}", attached=attached, boundary="S3Boundary" if i % 7 == 0 else None))
    for i in range(30):
        entries.append(user(name=f"person-{i}", groups=["everyone"] + (["admins"] if i < 3 else [])))
    groups = [group("everyone", allow("iam:ChangePassword")), group("admins", attached=["AdministratorAccess"])]
    return account(*entries, groups=groups, policies=policies)


def test_a_large_account_is_quick_and_counts_come_out_right():
    permissions = large_account()
    grant = G.Grant.parse(f"arn:aws:iam::{A}:role/job-5", "read", "exports")
    b = bucket(granted(grant, extra=[NETWORK]), points=[point([G.Grant.parse(f"arn:aws:iam::{A}:role/job-6", "read")])])
    started = time.perf_counter()
    found = W.who_can_open(b, permissions)
    took = time.perf_counter() - started
    assert len(found["identities"]) == 250 and found["complete"] is True
    levels = [r["level"] for r in found["identities"]]
    # Roles: 6 admins (every 40th), 22 read-only, 22 with the ledger buckets, job-5 by its grant; job-6 through the
    # point would need the bucket to hand over to its points, which this one does not. People: 3 admins.
    # (Admin here leaves out DeleteBucket by each role's own Deny; one settings action is enough for Admin.)
    assert levels.count("admin") == 6 + 3
    assert levels.count("read") == 22 + 1
    assert levels.count("read-write") == 22
    assert levels.count(None) == 250 - 9 - 23 - 22
    assert not any(r["unsure"] for r in found["identities"])
    by_name = {r["name"]: r for r in found["identities"]}
    assert by_name["job-5"]["answers"]["read"]["folder"] == "exports/" and by_name["job-5"]["answers"]["read"]["network"] is True
    assert by_name["job-0"]["answers"]["settings"]["answer"] == YES       # an admin, inside its boundary
    assert {g["name"]: g["level"] for g in found["groups"]} == {"admins": "admin", "everyone": None}
    assert took < 10, f"{took:.1f} s for 250 identities"                  # milliseconds each; ten seconds is a stuck loop


def test_twenty_stars_cost_nothing():
    stars = "arn:aws:s3:::" + "*a" * 40 + "*"
    started = time.perf_counter()
    row_of(user(allow("s3:GetObject", stars), deny("s3:PutObject", stars)))
    assert time.perf_counter() - started < 2


# ------------------------------------------------------------ a high-speed bucket (S3 Express One Zone)

FAST = "cache--use1-az4--x-s3"
FAST_ARN = f"arn:aws:s3express:{REGION}:{A}:bucket/{FAST}"


@pytest.mark.parametrize("statements, policy, want", [
    ([allow("s3:*")], None, "no no no no no"),                          # the other buckets' actions give nothing here
    ([allow("s3express:*", FAST_ARN)], None, "yes yes yes yes yes"),
    ([allow("s3express:CreateSession", FAST_ARN)], None, "yes yes yes yes no"),
    ([allow("s3express:CreateSession", FAST_ARN.replace(A, OTHER))], None, "no no no no no"),
    ([allow("s3express:CreateSession", Condition={"StringEquals": {"s3express:SessionMode": "ReadOnly"}})], None, "yes yes no no no"),
    ([allow("s3express:CreateSession"), deny("s3express:CreateSession", Condition={"StringEquals": {"s3express:SessionMode": "ReadWrite"}})],
     None, "yes yes no no no"),
    ([], doc(named(USER, "s3express:CreateSession", FAST_ARN)), "yes yes yes yes no"),
])
def test_a_high_speed_bucket_is_opened_by_a_session(statements, policy, want):
    found = {"policy": policy, "encryption": {"algorithm": "AES256", "kms_key": None}, "object_ownership": "BucketOwnerEnforced"}
    row = W.who_can_open(W.bucket_of(FAST, A, found, region=REGION), account(user(*statements)))["identities"][0]
    assert short(row) == want
