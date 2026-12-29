"""Which buckets grew and why (growth.py, grew.py): what is kept each night, the sums, the card on Clean up, the card See why and the
list for Costs. Made-up buckets only; nothing reaches AWS."""

from __future__ import annotations

import json
from datetime import date, timedelta
from urllib.parse import parse_qsl

import pytest
import schema_check as SC
from test_clean_up import ME, NOW, follow, make, named, under
from tidewater_s3 import grew as GREW
from tidewater_s3 import growth as G
from tidewater_s3 import history as H
from tidewater_s3 import lens as LENS
from tidewater_s3.state import State
from tidewater_s3.web import S3Service

DAYS = [(date(2026, 12, 24) - timedelta(days=n)).isoformat() for n in range(100, -1, -1)]
NOW_DAY, THEN = DAYS[-1], DAYS[-31]


@pytest.fixture
def tool(tmp_path):
    return make(tmp_path)


@pytest.fixture
def big(tmp_path):
    return make(tmp_path, extra=300)


def page(tool, who=ME, at="clean-up", **query):
    return tool.page(at, {k: str(v) for k, v in query.items()}, who)


def cards(tool, **query):
    return under(page(tool, **query))


def entry(gb0, gb1, usd0=None, usd1=None, n0=100, n1=100):
    """A bucket's history: the first numbers up to 30 days ago, the second today."""
    price = 0.023
    a = [gb0, n0, gb0 * price if usd0 is None else usd0]
    b = [gb1, n1, gb1 * price if usd1 is None else usd1]
    return {"days": {d: list(b if d > THEN else a) for d in DAYS}}


def kept(then, now, classes=None):
    return {"parts": {"b": {THEN: then, NOW_DAY: now}}, "classes": {"b": classes} if classes else {}, "classes_from": DAYS[0], "classes_to": NOW_DAY}


def test_the_parts_add_up_to_the_growth_and_the_largest_names_the_reason():
    r = G.measure(kept([10, .23, 0, 0, 50], [90, 2.07, 5, .115, 52]), entry(100, 200), "b", "us-east-1", 30)
    assert r["kind"] == G.OLD and round(r["gb"]) == 100 and r["then"] == THEN
    assert sum(p["gb"] for k, p in r["parts"].items() if k != G.CLASS) == pytest.approx(r["gb"])
    assert sum(p["dollars"] for p in r["parts"].values()) == pytest.approx(r["dollars"])


@pytest.mark.parametrize("files, kind", [((100, 200), G.NEW), ((100, 101), G.BIGGER), ((None, None), G.FILES)])
def test_new_files_bigger_files_or_files_in_use_when_the_report_has_no_count(files, kind):
    r = G.measure(kept([0, 0, 0, 0, files[0]], [0, 0, 0, 0, files[1]]), entry(100, 200), "b", "us-east-1", 30)
    assert r["kind"] == kind


def test_uploads_that_were_never_finished_as_the_reason(tool):
    r = G.measure(kept([0, 0, 0, 0, 5], [0, 0, 80, 1.84, 5]), entry(100, 200), "b", "us-east-1", 30)
    assert r["kind"] == G.UPLOADS and GREW.says(tool, r) == "Mostly uploads that were never finished: 80 GB of 100 GB."


def test_files_that_went_back_to_a_dearer_class_cost_more_at_the_same_size():
    classes = {THEN: {"StandardStorage": 20, "StandardIAStorage": 80}, NOW_DAY: {"StandardStorage": 100}}
    e = entry(100, 100, 20 * .023 + 80 * .0125, 100 * .023)
    r = G.measure(kept(0, 0, classes), e, "b", "us-east-1", 30)
    assert r["kind"] == G.CLASS and r["parts"][G.CLASS] == {"gb": 80, "dollars": pytest.approx(80 * .0105)}
    assert abs(r["parts"][G.FILES]["dollars"]) < 1e-9
    # Without the classes of that day it is not said to be files.
    later = {**kept(0, 0, classes), "classes_from": DAYS[-5]}
    assert G.measure(later, e, "b", "us-east-1", 30)["kind"] == G.UNKNOWN


def test_what_was_not_kept_is_not_known_and_one_day_is_no_growth():
    e = entry(100, 200)
    assert G.measure({"parts": {}, "classes": {}}, e, "b", "us-east-1", 30)["parts"] is None
    one_night = {"parts": {"b": {NOW_DAY: 0}}, "classes": {}}
    assert G.measure(one_night, e, "b", "us-east-1", 30)["kind"] == G.UNKNOWN
    young = {"days": {d: [5.0, 1, .1] for d in DAYS[-2:]}}      # two nights measured, one report
    assert G.measure(one_night, young, "b", "us-east-1", 30)["parts"] is None
    assert G.measure(one_night, {"days": {NOW_DAY: [5.0, 1, .1]}}, "b", "us-east-1", 30) is None
    assert G.measure(one_night, None, "b", "us-east-1", 30) is None


def test_a_night_is_kept_once_and_old_ones_go(tmp_path):
    state = State(tmp_path)
    report = {"day": DAYS[0], "buckets": ["a", "b"], "per_bucket": {"a": {"old_versions": {"bytes": G.GB * 2, "dollars": .046}}}}
    G.keep_report(state, report, {"a": 7})
    G.keep_report(state, {**report, "day": DAYS[1], "cut": True}, {})      # read in part: not kept
    assert G.read(state)["parts"] == {"a": {DAYS[0]: [2.0, .046, 0.0, 0.0, 7]}, "b": {DAYS[0]: 0}}
    G.keep_report(state, {**report, "day": "2027-06-01"}, {})
    assert list(G.read(state)["parts"]["b"]) == ["2027-06-01"]
    (tmp_path / G.FILE).write_text("[broken")
    state.look_again(G.FILE)
    assert G.read(state)["parts"] == {}


def test_the_classes_of_a_bucket_that_left_them_are_kept_and_missing_nights_start_anew(tmp_path):
    state = State(tmp_path)
    G.keep_classes(state, {"a": {DAYS[0]: {"StandardIAStorage": 5.0}}}, {"a": {DAYS[0]: [5.0, 1, .1]}, "b": {DAYS[0]: [1.0, 1, .1]}})
    G.keep_classes(state, {}, {"a": {DAYS[1]: [5.0, 1, .1]}})
    doc = G.read(state)
    assert doc["classes"] == {"a": {DAYS[0]: {"StandardIAStorage": 5.0}, DAYS[1]: {"StandardStorage": 5.0}}}
    G.keep_classes(state, {}, {"a": {DAYS[20]: [5.0, 1, .1]}})
    assert G.read(state)["classes_from"] == DAYS[20] and not G.read(state)["classes"]


HEADER = "record_type,bucket_name,aws_region,storage_class,metric_name,metric_value\n"


@pytest.mark.parametrize("lines, files", [
    ("CurrentVersionObjectCount,40", {"b": 40}), ("ObjectCount,50\nBUCKET,b,us-east-1,STANDARD,NonCurrentVersionObjectCount,8", {"b": 42}),
    ("ObjectCount,50", {}), ("CurrentVersionObjectCount,many", {})])
def test_the_files_in_use_come_from_the_counts_the_report_has(lines, files):
    counts = {}
    LENS.parse(HEADER + "BUCKET,b,us-east-1,STANDARD," + lines, counts=counts)
    assert LENS.files_in_use(counts, {"b"}) == files


# ------------------------------------------------------------ the card on Clean up

def test_the_card_stands_between_the_list_and_the_rule_with_the_top_three(big):
    before = page(big)
    got = under(before)
    assert list(got) == ["grew", "rule"]
    card = got["grew"]
    assert card["title"] == "Buckets that grew most" and "buckets grew, by" in card["rows"][0]["label"]
    assert card["rows"][0]["line"] == "Numbers up to 24 December."
    assert named(card)["In the last 30 days"]["note"] == "Shown"
    top = card["rows"][3:]
    assert len(top) == 3 and all(r["button"]["label"] == "See why" and r["figure"].startswith("+") for r in top)
    n = int(card["rows"][0]["button"]["label"].split()[2])
    opened = follow(big, card["rows"][0]["button"])
    assert under(opened)["grew-buckets"]["pager"]["total"] == n and opened["rows"] == before["rows"]
    assert [r["label"] for r in under(opened)["grew-buckets"]["rows"][:3]] == [r["label"] for r in top]
    assert follow(big, under(opened)["grew"]["rows"][0]["button"]) == before


def test_ninety_days_filters_search_and_pages_of_the_open_card(big):
    ninety = follow(big, named(cards(big)["grew"])["In the last 90 days"]["button"])
    card = under(ninety)["grew"]
    assert named(card)["In the last 90 days"]["note"] == "Shown" and list(under(ninety)) == ["grew", "rule"]
    opened = under(follow(big, card["rows"][0]["button"]))
    every = opened["grew-buckets"]["pager"]["total"]
    kinds = {r["label"]: r for r in opened["grew"]["rows"][3:]}
    assert kinds["All"]["note"] == "Shown" and sum(int(r["figure"].replace(",", "")) for k, r in kinds.items() if k != "All") == every
    assert {"New files", "Bigger files", "Earlier versions"} <= set(kinds)
    old = under(follow(big, kinds["Earlier versions"]["button"]))["grew-buckets"]
    assert old["title"] == "Buckets that grew most: earlier versions" and all("Mostly earlier versions, kept" in r["line"] for r in old["rows"])
    show = dict(parse_qsl(kinds["All"].get("button", {}).get("open", "").partition("?")[2])).get("show", "grew-90-all")
    second = cards(big, show=show, grew_page=2)["grew-buckets"]
    assert second["pager"]["from"] == 11 and second["rows"][0]["label"] != opened["grew-buckets"]["rows"][0]["label"]
    name = second["rows"][0]["label"]
    assert [r["label"] for r in cards(big, show=show, grew_q=name.upper())["grew-buckets"]["rows"]] == [name]
    assert cards(big, show=show, grew_q="no-such-bucket")["grew-buckets"]["empty"] == "Nothing matches this search."


def test_the_two_cards_and_the_list_do_not_disturb_each_other(big):
    assert "rule-buckets" not in cards(big, show="grew-30-all") and "grew-buckets" not in cards(big, show="off")
    assert set(under(page(big, at="clean-up-rule", show="grew-30-all"))) == {"grew", "grew-buckets", "rule"}
    assert "rule-buckets" in under(page(big, at="clean-up-rule"))
    assert page(big, show="old")["long"]["pick"]["value"] == "old"
    for odd in ("grew", "grew-31", "grew-30-many", "grew-30-"):
        assert page(big, show=odd) == page(big)


def history_of(tool, change):
    store = H.History(tool.state.folder)
    doc = store.read()
    for name, e in doc["buckets"].items():
        change(name, e)
    store.path.write_text(json.dumps(doc))
    st = tool.state.stats()["stats"]
    tool.state.save_stats({**st, "daily": {}})


def test_nothing_grew_and_nothing_measured(tool):
    def flat(_, e):
        e["days"] = {d: [5.0, 1, .1] for d in e["days"]}
    history_of(tool, flat)
    first = cards(tool)["grew"]["rows"][0]
    assert first["label"] == "Nothing grew in 30 days." and "smaller" in first["line"]
    history_of(tool, lambda _, e: e.update(days={}))
    assert cards(tool)["grew"]["rows"][0]["label"] == "Growth shows once two days are measured."
    assert GREW.for_costs(tool)["state"] == "never"


def test_a_region_that_stopped_answering_is_said_and_its_buckets_are_marked(tool, monkeypatch):
    regions = {b["bucket"]: b["region"] for b in tool.state.last_check()["result"]["buckets"]}

    def stop(name, e):
        if regions.get(name) == "eu-west-1":
            e["days"] = {d: v for d, v in e["days"].items() if d <= "2026-12-20"}
    history_of(tool, stop)
    got = page(tool)
    note = got["board"][0]["panels"][0]
    assert note["title"] == "The numbers for eu-west-1 are 5 days old" and "since 20 December" in note["line"]
    marked = {r["label"]: "up to 20 December" in r["line"] for r in cards(tool, show="grew-30-all")["grew-buckets"]["rows"]}
    assert marked and all(on == (regions[n] == "eu-west-1") for n, on in marked.items())
    assert "button" not in note         # the sample reads nothing anew
    asked = []
    monkeypatch.setattr(tool, "sample", False)
    monkeypatch.setattr(tool, "_refresh_later", lambda buckets, on: asked.append(len(buckets)))
    note = page(tool)["board"][0]["panels"][0]
    assert not asked
    for _ in range(2):
        follow(tool, note["button"])
    assert asked == [len(regions)]


# ------------------------------------------------------------ See why, and the list for Costs

def test_every_see_why_opens_and_its_parts_and_ways_out_are_there(big):
    seen = set()
    for r in [r for n in range(1, 40) for r in cards(big, show="grew-90-all", grew_page=n)["grew-buckets"]["rows"]]:
        path, _, asked = r["button"]["open"].partition("?")
        doc = big.page(path.removeprefix("/v1/pages/"), dict(parse_qsl(asked)), ME)
        assert not SC.against(json.loads(json.dumps(doc)), "pages/bucket-growth.json")
        panels = {p["key"]: p for row in doc["board"] for p in row["panels"]}
        assert list(panels) == ["grew-90", "behind", "helps", "cannot", "days"]
        assert panels["grew-90"]["value"] == r["figure"] and [x["label"] for x in panels["grew-90"]["ranges"]] == ["Size", "Cost", "Files"]
        assert panels["behind"]["rows"][-1]["label"] == "Together" and panels["behind"]["rows"][-1]["figure"].startswith(r["figure"])
        seen |= {x["label"] for x in panels["behind"]["rows"]} | {x["label"] for x in panels["helps"]["rows"]}
    assert {"Files in use", "Earlier versions", "Remove earlier versions sooner", "Decide how long files stay"} <= seen


def test_a_new_bucket_an_unknown_one_and_an_old_night_missing(tool):
    name = cards(tool)["grew"]["rows"][3]["label"]
    (tool.state.folder / G.FILE).unlink()
    tool.state.look_again(G.FILE)
    doc = tool.page(f"buckets/{name}/growth", {}, ME)
    note = doc["board"][0]["panels"][0]
    assert note["title"] == "The reason is not known yet"
    behind = next(p for row in doc["board"] for p in row["panels"] if p["key"] == "behind")
    assert [r["label"] for r in behind["rows"]] == ["Not known", "Together"]
    assert "The reason is not known yet." in cards(tool)["grew"]["rows"][3]["line"]
    history_of(tool, lambda n, e: e.update(days={"2026-12-24": [5.0, 1, .1]}))
    assert tool.page(f"buckets/{name}/growth", {}, ME)["board"][0]["panels"][0]["title"] == "Too new to say"


def test_a_report_without_the_count_of_files_is_said(tool):
    G_doc = G.read(tool.state)
    for days in G_doc["parts"].values():
        for row in days.values():
            if row:
                row[4] = None
    (tool.state.folder / G.FILE).write_text(json.dumps(G_doc))
    tool.state.look_again(G.FILE)
    rows = cards(tool, show="grew-30-all")["grew-buckets"]["rows"]
    assert not any("Mostly new files" in r["line"] or "bigger" in r["line"] for r in rows)
    name = next(r["label"] for r in rows if "Mostly files in use" in r["line"])
    doc = tool.page(f"buckets/{name}/growth", {}, ME)
    behind = next(p for row in doc["board"] for p in row["panels"] if p["key"] == "behind")
    assert "S3's report does not count files, so Tidewater cannot say if they are new or bigger." in named(behind)["Files in use"]["line"]


def test_costs_gets_the_dearest_first_with_the_storage_class(big):
    service = S3Service(big, open=True, tool_id=big.s.plugin_id)
    status, doc = service.handle("GET", "/v1/grew?days=30", {}, b"")
    assert status == 200 and not SC.against(json.loads(json.dumps(doc)), "service/grew.json")
    amounts = [float(t["amount"]) for t in doc["things"]]
    assert amounts == sorted(amounts, reverse=True) and doc["grew"] == len(amounts) and doc["up_to"] == "2026-12-24"
    assert any(t["kind"] == "class" and "moved to Standard, which costs more" in t["why"] for t in doc["things"])
    for t in doc["things"]:
        assert sum(p["dollars"] for p in t["parts"]) == pytest.approx(float(t["amount"]), abs=.03)
    assert service.handle("GET", "/v1/grew?days=90", {}, b"")[1]["days"] == 90
    assert service.handle("GET", "/v1/grew?days=7", {}, b"")[1]["days"] == 30
    assert service.handle("POST", "/v1/grew", {}, b"{}")[0] == 405
    assert S3Service(big, "a" * 40, tool_id=big.s.plugin_id).handle("GET", "/v1/grew", {}, b"")[0] == 401
    assert NOW.day == 25


@pytest.mark.parametrize("damaged", [["2026-12-01"], {"day": 1}, 20261201])
def test_a_damaged_day_in_the_kept_file_reads_as_nothing_kept(tmp_path, damaged):
    from tidewater_s3 import growth
    from tidewater_s3.state import State
    state = State(tmp_path)
    (tmp_path / growth.FILE).write_text(json.dumps({"parts": {}, "classes": {"a": {}}, "classes_from": damaged, "classes_to": "2026-12-02"}))
    assert growth.read(state) == {"parts": {}, "classes": {}}
