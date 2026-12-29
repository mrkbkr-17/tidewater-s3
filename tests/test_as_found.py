"""A bucket managed with only its tags (as_found.py): one call takes it on, and nothing it did not ask for changes after that.
Offline: the made-up account of sample mode."""

import copy
import json
from dataclasses import replace
from datetime import datetime, timezone

import pytest

from tidewater_s3 import as_found as A
from tidewater_s3 import no_steps as NO_STEPS
from tidewater_s3.apply import apply_plan, needs_name
from tidewater_s3.change import bucket_tags, plan_adopt, plan_change, plan_fix
from tidewater_s3.check import check
from tidewater_s3.cli import main
from tidewater_s3.empty import plan_empty
from tidewater_s3.plan import ACTIONS as PLAN_ACTIONS
from tidewater_s3.plan import Call, Plan
from tidewater_s3.recipe import BucketRequest, PlanRefused
from tidewater_s3.sample import FakeS3, SampleAws, World
from tidewater_s3.settings import Settings
from tidewater_s3.setup import access_log_statement
from tidewater_s3.state import State
from tidewater_s3.tiering import inventory_statement
from tidewater_s3.clean_up import ACTION as CLEANUP       # it makes one of the other plans
from tidewater_s3.web import ACTIONS, BucketsTool, HttpError

from conftest import ACCOUNT

R, NAME = "us-east-1", "web-shop-images"
ASKED = BucketRequest("alex-rivera", "", "prod", "", 0, R, scope="project", project="web-shop")
PUBLIC = {"Version": "2012-10-17", "Statement": [{"Sid": "WebShopRead", "Effect": "Allow", "Principal": "*",
          "Action": "s3:GetObject", "Resource": f"arn:aws:s3:::{NAME}/*"}]}
OPEN = dict.fromkeys(("BlockPublicAcls", "IgnorePublicAcls", "BlockPublicPolicy", "RestrictPublicBuckets"), False)
OUT = {"Rules": [{"ID": "clean-tmp", "Status": "Enabled", "Filter": {"Prefix": "tmp/"}, "Expiration": {"Days": 3}}]}


@pytest.fixture
def shop(tmp_path):
    """(aws, settings, world): one bucket made some other way, open, with a rule and a cleanup rule of its own."""
    w = World(ACCOUNT, lambda: datetime.now(timezone.utc))
    aws = SampleAws(w)
    aws.sample = False
    s3 = FakeS3(w, R)
    s3.create_bucket(Bucket=NAME)
    s3.put_bucket_encryption(Bucket=NAME, ServerSideEncryptionConfiguration={"Rules": [
        {"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}, "BucketKeyEnabled": False}]})     # as S3 has it for every bucket
    s3.put_public_access_block(Bucket=NAME, PublicAccessBlockConfiguration=OPEN)
    s3.put_bucket_policy(Bucket=NAME, Policy=json.dumps(PUBLIC))
    s3.put_bucket_lifecycle_configuration(Bucket=NAME, LifecycleConfiguration=OUT)
    s3.put_bucket_tagging(Bucket=NAME, Tagging={"TagSet": [{"Key": "env", "Value": "prod"}]})
    return aws, Settings(regions=(R,), state_dir=str(tmp_path)), w


def take_on(aws, s, **kw):
    return plan_adopt(aws.s3, ACCOUNT, s, NAME, ASKED, tags_only=True, **kw)


def make(aws, s, plan):
    return apply_plan(plan, aws.s3(R), ACCOUNT, confirm=NAME, settings=s, sleep=lambda _: None,
                      target_for=aws.client, kms_for=lambda r: aws.client("kms", r))


def config(w):
    """Every setting of the bucket but its tags."""
    return {k: v for k, v in copy.deepcopy(w.buckets[NAME]["config"]).items() if k != "tagging"}


@pytest.fixture
def taken(shop):
    aws, s, w = shop
    assert make(aws, s, take_on(aws, s)).status == "done"
    return shop


# ------------------------------------------------------------ taking it on

def test_only_its_tags_is_one_call_and_no_setting_changes(shop):
    aws, s, w = shop
    was, plan = config(w), take_on(aws, s)
    assert [c.operation for c in plan.calls] == ["PutBucketTagging"] and not needs_name(plan)
    assert make(aws, s, plan).status == "done" and config(w) == was
    tags = bucket_tags(aws.s3(R), NAME, ACCOUNT)
    assert tags == {"env": "prod", "Owner": "alex-rivera", "Project": "web-shop", "Environment": "prod", "Scope": "project",
                    "DataSensitivity": "internal", "RetentionDays": tags["RetentionDays"], "ManagedBy": s.managed_by,
                    "TwAsFound": datetime.now(timezone.utc).date().isoformat()}
    assert str(tags["RetentionDays"]).lower() == "never"


def test_required_tags_are_asked_for_and_added(shop):
    aws, s, _ = shop
    s = replace(s, required_tags=("cost-center",))
    with pytest.raises(PlanRefused) as e:
        take_on(aws, s)
    assert "cost-center" in e.value.problems["tags"]
    assert take_on(aws, s, own_tags={"cost-center": "4200"}).expected["tags"]["cost-center"] == "4200"


def test_the_mark_can_not_be_typed_or_taken_off(taken):
    aws, s, _ = taken
    for asked in ({"set_tags": {A.TAG: "2020-01-01"}}, {"remove_tags": [A.TAG]}):
        with pytest.raises(PlanRefused):
            plan_change(aws.s3, ACCOUNT, s, NAME, **asked)


def test_tags_changed_since_the_plan_refuse_it(shop):
    aws, s, _ = shop
    plan = take_on(aws, s)
    aws.s3(R).put_bucket_tagging(Bucket=NAME, Tagging={"TagSet": [{"Key": "env", "Value": "dev"}]})
    assert make(aws, s, plan).status == "refused"
    assert bucket_tags(aws.s3(R), NAME, ACCOUNT) == {"env": "dev"}


def test_mfa_delete_and_acls_stop_only_the_plan_for_its_settings(shop):
    aws, s, w = shop
    w.buckets[NAME]["config"]["versioning"] = {"Status": "Enabled", "MFADelete": "Enabled"}
    with pytest.raises(PlanRefused):
        plan_adopt(aws.s3, ACCOUNT, s, NAME, replace(ASKED, sensitivity="internal", retention_days=30))
    assert len(take_on(aws, s).calls) == 1


# ------------------------------------------------------------ the rule: every action of the pages

FIELDS = {"change": {"owner": "chen-li"}, "storage": {"storage": "STANDARD_IA:30"}, "grant": {"principal": f"arn:aws:iam::{ACCOUNT}:role/reader", "mode": "r"},
          "revoke": {"principal": f"arn:aws:iam::{ACCOUNT}:role/reader", "mode": "r"}, "cors": {"shape": "read", "origins": ["https://shop.example.com"]},
          "limit": {"limit_gb": 50}, "network": {"choice": "only", "ids": ["vpce-0f1e2d3c4b5a69788"]}, "tiering": {"choice": "on", "archive_days": 90},
          "access-point": {"do": "add", "point": "reports"}, "scan": {"choice": "on"}, "lock": {"object_lock": "governance", "lock_days": 30},
          "inventory": {"frequency": "weekly"}, "backup": {"schedule": "daily"}, "notify": {"target": f"arn:aws:sqs:{R}:{ACCOUNT}:q", "event": "created"},
          "adopt": {}, "replicate": {"destination": "web-shop-images-copy"}, "metrics": {"on": True}}
# Refused by the rule, or before it: no access was given that could be taken away, no second bucket to copy to, nothing on Clean up.
OTHER_REASONS = {"revoke", "replicate"}
REFUSED = {"fix", "empty", "grant", "storage", "network", "access-point"} | OTHER_REASONS


@pytest.mark.parametrize("action", [a for a in ACTIONS if a not in ("create", "lens", "tables", "adopt", CLEANUP)])
def test_each_action_changes_only_what_was_asked_or_is_refused(shop, tmp_path, action):
    aws, s, w = shop
    # Ready for each: old copies on, a log bucket, a role for backups and copies, a second bucket.
    s = replace(s, access_log_buckets={R: "made-up-logs"}, backup_role_arn=f"arn:aws:iam::{ACCOUNT}:role/made-up-backup",
                replication_role_arn=f"arn:aws:iam::{ACCOUNT}:role/made-up-copies")
    w.buckets[NAME]["config"]["versioning"] = {"Status": "Enabled"}
    FakeS3(w, R).create_bucket(Bucket="made-up-logs")
    FakeS3(w, R).put_bucket_policy(Bucket="made-up-logs", Policy=json.dumps({"Version": "2012-10-17", "Statement": [
        inventory_statement("made-up-logs", ACCOUNT, s.inventory_prefix), access_log_statement("made-up-logs", ACCOUNT)]}))
    assert make(aws, s, take_on(aws, s)).status == "done"
    was, tags = config(w), bucket_tags(aws.s3(R), NAME, ACCOUNT)
    tool = BucketsTool(s, aws, State(tmp_path))
    person = type("P", (), {"id": "local", "name": "alex", "roles": ("admin",), "role": "admin"})()
    try:
        doc = tool.plan({"action": action, "bucket": NAME, "fields": FIELDS.get(action, {})}, person)
    except (PlanRefused, HttpError) as e:
        assert config(w) == was and action in REFUSED
        assert (A.REFUSED in str(e)) == (action not in OTHER_REASONS), str(e)
        return
    assert action not in REFUSED
    plan = Plan.from_dict(doc["plan"])
    written = {c.operation for c in plan.calls} & A._SETTINGS
    assert written <= A.LOOKED_AT[plan.action]
    result = make(aws, s, plan)
    assert result.status == "done", result.message
    if action == "stop-managing":
        assert config(w) == was and A.TAG not in bucket_tags(aws.s3(R), NAME, ACCOUNT)
    if action in ("delete", "stop-managing"):
        return
    changed = {k for k in {*was, *config(w)} if was.get(k) != config(w).get(k)}
    assert not changed & {"policy", "public_access_block", "lifecycle", "encryption", "versioning", "ownership", "logging"}
    after = bucket_tags(aws.s3(R), NAME, ACCOUNT)
    assert after[A.TAG] == tags[A.TAG]


def test_a_kind_of_plan_nobody_looked_at_is_refused():
    call = Call("PutBucketTagging", {"Bucket": NAME, "Tagging": {"TagSet": [{"Key": A.TAG, "Value": "2026-12-26"}]}}, "")
    new = Plan(NAME, R, ACCOUNT, {}, (call,), {}, action="something-new", before={"tags": {A.TAG: "2026-12-26"}})
    assert A.problem(new, dict) == A.REFUSED
    assert A.problem(replace(new, before={"tags": {}}), dict) is None       # a bucket like any other
    assert A.problem(replace(new, calls=(Call("PutSomethingNew", {"Bucket": NAME}, ""),)), dict) == A.REFUSED


def test_every_kind_of_plan_is_on_the_list_or_known_to_be_refused():
    assert set(PLAN_ACTIONS) - set(A.LOOKED_AT) == {"create", "fix", "empty", "grant", "revoke", "network", "storage"}


@pytest.mark.parametrize("plan_of", [
    lambda aws, s: plan_fix(aws.s3(R), ACCOUNT, s, NAME, R),
    lambda aws, s: plan_empty(aws.s3, ACCOUNT, s, NAME),
    lambda aws, s: plan_change(aws.s3, ACCOUNT, s, NAME, retention_days=30),
    lambda aws, s: plan_change(aws.s3, ACCOUNT, s, NAME, old_version_days=3)])
def test_apply_refuses_too_a_plan_that_no_door_stopped(taken, plan_of):
    aws, s, w = taken
    was = copy.deepcopy(w.buckets[NAME]["config"])
    result = make(aws, s, plan_of(aws, s))
    assert result.status == "refused" and result.message.startswith(A.REFUSED) and w.buckets[NAME]["config"] == was


def test_a_change_of_tags_writes_tags_only(taken):
    aws, s, w = taken
    was = config(w)
    plan = plan_change(aws.s3, ACCOUNT, s, NAME, owner="chen-li", description="Shop pictures", set_tags={"team": "web"}, remove_tags=["env"])
    assert [c.operation for c in plan.calls] == ["PutBucketTagging"]
    assert make(aws, s, plan).status == "done" and config(w) == was
    tags = bucket_tags(aws.s3(R), NAME, ACCOUNT)
    assert (tags["Owner"], tags["Description"], tags["team"], "env" in tags, A.TAG in tags) == ("chen-li", "Shop pictures", "web", False, True)


# ------------------------------------------------------------ its settings, later

def test_the_plan_for_its_settings_takes_the_mark_off(taken):
    aws, s, w = taken
    plan = plan_adopt(aws.s3, ACCOUNT, s, NAME, BucketRequest("", "", "", "", 0, ""))
    ops = {c.operation for c in plan.calls}
    assert {"PutBucketTagging", "PutBucketPolicy", "PutPublicAccessBlock", "PutBucketVersioning", "PutBucketLifecycleConfiguration"} <= ops
    said = " ".join(plan.notes)
    assert "WebShopRead" in said and "clean-tmp" in said and "Public access" in said
    assert make(aws, s, plan).status == "done"
    assert A.TAG not in bucket_tags(aws.s3(R), NAME, ACCOUNT) and not A._file(s, NAME).exists()
    assert check(aws.s3, ACCOUNT, s).buckets[0]["status"] == "ok"
    with pytest.raises(PlanRefused):        # like any other: managed already
        plan_adopt(aws.s3, ACCOUNT, s, NAME, ASKED)


# ------------------------------------------------------------ the check

def test_the_check_counts_the_settings_as_found_and_offers_no_repair(taken):
    aws, s, w = taken
    result = check(aws.s3, ACCOUNT, s, fix_plans=True)
    entry = result.buckets[0]
    assert entry["status"] == "ok" and entry["differences"] == [] and entry["as_found"] >= 4 and not result.plans
    assert entry["message"] == A.words(entry["as_found"])
    # One that changed after that day is reported as usual, still without a repair plan.
    w.buckets[NAME]["config"]["versioning"] = {"Status": "Suspended"}
    result = check(aws.s3, ACCOUNT, s, fix_plans=True)
    now = result.buckets[0]
    assert now["status"] == "differs" and [d["setting"] for d in now["differences"]] == ["versioning"]
    assert now["as_found"] == entry["as_found"] - 1 and not result.plans and "fix_plan" not in now and NO_STEPS.none_for(now)


def test_without_what_was_kept_every_setting_counts_as_found(taken):
    aws, s, w = taken
    kept = A._file(s, NAME)
    assert "WebShopRead" not in kept.read_text()     # digests, not the settings
    kept.unlink()
    w.buckets[NAME]["config"]["versioning"] = {"Status": "Suspended"}
    assert check(aws.s3, ACCOUNT, s).buckets[0]["status"] == "ok"


# ------------------------------------------------------------ the doors

def test_the_console_takes_it_on_and_its_page_says_no_repair(shop, tmp_path):
    aws, s, w = shop
    tool, was = BucketsTool(s, aws, State(tmp_path)), config(w)
    person = type("P", (), {"id": "local", "name": "alex", "roles": ("admin",), "role": "admin"})()
    fields = {"owner": "alex-rivera", "scope": "project", "project": "web-shop", "environment": "prod", "only_tags": True}
    doc = tool.plan({"action": "adopt", "bucket": NAME, "fields": fields}, person)
    assert doc["confirm_name"] is None and len(doc["steps"]) == 1
    assert tool.apply({"plan": doc["plan"]}, person)["status"] == "done" and config(w) == was
    entry = tool.state.entry(NAME)
    assert entry["status"] == "ok" and entry["as_found"] >= 4 and entry["message"] == A.words(entry["as_found"])
    page = tool.page("buckets/" + NAME, {}, person)
    assert page["status"] == A.STATUS and '"action": "fix"' not in json.dumps(page)
    assert A.words(entry["as_found"]).rstrip(".") in json.dumps(page, ensure_ascii=False)
    assert '"action": "fix"' not in json.dumps(tool.page("buckets", {}, person))
    w.buckets[NAME]["config"]["versioning"] = {"Status": "Suspended"}      # changed after that day: told, still with no repair
    tool.state.save_check(check(aws.s3, ACCOUNT, s).to_dict()) if hasattr(tool.state, "save_check") else None
    assert '"action": "fix"' not in json.dumps(tool.page("buckets/" + NAME, {}, person))
    full = tool.plan({"action": "adopt", "bucket": NAME, "fields": {}}, person)     # "See the changes"
    assert len(full["steps"]) > 3


def test_the_help_names_the_choice(capsys):
    with pytest.raises(SystemExit):
        main(["adopt", "--help"])
    assert "--only-tags" in capsys.readouterr().out


# ------------------------------------------------------------ adopted again: the same notes as the first time

def almost_ours(aws, s):
    """The ManagedBy tag as somebody typed it by hand, in capitals."""
    aws.s3(R).put_bucket_tagging(Bucket=NAME, Tagging={"TagSet": [{"Key": "env", "Value": "prod"},
                                                                  {"Key": "ManagedBy", "Value": s.managed_by.upper()}]})


def test_adopting_again_says_what_it_takes_away_as_the_first_time_does(shop):
    aws, s, w = shop
    w.buckets[NAME]["config"]["encryption"]["Rules"][0]["ApplyServerSideEncryptionByDefault"] = {
        "SSEAlgorithm": "aws:kms", "KMSMasterKeyID": f"arn:aws:kms:{R}:{ACCOUNT}:key/made-up"}
    asked = replace(ASKED, sensitivity="internal", retention_days=90)
    first = plan_adopt(aws.s3, ACCOUNT, s, NAME, asked).notes
    almost_ours(aws, s)
    again = plan_adopt(aws.s3, ACCOUNT, s, NAME, asked).notes
    assert any(n.startswith("This tool manages it already") for n in again)
    for words in ("Public access is blocked.", "This access rule is removed: WebShopRead.", "This cleanup rule is removed: clean-tmp.",
                  "New files are encrypted the way your settings say.", "Files are deleted after 90 days."):
        assert any(n.startswith(words) for n in first) and any(n.startswith(words) for n in again), words
    assert set(first) <= set(again)
    assert any("ManagedBy goes from" in n for n in again)


def test_adopting_again_says_first_that_old_copies_go(shop):
    aws, s, _ = shop
    aws.s3(R).put_bucket_versioning(Bucket=NAME, VersioningConfiguration={"Status": "Enabled"})
    almost_ours(aws, s)
    asked = replace(ASKED, sensitivity="internal", retention_days=90)
    assert plan_adopt(aws.s3, ACCOUNT, s, NAME, asked).notes[0].startswith("Old copies are deleted after")


def test_only_its_tags_is_refused_when_the_mark_is_almost_right(shop):
    aws, s, _ = shop
    almost_ours(aws, s)
    with pytest.raises(PlanRefused) as e:
        take_on(aws, s)
    assert "can’t manage it with tags only" in e.value.problems["bucket"]
