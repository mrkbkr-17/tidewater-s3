"""Buckets, Regions and Table buckets in the needs-you look (tabs_needs.py): the cards above each list, storage by
region, and the rich rows. The numbers are held to the Overview's own. Made-up buckets only; nothing reaches AWS."""

from __future__ import annotations

from dataclasses import replace

import pytest
from test_overview_d import NOW, entry, hist, inputs
from tidewater_s3 import overview as OV
from tidewater_s3 import tabs_needs as T
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings
from tidewater_s3.web import BucketsTool
from tidewater_toolkit.serve import Person

ME = Person(id="mark")


def make(tmp_path, **changes):
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path)
    return BucketsTool(replace(sm.settings, **changes), sm.aws, sm.state, clock=lambda: NOW.timestamp())


@pytest.fixture
def page(tmp_path):
    tool = make(tmp_path)
    return lambda key: tool.page(key, {}, ME)


def cards(doc):
    return {p["key"]: p for p in doc["board"][0]["panels"]}


def figures(row):
    return {f["label"]: f["value"] for f in row["rich"]["figures"]}


def shown(row):
    return [row["facets"][k] for k in row["rich"].get("facets", [])]


# ------------------------------------------------------------ the sample's pages

def test_the_cards_are_the_overviews_kind_and_numbers(page):
    ov, doc = page("overview"), page("buckets")
    top = {p["key"]: p for row in ov["board"] for p in row["panels"]}
    mine = cards(doc)
    assert list(mine) == ["buckets", "sync", "size", "cost"] and {p["kind"] for p in mine.values()} == {"stat"}
    assert mine["cost"] == {**top["cost"], "label": "Est. cost this month"}      # the Overview has words of its own
    assert (mine["size"]["value"], mine["size"]["unit"]) == (top["size"]["value"], top["size"]["unit"])
    assert mine["size"]["change"]["direction"] == "up" and mine["size"]["change"]["label"].endswith(" this week")
    states = [r["status"] for r in doc["rows"]]
    assert mine["sync"]["meter"] == {"value": states.count("In sync"), "of": len(states), "tone": "attention"}
    assert doc["head"] == page("regions")["head"] == page("tables")["head"]
    pill = {**ov["head"]["check"], "text": "1 bucket no longer matches your rules"}
    assert ov["head"]["check"]["text"] == "1 bucket no longer matches your rules" and doc["head"] == {**ov["head"], "check": pill}


def test_a_bucket_row_has_its_chip_size_purpose_and_facts(page):
    rows = {r["key"]: r for r in page("buckets")["rows"]}
    crm = next(r for k, r in rows.items() if k.startswith("crm-prod-use1-"))
    assert crm["status"] == "In sync" and crm["line"] == "Nightly CRM exports" and "side" not in crm and "action" not in crm
    assert shown(crm) == ["Sales team", "prod", "us-east-1"] and figures(crm)["Size"].endswith("GB")
    off = [r for r in rows.values() if r["tone"] == "attention"]
    assert [r["status"] for r in off] == ["No longer matches your rules"]
    assert off[0]["action"]["label"] == "Repair bucket" and off[0]["action"]["plan"]["action"] == "fix" and off[0]["action"]["undo"]


def test_the_status_filter_finds_every_row(page):
    doc = page("buckets")
    values = next(f for f in doc["filters"] if f["key"] == "status")["values"]
    assert {r["status"] for r in doc["rows"]} <= set(values) and len(values) == len(set(values))


def test_regions_add_up_to_the_buckets(page):
    doc, buckets = page("regions"), page("buckets")
    mine = cards(doc)
    assert list(mine) == ["regions", "size", "kms", "logs"] and mine["size"] == cards(buckets)["size"]
    for r in doc["rows"]:
        there = [b for b in buckets["rows"] if b["facets"]["region"] == r["key"]]
        differ = sum(b["status"] == "No longer matches your rules" for b in there)
        assert figures(r)["Buckets"] == str(len(there)) and ("Size" in figures(r)) == bool(there)
        assert r["status"] == (T.region_chip(differ) if differ else "In sync" if there else "Ready")
        assert r["line"].startswith("Can make: ")
    split = doc["board"][1]["panels"][0]
    assert split["kind"] == "split" and {s["label"] for s in split["segments"]} <= {r["key"] for r in doc["rows"]}
    sizes = {r["key"]: figures(r)["Size"] for r in doc["rows"] if "Size" in figures(r)}
    assert all(s["display"].startswith(sizes[s["label"]] + " · ") for s in split["segments"])


def test_tables_rows_and_cards(page):
    doc = page("tables")
    mine = cards(doc)
    assert list(mine) == ["tables", "ours", "analytics", "tagged"] and mine["tables"]["value"] == str(len(doc["rows"]))
    assert mine["ours"]["meter"] == {"value": sum(r["facets"]["made"] == "This tool" for r in doc["rows"]), "of": len(doc["rows"])}
    assert not any("`" in p.get("line", "") for k in ("buckets", "regions", "tables") for p in cards(page(k)).values())   # a stat card draws them as they are
    keys = {f["key"] for f in doc["filters"]}
    for r in doc["rows"]:
        assert r["facets"]["region"] in shown(r) and r["facets"]["sensitivity"] in shown(r)
        assert set(r["rich"]["facets"]) <= keys      # each is shown with its filter's name, never its key


# ------------------------------------------------------------ the settings

def test_the_tabs_never_make_the_first_storage_reading(tmp_path, monkeypatch):
    tool = make(tmp_path)
    monkeypatch.setattr(tool.state, "stats", lambda: None)
    monkeypatch.setattr(tool, "_stats", lambda: pytest.fail("a tab asked for the storage numbers"))
    monkeypatch.setattr(tool, "_refresh_stats", lambda *a: pytest.fail("a tab read CloudWatch"))
    assert all(tool.page(k, {}, ME)["rows"] for k in ("buckets", "regions", "tables"))


# ------------------------------------------------------------ nothing, unknown, many

def counted(i):
    return i, OV.counts(i.result, i.history)


def test_nothing_to_count_no_cards():
    i, c = counted(inputs({"buckets": {}}, []))
    assert T.buckets_board(i, c) == [] and T.regions_board([], "us-east-1", {}, i, c) == []
    assert T.tables_board({"buckets": [], "analytics": {}, "errors": {}}) == []


def test_an_unknown_size_is_never_a_zero():
    i, c = counted(inputs({"buckets": {}}, ["a", "b"]))
    mine = {p["key"]: p for p in T.buckets_board(i, c)[0]["panels"]}
    assert "value" not in mine["size"] and "value" not in mine["cost"] and mine["buckets"]["value"] == "2"
    assert mine["sync"]["line"] == "All as set up" and "tone" not in mine["sync"]
    region = {"region": "us-east-1", "kms_key": None, "access_log_bucket": None}
    board = T.regions_board([region], "us-east-1", {}, i, c)
    assert len(board) == 1 and "value" not in board[0]["panels"][1]
    assert board[0]["panels"][2]["line"] == "1 region without a key"


def test_why_no_size_is_known_is_said():
    i, c = counted(replace(inputs({"buckets": {}}, ["a"]), stats_problem="CloudWatch did not answer"))
    mine = {p["key"]: p for p in T.buckets_board(i, c)[0]["panels"]}
    assert mine["size"]["missing"]["line"] == mine["cost"]["missing"]["line"] == "CloudWatch did not answer"


def test_gone_and_unread_buckets_are_not_in_sync():
    i = inputs(hist({"a": (5, 1, 0.02)}), ["a"], drifted=())
    i.result["buckets"] += [entry("b", "missing"), entry("c", "unchecked"), entry("d", "differs")]
    sync = T.buckets_board(*counted(i))[0]["panels"][1]
    assert (sync["value"], sync["of"], sync["tone"]) == ("1", "4", "attention")
    assert sync["line"] == "1 no longer matches your rules · 2 buckets gone or not read"


def test_a_week_without_change_has_no_arrow():
    size = T.buckets_board(*counted(inputs(hist({"a": (5, 1, 0.02)}), ["a"])))[0]["panels"][2]
    assert ("change" in size) != ("No change this week" in size.get("line", ""))


def test_storage_by_region_keeps_small_and_many_regions_honest():
    assert T._by_region({"us-east-1": 5.0, "eu-west-1": 0.0}) is None
    two = T._by_region({"us-east-1": 1000.0, "eu-west-1": 0.5})["segments"]
    assert [s["display"].split(" · ")[1] for s in two] == ["over 99%", "under 1%"]
    many = T._by_region({f"r{n:02}": 100.0 - n for n in range(12)})["segments"]
    assert len(many) == T.REGIONS_SHOWN + 1 and many[-1]["label"] == "5 other regions" and many[-1]["ink"] == "muted"
    assert sum(s["value"] for s in many) == sum(100.0 - n for n in range(12))
    eight = T._by_region({f"r{n}": 1.0 for n in range(8)})["segments"]
    assert len({s["ink"] for s in eight}) == 8 and eight[-1]["label"] == "r7"


def test_table_cards_say_nothing_too_low():
    doc = {"buckets": [{"region": "us-east-1", "managed": True, "sensitivity": ""}], "analytics": {"us-east-1": "not read"}, "errors": {}}
    mine = {p["key"]: p for p in T.tables_board(doc)[0]["panels"]}
    assert "value" not in mine["analytics"] and mine["analytics"]["line"] == "Not read in 1 region"
    assert mine["tagged"]["line"] == "1 without the tag"
    assert T.tables_board({**doc, "errors": {"eu-west-1": "AccessDenied"}}) == []
