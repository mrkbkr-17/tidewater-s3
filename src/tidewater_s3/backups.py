"""Backups: an opt-in AWS Backup plan per managed bucket, with its cost shown in the plan.

One AWS Backup plan per bucket, found again by its name (tw-s3- and a hash of the bucket name, as
plan names are at most 50 characters), with one rule (daily, weekly or monthly, kept N days) and
one selection: the bucket, backed up by the backup role `tw-s3 setup --backups` makes. AWS Backup
copies the objects; this tool never reads them. Turning backups off removes the plan; recovery
points already made stay in the vault until their own retention ends (the tool never deletes them).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from typing import Any, Callable

from tidewater_toolkit.apply import method_name
from tidewater_toolkit.aws import RepeatedPage, every_page

from . import archive as ARCH
from . import trouble as TR
from .change import bucket_tags, locate
from .plan import Call, Plan, check_again
from .recipe import PlanRefused, TAG_MANAGED_BY, day_words
from .retries import unclear
from .step_names import step_start
from .transitions import _gb
from .verify import error_code

# Times are UTC; AWS Backup starts within the hour after.
SCHEDULES = {"daily": "cron(0 5 ? * * *)", "weekly": "cron(0 5 ? * SUN *)", "monthly": "cron(0 5 1 * ? *)"}
CHOICES = (*SCHEDULES, "off")
NEW_PLAN = "<new-backup-plan-id>"
SELECTION = "bucket"
MAX_DAYS = 3650


def plan_name(bucket: str) -> str:
    """The AWS Backup plan's name for a bucket. A digest, so that a long bucket name fits."""
    return "tw-s3-" + hashlib.sha256(bucket.encode()).hexdigest()[:16]


def _pages(call: Callable[..., dict[str, Any]], key: str, **args: Any) -> list[dict[str, Any]]:
    again = RepeatedPage("AWS sent the same part of a list twice, so the list may not be complete.")
    return [item for page in every_page(call, repeated=again, **args) for item in page.get(key, [])]


def find(client: Any, bucket: str) -> dict[str, Any] | None:
    """The bucket's backup plan as {id, rules, selections}, or None. Reads settings only."""
    name = plan_name(bucket)
    found = next((p for p in _pages(client.list_backup_plans, "BackupPlansList")
                  if p.get("BackupPlanName") == name and not p.get("DeletionDate")), None)
    if found is None:
        return None
    ident = found["BackupPlanId"]
    body = client.get_backup_plan(BackupPlanId=ident)["BackupPlan"]
    rules = [{"name": r.get("RuleName"), "vault": r.get("TargetBackupVaultName"),
              "schedule": r.get("ScheduleExpression"), "days": (r.get("Lifecycle") or {}).get("DeleteAfterDays")}
             for r in body.get("Rules", [])]
    selections = []
    for item in _pages(client.list_backup_selections, "BackupSelectionsList", BackupPlanId=ident):
        got = client.get_backup_selection(BackupPlanId=ident, SelectionId=item["SelectionId"])["BackupSelection"]
        selections.append({"id": item["SelectionId"], "name": got.get("SelectionName"),
                           "role": got.get("IamRoleArn"), "resources": sorted(got.get("Resources") or [])})
    # Selection order decides which duplicate survives and the exact call sequence.
    selections.sort(key=lambda row: row["id"])
    rules.sort(key=lambda row: json.dumps(row, sort_keys=True))
    return {"id": ident, "rules": rules, "selections": selections}


def summary(found: dict[str, Any] | None) -> dict[str, Any] | None:
    """What a plan expects and read-back compares: the rules and selections without AWS's IDs."""
    if found is None:
        return None
    return {"rules": sorted(found["rules"], key=lambda r: str(r["name"])),
            "selections": sorted(({k: v for k, v in s.items() if k != "id"} for s in found["selections"]),
                                 key=lambda s: str(s["name"]))}


def describe_backup(found: dict[str, Any] | None) -> str:
    """For the bucket page: like "daily, kept 35 days"."""
    if not found:
        return "off"
    by_cron = {v: k for k, v in SCHEDULES.items()}

    def rule_text(r: dict[str, Any]) -> str:
        when = by_cron.get(r.get("schedule"), r.get("schedule")) if r.get("schedule") else "no schedule"
        days = r.get("days")
        # A rule made by hand without a lifecycle keeps its recovery points until someone deletes them.
        kept = (f"kept {day_words(days)}" if isinstance(days, int) and not isinstance(days, bool)
                else "kept until deleted")
        return f"{when}, {kept}"
    return "; ".join(rule_text(r) for r in found["rules"]) or "plan with no rule"


def cost_note(settings: Any, overview: dict[str, Any] | None, days: int) -> str:
    """What the backups cost, estimated from the size last read; says so when the size is not known."""
    from .overview import money, size_text
    price = settings.backup_cents_per_gb_month / 100
    gb = (overview if isinstance(overview, dict) else {}).get("size_gb")
    # A size that is not a finite number of 0 or more (a hand-edited stats file) is unknown, never a figure.
    if isinstance(gb, bool) or not isinstance(gb, (int, float)) or not math.isfinite(gb) or gb < 0:
        estimate = "Bucket size not read yet (see the Overview), so no monthly figure."
    elif gb == 0:
        estimate = ("Its files are all empty (0 bytes), so a copy of them costs next to nothing (Overview size)."
                    if (overview or {}).get("objects") else "Nothing to copy yet: the bucket is empty (Overview size).")
    elif (cold := ARCH.cold_gb(overview)) and gb - cold < 0.0005:
        estimate = "All of its files are archived, so there is nothing to back up now (Overview size)."
    else:
        gb -= cold
        cost = gb * price
        figure = "Less than a cent a month" if 0 < cost < 0.005 else f"About {money(cost)}/month"
        estimate = f"{figure} for one full copy of {size_text(gb)} (Overview size{', without the archived files' if cold else ''})."
    return (f"Cost: backup storage at ${price:.2f}/GB-month list price. {estimate} Changes kept for "
            f"{day_words(days)} add to it; S3 requests made by the backup and restores are charged separately.")


def _resources(arns: list[str]) -> str:
    """A selection's resources for a call's description: bucket names, not a Python list."""
    names = [a.removeprefix("arn:aws:s3:::") if isinstance(a, str) else str(a) for a in arns or []]
    return ", ".join(names) or "nothing"


def plan_backup(aws: Any, account: str, settings: Any, bucket: str, schedule: str, days: Any = None,
                overview: dict[str, Any] | None = None) -> Plan:
    """The plan for a bucket's backups, with the clients taken from aws (backup_plan makes it)."""
    region, s3 = locate(aws.s3, settings, bucket, account)
    return backup_plan(s3, aws.client("backup", region), account, settings, bucket, region,
                       schedule, days, overview)


def _days(schedule: str, days: Any) -> int | None:
    if schedule == "off":
        return None
    # ASCII digits only: int() would also take "٣٥" or "３５", which no one means as days.
    text = str(days).strip() if isinstance(days, (str, int)) and not isinstance(days, bool) else ""
    if not re.fullmatch(r"[0-9]{1,6}", text):
        raise PlanRefused({"days": f"a whole number of days, 1 to {MAX_DAYS}"})
    value = int(text)
    if not 1 <= value <= MAX_DAYS:
        raise PlanRefused({"days": f"a whole number of days, 1 to {MAX_DAYS}"})
    return value


def backup_plan(s3: Any, client: Any, account: str, settings: Any, bucket: str, region: str,
                schedule: str, days: Any = None, overview: dict[str, Any] | None = None) -> Plan:
    """The plan that starts, changes or stops a managed bucket's backups. Reads only; recovery points already made are kept."""
    if schedule not in CHOICES:
        raise PlanRefused({"schedule": f"one of {', '.join(CHOICES)}"})
    days = _days(schedule, days)
    tags = bucket_tags(s3, bucket, account)
    if tags.get(TAG_MANAGED_BY) not in settings.marks:
        raise PlanRefused({"bucket": "backups are for managed buckets; adopt it first"})
    role = settings.backup_role_arn
    if schedule != "off":
        if not role:
            raise PlanRefused({"backup_role_arn": "run tw-s3 setup --backups, then set backup_role_arn"})
        if role.split(":")[4] != account:
            raise PlanRefused({"backup_role_arn": "the backup role must be in the bucket's account"})
        # AWS Backup backs up S3 only with versioning on: with it suspended every backup job would fail.
        status = (s3.get_bucket_versioning(Bucket=bucket, ExpectedBucketOwner=account) or {}).get("Status")
        if status != "Enabled":
            from .protection import versioning_text
            raise PlanRefused({"schedule": f"versioning is {versioning_text(status)}: AWS Backup backs up only "
                                           "buckets with versioning on; run the repair plan first"})
    found = find(client, bucket)
    calls: list[Call] = []
    notes: list[str] = []
    if schedule == "off":
        expected = None
        if found:
            calls += [Call("DeleteBackupSelection", {"BackupPlanId": found["id"], "SelectionId": s["id"]},
                           f"stop backing up {_resources(s['resources'])}", "backup") for s in found["selections"]]
            calls.append(Call("DeleteBackupPlan", {"BackupPlanId": found["id"]}, "remove the backup plan", "backup"))
            notes.append("Recovery points already made stay in the vault until their retention ends; "
                         "the tool never deletes them. Turn backups on again at any time.")
        else:
            notes.append("Backups are already off.")
    else:
        rule = {"RuleName": schedule, "TargetBackupVaultName": settings.backup_vault,
                "ScheduleExpression": SCHEDULES[schedule], "ScheduleExpressionTimezone": "Etc/UTC",
                "StartWindowMinutes": 60, "CompletionWindowMinutes": 10080,
                "Lifecycle": {"DeleteAfterDays": days},
                "RecoveryPointTags": {TAG_MANAGED_BY: settings.managed_by}}
        body = {"BackupPlanName": plan_name(bucket), "Rules": [rule]}
        selection = {"SelectionName": SELECTION, "IamRoleArn": role, "Resources": [f"arn:aws:s3:::{bucket}"]}
        want = {"name": SELECTION, "role": role, "resources": selection["Resources"]}
        expected = {"rules": [{"name": schedule, "vault": settings.backup_vault, "schedule": SCHEDULES[schedule],
                               "days": days}], "selections": [want]}
        if found is None:
            calls.append(Call("CreateBackupPlan", {"BackupPlan": body, "BackupPlanTags": {
                TAG_MANAGED_BY: settings.managed_by, "Bucket": bucket}},
                f"back up {schedule} at 05:00 UTC into vault {settings.backup_vault}, keep {days} days", "backup"))
            calls.append(Call("CreateBackupSelection", {"BackupPlanId": NEW_PLAN, "BackupSelection": selection},
                              "back up this bucket with the backup role", "backup"))
        else:
            if summary(found)["rules"] != expected["rules"]:
                calls.append(Call("UpdateBackupPlan", {"BackupPlanId": found["id"], "BackupPlan": body},
                                  f"back up {schedule} into vault {settings.backup_vault}, keep {days} days", "backup"))
            keep = False
            for s in found["selections"]:
                if not keep and {k: v for k, v in s.items() if k != "id"} == want:
                    keep = True
                    continue
                calls.append(Call("DeleteBackupSelection", {"BackupPlanId": found["id"], "SelectionId": s["id"]},
                                  "remove a selection the tool did not make", "backup"))
            if not keep:
                calls.append(Call("CreateBackupSelection", {"BackupPlanId": found["id"], "BackupSelection": selection},
                                  "back up this bucket with the backup role", "backup"))
        notes.append(cost_note(settings, overview, days))
        notes += ARCH.left_out(overview, tags.get("TwTransitions", ""), bucket, "AWS Backup", "The next backup then takes it.")
        if tiers := ARCH.tiers_gb(overview):
            notes.append(f"{_gb(tiers)} in this bucket is in the archive tiers of Intelligent-Tiering. AWS does not say whether AWS "
                         "Backup takes those files. To be sure, restore them first: that moves them back for good, takes 3 to 12 "
                         "hours and costs nothing.")
        notes.append(f"Restores are made in AWS Backup. The vault {settings.backup_vault} must exist in {region} "
                     "(tw-s3 setup --backups makes it).")
    if not calls:
        notes.append("Nothing to do: backups are already as asked.")
    return Plan(bucket, region, account, {"schedule": schedule, "days": days}, tuple(calls),
                {"backup": expected}, tuple(notes), action="backup", before={"tags": tags, "backup": found})


def apply_backup(plan: Plan, s3: Any, client: Any, account: str, settings: Any, result: Any,
                 on_call: Callable[[dict[str, Any]], None] | None = None) -> Any:
    """Rebuild the plan from what is there now (refused if it changed), make the calls, read back."""
    try:
        rebuilt = backup_plan(s3, client, account, settings, plan.bucket, plan.region, **plan.request)
        check_again(rebuilt, plan)
    except Exception as e:
        result.status = "refused"
        result.message = TR.recheck(e,
            "The bucket or its backup plan changed after the plan was made, or could not be read. "
            "Nothing was changed; make the plan again.")
        return result
    new_id = None
    for call in plan.calls:
        params = call.parameters
        if new_id:
            params = json.loads(json.dumps(params).replace(NEW_PLAN, new_id))
        try:
            answer = getattr(client, method_name(call.operation))(**params)
        except Exception as e:
            entry = {"operation": call.operation, "ok": False, "error": error_code(e)}
            result.calls.append(entry)
            if on_call:
                on_call(entry)
            result.message = (f"{step_start(call.operation)} failed. Calls before it were made; plan again to finish." if len(result.calls) > 1
                              else f"{step_start(call.operation)} failed. Nothing was changed; plan again.")
            result.message = (TR.stopped(call.operation, error_code(e), "", len(result.calls) > 1)
                              if unclear(error_code(e)) else TR.with_words(e, result.message))
            return result
        if call.operation == "CreateBackupPlan":
            new_id = (answer if isinstance(answer, dict) else {}).get("BackupPlanId")
            if not new_id:
                entry = {"operation": call.operation, "ok": True}
                result.calls.append(entry)
                if on_call:
                    on_call(entry)
                result.message = ("AWS Backup made the plan but did not say its id, so this bucket was not added to "
                                  "it. Plan again to finish.")
                return result
        entry = {"operation": call.operation, "ok": True}
        result.calls.append(entry)
        if on_call:
            on_call(entry)
    try:
        now = summary(find(client, plan.bucket))
    except Exception as e:
        result.message = TR.with_words(e,
            "The calls were made but the backup plan could not be read back.")
        return result
    want = plan.expected["backup"]
    if now != want:
        result.status = "differs"
        result.differences = [{"setting": "backup", "expected": want, "found": now}]
        result.message = "Read back, and the backup plan is not as planned."
    else:
        result.status = "done"
        result.message = ("Backups are off, read back." if want is None else
                          "Backups set, read back and as planned.")
    return result
