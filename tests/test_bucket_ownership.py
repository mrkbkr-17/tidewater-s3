"""Buckets with ACLs on or off, and files another account owns: plans say what switching ACLs off does, an apply S3 would
refuse stops before its first call, and a file S3 does not open is said to be another account's.

Offline, on the made-up account; the plan and apply tests also on Moto (TW_S3_TEST_MOTO=1), which takes the call S3 refuses,
so there they show that the tool asks by itself.
"""

import json
from datetime import datetime, timezone

import pytest
from tidewater_toolkit.testing import ACCOUNT

from tidewater_s3 import acl as A
from tidewater_s3 import files as F
from tidewater_s3 import trouble as TR
from tidewater_s3 import whose as W
from tidewater_s3.apply import apply_plan
from tidewater_s3.change import plan_adopt, plan_change, plan_fix
from tidewater_s3.empty import plan_empty
from tidewater_s3.grants import access_plan, Grant
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.sample import FakeS3, SampleError, World
from tidewater_s3.verify import describe

from test_acl_ownership_view import (ALL_USERS, B, OFF, ON, OTHER_ID, PLAN, REGION, S, WANTED, account, acl_entries,  # noqa: F401
                                     bucket, exposure, group)
from test_files import BUCKET, run
from test_s3_round_trip import backend  # noqa: F401

ROLE = f"arn:aws:iam::{ACCOUNT}:role/reports"


# ------------------------------------------------------------ plans

def plans(b):
    """Every plan that puts the whole recipe back."""
    found = describe(b.client, B, ACCOUNT)
    yield "fix", plan_fix(b.client, ACCOUNT, S, B, REGION, found)
    yield "change", plan_change(b.aws.s3, ACCOUNT, S, B, description="other words")
    yield "empty", plan_empty(b.aws.s3, ACCOUNT, S, B)


def test_every_plan_that_switches_acls_off_says_whose_access_ends(bucket):  # noqa: F811
    bucket.put("ObjectWriter", account("WRITE"))
    for name, plan in plans(bucket):
        notes = " ".join(plan.notes)
        assert "PutBucketOwnershipControls" in [c.operation for c in plan.calls], name
        assert notes.count("ACLs will be switched off") == 1, name
        assert "another AWS account (canonical ID abababab…) can write" in notes, name
        assert "Files other accounts uploaded then belong to this account" in notes, name
        assert "other than bucket-owner-full-control are refused" in notes, name


def test_plans_for_a_bucket_with_acls_off_say_nothing_of_them(bucket):  # noqa: F811
    for name, plan in plans(bucket):
        assert "ACL" not in " ".join(plan.notes), name


def test_many_grants_are_counted_not_all_named():
    grants = A.grants_of({"Grants": [g for i in range(9) for g in account("READ", ident=f"{i}" * 64)]})
    note = A.adopt_note({"grants": grants, "error": None})
    assert note.count("another AWS account") == A.NAMED_AT_MOST and "and 4 more" in note and "remove them first" in note


# ------------------------------------------------------------ apply

@pytest.mark.parametrize("ownership", ["ObjectWriter", "BucketOwnerPreferred", None])
def test_an_apply_s3_would_refuse_half_way_stops_before_its_first_call(bucket, ownership):  # noqa: F811
    bucket.put(ownership, group(ALL_USERS, "READ"), OFF)
    plan = plan_fix(bucket.client, ACCOUNT, S, B, REGION)
    assert len(plan.calls) > 1                      # the public access block comes first
    was = describe(bucket.client, B, ACCOUNT)
    result = apply_plan(plan, bucket.client, ACCOUNT, sleep=lambda _: None, settings=S)
    assert (result.status, result.calls) == ("refused", [])
    assert "anyone can list" in result.message and "Nothing was changed" in result.message
    assert "Remove that access" in result.message and "apply this plan again" in result.message
    assert describe(bucket.client, B, ACCOUNT) == was
    bucket.put(ownership)                           # the grant removed: the same plan now goes through
    result = apply_plan(plan, bucket.client, ACCOUNT, sleep=lambda _: None, settings=S)
    assert result.ok, result.message
    assert describe(bucket.client, B, ACCOUNT)["object_ownership"] == A.OFF


def test_adopting_stops_in_the_same_way(bucket):  # noqa: F811
    given = account("READ") + group(ALL_USERS, "READ")
    bucket.put("ObjectWriter", given)
    bucket.forget()
    with pytest.raises(PlanRefused) as e:           # access that is there already: no plan at all
        plan_adopt(bucket.aws.s3, ACCOUNT, S, B, WANTED)
    assert "anyone and another AWS account access. Remove that in AWS first" in e.value.problems["bucket"]
    bucket.put("ObjectWriter")
    plan = plan_adopt(bucket.aws.s3, ACCOUNT, S, B, WANTED)
    bucket.put("ObjectWriter", given)               # access given after the plan: stopped before the first call
    result = apply_plan(plan, bucket.client, ACCOUNT, sleep=lambda _: None, settings=S)
    assert result.status == "refused" and not result.calls and "anyone can list; another AWS account" in result.message


class NoAcl:
    """The tool's role as it was before setup gave it s3:GetBucketAcl."""

    def __init__(self, client):
        self.client = client

    def __getattr__(self, name):
        if name == "get_bucket_acl":
            raise SampleError("AccessDenied", "no")
        return getattr(self.client, name)


def test_when_the_acl_cannot_be_read_s3s_own_refusal_has_words():
    world = World(ACCOUNT, lambda: datetime.now(timezone.utc))
    client = FakeS3(world, REGION)
    for call in PLAN.calls:
        getattr(client, A_method(call.operation))(**call.parameters)
    world.bucket(B)["config"].update(acl=account("READ"), ownership={"Rules": [{"ObjectOwnership": "ObjectWriter"}]})
    plan = plan_fix(NoAcl(client), ACCOUNT, S, B, REGION)
    assert "could not be read, so look at it first" in " ".join(plan.notes)
    result = apply_plan(plan, NoAcl(client), ACCOUNT, sleep=lambda _: None, settings=S)
    assert result.status == "failed" and result.calls[-1]["error"] == "InvalidBucketAclWithObjectOwnership"
    assert "does not switch ACLs off while" in result.message and "CloudTrail" not in result.message


def A_method(operation):
    from botocore import xform_name
    return xform_name(operation)


def test_a_request_that_sets_an_acl_where_they_are_off_has_words():
    assert "ACLs are off for this bucket" in TR.code_words("AccessControlListNotSupported")


# ------------------------------------------------------------ what is shown

def test_awss_own_log_account_is_not_called_a_stranger(bucket):  # noqa: F811
    bucket.put("BucketOwnerPreferred", account("FULL_CONTROL", ident=A.CDN_LOGS))
    [entry] = acl_entries(bucket.who())
    assert entry["who"] == "AWS's log delivery for its content network (CDN)" and entry["public"] is False
    assert "Only this account" in exposure(bucket)
    assert "send them to another bucket first" in " ".join(plan_fix(bucket.client, ACCOUNT, S, B, REGION).notes)


@pytest.mark.parametrize("ownership, said", [
    ("ObjectWriter", "A file another account uploaded belongs to that account"),
    (None, "A file another account uploaded belongs to that account"),
    ("BucketOwnerPreferred", "uploaded without the ACL bucket-owner-full-control belongs to that account"),
    ("BucketOwnerEnforced", "")])
def test_who_says_what_its_list_does_not_reach(bucket, ownership, said):  # noqa: F811
    bucket.put(ownership)
    notes = " ".join(bucket.who()["notes"])
    assert said in notes and ("do not reach it" in notes) is bool(said)


def test_a_grant_says_which_files_it_does_not_reach(bucket):  # noqa: F811
    def notes():
        found = describe(bucket.client, B, ACCOUNT)
        return " ".join(access_plan(ACCOUNT, S, B, REGION, found, Grant(ROLE, "read", ""), False, None).notes)
    assert "ACL" not in notes()
    bucket.put("ObjectWriter")
    assert "no grant here reaches it" in notes() and "tw-s3 check --fix-plan" in notes()


@pytest.mark.parametrize("ownership, said", [("ObjectWriter", True), (None, True), (A.OFF, False)])
def test_a_copy_plan_says_which_files_s3_cannot_copy(aws, monkeypatch, ownership, said):
    from tidewater_s3 import replication as R
    from test_replication import BUCKET as SOURCE, DEST, S as WITH_ROLE, dest_reads, src_reads
    real = R.describe
    monkeypatch.setattr(R, "describe", lambda client, name, owner: {
        **real(client, name, owner), **({"object_ownership": ownership} if name == SOURCE else {})})
    src_reads(aws)
    dest_reads(aws)
    notes = " ".join(R.plan_replication(aws, ACCOUNT, WITH_ROLE, SOURCE, DEST.bucket).notes)
    assert ("S3 cannot copy such a file and marks it FAILED" in notes) is said


# ------------------------------------------------------------ files of another account

class Shared(F.SampleFiles):
    """The person's own bucket with ACLs on: README.txt and an old version of notes/plan.md came from another account."""

    def __init__(self, on=True, acl=True):
        super().__init__([BUCKET], datetime(2026, 12, 20, tzinfo=timezone.utc))
        self.acls_on = {BUCKET} if on else set()
        self.acl, self.asked = acl, []
        self.files[(BUCKET, "README.txt")][0].owner = OTHER_ID
        self.files[(BUCKET, "notes/plan.md")][0].owner = OTHER_ID

    def get_bucket_acl(self, **kw):
        self.asked.append("acl")
        if not self.acl:
            raise SampleError("AccessDenied", "no")
        return super().get_bucket_acl(**kw)


class Person:
    """The person's own sign-in on the stand-in (not sample mode)."""

    def __init__(self, **kw):
        self.s3 = Shared(**kw)

    def who(self):
        return {"arn": f"arn:aws:iam::{ACCOUNT}:user/dana", "account": ACCOUNT}

    def home_region(self):
        return REGION

    def client(self, service, region):
        return self.s3

    def sign_in_ends(self):
        return None

    def sign_in_kind(self):
        return None


def listing(me, *argv):
    code, out, err = run(["files", BUCKET, *argv, "--json"], me)
    assert code == 0, err
    assert OTHER_ID not in out and F.SAMPLE_OWNER not in out and "owner_id" not in out
    return json.loads(out)


def test_a_listing_marks_files_of_another_account():
    me = Person()
    doc = listing(me)
    assert doc["acls_on"] is True and doc["mixed_owners"] is False
    assert {f["name"]: f["other_owner"] for f in doc["files"]} == {"README.txt": True}
    text = run(["files", BUCKET], me)[1]
    assert text.count(W.MARK) == 1 and W.EXPLAINED in text
    reports = listing(me, "reports/")
    assert {f["other_owner"] for f in reports["files"]} == {False}
    assert W.EXPLAINED not in run(["files", BUCKET, "reports/"], me)[1]


def test_each_version_says_whose_it_is():
    me = Person()
    doc = listing(me, "notes/", "--versions")
    [plan] = doc["files"]
    assert [v["other_owner"] for v in plan["versions"]] == [None, False, True]      # the newest is a delete marker
    text = run(["files", BUCKET, "notes/", "--versions"], me)[1]
    assert text.count(", " + W.MARK) == 1 and W.EXPLAINED in text


def test_with_acls_off_every_file_is_the_buckets_own_and_nothing_more_is_asked():
    me = Person(on=False)
    doc = listing(me)
    assert doc["acls_on"] is False and "mixed_owners" not in doc and "other_owner" not in doc["files"][0]
    assert me.s3.asked == []


def test_owners_that_cannot_be_compared_are_not_guessed():
    me = Person(acl=False)
    me.s3.files[(BUCKET, "mine.txt")] = me.s3.files[(BUCKET, "images/logo.png")]
    doc = listing(me)
    assert doc["mixed_owners"] is True and {f["other_owner"] for f in doc["files"]} == {None}
    text = run(["files", BUCKET], me)[1]
    assert W.MIXED in text and W.EXPLAINED not in text


@pytest.mark.parametrize("error, on", [("AccessDenied", None), (W.NO_CONTROLS, True)])
def test_ownership_that_cannot_be_read_stops_nothing(monkeypatch, error, on):
    def refuse(self, **kw):
        raise SampleError(error, "no")
    monkeypatch.setattr(Shared, "get_bucket_ownership_controls", refuse)
    assert listing(Person())["acls_on"] is on


@pytest.mark.parametrize("argv", [["get", BUCKET, "README.txt", "{tmp}/a"], ["link", BUCKET, "README.txt"],
                                  ["get", BUCKET, "notes/plan.md", "{tmp}/a", "--version", "v5a"]])
def test_a_refused_file_is_said_to_be_another_accounts(tmp_path, argv):
    code, out, err = run([a.format(tmp=tmp_path) for a in argv], Person())
    assert code == 1 and not out and not list(tmp_path.iterdir())
    assert "it belongs to another account" in err and "no grant changes that" in err
    assert "bucket-owner-full-control" in err and "switch ACLs off" in err
    assert "Ask the bucket's owner" not in err and OTHER_ID not in err


@pytest.mark.parametrize("me", [Person(on=False), Person(acl=False)])
def test_another_refusal_is_not_blamed_on_the_owner(tmp_path, monkeypatch, me):
    def refuse(**kw):
        raise SampleError("AccessDenied", "no")
    monkeypatch.setattr(me.s3, "get_object", refuse)
    code, out, err = run(["get", BUCKET, "README.txt", str(tmp_path / "a")], me)
    assert code == 1 and "another account, which uploaded it" not in err and "Your own sign-in may not do that" in err


def test_the_buckets_account_may_delete_such_a_file():
    me = Person()
    said = F.delete_preview(me.s3, BUCKET, ACCOUNT, "README.txt")["words"]
    assert "another account's" in said and "cannot bring it back" in said
    assert "can be brought back" in F.delete_preview(me.s3, BUCKET, ACCOUNT, "images/logo.png")["words"]
    code, out, err = run(["rm", BUCKET, "README.txt", "--confirm", "README.txt"], me)
    assert code == 0, err
    assert "cannot bring it back with tw-s3 restore while ACLs are on" in out
    assert me.s3.files[(BUCKET, "README.txt")][-1].body is None


def test_directory_buckets_have_no_acls():
    assert W.on(None, "logs--use1-az4--x-s3", ACCOUNT) is False
