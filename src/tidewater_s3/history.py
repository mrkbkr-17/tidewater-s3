"""The plug-in's own daily history: size, object count and estimated cost per bucket per day.

Kept in the state folder (history.json) so the Overview can show 90 days and the History card 13 months without
a long CloudWatch query, and so a bucket's past stays after the bucket is deleted. Filled from each storage reading
(stats.collect's "daily"); the first reading after an install reaches back BACKFILL_DAYS (CloudWatch keeps S3's
daily numbers 455 days), once. Days are kept from the first of the month KEEP_MONTHS months before the newest
day's month; older days are folded into one row per bucket and month (its end values and what the month cost)
before they go, so "All" on the History card reaches back to the first reading. Nothing here talks to AWS.
"""

from __future__ import annotations

import json
import os
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any

from . import kept_reads as READS
from .depth import loads as read_json
from .keep import write_whole

HISTORY_FILE = "history.json"
DAMAGED_FILE = "history.damaged.json"       # a history that could not be read, kept when a new one is begun
KEEP_MONTHS = 13          # whole months of days kept besides the newest day's month (the same month last year)
BACKFILL_DAYS = 430       # reaches the first of the month 13 months back on any day; under CloudWatch's 455


def _reading(row: list[Any]) -> list[Any]:
    """Keep sound fields even if another number is damaged."""
    for i, v in enumerate(row):
        if v is None or (type(v) in (int, float) and 0 <= v < 1e210 and (i != 1 or v == int(v))):
            continue
        if type(v) not in (int, float, bool, str, list, dict):
            raise TypeError("Invalid storage reading")
        row = row.copy()
        row[i] = None
    return row


class History:
    """The history file of one state folder: read it, and add a reading's days to it."""
    def __init__(self, folder: str | os.PathLike[str]) -> None:
        self.path = Path(folder) / HISTORY_FILE

    def _whole(self) -> dict[str, Any] | None:
        """The file as it is; None when it is missing, cannot be read or is not a history."""
        try:
            doc = read_json(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):     # read() and _set_aside() say what follows from it
            return None
        return doc if isinstance(doc, dict) and isinstance(doc.get("buckets"), dict) else None

    def _set_aside(self) -> Path | None:
        """Before the history is written anew: a file that is there but cannot be read as one is kept beside it
        (DAMAGED_FILE, the last one only), so months of readings are never written over without a trace. The path
        when one was kept."""
        if self._whole() is not None:
            return None
        aside = self.path.with_name(DAMAGED_FILE)
        try:
            if not self.path.is_file() or not self.path.stat().st_size:
                return None
            os.replace(self.path, aside)
        except OSError:     # it cannot be moved either: the new readings count for more than the file nobody can read
            return None
        return aside

    def read(self) -> dict[str, Any]:
        """The kept history; a missing or damaged file reads as empty, and a damaged bucket entry or day is left
        out (the good ones stay)."""
        doc = self._whole()
        if doc is None:
            return {"buckets": {}}
        buckets: dict[str, Any] = {}
        for name, entry in doc["buckets"].items():
            if not (isinstance(entry, dict) and isinstance(entry.get("days"), dict)):
                continue
            days = {d: _reading(row) for d, row in entry["days"].items() if _is_day(d) and isinstance(row, list) and len(row) == 3}
            months = entry.get("months") if isinstance(entry.get("months"), dict) else {}
            months = {m: row for m, row in months.items() if _is_month_row(m, row)}
            buckets[name] = {**entry, "days": days, "months": months}
        return {**doc, "buckets": buckets}

    def needs_backfill(self) -> bool:
        """True until one reading has reached back BACKFILL_DAYS (a young account's shorter past counts: CloudWatch
        has nothing older to give), unless the kept days already reach back to the first kept day (keep_from)."""
        doc = self.read()
        done = doc.get("backfill_days")
        if isinstance(done, int) and not isinstance(done, bool) and done >= BACKFILL_DAYS:
            return False
        days = [d for b in doc["buckets"].values() for d in b["days"]]
        return not days or min(days) > keep_from(max(days))     # kept days that reach the cut need nothing older

    def merge(self, daily: dict[str, dict[str, list[Any]]], regions: dict[str, str] | None = None,
              today: str | None = None, backfill_days: int | None = None) -> dict[str, Any]:
        """Add {bucket: {day: [GB, objects, dollars]}}; a day already kept is replaced by the newer reading.
        backfill_days: this reading reached back that far (needs_backfill is then answered).

        Read, changed and written back under the state folder's lock (state.py), so the hourly reading and an
        Overview opened at the same time, in this process or another, never lose each other's days."""
        from .state import State
        with State(self.path.parent).locked():
            return self._merge(daily, regions, today, backfill_days)

    def _merge(self, daily: dict[str, dict[str, list[Any]]], regions: dict[str, str] | None,
               today: str | None, backfill_days: int | None) -> dict[str, Any]:
        doc = self.read()
        if backfill_days:
            done = doc.get("backfill_days")
            done = done if isinstance(done, int) and not isinstance(done, bool) else 0
            doc["backfill_days"] = max(int(backfill_days), done)
        for name, days in (daily or {}).items():
            entry = doc["buckets"].setdefault(name, {"days": {}, "months": {}})
            if regions and regions.get(name):
                entry["region"] = regions[name]
            for d, row in days.items():
                if isinstance(row, list) and len(row) == 3:
                    entry["days"][d] = _reading(row)
        cut = keep_from(today or max((d for b in doc["buckets"].values() for d in b["days"]), default=""))
        if cut:
            for entry in doc["buckets"].values():
                old = {d: v for d, v in entry["days"].items() if d < cut}
                if old:
                    for m, row in fold(old).items():
                        kept = entry["months"].get(m)
                        if kept is None or row[4] >= kept[4]:     # the fuller month wins (a later backfill of fewer days loses)
                            entry["months"][m] = row
                entry["days"] = {d: v for d, v in sorted(entry["days"].items()) if d >= cut}
                entry["months"] = dict(sorted(entry["months"].items()))
        if READS.closed(HISTORY_FILE):      # a reading that ends after Disconnect from AWS
            return doc
        if aside := self._set_aside():
            doc["started_anew"] = {"kept": aside.name}      # for whoever reads the file: where the old one went
        write_whole(self.path, json.dumps(doc, separators=(",", ":")))     # merge() made the folder for its lock
        return doc

    def span(self) -> int:
        """How many days back the history reaches (0: none yet)."""
        days = sorted({d for b in self.read()["buckets"].values() for d in b["days"]})
        return (_parse(days[-1]) - _parse(days[0])).days + 1 if days else 0


def with_empty(doc: dict[str, Any], names: set[str], empty: set[str], day: str) -> dict[str, Any]:
    """The history with a zero for each bucket in empty (S3 sends CloudWatch nothing for a bucket that never held
    anything), for showing only: never written to the file. names: the account's buckets; day: the day they were seen
    empty. The zeros go on the newest day read, and on the day before when others have that one (overview.counts may
    show it), so they never move the day the sizes are of. With nothing else read they go on day itself."""
    if not empty:
        return doc
    others = {d for n in names - empty for d, row in doc["buckets"].get(n, {}).get("days", {}).items() if row[0] is not None}
    last = last_day(doc) or ""
    days = [last, *({_shift(last, -1)} & others)] if others else [max(last, day)]
    buckets = dict(doc["buckets"])
    for n in empty:
        entry = buckets.get(n) or {"months": {}}
        kept = entry.get("days", {})
        zeros = {d: [0.0, 0, 0.0] for d in days if kept.get(d, [None])[0] is None}
        buckets[n] = {**entry, "days": dict(sorted({**kept, **zeros}.items()))}
    return {**doc, "buckets": buckets}


def keep_from(last: str) -> str:
    """The first kept day: the first of the month KEEP_MONTHS months before last's month ("" when last is "")."""
    if not last:
        return ""
    d = _parse(last)
    n = d.year * 12 + d.month - 1 - KEEP_MONTHS
    return date(n // 12, n % 12 + 1, 1).isoformat()


_NUMBER = (int, float)     # a number as JSON gives it (True is not one: its class is bool)


@lru_cache(maxsize=4096)
def month_days(month: str) -> int:
    """How many days the month YYYY-MM has (kept: folding 2,000 buckets' days asks for it about 900,000 times)."""
    y, m = int(month[:4]), int(month[5:7])
    return ((date(y + m // 12, m % 12 + 1, 1)) - date(y, m, 1)).days


def fold(days: dict[str, list[Any]]) -> dict[str, list[Any]]:
    """One bucket's days -> {YYYY-MM: [end GB, end objects, dollars, end day, days read]}: the values on its last day
    read in the month, and what the month cost (each day's dollars-a-month rate over the month's days; a day not
    read adds nothing). End objects is None when S3 gave no count that day."""
    out: dict[str, list[Any]] = {}
    m, row, n = "", None, 1
    for d in sorted(days):
        gb, objs, dollars = days[d]
        if d[:7] != m:            # days come in order: a new month starts a new row (2,000 buckets: 900,000 days)
            m = d[:7]
            row = out.setdefault(m, [None, None, 0.0, d, 0])
            n = month_days(m)
        row[0] = gb if gb.__class__ in _NUMBER else None
        row[1] = objs if objs.__class__ in _NUMBER else None
        row[3] = d
        if dollars is None and row[0] is not None:
            row[2] = None
        elif row[2] is not None and dollars.__class__ in _NUMBER:
            row[2] += dollars / n
        row[4] += 1
    for row in out.values():
        if row[2] is not None:
            row[2] = round(row[2], 4)
    return out


def _is_month_row(month: Any, row: Any) -> bool:
    if not (isinstance(month, str) and len(month) == 7 and isinstance(row, list) and len(row) == 5):
        return False
    try:
        _parse(month + "-01")
    except ValueError:
        return False
    return (isinstance(row[3], str) and row[3][:7] == month and _is_day(row[3])
            and all(v is None or (type(v) in (int, float) and 0 <= v < 1e210) for v in row[:3])
            and isinstance(row[4], int) and not isinstance(row[4], bool) and row[4] > 0)


@lru_cache(maxsize=8192)     # a few hundred days, asked about once per bucket and day when the file is read
def _is_day(day: Any) -> bool:
    try:
        _parse(day)
    except (TypeError, ValueError):
        return False
    return True


@lru_cache(maxsize=8192)
def _parse(day: str) -> date:
    return date.fromisoformat(day)


def _shift(day: str, n: int) -> str:
    return (_parse(day) + timedelta(days=n)).isoformat() if day else ""


def day_list(last: str, n: int) -> list[str]:
    """The n days ending with last (oldest first)."""
    end = _parse(last)
    return [(end - timedelta(days=n - 1 - i)).isoformat() for i in range(n)]


def totals(doc: dict[str, Any], days: list[str], only: set[str] | None = None, field: int = 0) -> list[float | None]:
    """Per day, the sum of one field (0 GB, 1 objects, 2 dollars) over the buckets (None: no bucket measured).
    Bucket by bucket, adding in the same order as before (one pass over the buckets, not one a day)."""
    sums: list[float] = [0] * len(days)
    incomplete = set()
    seen = [False] * len(days)
    for name, b in doc["buckets"].items():
        if only is not None and name not in only:
            continue
        kept = b["days"]
        for i, d in enumerate(days):
            row = kept.get(d)
            if row is not None and row[field] is None and row[0] is not None:
                incomplete.add(i)
            if row is not None and row[field] is not None:
                sums[i] += row[field]
                seen[i] = True
    return [(round(s, 3) or s) if seen[i] and i not in incomplete else None for i, s in enumerate(sums)]


def bucket_value(doc: dict[str, Any], name: str, day: str, field: int = 0) -> float | None:
    """One field (0 GB, 1 objects, 2 dollars) of a bucket on a day; None when it was not measured."""
    row = doc["buckets"].get(name, {}).get("days", {}).get(day)
    return None if row is None else row[field]


def first_day(doc: dict[str, Any], name: str) -> str | None:
    """The oldest day kept for a bucket; None when there is none."""
    days = doc["buckets"].get(name, {}).get("days", {})
    return min(days) if days else None


def last_day(doc: dict[str, Any]) -> str | None:
    """The newest day kept for any bucket; None when nothing is kept."""
    days = [d for b in doc["buckets"].values() for d in b["days"]]
    return max(days) if days else None
