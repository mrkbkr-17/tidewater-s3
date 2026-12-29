"""Overview page data coverage: the cost tiles (budget
edges, prices notes, missing numbers), the savings tile and check, an empty account (never any bucket, the last one
deleted), and many regions (a dozen at once, prices per region, one region refusing). Made-up buckets, a made-up
CloudWatch and made-up history; no AWS calls."""

from __future__ import annotations

from datetime import timedelta

import pytest

from test_b3 import check_doc, world  # noqa: F401 (fixture)
from test_overview import NOW, TODAY, bucket, inputs, panel
from test_sizes_coverage import Watch, day, objects, size
from tidewater_s3 import history as H
from tidewater_s3 import overview as OV
from tidewater_s3 import prices as PRICES
from tidewater_s3 import web as WEB
from tidewater_s3.settings import from_dict

REGIONS = ["us-east-1", "us-east-2", "us-west-1", "us-west-2", "eu-west-1", "eu-central-1", "ap-southeast-2",
           "ap-northeast-1", "sa-east-1", "ca-central-1", "af-south-1", "me-central-1"]


def ent(name: str, region: str = "us-east-1", status: str = "ok", differences=()) -> dict:
    return {"bucket": name, "region": region, "status": status, "message": "m", "differences": list(differences)}


def live(world, entries, table, *, budget: float = 0, fail: dict | None = None):
    """The tool with a made-up CloudWatch per region (fail: {region: error code}); readings while the page waits."""
    watches = {}

    def client(region):
        return watches.setdefault(region, Watch(table, fail=(fail or {}).get(region)))

    world.aws.cloudwatch = client
    world.tool.s = from_dict({"regions": sorted({e["region"] for e in entries}) or ["us-east-1"],
                              "monthly_budget_dollars": budget}, world.tool.s)
    world.tool.sync_stats = True
    world.state.save_check(check_doc(*entries))
    return watches


def board_panel(doc: dict, key: str) -> dict:
    return next(p for r in doc["board"] for p in r["panels"] if p.get("key") == key)


def card(doc: dict, label: str) -> dict | None:
    return next((c for c in doc.get("cards", []) if c["label"] == label), None)


def check(doc: dict, label: str) -> dict | None:
    return next((c for c in doc.get("checks", []) if c["label"] == label), None)


# ------------------------------------------------------------------ cost tile

@pytest.mark.parametrize("regions,note", [
    ([], None), (["us-east-1", "eu-west-1"], None), (["", "us-east-1"], None),
    (["af-south-1"], "us-east-1 prices used for af-south-1"),
    (["af-south-1", "sa-east-1", "us-east-1"], "us-east-1 prices used for af-south-1, sa-east-1"),
    (["a-1", "b-1", "c-1"], "us-east-1 prices used for a-1, b-1, c-1"),
    (["a-1", "b-1", "c-1", "d-1"], "us-east-1 prices used for a-1, b-1, c-1 and 1 more regions"),
])
def test_prices_note_names_at_most_three_regions(regions, note):
    for r in regions:
        assert r in ("", "us-east-1", "eu-west-1") or not PRICES.known_region(r)
    assert WEB._prices_note(regions) == note


# ------------------------------------------------------------------ savings tile

def tip(name: str, saving: float) -> dict:
    return {"bucket": name, "kind": "cold", "saving": saving, "title": "t", "why": "w", "how": "h"}


def test_savings_tile_sums_the_tips_and_opens_them(tmp_path):
    s = panel(OV.build(inputs(tmp_path, tips=[tip("demo-logs", 12.345), tip("demo-raw", 10.0)])), "saving")
    assert s["value"] == "$22" and s["unit"] == "a month" and s["line"] == "2 tips"
    assert s["button"] == {"label": "See the tips", "open": "/v1/pages/tips"}
    s = panel(OV.build(inputs(tmp_path, tips=[tip("demo-logs", 4.8)])), "saving")
    assert s["value"] == "$4.80" and s["line"] == "1 tip"


def test_savings_tile_with_numbers_and_nothing_found(tmp_path):
    s = panel(OV.build(inputs(tmp_path)), "saving")
    assert s["value"] == "$0" and s["line"] == "Nothing to save found" and "button" not in s


def test_savings_tile_before_numbers_and_when_they_cannot_be_read(tmp_path):
    s = panel(OV.build(inputs(tmp_path, stats=None, tips=[])), "saving")
    assert s == {"kind": "stat", "key": "saving", "label": "Possible saving", "line": "Worked out from the storage numbers"}
    s = panel(OV.build(inputs(tmp_path, stats=None, tips=[], history={"buckets": {}}, stats_problem="no")), "saving")
    assert s["missing"]["line"] == "no" and "value" not in s


def test_savings_tile_tips_without_storage_numbers_still_count(tmp_path):
    s = panel(OV.build(inputs(tmp_path, stats=None, tips=[tip("demo-logs", 4.8)])), "saving")
    assert s["value"] == "$4.80" and s["line"] == "1 tip"


def test_savings_tile_and_summary_agree_on_the_page(world):
    t = {}
    size(t, "made-up-a", 800.0, days=range(1, 40))
    objects(t, "made-up-a", 1000, days=range(1, 40))
    a = ent("made-up-a")
    a.update(transitions=[], retention_days=365)
    live(world, [a], t)
    doc = world.tool._overview()
    s = board_panel(doc, "saving")
    assert s["line"] == "1 tip" and s["value"].startswith("$")
    assert OV.money(card(doc, "Possible saving")["value"]) == s["value"]
    assert check(doc, "Savings tips") is None      # no failed check: it stands under Possible saving


# ------------------------------------------------------------------ an empty account

def test_waiting_for_the_first_check(tmp_path):
    doc = OV.build(inputs(tmp_path, result=None, check_at=None))
    hero = panel(doc, "size")
    assert hero["empty"]["title"] == "Waiting for the first check" and len(doc["board"]) == 1
    assert doc["counts"].buckets == 0 and doc["counts"].total_gb is None


def test_no_buckets_ever_reads_nothing_and_calls_nothing(world):
    watches = live(world, [], {})
    doc = world.tool._overview()
    assert watches == {}                              # no CloudWatch call for an empty account
    assert board_panel(doc, "size")["empty"]["title"] == "Tidewater doesn't manage any buckets yet"  # check_doc skips two unmanaged buckets
    assert [c["label"] for c in doc["cards"]] == ["Buckets"] and doc["cards"][0]["value"] == 0
    assert check(doc, "Savings tips") is None and doc["head"]["fresh"]["tone"] == "idle"
    assert world.state.stats_problem() is None


def test_the_last_bucket_deleted_drops_its_numbers(world):
    t = {}
    size(t, "made-up-a", 100.0)
    objects(t, "made-up-a", 1000)
    a = ent("made-up-a")
    a.update(transitions=[], retention_days=365)
    live(world, [a], t)
    before = world.tool._overview()
    assert card(before, "Objects")["value"] == 1000 and card(before, "Est. monthly cost")
    world.state.save_check(check_doc())               # the next check lists no managed bucket
    doc = world.tool._overview()
    assert [c["label"] for c in doc["cards"]] == ["Buckets"]
    assert check(doc, "Savings tips") is None and card(doc, "Possible saving") is None
    assert doc["head"]["fresh"] == {"text": "Sizes not read yet · newest check shown", "tone": "idle"}
    assert board_panel(doc, "size")["empty"]["title"] == "Tidewater doesn't manage any buckets yet"  # check_doc skips two unmanaged buckets


def test_a_failed_check_keeps_the_last_numbers(world):
    t = {}
    size(t, "made-up-a", 100.0)
    live(world, [ent("made-up-a")], t)
    world.tool._overview()
    world.state.save_check(None, error="made-up error")
    assert world.tool._stats() is not None


def test_a_bucket_taken_out_is_not_in_the_objects_card(world):
    t = {}
    for n, k in (("made-up-a", 1000), ("made-up-b", 7)):
        size(t, n, 10.0)
        objects(t, n, k)
    live(world, [ent("made-up-a"), ent("made-up-b")], t)
    world.tool._overview()
    world.state.save_check(check_doc(ent("made-up-a")))
    world.tool.sync_stats = False
    world.tool._refresh_later = lambda *a: None       # the background reading has not finished yet
    doc = world.tool._overview()
    assert card(doc, "Objects")["value"] == 1000


# ------------------------------------------------------------------ many regions

def many(world, n_regions: int = len(REGIONS), **kw):
    t, es = {}, []
    for k, r in enumerate(REGIONS[:n_regions]):
        name = f"made-up-{k:02d}"
        es.append(ent(name, r))
        size(t, name, 100.0 + k, days=range(1, 40))
        objects(t, name, 1000 + k, days=range(1, 40))
    return live(world, es, t, **kw), es


def test_a_dozen_regions_one_call_each_and_every_bucket_counted(world):
    watches, es = many(world)
    doc = world.tool._overview()
    assert sorted(watches) == sorted(REGIONS)
    assert all(len(w.calls) == 2 for w in watches.values())    # the reading and the first 95-day backfill
    hero = board_panel(doc, "size")
    gb = sum(100.0 + k for k in range(12))
    assert hero["line"] == "12 buckets" and (hero["value"], hero["unit"]) == OV.size(gb)
    assert card(doc, "Objects")["value"] == sum(1000 + k for k in range(12))
    want = sum((100.0 + k) * PRICES.price(r, "StandardStorage") for k, r in enumerate(REGIONS))
    assert card(doc, "Est. monthly cost")["value"] == pytest.approx(want, abs=0.01)
    assert card(doc, "Buckets")["details"] == ", ".join(sorted(REGIONS))
    assert len(board_panel(doc, "top")["switch"][0]["rows"]) == 5


def test_each_region_priced_at_its_own_table(world):
    t = {}
    size(t, "made-up-us", 100.0, days=range(1, 5))
    size(t, "made-up-eu", 100.0, days=range(1, 5))
    live(world, [ent("made-up-us"), ent("made-up-eu", "eu-west-1")], t)
    doc = world.tool._overview()
    rows = {r["label"]: r["value"] for r in board_panel(doc, "top")["switch"][2]["rows"]}
    assert rows["made-up-us"] == round(100 * PRICES.price("us-east-1", "StandardStorage"), 2)
    assert rows["made-up-eu"] == round(100 * PRICES.price("eu-west-1", "StandardStorage"), 2)
    assert "prices used" not in board_panel(doc, "cost")["line"]


def test_regions_without_prices_named_short_on_both_cost_cards(world):
    many(world)
    doc = world.tool._overview()
    line = card(doc, "Est. monthly cost")["details"]
    unknown = sorted(r for r in REGIONS if not PRICES.known_region(r))
    assert line == (f"Storage only, at list price; us-east-1 prices used for {', '.join(unknown[:3])} and "
                    f"{len(unknown) - 3} more regions.")
    assert line[:-1].split("; ")[1] in board_panel(doc, "cost")["line"]


def test_one_region_refusing_names_its_buckets_as_behind(world):
    t = {}
    size(t, "made-up-a", 100.0, days=range(0, 30))
    objects(t, "made-up-a", 10, days=range(0, 30))
    H.History(world.state.folder).merge({"made-up-b": {day(n).date().isoformat(): [50.0, 5, 1.0] for n in range(4, 30)}},
                                        {"made-up-b": "eu-west-1"})
    live(world, [ent("made-up-a"), ent("made-up-b", "eu-west-1")], t, fail={"eu-west-1": "AccessDenied"})
    doc = world.tool._overview()
    c = OV.counts(world.state.last_check()["result"], H.History(world.state.folder).read())
    when = OV._day(day(4).date().isoformat())
    assert c.behind == {"made-up-b": day(4).date().isoformat()} and c.unmeasured == []
    hero = board_panel(doc, "size")
    assert hero["line"] == f"2 buckets · 1 bucket last measured {when}, left out"
    assert "not measured yet" not in hero["line"] and hero["value"] == "100"
    assert doc["head"]["fresh"]["text"] == "Sizes could not be read · newest check shown"
    assert doc["head"]["fresh"]["tone"] == "attention" and "missing a permission" in doc["head"]["fresh"]["details"]


def test_several_behind_give_their_span_and_new_buckets_stay_new(tmp_path):
    h = H.History(tmp_path).merge({
        "demo-logs": {TODAY: [10.0, 1, 0.2]},
        "demo-old": {H._shift(TODAY, -5): [5.0, 1, 0.1]},
        "demo-older": {H._shift(TODAY, -9): [5.0, 1, 0.1]}}, today=TODAY)
    res = {"buckets": [bucket("demo-logs"), bucket("demo-old"), bucket("demo-older"), bucket("demo-new")]}
    doc = OV.build(inputs(tmp_path, history=h, result=res))
    c = doc["counts"]
    assert c.unmeasured == ["demo-new"] and set(c.behind) == {"demo-old", "demo-older"}
    span = f"{OV._day(H._shift(TODAY, -9))} to {OV._day(H._shift(TODAY, -5))}"
    assert panel(doc, "size")["line"] == (f"4 buckets · 1 bucket not measured yet (new or empty) · "
                                          f"2 buckets last measured {span}, left out")
    assert c.total_gb == 10.0


def test_a_day_late_is_not_behind(tmp_path):
    h = H.History(tmp_path).merge({"demo-logs": {TODAY: [10.0, 1, 0.2], H._shift(TODAY, -1): [9.0, 1, 0.2]},
                                   "demo-raw": {H._shift(TODAY, -1): [5.0, 1, 0.1]}}, today=TODAY)
    c = OV.build(inputs(tmp_path, history=h))["counts"]
    assert c.behind == {} and c.unmeasured == [] and c.last_day == H._shift(TODAY, -1) and c.total_gb == 14.0


def test_a_kept_day_with_no_size_does_not_count_as_measured(tmp_path):
    h = {"buckets": {"demo-logs": {"days": {TODAY: [10.0, 1, 0.2]}},
                     "demo-raw": {"days": {H._shift(TODAY, -6): [None, 1, None]}}}}
    c = OV.build(inputs(tmp_path, history=h))["counts"]
    assert c.behind == {} and c.unmeasured == ["demo-raw"]


def test_a_gone_bucket_is_never_behind(tmp_path):
    h = H.History(tmp_path).merge({"demo-logs": {TODAY: [10.0, 1, 0.2]},
                                   "demo-raw": {H._shift(TODAY, -6): [5.0, 1, 0.1]}}, today=TODAY)
    res = {"buckets": [bucket("demo-logs"), bucket("demo-raw", "missing")]}
    c = OV.build(inputs(tmp_path, history=h, result=res))["counts"]
    assert c.behind == {} and c.gone == 1


def test_stale_numbers_with_a_problem_keep_the_old_sizes_pill(tmp_path):
    head = OV.build(inputs(tmp_path, stats_at=NOW - timedelta(hours=50), stats_problem="refused"))["head"]
    assert head["fresh"]["text"].startswith("Sizes last read") and head["fresh"]["details"] == "refused"
