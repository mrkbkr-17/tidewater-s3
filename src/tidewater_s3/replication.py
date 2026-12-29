"""Replication: copy new objects of a managed bucket to another managed bucket, in this region,
another region or (when a setting allows it) another account. S3 does the copying; the tool never
reads or writes objects.

The tool keeps the bucket's whole replication configuration as one rule (ID tw-s3-replication),
for the bucket or one folder, using the replication role `tw-s3 setup --replication` makes. Delete
markers are not copied unless asked (a delete here then also hides the object in the copy).
Objects already in the bucket are not copied by a rule: with --existing the plan also starts one
S3 Batch Replication job, which S3 runs (charged per object).

Name typed back: turning replication off (copies stop), replacing rules made by hand, and any
copy to another account (the data leaves the account).
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Callable

from . import archive as ARCH
from . import batch_jobs as JOBS
from . import shown as NAMES
from . import who_pays as PAYS
from .acl import acls_on
from .change import bucket_region, locate, possible_name
from .key_health import parts as key_parts
from .page_words import class_name
from .plan import Call, Plan
from .recipe import PlanRefused, TAG_MANAGED_BY
from .region_keys import arn_of
from .transitions import MIN_DAYS, _gb
from .undo import folder_for, last_unclear
from .verify import describe, error_code

RULE_ID = "tw-s3-replication"
STORAGE_CLASSES = ("STANDARD", "STANDARD_IA", "ONEZONE_IA", "INTELLIGENT_TIERING", "GLACIER_IR", "GLACIER",
                   "DEEP_ARCHIVE")
OFF = "off"
SHOWN = 5   # rules named in one line
# S3 Batch Replication list prices (us-east-1): per job and per million objects.
JOB_DOLLARS = 0.25
PER_MILLION_OBJECTS_DOLLARS = 1.00
FOLDER_RE = re.compile(r"[A-Za-z0-9_.=-]+(/[A-Za-z0-9_.=-]+)*/?")
ACCOUNT_RE = re.compile(r"[0-9]{12}")
ROLE_ARN_RE = re.compile(r"arn:aws[a-z-]*:iam::[0-9]{12}:role/[A-Za-z0-9_+=,.@/-]{1,512}")


def replication(client: Any, bucket: str, account: str) -> dict[str, Any] | None:
    """The bucket's replication configuration (Role, Rules) as S3 returns it; None when it has none."""
    try:
        got = client.get_bucket_replication(Bucket=bucket, ExpectedBucketOwner=account)
    except Exception as e:
        if error_code(e) == "ReplicationConfigurationNotFoundError":
            return None
        raise
    return got.get("ReplicationConfiguration")


def summary(config: dict[str, Any] | None) -> dict[str, Any] | None:
    """What a plan expects and read-back compares: the role and each rule's meaning, sorted by ID."""
    if not config:
        return None
    rules = []
    for r in config.get("Rules") or []:
        dest = r.get("Destination") or {}
        flt = r.get("Filter") or {}
        rules.append({
            "id": r.get("ID"), "status": r.get("Status"),
            "folder": flt.get("Prefix", r.get("Prefix", "")) if "And" not in flt and "Tag" not in flt else None,
            "bucket": dest.get("Bucket"), "account": dest.get("Account"),
            "storage_class": dest.get("StorageClass") or "STANDARD",
            # Another account owns its copies only with this; read back so a rule losing it is seen.
            "owner": (dest.get("AccessControlTranslation") or {}).get("Owner"),
            "deletes": (r.get("DeleteMarkerReplication") or {}).get("Status") == "Enabled",
            "kms_key": (dest.get("EncryptionConfiguration") or {}).get("ReplicaKmsKeyID"),
            "kms_objects": ((r.get("SourceSelectionCriteria") or {}).get("SseKmsEncryptedObjects") or {}).get("Status")
            == "Enabled"})
    return {"role": config.get("Role"), "rules": sorted(rules, key=lambda x: str(x["id"]))}


# Not recipe._rule_filter: this gives words for a person, that one gives fields to compare.
def _covers(r: dict[str, Any]) -> str:
    """Which files a rule covers: "" for all of them, else like " (folder raw/, tagged team=sales)"."""
    flt = r.get("Filter") or {}
    both = flt.get("And") or {}
    prefix = both.get("Prefix") or flt.get("Prefix") or r.get("Prefix") or ""
    tags = [*(both.get("Tags") or ()), *([flt["Tag"]] if flt.get("Tag") else [])]
    parts = ([f"{'folder' if prefix.endswith('/') else 'names starting with'} {NAMES.prefix(prefix)}"] if prefix else []) + (
        ["tagged " + NAMES.visible(" and ".join(f"{t.get('Key')}={t.get('Value')}" for t in tags))] if tags else [])
    return f" ({', '.join(parts)})" if parts else ""


def _copies_deletes(r: dict[str, Any]) -> bool:
    """S3's older form of a rule (no Filter) copies delete markers without saying so."""
    if "Filter" not in r and not r.get("DeleteMarkerReplication"):
        return True
    return (r.get("DeleteMarkerReplication") or {}).get("Status") == "Enabled"


def describe_replication(config: dict[str, Any] | None) -> str:
    """For the bucket page: like "to sales-copy (folder raw/), stored as Standard-IA". Of many rules the first SHOWN are
    named, those switched on before the paused ones."""
    rules = sorted((config or {}).get("Rules") or [], key=lambda r: (r.get("Status") != "Enabled", str(r.get("ID"))))
    if not rules:
        return "off"
    parts = []
    for r in rules[:SHOWN]:
        dest = r.get("Destination") or {}
        text = f"to {(dest.get('Bucket') or '?').removeprefix('arn:aws:s3:::')}"
        text += f" in account {dest['Account']}" if dest.get("Account") else ""
        text += _covers(r) + f", stored as {class_name(dest.get('StorageClass') or 'STANDARD')}"
        text += ", deletes too" if _copies_deletes(r) else ""
        text += "" if r.get("Status") == "Enabled" else " (paused)"
        text += "" if r.get("ID") == RULE_ID else " (not made by this tool)"
        parts.append(text)
    text = "; ".join(parts)
    return text if len(rules) <= SHOWN else f"{len(rules)} rules: {text}; and {len(rules) - SHOWN} more"


def replication_details(config: dict[str, Any] | None, bucket: str, kms: bool) -> str:
    """The line under it on the bucket page: what is not copied although there are rules, and where each file's own state
    is. kms: the bucket encrypts new files with a KMS key, which a rule copies only when it says so."""
    rules = (config or {}).get("Rules") or []
    if not rules:
        return "S3 copies new objects to another managed bucket"
    on = [r for r in rules if r.get("Status") == "Enabled"]
    skips = [r for r in on if ((r.get("SourceSelectionCriteria") or {}).get("SseKmsEncryptedObjects") or {}).get("Status")
             != "Enabled"]
    said = []
    if not on:
        said.append("Paused: new files are not copied.")
    elif kms and skips:
        said.append("Files encrypted with a KMS key are not copied" + (
            "" if len(skips) == len(on) else f" by {len(skips)} of {len(on)} rules")
            + ", and this bucket encrypts new files with one: set replication again.")
    if on:
        said.append("S3 copies new files; those already here only when asked to.")
    said.append(f"Which files were copied, wait or failed: tw-s3 files {bucket} --replication")
    return " ".join(said)


def copy_roles(configs: dict[str, dict[str, Any] | None]) -> dict[str, str]:
    """Sample mode: bucket -> "from" when its rules copy it, "to" when another bucket's rules copy to it."""
    ends = {((r.get("Destination") or {}).get("Bucket") or "").removeprefix("arn:aws:s3:::"): "to"
            for c in configs.values() for r in (c or {}).get("Rules") or []}
    return {**ends, **{n: "from" for n, c in configs.items() if (c or {}).get("Rules")}}


def check_folder(folder: str) -> str:
    """The folder to copy, cleaned (one slash at the end, nothing for the whole bucket), or refused."""
    folder = (folder or "").strip().lstrip("/")
    if not folder:
        return ""
    if not FOLDER_RE.fullmatch(folder) or any(p in (".", "..") for p in folder.removesuffix("/").split("/")):
        raise PlanRefused({"folder": "a literal folder path, like raw/2026, without wildcards" + NAMES.folder_not_taken(folder)})
    if len(folder.removesuffix("/")) > 1023:
        raise PlanRefused({"folder": "prefix exceeds 1024 bytes"})
    return folder.removesuffix("/") + "/"


def plan_replication(aws: Any, account: str, settings: Any, bucket: str, destination: str, folder: str = "",
                     dest_account: str = "", storage_class: str = "STANDARD", deletes: bool = False,
                     existing: bool = False, overview: dict[str, Any] | None = None) -> Plan:
    """The plan of tw-s3 replicate: checks the request, finds the bucket, then replication_plan makes the calls. Changes
    nothing."""
    _check_request(destination, dest_account, storage_class, settings, account)
    region, client = locate(aws.s3, settings, bucket, account)
    return replication_plan(aws.s3, client, account, settings, bucket, region, destination, folder,
                            dest_account, storage_class, deletes, existing, overview,
                            jobs_for=lambda: aws.client("s3control", region))


def check_destination(destination: str) -> None:
    """Refuse a destination that can be no bucket's name; the word off is allowed."""
    if not destination:
        raise PlanRefused({"destination": "name the bucket to copy to, or off"})
    if destination != OFF and not possible_name(destination):
        raise PlanRefused({"destination": "a bucket name (3-63 lowercase letters, digits, dots and hyphens)"})


def _check_request(destination: str, dest_account: str, storage_class: str, settings: Any, account: str) -> None:
    check_destination(destination)
    if storage_class not in STORAGE_CLASSES:
        raise PlanRefused({"storage_class": f"one of {', '.join(STORAGE_CLASSES)}"})
    if dest_account and dest_account != account:
        if not ACCOUNT_RE.fullmatch(dest_account):
            raise PlanRefused({"account": "a twelve-digit account number"})
        if dest_account not in settings.replication_accounts:
            raise PlanRefused({"account": "copies to another account need it in the setting replication_accounts"})


def in_this_account(client_for: Any, settings: Any, bucket: str, account: str) -> str:
    """The bucket's region when it is a bucket of this account, else "" (another account's, none, or no clear answer)."""
    try:
        return bucket_region(client_for(settings.default_region), bucket, account)
    except Exception:
        # The docstring: "" when there is no clear answer, and the caller then asks for the account.
        return ""


def _token(*parts: Any) -> str:
    """The same request on the same bucket state gives the same token, so AWS starts the copy job once."""
    return "tw-s3-" + hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:40]


def replication_plan(client_for: Any, client: Any, account: str, settings: Any, bucket: str, region: str,
                     destination: str, folder: str = "", dest_account: str = "", storage_class: str = "STANDARD",
                     deletes: bool = False, existing: bool = False,
                     overview: dict[str, Any] | None = None, jobs_for: Callable[[], Any] | None = None) -> Plan:
    """Also made again at apply from what is there then; apply refuses if it changed. jobs_for: the S3 Batch Operations
    client in the bucket's region, to look at this tool's earlier one-time copies (batch_jobs.py); None: not looked at."""
    _check_request(destination, dest_account, storage_class, settings, account)
    off = destination == OFF
    folder = "" if off else check_folder(folder)
    other = bool(dest_account) and dest_account != account
    dest_account = dest_account if other else ""
    now = describe(client, bucket, account)
    tags = now["tags"]
    if tags.get(TAG_MANAGED_BY) not in settings.marks:
        raise PlanRefused({"bucket": "replication is set only on a managed bucket (adopt it first)"})
    old = replication(client, bucket, account)
    old_summary = summary(old)
    request = {"destination": destination, "folder": folder, "account": dest_account,
               "storage_class": storage_class, "deletes": bool(deletes), "existing": bool(existing)}
    before = {"tags": tags, "replication": old_summary}
    owner = {"Bucket": bucket, "ExpectedBucketOwner": account}
    notes: list[str] = []
    foreign = [r for r in (old or {}).get("Rules") or [] if r.get("ID") != RULE_ID]
    if foreign:
        notes.append(f"Replaces {len(foreign)} replication rule{'' if len(foreign) == 1 else 's'} not made by this tool: "
                     f"{describe_replication({'Rules': foreign})}. The bucket name must be typed back to apply.")
    elif old_summary and any(x["folder"] is None for x in old_summary["rules"]):
        notes.append(f"This tool's rule was narrowed by hand: {describe_replication(old)}. This plan takes that off.")
    calls: list[Call] = []
    if off:
        if existing:
            raise PlanRefused({"existing": "a one-time copy needs replication on"})
        if old:
            calls.append(Call("DeleteBucketReplication", dict(owner), "stop copying new objects"))
            notes.append("New objects are no longer copied. Copies already made stay in the destination; "
                         "the tool never deletes them. The bucket name must be typed back to apply.")
            seen = JOBS.read(jobs_for, account, bucket)
            for d in [d for d in seen["jobs"] if d["status"] in JOBS.BLOCKS][:3]:
                notes.append(f"{d['words']} With replication off, S3 cannot copy the files it has not reached yet and "
                             "marks them FAILED; cancel it in the S3 console (Batch Operations) first if that is not wanted.")
        else:
            notes.append("Replication is already off.")
        return Plan(bucket, region, account, request, tuple(calls), {"replication": None}, tuple(notes),
                    action="replicate", before=before)
    if "object_ownership" in now and acls_on(now["object_ownership"]):
        notes.append("ACLs are on for this bucket, so a file another account uploaded may belong to that account. S3 cannot copy such "
                     "a file and marks it FAILED. Repair the bucket first (tw-s3 check --fix-plan): with ACLs off, every file is this "
                     "account's." + (" The one-time copy stops as a whole once more than half of the files it tried have failed."
                                     if existing else ""))
    if now["versioning"] != "Enabled":
        raise PlanRefused({"bucket": "versioning is off; repair the bucket first (tw-s3 check)"})
    role = settings.replication_role_arn
    if not role:
        raise PlanRefused({"replication_role_arn": "run tw-s3 setup --replication, then set replication_role_arn"})
    if not ROLE_ARN_RE.fullmatch(role):
        raise PlanRefused({"replication_role_arn": "an IAM role ARN, as tw-s3 setup --replication prints it"})
    if role.split(":")[4] != account:
        raise PlanRefused({"replication_role_arn": "the replication role must be in the bucket's account"})
    if destination == bucket:  # bucket names are global: the same name is this bucket in any account
        raise PlanRefused({"destination": "a bucket cannot copy to itself"})
    encryption = now["encryption"]
    # SSE-KMS with the AWS managed key names no key, but S3 still copies its objects only when asked to.
    source_kms = bool(encryption.get("kms_key")) or str(encryption.get("algorithm") or "").startswith("aws:kms")
    kms_key = None
    dest_region = region
    if other:
        if source_kms:
            raise PlanRefused({"account": f"{bucket} encrypts with a KMS key, and copies to another account are not offered yet "
                                          f"for such a bucket: they need a key in account {dest_account} that this account's "
                                          "replication role may use, which the tool cannot check from here. Copy to a managed "
                                          "bucket in this account instead (same KMS key rules)"})
        if here := in_this_account(client_for, settings, destination, account):
            raise PlanRefused({"account": f"{destination} is a bucket in this account ({here}), not in account {dest_account}: "
                                          "leave out the account to copy to it"})
        notes.append(f"The copies go to account {dest_account}, which owns them. Data leaves this account: "
                     "the bucket name must be typed back to apply.")
        notes.append(f"{destination} must have versioning on in account {dest_account}, or S3 refuses the rule or marks the copies "
                     "FAILED (the tool cannot check a bucket in another account).")
        notes.append(f"In account {dest_account}, let this account's replication role write to {destination}: "
                     f"tw-s3 grant {destination} {role} replicate"
                     + (f" --folder {folder}" if folder else "") + ". Until then S3 marks the copies FAILED."
                     + (" Do that before you apply: with every file failing, S3 stops the one-time copy, and its $"
                        f"{JOB_DOLLARS:.2f} is charged all the same." if existing else ""))
        if now.get("object_lock"):
            notes.append(f"The bucket has object lock, so {destination} must have it on too, or S3 marks the "
                         "copies FAILED (the tool cannot check a bucket in another account).")
    else:
        try:
            dest_region, dest_client = locate(client_for, settings, destination, account)
        except PlanRefused as e:   # about the destination, not the bucket the plan is for
            if "another account" in e.problems.get("bucket", ""):   # it may be another account's: say how to ask
                if settings.replication_accounts:
                    raise PlanRefused({"destination": "this account cannot read it: if it is another account's bucket, give "
                                                      "its account with --account; else this sign-in may not read it"}) from e
                raise PlanRefused({"destination": "this account cannot read it: if it is another account's bucket, list "
                                                  "that account in the setting replication_accounts and give it with "
                                                  "--account; else this sign-in may not read it"}) from e
            raise PlanRefused({("destination" if k == "bucket" else k): v for k, v in e.problems.items()}) from e
        dest = describe(dest_client, destination, account)
        if dest["tags"].get(TAG_MANAGED_BY) not in settings.marks:
            raise PlanRefused({"destination": "copies go only to a bucket this tool manages (make or adopt it first)"})
        if dest["versioning"] != "Enabled":
            raise PlanRefused({"destination": "the destination's versioning is off; repair it first"})
        dest_key = dest["encryption"].get("kms_key")
        if source_kms:
            kms_key = arn_of(settings, dest_region, dest_key)     # by its ARN, as the bucket itself
            if not kms_key:
                raise PlanRefused({"destination": "the bucket uses a KMS key, so the destination must too "
                                                  "(make it with a sensitivity that uses KMS)"})
            key_region, key_account = key_parts(kms_key)
            if key_region and key_region != dest_region:
                raise PlanRefused({"destination": f"{destination}'s KMS key is in {key_region}, but S3 encrypts the copies only with "
                                                  f"a key in the destination's own region ({dest_region}); give {destination} a key "
                                                  "there first (its repair plan)"})
            if key_account and key_account != account:
                notes.append(f"{destination}'s KMS key belongs to account {key_account}. Its key policy there must let this "
                             f"account's replication role ({role}) encrypt with it, or S3 marks the copies FAILED (the tool "
                             "cannot read another account's key policy).")
        elif dest_key or str(dest["encryption"].get("algorithm") or "").startswith("aws:kms"):
            notes.append(f"{bucket} encrypts with S3-managed keys, so S3 keeps its copies that way: they are not encrypted with "
                         f"{destination}'s KMS key.")
        if now.get("object_lock") and not dest.get("object_lock"):
            # S3 copies a locked bucket only to a bucket with object lock on.
            raise PlanRefused({"destination": "the bucket has object lock, so the destination must too "
                                              "(turn it on there first: its bucket page, or tw-s3 lock)"})
        before["destination"] = {"region": dest_region, "versioning": dest["versioning"],
                                 "kms_key": dest["encryption"]["kms_key"]}
        notes.append(("Same region" if dest_region == region else f"From {region} to {dest_region}")
                     + f": new objects{' in ' + folder if folder else ''} are copied to {destination} by S3, "
                       "usually within minutes.")
    dest_doc: dict[str, Any] = {"Bucket": f"arn:aws:s3:::{destination}", "StorageClass": storage_class}
    if other:
        dest_doc["Account"] = dest_account
        dest_doc["AccessControlTranslation"] = {"Owner": "Destination"}
    if kms_key:
        dest_doc["EncryptionConfiguration"] = {"ReplicaKmsKeyID": kms_key}
    rule: dict[str, Any] = {"ID": RULE_ID, "Priority": 1, "Status": "Enabled", "Filter": {"Prefix": folder},
                            "DeleteMarkerReplication": {"Status": "Enabled" if deletes else "Disabled"},
                            "Destination": dest_doc}
    if source_kms:
        rule["SourceSelectionCriteria"] = {"SseKmsEncryptedObjects": {"Status": "Enabled"}}
    else:
        notes.append(f"A file uploaded to {bucket} with a KMS key of its own (the bucket's default is S3-managed keys) is not "
                     "copied, and S3 does not mark it FAILED: S3 copies such files only for a bucket whose default is a KMS key. "
                     f"tw-s3 files {bucket} --encryption shows how each file is encrypted.")
    config = {"Role": role, "Rules": [rule]}
    expected = summary(config)
    if old_summary != expected:
        calls.append(Call("PutBucketReplication", {**owner, "ReplicationConfiguration": config},
                          f"copy new objects{' in ' + folder if folder else ''} to {destination}"
                          f" ({storage_class}{', delete markers too' if deletes else ''})"))
    notes.append("Deletes are copied as delete markers, so a deleted object disappears from view in the copy too."
                 if deletes else
                 "Deletes are not copied: an object deleted here stays in the copy.")
    if storage_class in ARCH.COLD:
        notes.append(f"The copies are archived in {ARCH.NAMES[storage_class]}: no one can open one until it is restored there. "
                     f"{ARCH.restore_words({storage_class: 0.0})} Each copy is charged for at least {MIN_DAYS[storage_class]} days.")
    if existing:
        seen = JOBS.read(jobs_for, account, bucket, destination)
        JOBS.refuse_second(seen["jobs"])
        # S3 answers a token it has seen with the job it made then, also one that ended: after one, the token is another.
        ended = [seen["jobs"][0]["job_id"]] if seen["jobs"] else []
        job = {"AccountId": account, "ConfirmationRequired": False, "Operation": {"S3ReplicateObject": {}},
               "Report": {"Enabled": False}, "Priority": 10, "RoleArn": role,
               "ClientRequestToken": _token(bucket, request, old_summary, *ended),
               "Description": JOBS.description(bucket, destination),
               "ManifestGenerator": {"S3JobManifestGenerator": {
                   "ExpectedBucketOwner": account, "SourceBucket": f"arn:aws:s3:::{bucket}",
                   "EnableManifestOutput": False,
                   "Filter": {"EligibleForReplication": True, "ObjectReplicationStatuses": ["NONE", "FAILED"],
                              # S3 cannot copy an archived file, and stops a job once over half of its files failed.
                              "MatchAnyStorageClass": list(ARCH.READABLE),
                              **({"KeyNameConstraint": {"MatchAnyPrefix": [folder]}} if folder else {})}}}}
        calls.append(Call("CreateJob", job, "one-time copy of what is already there (S3 Batch Replication, run by S3)",
                          "s3control"))
        if seen["unread"]:
            notes.append(f"{seen['unread']}. If one to {destination} is still running, a second is charged again; if the same "
                         "copy was asked for before and ended, S3 may answer with that one and copy nothing.")
        elif seen["jobs"] and (again := JOBS.again_words(seen["jobs"][0])):
            notes.append(again)
        if last_unclear(folder_for(settings.state_dir), bucket, account, region, "replicate", "CreateJob"):
            if jobs_for is not None and not seen["unread"] and not seen["jobs"]:
                notes.append("An earlier apply asked for this copy and AWS gave no clear answer. S3 lists no such copy job, so it "
                             "did not start; were it to show up late, this plan's copy is the same one to S3, not a second.")
            elif jobs_for is None or seen["unread"]:
                notes.append("An earlier apply asked for this copy and AWS gave no clear answer, so it may be running "
                             f"already. Look first (tw-s3 copy-jobs {bucket}, or the S3 console under Batch Operations): "
                             "a second job is charged again.")
        objects = (overview or {}).get("objects")
        count = (f"about ${JOB_DOLLARS + objects / 1e6 * PER_MILLION_OBJECTS_DOLLARS:.2f} for {objects:,} objects "
                 "(Overview count)" if isinstance(objects, int) else "objects not counted yet (see the Overview)")
        notes.append(f"One-time copy by S3 Batch Replication: ${JOB_DOLLARS:.2f} per job plus "
                     f"${PER_MILLION_OBJECTS_DOLLARS:.2f} per million objects, {count}. Its progress shows with "
                     f"tw-s3 copy-jobs {bucket}, on the bucket page and in the S3 console under Batch Operations.")
        notes += ARCH.left_out(overview, tags.get("TwTransitions", ""), bucket, "The one-time copy",
                               "That makes a new version, which the rule copies.", folder)
        if tiers := ARCH.tiers_gb(overview):
            notes.append(f"Restore first: {_gb(tiers)} in this bucket is in the archive tiers of Intelligent-Tiering, which the one-time "
                         "copy cannot tell apart. Each of those files fails, and S3 stops the whole copy if more than half of "
                         "the files it tried have failed. A restore moves them back for good, takes 3 to 12 hours and costs nothing. "
                         "Apply this plan after that.")
        types = (overview or {}).get("types")
        if isinstance(types, dict) and types.get("ReducedRedundancyStorage"):
            notes.append("Files in Reduced Redundancy are left out of the one-time copy too, as S3's job cannot name that class. Move "
                         f"them to Standard to have them copied: tw-s3 class {bucket} KEY STANDARD --apply.")
    notes.append(cost_note(settings, overview, other or dest_region != region))
    notes.append(PAYS.copy_words(bucket, PAYS.is_on(client.get_bucket_request_payment, bucket, account), destination,
                                 None if other else PAYS.is_on(dest_client.get_bucket_request_payment, destination, account), dest_account))
    if not calls:
        notes.append("Nothing to do: replication is already as asked.")
    return Plan(bucket, region, account, request, tuple(calls), {"replication": expected}, tuple(notes),
                action="replicate", before=before)


def cost_note(settings: Any, overview: dict[str, Any] | None, crosses: bool) -> str:
    """The cost line of a replication plan. crosses: the copies go to another region, which AWS charges for by GB."""
    text = "Cost: the copies are stored and charged in the destination like any object"
    if crosses:
        per_gb = settings.replication_transfer_cents_per_gb / 100
        text += f", plus data transfer out of the region at ${per_gb:.2f}/GB"
        gb = (overview or {}).get("size_gb")
        if gb is not None:
            cold = ARCH.cold_gb(overview)
            gb = max(gb - cold, 0)
            text += (f" (about ${gb * per_gb:.2f} for the {gb:g} GB there now that is not archived, if all of it is copied)" if cold else
                     f" (about ${gb * per_gb:.2f} for all {gb:g} GB there now, if all of it is copied)")
    return text + "; S3 charges each copy as an upload request."


def replication_needs_name(plan: Plan) -> bool:
    """Turning copies off, copying to another account or replacing hand-made rules: name typed back."""
    before = (plan.before or {}).get("replication") or {}
    return ((plan.request.get("destination") == OFF and bool(plan.calls)) or bool(plan.request.get("account"))
            or any(r["id"] != RULE_ID for r in before.get("rules", [])))
