"""The S3 Overview, problems first.

Top to bottom: what needs somebody (the console draws it, needs_first), four numbers (total size, likely cost, possible saving,
shared outside this account), then Size and cost, Requests, what else is in the account, and Checks and activity. The console
draws the health checks and the recent activity itself, below the board. Each number stands once where the console allows it.

The size chart, the class split, hidden cost, the largest buckets, requests and the timeline come from overview.build; the
forecast, the pop-ups, Health and History from overview_d, which the other tabs use too, so no two places can disagree.
Everything comes from what the tool keeps: opening the page asks AWS nothing. Never a zero for something unknown.
"""

from __future__ import annotations

from datetime import timedelta, timezone
from typing import Any, Callable

from . import history as H
from . import key_health as KEYS
from . import no_steps as NO_STEPS
from . import overview as OV
from . import overview_d as D
from .overview import STALE_HOURS, Counts, Inputs, count, money, parse, plural, zone_word

DRIFTED_SHOWN = 12          # repair plans in the Drifted pop-up
DAY_SUB = "Coloured: busy. Hatched: idle."

Button = Callable[[dict[str, Any]], "dict[str, Any] | None"]


def build(i: Inputs, base: list[dict[str, Any]], history_card: Callable[[str, str], dict[str, Any]], c: Counts,
          tip_button: Button | None = None, forgotten_button: Callable[[str], dict[str, Any] | None] | None = None,
          exposure_button: Button | None = None,
          folded: dict[str, dict[str, list[Any]]] | None = None) -> dict[str, Any]:
    """{board, line, check}: the rows, the header's sub line and its recipe pill (None before a check). base: the board
    overview.build made of the same inputs (an account with buckets). The rest as overview_d's parts take them."""
    p = {x["key"]: x for row in base for x in row["panels"]}
    st = i.stats or {}
    names = [b["bucket"] for b in (i.result or {}).get("buckets", []) if b.get("status") != "missing"]
    ink = D.inks(i.history, c, names)
    missing = {"line": i.stats_problem, "settings": True} if i.stats_problem and c.total_gb is None else None
    f = D.month_cost(i.history, c, folded)
    health = {x["key"]: x for row in D._health(i, c, st, missing) for x in row["panels"]}
    rows: list[dict[str, Any]] = [
        {"panels": [_total(p["size"], i, c), {**_cost(i, c, f, missing), "label": "Likely cost this month"}, p["saving"], _shared(i, exposure_button)]},
        _part("size-and-cost", "Size and cost"),
        {"panels": [_size_chart(p["size"]), _top(p["top"], ink)]},
        {"panels": [p["classes"], _hidden(p["hidden"], i, tip_button)]},
        {"panels": [_files(D._history(history_card))]},
    ]
    if "health-use" in health:
        rows.append({"panels": [_use(health["health-use"])]})     # its title is the part's heading
    else:
        rows.append(_part("requests-part", "Requests"))
    rows.append({"panels": [p["requests"]]})
    if also := _also(i):
        rows.append({"panels": [also]})
    rows += [_part("checks-and-activity", "Checks and activity"),
             {"panels": [_changes(i), _drifted(p["drifted"], i, c, ink, forgotten_button)]},
             {"panels": [_storage(health["health-storage"])]}]
    if "day" in p:
        rows.append({"panels": [{**p["day"], "sub": DAY_SUB}]})
    return {"board": rows, "line": _line(i, c), "check": D.check_pill(i, c)}


def _part(key: str, title: str) -> dict[str, Any]:
    """The heading over a part of the page."""
    return {"panels": [{"kind": "note", "key": key, "title": title}]}


def _line(i: Inputs, c: Counts) -> str:
    """The line under the title. Size and cost stand in the numbers below it."""
    return f"{plural(c.buckets, 'bucket')} in this AWS account." + (f" {OV.checked(i.check_at, i.now, i.tz)}." if i.check_at else "")


def clear(i: Inputs, c: Counts, checks: list[dict[str, Any]], whole: bool) -> str | None:
    """What stands after "Nothing needs you.", or None when it would not be true: every check passed, on a check that read
    every bucket (whole) and is not old."""
    if not (whole and checks and c.buckets and c.ok == c.buckets and i.check_at and all(x["tone"] == "ok" for x in checks)):
        return None
    if i.now - i.check_at > timedelta(hours=STALE_HOURS):
        return None
    at = i.check_at.astimezone(i.tz or timezone.utc)
    return f"All {len(checks)} health checks passed at {at.strftime('%H:%M')} {zone_word(at)}."


# ------------------------------------------------------------------ the four numbers

def _total(hero: dict[str, Any], i: Inputs, c: Counts) -> dict[str, Any]:
    """Total size, with how many files and the growth in 30 days."""
    card: dict[str, Any] = {"kind": "stat", "key": "total", "label": "Total size", "value": hero["value"], "unit": hero["unit"]}
    if "missing" in hero:
        return {**card, "missing": hero["missing"]}
    if hero["value"] is None:
        return {**card, "line": "Measured once S3 reports sizes (daily)"}
    said = []
    files = H.totals(i.history, [c.last_day], only=c.measured, field=1)[0] if c.last_day else None
    if files is not None:
        n, unit = count(files)
        said.append(f"{n} million files" if unit else plural(round(files), "file"))
    grown = next((r["line"] for r in hero["ranges"] if r["key"] == "30d"), None)
    if grown:
        sign = {"+": "up ", "−": "down "}.get(grown[0]) if not grown.startswith("+0%") else None
        said.append(sign + grown[1:] if sign else grown[0].lower() + grown[1:] if said else grown)
    return {**card, "line": ", ".join(said) or "Object count not known yet"}


def _cost(i: Inputs, c: Counts, f: dict[str, Any] | None, missing: dict[str, Any] | None) -> dict[str, Any]:
    """The month's forecast against the budget, as a meter; amber when it goes over."""
    card: dict[str, Any] = {"kind": "stat", "key": "cost", "label": "Est. cost this month"}
    if not f:
        card.update({"missing": missing} if missing else
                    {"line": "Cost not known yet" if c.measured else "Estimated once S3 reports sizes"})
        return card
    line = f"{money(f['spent'])} so far · storage only, at list price" + (f"; {i.prices_note}" if i.prices_note else "")
    card["value"] = money(f["forecast"])
    if i.budget > 0:
        over = round(f["forecast"], 2) > round(i.budget, 2)
        card.update(of=money(i.budget), meter={"value": f["forecast"], "of": round(i.budget, 2),
                                               **({"tone": "attention"} if over else {})})
        if over:
            card["tone"] = "attention"
            line = f"{money(f['forecast'] - i.budget)} over the budget by month end · {line}"
    card["line"] = line
    if f["last_month"] is not None and round(f["forecast"] - f["last_month"], 2):
        diff = f["forecast"] - f["last_month"]
        card["change"] = {"direction": "up" if diff > 0 else "down", "label": f"{money(abs(diff))} on last month"}
    return card


# ------------------------------------------------------------------ checks and activity

def _changes(i: Inputs) -> dict[str, Any]:
    since = i.now - timedelta(hours=24)
    # A change with no readable time is not counted: nobody can say it was today's.
    found = [a for a in i.activity if a.get("kind") == "change" and (t := parse(a.get("at"))) and t > since]
    outside = sum(bool(a.get("outside")) for a in found)
    line = "None" if not found else "All through Tidewater" if not outside else \
        f"{len(found) - outside:,} through Tidewater · {outside:,} outside it"
    return {"kind": "stat", "key": "changes", "label": "Changes · 24 hours", "value": f"{len(found):,}", "line": line}


def _outside(i: Inputs) -> tuple[int, str, list[str]] | None:
    """(how many, of what, the buckets) let in from outside this account, by the last check; None when it is not known.
    Roles and accounts where they all came in by access given here; else the buckets, as a policy written by hand is only
    counted by the check, never kept."""
    rows = (i.exposure or {}).get("rows") or []
    if not rows:
        return None
    let_in = [r["bucket"] for r in rows if any(x["key"] == "own_account" and not x["ok"] for x in r["checks"])]
    entries = {b["bucket"]: b for b in (i.result or {}).get("buckets", [])}
    who: set[str] = set()
    for name in let_in:
        e = entries.get(name) or {}
        f = e.get("exposure") or {}
        given = {str(g).split(" ")[0] for g in e.get("grants") or [] if str(g).startswith("arn:")}
        away = {p for p in given if p.split(":")[4] != i.account}
        by_hand = f.get("public_policy") or f.get("public_acl") or f.get("acl_accounts") or f.get("open_points")
        if by_hand or f.get("other_accounts") != f.get("other_by_grant") or len({p.split(":")[4] for p in away}) != f.get("other_by_grant"):
            return len(let_in), "bucket" if len(let_in) == 1 else "buckets", let_in
        who |= away
    kinds = {"account" if p.endswith(":root") else "role" if ":role/" in p else "user" for p in who}
    word = kinds.pop() if len(kinds) == 1 else "role or account"
    return len(who), word if len(who) == 1 else "roles or accounts" if " " in word else word + "s", let_in


def _shared(i: Inputs, button: Button | None) -> dict[str, Any]:
    """Who outside this account was let in; the pop-up is the Safety score: every bucket's checks and what lowers it."""
    tile: dict[str, Any] = {"kind": "tile", "key": "access", "label": "Shared outside this account"}
    score = D._exposure_tile(i, button)
    found = _outside(i)
    if found is None:
        return {**tile, "line": score["line"]}
    n, word, names = found
    tile.update(value=f"{n:,}")
    if n:
        tile["unit"] = word
        shown = D.code(names[0])
        tile["line"] = shown + (f" and {len(names) - 1} more" if len(names) > 1 else "")
        if n == 1 and len(names) == 1 and word in ("role", "user", "account"):
            entry = next(b for b in (i.result or {})["buckets"] if b["bucket"] == names[0])
            mine = [str(g).split(" ") for g in entry.get("grants") or [] if str(g).startswith("arn:") and str(g).split(":")[4] != i.account]
            if len(mine) == 1 and len(mine[0]) == 3 and mine[0][1] in ("read", "r") and mine[0][2] != "/":
                tile["line"] = f"It may read one folder of {shown}"
    else:
        tile["line"] = "Only this AWS account has access."
    if i.exposure and i.exposure.get("unknown"):
        tile["line"] = f"{tile['line'].rstrip('.')}. Tidewater couldn’t read {plural(len(i.exposure['unknown']), 'bucket')}."
    if "pop" in score:
        tile["pop"] = score["pop"]
    return tile


def _drifted(card: dict[str, Any], i: Inputs, c: Counts, ink: dict[str, str],
             button: Callable[[str], dict[str, Any] | None] | None) -> dict[str, Any]:
    """Buckets that differ from the recipe; the pop-up has each one's repair plan, then the forgotten buckets."""
    tile = {k: v for k, v in card.items() if k != "kind"} | {"kind": "tile", "label": "No longer matches your rules"}
    if c.drifted:
        tile["line"] = f"{len(c.drifted):,} of {plural(c.buckets, 'bucket')} {'differs' if len(c.drifted) == 1 else 'differ'} · {card['line']}"
    forgotten = D._forgotten_tile(i, ink, button)
    known = (i.forgotten or {}).get("value")
    if known:
        tile["line"] += f" · {known:,} forgotten"
    repairs, plans, keys = [], 0, 0
    for b in c.drifted[:DRIFTED_SHOWN]:
        n = len(b.get("differences") or [])
        if KEYS.only(b):
            # Its settings are as set up: a repair plan would have no calls, so the row has no button.
            keys += 1
            repairs.append({"label": D.code(b["bucket"]), "line": "Its KMS key needs a look", "figure": KEYS.SETTING,
                            "tone": "attention"})
            continue
        row: dict[str, Any] = {"label": D.code(b["bucket"]), "figure": plural(n, "setting") if n else "differs", "tone": "attention"}
        if NO_STEPS.none_for(b):
            if n == 1:
                row["figure"] = NO_STEPS.settings(b)[0]     # "Replication": it is no setting that a plan puts back
            repairs.append(row | {"button": NO_STEPS.button(b)})
            continue
        plans += 1
        if i.repair_action:
            row["button"] = {"label": "Repair plan", "action": i.repair_action(b["bucket"])}
        repairs.append(row)
    more = len(c.drifted) - len(repairs)
    words = (["Each plan shows what changes and asks first."] if plans else []) + ([D.KEY_NO_PLAN] if keys else [])
    panel = {"kind": "figures", "key": "repairs", "title": "No longer matches your rules", "rows": repairs,
             "line": (f"{more:,} more on the Buckets tab. " if more else "")
             + (" ".join(words) if repairs else "No bucket differs from how it was set up.")}
    rest = None if i.forgotten_gone else forgotten.get("pop")
    note = {"kind": "note", "key": "forgotten", "over": "Forgotten buckets",
            "title": forgotten["missing"]["line"] if "missing" in forgotten else forgotten["line"]}
    tile["pop"] = {"title": "No longer matches your rules" if i.forgotten_gone else "No longer matches your rules, or forgotten",
                   "value": f"{len(c.drifted):,}", "unit": f"of {plural(c.buckets, 'bucket')}",
                   **({"tone": "attention"} if c.drifted else {}), **({} if i.forgotten_gone else {"aside": note}),
                   "rows": [{"panels": [panel]}, *(rest["rows"] if rest else [])]}
    return tile


def _storage(panel: dict[str, Any]) -> dict[str, Any]:
    """Health of the storage, without the two numbers that stand under Hidden cost."""
    return {**panel, "items": [k for k in panel["items"] if k["key"] not in ("old_versions", "uploads")]}


def _also(i: Inputs) -> dict[str, Any] | None:
    """What else is in the account. Table buckets are not counted here: only their own tab reads them, from AWS."""
    n = sum(b.get("kind") == "express" for b in (i.result or {}).get("buckets", []))
    return {"kind": "figures", "key": "also", "title": "Also in this account", "rows": [
        {"label": "S3 Express One Zone, the fastest class", "figure": plural(n, "bucket")}]} if n else None


# ------------------------------------------------------------------ size and cost, requests

def _size_chart(hero: dict[str, Any]) -> dict[str, Any]:
    """The size over 7, 30 or 90 days. Whether the buckets are as set up is under Needs you and in the health checks.
    `number: false`: the total stands once, in the four numbers at the top; an older console draws `value` here too."""
    return {**{k: v for k, v in hero.items() if k != "status"}, "number": False,
            "ranges": [{**r, "label": r["label"].replace("d", " days")} for r in hero["ranges"]]}


def _files(panel: dict[str, Any]) -> dict[str, Any]:
    """History, with "files" for objects."""
    def said(x: Any) -> Any:
        if isinstance(x, str):
            return x.replace("objects", "files").replace("object", "file").replace("Objects", "Files")
        return [said(v) for v in x] if isinstance(x, list) else {k: v if k in ("key", "pick", "when") else said(v) for k, v in x.items()} \
            if isinstance(x, dict) else x
    out = said(panel)
    out["switches"] = [{**s, "items": [{**k, "label": {"90d": "90 days", "1y": "1 year"}.get(k["key"], k["label"])} for k in s["items"]]}
                       for s in out["switches"]]
    return out


def _use(panel: dict[str, Any]) -> dict[str, Any]:
    """The three request numbers. Downloaded is left out: S3's number is not read, so it had nothing to show."""
    return {**panel, "title": "Requests", "items": [
        {**k, **({"label": "Until the first answer"} if k["key"] == "first_byte" else {})} for k in panel["items"] if k["key"] != "downloaded"]}


def _hidden(panel: dict[str, Any], i: Inputs, tip_button: Button | None) -> dict[str, Any]:
    """Each row opens its own plan where there is one to make: the old versions tip, a bucket's missing clean-up rule.
    "See the clean-up plan" under them explains the rest."""
    rows = [dict(r) for r in panel["rows"]]
    by = {r["label"]: r for r in rows}
    tip = next((t for t in i.tips if t.get("kind") == "old-versions"), None)
    old = by.get("Earlier versions")      # not there where no daily report is on offer (overview.build)
    if old and tip and tip_button and (b := tip_button(tip)):
        old["button"] = b
    bare = next((b["bucket"] for b in (i.result or {}).get("buckets", [])
                 if not NO_STEPS.none_for(b) and any(str(d.get("setting", "")).startswith("lifecycle") for d in b.get("differences") or [])), None)
    if bare and i.repair_action:
        by["Buckets with a missing or changed clean-up rule"]["button"] = {"label": "Repair plan", "action": i.repair_action(bare)}
    out = {**panel, "rows": [{**r, "line": r["line"].replace("never completed", "never finished")}
                             for r in rows]}
    lens = i.hidden or {}
    paid = [(lens.get(k) or {}).get("dollars") if isinstance(lens.get(k), dict) else None for k in ("old_versions", "unfinished_uploads")]
    if all(isinstance(x, (int, float)) for x in paid) and sum(paid) > 0:
        out["corner"] = f"{money(sum(paid))} a month"
    return out


def _top(panel: dict[str, Any], ink: dict[str, str]) -> dict[str, Any]:
    """The ranked buckets, each in the colour it has in every chart."""
    return {**panel, "switch": [{**s, **({"title": "Largest buckets"} if s["key"] == "size" else {}), "rows": [{**r, "ink": ink.get(r["key"], D.OTHER_INK)} for r in s["rows"]]}
                                for s in panel["switch"]]}