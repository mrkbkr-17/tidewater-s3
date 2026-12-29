"""The access levels in one place: Read, Write, Read/write and Admin, from four answers (read, add, delete, settings).

The same level names as a grant's (grants.MODES); a grant's own level is worked out here from the actions it writes, so
a grant made on the Access card and somebody's own AWS permissions are named by the same rule. The words are
Read, Write, Read/write, Admin, "can't delete" for somebody who can add files but not delete them, and "can't add" for the
other way round.
"""

from __future__ import annotations

from typing import Any

from .grants import ADMIN_BUCKET, LEVEL_NAMES, MODES, NEVER, PERSON_OBJECT

YES, NO, UNSURE = "yes", "no", "unsure"
ORDER = ("read", "write", "read-write", "admin")
LABELS = {level: LEVEL_NAMES[level] for level in ORDER}
CANT_DELETE = "cant_delete"     # can add files, can't delete them
CANT_ADD = "cant_add"           # can delete files, can't add them (rare)
PARTIAL_LABELS = {CANT_DELETE: "can't delete", CANT_ADD: "can't add"}

# What is asked of AWS's rules for each answer. One allowed action of an answer's is enough for a yes.
ACTIONS: dict[str, tuple[str, ...]] = {
    "read": ("s3:GetObject",),
    "list": ("s3:ListBucket",),
    "add": ("s3:PutObject",),
    "delete": ("s3:DeleteObject", "s3:DeleteObjectVersion"),
    # Changing the bucket itself: what an Admin grant gives, and what it never gives (the policy, the block, the bucket).
    "settings": tuple(a for a in ADMIN_BUCKET if a.startswith("s3:Put")) + tuple(
        a for a in NEVER if "Bucket" in a or a in ("s3:PutEncryptionConfiguration", "s3:PutReplicationConfiguration")),
}
# A high-speed bucket (S3 Express One Zone) has no action for each file. Who may open a session (CreateSession) has the files: a
# ReadOnly session reads and lists, a ReadWrite one does all of it (AWS's S3 User Guide, "Authorizing Regional endpoint API operations
# with IAM" and "CreateSession authorization").
SESSION, SESSION_MODES = "s3express:CreateSession", {"read": ("ReadOnly", "ReadWrite"), "list": ("ReadOnly", "ReadWrite"),
                                                     "add": ("ReadWrite",), "delete": ("ReadWrite",)}
EXPRESS_SETTINGS = ("s3express:PutBucketPolicy", "s3express:DeleteBucketPolicy", "s3express:DeleteBucket",
                    "s3express:PutEncryptionConfiguration", "s3express:PutLifecycleConfiguration")
OBJECT_ACTIONS = frozenset(a.lower() for cap in ("read", "add", "delete") for a in ACTIONS[cap])
FOUR = ("read", "add", "delete", "settings")


def level_of(read: bool, add: bool, delete: bool, settings: bool) -> tuple[str | None, str]:
    """(level, partial) from four yes-or-no answers. level: a key of LABELS, None when nothing is allowed.
    partial: CANT_DELETE, CANT_ADD or ""."""
    writes = add or delete
    level = "admin" if settings else "read-write" if read and writes else "write" if writes else "read" if read else None
    partial = CANT_DELETE if add and not delete else CANT_ADD if delete and not add else ""
    return level, partial


def summary(answers: dict[str, Any]) -> dict[str, Any]:
    """The level of a row from its answers ({"read": {"answer": "yes"}, ...}). level and partial count only a yes;
    level_if and partial_if count a "not sure" as a yes ("If it applies"); unsure says the two differ."""
    got = [str((answers.get(cap) or {}).get("answer")) for cap in FOUR]
    sure = level_of(*(a == YES for a in got))
    maybe = level_of(*(a in (YES, UNSURE) for a in got))
    return {"level": sure[0], "partial": sure[1], "level_if": maybe[0], "partial_if": maybe[1], "unsure": sure != maybe}


def of_actions(actions: Any) -> dict[str, bool]:
    """Which of the answers a plain list of action names gives (no wildcards: a grant's own lists)."""
    have = {str(a).lower() for a in actions}
    return {cap: any(a.lower() in have for a in names) for cap, names in ACTIONS.items()}


def of_grant(mode: str, person: bool = False) -> tuple[str | None, str]:
    """The level and partial of a grant the tool writes (grants.Grant.statements): a role or user gets MODES, a person
    or group from Identity Center gets PERSON_OBJECT and may list, Admin also gets the bucket's everyday settings."""
    actions = list(PERSON_OBJECT[mode] if person else MODES[mode])
    if person or mode == "admin":
        actions.append("s3:ListBucket")
    if mode == "admin":
        actions += ADMIN_BUCKET
    got = of_actions(actions)
    return level_of(*(got[cap] for cap in FOUR))
