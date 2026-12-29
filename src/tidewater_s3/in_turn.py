"""Large pages one after the other, so that many people at once do not each fill the memory.

A page over all buckets reads the kept files whole: with 5,000 buckets that is 465 MB or more while it is put together,
and ten such pages at once took over 4 GB. Python puts pages together on one processor at a time anyway, so one after the other
the last of them is ready no later. Only where the kept files are large; a small account never waits here.

asked() is around each request; take() is called where a page begins to read. A page that asks AWS first does so before
take(), so a slow answer from AWS keeps nobody else waiting. The turn ends with the request.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .history import HISTORY_FILE
from .state import STATS_FILE

LARGE_BYTES = 5 * 1024 * 1024      # the kept history and storage numbers together: about 280 buckets with all the days it keeps
WAIT_SECONDS = 60.0                # then the page goes ahead beside the other one: a page may be slow, never stuck

_TURN = threading.Lock()
_MINE = threading.local()          # asked: within a request; held: this request has the turn


def _large(folder: Path) -> bool:
    size = 0
    for name in (HISTORY_FILE, STATS_FILE):
        try:
            size += (folder / name).stat().st_size
        except OSError:
            # Not kept yet: nothing to read.
            pass
    return size >= LARGE_BYTES


@contextmanager
def asked() -> Iterator[None]:
    """One request: a turn taken within it ends with it."""
    _MINE.asked, _MINE.held = True, False
    try:
        yield
    finally:
        held, _MINE.asked, _MINE.held = _MINE.held, False, False
        if held:
            _TURN.release()


def take(folder: Path) -> None:
    """Wait until no other request puts a large page together. Nothing outside a request (the command line, the nightly
    check), for a request that has the turn already, or while the kept files are small."""
    if getattr(_MINE, "asked", False) and not _MINE.held and _large(folder):
        _MINE.held = _TURN.acquire(timeout=WAIT_SECONDS)
        if not _MINE.held:
            _MINE.asked = False     # it waited once: a page has many parts, and each would wait as long again
