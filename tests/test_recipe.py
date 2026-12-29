import json

import pytest
from conftest import ACCOUNT
from tidewater_s3.plan import ACCOUNT_PLACEHOLDER
from tidewater_s3.recipe import (
    BucketRequest,
    PlanRefused,
    build_plan,
    name_problem,
    parse_retention,
    request_from_tags,
)
from tidewater_s3.settings import Settings, from_dict

KEY_EU = "arn:aws:kms:eu-west-1:111122223333:key/eu"
KEY_US = "arn:aws:kms:us-east-1:111122223333:key/us"
REQ = BucketRequest(owner="sales", purpose="exports", environment="dev", sensitivity="internal", retention_days=90)


def ops(plan):
    return [c.operation for c in plan.calls]


def test_the_standard_calls_in_order():
    plan = build_plan(REQ, Settings(), ACCOUNT)
    assert plan.bucket == "sales-dev-use1-ab12"
    assert ops(plan) == ["CreateBucket", "PutPublicAccessBlock", "PutBucketOwnershipControls", "PutBucketEncryption",
                         "PutBucketVersioning", "PutBucketLifecycleConfiguration", "PutBucketPolicy",
                         "PutBucketTagging"]
    create = plan.calls[0].parameters
    assert "CreateBucketConfiguration" not in create  # us-east-1 takes no LocationConstraint
    assert create["ObjectOwnership"] == "BucketOwnerEnforced"
    for c in plan.calls[1:]:
        assert c.parameters["ExpectedBucketOwner"] == ACCOUNT
    assert all(plan.calls[1].parameters["PublicAccessBlockConfiguration"].values())
    assert plan.calls[3].parameters["ServerSideEncryptionConfiguration"]["Rules"][0][
        "ApplyServerSideEncryptionByDefault"] == {"SSEAlgorithm": "AES256"}
    assert any("Access logging is left out" in n for n in plan.notes)


def test_tls_policy_denies_plain_and_old_tls():
    plan = build_plan(REQ, Settings(), ACCOUNT)
    policy = json.loads(plan.calls[6].parameters["Policy"])
    conds = [s["Condition"] for s in policy["Statement"]]
    assert {"Bool": {"aws:SecureTransport": "false"}} in conds
    assert {"NumericLessThan": {"s3:TlsVersion": "1.2"}} in conds
    assert all(s["Effect"] == "Deny" for s in policy["Statement"])
    assert plan.expected["policy"] == policy


def test_other_region_gets_location_constraint_kms_and_logging():
    s = from_dict({"regions": ["us-east-1", "eu-west-1"], "kms_keys": {"eu-west-1": KEY_EU},
                   "access_log_buckets": {"eu-west-1": "my-logs-eu"}})
    req = BucketRequest("sales", "exports", "prod", "confidential", 365, "eu-west-1")
    plan = build_plan(req, s, ACCOUNT)
    assert plan.region == "eu-west-1"
    assert plan.calls[0].parameters["CreateBucketConfiguration"] == {"LocationConstraint": "eu-west-1"}
    rule = plan.calls[3].parameters["ServerSideEncryptionConfiguration"]["Rules"][0]
    assert rule["ApplyServerSideEncryptionByDefault"] == {"SSEAlgorithm": "aws:kms", "KMSMasterKeyID": KEY_EU}
    assert rule["BucketKeyEnabled"] is True
    assert ops(plan)[-1] == "PutBucketLogging"
    assert plan.expected["logging"] == {"bucket": "my-logs-eu", "prefix": f"s3/{plan.bucket}/"}


def test_kms_sensitivity_without_a_key_in_the_region_is_refused_never_weakened():
    s = from_dict({"regions": ["us-east-1", "eu-west-1"], "kms_keys": {"us-east-1": KEY_US}})
    with pytest.raises(PlanRefused) as e:
        build_plan(BucketRequest("sales", "exports", "dev", "restricted", 30, "eu-west-1"), s, ACCOUNT)
    assert "encryption key in eu-west-1" in e.value.problems["sensitivity"]


def test_every_problem_is_listed_at_once():
    with pytest.raises(PlanRefused) as e:
        build_plan(BucketRequest("Sales!", "x", "staging", "secret", 0, "mars-1"), Settings(), ACCOUNT)
    assert set(e.value.problems) == {"owner", "purpose", "environment", "sensitivity", "retention_days", "region"}


def test_region_must_be_in_service():
    with pytest.raises(PlanRefused, match="not a region in service"):
        build_plan(BucketRequest("sales", "exports", "dev", "internal", 30, "eu-west-1"), Settings(), ACCOUNT)


def test_without_account_the_placeholder_is_used_and_the_length_still_checked():
    plan = build_plan(REQ, Settings(), None)
    assert not plan.account_known and plan.bucket == "sales-dev-use1-ab12"
    assert plan.calls[1].parameters["ExpectedBucketOwner"] == ACCOUNT_PLACEHOLDER
    older = {"name_pattern": "{environment}-{owner}-{purpose}-{account}-{region}"}   # an older pattern still works
    assert ACCOUNT_PLACEHOLDER in build_plan(REQ, from_dict(older), None).bucket
    long = BucketRequest("a" * 20, "b" * 20, "prod", "internal", 30, "ap-southeast-2")
    with pytest.raises(PlanRefused, match="over S3's 63-character limit"):
        build_plan(long, from_dict({"regions": ["ap-southeast-2"], **older}), None)


def test_name_rules():
    assert name_problem("ok-name-1", True) is None
    assert "S3 keeps" in name_problem("xn--abc", True)
    assert "S3 keeps" in name_problem("abc-s3alias", True)
    assert name_problem("a" * 64, True)


def test_reserved_names_and_pattern_setting():
    s = from_dict({"name_pattern": "acme-{owner}-{purpose}-{account}", "reserved_names": [f"acme-sales-exports-{ACCOUNT}"]})
    with pytest.raises(PlanRefused, match="reserved"):
        build_plan(REQ, s, ACCOUNT)
    assert build_plan(BucketRequest("sales", "logs", "dev", "public", 5), s, ACCOUNT).bucket == f"acme-sales-logs-{ACCOUNT}"


def test_retention_presets_and_whole_numbers():
    s = Settings()
    assert parse_retention("standard", s) == 365
    assert parse_retention(" 42 ", s) == 42
    assert parse_retention(7, s) == 7
    for bad in ("1.5", "-3", True, 2.0, "forever"):
        with pytest.raises(PlanRefused):
            parse_retention(bad, s)


def test_lifecycle_uses_settings_and_tags_are_the_record():
    s = from_dict({"old_version_days": 14, "unfinished_upload_days": 3, "extra_tags": {"Project": "demo"}})
    plan = build_plan(REQ, s, ACCOUNT)
    life = plan.expected["lifecycle"]
    assert life["expire-objects"]["expire_days"] == 90
    assert life["expire-old-versions"]["old_version_days"] == 14
    assert life["abort-unfinished-uploads"]["unfinished_upload_days"] == 3
    tags = plan.expected["tags"]
    assert tags["ManagedBy"] == "tidewater-s3" and tags["Project"] == "demo" and tags["RetentionDays"] == "90"
    back = request_from_tags(tags, "us-east-1")
    assert back == BucketRequest("sales", "exports", "dev", "internal", 90, "us-east-1", scope="personal")
    assert request_from_tags({"ManagedBy": "tidewater-buckets"}, "us-east-1") is None


def test_kms_everywhere_requires_regional_key_even_for_internal():
    from tidewater_s3.settings import region_table
    s = from_dict({"kms_everywhere": True})
    assert not region_table(s)[0]["sensitivities"]
    with pytest.raises(PlanRefused):
        build_plan(REQ, s)
    s = from_dict({"kms_keys": {"us-east-1": KEY_US}}, base=s)
    for name in (None, "existing-bucket"):
        plan = build_plan(REQ, s, ACCOUNT, name=name)
        assert plan.expected["encryption"]["kms_key"] == KEY_US


def test_regional_names_and_offline_resolution():
    s = from_dict({"account_regional_names": True})
    suffix = f"-{ACCOUNT}-us-east-1-an"
    offline = build_plan(REQ, s).with_account(ACCOUNT)
    assert offline.bucket == "sales-dev-use1-ab12" + suffix
    assert offline.calls[0].parameters["BucketNamespace"] == "account-regional"
    for chosen in ("example-project", "example-project" + suffix):
        assert build_plan(REQ, s, ACCOUNT, chosen_name=chosen).bucket == "example-project" + suffix
    assert build_plan(REQ, s, ACCOUNT, name="existing-bucket").bucket == "existing-bucket"
    for bad in ("x" * 40, "wrong-region-an"):
        with pytest.raises(PlanRefused):
            build_plan(REQ, s, ACCOUNT, chosen_name=bad)
    with pytest.raises(PlanRefused):
        build_plan(REQ, Settings(), ACCOUNT, chosen_name="example-project" + suffix)
