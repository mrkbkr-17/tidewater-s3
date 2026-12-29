"""Listings with odd delimiters, and folder prefixes that look like paths (double slash, dot segments, a slash or
several in front): listed, counted and planned as S3 keeps them, on the made-up files of the stand-in AWS.

Offline only: every client is SampleFiles, the stand-in behind sample mode."""

from __future__ import annotations

import io
import json
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

import pytest
from tidewater_toolkit.testing import ACCOUNT

from conftest import typed_in
from tidewater_s3 import files as F
from tidewater_s3 import many as M
from tidewater_s3 import next_days as N
from tidewater_s3.cli import main
from tidewater_s3.plan import Call, Plan
from tidewater_s3.recipe import lifecycle_summary
from tidewater_s3.settings import Settings
from tidewater_s3.state import State
from tidewater_s3.web import BucketsTool

BUCKET = "example-prefix-edges"
NOW = datetime(2026, 12, 21, 12, tzinfo=timezone.utc)


def made(keys=None, uploads=()):
    """A made-up sign-in with an empty bucket, then the keys and unfinished uploads named."""
    access = F.SampleFilesAccess(ACCOUNT, [BUCKET], NOW)
    client = access.client("s3", "us-east-1")
    client.files.clear()
    for key, body in (keys or {}).items():
        client.put_object(Bucket=BUCKET, Key=key, Body=body if isinstance(body, bytes) else str(body).encode())
    for key in uploads:
        client.create_multipart_upload(Bucket=BUCKET, Key=key)
    return access, client


def run(access, *argv, typed=""):
    out, err = io.StringIO(), io.StringIO()
    code = main(list(argv), out=out, err=err, inp=typed_in(typed), files=access)
    return code, out.getvalue(), err.getvalue()


def doc(access, *argv):
    code, out, err = run(access, argv[0], "--json", *argv[1:])
    assert err == "", err
    return code, json.loads(out)


def one_page(client, **kw):
    page = client.list_objects_v2(Bucket=BUCKET, **kw)
    assert page["KeyCount"] == len(page.get("CommonPrefixes", [])) + len(page.get("Contents", []))
    return ([p["Prefix"] for p in page.get("CommonPrefixes", [])],
            [o["Key"] for o in page.get("Contents", [])])


def grouped(keys, prefix, delimiter):
    """S3's grouping of keys under prefix by any delimiter ("" or None: flat)."""
    if not delimiter:
        return [], sorted(k for k in keys if k.startswith(prefix))
    folders, files = set(), set()
    for key in keys:
        if not key.startswith(prefix):
            continue
        rest = key[len(prefix):]
        at = rest.find(delimiter)
        if at >= 0:
            folders.add(prefix + rest[:at] + delimiter)
        else:
            files.add(key)
    return sorted(folders), sorted(files)


# ------------------------------------------------------------ the stand-in AWS lists with any delimiter

DELIMITER_KEYS = ["a.b/c.d", "a.b.e", "a//b/x", "a/b/y", "x", "a/b", "a.", "a//",
                  "team::alpha::one.csv", "team::beta::two.csv", "team::alpha::deep::x"]
DELIMITERS = ["/", ".", "//", "::", "b", "aa", "a.", "", None]
PREFIXES = ["", "a", "a.", "a/", "a//", "team::", "team::alpha::"]


@pytest.mark.parametrize("delimiter", DELIMITERS, ids=lambda d: repr(d))
@pytest.mark.parametrize("prefix", PREFIXES, ids=lambda p: repr(p))
def test_the_stand_in_groups_keys_with_any_delimiter(prefix, delimiter):
    _, client = made({k: b"x" for k in DELIMITER_KEYS})
    folders, files = one_page(client, Prefix=prefix, Delimiter=delimiter)
    assert (folders, files) == grouped(DELIMITER_KEYS, prefix, delimiter)


@pytest.mark.parametrize("delimiter", [".", "//", "::"], ids=lambda d: repr(d))
def test_the_stand_in_pages_with_an_odd_delimiter(delimiter):
    _, client = made({k: b"x" for k in DELIMITER_KEYS})
    whole = one_page(client, Prefix="", Delimiter=delimiter, MaxKeys=1000)
    for limit in (1, 2, 3):
        folders, files, token, pages = [], [], "", 0
        while True:
            page = client.list_objects_v2(Bucket=BUCKET, Prefix="", Delimiter=delimiter, MaxKeys=limit,
                                          **({"ContinuationToken": token} if token else {}))
            assert page["KeyCount"] == len(page.get("CommonPrefixes", [])) + len(page.get("Contents", [])) <= limit
            folders += [p["Prefix"] for p in page.get("CommonPrefixes", [])]
            files += [o["Key"] for o in page.get("Contents", [])]
            pages += 1
            if not page["IsTruncated"]:
                break
            token = page["NextContinuationToken"]
        assert (folders, files) == whole and pages >= 2
        assert len(folders) == len(set(folders)) and len(files) == len(set(files))


def test_a_name_ending_in_the_delimiter_is_the_folder_at_the_top_and_a_file_inside_it():
    _, dot = made({"a.": b"marker", "a.b": b"x"})
    assert one_page(dot, Prefix="", Delimiter=".") == (["a."], [])
    assert one_page(dot, Prefix="a.", Delimiter=".") == ([], ["a.", "a.b"])
    _, slashes = made({"a//": b"marker", "a//b": b"y"})
    assert one_page(slashes, Prefix="", Delimiter="//") == (["a//"], [])
    assert one_page(slashes, Prefix="a//", Delimiter="//") == ([], ["a//", "a//b"])
    # With the delimiter after the prefix (the usual "/"), the folder asked for is its marker; deeper names stay files.
    _, other = made({"a/": b"marker", "a/b": b"y", "a/b/c": b"z"})
    assert one_page(other, Prefix="", Delimiter="/") == (["a/"], [])
    assert one_page(other, Prefix="a/", Delimiter="/") == (["a/b/"], ["a/", "a/b"])
    assert one_page(other, Prefix="a/b/", Delimiter="/") == ([], ["a/b/c"])


@pytest.mark.parametrize("delimiter", [".", "//", "/", "::"])
def test_versions_group_with_any_delimiter_and_page_without_doubling(delimiter):
    access, client = made({"a.b/c": b"1", "a.b/d": b"2", "a.x": b"3", "a//z": b"4", "a::q": b"5"})
    client.put_object(Bucket=BUCKET, Key="a.b/c", Body=b"older")
    client.delete_object(Bucket=BUCKET, Key="a.x")
    keys = sorted(k for (b, k) in client.files if b == BUCKET)
    want_folders, want_files = grouped(keys, "", delimiter)
    # Every version and delete marker of a file outside the folders, in key order.
    versions_want = {k: client.files[(BUCKET, k)] for k in want_files}
    for limit in (1, 2, 10):
        folders, vers, marks, marker, pages = [], [], [], {}, 0
        while True:
            page = client.list_object_versions(Bucket=BUCKET, Prefix="", Delimiter=delimiter, MaxKeys=limit, **marker)
            assert len(page["CommonPrefixes"]) + len(page["Versions"]) + len(page["DeleteMarkers"]) <= limit
            folders += [p["Prefix"] for p in page["CommonPrefixes"]]
            vers += [(v["Key"], v["VersionId"]) for v in page["Versions"]]
            marks += [(m["Key"], m["VersionId"]) for m in page["DeleteMarkers"]]
            pages += 1
            if not page["IsTruncated"]:
                break
            marker = {"KeyMarker": page["NextKeyMarker"],
                      **({"VersionIdMarker": page["NextVersionIdMarker"]} if "NextVersionIdMarker" in page else {})}
        assert folders == want_folders
        assert sorted({k for k, _ in vers} | {k for k, _ in marks}) == want_files
        assert len(vers) == sum(1 for vs in versions_want.values() for v in vs if v.body is not None)
        assert len(marks) == sum(1 for vs in versions_want.values() for v in vs if v.body is None)
        assert len([v for v in vers + marks]) == len(set(vers + marks))
        assert pages >= 1


# ------------------------------------------------------------ listing prefixes that look like paths

PATH_KEYS = {"a//b/x": b"1", "a//b/deep/d": b"2", "a/./b/y": b"3", "a/../b/z": b"4",
             "a/b/w": b"5", "/lead/q": b"6", "/lead/deep/e": b"7", "//two/r": b"8"}


@pytest.mark.parametrize("flags", [(), ("--versions",)])
@pytest.mark.parametrize("typed, prefix, folders, files, up", [
    ("a//b", "a//b/", ["a//b/deep/"], ["a//b/x"], "a//"),
    ("a/./b", "a/./b/", [], ["a/./b/y"], "a/./"),
    ("a/../b", "a/../b/", [], ["a/../b/z"], "a/../"),
    ("a/b", "a/b/", [], ["a/b/w"], "a/"),
    ("/lead", "/lead/", ["/lead/deep/"], ["/lead/q"], "/"),
    ("//two", "//two/", [], ["//two/r"], "//"),
    ("/", "/", ["//", "/lead/"], [], ""),
    ("//", "//", ["//two/"], [], "/"),
])
def test_path_like_prefixes_list_as_s3_keeps_them(typed, prefix, folders, files, up, flags):
    access, _ = made(PATH_KEYS)
    code, got = doc(access, "files", BUCKET, typed, *flags)
    assert code == 0
    assert got["prefix"] == prefix and got["up"] == up
    assert [f["key"] for f in got["folders"]] == folders
    assert [f["key"] for f in got["files"]] == files
    for folder in got["folders"]:
        assert folder["key"] == prefix + folder["name"] and folder["name"].endswith("/")
    for f in got["files"]:
        assert f["key"] == prefix + f["name"] and f["name"]
    assert got["count"] == len(folders) + len(files)


def test_nothing_is_normalized_between_double_slashes_dots_and_plain_paths():
    access, _ = made({"a//b/x": b"1", "a/b/y": b"2", "a/./b/z": b"3", "a/../b/w": b"4",
                      "a/b/../c/v": b"5", "a/b/c/u": b"6"})
    got = {}
    for prefix in ("a//b", "a/b", "a/./b", "a/../b", "a/b/../c", "a/b/c"):
        code, page = doc(access, "files", BUCKET, prefix)
        assert code == 0
        got[prefix] = ([f["key"] for f in page["folders"]], [f["key"] for f in page["files"]])
    assert got == {
        "a//b": ([], ["a//b/x"]),
        "a/b": (["a/b/../", "a/b/c/"], ["a/b/y"]),
        "a/./b": ([], ["a/./b/z"]),
        "a/../b": ([], ["a/../b/w"]),
        "a/b/../c": ([], ["a/b/../c/v"]),
        "a/b/c": ([], ["a/b/c/u"]),
    }


@pytest.mark.parametrize("flags", [(), ("--versions",)])
def test_every_folder_of_a_path_like_walk_opens_once_and_up_is_its_parent(flags):
    keys = {**PATH_KEYS, "a//b/deep/more/t": b"9", "/lead/deep/deeper/f": b"10"}
    access, _ = made(keys)

    def walk(prefix):
        found, after = [], []
        while True:
            code, page = doc(access, "files", "--limit", "2", *flags, *after, "--", BUCKET, prefix)
            assert code == 0 and page["prefix"] == prefix
            for folder in page["folders"]:
                assert folder["key"] == prefix + folder["name"] and folder["key"] != prefix
                code, inside = doc(access, "files", *flags, BUCKET, folder["key"])
                assert code == 0 and inside["prefix"] == folder["key"] and inside["up"] == prefix
                found += walk(folder["key"])
            found += [f["key"] for f in page["files"]]
            if not page["next"]:
                return found
            after = ["--after=" + page["next"]]

    found = walk("")
    assert sorted(found) == sorted(keys) and len(found) == len(set(found))


def test_a_slash_in_front_is_dropped_one_at_a_time_and_only_when_no_folder_has_it():
    access, _ = made({"/lead/q": b"1", "//two/r": b"2", "habit/b": b"3", "/habit/a": b"4"})
    for typed, prefix, files in [
        ("//two", "//two/", ["//two/r"]),
        ("///two", "//two/", ["//two/r"]),
        ("////two", "//two/", ["//two/r"]),
        ("///habit", "/habit/", ["/habit/a"]),
        ("//habit", "/habit/", ["/habit/a"]),
        ("//lead", "/lead/", ["/lead/q"]),
    ]:
        code, got = doc(access, "files", BUCKET, typed)
        assert code == 0 and got["prefix"] == prefix and [f["key"] for f in got["files"]] == files, typed
    # The listed folder "/habit/" is kept as typed, never folded into "habit/".
    code, got = doc(access, "files", BUCKET, "/habit")
    assert code == 0 and got["prefix"] == "/habit/" and [f["key"] for f in got["files"]] == ["/habit/a"]
    code, got = doc(access, "files", BUCKET, "habit")
    assert code == 0 and got["prefix"] == "habit/" and [f["key"] for f in got["files"]] == ["habit/b"]


def test_a_bucket_without_names_that_start_with_a_slash_drops_all_slashes_in_front():
    access, _ = made({"habit/b": b"1", "a//b/c": b"2"})
    for typed, prefix in [("/habit", "habit/"), ("///habit", "habit/"), ("//a//b", "a//b/"), ("/", ""),
                          ("//", "")]:
        code, got = doc(access, "files", BUCKET, typed)
        assert code == 0 and got["prefix"] == prefix, typed


# ------------------------------------------------------------ counting

def test_old_versions_count_only_the_prefix_typed_dir_or_plain():
    access, client = made({})
    for key in ("a//b/x", "a/b/y", "a/./b/z", "a/../b/w", "/lead/q", "//two/r"):
        client.put_object(Bucket=BUCKET, Key=key, Body=b"old")
        client.put_object(Bucket=BUCKET, Key=key, Body=b"new")
    cases = [
        ("a//b", "a//b/", ["a//b/x"]),
        ("a/b", "a/b/", ["a/b/y"]),
        ("a/./b", "a/./b/", ["a/./b/z"]),
        ("a/../b", "a/../b/", ["a/../b/w"]),
        ("/lead", "/lead/", ["/lead/q"]),
        ("///lead", "/lead/", ["/lead/q"]),
        ("//two", "//two/", ["//two/r"]),
        ("///two", "//two/", ["//two/r"]),
        ("/", "/", ["/lead/q", "//two/r"]),
    ]
    for typed, prefix, keys in cases:
        code, got = doc(access, "old-versions", BUCKET, typed)
        assert code == 0, (typed, got)
        assert (got["prefix"], got["count"], got["file_count"]) == (prefix, len(keys), len(keys)), typed
        assert sorted(r["key"] for r in got["old_versions"]) == sorted(keys), typed


def test_uploads_count_only_the_prefix_typed_and_drop_slashes_one_at_a_time():
    access, _ = made({"plain/x": b"1"}, uploads=["//two/up.bin", "/lead/up.bin", "habit/up.bin"])
    for typed, prefix, keys in [
        ("//two", "//two/", ["//two/up.bin"]),
        ("///two", "//two/", ["//two/up.bin"]),
        ("//lead", "/lead/", ["/lead/up.bin"]),
        ("///lead", "/lead/", ["/lead/up.bin"]),
        ("///habit", "habit/", ["habit/up.bin"]),
        ("/", "/", ["//two/up.bin", "/lead/up.bin"]),
    ]:
        code, got = doc(access, "uploads", BUCKET, typed)
        assert code == 0 and got["prefix"] == prefix and got["count"] == len(keys), typed
        assert sorted(u["key"] for u in got["uploads"]) == sorted(keys), typed


def test_a_lifecycle_plan_counts_only_files_its_path_like_prefix_covers():
    access, client = made({"a//b/x": b"1", "a/b/y": b"2", "a/./b/z": b"3", "/lead/q": b"4"})
    # Every file replaced once long ago: each has one old version that expires within 30 days.
    for key in ("a//b/x", "a/b/y", "a/./b/z", "/lead/q"):
        client.put_object(Bucket=BUCKET, Key=key, Body=b"new")
    rules = [{"ID": "expire double", "Status": "Enabled", "Filter": {"Prefix": "a//b/"}, "Expiration": {"Days": 1}},
             {"ID": "expire dot", "Status": "Enabled", "Filter": {"Prefix": "a/./b/"}, "Expiration": {"Days": 1}},
             {"ID": "expire lead", "Status": "Enabled", "Filter": {"Prefix": "/lead/"}, "Expiration": {"Days": 1}}]
    before = {"lifecycle": {}, "versioning": "Enabled"}
    after = {"lifecycle": lifecycle_summary(rules), "versioning": "Enabled"}
    call = Call("PutBucketLifecycleConfiguration",
                {"Bucket": BUCKET, "LifecycleConfiguration": {"Rules": rules}}, "rules")
    plan = Plan(BUCKET, "us-east-1", ACCOUNT, {}, (call,), after, action="change", before=before)
    later = datetime.now(timezone.utc) + timedelta(days=10)
    lines = N.count(plan, client, ACCOUNT, later)
    # One file in each of a//b/, a/./b/ and /lead/: none of the plain folder a/b/y is counted.
    assert lines[0] == "In the next 30 days: 3 files (9 bytes) expire."
    assert "8 versions, listed and not opened." in lines[-1]


# ------------------------------------------------------------ removing a folder: its plan, undo note and way back

def test_rm_folder_removes_only_the_folder_that_looks_like_a_path(tmp_path, monkeypatch):
    monkeypatch.setenv("TW_S3_STATE_DIR", str(tmp_path / "state"))
    keys = {"a//b/x": b"1", "a//b/deep/y": b"2", "a/b/keep": b"3", "a/./b/dot": b"4", "a/../b/up": b"5",
            "top.txt": b"6"}
    cases = [
        ("a//b", "a//b/", 2, {"a/b/keep", "a/./b/dot", "a/../b/up", "top.txt"}),
        ("a/./b", "a/./b/", 1, {"a//b/x", "a//b/deep/y", "a/b/keep", "a/../b/up", "top.txt"}),
        ("a/../b", "a/../b/", 1, {"a//b/x", "a//b/deep/y", "a/b/keep", "a/./b/dot", "top.txt"}),
    ]
    for typed, prefix, expected_count, left in cases:
        access, client = made(keys)
        code, out, err = run(access, "rm", BUCKET, typed, "--folder", typed=typed + "\n")
        assert code == 0, (typed, out, err)
        assert f"Delete everything in the folder {prefix} of {BUCKET}: " in out
        assert f"Type the folder's name to delete everything in it ({prefix})" in err
        there = {k for (b, k), v in client.files.items() if b == BUCKET and v[-1].body is not None}
        assert there == left, typed
        [note] = list((tmp_path / "state" / M.FOLDER).glob("*.jsonl"))
        head = json.loads(note.read_bytes().split(b"\n")[0])
        assert (head["folder"], head["count"]) == (prefix, expected_count)
        # The same note brings back exactly the files it deleted.
        code, back = doc(access, "restore", BUCKET, "--deleted", note.name)
        assert code == 0 and back["folder"] == prefix and back["restored_count"] == expected_count
        assert {k for (b, k), v in client.files.items() if b == BUCKET and v[-1].body is not None} == set(keys)
        for note_file in (tmp_path / "state" / M.FOLDER).glob("*.jsonl"):
            note_file.unlink()


def test_rm_folder_of_a_slash_removes_only_names_starting_with_a_slash(tmp_path, monkeypatch):
    monkeypatch.setenv("TW_S3_STATE_DIR", str(tmp_path / "state"))
    access, client = made({"/lead/q": b"1", "//two/r": b"2", "a/b/keep": b"3", "top.txt": b"4"})
    code, got = doc(access, "rm", BUCKET, "/", "--folder", "--confirm", "/")
    assert code == 0 and got["status"] == "deleted"
    assert (got["folder"], got["file_count"], got["deleted_count"]) == ("/", 2, 2)
    assert sorted(k for (b, k), v in client.files.items() if b == BUCKET and v[-1].body is not None) == ["a/b/keep", "top.txt"]
    head = json.loads(open(got["undo_note"], "rb").read().split(b"\n")[0])
    assert head["folder"] == "/" and head["count"] == 2
    code, back = doc(access, "restore", BUCKET, "--deleted", got["undo_note"])
    assert code == 0 and (back["folder"], back["restored_count"]) == ("/", 2)
    assert sorted(k for (b, k), v in client.files.items() if b == BUCKET and v[-1].body is not None) == sorted(
        ["/lead/q", "//two/r", "a/b/keep", "top.txt"])


def test_rm_folder_of_slashes_is_still_refused_as_the_whole_bucket_when_there_are_no_such_names():
    access, _ = made({"a/b": b"1", "top.txt": b"2"})
    for typed in ("", "/", "//", "///"):
        code, got = doc(access, "rm", BUCKET, typed, "--folder", "--confirm", typed or "/")
        assert code == 1 and "not the whole bucket" in got["message"], typed


def test_a_folder_with_only_deleted_files_never_falls_back_to_the_plain_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("TW_S3_STATE_DIR", str(tmp_path / "state"))
    access, client = made({"/gone/x": b"1", "gone/y": b"2"})
    client.delete_object(Bucket=BUCKET, Key="/gone/x")
    code, page = doc(access, "files", BUCKET, "/gone", "--versions")
    assert code == 0 and page["prefix"] == "/gone/"
    assert [(f["key"], f["deleted"]) for f in page["files"]] == [("/gone/x", True)]
    code, got = doc(access, "rm", BUCKET, "/gone", "--folder", "--confirm", "/gone/")
    assert code == 1 and "There is no file in the folder /gone/ of" in got["message"]
    assert client.files[(BUCKET, "gone/y")][-1].body == b"2"
    assert not list((tmp_path / "state" / M.FOLDER).glob("*.jsonl"))


def test_rm_folder_with_a_slash_in_front_uses_the_literal_folder_or_drops_one_slash_at_a_time(tmp_path, monkeypatch):
    monkeypatch.setenv("TW_S3_STATE_DIR", str(tmp_path / "state"))
    for keys, typed, confirm, prefix, deleted in [
        ({"/lead/q": b"1", "lead/other": b"2"}, "///lead", "///lead/", "/lead/", ["/lead/q"]),
        ({"lead/a": b"1"}, "/lead", "/lead/", "lead/", ["lead/a"]),
        ({"//two/a": b"1", "two/b": b"2"}, "//two", "//two/", "//two/", ["//two/a"]),
    ]:
        access, client = made(keys)
        code, got = doc(access, "rm", BUCKET, typed, "--folder", "--confirm", confirm)
        assert code == 0, (typed, got)
        assert (got["folder"], got["file_count"]) == (prefix, len(deleted)), typed
        deleted_now = [k for (b, k), v in client.files.items()
                       if b == BUCKET and k in keys and v[-1].body is None]
        assert deleted_now == deleted, typed


# ------------------------------------------------------------ the console's Files card

def test_the_files_card_keeps_path_like_prefixes_in_its_keys_and_links(tmp_path):
    tool = BucketsTool(Settings(state_dir=str(tmp_path)), None, State(tmp_path))
    _, client = made(PATH_KEYS)
    for typed, prefix, titles, up in [
        ("a//b/", "a//b/", ["Up one folder", "deep/", "x"], "a//"),
        ("a/./b/", "a/./b/", ["Up one folder", "y"], "a/./"),
        ("/lead/", "/lead/", ["Up one folder", "deep/", "q"], "/"),
        ("//two/", "//two/", ["Up one folder", "r"], "//"),
    ]:
        page = tool._files_list(BUCKET, client, ACCOUNT, typed, {}, example=False)
        rows = page["rows"]
        assert [row["title"] for row in rows] == titles, typed
        assert parse_qs(urlsplit(rows[0]["open"]).query)["prefix"] == [up]
        for row in rows[1:]:
            if row.get("open"):
                assert parse_qs(urlsplit(row["open"]).query)["prefix"] == [prefix + row["title"]]
