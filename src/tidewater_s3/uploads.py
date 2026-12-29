"""Uploads that were started and never finished, with what they cost (tw-s3 uploads), on the person's own sign-in.

A large file goes to S3 in parts. When an upload is cut and not finished, S3 keeps the parts and charges for them, and no
list of files shows them. This lists them, the biggest cost first, and says when the bucket's own rule clears each one, or
that no rule does. It only reads: one call for the list, one for the rules and
one for each upload's parts. Carrying on is files.put_file's (put --resume); clearing is the bucket's rule, or the AWS
command the text names.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from itertools import islice
from typing import Any

from tidewater_toolkit.apply import error_code

from . import dates as DATES
from . import files as FILES
from . import prices as PRICES
from .express_name import is_express
from .lens import CLASS_PRICE, GIB
from .lifecycle import name_text, rules_in, scope
from .next_days import _due
from .overview import money, plural
from .recipe import day_words, lifecycle_summary
from .state import when_text

DEFAULT_LIMIT = 100
NOT_READ = ("AccessDenied", "403")
# S3 holds the parts of an upload to these two in Standard storage, and charges for that, until it is finished.
STAGED = ("GLACIER", "DEEP_ARCHIVE")


def monthly_cost(region: str, storage_class: str, size: int | None) -> float | None:
    """Dollars a month at list prices while the parts stay, or None when the size or the price is not known."""
    name = {"EXPRESS_ONEZONE": "ExpressOneZoneStorage", **CLASS_PRICE}.get("STANDARD" if storage_class in STAGED else storage_class)
    rate = PRICES.rate(region, name) if name else None
    return None if size is None or rate is None else round(size / GIB * rate, 4)


def rules_there(client: Any, bucket: str, owner: str) -> dict[str, Any] | None:
    """The bucket's lifecycle rules, {} when it has none, None when this sign-in may not read them."""
    try:
        return lifecycle_summary(client.get_bucket_lifecycle_configuration(Bucket=bucket, ExpectedBucketOwner=owner).get("Rules") or [])
    except Exception as e:
        if error_code(e) == "NoSuchLifecycleConfiguration":
            return {}
        if error_code(e) in NOT_READ:
            return None
        raise


def clearing(rules: dict[str, Any] | None) -> list[tuple[str, int, str]]:
    """(start of the names it covers, days, words) of each rule that is on and clears unfinished uploads."""
    out = []
    for ident, r in rules_in(rules).items():
        if (days := r.get("unfinished_upload_days")) and r.get("status", "Enabled") == "Enabled":
            f = r.get("filter") or {}
            out.append(((f.get("prefix") if f else r.get("prefix")) or "", days,
                        f"{scope(r)}, {day_words(days)} after the upload started (rule {name_text(ident)})"))
    return out


def list_uploads(client: Any, bucket: str, owner: str, region: str, prefix: str = "", *, limit: int = DEFAULT_LIMIT,
                 now: datetime | None = None) -> dict[str, Any]:
    """The first limit unfinished uploads in a folder ("" is the whole bucket), the biggest cost first."""
    if not 1 <= limit <= FILES.PAGE_MAX:
        raise FILES.FilesRefused(f"Give --limit from 1 to {FILES.PAGE_MAX}.")
    prefix = FILES.check_prefix(FILES.clean_prefix(prefix))
    now = now or datetime.now(timezone.utc)
    found = list(islice(FILES.unfinished_uploads(client, bucket, owner, prefix), limit + 1))
    while not found and prefix.startswith("/"):      # a slash in front is kept only for names that have one
        prefix = prefix[1:]
        found = list(islice(FILES.unfinished_uploads(client, bucket, owner, prefix), limit + 1))
    there = rules_there(client, bucket, owner)
    rules = clearing(there)

    def row(u: dict[str, Any]) -> dict[str, Any] | None:
        size = parts = None
        try:
            sent = FILES.sent_parts(client, bucket, owner, u["Key"], u["UploadId"])
            parts, size = len(sent), sum(p.get("Size", 0) for p in sent)
        except Exception as e:
            if error_code(e) == "NoSuchUpload":      # finished or cleared since it was listed
                return None
            if error_code(e) not in NOT_READ:
                raise
        cls = u.get("StorageClass") or "STANDARD"
        started = u.get("Initiated")
        # S3 counts from the start of the upload, not from its last part; of several rules the soonest counts.
        days = min((d for start, d, _ in rules if u["Key"].startswith(start)), default=None)
        clears = _due(started, days) if days and isinstance(started, datetime) else None
        return {"key": u["Key"], "upload_id": u["UploadId"], "started_at": FILES._iso(started),
                "days": DATES.days_since(started, now),
                "parts": parts, "bytes": size, "storage_class": cls, "monthly_cost": monthly_cost(region, cls, size),
                "clears_at": FILES._iso(clears) if clears else None, "overdue": bool(clears and clears <= now)}

    with ThreadPoolExecutor(FILES.HEADS_AT_ONCE) as pool:
        rows = [r for r in pool.map(row, found[:limit]) if r]
    rows.sort(key=lambda r: (-(r["monthly_cost"] or 0), -(r["bytes"] or 0), r["key"], not r["started_at"], r["started_at"]))
    return {"bucket": bucket, "region": region, "prefix": prefix, "count": len(rows), "more": len(found) > limit,
            "bytes": sum(r["bytes"] or 0 for r in rows),
            "monthly_cost": round(sum(r["monthly_cost"] or 0 for r in rows), 4),
            "rules_now": None if there is None else [words for _, _, words in rules], "uploads": rows}


def cost_words(cost: float | None) -> str:
    """A monthly cost in words. A cost above zero never reads as $0.00; None is not known."""
    if cost is None:
        return "cost not known"
    return "under $0.01 a month" if 0 < cost < 0.01 else f"{money(cost)} a month"


def _clears_words(r: dict[str, Any], known: bool) -> str:
    """When one upload goes by itself; "" when the rules could not be read."""
    if not known:
        return ""
    if r["clears_at"]:
        return ", due to be cleared at S3's next daily run" if r["overdue"] else f", cleared from {when_text(r['clears_at'])}"
    return ", no rule clears it"


def _rule_lines(doc: dict[str, Any]) -> list[str]:
    """The bucket's rules for unfinished uploads, and what to do when one is missing."""
    now, rows = doc["rules_now"], doc["uploads"]
    if now is None:
        return ["Whether a rule clears unfinished uploads here is not known: your sign-in may not read the bucket's rules "
                "(s3:GetLifecycleConfiguration). Without one, parts stay, and are charged, until someone clears them."]
    out = [f"Rule that clears unfinished uploads: {words}." for words in now]
    left = sum(not r["clears_at"] for r in rows)
    if not now:
        out = ["No rule on this bucket clears unfinished uploads: parts stay, and are charged, until someone clears them."]
    elif left:
        out.append(f"No rule covers {left} of the uploads listed: their parts stay, and are charged, until someone clears them.")
    if not now or left:
        out.append("On a bucket tw-s3 manages, tw-s3 check --fix-plan shows the plan that puts the recipe's rule back. On another "
                   "bucket, add a lifecycle rule in the S3 console that deletes incomplete multipart uploads.")
    return out


def uploads_text(doc: dict[str, Any], limit: int = DEFAULT_LIMIT) -> str:
    """The unfinished uploads of a bucket or folder as the terminal prints them: each with its size and cost, then what they cost
    together, which rule clears them and how to clear one by hand. limit: the --limit the list was made with."""
    where = f"s3://{doc['bucket']}/{FILES._visible(doc['prefix'])}"
    lines = [f"Unfinished uploads in {where}"]
    if doc.get("example"):
        lines.append(FILES.SAMPLE_NOTE)
    rows = doc["uploads"]
    if not rows:
        return "\n".join([*lines, "  none: no parts are left behind to pay for", *_rule_lines(doc)])
    for r in rows:
        size = (f"{plural(r['parts'], 'part')}, {FILES.size_words(r['bytes'])}" if r["parts"] is not None else
                "size not read")
        lines.append(f"  {FILES._visible(r['key']):<40}  {size}, {FILES.class_words(r['storage_class'])}, "
                     f"{cost_words(r['monthly_cost'])}, {'started ' if r['started_at'] else ''}{DATES.with_age(r['started_at'], r['days'])}"
                     f"{_clears_words(r, doc['rules_now'] is not None)}")
    unread = sum(r["parts"] is None for r in rows)
    unpriced = sum(r["parts"] is not None and r["monthly_cost"] is None for r in rows)
    if unread == len(rows):
        lines.append(f"Together: {plural(doc['count'], 'upload')}, size and cost not known.")
    else:
        lines.append(f"Together: {plural(doc['count'], 'upload')}, {FILES.size_words(doc['bytes'])}, "
                     f"{cost_words(None if unread + unpriced == len(rows) else doc['monthly_cost'])} at list prices ({PRICES.AS_OF}"
                     + ("" if PRICES.known_region(doc["region"], is_express(doc["bucket"])) else f", those of {PRICES.DEFAULT_REGION}") + ")"
                     + (f", without the {unread + unpriced} whose cost is not known." if unread + unpriced else "."))
    if unread:
        lines.append("Your sign-in may not read the parts of some uploads (s3:ListMultipartUploadParts).")
    if doc["more"]:
        lines.append(f"Stopped at --limit {limit}; there are more, and they are not in these numbers. "
                     "S3 lists them by name, so a bigger one may be among those. Name a folder"
                     + (f", or raise --limit (up to {FILES.PAGE_MAX})." if limit < FILES.PAGE_MAX else "."))
    bucket = FILES.shell_word(doc["bucket"])
    lines += _rule_lines(doc)
    lines.append("An upload may still be running, and a rule clears that one too. To carry one on after a cut, from the same file: "
                 "tw-s3 put --resume BUCKET FILE KEY. A big restore or class change that was stopped shows here too: run its command again")
    lines.append(f"To clear one now (its parts go for good, no file does): aws s3api abort-multipart-upload --bucket {bucket} --key KEY --upload-id ID (--json shows the IDs; "
                 "if a part was on its way, list again and clear it once more)")
    return "\n".join(lines)
