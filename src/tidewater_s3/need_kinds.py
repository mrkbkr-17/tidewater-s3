"""The kinds of things S3 puts under Needs you, for the console's messages (Tell me): the manifest's needs_you names them, and
each item says which it is. A key never changes: what somebody picked in the console is kept by it. S3 itself sends nothing.

What the console reads while no page is open (web.BucketsTool.needs_alone) comes from what is kept here: the last check, the
storage numbers, the undo notes and the settings. AWS is not asked."""

from __future__ import annotations

from typing import Any

LOST, SETTING, CUT, SIZE = "aws-sign-in", "setting-waits", "change-cut-short", "bucket-over-size"
PUBLIC, CHANGED, KEY, OLD_ACCESS = "bucket-public", "bucket-changed", "bucket-key", "old-key-permission"
THREAT = "bucket-threat"
BACKUP = "backup-failed"        # the console suggests this one by its key (its tell_me.py). Here: S3 cannot copy a bucket's files


def _kind(key: str, name: str, one: str, many: str) -> dict[str, str]:
    return {"key": key, "name": name, "one": one, "many": many}


# In a message a number stands before one or many: "S3 buckets: 2 buckets open to everyone".
KINDS = (
    _kind(BACKUP, "A backup failed", "failed backup", "failed backups"),
    _kind(THREAT, "A malware scan found a threat", "bucket with a threat", "buckets with a threat"),
    _kind(PUBLIC, "A bucket is open to everyone", "bucket open to everyone", "buckets open to everyone"),
    _kind(CHANGED, "A bucket no longer matches your rules", "bucket no longer matches your rules", "buckets no longer match your rules"),
    _kind(KEY, "A bucket's encryption key does not work", "encryption key that does not work", "encryption keys that do not work"),
    _kind(OLD_ACCESS, "An old permission is left on a key", "old permission on a key", "old permissions on keys"),
    _kind(SIZE, "A bucket is over its size limit", "bucket over its size limit", "buckets over their size limit"),
    _kind(CUT, "A restart stopped a change part-way", "change not finished", "changes not finished"),
    _kind(SETTING, "A setting waits for your yes", "setting waiting for a yes", "settings waiting for a yes"),
    _kind(LOST, "Tidewater cannot sign in to AWS", "failed sign-in to AWS", "failed sign-ins to AWS"),
)


def manifest(scans: bool = True) -> dict[str, Any]:
    """scans: whether malware scanning can be on here (offered.scans); without it nothing says a word about it."""
    return {"asks_aws": False, "kinds": [dict(k) for k in KINDS if scans or k["key"] != THREAT]}


def row(item: dict[str, Any], button: str, broken: bool = False) -> dict[str, Any]:
    """The item with what its row on the console's Home shows. button: what the card it opens lets you do, at most 40 characters.
    broken: only for what does not work now and for a threat a malware scan found; all else needs attention. A console that does not know the two leaves them out."""
    return {**item, "button": button, "tone": "broken" if broken else "attention"}


def alone_id(item: dict[str, Any]) -> str:
    """An item's id for the console's messages, which tell each id once. A bucket has one item whatever is wrong with it, so one that
    was told as changed and is then opened to everyone, or no longer copied, gets another id here. Nothing is answered by this id."""
    more = {PUBLIC: ":open", BACKUP: ":backup"}.get(str(item.get("kind")), "")
    return f"{item['id']}{more}"
