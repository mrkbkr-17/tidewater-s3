"""Parts of the S3 Overview that it shares with the other tabs: the bucket colours, the month's forecast, the header's recipe
pill, the pop-up cards (Forgotten, Exposure), Health, the History card and the charts over time.

Everything comes from what the tool keeps (the nightly check, the daily history, the storage
reading, the access-log pass, the activity log), so opening the page asks AWS nothing. The shared counts
(buckets, drifted, total size) come from overview.counts, the same function Home's card and the Buckets tab use.

Bucket colours: one ink per bucket (c1..c8, by size, largest first), the same in every chart; the ninth bucket on
is grey ("muted"). Never red, amber or green for a bucket: those mean status. Never a zero for something unknown.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Callable

from tidewater_toolkit.measure import and_words

from . import forgotten as FORGOTTEN
from . import history as H
from . import months as MONTHS
from .overview import (TB, Counts, Inputs, _day, checked, gb_by_type, keys_only, money, numbers_on, parse, plural, repairable, size, size_text)
from .state import has_theirs, no_match

INKS = tuple(f"c{n}" for n in range(1, 9))
OTHER_INK = "muted"
HISTORY_METRICS = (("data", "Data"), ("cost", "Cost"), ("objects", "Objects"), ("requests", "Requests"))
HISTORY_RANGES = (("90d", "90d"), ("1y", "1y"), ("all", "All"))
SEGMENTS = 9
ROWS_SHOWN = 25              # a pop-up's lists (growth, lanes, checks) at 1,000 buckets: the first 25, then "N more"
CARDS_SHOWN = 12             # forgotten buckets' cards, most days first


def code(name: str) -> str:
    """A bucket name inside words: the console draws text in backticks in monospace."""
    return f"`{name}`"


# ------------------------------------------------------------------ bucket colours

def inks(hist: dict[str, Any], c: Counts, names: list[str]) -> dict[str, str]:
    """{bucket: ink}: c1..c8 by size on the newest day (largest first, then by name), the rest muted. Buckets not
    measured come after the measured ones, by name."""
    def gb(n: str) -> float:
        return (H.bucket_value(hist, n, c.last_day) or 0.0) if c.last_day else 0.0
    order = sorted(names, key=lambda n: (n not in c.measured, -gb(n), n))
    return {n: INKS[k] if k < len(INKS) else OTHER_INK for k, n in enumerate(order)}


# ------------------------------------------------------------------ money

def month_cost(hist: dict[str, Any], c: Counts,
               folded: dict[str, dict[str, list[Any]]] | None = None) -> dict[str, Any] | None:
    """{rate, spent, forecast, last_month, month, end_day, days_left, rates}: today's monthly rate (storage at list
    price), what this month cost so far (months.rows, as the History card), the forecast to month end (a straight
    line at today's rate) and last month's cost (None when not read). None before any reading. folded: months.folded(hist)
    when the page already worked it out (2,000 buckets: a second fold cost about a second)."""
    last = c.last_day
    if not last:
        return None
    rate = H.totals(hist, [last], only=c.measured, field=2)[0]
    if rate is None:
        return None
    month = last[:7]
    n = H.month_days(month)
    left = n - int(last[8:])
    rows = MONTHS.rows(hist, "cost", folded)
    by = {r["month"]: r for r in rows}
    this = by.get(month)
    if not this or this["value"] is None:
        return None
    spent = this["value"]
    forecast = spent + rate * left / n
    forecast = round(forecast, 2) or forecast      # under a cent is not nothing: $0.00, never $0
    prev_month = (date(int(month[:4]), int(month[5:7]), 1) - timedelta(days=1)).isoformat()[:7]
    prev = by.get(prev_month)
    return {"rate": round(rate, 2) or rate, "spent": round(spent, 2), "forecast": forecast, "month": month,
            "end_day": f"{month}-{n:02d}", "days_left": left,
            "last_month": prev["value"] if prev and not prev["partial"] and prev["value"] is not None else None,
            "last_month_name": _month_name(prev_month)}


def _month_name(month: str) -> str:
    return MONTHS.MONTH_NAMES[int(month[5:7]) - 1]


NO_BUCKETS = "No buckets yet"


def _per_minute(x: float) -> str:
    """Requests a minute: "1.5", "340", "1,234"; "under 0.1" for a few a day (never "0" for requests made)."""
    if 0 < x < 0.05:
        return "under 0.1"
    return f"{x:,.1f}".rstrip("0").rstrip(".") if x < 10 else f"{round(x):,}"


# ------------------------------------------------------------------ the recipe pill

KEY_NO_PLAN = "No repair plan fixes a KMS key: the bucket's page says what to do."


def check_pill(i: Inputs, c: Counts) -> dict[str, Any] | None:
    """The header's recipe pill: amber "N buckets no longer match your rules" (a tap opens the first repair plan there is), green "All as
    set up"; None before the first check. With no plan that has steps it opens nothing, and when the only trouble of every
    such bucket is its KMS key it says that."""
    if i.result is None:
        return None
    if c.drifted:
        names = and_words((b["bucket"] for b in c.drifted), most=6, commas_only=True)
        fixable = repairable(c)
        if not fixable and keys_only(c):
            one = len(c.drifted) == 1
            return {"text": "1 bucket: KMS key needs a look" if one else f"{len(c.drifted):,} buckets: KMS keys need a look",
                    "tone": "attention",
                    "details": f"{names}; {'its' if one else 'their'} settings are as set up. " + KEY_NO_PLAN}
        pill: dict[str, Any] = {"text": f"{plural(len(c.drifted), 'bucket')} {no_match(len(c.drifted))}", "tone": "attention",
                                "details": names + (". Tap to see the repair plan." if fixable else ".")}
        if fixable and i.repair_action:
            pill["action"] = i.repair_action(fixable[0]["bucket"])
        return pill
    if not c.buckets:
        return None
    return {"text": "Nothing wrong found" if has_theirs(i.result) else "All as set up", "tone": "ok",
            "details": checked(i.check_at, i.now, i.tz) if i.check_at else "Checked at the last nightly check"}


# ------------------------------------------------------------------ the pop-up cards

def _forgotten_tile(i: Inputs, ink: dict[str, str], button: Callable[[str], dict[str, Any] | None] | None) -> dict[str, Any]:
    tile: dict[str, Any] = {"kind": "tile", "key": "forgotten", "label": "Forgotten"}
    fs = i.forgotten
    if fs is None:
        tile["missing"] = {"line": "Reading the access logs is turned off in the tool's settings file (access_log_reads)", "settings": True}
        return tile
    tile["line"] = fs["line"]
    if fs.get("value") is not None:
        tile.update(value=f"{fs['value']:,}", unit=fs["unit"])
        if fs["value"]:
            tile["tone"] = "attention"
    after = fs.get("after_days", 90)
    rows = fs.get("rows") or []
    top = max([after * 2] + [r["days"] for r in rows if isinstance(r.get("days"), int)])
    top = int(-(-top // 30) * 30)
    ticks = sorted({0, after, top, *range(0, top + 1, max(30, top // 6 // 30 * 30))})
    lane_rows = []
    # Forgotten first, then the longest since a read; at most ROWS_SHOWN lanes (1,000 buckets would be 1,000 lanes).
    ordered = sorted(rows, key=lambda r: (r.get("state") != "forgotten",
                                          -(r["days"] if isinstance(r.get("days"), int) else -1)))
    for r in ordered[:ROWS_SHOWN]:
        days_ = r.get("days")
        lane_rows.append({"label": r["bucket"], "ink": ink.get(r["bucket"], OTHER_INK),
                          **({"value": days_} if isinstance(days_, int) else {}),
                          **({"size": round(r["gb"], 3)} if isinstance(r.get("gb"), (int, float)) else {}),
                          **({"tone": "attention"} if r["state"] == "forgotten" else {}),
                          "display": (("today" if days_ == 0 else f"{days_}d") + (", not sure" if r["state"] == FORGOTTEN.NOT_SURE else ""))
                          if isinstance(days_, int) else r["line"]})
    pop: dict[str, Any] = {"title": "Forgotten buckets", "unit": "forgotten " + ("bucket" if fs.get("value") == 1 else "buckets"),
                           "line": fs["line"], "rows": []}
    if fs.get("value") is not None:
        pop["value"] = f"{fs['value']:,}"
        if fs["value"]:
            pop["tone"] = "attention"
    if lane_rows:
        pop["rows"].append({"panels": [{"kind": "lanes", "key": "since", "title": ("Days since each bucket was last read · a bigger dot holds "
                                                                                   "more data"),
                                        "max": top, "zone": {"from": after, "label": f"forgotten after {after} days"},
                                        "ticks": [{"at": t, "label": f"{t}d"} for t in ticks], "rows": lane_rows,
                                        "line": ("From each bucket's access logs, S3's own notes of its requests. "
                                                 "Tidewater turns them on and keeps only counts and dates.")
                                        + (f" {len(rows) - ROWS_SHOWN:,} more buckets not shown (the longest since a read come first)."
                                           if len(rows) > ROWS_SHOWN else "")}]})
    cards = []
    gone = [r for r in ordered if r["state"] == "forgotten"]
    for r in gone[:CARDS_SHOWN]:
        figs = [{"value": f"{r['days']:,}" if isinstance(r.get("days"), int) else f"{r['covered']:,}+",
                 "line": "days since a read", "tone": "attention"}]
        figs.append({"value": money(r["dollars"]) if isinstance(r.get("dollars"), (int, float)) else "—", "line": "a month"})
        figs.append({"value": size_text(r["gb"]) if isinstance(r.get("gb"), (int, float)) else "—", "line": "of data"})
        card: dict[str, Any] = {"title": r["bucket"], "figures": figs}
        b = button(r["bucket"]) if button else None
        if b:
            card["button"] = b
        cards.append(card)
    if cards:
        pop["rows"].append({"panels": [{"kind": "cards", "key": "each", "items": cards,
                                        "line": ("Plan it opens the bucket's Storage card. Moving files to cheaper "
                                                 "storage is a plan you confirm first.")
                                        + (f" {len(gone) - CARDS_SHOWN:,} more forgotten buckets on the Buckets tab."
                                           if len(gone) > CARDS_SHOWN else "")}]})
    tile["pop"] = pop
    return tile


def _exposure_tile(i: Inputs, button: Callable[[dict[str, Any]], dict[str, Any] | None] | None) -> dict[str, Any]:
    tile: dict[str, Any] = {"kind": "tile", "key": "exposure", "label": "Safety score"}
    e = i.exposure
    if e is None:
        tile["line"] = "Worked out at the first nightly check"
        return tile
    tile["line"] = e["line"]
    if e.get("value") is None:
        return tile
    lit = e.get("segments") or 0
    bad = "attention" if e.get("tone") == "attention" else "ok"
    tile.update(value=str(e["value"]), of="100",
                segments=[{"label": "lit", "tone": "ok"}] * lit + [{"label": "lowered", "tone": bad}] * (SEGMENTS - lit))
    if e.get("tone") == "attention":
        tile["tone"] = "attention"
    lowers = e.get("lowers") or []
    pop: dict[str, Any] = {"title": "Safety score", "value": str(e["value"]), "unit": "of 100", "line": e["line"], "rows": []}
    segs = [{"label": "Score", "value": e["value"], "tone": "ok", "display": str(e["value"])}]
    segs += [{"label": x["label"], "value": x["points"], "tone": "attention", "display": f"−{x['points']:g}"} for x in lowers]
    pop["aside"] = {"kind": "split", "key": "score", "title": "Score", "segments": segs}
    rows = e.get("rows") or []
    labels = [x["label"] for x in (rows[0]["checks"] if rows else [])]
    # Buckets that lower the score first; at most ROWS_SHOWN cards (1,000 buckets would be 1,000 cards).
    shown = sorted(rows, key=lambda r: not r["lowers"])[:ROWS_SHOWN]
    more = len(rows) - len(shown)
    more_low = sum(1 for r in rows if r["lowers"]) - sum(1 for r in shown if r["lowers"])
    notes = []
    if more:
        notes.append(f"{more:,} more buckets not shown" + (f", {more_low:,} of them lowering the score" if more_low else ", all checks passed"))
    if e.get("unknown"):
        notes.append(f"Not read at the last check: {', '.join(code(n) for n in e['unknown'][:3])}")
    if rows:
        pop["rows"].append({"panels": [{"kind": "segbars", "key": "checks", "title": "Every bucket, four checks each",
                                        "names": labels, "items": [
                                            {"label": r["bucket"], **({"tone": "attention"} if r["lowers"] else {}),
                                             "open": f"/v1/pages/buckets/{r['bucket']}",
                                             "segments": [{"label": x["label"], "tone": "ok" if x["ok"] else "attention"}
                                                          for x in r["checks"]]} for r in shown],
                                        **({"line": " · ".join(notes)} if notes else {})}]})
    if lowers:
        fig_rows = []
        for x in lowers:
            row: dict[str, Any] = {"label": x["label"], "figure": f"−{x['points']:g}", "tone": "attention",
                                   "line": " · ".join(code(n) for n in x["buckets"][:3])
                                   + (f" and {len(x['buckets']) - 3} more" if len(x["buckets"]) > 3 else "")}
            b = button(x) if button else None
            if b:
                row["button"] = b
            fig_rows.append(row)
        pop["rows"].append({"panels": [{"kind": "figures", "key": "lowers", "title": "What lowers the score", "rows": fig_rows,
                                        "line": ("How many points each one takes off 100. The points are set in the "
                                                 "tool's settings file (exposure_weights).")}]})
    tile["pop"] = pop
    return tile


# ------------------------------------------------------------------ savings

def saving_words(t: dict[str, Any]) -> str:
    """The line of a tip that says what it could save."""
    return f"Could save up to {money(t['saving'])} a month."


# ------------------------------------------------------------------ health and charts over time

CHARTS = "/v1/pages/overview/charts"
CHART_RANGES = (("7d", 7), ("30d", 30), ("90d", 90))
REFUSED_WARN = 2.0          # percent of requests refused
OLD_VERSIONS_WARN = 15.0    # percent of the data kept as old versions


def _pct_text(p: float) -> str:
    return f"{p:.1f}".rstrip("0").rstrip(".") if p < 10 else f"{round(p)}"


def _day_sums(st: dict[str, Any], label: str, on: list[str]) -> list[float | None]:
    src = (st.get("requests") or {}).get(label) or {}
    out: list[float | None] = []
    for k in range(len(st.get("days") or [])):
        vals = [src[b][k] for b in on if k < len(src.get(b, [])) and src[b][k] is not None]
        out.append(sum(vals) if vals else None)
    return out


def use_series(st: dict[str, Any], on: list[str]) -> dict[str, list[float | None]]:
    """Per day of the storage reading, over the buckets with request numbers on: requests a minute (the day's
    average), refused in percent, typical first byte (ms, the middle bucket's)."""
    req, ref = _day_sums(st, "Requests", on), _day_sums(st, "Refused requests", on)
    lat = st.get("latency") or {}
    first = []
    for k in range(len(req)):
        vals = sorted(lat[b][k] for b in on if k < len(lat.get(b, [])) and lat[b][k] is not None)
        first.append(vals[len(vals) // 2] if vals else None)
    return {"requests": [None if a is None else round(a / 1440, 4) for a in req],
            "refused": [None if a is None or not a else round(100 * (r or 0.0) / a, 2) for a, r in zip(req, ref)],
            "first_byte": first, "_day": req}


def _latest(series: list[float | None]) -> tuple[int | None, float | None]:
    for k in range(len(series) - 1, -1, -1):
        if series[k] is not None:
            return k, series[k]
    return None, None


def _health(i: Inputs, c: Counts, st: dict[str, Any], missing: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Health (the console's kpis panel): row 1 use (request numbers, only when on for some bucket), row 2 storage
    (all buckets). Every card opens the charts over time (charts_page)."""
    rows: list[dict[str, Any]] = []
    on = numbers_on(i)
    days = st.get("days") or []
    if on:
        u = use_series(st, on)
        k, per_min = _latest(u["requests"])
        items: list[dict[str, Any]] = []
        req = {"key": "requests", "label": "Requests a minute", "series": u["requests"]}
        if k is not None:
            peak = max((v for v in u["requests"] if v is not None), default=None)
            req.update(value=_per_minute(per_min),
                       line=f"{round(u['_day'][k] or 0):,} on {_day(days[k])}" + (f" · peak {peak:,.0f} a minute" if peak and peak >= 10 else ""))
        else:
            req["line"] = "Just turned on: the first numbers come within a day"
        items.append(req)
        k2, refused = _latest(u["refused"])
        ref = {"key": "refused", "label": "Refused", "unit": "%", "series": u["refused"], "warn": REFUSED_WARN,
               "line": f"warn over {REFUSED_WARN:g}%"}
        if k2 is not None:
            ref["value"] = _pct_text(refused)
            if refused > REFUSED_WARN:
                ref["tone"] = "attention"
        items.append(ref)
        k3, fb = _latest(u["first_byte"])
        lat = {"key": "first_byte", "label": "Time to first answer", "unit": "ms", "series": u["first_byte"]}
        if k3 is not None:
            lat.update(value=f"{round(fb):,}", line="the middle one of your buckets, that day")
        else:
            lat["line"] = "Not read yet"
        items.append(lat)
        items.append({"key": "downloaded", "label": "Downloaded", "line": ("Not shown yet. Tidewater does not read this number from S3 "
                                                                           "so far.")})
        rows.append({"panels": [{"kind": "kpis", "key": "health-use", "title": "Health · use", "charts": CHARTS,
                                 "charts_title": "S3 · all buckets",
                                 "note": f"once a day · request numbers on for {len(on)} of {plural(c.countable, 'bucket')} · above the dashed line we warn",
                                 "items": items}]})
    total = c.total_gb
    items = []
    e = i.exposure or {}
    found = e.get("rows") or []
    enc: dict[str, Any] = {"key": "encrypted", "label": "Encrypted", "unit": "%", "metric": "data"}
    if found and c.last_day:
        sizes = {n: H.bucket_value(i.history, n, c.last_day) for n in c.measured}
        good = [r for r in found if any(x["key"] == "encrypted" and x["ok"] for x in r["checks"])]
        seen_gb = sum(sizes.get(r["bucket"]) or 0.0 for r in found)
        if seen_gb > 0:
            enc["value"] = _pct_text(100 * sum(sizes.get(r["bucket"]) or 0.0 for r in good) / seen_gb)
        enc["line"] = f"of data · {len(good)} of {plural(len(found), 'bucket')}"
        if len(good) < len(found):
            enc["tone"] = "attention"
    else:
        enc["line"] = "Worked out at the next nightly check"
    items.append(enc)
    types = gb_by_type(c, st)
    whole = sum(types.values()) if total != 0 else 0.0
    cheap: dict[str, Any] = {"key": "cheaper", "label": "In cheaper storage", "unit": "%", "metric": "data"}
    if whole > 0:
        dear = sum(types.get(t, 0.0) for t in ("StandardStorage", "ReducedRedundancyStorage", "IntelligentTieringFAStorage"))
        cheap.update(value=_pct_text(100 * (whole - dear) / whole), line="of data · the rest is in everyday storage")
    else:
        cheap["line"] = ("Nothing stored yet" if total == 0 else missing["line"] if missing
                         else i.stats_problem if i.stats_problem and not st.get("per_bucket")
                         else "Shown once S3 reports sizes (daily)")
    items.append(cheap)
    lens = i.hidden or {}
    for key, label, field in (("old_versions", "Earlier versions", "old_versions"), ("uploads", "Unfinished uploads", "unfinished_uploads")):
        if lens.get("gone"):
            break       # as overview.build: no tile for a report this install has no way to get
        k: dict[str, Any] = {"key": key, "label": label, "metric": "data"}
        v = lens.get(field)
        if isinstance(v, dict) and isinstance(v.get("gb"), (int, float)):
            if field == "old_versions":
                k["unit"] = "%"
                if total:
                    p = 100 * v["gb"] / total
                    k.update(value=_pct_text(p), line=f"of data · {size_text(v['gb'])} · warn over {OLD_VERSIONS_WARN:g}%")
                    if p > OLD_VERSIONS_WARN:
                        k["tone"] = "attention"
                elif v["gb"] > 0:
                    k["line"] = size_text(v["gb"])
                else:
                    k.update(value="0 B", line="no earlier versions kept")
                    del k["unit"]
            elif v["gb"] > 0:
                num, unit = size(v["gb"])
                k.update(value=num, unit=unit, line=(f"{money(v['dollars'])} a month · " if isinstance(v.get("dollars"), (int, float)) else "cost not known yet · ")
                         + "deleted by each bucket's clean-up rule")
            else:
                k.update(value="0 B", line="deleted by each bucket's clean-up rule")
        else:
            k["line"] = ("Waiting for S3's first daily report" if lens.get("waiting") else
                         lens.get("off") or "Comes from S3's free daily report (Storage Lens)")
        items.append(k)
    rows.append({"panels": [{"kind": "kpis", "key": "health-storage", "title": "Health · storage", "charts": CHARTS,
                             "charts_title": "S3 · all buckets", **({"button": False} if on else {}),
                             "note": (f"all {plural(c.buckets, 'bucket')}" if c.buckets else "no buckets yet")
                             + " · once a day, from the nightly check" + ("" if lens.get("gone") else " and S3's free daily report (Storage Lens)"),
                             "items": items}]})
    return rows


def charts_page(i: Inputs, c: Counts, st: dict[str, Any], query: dict[str, str], example: bool = False) -> dict[str, Any]:
    """The charts over time (the console's charts page kind): one chart per number the tool keeps by day (data,
    monthly rate, objects; and requests, refused, first byte for the buckets with request numbers on), for a range of
    7, 30 or 90 days (or the window a drag asks for), with the changes and checks of that window as events (checks
    are routine). Asks AWS nothing. S3 reports storage once a day, so 1h, 6h and 24h are not offered: 24h (what
    the console asks first) answers with 30 days."""
    last = c.last_day or i.now.date().isoformat()
    rng = query.get("range") if query.get("range") in dict(CHART_RANGES) else None
    a_day = b_day = None
    if not rng and query.get("from") and query.get("to"):
        fa, fb = parse(query["from"]), parse(query["to"])
        if fa and fb and fb > fa:
            a_day, b_day = fa.date().isoformat(), min(fb.date().isoformat(), last)
    if a_day is None or b_day is None or a_day > b_day:
        rng = rng or "30d"
        n = dict(CHART_RANGES)[rng]
        days = H.day_list(last, n + 1)
    else:
        rng = None
        span = (H._parse(b_day) - H._parse(a_day)).days
        days = H.day_list(b_day, min(span, 430) + 1)

    def at(d: str) -> str:
        return f"{d}T00:00:00Z"
    metrics: list[dict[str, Any]] = []
    first = min((H.first_day(i.history, n) or last for n in c.measured), default=None)
    data = H.totals(i.history, days, only=c.measured)
    metrics.append({"key": "data", "label": "Total data", "unit": "GB", "ink": "c1",
                    **({"since": at(first)} if first else {}), "points": [[at(d), v] for d, v in zip(days, data)]})
    rate = H.totals(i.history, days, only=c.measured, field=2)
    metrics.append({"key": "rate", "label": "Monthly rate (storage, list price)", "unit": "$", "ink": "c2",
                    **({"since": at(first)} if first else {}), "points": [[at(d), v] for d, v in zip(days, rate)]})
    objs = H.totals(i.history, days, only=c.measured, field=1)
    metrics.append({"key": "objects", "label": "Files", "ink": "c3",
                    **({"since": at(first)} if first else {}), "points": [[at(d), v] for d, v in zip(days, objs)]})
    on = numbers_on(i)
    if on:
        u = use_series(st, on)
        known = dict(zip(st.get("days") or [], range(len(st.get("days") or []))))
        since = next((d for d, k in known.items() if u["requests"][k] is not None), None)
        for key, label, unit, ink, extra in (("requests", "Requests a minute", None, "c4", {}),
                                             ("refused", "Refused", "%", "c5", {"warn": REFUSED_WARN}),
                                             ("first_byte", "Until the first answer", "ms", "c6", {})):
            pts = [[at(d), u[key][known[d]] if d in known else None] for d in days]
            metrics.append({"key": key, "label": label, **({"unit": unit} if unit else {}), "ink": ink, **extra,
                            **({"since": at(since)} if since else {}), "points": pts})
    lo, hi = at(days[0]), f"{days[-1]}T23:59:59Z"
    events = []
    for a in i.activity:
        t = a.get("at")
        if not isinstance(t, str) or not (lo <= t.replace("+00:00", "Z") <= hi) or not a.get("what"):
            continue
        check = a.get("kind") == "check"
        ev: dict[str, Any] = {"at": t, "text": str(a["what"])}
        if check:
            ev.update(routine=True, ink="muted")
        else:
            ev["tone"] = "attention" if a.get("outside") or a.get("tone") == "attention" else "ok"
        events.append(ev)
    doc: dict[str, Any] = {"contract": "v1", "kind": "charts", "title": "S3 · all buckets",
                           "line": "S3 reports storage once a day · request numbers only for buckets where they are on" if on else
                           "daily: S3 reports storage once a day",
                           "from": lo, "to": hi, "ranges": [k for k, _n in CHART_RANGES], "off_word": "not measured that day",
                           "metrics": metrics, "events": events[-200:]}
    if rng:
        doc["range"] = rng
    if example:
        doc["example"] = True
    return doc


# ------------------------------------------------------------------ history

def _history(history_card: Callable[[str, str], dict[str, Any]]) -> dict[str, Any]:
    views = []
    for metric, _label in HISTORY_METRICS:
        for span, _l in HISTORY_RANGES:
            views.append(_history_view(history_card(metric, span), metric, span))
    return {"kind": "bars", "key": "history", "title": "History",
            "switches": [{"key": "metric", "label": "Measure", "pick": "data",
                          "items": [{"key": k, "label": lab} for k, lab in HISTORY_METRICS]},
                         {"key": "range", "label": "Range", "pick": "1y",
                          "items": [{"key": k, "label": lab} for k, lab in HISTORY_RANGES]}],
            "views": views}


def _history_view(card: dict[str, Any], metric: str, span: str) -> dict[str, Any]:
    view: dict[str, Any] = {"when": {"metric": metric, "range": span}}
    months = card.get("months") or []
    if not card.get("kept", True) or not months:
        view.update(columns=[], empty=card.get("line") or "Nothing measured yet.")
        return view
    unit = card.get("unit")
    div = TB if unit == "TB" else 1
    cols = []
    for k, r in enumerate(months):
        col: dict[str, Any] = {"label": r["short"]}
        if r.get("value") is not None:
            col["value"] = round(r["value"] / div, 3) or r["value"] / div
            if k in (0, len(months) - 1) or len(months) <= 3:
                col["display"] = r.get("text") or ""
        if r.get("last_year") is not None:
            col["ghost"] = round(r["last_year"] / div, 3)
        cols.append(col)
    view["columns"] = cols
    view["readouts"] = [{"value": s["value"], "line": s["label"]} for s in card.get("stats") or []]
    view["legend"] = [{"label": "What each month cost" if metric == "cost" else "End of month"},
                      {"label": "Same month last year", "ghost": True}]
    view["line"] = card.get("line")
    return view
