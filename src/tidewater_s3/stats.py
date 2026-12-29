"""Storage stats for the Overview: size, objects and a cost estimate per day, from CloudWatch.

S3 sends two storage metrics to CloudWatch once a day for every bucket, free of charge:
BucketSizeBytes (per storage class) and NumberOfObjects. Reading them back with GetMetricData
costs about a cent per thousand numbers, so the reading is kept (stats.json in the state folder)
and read again only every stats_refresh_hours.

Request metrics (requests, errors) exist only for a bucket where someone turned them on; they are
read for those buckets alone. Nothing here reads or lists objects.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Iterable

from tidewater_toolkit.apply import error_code

from . import prices as PRICES
from .express_name import is_express

GB = 1024 ** 3
DAYS = 30
METRICS_ID = "EntireBucket"   # the request-metrics configuration this tool turns on and off

# S3's storage types (the StorageType dimension), the group the size chart shows them in, and the
# us-east-1 list price per GB-month (prices.py holds every region's, with their date). An estimate of storage
# only: requests, transfer and minimum storage periods are not in it. collect()'s prices argument overrides any of them.
STORAGE_TYPES: dict[str, tuple[str, float]] = {t: (g, PRICES.price(PRICES.DEFAULT_REGION, t)) for t, g in (
    ("StandardStorage", "Standard"),
    ("ReducedRedundancyStorage", "Standard"),
    ("StandardIAStorage", "Infrequent access"),
    ("OneZoneIAStorage", "Infrequent access"),
    ("IntelligentTieringFAStorage", "Intelligent-Tiering"),
    ("IntelligentTieringIAStorage", "Intelligent-Tiering"),
    ("IntelligentTieringAIAStorage", "Intelligent-Tiering"),
    ("IntelligentTieringAAStorage", "Intelligent-Tiering"),
    ("IntelligentTieringDAAStorage", "Intelligent-Tiering"),
    ("GlacierInstantRetrievalStorage", "Glacier"),
    ("GlacierStorage", "Glacier"),
    ("DeepArchiveStorage", "Glacier"),
    # Billed storage S3 reports apart: the minimum size charged for small objects in the Infrequent Access and
    # Glacier Instant Retrieval classes, each archived object's index (part at the Standard price), and objects
    # being restored. Without them a bucket of small or archived objects would look smaller and cheaper than its bill.
    ("StandardIASizeOverhead", "Infrequent access"),
    ("StandardIAObjectOverhead", "Infrequent access"),
    ("OneZoneIASizeOverhead", "Infrequent access"),
    ("GlacierIRSizeOverhead", "Glacier"),             # S3's own spelling: IR, not InstantRetrieval
    ("GlacierObjectOverhead", "Glacier"),
    ("GlacierS3ObjectOverhead", "Glacier"),
    ("GlacierStagingStorage", "Glacier"),
    ("DeepArchiveObjectOverhead", "Glacier"),
    ("DeepArchiveS3ObjectOverhead", "Glacier"),
    ("DeepArchiveStagingStorage", "Glacier"),
    # Each object in Intelligent-Tiering's Archive and Deep Archive Access tiers keeps an index (32 KB at the
    # archive's price, 8 KB at Standard's), reported apart as these four.
    ("IntAAObjectOverhead", "Intelligent-Tiering"),
    ("IntAAS3ObjectOverhead", "Intelligent-Tiering"),
    ("IntDAAObjectOverhead", "Intelligent-Tiering"),
    ("IntDAAS3ObjectOverhead", "Intelligent-Tiering"),
)}
GROUPS = ("Standard", "Infrequent access", "Intelligent-Tiering", "Glacier", "Express")
REQUEST_METRICS = (("AllRequests", "Requests"), ("4xxErrors", "Refused requests"), ("5xxErrors", "S3 errors"))
# Read too for the Overview's Requests and errors card (an average, not a sum): typical time to the first byte.
LATENCY = ("FirstByteLatency", "Typical response")
CLASS_DAYS = 100    # the newest days whose sizes by storage class are handed on (growth.KEEP_DAYS)
MAX_QUERIES = 500   # GetMetricData's limit per call
# A bucket whose storage numbers stopped this many days before the newest day S3 reported for its region's other
# buckets is counted as empty from the day after its last reading: S3 sends nothing for an empty bucket (or an
# emptied storage type), and one day behind is only a reading still on its way.
EMPTY_AFTER_DAYS = 2
NUMBER_DOLLARS = 0.01 / 1000        # what CloudWatch charges for each number GetMetricData is asked for


def month_dollars(buckets: int, refresh_hours: int) -> tuple[float, float]:
    """(least, most) a month for reading the sizes of so many buckets. Least: one reading a day. Most: one every refresh_hours all
    day, as the reading goes on until S3 has sent the new day's numbers for every bucket (web.BucketsTool._caught_up)."""
    reading = buckets * (len(STORAGE_TYPES) + 1) * NUMBER_DOLLARS       # each storage type's size, and the number of files
    most = 24 / refresh_hours
    return 30 * reading * min(1.0, most), 30 * reading * most


def has_request_numbers(bucket: str) -> bool:
    """Whether the tool can turn request numbers on for this bucket: not for S3 Express One Zone, whose metrics call is
    another service's (s3express), which neither the tool's plan nor its role has."""
    return not is_express(bucket)


def _day(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%d")


def _query(qid: str, metric: str, dims: dict[str, str], stat: str) -> dict[str, Any]:
    return {"Id": qid, "ReturnData": True, "MetricStat": {
        "Metric": {"Namespace": "AWS/S3", "MetricName": metric,
                   "Dimensions": [{"Name": k, "Value": v} for k, v in dims.items()]},
        "Period": 86400, "Stat": stat}}


def _fetch(client: Any, queries: list[dict[str, Any]], start: datetime, end: datetime) -> dict[str, dict[str, float]]:
    """{query id: {day: value}}; GetMetricData in pages of MAX_QUERIES."""
    out: dict[str, dict[str, float]] = {}
    invalid: dict[str, set[str]] = {}
    first, stop = _day(start), _day(end)
    def group(qid: str) -> str:
        return qid.partition("_")[0] if qid.startswith("s") else qid

    for i in range(0, len(queries), MAX_QUERIES):
        tokens = set()
        token = None
        while True:
            args: dict[str, Any] = {"MetricDataQueries": queries[i:i + MAX_QUERIES], "StartTime": start, "EndTime": end}
            if token:
                args["NextToken"] = token
            answer = client.get_metric_data(**args)
            for r in answer.get("MetricDataResults", []):
                qid = r["Id"]
                status = r.get("StatusCode", "Complete")
                if status != "Complete" and not (status == "PartialData" and answer.get("NextToken")):
                    raise ValueError("Incomplete CloudWatch reading")
                days = out.setdefault(qid, {})
                for t, v in zip(r.get("Timestamps", []), r.get("Values", []), strict=True):
                    if not isinstance(t, datetime) or t.tzinfo is None:
                        continue
                    d = _day(t)
                    if not first <= d < stop:
                        continue
                    # Reserve arithmetic headroom for multiplying and summing even huge values.
                    count = qid.startswith(("o", "r"))
                    if (type(v) not in (int, float) or not 0 <= v < 1e100 or (count and v != int(v))
                            or (d in days and days[d] != v)):
                        # One bad class makes the whole bucket size uncertain on this day.
                        invalid.setdefault(group(qid), set()).add(d)
                        continue
                    days[d] = int(v) if count else float(v)
            token = answer.get("NextToken")
            if not token:
                break
            if token in tokens:
                raise ValueError("Repeated CloudWatch page")
            tokens.add(token)
    for qid, series in out.items():
        for d in invalid.get(group(qid), ()):
            series.pop(d, None)
    return out


COUNT_DAYS = 3      # how far back newest_count looks: S3's daily count comes a day late, now and then two


def newest_count(client: Any, bucket: str, now: datetime) -> tuple[int, str] | None:
    """(files, day) of the newest daily NumberOfObjects S3 gave CloudWatch for this bucket in the last COUNT_DAYS days;
    None when there is none (S3 sends no number for an empty bucket, nor for one made today). One GetMetricData
    request of one query; it reads and lists no object."""
    end = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    query = _query("o0", "NumberOfObjects", {"BucketName": bucket, "StorageType": "AllStorageTypes"}, "Average")
    days = _fetch(client, [query], end - timedelta(days=COUNT_DAYS + 1), end).get("o0", {})
    if not days:
        return None
    day = max(days)
    return int(days[day]), day


def precision(value: float, digits: int) -> float:
    """Keep a positive size below the display precision distinct from zero."""
    return round(value, digits) or value


def collect(client_for: Callable[[str], Any], buckets: Iterable[dict[str, str]], now: datetime,
            metrics_on: Iterable[str] = (), prices: dict[str, float] | None = None, days: int = DAYS) -> dict[str, Any]:
    """client_for(region): a CloudWatch client there. buckets: [{bucket, region}]. Returns plain numbers:
    {days, size_gb: {group: [..]}, objects: [..], cost: [..], per_bucket: {name: {...}}, requests: {...}, errors}."""
    end = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    start = end - timedelta(days=days + 1)
    day_list = [_day(start + timedelta(days=i + 1)) for i in range(days)]
    on = set(metrics_on)
    by_region: dict[str, list[str]] = {}
    for b in buckets:
        by_region.setdefault(b["region"], []).append(b["bucket"])

    size = {g: {d: 0.0 for d in day_list} for g in GROUPS}
    cost = {d: 0.0 for d in day_list}
    objects = {d: 0 for d in day_list}
    seen: set[str] = set()  # size readings
    counted: set[str] = set()
    unpriced: set[str] = set()
    missing_counts: set[str] = set()
    per_bucket: dict[str, dict[str, Any]] = {}
    requests: dict[str, dict[str, list[float | None]]] = {}
    errors: list[dict[str, str]] = []
    totals: dict[str, dict[str, float]] = {}      # bucket -> {day: bytes, all storage types}
    counts: dict[str, dict[str, float]] = {}      # bucket -> {day: objects}
    bucket_cost: dict[str, dict[str, float]] = {}  # bucket -> {day: dollars a month at that day's size}
    classes: dict[str, dict[str, dict[str, float]]] = {}   # bucket with a class beside Standard -> {day: {storage type: GB}}
    latency: dict[str, list[float | None]] = {}   # bucket -> typical first-byte time (ms) per day
    for region, names in sorted(by_region.items()):
        queries, keys = [], {}
        for n, name in enumerate(names):
            for t, stype in enumerate(("ExpressOneZoneStorage",) if is_express(name) else STORAGE_TYPES):
                qid = f"s{n}_{t}"
                keys[qid] = (name, "size", stype)
                queries.append(_query(qid, "BucketSizeBytes", {"BucketName": name, "StorageType": stype}, "Average"))
            qid = f"o{n}"
            keys[qid] = (name, "objects", "")
            queries.append(_query(qid, "NumberOfObjects", {"BucketName": name, "StorageType": "AllStorageTypes"}, "Average"))
            if name in on:
                for m, (metric, _) in enumerate(REQUEST_METRICS):
                    qid = f"r{n}_{m}"
                    keys[qid] = (name, "requests", metric)
                    queries.append(_query(qid, metric, {"BucketName": name, "FilterId": METRICS_ID}, "Sum"))
                qid = f"l{n}"
                keys[qid] = (name, "latency", LATENCY[0])
                queries.append(_query(qid, LATENCY[0], {"BucketName": name, "FilterId": METRICS_ID}, "Average"))
        try:
            got = _fetch(client_for(region), queries, start, end)
        except Exception as e:
            errors.append({"region": region, "error": error_code(e)})
            continue
        sizes_by: dict[str, dict[str, dict[str, float]]] = {}   # bucket -> {storage type: {day: bytes}}
        objs_by: dict[str, dict[str, float]] = {}                # bucket -> {day: objects}
        for qid, (name, kind, sub) in keys.items():
            values = got.get(qid, {})
            if kind == "size":
                sizes_by.setdefault(name, {})[sub] = values
            elif kind == "objects":
                objs_by[name] = dict(values)
            elif kind == "latency":
                latency[name] = [round(values[d], 1) if d in values else None for d in day_list]
            else:
                label = dict(REQUEST_METRICS)[sub]
                requests.setdefault(label, {})[name] = [values.get(d) for d in day_list]
        # The newest day S3 reported for any bucket in this region: a bucket whose own readings stopped
        # EMPTY_AFTER_DAYS or more before it is empty now (S3 sends no storage numbers for an empty bucket).
        newest = max((d for name in names for v in (*sizes_by.get(name, {}).values(), objs_by.get(name, {}))
                      for d in v), default=None)
        for name in names:
            types = sizes_by.get(name, {})
            objs = objs_by.get(name, {})
            by_day: dict[str, float] = {}
            dollars: dict[str, float] = {}
            unknown: set[str] = set()
            for stype, values in types.items():
                unit = PRICES.rate(region, stype, prices)
                group = "Express" if stype == "ExpressOneZoneStorage" else STORAGE_TYPES[stype][0]
                for d, v in values.items():
                    by_day[d] = by_day.get(d, 0.0) + v
                    if unit is None and v:
                        unknown.add(d)
                    amount = v / GB * (unit or 0.0)
                    dollars[d] = dollars.get(d, 0.0) + amount
                    if d in cost:
                        size[group][d] += v / GB
                        cost[d] += amount
                        seen.add(d)
            pb: dict[str, Any] = {"size_gb": 0.0, "objects": None, "region": region}
            last = max(by_day) if by_day else None
            if last and objs and (date.fromisoformat(max(objs)) - date.fromisoformat(last)).days >= EMPTY_AFTER_DAYS:
                # S3 still counts files but stopped giving a size: only empty files (folder markers) are left.
                for d in [d for d in objs if d > last]:
                    by_day[d] = dollars[d] = 0.0
                    if d in cost:
                        seen.add(d)
                last = max(by_day)
            if last:
                # The bucket's size is its newest day's: a storage type S3 stopped reporting (everything moved
                # out of it) is empty now, not still holding its last number.
                for stype, values in types.items():
                    if values.get(last):
                        pb["size_gb"] += values[last] / GB
                        pb.setdefault("types", {})[stype] = precision(values[last] / GB, 3)
                if types.get("StandardStorage"):
                    pb.update(standard_gb=types["StandardStorage"].get(last, 0.0) / GB, standard_day=last)
            else:
                pb["size_gb"] = None
            pb["objects"] = objs.get(last or max(objs, default=""))
            quiet = max([*by_day, *objs], default=None)
            if quiet and newest and (date.fromisoformat(newest) - date.fromisoformat(quiet)).days >= EMPTY_AFTER_DAYS:
                d = date.fromisoformat(quiet) + timedelta(days=1)
                pb.update(size_gb=0.0, objects=0, empty_since=d.isoformat())
                pb.pop("types", None)
                if "standard_gb" in pb:
                    pb.update(standard_gb=0.0, standard_day=newest)
                while d.isoformat() <= newest:
                    by_day[d.isoformat()] = dollars[d.isoformat()] = objs[d.isoformat()] = 0.0
                    if d.isoformat() in cost:
                        seen.add(d.isoformat())
                    d += timedelta(days=1)
            for d, v in objs.items():
                if d in objects:
                    objects[d] += v
                    counted.add(d)
            missing_counts.update(by_day.keys() - objs.keys())
            unpriced.update(unknown)
            for d in unknown:
                del dollars[d]
            if any(values for t, values in types.items() if t != "StandardStorage"):
                mine = classes.setdefault(name, {})
                for stype, values in types.items():
                    for d in sorted(values)[-CLASS_DAYS:]:
                        if values[d]:
                            mine.setdefault(d, {})[stype] = precision(values[d] / GB, 3)
            if by_day:
                totals[name] = by_day
                bucket_cost[name] = dollars
            counts[name] = objs
            if pb["size_gb"] is not None:
                pb["size_gb"] = precision(pb["size_gb"], 3)
            per_bucket[name] = pb

    for name, pb in per_bucket.items():
        # The first reading in the window, for the savings tips (growth over the window).
        if totals.get(name):
            first = min(totals[name])
            pb.update(first_day=first, last_day=max(totals[name]), first_size_gb=precision(totals[name][first] / GB, 3))
            if counts.get(name, {}).get(first) is not None:
                pb["first_objects"] = int(counts[name][first])

    def line(values: dict[str, float], digits: int, known: set[str] = seen) -> list[float | None]:
        formatter = precision if digits == 3 else round
        return [formatter(values[d], digits) if d in known else None for d in day_list]

    return {"days": day_list,
            "size_gb": {g: line(size[g], 3) for g in GROUPS if any(size[g].values())},
            "objects": line(objects, 0, counted - missing_counts), "cost": line(cost, 2, seen - unpriced),
            "per_bucket": per_bucket,
            "requests": requests, "latency": latency, "errors": errors,
            # Per bucket and day, for the plug-in's own history store (history.py): [GB, objects, dollars].
            "daily": {name: {d: [precision(v / GB, 3), counts[name].get(d),
                                 round(bucket_cost[name][d], 4) if d in bucket_cost[name] else None]
                             for d, v in sorted(days_.items())} for name, days_ in totals.items()},
            # The same days' sizes by storage class, for growth.py; the caller takes it out before the reading is kept.
            "classes": classes,
            "prices_as_of": PRICES.AS_OF}


def latest(series: list[float | None]) -> float | None:
    """The newest reading there is: the last days are often not reported yet."""
    return next((v for v in reversed(series) if v is not None), None)