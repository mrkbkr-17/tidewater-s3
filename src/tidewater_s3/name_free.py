"""Whether a new bucket's name is free, said in plain words before anything is made.

A general purpose bucket's name is shared by every AWS account in the world, so a name can be taken three ways:

- by this account: S3 answers GetBucketLocation with the bucket owner the tool expects (and ListBuckets lists it);
- by another account: S3 refuses GetBucketLocation with AccessDenied, as it does for any bucket whose owner is not
  the one expected (ExpectedBucketOwner), and the account's own list does not have it;
- by a bucket deleted a short while ago: S3 says the bucket is not there, yet refuses CreateBucket with
  OperationAborted until it has freed the name, longer when the new bucket is in another region. This tool's own
  undo notes say when it deleted a bucket and where, so that case is refused before any call too; a bucket deleted
  some other way is caught by CreateBucket itself, which then makes nothing, with the same plain words.

A name S3 never takes is refused earlier, by asked.py and recipe.name_problem. Express (directory) buckets are named
per zone and checked in their own way (express.py). Nothing here writes to AWS.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable

from . import trouble as TR
from . import undo as UNDO
from .check import list_buckets
from .verify import error_code

__all__ = ["FREE", "HOLD_SECONDS", "MINE", "MINE_TAKEN", "OTHER", "OTHER_TAKEN", "create_refused", "deleted_lately",
           "deleted_taken", "held_back", "whose"]

FREE, MINE, OTHER = "free", "mine", "other"
# How long the tool holds back a name it deleted when the new bucket goes in another region. AWS gives no figure;
# an hour is what its guides say to allow.
HOLD_SECONDS = 60 * 60

MINE_TAKEN = "you already have a bucket with that name; pick another"
OTHER_TAKEN = ("that name is taken by another AWS account (a bucket name is shared by every AWS account in the world); "
               "pick another")


def whose(client: Any, name: str, account_id: str) -> str:
    """FREE, MINE or OTHER, by S3's answer to GetBucketLocation for the account the tool is signed in to. Any other
    answer (a sign-in run out, the network, AWS busy) is raised as it came, for the caller to say."""
    try:
        client.get_bucket_location(Bucket=name, ExpectedBucketOwner=account_id)
        return MINE
    except Exception as e:
        code = error_code(e)
        if code in ("NoSuchBucket", "404", "NotFound"):
            return FREE
        if TR.ALIASES.get(code, code) != "AccessDenied" or TR.sign_in_trouble(e):
            raise
        try:        # the tool's role may not read this account's own bucket's location: its own list tells
            mine = {b["name"] for b in list_buckets(client)}
        except Exception:
            raise e from None
        return MINE if name in mine else OTHER


def deleted_lately(folder: str | Path, name: str, account_id: str | None,
                   now: Callable[[], float] = time.time) -> tuple[str, float] | None:
    """The region and time this tool deleted a bucket of this name within HOLD_SECONDS, by its undo notes (the newest),
    or None. account_id None (a plan made offline): a note of any account counts."""
    newest: tuple[str, float] | None = None
    for _, doc in UNDO._each(folder):
        if doc.get("action") != "delete" or doc.get("bucket") != name or \
                (account_id is not None and doc.get("account_id") != account_id):
            continue
        if not any(c.get("operation") == "DeleteBucket" and c.get("made") in ("yes", "unknown") for c in UNDO._rows(doc)):
            continue
        at = UNDO.when(doc.get("finished")) or UNDO.when(doc.get("started"))
        if at is None or not 0 <= now() - at < HOLD_SECONDS:
            continue
        if newest is None or at > newest[1]:
            newest = (str(doc.get("region") or ""), at)
    return newest


def deleted_taken(old_region: str, at: float, now: Callable[[], float] = time.time) -> str:
    """The refusal for a name whose bucket was deleted here a short while ago from another region: which region, and until
    when."""
    minutes = max(1, int((now() - at) // 60))
    until = time.strftime("%H:%M", time.gmtime(at + HOLD_SECONDS))
    return (f"a bucket of that name was deleted from {old_region} {minutes} minute{'s' if minutes != 1 else ''} ago, and S3 "
            f"keeps a deleted bucket's name in its region for a while; make it in {old_region}, wait until {until} UTC, "
            "or pick another name")


def held_back(folder: str | Path, name: str, account_id: str | None, region: str,
              now: Callable[[], float] = time.time) -> str | None:
    """The words refusing a name this tool deleted lately from another region, or None."""
    found = deleted_lately(folder, name, account_id, now)
    if found and found[0] and found[0] != region:
        return deleted_taken(found[0], found[1], now)
    return None


def create_refused(code: str | None) -> str | None:
    """Plain words for CreateBucket refused over its name, or None for any other failure. AWS made nothing then."""
    if code == "BucketAlreadyExists":
        return "That bucket name is taken by another AWS account. A bucket name is shared by every AWS account in the world."
    if code == "BucketAlreadyOwnedByYou":
        return ("This account already has a bucket of that name: it was made a moment ago, perhaps by another apply. Look at "
                "it on the Buckets page.")
    if code == "OperationAborted":
        return ("S3 has not freed that name yet: a bucket of that name was deleted a short while ago, or is being made or "
                "deleted right now. Wait an hour and apply again, or pick another name.")
    return None
