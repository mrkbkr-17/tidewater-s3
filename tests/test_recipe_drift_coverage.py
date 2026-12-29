"""Recipe drift repair plans coverage: the plans that put a managed bucket back as its recipe says (plan_fix,
check --fix-plan, the console's Repair), on sample mode's made-up account with a fake AWS that keeps every call and
fails chosen ones: one setting off (each kind), many off at once, people's tags, a bucket gone (before the plan, between
plan and apply), moved, of another account, changed again since the plan, refusals (no readable recipe, a recipe
today's settings cannot rebuild, not managed here, grants and encryption), partial failures and plan files. boto3 and
the network fail the tests; no AWS calls."""

from __future__ import annotations

import io
import json
from dataclasses import replace

import pytest
from test_change_coverage import (  # noqa: F401
    EMPTYING,
    EU,
    GRANTED,
    SIMPLE,
    UNMANAGED,
    Faulty,
    no_aws,
    sample,
    set_tags,
    tags_of,
)
from tidewater_toolkit.plan import PlanError
from tidewater_toolkit.serve import Person

from tidewater_s3.apply import apply_plan
from tidewater_s3.change import plan_fix
from tidewater_s3.check import check
from tidewater_s3.cli import EXIT_OK, main
from tidewater_s3.plan import Call, Plan
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.sample import SampleError
from tidewater_s3.verify import describe, differences, error_code

KMS = "ledger-prod-use1-f2a8"
ORDER = ["PutPublicAccessBlock", "PutBucketOwnershipControls", "PutBucketEncryption", "PutBucketVersioning",
         "PutBucketLifecycleConfiguration", "PutBucketPolicy", "PutBucketLogging", "PutBucketTagging"]


@pytest.fixture
def aws(sample):
    return Faulty(sample.aws)


@pytest.fixture
def account(sample):
    return sample.aws.account_id()


@pytest.fixture
def S(sample):
    return sample.settings


def cfg(aws, bucket=SIMPLE):
    return aws.world.buckets[bucket]["config"]


def region_of(aws, bucket):
    return aws.world.buckets[bucket]["region"]


def fix(aws, account, S, bucket=SIMPLE):
    return plan_fix(aws.s3(region_of(aws, bucket)), account, S, bucket, region_of(aws, bucket))


def ops(plan):
    return [c.operation for c in plan.calls]


def apply(plan, aws, account, S, **kw):
    return apply_plan(plan, aws.s3(plan.region), account, settings=S, sleep=lambda s: None,
                      target_for=lambda service, r: aws.client(service, r),
                      kms_for=lambda r: aws.client("kms", r), **kw)


def now(aws, account, bucket=SIMPLE):
    return describe(aws.s3(region_of(aws, bucket)), bucket, account)


def drift_left(aws, account, S, bucket=SIMPLE):
    return fix(aws, account, S, bucket).calls


# One setting off at a time: how it is changed by hand, and the one call that puts it back.
def _pab(c):
    c["pab"] = {"BlockPublicAcls": True, "IgnorePublicAcls": True, "BlockPublicPolicy": False,
                "RestrictPublicBuckets": True}


def _pab_gone(c):
    c.pop("pab", None)


def _ownership(c):
    c["ownership"] = {"Rules": [{"ObjectOwnership": "ObjectWriter"}]}


def _ownership_gone(c):
    c.pop("ownership", None)


def _encryption_kms(c):
    c["encryption"] = {"Rules": [{"ApplyServerSideEncryptionByDefault": {
        "SSEAlgorithm": "aws:kms", "KMSMasterKeyID": "arn:aws:kms:us-east-1:111122223333:key/made-up"}}]}


def _encryption_gone(c):
    c.pop("encryption", None)


def _versioning(c):
    c["versioning"] = {"Status": "Suspended"}


def _lifecycle_days(c):
    rules = json.loads(json.dumps(c["lifecycle"]))
    for r in rules["Rules"]:
        if r.get("Expiration", {}).get("Days"):
            r["Expiration"]["Days"] = 3650
    c["lifecycle"] = rules


def _lifecycle_gone(c):
    c.pop("lifecycle", None)


def _policy_gone(c):
    c.pop("policy", None)


def _policy_cut(c):
    c["policy"] = json.dumps({"Version": "2012-10-17", "Statement": json.loads(c["policy"])["Statement"][:1]})


def _logging_off(c):
    c["logging"] = {}


def _logging_elsewhere(c):
    c["logging"] = {"LoggingEnabled": {"TargetBucket": "made-up-other-logs", "TargetPrefix": "x/"}}


ONE_OFF = {
    "public access block switch": (_pab, "PutPublicAccessBlock"),
    "public access block removed": (_pab_gone, "PutPublicAccessBlock"),
    "ownership": (_ownership, "PutBucketOwnershipControls"),
    "ownership removed": (_ownership_gone, "PutBucketOwnershipControls"),
    "encryption to KMS": (_encryption_kms, "PutBucketEncryption"),
    "encryption removed": (_encryption_gone, "PutBucketEncryption"),
    "versioning suspended": (_versioning, "PutBucketVersioning"),
    "lifecycle days": (_lifecycle_days, "PutBucketLifecycleConfiguration"),
    "lifecycle removed": (_lifecycle_gone, "PutBucketLifecycleConfiguration"),
    "policy removed": (_policy_gone, "PutBucketPolicy"),
    "policy cut": (_policy_cut, "PutBucketPolicy"),
    "logging off": (_logging_off, "PutBucketLogging"),
    "logging elsewhere": (_logging_elsewhere, "PutBucketLogging"),
}


# ------------------------------------------------------------ nothing off

def test_a_bucket_as_its_recipe_says_gets_an_empty_repair_plan(aws, account, S):
    plan = fix(aws, account, S)
    assert plan.calls == () and plan.action == "fix"
    assert any("Nothing to do" in n for n in plan.notes)
    assert aws.writes() == []
    result = apply(plan, aws, account, S)
    assert result.status == "done" and result.message.startswith("Nothing needed changing")
    assert aws.writes() == []


# ------------------------------------------------------------ one setting off

@pytest.mark.parametrize("what", sorted(ONE_OFF))
def test_one_setting_off_is_put_back_by_its_own_call_only(aws, account, S, what):
    change, op = ONE_OFF[what]
    change(cfg(aws))
    plan = fix(aws, account, S)
    assert ops(plan) == [op]
    assert aws.writes() == []                     # planning only reads
    assert plan.before == now(aws, account)       # what it was when planned, for apply to compare
    result = apply(plan, aws, account, S, confirm=plan.bucket)
    assert result.status == "done" and result.message.startswith("Repaired"), result.message
    assert differences(plan.expected, now(aws, account)) == []
    assert drift_left(aws, account, S) == ()


@pytest.mark.parametrize("key", ["RetentionDays", "DataSensitivity", "Environment", "Owner"])
def test_a_recipe_tag_removed_leaves_no_readable_recipe_and_is_refused(aws, account, S, key):
    tags = tags_of(aws, GRANTED)
    tags.pop(key)
    set_tags(aws, GRANTED, tags)
    with pytest.raises(PlanRefused, match="adopt it again"):
        fix(aws, account, S, GRANTED)
    assert aws.writes() == []


@pytest.mark.parametrize("key, value", [("Description", None), ("Scope", None), ("Description", "made-up words")])
def test_the_optional_recipe_tags_are_the_recipe_so_editing_them_is_not_drift(aws, account, S, key, value):
    tags = tags_of(aws, GRANTED)
    if value is None:
        tags.pop(key)
    else:
        tags[key] = value
    set_tags(aws, GRANTED, tags)
    assert fix(aws, account, S, GRANTED).calls == ()


def test_retention_days_changed_by_hand_moves_the_lifecycle_to_it_and_keeps_peoples_tags(aws, account, S):
    tags = tags_of(aws, GRANTED)
    people = {k: v for k, v in tags.items() if k in ("cost-center", "env", "reviewed")}
    assert people
    tags["RetentionDays"] = "90"
    set_tags(aws, GRANTED, tags)
    plan = fix(aws, account, S, GRANTED)
    # The tags say what the bucket is meant to be: the lifecycle follows the tag, the tag is not undone.
    assert ops(plan) == ["PutBucketLifecycleConfiguration"]
    result = apply(plan, aws, account, S, confirm=GRANTED)
    assert result.status == "done", result.message
    after = tags_of(aws, GRANTED)
    assert after["RetentionDays"] == "90" and all(after[k] == v for k, v in people.items())
    assert any(k.startswith("TwGrant") for k in after)    # the grant's tag is kept
    assert drift_left(aws, account, S, GRANTED) == ()


def test_a_recipe_tag_people_cannot_read_back_is_refused_not_guessed(aws, account, S):
    tags = tags_of(aws, GRANTED)
    tags["RetentionDays"] = "ninety"
    set_tags(aws, GRANTED, tags)
    with pytest.raises(PlanRefused, match="adopt it again"):
        fix(aws, account, S, GRANTED)


def test_an_extra_tag_people_added_is_not_drift(aws, account, S):
    set_tags(aws, SIMPLE, {**tags_of(aws, SIMPLE), "team-note": "made-up"})
    assert fix(aws, account, S).calls == ()


# ------------------------------------------------------------ many off at once

def test_every_setting_off_at_once_gets_one_call_each_in_the_recipes_order(aws, account, S):
    c = cfg(aws)
    for change in (_pab, _ownership, _encryption_kms, _versioning, _lifecycle_gone, _policy_gone, _logging_off):
        change(c)
    plan = fix(aws, account, S)
    assert ops(plan) == [op for op in ORDER if op != "PutBucketTagging"]
    assert len(set(ops(plan))) == len(plan.calls)
    result = apply(plan, aws, account, S, confirm=plan.bucket)
    assert result.status == "done", result.message
    assert [e.get("operation") for e in result.to_dict()["calls"]] == ops(plan)
    assert drift_left(aws, account, S) == ()


def test_many_off_with_the_tags_too_keeps_peoples_tags(aws, account, S):
    c = cfg(aws, GRANTED)
    _versioning(c)
    _policy_cut(c)
    tags = tags_of(aws, GRANTED)
    tags["DataSensitivity"] = "internal"   # unchanged value, the order changes nothing
    tags.pop("Description", None)
    set_tags(aws, GRANTED, tags)
    plan = fix(aws, account, S, GRANTED)
    assert set(ops(plan)) >= {"PutBucketVersioning", "PutBucketPolicy"}
    result = apply(plan, aws, account, S)
    assert result.status == "done", result.message
    assert drift_left(aws, account, S, GRANTED) == ()
    assert tags_of(aws, GRANTED).get("cost-center")


def test_a_repair_stopped_part_way_says_so_and_a_new_plan_holds_only_the_rest(aws, account, S):
    c = cfg(aws)
    for change in (_pab, _versioning, _policy_gone, _logging_off):
        change(c)
    plan = fix(aws, account, S)
    aws.fail["put_bucket_policy"] = "AccessDenied"
    result = apply(plan, aws, account, S)
    assert result.status == "failed"
    assert "Setting the bucket's access rules failed" in result.message and "Calls before it were made" in result.message
    assert aws.writes() == ["put_public_access_block", "put_bucket_versioning", "put_bucket_policy"]
    aws.fail.clear()
    rest = fix(aws, account, S)
    assert ops(rest) == ["PutBucketPolicy", "PutBucketLogging"]
    assert apply(rest, aws, account, S).status == "done"
    assert drift_left(aws, account, S) == ()


def test_an_old_plan_applied_again_after_part_of_it_was_made_is_refused(aws, account, S):
    c = cfg(aws)
    _versioning(c)
    _policy_gone(c)
    plan = fix(aws, account, S)
    aws.fail["put_bucket_policy"] = "InternalError"
    assert apply(plan, aws, account, S).status == "failed"
    aws.fail.clear()
    aws.reset()
    again = apply(plan, aws, account, S)
    assert again.status == "refused" and "changed after the plan was made" in again.message
    assert aws.writes() == []


def test_a_repair_s3_accepts_and_does_not_keep_reads_back_as_differing(aws, account, S):
    _versioning(cfg(aws))
    plan = fix(aws, account, S)
    aws.lose.add("put_bucket_versioning")
    result = apply(plan, aws, account, S)
    assert result.status == "differs" and "versioning" in result.message


def test_a_repair_whose_read_back_fails_says_the_calls_were_made(aws, account, S):
    _versioning(cfg(aws))
    plan = fix(aws, account, S)
    aws.fail_after_write["get_bucket_versioning"] = "InternalError"
    result = apply(plan, aws, account, S)
    assert result.status == "failed" and "calls were made but the bucket could not be read back" in result.message


# ------------------------------------------------------------ the bucket gone, moved or changed

def test_a_gone_bucket_gets_no_repair_plan_only_the_error(aws, account, S):
    aws.world.buckets.pop(SIMPLE)
    with pytest.raises(SampleError) as e:
        plan_fix(aws.s3("us-east-1"), account, S, SIMPLE, "us-east-1")
    assert error_code(e.value) == "NoSuchBucket" and aws.writes() == []


def test_a_bucket_gone_between_plan_and_apply_is_refused_with_nothing_made(aws, account, S):
    _versioning(cfg(aws))
    plan = fix(aws, account, S)
    aws.world.buckets.pop(SIMPLE)
    aws.reset()
    result = apply(plan, aws, account, S)
    assert result.status == "refused" and result.message == "The bucket is not there any more. Nothing was changed."
    assert aws.writes() == []


def test_a_bucket_in_another_region_than_planned_is_refused(aws, account, S):
    _versioning(cfg(aws))
    plan = fix(aws, account, S)
    aws.location = {"LocationConstraint": "eu-west-1"}
    result = apply(plan, aws, account, S)
    assert result.status == "refused" and "in eu-west-1, not in us-east-1" in result.message
    assert aws.writes() == []


def test_a_repair_plan_for_another_account_is_refused(aws, account, S):
    _versioning(cfg(aws))
    plan = fix(aws, account, S)
    with pytest.raises(PlanError, match="different AWS account"):
        apply(plan, aws, "123456789012", S)
    assert aws.writes() == []


@pytest.mark.parametrize("again", [_pab, _policy_gone, _logging_off, _ownership])
def test_a_bucket_changed_again_after_the_plan_is_refused(aws, account, S, again):
    _versioning(cfg(aws))
    plan = fix(aws, account, S)
    again(cfg(aws))
    result = apply(plan, aws, account, S)
    assert result.status == "refused" and "make the plan again" in result.message
    assert aws.writes() == []


def test_a_bucket_repaired_meanwhile_by_someone_else_refuses_the_old_plan(aws, account, S):
    _versioning(cfg(aws))
    plan = fix(aws, account, S)
    cfg(aws)["versioning"] = {"Status": "Enabled"}
    result = apply(plan, aws, account, S)
    assert result.status == "refused" and aws.writes() == []
    assert fix(aws, account, S).calls == ()


def test_a_failing_read_while_applying_changes_nothing(aws, account, S):
    _versioning(cfg(aws))
    plan = fix(aws, account, S)
    aws.fail["get_bucket_policy"] = "InternalError"
    result = apply(plan, aws, account, S)
    assert result.status == "failed" and "Could not read the bucket's settings" in result.message
    assert aws.writes() == []


# ------------------------------------------------------------ refusals

def test_no_readable_recipe_is_refused_in_plain_words(aws, account, S):
    tags = tags_of(aws, SIMPLE)
    tags["RetentionDays"] = "many"
    set_tags(aws, SIMPLE, tags)
    with pytest.raises(PlanRefused, match="tags no longer say what it was made from"):
        fix(aws, account, S)
    assert aws.writes() == []


def test_a_recipe_todays_settings_cannot_rebuild_is_refused(aws, account, S):
    S2 = replace(S, environments=tuple(e for e in S.environments if e != "dev"))
    with pytest.raises(PlanRefused):
        fix(aws, account, S2)
    assert aws.writes() == []


def test_a_bucket_this_tool_does_not_manage_is_refused(aws, account, S):
    set_tags(aws, SIMPLE, {**tags_of(aws, SIMPLE), "ManagedBy": "made-up-tool"})
    _versioning(cfg(aws))
    with pytest.raises(PlanRefused, match="manages"):
        fix(aws, account, S)
    assert tags_of(aws, SIMPLE)["ManagedBy"] == "made-up-tool" and aws.writes() == []


def test_a_bucket_with_no_tags_at_all_is_refused(aws, account, S):
    with pytest.raises(PlanRefused):
        fix(aws, account, S, UNMANAGED)


def test_encryption_changed_on_a_granted_bucket_is_refused_until_access_is_revoked(aws, account, S):
    _encryption_kms(cfg(aws, GRANTED))
    with pytest.raises(PlanRefused, match="revoke access"):
        fix(aws, account, S, GRANTED)
    assert aws.writes() == []


def test_other_drift_on_a_granted_bucket_is_repaired_and_the_grant_kept(aws, account, S):
    _versioning(cfg(aws, GRANTED))
    plan = fix(aws, account, S, GRANTED)
    assert ops(plan) == ["PutBucketVersioning"]
    assert apply(plan, aws, account, S).status == "done"


def test_a_grants_policy_statement_removed_by_hand_is_put_back(aws, account, S):
    c = cfg(aws, GRANTED)
    _policy_cut(c)
    plan = fix(aws, account, S, GRANTED)
    assert ops(plan) == ["PutBucketPolicy"]
    sids = [s.get("Sid") for s in json.loads(plan.calls[0].parameters["Policy"])["Statement"]]
    assert len(sids) > 2
    assert apply(plan, aws, account, S).status == "done"


def test_a_bucket_being_emptied_keeps_its_empty_rules_when_its_lifecycle_is_removed(aws, account, S):
    _lifecycle_gone(cfg(aws, EMPTYING))
    plan = fix(aws, account, S, EMPTYING)
    assert ops(plan) == ["PutBucketLifecycleConfiguration"]
    # Putting back the rule that expires everything needs the name typed back, as the empty plan did.
    result = apply(plan, aws, account, S)
    assert result.status == "refused" and "typed back" in result.message and aws.writes() == []
    assert apply(plan, aws, account, S, confirm=EMPTYING).status == "done"
    assert drift_left(aws, account, S, EMPTYING) == ()


def test_a_kms_buckets_key_put_back_with_its_bucket_key(aws, account, S):
    c = cfg(aws, KMS)
    c["encryption"]["Rules"][0]["BucketKeyEnabled"] = False
    plan = fix(aws, account, S, KMS)
    assert ops(plan) == ["PutBucketEncryption"]
    assert plan.calls[0].parameters["ServerSideEncryptionConfiguration"]["Rules"][0]["BucketKeyEnabled"] is True


def test_a_bucket_in_another_region_is_repaired_there(aws, account, S):
    _versioning(cfg(aws, EU))
    plan = fix(aws, account, S, EU)
    assert plan.region == "eu-west-1" and ops(plan) == ["PutBucketVersioning"]
    assert apply(plan, aws, account, S).status == "done"


# ------------------------------------------------------------ a repair plan changed by hand

@pytest.mark.parametrize("call, words", [
    (Call("CreateBucket", {"Bucket": SIMPLE}, "x"), "Only a plan for a new bucket"),
    (Call("DeleteBucket", {"Bucket": SIMPLE}, "x"), "Only a delete plan"),
    (Call("PutObjectLockConfiguration", {"Bucket": SIMPLE}, "x"), "Only an object lock plan"),
    (Call("PutBucketCors", {"Bucket": SIMPLE}, "x"), "CORS changes require a CORS plan"),
    (Call("PutBucketNotificationConfiguration", {"Bucket": SIMPLE}, "x"), "notification plan"),
])
def test_a_repair_plan_with_a_call_repairs_never_make_is_refused(aws, account, S, call, words):
    _versioning(cfg(aws))
    plan = fix(aws, account, S)
    bad = replace(plan, calls=(*plan.calls, call))
    result = apply(bad, aws, account, S)
    assert result.status == "refused" and words in result.message
    assert aws.writes() == []


def test_a_repair_plan_file_edited_by_hand_is_refused_when_read(aws, account, S, tmp_path):
    _versioning(cfg(aws))
    path = fix(aws, account, S).write(tmp_path / "fix.json")
    doc = json.loads(path.read_text())
    doc["calls"][0]["parameters"]["VersioningConfiguration"]["Status"] = "Suspended"
    path.write_text(json.dumps(doc))
    with pytest.raises(PlanError):
        Plan.read(path)


# ------------------------------------------------------------ check and the command line

def run(argv, aws):
    out, err = io.StringIO(), io.StringIO()
    code = main(argv, aws=aws, out=out, err=err, inp=io.StringIO(""))
    return code, out.getvalue() + err.getvalue()


def test_check_offers_a_repair_plan_per_drifted_bucket_and_none_for_the_rest(aws, account, S):
    _versioning(cfg(aws))
    _policy_gone(cfg(aws, EU))
    aws.world.buckets.pop(GRANTED)
    result = check(aws.s3, account, S, fix_plans=True, kms_for=lambda r: aws.client("kms", r))
    assert ops(result.plans[SIMPLE]) == ["PutBucketVersioning"]
    assert ops(result.plans[EU]) == ["PutBucketPolicy"]
    clean = [b["bucket"] for b in result.buckets if b["status"] == "ok"]
    assert clean and not any(b in result.plans for b in clean)
    assert aws.writes() == []


def test_a_saved_repair_plan_applied_from_the_command_line(aws, account, S, tmp_path):
    _versioning(cfg(aws))
    code, out = run(["check", "--fix-plan", "--plan-dir", str(tmp_path)], aws)
    path = tmp_path / f"fix-{SIMPLE}.json"
    assert path.exists() and aws.writes() == []
    code, out = run(["apply", str(path)], aws)
    assert code == EXIT_OK and "Repaired" in out
    code, out = run(["apply", str(path)], aws)
    assert code != EXIT_OK and "this plan was already applied" in out


def test_a_saved_repair_plan_for_a_bucket_gone_since_from_the_command_line(aws, account, S, tmp_path):
    _versioning(cfg(aws))
    run(["check", "--fix-plan", "--plan-dir", str(tmp_path)], aws)
    aws.world.buckets.pop(SIMPLE)
    code, out = run(["apply", str(tmp_path / f"fix-{SIMPLE}.json")], aws)
    assert code != EXIT_OK and "not there any more" in out


# ------------------------------------------------------------ the console's Repair

@pytest.fixture
def tool(sample, aws):
    from tidewater_s3.web import BucketsTool
    return BucketsTool(sample.settings, aws, sample.state, clock=lambda: 0)


PERSON_ADMIN = Person("someone", "admin")


def repair(tool, bucket):
    return tool.plan({"type": "s3_bucket", "action": "fix", "bucket": bucket}, PERSON_ADMIN)


def test_console_repair_plans_only_what_drifted(tool, aws):
    _versioning(cfg(aws))
    _logging_off(cfg(aws))
    shown = json.dumps(repair(tool, SIMPLE))
    assert "PutBucketVersioning" in shown and "PutBucketLogging" in shown and "PutBucketPolicy" not in shown
    assert aws.writes() == []


def test_console_repair_of_a_bucket_another_tool_manages_is_refused(tool, aws, S):
    set_tags(aws, SIMPLE, {**tags_of(aws, SIMPLE), "ManagedBy": "made-up-tool"})
    _versioning(cfg(aws))
    with pytest.raises(PlanRefused, match="repairs only buckets it manages"):
        repair(tool, SIMPLE)
    with pytest.raises(PlanRefused):
        repair(tool, UNMANAGED)
    assert aws.writes() == []


def test_console_repair_of_a_gone_bucket_is_refused_in_plain_words(tool, aws):
    aws.world.buckets.pop(SIMPLE)
    with pytest.raises(PlanRefused, match="no bucket of this name"):
        repair(tool, SIMPLE)


@pytest.mark.parametrize("problem", ["missing", "broken", "service", "action", "folder", "account", "source", "deny"])
def test_logging_repair_requires_delivery_but_keeps_the_difference(aws, account, S, problem):
    from tidewater_s3.recipe import access_log_statement
    _logging_off(cfg(aws))
    log = S.access_log_buckets[region_of(aws, SIMPLE)]
    dest = cfg(aws, log)
    grant = access_log_statement(log, account)
    rules = [grant]
    if problem == "service":
        grant["Principal"] = {"Service": "s3.amazonaws.com"}
    elif problem == "action":
        grant["Action"] = "s3:GetObject"
    elif problem == "folder":
        grant["Resource"] = f"arn:aws:s3:::{log}/other/*"
    elif problem == "account":
        grant["Condition"]["StringEquals"]["aws:SourceAccount"] = "another-account"
    elif problem == "source":
        grant["Condition"]["ArnLike"] = {"aws:SourceArn": "arn:aws:s3:::other"}
    elif problem == "deny":
        rules.append({"Effect": "Deny", "Principal": "*", "Action": "s3:PutObject", "Resource": "*"})   # s3:* would refuse the read too
    dest["policy"] = json.dumps({"Statement": rules})
    if problem == "missing":
        del dest["policy"]
    elif problem == "broken":
        dest["policy"] = "{"
    result = check(aws.s3, account, S, fix_plans=True, kms_for=lambda r: aws.client("kms", r))
    entry = next(b for b in result.buckets if b["bucket"] == SIMPLE)
    assert entry["status"] == "differs" and SIMPLE not in result.plans
    assert log in entry["fix_plan_error"]
    assert ("Cannot read" if problem == "broken" else "deliver access logs") in entry["fix_plan_error"]
    assert aws.writes() == []


def test_logging_repair_accepts_source_scoped_delivery_with_tls(aws, account, S):
    from tidewater_s3.recipe import access_log_statement, tls_only_policy
    _logging_off(cfg(aws))
    log = S.access_log_buckets[region_of(aws, SIMPLE)]
    policy = tls_only_policy(log)
    grant = access_log_statement(log, account)
    grant["Resource"] = [f"arn:aws:s3:::{log}/s3/{SIMPLE}/*"]
    grant["Condition"]["ArnLike"] = {"aws:SourceArn": f"arn:aws:s3:::{SIMPLE}"}
    policy["Statement"].append(grant)
    cfg(aws, log)["policy"] = json.dumps(policy)
    assert ops(fix(aws, account, S)) == ["PutBucketLogging"]
    assert aws.writes() == []


def test_logging_repair_explains_refused_policy_read(aws, account, S):
    region = region_of(aws, SIMPLE)
    client = aws.s3(region)
    _logging_off(cfg(aws))
    found = describe(client, SIMPLE, account)
    aws.fail["get_bucket_policy"] = "AccessDenied"
    with pytest.raises(PlanRefused, match="Cannot read the policy of log bucket"):
        plan_fix(client, account, S, SIMPLE, region, found=found)
    assert aws.writes() == []
