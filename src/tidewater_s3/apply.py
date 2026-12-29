"""Apply a plan: make its calls in order, read the bucket back, and prove it matches.

Apply runs only the calls in the plan it is given; the one change it makes is filling
in the account ID when the plan was made without one. It never reads, writes or deletes
objects. The only thing it ever deletes is an empty bucket, from a delete plan, with the
bucket's name typed back as confirmation.

A plan on an existing bucket (change, adopt, fix, delete) is refused when the bucket's
settings are no longer those the plan was made from.

A new bucket's name must be free. With resume=True, apply finishes a bucket an
earlier, interrupted apply of the same plan created: an undo note must say so, and it must exist in this
account and region; CreateBucket is skipped and the rest (all safe to repeat) is made again.

With goes_on (undo.stopped_before), apply goes on from a run of the same plan that was stopped part-way: the calls its
undo note says were made are skipped, the one under way then is made again, and the read-back at the end covers them all.
On a bucket that exists each setting must be as it was before that run or as the plan leaves it, so nobody else's change
is written over.
"""

from __future__ import annotations

import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from itertools import count
from pathlib import Path
from typing import Any, Callable

from tidewater_toolkit.apply import RETRIES, method_name, run_calls

from . import acl as ACL
from . import answer_words as ANSWER
from . import as_found as AS_FOUND
from . import denies as DENY
from . import express
from . import mark as MARK
from . import trouble as TR
from .express_name import is_express
from .change import bucket_tags, half_made, metrics_calls, not_empty, region_in, request_metrics_on
from .backups import apply_backup
from .cors import cors_needs_name, cors_plan, cors_rules
from .events import NOT_ALLOWED_WORDS, notification_plan, notifications
from .grants import access_plan, grants, key_policy_state, key_state, normal_statements, request_grants
from .replication import replication, replication_needs_name, replication_plan, summary as replication_summary
from .settings import Settings
from .tiering import (INVENTORY_OPS, TIERING_OPS, inventory_plan, inventory_read_back, tiering_plan,
                      tiering_read_back)
from .plan import Call, Plan, check_again, same
from . import lens as LENS
from . import access_points as AP
from . import mfa_delete as MFA
from . import network as NET
from . import removals as REMOVALS
from .lock import LOCK_OPS
from .protection import read_lock
from .region_off import region_off
from .retries import perhaps_made, unclear
from .step_names import step_name
from . import region_keys as RK
from .recipe import TAG_MANAGED_BY, TAG_OBJECT_LOCK, PlanRefused, empties
from .transitions import only_smart
from .verify import describe, differences, error_code, tags_to_go
from . import sealed as SEALED
from . import still_in_use as USE
from . import stop_managing as STOP
from . import tables as TABLES
from . import undo as UNDO
from . import name_free as NAMES
from .systemtags import keep_system_tags

__all__ = ["GOES_ON", "ApplyResult", "apply_plan", "method_name"]

# The plans that go on from their own file after a stop: a new bucket, and those made of the bucket's settings alone. The
# others are planned again from how things are, which leaves only the rest.
GOES_ON = ("create", "change", "storage", "adopt", "fix", "empty", "limit", "stop-managing")

NOT_READY_YET = ("NoSuchBucket", "OperationAborted")
# An apply whose last call is the one in doubt, or whose look afterwards failed.
ALL_MADE = (" Every call of the plan was made, so nothing is left half-done and nothing needs making again: only the look "
            "afterwards is missing.")
UNDO_AGAIN = " To finish going back, run the same tw-s3 undo again; it says so when everything is back already."
LAST_UNCLEAR = (" It was the plan's last call: if planning again says it is already so, already gone, or finds nothing to do, "
                "it was made and all is done.")
REPLICATION_OPS = ("PutBucketReplication", "DeleteBucketReplication", "CreateJob")


@dataclass
class ApplyResult:
    """What an apply did: each call, what still differs after reading back, and where its undo note is."""
    bucket: str
    region: str
    status: str                      # done | differs | refused | failed
    message: str = ""
    calls: list[dict[str, Any]] = field(default_factory=list)
    differences: list[dict[str, Any]] = field(default_factory=list)
    plan_checksum: str = ""
    not_made: list[str] = field(default_factory=list)   # planned calls never made, after a failure
    undo_file: str = ""              # the undo note (undo.py): what was made and how to go back; "" when nothing was
    support: dict[str, str] | None = None   # the refused call's request ID and time, for a support case (trouble.support)
    kind: str = ""                   # which answer it is, where the pages say it in words of their own (answer_words.py); not in to_dict

    @property
    def ok(self) -> bool:
        """Everything was made and read back as planned."""
        return self.status == "done"

    def to_dict(self) -> dict[str, Any]:
        """The result for --json and the service. What is empty is left out."""
        doc = {"bucket": self.bucket, "region": self.region, "status": self.status, "message": self.message,
               "calls": self.calls, "differences": self.differences, "plan_checksum": self.plan_checksum}
        if self.not_made:
            doc["not_made"] = self.not_made
        if self.undo_file:
            doc["undo_file"] = self.undo_file
        return TR.with_support(doc, self.support)


def _location(client: Any, bucket: str, account_id: str) -> str:
    return region_in(client.get_bucket_location(Bucket=bucket, ExpectedBucketOwner=account_id))


def compliance_lock(plan: Plan) -> bool:
    """The plan sets object lock in compliance mode, which no one can undo."""
    return any(c.operation == "PutObjectLockConfiguration" and
               c.parameters["ObjectLockConfiguration"].get("Rule", {}).get("DefaultRetention", {}).get("Mode") == "COMPLIANCE"
               for c in plan.calls)


def needs_name(plan: Plan) -> bool:
    """Whether the bucket's name must be typed back before this plan is made: it removes something for good, cannot be undone,
    can stop access, or costs money to go back on."""
    if plan.action == "lock":   # object lock on an existing bucket can never be turned off again
        return True
    if compliance_lock(plan) or empties(plan) or removes_for_good(plan):
        return True
    if plan.action == "empty" and plan.calls and not plan.request.get("stop"):
        return True     # the TwEmptying tag alone keeps S3 emptying (check and fix keep the empty rules)
    if plan.action == "backup":
        return plan.request.get("schedule") == "off"
    if plan.action == "cors":
        return cors_needs_name(plan)
    if plan.action == "access-point":
        return AP.needs_name(plan)
    if plan.action == "scan":
        return bool(plan.calls)
    if plan.action == "network":
        return NET.needs_name(plan)
    if plan.action == "replicate":
        return replication_needs_name(plan)
    if plan.action == "tiering":
        return plan.request.get("choice") != "off"   # archived objects cannot be read until restored
    if plan.action == "inventory":
        return False
    if plan.action == "tables":    # delete only
        return TABLES.needs_name(plan)
    # A notification is added beside the others and can be taken out again, so it needs no name.
    return plan.action == "delete" or bool(cold_moves(plan))


def removes_for_good(plan: Plan) -> str:
    """Why the bucket's name is asked when the plan removes earlier versions or files sooner than the bucket's own rules do, or "".
    Read from the calls, whatever the plan is called. Unfinished uploads count in a plan somebody asks for (Clean up, the
    Storage card, tw-s3 change and storage), not in a repair or an adoption. A new bucket has nothing to remove."""
    before = plan.before or {}
    return "" if plan.action == "create" else REMOVALS.why_name(
        before.get("lifecycle"), before.get("versioning", "Enabled"), plan.calls, uploads=plan.action == "change")


def old_versions_go(plan: Plan) -> bool:
    """The plan has S3 start to remove old versions, or remove them sooner than the bucket's own rules do, whatever the
    plan is called (change, storage, adopt, fix, undo). Read from the calls, not from what the plan says it expects. A new
    bucket, and one that never had versioning on, has no old versions."""
    before = plan.before or {}
    return plan.action != "create" and REMOVALS.versions_go(before.get("lifecycle"), before.get("versioning", "Enabled"), plan.calls)


def files_go(plan: Plan) -> bool:
    """The plan has S3 start to delete current files, or delete them sooner than the bucket's own rules do: a shorter
    retention, a folder's own days, a rule put back. Read from the calls, as above. A new bucket has no files."""
    return plan.action != "create" and REMOVALS.files_go((plan.before or {}).get("lifecycle"), plan.calls)


def _move_key(prefix: Any, steps: list[dict[str, Any]]) -> tuple:
    return (prefix or "", tuple((t.get("StorageClass"), t.get("Days")) for t in steps))


def cold_moves(plan: Plan) -> set[tuple]:
    """The plan's new storage class moves that need the name typed back: any move that is not only to
    Intelligent-Tiering (which reads with no fee or restore) and was not already on the bucket. Removing a move,
    or a plan that rewrites the lifecycle for another reason, needs no name."""
    new = {_move_key((r.get("Filter") or {}).get("Prefix"), r["Transitions"])
           for call in plan.calls if call.operation == "PutBucketLifecycleConfiguration"
           for r in call.parameters["LifecycleConfiguration"]["Rules"]
           if r.get("Transitions") and not only_smart([r])}
    had = {_move_key(r.get("prefix"), r["transitions"])
           for r in ((plan.before or {}).get("lifecycle") or {}).values()
           # A rule that is off, or only for some tags or sizes, moves other files: the new move is still new.
           if isinstance(r, dict) and r.get("transitions") and r.get("prefix") is not None
           and r.get("status", "Enabled") == "Enabled"}
    return new - had


def _stopped(run: Any, tail: str, then: str = "plan again", reason: str | None = None) -> str:
    """Why a run of calls stopped, in plain words (trouble.stopped); reason: plainer words than the code's, when known."""
    return TR.stopped(run.failed, run.code, tail, any(e["ok"] and not e.get("skipped") for e in run.entries), then,
                      reason or "", run.unknown)


def _owner_unknown(e: BaseException, code: str, what: str) -> str:
    """The refusal when the owner check failed: the real cause in plain words when it is the sign-in
    (run out, missing, the role switch refused) or the network, else what AWS said, in plain words."""
    words = TR.sign_in_trouble(e)
    if words and not region_off(e):
        return f"Could not confirm who owns {what}. {words} Nothing was changed."
    # AWS busy or slow, a missing permission, a region refusing: say so too.
    return f"Could not confirm who owns {what}. {TR.why(e)} Nothing was changed."


def apply_plan(plan: Plan, client: Any, account_id: str, resume: bool = False,
               sleep: Callable[[float], None] = time.sleep,
               on_call: Callable[[dict[str, Any]], None] | None = None,
               confirm: str | None = None, kms_for=None, settings=None, target_for=None,
               undo_dir: str | Path | None = None, file_time: int | None = None,
               goes_on: UNDO.Stopped | None = None) -> ApplyResult:
    """client: an S3 client in the plan's region. account_id: the account it is signed in to.

    confirm: for deletion or lifecycle transitions, the bucket name typed back.
    undo_dir: where the undo note goes (default: undo/ in the settings' state folder). Every apply writes one
    before its first change (undo.py); when it cannot, nothing is changed.
    file_time: the time (ns) of the plan file this plan was read from, kept in the note so the file is made once.
    goes_on: the earlier run of this plan that was stopped, to go on from (GOES_ON plans; a new bucket with resume too).
    """
    heard: dict[str, Any] = {}
    noting = TR.Noting(client, heard) if client is not None else None

    def listening(make: Any) -> Any:
        """The same clients, with what AWS says of a refusal kept."""
        return None if make is None else lambda *args: TR.Noting(make(*args), heard)
    return _supported(_apply_plan_noted(plan, noting if noting is not None else client, account_id, resume, sleep, on_call,
                                        confirm, listening(kms_for), settings, listening(target_for), undo_dir, file_time,
                                        goes_on if plan.action in GOES_ON else None),
                      noting)


def _say_why(result: ApplyResult, refusal: DENY.Refusal | None) -> None:
    """When the call a plan stopped on was refused and AWS said why, that reason in place of the code's general words: an
    explicit deny is not fixed by setup."""
    last = result.calls[-1] if result.calls else {}
    if refusal is None or result.status != "failed" or last.get("ok") or last.get("error") not in DENY.CODES:
        return
    result.message = result.message.replace(TR.code_words(last["error"]), DENY.refusal_words(refusal), 1)


def _supported(result: ApplyResult, noting: Any) -> ApplyResult:
    """A result that did not end well keeps the request ID and time of the AWS refusal it stopped on, for a support case;
    the refused call's own row too."""
    last = getattr(noting, "last", None)
    if result.status in ("done", "differs") or not last:
        return result
    code, found = last
    result.support = found
    failed = [c for c in result.calls if isinstance(c, dict) and not c.get("ok") and c.get("error") == code]
    if failed:
        failed[-1]["support"] = dict(found)
    return result


def _apply_plan_noted(plan: Plan, client: Any, account_id: str, resume: bool, sleep: Callable[[float], None],
                      on_call: Callable[[dict[str, Any]], None] | None, confirm: str | None, kms_for, settings,
                      target_for, undo_dir: str | Path | None, file_time: int | None,
                      goes_on: UNDO.Stopped | None = None) -> ApplyResult:
    try:
        filled = plan.with_account(account_id)
    except Exception:
        # A plan that cannot be filled in gets no undo note: _apply_plan meets the same error before any call.
        return _apply_plan(plan, client, account_id, resume, sleep, on_call, confirm, kms_for, settings, target_for)
    folder = undo_dir if undo_dir is not None else UNDO.folder_for((settings or Settings()).state_dir)
    if plan.action == "create" and not resume and not is_express(plan.bucket) and \
            (held := NAMES.held_back(folder, plan.bucket, account_id, plan.region)):
        # Before any call: a name this tool deleted lately from another region.
        return ApplyResult(filled.bucket, filled.region, "refused", f"That name cannot be used here yet: {held}. Nothing was changed.",
                           plan_checksum=filled.checksum)
    alone, claim = UNDO.only_apply(folder, filled.checksum)
    if not alone:
        return ApplyResult(filled.bucket, filled.region, "refused",
                           "This plan is being applied right now by another tw-s3, in a terminal or the service. Nothing "
                           "was made twice; wait for it to end, then look at its result.", plan_checksum=filled.checksum)
    bucket_claim = None
    try:
        first, bucket_claim = UNDO.only_bucket(folder, filled)
        if first is not None:
            return ApplyResult(filled.bucket, filled.region, "refused",
                               f"Another change to {filled.bucket} is being made right now{first}, in a terminal or the console. "
                               "Nothing of this one was made. Wait for the other to end and look at its result, then try again.",
                               plan_checksum=filled.checksum)
        return _noted(plan, filled, folder, client, account_id, resume, sleep, on_call, confirm, kms_for, settings,
                      target_for, file_time, goes_on)
    finally:
        for held in (bucket_claim, claim):
            if held is not None:
                held.release()


def _noted(plan: Plan, filled: Plan, folder: str | Path, client: Any, account_id: str, resume: bool,
           sleep: Callable[[float], None], on_call: Callable[[dict[str, Any]], None] | None, confirm: str | None,
           kms_for, settings, target_for, file_time: int | None = None,
           goes_on: UNDO.Stopped | None = None) -> ApplyResult:
    """The apply with its undo note around it, once no other process is making this plan."""
    prior = goes_on.made if goes_on else frozenset()
    # Asked before this run's own note is there.
    made_it = filled.action == "create" and (goes_on is not None or UNDO.made_bucket(folder, filled.checksum))
    note = UNDO.UndoNote(folder, filled, file_time=file_time, prior=prior)
    try:
        note.start()
    except UNDO.UndoNoteError as e:
        return ApplyResult(filled.bucket, filled.region, "refused",
                           f"Could not write the undo note ({e}) in {note.folder}. Nothing was changed; make room "
                           "or fix the state folder's permissions, then apply again.", plan_checksum=filled.checksum)

    def recorded(entry: dict[str, Any]) -> None:
        note.call(entry)
        if on_call:
            on_call(entry)

    try:
        result = _apply_plan(plan, client, account_id, resume, sleep, recorded, confirm, kms_for, settings,
                             target_for, goes_on, made_it)
        _say_why(result, DENY.heard(client))
    except Exception as e:
        # A call that fails is an entry of the result, so this came between calls: the next one was never sent. The network
        # gone while the tool's role was switched to, say.
        reason = TR.words(e)
        touched = any(x.get("ok") and not x.get("skipped") for x in note.entries)
        message = f"The apply stopped. {reason or 'The tool met a fault of its own.'} " + (
            "Calls listed as made were made, the others never were: look at what is there, then plan again." if touched else
            "Nothing was changed.")
        if reason is None:
            note.finish("stopped", message, cut=False)
            raise
        result = ApplyResult(filled.bucket, filled.region, "failed", message, calls=list(note.entries),
                             plan_checksum=filled.checksum)
    except BaseException as e:
        note.finish("stopped", "Apply stopped part-way: it was interrupted, or the tool met a fault of its own. Calls "
                               "listed as made were made; those not made were never made. Look at what is there, then plan again.")
        rows = note.doc["calls"]
        n, doubt = sum(c.get("made") in ("yes", "skipped") for c in rows), next((c for c in rows if c.get("made") == "unknown"), None)
        under_way = f", and {step_name(doubt['operation'])} was under way" if doubt else ""
        e.said = (f"{n} of {len(rows)} steps were made{under_way}. Run the same command again: "      # type: ignore[attr-defined]
                  "it says where this one stopped, and makes only what is left.")
        raise
    ops = [c.operation for c in filled.calls]
    done = [e.get("operation") for e in result.calls]
    if result.status == "failed" and result.calls and not result.calls[-1].get("ok") and ops[:len(done)] == done:
        result.not_made = ops[len(done):]
    unfinished = result.status == "failed" and not (done == ops and result.calls and result.calls[-1].get("ok"))
    if unfinished and UNDO.is_undo(filled):
        result.message += UNDO_AGAIN
    elif result.status == "failed" and result.calls and done == ops:
        last = result.calls[-1]
        if last.get("ok") and plan.action != "delete":
            result.message += ALL_MADE
        elif perhaps_made(last) and plan.action != "create" and last.get("operation") != "CreateJob":
            result.message += LAST_UNCLEAR
    if goes_on:
        result.message += f" {goes_on.words}" + ("." if result.status == "refused" else "; this run went on from there.")
    result.undo_file = note.finish(result.status, result.message, result.calls or note.entries) or ""
    if result.status in ("done", "differs"):
        AS_FOUND.after_apply(filled, settings or Settings())
    if note.behind:
        result.message += (f" The undo note could not be brought up to date ({note.behind}), so it may not list what was made: "
                           "keep this answer. To go back: " + " ".join(s for s in note.doc["undo"] if "tw-s3 undo " not in s))
    return result


def _name_there(made_it: bool) -> str:
    """What to do when a new bucket's name is there already. Going on is offered only for a bucket this plan made, as it
    replaces the bucket's rules and tags, and S3 then deletes files by the new rules."""
    return ("An earlier apply of this plan made it: apply again with resume to finish it." if made_it else
            "No undo note says that this plan made it. Pick another name and plan again.")


def _apply_plan(plan: Plan, client: Any, account_id: str, resume: bool, sleep: Callable[[float], None],
                on_call: Callable[[dict[str, Any]], None] | None, confirm: str | None, kms_for, settings,
                target_for, goes_on: UNDO.Stopped | None = None, made_it: bool = False) -> ApplyResult:
    """made_it: an undo note says that an earlier apply of this plan made, or may have made, its new bucket."""
    plan = plan.with_account(account_id)
    if settings is not None:
        settings = MARK.as_planned(settings, plan)
    # Tag writes keep the tags AWS itself put on the bucket, and stop when somebody changed the others (systemtags.py).
    client = keep_system_tags(client, (plan.before or {}).get("tags"))
    result = ApplyResult(plan.bucket, plan.region, "failed", plan_checksum=plan.checksum)
    if is_express(plan.bucket) or plan.request.get("kind") == "express":
        return _express(plan, client, result, settings, target_for, confirm, sleep, on_call, resume, goes_on, made_it)
    if any(is_express(str(c.parameters.get("Bucket", ""))) or
           "Bucket" in (c.parameters.get("CreateBucketConfiguration") or {}) for c in plan.calls):
        result.status = "refused"
        result.message = "Directory bucket calls require their own Express plan."
        return result
    if plan.action != "scan" and any(c.service == "guardduty" or "MalwareProtectionPlan" in c.operation
                                     for c in plan.calls):
        result.status, result.message = "refused", "GuardDuty changes require a scan plan."
        return result
    if plan.action != "notify" and any(c.operation == "PutBucketNotificationConfiguration" for c in plan.calls):
        result.status = "refused"
        result.message = "Notification changes require a notification plan."
        return result
    if plan.action != "cors" and any(c.operation in ("PutBucketCors", "DeleteBucketCors") for c in plan.calls):
        result.status = "refused"
        result.message = "CORS changes require a CORS plan."
        return result
    if plan.action == "cors" and any(c.operation not in ("PutBucketCors", "DeleteBucketCors") for c in plan.calls):
        result.status = "refused"
        result.message = "A CORS plan makes only CORS calls."
        return result
    if any((c.operation in REPLICATION_OPS) != (plan.action == "replicate") for c in plan.calls):
        result.status = "refused"
        result.message = ("Replication changes require a replication plan, and a replication plan makes only "
                          "replication calls.")
        return result
    if (plan.action != "access-point" and any(AP.control_ops(c.service, c.operation) for c in plan.calls)) or (
            plan.action == "access-point" and any(c.operation not in AP.PLAN_OPS for c in plan.calls)):
        result.status = "refused"
        result.message = ("Access point changes require an access point plan, and that plan makes only access point "
                          "calls and the bucket's policy and tags.")
        return result
    if plan.action == "network" and any(c.operation not in NET.PLAN_OPS or c.service != "s3" for c in plan.calls):
        result.status = "refused"
        result.message = "A network rule plan makes only the bucket's policy and tag calls."
        return result
    if any((c.operation in LENS.LENS_OPS) != (plan.action == "lens") for c in plan.calls):
        result.status = "refused"
        result.message = "Storage Lens changes require their own plan, and that plan makes only those calls."
        return result
    for action, ops, what in (("tiering", TIERING_OPS, "Archive tier"), ("inventory", INVENTORY_OPS, "Inventory")):
        if any((c.operation in ops) != (plan.action == action) for c in plan.calls):
            result.status = "refused"
            result.message = f"{what} changes require their own plan, and that plan makes only those calls."
            return result
    if (plan.action != "tables" and any(TABLES.tables_call(c) for c in plan.calls)) or \
            (plan.action == "tables" and not TABLES.only_tables_calls(plan)):
        result.status = "refused"
        result.message = ("Table bucket changes require a tables plan, and a tables plan makes only table bucket, "
                          "analytics catalog and key policy calls.")
        return result
    if any((c.service == "backup") != (plan.action == "backup") for c in plan.calls):
        result.status = "refused"
        result.message = "Backup changes require a backup plan, and a backup plan makes only backup calls."
        return result
    if any((c.operation == "DeleteBucket") != (plan.action == "delete") for c in plan.calls) or \
            (plan.action == "delete" and len(plan.calls) != 1):
        result.status = "refused"
        result.message = "Only a delete plan may delete a bucket, and a delete plan makes only that one call."
        return result
    if empties(plan) and plan.action not in ("empty", "fix"):
        result.status = "refused"
        result.message = "Only a plan to empty the bucket may have S3 remove everything in it."
        return result
    if plan.action == "limit" and any(c.operation != "PutBucketTagging" for c in plan.calls):
        result.status = "refused"
        result.message = "A size limit plan only sets the bucket's tags."
        return result
    if plan.action == STOP.ACTION and (why := STOP.problem(plan)):
        result.status = "refused"
        result.message = f"{why} Nothing was changed."
        return result
    if plan.action == "lock" and (not plan.calls or any(c.operation not in LOCK_OPS for c in plan.calls)):
        result.status = "refused"
        result.message = "An object lock plan makes only the lock and tag calls."
        return result
    if plan.action not in ("create", "lock") and any(c.operation == "PutObjectLockConfiguration" for c in plan.calls) \
            and TAG_OBJECT_LOCK not in ((plan.before or {}).get("tags") or {}):
        result.status = "refused"
        result.message = "Only an object lock plan may turn object lock on for an existing bucket."
        return result
    if plan.action != "create" and any(c.operation == "CreateBucket" for c in plan.calls):
        result.status = "refused"
        result.message = "Only a plan for a new bucket may create one."
        return result
    if why := SEALED.problem(plan):     # a plan file is refused when read; this is for a plan handed over in a program
        result.status = "refused"
        result.message = f"This plan's parts do not belong together: {why}. Nothing was changed; make the plan again."
        return result
    try:    # a bucket managed with only its tags: nothing it did not ask for may change
        held = AS_FOUND.problem(plan, AS_FOUND.read_with(client, plan))
    except Exception as e:
        result.status = "refused"
        result.message = TR.with_words(e, "Could not read the bucket's tags, so nothing was changed.")
        return result
    if held:
        result.status = "refused"
        result.message = AS_FOUND.NOT_APPLIED
        return result
    if plan.action == "tables":   # a table bucket is not an S3 bucket: no bucket location to check
        if needs_name(plan) and confirm != plan.bucket:
            result.status = "refused"
            result.message = "This plan needs the name typed back exactly. Nothing was changed."
            return result
        if target_for is None:
            result.status = "refused"
            result.message = "No access to S3 Tables was given. Nothing was changed."
            return result
        return TABLES.apply_tables(plan, target_for, account_id, settings or Settings(), result, on_call)
    try:    # a plan made offline, or by an earlier version, names the region's key by its alias; the bucket never does
        plan = RK.fill(plan, RK.able(settings or Settings(), kms_for))
    except PlanRefused as e:
        result.status = "refused"
        result.message = f"Could not look up the encryption key, so nothing was changed: {e.problems['sensitivity'].rstrip('.')}."
        return result
    except Exception as e:
        result.status = "refused"
        result.message = TR.with_words(e, "Could not look up the encryption key, so nothing was changed.")
        return result
    if plan.action != "create":
        return _apply_existing(plan, client, account_id, result, sleep, on_call, confirm, kms_for, settings, target_for, goes_on)

    if needs_name(plan) and confirm != plan.bucket:
        result.status = "refused"
        why = ("Object lock in compliance mode cannot be undone" if compliance_lock(plan) else
               "Objects moved to Standard-IA or Glacier cost more to read or need a restore")
        result.message = f"{why}: type the bucket name back exactly to make it. Nothing was changed."
        return result
    # The name must be free, or (resume) already ours in the right region.
    try:
        region = _location(client, plan.bucket, account_id)
    except Exception as e:
        code = error_code(e)
        if code != "NoSuchBucket":
            result.status = "refused"
            try:
                owner = NAMES.whose(client, plan.bucket, account_id) if TR.ALIASES.get(code, code) == "AccessDenied" else None
            except Exception:
                # Only to say whose the name is: without it the plain refusal below is given.
                owner = None
            if owner == NAMES.OTHER:
                result.message = ("That bucket name is taken by another AWS account. A bucket name is shared by every AWS "
                                  "account in the world. Nothing was changed; pick another name and plan again.")
            elif owner == NAMES.MINE:
                result.kind = ANSWER.NAME_THERE
                result.message = ("A bucket with this name already exists in this account, and its region could not be read. "
                                  "Nothing was changed; look at it on the Buckets page.")
            else:
                result.message = _owner_unknown(e, code, "a bucket of this name")
            return result
        if resume:
            result.status = "refused"
            result.message = "Resume needs the bucket to exist already; it does not. Apply without resume."
            return result
        exists = False
    else:
        exists = True
        if not resume:
            result.status, result.kind = "refused", ANSWER.NAME_THERE
            result.message = f"A bucket with this name already exists in this account. Nothing was changed. {_name_there(made_it)}"
            return result
        if region != plan.region:
            result.status = "refused"
            result.message = f"The bucket exists in {region}, not in {plan.region} as planned. Nothing was changed."
            return result
        if not made_it:
            result.status, result.kind = "refused", ANSWER.NAME_THERE
            result.message = f"A bucket with this name already exists in this account. Nothing was changed. {_name_there(made_it)}"
            return result

    made, making = _made_before(goes_on), _Making(plan, result, sleep, on_call)
    if not making.call(lambda _call: client, lambda run: _stopped(
            run, "Calls before it were made; fix the cause, then apply again with resume.",
            "apply again (with resume if the bucket is there)",
            NAMES.create_refused(run.code) if run.failed == "CreateBucket" else None),
            skip=lambda call: next(made) or (exists and call.operation == "CreateBucket")):
        return result
    return making.look(lambda: _settled(lambda: describe(client, plan.bucket, account_id), plan.expected, sleep)[1],
                       "The bucket was made but could not be read back.", NOT_AS_PLANNED,
                       "Created, read back and every setting is as planned.")


def _made_before(goes_on: UNDO.Stopped | None) -> Iterator[bool]:
    """For each call of the plan in turn, whether the run that was stopped made it."""
    return (goes_on is not None and i in goes_on.made for i in count())


def _half_way(now: dict[str, Any], plan: Plan) -> bool:
    """Whether every setting is as it was before the plan or as the plan leaves it: what a run that was stopped can have left."""
    before = plan.before or {}
    return all(any(same({k: now.get(k)}, {k: value}) for value in (
        before[k], *(plan.expected[name] for name in (k, f"bucket_{k}") if name in plan.expected))) for k in before)


# S3 shows a new lifecycle or tag set a few seconds after accepting it: a read straight after the change can still
# give the old one.
def _slow_to_show(setting: str) -> bool:
    return setting == "lifecycle" or setting.startswith("tag ")     # each tag is a difference of its own: "tag NAME"


def _settled(read: Callable[[], dict[str, Any]], expected: dict[str, Any],
             sleep: Callable[[float], None], gone: Iterable[str] = ()) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Read back; while only settings S3 is slow to show differ, wait and read again (RETRIES reads at most). gone: the
    tags the plan took away (verify.tags_to_go)."""
    found = read()
    diffs = differences(expected, found, gone)
    for _ in range(RETRIES - 1):
        if not diffs or not all(_slow_to_show(d["setting"]) for d in diffs):
            break
        sleep(1.5)
        try:
            again = read()
        except Exception:
            break  # keep the first answer; a failed re-read says nothing new
        found, diffs = again, differences(expected, again, gone)
    return found, diffs


def _is_gone(client: Any, bucket: str, account_id: str) -> bool:
    try:
        _location(client, bucket, account_id)
    except Exception as e:
        if error_code(e) == "NoSuchBucket":
            return True
        raise
    return False


def _confirm_gone(gone: Callable[[], bool], result: ApplyResult, sleep: Callable[[float], None]) -> ApplyResult:
    """After an accepted delete: "deleted" is said only once S3 no longer shows the bucket (RETRIES looks at most)."""
    result.status = "failed"
    for attempt in range(RETRIES):
        try:
            if gone():
                result.status, result.kind = "done", ANSWER.DELETED
                result.message = "Deleted, and S3 confirms the bucket is gone."
                return result
        except Exception as e:
            result.message = TR.with_words(e, "Deleted, but could not confirm it is gone.")
            return result
        if attempt < RETRIES - 1:
            sleep(1.5)
    result.kind = ANSWER.STILL_THERE
    result.message = "The delete was accepted, but S3 still shows the bucket; check again shortly."
    return result


NOTHING_ELSE = "Nothing else was changed."
FIX_AND_PLAN = "Calls before it were made; fix the cause and plan again."
NOT_AS_PLANNED = "The bucket was read back and these settings are not as planned: {settings}."


@dataclass
class _Making:
    """The one way a plan's changes are made on AWS, in three steps: is it still the same plan (still_so), its calls in
    order (call), and a look at what is there afterwards (look). Every change goes through these, so what is
    checked, and what is said when AWS refuses or gives no answer, is the same for each kind of plan. What differs
    is given by the caller: the reads, and the words.

    still_so and call answer whether to go on. When not, the result says why, and nothing more may be called."""
    plan: Plan
    result: ApplyResult
    sleep: Callable[[float], None]
    on_call: Callable[[dict[str, Any]], None] | None

    def still_so(self, check: Callable[[], None], changed: str | Callable[[Exception], str]) -> bool:
        """check makes the plan again from how things are now and raises when it is another one (plan.check_again), or
        when a read fails. changed: the refusal's words, or how to say them for an error."""
        try:
            check()
        except Exception as e:
            self.result.status = "refused"
            self.result.message = changed(e) if callable(changed) else TR.recheck(e, changed)
            return False
        return True

    def call(self, client_for: Callable[[Call], Any], stopped: str | Callable[[Any], str], *,
             calls: Iterable[Call] | None = None, wait: bool = True, skip: Callable[[Call], bool] | None = None) -> bool:
        """Make the calls (the plan's, unless others are given) and stop at the first that fails. stopped: what is said after
        AWS's reason, or how to say it all for a run. wait: whether to try again while S3 does not show the bucket yet.
        skip: the calls an earlier run made."""
        run = run_calls(self.plan.calls if calls is None else calls, client_for, sleep=self.sleep,
                        retry=_not_ready_yet if wait else None, on_call=self.on_call, skip=skip)
        self.result.calls = run.entries
        if not run.ok:
            self.result.message = stopped(run) if callable(stopped) else _stopped(run, stopped)
        return run.ok

    def look(self, differing: Callable[[], list[dict[str, Any]]], unread: str, differs: str, done: str) -> ApplyResult:
        """differing reads back and gives what is not as planned. unread: said when that read fails; the calls were made, so
        the result stays "failed" and never says done. {settings} in differs is filled with the names."""
        result = self.result
        try:
            result.differences = differing()
        except Exception as e:
            result.message = TR.with_words(e, unread)
            return result
        result.status = "differs" if result.differences else "done"
        result.message = (differs.format(settings=", ".join(d["setting"] for d in result.differences))
                          if result.differences else done)
        return result


# The plans that need more than the bucket's own S3 client, and what is said when the program gave none.
NO_ACCESS = {"backup": "No AWS Backup access was given. Nothing was changed.",
             "replicate": "No access to the destination or to S3 Batch Operations was given. Nothing was changed.",
             "lens": "No access to S3 Storage Lens was given. Nothing was changed.",
             "access-point": "No access to S3 Control was given. Nothing was changed."}

DONE_TEXT = {"change": "Changed", "adopt": "Adopted", "fix": "Repaired", "empty": "Set", "limit": "Size limit set",
             "stop-managing": "Tidewater no longer manages this bucket. The bucket and its files are still in AWS"}


def _apply_existing(plan: Plan, client: Any, account_id: str, result: ApplyResult,
                    sleep: Callable[[float], None], on_call: Callable[[dict[str, Any]], None] | None,
                    confirm: str | None, kms_for, settings, target_for,
                    goes_on: UNDO.Stopped | None = None) -> ApplyResult:
    if needs_name(plan) and confirm != plan.bucket:
        result.status = "refused"
        result.message = "This plan needs the bucket name typed back exactly. Nothing was changed."
        if not empties(plan):
            result.message = removes_for_good(plan) or result.message
        return result
    try:
        region = _location(client, plan.bucket, account_id)
    except Exception as e:
        result.status = "refused"
        code = error_code(e)
        result.message = ("The bucket is not there any more. Nothing was changed." if code == "NoSuchBucket" else
                          _owner_unknown(e, code, "the bucket"))
        return result
    if region != plan.region:
        result.status = "refused"
        result.message = f"The bucket is in {region}, not in {plan.region} as planned. Nothing was changed."
        return result
    if denied := DENY.stops(plan, settings, client, kms_for):
        result.status, result.message = "refused", denied
        return result
    if target_for is None and plan.action in NO_ACCESS:
        result.status = "refused"
        result.message = NO_ACCESS[plan.action]
        return result
    # These three make their plan's calls themselves. AWS Backup's and S3 Tables' answers hold an id the next call needs;
    # a scan plan is read back by making it again, where nothing may be left to do.
    if plan.action == "backup":
        return apply_backup(plan, client, target_for("backup", region), account_id, settings or Settings(),
                            result, on_call)
    if plan.action == "replicate":
        return _apply_replication(plan, client, account_id, result, sleep, on_call, settings or Settings(), region,
                                  target_for)
    if plan.action in ("tiering", "inventory"):
        return _apply_tiering_or_inventory(plan, client, account_id, result, sleep, on_call, settings or Settings(),
                                           region)
    if plan.action == "cors":
        return _apply_cors(plan, client, account_id, result, sleep, on_call, settings or Settings(), region)
    if plan.action == "metrics":
        return _apply_metrics(plan, client, account_id, result, sleep, on_call, settings or Settings())
    if plan.action == "lens":
        return _apply_lens(plan, client, account_id, result, sleep, on_call, settings or Settings(), target_for)
    if plan.action == "scan":
        from .malware import apply_scan
        return apply_scan(plan, client, target_for, account_id, settings or Settings(), result, sleep, on_call)
    if plan.action == "network":
        return _apply_network(plan, client, account_id, result, sleep, on_call, settings or Settings(), region)
    if plan.action == "access-point":
        return _apply_access_point(plan, client, account_id, result, sleep, on_call, settings or Settings(),
                                   region, target_for)
    if plan.action == "notify":
        return _apply_notify(plan, client, account_id, result, sleep, on_call, settings or Settings(), region, target_for)
    making = _Making(plan, result, sleep, on_call)
    try:
        now = ({"tags": bucket_tags(client, plan.bucket, account_id)} if plan.action == "delete"
               else describe(client, plan.bucket, account_id))
        marks = (settings or Settings()).marks
        # An adoption is how a bucket gets the mark. A run this one goes on from had it, and may have taken it off (stop managing).
        ours = plan.action == "adopt" or goes_on is not None or now["tags"].get(TAG_MANAGED_BY) in marks or (
            plan.action == "delete" and half_made(client, account_id, settings or Settings(), plan.bucket, region, now["tags"]))
        if plan.action == "lock" and "object_lock" not in now:
            # describe reads the lock only for buckets the tool made with one; a lock plan must know it is still off.
            now["object_lock"] = read_lock(client, plan.bucket, account_id)
    except Exception as e:
        result.message = TR.with_words(e,
            "Could not read the bucket's settings. Nothing was changed.")
        return result
    # MFA delete on the bucket now: a plan made before it was turned on, or one whose calls would delete versions
    # or change versioning, needs the root MFA step and cannot be made by this role (mfa_delete.py).
    if (mfa_problems := MFA.problems(plan.calls, now)):
        result.status = "refused"
        result.message = MFA.apply_message(mfa_problems)
        return result
    before = plan.before or {}
    kms = None

    def grants_still_so() -> None:
        nonlocal kms
        if plan.action in ("grant", "revoke"):
            grant, extra = request_grants(plan.request)
            check_again(access_plan(account_id, settings or Settings(), plan.bucket, plan.region, now, grant,
                                    plan.action == "revoke", kms_for, extra), plan, before=False)      # how it was is compared below
            if "kms" in now or "key_policy" in now:
                kms = kms_for(plan.region)
        else:
            for grant in grants(plan.expected.get("tags", {})):
                grant.validate(account_id, settings or Settings())

    if not making.still_so(grants_still_so,
                           "Access or key grants could not be confirmed: the bucket changed after the plan was made, or a read "
                           "failed. Nothing was changed; check the settings and make a new plan."):
        return result
    # A lock plan never sets a lock over one that is on; one that only records the lock S3 has on is checked by before.
    if goes_on and not _half_way(now, plan):
        result.status = "refused"
        result.message = ("The bucket's settings were changed since that run was stopped, by something else. Nothing was changed; "
                          "make the plan again, which then holds only what is left, and review it.")
        return result
    if not goes_on and not same({k: now.get(k) for k in before}, before) or (
            plan.action == "lock" and now.get("object_lock")
            and any(c.operation == "PutObjectLockConfiguration" for c in plan.calls)):
        result.status = "refused"
        result.message = ("The bucket's settings changed after the plan was made. Nothing was changed; "
                          "make the plan again and review it.")
        return result
    # A plan file's checksum is no signature (sealed.py), so these two are asked of the bucket and not of the file.
    if not isinstance(before.get("tags"), dict):
        result.status, result.kind = "refused", ANSWER.NO_BEFORE
        result.message = ("The plan does not say how the bucket was before, so it can't be compared with the bucket now. Nothing was "
                          "changed; make the plan again and review it.")
        return result
    if not ours:
        result.status, result.kind = "refused", ANSWER.NOT_MANAGED
        result.message = ("This tool does not manage the bucket (no ManagedBy tag with its value). Nothing was changed; adopt the "
                          "bucket first, then plan again.")
        return result
    if plan.action == "delete":
        try:
            held = not_empty(client, plan.bucket, account_id, now["tags"])
        except Exception as e:
            result.message = TR.with_words(e,
                "Could not confirm the bucket is empty. Nothing was changed.")
            return result
        if held:
            result.status = "refused"
            result.message = (f"The bucket is not empty: {held[0]}. Nothing was changed; the tool never deletes objects. "
                              f"What to do first: {held[1]}.")
            return result
        if target_for is not None:      # something may have begun to use it since the plan
            use = USE.look(target_for, region, account_id, settings or Settings(), plan.bucket, now["tags"])
            if use.first:
                result.status = "refused"
                result.message = f"The bucket is still in use, so nothing was changed. End that first: {use.words()}."
                return result
    if any(map(ACL.switches_off, plan.calls)) and (
            in_the_way := ACL.in_the_way(ACL.read_acl(client, plan.bucket, account_id, now))):
        # S3 would refuse that one call, after others were made.
        result.status = "refused"
        result.message = (f"S3 does not switch ACLs off while the bucket's own ACL gives access to others: {in_the_way}. Nothing was "
                          "changed. Remove that access (S3 console, the bucket's Permissions tab, Access control list), then apply "
                          "this plan again.")
        return result

    def delete_stopped(run: Any) -> str:
        why = ("something was written to the bucket meanwhile, and the tool never deletes objects"
               if run.code == "BucketNotEmpty" else "fix the cause and plan again")
        return _stopped(run, f"Nothing was changed: {why}.")

    made = _made_before(goes_on)
    if not making.call(lambda c: kms if c.service == "kms" else client,
                       delete_stopped if plan.action == "delete" else FIX_AND_PLAN, skip=lambda _call: next(made)):
        return result
    if plan.action == "delete":
        return _confirm_gone(lambda: _is_gone(client, plan.bucket, account_id), result, sleep)

    def read_now() -> dict[str, Any]:
        found = describe(client, plan.bucket, account_id)
        if "kms" in before:
            entries = key_state(kms, before["kms"]["key"], plan.bucket)["entries"]
            found["kms_grants"] = sorted(entries.values(), key=lambda x: x["Name"])
        if "key_policy" in plan.expected:
            found["key_policy"] = normal_statements(
                key_policy_state(kms, before["encryption"]["kms_key"], plan.bucket)["mine"])
        return found

    did = DONE_TEXT.get(plan.action, "Done")
    if plan.action in ("grant", "revoke"):      # the done card: which bucket it was for
        did = f"Access {'given' if plan.action == 'grant' else 'removed'} on the bucket {plan.bucket}"
    done = (f"{did}." if plan.action == STOP.ACTION else
            f"{did}, read back and every setting is as planned." if plan.calls else
            "Nothing needed changing; read back and every setting is as planned.")
    if plan.action == "empty" and empties(plan):
        done += " S3 now empties the bucket over the next few days; delete it once it is empty."
    return making.look(lambda: _settled(read_now, plan.expected, sleep, tags_to_go(plan))[1],
                       "The calls were made but the bucket could not be read back.", NOT_AS_PLANNED, done)


def _apply_notify(plan: Plan, client: Any, account_id: str, result: ApplyResult, sleep: Callable[[float], None],
                  on_call: Callable[[dict[str, Any]], None] | None, settings: Settings, region: str, target_for) -> ApplyResult:
    """Notifications. Their destination must allow them too, so a refusal is told in words of its own."""
    making = _Making(plan, result, sleep, on_call)

    def stopped(run: Any) -> str:
        if perhaps_made(run.entries[-1]):
            return _stopped(run, "")
        why = (NOT_ALLOWED_WORDS if run.code == "InvalidArgument" else
               TR.trouble_words(run.code) or "Check destination permissions and plan again.")
        return f"Notification update failed. {why} Nothing was changed."

    if not (making.still_so(lambda: check_again(notification_plan(client, target_for, account_id, settings, plan.bucket, region,
                                                                  **plan.request), plan),
                            "Bucket or destination could not be confirmed. Make a new notification plan.")
            and making.call(lambda _call: client, stopped, wait=False)):
        return result
    return making.look(lambda: differences(plan.expected, {"notifications": notifications(client, plan.bucket, account_id)}),
                       "Could not read notifications back.", "Notifications differ from plan.", "Notifications verified.")


def _apply_cors(plan: Plan, client: Any, account_id: str, result: ApplyResult, sleep: Callable[[float], None],
                on_call: Callable[[dict[str, Any]], None] | None, settings: Settings, region: str) -> ApplyResult:
    """The bucket's CORS rules."""
    making = _Making(plan, result, sleep, on_call)
    if not (making.still_so(lambda: check_again(cors_plan(client, account_id, settings, plan.bucket, region, plan.request["shape"],
                                                          list(plan.request["origins"])), plan),
                            "The bucket's CORS rules or settings changed after the plan was made. "
                            "Nothing was changed; make the plan again and review it.")
            and making.call(lambda _call: client, NOTHING_ELSE)):
        return result
    return making.look(lambda: differences(plan.expected, {"cors": cors_rules(client, plan.bucket, account_id)}),
                       "The call was made but CORS could not be read back.",
                       "Read back, and the CORS rules are not as planned.",
                       "CORS read back and as planned." if plan.calls else "Nothing needed changing.")


def _apply_network(plan: Plan, client: Any, account_id: str, result: ApplyResult, sleep: Callable[[float], None],
                   on_call: Callable[[dict[str, Any]], None] | None, settings: Settings, region: str) -> ApplyResult:
    """Network-only access. Making the plan again asks about outside accounts too, as when it was made (network.network_plan)."""
    making = _Making(plan, result, sleep, on_call)

    def changed(e: Exception) -> str:
        if isinstance(e, PlanRefused):       # the plan cannot be made now: its own reason, never "changed"
            return f"Nothing was changed. This plan cannot be made now: {'; '.join(e.problems.values()).rstrip('.')}."
        return TR.recheck(e, "The bucket's policy, tags or settings changed after the plan was made. "
                             "Nothing was changed; make the plan again and review it.")

    if not (making.still_so(lambda: check_again(NET.network_plan(client, account_id, settings, plan.bucket, region, plan.request),
                                                plan), changed)
            and making.call(lambda _call: client, FIX_AND_PLAN)):
        return result
    return making.look(lambda: differences(plan.expected, describe(client, plan.bucket, account_id)),
                       "The calls were made but the bucket could not be read back.",
                       "Read back, and the network rule is not as planned.",
                       "Network rule read back and as planned." if plan.calls else "Nothing needed changing.")


def _apply_replication(plan: Plan, client: Any, account_id: str, result: ApplyResult, sleep: Callable[[float], None],
                       on_call: Callable[[dict[str, Any]], None] | None, settings: Settings,
                       region: str, target_for: Callable[[str, str], Any]) -> ApplyResult:
    """Set the rule and read it back, then start the one-time copy job if the plan has one (S3 runs it)."""
    making, r = _Making(plan, result, sleep, on_call), plan.request
    rule_calls = tuple(c for c in plan.calls if c.service == "s3")
    if not (making.still_so(lambda: check_again(replication_plan(
                lambda reg: target_for("s3", reg), client, account_id, settings, plan.bucket, region, r["destination"], r["folder"],
                r["account"], r["storage_class"], r["deletes"], r["existing"], None, lambda: target_for("s3control", region)), plan),
                            "The bucket, its destination or its replication rules changed after the plan was made, "
                            "or could not be read. Nothing was changed; make the plan again and review it.")
            and making.call(lambda _call: client, NOTHING_ELSE, calls=rule_calls)):
        return result
    done = (("Replication is off, read back." if plan.expected["replication"] is None else
             "Replication set, read back and as planned.") if rule_calls else "Rule already as planned.")
    making.look(lambda: differences(plan.expected, {
                    "replication": replication_summary(replication(client, plan.bucket, account_id))}),
                "The call was made but replication could not be read back.",
                "Read back, and replication is not as planned. The one-time copy was not started.", done)
    job = next((c for c in plan.calls if c.operation == "CreateJob"), None)
    if result.status == "done" and job is not None:
        _start_copy(plan, job, target_for, region, result, on_call)
    return result


def _start_copy(plan: Plan, job: Call, target_for: Callable[[str, str], Any], region: str, result: ApplyResult,
                on_call: Callable[[dict[str, Any]], None] | None) -> None:
    """Start the one-time copy, once the rule was read back as planned. Apart from _Making.call: the job's id is in AWS's
    answer, which is kept, and when this fails the rule stays as made."""
    def told(entry: dict[str, Any]) -> None:
        result.calls.append(entry)
        if on_call:
            on_call(entry)
    try:
        answer = target_for("s3control", region).create_job(**job.parameters)
    except Exception as e:
        result.status = "failed"
        told({"operation": "CreateJob", "ok": False, "error": error_code(e)})
        result.message = (("Replication is set and read back. The one-time copy may or may not have started: AWS "
                           f"gave no clear answer. Look first (tw-s3 copy-jobs {plan.bucket}, or S3 Batch Operations "
                           "in the S3 console) before planning the copy again.") if unclear(error_code(e)) else
                          TR.with_words(e, "Replication is set and read back, but the one-time copy did not start. "
                                           "Plan again with the copy to retry."))
        return
    told({"operation": "CreateJob", "ok": True, "job_id": answer.get("JobId")})
    result.message += f" One-time copy started by S3 (Batch Operations job {answer.get('JobId')})."


def _apply_lens(plan: Plan, client: Any, account_id: str, result: ApplyResult, sleep: Callable[[float], None],
                on_call: Callable[[dict[str, Any]], None] | None, settings: Settings, target_for) -> ApplyResult:
    """Storage Lens's free daily report: one call, through S3 Control."""
    control, making = target_for("s3control", plan.region), _Making(plan, result, sleep, on_call)

    def check() -> None:
        now = LENS.plan_lens(control, client, account_id, settings, bool(plan.request.get("on")))
        if not same([now.bucket, now.region], [plan.bucket, plan.region]):
            raise ValueError("plan changed")
        check_again(now, plan)

    if not (making.still_so(check, "Storage Lens or the log bucket changed after the plan was made. Nothing was changed; "
                                   "make the plan again and review it.")
            and making.call(lambda _call: control, NOTHING_ELSE, wait=False)):
        return result
    return making.look(lambda: differences(plan.expected, LENS.read_back(control, plan)), "Could not read Storage Lens back.",
                       "Storage Lens differs from the plan.", "Storage Lens verified.")


def _apply_access_point(plan: Plan, client: Any, account_id: str, result: ApplyResult, sleep: Callable[[float], None],
                        on_call: Callable[[dict[str, Any]], None] | None, settings: Settings,
                        region: str, target_for) -> ApplyResult:
    """Access points: the point's calls go through S3 Control, the bucket's through S3; both are read back."""
    control, making = target_for("s3control", region), _Making(plan, result, sleep, on_call)
    if not (making.still_so(lambda: check_again(AP.access_point_plan(control, client, account_id, settings, plan.bucket, region,
                                                                     plan.request), plan),
                            "The access point or the bucket changed after the plan was made. Nothing was changed; make "
                            "the plan again and review it.")
            and making.call(lambda call: control if call.service == "s3control" else client,
                            "Calls before it were made; make the plan again to finish.", wait=False)):
        return result
    return making.look(lambda: differences(plan.expected, AP.read_back(control, client, plan)),
                       "The calls were made but could not be read back.",
                       "Read back, and the access point is not as planned.",
                       f"Access point of the bucket {plan.bucket} read back and as planned.")


def _apply_tiering_or_inventory(plan: Plan, client: Any, account_id: str, result: ApplyResult, sleep: Callable[[float], None],
                                on_call: Callable[[dict[str, Any]], None] | None, settings: Settings,
                                region: str) -> ApplyResult:
    """The archive tiers, or the inventory report."""
    making, r = _Making(plan, result, sleep, on_call), plan.request
    tiers = plan.action == "tiering"
    what, read_back = ("archive tiers", tiering_read_back) if tiers else ("inventory report", inventory_read_back)

    def check() -> None:
        check_again(tiering_plan(client, account_id, settings, plan.bucket, region, r["choice"], r.get("folder") or "",
                                 r.get("archive_days"), r.get("deep_days")) if tiers else
                    inventory_plan(client, account_id, settings, plan.bucket, region, r["frequency"],
                                   r.get("versions") or "current"), plan)

    if not (making.still_so(check, f"The bucket's {what} or the settings changed after the plan was made. "
                                   "Nothing was changed; make the plan again and review it.")
            and making.call(lambda _call: client, NOTHING_ELSE)):
        return result
    return making.look(lambda: differences(plan.expected, read_back(client, plan, account_id)),
                       f"The call was made but the {what} could not be read back.",
                       f"Read back, and the {what} are not as planned.",
                       f"The {what} read back as planned." if plan.calls else "Nothing needed changing.")


def _apply_metrics(plan: Plan, client: Any, account_id: str, result: ApplyResult, sleep: Callable[[float], None],
                   on_call: Callable[[dict[str, Any]], None] | None, settings: Settings) -> ApplyResult:
    """Request metrics. The check before it is its own, not _Making.still_so: it asks for the one call this tool makes, the
    bucket's mark and the metrics as they are, each with its own answer. Asked again here, not only when the plan was made:
    the setup file's role may switch request metrics on any bucket of the account, so a plan file made by hand, or a bucket
    whose tag went since, is stopped by this alone."""
    want, before = bool(plan.expected.get("request_metrics")), bool((plan.before or {}).get("request_metrics"))
    made = metrics_calls(plan.bucket, account_id, want, before)
    if [(c.service, c.operation, c.parameters) for c in plan.calls] != \
            [(c.service, c.operation, c.parameters) for c in made]:     # another Id, a filter, or more than one call
        result.status = "refused"
        result.message = ("This plan does not hold the one call that turns this tool's own request metrics on or off. "
                          "Nothing was changed; plan again.")
        return result
    try:
        tags = bucket_tags(client, plan.bucket, account_id)
    except Exception as e:
        result.message = TR.with_words(e, "Could not read the bucket's tags. Nothing was changed.")
        return result
    if tags.get(TAG_MANAGED_BY) not in settings.marks:
        result.status, result.kind = "refused", ANSWER.NOT_MANAGED
        result.message = ("This tool does not manage the bucket (no ManagedBy tag with its value), so it does not "
                          "change its request metrics. Nothing was changed; adopt the bucket first, then plan again.")
        return result
    try:
        if request_metrics_on(client, plan.bucket, account_id) != (plan.before or {}).get("request_metrics"):
            result.status = "refused"
            result.message = "Request metrics were changed after the plan was made. Nothing was changed; plan again."
            return result
    except Exception as e:
        result.message = TR.with_words(e,
            "Could not read the bucket's request metrics. Nothing was changed.")
        return result
    making = _Making(plan, result, sleep, on_call)
    if not making.call(lambda _call: client, lambda run: (
            ("The tool may not change request metrics on this bucket yet. An admin runs the "
             "tool's setup again, which allows them on every bucket it manages. Nothing was changed.")
            if run.code == "AccessDenied" and DENY.heard(client) is None else _stopped(run, NOTHING_ELSE))):
        return result
    return making.look(lambda: differences({"request_metrics": want},
                                           {"request_metrics": request_metrics_on(client, plan.bucket, account_id)}),
                       "The call was made but could not be read back.", "Read back, and request metrics are not as planned.",
                       f"Request metrics are {'on' if want else 'off'}, read back.")


def _not_ready_yet(call: Call, code: str) -> bool:
    """A bucket made a moment ago is sometimes not visible yet: wait and try again (never CreateBucket)."""
    return code in NOT_READY_YET and call.operation != "CreateBucket"


def _express(plan, client, result, settings, target_for, confirm, sleep, on_call, resume=False, goes_on=None, made_it=False):
    """A high-speed (directory) bucket: made or deleted. The check before it is its own, not _Making.still_so: the plan is
    made again from its own request, not from how the bucket is, and every refusal has the one sentence below."""
    from .recipe import BucketRequest, build_plan

    name, region, account = plan.bucket, plan.region, plan.account_id
    result.status = "refused"
    result.message = "Review a fresh Express plan before applying."
    if not target_for or not settings or plan.request.get("kind") != "express":
        return result
    try:
        control = target_for("s3control", region)
        if plan.action == "delete":
            if confirm != name or len(plan.calls) != 1 or plan.calls[0].service != "s3" or \
                    plan.calls[0].operation != "DeleteBucket" or \
                    plan.calls[0].parameters != {"Bucket": name} or not is_express(name):
                return result
            tags = express.read_tags(control, name, region, account)
            if (tags.get("ManagedBy") not in settings.marks and not express._half_made(client, settings, name, account, region, tags)) \
                    or tags != (plan.before or {}).get("tags"):
                return result
        elif plan.action == "create":
            base = name.split("--")[0]
            rebuilt = build_plan(BucketRequest.from_dict(plan.request), MARK.as_it_is(settings, plan.expected["tags"]), account, chosen_name=base,
                                 kind="express", zone=plan.request["zone"], own_tags=plan.expected["tags"])
            if rebuilt.bucket != name or rebuilt.region != region or not same(rebuilt.expected, plan.expected) or \
                    any(a.operation != b.operation or not same(a.parameters, b.parameters) or a.service != "s3"
                        for a, b in zip(plan.calls, rebuilt.calls)) or len(plan.calls) != len(rebuilt.calls):
                return result
            exists = name in express.names(client)
            if exists and not (resume and made_it):
                result.kind = ANSWER.NAME_THERE
                result.message = f"That directory bucket already exists. Nothing was changed. {_name_there(made_it)}"
                return result
            if resume and not exists:
                result.message = "Resume needs the directory bucket to exist already; it does not. Apply without resume."
                return result
        else:
            return result
        made = plan.action == "create" and resume
        result.status = "failed"
        # Resume: the rest of a create is policy, encryption and
        # lifecycle puts, all safe to make again; CreateBucket is skipped.
        earlier = _made_before(goes_on)
        making = _Making(plan, result, sleep, on_call)
        all_made = making.call(lambda _call: client, lambda run: _stopped(
            run, "No further changes made.",
            "apply again (with resume if the bucket is there)" if plan.action == "create" else "plan again"), wait=False,
            skip=lambda call: next(earlier) or (made and call.operation == "CreateBucket"))
        if not all_made and plan.action == "delete" and result.calls[-1]["error"] == "BucketNotEmpty":
            # Nothing was changed, so it is told as a refusal: the console then shows these words, not "did not go through".
            result.status = "refused"
            result.message = ("The bucket still holds files or unfinished uploads, so it was not deleted. Nothing was changed. "
                              "This version cannot empty a high-speed bucket: remove its files first, then plan the delete again.")
            return result
        if not all_made:
            return result
        if plan.action == "delete":
            return _confirm_gone(lambda: name not in express.names(client), result, sleep)
        return making.look(lambda: differences(plan.expected, express.inspect(
                               client, name, express.read_tags(control, name, region, account))),
                           "Could not verify the directory bucket.", "Directory bucket differs from plan.",
                           "Directory bucket verified.")
    except PlanRefused as exc:
        result.message = str(exc)
    except Exception as exc:
        result.message = TR.with_words(exc, "Could not verify the directory bucket.")
    return result
