"""The connection value: what the stack's Outputs give back, and its parser.

    tidewater-connect:2:<account>:<region>:<trust anchor id>:<profile id>:<stack name>

Version 1 had no stack name; it is still read, as the stack named tidewater, the only name there was then.
Version 3 is the level View's: the same, then :look, or :look-key when the stack still has the key of the level Manage.

It names where the role is. It is not a password: without this computer's own key it signs nobody in.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .. import setup as SETUP
from ..settings import Settings
from . import tpl as T
from .errors import ConnectError
from .level import FULL, LOOK

EMPTY = "Paste the value from AWS first."
ACCESS_KEY = "That looks like an access key, so we cleared it. Tidewater never needs one."
NOT_THE_VALUE = "That isn’t the value from AWS. It starts with tidewater-connect. Copy it again from the Outputs tab."

_UUID = "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_WHERE = rf"([0-9]{{12}}):([a-z]{{2}}(?:-[a-z]+)+-[0-9]):({_UUID}):({_UUID})"
# A stack's name as CloudFormation takes it: a letter, then letters, digits and hyphens, 128 at most.
STACK = re.compile("[A-Za-z][A-Za-z0-9-]{0,127}")
_VALUES = (re.compile(rf"{T.VALUE_START}:2:{_WHERE}:({STACK.pattern})"), re.compile(rf"{T.VALUE_START}:1:{_WHERE}"))
_LOOK_VALUE = re.compile(rf"{T.VALUE_START}:{T.LOOK_VERSION}:{_WHERE}:({STACK.pattern}):({LOOK}|{T.LOOK_KEY})")
# An access key's id, at the start (as the page checks) or anywhere in what was pasted.
_KEY_ID = re.compile(r"(?:^|[^A-Z0-9])(?:AKIA|ASIA)[A-Z0-9]{12,}")


@dataclass(frozen=True)
class Connection:
    """What one connection value says: the account, region and stack, and the IDs this computer signs in with. No secret is in it."""

    account: str
    region: str
    trust_anchor_id: str
    profile_id: str
    stack: str = T.OLD_STACK_NAME   # the stack's own name, as version 2 gives it; none given: one from before
    joint: bool = False     # one stack for all tools (part.py): only the console knows, the value does not say it
    level: str = FULL       # what the stack's role may do (level.py)
    key: bool = True        # whether the stack has the key and its alias: Manage's always, View's only when it came from Manage

    @property
    def value(self) -> str:
        """The text the stack's Outputs show, written again: version 2 for Manage, version 3 for View. parse reads both."""
        full = self.level == FULL
        return ":".join((T.VALUE_START, T.VALUE_VERSION if full else T.LOOK_VERSION, self.account, self.region, self.trust_anchor_id,
                         self.profile_id, self.stack, *(() if full else (T.LOOK_KEY if self.key else LOOK,))))

    @property
    def trust_anchor_arn(self) -> str:
        """The ARN of the trust anchor, which holds this computer's certificate."""
        return f"arn:aws:rolesanywhere:{self.region}:{self.account}:trust-anchor/{self.trust_anchor_id}"

    @property
    def profile_arn(self) -> str:
        """The ARN of the profile that hands out the role."""
        return f"arn:aws:rolesanywhere:{self.region}:{self.account}:profile/{self.profile_id}"

    @property
    def role_arn(self) -> str:
        """The ARN of the role this computer signs in as."""
        return T.role_arn(self.account)

    @property
    def computer_id(self) -> str:
        """This computer's id, as the template takes it: the first eight characters of the profile's id."""
        return self.profile_id.split("-")[0]

    @property
    def computer_name(self) -> str:
        """The name in this computer's certificate, the trust anchor's name and the role's trust."""
        return SETUP.machine_name(Settings(), self.computer_id)

    def to_dict(self) -> dict[str, str]:
        """The connection for an answer; joint and level only when they are not the usual ones."""
        return {"account": self.account, "region": self.region, "trust_anchor_id": self.trust_anchor_id,
                "profile_id": self.profile_id, "stack": self.stack, **({"joint": True} if self.joint else {}),
                **({"level": self.level} if self.level != FULL else {})}


def parse(value: object, joint: bool = False) -> Connection:
    """The connection a pasted or returned value names. Anything else is refused with one plain sentence; the
    sentence never holds what was given, and an access key is said to be one so the page can clear it. joint: the console says
    the stack holds all tools; without it the name tidewater is S3's own old stack."""
    text = value.strip() if isinstance(value, str) else ""
    if not text:
        raise ConnectError(EMPTY)
    if text.startswith(("AKIA", "ASIA")) or _KEY_ID.search(text):
        raise ConnectError(ACCESS_KEY, clear=True)
    if found := _LOOK_VALUE.fullmatch(text):
        *where, last = found.groups()
        return Connection(*where, joint=joint, level=LOOK, key=last == T.LOOK_KEY)
    for shape in _VALUES:       # version 2, then version 1 (no stack name: the old one)
        found = shape.fullmatch(text)
        if found:
            return Connection(*found.groups(), joint=joint)
    raise ConnectError(NOT_THE_VALUE)
