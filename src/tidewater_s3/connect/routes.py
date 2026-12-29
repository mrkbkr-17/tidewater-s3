"""The twelve calls as the service answers them, under /v1/setup/connect/ (the ones behind the setup pages, the
four behind the console's cards in Settings, AWS connection and on S3's own settings page, and the monthly budget).

The console never imports this package: the tool runs as its own service and holds this computer's key, so the
console asks here, with the owner's request and the same checks as the other setup routes (web.S3Service._setup_step).

    certificate   {}                                           -> {certificate}
    template      {new_account?}                               -> {template}; new_account true is refused (NOT_READY)
    link          {region, address, certificate, return_key}   -> {link, upload, parameters}; link is always ""
    file          {region, address, return_key, account?,      -> {name: "tidewater-s3-setup.yaml", text, level}
                   level?}
    parse         {value}                                      -> {account, region, stack}
    test          {value}                                      -> {checks: [{ok, title, sentence, exact}]} (three)
    save          {value}                                      -> {saved: true}
    where         {}                                           -> {state, connected: true, account, region, stack, role, link, stays,
                                                                      deletes_read?}
                                                                  or {state, connected: false, stack, another_way}
    disconnect    {}                                           -> {was, connected: false, stays, read_deleted?}
    pause         {}                                           -> {state: "paused"}
    resume        {}                                           -> {state: "on"}
    budget        {fresh?}                                     -> {budget: null} or
                                                                  {budget: {amount, spent, points, emails, read_at}}

state is "on", "paused" (Turn off for now: the key is kept, nothing uses AWS; paused.py), "left" (disconnected, and its stack
was in AWS then) or "off" (not connected). pause marks S3 off, then drops the AWS access held, before it answers; when the mark
cannot be saved nothing changes (500). resume asks AWS once who this computer is (connect/again.py): refused is a 409 with
reason "gone", no answer from AWS a 503, and S3 stays off for now in both. disconnect works from "paused" too, without AWS.

level is what Tidewater may do, look (View) or full (Manage), and the file is that level's; left out, it is Manage's. The answer
says which one it is, so a console never hands out a file for more than was chosen.

account is the AWS account's number as text, twelve digits, when the console knows it: the file then has a rule that
refuses any other account (not tried on real AWS). Left out or null, the file has no such rule.

budget is the optional monthly budget (budget.py): null when there is none in AWS; a refusal, never null, when it can't be
read. amount and spent are dollars (spent null: AWS has not worked it out yet), points percentages. An answer is kept for
five minutes; fresh: true asks AWS now, for the check after the link back and for Check again, at most once in ten seconds
(sooner, the last answer is given again: read_at says from when).

parse, test and save take joint: true too, when the console made one stack for all tools (part.py). where, and disconnect's
was, then have joint: true: S3 leaves that stack by an update without its part, as deleting it disconnects every tool.

where's stack is the connection's own; in "left" the one left last, in "off" the name a new one gets.

another_way is "" or one sentence: this computer signs in to AWS, but not through the stack. was is {account, region,
stack, link}, or null when nothing was connected. link is AWS's page with the stack, for its owner to delete it. stays is
{text, items: [{title, text}]} (stays.py). deletes_read is true: disconnect also deletes what S3 read from AWS and keeps on
this computer (kept_reads.py). read_deleted says whether it did: false when some of it is still here, and the same call again
deletes the rest; left out when nothing was ever connected. disconnect ends the running service's AWS access at once, before any file is
taken away (door.py): what is under way stops at its next call to AWS, and every plan and apply after it is refused.

All POST. A refusal is a 4xx or 5xx with {error: one plain sentence, clear?: true, reason?}; clear: the page empties its box
(the value looked like an access key); reason: "gone" from resume, and from budget why it can't be read: no_answer, refused or
other_kind. The value given is never logged and never in an answer. test, resume and budget are the only calls that reach
AWS, and they change nothing there. disconnect and pause change this computer only.
"""
from __future__ import annotations

import threading
import time
from typing import Any

from tidewater_toolkit.serve import HttpError, NotFound

from .. import account_guard as GUARD
from .. import budget as BUDGET
from .. import door as DOOR
from .. import identity as ID
from .. import kept_reads as READS
from .. import offered as OFFERED
from .. import paused as PAUSED
from ..settings import SettingsError
from . import again as AGAIN
from . import checks as CHECKS
from . import leave as LEAVE
from . import level as L
from . import quick as QUICK
from . import saved as SAVED
from . import stays as STAYS
from . import tpl as T
from . import value as VALUE
from .errors import ConnectError

STEP_ID = "aws-connect"
PREFIX = "/v1/setup/connect"
LEAVING = ("where", "disconnect", "pause", "resume")            # Settings, AWS connection
NAMES = ("certificate", "template", "link", "file", "parse", "test", "save", *LEAVING, "budget")
PATHS = tuple(f"{PREFIX}/{name}" for name in NAMES)
# The manifest's setup step: the console's own pages (kind).
STEP = {"id": STEP_ID, "title": "Connect AWS", "kind": STEP_ID,
        "description": "See what Tidewater will do in your AWS account. Nothing is made until you say so on AWS’s "
                       "own page.",
        "endpoint": PREFIX}

# The console gives a tool five seconds for an answer, so a sign-in refused is tried again for a moment only (a
# trust made just now takes a few seconds); the page's own "try again" covers the rest.
WAIT_SECONDS = 2.0
PAUSE_SECONDS = 1.0

NOT_TEXT = "That isn’t something Tidewater can read. Start this step again."
NOT_YES_NO = "Say whether it is for a new account with true or false."
NOT_JOINT = "Say whether the stack is the one for all your tools with true or false."
NOT_LEVEL = "Choose what Tidewater may do again: View or Manage."
NOT_FRESH = "Say whether to ask AWS again with true or false."
# There is no template for a new account here. The console asks once whether there is ({new_account: true}), and an older one
# may send a new account's name and email (new): both are refused, never answered with the file for an account you have.
NOT_READY = "Making a new account from here is not ready yet. Pick an account you already have."
NOT_MADE = "This computer’s certificate could not be made. Try again."
NOT_SAVED = "The connection could not be saved on this computer. Try again."
# The console shows it under "S3 is still connected to AWS."
NOT_GONE = ("This computer could not delete all of S3’s sign-in. S3 has stopped using AWS for now, but part of the sign-in is "
            "still here.")
NOT_OFF = "S3 could not be turned off, so nothing has changed. Try again."
NOT_ON = "S3 could not be connected again, so it is still off for now. Try again."
NOTHING_ON = "S3 is not connected to AWS on this computer. Connect it in setup."

_MAKES = ("certificate", "file")            # the calls that make this computer's certificate when there is none
# A stand-in with a certificate's shape, to check the other answers with before the real one is made.
_A_CERTIFICATE = "-----BEGIN CERTIFICATE----- AAAA -----END CERTIFICATE-----"
_ONE = threading.Lock()         # this computer's certificate is made, fitted and written by one request at a time


class Refusal(HttpError):
    """A refusal as the contract has it: {error: the sentence, clear?: true, reason?} (and the kit's own status and message).
    reason: "gone" (resume), or why the budget can't be read (budget.CantRead)."""

    def __init__(self, words: str, clear: bool = False, status: int = 422, reason: str = "") -> None:
        super().__init__(status, words)
        self.clear, self.reason = clear, reason

    def doc(self) -> dict[str, Any]:
        """The answer's body, with clear and reason only when they are set."""
        return {**super().doc(), "error": self.message, **({"clear": True} if self.clear else {}),
                **({"reason": self.reason} if self.reason else {})}


def step() -> dict[str, Any]:
    """A fresh copy of what the setup page says about this step, so that a caller may change it."""
    return dict(STEP)


def _text(body: dict[str, Any], key: str) -> str:
    given = body.get(key, "")
    if not isinstance(given, str):
        raise Refusal(NOT_TEXT, status=400)
    return given


def _certificate(settings: Any, body: dict[str, Any]) -> dict[str, Any]:
    with _ONE:
        return {"certificate": CHECKS.certificate(settings)}


def _template(settings: Any, body: dict[str, Any]) -> dict[str, Any]:
    new = body.get("new_account", False)
    if not isinstance(new, bool):
        raise Refusal(NOT_YES_NO, status=400)
    if new:
        raise Refusal(NOT_READY)
    return {"template": T.template()}


def _no_new_account(body: dict[str, Any]) -> None:
    if body.get("new") is not None:
        raise Refusal(NOT_READY)


def _link(settings: Any, body: dict[str, Any]) -> dict[str, Any]:
    _no_new_account(body)
    given = (_text(body, "region"), _text(body, "address"), _text(body, "certificate"))
    key = _text(body, "return_key")
    values = QUICK.parameters(*given, key=key)
    # The console asks for a filled-in link too, and offers the upload way alone when there is none: S3 has none.
    return {"link": "", "upload": QUICK.upload_address(values["BucketRegion"]), "parameters": values}


def _file(settings: Any, body: dict[str, Any]) -> dict[str, Any]:
    _no_new_account(body)
    region, address, key = _text(body, "region"), _text(body, "address"), _text(body, "return_key")
    QUICK.parameters(region, address, _A_CERTIFICATE, key=key)   # refuse a bad answer before a certificate is made
    account = QUICK.account_number(body.get("account"))
    level = L.of(body.get("level", L.FULL))
    if level is None:
        raise Refusal(NOT_LEVEL, status=400)
    with _ONE:
        certificate = CHECKS.certificate(settings)              # this computer's own: none is taken from the request
    return {"name": T.FILE_NAME, "level": level,
            "text": QUICK.setup_file(region, address, certificate, key=key, account=account, level=level)}


def given(body: dict[str, Any]) -> Any:
    """The connection sent. joint: true when the console made one stack for all tools; left out, the stack is S3's own."""
    joint = body.get("joint", False)
    if not isinstance(joint, bool):
        raise Refusal(NOT_JOINT, status=400)
    return VALUE.parse(body.get("value"), joint)


def _parse(settings: Any, body: dict[str, Any]) -> dict[str, Any]:
    connection = given(body)
    return {"account": connection.account, "region": connection.region, "stack": connection.stack}


def _test(settings: Any, body: dict[str, Any], wait: float | None = None) -> dict[str, Any]:
    connection = given(body)
    with _ONE:
        checks = CHECKS.test(connection, settings, wait=WAIT_SECONDS if wait is None else wait, sleep=lambda _: time.sleep(PAUSE_SECONDS))
    return {"checks": [{"ok": c.ok, "title": c.title, "sentence": c.sentence, "exact": c.exact} for c in checks]}


def _save(settings: Any, body: dict[str, Any], steps: Any) -> dict[str, Any]:
    connection = given(body)
    with _ONE:
        SAVED.save(connection, settings, path=getattr(steps, "path", None), aws_config=getattr(steps, "aws_config", None))
        pick_up = getattr(steps, "_pick_up", None)
        if callable(pick_up):       # the running service goes on with the settings and the sign-in just written
            pick_up()
        PAUSED.clear(settings)      # a new connection made while S3 was off for now: on
        if callable(pick_up):
            steps.on_done()
    return {"saved": True}


def _place(connection: Any) -> dict[str, Any]:
    return {"account": connection.account, "region": connection.region, "stack": connection.stack,
            "link": LEAVE.stack_link(connection.region, connection.stack), **({"joint": True} if connection.joint else {})}


def _look(settings: Any, body: dict[str, Any]) -> dict[str, Any]:
    found = LEAVE.connected(settings)
    if found is None:
        left = SAVED.left(settings)     # the stack left last is the one to delete; with none, the name a new one gets
        return {"state": "left" if left else "off", "connected": False, "stack": left[-1]["stack"] if left else T.STACK_NAME,
                **({"joint": True} if left and left[-1].get("joint") else {}),
                "another_way": LEAVE.ANOTHER_WAY_STATE if LEAVE.another_way(settings) else ""}
    return {"state": "paused" if PAUSED.is_off(settings) else "on", "connected": True, **_place(found), "role": found.role_arn.rsplit("/", 1)[-1],
            "stays": STAYS.stays(settings, OFFERED.scans(settings)), **({"deletes_read": True} if READS.ON else {})}


def stack_of(settings: Any) -> str:
    """The name of the stack this computer is connected with; "" when there is none."""
    found = LEAVE.connected(settings)
    return found.stack if found is not None else ""


def _disconnect(settings: Any, body: dict[str, Any], steps: Any) -> dict[str, Any]:
    with _ONE:
        found = LEAVE.connected(settings)
        # Asked now: once the sign-in is gone, nothing tells this install from one that offers everything. Not connected
        # (a second press): only the buckets named in the settings can have it.
        scans = OFFERED.scans(settings) if found is not None else bool(settings.scan_buckets)
        if found is not None:
            # First, so that nothing goes out while the files go, nor when one of them cannot be taken away.
            DOOR.shut()
        try:            # not connected: nothing to take away; signs in another way: a refusal, and nothing is touched
            out = LEAVE.disconnect(settings, path=getattr(steps, "path", None), aws_config=getattr(steps, "aws_config", None))
        finally:
            if found is not None:
                steps.let_go()
    return {"was": _place(found) if found is not None else None, "connected": False, "stays": STAYS.stays(settings, scans),
            **({} if out["read_deleted"] is None else {"read_deleted": out["read_deleted"]})}


def _kept(settings: Any) -> Any:
    """The connection to turn off or on again; a refusal without one."""
    found = LEAVE.connected(settings)
    if found is None:
        raise ConnectError(LEAVE.ANOTHER_WAY if LEAVE.another_way(settings) else NOTHING_ON)
    return found


def _pause(settings: Any, body: dict[str, Any], steps: Any) -> dict[str, Any]:
    with _ONE:
        _kept(settings)
        if PAUSED.is_off(settings):
            return {"state": "paused"}
        PAUSED.mark(settings)               # first: when it cannot be saved, nothing has changed
        DOOR.shut(DOOR.OffForNow)           # what was made before stays shut, also once S3 is on again
        steps.drop_access()
    return {"state": "paused"}


def _resume(settings: Any, body: dict[str, Any], steps: Any) -> dict[str, Any]:
    with _ONE:
        found = _kept(settings)
        if not PAUSED.is_off(settings):
            return {"state": "on"}
        try:
            AGAIN.ask(settings, found)
        except AGAIN.Refused as e:
            raise Refusal(str(e), status=409, reason="gone") from None
        except AGAIN.NotNow as e:
            raise Refusal(str(e), status=503) from None
        except AGAIN.NoKey as e:
            raise Refusal(str(e), status=500) from None
        try:
            steps._pick_up()                # the mark still keeps everything in
            PAUSED.clear(settings)
        except (OSError, SettingsError):
            DOOR.shut(DOOR.OffForNow)
            steps.drop_access()
            raise Refusal(NOT_ON, status=500) from None
    return {"state": "on"}


def _budget(steps: Any, body: dict[str, Any]) -> dict[str, Any]:
    fresh = body.get("fresh", False)
    if not isinstance(fresh, bool):
        raise Refusal(NOT_FRESH, status=400)
    try:
        DOOR.check()
    except HttpError as e:          # not connected: said as that, and nothing is sent
        raise Refusal(e.message, status=e.status) from None
    # The kept answers before the access: a new connection puts its access in place first and then starts with nothing kept
    # (setup_steps._pick_up), so what the old access reads can only land with the old answers.
    kept = steps.budget
    aws, settings = steps.tool.aws, steps.s         # as they are now: the reading goes on in a thread of its own
    try:
        return {"budget": kept.ask(
            lambda: BUDGET.read(aws.client("budgets", BUDGET.REGION), GUARD.signed_in(aws, settings)), fresh)}
    except BUDGET.CantRead as e:
        raise Refusal(str(e), reason=e.reason) from None


_WITH_STEPS = {"save": _save, "disconnect": _disconnect, "pause": _pause, "resume": _resume}
_NOT_WRITTEN = {**dict.fromkeys(_MAKES, NOT_MADE), "where": NOT_GONE, "disconnect": NOT_GONE, "pause": NOT_OFF, "resume": NOT_ON}


def answer(steps: Any, method: str, name: str, body: dict[str, Any]) -> dict[str, Any]:
    """One call. steps: the service's setup (setup_steps.SetupSteps): its settings in effect, the settings file and
    the service's AWS config."""
    if name not in NAMES:
        raise NotFound()
    if method != "POST":
        raise HttpError(405, "use POST")
    if name == "budget":
        return _budget(steps, body)
    settings = steps.s
    try:
        if name in _WITH_STEPS:
            return _WITH_STEPS[name](settings, body, steps)
        return {"certificate": _certificate, "template": _template, "link": _link, "file": _file, "parse": _parse,
                "test": _test, "where": _look}[name](settings, body)
    except ConnectError as e:       # one plain sentence; it never holds what was given
        raise Refusal(str(e), clear=e.clear, status=409 if name in LEAVING else 422) from None
    except (ID.IdentityError, OSError):         # this computer's own files could not be written
        raise Refusal(_NOT_WRITTEN.get(name, NOT_SAVED), status=500) from None
