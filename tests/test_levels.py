"""Access levels as on a file system: Read, Write, Read/write and Admin
(as on Linux, as far as it fits S3: who may Read/write a folder may also delete files in it).

What is held here:
- what each level allows for every kind of grantee (a role, a single user, a person, a group), action by action;
- a delete is s3:DeleteObject alone: no level, Admin included, ever holds s3:DeleteObjectVersion, and Admin is
  exactly what it was;
- the three lines under the choice are true for every kind, judged by a stand-in for S3's own policy rules
  (tests/policy_standin.py), and fit one line;
- a list given to a role or single user is limited to the grant's folder, and no level shows a file name outside it;
- grants made before this keep exactly the statements they had, in every shape the code ever wrote, are shown
  ("..., can't delete"), removed exactly, and are no fault to the nightly check; none gains a right when the policy is
  written again;
- the tool's own narrower write rights (log, report and replication targets) still hold no delete.

Offline: pure functions and sample mode (the made-up account) only.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest
from policy_standin import NO_PREFIX, Who, allowed, can_list, through_point

from kept_people import who as who_is
from tidewater_s3 import access_points as AP
from tidewater_s3 import grants as GR
from tidewater_s3.grants import Grant, fresh_mode, level_name

ACCOUNT = "111122223333"
BUCKET = "example-data"
ARN = f"arn:aws:s3:::{BUCKET}"
ROLE = f"arn:aws:iam::{ACCOUNT}:role/reports-app"
USER = f"arn:aws:iam::{ACCOUNT}:user/uploader"
PERSON = f"person:{ACCOUNT}:ana.ruiz"
GROUP_ROLE = "AWSReservedSSO_DataEngineer_1a2b3c4d5e6f7a8b"
GROUP = f"group:{ACCOUNT}:g-1:role:{GROUP_ROLE}"
OLD_GROUP = f"group:{ACCOUNT}:g-1:DataEngineer"
SSO = f"arn:aws:iam::{ACCOUNT}:role/aws-reserved/sso.amazonaws.com/"
# Each kind of grantee: the principal a grant names, and the caller S3 sees when they ask.
KINDS = {
    "role": (ROLE, Who(ROLE, "AROAEXAMPLEROLE:session")),
    "single user": (USER, Who(USER, "AIDAEXAMPLEUSER")),
    "person": (PERSON, Who(SSO + "AWSReservedSSO_PowerUser_0123456789abcdef", "AROAEXAMPLESSO:ana.ruiz")),
    "group": (GROUP, Who(SSO + "eu-west-1/" + GROUP_ROLE, "AROAEXAMPLEGRP:hana.sato")),
}
# Somebody else in the same account: another role, another person on the same kind of sign-in role.
STRANGERS = (Who(f"arn:aws:iam::{ACCOUNT}:role/other-app", "AROAOTHER:session"),
             Who(SSO + "AWSReservedSSO_PowerUser_0123456789abcdef", "AROAEXAMPLESSO:someone.else"),
             Who(f"arn:aws:iam::444455556666:role/reports-app", "AROAFOREIGN:session"))
GET, PUT, DELETE, ABORT = "s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:AbortMultipartUpload"
LIST, WHERE = "s3:ListBucket", "s3:GetBucketLocation"
VERSION_ACTIONS = ("s3:DeleteObjectVersion", "s3:GetObjectVersion", "s3:ListBucketVersions", "s3:DeleteObjectVersionTagging",
                   "s3:BypassGovernanceRetention", "s3:PutObjectRetention", "s3:PutObjectLegalHold")
POLICY_ACTIONS = ("s3:PutBucketPolicy", "s3:DeleteBucketPolicy", "s3:PutBucketPublicAccessBlock", "s3:PutBucketAcl",
                  "s3:PutObjectAcl", "s3:PutBucketTagging", "s3:PutBucketVersioning", "s3:PutEncryptionConfiguration",
                  "s3:PutBucketObjectLockConfiguration", "s3:DeleteBucket", "s3:PutBucketOwnershipControls")
LEVELS = ("read", "write", "read-write", "admin")


def made_now(kind: str, level: str, folder: str = "") -> Grant:
    principal = KINDS[kind][0]
    return Grant.parse(principal, fresh_mode(principal, level), folder)


def doc(*items: Grant) -> dict:
    return GR.policy(BUCKET, list(items))


def acts(statement: dict) -> list[str]:
    return [statement["Action"]] if isinstance(statement["Action"], str) else list(statement["Action"])


# ------------------------------------------------------------ the saved words and the names

def test_a_grant_made_now_has_todays_word_for_its_level():
    for principal in (ROLE, USER, f"arn:aws:iam::{ACCOUNT}:root", ACCOUNT):
        assert [fresh_mode(principal, x) for x in ("read", "write", "read-write")] == ["r", "w", "rw"]
    # A person's or group's Read and Read/write did not change, so their word did not; Write did (it deletes now).
    for principal in (PERSON, GROUP, OLD_GROUP, "user:ana.ruiz"):
        assert [fresh_mode(principal, x) for x in ("read", "write", "read-write")] == ["read", "w", "read-write"]
    for principal in (ROLE, PERSON):
        assert fresh_mode(principal, "admin") == "admin" and fresh_mode(principal, "replicate") == "replicate"
        assert [fresh_mode(principal, x) for x in ("r", "w", "rw", "", "nonsense")] == ["r", "w", "rw", "", "nonsense"]


def test_the_names_are_read_write_read_write_and_admin_everywhere():
    assert GR.LEVEL_NAMES == {"read": "Read", "write": "Write", "read-write": "Read/write", "admin": "Admin",
                              "replicate": "Replicate"}
    assert set(GR.LEVELS) == set(GR.MODES) and set(GR.LEVEL_OF) == set(GR.MODES)
    for kind in KINDS:
        assert [made_now(kind, x).level for x in LEVELS] == ["Read", "Write", "Read/write", "Admin"]
    assert "Read+write" not in json.dumps([GR.LEVELS, GR.PERSON_LEVEL_TEXT, GR.ROLE_LEVEL_TEXT])


@pytest.mark.parametrize("principal,word,shown", [
    (ROLE, "read", "Read, can't list"), (ROLE, "write", "Write, can't delete"), (ROLE, "read-write", "Read/write, can't delete"),
    (USER, "read", "Read, can't list"), (f"arn:aws:iam::{ACCOUNT}:root", "read", "Read, can't list"), (GROUP, "read", "Read"),
    (OLD_GROUP, "read", "Read"), (USER, "r", "Read"),
    (USER, "write", "Write, can't delete"), (USER, "read-write", "Read/write, can't delete"),
    (PERSON, "read", "Read"), (PERSON, "write", "Write, can't delete"), (PERSON, "read-write", "Read/write"),
    (GROUP, "write", "Write, can't delete"), (GROUP, "read-write", "Read/write"),
    (OLD_GROUP, "write", "Write, can't delete"), (OLD_GROUP, "read-write", "Read/write"),
    (ROLE, "r", "Read"), (ROLE, "w", "Write"), (ROLE, "rw", "Read/write"), (PERSON, "w", "Write"),
    (ROLE, "admin", "Admin"), (PERSON, "admin", "Admin"), (ROLE, "replicate", "Replicate")])
def test_an_older_grant_that_cannot_delete_or_list_says_so_after_its_name(principal, word, shown):
    g = Grant.parse(principal, word)
    assert g.level == shown == level_name(word, principal)
    # The words are true: "can't delete" exactly when the grant holds no delete and its level's line says delete.
    deletes = DELETE in acts(g.statements(BUCKET)[0])
    assert shown.endswith("can't delete") == (not deletes and GR.LEVEL_OF[word] in ("write", "read-write"))
    # And "can't list" exactly when a Read shows no file names (its statements hold no list).
    lists = any("s3:ListBucket" in acts(s) for s in g.statements(BUCKET))
    assert shown.endswith("can't list") == (not lists and GR.LEVEL_OF[word] == "read")


def test_a_person_or_group_has_no_second_word_for_read_and_read_write():
    for principal in (PERSON, GROUP):
        for word in ("r", "rw", "replicate"):
            with pytest.raises(GR.PlanRefused):
                Grant.parse(principal, word)


# ------------------------------------------------------------ what each level allows, action by action

WITH_LIST = [LIST, WHERE]
TODAY = {   # (kind, level) -> (on objects, on the bucket itself)
    ("role", "read"): ([GET], WITH_LIST), ("single user", "read"): ([GET], WITH_LIST),
    ("person", "read"): ([GET], WITH_LIST), ("group", "read"): ([GET], WITH_LIST),
    ("role", "write"): ([PUT, DELETE, ABORT], None), ("single user", "write"): ([PUT, DELETE, ABORT], None),
    # People and groups keep seeing the file names with Write, as they always have.
    ("person", "write"): ([PUT, DELETE, ABORT], WITH_LIST), ("group", "write"): ([PUT, DELETE, ABORT], WITH_LIST),
    ("role", "read-write"): ([GET, PUT, DELETE, ABORT], WITH_LIST),
    ("single user", "read-write"): ([GET, PUT, DELETE, ABORT], WITH_LIST),
    ("person", "read-write"): ([GET, PUT, DELETE, ABORT], WITH_LIST),
    ("group", "read-write"): ([GET, PUT, DELETE, ABORT], WITH_LIST),
}


@pytest.mark.parametrize("kind,level", sorted(TODAY))
def test_what_a_level_given_today_allows(kind, level):
    objects, bucket = TODAY[kind, level]
    st = made_now(kind, level).statements(BUCKET)
    assert acts(st[0]) == objects and st[0]["Resource"] == ARN + "/*" and st[0]["Effect"] == "Allow"
    if bucket is None:
        assert len(st) == 1
    else:
        assert len(st) == 2 and st[1]["Action"] == bucket and st[1]["Resource"] == ARN
    # In a folder: the objects by their names, the list by its prefix, and no bucket-wide read of the region.
    st = made_now(kind, level, "landing").statements(BUCKET)
    assert st[0]["Resource"] == ARN + "/landing/*" and acts(st[0]) == objects
    if bucket is not None:
        assert st[1]["Action"] == [LIST]
        assert st[1]["Condition"]["StringLike"]["s3:prefix"] == ["landing/", "landing/*"]


def test_read_write_is_the_same_for_every_kind_of_grantee():
    """List, open, add, replace and delete: the same statements whoever it is for, but for who is named."""
    def rights(kind):
        return [(acts(s), s["Resource"]) for s in made_now(kind, "read-write", "in").statements(BUCKET)]
    assert rights("role") == rights("single user") == rights("person") == rights("group")
    assert rights("role") == [([GET, PUT, DELETE, ABORT], ARN + "/in/*"), ([LIST], ARN)]

    def read(kind):
        return [(acts(s), s["Resource"]) for s in made_now(kind, "read").statements(BUCKET)]
    assert read("role") == read("single user") == read("person") == read("group")


# Admin, word for word as it was before this change (grants.py at 12ad359): objects, then the bucket itself.
ADMIN_OBJECTS = ["s3:GetObject", "s3:GetObjectVersion", "s3:GetObjectTagging", "s3:PutObject", "s3:PutObjectTagging",
                 "s3:DeleteObject", "s3:AbortMultipartUpload"]
ADMIN_ON_BUCKET = ["s3:ListBucket", "s3:GetBucketLocation", "s3:ListBucketVersions", "s3:ListBucketMultipartUploads",
                   "s3:GetBucketTagging", "s3:GetBucketPolicy", "s3:GetBucketVersioning",
                   "s3:GetEncryptionConfiguration", "s3:GetLifecycleConfiguration", "s3:GetBucketCORS",
                   "s3:GetBucketNotification", "s3:GetBucketLogging", "s3:GetReplicationConfiguration",
                   "s3:GetBucketObjectLockConfiguration", "s3:GetBucketPublicAccessBlock",
                   "s3:GetBucketOwnershipControls", "s3:GetInventoryConfiguration",
                   "s3:GetIntelligentTieringConfiguration", "s3:GetMetricsConfiguration",
                   "s3:PutLifecycleConfiguration", "s3:PutBucketCORS", "s3:PutBucketNotification",
                   "s3:PutInventoryConfiguration", "s3:PutIntelligentTieringConfiguration",
                   "s3:PutMetricsConfiguration"]


@pytest.mark.parametrize("kind", sorted(KINDS))
def test_admin_is_exactly_what_it_was(kind):
    st = made_now(kind, "admin").statements(BUCKET)
    assert len(st) == 2
    assert st[0]["Action"] == ADMIN_OBJECTS and st[0]["Resource"] == ARN + "/*"
    assert st[1]["Action"] == ADMIN_ON_BUCKET and st[1]["Resource"] == ARN
    assert made_now(kind, "admin").mode == "admin"


def every_grant():
    for principal in (ROLE, USER, PERSON, GROUP, OLD_GROUP, f"arn:aws:iam::{ACCOUNT}:root"):
        for word in GR.MODES:
            for folder in ("", "landing"):
                try:
                    yield Grant.parse(principal, word, folder)
                except GR.PlanRefused:
                    pass    # not a grant there is (Admin in a folder, a person's replicate)


def test_no_level_ever_holds_a_right_on_versions_the_policy_or_public_access():
    """s3:DeleteObjectVersion is in no level at all, Admin included; below Admin nothing about versions; and never
    the bucket's policy, tags, encryption, versioning, lock, ACLs, public access block or the bucket itself."""
    seen = 0
    for g in every_grant():
        seen += 1
        held = {a for s in g.statements(BUCKET) for a in acts(s)}
        assert "s3:DeleteObjectVersion" not in held and not held & set(GR.NEVER), g
        assert not any("*" in a for a in held), g
        assert not held & set(POLICY_ACTIONS), g
        if g.mode not in ("admin",):
            assert not held & set(VERSION_ACTIONS), g
            assert held <= {GET, PUT, DELETE, ABORT, LIST, WHERE} or g.mode == "replicate", g
        point = AP.Point("example-point", BUCKET, g.folder, "read-write", "", (g,)).policy("us-east-1", ACCOUNT)
        allows = {a for s in point["Statement"] if s["Effect"] == "Allow" for a in acts(s)}
        assert "s3:DeleteObjectVersion" not in allows and not allows & set(GR.NEVER), g
    assert seen > 60
    assert "s3:DeleteObjectVersion" in GR.NEVER and "s3:DeleteObjectVersion" not in GR.DELEGATED_ACTIONS


# ------------------------------------------------------------ the lines under the choice are true, for every kind

def can(policy, who, action, key="reports/2026/q4.csv"):
    return allowed(policy, who, action, f"{ARN}/{key}")


def test_the_lines_under_the_choice_are_the_ones_agreed_and_fit_one_line():
    assert GR.LEVEL_LINES == {"read": "Open and download files.",
                              "write": "Add, change and delete files, not open them.",
                              "read-write": "Open, add, change and delete files.",
                              "admin": "Read/write, plus change bucket settings."}
    # About 50 letters fit under a half-width field before the console cuts the line with "more".
    assert max(map(len, GR.LEVEL_LINES.values())) <= 50


@pytest.mark.parametrize("kind", sorted(KINDS))
def test_read_opens_and_downloads_files_and_nothing_else(kind):
    """"Open and download files." True for every kind; they can also see the names (the level's r)."""
    who, policy = KINDS[kind][1], doc(made_now(kind, "read"))
    assert can(policy, who, GET) and can_list(policy, who, ARN, "") and can_list(policy, who, ARN, "reports/")
    for action in (PUT, DELETE, ABORT, "s3:PutObjectTagging", *VERSION_ACTIONS, *POLICY_ACTIONS):
        assert not can(policy, who, action) and not allowed(policy, who, action, ARN), action


@pytest.mark.parametrize("kind", sorted(KINDS))
def test_write_adds_changes_and_deletes_files_but_does_not_open_them(kind):
    """"Add, change and delete files, not open them." True for every kind. A change is a new upload under the same
    name (s3:PutObject); a delete leaves the old version (s3:DeleteObject, never a version)."""
    who, policy = KINDS[kind][1], doc(made_now(kind, "write"))
    assert can(policy, who, PUT) and can(policy, who, DELETE) and can(policy, who, ABORT)
    assert not can(policy, who, GET)
    # A role or single user sees no file names with Write; a person or group still does, as before.
    assert can_list(policy, who, ARN, "") == (kind in ("person", "group"))
    for action in ("s3:PutObjectTagging", *VERSION_ACTIONS, *POLICY_ACTIONS):
        assert not can(policy, who, action) and not allowed(policy, who, action, ARN), action


@pytest.mark.parametrize("kind", sorted(KINDS))
def test_read_write_opens_adds_changes_and_deletes_files(kind):
    """"Open, add, change and delete files." True for every kind, and they see the names."""
    who, policy = KINDS[kind][1], doc(made_now(kind, "read-write"))
    assert all(can(policy, who, a) for a in (GET, PUT, DELETE, ABORT)) and can_list(policy, who, ARN, "")
    for action in ("s3:PutObjectTagging", *VERSION_ACTIONS, *POLICY_ACTIONS):
        assert not can(policy, who, action) and not allowed(policy, who, action, ARN), action


@pytest.mark.parametrize("kind", sorted(KINDS))
def test_admin_is_read_write_plus_the_buckets_everyday_settings(kind):
    """"Read/write, plus change bucket settings." Everything Read/write allows, and the everyday settings; never the
    policy, tags, encryption, versioning, lock, public access block, the bucket itself, or deleting a version."""
    who, admin, rw = KINDS[kind][1], doc(made_now(kind, "admin")), made_now(kind, "read-write")
    for s in rw.statements(BUCKET):
        target = ARN if s["Resource"] == ARN else ARN + "/any/file"
        assert all(allowed(admin, who, a, target, {"s3:prefix": ""}) for a in acts(s))
    for setting in ("s3:PutLifecycleConfiguration", "s3:PutBucketCORS", "s3:PutBucketNotification",
                    "s3:PutInventoryConfiguration", "s3:PutIntelligentTieringConfiguration", "s3:PutMetricsConfiguration"):
        assert allowed(admin, who, setting, ARN)
        assert not allowed(doc(rw), who, setting, ARN)
    for action in ("s3:DeleteObjectVersion", "s3:BypassGovernanceRetention", *POLICY_ACTIONS):
        assert not can(admin, who, action) and not allowed(admin, who, action, ARN), action


@pytest.mark.parametrize("kind", sorted(KINDS))
@pytest.mark.parametrize("level", LEVELS)
def test_a_grant_is_for_the_one_it_names_and_nobody_else(kind, level):
    policy = doc(made_now(kind, level))
    for stranger in (*STRANGERS, *(w for k, (_, w) in KINDS.items() if k != kind)):
        for action in (GET, PUT, DELETE):
            assert not can(policy, stranger, action), (stranger, action)
        assert not can_list(policy, stranger, ARN, "")
    # Without an encrypted connection nobody gets in, the one named included.
    plain_http = Who(KINDS[kind][1].arn, KINDS[kind][1].userid, {"aws:SecureTransport": "false"})
    assert not can(policy, plain_http, GET) and not can(policy, plain_http, PUT)


# ------------------------------------------------------------ the list is limited to the folder

FOLDER = "landing"
OUTSIDE = ["", NO_PREFIX, "/", "other/", "landing", "land", "landing-archive/", "landing2/", "landin*", "*", "Landing/",
           "other/landing/", " landing/", "landing\\"]


@pytest.mark.parametrize("kind", sorted(KINDS))
@pytest.mark.parametrize("level", ("read", "write", "read-write"))
def test_no_level_shows_a_file_name_outside_the_folder(kind, level):
    """A grant in a folder: the bucket's root, a sibling folder, a prefix that only starts like the folder and no
    prefix at all are each refused; the folder itself and what is under it are listed (when the level lists)."""
    g = made_now(kind, level, FOLDER)
    who, policy = KINDS[kind][1], doc(g)
    for prefix in OUTSIDE:
        assert not can_list(policy, who, ARN, prefix), prefix
    inside = g.lists
    assert inside == (level != "write" or kind in ("person", "group"))
    for prefix in ("landing/", "landing/2026/", "landing/2026/12/file.csv", "landing/a"):
        assert can_list(policy, who, ARN, prefix) == inside, prefix
    # The files themselves: only under the folder, and a name that only starts like it is outside.
    for key in ("other/file.csv", "file.csv", "landing-archive/file.csv", "landing", "landing2/x", "Landing/x"):
        for action in (GET, PUT, DELETE, ABORT):
            assert not can(policy, who, action, key), (action, key)
    # Nothing about the bucket itself but that list.
    assert not allowed(policy, who, WHERE, ARN) and not allowed(policy, who, "s3:ListBucketVersions", ARN, {"s3:prefix": "landing/"})


def test_two_folders_for_one_role_do_not_open_what_lies_between_them():
    who = KINDS["role"][1]
    policy = doc(made_now("role", "read", "a/b"), made_now("role", "read-write", "c"))
    assert can_list(policy, who, ARN, "a/b/") and can_list(policy, who, ARN, "c/x/")
    for prefix in ("", NO_PREFIX, "a/", "a/bc/", "a/b", "d/"):
        assert not can_list(policy, who, ARN, prefix), prefix
    assert can(policy, who, GET, "a/b/f") and not can(policy, who, PUT, "a/b/f") and can(policy, who, DELETE, "c/f")
    assert not can(policy, who, GET, "a/f") and not can(policy, who, DELETE, "a/b/f")


# ------------------------------------------------------------ grants made before this: every shape, exactly as written

def old(principal, word, objects, bucket=None, folder="", condition=None):
    """The statements the code wrote for this grant before the change (grants.py at 12ad359), written out by hand."""
    g = Grant(principal, word, folder)      # its Sid is the hash of its record, as then
    named = {"AWS": principal} if principal.startswith("arn:") else {"AWS": "*"}
    first = {"Sid": g.sid, "Effect": "Allow", "Principal": named,
             "Action": objects[0] if len(objects) == 1 else objects, "Resource": f"{ARN}/{folder}*"}
    if condition:
        first["Condition"] = condition
    out = [first]
    if bucket:
        second = {"Sid": g.sid + "Bucket", "Effect": "Allow", "Principal": named, "Action": bucket, "Resource": ARN}
        cond = {k: dict(v) for k, v in (condition or {}).items()}
        if folder:
            cond.setdefault("StringLike", {})["s3:prefix"] = [folder, folder + "*"]
        if cond:
            second["Condition"] = cond
        out.append(second)
    return g, out


PERSON_IS = {"StringEquals": {"aws:PrincipalAccount": ACCOUNT},
             "ArnLike": {"aws:PrincipalArn": f"arn:aws:iam::{ACCOUNT}:role/aws-reserved/sso.amazonaws.com/*"},
             "StringLike": {"aws:userid": "*:ana.ruiz"}}
GROUP_IS = {"StringEquals": {"aws:PrincipalAccount": ACCOUNT},
            "ArnLike": {"aws:PrincipalArn": [f"arn:aws:iam::{ACCOUNT}:role/{GROUP_ROLE}",
                                             f"arn:aws:iam::{ACCOUNT}:role/*/{GROUP_ROLE}"]}}
OLD_GROUP_IS = {"StringEquals": {"aws:PrincipalAccount": ACCOUNT},
                "ArnLike": {"aws:PrincipalArn": [
                    f"arn:aws:iam::{ACCOUNT}:role/aws-reserved/sso.amazonaws.com/AWSReservedSSO_DataEngineer_*",
                    f"arn:aws:iam::{ACCOUNT}:role/aws-reserved/sso.amazonaws.com/*/AWSReservedSSO_DataEngineer_*"]}}
ROOT = f"arn:aws:iam::{ACCOUNT}:root"
REPLICATE = ["s3:ReplicateObject", "s3:ReplicateDelete", "s3:ReplicateTags", "s3:ObjectOwnerOverrideToBucketOwner"]
OLDER_SHAPES = [
    # A role, a single user, an account: objects only, never a list, never a delete.
    old(ROLE, "read", [GET]), old(ROLE, "write", [PUT]), old(ROLE, "read-write", [GET, PUT]),
    old(ROLE, "read", [GET], folder="in/"), old(ROLE, "write", [PUT], folder="in/"),
    old(ROLE, "read-write", [GET, PUT], folder="in/2026/"),
    old(USER, "read", [GET]), old(USER, "write", [PUT]), old(USER, "read-write", [GET, PUT], folder="in/"),
    old(ROOT, "read", [GET]), old(ROOT, "write", [PUT]), old(ROOT, "read-write", [GET, PUT]),
    old(ROLE, "replicate", REPLICATE), old(ROLE, "admin", ADMIN_OBJECTS, ADMIN_ON_BUCKET),
    # A person: the list always; Write added and stopped uploads, never deleted; Read/write deleted.
    old(PERSON, "read", [GET], [LIST, WHERE], condition=PERSON_IS),
    old(PERSON, "write", [PUT, ABORT], [LIST, WHERE], condition=PERSON_IS),
    old(PERSON, "read-write", [GET, PUT, DELETE, ABORT], [LIST, WHERE], condition=PERSON_IS),
    old(PERSON, "read", [GET], [LIST], folder="in/", condition=PERSON_IS),
    old(PERSON, "write", [PUT, ABORT], [LIST], folder="in/", condition=PERSON_IS),
    old(PERSON, "read-write", [GET, PUT, DELETE, ABORT], [LIST], folder="in/", condition=PERSON_IS),
    old(PERSON, "admin", ADMIN_OBJECTS, ADMIN_ON_BUCKET, condition=PERSON_IS),
    # A group by its sign-in role, and the earlier shape by its permission sets.
    old(GROUP, "read", [GET], [LIST, WHERE], condition=GROUP_IS),
    old(GROUP, "write", [PUT, ABORT], [LIST, WHERE], condition=GROUP_IS),
    old(GROUP, "read-write", [GET, PUT, DELETE, ABORT], [LIST], folder="in/", condition=GROUP_IS),
    old(GROUP, "admin", ADMIN_OBJECTS, ADMIN_ON_BUCKET, condition=GROUP_IS),
    old(OLD_GROUP, "read", [GET], [LIST, WHERE], condition=OLD_GROUP_IS),
    old(OLD_GROUP, "write", [PUT, ABORT], [LIST], folder="in/", condition=OLD_GROUP_IS),
    old(OLD_GROUP, "read-write", [GET, PUT, DELETE, ABORT], [LIST, WHERE], condition=OLD_GROUP_IS),
]
OLD_IDS = [f"{g.principal.split(':')[0]}-{g.principal.split('/')[0].split(':')[-1]}-{g.mode}-{g.folder or 'all'}-{i}"
           for i, (g, _) in enumerate(OLDER_SHAPES)]


@pytest.mark.parametrize("g,was", OLDER_SHAPES, ids=OLD_IDS)
def test_a_grant_made_before_keeps_exactly_the_statements_it_had(g, was):
    """Read back from its record (the bucket's tag), every older shape gives the statements it was made with, to the
    letter: nothing gained, nothing lost, the same Sid. So a policy written again from the records changes nothing
    for it, and the nightly check, which compares with these, finds no difference."""
    (back,) = GR.grants({g.sid: g.value})
    assert back == g and back.statements(BUCKET) == was
    assert [s for s in GR.policy(BUCKET, [back])["Statement"] if s["Effect"] == "Allow"] == was
    # In an access point's record the same word gives the same statements, aimed at the point.
    if g.mode in ("read", "write", "read-write"):
        tags = {"ManagedBy": "tidewater-buckets", AP.TAG_BUCKET: BUCKET, AP.TAG_FOLDER: g.folder or "/",
                AP.TAG_MODE: "read-write", g.sid: f"{g.principal} {g.mode}"}

        class S:
            marks = ("tidewater-s3", "tidewater-buckets")
        point = AP.point_from({"name": "example-point", "tags": tags}, S)
        assert point.grants == (g,)
        mine = [s for s in point.policy("us-east-1", ACCOUNT)["Statement"] if s["Sid"].startswith(g.sid)]
        assert [acts(s) for s in mine] == [[a for a in acts(s) if a != WHERE] for s in was]


def test_no_older_role_or_user_grant_deletes_or_lists_and_no_older_write_deletes():
    for g, was in OLDER_SHAPES:
        if g.mode not in ("read", "write", "read-write"):
            continue
        held = {a for s in was for a in acts(s)}
        if not g.is_identity:
            assert g.older and not held & {DELETE, LIST, ABORT}, g
        elif g.mode == "write":
            assert g.older and DELETE not in held, g
        else:
            assert not g.older, g      # a person's or group's Read and Read/write are today's
    who = KINDS["role"][1]
    for word in ("read", "write", "read-write"):
        policy = doc(Grant.parse(ROLE, word))
        assert not can(policy, who, DELETE) and not can_list(policy, who, ARN, "")


def test_writing_the_policy_again_beside_new_grants_gives_an_older_grant_nothing():
    """An uploader given add-only before, a new Read/write for someone else, a new Write for a group: the policy is
    written again from the records, and the uploader's statement is the one it had."""
    uploader, was = old(USER, "write", [PUT], folder="in/")
    reader, reader_was = old(ROLE, "read-write", [GET, PUT])
    policy = doc(uploader, reader, made_now("person", "read-write"), made_now("group", "write", "in"))
    for s in (*was, *reader_was):
        assert s in policy["Statement"]
    up, rd = Who(USER, "AIDAEXAMPLEUSER"), KINDS["role"][1]
    assert can(policy, up, PUT, "in/f") and not can(policy, up, DELETE, "in/f") and not can(policy, up, GET, "in/f")
    assert not can_list(policy, up, ARN, "in/")
    assert can(policy, rd, GET) and can(policy, rd, PUT) and not can(policy, rd, DELETE) and not can_list(policy, rd, ARN, "")


def test_key_rights_of_older_grants_are_as_they_were_and_todays_fit_the_tools_role():
    from tidewater_s3.settings import from_dict
    from tidewater_s3.setup import role_policy
    key = f"arn:aws:kms:us-east-1:{ACCOUNT}:key/example"
    ops = {w: GR.key_spec(BUCKET, Grant.parse(ROLE, w))["Operations"] for w in GR.MODES}
    assert (ops["read"], ops["write"], ops["read-write"]) == (["Decrypt"], ["GenerateDataKey"], ["Decrypt", "GenerateDataKey"])
    assert ops["replicate"] == ["Encrypt", "GenerateDataKey"]
    assert (ops["r"], ops["w"], ops["rw"], ops["admin"]) == (["Decrypt"], ["Decrypt", "GenerateDataKey"],
                                                           ["Decrypt", "GenerateDataKey"], ["Decrypt", "GenerateDataKey"])
    assert all(v == sorted(v) for v in ops.values())      # read back sorted, so compared as written
    may = next(s for s in role_policy(from_dict({"kms_keys": {"us-east-1": key}}))["Statement"]
               if "kms:CreateGrant" in s["Action"])["Condition"]["ForAllValues:StringEquals"]["kms:GrantOperations"]
    for word in ("r", "w", "rw", "admin"):
        assert set(ops[word]) <= set(may), word       # no new right for the role the setup file makes
    people = {w: GR.key_statement(BUCKET, "us-east-1", Grant.parse(PERSON, w))["Action"] for w in GR.PERSON_OBJECT}
    assert people == {"read": ["kms:Decrypt"], "write": ["kms:Decrypt", "kms:GenerateDataKey"],
                      "read-write": ["kms:Decrypt", "kms:GenerateDataKey"], "w": ["kms:Decrypt", "kms:GenerateDataKey"],
                      "admin": ["kms:Decrypt", "kms:GenerateDataKey"]}


# ------------------------------------------------------------ on the stand-in account: plan, apply, show, remove, check

import io  # noqa: E402

from tidewater_s3 import cli, goback  # noqa: E402
from tidewater_s3 import plan_words as PW  # noqa: E402
from tidewater_s3 import web  # noqa: E402
from tidewater_s3.apply import apply_plan  # noqa: E402
from tidewater_s3.aws import ALLOWED  # noqa: E402
from tidewater_s3.check import check  # noqa: E402
from tidewater_s3.plan import Plan  # noqa: E402
from tidewater_s3.sample import Sample  # noqa: E402
from tidewater_s3.settings import Settings  # noqa: E402
from tidewater_s3.web import BucketsTool  # noqa: E402
from tidewater_toolkit.serve import Person  # noqa: E402

NOW = datetime(2026, 12, 23, 20, 0, tzinfo=timezone.utc)
ME = Person("sam-rivera", "admin")
PLAIN = "chen-li-dev-use1-a9r4"          # S3-managed encryption, no grants
LOCKED = "ledger-prod-use1-f2a8"         # Object Lock (governance) and a KMS key of its own with S3 Bucket Keys
SALES = "crm-prod-use1-k3x9"             # the sample's access point sales-finance is on it
# Every call a grant's plan may send. All of them were sent before this change: nothing new for the tool's role.
SENT_BEFORE = {"PutBucketPolicy", "PutBucketTagging", "CreateGrant", "RevokeGrant", "PutKeyPolicy", "TagResource",
               "UntagResource", "PutAccessPointPolicy"}


@pytest.fixture
def sm(tmp_path, monkeypatch):
    import boto3

    def no_session(*a, **k):
        raise AssertionError("sample mode made a boto3 session")
    monkeypatch.setattr(boto3, "Session", no_session)
    monkeypatch.setattr(boto3, "client", no_session)
    s = Sample(Settings(), now=lambda: NOW, folder=tmp_path / "state")
    assert {PLAIN, LOCKED, SALES} <= set(s.aws.world.buckets) and s.aws.account_id() == ACCOUNT
    yield s
    s.close()


@pytest.fixture
def tool(sm):
    return BucketsTool(sm.settings, sm.aws, sm.state, clock=lambda: NOW.timestamp())


def kms_for(sm):
    return lambda region: sm.aws.client("kms", region)


def run(sm, plan, grant=True):
    for call in plan.calls if grant else ():
        assert call.operation in SENT_BEFORE and call.operation in ALLOWED[call.service], call.operation
    p = Plan.from_dict(json.loads(json.dumps(plan.to_dict())), check_sum=False)
    result = apply_plan(p, sm.aws.s3(p.region), ACCOUNT, settings=sm.settings, kms_for=kms_for(sm),
                        target_for=lambda service, r: sm.aws.client(service, r))
    assert result.ok, result.message
    return plan


def planned(sm, bucket, principal, level, folder="", revoke=False, saved=False):
    return GR.plan_access(sm.aws.s3, ACCOUNT, sm.settings, bucket, principal, level, folder, revoke, kms_for(sm),
                          as_saved=saved)


def give(sm, bucket, principal, level, folder="", saved=False):
    return run(sm, planned(sm, bucket, principal, level, folder, saved=saved))


def live(sm, bucket):
    return json.loads(sm.aws.world.buckets[bucket]["config"]["policy"])


def recorded(sm, bucket):
    tags = {t["Key"]: t["Value"] for t in sm.aws.world.buckets[bucket]["config"]["tagging"]["TagSet"]}
    return sorted(v for k, v in tags.items() if k.startswith(GR.PREFIX))


def add(tool, bucket, who, level="read", folder=""):
    return tool.plan({"action": "grant", "bucket": bucket, "fields": {"who": who, "level": level, "folder": folder}}, ME)


def card(tool, bucket):
    return tool.page(f"buckets/{bucket}/who", {}, ME)


def nightly(sm, bucket):
    result = check(sm.aws.s3, ACCOUNT, sm.settings, fix_plans=True, kms_for=kms_for(sm),
                   control_for=lambda r: sm.aws.client("s3control", r))
    return next(b for b in result.buckets if b["bucket"] == bucket), result


def cli_run(sm, *argv):
    out, err = io.StringIO(), io.StringIO()
    old_load = cli.LAST_GOOD.load
    cli.LAST_GOOD.load = lambda path=None, **k: (sm.settings, "", [])
    try:
        code = cli.main(list(argv), aws=sm.aws, out=out, err=err)
    finally:
        cli.LAST_GOOD.load = old_load
    return code, out.getvalue() + err.getvalue()


def arn_of(bucket):
    return f"arn:aws:s3:::{bucket}"


@pytest.mark.parametrize("principal,kind", [(ROLE, "role"), (USER, "single user")])
def test_read_write_given_to_a_role_or_single_user_lists_and_deletes_on_the_stand_in(sm, principal, kind):
    plan = give(sm, PLAIN, principal, "read-write")
    assert plan.request["mode"] == "rw" and recorded(sm, PLAIN) == [f"{principal} rw /"]
    who, policy, b = KINDS[kind][1], live(sm, PLAIN), arn_of(PLAIN)
    for action in (GET, PUT, DELETE, ABORT):
        assert allowed(policy, who, action, b + "/any/file.csv")
    assert can_list(policy, who, b, "") and can_list(policy, who, b, "any/")
    for action in ("s3:DeleteObjectVersion", "s3:GetObjectVersion", "s3:PutBucketPolicy", "s3:PutBucketPublicAccessBlock"):
        assert not allowed(policy, who, action, b + "/any/file.csv") and not allowed(policy, who, action, b)
    # The plan says it in view, and its technical details hold the exact changes: the delete right and the list.
    said = " ".join(plan.notes)
    assert "can list, read, add, replace and delete objects" in said and GR.NO_VERSION in said
    assert "They can see the names of the files in the whole bucket." in said
    assert "A file they replace or delete keeps its earlier version for 7 days, then it is gone for good." in said
    details = "\n".join(PW.console_view("grant", plan.calls, plan.notes)["details"])
    assert '"s3:DeleteObject"' in details and '"s3:ListBucket"' in details and "DeleteObjectVersion" not in details
    entry, _ = nightly(sm, PLAIN)
    assert entry["status"] == "ok"


@pytest.mark.parametrize("principal,kind", [(ROLE, "role"), (USER, "single user")])
@pytest.mark.parametrize("level", ["read", "read-write", "write"])
def test_the_list_given_on_the_stand_in_is_limited_to_the_folder(sm, principal, kind, level):
    """Planned, applied and read back from the stand-in account, then asked as S3 would be: the bucket's root, a
    sibling folder, a prefix that only starts like the folder and no prefix at all are each refused."""
    plan = give(sm, PLAIN, principal, level, "landing")
    who, policy, b = KINDS[kind][1], live(sm, PLAIN), arn_of(PLAIN)
    for prefix in OUTSIDE:
        assert not can_list(policy, who, b, prefix), prefix
    for prefix in ("landing/", "landing/2026/"):
        assert can_list(policy, who, b, prefix) == (level != "write")
    assert not allowed(policy, who, GET, b + "/landing-archive/f") and not allowed(policy, who, PUT, b + "/f")
    assert not allowed(policy, who, DELETE, b + "/other/f")
    note = " ".join(plan.notes)
    if level == "write":
        assert "They cannot see the names of the files or open them." in note
    else:
        assert "They can see the names of the files in folder landing/ only, never outside it." in note
        details = "\n".join(PW.console_view("grant", plan.calls, plan.notes)["details"])
        assert '"s3:prefix"' in details and '"landing/*"' in details


def test_write_for_a_person_or_group_keeps_seeing_file_names_and_the_plan_says_so(sm, tool):
    doc_ = add(tool, PLAIN, who_is("ana.ruiz"), "write", "landing")
    assert doc_["plan"]["request"]["mode"] == "w"
    assert any(n.startswith("Write lets them see the names of the files there, as it always has") for n in doc_["notes"])
    assert tool.apply({"plan": doc_["plan"]}, ME)["status"] == "done"
    who, policy, b = KINDS["person"][1], live(sm, PLAIN), arn_of(PLAIN)
    assert can_list(policy, who, b, "landing/") and not can_list(policy, who, b, "") and not can_list(policy, who, b, NO_PREFIX)
    assert allowed(policy, who, DELETE, b + "/landing/f") and allowed(policy, who, PUT, b + "/landing/f")
    assert not allowed(policy, who, GET, b + "/landing/f") and not allowed(policy, who, "s3:DeleteObjectVersion", b + "/landing/f")
    details = "\n".join(doc_["details"]) if "details" in doc_ else json.dumps(doc_["plan"]["calls"])
    assert "s3:ListBucket" in details and "s3:DeleteObject" in details


# ------------------------------------------------------------ both forms, the card, the buttons, the command line

def test_add_access_offers_read_write_read_write_and_admin_with_a_line_that_follows_the_choice(tool):
    form = tool.form("s3_bucket_access", {"bucket": PLAIN}, ME)
    level = next(f for f in form["fields"] if f["key"] == "level")
    assert [(c["value"], c["label"]) for c in level["choices"]] == [
        ("read", "Read"), ("write", "Write"), ("read-write", "Read/write"), ("admin", "Admin")]
    assert level["default"] == "read" and level["help"] == "Open and download files."
    assert level["vary"]["field"] == "level"
    assert {k: v["help"] for k, v in level["vary"]["values"].items()} == GR.LEVEL_LINES
    assert all(v["default"] == k and v["label"] == "Access" for k, v in level["vary"]["values"].items())
    with pytest.raises(GR.PlanRefused) as refused:
        add(tool, PLAIN, ROLE, "everything")
    assert refused.value.problems == {"level": "Pick Read, Write, Read/write or Admin"}


def test_an_access_points_give_access_offers_the_same_names_and_lines(sm, tool):
    run(sm, AP.plan_access_point(sm.aws, ACCOUNT, sm.settings, SALES, "add", "web", folder="raw", mode="read-write"), grant=False)
    form = tool.form("s3_bucket_access_point_grant", {"bucket": SALES, "point": "crm-prod-web"}, ME)
    level = next(f for f in form["fields"] if f["key"] == "level")
    assert [(c["value"], c["label"]) for c in level["choices"]] == [
        ("read", "Read"), ("write", "Write"), ("read-write", "Read/write")]
    assert {k: v["help"] for k, v in level["vary"]["values"].items()} == {
        k: GR.LEVEL_LINES[k] for k in ("read", "write", "read-write")}
    # A read-only point offers Read alone and says why.
    form = tool.form("s3_bucket_access_point_grant", {"bucket": SALES, "point": "sales-finance"}, ME)
    level = next(f for f in form["fields"] if f["key"] == "level")
    assert [c["label"] for c in level["choices"]] == ["Read"] and level["help"] == "This access point is read only."
    assert "vary" not in level


def older_grants(sm, bucket=PLAIN):
    """Grants as an earlier version made them, put on the stand-in bucket with their saved words."""
    give(sm, bucket, ROLE, "read-write", saved=True)
    give(sm, bucket, USER, "write", "in", saved=True)
    give(sm, bucket, f"arn:aws:iam::{ACCOUNT}:role/reader", "read", saved=True)
    give(sm, bucket, PERSON, "write", saved=True)
    give(sm, bucket, f"person:{ACCOUNT}:hana.sato", "read-write", saved=True)
    return recorded(sm, bucket)


def test_older_grants_are_shown_removed_exactly_and_no_fault_to_the_nightly_check(sm, tool):
    before = older_grants(sm)
    assert before == sorted([f"{ROLE} read-write /", f"{USER} write in/", f"arn:aws:iam::{ACCOUNT}:role/reader read /",
                             f"{PERSON} write /", f"person:{ACCOUNT}:hana.sato read-write /"])
    policy, b = live(sm, PLAIN), arn_of(PLAIN)
    role, user = KINDS["role"][1], KINDS["single user"][1]
    assert allowed(policy, role, PUT, b + "/f") and not allowed(policy, role, DELETE, b + "/f") and not can_list(policy, role, b, "")
    assert allowed(policy, user, PUT, b + "/in/f") and not allowed(policy, user, DELETE, b + "/in/f")
    assert not allowed(policy, KINDS["person"][1], DELETE, b + "/f") and can_list(policy, KINDS["person"][1], b, "")
    # The nightly check: nothing differs, nothing to repair.
    entry, result = nightly(sm, PLAIN)
    assert entry["status"] == "ok" and not entry.get("differences") and PLAIN not in result.plans
    # The card names each; the older ones that cannot delete say so, on the line and on the button.
    page = card(tool, PLAIN)
    # The card's rows (joined with the Access card's new words): the short name on the row, AWS's full name under it.
    rows = [(f["value"], f["value"] + " " + (f.get("details") or "")) for f in page["facts"] if f["label"] == "Has access"]
    assert any(v.endswith(": Read/write, can't delete, whole bucket") and ROLE in w for v, w in rows)
    assert any(v.endswith(": Write, can't delete, folder in/") and USER in w for v, w in rows)
    assert any(v.endswith(": Read, can't list, whole bucket") and "role/reader" in w for v, w in rows)
    assert any(v.endswith(": Write, can't delete, whole bucket") and "ana.ruiz" in w for v, w in rows)
    assert any(v.endswith(": Read/write, whole bucket") and "hana.sato" in w for v, w in rows)
    labels = [a["label"] for a in page["actions"] if a["key"].startswith("remove-")]
    assert sum(x.endswith("(Read/write, can't delete)") for x in labels) == 1
    assert sum(x.endswith("(Write, can't delete)") for x in labels) == 2
    assert sum(x.endswith("(Read, can't list)") for x in labels) == 1 and sum(x.endswith("(Read/write)") for x in labels) == 1
    assert "Read+write" not in json.dumps(page)
    # Remove on the older Read/write takes out exactly that grant; the others stay to the letter.
    button = next(a for a in page["actions"] if a["label"].endswith("(Read/write, can't delete)"))
    assert button["plan"]["fields"]["mode"] == "read-write"
    kept = [s for s in policy["Statement"] if ROLE not in json.dumps(s.get("Principal"))]
    shown = tool.plan(button["plan"], ME)
    assert any("loses Read/write, can't delete access in the whole bucket." in n for n in shown["notes"])
    assert tool.apply({"plan": shown["plan"]}, ME)["status"] == "done"
    assert recorded(sm, PLAIN) == [v for v in before if not v.startswith(ROLE + " ")]
    assert live(sm, PLAIN)["Statement"] == kept
    assert nightly(sm, PLAIN)[0]["status"] == "ok"


def test_a_new_grant_beside_older_ones_leaves_them_as_they_are(sm, tool):
    before = older_grants(sm)
    was = [s for s in live(sm, PLAIN)["Statement"] if s["Sid"].startswith(GR.PREFIX)]
    doc_ = add(tool, PLAIN, f"arn:aws:iam::{ACCOUNT}:role/new-app", "read-write")
    assert tool.apply({"plan": doc_["plan"]}, ME)["status"] == "done"
    now = live(sm, PLAIN)["Statement"]
    assert all(s in now for s in was)
    assert recorded(sm, PLAIN) == sorted([*before, f"arn:aws:iam::{ACCOUNT}:role/new-app rw /"])
    role = KINDS["role"][1]
    assert not allowed(live(sm, PLAIN), role, DELETE, arn_of(PLAIN) + "/f") and not can_list(live(sm, PLAIN), role, arn_of(PLAIN), "")


def test_giving_the_level_again_replaces_the_older_grant_and_taking_that_back_restores_it(sm):
    """Read/write given again to a role with an older Read/write: one grant, today's, and the plan says what it
    replaces. Taking the apply back puts the older grant back with exactly what it had: no delete, no list."""
    give(sm, PLAIN, ROLE, "read-write", saved=True)
    older = live(sm, PLAIN)
    plan = planned(sm, PLAIN, ROLE, "read-write")
    assert f"This replaces {ROLE}'s Read/write, can't delete access there." in plan.notes
    run(sm, plan)
    assert recorded(sm, PLAIN) == [f"{ROLE} rw /"]
    assert allowed(live(sm, PLAIN), KINDS["role"][1], DELETE, arn_of(PLAIN) + "/f")
    back = goback._grant_back(sm.aws, ACCOUNT, sm.settings, plan)
    assert back.request["mode"] == "read-write"
    run(sm, back)
    assert recorded(sm, PLAIN) == [f"{ROLE} read-write /"] and live(sm, PLAIN) == older
    assert not allowed(live(sm, PLAIN), KINDS["role"][1], DELETE, arn_of(PLAIN) + "/f")
    # A grant in another folder is not replaced; one at another level is (tests/test_level_changes.py).
    give(sm, PLAIN, ROLE, "read-write", "in")
    assert recorded(sm, PLAIN) == sorted([f"{ROLE} read-write /", f"{ROLE} rw in/"])


def test_a_removal_taken_back_puts_back_the_older_grant_not_todays(sm):
    give(sm, PLAIN, USER, "write", "in", saved=True)
    older = live(sm, PLAIN)
    gone = run(sm, planned(sm, PLAIN, USER, "write", "in", revoke=True))
    assert gone.request["mode"] == "write" and recorded(sm, PLAIN) == []
    back = goback._grant_back(sm.aws, ACCOUNT, sm.settings, gone)
    run(sm, back)
    assert recorded(sm, PLAIN) == [f"{USER} write in/"] and live(sm, PLAIN) == older
    assert not allowed(live(sm, PLAIN), KINDS["single user"][1], DELETE, arn_of(PLAIN) + "/in/f")


def test_the_command_line_gives_todays_level_removes_either_and_names_them_the_same(sm, capsys):
    code, said = cli_run(sm, "grant", PLAIN, USER, "write", "--folder", "in", "--apply")
    assert code == 0, said
    assert recorded(sm, PLAIN) == [f"{USER} w in/"]
    assert "can add, replace and delete objects, not list or read them" in said
    code, said = cli_run(sm, "revoke", PLAIN, USER, "write", "--folder", "in", "--apply")
    assert code == 0 and "loses Write access in folder in/" in said and recorded(sm, PLAIN) == []
    # An older grant is removed by the same words, and by the saved word as tw-s3 check --json prints it.
    give(sm, PLAIN, USER, "write", "in", saved=True)
    code, said = cli_run(sm, "revoke", PLAIN, USER, "write", "--folder", "in", "--apply")
    assert code == 0 and "loses Write, can't delete access in folder in/" in said and recorded(sm, PLAIN) == []
    give(sm, PLAIN, ROLE, "read-write")
    code, said = cli_run(sm, "revoke", PLAIN, ROLE, "rw", "--apply")
    assert code == 0 and "loses Read/write access" in said and recorded(sm, PLAIN) == []
    with pytest.raises(SystemExit):
        cli_run(sm, "grant", "--help")
    said = " ".join(capsys.readouterr().out.split())
    assert "{read,write,read-write,replicate,admin}" in said and "the plan says how long a deleted file's earlier version is kept" in said


# ------------------------------------------------------------ Object Lock, a key of its own, access points

def test_read_write_with_delete_on_a_bucket_with_object_lock_and_its_own_key(sm, tool):
    """The delete is a delete marker: the locked version stays, and nothing lets them delete a version, shorten or
    step over the lock. On the bucket's own key a role gets a key grant of the two operations the tool's role may
    hand out; a person a statement in the key's policy. No call the tool did not send before."""
    plan = give(sm, LOCKED, ROLE, "read-write", "in")
    assert [c.operation for c in plan.calls] == ["PutBucketTagging", "CreateGrant", "PutBucketPolicy"]
    spec = next(c for c in plan.calls if c.operation == "CreateGrant").parameters
    assert spec["Operations"] == ["Decrypt", "GenerateDataKey"] and spec["GranteePrincipal"] == ROLE
    assert spec["Constraints"] == {"EncryptionContextSubset": {"aws:s3:arn": arn_of(LOCKED)}}
    # This bucket also has a network rule (the sample's): only through its one VPC endpoint.
    inside = {"aws:SourceVpce": "vpce-0f1e2d3c4b5a69788"}
    outside, policy, b = KINDS["role"][1], live(sm, LOCKED), arn_of(LOCKED)
    who = Who(outside.arn, outside.userid, inside)
    assert all(allowed(policy, who, a, b + "/in/f") for a in (GET, PUT, DELETE, ABORT)) and can_list(policy, who, b, "in/")
    assert not any(allowed(policy, outside, a, b + "/in/f") for a in (GET, PUT, DELETE, ABORT))
    for action in ("s3:DeleteObjectVersion", "s3:BypassGovernanceRetention", "s3:PutObjectRetention",
                   "s3:PutObjectLegalHold", "s3:PutBucketObjectLockConfiguration", "s3:GetObjectVersion"):
        assert not allowed(policy, who, action, b + "/in/f") and not allowed(policy, who, action, b), action
    assert not can_list(policy, who, b, "") and not can_list(policy, who, b, NO_PREFIX)
    doc_ = add(tool, LOCKED, who_is("ana.ruiz"), "write")
    assert [c["operation"] for c in doc_["plan"]["calls"]] == ["PutBucketTagging", "PutKeyPolicy", "PutBucketPolicy"]
    assert tool.apply({"plan": doc_["plan"]}, ME)["status"] == "done"
    person, policy = Who(KINDS["person"][1].arn, KINDS["person"][1].userid, inside), live(sm, LOCKED)
    assert allowed(policy, person, DELETE, b + "/f") and not allowed(policy, person, GET, b + "/f")
    assert not allowed(policy, person, "s3:DeleteObjectVersion", b + "/f")
    assert not allowed(policy, person, "s3:BypassGovernanceRetention", b + "/f")
    entry, _ = nightly(sm, LOCKED)
    assert entry["status"] == "ok", entry


def test_an_older_grant_on_a_bucket_with_its_own_key_is_replaced_with_its_key_grant(sm):
    give(sm, LOCKED, ROLE, "write", saved=True)
    plan = planned(sm, LOCKED, ROLE, "write")
    assert [c.operation for c in plan.calls] == ["PutBucketTagging", "CreateGrant", "RevokeGrant", "PutBucketPolicy"]
    assert next(c for c in plan.calls if c.operation == "CreateGrant").parameters["Operations"] == ["Decrypt", "GenerateDataKey"]
    run(sm, plan)
    assert recorded(sm, LOCKED) == [f"{ROLE} w /"] and nightly(sm, LOCKED)[0]["status"] == "ok"


def point_policy(sm, name):
    return json.loads(next(p for (_, n), p in sm.aws.world.access_points.items() if n == name)["Policy"])


def point_grants(sm, name):
    tags = next(p for (_, n), p in sm.aws.world.access_points.items() if n == name)["Tags"]
    return sorted(v for k, v in tags.items() if k.startswith(GR.PREFIX))


def on_point(sm, do, principal, level, saved=False, point="crm-prod-web"):
    return AP.plan_access_point(sm.aws, ACCOUNT, sm.settings, SALES, do, point, principal=principal,
                                grant_mode=level, as_saved=saved)


def test_read_write_with_delete_through_an_access_point(sm, tool):
    run(sm, AP.plan_access_point(sm.aws, ACCOUNT, sm.settings, SALES, "add", "web", folder="raw", mode="read-write"), grant=False)
    plan = run(sm, on_point(sm, "grant", ROLE, "read-write"))
    assert plan.request["grant_mode"] == "rw" and point_grants(sm, "crm-prod-web") == [f"{ROLE} rw"]
    arn = AP.point_arn("us-east-1", ACCOUNT, "crm-prod-web")
    who, pp, bp, b = KINDS["role"][1], point_policy(sm, "crm-prod-web"), live(sm, SALES), arn_of(SALES)

    def via(action, key="raw/f", keys=None):
        if key is None:
            return through_point(pp, bp, who, action, arn, b, keys)
        return through_point(pp, bp, who, action, f"{arn}/object/{key}", f"{b}/{key}", keys)
    assert all(via(a) for a in (GET, PUT, DELETE, ABORT))
    assert via(LIST, None, {"s3:prefix": "raw/"}) and via(LIST, None, {"s3:prefix": "raw/2026/"})
    for prefix in ("", "curated/", "raw", "raw-old/", "ra"):
        assert not via(LIST, None, {"s3:prefix": prefix}), prefix
    assert not via(LIST, None, {})
    assert not via("s3:DeleteObjectVersion") and not via(GET, "curated/f") and not via(DELETE, "raw-old/f")
    # Straight at the bucket, without the point, the role has nothing.
    assert not allowed(bp, who, DELETE, b + "/raw/f") and not allowed(bp, who, GET, b + "/raw/f")
    assert any("can list, read, add, replace and delete objects" in n and "through access point crm-prod-web" in n
               for n in plan.notes)
    # A read-only point still takes Read alone, in the same words as before.
    with pytest.raises(GR.PlanRefused) as refused:
        on_point(sm, "grant", ROLE, "read-write", point="sales-finance")
    assert refused.value.problems == {"level": "This access point is read only. Choose Read, or give the access on the "
                                               "bucket itself."}
    with pytest.raises(GR.PlanRefused):
        on_point(sm, "grant", ROLE, "write", point="sales-finance")
    page = tool.page(f"buckets/{SALES}/access-points/crm-prod-web", {}, ME)
    assert any(f["label"] == "Access" and f["value"] == f"{ROLE}: Read/write" for f in page["facts"])
    assert any(a["label"].endswith("(Read/write)") and a["plan"]["fields"]["level"] == "rw" for a in page["actions"])
    assert nightly(sm, SALES)[0]["status"] == "ok"


def test_older_grants_on_an_access_point_are_shown_kept_removed_and_replaced(sm, tool):
    run(sm, AP.plan_access_point(sm.aws, ACCOUNT, sm.settings, SALES, "add", "web", folder="raw", mode="read-write"), grant=False)
    run(sm, on_point(sm, "grant", ROLE, "read-write", saved=True))
    run(sm, on_point(sm, "grant", USER, "write", saved=True))
    run(sm, on_point(sm, "grant", PERSON, "write", saved=True))
    assert point_grants(sm, "crm-prod-web") == sorted([f"{ROLE} read-write", f"{USER} write", f"{PERSON} write"])
    older = point_policy(sm, "crm-prod-web")
    allows = {a for s in older["Statement"] if s["Effect"] == "Allow" for a in acts(s)}
    assert DELETE not in allows
    assert nightly(sm, SALES)[0]["status"] == "ok"
    page = tool.page(f"buckets/{SALES}/access-points/crm-prod-web", {}, ME)
    shown = sorted(f["value"].rpartition(": ")[2] for f in page["facts"] if f["label"] == "Access")
    assert shown == ["Read/write, can't delete", "Write, can't delete", "Write, can't delete"]
    code, said = cli_run(sm, "access-point", SALES, "list")
    assert code == 0 and said.count("Write, can't delete") == 2 and "Read/write, can't delete" in said
    # Another grant on the point rewrites its policy: the older ones keep their statements to the letter.
    run(sm, on_point(sm, "grant", f"arn:aws:iam::{ACCOUNT}:role/new-app", "write"))
    now = point_policy(sm, "crm-prod-web")["Statement"]
    assert all(s in now for s in older["Statement"])
    # Remove from the page's button takes the older one; taking that back puts the same one back.
    button = next(a for a in page["actions"] if a["label"].endswith("(Read/write, can't delete)"))
    assert button["plan"]["fields"]["level"] == "read-write"
    gone = run(sm, on_point(sm, "revoke", ROLE, "read-write"))
    assert gone.request["grant_mode"] == "read-write" and f"{ROLE} read-write" not in point_grants(sm, "crm-prod-web")
    back, _ = goback._point_back(sm.aws, ACCOUNT, sm.settings, gone)
    run(sm, back)
    assert f"{ROLE} read-write" in point_grants(sm, "crm-prod-web") and f"{ROLE} rw" not in point_grants(sm, "crm-prod-web")
    # Given again, today's Write replaces the older one for that user, and only that.
    plan = run(sm, on_point(sm, "grant", USER, "write"))
    assert f"This replaces {USER}'s Write, can't delete access through the point." in plan.notes
    assert point_grants(sm, "crm-prod-web") == sorted([f"{ROLE} read-write", f"{USER} w", f"{PERSON} write",
                                                    f"arn:aws:iam::{ACCOUNT}:role/new-app w"])
    assert nightly(sm, SALES)[0]["status"] == "ok"


# ------------------------------------------------------------ the tool's own write permissions

def test_the_tools_own_write_only_rights_still_hold_no_delete():
    """Each place where the tool itself lets something write without deleting keeps its own narrower right, written
    out action by action and not built from the Write level: none holds s3:DeleteObject or any version delete."""
    from tidewater_s3 import setup
    from tidewater_s3.lens import lens_statement
    from tidewater_s3.recipe import access_log_statement
    from tidewater_s3.tiering import inventory_statement

    logs = access_log_statement("example-logs", ACCOUNT)                        # recipe.py: access logs
    inventory = inventory_statement("example-logs", ACCOUNT, "inventory")       # tiering.py: inventory reports
    lens = lens_statement("example-logs", ACCOUNT, "us-east-1", "lens")         # lens.py: Storage Lens reports
    for st in (logs, inventory, lens):
        assert st["Action"] == "s3:PutObject" and "Service" in st["Principal"]
    replication = setup.replication_policy()["Statement"]                       # setup.py: the replication role
    copies = next(s for s in replication if s["Sid"] == "WriteCopies")
    assert copies["Action"] == REPLICATE
    assert GR.MODES["replicate"] == REPLICATE                                   # grants.py: another account's copies
    import inspect
    scanner = inspect.getsource(setup._plan_scan_role)                          # setup.py: the upload scanner's role
    assert '"Action": ["s3:PutObject"]' in scanner and "malware-protection-resource-validation-object" in scanner
    assert "s3:Delete" not in scanner
    everything = [a for st in (logs, inventory, lens, *replication) for a in acts(st)] + list(GR.MODES["replicate"])
    assert not any(a.startswith("s3:Delete") for a in everything)
    # None of them is built from the Write level: the level's own lists are used only by a grant's statements.
    import pathlib
    import re
    src = pathlib.Path(GR.__file__).parent
    users = sorted(p.name for p in src.glob("*.py") if re.search(r"(?<![A-Z_])(MODES|PERSON_OBJECT)\[", p.read_text()))
    # levels.py only reads them, to name the level a grant gives; it writes no statement.
    assert users == ["grants.py", "levels.py"]
