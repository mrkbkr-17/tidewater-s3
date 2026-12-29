"""The packaged service's own check: the first one right after setup, then one every night at check_time.

Only the service of the Debian package has it (cli._serve); a source install keeps its timer (tw-s3 schedule). It is the
service and not a systemd timer, because the time is a setting: saved on the settings page it counts from that moment,
and the service may not change a timer, which belongs to root. It runs what `tw-s3 check --save` runs: that reads AWS,
changes nothing there and turns nothing on. Only when an admin turned on "Tidewater manages them by itself" are the buckets made
since then given their tags after it (manage_many.Many.tonight), and never after a check somebody asked for by hand.

A night the computer slept through is made up for when the service is next up. A check that could not run is tried again
after RETRY's waits, then the next night, which has its own tries.
"""

from __future__ import annotations

import threading
from datetime import datetime, timedelta
from typing import Any, Callable

from . import door as DOOR
from .state import is_ahead, kept_seconds

EVERY_SECONDS = 30.0            # how often the clock is looked at; a look reads one small file and no AWS
RETRY = (60, 300, 1800)         # seconds after each check in a row that could not run
CHECKING = "Checking your buckets…"
NOT_SET_UP = {"title": "S3 is not connected to AWS yet",
              "line": "Finish the setup in the console. The first check of your buckets then runs by itself."}
OFF = {"title": "S3 is off for now", "line": "Nothing is sent to AWS. This computer keeps its key."}
SOON = {"title": "The first check starts in a moment", "line": "Your buckets show here when it is done."}
FIRST = {"title": CHECKING, "line": "This is the first check. They show here when it is done."}


def last_time(check_time: str, now: float) -> float:
    """The latest moment at or before now that check_time came round, by this machine's wall clock."""
    hour, minute = (int(x) for x in check_time.split(":"))
    at = datetime.fromtimestamp(now).replace(hour=hour, minute=minute, second=0, microsecond=0)
    if at.timestamp() > now:
        at -= timedelta(days=1)
    return at.timestamp()


class Nightly:
    """tool: web.BucketsTool with its setup steps. run(settings, aws): one kept check; False when it could not run."""

    def __init__(self, tool: Any, run: Callable[[Any, Any], bool], every_seconds: float = EVERY_SECONDS) -> None:
        self.tool, self.run, self.every_seconds = tool, run, every_seconds
        self._wake = threading.Event()
        self._stopped = False
        self._asked = False
        self._fails = 0             # checks in a row that could not run
        self._tried = 0.0           # when the last of them ended

    # ------------------------------------------------------------ when

    def ready(self) -> bool:
        """Whether there is an AWS sign-in to check with."""
        return self.tool.setup.ready()

    def due(self) -> bool:
        """Whether a check should run now: tonight's is not made yet, one was asked for, or a failed one is up for another
        try."""
        if DOOR.is_off() or not self.ready():       # off for now: made up for after Connect again
            return False
        if self._asked:
            return True
        now = self.tool.clock()
        last = self.tool.state.last_check()
        if last and not last.get("error") and self._fails and _time(last.get("at")) > self._tried:
            self._fails = 0         # someone ran one by hand meanwhile
        if self._fails:
            if self._fails <= len(RETRY):
                return not self._tried <= now < self._tried + RETRY[self._fails - 1]
            if self._tried >= last_time(self.tool._settings.check_time, now):
                return False
            self._fails = 0         # a new night, with its own tries
            return True
        if not last:
            return True
        at = last.get("failed_at") or last.get("at")
        if last.get("error"):       # before the service was started again
            return not _time(at) <= now < _time(at) + RETRY[0]
        return is_ahead(at, now) or _time(at) < last_time(self.tool._settings.check_time, now)

    # ------------------------------------------------------------ the check

    def look(self) -> bool:
        """One look at the clock; the check itself when it is due. Whether one was run."""
        if self.tool.state.checking() or not self.due():
            return False
        by_hand, self._asked = self._asked, False
        try:
            done = self.run(self.tool._settings, self.tool.aws)
        except Exception:  # noqa: BLE001 - the check keeps its own words for the pages; the service goes on
            done = False
        self._tried = self.tool.clock()
        self._fails = 0 if done else self._fails + 1
        if done and not by_hand:
            self.tool.many.tonight()
        return True

    @property
    def asked(self) -> bool:
        """Whether a check was asked for that has not started yet."""
        return self._asked

    def now(self) -> None:
        """Setup is done, or somebody pressed Check again: check at once, also when there is a check already."""
        self._asked, self._fails = True, 0
        self._wake.set()

    def start(self) -> threading.Thread:
        """Start the thread that looks every every_seconds, or sooner when woken, whether a check is due. It ends with the
        service."""
        def loop() -> None:
            while not self._stopped:
                self._wake.clear()
                try:
                    self.look()
                except Exception:  # noqa: BLE001 - a state folder in trouble: the next look tries again
                    pass
                if not self._stopped:
                    self._wake.wait(self.every_seconds)
        thread = threading.Thread(target=loop, daemon=True, name="tw-s3-nightly")
        thread.start()
        return thread

    def stop(self) -> None:
        """End the thread at its next look; a check that is running finishes first."""
        self._stopped = True
        self._wake.set()

    # ------------------------------------------------------------ the pages' words

    def waiting(self) -> dict[str, str]:
        """Why there is no check yet."""
        return OFF if DOOR.is_off() else SOON if self.ready() else NOT_SET_UP


def _time(at: Any) -> float:
    """0 for no time, or a damaged one: longer ago than any other."""
    return kept_seconds(at) or 0.0
