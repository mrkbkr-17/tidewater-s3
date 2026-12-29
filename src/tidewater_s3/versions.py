"""One file's versions and delete markers, a page at a time, newest first, and picking the one to restore (tw-s3 versions), on
the person's own sign-in.

A file written every few minutes has thousands of versions. tw-s3 files --versions lists a folder, so such a file fills page
after page of it. This lists the one file: one call to S3 a page, never one for each version. --at finds the version that was
the file at a time, a thousand versions a call. It only reads; the restore is tw-s3 restore's.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any

from . import dates as DATES
from . import files as FILES
from .express_name import is_express
from .overview import plural
from .state import when_text

DEFAULT_LIMIT = 50
TIMES = "a day like 2026-12-01 (its end), or a time like \"2026-12-01 14:30\", in this machine's time zone, or 2026-12-01T14:30:00Z"


def moment(asked: str) -> datetime:
    """The time --at names. A day alone is its last second, so that it finds the file as it was when the day ended."""
    text = asked.strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}([ T]\d{2}:\d{2}(:\d{2})?(Z|[+-]\d{2}:\d{2})?)?", text):
        raise FILES.FilesRefused(f"Give --at {TIMES}.")
    try:
        t = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if len(text) == 10:
            t += timedelta(days=1, seconds=-1)
        elif text.count(":") == 1 or (t.tzinfo and text.count(":") == 2 and text[-1] != "Z"):
            t += timedelta(seconds=59)          # a time as the listing shows it, which leaves the seconds out
        return t.astimezone(timezone.utc)
    except (ValueError, OverflowError) as e:
        raise FILES.FilesRefused(f"There is no such time as {FILES._visible(text)}. Give --at {TIMES}.") from e


def _restore(bucket: str, key: str, version: dict[str, Any] | None) -> str | None:
    """The command that brings a version back; None when there is nothing to bring back (it is the file as it is now)."""
    return None if version is None or version["latest"] else f"tw-s3 restore {FILES._names(bucket, key, version['version_id'])}"


def look(client: Any, bucket: str, owner: str, region: str, key: str, *, limit: int = DEFAULT_LIMIT, after: str = "",
         at: str = "", now: datetime | None = None) -> dict[str, Any]:
    """One page of a file's versions and delete markers, newest first; after: the next page's mark from the last answer. With
    at: only the version that was the file then (and the delete marker over it, when it was deleted then)."""
    FILES.check_key(key)
    if not 1 <= limit <= FILES.PAGE_MAX:
        raise FILES.FilesRefused(f"Give --limit from 1 to {FILES.PAGE_MAX}.")
    if at and after:
        raise FILES.FilesRefused("Give --at or --after, not both: --at looks through every page by itself.")
    if is_express(bucket):
        raise FILES.FilesRefused(f"{bucket} is a directory bucket, and S3 keeps no older versions there. Use tw-s3 files to see "
                                 "the file as it is.")
    now = now or datetime.now(timezone.utc)
    then = moment(at) if at else None
    found, mark, looked, state, undated = [], "", 0, None, 0
    if then is None:
        found, _, mark = FILES.version_page(client, bucket, owner, key, limit, after)
        looked = len(found)
    else:
        wanted, state = FILES._iso(then), "not yet"
        for rows in FILES.every_version(client, bucket, owner, key):
            looked += len(rows)
            undated += sum(not v["modified"] for v in rows)
            for v in rows:
                if not v["modified"] or v["modified"] > wanted:
                    continue
                if state == "not yet":
                    state = "deleted" if v["deleted"] else "there"
                if not found or not v["deleted"]:
                    found.append(v)
                if not v["deleted"]:
                    break
            if found and not found[-1]["deleted"]:
                break
    if not looked and not after:
        raise FILES.FilesRefused(f"S3 has no version of a file named {FILES._visible(key)} in {bucket}. Check the name; for a "
                                 f"folder: tw-s3 files {FILES._names(bucket, FILES.clean_prefix(key))} --versions")
    if undated:
        raise FILES.FilesRefused(f"S3 gives no date for {undated} of the {plural(looked, 'version')} and delete markers looked at, so which "
                                 f"one was the file then cannot be told. See them all: tw-s3 versions {FILES._names(bucket, key)}")
    if then is not None:
        pick = next((v for v in found if not v["deleted"]), None)
    else:
        pick = None if after else next((v for v in found if not v["deleted"] and not v["latest"]), None)
    return {"bucket": bucket, "region": region, "key": key,
            "entries": [{**v, "days": DATES.days_since(v["modified"], now)} for v in found],
            "count": len(found), "looked_at": looked, "next": mark or None, "first_page": not after,
            "asked_time": FILES._iso(then) if then else None, "state_then": state,
            "pick": pick["version_id"] if pick else None, "restore_command": _restore(bucket, key, pick)}


def _line(v: dict[str, Any]) -> str:
    what = "delete marker" if v["deleted"] else f"{FILES.size_words(v['size'])}, {FILES.class_words(v['storage_class'])}"
    if v.get("archive"):
        what += f" ({FILES.ARCH.words(v['archive'])})"
    return f"  {v['version_id']}  {DATES.with_age(v['modified'], v['days'])}  {what}" + ("  (current)" if v["latest"] else "")


REMOVED = "A version that a rule or a person removed for good is not listed, so the file may have been another one then."


def _then_lines(doc: dict[str, Any]) -> list[str]:
    """What --at found, and the command that brings it back."""
    when, name = when_text(doc["asked_time"]), FILES._visible(doc["key"])
    if doc["state_then"] == "not yet":
        return [f"No version S3 has of {name} is as old as {when}: the file was not there yet, or what was there is removed for good "
                "since.", f"Looked at {plural(doc['looked_at'], 'version')} and delete markers."]
    lines = [_line(v) for v in doc["entries"]]
    if doc["state_then"] == "deleted":
        lines.insert(0, f"At {when} the file was deleted" + (": the delete marker, and the version from before it:" if doc["pick"] else
                                                            ", and no version from before that is left:"))
    else:
        lines.insert(0, f"At {when} the file was this version:")
    if doc["restore_command"]:
        lines.append(f"To bring it back: {doc['restore_command']}")
        lines.append("A copy of it becomes the newest version; tw-s3 restore says what that replaces, if anything.")
    elif doc["pick"]:
        lines.append("That is the file as it is now, so there is nothing to bring back.")
    return [*lines, REMOVED]


def text(doc: dict[str, Any], limit: int = DEFAULT_LIMIT) -> str:
    """A file's versions as the terminal prints them, or, when a time was asked for, the one version from then."""
    where = f"s3://{doc['bucket']}/{FILES._visible(doc['key'])}"
    names = FILES._names(doc["bucket"], doc["key"])
    lines = [f"Versions of {where}" + ("" if doc["asked_time"] else ", newest first")]
    if doc.get("example"):
        lines.append(FILES.SAMPLE_NOTE)
    if doc["asked_time"]:
        return "\n".join([*lines, *_then_lines(doc)])
    lines += [_line(v) for v in doc["entries"]] or ["  no more: the page before was the last"]
    if any(v["deleted"] for v in doc["entries"]):
        lines.append(FILES.MARKER_LISTED)
    if any(v["version_id"] == "null" for v in doc["entries"]):
        lines.append(FILES.NULL_LISTED)
    if doc["next"]:
        lines.append(f"This page is full. Older ones, if there are more: tw-s3 versions --after {FILES.shell_word(doc['next'])} --limit {limit} {names}")
    if doc["first_page"]:
        if doc["restore_command"]:
            lines.append(f"To bring back the newest older version: {doc['restore_command']} (or another ID from the list)")
        elif not doc["next"]:
            lines.append("There is no older version to bring back.")
        lines.append(f"To find the version of a day: tw-s3 versions --at YYYY-MM-DD {names}")
        lines.append("What the old ones cost a month, and the rule that would trim them: "
                     + FILES.cost_command(doc["bucket"], doc["key"]))
    return "\n".join(lines)


__all__ = ["DEFAULT_LIMIT", "look", "moment", "text"]
