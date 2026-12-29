"""Listings past 1,000 objects, versions or buckets: every entry once, and a plain note where a page stops at its limit.

Run on the sample stand-ins here and on Moto in the extra CI run (TW_S3_TEST_MOTO=1), as test_s3_round_trip.py.
"""

import io
import json
import math
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from botocore.client import BaseClient
from tidewater_toolkit.testing import ACCOUNT

from tidewater_s3 import files as F
from tidewater_s3.access import KEY, access_doc
from tidewater_s3.aws import AwsAccess
from tidewater_s3.check import list_buckets
from tidewater_s3.cli import main
from tidewater_s3.forgotten import LogReader
from tidewater_s3.lens import ReportReader, report_days
from tidewater_s3.recipe import TAG_MANAGED_BY, PlanRefused
from tidewater_s3.sample import FakeS3, SampleAws
from tidewater_s3.settings import Settings
from tidewater_s3.setup import _managed_buckets
from tidewater_s3.state import State
from tidewater_s3.web import BucketsTool

from test_s3_round_trip import backend  # noqa: F401  (the sample, or Moto)

BUCKET = "tw-paging-example"
NOW = datetime(2026, 12, 18, 4, 0, tzinfo=timezone.utc)


@pytest.fixture
def store(backend):
    """files: a person's sign-in; client: plain S3 calls on the same bucket; moto: which stand-in answers."""
    if backend is None:
        import boto3
        client = boto3.client("s3")
        client.create_bucket(Bucket=BUCKET)
        client.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
        files = F.FilesAccess(None, Settings())
    else:
        files = F.SampleFilesAccess(ACCOUNT, [BUCKET], NOW)
        client = files.client("s3", "us-east-1")
        files.files.files.clear()   # only what a test puts there
    return SimpleNamespace(files=files, client=client, moto=backend is None,
                           put=lambda key, body=b"x": client.put_object(Bucket=BUCKET, Key=key, Body=body))


def listing(store, *args):
    out, err = io.StringIO(), io.StringIO()
    code = main(["files", BUCKET, *args], files=store.files, out=out, err=err)
    assert code == 0, err.getvalue()
    return out.getvalue()


def pages(store, *args, limit):
    """Every page of the JSON answer, each held to its text form: the note only where there is more."""
    after, found = [], []
    while True:
        told = [*args, "--limit", str(limit), *after]
        doc = json.loads(listing(store, *told, "--json"))
        text = listing(store, *told)
        assert (f"Stopped at this page's limit (--limit {limit}" in text) == bool(doc["next"])
        assert ("add --after " in text) == bool(doc["next"])
        found.append(doc)
        assert len(found) < 50, "the listing never ends"
        if not doc["next"]:
            return found
        after = ["--after", doc["next"]]


# ------------------------------------------------------------ objects

@pytest.mark.parametrize("versions", [False, True])
@pytest.mark.parametrize("limit", [1000, 400])
def test_a_folder_past_1000_lists_every_entry_once(store, versions, limit):
    want = {f"logs/{i:04d}.txt" for i in range(800)} | {f"logs/{i:04d}/" for i in range(305)}
    for key in want:
        store.put(key + "a" if key.endswith("/") else key)
    store.put("other/not-in-this-folder.txt")
    found = pages(store, "logs", *(["--versions"] if versions else []), limit=limit)
    keys = [row["key"] for doc in found for row in doc["folders"] + doc["files"]]
    assert len(keys) == len(set(keys)) and set(keys) == want
    assert [doc["count"] for doc in found[:-1]] == [limit] * (len(found) - 1)
    assert len(found) == math.ceil(len(want) / limit)


@pytest.mark.parametrize("count, stops", [(1000, False), (1001, True)])
def test_the_note_is_there_only_when_there_is_more(store, count, stops):
    for i in range(count):
        store.put(f"{i:04d}.txt")
    text = listing(store)     # the default limit, 1,000
    assert ("Stopped at this page's limit (--limit 1000); there is more." in text) == stops
    assert ("0999.txt" in text) and ("1000.txt" not in text)


def test_one_file_with_more_versions_than_a_page(store):
    for i in range(1005):
        store.put("often.txt", str(i).encode())
    store.put("zlast.txt")
    found = pages(store, "--versions", limit=1000)
    ids = [v["version_id"] for doc in found for f in doc["files"] if f["key"] == "often.txt" for v in f["versions"]]
    assert len(ids) == len(set(ids)) == 1005
    assert [f["key"] for f in found[-1]["files"]][-1] == "zlast.txt"
    assert sum(len(f["versions"]) for f in found[0]["files"]) == 1000
    assert "(--limit 1000, which counts every version); there is more." in listing(store, "--versions")


def test_a_search_says_it_looked_at_one_page(store):
    for i in range(1001):
        store.put(f"{i:04d}.txt")
    text = listing(store, "--search", "1000")
    assert "nothing on this page matches" in text and "there is more. --search looked at this page only." in text
    mark = json.loads(listing(store, "--json"))["next"]
    last = listing(store, "--search", "1000", "--after", mark)
    assert "1000.txt" in last and "there is more" not in last


def test_a_page_with_only_the_folders_own_marker_is_not_called_empty(store):
    store.put("new/", b"")
    assert "(empty)" in listing(store, "new")
    store.put("new/a.txt")
    text = listing(store, "new", "--limit", "1")
    assert "nothing to show on this page" in text and "(empty)" not in text and "there is more." in text


def test_the_files_card_pages_and_says_where_it_stops(store, tmp_path, backend):
    for i in range(1005):
        store.put(f"logs/{i:04d}.txt")
    tool = BucketsTool(Settings(state_dir=str(tmp_path)), AwsAccess() if store.moto else SampleAws(backend), State(tmp_path))
    client, owner = store.files.client("s3", "us-east-1"), store.files.who()["account"]
    seen, query = [], {}
    for n in range(1, 8):
        page = tool._files_list(BUCKET, client, owner, "logs/", query, example=False)
        files = [r["key"] for r in page["rows"] if r["key"].endswith(".txt")]
        seen += files
        last = len(seen) == 1005
        assert ("A page stops at 200; there are more on the next page." in page["line"]) != last
        assert (page["rows"][-1]["key"] == F.NEXT_ROW) != last
        if last:
            break
        assert len(files) == 200
        query = {"after": F.list_files(client, BUCKET, owner, "logs/", limit=200, after=query.get("after", ""))["next"]}
    assert n == 6 and seen == [f"logs/{i:04d}.txt" for i in range(1005)]


def test_the_report_and_log_readers_read_past_1000(store):
    for i in range(1005):
        store.put(f"s3/example/{i:04d}")
        store.put(f"lens/dt={i:04d}/r.csv")
    got = [key for page in LogReader(store.client, BUCKET).pages("s3/example/", "s3/example/") for key, _ in page]
    assert got == [f"s3/example/{i:04d}" for i in range(1005)]
    reader = ReportReader(store.client, BUCKET, "lens/")
    assert len(report_days(reader)) == 1005


def test_the_python_example_to_copy_lists_past_1000(store, tmp_path, monkeypatch, capsys):
    """It printed the first 1,000 files and stopped without a word."""
    doc = access_doc({}, BUCKET, "us-east-1", Settings(), None)
    [example] = [c["value"] for c in doc["copies"] if c["key"] == "boto3"]
    assert "get_paginator" in example
    if not store.moto:
        return      # the example makes its own boto3 client
    for i in range(1005):
        store.put(f"{i:04d}.txt")
    store.put(KEY)
    monkeypatch.chdir(tmp_path)
    exec(compile(example, "example", "exec"), {})
    assert len(capsys.readouterr().out.splitlines()) == 1006 and (tmp_path / "local-copy").read_bytes() == b"x"


# ------------------------------------------------------------ buckets

@pytest.fixture
def many(backend, monkeypatch):
    """1,105 buckets, the last one this tool's. Moto cuts ListBuckets at MaxBuckets but gives no token or region, so
    both are added here as S3's API reference has them."""
    names = [f"tw-many-{i:04d}" for i in range(1105)]
    if backend is None:
        import boto3
        s3 = boto3.client("s3")
        original = BaseClient._make_api_call

        def call(client, operation, params):
            if operation != "ListBuckets":
                return original(client, operation, params)
            asked.append(params)
            found = sorted(original(client, operation, {})["Buckets"], key=lambda b: b["Name"])
            left = [b for b in found if b["Name"] > params.get("ContinuationToken", "")]
            page = [{**b, "BucketRegion": "us-east-1"} for b in left[:params["MaxBuckets"]]]
            return {"Buckets": page, **({"ContinuationToken": page[-1]["Name"]} if len(left) > len(page) else {})}
        monkeypatch.setattr(BaseClient, "_make_api_call", call)
        aws = AwsAccess()
    else:
        aws = SampleAws(backend)
        s3 = FakeS3(backend, "us-east-1")
        original = FakeS3.list_buckets

        def listed(self, **kw):
            asked.append(kw)
            return original(self, **kw)
        monkeypatch.setattr(FakeS3, "list_buckets", listed)
    asked = []
    for name in names:
        s3.create_bucket(Bucket=name)
    s3.put_bucket_tagging(Bucket=names[-1], Tagging={"TagSet": [
        {"Key": TAG_MANAGED_BY, "Value": Settings().managed_by}]})
    return SimpleNamespace(aws=aws, s3=s3, names=names, asked=asked)


def test_more_than_1000_buckets_are_all_listed_once(many):
    found = list_buckets(many.s3)
    assert [b["name"] for b in found] == many.names and {b["region"] for b in found} == {"us-east-1"}
    assert [a["MaxBuckets"] for a in many.asked] == [1000, 1000] and many.asked[1]["ContinuationToken"]


def test_a_bucket_on_the_second_page_is_found(many, tmp_path, monkeypatch):
    account = many.aws.account_id()
    assert _managed_buckets(Settings(), lambda service, region: many.s3, account) == [many.names[-1]]
    path = tmp_path / "settings.toml"
    path.write_text(f'regions = ["us-east-1"]\nstate_dir = "{tmp_path}"\n', encoding="utf-8")
    monkeypatch.setenv("TW_S3_SETTINGS", str(path))
    out, err = io.StringIO(), io.StringIO()
    code = main(["new", "--name", many.names[-1], "--owner", "ci", "--project", "lstest", "--environment", "dev",
                 "--sensitivity", "internal", "--retention", "365"], aws=many.aws, out=out, err=err)
    assert code == 1 and "you already have a bucket with that name" in err.getvalue(), err.getvalue()


# ------------------------------------------------------------ a page given twice never loops

class Stuck:
    """Answers every list with the same next page."""
    def __init__(self):
        self.calls = 0

    def _again(self, **page):
        self.calls += 1
        assert self.calls < 5, "the listing never ends"
        return page

    def list_buckets(self, **kw):
        return self._again(Buckets=[{"Name": "example-one"}], ContinuationToken="same")

    def list_objects_v2(self, **kw):
        return self._again(Contents=[], NextContinuationToken="same")


def test_a_bucket_page_given_twice_is_refused_in_plain_words():
    with pytest.raises(PlanRefused) as e:
        list_buckets(Stuck())
    assert e.value.problems == {"buckets": ("S3 sent the same part of the bucket list twice, so the list is not "
                                            "complete. Try again.")}
    # Setup reads no list it cannot trust, as when it may not list buckets at all.
    assert _managed_buckets(Settings(), lambda service, region: Stuck(), ACCOUNT) == []


@pytest.mark.parametrize("read", [
    lambda: ReportReader(Stuck(), BUCKET, "lens/").list("lens/"),
    lambda: list(LogReader(Stuck(), BUCKET).pages("s3/example/", "s3/example/")),
])
def test_the_other_listings_stop_on_a_page_given_twice(read):
    with pytest.raises(ValueError, match="Repeated listing page"):
        read()
