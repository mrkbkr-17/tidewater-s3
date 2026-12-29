"""The table "Buckets to know about" on Settings, Amazon S3, and its file (docs/manage-many.md): the buckets the last run left out, the managed
ones whose Owner or Project doesn't follow the naming rule, and those that can't be chosen.

Worked out from what is kept each time it is asked, so a row goes away by itself once there is nothing more to know. Asks AWS nothing.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Collection
from typing import Any

from tidewater_toolkit.cells import harmless

from . import manage_list as L
from .manage_tags import MANAGED
from .recipe import TAG_OWNER, TAG_PROJECT, is_normal_name

FILE = "/v1/pages/manage-many/notes"        # under /v1/pages/, as the console takes a list's file only from there
FILE_NAME = "tidewater-buckets"             # the console adds the day
HEADINGS = ("Bucket", "Region", "Managed", "Reason")
NOT_THE_RULE = "{tag} doesn’t follow the naming rule"
UTF8_MARK = chr(0xFEFF)     # first in the file: a spreadsheet then reads it as UTF-8


def rows(buckets: L.Buckets, left: list[dict[str, Any]], alone: Collection[str]) -> list[dict[str, Any]]:
    """Every row, each bucket once: those that can be chosen, the managed ones, those that can't be chosen; by name within each.
    left: what the last run's Check left out. alone: the reasons for which a bucket can still be chosen on its own."""
    if buckets.state != "ok":
        return []
    can_choose = {r["bucket"] for r in buckets.of(L.OFF)}
    # One that is managed, gone from the account or not to be chosen since then is no longer here: the kept check knows better.
    left = [r for r in left if r["bucket"] in can_choose and r["reason"] != MANAGED]
    first = [{**_row(r, False, r["why"]), "alone": True} for r in left if r["reason"] in alone]
    managed = [_row(b, True, why) for b in buckets.entries if (why := _names_wrong(b))]
    cannot = [_row(r, False, r["why"]) for r in left if r["reason"] not in alone]
    cannot += [_row(r, False, L.why_not(r["kind"], r)) for r in buckets.of(L.CANT)]
    return [row for group in (first, managed, cannot) for row in sorted(group, key=lambda r: r["bucket"])]


def _row(bucket: dict[str, Any], managed: bool, reason: str) -> dict[str, Any]:
    return {"bucket": bucket["bucket"], "region": bucket.get("region") or "", "managed": managed, "reason": reason}


def _names_wrong(entry: dict[str, Any]) -> str:
    """Which of a managed bucket's two names don't follow the naming rule; "" when both do, or it isn't Tidewater's or is gone."""
    tags = entry.get("tags")
    if entry.get("theirs") or entry.get("status") == "missing" or not isinstance(tags, dict):
        return ""
    return ". ".join(NOT_THE_RULE.format(tag=tag) for tag in (TAG_OWNER, TAG_PROJECT) if tag in tags and not is_normal_name(tags[tag]))


def page(state: str, every: list[dict[str, Any]], words: str, at: Any) -> dict[str, Any]:
    """One page of the table, with the search in name, region and reason."""
    asked = words.strip().casefold()
    found = [r for r in every if asked in f"{r['bucket']} {r['region']} {r['reason']}".casefold()]
    return {"state": state, "q": words, "all": len(every), **L.paged(found, at, L.PAGE),
            "file": {"source": FILE, "name": FILE_NAME, "whole": True}}


def as_file(every: list[dict[str, Any]], read_at: str | None) -> dict[str, Any]:
    """The table as a file, in the console's shape of "A list as a file": always every row, in one part."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(HEADINGS)
    for r in every:     # names, regions and tags come from outside: no cell may run as a formula
        writer.writerow([harmless(c) for c in (r["bucket"], r["region"], "Yes" if r["managed"] else "No", r["reason"])])
    return {"kind": "csv", "text": UTF8_MARK + out.getvalue(), "rows": len(every), "after": None, "total": len(every), "read_at": read_at}
