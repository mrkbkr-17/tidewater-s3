"""Stopping the service without cutting a change in half (an upgrade, a restart, a shutdown, Ctrl-C).

On a stop signal the service takes no new change, lets the ones under way finish, at most LIMIT seconds, and then ends.
Pages still answer meanwhile. A change that takes longer is cut off as by a power cut: its undo note says what was made,
and the next start puts it under Needs you (web.BucketsTool.recover).

The systemd unit has to wait longer than LIMIT before it kills: UNIT_LINES, which scripts/deb.py puts in the packaged unit
and tw-s3 install in the one it writes. KillMode=mixed: the signal goes to the service alone, not to the helper it signs
in to AWS with, which a running change may need. LIMIT is under systemd's own 90 seconds, for a unit without the lines.
"""

from __future__ import annotations

import contextlib
import signal
import threading
import time
from typing import Any, Iterator

LIMIT = 75.0            # seconds a running change gets
UNIT_SECONDS = 120      # seconds systemd waits before it kills
UNIT_LINES = f"KillMode=mixed\nTimeoutStopSec={UNIT_SECONDS}\n"
AFTER = "RestartSec=5\n"        # the line of the kit's units that they follow


class Changes:
    """The changes under way in this service."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running = 0
        self.stopping = False

    def begin(self) -> bool:
        """Count one more; False when the service is stopping and takes none."""
        with self._lock:
            if self.stopping:
                return False
            self._running += 1
            return True

    def end(self) -> None:
        """A change that begin() counted is over."""
        with self._lock:
            self._running -= 1

    def stop(self) -> None:
        """Take no new change from now on."""
        with self._lock:
            self.stopping = True

    def under_way(self) -> bool:
        """Whether a change is still being made."""
        return self._running > 0

    def wait(self, seconds: float) -> bool:
        """Wait until none is left; False when some still are after that many seconds."""
        until = time.monotonic() + seconds
        while self.under_way():
            if time.monotonic() >= until:
                return False
            time.sleep(0.05)
        return True


@contextlib.contextmanager
def on_signal(server: Any) -> Iterator[None]:
    """While the server serves, a stop signal ends it as above. A second Ctrl-C ends it at once."""
    changes = getattr(server, "changes", None)
    if changes is None or threading.current_thread() is not threading.main_thread():
        yield
        return

    def finish() -> None:
        if changes.under_way():
            print(f"Stopping: a change is under way and gets up to {LIMIT:.0f} seconds to finish.", flush=True)
            if not changes.wait(LIMIT):
                print("Stopped before the change was finished. The next start says what was made: see Needs you.", flush=True)
        server.shutdown()

    def stop(number: int, _frame: Any) -> None:
        if not changes.stopping:
            changes.stop()
            threading.Thread(target=finish, daemon=True, name="tw-s3-stop").start()
        elif number == signal.SIGINT:
            signal.default_int_handler(number, _frame)      # KeyboardInterrupt, as without this

    before = {s: signal.signal(s, stop) for s in (signal.SIGTERM, signal.SIGINT)}
    try:
        yield
    finally:
        for s, handler in before.items():
            signal.signal(s, handler)


def unit(text: str) -> str:
    """A systemd unit of the kit's with UNIT_LINES in it. ValueError when the kit's unit has changed."""
    if text.count(AFTER) != 1 or "TimeoutStopSec" in text or "KillMode" in text:
        raise ValueError("the kit's systemd unit is not as expected: look at where stopping.UNIT_LINES go")
    return text.replace(AFTER, AFTER + UNIT_LINES)
