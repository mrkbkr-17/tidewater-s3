"""Change and apply steps coverage: plans for buckets that already exist (change, adopt, fix, delete, request
metrics) and applying them, with a fake AWS client: sample mode's made-up account behind a wrapper that keeps
every call and can make chosen calls fail (always, once, or only after the first write) or be accepted and not
kept. Dry runs, partial failures, refusals and read-back. boto3 and the network fail the tests; no AWS calls."""

from __future__ import annotations

import io
import json
import socket
from dataclasses import replace
from datetime import datetime, timezone

import pytest
from tidewater_toolkit.aws import BUSY

import tidewater_s3.cli as cli
from tidewater_s3.apply import apply_plan, needs_name
from tidewater_s3.apply import ALL_MADE
from tidewater_s3.change import (bucket_region, bucket_tags, emptiness, locate, plan_adopt, plan_change, plan_delete,
                                 plan_fix, plan_metrics, request_metrics_on)
from tidewater_s3.cli import EXIT_OK, main
from tidewater_s3.grants import Grant
from tidewater_s3.recipe import BucketRequest, PlanRefused
from tidewater_s3.sample import Sample, SampleAws, SampleError
from tidewater_s3.settings import Settings
from tidewater_s3.verify import describe
from tidewater_s3.web import BucketsTool
from tidewater_toolkit.serve import Person

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
PERSON = Person("someone", "admin")
WRITES = ("put_", "create_", "delete_", "update_", "revoke_", "start_")
NO_SLEEP = {"sleep": lambda s: None}
SIMPLE = "chen-li-dev-use1-a9r4"           # personal, internal, 30 days, nothing else
GRANTED = "crm-prod-use1-k3x9"             # internal, a read grant to a made-up member account, people's tags
EMPTYING = "campaigns-qa-use1-m4q1"        # S3 is emptying it
UNMANAGED = "old-website-backup-2019"
EU = "models-prod-euw1-t8n5"


class Faulty(SampleAws):
    """Sample mode's made-up AWS with a recorder and chosen faults.

    fail[method] = code: every call of it fails; fail_once[method] = code: the next one does;
    fail_after_write[method] = code: fails once anything has been written; lose: puts accepted and not kept;
    location: what get_bucket_location answers instead."""

    def __init__(self, inner: SampleAws) -> None:
        super().__init__(inner.world, inner.members)
        self.seen: list[tuple[str, str, dict]] = []
        self.fail: dict[str, str] = {}
        self.fail_once: dict[str, str] = {}
        self.fail_after_write: dict[str, str] = {}
        self.lose: set[str] = set()
        self.location: dict | None = None

    def client(self, service, region):
        real, me = super().client(service, region), self

        class Watched:
            def __getattr__(self, name):
                fn = getattr(real, name)
                if not callable(fn) or name.startswith("_"):
                    return fn

                def call(*a, **k):
                    me.seen.append((service, name, k))
                    if name in me.fail:
                        raise SampleError(me.fail[name])
                    if name in me.fail_once:
                        raise SampleError(me.fail_once.pop(name))
                    if name in me.fail_after_write and me.writes()[:-1 if name.startswith(WRITES) else None]:
                        raise SampleError(me.fail_after_write[name])
                    if name in me.lose:
                        return {}
                    if name == "get_bucket_location" and me.location is not None:
                        return dict(me.location)
                    return fn(*a, **k)
                return call
        return Watched()

    def writes(self) -> list[str]:
        return [m for _, m, _k in self.seen if m.startswith(WRITES)]

    def reset(self) -> None:
        self.seen.clear()


@pytest.fixture
def no_aws(monkeypatch):
    import boto3

    def refused(*a, **k):
        raise AssertionError("reached for AWS or the network")
    monkeypatch.setattr(boto3, "Session", refused)
    monkeypatch.setattr(boto3, "client", refused)
    monkeypatch.setattr(socket.socket, "connect", refused)
    monkeypatch.setattr(socket, "create_connection", refused)


@pytest.fixture
def sample(no_aws, tmp_path, monkeypatch):
    sm = Sample(Settings(token_file=str(tmp_path / "console.token"), tag_rules_file=str(tmp_path / "tags.toml")),
                now=lambda: NOW, folder=tmp_path / "state")
    monkeypatch.setattr(cli.LAST_GOOD, "load", lambda path=None, **k: (sm.settings, "", []))
    yield sm
    sm.close()


@pytest.fixture
def aws(sample):
    return Faulty(sample.aws)


@pytest.fixture
def account(sample):
    return sample.aws.account_id()


@pytest.fixture
def S(sample):
    return sample.settings


def tags_of(aws, bucket):
    return {t["Key"]: t["Value"] for t in aws.world.buckets[bucket]["config"].get("tagging", {}).get("TagSet", [])}


def set_tags(aws, bucket, tags):
    aws.world.buckets[bucket]["config"]["tagging"] = {"TagSet": [{"Key": k, "Value": v} for k, v in tags.items()]}


def ops(plan):
    return [c.operation for c in plan.calls]


def apply(plan, aws, account, S, **kw):
    return apply_plan(plan, aws.s3(plan.region), account, settings=S,
                      target_for=lambda service, r: aws.client(service, r),
                      kms_for=lambda r: aws.client("kms", r), **{**NO_SLEEP, **kw})


def run(argv, aws):
    out, err = io.StringIO(), io.StringIO()
    code = main(argv, aws=aws, out=out, err=err, inp=io.StringIO(""))
    return code, out.getvalue() + err.getvalue()


def describe_now(aws, account, bucket=SIMPLE):
    return describe(aws.s3("us-east-1"), bucket, account)


def change60(aws, account, S, bucket=SIMPLE, **kw):
    return plan_change(aws.s3, account, S, bucket, retention_days=60, **kw)


# ------------------------------------------------------------ finding the bucket

def test_a_name_s3_would_refuse_is_refused_before_anything_is_read(aws, account, S):
    for bad in ("Not_A_Bucket", "ab", "-starts-with-hyphen", "x" * 64, None, 42):
        with pytest.raises(PlanRefused, match="not an S3 bucket name"):
            plan_change(aws.s3, account, S, bad)
    assert aws.seen == []


def test_a_bucket_that_is_not_there_or_not_ours_is_refused_in_plain_words(aws, account, S):
    with pytest.raises(PlanRefused, match="no bucket of this name"):
        plan_change(aws.s3, account, S, "no-such-made-up-bucket")
    with pytest.raises(PlanRefused, match="another account"):
        plan_change(aws.s3, "123456789012", S, SIMPLE)
    aws.fail["get_bucket_location"] = "403"
    with pytest.raises(PlanRefused, match="another account"):
        plan_change(aws.s3, account, S, SIMPLE)
    assert aws.writes() == []


def test_any_other_failing_read_while_finding_the_bucket_is_not_taken_for_an_answer(aws, account, S):
    aws.fail["get_bucket_location"] = "InternalError"
    with pytest.raises(SampleError):
        bucket_region(aws.s3("us-east-1"), SIMPLE, account)


@pytest.mark.parametrize("answer, region", [({"LocationConstraint": None}, "us-east-1"),
                                            ({}, "us-east-1"),
                                            ({"LocationConstraint": "EU"}, "eu-west-1"),
                                            ({"LocationConstraint": "ap-south-2"}, "ap-south-2")])
def test_the_region_s3_answers_including_irelands_former_name(aws, account, answer, region):
    aws.location = answer
    assert bucket_region(aws.s3("us-east-1"), SIMPLE, account) == region


def test_locate_asks_the_default_region_then_works_in_the_buckets_own(aws, account, S):
    region, client = locate(aws.s3, S, EU, account)
    assert region == "eu-west-1"
    client.get_bucket_versioning(Bucket=EU, ExpectedBucketOwner=account)
    assert [m for _, m, _k in aws.seen] == ["get_bucket_location", "get_bucket_versioning"]


def test_bucket_tags_reads_none_as_empty_and_does_not_hide_other_failures(aws, account):
    s3 = aws.s3("us-east-1")
    aws.world.buckets[SIMPLE]["config"].pop("tagging")
    assert bucket_tags(s3, SIMPLE, account) == {}
    aws.fail["get_bucket_tagging"] = "AccessDenied"
    with pytest.raises(SampleError):
        bucket_tags(s3, SIMPLE, account)


def test_emptiness_names_what_the_bucket_holds_and_reads_at_most_one_entry(aws, account):
    s3 = aws.s3("us-east-1")
    assert emptiness(s3, SIMPLE, account) == "it holds objects or earlier versions of objects"
    aws.world.profiles.pop(SIMPLE)
    aws.reset()
    assert emptiness(s3, SIMPLE, account) is None
    calls = [(m, k) for _, m, k in aws.seen]
    assert calls[0][1]["MaxKeys"] == 1 and calls[1][1]["MaxUploads"] == 1
    answers = {"list_object_versions": {"DeleteMarkers": [{"Key": "made-up"}]}}
    fake = type("S3", (), {"list_object_versions": lambda self, **k: answers["list_object_versions"],
                           "list_multipart_uploads": lambda self, **k: {"Uploads": [{"Key": "made-up"}]}})()
    assert "delete markers" in emptiness(fake, SIMPLE, account)
    answers["list_object_versions"] = {}
    assert "unfinished uploads" in emptiness(fake, SIMPLE, account)


# ------------------------------------------------------------ change: refusals

def test_change_refuses_a_bucket_this_tool_does_not_manage(aws, account, S):
    with pytest.raises(PlanRefused, match="adopt it first"):
        plan_change(aws.s3, account, S, UNMANAGED)
    set_tags(aws, SIMPLE, {**tags_of(aws, SIMPLE), "ManagedBy": "another-tool"})
    with pytest.raises(PlanRefused, match="adopt it first"):
        plan_change(aws.s3, account, S, SIMPLE)
    assert aws.writes() == []


def test_change_refuses_a_bucket_whose_recipe_tags_were_removed_by_hand(aws, account, S):
    set_tags(aws, SIMPLE, {k: v for k, v in tags_of(aws, SIMPLE).items() if k != "RetentionDays"})
    with pytest.raises(PlanRefused, match="adopt it again to repair them"):
        plan_change(aws.s3, account, S, SIMPLE)


def test_change_refuses_a_bucket_s3_is_emptying(aws, account, S):
    with pytest.raises(PlanRefused, match="stop emptying first"):
        change60(aws, account, S, EMPTYING)


@pytest.mark.parametrize("owner", ["Sales", "a", "x" * 80, "sales--team", "9sales", "sales_team"])
def test_change_refuses_an_owner_s3_tags_would_not_take(aws, account, S, owner):
    with pytest.raises(PlanRefused) as e:
        plan_change(aws.s3, account, S, SIMPLE, owner=owner)
    assert "owner" in e.value.problems


def test_a_blank_owner_keeps_the_owner(aws, account, S):
    plan = plan_change(aws.s3, account, S, SIMPLE, owner="   ")
    assert plan.expected["tags"]["Owner"] == "chen-li"


@pytest.mark.parametrize("bucket, to", [(SIMPLE, "public"), ("ledger-prod-use1-f2a8", "internal"),
                                        ("ledger-prod-use1-f2a8", "public")])
def test_change_never_lowers_sensitivity(aws, account, S, bucket, to):
    with pytest.raises(PlanRefused, match="would loosen the bucket"):
        plan_change(aws.s3, account, S, bucket, sensitivity=to)
    assert aws.writes() == []


def test_change_refuses_leaving_a_kms_sensitivity_even_when_the_list_says_up(aws, account, S):
    s = replace(S, sensitivities=("public", "internal", "restricted", "confidential"),
                kms_sensitivities=("confidential",))
    with pytest.raises(PlanRefused, match="would loosen"):
        plan_change(aws.s3, account, s, "ledger-prod-use1-f2a8", sensitivity="restricted")


def test_a_sensitivity_not_in_the_settings_is_refused_by_the_recipe(aws, account, S):
    with pytest.raises(PlanRefused):
        plan_change(aws.s3, account, S, SIMPLE, sensitivity="top-secret")
    assert aws.writes() == []


def test_changing_encryption_while_access_is_granted_is_refused(aws, account, S):
    with pytest.raises(PlanRefused, match="revoke access before changing encryption"):
        plan_change(aws.s3, account, S, GRANTED, sensitivity="confidential")
    assert aws.writes() == []


@pytest.mark.parametrize("spec", ["", "landing=x", "landing=-1", "../up", "Landing Zone"])
def test_a_folder_that_is_not_a_folder_is_refused(aws, account, S, spec):
    with pytest.raises(PlanRefused) as e:
        plan_change(aws.s3, account, S, SIMPLE, add_folders=[spec])
    assert "folders" in e.value.problems


def test_removing_a_folder_it_does_not_have_is_refused(aws, account, S):
    with pytest.raises(PlanRefused, match="no folder 'nope' to remove"):
        plan_change(aws.s3, account, S, GRANTED, remove_folders=["nope"])


def test_removing_a_folder_drops_its_rule_and_its_tag(aws, account, S):
    plan = plan_change(aws.s3, account, S, GRANTED, remove_folders=["/landing/"])
    assert plan.expected["tags"]["Folders"] == "raw curated"
    assert not any(r.get("prefix") == "landing/" for r in plan.expected["lifecycle"].values())
    assert "PutBucketLifecycleConfiguration" in ops(plan) and "PutBucketTagging" in ops(plan)


def test_problems_with_several_fields_come_back_together(aws, account, S):
    with pytest.raises(PlanRefused) as e:
        plan_change(aws.s3, account, S, SIMPLE, owner="Bad Owner", sensitivity="public", add_folders=["landing=x"],
                    remove_tags=["nope"])
    assert set(e.value.problems) == {"owner", "sensitivity", "folders", "tags"}


@pytest.mark.parametrize("key, words", [("TwSizeLimitGB", "tw-s3 limit"), ("TwGrant077f75eedaefa494ac70ed2c", "set by the tool"),
                                        ("ManagedBy", "set by the tool"), ("Owner", "set by the tool"),
                                        ("nope", "no tag 'nope'")])
def test_tags_the_tool_keeps_or_that_are_not_there_cannot_be_removed(aws, account, S, key, words):
    with pytest.raises(PlanRefused, match=words):
        plan_change(aws.s3, account, S, GRANTED, remove_tags=[key])


def test_a_persons_own_tag_is_removed_and_the_rest_kept(aws, account, S):
    plan = plan_change(aws.s3, account, S, GRANTED, remove_tags=["reviewed"])
    tags = plan.expected["tags"]
    assert "reviewed" not in tags and tags["cost-center"] == "cc-1001"
    assert any(k.startswith("TwGrant") for k in tags)
    assert ops(plan) == ["PutBucketTagging"]


def test_a_bad_tag_to_set_is_refused(aws, account, S):
    with pytest.raises(PlanRefused):
        plan_change(aws.s3, account, S, SIMPLE, set_tags={"aws:made-up": "x"})


def test_more_than_fifty_tags_is_refused(aws, account, S):
    with pytest.raises(PlanRefused, match="50 tags"):
        plan_change(aws.s3, account, S, SIMPLE, set_tags={f"k{i}": "v" for i in range(50)})


def test_form_rows_replace_the_persons_tags_and_keep_the_tools_hidden_ones(aws, account, S):
    plan = plan_change(aws.s3, account, S, GRANTED, own_tags=[{"key": "team", "value": "made-up"}])
    tags = plan.expected["tags"]
    assert tags["team"] == "made-up" and "cost-center" not in tags
    assert any(k.startswith("TwGrant") for k in tags)


def test_form_rows_that_are_refused_say_why_and_nothing_is_planned(aws, account, S):
    with pytest.raises(PlanRefused) as e:
        plan_change(aws.s3, account, S, GRANTED, own_tags=[{"key": "aws:x", "value": "y"}])
    assert e.value.problems


# ------------------------------------------------------------ change: what the plan says

def test_nothing_to_change_says_so_and_has_no_calls(aws, account, S):
    plan = plan_change(aws.s3, account, S, SIMPLE)
    assert plan.calls == () and any("Nothing to do" in n for n in plan.notes)
    assert plan.action == "change" and plan.before["tags"] == tags_of(aws, SIMPLE)


def test_retention_down_names_what_s3_removes(aws, account, S):
    plan = change60(aws, account, S, GRANTED)
    assert ops(plan) == ["PutBucketTagging", "PutBucketLifecycleConfiguration"]
    plan = plan_change(aws.s3, account, S, GRANTED, retention_days=90)
    assert any("Retention goes down from 365 to 90" in n for n in plan.notes)


def test_folder_with_fewer_days_is_named(aws, account, S):
    plan = plan_change(aws.s3, account, S, GRANTED, add_folders=["landing=7", "raw=300", "new=3"])
    notes = " ".join(plan.notes)
    assert "landing/ older than 7 days" in notes and "new/ older than 3 days" in notes
    assert "raw/ older than 300 days" in notes          # it had no days of its own: the bucket's 365
    longer = " ".join(plan_change(aws.s3, account, S, GRANTED, add_folders=["landing=60"]).notes)
    assert "landing/ older than" not in longer


@pytest.mark.parametrize("days, words", [(3, "removes older ones"), (365, "more safety")])
def test_old_version_days_up_or_down_say_what_follows(aws, account, S, days, words):
    plan = plan_change(aws.s3, account, S, SIMPLE, old_version_days=days)
    assert any(words in n for n in plan.notes)
    assert "PutBucketLifecycleConfiguration" in ops(plan)


def test_unfinished_upload_days_say_what_follows(aws, account, S):
    plan = plan_change(aws.s3, account, S, SIMPLE, upload_days=2)
    assert any("cleared after 2 days instead of" in n for n in plan.notes)


def test_owner_description_and_sensitivity_up_are_named(aws, account, S):
    plan = plan_change(aws.s3, account, S, SIMPLE, owner="chen-li-two", description="  Made-up   scratch ",
                       sensitivity="confidential")
    notes = " ".join(plan.notes)
    assert "Owner changes from chen-li to chen-li-two" in notes and "S3 cannot rename" in notes
    assert "Description goes to: Made-up scratch." in notes
    assert "Sensitivity goes up from internal to confidential" in notes
    assert "PutBucketEncryption" in ops(plan)


def test_storage_card_scope_adds_and_removes_one_move(aws, account, S):
    plan = plan_change(aws.s3, account, S, SIMPLE, storage_scope=("", "INTELLIGENT_TIERING:0"))
    assert plan.expected["tags"].get("TwTransitions") == "INTELLIGENT_TIERING:0"
    # the bucket with a move: off for the whole bucket takes it away
    plan = plan_change(aws.s3, account, S, EU, storage_scope=("", "off"))
    assert "TwTransitions" not in plan.expected["tags"]
    assert any("Existing transition rules are replaced" in n for n in plan.notes)


def test_planning_a_change_writes_nothing(aws, account, S):
    before = json.dumps(aws.world.buckets[SIMPLE]["config"], sort_keys=True, default=str)
    plan = change60(aws, account, S, sensitivity="confidential", add_folders=["landing=7"])
    assert plan.calls and aws.writes() == []
    assert json.dumps(aws.world.buckets[SIMPLE]["config"], sort_keys=True, default=str) == before


# ------------------------------------------------------------ applying a change

def test_a_change_is_applied_in_order_and_read_back(aws, account, S):
    plan = change60(aws, account, S, sensitivity="confidential")
    aws.reset()
    seen = []
    result = apply(plan, aws, account, S, on_call=seen.append)
    assert result.status == "done", result.message
    assert result.message == "Changed, read back and every setting is as planned."
    assert [e["operation"] for e in seen] == ops(plan) and all(e["ok"] for e in seen)
    assert result.calls == seen
    writes = [m for m in aws.writes()]
    assert writes == ["put_bucket_" + o[len("PutBucket"):].lower() for o in ops(plan)] or len(writes) == len(ops(plan))
    assert tags_of(aws, SIMPLE)["RetentionDays"] == "60"
    assert plan_change(aws.s3, account, S, SIMPLE).calls == ()


def test_a_plan_with_nothing_to_do_still_reads_back(aws, account, S):
    plan = plan_change(aws.s3, account, S, SIMPLE)
    result = apply(plan, aws, account, S)
    assert result.status == "done" and "Nothing needed changing" in result.message
    assert aws.writes() == []


def test_a_change_writes_the_tags_first(aws, account, S):
    plan = change60(aws, account, S, sensitivity="confidential")
    assert ops(plan) == ["PutBucketTagging", "PutBucketEncryption", "PutBucketLifecycleConfiguration"]


def test_a_partial_failure_says_which_call_stopped_it_and_makes_nothing_after(aws, account, S):
    plan = change60(aws, account, S, sensitivity="confidential")
    aws.fail["put_bucket_encryption"] = "AccessDenied"
    result = apply(plan, aws, account, S)
    assert result.status == "failed"
    assert result.message == ("Setting the encryption failed. AWS refused this: the tool's role is "
                              "missing a permission for it. Run the tool's setup again, or ask whoever manages the "
                              "AWS account. Calls before it were made; fix the cause and plan again.")
    assert [e["ok"] for e in result.calls] == [True, False]
    assert result.calls[1]["error"] == "AccessDenied"
    assert aws.writes() == ["put_bucket_tagging", "put_bucket_encryption"]
    assert "put_bucket_lifecycle_configuration" not in aws.writes()
    assert tags_of(aws, SIMPLE)["RetentionDays"] == "60"


@pytest.mark.parametrize("stop", ["put_bucket_encryption", "put_bucket_lifecycle_configuration"])
def test_a_change_stopped_part_way_is_finished_by_the_checks_repair_never_undone(aws, account, S, stop):
    """Found by this job: the tags were written last, so a sensitivity raised by a change that stopped after its
    encryption call was "repaired" by the check back to the weaker encryption of the old tags."""
    plan = change60(aws, account, S, sensitivity="confidential")
    aws.fail[stop] = "AccessDenied"
    assert apply(plan, aws, account, S).status == "failed"
    del aws.fail[stop]
    fix = plan_fix(aws.s3("us-east-1"), account, S, SIMPLE, "us-east-1")
    assert fix.expected["encryption"]["algorithm"] == "aws:kms"
    assert fix.expected["tags"]["RetentionDays"] == "60"
    assert "PutBucketTagging" not in ops(fix)
    assert apply(fix, aws, account, S).status == "done"
    assert plan_change(aws.s3, account, S, SIMPLE).calls == ()
    assert describe_now(aws, account)["encryption"]["algorithm"] == "aws:kms"


def test_after_a_partial_failure_the_next_plan_holds_only_what_is_left_and_finishes(aws, account, S):
    plan = change60(aws, account, S, sensitivity="confidential")
    aws.fail["put_bucket_lifecycle_configuration"] = "AccessDenied"
    assert apply(plan, aws, account, S).status == "failed"
    del aws.fail["put_bucket_lifecycle_configuration"]
    again = change60(aws, account, S, sensitivity="confidential")
    assert ops(again) == ["PutBucketLifecycleConfiguration"]
    # the first plan cannot be applied again: the bucket changed since it was made
    stale = apply(plan, aws, account, S)
    assert stale.status == "refused" and "changed after the plan was made" in stale.message
    done = apply(again, aws, account, S)
    assert done.status == "done", done.message
    assert plan_change(aws.s3, account, S, SIMPLE).calls == ()


def test_a_call_failing_on_the_first_try_with_not_ready_yet_is_waited_out(aws, account, S):
    plan = change60(aws, account, S)
    aws.fail_once["put_bucket_lifecycle_configuration"] = "OperationAborted"
    waits = []
    result = apply(plan, aws, account, S, sleep=waits.append)
    assert result.status == "done" and len(waits) == 1
    assert aws.writes().count("put_bucket_lifecycle_configuration") == 2


def test_a_call_that_keeps_failing_with_not_ready_yet_stops_after_its_tries(aws, account, S):
    plan = change60(aws, account, S)
    aws.fail["put_bucket_lifecycle_configuration"] = "OperationAborted"
    waits = []
    result = apply(plan, aws, account, S, sleep=waits.append)
    assert result.status == "failed" and "AWS was busy" in result.message
    assert waits and aws.writes().count("put_bucket_lifecycle_configuration") == len(waits) + 1
    assert aws.writes()[0] == "put_bucket_tagging"


def test_any_other_failure_is_not_retried(aws, account, S):
    plan = change60(aws, account, S)
    aws.fail["put_bucket_lifecycle_configuration"] = "MalformedXML"
    waits = []
    result = apply(plan, aws, account, S, sleep=waits.append)
    assert result.status == "failed" and waits == []
    assert aws.writes() == ["put_bucket_tagging", "put_bucket_lifecycle_configuration"]


def test_the_first_call_failing_means_nothing_was_written(aws, account, S):
    plan = change60(aws, account, S)
    aws.fail["put_bucket_tagging"] = "AccessDenied"
    before = json.dumps(aws.world.buckets[SIMPLE]["config"], sort_keys=True, default=str)
    result = apply(plan, aws, account, S)
    assert result.status == "failed"
    assert json.dumps(aws.world.buckets[SIMPLE]["config"], sort_keys=True, default=str) == before


# ------------------------------------------------------------ apply: refusals before any call

def test_a_bucket_deleted_since_the_plan_is_refused(aws, account, S):
    plan = change60(aws, account, S)
    del aws.world.buckets[SIMPLE]
    result = apply(plan, aws, account, S)
    assert result.status == "refused" and result.message == "The bucket is not there any more. Nothing was changed."
    assert aws.writes() == []


def test_a_bucket_whose_owner_cannot_be_confirmed_is_refused(aws, account, S):
    plan = change60(aws, account, S)
    aws.fail["get_bucket_location"] = "AccessDenied"
    result = apply(plan, aws, account, S)
    assert result.status == "refused" and "Could not confirm who owns the bucket" in result.message
    assert "Nothing was changed" in result.message and aws.writes() == []


def test_a_bucket_answering_from_another_region_is_refused(aws, account, S):
    plan = change60(aws, account, S)
    aws.location = {"LocationConstraint": "eu-west-1"}
    result = apply(plan, aws, account, S)
    assert result.status == "refused" and "in eu-west-1, not in us-east-1" in result.message
    assert aws.writes() == []


def test_settings_that_cannot_be_read_before_the_calls_stop_the_apply(aws, account, S):
    plan = change60(aws, account, S)
    aws.fail["get_bucket_policy"] = "InternalError"
    result = apply(plan, aws, account, S)
    assert result.status == "failed"
    assert result.message == "Could not read the bucket's settings. Nothing was changed." + " " + BUSY
    assert aws.writes() == []


@pytest.mark.parametrize("by_hand", [
    lambda c: c.update(versioning={"Status": "Suspended"}),
    lambda c: c.pop("logging", None) or c.update(logging={"LoggingEnabled": {"TargetBucket": "made-up-logs"}}),
    lambda c: c["tagging"]["TagSet"].append({"Key": "added-by-hand", "Value": "x"}),
    lambda c: c.pop("lifecycle", None),
])
def test_a_bucket_changed_by_hand_since_the_plan_is_refused_and_left_alone(aws, account, S, by_hand):
    plan = change60(aws, account, S)
    by_hand(aws.world.buckets[SIMPLE]["config"])
    result = apply(plan, aws, account, S)
    assert result.status == "refused" and "changed after the plan was made" in result.message
    assert aws.writes() == []


def test_a_saved_plan_that_was_edited_is_refused(aws, account, S, tmp_path):
    plan = change60(aws, account, S)
    path = tmp_path / "plan.json"
    plan.write(str(path))
    doc = json.loads(path.read_text())
    doc["calls"] = doc["calls"][:1]
    path.write_text(json.dumps(doc))
    code, text = run(["apply", str(path)], aws)
    assert code != EXIT_OK and aws.writes() == []


def test_a_grant_the_settings_no_longer_allow_stops_the_apply(aws, account, S):
    plan = plan_change(aws.s3, account, S, GRANTED, description="Made-up exports")
    result = apply(plan, aws, account, replace(S, grant_accounts=()))
    assert result.status == "refused" and "grants could not be confirmed" in result.message
    assert aws.writes() == []


def test_new_colder_moves_need_the_name_typed_back(aws, account, S):
    plan = plan_change(aws.s3, account, S, SIMPLE, transitions=["GLACIER:90"], retention_days=365)
    assert needs_name(plan)
    for confirm in (None, "", SIMPLE.upper(), SIMPLE + " "):
        result = apply(plan, aws, account, S, confirm=confirm)
        assert result.status == "refused" and "typed back exactly" in result.message
    assert aws.seen == [] or aws.writes() == []
    result = apply(plan, aws, account, S, confirm=SIMPLE)
    assert result.status == "done", result.message


def test_moves_already_on_the_bucket_need_no_name(aws, account, S):
    plan = plan_change(aws.s3, account, S, "ledger-prod-use1-f2a8", description="Made-up")
    assert not needs_name(plan)


# ------------------------------------------------------------ apply: read-back

def test_settings_s3_accepted_but_did_not_keep_are_named(aws, account, S):
    plan = change60(aws, account, S)
    aws.lose.add("put_bucket_tagging")
    result = apply(plan, aws, account, S)
    assert result.status == "differs"
    assert result.message == "The bucket was read back and these settings are not as planned: tag RetentionDays."
    assert [d["setting"] for d in result.differences] == ["tag RetentionDays"]


def test_a_read_back_that_fails_says_the_calls_were_made(aws, account, S):
    plan = change60(aws, account, S)
    aws.fail_after_write["get_bucket_tagging"] = "SlowDown"
    result = apply(plan, aws, account, S)
    assert result.status == "failed"
    assert result.message == "The calls were made but the bucket could not be read back." + " " + BUSY + ALL_MADE
    assert all(e["ok"] for e in result.calls) and len(result.calls) == len(plan.calls)
    assert tags_of(aws, SIMPLE)["RetentionDays"] == "60"


def test_a_change_made_by_hand_during_the_apply_shows_in_the_read_back(aws, account, S):
    plan = change60(aws, account, S)
    real = aws.world.buckets[SIMPLE]["config"]

    def meanwhile(entry):
        if entry["operation"] == "PutBucketTagging":
            real["versioning"] = {"Status": "Suspended"}
    result = apply(plan, aws, account, S, on_call=meanwhile)
    assert result.status == "differs" and "versioning" in result.message


# ------------------------------------------------------------ adopt, fix, delete and request metrics

def test_adopt_refuses_a_bucket_carrying_the_tools_access_tags(aws, account, S):
    grant = Grant.parse("arn:aws:iam::444455556666:role/made-up", "read", "")
    set_tags(aws, UNMANAGED, {"Team": "web", grant.sid: grant.value})
    with pytest.raises(PlanRefused, match="access grant tags but this tool does not manage it"):
        plan_adopt(aws.s3, account, S, UNMANAGED, BucketRequest("web", "backup", "prod", "internal", 365))


def test_adopt_refuses_buckets_managed_here_or_by_another_tool(aws, account, S):
    req = BucketRequest("web", "backup", "prod", "internal", 365)
    with pytest.raises(PlanRefused, match="already manages it"):
        plan_adopt(aws.s3, account, S, SIMPLE, req)
    set_tags(aws, UNMANAGED, {"ManagedBy": "made-up-tool"})
    with pytest.raises(PlanRefused, match="another tool manages it"):
        plan_adopt(aws.s3, account, S, UNMANAGED, req)


def test_adopt_is_applied_and_read_back_and_then_is_managed(aws, account, S):
    plan = plan_adopt(aws.s3, account, S, UNMANAGED, BucketRequest("web", "backup", "prod", "internal", 365))
    assert aws.writes() == [] and any("Public access is blocked" in n or "Old copies are kept" in n
                                      for n in plan.notes)
    result = apply(plan, aws, account, S, confirm=UNMANAGED)
    assert result.status == "done" and result.message.startswith("Adopted")
    assert tags_of(aws, UNMANAGED)["Team"] == "web"
    assert plan_change(aws.s3, account, S, UNMANAGED).calls == ()


def test_fix_refuses_a_bucket_whose_recipe_tags_are_gone(aws, account, S):
    set_tags(aws, SIMPLE, {"ManagedBy": S.managed_by})
    with pytest.raises(PlanRefused, match="adopt it again"):
        plan_fix(aws.s3("us-east-1"), account, S, SIMPLE, "us-east-1")


def test_fix_puts_back_only_what_drifted_and_reads_back(aws, account, S):
    aws.world.buckets[SIMPLE]["config"]["versioning"] = {"Status": "Suspended"}
    plan = plan_fix(aws.s3("us-east-1"), account, S, SIMPLE, "us-east-1")
    assert ops(plan) == ["PutBucketVersioning"]
    result = apply(plan, aws, account, S)
    assert result.status == "done" and result.message.startswith("Repaired")


def test_fix_keeps_the_empty_rules_of_a_bucket_being_emptied(aws, account, S):
    plan = plan_fix(aws.s3("us-east-1"), account, S, EMPTYING, "us-east-1")
    assert plan.calls == ()


def test_delete_refuses_unmanaged_granted_and_not_empty_buckets(aws, account, S):
    with pytest.raises(PlanRefused, match="only buckets it manages"):
        plan_delete(aws.s3, account, S, UNMANAGED)
    with pytest.raises(PlanRefused, match="1 grant; remove it"):
        plan_delete(aws.s3, account, S, GRANTED)
    aws.world.profiles[SIMPLE] = {"objects": 3}
    with pytest.raises(PlanRefused, match="not empty"):
        plan_delete(aws.s3, account, S, SIMPLE)
    assert aws.writes() == []


def test_delete_counts_grants_in_words(aws, account, S):
    tags = tags_of(aws, GRANTED)
    grant = Grant.parse("arn:aws:iam::444455556666:role/made-up-two", "read", "")
    tags[grant.sid] = grant.value
    set_tags(aws, GRANTED, tags)
    with pytest.raises(PlanRefused, match="2 grants; remove them"):
        plan_delete(aws.s3, account, S, GRANTED)


def test_delete_of_a_bucket_whose_recipe_tags_were_removed_still_plans(aws, account, S):
    set_tags(aws, SIMPLE, {"ManagedBy": S.managed_by})
    aws.world.profiles.pop(SIMPLE, None)
    plan = plan_delete(aws.s3, account, S, SIMPLE)
    assert plan.request == {} and ops(plan) == ["DeleteBucket"]


def test_delete_written_to_meanwhile_says_nothing_was_changed(aws, account, S):
    aws.world.profiles.pop(SIMPLE, None)
    plan = plan_delete(aws.s3, account, S, SIMPLE)
    aws.fail["delete_bucket"] = "BucketNotEmpty"
    result = apply(plan, aws, account, S, confirm=SIMPLE)
    assert result.status == "failed" and "never deletes objects" in result.message
    aws.fail["delete_bucket"] = "AccessDenied"
    result = apply(plan, aws, account, S, confirm=SIMPLE)
    assert "fix the cause and plan again" in result.message and SIMPLE in aws.world.buckets


def test_request_metrics_refused_on_a_bucket_not_managed(aws, account, S):
    with pytest.raises(PlanRefused, match="only for buckets it manages"):
        plan_metrics(aws.s3, account, S, UNMANAGED, True)


def test_request_metrics_on_off_and_already_so(aws, account, S):
    on = plan_metrics(aws.s3, account, S, SIMPLE, True)
    assert ops(on) == ["PutBucketMetricsConfiguration"] and any("Cost: up to about $" in n for n in on.notes)
    assert apply(on, aws, account, S).status == "done"
    assert plan_metrics(aws.s3, account, S, SIMPLE, True).calls == ()
    off = plan_metrics(aws.s3, account, S, SIMPLE, False)
    assert ops(off) == ["DeleteBucketMetricsConfiguration"]
    assert apply(off, aws, account, S).status == "done"
    again = plan_metrics(aws.s3, account, S, SIMPLE, False)
    assert again.calls == () and "already off" in again.notes[0]


def test_request_metrics_read_failing_is_not_taken_for_off(aws, account, S):
    aws.fail["get_bucket_metrics_configuration"] = "AccessDenied"
    with pytest.raises(SampleError):
        request_metrics_on(aws.s3("us-east-1"), SIMPLE, account)
    aws.fail["get_bucket_metrics_configuration"] = "NoSuchMetricsConfiguration"
    assert request_metrics_on(aws.s3("us-east-1"), SIMPLE, account) is False


# ------------------------------------------------------------ the command line and the service

def test_tw_s3_change_is_a_dry_run_unless_apply(aws, S):
    code, text = run(["change", SIMPLE, "--retention", "60"], aws)
    assert code == EXIT_OK and aws.writes() == []
    code, text = run(["change", SIMPLE, "--retention", "60", "--json"], aws)
    assert json.loads(text)["status"] == "planned" and aws.writes() == []


def test_tw_s3_change_with_nothing_to_do_says_so_and_writes_nothing(aws):
    code, text = run(["change", SIMPLE, "--apply", "--json"], aws)
    assert code == EXIT_OK and json.loads(text)["status"] == "nothing to do" and aws.writes() == []


def test_tw_s3_change_apply_partial_failure_exits_failed_with_the_calls(aws):
    aws.fail["put_bucket_tagging"] = "AccessDenied"
    code, text = run(["change", SIMPLE, "--retention", "60", "--apply", "--json"], aws)
    doc = json.loads(text)
    assert code != EXIT_OK and doc["status"] == "failed"
    refused = dict(doc["result"]["calls"][-1])
    assert refused.pop("support")["request_id"] == doc["result"]["support"]["request_id"]     # for a support case
    assert refused == {"operation": "PutBucketTagging", "ok": False, "error": "AccessDenied"}
    assert "Nothing was changed; fix the cause and plan again." in doc["result"]["message"]     # it was the first call


def test_tw_s3_change_apply_reads_back(aws):
    code, text = run(["change", SIMPLE, "--retention", "60", "--apply"], aws)
    assert code == EXIT_OK and "read back" in text


def test_tw_s3_change_refusal_and_aws_refusal_are_plain_lines(aws):
    code, text = run(["change", SIMPLE, "--sensitivity", "public"], aws)
    assert code != EXIT_OK and "Traceback" not in text and "loosen" in text
    aws.fail["get_bucket_location"] = "InternalError"
    code, text = run(["change", SIMPLE, "--retention", "60"], aws)
    assert code != EXIT_OK and "Traceback" not in text
    assert "A read from AWS failed" in text and "Nothing was changed" in text


def test_tw_s3_change_no_network_or_sign_in_is_a_plain_line_not_a_traceback(aws):
    """Found by this job: an error with no AWS answer (no network, signed out) while planning was a traceback."""
    import botocore.exceptions as be

    class Net(Faulty):
        def client(self, service, region):
            class Down:
                def __getattr__(self, name):
                    def call(*a, **k):
                        raise be.EndpointConnectionError(endpoint_url="https://s3.made-up.example")
                    return call
            return Down()
    code, text = run(["change", SIMPLE, "--retention", "60", "--apply"], Net(aws))
    assert code != EXIT_OK and "Traceback" not in text
    assert "Could not reach AWS" in text and "Nothing was changed" in text and "refused" not in text.lower()

    class SignedOut(Net):
        def client(self, service, region):
            class Out:
                def __getattr__(self, name):
                    def call(*a, **k):
                        raise be.NoCredentialsError()
                    return call
            return Out()
    code, text = run(["change", SIMPLE, "--retention", "60", "--json"], SignedOut(aws))
    assert code != EXIT_OK and json.loads(text)["error"] == "aws"
    assert "No AWS sign-in was found" in json.loads(text)["message"]


def test_tw_s3_change_a_bug_is_still_shown_as_one(aws, monkeypatch):
    monkeypatch.setattr(cli, "plan_change", lambda *a, **k: (_ for _ in ()).throw(KeyError("made-up bug")))
    code, text = run(["change", SIMPLE, "--retention", "60"], aws)
    assert code == 1 and "KeyError" in text and "made-up bug" not in text


def test_tw_s3_change_colder_moves_need_confirm(aws):
    code, text = run(["change", SIMPLE, "--retention", "365", "--transition", "GLACIER:90", "--apply"], aws)
    assert code != EXIT_OK and aws.writes() == []
    assert f"Give --confirm {SIMPLE} to make it." in text
    code, text = run(["change", SIMPLE, "--retention", "365", "--transition", "GLACIER:90", "--apply",
                      "--confirm", "wrong-name"], aws)
    assert code != EXIT_OK and "Give --confirm" in text and aws.writes() == []
    code, text = run(["change", SIMPLE, "--retention", "365", "--transition", "GLACIER:90", "--apply",
                      "--confirm", SIMPLE], aws)
    assert code == EXIT_OK, text


def test_the_service_records_a_partial_failure_and_does_not_refresh_the_bucket(sample, aws):
    tool = BucketsTool(sample.settings, aws, sample.state, clock=lambda: NOW.timestamp())
    planned = tool.plan({"action": "change", "bucket": SIMPLE, "fields": {"description": "Made-up scratch"}}, PERSON)
    aws.fail["put_bucket_tagging"] = "AccessDenied"
    entry = sample.state.entry(SIMPLE)
    tool.apply({"plan": planned["plan"]}, PERSON)
    assert sample.state.entry(SIMPLE) == entry
    latest = sample.state.activity()[-1]
    assert latest["what"] == f"Could not apply to {SIMPLE}" and latest["tone"] == "broken"
    assert "Writing the bucket's tags failed" in latest["details"]
