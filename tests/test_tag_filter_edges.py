"""Files by tag (tw-s3 files --tag): no tags, many tags, odd characters and a refused read all get plain words.

Offline only, on the made-up files of the stand-in AWS (`SampleFiles`): no network, no Moto.
"""

from __future__ import annotations

import io
import json
from datetime import datetime, timezone

import pytest
from tidewater_toolkit.testing import ACCOUNT

from conftest import typed_in
from tidewater_s3 import files as F
from tidewater_s3 import tag_filter as T
from tidewater_s3.cli import main
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.sample import SampleError

BUCKET = "example-tag-filter"
NOW = datetime(2026, 12, 22, 12, tzinfo=timezone.utc)
ACCENT = chr(0x301)


def made(files: dict[str, dict[str, str]], bucket: str = BUCKET):
    """The stand-in AWS with one bucket holding these files, each with its tags."""
    access = F.SampleFilesAccess(ACCOUNT, [bucket], NOW)
    raw = access.client("s3", "us-east-1")
    raw.files.clear()
    for key, tags in files.items():
        raw.put_object(Bucket=bucket, Key=key, Body=b"x")
        tag(raw, key, tags, bucket=bucket)
    return access, raw


def tag(raw, key: str, tags: dict[str, str], bucket: str = BUCKET, **kw) -> None:
    raw.put_object_tagging(Bucket=bucket, Key=key, Tagging={"TagSet": [{"Key": k, "Value": v} for k, v in tags.items()]}, **kw)


def refuse(monkeypatch, raw, *keys: str, code: str = "AccessDenied") -> list[str]:
    """S3 answers the tag read of these files (of every file when none is named) with code; returns the keys asked for."""
    real, asked = raw.get_object_tagging, []

    def read(**kw):
        asked.append(kw["Key"])
        if not keys or kw["Key"] in keys:
            raise SampleError(code, "made-up refusal")
        return real(**kw)
    monkeypatch.setattr(raw, "get_object_tagging", read)
    return asked


def run(access, *argv, bucket: str = BUCKET):
    out, err = io.StringIO(), io.StringIO()
    code = main(["files", bucket, *argv], out=out, err=err, inp=typed_in(""), files=access)
    return code, out.getvalue(), err.getvalue()


def text(access, *argv) -> str:
    code, out, err = run(access, *argv)
    assert code == 0 and not err, (argv, out, err)
    return out


def doc(access, *argv) -> dict:
    return json.loads(text(access, "--json", *argv))


def names(found: dict) -> list[str]:
    return [f["name"] for f in found["files"]]


FILES = {"a.csv": {"project": "crm", "env": "prod"}, "b.csv": {"project": "web"}, "c.csv": {}, "d.csv": {"reviewed": ""},
         "sub/e.csv": {"project": "crm"}}


# ------------------------------------------------------------------------------------------- what matches

@pytest.mark.parametrize("asked, found", [
    (["project=crm"], ["a.csv"]), (["project"], ["a.csv", "b.csv"]), (["project", "env=prod"], ["a.csv"]),
    (["project=web", "env=prod"], []), (["reviewed"], ["d.csv"]), (["reviewed="], ["d.csv"]), (["project="], []),
    (["project=crm", "project=crm"], ["a.csv"]), (["Project=crm"], []), (["project=cr"], [])])
def test_a_tag_is_matched_by_key_or_by_key_and_value_and_every_one_asked_for_must_be_there(asked, found):
    access, _ = made(FILES)
    page = doc(access, *(a for t in asked for a in ("--tag", t)))
    assert names(page) == found and page["count"] == page["tag_filter"]["matched"] == len(found)
    assert page["tag_filter"]["asked"] == list(dict.fromkeys(asked))
    assert page["folders"] == [] and page["tag_filter"]["folders_left_out"] == 1


def test_the_listing_says_how_many_matched_and_that_folders_were_not_looked_at():
    access, _ = made(FILES)
    said = text(access, "--tag", "project=crm")
    assert "tag project=crm and 1 other" in said and "b.csv" not in said
    assert "1 of 4 files on this page has project=crm." in said
    assert "Files inside the 1 folder here were not looked at; name the folder to look in it." in said
    assert names(doc(access, "sub/", "--tag", "project=crm")) == ["e.csv"]


def test_without_the_flag_no_tag_is_read_and_nothing_is_added(monkeypatch):
    access, raw = made(FILES)
    asked = refuse(monkeypatch, raw)
    page = doc(access)
    assert not asked and "tag_filter" not in page and all("tags" not in f for f in page["files"])


def test_search_and_other_details_ask_only_about_what_is_left(monkeypatch):
    access, raw = made(FILES)
    asked = refuse(monkeypatch, raw, "none")
    heads, real = [], raw.head_object
    monkeypatch.setattr(raw, "head_object", lambda **kw: heads.append(kw["Key"]) or real(**kw))
    page = doc(access, "--search", "csv", "--tag", "project=crm", "--metadata")
    assert names(page) == ["a.csv"] and sorted(asked) == ["a.csv", "b.csv", "c.csv", "d.csv"] and heads == ["a.csv"]
    asked.clear()
    doc(access, "--search", "b.", "--tag", "project=crm")
    assert asked == ["b.csv"]


# ------------------------------------------------------------------------------------------- no tags

def test_files_without_any_tags_are_said_to_have_none():
    access, _ = made({"a.csv": {}, "b.csv": {}})
    said = text(access, "--tag", "project")
    assert "nothing on this page matches" in said and "No file on this page has any tags (2 files looked at)." in said
    assert doc(access, "--tag", "project")["tag_filter"]["no_tags"] == 2


def test_some_without_tags_are_counted_when_nothing_matches():
    access, _ = made(FILES)
    assert "No file on this page has team=x (4 files looked at, 1 without any tags)." in text(access, "--tag", "team=x")


def test_an_empty_bucket_and_a_page_of_folders_only():
    access, raw = made({})
    said = text(access, "--tag", "project")
    assert "(empty)" in said and "There is no file on this page to look at for tags." in said
    raw.put_object(Bucket=BUCKET, Key="sub/e.csv", Body=b"x")
    said = text(access, "--tag", "project")
    assert "(empty)" not in said and "Files inside the 1 folder here were not looked at" in said


# ------------------------------------------------------------------------------------------- many tags

def test_ten_tags_are_all_matched_and_the_line_stays_short():
    ten = {f"k{i}": "v" * 256 for i in range(9)} | {"project": "crm"}
    access, _ = made({"full.csv": ten})
    said = text(access, "--tag", "project=crm")
    assert "tag project=crm and 9 others" in said and "vvv" not in said
    every = [a for k, v in ten.items() for a in ("--tag", f"{k}={v}")]
    page = doc(access, *every)
    assert names(page) == ["full.csv"] and page["files"][0]["tags"] == ten


def test_more_tags_than_a_file_can_have_are_refused_before_s3_is_asked(monkeypatch):
    access, raw = made(FILES)
    asked = refuse(monkeypatch, raw)
    code, _, err = run(access, *(a for i in range(11) for a in ("--tag", f"k{i}")))
    assert code == 1 and "a file has at most 10 tags and this asks for 11 together" in err and not asked


def test_many_near_tags_and_many_unread_files_are_cut_short(monkeypatch):
    access, raw = made({f"f{i}.csv": {"env": f"v{i}"} for i in range(8)})
    assert "env=v0, env=v1, env=v2, env=v3, env=v4 and 3 more." in text(access, "--tag", "env=x")
    refuse(monkeypatch, raw)
    assert "f0.csv, f1.csv, f2.csv, f3.csv, f4.csv and 3 more." in text(access, "--tag", "env=x")


# ------------------------------------------------------------------------------------------- odd characters

@pytest.mark.parametrize("key, value", [
    ("日本語", "Zürich"), ("a=b", "c=d"), ("a=b", ""), ("cost center", "a b"), ("path", "/x:y@z+1.-_"), ("k" * 128, "v" * 256),
    ("𠮷", "𠮷"), ("trailing", "x ")])
def test_every_tag_s3_takes_can_be_asked_for(key, value):
    access, _ = made({"odd.csv": {key: value}, "other.csv": {"other": "x"}})
    for asked in (key, f"{key}={value}"):
        page = doc(access, "--tag", asked)
        assert names(page) == ["odd.csv"] and page["files"][0]["tags"] == {key: value}


def test_a_separate_accent_is_the_letter_it_makes_and_spaces_are_quoted():
    access, _ = made({"a.csv": {"café": "a b"}})
    assert 'tag "café=a b"' in text(access, "--tag", "cafe" + ACCENT + "=a b")


def test_a_tag_that_differs_only_in_capitals_spaces_or_value_is_named():
    access, _ = made({"a.csv": {"Env": "Prod"}, "b.csv": {"env ": "dev"}, "c.csv": {"team": "x"}})
    said = text(access, "--tag", "env=prod")
    assert "No file on this page has env=prod (3 files looked at)." in said
    assert 'Tags are matched letter for letter. Close to it on this page: Env=Prod, "env =dev".' in said
    assert doc(access, "--tag", "Env=Prod")["tag_filter"]["near"] == []


@pytest.mark.parametrize("asked, words", [
    ("", "give the tag's key"), ("=crm", "give the tag's key"), (" =crm", "give the tag's key"),
    ("aws:x=1", "keys starting with aws: are AWS's own"), ("AWS:x", "keys starting with aws: are AWS's own"),
    ("env=*", "a value may use letters"), ("a*b", "a key may use letters"), ("k" * 129, "at most 128"),
    ("k=" + "v" * 257, "at most 256"), ("k=a\nb", "U+000A"), ("k=" + chr(0xD800), "U+D800")])
def test_a_tag_no_file_can_have_is_refused_in_plain_words_before_s3_is_asked(asked, words, monkeypatch):
    access, raw = made(FILES)
    reads = refuse(monkeypatch, raw)
    code, out, err = run(access, "--tag", asked)
    assert code == 1 and not out and not reads
    assert err.startswith("Refused: tag: ") and words in err and err.count("\n") == 1


def test_aws_own_tags_are_never_shown():
    class Theirs:
        def get_object_tagging(self, **kw):
            return {"TagSet": [{"Key": "aws:made-up", "Value": "x"}, {"Key": "env"}]}
    page = {"files": [{"key": "a", "name": "a"}], "folders": [], "versions": False}
    T.narrow(Theirs(), BUCKET, ACCOUNT, page, ["env"])
    assert page["files"][0]["tags"] == {"env": ""}


def test_a_directory_bucket_has_no_file_tags():
    code, _, err = run(made({})[0], "--tag", "env", bucket="crm--use1-az4--x-s3")
    assert code == 1 and "Files in a directory bucket cannot have tags: leave out --tag." in err


# ------------------------------------------------------------------------------------------- a refused read

@pytest.mark.parametrize("code", ["AccessDenied", "403"])
def test_files_whose_tags_may_not_be_read_are_named_never_taken_for_untagged(code, monkeypatch):
    access, raw = made(FILES)
    refuse(monkeypatch, raw, "b.csv", "c.csv", code=code)
    page = doc(access, "--tag", "project")
    assert names(page) == ["a.csv"]
    assert page["tag_filter"]["not_read"] == ["b.csv", "c.csv"] and page["tag_filter"]["no_tags"] == 0
    said = text(access, "--tag", "project")
    assert ("Your sign-in may not read the tags of 2 files, so they may match too: b.csv, c.csv. Reading them takes "
            "s3:GetObjectTagging, which of the tw-s3 grants only admin gives; ask the bucket's owner.") in said
    assert "No file whose tags could be read has team (4 files looked at)." in text(access, "--tag", "team")


def test_when_every_read_is_refused_it_does_not_say_that_nothing_has_the_tag(monkeypatch):
    access, raw = made({"a.csv": {"project": "crm"}})
    refuse(monkeypatch, raw)
    said = text(access, "--tag", "project")
    assert "Your sign-in may not read the tags of 1 file, so it may match too: a.csv." in said
    assert "No file" not in said and "any tags" not in said and "AccessDenied" not in said


def test_a_file_deleted_meanwhile_is_counted_and_another_failure_is_not_hidden(monkeypatch):
    access, raw = made(FILES)
    refuse(monkeypatch, raw, "b.csv", code="NoSuchKey")
    assert "1 file went away while the tags were read." in text(access, "--tag", "team")
    monkeypatch.undo()
    refuse(monkeypatch, raw, "b.csv", code="InternalError")
    code, out, err = run(access, "--tag", "team")
    assert code == 1 and not out and err


def test_the_grant_named_in_the_words_is_the_one_that_reads_tags():
    from tidewater_s3.grants import MODES
    assert [m for m, actions in MODES.items() if "s3:GetObjectTagging" in actions] == ["admin"]
    assert not any("s3:GetObjectVersionTagging" in actions for actions in MODES.values())


# ------------------------------------------------------------------------------------------- versions and pages

def test_with_versions_a_file_is_listed_whole_when_one_version_has_the_tag(monkeypatch):
    access, raw = made({"a.csv": {"env": "old"}, "b.csv": {"env": "new"}})
    raw.put_object(Bucket=BUCKET, Key="a.csv", Body=b"y")
    raw.delete_object(Bucket=BUCKET, Key="a.csv")
    page = doc(access, "--versions", "--tag", "env=old")
    versions = page["files"][0]["versions"]         # the two uploads are of the same second, so in any order
    assert names(page) == ["a.csv"] and versions[0]["deleted"] and versions[0]["tags"] is None
    assert sorted((v["tags"] for v in versions[1:]), key=len) == [{}, {"env": "old"}]
    said = text(access, "--versions", "--tag", "env=old")
    assert ", no tags" in said and ", tag env=old" in said and "2 versions, 1 delete marker" in said
    refuse(monkeypatch, raw)
    assert "s3:GetObjectVersionTagging, which no tw-s3 grant gives" in text(access, "--versions", "--tag", "env=old")


def test_one_page_is_looked_at_and_the_listing_says_so():
    access, _ = made({"a.csv": {}, "b.csv": {"env": "x"}})
    said = text(access, "--limit", "1", "--tag", "env")
    assert "--tag looked at this page only." in said and "--after" in said


def test_agreeing_to_pay_covers_the_tag_read():
    class Theirs:
        def get_object_tagging(self, **kw):
            assert kw["RequestPayer"] == "requester"
            return {"TagSet": [], "RequestCharged": "requester"}
    agreed = F.Agreed(Theirs())
    assert agreed.get_object_tagging(Bucket=BUCKET, Key="a") and agreed.charged


def test_wanted_takes_no_file_tags_for_none_asked():
    assert T.wanted([]) == []
    with pytest.raises(PlanRefused):
        T.wanted(["env", ""])


def test_the_sample_has_files_to_try_it_on():
    out = io.StringIO()
    assert main(["files", "crm-prod-use1-k3x9", "reports/", "--tag", "project=crm", "--sample"], out=out, err=out,
                inp=typed_in("")) == 0
    assert "2026-11.csv" in out.getvalue() and "1 of 2 files on this page has project=crm." in out.getvalue()
