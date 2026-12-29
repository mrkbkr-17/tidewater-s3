"""A file with thousands of versions and delete markers: listed page by page, one picked and restored, what the old ones cost and
the rule that would trim them, in time and without a call for each version.

Runs on the made-up files of sample mode, whose listing pages as S3's does, and in part on Moto in the extra run
(TW_S3_TEST_MOTO=1). Offline either way.
"""

import json
import math
import shlex
import time
from collections import Counter
from datetime import datetime, timedelta, timezone

import pytest
import speed
from tidewater_toolkit.testing import ACCOUNT

from tidewater_s3 import files as F
from tidewater_s3 import old_versions as O
from tidewater_s3 import versions as V

from test_big_listing import Counted
from test_files import BUCKET
from test_s3_round_trip import backend  # noqa: F401  (the fixture: Moto, or the sample with no network)
from test_versioned_objects import KEY, ok, store, tw  # noqa: F401  (store is a fixture)

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
MANY = 20_000
FEW = 2_000
# Seconds on the reference machine; CI checks scaling instead (speed.py).
PAGE_SECONDS, WHOLE_SECONDS = 1.0, 6.0


def stamp(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def made(n, *, marker_every=5, step=timedelta(minutes=10), size=1000, key=KEY):
    """The sample's sign-in with one file of n entries, one written each step, the last at NOW; every fifth a delete marker
    (never the newest). Beside it, files whose names begin the same or come after it."""
    access = F.SampleFilesAccess(ACCOUNT, [BUCKET], NOW)
    rows = access.files.files
    rows.clear()
    body = b"x" * size
    rows[(BUCKET, key)] = [F._SampleVersion(f"id{i}", None if marker_every and i % marker_every == 2 and i < n - 1 else body,
                                            NOW - step * (n - 1 - i)) for i in range(n)]
    for other in (key + "2", key + "/inside.txt", "zz/last.txt"):
        rows[(BUCKET, other)] = [F._SampleVersion("o1", b"old", NOW - timedelta(days=3)), F._SampleVersion("o2", b"new", NOW)]
    calls = Counter()
    access.files = Counted(access.files, calls)
    return access, calls


def every_page(files, limit):
    found, after = [], []
    while True:
        doc = ok(files, "versions", BUCKET, KEY, "--limit", str(limit), *after)
        found.append(doc)
        if not doc["next"]:
            return found
        after = ["--after", doc["next"]]


# ------------------------------------------------------------ page by page

@pytest.mark.parametrize("limit", [1000, 300])
def test_every_version_is_listed_once_newest_first(store, limit):  # noqa: F811
    put = [store.put(b"x") for _ in range(1005)]
    store.put(b"other", KEY + "2")
    pages = every_page(store.files, limit)
    ids = [e["version_id"] for p in pages for e in p["entries"]]
    assert sorted(ids) == sorted(put) and ids[0] == put[-1]
    assert [p["count"] for p in pages[:-1]] == [limit] * (len(pages) - 1)
    assert [e["latest"] for p in pages for e in p["entries"]].count(True) == 1 and pages[0]["entries"][0]["latest"]
    assert [p["first_page"] for p in pages] == [True] + [False] * (len(pages) - 1)


def test_versions_and_markers_keep_their_order_over_the_pages():
    access, _ = made(2500)
    entries = [e for p in every_page(access, 700) for e in p["entries"]]
    assert [e["version_id"] for e in entries] == [f"id{i}" for i in reversed(range(2500))]
    assert sum(e["deleted"] for e in entries) == 500
    assert all((e["size"] is None) == e["deleted"] for e in entries)


def test_a_page_that_ends_with_the_file_does_not_go_on_into_the_next_one():
    access, _ = made(10)
    doc = ok(access, "versions", BUCKET, KEY, "--limit", "10")
    assert doc["count"] == 10
    if doc["next"]:          # S3 says only that its list goes on, not that it goes on with another file
        last = ok(access, "versions", BUCKET, KEY, "--limit", "10", "--after", doc["next"])
        assert last["entries"] == [] and last["next"] is None
        assert "no more: the page before was the last" in tw(access, "versions", BUCKET, KEY, "--after", doc["next"])[1]


def test_the_text_gives_commands_that_work_as_they_are():
    access, _ = made(120)
    text = tw(access, "versions", BUCKET, KEY)[1]
    line = next(x for x in text.splitlines() if x.startswith("This page is full."))
    code, more, _ = tw(access, *shlex.split(line.partition("tw-s3 ")[2]))
    assert code == 0 and "  id69  " in more and "  id70  " not in more and "To bring back" not in more
    cost = next(x for x in text.splitlines() if x.startswith("What the old ones cost"))
    code, said, _ = tw(access, *shlex.split(cost.partition("tw-s3 ")[2]))
    assert code == 0 and f"Earlier versions in s3://{BUCKET}/{KEY}" in said


def test_a_folder_listing_pages_past_a_file_with_thousands_of_versions():
    access, _ = made(3000, key="notes/a.txt")
    seen, after = {}, []
    for _ in range(9):
        doc = ok(access, "files", BUCKET, "notes", "--versions", *after)
        for f in doc["files"]:
            seen.setdefault(f["key"], []).extend(v["version_id"] for v in f["versions"])
            assert not f["deleted"]          # its state now, on every page
        if not doc["next"]:
            break
        after = ["--after", doc["next"]]
    assert len(seen["notes/a.txt"]) == len(set(seen["notes/a.txt"])) == 3000 and seen["notes/a.txt2"] == ["o2", "o1"]


@pytest.mark.parametrize("argv, words", [
    (["no-such.txt"], "S3 has no version of a file named no-such.txt"), ([KEY, "--limit", "0"], "from 1 to 1000"),
    ([KEY, "--limit", "1001"], "from 1 to 1000"), ([KEY, "--at", "yesterday"], "Give --at a day like"),
    ([KEY, "--at", "2026-02-30"], "There is no such time"), ([KEY, "--at", "2026-12-01", "--after", "id3"], "not both")])
def test_what_cannot_be_listed_is_refused_plainly(argv, words):
    access, _ = made(5)
    code, out, err = tw(access, "versions", BUCKET, *argv)
    assert code == 1 and not out and words in err


# ------------------------------------------------------------ picking one to restore

def test_the_version_of_a_time_is_found_and_restored():
    access, _ = made(5000)
    want = 1204                      # far past the first page, and not a marker
    when = NOW - timedelta(minutes=10) * (4999 - want) + timedelta(minutes=3)
    doc = ok(access, "versions", BUCKET, KEY, "--at", stamp(when))
    assert (doc["state_then"], doc["pick"], doc["count"]) == ("there", f"id{want}", 1)
    code, out, err = tw(access, *shlex.split(doc["restore_command"].partition("tw-s3 ")[2]))
    assert code == 0 and f"from version id{want}" in out, err
    assert ok(access, "versions", BUCKET, KEY, "--limit", "1")["entries"][0]["latest"]
    assert len(access.files.files[(BUCKET, KEY)]) == 5001


def test_a_time_when_the_file_was_deleted_names_the_version_before():
    access, _ = made(3000)
    when = stamp(NOW - timedelta(minutes=10) * (2999 - 502) + timedelta(minutes=1))      # id502 is a marker
    doc = ok(access, "versions", BUCKET, KEY, "--at", when)
    assert doc["state_then"] == "deleted" and [e["version_id"] for e in doc["entries"]] == ["id502", "id501"]
    text = tw(access, "versions", BUCKET, KEY, "--at", when)[1]
    assert "the file was deleted: the delete marker, and the version from before it:" in text and text.count("tw-s3 restore") == 2


def test_a_time_before_the_file_and_the_time_now():
    access, _ = made(1500)
    doc = ok(access, "versions", BUCKET, KEY, "--at", "2001-01-01")
    assert (doc["state_then"], doc["entries"], doc["pick"], doc["looked_at"]) == ("not yet", [], None, 1500)
    assert "the file was not there yet" in tw(access, "versions", BUCKET, KEY, "--at", "2001-01-01")[1]
    now = ok(access, "versions", BUCKET, KEY, "--at", stamp(NOW))
    assert now["pick"] == "id1499" and now["restore_command"] is None
    assert "nothing to bring back" in tw(access, "versions", BUCKET, KEY, "--at", stamp(NOW))[1]


def test_a_day_is_its_end_and_a_minute_is_all_of_it():
    assert V.moment("2026-12-01T14:30:20Z") == datetime(2026, 12, 1, 14, 30, 20, tzinfo=timezone.utc)
    assert V.moment("2026-12-01T14:30Z") == V.moment("2026-12-01T16:30+02:00") == datetime(2026, 12, 1, 14, 30, 59, tzinfo=timezone.utc)
    assert V.moment("2026-12-01") == datetime(2026, 12, 1, 23, 59, 59).astimezone(timezone.utc)
    assert V.moment("2026-12-01 14:30") == datetime(2026, 12, 1, 14, 30, 59).astimezone(timezone.utc)


def test_a_file_under_thousands_of_delete_markers_is_still_found():
    """Only the first thousand were looked at, so the refusal could not name the version to bring back."""
    access, _ = made(1)
    rows = access.files.files[(BUCKET, KEY)]
    rows += [F._SampleVersion(f"m{i}", None, NOW + timedelta(minutes=i)) for i in range(2500)]
    code, _, err = tw(access, "get", BUCKET, KEY)
    assert code == 1 and f"tw-s3 restore {BUCKET} {KEY} id0" in err
    assert ok(access, "versions", BUCKET, KEY, "--at", "2030-01-01")["pick"] == "id0"


def test_a_restore_on_a_paused_bucket_sees_the_version_without_an_id_on_the_last_page():
    """S3 lists it last when it is from before versioning; past the first thousand it was missed, and the copy replaced it."""
    access, _ = made(2500, marker_every=0)
    access.files.files[(BUCKET, KEY)][0].version_id = "null"
    access.files.versioning[BUCKET] = "Suspended"
    code, _, err = tw(access, "restore", BUCKET, KEY, "id7")
    assert code == 1 and "would replace its version without an ID" in err and "Nothing was changed" in err
    assert len(access.files.files[(BUCKET, KEY)]) == 2500


def test_a_list_that_does_not_say_where_it_goes_on_is_not_taken_as_whole():
    class Lost:
        def list_object_versions(self, **kw):
            return {"IsTruncated": True, "Versions": [{"Key": KEY, "VersionId": "a", "IsLatest": True, "LastModified": NOW, "Size": 1}]}
    with pytest.raises(F.FilesRefused, match="not whole"):
        list(F.every_version(Lost(), BUCKET, ACCOUNT, KEY))
    assert F.kept_without_id(Lost(), BUCKET, ACCOUNT, KEY) is None


# ------------------------------------------------------------ what they cost, and the rule

def test_the_cost_of_one_file_counts_that_file_only():
    access, _ = made(3000, size=2_000_000)
    doc = ok(access, "old-versions", BUCKET, "--file", KEY, "--days", "7")
    assert (doc["file"], doc["prefix"], doc["file_count"], doc["delete_marker_count"]) == (KEY, "", 1, 600)
    assert doc["count"] == 3000 - 600 - 1 and doc["bytes"] == doc["count"] * 2_000_000
    assert doc["monthly_cost"] == pytest.approx(doc["bytes"] / 1024 ** 3 * 0.023, rel=1e-3)
    assert {r["key"] for r in doc["old_versions"]} == {KEY} and doc["old_versions"][0]["version_id"] == "id0"
    text = tw(access, "old-versions", BUCKET, "--file", KEY, "--days", "7")[1]
    assert "Together: 2,399 earlier versions" in text and "Also 600 delete markers." in text
    assert "earlier versions are removed after 7 days" in text and "these numbers are for this file only" in text
    assert f"tw-s3 storage {BUCKET} --old-version-days 7" in text and "Nothing was changed." in text


def test_a_mistyped_file_is_not_said_to_cost_nothing():
    access, _ = made(5)
    code, out, err = tw(access, "old-versions", BUCKET, "--file", "notes/typo.txt")
    assert code == 1 and not out and "S3 has no version of a file named notes/typo.txt" in err
    assert "Give a folder or --file, not both." in tw(access, "old-versions", BUCKET, "notes/", "--file", KEY)[2]


# ------------------------------------------------------------ in time, and without a call for each version

@pytest.fixture(scope="module")
def big():
    return made(MANY)


@pytest.fixture(scope="module")
def small():
    return made(FEW)


def timed(world, *argv):
    access, calls = world
    calls.clear()
    started = time.perf_counter()
    code, out, err = tw(access, *argv)
    took = time.perf_counter() - started
    assert code == 0, err
    return out, took, Counter(calls)


@pytest.mark.parametrize("after", [[], ["--after", f"id{MANY // 2}"]], ids=["first", "middle"])
@pytest.mark.parametrize("limit", ["50", "1000"])
def test_a_page_is_one_call_and_answers_in_time(big, limit, after):
    out, took, calls = timed(big, "versions", BUCKET, KEY, "--limit", limit, *after, "--json")
    assert json.loads(out)["count"] == int(limit)
    assert calls["list_object_versions"] == 1 and sum(calls.values()) <= 3, calls
    speed.within(took, PAGE_SECONDS, (limit, after))


def test_a_page_of_the_folder_is_at_most_two_calls(big):
    _, took, calls = timed(big, "files", BUCKET, "notes", "--versions", "--after", f"{KEY}\nid{MANY // 2}")
    assert calls["list_object_versions"] == 2 and calls["head_object"] == 0, calls      # the second: what the file is now
    speed.within(took, PAGE_SECONDS)


def test_finding_a_time_and_the_cost_take_a_call_for_each_thousand(big):
    _, took, calls = timed(big, "versions", BUCKET, KEY, "--at", "2001-01-01")
    pages = math.ceil(MANY / 1000) + 1      # one more, as S3 does not say that only another file follows a full last page
    assert calls["list_object_versions"] <= pages and calls["head_object"] == 0, calls
    speed.within(took, WHOLE_SECONDS, "at")
    _, took, calls = timed(big, "old-versions", BUCKET, "--file", KEY)
    assert calls["list_object_versions"] <= pages and calls["head_object"] == 0, calls
    speed.within(took, WHOLE_SECONDS, "cost")


@pytest.mark.parametrize("argv", [["versions", BUCKET, KEY, "--at", "2001-01-01"], ["old-versions", BUCKET, "--file", KEY]],
                         ids=["at", "cost"])
def test_time_grows_no_faster_than_the_versions(small, big, argv):
    speed.scales(speed.best_of(lambda: timed(small, *argv)), speed.best_of(lambda: timed(big, *argv)), MANY / FEW, argv[0])
