"""A bucket managed with only its tags: its settings are as they were found, and nothing it did not ask for may change.

The tag TwAsFound (the day it was chosen) marks such a bucket. The rule stands here, in problem(), and nowhere else. Every plan passes
it when it is finished (check: the console's and the command line's) and again before the first call of an apply. It goes by a list of
what was looked at (LOOKED_AT): a kind of plan that is not on it is refused, so a new action is refused until somebody has looked.

Bringing the settings under the rules is one plan of its own, change.plan_adopt without tags_only: then the tag goes.

How the settings were on that day is kept in the state folder, as one digest for each setting, never the setting itself. The check
counts a setting that is still so as found, and reports one that changed since. Without a digest a setting counts as found.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable
from dataclasses import replace
from pathlib import Path
from typing import Any

from .plan import Plan
from .recipe import PlanRefused
from .settings import AS_FOUND_TAG as TAG
from .verify import differences, tags_written

FOLDER = "as-found"
TAGGING = "PutBucketTagging"
STATUS = "As you found it"        # in the status column, where a bucket under the rules has "As set up"
# What a refusal says (agreed). The bucket's page has the button it means.
REFUSED = "This bucket still has its own settings. Match it to your rules first."
# The same, when apply stops. Written out, as the check of docs/errors.md reads the words from here.
NOT_APPLIED = "This bucket still has its own settings. Match it to your rules first. Nothing was changed."
SEE_CHANGES = "See the changes"

# The calls that write a setting of the rules (sealed.py has the same list for the plans that may hold them).
_SETTINGS = frozenset({"PutPublicAccessBlock", "PutBucketOwnershipControls", "PutBucketEncryption", "PutBucketVersioning",
                       "PutBucketLifecycleConfiguration", "PutBucketPolicy", "PutBucketTagging", "PutBucketLogging",
                       "PutObjectLockConfiguration"})
# The tags that say what the settings should be: a new value asks for other settings.
SETTING_TAGS = frozenset({"ManagedBy", "DataSensitivity", "RetentionDays", "Folders", "Scope", TAG})
# The kinds of plan somebody looked at -> the calls of _SETTINGS each may hold. Its other calls are its own subject (an inventory
# report, a backup), and apply lets no plan hold those of another kind. Not here, so refused: fix, empty, grant, revoke, network.
LOOKED_AT: dict[str, frozenset[str]] = {
    "change": frozenset({TAGGING}), "limit": frozenset({TAGGING}), "scan": frozenset({TAGGING}), "access-point": frozenset({TAGGING}),
    "lock": frozenset({TAGGING, "PutObjectLockConfiguration"}), "adopt": frozenset({TAGGING}), "stop-managing": frozenset({TAGGING}),
    **dict.fromkeys(("delete", "metrics", "notify", "backup", "cors", "replicate", "tiering", "inventory", "lens", "tables"), frozenset()),
}
# The one tag each of these writes as its record.
RECORDS = {"limit": "TwSizeLimitGB", "lock": "TwObjectLock", "scan": "TwScan", "access-point": "TwAccessPoints"}


def _own_tag(action: str, key: str) -> bool:
    if action == "change":
        return key not in SETTING_TAGS and not key.startswith("Tw")
    if action == "stop-managing":
        from .stop_managing import ours
        return ours(key)
    return key == RECORDS.get(action)


def problem(plan: Plan, tags: Callable[[], dict[str, str]]) -> str | None:
    """Why this plan may not be made on a bucket managed with only its tags, or None. tags: reads the bucket's tags, asked only
    when the plan does not hold them and the answer hangs on them."""
    if plan.action == "create" or not plan.calls:
        return None
    writes = {c.operation for c in plan.calls if c.service == "s3" and c.operation in _SETTINGS}
    may, after = LOOKED_AT.get(plan.action), tags_written(plan)
    if may is not None and not writes:
        return None
    known = (plan.before or {}).get("tags")
    before = known if isinstance(known, dict) else tags()
    if plan.action == "adopt":      # starting with only the tags, or the plan for its settings, after which the mark is gone
        return REFUSED if after is not None and TAG in after and not writes <= LOOKED_AT["adopt"] else None
    if TAG not in before:
        return None
    if may is None or not writes <= may:
        return REFUSED
    changed = {k for k in {*before, *(after or {})} if before.get(k) != (after or {}).get(k)} if after is not None else set()
    return None if all(_own_tag(plan.action, k) for k in changed) else REFUSED


def check(plan: Plan, client_for: Callable[[str], Any]) -> Plan:
    """The finished plan, or PlanRefused."""
    if why := problem(plan, lambda: _read(client_for(plan.region), plan)):
        raise PlanRefused({"bucket": why})
    return plan


def _read(client: Any, plan: Plan) -> dict[str, str]:
    from .change import bucket_tags
    return bucket_tags(client, plan.bucket, plan.account_id)


def read_with(client: Any, plan: Plan) -> Callable[[], dict[str, str]]:
    """A reading of the bucket's tags for problem(), made only when it asks."""
    return lambda: _read(client, plan)


def tags_plan(target: Plan, found: dict[str, Any], action: str, tags: dict[str, str], notes: Iterable[str] = ()) -> Plan:
    """The plan that writes only the bucket's tags. target: the full recipe, for its tagging call."""
    call = next(c for c in target.calls if c.operation == TAGGING)
    calls = () if tags == found.get("tags") else (
        replace(call, parameters={**call.parameters, "Tagging": {"TagSet": [{"Key": k, "Value": v} for k, v in tags.items()]}}),)
    said = [*notes, "Only the bucket's tags change; its other settings are left as they are."] if calls else [
        "Nothing to do: its tags are already as asked."]
    return Plan(bucket=target.bucket, region=target.region, account_id=target.account_id, request=target.request, calls=calls,
                expected={"tags": tags}, notes=tuple(said), action=action, before=found)


# ------------------------------------------------------------ the settings on the day it was chosen

def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def _file(settings: Any, bucket: str) -> Path:
    return Path(settings.state_dir).expanduser() / FOLDER / f"{bucket}.json"


def after_apply(plan: Plan, settings: Any) -> None:
    """Keep how the settings were when only the tags were taken on; forget it when they came under the rules, or the bucket went or was let go."""
    from .keep import write_whole
    if plan.action not in ("adopt", "delete", "stop-managing"):
        return
    path = _file(settings, plan.bucket)
    try:
        if TAG not in (tags_written(plan) or {}):
            path.unlink(missing_ok=True)
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        was = {k: _digest(v) for k, v in (plan.before or {}).items() if k != "tags"}
        write_whole(path, json.dumps({"version": 1, "settings": was}) + "\n")
    except OSError:
        pass        # not kept: every setting then counts as found, as the docstring says


def _kept(settings: Any, bucket: str) -> dict[str, Any]:
    try:
        doc = json.loads(_file(settings, bucket).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):   # none kept, or damaged: every setting counts as found
        return {}
    was = doc.get("settings") if isinstance(doc, dict) else None
    return was if isinstance(was, dict) else {}


def split(diffs: list[dict[str, Any]], found: dict[str, Any], settings: Any, bucket: str) -> tuple[list[dict[str, Any]], int]:
    """The differences to report, and how many settings are as they were found."""
    was = _kept(settings, bucket)
    theirs = {d["setting"] for d in diffs if d["setting"] in found and d["setting"] != "tags"
              and was.get(d["setting"], _digest(found[d["setting"]])) == _digest(found[d["setting"]])}
    return [d for d in diffs if d["setting"] not in theirs], len(theirs)


def count(target: Plan, found: dict[str, Any]) -> int:
    """How many settings of a bucket not managed yet differ from the rules."""
    return len(differences({k: v for k, v in target.expected.items() if k != "tags"}, found))


def words(n: int) -> str:
    """The agreed line of the bucket's page."""
    return ("" if not n else "1 setting is as you found it, and doesn't match your rules." if n == 1 else
            f"{n} settings are as you found them, and don't match your rules.")
