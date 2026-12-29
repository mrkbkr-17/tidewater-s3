"""Event notifications and lifecycle transitions, line by line: every
refusal of a notification plan and its destination check, merging with existing destinations, apply's confirm
and read-back for notification and storage-class plans (failing calls, failing read-back, AWS keeping something
else, the bucket changed or gone), transition chains and the Storage card's edge paths. Offline: the made-up
account of sample mode and small in-memory stand-ins; boto3 and the network fail the tests."""

from __future__ import annotations

import json
import re
import socket
from dataclasses import replace
from datetime import datetime, timezone

import pytest
from tidewater_toolkit.aws import BUSY, NO_PERMISSION
from tidewater_s3 import sample as S
from tidewater_s3.apply import ALL_MADE
from tidewater_s3 import storage_card
from tidewater_s3 import transitions as T
from tidewater_s3.apply import apply_plan, cold_moves, needs_name
from tidewater_s3.change import plan_change
from tidewater_s3.events import add_direct, check_target, notification_plan, notifications, plan_notify, rule_pattern
from tidewater_s3.plan import Call
from tidewater_s3.recipe import PlanRefused, TAG_MANAGED_BY
from tidewater_s3.sample import ACCOUNT, Sample, SampleError
from tidewater_s3.settings import Settings
from tidewater_s3.verify import describe, differences, object_lock

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
REGION = "us-east-1"
SNS = f"arn:aws:sns:{REGION}:{ACCOUNT}:exports-done"
SQS = f"arn:aws:sqs:{REGION}:{ACCOUNT}:new-exports"
LAMBDA = f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:load-exports"
RULE = f"arn:aws:events:{REGION}:{ACCOUNT}:rule/exports-removed"
COLD = "STANDARD_IA:30+GLACIER:120"


def no_sleep(_seconds):
    return None


@pytest.fixture
def sample(monkeypatch, tmp_path):
    import boto3

    def refuse(*a, **k):
        raise AssertionError("the test reached for AWS or the network")
    monkeypatch.setattr(boto3, "Session", refuse)
    monkeypatch.setattr(boto3, "client", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path / "state")
    yield sm
    sm.close()


def name(key: str) -> str:
    return S._name(next(b for b in S.BUCKETS if b["key"] == key), ACCOUNT)


class Flaky:
    """A client that answers as the one it wraps, except: fail[method] = (from_call, code) makes that method
    raise from its nth call on; twist[method] = (from_call, answer) returns answer from its nth call on."""

    def __init__(self, inner, fail=None, twist=None):
        self.inner, self.fail, self.twist = inner, fail or {}, twist or {}
        self.counts: dict[str, int] = {}

    def __getattr__(self, method):
        real = getattr(self.inner, method)

        def call(**kw):
            n = self.counts[method] = self.counts.get(method, 0) + 1
            if method in self.fail and n >= self.fail[method][0]:
                raise SampleError(self.fail[method][1])
            if method in self.twist and n >= self.twist[method][0]:
                return json.loads(json.dumps(self.twist[method][1]))
            return real(**kw)
        return call


class Targets:
    """Destination services for check_target: each answers what it is given, or fails."""

    def __init__(self, answers=None, fail=None):
        self.answers, self.fail = answers or {}, fail or set()
        self.asked: list[tuple[str, str]] = []

    def __call__(self, service, region):
        self.asked.append((service, region))
        outer = self

        class Client:
            def __getattr__(self, method):
                def call(**kw):
                    if method in outer.fail:
                        raise SampleError("AccessDenied")
                    return outer.answers[method]
                return call
        return Client()


# ------------------------------------------------------------------ notification plans: refusals

def test_an_event_other_than_created_or_removed_is_refused(sample):
    with pytest.raises(PlanRefused) as e:
        plan_notify(sample.aws, ACCOUNT, sample.settings, name("sales-exports"), SNS, "changed")
    assert e.value.problems == {"event": "choose created or removed"}


@pytest.mark.parametrize("folder", ["../landing", "landing/./x", "land ing", "landing//raw", "a/*", "/landing"])
def test_a_folder_that_is_not_a_literal_path_is_refused(sample, folder):
    with pytest.raises(PlanRefused) as e:
        plan_notify(sample.aws, ACCOUNT, sample.settings, name("sales-exports"), SNS, "created", folder)
    more = "; a folder here may use a-z, A-Z, 0-9 and _ . = -, not a space" if " " in folder else ""
    assert e.value.problems == {"folder": "use a literal folder path" + more}


def test_a_folder_over_1024_bytes_is_refused(sample):
    folder = "/".join(["a" * 100] * 11)
    with pytest.raises(PlanRefused) as e:
        plan_notify(sample.aws, ACCOUNT, sample.settings, name("sales-exports"), SNS, "created", folder)
    assert e.value.problems == {"folder": "prefix exceeds 1024 bytes. Shorten the folder."}


def test_a_bucket_the_tool_does_not_manage_is_refused(sample):
    with pytest.raises(PlanRefused) as e:
        plan_notify(sample.aws, ACCOUNT, sample.settings, "old-website-backup-2019", SNS, "created")
    assert e.value.problems == {"bucket": "notifications require a managed bucket. Adopt it first (tw-s3 adopt NAME), or pick a bucket this tool manages."}


def test_a_folder_is_planned_with_one_trailing_slash(sample):
    plan = plan_notify(sample.aws, ACCOUNT, sample.settings, name("sales-exports"), SQS, "created", "landing/")
    assert plan.request["folder"] == "landing/"
    (entry,) = plan.expected["notifications"]["QueueConfigurations"]
    assert entry["Filter"]["Key"]["FilterRules"] == [{"Name": "prefix", "Value": "landing/"}]
    assert plan.notes[0] == f"A message goes to {SQS} each time an object is created in folder landing/."


# ------------------------------------------------------------------ the destination check

@pytest.mark.parametrize("target", [
    "", "*", "arn:aws:sqs", f"arn:aws-cn:sqs:{REGION}:{ACCOUNT}:q", f"arn:aws:s3:{REGION}:{ACCOUNT}:q",
    f"urn:aws:sqs:{REGION}:{ACCOUNT}:q"])
def test_a_target_that_is_not_a_destination_arn_is_refused(target):
    with pytest.raises(PlanRefused) as e:
        check_target(Targets(), ACCOUNT, Settings(), REGION, "b", target, "created", "")
    # An ARN of AWS China is said as that (test_partition_edges.py).
    assert e.value.problems == {"target": "use an SQS, SNS, Lambda or default EventBridge rule ARN"} or (
        target.startswith("arn:aws-cn:") and "is in AWS China" in e.value.problems["target"])


@pytest.mark.parametrize("target", [
    SQS.replace(REGION, "eu-west-1"), SQS + ".fifo", f"arn:aws:sqs:{REGION}:{ACCOUNT}:" + "q" * 81,
    f"arn:aws:lambda:{REGION}:{ACCOUNT}:load-exports", f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:a:1",
    f"arn:aws:events:{REGION}:{ACCOUNT}:rule/bus/name", f"arn:aws:sns:{REGION}:{ACCOUNT}:café"])
def test_a_target_in_another_region_or_of_another_shape_is_refused(target):
    with pytest.raises(PlanRefused) as e:
        check_target(Targets(), ACCOUNT, Settings(), REGION, "b", target, "created", "")
    assert e.value.problems == {"target": "use a standard queue or topic, function or rule in the bucket region"}


def test_an_eventbridge_rule_in_another_account_is_refused_even_when_that_account_is_allowed():
    other = "444455556666"
    allowed = replace(Settings(), event_accounts=(other,))
    targets = Targets()
    with pytest.raises(PlanRefused) as e:
        check_target(targets, ACCOUNT, allowed, REGION, "b", RULE.replace(ACCOUNT, other), "created", "")
    assert e.value.problems == {"target": "destination account is not allowed. Add the account to the setting event_accounts first."}
    assert targets.asked == []      # refused before asking any service


@pytest.mark.parametrize("target,answers", [
    (SNS, {"get_topic_attributes": {"Attributes": {"TopicArn": SNS + "-other"}}}),
    (SQS, {"get_queue_url": {}}),
    (RULE, {"describe_rule": {"Arn": RULE, "State": "DISABLED",
                              "EventPattern": json.dumps(rule_pattern("b", "created", ""))}}),
    (RULE, {"describe_rule": {"Arn": RULE + "-x", "State": "ENABLED",
                              "EventPattern": json.dumps(rule_pattern("b", "created", ""))}}),
    (RULE, {"describe_rule": {"Arn": RULE, "State": "ENABLED"}}),
])
def test_a_destination_that_does_not_match_is_refused(target, answers):
    with pytest.raises(PlanRefused) as e:
        check_target(Targets(answers), ACCOUNT, Settings(), REGION, "b", target, "created", "")
    assert e.value.problems == {"target": "destination mismatch or rule is disabled or has a different pattern. Check the rule in EventBridge, or pick another destination."}


@pytest.mark.parametrize("target,method", [(SNS, "get_topic_attributes"), (LAMBDA, "get_function_concurrency"),
                                           (RULE, "describe_rule")])
def test_a_destination_that_cannot_be_read_is_refused(target, method):
    with pytest.raises(PlanRefused) as e:
        check_target(Targets(fail={method}), ACCOUNT, Settings(), REGION, "b", target, "created", "")
    assert e.value.problems == {"target": "could not verify destination existence and read access. Check the destination's name, and that this sign-in may read it."}


def test_a_destination_check_with_no_access_given_is_refused():
    with pytest.raises(PlanRefused) as e:
        check_target(None, ACCOUNT, Settings(), REGION, "b", SNS, "created", "")
    assert e.value.problems == {"target": "could not verify destination existence and read access. Check the destination's name, and that this sign-in may read it."}


def test_an_eventbridge_rule_matching_the_bucket_and_folder_is_taken():
    pattern = rule_pattern("b", "removed", "landing/")
    assert pattern == {"source": ["aws.s3"], "detail-type": ["Object Deleted"],
                       "detail": {"bucket": {"name": ["b"]}, "object": {"key": [{"prefix": "landing/"}]}}}
    targets = Targets({"describe_rule": {"Arn": RULE, "State": "ENABLED", "EventPattern": json.dumps(pattern)}})
    assert check_target(targets, ACCOUNT, Settings(), REGION, "b", RULE, "removed", "landing/") == "events"
    assert targets.asked == [("events", REGION)]


# ------------------------------------------------------------------ merging with the bucket's destinations

def entry_for(target, event, folder):
    config: dict = {}
    add_direct(config, target.split(":")[2], target, event, folder)
    (kind,) = config
    return kind, config[kind][0]


def test_the_same_destination_again_changes_nothing():
    kind, entry = entry_for(SQS, "created", "landing/")
    config = {kind: [entry]}
    add_direct(config, "sqs", SQS, "created", "landing/")
    assert config == {kind: [entry]}


def test_a_hand_changed_entry_keeping_the_tools_id_is_refused():
    kind, entry = entry_for(SQS, "created", "landing/")
    hand = {**entry, "Events": ["s3:ObjectRemoved:*"]}     # same id, another event: no overlap, but the id is taken
    with pytest.raises(PlanRefused) as e:
        add_direct({kind: [hand]}, "sqs", SQS, "created", "landing/")
    assert e.value.problems == {"target": "notification ID already in use"}


@pytest.mark.parametrize("old_prefix,folder", [("landing/", "landing/raw/"), ("landing/raw/", "landing/"),
                                               ("", "landing/"), ("landing%2Fraw/", "landing/raw/"),
                                               ("landing+x/", "landing x/")])
def test_overlapping_folders_for_the_same_event_are_refused(old_prefix, folder):
    old = {"Id": "hand-made", "LambdaFunctionArn": LAMBDA, "Events": ["s3:ObjectCreated:Put"],
           "Filter": {"Key": {"FilterRules": [{"Name": "suffix", "Value": ".csv"},
                                              {"Name": "prefix", "Value": old_prefix}]}}}
    with pytest.raises(PlanRefused) as e:
        add_direct({"LambdaFunctionConfigurations": [old]}, "sns", SNS, "created", folder)
    assert e.value.problems == {"folder": "overlaps an existing notification for this event. Pick another folder. This version's pages cannot change or remove a notification."}


def test_other_folders_and_other_events_are_kept_beside_the_new_one():
    by_folder = {"Id": "a", "QueueArn": SQS, "Events": ["s3:ObjectCreated:*"],
                 "Filter": {"Key": {"FilterRules": [{"Name": "prefix", "Value": "raw/"}]}}}
    by_event = {"Id": "b", "TopicArn": SNS, "Events": ["s3:ObjectRemoved:*", "s3:ObjectRestore:Completed"]}
    config = {"QueueConfigurations": [by_folder], "TopicConfigurations": [by_event]}
    add_direct(config, "lambda", LAMBDA, "created", "landing/")
    assert config["QueueConfigurations"] == [by_folder]
    assert config["TopicConfigurations"] == [by_event]
    (new,) = config["LambdaFunctionConfigurations"]
    assert new["Id"].startswith("TwEvent-") and len(new["Id"]) == len("TwEvent-") + 24
    assert new["LambdaFunctionArn"] == LAMBDA and new["Events"] == ["s3:ObjectCreated:*"]


def test_eventbridge_already_on_plans_nothing(sample):
    sales = name("sales-exports")
    s3 = sample.aws.s3(REGION)
    s3.put_bucket_notification_configuration(Bucket=sales, ExpectedBucketOwner=ACCOUNT,
                                             NotificationConfiguration={"EventBridgeConfiguration": {}})
    targets = Targets({"describe_rule": {"Arn": RULE, "State": "ENABLED",
                                         "EventPattern": json.dumps(rule_pattern(sales, "created", ""))}})
    plan = notification_plan(s3, targets, ACCOUNT, sample.settings, sales, REGION, RULE, "created", "")
    assert plan.calls == ()
    assert plan.expected == {"notifications": {"EventBridgeConfiguration": {}}}
    assert plan.before["notifications"] == {"EventBridgeConfiguration": {}}
    assert "All bucket events reach the default bus. Other matching rules can also run." in plan.notes


# ------------------------------------------------------------------ apply: confirm and read back

def notify_plan(sample, target=SNS, event="created", folder=""):
    return plan_notify(sample.aws, ACCOUNT, sample.settings, name("sales-exports"), target, event, folder)


def apply_notify(sample, plan, client=None, **kw):
    return apply_plan(plan, client or sample.aws.s3(REGION), ACCOUNT, sleep=no_sleep, settings=sample.settings,
                      **{"target_for": sample.aws.client, "confirm": plan.bucket, **kw})


def test_a_notification_plan_is_applied_read_back_and_then_has_nothing_to_do(sample):
    plan = notify_plan(sample, SQS, "removed", "landing")
    seen: list = []
    result = apply_notify(sample, plan, on_call=seen.append)
    assert (result.status, result.message) == ("done", "Notifications verified.")
    assert [c["operation"] for c in result.calls] == ["PutBucketNotificationConfiguration"]
    assert seen
    found = notifications(sample.aws.s3(REGION), name("sales-exports"), ACCOUNT)
    assert found == plan.expected["notifications"]
    again = notify_plan(sample, SQS, "removed", "landing")
    assert again.calls == ()
    assert apply_notify(sample, again).status == "done"


def test_a_notification_plan_needs_no_typed_name(sample):
    """It is added beside the others and can be taken out again."""
    plan = notify_plan(sample)
    assert not needs_name(plan)
    assert apply_notify(sample, plan, confirm=None).status == "done"
    assert notifications(sample.aws.s3(REGION), name("sales-exports"), ACCOUNT) == plan.expected["notifications"]


def test_notification_calls_in_another_kind_of_plan_are_refused(sample):
    plan = notify_plan(sample)
    for action in ("change", "fix", "metrics"):
        result = apply_notify(sample, replace(plan, action=action))
        assert (result.status, result.message) == ("refused", "Notification changes require a notification plan.")
    assert notifications(sample.aws.s3(REGION), name("sales-exports"), ACCOUNT) == {}


def test_a_notification_plan_with_no_access_to_its_destination_is_refused(sample):
    result = apply_notify(sample, notify_plan(sample), target_for=None)
    assert result.status == "refused"
    assert result.message == "Bucket or destination could not be confirmed. Make a new notification plan."


def test_a_notification_plan_is_refused_when_the_bucket_got_other_destinations_meanwhile(sample):
    plan = notify_plan(sample)
    sample.aws.s3(REGION).put_bucket_notification_configuration(
        Bucket=name("sales-exports"), ExpectedBucketOwner=ACCOUNT,
        NotificationConfiguration={"QueueConfigurations": [{"Id": "hand", "QueueArn": SQS,
                                                            "Events": ["s3:ObjectRemoved:*"]}]})
    result = apply_notify(sample, plan)
    assert result.status == "refused" and result.calls == []


def test_a_notification_plan_is_refused_when_the_bucket_is_no_longer_managed(sample):
    plan = notify_plan(sample)
    client = Flaky(sample.aws.s3(REGION), twist={"get_bucket_tagging": (1, {"TagSet": []})})
    assert apply_notify(sample, plan, client).status == "refused"


def test_a_failing_notification_update_says_so(sample):
    client = Flaky(sample.aws.s3(REGION), fail={"put_bucket_notification_configuration": (1, "AccessDenied")})
    result = apply_notify(sample, notify_plan(sample), client)
    assert result.status == "failed"
    assert result.message == "Notification update failed. " + NO_PERMISSION + " Nothing was changed."


def test_a_destination_that_does_not_let_s3_send_is_named(sample):
    # Live test 2026-12-21: S3 answers InvalidArgument ("Unable to validate the
    # following destination configurations") when the queue's policy does not let S3 send; the tool said only that a
    # value was not accepted.
    from tidewater_s3.events import ALLOW_S3_NOTE, NOT_ALLOWED_WORDS
    plan = notify_plan(sample)
    assert ALLOW_S3_NOTE in plan.notes
    client = Flaky(sample.aws.s3(REGION), fail={"put_bucket_notification_configuration": (1, "InvalidArgument")})
    result = apply_notify(sample, plan, client)
    assert result.status == "failed"
    assert result.message == "Notification update failed. " + NOT_ALLOWED_WORDS + " Nothing was changed."
    assert "s3.amazonaws.com" in result.message


def test_notifications_that_cannot_be_read_back_say_so(sample):
    # read 1: apply's own check of the plan; read 2: the read-back after the call
    client = Flaky(sample.aws.s3(REGION), fail={"get_bucket_notification_configuration": (2, "SlowDown")})
    result = apply_notify(sample, notify_plan(sample), client)
    assert result.status == "failed"
    assert result.message == "Could not read notifications back." + " " + BUSY + ALL_MADE
    assert [c["operation"] for c in result.calls] == ["PutBucketNotificationConfiguration"]


def test_s3_keeping_other_notifications_is_a_difference(sample):
    client = Flaky(sample.aws.s3(REGION), twist={"get_bucket_notification_configuration": (2, {})})
    result = apply_notify(sample, notify_plan(sample), client)
    assert (result.status, result.message) == ("differs", "Notifications differ from plan.")
    assert [d["setting"] for d in result.differences] == ["notifications"]
    assert result.differences[0]["found"] == {}


def test_a_notification_plan_for_a_bucket_now_gone_or_moved_is_refused(sample):
    plan = notify_plan(sample)
    gone = Flaky(sample.aws.s3(REGION), fail={"get_bucket_location": (1, "NoSuchBucket")})
    assert apply_notify(sample, plan, gone).message == "The bucket is not there any more. Nothing was changed."
    moved = apply_notify(sample, replace(plan, region="eu-west-1"))
    assert moved.status == "refused"
    assert moved.message == "The bucket is in us-east-1, not in eu-west-1 as planned. Nothing was changed."


# ------------------------------------------------------------------ apply: storage-class moves

def storage(sample, value=COLD, folder="", key="sales-exports"):
    return plan_change(sample.aws.s3, ACCOUNT, sample.settings, name(key), storage_scope=(folder, value))


def apply_storage(sample, plan, client=None, confirm=None, region=REGION):
    return apply_plan(plan, client or sample.aws.s3(region), ACCOUNT, sleep=no_sleep, settings=sample.settings,
                      confirm=plan.bucket if confirm is None else confirm)


def moves(plan):
    rules = [r for c in plan.calls if c.operation == "PutBucketLifecycleConfiguration"
             for r in c.parameters["LifecycleConfiguration"]["Rules"]]
    return [r for r in rules if r.get("Transitions")]


def test_a_cold_move_needs_the_typed_name_and_is_read_back(sample):
    plan = storage(sample)
    assert needs_name(plan) and cold_moves(plan)
    (rule,) = moves(plan)
    assert rule["Transitions"] == [{"StorageClass": "STANDARD_IA", "Days": 30},
                                   {"StorageClass": "GLACIER", "Days": 120}]
    assert any(n.startswith("Could save money; how much shows once the Overview has storage numbers.")
               for n in plan.notes)
    for wrong in ("", "Sales", plan.bucket + " "):
        refused = apply_storage(sample, plan, confirm=wrong)
        assert refused.status == "refused"
        assert refused.message == "This plan needs the bucket name typed back exactly. Nothing was changed."
    result = apply_storage(sample, plan)
    assert (result.status, result.message) == ("done", "Changed, read back and every setting is as planned.")
    again = storage(sample)
    assert not again.calls and not needs_name(again)


def test_intelligent_tiering_and_removing_moves_need_no_typed_name(sample):
    smart = storage(sample, "smart")
    assert not needs_name(smart)
    assert apply_storage(sample, smart, confirm="").status == "done"
    off = storage(sample, "standard")
    assert not needs_name(off) and not moves(off)
    assert "Existing transition rules are replaced. Objects already moved stay in their tier." in off.notes
    assert apply_storage(sample, off, confirm="").status == "done"


def test_storage_plan_refused_when_the_settings_cannot_be_read_first(sample):
    client = Flaky(sample.aws.s3(REGION), fail={"get_bucket_versioning": (1, "SlowDown")})
    result = apply_storage(sample, storage(sample), client)
    assert result.status == "failed"
    assert result.message == "Could not read the bucket's settings. Nothing was changed." + " " + BUSY
    assert result.calls == []


def test_storage_plan_refused_when_the_lifecycle_changed_after_the_plan(sample):
    client = Flaky(sample.aws.s3(REGION), twist={"get_bucket_lifecycle_configuration": (1, {"Rules": []})})
    result = apply_storage(sample, storage(sample), client)
    assert result.status == "refused"
    assert result.message.startswith("The bucket's settings changed after the plan was made.")


def test_a_failing_lifecycle_call_stops_and_names_it(sample):
    client = Flaky(sample.aws.s3(REGION), fail={"put_bucket_lifecycle_configuration": (1, "AccessDenied")})
    result = apply_storage(sample, storage(sample), client)
    assert result.status == "failed"
    assert result.message.startswith("Setting when files are moved or removed failed. AWS refused this: ")
    assert result.message.endswith(" Calls before it were made; fix the cause and plan again.")


def test_a_lifecycle_that_cannot_be_read_back_says_so(sample):
    client = Flaky(sample.aws.s3(REGION), fail={"get_bucket_lifecycle_configuration": (2, "InternalError")})
    result = apply_storage(sample, storage(sample), client)
    assert result.status == "failed"
    assert result.message == "The calls were made but the bucket could not be read back." + " " + BUSY + ALL_MADE


def test_s3_keeping_another_lifecycle_is_a_difference(sample):
    client = Flaky(sample.aws.s3(REGION), twist={"get_bucket_lifecycle_configuration": (2, {"Rules": []})})
    result = apply_storage(sample, storage(sample), client)
    assert result.status == "differs"
    assert result.message == "The bucket was read back and these settings are not as planned: lifecycle."


def test_a_storage_plan_for_a_bucket_now_gone_or_moved_is_refused(sample):
    plan = storage(sample)
    gone = Flaky(sample.aws.s3(REGION), fail={"get_bucket_location": (1, "NoSuchBucket")})
    assert apply_storage(sample, plan, gone).message == "The bucket is not there any more. Nothing was changed."
    moved = apply_storage(sample, replace(plan, region="eu-west-1"))
    assert moved.message == "The bucket is in us-east-1, not in eu-west-1 as planned. Nothing was changed."


def test_a_storage_plan_carrying_a_create_call_is_refused(sample):
    plan = storage(sample)
    bad = replace(plan, calls=(Call("CreateBucket", {"Bucket": plan.bucket}, "make it"), *plan.calls))
    result = apply_storage(sample, bad)
    assert (result.status, result.message) == ("refused", "Only a plan for a new bucket may create one.")


# ------------------------------------------------------------------ transition chains

def test_a_step_without_its_days_is_refused():
    with pytest.raises(ValueError, match="followed by :DAYS"):
        T.parse_chain("GLACIER")


def test_the_longest_chain_has_one_step_per_class():
    chain = "STANDARD_IA:30+INTELLIGENT_TIERING:60+GLACIER_IR:90+GLACIER:180+DEEP_ARCHIVE:365"
    assert [t for t, _ in T.parse_chain(chain)] == list(T.ORDER)
    with pytest.raises(ValueError, match="cannot follow"):
        T.parse_chain(chain + "+DEEP_ARCHIVE:400")


def test_a_transition_list_over_the_tag_limit_is_refused():
    folders = [f"folder-number-{i:02d}=STANDARD_IA:30+GLACIER:120" for i in range(7)]
    assert len(" ".join(folders)) > 256
    with pytest.raises(ValueError, match="exceeds the 256 character tag limit"):
        T.resolve(folders, {}, 3650, (), re.compile("[a-z0-9-]+"))
    assert len(T.resolve(folders[:5], {}, 3650, (), re.compile("[a-z0-9-]+"))) == 5


def test_a_move_must_come_before_its_folders_expiry():
    with pytest.raises(ValueError, match="before expiry"):
        T.resolve(["landing=GLACIER:120"], {}, 3650, (("landing", 90),), re.compile("[a-z]+"))
    assert T.resolve(["raw=GLACIER:120"], {}, 3650, (("landing", 90),), re.compile("[a-z]+")) == ("raw=GLACIER:120",)


# ------------------------------------------------------------------ the Storage card

def test_storage_choices_skip_smart_and_broken_presets_and_tell_twins_apart():
    s = replace(Settings(), transition_presets={"smart": "STANDARD_IA:30", "broken": "NOPE:1",
                                                "cool": "STANDARD_IA:30", "cool-too": "STANDARD_IA:30",
                                                "archive": "STANDARD_IA:30+GLACIER:180"})
    got = storage_card.choices(s, keep=False)
    assert [c["value"] for c in got] == ["smart", "cool", "cool-too", "archive", "standard", "custom"]
    labels = {c["value"]: c["label"] for c in got}
    assert labels["smart"] == "Intelligent-Tiering"
    assert labels["cool"] == "Standard-IA after 30 days"
    assert labels["cool-too"] == "Standard-IA after 30 days (cool-too)"
    assert labels["archive"] == "Standard-IA at 30, then Glacier Flexible at 180 days"


def test_the_storage_card_of_a_bucket_whose_tags_were_lost_is_refused(sample):
    with pytest.raises(PlanRefused) as e:
        storage_card.card(sample.settings, {"tags": {TAG_MANAGED_BY: sample.settings.managed_by}}, "b", REGION, None)
    assert "adopt it again" in e.value.problems["bucket"]


def test_the_storage_card_names_moves_made_by_hand(sample):
    sales = name("sales-exports")
    found = describe(sample.aws.s3(REGION), sales, ACCOUNT)
    found["lifecycle"] = {**(found.get("lifecycle") or {}),
                          "hand-made-archive": {"transitions": [{"StorageClass": "GLACIER", "Days": 200}]}}
    doc = storage_card.card(sample.settings, found, sales, REGION, None)
    other = [f for f in doc["facts"] if f["label"] == "Other moves"]
    assert [f["value"] for f in other] == ["hand-made-archive"]


# ------------------------------------------------------------------ reading back

def test_describe_raises_a_read_it_cannot_take_as_missing(sample):
    client = Flaky(sample.aws.s3(REGION), fail={"get_bucket_policy": (1, "AccessDenied")})
    with pytest.raises(SampleError):
        describe(client, name("sales-exports"), ACCOUNT)


def test_object_lock_off_reads_as_none():
    assert object_lock(None) is None
    assert object_lock({"ObjectLockConfiguration": {"ObjectLockEnabled": "Disabled"}}) is None
    assert object_lock({"ObjectLockConfiguration": {"ObjectLockEnabled": "Enabled"}}) == {"mode": None, "days": None}


def test_tag_differences_name_changed_missing_and_extra_grant_tags():
    want = {"tags": {"Owner": "sales", "Environment": "prod"}}
    found = {"tags": {"Owner": "web", "TwGrant1": "x", "CostCentre": "people-added"}}
    assert differences(want, found) == [
        {"setting": "tag TwGrant1", "expected": None, "found": "x"},
        {"setting": "tag Environment", "expected": "prod", "found": None},
        {"setting": "tag Owner", "expected": "sales", "found": "web"},
    ]
    assert differences(want, {"tags": dict(want["tags"], Extra="kept")}) == []


def test_reordered_notification_destinations_and_events_apply(sample):
    client = sample.aws.s3(REGION)
    rows = [{"Id": i, "QueueArn": SQS, "Events": ["s3:ObjectRemoved:*", "s3:ObjectRestore:*"]}
            for i in ("one", "two")]

    def save(entries):
        client.put_bucket_notification_configuration(
            Bucket=name("sales-exports"), ExpectedBucketOwner=ACCOUNT,
            NotificationConfiguration={"QueueConfigurations": entries})

    save(rows)
    plan = notify_plan(sample)
    save([dict(r, Events=r["Events"][::-1]) for r in reversed(rows)])
    assert apply_notify(sample, plan).status == "done"
