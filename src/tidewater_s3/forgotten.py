"""Forgotten buckets: each managed bucket's last read, from the S3 server access logs the recipe already turns on.

A nightly pass (run after the nightly check saves its result, tw-s3 check --save) reads each bucket's new access-log
files under s3/BUCKET/ in its region's access-log bucket (recipe.py sets that prefix) and keeps counts and dates
only: per bucket and day, how many reads and writes succeeded, the last day it was read and written, and how far
the logs go back. Nothing else from a log line is kept or logged: no object keys, addresses, requesters, user
agents or request ids. Opening a page asks AWS nothing; it reads what the pass kept (access-reads.json in the
state folder).

A bucket is forgotten when nobody has read it in forgotten_after_days (90 by default): its last read is that old, or its logs go back that far with no read at all. A bucket whose logs do
not go back that far and has no read yet is "not read yet", never a zero. One whose newest logs are not read is "not sure" and not counted. Reads by the tool's own backup and
replication roles (AWS Backup and S3 replication copy every object) are not someone reading the bucket.

The pass goes on from the last log file it read (S3 names log files by time, so key order is time order) and
stops at MAX_FILES files or MAX_BYTES bytes a night, all buckets together, then goes on the next night ("cut").
The first pass starts forgotten_after_days back. Plain functions over plain data; tests feed made-up log files.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Iterable

from tidewater_toolkit import money as MONEY
from tidewater_toolkit.apply import error_code
from tidewater_toolkit.aws import every_page
from tidewater_toolkit.measure import counted as plural

from . import trouble as TR
from .state import UNCHECKED, when_text

LOG_ROOT = "s3/"                  # the recipe's access-log prefix is s3/BUCKET/ (recipe.py)
KEEP_DAYS = 400                   # daily counts kept per bucket (the last read date is kept for good)
MAX_FILES = 20_000                # log files read a night, all buckets together
MAX_BYTES = 512 * 1024 * 1024     # bytes read a night, all buckets together
LIST_PAGE = 1000

# Successful object reads: a download (whole or a range) and the source side of a copy. HEAD and listings only
# look at names and sizes, so they are not reads of the data.
READS = frozenset({"REST.GET.OBJECT", "REST.COPY.OBJECT_GET"})
WRITES = frozenset({"REST.PUT.OBJECT", "REST.POST.OBJECT", "REST.COPY.OBJECT", "REST.POST.UPLOAD"})
# S3 names a log file TargetPrefix + YYYY-mm-DD-HH-MM-SS-UniqueString (the simple format the recipe uses).
FILE_RE = re.compile(r"(?P<day>\d{4}-\d{2}-\d{2})-\d{2}-\d{2}-\d{2}-[A-Za-z0-9]+")
DAY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
TOKEN_RE = re.compile(r'"[^"]*"|\[[^\]]*\]|\S+')
TIME_RE = re.compile(r"\[(\d{2})/([A-Za-z]{3})/(\d{4}):(\d{2}):(\d{2}):(\d{2}) ([+-]\d{4})\]")
MONTHS = {m: i for i, m in enumerate(("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov",
                                      "Dec"), 1)}
NOT_SURE = "not-sure"             # no read is known for so long, and it may have been read without S3 knowing
SEE_WHY = " To see why, run tw-s3 reads."      # left out where tw-s3 reads says it: the reasons stand under it
STATES = ("forgotten", NOT_SURE, "in-use", "not-read-yet", "waiting", "not-logged")


# ------------------------------------------------------------------ reading one log file

def _day_of(stamp: str) -> str | None:
    """'[06/Feb/2026:00:00:38 +0000]' -> '2026-02-06', the day in UTC; None when it is not such a time."""
    m = TIME_RE.fullmatch(stamp)
    if not m or m[2] not in MONTHS:
        return None
    try:
        zone = datetime.strptime(m[7], "%z").tzinfo
        t = datetime(int(m[3]), MONTHS[m[2]], int(m[1]), int(m[4]), int(m[5]), int(m[6]), tzinfo=zone)
    except ValueError:
        return None
    return t.astimezone(timezone.utc).date().isoformat()


def own_roles(settings: Any) -> tuple[str, ...]:
    """The role names whose reads are the tool's own (AWS Backup and S3 replication copy every object)."""
    return tuple(n for n in (getattr(settings, "backup_role_name", ""), getattr(settings, "replication_role_name", ""))
                 if n)


def _own(requester: str, roles: tuple[str, ...]) -> bool:
    return any(f":assumed-role/{r}/" in requester or requester.endswith(f":role/{r}") for r in roles)


def parse(text: str, bucket: str, roles: tuple[str, ...] = ()) -> tuple[dict[str, list[int]], int]:
    """({day: [reads, writes]}, lines skipped) from one access-log file of one bucket. Only successful reads and
    writes count (a refused read is not a read); lines of another bucket, the tool's own roles' reads and lines that
    are not access-log lines are left out. Nothing but the counts leaves this function."""
    days: dict[str, list[int]] = {}
    skipped = 0
    for line in text.splitlines():
        if not line.strip():
            continue
        f = TOKEN_RE.findall(line)
        if len(f) < 10 or f[1] != bucket:
            skipped += 1
            continue
        day = _day_of(f[2])
        if day is None or not f[9].isascii() or not f[9].isdigit():
            skipped += 1
            continue
        code = int(f[9])
        ok = 200 <= code < 300 or code == 304
        slot = 0 if f[6] in READS else 1 if f[6] in WRITES else None
        if slot is None or not ok or (slot == 0 and _own(f[4], roles)):
            continue
        days.setdefault(day, [0, 0])[slot] += 1
    return days, skipped


# ------------------------------------------------------------------ the reader (only s3/ of a log bucket)

class LogReader:
    """Lists and fetches only under s3/ of one access-log bucket; any other key is refused before AWS is asked."""

    def __init__(self, client: Any, bucket: str) -> None:
        self._client, self.bucket = client, bucket

    @staticmethod
    def _check(key: str) -> None:
        if not key.startswith(LOG_ROOT) or ".." in key:
            raise PermissionError("the access-log reader reads only the s3/ folder of the log bucket")

    def pages(self, prefix: str, start_after: str) -> Iterable[list[tuple[str, int]]]:
        """[(key, size)] a page at a time, in key order (as S3 lists them), after start_after."""
        self._check(prefix)
        for page in every_page(self._client.list_objects_v2, sent="ContinuationToken", got="NextContinuationToken",
                               first={"StartAfter": start_after}, repeated=ValueError("Repeated listing page"),
                               Bucket=self.bucket, Prefix=prefix, MaxKeys=LIST_PAGE):
            yield [(o["Key"], int(o.get("Size") or 0)) for o in page.get("Contents") or []]

    def get(self, key: str) -> bytes:
        """One log file whole, as S3 has it (not decoded)."""
        self._check(key)
        return self._client.get_object(Bucket=self.bucket, Key=key)["Body"].read()


# ------------------------------------------------------------------ what is kept

def prefix(bucket: str) -> str:
    """The folder of the log bucket that holds one bucket's access logs."""
    return f"{LOG_ROOT}{bucket}/"


def is_day(d: Any) -> bool:
    """Whether d is a real day written YYYY-MM-DD, as the kept file has them."""
    if not isinstance(d, str) or not DAY_RE.fullmatch(d):
        return False
    try:
        date.fromisoformat(d)
    except ValueError:
        return False
    return True


def _count(x: Any) -> bool:
    return isinstance(x, int) and not isinstance(x, bool) and x >= 0


def entry(doc: Any, name: str) -> dict[str, Any]:
    """A bucket's kept entry with wrong-shaped parts dropped (a damaged file reads as nothing kept)."""
    buckets = doc.get("buckets") if isinstance(doc, dict) else None
    e = buckets.get(name) if isinstance(buckets, dict) else None
    if not isinstance(e, dict):
        return {}
    days = e.get("days") if isinstance(e.get("days"), dict) else {}
    out: dict[str, Any] = {"days": {d: list(v) for d, v in days.items()
                                    if is_day(d) and isinstance(v, list) and len(v) == 2 and all(map(_count, v))}}
    for k in ("from", "through", "last_read", "last_write"):
        if is_day(e.get(k)):
            out[k] = e[k]
    if isinstance(e.get("after"), str) and e["after"].startswith(prefix(name)):
        out["after"] = e["after"]
    if e.get("logged") is False:
        out["logged"] = False
    if e.get("cut") is True:
        out["cut"] = True
    if isinstance(e.get("turn"), str):
        out["turn"] = e["turn"]
    return out


# ------------------------------------------------------------------ the nightly pass

def read_logs(reader_for: Callable[[str, str], Any], buckets: Iterable[dict[str, Any]], settings: Any,
              kept: Any, now: datetime, *, max_files: int = MAX_FILES, max_bytes: int = MAX_BYTES) -> dict[str, Any]:
    """For each managed bucket of the last check ({bucket, region}) whose region has an access-log bucket in the
    settings, read its log files after the last one read and add their counts to what was kept.
    reader_for(region, log_bucket) -> LogReader. Returns the document to keep:
    {at, after_days, "buckets": {name: {from, through, after, last_read, last_write, days, turn, cut?, logged?}},
     "errors": [{bucket, region, error, details?, support?}], files, bytes, skipped_lines, cut?}.
    The bucket whose turn was longest ago goes first, so a busy one that uses up a night never keeps the others waiting for good.
    A bucket gone from the check is dropped; one whose logs could not be read keeps what it had."""
    after_days = int(getattr(settings, "forgotten_after_days", 90))
    today = now.astimezone(timezone.utc).date()
    first_day = (today - timedelta(days=after_days)).isoformat()
    oldest_kept = (today - timedelta(days=KEEP_DAYS)).isoformat()
    roles = own_roles(settings)
    logs = getattr(settings, "access_log_buckets", {}) or {}
    out: dict[str, Any] = {"at": now.astimezone(timezone.utc).isoformat(timespec="seconds"), "after_days": after_days,
                           "buckets": {}, "errors": [], "files": 0, "bytes": 0, "skipped_lines": 0}
    readers: dict[tuple[str, str], Any] = {}
    budget = {"files": max_files, "bytes": max_bytes}
    pairs = sorted({(b["bucket"], b.get("region") or "") for b in buckets
                    if isinstance(b, dict) and isinstance(b.get("bucket"), str) and b["bucket"]
                    and b.get("status") != "missing"}, key=lambda pair: _turn(entry(kept, pair[0]), *pair))
    for name, region in pairs:
        e = entry(kept, name)
        e.pop("cut", None)
        log = logs.get(region)
        if not log:
            e.setdefault("days", {})
            e["logged"] = False
            out["buckets"][name] = e
            continue
        e.pop("logged", None)
        if budget["files"] > 0:
            e["turn"] = out["at"]
        try:
            if (region, log) not in readers:
                readers[(region, log)] = reader_for(region, log)
            _read_bucket(readers[(region, log)], name, e, first_day, roles, budget, out)
        except Exception as ex:    # kept as a code, never raised: the check that ran first is already saved.
            # Never AWS's message: it can hold role sessions and accounts.
            # With the request ID and time of AWS's own answer to this tool's call, for a support case; nothing of a
            # log line.
            out["errors"].append(TR.row_support({"bucket": name, "region": region, "error": error_code(ex)}, ex))
        e["days"] = {d: v for d, v in sorted(e.get("days", {}).items()) if d >= oldest_kept}
        out["buckets"][name] = e
    if any(e.get("cut") for e in out["buckets"].values()):
        out["cut"] = True
    return out


def _turn(e: dict[str, Any], name: str, region: str) -> tuple[str, bool, str, str]:
    """The order of a night: the longest without a turn first, then those that were read to the end."""
    return e.get("turn", ""), bool(e.get("cut")), name, region


def _read_bucket(reader: Any, name: str, e: dict[str, Any], first_day: str, roles: tuple[str, ...],
                 budget: dict[str, int], out: dict[str, Any]) -> None:
    """Reads on from e["after"] (or first_day), changing e as each file is read, so a failure part-way keeps what
    was read before it and the next night starts after the last file counted."""
    days = e.setdefault("days", {})
    start = e.get("after") or f"{prefix(name)}{first_day}"
    for page in reader.pages(prefix(name), start):
        for key, size in page:
            m = FILE_RE.fullmatch(key[len(prefix(name)):])
            if not m or not is_day(m["day"]):
                continue    # not a log file S3 named (a folder marker, a file put there by hand)
            if budget["files"] <= 0 or size > budget["bytes"]:
                e["cut"] = True
                budget["files"] = 0
                return
            raw = reader.get(key)
            budget["files"] -= 1
            budget["bytes"] -= size
            out["files"] += 1
            out["bytes"] += size
            counts, skipped = parse(raw.decode("utf-8", "replace"), name, roles)
            out["skipped_lines"] += skipped
            for day, (r, w) in counts.items():
                slot = days.setdefault(day, [0, 0])
                slot[0] += r
                slot[1] += w
                if r and day > e.get("last_read", ""):
                    e["last_read"] = day
                if w and day > e.get("last_write", ""):
                    e["last_write"] = day
            if m["day"] < e.get("from", "9999-12-31"):
                e["from"] = m["day"]
            if m["day"] > e.get("through", ""):
                e["through"] = m["day"]
            e["after"] = key


# ------------------------------------------------------------------ the Forgotten tile and its pop-up

def _ago(days: int) -> str:
    return "today" if days == 0 else "yesterday" if days == 1 else f"{days:,} days ago"


def bucket_state(e: dict[str, Any], today: date, after_days: int) -> dict[str, Any]:
    """One bucket: {state, days, covered, line}. state: forgotten, in-use, not-read-yet, waiting (no log file read
    yet) or not-logged (no access-log bucket in its region). days: since its last read, None when none is known;
    covered: days its logs go back."""
    if e.get("logged") is False:
        return {"state": "not-logged", "days": None, "covered": None, "line": "No access logs in its region"}
    if not e.get("from"):
        return {"state": "waiting", "days": None, "covered": None, "line": "Access logs not read yet"}
    covered = max(0, (today - date.fromisoformat(e["from"])).days)
    last = e.get("last_read")
    if last:
        days = max(0, (today - date.fromisoformat(last)).days)
        return {"state": "forgotten" if days >= after_days else "in-use", "days": days, "covered": covered,
                "line": f"Last read {_ago(days)}"}
    if covered >= after_days:
        return {"state": "forgotten", "days": None, "covered": covered,
                "line": f"No reads in the {plural(covered, 'day')} its logs cover"}
    return {"state": "not-read-yet", "days": None, "covered": covered,
            "line": "Not read yet" + (f" (its logs cover {plural(covered, 'day')})" if covered else "")}


def doubt(bucket: dict[str, Any], e: dict[str, Any], failed: bool) -> str:
    """Why the bucket may have been read without S3 knowing; "" when nothing speaks for it. bucket: the last check's; e: its kept entry."""
    if bucket.get("status") == UNCHECKED:
        return "the last check could not read this bucket"
    if any(isinstance(d, dict) and d.get("setting") == "logging" for d in bucket.get("differences") or []):
        return "its access logs are not set up as they should be"
    if failed or e.get("cut"):
        return "its newest access logs are not read yet"
    return ""


def summary(kept: Any, buckets: Iterable[dict[str, Any]], now: datetime, after_days: int = 90,
            sizes: dict[str, tuple[float | None, float | None]] | None = None) -> dict[str, Any]:
    """The Forgotten tile and its pop-up, from the kept pass and the last check's managed buckets. One function, so
    the tile, the pop-up, Home and tw-s3 reads agree. sizes: bucket -> (GB, dollars a month), when known.
    {value: N or None, unit, line, gb, dollars, forgotten: [names], rows: [{bucket, state, days, covered, line,
    last_read, logged_since, gb, dollars}], as_of, errors, after_days}. value is None (never a zero standing in for
    unknown) until some bucket's logs have been read and cover enough days to say."""
    sizes = sizes or {}
    today = now.astimezone(timezone.utc).date()
    known = isinstance(kept, dict) and isinstance(kept.get("buckets"), dict)
    errors = [{**x, "why": TR.code_words(x.get("error"))}      # error is AWS's code, for scripts
              for x in (kept.get("errors") if isinstance(kept, dict) else None) or []
              if isinstance(x, dict) and isinstance(x.get("bucket"), str)]
    failed = {x["bucket"] for x in errors}
    rows = []
    for b in buckets:
        name = b.get("bucket") if isinstance(b, dict) else None
        if not isinstance(name, str) or not name or b.get("status") == "missing":
            continue
        e = entry(kept, name) if known else {}
        st = bucket_state(e, today, after_days)
        if st["state"] == "forgotten" and (why := doubt(b, e, name in failed)):
            st = {**st, "state": NOT_SURE, "line": f"Not sure: {why}. {st['line']}"}
        gb, dollars = sizes.get(name, (None, None))
        rows.append({"bucket": name, **st, "last_read": e.get("last_read"), "logged_since": e.get("from"),
                     "gb": gb, "dollars": dollars})
    order = {s: i for i, s in enumerate(STATES)}
    rows.sort(key=lambda r: (order[r["state"]], -(r["days"] if r["days"] is not None else r["covered"] or 0),
                             r["bucket"]))
    forgotten = [r for r in rows if r["state"] == "forgotten"]
    gb = [r["gb"] for r in forgotten if isinstance(r["gb"], (int, float))]
    money = [r["dollars"] for r in forgotten if isinstance(r["dollars"], (int, float))]
    out: dict[str, Any] = {"after_days": after_days, "rows": rows, "forgotten": [r["bucket"] for r in forgotten],
                           "gb": round(sum(gb), 3) if gb else None, "dollars": round(sum(money), 2) if money else None,
                           "as_of": kept.get("at") if isinstance(kept, dict) and isinstance(kept.get("at"), str) else None,
                           "errors": errors, "value": None, "unit": None}
    sure = [r for r in rows if r["state"] in ("forgotten", "in-use")]
    if forgotten:
        line = f"No reads in {after_days}+ days"
        if out["dollars"] is not None:
            line += f" · {MONEY.dollars(out['dollars'], whole_from=20)} a month"
    elif sure:
        unsure = len(rows) - len(sure)
        line = (f"Every bucket read in the last {after_days} days" if not unsure else
                f"{plural(len(sure), 'bucket')} read in the last {after_days} days · {unsure} not known yet")
    elif any(r["state"] == "not-read-yet" for r in rows):
        longest = max(r["covered"] or 0 for r in rows if r["state"] == "not-read-yet")
        line = f"Not read yet: the access logs cover {plural(longest, 'day')} of {after_days}"
    elif errors:
        line = f"The access logs could not be read.{SEE_WHY}"
    elif any(r["state"] == NOT_SURE for r in rows):
        line = "Not sure yet: Tidewater couldn't read some access logs"
    elif any(r["state"] == "waiting" for r in rows):
        line = "Read from the access logs each night, after the check"
    elif rows:
        line = "There is no log bucket yet. To make one, run tw-s3 setup --log-buckets."
    else:
        line = "No buckets yet"
    if forgotten or sure:
        out.update(value=len(forgotten), unit="bucket" if len(forgotten) == 1 else "buckets")
    out["line"] = line
    return out


def sizes_from(hist: dict[str, Any]) -> dict[str, tuple[float | None, float | None]]:
    """bucket -> (GB, dollars a month) from each bucket's newest day in the daily history (history.History.read)."""
    out: dict[str, tuple[float | None, float | None]] = {}
    for name, b in (hist.get("buckets") or {}).items():
        days = b.get("days") or {}
        if days:
            row = days[max(days)]
            out[name] = (row[0], row[2])
    return out


def run_pass(state: Any, settings: Any, aws: Any, now: datetime, mark: str | None = None) -> dict[str, Any] | None:
    """The nightly pass after the check is saved: reads on from what was kept and keeps the new document. None when
    turned off, there is no AWS reader (sample mode) or no check result to read buckets from. Never raises.
    mark: the mark of the account that answers (not_in_use.account_mark), kept beside "at" for the list Costs shows."""
    if not getattr(settings, "access_log_reads", False) or not hasattr(aws, "log_reader"):
        return None
    try:
        last = state.last_check() or {}
        buckets = (last.get("result") or {}).get("buckets") if isinstance(last.get("result"), dict) else None
        if not isinstance(buckets, list):
            return None
        doc = read_logs(aws.log_reader, buckets, settings, state.access_reads(), now)
        if mark:
            doc["account"] = mark
        state.save_access_reads(doc)
        return doc
    except Exception:
        return None     # the check is already saved; the next night tries again


def text(found: dict[str, Any], on: bool = True) -> str:
    """tw-s3 reads: the tile's line, then one line per bucket (counts and dates only)."""
    lines = [f"Forgotten (no reads in {found['after_days']} days): "
             + (plural(found["value"], "bucket") if found.get("value") is not None else "not known yet")
             + f". {found['line'].removesuffix(SEE_WHY).rstrip('.')}."]
    if not on:
        lines.append("Reading the access logs is turned off (setting access_log_reads).")
    if found.get("as_of"):
        lines.append(f"Access logs read {when_text(found['as_of'])}.")
    for r in found["rows"]:
        bits = [r["line"]]
        if r.get("logged_since"):
            bits.append(f"logs from {r['logged_since']}")
        if isinstance(r.get("dollars"), (int, float)):
            bits.append(f"{MONEY.dollars(r['dollars'], whole_from=20)} a month")
        lines.append(f"  {r['bucket']}: {r['state']} · " + " · ".join(bits))
    for e in found.get("errors") or []:
        lines.append(f"  {e['bucket']}: access logs could not be read. {e.get('why') or TR.code_words(e.get('error'))}")
        if isinstance(e.get("support"), dict) and e["support"].get("request_id"):
            lines.append(f"      {TR.support_words(e['support'])}")
    return "\n".join(lines)
