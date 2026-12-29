"""The S3 Overview dashboard (build brief 2026-12-16): wording, shared counts, every state. Made-up buckets only."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from tidewater_s3 import history as H
from tidewater_s3 import overview as OV
from tidewater_s3 import prices as PRICES

NOW = datetime(2026, 12, 16, 15, 0, tzinfo=timezone.utc)
TODAY = NOW.date().isoformat()


def bucket(name: str, status: str = "ok", differences: list | None = None) -> dict:
    return {"bucket": name, "status": status, "differences": differences or []}


def hist(tmp_path, days: int = 40, names=("demo-logs", "demo-raw")) -> dict:
    daily = {}
    for k, n in enumerate(names):
        daily[n] = {H._shift(TODAY, -j): [100.0 * (k + 1) + (days - j), 1000 * (k + 1), 2.3 * (k + 1)] for j in range(days)}
    return H.History(tmp_path).merge(daily, {n: "us-east-1" for n in names}, TODAY)


def inputs(tmp_path, **kw) -> OV.Inputs:
    base = dict(result={"buckets": [bucket("demo-logs"), bucket("demo-raw")]}, check_at=NOW - timedelta(hours=12),
                history=hist(tmp_path), stats={"per_bucket": {"demo-logs": {"types": {"StandardStorage": 60.0, "IntelligentTieringIAStorage": 40.0}}}},
                stats_at=NOW - timedelta(hours=8), stats_problem=None, tips=[], metrics_on=[], activity=[],
                drift_since={}, hidden=None, timeline=None, needs=0, now=NOW)
    base.update(kw)
    return OV.Inputs(**base)


def panel(doc: dict, key: str) -> dict:
    return next(p for r in doc["board"] for p in r["panels"] if p.get("key") == key)


# ---- wording

def test_words():
    assert OV.plural(1, "bucket") == "1 bucket" and OV.plural(3, "bucket") == "3 buckets"
    assert OV.plural(2, "person", "people") == "2 people"
    assert OV.money(35.4) == "$35" and OV.money(4.8) == "$4.80" and OV.money(1240) == "$1,240"
    assert OV.size(1853.44) == ("1.81", "TB") and OV.size(540) == ("540", "GB") and OV.size(9.4) == ("9.4", "GB")
    assert OV.count(2_400_000) == ("2.4", "M") and OV.count(38000) == ("38,000", "")
    assert OV.when(datetime(2026, 12, 16, 2, 30, tzinfo=timezone.utc), NOW) == "last night 02:30 UTC"
    assert OV.when(datetime(2026, 12, 16, 6, 10, tzinfo=timezone.utc), NOW) == "this morning 06:10 UTC"
    assert OV.when(datetime(2026, 12, 15, 22, 0, tzinfo=timezone.utc), NOW) == "last night 22:00 UTC"
    assert OV.when(datetime(2026, 12, 14, 2, 30, tzinfo=timezone.utc), NOW) == "Dec 14, 02:30 UTC"


def test_price_table_has_its_date_and_one_place():
    assert PRICES.AS_OF == "2026-12-14"
    assert PRICES.price("us-east-1", "StandardStorage") == pytest.approx(0.023)
    assert PRICES.price("eu-west-1", "StandardIAStorage") == pytest.approx(0.0125)


# ---- history

def test_history_keeps_days_and_survives_a_deleted_bucket(tmp_path):
    h = H.History(tmp_path)
    h.merge({"gone": {H._shift(TODAY, -1): [5.0, 10, 0.1]}}, today=TODAY)
    h.merge({"demo-logs": {TODAY: [1.0, 1, 0.02]}}, today=TODAY)
    doc = h.read()
    assert "gone" in doc["buckets"] and doc["buckets"]["demo-logs"]["days"][TODAY] == [1.0, 1, 0.02]
    old = H._shift(H.keep_from(TODAY), -5)
    h.merge({"demo-logs": {old: [1.0, 1, 0.0]}}, today=TODAY)
    assert all(d >= H.keep_from(TODAY) for d in h.read()["buckets"]["demo-logs"]["days"])
    assert old[:7] in h.read()["buckets"]["demo-logs"]["months"]      # folded into its month, not lost
    assert h.span() == 2


# ---- the board and its states

def test_full_board_and_counts_match(tmp_path):
    out = OV.build(inputs(tmp_path))
    kinds = [p["kind"] for r in out["board"] for p in r["panels"]]
    assert kinds == ["hero", "stat", "stat", "split", "figures", "ranked", "trend"]
    hero = panel(out, "size")
    assert hero["line"] == "2 buckets" and [r["key"] for r in hero["ranges"]] == ["7d", "30d", "90d"]
    assert len(hero["ranges"][0]["series"]) == 8
    c = out["counts"]
    assert c.buckets == 2 and c.total_gb == pytest.approx(140 + 240)
    assert panel(out, "drifted")["line"] == "None at the last check" and "tone" not in panel(out, "drifted")


def test_a_bucket_under_a_day_old_is_left_out_of_trends(tmp_path):
    out = OV.build(inputs(tmp_path, result={"buckets": [bucket("demo-logs"), bucket("demo-raw"), bucket("demo-new")]}))
    assert "1 bucket not measured yet (new or empty)" in panel(out, "size")["line"]
    ranked = panel(out, "top")["switch"][0]["rows"]
    assert "demo-new" not in [r["label"] for r in ranked]


def test_growth_is_new_for_young_buckets(tmp_path):
    out = OV.build(inputs(tmp_path, history=hist(tmp_path, days=10)))
    grow = next(s for s in panel(out, "top")["switch"] if s["key"] == "grow")
    assert grow["rows"] == [] and "new" in grow["empty"]


def test_no_buckets(tmp_path):
    out = OV.build(inputs(tmp_path, result={"buckets": []}, new_action={"label": "New bucket", "kind": "form"}))
    assert len(out["board"]) == 1
    assert panel(out, "size")["empty"]["title"] == "No buckets yet"
    assert panel(out, "size")["empty"]["button"]["label"] == "New bucket"


def test_drifted_is_amber_with_how_long(tmp_path):
    res = {"buckets": [bucket("demo-logs", "differs"), bucket("demo-raw")]}
    out = OV.build(inputs(tmp_path, result=res, drift_since={"demo-logs": (NOW - timedelta(hours=30)).isoformat()},
                          repair_action=lambda b: {"kind": "plan", "label": "Repair " + b}))
    d = panel(out, "drifted")
    assert d["tone"] == "attention" and d["line"] == "demo-logs · 30 hours"


def test_metrics_off_everywhere_shows_only_the_price_callout(tmp_path):
    trend = panel(OV.build(inputs(tmp_path)), "requests")
    assert trend["items"] == [] and trend["pill"] == "on for 0 of 2"   # the count is said even at none
    assert trend["paid"]["line"].startswith("Per-minute request numbers are a paid AWS extra, about $4.80")
    assert trend["paid"]["button"]["action"]["form"] == "/v1/forms/s3_bucket_metrics"


def test_old_sizes_make_the_pill_amber(tmp_path):
    head = OV.build(inputs(tmp_path, stats_at=NOW - timedelta(hours=40)))["head"]
    assert head["fresh"]["tone"] == "attention" and head["fresh"]["text"].startswith("Sizes last read")
    fresh = OV.build(inputs(tmp_path))["head"]["fresh"]
    assert fresh["tone"] == "ok" and fresh["text"] == "Sizes as of this morning · newest check shown"


def test_a_source_that_cannot_be_read_says_so_never_zero(tmp_path):
    out = OV.build(inputs(tmp_path, history={"buckets": {}}, stats=None, stats_at=None,
                          stats_problem="Tool's role is behind: can't read CloudWatch storage numbers"))
    hero = panel(out, "size")
    assert hero["value"] is None and "role is behind" in hero["missing"]["line"]
    assert "missing" in panel(out, "saving") and "value" not in panel(out, "saving")


def test_hidden_cost_without_a_source_says_what_it_needs(tmp_path):
    rows = panel(OV.build(inputs(tmp_path)), "hidden")["rows"]
    assert rows[0]["missing"].startswith("Comes from S3's free daily report")
    rows = panel(OV.build(inputs(tmp_path, hidden={"old_versions": {"gb": 12.0, "dollars": 0.28},
                                                   "unfinished_uploads": {"gb": 1.5, "dollars": 0.03}})), "hidden")["rows"]
    assert rows[0]["figure"] == "12 GB · $0.28"


def test_storage_classes_use_kind_inks_only(tmp_path):
    split = panel(OV.build(inputs(tmp_path)), "classes")
    inks = {s["ink"] for s in split["segments"]}
    assert inks <= {"accent", "accent-2", "accent-3", "teal", "teal-2", "muted"}
    assert "Intelligent-Tiering" in split["line"]


def test_times_of_day_say_their_zone():
    """'today 14:20 ET': a time of day is never read as UTC (US zones by family name, summer or winter)."""
    import zoneinfo
    ny = zoneinfo.ZoneInfo("America/New_York")
    t = datetime(2026, 12, 16, 13, 38, tzinfo=timezone.utc)
    assert OV.when(t, t, ny) == "this morning 08:38 ET"
    summer = datetime(2026, 7, 16, 18, 20, tzinfo=timezone.utc)
    assert OV.when(summer, summer, ny) == "today 14:20 ET"
    assert OV.when(t, t, zoneinfo.ZoneInfo("Europe/Berlin")).endswith(" CET")


@pytest.mark.parametrize("hour, said", [(23, "today"), (1, "on Dec 16")])
def test_the_requests_card_goes_by_s3s_own_day(tmp_path, hour, said):
    """S3's days are UTC days. In New York it is still Dec 16 at 01:00 UTC on Dec 17, but S3's Dec 16 is over."""
    from zoneinfo import ZoneInfo
    now = datetime(2026, 12, 16 if hour == 23 else 17, hour, tzinfo=timezone.utc)
    stats = {"per_bucket": {}, "days": ["2026-12-16"], "requests": {"Requests": {"demo-logs": [1200.0]}}}
    card = panel(OV.build(inputs(tmp_path, now=now, tz=ZoneInfo("America/New_York"), stats=stats, metrics_on=["demo-logs"])), "requests")
    assert card["items"][0]["line"] == f"1,200 requests {said}"
