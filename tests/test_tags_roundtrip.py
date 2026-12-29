"""Bucket and file tags keep every key and value through a read, an edit and a copy, and a set S3 would refuse is
refused in plain words before any call.

Runs on the sample's made-up account, and on Moto in the extra run (TW_S3_TEST_MOTO=1), where real boto3 requests are
encoded and parsed. Offline either way. Moto, like some S3-compatible stores, answers a tag with no value without its
Value; it does not refuse a 51st tag, so the tool has to.
"""

import json
from datetime import datetime, timezone
from urllib.parse import quote, urlencode

import pytest

from tidewater_s3 import files as F
from tidewater_s3 import tags as T
from tidewater_s3.check import search_fields
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.sample import SampleAws
from tidewater_s3.settings import Settings
from tidewater_s3.systemtags import read_set

from test_large_copy import BUCKET as FILES_BUCKET
from test_large_copy import KEY, LIMIT, MOTO, place  # noqa: F401
from test_s3_round_trip import backend, run  # noqa: F401  (the fixture: Moto, or the sample with no network)
from test_tags import ask, bucket, live_tags, make_sample, service_for, tagging

BUCKET = "example-made-by-hand"
# What people and other tools put on a bucket: no value, other scripts, every sign S3 takes, the longest, spaces at the
# ends, two keys apart only in letter case, and a key that starts like the tool's own.
PEOPLE = {"empty": "", "żółw": "ąę ść", "signs + - = . _ : / @": "a+b=c:d/e@f.g_h-i", "k" * 128: "v" * 256,
          " spaces ": " kept ", "project-code": "x", "Project-Code": "y", "Twitter": "example", "雪": "日本"}
if MOTO:
    del PEOPLE[" spaces "]      # Moto takes the spaces at the ends off when it reads a request; S3 is not known to
ADOPT = ["adopt", BUCKET, "--owner", "sales", "--env", "dev", "--sensitivity", "internal", "--retention", "30",
         "--confirm", BUCKET]


class Place:
    def __init__(self, aws, raw):
        self.aws, self.raw = aws, raw

    def set(self, tags):
        self.raw.put_bucket_tagging(Bucket=BUCKET, Tagging={"TagSet": [{"Key": k, "Value": v} for k, v in tags.items()]})

    def tags(self):
        return read_set(self.raw.get_bucket_tagging(Bucket=BUCKET)["TagSet"])

    def versioning(self):
        return self.raw.get_bucket_versioning(Bucket=BUCKET).get("Status")

    def tw(self, *argv, want=0):
        code, doc, err = run(self.aws, *argv)
        assert code == want, (argv, doc, err)
        return doc

    def refused(self, *argv):
        before = self.tags()
        doc = self.tw(*argv, want=1)
        assert doc["error"] == "refused" and self.tags() == before, doc
        return doc["message"]


@pytest.fixture
def hand(backend, tmp_path, monkeypatch):  # noqa: F811
    settings = tmp_path / "settings.toml"
    settings.write_text(f'regions = ["us-east-1"]\nstate_dir = "{tmp_path / "state"}"\n', encoding="utf-8")
    monkeypatch.setenv("TW_S3_SETTINGS", str(settings))
    if backend is None:
        import boto3
        aws, raw = None, boto3.client("s3", region_name="us-east-1")
    else:
        aws = SampleAws(backend)
        raw = aws.s3("us-east-1")
    raw.create_bucket(Bucket=BUCKET)
    return Place(aws, raw)


def people(tags):
    return {k: v for k, v in tags.items() if k in PEOPLE}


# ------------------------------------------------------------ a bucket's tags

def test_every_tag_stays_through_adopt_and_each_kind_of_change(hand):
    hand.set(PEOPLE)
    hand.tw(*ADOPT, "--apply")
    assert people(hand.tags()) == PEOPLE
    role = "arn:aws:iam::111122223333:role/reports" if hand.aws else "arn:aws:iam::123456789012:role/reports"
    for argv in (["change", BUCKET, "--retention", "60"], ["limit", BUCKET, "5"], ["grant", BUCKET, role, "read"],
                 ["revoke", BUCKET, role, "read"], ["limit", BUCKET, "off"],
                 ["empty", BUCKET, "--confirm", BUCKET], ["empty", BUCKET, "--stop"]):
        hand.tw(*argv, "--apply")
        assert people(hand.tags()) == PEOPLE, argv
    hand.tw("change", BUCKET, "--tag", "new=1", "--tag", "bare", "--remove-tag", "empty", "--apply")
    after = hand.tags()
    assert after["new"] == "1" and after["bare"] == "" and "empty" not in after
    assert people(after) == {k: v for k, v in PEOPLE.items() if k != "empty"}


def test_a_repair_keeps_every_tag(hand, tmp_path):
    hand.set(PEOPLE)
    hand.tw(*ADOPT, "--apply")
    hand.raw.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Suspended"})
    had = hand.tags()
    doc = hand.tw("check", "--fix-plan", "--plan-dir", str(tmp_path / "plans"), want=3)
    [entry] = [b for b in doc["buckets"] if b["bucket"] == BUCKET]
    assert people(entry["tags"]) == PEOPLE      # the check shows them all
    hand.tw("apply", doc["plan_files"][BUCKET], "--confirm", BUCKET)
    assert hand.versioning() == "Enabled" and hand.tags() == had


def test_adopt_names_the_tags_it_overwrites_and_keeps_a_description(hand):
    hand.set({"Owner": "Example Person", "Folders": "A B", "Description": "weekly figures", "Team": "web"})
    doc = hand.tw(*ADOPT)
    [note] = [n for n in doc["plan"]["notes"] if n.startswith("Tags under names")]
    assert "Owner goes from 'Example Person' to 'sales'" in note and "Folders ('A B') is removed" in note
    assert "Description" not in note and "Team" not in note
    hand.tw(*ADOPT, "--apply")
    after = hand.tags()
    assert after["Description"] == "weekly figures" and after["Team"] == "web" and "Folders" not in after
    hand.set({"Team": "web"})
    assert not any(n.startswith("Tags under names") for n in hand.tw(*ADOPT)["plan"]["notes"])


def fill(hand, total):
    have = hand.tags()
    hand.set({**have, **{f"n{i}": "x" for i in range(total - len(have))}})
    assert len(hand.tags()) == total


def test_a_full_bucket_is_refused_before_any_call(hand):
    """Adopt and empty used to find out from S3, at their last call, with the other settings already changed."""
    hand.set({f"k{i}": "v" for i in range(48)})
    words = hand.refused(*ADOPT, "--apply")
    assert "A bucket can have 50 tags. This one would have 53. In AWS, remove 3 tags you don't need" in words
    assert hand.versioning() is None
    hand.set({"Team": "web"})
    hand.tw(*ADOPT, "--apply")
    fill(hand, 50)
    rules = hand.raw.get_bucket_lifecycle_configuration(Bucket=BUCKET)["Rules"]
    for argv in (["empty", BUCKET, "--confirm", BUCKET], ["change", BUCKET, "--tag", "one-more=1"],
                 ["limit", BUCKET, "5"]):
        assert "S3 allows 50 tags on a bucket" in hand.refused(*argv, "--apply"), argv
    assert hand.raw.get_bucket_lifecycle_configuration(Bucket=BUCKET)["Rules"] == rules
    hand.tw("change", BUCKET, "--tag", "one-more=1", "--remove-tag", "n0", "--apply")      # one out, one in
    hand.tw("change", BUCKET, "--tag", "one-more=2", "--apply")                            # a new value needs no room
    assert len(hand.tags()) == 50 and hand.tags()["one-more"] == "2"


@pytest.mark.parametrize("tag, words", [
    ("aws:made-up=1", "kept by AWS"), ("AWS:made-up=1", "kept by AWS"), ("k" * 129 + "=1", "at most 128 characters"),
    ("k=" + "v" * 257, "at most 256 characters"), ("a,b=1", "a key may use"), ("k=a<b", "a value may use"),
    ("=1", "no key"), ("Owner=sales", "set by the tool"), ("TwNetwork=x", "set by the tool"),
    ("TwMadeUp=x", "set by the tool"), ("TwSizeLimitGB=5", "Size limit")])
def test_a_bad_tag_is_refused_plainly_and_nothing_changes(hand, tag, words):
    hand.set(PEOPLE)
    hand.tw(*ADOPT, "--apply")
    assert words in hand.refused("change", BUCKET, "--tag", "good=1", "--tag", tag, "--apply")


def test_the_same_key_twice_is_refused(hand):
    hand.tw(*ADOPT, "--apply")
    assert "a is there twice" in hand.refused("change", BUCKET, "--tag", "a=1", "--tag", "a=2", "--apply")


# ------------------------------------------------------------ the Change form

@pytest.fixture
def sample(tmp_path, monkeypatch):
    made = make_sample(tmp_path, monkeypatch)
    yield made
    made.close()


def change(service, name, **fields):
    return ask(service, "POST", "/v1/plan", {"type": "s3_bucket", "action": "change", "bucket": name, "fields": fields})


def test_the_change_form_sent_back_as_drawn_changes_no_tag(sample):
    service, name = service_for(sample), bucket(sample, "crm-prod")
    had = {**live_tags(sample, name), **PEOPLE, "odd,key": "a;b"}      # a sign this tool would not write itself
    sample.aws.world.buckets[name]["config"]["tagging"] = {"TagSet": [{"Key": k, "Value": v} for k, v in had.items()]}
    status, form = ask(service, "GET", f"/v1/forms/s3_bucket_change?bucket={name}")
    assert status == 200, form
    [field] = [f for f in form["fields"] if f["key"] == "own_tags"]
    assert {r["key"]: r["value"] for r in field["rows"]}.items() >= PEOPLE.items()
    status, doc = change(service, name, own_tags=field["rows"])
    assert status == 200 and not doc["plan"]["calls"], doc
    rows = [{**r, "value": "other"} if r["key"] == "empty" else r for r in field["rows"] if r["key"] != "Twitter"]
    status, doc = change(service, name, own_tags=rows)
    assert status == 200, doc
    assert tagging(doc["plan"]) == {**{k: v for k, v in had.items() if k != "Twitter"}, "empty": "other"}


def test_rows_already_there_are_kept_and_changed_ones_checked():
    now = {" a ": " b ", "odd,key": "c;d"}
    assert T.check([("a", "b"), ("odd,key", "c;d")], Settings(), now=now) == now
    for rows, words in (([("odd,key", "new")], "a key may use"), ([("a", "b"), ("a", "b")], "a is there twice")):
        with pytest.raises(PlanRefused) as e:
            T.check(rows, Settings(), now=now)
        assert words in e.value.problems["tags"]


def test_a_persons_tag_that_starts_with_tw_is_shown():
    shown = search_fields({"Twitter": "a", "Two-year": "b", "TwScan": "all", "TwSizeLimitGB": "5"})
    assert shown["tags"] == {"Twitter": "a", "Two-year": "b"}


# ------------------------------------------------------------ a file's tags

FILE_TAGS = {"empty": "", "żółw": "ąę ść", "signs + - = . _ : / @": "a+b=c:d/e@f", " spaces ": " kept ",
             "k" * 128: "v" * 256, **{f"t{i}": str(i) for i in range(5)}}      # 10, S3's limit for a file


@pytest.mark.skipif(not MOTO, reason="needs Moto (TW_S3_TEST_MOTO=1): the sample's files hold no tags")
@pytest.mark.parametrize("size", [LIMIT, LIMIT + 8], ids=["one copy", "in parts"])
def test_a_restored_file_has_every_tag_of_the_old_version(place, size):  # noqa: F811
    assert len(FILE_TAGS) == 10
    old = place.put(bytes(size), Tagging=urlencode(FILE_TAGS, quote_via=quote))
    new = place.put(b"newer", Tagging="other=1")
    assert place.restore(old)[0] == 0

    def tags(**version):
        return read_set(place.raw.get_object_tagging(Bucket=FILES_BUCKET, Key=KEY, **version)["TagSet"])
    assert tags() == tags(VersionId=old) == FILE_TAGS and tags(VersionId=new) == {"other": "1"}


def test_a_copy_in_parts_is_given_every_tag(place):  # noqa: F811
    old = place.put(bytes(LIMIT + 8), Tagging="a=1")
    real = place.files.client

    def client(service, region):
        made = real(service, region)
        if service == "s3":
            made.inner = Tagged(made.inner)
        return made
    place.files.client = client
    place.restore(old)
    [sent] = place.last.named("create_multipart_upload")
    assert sent["Tagging"] == urlencode(FILE_TAGS, quote_via=quote)


class Tagged:
    """A files client that answers a full tag set, the empty value left out as Moto does."""

    def __init__(self, inner):
        self._inner = inner

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def get_object_tagging(self, **kw):
        return {"TagSet": [{"Key": k, **({"Value": v} if v else {})} for k, v in FILE_TAGS.items()]}
