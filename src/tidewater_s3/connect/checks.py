"""The three connection tests, and this computer's own certificate.

test() is the only call of this folder that reaches AWS, and it changes nothing there: it signs in with the
computer's key, lists the buckets, and tries to open one file, expecting to be refused.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from typing import Any, Callable

from .. import identity as ID
from .. import setup as SETUP
from ..redact import aws_said
from ..settings import Settings, load_settings
from . import tpl as T
from .errors import ConnectError
from .value import Connection

SIGN_IN, BUCKETS, FILES = "sign-in", "buckets", "files"

# The words of the "AWS is connected" page.
SIGNED = ("This computer signed in by itself", "Without your password, and without you.")
SEES = "It can see your buckets"
NONE_YET = "There are none yet."
REFUSED = ("It was refused when it tried to open a file", "That’s the proof that your files stay yours.")
# When a test says no.
NOT_SIGNED = ("This computer couldn’t sign in", "AWS answered, but it didn’t accept this computer.")
NOT_REACHED = ("This computer couldn’t sign in", "AWS could not be reached. Check this computer’s network and clock.")
NOT_SEEN = ("It couldn’t see your buckets", "AWS refused the list. The role may have been changed since it was made.")
OPENED = ("It could open a file", "The role in AWS allows more than the one Tidewater made. Delete the stack named "
                                  "tidewater-s3 in AWS and connect again.")


# The same in one stack for all tools: deleting that one would disconnect every tool.
OPENED_JOINT = "The role in AWS allows more than the one Tidewater made. Take S3 out of the stack named {stack} and connect it again."


def opened_words(stack: str, joint: bool = False) -> tuple[str, str]:
    """OPENED, naming the stack the connection value gives."""
    if joint:
        return OPENED[0], OPENED_JOINT.replace("{stack}", stack)
    return OPENED[0], OPENED[1].replace(f"named {T.STACK_NAME} ", f"named {stack} ")


NO_FILE = ("It couldn’t try to open a file", "There was no file to try, so this stays unproven for now.")
# An account with no bucket: neither yes nor no (ok is None). Never said as a pass.
NOT_YET = ("It couldn’t try to open a file yet", "There is no bucket to try it on. This stays unproven until there "
                                                 "is one.")
NOT_TRIED = "Not tried, because this computer couldn’t sign in."
NOT_LOOKED = ("It didn’t look for your buckets", NOT_TRIED)
NOT_OPENED = ("It didn’t try to open a file", NOT_TRIED)

ANOTHER_WAY = "This computer already signs in to AWS another way. Disconnect it in Settings first."
NO_CERTIFICATE = "This computer has no certificate yet. Start again from the page before AWS."

TRY_KEY = "tidewater-connect-test"      # a file name nobody has: the role is refused before S3 looks for it
RETRY_SECONDS = 5.0
DENIED = frozenset({"AccessDenied", "AccessDeniedException", "403", "AllAccessDisabled"})


@dataclass(frozen=True)
class Check:
    """One test: yes or no, with one sentence. ok is None when the test could not be tried yet (the third, in an
    account with no bucket): never a yes. exact: AWS's own answer when it said no (for "Show AWS's exact answer");
    account numbers and ARNs are masked in it."""
    key: str
    ok: bool | None
    title: str
    sentence: str
    exact: str = ""

    def to_dict(self) -> dict[str, Any]:
        """The check as the pages get it; exact, AWS's own words, only when there are any."""
        return {"key": self.key, "ok": self.ok, "title": self.title, "sentence": self.sentence,
                **({"exact": self.exact} if self.exact else {})}


def settings_in_use(settings: Any) -> Any:
    """The settings given, else those of this computer."""
    return load_settings() if settings is None else settings


def certificate(settings: Any = None) -> str:
    """This computer's CA certificate (PEM, public). Made on the first call, with its key, in the tool's own
    identity folder; the key never leaves that folder."""
    s = settings_in_use(settings)
    folder = ID.folder_of(s)
    if not ID.status(folder)["exists"]:
        own = ID.machine_id(folder) or ID.new_id()
        ID.make(folder, SETUP.machine_name(Settings(), own), own_id=own)
    return ID.ca_pem(folder)


def _own(settings: Any) -> Connection | None:
    """The connection Connect AWS saved here before, if there is one."""
    from .leave import connected        # leave.py imports this module
    return connected(settings)


def fit(settings: Any, connection: Connection) -> None:
    """This computer's own certificate carries the name the stack gave it (made again here when it does not; the CA
    the stack holds is never made again). Refused when the computer already signs in through another trust anchor:
    that sign-in is not to break. Connect's own in the same account is replaced ("Connect it again"): the new stack
    could only be made once the old one was gone, as both have a role of the same name."""
    folder = ID.folder_of(settings)
    now = ID.config_arns(folder)
    if now is not None and now["trust_anchor_arn"] != connection.trust_anchor_arn:
        old = _own(settings)
        if old is None or old.account != connection.account or old.computer_id == connection.computer_id:
            raise ConnectError(ANOTHER_WAY)
    if not ID.status(folder)["exists"]:
        raise ConnectError(NO_CERTIFICATE)
    ID.make(folder, connection.computer_name, own_id=connection.computer_id)


def _plain(text: Any, limit: int = 300) -> str:
    """AWS's words on one line, with no ARN, account number, key or token: the console shows them."""
    return " ".join(aws_said(str(text or "")).split())[:limit]


def _exact_of_answer(code: Any, raw: Any) -> str:
    """Roles Anywhere's answer as "Kind: message"."""
    try:
        doc = json.loads(raw)
    except (ValueError, TypeError):
        doc = {}
    doc = doc if isinstance(doc, dict) else {}
    kind = str(doc.get("__type") or doc.get("code") or "").rsplit("#", 1)[-1]
    kind = kind or {403: "AccessDeniedException", 404: "ResourceNotFoundException",
                    400: "ValidationException"}.get(code if isinstance(code, int) else 0,
                                                          "An answer Tidewater did not expect")
    words = _plain(doc.get("message") or doc.get("Message"))
    return f"{_plain(kind, 80)}: {words}" if words else _plain(kind, 80)


def _exact_of_error(e: BaseException) -> str:
    answer = getattr(e, "response", None)
    words = (answer or {}).get("Error", {}).get("Message") if isinstance(answer, dict) else ""
    code = SETUP.error_code(e)
    return f"{_plain(code, 80)}: {_plain(words)}" if words else _plain(code or type(e).__name__, 80)


def _s3(keys: dict[str, Any], region: str) -> Any:
    """S3 as the role, for the two calls of the test and no other."""
    import boto3
    from botocore.config import Config
    from tidewater_toolkit.aws import GuardedClient
    session = boto3.Session(aws_access_key_id=keys["AccessKeyId"], aws_secret_access_key=keys["SecretAccessKey"],
                            aws_session_token=keys["SessionToken"], region_name=region)
    raw = session.client("s3", config=Config(retries={"max_attempts": 2}, connect_timeout=10, read_timeout=20))
    return GuardedClient(raw, "s3", frozenset({"list_buckets", "get_object"}))


def _sign_in(settings: Any, c: Connection, post: Any, wait: float, sleep: Callable[[float], None],
             now: Any) -> tuple[dict[str, Any] | None, Check]:
    folder = ID.folder_of(settings)
    seen: dict[str, Any] = {}

    def watched(url: str, headers: dict[str, str], body: bytes) -> tuple[Any, ...]:
        answer = (post or ID._post)(url, headers, body)
        seen["code"], seen["raw"] = answer[0], answer[1]
        return answer

    until = time.monotonic() + max(0.0, wait)
    while True:
        seen.clear()
        try:
            keys = ID.credentials(folder, c.region, c.trust_anchor_arn, c.profile_arn, c.role_arn, post=watched, now=now)
            return keys, Check(SIGN_IN, True, *SIGNED)
        except ID.IdentityError as e:
            words = str(e)
        if time.monotonic() >= until:       # a trust made a moment ago takes a few seconds to work
            break
        sleep(RETRY_SECONDS)
    if "code" not in seen:
        return None, Check(SIGN_IN, False, *NOT_REACHED, exact=_plain(words))
    if seen["code"] in (200, 201):
        return None, Check(SIGN_IN, False, *NOT_SIGNED, exact=_plain(words))
    return None, Check(SIGN_IN, False, *NOT_SIGNED, exact=_exact_of_answer(seen["code"], seen["raw"]))


# Uploading a template on AWS's own pages makes a bucket for it, cf-templates-<random>-<region> (AWS CloudFormation's
# doing, not Tidewater's). An account that was empty then shows "one" bucket the person never made, so it is named.
CF_TEMPLATES = "cf-templates-"


def _count(names: list[str]) -> str:
    n = len(names)
    if n and all(name.startswith(CF_TEMPLATES) for name in names):
        return (f"There is one, named {CF_TEMPLATES}…. AWS made it to hold the setup file you uploaded. You can leave it."
                if n == 1 else f"There are {n}, all named {CF_TEMPLATES}…. AWS made them to hold setup files uploaded "
                "to it. You can leave them.")
    return NONE_YET if n == 0 else "There is one." if n == 1 else f"There are {n}."


def test(connection: Connection, settings: Any = None, *, post: Any = None, s3: Any = None,
         probe: tuple[str, str] | None = None, wait: float = 30.0, sleep: Callable[[float], None] = time.sleep,
         now: Any = None) -> list[Check]:
    """The three tests, in order: sign-in, buckets, files. Each is yes or no with one sentence; the third is
    neither (ok None) in an account with no bucket, where it could not be tried yet.

    post, s3, sleep, now: stand-ins for tests (s3(keys, region) gives the client). probe: (bucket, key) of a file
    anyone on the internet may read; the role must still be refused it. Without one, the file tried is in the
    account's first bucket; an account with no bucket has no file to try.
    Changes nothing in AWS. On this computer it may make the computer's own certificate again, under the name the
    stack gave it (fit); one that is connected already gets the name of that connection back, until save()."""
    settings = settings_in_use(settings)
    old = _own(settings)
    try:
        fit(settings, connection)
        return _three(connection, settings, post=post, s3=s3, probe=probe, wait=wait, sleep=sleep, now=now)
    finally:
        if old is not None and old.computer_id != connection.computer_id:
            ID.make(ID.folder_of(settings), old.computer_name, own_id=old.computer_id)


def _three(connection: Connection, settings: Any, *, post: Any, s3: Any, probe: tuple[str, str] | None, wait: float,
           sleep: Callable[[float], None], now: Any) -> list[Check]:
    keys, signed = _sign_in(settings, connection, post, wait, sleep, now)
    if keys is None:
        return [signed, Check(BUCKETS, False, *NOT_LOOKED), Check(FILES, False, *NOT_OPENED)]
    client = (s3 or _s3)(keys, connection.region)
    del keys                                # the role's keys are used here and kept nowhere
    try:
        names = [b.get("Name") for b in client.list_buckets().get("Buckets", []) if isinstance(b, dict)]
        names = [n for n in names if isinstance(n, str) and n]
        seen = Check(BUCKETS, True, SEES, _count(names))
    except Exception as e:  # noqa: BLE001 - botocore's errors: whatever AWS answered is the test's "no"
        names = []
        seen = Check(BUCKETS, False, *NOT_SEEN, exact=_exact_of_error(e))
    target = probe or ((names[0], TRY_KEY) if names else None)
    if target is None:      # buckets seen and none there: could not be tried yet; a list refused: a plain no
        return [signed, seen, Check(FILES, None, *NOT_YET) if seen.ok else Check(FILES, False, *NO_FILE)]
    try:
        answer = client.get_object(Bucket=target[0], Key=target[1], Range="bytes=0-0")
        body = answer.get("Body") if isinstance(answer, dict) else None
        if hasattr(body, "close"):
            body.close()                    # never read
        opened = Check(FILES, False, *opened_words(connection.stack, connection.joint))
    except Exception as e:  # noqa: BLE001 - being refused is the answer this test hopes for
        if SETUP.error_code(e) in DENIED:
            opened = Check(FILES, True, *REFUSED)
        else:
            opened = Check(FILES, False, *NO_FILE, exact=_exact_of_error(e))
    return [signed, seen, opened]
