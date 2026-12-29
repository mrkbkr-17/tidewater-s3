"""Deleting every file in a folder, and bringing them back (tw-s3 rm --folder, tw-s3 restore --deleted), on the person's
own sign-in.

S3 takes at most 1,000 names in one delete and answers for each name on its own: some can be deleted while others are
refused, in an answer that itself says 200. So the files go in batches, each name's answer is kept, and a name S3 does not
mention counts as unclear, never as deleted. A batch with no clear answer is not sent again, and nothing is sent after it.
Files S3 was too busy for are sent again, only those, after a wait and three times in all; then the run stops. botocore does
not see them, as the answer around them says 200.

Only delete markers are made, so this runs only where versioning is on; no version is ever removed.

The undo note is a file of one JSON document a line, in the state folder (deleted-files/), owner-only. A batch's names and
the versions they had are written, and on the disk, before it is sent, and S3's answers after it. A run that is cut or
killed leaves a note that names every file it may have deleted; only a last line cut short is passed over when it is read.
"""

from __future__ import annotations

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator

from tidewater_toolkit.apply import error_code
from tidewater_toolkit.aws import sign_in_trouble
from tidewater_toolkit.strict_json import Twice, once_each

from . import carry_on as CARRY
from . import files as FILES
from .depth import loads as read_json
from . import trouble as TR
from .files import FilesRefused
from .keep import why
from .retries import NOT_SENT, RETRIES, THROTTLED, unclear, wait_before
from .state import when_text

BATCH = 1000            # S3's own limit for one DeleteObjects
KIND = "tidewater-s3/deleted-files"
VERSION = 1
FOLDER = "deleted-files"
SHOWN = 20              # files named one by one in the text; --json names every one
NO_ANSWER = "NoAnswer"  # our own code: S3's answer left the file out, or never came
REPLACED = ("Versioning is not on for this bucket, so a copy took the place of any version without an ID its file had, and "
            "that one cannot be brought back.")
LOCKED = ("the older version is under object lock or a legal hold and stays so. The copy gets the bucket's default retention, if "
          "any. Legal holds do not transfer.")

Say = Callable[[str], Any]


def count_words(n: int) -> str:
    """"1 file", "1,200 files"."""
    return "1 file" if n == 1 else f"{n:,} files"


def marker_words(n: int) -> str:
    """How many of the files are folder markers, which a listing shows as folders; "" when none are."""
    if not n:
        return ""
    return ("1 is a folder marker, an empty file that only makes a folder show" if n == 1 else
            f"{n:,} are folder markers, empty files that only make a folder show")


def _markers(files: list[dict[str, Any]]) -> int:
    return sum(FILES.is_marker(f["key"], f["bytes"]) for f in files)


def _reason(code: str) -> str:
    if code == NO_ANSWER:
        return "S3 gave no answer for this file"
    return TR.own_code_words(code)


def _why(error: BaseException) -> str:
    if isinstance(error, KeyboardInterrupt):
        return "You stopped it (Ctrl-C)."
    return TR.own_why(error)


# ---------------------------------------------------------------------------------------------- what is there

def _newest(client: Any, bucket: str, owner: str, prefix: str, gone: list[str] | None = None) -> Iterator[dict[str, Any]]:
    """The current version of every file under prefix, folders inside it too; files deleted already are left out, their
    names added to gone."""
    marks: dict[str, str] = {}
    while True:
        page = client.list_object_versions(Bucket=bucket, Prefix=prefix, MaxKeys=FILES.PAGE_MAX,
                                           ExpectedBucketOwner=owner, **marks)
        for v in page.get("Versions") or []:
            if v.get("IsLatest"):
                yield {"key": v["Key"], "version_id": v.get("VersionId") or "null", "bytes": int(v.get("Size", 0))}
        if gone is not None:
            gone += [m["Key"] for m in page.get("DeleteMarkers") or [] if m.get("IsLatest")]
        if not page.get("IsTruncated"):
            return
        after = {"KeyMarker": page.get("NextKeyMarker") or ""}
        if page.get("NextVersionIdMarker"):
            after["VersionIdMarker"] = page["NextVersionIdMarker"]
        if after == marks:
            raise FilesRefused("S3 listed the same page of files twice, so the list is not whole; nothing was deleted. "
                               "Try again later.")
        marks = after


def find(client: Any, bucket: str, owner: str, folder: str, gone: list[str] | None = None) -> tuple[str, list[dict[str, Any]]]:
    """The folder as S3 spells it and every file in it, refused when a delete there could remove something for good.
    gone: a list that takes the names of the files in it that are deleted already."""
    folder = FILES.clean_prefix(folder)
    if not folder:
        raise FilesRefused("--folder deletes one folder, not the whole bucket; nothing was deleted. Name a folder, or empty "
                           "the bucket with tw-s3 empty.")
    FILES.check_prefix(folder)
    # Names with slashes in front are kept as typed when the bucket has them; one inside a name ("//", "./", "../") is
    # never changed. A folder of only deleted files is found here, so it never falls back to another folder's files.
    folder = FILES._real_prefix(client, bucket, owner, folder, True, sure=True)
    if not folder:      # a folder of slashes only, and the bucket has none: the whole bucket, not one folder
        raise FilesRefused("--folder deletes one folder, not the whole bucket; nothing was deleted. Name a folder, or empty "
                           "the bucket with tw-s3 empty.")
    gone = [] if gone is None else gone
    files = list(_newest(client, bucket, owner, folder, gone))
    if not files and gone:
        raise FilesRefused(f"There is no file in the folder {folder} of {bucket} now: {gone_words(len(gone))}, and nothing was changed. "
                           f"To see what can be brought back: tw-s3 files {FILES._names(bucket, folder)} --versions")
    if not files:
        raise FilesRefused(f"There is no file in the folder {folder} of {bucket} (they may be deleted already; "
                           "tw-s3 files --versions shows them).")
    status = FILES.versioning_status(client, bucket, owner)
    if status and status != "Enabled":
        raise FilesRefused(f"Versioning is {'off' if status == 'off' else 'paused'} for {bucket}, so deleting the folder "
                           f"{folder} could remove its files for good; nothing was deleted. Turn versioning on first.")
    if not status and not all(FILES.has_id(f["version_id"]) for f in files):
        raise FilesRefused(f"Some files in {folder} have no version ID and your sign-in may not read whether versioning is on "
                           f"for {bucket}, so a delete could remove them for good; nothing was deleted. Ask the bucket's owner.")
    return folder, files


def gone_words(n: int) -> str:
    """How many files of the folder were deleted before."""
    return "1 file in it is deleted already" if n == 1 else f"{n:,} files in it are deleted already"


def preview_words(bucket: str, folder: str, files: list[dict[str, Any]], gone: int = 0) -> str:
    """What the delete would do, said before the person is asked. gone: files in the folder that are deleted already."""
    size = FILES.size_words(sum(f["bytes"] for f in files))
    marked = marker_words(_markers(files))
    return (f"Delete everything in the folder {FILES._visible(folder)} of {bucket}: {count_words(len(files))}"
            f"{f' ({marked})' if marked else ''}, {size}, folders "
            "inside it too. S3 adds a delete marker to each; every version stays, and they can be brought back with the undo "
            "note this writes. Object lock and legal holds do not stop this: they keep versions, and none is removed."
            + (f" Not counted: {gone_words(gone)}; this leaves "
               f"{'it as it is, and the undo note does not bring it' if gone == 1 else 'them as they are, and the undo note does not bring them'}"
               " back." if gone else ""))


# ---------------------------------------------------------------------------------------------- the undo note

def folder_for(state_dir: str | os.PathLike[str]) -> Path:
    """Where the undo notes of folder deletes are."""
    return Path(state_dir).expanduser() / FOLDER


class Note:
    """The undo note of one run. Every line is on the disk before the next step."""

    def __init__(self, folder: Path, bucket: str, account: str, region: str, prefix: str, count: int) -> None:
        try:
            self._begin(folder, bucket, account, region, prefix, count)
        except OSError as e:
            raise FilesRefused(f"The undo note could not be written ({why(e)}) in {folder}, so nothing was deleted. Make room "
                               "there or correct the folder's permissions, then try again.") from e

    def _begin(self, folder: Path, bucket: str, account: str, region: str, prefix: str, count: int) -> None:
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        stem = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-" + bucket
        n = 1
        while True:
            self.path = folder / (f"{stem}.jsonl" if n == 1 else f"{stem}-{n}.jsonl")
            try:
                self._fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_APPEND, 0o600)
                break
            except FileExistsError:
                # The name is taken: the next number is tried.
                n += 1
        try:
            self.write({"kind": KIND, "version": VERSION, "bucket": bucket, "account_id": account, "region": region,
                        "folder": prefix, "count": count,
                        "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
        except BaseException:
            self.drop()
            raise

    def write(self, doc: dict[str, Any]) -> None:
        """Add one line and wait until it is on the disk."""
        data = (json.dumps(doc, separators=(",", ":")) + "\n").encode()
        while data:
            data = data[os.write(self._fd, data):]
        os.fsync(self._fd)

    def close(self) -> None:
        """Close the file; the note stays. Can be called twice."""
        if self._fd >= 0:
            os.close(self._fd)
            self._fd = -1

    def drop(self) -> None:
        """Nothing was deleted, so there is nothing to undo."""
        self.close()
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            pass        # a note that names no deleted file; restore says so


def _damaged(name: str, why: str) -> FilesRefused:
    return FilesRefused(f"The undo note {FILES._visible(name)} is damaged ({why}), so it is not used and nothing was changed. Bring files back one "
                        "at a time with tw-s3 restore NAME KEY VERSION.")


def read_note(name: str, state_dir: str) -> dict[str, Any]:
    """The note's first line, with files: {key: {version_id, bytes, deleted}} for every file that was sent. Looked for
    by its path, then by its name in the state folder."""
    path = next((p for p in (Path(name).expanduser(), folder_for(state_dir) / name) if p.is_file()), None)
    if path is None:
        raise FilesRefused(f"There is no undo note {name}; give its path, or its name in {folder_for(state_dir)}.")
    *lines, _cut_short = path.read_bytes().split(b"\n")       # a last line without its end was cut short
    docs = []
    for number, line in enumerate(lines, 1):
        try:
            docs.append(read_json(line.decode("utf-8"), object_pairs_hook=once_each))
        except Twice:
            raise _damaged(name, f"line {number} gives the same name twice") from None
        except ValueError:
            raise _damaged(name, f"line {number} is not whole") from None
    if not docs or not isinstance(docs[0], dict) or docs[0].get("kind") != KIND:
        raise FilesRefused(f"{FILES._visible(name)} is not an undo note of tw-s3 rm --folder; give the one it named.")
    head = docs[0]
    version = head.get("version")
    if isinstance(version, bool) or not isinstance(version, int):
        raise _damaged(name, "it has no format number")
    if version != VERSION:
        raise FilesRefused(f"The undo note {FILES._visible(name)} is in a format this tw-s3 does not read; upgrade tw-s3, then "
                           "try again.")
    files: dict[str, dict[str, Any]] = {}
    try:
        if not all(isinstance(head[k], str) for k in ("bucket", "account_id", "folder")):
            raise TypeError
        for doc in docs[1:]:
            for f in doc.get("sending", ()):
                if not (isinstance(f["key"], str) and isinstance(f["version_id"], str) and f["key"] not in files):
                    raise TypeError
                files[f["key"]] = {"version_id": f["version_id"], "bytes": f["bytes"], "deleted": "unknown"}
            for f in doc.get("answered", ()):
                if f["deleted"] not in ("yes", "no", "unknown"):
                    raise TypeError
                files[f["key"]]["deleted"] = f["deleted"]
    except (AttributeError, KeyError, TypeError):
        raise _damaged(name, "a line does not hold what it should") from None
    return {**head, "files": files}


def check_note(name: str, note: dict[str, Any], bucket: str) -> None:
    """Refuse a note of another bucket, or of no deleted file: all that can be told before AWS is asked."""
    if note["bucket"] != bucket:
        raise FilesRefused(f"The undo note {FILES._visible(name)} is for the bucket {note['bucket']}; nothing was changed. Name "
                           "that bucket and sign in to its account.")
    if all(f["deleted"] == "no" for f in note["files"].values()):
        raise FilesRefused(f"The undo note {FILES._visible(name)} names no file that was deleted, so there is nothing to bring "
                           "back. Check its name.")


# ---------------------------------------------------------------------------------------------- deleting

def _plain(key: str) -> bool:
    """Whether a name can go in a batch. Its list is XML, which cannot hold control characters; those go one by one."""
    return not any(ord(c) < 32 or ord(c) in (0x7F, 0xFFFE, 0xFFFF) for c in key)


def _certain(error: BaseException) -> bool:
    """Whether the request that ended in this error surely deleted nothing."""
    code = error_code(error)
    return not isinstance(error, KeyboardInterrupt) and not unclear(code) and (
        isinstance(getattr(error, "response", None), dict) or code in NOT_SENT or bool(sign_in_trouble(error)))


def _busy(row: dict[str, Any]) -> bool:
    """Whether S3 was too busy for this file: it surely did not delete it."""
    return row["deleted"] == "no" and row["code"] in THROTTLED


def _send(client: Any, bucket: str, owner: str, batch: list[dict[str, Any]]) -> tuple[dict[str, dict[str, Any]], BaseException | None]:
    """Delete one batch: each file's outcome by name (a file not in it was not deleted), and the error that ended it."""
    rows: dict[str, dict[str, Any]] = {}
    plain = [f["key"] for f in batch if _plain(f["key"])]
    under_way = plain
    try:
        for tried in range(1, RETRIES["total_max_attempts"] + 1):
            if not under_way:
                break
            asked = under_way
            answer = client.delete_objects(Bucket=bucket, ExpectedBucketOwner=owner,
                                           Delete={"Objects": [{"Key": k} for k in asked], "Quiet": False})
            for d in answer.get("Deleted") or []:
                rows[d["Key"]] = {"deleted": "yes", "marker": d.get("DeleteMarkerVersionId")}
            for e in answer.get("Errors") or []:
                code = str(e.get("Code") or "Unknown")
                rows[e["Key"]] = {"deleted": "unknown" if unclear(code) else "no", "code": code}
            for k in asked:
                rows.setdefault(k, {"deleted": "unknown", "code": NO_ANSWER})
            busy = [k for k in asked if _busy(rows[k])]
            under_way = []                  # nothing is in doubt while it waits
            if busy and tried < RETRIES["total_max_attempts"]:
                time.sleep(wait_before(tried))
                for k in busy:
                    del rows[k]
                under_way = busy
        for key in (f["key"] for f in batch if not _plain(f["key"])):
            under_way = [key]
            answer = client.delete_object(Bucket=bucket, Key=key, ExpectedBucketOwner=owner)
            rows[key] = {"deleted": "yes", "marker": answer.get("VersionId")}
    except (Exception, KeyboardInterrupt) as e:
        if not _certain(e):
            for k in under_way:
                rows.setdefault(k, {"deleted": "unknown", "code": NO_ANSWER if isinstance(e, KeyboardInterrupt) else error_code(e)})
        return rows, e
    return rows, None


@dataclass
class _Tally:
    deleted: int = 0
    failed: list[dict[str, str]] = field(default_factory=list)
    unclear: list[dict[str, str]] = field(default_factory=list)

    def add(self, rows: dict[str, dict[str, Any]]) -> None:
        """Count one batch's outcomes."""
        for key, row in rows.items():
            if row["deleted"] == "yes":
                self.deleted += 1
            else:
                (self.unclear if row["deleted"] == "unknown" else self.failed).append(
                    {"key": key, "code": row["code"], "reason": _reason(row["code"])})


def _note_stopped(e: OSError) -> str:
    return f"The undo note could not be written ({why(e)})."


def delete_files(client: Any, bucket: str, owner: str, folder: str, files: list[dict[str, Any]], note: Note | None,
                 say: Say = lambda line: None) -> dict[str, Any]:
    """Delete the files in batches. An error for one file goes on with the others; one for a whole batch,
    or an S3 that stays too busy, stops."""
    tally = _Tally()
    stopped = None
    for start in range(0, len(files), BATCH):
        batch = files[start:start + BATCH]
        try:
            if note:
                note.write({"sending": batch})
        except OSError as e:
            stopped = _note_stopped(e)
            break
        rows, error = _send(client, bucket, owner, batch)
        tally.add(rows)
        try:
            if note:
                note.write({"answered": [{"key": f["key"], **rows.get(f["key"], {"deleted": "no", "code": "not sent"})}
                                         for f in batch]})
        except OSError as e:        # these files stay "unknown" in the note, which restore reads as maybe deleted
            stopped = _note_stopped(e)
        if error is not None:
            if not (tally.deleted or tally.unclear or tally.failed) and isinstance(error, Exception):
                if note:
                    note.drop()
                raise error
            stopped = _why(error)
        elif any(r["deleted"] == "yes" and not FILES.has_id(r["marker"]) for r in rows.values()):
            stopped = ("S3 gave no ID for a delete marker, so versioning may have been turned off meanwhile and a file may be "
                       "gone for good.")
        elif busy := next((r for r in rows.values() if _busy(r)), None):      # still, after its tries: more would not help
            stopped = _reason(busy["code"])
        if stopped:
            break
        if len(files) > BATCH:
            say(f"{start + len(batch):,} of {count_words(len(files))} done.")
    changed = bool(tally.deleted or tally.unclear)
    if note:
        note.close() if changed else note.drop()
    return {"bucket": bucket, "folder": folder,
            "status": "deleted" if tally.deleted == len(files) and not stopped else "partly" if changed else "not-deleted",
            "file_count": len(files), "folder_marker_count": _markers(files), "bytes": sum(f["bytes"] for f in files),
            "deleted_count": tally.deleted,
            "failed": tally.failed, "unclear": tally.unclear,
            "not_sent": len(files) - tally.deleted - len(tally.failed) - len(tally.unclear),
            "stopped": stopped, "undo_note": str(note.path) if note and changed else None}


def _named(title: str, rows: list[dict[str, str]]) -> list[str]:
    if not rows:
        return []
    more = [f"  and {len(rows) - SHOWN:,} more (--json names every one)"] if len(rows) > SHOWN else []
    return [title, *(f"  {FILES._visible(r['key'])}: {r['reason']}" for r in rows[:SHOWN]), *more]


def _carry_on(what: str, command: str | None) -> str:
    """The line after a stop: that the same command goes on, and the command itself when it is known."""
    return f"The same command again {what}{': ' + command if command else '.'}"


def delete_text(doc: dict[str, Any], options: str = "") -> str:
    """The outcome. doc's carry_on: the command that goes on with the rest. options: the person's own --profile and
    --settings, for the command that brings the files back."""
    bucket, folder = doc["bucket"], FILES._visible(doc["folder"])
    if doc["status"] == "deleted":
        lines = [f"Deleted {count_words(doc['deleted_count'])} in {folder} of {bucket} (delete markers; every version is kept)."]
    else:
        lines = [f"Deleted {doc['deleted_count']:,} of {count_words(doc['file_count'])} in {folder} of {bucket}."]
    if marked := marker_words(doc["folder_marker_count"]):
        lines.append(f"Of {count_words(doc['file_count'])} in the folder, {marked}.")
    if doc["stopped"]:
        lines.append("Stopped early. " + doc["stopped"])
    lines += _named(f"Not deleted, S3 refused {count_words(len(doc['failed']))}:", doc["failed"])
    lines += _named(f"May or may not be deleted, {count_words(len(doc['unclear']))}:", doc["unclear"])
    if doc["not_sent"]:
        lines.append(f"Not deleted, as it stopped before them: {count_words(doc['not_sent'])}.")
    if doc["status"] != "deleted":
        lines.append(_carry_on("deletes what is still there", doc.get("carry_on")))
    if doc["undo_note"]:
        lines.append(f"Undo note: {doc['undo_note']}")
        lines.append("To bring them back: tw-s3 restore --deleted " + FILES.shell_word(Path(doc["undo_note"]).name) + " "
                     + options + FILES._names(bucket))
        if doc["status"] != "deleted":
            lines.append("That note is for the files deleted now. Carrying on writes another for the rest: keep both.")
    return "\n".join(lines)


# ---------------------------------------------------------------------------------------------- bringing back

def restore_files(client: Any, bucket: str, owner: str, name: str, note: dict[str, Any],
                  say: Say = lambda line: None, keep: str = "") -> dict[str, Any]:
    """Bring back each file the note says was, or may have been, deleted: the version it had becomes the newest again.
    A file that is there now is left as it is, so this can be run again after a stop. keep: the state folder, where it is kept
    which files are back, so that the next run can say how far this one came, and where a big file's copy got to."""
    check_note(name, note, bucket)
    if note["account_id"] != owner:
        raise FilesRefused(f"The undo note {FILES._visible(name)} is for the bucket {note['bucket']} in another account; nothing "
                           "was changed. Name that bucket and sign in to its account.")
    files = [(k, f["version_id"]) for k, f in note["files"].items() if f["deleted"] != "no"]
    brought = CARRY.Brought(keep, *(note.get(k) for k in ("account_id", "bucket", "folder", "started_at", "count")), len(files)) if keep else None
    earlier = brought.earlier if brought else {}
    if earlier:
        say(f"Going on with a restore begun {when_text(brought.began)} that was stopped: it had brought back {len(earlier):,} of "
            f"{count_words(len(files))}.")
    before: list[str] = []                # there now, as an earlier run of this restore brought them back
    stop: list[BaseException] = []
    done: dict[str, str] = {}             # "" restored, "there" left as it is, else why not
    no_id: list[str] = []                 # restored while versioning is paused or off
    no_tags: list[str] = []
    locked: list[str] = []                # the version brought back has retention or a legal hold, which its copy does not get

    def one(file: tuple[str, str]) -> None:
        key, version = file
        if stop:
            return
        try:
            if (now := FILES._head(client, bucket, owner, key)) is not None:
                done[key] = "there"
                if key in earlier and earlier[key] == (now.get("VersionId") or "null"):
                    before.append(key)
                return
            made = FILES.restore_file(client, bucket, owner, key, version, undo=False,     # the note covers it
                                      keep=keep, halt=lambda: bool(stop))
            done[key] = ""
            if brought:
                brought.add(key, made["version_id"])
            if not FILES.has_id(made["version_id"]) and FILES.has_id(version):
                no_id.append(key)
            if any(FILES.KEEPS_LOCK in n for n in made["notes"]):
                locked.append(key)
            if FILES.TAGS_NOT_READ in made["notes"]:
                no_tags.append(key)
        except (FILES.FilesRefused, FILES.FilesUnclear, FILES.FilesStopped, FILES.FilesMismatch) as e:
            done[key] = str(e)
            if e.__cause__ is not None and FILES._cut(e.__cause__):
                stop.append(e.__cause__)
        except Exception as e:
            if FILES._cut(e):
                stop.append(e)
            else:
                done[key] = FILES.key_words(e, client, bucket, owner) or FILES.lock_refusal(e) or _reason(error_code(e))

    with ThreadPoolExecutor(FILES.COPY_AT_ONCE) as pool:
        try:
            for n, _ in enumerate(pool.map(one, files), 1):
                if n % BATCH == 0 and not stop:
                    say(f"{n:,} of {count_words(len(files))} done.")
        except KeyboardInterrupt as e:
            stop.append(e)
    back = sum(v == "" for v in done.values())
    there = sum(v == "there" for v in done.values())
    failed = [{"key": k, "reason": done[k]} for k, _ in files if done.get(k) not in (None, "", "there")]
    whole = back + there == len(files)
    if brought:
        brought.close(whole)
    notes = ([f"An earlier run of this restore, begun {when_text(brought.began)}, had brought back {len(before):,} of "
              f"{count_words(len(files))}; they were not copied again."] if before else []) + ([REPLACED] if no_id else []) + ([f"{count_words(len(no_tags))}: {FILES.TAGS_NOT_READ}"] if no_tags else [])
    if locked:
        notes.append(f"{count_words(len(locked))}: {LOCKED}")
    count = note.get("count")
    if isinstance(count, int) and count > len(note["files"]):
        notes.append(f"The undo note names {len(note['files']):,} of the {count:,} files that were to be deleted: the delete stopped "
                     "before the rest, or the note was cut short.")
    return {"bucket": bucket, "folder": note["folder"], "undo_note": name,
            "status": "restored" if whole else "partly" if back else "not-restored", "file_count": len(files),
            "restored_count": back, "there_count": there, "failed": failed, "not_sent": len(files) - len(done),
            "notes": notes, "stopped": _why(stop[0]) if stop else None}


def restore_text(doc: dict[str, Any]) -> str:
    """The outcome of restore_files for the terminal. doc's carry_on: the command that goes on with the rest."""
    lines = [f"Restored {doc['restored_count']:,} of {count_words(doc['file_count'])} in {FILES._visible(doc['folder'])} of "
             f"{doc['bucket']}: a copy of the version each had is now its newest"
             f"{'' if REPLACED in doc['notes'] else ' (nothing was removed)'}.", *doc["notes"]]
    if doc["there_count"]:
        lines.append(f"Left as they are, because a file is there now: {count_words(doc['there_count'])}.")
    if doc["stopped"]:
        lines.append("Stopped early. " + doc["stopped"])
    lines += _named(f"Not restored, {count_words(len(doc['failed']))}:", doc["failed"])
    if doc["not_sent"]:
        lines.append(f"Not restored, as it stopped before them: {count_words(doc['not_sent'])}.")
    if doc["status"] != "restored":
        lines.append(_carry_on("goes on with the rest", doc.get("carry_on")))
    return "\n".join(lines)
