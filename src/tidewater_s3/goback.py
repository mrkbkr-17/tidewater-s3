"""tw-s3 undo FILE: the plan that takes one apply back, from its undo note.

undo.py writes the note; this reads it and plans the way back with the same planners every other command uses, so an
undo is a plan like any other: shown first, made only when applied, with its own checks, typed name and undo note.

Before anything is planned the note must be whole: JSON, this kind and version, its plan sealed by its checksum, and
the rest of the note saying the same as that plan. Then the bucket must still be as the apply left it (or, for an apply
that stopped part-way, each setting as it was before or after it), and the plan must end where the apply began. When
one of these does not hold, undo refuses in one plain line and changes nothing. It never loosens a bucket: a raised
sensitivity, an adoption or a repair is not taken back, and what a change put back to the recipe stays so (said in
the plan's notes).
"""

from __future__ import annotations

import json
import time
from calendar import timegm
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable

from tidewater_toolkit.strict_json import Twice, once_each

from . import access_points as AP
from . import express
from . import lens as LENS
from . import limits as LIMITS
from . import network as NET
from . import tables as TABLES
from . import undo as UNDO
from .express_name import is_express
from .backups import SCHEDULES, plan_backup, summary as backup_summary
from .change import _people_tags, locate, plan_change, plan_delete, plan_metrics
from .cors import SHAPES, own_rule, plan_cors
from .depth import loads as read_json
from .empty import plan_empty
from .events import plan_notify
from .grants import LEVEL_OF, grants, level_name, plan_access
from .protection import read_lock
from .plan import ACTIONS, LEGACY_PLAN_KIND, PLAN_KIND, PLAN_VERSION, Plan, PlanError, same
from .recipe import TAG_EMPTYING, PlanRefused, folder_spec, parse_folder, request_from_tags
from .replication import RULE_ID, plan_replication
from .state import when_text
from .step_names import step_name
from .tiering import INVENTORY_ID, plan_inventory, plan_tiering, tiering_id
from .verify import describe, error_code

__all__ = ["has_ended", "plan_undo", "read_note"]

STATUSES = ("applying", "done", "differs", "failed", "stopped")
MADE = ("yes", "no", "failed", "skipped", "unknown")
RUNNING_SECONDS = UNDO.RUNNING_SECONDS     # a note still "applying" and younger than this may be an apply under way
OTHERS = "the tool's other commands to go back (tw-s3 --help)"
SETTINGS = ("public_access_block", "object_ownership", "encryption", "bucket_key", "versioning", "lifecycle", "policy",
            "logging", "object_lock")
WHOLE_BUCKET = ("change", "storage", "limit", "empty")     # plans made from the bucket's whole recipe


# ------------------------------------------------------------ the note

def _find(name: str, state_dir: str) -> Path:
    """The note by its path, or by its name in the state folder (undo/NAME.json, as the console shows it)."""
    state, folder = Path(state_dir).expanduser(), UNDO.folder_for(state_dir)
    given = Path(name).expanduser()
    for path in (given, state / name, folder / name, folder / f"{name}.json"):
        if path.is_file():
            return path
    if given.is_dir():
        raise PlanRefused({"file": f"{name} is a folder; name one undo file in it"})
    raise PlanRefused({"file": f"there is no undo file {name}; give its path, or its name in {folder}"})


def _damaged(why: str) -> PlanRefused:
    return PlanRefused({"file": f"the undo file is damaged ({why}), so it is not used and nothing was changed; use {OTHERS}"})


def _already_back() -> PlanRefused:
    return PlanRefused({"file": "everything is already as it was before that apply; there is nothing to undo, so leave it as it is"})


def read_note(name: str, state_dir: str) -> tuple[dict[str, Any], Plan]:
    """The note and the plan it holds, or PlanRefused, naming the file, when it is not a whole undo file this version
    reads. Asks AWS nothing."""
    path = _find(name, state_dir)
    try:
        doc, done = _read(path)
        # Read half-way through another change, the bucket would seem changed since, and undo would say so.
        if (first := UNDO.other_change(UNDO.folder_for(state_dir), done)) is not None:
            raise PlanRefused({"file": f"another change to {done.bucket} is being made right now{first}, in a terminal or the "
                                       "console; wait until it ends and look at its result, then run undo again. Nothing was changed"})
        return doc, done
    except PlanRefused as e:
        raise PlanRefused({k: f"{name}: {words}" for k, words in e.problems.items()}) from None


def _read(path: Path) -> tuple[dict[str, Any], Plan]:
    try:
        doc = read_json(path.read_bytes().decode("utf-8"), object_pairs_hook=once_each)
    except Twice:
        raise _damaged("it gives the same name twice in one place") from None
    except ValueError:
        raise _damaged("it is not whole JSON: cut short or edited") from None
    if not isinstance(doc, dict):
        raise _damaged("it does not hold a note")
    if doc.get("kind") in (PLAN_KIND, LEGACY_PLAN_KIND):
        raise PlanRefused({"file": "that is a plan file, not an undo file; make it with tw-s3 apply"})
    if doc.get("kind") != UNDO.KIND:
        raise PlanRefused({"file": "that is not an undo file of this tool; give one from the state folder's undo folder"})
    version = doc.get("version")
    if isinstance(version, bool) or not isinstance(version, int):
        raise _damaged("it has no format number")
    if version > UNDO.VERSION:
        raise PlanRefused({"file": f"the undo file was written by a newer tw-s3 (format {version}); upgrade tw-s3, "
                                   "then try again"})
    if version < UNDO.VERSION:
        raise PlanRefused({"file": f"the undo file is in an old format ({version}) this version does not read; use {OTHERS}"})
    done = _whole(doc)
    _started(doc)
    if doc["status"] == "applying" and UNDO.running(path):      # however long ago it started
        raise PlanRefused({"file": "that apply is still running, in another terminal or the service; wait until it ends, "
                                   "then try again"})
    return doc, done


def has_ended(name: str, state_dir: str) -> bool:
    """Whether the apply of this undo file is surely over, whatever the clock says (undo.ended)."""
    return UNDO.ended(_find(name, state_dir))


def _whole(doc: dict[str, Any]) -> Plan:
    """The note's plan, its checksum good and the rest of the note saying the same as it."""
    held = doc.get("plan")
    version = held.get("version") if isinstance(held, dict) else None
    if isinstance(version, int) and not isinstance(version, bool) and version > PLAN_VERSION:
        raise PlanRefused({"file": f"the undo file was written by a newer tw-s3 (its plan is in format {version}); upgrade "
                                   "tw-s3, then try again"})
    action = held.get("action", "create") if isinstance(held, dict) else None
    if isinstance(action, str) and action not in ACTIONS:
        raise PlanRefused({"file": f"the undo file is of a kind of apply ({action[:40]}) this version does not make, so it "
                                   "cannot take it back. Nothing was changed; if a newer tw-s3 wrote the file, upgrade this one. "
                                   "Else the settings from before are under before in the file: put them back in the AWS console"})
    try:
        plan = Plan.from_dict(held)  # type: ignore[arg-type]
    except PlanError:
        raise _damaged("the plan in it was changed or is not whole") from None
    said = {"bucket": plan.bucket, "region": plan.region, "account_id": plan.account_id, "action": plan.action,
            "plan_checksum": plan.checksum, "before": plan.before}
    if wrong := [k for k, v in said.items() if k not in doc or doc[k] != v]:
        raise _damaged(f"its {wrong[0].replace('_', ' ')} is not its plan's")
    calls = doc.get("calls")
    if doc.get("status") not in STATUSES or not isinstance(calls, list) or \
            not all(isinstance(c, dict) and c.get("made") in MADE for c in calls) or \
            [c.get("operation") for c in calls] != [c.operation for c in plan.calls]:
        raise _damaged("what it says was made is not its plan's calls")
    if plan.action != "create" and not isinstance(plan.before, dict):
        raise _damaged("it does not say how things were before")
    return plan


def _started(doc: dict[str, Any]) -> float:
    try:
        return timegm(time.strptime(str(doc.get("started")), "%Y-%m-%dT%H:%M:%SZ"))
    except ValueError:
        raise _damaged("it does not say when the apply started") from None


# ------------------------------------------------------------ the plan back

def plan_undo(aws: Any, account: str, settings: Any, doc: dict[str, Any], done: Plan,
              clock: Callable[[], float] = time.time, ended: bool = False) -> Plan:
    """The plan that takes the note's apply back. Reads AWS, changes nothing; PlanRefused when it cannot be exact.
    ended: the apply is surely over (has_ended), for a note with no outcome dated ahead of this computer's clock."""
    if done.account_id != account:
        raise PlanRefused({"file": "that apply was made in another AWS account; sign in to that account and try again"})
    status, started = doc["status"], _started(doc)
    ahead = started > clock() + UNDO.AHEAD_SECONDS
    if status == "applying" and ahead and not ended:
        raise PlanRefused({"file": f"that apply has no outcome yet and is dated {when_text(doc['started'])}, ahead of this "
                                   "computer's clock, so how long ago it started cannot be told. Check that the clock is right "
                                   "and that no apply is running, then look at the bucket and plan a change from how it is now"})
    if status == "applying" and not ahead and clock() - started < RUNNING_SECONDS:
        raise PlanRefused({"file": "that apply may still be running (it has no outcome yet); wait until it ends, or 15 "
                                   "minutes after it started, and try again"})
    if status != "applying" and not any(c["made"] in ("yes", "unknown") for c in doc["calls"]):
        raise PlanRefused({"file": "that apply changed nothing, so there is nothing to undo; leave it as it is"})
    begun = UNDO.undo_begun(UNDO.folder_for(settings.state_dir), doc)
    if why := UNDO.no_way(done):
        _refuse_if_never_made(aws, account, settings, doc, done)
        raise PlanRefused({"file": why})
    try:
        back, notes = _back(aws, account, settings, done)
    except PlanRefused:
        if begun and _all_back(aws, account, settings, done):
            raise _already_back() from None
        _refuse_if_never_made(aws, account, settings, doc, done)
        raise
    except (KeyError, TypeError, AttributeError, IndexError, ValueError):
        # The checksum holds, so the plan is as it was written, but by a version that kept other things in it.
        raise PlanRefused({"file": f"the undo file does not hold what this version needs to go back; use {OTHERS}"}) from None
    _still_as_left(done, back, finished=status == "done" and not begun)
    notes += _not_exact(done, back)
    what = "apply" if status == "done" else "apply that did not finish"
    return replace(back, notes=(f"Takes back the {what} of {doc['started']} ({done.action}).", *back.notes, *notes))


# The setting each call that can come first in a plan for a bucket changes, as describe names it.
CHANGES = {"PutBucketTagging": "tags", "PutBucketLifecycleConfiguration": "lifecycle", "PutBucketPolicy": "policy",
           "PutObjectLockConfiguration": "object_lock", "PutPublicAccessBlock": "public_access_block",
           "PutBucketOwnershipControls": "object_ownership", "PutBucketEncryption": "encryption",
           "PutBucketVersioning": "versioning"}


def _refuse_if_never_made(aws: Any, account: str, s: Any, doc: dict[str, Any], done: Plan) -> None:
    """Say so when the only call that apply may have made does not show. The planners' own refusals then speak of something
    else: "there is no bucket of this name", or "remove it first" for a point the apply was to remove.
    Reads only."""
    new_tables = done.action == "tables" and done.request.get("do") == "new"
    if new_tables and any(c.operation == "PutKeyPolicy" for c in done.calls) and _no_table_bucket(aws, account, done):
        raise PlanRefused({"file": f"that apply left no table bucket {done.bucket}, so there is nothing to delete. The region "
                                   "key's policy may have its statement for S3 Tables maintenance now; it lets maintenance use the "
                                   "key for this account's table buckets only, and stays"})
    if any(c["made"] == "yes" for c in doc["calls"]):
        return
    call = next((c for c, row in zip(done.calls, doc["calls"]) if row["made"] == "unknown"), None)
    if call is not None and _not_there(aws, account, s, done, call):
        raise PlanRefused({"file": f"AWS gave no clear answer to {step_name(call.operation)} in that apply, and it does not show: things "
                                   "are as they were before it, so there is nothing to undo. If the apply was only just now, "
                                   "look again in a minute"})


def _no_table_bucket(aws: Any, account: str, done: Plan) -> bool:
    return TABLES.read_bucket(aws.client(TABLES.SERVICE, done.region),
                              TABLES.bucket_arn(done.region, account, done.bucket)) is None


def _all_back(aws: Any, account: str, s: Any, done: Plan) -> bool:
    """Whether nothing of that apply shows any more, by every call of it that can be told."""
    told = [t for c in done.calls if (t := _not_there(aws, account, s, done, c)) is not None]
    return bool(told) and all(told)


def _not_there(aws: Any, account: str, s: Any, done: Plan, call: Any) -> bool | None:
    """Whether what this call was to change is as it was when the plan read it. None when that cannot be told."""
    b, region, before = done.bucket, done.region, done.before or {}
    if call.operation == "CreateBucket":
        if is_express(b):
            return b not in set(express.names(aws.s3(region)))
        try:
            locate(aws.s3, s, b, account)
        except PlanRefused as e:
            return True if e.__cause__ is not None and error_code(e.__cause__) == "NoSuchBucket" else None
        return False
    if call.operation == "CreateTableBucket":
        return _no_table_bucket(aws, account, done)
    if done.action == "access-point" and call.service == "s3control":
        name = done.request["point"]
        now = {**AP.read_point(aws.client("s3control", region), account, region, name), "name": name}
        return same({"point": now}, {"point": before.get("point")})
    key = CHANGES.get(call.operation)
    if key is None or call.service != "s3" or done.action == "create":
        return None
    client, was = aws.s3(region), before.get(key)
    left = done.expected.get(key, done.expected.get(f"bucket_{key}", was))
    if same({key: left}, {key: was}):       # the call would not show
        return None
    now = read_lock(client, b, account) if key == "object_lock" else describe(client, b, account).get(key)
    return same({key: now or None}, {key: was or None})


def _back(aws: Any, account: str, s: Any, done: Plan) -> tuple[Plan, list[str]]:
    """The opposite of the plan that was applied, made from how things were before it, and what to say about it."""
    b, req, action = done.bucket, done.request, done.action
    before = done.before or {}
    tags = before.get("tags") or {}
    if action == "create":
        return (express.delete_plan(aws, account, s, b) if is_express(b)
                else plan_delete(aws.s3, account, s, b, aws.client)), []
    if action in ("change", "storage"):
        return _change_back(aws, account, s, done), []
    if action in ("grant", "revoke"):
        return _grant_back(aws, account, s, done), []
    if action == "limit":
        old = tags.get(LIMITS.TAG_SIZE_LIMIT)
        gb = LIMITS.parse_limit(old)
        if old is not None and gb is None:
            raise PlanRefused({"file": "the size limit before that apply was not a valid one; set one with tw-s3 limit"})
        return LIMITS.plan_limit(aws.s3, account, s, b, gb), []
    if action == "empty":
        if req.get("stop"):
            return plan_empty(aws.s3, account, s, b, day=tags.get(TAG_EMPTYING)), []
        return plan_empty(aws.s3, account, s, b, stop=True), []
    if action == "metrics":
        on = bool(before["request_metrics"])
        if on and not s.request_metrics_offer:
            raise PlanRefused({"file": "Offer request metrics is off in Settings > S3; turn it on there first"})
        return plan_metrics(aws.s3, account, s, b, on=on), []
    if action == "lens":
        region = LENS.lens_region(s)
        return LENS.plan_lens(aws.client("s3control", region), aws.s3(region), account, s,
                              before["storage_lens"] is not None), []
    if action == "cors":
        rules = before["cors"]
        if not rules:
            return plan_cors(aws, account, s, b, "off"), []
        if len(rules) != 1 or not own_rule(rules[0]):
            raise PlanRefused({"file": "that apply replaced CORS rules made by hand, which this tool does not make; "
                                       "copy them from before in the undo file and set them in the AWS console"})
        shape = next(k for k, v in SHAPES.items() if sorted(v) == sorted(rules[0]["AllowedMethods"]))
        return plan_cors(aws, account, s, b, shape, rules[0]["AllowedOrigins"]), []
    if action == "tiering":
        folder = req.get("folder") or ""
        old = _facts(done, before)["tiering"]
        if old is None:
            return plan_tiering(aws, account, s, b, "off", folder), []
        if old["folder"] != folder or old["status"] != "Enabled" or not (old["archive_days"] or old["deep_days"]):
            # Set again as the tool makes them, they would archive files they did not before.
            raise PlanRefused({"file": "the archive tiers before that apply were changed by hand, which this tool does not "
                                       "make; set them with tw-s3 tiering"})
        return plan_tiering(aws, account, s, b, "on", folder, old["archive_days"], old["deep_days"]), []
    if action == "inventory":
        old = _facts(done, before)["inventory"]
        if old is None:
            return plan_inventory(aws, account, s, b, "off"), []
        return plan_inventory(aws, account, s, b, old["frequency"], old["versions"]), []
    if action == "backup":
        old = before["backup"]
        if old is None:
            return plan_backup(aws, account, s, b, "off"), []
        rules = old["rules"]
        if len(rules) != 1 or rules[0]["name"] not in SCHEDULES:
            raise PlanRefused({"file": "the backup plan before that apply was changed by hand, which this tool does not "
                                       "make; set one with tw-s3 backup"})
        return plan_backup(aws, account, s, b, rules[0]["name"], rules[0]["days"]), []
    if action == "replicate":
        return _replicate_back(aws, account, s, done)
    if action == "notify":
        return plan_notify(aws, account, s, b, req["target"], req["event"], req.get("folder", ""),
                           remove=not req.get("remove")), []
    if action == "network":
        rule = NET.rule_of(tags)
        if rule is None:
            return NET.plan_network(aws, account, s, b, "any"), []
        return NET.plan_network(aws, account, s, b, "only", **{rule.kind: list(rule.ids)}), []
    if action == "scan":
        from .malware import TAG, plan_scan
        if TAG not in tags:
            return plan_scan(aws, account, s, b, "off", ""), []
        return plan_scan(aws, account, s, b, "on", "" if tags[TAG] == "all" else tags[TAG]), []
    if action == "access-point":
        return _point_back(aws, account, s, done)
    return _tables_back(aws, account, s, done)


def _change_back(aws: Any, account: str, s: Any, done: Plan) -> Plan:
    b, was = done.bucket, (done.before or {})["tags"]
    old = request_from_tags(was, done.region)
    region, client = locate(aws.s3, s, b, account)
    tags = describe(client, b, account)["tags"]
    now = request_from_tags(tags, region)
    if old is None or now is None:
        raise PlanRefused({"file": "the bucket's tags do not say what it was made from; adopt it again to repair them"})
    people, had = _people_tags(tags, s), _people_tags(was, s)
    names = {parse_folder(f)[0] for f in old.folders}
    gone = {k: v for k, v in had.items() if people.get(k) != v}
    # Grants and the size limit have commands of their own: a change never touches them, so one that differs was
    # changed since, and is refused as a typed tag is.
    records = {k: v for k, v in gone.items() if k.startswith("TwGrant") or k == LIMITS.TAG_SIZE_LIMIT}
    return plan_change(
        aws.s3, account, s, b, retention_days=old.retention_days, sensitivity=old.sensitivity, owner=old.owner,
        description=old.description, transitions=old.transitions or ("off",), old_version_days=old.old_version_days,
        upload_days=old.upload_days, add_folders=[folder_spec(*parse_folder(f)) for f in old.folders],
        remove_folders=[n for n, _ in map(parse_folder, now.folders) if n not in names],
        set_tags=records or None, put_back={k: v for k, v in gone.items() if k not in records},
        remove_tags=[k for k in people if k not in had])


def _grant_back(aws: Any, account: str, s: Any, done: Plan) -> Plan:
    """Revoke what was granted, grant what was revoked; a person's new level goes back to the one it replaced."""
    had, has = grants((done.before or {})["tags"]), grants(done.expected["tags"])
    added, gone = [g for g in has if g not in had], [g for g in had if g not in has]
    if done.action == "revoke" and not added and not gone:
        raise PlanRefused({"file": "that apply only took away an old key permission of someone with no recorded access; it "
                                   "is not put back. Give them access again if they need it"})

    def kms(region: str) -> Any:
        return aws.client("kms", region)
    # One gone and one added for the same principal and folder: a level that replaced another (a person's), or the
    # same level given again in today's shape (anyone's). Granting the gone one again puts it back in its place.
    if len(gone) == 1 and (not added or (len(added) == 1 and added[0].principal == gone[0].principal
                                         and added[0].folder == gone[0].folder)):
        g, revoke = gone[0], False
    elif len(added) == 1 and not gone:
        g, revoke = added[0], True
    else:
        def beside(g: Any) -> bool:     # several of one grantee's levels go back to one folder: each keeps the others
            return sum((x.principal, x.folder) == (g.principal, g.folder) for x in gone) > 1
        each = [f"tw-s3 {verb} {done.bucket} {g.principal} {LEVEL_OF[g.mode]}" + (f" --folder {g.folder}" if g.folder else "")
                + (" --keep-both" if verb == "grant" and beside(g) else "")
                for verb, some in (("revoke", added), ("grant", gone))
                for g in sorted(some, key=lambda g: (g.principal, g.folder, g.mode))]
        older = (" (a grant that could not delete comes back as today's level of that name, which can)"
                 if any(g.older for g in gone) else "")
        raise PlanRefused({"file": f"that apply changed {len(each)} people's access, and a plan takes back one at a "
                                   f"time; run each with --apply: {', then '.join(each)}{older}"})
    # The grant's saved word as it is: a removal taken back puts back the grant that was there, with the rights it had.
    # A level that stood beside it, by choice, stays.
    keep = any((x.principal, x.folder) == (g.principal, g.folder) and x not in added for x in has)
    return plan_access(aws.s3, account, s, done.bucket, g.principal, g.mode, g.folder, revoke, kms, as_saved=True, keep=keep)


def _replicate_back(aws: Any, account: str, s: Any, done: Plan) -> tuple[Plan, list[str]]:
    old = (done.before or {})["replication"]
    notes = []
    if any(c.operation == "CreateJob" for c in done.calls):
        notes.append("The one-time copy that apply started, if it did, is not taken back: the copies it made stay in the "
                     "destination.")
    if old is None:
        return plan_replication(aws, account, s, done.bucket, "off"), notes
    rules = old["rules"]
    if len(rules) != 1 or rules[0]["id"] != RULE_ID:
        raise PlanRefused({"file": "that apply replaced replication rules made by hand, which this tool does not make; "
                                   "copy them from before in the undo file and set them in the AWS console"})
    r = rules[0]
    return plan_replication(aws, account, s, done.bucket, r["bucket"].removeprefix("arn:aws:s3:::"), r["folder"],
                            r["account"] or "", r["storage_class"], r["deletes"]), notes


def _point_back(aws: Any, account: str, s: Any, done: Plan) -> tuple[Plan, list[str]]:
    req, b = done.request, done.bucket
    do, point = req["do"], req["point"]
    if do == "add":
        return AP.plan_access_point(aws, account, s, b, "remove", point), []
    if do in ("grant", "revoke"):
        who, mode = req["principal"], req["grant_mode"]

        def modes(tags: Any) -> list[str]:     # the saved words this grantee has in a point's record
            pairs = [v.rpartition(" ")[::2] for k, v in sorted((tags or {}).items()) if k.startswith(AP.GRANT_PREFIX)]
            return [m for w, m in pairs if w == who]
        had = modes(((done.before or {}).get("point") or {}).get("tags"))
        has = modes((done.expected.get("point") or {}).get("tags"))
        gone = [m for m in had if m not in has]
        if do == "grant" and not gone:
            return AP.plan_access_point(aws, account, s, b, "revoke", point, principal=who, grant_mode=mode, as_saved=True), []
        # What the grant replaced goes back in its place, or what was removed; a level that stood beside it stays.
        first = gone[0] if do == "grant" else mode
        keep = any(m in had for m in has)
        rest = [f"Not put back by this plan: {who}'s {level_name(m, who)} access. Add it after with tw-s3 grant {b} {who} "
                f"{LEVEL_OF.get(m, m)} --access-point {point} --keep-both --apply." for m in gone if m != first and do == "grant"]
        return AP.plan_access_point(aws, account, s, b, "grant", point, principal=who, grant_mode=first, as_saved=True,
                                    keep=keep), rest
    # An earlier version did not keep the short name: worked out again.
    short = req.get("short") or AP.short_of(s, b, (done.before or {}).get("tags") or {}, point)
    if not short:
        raise PlanRefused({"file": f"the naming rule for access points (access_point_pattern) no longer gives {point}; "
                                   "add a new point with tw-s3 access-point"})
    record = (done.before or {})["point"].get("tags") or {}
    if AP.TAG_FOLDER not in record or AP.TAG_MODE not in record:
        raise PlanRefused({"file": f"{point}'s record was changed by hand before it was removed; add a new point with "
                                   "tw-s3 access-point"})
    folder = record[AP.TAG_FOLDER]
    back = AP.plan_access_point(aws, account, s, b, "add", short, folder="" if folder == "/" else folder,
                                mode=record[AP.TAG_MODE], vpc=record.get(AP.TAG_VPC, ""), full=point)     # its own name again
    people = [record[k].rpartition(" ")[::2] for k in sorted(record) if k.startswith(AP.GRANT_PREFIX)]
    return back, [f"Not put back by this plan: the point's grant to {who}. Add it after with tw-s3 grant {b} {who} {LEVEL_OF.get(mode, mode)} "
                  f"--access-point {point} --apply." for who, mode in people]


def _tables_back(aws: Any, account: str, s: Any, done: Plan) -> tuple[Plan, list[str]]:
    req, before = done.request, done.before or {}
    do, name, region = req["do"], req.get("name", ""), done.region
    if do == "analytics":
        return TABLES.plan_tables(aws, account, s, "analytics", region=region,
                                  choice="on" if before["catalog"] else "off"), []
    if do == "new":
        made = {c.operation for c in done.calls}
        notes = []
        if "PutKeyPolicy" in made:
            notes.append("The region key's policy keeps its statement for S3 Tables maintenance: other table buckets may "
                         "need it.")
        if "CreateCatalog" in made:
            notes.append(f"The analytics integration that apply turned on stays on; turn it off with tw-s3 tables "
                         f"analytics off --region {region}.")
        return TABLES.plan_tables(aws, account, s, "delete", name, region), notes
    old = before["bucket"]["removal"]
    if old["status"] != "enabled":
        return TABLES.plan_tables(aws, account, s, "maintenance", name, region, choice="off"), []
    return TABLES.plan_tables(aws, account, s, "maintenance", name, region, choice="on",
                              unreferenced_days=old["unreferenced_days"], noncurrent_days=old["noncurrent_days"]), []


# ------------------------------------------------------------ is it still so, and is it exact

def _facts(done: Plan, part: dict[str, Any] | None) -> dict[str, Any]:
    """The settings this kind of apply is about, in one shape, from a plan's before or its expected."""
    part, action = part or {}, done.action
    if action == "create":
        return {"tags": part.get("tags") or {}}
    if action == "tables":
        if done.request.get("do") == "analytics":
            cat = part.get("catalog")
            return {"catalog": cat if isinstance(cat, str) else "on" if cat else "off"}
        bucket = part.get("bucket") or {}
        return {k: bucket.get(k) for k in (("tags", "encryption") if done.request.get("do") == "new"
                                           else ("tags", "removal"))}
    if action == "access-point":
        out = {"tags": part.get("bucket_tags", part.get("tags")), "policy": part.get("bucket_policy", part.get("policy"))}
        out = {k: v for k, v in out.items() if v is not None}
        if "point" in part:
            out["point"] = part["point"].get("tags") if part["point"].get("exists") else None
        return out
    if action == "backup":
        found = backup_summary(part.get("backup")) or {}
        return {"backup rules": found.get("rules") or [], "backup selections": found.get("selections") or []}
    if action in ("tiering", "inventory"):
        value = part.get(action)
        ident = INVENTORY_ID if action == "inventory" else tiering_id(done.request.get("folder") or "")
        if isinstance(value, list):     # before lists every configuration, expected names only the tool's own
            value = next((c for c in value if c["id"] == ident), None)
        return {action: value}
    keys = {"cors": ("cors",), "replicate": ("replication",), "notify": ("notifications",), "lens": ("storage_lens",),
            "metrics": ("request_metrics",), "grant": ("tags", "policy"), "revoke": ("tags", "policy"),
            "network": ("tags", "policy"), "scan": ("tags", "policy")}.get(action, ("tags", *SETTINGS))
    return {k: part[k] for k in keys if k in part}


def _eq(key: str, a: dict[str, Any], b: dict[str, Any]) -> bool:
    return same({key: a[key]}, {key: b[key]})


def _words(keys: list[str]) -> str:
    return ", ".join(k.replace("_", " ") for k in keys)


def _still_as_left(done: Plan, back: Plan, finished: bool) -> None:
    """Refuse when a setting that apply made is no longer as it left it: a later change would be lost."""
    was, left, now = _facts(done, done.before), _facts(done, done.expected), _facts(done, back.before)
    seen = [k for k in left if k in now and not (k == "logging" and left[k] is None)]
    if finished and any(not _eq(k, left, was) for k in seen if k in was) and \
            all(_eq(k, now, was) for k in seen if k in was):
        raise _already_back()
    changed = [k for k in seen if not _eq(k, now, left) and (finished or k not in was or not _eq(k, now, was))]
    if changed:
        raise PlanRefused({"file": f"the undo file is out of date: changed since that apply: {_words(changed)}. Undo the "
                                   f"later apply first (its own undo file), or use {OTHERS}"})


def _not_exact(done: Plan, back: Plan) -> list[str]:
    """What the plan back does not put as it was: a note for what stays as the recipe says, else refused."""
    if done.action == "create" or (done.action == "tables" and done.request.get("do") == "new"):
        return []       # the new bucket goes: nothing is left to compare
    was, ends = _facts(done, done.before), _facts(done, back.expected)
    off = [k for k in was if k in ends and not _eq(k, was, ends)]
    if done.action == "access-point":
        off = [k for k in off if k != "point"]      # its grants are named one by one (_point_back)
    stays = [k for k in off if k in SETTINGS or (k == "tags" and done.action in WHOLE_BUCKET)]
    if rest := [k for k in off if k not in stays]:
        raise PlanRefused({"file": f"it cannot be put back exactly as it was ({_words(rest)}): the settings file or the "
                                   f"account changed since; use {OTHERS}"})
    return [f"Not as before that apply, but as the recipe says: {_words(stays)} (undo never loosens a bucket)."] if stays else []
