"""One file to another storage class, on the person's own sign-in.

S3 changes a file's class by copying it onto itself. preview() says first what that costs: the new class's minimum days
and early-delete fee, then the class it leaves, what reading costs (or the restore a Glacier file needs) and the way back.
change() makes the copy and says how to undo it. Where versioning is on, the file as it was stays as an older version, in
its old class, until a clean-up rule removes it. Prices are list prices, for estimates only.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Callable

from tidewater_toolkit.apply import error_code
from tidewater_toolkit.dates import day_words
from tidewater_toolkit.money import dollars

from . import archive as ARCH
from . import files as FILES
from . import prices as PRICES
from .express_name import is_express
from .transitions import IT_MONITOR_PER_1000, MIN_DAYS, MOVE_FEE, SMALL_KB, TIERS

CHOICES = ("STANDARD", *TIERS)
STORED_AS = {"STANDARD": "StandardStorage", "ONEZONE_IA": "OneZoneIAStorage", "REDUCED_REDUNDANCY": "ReducedRedundancyStorage", **TIERS}
LEAST_DAYS = {**MIN_DAYS, "ONEZONE_IA": 30}
READ_PER_GB = {"STANDARD_IA": 0.01, "ONEZONE_IA": 0.01, "GLACIER_IR": 0.03}
AS_128_KB = ("STANDARD_IA", "ONEZONE_IA", "GLACIER_IR")     # a smaller file is charged as this much
GB = 1024 ** 3
BULK = {"GLACIER": "5 to 12 hours", "DEEP_ARCHIVE": "up to 48 hours"}


def choice(value: str) -> str:
    """The class as S3 writes it, from glacier_ir or glacier-ir too."""
    return value.upper().replace("-", "_")


def _money(amount: float) -> str:
    return dollars(amount, zero="less than a cent", tiny="less than a cent")


def _most(amount: float) -> str:
    return _money(amount) if amount < 0.005 else "at most " + _money(amount)


def _month(cls: str, size: int, region: str) -> float | None:
    """What a file costs a month in a class, at list price; None when there is no price for it."""
    rate = PRICES.rate(region, STORED_AS.get(cls, ""))
    return None if rate is None else max(size, SMALL_KB * 1024 if cls in AS_128_KB else 0) / GB * rate


def _minimum_words(cls: str, size: int, region: str) -> str:
    days, month = LEAST_DAYS.get(cls, 0), _month(cls, size, region)
    name = FILES.class_words(cls)
    if not days:
        return f"{name} has no minimum days and no early-delete fee."
    fee = "" if month is None else f" For this file that is {_most(month * days / 30)}."
    return (f"{name} is charged for at least {days} days. Deleted for good, replaced or moved sooner, the rest of the "
            f"{days} days is charged anyway (an early-delete fee).{fee}")


def _leaving_words(cls: str, size: int, region: str, age: int | None, stays: bool | None) -> str:
    """The early-delete fee of the class the file leaves; "" when that has no minimum."""
    days, name = LEAST_DAYS.get(cls, 0), FILES.class_words(cls)
    if not days:
        return ""
    if age is None or age >= days:
        return (f"The file leaves {name}, which has a minimum of {days} days too. If a rule moved it there less than {days} days "
                "ago, the rest is still charged; S3 does not say when that was.")
    month = _month(cls, size, region)
    rest = "" if month is None else f", {_most(month * (days - age) / 30)}"
    if stays:
        return (f"The file leaves {name} after {day_words(age)} of its minimum of {days}. The older version stays there; if it is "
                f"removed before the {days} days are over, S3 charges the rest{rest}.")
    return (f"The file leaves {name} after {day_words(age)} of its minimum of {days}: S3 charges the other {day_words(days - age)} as "
            f"an early-delete fee{rest}.")


def _reading_words(cls: str, size: int) -> str:
    if cls in ARCH.COLD:
        return (f"The file is then archived: no one can open, download or link it until it is restored from the archive. A restore "
                f"takes {ARCH.takes({'StorageClass': cls})}, or {BULK[cls]} for a cheaper bulk restore. "
                f"{ARCH.cost({'StorageClass': cls, 'ContentLength': size}, 'the days you ask for')} The file itself stays archived. tw-s3 get gives the command "
                "that asks for one.")
    if cls in READ_PER_GB:
        return f"The file still opens at once, but each read costs ${READ_PER_GB[cls]:.2f} per GB."
    if cls == "INTELLIGENT_TIERING":
        return (f"The file still opens at once, with no fee to read. S3 charges ${IT_MONITOR_PER_1000} a month per 1,000 files to "
                f"watch their use; files under {SMALL_KB} KB stay at Standard's price.")
    return "The file opens at once, with no fee to read."


def _cost_words(old: str, new: str, size: int, region: str) -> str:
    before, after = _month(old, size, region), _month(new, size, region)
    if before is None or after is None:
        return ""
    where = "" if PRICES.known_region(region) else f", with {PRICES.DEFAULT_REGION}'s prices"
    small = f" S3 charges a file under {SMALL_KB} KB there as {SMALL_KB} KB." if new in AS_128_KB and size < SMALL_KB * 1024 else ""
    if new in ARCH.COLD:
        small = " Each archived file also takes 40 KB of overhead, so small files can cost more there."
    read = READ_PER_GB.get(old, 0) * size / GB
    once = MOVE_FEE.get(new, 0.005) / 1000 + read
    return (f"Storage goes from {_money(before)} to {_money(after)} a month (list prices{where}).{small} The copy costs "
            f"{_money(once)} once" + (f", with the fee to read it out of {FILES.class_words(old)}." if read else "."))


def _undo_words(bucket: str, key: str, was: str | None, old: str, new: str, made: str | None) -> str:
    """The whole way back. was and made: the version IDs before and after the copy."""
    days = LEAST_DAYS.get(new, 0)
    still = f" S3 still charges the copy in {FILES.class_words(new)} for at least {days} days." if days else ""
    if FILES.has_id(was) or FILES.has_id(made):
        how = ("That version is archived: once its restored copy runs out, it must be restored from the archive first, and it "
               "comes back in Standard." if old in ARCH.COLD else
               f"It brings the file back as it was, in {FILES.class_words(old)}, at once.")
        return (f"To undo this: tw-s3 restore {FILES._names(bucket, key, was or 'null')}. {how} It works until a clean-up rule "
                f"removes the older version.{still}")
    back = old if old in CHOICES else "STANDARD"
    first = ("restore the file from the archive first (tw-s3 get gives the command), then run: " if new in ARCH.COLD else "")
    other = "" if back == old else f" (tw-s3 does not put files in {FILES.class_words(old)})"
    return (f"No older version is kept, as versioning is not on. To undo this: {first}tw-s3 class "
            f"--apply {FILES._names(bucket, key, back)}{other}.{still}")


def _lock_words(found: dict[str, Any]) -> str:
    note = FILES._lock_note(found)
    return note and note + (" The change is not blocked: it makes a copy, which gets the bucket's default retention, if any. "
                            "Legal holds do not transfer.")


CLASS_WITH_KEY = ("Whoever has the key can copy it onto itself in the new class (the AWS CLI's copy-object takes the key "
                  "twice, with --copy-source-sse-customer-key and --sse-customer-key).")


def preview(client: Any, bucket: str, owner: str, key: str, new: str, region: str, now: datetime) -> dict[str, Any]:
    """What changing the file's class means and costs. Reads only. Refuses what cannot be done."""
    if is_express(bucket):
        raise FILES.FilesRefused(f"{bucket} is a directory bucket, where every file is in Express One Zone, so its class cannot be "
                                 "changed. Nothing was changed. Copy the file to another bucket instead.")
    try:
        found = FILES._head(client, bucket, owner, key, checksum=True)
    except Exception as e:
        if error_code(e) not in FILES.BARE_400 or not FILES.sealed(client, bucket, owner, key):
            raise
        FILES.refuse_customer_key(key, "", "S3 lists it but would not describe it, so its class cannot be changed here. "
                                  "Nothing was changed.", CLASS_WITH_KEY, e)
    if found is None:
        FILES.refuse_deleted(client, bucket, owner, key, "Nothing was changed.")
        raise FILES.FilesRefused(f"There is no file {key} in {bucket} (it may be deleted; tw-s3 files --versions shows it). "
                                 "Nothing was changed.")
    old = found.get("StorageClass") or "STANDARD"
    if old == new:
        raise FILES.FilesRefused(f"{key} has the storage class {FILES.class_words(new)} already. Nothing was changed; leave it as it is.")
    FILES._refuse_archived(bucket, key, "", found, "Nothing was changed.")
    was, size = found.get("VersionId"), int(found.get("ContentLength", 0))
    status = FILES.versioning_status(client, bucket, owner)
    stays = True if status == "Enabled" or FILES.has_id(was) else None if not status else False
    modified = found.get("LastModified")
    age = max(0, (now - modified).days) if modified else None
    if stays:
        kept = (f"The file as it is now stays as an older version in {FILES.class_words(old)}. Both are charged until a clean-up "
                "rule removes the older one.")
        if status == "Suspended":
            lost = FILES.kept_without_id(client, bucket, owner, key)
            kept += (f" Versioning is paused, so the copy has no ID of its own and replaces {FILES.without_id_words(lost)}, "
                     "for good." if lost else
                     " Versioning is paused, so the copy has no ID of its own; the file has no other version without an "
                     "ID, so none is lost." if lost == {} else
                     " Versioning is paused, so the copy also replaces any version without an ID, for good.")
    elif stays is None:
        kept = ("Your sign-in may not read whether versioning is on. If it is not, the copy replaces the file and no older version "
                "stays.")
    elif status == "Suspended":
        kept = ("Versioning is paused and the file as it is now has no ID of its own, so the copy replaces it and it does not "
                "stay as an older version. Older versions with an ID stay.")
    else:
        kept = "Versioning is not on, so the copy replaces the file and no older version stays."
    month = _month(new, size, region)
    days = LEAST_DAYS.get(new, 0)
    notes = [_minimum_words(new, size, region), _leaving_words(old, size, region, age, stays), _reading_words(new, size),
             _cost_words(old, new, size, region), kept,
             "S3 counts the copy as a new file: rules that move or delete files by age start again from today.",
             FILES.new_copy_note(client, bucket, owner, found), FILES.copy_parts_words(size), _lock_words(found)]
    return {"bucket": bucket, "key": key, "status": "planned", "from_class": old, "to_class": new, "from_version": was,
            "version_id": None, "bytes": size, "parts": FILES.copy_parts(size), "minimum_days": days,
            "early_delete_cost": None if month is None else round(month * days / 30, 6),
            "notes": [n for n in notes if n],
            # Without a version ID of its own to go back to, S3 gives the copy one only while versioning is on.
            "undo": _undo_words(bucket, key, was, old, new, "new" if status == "Enabled" else None), "found": found}


def change(client: Any, bucket: str, owner: str, doc: dict[str, Any], say: Callable[[str], Any] = lambda line: None, *,
           again: str = "", keep: str = "") -> dict[str, Any]:
    """Make the change a preview showed: the file copied onto itself in the new class. again: the command that carries on after
    a cut. keep: the state folder, where a big copy keeps its place (files._copy_in_parts)."""
    key, was, found = doc["key"], doc["from_version"], doc["found"]
    storage, notes = {"StorageClass": doc["to_class"]}, list(doc["notes"])
    what = "storage class change"
    try:
        if doc["bytes"] > FILES.COPY_MAX_BYTES:
            answer, more = FILES._copy_in_parts(client, bucket, owner, key, was or "", found, storage, say, what=what, again=again,
                                                 keep=keep)
            notes += more
        else:
            same = {"CopySourceIfMatch": found["ETag"]} if found.get("ETag") else {}
            answer = FILES._once(client.copy_object, f"The {what} of {key}", FILES.look_command(bucket, key), Bucket=bucket, Key=key,
                                 ExpectedBucketOwner=owner, ExpectedSourceBucketOwner=owner,
                                 CopySource={"Bucket": bucket, "Key": key, **({"VersionId": was} if was else {})}, **same, **storage)
            FILES.check_copy(bucket, key, was or "", FILES.SUMS.kept(found), answer.get("CopyObjectResult") or {},
                             answer.get("VersionId"), what)
    except Exception as e:
        if error_code(e) in FILES.CHANGED:
            raise FILES.FilesRefused(f"{key} was written over while this ran. Nothing was changed. Look at it again, then run the "
                                     "command again.") from e
        if FILES.needs_customer_key(e):
            FILES.refuse_customer_key(key, "", "Nothing was changed.", CLASS_WITH_KEY, e)
        raise
    made = answer.get("VersionId")
    return {**doc, "status": "changed", "version_id": made, "notes": notes,
            "undo": _undo_words(bucket, key, was, doc["from_class"], doc["to_class"], made)}


def text(doc: dict[str, Any], again: str) -> str:
    """The preview or the outcome. again: the command that makes a previewed change."""
    way = f"{FILES._visible(doc['key'])} ({FILES.size_words(doc['bytes'])}) in {doc['bucket']} from " \
          f"{FILES.class_words(doc['from_class'])} to {FILES.class_words(doc['to_class'])}"
    if doc["status"] == "changed":
        return "\n".join([f"Moved {way}.", *doc["notes"], doc["undo"]])
    return "\n".join([f"Would move {way}.", *doc["notes"], "Afterwards: " + doc["undo"], f"Nothing was changed. To do it: {again}"])
