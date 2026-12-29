"""The sample console with 2,000 more made-up buckets:
Overview, Buckets and Files stay fast and page correctly. The console searches, filters and pages a list in the
browser over every row the tool sent (contract section 4, "Search and filters": "a tool with thousands of rows
should still send them all"), so the Buckets list must send each bucket once with the words and facets search and
the chips need; the Files page pages as S3 does (at most 200 rows, a Next page and a First page). Made-up data only;
boto3 and the network fail the tests."""

from __future__ import annotations

import json
import socket
import time
import unicodedata
from collections import Counter
from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlsplit

import pytest
import speed
from tidewater_s3 import files as FILES
from tidewater_s3 import history as H
from tidewater_s3 import sample as SM
from tidewater_s3.sample import ACCOUNT, SAMPLE_DIRECTORY_USERS, SAMPLE_GROUPS, SAMPLE_PEOPLE, SCALE_FILES, Sample, scale_specs
from tidewater_s3.settings import Settings
from tidewater_s3.web import BucketsTool, S3Service, openapi_doc
from tidewater_toolkit.serve import HttpError

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
N = 2000
SPECS = scale_specs(N)
NAMES = [SM._name(s, ACCOUNT) for s in SPECS]
BY_NAME = dict(zip(NAMES, SPECS))
BIG = [n for n, s in BY_NAME.items() if s["profile"].get("files")]
SMALL = 200      # the same pages in an account a tenth the size: they must grow no faster than the account (speed.py)
# Seconds on the reference machine (about 1 s, 0.02 s and 0.3 s there); CI checks scaling instead (speed.py).
OVERVIEW_SECONDS, LIST_SECONDS, CHARTS_SECONDS, FILES_SECONDS = 6.0, 1.0, 3.0, 0.5


def _world(tmp_path_factory, buckets):
    import boto3

    mp = pytest.MonkeyPatch()

    def refused(*a, **k):
        raise AssertionError("sample mode reached for AWS or the network")
    for target, name in ((boto3, "Session"), (boto3, "client"), (socket.socket, "connect"),
                         (socket, "create_connection"), (socket, "getaddrinfo")):
        mp.setattr(target, name, refused)
    started = time.perf_counter()
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path_factory.mktemp("scale") / "state", buckets=buckets)
    sm.started_in = time.perf_counter() - started
    tool = BucketsTool(sm.settings, sm.aws, sm.state, clock=lambda: NOW.timestamp())
    svc = S3Service(tool, open=True, tool_id=sm.settings.plugin_id, openapi_doc=openapi_doc())
    return (sm, tool, svc), mp


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    made, mp = _world(tmp_path_factory, N)
    yield made
    mp.undo()
    made[0].close()


@pytest.fixture(scope="module")
def small_world(tmp_path_factory):
    made, mp = _world(tmp_path_factory, SMALL)
    yield made
    mp.undo()
    made[0].close()


def timed(fn, *a):
    started = time.perf_counter()
    out = fn(*a)
    return out, time.perf_counter() - started


@pytest.fixture(scope="module")
def buckets(world):
    _, tool, _ = world
    doc, took = timed(tool.page, "buckets", {}, None)
    doc["took"] = took
    return doc


@pytest.fixture(scope="module")
def overview(world):
    _, tool, _ = world
    doc, took = timed(tool.page, "overview", {}, None)
    doc["took"] = took
    return doc


def panel(board, key):
    return next(p for r in board for p in r["panels"] if p.get("key") == key)


# ------------------------------------------------------------ the made-up buckets themselves

def test_2000_more_buckets_are_made_up_the_same_every_time():
    assert scale_specs(N) == SPECS and len(set(NAMES)) == N
    assert len({s["code"] for s in SPECS}) == N
    assert {s["owner"] for s in SPECS} == {*SAMPLE_PEOPLE, *SAMPLE_GROUPS}
    assert len({s.get("project") for s in SPECS} - {None}) == 20
    assert Counter(s["region"] for s in SPECS) == {"us-east-1": 1000, "eu-west-1": 1000}
    assert set(Counter(s["environment"] for s in SPECS)) == {"dev", "qa", "prod"}
    assert len(BIG) == N // 50 and all(BY_NAME[n]["profile"]["files"] == SCALE_FILES for n in BIG)
    sizes = [s["profile"]["sizes"]["StandardStorage"] for s in SPECS if s["profile"]["sizes"]]
    assert len(SPECS) - len(sizes) == len(range(5, N, 37))           # empty ones, for the Clean up tab
    assert 0.4 <= min(sizes) < 1 and 200 < max(sizes) <= 250.4


@pytest.mark.parametrize("bad", [-1, SM.SCALE_MAX + 1, True, "2000", 2.5])
def test_a_number_out_of_range_is_refused_before_any_folder_is_made(bad, tmp_path):
    with pytest.raises(ValueError, match="0 to 5,000"):
        scale_specs(bad)
    with pytest.raises(ValueError, match="0 to 5,000"):
        Sample(Settings(), now=lambda: NOW, folder=tmp_path / "state", buckets=bad)
    assert not (tmp_path / "state").exists()


def test_every_made_up_bucket_is_made_by_the_tools_own_plan_and_checked(world):
    sm, _, _ = world
    assert sm.aws.world.seed_errors == []
    last = sm.state.last_check()["result"]
    found = {b["bucket"]: b for b in last["buckets"]}
    assert set(NAMES) <= set(found) and len(found) == N + 10       # nine of the usual sample and its Express bucket
    assert Counter(found[n]["status"] for n in NAMES) == {"ok": N}
    assert len(sm.aws.world.buckets) == N + 14                       # with two unmanaged and two log buckets
    assert sm.started_in < 60


def test_the_usual_sample_is_unchanged_without_the_option(tmp_path):
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path / "state")
    assert sm.aws.world.scale == [] and len(sm.aws.world.buckets) == 14


# ------------------------------------------------------------ Buckets: every row once, as the console needs

def fold(text: str) -> str:
    """Any case, accents typed or not (contract section 4, Search)."""
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c)).casefold()


def haystack(r: dict) -> str:
    tags = r.get("tags") or {}
    parts = [r.get("title"), r.get("status"), r.get("line"), r.get("details"), r.get("side"),
             (r.get("flag") or {}).get("label"), r.get("words"), r.get("key"), *(r.get("facets") or {}).values(),
             *tags.keys(), *tags.values(), *(f"{k}={v}" for k, v in tags.items())]
    return fold(" ".join(str(p) for p in parts if p))


def console_find(rows: list[dict], q: str = "", **picks: str | list[str]) -> list[str]:
    words = fold(q).split()
    out = []
    for r in rows:
        h = haystack(r)
        if all(w in h for w in words) and all(
                (r["status"] if k == "status" else r["facets"].get(k)) in ([v] if isinstance(v, str) else v)
                for k, v in picks.items()):
            out.append(r["key"])
    return out


def test_buckets_sends_every_bucket_once_by_name(buckets):
    rows = buckets["rows"]
    keys = [r["key"] for r in rows]
    assert len(keys) == len(set(keys)) == N + 10 and set(NAMES) <= set(keys)
    assert keys == sorted(keys)
    assert all(r["open"] == f"/v1/pages/buckets/{r['key']}" for r in rows)
    assert buckets["noun"] == {"one": "bucket", "many": "buckets"}
    assert buckets["example"] is True


def test_buckets_rows_carry_what_search_and_the_chips_need(buckets):
    rows = {r["key"]: r for r in buckets["rows"]}
    # Who is in the made-up Identity Center is shown with their sign-in name.
    people = {**SAMPLE_GROUPS, **{tag: f"{name} ({name.lower().replace(' ', '.')})" if name in SAMPLE_DIRECTORY_USERS else name
                                  for tag, name in SAMPLE_PEOPLE.items()}}
    for name in NAMES:
        r, s = rows[name], BY_NAME[name]
        assert r["facets"]["region"] == s["region"] and r["facets"]["environment"] == s["environment"]
        assert r["facets"]["owner"] == people[s["owner"]]
        assert r["line"] == s["description"] and r["rich"]["facets"] == ["owner", "environment", "region"] and r["tone"] == "ok"
    envs = next(f for f in buckets["filters"] if f["key"] == "environment")
    assert envs["values"] == ["dev", "qa", "prod"]


@pytest.mark.parametrize("q, picks, expected", [
    ("atlas", {}, lambda s: s.get("project") == "atlas" or "Atlas" in s["description"]),
    ("tundra", {"environment": "prod"}, lambda s: s.get("project") == "tundra" and s["environment"] == "prod"),
    ("harbor uploads", {}, lambda s: "Harbor uploads" in s["description"]),
    ("", {"owner": "Legal", "region": "eu-west-1"}, lambda s: s["owner"] == "legal" and s["region"] == "eu-west-1"),
    ("part 1999", {}, lambda s: s["description"].endswith("part 1999")),
    ("", {"environment": ["dev", "qa"], "owner": "Ana Ruiz (ana.ruiz)"},
     lambda s: s["environment"] in ("dev", "qa") and s["owner"] == "ana-ruiz"),
    ("confidential", {"region": "us-east-1"}, lambda s: s["sensitivity"] == "confidential" and s["region"] == "us-east-1"),
])
def test_search_and_chips_find_exactly_the_right_buckets(buckets, q, picks, expected):
    found = set(console_find(buckets["rows"], q, **picks)) & set(NAMES)
    want = {n for n, s in BY_NAME.items() if expected(s)}
    assert want and found == want


def test_buckets_list_is_fast_and_its_size_is_known(buckets):
    speed.within(buckets["took"], LIST_SECONDS, "buckets")
    size = len(json.dumps({k: v for k, v in buckets.items() if k != "took"}))
    assert size / len(buckets["rows"]) < 800          # about 580 bytes a row: 1.2 MB for 2,010 buckets


# ------------------------------------------------------------ Overview

def test_overview_counts_every_bucket_and_answers_in_time(overview):
    speed.within(overview["took"], OVERVIEW_SECONDS, "overview")
    assert overview["line"].startswith(f"{N + 10:,} buckets in this AWS account. Checked ")
    assert overview["example"] is True


def test_overview_pop_ups_are_cut_and_say_how_many_more(overview):
    from tidewater_s3 import overview_d as D
    longest: dict[str, int] = {}

    def walk(x, where):
        if isinstance(x, dict):
            for k, v in x.items():
                if k in ("rows", "items", "cards") and isinstance(v, list):
                    longest[where + "." + k] = max(longest.get(where + "." + k, 0), len(v))
                walk(v, where + "." + str(x.get("key", k)))
        elif isinstance(x, list):
            for v in x:
                walk(v, where)
    walk(overview["board"], "board")
    assert max(longest.values()) == D.ROWS_SHOWN, longest      # the growth, forgotten and exposure pop-ups
    assert [k for k, n in longest.items() if n == D.ROWS_SHOWN]
    assert "more" in json.dumps(overview["board"])
    hist = panel(overview["board"], "history")
    assert len(hist["views"]) == 12
    assert len(json.dumps(overview)) < 1_000_000


def test_overview_folds_each_buckets_days_once(world, monkeypatch):
    _, tool, _ = world
    calls = Counter()
    real = H.fold

    def counting(days):
        calls["fold"] += 1
        return real(days)
    monkeypatch.setattr(H, "fold", counting)
    tool.page("overview", {}, None)
    kept = len(H.History(world[0].folder).read()["buckets"])
    assert calls["fold"] == kept, (calls, kept)


def test_charts_over_time_answer_in_time(world):
    _, tool, _ = world
    doc, took = timed(tool.page, "overview/charts", {}, None)
    speed.within(took, CHARTS_SECONDS, "overview/charts")
    assert doc["example"] is True


@pytest.mark.parametrize("key", ["regions", "tips", "cleanup", "request-metrics", "accounts"])
def test_the_other_tabs_answer_in_time(world, key):
    _, tool, _ = world
    _, took = timed(tool.page, key, {}, None)
    speed.within(took, LIST_SECONDS, key)


@pytest.mark.parametrize("key", ["buckets", "overview", "overview/charts", "regions", "tips", "cleanup",
                                 "request-metrics", "accounts"])
def test_a_tab_grows_no_faster_than_the_account(small_world, world, key):
    """On any machine: ten times the buckets takes no more than about ten times as long (speed.py)."""
    took = [speed.best_of(lambda: made[1].page(key, {}, None)) for made in (small_world, world)]
    speed.scales(*took, N / SMALL, key)


def test_ways_to_save_shows_the_largest_50_and_one_line_for_the_rest(world):
    from tidewater_s3 import tips as TIPS
    from tidewater_s3.web import TIPS_SHOWN
    sm, tool, _ = world
    found = TIPS.tips(sm.state.stats()["stats"], sm.state.last_check()["result"], sm.settings, sm.state.metrics_on())
    assert len(found) > 500
    doc = tool.page("tips", {}, None)
    facts = doc["facts"]
    assert len(facts) == TIPS_SHOWN + 1
    savings = [t["saving"] for t in found]
    assert savings == sorted(savings, reverse=True)
    assert [f["label"] for f in facts[:TIPS_SHOWN]] == [f"{t['bucket']}: {t['title']}" for t in found[:TIPS_SHOWN]]
    rest = found[TIPS_SHOWN:]
    assert facts[-1]["label"] == f"{len(rest):,} more ways to save"
    assert facts[-1]["value"] == f"${TIPS.total(rest):,.0f} a month" and "tw-s3 tips" in facts[-1]["details"]
    assert doc["status"] == f"Up to ${TIPS.total(found):,.0f} a month"
    assert len(json.dumps(doc)) < 50_000


def test_the_usual_sample_lists_every_tip(tmp_path):
    from tidewater_s3.web import TIPS_SHOWN
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path / "state")
    facts = BucketsTool(sm.settings, sm.aws, sm.state, clock=lambda: NOW.timestamp()).page("tips", {}, None)["facts"]
    assert len(facts) < TIPS_SHOWN and not any("more ways to save" in f["label"] for f in facts)


# ------------------------------------------------------------ Files: pages as S3 does

def files_page(tool, name, **query):
    return tool.page(f"buckets/{name}/files", query, None)


def follow(url: str) -> dict:
    return dict(parse_qsl(urlsplit(url).query, keep_blank_values=True))


@pytest.mark.usefixtures("end_user_services")
def test_a_big_folder_pages_200_at_a_time_and_every_file_is_seen_once(world):
    _, tool, _ = world
    name = BIG[7]
    root = files_page(tool, name)
    # notes/ holds only a deleted file (a delete marker), so it is not listed, as in S3.
    assert [r["title"] for r in root["rows"]] == ["images/", "logs/", "reports/", "README.txt"]
    page, seen, pages = files_page(tool, name, prefix="logs/"), [], 0
    while True:
        pages += 1
        rows = page["rows"]
        assert rows[0]["key"] == ".." and rows[0]["open"] == f"/v1/pages/buckets/{name}/files?prefix=logs/"[:-len("logs/")]
        files = [r for r in rows if r["status"] not in ("folder", "more")]
        assert len(files) <= 200
        assert (rows[1]["key"] == FILES.FIRST_ROW) == (pages > 1)
        seen += [r["key"] for r in files]
        nxt = [r for r in rows if r["key"] == FILES.NEXT_ROW]
        more = " A page stops at 200; there are more on the next page." if nxt else ""
        assert page["line"].endswith(f" on this page.{more} Download, upload and share links: tw-s3 get, put and link "
                                     "on your own sign-in.")
        if not nxt:
            break
        assert rows[-1]["key"] == FILES.NEXT_ROW and len(files) == 200
        page = files_page(tool, name, **follow(nxt[0]["open"]))
    assert pages == 3
    assert seen == [f"logs/event-{j:04d}.json" for j in range(SCALE_FILES)]


@pytest.mark.usefixtures("end_user_services")
def test_first_page_goes_back_to_the_start(world):
    _, tool, _ = world
    name = BIG[0]
    first = files_page(tool, name, prefix="logs/")
    second = files_page(tool, name, **follow(first["rows"][-1]["open"]))
    back = next(r for r in second["rows"] if r["key"] == FILES.FIRST_ROW)
    assert files_page(tool, name, **follow(back["open"]))["rows"] == first["rows"]


@pytest.mark.usefixtures("end_user_services")
def test_a_small_bucket_has_one_page(world):
    _, tool, _ = world
    small = next(n for n in NAMES if n not in BIG)
    page = files_page(tool, small, prefix="reports/")
    assert [r["key"] for r in page["rows"]] == ["..", "reports/archive/", "reports/2026-11.csv", "reports/2026-12.csv"]
    assert not any(r["key"] in (FILES.NEXT_ROW, FILES.FIRST_ROW) for r in page["rows"])


@pytest.mark.usefixtures("end_user_services")
def test_an_old_or_edited_next_page_address_says_so(world):
    _, tool, _ = world
    with pytest.raises(HttpError) as e:
        files_page(tool, BIG[0], prefix="logs/", after="not-a-mark")
    assert e.value.status == 400 and "open the folder again" in str(e.value)


@pytest.mark.usefixtures("end_user_services")
def test_the_files_page_is_fast_on_a_big_folder(world):
    _, tool, _ = world
    _, took = timed(lambda: files_page(tool, BIG[3], prefix="logs/"))
    speed.within(took, FILES_SECONDS, "files")


@pytest.mark.usefixtures("end_user_services")
def test_next_page_links_work_through_the_service(world):
    _, _, svc = world
    status, first = svc.handle("GET", f"/v1/pages/buckets/{BIG[1]}/files?prefix=logs/", {}, b"")
    assert status == 200
    status, second = svc.handle("GET", first["rows"][-1]["open"], {}, b"")
    assert status == 200 and second["rows"][2]["key"] == "logs/event-0200.json"


@pytest.mark.parametrize("versions", [False, True])
def test_made_up_listing_keeps_s3s_page_limits(versions):
    client = FILES.SampleFiles(["b"], NOW, {"b": SCALE_FILES})
    seen, after, pages = [], "", 0
    while True:
        doc = FILES.list_files(client, "b", ACCOUNT, "logs/", versions=versions, limit=100, after=after)
        pages += 1
        assert doc["count"] <= 100
        seen += [f["key"] for f in doc["files"]]
        if not doc["next"]:
            break
        after = doc["next"]
    assert pages == 5 and seen == [f"logs/event-{j:04d}.json" for j in range(SCALE_FILES)]


def test_tw_s3_files_pages_the_same_on_the_command_line():
    files = FILES.SampleFilesAccess(ACCOUNT, ["b"], NOW, {"b": SCALE_FILES})
    doc = FILES.list_files(files.client("s3", "us-east-1"), "b", ACCOUNT, "logs/", limit=200)
    assert doc["count"] == 200 and doc["next"] == "made-up-next:logs/event-0199.json"


# ------------------------------------------------------------ tw-s3 serve --sample-buckets

def run_serve(tmp_path, *args):
    import io

    from tidewater_s3 import cli
    out, err = io.StringIO(), io.StringIO()
    settings = tmp_path / "settings.toml"
    settings.write_text("")
    code = cli.main(["serve", "--open", "--port", "0", "--settings", str(settings), *args], out=out, err=err)
    return code, out.getvalue() + err.getvalue()


def test_sample_buckets_needs_the_sample(tmp_path, monkeypatch):
    monkeypatch.setenv("TW_S3_SAMPLE", "false")
    code, said = run_serve(tmp_path, "--sample-buckets", "10")
    assert code != 0 and "add --sample" in said


def test_sample_buckets_over_the_most_is_refused(tmp_path):
    code, said = run_serve(tmp_path, "--sample", "--sample-buckets", "5001")
    assert code != 0 and "0 to 5000" in said
