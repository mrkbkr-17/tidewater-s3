"""Which buckets grew, by how much and why: what is kept each night for it, and the sums. Nothing here talks to AWS.

The daily history (history.py) has each bucket's size, price and file count for each day. Two more things are kept in growth.json,
both from what the tool reads already, for KEEP_DAYS days:

- parts, from S3's free daily report: what old versions and unfinished uploads hold and cost, and how many files are in use, when
  the report says so. 0 stands for a bucket with none of it.
- classes, from S3's daily numbers: the size in each storage class, only for buckets that use another class than Standard.

A bucket's growth is the change between two days, split in parts that add up to it: old versions, unfinished uploads, files that went
to a dearer storage class (dollars only, the size stays), and the rest, which is files in use. What is not kept for one of the two days
is not known, never 0.
"""

from __future__ import annotations

from typing import Any

from . import history as HISTORY
from . import prices as PRICES

FILE = "growth.json"
KEEP_DAYS = 100
GB = 1024 ** 3
WINDOWS = (30, 90)
NEAR = 3                    # a report missing on a day: the nearest one within this many days stands for it
LEAST_GB = 0.01             # a change below this is no growth
LEAST_DOLLARS = 0.005
STANDARD = "StandardStorage"
FILES, OLD, UPLOADS, CLASS, UNKNOWN = "files", "old", "uploads", "class", "unknown"
NEW, BIGGER = "new", "bigger"
PARTS = (FILES, OLD, UPLOADS, CLASS)
KINDS = (NEW, BIGGER, FILES, OLD, UPLOADS, CLASS, UNKNOWN)


# ------------------------------------------------------------ what is kept each night

def read(state: Any) -> dict[str, Any]:
    """{parts: {bucket: {day: 0 or [old GB, old $, uploads GB, uploads $, files in use]}}, classes: {bucket: {day: {type: GB}}},
    classes_from, classes_to}; a missing or damaged file reads as nothing kept."""
    doc = state._read(FILE)
    doc = doc if isinstance(doc, dict) else {}
    out: dict[str, Any] = {k: {n: v for n, v in doc[k].items() if isinstance(v, dict)} if isinstance(doc.get(k), dict) else {}
                           for k in ("parts", "classes")}
    if all(isinstance(doc.get(k), str) and HISTORY._is_day(doc[k]) for k in ("classes_from", "classes_to")):
        out.update(classes_from=doc["classes_from"], classes_to=doc["classes_to"])
    else:
        out["classes"] = {}
    return out


def _trimmed(kept: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    newest = max((d for days in kept.values() for d in days if HISTORY._is_day(d)), default="")
    first = HISTORY._shift(newest, -KEEP_DAYS)
    out = {n: {d: v for d, v in sorted(days.items()) if d >= first} for n, days in kept.items()}
    return {n: days for n, days in out.items() if days}


def _save(state: Any, doc: dict[str, Any]) -> None:
    state._write(FILE, {**doc, "parts": _trimmed(doc["parts"]), "classes": _trimmed(doc["classes"])}, compact=True)


def parts_row(kinds: dict[str, Any], files: int | None) -> Any:
    """One night's row of a bucket, from the report's {old_versions: {bytes, dollars}, unfinished_uploads: ...}."""
    row: list[Any] = []
    for what in ("old_versions", "unfinished_uploads"):
        found = kinds.get(what) or {}
        dollars = found.get("dollars", 0.0)
        row += [round(found.get("bytes", 0.0) / GB, 4), None if dollars is None else round(dollars, 5)]
    return [*row, files] if any(row) or files is not None else 0


def keep_report(state: Any, report: dict[str, Any] | None, files: dict[str, int]) -> None:
    """Add the newest daily report's sizes. A report read in part is left out: what it lacks would look like nothing there."""
    day = (report or {}).get("day")
    if not report or report.get("cut") or not HISTORY._is_day(day) or not isinstance(report.get("buckets"), list):
        return
    with state.locked():
        doc = read(state)
        rows = {n: parts_row((report.get("per_bucket") or {}).get(n) or {}, files.get(n)) for n in report["buckets"]}
        if all(day in doc["parts"].get(n, {}) and doc["parts"][n][day] == row for n, row in rows.items()):
            return
        for n, row in rows.items():
            doc["parts"].setdefault(n, {})[day] = row
        _save(state, doc)


def keep_classes(state: Any, classes: dict[str, dict[str, dict[str, float]]], daily: dict[str, dict[str, list[Any]]]) -> None:
    """Add a storage reading's sizes by class (stats.collect). daily: the same reading's sizes; a bucket in it and not in classes has
    Standard only, which is written down only for a bucket that had another class before."""
    days = sorted({d for x in daily.values() for d in x})[-KEEP_DAYS:]
    if not days:
        return
    with state.locked():
        doc = read(state)
        if not doc.get("classes_to") or HISTORY._shift(doc["classes_to"], 1) < days[0]:
            doc.update(classes={}, classes_from=days[0])      # nights are missing in between: nothing is known across them
        doc.update(classes_from=min(doc["classes_from"], days[0]), classes_to=max(doc.get("classes_to") or "", days[-1]))
        wanted = set(days)
        for name, sizes in daily.items():
            found = classes.get(name)
            if found is None and name not in doc["classes"]:
                continue
            mine = doc["classes"].setdefault(name, {})
            for d, row in sizes.items():
                if d in wanted and row[0] is not None:
                    mine[d] = (found or {}).get(d) or {STANDARD: row[0]}
        _save(state, doc)


# ------------------------------------------------------------ one bucket's growth

def _number(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _near(kept: dict[str, Any], day: str) -> tuple[str, list[Any]] | None:
    """(night, its row) for this day, or for the nearest one, the earlier first."""
    for n in (0, *(s * i for i in range(1, NEAR + 1) for s in (-1, 1))):
        at = HISTORY._shift(day, n) if n else day
        row = kept.get(at)
        if row == 0 and not isinstance(row, bool):
            return at, [0.0, 0.0, 0.0, 0.0, None]
        if isinstance(row, list) and len(row) == 5 and all(v is None or _number(v) for v in row) and None not in (row[0], row[2]):
            return at, row
    return None


def _less(a: Any, b: Any) -> float | None:
    return a - b if _number(a) and _number(b) else None


def _moved(kept: dict[str, Any], name: str, then: str, now: str, region: str, prices: Any) -> tuple[float, float] | None:
    """(GB, dollars a month) that went from a cheaper storage class to Standard between two days; None when that is not known."""
    if not kept.get("classes_from") or kept["classes_from"] > then or kept["classes_to"] < now:
        return None
    days = kept["classes"].get(name)
    if days is None:
        return 0.0, 0.0         # Standard all the time
    a, b = days.get(then), days.get(now)
    dear = PRICES.rate(region, STANDARD, prices)
    if not isinstance(a, dict) or not isinstance(b, dict) or dear is None:
        return None
    fell = {}
    for t, gb in a.items():
        cheap = PRICES.rate(region, t, prices)
        if cheap is not None and cheap < dear and gb > b.get(t, 0.0):
            fell[t] = (gb - b.get(t, 0.0), dear - cheap)
    whole = sum(gb for gb, _ in fell.values())
    gb = min(max(0.0, b.get(STANDARD, 0.0) - a.get(STANDARD, 0.0)), whole)
    if gb < LEAST_GB:
        return 0.0, 0.0
    return gb, sum(x * more for x, more in fell.values()) * gb / whole


def measure(kept: dict[str, Any], entry: dict[str, Any] | None, name: str, region: str, window: int, prices: Any = None) -> dict[str, Any] | None:
    """The change of one bucket over the last window days; None before two days are measured. entry: its part of the daily history.
    {then, now, gb, percent, dollars, parts: {files|old|uploads|class: {gb, dollars}} or None, kind, files}"""
    days = (entry or {}).get("days") or {}
    known = [d for d, row in days.items() if row[0] is not None]
    if not known:
        return None
    now = max(known)
    then = HISTORY._shift(now, -window)
    if then not in days or days[then][0] is None:
        then = min(d for d in known if d >= then)
    if then == now:
        return None
    a, b = days[then], days[now]
    gb, dollars = b[0] - a[0], _less(b[2], a[2])
    out = {"then": then, "now": now, "gb": gb, "dollars": dollars, "percent": 100 * gb / a[0] if a[0] else None,
           "parts": None, "kind": UNKNOWN, "files": None}
    nights = kept["parts"].get(name) or {}
    first, last = _near(nights, then), _near(nights, now)
    if first is None or last is None or first[0] == last[0]:
        return out
    p, q = first[1], last[1]
    moved = _moved(kept, name, then, now, region, prices)
    parts = {OLD: {"gb": q[0] - p[0], "dollars": _less(q[1], p[1])}, UPLOADS: {"gb": q[2] - p[2], "dollars": _less(q[3], p[3])},
             CLASS: {"gb": (moved or (0.0, 0.0))[0], "dollars": (moved or (0.0, 0.0))[1]}}
    spent = [parts[k]["dollars"] for k in (OLD, UPLOADS, CLASS)]
    rest = gb - parts[OLD]["gb"] - parts[UPLOADS]["gb"]
    parts[FILES] = {"gb": rest, "dollars": None if dollars is None or None in spent else dollars - sum(spent)}
    if moved is None and rest < LEAST_GB and (parts[FILES]["dollars"] or 0) >= LEAST_DOLLARS:
        return out              # it costs more at the same size, and the classes of that day are not kept
    out["parts"] = {k: parts[k] for k in PARTS}
    by = "gb" if dollars is None or any(x["dollars"] is None for x in parts.values()) else "dollars"
    top = max(PARTS, key=lambda k: 0.0 if k == CLASS and by == "gb" else parts[k][by])
    out["kind"] = top
    if top == FILES and _number(p[4]) and _number(q[4]):
        out["files"] = q[4] - p[4]
        base = a[0] - p[0] - p[2]
        # Bigger: the size grew much faster than the number of files.
        bigger = p[4] > 0 and base > 0 and (q[4] - p[4]) / p[4] < rest / base / 4
        out["kind"] = BIGGER if bigger else NEW
    return out
