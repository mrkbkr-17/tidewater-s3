"""Overview page and Storage Lens reader edge cases: no report
yet, a late or half-written report, two regions, an empty account. Made-up account, buckets and rows; no AWS."""

from __future__ import annotations

import gzip
from datetime import datetime, timedelta, timezone

import pytest
from conftest import ACCOUNT, FakeAws
from tidewater_s3 import history as H
from tidewater_s3 import lens as LENS
from tidewater_s3 import overview as OV
from tidewater_s3 import prices as PRICES
from tidewater_s3.settings import from_dict
from tidewater_s3.state import State
from tidewater_s3.web import BucketsTool

from test_lens import GIB, HEADER, FakeS3

LOG = "demo-access-logs"
S = from_dict({"regions": ["us-east-1"], "access_log_buckets": {"us-east-1": LOG}})
TWO = from_dict({"regions": ["us-east-1", "eu-west-1"],
                 "access_log_buckets": {"us-east-1": LOG, "eu-west-1": "demo-access-logs-eu"}})
FOLDER = LENS.report_folder(S, ACCOUNT)
NOW = datetime(2026, 12, 16, 15, 0, tzinfo=timezone.utc)


def row(bucket: str, metric: str, value: float, region: str = "us-east-1", cls: str = "STANDARD",
        kind: str = "BUCKET") -> str:
    return f"V_1,{LENS.LENS_ID},2026-12-15,{ACCOUNT},{region},{cls},{kind},,{bucket},{metric},{int(value)}\n"


def reader(files: dict[str, bytes]) -> tuple[LENS.ReportReader, FakeS3]:
    fake = FakeS3(files)
    return LENS.ReportReader(fake, LOG, FOLDER), fake


def board(hidden=None, result=..., history=None, check_at=...) -> dict:
    res = {"buckets": [{"bucket": "demo-logs", "status": "ok"}]} if result is ... else result
    i = OV.Inputs(result=res, check_at=(NOW - timedelta(hours=3)) if check_at is ... else check_at,
                  history=history or {"buckets": {}}, stats=None, stats_at=None, stats_problem=None, tips=[],
                  metrics_on=[], activity=[], drift_since={}, hidden=hidden, timeline=None, needs=0, now=NOW)
    return OV.build(i)


def panel(doc: dict, key: str) -> dict | None:
    return next((p for r in doc["board"] for p in r["panels"] if p.get("key") == key), None)


# ---- no report yet

def test_no_report_yet_reads_as_waiting_never_as_zero(tmp_path):
    r, _ = reader({})
    assert LENS.read_report(r) is None
    tool = BucketsTool(S, FakeAws(), State(tmp_path))
    tool.aws.report_reader = lambda region, bucket, prefix: r
    tool._read_lens()
    got = tool._hidden([{"bucket": "demo-logs", "status": "ok"}])
    assert "old_versions" not in got and "48 hours" in got["waiting"]
    card = panel(board(hidden=got), "hidden")
    assert card["rows"][0]["missing"] == "Waiting for S3's first daily report" and "figure" not in card["rows"][0]
    assert card["line"] == got["waiting"]


# ---- a late or half-written report

def test_a_day_folder_with_no_files_yet_falls_back_to_the_day_before():
    files = {f"{FOLDER}dt=2026-12-14/a.csv": (HEADER + row("demo-logs", "NonCurrentVersionStorageBytes", 5 * GIB)).encode(),
             f"{FOLDER}dt=2026-12-15/_started": b""}       # S3 has begun the day but no CSV is there yet
    got = LENS.read_report(reader(files)[0])
    assert got["day"] == "2026-12-14" and got["old_versions"]["gb"] == 5.0
    only_started, _ = reader({f"{FOLDER}dt=2026-12-15/_started": b""})
    assert LENS.read_report(only_started) is None


def test_a_bucket_the_report_does_not_cover_yet_is_named_not_counted_as_none(tmp_path):
    text = (HEADER + row("demo-logs", "StorageBytes", 50 * GIB)
            + row("demo-logs", "NonCurrentVersionStorageBytes", 2 * GIB))
    got = LENS.read_report(reader({f"{FOLDER}dt=2026-12-15/a.csv": text.encode()})[0])
    assert got["buckets"] == ["demo-logs"]
    tool = BucketsTool(S, FakeAws(), State(tmp_path))
    tool.state.save_lens_report(got)
    hidden = tool._hidden([{"bucket": "demo-logs", "status": "ok"}, {"bucket": "demo-new", "status": "ok"},
                           {"bucket": "demo-gone", "status": "missing"}])
    assert hidden["not_in_report"] == ["demo-new"]
    line = panel(board(hidden=hidden), "hidden")["line"]
    assert "1 bucket not in it yet (demo-new)" in line and "next report" in line


def test_a_report_kept_before_bucket_lists_still_shows(tmp_path):
    tool = BucketsTool(S, FakeAws(), State(tmp_path))
    tool.state.save_lens_report({"day": "2026-12-15", "per_bucket": {"demo-logs": {"old_versions": {"bytes": GIB, "dollars": 0.02}}}})
    hidden = tool._hidden([{"bucket": "demo-logs", "status": "ok"}])
    assert "not_in_report" not in hidden and hidden["old_versions"]["gb"] == 1.0


def test_a_late_report_says_so_and_turns_amber():
    figures = {"old_versions": {"gb": 3.0, "dollars": 0.07}, "unfinished_uploads": {"gb": 0.0, "dollars": 0.0}}
    fresh = panel(board(hidden={**figures, "day": "2026-12-15"}), "hidden")
    assert "tone" not in fresh and fresh["line"].startswith("From S3's daily report of Dec 15")
    late = panel(board(hidden={**figures, "day": "2026-12-10"}), "hidden")
    assert late["tone"] == "attention" and "newest daily report is from Dec 10, later than usual" in late["line"]
    assert late["rows"][0]["figure"] == "3 GB · $0.07"     # the last figures still show


def test_too_many_files_reads_the_first_ones_and_says_cut():
    files = {f"{FOLDER}dt=2026-12-15/{k:03}.csv": (HEADER + row(f"demo-{k}", "IncompleteMultipartUploadStorageBytes", GIB)).encode()
             for k in range(LENS.MAX_FILES + 2)}
    got = LENS.read_report(reader(files)[0])
    assert got["cut"] is True and got["unfinished_uploads"]["gb"] == float(LENS.MAX_FILES)
    small = LENS.read_report(reader({f"{FOLDER}dt=2026-12-15/a.csv": HEADER.encode()})[0])
    assert "cut" not in small


def test_a_small_file_that_unpacks_to_too_much_is_not_read(monkeypatch):
    text = (HEADER + row("demo-logs", "NonCurrentVersionStorageBytes", GIB)).encode()
    monkeypatch.setattr(LENS, "MAX_BYTES", 10_000)        # both packed files are far below it
    packed = gzip.compress(text + b"\n" * 100_000)
    with pytest.raises(LENS.ReportTooBig):
        LENS.read_report(reader({f"{FOLDER}dt=2026-12-15/a.csv.gz": packed})[0])
    whole = f"{FOLDER}dt=2026-12-15/a.csv.gz"
    assert LENS._unpacked(gzip.compress(text)) == text
    got = LENS.read_report(reader({whole: gzip.compress(text), f"{FOLDER}dt=2026-12-15/b.csv.gz": packed})[0])
    assert got["cut"] is True and got["old_versions"]["gb"] == 1.0


def test_a_broken_line_is_skipped_not_fatal():
    text = (HEADER + row("demo-logs", "NonCurrentVersionStorageBytes", GIB)
            + f"V_1,{LENS.LENS_ID},2026-12-15,{ACCOUNT},us-east-1,STANDARD,BUCKET,,demo-logs,NonCurrentVersionStorageBytes,n/a\n"
            + "V_1,truncated\n")
    got = LENS.read_report(reader({f"{FOLDER}dt=2026-12-15/a.csv.gz": gzip.compress(text.encode())})[0])
    assert got["old_versions"]["gb"] == 1.0


def test_a_few_megabytes_never_show_as_zero():
    assert OV.size_text(0.003) == "under 0.01 GB"
    assert OV.size_text(0.0) == "0 B"
    card = panel(board(hidden={"old_versions": {"gb": 0.003, "dollars": 0.00007},
                               "unfinished_uploads": {"gb": 0.0, "dollars": 0.0}, "day": "2026-12-15"}), "hidden")
    assert card["rows"][0]["figure"] == "under 0.01 GB · $0.00" and card["rows"][1]["figure"] == "No data"


# ---- two regions

def test_two_regions_one_report_each_bucket_at_its_own_price(monkeypatch):
    monkeypatch.setitem(PRICES.PRICES, "eu-west-1", {**PRICES.PRICES["us-east-1"], "StandardStorage": 0.05})
    text = (HEADER + row("demo-us", "NonCurrentVersionStorageBytes", 10 * GIB)
            + row("demo-eu", "NonCurrentVersionStorageBytes", 10 * GIB, region="eu-west-1")
            + row("demo-eu", "IncompleteMultipartUploadStorageBytes", 2 * GIB, region="eu-west-1"))
    got = LENS.read_report(reader({f"{FOLDER}dt=2026-12-15/a.csv": text.encode()})[0])
    assert got["per_bucket"]["demo-us"]["old_versions"]["dollars"] == 10 * PRICES.price("us-east-1", "StandardStorage")
    assert got["per_bucket"]["demo-eu"]["old_versions"]["dollars"] == 10 * 0.05
    assert got["old_versions"]["gb"] == 20.0 and got["buckets"] == ["demo-eu", "demo-us"]


def test_two_regions_read_only_the_default_regions_log_bucket(tmp_path):
    aws = FakeAws()
    asked = []
    text = (HEADER + row("demo-us", "NonCurrentVersionStorageBytes", GIB)
            + row("demo-eu", "NonCurrentVersionStorageBytes", GIB, region="eu-west-1"))
    fake = FakeS3({f"{LENS.report_folder(TWO, ACCOUNT)}dt=2026-12-15/a.csv": text.encode()})

    def make(region, bucket, prefix):
        asked.append((region, bucket))
        return LENS.ReportReader(fake, bucket, prefix)
    aws.report_reader = make
    tool = BucketsTool(TWO, aws, State(tmp_path))
    tool._read_lens()
    assert asked == [("us-east-1", LOG)]
    hidden = tool._hidden([{"bucket": "demo-us", "region": "us-east-1", "status": "ok"},
                           {"bucket": "demo-eu", "region": "eu-west-1", "status": "ok"}])
    assert hidden["old_versions"]["gb"] == 2.0 and hidden["not_in_report"] == []


def test_two_regions_without_a_log_bucket_in_the_default_one_say_what_is_needed(tmp_path):
    only_eu = from_dict({"regions": ["us-east-1", "eu-west-1"], "access_log_buckets": {"eu-west-1": "demo-access-logs-eu"}})
    tool = BucketsTool(only_eu, FakeAws(), State(tmp_path))
    tool._read_lens()       # nothing to read and nothing asked
    assert tool.state.lens() == {}
    assert tool._hidden([{"bucket": "demo-eu"}]) == {"off": "Needs a log bucket. Setup makes it."}


def test_two_regions_count_once_in_the_shared_total(tmp_path):
    daily = {"demo-us": {"2026-12-15": [100.0, 10, 2.3]}, "demo-eu": {"2026-12-15": [50.0, 5, 1.15]}}
    hist = H.History(tmp_path).merge(daily, {"demo-us": "us-east-1", "demo-eu": "eu-west-1"}, "2026-12-15")
    res = {"buckets": [{"bucket": "demo-us", "status": "ok", "region": "us-east-1"},
                       {"bucket": "demo-eu", "status": "ok", "region": "eu-west-1"}]}
    out = board(result=res, history=hist)
    assert out["counts"].total_gb == 150.0 and out["counts"].buckets == 2
    assert panel(out, "size")["value"] == "150"

# ---- an empty account

def test_an_empty_account_report_is_read_as_nothing_hidden():
    text = HEADER + row("", "StorageBytes", 0, kind="ACCOUNT")
    got = LENS.read_report(reader({f"{FOLDER}dt=2026-12-15/a.csv": text.encode()})[0])
    assert got["per_bucket"] == {} and got["buckets"] == []
    assert got["old_versions"] == {"gb": 0.0, "dollars": 0.0}


def test_an_empty_account_shows_no_buckets_and_a_way_to_make_one():
    out = board(result={"buckets": []}, hidden={"old_versions": {"gb": 0.0, "dollars": 0.0}})
    assert [p["key"] for r in out["board"] for p in r["panels"]] == ["size"]
    assert panel(out, "size")["empty"]["title"] == "No buckets yet"
    assert out["counts"].total_gb is None and out["head"]["fresh"]["tone"] == "idle"


def test_before_the_first_check_it_waits_rather_than_saying_no_buckets():
    out = board(result=None, check_at=None)
    empty = panel(out, "size")["empty"]
    assert empty["title"] == "Waiting for the first check" and "nightly check" in empty["line"]


def test_the_tool_overview_of_an_empty_account_draws(tmp_path):
    tool = BucketsTool(S, FakeAws(), State(tmp_path))
    doc = tool._overview()
    hero = next(p for r in doc["board"] for p in r["panels"] if p.get("key") == "size")
    assert hero["empty"]["title"] == "Waiting for the first check"


def test_partial_report_warns_instead_of_promising_missing_buckets_next_time(tmp_path):
    tool = BucketsTool(S, FakeAws(), State(tmp_path))
    tool.state.save_lens_report({"day": "2026-12-15", "per_bucket": {}, "buckets": [], "cut": True})
    hidden = tool._hidden([{"bucket": "demo-logs", "status": "ok"}])
    card = panel(board(hidden=hidden), "hidden")
    assert card["tone"] == "attention" and "Totals may be low" in card["line"]
    assert "next report" not in card["line"]
    assert "Totals may be low" in tool._cleanup_page()["facts"][0]["value"]
