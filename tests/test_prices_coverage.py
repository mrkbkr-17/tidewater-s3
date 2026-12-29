"""Prices, storage numbers, savings tips and the Overview's money, size and percent words: missing prices, zero
sizes, rounding, damaged readings. Made-up readings and a made-up price table only; no AWS calls."""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone

import pytest
from botocore.stub import ANY
from conftest import FakeAws

from tidewater_s3 import history as H
from tidewater_s3 import overview as OV
from tidewater_s3 import prices as PRICES
from tidewater_s3 import stats as ST
from tidewater_s3 import tips as T
from tidewater_s3.settings import from_dict

S = from_dict({})
NOW = datetime(2026, 12, 16, 15, 0, tzinfo=timezone.utc)
TODAY = NOW.date().isoformat()
GB = ST.GB


@pytest.fixture
def dear_region(monkeypatch):
    """A made-up region whose Standard costs twice us-east-1's."""
    table = dict(PRICES.PRICES["us-east-1"], StandardStorage=0.046, StandardIAStorage=0.025)
    monkeypatch.setitem(PRICES.PRICES, "xx-test-1", table)
    return "xx-test-1"


# ------------------------------------------------------------------ prices.py

def test_price_known_region_and_type():
    assert PRICES.price("us-east-1", "StandardStorage") == pytest.approx(0.023)
    assert PRICES.known_region("us-east-1") and PRICES.known_region("eu-west-1")


def test_price_unknown_region_uses_the_default_and_says_so():
    assert not PRICES.known_region("xx-nowhere-9")
    assert PRICES.price("xx-nowhere-9", "GlacierStorage") == PRICES.price(PRICES.DEFAULT_REGION, "GlacierStorage")
    assert PRICES.price("", "StandardStorage") == pytest.approx(0.023)


def test_price_of_a_type_with_no_price_is_zero_not_an_error():
    assert PRICES.price("us-east-1", "NoSuchStorage") == 0.0


@pytest.mark.parametrize("overhead", sorted(PRICES.BILLED_AS))
def test_overhead_is_billed_at_its_type(overhead):
    assert PRICES.price("us-east-1", overhead) == PRICES.price("us-east-1", PRICES.BILLED_AS[overhead])


def test_overrides_win_and_reach_the_overhead_types():
    over = {"StandardStorage": 0.1}
    assert PRICES.price("eu-west-1", "StandardStorage", over) == 0.1
    assert PRICES.price("eu-west-1", "GlacierStagingStorage", over) == 0.1      # billed as Standard
    assert PRICES.price("eu-west-1", "StandardIAStorage", over) == pytest.approx(0.0125)
    assert PRICES.price("eu-west-1", "StandardStorage", {"StandardStorage": 0}) == 0.0


def test_overhead_with_its_own_price_in_a_region_uses_it(monkeypatch):
    monkeypatch.setitem(PRICES.PRICES, "xx-own-1", {"StandardStorage": 0.03, "GlacierStagingStorage": 0.05})
    assert PRICES.price("xx-own-1", "GlacierStagingStorage") == 0.05
    assert PRICES.price("xx-own-1", "DeepArchiveStagingStorage") == 0.03


def test_high_speed_storage_has_each_regions_price_until_the_setting_is_changed():
    def cost(region, s):
        return PRICES.rate(region, PRICES.EXPRESS, s.storage_prices)
    assert cost("ap-northeast-1", S) == pytest.approx(0.124) and cost("sa-east-1", S) == pytest.approx(0.194)
    assert cost("xx-nowhere-9", S) == pytest.approx(S.express_cents_per_hundred_gb / 10_000)     # not listed: the setting
    own = from_dict({"express_cents_per_hundred_gb": 900})
    assert {cost(r, own) for r in (*PRICES.EXPRESS_CENTS, "xx-nowhere-9")} == {0.09}
    assert PRICES.EXPRESS_CENTS[PRICES.DEFAULT_REGION] == S.express_cents_per_hundred_gb


def test_the_us_east_1_note_leaves_out_high_speed_buckets_with_a_price():
    from tidewater_s3.web import _unpriced
    fast = {"region": "ap-northeast-1", "kind": "express"}
    assert _unpriced([fast]) == []
    assert _unpriced([fast, {"region": "ap-northeast-1"}, {"region": "us-east-1"}]) == ["ap-northeast-1"]


def test_every_storage_type_has_a_price_above_zero():
    for t in ST.STORAGE_TYPES:
        for region in PRICES.PRICES:
            assert PRICES.price(region, t) > 0, (region, t)


# ------------------------------------------------------------------ stats.py: zero sizes and rounding

def _collect(results, region="us-east-1", name="zz-made-up"):
    aws = FakeAws()
    stub = aws.stubber("cloudwatch", region)
    stub.add_response("get_metric_data", {"MetricDataResults": results},
                      {"MetricDataQueries": ANY, "StartTime": ANY, "EndTime": ANY})
    return ST.collect(lambda r: aws.client("cloudwatch", r), [{"bucket": name, "region": region}], NOW)


def _series(qid, values):
    return {"Id": qid, "Label": "", "Timestamps": [NOW - timedelta(days=i) for i in range(len(values))],
            "Values": values, "StatusCode": "Complete"}


def test_a_bucket_of_zero_bytes_costs_nothing_and_has_no_types():
    st = _collect([_series("s0_0", [0.0, 0.0]), _series("o0", [0.0, 0.0])])
    pb = st["per_bucket"]["zz-made-up"]
    assert pb["size_gb"] == 0.0 and pb["objects"] == 0 and "types" not in pb
    assert pb["standard_gb"] == 0.0
    assert ST.latest(st["cost"]) == 0.0 and ST.latest(st["objects"]) == 0
    assert st["daily"]["zz-made-up"][TODAY] == [0.0, 0.0, 0.0]


def test_a_few_bytes_stay_distinct_from_zero():
    st = _collect([_series("s0_0", [1000.0]), _series("o0", [3.0])])
    pb = st["per_bucket"]["zz-made-up"]
    assert pb["size_gb"] == 1000 / GB and pb["types"] == {"StandardStorage": 1000 / GB} and pb["objects"] == 3
    assert ST.latest(st["cost"]) == 0.0      # a fraction of a cent
    assert st["daily"]["zz-made-up"][TODAY][2] == 0.0


def test_cost_is_priced_at_the_buckets_region(dear_region):
    st = _collect([_series("s0_0", [100.0 * GB])], region=dear_region)
    assert ST.latest(st["cost"]) == pytest.approx(4.6)
    assert st["daily"]["zz-made-up"][TODAY][2] == pytest.approx(4.6)


def test_cost_of_an_unknown_region_uses_the_default_prices():
    st = _collect([_series("s0_0", [100.0 * GB])], region="xx-nowhere-9")
    assert ST.latest(st["cost"]) == pytest.approx(2.3)


def test_cost_rounds_to_the_cent_per_day_and_to_a_hundredth_of_a_cent_per_bucket():
    st = _collect([_series("s0_0", [1.234567 * GB])])
    assert ST.latest(st["cost"]) == round(1.234567 * 0.023, 2)
    assert st["daily"]["zz-made-up"][TODAY][2] == round(1.234567 * 0.023, 4)
    assert st["per_bucket"]["zz-made-up"]["size_gb"] == 1.235


def test_latest_with_gaps():
    assert ST.latest([]) is None and ST.latest([None, None]) is None
    assert ST.latest([1.0, None]) == 1.0 and ST.latest([0.0]) == 0.0


# ------------------------------------------------------------------ tips.py

def entry(name="zz-made-up", retention=365, transitions=(), region="us-east-1", **kw):
    return {"bucket": name, "region": region, "status": "ok", "retention_days": retention,
            "transitions": list(transitions), **kw}


def reading(standard=200.0, size=None, first=None, objects=1000, first_objects=1000, days=20, region="us-east-1"):
    last = NOW.date()
    return {"size_gb": size if size is not None else standard, "objects": objects, "region": region,
            "standard_gb": standard, "first_day": str(last - timedelta(days=days)), "last_day": str(last),
            "first_size_gb": first if first is not None else standard, "first_objects": first_objects}


def tips(per, buckets=None, settings=S, metrics=()):
    return T.tips({"per_bucket": per}, {"buckets": buckets if buckets is not None else [entry(n) for n in per]},
                  settings, metrics)


def test_cold_saving_at_us_east_1_prices():
    [t] = tips({"zz-made-up": reading(200.0)})
    assert t["kind"] == "cold" and t["saving"] == round(200 * (0.023 - 0.0125), 2)
    assert t["title"] == "200 GB in Standard, never moved to cheaper storage"
    assert "$0.0125 per GB a month, not $0.023" in t["why"]


def test_cold_saving_uses_the_buckets_region(dear_region):
    [t] = tips({"zz-made-up": reading(200.0, region=dear_region)}, [entry(region=dear_region)])
    assert t["saving"] == round(200 * (0.046 - 0.025), 2)
    assert "$0.025 per GB a month, not $0.046" in t["why"]


def test_cold_saving_region_from_the_check_when_the_reading_has_none(dear_region):
    r = reading(200.0)
    del r["region"]
    [t] = tips({"zz-made-up": r}, [entry(region=dear_region)])
    assert t["saving"] == round(200 * (0.046 - 0.025), 2)


def test_cold_saving_in_an_unknown_region_uses_the_default_prices():
    [t] = tips({"zz-made-up": reading(200.0, region="xx-nowhere-9")}, [entry(region="xx-nowhere-9")])
    assert t["saving"] == round(200 * (0.023 - 0.0125), 2)


def test_cold_saving_never_below_zero(monkeypatch):
    monkeypatch.setitem(PRICES.PRICES, "xx-odd-1", {"StandardStorage": 0.01, "StandardIAStorage": 0.02})
    assert tips({"zz-made-up": reading(5000.0, region="xx-odd-1")}, [entry(region="xx-odd-1")]) == []


@pytest.mark.parametrize("gb,title", [(2048.0, "2.00 TB"), (150.4, "150 GB"), (99.5, "99.5 GB")])
def test_cold_title_sizes_read_like_the_overview(gb, title):
    [t] = tips({"zz-made-up": reading(gb)}, settings=from_dict({"tip_min_saving_cents": 0}))
    assert t["title"] == f"{title} in Standard, never moved to cheaper storage"


def test_under_a_gb_never_reads_zero_gb():
    s = from_dict({"tip_min_saving_cents": 0})
    [t] = tips({"zz-made-up": reading(0.6)}, settings=s)
    assert t["title"].startswith("0.6 GB") and t["saving"] == 0.01


@pytest.mark.parametrize("gb", [0.0, 0.0001, 0.4])
def test_a_tip_worth_nothing_is_not_shown_even_with_no_floor(gb):
    s = from_dict({"tip_min_saving_cents": 0})
    assert tips({"zz-made-up": reading(gb, first=gb)}, settings=s) == []


def test_floor_edges():
    gb = 1 / (0.023 - 0.0125)          # exactly a dollar a month
    assert [t["saving"] for t in tips({"zz-made-up": reading(gb)})] == [1.0]
    assert tips({"zz-made-up": reading(gb * 0.99)}) == []


@pytest.mark.parametrize("bad", ["200", None, -5.0, math.nan, math.inf, True, [200], {"gb": 1}])
def test_a_damaged_standard_size_gives_no_cold_tip_and_no_crash(bad):
    r = reading(200.0)
    r["standard_gb"] = bad
    assert [t for t in tips({"zz-made-up": r}) if t["kind"] == "cold"] == []


@pytest.mark.parametrize("bad", ["365", True, None, -1, 365.0, [365]])
def test_a_damaged_retention_gives_no_cold_tip(bad):
    assert tips({"zz-made-up": reading(200.0)}, [entry(retention=bad)]) == []


@pytest.mark.parametrize("kept,shown", [(None, False), (0, False), (7, False), (15, True), ("x", False), (True, False)])
def test_a_buckets_own_old_version_days_count_toward_ia_30(kept, shown):
    # Moved at 30 days, expires at 45, then kept as an old version: in IA 15 + kept days, needs 30.
    e = entry(retention=45, **({} if kept is None else {"old_version_days": kept}))
    found = tips({"zz-made-up": reading(200.0)}, [e])
    assert bool(found) is shown


def test_no_ia_preset_suggests_standard_ia_30():
    s = from_dict({"transition_presets": {"deep": "DEEP_ARCHIVE:180"}, "default_storage": "standard"})
    [t] = tips({"zz-made-up": reading(200.0)}, settings=s)
    assert t["how"] == "tw-s3 change zz-made-up --transition STANDARD_IA:30 --confirm zz-made-up"


def test_old_versions_tip_sizes_and_percent():
    [t] = tips({"zz-made-up": reading(0.0, size=300.0, first=200.0)})
    assert t["kind"] == "old-versions" and t["saving"] == round(100 * 0.023, 2)
    assert t["title"] == "Grew 100 GB (50%) with about the same number of files"
    assert "near 1,000." in t["why"]


def test_old_versions_tip_priced_at_the_region(dear_region):
    [t] = tips({"zz-made-up": reading(0.0, size=300.0, first=200.0, region=dear_region)}, [entry(region=dear_region)])
    assert t["saving"] == round(100 * 0.046, 2)


def test_old_versions_tip_with_a_float_object_count():
    [t] = tips({"zz-made-up": reading(0.0, size=300.0, first=200.0, objects=1000.4)})
    assert "near 1,000." in t["why"]


def test_old_versions_large_growth_reads_in_tb():
    [t] = tips({"zz-made-up": reading(0.0, size=3072.0, first=1024.0)})
    assert t["title"].startswith("Grew 2.00 TB (200%)")


@pytest.mark.parametrize("change", [
    {"first": 0.0}, {"size": 0.0}, {"first_objects": 0}, {"objects": None},
    {"first": "200"}, {"size": math.nan}, {"objects": "1000"}, {"first_objects": -1},
])
def test_old_versions_needs_good_numbers(change):
    kw = dict(standard=0.0, size=300.0, first=200.0)
    kw.update(change)
    assert tips({"zz-made-up": reading(**kw)}) == []


@pytest.mark.parametrize("first_day,last_day", [(None, TODAY), ("not-a-day", TODAY), (TODAY, 5)])
def test_old_versions_with_bad_days_counts_no_span(first_day, last_day):
    r = reading(0.0, size=300.0, first=200.0)
    r.update(first_day=first_day, last_day=last_day)
    assert tips({"zz-made-up": r}) == []


def test_old_versions_shrinking_or_short_window_or_growing_objects():
    assert tips({"zz-made-up": reading(0.0, size=150.0, first=200.0)}) == []
    assert tips({"zz-made-up": reading(0.0, size=300.0, first=200.0, days=13)}) == []
    assert tips({"zz-made-up": reading(0.0, size=300.0, first=200.0, objects=1200)}) == []


def test_request_metrics_tip_and_its_price_setting():
    [t] = tips({}, [entry()], metrics=["zz-made-up"])
    assert t["kind"] == "request-metrics" and t["saving"] == 4.8
    free = from_dict({"request_metrics_cents_per_month": 0, "tip_min_saving_cents": 0})
    assert tips({}, [entry()], settings=free, metrics=["zz-made-up"]) == []


def test_metrics_names_that_are_not_text_are_skipped():
    assert [t["bucket"] for t in tips({}, [entry()], metrics=["zz-made-up", None, 3, ""])] == ["zz-made-up"]


@pytest.mark.parametrize("stats", [None, {}, {"per_bucket": None}, {"per_bucket": []}, {"per_bucket": {"zz-made-up": "x"}},
                                   "junk", []])
def test_missing_or_damaged_stats_give_no_tips(stats):
    assert T.tips(stats, {"buckets": [entry()]}, S) == []


@pytest.mark.parametrize("check", [None, {}, {"buckets": None}, {"buckets": "x"}, "junk",
                                   {"buckets": ["x", None, {"bucket": None}, {"bucket": 5}, {}]}])
def test_missing_or_damaged_check_keeps_every_bucket_but_no_cold_tip(check):
    found = T.tips({"per_bucket": {"zz-made-up": reading(0.0, size=300.0, first=200.0)}}, check, S)
    assert [t["kind"] for t in found] == ["old-versions"]


def test_order_biggest_first_then_bucket_then_kind():
    per = {"zz-a": reading(200.0), "zz-b": reading(400.0)}
    found = tips(per, metrics=["zz-a"])
    assert [(t["bucket"], t["kind"]) for t in found] == [("zz-a", "request-metrics"), ("zz-b", "cold"), ("zz-a", "cold")]


def test_total_and_text_rounding_and_words():
    found = [{"bucket": "zz-a", "kind": "cold", "saving": 0.105, "title": "t", "why": "w", "how": "h"},
             {"bucket": "zz-b", "kind": "cold", "saving": 0.2, "title": "t", "why": "w", "how": "h"}]
    assert T.total(found) == 0.3 and T.total([]) == 0.0
    assert T.text(found, "2026-12-16T02:00:00Z").startswith("2 savings tips, up to $0.30 a month")
    assert T.text(found[:1], None).startswith("1 savings tip, up to $0.10 a month (storage list prices):")
    assert T.text([], None) == "No savings tips: no storage numbers kept yet."
    assert T.text([], "2026-12-16") == "No savings tips (storage numbers from 2026-12-16)."


# ------------------------------------------------------------------ the Overview's words

@pytest.mark.parametrize("x,shown", [
    (0, "$0"), (0.004, "$0.00"), (0.005, "$0.01"), (4.8, "$4.80"), (19.99, "$19.99"), (19.994, "$19.99"),
    (19.996, "$20"), (20, "$20"), (20.5, "$20"), (21.5, "$22"), (1240, "$1,240"), (-0.001, "$0.00"),
    (-3.5, "−$3.50"), (-35, "−$35"),
])
def test_money(x, shown):
    assert OV.money(x) == shown


@pytest.mark.parametrize("pct,digits,shown", [
    (4.21, 1, "+4.2%"), (10.0, 1, "+10%"), (-3.25, 1, "−3.2%"), (0.0, 1, "+0%"), (-0.04, 1, "+0%"),
    (0.04, 1, "+0%"), (100.0, 1, "+100%"), (-0.4, 0, "+0%"), (-12.6, 0, "−13%"), (7.5, 0, "+8%"),
])
def test_signed(pct, digits, shown):
    assert OV.signed(pct, digits) == shown


@pytest.mark.parametrize("gb,shown", [
    (0, "0 B"), (0.004, "under 0.01 GB"), (0.01, "0.01 GB"), (0.5, "0.5 GB"), (9.999, "10 GB"), (10.04, "10 GB"),
    (99.96, "100 GB"), (1023.4, "1,023 GB"), (1023.6, "1.00 TB"), (1024, "1.00 TB"), (5 * 1024 ** 2, "5,120.00 TB"),
])
def test_size_rounding(gb, shown):
    assert OV.size_text(gb) == shown


@pytest.mark.parametrize("n,shown", [(0, ("0", "")), (999_949, ("999,949", "")), (999_950, ("1", "M")),
                                     (1_250_000, ("1.2", "M")), (0.6, ("1", ""))])
def test_count_rounding(n, shown):
    assert OV.count(n) == shown


@pytest.mark.parametrize("part,whole,shown", [
    (0, 0, "0%"), (0, 10, "0%"), (0.001, 10, "under 1%"), (9.999, 10, "over 99%"), (10, 10, "100%"),
    (4.3, 10, "43%"), (0.06, 10, "1%"),
])
def test_share(part, whole, shown):
    assert OV._pct(part, whole) == shown


def test_parse_and_ago():
    assert OV.parse(None) is None and OV.parse("") is None and OV.parse("not a time") is None
    assert OV.parse("2026-12-16T02:00:00Z") == datetime(2026, 12, 16, 2, tzinfo=timezone.utc)
    assert OV.ago(NOW - timedelta(minutes=5), NOW) == "under an hour"
    assert OV.ago(NOW - timedelta(hours=1), NOW) == "1 hour"
    assert OV.ago(NOW - timedelta(hours=50), NOW) == "2 days"
    assert OV.ago(NOW - timedelta(days=1, hours=23), NOW) == "47 hours"


# ------------------------------------------------------------------ the Overview's board: zero sizes, cost, rounding

def _hist(tmp_path, days):
    """days: {bucket: {offset back from TODAY: [gb, objects, dollars]}}"""
    return H.History(tmp_path).merge({n: {H._shift(TODAY, -k): v for k, v in d.items()} for n, d in days.items()},
                                     {n: "us-east-1" for n in days}, TODAY)


def _inputs(tmp_path, hist, names=("zz-a",), **kw):
    base = dict(result={"buckets": [{"bucket": n, "status": "ok", "differences": []} for n in names]},
                check_at=NOW - timedelta(hours=12), history=hist, stats=None, stats_at=NOW - timedelta(hours=2),
                stats_problem=None, tips=[], metrics_on=[], activity=[], drift_since={}, hidden=None,
                timeline=None, needs=0, now=NOW)
    base.update(kw)
    return OV.Inputs(**base)


def _panel(doc, key):
    return next(p for r in doc["board"] for p in r["panels"] if p.get("key") == key)


def test_a_bucket_that_was_empty_a_week_ago_reads_up_from_empty(tmp_path):
    h = _hist(tmp_path, {"zz-a": {7: [0.0, 0, 0.0], 0: [50.0, 10, 1.15]}})
    week = next(r for r in _panel(OV.build(_inputs(tmp_path, h)), "size")["ranges"] if r["key"] == "7d")
    assert week["line"] == "Up from empty in 7 days"


def test_a_bucket_empty_all_week_reads_no_change(tmp_path):
    h = _hist(tmp_path, {"zz-a": {7: [0.0, 0, 0.0], 0: [0.0, 0, 0.0]}})
    doc = OV.build(_inputs(tmp_path, h))
    week = next(r for r in _panel(doc, "size")["ranges"] if r["key"] == "7d")
    assert week["line"] == "+0% in 7 days"
    assert _panel(doc, "size")["value"] == "0"

def test_a_tiny_drop_reads_plus_zero_not_minus_zero(tmp_path):
    h = _hist(tmp_path, {"zz-a": {7: [1000.0, 5, 23.0], 0: [999.9, 5, 22.99]}})
    week = next(r for r in _panel(OV.build(_inputs(tmp_path, h)), "size")["ranges"] if r["key"] == "7d")
    assert week["line"] == "+0% in 7 days"


def test_growth_ranking_rounds_without_minus_zero(tmp_path):
    h = _hist(tmp_path, {"zz-a": {30: [1000.0, 5, 23.0], 0: [998.0, 5, 22.95]},
                         "zz-b": {30: [100.0, 5, 2.3], 0: [150.0, 5, 3.45]}})
    doc = OV.build(_inputs(tmp_path, h, names=("zz-a", "zz-b")))
    grow = next(s for s in _panel(doc, "top")["switch"] if s["key"] == "grow")
    assert [(r["label"], r["display"]) for r in grow["rows"]] == [("zz-b", "+50%"), ("zz-a", "+0%")]


def test_a_bucket_younger_than_thirty_days_has_no_growth(tmp_path):
    h = _hist(tmp_path, {"zz-a": {3: [1.0, 1, 0.02], 0: [2.0, 1, 0.05]}})
    grow = next(s for s in _panel(OV.build(_inputs(tmp_path, h)), "top")["switch"] if s["key"] == "grow")
    assert grow["rows"] == []


def test_a_bucket_empty_thirty_days_ago_has_no_growth_percent(tmp_path):
    h = _hist(tmp_path, {"zz-a": {31: [5.0, 1, 0.1], 30: [0.0, 0, 0.0], 0: [2.0, 1, 0.05]}})
    grow = next(s for s in _panel(OV.build(_inputs(tmp_path, h)), "top")["switch"] if s["key"] == "grow")
    assert grow["rows"] == []


def test_saving_card_adds_tips_and_rounds(tmp_path):
    h = _hist(tmp_path, {"zz-a": {0: [100.0, 1, 2.3]}})
    tips_ = [{"saving": 0.105}, {"saving": 0.2}, {}]
    card = _panel(OV.build(_inputs(tmp_path, h, tips=tips_)), "saving")
    assert card["value"] == "$0.30" and card["line"] == "3 tips"


def test_storage_split_tiny_and_nearly_all(tmp_path):
    h = _hist(tmp_path, {"zz-a": {0: [1000.0, 1, 23.0]}})
    st = {"per_bucket": {"zz-a": {"types": {"StandardStorage": 999.0, "GlacierStorage": 0.001,
                                            "IntelligentTieringFAStorage": 0.0}}}}
    split = _panel(OV.build(_inputs(tmp_path, h, stats=st)), "classes")
    shown = {s["label"]: s["display"] for s in split["segments"]}
    assert shown == {"Standard": "over 99%", "Glacier": "under 1%"}
    assert split["line"].startswith("over 99% is in Standard")


def test_storage_split_with_zero_bytes_says_nothing_is_stored(tmp_path):
    h = _hist(tmp_path, {"zz-a": {0: [0.0, 0, 0.0]}})
    st = {"per_bucket": {"zz-a": {"types": {"StandardStorage": 0.0}}}}
    split = _panel(OV.build(_inputs(tmp_path, h, stats=st)), "classes")
    assert split["segments"] == [] and split["line"] == "Nothing stored yet" and "missing" not in split


@pytest.mark.parametrize("v,figure", [
    ({"gb": 2.5, "dollars": 0.0575}, "2.5 GB · $0.06"),
    ({"gb": 0.0, "dollars": 0.0}, "No data"),
    ({"gb": 0.001, "dollars": 0.00002}, "under 0.01 GB · $0.00"),
    ({"gb": 3.0}, "3 GB"),
    ({"gb": "3", "dollars": 1.0}, "No data"),
    ({}, "No data"),
])
def test_hidden_cost_figures(tmp_path, v, figure):
    h = _hist(tmp_path, {"zz-a": {0: [100.0, 1, 2.3]}})
    hidden = {"old_versions": v, "unfinished_uploads": {"gb": 0.0, "dollars": 0.0}, "day": TODAY}
    rows = _panel(OV.build(_inputs(tmp_path, h, hidden=hidden)), "hidden")["rows"]
    assert rows[0]["figure"] == figure


def test_metrics_offer_turned_off_says_where(tmp_path):
    h = _hist(tmp_path, {"zz-a": {0: [100.0, 1, 2.3]}})
    trend = _panel(OV.build(_inputs(tmp_path, h, metrics_offer=False, metrics_price=4.8)), "requests")
    assert "button" not in trend["paid"] and trend["paid"]["line"].endswith("turned off in Settings > S3.")
    assert trend["paid"]["price"] == "$4.80"
