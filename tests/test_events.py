import io
import json

import pytest

from conftest import ACCOUNT, owner, stub_calls
from tidewater_s3 import cli
from tidewater_s3.apply import apply_plan
from tidewater_s3.events import plan_notify, check_target
from tidewater_s3.plan import Plan
from tidewater_s3.recipe import BucketRequest, PlanRefused, build_plan
from tidewater_s3.settings import Settings, SettingsError, from_dict

REGION = "us-east-1"
S = Settings()
BASE = build_plan(BucketRequest("sales", "reports", "dev", "internal", 90, REGION), S, ACCOUNT)
BUCKET = BASE.bucket
TARGETS = {service: f"arn:aws:{service}:{REGION}:{ACCOUNT}:{resource}" for service, resource in
           [("sqs", "example"), ("sns", "example"), ("lambda", "function:example"), ("events", "rule/example")]}
OLD = {"TopicConfigurations": [{"Id": "keep", "TopicArn": TARGETS["sns"], "Events": ["s3:ObjectCreated:*"]}]}


def read(aws, service="sqs", old=OLD, mismatch=False):
    stub = aws.stub()
    stub.add_response("get_bucket_location", {}, owner(BASE))
    stub.add_response("get_bucket_tagging", {"TagSet": [{"Key": k, "Value": v}
                      for k, v in BASE.expected["tags"].items()]}, owner(BASE))
    target = TARGETS[service]
    other = aws.stubber(service)
    if service == "sqs":
        other.add_response("get_queue_url", {"QueueUrl": "example"}, {"QueueName": "example",
                           "QueueOwnerAWSAccountId": ACCOUNT})
    elif service == "sns":
        other.add_response("get_topic_attributes", {"Attributes": {"TopicArn": target}}, {"TopicArn": target})
    elif service == "lambda":
        other.add_response("get_function_concurrency", {}, {"FunctionName": target})
    else:
        pattern = {"source": ["aws.s3"], "detail-type": ["Object Deleted"],
                   "detail": {"bucket": {"name": [BUCKET]},
                              "object": {"key": [{"prefix": "other/" if mismatch else "data/in/"}]}}}
        other.add_response("describe_rule", {"Arn": target, "State": "ENABLED", "EventPattern": json.dumps(pattern)},
                           {"EventBusName": "default", "Name": "example"})
    if not mismatch:
        stub.add_response("get_bucket_notification_configuration", old, owner(BASE))


@pytest.mark.parametrize("service,kind", [("sqs", "Queue"), ("sns", "Topic"), ("lambda", "LambdaFunction"),
                                          ("events", "EventBridge")])
def test_notify(aws, service, kind):
    read(aws, service)
    target = TARGETS[service]
    plan = plan_notify(aws, ACCOUNT, S, BUCKET, target, "removed", "data/in")
    plan = Plan.from_dict(json.loads(json.dumps(plan.to_dict())))
    config = plan.calls[0].parameters["NotificationConfiguration"]
    assert config["TopicConfigurations"][0] == OLD["TopicConfigurations"][0]
    if service == "events":
        assert config["EventBridgeConfiguration"] == {}
        assert "All bucket events" in plan.notes[1]
    else:
        item = config[kind + "Configurations"][-1]
        assert item[kind + "Arn"] == target
        assert item["Events"] == ["s3:ObjectRemoved:*"]
        assert item["Filter"]["Key"]["FilterRules"] == [{"Name": "prefix", "Value": "data/in/"}]
    assert apply_plan(plan, aws.s3(REGION), ACCOUNT, target_for=aws.client).status == "refused"
    read(aws, service)
    stub_calls(aws.stub(), plan)
    aws.stub().add_response("get_bucket_notification_configuration", config, owner(BASE))
    result = apply_plan(plan, aws.s3(REGION), ACCOUNT, confirm=BUCKET, target_for=aws.client)
    assert result.ok, result.message
    read(aws, service, config)
    assert not plan_notify(aws, ACCOUNT, S, BUCKET, target, "removed", "data/in/").calls
    aws.stub().assert_no_pending_responses()
    aws.stubber(service).assert_no_pending_responses()


def test_conflict_and_stale(aws):
    read(aws)
    with pytest.raises(PlanRefused, match="overlaps"):
        plan_notify(aws, ACCOUNT, S, BUCKET, TARGETS["sqs"], "created", "data")
    read(aws)
    plan = plan_notify(aws, ACCOUNT, S, BUCKET, TARGETS["sqs"], "removed")
    read(aws, old={})
    assert apply_plan(plan, aws.s3(REGION), ACCOUNT, confirm=BUCKET, target_for=aws.client).status == "refused"
    aws.stub().assert_no_pending_responses()


def test_eventbridge_rechecks_filter(aws):
    read(aws, "events")
    plan = plan_notify(aws, ACCOUNT, S, BUCKET, TARGETS["events"], "removed", "data/in")
    read(aws, "events", mismatch=True)
    assert apply_plan(plan, aws.s3(REGION), ACCOUNT, confirm=BUCKET, target_for=aws.client).status == "refused"
    aws.stubber("events").assert_no_pending_responses()


def test_target_scope(aws):
    other = "9" * 12
    external = TARGETS["sqs"].replace(ACCOUNT, other)
    for target in (external, TARGETS["sns"] + ".fifo", TARGETS["lambda"].replace(REGION, "eu-west-1"), "*"):
        with pytest.raises(PlanRefused):
            check_target(aws.client, ACCOUNT, S, REGION, BUCKET, target, "created", "")
    with pytest.raises(SettingsError):
        from_dict({"event_accounts": ["*"]})
    allowed = from_dict({"event_accounts": [other]})
    stub = aws.stubber("sqs")
    stub.add_response("get_queue_url", {"QueueUrl": "example"}, {"QueueName": "example",
                      "QueueOwnerAWSAccountId": other})
    assert check_target(aws.client, ACCOUNT, allowed, REGION, BUCKET, external, "created", "") == "sqs"
    stub.add_client_error("get_queue_url", service_error_code="AccessDenied")
    with pytest.raises(PlanRefused):
        check_target(aws.client, ACCOUNT, allowed, REGION, BUCKET, external, "created", "")
    stub.assert_no_pending_responses()


def test_cli_preview(aws):
    read(aws, old={})
    out = io.StringIO()
    assert cli.main(["notify", BUCKET, "created", TARGETS["sqs"], "--details"], aws=aws, out=out) == 0
    assert "PutBucketNotificationConfiguration" in out.getvalue()
    assert out.getvalue().rstrip().endswith("Add --apply to make it.")      # no typed name
