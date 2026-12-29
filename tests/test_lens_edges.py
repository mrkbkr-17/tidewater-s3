"""Storage Lens and storage-number edge cases: late, partial and missing
reports, paged listings, big reports cut short, odd rows, and the plan's read errors. Stubbed AWS only."""

from __future__ import annotations

import gzip
import json
from datetime import datetime, timedelta, timezone

import pytest
from botocore.exceptions import ClientError
from conftest import ACCOUNT, FakeAws
from test_lens import CONFIG, HEADER, LOG, GIB, S, FakeS3, missing, policy, row
from tidewater_s3 import lens as LENS
from tidewater_s3 import stats as ST
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.state import State
from tidewater_s3.trouble import code_words

FOLDER = LENS.report_folder(S, ACCOUNT)
WHERE = {"Bucket": LOG, "ExpectedBucketOwner": ACCOUNT}


def plan(aws, on=True):
    return LENS.plan_lens(aws.client("s3control", "us-east-1"), aws.s3("us-east-1"), ACCOUNT, S, on)


# ---- the plan

def test_a_lens_read_error_other_than_missing_stops_the_plan():
    aws = FakeAws()
    control = aws.stubber("s3control", "us-east-1")
    control.add_client_error("get_storage_lens_configuration", service_error_code="AccessDenied",
                             http_status_code=403, expected_params=CONFIG)
    with pytest.raises(ClientError):
        plan(aws)


def test_a_log_bucket_without_a_policy_is_refused_with_the_setup_hint():
    aws = FakeAws()
    control, s3 = aws.stubber("s3control", "us-east-1"), aws.stub()
    missing(control)
    s3.add_client_error("get_bucket_policy", service_error_code="NoSuchBucketPolicy", http_status_code=404,
                        expected_params=WHERE)
    with pytest.raises(PlanRefused) as e:
        plan(aws)
    assert "setup --log-buckets" in e.value.problems["destination"]


@pytest.mark.parametrize("code", ["AccessDenied", "NoSuchBucket"])
def test_an_unreadable_log_bucket_policy_is_refused_in_plain_words(code):
    aws = FakeAws()
    control, s3 = aws.stubber("s3control", "us-east-1"), aws.stub()
    missing(control)
    s3.add_client_error("get_bucket_policy", service_error_code=code, http_status_code=403, expected_params=WHERE)
    with pytest.raises(PlanRefused) as e:
        plan(aws)
    assert e.value.problems["destination"] == (
        f"cannot read the policy of the access-log bucket {LOG}. {code_words(code)} Check that the log bucket is there "
        "(tw-s3 setup plans it) and readable.")


def test_a_paid_configuration_of_the_same_name_is_replaced_by_the_free_one():
    aws = FakeAws()
    control, s3 = aws.stubber("s3control", "us-east-1"), aws.stub()
    paid = LENS.lens_config(ACCOUNT, LOG, "storage-lens")
    paid["AccountLevel"] = {"ActivityMetrics": {"IsEnabled": True}, "BucketLevel": {}}
    control.add_response("get_storage_lens_configuration", {"StorageLensConfiguration": paid}, CONFIG)
    s3.add_response("get_bucket_policy", policy(), WHERE)
    p = plan(aws)
    assert p.before["storage_lens"]["paid_extras"] is True
    assert [c.operation for c in p.calls] == ["PutStorageLensConfiguration"]
    assert p.expected["storage_lens"]["paid_extras"] is False
    assert any("had paid extras" in n for n in p.notes)


@pytest.mark.parametrize("level", [{"AdvancedCostOptimizationMetrics": {"IsEnabled": True}},
                                   {"AdvancedDataProtectionMetrics": {"IsEnabled": True}},
                                   {"DetailedStatusCodesMetrics": {"IsEnabled": True}},
                                   {"BucketLevel": {"ActivityMetrics": {"IsEnabled": True}}},
                                   {"BucketLevel": {"PrefixLevel": {"StorageMetrics": {"IsEnabled": True}}}}])
def test_every_billed_extra_counts_as_paid(level):
    config = {**LENS.lens_config(ACCOUNT, LOG, "storage-lens"), "AccountLevel": level}
    assert LENS.summary(config)["paid_extras"] is True


def test_a_configuration_with_no_export_has_no_bucket():
    assert LENS.summary({"IsEnabled": False}) == {"enabled": False, "bucket": None, "prefix": None, "format": None,
                                                  "paid_extras": False}


def test_turning_off_when_it_was_never_on_is_nothing_to_do_and_read_back_sees_it_gone():
    aws = FakeAws()
    control = aws.stubber("s3control", "us-east-1")
    missing(control)
    p = plan(aws, on=False)
    assert p.calls == () and p.before == {"storage_lens": None} and p.expected == {"storage_lens": None}
    missing(control)
    assert LENS.read_back(aws.client("s3control", "us-east-1"), p) == {"storage_lens": None}


def test_no_log_bucket_in_the_default_region_is_refused_before_aws_is_asked():
    with pytest.raises(PlanRefused) as e:
        LENS.plan_lens(None, None, ACCOUNT, type(S)(), True)
    assert "setup --log-buckets" in e.value.problems["destination"]


# ---- reading the report

class PagedS3(FakeS3):
    """Answers a listing two entries at a time, the way S3 pages long ones."""

    def list_objects_v2(self, Bucket, Prefix, Delimiter=None, ContinuationToken=None):
        whole = super().list_objects_v2(Bucket, Prefix, Delimiter)
        key = "CommonPrefixes" if Delimiter else "Contents"
        start = int(ContinuationToken or 0)
        page = {key: whole[key][start:start + 2]}
        if start + 2 < len(whole[key]):
            page["NextContinuationToken"] = str(start + 2)
        return page


def csv_of(*rows: str) -> bytes:
    return (HEADER + "".join(rows)).encode()


def test_a_long_listing_is_read_page_by_page():
    files = {f"{FOLDER}dt=2026-12-{d:02d}/x.csv": csv_of() for d in range(10, 15)}
    files.update({f"{FOLDER}dt=2026-12-15/part-{i}.csv": csv_of(row("demo-logs", "NonCurrentVersionStorageBytes", GIB))
                  for i in range(5)})
    reader = LENS.ReportReader(PagedS3(files), LOG, FOLDER)
    assert LENS.report_days(reader)[:2] == ["2026-12-15", "2026-12-14"] and len(LENS.report_days(reader)) == 6
    got = LENS.read_report(reader)
    assert got["day"] == "2026-12-15" and got["old_versions"]["gb"] == 5.0 and "cut" not in got


def test_no_day_folders_means_no_latest_day_and_stray_folders_are_not_days():
    files = {f"{FOLDER}manifest/x.json": b"{}", f"{FOLDER}notes/readme.txt": b"hi"}
    reader = LENS.ReportReader(FakeS3(files), LOG, FOLDER)
    assert LENS.report_days(reader) == []
    assert LENS.read_report(reader) is None


def test_a_late_report_falls_back_through_several_empty_days():
    files = {f"{FOLDER}dt=2026-12-16/manifest.json": b"{}", f"{FOLDER}dt=2026-12-15/manifest.json": b"{}",
             f"{FOLDER}dt=2026-12-14/r.csv": csv_of(row("demo-raw", "IncompleteMultipartUploadStorageBytes", GIB))}
    got = LENS.read_report(LENS.ReportReader(FakeS3(files), LOG, FOLDER))
    assert got["day"] == "2026-12-14" and got["unfinished_uploads"]["gb"] == 1.0


def test_only_started_folders_everywhere_is_still_waiting():
    files = {f"{FOLDER}dt=2026-12-1{d}/manifest.json": b"{}" for d in range(3)}
    assert LENS.read_report(LENS.ReportReader(FakeS3(files), LOG, FOLDER)) is None


def test_more_files_than_the_limit_are_cut_and_say_so(monkeypatch):
    monkeypatch.setattr(LENS, "MAX_FILES", 2)
    files = {f"{FOLDER}dt=2026-12-15/p{i}.csv": csv_of(row(f"demo-{i}", "NonCurrentVersionStorageBytes", GIB))
             for i in range(3)}
    fake = FakeS3(files)
    got = LENS.read_report(LENS.ReportReader(fake, LOG, FOLDER))
    assert got["cut"] is True and got["buckets"] == ["demo-0", "demo-1"] and got["old_versions"]["gb"] == 2.0
    assert ("get", f"{FOLDER}dt=2026-12-15/p2.csv") not in fake.asked


def test_files_past_the_size_limit_are_not_fetched_and_the_report_says_cut(monkeypatch):
    first = csv_of(row("demo-a", "NonCurrentVersionStorageBytes", GIB))
    monkeypatch.setattr(LENS, "MAX_BYTES", len(first) + 10)
    files = {f"{FOLDER}dt=2026-12-15/a.csv": first,
             f"{FOLDER}dt=2026-12-15/b.csv": csv_of(row("demo-b", "NonCurrentVersionStorageBytes", GIB))}
    fake = FakeS3(files)
    got = LENS.read_report(LENS.ReportReader(fake, LOG, FOLDER))
    assert got["cut"] is True and got["buckets"] == ["demo-a"]
    assert [k for what, k in fake.asked if what == "get"] == [f"{FOLDER}dt=2026-12-15/a.csv"]


def test_a_first_file_over_the_size_limit_is_an_error_so_the_last_good_report_stays(monkeypatch):
    monkeypatch.setattr(LENS, "MAX_BYTES", 10)
    files = {f"{FOLDER}dt=2026-12-15/a.csv": csv_of(row("demo-a", "NonCurrentVersionStorageBytes", GIB))}
    fake = FakeS3(files)
    with pytest.raises(LENS.ReportTooBig):
        LENS.read_report(LENS.ReportReader(fake, LOG, FOLDER))
    assert not [k for what, k in fake.asked if what == "get"]


def test_odd_rows_are_passed_over_not_counted():
    text = HEADER + (row("demo-a", "NonCurrentVersionStorageBytes", 0)
                     + row("demo-a", "IncompleteMultipartUploadStorageBytes", -5)
                     + f"V_1,x,2026-12-15,{ACCOUNT},us-east-1,STANDARD,BUCKET,,demo-a,NonCurrentVersionStorageBytes,n/a\n"
                     + f"V_1,x,2026-12-15,{ACCOUNT},us-east-1,STANDARD,BUCKET,,,NonCurrentVersionStorageBytes,5\n"
                     + row("demo-b", "NonCurrentVersionStorageBytes", GIB, cls="SOMETHING_NEW")
                     + f"V_1,x,2026-12-15,{ACCOUNT},,STANDARD,BUCKET,,demo-c,NonCurrentVersionStorageBytes,{GIB}\n")
    seen: set[str] = set()
    got = LENS.parse(text, None, seen)
    assert "demo-a" not in got and seen == {"demo-a", "demo-b", "demo-c"}
    # an unknown storage class and a row with no region are priced as Standard in the default region
    assert got["demo-b"]["old_versions"]["dollars"] == pytest.approx(got["demo-c"]["old_versions"]["dollars"])
    assert got["demo-b"]["old_versions"]["dollars"] > 0


def test_a_half_written_last_row_counts_as_nothing():
    text = HEADER + row("demo-a", "NonCurrentVersionStorageBytes", GIB) + f"V_1,x,2026-12-15,{ACCOUNT},us-east-1,STAN"
    got = LENS.parse(text)
    assert got == {"demo-a": {"old_versions": {"bytes": float(GIB), "dollars": pytest.approx(0.023)}}}


def test_a_broken_gzip_file_is_an_error_for_the_caller_to_keep():
    files = {f"{FOLDER}dt=2026-12-15/a.csv.gz": gzip.compress(csv_of(row("demo-a", "NonCurrentVersionStorageBytes", GIB)))[:20]}
    with pytest.raises((EOFError, OSError)):
        LENS.read_report(LENS.ReportReader(FakeS3(files), LOG, FOLDER))


def test_totals_over_named_buckets_only():
    per = {"a": {"old_versions": {"bytes": GIB, "dollars": 0.02}}, "b": {"unfinished_uploads": {"bytes": 2 * GIB,
                                                                                               "dollars": 0.05}}}
    assert LENS.totals(per, {"a"}) == {"old_versions": {"gb": 1.0, "dollars": 0.02},
                                       "unfinished_uploads": {"gb": 0.0, "dollars": 0.0}}


def test_a_failed_read_keeps_the_last_good_report(tmp_path):
    state = State(tmp_path / "state", clock=lambda: 1_800_000_000.0)
    state.save_lens_report({"day": "2026-12-15", "per_bucket": {}, "buckets": []})
    state.save_lens_report(None, problem="AccessDenied")
    kept = state.lens()
    assert kept["report"]["day"] == "2026-12-15" and kept["problem"] == "AccessDenied"
    state.save_lens_report({"day": "2026-12-16", "per_bucket": {}, "buckets": []})
    assert state.lens()["problem"] is None and state.lens()["report"]["day"] == "2026-12-16"


# ---- storage numbers (CloudWatch)

class Pages:
    """GetMetricData that answers in pages with NextToken, and counts the queries of each call."""

    def __init__(self) -> None:
        self.calls: list[tuple[int, str | None]] = []

    def get_metric_data(self, MetricDataQueries, StartTime, EndTime, NextToken=None):
        self.calls.append((len(MetricDataQueries), NextToken))
        t = datetime(2026, 12, 15, tzinfo=timezone.utc)
        if NextToken is None:
            return {"MetricDataResults": [{"Id": q["Id"], "Timestamps": [t], "Values": [1.0]}
                                          for q in MetricDataQueries], "NextToken": "more"}
        return {"MetricDataResults": [{"Id": q["Id"], "Timestamps": [t - timedelta(days=1)], "Values": [2.0]}
                                      for q in MetricDataQueries]}


def test_metric_data_is_read_in_pages_and_in_chunks_of_the_query_limit(monkeypatch):
    monkeypatch.setattr(ST, "MAX_QUERIES", 2)
    client = Pages()
    queries = [{"Id": f"q{i}"} for i in range(3)]
    end = datetime(2026, 12, 16, tzinfo=timezone.utc)
    got = ST._fetch(client, queries, end - timedelta(days=3), end)
    assert client.calls == [(2, None), (2, "more"), (1, None), (1, "more")]
    assert got["q2"] == {"2026-12-15": 1.0, "2026-12-14": 2.0} and set(got) == {"q0", "q1", "q2"}


@pytest.mark.parametrize("extra", ["ActivityMetrics", "AdvancedCostOptimizationMetrics", "AdvancedDataProtectionMetrics",
                                   "DetailedStatusCodesMetrics", "AdvancedPerformanceMetrics"])
@pytest.mark.parametrize("level", ["account", "bucket"])
def test_every_paid_extra_is_seen_on_both_levels(level, extra):
    config = LENS.lens_config(ACCOUNT, LOG, "lens")
    assert LENS.summary(config)["paid_extras"] is False
    top = config["AccountLevel"]
    (top if level == "account" else top["BucketLevel"])[extra] = {"IsEnabled": True}
    assert LENS.summary(config)["paid_extras"] is True
