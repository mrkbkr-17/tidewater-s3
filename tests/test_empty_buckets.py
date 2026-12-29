"""Buckets that never held anything: S3 sends CloudWatch no size for them, ever, but its daily report (Storage Lens)
lists them with nothing in them. The Overview, the tabs and the header then say 0 B and $0, not "once S3 reports sizes".
Made-up account, buckets and report rows; nothing reaches AWS."""

from __future__ import annotations

import copy
import json
from datetime import timedelta

import pytest
from conftest import ACCOUNT, FakeAws
from test_b3 import world  # noqa: F401
from test_lens import GIB, HEADER, LOG, FakeS3, S, row
from test_overview_d import NOW, entry, hist
from test_sizes_coverage import NAME, _two, _watch, iso, size
from tidewater_s3 import history as H
from tidewater_s3 import lens as LENS
from tidewater_s3 import overview as OV
from tidewater_s3.state import State
from tidewater_s3.web import BucketsTool

FOLDER = LENS.report_folder(S, ACCOUNT)
DAY = "2026-12-15"
NOTHING = {"size_gb": None, "objects": None, "region": "us-east-1"}      # CloudWatch answered: no points


def report(*rows: str, day: str = DAY) -> dict:
    files = {f"{FOLDER}dt={day}/a.csv": (HEADER + "".join(rows)).encode()}
    return LENS.read_report(LENS.ReportReader(FakeS3(files), LOG, FOLDER))


def zero(name: str) -> str:
    return row(name, "StorageBytes", 0) + row(name, "ObjectCount", 0)


def tool_with(tmp_path, names, *, lens=None, per_bucket=None, history=None, settings=S) -> BucketsTool:
    state = State(tmp_path / "state", clock=lambda: NOW.timestamp())
    state.save_check({"buckets": [entry(n) for n in names], "counts": {"ok": len(names)}})
    state.save_stats({"days": [], "per_bucket": per_bucket if per_bucket is not None else {n: dict(NOTHING) for n in names},
                      "daily": {}, "requests": {}, "errors": [], "metrics_on": []})
    if lens:
        state.save_lens_report(lens)
    if history:
        H.History(state.folder).merge({n: b["days"] for n, b in history["buckets"].items()})
    tool = BucketsTool(settings, FakeAws(), state, clock=lambda: NOW.timestamp())
    tool._stats = lambda: state.stats()["stats"]        # the kept reading: no AWS in these tests
    return tool


# ------------------------------------------------------------ the report says which buckets are empty

def shown(row: dict) -> dict:
    """{label: value} of the figures a row of a tab shows."""
    return {f["label"]: f["value"] for f in row["rich"]["figures"]}


def test_the_report_names_the_buckets_that_hold_nothing():
    got = report(zero("demo-a"), zero("demo-b"), row("demo-b", "StorageBytes", 5, "GLACIER"),
                 row("demo-c", "ObjectCount", 2), row("demo-d", "NonCurrentVersionStorageBytes", GIB),
                 row("demo-e", "IncompleteMultipartUploadStorageBytes", GIB),
                 row("demo-f", "StorageBytes", 0).replace(",0\n", ",\n"))
    assert got["buckets"] == [f"demo-{x}" for x in "abcdef"]
    assert got["empty"] == ["demo-a"]       # a value that cannot be read is not a zero


def test_a_report_read_in_part_names_no_empty_bucket(monkeypatch):
    monkeypatch.setattr(LENS, "MAX_FILES", 1)
    files = {f"{FOLDER}dt={DAY}/a.csv": (HEADER + zero("demo-a")).encode(),
             f"{FOLDER}dt={DAY}/b.csv": (HEADER + row("demo-a", "StorageBytes", GIB)).encode()}
    got = LENS.read_report(LENS.ReportReader(FakeS3(files), LOG, FOLDER))
    assert got["cut"] is True and "empty" not in got


# ------------------------------------------------------------ an account with only empty buckets

def test_only_empty_buckets_show_zero_everywhere(tmp_path):
    tool = tool_with(tmp_path, ["demo-a", "demo-b"], lens=report(zero("demo-a"), zero("demo-b")))
    doc = tool._overview()
    data, cost = doc["board"][0]["panels"][:2]
    assert (data["value"], data["unit"]) == ("0", "B") and cost["value"] == "$0"
    assert doc["head"]["fresh"]["text"].startswith("Sizes as of") and doc["head"]["check"]["tone"] == "ok"
    assert (doc["hero"]["label"], doc["hero"]["value"], doc["hero"]["unit"]) == ("Total size", 0, "B")
    # A ranked list's words for when it has no rows are never drawn beside rows.
    words = json.dumps(doc).replace('"empty": "Shown once S3 reports sizes."', "")
    assert "once S3 reports" not in words and "S3 has not reported sizes" not in words
    page, regions = tool._list(), tool._regions()
    assert [shown(r)["Size"] for r in page["rows"]] == ["0 B", "0 B"] and page["head"] == doc["head"] == regions["head"]
    tiles = {t["key"]: t for t in page["board"][0]["panels"]}
    assert tiles["size"]["value"] == "0" and tiles["cost"]["value"] == cost["value"]
    assert shown(regions["rows"][0])["Size"] == "0 B"


def test_nothing_is_written_to_the_kept_history(tmp_path):
    tool = tool_with(tmp_path, ["demo-a"], lens=report(zero("demo-a")))
    tool._overview()
    assert H.History(tool.state.folder).read() == {"buckets": {}}


# ------------------------------------------------------------ one source alone is not enough

@pytest.mark.parametrize("case", ["no report", "not listed", "holds files", "old report", "kept before this version",
                                  "region not read", "report turned off"])
def test_without_both_sources_the_size_stays_unknown(tmp_path, case):
    lens, per, settings = report(zero("demo-a")), None, S
    if case == "no report":
        lens = None
    elif case == "not listed":
        lens = report(zero("demo-other"))
    elif case == "holds files":
        lens = report(row("demo-a", "StorageBytes", GIB))
    elif case == "old report":
        lens = report(zero("demo-a"), day=(NOW - timedelta(days=OV.LENS_LATE_DAYS + 1)).date().isoformat())
    elif case == "kept before this version":
        del lens["empty"]
    elif case == "region not read":
        per = {"demo-other": dict(NOTHING)}
    else:
        from dataclasses import replace
        settings = replace(S, storage_lens_report=False)
    tool = tool_with(tmp_path, ["demo-a"], lens=lens, per_bucket=per, settings=settings)
    doc = tool._overview()
    data, cost = doc["board"][0]["panels"][:2]
    assert data.get("value") is None and "value" not in cost
    # The pill says the same as the cards: never "Sizes as of" with no size under it.
    assert doc["head"]["fresh"]["text"] == "No sizes from S3 yet · newest check shown" and doc["head"]["fresh"]["tone"] == "idle"
    assert shown(tool._list()["rows"][0])["Size"] == "not measured yet"


# ------------------------------------------------------------ beside buckets that hold something

def test_an_empty_bucket_beside_a_full_one_changes_no_total(tmp_path):
    h = hist({"demo-full": (100.0, 1.0, 0.023)})
    per = {"demo-full": {"size_gb": 219.0, "objects": 5, "region": "us-east-1"}, "demo-a": dict(NOTHING)}
    with_it = tool_with(tmp_path / "1", ["demo-a", "demo-full"], lens=report(zero("demo-a")), per_bucket=per, history=h)
    alone = tool_with(tmp_path / "2", ["demo-full"], per_bucket={"demo-full": per["demo-full"]}, history=h)
    a, b = with_it._overview(), alone._overview()
    assert [p["value"] for p in a["board"][0]["panels"][:2]] == [p["value"] for p in b["board"][0]["panels"][:2]]
    i, c = with_it._tab_inputs()
    assert c.unmeasured == [] and c.measured == {"demo-a", "demo-full"} and c.last_day == H.last_day(h)
    assert {r["key"]: shown(r)["Size"] for r in with_it._list()["rows"]} == {"demo-a": "0 B", "demo-full": "219 GB"}


def test_a_zero_never_moves_the_day_the_sizes_are_of():
    h = hist({"a": (10.0, 0.0, 0.0), "b": (20.0, 0.0, 0.0)}, n=5)
    last = H.last_day(h)
    del h["buckets"]["b"]["days"][last]                 # b's newest day is still on its way: the day before shows
    before = copy.deepcopy(h)
    got = H.with_empty(h, {"a", "b", "new"}, {"new"}, "2026-12-30")
    c = OV.counts({"buckets": [entry(n) for n in ("a", "b", "new")]}, got)
    assert c.last_day == H._shift(last, -1) and c.total_gb == 30.0 and c.measured == {"a", "b", "new"}
    assert h == before                                   # the given history is left as it was


def test_old_days_of_other_buckets_do_not_date_the_zero():
    """A deleted bucket, or this one emptied long ago, has old days: the zero is of the report's day."""
    h = hist({"gone": (10.0, 0.0, 0.0), "a": (5.0, 0.0, 0.0)}, n=3, last="2026-10-01")
    c = OV.counts({"buckets": [entry("a")]}, H.with_empty(h, {"a"}, {"a"}, DAY))
    assert c.last_day == DAY and c.total_gb == 0 and c.behind == {}


def test_zero_reads_0_b_and_0_dollars_but_a_little_never_does():
    assert OV.size_text(0.0) == "0 B" and OV.size_text(0.0001) == "under 0.01 GB"
    assert OV.money(0) == "$0" and OV.money(0.004) == "$0.00"


def test_under_a_cent_is_not_nothing(tmp_path):
    h = {"buckets": {"demo-a": {"days": {d: [0.0005, 1, 0.00002] for d in H.day_list("2026-12-16", 3)}}}}
    doc = tool_with(tmp_path, ["demo-a"], per_bucket={"demo-a": {"size_gb": 0.0005, "objects": 1}}, history=h)._overview()
    assert [p["value"] for p in doc["board"][0]["panels"][:2]] == ["under 0.01", "$0.00"]


def test_the_bucket_page_says_the_same(world):  # noqa: F811
    _two(world)
    t = {}
    size(t, "made-up-other", 5.0, days=range(1, 11))
    _watch(world, t)
    world.call("GET", "/v1/pages/overview")
    world.aws.account = None
    page = lambda: {f["label"]: f for f in world.call("GET", f"/v1/pages/buckets/{NAME}")[1]["facts"]}  # noqa: E731
    assert page()["Size"]["value"] == "not known yet"
    world.state.save_lens_report(report(zero(NAME), day=iso(1)))
    facts = page()
    assert facts["Size"]["value"] == "0 B" and facts["Size"]["details"] == f"Empty in S3's daily report of {iso(1)}"
    assert facts["Objects"]["value"] == "0 objects"
