"""Overview D figures on made-up accounts: an account with no
buckets, one with 1,000 buckets, metrics missing (no storage reading, request numbers on but not read, short lists),
and costs of zero. Every tile, pop-up, panel and the charts over time. Made-up buckets and days only; no AWS."""

from __future__ import annotations


import pytest
from conftest import FakeAws
from tidewater_s3 import history as H
from tidewater_s3 import months as MONTHS
from tidewater_s3 import overview as OV
from tidewater_s3 import overview_d as D
from tidewater_s3.settings import from_dict
from tidewater_s3.state import State
from tidewater_s3.web import BucketsTool

from test_overview_d import NOW, build, days_back, hist, inputs, panel


def items(p: dict) -> dict:
    return {x["key"]: x for x in p["items"]}


def no_zero_values(board: list) -> list[str]:
    """Tiles, pop-ups and readouts that show 0 / $0 (none should, in an account where nothing is known)."""
    bad = []

    def walk(x, where):
        if isinstance(x, dict):
            if x.get("value") in (0, "0", "$0", "$0.00", "0.0"):
                bad.append(where + "." + str(x.get("key") or x.get("label")))
            for k, v in x.items():
                walk(v, where + "." + k)
        elif isinstance(x, list):
            for v in x:
                walk(v, where)
    walk(board, "board")
    return bad


# ------------------------------------------------------------ 1. no buckets

def empty_account(**kw) -> dict:
    return build(inputs({"buckets": {}}, [], **kw))


def test_no_buckets_health_and_history_are_empty_not_zero():
    b = empty_account()
    h = panel(b["board"], "health-storage")
    assert h["note"].startswith("no buckets yet ·") and all("value" not in x for x in h["items"])
    assert [p["key"] for r in b["board"] for p in r["panels"] if p["kind"] == "kpis"] == ["health-storage"]
    views = panel(b["board"], "history")["views"]
    assert len(views) == 12 and all(v["columns"] == [] and v["empty"] for v in views)


def test_no_buckets_exposure_and_forgotten_summaries_show_their_words():
    e = {"value": None, "line": "No buckets yet", "rows": [], "lowers": []}
    f = {"value": None, "unit": "buckets", "line": "No buckets yet", "rows": [], "after_days": 90}
    b = empty_account(exposure=e, forgotten=f)
    ex, fo = panel(b["board"], "exposure"), panel(b["board"], "forgotten")
    assert ex == {"kind": "tile", "key": "exposure", "label": "Safety score", "line": "No buckets yet"}
    assert fo["line"] == "No buckets yet" and "value" not in fo and fo["pop"]["rows"] == []


def test_no_buckets_charts_over_time_have_no_readings_not_zeros():
    i = inputs({"buckets": {}}, [])
    doc = D.charts_page(i, OV.counts(i.result, i.history), {}, {"range": "7d"})
    assert [m["key"] for m in doc["metrics"]] == ["data", "rate", "objects"]
    assert all(v is None for m in doc["metrics"] for _t, v in m["points"]) and all("since" not in m for m in doc["metrics"])
    assert doc["to"].startswith(NOW.date().isoformat())


def test_the_page_of_an_empty_account_keeps_the_empty_board(tmp_path):
    s = from_dict({"regions": ["us-east-1"]})
    state = State(tmp_path)
    state.save_check({"buckets": [], "counts": {}})
    doc = BucketsTool(s, FakeAws(), state)._overview()
    keys = [p["key"] for r in doc["board"] for p in r["panels"]]
    assert keys == ["size"] and doc["board"][0]["panels"][0]["empty"]["title"] == "No buckets yet"
    assert "check" not in doc["head"]


# ------------------------------------------------------------ 2. 1,000 buckets

N = 1000
NAMES = [f"bkt-{k:04d}" for k in range(N)]


@pytest.fixture(scope="module")
def thousand():
    """1,000 buckets of 60 days, sizes 1 GB to 1,000 GB, half drifted, 300 with request numbers, every one forgotten
    (days 100 to 149), every 10th lowering the exposure score."""
    h = hist({n: (1.0 + k, 0.01 * (k % 7), 0.023) for k, n in enumerate(NAMES)}, n=60)
    exp_rows = [{"bucket": n, "score": 75 if k % 10 == 0 else 100,
                 "lowers": [{"label": "Encrypted connections only"}] if k % 10 == 0 else [],
                 "checks": [{"key": "encrypted", "label": "Encrypted", "ok": True},
                            {"key": "tls", "label": "Encrypted connections only", "ok": k % 10 != 0}]} for k, n in enumerate(NAMES)]
    lowering = [n for k, n in enumerate(NAMES) if k % 10 == 0]
    exposure = {"value": 98, "segments": 8, "tone": "attention", "line": "100 buckets let plain HTTP in",
                "rows": exp_rows, "lowers": [{"label": "Encrypted connections only", "points": 2.5, "buckets": lowering}]}
    fo_rows = [{"bucket": n, "days": 100 + k % 50, "gb": 1.0 + k, "dollars": 0.023 * (1 + k), "covered": 150,
                "state": "forgotten" if k % 2 == 0 else "read", "line": ""} for k, n in enumerate(NAMES)]
    forgotten = {"value": 500, "unit": "buckets", "line": "500 not read in 90 days", "rows": fo_rows, "after_days": 90}
    days = days_back(20)
    st = {"days": days, "per_bucket": {n: {"types": {"StandardStorage": 1.0 + k}} for k, n in enumerate(NAMES)},
          "requests": {"Requests": {n: [1440.0] * 20 for n in NAMES[:300]}}, "latency": {n: [30.0] * 20 for n in NAMES[:300]}}
    i = inputs(h, NAMES, drifted=tuple(NAMES[:500]), metrics_on=NAMES[:300], exposure=exposure, forgotten=forgotten, stats=st)
    calls = []
    b = build(i, forgotten_button=lambda n: calls.append(n) or {"label": "Plan it", "open": f"/v1/pages/buckets/{n}"})
    return {"board": b, "h": h, "i": i, "button_calls": calls}


def test_thousand_buckets_eight_colours_then_grey(thousand):
    i, h = thousand["i"], thousand["h"]
    ink = D.inks(h, OV.counts(i.result, h), NAMES)
    assert sorted(set(ink.values())) == [f"c{k}" for k in range(1, 9)] + ["muted"]
    assert list(ink.values()).count("muted") == N - 8 and ink["bkt-0999"] == "c1"


def test_thousand_buckets_pill(thousand):
    b = thousand["board"]
    assert b["check"]["text"] == "500 buckets no longer match your rules"
    assert b["check"]["details"] == "bkt-0000, bkt-0001, bkt-0002, bkt-0003, bkt-0004, bkt-0005 and 494 more. Tap to see the repair plan."


def test_thousand_buckets_pop_up_lists_are_cut_and_say_how_many_more(thousand):
    board = thousand["board"]["board"]
    fo = panel(board, "forgotten")["pop"]["rows"]
    lanes, cards = fo[0]["panels"][0], fo[1]["panels"][0]
    assert len(lanes["rows"]) == 25 and all(r["tone"] == "attention" for r in lanes["rows"])
    assert [r["value"] for r in lanes["rows"]][:2] == [148, 148] and "975 more buckets not shown" in lanes["line"]
    assert len(cards["items"]) == D.CARDS_SHOWN and "488 more forgotten buckets" in cards["line"]
    assert len(thousand["button_calls"]) == D.CARDS_SHOWN
    seg = panel(board, "exposure")["pop"]["rows"][0]["panels"][0]
    assert len(seg["items"]) == 25 and all(x.get("tone") == "attention" for x in seg["items"])
    assert seg["line"] == "975 more buckets not shown, 75 of them lowering the score"
    lowers = panel(board, "exposure")["pop"]["rows"][1]["panels"][0]["rows"][0]
    assert lowers["line"].endswith("and 97 more")


def test_thousand_buckets_health(thousand):
    board = thousand["board"]["board"]
    use = items(panel(board, "health-use"))
    assert use["requests"]["value"] == "300"
    assert panel(board, "health-storage")["note"].startswith("all 1,000 buckets")


def test_the_history_card_folds_the_days_once_not_once_a_view(tmp_path, monkeypatch):
    """12 History views and the month forecast used to fold every bucket's days 13 times (seconds at 1,000 buckets)."""
    from test_overview_d import Sample, Settings
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path)
    tool = BucketsTool(sm.settings, sm.aws, sm.state, clock=lambda: NOW.timestamp())
    tool._overview()                                  # warm: the sample's first reading
    folds = []
    real = H.fold
    monkeypatch.setattr(H, "fold", lambda days: folds.append(1) or real(days))
    tool._overview()
    buckets = len(H.History(sm.state.folder).read()["buckets"])
    assert 0 < len(folds) <= 2 * buckets, (len(folds), buckets)


def test_months_card_with_folded_months_matches_without():
    h = hist({"a-1": (100.0, 1.0, 0.023), "b-2": (5.0, 0.5, 0.023)}, n=400)
    per = MONTHS.folded(h)
    for metric in ("data", "cost", "objects", "requests"):
        for span in ("90d", "1y", "all"):
            assert MONTHS.card(h, metric, span, per) == MONTHS.card(h, metric, span)


# ------------------------------------------------------------ 3. metrics missing

H2 = hist({"a-1": (100.0, 1.0, 0.023), "b-2": (50.0, 0.5, 0.023)})


def test_no_storage_reading_sizes_still_come_from_the_history():
    b = build(inputs(H2, ["a-1", "b-2"], stats=None, stats_problem="CloudWatch refused"))
    cheap = items(panel(b["board"], "health-storage"))["cheaper"]
    assert "value" not in cheap and cheap["line"] == "CloudWatch refused"


def test_request_numbers_on_but_no_reading_says_why():
    b = build(inputs(H2, ["a-1", "b-2"], stats=None, stats_problem="CloudWatch refused", metrics_on=["a-1"]))
    use = items(panel(b["board"], "health-use"))
    assert all("value" not in x for x in use.values())
    i = inputs(H2, ["a-1", "b-2"], stats=None, metrics_on=["a-1"])
    doc = D.charts_page(i, OV.counts(i.result, H2), {}, {"range": "7d"})
    req = next(m for m in doc["metrics"] if m["key"] == "requests")
    assert all(v is None for _t, v in req["points"]) and "since" not in req


def test_short_and_missing_lists_do_not_break_the_board():
    st = {"days": days_back(5), "requests": {"Requests": {"a-1": [5.0]}, "Refused requests": {"a-1": [None] * 6}},
          "latency": {"a-1": []}}
    b = build(inputs(H2, ["a-1", "b-2"], stats=st, metrics_on=["a-1"]))
    use = items(panel(b["board"], "health-use"))
    assert use["first_byte"]["line"] == "Not read yet" and "value" not in use["first_byte"]


def test_a_few_requests_a_day_never_read_as_zero_a_minute():
    st = {"days": days_back(3), "requests": {"Requests": {"a-1": [5.0, 5.0, 5.0]}}}
    b = build(inputs(H2, ["a-1", "b-2"], stats=st, metrics_on=["a-1"]))
    req = items(panel(b["board"], "health-use"))["requests"]
    assert req["value"] == "under 0.1" and req["line"].startswith("5 on ")
    assert all(v and v > 0 for v in req["series"])
    assert D._per_minute(0.06) == "0.1" and D._per_minute(1.5) == "1.5" and D._per_minute(1234.4) == "1,234"


def test_storage_lens_numbers_partly_missing():
    hidden = {"old_versions": {"gb": None}, "unfinished_uploads": {"gb": 2.0, "dollars": None}}
    h = items(panel(build(inputs(H2, ["a-1", "b-2"], hidden=hidden))["board"], "health-storage"))
    assert "value" not in h["old_versions"] and h["old_versions"]["line"].startswith("Comes from S3's free daily report")
    assert h["uploads"]["value"] == "2" and h["uploads"]["line"] == "cost not known yet · deleted by each bucket's clean-up rule"


# ------------------------------------------------------------ 4. costs zero

def test_empty_buckets_and_no_traffic():
    h = hist({"a-1": (0.0, 0.0, 0.0)})
    st = {"days": days_back(5), "requests": {"Requests": {"a-1": [0.0] * 5}, "Refused requests": {"a-1": [0.0] * 5}},
          "latency": {"a-1": [0.0] * 5}}
    hidden = {"old_versions": {"gb": 0.0, "dollars": 0.0}, "unfinished_uploads": {"gb": 0.0, "dollars": 0.0}}
    b = build(inputs(h, ["a-1"], stats=st, metrics_on=["a-1"], hidden=hidden))
    use = items(panel(b["board"], "health-use"))
    assert use["requests"]["value"] == "0"                     # no requests made: a real zero
    assert "value" not in use["refused"]                       # no requests, no share refused
    store = items(panel(b["board"], "health-storage"))
    assert store["old_versions"] == {"key": "old_versions", "label": "Earlier versions", "metric": "data", "value": "0 B",
                                     "line": "no earlier versions kept"}
    assert store["uploads"]["value"] == "0 B"


def test_zero_cost_history_card_and_charts():
    h = hist({"a-1": (100.0, 1.0, 0.0)}, n=400)
    hp = panel(build(inputs(h, ["a-1"]))["board"], "history")
    cost = next(v for v in hp["views"] if v["when"] == {"metric": "cost", "range": "1y"})
    assert cost["columns"] and all(c.get("value") == 0 for c in cost["columns"])
    i = inputs(h, ["a-1"])
    doc = D.charts_page(i, OV.counts(i.result, h), {}, {"range": "30d"})
    rate = next(m for m in doc["metrics"] if m["key"] == "rate")
    assert all(v == 0 for _t, v in rate["points"])
