"""What a person sees of growth.py: the card "Buckets that grew most" on Clean up, the card "See why" of one bucket, and the list
for Costs (GET /v1/grew). Made from what is kept; only Try again, for late numbers, has the service read S3's daily numbers anew.

The card on Clean up shares the word "show" of the address with the list and the rule's card (clean_up.py says why): grew-90 is
the card at 90 days, grew-30-old its open list with the buckets whose old versions grew.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any
from urllib.parse import quote

from tidewater_toolkit import pages as P
from tidewater_toolkit.measure import and_words
from tidewater_toolkit.serve import NotFound

from . import clean_up as CLEANUP
from . import growth as G
from . import history as HISTORY
from . import lens as LENS
from . import not_in_use as UNUSED
from . import overview as OV
from .recipe import day_words

PATH = "/v1/grew"
TITLE = "Buckets that grew most"
Q, AT = "grew_q", "grew_page"
TOP = 3
STEPS = 10                  # rows of the table under the line
KIND_LABELS = {G.NEW: "New files", G.BIGGER: "Bigger files", G.FILES: "Files in use", G.OLD: "Earlier versions",
               G.UPLOADS: "Unfinished uploads", G.CLASS: "Storage class", G.UNKNOWN: "Not known"}
PART_LABELS = {G.FILES: "Files in use", G.OLD: "Earlier versions", G.UPLOADS: "Unfinished uploads", G.CLASS: "Dearer storage class"}
_SHOW = re.compile(r"grew-(30|90)(?:-(all|" + "|".join(G.KINDS) + "))?")


def asked(show: Any) -> tuple[int, str] | None:
    """(days, the open filter or "") of the address's word; None when it is not this card's."""
    m = _SHOW.fullmatch(show) if isinstance(show, str) else None
    return (int(m[1]), m[2] or "") if m else None


def _day(day: str) -> str:
    d = date.fromisoformat(day)
    return f"{d.day} {d:%B}"


def _plus(text: str, x: float) -> str:
    return ("−" if x < 0 else "+") + text


def _gb(x: float) -> str:
    return _plus(OV.size_text(abs(x)), x)


def _usd(x: float) -> str:
    return _plus(OV.money(abs(x)), x)


# ------------------------------------------------------------ the buckets

def rows(tool: Any, window: int, buckets: list[dict[str, Any]], hist: dict[str, Any], kept: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Every bucket measured on two days, with growth.measure's answer and who it belongs to."""
    kept, owners, out = kept or G.read(tool.state), CLEANUP._owners(tool), []
    for b in buckets:
        name, region = b["bucket"], b.get("region") if isinstance(b.get("region"), str) else ""
        found = G.measure(kept, hist["buckets"].get(name), name, region, window, tool.s.storage_prices)
        if found:
            out.append({**found, "bucket": name, "region": region, "who": CLEANUP._who(b, owners), "entry": b})
    return out


def _late(tool: Any, buckets: list[dict[str, Any]], hist: dict[str, Any]) -> dict[str, tuple[str, int]]:
    """{region: (newest day, days old)} for each region S3's daily numbers stopped coming from."""
    newest: dict[str, str] = {}
    for b in buckets:
        day = max((d for d, row in ((hist["buckets"].get(b["bucket"]) or {}).get("days") or {}).items() if row[0] is not None), default="")
        if day and b.get("region"):
            newest[b["region"]] = max(newest.get(b["region"], ""), day)
    today = CLEANUP._today(tool)
    old = {r: (d, (today - date.fromisoformat(d)).days) for r, d in newest.items()}
    return {r: x for r, x in sorted(old.items()) if x[1] > OV.LENS_LATE_DAYS}


def _old_days(tool: Any, r: dict[str, Any]) -> int | None:
    return CLEANUP.rule_days(r["entry"], tool.s)[0]


def says(tool: Any, r: dict[str, Any], by: str = "gb") -> str:
    """The reason in one sentence. by: what the amounts are, "gb" or "dollars"."""
    if r["kind"] == G.UNKNOWN:
        return "The reason is not known yet."
    if r["kind"] == G.CLASS:
        size = f"grew by {OV.size_text(r['gb'])}" if r["gb"] >= G.LEAST_GB else "is the same" if r["gb"] > -G.LEAST_GB else "got smaller"
        return f"{OV.size_text(r['parts'][G.CLASS]['gb'])} moved to Standard, which costs more. The size {size}."
    part = r["parts"][G.FILES if r["kind"] in (G.NEW, G.BIGGER) else r["kind"]]
    text = OV.money if by == "dollars" else OV.size_text
    mine, whole = part[by], r[by]
    if mine is None or whole is None:
        mine, whole, text = part["gb"], r["gb"], OV.size_text
    amount = "all of it" if mine >= whole * 0.995 else f"{text(mine)} of {text(whole)}"
    if r["kind"] == G.OLD:
        days = _old_days(tool, r)
        return f"Mostly earlier versions, kept {'forever' if days is None else day_words(days)}: {amount}."
    return {G.NEW: "Mostly new files", G.BIGGER: "Mostly bigger files, about as many as before", G.FILES: "Mostly files in use",
            G.UPLOADS: "Mostly uploads that were never finished"}[r["kind"]] + f": {amount}."


def _percent(p: float | None) -> str:
    if p is None:
        return ""
    return "over 10 times as big" if p > 999 else f"+{p:.0f}%" if round(p) else "under 1%"


# ------------------------------------------------------------ the card on Clean up

def _show(window: int, kind: str = "") -> str:
    return f"grew-{window}" + (f"-{kind}" if kind else "")


def _row(tool: Any, r: dict[str, Any], window: int, late: dict[str, Any]) -> dict[str, Any]:
    about = [r["who"], _percent(r["percent"]), f"about {OV.money(r['dollars'])} a month" if r["dollars"] is not None else ""]
    if HISTORY._shift(r["now"], -window) != r["then"]:
        about.append(f"since {_day(r['then'])}")
    if r["region"] in late:
        about.append(f"up to {_day(late[r['region']][0])}")
    return {"label": r["bucket"], "line": f"{' · '.join(x for x in about if x)}. {says(tool, r)}", "figure": _gb(r["gb"]),
            "go": {"tab": tool.s.plugin_id, "ask": {"open": r["bucket"]}},
            "button": {"label": "See why", "open": f"{why_page(r['bucket'])}?days={window}"}}


def why_page(bucket: str) -> str:
    """The address of the card "See why" of one bucket."""
    return f"/v1/pages/buckets/{quote(bucket, safe='')}/growth"


def part(tool: Any, query: dict[str, str], source: str, show: tuple[int, str] | None, keep: dict[str, Any],
         hist: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """(the rows under the list, the note over it when numbers are late). source: the address the card's buttons ask."""
    buckets = CLEANUP._buckets(tool)
    if not buckets:
        return [], None
    window, kind = show or (G.WINDOWS[0], "")
    late = _late(tool, buckets, hist)
    seen = rows(tool, window, buckets, hist)
    grown = sorted((r for r in seen if r["gb"] >= G.LEAST_GB), key=lambda r: (-r["gb"], r["bucket"]))
    lists = {"all": grown, **{k: [r for r in grown if r["kind"] == k] for k in G.KINDS}}

    def to(word: str, at: str = source, **more: Any) -> str:
        return CLEANUP._address(at, **keep, show=word, **more)

    periods = [{"label": f"In the last {n} days", **({"note": "Shown"} if n == window else {"button": {
        "label": "Show", "open": to(_show(n, kind and "all")), "in_place": True}})} for n in G.WINDOWS]
    if not grown:
        none = ({"label": f"Nothing grew in {window} days.", "tone": "ok",
                 "line": "Every bucket is as big as it was, or smaller. Tidewater looks again tonight."} if seen else
                {"label": "Growth shows once two days are measured.", "tone": "idle", "line": "S3 measures a bucket once a day."})
        return [{"under": True, "panels": [{"kind": "figures", "key": "grew", "title": TITLE, "rows": [none, *periods]}]}], _late_note(tool, late)
    n = len(grown)
    first: dict[str, Any] = {
        "label": f"{n:,} of {OV.plural(len(buckets), 'bucket')} grew, by {OV.size_text(sum(r['gb'] for r in grown))} together.",
        "line": f"Numbers up to {_day(max(r['now'] for r in seen))}.", "tone": "idle"}
    if kind:
        closed = _show(window) if window != G.WINDOWS[0] else ""
        first["button"] = {"label": f"Show only the top {TOP}", "in_place": True,
                           "open": CLEANUP._address(CLEANUP.PAGE, **keep, show=closed)}
    elif n > TOP:
        first["button"] = {"label": f"See all {n:,} buckets", "open": to(_show(window, "all")), "in_place": True}
    out = [first, *periods]
    q = " ".join(str(query.get(Q) or "").split())[:CLEANUP.SEARCH_MAX]
    if not kind:
        out += [_row(tool, r, window, late) for r in grown[:TOP]]
    else:
        out += [{"label": label, "figure": f"{len(lists[k]):,}", **({"note": "Shown"} if k == kind else {"button": {
            "label": "Show", "open": to(_show(window, k), **{Q: q}), "in_place": True}})}
            for k, label in {"all": "All", **KIND_LABELS}.items() if lists[k] or k == kind]
    board = [{"under": True, "panels": [{"kind": "figures", "key": "grew", "title": TITLE, "rows": out}]}]
    if kind:
        found = CLEANUP._found(lists[kind], q)
        page, long = CLEANUP._long(CLEANUP.PAGE, "", found, q, CLEANUP._page_no(query.get(AT)), len(found), kind, [])
        board.append({"under": True, "panels": [{
            "kind": "figures", "key": "grew-buckets", "title": TITLE + (f": {KIND_LABELS[kind].lower()}" if kind != "all" else ""),
            "rows": [_row(tool, r, window, late) for r in page], "empty": "Nothing matches this search." if q else "No bucket here.",
            "search": {"key": Q, **({"value": q} if q else {}), "placeholder": CLEANUP.SEARCH}, "pager": {**long["pager"], "ask": AT}}]})
    return board, _late_note(tool, late)


def _late_note(tool: Any, late: dict[str, tuple[str, int]]) -> dict[str, Any] | None:
    if not late:
        return None
    regions, old = list(late), max(n for _, n in late.values())
    since = min(d for d, _ in late.values())
    one = len(regions) == 1
    reading = tool._refreshing is not None and tool._refreshing.is_alive()
    can = _may_read(tool) and not reading
    return {"kind": "note", "key": "late-sizes", "tone": "broken",
            "title": f"The numbers for {and_words(regions)} are {day_words(old)} old",
            "line": f"AWS did not answer for {'that region' if one else 'those regions'} since {_day(since)}. "
                    + ("Its buckets are marked below; the others are up to date." if one else
                       "Their buckets are marked below; the others are up to date.")
                    + (" Tidewater is reading them again now. Open this page again in a few minutes." if reading else ""),
            **({"button": {"label": "Try again", "open": f"{CLEANUP.PAGE}?again=sizes", "in_place": True, "primary": True}} if can else {})}


def _may_read(tool: Any) -> bool:
    return not tool.sample and not CLEANUP.DOOR.is_off()


def read_again(tool: Any) -> None:
    """Try again: S3's daily numbers, read in the background, at most once a minute. CloudWatch bills them."""
    if not _may_read(tool) or tool.clock() - getattr(tool, "_sizes_read", float("-inf")) < CLEANUP.AGAIN_SECONDS:
        return
    tool._sizes_read = tool.clock()
    last, _ = tool._last()
    found = ((last or {}).get("result") or {}).get("buckets") or []
    buckets = [{"bucket": b["bucket"], "region": b["region"]} for b in found if b.get("region")]
    if buckets:
        tool._refresh_later(buckets, tool.state.metrics_on())


# ------------------------------------------------------------ one bucket: why it grew

def bucket_page(tool: Any, name: str, query: dict[str, str]) -> dict[str, Any]:
    """GET /v1/pages/buckets/NAME/growth: the line over time, what is behind it, what helps and what S3 cannot tell."""
    entry = next((b for b in CLEANUP._buckets(tool) if b["bucket"] == name), None)
    if entry is None:
        raise NotFound(f"there is no bucket {name!r} here; open Clean up again")
    window = int(query["days"]) if query.get("days") in map(str, G.WINDOWS) else G.WINDOWS[0]
    st = (tool.state.stats() or {}).get("stats") or {}
    hist = tool._daily_history(st, [entry])
    owner = CLEANUP._owners(tool).get(entry.get("owner"), entry.get("owner"))
    doc = P.detail(name, [])
    about = [name, CLEANUP._who(entry, CLEANUP._owners(tool)) or "no owner is known"]      # the card's own title is the button's words
    doc["line"] = " · ".join(about)
    doc["links"] = [{"key": f"days-{n}", "label": f"{n} days", "details": f"What changed over {n} days, not {window}",
                     "open": f"{why_page(name)}?days={n}"} for n in G.WINDOWS if n != window]
    doc["links"].append({"key": "bucket", "label": "Open the bucket", "details": "Its settings, access and storage",
                         "open": f"/v1/pages/buckets/{quote(name, safe='')}"})
    found = rows(tool, window, [entry], hist)
    if not found:
        doc["board"] = [{"panels": [{"kind": "note", "key": "new", "card": True, "title": "Too new to say",
                                     "line": "S3 measures a bucket once a day, and growth shows after two days."}]}]
        return doc
    r = found[0]
    panels = [_over_time(r, hist["buckets"][name]["days"], window), _behind(r, window)]
    unknown = r["parts"] is None and r["gb"] >= G.LEAST_GB
    if unknown:
        panels.insert(0, _why_not(tool, window))
    panels += [_helps(tool, r, name, unknown), _cannot(owner), _table(r, hist["buckets"][name]["days"])]
    doc["board"] = [{"panels": [p]} for p in panels]
    return doc


def _in_words(r: dict[str, Any]) -> str:
    return f"in {day_words((date.fromisoformat(r['now']) - date.fromisoformat(r['then'])).days)}"


def _over_time(r: dict[str, Any], days: dict[str, list[Any]], window: int) -> dict[str, Any]:
    every = HISTORY.day_list(r["now"], (date.fromisoformat(r["now"]) - date.fromisoformat(r["then"])).days + 1)
    a, b = days[r["then"]], days[r["now"]]
    ranges = []
    for i, (key, label, text, more) in enumerate((
            ("size", "Size", OV.size_text, ""), ("files", "Files", lambda x: f"{x:,.0f}", "S3 counts earlier versions and parts of unfinished uploads as files too."),
            ("cost", "Cost", OV.money, "Storage only, an estimate at list prices, not a bill."))):
        what = {"size": "", "files": " files", "cost": " a month"}[key]
        line = (f"{_plus(text(abs(b[i] - a[i])), b[i] - a[i])}{what} {_in_words(r)}: from {text(a[i])} to {text(b[i])}."
                if a[i] is not None and b[i] is not None else "Not known for one of the two days.")
        ranges.append({"key": key, "label": label, "line": f"{line} {more}".strip(), "from": _day(r["then"]), "to": _day(r["now"]),
                       "series": [(days.get(d) or [None] * 3)[i] for d in every]})
    ranges.sort(key=lambda x: ("size", "cost", "files").index(x["key"]))
    return {"kind": "hero", "key": f"grew-{window}", "label": "Over time", "value": _gb(r["gb"]), "unit": _in_words(r), "range": "size", "ranges": ranges}


def _behind(r: dict[str, Any], window: int) -> dict[str, Any]:
    panel: dict[str, Any] = {"kind": "figures", "key": "behind", "title": "What is behind it"}
    grew_dollars = (r["dollars"] or 0) >= G.LEAST_DOLLARS
    if r["gb"] < G.LEAST_GB and not grew_dollars:
        return {**panel, "rows": [{"label": f"It did not grow in these {window} days.", "tone": "ok",
                                   **({"line": "Pick 90 days to look further back."} if window != G.WINDOWS[-1] else {})}]}

    def figure(gb: float | None, dollars: float | None) -> str:
        return (_gb(gb) if gb is not None else "same size") + (f" · {_usd(dollars)}" if dollars is not None else "")

    total = {"label": "Together", "line": "Dollars are per month, for storage only, at list prices.", "figure": figure(r["gb"], r["dollars"])}
    if r["parts"] is None:
        return {**panel, "rows": [{"label": "Not known", "figure": figure(r["gb"], r["dollars"]),
                                   "line": "Files in use, earlier versions or unfinished uploads: without the report S3 gives only the sum."}, total]}
    files = {G.NEW: "More files than before.", G.BIGGER: "About as many files as before, so the files got bigger."}.get(
        r["kind"], "The current files: the ones people and programs see in the bucket.")
    if r["files"] is None:
        files += " S3's report does not count files, so Tidewater cannot say if they are new or bigger."
    if r["parts"][G.FILES]["gb"] < 0:
        files = "Files were removed, or became earlier versions."
    words = {G.FILES: files, G.OLD: "Copies S3 keeps when a file is replaced or deleted.",
             G.UPLOADS: "Parts of uploads that stopped half way. No list of files shows them.",
             G.CLASS: f"{OV.size_text(r['parts'][G.CLASS]['gb'])} moved to Standard. Same size, higher price."}
    shown = [k for k in G.PARTS if abs(r["parts"][k]["gb"]) >= G.LEAST_GB or abs(r["parts"][k]["dollars"] or 0) >= G.LEAST_DOLLARS]
    amount = "gb" if any(r["parts"][k]["dollars"] is None for k in shown) else "dollars"
    shown.sort(key=lambda k: -r["parts"][k][amount])
    up = sum(max(0.0, r["parts"][k][amount]) for k in shown)
    lines = [{"label": PART_LABELS[k], "line": words[k],
              "figure": figure(None if k == G.CLASS else r["parts"][k]["gb"], r["parts"][k]["dollars"]),
              **({"meter": {"value": round(max(0.0, r["parts"][k][amount]), 5), "of": round(up, 5)}} if up > 0 else {})} for k in shown]
    return {**panel, "rows": [*lines, total]}


def _report_plan(tool: Any) -> dict[str, Any] | None:
    """The plan that turns the free daily report on, where this install offers it and has somewhere to write it."""
    region = LENS.lens_region(tool.s)
    if not tool._offers("storage-report", region) or not tool.s.access_log_buckets.get(region):
        return None
    return P.action("report", "See the plan to turn it on", plan={"type": "s3_bucket", "action": "lens", "on": True, "refusal": "plain"},
                    undo="You can turn it off again at any time.")


def _why_not(tool: Any, window: int) -> dict[str, Any]:
    hidden = {} if getattr(tool.aws, "hidden_cost", None) else tool._hidden([]) or {}
    note: dict[str, Any] = {"kind": "note", "key": "unknown", "tone": "attention", "title": "The reason is not known yet",
                            "line": f"Tidewater saves the amount of earlier versions and unfinished uploads each night. The reason shows after "
                                    f"{window} days. The size and the price below are right."}
    if hidden.get("off") or hidden.get("gone") or hidden.get("waiting"):
        note.update(tone="broken", title="The reason is not known now",
                    line="S3's free daily report is " + ("not here yet" if hidden.get("waiting") else "turned off")
                         + ". It says how much is earlier versions and unfinished uploads. The size and the price below are right.")
        plan = None if not tool.s.storage_lens_report else _report_plan(tool)
        if plan:
            note["button"] = {"label": plan["label"], "action": plan, "primary": True}
    return note


def _helps(tool: Any, r: dict[str, Any], name: str, unknown: bool) -> dict[str, Any]:
    panel: dict[str, Any] = {"kind": "figures", "key": "helps", "title": "What helps"}
    if unknown:
        return {**panel, "rows": [{"label": "Wait for the report", "line": "Then this card says what helps."}]}
    parts = r["parts"] or {}
    card = f"/v1/pages/buckets/{quote(name, safe='')}"
    # Storage and not Clean up: the console does not close a card for the tab it was opened on.
    storage = {"label": "Open Storage", "open": f"{card}/storage"}
    old, uploads = CLEANUP.rule_days(r["entry"], tool.s)

    def up_to(k: str, words: str) -> str:
        dollars = parts[k]["dollars"]
        return f" {words} {OV.money(dollars)} a month" if dollars and dollars >= G.LEAST_DOLLARS else ""

    def saves(k: str) -> str:
        said = up_to(k, "It could save up to")
        return f"{said} of this growth." if said else ""

    help_ = {
        G.OLD: ({"label": "Ask the owner about earlier versions", "button": {"label": "Who can open it", "open": f"{card}/access"},
                 "line": f"They are removed after {day_words(old)} already. So many in {day_words(old)} means the same files are saved again and again."}
                if old is not None and old <= tool.s.old_version_days else
                {"label": "Remove earlier versions sooner", "button": storage,
                 "line": f"They are kept {'forever' if old is None else day_words(old)} now.{saves(G.OLD)}"}),
        G.UPLOADS: {"label": "Clear unfinished uploads", "button": storage,
                    "line": ("No rule clears them now." if uploads is None else f"A rule removes them after {day_words(uploads)}.") + saves(G.UPLOADS)},
        G.FILES: {"label": "Decide how long files stay", "button": storage,
                  "line": "Set a day after which files move to cheaper storage or are deleted. If the files are needed, there is nothing to do."},
    }
    if parts:
        moved = up_to(G.CLASS, "If no one opens those files often, moving them back saves up to")
        help_[G.CLASS] = {"label": "Look at the storage class", "button": storage,
                          "line": f"{OV.size_text(parts[G.CLASS]['gb'])} went to Standard from a cheaper storage class.{moved + '.' if moved else ''}"}
    up = [k for k in parts if parts[k]["gb"] >= G.LEAST_GB]
    up.sort(key=lambda k: -(parts[k]["dollars"] if parts[k]["dollars"] is not None else parts[k]["gb"]))
    return {**panel, "rows": [help_[k] for k in up] or [{"label": "Nothing to do.", "tone": "ok"}]}


def _cannot(owner: Any) -> dict[str, Any]:
    return {"kind": "figures", "key": "cannot", "title": "What S3 cannot tell", "rows": [
        {"label": "Which folder or which files grew", "line": "S3 measures a whole bucket."},
        {"label": "Who or which program put them there", "line": "S3 gives the size, but not who added the files."},
        {"label": "Whether you still need them", "line": f"The person responsible for the bucket may know: {owner}." if isinstance(owner, str) and owner else "The person responsible for the bucket may know."}]}


def _table(r: dict[str, Any], days: dict[str, list[Any]]) -> dict[str, Any]:
    span = (date.fromisoformat(r["now"]) - date.fromisoformat(r["then"])).days
    at = sorted({round(span * i / STEPS) for i in range(STEPS + 1)})
    lines = []
    for back in at:
        row = days.get(HISTORY._shift(r["now"], -back)) or [None] * 3
        cells = {"day": _day(HISTORY._shift(r["now"], -back)), **({"size": OV.size_text(row[0])} if row[0] is not None else {}),
                 **({"cost": OV.money(row[2])} if row[2] is not None else {}), **({"files": f"{row[1]:,.0f}"} if row[1] is not None else {})}
        lines.append({"label": cells["day"], "line": " · ".join(cells[k] for k in ("size", "cost", "files") if k in cells) or "Not known", "cells": cells})
    return {"kind": "figures", "key": "days", "title": "The same as a table", "look": "columns", "rows": lines,
            "columns": [{"key": "day", "label": "Day"}, {"key": "size", "label": "Size", "mono": True},
                        {"key": "cost", "label": "A month", "mono": True}, {"key": "files", "label": "Files", "mono": True}]}


# ------------------------------------------------------------ the list for Costs

def for_costs(tool: Any, days: str = "") -> dict[str, Any]:
    """GET /v1/grew: the buckets whose storage costs more than some days ago, the most first. Dollars are strings, as in /v1/unused."""
    window = int(days) if days in map(str, G.WINDOWS) else G.WINDOWS[0]
    last, _ = tool._last()
    buckets = CLEANUP._buckets(tool)
    st = (tool.state.stats() or {}).get("stats") or {}
    hist = tool._daily_history(st, buckets)
    seen = rows(tool, window, buckets, hist)
    out: dict[str, Any] = {"from": UNUSED.FROM, "state": "ok", "words": "", "days": window, "up_to": max((r["now"] for r in seen), default=None),
                           "buckets": len(buckets), "grew": 0, "amount": "0.00", "not_needed": "0.00", "things": []}
    if not seen:
        return {**out, "state": "never", "words": "S3 has not measured its buckets on two different days yet. It measures them once a day."}
    mark = (last or {}).get("account")
    more = sorted((r for r in seen if (r["dollars"] or 0) >= G.LEAST_DOLLARS), key=lambda r: (-r["dollars"], r["bucket"]))
    waste = sum(max(0.0, r["parts"][k]["dollars"] or 0) for r in more if r["parts"] for k in (G.OLD, G.UPLOADS))
    late = _late(tool, buckets, hist)
    things = []
    for r in more[:UNUSED.MAX_THINGS]:
        parts = r["parts"] or {}
        things.append({
            "id": f"{UNUSED.FROM}:{r['bucket']}", "name": r["bucket"], "region": r["region"] or None, "owner": UNUSED._owner(r["entry"]),
            "amount": UNUSED.amount(r["dollars"]), "gb": round(r["gb"], 3), "percent": None if r["percent"] is None else round(r["percent"], 1),
            "kind": r["kind"], "kind_words": KIND_LABELS[r["kind"]], "why": says(tool, r, "dollars"),
            "parts": [{"kind": k, "label": PART_LABELS[k], "gb": 0 if k == G.CLASS else round(p["gb"], 3), "dollars": None if p["dollars"] is None else round(p["dollars"], 4)}
                      for k, p in parts.items() if abs(p["gb"]) >= G.LEAST_GB or abs(p["dollars"] or 0) >= G.LEAST_DOLLARS],
            "since": r["then"], "up_to": r["now"], "late": r["region"] in late,
            "open": f"{why_page(r['bucket'])}?days={window}", "url": f"/p/{tool.s.plugin_id}/{tool.s.plugin_id}?open={quote(r['bucket'], safe='')}"})
    return {**out, "grew": len(more), "amount": UNUSED.amount(sum(r["dollars"] for r in more)), "not_needed": UNUSED.amount(waste),
            "things": things, **({"account": mark} if isinstance(mark, str) else {})}
