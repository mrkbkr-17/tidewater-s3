"""The S3 Overview dashboard (the console's "Dashboard board", contract section 4).

Built from what the tool already keeps (the nightly check, the cached storage reading, the daily history,
the activity log), so opening the page never asks AWS anything. One function
computes the headline counts (buckets, drifted, total size) and every place shows those same numbers: this page,
Home's S3 card and the Buckets tab. Plain functions over plain data; tests feed made-up buckets.

Wording rules: dollar sign first ($35, $4.80), sizes like 1.81 TB and 540 GB, singular and plural
written out, times like "last night 02:30" or "Dec 15, 02:30", never a zero standing in for something unknown.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any

from tidewater_toolkit.dates import read_kept as parse
from tidewater_toolkit.measure import and_words, counted as plural
from tidewater_toolkit.money import dollars

from . import history as H
from . import key_health as KEYS
from . import metrics_card as METRICS
from . import no_steps as NO_STEPS
from . import prices as PRICES
from . import stats as ST
from .state import zone_word

RANGES = (("7d", 7), ("30d", 30), ("90d", 90))
STALE_HOURS = 36
LENS_LATE_DAYS = 3      # S3 writes the Storage Lens report daily; older than this and Hidden cost says it is late
GROWTH_DAYS = 30
REQUESTS_SHOWN = 3      # buckets with request numbers drawn one by one; the rest are counted

# Storage classes as the Overview shows them, and their inks: shades of the accent for Intelligent-Tiering, teal
# for Standard and Infrequent Access, grey for Glacier. Never red, amber or green (those mean status).
CLASSES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("Intelligent-Tiering · frequent", "accent", ("IntelligentTieringFAStorage",)),
    ("Intelligent-Tiering · infrequent", "accent-2", ("IntelligentTieringIAStorage",)),
    ("Intelligent-Tiering · archive", "accent-3", ("IntelligentTieringAIAStorage", "IntelligentTieringAAStorage",
                                                   "IntelligentTieringDAAStorage", "IntAAObjectOverhead",
                                                   "IntAAS3ObjectOverhead", "IntDAAObjectOverhead",
                                                   "IntDAAS3ObjectOverhead")),
    ("Standard", "teal", ("StandardStorage", "ReducedRedundancyStorage")),
    ("Infrequent Access", "teal-2", ("StandardIAStorage", "OneZoneIAStorage", "StandardIASizeOverhead",
                                     "StandardIAObjectOverhead", "OneZoneIASizeOverhead")),
    ("Glacier", "muted", ("GlacierInstantRetrievalStorage", "GlacierStorage", "DeepArchiveStorage",
                          "GlacierIRSizeOverhead", "GlacierObjectOverhead", "GlacierS3ObjectOverhead",
                          "GlacierStagingStorage", "DeepArchiveObjectOverhead", "DeepArchiveS3ObjectOverhead",
                          "DeepArchiveStagingStorage")),
)
IT_CHEAPER = ("Intelligent-Tiering · infrequent", "Intelligent-Tiering · archive")


# ------------------------------------------------------------------ words


def repairable(c: "Counts") -> list[dict[str, Any]]:
    """The drifted buckets a repair plan can fix: not those whose settings are as the recipe says, such as one whose only
    trouble is its KMS key or its copies (no_steps.py)."""
    return [b for b in c.drifted if not NO_STEPS.none_for(b)]


def keys_only(c: "Counts") -> bool:
    """Whether the KMS key is the only trouble of every drifted bucket."""
    return all(KEYS.only(b) for b in c.drifted)


def money(x: float) -> str:
    """$35, $4.80, $1,240, as the pages write money: whole dollars from $20 up, cents below. Nothing at all is $0."""
    return dollars(x, whole_from=20, zero="$0", minus="−")


def signed(pct: float, digits: int = 1) -> str:
    """+4.2%, −3%, +0%: a change in percent; one that rounds to nothing is +0% (never "-0%")."""
    if round(pct, digits) == 0:
        return "+0%"
    return f"{pct:+.{digits}f}".rstrip("0").rstrip(".").replace("-", "−") + "%" if digits else f"{pct:+.0f}%".replace("-", "−")


TB = 1024   # GB in a TB, as AWS counts both (bytes / 1024^3, and 1024 of those) on the bill and in the S3 console


def size(gb: float) -> tuple[str, str]:
    """(number, unit): 540 GB, 9.4 GB, 1.81 TB (GB as CloudWatch's bytes / 1024^3, TB as 1024 GB). Nothing at all is 0 B."""
    if gb == 0:
        return "0", "B"
    if round(gb) >= TB:
        return f"{gb / TB:,.2f}", "TB"
    if gb >= 100:
        return f"{gb:,.0f}", "GB"
    if gb >= 10:
        return f"{gb:.1f}".rstrip("0").rstrip("."), "GB"
    if 0 < gb < 0.01:
        return "under 0.01", "GB"     # never a zero standing in for a few megabytes
    return f"{gb:.2f}".rstrip("0").rstrip("."), "GB"


def size_text(gb: float) -> str:
    """A size as one text, like 9.4 GB (size gives number and unit apart)."""
    n, u = size(gb)
    return f"{n} {u}"


def count(n: float) -> tuple[str, str]:
    """2.4 M, 38,000 (objects)."""
    if round(n) >= 999_950:
        return f"{n / 1_000_000:,.1f}".rstrip("0").rstrip("."), "M"
    return f"{round(n):,}", ""


# A time of day carries its zone ("today 14:20 ET"), so it is never read as UTC: state.zone_word, shared with
# every other page and the command line.
def when(t: datetime, now: datetime, tz: tzinfo | None = None) -> str:
    """last night 02:30 ET, this morning 06:10 ET, today 14:20 ET, yesterday 18:12 ET, Dec 15, 02:30 ET."""
    tz = tz or timezone.utc
    a, b = t.astimezone(tz), now.astimezone(tz)
    hm = f"{a.strftime('%H:%M')} {zone_word(a)}"
    days = (b.date() - a.date()).days
    if days == 0:
        return f"last night {hm}" if a.hour < 5 else f"this morning {hm}" if a.hour < 12 else f"today {hm}"
    if days == 1:
        return f"last night {hm}" if a.hour >= 20 else f"yesterday {hm}"
    return f"{a.strftime('%b')} {a.day}, {hm}"


def checked(t: datetime, now: datetime, tz: tzinfo | None = None) -> str:
    """Checked today at 06:10 ET, Checked yesterday at 21:30 ET, Checked on Dec 15 at 02:30 ET."""
    tz = tz or timezone.utc
    a = t.astimezone(tz)
    days = (now.astimezone(tz).date() - a.date()).days
    day = {0: "today", 1: "yesterday"}.get(days, f"on {a.strftime('%b')} {a.day}")
    return f"Checked {day} at {a.strftime('%H:%M')} {zone_word(a)}"


def ago(t: datetime, now: datetime) -> str:
    """How long ago in whole hours, from two days on in whole days: under an hour, 5 hours, 3 days."""
    h = (now - t).total_seconds() / 3600
    if h < 1:
        return "under an hour"
    if h < 48:
        return plural(int(h), "hour")
    return plural(int(h // 24), "day")


# ------------------------------------------------------------------ the counts every page shares

@dataclass
class Counts:
    """Computed once; Home's S3 card, the Overview and the Buckets tab all show these."""
    buckets: int
    ok: int
    drifted: list[dict[str, Any]]
    gone: int
    total_gb: float | None          # None: no bucket measured yet
    measured: set[str] = field(default_factory=set)
    unmeasured: list[str] = field(default_factory=list)   # new (measured the day after) or never held anything
    last_day: str | None = None
    # Measured before but not on the newest day nor the day before (its region did not answer, say): bucket -> its
    # newest day kept. Left out of the total like the others, but named as behind, never as "not measured yet".
    behind: dict[str, str] = field(default_factory=dict)
    countable: int = 0              # buckets request numbers can be on for: all but the S3 Express One Zone ones


def counts(result: dict[str, Any] | None, hist: dict[str, Any]) -> Counts:
    """The numbers every page shares, from the last check's result and the daily history. The day shown is one every bucket
    has: the day before while S3 has not sent all of the newest."""
    buckets = list((result or {}).get("buckets", []))
    names = [b["bucket"] for b in buckets if b.get("status") != "missing"]
    last = H.last_day(hist)
    # S3 sends each bucket's day at its own time, and the reading is hourly: while a bucket measured the day before
    # has no number for the newest day yet, every place shows the day before (one whole day, never a total that
    # drops a bucket for a few hours and calls it new).
    if last and any(H.bucket_value(hist, n, H._shift(last, -1)) is not None and H.bucket_value(hist, n, last) is None
                    for n in names):
        last = H._shift(last, -1)
    measured = {n for n in names if last and H.bucket_value(hist, n, last) is not None}
    total = H.totals(hist, [last], only=measured)[0] if measured else None
    kept = {n: max(d for d, row in hist["buckets"][n]["days"].items() if row[0] is not None)
            for n in set(names) - measured
            if any(row[0] is not None for row in hist["buckets"].get(n, {}).get("days", {}).values())}
    behind = {n: d for n, d in kept.items() if last and d < last}
    return Counts(buckets=len(buckets), ok=sum(1 for b in buckets if b.get("status") == "ok"),
                  drifted=[b for b in buckets if b.get("status") == "differs"],
                  gone=sum(1 for b in buckets if b.get("status") == "missing"),
                  total_gb=total, measured=measured, unmeasured=sorted(set(names) - measured - set(behind)),
                  last_day=last, behind=behind, countable=sum(1 for b in buckets if ST.has_request_numbers(b["bucket"])))


def behind_text(c: Counts) -> str:
    """"1 bucket last measured Dec 11, left out" (several: "Dec 9 to Dec 11")."""
    days = sorted(set(c.behind.values()))
    span = _day(days[0]) if len(days) == 1 else f"{_day(days[0])} to {_day(days[-1])}"
    return f"{plural(len(c.behind), 'bucket')} last measured {span}, left out"


# ------------------------------------------------------------------ the inputs

@dataclass
class Inputs:
    """All that overview.build and the other overview pages need, read beforehand, so building a page asks AWS nothing."""

    result: dict[str, Any] | None              # the last nightly check's result (buckets with status, tags)
    check_at: datetime | None
    history: dict[str, Any]                    # history.History.read()
    stats: dict[str, Any] | None               # the cached storage reading (stats.collect), or None
    stats_at: datetime | None
    stats_problem: str | None                  # why storage numbers cannot be read (plain words), or None
    tips: list[dict[str, Any]]
    metrics_on: list[str]
    activity: list[dict[str, Any]]
    drift_since: dict[str, str]                # bucket -> ISO time the check first saw it drift
    hidden: dict[str, Any] | None              # old versions and unfinished uploads ({gb, dollars} each), or None
    timeline: dict[str, Any] | None
    needs: int                                 # this page's own decisions (drifted buckets with a repair plan)
    now: datetime
    tz: tzinfo | None = None
    budget: float = 0.0                        # monthly dollars; 0: none
    metrics_price: float = 4.80                # dollars a month per bucket
    metrics_offer: bool = True
    metrics_can: bool = True                   # False where this install does not offer request numbers (offered.py)
    prices_note: str | None = None
    new_action: dict[str, Any] | None = None   # New bucket (form)
    repair_action: Any = None                  # callable(bucket) -> Action that opens the repair plan
    sample: bool = False
    forgotten: dict[str, Any] | None = None    # forgotten.summary (the access-log pass), or None: no card
    forgotten_gone: bool = False               # True where this install keeps no access logs and offers no way to (offered.py)
    exposure: dict[str, Any] | None = None     # exposure.summary (from the check), or None: no card
    stats_cut: bool = False                    # the last storage reading was cut short (a restart) and is made again
    empty_notice: dict[str, str] | None = None
    account: str = ""                          # this account's number by the settings; "": they name none


def gb_by_type(c: Counts, st: dict[str, Any]) -> dict[str, float]:
    """The GB in each of S3's storage types, over every bucket that was measured."""
    types: dict[str, float] = {}
    for name, pb in (st.get("per_bucket") or {}).items():
        if name in c.measured and isinstance(pb, dict):
            for t, gb in (pb.get("types") or {}).items():
                types[t] = types.get(t, 0.0) + gb
    return types


def numbers_on(i: Inputs) -> list[str]:
    """The buckets with paid request numbers on that the last check still lists: one no longer managed is left out."""
    managed = {b["bucket"] for b in (i.result or {}).get("buckets", [])}
    return [b for b in i.metrics_on if b in managed]


def _missing(line: str) -> dict[str, Any]:
    return {"line": line, "settings": True}


def _range(hist: dict[str, Any], c: Counts, key: str, n: int) -> dict[str, Any]:
    days = H.day_list(c.last_day, n + 1) if c.last_day else []   # n days of change: n + 1 readings
    series = H.totals(hist, days, only=c.measured) if days else []
    known = [(d, v) for d, v in zip(days, series) if v is not None]
    line = None
    if len(known) >= 2 and known[0][1]:
        first, last = known[0][1], known[-1][1]
        pct = 100 * (last - first) / first
        span = (H._parse(known[-1][0]) - H._parse(known[0][0])).days
        what = f"{span} days" if span >= n else f"the {plural(span + 1, 'day')} measured"
        line = f"{signed(pct)} in {what}"
    elif len(known) >= 2:
        span = (H._parse(known[-1][0]) - H._parse(known[0][0])).days
        what = f"{span} days" if span >= n else f"the {plural(span + 1, 'day')} measured"
        line = (f"Up from empty in {what}" if known[-1][1] else f"+0% in {what}")
    elif known:
        line = "Measured for one day so far"
    return {"key": key, "label": key, "line": line, "series": series, "from": f"{n} days ago", "to": "latest"}


def _growth(hist: dict[str, Any], name: str, last: str) -> float | None:
    """Change in size over the last GROWTH_DAYS, in percent; None when the bucket is younger than that."""
    start = H.day_list(last, GROWTH_DAYS + 1)[0]
    first = H.first_day(hist, name)
    if first is None or first > start:
        return None
    then, now = H.bucket_value(hist, name, start), H.bucket_value(hist, name, last)
    if not then or now is None:
        return None
    return 100 * (now - then) / then


def empty_notice(result: dict[str, Any] | None, error: str | None) -> dict[str, str] | None:
    """An empty list only proves there are no managed buckets after a complete check."""
    if error:
        return {"title": "Could not list buckets", "line": error}
    if result is None:
        return {"title": "Waiting for the first check", "line": "The buckets show here once the nightly check has listed them."}
    refused = result.get("refused")
    errors = result.get("errors") or []
    if (isinstance(refused, list) and any(isinstance(e, dict) and e.get("bucket") for e in refused)
            or any(e.get("error") in ("AccessDenied", "AllAccessDisabled", "403") for e in errors)):
        return {"title": "Access denied", "line": "Ask the bucket owner for permission to read the bucket settings, then run the check again."}
    if errors:
        return {"title": "Could not check all buckets", "line": ("Run the check again to see which buckets were made or "
                                                                 "adopted with Tidewater.")}
    return None


def build(i: Inputs) -> dict[str, Any]:
    """{board, head, counts}: the board's rows, the header's pills, the shared counts."""
    c = counts(i.result, i.history)
    hist, st = i.history, i.stats or {}
    numbers_missing = _missing(i.stats_problem) if i.stats_problem and c.total_gb is None else None

    # ---- 1. the hero: total size with its range switch
    if not c.buckets:
        problem = i.empty_notice or empty_notice(i.result, None)
        title = "Tidewater doesn't manage any buckets yet" if (i.result or {}).get("unmanaged_skipped") else "No buckets yet"
        empty = problem or {"title": title, "line": "Make one and its size shows here the day after S3 first measures it."}
        hero = {"kind": "hero", "key": "size", "label": "Total size", "empty": dict(empty)}
        if i.new_action and not problem:
            hero["empty"]["button"] = {"label": i.new_action["label"], "action": i.new_action}
        return {"board": [{"panels": [hero]}], "head": _head(i, c), "counts": c}
    value, unit = size(c.total_gb) if c.total_gb is not None else (None, None)
    line = plural(c.buckets, "bucket")
    if c.unmeasured:
        line += f" · {plural(len(c.unmeasured), 'bucket')} not measured yet (new or empty)"
    if c.behind:
        line += " · " + behind_text(c)
    hero: dict[str, Any] = {"kind": "hero", "key": "size", "label": "Total size", "value": value, "unit": unit, "line": line,
                            "ranges": [_range(hist, c, k, n) for k, n in RANGES] if c.last_day else [], "range": "30d"}
    if numbers_missing:
        hero["missing"] = numbers_missing
    rows: list[dict[str, Any]] = [{"panels": [hero]}]

    # ---- 2. the small cards
    last = c.last_day
    saving = round(sum(t.get("saving", 0.0) for t in i.tips), 2)
    saving_card: dict[str, Any] = {"kind": "stat", "key": "saving", "label": "Possible saving"}
    if st or i.tips:
        saving_card.update(value=money(saving), unit="a month", line=plural(len(i.tips), "tip") if i.tips else "Nothing to save found")
        if i.tips:
            saving_card["button"] = {"label": "See the tips", "open": "/v1/pages/tips"}
    else:
        saving_card.update(**({"missing": numbers_missing} if numbers_missing else {"line": "Worked out from the storage numbers"}))

    drift_card: dict[str, Any] = {"kind": "stat", "key": "drifted", "label": "No longer matches your rules", "value": str(len(c.drifted))}
    if c.drifted:
        first = c.drifted[0]["bucket"]
        since = parse(i.drift_since.get(first)) or i.check_at
        drift_card.update(tone="attention", line=first + (f" · {ago(since, i.now)}" if since else "")
                          + (f" and {len(c.drifted) - 1} more" if len(c.drifted) > 1 else ""))
    else:
        drift_card["line"] = "None at the last check"
    rows.append({"panels": [saving_card, drift_card]})

    # ---- 3. storage by class, hidden cost
    types = gb_by_type(c, st)
    whole = sum(types.values())
    if c.total_gb == 0:
        split = {"kind": "split", "key": "classes", "title": "Storage by class", "segments": [], "line": "Nothing stored yet"}
    elif whole > 0:
        segs = []
        for label, ink, members in CLASSES:
            gb = sum(types.get(t, 0.0) for t in members)
            if gb > 0:
                segs.append({"label": label, "ink": ink, "value": round(gb, 3), "display": _pct(gb, whole)})
        it = sum(s["value"] for s in segs if s["label"].startswith("Intelligent-Tiering"))
        moved = sum(s["value"] for s in segs if s["label"] in IT_CHEAPER)
        if it:
            note = (f"{_pct(it, whole)} is in Intelligent-Tiering, where S3 moves files no one opens to cheaper storage. "
                    f"{_pct(moved, it)} of that has moved already.")
        else:
            std = sum(s["value"] for s in segs if s["label"] == "Standard")
            note = (f"{_pct(std, whole)} is in Standard, S3's everyday storage. Intelligent-Tiering would move files no one "
                    "opens to cheaper storage.")
        split = {"kind": "split", "key": "classes", "title": "Storage by class", "segments": segs, "line": note}
    else:
        split = {"kind": "split", "key": "classes", "title": "Storage by class", "segments": [],
                 **({"missing": numbers_missing} if numbers_missing else {"line": "Shown once S3 reports sizes (daily)."})}
        if not numbers_missing:
            split["missing"] = {"line": "S3 has not reported sizes yet; it does once a day.", "settings": False}

    no_rule = [b["bucket"] for b in (i.result or {}).get("buckets", [])
               if any(d.get("setting", "").startswith("lifecycle") for d in b.get("differences", []))]
    lens = i.hidden or {}
    hidden_rows = []
    for key, label, line in (("old_versions", "Earlier versions", "Kept after files were replaced or deleted"),
                             ("unfinished_uploads", "Unfinished uploads", "Parts of uploads that never completed")):
        if lens.get("gone"):
            break       # the report has nowhere to go and this install offers no way to give it one (offered.py)
        v = lens.get(key)
        if isinstance(v, dict):
            hidden_rows.append({"label": label, "line": line,
                                "figure": (size_text(v["gb"]) + (f" · {money(v['dollars'])}" if isinstance(v.get("dollars"), (int, float)) else ""))
                                if isinstance(v.get("gb"), (int, float)) and v["gb"] > 0 else "No data"})
        else:
            hidden_rows.append({"label": label, "line": line,
                                "missing": "Waiting for S3's first daily report" if lens.get("waiting")
                                else lens.get("off") or "Comes from S3's free daily report (Storage Lens)"})
    hidden_rows.append({"label": "Buckets with a missing or changed clean-up rule",
                        "line": "The check found none" if not no_rule else ", ".join(no_rule[:3]),
                        "figure": f"{len(no_rule):,}", "tone": "attention" if no_rule else "ok"})
    hidden = {"kind": "figures", "key": "hidden", "title": "Hidden cost", "rows": hidden_rows,
              "button": {"label": "See the clean-up plan", "open": "/v1/pages/cleanup"}}
    if lens.get("waiting"):
        hidden["line"] = lens["waiting"]
    elif lens.get("day"):
        late = (i.now.astimezone(i.tz or timezone.utc).date() - H._parse(lens["day"])).days > LENS_LATE_DAYS
        if late:
            hidden["line"] = (f"S3's newest daily report is from {_day(lens['day'])}, later than usual "
                              "(it writes one a day) · storage only, at list price")
            hidden["tone"] = "attention"
        else:
            hidden["line"] = f"From S3's daily report of {_day(lens['day'])} · storage only, at list price"
        if lens.get("cut"):
            hidden["line"] += " · Only part of the report was read. Totals may be low."
            hidden["tone"] = "attention"
        new = lens.get("not_in_report") or []
        if new:
            hidden["line"] += (f" · {plural(len(new), 'bucket')} not in it yet ("
                               + and_words(new, most=3, commas_only=True) + "): S3 adds new buckets to its next report")

    rows.append({"panels": [split, hidden]})

    # ---- 4. top five, requests and errors
    measured = sorted(c.measured)
    by: dict[str, list[dict[str, Any]]] = {"size": [], "grow": [], "cost": []}
    if last:
        for n_ in measured:
            gb = H.bucket_value(hist, n_, last) or 0.0
            by["size"].append({"key": n_, "label": n_, "value": gb, "display": size_text(gb), "open": f"/v1/pages/buckets/{n_}"})
            g = _growth(hist, n_, last)
            if g is not None:
                by["grow"].append({"key": n_, "label": n_, "value": round(g, 1), "display": signed(g, 0),
                                   "open": f"/v1/pages/buckets/{n_}"})
            dollars = H.bucket_value(hist, n_, last, 2)
            if dollars is None:
                continue
            by["cost"].append({"key": n_, "label": n_, "value": round(dollars, 2), "display": money(dollars),
                               "open": f"/v1/pages/buckets/{n_}"})
    top = {"kind": "ranked", "key": "top", "title": "Rank by", "pick": "size", "switch": [
        {"key": "size", "label": "Size", "title": "Largest", "rows": _top(by["size"]), "empty": "Shown once S3 reports sizes."},
        {"key": "grow", "label": "Growth", "title": "Fastest growing · 30 days", "rows": _top(by["grow"]),
         "empty": "Every bucket is younger than 30 days: growth shows as new."},
        {"key": "cost", "label": "Cost", "title": "Most expensive · a month", "rows": _top(by["cost"]),
         "empty": "Shown once S3 reports sizes."}]}
    if numbers_missing:
        top["missing"] = numbers_missing

    on = numbers_on(i)
    days = st.get("days") or []
    items = []
    for b in on[:REQUESTS_SHOWN]:
        req = ((st.get("requests") or {}).get("Requests") or {}).get(b) or []
        ref = ((st.get("requests") or {}).get("Refused requests") or {}).get(b) or []
        err = ((st.get("requests") or {}).get("S3 errors") or {}).get(b) or []
        lat = (st.get("latency") or {}).get(b) or []
        k = next((j for j in range(len(req) - 1, -1, -1) if req[j] is not None), None)
        if k is None:
            items.append({"key": b, "title": b, "line": "Just turned on. Numbers appear within 15 minutes."})
            continue
        # S3's day is a UTC day, so "today" is too, whatever zone the page shows its times in.
        today = days[k] == i.now.astimezone(timezone.utc).date().isoformat() if k < len(days) else False
        bits = [f"{round(req[k]):,} requests " + ("today" if today else f"on {_day(days[k])}" if k < len(days) else "")]
        if k < len(ref) and ref[k] is not None and req[k]:
            bits.append(f"{100 * ref[k] / req[k]:.1f}% refused")
        if k < len(err) and err[k]:
            bits.append(f"{_pct_small(100 * err[k] / req[k])} S3 errors" if req[k] else "S3 errors")
        if k < len(lat) and lat[k] is not None:
            bits.append(f"usually answers in {round(lat[k])} ms")
        items.append({"key": b, "title": b, "line": " · ".join(bits), "series": req})
    if len(on) > REQUESTS_SHOWN:
        items.append({"key": "more", "title": f"{len(on) - REQUESTS_SHOWN:,} more", "line": "Each on its bucket's page"})
    price = money(i.metrics_price)
    paid: dict[str, Any] = {"price": price,
                            "line": f"Per-minute request numbers are a paid AWS extra, about {price} a month for each bucket."}
    if i.metrics_offer and i.metrics_can and len(on) < c.countable:
        paid["button"] = {"label": "Turn on for a bucket" if not on else "Turn on for another bucket",
                          "action": METRICS.open_action()}
    elif not i.metrics_offer:
        paid["line"] += " Offering them is turned off in Settings > S3."
    trend = {"kind": "trend", "key": "requests", "title": "Requests and errors", "items": items, "paid": paid,
             **({"pill": f"on for {len(on)} of {c.countable}"} if c.countable else {})}
    rows.append({"panels": [top, trend]})

    # ---- 5. the last 24 hours
    if i.timeline:
        rows.append({"panels": [{"kind": "timeline", "key": "day", "title": i.timeline.get("title", "Last 24 hours"),
                                 "lanes": i.timeline.get("lanes", []), "totals": i.timeline.get("totals")}]})
    return {"board": rows, "head": _head(i, c), "counts": c}


def _top(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(rows, key=lambda r: (-r["value"], r["label"]))[:5]


def _pct(part: float, whole: float) -> str:
    """43%; "under 1%" for a share that is there but rounds to 0, "over 99%" for one short of all that rounds to 100."""
    if not whole:
        return "0%"
    p = round(100 * part / whole)
    if part > 0 and p == 0:
        return "under 1%"
    if part < whole and p == 100:
        return "over 99%"
    return f"{p}%"


def _pct_small(p: float) -> str:
    """0.4%; "under 0.1%" for one that would round to nothing."""
    return f"{p:.1f}%" if p >= 0.05 else "under 0.1%"


def _day(d: str) -> str:
    t = H._parse(d)
    return f"{t.strftime('%b')} {t.day}"


NOT_READ_YET = "Sizes not read yet · newest check shown"


def _head(i: Inputs, c: Counts) -> dict[str, Any]:
    head: dict[str, Any] = {"needs": i.needs}
    if i.stats_at is None and i.stats_problem:
        # A reading was tried and refused (in one region of several, say): not "not read yet".
        head["fresh"] = {"text": "Sizes could not be read · newest check shown", "tone": "attention", "details": i.stats_problem}
    elif i.stats_at is None:
        head["fresh"] = {"text": NOT_READ_YET, "tone": "idle"}
    elif (i.now - i.stats_at) > timedelta(hours=STALE_HOURS):
        head["fresh"] = {"text": f"Sizes last read {when(i.stats_at, i.now, i.tz)}", "tone": "attention",
                         "details": i.stats_problem or "The storage numbers are more than 36 hours old."}
    elif i.stats_cut:
        head["fresh"] = {"text": f"Sizes last read {when(i.stats_at, i.now, i.tz)} · reading again", "tone": "attention",
                         "details": i.stats_problem}
    elif c.buckets and c.total_gb is None and not i.stats_problem:
        # Read, but S3 has no size for any bucket yet: never "Sizes as of" above tiles that show none.
        head["fresh"] = {"text": "No sizes from S3 yet · newest check shown", "tone": "idle",
                         "details": "S3 reports each bucket's size once a day, from the day after it is made."}
    else:
        w = when(i.stats_at, i.now, i.tz)
        head["fresh"] = {"text": f"Sizes as of {w.rsplit(' ', 2)[0] if w.startswith(('this morning', 'last night', 'today')) else w} · newest check shown",
                         "tone": "ok", "details": f"Sizes come from AWS's own measurements (CloudWatch), read {w}. Prices are from {PRICES.AS_OF}."}
    return head
