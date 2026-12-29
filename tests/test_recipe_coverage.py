"""Recipe compare coverage: verify.describe and verify.differences on
made-up bucket readings, each setting alone, settings missing and extra, the access-log prefix, and how check and
fix use the result. Offline: a hand-made S3 stand-in answers the read calls; no AWS, no network."""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest
from botocore.exceptions import ClientError

from conftest import ACCOUNT
from tidewater_s3.change import SETTING_CALLS, converge, plan_fix
from tidewater_s3.check import _one, check
from tidewater_s3.recipe import BucketRequest, build_plan, emptying, lifecycle_summary, tls_only_policy
from tidewater_s3.settings import from_dict
from tidewater_s3.verify import describe, differences, object_lock

KEY = "arn:aws:kms:us-east-1:111122223333:key/made-up-key"
OTHER_KEY = "arn:aws:kms:us-east-1:111122223333:key/another-made-up-key"
S = from_dict({"regions": ["us-east-1", "eu-west-1"], "kms_keys": {"us-east-1": KEY},
               "access_log_buckets": {"us-east-1": "made-up-logs"}})
NO_LOGS = from_dict({"regions": ["us-east-1"]})


def plan(sensitivity="internal", settings=S, **kw):
    return build_plan(BucketRequest("ana", "exports", "dev", sensitivity, 90, "us-east-1", **kw), settings, ACCOUNT)


def err(code):
    return ClientError({"Error": {"Code": code, "Message": "made up"}}, "Op")


class Readings:
    """A made-up bucket answering describe's read calls from a plan's put calls, with changes on top."""

    def __init__(self, p, change: dict[str, Any] | None = None):
        c = {x.operation: x.parameters for x in p.calls}
        self.bucket = p.bucket
        self.answers: dict[str, Any] = {
            "get_public_access_block": {"PublicAccessBlockConfiguration": copy.deepcopy(
                c["PutPublicAccessBlock"]["PublicAccessBlockConfiguration"])},
            "get_bucket_ownership_controls": {"OwnershipControls": copy.deepcopy(
                c["PutBucketOwnershipControls"]["OwnershipControls"])},
            "get_bucket_encryption": {"ServerSideEncryptionConfiguration": copy.deepcopy(
                c["PutBucketEncryption"]["ServerSideEncryptionConfiguration"])},
            "get_bucket_versioning": {"Status": "Enabled"},
            "get_bucket_lifecycle_configuration": {"Rules": copy.deepcopy(
                c["PutBucketLifecycleConfiguration"]["LifecycleConfiguration"]["Rules"])},
            "get_bucket_policy": {"Policy": c["PutBucketPolicy"]["Policy"]},
            "get_bucket_tagging": {"TagSet": copy.deepcopy(c["PutBucketTagging"]["Tagging"]["TagSet"])},
            "get_bucket_logging": ({"LoggingEnabled": dict(c["PutBucketLogging"]["BucketLoggingStatus"]["LoggingEnabled"])}
                                   if "PutBucketLogging" in c else {}),
            "get_object_lock_configuration": ({"ObjectLockConfiguration": copy.deepcopy(
                c["PutObjectLockConfiguration"]["ObjectLockConfiguration"])} if "PutObjectLockConfiguration" in c
                else err("ObjectLockConfigurationNotFoundError")),
        }
        self.answers.update(change or {})
        self.calls: list[str] = []

    def __getattr__(self, method):
        if not method.startswith("get_"):
            raise AttributeError(method)

        def call(**params):
            if method == "get_bucket_policy" and params == {"Bucket": "made-up-logs", "ExpectedBucketOwner": ACCOUNT}:
                from tidewater_s3.recipe import access_log_statement
                self.calls.append("log_policy")
                return {"Policy": json.dumps({"Statement": [access_log_statement("made-up-logs", ACCOUNT)]})}
            assert params == {"Bucket": self.bucket, "ExpectedBucketOwner": ACCOUNT}
            self.calls.append(method)
            answer = self.answers[method]
            if isinstance(answer, Exception):
                raise answer
            return copy.deepcopy(answer)
        return call


def found_for(p, change=None):
    return describe(Readings(p, change), p.bucket, ACCOUNT)


def settings_of(diffs):
    return [d["setting"] for d in diffs]


# ------------------------------------------------------------ as made: nothing differs

@pytest.mark.parametrize("sensitivity", ["public", "internal", "confidential", "restricted"])
def test_a_bucket_as_made_matches_its_recipe(sensitivity):
    p = plan(sensitivity)
    assert differences(p.expected, found_for(p)) == []


@pytest.mark.parametrize("kw", [{"folders": ("landing=7", "raw")}, {"transitions": ("INTELLIGENT_TIERING:0",)},
                                {"object_lock": "governance", "lock_days": 5},
                                {"old_version_days": 3, "upload_days": 2}])
def test_every_kind_of_recipe_matches_as_made(kw):
    p = plan(**kw)
    assert differences(p.expected, found_for(p)) == []


def test_kms_plan_expects_the_bucket_key_and_aes_does_not():
    assert plan("confidential").expected["bucket_key"] is True
    assert "bucket_key" not in plan("internal").expected


# ------------------------------------------------------------ each setting alone

PAB = "get_public_access_block"


@pytest.mark.parametrize("flag", ["BlockPublicAcls", "IgnorePublicAcls", "BlockPublicPolicy", "RestrictPublicBuckets"])
def test_each_public_access_flag_off_is_one_difference(flag):
    p = plan()
    conf = {**p.expected["public_access_block"], flag: False}
    diffs = differences(p.expected, found_for(p, {PAB: {"PublicAccessBlockConfiguration": conf}}))
    assert diffs == [{"setting": "public_access_block", "expected": p.expected["public_access_block"], "found": conf}]


def test_public_access_block_removed_reads_none():
    p = plan()
    found = found_for(p, {PAB: err("NoSuchPublicAccessBlockConfiguration")})
    assert found["public_access_block"] is None
    assert settings_of(differences(p.expected, found)) == ["public_access_block"]


@pytest.mark.parametrize("answer, shown", [
    ({"OwnershipControls": {"Rules": [{"ObjectOwnership": "BucketOwnerPreferred"}]}}, "BucketOwnerPreferred"),
    ({"OwnershipControls": {"Rules": [{"ObjectOwnership": "ObjectWriter"}]}}, "ObjectWriter"),
    ({"OwnershipControls": {"Rules": []}}, None),
    (err("OwnershipControlsNotFoundError"), None),
])
def test_ownership_other_than_enforced_differs(answer, shown):
    p = plan()
    diffs = differences(p.expected, found_for(p, {"get_bucket_ownership_controls": answer}))
    assert diffs == [{"setting": "object_ownership", "expected": "BucketOwnerEnforced", "found": shown}]


def enc(algorithm, key=None, bucket_key=None):
    default = {"SSEAlgorithm": algorithm, **({"KMSMasterKeyID": key} if key else {})}
    rule = {"ApplyServerSideEncryptionByDefault": default, **({"BucketKeyEnabled": bucket_key}
                                                              if bucket_key is not None else {})}
    return {"ServerSideEncryptionConfiguration": {"Rules": [rule]}}


@pytest.mark.parametrize("answer, shown", [
    (enc("aws:kms", KEY, True), {"algorithm": "aws:kms", "kms_key": KEY}),
    (enc("aws:kms", None), {"algorithm": "aws:kms", "kms_key": None}),
    (enc("aws:kms:dsse", KEY, True), {"algorithm": "aws:kms:dsse", "kms_key": KEY}),
    (err("ServerSideEncryptionConfigurationNotFoundError"), {"algorithm": None, "kms_key": None}),
])
def test_s3_managed_bucket_with_other_encryption_differs_once(answer, shown):
    p = plan("internal")
    diffs = differences(p.expected, found_for(p, {"get_bucket_encryption": answer}))
    assert diffs == [{"setting": "encryption", "expected": {"algorithm": "AES256", "kms_key": None}, "found": shown}]


@pytest.mark.parametrize("answer, shown", [
    (enc("AES256"), {"algorithm": "AES256", "kms_key": None}),
    (enc("aws:kms", OTHER_KEY, True), {"algorithm": "aws:kms", "kms_key": OTHER_KEY}),
    (enc("aws:kms", None, True), {"algorithm": "aws:kms", "kms_key": None}),
])
def test_kms_bucket_with_other_encryption_differs_once(answer, shown):
    """The Bucket Key is not a second difference while the encryption itself is wrong: putting it back sets both."""
    p = plan("confidential")
    diffs = differences(p.expected, found_for(p, {"get_bucket_encryption": answer}))
    assert diffs == [{"setting": "encryption", "expected": {"algorithm": "aws:kms", "kms_key": KEY}, "found": shown}]


@pytest.mark.parametrize("bucket_key", [False, None])
def test_kms_bucket_key_switched_off_differs(bucket_key):
    """Fixed: the recipe turns the Bucket Key on for KMS buckets, but a bucket with it off read as the recipe says."""
    p = plan("confidential")
    found = found_for(p, {"get_bucket_encryption": enc("aws:kms", KEY, bucket_key)})
    assert found["bucket_key"] is False
    assert differences(p.expected, found) == [{"setting": "bucket_key", "expected": True, "found": False}]


@pytest.mark.parametrize("answer", [{"Status": "Suspended"}, {}])
def test_versioning_not_enabled_differs(answer):
    p = plan()
    diffs = differences(p.expected, found_for(p, {"get_bucket_versioning": answer}))
    assert diffs == [{"setting": "versioning", "expected": "Enabled", "found": answer.get("Status")}]


# ------------------------------------------------------------ lifecycle

def rules_of(p):
    return copy.deepcopy(next(c for c in p.calls if c.operation == "PutBucketLifecycleConfiguration")
                         .parameters["LifecycleConfiguration"]["Rules"])


def lifecycle_diff(p, rules):
    return differences(p.expected, found_for(p, {"get_bucket_lifecycle_configuration": {"Rules": rules}}))


@pytest.mark.parametrize("rule_id, change", [
    ("expire-objects", {"Expiration": {"Days": 30}}),
    ("expire-objects", {"Status": "Disabled"}),
    ("expire-objects", {"Filter": {"Prefix": "landing/"}}),
    ("expire-objects", {"Expiration": {"Date": "2030-01-01T00:00:00Z"}}),
    ("expire-old-versions", {"NoncurrentVersionExpiration": {"NoncurrentDays": 365}}),
    ("expire-old-versions", {"Expiration": {}}),
    ("expire-old-versions", {"NoncurrentVersionExpiration": {"NoncurrentDays": 30, "NewerNoncurrentVersions": 5}}),
    ("expire-old-versions", {"NoncurrentVersionTransitions": [{"NoncurrentDays": 1, "StorageClass": "GLACIER"}]}),
    ("abort-unfinished-uploads", {"AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 30}}),
    ("abort-unfinished-uploads", {"Transitions": [{"Days": 0, "StorageClass": "GLACIER"}]}),
    ("expire-objects", {"Filter": {"And": {"Prefix": "", "ObjectSizeGreaterThan": 1024}}}),
])
def test_each_changed_lifecycle_field_is_a_difference(rule_id, change):
    p = plan()
    rules = rules_of(p)
    next(r for r in rules if r["ID"] == rule_id).update(change)
    assert settings_of(lifecycle_diff(p, rules)) == ["lifecycle"]


def test_a_missing_rule_an_extra_rule_or_no_lifecycle_differ():
    p = plan()
    assert settings_of(lifecycle_diff(p, rules_of(p)[1:])) == ["lifecycle"]
    extra = {"ID": "people-rule", "Status": "Enabled", "Filter": {"Prefix": "tmp/"}, "Expiration": {"Days": 1}}
    assert settings_of(lifecycle_diff(p, [*rules_of(p), extra])) == ["lifecycle"]
    found = found_for(p, {"get_bucket_lifecycle_configuration": err("NoSuchLifecycleConfiguration")})
    assert found["lifecycle"] == {}
    assert settings_of(differences(p.expected, found)) == ["lifecycle"]


def test_rule_order_and_fields_aws_adds_do_not_matter():
    p = plan(folders=("landing=7",), transitions=("STANDARD_IA:30",))
    rules = list(reversed(rules_of(p)))
    for r in rules:
        r["Filter"] = {"Prefix": r["Filter"]["Prefix"]}
        r.setdefault("Expiration", {})  # left out of the summary unless it has Days or delete markers
    assert lifecycle_diff(p, rules) == []


def test_whole_bucket_filter_empty_means_every_object():
    """Fixed: a rule for every object can come back as Filter {} (the S3 console's choice); it read as differing."""
    p = plan()
    rules = rules_of(p)
    for r in rules:
        r["Filter"] = {}
    assert lifecycle_diff(p, rules) == []
    assert lifecycle_summary([{"ID": "a", "Prefix": "old/"}])["a"]["prefix"] == "old/"  # pre-Filter rules
    assert lifecycle_summary([{"ID": "a"}])["a"]["prefix"] is None


def test_folder_expiry_and_storage_moves_are_compared():
    p = plan(folders=("landing=7",), transitions=("logs=STANDARD_IA:30",))
    rules = rules_of(p)
    next(r for r in rules if r["ID"] == "expire-folder:landing/")["Expiration"]["Days"] = 8
    assert settings_of(lifecycle_diff(p, rules)) == ["lifecycle"]
    rules = rules_of(p)
    next(r for r in rules if r["ID"] == "transition:logs")["Transitions"][0]["StorageClass"] = "GLACIER"
    assert settings_of(lifecycle_diff(p, rules)) == ["lifecycle"]


def test_emptying_expects_only_the_empty_rules():
    p = emptying(plan(), "2026-12-01")
    assert differences(p.expected, found_for(p)) == []
    normal = plan()
    found = found_for(normal, {"get_bucket_tagging": {"TagSet": [
        {"Key": k, "Value": v} for k, v in p.expected["tags"].items()]}})
    assert settings_of(differences(p.expected, found)) == ["lifecycle"]


# ------------------------------------------------------------ policy

def test_policy_changed_missing_or_extended_differs():
    p = plan()
    policy = tls_only_policy(p.bucket)
    looser = copy.deepcopy(policy)
    looser["Statement"][1]["Condition"]["NumericLessThan"]["s3:TlsVersion"] = "1.0"
    extended = copy.deepcopy(policy)
    extended["Statement"].append({"Sid": "People", "Effect": "Allow", "Principal": "*", "Action": "s3:GetObject",
                                  "Resource": f"arn:aws:s3:::{p.bucket}/*"})
    for answer in ({"Policy": json.dumps(looser)}, {"Policy": json.dumps(extended)}, err("NoSuchBucketPolicy"),
                   {"Policy": json.dumps({**policy, "Statement": policy["Statement"][:1]})}):
        assert settings_of(differences(p.expected, found_for(p, {"get_bucket_policy": answer}))) == ["policy"]


def test_policy_layout_does_not_matter():
    p = plan()
    spaced = json.dumps(tls_only_policy(p.bucket), indent=4, sort_keys=True)
    assert differences(p.expected, found_for(p, {"get_bucket_policy": {"Policy": spaced}})) == []


# ------------------------------------------------------------ tags: missing and extra

def tagset(tags):
    return {"get_bucket_tagging": {"TagSet": [{"Key": k, "Value": v} for k, v in tags.items()]}}


def test_each_missing_or_changed_recipe_tag_is_its_own_difference():
    p = plan(folders=("raw",))
    for key, want in p.expected["tags"].items():
        missing = {k: v for k, v in p.expected["tags"].items() if k != key}
        assert differences(p.expected, found_for(p, tagset(missing))) == [
            {"setting": f"tag {key}", "expected": want, "found": None}]
        changed = {**p.expected["tags"], key: want + "x"}
        assert differences(p.expected, found_for(p, tagset(changed))) == [
            {"setting": f"tag {key}", "expected": want, "found": want + "x"}]


def test_no_tags_at_all_lists_every_recipe_tag():
    p = plan()
    found = found_for(p, {"get_bucket_tagging": err("NoSuchTagSet")})
    assert found["tags"] == {}
    assert settings_of(differences(p.expected, found)) == [f"tag {k}" for k in sorted(p.expected["tags"])]


def test_peoples_extra_tags_are_theirs_but_an_extra_grant_tag_differs():
    p = plan()
    extra = {**p.expected["tags"], "CostCentre": "cc-1", "TwSomething": "x"}
    assert differences(p.expected, found_for(p, tagset(extra))) == []
    granted = {**p.expected["tags"], "TwGrant1": "bo read landing"}
    assert differences(p.expected, found_for(p, tagset(granted))) == [
        {"setting": "tag TwGrant1", "expected": None, "found": "bo read landing"}]


# ------------------------------------------------------------ access logging and its prefix

def test_logging_goes_to_the_regions_log_bucket_under_s3_and_the_bucket_name():
    p = plan()
    assert p.expected["logging"] == {"bucket": "made-up-logs", "prefix": f"s3/{p.bucket}/"}
    call = next(c for c in p.calls if c.operation == "PutBucketLogging").parameters
    assert call["BucketLoggingStatus"]["LoggingEnabled"] == {"TargetBucket": "made-up-logs",
                                                             "TargetPrefix": f"s3/{p.bucket}/"}


@pytest.mark.parametrize("enabled, shown", [
    (None, None),
    ({"TargetBucket": "other-logs", "TargetPrefix": "s3/{b}/"}, {"bucket": "other-logs", "prefix": "s3/{b}/"}),
    ({"TargetBucket": "made-up-logs", "TargetPrefix": "s3/{b}"}, {"bucket": "made-up-logs", "prefix": "s3/{b}"}),
    ({"TargetBucket": "made-up-logs", "TargetPrefix": ""}, {"bucket": "made-up-logs", "prefix": ""}),
    ({"TargetBucket": "made-up-logs"}, {"bucket": "made-up-logs", "prefix": ""}),
    ({"TargetBucket": "made-up-logs", "TargetPrefix": "s3/someone-else/"},
     {"bucket": "made-up-logs", "prefix": "s3/someone-else/"}),
    ({"TargetBucket": "made-up-logs", "TargetPrefix": "S3/{b}/"}, {"bucket": "made-up-logs", "prefix": "S3/{b}/"}),
])
def test_logging_off_elsewhere_or_under_another_prefix_differs(enabled, shown):
    p = plan()
    fill = (lambda d: {k: v.replace("{b}", p.bucket) for k, v in d.items()}) if enabled else (lambda d: d)
    answer = {"LoggingEnabled": fill(enabled)} if enabled else {}
    diffs = differences(p.expected, found_for(p, {"get_bucket_logging": answer}))
    assert diffs == [{"setting": "logging", "expected": p.expected["logging"],
                      "found": fill(shown) if shown else None}]


def test_logging_other_fields_do_not_matter():
    p = plan()
    answer = {"LoggingEnabled": {"TargetBucket": "made-up-logs", "TargetPrefix": f"s3/{p.bucket}/",
                                 "TargetObjectKeyFormat": {"SimplePrefix": {}}}}
    assert differences(p.expected, found_for(p, {"get_bucket_logging": answer})) == []


@pytest.mark.parametrize("answer", [{}, {"LoggingEnabled": {"TargetBucket": "peoples-logs", "TargetPrefix": "x/"}}])
def test_no_log_bucket_in_the_settings_leaves_logging_to_people(answer):
    p = plan(settings=NO_LOGS)
    assert p.expected["logging"] is None
    assert differences(p.expected, found_for(p, {"get_bucket_logging": answer})) == []


# ------------------------------------------------------------ object lock

def lock(mode, days, enabled="Enabled"):
    return {"ObjectLockConfiguration": {"ObjectLockEnabled": enabled,
                                        "Rule": {"DefaultRetention": {"Mode": mode, "Days": days}}}}


@pytest.mark.parametrize("answer, shown", [
    (lock("GOVERNANCE", 6), {"mode": "GOVERNANCE", "days": 6}),
    (lock("COMPLIANCE", 5), {"mode": "COMPLIANCE", "days": 5}),
    ({"ObjectLockConfiguration": {"ObjectLockEnabled": "Enabled"}}, {"mode": None, "days": None}),
    (err("ObjectLockConfigurationNotFoundError"), None),
])
def test_object_lock_other_than_planned_differs(answer, shown):
    p = plan(object_lock="governance", lock_days=5)
    diffs = differences(p.expected, found_for(p, {"get_object_lock_configuration": answer}))
    assert diffs == [{"setting": "object_lock", "expected": {"mode": "GOVERNANCE", "days": 5}, "found": shown}]


def test_object_lock_is_read_only_for_buckets_with_its_tag():
    p = plan()
    r = Readings(p)
    assert "object_lock" not in describe(r, p.bucket, ACCOUNT)
    assert "get_object_lock_configuration" not in r.calls
    assert object_lock(None) is None and object_lock({"ObjectLockConfiguration": {}}) is None


# ------------------------------------------------------------ missing and extra settings, failing reads

def test_a_reading_with_nothing_lists_every_expected_setting():
    p = plan("confidential", object_lock="governance", lock_days=5)
    want = [k if k != "tags" else None for k in p.expected]
    got = settings_of(differences(p.expected, {}))
    assert [s for s in got if not s.startswith("tag ")] == [k for k in want if k and k != "bucket_key"]
    assert len([s for s in got if s.startswith("tag ")]) == len(p.expected["tags"])


def test_settings_found_that_the_recipe_does_not_set_are_not_differences():
    p = plan()
    found = {**found_for(p), "notifications": {"queues": 1}, "cors": [{}], "bucket_key": False}
    assert differences(p.expected, found) == []


def test_a_read_that_fails_otherwise_is_raised_not_taken_as_missing():
    p = plan()
    for method in ("get_public_access_block", "get_bucket_versioning", "get_bucket_logging", "get_bucket_tagging"):
        with pytest.raises(ClientError):
            found_for(p, {method: err("AccessDenied")})


def test_describe_shape_is_the_expected_shape():
    for p in (plan(), plan("restricted", object_lock="compliance", lock_days=2)):
        assert set(found_for(p)) == set(p.expected)


# ------------------------------------------------------------ check uses the compare

def test_check_reports_each_difference_and_says_how_many():
    p = plan("confidential")
    r = Readings(p, {"get_bucket_versioning": {"Status": "Suspended"},
                     "get_bucket_encryption": enc("aws:kms", KEY, False)})
    entry, found = _one(r, p.bucket, "us-east-1", p.expected["tags"], ACCOUNT, S, kms_for=None)
    assert entry["status"] == "differs" and entry["message"] == "2 settings differ from the recipe."
    assert settings_of(entry["differences"]) == ["bucket_key", "versioning"]
    assert found["versioning"] == "Suspended"


def test_check_a_bucket_gone_between_listing_and_reading_is_missing():
    p = plan()
    r = Readings(p, {"get_public_access_block": err("NoSuchBucket")})
    entry, found = _one(r, p.bucket, "us-east-1", p.expected["tags"], ACCOUNT, S)
    assert found is None and entry["status"] == "missing" and entry["message"] == "The bucket is gone."
    assert entry["differences"] == []


def test_check_a_bucket_todays_settings_cannot_rebuild_is_unreadable():
    p = plan("confidential")
    no_key = from_dict({"regions": ["us-east-1"]})
    entry, found = _one(Readings(p), p.bucket, "us-east-1", p.expected["tags"], ACCOUNT, no_key)
    assert found is None and entry["status"] == "unreadable"
    assert entry["message"].startswith("Today's settings cannot rebuild its recipe (")


def test_check_a_bucket_being_emptied_says_so():
    p = emptying(plan(), "2026-12-01")
    entry, _ = _one(Readings(p), p.bucket, "us-east-1", p.expected["tags"], ACCOUNT, S)
    assert entry["status"] == "ok" and entry["emptying"] == "2026-12-01"
    assert entry["message"] == "As the recipe says. S3 is emptying it (since 2026-12-01); delete it once it is empty."


class Account:
    """One region's made-up S3: lists one bucket, then answers as Readings."""

    def __init__(self, readings):
        self.r = readings

    def list_buckets(self, **_):
        return {"Buckets": [{"Name": self.r.bucket, "BucketRegion": "us-east-1"}]}

    def __getattr__(self, method):
        return getattr(self.r, method)


def test_check_with_fix_plans_puts_back_only_what_differs():
    p = plan("confidential")
    r = Readings(p, {"get_bucket_encryption": enc("aws:kms", KEY, False),
                     "get_bucket_logging": {"LoggingEnabled": {"TargetBucket": "made-up-logs", "TargetPrefix": "s3/"}}})
    result = check(lambda region: Account(r), ACCOUNT, S, fix_plans=True)
    entry = result.buckets[0]
    assert settings_of(entry["differences"]) == ["bucket_key", "logging"]
    fix = result.plans[p.bucket]
    assert [c.operation for c in fix.calls] == ["PutBucketEncryption", "PutBucketLogging"]
    rule = fix.calls[0].parameters["ServerSideEncryptionConfiguration"]["Rules"][0]
    assert rule["BucketKeyEnabled"] is True
    assert fix.calls[1].parameters["BucketLoggingStatus"]["LoggingEnabled"]["TargetPrefix"] == f"s3/{p.bucket}/"


# ------------------------------------------------------------ fix: each difference, its one call

CHANGES = {
    "public_access_block": {PAB: err("NoSuchPublicAccessBlockConfiguration")},
    "object_ownership": {"get_bucket_ownership_controls": err("OwnershipControlsNotFoundError")},
    "encryption": {"get_bucket_encryption": enc("AES256")},
    "bucket_key": {"get_bucket_encryption": enc("aws:kms", KEY, False)},
    "versioning": {"get_bucket_versioning": {"Status": "Suspended"}},
    "lifecycle": {"get_bucket_lifecycle_configuration": err("NoSuchLifecycleConfiguration")},
    "policy": {"get_bucket_policy": err("NoSuchBucketPolicy")},
    "logging": {"get_bucket_logging": {}},
    "object_lock": {"get_object_lock_configuration": lock("GOVERNANCE", 9)},
}


@pytest.mark.parametrize("setting", sorted(CHANGES))
def test_fix_puts_back_each_setting_with_its_own_call_only(setting):
    p = plan("confidential", object_lock="governance", lock_days=5)
    found = found_for(p, CHANGES[setting])
    assert settings_of(differences(p.expected, found)) == [setting]
    client = Readings(p)
    fix = plan_fix(client, ACCOUNT, S, p.bucket, "us-east-1", found=found)
    assert client.calls.count("log_policy") == int(setting == "logging")
    assert [c.operation for c in fix.calls] == [SETTING_CALLS[setting]]


def test_fix_with_nothing_different_has_no_calls():
    p = plan("confidential")
    fix = plan_fix(None, ACCOUNT, S, p.bucket, "us-east-1", found=found_for(p))
    assert fix.calls == () and "Nothing to do" in " ".join(fix.notes)


def test_an_old_plan_without_the_bucket_key_converges_as_before():
    """Plans sealed before the Bucket Key was compared have no bucket_key; they ask for nothing new."""
    p = plan("confidential")
    old = type(p)(**{**p.__dict__, "expected": {k: v for k, v in p.expected.items() if k != "bucket_key"}})
    found = found_for(p, {"get_bucket_encryption": enc("aws:kms", KEY, False)})
    assert differences(old.expected, found) == []
    assert converge(old, found, "fix", found["tags"]).calls == ()
