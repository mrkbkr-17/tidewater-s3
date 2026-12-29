"""Why a bucket is or is not public, for the bucket page: the answer, then one plain line each for the account's own
Block Public Access, the bucket's, its policy and its ACL.

Four things decide it together. The policy and the ACL can let anyone in; the two blocks can stop them, and S3 takes
the stricter of the two, switch by switch. Of a block's four switches only two stop what is there already:
RestrictPublicBuckets a policy written for anyone, IgnorePublicAcls an ACL with a grant for everyone (the bucket's and
every file's). The other two refuse new ones.

Read only. One call more than the page made before: the account's block (S3 Control). What could not be read is said and
never taken as blocked. Access points have policies of their own and are judged on their own page (point_words.py).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from tidewater_toolkit.apply import error_code

from . import acl as ACL
from . import trouble as TR
from . import unread as UNREAD
from .grants import policy_statements
from .openness import open_to_anyone
from .reach import STOPPED_BY, SWITCHES, statement_access, statement_where, switches_off

ANSWER, ACCOUNT, BUCKET, POLICY, GRANTS = ("Public", "Public: account block", "Public: bucket block",
                                           "Public: bucket policy", "Public: bucket ACL")
NOT_SET = "NoSuchPublicAccessBlockConfiguration"
ACCOUNT_DETAILS = "Block Public Access of the whole AWS account: it covers every bucket in it"
BUCKET_DETAILS = "Block Public Access of this bucket; S3 takes the stricter of this and the account's"
POINTS = "Access points have policies of their own: see the Access points page."
Line = tuple[str, str, "str | None"]     # label, value, details


@dataclass(frozen=True)
class AccountBlock:
    """The account's own block. off: its switches that are not on; None when it could not be read, and why is in error."""

    off: tuple[str, ...] | None
    error: str = ""


def account_block(control: Any, account: str) -> AccountBlock:
    """Reads it; never raises, so the rest of the page still shows. An account where nobody set one has all four off."""
    try:
        answer = control.get_public_access_block(AccountId=account)
    except Exception as e:
        code = error_code(e) or type(e).__name__
        if code == NOT_SET:
            return AccountBlock(tuple(switches_off(None)))
        setup = (" The tool's role may predate this: tw-s3 setup adds the permission s3:GetAccountPublicAccessBlock."
                 if code == "AccessDenied" else "")
        # In the line's details, so the AWS answer's request ID and time can end it (for a support case).
        return AccountBlock(None, TR.with_case(TR.why(e) + setup, e) or "")
    return AccountBlock(tuple(switches_off(answer.get("PublicAccessBlockConfiguration") if isinstance(answer, dict)
                                           else None)))


def account_off(aws: Any, region: str, account: str) -> tuple[str, ...] | None:
    """The account's switches that are off, for tw-s3 who, the Access card and access points; None when it could not be
    read (never taken as blocked). aws: has client(service, region)."""
    try:
        return account_block(aws.client("s3control", region), account).off
    except Exception:
        # No S3 Control client to ask: not read, and the words then say that the account's block may still stop it.
        return None


def _block_line(off: Any) -> str:
    if not off:
        return "On: stops public policies and public ACLs"
    if len(off) == len(SWITCHES):
        return "Off: stops nothing"
    return "Partly on: does not stop " + ", ".join(words for switch, words in SWITCHES if switch in off)


def _stopped(source: str, bucket_off: Any, account: AccountBlock) -> str | None:
    """Which block stops what is written for anyone in the policy or ACL, in words; "" for neither, None when the
    bucket's does not and the account's could not be read."""
    switch = STOPPED_BY[source]
    by = (["the account's block"] if account.off is not None and switch not in account.off else []) + (
        ["the bucket's block"] if switch not in bucket_off else [])
    if not by and account.off is None:
        return None
    return " and ".join(by)


def _written(what: str, stopped: str | None) -> str:
    """A line for something written for anyone, and whether a block stops it."""
    if stopped is None:
        return f"{what}, unless the account's block stops it, which could not be read"
    return f"{what}, but {stopped} {'stop' if ' and ' in stopped else 'stops'} it" if stopped else f"{what}, and nothing stops it"


def explain(found: dict[str, Any], acl: dict[str, Any], account: AccountBlock, bucket: str,
            finding: bool = False) -> list[Line]:
    """The answer and the four lines. found: verify.describe; acl: acl.read_acl; finding: whether IAM Access Analyzer
    says that anyone can reach the bucket."""
    off = switches_off(found.get("public_access_block"))
    ways: dict[str, str | None] = {}       # what is written for anyone -> what stops it

    unread: list[str] = []
    statements = policy_statements(found.get("policy"))
    wide = [st for st in statements if open_to_anyone(st)]
    if wide:
        ways["policy"] = _stopped("policy", off, account)
        can = "; ".join(dict.fromkeys(f"{statement_access(st)} on {statement_where(bucket, st)}" for st in wide))
        policy: tuple[str, str | None] = (_written("Written for anyone", ways["policy"]), f"What it gives: {can}")
    elif why_not := UNREAD.broken(found.get("policy")):
        blocked = _stopped("policy", off, account)
        unread += [] if blocked else ["policy"]
        policy = ("Could not be read" + (f", but {blocked} {'stop' if ' and ' in blocked else 'stops'} public policies" if blocked else ""),
                  f"{why_not}; look at it in the AWS console")
    elif statements:
        policy = ("Not written for anyone", "what it allows is for named accounts, people, roles, services or networks only")
    else:
        policy = ("No policy, so it lets no one in", None)

    everyone = [g for g in acl["grants"] if g["public"]]
    acl_stopped = _stopped("acl", off, account)
    if not acl["on"]:
        grants: tuple[str, str | None] = ("Off: ACLs let no one in", "object ownership is bucket owner enforced")
    elif acl["error"]:
        unread += [] if acl_stopped else ["ACL"]
        grants = ("Could not be read" + (f", but {acl_stopped} {'stop' if ' and ' in acl_stopped else 'stops'} public ACLs"
                                         if acl_stopped else ""), acl["error"])
    elif everyone:
        ways["acl"] = acl_stopped
        grants = (_written("Has a grant for everyone", acl_stopped),
                  "; ".join(f"{g['who']} can {', '.join(g['can'])}" for g in everyone))
    else:
        grants = ("No grant for everyone", None)

    answer, why = _answer(ways, unread, acl["on"] and not acl_stopped, finding)
    return [(ANSWER, answer, f"{why} {POINTS}"),
            (ACCOUNT, "Could not be read" if account.off is None else _block_line(account.off),
             f"{ACCOUNT_DETAILS}. {account.error}" if account.error else ACCOUNT_DETAILS),
            (BUCKET, _block_line(off), BUCKET_DETAILS),
            (POLICY, *policy), (GRANTS, *grants)]


NAMES = {"policy": "bucket policy", "acl": "bucket ACL"}


def _answer(ways: dict[str, str | None], unread: list[str], files: bool, finding: bool) -> tuple[str, str]:
    """(yes, no or not known; why). files: ACLs are on and no block is known to ignore public ones, so a single file may
    be shared by an ACL of its own."""
    open_now = [NAMES[k] for k, stopped in ways.items() if stopped == ""]
    perhaps = [NAMES[k] for k, stopped in ways.items() if stopped is None]
    if open_now:
        return f"Yes: the {' and the '.join(open_now)} let{'s' if len(open_now) == 1 else ''} anyone in", "No block stops it."
    if perhaps:
        return ("Yes, unless the account's block stops it",
                f"The {' and the '.join(perhaps)} {'is' if len(perhaps) == 1 else 'are'} open to anyone, and the account's block "
                "could not be read.")
    if finding:
        return ("Perhaps: IAM Access Analyzer says anyone can reach it",
                "The four lines below do not show how. A finding can be some hours old, or be about an access point.")
    if unread:
        return f"Not known: its {' and its '.join(unread)} could not be read", "Nothing else lets anyone in."
    why = ("What is written for anyone is stopped; remove it, so nothing opens if a block is ever switched off."
           if ways else "Nothing is written for anyone.")
    if files:
        return ("No, but a single file may be", why + " ACLs are on, so a file can be shared with anyone by an ACL of its own; "
                "those are not read here.")
    return "No", why
