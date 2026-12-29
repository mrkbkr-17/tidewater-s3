"""Data protection: versioning and S3 Object Lock, shown together as one group.

New bucket (form): Versioning (always on for a managed bucket; shown so people see it), Object lock (off, S3's
governance mode, or compliance mode) and Lock days. Compliance mode needs the bucket name typed back at apply.
Bucket page: the current state, read from S3, for every managed bucket (not only the ones made with a lock):
versioning on, suspended or never turned on; object lock off, on with a default (mode and days), or on with no
default. Read only: nothing here changes a bucket.

The group is a hint, `group` on a form field or a detail fact (contract v1 grows by an optional field; older
consoles ignore it and draw the same fields in the same order).
"""

from __future__ import annotations

from typing import Any

from tidewater_toolkit import pages as P
from tidewater_toolkit.apply import error_code

from . import trouble as TR

GROUP = "Data protection"
GROUP_LINE = "Versioning keeps every earlier version. Object lock stops locked versions from being deleted."
MFA_DELETE_DETAILS = (
    "MFA delete is on: deleting an object version or changing versioning needs the root MFA step (the AWS account's "
    "root user signs in with an MFA code). tw-s3 runs with its own role and cannot ask for a code, so it refuses "
    "plans that would do either. Only the root user can turn MFA delete off, and only with a command: the AWS console "
    "can't. Turn off MFA delete, on this page, shows the steps."
)
LOCK_CHOICES = (
    {"value": "off", "label": "Off"},
    {"value": "governance", "label": "Governance mode"},
    {"value": "compliance", "label": "Compliance mode"},
)
# What each mode means. It stands under the buttons and follows the answer picked, as the
# console draws no line on a button.
LOCK_MEANS = {"governance": "Only a special permission can remove a lock.",
              "compliance": "No one can remove a lock, not even the root user."}
VERSIONING_CHOICES = ({"value": "on", "label": "On for general buckets only"},)
# The New bucket form's lock on the group (console contract section 4, "Locked groups"):
# one greyed box with the safe answers until the person ticks the box. The form then sends LOCK_KEY:
# true while the group is locked, false once it is unlocked; an older console and the command line send nothing.
LOCK_KEY = "protection_locked"
LOCK_HINT = {"line": "Set to the safe defaults. Most buckets never need to change these.",
             "button": "Change protection",
             "confirm": "I know what data this bucket will hold and want to set its protection myself.",
             "warning": "Object lock can never be turned off again once the bucket is made.",
             # On a high-speed bucket, which keeps no old versions, the calm form shows its row's own line in
             # place of this (new_form.PROTECTION_ROW).
             "summary": "Object lock off · earlier versions kept",
             "key": LOCK_KEY}


# Under the lock days on both forms, the same words. True on both: an empty box takes the
# bucket's own days, and is refused where files are never deleted (recipe.py, "enter how many days each version stays locked").
LOCK_DAYS_HELP = ("Leave empty to lock files for as long as they are kept. If files are never deleted, enter a number of "
                  "days.")
# The field takes the full width (`width`), so a console with two lines of help shows both sentences whole; at half the
# width even two lines cut the second sentence, the one that matters.
# In the empty box itself while New bucket's Delete files after is Never. Words only, not `required`: the console's
# `vary` follows one answer, and with Object lock off the box must stay empty (days without a lock are refused).
LOCK_DAYS_NEVER = "With Object lock on, enter days"


def grouped(item: dict[str, Any]) -> dict[str, Any]:
    """The form field under the Protection heading."""
    return {**item, "group": GROUP}


def _lock_field(default: str, choices: tuple[dict[str, str], ...], help: str, picked: str) -> dict[str, Any]:
    """The Object lock choice. help: its line; picked: what follows a mode's own sentence once that mode is the answer."""
    words = {"label": "Object lock", "placeholder": "", "required": True}
    return P.field("object_lock", "Object lock", "choice", default=default, choices=choices, required=True,
                   help=f"{LOCK_MEANS[default]} {picked}" if default in LOCK_MEANS else help) | {
        "vary": {"field": "object_lock", "values": {
            c["value"]: {**words, "default": c["value"], "help": f"{LOCK_MEANS[c['value']]} {picked}" if c["value"] in LOCK_MEANS else help}
            for c in choices}}}


def _lock_days() -> dict[str, Any]:
    """The lock days field, one and the same on both forms."""
    return grouped({**P.field("lock_days", "Lock each object version for (days)", pattern="^[0-9]{0,5}$",
                              help=LOCK_DAYS_HELP), "width": "full"})


def form_fields(old_version_days: int) -> list[dict[str, Any]]:
    """The New bucket form's Data protection group, in order. old_version_days: the settings' days, which the new
    bucket's rule for old versions uses (recipe.py, expire-old-versions), whatever Delete files after says."""
    from .recipe import day_words
    from .new_form import LOCK_DAYS_WRONG
    days = {**_lock_days(), "wrong": LOCK_DAYS_WRONG, "only_when": {"field": "object_lock", "values": ["governance", "compliance"]},
            # Drawn only with a lock on, and then needed only when files are never deleted: else the lock lasts as long as they are kept.
            "required_then": {"field": "retention", "values": ["never"]}}
    return [
        grouped({**P.field("versioning", "Versioning", "choice", choices=VERSIONING_CHOICES, default="on", required=True,
                           help=f"Earlier versions are deleted {day_words(old_version_days)} after they are replaced, or when a "
                                "longer lock ends."),
                 "group_line": GROUP_LINE, "locked": dict(LOCK_HINT)}),
        grouped(_lock_field("off", LOCK_CHOICES, "It can never be turned off again. You can also turn it on later, from the bucket's page.",
                            LOCK_HINT["warning"])),
        {**days, "vary": {"field": "retention", "values": {"never": {     # only the placeholder differs
            "label": days["label"], "help": LOCK_DAYS_HELP, "placeholder": LOCK_DAYS_NEVER, "default": "",
            "required": False}}}},
    ]


EXISTING_LINE = ("Object lock can never be turned off again, and versioning stays on for good. Only object versions "
                 "written from now on are locked. Applying asks for the bucket name typed back.")


# Under the group's heading, one line; the form's own paragraph (EXISTING_LINE) says the rest.
EXISTING_GROUP_LINE = "Object lock can never be turned off again."


def existing_fields() -> list[dict[str, Any]]:
    """The bucket page's Turn on object lock form (an existing, versioned bucket)."""
    return [
        grouped({**_lock_field("governance", LOCK_CHOICES[1:], "", "Never off again. Locked object versions cannot be deleted or "
                               "overwritten until their lock runs out"),
                 "group_line": EXISTING_GROUP_LINE}),
        _lock_days(),
    ]


def offer_lock(found: dict[str, Any], group_facts: list[dict[str, Any]]) -> bool:
    """The bucket page offers Turn on object lock: versioning on, lock off (not lost: that is the repair plan's),
    and S3 not emptying it."""
    return (found.get("versioning") == "Enabled" and group_facts[1]["value"] == "off"
            and "TwEmptying" not in (found.get("tags") or {}))


def locked(fields: dict[str, Any]) -> bool:
    """The form's group is still locked: the safe defaults hold, whatever the page sent for the group's fields.
    Only a missing entry (an older console, the command line) or a plain false opens it; anything else, also a
    word such as "false", keeps it locked, the safe way round."""
    return LOCK_KEY in fields and fields[LOCK_KEY] is not False


def check_versioning(value: Any) -> None:
    """Versioning is part of the fixed recipe: the form may send "on" (or leave it out), nothing else."""
    from .recipe import PlanRefused
    if value not in (None, "", "on", True):
        raise PlanRefused({"versioning": "versioning is always on for a managed bucket"})


def read_lock(client: Any, bucket: str, account_id: str) -> dict[str, Any] | None:
    """The bucket's object lock: None when off; {"mode", "days"} (both None when on with no default rule).

    Raises what S3 raised for anything but "not configured" (the page then says it could not read it)."""
    try:
        answer = client.get_object_lock_configuration(Bucket=bucket, ExpectedBucketOwner=account_id)
    except Exception as e:
        if error_code(e) == "ObjectLockConfigurationNotFoundError":
            return None
        raise
    config = _object((answer if isinstance(answer, dict) else {}).get("ObjectLockConfiguration"))
    if config.get("ObjectLockEnabled") != "Enabled":
        return None
    rule = _object(_object(config.get("Rule")).get("DefaultRetention"))
    days, years = _count(rule.get("Days")), _count(rule.get("Years"))
    # A retention set in years (by hand: the tool sets days) is counted as 365 days a year; a part S3 would not
    # send (text, 0, a negative) is not read as a length, so the page never shows a made-up number of days.
    return {"mode": rule.get("Mode") if isinstance(rule.get("Mode"), str) else None,
            "days": days or (years * 365 if years else None)}


def _object(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _count(value: Any) -> int | None:
    """A whole number of 1 or more, else None."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 1 else None


def versioning_text(status: str | None) -> str:
    """Versioning in words from S3's status (None: never set). It should be on in every bucket of the tool."""
    if status == "Enabled":
        return "on"
    if status == "Suspended":
        return "suspended (expected on)"
    return "never turned on (expected on)"


def lock_text(lock: dict[str, Any] | None) -> str:
    """The object lock in words: off, on without a default, or its mode and length."""
    if not lock:
        return "off"
    if not lock.get("mode"):
        return "on, no default lock (only objects locked one by one)"
    from .recipe import day_words
    days, years = _count(lock.get("days")), _count(lock.get("years"))
    # describe() keeps a retention set in years as "years" (days None); one with neither is unknown, not "None days".
    length = (day_words(days) if days else f"{years} year{'' if years == 1 else 's'}" if years
              else "lock length not readable")
    return f"{str(lock['mode']).lower()} mode, {length}"


def _on_words(lock: dict[str, Any]) -> str:
    """What the lock that is on means: its mode in words, and where legal holds are seen (they are set file by file)."""
    from .recipe import LEGAL_HOLD, who_lifts
    mode = str(lock.get("mode") or "").lower()
    means = (f"each new version is locked until its lock runs out: {who_lifts(mode)}" if mode in ("governance", "compliance") else
             "locked versions cannot be deleted or overwritten until their lock runs out")
    return f"never off again; {means}. {LEGAL_HOLD}; tw-s3 files NAME --versions --object-lock shows both for each file"


def facts(found: dict[str, Any], lock: dict[str, Any] | None | str, tagged: str | None,
          reason: str | None = None) -> list[dict[str, Any]]:
    """The bucket page's Data protection facts. lock: read_lock's answer, or "unread" when S3 refused the read.
    tagged: the bucket's TwObjectLock tag (mode=days) when the tool made it with a lock."""
    if lock == "unread":
        lock_value = "could not read just now"
        lock_details = reason or "S3 refused the read; the nightly check shows the rest"
    else:
        lock_value = lock_text(lock)  # type: ignore[arg-type]
        if tagged and not lock:
            lock_value += " (expected on)"
        lock_details = (_on_words(lock) if lock else  # type: ignore[arg-type]
                        "Turn on object lock (Data protection) sets it for this bucket; it can never be turned off")
    out = [
        grouped(P.fact("Versioning", versioning_text(found.get("versioning")),
                       details="every overwrite or delete keeps the earlier version; lifecycle deletes an earlier version a set "
                               "number of days after it was replaced or deleted (Storage shows how many), or when a longer "
                               "lock on it ends")),
        grouped(P.fact("Object lock", lock_value, details=lock_details)),
    ]
    if found.get("mfa_delete"):
        out.insert(1, grouped(P.fact("MFA delete", "on", details=MFA_DELETE_DETAILS)))
    return out


def detail_facts(client: Any, bucket: str, account_id: str, found: dict[str, Any]) -> list[dict[str, Any]]:
    """Reads the lock (unless describe already did, for a bucket made with one) and returns the group's facts."""
    tags = found.get("tags") or {}
    if "object_lock" in found:
        lock: Any = found["object_lock"]
    else:
        try:
            lock = read_lock(client, bucket, account_id)
        except Exception as e:
            return facts(found, "unread", tags.get("TwObjectLock"), TR.words(e))
    return facts(found, lock, tags.get("TwObjectLock"))
