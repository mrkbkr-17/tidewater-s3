"""What broke in the last 7 days, for the console's Weekly summary, and since when a thing under Needs you is so.

    GET /v1/pages/broke

Three things that do not work while they last, each from what S3 reads anyway: AWS is asked nothing for it.

- sign-in: AWS refuses the tool's own sign-in or role (aws.AwsAccess.connection_lost). Noted by the service, which looks every
  few minutes (web.BucketsTool.recover).
- key: S3 cannot use a bucket's encryption key (key_health.py), as a check found it.
- copies: something stops S3 from copying a bucket's files (replication_health.py), as a check found it.

A check keeps only how things are, so each check that is kept notes in a file of its own (state.BROKE_FILE) what is broken and what
works again, from the first one after the update. All are seen some time after they happened, so every time is "or before". What broke
and worked again between two looks is not known. What is not known is left out or said in "unread", never made up.

Two more are noted only for since(): an old permission on a key, and a bucket open to everyone. They work, so they did not break.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

from . import exposure as EXPOSURE
from . import history as HISTORY
from . import key_health as KEYS
from . import need_kinds as NEEDS
from . import replication_health as COPIES
from .grants import OLD_KEY
from .state import UNCHECKED, iso, kept_seconds, parse_iso

PATH = "/v1/pages/broke"
DAYS = 7
DAY = 86400
KEPT = 35 * DAY                 # how long a note stays after it is over
MOST = 2000                     # items in one answer
SIGN_IN, KEY, COPY = KINDS = ("sign-in", "key", "copies")
OLD, OPEN = "old-key", "open"   # noted for since() only
OF_NEED = {NEEDS.BACKUP: COPY, NEEDS.KEY: KEY, NEEDS.OLD_ACCESS: OLD, NEEDS.PUBLIC: OPEN}
WHAT = {SIGN_IN: "Tidewater could not sign in to AWS", KEY: "S3 could not use the encryption key", COPY: "Files were not copied"}
NO_KEY_LOOK = ("KMS key could not be looked at", "this tool may not see whether it is on")      # a check's words, key_health.py
NO_COPIES_LOOK = "replication could not be looked at"                                           # and replication_health.py


# ------------------------------------------------------------ what is noted

def sound(doc: Any) -> dict[str, Any]:
    """The notes as the file has them, without what cannot be used."""
    doc = doc if isinstance(doc, dict) else {}
    begun, rows = doc.get("from"), doc.get("rows")
    return {"from": {k: v for k, v in begun.items() if kept_seconds(v) is not None} if isinstance(begun, dict) else {},
            "rows": [dict(r) for r in rows if isinstance(r, dict) and r.get("kind") in (*KINDS, OLD, OPEN) and isinstance(r.get("detail"), str)
                     and (r["kind"] == SIGN_IN or isinstance(r.get("bucket"), str)) and kept_seconds(r.get("start")) is not None
                     and (r.get("end") is None or kept_seconds(r["end"]) is not None)] if isinstance(rows, list) else []}


def _words_of(entry: Mapping[str, Any], setting: str) -> str:
    return next((str(d.get("found")) for d in entry.get("differences") or [] if isinstance(d, dict) and d.get("setting") == setting), "")


def _wrong_now(entry: Any) -> dict[str, str]:
    """What a check's entry says is wrong now: kind -> the check's few words. None of it for a bucket it could not read."""
    if not isinstance(entry, dict) or entry.get("status") in (UNCHECKED, "missing"):
        return {}
    out = {KEY: _words_of(entry, KEYS.SETTING)} if KEYS.broken(entry) else {}
    out.update({kind: words for kind, setting in ((COPY, COPIES.SETTING), (OLD, OLD_KEY)) if (words := _words_of(entry, setting))})
    if EXPOSURE.lets_anyone_in(entry.get("exposure")):
        out[OPEN] = "open"
    return out


def _not_seen(entry: Mapping[str, Any], kind: str) -> bool:
    """Whether the check could not tell: what was broken there is then not taken for working again."""
    said = str(entry.get("message") or "")
    return (entry.get("status") not in ("ok", "differs") or kind == KEY and any(w in said for w in NO_KEY_LOOK)
            or kind == COPY and NO_COPIES_LOOK in said)


def _buckets(result: Any) -> dict[str, dict[str, Any]]:
    listed = result.get("buckets") if isinstance(result, dict) else None
    return {b["bucket"]: b for b in listed if isinstance(b, dict) and isinstance(b.get("bucket"), str)} if isinstance(listed, list) else {}


def after_check(doc: Any, result: Any, before: Mapping[str, Any] | None, now: float) -> dict[str, Any]:
    """The notes after a check that ran. before: the check kept until now; what it had found already began by then."""
    had, found, was = sound(doc), _buckets(result), _buckets((before or {}).get("result"))
    at, was_at = iso(now), kept_seconds((before or {}).get("at"))
    rows, still = [], set()
    for r in had["rows"]:
        if r["end"] is None and r["kind"] != SIGN_IN:
            entry = found.get(r["bucket"])
            if entry is None or entry.get("status") == "missing":
                continue            # the bucket is gone: neither broken nor working again
            words = _wrong_now(entry).get(r["kind"])
            if words is None and not _not_seen(entry, r["kind"]):
                r["end"] = at
            else:
                r["detail"] = words or r["detail"]
                still.add((r["kind"], r["bucket"]))
        if r["end"] is None or parse_iso(r["end"]) >= now - KEPT:
            rows.append(r)
    for name, entry in found.items():
        for kind, words in _wrong_now(entry).items():
            if (kind, name) not in still:
                earlier = was_at is not None and was_at < now and kind in _wrong_now(was.get(name))
                rows.append({"kind": kind, "bucket": name, "region": entry.get("region"), "start": iso(was_at) if earlier else at,
                             "end": None, "detail": words})
    return {"from": {**had["from"], "check": had["from"].get("check") or at}, "rows": rows}


def after_look(doc: Any, lost: Mapping[str, Any] | None, back: datetime | None, now: float) -> dict[str, Any]:
    """The notes after a look at the sign-in. lost: {at, words} while AWS refuses it; back: when a call first worked after that, or
    since this process began. None: no call worked yet, which is not known to be well."""
    out = sound(doc)
    began = lost["at"].timestamp() if lost else None
    row = next((r for r in out["rows"] if r["kind"] == SIGN_IN and r["end"] is None), None)
    if row and back is not None and back.timestamp() >= int(parse_iso(row["start"])) and (began is None or back.timestamp() <= began):
        row["end"], row = iso(back.timestamp()), None
    if lost and began is not None and row is None:
        out["rows"].append({"kind": SIGN_IN, "start": iso(began), "end": None, "detail": str(lost.get("words") or "")})
    out["from"].setdefault(SIGN_IN, iso(now))
    return out


# ------------------------------------------------------------ the answer

def _said(at: float) -> str:
    t = datetime.fromtimestamp(at, timezone.utc)
    return f"{t:%A} {t.day} {t:%B}, {t:%H:%M} UTC"


def _item(r: Mapping[str, Any]) -> dict[str, Any]:
    kind, bucket = r["kind"], r.get("bucket")
    why = (r["detail"] or "AWS refused the sign-in." if kind == SIGN_IN else f"The check found its key {r['detail']}." if kind == KEY else
           f"The check found {r['detail']}.")
    return {"id": f"{kind}:{bucket or 'aws'}:{r['start']}", "kind": kind, "thing": bucket or "AWS sign-in",
            "region": r.get("region") if isinstance(r.get("region"), str) else None, "what": WHAT[kind], "why": why,
            "start": r["start"], "start_or_before": True, "end": r["end"], "end_or_before": r["end"] is not None,
            "page": f"/v1/pages/buckets/{quote(bucket, safe='')}" if bucket else "/v1/pages/overview"}


def _missing(last: Mapping[str, Any] | None, now: float, stale_hours: float) -> list[str]:
    """What may be missing, a sentence each."""
    at = kept_seconds((last or {}).get("at"))
    if at is None or not (last or {}).get("result"):
        return ["S3 has not checked its buckets yet, so what broke there is not known."]
    out, entries = [], _buckets(last["result"])     # type: ignore[index]
    if last.get("error"):       # type: ignore[union-attr]
        out.append(f"The last check could not run, so something that broke since {_said(at)} may be missing.")
    elif now - at > stale_hours * 3600:
        out.append(f"The last check was on {_said(at)}, so something that broke since may be missing.")
    errors = last["result"].get("errors")       # type: ignore[index]
    unread = {e.get("bucket") or f"region {e.get('region')}" for e in errors if isinstance(e, dict)} if isinstance(errors, list) else set()
    unread |= {n for n, e in entries.items() if e.get("status") == UNCHECKED}
    if unread:
        out.append(f"The last check could not read everything ({len(unread):,} not read), so something that broke there may be missing.")
    if n := sum(1 for name, e in entries.items() if name not in unread and e.get("status") in ("ok", "differs")
                and (_not_seen(e, KEY) or _not_seen(e, COPY))):
        out.append(f"The key or the copies of {n:,} {'bucket' if n == 1 else 'buckets'} could not be checked, so something that broke "
                   "there may be missing.")
    return out


def answer(notes: Any, last: Mapping[str, Any] | None, now: float, stale_hours: float, sees_sign_in: bool = True) -> dict[str, Any]:
    """GET /v1/pages/broke, from the notes and the last check. sees_sign_in: whether this AWS access says when it is refused."""
    doc, week, there = sound(notes), now - DAYS * DAY, _buckets((last or {}).get("result"))
    looks = [k for k in KINDS if k != SIGN_IN or sees_sign_in]
    rows = [r for r in doc["rows"] if r["kind"] in looks
            and (parse_iso(r["end"]) >= week if r["end"] else r["kind"] == SIGN_IN or r["bucket"] in there)]
    rows.sort(key=lambda r: (parse_iso(r["start"]), str(r.get("bucket"))), reverse=True)
    rows.sort(key=lambda r: r["end"] is not None)
    missing = _missing(last, now, stale_hours)
    if len(rows) > MOST:
        missing.append(f"{len(rows) - MOST:,} more are not listed here.")
    begun = [doc["from"].get("check"), *([doc["from"].get(SIGN_IN)] if sees_sign_in else [])]
    read = kept_seconds((last or {}).get("at")) if (last or {}).get("result") else None
    return {"contract": "v1", "kind": "broke", "title": "What broke", "days": DAYS, "by": "time", "looks_for": looks,
            "first": max(begun, key=parse_iso) if all(begun) else None, "last": iso(now), "read_at": iso(read) if read is not None else None,
            "unread": " ".join(missing) or None, "items": [_item(r) for r in rows[:MOST]]}


def sample(last: Mapping[str, Any] | None, now: float, stale_hours: float, example: str = "") -> dict[str, Any]:
    """A made-up week on the sample's own buckets: two things that work again. ?example=empty: nothing broke; wrong: AWS refuses the
    sign-in since three hours."""
    hour = now - now % 3600

    def ago(days: float) -> str:
        return iso(hour - days * DAY)
    names = [(n, e.get("region")) for n, e in _buckets((last or {}).get("result")).items() if e.get("status") == "ok"][:2]
    made_up = ((KEY, "disabled", 2, 1), (COPY, "1 cause that stops copies", 5, 4))
    rows: list[dict[str, Any]] = [] if example == "empty" else [
        {"kind": kind, "bucket": n, "region": region, "start": ago(a), "end": ago(b), "detail": words}
        for (n, region), (kind, words, a, b) in zip(names, made_up)]
    if example == "wrong":
        rows.append({"kind": SIGN_IN, "start": iso(hour - 3 * 3600), "end": None, "detail": "AWS refused the sign-in."})
    notes = {"from": {"check": ago(30), SIGN_IN: ago(30)}, "rows": rows}
    return {**answer(notes, last, now, stale_hours), "sample": True, "example": True}


# ------------------------------------------------------------ since when, on a thing under Needs you

def _fields(at: Any, or_before: bool) -> dict[str, Any]:
    t = kept_seconds(at)
    return {} if t is None else {"since": iso(t), "since_or_before": or_before}


def over_since(days: Mapping[str, Any], limit_gb: float) -> dict[str, Any]:
    """Since which day a bucket is over its size limit, as the limit is now, from its kept daily sizes. {} when the newest day does
    not say so. A day that is missing ends the look back: it was over on the day after it, or before."""
    found, or_before = None, True
    for day in reversed(HISTORY.day_list(max(days), len(days) + 1)) if days else ():
        row = days.get(day)
        size = row[0] if row else None
        if size is None or size <= limit_gb:
            or_before = size is None
            break
        found = day
    return _fields(f"{found}T00:00:00Z", or_before) if found else {}


def with_since(items: Iterable[dict[str, Any]], notes: Any, drift: Mapping[str, str], waiting: Mapping[str, Any], cuts: Mapping[str, Any],
               over: Mapping[str, Any], history: Callable[[], Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Each thing under Needs you with since and since_or_before, where that is known. history: read only for a bucket over its limit."""
    open_rows = {(r["kind"], r.get("bucket")): r["start"] for r in sound(notes)["rows"] if r["end"] is None}
    days: Mapping[str, Any] | None = None
    out = []
    for item in items:
        kind, item_id = item.get("kind"), str(item["id"])
        name = item_id.partition(":")[2]
        more: dict[str, Any] = {}
        if kind == NEEDS.LOST:
            more = _fields(open_rows.get((SIGN_IN, None)), True)
        elif kind in OF_NEED:
            more = _fields(open_rows.get((OF_NEED[kind], name)), True)
        elif kind == NEEDS.CHANGED:
            more = _fields(drift.get(name), True)
        elif kind == NEEDS.SETTING:
            more = _fields((waiting.get(name) or {}).get("at"), False)
        elif kind == NEEDS.CUT:         # when it was found stopped
            more = _fields((cuts.get(item_id) or {}).get("finished"), True)
        elif kind == NEEDS.SIZE and item_id in over:
            days = history()["buckets"] if days is None else days
            more = over_since((days.get(name) or {}).get("days") or {}, over[item_id]["limit_gb"])
        out.append({**item, **more})
    return out
