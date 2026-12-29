"""The CloudWatch metrics tw-s3 reads, with the dimensions AWS documents for each, in one place.

CloudWatch answers a query whose dimensions are not exactly a metric's own with no numbers and no error, so a
misspelled name or value reads as "nothing yet" for ever (GuardDuty's dimension
names have spaces, for one). Every query the tool builds is checked against this table
by the tests, and the sample's made-up CloudWatch answers only queries that match it, as the real one does.

Sources (read 2026-12-18):
- S3: https://docs.aws.amazon.com/AmazonS3/latest/userguide/metrics-dimensions.html (daily storage metrics,
  request metrics, the StorageType values; S3 Express One Zone is ExpressOneZoneStorage).
- S3 Replication: the same page (dimensions) and .../userguide/repl-metrics.html (read 2026-12-19): the failed count
  is in the source bucket's region, the other replication metrics in the destination's.
- GuardDuty: https://docs.aws.amazon.com/guardduty/latest/ug/monitor-cloudwatch-metrics-s3-malware-protection.html
"""

from __future__ import annotations

from typing import Any

S3 = "AWS/S3"
GUARDDUTY = "AWS/GuardDuty/MalwareProtection"

# Every StorageType value S3 documents for BucketSizeBytes: the StorageType dimension table, plus
# StandardIAObjectOverhead, which the page names only in BucketSizeBytes' own list. AllStorageTypes is
# NumberOfObjects' only value. The Glacier Instant Retrieval minimum-size overhead is spelled GlacierIRSizeOverhead.
STORAGE_TYPES = frozenset((
    "StandardStorage", "ReducedRedundancyStorage",
    "StandardIAStorage", "StandardIASizeOverhead", "StandardIAObjectOverhead",
    "OneZoneIAStorage", "OneZoneIASizeOverhead",
    "IntelligentTieringFAStorage", "IntelligentTieringIAStorage", "IntelligentTieringAIAStorage",
    "IntelligentTieringAAStorage", "IntelligentTieringDAAStorage",
    "IntAAObjectOverhead", "IntAAS3ObjectOverhead", "IntDAAObjectOverhead", "IntDAAS3ObjectOverhead",
    "GlacierInstantRetrievalStorage", "GlacierIRSizeOverhead",
    "GlacierStorage", "GlacierObjectOverhead", "GlacierS3ObjectOverhead", "GlacierStagingStorage",
    "DeepArchiveStorage", "DeepArchiveObjectOverhead", "DeepArchiveS3ObjectOverhead", "DeepArchiveStagingStorage",
    "ExpressOneZoneStorage",
))
ALL_STORAGE_TYPES = "AllStorageTypes"

_REQUEST = ("BucketName", "FilterId")
_SCAN = ("Malware Protection Plan Id", "Resource Name")
_COUNT_STATS = ("Sum", "Average", "Minimum", "Maximum", "SampleCount")
_LATENCY_STATS = ("Average", "Sum", "Minimum", "Maximum", "SampleCount")

# (namespace, metric) -> (the dimension names, exactly; the statistics AWS lists as valid). GuardDuty lists no
# statistics (its default is Average); Sum is what a count over a period means.
METRICS: dict[tuple[str, str], tuple[tuple[str, ...], tuple[str, ...]]] = {
    (S3, "BucketSizeBytes"): (("BucketName", "StorageType"), ("Average",)),
    (S3, "NumberOfObjects"): (("BucketName", "StorageType"), ("Average",)),
    **{(S3, m): (_REQUEST, ("Sum",)) for m in ("AllRequests", "GetRequests", "PutRequests", "DeleteRequests",
                                                "HeadRequests", "PostRequests", "SelectRequests", "ListRequests")},
    **{(S3, m): (_REQUEST, _COUNT_STATS) for m in ("4xxErrors", "5xxErrors")},
    **{(S3, m): (_REQUEST, _LATENCY_STATS) for m in ("FirstByteLatency", "TotalRequestLatency", "BytesDownloaded",
                                                      "BytesUploaded", "SelectBytesScanned", "SelectBytesReturned")},
    (S3, "OperationsFailedReplication"): (("SourceBucket", "DestinationBucket", "RuleId"), ("Sum", "Average", "SampleCount")),
    **{(S3, m): (("SourceBucket", "DestinationBucket", "RuleId"), ("Maximum",))
       for m in ("OperationsPendingReplication", "ReplicationLatency")},
    **{(GUARDDUTY, m): (_SCAN, ("Sum", "Average", "Minimum", "Maximum", "SampleCount"))
       for m in ("CompletedScanCount", "FailedScanCount", "InfectedScanCount", "CompletedScanBytes")},
    (GUARDDUTY, "SkippedScanCount"): ((*_SCAN, "Skipped Reason"), ("Sum", "Average", "Minimum", "Maximum", "SampleCount")),
}
# Periods: S3's storage numbers come once a day; request and GuardDuty numbers every minute (any multiple of 60).
DAILY = 86400


def problem(query: dict[str, Any]) -> str | None:
    """Why one GetMetricData query does not match what AWS documents for its metric, or None when it does."""
    stat = query.get("MetricStat") or {}
    metric = stat.get("Metric") or {}
    key = (metric.get("Namespace"), metric.get("MetricName"))
    if key not in METRICS:
        return f"{key[0]} {key[1]}: not a metric this tool knows AWS documents"
    names, stats = METRICS[key]
    dims = metric.get("Dimensions") or []
    got = [d.get("Name") for d in dims]
    if sorted(got) != sorted(names) or len(set(got)) != len(got):
        return f"{key[1]}: dimensions {got}, AWS documents {list(names)}"
    values = {d["Name"]: d.get("Value") for d in dims}
    if any(not isinstance(v, str) or not v for v in values.values()):
        return f"{key[1]}: a dimension without a value"
    if key == (S3, "BucketSizeBytes") and values["StorageType"] not in STORAGE_TYPES:
        return f"BucketSizeBytes: StorageType {values['StorageType']!r} is not one S3 documents"
    if key == (S3, "NumberOfObjects") and values["StorageType"] != ALL_STORAGE_TYPES:
        return f"NumberOfObjects: StorageType {values['StorageType']!r}, S3 documents {ALL_STORAGE_TYPES} only"
    if stat.get("Stat") not in stats:
        return f"{key[1]}: statistic {stat.get('Stat')!r}, AWS lists {list(stats)}"
    period = stat.get("Period")
    if not isinstance(period, int) or period <= 0 or period % 60:
        return f"{key[1]}: period {period!r} is not a whole number of minutes"
    if key in ((S3, "BucketSizeBytes"), (S3, "NumberOfObjects")) and period % DAILY:
        return f"{key[1]}: S3 reports it once a day; period {period} is not whole days"
    return None
