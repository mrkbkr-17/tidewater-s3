"""Bucket export at the edges: long bucket lists read in pages, odd but
valid bucket names, all-or-nothing saving so a failed run can be run again with the same --out, and every refusal.
Offline: the sample's made-up account and small stand-ins; no AWS calls."""

import copy
from dataclasses import replace
import io
import json
import os
from pathlib import Path
import stat

import pytest

from tidewater_s3 import export
from tidewater_s3.cli import main
from tidewater_s3.recipe import BucketRequest, PlanRefused, build_plan
from tidewater_s3.sample import FakeS3, Sample, SampleError
from tidewater_s3.settings import Settings
from tidewater_s3.web import BucketsTool, HttpError


@pytest.fixture
def sample(tmp_path, monkeypatch):
    s = Sample(Settings(), folder=tmp_path / "sample")
    monkeypatch.setattr("tidewater_s3.last_good.load", lambda _, **k: (s.settings, "", []))
    return s


def managed(s):
    """The sample's managed bucket names (what export --all writes)."""
    out = io.StringIO()
    assert main(["export", "--all", "--json"], aws=s.aws, out=out) == 0
    return list(json.loads(out.getvalue())["modules"])


def clone(s, source, name, region=None):
    """A new made-up bucket with the settings of a managed one."""
    w = s.aws.world
    b = w.add(name, region or w.buckets[source]["region"])
    b["config"] = copy.deepcopy(w.buckets[source]["config"])
    return b


def run(s, *argv, aws=None):
    out, err = io.StringIO(), io.StringIO()
    code = main(["export", *argv], aws=aws or s.aws, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def leftovers(folder):
    return sorted(p.name for p in Path(folder).iterdir() if p.name.endswith(".partial"))


class Counting:
    """The sample's AWS, counting each S3 call by name."""

    def __init__(self, aws):
        self.aws, self.calls = aws, []

    def account_id(self):
        return self.aws.account_id()

    def s3(self, region):
        client, calls = self.aws.s3(region), self.calls

        class Client:
            def __getattr__(self, name):
                calls.append(name)
                return getattr(client, name)
        return Client()


class NoAws:
    """Fails the test on any AWS use."""

    def account_id(self):
        raise AssertionError("read the account")

    def s3(self, region):
        raise AssertionError("made an S3 client")


def gets(calls):
    return [c for c in calls if c != "list_buckets"]


# ------------------------------------------------------------ long lists


def paged(monkeypatch, size):
    """S3's ListBuckets in pages of size, with a continuation token, as S3 answers past 10,000 buckets."""
    original = FakeS3.list_buckets

    def list_buckets(self, **kw):
        everything = original(self)["Buckets"]
        start = int(kw.get("ContinuationToken") or 0)
        page = {"Buckets": everything[start:start + size]}
        if start + size < len(everything):
            page["ContinuationToken"] = str(start + size)
        return page
    monkeypatch.setattr(FakeS3, "list_buckets", list_buckets)


def test_long_list_read_in_pages_every_managed_bucket_once_in_order(sample, tmp_path, monkeypatch):
    first = managed(sample)
    for i in range(600):
        clone(sample, first[i % len(first)], f"bulk-{i:04d}-made-up")
    for i in range(400):
        sample.aws.world.add(f"other-{i:04d}-made-up", "us-east-1")    # no tags: not this tool's
    paged(monkeypatch, 250)
    code, out, _ = run(sample, "--all", "--json", "--out", str(tmp_path / "mods"))
    assert code == 0
    names = list(json.loads(out)["modules"])
    assert names == sorted(names) and len(names) == len(set(names)) == len(first) + 600
    assert not any(n.startswith("other-") for n in names)
    assert sorted(p.name for p in (tmp_path / "mods").iterdir()) == names
    assert leftovers(tmp_path) == []


def test_unmanaged_buckets_cost_only_two_reads_each(sample):
    counting = Counting(sample.aws)
    assert run(sample, "--all", "--json", aws=counting)[0] == 0
    before = len(gets(counting.calls))
    for i in range(50):
        sample.aws.world.add(f"other-{i:02d}-made-up", "eu-west-1")
    counting.calls.clear()
    assert run(sample, "--all", "--json", aws=counting)[0] == 0
    # Each unmanaged bucket: where it is and its tags, nothing more (never its policy or settings).
    assert len(gets(counting.calls)) - before == 50 * 2


def test_no_managed_bucket_writes_an_empty_folder(sample, tmp_path):
    for n in managed(sample):
        del sample.aws.world.buckets[n]
    code, out, _ = run(sample, "--all", "--out", str(tmp_path / "none"))
    assert code == 0 and "Saved 0 export(s)" in out
    assert list((tmp_path / "none").iterdir()) == []


def test_all_lists_every_region(sample):
    source = managed(sample)[0]
    for region in ("eu-west-1", "ap-southeast-2", "us-west-2"):
        clone(sample, source, f"far-{region}-made-up", region)
    code, out, _ = run(sample, "--all", "--json")
    modules = json.loads(out)["modules"]
    for region in ("eu-west-1", "ap-southeast-2", "us-west-2"):
        assert json.loads(modules[f"far-{region}-made-up"])["provider"]["aws"]["region"] == region


# ------------------------------------------------------------ odd names


ODD = ["a1b", "x" * 63, "logs.example.v2", "a-b-c-d-e-f", "123", "9.9.9", "xn--made-up-9ta", "a" + "-" * 61 + "z",
       "data--x-s3-like-name", "made.up-.dot"]


@pytest.mark.parametrize("name", ODD)
@pytest.mark.parametrize("fmt", export.FORMATS)
def test_odd_but_valid_names(sample, tmp_path, name, fmt):
    clone(sample, managed(sample)[0], name)
    code, out, err = run(sample, name, "--format", fmt)
    assert code == 0, err
    doc = json.loads(out)
    if fmt == "cloudformation":
        assert doc["Resources"]["Bucket"]["Properties"]["BucketName"] == name
    else:
        assert {i["id"] for i in doc["import"]} == {name}
        assert all(r["this"]["bucket"] == name for r in doc["resource"].values())
    code, out, _ = run(sample, "--all", "--json", "--format", fmt, "--out", str(tmp_path / "all"))
    assert code == 0
    filename = "template.json" if fmt == "cloudformation" else "main.tf.json"
    assert (tmp_path / "all" / name / filename).read_text() == json.loads(out)["modules"][name]


@pytest.mark.parametrize("name", ["Legacy_Bucket", "UPPER", "under_score", "ab", "-lead", "trail-", "x" * 64])
def test_all_passes_over_names_s3_kept_from_before(sample, name):
    clone(sample, managed(sample)[0], name)
    code, out, err = run(sample, "--all", "--json")
    assert code == 0, out
    assert name not in json.loads(out)["modules"]


@pytest.mark.parametrize("name", ["Legacy_Bucket", "../up", "a/b", "ab", "x" * 64, "trail-", "has space"])
def test_one_bad_name_refused_before_any_bucket_read(sample, name):
    counting = Counting(sample.aws)
    code, _, err = run(sample, name, aws=counting)
    assert code == 1 and "not an S3 bucket name" in err
    assert counting.calls == []


def example():
    req = BucketRequest("sales", "exports", "dev", "internal", 90, "us-east-1", folders=("incoming=7",))
    return build_plan(req, Settings(), name="example-project")


@pytest.mark.parametrize("name", ["../up", "a/b", "/abs", "Legacy_Bucket"])
def test_plan_file_with_a_path_for_a_name_writes_nothing(tmp_path, name):
    path = tmp_path / "plan.json"
    replace(example(), bucket=name).write(path)
    out = tmp_path / "out"
    code = main(["export", "--plan-file", str(path), "--out", str(out)], aws=NoAws(), out=io.StringIO(),
                err=io.StringIO())
    assert code == 1 and not out.exists() and leftovers(tmp_path) == []
    assert not (tmp_path / "up").exists()


def test_plan_file_saves_one_file(tmp_path):
    path = tmp_path / "plan.json"
    example().write(path)
    out = tmp_path / "one.json"
    assert main(["export", "--plan-file", str(path), "--out", str(out)], aws=NoAws(), out=io.StringIO()) == 0
    assert json.loads(out.read_text())["resource"]["aws_s3_bucket"]["this"]["bucket"] == example().bucket


def test_save_refuses_a_path_for_a_bucket_folder(tmp_path):
    with pytest.raises(PlanRefused):
        export.save(tmp_path / "out", {"../escape": "{}"}, "tofu", True)
    assert not (tmp_path / "out").exists() and not (tmp_path / "escape").exists() and leftovers(tmp_path) == []


@pytest.mark.parametrize("value", ["${var.x}", "%{ if true }", "$${already}", "100%", "quote \" and \\ back",
                                   "naïve café ☃", "a\nb", "{}", "$", "%"])
def test_tag_values_kept_exactly(sample, value):
    name = managed(sample)[0]
    tags = sample.aws.world.buckets[name]["config"]["tagging"]["TagSet"]
    tags.append({"Key": "Note", "Value": value})
    tf = json.loads(run(sample, name)[1])
    cf = json.loads(run(sample, name, "--format", "cloudformation")[1])
    # HCL JSON reads "${" and "%{" as templates: "$${" and "%%{" are their literal forms.
    assert tf["resource"]["aws_s3_bucket"]["this"]["tags"]["Note"] == value.replace("${", "$${").replace("%{", "%%{")
    assert {"Key": "Note", "Value": value} in cf["Resources"]["Bucket"]["Properties"]["Tags"]


# ------------------------------------------------------------ all or nothing, and running again


@pytest.mark.parametrize("kind", ["file", "folder", "link", "broken-link"])
@pytest.mark.parametrize("all_", [False, True])
def test_taken_out_refused_before_any_read(sample, tmp_path, kind, all_):
    args = ["--all"] if all_ else [managed(sample)[0]]
    target = tmp_path / "taken"
    if kind == "file":
        target.write_text("mine")
    elif kind == "folder":
        target.mkdir()
        (target / "keep.txt").write_text("mine")
    else:
        (tmp_path / "real").write_text("mine")
        target.symlink_to(tmp_path / ("real" if kind == "link" else "nowhere"))
    code, _, err = run(sample, *args, "--out", str(target), aws=NoAws())
    assert code == 1 and "already exists" in err and "new file or folder" in err
    if kind == "file":
        assert target.read_text() == "mine"
    if kind == "folder":
        assert [p.name for p in target.iterdir()] == ["keep.txt"]
    if kind == "link":
        assert (tmp_path / "real").read_text() == "mine"
    assert leftovers(tmp_path) == []


def test_missing_folder_names_the_path_given(sample, tmp_path):
    target = tmp_path / "no" / "such" / "out"
    code, _, err = run(sample, "--all", "--out", str(target), aws=NoAws())
    assert code == 1 and str(target) in err and "partial" not in err.replace(str(target), "")


@pytest.mark.parametrize("all_", [False, True])
def test_failure_part_way_leaves_nothing_and_the_same_out_works_again(sample, tmp_path, monkeypatch, all_):
    real, written = export.write_new, []

    def failing(dest, content):
        if len(written) == 2 or not all_:
            raise OSError(28, "No space left on device", str(dest))
        written.append(dest)
        real(dest, content)
    args = ["--all"] if all_ else [managed(sample)[0]]
    monkeypatch.setattr(export, "write_new", failing)
    target = tmp_path / "out"
    code, _, err = run(sample, *args, "--out", str(target))
    assert code == 1 and "the disk is full" in err
    assert not target.exists() and leftovers(tmp_path) == []
    monkeypatch.setattr(export, "write_new", real)
    code, out, _ = run(sample, *args, "--json", "--out", str(target))
    assert code == 0
    modules = json.loads(out)["modules"]
    if all_:
        assert sorted(p.name for p in target.iterdir()) == sorted(modules)
    else:
        assert target.read_text() == next(iter(modules.values()))


def test_refusal_part_way_through_all_names_the_bucket_and_writes_nothing(sample, tmp_path):
    names = managed(sample)
    bad = names[len(names) // 2]
    config = sample.aws.world.buckets[bad]["config"]
    saved = copy.deepcopy(config.get("lifecycle"))
    config["lifecycle"] = {"Rules": [{"ID": "by-date", "Status": "Enabled", "Filter": {"Prefix": ""},
                                      "Expiration": {"Date": "2030-01-01T00:00:00Z"}}]}
    target = tmp_path / "out"
    code, _, err = run(sample, "--all", "--out", str(target))
    assert code == 1 and f"lifecycle ({bad})" in err and "unsupported lifecycle rule" in err
    assert not target.exists() and leftovers(tmp_path) == []
    code, out, _ = run(sample, "--all", "--json", "--out", str(target))
    assert code == 1 and list(json.loads(out)["problems"]) == [f"lifecycle ({bad})"]
    if saved is None:
        del config["lifecycle"]
    else:
        config["lifecycle"] = saved
    assert run(sample, "--all", "--out", str(target))[0] == 0
    assert sorted(p.name for p in target.iterdir()) == names


def test_out_taken_while_reading_is_never_replaced(sample, tmp_path, monkeypatch):
    name = managed(sample)[0]
    target = tmp_path / "out"
    real = export.read

    def read_then_someone_writes(*a, **kw):
        found = real(*a, **kw)
        if not target.exists():
            target.write_text("theirs")
        return found
    monkeypatch.setattr(export, "read", read_then_someone_writes)
    code, _, err = run(sample, name, "--out", str(target))
    assert code == 1 and "already exists" in err
    assert target.read_text() == "theirs" and leftovers(tmp_path) == []


def test_folder_taken_while_reading_is_never_replaced(sample, tmp_path, monkeypatch):
    target = tmp_path / "out"
    real = export.read

    def read_then_someone_makes(*a, **kw):
        found = real(*a, **kw)
        target.mkdir(exist_ok=True)
        return found
    monkeypatch.setattr(export, "read", read_then_someone_makes)
    code, _, err = run(sample, "--all", "--out", str(target))
    assert code == 1 and "already exists" in err
    assert list(target.iterdir()) == [] and leftovers(tmp_path) == []


@pytest.mark.parametrize("all_", [False, True])
def test_out_taken_while_writing_is_never_replaced(sample, tmp_path, monkeypatch, all_):
    args = ["--all"] if all_ else [managed(sample)[0]]
    target = tmp_path / "out"
    real = export.write_new

    def write_then_someone_takes(dest, content):
        real(dest, content)
        if not os.path.lexists(target):
            target.write_text("theirs")
    monkeypatch.setattr(export, "write_new", write_then_someone_takes)
    code, _, err = run(sample, *args, "--out", str(target))
    assert code == 1 and "already exists" in err
    assert target.read_text() == "theirs" and leftovers(tmp_path) == []


def test_without_hard_links_a_single_file_still_never_replaces(sample, tmp_path, monkeypatch):
    name = managed(sample)[0]

    def no_links(src, dst):
        raise OSError(1, "Operation not permitted", str(src))
    monkeypatch.setattr(os, "link", no_links)
    target = tmp_path / "one.json"
    code, out, _ = run(sample, name, "--json", "--out", str(target))
    assert code == 0 and target.read_text() == next(iter(json.loads(out)["modules"].values()))
    assert leftovers(tmp_path) == []


def test_only_the_owner_can_read_what_is_saved(sample, tmp_path):
    name = managed(sample)[0]
    assert run(sample, "--all", "--out", str(tmp_path / "all"))[0] == 0
    assert run(sample, name, "--out", str(tmp_path / "one.json"))[0] == 0
    assert stat.S_IMODE((tmp_path / "all").stat().st_mode) == 0o700
    for folder in (tmp_path / "all").iterdir():
        assert stat.S_IMODE(folder.stat().st_mode) == 0o700
        assert stat.S_IMODE((folder / "main.tf.json").stat().st_mode) == 0o600
    assert stat.S_IMODE((tmp_path / "one.json").stat().st_mode) == 0o600


def test_bucket_removed_after_the_list_is_passed_over(sample, monkeypatch):
    names = managed(sample)
    original = FakeS3.list_buckets

    def with_ghost(self, **kw):
        found = original(self, **kw)
        found["Buckets"].append({"Name": "removed-meanwhile-made-up", "BucketRegion": "us-east-1"})
        return found
    monkeypatch.setattr(FakeS3, "list_buckets", with_ghost)
    code, out, _ = run(sample, "--all", "--json")
    assert code == 0 and list(json.loads(out)["modules"]) == names


def failing_read(monkeypatch, method, victim, code):
    real = FakeS3.__getattr__

    def patched(self, name):
        if name == method:
            def answer(Bucket, **kw):
                if Bucket == victim:
                    raise SampleError(code, code)
                return real(self, name)(Bucket=Bucket, **kw)
            return answer
        return real(self, name)
    monkeypatch.setattr(FakeS3, "__getattr__", patched)


@pytest.mark.parametrize("method", ["get_bucket_tagging", "get_public_access_block", "get_bucket_policy"])
def test_bucket_removed_part_way_through_its_reads_is_passed_over(sample, monkeypatch, method):
    names = managed(sample)
    failing_read(monkeypatch, method, names[0], "NoSuchBucket")
    code, out, _ = run(sample, "--all", "--json")
    assert code == 0 and list(json.loads(out)["modules"]) == names[1:]
    code, _, err = run(sample, names[0])    # one bucket asked for by name: said, not passed over
    assert code == 1 and "could not find the bucket" in err


def test_one_unreadable_bucket_stops_all_and_writes_nothing(sample, tmp_path, monkeypatch):
    failing_read(monkeypatch, "get_bucket_policy", managed(sample)[1], "AccessDenied")
    code, _, err = run(sample, "--all", "--out", str(tmp_path / "out"))
    assert code == 1 and "missing a permission" in err and "Nothing was changed" in err
    assert not (tmp_path / "out").exists() and leftovers(tmp_path) == []


# ------------------------------------------------------------ refusals


def data(sample, name=None):
    name = name or managed(sample)[0]
    region, found = export.read(sample.aws, sample.settings, sample.aws.account_id(), name)
    return name, region, found


@pytest.mark.parametrize("rule", [
    {"prefix": None},
    {"expire_date": "2030-01-01"},
    {"old_version_moves": [{"NoncurrentDays": 30, "StorageClass": "GLACIER"}]},
    {"transitions": [{"Date": "2030-01-01", "StorageClass": "GLACIER"}]},
    {"transitions": [{"Days": 30, "StorageClass": "STANDARD_IA"}, {"Date": "2030-01-01", "StorageClass": "GLACIER"}]},
])
@pytest.mark.parametrize("fmt", export.FORMATS)
def test_lifecycle_rules_export_cannot_write_are_refused(sample, rule, fmt):
    name, region, found = data(sample)
    found["lifecycle"]["odd"] = {"status": "Enabled", "prefix": "", "expire_days": None,
                                 "remove_delete_markers": None, "old_version_days": None,
                                 "unfinished_upload_days": None, **rule}
    with pytest.raises(PlanRefused) as e:
        export.render(name, region, found, fmt)
    assert "unsupported lifecycle rule" in str(e.value)


def replication(**changes):
    rule = {"ID": "copy", "Status": "Enabled", "Priority": 1, "Filter": {"Prefix": ""},
            "DeleteMarkerReplication": {"Status": "Disabled"},
            "Destination": {"Bucket": "arn:aws:s3:::made-up-copy"}}
    for key, value in changes.items():
        if key.startswith("dest_"):
            rule["Destination"][key[5:]] = value
        else:
            rule[key] = value
    return {"Role": "arn:aws:iam::111122223333:role/made-up", "Rules": [rule]}


@pytest.mark.parametrize("changes,words", [
    ({"Filter": {"Tag": {"Key": "a", "Value": "b"}}}, "only bucket and folder rules"),
    ({"Filter": {"And": {"Prefix": "a/", "Tags": []}}}, "only bucket and folder rules"),
    ({"NewSetting": {"Status": "Enabled"}}, "settings export cannot write"),
    ({"dest_NewSetting": {"Status": "Enabled"}}, "settings export cannot write"),
    ({"SourceSelectionCriteria": {"Other": {"Status": "Enabled"}}}, "settings export cannot write"),
])
@pytest.mark.parametrize("fmt", export.FORMATS)
def test_replication_rules_export_cannot_write_are_refused(sample, changes, words, fmt):
    name, region, found = data(sample)
    found["replication"] = replication(**changes)
    with pytest.raises(PlanRefused) as e:
        export.render(name, region, found, fmt)
    assert words in str(e.value)


@pytest.mark.parametrize("missing", ["tags", "lifecycle", "object_ownership", "versioning", "policy", "encryption",
                                     "public_access_block"])
def test_incomplete_settings_refused(sample, missing):
    name, region, found = data(sample)
    del found[missing]
    with pytest.raises(PlanRefused) as e:
        export.render(name, region, found, "tofu")
    assert "complete managed bucket configuration" in str(e.value)


@pytest.mark.parametrize("change", [
    lambda d: d["tags"].pop("ManagedBy"),
    lambda d: d["encryption"].update(algorithm=None),
    lambda d: d["public_access_block"].pop("RestrictPublicBuckets"),
    lambda d: d.update(public_access_block=None),
    lambda d: d.update(policy=None),
    lambda d: d.update(versioning=None),
])
def test_settings_changed_by_hand_refused(sample, change):
    name, region, found = data(sample)
    change(found)
    with pytest.raises(PlanRefused):
        export.render(name, region, found, "cloudformation")


def test_unmanaged_bucket_refused_by_name_on_the_command_line_and_the_card(sample):
    sample.aws.world.add("theirs-made-up", "us-east-1")
    code, _, err = run(sample, "theirs-made-up")
    assert code == 1 and "managed bucket" in err
    tool = BucketsTool(sample.settings, sample.aws, sample.state)
    with pytest.raises(HttpError) as e:
        tool.page("buckets/theirs-made-up/export", {}, None)
    assert e.value.status == 400


@pytest.mark.parametrize("name", ["", "Legacy_Bucket", "ab"])
def test_card_refuses_a_bad_name(sample, name):
    tool = BucketsTool(sample.settings, sample.aws, sample.state)
    with pytest.raises(HttpError) as e:
        tool.page(f"buckets/{name}/export", {}, None)
    assert e.value.status == 400


def test_unknown_bucket_refused(sample):
    code, _, err = run(sample, "no-such-bucket-made-up")
    assert code == 1 and "no bucket of this name" in err


# ------------------------------------------------------------ what is written


def test_notification_filters_in_lower_case(sample):
    name, region, found = data(sample)
    rules = [{"Name": "Prefix", "Value": "in/"}, {"Name": "Suffix", "Value": ".csv"}]
    found["notifications"] = {
        "QueueConfigurations": [{"Id": "q", "QueueArn": "arn:aws:sqs:us-east-1:111122223333:q",
                                 "Events": ["s3:ObjectCreated:*"], "Filter": {"Key": {"FilterRules": rules}}}],
        "TopicConfigurations": [{"TopicArn": "arn:aws:sns:us-east-1:111122223333:t", "Events": ["s3:ObjectRemoved:*"]}],
        "LambdaFunctionConfigurations": [{"LambdaFunctionArn": "arn:aws:lambda:us-east-1:111122223333:function:f",
                                          "Events": ["s3:ObjectCreated:Put", "s3:ObjectCreated:Copy"]}]}
    tf = json.loads(export.render(name, region, found, "tofu"))["resource"]["aws_s3_bucket_notification"]["this"]
    assert tf["queue"][0]["filter_prefix"] == "in/" and tf["queue"][0]["filter_suffix"] == ".csv"
    assert not any(k.startswith("filter_") and k != k.lower() for k in tf["queue"][0])
    assert tf["topic"][0]["topic_arn"].endswith(":t") and "id" not in tf["topic"][0]
    assert tf["lambda_function"][0]["events"] == ["s3:ObjectCreated:Put", "s3:ObjectCreated:Copy"]
    cf = json.loads(export.render(name, region, found, "cloudformation"))
    config = cf["Resources"]["Bucket"]["Properties"]["NotificationConfiguration"]
    assert config["QueueConfigurations"][0]["Filter"]["S3Key"]["Rules"] == [
        {"Name": "prefix", "Value": "in/"}, {"Name": "suffix", "Value": ".csv"}]
    assert [c["Function"] for c in config["LambdaFunctionConfigurations"]] == [
        "arn:aws:lambda:us-east-1:111122223333:function:f"] * 2
    assert config["TopicConfigurations"][0]["Event"] == "s3:ObjectRemoved:*"


def test_replication_timing_metrics_and_existing_objects_kept(sample):
    name, region, found = data(sample)
    found["replication"] = replication(
        ExistingObjectReplication={"Status": "Enabled"},
        SourceSelectionCriteria={"ReplicaModifications": {"Status": "Enabled"},
                                 "SseKmsEncryptedObjects": {"Status": "Enabled"}},
        dest_ReplicationTime={"Status": "Enabled", "Time": {"Minutes": 15}},
        dest_Metrics={"Status": "Enabled", "EventThreshold": {"Minutes": 15}},
        dest_Account="111122223333", dest_StorageClass="STANDARD_IA",
        dest_AccessControlTranslation={"Owner": "Destination"})
    rule = json.loads(export.render(name, region, found, "tofu"))[
        "resource"]["aws_s3_bucket_replication_configuration"]["this"]["rule"][0]
    dest = rule["destination"][0]
    assert dest["replication_time"] == [{"status": "Enabled", "time": [{"minutes": 15}]}]
    assert dest["metrics"] == [{"status": "Enabled", "event_threshold": [{"minutes": 15}]}]
    assert dest["access_control_translation"] == [{"owner": "Destination"}] and dest["account"] == "111122223333"
    assert rule["existing_object_replication"] == [{"status": "Enabled"}]
    assert rule["source_selection_criteria"] == [{"replica_modifications": [{"status": "Enabled"}],
                                                  "sse_kms_encrypted_objects": [{"status": "Enabled"}]}]
    cf = json.loads(export.render(name, region, found, "cloudformation"))
    cf_rule = cf["Resources"]["Bucket"]["Properties"]["ReplicationConfiguration"]["Rules"][0]
    assert cf_rule["Id"] == "copy" and cf_rule["Destination"]["ReplicationTime"]["Time"]["Minutes"] == 15
    assert cf_rule["ExistingObjectReplication"] == {"Status": "Enabled"}


def test_replication_metrics_without_threshold_and_legacy_prefix(sample):
    name, region, found = data(sample)
    config = replication(dest_Metrics={"Status": "Disabled"}, dest_ReplicationTime={"Status": "Disabled"})
    rule = config["Rules"][0]
    del rule["Filter"]
    rule["Prefix"] = "old/"
    found["replication"] = config
    tf_rule = json.loads(export.render(name, region, found, "tofu"))[
        "resource"]["aws_s3_bucket_replication_configuration"]["this"]["rule"][0]
    assert tf_rule["prefix"] == "old/" and "filter" not in tf_rule
    assert tf_rule["destination"][0]["metrics"] == [{"status": "Disabled"}]
    assert tf_rule["destination"][0]["replication_time"] == [{"status": "Disabled"}]


@pytest.mark.parametrize("lock,want", [
    ({"mode": "COMPLIANCE", "days": None, "years": 2}, {"Mode": "COMPLIANCE", "Years": 2}),
    ({"mode": "GOVERNANCE", "days": 7}, {"Mode": "GOVERNANCE", "Days": 7}),
    ({"mode": None, "days": None}, None),
])
def test_object_lock_shapes(sample, lock, want):
    name, region, found = data(sample)
    found["object_lock"] = lock
    props = json.loads(export.render(name, region, found, "cloudformation"))["Resources"]["Bucket"]["Properties"]
    assert props["ObjectLockEnabled"] is True
    assert props["ObjectLockConfiguration"].get("Rule", {}).get("DefaultRetention") == want
    tf = json.loads(export.render(name, region, found, "tofu"))["resource"]["aws_s3_bucket_object_lock_configuration"]
    rule = tf["this"].get("rule")
    assert (rule[0]["default_retention"][0] if rule else None) == (
        {k.lower(): v for k, v in want.items()} if want else None)


def test_lifecycle_every_supported_action_in_both_formats(sample):
    name, region, found = data(sample)
    found["lifecycle"] = {"all": {
        "status": "Enabled", "prefix": "logs/", "expire_days": 400, "remove_delete_markers": None,
        "old_version_days": 30, "newer_versions_kept": 3, "unfinished_upload_days": 2,
        "transitions": [{"Days": 30, "StorageClass": "STANDARD_IA"}, {"Days": 90, "StorageClass": "GLACIER"}]},
        "markers": {"status": "Disabled", "prefix": "", "expire_days": None, "remove_delete_markers": True,
                    "old_version_days": None, "unfinished_upload_days": None}}
    tf = json.loads(export.render(name, region, found, "tofu"))["resource"]["aws_s3_bucket_lifecycle_configuration"]
    rules = {r["id"]: r for r in tf["this"]["rule"]}
    assert rules["all"]["noncurrent_version_expiration"] == [{"noncurrent_days": 30, "newer_noncurrent_versions": 3}]
    assert [t["days"] for t in rules["all"]["transition"]] == [30, 90]
    assert rules["markers"]["expiration"] == [{"expired_object_delete_marker": True}]
    assert rules["markers"]["filter"] == [{"prefix": ""}] and rules["markers"]["status"] == "Disabled"
    cf = json.loads(export.render(name, region, found, "cloudformation"))
    cf_rules = {r["Id"]: r for r in cf["Resources"]["Bucket"]["Properties"]["LifecycleConfiguration"]["Rules"]}
    assert cf_rules["all"]["AbortIncompleteMultipartUpload"] == {"DaysAfterInitiation": 2}
    assert cf_rules["markers"] == {"Id": "markers", "Status": "Disabled", "Prefix": "",
                                   "ExpiredObjectDeleteMarker": True}


def test_no_lifecycle_and_no_optional_settings(sample):
    name, region, found = data(sample)
    found.update(lifecycle={}, logging=None, cors=None, notifications=None, replication=None)
    found.pop("object_lock", None)
    tf = json.loads(export.render(name, region, found, "tofu"))
    assert set(tf["resource"]) == {"aws_s3_bucket", "aws_s3_bucket_public_access_block",
                                   "aws_s3_bucket_ownership_controls", "aws_s3_bucket_versioning",
                                   "aws_s3_bucket_server_side_encryption_configuration", "aws_s3_bucket_policy"}
    props = json.loads(export.render(name, region, found, "cloudformation"))["Resources"]["Bucket"]["Properties"]
    assert not {"LifecycleConfiguration", "LoggingConfiguration", "CorsConfiguration", "NotificationConfiguration",
                "ReplicationConfiguration", "ObjectLockEnabled"} & set(props)


def test_output_is_stable(sample):
    name, region, found = data(sample)
    for fmt in export.FORMATS:
        assert export.render(name, region, found, fmt) == export.render(name, region, copy.deepcopy(found), fmt)


# ------------------------------------------------------------ buckets managed with only their tags

def only_tags(s, name):
    """From here on this managed bucket is one managed with only its tags."""
    s3 = FakeS3(s.aws.world, s.aws.world.buckets[name]["region"])
    tags = s3.get_bucket_tagging(Bucket=name)["TagSet"]
    s3.put_bucket_tagging(Bucket=name, Tagging={"TagSet": [*tags, {"Key": "TwAsFound", "Value": "2026-12-27"}]})


@pytest.mark.parametrize("fmt", export.FORMATS)
def test_all_leaves_out_and_names_buckets_with_only_their_tags(sample, tmp_path, fmt):
    code, out, _ = run(sample, "--all", "--json", "--format", fmt)
    before = json.loads(out)["modules"]
    left = list(before)[:2]
    for name in left:
        only_tags(sample, name)
    words = f"Left out, because Tidewater manages only the tags: {', '.join(left)}."
    root = tmp_path / "mods"
    code, out, _ = run(sample, "--all", "--format", fmt, "--out", str(root))
    assert code == 0 and out.rstrip().endswith(words) and f"Saved {len(before) - 2} export(s)" in out
    assert sorted(p.name for p in root.iterdir()) == sorted(set(before) - set(left))
    for path in root.glob("*/*"):
        text, was = path.read_text(), json.loads(before[path.parent.name])
        doc = json.loads(text)
        assert text.index(words) < text.index('"Resources"' if fmt == "cloudformation" else '"import"')
        # Nothing but the opening lines differs: the same resources, the same imports.
        if fmt == "cloudformation":
            assert doc.pop("Metadata") == {"LeftOut": words}
        else:
            assert doc.pop("//") == f"{was.pop('//')} {words}"
        assert doc == was
        assert text.count("$${") == before[path.parent.name].count("$${")
    code, out, err = run(sample, "--all", "--format", fmt)
    assert code == 0 and set(json.loads(out)) == set(before) - set(left) and err.strip() == words
    assert json.loads(run(sample, "--all", "--json", "--format", fmt)[1])["notes"] == [export.NOTE, words]


def test_all_with_nothing_but_such_buckets_says_so_and_makes_no_folder(sample, tmp_path):
    names = managed(sample)
    for name in names:
        only_tags(sample, name)
    target = tmp_path / "none"
    code, out, _ = run(sample, "--all", "--out", str(target))
    assert code == 0 and out.strip() == export.NOTHING.format(names=", ".join(names))
    assert not target.exists() and leftovers(tmp_path) == []
    doc = json.loads(run(sample, "--all", "--json", "--out", str(target))[1])
    assert doc["modules"] == {} and "out" not in doc and not target.exists()


def test_one_such_bucket_by_name_is_answered_as_before(sample):
    name = managed(sample)[0]
    only_tags(sample, name)
    code, out, err = run(sample, name)
    assert code == 0 and err == "" and json.loads(out)["//"] == export.NOTE
