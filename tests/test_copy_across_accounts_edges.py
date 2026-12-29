"""Copies between buckets of two accounts, with mixed ownership and encryption keys.
The tool has no file copy or move command between buckets: S3 replication
(`tw-s3 replicate`, with `--existing` for a one-time copy of what is there) is how data goes from a bucket to a bucket
of another account. These tests plan and apply it against a small stand-in AWS that keeps two accounts' buckets and
answers GetBucketLocation with ExpectedBucketOwner as S3 does (403 for another account's bucket, 404 for none).
No AWS calls; made-up names and documentation account numbers only."""

import copy

import pytest
from botocore.exceptions import ClientError

from conftest import ACCOUNT
from test_backup_coverage import FakeControl, run_apply
from tidewater_s3 import apply as apply_mod
from tidewater_s3 import replication as rep
from tidewater_s3.recipe import PlanRefused, TAG_MANAGED_BY
from tidewater_s3.replication import replication_needs_name, replication_plan
from tidewater_s3.settings import from_dict

THEIRS = "444455556666"
REGION = "us-east-1"
ROLE = f"arn:aws:iam::{ACCOUNT}:role/tidewater-s3-replication"
S = from_dict({"replication_role_arn": ROLE, "regions": ["us-east-1", "eu-west-1"], "replication_accounts": [THEIRS]})
SRC = "example-sales-reports-dev"
OURS = "example-sales-copies-dev"
FOREIGN = "example-partner-inbox"
OUR_KEY = f"arn:aws:kms:us-east-1:{ACCOUNT}:key/made-up-ours"
THEIR_KEY = f"arn:aws:kms:us-east-1:{THEIRS}:key/made-up-theirs"
FAR_KEY = f"arn:aws:kms:eu-west-1:{ACCOUNT}:key/made-up-far"


def err(code, status):
    return ClientError({"Error": {"Code": code, "Message": "made up"}, "ResponseMetadata": {"HTTPStatusCode": status}},
                       "GetBucketLocation")


def bucket(owner=ACCOUNT, region=REGION, algorithm="AES256", kms_key=None, ownership="BucketOwnerEnforced", lock=None,
           managed=True, versioning="Enabled"):
    return {"owner": owner, "region": region, "versioning": versioning, "object_ownership": ownership, "object_lock": lock,
            "encryption": {"algorithm": algorithm, "kms_key": kms_key},
            "tags": {TAG_MANAGED_BY: S.managed_by} if managed else {}}


class TwoAccounts:
    """Stand-in S3 for two accounts: a bucket belongs to one; a read naming the other owner is refused with 403."""

    def __init__(self):
        self.buckets = {SRC: bucket(), OURS: bucket(), FOREIGN: bucket(owner=THEIRS)}
        self.config = None
        self.made: list[str] = []
        self.asked: list[tuple[str, str]] = []   # (bucket, expected owner) of every location read

    def _mine(self, name, owner):
        self.asked.append((name, owner))
        if name not in self.buckets:
            raise err("NoSuchBucket", 404)
        if self.buckets[name]["owner"] != owner:
            raise err("AccessDenied", 403)
        return self.buckets[name]

    def client(self, region=REGION):
        return self

    def get_bucket_location(self, Bucket, ExpectedBucketOwner):
        b = self._mine(Bucket, ExpectedBucketOwner)
        return {"LocationConstraint": None if b["region"] == "us-east-1" else b["region"]}

    def describe(self, client, name, account):
        b = self._mine(name, account)
        return {k: copy.deepcopy(v) for k, v in b.items() if k not in ("owner", "region")}

    def get_bucket_request_payment(self, Bucket, ExpectedBucketOwner):
        return {"Payer": "BucketOwner"}

    def get_bucket_replication(self, Bucket, ExpectedBucketOwner):
        if not self.config:
            raise ClientError({"Error": {"Code": "ReplicationConfigurationNotFoundError", "Message": "made up"}},
                              "GetBucketReplication")
        return {"ReplicationConfiguration": copy.deepcopy(self.config)}

    def put_bucket_replication(self, Bucket, ExpectedBucketOwner, ReplicationConfiguration):
        self.made.append("PutBucketReplication")
        self.config = copy.deepcopy(ReplicationConfiguration)
        return {}


@pytest.fixture
def aws(monkeypatch):
    world = TwoAccounts()
    monkeypatch.setattr(rep, "describe", world.describe)
    return world


def plan(aws, destination=OURS, settings=S, **kw):
    return replication_plan(aws.client, aws, ACCOUNT, settings, SRC, REGION, destination, **kw)


def refused(aws, field, **kw):
    with pytest.raises(PlanRefused) as e:
        plan(aws, **kw)
    return e.value.problems[field]


def rule_of(p):
    put = [c for c in p.calls if c.operation == "PutBucketReplication"]
    assert len(put) == 1
    return put[0].parameters["ReplicationConfiguration"]["Rules"][0]


def notes(p):
    return " ".join(p.notes)


# --- whose bucket the destination is ----------------------------------------------------------------------------

def test_another_accounts_bucket_named_without_its_account_says_how_to_ask(aws):
    words = refused(aws, "destination", destination=FOREIGN)
    assert "this account cannot read it: if it is another account's bucket, give its account with --account" in words


def test_the_hint_names_the_setting_when_no_other_account_is_allowed(aws):
    s = from_dict({"replication_role_arn": ROLE})
    words = refused(aws, "destination", destination=FOREIGN, settings=s)
    assert "list that account in the setting replication_accounts" in words


def test_a_bucket_that_is_not_there_gets_no_account_hint(aws):
    words = refused(aws, "destination", destination="example-nowhere")
    assert "no bucket of this name" in words and "--account" not in words


def test_a_bucket_of_this_account_given_with_another_account_is_refused(aws):
    words = refused(aws, "account", destination=OURS, dest_account=THEIRS)
    assert f"{OURS} is a bucket in this account (us-east-1), not in account {THEIRS}" in words
    assert "leave out the account" in words
    assert (OURS, ACCOUNT) in aws.asked


def test_another_accounts_bucket_is_only_asked_about_under_this_account(aws):
    p = plan(aws, destination=FOREIGN, dest_account=THEIRS)
    assert {owner for _, owner in aws.asked} == {ACCOUNT}   # ExpectedBucketOwner is never the other account
    d = rule_of(p)["Destination"]
    assert d == {"Bucket": f"arn:aws:s3:::{FOREIGN}", "StorageClass": "STANDARD", "Account": THEIRS,
                 "AccessControlTranslation": {"Owner": "Destination"}}
    assert replication_needs_name(p) and "destination" not in p.before


def test_no_clear_answer_about_the_destination_does_not_stop_the_plan(aws):
    def busy(**kw):
        raise err("SlowDown", 503)
    calls = {"n": 0}
    real = aws.get_bucket_location

    def location(Bucket, ExpectedBucketOwner):
        calls["n"] += 1
        return busy() if Bucket == FOREIGN else real(Bucket=Bucket, ExpectedBucketOwner=ExpectedBucketOwner)
    aws.get_bucket_location = location
    p = plan(aws, destination=FOREIGN, dest_account=THEIRS)
    assert rule_of(p)["Destination"]["Account"] == THEIRS and calls["n"] == 1


def test_the_other_account_must_be_allowed_and_twelve_digits(aws):
    assert "replication_accounts" in refused(aws, "account", destination=FOREIGN, dest_account="777788889999")
    assert "twelve-digit" in refused(aws, "account", destination=FOREIGN, dest_account="4444-5555-6666")


def test_cross_account_plan_says_what_the_other_account_must_do(aws):
    text = notes(plan(aws, destination=FOREIGN, dest_account=THEIRS))
    assert f"The copies go to account {THEIRS}, which owns them" in text
    assert f"tw-s3 grant {FOREIGN} {ROLE} replicate" in text
    assert f"{FOREIGN} must have versioning on in account {THEIRS}" in text
    assert "stops the one-time copy" not in text


def test_one_time_copy_to_another_account_says_to_grant_first(aws):
    p = plan(aws, destination=FOREIGN, dest_account=THEIRS, existing=True)
    assert [c.operation for c in p.calls] == ["PutBucketReplication", "CreateJob"]
    assert "Do that before you apply: with every file failing, S3 stops the one-time copy, and its $0.25 is charged" \
        in notes(p)


# --- mixed ownership in the source ------------------------------------------------------------------------------

@pytest.mark.parametrize("ownership", ["BucketOwnerPreferred", "ObjectWriter"])
@pytest.mark.parametrize("dest,account", [(OURS, ""), (FOREIGN, THEIRS)])
def test_acls_on_says_files_of_other_accounts_fail(aws, ownership, dest, account):
    aws.buckets[SRC]["object_ownership"] = ownership
    text = notes(plan(aws, destination=dest, dest_account=account))
    assert "a file another account uploaded may belong to that account" in text and "FAILED" in text
    assert "more than half" not in text
    text = notes(plan(aws, destination=dest, dest_account=account, existing=True))
    assert "The one-time copy stops as a whole once more than half of the files it tried have failed" in text


def test_acls_off_says_nothing_of_other_owners(aws):
    assert "another account uploaded" not in notes(plan(aws, existing=True))


# --- encryption keys --------------------------------------------------------------------------------------------

@pytest.mark.parametrize("algorithm,key", [("aws:kms", OUR_KEY), ("aws:kms", None), ("aws:kms:dsse", None)])
def test_kms_source_to_another_account_is_refused_plainly(aws, algorithm, key):
    aws.buckets[SRC]["encryption"] = {"algorithm": algorithm, "kms_key": key}
    words = refused(aws, "account", destination=FOREIGN, dest_account=THEIRS)
    assert f"{SRC} encrypts with a KMS key" in words and "not offered yet" in words
    assert f"a key in account {THEIRS}" in words and "Copy to a managed bucket in this account instead" in words
    words = refused(aws, "account", destination=FOREIGN, dest_account=THEIRS, existing=True)
    assert "not offered yet" in words


def test_kms_source_to_our_bucket_with_our_key(aws):
    aws.buckets[SRC]["encryption"] = {"algorithm": "aws:kms", "kms_key": OUR_KEY}
    aws.buckets[OURS]["encryption"] = {"algorithm": "aws:kms", "kms_key": OUR_KEY}
    p = plan(aws)
    r = rule_of(p)
    assert r["Destination"]["EncryptionConfiguration"] == {"ReplicaKmsKeyID": OUR_KEY}
    assert r["SourceSelectionCriteria"] == {"SseKmsEncryptedObjects": {"Status": "Enabled"}}
    assert "belongs to account" not in notes(p) and "KMS key of its own" not in notes(p)


def test_destination_key_of_another_account_is_named(aws):
    aws.buckets[SRC]["encryption"] = {"algorithm": "aws:kms", "kms_key": OUR_KEY}
    aws.buckets[OURS]["encryption"] = {"algorithm": "aws:kms", "kms_key": THEIR_KEY}
    p = plan(aws)
    assert rule_of(p)["Destination"]["EncryptionConfiguration"] == {"ReplicaKmsKeyID": THEIR_KEY}
    assert f"{OURS}'s KMS key belongs to account {THEIRS}. Its key policy there must let this account's replication " \
           f"role ({ROLE}) encrypt with it" in notes(p)


def test_destination_key_in_another_region_is_refused(aws):
    aws.buckets[SRC]["encryption"] = {"algorithm": "aws:kms", "kms_key": OUR_KEY}
    aws.buckets[OURS]["encryption"] = {"algorithm": "aws:kms", "kms_key": FAR_KEY}
    words = refused(aws, "destination")
    assert f"{OURS}'s KMS key is in eu-west-1" in words and "own region (us-east-1)" in words


def test_destination_key_by_bare_id_is_taken_as_its_own_region(aws):
    aws.buckets[SRC]["encryption"] = {"algorithm": "aws:kms", "kms_key": OUR_KEY}
    aws.buckets[OURS]["encryption"] = {"algorithm": "aws:kms", "kms_key": "made-up-key-id"}
    assert rule_of(plan(aws))["Destination"]["EncryptionConfiguration"] == {"ReplicaKmsKeyID": "made-up-key-id"}


def test_destination_in_another_region_with_its_own_regions_key(aws):
    aws.buckets[SRC]["encryption"] = {"algorithm": "aws:kms", "kms_key": OUR_KEY}
    aws.buckets[OURS].update(region="eu-west-1", encryption={"algorithm": "aws:kms", "kms_key": FAR_KEY})
    p = plan(aws)
    assert rule_of(p)["Destination"]["EncryptionConfiguration"] == {"ReplicaKmsKeyID": FAR_KEY}
    assert "From us-east-1 to eu-west-1" in notes(p)


@pytest.mark.parametrize("dest_enc", [{"algorithm": "aws:kms", "kms_key": OUR_KEY}, {"algorithm": "aws:kms", "kms_key": None}])
def test_plain_source_to_a_kms_destination_says_the_copies_keep_s3_keys(aws, dest_enc):
    aws.buckets[OURS]["encryption"] = dest_enc
    p = plan(aws)
    r = rule_of(p)
    assert "EncryptionConfiguration" not in r["Destination"] and "SourceSelectionCriteria" not in r
    assert f"{SRC} encrypts with S3-managed keys, so S3 keeps its copies that way: they are not encrypted with " \
           f"{OURS}'s KMS key" in notes(p)


def test_plain_to_plain_says_nothing_of_the_destinations_key(aws):
    assert "not encrypted with" not in notes(plan(aws))


@pytest.mark.parametrize("dest,account", [(OURS, ""), (FOREIGN, THEIRS)])
def test_plain_source_says_files_with_their_own_kms_key_are_left_out(aws, dest, account):
    text = notes(plan(aws, destination=dest, dest_account=account))
    assert f"A file uploaded to {SRC} with a KMS key of its own" in text and "does not mark it FAILED" in text
    assert f"tw-s3 files {SRC} --encryption" in text


def test_kms_source_needs_a_kms_destination(aws):
    aws.buckets[SRC]["encryption"] = {"algorithm": "aws:kms", "kms_key": OUR_KEY}
    assert "the destination must too" in refused(aws, "destination")


# --- object lock and versioning across accounts ----------------------------------------------------------------

def test_locked_source_to_another_account_names_the_lock(aws):
    aws.buckets[SRC]["object_lock"] = {"mode": "GOVERNANCE", "days": 7}
    assert f"{FOREIGN} must have it on too" in notes(plan(aws, destination=FOREIGN, dest_account=THEIRS))


def test_locked_source_to_our_unlocked_bucket_is_refused(aws):
    aws.buckets[SRC]["object_lock"] = {"mode": "GOVERNANCE", "days": 7}
    assert "object lock" in refused(aws, "destination")


def test_unmanaged_destination_in_this_account_is_refused(aws):
    aws.buckets[OURS]["tags"] = {}
    assert "manages" in refused(aws, "destination")


# --- apply ------------------------------------------------------------------------------------------------------

@pytest.fixture
def rebuilt(monkeypatch, aws):
    monkeypatch.setattr(apply_mod, "replication_plan",
                        lambda client_for, client, *a: replication_plan(aws.client, client, *a))
    return aws


def test_apply_to_another_account_sets_the_rule_and_reads_it_back(rebuilt):
    p = plan(rebuilt, destination=FOREIGN, dest_account=THEIRS, existing=True)
    control = FakeControl()
    r = run_apply(p, rebuilt, control)
    assert r.status == "done" and rebuilt.made == ["PutBucketReplication"] and len(control.jobs) == 1
    assert rebuilt.config["Rules"][0]["Destination"]["Account"] == THEIRS


def test_apply_refused_when_the_destination_turned_out_to_be_ours(rebuilt):
    p = plan(rebuilt, destination=FOREIGN, dest_account=THEIRS)
    rebuilt.buckets[FOREIGN]["owner"] = ACCOUNT     # say the name was taken again in this account
    r = run_apply(p, rebuilt)
    assert r.status == "refused" and rebuilt.made == [] and "Nothing was changed" in r.message


def test_apply_refused_when_the_source_turned_to_kms(rebuilt):
    p = plan(rebuilt, destination=FOREIGN, dest_account=THEIRS)
    rebuilt.buckets[SRC]["encryption"] = {"algorithm": "aws:kms", "kms_key": OUR_KEY}
    r = run_apply(p, rebuilt)
    assert r.status == "refused" and rebuilt.made == []
