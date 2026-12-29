"""Regional setup through to bucket encryption, using only the in-memory setup service."""

import pytest
from botocore.exceptions import ClientError

from test_setup_coverage import ACCOUNT, FakeAws, REGIONS, _Client
from tidewater_s3.recipe import BucketRequest, PlanRefused, build_plan
from tidewater_s3.settings import SettingsError, from_dict
from tidewater_s3.setup import apply_setup, plan_setup

EAST, WEST = REGIONS
ALIAS = "alias/team/archive"


def arn(region, resource):
    return f"arn:aws:kms:{region}:{ACCOUNT}:{resource}"


def bucket(settings, sensitivity, region):
    return build_plan(BucketRequest("team", "archive", "dev", sensitivity, 90, region), settings, ACCOUNT)


@pytest.mark.parametrize("existing", ["key/example", ALIAS])
@pytest.mark.parametrize("region", REGIONS)
@pytest.mark.parametrize("sensitivity", ["public", "internal", "confidential", "restricted"])
@pytest.mark.parametrize("everywhere", [False, True])
def test_setup_to_bucket(existing, region, sensitivity, everywhere):
    aws = FakeAws()
    config = {"regions": [EAST, WEST, WEST, "*"], "kms_alias": ALIAS,
              "kms_keys": {EAST: arn(EAST, existing)}, "kms_everywhere": everywhere}
    settings = from_dict(config)
    plan = plan_setup(settings, aws.client, ACCOUNT, kms=True)
    assert not aws.made
    assert [(c.region, c.operation) for c in plan.calls if c.service == "kms"] == [
        (WEST, "CreateKey"), (WEST, "EnableKeyRotation"), (WEST, "CreateAlias")]
    assert plan.settings_lines["kms_keys"] == {EAST: arn(EAST, existing), WEST: arn(WEST, ALIAS)}     # the whole line
    assert apply_setup(plan, aws.client, ACCOUNT).status == "done"
    assert aws.aliases == {WEST: {ALIAS: aws.keys[WEST][0]}}
    retry = plan_setup(settings, aws.client, ACCOUNT, kms=True)
    assert not retry.calls
    assert retry.settings_lines["kms_keys"] == plan.settings_lines["kms_keys"]

    keys = {**config["kms_keys"], **plan.settings_lines["kms_keys"]}
    result = bucket(from_dict({**config, "kms_keys": keys}), sensitivity, region)
    [put] = [c.parameters for c in result.calls if c.operation == "PutBucketEncryption"]
    required = everywhere or sensitivity in ("confidential", "restricted")
    default = {"SSEAlgorithm": "AES256"}
    if required:
        default = {"SSEAlgorithm": "aws:kms", "KMSMasterKeyID": keys[region]}
    rule = {"ApplyServerSideEncryptionByDefault": default}
    if required:
        rule["BucketKeyEnabled"] = True
    assert put == {"Bucket": result.bucket, "ExpectedBucketOwner": ACCOUNT,
                   "ServerSideEncryptionConfiguration": {"Rules": [rule]}}
    assert result.expected["encryption"] == {"algorithm": default["SSEAlgorithm"],
                                             "kms_key": default.get("KMSMasterKeyID")}
    assert result.expected.get("bucket_key") == (True if required else None)


@pytest.mark.parametrize("resource", ["alias/aws/s3", "alias/aws/example", "key/a/b", "alias/" + "x" * 251])
def test_invalid_customer_key(resource):
    with pytest.raises(SettingsError, match="kms_keys"):
        from_dict({"kms_keys": {EAST: arn(EAST, resource)}})


@pytest.mark.parametrize("sensitivity", ["public", "internal", "confidential", "restricted"])
def test_no_fallback_in_unlisted_region(sensitivity):
    settings = from_dict({"regions": [EAST, "*"], "kms_everywhere": True,
                          "kms_keys": {EAST: arn(EAST, ALIAS)}})
    with pytest.raises(PlanRefused) as refusal:
        bucket(settings, sensitivity, WEST)
    assert WEST in refusal.value.problems["sensitivity"]


@pytest.mark.parametrize("markers", [[None], [""], ["a", "a"], ["a", "b", "a"]])
def test_incomplete_listing_cannot_justify_a_new_key(monkeypatch, markers):
    pages = iter(markers)

    def listing(self, **kwargs):
        return {"Truncated": True, "NextMarker": next(pages)}

    monkeypatch.setattr(_Client, "_kms_list_aliases", listing)
    with pytest.raises(ValueError, match="KMS aliases"):
        plan_setup(from_dict({}), FakeAws().client, ACCOUNT, kms=True)


def test_configured_key_skips_even_a_refused_lookup():
    aws = FakeAws()
    aws.fail["kms", "list_aliases"] = "AccessDenied"
    settings = from_dict({"kms_keys": {EAST: arn(EAST, ALIAS)}})
    assert "kms_keys" not in plan_setup(settings, aws.client, ACCOUNT, kms=True).settings_lines
    with pytest.raises(ClientError, match="AccessDenied"):
        plan_setup(from_dict({}), aws.client, ACCOUNT, kms=True)
    assert not aws.made


@pytest.mark.parametrize("method", ["enable_key_rotation", "create_alias"])
def test_partial_setup_warns_before_retry(method):
    aws = FakeAws()
    aws.fail["kms", method] = "AccessDenied"
    result = apply_setup(plan_setup(from_dict({"regions": REGIONS}), aws.client, ACCOUNT, kms=True),
                         aws.client, ACCOUNT)
    assert result.status == "failed"
    assert "missing a permission" in result.message and "another key" in result.message
    assert list(aws.keys) == [EAST] and not aws.aliases
