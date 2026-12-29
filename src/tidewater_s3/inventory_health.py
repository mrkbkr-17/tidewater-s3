"""Whether a bucket's inventory reports arrive and can be read, in plain words for the bucket page.

S3 writes each report of this tool (tiering.py) to the region's access-log bucket, under
PREFIX/BUCKET/tw-s3-inventory/: a folder for each run, named by its time (2026-12-18T01-00Z), with a manifest.json that names
the list files under data/. S3 says nowhere that a report did not come. This looks at the newest runs: is one there, is it
recent enough, is its manifest whole, and are the files it names there at the size S3 wrote.

Only manifests are fetched, never the lists: those hold the names of the bucket's files (InventoryReader refuses any other key,
and the role allows only manifest.json). The date of the last good report is kept in the state folder, so it can still
be said when the reports are gone or cannot be looked at.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from tidewater_toolkit.dates import read_kept

from . import trouble as TR
from .lens import ReportReader
from .recipe import PlanRefused
from .state import is_ahead, iso
from .tiering import INVENTORY_ID, inventory_allowed, inventory_configs, inventory_summary, _log_policy
from .verify import error_code

LABEL = "Inventory reports"         # the line on the bucket page
SETTING = LABEL                     # the difference in a check
WANTED = "a report that arrives and can be read"
NEEDS_A_LOOK = "Its settings are as the recipe says, but its inventory reports need a look."
STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d-\d\dZ")
EVERY = {"daily": timedelta(days=1), "weekly": timedelta(days=7)}
GRACE = timedelta(hours=48)         # S3 takes up to 48 hours to deliver one
RUNS = 5                            # newest runs looked at for a good one
FILES = 5                           # list files of one run looked for
MAX_MANIFEST = 5 * 1024 * 1024
NOT_CHECKED = "Whether these reports arrive is not checked: only this tool's own, in the settings' access-log bucket, are."


class InventoryReader(ReportReader):
    """Lists one bucket's report folder and fetches the manifests in it; anything else is refused before AWS is asked."""

    def _check(self, key: str) -> None:
        if not key.startswith(self.folder) or ".." in key:
            raise PermissionError("the inventory reader reads only one bucket's report folder")

    def get(self, key: str) -> bytes:
        """A manifest whole; PermissionError for any other file, as the lists hold file names."""
        if not key.endswith("/manifest.json"):
            raise PermissionError("the inventory reader fetches only manifests, never the lists of files")
        return super().get(key)


@dataclass(frozen=True)
class Health:
    """What is said of a bucket's inventory reports: one line, the details, and whether something is broken."""
    says: str
    details: str
    broken: bool = False
    good: str | None = None         # the last good report's run (its folder's name)
    unread: bool = False            # the reports could not be looked at


def folder(prefix: str, bucket: str) -> str:
    """Where S3 writes this tool's reports of one bucket."""
    return f"{prefix}/{bucket}/{INVENTORY_ID}/"


def ours(configs: list[dict[str, Any]]) -> dict[str, Any] | None:
    """This tool's own inventory configuration among a bucket's; None when it has none."""
    return next((c for c in configs if c.get("Id") == INVENTORY_ID), None)


def looked_for(config: dict[str, Any], log: str | None, prefix: str) -> bool:
    """Only reports in the region's access-log bucket: the role may look nowhere else."""
    s = inventory_summary(config) or {}
    return bool(log) and s["bucket"] == log and s["prefix"] == prefix and s["frequency"] in EVERY


def _time(stamp: str) -> datetime | None:
    try:
        return datetime.strptime(stamp, "%Y-%m-%dT%H-%MZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _runs(reader: InventoryReader) -> list[str]:
    """The runs that have a folder, newest first (data/ and hive/ lie beside them)."""
    names = {f.rstrip("/").rsplit("/", 1)[-1] for f in reader.list(reader.folder, "/")["folders"]}
    return sorted((n for n in names if STAMP.fullmatch(n) and _time(n)), reverse=True)


def _fault(reader: InventoryReader, run: str, bucket: str) -> str | None:
    """What is wrong with one run's report, or None when it is good."""
    key = f"{reader.folder}{run}/manifest.json"
    size = dict(reader.list(key)["keys"]).get(key)
    if size is None:
        return "S3 did not finish it: its manifest is not there"
    if size > MAX_MANIFEST:
        return "its manifest is too big to be one"
    try:
        doc = json.loads(reader.get(key))
        files = [(f["key"], int(f["size"])) for f in doc["files"]]
        source = doc["sourceBucket"]
    except (ValueError, KeyError, TypeError):
        return "its manifest is damaged"
    if source != bucket:
        return "its manifest is for another bucket"
    for name, wrote in files[:FILES]:
        if not isinstance(name, str):
            return "its manifest is damaged"
        if not name.startswith(reader.folder) or ".." in name:
            continue        # outside the folder the role may list: not looked for, and no reason for an alarm
        there = dict(reader.list(name)["keys"]).get(name)
        if there is None:
            return "a list file it names is gone"
        if there != wrote:
            return "a list file is not the size S3 wrote"
    return None


def last_good(good: str | None) -> str:
    """The sentence on the last good report. good: its run, whose name starts with the day."""
    return f"Last good one: {good[:10]}." if good else "No good one has been seen."


def _why_none(client: Any, log: str, prefix: str, account: str, bucket: str, frequency: str) -> str:
    """What to do about a report that did not come: the log bucket's policy is the one cause that can be seen."""
    try:
        if not inventory_allowed(_log_policy(client, log, account), log, prefix):
            return (f"The access-log bucket {log} does not let S3 write inventory reports any more: run "
                    "tw-s3 setup --log-buckets (a dry run first, then --apply).")
    except (PlanRefused, ValueError):
        return f"The policy of the access-log bucket {log} could not be read; check that it lets S3 write there."
    return (f"The access-log bucket's policy still lets S3 write, unless another statement in it denies that; S3 does not say why "
            f"none came. Wait a day; if none comes, turn the "
            f"report off and on again: tw-s3 inventory {bucket} off, then {frequency}.")


def look(reader: InventoryReader, client: Any, bucket: str, config: dict[str, Any], kept: dict[str, Any], account: str,
         prefix: str, now: datetime) -> Health:
    """config: this tool's configuration. kept: what the state folder has for the bucket: good (a run), since (when the tool
    last set the report) and seen (when the page first saw it), both ISO times. Raises when AWS cannot be asked."""
    frequency, log = (inventory_summary(config) or {})["frequency"], reader.bucket
    try:
        runs = _runs(reader)
    except Exception as e:
        if error_code(e) != "NoSuchBucket":
            raise
        return Health(f"Missing: the access-log bucket {log} is gone. {last_good(kept.get('good'))}",
                      "Make a log bucket with tw-s3 setup --log-buckets, put the settings line it prints in the settings, then "
                      f"set the report again: tw-s3 inventory {bucket} {frequency}.", True, kept.get("good"))
    bad: list[tuple[str, str]] = []
    found = None
    for run in runs[:RUNS]:
        fault = _fault(reader, run, bucket)
        if fault is None:
            found = run
            break
        if fault.startswith("S3 did not finish") and now - _time(run) < GRACE:
            continue        # S3 may still be writing it
        bad.append((run, fault))
    # A report that was good when last looked at and is damaged now is no longer the last good one.
    good = max((g for g in (found, kept.get("good")) if g and g not in dict(bad)), default=None)
    if bad:
        run, fault = bad[0]
        return Health(f"Unreadable: the report of {run[:10]}, {fault}. {last_good(good)}",
                      f"S3 does not write a report again; the next {frequency} one replaces it. If that one cannot be read "
                      f"either, look at who or what changes s3://{log}/{reader.folder}.", True, good)
    times = [t for t in (_time(good) if good else None, read_kept(kept.get("since"))) if t] or [read_kept(kept.get("seen")) or now]
    due = max(times) + EVERY[frequency] + GRACE
    if now <= due:
        if found:
            return Health(last_good(good), f"A {frequency} report, whole when looked at just now (the lists themselves are not read).",
                          good=good)
        return Health(f"None there yet: one should be here by {due:%Y-%m-%d}." + (f" {last_good(good)}" if good else ""),
                      "S3 takes up to 48 hours to deliver a report.", good=good)
    why = _why_none(client, log, prefix, account, bucket, frequency)
    if not runs:
        return Health(f"Missing: no report is in the access-log bucket; one was due by {due:%Y-%m-%d}. {last_good(good)}", why, True, good)
    return Health(f"Late: a {frequency} report was due by {due:%Y-%m-%d}. {last_good(good)}", why, True, good)


def unread(e: BaseException, config: dict[str, Any], good: str | None) -> Health:
    """The reports could not be looked at, which says nothing about them: no alarm, and the date kept is still said."""
    details = "This says nothing about the reports themselves."
    if error_code(e) in ("AccessDenied", "403", "AllAccessDisabled"):
        details = ("The tool's role may not look at the reports: run tw-s3 setup (a dry run first, then --apply), which lets it "
                   "list them and read their manifests, never the lists of files.")
        if "SSEKMS" in (inventory_summary(config) or {}).get("encryption", []):
            details += " These reports are encrypted with a KMS key, which the role may not be allowed to use either."
    return Health(f"Could not look. {TR.why(e)} {last_good(good)}", details, good=good, unread=True)


def watch(reader_for: Callable[[str, str, str], Any], client: Any, bucket: str, region: str, config: dict[str, Any],
          kept: dict[str, Any], account: str, log: str, prefix: str, clock: float,
          stops: Callable[[Exception], Any] | None = None) -> tuple[Health, dict[str, Any]]:
    """One look for the bucket page and for the check: the health of a report that is switched on and looked for, and what to
    keep for the bucket afterwards. kept is what the state folder has. An error for which stops says yes is raised."""
    if is_ahead(kept.get("since") or kept.get("seen"), clock):
        kept = {**kept, "since": None, "seen": None}    # the clock was set back since: wait for one from now
    if not kept.get("since") and not kept.get("seen"):
        kept = {**kept, "seen": iso(clock)}
    try:
        reader = reader_for(region, log, folder(prefix, bucket))
        health = look(reader, client, bucket, config, kept, account, prefix, datetime.fromtimestamp(clock, timezone.utc))
    except Exception as e:
        if stops is not None and stops(e):
            raise
        health = unread(e, config, kept.get("good"))
    return health, {**kept, "good": health.good}


# ------------------------------------------------------------ the check (and so the Buckets list)

@dataclass(frozen=True)
class Checker:
    """What a check needs to look at the reports: reader_for(region, log bucket, folder) gives an InventoryReader. state, when
    given, keeps the last good report and since when one is waited for, as the bucket page does; without it nothing is
    kept, so a report that never came is not found (one that is late or cannot be read still is)."""
    reader_for: Callable[[str, str, str], Any]
    state: Any = None
    clock: Callable[[], float] = time.time


def check_entry(entry: dict[str, Any], reports: Checker, client: Any, bucket: str, region: str, account: str,
                log: str | None, prefix: str, stops: Callable[[Exception], Any]) -> None:
    """A report of this tool that is missing, late or cannot be read, as one difference of a check's entry, in the words of
    the bucket page with what to do: the bucket's settings are as the recipe says, but the lists it was set to get do not
    come. One request (ListBucketInventoryConfigurations) for a bucket without such a report; the report folder is looked
    at only for one that has it switched on. Paused, not there yet and reports this tool does not look at say nothing.
    What could not be looked at is said and is no difference; only an error that stops the check is raised."""
    try:
        config = ours(inventory_configs(client, bucket, account))
    except Exception as e:
        if stops(e):
            raise
        entry["message"] += " Its inventory reports could not be looked at" + (
            ": the tool's role may not read the bucket's inventory settings."
            if TR.trouble_words(error_code(e)) == TR.trouble_words("AccessDenied") else " just now.")
        return
    if config is None or config.get("IsEnabled") is not True or not looked_for(config, log, prefix):
        return
    state = reports.state
    clock = state.clock() if state is not None else reports.clock()
    health, keep = watch(reports.reader_for, client, bucket, region, config, state.inventory(bucket) if state is not None else {},
                         account, str(log), prefix, clock, stops)
    if state is not None:
        try:
            state.keep_inventory(bucket, keep)
        except OSError:
            pass        # a state folder that cannot be written must not stop the check
    if health.unread:
        entry["message"] += f" Its inventory reports could not be looked at. {health.details}"
    if not health.broken:
        return
    entry["differences"] = [*entry["differences"], {"setting": SETTING, "expected": WANTED,
                                                    "found": health.says.split(":", 1)[0].lower()}]
    if entry["status"] == "ok":
        entry["status"] = "differs"
        entry["message"] = entry["message"].replace("As the recipe says.", NEEDS_A_LOOK, 1)
    entry["message"] += f" {LABEL}: {health.says} {health.details}"


def kept_difference(entry: dict[str, Any], plan: Any) -> list[dict[str, Any]]:
    """The reports' trouble the last check found, when an applied plan did not touch the bucket's inventory settings."""
    if any("Inventory" in str(c.operation) for c in plan.calls):
        return []
    return [d for d in entry.get("differences") or [] if isinstance(d, dict) and d.get("setting") == SETTING]
