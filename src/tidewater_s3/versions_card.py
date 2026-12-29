"""One file's versions on the Files card, with the command that brings one back.

Built from what tw-s3 versions reads (versions.look): one call to S3 a page, never one for each version, on the person's own
sign-in. A file's row on the files page (file_buttons.py) opens it. The console never restores: the command is for the
person's own terminal, as every files command is.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from tidewater_toolkit import pages as P

from . import dates as DATES
from . import files as FILES
from . import shown as NAMES
from . import versions as VERSIONS
from .express_name import is_express

PAGE = VERSIONS.DEFAULT_LIMIT      # versions and delete markers a page of the card asks for
RESTORE_LABEL = "Bring back the newest earlier version"
RESTORE_DETAILS = "A copy of it becomes the newest version. For another version, put its ID from the list in place of this one."


def address(bucket: str, key: str, after: str = "") -> str:
    """The page of one file's versions: the Files card's own address with the file's whole name as prefix and versions=1.
    after: the next page's mark. A console that puts a folder in prefix's place gets that folder (asked)."""
    return (f"/v1/pages/buckets/{bucket}/files?prefix={quote(key, safe='')}&versions=1"
            + (f"&after={quote(after, safe='')}" if after else ""))


def opens(bucket: str, key: str) -> bool:
    """Whether a file's row can open its versions: not in a directory bucket, which keeps none, nor for a folder's own marker."""
    return not is_express(bucket) and not key.endswith("/")


def asked(query: dict[str, str]) -> str:
    """The file whose versions the query asks for, "" when it asks for a folder."""
    key = query.get("prefix", "")
    return key if query.get("versions") == "1" and not key.endswith("/") else ""


def _row(v: dict[str, Any]) -> dict[str, Any]:
    now = "" if not v["latest"] else "deleted now" if v["deleted"] else "the file as it is now"
    small = [] if v["deleted"] else [FILES.class_words(v["storage_class"]), FILES.ARCH.words(v.get("archive"))]
    row = P.row(f"v:{v['version_id']}", DATES.with_age(v["modified"], v["days"]),
                "delete marker" if v["deleted"] else FILES.size_words(v["size"]), "ok" if v["latest"] else "idle",
                details="; ".join(filter(None, (now, *small, f"version ID {v['version_id']}"))))
    return {**row, "file": True}


def page(doc: dict[str, Any]) -> dict[str, Any]:
    """The title, line, rows and commands of one answer of versions.look (without --at)."""
    bucket, key = doc["bucket"], doc["key"]
    folder = key[:key.rfind("/") + 1]
    rows = [_row(v) for v in doc["entries"]]      # keys "v:ID", so the rows that lead elsewhere share none
    if not doc["first_page"]:
        rows.insert(0, P.row("first", "First page", "more", "idle", open=address(bucket, key)))
    if doc["next"]:
        rows.append(P.row("next", "Next page", "more", "idle", open=address(bucket, key, doc["next"])))
    rows.append(P.row("folder", "Back to the folder", "folder", "idle",
                      open=f"/v1/pages/buckets/{bucket}/files?prefix={quote(folder)}"))
    said = [f"Versions of {NAMES.visible(key)}, newest first."]
    if doc["next"]:
        said.append(f"A page stops at {PAGE}; there are more on the next page.")
    if any(v["deleted"] for v in doc["entries"]):
        said.append(FILES.MARKER_LISTED)
    if any(v["version_id"] == "null" for v in doc["entries"]):
        said.append(FILES.NULL_LISTED)
    facts = []
    if doc["pick"]:
        command = f"tw-s3 restore --profile {FILES.PROFILE} {FILES._names(bucket, key, doc['pick'])}"
        facts.append({**P.fact(RESTORE_LABEL, command, RESTORE_DETAILS), "copy": True})
    elif doc["first_page"] and not doc["next"]:
        said.append("There is no earlier version to bring back.")
    return {"title": f"Versions of {NAMES.visible(key[len(folder):])}", "line": " ".join(said), "rows": rows,
            "empty": "No versions on this page.", "facts": facts}


def look(client: Any, bucket: str, owner: str, region: str, key: str, after: str = "") -> dict[str, Any]:
    """Read one page of the file's versions on the given sign-in, as a page. FILES.FilesRefused as tw-s3 versions."""
    return page(VERSIONS.look(client, bucket, owner, region, key, limit=PAGE, after=after))


__all__ = ["PAGE", "address", "asked", "look", "opens", "page"]
