"""A bucket's event notifications in words, and whether each target is still there.

S3 sends each event once to a queue, topic or function named by its ARN and says nothing when that target is gone: the
messages are lost. It also refuses every later change of the bucket's notifications while one target is gone. Targets are
asked with the same reads a notification plan uses (GetQueueUrl, GetTopicAttributes, GetFunctionConcurrency). Whether a
target's own policy lets S3 send to it is not read. EventBridge has no target here: its rules decide, and are not listed.
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from urllib.parse import unquote_plus

from tidewater_toolkit.measure import and_words

from . import shown as NAMES
from .verify import error_code

FOUND, GONE, UNSURE = "found", "gone", "unsure"
SHOWN = 5       # notifications, and targets in a warning, named in one line
CHECKED = 20    # targets asked about for one page; S3 takes up to 100 notifications on a bucket
KINDS = {"Queue": "queue", "Topic": "topic", "LambdaFunction": "function"}
# GetQueueUrl, GetTopicAttributes and GetFunctionConcurrency on a name that is not there.
GONE_CODES = frozenset(("AWS.SimpleQueueService.NonExistentQueue", "QueueDoesNotExist", "NotFound", "NotFoundException",
                        "ResourceNotFoundException"))
EVENT_WORDS = {"ObjectCreated": "object created", "ObjectRemoved": "object removed", "ObjectRestore": "archive restore",
               "Replication": "replication", "LifecycleExpiration": "removed by lifecycle",
               "LifecycleTransition": "moved by lifecycle", "IntelligentTiering": "archived by Intelligent-Tiering",
               "ObjectTagging": "tags changed", "ObjectAcl": "ACL changed",
               "ReducedRedundancyLostObject": "object lost (Reduced Redundancy)"}


def entries(config: dict[str, Any] | None) -> list[tuple[str, dict[str, Any]]]:
    """(target ARN, the notification) for every queue, topic and function."""
    return [(str(e.get(kind + "Arn") or ""), e) for kind in KINDS for e in (config or {}).get(kind + "Configurations") or []]


def target_words(arn: str, account: str) -> str:
    """Like "queue new-exports", with the account when it is another one; an ARN of another shape as it is."""
    parts = arn.split(":", 5)
    kind = {"sqs": "queue", "sns": "topic", "lambda": "function"}.get(parts[2]) if len(parts) == 6 else None
    if not kind:
        return arn or "a target with no name"
    name = parts[5].removeprefix("function:")
    return f"{kind} {name}" + (f" in account {parts[4]}" if parts[4] != account else "")


def event_words(events: list[str]) -> str:
    """S3's event names in plain words, each once. A name not known here stays as S3 writes it."""
    out = []
    for event in events:
        _, _, rest = str(event).partition(":")
        family, _, one = rest.partition(":")
        words = EVENT_WORDS.get(family)
        out.append(str(event) if not words else words if one in ("", "*") else f"{words} ({one} only)")
    return " or ".join(dict.fromkeys(out)) or "no event"


def filter_words(entry: dict[str, Any]) -> str:
    """Which files: "" for all of them, else like " (folder raw/, names ending with .csv)"."""
    rules = ((entry.get("Filter") or {}).get("Key") or {}).get("FilterRules") or []
    found = {str(r.get("Name")).lower(): unquote_plus(str(r.get("Value") or "")) for r in rules}
    parts = []
    if prefix := found.get("prefix"):
        parts.append(f"{'folder' if prefix.endswith('/') else 'names starting with'} {NAMES.prefix(prefix)}")
    if suffix := found.get("suffix"):
        parts.append(f"names ending with {NAMES.prefix(suffix)}")
    return f" ({', '.join(parts)})" if parts else ""


def target_state(client_for: Callable[[str, str], Any], arn: str, account: str) -> str:
    """Whether the target is there. Only a plain "no such name" in this account counts as gone: AWS gives the same
    answer for a queue in another account that this sign-in may not see."""
    try:
        _, _, service, region, owner, name = arn.split(":", 5)
        if service == "sqs":
            client_for(service, region).get_queue_url(QueueName=name, QueueOwnerAWSAccountId=owner)
        elif service == "sns":
            client_for(service, region).get_topic_attributes(TopicArn=arn)
        elif service == "lambda":
            # A version or alias after the name is left off: this call is about the function itself.
            client_for(service, region).get_function_concurrency(FunctionName=":".join(arn.split(":")[:7]))
        else:
            return UNSURE
    except Exception as e:
        return GONE if error_code(e) in GONE_CODES and arn.split(":")[4] == account else UNSURE
    return FOUND


def target_states(client_for: Callable[[str, str], Any], config: dict[str, Any] | None, account: str,
                  wrap: Callable[[Any], Any] = lambda work: work) -> dict[str, str]:
    """Each target's state, every target asked once, at most CHECKED of them. wrap: how work is handed to a thread."""
    arns = list(dict.fromkeys(arn for arn, _ in entries(config)))
    if not arns:
        return {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        found = list(pool.map(wrap(lambda arn: target_state(client_for, arn, account)), arns[:CHECKED]))
    return {**dict.fromkeys(arns, UNSURE), **dict(zip(arns, found))}


def describe_notifications(config: dict[str, Any] | None, states: dict[str, str], account: str) -> str:
    """For the bucket page: like "object created (folder raw/) to queue new-exports". Those whose target is gone first;
    of many the first SHOWN are named."""
    parts = []
    for arn, e in sorted(entries(config), key=lambda found: states.get(found[0]) != GONE):
        parts.append(f"{event_words(e.get('Events') or [])}{filter_words(e)} to {target_words(arn, account)}"
                     + (" (TARGET GONE)" if states.get(arn) == GONE else "")
                     + ("" if str(e.get("Id")).startswith("TwEvent-") else " (not made by this tool)"))
    if "EventBridgeConfiguration" in (config or {}):
        parts.insert(0, "every event to EventBridge")
    if not parts:
        return "off"
    text = "; ".join(parts[:SHOWN])
    return text if len(parts) <= SHOWN else f"{len(parts)} notifications: {text}; and {len(parts) - SHOWN} more"


def _names(arns: list[str], account: str) -> str:
    return and_words((target_words(a, account) for a in arns), most=SHOWN, commas_only=True)


def notification_details(config: dict[str, Any] | None, states: dict[str, str], account: str) -> str:
    """The line under it: broken targets and what to do, targets that could not be checked, and what is not checked."""
    if not config:
        return "messages S3 sends when objects change"
    gone = [a for a, s in states.items() if s == GONE]
    unsure = [a for a, s in states.items() if s == UNSURE]
    said = []
    if gone:
        said.append(f"Broken: {_names(gone, account)} no longer exist{'s' if len(gone) == 1 else ''}, so these messages are "
                    "lost. Make the target again under the same name, or take the notification out in the S3 console. Until "
                    "then S3 refuses other changes to this bucket's notifications.")
    if unsure:
        said.append(f"Could not check that {_names(unsure, account)} exist{'s' if len(unsure) == 1 else ''}.")
    if states and not gone and not unsure:
        said.append("Every target exists.")
    if states:
        said.append("Whether a target lets S3 send to it is not checked.")
    if "EventBridgeConfiguration" in config:
        said.append("EventBridge rules decide where its events go; they are not checked here.")
    return " ".join(said)


def broken_note(client_for: Callable[[str, str], Any], config: dict[str, Any], account: str, skip: str = "") -> list[str]:
    """For a plan that writes config: S3 checks every target in it and refuses the whole change when one is gone.
    skip: the plan's own target, checked already."""
    states = target_states(client_for, config, account)
    gone = [a for a, s in states.items() if s == GONE and a != skip]
    return [f"S3 will refuse this change: {_names(gone, account)}, which this bucket already notifies, no longer "
            f"exist{'s' if len(gone) == 1 else ''}. Make the target again under the same name, or take that notification out "
            "in the S3 console, then plan again."] if gone else []
