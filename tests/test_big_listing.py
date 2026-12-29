"""S3 pages and the check in an account of 5,000 buckets, and files in deep folders.
Pages answer within a time budget and make no AWS call per bucket; the
check takes every bucket's name and region from ListBuckets, never GetBucketLocation; the Files page walks deep and
wide folders, one list call a page. The made-up account of sample mode, every call counted; boto3 and the network fail
the tests. tests/test_sample_console_scale.py covers the rows, search and pop-ups at 2,000."""

from __future__ import annotations

import json
import math
import socket
import time
from collections import Counter
from datetime import datetime, timedelta, timezone

import pytest
import speed
from tidewater_s3 import files as FILES
from tidewater_s3 import months as MONTHS
from tidewater_s3 import sample as SM
from tidewater_s3 import stats as ST
from tidewater_s3.check import LIST_PAGE, check, list_buckets
from tidewater_s3.sample import ACCOUNT, Sample, SampleError
from tidewater_s3.settings import Settings
from tidewater_s3.web import BucketsTool, S3Service, openapi_doc

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
N = 5000
SMALL = 500      # the same pages in an account a tenth the size: they must grow no faster than the account (speed.py)
# Seconds on the reference machine (about 3, 1 and under 0.5 there); CI checks scaling instead (speed.py).
OVERVIEW_SECONDS, CHARTS_SECONDS, PAGE_SECONDS, FILES_SECONDS = 15.0, 6.0, 3.0, 1.0
MANY = 20        # more AWS calls than this on an account-wide page would be a call per bucket


class Counted:
    """A made-up client that counts its calls by operation."""

    def __init__(self, inner, calls):
        self._inner, self._calls = inner, calls

    def __getattr__(self, name):
        real = getattr(self._inner, name)
        if not callable(real):
            return real

        def call(*a, **k):
            self._calls[name] += 1
            return real(*a, **k)
        return call


def _account(tmp_path_factory, buckets):
    import boto3

    mp = pytest.MonkeyPatch()

    def refused(*a, **k):
        raise AssertionError("sample mode reached for AWS or the network")
    for target, name in ((boto3, "Session"), (boto3, "client"), (socket.socket, "connect"),
                         (socket, "create_connection"), (socket, "getaddrinfo")):
        mp.setattr(target, name, refused)
    calls: Counter = Counter()
    made = SM.SampleAws.client
    mp.setattr(SM.SampleAws, "client", lambda self, service, region: Counted(made(self, service, region), calls))
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path_factory.mktemp("big") / "state", buckets=buckets)
    tool = BucketsTool(sm.settings, sm.aws, sm.state, clock=lambda: NOW.timestamp())
    svc = S3Service(tool, open=True, tool_id=sm.settings.plugin_id, openapi_doc=openapi_doc())

    def get(path):
        calls.clear()
        started = time.perf_counter()
        status, doc = svc.handle("GET", path, {}, b"")
        return status, doc, time.perf_counter() - started, Counter(calls)
    return (sm, tool, get, calls), mp


@pytest.fixture(scope="module")
def big(tmp_path_factory):
    made, mp = _account(tmp_path_factory, N)
    yield made
    mp.undo()
    made[0].close()


@pytest.fixture(scope="module")
def small(tmp_path_factory):
    made, mp = _account(tmp_path_factory, SMALL)
    yield made
    mp.undo()
    made[0].close()


def listed(sm):
    """The names ListBuckets gives (directory buckets have a list of their own)."""
    return sorted(n for n in sm.aws.world.buckets if not n.endswith("--x-s3"))


# ------------------------------------------------------------ the bucket list

def test_the_stand_in_names_regions_only_when_asked_with_a_parameter(big):
    """As S3's API reference says of BucketRegion; the stand-in always gave it, which hid the calls below."""
    s3 = big[0].aws.s3("us-east-1")
    assert not any("BucketRegion" in b for b in s3.list_buckets()["Buckets"])
    page = s3.list_buckets(MaxBuckets=7)
    assert len(page["Buckets"]) == 7 and all(b["BucketRegion"] for b in page["Buckets"]) and page["ContinuationToken"]


def test_every_bucket_is_listed_once_with_its_region_in_pages(big):
    sm, _, _, calls = big
    calls.clear()
    found = list_buckets(sm.aws.s3("us-east-1"))
    assert [b["name"] for b in found] == listed(sm) and len(found) > N
    assert {b["region"] for b in found} == {"us-east-1", "eu-west-1"}
    assert calls == {"list_buckets": math.ceil(len(found) / LIST_PAGE)}


def test_an_account_that_refuses_a_list_without_pages_is_read(big):
    """Above a quota of 10,000 buckets S3 refuses ListBuckets without MaxBuckets."""
    class Strict:
        def list_buckets(self, MaxBuckets=None, **kw):
            if not MaxBuckets:
                raise SampleError("InvalidRequest", "unpaginated")
            return {"Buckets": [{"Name": "made-up-one", "BucketRegion": "eu-west-1"}]}
    assert list_buckets(Strict()) == [{"name": "made-up-one", "region": "eu-west-1"}]


# ------------------------------------------------------------ the check

def test_the_check_asks_no_bucket_for_what_a_list_gives(big):
    sm, _, _, calls = big
    calls.clear()
    result = check(sm.aws.s3, ACCOUNT, sm.settings, control_for=lambda r: sm.aws.client("s3control", r),
                   kms_for=lambda r: sm.aws.client("kms", r), scan_for=sm.aws.client)
    assert len(result.buckets) >= N and result.errors == []
    names = len(listed(sm))
    assert calls["get_bucket_location"] == 0                      # the region comes with the list
    assert calls["list_buckets"] == math.ceil(names / LIST_PAGE)
    for listing in ("list_access_points", "list_malware_protection_plans", "list_directory_buckets"):
        assert 1 <= calls[listing] <= 2 * len(sm.settings.regions), (listing, calls[listing])   # by region
    # A bucket's own settings have no list call: each is read once a bucket (its tags twice: whose it is, then with
    # the settings), and nothing else grows with the number of buckets.
    per_bucket = {op for op, n in calls.items() if n > N / 10}
    assert per_bucket == {"get_bucket_tagging", "get_public_access_block", "get_bucket_ownership_controls",
                          "get_bucket_encryption", "get_bucket_versioning", "get_bucket_lifecycle_configuration",
                          "get_bucket_policy", "get_bucket_logging", "get_bucket_cors"}
    assert all(calls[op] <= (2 if op == "get_bucket_tagging" else 1) * (names + 10) for op in per_bucket)


def test_storage_numbers_are_read_500_at_a_time_not_a_bucket_at_a_time(big):
    sm, _, _, calls = big
    buckets = [{"bucket": b["name"], "region": b["region"]} for b in list_buckets(sm.aws.s3("us-east-1"))]
    calls.clear()
    got = ST.collect(sm.aws.cloudwatch, buckets, NOW, days=2)
    assert got["errors"] == [] and len(got["per_bucket"]) == len(buckets)
    queries = Counter(b["region"] for b in buckets)
    each = len(ST.STORAGE_TYPES) + 1
    assert calls == {"get_metric_data": sum(math.ceil(n * each / ST.MAX_QUERIES) for n in queries.values())}


# ------------------------------------------------------------ the pages

PAGES = [("/v1/pages/overview", OVERVIEW_SECONDS), ("/v1/pages/overview/charts", CHARTS_SECONDS),
         *((p, PAGE_SECONDS) for p in ("/v1/status", "/v1/needs", "/v1/agents", "/v1/pages/buckets",
                                       "/v1/pages/accounts", "/v1/pages/regions", "/v1/pages/tables", "/v1/pages/tips",
                                       "/v1/pages/cleanup", "/v1/pages/request-metrics", "/v1/forms/s3_bucket"))]


@pytest.mark.parametrize("path, budget", PAGES)
def test_a_page_answers_in_time_without_a_call_per_bucket(big, path, budget):
    status, _, took, calls = big[2](path)
    assert status == 200, path
    speed.within(took, budget, path)
    assert sum(calls.values()) <= MANY, (path, calls)


@pytest.mark.parametrize("path", [p for p, _ in PAGES])
def test_a_page_grows_no_faster_than_the_account(small, big, path):
    """On any machine: ten times the buckets takes no more than about ten times as long (speed.py)."""
    def timed(made):
        def once():
            status, *_ = made[2](path)
            assert status == 200, path
        return speed.best_of(once)
    speed.scales(timed(small), timed(big), N / SMALL, path)


def test_the_buckets_page_sends_every_bucket_once(big):
    _, doc, _, calls = big[2]("/v1/pages/buckets")
    keys = [r["key"] for r in doc["rows"]]
    assert len(keys) == len(set(keys)) >= N and keys == sorted(keys) and not calls
    assert len(json.dumps(doc)) / len(keys) < 800


@pytest.mark.parametrize("card", ["", "/access", "/who", "/storage", "/export", "/access-points"])
def test_one_bucket_costs_the_same_calls_in_a_big_account(big, card):
    """Only that bucket is read: no call for its neighbours and no list of the account's buckets."""
    get = big[2]
    name = SM._name(SM.scale_specs(N)[101], ACCOUNT)
    status, _, took, calls = get(f"/v1/pages/buckets/{name}{card}")
    assert status == 200
    speed.within(took, PAGE_SECONDS, card)
    assert calls["list_buckets"] == 0 and max(calls.values(), default=0) <= 2, calls


def test_the_overview_works_out_each_metrics_months_once(big, monkeypatch):
    asked: Counter = Counter()
    real = MONTHS.rows

    def counting(doc, metric="data", per=None):
        asked[metric] += 1
        return real(doc, metric, per)
    monkeypatch.setattr(MONTHS, "rows", counting)
    assert big[2]("/v1/pages/overview")[0] == 200
    assert asked == {"data": 1, "objects": 1, "cost": 2}          # cost: the card's, and the month forecast's


def test_history_cards_are_the_same_with_and_without_kept_rows(big):
    from tidewater_s3.history import History
    doc = History(big[0].folder).read()
    doc = {**doc, "buckets": dict(list(doc["buckets"].items())[:40])}
    kept: dict = {}
    for metric in MONTHS.METRICS:
        for span in MONTHS.RANGES:
            assert MONTHS.card(doc, metric, span, kept=kept) == MONTHS.card(doc, metric, span), (metric, span)


# ------------------------------------------------------------ deep and wide folders

DEEP = [f"level-{i:02d}" for i in range(100)]                     # 900 characters of folders; S3 keys end at 1,024
ODD = "a b+c&d=é #1%"                                             # characters an address must carry whole
WIDE = 5000


@pytest.fixture
def folders(big, monkeypatch):
    """A made-up bucket with a 100-level folder, a folder of 5,000 folders and files mixed, and an odd name."""
    get = big[2]
    name = SM._name(SM.scale_specs(N)[101], ACCOUNT)
    access = FILES.SampleFilesAccess(ACCOUNT, [name], NOW)
    made = access.files.files

    def add(key):
        made[(name, key)] = [FILES._SampleVersion("v1", b"made up\n", NOW - timedelta(days=1))]
    add("/".join(DEEP) + "/bottom.csv")
    add(f"{ODD}/{ODD}/{ODD}.csv")
    for i in range(WIDE):
        add(f"deep/er/wide/part-{i:04d}/data.csv" if i % 2 else f"deep/er/wide/part-{i:04d}.csv")
    lists: Counter = Counter()
    access.files = Counted(access.files, lists)
    monkeypatch.setattr(FILES, "SampleFilesAccess", lambda *a, **k: access)

    def page(path=f"/v1/pages/buckets/{name}/files"):
        lists.clear()
        status, doc, took, _ = get(path)
        assert status == 200, path
        speed.within(took, FILES_SECONDS, path)
        del lists["lock_as"]                                       # the sample's own set-up of its locked file, no call to AWS
        assert lists == {"list_objects_v2": 1}, lists              # one list call a page, however deep or wide
        return {r["title"]: r for r in doc["rows"]}, doc
    return page, access.files, name


@pytest.mark.usefixtures("end_user_services")
def test_a_100_level_folder_opens_all_the_way_down_and_back_up(folders):
    page, _, _ = folders
    rows, _ = page()
    for level in DEEP:
        rows, doc = page(rows[level + "/"]["open"])
    assert set(rows) == {"Up one folder", "bottom.csv"} and doc["line"].count("/level-") == 100
    for level in reversed(DEEP):
        rows, _ = page(rows["Up one folder"]["open"])
        assert level + "/" in rows
    assert "Up one folder" not in rows


@pytest.mark.usefixtures("end_user_services")
def test_a_wide_deep_folder_pages_through_every_entry_once(folders):
    page, _, name = folders
    path = f"/v1/pages/buckets/{name}/files?prefix=deep/er/wide/"
    seen, pages = [], 0
    while path:
        rows, doc = page(path)
        pages += 1
        here = [r["title"] for r in doc["rows"] if r["key"] not in ("..", FILES.FIRST_ROW, FILES.NEXT_ROW)]
        assert len(here) <= 200 and "Up one folder" in rows
        seen += here
        path = rows["Next page"]["open"] if "Next page" in rows else None
    assert pages == WIDE // 200
    assert sorted(seen) == [f"part-{i:04d}/" if i % 2 else f"part-{i:04d}.csv" for i in range(WIDE)]


@pytest.mark.usefixtures("end_user_services")
def test_odd_folder_names_open_through_their_links(folders):
    page, _, _ = folders
    rows, _ = page()
    for _ in range(2):
        rows, _ = page(rows[ODD + "/"]["open"])
    assert f"{ODD}.csv" in rows
    rows, _ = page(rows["Up one folder"]["open"])
    assert ODD + "/" in rows


@pytest.mark.parametrize("versions", [False, True])
def test_the_command_lines_listing_pages_the_same_folder(folders, versions):
    _, client, name = folders
    seen, after, pages = [], "", 0
    while True:
        doc = FILES.list_files(client, name, ACCOUNT, "deep/er/wide", versions=versions, after=after)
        pages += 1
        seen += [f["name"] for f in (*doc["folders"], *doc["files"])]
        if not (after := doc["next"] or ""):
            break
    assert pages == WIDE // FILES.PAGE_MAX and len(seen) == len(set(seen)) == WIDE
