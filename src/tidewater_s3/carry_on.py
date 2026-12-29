"""Where a long copy or restore got to, so the next run goes on from there.

S3 keeps the parts of a big copy that was stopped (Ctrl-C, a lost network, the process killed, the machine off), but not what
they were for. Place keeps that: a small file for each copy under way in the state folder (carry-on/), written before its first
part and removed when the copy has an outcome. S3's own list says which parts it has, so nothing here counts them.

Brought is the same for restore --deleted: a line for each file brought back, so the next run can say how far the last one
came. What is in the bucket decides what is done; these files are only for the words and for finding the parts again.

Owner-only, no secrets, and nothing here talks to AWS. When the folder takes no files, a copy goes on without: it then clears
its parts when it stops, and starts over.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from . import alive as ALIVE
from .depth import loads as read_json
from .keep import write_whole

FOLDER = "carry-on"
KIND = "tidewater-s3/copy-under-way"
VERSION = 1
TEXTS = ("upload_id", "etag", "sent", "started_at")     # what a file must hold, as text


class Busy(Exception):
    """Another tw-s3 is making this very copy now."""


def _folder(state_dir: str | os.PathLike[str]) -> Path:
    folder = Path(state_dir).expanduser() / FOLDER
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    return folder


def _named(*parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:32]


def now() -> str:
    """The time in UTC, as the place file has it."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class Place:
    """One copy's file, held by this process until close(). doc: what an earlier run left, or None. OSError when the state
    folder takes no files; Busy when another process holds it."""

    def __init__(self, state_dir: str | os.PathLike[str], *copy: Any) -> None:
        self.path = _folder(state_dir) / f"{_named(*copy)}.json"
        state, self._held = ALIVE.claim(self.path.with_name(f".{self.path.stem}.running"), wait=0.25)
        if state == ALIVE.HELD:
            raise Busy
        self.doc = self._read()

    def _read(self) -> dict[str, Any] | None:
        """A file that is damaged or of another version counts as none: the copy then starts over."""
        try:
            doc = read_json(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            # The docstring: no readable note means the copy starts over.
            return None
        if not isinstance(doc, dict) or doc.get("kind") != KIND or doc.get("version") != VERSION or \
                not all(isinstance(doc.get(k), str) for k in TEXTS) or \
                not all(type(doc.get(k)) is int and doc[k] > 0 for k in ("size", "step")):
            return None
        return doc

    def save(self, **doc: Any) -> bool:
        """Whether it is on the disk."""
        doc = {"kind": KIND, "version": VERSION, **doc}
        try:
            write_whole(self.path, json.dumps(doc, indent=2) + "\n", prefix=".copy-")
        except OSError:
            # The answer is the False: the caller then says the copy cannot be picked up.
            return False
        self.doc = doc
        return True

    def drop(self) -> None:
        """The copy has an outcome, or its parts are gone."""
        self.doc = None
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            pass        # its upload is gone, which the next run finds out

    def close(self) -> None:
        """Let go of the lock, so that another run may take the copy up."""
        if self._held is not None:
            self._held.release()
            self._held = None


class Brought:
    """The files one restore --deleted brought back, by name with the version made. began and earlier: what a run before this
    one left, "" and {} when there was none or it was finished."""

    def __init__(self, state_dir: str | os.PathLike[str], *note: Any) -> None:
        self.began, self.earlier = "", {}
        self._fd, self._lock, self._path = -1, threading.Lock(), None
        try:
            self._path = _folder(state_dir) / f"{_named(*note)}.restored"
            lines = self._path.read_bytes().split(b"\n")
        except OSError:
            # No note of an earlier run (or none can be read): this run starts from the beginning.
            return
        for line in lines:
            try:
                doc = read_json(line)
                self.earlier[str(doc["key"])] = str(doc["version_id"])
                self.began = self.began or str(doc["run"])
            except (ValueError, KeyError, TypeError):
                continue        # a last line cut short

    def add(self, key: str, version_id: str | None) -> None:
        """One more file is back. Left out when it cannot be written: the next run still finds the file there."""
        with self._lock:
            try:
                if self._path is None:
                    return
                if self._fd < 0:
                    self._run = now()
                    self._fd = os.open(self._path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
                    if self.earlier or os.fstat(self._fd).st_size:
                        os.write(self._fd, b"\n")      # after a line that was cut short
                os.write(self._fd, (json.dumps({"run": self._run, "key": key, "version_id": version_id or "null"}) + "\n").encode())
            except OSError:
                # The docstring: the file is back all the same, and the next run finds it there.
                pass

    def close(self, whole: bool) -> None:
        """whole: every file is back, so there is nothing to go on with."""
        if self._fd >= 0:
            os.close(self._fd)
            self._fd = -1
        if whole and self._path is not None:
            try:
                self._path.unlink(missing_ok=True)
            except OSError:
                # A note left behind names files that are back: the next run finds them and brings back none twice.
                pass
