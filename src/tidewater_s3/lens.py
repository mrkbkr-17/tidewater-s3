"""S3 Storage Lens, free metrics only: where the Overview's Hidden cost comes from.

One Storage Lens configuration per account (LENS_ID), free tier only (no advanced metrics, nothing billed by
Storage Lens), with its daily CSV export written to the access-log bucket of the default region (Storage Lens
writes only to a bucket in the configuration's own region) under `storage_lens_prefix`. Turning it on or off is
a plan the person confirms. Each night the tool reads the newest report and keeps, per bucket, the bytes held by
old versions and by unfinished uploads. Nothing else is read: the reader may list and fetch only under the
report folder of that one bucket (ReportReader), and the role may read only there (setup.role_policy).
"""

from __future__ import annotations

import csv
import gzip
import io
from typing import Any

from tidewater_toolkit.aws import every_page

from . import trouble as TR
from . import prices as PRICES
from . import unread as UNREAD
from .grants import policy_statements
from .openness import statement_meaning
from .plan import Call, Plan
from .recipe import PlanRefused
from .verify import error_code

LENS_ID = "tw-s3-free"
LENS_SID = "S3StorageLensReports"
LENS_OPS = frozenset({"PutStorageLensConfiguration", "DeleteStorageLensConfiguration"})
FORMAT = "CSV"
SCHEMA = "V_1"
METRICS = {"NonCurrentVersionStorageBytes": "old_versions",
           "IncompleteMultipartUploadStorageBytes": "unfinished_uploads"}
# How many files a bucket has in use (growth.py): this count, or all files less the old versions, where the report has them.
IN_USE, ALL_FILES, OLD_FILES = "CurrentVersionObjectCount", "ObjectCount", "NonCurrentVersionObjectCount"
COUNTS = frozenset({IN_USE, ALL_FILES, OLD_FILES})
# Any of these above zero means the bucket holds something (or once did and S3 still counts it).
HELD = frozenset({"StorageBytes", "ObjectCount", *METRICS})
# What AWS bills in a configuration, each for the account and for its buckets apart (prefix metrics are the third kind).
PAID = ("ActivityMetrics", "AdvancedCostOptimizationMetrics", "AdvancedDataProtectionMetrics", "DetailedStatusCodesMetrics",
        "AdvancedPerformanceMetrics")
GIB = 1024 ** 3
# Storage Lens names storage classes as S3 does on objects; the price table uses CloudWatch's names.
CLASS_PRICE = {"STANDARD": "StandardStorage", "REDUCED_REDUNDANCY": "ReducedRedundancyStorage",
               "STANDARD_IA": "StandardIAStorage", "ONEZONE_IA": "OneZoneIAStorage",
               "INTELLIGENT_TIERING": "IntelligentTieringFAStorage", "GLACIER_IR": "GlacierInstantRetrievalStorage",
               "GLACIER": "GlacierStorage", "DEEP_ARCHIVE": "DeepArchiveStorage"}
MAX_FILES = 20
MAX_BYTES = 200 * 1024 * 1024   # one day's report for a few thousand buckets is far below this


class ReportTooBig(Exception):
    """The newest report's first file is over MAX_BYTES: nothing of it can be read. Raised rather than answered
    as an empty report, so the caller keeps the last good report and the name of this as the last try's problem."""


# ------------------------------------------------------------ where things are

def lens_region(settings: Any) -> str:
    """The region the report is set up in and written to: the settings' default one."""
    return settings.default_region


def destination(settings: Any) -> str:
    """The log bucket the report is written to. PlanRefused when that region has none."""
    region = lens_region(settings)
    log = settings.access_log_buckets.get(region)
    if not log:
        raise PlanRefused({"destination": f"there is no log bucket for {region} in the settings. Run "
                                          "tw-s3 setup --log-buckets, then add the settings line it prints"})
    return log


def report_folder(settings: Any, account: str) -> str:
    """Where Storage Lens writes: <prefix>/StorageLens/<account>/<config id>/V_1/reports/dt=YYYY-MM-DD/."""
    return f"{settings.storage_lens_prefix}/StorageLens/{account}/{LENS_ID}/{SCHEMA}/reports/"


def config_arn(region: str, account: str) -> str:
    """The ARN of this tool's report configuration, which the log bucket's policy names."""
    return f"arn:aws:s3:{region}:{account}:storage-lens/{LENS_ID}"


def lens_statement(log_bucket: str, account: str, region: str, prefix: str) -> dict[str, Any]:
    """For the log bucket's policy (setup): Storage Lens may write this account's reports under prefix."""
    return {"Sid": LENS_SID, "Effect": "Allow", "Principal": {"Service": "storage-lens.s3.amazonaws.com"},
            "Action": "s3:PutObject", "Resource": f"arn:aws:s3:::{log_bucket}/{prefix}/StorageLens/{account}/*",
            "Condition": {"StringEquals": {"s3:x-amz-acl": "bucket-owner-full-control",
                                           "aws:SourceAccount": account,
                                           "aws:SourceArn": config_arn(region, account)}}}


def lens_allowed(policy: dict[str, Any], statement: dict[str, Any]) -> bool:
    """Whether the log bucket's policy holds this statement, however it is spelled."""
    return statement_meaning(statement) in map(statement_meaning, policy_statements(policy))


# ------------------------------------------------------------ the configuration

def lens_config(account: str, log_bucket: str, prefix: str) -> dict[str, Any]:
    """Free metrics for every bucket in the account, exported daily as CSV. No advanced metrics, no activity
    or prefix metrics (those are billed)."""
    return {"Id": LENS_ID, "IsEnabled": True,
            "AccountLevel": {"BucketLevel": {}},
            "DataExport": {"S3BucketDestination": {
                "Format": FORMAT, "OutputSchemaVersion": SCHEMA, "AccountId": account,
                "Arn": f"arn:aws:s3:::{log_bucket}", "Prefix": prefix, "Encryption": {"SSES3": {}}}}}


def summary(config: dict[str, Any] | None) -> dict[str, Any] | None:
    """What the plan compares: on or off, where it writes, and that nothing billed is turned on."""
    if not config:
        return None
    dest = ((config.get("DataExport") or {}).get("S3BucketDestination") or {})
    account = config.get("AccountLevel") or {}
    buckets = account.get("BucketLevel") or {}
    paid = bool(buckets.get("PrefixLevel")) or any((level.get(k) or {}).get("IsEnabled") for level in (account, buckets) for k in PAID)
    return {"enabled": bool(config.get("IsEnabled")), "bucket": (dest.get("Arn") or "").rsplit(":", 1)[-1] or None,
            "prefix": dest.get("Prefix"), "format": dest.get("Format"), "paid_extras": paid}


def describe_report(config: dict[str, Any] | None) -> str:
    """Describe this tool's account export independently of the local reader switch."""
    if config is None:
        return "not configured"
    info = summary(config) or {}
    state = {True: "on", False: "paused"}.get(config.get("IsEnabled"), "status unknown")
    if not info.get("bucket"):
        return f"{state}, export destination missing"
    target = info["bucket"]
    if info["prefix"]:
        target += "/" + info["prefix"]
    text = f"{state}, daily {info['format'] or '(format missing)'} to {target}"
    if config.get("Include") or config.get("Exclude"):
        text += ", filtered coverage"
    if info["paid_extras"]:
        text += ", paid metrics configured"
    return text


def current(control: Any, account: str) -> dict[str, Any] | None:
    """This tool's report configuration as AWS has it; None when there is none."""
    try:
        response = control.get_storage_lens_configuration(ConfigId=LENS_ID, AccountId=account)
        return response.get("StorageLensConfiguration") or {}
    except Exception as e:
        if error_code(e) in ("NoSuchConfiguration", "NotFound", "NoSuchStorageLensConfiguration"):
            return None
        raise


def plan_lens(control: Any, s3: Any, account: str, settings: Any, on: bool) -> Plan:
    """Turn the free daily report on (or off). control: an S3 Control client in the default region; s3: an S3
    client there (to check the log bucket lets Storage Lens write)."""
    region = lens_region(settings)
    log = destination(settings)
    prefix = settings.storage_lens_prefix
    old = current(control, account)
    now = summary(old)
    before = {"storage_lens": now}
    if not on:
        calls: tuple[Call, ...] = ((Call("DeleteStorageLensConfiguration", {"ConfigId": LENS_ID, "AccountId": account},
                                         "Stop the free daily report", "s3control"),) if old else ())
        notes = ("No new reports are written. Hidden cost on the Overview goes back to saying what it needs. "
                 "Reports already written stay in the log bucket until its lifecycle rule expires them.",)
        return Plan(log, region, account, {"on": False}, calls, {"storage_lens": None}, notes,
                    action="lens", before=before)
    statement = lens_statement(log, account, region, prefix)
    try:
        policy = UNREAD.load(s3.get_bucket_policy(Bucket=log, ExpectedBucketOwner=account).get("Policy") or "{}")
    except Exception as e:
        code = error_code(e)
        policy = {} if code == "NoSuchBucketPolicy" else None
        if policy is None:
            raise PlanRefused({"destination": f"cannot read the policy of the access-log bucket {log}. {TR.why(e)}"}) from e
    if not lens_allowed(policy, statement):
        raise PlanRefused({"destination": f"the log bucket {log} does not let S3 write its daily report there "
                                          "yet. Run tw-s3 setup --log-buckets again: it adds that to the rules (policy) "
                                          "of the log bucket it made"})
    config = lens_config(account, log, prefix)
    new = summary(config)
    calls = () if now == new else (
        Call("PutStorageLensConfiguration",
             {"ConfigId": LENS_ID, "AccountId": account, "StorageLensConfiguration": config},
             f"Turn on S3 Storage Lens's free daily report, written to {log}", "s3control"),)
    notes = [
        "Free: Storage Lens's free metrics cost nothing. The daily report is a small file in the log bucket "
        f"(kept {settings.log_retention_days} days), a few cents a year at most.",
        f"S3 writes one CSV report a day to s3://{log}/{prefix}/StorageLens/; the first arrives within 48 hours.",
        "Each night the tool reads only the newest report, and from it only how much earlier versions and unfinished "
        "uploads hold in each bucket. Hidden cost on the Overview shows those.",
        "The report lists bucket names and sizes, never object names: whoever can read the log bucket can see them.",
    ]
    if old and now and now.get("paid_extras"):
        notes.append("The existing configuration of this name had paid extras; this plan replaces it with the free one.")
    return Plan(log, region, account, {"on": True}, calls, {"storage_lens": new}, tuple(notes),
                action="lens", before=before)


def read_back(control: Any, plan: Plan) -> dict[str, Any]:
    """The configuration after an apply, in the shape of the plan's expected."""
    return {"storage_lens": summary(current(control, plan.account_id))}


# ------------------------------------------------------------ reading the report

class ReportReader:
    """Lists and fetches only under one folder of one bucket; anything else is refused before AWS is asked."""

    def __init__(self, client: Any, bucket: str, folder: str) -> None:
        self._client, self.bucket, self.folder = client, bucket, folder

    def _check(self, key: str) -> None:
        if not key.startswith(self.folder) or ".." in key:
            raise PermissionError("the report reader reads only the Storage Lens report folder")

    def list(self, prefix: str, delimiter: str | None = None) -> dict[str, Any]:
        """Everything under a prefix, all pages: {keys: [(key, size)], folders: [prefix]}. delimiter: "/" lists one level only."""
        self._check(prefix)
        args: dict[str, Any] = {"Bucket": self.bucket, "Prefix": prefix}
        if delimiter:
            args["Delimiter"] = delimiter
        out: dict[str, Any] = {"keys": [], "folders": []}
        for page in every_page(self._client.list_objects_v2, sent="ContinuationToken", got="NextContinuationToken",
                               repeated=ValueError("Repeated listing page"), **args):
            out["keys"] += [(o["Key"], int(o.get("Size") or 0)) for o in page.get("Contents") or []]
            out["folders"] += [p["Prefix"] for p in page.get("CommonPrefixes") or []]
        return out

    def get(self, key: str) -> bytes:
        """One file whole, as S3 has it."""
        self._check(key)
        return self._client.get_object(Bucket=self.bucket, Key=key)["Body"].read()


def report_days(reader: ReportReader) -> list[str]:
    """The days that have a report folder, newest first."""
    return sorted({f.rstrip("/").rsplit("dt=", 1)[-1] for f in reader.list(reader.folder, "/")["folders"]
                   if "dt=" in f}, reverse=True)


def _add(slot: dict[str, Any], size: float, dollars: float | None) -> None:
    slot["bytes"] += size
    if dollars is None:
        slot["dollars"] = None
    elif slot["dollars"] is not None:
        slot["dollars"] += dollars


def _is_zero(value: str | None) -> bool:
    try:
        return float(value or "") == 0
    except ValueError:
        return False


def _count(value: str | None) -> float:
    try:
        n = float(value or 0)
    except ValueError:
        return float("nan")
    return n if 0 <= n < 1e15 else float("nan")


def files_in_use(counts: dict[str, dict[str, float]], buckets: set[str]) -> dict[str, int]:
    """{bucket: files in use}, empty when the report has no count that says it. A bucket without a row of a count the
    report does have holds none of it."""
    if IN_USE in counts:
        found = {n: counts[IN_USE].get(n, 0.0) for n in buckets}
    elif ALL_FILES in counts and OLD_FILES in counts:
        found = {n: counts[ALL_FILES].get(n, 0.0) - counts[OLD_FILES].get(n, 0.0) for n in buckets}
    else:
        return {}
    return {n: int(v) for n, v in found.items() if v >= 0}      # NaN is not


def parse(text: str, names: set[str] | None = None,
          seen: set[str] | None = None, held: set[str] | None = None,
          counts: dict[str, dict[str, float]] | None = None) -> dict[str, dict[str, dict[str, Any]]]:
    """{bucket: {"old_versions"|"unfinished_uploads": {"bytes": n, "dollars": d}}} from one report's rows.
    seen, when given, collects every bucket the report has a row for (any metric), so a bucket with nothing hidden
    can be told from one the report does not cover yet. held, when given, collects the buckets that are not known to
    be empty: a size or object count above zero, or one that cannot be read. counts, when given, collects the file counts
    (COUNTS), summed over a bucket's storage classes; one that cannot be read is NaN."""
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for row in csv.DictReader(io.StringIO(text)):
        if (row.get("record_type") or "").upper() != "BUCKET":
            continue
        bucket = row.get("bucket_name") or ""
        if not bucket or (names is not None and bucket not in names):
            continue
        if seen is not None:
            seen.add(bucket)
        if held is not None and row.get("metric_name") in HELD and not _is_zero(row.get("metric_value")):
            held.add(bucket)
        if counts is not None and row.get("metric_name") in COUNTS:
            mine = counts.setdefault(row["metric_name"], {})
            mine[bucket] = mine.get(bucket, 0.0) + _count(row.get("metric_value"))
        what = METRICS.get(row.get("metric_name") or "")
        if not what:
            continue
        try:
            n = float(row.get("metric_value") or 0)
        except ValueError:
            continue
        if not 0 < n < 1e100:
            continue
        price = PRICES.rate(row.get("aws_region") or PRICES.DEFAULT_REGION,
                             CLASS_PRICE.get((row.get("storage_class") or "").upper(), "StandardStorage"))
        slot = out.setdefault(bucket, {}).setdefault(what, {"bytes": 0.0, "dollars": 0.0})
        _add(slot, n, n / GIB * price if price is not None else None)
    return out


def read_report(reader: ReportReader, names: set[str] | None = None, files_too: bool = False) -> dict[str, Any] | None:
    """The newest day that has report files, or None when no report has arrived yet. A day folder S3 has started
    but not yet filled (no CSV in it yet) is passed over for the day before, never read as "nothing hidden".
    "buckets" lists every bucket the report covers, "empty" those of them that hold nothing (left out of a cut report:
    the rest of a bucket's rows may be in the part not read); "cut" says the files went past MAX_BYTES or MAX_FILES.
    files_too adds "files": files_in_use, for the caller to take out and keep apart."""
    for day in report_days(reader):
        files = [(k, size) for k, size in reader.list(f"{reader.folder}dt={day}/")["keys"]
                 if k.endswith((".csv", ".csv.gz"))]
        if files:
            break
    else:
        return None
    cut = len(files) > MAX_FILES
    per_bucket: dict[str, dict[str, dict[str, Any]]] = {}
    seen: set[str] = set()
    held: set[str] = set()
    counts: dict[str, dict[str, float]] = {}
    read = 0
    for key, size in files[:MAX_FILES]:
        read += size
        if read > MAX_BYTES:
            if not read - size:
                raise ReportTooBig(f"{key} is over {MAX_BYTES} bytes")
            cut = True
            break
        raw = reader.get(key)
        if key.endswith(".gz") and (raw := _unpacked(raw)) is None:
            if not per_bucket and not seen:
                raise ReportTooBig(f"{key} is over {MAX_BYTES} bytes")
            cut = True
            break
        text = raw.decode("utf-8", "replace")
        for bucket, kinds in parse(text, names, seen, held, counts).items():
            for what, v in kinds.items():
                slot = per_bucket.setdefault(bucket, {}).setdefault(what, {"bytes": 0.0, "dollars": 0.0})
                _add(slot, v["bytes"], v["dollars"])
    return {"day": day, "per_bucket": per_bucket, "buckets": sorted(seen),
            **({"files": files_in_use(counts, seen)} if files_too else {}),
            **({"cut": True} if cut else {"empty": sorted(seen - held)}),
            **totals(per_bucket)}


def _unpacked(raw: bytes) -> bytes | None:
    """A packed file's content, or None when it is over MAX_BYTES: a small file can unpack to more than the memory there is."""
    with gzip.GzipFile(fileobj=io.BytesIO(raw)) as f:
        content = f.read(MAX_BYTES + 1)
    return None if len(content) > MAX_BYTES else content


def totals(per_bucket: dict[str, dict[str, dict[str, Any]]], names: set[str] | None = None) -> dict[str, Any]:
    """{old_versions: {gb, dollars}, unfinished_uploads: {gb, dollars}} over the named buckets (all if None)."""
    out: dict[str, Any] = {}
    for what in METRICS.values():
        total = {"bytes": 0.0, "dollars": 0.0}
        for name, kinds in per_bucket.items():
            if what in kinds and (names is None or name in names):
                _add(total, kinds[what].get("bytes", 0.0), kinds[what].get("dollars"))
        gb = total["bytes"] / GIB
        out[what] = {"gb": round(gb, 3) or gb,
                     "dollars": (round(total["dollars"], 2) or total["dollars"]) if total["dollars"] is not None else None}
    return out
