"""Every CloudWatch read in tw-s3 uses the dimensions AWS documents for its metric (live test run 4, bug 2: the
scan counts were always empty because the query's dimension names were not GuardDuty's). CloudWatch answers a
wrong dimension name or value with no numbers and no error, so only a check of each query's shape catches it.
The documented shapes are in tidewater_s3.metric_shapes, with their sources; all made-up data, offline."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tidewater_s3 import change as CH
from tidewater_s3 import malware as SCAN
from tidewater_s3 import metric_shapes as SHAPES
from tidewater_s3 import overview as OV
from tidewater_s3 import prices as PRICES
from tidewater_s3 import stats as ST

NOW = datetime(2026, 12, 18, 9, 30, tzinfo=timezone.utc)
SRC = Path(ST.__file__).parent


class Recorder:
    """A CloudWatch that keeps every query and answers with nothing."""

    def __init__(self):
        self.queries = []

    def get_metric_data(self, **kw):
        self.queries += kw["MetricDataQueries"]
        return {"MetricDataResults": []}


def _stats_queries(buckets, metrics_on=()):
    cw = Recorder()
    ST.collect(lambda region: cw, buckets, NOW, metrics_on=metrics_on)
    return cw.queries


def _q(namespace, metric, dims, stat="Average", period=86400):
    return {"Id": "q", "MetricStat": {"Metric": {"Namespace": namespace, "MetricName": metric,
                                                 "Dimensions": [{"Name": k, "Value": v} for k, v in dims]},
                                      "Period": period, "Stat": stat}}


# ------------------------------------------------------------------ the reads tw-s3 makes

def test_only_two_places_read_cloudwatch():
    # A new CloudWatch read must be added to metric_shapes and to these tests.
    callers = sorted(p.name for p in SRC.glob("*.py")
                     if p.name != "sample.py" and re.search(r"\.get_metric_data\(", p.read_text()))
    assert callers == ["malware.py", "stats.py"]
    namespaces = {m for p in SRC.glob("*.py") if p.name != "metric_shapes.py"
                  for m in re.findall(r'"(AWS/[A-Za-z0-9/]+)"', p.read_text())}
    assert namespaces <= {SHAPES.S3, SHAPES.GUARDDUTY}


def test_every_storage_query_matches_what_s3_documents():
    queries = _stats_queries([{"bucket": "made-up-a", "region": "us-east-1"},
                              {"bucket": "made-up-b", "region": "eu-west-1"},
                              {"bucket": "made-up-c--use1-az4--x-s3", "region": "us-east-1"}])
    assert queries
    for q in queries:
        assert SHAPES.problem(q) is None, (q["Id"], SHAPES.problem(q))


def test_every_request_metrics_query_matches_what_s3_documents():
    queries = _stats_queries([{"bucket": "made-up-a", "region": "us-east-1"}], metrics_on=["made-up-a"])
    asked = [q for q in queries if q["MetricStat"]["Metric"]["MetricName"] not in ("BucketSizeBytes", "NumberOfObjects")]
    assert sorted(q["MetricStat"]["Metric"]["MetricName"] for q in asked) == \
        sorted([m for m, _ in ST.REQUEST_METRICS] + [ST.LATENCY[0]])
    for q in asked:
        assert SHAPES.problem(q) is None, SHAPES.problem(q)
        assert q["MetricStat"]["Metric"]["Dimensions"] == [{"Name": "BucketName", "Value": "made-up-a"},
                                                           {"Name": "FilterId", "Value": ST.METRICS_ID}]


def test_request_numbers_are_read_under_the_filter_the_tool_turns_on():
    # The FilterId is the request-metrics configuration's id: reading another one reads nothing.
    assert ST.METRICS_ID == CH.METRICS_ID


def test_every_storage_type_s3_documents_is_read_for_a_general_purpose_bucket():
    queries = _stats_queries([{"bucket": "made-up-a", "region": "us-east-1"}])
    types = {d["Value"] for q in queries if q["MetricStat"]["Metric"]["MetricName"] == "BucketSizeBytes"
             for d in q["MetricStat"]["Metric"]["Dimensions"] if d["Name"] == "StorageType"}
    assert types == SHAPES.STORAGE_TYPES - {"ExpressOneZoneStorage"} == set(ST.STORAGE_TYPES)


def test_a_directory_bucket_reads_its_one_storage_type_and_its_objects():
    queries = _stats_queries([{"bucket": "made-up-c--use1-az4--x-s3", "region": "us-east-1"}])
    shapes = sorted((q["MetricStat"]["Metric"]["MetricName"],
                     {d["Name"]: d["Value"] for d in q["MetricStat"]["Metric"]["Dimensions"]}["StorageType"])
                    for q in queries)
    assert shapes == [("BucketSizeBytes", "ExpressOneZoneStorage"), ("NumberOfObjects", "AllStorageTypes")]


@pytest.mark.parametrize("stype", sorted(SHAPES.STORAGE_TYPES))
def test_every_documented_storage_type_has_a_price_and_a_place_on_the_overview(stype):
    assert PRICES.price("us-east-1", stype) > 0
    if stype != "ExpressOneZoneStorage":
        assert any(stype in members for _, _, members in OV.CLASSES)


def test_the_glacier_instant_retrieval_overhead_has_s3s_spelling():
    # Was GlacierInstantRetrievalSizeOverhead, a name CloudWatch has no numbers for: small objects in Glacier
    # Instant Retrieval (billed as 128 KB each) were left out of the size and cost.
    assert "GlacierIRSizeOverhead" in ST.STORAGE_TYPES
    assert "GlacierInstantRetrievalSizeOverhead" not in ST.STORAGE_TYPES
    assert PRICES.BILLED_AS["GlacierIRSizeOverhead"] == "GlacierInstantRetrievalStorage"


@pytest.mark.parametrize("stype,base", [("IntAAObjectOverhead", "GlacierStorage"),
                                        ("IntAAS3ObjectOverhead", "StandardStorage"),
                                        ("IntDAAObjectOverhead", "DeepArchiveStorage"),
                                        ("IntDAAS3ObjectOverhead", "StandardStorage"),
                                        ("StandardIAObjectOverhead", "StandardIAStorage")])
def test_overheads_never_read_before_are_priced_as_s3_bills_them(stype, base):
    assert PRICES.price("us-east-1", stype) == PRICES.price("us-east-1", base)


def test_the_scan_count_queries_match_what_guardduty_documents():
    cw = Recorder()
    SCAN.counts(cw, "made-up-plan", "made-up-a")
    assert sorted(q["MetricStat"]["Metric"]["MetricName"] for q in cw.queries) == \
        ["CompletedScanCount", "InfectedScanCount"]
    for q in cw.queries:
        assert SHAPES.problem(q) is None, SHAPES.problem(q)
        dims = {d["Name"]: d["Value"] for d in q["MetricStat"]["Metric"]["Dimensions"]}
        assert dims == {"Malware Protection Plan Id": "made-up-plan", "Resource Name": "made-up-a"}


def test_many_buckets_keep_every_query_shape_across_pages():
    names = [f"made-up-{i:03d}" for i in range(40)]
    queries = _stats_queries([{"bucket": n, "region": "us-east-1"} for n in names], metrics_on=names[:5])
    assert len(queries) == 40 * (len(ST.STORAGE_TYPES) + 1) + 5 * 4
    assert len({q["Id"] for q in queries}) == len(queries)
    assert all(SHAPES.problem(q) is None for q in queries)


# ------------------------------------------------------------------ the check itself

@pytest.mark.parametrize("query,why", [
    (_q("AWS/GuardDuty/MalwareProtection", "CompletedScanCount",
        [("MalwareProtectionPlanId", "p"), ("ResourceName", "b")], "Sum", 3600), "dimensions"),
    (_q("AWS/GuardDuty/MalwareProtection", "CompletedScanCount", [("Resource Name", "b")], "Sum", 3600), "dimensions"),
    (_q("AWS/S3", "BucketSizeBytes", [("BucketName", "b"), ("StorageType", "GlacierInstantRetrievalSizeOverhead")]),
     "StorageType"),
    (_q("AWS/S3", "BucketSizeBytes", [("BucketName", "b")]), "dimensions"),
    (_q("AWS/S3", "BucketSizeBytes", [("BucketName", "b"), ("StorageType", "StandardStorage"), ("FilterId", "x")]),
     "dimensions"),
    (_q("AWS/S3", "BucketSizeBytes", [("BucketName", "b"), ("BucketName", "b")]), "dimensions"),
    (_q("AWS/S3", "BucketSizeBytes", [("BucketName", ""), ("StorageType", "StandardStorage")]), "without a value"),
    (_q("AWS/S3", "NumberOfObjects", [("BucketName", "b"), ("StorageType", "StandardStorage")]), "AllStorageTypes"),
    (_q("AWS/S3", "BucketSizeBytes", [("BucketName", "b"), ("StorageType", "StandardStorage")], "Sum"), "statistic"),
    (_q("AWS/S3", "BucketSizeBytes", [("BucketName", "b"), ("StorageType", "StandardStorage")], period=3600),
     "once a day"),
    (_q("AWS/S3", "AllRequests", [("BucketName", "b")], "Sum", 86400), "dimensions"),
    (_q("AWS/S3", "AllRequests", [("BucketName", "b"), ("FilterId", "f")], "Sum", 90), "period"),
    (_q("AWS/S3", "AllRequests", [("BucketName", "b"), ("FilterId", "f")], "Average"), "statistic"),
    (_q("AWS/S3", "Requests", [("BucketName", "b"), ("FilterId", "f")], "Sum"), "not a metric"),
    (_q("AWS/GuardDuty/MalwareProtection", "SkippedScanCount",
        [("Malware Protection Plan Id", "p"), ("Resource Name", "b")], "Sum", 3600), "dimensions"),
])
def test_a_shape_aws_does_not_document_is_named(query, why):
    assert why in (SHAPES.problem(query) or "")


def test_documented_shapes_pass():
    assert SHAPES.problem(_q("AWS/GuardDuty/MalwareProtection", "SkippedScanCount",
                             [("Resource Name", "b"), ("Skipped Reason", "Unsupported"),
                              ("Malware Protection Plan Id", "p")], "Sum", 3600)) is None
    assert SHAPES.problem(_q("AWS/S3", "4xxErrors", [("FilterId", "f"), ("BucketName", "b")], "Sum", 60)) is None


# ------------------------------------------------------------------ the sample answers as CloudWatch does

@pytest.fixture
def sample_cw(tmp_path):
    from tidewater_s3.sample import Sample
    from tidewater_s3.settings import Settings
    sample = Sample(Settings(), folder=tmp_path)
    try:
        yield sample, sample.aws.client("cloudwatch", "us-east-1")
    finally:
        sample.close()


def _ask(cw, query, days=5):
    now = datetime.now(timezone.utc)
    return cw.get_metric_data(MetricDataQueries=[query], StartTime=now - timedelta(days=days), EndTime=now)[
        "MetricDataResults"][0]["Values"]


def test_sample_answers_the_documented_shape_and_nothing_for_others(sample_cw):
    sample, cw = sample_cw
    bucket = next(n for n, p in sample.aws.world.profiles.items() if (p.get("sizes") or {}).get("StandardStorage"))
    good = _q("AWS/S3", "BucketSizeBytes", [("BucketName", bucket), ("StorageType", "StandardStorage")])
    assert _ask(cw, good)
    for bad in (_q("AWS/S3", "BucketSizeBytes", [("BucketName", bucket)]),
                _q("AWS/S3", "BucketSizeBytes", [("BucketName", bucket), ("StorageType", "StandardStorage")], "Sum"),
                _q("AWS/S3", "NumberOfObjects", [("BucketName", bucket), ("StorageType", "StandardStorage")])):
        assert _ask(cw, bad) == []
    objects = _q("AWS/S3", "NumberOfObjects", [("BucketName", bucket), ("StorageType", "AllStorageTypes")])
    assert _ask(cw, objects)


def test_sample_request_numbers_only_under_the_tools_filter(sample_cw):
    sample, cw = sample_cw
    bucket = next((n for n, p in sample.aws.world.profiles.items() if (p.get("requests") or {}).get("AllRequests")), None)
    if bucket is None:
        pytest.skip("the sample has no bucket with request numbers")
    assert _ask(cw, _q("AWS/S3", "AllRequests", [("BucketName", bucket), ("FilterId", ST.METRICS_ID)], "Sum"))
    assert _ask(cw, _q("AWS/S3", "AllRequests", [("BucketName", bucket), ("FilterId", "SomeOtherFilter")], "Sum")) == []
    assert _ask(cw, _q("AWS/S3", "AllRequests", [("BucketName", bucket)], "Sum")) == []


def test_sample_overview_reads_storage_numbers_through_the_strict_cloudwatch(sample_cw):
    sample, _ = sample_cw
    buckets = [{"bucket": n, "region": "us-east-1"} for n in list(sample.aws.world.profiles)[:3]]
    st = ST.collect(sample.aws.cloudwatch, buckets, datetime.now(timezone.utc))
    assert not st["errors"]
    assert any(b["size_gb"] > 0 for b in st["per_bucket"].values())
