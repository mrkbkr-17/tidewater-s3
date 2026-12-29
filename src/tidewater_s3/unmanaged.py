"""The buckets the check skips because this tool does not manage them: what is kept of each, and the search in them.

The check (check.py) keeps a row for each: its name, region, the day S3 gives it, and one reason why it can or cannot be chosen.
Never its tags; of those only another tool's ManagedBy value. It costs no call: the check has read all of it already.
The page that lets somebody choose a bucket asks GET /v1/unmanaged for one part of a search at a time, never for the whole
list, as an account can have thousands. Nothing here talks to AWS.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from .grants import PREFIX
from .recipe import TAG_MANAGED_BY

PATH = "/v1/unmanaged"
FIRST, MORE = 5, 50     # rows in the first answer, and in each one after it

NONE = "none"                   # nothing in the way: it can be chosen
OTHER_TOOL = "other-tool"       # its ManagedBy tag names another tool (managed_by has the value)
REFUSED = "refused"             # AWS does not let this role read its tags
REGION_OFF = "region-off"       # its region is turned off for the account
OLD_ACCESS = "old-access"       # access tags of this tool are left on it
REASONS = (NONE, OTHER_TOOL, REFUSED, REGION_OFF, OLD_ACCESS)


def day(value: Any) -> str | None:
    """The day of S3's CreationDate, YYYY-MM-DD in UTC; None when S3 gave none."""
    if not isinstance(value, datetime):
        return None
    return (value.astimezone(timezone.utc) if value.tzinfo else value).date().isoformat()


def row(name: str, region: str, created: str | None, reason: str, managed_by: str = "") -> dict[str, Any]:
    """One bucket S3 does not manage, as the last check keeps it and the pages read it. reason: one of REASONS; managed_by: the
    other tool's mark, when there is one."""
    return {"bucket": name, "region": region, "created": created, "reason": reason,
            **({"managed_by": managed_by} if managed_by else {})}


def by_tags(name: str, region: str, created: str | None, tags: dict[str, str]) -> dict[str, Any]:
    """The row of a bucket whose tags were read, with the reasons in the order adopting asks them (change.plan_adopt)."""
    if any(k.startswith(PREFIX) for k in tags):
        return row(name, region, created, OLD_ACCESS)
    if tags.get(TAG_MANAGED_BY):
        return row(name, region, created, OTHER_TOOL, tags[TAG_MANAGED_BY])
    return row(name, region, created, NONE)


def sound(rows: Any) -> list[dict[str, Any]] | None:
    """A kept list the pages can read: rows with a name and a known reason. None when the report has no list (it is from
    before the list was kept), which is not the same as an empty one."""
    if not isinstance(rows, list):
        return None
    return [r for r in rows if isinstance(r, dict) and isinstance(r.get("bucket"), str) and r.get("reason") in REASONS]


def log_buckets(rows: list[dict[str, Any]], setup: tuple[str, ...]) -> set[str]:
    """Tidewater's own log buckets, which setup made and marked (mark.setup_marks): nobody chooses them, so no page lists them."""
    return {r["bucket"] for r in rows if r["reason"] == OTHER_TOOL and r.get("managed_by") in setup}


def kept_row(last: dict[str, Any] | None, name: str) -> dict[str, Any]:
    """The kept row of one bucket; one with nothing known when the last check has none."""
    kept = sound(((last or {}).get("result") or {}).get("unmanaged")) or []
    return next((_shown(r) for r in kept if r["bucket"] == name), row(name, "", None, NONE))


def _shown(r: dict[str, Any]) -> dict[str, Any]:
    def text(key: str) -> str | None:
        return r[key] if isinstance(r.get(key), str) and r[key] else None
    return row(r["bucket"], text("region") or "", text("created"), r["reason"], text("managed_by") or "")


def search(last: dict[str, Any] | None, words: str = "", after: str = "", setup: tuple[str, ...] = ()) -> dict[str, Any]:
    """One part of the kept list: the buckets with these words in their name or region, by name. after: the last name of
    the part before. setup: the marks of Tidewater's own log buckets, which are left out. state: ok; never (no check has run yet); old (the kept report has no such list: a new check makes it)."""
    result = (last or {}).get("result")
    at = (last or {}).get("at")
    out: dict[str, Any] = {"state": "never", "read_at": None, "managed": 0, "unmanaged": 0, "not_read": 0, "found": 0,
                           "rows": [], "more": 0, "next": None}
    if not isinstance(result, dict):
        return out
    managed = {b["bucket"] for b in result.get("buckets") or []}
    out.update(read_at=at if isinstance(at, str) else None, managed=len(managed))
    kept = sound(result.get("unmanaged"))
    if kept is None:
        return {**out, "state": "old"}
    # A bucket the pages list as managed is never offered: one the check could not read this time is in both lists.
    logs = log_buckets(kept, setup)
    rows = {r["bucket"]: r for r in kept if r["bucket"] not in managed and r["bucket"] not in logs}
    unread = {e.get("bucket") for e in result.get("errors") or []} - managed - set(rows)
    asked = words.strip().casefold()
    found = sorted(n for n, r in rows.items() if asked in n.casefold() or asked in str(r.get("region") or "").casefold())
    left = [n for n in found if n > after] if after else found
    part = left[:MORE if after else FIRST]
    more = len(left) - len(part)
    return {**out, "state": "ok", "unmanaged": len(rows), "not_read": len(unread), "found": len(found),
            "rows": [_shown(rows[n]) for n in part], "more": more, "next": part[-1] if more else None}
