"""Empty files, folder markers (empty files whose name ends in a slash) and folders with nothing in them: listed, counted and
planned as S3 has them.

Runs on the made-up files of sample mode, and on Moto in the extra run (TW_S3_TEST_MOTO=1). Offline either way."""

from datetime import date, datetime, timedelta, timezone

import pytest

from tidewater_s3 import files as F
from tidewater_s3 import many as M
from tidewater_s3 import next_days as N
from tidewater_s3 import old_versions as O
from tidewater_s3 import stats as ST
from tidewater_s3.backups import cost_note
from tidewater_s3.change import emptiness
from tidewater_s3.settings import Settings
from tidewater_s3.state import State
from tidewater_s3.web import BucketsTool

from test_delete_many import BUCKET, place  # noqa: F401  (the fixture: one bucket, files put in and commands run)
from test_next_days import GB, TODAY, count, days, expire, move, old, plan, v
from test_s3_round_trip import backend  # noqa: F401  (Moto, or the sample with no network)


def files(place, *argv):  # noqa: F811
    code, doc = place.json("files", BUCKET, *argv)
    assert code == 0, doc
    return doc


def text(place, *argv):  # noqa: F811
    code, out, err = place.run("files", BUCKET, *argv)
    assert code == 0, err
    return out


# ------------------------------------------------------------ listing

def test_a_marker_is_the_folder_and_not_a_file_in_it(place):  # noqa: F811
    place.put("in/", "in/deep/", "in/empty.txt", body=b"")
    place.put("in/a.txt")
    top = files(place)
    assert ([f["key"] for f in top["folders"]], top["files"], top["folder_marker"], top["count"]) == (["in/"], [], None, 1)
    doc = files(place, "in")
    assert [f["key"] for f in doc["folders"]] == ["in/deep/"]
    assert [(f["key"], f["size"]) for f in doc["files"]] == [("in/a.txt", 1), ("in/empty.txt", 0)]
    assert doc["count"] == 3 and (doc["folder_marker"]["key"], doc["folder_marker"]["size"]) == ("in/", 0)
    assert "0 bytes" in text(place, "in") and F.OWN_NAME not in text(place, "in")


def test_a_folder_with_only_its_marker_is_empty(place):  # noqa: F811
    place.put("new/", body=b"")
    assert "(empty)" in text(place, "new")
    doc = files(place, "new")
    assert (doc["folders"], doc["files"], doc["count"], doc["up"]) == ([], [], 0, "")
    assert files(place, "nothing")["folder_marker"] is None      # no such folder: nothing at all has that name


def test_a_page_of_one_holds_the_marker_then_the_files(place):  # noqa: F811
    place.put("in/", body=b"")
    place.put("in/a.txt", "in/b.txt")
    for flags in ([], ["--versions"]):
        seen, after, markers = [], None, 0
        while after != "":
            doc = files(place, "in", "--limit", "1", *flags, *(["--after", after] if after else []))
            seen += [f["key"] for f in doc["files"]]
            markers += doc["folder_marker"] is not None
            after = doc["next"] or ""
        assert (seen, markers) == (["in/a.txt", "in/b.txt"], 1)


def test_a_search_leaves_the_marker_out(place):  # noqa: F811
    place.put("in/", body=b"")
    place.put("in/a.txt")
    doc = files(place, "in", "--search", "a")
    assert [f["key"] for f in doc["files"]] == ["in/a.txt"] and doc["folder_marker"] is None


def test_a_file_with_content_and_a_folders_name_is_not_hidden(place, tmp_path):  # noqa: F811
    place.put("in/", body=b"not empty")
    out = text(place, "in")
    assert F.OWN_NAME in out and "9 bytes" in out and "(empty)" not in out
    code, out, err = place.run("get", BUCKET, "in/", str(tmp_path / "kept"))
    assert code == 0 and (tmp_path / "kept").read_bytes() == b"not empty"


def test_get_refuses_a_marker_and_leaves_no_file(place, tmp_path):  # noqa: F811
    place.put("in/", body=b"")
    for dest in ([], [str(tmp_path)], [str(tmp_path / "kept")]):
        code, out, err = place.run("get", BUCKET, "in/", *dest)
        assert code == 1 and "is a folder, not a file" in err + out
    assert not (tmp_path / "kept").exists()


def test_an_empty_file_goes_up_and_comes_down(place, tmp_path):  # noqa: F811
    (tmp_path / "none.txt").write_bytes(b"")
    assert place.run("put", BUCKET, str(tmp_path / "none.txt"), "in/")[0] == 0
    code, doc = place.json("get", BUCKET, "in/none.txt", str(tmp_path / "back.txt"))
    assert code == 0 and doc["bytes"] == 0 and (tmp_path / "back.txt").read_bytes() == b""


def test_the_files_card(place, tmp_path):  # noqa: F811
    tool = BucketsTool(Settings(state_dir=str(tmp_path)), None, State(tmp_path))
    client = place.files.client("s3", "us-east-1")

    def card():
        page = tool._files_list(BUCKET, client, place.files.who()["account"], "in/", {}, example=False)
        return page, str(page)
    place.put("in/", body=b"")
    assert "This folder is empty." in card()[1] and F.OWN_NAME not in card()[1]
    place.put("in/", body=b"not empty")
    assert "This folder is empty." not in card()[1] and F.OWN_NAME in card()[1]


# ------------------------------------------------------------ deleting and bringing back

def test_deleting_a_marker_says_the_files_stay_and_it_comes_back(place):  # noqa: F811
    [version] = place.put("in/", body=b"")
    place.put("in/a.txt")
    code, out, err = place.run("rm", BUCKET, "in/", typed="in/\n")
    assert code == 0 and F.MARKER_ONLY in out and "Files in the folder stay." in out
    assert place.there() == {"in/a.txt"}
    look = f"tw-s3 versions {BUCKET} in/"
    assert F.look_command(BUCKET, "in/") == look and look in out
    listed = text(place, "in", "--versions")
    assert F.OWN_NAME in listed and version in listed and "deleted (restore an older version" in listed
    assert place.run("restore", BUCKET, "in/", version)[0] == 0
    assert place.there() == {"in/", "in/a.txt"}


def test_deleting_a_folder_without_a_marker_names_the_option(place):  # noqa: F811
    place.put("in/a.txt")
    code, out, err = place.run("rm", BUCKET, "in/", "--confirm", "in/")
    assert code == 1 and "add --folder" in out + err and place.there() == {"in/a.txt"}


def test_a_whole_folder_counts_its_markers_and_brings_them_back(place):  # noqa: F811
    place.put("in/", "in/deep/", "in/empty.txt", body=b"")
    place.put("in/a.txt")
    code, out, err = place.run("rm", BUCKET, "in", "--folder", typed="in\n")
    assert code == 0, err
    assert "4 files (2 are folder markers, empty files that only make a folder show), 1 byte" in out
    assert "Of 4 files in the folder, 2 are folder markers" in out
    assert place.there() == set()
    if hasattr(place.raw, "files"):      # Moto goes on showing a folder whose files are all deleted; S3 does not
        assert "(empty)" in text(place)
    code, doc = place.json("restore", BUCKET, "--deleted", place.notes()[-1].name)
    assert (code, doc["restored_count"]) == (0, 4) and place.there() == {"in/", "in/deep/", "in/empty.txt", "in/a.txt"}


def test_a_folder_of_one_marker(place):  # noqa: F811
    place.put("in/", body=b"")
    code, doc = place.rm()
    assert code == 0 and (doc["file_count"], doc["folder_marker_count"], doc["bytes"]) == (1, 1, 0)


def test_the_words_for_markers():
    assert M.marker_words(0) == ""
    assert M.marker_words(1) == "1 is a folder marker, an empty file that only makes a folder show"
    assert F.is_marker("a/", 0) and not F.is_marker("a/", 1) and not F.is_marker("a", 0)


def test_a_bucket_with_only_a_marker_is_not_empty_for_s3(place):  # noqa: F811
    owner = place.files.who()["account"]
    assert "objects" not in (emptiness(place.raw, BUCKET, owner) or "")      # the sample has an unfinished upload in it
    place.put("in/", body=b"")
    assert "objects" in emptiness(place.raw, BUCKET, owner)


def test_old_versions_of_a_marker_are_counted_at_no_cost(place):  # noqa: F811
    place.put("in/", body=b"")
    look = lambda: O.look(place.files.client("s3", "us-east-1"), BUCKET, place.files.who()["account"], "us-east-1", "in", days=30)  # noqa: E731
    assert look()["count"] == 0
    place.put("in/", body=b"")
    doc = look()
    assert (doc["count"], doc["bytes"], doc["monthly_cost"]) == (1, 0, 0)


# ------------------------------------------------------------ plans

def test_the_count_names_markers_that_expire():
    lines = count(plan(expire(30, "in/")), v("in/", 100, 0), v("in/a", 100), v("in/empty", 100, 0), v("out/", 100, 0))
    assert lines[0] == "In the next 30 days: 3 files (1.0 GB) expire."
    assert any(x.startswith("1 file of those that expire is a folder marker: an empty folder no longer shows") for x in lines)
    assert not any("folder marker" in x for x in count(plan(expire(30)), v("in/empty", 100, 0)))
    gone = count(plan(old(30)), v("in/", 100, 0), v("in/", 200, 0, latest=False))
    assert "1 earlier version (0 bytes) is removed" in gone[0] and not any("folder marker" in x for x in gone)


def test_empty_files_never_move():
    assert "nothing that is in the bucket now moves" in count(plan(move(("STANDARD_IA", 30))), v("in/", 100, 0), v("e", 100, 0))[0]


def test_limits_with_only_empty_files():
    [line, *_] = N.limits(plan(expire(9)), days(0, 0, objects=3), None, TODAY)
    assert line.startswith("In the next 30 days at most 3 files in the whole bucket, with nothing in them (0 bytes), expire, after 9 days.")
    [line, *_] = N.limits(plan(expire(9, "in/")), days(0, 0, objects=1), None, TODAY)
    assert "at most 1 file in in/, with nothing in it (0 bytes), expires" in line and "the folder's own is not known" in line
    assert "nothing is there to" in N.limits(plan(expire(9)), days(0, 0, objects=0), None, TODAY)[0]


# ------------------------------------------------------------ sizes

class Metrics:
    """GetMetricData for buckets whose sizes stop after some days while their file counts go on."""

    def __init__(self, sizes, counts):
        self.sizes, self.counts = sizes, counts

    def get_metric_data(self, MetricDataQueries, StartTime, EndTime, **kw):
        start, out = StartTime.date(), []
        for q in MetricDataQueries:
            metric = q["MetricStat"]["Metric"]
            dims = {d["Name"]: d["Value"] for d in metric["Dimensions"]}
            by_day = (self.counts if metric["MetricName"] == "NumberOfObjects" else
                      self.sizes if dims.get("StorageType") == "StandardStorage" else {})
            stamps = [datetime(d.year, d.month, d.day, tzinfo=timezone.utc) for d in by_day if d >= start]
            out.append({"Id": q["Id"], "Timestamps": stamps, "Values": [by_day[t.date()] for t in stamps], "StatusCode": "Complete"})
        return {"MetricDataResults": out}


@pytest.mark.parametrize("behind, size", [(1, 5.0), (2, 0.0), (6, 0.0)])
def test_a_bucket_left_with_only_empty_files_is_zero_bytes_not_its_last_size(behind, size):
    last = date.today() - timedelta(days=1)
    every = [last - timedelta(days=i) for i in range(10)]
    read = Metrics({d: 5.0 * GB for d in every if (last - d).days >= behind}, dict.fromkeys(every, 2.0))
    doc = ST.collect(lambda region: read, [{"bucket": BUCKET, "region": "us-east-1"}],
                     now=datetime.now(timezone.utc))
    kept = doc["per_bucket"][BUCKET]
    assert kept["size_gb"] == size and "empty_since" not in kept
    if not size:
        assert kept["objects"] == 2 and doc["daily"][BUCKET][last.isoformat()][:2] == [0.0, 2.0]


def test_a_backup_of_only_empty_files_is_not_called_empty():
    assert "Its files are all empty (0 bytes)" in cost_note(Settings(), {"size_gb": 0.0, "objects": 2}, 35)
    assert "the bucket is empty" in cost_note(Settings(), {"size_gb": 0.0, "objects": 0}, 35)
