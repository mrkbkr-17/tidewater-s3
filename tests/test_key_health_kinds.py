"""The KMS key of a directory bucket and of a table bucket: turned off, being deleted, gone or another AWS account's, it
is named with what to do, as for an ordinary bucket.

Offline: sample mode's made-up account answers S3, S3 Tables and KMS from memory. No boto3 session, no network.
"""

from __future__ import annotations

import io
import json
from dataclasses import replace
from datetime import datetime, timezone

import pytest
from tidewater_toolkit.serve import Person

from tidewater_s3 import cli
from tidewater_s3 import key_health as K
from tidewater_s3 import sample as SM
from tidewater_s3 import tables as T
from tidewater_s3.apply import apply_plan
from tidewater_s3.check import check
from tidewater_s3.plan import Plan
from tidewater_s3.recipe import BucketRequest, build_plan
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings
from tidewater_s3.web import BucketsTool

ME = Person("sam-rivera", "Sam", ("admin",))
REGION, OTHER = "us-east-1", "444455556666"
WHEN = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
LAKE, HAND = "ledger-lake", SM.SAMPLE_HAND_TABLE_BUCKET
CACHE = "example-keys--use1-az4--x-s3"


@pytest.fixture
def sm(tmp_path, monkeypatch):
    import boto3

    def no_session(*a, **k):
        raise AssertionError("sample mode made a boto3 session")
    monkeypatch.setattr(boto3, "Session", no_session)
    monkeypatch.setattr(boto3, "client", no_session)
    s = Sample(Settings(), folder=tmp_path / "state")
    yield s
    s.close()


def acct(sm):
    return sm.aws.account_id()


def states(sm):
    return sm.aws.world.key_states


def run(sm, p):
    p = Plan.from_dict(json.loads(json.dumps(p.to_dict())), check_sum=False)
    result = apply_plan(p, sm.aws.s3(p.region), acct(sm), settings=sm.settings,
                        target_for=lambda service, r: sm.aws.client(service, r))
    assert result.status == "done", result.message


# ------------------------------------------------------------ what to do, for each kind

def test_a_key_that_is_gone_says_what_to_do_for_the_kind_of_bucket():
    gone = K.Key("k", "not there (deleted?)", "Not there", K.NEW_KEY)
    assert K.of_kind(gone, "table").fix == K.NEW_KEY_FOR["table"] and "kms_keys" not in K.of_kind(gone, "table").fix
    assert "tw-s3 new --kind express" in K.of_kind(gone, "directory").fix
    theirs = K.Key("k", "another AWS account's, and not there", "x", f"Ask that account's admin. {K.NEW_KEY}", True)
    assert K.of_kind(theirs, "table").fix.startswith("Ask that account's admin. This tool does not change")


def test_other_answers_are_the_same_for_every_kind():
    off = K.Key("k", "disabled", "Disabled", "Turn it on: aws kms enable-key --region r --key-id k")
    assert K.of_kind(off, "table") is off and K.of_kind(off, "directory") is off
    assert K.of_kind(None, "table") is None and K.of_kind(K.Key("k"), "directory") == K.Key("k")


# ------------------------------------------------------------ table buckets

@pytest.fixture
def lake(sm):
    """A table bucket of the tool's on the region's KMS key; gives the key's ARN as the bucket has it."""
    run(sm, T.plan_tables(sm.aws, acct(sm), sm.settings, "new", LAKE, owner="finance", environment="dev",
                          sensitivity="confidential"))
    return sm.aws.world.table_buckets[REGION, LAKE]["encryption"]["kmsKeyArn"]


def show(sm, name=LAKE):
    return T.show(sm.aws, acct(sm), sm.settings, name)


def page(sm, name=LAKE):
    t = BucketsTool(sm.settings, sm.aws, sm.state)
    t.sample = True
    doc = t.page(f"tables/{name}", {}, ME)
    return doc, {f["label"]: f for f in doc["facts"]}


def test_a_table_bucket_whose_key_works_says_nothing(sm, lake):
    doc = show(sm)
    assert doc["status"] == "ok" and "key_trouble" not in doc and "KMS key:" not in T.show_text(doc)
    assert K.SETTING not in page(sm)[1]


def test_a_table_bucket_on_s3_managed_keys_asks_kms_nothing(sm, monkeypatch):
    real = sm.aws.client

    def client(service, region):
        assert service != "kms", "KMS was asked about a bucket without a key of its own"
        return real(service, region)
    monkeypatch.setattr(sm.aws, "client", client)
    assert "key_trouble" not in show(sm, SM.SAMPLE_TABLE_BUCKET)


def test_a_table_buckets_key_turned_off_is_named_in_show_and_on_its_page(sm, lake):
    states(sm)[lake] = {"KeyState": "Disabled"}
    doc = show(sm)
    assert doc["status"] == "differs"
    assert doc["differences"] == [{"setting": "KMS key", "expected": "a key S3 can use", "found": "disabled"}]
    assert doc["key_trouble"]["trouble"] == "disabled" and doc["key_trouble"]["says"].startswith("Disabled: S3 cannot read files")
    text = T.show_text(doc)
    assert "  KMS key: Disabled: " in text and text.count("KMS key: Disabled") == 1
    line = next(x for x in text.splitlines() if x.startswith("  KMS key: "))
    assert line.endswith(f"aws kms enable-key --region {REGION} --key-id {lake}")      # the command last, as it is
    web, facts = page(sm)
    assert facts[K.SETTING]["value"].startswith("Disabled: ") and "enable-key" in facts[K.SETTING]["details"]
    assert web["tone"] == "attention" and web["status"] == "Differs from its record"


def test_a_table_buckets_key_being_deleted_gives_the_day(sm, lake):
    states(sm)[lake] = {"KeyState": "PendingDeletion", "DeletionDate": WHEN}
    doc = show(sm)
    assert doc["key_trouble"]["trouble"] == "being deleted on 2026-12-30" and "cancel-key-deletion" in doc["key_trouble"]["fix"]
    json.dumps(doc)     # nothing in it that --json cannot write


def test_a_table_buckets_key_that_is_gone_does_not_point_at_the_settings(sm, lake):
    states(sm)[lake] = "NotFoundException"
    doc = show(sm)
    assert doc["key_trouble"]["trouble"] == "not there (deleted?)" and doc["status"] == "differs"
    assert "put-table-bucket-encryption" in doc["key_trouble"]["fix"] and "kms_keys" not in doc["key_trouble"]["fix"]
    assert "repair plan" not in T.show_text(doc) and T.show_text(doc).count("..") == 0


def test_a_table_bucket_made_by_hand_has_the_line_and_stays_listed_only(sm):
    theirs = f"arn:aws:kms:eu-west-1:{OTHER}:key/00000000-1111-2222-3333-44444444abc1"
    sm.aws.world.table_buckets["eu-west-1", HAND]["encryption"] = {"sseAlgorithm": "aws:kms", "kmsKeyArn": theirs}
    states(sm)[theirs] = {"KeyState": "Disabled"}
    doc = show(sm, HAND)
    assert doc["status"] == "by hand" and doc["differences"] == []
    assert doc["key_trouble"]["trouble"] == "another AWS account's, disabled"
    assert doc["key_trouble"]["fix"].startswith("Ask that account's admin to turn it on")
    assert OTHER not in doc["key_trouble"]["says"]
    assert page(sm, HAND)[0]["status"].startswith("Made by hand")


@pytest.mark.parametrize("answer,says", [("ThrottlingException", "Could not be looked at just now."),
                                         ("AccessDeniedException", "Could not be looked at: the tool's role may not read "
                                                                   "this key (kms:DescribeKey).")])
def test_a_key_that_cannot_be_looked_at_is_said_and_is_no_difference(sm, lake, answer, says):
    states(sm)[lake] = answer
    doc = show(sm)
    assert doc["status"] == "ok" and doc["differences"] == []
    assert doc["key_trouble"]["says"] == says and doc["key_trouble"]["trouble"] == ""
    assert f"  KMS key: {says}" in T.show_text(doc)


def test_tables_show_json_has_the_key_and_fits_its_schema(sm, lake, monkeypatch):
    import schema_check as SC       # the kept shape of tw-s3 tables --json
    states(sm)[lake] = {"KeyState": "Disabled"}
    monkeypatch.setattr(cli.LAST_GOOD, "load", lambda path=None, **k: (sm.settings, "", []))
    out = io.StringIO()
    assert cli.main(["tables", "show", LAKE, "--json"], aws=sm.aws, out=out, err=io.StringIO(), inp=io.StringIO("")) == 0
    doc = json.loads(out.getvalue())
    assert set(doc["key_trouble"]) == {"trouble", "says", "fix"}
    assert SC.against(doc, SC.command_schema("tables", doc)) == []


# ------------------------------------------------------------ directory buckets

@pytest.fixture
def cache(sm):
    """A directory bucket of the tool's on a KMS key of its own; gives the key's ARN."""
    key = f"arn:aws:kms:{REGION}:{acct(sm)}:key/1234abcd-12ab-34cd-56ef-1234567890ab"
    sm.settings = replace(sm.settings, kms_keys={**sm.settings.kms_keys, REGION: key})
    run(sm, build_plan(BucketRequest("example", "keys", "dev", "confidential", 30, REGION), sm.settings,
                       chosen_name="example-keys", kind="express", zone="use1-az4"))
    return key


def entry(sm, kms=True, name=CACHE):
    aws = sm.aws
    found = check(aws.s3, acct(sm), sm.settings, control_for=lambda r: aws.client("s3control", r),
                  kms_for=(lambda r: aws.client("kms", r)) if kms else None)
    return next(b for b in found.buckets if b["bucket"] == name), found


def test_a_directory_bucket_whose_key_works_is_as_the_recipe_says(sm, cache):
    found, result = entry(sm)
    assert found["status"] == "ok" and found["message"] == "As the recipe says." and not result.errors


def test_a_directory_buckets_key_turned_off_is_a_difference_of_the_check(sm, cache):
    states(sm)[cache] = {"KeyState": "Disabled"}
    found, result = entry(sm)
    assert not result.clean and found["status"] == "differs" and found["kind"] == "express"
    assert found["differences"] == [{"setting": "KMS key", "expected": "a key S3 can use", "found": "disabled"}]
    assert found["message"].startswith("Its settings are as the recipe says, but its KMS key needs a look. "
                                       "KMS key: Disabled: ")
    assert found["message"].endswith(f"aws kms enable-key --region {REGION} --key-id {cache}")


def test_a_directory_buckets_key_that_is_gone_says_to_make_a_new_bucket(sm, cache):
    states(sm)[cache] = "NotFoundException"
    found, _ = entry(sm)
    assert found["differences"][0]["found"] == "not there (deleted?)"
    assert "tw-s3 new --kind express" in found["message"] and "repair plan" not in found["message"]


def test_a_directory_buckets_key_trouble_is_added_to_its_other_differences(sm, cache):
    states(sm)[cache] = {"KeyState": "PendingDeletion", "DeletionDate": WHEN}
    sm.aws.world.buckets[CACHE]["config"].pop("policy")
    found, _ = entry(sm)
    assert found["message"].startswith("Express settings differ") and "KMS key: Being deleted: " in found["message"]
    assert [d["setting"] for d in found["differences"]][-1] == "KMS key" and len(found["differences"]) == 2


def test_a_directory_bucket_on_s3_managed_keys_and_a_check_without_kms_ask_nothing(sm, cache):
    states(sm)[cache] = {"KeyState": "Disabled"}
    assert entry(sm, kms=False)[0]["status"] == "ok"                 # as before: KMS is not asked
    assert entry(sm, name="example-cache--use1-az4--x-s3")[0]["status"] == "ok"      # the sample's own, on S3's keys


def test_a_key_that_cannot_be_looked_at_leaves_the_directory_bucket_as_it_reads(sm, cache):
    states(sm)[cache] = "AccessDeniedException"
    found, result = entry(sm)
    assert found["status"] == "ok" and found["differences"] == [] and not result.errors
    assert found["message"].endswith("Its KMS key could not be looked at: the tool's role may not read it.")
