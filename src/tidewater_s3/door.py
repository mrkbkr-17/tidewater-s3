"""The way out to AWS for the running service: open while this computer is connected, shut at once by Disconnect from AWS.

The service keeps the role's keys in memory for up to an hour, in its AWS access and in every client made from it (a page
half read, a nightly check, an apply under way). Taking the sign-in files away does not end those keys. So each session
and client of the service's own sign-in carries the pass that was good when it was made, and asks it right before
anything is sent: shut() ends the pass, and from then on nothing made with it sends anything, tries after a first
failure included. Clients made while the door is shut get the ended pass too. open_again() (the next connection) starts a
new pass; what was made before the disconnect stays shut for good.

That is this process only. What holds after a restart, and on an install that was never connected, is decided from what is
saved: the packaged service, and a command run as its user, sign in only when a sign-in was saved for them (only_with();
setup_steps.has_sign_in). Without one botocore would go on to the role of the cloud machine this runs on, so may_sign_in()
is asked before a session is made, which is before those keys are looked up.

Turn off for now (paused.py) is asked too, before each request and before a session is made, in every process that called
off_when(): a command or a check that was under way when S3 was turned off stops at its next call.

A call that AWS already has is not called back. What someone signs in with for setup (setup_steps.py) is their own and
does not go through here.
"""
from __future__ import annotations

import threading
from typing import Any, Callable

from tidewater_toolkit.serve import HttpError

CODE = "DisconnectedFromAws"
WORDS = "S3 was disconnected from AWS, so it sends nothing more there. To go on, connect it again in setup."
NOT_CONNECTED_CODE = "NotConnectedToAws"
NOT_CONNECTED = "S3 is not connected to AWS on this computer, so it sends nothing there. To go on, connect it in setup."

OFF_CODE = "OffForNow"
OFF = ("S3 is off for now, so nothing is sent to AWS: to use it again, choose Connect again in the console, under Settings, "
       "AWS connection.")


class OffForNow(HttpError):
    """Turned off for now (paused.py). Nothing was sent."""

    def __init__(self) -> None:
        super().__init__(409, OFF)
        self.response = {"Error": {"Code": OFF_CODE, "Message": OFF}}


class Disconnected(HttpError):
    """Nothing was sent. Reads like an AWS error by error_code(), so an apply or a check stops on it in the usual way."""

    def __init__(self) -> None:
        super().__init__(409, WORDS)
        self.response = {"Error": {"Code": CODE, "Message": WORDS}}


class NotConnected(HttpError):
    """No sign-in was saved for the service. Nothing was sent, and no keys were looked for."""

    def __init__(self) -> None:
        super().__init__(409, NOT_CONNECTED)
        self.response = {"Error": {"Code": NOT_CONNECTED_CODE, "Message": NOT_CONNECTED}}


class _Pass:
    def __init__(self) -> None:
        self.ended: type[HttpError] | None = None       # what to say, once it has ended

    def ask(self, **_: Any) -> None:
        """botocore's before-call (nothing is made ready) and before-send (each try) events."""
        check_off()
        if self.ended is not None:
            raise self.ended()


_LOCK = threading.Lock()
_now = _Pass()
_off: Callable[[], bool] | None = None       # None: sample mode, which has no AWS
_saved: Callable[[], bool] | None = None     # None: a person's own command line, Docker, a source install


def off_when(off: Callable[[], bool] | None) -> None:
    """From now on send nothing while off() is true (paused.is_off)."""
    global _off
    _off = off


def is_off() -> bool:
    """Whether S3 is turned off for now. False until the service says how to tell (off_when)."""
    return _off is not None and _off()


def check_off() -> None:
    """OffForNow while S3 is turned off for now."""
    if is_off():
        raise OffForNow()


def off_in(e: BaseException | None) -> bool:
    """Whether OffForNow is what is behind this error."""
    seen: set[int] = set()
    while e is not None and id(e) not in seen:
        if isinstance(e, OffForNow):
            return True
        seen.add(id(e))
        e = e.__cause__ or e.__context__
    return False


def only_with(saved: Callable[[], bool] | None) -> None:
    """From now on sign in only while saved() is true; None: any sign-in AWS's own places give."""
    global _saved
    _saved = saved


def may_sign_in() -> None:
    """OffForNow while S3 is off; NotConnected when this is the packaged service (or its user) and no sign-in was saved for it."""
    check_off()
    if _saved is not None and not _saved():
        raise NotConnected()


def guard(events: Any) -> None:
    """Every client that has these botocore events (a session's, for the clients it makes; or one client's) asks first."""
    mine = _now
    for event in ("before-call", "before-send"):
        events.register_first(event, mine.ask, unique_id=f"tidewater-s3-door-{event}")


def guard_session(session: Any) -> Any:
    """guard() for a boto3 session; a stand-in is left as it is."""
    from botocore.session import Session
    inner = getattr(session, "_session", None)     # boto3 has no public way to its events before a client is made
    if isinstance(inner, Session):
        guard(inner.get_component("event_emitter"))
    return session


def guard_client(client: Any) -> Any:
    """guard() for one boto3 client; a stand-in is left as it is."""
    from botocore.client import BaseClient
    if isinstance(client, BaseClient):
        guard(client.meta.events)
    return client


def check() -> None:
    """OffForNow while S3 is off for now, Disconnected while the door is shut, NotConnected while no sign-in is saved."""
    _now.ask()
    may_sign_in()


def is_shut() -> bool:
    """Whether the door is shut, for either reason: Disconnect from AWS or Turn off for now."""
    return _now.ended is not None


def is_disconnected() -> bool:
    """Shut by Disconnect from AWS, not by Turn off for now."""
    return _now.ended is Disconnected


def shut(why: type[HttpError] = Disconnected) -> None:
    """End the pass. why: what is said to whatever was made with it."""
    with _LOCK:
        _now.ended = why


def open_again() -> None:
    """A new connection: what is made from now on may go out. Nothing changes when the door is open."""
    global _now
    with _LOCK:
        if _now.ended is not None:
            _now = _Pass()
