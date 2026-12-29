"""Stop managing a bucket: Tidewater's own tags go, and nothing else about it changes.

One call, PutBucketTagging, without ManagedBy, DataSensitivity, RetentionDays, Scope and every tag the tool keeps for itself (Tw...).
Owner, Project, Environment, Description and the person's own tags stay, and so do its settings and files. The bucket can be chosen
again later.

Refused while access given with Tidewater is recorded: its rule would stay in the bucket policy with nothing left that says whose it is.
The plan names what goes on in AWS without Tidewater: files and old copies the bucket's own cleanup rules delete, and what else is on.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from . import access_points as AP
from . import backups as BACKUPS
from . import lifecycle as LIFECYCLE
from . import malware as SCAN
from .express_name import is_express
from .change import ClientFor, locate
from .events import notifications
from .grants import grants
from .network import TAG_NETWORK
from .plan import Call, Plan
from .recipe import TAG_EMPTYING, TAG_MANAGED_BY, PlanRefused, day_words, request_from_tags
from .replication import replication
from .replication_health import active
from .settings import Settings
from .tags import hidden_tag
from .verify import describe

ACTION = "stop-managing"
OURS = ("ManagedBy", "DataSensitivity", "RetentionDays", "Scope")
NOTHING_ELSE = "Nothing about the bucket changes, except that Tidewater's own tags are removed."
STOPS = "What stops: the nightly check, its size and cost, and warnings about it."
AGAIN = "You can choose the bucket again later."


def ours(key: str) -> bool:
    """Whether this is one of the tags that go."""
    return key in OURS or hidden_tag(key)


def kept(tags: dict[str, str]) -> dict[str, str]:
    """The tags the bucket is left with."""
    return {k: v for k, v in tags.items() if not ours(k)}


def access_problem(tags: dict[str, str]) -> str | None:
    """Why it can't be let go while access is given with Tidewater, or None."""
    n = len({g.principal for g in grants(tags)})
    if not n:
        return None
    return ("First remove the access given with Tidewater. "
            f"{'1 person' if n == 1 else f'{n} people'} can open this bucket because of a rule Tidewater wrote. Remove it on the "
            "bucket's Access card first. Otherwise it stays, and Tidewater can't remove it any more.")


def deletes_on(lifecycle: Any) -> list[str]:
    """What the bucket's own cleanup rules go on deleting, one phrase each, with the days read from the bucket."""
    out = []
    for rule in LIFECYCLE.rules_in(lifecycle).values():
        if rule.get("status", "Enabled") != "Enabled":
            continue
        what = LIFECYCLE.scope(rule)
        if days := rule.get("expire_days"):
            out.append(f"{what} after {day_words(days)}")
        if date := rule.get("expire_date"):
            out.append(f"{what} from {str(date)[:10]} on")
        if days := rule.get("old_version_days"):
            newest = rule.get("newer_versions_kept")
            out.append(f"old copies of {what} after {day_words(days)}" + (f", except the newest {newest}" if newest else ""))
    return out


def still_on(client: Any, client_for: Callable[[str, str], Any], region: str, account: str, bucket: str,
             tags: dict[str, str]) -> tuple[list[str], list[str]]:
    """(what else is on for the bucket, what could not be looked at). Settings are read, never files."""
    looks: tuple[tuple[str, Callable[[], Any]], ...] = (
        ("backups", lambda: BACKUPS.find(client_for("backup", region), bucket)),
        ("notifications", lambda: any(notifications(client, bucket, account).values())),
        ("malware scanning", lambda: SCAN.TAG in tags),
        ("replication", lambda: active(replication(client, bucket, account))),
        ("access points", lambda: AP.list_points(client_for("s3control", region), account, bucket)),
    )
    on, unread = [], []
    for what, look in looks:
        try:
            if look():
                on.append(what)
        except Exception:
            # Said in the plan as not looked at; it does not stop the plan, as nothing here is changed by it.
            unread.append(what)
    return on, unread


def plan_stop(client_for: ClientFor, account_id: str, settings: Settings, bucket: str,
              any_client: Callable[[str, str], Any]) -> Plan:
    """The plan that lets the bucket go. any_client(service, region)."""
    if is_express(bucket):
        raise PlanRefused({"bucket": "Tidewater can't stop managing a high-speed bucket yet. To do it yourself, remove its ManagedBy tag in AWS"})
    region, client = locate(client_for, settings, bucket, account_id)
    found = describe(client, bucket, account_id)
    tags = found["tags"]
    if tags.get(TAG_MANAGED_BY) not in settings.marks:
        raise PlanRefused({"bucket": f"Tidewater doesn't manage {bucket}, so there is nothing to stop"})
    if why := access_problem(tags):
        raise PlanRefused({"grants": why})
    after = kept(tags)
    stays = f"your tags ({', '.join(after)})" if after else ""
    notes = [NOTHING_ELSE, f"Removed: {', '.join(k for k in tags if ours(k))}.",
             f"Stays: every file, {stays + ' and ' if stays else ''}all its settings.", STOPS]
    if TAG_EMPTYING in tags:
        notes.append("AWS is emptying this bucket and goes on until every file is gone. To keep what is left, choose Stop emptying first.")
    elif gone := deletes_on(found.get("lifecycle")):
        notes.append(f"AWS goes on deleting without Tidewater, by the bucket's own cleanup rules: {'; '.join(gone)}.")
    if TAG_NETWORK in tags:
        notes.append("Its network rule stays: only the networks it names can open the bucket.")
    on, unread = still_on(client, any_client, region, account_id, bucket, tags)
    if on:
        notes.append(f"These stay on and can still cost money: {', '.join(on)}. Turn them off first if you don't need them.")
    if unread:
        notes.append(f"Tidewater could not look at: {', '.join(unread)}. If they are on, they stay on.")
    notes.append(AGAIN)
    call = Call("PutBucketTagging", {"Bucket": bucket, "ExpectedBucketOwner": account_id, "Tagging": {
        "TagSet": [{"Key": k, "Value": v} for k, v in after.items()]}}, "Remove Tidewater's own tags")
    req = request_from_tags(tags, region)
    return Plan(bucket=bucket, region=region, account_id=account_id, request=req.to_dict() if req else {}, calls=(call,),
                expected={"tags": after}, notes=tuple(notes), action=ACTION, before=found)


def _tags_before(plan: Plan) -> dict[str, str] | None:
    tags = (plan.before or {}).get("tags")
    return tags if isinstance(tags, dict) else None


def problem(plan: Plan) -> str | None:
    """Why apply does not make this plan: it would do more, or less, than take Tidewater's own tags off. None when it is right."""
    had = _tags_before(plan)
    if had is None or len(plan.calls) != 1 or plan.calls[0].operation != "PutBucketTagging":
        return "A plan to stop managing a bucket only removes Tidewater's own tags."
    sent = {t["Key"]: t.get("Value", "") for t in plan.calls[0].parameters.get("Tagging", {}).get("TagSet", [])}
    if not sent == plan.expected.get("tags") == kept(had):
        return "A plan to stop managing a bucket only removes Tidewater's own tags."
    return access_problem(had)
