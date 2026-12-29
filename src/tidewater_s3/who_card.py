"""The Access card's "Who can open this bucket": its data in four states.

- full: everyone who can open the bucket, or might (a large or a small account).
- before: the role may not read the account's permissions yet; only what was added here is known.
- checking: the list is being worked out in the background; what was added here is shown already.
- failed: the check did not finish and nothing is kept.

data() gives the card whole (the page's key "who"): counts, filters, rows that open, the folded
parts. Today's console draws a pop-up card from facts, links and actions only, so facts() says the same in those; the
console's own drawing of "who" is still to come. Nothing here calls AWS: who_read.listing gives the list. Lists keeps the
lists being worked out, so a page never waits for a slow account. Words: who_words.py.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

from . import levels as LEVELS
from . import who_read as READ
from . import who_words as WORDS
from .connect.tpl import STACK_NAME

VERSION = 1
FULL, BEFORE, CHECKING, FAILED = "full", "before", "checking", "failed"
PAGE_SIZE = 10          # rows shown at a time; with more than these it also has Find someone
FACT_ROWS = 200         # rows today's console gets as facts; the rest is counted
KEEP_SECONDS = 600.0    # a worked-out list is shown again this long, while nothing it rests on changed
KEEP_SHORT = 30.0       # a list that is not there yet (no permission, not finished) is asked for again sooner
KEEP_LISTS = 50         # lists kept in memory


# ------------------------------------------------------------ working a list out, beside the page

class Lists:
    """The lists by account and bucket, in memory only. ask() starts one in a thread of its own and waits a moment for
    it: an answer in time is on the page at once, a later one when the page is read again."""

    def __init__(self, wait: float = 1.5, clock: Callable[[], float] = time.monotonic) -> None:
        self.wait, self.clock = wait, clock
        self._lock = threading.Lock()
        self._kept: dict[Any, dict[str, Any]] = {}

    def ask(self, key: Any, rests_on: str, work: Callable[[bool], dict[str, Any]], again: int = 0,
            read_at: str = "") -> tuple[dict[str, Any] | None, int]:
        """(the list, or None while it is worked out; the mark for the next Check again). rests_on: a print of what
        was read of the bucket. again: the mark Check again was pressed with, 1 or 2 in turn (0: not pressed). A page that is
        read over and over with the same mark starts one check, not one each time. read_at: when the account's kept copy was read; a list from an
        earlier one is worked out again."""
        with self._lock:
            entry = self._kept.get(key)
            last = entry["again"] if entry else 0
            pressed = again in (1, 2) and again != last
            running = entry is not None and not entry["done"].is_set()
            old = entry is None or entry["rests_on"] != rests_on or \
                (not running and self._past(entry, read_at))
            if old or (pressed and not running):
                entry = {"rests_on": rests_on, "at": self.clock(), "done": threading.Event(), "doc": None,
                         "again": again if pressed else last}
                self._kept.pop(key, None)
                self._kept[key] = entry
                while len(self._kept) > KEEP_LISTS:
                    self._kept.pop(next(iter(self._kept)))
                threading.Thread(target=self._run, args=(entry, work, pressed), daemon=True, name="tw-s3-who").start()
        entry["done"].wait(self.wait)
        return (entry["doc"] if entry["done"].is_set() else None), (2 if entry["again"] == 1 else 1)

    def _past(self, entry: dict[str, Any], read_at: str) -> bool:
        doc = entry["doc"] or {}
        keep = KEEP_SECONDS if doc.get("state") == READ.READY else KEEP_SHORT
        return self.clock() - entry["at"] > keep or bool(doc.get("read_at") and read_at > doc["read_at"])

    def _run(self, entry: dict[str, Any], work: Callable[[bool], dict[str, Any]], pressed: bool) -> None:
        try:
            entry["doc"] = work(pressed)
        except Exception:  # noqa: BLE001 - said on the card as a check that did not finish, never an error page
            entry["doc"] = {"state": READ.FAILED, "rows": []}
        finally:
            entry["at"] = self.clock()
            entry["done"].set()


# ------------------------------------------------------------ rows

def _name(row: dict[str, Any], shown: Callable[[dict[str, Any]], str]) -> str:
    return shown(row) or WORDS.name(row)


def _tiles_of(row: dict[str, Any]) -> list[str]:
    """The counts a row is in, by the same rule as who_read.counts."""
    if row["status"] != "can":
        return ["not_sure"]
    one = READ.counts([row])
    return [key for key, _ in WORDS.TILES if one[key]]


def _mine(row: dict[str, Any], grants: list[Any]) -> list[Any]:
    """The grants made here that are this row's."""
    if row.get("source") == "identity_center":
        if row["kind"] == "person":
            return [g for g in grants if g.is_person and g.user_name == row["name"]]
        return [g for g in grants if g.is_group and (
            g.group_id == row["name"] or bool(row.get("role")) and row["role"] == g.sign_in_role)]
    return [g for g in grants if not g.is_identity and g.principal == row.get("arn")]


def row(item: dict[str, Any], who: dict[str, Any], removes: list[dict[str, Any]], shown: Callable[[dict[str, Any]], str],
        aws_policies: frozenset[str]) -> dict[str, Any]:
    """One row: closed (name, kind, level, the partial note, the reason) and opened (lines, small)."""
    sure = item["status"] == "can"
    kind = "person" if item["kind"] in ("user", "person") else item["kind"]
    partial = LEVELS.PARTIAL_LABELS.get(item["limited"], "") if sure else ""
    out: dict[str, Any] = {
        "key": f"{item['kind']}:{item.get('source', '')}:{item.get('arn') or item['name']}", "name": _name(item, shown),
        "kind": kind, "kind_label": WORDS.kind(item), "status": item["status"],
        "level": LEVELS.LABELS.get(item["level"] or "", WORDS.NAMES_LEVEL) if sure else "Not sure",
        "tone": "idle" if sure and item["level"] == "admin" else "ok" if sure else "attention",
        "partial": partial, "why": item["reason"] or "", "in": _tiles_of(item),
        "reason": WORDS.REASONS.get(item["reason"], "") if sure else WORDS.MIGHT,
        "lines": [{"head": h, "text": t} for h, t in WORDS.opened(item, who, aws_policies)],
        "small": WORDS.small(item, _name(item, shown)), "remove": []}
    if removes:
        several = len(removes) > 1
        out["remove"] = [{"action": a["key"], "label": a["label"] if several else WORDS.REMOVE} for a in removes]
    return out


# ------------------------------------------------------------ the card

def data(who: dict[str, Any] | None, now: float, *, grants: list[Any], actions: dict[Any, dict[str, Any]], again: str,
         folded: list[dict[str, Any]], shown: Callable[[dict[str, Any]], str] = lambda r: "",
         aws_policies: frozenset[str] = frozenset(), added: list[dict[str, Any]] | None = None,
         stack: str = "") -> dict[str, Any]:
    """The card's data. who: who_read.listing's answer, None while it is worked out. grants: the access given here;
    actions: each one's Remove, by grant. again: the address Check again opens. folded: the facts of the folded part.
    added: rows for the access given here, while the list is not there. stack: the connection's stack, named in the steps; "" with none."""
    ready = who is not None and who["state"] == READ.READY
    items = who["rows"] if who is not None and who.get("rows") else added or []
    state = CHECKING if who is None else {READ.READY: FULL, READ.FAILED: FAILED}.get(who["state"], BEFORE)
    context = who if ready else {"key_rules": None}
    rows = [row(r, context, [actions[g] for g in _mine(r, grants) if g in actions], shown, aws_policies) for r in items]
    out: dict[str, Any] = {"version": VERSION, "state": state, "title": WORDS.TITLE, "rows": rows, "page_size": PAGE_SIZE,
                           "check_again": {"label": WORDS.AGAIN, "open": again},
                           "folded": {"title": WORDS.FOLDED, "facts": folded}}
    if state == CHECKING:
        out["line"] = WORDS.checking(len(rows))
        out["progress"] = {"title": WORDS.READING, "line": WORDS.GOES_ON}      # AWS gives no total to count against
        return out
    if not ready:
        out["line"] = WORDS.added_here(len(rows))
        out["notice"] = {"title": WORDS.MISSING_TITLE, "lines": [WORDS.HALF_NOTHING] if state == FAILED else list(WORDS.MISSING)}
        if state == BEFORE:
            out["notice"]["how"] = WORDS.how_to(stack or STACK_NAME)
        return out
    assert who is not None
    out["line"] = f"{WORDS.summary(items)} {WORDS.PRESS}" if items else WORDS.NOBODY
    out["counts"] = [{"key": key, "label": label, "value": who["totals"][key]} for key, label in WORDS.TILES]
    out["checked"] = WORDS.checked_line(who, now)
    if len(rows) > PAGE_SIZE:
        out["find"] = WORDS.FIND
    if who["cannot_open"]:
        out["others"] = WORDS.others_line(who["cannot_open"])
    if not who["complete"]:
        out["notice"] = {"title": WORDS.MISSING_TITLE, "lines": []}
    out["how"] = {"title": WORDS.HOW, "steps": list(WORDS.STEPS), "cant_see_title": WORDS.CANT_SEE_TITLE,
                  "cant_see": [*([] if who["second_check"] == "done" else [WORDS.ORGANIZATION]), *WORDS.CANT_SEE],
                  "end": WORDS.HOW_END}
    return out


def _fact(group: str, label: str, value: str, details: str = "", line: str = "", fold: bool = False) -> dict[str, Any]:
    return {"label": label, "value": value, **({"details": details} if details else {}), **({"group": group} if group else {}),
            **({"group_line": line} if line else {}), **({"fold": True} if fold else {})}


def facts(card: dict[str, Any]) -> list[dict[str, Any]]:
    """The full list for a console that draws facts only: the counts, the rows (the unsure ones first; each closed, with its
    level and reason, and opened in place), how it was worked out. A console before 0.3.0-11 shows them open. In the other
    states the page keeps its own rows (web._who), under heading()."""
    out = [_fact(WORDS.TITLE, c["label"], str(c["value"]), line=f"{card['line']} {card['checked']}") for c in card["counts"]]
    if card.get("notice"):
        out.append(_fact(WORDS.TITLE, card["notice"]["title"], WORDS.UNREAD_ENTRY))
    for r in card["rows"][:FACT_ROWS]:
        level = r["level"] + (f", {r['partial']}" if r["partial"] else "")
        out.append(_fact("Not sure" if r["status"] == "not_sure" else "Can open it", f"{r['name']} {r['kind_label']}",
                         " ".join([*(f"{x['head']} {x['text']}".strip() for x in r["lines"]), r["small"]]),
                         " · ".join(filter(None, [level, r["reason"]])), fold=True))
    if len(card["rows"]) > FACT_ROWS:
        out.append(_fact("Can open it", WORDS.MORE.format(n=len(card["rows"]) - FACT_ROWS), WORDS.MORE_WHERE))
    how = card["how"]
    out.append(_fact("", how["title"], " ".join([*how["steps"], f"{how['cant_see_title']}:", *how["cant_see"], how["end"]]),
                     card.get("others", ""), fold=True))
    return out


def heading(card: dict[str, Any]) -> str:
    """The line under the title in the states without the full list."""
    notice = card.get("notice") or {}
    progress = card.get("progress") or {}
    return " ".join(filter(None, [card["line"], *([f"{notice['title']}."] if notice else []), *notice.get("lines", []),
                                  progress.get("line", "")]))


def policies_of_aws(copy: dict[str, Any] | None) -> frozenset[str]:
    """The names in the kept copy that are AWS's own policies and of no policy of the account: only of these is it
    known what they do."""
    ours: set[str] = set()
    found: set[str] = set()
    document = (copy or {}).get("document") or {}
    for p in document.get("Policies", []):
        if isinstance(p, dict) and isinstance(p.get("Arn"), str):
            (found if ":iam::aws:policy/" in p["Arn"] else ours).add(p["Arn"].rsplit("/", 1)[-1])
    for kind, inline in (("UserDetailList", "UserPolicyList"), ("GroupDetailList", "GroupPolicyList"),
                         ("RoleDetailList", "RolePolicyList")):
        for e in document.get(kind, []):
            for p in (e.get(inline) or []) if isinstance(e, dict) else []:
                if isinstance(p, dict):
                    ours.add(str(p.get("PolicyName")))
    return frozenset(found - ours)


def lets_outside_in(who: dict[str, Any], account: str) -> bool:
    """Whether somebody on the list belongs to, or may be used from, outside this account (or that is not known). A name is the
    account's number, or an ARN with the number in its fifth part: a role's own name may hold any number."""
    for r in who["rows"]:
        if r["why_unsure"] == "other_account":
            return True
        for u in r.get("used_by") or []:
            if u["kind"] not in ("service", "sign_in") and account not in (u["name"], *u["name"].split(":")[4:5]):
                return True
            if u["kind"] == "federated":
                return True
    return False


def added_rows(grants: list[Any], account: str) -> list[dict[str, Any]]:
    """The access given here as rows, while there is no list."""
    return [READ._shown(READ._granted(g) if g.is_identity or g.account == account else READ._outside(g)) for g in grants]


__all__ = ["BEFORE", "CHECKING", "FAILED", "FULL", "Lists", "added_rows", "data", "facts", "heading", "lets_outside_in", "policies_of_aws", "row"]
