"""What a bucket is still used by, looked at before it is deleted.

S3 deletes any empty bucket that has no access points. What else leads to it is left behind and fails from then on: another
bucket's replication to it, its AWS Backup plan, its malware scanning, access logs sent to it. Some of those cannot be turned
off with this tool once the bucket is gone. So a delete is refused while one is there, with the command that ends it.

Settings are read, never files. A read that fails does not stop the delete: the plan says what could not be looked at.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable

from tidewater_toolkit.measure import and_words

from . import access_points as AP
from . import backups as BACKUPS
from . import malware as SCAN
from .replication import replication
from .replication_health import _dest, active

AT_ONCE = 8         # buckets asked at the same time whether they copy to this one
NAMED = 5           # access points or buckets named in one sentence


@dataclass
class InUse:
    """first: what to end before the bucket can go, a clause each. notes: what the plan says besides."""

    first: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    unread: list[str] = field(default_factory=list)

    def words(self) -> str:
        """What to end first, as one sentence part."""
        return "; ".join(self.first)


def _names(names: list[str]) -> str:
    return and_words(names, most=NAMED, commas_only=True)


def look(client_for: Callable[[str, str], Any], region: str, account: str, settings: Any, bucket: str,
         tags: dict[str, str]) -> InUse:
    """client_for(service, region)."""
    out = InUse()
    logs = sorted(r for r, name in settings.access_log_buckets.items() if name == bucket)
    if logs:
        out.first.append(f"the settings send access logs of {', '.join(logs)} to it (name another bucket in "
                         "access_log_buckets, then repair the buckets that log to it: tw-s3 check --fix-plan)")
    for what, step in (("access points", _points), ("backups", _backups), ("replication from other buckets", _copied_to),
                       ("its own replication", _copies), ("Multi-Region Access Points", _multi_region)):
        try:
            step(out, client_for, region, account, bucket)
        except Exception:
            out.unread.append(what)
    if SCAN.TAG in tags:
        out.first.append(f"GuardDuty scans its uploads (tw-s3 scan {bucket} off)")
    if out.unread:
        out.notes.append(f"Could not look at: {', '.join(out.unread)}. Make sure nothing still uses the bucket before you "
                         "delete it.")
    return out


def _points(out: InUse, client_for: Callable[[str, str], Any], region: str, account: str, bucket: str) -> None:
    names = [p["name"] for p in AP.list_points(client_for("s3control", region), account, bucket)]
    if names:
        n = len(names)
        out.first.append(f"{n} access point{' leads' if n == 1 else 's lead'} to it: {_names(names)} (tw-s3 access-point "
                         f"{bucket} remove POINT for each; one this tool did not make is deleted in the S3 console)")


def _backups(out: InUse, client_for: Callable[[str, str], Any], region: str, account: str, bucket: str) -> None:
    if BACKUPS.find(client_for("backup", region), bucket):
        out.first.append(f"AWS Backup backs it up (tw-s3 backup {bucket} off; backups already made stay)")


def _copied_to(out: InUse, client_for: Callable[[str, str], Any], region: str, account: str, bucket: str) -> None:
    """Every other bucket of the account is asked for its rules: S3 has no list of what copies to a bucket."""
    from .change import bucket_region
    from .check import list_buckets

    listed = [b for b in list_buckets(client_for("s3", region)) if b["name"] != bucket]

    def copies(b: dict[str, str]) -> bool | None:
        try:
            there = b["region"] or bucket_region(client_for("s3", region), b["name"], account)
            rules = active(replication(client_for("s3", there), b["name"], account))
        except Exception:
            # None is counted below and said as "replication of N other buckets" not read.
            return None
        return any(_dest(r)[0] == bucket for r in rules)

    with ThreadPoolExecutor(AT_ONCE) as pool:
        found = list(pool.map(copies, listed))
    names = [b["name"] for b, yes in zip(listed, found) if yes]
    if names:
        out.first.append(f"{_names(names)} {'copies' if len(names) == 1 else 'copy'} new files to it (tw-s3 replicate "
                         f"{names[0] if len(names) == 1 else 'NAME'} off, or to another bucket)")
    missed = found.count(None)
    if missed:
        out.unread.append(f"replication of {missed} other bucket{'' if missed == 1 else 's'}")


def _copies(out: InUse, client_for: Callable[[str, str], Any], region: str, account: str, bucket: str) -> None:
    ends = sorted({_dest(r)[0] for r in active(replication(client_for("s3", region), bucket, account))})
    if ends:
        out.notes.append(f"It copies new files to {_names(ends)}: the copies already there stay, and the rule goes with the "
                         "bucket.")


def _multi_region(out: InUse, client_for: Callable[[str, str], Any], region: str, account: str, bucket: str) -> None:
    names = [p["name"] for p in AP.multi_region(lambda r: client_for("s3control", r), account, bucket)]
    if names:
        out.notes.append(f"It is part of the Multi-Region Access Point {_names(names)}: requests sent on to this bucket fail "
                         "once it is gone.")
