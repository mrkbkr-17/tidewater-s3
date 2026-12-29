"""What a plan's lifecycle rules start to remove: files, old versions, unfinished uploads, and delete markers with nothing under them.

A rule for old versions also acts on those that are in the bucket already, however old, at S3's next daily run. So a plan that
adds one, or gives old versions less time than the bucket's own rules do, says so before it is saved. Works on the settings
read back (recipe.lifecycle_summary); nothing here reads AWS or changes a rule.
"""

from __future__ import annotations

from typing import Any, Iterable

from .lifecycle import describe_rule
from .recipe import day_words, lifecycle_summary
from .rule_conflicts import covers, meet, rules_on

# Why a plan is refused until the bucket's name is typed back, in the order of what is worst to lose.
_TYPE_IT = "type the bucket name back exactly to make it. Nothing was changed."
VERSIONS_GO = f"This plan deletes earlier versions for good: {_TYPE_IT}"
FILES_GO = f"This plan deletes files sooner: {_TYPE_IT}"
UPLOADS_GO = f"This plan clears unfinished uploads for good: {_TYPE_IT}"


def _kept(rule: dict[str, Any]) -> int:
    return rule.get("newer_versions_kept") or 0


# Not the toolkit's removals.sooner: it compares S3's raw rules and takes what it does not know as sooner; this one compares the summary
# a person reads.
def sooner(found: Any, expected: Any) -> list[tuple[int, str]]:
    """(days, what happens to them now) for each rule that removes old versions no rule of the bucket removes that soon."""
    have, out = [r for r in rules_on(found) if r.get("old_version_days")], []
    for rule in rules_on(expected):
        days = rule.get("old_version_days")
        if not days:
            continue
        wide = [r for r in have if covers(r, rule)]
        if any(r["old_version_days"] <= days and _kept(r) <= _kept(rule) for r in wide):
            continue
        some = [r for r in have if meet(r, rule)]
        every = [r["old_version_days"] for r in wide if not _kept(r)]
        now = (f"now they are kept {day_words(min(every))}" if every and len(some) == len(wide) == len(every) else
               f"now only some are removed ({'; '.join(map(describe_rule, some))})" if some else
               "nothing removes them from this bucket now")
        out.append((days, now))
    return out


def files_sooner(found: Any, expected: Any) -> bool:
    """A rule deletes current files that no rule of the bucket deletes that soon: new, shorter, or for more files."""
    have = rules_on(found)
    for rule in rules_on(expected):
        days, date = rule.get("expire_days"), str(rule.get("expire_date") or "")[:10]
        wide = [r for r in have if covers(r, rule)] if days or date else []
        if days and not any(r.get("expire_days") and r["expire_days"] <= days for r in wide):
            return True
        if date and not any(r.get("expire_date") and str(r["expire_date"])[:10] <= date for r in wide):
            return True
    return False


def _saved(calls: Iterable[Any]) -> list[dict[str, Any]]:
    """The rules each lifecycle call of a plan would save, in the form they are read back."""
    return [lifecycle_summary(c.parameters["LifecycleConfiguration"]["Rules"]) for c in calls
            if c.operation == "PutBucketLifecycleConfiguration"]


def versions_go(found: Any, versioning: Any, calls: Iterable[Any]) -> bool:
    """A plan's calls have the store start to remove old versions, or remove them sooner than the bucket's own rules (found)
    do. versioning: the bucket's status; one that never had it on has no old versions. On AWS and on other providers."""
    return versioning in ("Enabled", "Suspended") and any(sooner(found, rules) for rules in _saved(calls))


def files_go(found: Any, calls: Iterable[Any]) -> bool:
    """A plan's calls have the store start to delete current files, or delete them sooner than the bucket's own rules do."""
    return any(files_sooner(found, rules) for rules in _saved(calls))


def uploads_sooner(found: Any, expected: Any) -> bool:
    """A rule clears unfinished uploads that no rule of the bucket clears that soon: new, shorter, or for more files."""
    have = [r for r in rules_on(found) if r.get("unfinished_upload_days")]
    return any(days and not any(r["unfinished_upload_days"] <= days and covers(r, rule) for r in have)
               for rule in rules_on(expected) for days in [rule.get("unfinished_upload_days")])


def uploads_go(found: Any, calls: Iterable[Any]) -> bool:
    """A plan's calls have the store start to clear unfinished uploads, or clear them sooner than the bucket's own rules do. Their
    parts cannot be brought back: the upload has to start again. A bucket can have them with versioning on or off."""
    return any(uploads_sooner(found, rules) for rules in _saved(calls))


def why_name(found: Any, versioning: Any, calls: Iterable[Any], uploads: bool = False) -> str:
    """The refusal of a plan that removes something for good, until the bucket's name is typed back; "" when it removes nothing
    sooner than the bucket's own rules do. The one place that decides it, for AWS and for other providers.
    uploads: unfinished uploads count too. Only for a plan somebody makes to clear them; a repair and an adopted bucket get
    that rule along with the others, and ask nothing for it."""
    calls = list(calls)
    if versions_go(found, versioning, calls):
        return VERSIONS_GO
    if files_go(found, calls):
        return FILES_GO
    return UPLOADS_GO if uploads and uploads_go(found, calls) else ""


def markers_too(found: Any, expected: Any) -> bool:
    """The plan starts to remove delete markers that no rule of the bucket removes."""
    have = [r for r in rules_on(found) if r.get("remove_delete_markers")]
    return any(r.get("remove_delete_markers") and not any(covers(h, r) for h in have) for r in rules_on(expected))


def notes(found: Any, expected: Any, versioning: Any, *, locked: bool = False, look: str = "") -> list[str]:
    """The plan's notes. versioning: the bucket's status now; one that never had it on has no old versions. look: the command
    that lists the old versions, where there is one ({days} is filled in)."""
    if versioning not in ("Enabled", "Suspended"):
        return []
    out = []
    for days, now in sooner(found, expected):
        line = (f"EARLIER VERSIONS ARE REMOVED FOR GOOD: {now}. With this plan S3 removes each one that was replaced or deleted more "
                f"than {day_words(days)} ago, those in the bucket already too, from its next daily run on. They cannot be brought back.")
        if locked:
            line += " A version under object lock or a legal hold stays until that ends."
        out.append(line + (f" To see them first: {look.format(days=days)}" if look else ""))
    if markers_too(found, expected):
        out.append("Delete markers with nothing left under them are removed too. No file is lost or comes back by that.")
    return out


__all__ = ["files_go", "files_sooner", "markers_too", "notes", "sooner", "uploads_go", "uploads_sooner", "versions_go", "why_name"]
