"""Empty a bucket: S3 removes everything in it by lifecycle; the tool never touches objects.

A plan replaces the bucket's lifecycle with two expire-everything rules (recipe.empty_rules) and tags the
bucket TwEmptying=<day started>. S3 then removes current objects after a day, old versions a day later,
unfinished uploads, and finally the delete markers left behind: a few days in all, at no request charge.
The bucket keeps every guardrail meanwhile. Once S3 is done, delete it as usual (it must be empty).

Starting needs the bucket name typed back, because what S3 removes is gone. Stopping puts the recipe's
lifecycle back and takes the tag off; it needs no name (it only keeps more).
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from typing import Any

from . import mark as MARK
from . import mfa_delete as MFA
from .archive import COLD
from .change import ClientFor, _people_tags, converge, locate
from .grants import with_grants
from .region_keys import keyless
from .plan import Plan
from .recipe import (EMPTY_RULE_ID, TAG_EMPTYING, TAG_MANAGED_BY, PlanRefused, emptying, request_from_tags)
from .settings import NEVER, Settings
from .transitions import MIN_DAYS
from .verify import describe


def today() -> str:
    """The day in UTC, as the TwEmptying tag has it."""
    return datetime.now(timezone.utc).date().isoformat()


def plan_empty(client_for: ClientFor, account_id: str, settings: Settings, bucket: str, stop: bool = False,
               day: str | None = None) -> Plan:
    """Start (or, with stop, stop) emptying a managed bucket. day: the day it starts (default today, UTC)."""
    region, client = locate(client_for, settings, bucket, account_id)
    found = describe(client, bucket, account_id)
    tags = found["tags"]
    if tags.get(TAG_MANAGED_BY) not in settings.marks:
        raise PlanRefused({"bucket": "this tool empties only buckets it manages (ManagedBy tag)"})
    req = request_from_tags(tags, region)
    if req is None:
        raise PlanRefused({"bucket": "its tags no longer say what it was made from; adopt it again to repair them"})
    settings = MARK.as_it_is(settings, tags)
    target = with_grants(keyless(req, settings, region, found, account_id, bucket), tags, settings)
    since = tags.get(TAG_EMPTYING)
    notes: list[str] = []
    if stop:
        # The expire-everything rule on without the tag: an earlier start stopped after its lifecycle call;
        # stopping is that apply's undo, so it is allowed.
        unrecorded = since is None and EMPTY_RULE_ID in (found.get("lifecycle") or {})
        if since is None and not unrecorded:
            raise PlanRefused({"bucket": "it is not being emptied"})
        started = (f"it started on {since}" if since else
                   "its expire-everything rule is on, though the bucket's tags do not record it")
        notes.append(f"S3 stops emptying the bucket ({started}). What it has removed already is gone; "
                     f"the recipe's lifecycle comes back ({'files are kept until deleted' if req.retention_days == NEVER else f'objects expire after {req.retention_days} days'}).")
    else:
        target = emptying(target, since or day or today())
        if since:
            notes.append(f"S3 has been emptying this bucket since {since}.")
        else:
            notes += empty_notes(req, found if req.object_lock else {**found, **_lock_by_hand(client, bucket, account_id)})
        if (found.get("versioning") or "off") != "Enabled":
            notes.append(PAUSED_NOTE if found.get("versioning") == "Suspended" else OFF_NOTE)
    tags_after = {**_people_tags(tags, settings), **target.expected["tags"]}
    plan = converge(target, found, "empty", tags_after, notes, client=client)
    plan = MFA.check(plan, found)
    return replace(plan, request={**plan.request, "stop": stop})


def _lock_by_hand(client: Any, bucket: str, account_id: str) -> dict[str, Any]:
    """The lock of a bucket whose tags record none (someone turned it on by hand); nothing when it cannot be read."""
    from .protection import read_lock
    try:
        lock = read_lock(client, bucket, account_id)
    except Exception:
        # The docstring: nothing when it cannot be read; S3 itself keeps a locked version.
        return {}
    return {"object_lock": lock} if lock else {}


def empty_notes(req: Any, found: dict[str, Any]) -> list[str]:
    """What emptying means, in plain words, for the plan's notes."""
    notes = [
        "EVERYTHING IN THE BUCKET WILL BE REMOVED, by S3 itself: every object, every earlier version, every delete "
        "marker and every unfinished upload, including what is written from now on. What S3 has removed cannot "
        "be brought back. Apply needs the bucket name typed back.",
        "S3 works through lifecycle about once a day: current objects go after a day, their earlier versions a day "
        "later, then the delete markers left behind; a few days in all. Lifecycle removals have no request "
        "charge. Stop at any time with the stop option; what is left then is kept.",
        "Once the bucket is empty, delete it as usual. The bucket keeps all its guardrails meanwhile.",
        "AWS Backup recovery points of the bucket, if any, are kept. S3 does not replicate lifecycle removals: "
        "copies already made in another bucket stay there.",
    ]
    if req.object_lock or found.get("object_lock"):
        notes.append(lock_wait(req, found))
    if any(MIN_DAYS.get(str(t).split(":")[0].upper(), 0) for t in req.transitions):
        notes.append("Objects moved to Infrequent Access or Glacier classes and removed before their minimum "
                      "storage time (30 to 180 days) are charged for the rest of it."
                     + (" Archived files are removed as they are: no restore is needed."
                        if any(f"{c}:" in str(t).upper() for t in req.transitions for c in COLD) else ""))
    return notes


PAUSED_NOTE = ("Versioning is paused on the bucket now, which is not how this tool made it: the plan turns it on again. "
               "Files written during the pause have the version without an ID (null); S3 removes those like any other "
               "version, so emptying takes no longer for them.")
OFF_NOTE = ("Versioning is off on the bucket now, which is not how this tool made it: the plan turns it on. S3 removes the "
            "files without an ID like any other, so emptying takes no longer for them.")


HELD = ("A version under a legal hold stays until someone removes the hold, and the bucket cannot be deleted before that. "
        "To see holds: tw-s3 files NAME --versions --object-lock.")


def lock_wait(req: Any, found: dict[str, Any]) -> str:
    """How long object lock can hold emptying up. The lock S3 has (read for a bucket made with one) wins over
    the tag; a lock of 0 days in the tag means as long as the bucket keeps objects; when S3's lock was made
    longer by hand, versions written meanwhile wait for the longer lock."""
    lock = found.get("object_lock") or {}
    if "object_lock" in found and lock and not lock.get("mode"):
        return ("Object lock is on with no default lock: S3 removes a version locked one by one only after its own "
                f"lock runs out, so emptying can take that long. {HELD}")
    tagged = (req.lock_days or req.retention_days) if req.object_lock else None      # None: turned on by hand
    days = max(d for d in (lock.get("days"), tagged, 1) if isinstance(d, int))
    return (f"Object lock: S3 removes a locked version only after its lock runs out (up to {days} days after it "
            f"was written), so emptying can take that long. {HELD}")
