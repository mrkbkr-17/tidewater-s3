"""Whether work left half-done is still under way: a lock file the operating system lets go of when its process ends.

An apply (undo.py) and a reading of the storage numbers (web.py) hold one while they run. A process that was killed, a
restart or a power cut leaves the file with nobody holding it, so the next start can tell "cut short" from "still
running in another process" with no guess from a process number or a clock.
Where the folder takes no locks, hold() answers None and the caller goes by age.

The file is removed while it is still locked, so another process may have opened it just before: a lock counts only when
the file locked is still the one with that name.
"""

from __future__ import annotations

import errno
import os
import time
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:
    import fcntl

__all__ = ["FREE", "HELD", "LEFT", "MINE", "Held", "claim", "hold", "take"]

HELD = "held"     # a live process has it
LEFT = "left"     # its process ended without letting go: the work was cut short
FREE = "free"     # no such file: never started, finished, or a folder that takes no locks
MINE = "mine"     # claim(): held by the caller now


class Held:
    """A lock file held by this process until release()."""

    def __init__(self, path: Path, fd: int) -> None:
        self.path, self.fd = path, fd

    def release(self) -> None:
        """The work has an outcome: the file goes, then the lock."""
        if self.fd < 0:
            return
        fd, self.fd = self.fd, -1
        if os.name == "nt":      # an open file cannot be removed there
            os.close(fd)
        try:
            self.path.unlink()
        except OSError:
            # Already gone, or a folder that lets nothing go: the lock itself is given up just below.
            pass
        if os.name != "nt":
            os.close(fd)


def _lock(fd: int) -> None:
    if os.name == "nt":
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _named(path: Path, fd: int) -> bool:
    """Whether the open file is still the one with this name (its last holder may have removed it meanwhile)."""
    try:
        return os.path.samestat(os.fstat(fd), os.stat(path))
    except OSError:
        # The name is gone or cannot be looked at: not the file this lock is on.
        return False


def claim(path: Path, wait: float = 0.0) -> tuple[str, Held | None]:
    """Make and hold the lock file: MINE with it, HELD when another has it, FREE when this folder takes no locks.
    wait: seconds to try again for, as a process that only looks whether work was cut short holds it for a moment."""
    until = time.monotonic() + wait
    while True:
        try:
            fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        except OSError:
            # A folder that takes no files takes no locks: the work goes on unguarded, as the docstring says.
            return FREE, None
        try:
            _lock(fd)
            if _named(path, fd):
                os.utime(path)       # when this work began, also over a file left behind
                return MINE, Held(path, fd)
        except OSError as e:
            if e.errno not in (errno.EAGAIN, errno.EACCES, errno.EDEADLK):
                os.close(fd)
                return FREE, None
            if time.monotonic() >= until:
                os.close(fd)
                return HELD, None
        os.close(fd)                 # another's for now, or removed by its last holder: the file there now
        time.sleep(0.005)


def hold(path: Path, wait: float = 0.0) -> Held | None:
    """Make and hold the lock file; None when another has it or it cannot be made."""
    return claim(path, wait)[1]


def take(path: Path) -> tuple[str, Held | None]:
    """FREE, HELD, or LEFT with the lock now held by the caller (release() it once the work is settled)."""
    try:
        fd = os.open(path, os.O_RDWR)
    except FileNotFoundError:
        # No lock file: nothing is running.
        return FREE, None
    except OSError:
        return HELD, None        # cannot tell: leave it alone
    try:
        _lock(fd)
    except OSError:
        # Another process holds it: that is the answer, not an error.
        os.close(fd)
        return HELD, None
    if not _named(path, fd):
        os.close(fd)             # its holder finished and removed it since it was opened
        return FREE, None
    return LEFT, Held(path, fd)
