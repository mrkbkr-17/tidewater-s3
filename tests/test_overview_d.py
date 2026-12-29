"""The parts of the S3 Overview in overview_d.py: one colour per bucket, the month's forecast, the header pill, the Forgotten and
Exposure pop-ups, Health, the History card's views and the charts over time. Made-up buckets and days only; nothing reaches AWS."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from tidewater_s3 import history as H
from tidewater_s3 import months as MONTHS
from tidewater_s3 import overview as OV
from tidewater_s3 import overview_d as D
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings
from tidewater_s3.web import BucketsTool, S3Service, openapi_doc

NOW = datetime(2026, 12, 17, 15, 0, tzinfo=timezone.utc)
LAST = "2026-12-16"


def days_back(n: int, last: str = LAST) -> list[str]:
    return H.day_list(last, n)


def hist(spec: dict[str, tuple[float, float, float]], n: int = 120, last: str = LAST) -> dict:
    """{bucket: (GB on the first day, GB added a day, dollars a GB-month)} -> a history doc of n days."""
    doc: dict = {"buckets": {}}
    for name, (start, step, price) in spec.items():
        rows = {}
        for k, d in enumerate(days_back(n, last)):
            gb = round(start + step * k, 3)
            rows[d] = [gb, 1000 + 10 * k, round(gb * price, 4)]
        doc["buckets"][name] = {"days": rows, "months": {}, "region": "us-east-1"}
    return doc


def entry(name: str, status: str = "ok", **kw) -> dict:
    return {"bucket": name, "status": status, "region": "us-east-1", **kw}


def inputs(h: dict, names: list[str], *, drifted: tuple[str, ...] = (), **kw) -> OV.Inputs:
    result = {"buckets": [entry(n, "differs" if n in drifted else "ok") for n in names]}
    base = dict(result=result, check_at=NOW - timedelta(hours=12), history=h, stats=None, stats_at=NOW - timedelta(hours=3),
                stats_problem=None, tips=[], metrics_on=[], activity=[], drift_since={}, hidden=None,
                timeline=None, needs=0, now=NOW, budget=60.0,
                repair_action=lambda n: {"key": "repair", "label": "See the repair plan", "plan": {"action": "fix", "bucket": n}})
    base.update(kw)
    return OV.Inputs(**base)


def build(i: OV.Inputs, forgotten_button=None) -> dict:
    """The parts of overview_d on a board of their own; the page they are put on: test_overview_needs.py."""
    c = OV.counts(i.result, i.history)
    missing = {"line": i.stats_problem, "settings": True} if i.stats_problem and c.total_gb is None else None
    ink = D.inks(i.history, c, [b["bucket"] for b in (i.result or {}).get("buckets", [])])
    return {"board": [{"panels": [D._forgotten_tile(i, ink, forgotten_button), D._exposure_tile(i, None)]}, *D._health(i, c, i.stats or {}, missing),
                      {"panels": [D._history(lambda m, s: MONTHS.card(i.history, m, s))]}], "check": D.check_pill(i, c)}


def panel(board: list, key: str) -> dict:
    return next(p for r in board for p in r["panels"] if p.get("key") == key)


# ------------------------------------------------------------ the page in sample mode

@pytest.fixture
def svc(tmp_path):
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path)
    tool = BucketsTool(sm.settings, sm.aws, sm.state, clock=lambda: NOW.timestamp())
    s = S3Service(tool, open=True, tool_id=sm.settings.plugin_id, openapi_doc=openapi_doc())

    def get(path: str):
        status, doc = s.handle("GET", path, {}, b"")
        assert status == 200, doc
        return json.loads(doc) if isinstance(doc, (str, bytes)) else doc
    return get


def test_one_ink_per_bucket_the_same_in_every_chart(svc):
    ov = svc("/v1/pages/overview")
    seen: dict[str, set] = {}

    def walk(x):
        if isinstance(x, dict):
            if isinstance(x.get("ink"), str) and x["ink"].startswith("c") and isinstance(x.get("label"), str):
                seen.setdefault(x["label"], set()).add(x["ink"])
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(ov["board"])
    buckets = {k: v for k, v in seen.items() if "-" in k}
    assert len(buckets) >= 8
    assert all(len(v) == 1 for v in buckets.values()), buckets


def test_charts_page_answers_every_range_and_a_drag(svc):
    ov = svc("/v1/pages/overview")
    health = panel(ov["board"], "health-use")
    assert health["charts"] == "/v1/pages/overview/charts"
    first = svc("/v1/pages/overview/charts?range=24h")          # what the console asks first: 30 days back
    assert first["kind"] == "charts" and first["range"] == "30d" and first["example"] is True
    assert first["ranges"] == ["7d", "30d", "90d"]
    keys = [m["key"] for m in first["metrics"]]
    assert keys == ["data", "rate", "objects", "requests", "refused", "first_byte"]
    assert all(len(m["points"]) == 31 for m in first["metrics"])
    assert next(m for m in first["metrics"] if m["key"] == "refused")["warn"] == 2.0
    week = svc("/v1/pages/overview/charts?range=7d")
    assert week["range"] == "7d" and len(week["metrics"][0]["points"]) == 8
    drag = svc("/v1/pages/overview/charts?from=2026-12-01T06:00:00Z&to=2026-12-10T18:00:00Z")
    assert "range" not in drag and drag["from"] == "2026-12-01T00:00:00Z" and drag["to"] == "2026-12-10T23:59:59Z"
    assert len(drag["metrics"][0]["points"]) == 10
    mixed = svc("/v1/pages/overview/charts?from=2026-12-01&to=2026-12-10T18:00:00Z")      # a day without a zone is UTC
    assert (mixed["from"], mixed["to"]) == (drag["from"], drag["to"])


# ------------------------------------------------------------ the numbers

def test_forecast_is_spent_so_far_plus_todays_rate_to_month_end():
    h = hist({"a-bucket": (100.0, 1.0, 0.023)})
    c = OV.counts({"buckets": [entry("a-bucket")]}, h)
    f = D.month_cost(h, c)
    rate = (100 + 119) * 0.023                 # 120 days: the last is day 119
    assert f["rate"] == round(rate, 2)
    spent = sum((100 + 119 - (16 - d)) * 0.023 / 31 for d in range(1, 17))
    assert f["spent"] == pytest.approx(spent, abs=0.01)
    assert f["forecast"] == pytest.approx(spent + rate * 15 / 31, abs=0.01)
    nov = sum((100 + 119 - 16 - (30 - d)) * 0.023 / 30 for d in range(1, 31))
    assert f["last_month"] == pytest.approx(nov, abs=0.01) and f["last_month_name"] == "Nov"
    assert f["days_left"] == 15 and f["end_day"] == "2026-12-31"


def test_more_than_eight_buckets_share_one_grey():
    spec = {f"b{n:02d}-bkt": (10.0 * (n + 1), 0.5, 0.023) for n in range(11)}
    h = hist(spec)
    ink = D.inks(h, OV.counts({"buckets": [entry(n) for n in spec]}, h), list(spec))
    assert sorted(ink.values()).count("muted") == 3 and ink["b10-bkt"] == "c1"


def test_requests_on_show_the_refused_share():
    h = hist({"b-0": (10.0, 0.1, 0.023)})
    days = days_back(20)
    st = {"days": days, "per_bucket": {}, "requests": {"Requests": {"b-0": [1000.0] * 19 + [None]},
                                                       "Refused requests": {"b-0": [10.0] * 20},
                                                       "S3 errors": {"b-0": [1.0] * 20}},
          "latency": {"b-0": [40.0] * 20}}
    b = build(inputs(h, ["b-0"], stats=st, metrics_on=["b-0", "gone-bucket"]))
    use = panel(b["board"], "health-use")
    items = {x["key"]: x for x in use["items"]}
    assert items["requests"]["value"] == "0.7" and items["refused"]["value"] == "1" and items["refused"]["warn"] == 2.0
    assert "value" not in items["downloaded"]
    assert panel(b["board"], "health-storage")["button"] is False


def test_check_pill_green_when_all_match_and_none_before_a_check():
    h = hist({"b-0": (10.0, 0.1, 0.023)})
    assert build(inputs(h, ["b-0"]))["check"]["text"] == "All as set up"
    pill = build(inputs(h, ["b-0", "b-1", "b-2"], drifted=("b-1", "b-2")))["check"]
    assert pill["text"] == "2 buckets no longer match your rules" and pill["action"]["plan"]["bucket"] == "b-1"
    assert D.check_pill(inputs(h, [], result=None), OV.counts(None, h)) is None


def test_forgotten_and_exposure_off_or_unknown():
    h = hist({"b-0": (10.0, 0.1, 0.023)})
    b = build(inputs(h, ["b-0"]))
    assert panel(b["board"], "forgotten")["missing"]["settings"] is True
    assert panel(b["board"], "exposure") == {"kind": "tile", "key": "exposure", "label": "Safety score",
                                             "line": "Worked out at the first nightly check"}
    e = {"value": None, "line": "Worked out at the next nightly check", "rows": [], "lowers": []}
    assert "value" not in panel(build(inputs(h, ["b-0"], exposure=e))["board"], "exposure")


def test_health_storage_from_the_check_the_classes_and_the_report():
    h = hist({"b-0": (100.0, 0.0, 0.023), "b-1": (100.0, 0.0, 0.023)})
    rows = [{"bucket": n, "score": 100, "lowers": [], "checks": [{"key": "encrypted", "label": "Encrypted", "ok": n == "b-0"}]}
            for n in ("b-0", "b-1")]
    st = {"per_bucket": {"b-0": {"types": {"StandardStorage": 50.0, "GlacierStorage": 50.0}},
                         "b-1": {"types": {"StandardStorage": 100.0}}}}
    hidden = {"old_versions": {"gb": 40.0, "dollars": 0.9}, "unfinished_uploads": {"gb": 0.0, "dollars": 0.0}}
    b = build(inputs(h, ["b-0", "b-1"], stats=st, hidden=hidden,
                     exposure={"value": 90, "segments": 8, "tone": "attention", "line": "x", "rows": rows, "lowers": []}))
    items = {x["key"]: x for x in panel(b["board"], "health-storage")["items"]}
    assert items["encrypted"]["value"] == "50" and items["encrypted"]["tone"] == "attention"
    assert items["cheaper"]["value"] == "25"
    assert items["old_versions"]["value"] == "20" and items["old_versions"]["tone"] == "attention"
    assert items["uploads"]["value"] == "0 B"
    waiting = build(inputs(h, ["b-0"], hidden={"waiting": "soon"}))
    assert {x["key"]: x for x in panel(waiting["board"], "health-storage")["items"]}["old_versions"]["line"].startswith("Waiting")


def test_history_card_has_a_view_for_every_switch_pair():
    h = hist({"b-0": (900.0, 3.0, 0.023)}, n=400)
    hist_panel = panel(build(inputs(h, ["b-0"]))["board"], "history")
    whens = [v["when"] for v in hist_panel["views"]]
    assert len(whens) == 12 and {"metric": "requests", "range": "all"} in whens
    one_year = next(v for v in hist_panel["views"] if v["when"] == {"metric": "data", "range": "1y"})
    assert len(one_year["columns"]) == 12 and one_year["columns"][-1]["display"]
    assert any("ghost" in col for col in one_year["columns"])
    assert one_year["readouts"] and one_year["legend"][1]["ghost"] is True
    req = next(v for v in hist_panel["views"] if v["when"] == {"metric": "requests", "range": "1y"})
    assert req["columns"] == [] and "not kept by month" in req["empty"]
