"""The buckets Tidewater doesn't manage, as Settings, Amazon S3 lists them: which can be chosen, why the others can't, the search and
the pages, and what somebody chose. All of it from the kept check (unmanaged.py), so it costs no call to AWS.

The search also looks in the tags. The check reads those anyway and keeps them beside its report (state.other_tags).
"""

from __future__ import annotations

from datetime import date
from typing import Any

from . import choose as CHOOSE
from . import mark as MARK
from . import unmanaged as U
from .recipe import PlanRefused

OFF, CANT = "off", "cant"
AWS, OWN, TOOL, NO, REGION, OLD = "aws", "own", "tool", "no", "region", "old"
KINDS = {U.NONE: OFF, U.OTHER_TOOL: TOOL, U.REFUSED: NO, U.REGION_OFF: REGION, U.OLD_ACCESS: OLD}
AWS_PREFIX = "cf-templates-"        # CloudFormation makes these to hold uploaded setup files
PAGE, MOST = 20, 1000               # rows on a page; names in one request
NOTHING = "Choose at least one bucket."
NONE_LEFT = "None of these buckets can be chosen any more. Go back and choose again."


def curly(text: str) -> str:
    """The sentences shared with the older pages, with this page's apostrophes."""
    return text.replace("'", "’")


def why_not(kind: str, row: dict[str, Any]) -> str:
    """The line under a bucket that can't be chosen."""
    if kind == AWS:
        return "AWS made this bucket to hold setup files. You can leave it."
    if kind == OWN:
        return "Tidewater’s own bucket. It holds Tidewater’s logs."
    if kind == REGION:
        return "Its region is turned off in your AWS account"
    return curly(CHOOSE.why(row))


def paged(rows: list[Any], page: Any, size: int) -> dict[str, Any]:
    """One page of a list; a page past the end is the last one."""
    pages = max(1, -(-len(rows) // size))
    at = min(max(1, int(page) if str(page).isascii() and str(page).isdigit() else 1), pages)
    part = rows[(at - 1) * size:at * size]
    first = (at - 1) * size + 1 if part else 0
    return {"total": len(rows), "page": at, "pages": pages, "from": first, "to": first + len(part) - 1 if part else 0, "rows": part}


class Buckets:
    """The kept list of one moment. rows: every bucket Tidewater doesn't manage, by name, each with its kind."""

    def __init__(self, state: Any, settings: Any) -> None:
        last = state.last_check()
        result = (last or {}).get("result")
        self.state, self.read_at, self.managed = "never", None, set()
        self.rows: list[dict[str, Any]] = []
        self.entries: list[dict[str, Any]] = []         # what the check keeps of each bucket it lists as managed
        self._kept = state
        if not isinstance(result, dict):
            return
        self.read_at = last["at"] if isinstance(last.get("at"), str) else None
        self.entries = result.get("buckets") or []
        self.managed = {b["bucket"] for b in self.entries}
        kept = U.sound(result.get("unmanaged"))
        self.state = "old" if kept is None else "ok"
        logs = U.log_buckets(kept or [], MARK.setup_marks(settings))
        self.rows = sorted(({**r, "kind": self._kind(r, logs)} for r in kept or [] if r["bucket"] not in self.managed),
                           key=lambda r: r["bucket"])

    @staticmethod
    def _kind(row: dict[str, Any], logs: set[str]) -> str:
        return OWN if row["bucket"] in logs else AWS if row["bucket"].startswith(AWS_PREFIX) else KINDS[row["reason"]]

    def of(self, which: str) -> list[dict[str, Any]]:
        """The buckets that can be chosen (OFF), or those that can't (CANT)."""
        return [r for r in self.rows if (r["kind"] == OFF) == (which == OFF)]

    def found(self, which: str, words: str) -> list[dict[str, Any]]:
        """The buckets with these words in their name, region or tags."""
        rows, asked = self.of(which), words.strip().casefold()
        if not asked:
            return rows
        tags = self._kept.other_tags()

        def has(r: dict[str, Any]) -> bool:
            said = " ".join(f"{k}={v}" for k, v in (tags.get(r["bucket"]) or {}).items())
            return asked in f"{r['bucket']} {r.get('region') or ''} {said}".casefold()
        return [r for r in rows if has(r)]

    def page(self, which: str, words: str, page: Any) -> dict[str, Any]:
        """One page of the list for the console, with how many there are of each kind."""
        if which not in (OFF, CANT):
            raise PlanRefused({"filter": f"send {OFF} or {CANT}"})
        part = paged(self.found(which, words), page, PAGE)
        return {"state": self.state, "filter": which, "q": words, "counts": {OFF: len(self.of(OFF)), CANT: len(self.of(CANT))},
                **part, "rows": [_shown(r) for r in part["rows"]]}


def _month(created: Any) -> str:
    try:
        return f"{date.fromisoformat(created or ''):%B %Y}"
    except (TypeError, ValueError):     # S3 gave no day
        return ""


def _shown(r: dict[str, Any]) -> dict[str, Any]:
    out = {"bucket": r["bucket"], "region": r.get("region") or "", "made": _month(r.get("created"))}
    if r["kind"] == OFF:
        return out
    out.update(reason=r["kind"], why=why_not(r["kind"], r))
    if r["kind"] not in (AWS, OWN):
        title, line, steps = CHOOSE.reason(r)
        out["help"] = {"title": curly(title), "line": curly(line), "steps": [curly(x) for x in steps]}
    return out


# ------------------------------------------------------------ what was chosen

def _names(value: Any, key: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(n, str) for n in value):
        raise PlanRefused({"pick": f"send {key} as a list of bucket names"})
    if len(value) > MOST:
        raise PlanRefused({"pick": f"Choose at most {MOST:,} buckets by name, or all that match a search."})
    return list(dict.fromkeys(value))


class Pick:
    """What somebody chose: names, or all that match a search except some. go: the rows that can go on; left: chosen by name, but
    can't be; all: every bucket that can be chosen; unticked: the names taken out of "all" again."""

    def __init__(self, asked: Any, buckets: Buckets) -> None:
        self.unticked: list[str] = []
        self.left: list[dict[str, Any]] = []
        self.all = False
        if isinstance(asked, dict) and set(asked) == {"ids"}:
            names, rows = _names(asked["ids"], "ids"), {r["bucket"]: r for r in buckets.rows}
            if not names:
                raise PlanRefused({"pick": NOTHING})
            self.go = [rows[n] for n in sorted(names) if n in rows and rows[n]["kind"] == OFF]
            self.left = [rows[n] for n in sorted(names) if n in rows and rows[n]["kind"] != OFF]
        elif isinstance(asked, dict) and "all" in asked and set(asked) <= {"all", "except"} and isinstance(asked["all"], dict):
            words = asked["all"].get("q") or ""
            if not isinstance(words, str):
                raise PlanRefused({"pick": "send q as text"})
            found = buckets.found(OFF, words)
            but = set(_names(asked.get("except") or [], "except"))
            self.go = [r for r in found if r["bucket"] not in but]
            self.unticked = [r["bucket"] for r in found if r["bucket"] in but]
            self.all = not words.strip() and not self.unticked
            if self.all:
                self.left = buckets.of(CANT)
        else:
            raise PlanRefused({"pick": "send ids with bucket names, or all with q, and except"})
        if not self.go:
            raise PlanRefused({"pick": NONE_LEFT if not self.unticked else NOTHING})
