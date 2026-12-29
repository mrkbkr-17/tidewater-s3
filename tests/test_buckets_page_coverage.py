"""The Buckets list, the rest: missing and damaged readings in the kept
check (blank and doubled names, entries of the wrong kind, a check time that is not a time, blank regions, tags and
descriptions of the wrong shape), old entries whose tags are read once, and a long list's order. Sorting, chips and
the longest names are in test_directory_coverage. Temp state folders and a stand-in S3 on made-up names; no AWS."""

from __future__ import annotations

import json

import pytest
from test_directory_coverage import AT, AT_WORDS, LONGEST, NOBODY, buckets_page, check, entry, world
from tidewater_s3.recipe import TAG_DESCRIPTION, TAG_ENVIRONMENT, TAG_OWNER
from tidewater_s3.web import STATUS_TEXT, STATUS_UNKNOWN, _search_bits

ACCOUNT = "1" * 12


assert (TAG_OWNER, TAG_ENVIRONMENT, TAG_DESCRIPTION) == ("Owner", "Environment", "Description")


def keys(page):
    return [r["key"] for r in page["rows"]]


# ------------------------------------------------------------------ names: blank, doubled, odd

@pytest.mark.parametrize("blank", ["", " ", "\t"])
def test_a_blank_bucket_name_is_left_out(tmp_path, blank):
    page = buckets_page(world(tmp_path, check(entry(blank), entry("a"))))
    assert keys(page) == ["a"]
    assert all(r["open"] != "/v1/pages/buckets/" for r in page["rows"])


def test_a_name_listed_twice_is_one_row_its_last_entry(tmp_path):
    page = buckets_page(world(tmp_path, check(entry("a"), entry("b"), entry("a", "differs", description="newer"))))
    assert keys(page) == ["a", "b"]
    row = page["rows"][0]
    assert row["status"] == "No longer matches your rules" and row["line"] == "newer" and row["action"]["key"] == "repair"


@pytest.mark.parametrize("bad", ["x", 5, None, [], {"status": "ok"}, {"bucket": 5, "status": "ok"},
                                 {"bucket": None}, {"bucket": ["a"]}])
def test_entries_of_the_wrong_kind_are_left_out(tmp_path, bad):
    assert keys(buckets_page(world(tmp_path, check(bad, entry("a"))))) == ["a"]


@pytest.mark.parametrize("name, path", [("a/b", "a%2Fb"), ("a b", "a%20b"), ("a?b#c", "a%3Fb%23c"), ("a%b", "a%25b")])
def test_a_name_s3_would_refuse_still_opens_a_page_of_its_own(tmp_path, name, path):
    row = buckets_page(world(tmp_path, check(entry(name))))["rows"][0]
    assert row["key"] == row["title"] == name and row["open"] == f"/v1/pages/buckets/{path}"


def test_a_long_list_comes_back_whole_and_in_order(tmp_path):
    names = [f"b-{i:03d}" for i in range(500)] + [LONGEST, "a9", "a10", "a-1", "a.1"]
    page = buckets_page(world(tmp_path, check(*(entry(n) for n in reversed(names)), skipped=1000)))
    assert keys(page) == sorted(names) and len(page["rows"]) == 505
    assert page["line"].endswith("Tidewater doesn't manage 1000 other buckets in this account, so it doesn't check them.")


# ------------------------------------------------------------------ the check: missing and damaged

@pytest.mark.parametrize("last", [
    {"at": AT, "result": {"buckets": {"a": entry("a")}}}, {"at": AT, "result": {"buckets": None}},
    {"at": AT, "result": {"buckets": "a"}}, {"at": AT, "result": {}}])
def test_a_bucket_list_of_the_wrong_kind_reads_as_none(tmp_path, last):
    page = buckets_page(world(tmp_path, last))
    assert page["rows"] == [] and page["empty"].startswith("Tidewater doesn't manage any buckets yet")


@pytest.mark.parametrize("last", [["a"], "x", {"result": {"buckets": [entry("a")]}}, {}])
def test_a_check_file_of_the_wrong_shape_reads_as_no_check(tmp_path, last):
    page = buckets_page(world(tmp_path, last))
    assert page["rows"] == [] and "No check has run yet" in page["line"]


def test_a_check_file_that_is_not_json_reads_as_no_check(tmp_path):
    tool = world(tmp_path)
    (tmp_path / "state" / "last-check.json").write_text("{not json")
    assert "No check has run yet" in buckets_page(tool)["line"]


def test_a_result_of_the_wrong_kind_says_so_without_rows(tmp_path):
    page = buckets_page(world(tmp_path, {"at": AT, "result": ["a"]}))
    assert page["rows"] == [] and "As of" not in page["line"]


@pytest.mark.parametrize("at", [5, None, "", "  ", ["x"]])
def test_a_check_time_that_is_not_text_reads_as_the_last_check(tmp_path, at):
    page = buckets_page(world(tmp_path, {"at": at, "result": {"buckets": [entry("a")]}}))
    assert page["line"] == "As of the last check; no other buckets in the account."


def test_a_check_time_that_is_not_a_time_is_shown_as_written(tmp_path):
    page = buckets_page(world(tmp_path, {"at": "yesterday", "result": {"buckets": [entry("a")]}}))
    assert page["line"] == "As of the check at yesterday; no other buckets in the account."


@pytest.mark.parametrize("skipped, words", [(True, "no other buckets in the account"), (2.5, "no other buckets in the account"),
                                            ("3", "no other buckets in the account"), (None, "no other buckets in the account"),
                                            (2, "Tidewater doesn't manage 2 other buckets in this account, so it doesn't check them")])
def test_a_damaged_count_of_other_buckets(tmp_path, skipped, words):
    assert buckets_page(world(tmp_path, check(entry("a"), skipped=skipped)))["line"] == f"As of the check at {AT_WORDS}; {words}."


@pytest.mark.parametrize("status", [["ok"], {"ok": 1}, 1, True, "", "OK"])
def test_a_status_of_the_wrong_kind_reads_not_known(tmp_path, status):
    page = buckets_page(world(tmp_path, check(entry("a", status))))
    row = page["rows"][0]
    assert row["status"] == STATUS_UNKNOWN and row["tone"] == "attention" and "action" not in row
    assert page["filters"][0]["values"][-1] == STATUS_UNKNOWN


def test_every_status_has_its_tone_and_only_differs_offers_the_repair(tmp_path):
    page = buckets_page(world(tmp_path, check(*(entry(s, s) for s in STATUS_TEXT))))
    by = {r["key"]: r for r in page["rows"]}
    assert {k: r["tone"] for k, r in by.items()} == {"ok": "ok", "differs": "attention", "missing": "broken",
                                                    "unreadable": "attention", "unchecked": "attention"}
    assert [k for k, r in by.items() if "action" in r] == ["differs"]
    assert by["differs"]["action"]["plan"] == {"type": "s3_bucket", "action": "fix", "bucket": "differs", "refusal": "plain"}


# ------------------------------------------------------------------ a row's readings: missing and of the wrong shape

@pytest.mark.parametrize("region", ["", None, 5, ["us-east-1"]])
def test_a_missing_region_shows_nothing_not_a_blank(tmp_path, region):
    row = buckets_page(world(tmp_path, check(entry("a", region=region))))["rows"][0]
    assert "details" not in row and "region" not in row.get("facets", {})


def test_a_bucket_with_nothing_but_its_name_and_status(tmp_path):
    row = buckets_page(world(tmp_path, check({"bucket": "a", "status": "ok", "tags": {}})))["rows"][0]
    assert set(row) == {"key", "title", "status", "tone", "open", "ink", "rich"}
    assert row["rich"] == {"figures": [{"label": "Size", "value": "not measured yet"}]}


@pytest.mark.parametrize("text, line", [("line one\nline two", "line one line two"), ("\ttabbed\t", "tabbed"),
                                        ("  spaced   out  ", "spaced out"), ("\n", None), ("", None), (7, None)])
def test_a_description_is_one_line(tmp_path, text, line):
    row = buckets_page(world(tmp_path, check(entry("a", description=text))))["rows"][0]
    assert row.get("line") == line


@pytest.mark.parametrize("tags, shown", [({"team": "data", "n": 5, "l": ["x"], "d": {}}, {"team": "data"}),
                                         ({"n": 5}, None), ({}, None), (["team=data"], None), ("team=data", None),
                                         ({"empty": ""}, {"empty": ""})])
def test_only_text_tags_are_shown(tmp_path, tags, shown):
    row = buckets_page(world(tmp_path, check(entry("a", tags=tags))))["rows"][0]
    assert row.get("tags") == shown


def test_search_bits_keep_text_tags_and_one_line():
    bits = _search_bits({"bucket": "b", "description": "a\nb", "tags": {"k": "v", "x": 1}}, {})
    assert bits == {"line": "a b", "tags": {"k": "v"}}


def test_an_owner_known_by_name_is_found_by_slug_too(tmp_path):
    row = buckets_page(world(tmp_path, check(entry("a", owner="ana")), owner_people={"ana": "Ana Ruiz"}))["rows"][0]
    assert row["rich"]["facets"] == ["owner", "region"] and row["facets"]["owner"] == "Ana Ruiz" and row["words"] == "ana"


def test_an_owner_no_list_knows_shows_as_its_slug(tmp_path):
    row = buckets_page(world(tmp_path, check(entry("a", owner="someone-left"))))["rows"][0]
    assert row["rich"]["facets"] == ["owner", "region"] and row["facets"]["owner"] == "someone-left" and "words" not in row


def test_the_search_and_chips_are_there_with_any_list(tmp_path):
    for last in (None, check(), check(entry("a"))):
        page = buckets_page(world(tmp_path, last))
        assert page["noun"] == {"one": "bucket", "many": "buckets"}
        assert [f["key"] for f in page["filters"]] == ["status", "environment", "region", "owner"]
        assert "search" in page and page["actions"][0]["key"] == "new"


# ------------------------------------------------------------------ old entries: their tags read once

class FakeS3:
    def __init__(self, tags, fail=(), none=()):
        self.tags, self.fail, self.none, self.asked = tags, set(fail), set(none), []

    def get_bucket_tagging(self, Bucket, ExpectedBucketOwner):
        self.asked.append((Bucket, ExpectedBucketOwner))
        if Bucket in self.fail:
            raise RuntimeError("AccessDenied")
        if Bucket in self.none:
            e = RuntimeError("NoSuchTagSet")
            e.response = {"Error": {"Code": "NoSuchTagSet"}}
            raise e
        return {"TagSet": [{"Key": k, "Value": v} for k, v in self.tags.get(Bucket, {}).items()]}


class FakeAws:
    def __init__(self, s3):
        self.client, self.regions = s3, []

    def s3(self, region):
        self.regions.append(region)
        return self.client


def old_world(tmp_path, monkeypatch, *buckets, **s3):
    tool = world(tmp_path, check(*buckets))
    fake = FakeS3(**s3)
    tool.aws = FakeAws(fake)
    monkeypatch.setattr(tool, "_account", lambda: ACCOUNT)
    return tool, fake


def old(name, status="ok", **more):
    return {"bucket": name, "status": status, "region": "eu-west-1", **more}


def test_old_entries_read_their_tags_once_and_keep_them(tmp_path, monkeypatch):
    tags = {"a": {"Owner": "ana", "Environment": "prod", "Description": "Raw files", "team": "data", "TwGrant1": "x"}}
    tool, fake = old_world(tmp_path, monkeypatch, old("a"), entry("b"), tags=tags)
    row = buckets_page(tool)["rows"][0]
    assert fake.asked == [("a", ACCOUNT)] and tool.aws.regions == ["eu-west-1"]
    assert row["line"] == "Raw files" and row["rich"]["facets"] == ["owner", "environment", "region"] and row["facets"]["environment"] == "prod"
    assert row["tags"] == {"Description": "Raw files", "Environment": "prod", "Owner": "ana", "team": "data"}
    kept = json.loads((tmp_path / "state" / "last-check.json").read_text())
    assert {b["bucket"]: b.get("description") for b in kept["result"]["buckets"]} == {"a": "Raw files", "b": None}
    buckets_page(tool)
    assert fake.asked == [("a", ACCOUNT)]              # kept: never read again


def test_a_gone_bucket_is_never_read(tmp_path, monkeypatch):
    tool, fake = old_world(tmp_path, monkeypatch, old("gone", "missing"), tags={})
    row = buckets_page(tool)["rows"][0]
    assert fake.asked == [] and row["status"] == STATUS_TEXT["missing"] and row["tone"] == "broken"


def test_an_old_entry_that_cannot_be_read_stays_as_it_was(tmp_path, monkeypatch):
    tool, fake = old_world(tmp_path, monkeypatch, old("a"), old("b"), fail={"a"}, tags={"b": {"Description": "Logs"}})
    rows = {r["key"]: r for r in buckets_page(tool)["rows"]}
    assert "line" not in rows["a"] and rows["a"]["status"] == "In sync" and rows["b"]["line"] == "Logs"
    kept = {b["bucket"]: b for b in json.loads((tmp_path / "state" / "last-check.json").read_text())["result"]["buckets"]}
    assert "tags" not in kept["a"] and kept["b"]["tags"] == {"Description": "Logs"}


def test_an_old_entry_with_no_tags_at_all_reads_as_empty(tmp_path, monkeypatch):
    tool, fake = old_world(tmp_path, monkeypatch, old("a"), none={"a"}, tags={})
    row = buckets_page(tool)["rows"][0]
    assert fake.asked == [("a", ACCOUNT)] and "tags" not in row and "line" not in row
    buckets_page(tool)
    assert len(fake.asked) == 1


def test_an_old_entry_without_a_region_is_read_in_the_default_region(tmp_path, monkeypatch):
    tool, _ = old_world(tmp_path, monkeypatch, {"bucket": "a", "status": "ok"}, tags={})
    buckets_page(tool)
    assert tool.aws.regions == [tool.s.default_region]


def test_many_old_entries_are_all_read(tmp_path, monkeypatch):
    names = [f"b-{i:02d}" for i in range(40)]
    tool, fake = old_world(tmp_path, monkeypatch, *(old(n) for n in names),
                           tags={n: {"Description": n.upper()} for n in names})
    rows = buckets_page(tool)["rows"]
    assert sorted(b for b, _ in fake.asked) == names and [r["line"] for r in rows] == [n.upper() for n in names]
