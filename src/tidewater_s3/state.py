"""What the service remembers between runs: the last check's result and the snoozed items.

Two small JSON files in the state folder (setting state_dir), readable by their owner only. The
tags on the buckets stay the record of what is managed; this is only the latest reading, so the
console's pages and Now box need not read every bucket each time they are shown.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone, tzinfo
from functools import partial
from pathlib import Path
from typing import Any, Callable

from tidewater_toolkit.dates import read_kept
from tidewater_toolkit.measure import counted

from . import alive as ALIVE
from . import kept_reads as READS
from .express_name import is_express
from .depth import loads as read_json
from .keep import StateFolderError, write_whole
from .redact import diagnostic
from .settings import make_state_folder

if os.name == "nt":
    import msvcrt
else:
    import fcntl

CHECK_FILE = "last-check.json"
OTHER_TAGS_FILE = "other-tags.json"    # the tags of the buckets Tidewater doesn't manage, for the search (manage_list.py)
SNOOZE_FILE = "snoozed.json"
SNOOZED_AT = "snoozed at"       # in that file beside the items (an item's id has no space): when each was hidden
DRIFT_FILE = "drift.json"          # bucket -> when the check first saw it drift
BROKE_FILE = "broke.json"          # what broke, and when it was seen to work again (broke.py)
STATS_PROBLEM_FILE = "stats-problem.json"  # why the last storage reading failed, if it did
STATS_FILE = "stats.json"          # the last storage numbers read from CloudWatch
ACTIVITY_FILE = "activity.json"    # what happened lately (plans applied, checks), newest last
METRICS_FILE = "request-metrics.json"  # buckets with request metrics turned on
LENS_FILE = "storage-lens.json"    # Storage Lens's free daily report: on or off, and the last figures read
INVENTORY_FILE = "inventory-reports.json"   # bucket -> its last good inventory report, and since when one is waited for
ORG_FILE = "org-accounts.json"       # All accounts from AWS Organizations (org.py): the last list read, numbers, names, states
READS_FILE = "access-reads.json"   # Forgotten tile: reads and writes a day per bucket from the access logs (counts only)
PREVIEW_FILE = "previewed.json"   # plans /v1/plan showed: checksum -> when; /v1/apply makes only these
PREVIEW_DAYS = 7
PREVIEW_MAX = 1000
ROOM_BYTES = 64 * 1024         # what State.room() asks for: more than most of the files here
CHECKING_FILE = ".checking"         # held while a kept check runs, by the service or by tw-s3 check --save
READING_FILE = ".stats-reading"    # held while the storage numbers are read; left behind when that was cut short
CUT_SHORT = "cut short"            # the storage reading's problem when the tool stopped during it
LOCK_FILE = ".lock"                # held while a file is read, changed and written back
MAX_ACTIVITY = 50
MAX_APART = 1000               # buckets managed: counted apart, so managing hundreds at once pushes no other change out
# A bucket an earlier check read that the last one could not (its region refused, say): kept as last read, with
# this status, the error and when it was last read.
UNCHECKED = "unchecked"
UNTIL_NEXT_CHECK = "next-check"

_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()
_HELD = threading.local()
_LOOK = threading.local()          # one_look(): the files as this thread first read them


@contextmanager
def one_look():
    """While a page is put together, each file here is read once and kept, so a check or an apply that ends meanwhile
    (another request, another process) shows on the next page, never on half of this one. Only for this thread, and
    not for what is read under the lock to be changed and written back, nor for a file this thread wrote."""
    if getattr(_LOOK, "texts", None) is not None:
        yield
        return
    _LOOK.texts = {}
    try:
        yield
    finally:
        _LOOK.texts = None


def no_match(n: int) -> str:
    """What is said of buckets that differ from how they were set up (the Overview's words, one for one thing)."""
    return f"no longer {'matches' if n == 1 else 'match'} your rules"


def drift_count(bad: int, total: int) -> str:
    """How many of the checked buckets differ, in words."""
    if total == 1:
        return f"1 bucket {no_match(1)}"
    return f"{bad} of {total} buckets {no_match(bad)}"


# A number with its word where S3 has always written 1200: "1 bucket", "1200 buckets". The other places write 1,200 and use
# the toolkit's counted itself.
plural = partial(counted, comma=False)


def managed_count(result: dict[str, Any]) -> int:
    """How many managed buckets a check found: its "managed" number, never fewer than the buckets it lists (a
    hand-edited or damaged number must not read "2 of 0 buckets" or "x buckets")."""
    buckets = [b for b in result.get("buckets") or [] if isinstance(b, dict)] \
        if isinstance(result.get("buckets"), list) else []
    managed = result.get("managed")
    ok = isinstance(managed, int) and not isinstance(managed, bool) and managed >= 0
    return max(managed if ok else 0, len(buckets))


def checked_differ(bad: int, total: int) -> str:
    """The status line's words for buckets that differ: "10 buckets checked, 1 no longer matches your rules"."""
    if total == 1:
        return f"1 bucket checked, it {no_match(1)}"
    return f"{total} buckets checked, {bad} {no_match(bad)}"


def problem_parts(result: dict[str, Any], *, plain: bool = False) -> list[str]:
    """What a check found wrong, by kind: buckets that differ from the
    recipe, buckets gone, buckets whose tags no longer say what they were made from. A gone bucket is not one
    that "differs". Any other status not "ok" (an older or hand-edited record) counts as differing."""
    buckets = [b for b in result.get("buckets") or [] if isinstance(b, dict)] \
        if isinstance(result.get("buckets"), list) else []
    gone = sum(1 for b in buckets if b.get("status") == "missing")
    unreadable = sum(1 for b in buckets if b.get("status") == "unreadable")
    differs = sum(1 for b in buckets if b.get("status") not in ("ok", "missing", "unreadable", UNCHECKED))
    drift = checked_differ(differs, managed_count(result)) if plain else drift_count(differs, managed_count(result))
    return ([drift] if differs else []) + \
        ([f"{plural(gone, 'bucket')} gone"] if gone else []) + \
        ([f"{plural(unreadable, 'bucket')} whose tags no longer say how {'it was' if unreadable == 1 else 'they were'} set up"] if unreadable else [])


def own_settings(b: dict[str, Any]) -> bool:
    """Whether a bucket has settings of its own: one Tidewater does not manage (check.py, every), or one it took over with only its
    tags (as_found.py). "As set up" would not be true of it."""
    return bool(b.get("theirs") or b.get("as_found"))


def has_theirs(result: dict[str, Any]) -> bool:
    """Whether a check's buckets hold one with settings of its own."""
    buckets = result.get("buckets")
    return isinstance(buckets, list) and any(isinstance(b, dict) and own_settings(b) for b in buckets)


def read_at(buckets: list[dict[str, Any]], check: str | None) -> str | None:
    """When these buckets were read: the oldest time among them. A bucket made, taken over or changed after the check has its own
    time (read_at); the others have the check's."""
    times = [b["read_at"] if isinstance(b.get("read_at"), str) else check for b in buckets]
    return min((x for x in times if x), default=check)


def as_checked(result: dict[str, Any]) -> dict[str, Any]:
    """The result without the buckets added after the check, for the places that show its count beside the check's own time."""
    buckets = [b for b in result.get("buckets", []) if not b.get("added")]
    return {**result, "buckets": buckets, "managed": len(buckets)} if len(buckets) < len(result.get("buckets", [])) else result


def in_sync_words(result: dict[str, Any] | None) -> tuple[str, str]:
    """The name of the card that counts the buckets with nothing to fix, and its line when that is all of them. "In sync" and "as set up"
    are said only where Tidewater set up every bucket it counts."""
    return ("Nothing wrong found", "All buckets") if has_theirs(result or {}) else ("In sync", "All as set up")


def all_as_recipe(n: int, theirs: bool = False) -> str:
    """A check that found nothing wrong, in plain words: "3 buckets checked, all as set up", "1 bucket checked, as set up",
    "No buckets to check yet". theirs: some were not set up here, so that is not said."""
    if n == 0:
        return "No buckets to check yet"
    if theirs:
        return f"{plural(n, 'bucket')} checked, nothing wrong found"
    return "1 bucket checked, as set up" if n == 1 else f"{n} buckets checked, all as set up"


def check_line(result: dict[str, Any]) -> tuple[str, str]:
    """The record a check leaves: what it found, and its tone."""
    errors = result.get("errors")
    unread = len(errors) if isinstance(errors, list) else 0
    parts = problem_parts(result) + ([f"{plural(unread, 'bucket')} could not be read"] if unread else [])
    if parts:
        return "Check: " + ", ".join(parts), "attention"
    managed = managed_count(result)
    if not managed:
        return "Check: no buckets to check yet", "ok"
    if has_theirs(result):
        return f"Check: {plural(managed, 'bucket')}, nothing wrong found", "ok"
    if managed == 1:
        return "Check: 1 bucket, as set up", "ok"
    return f"Check: {managed} buckets, all as set up", "ok"


def carry_unchecked(result: dict[str, Any], before: dict[str, Any] | None) -> dict[str, Any]:
    """A managed bucket the kept check lists that this check could not read (an error: its region refused, an
    opt-in region turned off, a sign-in that region does not take) stays in the list as it was last read, with
    status "unchecked", the error and when it was last read; it is not taken for gone (the Buckets list, the
    Overview's numbers). A bucket never read before, or kept as gone, is only an error, as before; in a check of every
    bucket (check.py, every) it is listed as not read."""
    every = result.get("every") is True
    errors = result.get("errors")
    errors = errors if isinstance(errors, list) else []
    # A bucket the kept check had as managed whose tags this role is now refused (a bucket policy changed by
    # hand): not read, as an error is, not dropped as another team's bucket.
    refused = result.get("refused")
    refused = [e for e in refused if isinstance(e, dict)] if isinstance(refused, list) else []
    old = (before or {}).get("result") or {}
    before_buckets = old.get("buckets") if isinstance(old.get("buckets"), list) else []
    if not (errors or refused) or not before_buckets and not every:
        return result
    buckets = [b for b in result.get("buckets") or [] if isinstance(b, dict)] \
        if isinstance(result.get("buckets"), list) else []
    listed = {b.get("bucket") for b in buckets}
    kept = {b["bucket"]: b for b in before_buckets if isinstance(b, dict) and isinstance(b.get("bucket"), str)
            and b.get("status") != "missing" and (every or not b.get("theirs"))}
    at = (before or {}).get("at")
    added = []
    was_skipped = 0
    for e, from_refused in [*((e, False) for e in errors), *((e, True) for e in refused)]:
        name = e.get("bucket") if isinstance(e, dict) else None
        if not isinstance(name, str) or name in listed:
            continue
        if name not in kept:
            if every and " " not in name:       # a name with a space is a whole list that failed (check.py), no bucket
                listed.add(name)
                added.append({"bucket": name, "region": str(e.get("region") or ""), "theirs": True, "status": UNCHECKED,
                              "error": str(e.get("error") or "no answer"), "differences": [], "tags": {},
                              **({"kind": "express", "zone": name.split("--")[-2]} if is_express(name) else {})})
            continue
        b = kept[name]
        listed.add(name)
        was_read = b.get("read_at") if b.get("status") == UNCHECKED else b.get("read_at") or at
        region = e.get("region") if isinstance(e.get("region"), str) and e["region"] else b.get("region")
        added.append({**{k: v for k, v in b.items() if k != "added"}, "status": UNCHECKED, "region": region, "error": str(e.get("error") or "no answer"),
                      **({"read_at": was_read} if isinstance(was_read, str) else {})})
        was_skipped += from_refused
    if not added:
        return result
    buckets = sorted(buckets + added, key=lambda b: str(b.get("bucket", "")))
    counts: dict[str, int] = {}
    for b in buckets:
        status = str(b.get("status") or "unknown")
        counts[status] = counts.get(status, 0) + 1
    out = {**result, "buckets": buckets, "counts": counts, "managed": max(managed_count(result), len(buckets))}
    skipped = result.get("unmanaged_skipped")
    if was_skipped and isinstance(skipped, int) and not isinstance(skipped, bool):
        out["unmanaged_skipped"] = max(0, skipped - was_skipped)   # listed now, not "not managed by this tool"
    return out


def _entry(b: dict[str, Any]) -> dict[str, Any]:
    """A kept check entry the pages can read: a status that is text ("unknown" otherwise), and differences that
    each name their setting (others are left out)."""
    status = b.get("status") if isinstance(b.get("status"), str) else "unknown"
    out = {**b, "status": status}
    if "differences" in b:
        diffs = b["differences"]
        out["differences"] = [d for d in diffs if isinstance(d, dict) and isinstance(d.get("setting"), str)] \
            if isinstance(diffs, list) else []
    return out


def _gb(size: Any) -> bool:
    return isinstance(size, (int, float)) and not isinstance(size, bool) and 0 <= size < 1e210


def iso(t: float) -> str:
    """Seconds since 1970 as a UTC time, the form every kept file uses."""
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# Two times this close count as the same moment; a kept time further ahead than this means a clock was moved, or the
# file comes from a computer whose clock is ahead.
AHEAD_SECONDS = 5 * 60
CLOCK_MOVED = ("ahead of this computer's clock, so the clock was changed or is wrong. Check that the clock is right")


def is_ahead(at: Any, now: float) -> bool:
    """Whether a kept time lies ahead of now; False when it is not a time."""
    try:
        return parse_iso(at) > now + AHEAD_SECONDS
    except (TypeError, ValueError):
        return False


def parse_iso(text: str) -> float:
    """A time like 2026-12-15T02:30:00Z (or with an offset) as seconds; ValueError if not one."""
    d = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    if d.tzinfo is None:
        raise ValueError("a time needs its zone, like 2026-12-15T02:30:00Z")
    return d.timestamp()


def kept_seconds(value: Any) -> float | None:
    """A kept time as seconds, None for one that is missing or damaged. S3 always keeps the zone, so a time without one is
    damage too."""
    at = read_kept(value, needs_zone=True)
    return at.timestamp() if at else None


# A time of day carries its zone ("09:44 ET"), so it is never read as UTC; US zones by their family name, as the
# Redshift tool and the Overview write them.
ZONE_WORDS = {"EST": "ET", "EDT": "ET", "CST": "CT", "CDT": "CT", "MST": "MT", "MDT": "MT", "PST": "PT", "PDT": "PT",
              # Windows gives a zone's long name.
              "Coordinated Universal Time": "UTC",
              **{f"{word} {time_of_year} Time": short for word, short in (
                  ("Eastern", "ET"), ("Central", "CT"), ("Mountain", "MT"), ("Pacific", "PT"))
                 for time_of_year in ("Standard", "Daylight")}}


def zone_word(a: datetime) -> str:
    """ET, CT, MT, PT for the US zones, else the zone's own short name (UTC, CET, +0530); where the system has only a long
    one (Windows: W. Europe Standard Time), the offset (+0100)."""
    name = a.tzname() or "UTC"
    return ZONE_WORDS.get(name) or (a.strftime("%z") if " " in name else name)


def local(t: datetime, tz: tzinfo | None = None) -> datetime:
    """t in tz, or in this machine's zone (TZ) at that moment, so summer and winter times each get their own offset."""
    return t.astimezone(tz) if tz is not None else t.astimezone()


def clock_text(t: datetime, tz: tzinfo | None = None) -> str:
    """A time of day with its zone: 09:44 ET."""
    a = local(t, tz)
    return f"{a.strftime('%H:%M')} {zone_word(a)}"


def when_text(at: Any, tz: tzinfo | None = None) -> str:
    """An ISO time (or a datetime) as 2026-12-15 09:44 ET, in this machine's zone (or tz) with its zone named (as
    it was when it cannot be read). Pages use it instead of the raw 2026-12-15T14:44:00Z, which a screen reader
    spells out letter by letter; local with its zone, like the Overview's
    times."""
    t = at
    if not isinstance(t, datetime):
        text = str(at or "")
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:\d{2})", text):
            return text or "earlier"
        try:
            t = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return text
    if t.tzinfo is None:
        return str(at)
    try:
        a = local(t, tz)
    except (OverflowError, ValueError):      # within hours of year 1 or 9999: as it is
        a = t
    return f"{a.date().isoformat()} {clock_text(a, a.tzinfo)}"


class State:
    """The tool's own files in the state folder: the last check, activity, storage numbers and more. Each change is made
    under the folder's lock, as the service, the nightly check and a terminal may write at the same time."""

    def __init__(self, folder: str | os.PathLike[str], clock: Callable[[], float] = time.time) -> None:
        self.folder = Path(folder).expanduser()
        self.clock = clock
        self.trouble: StateFolderError | None = None     # why the last write here failed, until one works again

    # ------------------------------------------------------------ files

    def _read(self, name: str) -> Any:
        """A file's JSON; None when it is missing or cannot be read as JSON (damaged, nested too deeply, not UTF-8, a
        folder)."""
        texts = getattr(_LOOK, "texts", None)
        path = self.folder / name
        if texts is not None and not self._holding():
            if path not in texts:
                try:
                    texts[path] = path.read_text(encoding="utf-8")
                except (OSError, ValueError):
                    # Reads as missing for this look (the docstring); the next look reads it anew.
                    texts[path] = ""
            text = texts[path]
        else:
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, ValueError):
                # The docstring: None when it is missing or cannot be read.
                return None
        try:
            return read_json(text)      # read anew each time: a page may change what it gets
        except ValueError:
            return None

    def look_again(self, name: str) -> None:
        """Within one_look(): read this file anew, as another thread was waited for that wrote it."""
        (getattr(_LOOK, "texts", None) or {}).pop(self.folder / name, None)

    def _write(self, name: str, doc: Any, compact: bool = False) -> None:
        """Write a whole file at once (a temp file of its own, then renamed), owner-only; StateFolderError when the
        folder takes no files, and then the old file is as it was. compact: no line breaks, for a large file nobody reads.
        What is read from AWS is not written any more once S3 is disconnected (kept_reads.py)."""
        if name != LENS_FILE and READS.closed(name):    # that one holds a choice too: save_lens_report asks
            return
        text = json.dumps(doc, separators=(",", ":")) if compact else json.dumps(doc, indent=2)
        with self._writing():
            self._make_folder()
            write_whole(self.folder / name, text)
        self.look_again(name)

    def _make_folder(self) -> None:
        try:
            make_state_folder(self.folder)
        except OSError as e:
            raise StateFolderError(self.folder, e) from e

    @contextmanager
    def _writing(self):
        """Remember whether the folder took the last file, for the pages (trouble)."""
        try:
            yield
        except StateFolderError as e:
            self.trouble = e
            raise
        self.trouble = None

    def room(self) -> None:
        """Whether the folder takes a file now, by writing one and removing it: StateFolderError when not. Asked before
        work whose result would be lost."""
        with self._writing():
            self._make_folder()
            probe = self.folder / f".room-{os.getpid()}-{threading.get_ident()}.tmp"
            try:
                write_whole(probe, "x" * ROOM_BYTES)
            finally:
                try:
                    probe.unlink()
                except OSError:
                    # A probe that cannot be removed is cleared by tidy().
                    pass

    def _key(self) -> str:
        return os.path.normcase(os.path.abspath(self.folder))

    def _holding(self) -> bool:
        return bool(_HELD.__dict__.get("depth", {}).get(self._key()))

    @contextmanager
    def _locked(self):
        """Read, change and write back with no other writer in between (the service's threads, the nightly
        check and the hourly reading share the folder). Re-entrant within a thread."""
        key = self._key()
        with _LOCKS_GUARD:
            lock = _LOCKS.setdefault(key, threading.RLock())
        held = _HELD.__dict__.setdefault("depth", {})
        with lock:
            if held.get(key):
                held[key] += 1
                try:
                    yield
                finally:
                    held[key] -= 1
                return
            with self._writing():
                self._make_folder()
                fd = self._lock_fd()
            held[key] = 1
            try:
                if os.name == "nt":
                    # All writers lock byte zero, even on an empty file. Closing releases it.
                    msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
                else:
                    fcntl.flock(fd, fcntl.LOCK_EX)
                yield
            finally:
                held[key] = 0
                os.close(fd)

    def locked(self):
        """The state folder's lock, for a caller that reads, changes and writes back a file here itself (the daily
        history, the console's settings and their Needs you items, an entry refreshed after an apply)."""
        return self._locked()

    def _lock_fd(self) -> int:
        """The lock file, opened for flock. A lock file left behind by a process that died is harmless (flock is
        released with its process); one made read-only or a folder in its place is opened for reading, which
        flock takes as well, so a save never fails over it."""
        path = self.folder / LOCK_FILE
        try:
            return os.open(path, os.O_WRONLY | os.O_CREAT, 0o600)
        except OSError as e:
            try:
                return os.open(path, os.O_RDONLY)
            except OSError:         # not there and cannot be made: the first reason is the one to tell
                raise StateFolderError(self.folder, e) from e

    def tidy(self, older_than: float = 3600.0) -> None:
        """Remove the temp files a process killed while saving left behind (the file itself is whole, old or new).
        Only old ones: a younger one may be a save under way in another process."""
        for folder in (self.folder, self.folder / "undo"):
            for p in folder.glob(".*.tmp"):
                try:
                    if time.time() - p.stat().st_mtime >= older_than:
                        p.unlink()
                except OSError:
                    # Gone meanwhile, or not ours to remove: the next tidy tries again.
                    pass

    # ------------------------------------------------------------ the last check

    def hold_checking(self) -> ALIVE.Held | None:
        """Held while a check runs whose result is kept here, so the pages can say so (release() it after)."""
        return ALIVE.hold(self.folder / CHECKING_FILE, wait=0.5)

    def checking(self) -> bool:
        """Whether such a check runs now, in this process or another; one that was killed does not count."""
        found, left = ALIVE.take(self.folder / CHECKING_FILE)
        if left is not None:
            left.release()
        return found == ALIVE.HELD

    def save_check(self, result: dict[str, Any] | None, error: str | None = None, *,
                   started: float | None = None, mark: str | None = None) -> None:
        """A check's result (as `tw-s3 check --json` prints it), or the reason it could not run.
        started: when the check began (the Home timeline's span). mark: the mark of the account it read
        (not_in_use.account_mark), never the number. A new check clears the items snoozed until the next check."""
        with self._locked():
            self._save_check(result, diagnostic(error), started, mark)

    def _save_check(self, result: dict[str, Any] | None, error: str | None, started: float | None, mark: str | None) -> None:
        earlier = self.last_check()
        if result is not None and not error:
            result = carry_unchecked(result, earlier)
        if error:
            # A check that could not run (a sign-in run out, the listing refused) keeps the last full check's
            # buckets, with that check's time, so the Buckets list and Overview do not empty out until the next
            # good check (they said "No managed buckets yet"); the error says this one failed, and when.
            before = self.last_check()
            kept = (before or {}).get("result")
            if isinstance(kept, dict) and isinstance((before or {}).get("at"), str):
                self._write(CHECK_FILE, {"at": before["at"], "result": kept, "error": error,
                                         "failed_at": iso(self.clock()),
                                         **({"account": before["account"]} if before.get("account") else {})})
            else:
                self._write(CHECK_FILE, {"at": iso(self.clock()), "result": None, "error": error})
        else:
            self._write(CHECK_FILE, {"at": iso(self.clock()), "result": result, "error": error,
                                     **({"account": mark} if mark else {})})
        if error:
            self.add_activity("The check could not run", "broken", details=error, kind="check", started=started)
        else:
            what, tone = check_line(result or {})
            self.add_activity(what, tone, kind="check", started=started)
        if not error:
            # Items snoozed "until the next check" wait for a check that ran: one that could not run (a sign-in
            # run out) read nothing.
            snoozed = {k: v for k, v in self.snoozes().items() if v != UNTIL_NEXT_CHECK}
            self._write_snoozes(snoozed, self._snoozed_at())
            # When each bucket was first seen drifted (the Overview's "2 days"); cleared once it matches again.
            was = self.drift_since()
            now = iso(self.clock())
            # A bucket not read this time keeps its date, so its drift is not new when it is read again.
            self._write(DRIFT_FILE, {b["bucket"]: was.get(b["bucket"], now) for b in (result or {}).get("buckets", [])
                                     if isinstance(b, dict) and "bucket" in b and (
                                         b.get("status") == "differs"
                                         or (b.get("status") == UNCHECKED and b["bucket"] in was))})
            from . import broke as BROKE        # it reads this module's names
            self._write(BROKE_FILE, BROKE.after_check(self._read(BROKE_FILE), result, earlier, self.clock()), compact=True)

    def broke(self) -> Any:
        """What was noted of what broke, as the file has it (broke.sound says what of it can be used)."""
        return self._read(BROKE_FILE)

    def note_sign_in(self, lost: dict[str, Any] | None, back: datetime | None) -> None:
        """Note whether AWS takes the tool's sign-in (broke.after_look). Written only when something is new."""
        from . import broke as BROKE
        with self._locked():
            kept = self._read(BROKE_FILE)
            now = BROKE.after_look(kept, lost, back, self.clock())
            if now != kept:
                self._write(BROKE_FILE, now, compact=True)

    def drift_since(self) -> dict[str, str]:
        """Since when each bucket differs: {bucket: time}."""
        doc = self._read(DRIFT_FILE)
        return {k: v for k, v in doc.items() if isinstance(v, str)} if isinstance(doc, dict) else {}

    def last_check(self) -> dict[str, Any] | None:
        """{"at", "result", "error"}; a result of the wrong shape reads as None, and its bucket list keeps only
        entries with a bucket name (a hand-edited or half-written file must not stop the pages)."""
        doc = self._read(CHECK_FILE)
        if not (isinstance(doc, dict) and "at" in doc):
            return None
        result = doc.get("result")
        if not isinstance(result, dict):
            return {**doc, "result": None}
        buckets = result.get("buckets")
        buckets = [_entry(b) for b in buckets if isinstance(b, dict) and isinstance(b.get("bucket"), str)] \
            if isinstance(buckets, list) else []
        # The numbers and error list the pages count: a damaged one reads
        # as what the bucket list shows, not as "x buckets" or the length of a string.
        errors = result.get("errors")
        errors = [e for e in errors if isinstance(e, dict)] if isinstance(errors, list) else []
        skipped = result.get("unmanaged_skipped")
        skipped = skipped if isinstance(skipped, int) and not isinstance(skipped, bool) and skipped >= 0 else 0
        fixed = {**result, "buckets": buckets, "errors": errors, "unmanaged_skipped": skipped}
        if "unmanaged" in result and not isinstance(result["unmanaged"], list):
            del fixed["unmanaged"]      # damaged: as a report from before the list (unmanaged.search says so)
        return {**doc, "result": {**fixed, "managed": managed_count(fixed)}}

    def entry(self, bucket: str) -> dict[str, Any] | None:
        """A bucket's row in the last check; None when the check did not find it."""
        last = self.last_check()
        for b in ((last or {}).get("result") or {}).get("buckets", []):
            if b.get("bucket") == bucket:
                return b
        return None

    def fill_search_fields(self, original: dict[str, Any], fields: dict[str, Any]) -> None:
        """A tag lookup may finish after a newer check or a deletion."""
        with self._locked():
            last = self.last_check()
            for row in ((last or {}).get("result") or {}).get("buckets", []):
                if row == original:
                    row.update(fields)
                    self._write(CHECK_FILE, last)
                    return

    def refresh(self, bucket: str, entry: dict[str, Any] | None, others: int = 0,
                unmanaged: dict[str, Any] | None = None) -> None:
        """After an apply through the service: put this bucket's new state into the last check
        (entry None: it was deleted or let go), so pages show it before the next nightly check.
        others: how many more, or fewer, buckets of the account are not managed since.
        unmanaged: the row of a bucket that was let go, for the list to choose from (unmanaged.py)."""
        with self._locked():
            self._refresh(bucket, entry, others)
            if unmanaged is not None:
                self._keep_unmanaged(unmanaged)

    def other_tags(self) -> dict[str, dict[str, str]]:
        """The tags of the buckets nobody manages here, as the last check read them: for a search, never for a write."""
        doc = self._read(OTHER_TAGS_FILE)
        return {k: v for k, v in doc.items() if isinstance(v, dict)} if isinstance(doc, dict) else {}

    def save_other_tags(self, tags: dict[str, dict[str, str]]) -> None:
        """Keep the tags of the buckets this tool does not manage."""
        with self._locked():
            self._write(OTHER_TAGS_FILE, tags, compact=True)

    def keep_unmanaged(self, row: dict[str, Any], tags: dict[str, str] | None = None) -> None:
        """Put what was just read of a bucket nobody manages into the kept list; nothing without such a list. tags: its tags, when
        they were read, kept beside the others (other_tags)."""
        with self._locked():
            self._keep_unmanaged(row)
            if tags is not None:
                self._write(OTHER_TAGS_FILE, {**self.other_tags(), row["bucket"]: tags}, compact=True)

    def _keep_unmanaged(self, row: dict[str, Any]) -> None:
        last = self.last_check()
        rows = ((last or {}).get("result") or {}).get("unmanaged")
        if isinstance(rows, list):
            last["result"]["unmanaged"] = [*(r for r in rows if not (isinstance(r, dict) and r.get("bucket") == row["bucket"])), row]
            self._write(CHECK_FILE, last)

    def _refresh(self, bucket: str, entry: dict[str, Any] | None, others: int = 0) -> None:
        last = self.last_check()
        checked = bool(last and last.get("result"))
        if not checked:
            # No check has run yet (a fresh install), or the last one failed: start the list with
            # this bucket rather than leave it unseen until the nightly check.
            if entry is None:
                return
            last = {"at": iso(self.clock()), "error": (last or {}).get("error"),
                    "result": {"buckets": [], "errors": [], "unmanaged_skipped": 0}}
        result = last["result"]
        if any(b["bucket"] == bucket and b["status"] != (entry or {}).get("status")
               for b in result.get("buckets", [])):
            last.setdefault("daily_summary", check_line(result)[0])
        skipped = result.get("unmanaged_skipped")
        if others and isinstance(skipped, int):
            result["unmanaged_skipped"] = max(0, skipped + others)
        before = next((b for b in result.get("buckets", []) if b.get("bucket") == bucket), None)
        buckets = [b for b in result.get("buckets", []) if b.get("bucket") != bucket]
        if entry is not None:       # added: this record's check did not see it
            buckets.append({**entry, **({"added": True} if checked and (before is None or before.get("added")) else {})})
        buckets.sort(key=lambda b: b.get("bucket", ""))
        counts: dict[str, int] = {}
        for b in buckets:
            status = str(b.get("status") or "unknown")
            counts[status] = counts.get(status, 0) + 1
        if isinstance(result.get("unmanaged"), list):       # managed from now on, so no longer offered to choose
            result["unmanaged"] = [r for r in result["unmanaged"] if not (isinstance(r, dict) and r.get("bucket") == bucket)]
        result.update(buckets=buckets, managed=len(buckets), counts=counts,
                      clean=not result.get("errors") and all(b.get("status") == "ok" for b in buckets))
        result["status"] = "clean" if result["clean"] else "differences"
        self._write(CHECK_FILE, last)

    # ------------------------------------------------------------ snoozed items

    def snoozes(self) -> dict[str, str]:
        """What someone hid from Needs you, and until when."""
        doc = self._read(SNOOZE_FILE)
        return {k: v for k, v in doc.items() if k != SNOOZED_AT} if isinstance(doc, dict) else {}

    def _snoozed_at(self) -> dict[str, str]:
        doc = self._read(SNOOZE_FILE)
        at = doc.get(SNOOZED_AT) if isinstance(doc, dict) else None
        return at if isinstance(at, dict) else {}

    def _write_snoozes(self, snoozed: dict[str, str], at: dict[str, str]) -> None:
        at = {k: v for k, v in at.items() if k in snoozed}
        self._write(SNOOZE_FILE, {**snoozed, **({SNOOZED_AT: at} if at else {})})

    def snooze(self, item: str, until: str) -> None:
        """until: an ISO time, or UNTIL_NEXT_CHECK."""
        with self._locked():
            at = {k: v for k, v in self._snoozed_at().items() if k != item}
            if until != UNTIL_NEXT_CHECK:
                at[item] = iso(self.clock())
            self._write_snoozes({**self.snoozes(), item: until}, at)

    def snoozed(self, item: str) -> bool:
        """Whether an item is hidden now."""
        until = self.snoozes().get(item)
        if until is None:
            return False
        if until == UNTIL_NEXT_CHECK:
            return True
        if is_ahead(self._snoozed_at().get(item), self.clock()):
            return False        # hidden while the clock was ahead: "for a day" would last until that day comes
        try:
            return parse_iso(until) > self.clock()
        except ValueError:
            return False

    # ------------------------------------------------------------ stats, activity, request metrics

    def stats(self) -> dict[str, Any] | None:
        """{"at", "stats"}; None when missing or of the wrong shape. Per-bucket readings that are not a reading
        (not an object, or a size that is not a number of GB) are left out: a hand-edited or half-written file
        must not stop the pages."""
        doc = self._read(STATS_FILE)
        if not (isinstance(doc, dict) and "at" in doc and isinstance(doc.get("stats"), dict)):
            return None
        per = doc["stats"].get("per_bucket")
        clean = {}
        for name, row in per.items() if isinstance(per, dict) else ():
            if not isinstance(row, dict) or not (_gb(row.get("size_gb")) or row.get("size_gb", False) is None):
                continue
            count = row.get("objects")
            if count is not None and not (_gb(count) and count == int(count)):
                row["objects"] = None
            clean[name] = row
        return {**doc, "stats": {**doc["stats"], "per_bucket": clean}}

    def save_stats(self, stats: dict[str, Any]) -> None:
        """Keep a new reading of the storage numbers; the problem of an earlier reading goes."""
        # Both files under the lock, so a reading that failed at the same moment cannot leave its problem beside
        # these numbers.
        with self._locked():
            self._write(STATS_FILE, {"at": iso(self.clock()), "stats": stats})
            self._write(STATS_PROBLEM_FILE, {})

    def save_stats_problem(self, problem: str) -> None:
        """Why the last storage reading failed (an error code, never a secret); cleared by the next good one."""
        with self._locked():
            self._write(STATS_PROBLEM_FILE, {"at": iso(self.clock()), "problem": diagnostic(problem)[:200]})

    def stats_problem(self) -> str | None:
        """Why the last reading of the storage numbers failed; None when it did not."""
        doc = self._read(STATS_PROBLEM_FILE)
        return doc.get("problem") if isinstance(doc, dict) else None

    def lens(self) -> dict[str, Any]:
        """{"on": bool, "at": when turned on, "read_at": last read, "report": lens.read_report's answer}."""
        doc = self._read(LENS_FILE)
        return doc if isinstance(doc, dict) else {}

    def set_lens(self, on: bool) -> None:
        """Note that the daily storage report is on or off. Off also forgets the report that was read."""
        # Under the lock: save_lens_report reads, changes and writes the same file, and must not put back the old
        # on/off over this one.
        with self._locked():
            self._write(LENS_FILE, {"on": on, "at": iso(self.clock())} if on else {"on": False})

    def save_lens_report(self, report: dict[str, Any] | None, problem: str | None = None) -> None:
        """Keep the storage report just read, or why it could not be read: the last good one then stays."""
        if READS.closed(LENS_FILE):
            return
        with self._locked():
            doc = self.lens()
            doc.update(read_at=iso(self.clock()), problem=diagnostic(problem))
            if report is not None:
                doc["report"] = report
            self._write(LENS_FILE, doc)

    def inventory(self, bucket: str) -> dict[str, Any]:
        """{"good": the last good report's run, "since": when the tool set the report, "seen": when a page first saw it}."""
        doc = self._read(INVENTORY_FILE)
        found = doc.get(bucket) if isinstance(doc, dict) else None
        return found if isinstance(found, dict) else {}

    def keep_inventory(self, bucket: str, entry: dict[str, Any] | None) -> None:
        """Change what is kept for one bucket (a None value drops that part); entry None forgets the bucket."""
        with self._locked():
            doc = self._read(INVENTORY_FILE)
            doc = doc if isinstance(doc, dict) else {}
            old = doc.get(bucket)
            new = {k: v for k, v in {**self.inventory(bucket), **entry}.items() if v} if entry is not None else {}
            if new == (old or {}):
                return
            doc.pop(bucket, None)
            if new:
                doc[bucket] = new
            self._write(INVENTORY_FILE, doc)

    def set_inventory(self, bucket: str, on: bool) -> None:
        """The tool set the bucket's report, or turned it off: a new one is waited for from now. The last good date stays."""
        self.keep_inventory(bucket, {"since": iso(self.clock()) if on else None, "seen": None})

    def access_reads(self) -> dict[str, Any]:
        """What the nightly access-log pass kept (forgotten.read_logs): counts and dates only; {} when none."""
        doc = self._read(READS_FILE)
        return doc if isinstance(doc, dict) else {}

    def save_access_reads(self, doc: dict[str, Any]) -> None:
        """Keep what the nightly access-log pass found."""
        with self._locked():
            self._write(READS_FILE, doc)

    def org_accounts(self) -> dict[str, Any]:
        """The account list last read from AWS Organizations (org.py); {} when none."""
        doc = self._read(ORG_FILE)
        return doc if isinstance(doc, dict) else {}

    def save_org_accounts(self, doc: dict[str, Any]) -> None:
        """Keep the account list read from AWS Organizations."""
        with self._locked():
            self._write(ORG_FILE, doc)

    def save_outside(self, region: str, rows: list[dict[str, Any]] | None, partial: bool = False) -> None:
        """Keep a region's changes made outside this tool. rows None: the read failed, so the old ones stay and the list
        counts as partial."""
        with self._locked():
            doc = self._read("outside.json")
            if not isinstance(doc, dict):
                doc = {}
            if rows is not None:
                doc[region] = rows
            doc["partial:" + region] = partial or rows is None
            self._write("outside.json", doc)

    def outside_partial(self) -> bool:
        """Whether some region's changes made outside this tool could not be read whole."""
        doc = self._read("outside.json")
        return isinstance(doc, dict) and any(k.startswith("partial:") and v is True for k, v in doc.items())

    def activity(self) -> list[dict[str, Any]]:
        """The tool's own records and the changes made outside it in the last 90 days, oldest first."""
        local = self.local_activity()
        doc = self._read("outside.json")
        if not isinstance(doc, dict):
            return local
        cutoff = iso(self.clock() - 90 * 86400)
        outside = [a for rows in doc.values() if isinstance(rows, list) for a in rows
                   if isinstance(a, dict) and a.get("outside") is True and isinstance(a.get("at"), str)
                   and a["at"] >= cutoff and isinstance(a.get("what"), str)]
        return sorted(local + outside, key=lambda a: a["at"])

    def local_activity(self) -> list[dict[str, Any]]:
        """The records, oldest first; entries of the wrong shape (no time or no words) are left out."""
        doc = self._read(ACTIVITY_FILE)
        return [a for a in doc if isinstance(a, dict) and isinstance(a.get("at"), str)
                and isinstance(a.get("what"), str)] if isinstance(doc, list) else []

    def add_activity(self, what: str, tone: str | None = None, details: str | None = None, *,
                     kind: str | None = None, started: float | None = None, bucket: str | None = None, apart: bool = False) -> None:
        """apart: a bucket managed, kept beside the newest MAX_ACTIVITY others (MAX_APART). kind: the timeline lane ("check" or "change"); started: when the work began (the timeline's span);
        bucket: the bucket a change was made to (its page's history)."""
        entry = {k: v for k, v in {"at": iso(self.clock()), "what": what, "tone": tone, "details": details,
                                   "kind": kind, "from": iso(started) if started is not None else None,
                                   "bucket": bucket, "apart": apart or None}.items()
                 if v is not None}
        with self._locked():
            rows = self.local_activity() + [diagnostic(entry)]
            old = [i for i, a in enumerate(rows) if not a.get("apart")][:-MAX_ACTIVITY] + [i for i, a in enumerate(rows) if a.get("apart")][:-MAX_APART]
            self._write(ACTIVITY_FILE, [a for i, a in enumerate(rows) if i not in set(old)])

    def previews(self) -> dict[str, str]:
        """The plans the service showed: {checksum: when}."""
        doc = self._read(PREVIEW_FILE)
        return {k: v for k, v in doc.items() if isinstance(k, str) and isinstance(v, str)} if isinstance(doc, dict) else {}

    def remember_preview(self, checksum: str) -> None:
        """A plan the service showed: /v1/apply makes no other."""
        with self._locked():
            kept = {k: v for k, v in self.previews().items() if self._recent(v)}
            kept[checksum] = iso(self.clock())
            self._write(PREVIEW_FILE, dict(sorted(kept.items(), key=lambda kv: kv[1])[-PREVIEW_MAX:]))

    def forget_preview(self, checksum: str) -> None:
        """The plan was made: the same plan is made again only once it is shown again."""
        with self._locked():
            kept = self.previews()
            if kept.pop(checksum, None) is not None:
                self._write(PREVIEW_FILE, kept)

    def previewed(self, checksum: str) -> bool:
        """Whether this plan was shown lately, so that it may be made."""
        at = self.previews().get(checksum)
        return at is not None and self._recent(at)

    def _recent(self, at: str) -> bool:
        """Shown in the last PREVIEW_DAYS. One dated up to a day ahead still counts, as a clock put right by some hours
        must not lose a plan just shown; further ahead it would stay good for months."""
        now = self.clock()
        return iso(now - PREVIEW_DAYS * 86400) <= at <= iso(now + 86400)

    def metrics_on(self) -> list[str]:
        """The buckets whose request metrics this tool turned on."""
        doc = self._read(METRICS_FILE)
        return sorted(b for b in doc if isinstance(b, str)) if isinstance(doc, list) else []

    def set_metrics(self, bucket: str, on: bool) -> None:
        """Note that a bucket's request metrics are on or off."""
        with self._locked():
            now = set(self.metrics_on())
            (now.add if on else now.discard)(bucket)
            self._write(METRICS_FILE, sorted(now))
