"""The Buckets, Regions and Table buckets tabs in the "needs you" look:
the Overview's small cards above each list, storage by region on Regions, and what a row says: a status chip, its key
numbers and the facts worth seeing at a glance.

Every number comes from the Overview's own functions and from what the tool keeps, so the tabs and the Overview cannot disagree. An unknown size is said in words,
never shown as zero. Needs tidewater-console 0.1.0-375f446 or later for the rows."""

from __future__ import annotations

from typing import Any

from . import history as H
from . import overview_d as OVD
from . import overview_needs as NEEDS
from . import tabs_d as TABS
from .overview import Counts, Inputs, behind_text, plural, size, size_text
from .state import in_sync_words, no_match

DIFFERS = TABS.DIFFERS
REGIONS_SHOWN = 7           # regions with a piece of their own in the split; the rest are one piece
BUCKET_FACETS = ("owner", "environment", "region")
TABLE_FACETS = ("owner", "environment", "sensitivity", "region")


# ------------------------------------------------------------------ rows

def figure(label: str, value: Any) -> dict[str, str]:
    """One figure of a row: its label and value."""
    return {"label": label, "value": str(value)}


def rich(figures: list[dict[str, str]], facets: dict[str, Any] | None = None, show: tuple[str, ...] = ()) -> dict[str, Any]:
    """The console's rich row: small figures, and which of the row's facets to show (only those it has)."""
    out: dict[str, Any] = {"figures": figures}
    if shown := [k for k in show if (facets or {}).get(k)]:
        out["facets"] = shown
    return out


def region_chip(differ: int) -> str:
    """A region's chip when some of its buckets drifted."""
    return f"{plural(differ, 'bucket')} {no_match(differ)}"


# ------------------------------------------------------------------ cards

def _stat(key: str, label: str, value: Any = None, line: str | None = None, **more: Any) -> dict[str, Any]:
    card = {"kind": "stat", "key": key, "label": label, "value": value, "line": line, **more}
    return {k: v for k, v in card.items() if v is not None}


def _part(key: str, label: str, n: int, of: int, line: str, tone: str | None = None) -> dict[str, Any]:
    """"9 of 10" with its meter. tone: for the number and the meter, when the rest needs a look."""
    meter: dict[str, Any] = {"value": n, "of": of}
    if tone:
        meter["tone"] = tone
    return _stat(key, label, f"{n:,}", line, of=f"{of:,}", tone=tone, meter=meter)


def _missing(i: Inputs, c: Counts) -> dict[str, Any] | None:
    return {"line": i.stats_problem, "settings": True} if i.stats_problem and c.total_gb is None else None


def _size(i: Inputs, c: Counts, line: str | None = None) -> dict[str, Any]:
    """Total size, the Overview's number, with the week's change as an arrow."""
    if c.total_gb is None:
        if missing := _missing(i, c):
            return _stat("size", "Total size", missing=missing)
        return _stat("size", "Total size", None, "Measured once S3 reports sizes (daily)" if c.buckets else OVD.NO_BUCKETS)
    value, unit = size(c.total_gb)
    notes = [line, f"{plural(len(c.unmeasured), 'bucket')} not measured yet" if c.unmeasured else None,
             behind_text(c) if c.behind else None]
    card = _stat("size", "Total size", value, unit=unit)
    week = H.totals(i.history, H.day_list(c.last_day, 8), only=c.measured) if c.last_day else []
    if week and week[0] is not None and week[-1] is not None:
        diff = week[-1] - week[0]
        if size_text(abs(diff)) == size_text(0):
            notes.append("No change this week")
        else:
            card["change"] = {"direction": "up" if diff > 0 else "down", "label": f"{size_text(abs(diff))} this week"}
    if words := TABS.row_line(*notes):
        card["line"] = words
    return card


def buckets_board(i: Inputs, c: Counts) -> list[dict[str, Any]]:
    """Buckets, In sync, Total size and the month's cost against the budget. None of it without a bucket: the list's own
    empty words say what to do."""
    if not c.buckets:
        return []
    here = [b for b in (i.result or {}).get("buckets", []) if b.get("status") != "missing"]
    regions = {b["region"] for b in here if isinstance(b.get("region"), str) and b["region"]}
    owners = {b["owner"] for b in here if isinstance(b.get("owner"), str) and b["owner"]}
    differ = len(c.drifted)
    other = c.buckets - c.ok - differ
    words = TABS.row_line(f"{differ:,} {no_match(differ)}" if differ else "",
                          f"{plural(other, 'bucket')} gone or not read" if other else "")
    label, all_well = in_sync_words(i.result)
    return [{"panels": [
        _stat("buckets", "Buckets", f"{c.buckets:,}",
              TABS.row_line(plural(len(regions), "region") if regions else "", plural(len(owners), "owner") if owners else "") or None),
        _part("sync", label, c.ok, c.buckets, words or all_well, "attention" if words else None),
        _size(i, c),
        NEEDS._cost(i, c, OVD.month_cost(i.history, c), _missing(i, c))]}]


def regions_board(table: list[dict[str, Any]], default: str, by_region: dict[str, float], i: Inputs, c: Counts,
                  logs: bool = True) -> list[dict[str, Any]]:
    """Regions, Total size, KMS keys and Access logs; then storage by region when more than one holds data. table: the
    named regions of settings.region_table; by_region: the measured GB of each region's buckets."""
    if not table:
        return []
    n = len(table)
    keys = sum(1 for r in table if r["kms_key"])
    kept = sum(1 for r in table if r["access_log_bucket"])
    rows = [{"panels": [
        _stat("regions", "Regions", f"{n:,}", f"New buckets go to {default} unless you pick another"),
        _size(i, c),
        _part("kms", "Encryption keys", keys, n, "Every region has its own key" if keys == n else f"{plural(n - keys, 'region')} without a key"),
        *([_part("logs", "Access logs", kept, n, "Kept in every region" if kept == n else
                 f"{plural(n - kept, 'region')} without a log bucket")] if logs else [])]}]
    if split := _by_region(by_region):
        rows.append({"panels": [split]})
    return rows


def _by_region(by_region: dict[str, float]) -> dict[str, Any] | None:
    """One bar, a piece a region, the largest first."""
    held = sorted(((r, gb) for r, gb in by_region.items() if gb > 0), key=lambda x: (-x[1], x[0]))
    if len(held) < 2:
        return None
    total = sum(gb for _, gb in held)
    # One left over keeps its own name.
    cut = len(held) if len(held) <= REGIONS_SHOWN + 1 else REGIONS_SHOWN
    pieces = [(r, gb, OVD.INKS[k]) for k, (r, gb) in enumerate(held[:cut])]
    if rest := held[cut:]:
        pieces.append((plural(len(rest), "other region"), sum(gb for _, gb in rest), OVD.OTHER_INK))
    return {"kind": "split", "key": "by-region", "title": "Storage by region",
            "segments": [{"label": r, "value": round(gb, 6), "ink": ink, "display": f"{size_text(gb)} · {_share(gb, total)}"}
                         for r, gb, ink in pieces]}


def _share(gb: float, total: float) -> str:
    pct = 100 * gb / total
    return "under 1%" if pct < 1 else "over 99%" if 99 < pct < 100 else f"{pct:.0f}%"


def tables_board(doc: dict[str, Any]) -> list[dict[str, Any]]:
    """Table buckets, Made by this tool, Analytics on, Sensitivity tagged (tables.listing). Nothing without a table bucket,
    and no count while a region could not be read: it would be too low."""
    found, analytics = doc["buckets"], doc["analytics"]
    if not found or doc["errors"]:
        return []
    n, ours = len(found), sum(1 for b in found if b["managed"])
    regions = {b["region"] for b in found}
    tagged = sum(1 for b in found if b["sensitivity"])
    unread = sum(1 for words in analytics.values() if words == "not read")
    on = sum(1 for words in analytics.values() if words.startswith("on"))
    return [{"panels": [
        _stat("tables", "Table buckets", f"{n:,}", f"In {plural(len(regions), 'region')}"),
        _part("ours", "Made by this tool", ours, n, "All of them" if ours == n else f"{n - ours:,} made by hand, listed only"),
        _stat("analytics", "Analytics on", None, f"Not read in {plural(unread, 'region')}") if unread or not analytics else
        _part("analytics", "Analytics on", on, len(analytics), ("Regions where query tools, such as AWS's Athena, can read "
                                                                "the tables")),
        _part("tagged", "Marked with a sensitivity", tagged, n, "All of them" if tagged == n else f"{n - tagged:,} without the tag")]}]
