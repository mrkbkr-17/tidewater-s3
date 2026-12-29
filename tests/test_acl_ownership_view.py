"""Object ownership and the bucket's ACL shown as they are, and a legacy grant to everyone said plainly.

Runs on the made-up account of sample mode, and on Moto in the extra run (TW_S3_TEST_MOTO=1), where the grants go
through real requests. Offline either way. Moto hands back an old ACL even where ACLs are off, which is the point of one
test here: such an ACL does nothing on S3, so it must not be reported.
"""

import io
import json
from types import SimpleNamespace

import pytest
from botocore import xform_name
from tidewater_toolkit.testing import ACCOUNT

from tidewater_s3 import acl as A
from tidewater_s3 import exposure as E
from tidewater_s3 import reach as R
from tidewater_s3.aws import AwsAccess
from tidewater_s3.change import plan_adopt
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.cli import main
from tidewater_s3.recipe import BucketRequest, build_plan
from tidewater_s3.sample import SampleAws
from tidewater_s3.settings import Settings
from tidewater_s3.state import State
from tidewater_s3.verify import describe
from tidewater_s3.web import BucketsTool

from test_s3_round_trip import backend  # noqa: F401  (the fixture: Moto, or the sample with no network)

REGION = "us-east-1"
S = Settings(regions=(REGION,))
WANTED = BucketRequest("sales", "reports", "dev", "internal", 90, REGION)
PLAN = build_plan(WANTED, S, ACCOUNT)
B = PLAN.bucket
ALL_USERS = A.GROUPS + "global/AllUsers"
ANY_ACCOUNT = A.GROUPS + "global/AuthenticatedUsers"
OTHER_ID = "ab" * 32
ON = {k: True for k, _ in R.SWITCHES}
OFF = {k: False for k, _ in R.SWITCHES}


def group(uri, *permissions):
    return [{"Grantee": {"Type": "Group", "URI": uri}, "Permission": p} for p in permissions]


def account(*permissions, ident=OTHER_ID):
    return [{"Grantee": {"Type": "CanonicalUser", "ID": ident}, "Permission": p} for p in permissions]


@pytest.fixture
def bucket(backend, tmp_path, monkeypatch):  # noqa: F811
    """A bucket the tool made, whose ownership, ACL and block a test then sets by hand."""
    aws = AwsAccess() if backend is None else SampleAws(backend)
    if backend is None:
        import boto3
        client = boto3.client("s3", region_name=REGION)    # the tool's own client may not set ACLs
    else:
        aws.sample = False
        client = aws.s3(REGION)
    for call in PLAN.calls:
        getattr(client, xform_name(call.operation))(**call.parameters)
    settings = tmp_path / "settings.toml"
    settings.write_text(f'regions = ["{REGION}"]\nstate_dir = "{tmp_path.as_posix()}/state"\n')
    monkeypatch.setenv("TW_S3_SETTINGS", str(settings))

    def put(ownership, grants=(), block=None):
        if backend is None:
            owner = client.get_bucket_acl(Bucket=B)["Owner"]
            mine = {"Grantee": {"Type": "CanonicalUser", "ID": owner["ID"]}, "Permission": "FULL_CONTROL"}
            client.put_bucket_acl(Bucket=B, AccessControlPolicy={"Owner": owner, "Grants": [mine, *grants]})
            if ownership is None:
                client.delete_bucket_ownership_controls(Bucket=B)
        else:
            backend.bucket(B)["config"]["acl"] = []      # S3 takes no grants beside ACLs off: an old ACL is put back below
            if ownership is None:
                backend.bucket(B)["config"].pop("ownership", None)
        if ownership is not None:
            client.put_bucket_ownership_controls(Bucket=B, OwnershipControls={"Rules": [{"ObjectOwnership": ownership}]})
        if backend is not None:
            backend.bucket(B)["config"]["acl"] = list(grants)
        if block is not None:
            client.put_public_access_block(Bucket=B, PublicAccessBlockConfiguration=block)

    def run(*argv):
        out, err = io.StringIO(), io.StringIO()
        code = main(list(argv), aws=aws, out=out, err=err)
        assert code in (0, 3) and "Traceback" not in err.getvalue(), (argv, code, out.getvalue(), err.getvalue())
        return out.getvalue()

    def forget():
        client.put_bucket_tagging(Bucket=B, Tagging={"TagSet": [{"Key": "Team", "Value": "made-up"}]})

    tool = BucketsTool(S, aws, State(tmp_path / "pages"))
    return SimpleNamespace(aws=aws, client=aws.s3(REGION), forget=forget, put=put, run=run, tool=tool,
                           page=lambda p="": tool.page(f"buckets/{B}{p}", {}, None),
                           who=lambda: json.loads(run("who", B, "--json")))


def fact(doc, label):
    return next(f for f in doc["facts"] if f["label"] == label)


def acl_entries(doc):
    return [e for e in doc["entries"] if e["source"] == "acl"]


@pytest.mark.parametrize("ownership,value", [
    ("BucketOwnerEnforced", "ACLs off"), ("BucketOwnerPreferred", "ACLs on, bucket owner preferred"),
    ("ObjectWriter", "ACLs on, the uploader owns each file"), (None, "ACLs on (never set)")])
def test_object_ownership_is_shown_as_it_is(bucket, ownership, value):
    bucket.put(ownership)
    shown = fact(bucket.page(), "Object ownership")
    assert shown["value"] == value and shown["details"]
    assert bucket.who()["object_ownership"] == ownership
    text = bucket.run("who", B)
    assert (f"Object ownership: {value}." in text) is (ownership != A.OFF)
    assert ("by an ACL of its own" in text) is (ownership != A.OFF)


def test_a_choice_s3_adds_later_is_shown_as_s3_names_it():
    assert A.ownership_words("SomethingNew")[0] == "SomethingNew" and A.acls_on("SomethingNew")


@pytest.mark.parametrize("uri,who", [(ALL_USERS, "anyone"), (ANY_ACCOUNT, "anyone with an AWS account")])
@pytest.mark.parametrize("ownership", ["ObjectWriter", "BucketOwnerPreferred", None])
def test_a_grant_to_everyone_is_said_plainly_everywhere(bucket, uri, who, ownership):
    bucket.put(ownership, group(uri, "READ", "WRITE"), OFF)
    doc = bucket.who()
    [entry] = acl_entries(doc)
    assert entry["public"] is True and entry["who"].startswith(who) and entry["access"] == "list, write"
    assert entry["principal"] == uri and "open to anyone" in entry["note"]
    assert R.is_open(doc) and doc["notes"][0].startswith("Something here is open to anyone")
    for text in (bucket.run("who", B), bucket.run("access", B)):
        assert f"{entry['who']} can list, write on the bucket" in text
    card = bucket.page("/who")
    assert card["status"] == "Open to anyone" and card["tone"] == "attention"
    for page in (bucket.page(), card, bucket.page("/access")):
        assert any(f["value"].startswith(who) and "list, write" in f["value"] for f in page["facts"]), page["facts"]
    assert "The bucket's ACL lets anyone in" in exposure(bucket)


def exposure(bucket):
    [entry] = [b for b in json.loads(bucket.run("check", "--json"))["buckets"] if b["bucket"] == B]
    return " ".join(c["line"] for c in E.checks(entry["exposure"]))


def test_a_grant_to_everyone_that_the_block_stops_is_named_but_not_called_open(bucket):
    bucket.put("ObjectWriter", group(ALL_USERS, "READ"), ON)
    doc = bucket.who()
    [entry] = acl_entries(doc)
    assert entry["public"] is True and "Block Public Access stops it" in entry["note"]
    assert not R.is_open(doc) and "ACL has a grant for everyone" in doc["notes"][0]
    assert bucket.page("/who")["status"] == "Closed to the public"


def test_blocking_new_public_acls_alone_does_not_stop_one_already_there(bucket):
    bucket.put("ObjectWriter", group(ALL_USERS, "READ"), {**OFF, "BlockPublicAcls": True, "RestrictPublicBuckets": True})
    assert R.is_open(bucket.who())
    bucket.put("ObjectWriter", group(ALL_USERS, "READ"), {**OFF, "IgnorePublicAcls": True})
    assert not R.is_open(bucket.who())


def test_an_old_acl_does_nothing_where_acls_are_off_and_is_not_asked_for(bucket, monkeypatch):
    bucket.put("BucketOwnerEnforced", group(ALL_USERS, "FULL_CONTROL"), OFF)
    doc = bucket.who()
    assert acl_entries(doc) == [] and not R.is_open(doc)
    assert "ACL" not in " ".join(doc["notes"]).replace("public ACLs", "")
    assert "Only this account" in exposure(bucket)

    class Never:
        def get_bucket_acl(self, **kw):
            raise AssertionError("asked for an ACL that does nothing")
    assert A.read_acl(Never(), B, ACCOUNT, {"object_ownership": A.OFF})["grants"] == []


def test_the_owners_own_grant_is_not_listed_and_another_account_is(bucket):
    bucket.put("BucketOwnerPreferred")
    assert acl_entries(bucket.who()) == [] and "Only this account" in exposure(bucket)
    bucket.put("BucketOwnerPreferred", account("FULL_CONTROL"))
    [entry] = acl_entries(bucket.who())
    assert entry["public"] is False and entry["principal"] == OTHER_ID
    assert entry["who"] == "another AWS account (canonical ID abababab…)"
    assert entry["access"] == "list, write, read the ACL, change the ACL"      # never "read": files have their own ACLs
    assert "can give themselves" in entry["note"]
    assert "1 other account let in by the bucket's ACL" in exposure(bucket)


def test_s3s_log_delivery_is_neither_public_nor_another_account(bucket):
    bucket.put("ObjectWriter", group(A.LOG_DELIVERY, "WRITE", "READ_ACP"))
    [entry] = acl_entries(bucket.who())
    assert (entry["who"], entry["public"], entry["access"]) == ("S3's log delivery service", False, "write, read the ACL")
    assert "Only this account" in exposure(bucket)


def test_odd_answers_are_read_without_a_crash():
    assert A.grants_of({}) == [] and A.grants_of({"Owner": None, "Grants": None}) == []
    found = A.grants_of({"Owner": {"ID": "me"}, "Grants": [
        {"Grantee": {"ID": "me"}, "Permission": "READ"}, {"Permission": "READ"}, {"Grantee": {"URI": A.GROUPS + "new/Group"}},
        {"Grantee": {"EmailAddress": "someone"}, "Permission": "NEW_ONE"}]})
    assert [(g["who"], g["public"]) for g in found] == [
        ("the S3 group Group", True), ("no one named", False), ("someone", False)]
    assert found[-1]["can"] == ["NEW_ONE"]


def test_an_acl_that_cannot_be_read_is_said_and_the_rest_still_shows(bucket, monkeypatch):
    bucket.put("ObjectWriter")
    found = describe(bucket.client, B, ACCOUNT)

    class Refused:
        def get_bucket_acl(self, **kw):
            e = Exception("Access Denied")
            e.response = {"Error": {"Code": "AccessDenied"}}
            raise e
    acl = A.read_acl(Refused(), B, ACCOUNT, found)
    doc = R.reach_from(found, B, REGION, S, None, acl)
    notes = " ".join(doc["notes"])
    assert "its ACL could not be read" in notes and "s3:GetBucketAcl" in notes
    assert "It may give access that is not listed" in notes
    assert "could not be read, so look at it first" in A.adopt_note(acl)


def test_adopt_names_who_loses_access_and_what_s3_asks_for_first(bucket):
    bucket.put("ObjectWriter", group(ALL_USERS, "READ") + account("WRITE"), OFF)
    bucket.forget()
    with pytest.raises(PlanRefused) as no:      # S3 would refuse it half-way
        plan_adopt(bucket.aws.s3, ACCOUNT, S, B, WANTED)
    assert no.value.problems["bucket"] == ("Its old-style permissions (ACLs) give anyone and another AWS account access. "
                                           "Remove that in AWS first, or pick Only its tags.")
    bucket.put("ObjectWriter")
    notes = plan_adopt(bucket.aws.s3, ACCOUNT, S, B, WANTED).notes
    assert "Old-style permissions (ACLs) are switched off. Access given only that way stops." in notes
    bucket.put("BucketOwnerEnforced")
    assert "Old-style permissions" not in " ".join(plan_adopt(bucket.aws.s3, ACCOUNT, S, B, WANTED).notes)


def test_exposure_kept_by_an_earlier_version_reads_as_before():
    old = {"public_off": [], "public_policy": False, "other_accounts": 0, "other_by_grant": 0, "tls_only": True,
           "encryption": "AES256", "kms_expected": False}
    assert all(c["ok"] for c in E.checks(old))
    own = {c["key"]: c for c in E.checks({**old, "public_policy": True, "public_acl": True})}["own_account"]
    assert own["line"] == "The policy and the bucket's ACL let anyone in" and not own["ok"]
