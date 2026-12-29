"""The undo note: what an apply made, what it did not, and how to go back, written before the first change.

Every apply writes one. It is written once all of apply's own checks
that need no AWS write have a chance to run, then again after every call, then a last time with the outcome, so
an apply stopped part-way (a failed call, a lost network, the process killed) still leaves a note saying which
calls were made, which failed and which were never made, the bucket's settings as the plan read them (before),
and the steps that undo it. When the note cannot be written, apply makes no change at all.

A note for an apply refused or failed before any call is removed again: nothing was changed, so nothing to undo.

An apply whose outcome could not be written (the disk turned read-only or filled up meanwhile) keeps it in memory for as
long as its process lives: a service that runs on writes it into the note at its next look, once the disk works again
(owed(), which settle() calls first), so the note then says what was made for sure and not "stopped".
A command in a terminal has ended by then; its answer said what was made.

An apply whose process was killed (a restart, a crash, a power cut) cannot write its outcome. While it runs it holds
a lock file beside its note (alive.py); settle() finds the notes nobody holds any more and writes "stopped" in them, with
the call that was under way as "unknown". It makes no AWS call and repeats nothing.

Notes live in the state folder (setting state_dir), in undo/, owner-only, newest KEEP of them kept (KEEP_ADOPTED of buckets managed). They hold
the plan as applied (the same file a plan file is) and no secrets. Nothing here talks to AWS.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

from . import alive as ALIVE
from . import undo_name as UNDO_NAME
from .depth import loads as read_json
from .keep import why, write_whole
from .plan import Plan, PlanError
from .retries import perhaps_made
from .state import when_text
from .step_names import step_name

__all__ = ["KIND", "MAYBE_MORE", "RUNNING_SECONDS", "UndoNote", "UndoNoteError", "ahead", "cut_short", "cut_unplanned", "ended", "folder_for",
           "is_undo", "last_unclear", "made_bucket", "made_here", "made_this", "maybe_more", "names", "no_way", "only_apply", "only_bucket", "other_change", "owed", "planned_again", "running", "set_seen",
           "Stopped", "settle", "spent", "steps", "stopped_before", "stopped_request", "under_way", "undo_begun", "when"]

KIND = "tidewater-s3/undo"
VERSION = 1
FOLDER = "undo"
KEEP = 200
KEEP_ADOPTED = 1000           # notes of buckets managed, counted apart: managing hundreds at once pushes no other note out
SPARE_BYTES = 16 * 1024
AHEAD_SECONDS = 5 * 60        # two clocks this close count as the same
RUNNING_SECONDS = 15 * 60     # a note with no outcome and no lock file (an older version's) may be running this long
OWED_KEEP = 50                # outcomes kept in memory for notes that could not be written; the oldest goes first
NOTHING = "Nothing was changed, so there is nothing to undo."
MAYBE_MORE = ("That goes by the undo note: if the disk turned read-only or filled up during the apply, the note stopped "
              "there and more may have been made. Look at what is there first.")


# Applies with no way back: why, and what can be done instead.
NO_WAY = {
    "delete": "a deleted bucket cannot be brought back; make a new one with tw-s3 new",
    "stop-managing": "only Tidewater's own tags were removed, so there is nothing to put back; to manage the bucket again, use "
                     "tw-s3 adopt NAME --only-tags",
    "lock": "object lock can never be turned off again; leave it on",
    "adopt": "taking an adoption back would loosen the bucket, which this tool never does; change it with "
             "tw-s3 change instead, or let the bucket go with tw-s3 stop-managing",
    "fix": "taking a repair back would loosen the bucket, which this tool never does; change it with "
           "tw-s3 change instead",
}
# Taking a storage rule back stops new moves only.
MOVED_STAY = ("Files S3 has moved to another storage class by then stay there, and are charged for that class's minimum days. Move "
              "one back with tw-s3 class {bucket} KEY STANDARD --apply; one in Glacier Flexible Retrieval or Deep Archive must "
              "be restored from the archive first.")
REMOVED_STAY = "Earlier versions S3 has removed by then are gone for good; undoing the rule only stops it from removing more."
NO_WAY_TABLES = {
    "delete": "a deleted table bucket cannot be brought back; make a new one with tw-s3 tables new",
    "namespace": "this tool does not remove a namespace from a table bucket in use; remove it with your engine",
}


class UndoNoteError(Exception):
    """The note could not be written."""


def folder_for(state_dir: str | os.PathLike[str]) -> Path:
    """Where the undo notes are kept, in the state folder."""
    return Path(state_dir).expanduser() / FOLDER


def made_bucket(folder: str | os.PathLike[str], checksum: str) -> bool:
    """Whether an earlier apply of this very plan (its checksum) made, or may have made, its CreateBucket call: the
    service then finishes that bucket (resume) rather than refuse its name as taken.
    A note that cannot be read counts for nothing."""
    try:
        paths = sorted(Path(folder).glob("*.json"))
    except OSError:
        # The docstring: notes that cannot be read count for nothing.
        return False
    for path in paths:
        try:
            doc = read_json(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            # The docstring: a note that cannot be read counts for nothing.
            continue
        if not isinstance(doc, dict) or doc.get("kind") != KIND or doc.get("plan_checksum") != checksum:
            continue
        calls = doc.get("calls") if isinstance(doc.get("calls"), list) else []
        if any(isinstance(c, dict) and c.get("operation") == "CreateBucket" and c.get("made") in ("yes", "unknown")
               for c in calls):
            return True
    return False


def when(text: Any) -> float | None:
    """A note's time (started, finished) in seconds, or None when it is not one."""
    try:
        return datetime.strptime(str(text), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


def made_this(folder: str | os.PathLike[str], bucket: str, account_id: str, region: str, tags: dict[str, str],
              created: datetime | None) -> bool:
    """Whether the bucket that is there now is the one a creation of this tool made before it stopped. A note outlives its
    bucket, and somebody else's can have the name since: so it counts only while the bucket has no tags (tags: its own, without
    AWS's) and was made while that creation ran (created: S3's date; None, so not known, is a no)."""
    if tags or created is None:
        return False
    at = created.timestamp()
    return any(began is not None and began - AHEAD_SECONDS <= at <= began + RUNNING_SECONDS
               for began in (when(doc.get("started")) for doc in _unfinished(folder, bucket, account_id, region)))


def made_here(folder: str | os.PathLike[str], bucket: str, account_id: str, region: str, action: str = "create",
              operation: str = "CreateBucket") -> bool:
    """Whether an apply of this tool that did not finish made, or may have made, its first change (operation) to a bucket of
    this name, in this account and region, by its undo notes. A new bucket whose apply stopped before its tag call has no
    ManagedBy tag, and the note's undo (tw-s3 delete) must still work (made_this says whether it is that very bucket); a lock
    turned on before its record tag failed is recorded by the same lock plan."""
    return any(True for _ in _unfinished(folder, bucket, account_id, region, action, operation))


def _unfinished(folder: str | os.PathLike[str], bucket: str, account_id: str, region: str, action: str = "create",
                operation: str = "CreateBucket") -> Iterator[dict[str, Any]]:
    """The notes made_here goes by: of applies that failed or stopped after this change. An apply that finished is no evidence,
    as its tags were written; nor is a note that cannot be read."""
    for _, doc in _each(folder):
        if doc.get("action") == action and doc.get("status") in ("failed", "stopped", "applying") and \
                (doc.get("bucket"), doc.get("account_id"), doc.get("region")) == (bucket, account_id, region) and \
                any(c.get("operation") == operation and c.get("made") in ("yes", "unknown") for c in _rows(doc)):
            yield doc


def last_unclear(folder: str | os.PathLike[str], bucket: str, account_id: str, region: str, action: str, operation: str) -> bool:
    """Whether the newest apply of this kind on this bucket got no clear answer to this call, so it may have been made (a
    copy job that would be paid for twice, say)."""
    for _, doc in reversed(_all(folder, action=action, bucket=bucket, account_id=account_id, region=region)):
        return any(c.get("operation") == operation and c.get("made") == "unknown" for c in _rows(doc))
    return False


def _iso(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def _cmd(*words: Any) -> str:
    return "tw-s3 " + " ".join(str(w) for w in words if w not in (None, ""))


def no_way(plan: Plan) -> str | None:
    """Why this kind of apply cannot be taken back (tw-s3 undo refuses with it), or None when it can."""
    return NO_WAY_TABLES.get(str(plan.request.get("do"))) if plan.action == "tables" else NO_WAY.get(plan.action)


def _locked(plan: Plan) -> list[str]:
    """What the default lock this plan sets, or records, leaves locked whatever is undone."""
    from .recipe import lock_for_good
    lock = plan.expected.get("object_lock") or {}
    return lock_for_good(lock["mode"], lock.get("days")) if lock.get("mode") else []


def _replaced(plan: Plan) -> str:
    """The level this grant took the place of, when giving that level again is the way back: one grantee, one grant
    gone, at another level than the new one and with today's rights. "" otherwise."""
    from .grants import LEVEL_OF, grants
    try:
        had, has = grants((plan.before or {}).get("tags") or {}), grants(plan.expected.get("tags") or {})
    except Exception:
        return ""       # a record changed by hand: the note names the plain way back
    gone = [g for g in had if g not in has]
    if len(gone) != 1 or gone[0].older or gone[0].principal != plan.request.get("principal"):
        return ""
    level = LEVEL_OF[gone[0].mode]
    return "" if level == LEVEL_OF.get(str(plan.request.get("mode"))) else level


def _level(mode: Any) -> Any:
    """The word a person types for a grant's saved level: read for r, write for w, read-write for rw."""
    return {"r": "read", "w": "write", "rw": "read-write"}.get(mode, mode)


def steps(plan: Plan, made: bool) -> list[str]:
    """How to go back, one plain line each, for this plan's action. made: whether any call was made."""
    b, req, action = plan.bucket, plan.request, plan.action
    if not made:
        return [NOTHING]
    look = "The bucket's settings before this apply are under before in this note."
    if action == "create":
        lines = [f"Delete the new bucket once it holds nothing: {_cmd('delete', b)} (the name is typed back)."]
        if any(c.operation == "PutObjectLockConfiguration" for c in plan.calls):
            lines += ["Object lock itself cannot be turned off again for this bucket.", *_locked(plan)]
        return lines
    if action == "delete":
        return ["A deleted bucket cannot be brought back. Make a new one with tw-s3 new; the name may be taken by "
                "then."]
    if action == "stop-managing":
        return [f"To manage the bucket again: {_cmd('adopt', b, '--only-tags')} with its owner, project and environment. {look}"]
    if action == "lock":
        return ["Object lock cannot be turned off again, and this tool does not change a lock once it is on.", *_locked(plan),
                "Versions that were in the bucket before the lock was turned on are not locked by it."]
    if action in ("grant", "revoke"):
        if action == "revoke" and "kms_grants" in plan.expected and \
                plan.expected.get("tags") == (plan.before or {}).get("tags") and not req.get("access_point"):
            return ["Only an old key permission of someone with no recorded access was taken away. It is not put back; give "
                    "them access again if they need it."]
        other = "revoke" if action == "grant" else "grant"
        who = req.get("principal") or " ".join(map(str, req.get("principals") or []))
        line = _cmd(other, b, who, req.get("mode"))
        if action == "grant" and (level := _replaced(plan)):
            line = _cmd("grant", b, who, level)      # the level it replaced, given again, replaces this one
        if req.get("folder"):
            line += f" --folder {req['folder']}"
        if req.get("access_point"):
            line += f" --access-point {req['access_point']}"
        return [f"Take it back with {line} --apply."]
    if action == "empty":
        if req.get("stop"):
            return [f"Start emptying again with {_cmd('empty', b, '--apply', '--confirm', b)}."]
        return [f"Stop emptying with {_cmd('empty', b, '--stop', '--apply')}. What S3 removed already is gone."]
    if action == "limit":
        old = ((plan.before or {}).get("tags") or {}).get("TwSizeLimitGB")
        return [f"Put the limit back with {_cmd('limit', b, old or 'off', '--apply')}."]
    if action == "metrics":
        on = bool(plan.expected.get("request_metrics"))
        return [f"Turn request metrics {'off' if on else 'on'} again from the bucket page."]
    if action == "lens":
        return [f"Turn S3's free daily report {'off' if req.get('on') else 'on'} again in Settings > S3."]
    if action == "scan":
        was, now = (plan.before or {}).get("tags") or {}, plan.expected.get("tags") or {}
        if was.get("TwScan") == now.get("TwScan") and was.get("TwScanDeny") != now.get("TwScanDeny"):
            # Only whether marked files are blocked changed (marked_files.py): turning the scanning off is not the way back.
            return [f"{'Stop blocking' if now.get('TwScanDeny') else 'Block'} marked files again in the console, in all scanned buckets. {look}"]
    off = {"cors": "cors", "tiering": "tiering", "inventory": "inventory", "scan": "scan",
           "backup": "backup", "replicate": "replicate"}
    if action in off:
        turned_off = (req.get("schedule") == "off" or req.get("choice") == "off" or req.get("shape") == "off"
                      or req.get("frequency") == "off" or req.get("destination") == "off" or req.get("on") is False)
        if turned_off:
            return [f"Turn it on again with tw-s3 {off[action]} {b} and the choices it had before. {look}"]
        return [f"Turn it off with {_cmd(off[action], b, 'off', '--apply', '--confirm', b)}. {look}"]
    if action == "network":
        if req.get("choice") == "only":
            return [f"Let every network in again with {_cmd('network', b, 'any', '--apply')}."]
        return [f"Limit it again with tw-s3 network {b} only and the endpoints it had. {look}"]
    if action == "access-point":
        point = req.get("point") or req.get("name") or ""
        if req.get("do") == "add":
            return [f"Remove the point with {_cmd('access-point', b, 'remove', point, '--apply', '--confirm', b)}."]
        if req.get("do") in ("grant", "revoke"):
            # A grant on a point, or one taken back: the point itself stays, so the way back is the other of the two, as
            # tw-s3 undo plans it.
            other = "revoke" if req["do"] == "grant" else "grant"
            return [f"Take it back with {_cmd(other, b, req.get('principal'), _level(req.get('grant_mode')), '--access-point', point, '--apply')}."]
        record = (((plan.before or {}).get("point") or {}).get("tags")) or {}
        folder = record.get("TwFolder", "")
        line = _cmd("access-point", b, "add", req.get("short") or "SHORT-NAME",
                    *(("--folder", folder) if folder not in ("", "/") else ()),
                    *(("--mode", record["TwMode"]) if record.get("TwMode") else ()),
                    *(("--vpc", record["TwVpc"]) if record.get("TwVpc") else ()), "--apply")
        named = "" if req.get("short") else f" (SHORT-NAME: the short name that made {point})"
        lines = [f"Add the point again with {line}{named}. Its grants must be added again too."]
        owner = str((((plan.before or {}).get("tags")) or {}).get("Owner") or "").lower()
        if req.get("short") and point == f"{owner}-{req['short']}":     # named before names had the project and environment
            lines.append(f"To keep the name {point}, use tw-s3 undo with this file instead.")
        return lines
    if action == "notify":
        return [f"Plan the bucket's notifications back as they were. {look}"]
    if action == "tables":
        if req.get("do") == "new":
            lines = [f"Delete the new table bucket, if it was made, while it holds no tables: "
                     f"{_cmd('tables', 'delete', b, '--apply', '--confirm', b)} (its empty namespaces go with it)."]
            if any(c.operation == "PutKeyPolicy" for c in plan.calls):
                lines.append("The region key's policy keeps its statement for S3 Tables maintenance: it lets "
                             "maintenance use the key for this account's table buckets only, which others may need.")
            if any(c.operation == "CreateCatalog" for c in plan.calls):
                lines.append(f"Turn the analytics integration off again with "
                             f"{_cmd('tables', 'analytics', 'off', '--region', plan.region, '--apply')}.")
            return lines
        return ["Plan the table bucket back with tw-s3 tables; a deleted table bucket cannot be brought back."]
    # change, adopt, fix, storage
    relocked = _locked(plan) if any(c.operation == "PutObjectLockConfiguration" for c in plan.calls) else []
    moved = [MOVED_STAY.format(bucket=b)] if any(
        rule.get("Transitions") for c in plan.calls if c.operation == "PutBucketLifecycleConfiguration"
        for rule in c.parameters["LifecycleConfiguration"]["Rules"]) else []
    return [f"Plan the old values back with tw-s3 change {b}, review the plan, then apply it. {look}",
            "The nightly check reports anything left out of the recipe.", *moved, *_removed(plan), *relocked]


def _removed(plan: Plan) -> list[str]:
    """The line on old versions, for a plan whose rules remove them sooner than the bucket's own did."""
    from .removals import sooner
    was = plan.before or {}
    return [REMOVED_STAY] if (was.get("versioning") in ("Enabled", "Suspended")
                              and any(c.operation == "PutBucketLifecycleConfiguration" for c in plan.calls)
                              and sooner(was.get("lifecycle"), plan.expected.get("lifecycle"))) else []


def _made(entries: list[dict[str, Any]], unknown: bool = False) -> bool:
    """Whether anything may have changed: a call AWS accepted, one it gave no clear answer to, or one under way when
    apply was stopped."""
    return unknown or any((e.get("ok") and not e.get("skipped")) or perhaps_made(e) for e in entries)


def _way_back(plan: Plan, made: bool, name: str) -> list[str]:
    lines = steps(plan, made)
    if lines and lines[0] != NOTHING and no_way(plan) is None:
        lines.append(f"Or have it planned from this file: tw-s3 undo {name} (a dry run; add --apply to make it).")
    return lines


def _save(path: Path, doc: dict[str, Any]) -> None:
    """Write a whole note at once (a temp file, then renamed), owner-only."""
    write_whole(path, json.dumps(doc, indent=2) + "\n", prefix=".undo-")


# ------------------------------------------------------------ applies cut short (a restart, a crash, a power cut)

def _running_file(path: Path) -> Path:
    return path.with_name(f".{path.stem}.running")


def _load(path: Path) -> dict[str, Any] | None:
    """A note of this tool, or None (damaged, another file, not readable)."""
    try:
        doc = read_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        # The docstring: None for a damaged or unreadable note.
        return None
    return doc if isinstance(doc, dict) and doc.get("kind") == KIND else None


def _turn(doc: dict[str, Any] | None) -> int:
    """A note's place in the order the applies were made, whatever the clock said; 0 in a note of an older version."""
    n = (doc or {}).get("turn")
    return n if isinstance(n, int) and not isinstance(n, bool) and n > 0 else 0


def _each(folder: str | os.PathLike[str]) -> Iterator[tuple[Path, dict[str, Any]]]:
    """Every readable note by name, read one at a time: 200 of them held at once are some 35 MB, which the service then
    never gives back."""
    try:
        paths = sorted(Path(folder).glob("*.json"))
    except OSError:
        # No folder, or one that cannot be listed: no notes.
        return
    for path in paths:
        doc = _load(path)
        if doc is not None:
            yield path, doc


def _all(folder: str | os.PathLike[str], **same: Any) -> list[tuple[Path, dict[str, Any]]]:
    """Every readable note, oldest first: by its turn, as a name starts with the time and a clock can be set back.
    Notes of older versions have no turn and come first, by name. same: only the notes
    with these values, so the others are not held."""
    return sorted(((p, doc) for p, doc in _each(folder) if all(doc.get(k) == v for k, v in same.items())),
                  key=lambda n: _turn(n[1]))


def _rows(doc: dict[str, Any]) -> list[dict[str, Any]]:
    calls = doc.get("calls")
    return [c for c in calls if isinstance(c, dict)] if isinstance(calls, list) else []


def _touched(doc: dict[str, Any]) -> bool:
    """Whether AWS made, or may have made, any of the note's calls."""
    return any(c.get("made") in ("yes", "unknown") for c in _rows(doc))


def maybe_more(doc: dict[str, Any]) -> bool:
    """Whether more may have been made than this note of an apply cut short says. A disk that takes no more files leaves
    the note at its last write while the apply goes on, and nothing on that disk can tell it from a killed apply.
    Not after a call that failed or got no clear answer: none followed it."""
    rows = _rows(doc)
    return doc.get("interrupted") is True and any(c.get("made") == "no" for c in rows) and \
        not any(c.get("made") == "failed" or (c.get("made") == "unknown" and c.get("error")) for c in rows)


# ------------------------------------------------------------ outcomes a disk did not take, kept while the process lives

# Note -> its whole last version (None: nothing was made, so the note is to be removed). Only in memory: a restart loses
# it, and settle() then writes "stopped" as for any apply cut short.
_OWED: dict[Path, dict[str, Any] | None] = {}
_OWED_LOCK = threading.Lock()
_SAME = ("started", "plan_checksum", "turn", "bucket", "action")


def _owe(path: Path, doc: dict[str, Any] | None) -> None:
    with _OWED_LOCK:
        _OWED.pop(path, None)
        _OWED[path] = None if doc is None else json.loads(json.dumps(doc))
        while len(_OWED) > OWED_KEEP:
            del _OWED[next(iter(_OWED))]


def _written(path: Path, doc: dict[str, Any] | None, now: float) -> tuple[bool, dict[str, Any] | None]:
    """Try to write one owed outcome: (whether it is settled and can be forgotten, the note as written or None)."""
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return True, None               # removed since (pruned, or by hand): nothing to bring up to date
    except OSError:
        return False, None              # cannot be read now: tried again at the next look
    try:
        there = read_json(raw)
    except ValueError:
        return True, None               # damaged since: not written over
    mine = doc if doc is not None else there
    if not isinstance(there, dict) or there.get("kind") != KIND or any(there.get(k) != mine.get(k) for k in _SAME):
        return True, None               # another apply's note has the name now
    if doc is None and (there.get("status") == "applying" or there.get("interrupted") is True) and not there.get("seen"):
        path.unlink()                   # nothing was made: no note, as finish() meant
        return True, None
    if doc is None or not (there.get("status") == "applying" or (there.get("status") == "stopped" and there.get("interrupted") is True)):
        return True, None               # it has an outcome someone else wrote, or was dealt with: left as it is
    late = {**doc, "written_later": _iso(now), **{k: there[k] for k in ("seen", "planned_again") if k in there}}
    _save(path, late)
    return True, late


def owed(folder: str | os.PathLike[str], clock: Callable[[], float] = time.time) -> list[dict[str, Any]]:
    """Write the outcomes this process still owes the notes of this folder: applies that ended while the disk took no
    files. Each note gets its true last version (every call as it went, the status, the way back) and "written_later"
    with the time; one of an apply that made nothing is removed. Also over what settle() wrote in between, here or in
    another process, as that only guessed. A note that still cannot be written stays owed. Returns the notes written.
    No AWS call."""
    folder, out = Path(folder), []
    with _OWED_LOCK:
        mine = [(p, d) for p, d in _OWED.items() if p.parent == folder]
    for path, doc in mine:
        state, held = ALIVE.claim(_running_file(path), wait=0.25)
        if state == ALIVE.HELD:
            continue                    # another process is settling it right now: at the next look
        try:
            settled, late = _written(path, doc, clock())
        except OSError:
            continue                    # the disk still takes no files: it stays owed
        finally:
            if held is not None:
                held.release()
        if settled:
            with _OWED_LOCK:
                if _OWED.get(path, 0) is doc:
                    del _OWED[path]
        if late is not None:
            out.append(late)
    return out


def _old(path: Path, clock: Callable[[], float]) -> bool:
    try:
        age = clock() - path.stat().st_mtime
    except OSError:
        # Gone meanwhile: not old.
        return False
    # Dated well ahead: the clock was set back since, and waiting for it to catch up could take days.
    return age >= RUNNING_SECONDS or (age <= -RUNNING_SECONDS and _takes_locks(path.parent))


def _takes_locks(folder: Path) -> bool:
    """Whether a lock file works in this folder: then a note nobody holds one for is of no apply under way."""
    state, held = ALIVE.claim(folder / f".look-{os.getpid()}-{time.monotonic_ns()}.claim")
    if held is not None:
        held.release()
    return state == ALIVE.MINE


def ended(path: Path) -> bool:
    """Whether the apply of this note is surely over, told by its lock file and not by any clock."""
    state, held = ALIVE.take(_running_file(path))
    if held is not None:
        held.fd, fd = -1, held.fd       # only a look: the file stays for settle()
        os.close(fd)
    return state == ALIVE.LEFT or (state == ALIVE.FREE and _takes_locks(path.parent))


def _outcome(doc: dict[str, Any], name: str, now: float) -> dict[str, Any] | None:
    """The note of an apply that was killed, with its outcome; None when its plan cannot be read."""
    try:
        plan = Plan.from_dict(doc["plan"])
    except (PlanError, KeyError, TypeError, ValueError, AttributeError):
        return None
    rows = [dict(c) for c in _rows(doc)]
    if not any(c.get("made") in ("failed", "unknown") for c in rows):     # after a failure apply makes no further call
        waiting = next((c for c in rows if c.get("made") == "no"), None)
        if waiting is not None:
            waiting["made"] = "unknown"
    made = sum(c.get("made") in ("yes", "skipped") for c in rows)
    unknown = [str(c.get("operation")) for c in rows if c.get("made") == "unknown"]
    more = maybe_more({"calls": rows, "interrupted": True})
    if rows and made == len(rows):
        said = "every call was made, but the result was not read back"
    else:
        said = f"{made} of {len(rows)} calls made" + (
            f"; {step_name(unknown[0])} was next and may or may not have been made" if unknown else "") + (
            "; the rest not made, as far as this note says" if more else "; the rest never made")
    return {**doc, "calls": rows, "status": "stopped", "finished": _iso(now), "interrupted": True,
            "message": f"The tool stopped (a restart, a crash or a power cut) during this apply: {said}. "
                       + (f"{MAYBE_MORE} " if more else "") + "Nothing is made again by itself.",
            "undo": _way_back(plan, any(c.get("made") in ("yes", "unknown") for c in rows), name)}


def settle(folder: str | os.PathLike[str], clock: Callable[[], float] = time.time) -> list[dict[str, Any]]:
    """Find the applies whose process ended before they had an outcome, write it in their notes and return those notes,
    oldest first. An apply still running, here or in another process, is left alone. No AWS call; changes only notes.
    First the outcomes this process knows and could not write are written (owed): those applies were not cut short."""
    out: list[dict[str, Any]] = []
    folder = Path(folder)
    owed(folder, clock)
    try:
        paths = sorted(folder.glob("*.json"))
    except OSError:
        # No folder, or one that cannot be listed: nothing was cut short here.
        return out
    for path in paths:
        doc = _load(path)
        if doc is not None and doc.get("status") != "applying":
            continue
        if doc is None and not _empty(path):
            continue                    # damaged: goback.read_note says so when it is used
        state, held = ALIVE.take(_running_file(path))
        if state == ALIVE.FREE and _old(path, clock):
            # Its apply may be just beginning, with the name taken and the lock file still to come: held here, that apply
            # waits, or has it already and is left alone. FREE still, where the folder takes no locks: the age decides.
            state, held = ALIVE.claim(_running_file(path))
        elif state == ALIVE.FREE:
            continue
        if state == ALIVE.HELD:
            continue
        try:
            doc = _load(path)           # as it is now that nobody else writes it
            if doc is None:
                if _empty(path):        # its name was taken, then the process ended: no change can have been made
                    path.unlink(missing_ok=True)
                continue
            if doc.get("status") != "applying":
                continue
            done = _outcome(doc, path.name, clock())
            if done is not None:
                _save(path, done)
                out.append(done)
        except OSError:
            continue                    # a full disk, say: found again at the next look
        finally:
            if held is not None:
                held.release()
    for left in folder.glob(".*.claim"):        # only_apply() and only_bucket() of a process that was killed
        _state, held = ALIVE.take(left)
        if held is not None:
            held.release()
    for spare in folder.glob(".*.spare"):       # the room an apply that was killed kept for its note
        if not running(folder / f"{spare.name[1:-len('.spare')]}.json"):
            try:
                spare.unlink()
            except OSError:
                # Gone meanwhile, or not removable: the next settle tries again.
                pass
    for lock in folder.glob(".*.running"):      # left by an apply that was killed after its outcome was written
        note = _load(folder / f"{lock.name[1:-len('.running')]}.json")
        if note is not None and note.get("status") == "applying":
            continue
        _state, held = ALIVE.take(lock)
        if held is not None:
            held.release()
    return out


def _empty(path: Path) -> bool:
    try:
        return path.stat().st_size == 0
    except OSError:
        # Gone meanwhile: not an empty note.
        return False


def _ends(later: dict[str, Any], doc: dict[str, Any]) -> bool:
    """Whether a later apply settled what doc left half-done: the same request finished, its undo, or the deletion."""
    if later.get("status") not in ("done", "differs") or \
            any(later.get(k) != doc.get(k) for k in ("bucket", "account_id", "region")):
        return False
    plan = later.get("plan") if isinstance(later.get("plan"), dict) else {}
    was = doc.get("plan") if isinstance(doc.get("plan"), dict) else {}
    if later.get("action") == doc.get("action") and plan.get("request") == was.get("request"):
        return True
    return later.get("action") == "delete" or _takes_back(later, doc)


TAKES_BACK = "Takes back the "     # how the first note of every plan of tw-s3 undo starts


def _takes_back(later: dict[str, Any], doc: dict[str, Any]) -> bool:
    """Whether later is the undo of doc, by what tw-s3 undo writes in its plan."""
    plan = later.get("plan") if isinstance(later.get("plan"), dict) else {}
    notes = plan.get("notes") if isinstance(plan.get("notes"), list) else []
    return any(isinstance(n, str) and n.startswith(TAKES_BACK) and f" of {doc.get('started')} ({doc.get('action')})" in n
               for n in notes)


def is_undo(plan: Plan) -> bool:
    """Whether a plan was made by tw-s3 undo."""
    return any(n.startswith(TAKES_BACK) for n in plan.notes)


def undo_begun(folder: str | os.PathLike[str], doc: dict[str, Any]) -> bool:
    """Whether an undo of this very apply stopped part-way, or ended with nobody knowing whether it got through, and none
    finished since: the bucket may then be partly as before the apply and partly as it left it."""
    for _, later in reversed(_all(folder, **{k: doc.get(k) for k in ("bucket", "account_id", "region")})):
        if _takes_back(later, doc):
            return later.get("status") in ("failed", "stopped") and _touched(later)
    return False


def cut_short(folder: str | os.PathLike[str]) -> dict[str, dict[str, Any]]:
    """The applies cut short that may have changed something and nobody has dealt with yet: note name -> note."""
    try:         # asked on every look at the Now box: most folders hold none, so look before reading all as JSON
        if not any(b'"interrupted": true' in p.read_bytes() for p in Path(folder).glob("*.json")):
            return {}
    except OSError:
        # The quick look failed: the full read below decides.
        pass
    found = _all(folder)
    return {path.stem: doc for i, (path, doc) in enumerate(found)
            if doc.get("interrupted") is True and not doc.get("seen") and _touched(doc)
            and not any(_ends(later, doc) for _, later in found[i + 1:])}


def set_seen(folder: str | os.PathLike[str], stem: str, at: str) -> None:
    """Someone dealt with this one: the note stays, the reminder goes."""
    path = Path(folder) / f"{stem}.json"
    doc = _load(path)
    if doc is not None:
        _save(path, {**doc, "seen": at})


def _cuts(folder: str | os.PathLike[str], checksum: str) -> list[tuple[Path, dict[str, Any]]]:
    return [(p, d) for p, d in _all(folder, plan_checksum=checksum) if d.get("interrupted") is True and _touched(d)
            and d.get("planned_again") is not True]


def cut_unplanned(folder: str | os.PathLike[str], checksum: str) -> bool:
    """Whether an apply of this very plan was cut short with something made, or maybe made, and the plan was not shown
    again since. The note itself says so, as a clock set back or ahead in between would not."""
    return bool(_cuts(folder, checksum))


def planned_again(folder: str | os.PathLike[str], checksum: str) -> None:
    """This plan was just made again from how things are now: an earlier apply of it that was cut short no longer stops it."""
    for path, doc in _cuts(folder, checksum):
        try:
            _save(path, {**doc, "planned_again": True})
        except OSError:
            pass        # it stays refused, which is the safe side


def names(folder: str | os.PathLike[str]) -> frozenset[str]:
    """The notes there now, for spent(besides=)."""
    try:
        return frozenset(p.name for p in Path(folder).glob("*.json"))
    except OSError:
        # No folder, or one that cannot be listed: no names.
        return frozenset()


def ahead(folder: str | os.PathLike[str], name: str, now: float) -> bool:
    """Whether a note is dated after now: the clock was ahead when it was written, or is behind now."""
    return _began(Path(folder) / name) > now + AHEAD_SECONDS


def spent(folder: str | os.PathLike[str], checksum: str, since: float = 0.0, *, file_time: int | None = None,
          besides: frozenset[str] = frozenset()) -> str | None:
    """The undo file of an apply of this very plan that began at or after since (seconds) and changed something: the plan
    was made once and is not made again, even when the bucket has gone back to how it was before it. A new bucket's plan
    counts only once it was finished, as applying it again is how a half-made bucket is finished. No clock tells a
    plan from the same one planned again, so since is when this copy was planned.
    file_time: the plan file's own time (ns); a note that names it is of that very file, also when the clock was set back
    between saving and applying it. besides: notes that do not count."""
    for path, doc in reversed(_all(folder, plan_checksum=checksum)):
        same_file = file_time is not None and doc.get("plan_file_time") == file_time
        if path.name in besides or \
                (not same_file and _began(path) + 0.001 < since) or not any(c.get("made") == "yes" for c in _rows(doc)):    # perhaps made: the bucket itself tells
            continue
        if doc.get("status") == "done" or (doc.get("action") != "create" and doc.get("status") != "applying"):
            return path.name
    return None


@dataclass(frozen=True)
class Stopped:
    """An apply that was stopped part-way (Ctrl-C, killed, the machine off) and that nothing settled since."""
    name: str                    # its undo note
    began: str
    made: frozenset[int]         # the places in the plan of the calls made
    count: int
    doubt: str                   # the step under way when it stopped, in plain words; "" when none was
    plan: dict[str, Any]

    @property
    def words(self) -> str:
        """How far the stopped run came, in one sentence."""
        n, steps = len(self.made), "its one step" if self.count == 1 else f"all {self.count} steps"
        where = (f"after {steps} {'was' if self.count == 1 else 'were'} made, before the bucket was read back" if n == self.count else
                 f"after {n} of {self.count} steps" if n else "at its first step")
        doubt = f" ({self.doubt} was under way and may have been made)" if self.doubt else ""
        return f"An earlier run of this, begun {when_text(self.began)}, was stopped {where}{doubt}"


def _stopped(path: Path, doc: dict[str, Any], now: float) -> Stopped | None:
    if doc.get("status") == "applying":       # its process may be gone: nobody wrote its outcome yet
        if running(path) or not (ended(path) or _old(path, lambda: now)):
            return None
        doc = _outcome(doc, path.name, now) or doc
    if doc.get("status") != "stopped" or not _touched(doc) or not isinstance(doc.get("plan"), dict):
        return None
    rows = _rows(doc)
    return Stopped(path.name, str(doc.get("started")), frozenset(i for i, c in enumerate(rows) if c.get("made") in ("yes", "skipped")),
                   len(rows), next((step_name(str(c.get("operation"))) for c in rows if c.get("made") == "unknown"), ""), doc["plan"])


def _last_stopped(folder: str | os.PathLike[str], plan: Plan, wanted: Callable[[Path, dict[str, Any]], bool],
                  now: float | None = None) -> Stopped | None:
    """The newest apply on this plan's bucket that changed or may have changed something, when it is one that is wanted and
    was stopped. Any later one (the same finished, an undo, another change) means there is nothing to go on with."""
    for path, doc in reversed(_all(folder, bucket=plan.bucket, account_id=plan.account_id, region=plan.region)):
        if _touched(doc) or doc.get("status") == "applying":
            return _stopped(path, doc, time.time() if now is None else now) if wanted(path, doc) else None
    return None


def stopped_before(folder: str | os.PathLike[str], plan: Plan, since: float = 0.0, *, file_time: int | None = None) -> Stopped | None:
    """The earlier run of this very plan to go on with, or None. since and file_time: as for spent(); a plan file saved again
    after the stop is a new plan, made from how things were then."""
    return _last_stopped(folder, plan, lambda path, doc: doc.get("plan_checksum") == plan.checksum and (
        _began(path) + 0.001 >= since or (file_time is not None and doc.get("plan_file_time") == file_time)))


def stopped_request(folder: str | os.PathLike[str], plan: Plan) -> Stopped | None:
    """An earlier apply of the same request that was stopped: this plan, made again from how things are now, holds what is left."""
    def same_request(_path: Path, doc: dict[str, Any]) -> bool:
        held = doc.get("plan") if isinstance(doc.get("plan"), dict) else {}
        return doc.get("action") == plan.action and held.get("request") == plan.request
    return _last_stopped(folder, plan, same_request)


def stopped_new(folder: str | os.PathLike[str], plan: Plan) -> Stopped | None:
    """An earlier tw-s3 new --apply of the same bucket that was stopped, also when its suggested name had another code."""
    def alike(d: dict[str, Any], name: str) -> str:
        return json.dumps([d.get("request"), d.get("calls"), d.get("expected")], sort_keys=True).replace(name, "NAME")
    mine = alike(plan.to_dict(), plan.bucket)
    for path, doc in reversed(_all(folder, action="create", account_id=plan.account_id, region=plan.region)):
        held = doc.get("plan")
        if isinstance(held, dict) and alike(held, str(doc.get("bucket"))) == mine:
            try:
                return stopped_before(folder, Plan.from_dict(held))
            except PlanError:
                return None
    return None


def _began(path: Path) -> float:
    """When a note's apply began, to the millisecond, from its name; 0 when the name does not say."""
    try:
        return datetime.strptime(path.name.split("-")[0], "%Y%m%dT%H%M%S%fZ").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return 0.0


def running(path: Path) -> bool:
    """Whether the apply that writes this note is running now, here or in another process."""
    state, held = ALIVE.take(_running_file(path))
    if held is not None:
        held.fd, fd = -1, held.fd       # only a look: the file stays for settle()
        os.close(fd)
    return state == ALIVE.HELD


def only_apply(folder: str | os.PathLike[str], checksum: str) -> tuple[bool, ALIVE.Held | None]:
    """Claim a plan for one apply at a time, whichever process it runs in (two terminals, or a terminal and the
    service): (False, None) when another is making it now. Release what is held once the apply has an outcome. Where the
    folder takes no locks the apply goes on as before."""
    folder = Path(folder)
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        return True, None               # the note cannot be written either, and says why
    state, held = ALIVE.claim(folder / f".{checksum.split(':')[-1][:32]}.claim", wait=0.25)
    return state != ALIVE.HELD, held


# What the change under way is, for the one that has to wait for it (only_bucket).
AT_WORK = {
    "create": "making the bucket", "change": "changing its settings", "adopt": "adopting it", "fix": "repairing its settings",
    "delete": "deleting it", "metrics": "its request metrics", "grant": "giving someone access", "revoke": "taking access back",
    "notify": "its event notifications", "backup": "its backups", "cors": "its CORS rules", "tiering": "its archive tiers",
    "inventory": "its inventory reports", "replicate": "its replication", "empty": "emptying it", "limit": "its size limit",
    "lock": "object lock", "storage": "its storage rules", "lens": "S3's free daily report", "access-point": "its access points",
    "network": "its network rule", "scan": "its malware scanning", "tables": "its table bucket settings",
    "stop-managing": "letting it go"}


def _bucket_claim(folder: Path, plan: Plan) -> Path:
    """One file for each bucket. A table bucket is another thing than a bucket of that name, and each region may have one."""
    parts = [plan.account_id, plan.bucket] + (["tables", plan.region] if plan.action == "tables" else [])
    return folder / f".bucket-{hashlib.sha256('|'.join(parts).encode()).hexdigest()[:32]}.claim"


def _first(path: Path) -> str:
    """The change that holds this bucket's claim, in brackets; "" when its file does not say (it ended just now, say)."""
    try:
        doc = read_json(path.read_text(encoding="utf-8"))
        what, began = AT_WORK[doc["action"]], when_text(doc["began"])
        return f" ({'an undo, ' if doc.get('undo') is True else ''}{what}, begun {began})"
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        # Words in brackets only: left out when the note cannot be read.
        return ""


def only_bucket(folder: str | os.PathLike[str], plan: Plan,
                clock: Callable[[], float] = time.time) -> tuple[str | None, ALIVE.Held | None]:
    """Claim a bucket for one change at a time, whichever plan and process it is of: (None, what is held), or (the change
    under way, None) when another is being made. Two at once would mix their calls, and neither's undo note would then
    be true. Release what is held once the apply has an outcome; the system lets go of a killed one's. Where the folder
    takes no locks the apply goes on as before."""
    path = _bucket_claim(Path(folder), plan)
    state, held = ALIVE.claim(path, wait=0.25)
    if state == ALIVE.HELD:
        return _first(path), None
    if held is not None:
        try:
            os.ftruncate(held.fd, 0)        # a killed apply's file may still name that one
            os.write(held.fd, json.dumps({"action": plan.action, "undo": is_undo(plan), "began": _iso(clock())}).encode())
        except OSError:
            pass                            # a full disk, say: the claim holds, and the other is told without its name
    return None, held


def other_change(folder: str | os.PathLike[str], plan: Plan) -> str | None:
    """The change being made to this plan's bucket right now, as only_bucket() says it; None when there is none."""
    path = _bucket_claim(Path(folder), plan)
    if not path.exists():
        return None
    state, held = ALIVE.claim(path, wait=0.25)
    if held is not None:
        held.release()
    return _first(path) if state == ALIVE.HELD else None


def under_way(folder: str | os.PathLike[str], checksum: str) -> bool:
    """Whether an apply of this very plan is running now, here or in another process."""
    return any(doc.get("plan_checksum") == checksum and doc.get("status") == "applying" and running(path)
               for path, doc in _each(folder))


class UndoNote:
    """One apply's note. start() writes it; call() after each call; finish() with the outcome."""

    def __init__(self, folder: str | os.PathLike[str], plan: Plan, clock: Callable[[], float] = time.time,
                 file_time: int | None = None, prior: frozenset[int] = frozenset()) -> None:
        """prior: the places in the plan of the calls an earlier run of it made, which this one does not make again."""
        self.folder = Path(folder)
        self.prior = prior
        self.plan = plan
        self.clock = clock
        self.entries: list[dict[str, Any]] = []
        self._held: ALIVE.Held | None = None      # tells a later start this apply is still running
        self._spare: Path | None = None           # room kept free for this note (_reserve)
        self.behind = ""             # why the file does not hold the latest, when it could not be written
        self.cut = False             # stopped part-way: the call under way then may or may not have been made
        started = clock()
        stem = UNDO_NAME.stem(started, plan.bucket, plan.action, plan.checksum)
        self.path = self.folder / UNDO_NAME.file_name(stem)
        n = 1
        while self.path.exists():      # the same plan again within a millisecond: its own note, never over one
            n += 1
            self.path = self.folder / UNDO_NAME.file_name(stem, n)
        self.doc: dict[str, Any] = {
            "kind": KIND, "version": VERSION, "started": _iso(started), "finished": None, "status": "applying",
            "message": "Applying: calls not listed under made were never made.",
            "bucket": plan.bucket, "region": plan.region, "account_id": plan.account_id, "action": plan.action,
            "plan_checksum": plan.checksum, "before": plan.before, "calls": [], "undo": [], "plan": plan.to_dict()}
        if file_time is not None:
            self.doc["plan_file_time"] = file_time

    def _calls(self, entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out, planned = [], list(self.plan.calls)
        for i, e in enumerate(entries):
            row = {"operation": e.get("operation"),
                   "made": "yes" if e.get("skipped") and i in self.prior else "skipped" if e.get("skipped") else "yes" if e.get("ok") else
                   "unknown" if perhaps_made(e) else "failed"}
            if i < len(planned) and planned[i].operation == e.get("operation"):
                row["service"] = planned[i].service
            if e.get("error"):
                row["error"] = e["error"]
            out.append(row)
        seen = len(entries)
        if seen <= len(planned) and all(i < len(planned) and planned[i].operation == e.get("operation")
                                        for i, e in enumerate(entries)):
            rest = [{"operation": c.operation, "service": c.service, "made": "yes" if i in self.prior else "no"}
                    for i, c in enumerate(planned[seen:], seen)]
            if self.cut and (under_way := next((r for r in rest if r["made"] == "no"), None)):
                under_way["made"] = "unknown"
            out += rest
        return out

    def _write(self) -> None:
        self.doc["calls"] = self._calls(self.entries)
        self.doc["undo"] = _way_back(self.plan, bool(self.prior) or _made(self.entries, self.cut and len(self.entries) < len(self.plan.calls)),
                                     self.path.name)
        self.folder.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.folder, 0o700)
        except OSError:
            # A folder whose mode cannot be set (another owner, Windows): the note is still written.
            pass
        try:
            _save(self.path, self.doc)
        except OSError:
            if not self._free():
                raise
            _save(self.path, self.doc)     # in the room kept for it; each later write then has the old copy's room

    def _reserve(self) -> None:
        """Keep room on the disk for the note's later writes. A disk that fills up during the apply would otherwise leave
        a note that says nothing was made. Random bytes, as a disk may pack others
        small. settle() removes one a killed process left."""
        self._spare = self.path.with_name(f".{self.path.stem}.spare")
        fd = os.open(self._spare, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(os.urandom(2 * self.path.stat().st_size + SPARE_BYTES))

    def _free(self) -> bool:
        """Give the room kept back; whether there was any."""
        spare, self._spare = self._spare, None
        if spare is None:
            return False
        try:
            spare.unlink()
        except OSError:
            # False is the answer: the caller then says there is no room.
            return False
        return True

    def _claim(self) -> None:
        """Take the note's name for this apply alone: created only if no file has it (O_EXCL), so two applies of
        the same plan in the same millisecond, in two processes, never write over each other's note."""
        self.folder.mkdir(parents=True, exist_ok=True)
        stem, n = self.path.stem, 1
        while True:
            try:
                os.close(os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
                return
            except FileExistsError:
                # The name is taken: the next number is tried.
                n += 1
                self.path = self.folder / UNDO_NAME.file_name(stem, n)

    def start(self) -> None:
        """Write the note before any change; UndoNoteError when it cannot be (then nothing may be changed, and no note
        is left)."""
        claimed = False
        try:
            self._claim()
            claimed = True
            self._held = ALIVE.hold(_running_file(self.path), wait=1.0)    # settle() may be looking at it
            self.doc["turn"] = 1 + max((_turn(d) for _, d in _each(self.folder)), default=0)
            self._write()
            self._reserve()
        except OSError as e:
            if claimed:
                try:
                    self.path.unlink()
                except OSError:
                    # The first error is told just below; an empty note that stays is cleared by settle().
                    pass
            self._let_go()
            raise UndoNoteError(why(e)) from e

    def call(self, entry: dict[str, Any]) -> None:
        """Add one call's result to the note, right after the call."""
        self.entries.append(dict(entry))
        try:
            self._write()
        except OSError:
            pass    # the change goes on; finish() tries again, and the first note already lists every call

    def _let_go(self) -> None:
        self._free()
        if self._held is not None:
            self._held.release()
            self._held = None

    def finish(self, status: str, message: str, entries: list[dict[str, Any]] | None = None,
               cut: bool = True) -> str | None:
        """The outcome. Returns the note's path, or None when nothing was made and the note was removed. cut: for
        "stopped", whether a call was under way then and so may have been made."""
        try:
            return self._finish(status, message, entries, cut)
        finally:
            self._let_go()

    def _finish(self, status: str, message: str, entries: list[dict[str, Any]] | None, cut: bool) -> str | None:
        if entries:
            self.entries = [dict(e) for e in entries]
        self.cut = cut and status == "stopped"
        self.doc.update(status=status, message=message, finished=_iso(self.clock()))
        if not self.entries and (status in ("refused", "failed") or (status == "stopped" and not cut)):
            try:
                self.path.unlink()
            except FileNotFoundError:
                # Gone already: that is what was wanted.
                pass
            except OSError:
                _owe(self.path, None)       # a disk that takes no changes: removed once it does (owed)
            return None
        try:
            self._write()
        except OSError as e:
            self.behind = why(e)
            _owe(self.path, self.doc)       # a service that lives on writes it once the disk works again (owed)
            return str(self.path) if self.path.exists() else None
        self._prune()
        return str(self.path)

    def _prune(self) -> None:
        try:
            notes = sorted(p for p in self.folder.glob("*.json") if p.is_file())
        except OSError:
            # Cannot list them now: old notes are cleared by a later apply.
            return
        adopted = [p for p in notes if "-adopt-" in p.name]
        others = [p for p in notes if "-adopt-" not in p.name]
        for some, keep in ((others, KEEP), (adopted, KEEP_ADOPTED)):
            if len(some) > keep:
                self._drop(some, keep)

    def _drop(self, notes: list[Path], keep: int) -> None:
        """All but the newest go."""
        notes.sort(key=lambda p: _turn(_load(p)))       # by when they were made, not by a clock that may have moved
        for p in notes[:-keep]:
            if p == self.path or running(p):      # another process still writes its own, however old
                continue
            try:
                p.unlink()
            except OSError:
                pass        # another apply pruned it first: go on with the rest
