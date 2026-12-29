"""Tidewater's own way into AWS is gone: the stack or the role was deleted, or the trust in
this computer was taken away.

A computer that Connect AWS (or tw-s3 setup --machine-identity) connected signs in with its own key, through the command
in its AWS config (identity.py). Nobody signs in there, so "the sign-in has run out, aws sso login" is the wrong step.
translate() says what such a failure is. lost() says whether a failed sign-in is one that stays (and is remembered by
aws.AwsAccess for the status line and Needs you), or trouble that passes: no network, a wrong clock, AWS busy.
Nothing here talks to AWS.
"""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import Any

from tidewater_toolkit.apply import error_code
from tidewater_toolkit.aws import RoleSwitchFailed as KitRoleSwitchFailed, causes

from .region_off import region_off
from .retries import passing

GONE = ("Tidewater's connection to AWS is gone: AWS no longer accepts this computer. Its stack or role may have been deleted "
        "in AWS. To connect again, open Settings, AWS connection, then S3 settings. Choose Connect it again.")
MACHINE_GONE = ("AWS no longer accepts this computer's own sign-in. Its role, or the trust in this computer, may have been "
                "removed in AWS. Run tw-s3 setup --machine-identity, which plans what is missing.")
# The codes a plan's result or a kept check holds for the two (trouble.S3_TROUBLE has the words).
CODES = {"ConnectionGone": GONE, "MachineSignInGone": MACHINE_GONE}

# What AWS answers for keys it does not know (any more): also those of a role deleted while they were in use. A region
# that is off answers the same (region_off.py), which is looked at first.
UNKNOWN_KEYS = frozenset({"InvalidClientTokenId", "UnrecognizedClientException", "InvalidAccessKeyId", "InvalidToken"})
RAN_OUT = frozenset({"ExpiredToken", "ExpiredTokenException", "TokenRefreshRequired"})


# Trouble that passes, as identity.credentials says it: the command's own words are all botocore gives of why it failed.
NOT_REACHED = "could not reach IAM Roles Anywhere"
CLOCK_OFF = "this machine's clock is"
BUSY = "IAM Roles Anywhere is busy"


class ConnectionGone(KitRoleSwitchFailed):
    """Read as a failed role switch by all that stops on one, with the words and the step of this kind of install."""

    def __init__(self, code: str, cause: BaseException) -> None:
        Exception.__init__(self, CODES[code])
        self.role_name, self.cause_code = "", error_code(cause)
        answer = getattr(cause, "response", None)
        meta = answer.get("ResponseMetadata") if isinstance(answer, dict) else None
        self.response = {"Error": {"Code": code, "Message": CODES[code]},
                         **({"ResponseMetadata": meta} if isinstance(meta, dict) else {})}


def own_command(session: Any) -> Path | None:
    """The identity folder of the command this session signs in with, when it is this tool's own; else None."""
    inner = getattr(session, "_session", None)      # boto3 has no public way to its profile's settings
    read = getattr(inner, "get_scoped_config", None)
    try:
        args = shlex.split(str((read() if callable(read) else {}).get("credential_process") or ""))
        return Path(args[args.index("--folder") + 1]) if "tidewater_s3.identity" in args else None
    except Exception:  # noqa: BLE001 - no such profile, or a line that cannot be read: not this tool's own
        return None


def _code(folder: Path) -> str:
    """Which of the two: made by Connect AWS (its stack's marks are there), or by tw-s3 setup."""
    from .connect.leave import _saved
    try:
        return "ConnectionGone" if _saved(folder)[0] is not None else "MachineSignInGone"
    except Exception:  # noqa: BLE001 - files that cannot be read
        return "MachineSignInGone"


def translate(e: BaseException, folder: Path | None) -> BaseException:
    """e, or what it is on a computer that signs in with its own key (folder: own_command): the connection gone, or
    trouble that passes, said as that."""
    if folder is None or isinstance(e, ConnectionGone):
        return e
    from botocore.exceptions import ClientError, CredentialRetrievalError, EndpointConnectionError

    from .trouble import clock_words
    for cur in causes(e):
        if isinstance(cur, CredentialRetrievalError):
            said = str(cur.kwargs.get("error_msg") or "")
            if NOT_REACHED in said:
                return EndpointConnectionError(endpoint_url="IAM Roles Anywhere")
            if CLOCK_OFF in said:
                return ClientError({"Error": {"Code": "RequestTimeTooSkewed"}}, "CreateSession")
            if BUSY in said:
                return ClientError({"Error": {"Code": "ServiceUnavailable"}}, "CreateSession")
            return ConnectionGone(_code(folder), cur)
        if error_code(cur) in UNKNOWN_KEYS | RAN_OUT and not region_off(cur) and not clock_words(cur):
            return ConnectionGone(_code(folder), cur)
    return e


def lost(e: BaseException) -> bool:
    """Whether a sign-in that failed with e stays failed until someone does something."""
    from . import door as DOOR
    from .trouble import clock_words
    if DOOR.off_in(e) or region_off(e) or clock_words(e):
        return False
    return not any(passing(name) for cur in causes(e)
                   for name in (error_code(cur), *(k.__name__ for k in type(cur).__mro__)))
