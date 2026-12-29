"""Event notifications as they are shown: what is sent where, for which files, and targets that are gone.

Runs on the made-up account of sample mode, and on Moto in the extra run (TW_S3_TEST_MOTO=1), where the queues, topics and
functions are Moto's own. Offline either way.
"""

import json
import os

import pytest
from tidewater_toolkit.testing import ACCOUNT

from tidewater_s3 import event_words as W
from tidewater_s3.apply import apply_plan
from tidewater_s3.events import add_direct, direct_id, notifications, plan_notify
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.sample import SAMPLE_GONE_TOPIC

from test_page_api import get, service  # noqa: F401  (the fixture: the service over Moto or the sample account)
from test_s3_round_trip import backend  # noqa: F401  (the fixture: Moto, or the sample with no network)

BUCKET, REGION, OTHER = "events-dev-use1-a7f3", "us-east-1", "444455556666"
QUEUE = f"arn:aws:sqs:{REGION}:{ACCOUNT}:new-exports"
TOPIC = f"arn:aws:sns:{REGION}:{ACCOUNT}:exports-done"
GONE = f"arn:aws:sns:{REGION}:{ACCOUNT}:{SAMPLE_GONE_TOPIC}"
FUNCTION = f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:load-exports"


class Refused(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code, "Message": ""}}


def topic(arn=TOPIC, ident="by-hand", events=("s3:ObjectCreated:*",), **rules):
    flt = {"Filter": {"Key": {"FilterRules": [{"Name": k, "Value": v} for k, v in rules.items()]}}} if rules else {}
    return {"Id": ident, "TopicArn": arn, "Events": list(events), **flt}


def topics(*found):
    return {"TopicConfigurations": list(found)}


def answering(result):
    """client_for whose every call gives result, or raises it; .asked holds (service, region, method, parameters)."""
    def client_for(service, region):  # noqa: F811
        class Client:
            def __getattr__(self, method):
                def call(**kw):
                    client_for.asked.append((service, region, method, kw))
                    if isinstance(result, Exception):
                        raise result
                    return result
                return call
        return Client()
    client_for.asked = []
    return client_for


# ------------------------------------------------------------ in words

@pytest.mark.parametrize("more, words", [
    ({}, "object created to topic exports-done"),
    ({"prefix": "raw/"}, "object created (folder raw/) to topic exports-done"),
    ({"Prefix": "raw/2026-", "Suffix": ".csv"},
     "object created (names starting with raw/2026-, names ending with .csv) to topic exports-done"),
    ({"prefix": "my+files%2F"}, "object created (folder my files/) to topic exports-done"),
])
def test_filters_in_words(more, words):
    assert W.describe_notifications(topics(topic(**more)), {}, ACCOUNT) == words + " (not made by this tool)"


@pytest.mark.parametrize("events, words", [
    (["s3:ObjectRemoved:*"], "object removed"),
    (["s3:ObjectCreated:Put", "s3:ObjectCreated:Copy"], "object created (Put only) or object created (Copy only)"),
    (["s3:ObjectRestore:Completed"], "archive restore (Completed only)"),
    (["s3:ReducedRedundancyLostObject"], "object lost (Reduced Redundancy)"),
    (["s3:SomethingNew:*"], "s3:SomethingNew:*"), ([], "no event")])
def test_events_in_words(events, words):
    assert W.event_words(events) == words


@pytest.mark.parametrize("arn, words", [
    (QUEUE, "queue new-exports"), (FUNCTION + ":live", "function load-exports:live"),
    (TOPIC.replace(ACCOUNT, OTHER), f"topic exports-done in account {OTHER}"),
    ("odd", "odd"), ("", "a target with no name")])
def test_targets_in_words(arn, words):
    assert W.target_words(arn, ACCOUNT) == words


def test_none_and_eventbridge():
    assert W.describe_notifications({}, {}, ACCOUNT) == W.describe_notifications(None, {}, ACCOUNT) == "off"
    bridge = {"EventBridgeConfiguration": {}}
    assert W.describe_notifications(bridge, {}, ACCOUNT) == "every event to EventBridge"
    details = W.notification_details(bridge, {}, ACCOUNT)
    assert "not checked here" in details and "Every target exists" not in details


def test_many_are_shortened_broken_ones_first():
    config = topics(*(topic(TOPIC + str(i), f"n{i}", prefix=f"f{i}/") for i in range(100)))
    last = TOPIC + "99"
    text = W.describe_notifications(config, {last: W.GONE}, ACCOUNT)
    assert text.startswith("100 notifications: object created (folder f99/) to topic exports-done99 (TARGET GONE)")
    assert text.endswith(f"and {100 - W.SHOWN} more")
    details = W.notification_details(config, {TOPIC + str(i): W.GONE for i in range(100)}, ACCOUNT)
    assert f"and {100 - W.SHOWN} more no longer exist," in details


# ------------------------------------------------------------ is the target there

@pytest.mark.parametrize("arn, answer, state", [
    (QUEUE, {}, "found"), (TOPIC, {}, "found"), (FUNCTION, {}, "found"),
    (QUEUE, Refused("AWS.SimpleQueueService.NonExistentQueue"), "gone"), (QUEUE, Refused("QueueDoesNotExist"), "gone"),
    (TOPIC, Refused("NotFound"), "gone"), (FUNCTION, Refused("ResourceNotFoundException"), "gone"),
    (QUEUE.replace(ACCOUNT, OTHER), Refused("AWS.SimpleQueueService.NonExistentQueue"), "unsure"),
    (TOPIC, Refused("AuthorizationError"), "unsure"), (FUNCTION, Refused("AccessDeniedException"), "unsure"),
    (QUEUE, Refused("Throttling"), "unsure"), (QUEUE, TimeoutError(), "unsure"),
    ("odd", {}, "unsure"), (f"arn:aws:events:{REGION}:{ACCOUNT}:rule/x", {}, "unsure")])
def test_only_a_plain_no_such_name_counts_as_gone(arn, answer, state):
    assert W.target_state(answering(answer), arn, ACCOUNT) == state


def test_an_alias_is_left_off_and_each_target_is_asked_once():
    asks = answering({})
    W.target_state(asks, FUNCTION + ":live", ACCOUNT)
    assert asks.asked == [("lambda", REGION, "get_function_concurrency", {"FunctionName": FUNCTION})]
    asks = answering({})
    assert W.target_states(asks, topics(topic(), topic(ident="b")), ACCOUNT) == {TOPIC: "found"} and len(asks.asked) == 1
    asks = answering({})
    states = W.target_states(asks, topics(*(topic(TOPIC + str(i)) for i in range(100))), ACCOUNT)
    assert len(asks.asked) == W.CHECKED and list(states.values()).count("unsure") == 100 - W.CHECKED


def test_targets_that_could_not_be_checked_are_not_called_broken():
    details = W.notification_details(topics(topic()), {TOPIC: W.UNSURE}, ACCOUNT)
    assert details.startswith("Could not check that topic exports-done exists.") and "Broken" not in details


# ------------------------------------------------------------ S3's spelling of a filter

class Answers:
    def __init__(self, config):
        self.config = config

    def get_bucket_notification_configuration(self, **kw):
        return json.loads(json.dumps({**self.config, "ResponseMetadata": {}}))


def test_s3s_capital_letters_do_not_hide_a_folder():
    """S3 answers "Prefix" for the "prefix" it was sent: the folder was not seen, so every folder seemed to overlap and
    a notification just written seemed to differ."""
    config = {}
    add_direct(config, "sns", TOPIC, "created", "raw/")
    s3 = json.loads(json.dumps(config))
    s3["TopicConfigurations"][0]["Filter"]["Key"]["FilterRules"][0]["Name"] = "Prefix"
    found = notifications(Answers(s3), BUCKET, ACCOUNT)
    assert found == config
    add_direct(found, "sns", TOPIC, "created", "raw/")
    assert found == config                                        # already set
    add_direct(found, "sqs", QUEUE, "created", "other/")           # another folder is no overlap
    assert len(found["QueueConfigurations"]) == 1
    with pytest.raises(PlanRefused, match="overlaps"):
        add_direct(found, "sqs", QUEUE, "created", "raw/in/")


# ------------------------------------------------------------ the bucket page and plans, on the sample and on Moto

# Moto signs in as its own made-up account; a target in any other one is never called gone.
ME = "123456789012" if os.environ.get("TW_S3_TEST_MOTO") == "1" else ACCOUNT
MY_QUEUE, MY_TOPIC, MY_GONE = (arn.replace(ACCOUNT, ME) for arn in (QUEUE, TOPIC, GONE))


@pytest.fixture
def bucket(service, backend):  # noqa: F811
    """A managed bucket, with the queue and the topic there; MY_GONE is not."""
    s3 = service.tool.aws.s3(REGION)
    raw = getattr(s3, "_client", s3)
    raw.create_bucket(Bucket=BUCKET)
    raw.put_bucket_tagging(Bucket=BUCKET, Tagging={"TagSet": [{"Key": "ManagedBy", "Value": service.tool.s.managed_by}]})
    if backend is None:
        import boto3
        assert service.tool._account() == ME
        boto3.client("sqs", region_name=REGION).create_queue(QueueName="new-exports")
        boto3.client("sns", region_name=REGION).create_topic(Name="exports-done")
    return raw


def fact(service):  # noqa: F811
    return next(f for f in get(service, f"buckets/{BUCKET}", 200)["facts"] if f["label"] == "Event notifications")


def put(raw, config):
    raw.put_bucket_notification_configuration(Bucket=BUCKET, NotificationConfiguration=config)


def test_the_bucket_page_shows_targets_and_filters(service, bucket):  # noqa: F811
    assert fact(service)["value"] == "off"
    tool = service.tool
    for target, event, folder in ((MY_QUEUE, "created", "raw"), (MY_TOPIC, "removed", "")):
        plan = plan_notify(tool.aws, ME, tool.s, BUCKET, target, event, folder)
        assert not any("refuse" in n for n in plan.notes)
        result = apply_plan(plan, tool.aws.s3(REGION), ME, confirm=BUCKET, settings=tool.s, target_for=tool.aws.client)
        assert result.ok, result.message
    shown = fact(service)
    assert shown["value"] == "object created (folder raw/) to queue new-exports; object removed to topic exports-done"
    assert shown["details"].startswith("Every target exists.")


def test_the_bucket_page_names_a_broken_target(service, bucket):  # noqa: F811
    put(bucket, topics(topic(MY_TOPIC), topic(MY_GONE, "old", ["s3:ObjectRemoved:*"], suffix=".csv")))
    shown = fact(service)
    assert shown["value"].startswith(f"object removed (names ending with .csv) to topic {SAMPLE_GONE_TOPIC} (TARGET GONE)")
    assert f"Broken: topic {SAMPLE_GONE_TOPIC} no longer exists" in shown["details"]
    assert "exports-done" not in shown["details"]


def test_a_queue_deleted_after_the_notification_was_set(service, bucket, backend):  # noqa: F811
    if backend is not None:
        pytest.skip("the sample's queues cannot be deleted; runs on Moto")
    import boto3
    put(bucket, {"QueueConfigurations": [{"QueueArn": MY_QUEUE, "Events": ["s3:ObjectCreated:*"]}]})
    assert "Every target exists." in fact(service)["details"]
    sqs = boto3.client("sqs", region_name=REGION)
    sqs.delete_queue(QueueUrl=sqs.get_queue_url(QueueName="new-exports")["QueueUrl"])
    assert "Broken: queue new-exports no longer exists" in fact(service)["details"]


def test_a_plan_says_s3_will_refuse_it_while_another_target_is_gone(service, bucket):  # noqa: F811
    tool = service.tool
    put(bucket, topics(topic(MY_GONE, "old", ["s3:ObjectRemoved:*"])))
    plan = plan_notify(tool.aws, ME, tool.s, BUCKET, MY_QUEUE, "created", "raw")
    [note] = [n for n in plan.notes if "S3 will refuse this change" in n]
    assert SAMPLE_GONE_TOPIC in note and plan.calls
    config = topics(topic(MY_GONE, "old", ["s3:ObjectRemoved:*"]))
    add_direct(config, "sqs", MY_QUEUE, "created", "raw/")
    put(bucket, config)
    again = plan_notify(tool.aws, ME, tool.s, BUCKET, MY_QUEUE, "created", "raw")
    assert not again.calls and not any("will refuse" in n for n in again.notes)
    undo = plan_notify(tool.aws, ME, tool.s, BUCKET, MY_QUEUE, "created", "raw", remove=True)
    assert undo.calls and any("will refuse" in n for n in undo.notes)


def test_taking_out_the_broken_one_itself_is_not_refused(service, bucket):  # noqa: F811
    tool = service.tool
    put(bucket, topics(topic(MY_GONE, direct_id(MY_GONE, "created", ""))))
    plan = plan_notify(tool.aws, ME, tool.s, BUCKET, MY_GONE, "created", remove=True)
    assert plan.calls and not any("will refuse" in n for n in plan.notes)


def test_notifications_that_cannot_be_read_do_not_stop_the_page(service, bucket, monkeypatch):  # noqa: F811
    from tidewater_s3 import web
    monkeypatch.setattr(web, "notifications", lambda *a: (_ for _ in ()).throw(Refused("AccessDenied")))
    assert fact(service)["value"] not in ("off", "")
