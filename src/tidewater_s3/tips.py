"""Savings tips: ways to spend less, worked out from numbers the tool already keeps.

Read from the Overview's storage numbers (CloudWatch, kept in the state folder), the last nightly
check and the settings. Nothing here calls AWS, and a tip never changes anything: it names the
command that would plan the change (plan, confirm, apply as always). Savings are list-price
ceilings for storage only, so they are shown as "up to". A tip is shown only when its saving is at
least tip_min_saving_cents a month.

- cold: a bucket holds a lot in Standard and has no storage-class transition, and its objects
  live long enough for one (Infrequent Access needs 30 days, and must come before expiry).
- old-versions: the bucket grew by tip_growth_percent or more over the window while its object
  count stayed about the same. Overwritten or deleted objects are kept as old versions for
  old_version_days (versioning is always on), so that is the likely cause; the other is
  objects being replaced by bigger ones. CloudWatch does not say which, so the tip says both.
- request-metrics: request metrics are on for the bucket; they cost money every month.
"""

from __future__ import annotations

import math
from typing import Any, Iterable

from . import prices as PRICES
from . import stats as ST
from .overview import plural, size_text
from .state import when_text
from .settings import NEVER, NEVER_WORD, Settings
from .transitions import parse_chain

IA_MIN_DAYS = 30            # Standard-IA's minimum: transitions after fewer days are refused by S3
FLAT_OBJECTS = 0.05         # "about the same number of objects": within 5 %
MIN_SPAN_DAYS = 14          # growth is judged over two weeks of readings at least


def ia_choice(settings: Settings) -> tuple[str, int]:
    """The transition to suggest: the first preset to Standard-IA, else STANDARD_IA:30."""
    for name, value in settings.transition_presets.items():
        steps = parse_chain(value)
        if len(steps) == 1 and steps[0][0] == "STANDARD_IA":
            return name, steps[0][1]
    return "STANDARD_IA:30", IA_MIN_DAYS


def _num(x: Any) -> float | None:
    """A reading's number (0 or more, finite), or None: a hand-edited or half-written stats file must not stop the
    tips, and a size that is not a number is unknown, never a saving."""
    if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) or x < 0:
        return None
    return float(x)


def _days(x: Any) -> int | None:
    return x if isinstance(x, int) and not isinstance(x, bool) and x >= 0 else None


def tips(stats: dict[str, Any] | None, check: dict[str, Any] | None, settings: Settings,
         metrics_on: Iterable[str] = ()) -> list[dict[str, Any]]:
    """[{bucket, kind, title, why, saving (dollars a month, a ceiling), how}], biggest saving first.
    stats: as stats.collect returns it; check: a check result (tw-s3 check --json)."""
    per_bucket = (stats or {}).get("per_bucket") if isinstance(stats, dict) else None
    per_bucket = {k: v for k, v in per_bucket.items() if isinstance(v, dict)} if isinstance(per_bucket, dict) else {}
    found = (check or {}).get("buckets") if isinstance(check, dict) else None
    entries = {b["bucket"]: b for b in (found if isinstance(found, list) else [])
               if isinstance(b, dict) and isinstance(b.get("bucket"), str) and b["bucket"]}
    # A check ran: it lists buckets, or found none (an empty list). A list of nothing readable is a damaged check.
    checked = isinstance(found, list) and (bool(entries) or not found)
    metrics = {m for m in metrics_on if isinstance(m, str) and m}
    floor = settings.tip_min_saving_cents / 100
    out: list[dict[str, Any]] = []

    def worth(saving: float) -> bool:
        # A tip worth "$0.00" is no tip, even with tip_min_saving_cents at 0.
        return saving >= floor and round(saving, 2) > 0

    for name in sorted(set(per_bucket) | metrics):
        pb = per_bucket.get(name, {})
        entry = entries.get(name, {})
        if checked and name not in entries:
            continue   # no longer managed (a check that found no managed buckets leaves none)
        # Prices of the bucket's own region (the Overview's cost estimate uses the same).
        region = pb.get("region") if isinstance(pb.get("region"), str) else entry.get("region")
        region = region if isinstance(region, str) and region else PRICES.DEFAULT_REGION
        std_price = PRICES.price(region, "StandardStorage")
        ia_price = PRICES.rate(region, "StandardIAStorage")
        # Cold data in Standard.
        gb = _num(pb.get("standard_gb"))
        kept_for = entry.get("retention_days")
        retention = NEVER if kept_for == NEVER_WORD else _days(kept_for)
        preset, days = ia_choice(settings)
        # An object moved at `days` must stay in Infrequent Access 30 days (S3 bills that much anyway): it expires
        # at `retention` and is then kept old_version_days as an old version (versioning is always on), still there.
        kept = _days(entry.get("old_version_days")) or settings.old_version_days
        if (gb and ia_price is not None and "transitions" in entry and not entry["transitions"]
                and retention is not None and retention > days and retention + kept - days >= IA_MIN_DAYS):
            saving = gb * max(std_price - ia_price, 0.0)
            if worth(saving):
                out.append({
                    "bucket": name, "kind": "cold", "saving": round(saving, 2),
                    "title": f"{size_text(gb)} in Standard, never moved to cheaper storage",
                    "why": (f"Files are kept {'until deleted' if retention == NEVER else f'{retention} days'}, all that time in "
                            f"Standard, S3's everyday storage. After {days} days, Infrequent Access costs less "
                            f"(${ia_price:g} per GB a month, not ${std_price:g}). Reading files back costs more there, so it "
                            "suits files you rarely open."),
                    "how": f"tw-s3 change {name} --transition {preset} --confirm {name}"})
        # Old versions piling up.
        first, now = _num(pb.get("first_size_gb")), _num(pb.get("size_gb"))
        o_first, o_now = _num(pb.get("first_objects")), _num(pb.get("objects"))
        if kept > 1 and first and now and o_first and o_now is not None and _span(pb) >= MIN_SPAN_DAYS:
            grew = now - first
            flat = abs(o_now - o_first) <= FLAT_OBJECTS * o_first
            if grew > 0 and grew / first * 100 >= settings.tip_growth_percent and flat:
                saving = grew * std_price
                if worth(saving):
                    out.append({
                        "bucket": name, "kind": "old-versions", "saving": round(saving, 2),
                        "title": f"Grew {size_text(grew)} ({grew / first:.0%}) with about the same number of files",
                        "why": (f"Since {pb.get('first_day')} the bucket grew, but the number of files stayed near "
                                f"{round(o_now):,}. Replaced and deleted files may be the cause: they are kept as old "
                                f"versions for {kept} days. Or files are being replaced by bigger ones."),
                        "how": ("lower \"Keep earlier versions for\" in Settings > S3, then run tw-s3 check --fix-plan"
                                if kept > 7 else
                                "ask the bucket's owner if the same files are saved again and again")})
        # Request metrics left on.
        if name in metrics and ST.has_request_numbers(name):
            saving = settings.request_metrics_cents_per_month / 100
            if worth(saving):
                out.append({
                    "bucket": name, "kind": "request-metrics", "saving": round(saving, 2),
                    "title": "Paid request numbers are on",
                    "why": ("AWS (CloudWatch) charges for them in every month the bucket gets requests. Turn them off if"
                            " no one looks at them."),
                    "how": "open the bucket's page and choose Turn off request metrics"})
    return sorted(out, key=lambda t: (-t["saving"], t["bucket"], t["kind"]))


def _span(pb: dict[str, Any]) -> int:
    from datetime import date
    try:
        return (date.fromisoformat(pb["last_day"]) - date.fromisoformat(pb["first_day"])).days
    except (KeyError, TypeError, ValueError):
        return 0


def total(found: list[dict[str, Any]]) -> float:
    """What all the tips could save in a month, in dollars."""
    return round(sum(t["saving"] for t in found), 2) + 0.0


def text(found: list[dict[str, Any]], at: str | None) -> str:
    """The tips as the command line prints them."""
    if not found:
        return "No savings tips" + (f" (storage numbers from {when_text(at)})." if at else ": no storage numbers kept yet.")
    lines = [f"{plural(len(found), 'savings tip')}, up to ${total(found):.2f} a month (storage list prices"
             + (f", numbers from {when_text(at)}" if at else "") + "):"]
    for t in found:
        lines += [f"  {t['bucket']}: {t['title']} (up to ${t['saving']:.2f}/month)", f"    {t['why']}",
                  f"    How: {t['how']}"]
    return "\n".join(lines)
