"""What S3 read from AWS and keeps on this computer, by name, and taking it away at Disconnect from AWS. No AWS call.

Only files of S3's own state folder, by the fixed list below, never a whole folder; the same names again for each account under
All accounts (accounts/NUMBER). Not in the list, so they stay: the person's settings and choices, the record of what was changed
(activity.json, clean-up.json), what undo and a stopped copy need (undo, deleted-files, carry-on), the plans shown
(previewed.json) and what the disconnect notes for apt (left-in-aws.json).

Turn off for now deletes nothing. ON is the one switch: False, and Disconnect does what it did before.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from . import door as DOOR

ON = True

# Written out, not taken from the modules that write them: this is the list a person reads. tests/test_kept_reads.py
# holds it against those modules' own names.
FILES = (
    "last-check.json",              # the last check: the buckets, their settings, what differs
    "other-tags.json",              # the tags of the buckets Tidewater doesn't manage
    "drift.json",                   # since when a bucket differs
    "broke.json",                   # what the checks saw break, and work again
    "check.log",                    # the nights' output of a check run by cron
    "stats.json",                   # sizes, file counts and costs
    "stats-problem.json",           # why the last reading of them failed
    "history.json",                 # the same numbers for each day: the charts
    "history.damaged.json",
    "growth.json",                  # what old versions, uploads and storage classes held each night
    "access-reads.json",            # reads and writes a day, from the access logs
    "inventory-reports.json",       # when each bucket's list of files last came
    "outside.json",                 # changes others made in AWS, from CloudTrail
    "org-accounts.json",            # the organization's accounts
    "owner-directory.json",         # people and groups
    "sign-in-roles.json",           # the account's sign-in roles
    "account-permissions.json",     # who may do what in the account
    "role-check.json",              # what Tidewater's role has in AWS
)
# Managing many buckets at once (manage_many.py): its plans and its last run hold names and tags. The choice to manage new buckets by
# itself goes with them: the next connection can be to another account, where nobody turned it on.
MANY_FOLDER = "manage-many"
# This one holds the person's choice too (the daily report on or off): the choice stays, the figures go.
REPORT_FILE = "storage-lens.json"
CHOICE = ("on", "at")
_ACCOUNT = re.compile(r"[0-9]{12}")


def closed(name: str) -> bool:
    """Whether this file is not written any more: a reading that was under way when S3 was disconnected would put back what
    was just deleted. Until the next connection, in this process."""
    return ON and DOOR.is_disconnected() and name in (*FILES, REPORT_FILE)


def _folders(top: Path) -> list[Path]:
    """The state folder, and the one of each account under All accounts. A link is not followed: it may lead out of here."""
    accounts = top / "accounts"
    if accounts.is_symlink() or not accounts.is_dir():
        return [top]
    return [top, *sorted(p for p in accounts.iterdir() if _ACCOUNT.fullmatch(p.name) and p.is_dir() and not p.is_symlink())]


def _clear_many(folder: Path) -> None:
    many = folder / MANY_FOLDER
    if many.is_dir() and not many.is_symlink():
        for path in many.glob("[!.]*.json*"):       # a hidden file is a lock somebody may hold
            path.unlink(missing_ok=True)


def _clear_report(folder: Path) -> None:
    from .keep import write_whole
    from .state import State
    path = folder / REPORT_FILE
    if not os.path.lexists(path):
        return
    doc = State(folder).lens()
    choice = {k: doc[k] for k in CHOICE if k in doc}
    if not choice:                  # damaged: it reads as off already
        path.unlink()
    elif choice != doc:
        write_whole(path, json.dumps(choice, indent=2))


def delete(state_dir: Any) -> bool:
    """Delete them all. True when none is left; False when one could not be deleted (the others are). Can be run again."""
    from .state import State
    top = Path(state_dir).expanduser()
    if not top.is_dir():
        return True
    done = True
    try:
        for folder in _folders(top):
            with State(folder).locked():        # not between another writer's reading and writing back
                for name in FILES:
                    try:
                        (folder / name).unlink(missing_ok=True)
                    except OSError:     # said in the answer; the next ones still go
                        done = False
                for clear in (_clear_report, _clear_many):
                    try:
                        clear(folder)
                    except OSError:     # as above
                        done = False
    except OSError:                     # a folder that can't be looked in, or takes no lock
        return False
    return done
