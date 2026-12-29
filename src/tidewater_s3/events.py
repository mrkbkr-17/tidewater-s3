"""Add one notification while preserving all existing S3 destinations."""
import hashlib
import json
import re
from copy import deepcopy
from urllib.parse import unquote_plus

from . import partitions as PARTITIONS
from . import shown as NAMES
from .change import bucket_tags, locate
from .event_words import broken_note
from .plan import Call, Plan
from .recipe import PlanRefused, TAG_MANAGED_BY
from .settings import REGION_RE

EVENTS = {"created": "s3:ObjectCreated:*", "removed": "s3:ObjectRemoved:*"}
# S3 sends a test message when notifications are saved and refuses the whole change (InvalidArgument, "Unable to
# validate the following destination configurations") when the destination does not let S3 send to it. S3's own
# words say only that a value was not accepted.
ALLOW_S3_NOTE = ("The destination must let S3 send to it from this bucket: a queue's or topic's access policy, or a "
                 "function's resource-based permission, allowing the service s3.amazonaws.com. S3 sends a test message "
                 "when this is saved and does not save it if the message cannot go.")
NOT_ALLOWED_WORDS = ("S3 could not send its test message to the destination, so it refused the change. Let S3 "
                     "(s3.amazonaws.com) send to it from this bucket: a queue's or topic's access policy, or a function's "
                     "resource-based permission. Then make the plan again.")
DIRECT = {"sqs": "Queue", "sns": "Topic", "lambda": "LambdaFunction"}
RESOURCES = {"sqs": r"[\w-]{1,80}", "sns": r"[\w-]{1,256}",
             "lambda": r"function:[\w-]{1,64}", "events": r"rule/[\w.-]{1,64}"}


def rule_pattern(bucket, event, folder):
    """The pattern an EventBridge rule must have for this bucket, event and folder. A rule with any other is refused."""
    detail = {"bucket": {"name": [bucket]}}
    if folder:
        detail["object"] = {"key": [{"prefix": folder}]}
    return {"source": ["aws.s3"], "detail": detail,
            "detail-type": ["Object Created" if event == "created" else "Object Deleted"]}


def drop_direct(config, service, target, event, folder):
    """Take out the one notification add_direct made for this destination, event and folder; the others stay."""
    key = DIRECT[service] + "Configurations"
    rest = [c for c in config.get(key, []) if c.get("Id") != direct_id(target, event, folder)]
    if rest:
        config[key] = rest
    else:
        config.pop(key, None)


def direct_id(target, event, folder):
    """The ID of the notification this tool makes for a destination, event and folder: always the same, so it is found again to take out."""
    return "TwEvent-" + hashlib.sha256(f"{target} {event} {folder}".encode()).hexdigest()[:24]


def target_parts(target):
    """(service, region, account, resource) of a destination's ARN, or PlanRefused. Asks AWS nothing."""
    if apart := PARTITIONS.arn_refusal(target):
        raise PlanRefused({"target": apart})
    parts = target.split(":", 5)
    if (len(parts) != 6 or parts[:2] != ["arn", "aws"] or parts[2] not in RESOURCES
            or not REGION_RE.fullmatch(parts[3]) or not re.fullmatch(r"[0-9]{12}", parts[4])):
        raise PlanRefused({"target": "use an SQS, SNS, Lambda or default EventBridge rule ARN"})
    _, _, service, location, owner, resource = parts
    if not re.fullmatch(RESOURCES[service], resource, re.ASCII):
        raise PlanRefused({"target": "use a standard queue or topic, function or rule in the bucket region"})
    return service, location, owner, resource


def check_folder(folder):
    """"" (the whole bucket) or "a/b/", or PlanRefused."""
    if not folder:
        return ""
    parts = folder.removesuffix("/").split("/")
    if any(p in (".", "..") or not re.fullmatch(r"[A-Za-z0-9_.=-]+", p) for p in parts):
        raise PlanRefused({"folder": "use a literal folder path" + NAMES.folder_not_taken(folder)})
    folder = "/".join(parts) + "/"
    if len(folder) > 1024:
        raise PlanRefused({"folder": "prefix exceeds 1024 bytes"})
    return folder


def check_target(client_for, account, settings, region, bucket, target, event, folder):
    """Refuse a destination that is in another region or an account not allowed, or that AWS does not show to be there. Only reads.
    Returns its service: sqs, sns, lambda or events."""
    service, location, owner, resource = target_parts(target)
    if location != region:
        raise PlanRefused({"target": "use a standard queue or topic, function or rule in the bucket region"})
    if owner != account and (service == "events" or owner not in settings.event_accounts):
        raise PlanRefused({"target": "destination account is not allowed"})
    try:
        client = client_for(service, region)
        if service == "sqs":
            ok = client.get_queue_url(QueueName=resource, QueueOwnerAWSAccountId=owner).get("QueueUrl")
        elif service == "sns":
            ok = client.get_topic_attributes(TopicArn=target)["Attributes"]["TopicArn"] == target
        elif service == "lambda":
            # Verify the function without fetching code or environment variables.
            client.get_function_concurrency(FunctionName=target)
            ok = True
        else:
            rule = client.describe_rule(Name=resource.removeprefix("rule/"), EventBusName="default")
            ok = (rule["Arn"] == target and rule["State"] == "ENABLED"
                  and json.loads(rule.get("EventPattern", "{}")) == rule_pattern(bucket, event, folder))
    except Exception:
        raise PlanRefused({"target": "could not verify destination existence and read access"}) from None
    if not ok:
        raise PlanRefused({"target": "destination mismatch or rule is disabled or has a different pattern"})
    return service


def notifications(client, bucket, account):
    """The bucket's notifications as S3 has them, with filter names spelled one way so that two readings compare."""
    config = client.get_bucket_notification_configuration(Bucket=bucket, ExpectedBucketOwner=account)
    config.pop("ResponseMetadata", None)
    # S3 answers a filter's name as "Prefix" though it is sent as "prefix": one spelling, so that a folder is seen when
    # overlaps are looked for, and what was written reads back as planned.
    for key in DIRECT.values():
        for entry in config.get(key + "Configurations", []):
            for r in entry.get("Filter", {}).get("Key", {}).get("FilterRules", []):
                r["Name"] = r["Name"].lower()
    return config


def add_direct(config, service, target, event, folder):
    """Add a queue, topic or function to the notifications (config is changed). Refused when it overlaps one that is there, as
    S3 takes no two for the same event and folder. Nothing changes when it is there already."""
    kind = DIRECT[service]
    entry = {"Id": direct_id(target, event, folder), kind + "Arn": target, "Events": [EVENTS[event]]}
    if folder:
        entry["Filter"] = {"Key": {"FilterRules": [{"Name": "prefix", "Value": folder}]}}
    for name in DIRECT.values():
        for old in config.get(name + "Configurations", []):
            if old == entry:
                return
            rules = old.get("Filter", {}).get("Key", {}).get("FilterRules", [])
            prefix = next((unquote_plus(r["Value"]) for r in rules if r["Name"] == "prefix"), "")
            if (prefix.startswith(folder) or folder.startswith(prefix)) and any(
                    e.startswith(EVENTS[event][:-1]) for e in old["Events"]):
                raise PlanRefused({"folder": "overlaps an existing notification for this event"})
            if old.get("Id") == entry["Id"]:
                raise PlanRefused({"target": "notification ID already in use"})
    config.setdefault(kind + "Configurations", []).append(entry)


def plan_notify(aws, account, settings, bucket, target, event, folder="", remove=False):
    """The plan to add or take out a notification, for a bucket found by its name."""
    region, client = locate(aws.s3, settings, bucket, account)
    return notification_plan(client, aws.client, account, settings, bucket, region, target, event, folder, remove)


def notification_plan(client, client_for, account, settings, bucket, region, target, event, folder, remove=False):
    """remove: take the notification out again (tw-s3 undo); its destination may be gone, so it is not asked."""
    if event not in EVENTS:
        raise PlanRefused({"event": "choose created or removed"})
    folder = check_folder(folder)
    tags = bucket_tags(client, bucket, account)
    if tags.get(TAG_MANAGED_BY) not in settings.marks:
        raise PlanRefused({"bucket": "notifications require a managed bucket"})
    if remove:
        return removal_plan(client, client_for, account, bucket, region, target, event, folder, tags)
    service = check_target(client_for, account, settings, region, bucket, target, event, folder)
    old = notifications(client, bucket, account)
    new = deepcopy(old)
    notes = [f"A message goes to {target} each time an object is {event} in "
             f"{'folder ' + folder if folder else 'the bucket'}."]
    if service == "events":
        new["EventBridgeConfiguration"] = {}
        notes.append("All bucket events reach the default bus. Other matching rules can also run.")
    else:
        add_direct(new, service, target, event, folder)
        notes.append(ALLOW_S3_NOTE)
    notes.append("S3 may send test messages. Delivery and downstream processing may incur charges.")
    calls = () if new == old else (Call("PutBucketNotificationConfiguration", {
        "Bucket": bucket, "ExpectedBucketOwner": account, "NotificationConfiguration": new},
        "Set notifications and preserve previous destinations"),)
    if not calls:
        notes.insert(0, "Nothing to do: this notification is already set.")
    else:
        notes += broken_note(client_for, new, account, skip=target)
    return Plan(bucket, region, account, dict(target=target, event=event, folder=folder), calls,
                {"notifications": new}, tuple(notes), action="notify",
                before={"tags": tags, "notifications": old})


def removal_plan(client, client_for, account, bucket, region, target, event, folder, tags):
    """The plan that takes one notification out and keeps the others. The event bus stays on while upload scanning needs it."""
    service = (target.split(":") + ["", "", ""])[2]
    old = notifications(client, bucket, account)
    new = deepcopy(old)
    if service in DIRECT:
        drop_direct(new, service, target, event, folder)
        notes = [f"No message goes to {target} any more for objects {event} in "
                 f"{'folder ' + folder if folder else 'the bucket'}. Other notifications stay."]
    elif "TwScan" in tags:
        raise PlanRefused({"bucket": "upload scanning needs the bucket's event delivery; turn scanning off first"})
    else:
        new.pop("EventBridgeConfiguration", None)
        notes = ["The bucket's events no longer reach the default EventBridge bus, so no rule there runs for them. The "
                 "rule itself stays."]
    calls = () if new == old else (Call("PutBucketNotificationConfiguration", {
        "Bucket": bucket, "ExpectedBucketOwner": account, "NotificationConfiguration": new},
        "Take the notification out and keep the others"),)
    if not calls:
        notes = ["Nothing to do: this notification is already gone."]
    else:
        notes += broken_note(client_for, new, account)
    return Plan(bucket, region, account, dict(target=target, event=event, folder=folder, remove=True), calls,
                {"notifications": new}, tuple(notes), action="notify", before={"tags": tags, "notifications": old})
