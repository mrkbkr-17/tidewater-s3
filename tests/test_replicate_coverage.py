"""Replication coverage: rules, role, destination checks, refusals and read-back, on made-up bucket readings
with in-memory stand-ins for S3 and S3 Batch Operations (no AWS calls; made-up names and documentation
account numbers only). Builds on the stand-ins of test_backup_coverage."""

import copy

import pytest

from conftest import ACCOUNT
from test_backup_coverage import (BUCKET, DEST, OTHER, REGION, REPL_ROLE, S, FakeControl, FakeS3, bucket_state,
                                  run_apply)
from tidewater_s3 import apply as apply_mod
from tidewater_s3 import replication as rep
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.replication import (RULE_ID, STORAGE_CLASSES, describe_replication, replication_needs_name,
                                      replication_plan, summary)
from tidewater_s3.settings import from_dict
from tidewater_s3.setup import replication_policy, replication_trust

DEST_KEY = "arn:aws:kms:eu-west-1:111122223333:key/made-up-dest"
SRC_KEY = "arn:aws:kms:us-east-1:111122223333:key/made-up-src"


def state(algorithm="AES256", kms_key=None, **kw):
    s = bucket_state(kms_key=kms_key, **kw)
    s["encryption"] = {"algorithm": algorithm, "kms_key": kms_key}
    return s


@pytest.fixture
def world(monkeypatch):
    """Source in us-east-1, destination in eu-west-1, as describe() would read them."""
    buckets = {BUCKET: state(), DEST: state()}
    monkeypatch.setattr(rep, "describe", lambda client, bucket, account: buckets[bucket])
    located = {"region": "eu-west-1"}
    monkeypatch.setattr(rep, "locate", lambda client_for, settings, bucket, account: (located["region"], FakeS3()))
    monkeypatch.setattr(apply_mod, "replication_plan", lambda client_for, client, *a: replication_plan(
        client_for, client, *a))
    buckets["_located"] = located
    return buckets


def plan(s3=None, destination=DEST, settings=S, **kw):
    return replication_plan(None, s3 or FakeS3(), ACCOUNT, settings, BUCKET, REGION, destination, **kw)


def rule_of(p):
    put = [c for c in p.calls if c.operation == "PutBucketReplication"]
    assert len(put) == 1
    return put[0].parameters["ReplicationConfiguration"]["Rules"][0]


# --- the rule ---------------------------------------------------------------------------------------------------

def test_plain_rule_whole_bucket_standard_no_deletes(world):
    p = plan()
    config = [c for c in p.calls if c.operation == "PutBucketReplication"][0].parameters["ReplicationConfiguration"]
    assert config["Role"] == REPL_ROLE
    assert config["Rules"] == [{"ID": RULE_ID, "Priority": 1, "Status": "Enabled", "Filter": {"Prefix": ""},
                                "DeleteMarkerReplication": {"Status": "Disabled"},
                                "Destination": {"Bucket": f"arn:aws:s3:::{DEST}", "StorageClass": "STANDARD"}}]
    assert "Deletes are not copied: an object deleted here stays in the copy." in p.notes
    assert not replication_needs_name(p)
    assert p.expected == {"replication": summary(config)}


@pytest.mark.parametrize("storage_class", STORAGE_CLASSES)
def test_every_storage_class_and_deletes(world, storage_class):
    r = rule_of(plan(storage_class=storage_class, deletes=True, folder="raw"))
    assert r["Destination"]["StorageClass"] == storage_class
    assert r["DeleteMarkerReplication"] == {"Status": "Enabled"}
    assert r["Filter"] == {"Prefix": "raw/"}


@pytest.mark.parametrize("bad", ["standard", "REDUCED_REDUNDANCY", "EXPRESS_ONEZONE", ""])
def test_other_storage_classes_refused(world, bad):
    with pytest.raises(PlanRefused) as e:
        plan(storage_class=bad)
    assert "storage_class" in e.value.problems


@pytest.mark.parametrize("folder,want", [("raw", "raw/"), ("/raw/2026/", "raw/2026/"), ("a.b/c=d_e-f", "a.b/c=d_e-f/"),
                                         ("  ", "")])
def test_folders_taken(world, folder, want):
    assert rule_of(plan(folder=folder))["Filter"] == {"Prefix": want}


@pytest.mark.parametrize("folder", ["raw/*", "raw//x", "raw/./x", "..", "raw x", "raw/?"])
def test_folders_refused(world, folder):
    with pytest.raises(PlanRefused) as e:
        plan(folder=folder)
    assert "folder" in e.value.problems


def test_same_region_note_and_no_transfer_cost(world):
    world["_located"]["region"] = REGION
    p = plan(overview={"size_gb": 10})
    assert any(n.startswith("Same region: new objects are copied") for n in p.notes)
    assert not any("data transfer" in n for n in p.notes)


def test_cross_region_transfer_cost_from_settings(world):
    p = plan(settings=from_dict({**_s(), "replication_transfer_cents_per_gb": 9}), overview={"size_gb": 100})
    assert any("$0.09/GB (about $9.00 for all 100 GB there now" in n for n in p.notes)


def _s():
    return {"replication_role_arn": REPL_ROLE, "regions": ["us-east-1", "eu-west-1"], "replication_accounts": [OTHER]}


def test_asking_again_after_apply_has_nothing_to_do(world):
    s3 = FakeS3()
    assert run_apply(plan(s3, deletes=True, folder="raw"), s3).status == "done"
    again = plan(s3, deletes=True, folder="raw")
    assert again.calls == () and "Nothing to do: replication is already as asked." in again.notes


def test_a_changed_request_puts_the_rule_again(world):
    s3 = FakeS3()
    run_apply(plan(s3), s3)
    for kw in ({"folder": "raw"}, {"deletes": True}, {"storage_class": "GLACIER_IR"}):
        assert [c.operation for c in plan(s3, **kw).calls] == ["PutBucketReplication"]


def test_own_account_given_as_destination_account_is_this_account(world):
    p = plan(dest_account=ACCOUNT)
    assert "Account" not in rule_of(p)["Destination"] and p.request["account"] == ""
    assert not replication_needs_name(p)


# --- KMS --------------------------------------------------------------------------------------------------------

def test_kms_source_with_named_key_copies_with_the_destination_key(world):
    world[BUCKET] = state("aws:kms", SRC_KEY)
    world[DEST] = state("aws:kms", DEST_KEY)
    r = rule_of(plan())
    assert r["SourceSelectionCriteria"] == {"SseKmsEncryptedObjects": {"Status": "Enabled"}}
    assert r["Destination"]["EncryptionConfiguration"] == {"ReplicaKmsKeyID": DEST_KEY}


@pytest.mark.parametrize("algorithm", ["aws:kms", "aws:kms:dsse"])
def test_kms_source_with_the_aws_managed_key_still_asks_s3_to_copy_kms_objects(world, algorithm):
    # Found by this job: a source on SSE-KMS with the AWS managed key (no key named) was planned as if it were
    # not KMS, so S3 would skip every object (KMS objects are copied only when the rule asks for them).
    world[BUCKET] = state(algorithm, None)
    world[DEST] = state("aws:kms", DEST_KEY)
    r = rule_of(plan())
    assert r["SourceSelectionCriteria"] == {"SseKmsEncryptedObjects": {"Status": "Enabled"}}
    assert r["Destination"]["EncryptionConfiguration"] == {"ReplicaKmsKeyID": DEST_KEY}


@pytest.mark.parametrize("dest", [state(), state("aws:kms", None)])
def test_kms_source_needs_a_named_key_at_the_destination(world, dest):
    world[BUCKET] = state("aws:kms", None)
    world[DEST] = dest
    with pytest.raises(PlanRefused) as e:
        plan()
    assert "KMS key" in e.value.problems["destination"]


def test_aws_managed_key_source_to_another_account_refused(world):
    world[BUCKET] = state("aws:kms", None)
    with pytest.raises(PlanRefused) as e:
        plan(dest_account=OTHER)
    assert "not offered yet" in e.value.problems["account"]


def test_kms_destination_for_a_plain_source_names_no_key(world):
    world[DEST] = state("aws:kms", DEST_KEY)
    r = rule_of(plan())
    assert "EncryptionConfiguration" not in r["Destination"] and "SourceSelectionCriteria" not in r


# --- the role ---------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("arn", ["tidewater-s3-replication", "arn:aws:iam::12345:role/x",
                                 f"arn:aws:iam::{ACCOUNT}:user/someone", f"arn:aws:s3:::{BUCKET}",
                                 f"arn:aws:iam::{ACCOUNT}:role/", f"arn:aws:iam::{ACCOUNT}:role/has space"])
def test_a_malformed_role_is_refused_not_a_crash(world, arn):
    # Found by this job: a role setting with fewer than five ':' parts stopped the plan with IndexError.
    with pytest.raises(PlanRefused) as e:
        plan(settings=from_dict({**_s(), "replication_role_arn": arn}))
    assert "replication_role_arn" in e.value.problems


@pytest.mark.parametrize("arn", [f"arn:aws:iam::{ACCOUNT}:role/tidewater-s3-replication",
                                 f"arn:aws:iam::{ACCOUNT}:role/service/path/tw-copy"])
def test_role_forms_taken(world, arn):      # a GovCloud role is refused by the settings (test_partition_edges.py)
    p = plan(settings=from_dict({**_s(), "replication_role_arn": arn}))
    assert [c for c in p.calls][0].parameters["ReplicationConfiguration"]["Role"] == arn


def test_no_role_set_is_refused_with_the_setup_step(world):
    with pytest.raises(PlanRefused) as e:
        plan(settings=from_dict({"regions": ["us-east-1"]}))
    assert "tw-s3 setup --replication" in e.value.problems["replication_role_arn"]


def test_the_role_s3_uses_is_trusted_only_for_this_account_and_never_reads_objects():
    trust = replication_trust(ACCOUNT)["Statement"]
    assert trust == [{"Effect": "Allow", "Principal": {"Service": ["s3.amazonaws.com",
                                                                     "batchoperations.s3.amazonaws.com"]},
                      "Action": "sts:AssumeRole", "Condition": {"StringEquals": {"aws:SourceAccount": ACCOUNT}}}]
    actions = [a for st in replication_policy()["Statement"] for a in st["Action"]]
    assert "s3:GetObject" not in actions and "s3:GetObjectVersion" not in actions
    assert all(st["Effect"] == "Allow" for st in replication_policy()["Statement"])
    kms = [st for st in replication_policy()["Statement"] if st["Sid"] == "KeysThroughS3Only"][0]
    assert kms["Condition"] == {"StringLike": {"kms:ViaService": "s3.*.amazonaws.com"}}


# --- destination checks -----------------------------------------------------------------------------------------

@pytest.mark.parametrize("dest", ["Example-Copies", "ex", "a" * 64, "example_copies", f"arn:aws:s3:::{DEST}",
                                  "-example", "example-", "example..copies", "example copies", "s3://example"])
def test_a_destination_that_is_not_a_bucket_name_is_refused(world, dest):
    # Found by this job: for another account the destination name went into the rule unchecked.
    for kw in ({}, {"dest_account": OTHER}):
        with pytest.raises(PlanRefused) as e:
            plan(destination=dest, **kw)
        assert "bucket name" in e.value.problems["destination"]


def test_a_bucket_cannot_copy_to_itself_in_any_account(world):
    # Found by this job: naming another account let a bucket copy to itself (bucket names are global).
    for kw in ({}, {"dest_account": OTHER}):
        with pytest.raises(PlanRefused) as e:
            plan(destination=BUCKET, **kw)
        assert e.value.problems == {"destination": "a bucket cannot copy to itself"}


def test_destination_read_is_kept_for_apply(world):
    world[DEST] = state("aws:kms", DEST_KEY)
    p = plan()
    assert p.before["destination"] == {"region": "eu-west-1", "versioning": "Enabled", "kms_key": DEST_KEY}


def test_unmanaged_source_refused_even_for_off(world):
    world[BUCKET] = state(tags={})
    for d in (DEST, "off"):
        with pytest.raises(PlanRefused) as e:
            plan(destination=d)
        assert "managed bucket" in e.value.problems["bucket"]


# --- another account --------------------------------------------------------------------------------------------

def test_another_account_rule_has_the_account_and_owner_and_needs_the_name(world):
    p = plan(dest_account=OTHER, folder="raw")
    d = rule_of(p)["Destination"]
    assert d["Account"] == OTHER and d["AccessControlTranslation"] == {"Owner": "Destination"}
    assert replication_needs_name(p)
    assert any(f"tw-s3 grant {DEST} {REPL_ROLE} replicate --folder raw/" in n for n in p.notes)
    assert "destination" not in p.before  # never read in another account
    assert any("data transfer" in n for n in p.notes)


def test_another_account_not_in_settings_refused(world):
    with pytest.raises(PlanRefused) as e:
        plan(dest_account="777788889999")
    assert "replication_accounts" in e.value.problems["account"]


def test_locked_source_to_another_account_says_the_destination_needs_lock(world):
    world[BUCKET] = state(lock={"mode": "GOVERNANCE", "days": 7})
    p = plan(dest_account=OTHER)
    assert any("must have it on too" in n for n in p.notes)
    world[BUCKET] = state()
    assert not any("must have it on too" in n for n in plan(dest_account=OTHER).notes)


def test_rule_that_lost_its_owner_override_is_put_back(world):
    # Found by this job: read-back and re-plan ignored the owner override, so a rule changed by hand to leave
    # the copies owned by this account (unreadable by the other account) read as "nothing to do".
    s3 = FakeS3()
    first = plan(s3, dest_account=OTHER)
    assert run_apply(first, s3).status == "done"
    del s3.config["Rules"][0]["Destination"]["AccessControlTranslation"]
    assert [c.operation for c in plan(s3, dest_account=OTHER).calls] == ["PutBucketReplication"]


def test_read_back_sees_s3_dropping_the_owner_override(world):
    s3 = FakeS3()
    p = plan(s3, dest_account=OTHER)
    kept = p.calls[0].parameters["ReplicationConfiguration"]
    s3.store_as = copy.deepcopy(kept)
    del s3.store_as["Rules"][0]["Destination"]["AccessControlTranslation"]
    r = run_apply(p, s3)
    assert r.status == "differs"


# --- rules made by hand -----------------------------------------------------------------------------------------

def test_hand_made_rules_are_replaced_with_the_name_typed(world):
    hand = {"Role": REPL_ROLE, "Rules": [
        {"ID": "by-hand", "Status": "Enabled", "Prefix": "old/", "Destination": {"Bucket": f"arn:aws:s3:::{DEST}"}},
        {"ID": "tagged", "Status": "Enabled", "Filter": {"And": {"Prefix": "x/", "Tags": [{"Key": "k", "Value": "v"}]}},
         "Destination": {"Bucket": f"arn:aws:s3:::{DEST}"}}]}
    p = plan(FakeS3(config=hand))
    assert any(n.startswith("Replaces 2 replication rules not made by this tool") for n in p.notes)
    assert replication_needs_name(p) and [c.operation for c in p.calls] == ["PutBucketReplication"]
    assert [r["folder"] for r in summary(hand)["rules"]] == ["old/", None]
    off = plan(FakeS3(config=hand), destination="off")
    assert [c.operation for c in off.calls] == ["DeleteBucketReplication"] and replication_needs_name(off)


def test_own_rule_with_a_hand_added_second_rule_is_not_nothing_to_do(world):
    s3 = FakeS3()
    run_apply(plan(s3), s3)
    s3.config["Rules"].append({"ID": "extra", "Status": "Enabled", "Filter": {"Prefix": "x/"},
                               "Destination": {"Bucket": "arn:aws:s3:::example-elsewhere"}})
    p = plan(s3)
    assert [c.operation for c in p.calls] == ["PutBucketReplication"] and replication_needs_name(p)


def test_own_rule_paused_by_hand_is_turned_back_on(world):
    s3 = FakeS3()
    run_apply(plan(s3), s3)
    s3.config["Rules"][0]["Status"] = "Disabled"
    assert describe_replication(s3.config).endswith("(paused)")
    p = plan(s3)
    assert [c.operation for c in p.calls] == ["PutBucketReplication"] and not replication_needs_name(p)


def test_role_changed_by_hand_is_put_back(world):
    s3 = FakeS3()
    run_apply(plan(s3), s3)
    s3.config["Role"] = f"arn:aws:iam::{ACCOUNT}:role/someone-elses"
    assert [c.operation for c in plan(s3).calls] == ["PutBucketReplication"]


# --- one-time copy ----------------------------------------------------------------------------------------------

def test_copy_job_reads_only_not_yet_copied_objects_of_the_folder(world):
    p = plan(existing=True, folder="raw")
    job = [c for c in p.calls if c.operation == "CreateJob"][0]
    assert job.service == "s3control"
    gen = job.parameters["ManifestGenerator"]["S3JobManifestGenerator"]
    assert gen["SourceBucket"] == f"arn:aws:s3:::{BUCKET}" and gen["ExpectedBucketOwner"] == ACCOUNT
    assert gen["Filter"] == {"EligibleForReplication": True, "ObjectReplicationStatuses": ["NONE", "FAILED"],
                             "MatchAnyStorageClass": ["STANDARD", "STANDARD_IA", "ONEZONE_IA", "INTELLIGENT_TIERING", "GLACIER_IR"],
                             "KeyNameConstraint": {"MatchAnyPrefix": ["raw/"]}}
    assert job.parameters["RoleArn"] == REPL_ROLE and job.parameters["ConfirmationRequired"] is False
    assert [c.operation for c in p.calls] == ["PutBucketReplication", "CreateJob"]


def test_copy_job_token_differs_for_another_request(world):
    a = [c for c in plan(existing=True).calls if c.operation == "CreateJob"][0].parameters["ClientRequestToken"]
    b = [c for c in plan(existing=True, folder="raw").calls if c.operation == "CreateJob"][0].parameters[
        "ClientRequestToken"]
    assert a != b and a.startswith("tw-s3-") and len(a) <= 64


def test_apply_with_a_copy_job_starts_it_once(world):
    s3, control = FakeS3(), FakeControl()
    assert run_apply(plan(s3, existing=True), s3, control).status == "done"
    assert len(control.jobs) == 1 and s3.made == ["PutBucketReplication"]
