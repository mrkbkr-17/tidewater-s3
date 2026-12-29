"""Connect again after Turn off for now: this computer's kept key asks AWS once who it is. No permission is needed for it.

The one call that goes out while S3 is off, and only because someone pressed Connect again: with a session of its own, past
door.py. The keys it gets are used for that question and kept nowhere.
"""
from __future__ import annotations

from typing import Any

from .. import gone as GONE
from .. import identity as ID
from ..aws import USER_AGENT
from ..retries import passing
from .value import Connection

REFUSED = "AWS did not accept this computer. The stack {stack} may have been deleted or changed."
NOT_REACHED = "AWS could not be reached, so S3 is still off for now. Check this computer’s network, then try again."
CLOCK = "This computer’s clock is wrong, so S3 is still off for now. Set the clock right, then try again."
BUSY = "AWS is busy, so S3 is still off for now. Try again in a minute."
KEY = "This computer could not use its key, so S3 is still off for now. Try again."


class Refused(Exception):
    """AWS said no to this computer: the stack may be gone."""


class NotNow(Exception):
    """AWS was not asked, or gave no answer that counts. It says nothing about the stack."""


class NoKey(Exception):
    """The key on this computer could not be used."""


def _who(keys: dict[str, Any], region: str) -> dict[str, Any]:
    import boto3
    from botocore.config import Config
    session = boto3.Session(aws_access_key_id=keys["AccessKeyId"], aws_secret_access_key=keys["SecretAccessKey"],
                            aws_session_token=keys["SessionToken"], region_name=region)
    # One try: the person has a Try again of their own.
    config = Config(retries={"total_max_attempts": 1}, connect_timeout=5, read_timeout=10, user_agent_extra=USER_AGENT)
    return session.client("sts", config=config).get_caller_identity()


def ask(settings: Any, connection: Connection) -> None:
    """Returns when AWS knows this computer as the connection's role; Refused, NotNow or NoKey (plain words) otherwise."""
    from botocore.exceptions import BotoCoreError, ClientError

    from ..trouble import clock_words
    c = connection
    refused = REFUSED.format(stack=c.stack)
    try:
        keys = ID.credentials(ID.folder_of(settings), c.region, c.trust_anchor_arn, c.profile_arn, c.role_arn)
    except ID.IdentityError as e:
        said = str(e)
        for sign, words in ((GONE.CLOCK_OFF, CLOCK), (GONE.NOT_REACHED, NOT_REACHED), (GONE.BUSY, BUSY)):
            if sign in said:
                raise NotNow(words) from None
        if "refused the sign-in" in said:
            raise Refused(refused) from None
        raise NoKey(KEY) from None
    except OSError:
        raise NoKey(KEY) from None
    try:
        arn = str(_who(keys, c.region).get("Arn", ""))
    except ClientError as e:
        if clock_words(e):
            raise NotNow(CLOCK) from None
        if passing(GONE.error_code(e)) or e.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0) >= 500:
            raise NotNow(BUSY) from None
        raise Refused(refused) from None
    except (BotoCoreError, OSError):
        raise NotNow(NOT_REACHED) from None
    if not arn.startswith(f"arn:aws:sts::{c.account}:assumed-role/{c.role_arn.rsplit('/', 1)[-1]}/"):
        raise Refused(refused)
