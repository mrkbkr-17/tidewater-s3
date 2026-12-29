"""The History card: monthly end values from the daily history (history.py), 13 months and more.

One function, card(), gives what the card draws for a metric (Data, Cost, Objects; Requests are not kept by month
yet): one row per calendar month, oldest first, with the month's end value and the same month a year before
beside it, and four stats over the last 12 months. The range switch (90d, 1y, All) picks how many months are
drawn; All reaches back to the first reading (the store folds days older than 13 months into months).

- Data and Objects: the total on the month's last day read. A bucket counts when its own last day read in the
  month is at most LATE_DAYS before the month's last day read (a bucket deleted or taken out mid-month drops
  out; one read a day late still counts).
- Cost: what the month cost, at list prices, storage only: each day's dollars-a-month rate over the month's days,
  summed over the buckets. The current month (and a first month begun part-way) is marked partial.

A month nothing was read in has value None (never a zero). Nothing here talks to AWS.
"""

from __future__ import annotations

import statistics
from datetime import timedelta
from typing import Any

from . import history as H
from .overview import TB, money, signed, size_text

METRICS = {"data": ("Data", 0), "cost": ("Cost", 2), "objects": ("Objects", 1), "requests": ("Requests", None)}
RANGES = {"90d": 3, "1y": 12, "all": None}
LATE_DAYS = 2
STAT_MONTHS = 12
MONTH_NAMES = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


# ------------------------------------------------------------------ months

def _label(month: str) -> str:
    return f"{MONTH_NAMES[int(month[5:7]) - 1]} {month[:4]}"


def _short(month: str) -> str:
    return MONTH_NAMES[int(month[5:7]) - 1]


def _add(month: str, n: int) -> str:
    k = int(month[:4]) * 12 + int(month[5:7]) - 1 + n
    return f"{k // 12:04d}-{k % 12 + 1:02d}"


def _last_of(month: str) -> str:
    return f"{month}-{H.month_days(month):02d}"


def bucket_months(entry: dict[str, Any]) -> dict[str, list[Any]]:
    """One bucket's months: the folded ones, then its kept days folded the same way (days win for a month in both)."""
    return {**entry.get("months", {}), **H.fold(entry.get("days", {}))}


def folded(doc: dict[str, Any]) -> dict[str, dict[str, list[Any]]]:
    """{bucket: its months} (bucket_months for each): the slow part of rows(), done once and handed to rows() and
    card() when one page asks for several metrics and ranges (the Overview's History card asks for 12)."""
    return {name: bucket_months(entry) for name, entry in doc.get("buckets", {}).items()}


def rows(doc: dict[str, Any], metric: str = "data", per: dict[str, dict[str, list[Any]]] | None = None) -> list[dict[str, Any]]:
    """[{month, label, short, end, value, last_year, partial, buckets}] from the first month read to the newest,
    oldest first. value is GB, objects or dollars; None for a month with nothing read. per: folded(doc), when
    already worked out."""
    field = METRICS[metric][1]
    if field is None:
        return []
    per = folded(doc) if per is None else per
    found = sorted({m for months in per.values() for m in months})
    if not found:
        return []
    first_day = _first_read(doc, found[0])
    out: list[dict[str, Any]] = []
    month = found[0]
    while month <= found[-1]:
        here = {name: months[month] for name, months in per.items() if month in months}
        end = max((r[3] for r in here.values()), default=None)
        value, n = None, 0
        if end is not None:
            if field == 2 and all(r[2] is not None for r in here.values()):
                value, n = round(sum(r[2] for r in here.values()), 2), len(here)
            elif field != 2:
                late = (H._parse(end) - timedelta(days=LATE_DAYS)).isoformat()
                vals = [r[field] for r in here.values() if r[3] >= late]
                n = sum(v is not None for v in vals)
                if n and n == len(vals):
                    total = sum(vals)
                    value = (round(total, 3) or total) if field == 0 else int(total)
        partial = end is not None and (end < _last_of(month) or (field == 2 and month == found[0] and first_day > month + "-01"))
        out.append({"month": month, "label": _label(month), "short": _short(month), "end": end, "value": value,
                    "partial": partial, "buckets": n})
        month = _add(month, 1)
    by_month = {r["month"]: r["value"] for r in out}
    for r in out:
        r["last_year"] = by_month.get(_add(r["month"], -12))
    return out


def _first_read(doc: dict[str, Any], month: str) -> str:
    """The first day read in the first month (folded months keep only their end; their first day is the 1st unless
    a kept day is earlier)."""
    # month is the first month any bucket was read in, so a bucket with a day in it has its first day there.
    days = [d for e in doc.get("buckets", {}).values() if e.get("days") for d in [min(e["days"])] if d[:7] == month]
    if days:
        return min(days)
    counts = [r[4] for e in doc.get("buckets", {}).values() for m, r in e.get("months", {}).items() if m == month]
    end = max(r[3] for e in doc.get("buckets", {}).values() for m, r in e.get("months", {}).items() if m == month)
    return (H._parse(end) - timedelta(days=max(counts) - 1)).isoformat()


# ------------------------------------------------------------------ words

def short_count(n: float) -> str:
    """6.2M, 340K, 9,870."""
    a = abs(n)
    if round(a) >= 999_950:
        return f"{n / 1_000_000:,.1f}".rstrip("0").rstrip(".") + "M"
    if round(a) >= 10_000:
        return f"{n / 1000:,.0f}K"
    return f"{round(n):,}"


def _plus(text: str, negative: bool) -> str:
    return ("−" if negative else "+") + text


def _value_text(metric: str, v: float) -> str:
    if metric == "data":
        return size_text(v)
    if metric == "cost":
        return money(v)
    return short_count(v)


def _change_text(metric: str, d: float) -> str:
    return _plus(_value_text(metric, abs(d)), d < 0)


def _object_size(gb: float, objects: int) -> str:
    b = gb * 1024 ** 3 / objects
    for unit, k in (("GB", 1024 ** 3), ("MB", 1024 ** 2), ("KB", 1024)):
        if b >= k:
            return (f"{b / k:.1f}".rstrip("0").rstrip(".") if b / k < 10 else f"{b / k:,.0f}") + f" {unit}"
    return f"{b:.0f} bytes"


# ------------------------------------------------------------------ stats

def _changes(found: list[dict[str, Any]]) -> list[tuple[dict[str, Any], float, float]]:
    """(row, change, change %) for each month whose value and the month before's are known (% None from zero)."""
    out = []
    for a, b in zip(found, found[1:]):
        if a["value"] is not None and b["value"] is not None:
            out.append((b, b["value"] - a["value"], 100 * (b["value"] - a["value"]) / a["value"] if a["value"] else None))
    return out


def stats(metric: str, found: list[dict[str, Any]], data: list[dict[str, Any]] | None = None) -> list[dict[str, str]]:
    """Up to four {value, label} over the last STAT_MONTHS months (none for what is not known yet)."""
    if not found or all(r["value"] is None for r in found):
        return []
    last = next(r for r in reversed(found) if r["value"] is not None)
    window = [r for r in found if r["month"] > _add(last["month"], -STAT_MONTHS - 1)]   # 13 months: 12 changes
    whole = [r for r in window if not r["partial"]]
    out: list[dict[str, str]] = []
    if metric == "data":
        then = next((r for r in window if r["value"] is not None), None)
        if then is not None and then is not last:
            grown = last["value"] - then["value"]
            what = "in 12 months" if then["month"] == _add(last["month"], -12) else f"since {then['label']}"
            ratio = (f" ({last['value'] / then['value']:.1f}×)" if then["value"] and last["value"] / then["value"] >= 2
                     else f" ({signed(100 * grown / then['value'])})" if then["value"] else "")
            out.append({"value": _change_text("data", grown), "label": f"{'grown' if grown >= 0 else 'shrunk'} {what}{ratio}"})
        ch = _changes(window)
        pcts = [p for _, _, p in ch if p is not None]
        if pcts:
            out.append({"value": signed(statistics.median(pcts)), "label": "typical month"})
        if ch:
            top = max(ch, key=lambda c: c[1])
            if top[1] > 0:
                out.append({"value": top[0]["short"], "label": f"biggest month · {_change_text('data', top[1])}"})
            pace = statistics.median([c for _, c, _ in ch])
            if pace > 0:
                target = (int(last["value"] // TB) + 1) * TB
                months = (target - last["value"]) / pace
                if months <= 120:
                    when = H._parse(last["end"]) + timedelta(days=round(months * 30.44))
                    out.append({"value": f"{MONTH_NAMES[when.month - 1]} {when.year}",
                                "label": f"reaches {target // TB} TB at this pace"})
    elif metric == "cost":
        year = [r for r in window if r["month"] > _add(last["month"], -STAT_MONTHS) and r["value"] is not None]
        first = year[0]
        what = "in 12 months" if first["month"] == _add(last["month"], -11) else f"since {first['label']}"
        out.append({"value": money(sum(r["value"] for r in year)), "label": f"spent {what}"
                    + (" (this month so far)" if last["partial"] else "")})
        done = [r["value"] for r in whole if r["value"] is not None]
        if done:
            out.append({"value": money(statistics.median(done)), "label": "typical month"})
        months_whole = {r["month"] for r in whole}
        ch = [c for c in _changes(whole) if _add(c[0]["month"], -1) in months_whole]   # month after month only
        if ch:
            top = max(ch, key=lambda c: c[1])
            if top[1] > 0:
                out.append({"value": top[0]["short"], "label": f"biggest jump · {_change_text('cost', top[1])}"})
        full = [r for r in whole if r["value"] is not None and r["last_year"] is not None]
        if full:
            r = full[-1]
            out.append({"value": _change_text("cost", r["value"] - r["last_year"]),
                        "label": f"{r['short']} on {r['short']} {int(r['month'][:4]) - 1}"})
    elif metric == "objects":
        out.append({"value": short_count(last["value"]), "label": "objects now"})
        ch = _changes(window)
        if ch:
            out.append({"value": _change_text("objects", statistics.median([c for _, c, _ in ch])), "label": "typical month"})
            top = max(ch, key=lambda c: c[1])
            if top[1] > 0:
                out.append({"value": top[0]["short"], "label": f"most new objects · {_change_text('objects', top[1])}"})
        gb = next((r["value"] for r in (data or []) if r["month"] == last["month"]), None)
        if gb is not None and last["value"]:
            out.append({"value": _object_size(gb, last["value"]), "label": "typical object size"})
    return out


# ------------------------------------------------------------------ the card

def card(doc: dict[str, Any], metric: str = "data", span: str = "1y",
         per: dict[str, dict[str, list[Any]]] | None = None,
         kept: dict[str, list[dict[str, Any]]] | None = None) -> dict[str, Any]:
    """What the History card draws: {metric, label, unit, range, ranges, metrics, months, stats, since, line, kept}.
    months: the rows of the range, oldest first; unit: TB or GB for data (by the largest month), $ or objects.
    kept: a dict one page hands to every card it asks for, so each metric's rows are worked out once, not once a
    range (5,000 buckets: a third of a second)."""
    def months_of(m: str) -> list[dict[str, Any]]:
        if kept is None:
            return rows(doc, m, per)
        if m not in kept:
            kept[m] = rows(doc, m, per)
        return [dict(r) for r in kept[m]]      # each card words its own rows
    if metric not in METRICS:
        raise ValueError(f"metric is one of {', '.join(METRICS)}")
    if span not in RANGES:
        raise ValueError(f"range is one of {', '.join(RANGES)}")
    label = METRICS[metric][0]
    base = {"metric": metric, "label": label, "range": span, "ranges": list(RANGES), "metrics": list(METRICS)}
    if METRICS[metric][1] is None:
        return {**base, "unit": None, "months": [], "stats": [], "since": None, "kept": False,
                "line": "Request numbers are not kept by month yet."}
    found = months_of(metric)
    if not found:
        return {**base, "unit": None, "months": [], "stats": [], "since": None, "kept": True,
                "line": "Nothing measured yet: each month shows here from the first reading."}
    n = RANGES[span]
    shown = found[-n:] if n else found
    top = max((r["value"] for r in shown if r["value"] is not None), default=0) or 0
    unit = ("TB" if round(top) >= TB else "GB") if metric == "data" else "$" if metric == "cost" else "objects"
    for r in shown:
        r["text"] = None if r["value"] is None else _value_text(metric, r["value"])
    data = months_of("data") if metric == "objects" else None
    since = found[0]["label"]
    what = "end of each month" if metric != "cost" else "what each month cost, storage at list price"
    line = f"Since {since} · {what}" + (" · this month so far" if found[-1]["partial"] else "")
    return {**base, "unit": unit, "months": shown, "stats": stats(metric, found, data), "since": found[0]["month"],
            "kept": True, "line": line}


def text(c: dict[str, Any]) -> str:
    """tw-s3 history: the card as lines."""
    lines = [f"History · {c['label']} · {c['range']}", c["line"]]
    if c["months"]:
        lines.append("")
        for r in c["months"]:
            v = "not read" if r["text"] is None else r["text"]
            ly = "" if r["last_year"] is None else f"   (a year before: {_value_text(c['metric'], r['last_year'])})"
            lines.append(f"  {r['label']:<9} {v:>12}{' so far' if r['partial'] and r['value'] is not None else ''}{ly}")
    if c["stats"]:
        lines.append("")
        lines += [f"  {s['value']}  {s['label']}" for s in c["stats"]]
    return "\n".join(lines)
