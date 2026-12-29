"""Offline checks of storage numbers from the daily reading through the S3 pages."""

import json

import pytest

from test_b3 import NAME, check_doc, entry, world  # noqa: F401
from test_sizes_coverage import GB, _watch, collect, day, iso, objects, size
from tidewater_s3 import history, months, prices


@pytest.mark.parametrize("bad", [-1, True, None, "4", float("nan"), float("inf"), 1e308])
def test_bad_class_cannot_make_a_partial_size_or_bill(bad):
    table = {(NAME, "BucketSizeBytes", "GlacierStorage"): {day(1): bad}}
    size(table, NAME, 10, days=[1, 2])
    st, _ = collect(table, [NAME])
    assert st["daily"][NAME] == {iso(2): [10, None, 0.23]}
    assert st["cost"][-2] is None
    json.dumps(st, allow_nan=False)


@pytest.mark.parametrize("bad", [-1, 2.5, True, None, "4", float("nan"), float("inf")])
def test_bad_or_late_count_does_not_reuse_yesterday_or_show_a_subtotal(bad, world):
    table = {}
    size(table, NAME, 100, days=[1, 2])
    objects(table, NAME, 42, days=[2])
    table[NAME, "NumberOfObjects", "AllStorageTypes"][day(1)] = bad
    world.state.save_check(check_doc(entry()))
    _watch(world, table)
    code, page = world.call("GET", "/v1/pages/overview")
    assert code == 200
    assert "Objects" not in [card["label"] for card in page["cards"]]
    assert world.state.stats()["stats"]["per_bucket"][NAME]["objects"] is None
    json.dumps(page, allow_nan=False)


@pytest.mark.parametrize("bad", [-1, True, None, "4", float("nan"), float("inf"), 1e308])
def test_unpriced_size_keeps_size_and_count_but_no_spend_or_forecast(bad, world, monkeypatch):
    monkeypatch.setitem(prices.PRICES["us-east-1"], "StandardStorage", bad)
    table = {}
    size(table, NAME, 100, days=[1])
    objects(table, NAME, 2, days=[1])
    world.state.save_check(check_doc(entry()))
    _watch(world, table)
    code, page = world.call("GET", "/v1/pages/overview")
    assert code == 200
    cards = {card["label"]: card["value"] for card in page["cards"]}
    assert cards["Total size"] == 100 and cards["Objects"] == 2
    assert "Est. monthly cost" not in cards
    assert "not known yet" in json.dumps(page["board"], allow_nan=False)


def test_missing_price_in_one_bucket_withholds_day_and_month_totals(tmp_path, monkeypatch):
    monkeypatch.delitem(prices.PRICES["us-east-1"], "StandardStorage")
    table = {}
    size(table, NAME, 10, days=[1])
    size(table, "example-other", 30, days=[1], stype="GlacierStorage")
    objects(table, NAME, 5, days=[1])
    st, _ = collect(table, [NAME, "example-other"])
    assert st["objects"][-2] is st["cost"][-2] is None
    doc = history.History(tmp_path).merge(st["daily"])
    assert history.totals(doc, [iso(1)]) == [40]
    for field, metric in [(1, "objects"), (2, "cost")]:
        assert history.totals(doc, [iso(1)], field=field) == [None]
        assert months.rows(doc, metric)[-1]["value"] is None


def test_count_alone_does_not_claim_zero_storage():
    table = {}
    objects(table, NAME, 7, days=[1])
    st, _ = collect(table, [NAME])
    assert st["per_bucket"][NAME]["size_gb"] is None
    assert st["objects"][-2] == 7 and st["cost"][-2] is None


@pytest.mark.parametrize("gb", [0, 1 / GB, 2**40])
def test_extremes_reach_home_without_losing_a_byte_or_count(gb, world):
    table = {}
    size(table, NAME, gb, days=[1])
    objects(table, NAME, 2**45, days=[1])
    world.state.save_check(check_doc(entry()))
    _watch(world, table)
    code, page = world.call("GET", "/v1/pages/overview")
    assert code == 200
    cards = {card["label"]: card for card in page["cards"]}
    assert cards["Total size"]["value"] == (gb / 1024 if gb >= 1024 else gb)
    assert cards["Objects"]["value"] == 2**45
    assert cards["Est. monthly cost"]["value"] == round(gb * 0.023, 2)
    json.dumps(page, allow_nan=False)


def test_bucket_page_distinguishes_a_count_without_a_size_from_zero(world):
    world.state.save_check(check_doc(entry()))
    world.aws.account = None
    table = {}
    objects(table, NAME, 0, days=[1])
    st, _ = collect(table, [NAME])
    world.state.save_stats(st)
    code, page = world.call("GET", f"/v1/pages/buckets/{NAME}")
    assert code == 200
    facts = {f["label"]: f["value"] for f in page["facts"]}
    assert facts["Size"] == "not known yet" and facts["Objects"] == "0 objects"


def test_missing_destination_price_cannot_inflate_savings(monkeypatch):
    from tidewater_s3 import transitions

    monkeypatch.delitem(prices.PRICES["us-east-1"], "StandardIAStorage")
    rule = {"Filter": {"Prefix": ""}, "Transitions": [{"StorageClass": "STANDARD_IA", "Days": 30}]}
    reading = {"standard_gb": 100}
    assert transitions.ceiling(rule, reading) is None
    assert "not known yet" in transitions.saving_sentence(rule, reading)
    assert "not known yet" in transitions.savings(rule, reading)


@pytest.mark.parametrize("override", [None, -1, "unknown", "nan", True, float("inf")])
def test_invalid_override_is_unknown_but_zero_bytes_still_cost_zero(override):
    table = {}
    size(table, NAME, lambda n: n - 1, days=[1, 2])
    st, _ = collect(table, [NAME], prices={"StandardStorage": override})
    assert st["cost"][-3:-1] == [None, 0]
    assert st["daily"][NAME][iso(1)] == [0, None, 0]


def test_conflicting_and_future_points_cannot_replace_good_day():
    from test_sizes_coverage import NOW_DT
    from tidewater_s3 import stats

    class Client:
        def get_metric_data(self, **kwargs):
            return {"MetricDataResults": [{"Id": "s0_0", "Timestamps": [day(-1), day(1), day(1), day(2)],
                                           "Values": [GB, 2 * GB, 3 * GB, 4 * GB]}]}

    st = stats.collect(lambda region: Client(), [entry()], NOW_DT)
    assert st["daily"][NAME] == {iso(2): [4, None, 0.092]}


def test_hidden_cost_keeps_valid_bytes_when_price_missing(monkeypatch):
    from test_lens import HEADER, row
    from tidewater_s3 import lens

    monkeypatch.delitem(prices.PRICES["us-east-1"], "StandardStorage")
    prefix = row(NAME, "NonCurrentVersionStorageBytes", 1).rsplit(",", 1)[0]
    text = HEADER + "".join(f"{prefix},{v}\n" for v in ["1", "nan", "inf"])
    report = lens.totals(lens.parse(text))
    assert report["old_versions"] == {"gb": 1 / GB, "dollars": None}
