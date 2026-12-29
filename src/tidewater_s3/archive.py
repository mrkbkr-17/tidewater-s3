"""Archived files: which ones cannot be read until they are restored, and how that reads in words. Nothing here calls AWS.

Glacier Flexible Retrieval and Glacier Deep Archive files are archived as their storage class says; Glacier Instant
Retrieval is not (it reads at once). An Intelligent-Tiering file can be archived too, in one of its two archive tiers:
only HeadObject tells (ArchiveStatus), S3's listings do not. A restore makes a copy that can be read for some days
(Intelligent-Tiering: moves the file back for good); the storage class stays as it was.
"""

from __future__ import annotations

import math
from email.utils import parsedate_to_datetime
from typing import Any

from . import dates as DATES
from .state import when_text

ARCHIVED, RESTORING, RESTORED = "archived", "restoring", "restored"
STATES = (ARCHIVED, RESTORING, RESTORED)
COLD = ("GLACIER", "DEEP_ARCHIVE")
TIERS = {"ARCHIVE_ACCESS": "Intelligent-Tiering, Archive Access", "DEEP_ARCHIVE_ACCESS": "Intelligent-Tiering, Deep Archive Access"}
HOURS, HALF_DAY = "3 to 5 hours", "up to 12 hours"      # S3's standard restore
NAMES = {"GLACIER": "Glacier Flexible Retrieval", "DEEP_ARCHIVE": "Glacier Deep Archive"}
WAIT = {"GLACIER": HOURS, "DEEP_ARCHIVE": HALF_DAY}
RESTORE_PER_GB = {"GLACIER": 0.01, "DEEP_ARCHIVE": 0.02}     # a standard restore, us-east-1 list price, for estimates only
SIZES = {"GlacierStorage": "GLACIER", "DeepArchiveStorage": "DEEP_ARCHIVE",
         "IntelligentTieringAAStorage": "ARCHIVE_ACCESS", "IntelligentTieringDAAStorage": "DEEP_ARCHIVE_ACCESS"}
# What a one-time copy may take: every class S3's job filter knows, but for the two that S3 cannot copy from.
READABLE = ("STANDARD", "STANDARD_IA", "ONEZONE_IA", "INTELLIGENT_TIERING", "GLACIER_IR")


def _iso(value: Any) -> str | None:
    return DATES.utc_text(value) or None


def of_listing(entry: dict[str, Any]) -> dict[str, Any] | None:
    """{state, until} of one file or version in a listing asked for RestoreStatus; None when it is not archived (or is
    Intelligent-Tiering, where a listing does not say)."""
    status = entry.get("RestoreStatus") or {}
    if status.get("IsRestoreInProgress"):
        return {"state": RESTORING, "until": None}
    if entry.get("StorageClass") not in COLD:
        return None
    until = _iso(status.get("RestoreExpiryDate"))
    return {"state": RESTORED if until else ARCHIVED, "until": until}


def of_head(head: dict[str, Any]) -> dict[str, Any] | None:
    """The same from HeadObject, which also tells an archived Intelligent-Tiering file."""
    if head.get("StorageClass") not in COLD and not head.get("ArchiveStatus"):
        return None
    restore = str(head.get("Restore") or "")
    if 'ongoing-request="true"' in restore:
        return {"state": RESTORING, "until": None}
    if 'ongoing-request="false"' not in restore:
        return {"state": ARCHIVED, "until": None}
    try:
        until = _iso(parsedate_to_datetime(restore.partition('expiry-date="')[2].partition('"')[0]))
    except ValueError:      # no date, or not one this can read
        until = None
    return {"state": RESTORED, "until": until}


def takes(head: dict[str, Any]) -> str:
    """How long a standard restore takes from where the file is."""
    where = head.get("ArchiveStatus") or head.get("StorageClass")
    return {"GLACIER": HOURS, "ARCHIVE_ACCESS": HOURS}.get(str(where), HALF_DAY)


def cost(head: dict[str, Any], days: str = "the days you ask for (7 in the command here)") -> str:
    """What a standard restore of this one file costs, in a sentence or two; per GB when its size is not known."""
    if head.get("ArchiveStatus"):
        return ("S3 charges no fee for that, but the file then moves back to Intelligent-Tiering's Frequent Access tier and is "
                "charged at that tier's price.")
    per_gb = RESTORE_PER_GB.get(str(head.get("StorageClass")), max(RESTORE_PER_GB.values()))
    size = head.get("ContentLength")
    if size is None:
        price = f"about ${per_gb:.2f} per GB"
    else:
        amount = size / 1024 ** 3 * per_gb
        price = "less than a cent" if amount < 0.005 else f"about ${amount:,.2f}"
    return (f"The restore costs {price} (list price), plus a small charge for the request, and the restored copy is charged as "
            f"Standard storage for {days}.")


def request(head: dict[str, Any]) -> str:
    """The --restore-request of the AWS command line: an Intelligent-Tiering restore takes no number of days."""
    tier = "GlacierJobParameters={Tier=Standard}"
    return tier if head.get("ArchiveStatus") else "Days=7," + tier


def words(archive: dict[str, Any] | None) -> str:
    """For a listing, beside the storage class; "" for a file that reads at once."""
    if not archive:
        return ""
    if archive["state"] == RESTORED:
        return "restored, readable" + (f" until {when_text(archive['until'])}" if archive.get("until") else " for now")
    return {ARCHIVED: "archived, must be restored before it can be read",
            RESTORING: "archived, its restore is under way"}[archive["state"]]


# ------------------------------------------------------------ plans for a whole bucket

def held(overview: Any) -> dict[str, float] | None:
    """GB archived in each class or tier, from the bucket's daily sizes; None when they are not known."""
    if not isinstance(overview, dict):
        return None
    types = overview.get("types")
    if not isinstance(types, dict):
        return {} if overview.get("size_gb") == 0 and not isinstance(overview.get("size_gb"), bool) else None
    out: dict[str, float] = {}
    for kind, where in SIZES.items():
        gb = types.get(kind)
        if isinstance(gb, (int, float)) and not isinstance(gb, bool) and math.isfinite(gb) and gb > 0:
            out[where] = float(gb)
    return out


def cold_gb(overview: Any) -> float:
    """GB in the two archive classes, which copies and backups leave out; 0 when not known."""
    return sum(gb for where, gb in (held(overview) or {}).items() if where in COLD)


def moves_there(transitions: str) -> bool:
    """Whether the bucket's storage moves (its TwTransitions tag) archive files."""
    return any(f"{c}:" in (transitions or "") for c in COLD)


def restore_words(sizes: dict[str, float] | None = None) -> str:
    """How long a restore takes and what it costs, for these classes and GB (both classes, per GB, when not known)."""
    from .transitions import _dollars
    of = [c for c in COLD if c in (sizes or {})] or list(COLD)
    takes_ = " and ".join(f"{WAIT[c]} from {NAMES[c]}" for c in of)
    known = sum(gb * RESTORE_PER_GB[c] for c, gb in (sizes or {}).items() if c in COLD)
    cost = (f"about {_dollars(known)} for all of it" if known else
            " and ".join(f"about ${RESTORE_PER_GB[c]:.2f} per GB from {NAMES[c]}" for c in of))
    return (f"A restore takes {takes_}. It costs {cost} (list price), plus a charge for each file. The restored copy lasts the "
            "number of days you ask for, 7 say, and is charged as Standard storage for those days.")


def left_out(overview: Any, transitions: str, bucket: str, who: str, then: str, folder: str = "") -> list[str]:
    """The notes of a plan that reads every file there is, which S3 cannot do for archived ones. who: like "The one-time
    copy"; then: what happens to a file once it is back in Standard. [] when nothing is archived."""
    from .transitions import _gb
    sizes = held(overview)
    cold = {c: gb for c, gb in (sizes or {}).items() if c in COLD}
    if not cold and sizes is not None and not moves_there(transitions):
        return []
    if cold:
        first = (f"{_gb(sum(cold.values()))} in this bucket is archived ("
                 + ", ".join(f"{_gb(gb)} in {NAMES[c]}" for c, gb in cold.items()) + "). "
                 + ("The folder's own share is not known. " if folder else "")
                 + f"{who} leaves those files out, as they cannot be read until they are restored.")
    else:
        first = f"{who} leaves out files in {NAMES['GLACIER']} or {NAMES['DEEP_ARCHIVE']}, as they cannot be read until they are restored."
    return [f"{first} To take one in, restore it first. {restore_words(cold)} Within those days move it to Standard: tw-s3 class "
            f"{bucket} KEY STANDARD --apply. {then}"]


def tiers_gb(overview: Any) -> float:
    """GB in the two archive tiers of Intelligent-Tiering; 0 when not known."""
    return sum(gb for where, gb in (held(overview) or {}).items() if where in TIERS)
