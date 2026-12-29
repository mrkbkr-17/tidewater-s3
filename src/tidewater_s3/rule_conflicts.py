"""Lifecycle rules that overlap or conflict, in plain words.

S3 takes rules that contradict each other and settles it by itself: the sooner of two expiries counts, and a file never
goes back to a warmer class. So a rule can be saved that never does what it says, or files go sooner than one of their
rules says. Here each such pair is named, with the fix. A narrower rule that only acts sooner is no conflict: that is how
a folder gets its own days.

Works on the settings read back (recipe.lifecycle_summary). Nothing here reads AWS or changes a rule. Rules that act on a
date, and rules switched off, are not compared.
"""

from __future__ import annotations

from typing import Any, Iterable, Iterator

from .lifecycle import name_text, rules_in, scope
from .page_words import class_name
from .recipe import day_words

# S3 moves files only down this list.
COLDER = ("STANDARD_IA", "INTELLIGENT_TIERING", "ONEZONE_IA", "GLACIER_IR", "GLACIER", "DEEP_ARCHIVE")
Named = tuple[str, dict[str, Any]]


def _filter(rule: dict[str, Any]) -> tuple[str, dict[str, str], int, float]:
    """(start of the name, tags, larger than, smaller than); -1 and infinity for no size limit."""
    f = rule.get("filter") or {}
    low, high = f.get("larger_than"), f.get("smaller_than")
    return ((f.get("prefix") if f else rule.get("prefix")) or "", f.get("tags") or {},
            -1 if low is None else low, float("inf") if high is None else high)


def rules_on(lifecycle: Any) -> list[dict[str, Any]]:
    """The rules that are switched on, of settings read back."""
    return [r for r in rules_in(lifecycle).values() if r.get("status", "Enabled") == "Enabled"]


def covers(wide: dict[str, Any], narrow: dict[str, Any]) -> bool:
    """Every file of the narrow rule is one of the wide rule's too."""
    p, tags, low, high = _filter(wide)
    p2, tags2, low2, high2 = _filter(narrow)
    return p2.startswith(p) and tags.items() <= tags2.items() and low <= low2 and high >= high2


def meet(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """One file can be covered by both rules."""
    p, tags, low, high = _filter(a)
    p2, tags2, low2, high2 = _filter(b)
    return ((p.startswith(p2) or p2.startswith(p)) and all(tags2.get(k, v) == v for k, v in tags.items())
            and min(high, high2) - max(low, low2) >= 2)      # a whole number of bytes fits between the two


def _both(a: Named, b: Named) -> str:
    """The files two rules share: the narrower one's, or both filters where neither holds the other."""
    if covers(a[1], b[1]):
        return scope(b[1])
    if covers(b[1], a[1]):
        return scope(a[1])
    return f"some of the same files ({name_text(a[0])}: {scope(a[1])}; {name_text(b[0])}: {scope(b[1])})"


def _two_ends(a: Named, b: Named, key: str, verb: str) -> str:
    """Two rules that remove the same files after different days, where the sooner one is not just a narrower rule."""
    kept = "newer_versions_kept" if key == "old_version_days" else ""
    if not (a[1].get(key) and b[1].get(key)):
        return ""
    ends = [(n[1][key], (n[1].get(kept) or 0) if kept else 0, n) for n in (a, b)]
    ends.sort(key=lambda e: e[:2])
    (d1, k1, first), (d2, k2, last) = ends
    if (d1, k1) == (d2, k2) or k1 > k2:      # the same; or "soon, but keep the newest few" beside "all, later"
        return ""
    if covers(last[1], first[1]) and not covers(first[1], last[1]):
        return ""                            # a narrower rule that acts sooner: meant that way
    def days(d: int, k: int) -> str:
        return f"after {day_words(d)}" + (f" except the newest {k}" if k else "")
    return (f"Rules {name_text(first[0])} and {name_text(last[0])} both {verb} {_both(first, last)}: the first {days(d1, k1)}, the "
            f"second {days(d2, k2)}. S3 goes by whichever removes them first, so the second does not count there. "
            "Remove one of the two, or give them the same days.")


def _steps(rule: dict[str, Any]) -> Iterator[tuple[str, int]]:
    for t in rule.get("transitions") or ():
        if isinstance(t, dict) and t.get("StorageClass") in COLDER and isinstance(t.get("Days"), int):
            yield t["StorageClass"], t["Days"]


def _when(days: int) -> str:
    return f"after {day_words(days)}" if days else "at once"


def _dead_moves(mover: Named, other: Named) -> str:
    """A move that never happens, as the other rule covers the same files and acts first."""
    if not covers(other[1], mover[1]):
        return ""
    end = other[1].get("expire_days")
    for tier, days in _steps(mover[1]):
        does = f"Rule {name_text(mover[0])} moves {scope(mover[1])} to {class_name(tier)} {_when(days)}, but rule {name_text(other[0])}"
        if end and end <= days:
            return f"{does} expires them after {day_words(end)}, so they never move. Move them sooner, or keep them longer."
        for tier2, days2 in _steps(other[1]):
            if days2 <= days and COLDER.index(tier2) > COLDER.index(tier):
                return (f"{does} moves them to {class_name(tier2)} {_when(days2)}, and S3 never moves files back to a warmer "
                        "class, so the first move never happens. Remove one of the two moves.")
            if days2 < days and tier2 == tier:
                return f"{does} moves them there {_when(days2)}, so the first move never counts. Remove one of the two moves."
    return ""


def conflicts(rules: Iterable[Named], about: Iterable[str] | None = None) -> list[str]:
    """Each pair of rules that is at odds, one line each, with the fix. rules: (name, rule as lifecycle_summary has it).
    about: only pairs with one of these names."""
    on = [(str(i), r) for i, r in rules if isinstance(r, dict) and r.get("status", "Enabled") == "Enabled"]
    names = None if about is None else set(about)
    out: list[str] = []
    for n, a in enumerate(on):
        for b in on[n + 1:]:
            if (names is not None and not names & {a[0], b[0]}) or not meet(a[1], b[1]):
                continue
            out += [line for line in (
                _two_ends(a, b, "expire_days", "expire"),
                _two_ends(a, b, "old_version_days", "remove earlier versions of"),
                _two_ends(a, b, "unfinished_upload_days", "clear unfinished uploads of"),
                _dead_moves(a, b), _dead_moves(b, a)) if line]
    return out


__all__ = ["conflicts", "covers", "meet"]
