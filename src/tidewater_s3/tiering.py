"""Intelligent-Tiering archive tiers and inventory reports for a managed bucket.

Archive tiers: S3 Intelligent-Tiering already moves objects between its frequent and infrequent
tiers by itself. Archive Access (after 90 to 730 days without a read) and Deep Archive Access
(after 180 to 730 days) are opt-in, per bucket or per folder, and an archived object cannot be read
until it is restored (hours). They apply only to objects stored in the INTELLIGENT_TIERING class.
The tool keeps one configuration per scope (ID tw-s3-tiering for the whole bucket, tw-s3-tiering-
and a short hash of the folder otherwise). Turning archive tiers on needs the bucket name typed back.

Inventory reports: one daily or weekly inventory per bucket (ID tw-s3-inventory), written as CSV
by S3 to the region's access-log bucket under inventory/ (the bucket `tw-s3 setup --log-buckets`
makes, whose policy lets S3 write there). The tool never reads the reports or any object.

Configurations made by hand are listed and left alone.
"""

from __future__ import annotations

import hashlib
from typing import Any

from . import shown as NAMES
from . import trouble as TR
from . import unread as UNREAD
from .archive import HALF_DAY, HOURS
from .change import bucket_tags, locate
from .grants import policy_statements
from .plan import Call, Plan
from . import transitions as T
from .recipe import PlanRefused, TAG_MANAGED_BY, request_from_tags
from .replication import check_folder
from .verify import error_code

TIERING_ID = "tw-s3-tiering"
INVENTORY_ID = "tw-s3-inventory"
OFF = "off"
TIERING_CHOICES = ("on", OFF)
INVENTORY_CHOICES = ("daily", "weekly", OFF)
VERSIONS = ("current", "all")
ARCHIVE = "ARCHIVE_ACCESS"
DEEP = "DEEP_ARCHIVE_ACCESS"
ARCHIVE_DAYS = (90, 730)
DEEP_DAYS = (180, 730)
TIERING_OPS = ("PutBucketIntelligentTieringConfiguration", "DeleteBucketIntelligentTieringConfiguration")
INVENTORY_OPS = ("PutBucketInventoryConfiguration", "DeleteBucketInventoryConfiguration")
# Inventory: the fields every report carries (fixed, so reports from every bucket line up).
INVENTORY_FIELDS = ("Size", "LastModifiedDate", "StorageClass", "ETag", "IsMultipartUploaded",
                    "ReplicationStatus", "EncryptionStatus", "BucketKeyStatus", "IntelligentTieringAccessTier",
                    "ObjectLockMode", "ObjectLockRetainUntilDate", "ObjectLockLegalHoldStatus", "ChecksumAlgorithm")
INVENTORY_FORMAT = "CSV"
# The statement in the access-log bucket's policy that lets S3 write inventory reports (setup adds it).
INVENTORY_SID = "S3InventoryReports"
# List price (us-east-1): S3 Inventory per million objects listed.
INVENTORY_PER_MILLION_DOLLARS = 0.0025
RUNS_A_MONTH = {"daily": 30, "weekly": 4.35}
SHOWN = 5       # archive configurations named in one line; S3 takes up to 1,000 on a bucket


# ------------------------------------------------------------ reading

def _paged(call: Any, key: str, bucket: str, account: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    token = None
    seen = set()
    while True:
        page = call(Bucket=bucket, ExpectedBucketOwner=account, **({"ContinuationToken": token} if token else {}))
        out += list(page.get(key) or [])
        token = page.get("NextContinuationToken")
        if not page.get("IsTruncated"):
            return out
        if not token or token in seen:
            label = "Inventory" if key == "InventoryConfigurationList" else "archive tier"
            raise PlanRefused({"bucket": f"S3 returned only part of the {label} settings. Try again."})
        seen.add(token)


def tiering_configs(client: Any, bucket: str, account: str) -> list[dict[str, Any]]:
    """The bucket's Intelligent-Tiering configurations as S3 returns them, sorted by ID."""
    found = _paged(client.list_bucket_intelligent_tiering_configurations,
                   "IntelligentTieringConfigurationList", bucket, account)
    return sorted(found, key=lambda c: str(c.get("Id")))


def inventory_configs(client: Any, bucket: str, account: str) -> list[dict[str, Any]]:
    """The bucket's inventory configurations as S3 returns them, sorted by ID."""
    found = _paged(client.list_bucket_inventory_configurations, "InventoryConfigurationList", bucket, account)
    return sorted(found, key=lambda c: str(c.get("Id")))


def _tiering_folder(config: dict[str, Any]) -> str | None:
    flt = config.get("Filter") or {}
    if "Tag" in flt or "And" in flt:
        return None
    return flt.get("Prefix", "")


def _covers(config: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    """The start of the names and the tags a configuration asks for, however S3 nests them (Prefix, Tag or And)."""
    flt = config.get("Filter") or {}
    both = flt.get("And") or {}
    tags = list(both.get("Tags") or []) + ([flt["Tag"]] if flt.get("Tag") else [])
    return str(both.get("Prefix") or flt.get("Prefix") or ""), tags


def tiering_scope(config: dict[str, Any]) -> str:
    """Which files: "whole bucket", "folder raw/", "names starting with raw", "folder raw/, files tagged keep=no"."""
    prefix, tags = _covers(config)
    parts = [f"{'folder' if prefix.endswith('/') else 'names starting with'} {NAMES.prefix(prefix)}"] if prefix else []
    if tags:
        parts.append("files tagged " + NAMES.visible(" and ".join(
            f"{t.get('Key')}={t['Value']}" if t.get("Value") else str(t.get("Key")) for t in tags)))
    return ", ".join(parts) or "whole bucket"


def _made_by(config: dict[str, Any]) -> str:
    """"" for the tool's own, else like " (not made by this tool)". The ID holds the folder, so a filter that no longer
    fits it was changed by hand."""
    ident = str(config.get("Id", ""))
    if not ident.startswith(TIERING_ID):
        return " (not made by this tool)"
    folder = _tiering_folder(config)
    return "" if folder is not None and ident == tiering_id(folder) else " (changed by hand)"


def tiering_words(config: dict[str, Any]) -> str:
    """One configuration: "archive after 90 days, deep archive after 180 days (folder raw/) (paused)"."""
    s = tiering_summary(config) or {}
    tiers = [f"archive after {s['archive_days']} days"] if s.get("archive_days") else []
    tiers += [f"deep archive after {s['deep_days']} days"] if s.get("deep_days") else []
    return (f"{', '.join(tiers) or 'no archive tier'} ({tiering_scope(config)})"
            + ("" if s.get("status") == "Enabled" else " (paused)") + _made_by(config))


def tiering_summary(config: dict[str, Any] | None) -> dict[str, Any] | None:
    """What a plan expects and read-back compares for one configuration."""
    if not config:
        return None
    days = {t.get("AccessTier"): t.get("Days") for t in config.get("Tierings") or []}
    return {"id": config.get("Id"), "folder": _tiering_folder(config), "status": config.get("Status"),
            "archive_days": days.get(ARCHIVE), "deep_days": days.get(DEEP)}


def inventory_summary(config: dict[str, Any] | None) -> dict[str, Any] | None:
    """An inventory report's settings in the short form plans and checks compare; None when there is none."""
    if not config:
        return None
    dest = (config.get("Destination") or {}).get("S3BucketDestination") or {}
    return {"id": config.get("Id"), "enabled": bool(config.get("IsEnabled")),
            "frequency": str((config.get("Schedule") or {}).get("Frequency", "")).lower(),
            "versions": str(config.get("IncludedObjectVersions", "")).lower(),
            "bucket": str(dest.get("Bucket", "")).removeprefix("arn:aws:s3:::"), "account": dest.get("AccountId"),
            "prefix": dest.get("Prefix", ""), "format": dest.get("Format"),
            "fields": sorted(config.get("OptionalFields") or []),
            "folder": (config.get("Filter") or {}).get("Prefix", ""),
            "encryption": sorted(dest.get("Encryption") or {})}


def describe_tiering(configs: list[dict[str, Any]]) -> str:
    """For the bucket page: like "on: archive after 90 days, deep archive after 180 days (folder raw/)".

    Starts "on: " when any configuration is turned on, like the page's other on/off rows (Versioning, Request
    metrics), so a reader (or the console's fresh-install check) sees at once that archive tiers are on; "off" when
    there are none; configurations that are all paused say so each, without "on"."""
    if not configs:
        return "off"
    on = [c for c in configs if c.get("Status") == "Enabled"]
    shown = configs if len(configs) <= SHOWN else (on + [c for c in configs if c not in on])[:SHOWN]
    text = "; ".join(tiering_words(c) for c in shown)
    if len(configs) > SHOWN:
        text = f"{len(configs):,} configurations: {text}; and {len(configs) - SHOWN:,} more"
    return ("on: " if on else "") + text


def tiering_details(configs: list[dict[str, Any]], tags: dict[str, str], region: str) -> str:
    """The line under it: what archived means for a reader, which files it is about, and tiers that do nothing here."""
    if not configs:
        return "S3 archives no Intelligent-Tiering files here; any archived earlier stay so until restored."
    on = [c for c in configs if c.get("Status") == "Enabled"]
    if not on:
        return "Paused: S3 archives no more files. Files archived earlier stay so until restored."
    tiers = {t.get("AccessTier") for c in on for t in c.get("Tierings") or []}
    waits = [f"{name} {hours}" for tier, name, hours in ((ARCHIVE, "archive", HOURS), (DEEP, "deep archive", HALF_DAY))
             if tier in tiers]
    said = ["Counts days without a read. An archived file cannot be read until it is restored"
            + (f" ({', '.join(waits)})" if waits else "") + ".",
            "Only files of 128 KB or more in Intelligent-Tiering are archived."]
    if len(on) < len(configs):
        said.append("A paused one archives nothing.")
    for c in on:
        days = tiering_summary(c) or {}
        if not (days["archive_days"] or days["deep_days"]):
            continue
        try:
            said += _smart_notes(tags, region, _covers(c)[0], days["archive_days"], days["deep_days"])
        except (PlanRefused, ValueError):      # storage moves changed by hand that cannot be read: nothing to say
            break
    said = list(dict.fromkeys(said))
    more = len(said) - SHOWN
    return " ".join(said[:SHOWN]) + (f" And {more} more like this." if more > 0 else "")


def describe_inventory(configs: list[dict[str, Any]]) -> str:
    """For the bucket page: like "daily to s3-access-logs-...-us-east-1/inventory"."""
    parts = []
    for c in configs:
        s = inventory_summary(c) or {}
        target = s.get("bucket") or "destination missing"
        if s.get("prefix"):
            target += "/" + NAMES.visible(s["prefix"])
        frequency = s.get("frequency")
        if frequency not in ("daily", "weekly"):
            frequency = "schedule missing"
        text = f"{frequency} to {target}"
        text += f", {s.get('format') or 'format missing'}, "
        text += {"current": "current versions", "all": "all versions"}.get(s.get("versions"), "versions unknown")
        if s.get("folder"):
            text += f", folder {NAMES.prefix(s['folder'])}"
        if c.get("IsEnabled") is False:
            text += " (paused)"
        elif c.get("IsEnabled") is not True:
            text += " (status unknown)"
        if not s.get("id"):
            text += " (ID missing)"
        elif s["id"] != INVENTORY_ID:
            text += f" ({NAMES.visible(s['id'])}, not made by this tool)"
        parts.append(text)
    return "; ".join(parts) or "off"


def _smart_notes(tags: dict[str, str], region: str, folder: str, archive: int | None, deep: int | None) -> list[str]:
    """Where the bucket's own storage moves (its Storage card) leave archive tiers with nothing to do."""
    req = request_from_tags(tags, region)
    if req is None:
        return []
    where = f"folder {NAMES.prefix(folder)}" if folder else "the bucket"
    scoped = []
    for spec in req.transitions:
        name, steps = T.split(spec)
        prefix = name + "/" if name else ""
        if prefix.startswith(folder) or folder.startswith(prefix):
            scoped.append((prefix, steps))
    if not any(t == "INTELLIGENT_TIERING" for _, steps in scoped for t, _ in steps):
        return [f"The storage moves of {where} put nothing in Intelligent-Tiering (Storage card: "
                + ("; ".join(T.describe_spec(s) for s in req.transitions) or "Standard only")
                + "), so these archive tiers change nothing unless objects are uploaded in Intelligent-Tiering. "
                "Choose Intelligent-Tiering on the Storage card first."]
    out = []
    first = min(d for d in (archive, deep) if d)
    for prefix, steps in scoped:
        tiers = [t for t, _ in steps]
        if "INTELLIGENT_TIERING" in tiers and tiers[-1] != "INTELLIGENT_TIERING":
            later = steps[tiers.index("INTELLIGENT_TIERING") + 1]
            if later[1] <= first:
                out.append(f"{prefix or 'The whole bucket'}: the storage moves take objects out of "
                           f"Intelligent-Tiering to {T.LABELS[later[0]]} after {later[1]} days, before any is "
                           f"{first} days unread, so they are never archived there.")
    return out


def _managed(client: Any, account: str, settings: Any, bucket: str, what: str) -> dict[str, str]:
    tags = bucket_tags(client, bucket, account)
    if tags.get(TAG_MANAGED_BY) not in settings.marks:
        raise PlanRefused({"bucket": f"{what} only on a managed bucket (adopt it first)"})
    return tags


# ------------------------------------------------------------ archive tiers

def tiering_id(folder: str) -> str:
    """The name of the tool's archive-tier rule: one for the whole bucket, one for each folder."""
    if not folder:
        return TIERING_ID
    return f"{TIERING_ID}-{hashlib.sha256(folder.encode()).hexdigest()[:12]}"


def _tiering_request(choice: str, folder: str, archive_days: int | None, deep_days: int | None,
                     settings: Any) -> tuple[str, int | None, int | None]:
    if choice not in TIERING_CHOICES:
        raise PlanRefused({"choice": f"one of {', '.join(TIERING_CHOICES)}"})
    folder = check_folder(folder)
    if choice == OFF:
        return folder, None, None
    if archive_days is None and deep_days is None:
        archive_days, deep_days = settings.tiering_archive_days, settings.tiering_deep_days
    for value, (low, high), key in ((archive_days, ARCHIVE_DAYS, "archive_days"), (deep_days, DEEP_DAYS, "deep_days")):
        if value is not None and (isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high):
            raise PlanRefused({key: f"whole days from {low} to {high}"})
    if archive_days and deep_days and deep_days <= archive_days:
        raise PlanRefused({"deep_days": "deep archive must come after archive (more days)"})
    return folder, archive_days or None, deep_days or None


def plan_tiering(aws: Any, account: str, settings: Any, bucket: str, choice: str, folder: str = "",
                 archive_days: int | None = None, deep_days: int | None = None) -> Plan:
    """The plan to set or remove the archive tiers of a bucket or folder. The bucket's region is found first."""
    _tiering_request(choice, folder, archive_days, deep_days, settings)   # refuse a bad request before AWS
    region, client = locate(aws.s3, settings, bucket, account)
    return tiering_plan(client, account, settings, bucket, region, choice, folder, archive_days, deep_days)


def tiering_plan(client: Any, account: str, settings: Any, bucket: str, region: str, choice: str,
                 folder: str = "", archive_days: int | None = None, deep_days: int | None = None) -> Plan:
    """The same plan when the bucket's region is known. Apply makes it again to see that nothing changed."""
    folder, archive, deep = _tiering_request(choice, folder, archive_days, deep_days, settings)
    tags = _managed(client, account, settings, bucket, "Archive tiers are set")
    old = tiering_configs(client, bucket, account)
    cid = tiering_id(folder)
    mine = next((c for c in old if c.get("Id") == cid), None)
    notes: list[str] = []
    for c in old:
        if c.get("Id") == cid:
            continue
        other = _covers(c)[0]
        if not (other.startswith(folder) or folder.startswith(other)):
            continue
        own = str(c.get("Id", "")).startswith(TIERING_ID)
        if choice == OFF:      # what goes on archiving afterwards, so "off" is not read as more than it is
            if c.get("Status") == "Enabled":
                notes.append(f"Still on afterwards: {tiering_words(c)}. " + (
                    "Turn it off for its own folder." if own else f"It is left as it is ({c.get('Id')})."))
            continue
        if own:
            raise PlanRefused({"folder": "overlaps the archive tiers already set for "
                                         f"{other or 'the whole bucket'}; turn those off first"})
        notes.append(f"An archive configuration made by hand ({c.get('Id')}) also covers some of these objects: "
                     f"{tiering_words(c)}. " + ("S3 uses the earliest tier any of them gives. " if c.get("Status") == "Enabled"
                                              else "It is paused, so it archives nothing now. ")
                     + "It is left as it is.")
    others = list(notes)
    request = {"choice": choice, "folder": folder, "archive_days": archive, "deep_days": deep}
    if choice == OFF:
        new = None
        calls: tuple[Call, ...] = ((Call("DeleteBucketIntelligentTieringConfiguration",
                                         {"Bucket": bucket, "Id": cid, "ExpectedBucketOwner": account},
                                         f"Stop archiving {'folder ' + folder if folder else 'the bucket'}"),)
                                   if mine else ())
        notes.append("Objects already archived stay archived until they are read after a restore; new objects "
                     "stay in Intelligent-Tiering's frequent and infrequent tiers.")
    else:
        tierings = ([{"Days": archive, "AccessTier": ARCHIVE}] if archive else []) + \
                   ([{"Days": deep, "AccessTier": DEEP}] if deep else [])
        config: dict[str, Any] = {"Id": cid, "Status": "Enabled", "Tierings": tierings}
        if folder:
            config["Filter"] = {"Prefix": folder}
        new = tiering_summary(config)
        calls = () if new == tiering_summary(mine) else (
            Call("PutBucketIntelligentTieringConfiguration",
                 {"Bucket": bucket, "Id": cid, "ExpectedBucketOwner": account, "IntelligentTieringConfiguration": config},
                 f"Archive {'folder ' + folder if folder else 'the bucket'}: "
                 + ", ".join(f"{t['AccessTier'].replace('_', ' ').lower()} after {t['Days']} days" for t in tierings)),)
        steps = []
        if archive:
            steps.append(f"after {archive} days without a read to Archive Access (restore takes 3 to 5 hours)")
        if deep:
            steps.append(f"after {deep} days to Deep Archive Access (restore takes up to 12 hours)")
        notes.append("Objects in the Intelligent-Tiering storage class move " + "; ".join(steps) + ".")
        notes.append("An archived object cannot be read until someone restores it (a restore request, made with their "
                     "own sign-in; restores from these tiers cost nothing). Programs that read old objects directly "
                     "will get an error. The bucket name must be typed back to apply.")
        notes.append("Only objects stored in Intelligent-Tiering are affected (uploaded with that storage class, "
                     "or moved there by a lifecycle rule); objects under 128 KB never move.")
        notes.extend(_smart_notes(tags, region, folder, archive, deep))
        notes.append("Intelligent-Tiering charges its usual monitoring fee per object; archive storage is cheaper "
                     "than its infrequent tier. Turning archive tiers off later does not bring archived objects back.")
    if not calls:   # already as asked: no name to type back, nothing starts or stops
        where = f"folder {NAMES.prefix(folder)}" if folder else "the bucket"
        notes = others
        notes.insert(0, f"Nothing to do: archive tiers are already {'off' if choice == OFF else 'as asked'} for {where}.")
    elif mine:
        notes.insert(0, f"Set now: {tiering_words(mine)}. This plan {'removes' if choice == OFF else 'replaces'} it.")
    return Plan(bucket, region, account, request, calls, {"tiering": new}, tuple(notes), action="tiering",
                before={"tags": tags, "tiering": [tiering_summary(c) for c in old]})


def tiering_read_back(client: Any, plan: Plan, account: str) -> dict[str, Any]:
    """The archive tiers as they are after the calls, to compare with the plan."""
    cid = tiering_id(plan.request.get("folder") or "")
    found = next((c for c in tiering_configs(client, plan.bucket, account) if c.get("Id") == cid), None)
    return {"tiering": tiering_summary(found)}


# ------------------------------------------------------------ inventory

def inventory_destination(settings: Any, region: str) -> str:
    """The bucket the reports go to: the region's access-log bucket. Refused when the settings name none."""
    log = settings.access_log_buckets.get(region)
    if not log:
        raise PlanRefused({"destination": f"the settings name no access-log bucket in {region}; run "
                                          "tw-s3 setup --log-buckets, then add the settings line it prints"})
    return log


def inventory_allowed(policy: dict[str, Any], log_bucket: str, prefix: str) -> bool:
    """True when some statement lets the S3 service write under prefix in the log bucket."""
    for st in policy_statements(policy):
        if st.get("Effect") != "Allow":
            continue
        services = (st.get("Principal") or {}).get("Service") if isinstance(st.get("Principal"), dict) else None
        services = [services] if isinstance(services, str) else services or []
        actions = st.get("Action")
        actions = [actions] if isinstance(actions, str) else actions or []
        resources = st.get("Resource")
        resources = [resources] if isinstance(resources, str) else resources or []
        if "s3.amazonaws.com" in services and any(a in ("s3:PutObject", "s3:*") for a in actions) and any(
                r in (f"arn:aws:s3:::{log_bucket}/*", f"arn:aws:s3:::{log_bucket}/{prefix}/*") for r in resources):
            return True
    return False


def inventory_statement(log_bucket: str, account: str, prefix: str) -> dict[str, Any]:
    """For setup: the log bucket's statement letting S3 Inventory (for this account's buckets) write reports."""
    return {"Sid": INVENTORY_SID, "Effect": "Allow", "Principal": {"Service": "s3.amazonaws.com"},
            "Action": "s3:PutObject", "Resource": f"arn:aws:s3:::{log_bucket}/{prefix}/*",
            "Condition": {"StringEquals": {"aws:SourceAccount": account},
                          "ArnLike": {"aws:SourceArn": "arn:aws:s3:::*"}}}


def _log_policy(client: Any, log_bucket: str, account: str) -> dict[str, Any]:
    try:
        got = client.get_bucket_policy(Bucket=log_bucket, ExpectedBucketOwner=account)
    except Exception as e:
        code = error_code(e)
        if code == "NoSuchBucketPolicy":
            return {}
        raise PlanRefused({"destination": f"cannot read the access-log bucket {log_bucket}. {TR.why(e)}"}) from e
    return UNREAD.load(got.get("Policy") or "{}")


def plan_inventory(aws: Any, account: str, settings: Any, bucket: str, frequency: str, versions: str = "current",
                   overview: dict[str, Any] | None = None) -> Plan:
    """The plan to set or turn off a bucket's inventory report. The bucket's region is found first."""
    _inventory_request(frequency, versions)
    region, client = locate(aws.s3, settings, bucket, account)
    return inventory_plan(client, account, settings, bucket, region, frequency, versions, overview)


def _inventory_request(frequency: str, versions: str) -> None:
    if frequency not in INVENTORY_CHOICES:
        raise PlanRefused({"frequency": f"one of {', '.join(INVENTORY_CHOICES)}"})
    if versions not in VERSIONS:
        raise PlanRefused({"versions": f"one of {', '.join(VERSIONS)}"})


def inventory_plan(client: Any, account: str, settings: Any, bucket: str, region: str, frequency: str,
                   versions: str = "current", overview: dict[str, Any] | None = None) -> Plan:
    """The same plan when the bucket's region is known. Apply makes it again to see that nothing changed."""
    _inventory_request(frequency, versions)
    tags = _managed(client, account, settings, bucket, "Inventory reports are set")
    old = inventory_configs(client, bucket, account)
    mine = next((c for c in old if c.get("Id") == INVENTORY_ID), None)
    prefix = settings.inventory_prefix
    notes: list[str] = []
    foreign = [c for c in old if c.get("Id") != INVENTORY_ID]
    if foreign:
        notes.append(f"Left as they are: {len(foreign)} inventory report{'' if len(foreign) == 1 else 's'} not made by this tool: "
                     f"{describe_inventory(foreign)}.")
    request = {"frequency": frequency, "versions": versions}
    before = {"tags": tags, "inventory": [inventory_summary(c) for c in old]}
    if frequency == OFF:
        calls: tuple[Call, ...] = ((Call("DeleteBucketInventoryConfiguration",
                                         {"Bucket": bucket, "Id": INVENTORY_ID, "ExpectedBucketOwner": account},
                                         "Stop the inventory reports"),) if mine else ())
        notes.append("No new reports are written. Reports already written stay in the log bucket until its "
                     "lifecycle rule expires them." if mine else
                     "Nothing to do: this tool's inventory report is already off.")
        return Plan(bucket, region, account, request, calls, {"inventory": None}, tuple(notes),
                    action="inventory", before=before)
    log = inventory_destination(settings, region)
    if log == bucket:
        raise PlanRefused({"bucket": "the access-log bucket does not report on itself"})
    if not inventory_allowed(_log_policy(client, log, account), log, prefix):
        raise PlanRefused({"destination": f"the access-log bucket {log} does not let S3 write inventory reports "
                                          "yet; run tw-s3 setup --log-buckets again (it adds that to the "
                                          "policy of the log bucket it made)"})
    config = {"Id": INVENTORY_ID, "IsEnabled": True, "IncludedObjectVersions": versions.capitalize(),
              "Schedule": {"Frequency": frequency.capitalize()}, "OptionalFields": list(INVENTORY_FIELDS),
              "Destination": {"S3BucketDestination": {
                  "AccountId": account, "Bucket": f"arn:aws:s3:::{log}", "Format": INVENTORY_FORMAT,
                  "Prefix": prefix, "Encryption": {"SSES3": {}}}}}
    new = inventory_summary(config)
    calls = () if new == inventory_summary(mine) else (
        Call("PutBucketInventoryConfiguration",
             {"Bucket": bucket, "Id": INVENTORY_ID, "ExpectedBucketOwner": account, "InventoryConfiguration": config},
             f"A {frequency} inventory report ({versions} versions, CSV) to {log}"),)
    notes.append(f"S3 writes a {frequency} CSV list of the bucket's objects ({versions} versions) with size, "
                 f"storage class, encryption and archive tier to s3://{log}/{prefix}/{bucket}/{INVENTORY_ID}/; "
                 "the first one can take up to 48 hours.")
    notes.append(f"Reports are kept as long as the log bucket keeps logs ({settings.log_retention_days} days). "
                 "They list object names: whoever can read the log bucket can see them.")
    objects = (overview or {}).get("objects")
    if isinstance(objects, (int, float)) and not isinstance(objects, bool) and objects >= 0:
        per_month = objects / 1_000_000 * INVENTORY_PER_MILLION_DOLLARS * RUNS_A_MONTH[frequency]
        cost = "nothing" if not per_month else "less than a cent" if per_month < 0.005 else f"about ${per_month:,.2f}"
        notes.append(f"Cost: {cost} a month for {int(objects):,} objects (list price "
                     f"${INVENTORY_PER_MILLION_DOLLARS} per million objects listed, plus the reports' storage).")
    else:
        notes.append(f"Cost: ${INVENTORY_PER_MILLION_DOLLARS} per million objects listed in each report, plus the "
                     "reports' storage (the object count is not known yet).")
    if not calls:
        notes.insert(0, f"Nothing to do: the {frequency} inventory report is already set.")
    return Plan(bucket, region, account, request, calls, {"inventory": new}, tuple(notes),
                action="inventory", before=before)


def inventory_read_back(client: Any, plan: Plan, account: str) -> dict[str, Any]:
    """The inventory report as it is after the calls, to compare with the plan."""
    found = next((c for c in inventory_configs(client, plan.bucket, account) if c.get("Id") == INVENTORY_ID), None)
    return {"inventory": inventory_summary(found)}
