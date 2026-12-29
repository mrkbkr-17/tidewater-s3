"""Object lock on an existing bucket, from the bucket page's Data protection group or `tw-s3 lock`.

S3 lets object lock be turned on for an existing bucket when versioning is on (every managed bucket keeps it
on). Like a lock chosen on New bucket it can never be turned off again, so the plan always asks for the bucket
name typed back; compliance mode keeps its own extra warning. Two calls, in this order: the bucket's default
lock (PutObjectLockConfiguration), then its tags with TwObjectLock, so the nightly check, Change and the repair
plan treat it as a bucket made with that lock. Objects already in the bucket are not locked; only versions
written afterwards are.

Refused: buckets this tool does not manage, versioning not on, a lock already on, a bucket S3 is emptying,
and a bucket that copies to another (S3 copies locked objects only to a bucket with object lock too).
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from . import mark as MARK
from . import tags as TAGS
from .change import ClientFor, _people_tags, converge, locate
from .grants import with_grants
from .region_keys import keep
from .plan import Plan
from .protection import lock_text, read_lock, versioning_text
from .recipe import (LOCK_MODES, TAG_EMPTYING, TAG_MANAGED_BY, TAG_OBJECT_LOCK, PlanRefused, build_plan, lock_notes,
                     request_from_tags)
from .replication import replication
from .settings import Settings
from .verify import describe

LOCK_OPS = ("PutObjectLockConfiguration", "PutBucketTagging")
NEVER_OFF = ("OBJECT LOCK CANNOT BE TURNED OFF. Once it is on, S3 offers no way to switch it off for this bucket, "
             "and versioning can never be suspended. Apply needs the bucket name typed back.")
ONLY_NEW = ("Objects already in the bucket are not locked; each object version written from now on is. Uploads that "
            "set their own lock need nothing more.")


def plan_lock(client_for: ClientFor, account_id: str, settings: Settings, bucket: str, mode: str,
              days: int | None = None) -> Plan:
    """Turn object lock on for an existing managed bucket: mode is "governance" or "compliance"; days 0 or
    None means as long as the bucket keeps objects (never longer)."""
    if mode not in LOCK_MODES:
        raise PlanRefused({"object_lock": f"pick {' or '.join(LOCK_MODES)}"})
    if days is not None and (isinstance(days, bool) or not isinstance(days, int) or days < 0):
        raise PlanRefused({"lock_days": "a whole number of days, or empty"})
    region, client = locate(client_for, settings, bucket, account_id)
    found = describe(client, bucket, account_id)
    tags = found["tags"]
    if tags.get(TAG_MANAGED_BY) not in settings.marks:
        raise PlanRefused({"bucket": "this tool turns object lock on only for buckets it manages (ManagedBy tag)"})
    settings = MARK.as_it_is(settings, tags)
    now = found["object_lock"] if "object_lock" in found else read_lock(client, bucket, account_id)
    if now and TAG_OBJECT_LOCK not in tags and TAG_EMPTYING not in tags and _lock_half_made(
            settings, bucket, account_id, region):
        # On but not recorded: an earlier lock apply of this tool stopped after S3 turned the lock on and before the
        # tag call, by its undo note. Asking for the same lock
        # again records it. A lock turned on by hand stays refused, as before.
        return _record_only(client, account_id, settings, bucket, region, found, now, mode, days)
    if now or TAG_OBJECT_LOCK in tags:
        raise PlanRefused({"object_lock": f"object lock is already on ({lock_text(now) if now else 'expected on'}); "
                                          "it cannot be set again here"
                                          + ("" if now else ": the repair plan puts it back")})
    if found.get("versioning") != "Enabled":
        raise PlanRefused({"versioning": f"versioning is {versioning_text(found.get('versioning'))}: object lock "
                                         "needs it on; run the repair plan first"})
    if TAG_EMPTYING in tags:
        raise PlanRefused({"bucket": "S3 is emptying this bucket; stop emptying first (a lock would keep what it "
                                     "removes)"})
    if replication(client, bucket, account_id):
        raise PlanRefused({"object_lock": "the bucket copies to another bucket (Replication); turn replication off "
                                          "first: S3 copies locked objects only to a bucket that has object lock too"})
    req = request_from_tags(tags, region)
    if req is None:
        raise PlanRefused({"bucket": "its tags no longer say what it was made from; adopt it again to repair them"})
    req = replace(req, object_lock=mode, lock_days=days or 0)
    target = with_grants(build_plan(req, keep(settings, region, found["encryption"]), account_id, name=bucket), tags, settings)
    tags_after = {**_people_tags(tags, settings), **target.expected["tags"]}
    TAGS.check_room(tags_after, "object_lock", "the lock's record")
    plan = converge(target, found, "lock", tags_after)
    lock_call = next(c for c in target.calls if c.operation == "PutObjectLockConfiguration")
    tag_call = next(c for c in plan.calls if c.operation == "PutBucketTagging")
    lock = target.expected["object_lock"]
    notes = [NEVER_OFF, *lock_notes(mode, lock["days"]), ONLY_NEW,
             "Only the lock and the bucket's tags change (TwObjectLock records it); its other settings are left as "
             "they are."]
    # before records the lock as off, so apply refuses if one was turned on meanwhile (it would be overwritten).
    return replace(plan, calls=(lock_call, tag_call), notes=tuple(notes), before={**(plan.before or {}), "object_lock": now},
                   expected={"versioning": "Enabled", "object_lock": lock, "tags": tags_after})


def _lock_half_made(settings: Settings, bucket: str, account_id: str, region: str) -> bool:
    from . import undo as UNDO
    return UNDO.made_here(UNDO.folder_for(settings.state_dir), bucket, account_id, region, "lock",
                          "PutObjectLockConfiguration")


def _record_only(client: Any, account_id: str, settings: Settings, bucket: str, region: str, found: dict[str, Any],
                 now: dict[str, Any], mode: str, days: int | None) -> Plan:
    """The lock S3 has on, with no TwObjectLock record: one tag call records it, when it is the lock asked for."""
    tags = found["tags"]
    req = request_from_tags(tags, region)
    if req is None:
        raise PlanRefused({"bucket": "its tags no longer say what it was made from; adopt it again to repair them"})
    req = replace(req, object_lock=mode, lock_days=days or 0)
    target = with_grants(build_plan(req, keep(settings, region, found["encryption"]), account_id, name=bucket), tags, settings)
    lock = target.expected["object_lock"]
    if now != lock:
        raise PlanRefused({"object_lock": f"object lock is already on ({lock_text(now)}) but not recorded; ask for "
                                          "that same lock to record it (it cannot be set again here)"})
    tags_after = {**_people_tags(tags, settings), **target.expected["tags"]}
    TAGS.check_room(tags_after, "object_lock", "the lock's record")
    plan = converge(target, found, "lock", tags_after)
    tag_call = next(c for c in plan.calls if c.operation == "PutBucketTagging")
    notes = [f"Object lock is already on ({lock_text(now)}) but the bucket's tags do not record it: an earlier apply "
             "stopped after S3 turned it on. This only adds the record (TwObjectLock), so the nightly check, Change "
             "and the repair plan know the lock; the lock itself is left as it is.", NEVER_OFF]
    return replace(plan, calls=(tag_call,), notes=tuple(notes), before={**(plan.before or {}), "object_lock": now},
                   expected={"versioning": "Enabled", "object_lock": lock, "tags": tags_after})
