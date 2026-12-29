"""Files the tool keeps on this machine, written whole or not at all, and plain words for when they cannot be.

A full disk, a disk turned read-only or a folder that is someone else's must never leave half a plan, undo note or
reading behind, nor take away the good file that was there.
"""

from __future__ import annotations

import errno
import os
from pathlib import Path

from tidewater_toolkit.files import write_private

__all__ = ["NO_ROOM", "StateFolderError", "keep_owner", "why", "write_whole"]

NO_ROOM = (errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC))


def why(e: OSError) -> str:
    """Why a file or folder could not be written, in a few plain words."""
    if isinstance(e, StateFolderError):
        return e.why
    if e.errno == errno.ENOSPC:
        return "the disk is full"
    if e.errno in NO_ROOM:
        return "your disk quota is used up"
    if e.errno == errno.EROFS:
        return "the disk is read-only"
    if isinstance(e, PermissionError):
        return "permission denied"
    if isinstance(e, (NotADirectoryError, FileExistsError)):
        return "part of the path is a file, not a folder"
    return (e.strerror or e.__class__.__name__).lower()


def way_on(e: OSError) -> str:
    """What to do about a state folder that takes no files, after why."""
    if e.errno in NO_ROOM:
        return "Make room there, then try again."
    return "Make that folder yours to write in, or name another in the setting state_dir, then try again."


class StateFolderError(OSError):
    """The state folder takes no files now. An OSError, so a place that can do without the file goes on as before.
    words: for a person at this machine; on_page: without this machine's path, for the console."""

    def __init__(self, folder: str | os.PathLike[str], cause: OSError) -> None:
        super().__init__(cause.errno, cause.strerror or cause.__class__.__name__, str(folder))
        self.why = why(cause)
        self.words = f"The state folder {folder} cannot be written: {self.why}. {way_on(cause)}"
        self.on_page = f"The tool's state folder cannot be written: {self.why}. {way_on(cause)}"


def keep_owner(fd: int, was: os.stat_result) -> None:
    """Give an open new file the owner and group of the file it stands in for. Only root can give a file away: without this a
    settings file changed with sudo would belong to root, and its owner could no longer write it."""
    if hasattr(os, "geteuid") and os.geteuid() == 0:     # Windows has neither
        os.fchown(fd, was.st_uid, was.st_gid)


def write_whole(path: Path, text: str, prefix: str | None = None, mode: int = 0o600) -> None:
    """Write a file of the state folder, owner-only: a temp file of its own, then renamed, so the old file stays whole
    until the new one is. mode: other permissions than owner-only, there from the moment the file has its name.
    StateFolderError when it cannot be. The name beside it starts with a dot, so State.tidy clears what a killed process left."""
    write_private(path, text, mode=mode, prefix=prefix or f".{path.name}.", error=lambda e: StateFolderError(path.parent, e))
