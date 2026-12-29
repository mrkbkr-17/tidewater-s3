"""Old versions: what they cost a month, oldest first, and the lifecycle rule that would trim them (tw-s3 old-versions), on the
person's own sign-in.

A file that is replaced or deleted stays in the bucket as an old version, and is charged like any file, until a lifecycle rule
removes it. A normal list of files does not show it. This lists every version, opens none, adds up the old ones by age, and says
what a rule that removes them after some days would do, next to the rules the bucket has. It only reads: saving the rule is
tw-s3 storage's plan. Prices are list prices, for estimates only.
"""

from __future__ import annotations

import heapq
from datetime import datetime, timezone
from typing import Any, Iterator

from . import dates as DATES
from . import files as FILES
from . import prices as PRICES
from .lifecycle import describe_rule, rules_in
from .next_days import DAYS, Rules, _due, _files, _since, month
from .overview import plural
from .recipe import day_words, lifecycle_summary
from .transitions import _dollars
from .uploads import cost_words, rules_there

DEFAULT_LIMIT = 20
MAX_DAYS = 3650                    # as the setting old_version_days
RULE_ID = "expire-old-versions"    # the recipe's own rule, which tw-s3 storage changes
AGES = ((365, None, "a year or more"), (90, 365, "90 days to a year"), (30, 90, "30 to 90 days"), (7, 30, "7 to 30 days"),
        (0, 7, "under 7 days"))


def trim_rule(days: int) -> dict[str, Any]:
    """The rule as S3 takes it: the recipe's own, with these days."""
    return {"ID": RULE_ID, "Status": "Enabled", "Filter": {"Prefix": ""},
            "NoncurrentVersionExpiration": {"NoncurrentDays": days}, "Expiration": {"ExpiredObjectDeleteMarker": True}}


def _cost(dollars: float) -> float:
    """To a hundredth of a cent; less than that stays as it is, never 0 for something that is charged."""
    return round(dollars, 4) or dollars


class _Sum:
    """How many versions, their bytes and what they cost a month."""

    def __init__(self) -> None:
        self.count, self.bytes, self.cost = 0, 0, 0.0

    def add(self, size: int, cost: float) -> None:
        self.count, self.bytes, self.cost = self.count + 1, self.bytes + size, self.cost + cost

    def doc(self) -> dict[str, Any]:
        return {"count": self.count, "bytes": self.bytes, "monthly_cost": _cost(self.cost)}


def look(client: Any, bucket: str, owner: str, region: str, prefix: str = "", *, days: int, limit: int = DEFAULT_LIMIT,
         now: datetime | None = None, key: str = "") -> dict[str, Any]:
    """The old versions in a folder ("" is the whole bucket) or of one file (key): their cost by age, the limit oldest, and
    what removing them after days would do in the next DAYS days, against the rules there now."""
    if key and prefix:
        raise FILES.FilesRefused("Give a folder or --file, not both.")
    if key:
        FILES.check_key(key)
    if not 1 <= limit <= FILES.PAGE_MAX:
        raise FILES.FilesRefused(f"Give --limit from 1 to {FILES.PAGE_MAX}.")
    if not 1 <= days <= MAX_DAYS:
        raise FILES.FilesRefused(f"Give --days from 1 to {MAX_DAYS}.")
    prefix = FILES._real_prefix(client, bucket, owner, FILES.check_prefix(FILES.clean_prefix(prefix)), True)
    now = now or datetime.now(timezone.utc)
    there = rules_there(client, bucket, owner)
    status = FILES.versioning_status(client, bucket, owner)
    new = Rules({"lifecycle": lifecycle_summary([trim_rule(days)]), "versioning": "Enabled"}, region, now)
    old = Rules({"lifecycle": there or {}, "versioning": "Enabled"}, region, now)
    every, due, by_age, names, cut, markers, seen = _Sum(), _Sum(), [_Sum() for _ in AGES], 0, [], 0, 0
    gone, old_due = {id(new): _Sum(), id(old): _Sum()}, 0

    def rows() -> Iterator[dict[str, Any]]:
        nonlocal names, markers, seen
        for versions in _files(client, bucket, owner, cut, key or prefix, key):
            newer, above, had = 0, None, False
            seen += 1
            markers += sum(bool(v.get("marker")) for v in versions)
            for v in versions:                                  # newest first; a delete marker also makes the one under it old
                if not v.get("IsLatest"):
                    if not v.get("marker"):
                        had = True
                        yield row(v, _since(v, above), newer)
                    newer += 1
                above = v
            names += had

    def row(v: dict[str, Any], known: datetime | None, newer: int) -> dict[str, Any]:
        nonlocal old_due
        since = known or now        # without a date it counts as replaced today, so no rule is said to remove it early
        size, cls = int(v.get("Size") or 0), v.get("StorageClass") or "STANDARD"
        cost, age = month(cls, size, region), max(0, DATES.days_since(since, now) or 0)
        every.add(size, cost)
        by_age[next(i for i, (low, _, _) in enumerate(AGES) if age >= low)].add(size, cost)
        if _due(since, days) <= now:
            due.add(size, cost)
        old_due += any(_due(since, r["old_version_days"]) <= now for _, r in old._matching(v["Key"], size)
                       if r.get("old_version_days") and newer >= (r.get("newer_versions_kept") or 0))
        for rules in (new, old):
            was = rules.tally.removed[0]
            rules.version(v["Key"], size, cls, DATES.moment(v.get("LastModified")) or now, since, newer)
            if rules.tally.removed[0] > was:
                gone[id(rules)].add(size, cost)
        return {"key": v["Key"], "version_id": v.get("VersionId") or "", "replaced_at": FILES._iso(known), "days": DATES.days_since(known, now), "bytes": size,
                "storage_class": cls, "monthly_cost": _cost(cost)}

    oldest = heapq.nsmallest(limit, rows(), key=lambda r: (not r["replaced_at"], r["replaced_at"], r["key"], r["version_id"]))
    if key and not seen and not cut:
        raise FILES.FilesRefused(f"S3 has no version of a file named {FILES._visible(key)} in {bucket}. Check the name; for a folder, "
                                 "leave --file out.")
    clearing = [describe_rule(r) for r in rules_in(there).values() if r.get("status", "Enabled") == "Enabled"
                and (r.get("old_version_days") or r.get("old_version_moves"))]
    more = not clearing or due.count > old_due or gone[id(new)].count > gone[id(old)].count
    return {"bucket": bucket, "region": region, "prefix": prefix, "file": key or None, **every.doc(), "file_count": names,
            "delete_marker_count": markers,
            "by_age": [{"from_days": low, "to_days": high, **s.doc()} for (low, high, _), s in zip(AGES, by_age)],
            "old_versions": oldest, "more": every.count > len(oldest), "cut": bool(cut),
            "rules_now": None if there is None else clearing, "versioning": status or None,
            "trim": {"days": days, "trims_more": more, "lifecycle_rule": trim_rule(days), "next_run": due.doc(), "in_30_days": gone[id(new)].doc(),
                     "early_delete_cost": _cost(new.tally.early),
                     "in_30_days_now": None if there is None else gone[id(old)].doc(),
                     "command": f"tw-s3 storage {FILES.shell_word(bucket)} --old-version-days {days}"}}


def _what(s: dict[str, Any]) -> str:
    return f"{plural(s['count'], 'earlier version')}, {FILES.size_words(s['bytes'])}, {cost_words(s['monthly_cost'])}"


PAUSED = ("Versioning is paused for this bucket: while it is, a new upload or delete of a file replaces its version without an "
          "ID (null) for good instead of adding an earlier version. The earlier versions counted here stay until a rule removes them. "
          "Turning versioning on again keeps every version from then on.")
OFF = ("Versioning is off for this bucket, so S3 keeps no earlier versions: a new upload or delete replaces the file for good. "
       "tw-s3 check shows how to turn it on for a bucket this tool manages.")


def _trim_lines(doc: dict[str, Any]) -> list[str]:
    trim, now = doc["trim"], doc["rules_now"]
    if doc.get("versioning") == "off" and not doc["count"]:
        return [OFF, "Nothing was changed."]
    lines = [*([PAUSED] if doc.get("versioning") == "Suspended" else []),
             "Rules for earlier versions on the bucket now: "
             + ("not known, as your sign-in may not read them (s3:GetLifecycleConfiguration)." if now is None else
                "; ".join(now) + "." if now else "none, so earlier versions stay, and are charged, until someone removes them.")]
    had, then = trim["in_30_days_now"], trim["in_30_days"]
    if had is not None and had["count"]:
        lines.append(f"  In the next {DAYS} days they remove {_what(had)}.")
    if not trim["trims_more"]:
        return [*lines, f"A rule of {day_words(trim['days'])} removes no more than that. Add --days N, with fewer days, to see what a "
                "shorter time does.", "Nothing was changed."]
    lines.append(f"A rule that trims them: {describe_rule(next(iter(lifecycle_summary([trim['lifecycle_rule']]).values())))}.")
    if trim["next_run"]["count"]:
        lines.append(f"  At S3's next daily run it removes {_what(trim['next_run'])}.")
    lines.append(f"  In the next {DAYS} days it removes {_what(then)}." if then["count"] else
                 f"  In the next {DAYS} days it removes nothing that is an earlier version now.")
    if trim["early_delete_cost"]:
        lines.append(f"  Early-delete fees for that: at least {_dollars(trim['early_delete_cost'])}, once.")
    lines.append("  What a rule removes is gone for good. A version under Object Lock or a legal hold stays until that ends."
                 + (" The rule is for the whole bucket; these numbers are for this " + ("file" if doc.get("file") else "folder")
                    + " only." if doc["prefix"] or doc.get("file") else ""))
    lines.append(f"Nothing was changed. To see the plan for this rule, which saves nothing without --apply: {trim['command']}")
    return lines


def text(doc: dict[str, Any], limit: int = DEFAULT_LIMIT) -> str:
    """What tw-s3 old-versions prints: the total, the oldest versions first (limit of them), and the rule that would trim
    them."""
    lines = [f"Earlier versions in s3://{doc['bucket']}/{FILES._visible(doc.get('file') or doc['prefix'])}"]
    if doc.get("example"):
        lines.append(FILES.SAMPLE_NOTE)
    if doc["count"]:
        lines.append(f"Together: {_what(doc)}, of {plural(doc['file_count'], 'file')}, at list prices ({PRICES.AS_OF}"
                     + ("" if PRICES.known_region(doc["region"]) else f", those of {PRICES.DEFAULT_REGION}") + ").")
    else:
        lines.append("  none: nothing is paid for earlier versions")
    if doc["cut"]:
        lines.append(f"The {'file' if doc.get('file') else 'bucket'} has more versions than are listed here at once (a million), so the real "
                     "numbers are higher." + ("" if doc.get("file") else " Name a folder."))
    if doc.get("delete_marker_count"):
        lines.append(f"Also {plural(doc['delete_marker_count'], 'delete marker')}. A delete marker only says that a file was deleted then, and "
                     "costs next to nothing; a rule for earlier versions removes old markers too.")
    if doc["count"]:
        lines.append("By how long ago they were replaced or deleted, oldest first:")
        lines += [f"  {words:<18} {_what(a)}" for (_, _, words), a in zip(AGES, doc["by_age"]) if a["count"]]
        lines.append(f"The oldest {len(doc['old_versions'])}:" if doc["more"] else "Each one, oldest first:")
        for r in doc["old_versions"]:
            when = (f"replaced or deleted {DATES.with_age(r['replaced_at'], r['days'])}" if r["replaced_at"] else
                    f"{DATES.NO_DATE} for when it was replaced or deleted")
            lines.append(f"  {FILES._visible(r['key']):<40}  {FILES.size_words(r['bytes'])}, {FILES.class_words(r['storage_class'])}, "
                         f"{cost_words(r['monthly_cost'])}, {when}, "
                         f"version {r['version_id']}")
        if doc["more"] and limit < FILES.PAGE_MAX:
            lines.append(f"  To list more, raise --limit (up to {FILES.PAGE_MAX}); the numbers above count them all.")
    return "\n".join([*lines, *_trim_lines(doc)])


__all__ = ["DEFAULT_LIMIT", "look", "text", "trim_rule"]
