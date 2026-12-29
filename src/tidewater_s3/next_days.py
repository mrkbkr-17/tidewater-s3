"""What a lifecycle plan does in the next 30 days, and the money, before it is saved.

Two ways. limits(): from the sizes already kept for each day, so every plan has it and no file is listed. A file old enough to
act within 30 days was in the bucket on the day that age goes back to, and on every day since, so the smallest size since then
is the most that can move or expire. count(): file by file, on the person's own sign-in (--count-files): every version is
listed, never opened, and the rules before and after the plan are played forward 30 days.

Prices are list prices, for estimates only. Nothing here changes anything.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterator

from tidewater_toolkit.apply import error_code

from . import dates as DATES
from . import files as FILES
from . import prices as PRICES
from .express_name import is_express
from .class_moves import AS_128_KB, LEAST_DAYS, STORED_AS
from .history import History
from .page_words import class_name
from .plan import Plan, same
from .recipe import day_words
from .rule_conflicts import COLDER, _filter, rules_on
from .state import State
from .storage_card import reading_numbers
from .transitions import IT_MONITOR_PER_1000, MOVE_FEE, SMALL_KB, _dollars, _gb

DAYS = 30
GB = 1024 ** 3
SMALL = SMALL_KB * 1024
MAX_PAGES = 1000                       # a million versions: about half a cent of requests, some minutes
ARCHIVED = ("GLACIER", "DEEP_ARCHIVE")
FEES = {**MOVE_FEE, "ONEZONE_IA": 0.01}
ACTIONS = ("change", "adopt", "fix", "lock", "limit")     # not create (nothing in it) or empty (everything goes; it says so)
COUNT_HINT = "To count file by file on your own sign-in, add --count-files to tw-s3 storage or tw-s3 change."


def applies(plan: Plan) -> bool:
    """The plan saves lifecycle rules on a bucket that may hold files."""
    return (plan.action in ACTIONS and not is_express(plan.bucket)
            and any(c.operation == "PutBucketLifecycleConfiguration" for c in plan.calls))


# ------------------------------------------------------------ limits, from the sizes kept each day

def _most(days: dict[str, Any], age: int, today: date, column: int) -> float | None:
    """The most that can reach this age within DAYS: the smallest reading since the day such a file was there at the latest."""
    since = (today - timedelta(days=age - DAYS - 1)).isoformat()
    known = {d: row[column] for d, row in days.items() if row[column] is not None}
    if not known:
        return None
    return min([v for d, v in known.items() if d >= since] or [known[max(known)]])


def _size(gb: float) -> str:
    return "less than 0.0001 GB" if 0 < gb < 0.00005 else _gb(gb)


def limits(plan: Plan, history: dict[str, Any], reading: dict[str, Any] | None, today: date) -> list[str]:
    """The plan's notes: what may move or expire in the next DAYS days at most, and what that costs and saves.
    history: History.read(). reading: the bucket's storage numbers (storage_card.reading_numbers), for what is in Standard."""
    days = (history.get("buckets", {}).get(plan.bucket) or {}).get("days") or {}
    before = rules_on((plan.before or {}).get("lifecycle"))
    rules = rules_on(plan.expected.get("lifecycle"))
    if not any(row[0] is not None for row in days.values()):
        return [f"What moves or expires in the next {DAYS} days is not known: no sizes are kept for this bucket yet. {COUNT_HINT}"]
    std = PRICES.rate(plan.region, "StandardStorage")
    kept = next((r["old_version_days"] for r in rules if r.get("old_version_days")), 0)
    standard = (reading or {}).get("standard_gb")
    out, nothing = [], []
    for r in rules:
        prefix = _filter(r)[0]
        where = f"in {prefix}" if prefix else "in the whole bucket"
        asis = " The rules do this already." if any(same(r, b) for b in before) else ""
        unsure = " That is the whole bucket's size; the folder's own is not known." if prefix else ""
        for i, step in enumerate(r.get("transitions") or ()):
            age, cls = step.get("Days", 0), step["StorageClass"]
            gb, files = _most(days, age, today, 0), _most(days, age, today, 1)
            if gb and i == 0 and standard is not None:
                gb = min(gb, standard)
            what = f"{class_name(cls)} {'at once' if not age else 'after ' + day_words(age)}"
            if not gb:
                nothing.append(f"move to {what} ({where})")
                continue
            line = f"In the next {DAYS} days at most {_size(gb)} {where} moves to {what}."
            fee = None if files is None else files * FEES[cls] / 1000
            line += f" Moving costs {'at most ' + _dollars(fee) if fee is not None else f'${FEES[cls]:.2f} per 1,000 files'}, once."
            rate = PRICES.rate(plan.region, STORED_AS[cls])
            if cls == "INTELLIGENT_TIERING":
                line += " It saves nothing at first: a file gets cheaper once no one has read it for 30 days."
                if files is not None:
                    line += f" Watching the files costs at most {_dollars(files * IT_MONITOR_PER_1000 / 1000)} a month."
            elif std is not None and rate is not None:
                line += f" Storage then costs at most {_dollars(gb * max(std - rate, 0))} a month less."
            out.append(line + unsure + asis)
        if age := r.get("expire_days"):
            gb, files = _most(days, age, today, 0), _most(days, age, today, 1)
            if not gb and files:        # files with nothing in them, such as folder markers, expire too
                out.append(f"In the next {DAYS} days at most {_n(int(files), 'file')} {where}, with nothing in "
                           f"{'it' if files == 1 else 'them'} (0 bytes), {'expires' if files == 1 else 'expire'}, after "
                           f"{day_words(age)}. That saves nothing, as empty files cost nothing to store."
                           + (" That is the whole bucket's count; the folder's own is not known." if prefix else "") + asis)
                continue
            if not gb:
                nothing.append(f"expire after {day_words(age)} ({where})")
                continue
            line = f"In the next {DAYS} days at most {_size(gb)} {where} expires, after {day_words(age)}."
            saved = "" if std is None else f", at most {_dollars(gb * std)} a month"
            line += (f" It stays as earlier versions for {day_words(kept)} more and is charged until then; the saving{saved}, comes "
                     "after that." if kept else f" That saves{saved.replace(',', '', 1) or ' its storage'}.")
            out.append(line + unsure + asis)
    if nothing:
        out.append(f"In the next {DAYS} days nothing is there to {'; or to '.join(nothing)}.")
    last = max(d for d, row in days.items() if row[0] is not None)
    out.append(f"These are limits, not a count: they come from the bucket's daily sizes up to {last}, as this tool lists no files. "
               f"Files added from now on, earlier versions there already and unfinished uploads are not in them. {COUNT_HINT}")
    return out


# ------------------------------------------------------------ a count, file by file

@dataclass
class Tally:
    """What one set of rules does in the window."""
    moves: dict[str, list[int]] = field(default_factory=dict)      # class -> [files, bytes]
    expired: list[int] = field(default_factory=lambda: [0, 0])
    removed: list[int] = field(default_factory=lambda: [0, 0])
    overdue: int = 0                                               # of removed: old enough already, so at S3's next daily run
    first: datetime | None = None                                  # when the first and the last of the others go
    last: datetime | None = None
    markers: int = 0                                               # delete markers removed
    fees: float = 0.0
    early: float = 0.0                                             # early-delete fees that are sure
    monthly: float = 0.0                                           # storage a month afterwards, less what it is now


def month(cls: str, size: int, region: str) -> float:
    """What one file costs a month in a class, with what S3 adds: 128 KB at least, an archived file's 40 KB, the watching."""
    rate = PRICES.price(region, STORED_AS.get(cls, "StandardStorage"))
    cost = max(size, SMALL if cls in AS_128_KB else 0) / GB * rate
    if cls in ARCHIVED:
        cost += (32 * 1024 * rate + 8 * 1024 * PRICES.price(region, "StandardStorage")) / GB
    if cls == "INTELLIGENT_TIERING" and size >= SMALL:
        cost += IT_MONITOR_PER_1000 / 1000
    return cost


def _due(start: datetime, days: int) -> datetime:
    """S3 acts at the first midnight (UTC) after the days are over."""
    at = DATES.later(DATES.moment(start) or start, days)
    floor = at.replace(hour=0, minute=0, second=0, microsecond=0)
    return floor if floor == at else DATES.later(floor, 1)


def _since(v: dict[str, Any], above: dict[str, Any] | None) -> datetime | None:
    """When a version became an old one: when the one above it was written, but never before it was written itself (a
    current version can have the older date). above: None when none is listed. None when S3 gives no date for one of
    the two: a version without a date has no sure place in the list, so what was above it is not known."""
    own, at = DATES.moment(v.get("LastModified")), DATES.moment((above or v).get("LastModified"))
    return max(own, at) if own and at else None


def _when(start: datetime, days: Any, on: Any) -> datetime | None:
    if on:
        return datetime.fromisoformat(str(on)[:10]).replace(tzinfo=timezone.utc)
    return _due(start, days) if isinstance(days, int) else None


class Rules:
    """One set of rules, played forward from now."""

    def __init__(self, settings: dict[str, Any], region: str, now: datetime, small_files: bool = False) -> None:
        rules = rules_on(settings.get("lifecycle"))
        self.unread = sum(1 for r in rules if _filter(r)[1])       # a listing does not give a file's tags
        self.rules = [(*_filter(r), r) for r in rules if not _filter(r)[1]]
        self.versioned = settings.get("versioning") == "Enabled"
        self.lock = int((settings.get("object_lock") or {}).get("days") or 0)
        self.region, self.now, self.end, self.small = region, now, now + timedelta(days=DAYS), small_files
        self.tally = Tally()

    def _matching(self, key: str, size: int) -> list[tuple[bool, dict[str, Any]]]:
        """Each rule that covers the file, and whether it moves one of this size."""
        return [(size >= SMALL or self.small or low >= 0 or high != float("inf"), r)
                for prefix, _, low, high, r in self.rules if key.startswith(prefix) and low < size < high]

    def _move(self, steps: list[tuple[datetime, str]], cls: str, size: int, since: datetime, stop: datetime | None) -> tuple[str, datetime]:
        """The class after the steps due before stop, and since when; each move is counted."""
        def rank(c: str) -> int:
            return COLDER.index(c) if c in COLDER else -1 if c in ("STANDARD", "REDUCED_REDUNDANCY") else len(COLDER)
        # Several steps due at the same time: S3 makes only the coldest.
        for at, to in sorted(((max(w, self.now), c) for w, c in steps), key=lambda s: (s[0], -rank(s[1]))):
            if at > self.end or (stop and at >= stop) or rank(to) <= rank(cls):
                continue
            self._left(cls, size, since, at)
            row = self.tally.moves.setdefault(to, [0, 0])
            row[0] += 1
            row[1] += size
            self.tally.fees += FEES[to] / 1000
            cls, since = to, at
        return cls, since

    def _left(self, cls: str, size: int, since: datetime, at: datetime) -> None:
        """The rest of a class's minimum days, charged when a file leaves it sooner. A listing does not say when a file came
        into its class, so since is when it was written: the fee is the least it can be."""
        short = LEAST_DAYS.get(cls, 0) - max(0, (at - since).days)      # a date ahead of now is no more than all of them
        if short > 0:
            self.tally.early += month(cls, size, self.region) * short / 30

    def version(self, key: str, size: int, cls: str, written: datetime, replaced: datetime | None, newer: int) -> datetime | None:
        """One version. replaced: when it became an old version (None: it is the current one); newer: old versions newer than it.
        Returns when it is removed for good, None when it is still there at the end."""
        was, since, found = cls, written, self._matching(key, size)
        if replaced is None:
            ends = [w for _, r in found if (w := _when(written, r.get("expire_days"), r.get("expire_date")))]
            stop = max(min(ends), self.now) if ends else None
            steps = [(w, t["StorageClass"]) for moves, r in found if moves for t in r.get("transitions") or ()
                     if (w := _when(written, t.get("Days"), t.get("Date")))]
            cls, since = self._move(steps, cls, size, since, stop)
            if stop and stop <= self.end:
                self.tally.expired[0] += 1
                self.tally.expired[1] += size
                replaced = stop
                if not self.versioned:
                    self._gone(was, cls, size, since, stop)
                    return stop
        if replaced is not None:
            stop = self._old_end(found, replaced, newer)
            if stop and self.lock:
                stop = max(stop, DATES.later(written, self.lock))
            steps = [(_due(replaced, t["NoncurrentDays"]), t["StorageClass"]) for moves, r in found if moves
                     for t in r.get("old_version_moves") or ()
                     if isinstance(t.get("NoncurrentDays"), int) and newer >= (t.get("NewerNoncurrentVersions") or 0)]
            cls, since = self._move(steps, cls, size, since, stop)
            if stop and stop <= self.end:
                self.tally.removed[0] += 1
                self.tally.removed[1] += size
                if stop <= self.now:
                    self.tally.overdue += 1
                else:
                    self.tally.first = min(self.tally.first or stop, stop)
                    self.tally.last = max(self.tally.last or stop, stop)
                self._gone(was, cls, size, since, stop)
                return stop
        if cls != was:
            self.tally.monthly += month(cls, size, self.region) - month(was, size, self.region)
        return None

    def _old_end(self, found: list[tuple[bool, dict[str, Any]]], replaced: datetime, newer: int) -> datetime | None:
        """When an old version is removed, never before now; None when no rule removes it."""
        ends = [_due(replaced, r["old_version_days"]) for _, r in found
                if r.get("old_version_days") and newer >= (r.get("newer_versions_kept") or 0)]
        return max(min(ends), self.now) if ends else None

    def marker(self, key: str, written: datetime, replaced: datetime | None, newer: int, under: list[datetime | None]) -> datetime | None:
        """One delete marker. An old one goes as an old version does. The current one goes only once nothing is left under it:
        at the daily run after that, by a rule for such markers, or by an expiry once the marker is that old itself.
        under: when each version and marker under it goes, None for one that stays."""
        found = self._matching(key, 0)
        at = None
        if replaced is not None:
            at = self._old_end(found, replaced, newer)
        elif None not in under:
            ends = [self.now for _, r in found if r.get("remove_delete_markers")]
            ends += [w for _, r in found if (w := _when(written, r.get("expire_days"), r.get("expire_date")))]
            if ends:
                at = max(min(ends), self.now, *(w + timedelta(days=1) for w in under if w))
        if at is None or at > self.end:
            return None
        self.tally.markers += 1
        return at

    def _gone(self, was: str, cls: str, size: int, since: datetime, at: datetime) -> None:
        self._left(cls, size, since, at)
        self.tally.monthly -= month(was, size, self.region)


def _files(client: Any, bucket: str, owner: str, cut: list[bool], prefix: str = "", only: str = "") -> Iterator[list[dict[str, Any]]]:
    """Every file's versions and delete markers, newest first, file by file. cut gets a True when MAX_PAGES was not enough.
    only: just the file with this name (prefix is the same then), so names that only begin with it are not listed on and on."""
    marks: dict[str, str] = {}
    held: dict[str, list[dict[str, Any]]] = {}
    for _ in range(MAX_PAGES):
        page = client.list_object_versions(Bucket=bucket, MaxKeys=FILES.PAGE_MAX, ExpectedBucketOwner=owner,
                                           **({"Prefix": prefix} if prefix else {}), **marks)
        for v in [*(page.get("Versions") or ()), *({**m, "marker": True} for m in page.get("DeleteMarkers") or ())]:
            if not only or v["Key"] == only:
                held.setdefault(v["Key"], []).append(v)
        more = bool(page.get("IsTruncated")) and not (only and page.get("NextKeyMarker") not in (None, only))
        last = max(held, default=None) if more else None           # its other versions may be on the next page
        for key in [k for k in held if k != last]:
            yield DATES.newest_first(held.pop(key))
        if not more:
            return
        after = {"KeyMarker": page.get("NextKeyMarker") or ""}
        if page.get("NextVersionIdMarker"):
            after["VersionIdMarker"] = page["NextVersionIdMarker"]
        if after == marks:
            raise FILES.FilesRefused("S3 listed the same page of files twice, so the count is not whole; nothing was changed. "
                                     "Try again later.")
        marks = after
    cut.append(True)


def _n(n: int, word: str) -> str:
    return f"{n:,} {word}{'' if n == 1 else 's'}"


def _did(t: Tally) -> list[str]:
    """"3 files (1.2 GB) move to Standard-IA", one phrase for each thing that happens."""
    out = [f"{_n(n, 'file')} ({FILES.size_words(b)}) {'moves' if n == 1 else 'move'} to {class_name(c)}"
           for c, (n, b) in sorted(t.moves.items(), key=lambda m: COLDER.index(m[0]))]
    if t.expired[0]:
        out.append(f"{_n(t.expired[0], 'file')} ({FILES.size_words(t.expired[1])}) {'expires' if t.expired[0] == 1 else 'expire'}")
    if t.removed[0]:
        out.append(f"{_n(t.removed[0], 'earlier version')} ({FILES.size_words(t.removed[1])}) "
                   f"{'is' if t.removed[0] == 1 else 'are'} removed for good")
    if t.markers:
        out.append(f"{_n(t.markers, 'delete marker')} {'is' if t.markers == 1 else 'are'} removed")
    return out


def _removals(t: Tally) -> list[str]:
    """When the old versions go, and what a removed delete marker means."""
    out = []
    if t.removed[0]:
        later = t.removed[0] - t.overdue
        when = [f"{t.overdue:,} at S3's next daily run, as {'it is' if t.overdue == 1 else 'they are'} old enough already"] if t.overdue else []
        if later:
            first, last = t.first.date().isoformat(), t.last.date().isoformat()
            when.append(f"{later:,} " + (f"on {first}" if first == last else f"from {first} to {last}") + " (UTC)")
        out.append(f"Earlier versions removed for good: {'; '.join(when)}. S3 can be a day or more late, never early. They cannot be "
                   "brought back; to keep one, bring it back first with tw-s3 restore.")
    if t.markers:
        out.append("A delete marker goes only when it is an earlier version itself or nothing is left under it: no deleted file comes "
                   "back by that.")
    return out


def _money(t: Tally) -> str:
    once = [f"{_dollars(t.fees)} for the moves"] if t.fees else []
    once += [f"{'' if t.early < 0.005 else 'at least '}{_dollars(t.early)} in early-delete fees"] if t.early else []
    change = ("Storage then costs the same as today." if abs(t.monthly) < 1e-12 else
              f"What storage costs then goes {'down' if t.monthly < 0 else 'up'} by {_dollars(abs(t.monthly))} a month.")
    return (f"Spent once: {' and '.join(once)}. " if once else "Nothing is charged for this. ") + change


def count(plan: Plan, client: Any, owner: str, now: datetime) -> list[str]:
    """The plan's notes from every version in the bucket. client: the person's own sign-in."""
    found = plan.before or {}
    after = Rules(plan.expected, plan.region, now)
    before = Rules(found, plan.region, now, bool(found.get("small_files_move")))
    cut: list[bool] = []
    seen = markers = 0
    try:
        for versions in _files(client, plan.bucket, owner, cut):
            newer, above = 0, None
            gone: dict[int, list[datetime | None]] = {id(after): [], id(before): []}
            top = None                                         # the current delete marker, looked at once all under it are
            for v in versions:
                current = bool(v.get("IsLatest"))
                # Without a date it counts as written or replaced today, so nothing is said to go early.
                written, since = DATES.moment(v.get("LastModified")) or now, None if current else _since(v, above) or now
                if v.get("marker") and current:
                    top = v
                elif v.get("marker"):
                    for rules in (after, before):
                        gone[id(rules)].append(rules.marker(v["Key"], written, since, newer, []))
                else:
                    seen += 1
                    expired = after.tally.expired[0]
                    for rules in (after, before):
                        gone[id(rules)].append(rules.version(v["Key"], int(v.get("Size") or 0), v.get("StorageClass") or "STANDARD",
                                                             written, since, newer))
                    markers += after.tally.expired[0] > expired and FILES.is_marker(v["Key"], v.get("Size"))
                newer += not current
                above = v
            if top:
                for rules in (after, before):
                    rules.marker(top["Key"], DATES.moment(top.get("LastModified")) or now, None, 0, gone[id(rules)])
    except Exception as e:
        if error_code(e) in ("AccessDenied", "403"):
            raise FILES.FilesRefused(f"Your own sign-in may not list the file versions of {plan.bucket}, so they cannot be counted. "
                                     "Nothing was changed. Ask the bucket's owner for access, or leave out --count-files.") from e
        raise
    did, had = _did(after.tally), _did(before.tally)
    out = [f"In the next {DAYS} days: {'; '.join(did)}." if did else
           f"In the next {DAYS} days nothing that is in the bucket now moves or expires."]
    if did:
        out.append(_money(after.tally))
    if "INTELLIGENT_TIERING" in after.tally.moves:
        out.append("Intelligent-Tiering saves nothing at first: a file gets cheaper once no one has read it for 30 days.")
    if markers:
        out.append(f"{_n(markers, 'file')} of those that expire {'is a folder marker' if markers == 1 else 'are folder markers'}: "
                   "an empty folder no longer shows once its marker is gone. Files put there later make it show again.")
    if after.tally.expired[0] and after.versioned:
        out.append("A file that expires stays as an earlier version, and is charged, until its days as an earlier version are over.")
    out += _removals(after.tally)
    out.append("With the rules as they are now, the same happens in these days." if did == had else
               f"With the rules as they are now, in the same days: {'; '.join(had) or 'nothing moves or expires'}.")
    if before.unread:
        out.append(f"{_n(before.unread, 'rule')} on the bucket now {'goes' if before.unread == 1 else 'go'} by tags, which a listing of "
                   "files does not show; what such a rule does is not counted.")
    out.append((f"Counted on your own sign-in: only the first {_n(seen, 'version')}, so the real numbers are higher. " if cut else
                f"Counted on your own sign-in: {_n(seen, 'version')}, listed and not opened. ")
               + "Files added from now on and unfinished uploads are not in it. Prices are list prices.")
    return out


def with_limits(plan: Plan, state_dir: Any, today: date) -> Plan:
    """The plan with limits() as its last notes, from the numbers in the state folder; any other plan as it is."""
    if not applies(plan):
        return plan
    reading = (State(state_dir).stats() or {}).get("stats", {}).get("per_bucket", {}).get(plan.bucket)
    return with_notes(plan, limits(plan, History(state_dir).read(), reading_numbers(reading), today))


def with_notes(plan: Plan, lines: list[str]) -> Plan:
    """The plan with these lines added to its notes. A new plan: a plan is never changed in place."""
    return replace(plan, notes=(*plan.notes, *lines))


__all__ = ["DAYS", "Rules", "Tally", "applies", "count", "limits", "month", "with_limits", "with_notes"]
