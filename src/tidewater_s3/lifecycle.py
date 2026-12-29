"""Lifecycle rules in plain words: what each rule on a bucket covers and does.

Works on the settings read back (recipe.lifecycle_summary), the tool's rules and those made by hand alike, so the
Storage card, plans and the check say the same. Nothing here reads AWS or changes a rule.
"""

from __future__ import annotations

from typing import Any

from . import shown as NAMES
from .page_words import class_name
from .plan import same
from .recipe import day_words

ID_SHOWN = 60       # characters of a rule's name shown (S3 allows 255)
UNITS = ((1024 ** 4, "TB"), (1024 ** 3, "GB"), (1024 ** 2, "MB"), (1024, "KB"))


def name_text(ident: Any) -> str:
    """A rule's name on one line, cut when long."""
    name = NAMES.visible(" ".join(str(ident).split())) or "(no name)"
    return name if len(name) <= ID_SHOWN else name[:ID_SHOWN - 1] + "…"


def bytes_text(n: Any) -> str:
    """131072 -> 128 KB; a size that is not a whole unit stays exact: 1,500 bytes."""
    for unit, word in UNITS:
        if isinstance(n, int) and n >= unit and n % unit == 0:
            return f"{n // unit:,} {word}"
    return f"{n:,} byte{'' if n == 1 else 's'}" if isinstance(n, int) else f"{n} bytes"


def scope(rule: dict[str, Any]) -> str:
    """The files a rule covers: "all files", "files in logs/ tagged keep=no and larger than 1 MB"."""
    f = rule.get("filter") or {}
    prefix = f.get("prefix") if f else rule.get("prefix")
    # A prefix is the start of a name, not a folder: "log" also covers logbook.txt.
    start = NAMES.prefix(prefix or "")
    out = ("all files" if not prefix else f"files in {start}" if prefix.endswith("/") else f"files whose names start with {start}")
    if tags := f.get("tags"):
        out += " tagged " + NAMES.visible(" and ".join(f"{k}={v}" if v else k for k, v in tags.items()))
    sizes = [f"{word} than {bytes_text(f[key])}" for key, word in (("larger_than", "larger"), ("smaller_than", "smaller"))
             if f.get(key) is not None]
    return (out if prefix or tags or not sizes else "files") + (" " + " and ".join(sizes) if sizes else "")


def _moves(steps: Any, days_key: str, after: str) -> str:
    words = []
    for t in steps if isinstance(steps, (list, tuple)) else ():
        if not isinstance(t, dict):
            continue
        when = (f"from {str(t['Date'])[:10]} on" if t.get("Date") else
                f"{after if t.get(days_key) else 'at once'}".replace("N", day_words(t.get(days_key))))
        kept = t.get("NewerNoncurrentVersions")
        words.append(f"{class_name(t.get('StorageClass'))} {when}" + (f" (the newest {kept} stay)" if kept else ""))
    return ", then ".join(words)


def actions(rule: dict[str, Any]) -> list[str]:
    """What a rule does to the files it covers, one phrase each."""
    out = []
    if moves := _moves(rule.get("transitions"), "Days", "after N"):
        out.append(f"move to {moves}")
    if days := rule.get("expire_days"):
        out.append(f"expire after {day_words(days)}")
    if date := rule.get("expire_date"):
        # S3 goes on applying a dated rule after its date, so new files go too.
        out.append(f"expire from {str(date)[:10]} on, whatever their age, new ones too")
    if moves := _moves(rule.get("old_version_moves"), "NoncurrentDays", "after N"):
        out.append(f"earlier versions move to {moves}")
    if days := rule.get("old_version_days"):
        newest = rule.get("newer_versions_kept")
        out.append(f"earlier versions are removed after {day_words(days)}" + (f", except the newest {newest}" if newest else ""))
    if rule.get("remove_delete_markers"):
        out.append("delete markers with nothing left under them are removed")
    if days := rule.get("unfinished_upload_days"):
        out.append(f"unfinished uploads are cleared after {day_words(days)}")
    return out


def describe_rule(rule: dict[str, Any]) -> str:
    """One rule in plain words: "files in tmp/: expire after 2 days"; a rule switched off says so first."""
    words = f"{scope(rule)}: {'; '.join(actions(rule)) or 'does nothing this tool knows'}"
    return words if rule.get("status", "Enabled") == "Enabled" else f"switched off, does nothing now ({words})"


def rules_in(lifecycle: Any) -> dict[Any, dict[str, Any]]:
    """The rules that can be read, by name; anything of another shape (a damaged note) is left out."""
    return {k: v for k, v in lifecycle.items() if isinstance(v, dict)} if isinstance(lifecycle, dict) else {}


def compared(expected: Any, found: Any) -> list[tuple[str, str, str]]:
    """Every rule as (name, words, what is off): "" for as the recipe says, else made by hand, changed or missing."""
    want, have = rules_in(expected), rules_in(found)
    out = []
    for ident, rule in have.items():
        off = ("" if same(want.get(ident), rule) else "not in the recipe" if ident not in want else
               f"changed by hand; the recipe says {describe_rule(want[ident])}")
        out.append((name_text(ident), describe_rule(rule), off))
    out += [(name_text(i), describe_rule(r), "missing from the bucket") for i, r in want.items() if i not in have]
    return out


def difference(expected: Any, found: Any) -> str:
    """The check's lifecycle difference in words: only the rules that are off."""
    return "; ".join(f"rule {name}, {off}: {words}" if not off.startswith("changed") else f"rule {name} is now {words}, {off}"
                     for name, words, off in compared(expected, found) if off)


def removed_text(found: Any, gone: list[str]) -> str:
    """"my-tmp (files in tmp/: expire after 2 days), other (...)" for the rules a plan takes away."""
    have = rules_in(found)
    return ", ".join(name_text(i) + (f" ({describe_rule(have[i])})" if i in have else "") for i in gone)


def changed_notes(found: Any, expected: Any) -> list[str]:
    """One plan note for each rule that stays but says something else afterwards."""
    have, want = rules_in(found), rules_in(expected)
    return [f"Lifecycle rule {name_text(i)} changes. Now: {describe_rule(have[i])}. After: {describe_rule(want[i])}."
            for i in want if i in have and not same(want[i], have[i])]


__all__ = ["actions", "bytes_text", "changed_notes", "compared", "describe_rule", "difference", "name_text",
           "removed_text", "rules_in", "scope"]
