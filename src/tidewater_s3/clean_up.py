"""The Clean up tab: what costs money for nothing, the dearest first, and the buckets without the rule that keeps it so.

One page: the list (old versions, unfinished uploads, buckets nobody opened, empty buckets), and under it the card with the buckets
that grew most (grew.py) and a card with the rule every bucket should have, whose buckets open there. "clean-up-rule", where the rule was a page of its own, is the same page
with that card open. It is made from what is kept: the nightly check, S3's daily report, the storage numbers and the
access-log counts. Opening it asks AWS nothing, but for Try again, which reads the daily report or the storage numbers once more.

Check again on the card has the packaged service run its nightly check now; that reads AWS and changes nothing there.

Nothing here changes a bucket. A button opens a form or a plan that is there already (storage, empty, delete, change), so
the plan's own rules hold: who may ask, what it says, and the bucket's name typed back. What is under way is kept in one
small file, clean-up.json: which clearing a plan started, on which day, and the days the rule had before.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from typing import Any
from urllib.parse import quote, urlencode

from tidewater_toolkit import pages as P

from . import door as DOOR
from . import forgotten as FORGOTTEN
from . import grew as GREW
from . import history as HISTORY
from . import lens as LENS
from . import lifecycle as LIFECYCLE
from . import not_in_use as UNUSED
from . import overview as OV
from . import prices as PRICES
from . import tips as TIPS
from .keep import write_whole
from .recipe import PlanRefused, day_words
from .state import UNCHECKED

ACTION = "clean-up"
PAGE, RULE_PAGE = "/v1/pages/clean-up", "/v1/pages/clean-up-rule"
FORM = "/v1/forms/s3_bucket_clean_up"
TITLE, RULE_TITLE = "Clean up", "Rule to keep it clean"
FILE = "clean-up.json"
ROWS = 10                   # a page of either list
# The card's own words in the address. Its filter goes by the list's word, "show": the console keeps that one from the first press.
RULE_Q, RULE_AT = "rule_q", "rule_page"
RULE_SHOWS = {"off": "Not the same", "none": "No rule", "own": "Other days", "same": "The same"}
GOING_DAYS = 14             # a clearing that a plan started is shown as under way for this long at most
AGAIN_SECONDS = 60          # Try again and Check again ask AWS at most once in this time
OLD, UPLOADS, IDLE, EMPTY, MOVE = "old", "uploads", "idle", "empty", "move"
LABELS = {OLD: "Earlier versions", UPLOADS: "Unfinished uploads", IDLE: "Unused bucket", EMPTY: "Empty bucket"}
TONES = {OLD: "attention", UPLOADS: "attention", IDLE: "idle", EMPTY: "idle"}
REPORT = {OLD: "old_versions", UPLOADS: "unfinished_uploads"}
LONGER = 30                 # the second choice of days for old versions and unfinished uploads
SEARCH_MAX = 200
SEARCH = "Search by bucket, owner or region"
INTRO = ("Storage you pay for but may not need. You always see what will be deleted first. If it can’t be brought back, you type "
         "the bucket’s name to confirm.")
FIRST = "Waiting for the first daily check"
FILLS_IN = "Nothing to clean up yet. This list fills in after the first daily check."
RULE_INTRO = ("Each bucket should have a rule in AWS that clears earlier versions and unfinished uploads by itself. Then the list "
              "stays short.")
RULE_HELP = ("New buckets get this rule by themselves. A bucket that is there already changes only when you say yes to its plan. "
             "You can change the days in Settings > S3 > Rules for every bucket.")
# The checks that can be off: what each would find, and what turning it on takes.
REPORT_OFF = ("Old versions and unfinished uploads:", "Turn on S3’s free daily report to see them.")
READS_OFF = ("Unused buckets:", "Tidewater can find them if it may read each bucket’s access log, AWS’s list of who opened files. It’s off now.")
# Without a log bucket neither check can run, and nothing on a page makes one: this line alone, no box and nothing "on its way".
NO_LOG_BUCKET = "Tidewater can’t look for old versions, unfinished uploads or unused buckets yet."
WAITING_TITLE = "Still waiting for S3"
WAITING = "Old versions and unfinished uploads show after S3’s first daily report, within 48 hours of setup."
NOTHING_KNOWN = "Nothing to clean up in what Tidewater can check. It looks again tonight."
OLD_SIZES = {False: None, True: ("Some numbers are old", "broken")}
CLEAR_LABEL = "Save and clear uploads"
CHANGED = "This has changed since the page was opened. Open Clean up again."


# ------------------------------------------------------------ the days of a bucket's rule

def _whole(x: Any) -> int | None:
    return x if isinstance(x, int) and not isinstance(x, bool) and x > 0 else None


def _rules(lifecycle: Any) -> list[dict[str, Any]]:
    """The rules that are on and cover the whole bucket: one for a folder leaves the rest as it is."""
    return [r for r in LIFECYCLE.rules_in(lifecycle).values()
            if r.get("status", "Enabled") == "Enabled" and LIFECYCLE.scope(r) == "all files"]


def days_of(lifecycle: Any) -> tuple[int | None, int | None]:
    """(days old versions are kept, days unfinished uploads stay) by these rules; None: nothing clears them."""
    def least(key: str) -> int | None:
        return min((d for r in _rules(lifecycle) if (d := _whole(r.get(key)))), default=None)
    return least("old_version_days"), least("unfinished_upload_days")


def rule_days(entry: dict[str, Any], settings: Any) -> tuple[int | None, int | None]:
    """The same for a bucket of the last check: from its rules where they are not as set up, else as it was set up."""
    for d in entry.get("differences") or []:
        if isinstance(d, dict) and d.get("setting") == "lifecycle":
            return days_of(d.get("found"))
    return (_whole(entry.get("old_version_days")) or settings.old_version_days,
            _whole(entry.get("upload_days")) or settings.unfinished_upload_days)


def _longer(days: int | None, than: int) -> bool:
    return days is None or days > than


def _kept(days: int | None) -> str:
    return "forever" if days is None else day_words(days)


# ------------------------------------------------------------ what a plan started

def started(state: Any) -> dict[str, dict[str, Any]]:
    """{bucket: {old|uploads|move: {since, was?}}}; a damaged file reads as nothing kept."""
    try:
        doc = json.loads((state.folder / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        # The docstring: nothing kept. The list then shows the bucket as one nothing was started for.
        return {}
    out: dict[str, dict[str, Any]] = {}
    for name, kinds in (doc.items() if isinstance(doc, dict) else ()):
        good = {k: v for k, v in kinds.items() if k in (OLD, UPLOADS, MOVE) and isinstance(v, dict)
                and FORGOTTEN.is_day(v.get("since"))} if isinstance(kinds, dict) else {}
        if good:
            out[name] = good
    return out


def _going(mark: Any, today: date) -> bool:
    return isinstance(mark, dict) and 0 <= (today - date.fromisoformat(mark["since"])).days <= GOING_DAYS


def note_apply(state: Any, plan: Any, today: date) -> None:
    """After a plan was made: keep what it set S3 to clear or move, and forget what it stopped. Called with the state held."""
    doc = started(state)
    before = json.dumps(doc, sort_keys=True)
    mine = doc.pop(plan.bucket, {})
    if plan.action in ("delete", "empty"):
        mine = {}
    elif any(c.operation == "PutBucketLifecycleConfiguration" for c in plan.calls) and plan.action != "create":
        was, now = (plan.before or {}).get("lifecycle"), plan.expected.get("lifecycle")
        for kind, had, has in zip((OLD, UPLOADS), days_of(was), days_of(now)):
            if has is not None and _longer(had, has):
                mine[kind] = {"since": today.isoformat(), "was": had}
            elif had != has:
                mine.pop(kind, None)
        moved, moves = (any(r.get("transitions") for r in _rules(x)) for x in (was, now))
        if moves and not moved:
            mine[MOVE] = {"since": today.isoformat()}
        elif not moves:
            mine.pop(MOVE, None)
    if mine:
        doc[plan.bucket] = mine
    doc = {n: left for n, kinds in doc.items() if (left := {k: v for k, v in kinds.items() if _going(v, today)})}
    if json.dumps(doc, sort_keys=True) != before:
        write_whole(state.folder / FILE, json.dumps(doc, sort_keys=True))


# ------------------------------------------------------------ the things to clean up

def _hidden(tool: Any, names: list[str]) -> dict[str, dict[str, Any]]:
    """{bucket: {old_versions: {gb, dollars}, unfinished_uploads: ...}} from S3's daily report."""
    maker = getattr(tool.aws, "hidden_cost", None)
    if maker:
        return {n: maker([n]) for n in names}
    if not tool.s.storage_lens_report:
        return {}
    per = (tool.state.lens().get("report") or {}).get("per_bucket") or {}
    return {n: LENS.totals({n: per[n]}) for n in names if isinstance(per.get(n), dict)}


def _less(total: float | None, *parts: Any) -> float | None:
    """What is left of a size or a price; None stays not known."""
    if total is None or any(p is None for p in parts):
        return None
    return max(0.0, total - sum(parts))


def _today(tool: Any) -> date:
    return datetime.fromtimestamp(tool.clock(), timezone.utc).date()


def _buckets(tool: Any) -> list[dict[str, Any]]:
    """The managed buckets of the last check, each once. High-speed ones have no versions, no access logs and no such rule."""
    last, _ = tool._last()
    found = ((last or {}).get("result") or {}).get("buckets") or []
    kept = {b["bucket"]: b for b in found if isinstance(b, dict) and isinstance(b.get("bucket"), str) and b["bucket"].strip()}
    return [b for b in kept.values() if b.get("status") != "missing" and b.get("kind") != "express"]


def _owners(tool: Any) -> dict[str, str]:
    return tool._owner_names()


def _who(entry: dict[str, Any], owners: dict[str, str]) -> str:
    owner = entry.get("owner") if isinstance(entry.get("owner"), str) else ""
    return " · ".join(x for x in (owners.get(owner, owner), entry.get("region")) if isinstance(x, str) and x)


def things(tool: Any) -> dict[str, Any]:
    """{rows, buckets, no_logs, off, waiting, missing, history}: every thing on the list, the highest monthly price first; whether there
    is no log bucket, so that neither check can run; the checks that are off; and in words what S3 still has to send and what else is
    not known.
    A row: {bucket, kind, state: ""|going|kept, gb, cost, save, says, cannot, stop?, region, who}."""
    s, today = tool.s, _today(tool)
    buckets, owners, marks = _buckets(tool), _owners(tool), started(tool.state)
    names = [b["bucket"] for b in buckets]
    hidden = _hidden(tool, names)
    st = (tool.state.stats() or {}).get("stats") or {}
    hist = tool._daily_history(st, buckets)
    sizes = FORGOTTEN.sizes_from(hist)
    forgotten = tool.forgotten(buckets, hist, datetime.fromtimestamp(tool.clock(), timezone.utc))
    unopened = {r["bucket"]: r for r in (forgotten or {}).get("rows", []) if r["state"] in ("forgotten", FORGOTTEN.NOT_SURE)}
    maker = getattr(tool.aws, "empty_buckets", None)
    nothing_in = set(maker(names)) if maker else tool._empty_buckets(st)[0]
    rows: list[dict[str, Any]] = []
    for b in buckets:
        name = b["bucket"]
        if b.get("status") == "unreadable":      # its tags are gone, so any plan for it would be refused
            continue
        region = b.get("region") if isinstance(b.get("region"), str) else ""
        base = {"bucket": name, "region": region, "who": _who(b, owners), "state": "", "save": None, "cannot": ""}
        gb, dollars = sizes.get(name, (None, None))
        mark = {k: v for k, v in marks.get(name, {}).items() if _going(v, today)}
        if b.get("emptying"):
            rows.append({**base, "kind": IDLE if name in unopened else EMPTY, "state": "going", "gb": gb, "cost": dollars, "stop": EMPTY,
                         "says": f"S3 is emptying it. It started on {b['emptying']} and takes a few days."})
            continue
        keep = UNUSED.KEEP_TAG in (b.get("tags") or {})
        mine = hidden.get(name) or {}
        parts = {k: mine.get(REPORT[k]) or {"gb": 0.0, "dollars": 0.0} for k in REPORT}
        for kind, days, default in zip((OLD, UPLOADS), rule_days(b, s), (s.old_version_days, s.unfinished_upload_days)):
            part = parts[kind]
            if not part["gb"] or not (kind in mark or _longer(days, default)):
                continue
            row = {**base, "kind": kind, "gb": part["gb"], "cost": part["dollars"], "save": part["dollars"]}
            if kind in mark:
                was = mark[kind].get("was")
                row |= {"state": "going", "says": f"S3 is clearing it. It started on {mark[kind]['since']} and takes a few days.",
                        **({"stop": kind} if _whole(was) else {"cannot": "To stop it, change the days on the bucket's Storage card."})}
            elif kind == OLD:
                row |= {"says": f"S3 removes earlier versions after {day_words(default)}. Now they are kept {_kept(days)}.",
                        "cannot": "What is removed cannot be brought back."}
            else:
                row |= {"says": (f"S3 clears uploads that were never finished, after {day_words(default)}. Now they stay {_kept(days)}. "
                                 "No list of files shows them."), "cannot": "A cleared upload has to start again."}
            rows.append(row)
        if name in nothing_in:
            rows.append({**base, "kind": EMPTY, "gb": 0.0, "cost": 0.0, "save": 0.0, **_kept_or(keep, {
                "says": "The bucket is deleted. It costs nothing, it is only in the way.",
                "cannot": "Cannot be undone, and anyone can take the name."})})
        elif MOVE in mark or name in unopened:
            rows.append(_idle(tool, b, base, mark, unopened.get(name), parts, (gb, dollars), keep, st))
    rows.sort(key=lambda r: (r["cost"] is None, -(r["cost"] or 0), r["bucket"], r["kind"]))
    no_logs = not any(s.access_log_buckets.values())
    return {"rows": rows, "buckets": len(buckets), "no_logs": no_logs, "off": [] if no_logs else _off(tool, buckets, forgotten),
            "waiting": "" if no_logs else _waiting(tool, buckets), "missing": _missing(tool, buckets, None if no_logs else forgotten),
            "history": hist}


def _all_known(doc: dict[str, Any]) -> bool:
    """Whether every check could look, so that an empty list means there is nothing."""
    return not (doc["no_logs"] or doc["off"] or doc["waiting"] or doc["missing"])


def _kept_or(keep: bool, words: dict[str, Any]) -> dict[str, Any]:
    return {"state": "kept", "says": "Kept on purpose. It is not counted here or in Costs."} if keep else words


def _idle(tool: Any, b: dict[str, Any], base: dict[str, Any], mark: dict[str, Any], seen: dict[str, Any] | None,
          parts: dict[str, Any], size: tuple[Any, Any], keep: bool, st: dict[str, Any]) -> dict[str, Any]:
    """A bucket nobody opened. Its old versions and unfinished uploads are taken off its size, so nothing counts twice."""
    gone = [parts[k] for k in REPORT]
    row = {**base, "kind": IDLE, "gb": _less(size[0], *(p["gb"] for p in gone)), "cost": _less(size[1], *(p["dollars"] for p in gone))}
    if MOVE in mark:
        return {**row, "state": "going", "stop": MOVE,
                "says": f"S3 is moving the files. It started on {mark[MOVE]['since']} and works once a day."}
    if keep:
        return {**row, **_kept_or(True, {})}
    says = f"{seen['line']}." if seen else ""
    if b.get("transitions"):
        says += " Its files move to cheaper storage already."
        cannot = ""
    else:
        says += " Files move to cheaper storage. Nothing is deleted."
        cannot = "Moved files stay there, and opening them costs a little."
        standard = ((st.get("per_bucket") or {}).get(b["bucket"]) or {}).get("standard_gb")
        now, then = (PRICES.rate(base["region"], t, tool.s.storage_prices) for t in ("StandardStorage", "StandardIAStorage"))
        files = _less(standard if isinstance(standard, (int, float)) else None, *(p["gb"] for p in gone))
        if files is not None and now is not None and then is not None:
            row["save"] = files * max(0.0, now - then)
    return {**row, "says": says, "cannot": cannot}


def _off(tool: Any, buckets: list[dict[str, Any]], forgotten: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The checks that are off, a row each. No button: the console has no page where either is turned on."""
    hidden = tool._hidden(buckets) or {}
    found = []
    if hidden.get("off") or hidden.get("gone"):
        why = f" {hidden['off'].rstrip('.')}." if hidden.get("off") else ""
        found.append((REPORT_OFF[0], REPORT_OFF[1] + why))
    if forgotten is None:
        found.append(READS_OFF)
    return [{"label": label, "line": line, "tone": "attention"} for label, line in found]


def _off_title(n: int) -> str:
    return "One check is off" if n == 1 else "Two checks are off"


def _waiting(tool: Any, buckets: list[dict[str, Any]]) -> str:
    """What to say while S3's daily report is on and none has come yet, with why the last try failed; "" otherwise."""
    if not (tool._hidden(buckets) or {}).get("waiting"):
        return ""
    problem = tool.state.lens().get("problem")
    return WAITING + (f" Last try: {str(problem).rstrip('.')}." if problem else "")


def _missing(tool: Any, buckets: list[dict[str, Any]], forgotten: dict[str, Any] | None) -> list[str]:
    """What the checks that are on cannot say now, one plain sentence each."""
    out = []
    hidden = tool._hidden(buckets) or {}
    if hidden.get("cut"):
        out.append("Only part of S3's daily report was read, so some earlier versions and unfinished uploads may be missing here.")
    if forgotten and forgotten["value"] is None and buckets:
        out.append(f"Unused buckets are not known yet. {forgotten['line'].rstrip('.')}.")
    left = sum(1 for b in buckets if b.get("status") == "unreadable")
    if left:
        out.append(f"{OV.plural(left, 'bucket')} left out: the tags no longer say how it was set up. Adopt it again to repair them.")
    return out


# ------------------------------------------------------------ both lists: search, chips and pages

def _asked(query: dict[str, str], choices: list[str], default: str) -> tuple[str, str, int]:
    q = " ".join(str(query.get("q") or "").split())[:SEARCH_MAX]
    show = query.get("show") if query.get("show") in choices else default
    return q, show, _page_no(query.get("page"))


def _page_no(sent: Any) -> int:
    text = str(sent or "")
    return int(text) if text.isascii() and text.isdigit() and len(text) < 8 else 1


def _found(rows: list[dict[str, Any]], q: str) -> list[dict[str, Any]]:
    words = q.lower().split()
    return [r for r in rows if all(w in f"{r['bucket']} {r['who']}".lower() for w in words)] if words else rows


def _long(source: str, title: str, rows: list[Any], q: str, at: int, total: int, show: str,
          choices: list[tuple[str, str, int]]) -> tuple[list[Any], dict[str, Any]]:
    """One page of rows, and the contract's "long" part with its pager and round buttons."""
    pages = max(1, -(-len(rows) // ROWS))
    at = min(max(1, at), pages)
    part = rows[(at - 1) * ROWS:at * ROWS]
    first = (at - 1) * ROWS + 1 if part else 0
    return part, {
        "source": source, "title": title, "q": q, "matched": len(rows), "total": total,
        "pager": {"page": at, "pages": pages, "ask": "page", "from": first, "to": first + len(part) - 1 if part else 0,
                  "total": len(rows), "previous": at > 1, "next": at < pages, "previous_label": "Previous", "next_label": "Next"},
        "pick": {"key": "show", "label": "Show", "as": "chips", "value": show,
                 "choices": [{"value": v, "label": label, "count": n} for v, label, n in choices]}}


def _tile(key: str, label: str, value: str, unit: str | None, line: str) -> dict[str, Any]:
    return {"kind": "tile", "key": key, "label": label, "value": value, **({"unit": unit} if unit else {}), "line": line}


def _none_yet(tool: Any) -> str:
    """Why there is no bucket to speak of, in the Buckets list's words; "" when there is one."""
    last, _ = tool._last()
    words = tool._empty_notice(last)
    if words:
        return f"{words['title'].rstrip('.')}. {words['line']}"
    return "No buckets yet. Make one with New bucket. It gets this rule from the start."


# ------------------------------------------------------------ the list: what can be cleaned up

def _row_button(r: dict[str, Any]) -> dict[str, Any] | None:
    name, kind = r["bucket"], r["kind"]
    if r["state"] == "kept":
        return P.action("show-again", "Show again", plan=body_for(name, kind, "show"), undo="Keep it on purpose again at any time.")
    if r["state"] == "going":
        return P.action("stop", "Stop", plan=body_for(name, r["stop"], "stop"),
                        undo="Start it again at any time.") if r.get("stop") else None
    return P.action("plan", "Plan it", form=f"{FORM}?bucket={quote(name, safe='')}&kind={kind}")


def body_for(bucket: str, kind: str, pick: str) -> dict[str, Any]:
    """The body of POST /v1/plan for one answer; the service reads the rest from what is kept (as_plan)."""
    return {"type": "s3_bucket", "action": ACTION, "bucket": bucket, "refusal": "plain", "fields": {"clean": kind, "pick": pick}}


def _late(tool: Any) -> tuple[int, str] | None:
    """(days, day) of S3's newest daily report when it is late; None when it is fresh or there is none."""
    if getattr(tool.aws, "hidden_cost", None) or not tool.s.storage_lens_report:
        return None
    day = (tool.state.lens().get("report") or {}).get("day")
    if not HISTORY._is_day(day):
        return None
    old = (_today(tool) - date.fromisoformat(day)).days
    return (old, day) if old > OV.LENS_LATE_DAYS else None


def _read_again(tool: Any) -> None:
    if tool.clock() - getattr(tool, "_clean_up_read", float("-inf")) >= AGAIN_SECONDS:
        tool._clean_up_read = tool.clock()
        tool._read_lens()


def _check_again(tool: Any) -> None:
    """The packaged service's own nightly check, now. One that runs or waits to start already is enough."""
    if not _checks_now(tool) and tool.clock() - getattr(tool, "_clean_up_check", float("-inf")) >= AGAIN_SECONDS:
        tool._clean_up_check = tool.clock()
        tool.nightly.now()


def _checks_now(tool: Any) -> bool:
    return tool.state.checking() or bool(tool.nightly is not None and tool.nightly.asked)


def _may_check(tool: Any) -> bool:
    """Whether a check can be started here: where the service runs its own and is connected."""
    return tool.nightly is not None and not DOOR.is_off() and tool.nightly.ready()


def _head(tool: Any, person: Any, check: tuple[str, str] | None) -> dict[str, Any]:
    """The tabs' own pills (what needs a person, how fresh it is), with this page's word in place of the check's."""
    head = {k: v for k, v in tool._tab_head(*tool._tab_inputs(person)).items() if k != "check"}
    if head.get("fresh", {}).get("text") == OV.NOT_READ_YET:
        head["fresh"] = {**head["fresh"], "text": FIRST}
    return {"head": {**head, **({"check": {"text": check[0], "tone": check[1]}} if check else {})}}


def page(tool: Any, query: dict[str, str], person: Any = None, source: str = PAGE) -> dict[str, Any]:
    """The tab. source: the address it was asked at; at the rule's old one its card is open, and again=1 is its Check again."""
    if query.get("again") == "report" or query.get("again") == "1" and source == PAGE:
        _read_again(tool)
    elif query.get("again") == "sizes":
        GREW.read_again(tool)
    elif query.get("again") in ("1", "rule") and _may_check(tool):
        _check_again(tool)
    grew = GREW.asked(query.get("show"))
    rule_show = query["show"] if query.get("show") in RULE_SHOWS else "off" if source == RULE_PAGE and not grew else ""
    doc = things(tool)
    rows = doc["rows"]
    kinds = {k: [r for r in rows if not r["state"] and r["kind"] == k] for k in LABELS}
    still = [r for r in rows if not r["state"]]
    going, kept = ([r for r in rows if r["state"] == x] for x in ("going", "kept"))
    lists = {"all": still, **kinds, **({"going": going} if going else {}), **({"kept": kept} if kept else {})}
    names = {"all": "All", OLD: "Earlier versions", UPLOADS: "Unfinished uploads", IDLE: "Unused buckets", EMPTY: "Empty buckets",
             "going": "Under way", "kept": "Kept on purpose"}
    q, show, at = _asked(query, list(lists), "all")
    part, long = _long(source, "By monthly price, the highest first", _found(lists[show], q), q, at, len(lists[show]), show,
                       [(k, names[k], len(v)) for k, v in lists.items()])
    out = P.list_page(TITLE, [_thing_row(r) for r in part], line=INTRO, empty=_empty_words(tool, doc, rows, q))
    late = _late(tool)
    unread = ("The check did not finish", "broken") if _rule_unread(tool, source) else None
    clean = doc["buckets"] and not rows and _all_known(doc) and not late and not rule_show and not grew
    # The cards' filters take the place of the list's in the address, so the list is on All again: its page only counts there.
    keep = {} if clean else {"q": q, "page": long["pager"]["page"] if show == "all" and long["pager"]["page"] > 1 else ""}
    growth, old_sizes = GREW.part(tool, query, RULE_PAGE if clean else source, grew, keep, doc["history"])
    if clean:
        # This kind of page keeps no filter in the console's address, so the card's button leads to the address that opens it.
        return {**P.summary(TITLE, INTRO, []), **_head(tool, person, unread or OLD_SIZES[bool(old_sizes)] or ("Nothing to clean up", "ok")), "board": [
            *([{"panels": [old_sizes]}] if old_sizes else []),
            {"panels": [{"kind": "note", "key": "none", "card": True, "title": "Nothing to clean up", "line": _nothing(tool)}]},
            *growth, *_rule_part(tool, query, RULE_PAGE, "", keep)]}
    board = [{"panels": [old_sizes]}] if old_sizes else []
    if late:
        board.append({"panels": [{
            "kind": "note", "key": "late", "tone": "broken", "title": f"These sizes and prices are {day_words(late[0])} old",
            "line": f"S3 has not written its daily report since {late[1]}. A plan still reads the bucket itself first, so it "
                    "never goes by an old number.",
            "button": {"label": "Try again", "open": f"{source}?again=report", "in_place": True}}]})
    if doc["no_logs"] and doc["buckets"]:
        board.append({"panels": [{"kind": "note", "key": "no-logs", "title": NO_LOG_BUCKET}]})
    if doc["off"] and doc["buckets"]:
        board.append({"panels": [{"kind": "figures", "key": "off", "title": _off_title(len(doc["off"])), "rows": doc["off"]}]})
    if doc["waiting"] and doc["buckets"]:
        board.append({"panels": [{"kind": "note", "key": "waiting", "tone": "attention", "title": WAITING_TITLE, "line": doc["waiting"]}]})
    if doc["missing"] and doc["buckets"]:
        board.append({"panels": [{"kind": "note", "key": "missing", "tone": "attention", "title": "Not everything is known",
                                  "line": " ".join(doc["missing"])}]})
    if rows:
        costs, saves = ([r[k] for r in still if r[k] is not None] for k in ("cost", "save"))
        unknown = sum(1 for r in still if r["cost"] is None)
        board.append({"panels": [
            _tile("cost", "It costs now", OV.money(sum(costs)), "a month",
                  f"{OV.plural(len(still), 'thing')} in {OV.plural(doc['buckets'], 'bucket')}."
                  + (f" {unknown:,} without a price yet." if unknown else "")),
            _tile("save", "Could save up to", OV.money(sum(saves)), "a month", "An estimate at list prices, not a bill."),
            _tile("going", "Under way", f"{len(going):,}", None,
                  "S3 clears it by itself, once a day." if going else "Nothing is being cleared now.")]})
    out["board"] = board + growth + _rule_part(tool, query, source, rule_show, keep)
    out.update(_head(tool, person, ("The numbers are old", "broken") if late else unread or OLD_SIZES[bool(old_sizes)] or
                     (("Nothing to clean up", "ok") if doc["buckets"] and not still and _all_known(doc) else None)))
    out.update(long=long, noun={"one": "thing", "many": "things"}, search={"placeholder": SEARCH},
               columns=[{"key": "title", "label": "Bucket"}, {"key": "status", "label": "Kind"},
                        {"key": "cost", "label": "Costs a month", "end": True}, {"key": "size", "label": "Size", "end": True},
                        {"key": "save", "label": "Saves up to", "end": True}, {"key": "what", "label": "What would happen"}])
    return out


def _nothing(tool: Any) -> str:
    return (f"No earlier versions kept too long, no unfinished uploads left behind, and no bucket is empty or unopened for "
            f"{day_words(tool.s.forgotten_after_days)}. Tidewater looks again tonight.")


def _empty_words(tool: Any, doc: dict[str, Any], rows: list[Any], q: str) -> str:
    """The words of an empty list. Always two sentences: after a single one the console adds that the list fills in by itself."""
    if not doc["buckets"]:
        return _none_yet(tool)
    if q or rows:
        return "Nothing matches this search. Try other words." if q else "Nothing here. Pick another filter."
    if not _all_known(doc):
        first = not (tool.state.stats() or {}).get("stats")     # no sizes were ever read: the first daily check is still to come
        return FILLS_IN if first else NOTHING_KNOWN
    return f"Nothing to clean up. {_nothing(tool)}"


def _money_cell(dollars: float | None) -> Any:
    return {"text": OV.money(dollars), "sort": dollars} if dollars is not None else "not known yet"


def _thing_row(r: dict[str, Any]) -> dict[str, Any]:
    name = r["bucket"]
    size = "nothing in it" if r["kind"] == EMPTY and not r["gb"] else OV.size_text(r["gb"]) if r["gb"] is not None else "not known yet"
    row = P.row(f"{r['kind']}:{name}", name, LABELS[r["kind"]], "idle" if r["state"] else TONES[r["kind"]],
                open=f"/v1/pages/buckets/{quote(name, safe='')}", action=_row_button(r))
    return {**row, "line": r["who"], "cells": {
        "cost": _money_cell(r["cost"]), "size": {"text": size, "sort": r["gb"]} if r["gb"] is not None else size,
        **({"save": _money_cell(r["save"])} if r["save"] is not None else {}),
        "what": _what(r)}}


def _what(r: dict[str, Any]) -> Any:
    """What would happen, and in red on a line of its own what cannot be undone. Under way there is nothing left to warn of."""
    if r["state"] or not r["cannot"]:
        return " ".join(x for x in (r["says"], r["cannot"]) if x)
    return {"text": r["says"], "warn": r["cannot"]}


# ------------------------------------------------------------ the card: the rule for every bucket

def _rule_now(days: tuple[int | None, int | None], default: tuple[int, int]) -> str:
    if days == default:
        return "The same rule"
    if days == (None, None):
        return "No rule"
    return " · ".join(f"{word}: {_kept(d)}" for word, d, want in zip(("Earlier versions", "Uploads"), days, default) if d != want)


def _rule_means(days: tuple[int | None, int | None], default: tuple[int, int]) -> str:
    if days == default:
        return "Nothing to do."
    if days == (None, None):
        return "Earlier versions and unfinished uploads stay, and cost money, forever."
    return " ".join(f"{word} stay, and cost money, forever." if d is None else
                    f"{word} stay {day_words(abs(d - want))} {'longer' if d > want else 'less'} than in your other buckets."
                    for word, d, want in zip(("Earlier versions", "Unfinished uploads"), days, default) if d != want)


def _rule_buckets(tool: Any) -> dict[str, list[dict[str, Any]]]:
    """{filter: the buckets behind it}: each bucket with the days of its own rule, beside the rule for every bucket."""
    s, owners, default = tool.s, _owners(tool), (tool.s.old_version_days, tool.s.unfinished_upload_days)
    rows = [{"bucket": b["bucket"], "who": _who(b, owners), "days": rule_days(b, s)}
            for b in sorted(_ruled(tool), key=lambda b: b["bucket"])]
    off = [r for r in rows if r["days"] != default]
    return {"off": off, "none": [r for r in off if r["days"] == (None, None)], "own": [r for r in off if r["days"] != (None, None)],
            "same": [r for r in rows if r["days"] == default]}


def _ruled(tool: Any) -> list[dict[str, Any]]:
    return [b for b in _buckets(tool) if not b.get("emptying") and b.get("status") != "unreadable"]


def _rule_unread(tool: Any, source: str) -> dict[str, Any] | None:
    """The note over the card when the last check did not read every rule; None when it did."""
    last, _ = tool._last()
    buckets = _ruled(tool)
    unread = sum(1 for b in buckets if b.get("status") == UNCHECKED)
    if not _buckets(tool) or not (unread or (last or {}).get("error")):
        return None
    now, may_check = _checks_now(tool), _may_check(tool)
    return {
        "kind": "note", "key": "unread", "tone": "broken", "title": "The rules were not all read last time",
        "line": ((f"{OV.plural(len(buckets) - unread, 'bucket')} checked. {unread:,} show what was known before. " if unread else
                 "The last check could not run, so this shows what was known before. ")
                + "Nothing was changed. " + ("Tidewater is checking again now. Open this page again in a few minutes." if now else
                                             "" if may_check else "The next nightly check reads them again.")).rstrip(),
        **({"button": {"label": "Check again", "open": f"{source}?again=rule", "in_place": True, "primary": True}}
           if may_check and not now else {})}


def _address(source: str, **words: Any) -> str:
    asked = urlencode({k: v for k, v in words.items() if v})
    return f"{source}?{asked}" if asked else source


def _rule_part(tool: Any, query: dict[str, str], source: str, show: str, keep: dict[str, Any]) -> list[dict[str, Any]]:
    """The rows under the list: the note when something is wrong, the card with the rule, and its buckets when they are open.
    source: the address its buttons ask. show: the filter that is open, "" when closed. keep: what is asked of the list above."""
    s, lists = tool.s, _rule_buckets(tool)
    default = (s.old_version_days, s.unfinished_upload_days)
    off, every = len(lists["off"]), len(lists["off"]) + len(lists["same"])
    q = " ".join(str(query.get(RULE_Q) or "").split())[:SEARCH_MAX]
    rows: list[dict[str, Any]] = [{"label": label, "figure": day_words(days)} for label, days in (
        ("Earlier versions go after", default[0]), ("Unfinished uploads go after", default[1]),
        ("“Unused” means", s.forgotten_after_days))]
    if every:
        said = (f"{off:,} of {OV.plural(every, 'bucket')} {'does' if off == 1 else 'do'} not have this rule." if off else
                "Every bucket has this rule.")
        n = off or every
        rows.append({"label": said, "tone": "attention" if off else "ok", "button": {
            "label": "Hide the buckets" if show else "See the bucket" if n == 1 else f"See the {n:,} buckets",
            "open": _address(PAGE, **keep) if show else _address(source, **keep, show="off" if off else "same"), "in_place": True}})
    if show and every:
        rows += [{"label": label, "figure": f"{len(lists[k]):,}", **({"note": "Shown"} if k == show else {"button": {
            "label": "Show", "open": _address(source, **keep, show=k, **{RULE_Q: q}), "in_place": True}})} for k, label in RULE_SHOWS.items()]
    unread = _rule_unread(tool, source)
    out = [{"under": True, "panels": [p]} for p in ([unread] if unread else [])]
    out.append({"under": True, "panels": [{"kind": "figures", "key": "rule", "title": RULE_TITLE, "rows": rows,
                                           "line": f"{RULE_INTRO} {RULE_HELP}"}]})
    if show and every:
        out.append({"under": True, "panels": [_rule_list(tool, _found(lists[show], q), q, query, show, default)]})
    return out


def _rule_list(tool: Any, rows: list[dict[str, Any]], q: str, query: dict[str, str], show: str, default: tuple[int, int]) -> dict[str, Any]:
    """The buckets behind one filter, a page of them, with the search and the pages of their own."""
    part, long = _long(PAGE, "", rows, q, _page_no(query.get(RULE_AT)), len(rows), show, [])
    drawn = []
    for r in part:
        same, says = r["days"] == default, f"{_rule_now(r['days'], default)}. {_rule_means(r['days'], default)}"
        drawn.append({
            "label": r["bucket"], "line": " · ".join(x for x in (r["who"], says) if x),
            "tone": "ok" if same else "attention" if r["days"] == (None, None) else "idle",
            "go": {"tab": tool.s.plugin_id, "ask": {"open": r["bucket"]}},
            **({} if same else {"button": {"label": "Plan it", "action": P.action(
                "rule", "Plan it", plan=body_for(r["bucket"], "rule", "default"),
                undo="You can change the days on the bucket's Storage card. What S3 has already removed cannot be brought back.")}})})
    return {"kind": "figures", "key": "rule-buckets", "title": f"{RULE_TITLE}: {RULE_SHOWS[show].lower()}", "rows": drawn,
            "empty": "Nothing matches this search." if q else "No bucket here.",
            "search": {"key": RULE_Q, **({"value": q} if q else {}), "placeholder": SEARCH}, "pager": {**long["pager"], "ask": RULE_AT}}


def rule_page(tool: Any, query: dict[str, str], person: Any = None) -> dict[str, Any]:
    """The address the rule had as a page of its own: the same page as Clean up, with the rule's buckets open."""
    return page(tool, query, person, source=RULE_PAGE)


# ------------------------------------------------------------ the form, and the plan an answer stands for

def _one(tool: Any, bucket: str, kind: str) -> dict[str, Any]:
    """The open row for this bucket and kind, as the list has it now."""
    for r in things(tool)["rows"]:
        if r["bucket"] == bucket and r["kind"] == kind and not r["state"]:
            return r
    raise PlanRefused({"pick": CHANGED})


def _saves(dollars: float | None) -> str:
    return f"Saves up to {OV.money(dollars)} a month." if dollars else ""


def _choices(tool: Any, r: dict[str, Any]) -> list[tuple[str, str, str]]:
    """(answer, label, what it means) for a row, the suggested one first."""
    s = tool.s
    entry = next(b for b in _buckets(tool) if b["bucket"] == r["bucket"])
    keep = ("keep", "Keep it on purpose", "It stays as it is and leaves this list.")
    if r["kind"] in (OLD, UPLOADS):
        i = 0 if r["kind"] == OLD else 1
        days, default = rule_days(entry, s)[i], (s.old_version_days, s.unfinished_upload_days)[i]
        verb = ("Remove", "Clear")[i]
        why = ("More time to bring back a file. It saves less.", "For very large uploads that take weeks.")[i]
        return [("default", f"{verb} after {day_words(default)}", "The same as your rule for every bucket."),
                *([("longer", f"{verb} after {day_words(LONGER)}", why)] if default < LONGER and _longer(days, LONGER) else [])]
    if r["kind"] == EMPTY:
        return [("delete", "Delete the bucket", "It is empty. Its name becomes free for anyone."), keep]
    remove = ("empty", "Remove everything in it", f"{_saves(r['cost'])} What is removed cannot be brought back.".strip())
    if entry.get("transitions"):        # its files move already, and removing them is never the suggested answer
        return [keep, remove]
    return [(MOVE, "Move the files to cheaper storage", f"{_saves(r['save'])} Nothing is deleted.".strip()), remove, keep]


def form(tool: Any, query: dict[str, str]) -> dict[str, Any]:
    """The form behind Plan it: what should happen with one thing on the list. It changes nothing; its answer opens a plan."""
    bucket, kind = query.get("bucket", ""), query.get("kind", "")
    if not bucket:
        raise PlanRefused({"bucket": "name the bucket"})
    if not kind:        # opened without one: the dearest thing of this bucket
        kind = next((r["kind"] for r in things(tool)["rows"] if r["bucket"] == bucket and not r["state"]), "")
    r = _one(tool, bucket, kind)
    found = _choices(tool, r)
    # Drawn as cards, each with its line. A console that does not know cards draws a pull-down, and the line under it follows the
    # answer (the contract's vary), as on Give access.
    field = P.field("pick", "What should happen", "choice", required=True, default=found[0][0], help=found[0][2],
                    choices=[{"value": v, "label": label, "line": why, **({"suggested": True} if n == 0 else {})}
                             for n, (v, label, why) in enumerate(found)])
    field["drawn"] = "cards"
    words = {"label": "What should happen", "placeholder": "", "required": True}
    field["vary"] = {"field": "pick", "values": {v: {**words, "default": v, "help": why} for v, _, why in found}}
    body = body_for(bucket, kind, "")
    body["fields"] = {"clean": kind}
    size = OV.size_text(r["gb"]) if r["gb"] else "nothing in it"
    cost = f"costs {OV.money(r['cost'])} a month" if r["cost"] is not None else "its price is not known yet"
    return P.form(f"Clean up {bucket}", [field], submit_label="See the plan", plan=body,
                  line=f"{LABELS[kind]}: {size}, {cost}. Nothing changes yet. Next you see the plan.")


def as_plan(tool: Any, bucket: str, kind: str, pick: str, other: bool = False) -> tuple[dict[str, Any], dict[str, Any]]:
    """(the plan body this answer stands for, what the plan page says besides). Only plans that are there already.
    other: asked for another account's bucket."""
    if other:
        raise PlanRefused({"account": "Clean up works on this account's own buckets only. "
                                      "Open the bucket's own page to plan the change."})

    def made(action: str, **answers: Any) -> dict[str, Any]:
        return {"type": "s3_bucket", "action": action, "bucket": bucket, "refusal": "plain", "fields": answers}

    if (kind, pick) == ("rule", "default"):
        entry = next((b for b in _buckets(tool) if b["bucket"] == bucket), {})
        sooner = _longer(rule_days(entry, tool.s)[1], tool.s.unfinished_upload_days)
        return made("storage", storage="keep", old_version_days="0", upload_days="0"), {"label": CLEAR_LABEL} if sooner else {}
    if pick == "stop":
        if kind == EMPTY:
            return made("empty", stop="yes"), {}
        mark = started(tool.state).get(bucket, {}).get(kind)
        if kind == MOVE and mark:
            return made("storage", storage="standard"), {"label": "Stop"}
        was = _whole((mark or {}).get("was"))
        if kind in REPORT and was:
            return made("storage", storage="keep", **{"old_version_days" if kind == OLD else "upload_days": str(was)}), {"label": "Stop"}
        raise PlanRefused({"pick": CHANGED})
    if pick == "show" and kind in (IDLE, EMPTY):
        return made("change", remove_tags=[UNUSED.KEEP_TAG]), {"label": "Show again"}
    r = _one(tool, bucket, kind)
    if pick not in [v for v, _, _ in _choices(tool, r)]:
        raise PlanRefused({"pick": "Pick one of the answers in the list."})
    save = [f"It could save up to {OV.money(r['save'])} a month."] if r["save"] else []
    if pick == "keep":
        return made("change", tags={UNUSED.KEEP_TAG: "yes"}), {
            "label": "Keep it", "notes": ["It leaves this list, and the list of unused things in Costs. It stays as it is and costs the same."]}
    if pick == MOVE:
        return made("storage", storage=TIPS.ia_choice(tool.s)[0]), {"label": "Move the files", "notes": save}
    if pick == "empty":
        return made("empty"), {"notes": [f"It could save up to {OV.money(r['cost'])} a month."] if r["cost"] else []}
    if pick == "delete":
        return made("delete"), {}
    days = "0" if pick == "default" else str(LONGER)
    more = {"notes": save if pick == "default" else []}
    if kind == OLD:
        return made("storage", storage="keep", old_version_days=days), more
    return made("storage", storage="keep", upload_days=days), {**more, "label": CLEAR_LABEL}


def back_to(bucket: str, kind: str, pick: str) -> dict[str, Any]:
    """Back from the plan to step 1 with the same answer; nothing for a button that opened straight on its plan."""
    if kind not in LABELS or pick in ("stop", "show"):
        return {}
    return {"back": {"label": "Back", "form": f"{FORM}?bucket={quote(bucket, safe='')}&kind={kind}", "fields": {"pick": pick}}}


def worded(doc: dict[str, Any], more: dict[str, Any], back: dict[str, Any]) -> dict[str, Any]:
    """The plan as the console shows it, with this tab's own button, first line and way back. The plan itself is as it was
    made. A plan that removes files keeps its own button, which says so."""
    if doc.get("status") != "planned":
        return doc
    label = doc.get("confirm_label")
    if more.get("label") and (label is None or not label.startswith("Save and delete")):
        doc = {**doc, "confirm_label": more["label"]}
    return {**doc, "notes": [*more.get("notes", []), *doc.get("notes", [])], **back}
