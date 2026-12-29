"""Storage sizes and numbers coverage: CloudWatch's daily storage readings
on made-up buckets (units, every storage type, empty buckets and emptied storage types, missing metrics, paging,
failing regions), the hourly refresh (when CloudWatch is called and when not), and the words sizes are shown in.
A made-up CloudWatch answers from a table; no AWS calls."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

import pytest

from conftest import ACCOUNT  # noqa: F401 (the made-up account the fixtures use)
from test_b3 import NAME, NOW, check_doc, entry, world  # noqa: F401 (fixture)
from tidewater_s3 import history as H
from tidewater_s3 import limits as LIMITS
from tidewater_s3 import overview as OV
from tidewater_s3 import prices as PRICES
from tidewater_s3 import stats as ST
from tidewater_s3.settings import SettingsError, from_dict

GB = ST.GB
NOW_DT = datetime.fromtimestamp(NOW, timezone.utc)
TODAY = NOW_DT.date()


def day(n: int) -> datetime:
    """Midnight UTC n days before today (S3 stamps each day's number at midnight)."""
    return datetime.combine(TODAY - timedelta(days=n), datetime.min.time(), timezone.utc)


def iso(n: int) -> str:
    return (TODAY - timedelta(days=n)).isoformat()


class Watch:
    """A made-up CloudWatch: answers GetMetricData from {(bucket, metric, StorageType or FilterId): {datetime: value}},
    in pages of page_size results, and records every call."""

    def __init__(self, table=None, page_size: int = 10_000, fail: str | None = None):
        self.table = table or {}
        self.page_size = page_size
        self.fail = fail
        self.calls: list[dict] = []

    def get_metric_data(self, MetricDataQueries, StartTime, EndTime, NextToken=None):
        self.calls.append({"queries": MetricDataQueries, "start": StartTime, "end": EndTime, "token": NextToken})
        if self.fail:
            from botocore.exceptions import ClientError
            raise ClientError({"Error": {"Code": self.fail, "Message": "made up"}}, "GetMetricData")
        out = []
        for q in MetricDataQueries:
            m = q["MetricStat"]["Metric"]
            dims = {d["Name"]: d["Value"] for d in m["Dimensions"]}
            key = (dims["BucketName"], m["MetricName"], dims.get("StorageType") or dims.get("FilterId"))
            points = {t: v for t, v in self.table.get(key, {}).items() if StartTime <= t < EndTime}
            out.append({"Id": q["Id"], "Timestamps": list(points), "Values": list(points.values()), "StatusCode": "Complete"})
        start = int(NextToken or 0)
        page = out[start:start + self.page_size]
        more = start + self.page_size < len(out)
        return {"MetricDataResults": page, **({"NextToken": str(start + self.page_size)} if more else {})}


def size(table, bucket, gb, days=range(1, 11), stype="StandardStorage"):
    table[(bucket, "BucketSizeBytes", stype)] = {day(n): (gb(n) if callable(gb) else gb) * GB for n in days}


def objects(table, bucket, n_objects, days=range(1, 11)):
    table[(bucket, "NumberOfObjects", "AllStorageTypes")] = {day(n): float(n_objects) for n in days}


def collect(table, buckets, **kw):
    w = Watch(table)
    regions = {}
    st = ST.collect(lambda r: regions.setdefault(r, w), [{"bucket": b, "region": "us-east-1"} for b in buckets],
                    NOW_DT, **kw)
    return st, w


# ------------------------------------------------------------------ collect: what CloudWatch says, in GB

def test_no_buckets_calls_nothing_and_shows_nothing():
    st, w = collect({}, [])
    assert w.calls == [] and st["per_bucket"] == {} and st["size_gb"] == {} and st["daily"] == {}
    assert len(st["days"]) == ST.DAYS and st["days"][-1] == TODAY.isoformat()
    assert st["objects"] == [None] * ST.DAYS and st["cost"] == [None] * ST.DAYS     # unknown, never zero
    assert ST.latest(st["objects"]) is None

def test_a_bucket_with_no_numbers_is_unknown_with_objects_unknown_and_no_days():
    st, _ = collect({}, ["made-up-new"])
    pb = st["per_bucket"]["made-up-new"]
    assert pb == {"size_gb": None, "objects": None, "region": "us-east-1"}
    assert "made-up-new" not in st["daily"] and st["objects"] == [None] * ST.DAYS


def test_bytes_are_read_as_gb_of_1024_cubed():
    t = {}
    t[("made-up-a", "BucketSizeBytes", "StandardStorage")] = {day(1): float(GB)}
    t[("made-up-b", "BucketSizeBytes", "StandardStorage")] = {day(1): 1_000_000_000.0}
    st, _ = collect(t, ["made-up-a", "made-up-b"])
    assert st["per_bucket"]["made-up-a"]["size_gb"] == 1.0
    assert st["per_bucket"]["made-up-b"]["size_gb"] == round(1e9 / 1024 ** 3, 3) == 0.931


def test_a_few_bytes_are_kept_not_rounded_to_nothing_in_the_daily_history():
    t = {("made-up-a", "BucketSizeBytes", "StandardStorage"): {day(1): 5_000_000.0}}
    st, _ = collect(t, ["made-up-a"])
    assert st["daily"]["made-up-a"][iso(1)][0] == 0.005
    assert OV.size_text(0.005) != "0 GB"


@pytest.mark.parametrize("stype", sorted(ST.STORAGE_TYPES))
def test_every_storage_type_lands_in_its_group_at_its_price(stype):
    t = {}
    size(t, "made-up-a", 10.0, days=[1], stype=stype)
    st, _ = collect(t, ["made-up-a"])
    group = ST.STORAGE_TYPES[stype][0]
    assert list(st["size_gb"]) == [group] and ST.latest(st["size_gb"][group]) == 10.0
    assert ST.latest(st["cost"]) == round(10.0 * PRICES.price("us-east-1", stype), 2) > 0
    assert st["per_bucket"]["made-up-a"]["types"] == {stype: 10.0}
    assert any(stype in members for _, _, members in OV.CLASSES)   # and the Overview's class split shows it


@pytest.mark.parametrize("stype,base", sorted(PRICES.BILLED_AS.items()))
def test_billed_overhead_is_read_and_priced_as_aws_bills_it(stype, base):
    # Small objects in Infrequent Access are billed as 128 KB, archived objects keep an index: before, these
    # were not read at all and a bucket of small or archived objects looked smaller and cheaper than its bill.
    assert stype in ST.STORAGE_TYPES
    assert PRICES.price("us-east-1", stype) == PRICES.price("us-east-1", base) > 0
    assert PRICES.price("us-east-1", stype, {base: 0.5}) == 0.5          # an override of the base carries over
    assert PRICES.price("us-east-1", stype, {stype: 0.25, base: 0.5}) == 0.25


def test_small_objects_in_infrequent_access_count_their_billed_minimum():
    t = {}
    size(t, "made-up-a", 2.0, days=[1], stype="StandardIAStorage")
    size(t, "made-up-a", 3.0, days=[1], stype="StandardIASizeOverhead")
    st, _ = collect(t, ["made-up-a"])
    assert st["per_bucket"]["made-up-a"]["size_gb"] == 5.0
    assert ST.latest(st["cost"]) == round(5.0 * 0.0125, 2)


def test_storage_queries_keep_their_ids_and_names():
    _, w = collect({}, ["made-up-a"])
    q = {x["Id"]: x["MetricStat"] for x in w.calls[0]["queries"]}
    assert len(q) == len(ST.STORAGE_TYPES) + 1
    assert q["s0_0"]["Metric"]["Dimensions"] == [{"Name": "BucketName", "Value": "made-up-a"},
                                                 {"Name": "StorageType", "Value": "StandardStorage"}]
    assert q["o0"]["Metric"]["MetricName"] == "NumberOfObjects" and q["o0"]["Stat"] == "Average"
    assert all(m["Period"] == 86400 and m["Metric"]["Namespace"] == "AWS/S3" for m in q.values())


def test_the_window_is_thirty_whole_utc_days_ending_today():
    _, w = collect({}, ["made-up-a"])
    call = w.calls[0]
    assert call["end"] == day(-1) and call["start"] == day(ST.DAYS)


def test_a_reading_stamped_off_midnight_or_in_another_zone_counts_for_its_utc_day():
    east = timezone(timedelta(hours=5))
    t = {("made-up-a", "BucketSizeBytes", "StandardStorage"): {
        day(2).astimezone(east): 1.0 * GB, day(1) + timedelta(hours=7): 2.0 * GB}}
    st, _ = collect(t, ["made-up-a"])
    assert st["daily"]["made-up-a"] == {iso(2): [1.0, None, 0.023], iso(1): [2.0, None, 0.046]}


def test_days_before_the_window_reach_the_history_but_not_the_lines():
    t = {("made-up-a", "BucketSizeBytes", "StandardStorage"): {day(ST.DAYS): 1.0 * GB, day(1): 2.0 * GB}}
    st, _ = collect(t, ["made-up-a"])
    assert iso(ST.DAYS) in st["daily"]["made-up-a"] and iso(ST.DAYS) not in st["days"]
    assert [v for v in st["size_gb"]["Standard"] if v is not None] == [2.0]
    assert st["per_bucket"]["made-up-a"]["first_day"] == iso(ST.DAYS)


def test_sizes_objects_and_cost_add_up_over_buckets_and_types():
    t = {}
    size(t, "made-up-a", 100.0)
    size(t, "made-up-a", 50.0, stype="GlacierStorage")
    size(t, "made-up-b", lambda n: 10.0 + n)
    objects(t, "made-up-a", 1000)
    objects(t, "made-up-b", 20)
    st, _ = collect(t, ["made-up-a", "made-up-b"])
    assert set(st["size_gb"]) == {"Standard", "Glacier"}
    assert ST.latest(st["size_gb"]["Standard"]) == 111.0 and ST.latest(st["size_gb"]["Glacier"]) == 50.0
    assert ST.latest(st["objects"]) == 1020
    assert ST.latest(st["cost"]) == round(111 * 0.023 + 50 * 0.0036, 2)
    assert st["size_gb"]["Standard"][-1] is None          # today: S3 has not reported yet, so unknown
    a = st["per_bucket"]["made-up-a"]
    assert a["size_gb"] == 150.0 and a["objects"] == 1000 and a["standard_gb"] == 100.0 and a["standard_day"] == iso(1)
    assert a["first_day"] == iso(10) and a["last_day"] == iso(1) and a["first_size_gb"] == 150.0 and a["first_objects"] == 1000


def test_latest_skips_days_with_no_reading():
    assert ST.latest([None, 3.0, None]) == 3.0 and ST.latest([]) is None


# ------------------------------------------------------------------ empty buckets and emptied storage types

def test_a_storage_type_s3_stopped_reporting_is_empty_now():
    # Everything moved from Standard to Glacier five days ago: S3 stopped sending Standard's number. Before, the
    # bucket kept Standard's last number on top of Glacier's (counted twice) and the tips saw it still in Standard.
    t = {}
    size(t, "made-up-a", 80.0, days=range(6, 11))
    size(t, "made-up-a", 80.0, days=range(1, 6), stype="GlacierStorage")
    st, _ = collect(t, ["made-up-a"])
    a = st["per_bucket"]["made-up-a"]
    assert a["size_gb"] == 80.0 and a["types"] == {"GlacierStorage": 80.0}
    assert a["standard_gb"] == 0.0 and a["standard_day"] == iso(1)
    assert ST.latest(st["size_gb"]["Glacier"]) == 80.0 and ST.latest(st["size_gb"]["Standard"]) == 0.0


def test_a_bucket_emptied_days_ago_is_zero_from_the_day_after_its_last_number():
    # S3 sends nothing for an empty bucket. Before, an emptied bucket kept its last size for 30 days and the
    # Overview called it a new bucket "measured tomorrow" once its history ran past it.
    t = {}
    size(t, "made-up-full", 5.0)
    objects(t, "made-up-full", 10)
    size(t, "made-up-gone", 40.0, days=range(4, 11))
    objects(t, "made-up-gone", 300, days=range(4, 11))
    st, _ = collect(t, ["made-up-full", "made-up-gone"])
    g = st["per_bucket"]["made-up-gone"]
    assert g["size_gb"] == 0.0 and g["objects"] == 0 and g["empty_since"] == iso(3) and "types" not in g
    assert g["last_day"] == iso(1) and g["first_size_gb"] == 40.0
    assert st["daily"]["made-up-gone"][iso(4)] == [40.0, 300.0, 0.92]
    assert [st["daily"]["made-up-gone"][iso(n)] for n in (3, 2, 1)] == [[0.0, 0.0, 0.0]] * 3
    assert ST.latest(st["size_gb"]["Standard"]) == 5.0 and ST.latest(st["objects"]) == 10


def test_a_bucket_one_day_behind_is_a_number_on_its_way_not_empty():
    t = {}
    size(t, "made-up-a", 5.0, days=range(1, 11))
    size(t, "made-up-b", 7.0, days=range(2, 11))
    st, _ = collect(t, ["made-up-a", "made-up-b"])
    b = st["per_bucket"]["made-up-b"]
    assert b["size_gb"] == 7.0 and "empty_since" not in b and b["last_day"] == iso(2)
    assert iso(1) not in st["daily"]["made-up-b"]


def test_emptiness_is_judged_within_a_region_only():
    t = {}
    size(t, "made-up-us", 5.0, days=range(1, 11))
    size(t, "made-up-eu", 7.0, days=range(5, 11))
    w = Watch(t)
    st = ST.collect(lambda r: w, [{"bucket": "made-up-us", "region": "us-east-1"},
                                  {"bucket": "made-up-eu", "region": "eu-west-1"}], NOW_DT)
    assert st["per_bucket"]["made-up-eu"]["size_gb"] == 7.0 and len(w.calls) == 2


def test_a_lone_bucket_whose_numbers_stopped_keeps_its_last_size():
    # With nothing to compare against, a late CloudWatch and an emptied bucket look the same: the last size stays
    # (the nightly check and the Overview's "Sizes last read" say how old it is).
    t = {}
    size(t, "made-up-a", 9.0, days=range(6, 11))
    st, _ = collect(t, ["made-up-a"])
    assert st["per_bucket"]["made-up-a"]["size_gb"] == 9.0 and "empty_since" not in st["per_bucket"]["made-up-a"]


def test_an_emptied_bucket_counts_as_measured_at_zero_on_the_overview(tmp_path):
    t = {}
    size(t, "made-up-full", 5.0)
    size(t, "made-up-gone", 40.0, days=range(4, 11))
    st, _ = collect(t, ["made-up-full", "made-up-gone"])
    hist = H.History(tmp_path).merge(st["daily"], {}, iso(1))
    c = OV.counts({"buckets": [{"bucket": "made-up-full"}, {"bucket": "made-up-gone"}]}, hist)
    assert c.measured == {"made-up-full", "made-up-gone"} and c.unmeasured == [] and c.total_gb == 5.0


# ------------------------------------------------------------------ requests, latency, paging, failures

def test_request_numbers_and_latency_only_where_turned_on():
    t = {("made-up-a", "AllRequests", "EntireBucket"): {day(1): 900.0},
         ("made-up-a", "4xxErrors", "EntireBucket"): {day(1): 9.0},
         ("made-up-a", "FirstByteLatency", "EntireBucket"): {day(1): 41.26}}
    st, w = collect(t, ["made-up-a", "made-up-b"], metrics_on=["made-up-a"])
    ids = [q["Id"] for q in w.calls[0]["queries"]]
    assert {"r0_0", "r0_1", "r0_2", "l0"} <= set(ids) and not any(i.startswith(("r1_", "l1")) for i in ids)
    assert st["requests"]["Requests"]["made-up-a"][-2] == 900.0 and st["requests"]["S3 errors"]["made-up-a"][-2] is None
    assert st["latency"]["made-up-a"][-2] == 41.3 and "made-up-b" not in st["latency"]


def test_more_than_five_hundred_numbers_are_asked_in_several_calls():
    names = [f"made-up-{i:02d}" for i in range(25)]                 # 25 x 22 numbers = 550 queries
    t = {}
    size(t, names[-1], 3.0, days=[1])
    st, w = collect(t, names)
    assert [len(c["queries"]) for c in w.calls] == [ST.MAX_QUERIES, 25 * (len(ST.STORAGE_TYPES) + 1) - ST.MAX_QUERIES]
    assert st["per_bucket"][names[-1]]["size_gb"] == 3.0


def test_pages_of_one_answer_are_followed_to_the_end():
    t = {}
    size(t, "made-up-a", 4.0, days=[1])
    objects(t, "made-up-a", 12, days=[1])
    w = Watch(t, page_size=3)
    st = ST.collect(lambda r: w, [{"bucket": "made-up-a", "region": "us-east-1"}], NOW_DT)
    assert len(w.calls) > 2 and [c["token"] for c in w.calls][:3] == [None, "3", "6"]
    assert st["per_bucket"]["made-up-a"]["size_gb"] == 4.0 and st["per_bucket"]["made-up-a"]["objects"] == 12


def test_a_refusing_region_is_named_and_the_others_still_count():
    t = {}
    size(t, "made-up-us", 5.0, days=[1])
    good, bad = Watch(t), Watch(fail="AccessDenied")
    st = ST.collect(lambda r: good if r == "us-east-1" else bad, [{"bucket": "made-up-us", "region": "us-east-1"},
                                                               {"bucket": "made-up-eu", "region": "eu-west-1"}], NOW_DT)
    assert st["errors"] == [{"region": "eu-west-1", "error": "AccessDenied"}]
    assert set(st["per_bucket"]) == {"made-up-us"} and ST.latest(st["size_gb"]["Standard"]) == 5.0


def test_prices_override_and_regions_without_their_own_prices():
    t = {}
    size(t, "made-up-a", 10.0, days=[1])
    st, _ = collect(t, ["made-up-a"], prices={"StandardStorage": 0.1})
    assert ST.latest(st["cost"]) == 1.0
    w = Watch(t)
    st = ST.collect(lambda r: w, [{"bucket": "made-up-a", "region": "ap-south-2"}], NOW_DT)
    assert not PRICES.known_region("ap-south-2") and ST.latest(st["cost"]) == 0.23
    assert PRICES.price("us-east-1", "NoSuchStorage") == 0.0


# ------------------------------------------------------------------ the words sizes and counts are shown in

@pytest.mark.parametrize("gb,shown", [
    (0, ("0", "B")), (0.004, ("under 0.01", "GB")), (0.01, ("0.01", "GB")), (0.5, ("0.5", "GB")),
    (9.4, ("9.4", "GB")), (9.996, ("10", "GB")), (12.0, ("12", "GB")), (99.96, ("100", "GB")),
    (540, ("540", "GB")), (1000, ("1,000", "GB")), (1023.4, ("1,023", "GB")), (1023.6, ("1.00", "TB")),
    (1024, ("1.00", "TB")), (1536, ("1.50", "TB")), (1853.44, ("1.81", "TB")), (1024 * 1024, ("1,024.00", "TB")),
])
def test_size_words_use_aws_units(gb, shown):
    # GB is CloudWatch's bytes / 1024^3 (AWS bills the same GB); a TB is 1024 of them. Before, 1000 GB read as
    # "1.00 TB", 2.4% more than AWS's TB, and 999.6 GB read "1,000 GB".
    assert OV.size(gb) == shown


@pytest.mark.parametrize("n,shown", [
    (0, ("0", "")), (38000, ("38,000", "")), (999_949, ("999,949", "")), (999_950, ("1", "M")),
    (2_400_000, ("2.4", "M")), (2_400_000_000, ("2,400", "M")),
])
def test_object_counts_in_words(n, shown):
    assert OV.count(n) == shown


def test_size_limit_line_never_shows_zero_for_a_few_megabytes():
    assert LIMITS.line({"size_gb": 0.003, "limit_gb": 5, "percent": 0.06}) == "under 0.1 GB of 5 GB (0%)"
    assert LIMITS.line({"size_gb": 0, "limit_gb": 5, "percent": 0}) == "0.0 GB of 5 GB (0%)"
    assert LIMITS.line({"size_gb": 1500.04, "limit_gb": 2000, "percent": 75.0}) == "1,500.0 GB of 2,000 GB (75%)"


def test_stats_refresh_hours_is_one_to_a_week():
    assert from_dict({}).stats_refresh_hours == 24 and from_dict({"stats_refresh_hours": 168}).stats_refresh_hours == 168
    for bad in (0, 169, -1):
        with pytest.raises(SettingsError, match="stats_refresh_hours"):
            from_dict({"stats_refresh_hours": bad})


# ------------------------------------------------------------------ the Overview's counts while numbers arrive

def _hist(tmp_path, rows):
    return H.History(tmp_path).merge(rows, {}, max(d for b in rows.values() for d in b))


def test_while_one_bucket_has_today_and_another_not_yet_the_whole_day_before_is_shown(tmp_path):
    # S3 sends each bucket's day at its own time and the reading is hourly: before, for those hours the total
    # dropped the late bucket and called it "new bucket measured tomorrow".
    h = _hist(tmp_path, {"made-up-a": {iso(2): [10.0, 1, 0.2], iso(1): [11.0, 1, 0.3]},
                         "made-up-b": {iso(2): [500.0, 9, 11.5]}})
    c = OV.counts({"buckets": [{"bucket": "made-up-a"}, {"bucket": "made-up-b"}]}, h)
    assert c.last_day == iso(2) and c.total_gb == 510.0 and c.unmeasured == []


def test_once_every_bucket_has_the_new_day_it_is_shown(tmp_path):
    h = _hist(tmp_path, {"made-up-a": {iso(2): [10.0, 1, 0.2], iso(1): [11.0, 1, 0.3]},
                         "made-up-b": {iso(2): [500.0, 9, 11.5], iso(1): [501.0, 9, 11.6]}})
    c = OV.counts({"buckets": [{"bucket": "made-up-a"}, {"bucket": "made-up-b"}]}, h)
    assert c.last_day == iso(1) and c.total_gb == 512.0


def test_a_deleted_bucket_or_a_new_one_does_not_hold_the_day_back(tmp_path):
    h = _hist(tmp_path, {"made-up-a": {iso(2): [10.0, 1, 0.2], iso(1): [11.0, 1, 0.3]},
                         "made-up-deleted": {iso(2): [3.0, 1, 0.1]}})
    c = OV.counts({"buckets": [{"bucket": "made-up-a"}, {"bucket": "made-up-new"}]}, h)
    assert c.last_day == iso(1) and c.total_gb == 11.0 and c.unmeasured == ["made-up-new"]


def test_a_bucket_never_measured_is_new_or_empty_not_promised_for_tomorrow(tmp_path):
    h = _hist(tmp_path, {"made-up-a": {iso(1): [11.0, 1, 0.3]}})
    out = OV.build(OV.Inputs(result={"buckets": [{"bucket": "made-up-a", "status": "ok"}, {"bucket": "made-up-b", "status": "ok"}]},
                             check_at=NOW_DT, history=h, stats=None, stats_at=NOW_DT, stats_problem=None, tips=[],
                             metrics_on=[], activity=[], drift_since={}, hidden=None, timeline=None, needs=0,
                             now=NOW_DT))
    hero = out["board"][0]["panels"][0]
    assert hero["value"] == "11" and hero["line"] == "2 buckets · 1 bucket not measured yet (new or empty)"


def test_no_history_at_all_shows_no_total(tmp_path):
    c = OV.counts({"buckets": [{"bucket": "made-up-a"}]}, {"buckets": {}})
    assert c.total_gb is None and c.last_day is None and c.unmeasured == ["made-up-a"]


# ------------------------------------------------------------------ the hourly refresh, through the service

def _watch(world, table):
    w = Watch(table)
    world.aws.cloudwatch = lambda region: w
    world.tool.sync_stats = True
    return w


def _every_hour(world):
    # The default is once a day; these tests are about somebody who asked for every hour.
    world.tool._settings = replace(world.tool._settings, stats_refresh_hours=1)


def _two(world):
    b = dict(entry(), bucket="made-up-other")
    world.state.save_check(check_doc(entry(), b))


def test_hourly_reading_goes_on_until_every_bucket_has_yesterday(world):
    _every_hour(world)
    # Before, the first bucket with yesterday's number stopped the reading for the day, so a bucket S3 reported
    # an hour later kept the day before until the next day.
    _two(world)
    t = {}
    size(t, NAME, 5.0, days=range(1, 11))
    size(t, "made-up-other", 7.0, days=range(2, 11))
    w = _watch(world, t)
    world.call("GET", "/v1/pages/overview")
    n = len(w.calls)
    assert n >= 1
    world.clock[0] += 3600
    t[("made-up-other", "BucketSizeBytes", "StandardStorage")][day(1)] = 8.0 * GB
    world.call("GET", "/v1/pages/overview")
    assert len(w.calls) > n                                        # read again: one bucket was still behind
    m = len(w.calls)
    assert world.state.stats()["stats"]["per_bucket"]["made-up-other"]["size_gb"] == 8.0
    for _ in range(3):
        world.clock[0] += 3600
        if datetime.fromtimestamp(world.clock[0], timezone.utc).date() != TODAY:
            break
        world.call("GET", "/v1/pages/overview")
    assert len(w.calls) == m                                       # caught up: no more calls today


def test_within_the_hour_the_kept_reading_is_used(world):
    _every_hour(world)
    world.state.save_check(check_doc(entry()))
    t = {}
    size(t, NAME, 5.0, days=range(2, 11))                         # yesterday not in yet: not caught up
    w = _watch(world, t)
    world.call("GET", "/v1/pages/overview")
    n = len(w.calls)
    world.clock[0] += 1800
    world.call("GET", "/v1/pages/overview")
    assert len(w.calls) == n
    world.clock[0] += 1800
    world.call("GET", "/v1/pages/overview")
    assert len(w.calls) > n


def test_a_bucket_with_no_numbers_does_not_keep_the_reading_going(world):
    _two(world)
    t = {}
    size(t, NAME, 5.0, days=range(1, 11))                          # the other bucket: new or empty, no numbers
    w = _watch(world, t)
    world.call("GET", "/v1/pages/overview")
    n = len(w.calls)
    world.clock[0] += 3600
    if datetime.fromtimestamp(world.clock[0], timezone.utc).date() == TODAY:
        world.call("GET", "/v1/pages/overview")
        assert len(w.calls) == n


def test_with_no_numbers_at_all_it_looks_again_each_hour(world):
    _every_hour(world)
    world.state.save_check(check_doc(entry()))
    w = _watch(world, {})
    world.call("GET", "/v1/pages/overview")
    n = len(w.calls)
    world.clock[0] += 3600
    world.call("GET", "/v1/pages/overview")
    assert len(w.calls) > n


def test_a_changed_bucket_list_or_metrics_switch_reads_again_at_once(world):
    world.state.save_check(check_doc(entry()))
    t = {}
    size(t, NAME, 5.0, days=range(1, 11))
    w = _watch(world, t)
    world.call("GET", "/v1/pages/overview")
    n = len(w.calls)
    _two(world)
    world.call("GET", "/v1/pages/overview")
    assert len(w.calls) > n and "made-up-other" in world.state.stats()["stats"]["per_bucket"]
    n = len(w.calls)
    world.state.set_metrics(NAME, True)
    world.call("GET", "/v1/pages/overview")
    assert len(w.calls) > n and world.state.stats()["stats"]["metrics_on"] == [NAME]


def test_a_kept_reading_with_a_broken_time_is_read_again(world):
    world.state.save_check(check_doc(entry()))
    t = {}
    size(t, NAME, 5.0, days=range(1, 11))
    w = _watch(world, t)
    world.call("GET", "/v1/pages/overview")
    kept = world.state.stats()
    world.state._write("stats.json", {**kept, "at": "not a time"})
    n = len(w.calls)
    world.call("GET", "/v1/pages/overview")
    assert len(w.calls) > n


def test_the_first_reading_reaches_back_for_the_history_once(world):
    world.state.save_check(check_doc(entry()))
    t = {}
    size(t, NAME, 5.0, days=range(1, 100))
    w = _watch(world, t)
    world.call("GET", "/v1/pages/overview")
    spans = sorted({(c["end"] - c["start"]).days for c in w.calls})
    assert spans == [ST.DAYS + 1, H.BACKFILL_DAYS + 1]
    # CloudWatch had 99 days: that is all there is, and the reading does not reach back again.
    assert H.History(world.state.folder).span() == 99 and not H.History(world.state.folder).needs_backfill()
    n = len(w.calls)
    world.call("GET", "/v1/pages/overview")
    assert all((c["end"] - c["start"]).days != H.BACKFILL_DAYS + 1 for c in w.calls[n:])


def test_cloudwatch_refusing_everywhere_keeps_the_last_numbers_and_says_why(world):
    world.state.save_check(check_doc(entry()))
    t = {}
    size(t, NAME, 5.0, days=range(1, 11))
    _watch(world, t)
    world.call("GET", "/v1/pages/overview")
    world.aws.cloudwatch = lambda region: Watch(fail="AccessDenied")
    world.clock[0] += 2 * 86400
    over = world.call("GET", "/v1/pages/overview")[1]
    assert world.state.stats_problem() == "AccessDenied"
    assert world.state.stats()["stats"]["per_bucket"][NAME]["size_gb"] == 5.0
    assert "AWS (CloudWatch) refused to give the storage numbers the last time" in str(over)


def test_one_region_refusing_keeps_the_good_reading_and_names_the_problem(world):
    eu = dict(entry(), bucket="made-up-eu", region="eu-west-1")
    world.state.save_check(check_doc(entry(), eu))
    t = {}
    size(t, NAME, 5.0, days=range(1, 11))
    good = Watch(t)
    world.aws.cloudwatch = lambda region: good if region == "us-east-1" else Watch(fail="Throttling")
    world.tool.sync_stats = True
    world.call("GET", "/v1/pages/overview")
    assert world.state.stats() is None and world.state.stats_problem() == "Throttling"
    assert H.bucket_value(H.History(world.state.folder).read(), NAME, iso(1)) == 5.0


def test_home_card_shows_tb_in_aws_units(world):
    world.state.save_check(check_doc(entry()))
    t = {}
    size(t, NAME, 1536.0, days=range(1, 11))
    _watch(world, t)
    over = world.call("GET", "/v1/pages/overview")[1]
    card = next(c for c in over["cards"] if c["label"] == "Total size")
    assert card["unit"] == "TB" and card["value"] == 1.5 and card["series"][-1] == 1.5


def test_bucket_page_shows_an_emptied_bucket_and_sizes_in_words(world):
    _two(world)
    t = {}
    size(t, "made-up-other", 5.0, days=range(1, 11))
    size(t, NAME, 2048.0, days=range(5, 11))
    _watch(world, t)
    world.call("GET", "/v1/pages/overview")
    world.aws.account = None    # no sign-in: the page shows the last check and the kept numbers
    facts = {f["label"]: f for f in world.call("GET", f"/v1/pages/buckets/{NAME}")[1]["facts"]}
    assert facts["Size"]["value"] == "0 B" and facts["Size"]["details"].startswith(f"empty since {iso(4)}")
    assert facts["Objects"]["value"] == "0 objects"
    facts = {f["label"]: f for f in world.call("GET", "/v1/pages/buckets/made-up-other")[1]["facts"]}
    assert facts["Size"]["value"] == "5 GB" and facts["Size"]["details"] == "CloudWatch, once a day"
