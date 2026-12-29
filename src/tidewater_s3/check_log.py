"""The log of a nightly check run by cron keeps a limit.

The line that tw-s3 schedule --kind cron writes appends each night's output to check.log in the state folder. A kept
check (tw-s3 check --save) shortens that file before it says anything, so a line installed long ago has the limit too and
nobody edits a crontab. The timer and the packaged service write no such file: nothing happens there.

The file is shortened in place, never replaced: cron's shell has it open for appending, and its next words go to the end
of this same file.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

LOG_FILE = "check.log"
NIGHTS = 14                       # with the one that is about to be written
MAX_BYTES = 5 * 1024 * 1024       # of the nights before it, for an account with very many buckets


def _ends(line: bytes) -> bool:
    """Whether this line is the last of a night's output: one JSON document, on many lines or on one."""
    line = line.rstrip()
    return line == b"}" or (line.startswith(b"{") and line.endswith(b"}") and len(line) > 1)


def newest(data: bytes, nights: int, cut: bool = False) -> bytes:
    """The last nights of a log, with what follows the last one that ended. cut: data begins part-way through a night,
    which is left out when a later one is there."""
    lines = data.splitlines(keepends=True)
    after = [i + 1 for i, line in enumerate(lines) if _ends(line)]      # where the next night begins
    starts = after if cut else [0, *after]
    ended = len(after) - 1 if cut else len(after)
    if ended > nights:
        return b"".join(lines[starts[ended - nights]:])
    return b"".join(lines[starts[0]:] if starts else lines[1:])


def shorten(folder: str | os.PathLike[str], nights: int = NIGHTS, max_bytes: int = MAX_BYTES) -> bool:
    """Leave the last nights in the folder's check.log, one fewer than the limit as tonight's comes after them. True when
    something was taken out. A log that cannot be shortened never stops a check."""
    path = Path(folder).expanduser() / LOG_FILE
    try:
        if not stat.S_ISREG(path.stat().st_mode):
            return False
        with path.open("r+b") as f:
            size = f.seek(0, os.SEEK_END)
            cut = size > max_bytes
            f.seek(size - max_bytes if cut else 0)
            data = f.read()
            kept = newest(data, nights - 1, cut)
            if len(kept) == size or os.fstat(f.fileno()).st_size != size:     # all fits, or another check writes now
                return False
            f.seek(0)
            f.write(kept)
            f.truncate()
        return True
    except OSError:
        # The docstring: no log (the usual case), or one this user may not write. The check matters more.
        return False
