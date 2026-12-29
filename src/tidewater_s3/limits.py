"""Size alerts: a size limit per bucket; over it, the Overview and Needs you say so. Nothing is blocked.

S3 has no size quota, so a limit here is only a line to watch: no upload is refused and nothing is
removed when a bucket passes it. A bucket's limit is, first found:

- its own tag TwSizeLimitGB (whole GB), set by `tw-s3 limit NAME GB|off` or the bucket page's Size limit
  form (plan, confirm, apply: one PutBucketTagging call, no name typed back as nothing is lost);
- the setting size_limits (a table, bucket name to GB);
- the setting size_limit_gb (every other managed bucket; 0, the default, means none).

The size is the Overview's storage number (CloudWatch BucketSizeBytes, all storage classes, once a
day), so an alert can lag a day behind the bucket. Old versions count, as S3 charges for them.
Nothing here calls AWS: the alerts are worked out from the kept numbers and the last check.
"""

from __future__ import annotations

import math
import re
from dataclasses import replace
from typing import Any

from . import mark as MARK
from . import tags as TAGS
from .change import ClientFor, _people_tags, converge, locate
from .grants import with_grants
from .region_keys import keyless
from .plan import Plan
from .recipe import TAG_EMPTYING, TAG_MANAGED_BY, PlanRefused, emptying, request_from_tags
from .settings import Settings
from .state import when_text
from .verify import describe

TAG_SIZE_LIMIT = "TwSizeLimitGB"
MAX_LIMIT_GB = 10_000_000   # 10 PB: well past any one bucket this tool is likely to see
_DIGITS = re.compile(r"[0-9]{1,9}")   # ASCII only: str.isdigit() also takes "²" (int() fails) and "５００"


def parse_limit(value: Any) -> int | None:
    """A limit in whole GB from a tag, a field or the command line; None when not a valid one."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        n = value
    elif isinstance(value, str) and _DIGITS.fullmatch(value.strip()):
        n = int(value.strip())
    else:
        return None
    return n if 1 <= n <= MAX_LIMIT_GB else None


def limit_for(bucket: str, entry: dict[str, Any] | None, settings: Settings) -> tuple[int | None, str]:
    """(limit in GB or None, where it comes from: "bucket tag", "settings" or ""). A kept limit that is not a
    valid one (a state file edited by hand or half-written) is ignored, as the check ignores such a tag."""
    tagged = parse_limit(entry.get("size_limit_gb")) if isinstance(entry, dict) else None
    if tagged:
        return tagged, "bucket tag"
    if bucket in settings.size_limits:
        return settings.size_limits[bucket], "settings (size_limits)"
    if settings.size_limit_gb:
        return settings.size_limit_gb, "settings (size_limit_gb)"
    return None, ""


def sizes(stats: dict[str, Any] | None, check: dict[str, Any] | None, settings: Settings) -> list[dict[str, Any]]:
    """Every managed bucket with a limit: [{bucket, size_gb, limit_gb, source, percent, state}],
    state "over", "near" (at size_warn_percent or more) or "ok"; over first, then by percent.
    A bucket with no storage number yet is left out (nothing to compare)."""
    per_bucket = stats.get("per_bucket") if isinstance(stats, dict) else None
    per_bucket = per_bucket if isinstance(per_bucket, dict) else {}
    listed = check.get("buckets") if isinstance(check, dict) else None
    entries = {b["bucket"]: b for b in (listed if isinstance(listed, list) else [])
               if isinstance(b, dict) and isinstance(b.get("bucket"), str) and b["bucket"]}
    out = []
    # Only the buckets the latest check lists, when there is one (even one that found none: a bucket deleted since its
    # numbers were kept is not "over"); with no check yet, every bucket with numbers.
    checked = isinstance(listed, list) and (bool(entries) or not listed)   # a list of nothing readable is damaged
    for name in sorted(set(entries) | (set(per_bucket) if not checked else set())):
        limit, source = limit_for(name, entries.get(name), settings)
        kept = per_bucket.get(name)
        size = kept.get("size_gb") if isinstance(kept, dict) else None
        if not limit or not _gb(size):
            continue
        percent = size / limit * 100
        state = "over" if size > limit else "near" if percent >= settings.size_warn_percent else "ok"
        out.append({"bucket": name, "size_gb": round(size, 3) or size, "limit_gb": limit, "source": source,
                    "percent": round(percent, 1), "state": state})
    order = {"over": 0, "near": 1, "ok": 2}
    return sorted(out, key=lambda a: (order[a["state"]], -a["percent"], a["bucket"]))


def _gb(size: Any) -> bool:
    """A storage number that can be compared: a finite number, 0 or more (not text, not true/false)."""
    return isinstance(size, (int, float)) and not isinstance(size, bool) and math.isfinite(size) and size >= 0


def over(found: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Only the buckets over their limit, from sizes()."""
    return [a for a in found if a["state"] == "over"]


def line(a: dict[str, Any]) -> str:
    """One bucket's size against its limit, in words."""
    gb = a["size_gb"]
    shown = "under 0.1" if 0 < gb < 0.05 else f"{gb:,.1f}"     # in GB like the limit; never 0.0 for a few MB
    percent = f"{a['percent']:.0f}"
    if percent == "100" and a["state"] != "over" and a["size_gb"] < a["limit_gb"]:
        percent = "99"      # just under: never "100 %" beside "near"
    elif percent == "100" and a["state"] == "over":
        percent = "over 100"
    return f"{shown} GB of {a['limit_gb']:,} GB ({percent}%)"


def text(found: list[dict[str, Any]], at: str | None) -> str:
    """tw-s3 limit without a bucket: how many are over or near, then a line for each. at: when the storage numbers were read."""
    if not found:
        return ("No size limits set (tw-s3 limit NAME GB, or the settings size_limit_gb and size_limits), "
                "or no storage numbers kept yet.")
    o = over(found)
    near = [a for a in found if a["state"] == "near"]
    head = (f"{len(o)} bucket{'' if len(o) == 1 else 's'} over {'its' if len(o) == 1 else 'their'} size limit" if o
            else "No bucket over its size limit")
    head += f", {len(near)} near it" if near else ""
    lines = [head + (f" (storage numbers from {when_text(at)}):" if at else ":")]
    for a in found:
        lines.append(f"  {a['bucket']}: {line(a)}, {a['state']}; limit from the {a['source']}")
    lines.append("Nothing is blocked: S3 has no size quota. Raise the limit, or tidy the bucket (expiry, earlier versions).")
    return "\n".join(lines)


def plan_limit(client_for: ClientFor, account_id: str, settings: Settings, bucket: str, gb: int | None) -> Plan:
    """Set (gb) or remove (None) the bucket's own size limit: its TwSizeLimitGB tag, nothing else."""
    region, client = locate(client_for, settings, bucket, account_id)
    found = describe(client, bucket, account_id)
    tags = found["tags"]
    if tags.get(TAG_MANAGED_BY) not in settings.marks:
        raise PlanRefused({"bucket": ("this tool sets limits only on buckets made or adopted with it (they have a "
                                      "ManagedBy tag)")})
    req = request_from_tags(tags, region)
    if req is None:
        raise PlanRefused({"bucket": "its tags no longer say what it was made from; adopt it again to repair them"})
    settings = MARK.as_it_is(settings, tags)
    target = with_grants(keyless(req, settings, region, found, account_id, bucket), tags, settings)
    if TAG_EMPTYING in tags:
        target = emptying(target, tags[TAG_EMPTYING])
    people = _people_tags(tags, settings)
    had = people.pop(TAG_SIZE_LIMIT, None)
    if gb is not None:
        people[TAG_SIZE_LIMIT] = str(gb)
    tags_after = {**people, **target.expected["tags"]}
    TAGS.check_room(tags_after, "limit", "the size limit")
    notes = []
    if gb is None:
        fallback, source = limit_for(bucket, None, settings)
        if had is None:   # already off: nothing to do, like cors, tiering, inventory and backup off
            notes.append("It has no size limit of its own; "
                         + (f"the {source} limit of {fallback:,} GB applies." if fallback else "no limit applies."))
        else:
            own = f"{int(had):,} GB" if parse_limit(had) else f"{had!r} (not a valid limit, so it was not used)"
            notes.append(f"The bucket's own limit of {own} goes; "
                     + (f"the {source} limit of {fallback:,} GB applies instead." if fallback
                        else "no limit applies then."))
    else:
        notes.append(f"Size limit {gb:,} GB. Over it, the Overview and Needs you say so; nothing is blocked "
                     "(S3 has no size quota) and nothing is removed.")
    plan = converge(target, found, "limit", tags_after)
    # Only the tag: other drift is the repair plan's business, not this one's.
    calls = tuple(c for c in plan.calls if c.operation == "PutBucketTagging")
    if calls:
        notes.append("Only the bucket's tags change; its other settings are left as they are.")
    else:   # already as asked: never "one PutBucketTagging call" with none
        notes = [f"Nothing to do: its size limit is already {gb:,} GB." if gb is not None
                 else "Nothing to do: i" + notes[0][1:]]   # "It has no size limit of its own; ..."
    return replace(plan, calls=calls, expected={"tags": tags_after}, notes=tuple(notes),
                   request={**plan.request, "limit_gb": gb})
