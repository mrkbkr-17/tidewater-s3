"""Bucket and object tags at S3's limits: count, length (UTF-16), characters and empty values.
Offline: the sample's made-up account and the made-up files (SampleFiles).

The stand-in AWS now refuses a bucket or file tag set S3 would refuse (count, key and value lengths, characters,
empty keys, empty values taken, duplicate keys, aws: keys), a new bucket too full of tags is refused before AWS is
asked anything, and a restore over 5 GB refuses file tags that would not fit S3's 8 KB of request headers before any
copy call.
"""

from __future__ import annotations

import io
from datetime import datetime, timezone
from urllib.parse import quote, urlencode

import pytest

from tidewater_s3 import asked
from tidewater_s3 import cli
from tidewater_s3 import files as F
from tidewater_s3 import tags as T
from tidewater_s3 import web as WEB
from tidewater_s3.recipe import BucketRequest, PlanRefused, build_plan, check_request, new_tag_problem, tags_for
from tidewater_s3.sample import ACCOUNT, FakeS3, SampleError, World
from tidewater_s3.settings import Settings, SettingsError, from_dict
from tidewater_s3.shown import length as shown_length
from tidewater_s3.systemtags import read_set

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
BUCKET = "example-tag-limits"
KEY = "reports/a file+é.bin"
RARE = chr(0x20BB7)             # a Chinese letter outside the first 65,536: two places in UTF-16
WIDE = chr(0x3000)              # ideographic space
ACCENT = chr(0x301)


def req(**kw):
    base = dict(owner="sales", purpose="", environment="dev", sensitivity="internal", retention_days=30,
                region="us-east-1", scope="personal")
    base.update(kw)
    return BucketRequest(**base)


# ------------------------------------------------------------ bucket tags: the stand-in AWS at S3's limits

@pytest.fixture
def world():
    w = World(ACCOUNT, lambda: NOW)
    w.add(BUCKET, "us-east-1")
    return w


@pytest.fixture
def s3(world):
    return FakeS3(world, "us-east-1")


def put_tags(s3, pairs):
    return s3.put_bucket_tagging(Bucket=BUCKET, Tagging={"TagSet": [{"Key": k, "Value": v} for k, v in pairs]})


def test_the_sample_takes_bucket_tags_at_s3s_limits(s3):
    assert shown_length(RARE * 64) == 128 and shown_length(RARE * 128) == 256
    pairs = [("k" * 128, "v" * 256), (RARE * 64, RARE * 128), ("empty", ""), ("żółw", "ąę ść"),
             ("signs + - = . _ : / @", "a+b=c:d/e@f")]
    put_tags(s3, pairs)
    assert read_set(s3.get_bucket_tagging(Bucket=BUCKET)["TagSet"]) == dict(pairs)


def test_the_sample_takes_empty_values_and_reads_a_missing_value_as_empty(s3):
    put_tags(s3, [("empty", ""), ("bare", "")])
    assert read_set(s3.get_bucket_tagging(Bucket=BUCKET)["TagSet"]) == {"empty": "", "bare": ""}
    s3.put_bucket_tagging(Bucket=BUCKET, Tagging={"TagSet": [{"Key": "empty"}]})
    assert read_set(s3.get_bucket_tagging(Bucket=BUCKET)["TagSet"]) == {"empty": ""}


def test_the_sample_takes_50_bucket_tags_and_refuses_51(s3):
    put_tags(s3, [(f"k{i}", "v") for i in range(50)])
    assert len(s3.get_bucket_tagging(Bucket=BUCKET)["TagSet"]) == 50
    with pytest.raises(SampleError) as e:
        put_tags(s3, [(f"k{i}", "v") for i in range(51)])
    assert e.value.response["Error"]["Code"] == "BadRequest" and "cannot be greater than 50" in str(e.value)


@pytest.mark.parametrize("pairs, said", [
    ([("", "x")], "cannot be empty"),
    ([("k" * 129, "x")], "at most 128"),
    ([("k", "v" * 257)], "at most 256"),
    ([(RARE * 65, "x")], "at most 128"),
    ([("k", RARE * 129)], "at most 256"),
    ([("bad*key", "x")], "a key may use"),
    ([("key", "a<b")], "a value may use"),
    ([("bad,key", "x")], "a key may use"),
    ([("key", "a;b")], "a value may use"),
    ([("日" + WIDE + "本", "x")], "not U+3000"),
    ([("😀", "x")], "not 😀"),
    ([("a", "1"), ("a", "2")], "Duplicate tag key"),
    ([("aws:made-up", "1")], "aws:"),
], ids=["empty key", "key 129", "value 257", "key UTF-16 130", "value UTF-16 258", "bad key char",
        "bad value char", "comma key", "semicolon value", "wide space", "emoji", "duplicate", "aws key"])
def test_the_sample_refuses_bucket_tags_s3_would_refuse(s3, pairs, said):
    with pytest.raises(SampleError) as e:
        put_tags(s3, pairs)
    assert e.value.response["Error"]["Code"] == "InvalidTag" and said in str(e.value)


def test_the_sample_takes_a_separate_accent_as_the_letter_it_makes(s3):
    put_tags(s3, [("cafe" + ACCENT, "Zu" + chr(0x308) + "rich")])
    assert read_set(s3.get_bucket_tagging(Bucket=BUCKET)["TagSet"]) == {"cafe" + ACCENT: "Zu" + chr(0x308) + "rich"}


# ------------------------------------------------------------ bucket tags: settings and tool-written tags

def test_extra_tags_are_held_to_s3s_count_length_and_characters():
    assert from_dict({"extra_tags": {RARE * 64: "v", "k": RARE * 128}}).extra_tags == {RARE * 64: "v", "k": RARE * 128}
    assert from_dict({"extra_tags": {"日本語": "Zürich", "ключ": ""}}).extra_tags == {"日本語": "Zürich", "ключ": ""}
    for data, said in [
        ({"extra_tags": {RARE * 65: "v"}}, "at most 128 characters and this one has 130"),
        ({"extra_tags": {"k": RARE * 129}}, "at most 256 characters and this one has 258"),
        ({"extra_tags": {"k" * 129: "v"}}, "at most 128 characters and this one has 129"),
        ({"extra_tags": {"k": "v" * 257}}, "at most 256 characters and this one has 257"),
        ({"extra_tags": {"bad*key": "v"}}, "not a valid tag"),
        ({"extra_tags": {"k": "a<b"}}, "at most 256"),
        ({"required_tags": [RARE * 65]}, "at most 128 characters and this one has 130"),
        ({"tag_suggestions": ["k" + WIDE]}, "not a tag key"),
    ]:
        with pytest.raises(SettingsError, match=said):
            from_dict(data)


def test_extra_tags_in_another_script_and_a_separate_accent_reach_the_plan_as_s3_takes_them():
    s = from_dict({"extra_tags": {"日本語": "Zürich", "Team": "cafe" + ACCENT}})
    plan = build_plan(req(), s, ACCOUNT)
    [call] = [c for c in plan.calls if c.operation == "PutBucketTagging"]
    tags = read_set(call.parameters["Tagging"]["TagSet"])
    assert tags["日本語"] == "Zürich" and tags["Team"] == "café"


def test_new_bucket_tags_over_50_name_the_setting_or_how_many_to_keep():
    assert "take some out of extra_tags first" in new_tag_problem(
        None, req(), Settings(extra_tags={f"e{i}": "v" for i in range(45)}))
    own = {f"k{i}": "v" for i in range(45)}
    why = new_tag_problem(own, req(), Settings())
    assert "S3 allows 50 tags on a bucket" in why and "keep 44 of your own at most" in why
    assert new_tag_problem({f"k{i}": "v" for i in range(44)}, req(), Settings()) is None


class Touched(BaseException):
    """AWS was asked something. Not an Exception, so the tool cannot swallow it."""


class NoAws:
    sample = False
    profile = None

    def __getattr__(self, name):
        raise Touched(name)


def test_a_new_bucket_over_50_tags_is_refused_before_any_aws_call(tmp_path):
    base = req()
    tool_tags = tags_for(base, Settings())
    own = 50 - len(tool_tags) + 1
    argv = ["new", "--owner", "sales", "--environment", "dev", "--sensitivity", "internal", "--retention", "30"]
    for i in range(own):
        argv += ["--tag", f"k{i}=v"]
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(argv, aws=NoAws(), out=out, err=err, inp=io.StringIO())
    said = out.getvalue() + err.getvalue()
    assert code == 1 and "S3 allows 50 tags on a bucket" in said and "of your own at most" in said


def test_the_console_create_form_refuses_over_50_tags_while_asking_nothing_of_aws():
    class Tool:
        s = Settings()

    fields = {"tags": [{"key": f"k{i}", "value": "v"} for i in range(45)], "kind": "general"}
    own, problems = WEB.BucketsTool._new_tags(Tool(), req(), fields)
    assert len(own) == 45 and "S3 allows 50 tags on a bucket" in problems["tags"]


def test_description_is_a_tool_tag_at_s3s_value_limit():
    assert check_request(req(description=RARE * 128), Settings()).description == RARE * 128
    with pytest.raises(PlanRefused, match="up to 256"):
        check_request(req(description=RARE * 129), Settings())


def test_the_change_form_refuses_duplicate_new_tags_before_the_bucket_is_read():
    with pytest.raises(PlanRefused, match="is there twice"):
        asked.change(Settings(), own_tags=[{"key": "a", "value": "1"}, {"key": "a", "value": "2"}])


# ------------------------------------------------------------ object tags: the stand-in files

LIMIT_TAGS = {"k" * 128: "v" * 256, "empty": "", "signs + - = . _ : / @": "a+b=c:d/e@f",
              RARE * 64: RARE * 128, **{f"t{i}": str(i) for i in range(6)}}
PART_TAGS = {"k" * 128: "v" * 256, "empty": "", "signs + - = . _ : / @": "a+b=c:d/e@f",
             "żółw": "ąę ść", "night": "owl", "notes": "x  y", "upper": "Case", **{f"t{i}": str(i) for i in range(3)}}


def tagging_header(tags):
    return urlencode(list(tags.items()), quote_via=quote)


def files_for():
    return F.SampleFilesAccess(ACCOUNT, [BUCKET], NOW)


def get_tags(raw, key, version=""):
    kw = {"VersionId": version} if version else {}
    return read_set(raw.get_object_tagging(Bucket=BUCKET, Key=key, **kw)["TagSet"])


def test_the_stand_in_files_keep_object_tags_at_s3s_limits():
    assert len(LIMIT_TAGS) == 10
    raw = F.SampleFiles([BUCKET], NOW)
    raw.put_object(Bucket=BUCKET, Key="a.bin", Body=b"x", Tagging=tagging_header(LIMIT_TAGS))
    assert get_tags(raw, "a.bin") == LIMIT_TAGS
    raw.copy_object(Bucket=BUCKET, Key="b.bin", CopySource={"Bucket": BUCKET, "Key": "a.bin"})
    assert get_tags(raw, "b.bin") == LIMIT_TAGS
    raw.copy_object(Bucket=BUCKET, Key="c.bin", CopySource={"Bucket": BUCKET, "Key": "a.bin"},
                    TaggingDirective="REPLACE", Tagging="new=1&empty=")
    assert get_tags(raw, "c.bin") == {"new": "1", "empty": ""}
    raw.put_object_tagging(Bucket=BUCKET, Key="c.bin", Tagging={"TagSet": [{"Key": "p", "Value": ""}]})
    assert get_tags(raw, "c.bin") == {"p": ""}
    raw.delete_object_tagging(Bucket=BUCKET, Key="c.bin")
    assert get_tags(raw, "c.bin") == {}


def test_the_stand_in_multipart_upload_keeps_object_tags():
    raw = F.SampleFiles([BUCKET], NOW)
    raw.PART_FLOOR = 1
    upload = raw.create_multipart_upload(Bucket=BUCKET, Key="big.bin", Tagging=tagging_header(PART_TAGS))["UploadId"]
    etag = raw.upload_part(Bucket=BUCKET, Key="big.bin", UploadId=upload, PartNumber=1, Body=b"abc")["ETag"]
    raw.complete_multipart_upload(Bucket=BUCKET, Key="big.bin", UploadId=upload,
                                  MultipartUpload={"Parts": [{"PartNumber": 1, "ETag": etag}]})
    assert get_tags(raw, "big.bin") == PART_TAGS


@pytest.mark.parametrize("tags", [
    {f"t{i}": "v" for i in range(11)},
    {"k" * 129: "v"},
    {"k": "v" * 257},
    {RARE * 65: "v"},
    {"k": RARE * 129},
    {"": "v"},
    {"aws:made-up": "v"},
    {"bad*key": "v"},
    {"key": "a<b"},
    {"日" + WIDE + "本": "v"},
    {"😀": "v"},
], ids=["11 tags", "key 129", "value 257", "key UTF-16 130", "value UTF-16 258", "empty key", "aws key",
        "bad key char", "bad value char", "wide space", "emoji"])
def test_the_stand_in_refuses_object_tags_s3_would_refuse(tags):
    raw = F.SampleFiles([BUCKET], NOW)
    with pytest.raises(SampleError) as e:
        raw.put_object(Bucket=BUCKET, Key="bad.bin", Body=b"x", Tagging=tagging_header(tags))
    assert e.value.response["Error"]["Code"] == "InvalidTag" and e.value.response["Error"]["Message"]
    assert raw.list_object_versions(Bucket=BUCKET, Prefix="bad.bin").get("Versions", []) == []


def test_the_stand_in_refuses_duplicate_object_tags():
    raw = F.SampleFiles([BUCKET], NOW)
    with pytest.raises(SampleError) as e:
        raw.put_object(Bucket=BUCKET, Key="dup.bin", Body=b"x", Tagging="a=1&a=2")
    assert "two tags" in str(e.value)
    with pytest.raises(SampleError):
        raw.create_multipart_upload(Bucket=BUCKET, Key="dup.bin", Tagging="a=1&a=2")
    raw.put_object(Bucket=BUCKET, Key="ok.bin", Body=b"x", Tagging="a=1")
    with pytest.raises(SampleError):
        raw.copy_object(Bucket=BUCKET, Key="dup.bin", CopySource={"Bucket": BUCKET, "Key": "ok.bin"},
                        TaggingDirective="REPLACE", Tagging="a=1&a=2")
    with pytest.raises(SampleError):
        raw.put_object_tagging(Bucket=BUCKET, Key="ok.bin",
                               Tagging={"TagSet": [{"Key": f"t{i}", "Value": "v"} for i in range(11)]})


# ------------------------------------------------------------ object tags: restore copies them within limits

def restore(files, key, version):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(["restore", BUCKET, key, version], out=out, err=err, inp=io.StringIO(), files=files)
    return code, out.getvalue(), err.getvalue()


@pytest.mark.parametrize("body, parts", [(b"0123456789", 1), (b"0123456789abcdefgh", 5)], ids=["one copy", "in parts"])
def test_restore_keeps_object_tags_single_and_in_parts(monkeypatch, body, parts):
    monkeypatch.setattr(F, "COPY_MAX_BYTES", 10)
    monkeypatch.setattr(F, "COPY_PART_SIZE", 4)
    files = files_for()
    raw = files.client("s3", "us-east-1")
    tags = LIMIT_TAGS if parts == 1 else PART_TAGS
    old = raw.put_object(Bucket=BUCKET, Key=KEY, Body=body, Tagging=tagging_header(tags))["VersionId"]
    raw.put_object(Bucket=BUCKET, Key=KEY, Body=b"newer")
    code, out, err = restore(files, KEY, old)
    assert code == 0, err
    page = raw.list_object_versions(Bucket=BUCKET, Prefix=KEY)["Versions"]
    assert get_tags(raw, KEY, page[-1]["VersionId"]) == tags
    assert get_tags(raw, KEY, old) == tags


class NoCopy(F.SampleFiles):
    """Made-up files that fail a test if anything is copied: the refusal must come before any copy call."""

    def create_multipart_upload(self, *a, **k):
        raise AssertionError("create_multipart_upload was called")

    def upload_part_copy(self, *a, **k):
        raise AssertionError("upload_part_copy was called")

    def copy_object(self, *a, **k):
        raise AssertionError("copy_object was called")


def test_restore_in_parts_refuses_tags_too_long_for_s3s_headers_before_any_copy_call(monkeypatch):
    monkeypatch.setattr(F, "COPY_MAX_BYTES", 10)
    monkeypatch.setattr(F, "COPY_PART_SIZE", 4)
    files = files_for()
    raw = NoCopy([BUCKET], NOW)
    files.files = raw
    long_tags = {f"k{i}": "雪" * 256 for i in range(10)}      # each value at S3's 256 limit, 9 bytes encoded a letter
    assert len(tagging_header(long_tags)) > F.TAGGING_HEADER_MAX
    old = raw.put_object(Bucket=BUCKET, Key=KEY, Body=b"0123456789abcdefgh",
                         Tagging=tagging_header(long_tags))["VersionId"]
    raw.put_object(Bucket=BUCKET, Key=KEY, Body=b"newer")
    code, out, err = restore(files, KEY, old)
    assert code == 1 and "too long to carry through the restore in parts" in err and "8 KB" in err and "Nothing was changed" in err
    assert len(raw.list_object_versions(Bucket=BUCKET, Prefix=KEY)["Versions"]) == 2
    assert raw.list_multipart_uploads(Bucket=BUCKET, Prefix=KEY).get("Uploads", []) == []


def test_restore_single_copy_takes_long_tags_with_no_header_limit(monkeypatch):
    monkeypatch.setattr(F, "COPY_MAX_BYTES", 10)
    monkeypatch.setattr(F, "COPY_PART_SIZE", 4)
    files = files_for()
    raw = files.client("s3", "us-east-1")
    long_tags = {f"k{i}": "雪" * 256 for i in range(10)}
    assert len(tagging_header(long_tags)) > F.TAGGING_HEADER_MAX
    old = raw.put_object(Bucket=BUCKET, Key=KEY, Body=b"0123456789",
                         Tagging=tagging_header(long_tags))["VersionId"]
    raw.put_object(Bucket=BUCKET, Key=KEY, Body=b"newer")
    code, out, err = restore(files, KEY, old)
    assert code == 0, err
    newest = raw.list_object_versions(Bucket=BUCKET, Prefix=KEY)["Versions"][-1]
    assert get_tags(raw, KEY, newest["VersionId"]) == long_tags


class TooManyTags(NoCopy):
    """A source version whose tag set has more than S3 allows (as a broken S3-compatible store might answer)."""

    def get_object_tagging(self, Bucket, Key, VersionId="", **kw):
        return {"TagSet": [{"Key": f"t{i}", "Value": "v"} for i in range(11)]}


def test_restore_in_parts_refuses_more_than_10_source_tags_before_any_copy_call(monkeypatch):
    monkeypatch.setattr(F, "COPY_MAX_BYTES", 10)
    monkeypatch.setattr(F, "COPY_PART_SIZE", 4)
    files = files_for()
    raw = TooManyTags([BUCKET], NOW)
    files.files = raw
    old = raw.put_object(Bucket=BUCKET, Key=KEY, Body=b"0123456789abcdefgh")["VersionId"]
    code, out, err = restore(files, KEY, old)
    assert code == 1 and "at most 10 tags on a file and this has 11" in err and "Nothing was changed" in err
