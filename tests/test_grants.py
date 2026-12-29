import json
from dataclasses import replace

import pytest
from conftest import ACCOUNT, owner, stub_calls, stub_describe
from tidewater_s3.apply import apply_plan
from tidewater_s3.change import plan_change
from tidewater_s3.check import check
from tidewater_s3.grants import Grant, key_spec, plan_access
from tidewater_s3.plan import Plan
from tidewater_s3.recipe import BucketRequest, PlanRefused, build_plan
from tidewater_s3.settings import from_dict, SettingsError
from tidewater_s3.setup import role_policy

REGION = "us-east-1"
KEY = f"arn:aws:kms:{REGION}:{ACCOUNT}:key/example"
S = from_dict({"kms_keys": {REGION: KEY}})
ROLE = f"arn:aws:iam::{ACCOUNT}:role/team/example"
OTHER = "9" * 12


def recipe(level="internal"):
    return build_plan(BucketRequest("sales", "reports", "dev", level, 90, REGION), S, ACCOUNT)


def snapshot(plan):
    return {"get_bucket_policy": {"Policy": json.dumps(plan.expected["policy"])},
            "get_bucket_tagging": {"TagSet": [{"Key": k, "Value": v} for k, v in plan.expected["tags"].items()]}}


def read(aws, base, plan):
    aws.stub().add_response("get_bucket_location", {}, owner(base))
    stub_describe(aws.stub(), base, change=snapshot(plan))


TODAY_WRITE = ["s3:PutObject", "s3:DeleteObject", "s3:AbortMultipartUpload"]


@pytest.mark.parametrize("mode,saved,actions,lists", [
    # A grant made before the levels of 2026-12-23, by its saved word: exactly the rights it had
    # (these three lines held "read", "write" and "read-write" as typed until then).
    ("read", True, "s3:GetObject", False), ("write", True, "s3:PutObject", False),
    ("read-write", True, ["s3:GetObject", "s3:PutObject"], False),
    # The levels as typed today: Read lists, Write deletes, Read/write does both; the list only in the folder.
    ("read", False, "s3:GetObject", True), ("write", False, TODAY_WRITE, False),
    ("read-write", False, ["s3:GetObject", *TODAY_WRITE], True)])
def test_round_trip(aws, mode, saved, actions, lists):
    base = recipe()
    read(aws, base, base)
    plan = plan_access(aws.s3, ACCOUNT, S, base.bucket, ROLE, mode, "data/in", as_saved=saved)
    statements = plan.expected["policy"]["Statement"]
    n = 2 if lists else 1
    assert statements[:-n] == base.expected["policy"]["Statement"]
    assert statements[-n]["Action"] == actions
    assert statements[-n]["Resource"] == f"arn:aws:s3:::{base.bucket}/data/in/*"
    if lists:
        assert statements[-1]["Action"] == ["s3:ListBucket"] and statements[-1]["Resource"] == f"arn:aws:s3:::{base.bucket}"
        assert statements[-1]["Condition"] == {"StringLike": {"s3:prefix": ["data/in/", "data/in/*"]}}
    assert "s3:DeleteObjectVersion" not in json.dumps(statements)
    read(aws, base, base)
    stub_calls(aws.stub(), plan)
    stub_describe(aws.stub(), base, change=snapshot(plan))
    assert apply_plan(Plan.from_dict(plan.to_dict()), aws.s3(REGION), ACCOUNT).ok
    read(aws, base, plan)
    assert not plan_access(aws.s3, ACCOUNT, S, base.bucket, ROLE, mode, "data/in/", as_saved=saved).calls
    read(aws, base, plan)
    assert not plan_change(aws.s3, ACCOUNT, S, base.bucket).calls
    read(aws, base, plan)
    revoke = plan_access(aws.s3, ACCOUNT, S, base.bucket, ROLE, mode, "data/in", True, as_saved=saved)
    assert revoke.expected["policy"] == base.expected["policy"]
    assert revoke.expected["tags"] == base.expected["tags"]
    read(aws, base, base)
    assert apply_plan(revoke, aws.s3(REGION), ACCOUNT).status == "refused"
    aws.stub().assert_no_pending_responses()


def test_external_and_user(aws):
    base = recipe()
    allowed = from_dict({"grant_accounts": [OTHER]})
    for principal in (OTHER, f"arn:aws:iam::{OTHER}:user/example"):
        read(aws, base, base)
        with pytest.raises(PlanRefused):
            plan_access(aws.s3, ACCOUNT, S, base.bucket, principal, "read")
        read(aws, base, base)
        plan = plan_access(aws.s3, ACCOUNT, allowed, base.bucket, principal, "read")
        # Read lists file names for every kind of grantee now, so the objects' statement is followed by the list's.
        assert plan.expected["policy"]["Statement"][-2]["Resource"].endswith("/*")
        assert plan.expected["policy"]["Statement"][-1]["Action"] == ["s3:ListBucket", "s3:GetBucketLocation"]
        read(aws, base, base)
        assert apply_plan(plan, aws.s3(REGION), ACCOUNT, settings=S).status == "refused"
    with pytest.raises(SettingsError):
        from_dict({"grant_accounts": ["*"]})


@pytest.mark.parametrize("principal,folder", [("*", ""), (ROLE + "*", ""), (ROLE, "/"), (ROLE, "a/../b"),
                                              (ROLE, "a?"), (ROLE, "a/*"), (ROLE, "${aws:username}")])
def test_invalid(principal, folder):
    with pytest.raises(PlanRefused):
        Grant.parse(principal, "read", folder)


def test_nightly_rebuilds_missing_statement(aws):
    base = recipe()
    read(aws, base, base)
    plan = plan_access(aws.s3, ACCOUNT, S, base.bucket, ROLE, "read")
    stub = aws.stub()
    stub.add_response("list_buckets", {"Buckets": [{"Name": base.bucket, "BucketRegion": REGION}]})
    tags = snapshot(plan)["get_bucket_tagging"]
    stub.add_response("get_bucket_tagging", tags)
    stub_describe(stub, base, change={"get_bucket_tagging": tags})
    result = check(aws.s3, ACCOUNT, S, fix_plans=True)
    assert [d["setting"] for d in result.buckets[0]["differences"]] == ["policy"]
    assert result.plans[base.bucket].expected["policy"] == plan.expected["policy"]


@pytest.mark.parametrize("word,saved", [("read-write", True), ("rw", False)])
def test_key_grant_and_revoke(aws, word, saved):
    """word: the grant's saved word. An older Read/write (read-write) and today's (rw) get the same two key operations."""
    base = recipe("confidential")
    kms = aws.stubber("kms", REGION)
    spec = key_spec(base.bucket, Grant.parse(ROLE, word))
    assert spec["Operations"] == ["Decrypt", "GenerateDataKey"]
    ident = "a" * 64

    def client(region):
        return aws.client("kms", region)

    def listed(present):
        entries = [{**spec, "GrantId": ident}] if present else []
        kms.add_response("list_grants", {"Grants": entries}, {"KeyId": KEY})

    current = base
    for revoke in (False, True):
        read(aws, base, current)
        listed(revoke)
        plan = plan_access(aws.s3, ACCOUNT, S, base.bucket, ROLE, "read-write", revoke=revoke, kms_for=client,
                           as_saved=saved)
        assert plan.request["mode"] == word
        read(aws, base, current)
        listed(revoke)
        if revoke:
            kms.add_response("revoke_grant", {}, {"KeyId": KEY, "GrantId": ident})
        else:
            kms.add_response("create_grant", {"GrantId": ident}, {"KeyId": KEY, **spec})
        stub_calls(aws.stub(), replace(plan, calls=tuple(c for c in plan.calls if c.service == "s3")))
        stub_describe(aws.stub(), base, change=snapshot(plan))
        listed(not revoke)
        assert apply_plan(plan, aws.s3(REGION), ACCOUNT, kms_for=client, settings=S).ok
        current = plan
    kms.assert_no_pending_responses()
    assert all(s["Resource"] == KEY for s in role_policy(S)["Statement"] if "kms:CreateGrant" in s["Action"])


def test_admin_for_a_role_on_a_bucket_with_its_own_key(aws):
    """Admin for a role or single user on a bucket with its own KMS key is planned (it stopped with KeyError: key_spec
    had no entry for admin), applied and taken back; the key grant is Decrypt and GenerateDataKey, as Read/write's, the
    two operations the setup file's role may hand out, and never more."""
    base = recipe("confidential")
    kms = aws.stubber("kms", REGION)
    spec = key_spec(base.bucket, Grant.parse(ROLE, "admin"))
    assert spec["Operations"] == ["Decrypt", "GenerateDataKey"]
    assert spec["Constraints"] == {"EncryptionContextSubset": {"aws:s3:arn": f"arn:aws:s3:::{base.bucket}"}}
    allowed = next(s for s in role_policy(S)["Statement"] if "kms:CreateGrant" in s["Action"])
    assert set(spec["Operations"]) <= set(allowed["Condition"]["ForAllValues:StringEquals"]["kms:GrantOperations"])
    ident = "b" * 64

    def client(region):
        return aws.client("kms", region)

    def listed(present):
        kms.add_response("list_grants", {"Grants": [{**spec, "GrantId": ident}] if present else []}, {"KeyId": KEY})

    current = base
    for revoke in (False, True):
        read(aws, base, current)
        listed(revoke)
        plan = plan_access(aws.s3, ACCOUNT, S, base.bucket, ROLE, "admin", revoke=revoke, kms_for=client)
        assert [c.operation for c in plan.calls if c.service == "kms"] == ["RevokeGrant" if revoke else "CreateGrant"]
        read(aws, base, current)
        listed(revoke)
        if revoke:
            kms.add_response("revoke_grant", {}, {"KeyId": KEY, "GrantId": ident})
        else:
            kms.add_response("create_grant", {"GrantId": ident}, {"KeyId": KEY, **spec})
        stub_calls(aws.stub(), replace(plan, calls=tuple(c for c in plan.calls if c.service == "s3")))
        stub_describe(aws.stub(), base, change=snapshot(plan))
        listed(not revoke)
        assert apply_plan(plan, aws.s3(REGION), ACCOUNT, kms_for=client, settings=S).ok
        current = plan
    kms.assert_no_pending_responses()
    aws.stub().assert_no_pending_responses()


def test_cli_save_and_apply(aws, tmp_path):
    import io
    from tidewater_s3 import cli

    base = recipe()
    path = str(tmp_path / "access.json")
    read(aws, base, base)
    assert cli.main(["grant", base.bucket, ROLE, "write", "--plan-file", path], aws=aws, out=io.StringIO()) == 0
    plan = Plan.read(path)
    read(aws, base, base)
    stub_calls(aws.stub(), plan)
    stub_describe(aws.stub(), base, change=snapshot(plan))
    assert cli.main(["apply", path], aws=aws, out=io.StringIO()) == 0


def test_nightly_missing_key_grant(aws):
    base = recipe("confidential")
    stub = aws.stub()
    read(aws, base, base)
    kms = aws.stubber("kms", REGION)
    for _ in range(2):
        kms.add_response("list_grants", {"Grants": []}, {"KeyId": KEY})

    def client(region):
        return aws.client("kms", region)

    plan = plan_access(aws.s3, ACCOUNT, S, base.bucket, ROLE, "read", kms_for=client)
    stub.add_response("list_buckets", {"Buckets": [{"Name": base.bucket, "BucketRegion": REGION}]})
    stub.add_response("get_bucket_tagging", snapshot(plan)["get_bucket_tagging"])
    stub_describe(stub, base, change=snapshot(plan))
    result = check(aws.s3, ACCOUNT, S, fix_plans=True, kms_for=client)
    assert not result.clean and not result.plans
    assert [d["setting"] for d in result.buckets[0]["differences"]] == ["KMS grants"]
