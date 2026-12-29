"""13 months of daily history and the History card's monthly end values.

Made-up readings in temp folders and the made-up sample; no AWS calls."""

from __future__ import annotations

import io
import json
from datetime import date, datetime, timedelta, timezone

import pytest

from tidewater_s3 import history as H
from tidewater_s3 import months as M
from tidewater_s3.cli import main
from tidewater_s3.sample import Sample
from tidewater_s3.settings import from_dict
from tidewater_s3.state import State

TODAY = "2026-12-18"
NOW = datetime(2026, 12, 18, 9, 0, tzinfo=timezone.utc)


def span(first: str, last: str, gb=lambda i: 100.0, objects=lambda i: 1000, dollars=None):
    """{day: [GB, objects, dollars a month]} for every day from first to last (i counts from 0)."""
    out, d, i = {}, date.fromisoformat(first), 0
    while d.isoformat() <= last:
        g = gb(i)
        out[d.isoformat()] = [g, objects(i), round(g * 0.023, 4) if dollars is None else dollars(i)]
        d += timedelta(days=1)
        i += 1
    return out


def doc_of(**buckets):
    return {"buckets": {n: {"days": days, "months": {}} for n, days in buckets.items()}}


def months(c):
    return {r["month"]: r["value"] for r in c["months"]}


# ------------------------------------------------------------------ keeping 13 months

@pytest.mark.parametrize("last, first", [("2026-12-18", "2025-11-01"), ("2026-01-01", "2024-12-01"),
                                         ("2026-02-28", "2025-01-01"), ("2027-01-31", "2025-12-01"), ("", "")])
def test_days_are_kept_from_the_first_of_the_month_13_months_back(last, first):
    assert H.keep_from(last) == first


def test_the_backfill_reaches_that_far_on_any_day_and_stays_inside_cloudwatchs_455():
    for n in range(366):
        last = date(2027, 1, 1) + timedelta(days=n)
        first_asked = last - timedelta(days=H.BACKFILL_DAYS - 1)
        assert first_asked.isoformat() <= H.keep_from(last.isoformat())
    assert H.BACKFILL_DAYS + 1 <= 455


@pytest.mark.parametrize("month, n", [("2026-02", 28), ("2028-02", 29), ("2026-12", 31), ("2026-11", 30)])
def test_month_days(month, n):
    assert H.month_days(month) == n


def test_old_days_fold_into_months_before_they_go(tmp_path):
    h = H.History(tmp_path)
    h.merge({"demo-a": span("2025-06-01", TODAY, gb=lambda i: 10.0 + i)}, today=TODAY)
    entry = h.read()["buckets"]["demo-a"]
    assert min(entry["days"]) == "2025-11-01" and max(entry["days"]) == TODAY
    assert list(entry["months"]) == ["2025-06", "2025-07", "2025-08", "2025-09", "2025-10"]
    june = entry["months"]["2025-06"]
    assert june[0] == 39.0 and june[1] == 1000 and june[3] == "2025-06-30" and june[4] == 30
    assert june[2] == pytest.approx(sum((10 + i) * 0.023 for i in range(30)) / 30, abs=1e-3)


def test_a_folded_month_is_not_replaced_by_one_with_fewer_days(tmp_path):
    h = H.History(tmp_path)
    h.merge({"demo-a": span("2025-06-01", "2025-06-30", gb=lambda i: 50.0)}, today=TODAY)
    h.merge({"demo-a": {"2025-06-10": [1.0, 1, 0.1]}}, today=TODAY)          # a short, later backfill
    assert h.read()["buckets"]["demo-a"]["months"]["2025-06"][0] == 50.0
    h.merge({"demo-a": span("2025-06-01", "2025-06-30", gb=lambda i: 60.0)}, today=TODAY)
    assert h.read()["buckets"]["demo-a"]["months"]["2025-06"][0] == 60.0


def test_a_new_bucket_and_a_file_from_before_months_are_read(tmp_path):
    (tmp_path / H.HISTORY_FILE).write_text(json.dumps({"buckets": {"old": {"days": {TODAY: [1.0, 2, 0.1]}}}}))
    h = H.History(tmp_path)
    assert h.read()["buckets"]["old"]["months"] == {}
    doc = h.merge({"new": {TODAY: [2.0, 3, 0.2]}}, today=TODAY)
    assert doc["buckets"]["new"] == {"days": {TODAY: [2.0, 3, 0.2]}, "months": {}}


@pytest.mark.parametrize("bad", [
    {"2025-13": [1.0, 1, 0.1, "2025-13-30", 3]}, {"2025-06": [1.0, 1, 0.1, "2025-07-01", 3]},
    {"2025-06": [1.0, 1, 0.1, "2025-06-30"]}, {"2025-06": [1.0, "1", 0.1, "2025-06-30", 3]},
    {"2025-06": [True, 1, 0.1, "2025-06-30", 3]}, {"2025-06": [1.0, 1, 0.1, "2025-06-30", 0]},
    {"2025-06": [1.0, 1, 0.1, "2025-06-30", 2.5]}, {"June": [1.0, 1, 0.1, "2025-06-30", 3]},
    {"2025-06": "1,1"}, {"2025-6": [1.0, 1, 0.1, "2025-6-30", 3]}])
def test_damaged_month_rows_are_left_out_and_the_good_ones_kept(tmp_path, bad):
    good = {"2025-05": [1.0, 1, 0.1, "2025-05-31", 31]}
    (tmp_path / H.HISTORY_FILE).write_text(json.dumps({"buckets": {"a": {"days": {}, "months": {**good, **bad}}}}))
    assert H.History(tmp_path).read()["buckets"]["a"]["months"] == good


def test_months_that_are_not_a_table_read_as_none(tmp_path):
    (tmp_path / H.HISTORY_FILE).write_text(json.dumps({"buckets": {"a": {"days": {}, "months": [1, 2]}}}))
    assert H.History(tmp_path).read()["buckets"]["a"]["months"] == {}


def test_damaged_numbers_in_a_day_fold_as_nothing():
    row = H.fold({"2025-06-01": ["x", True, None]})["2025-06"]
    assert row == [None, None, 0.0, "2025-06-01", 1]


# ------------------------------------------------------------------ reaching back once

def test_a_new_install_reaches_back(tmp_path):
    assert H.History(tmp_path).needs_backfill()


def test_a_backfill_that_found_a_short_past_is_not_asked_again(tmp_path):
    h = H.History(tmp_path)
    h.merge({"demo-a": span("2026-11-20", TODAY)}, today=TODAY, backfill_days=H.BACKFILL_DAYS)
    assert not h.needs_backfill() and h.read()["backfill_days"] == H.BACKFILL_DAYS
    h.merge({"demo-a": {TODAY: [1.0, 1, 0.1]}}, today=TODAY)       # a daily reading keeps the mark
    assert not h.needs_backfill()


def test_an_install_from_before_reaches_back_once_more(tmp_path):
    h = H.History(tmp_path)
    h.merge({"demo-a": span("2026-08-20", TODAY)}, today=TODAY)    # 120 days kept, no mark
    assert h.needs_backfill()
    h.merge({}, today=TODAY, backfill_days=95)                      # an older, shorter mark
    assert h.needs_backfill()
    h.merge({}, today=TODAY, backfill_days=H.BACKFILL_DAYS)
    assert not h.needs_backfill()
    h.merge({}, today=TODAY, backfill_days=95)                      # never lowered
    assert h.read()["backfill_days"] == H.BACKFILL_DAYS


@pytest.mark.parametrize("mark", ["430", True, None, 3.5])
def test_a_damaged_mark_reads_as_none(tmp_path, mark):
    (tmp_path / H.HISTORY_FILE).write_text(json.dumps({"buckets": {}, "backfill_days": mark}))
    h = H.History(tmp_path)
    assert h.needs_backfill()
    h.merge({}, today=TODAY, backfill_days=H.BACKFILL_DAYS)
    assert h.read()["backfill_days"] == H.BACKFILL_DAYS


def test_kept_days_reaching_far_enough_need_no_backfill(tmp_path):
    h = H.History(tmp_path)
    h.merge({"demo-a": span("2025-11-01", TODAY)}, today=TODAY)
    assert not h.needs_backfill()


# ------------------------------------------------------------------ monthly end values

def test_end_values_are_the_months_last_day_and_the_same_month_a_year_before():
    doc = doc_of(**{"demo-a": span("2025-11-01", TODAY, gb=lambda i: 100.0 + i, objects=lambda i: 1000 + 10 * i)})
    found = M.rows(doc, "data")
    assert [r["month"] for r in found][0] == "2025-11" and found[-1]["month"] == "2026-12"
    nov = next(r for r in found if r["month"] == "2026-11")
    assert nov["value"] == 100.0 + 394 and nov["end"] == "2026-11-30" and not nov["partial"]
    assert nov["last_year"] == 100.0 + 29 and nov["label"] == "Nov 2026" and nov["short"] == "Nov"
    assert found[-1]["partial"] and found[-1]["end"] == TODAY and found[-1]["value"] == 100.0 + 412
    assert next(r for r in M.rows(doc, "objects") if r["month"] == "2026-11")["value"] == 1000 + 3940


def test_a_bucket_read_a_day_late_counts_and_one_gone_mid_month_drops_out():
    doc = doc_of(**{"demo-a": span("2026-10-01", "2026-11-30", gb=lambda i: 10.0),
                    "demo-late": span("2026-10-01", "2026-11-29", gb=lambda i: 5.0),
                    "demo-gone": span("2026-10-01", "2026-11-10", gb=lambda i: 100.0)})
    nov = next(r for r in M.rows(doc) if r["month"] == "2026-11")
    assert nov["value"] == 15.0 and nov["buckets"] == 2
    oct_ = next(r for r in M.rows(doc) if r["month"] == "2026-10")
    assert oct_["value"] == 115.0 and oct_["buckets"] == 3


def test_a_month_nothing_was_read_in_is_none_never_a_zero():
    doc = doc_of(**{"demo-a": {**span("2026-08-01", "2026-08-31"), **span("2026-10-01", "2026-10-31")}})
    found = {r["month"]: r for r in M.rows(doc)}
    assert found["2026-09"]["value"] is None and found["2026-09"]["end"] is None and found["2026-09"]["buckets"] == 0
    assert not found["2026-09"]["partial"]
    assert M.rows(doc_of(**{"demo-a": span("2026-10-01", "2026-10-31", objects=lambda i: None)}), "objects")[0]["value"] is None


def test_an_empty_bucket_is_a_real_zero():
    doc = doc_of(**{"demo-a": span("2026-10-01", "2026-10-31", gb=lambda i: 0.0, objects=lambda i: 0)})
    assert M.rows(doc)[0]["value"] == 0.0 and M.rows(doc, "objects")[0]["value"] == 0


def test_cost_is_what_the_month_cost_summed_over_buckets():
    doc = doc_of(**{"demo-a": span("2026-10-01", "2026-11-30", dollars=lambda i: 31.0),
                    "demo-b": span("2026-11-16", "2026-11-30", dollars=lambda i: 30.0)})
    found = {r["month"]: r for r in M.rows(doc, "cost")}
    assert found["2026-10"]["value"] == 31.0 and not found["2026-10"]["partial"]
    assert found["2026-11"]["value"] == 31.0 + 15.0 and found["2026-11"]["buckets"] == 2


def test_cost_of_a_first_month_begun_part_way_and_the_current_month_are_partial():
    doc = doc_of(**{"demo-a": span("2026-10-11", TODAY, dollars=lambda i: 31.0)})
    found = {r["month"]: r for r in M.rows(doc, "cost")}
    assert found["2026-10"]["partial"] and found["2026-10"]["value"] == 21.0
    assert not found["2026-11"]["partial"] and found["2026-12"]["partial"]
    assert not {r["month"]: r for r in M.rows(doc, "data")}["2026-10"]["partial"]   # its end is still Oct 31


def test_folded_months_and_kept_days_make_one_list():
    h = doc_of(**{"demo-a": span("2025-11-01", TODAY, gb=lambda i: 200.0)})
    h["buckets"]["demo-a"]["months"] = {"2025-03": [50.0, 10, 1.5, "2025-03-31", 31],
                                        "2025-04": [60.0, 12, 1.6, "2025-04-30", 30]}
    c = M.card(h, "data", "all")
    assert c["since"] == "2025-03" and c["line"].startswith("Since Mar 2025")
    assert months(c)["2025-03"] == 50.0 and months(c)["2025-05"] is None and months(c)["2025-11"] == 200.0
    assert next(r for r in M.rows(h, "cost") if r["month"] == "2025-04")["value"] == 1.6
    assert M._first_read(h, "2025-03") == "2025-03-01"


# ------------------------------------------------------------------ the card

def long_doc():
    return doc_of(**{"demo-a": span("2025-11-01", TODAY, gb=lambda i: 600.0 + 1.5 * i,
                                    objects=lambda i: 1_000_000 + 3000 * i),
                     "demo-b": span("2026-03-01", TODAY, gb=lambda i: 50.0, objects=lambda i: 2000)})


@pytest.mark.parametrize("span_, n", [("90d", 3), ("1y", 12), ("all", 14)])
def test_the_range_picks_how_many_months(span_, n):
    c = M.card(long_doc(), "data", span_)
    assert len(c["months"]) == n and c["months"][-1]["month"] == "2026-12" and c["range"] == span_
    assert c["ranges"] == ["90d", "1y", "all"] and c["metrics"] == ["data", "cost", "objects", "requests"]


def test_data_card_unit_text_and_stats():
    c = M.card(long_doc(), "data")
    assert c["unit"] == "TB" and c["kept"] and c["label"] == "Data"
    assert c["months"][-1]["text"] == "1.24 TB" and c["line"] == "Since Nov 2025 · end of each month · this month so far"
    stats = {s["label"].split(" ·")[0].split(" (")[0]: s["value"] for s in c["stats"]}
    assert list(stats) == ["grown in 12 months", "typical month", "biggest month", "reaches 2 TB at this pace"]
    assert stats["grown in 12 months"] == "+578 GB"         # Dec 18 against the end of Dec 2025: 352 days × 1.5 + 50
    assert stats["biggest month"] == "Mar"                   # demo-b came in
    assert c["stats"][1]["value"].startswith("+") and c["stats"][3]["value"].endswith("2028")


def test_a_small_account_is_in_gb_and_a_doubling_says_times():
    doc = doc_of(**{"demo-a": span("2025-11-01", TODAY, gb=lambda i: 10.0 + 0.1 * i)})
    c = M.card(doc, "data")
    assert c["unit"] == "GB" and c["stats"][0]["label"] == "grown in 12 months (3.2×)"
    assert len(c["stats"]) == 3          # 1 TB is over 10 years away at 3 GB a month: not said


def test_a_short_history_says_since_and_a_shrinking_one_says_so():
    doc = doc_of(**{"demo-a": span("2026-09-01", TODAY, gb=lambda i: 500.0 - i)})
    c = M.card(doc, "data")
    assert c["stats"][0]["label"].startswith("shrunk since Sep 2026") and c["stats"][0]["value"].startswith("−")
    assert not any("reaches" in s["label"] for s in c["stats"]) and not any("biggest" in s["label"] for s in c["stats"])


def test_flat_data_has_no_next_tb_and_one_month_has_no_changes():
    flat = M.card(doc_of(**{"demo-a": span("2026-06-01", TODAY)}), "data")
    assert [s["label"] for s in flat["stats"]] == ["grown since Jun 2026 (+0%)", "typical month"]
    one = M.card(doc_of(**{"demo-a": span("2026-12-01", TODAY)}), "data")
    assert one["stats"] == [] and len(one["months"]) == 1


def test_cost_card_stats():
    c = M.card(long_doc(), "cost")
    assert c["unit"] == "$" and c["line"] == "Since Nov 2025 · what each month cost, storage at list price · this month so far"
    labels = [s["label"] for s in c["stats"]]
    assert labels[0] == "spent in 12 months (this month so far)" and labels[1] == "typical month"
    assert labels[2].startswith("biggest jump · +$") and labels[3] == "Nov on Nov 2025"
    year = [r for r in M.rows(long_doc(), "cost")][-12:]
    assert c["stats"][0]["value"] == M.money(sum(r["value"] for r in year))
    assert c["stats"][2]["value"] == "Mar"


def test_cost_with_only_part_months_has_no_typical_month():
    c = M.card(doc_of(**{"demo-a": span("2026-12-05", TODAY)}), "cost")
    assert [s["label"] for s in c["stats"]] == ["spent since Dec 2026 (this month so far)"]


def test_objects_card_stats():
    c = M.card(long_doc(), "objects")
    assert c["unit"] == "objects" and c["months"][-1]["text"] == "2.2M"
    assert [s["label"].split(" ·")[0] for s in c["stats"]] == ["objects now", "typical month", "most new objects",
                                                                "typical object size"]
    assert c["stats"][1]["value"] == "+92K" and c["stats"][3]["value"].endswith(" KB")


def test_no_object_size_from_an_empty_account():
    c = M.card(doc_of(**{"demo-a": span("2026-10-01", TODAY, gb=lambda i: 0.0, objects=lambda i: 0)}), "objects")
    assert [s["label"] for s in c["stats"]] == ["objects now", "typical month"]


@pytest.mark.parametrize("n, words", [(9870, "9,870"), (340_000, "340K"), (6_200_000, "6.2M"), (-90_000, "-90K")])
def test_short_counts(n, words):
    assert M.short_count(n) == words


@pytest.mark.parametrize("gb, objects, words", [(1.0, 1, "1 GB"), (1.0, 2048, "512 KB"), (1.0, 512, "2 MB"),
                                                (1.0, 2 ** 31, "0 bytes"), (1.0, 3 * 1024 ** 2, "341 bytes")])
def test_object_sizes(gb, objects, words):
    assert M._object_size(gb, objects) == words


def test_requests_are_not_kept_by_month_yet():
    c = M.card(long_doc(), "requests")
    assert c["kept"] is False and c["months"] == [] and c["stats"] == [] and c["unit"] is None
    assert M.rows(long_doc(), "requests") == []


def test_nothing_measured_yet_has_no_months_and_no_zero():
    c = M.card({"buckets": {}}, "data")
    assert c["months"] == [] and c["stats"] == [] and c["since"] is None
    assert c["line"] == "Nothing measured yet: each month shows here from the first reading."
    assert M.stats("data", []) == [] and M.stats("data", [{"value": None, "month": "2026-12"}]) == []


@pytest.mark.parametrize("metric, span_", [("size", "1y"), ("data", "2y"), ("data", "")])
def test_a_metric_or_range_not_known_is_refused(metric, span_):
    with pytest.raises(ValueError):
        M.card({"buckets": {}}, metric, span_)


def test_the_text_lists_months_and_stats():
    out = M.text(M.card(long_doc(), "data", "90d")).splitlines()
    assert out[0] == "History · Data · 90d" and out[1].startswith("Since Nov 2025")
    assert out[3].startswith("  Oct 2026") and "(a year before:" in out[4] and out[5].split()[4:6] == ["so", "far"]
    gap = M.text(M.card(doc_of(**{"demo-a": {**span("2026-08-01", "2026-08-31"),
                                             **span("2026-10-01", "2026-10-31")}}), "data", "all"))
    assert "  Sep 2026      not read\n" in gap and "+0 B  grown since Aug 2026 (+0%)" in gap


# ------------------------------------------------------------------ the sample, the service and tw-s3 history

@pytest.fixture
def sample(tmp_path):
    s = Sample(from_dict({}), now=lambda: NOW, folder=tmp_path)
    yield s
    s.close()


def test_the_sample_keeps_13_months_and_the_card_draws_12_with_a_year_before(sample):
    h = H.History(sample.folder)
    doc = h.read()
    assert min(d for b in doc["buckets"].values() for d in b["days"]) <= "2025-11-30"
    assert not h.needs_backfill()
    from tidewater_s3.web import BucketsTool
    tool = BucketsTool(sample.settings, sample.aws, sample.state, clock=lambda: NOW.timestamp())
    c = tool.history_card()
    assert len(c["months"]) == 12 and all(r["value"] for r in c["months"]) and c["months"][-1]["last_year"]
    assert len(c["stats"]) == 4
    assert tool.history_card("cost", "90d")["unit"] == "$"


def test_the_refresh_reaches_back_once_and_marks_it(sample, monkeypatch):
    from tidewater_s3 import stats as ST
    from tidewater_s3.web import BucketsTool
    (sample.folder / H.HISTORY_FILE).unlink()
    tool = BucketsTool(sample.settings, sample.aws, sample.state, clock=lambda: NOW.timestamp())
    asked = []
    real = ST.collect
    monkeypatch.setattr("tidewater_s3.web.ST.collect", lambda *a, **k: asked.append(k.get("days")) or real(*a, **k))
    monkeypatch.setattr(tool, "_read_lens", lambda: None)
    buckets = [{"bucket": b["bucket"], "region": b["region"]} for b in sample.state.last_check()["result"]["buckets"]
               if b.get("region")]
    tool._refresh_stats(buckets, [])
    assert asked == [None, H.BACKFILL_DAYS] and H.History(sample.folder).read()["backfill_days"] == H.BACKFILL_DAYS
    tool._refresh_stats(buckets, [])
    assert asked == [None, H.BACKFILL_DAYS, None]


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    code = main(argv, out=out, err=err, inp=io.StringIO(""))
    return code, out.getvalue(), err.getvalue()


def settings_file(tmp_path):
    p = tmp_path / "settings.toml"
    p.write_text(f'state_dir = "{tmp_path / "state"}"\n')
    return str(p)


def test_tw_s3_history_reads_the_kept_history(tmp_path):
    H.History(tmp_path / "state").merge(long_doc()["buckets"] and
                                        {n: e["days"] for n, e in long_doc()["buckets"].items()}, today=TODAY)
    code, out, err = run(["history", "--json", "--metric", "cost", "--range", "all", "--settings", settings_file(tmp_path)])
    doc = json.loads(out)
    assert code == 0 and err == "" and doc["metric"] == "cost" and len(doc["months"]) == 14
    from test_json_output_coverage import SHAPES, problems
    assert problems(doc, SHAPES["history"]) == []
    code, out, _ = run(["history", "--settings", settings_file(tmp_path)])
    assert code == 0 and out.startswith("History · Data · 1y\nSince Nov 2025")


def test_tw_s3_history_with_nothing_kept_and_every_metric_follows_the_contract(tmp_path):
    from test_json_output_coverage import SHAPES, problems
    for metric in M.METRICS:
        code, out, _ = run(["history", "--json", "--metric", metric, "--settings", settings_file(tmp_path)])
        assert code == 0 and problems(json.loads(out), SHAPES["history"]) == []


def test_tw_s3_history_refuses_a_metric_it_does_not_know(tmp_path, capsys):
    with pytest.raises(SystemExit) as e:
        run(["history", "--metric", "size", "--settings", settings_file(tmp_path)])
    assert e.value.code == 2
