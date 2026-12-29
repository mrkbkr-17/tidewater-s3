"""The buckets nobody read, as the one list Costs shows from every tool (GET /v1/unused; the toolkit's unused.py has the
fields and checks them on the way out).

Made only from what the nightly check and the access-log pass kept (forgotten.py), so it costs nothing and asks AWS
nothing. A bucket is listed when forgotten.py calls it forgotten. Days are counted to the time of the last pass, not to
now: when the pass has not run for a while, no bucket becomes unused by that alone.

What is only partly known is said and gets no amount: a bucket whose newest logs could not be read, or that does not
send its access logs as set up, may have been read since. Nothing known at all is the state never or failed, not an empty list.

The list says which AWS account it is of by a mark, never by the number, so Costs does not add up two accounts. The nightly
check and the pass each keep the mark of the account that answered them.
"""

from __future__ import annotations

import math
import re
from typing import Any

from tidewater_toolkit.dates import read_kept

from . import forgotten as FORGOTTEN

FROM = "s3"
KEEP_TAG = "Keep"           # any value, as in the EC2 tool: kept on purpose, so not listed
MAX_THINGS = 2000           # the toolkit's limit; the dearest go first

OFF = "S3 does not look for unused buckets: reading the access logs is turned off in its settings."
NO_LOGS = "S3 cannot tell which buckets are unused: they keep no access logs yet."
NO_PASS = "S3 has not read the access logs yet. It does so each night, after its check."
NOT_READ = "S3 could not read the access logs last time. It tries again each night."
MOVED = ("S3 is connected to another AWS account since it last read the access logs. It reads them again each night, after "
         "its check.")
TOO_SHORT = "The access logs do not go back far enough yet to say which buckets are unused."


_MARK = re.compile(r"1\.[0-9a-f]{32}\.[0-9a-f]{32}")      # as the toolkit's check of the list takes it


def account_mark(account: str, state: Any = None) -> str | None:
    """The mark of this account to keep (the toolkit's unused.account_mark). state: the kept one is used again while it is of the
    same account, so two readings of one account have the same mark. None with a toolkit from before the mark, or when it
    cannot be made: the check goes on without it."""
    try:
        from tidewater_toolkit import costs, unused
        kept = [doc.get("account") for doc in (state.last_check() or {}, state.access_reads())] if state is not None else []
        for mark in dict.fromkeys(m for m in kept if isinstance(m, str)):
            if unused.same_account(mark, costs.fingerprint(account)):
                return mark
        return unused.account_mark(account)
    except Exception:  # noqa: BLE001 - never the reason a check fails
        return None


def _kept_mark(doc: Any) -> str | None:
    mark = doc.get("account") if isinstance(doc, dict) else None
    return mark if isinstance(mark, str) and _MARK.fullmatch(mark) else None


def nothing(state: str, words: str) -> dict[str, Any]:
    """The answer without a list: why there is none (state) and the words for it."""
    return {"from": FROM, "state": state, "words": words, "read_at": None, "things": []}


def amount(dollars: Any) -> str | None:
    """Dollars a month as the list takes them. None is not known; less than a cent keeps its digits, never 0.00."""
    if isinstance(dollars, bool) or not isinstance(dollars, (int, float)) or not math.isfinite(dollars) or not 0 <= dollars < 1e9:
        return None
    return f"{dollars:.2f}" if dollars >= 0.005 or dollars == 0 else f"{dollars:.10f}"


def _owner(entry: dict[str, Any]) -> str | None:
    """The Owner tag; None when there is none, or when the list could not take it (an ARN, a control character)."""
    owner = entry.get("owner")
    if not isinstance(owner, str) or not owner.strip() or len(owner) > 256 or not owner.isprintable() or "arn:aws" in owner.lower():
        return None
    return owner


def _why(row: dict[str, Any]) -> str:
    """The row's own line; one that S3 is not sure of says why in it."""
    if row["state"] == FORGOTTEN.NOT_SURE or amount(row["dollars"]) is not None:
        return row["line"]
    return f"{row['line']}. Its size is not known yet"


def listed(same_as: Any, plugin_id: str, reads: Any, buckets: list[dict[str, Any]], sizes: dict[str, Any], after_days: int,
           check_mark: Any = None) -> dict[str, Any]:
    """The list. same_as: the toolkit's function for a fingerprint. reads: what the pass kept; buckets: the last check's;
    check_mark: the mark kept with that check. A pass from before the mark has none, and then the list has none."""
    at = read_kept(reads.get("at"), needs_zone=True) if isinstance(reads, dict) else None
    if at is None:
        return nothing("never", NO_PASS)
    mark = _kept_mark(reads)
    if mark and mark != check_mark:      # the buckets are of one account and their reads of another
        return nothing("never", MOVED)
    # A directory bucket (S3 Express) keeps no access logs, so nothing is known of its reads.
    entries = {b["bucket"]: b for b in buckets if b.get("kind") != "express"}
    found = FORGOTTEN.summary(reads, entries.values(), at, after_days, sizes)
    states = {r["state"] for r in found["rows"]}
    if found["value"] is None and states and FORGOTTEN.NOT_SURE not in states:
        return nothing("failed", NOT_READ) if found["errors"] else nothing(
            "never", NO_LOGS if states == {"not-logged"} else TOO_SHORT if "not-read-yet" in states else NO_PASS)
    things = []
    for row in found["rows"]:
        name = row["bucket"]
        entry = entries[name]
        if row["state"] not in ("forgotten", FORGOTTEN.NOT_SURE) or KEEP_TAG in (entry.get("tags") or {}):
            continue
        things.append({
            "id": f"{FROM}:{name}", "same_as": [same_as(f"arn:aws:s3:::{name}")], "name": name, "kind": "Bucket",
            "why": _why(row), "region": entry.get("region") or None, "project": None, "owner": _owner(entry),
            "amount": None if row["state"] == FORGOTTEN.NOT_SURE else amount(row["dollars"]),
            # The Buckets tab with this bucket's card open (the console's ?open=ROW).
            "url": f"/p/{plugin_id}/{plugin_id}?open={name}"})
    things.sort(key=lambda t: (t["amount"] is None, -float(t["amount"] or 0), t["name"]))
    return {"from": FROM, "state": "ok", "words": "", "read_at": reads["at"], "things": things[:MAX_THINGS],
            **({"account": mark} if mark else {})}
