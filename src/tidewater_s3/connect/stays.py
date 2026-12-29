"""What stays on the buckets after Disconnect from AWS, for the console's page: the settings themselves are in AWS, on each
bucket, and not in the stack. Read from the settings alone, so it is there without an AWS
call. Malware scanning is listed only where this install can have turned it on (offered.scans)."""
from __future__ import annotations

from typing import Any

FIRST = ("What you set on a bucket stays on after you disconnect, and Tidewater can’t change it from here any more. Turn off "
         "what you don’t want first, on the bucket’s own page.")
SCANNING = "Malware scanning"        # the console looks for this title: keep it
ITEMS = (
    ("Access you gave", "People, roles and accounts you gave access to a bucket keep it."),
    ("Request numbers", "They go on costing about {price} a month for each bucket that has them on."),
    (SCANNING, "New files go on being scanned, and AWS goes on charging for it."),
    ("Notifications", "Messages about files go on being sent."),
    ("Archive tiers", "Files no one opens go on moving to the archive. Getting one back can take hours."),
    ("Access points", "They go on working for everyone who uses them."),
    ("Copies, backups and reports", "They go on being made, and AWS goes on charging for them."),
    ("Locks", "A bucket’s lock can’t be turned off, before or after. Locked files stay locked until their time is up."),
)


def stays(settings: Any, scans: bool) -> dict[str, Any]:
    """scans: whether scanning may be on here. The caller says it, since after the disconnect the sign-in file that
    offered.scans reads is gone."""
    price = f"${settings.request_metrics_cents_per_month / 100:.2f}"
    return {"text": FIRST, "items": [{"title": title, "text": text.replace("{price}", price)} for title, text in ITEMS
                                     if scans or title != SCANNING]}
