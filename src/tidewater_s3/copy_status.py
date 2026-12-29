"""Whether S3 Replication copied one file, from HeadObject's ReplicationStatus, and how that reads in words. Nothing here
calls AWS. S3 has no mark for a copy that takes too long: a file still PENDING LATE_HOURS after it was written is late.

S3 marks a file when a replication rule covers it as it is written: PENDING, then COMPLETED or FAILED (with several
destinations FAILED as soon as one failed, COMPLETED when all have it). The copy itself is marked REPLICA. No mark means no
rule covered the file when it was written. S3 does not try a failed file again by itself and does not say why it failed.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

LATE_HOURS = 24      # S3 copies most files within minutes, large ones within hours

COMPLETED, PENDING, FAILED, COPY, NONE, OTHER, NOT_READ = (
    "completed", "pending", "failed", "copy", "none", "other", "not-read")
KINDS = (COMPLETED, PENDING, FAILED, COPY, NONE, OTHER, NOT_READ)
# S3 answers COMPLETED; its API description also has COMPLETE.
STATUSES = {"COMPLETED": COMPLETED, "COMPLETE": COMPLETED, "PENDING": PENDING, "FAILED": FAILED, "REPLICA": COPY}
WORDS = {COMPLETED: "copied", PENDING: "waiting to be copied", FAILED: "COPY FAILED", COPY: "is itself a copy",
         NONE: "not set to be copied", OTHER: "a copy status this tool does not know",
         NOT_READ: "copy status not read (your sign-in may not read this file, or it is gone)"}


def of_head(head: dict[str, Any]) -> str:
    """The copy state of one file from S3's HeadObject answer; NONE when S3 gives no status."""
    status = head.get("ReplicationStatus")
    return STATUSES.get(str(status).upper(), OTHER) if status else NONE


def is_late(modified: Any, now: datetime) -> bool:
    """modified: when the version was written, as the listing says it. A time that cannot be read is not called late."""
    try:
        at = datetime.fromisoformat(str(modified).replace("Z", "+00:00"))
    except ValueError:
        return False
    return (at if at.tzinfo else at.replace(tzinfo=timezone.utc)) < now - timedelta(hours=LATE_HOURS)


def mark_late(doc: dict[str, Any], now: datetime) -> None:
    """Adds replication_late to each waiting file or version of a listing."""
    for f in [*([doc["folder_marker"]] if doc.get("folder_marker") else []), *doc["files"]]:
        for e in f["versions"] if doc["versions"] else [f]:
            if e.get("replication") == PENDING:
                e["replication_late"] = is_late(e["modified"], now)


def words(entry: dict[str, Any]) -> str:
    """A file's copy state in a few words, with LATE when mark_late found it so."""
    return WORDS[entry["replication"]] + (f", LATE (over {LATE_HOURS} hours)" if entry.get("replication_late") else "")


def explained(entries: list[dict[str, Any]], bucket: str, own: bool = True) -> list[str]:
    """Lines under a listing: what the states in it mean and what to do, failed ones first. entries: the files or versions
    that have a state. bucket: as a command takes it. own: not another account's, whose settings tw-s3 does not read."""
    kinds = [e["replication"] for e in entries]
    late = [e for e in entries if e.get("replication_late")]
    why = f"tw-s3 copy-jobs {bucket}"
    again = f"tw-s3 replicate {bucket} DEST --existing, with the folder and options the rule has now"
    out = []
    if n := kinds.count(FAILED):
        out += [f"Copy failed ({n} here): S3 gave up on {'it' if n == 1 else 'them'}, does not try again by itself and does "
                "not say why. The file here is fine.",
                "  Usual causes: the destination bucket is gone, has versioning off or refuses the replication role; the "
                "role may not use a KMS key; or this bucket has object lock and the destination has not.",
                *([f"  See what is wrong now: {why} names the cause it finds, with what to do."] if own else []),
                f"  Fix the cause, then copy again: {again}. It takes every failed and never copied file; see the cost first."]
    if n := len(late):
        out.append(f"Late ({n} here): written more than {LATE_HOURS} hours ago and still not copied, though S3 needs minutes, or hours "
                   f"for large files. {'It has' if n == 1 else 'They have'} no copy at the destination yet."
                   + (f" See what is wrong: {why} names the cause it finds, and any one-time copy still at work." if own else
                      " Check the destination and the replication role."))
    if kinds.count(PENDING) > len(late):
        out.append(f"Waiting to be copied: usually minutes, hours for large files. Over {LATE_HOURS} hours is late.")
    if NONE in kinds:
        out.append("Not set to be copied: no replication rule covered the file when it was written (there was none, it was "
                   "paused, or it leaves this file out)." + ("" if FAILED in kinds else
                                                            f" To copy files already here: {again}."))
    return out
