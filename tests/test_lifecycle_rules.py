"""Lifecycle rules on a bucket are read, explained and previewed as S3 has them: filters (folder, start of a name, tags,
sizes), expiry by days and by date, old versions, unfinished uploads, moves, rules switched off or made by hand.

Runs on the sample's made-up account, and on Moto in the extra run (TW_S3_TEST_MOTO=1), through tw-s3 itself. Moto
keeps no size filters, newest-versions counts or small-file setting; those are read from S3's documented answers.
Offline either way."""

import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from tidewater_s3 import lifecycle as L
from tidewater_s3.apply import cold_moves
from tidewater_s3.export import lifecycle as exported
from tidewater_s3.plan import Plan
from tidewater_s3.recipe import PlanRefused, lifecycle_summary
from tidewater_s3.sample import SampleAws
from tidewater_s3.verify import describe, difference_text

from test_s3_round_trip import backend, run  # noqa: F401  (backend: Moto, or the sample with no network)

DATE = datetime(2030, 1, 1, tzinfo=timezone.utc)
TMP = {"ID": "my-tmp", "Status": "Enabled", "Filter": {"Prefix": "tmp/"}, "Expiration": {"Days": 2}}


def summary(**rule):
    return lifecycle_summary([{"ID": "r", "Status": "Enabled", **rule}])["r"]


def words(**rule):
    return L.describe_rule(summary(**rule))


# ------------------------------------------------------------ words, from S3's answers

@pytest.mark.parametrize("where,said", [
    ({"Filter": {}}, "all files"),
    ({"Filter": {"Prefix": ""}}, "all files"),
    ({"Prefix": ""}, "all files"),
    ({"Prefix": "old/"}, "files in old/"),
    ({"Filter": {"Prefix": "logs/app/"}}, "files in logs/app/"),
    ({"Filter": {"Prefix": "log"}}, "files whose names start with log"),
    ({"Filter": {"Tag": {"Key": "keep", "Value": "no"}}}, "all files tagged keep=no"),
    ({"Filter": {"Tag": {"Key": "temp", "Value": ""}}}, "all files tagged temp"),
    ({"Filter": {"ObjectSizeGreaterThan": 131072}}, "files larger than 128 KB"),
    ({"Filter": {"ObjectSizeLessThan": 1500}}, "files smaller than 1,500 bytes"),
    ({"Filter": {"ObjectSizeGreaterThan": 0}}, "files larger than 0 bytes"),
    ({"Filter": {"And": {"Prefix": "raw/", "Tags": [{"Key": "a", "Value": "1"}, {"Key": "b", "Value": "2"}],
                         "ObjectSizeGreaterThan": 1, "ObjectSizeLessThan": 5 * 1024 ** 3}}},
     "files in raw/ tagged a=1 and b=2 larger than 1 byte and smaller than 5 GB"),
])
def test_which_files_a_rule_covers(where, said):
    assert words(**where, Expiration={"Days": 5}) == f"{said}: expire after 5 days"


@pytest.mark.parametrize("does,said", [
    ({"Expiration": {"Days": 1}}, "expire after 1 day"),
    ({"Expiration": {"Date": DATE}}, "expire from 2030-01-01 on, whatever their age, new ones too"),
    ({"Expiration": {"ExpiredObjectDeleteMarker": True}}, "delete markers with nothing left under them are removed"),
    ({"NoncurrentVersionExpiration": {"NoncurrentDays": 7}}, "earlier versions are removed after 7 days"),
    ({"NoncurrentVersionExpiration": {"NoncurrentDays": 7, "NewerNoncurrentVersions": 3}},
     "earlier versions are removed after 7 days, except the newest 3"),
    ({"NoncurrentVersionTransitions": [{"NoncurrentDays": 30, "StorageClass": "GLACIER", "NewerNoncurrentVersions": 2}]},
     "earlier versions move to Glacier Flexible after 30 days (the newest 2 stay)"),
    ({"AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 1}}, "unfinished uploads are cleared after 1 day"),
    ({"Transitions": [{"Days": 0, "StorageClass": "INTELLIGENT_TIERING"}]}, "move to Intelligent-Tiering at once"),
    ({"Transitions": [{"Days": 30, "StorageClass": "ONEZONE_IA"}, {"Days": 90, "StorageClass": "DEEP_ARCHIVE"}],
      "Expiration": {"Days": 400}}, "move to One Zone-IA after 30 days, then Deep Archive after 90 days; expire after 400 days"),
    ({"Transitions": [{"Date": DATE, "StorageClass": "GLACIER"}]}, "move to Glacier Flexible from 2030-01-01 on"),
    ({}, "does nothing this tool knows"),
])
def test_what_a_rule_does(does, said):
    assert words(Filter={}, **does) == f"all files: {said}"
    json.dumps(summary(Filter={}, **does))       # a plan holds it: dates must be text


def test_a_rule_switched_off_says_so_first():
    assert words(Filter={}, Status="Disabled", Expiration={"Days": 5}) == (
        "switched off, does nothing now (all files: expire after 5 days)")


def test_a_changed_tag_size_or_folder_in_a_filter_is_a_change():
    def one(**both):
        return summary(Filter={"And": both}, Expiration={"Days": 5})
    a = one(Prefix="a/", Tags=[{"Key": "k", "Value": "1"}])
    assert a != one(Prefix="b/", Tags=[{"Key": "k", "Value": "1"}]) != one(Prefix="b/", Tags=[{"Key": "k", "Value": "2"}])
    assert one(Prefix="a/", ObjectSizeLessThan=1) != one(Prefix="a/", ObjectSizeLessThan=2)
    assert "filter" not in summary(Filter={"Prefix": "a/"}, Expiration={"Days": 5})    # the tool's own rules as before


def test_odd_names_and_damaged_rules_never_stop_the_words():
    assert L.name_text("a\nb") == "a b" and len(L.name_text("x" * 255)) == L.ID_SHOWN
    assert L.compared({}, {"x": "text", 7: {"transitions": [1]}}) == [
        ("7", "all files: does nothing this tool knows", "not in the recipe")]
    assert L.compared(None, ["rule"]) == []


def test_the_difference_names_only_the_rules_that_are_off():
    want = lifecycle_summary([{**TMP, "ID": "a"}, {**TMP, "ID": "b"}, {**TMP, "ID": "c"}])
    have = lifecycle_summary([{**TMP, "ID": "a"}, {**TMP, "ID": "b", "Status": "Disabled"}, {**TMP, "ID": "d"}])
    said = difference_text({"setting": "lifecycle", "expected": want, "found": have})
    assert said == ("rule b is now switched off, does nothing now (files in tmp/: expire after 2 days), changed by hand; the "
                    "recipe says files in tmp/: expire after 2 days; rule d, not in the recipe: files in tmp/: expire "
                    "after 2 days; rule c, missing from the bucket: files in tmp/: expire after 2 days")


# ------------------------------------------------------------ plans

def move_plan(**had):
    rule = {"ID": "transition:/", "Status": "Enabled", "Filter": {"Prefix": ""},
            "Transitions": [{"StorageClass": "GLACIER", "Days": 90}]}
    from tidewater_s3.plan import Call
    call = Call("PutBucketLifecycleConfiguration", {"LifecycleConfiguration": {"Rules": [rule]}}, "x")
    return Plan(bucket="b", region="us-east-1", account_id="1", request={}, calls=(call,), expected={}, action="change",
                before={"lifecycle": lifecycle_summary([{**rule, "ID": "old", **had}])})


def test_a_cold_move_is_new_unless_a_live_rule_moved_the_same_files():
    """A move by hand for some tags only, or switched off, let a move of every file through without the typed name."""
    assert not cold_moves(move_plan())
    assert cold_moves(move_plan(Status="Disabled"))
    assert cold_moves(move_plan(Filter={"Tag": {"Key": "k", "Value": "v"}}))
    assert cold_moves(move_plan(Filter={"And": {"Prefix": "", "ObjectSizeGreaterThan": 5}}))


def test_export_refuses_a_rule_with_a_filter_it_cannot_write():
    data = {"lifecycle": lifecycle_summary([{**TMP, "Filter": {"And": {"Prefix": "a/", "Tags": [{"Key": "k", "Value": "v"}]}}}])}
    for cf in (True, False):
        with pytest.raises(PlanRefused):
            list(exported(data, cf))


# ------------------------------------------------------------ tw-s3 on a real round trip

@pytest.fixture
def tw(tmp_path, monkeypatch, backend):  # noqa: F811
    settings = tmp_path / "settings.toml"
    settings.write_text(f'regions = ["us-east-1"]\nstate_dir = "{tmp_path / "state"}"\n', encoding="utf-8")
    monkeypatch.setenv("TW_S3_SETTINGS", str(settings))
    aws = SampleAws(backend) if backend else None
    if backend is None:
        import boto3
        s3 = boto3.client("s3")
    else:
        s3 = aws.s3("us-east-1")
    code, doc, err = run(aws, "new", "--owner", "ci", "--project", "lc", "--environment", "dev", "--sensitivity", "internal",
                         "--retention", "365", "--folder", "landing=30", "--code", "ab12", "--apply")
    assert code == 0, (doc, err)
    name, account = doc["plan"]["bucket"], doc["plan"]["account_id"]

    def rules():
        return s3.get_bucket_lifecycle_configuration(Bucket=name)["Rules"]

    def put(*add, drop=()):
        s3.put_bucket_lifecycle_configuration(Bucket=name, LifecycleConfiguration={
            "Rules": [*(r for r in rules() if r["ID"] not in drop), *add]})

    def shown():
        code, doc, err = run(aws, "storage", name)
        assert code == 0, (doc, err)
        return [f["value"] for f in doc["facts"] if f["label"] == "Rule"]
    return SimpleNamespace(run=lambda *a: run(aws, *a), s3=s3, name=name, account=account, rules=rules, put=put, shown=shown,
                           drop_all=lambda: backend.buckets[name]["config"].pop("lifecycle") if backend else
                           s3.delete_bucket_lifecycle(Bucket=name))


def test_storage_lists_the_tools_own_rules(tw):
    assert sorted(tw.shown()) == sorted([
        "expire-objects: all files: expire after 365 days",
        "expire-old-versions: all files: earlier versions are removed after 7 days; delete markers with nothing left under "
        "them are removed",
        "abort-unfinished-uploads: all files: unfinished uploads are cleared after 7 days",
        "expire-folder:landing/: files in landing/: expire after 30 days",
        "transition:/: all files: move to Intelligent-Tiering at once"])


def test_rules_made_by_hand_are_explained_and_the_plan_says_what_goes(tw):
    tw.put(TMP, {"ID": "by-tag", "Status": "Enabled", "Filter": {"And": {"Prefix": "raw/", "Tags": [
               {"Key": "keep", "Value": "no"}]}}, "Expiration": {"Date": DATE}},
           {"ID": "cold", "Status": "Disabled", "Filter": {"Tag": {"Key": "cold", "Value": "yes"}},
            "Transitions": [{"Date": DATE, "StorageClass": "GLACIER"}]})
    shown = tw.shown()
    assert "my-tmp: files in tmp/: expire after 2 days [not there when it was set up]" in shown
    tagged = "files in raw/ tagged keep=no: expire from 2030-01-01 on, whatever their age, new ones too"
    assert f"by-tag: {tagged} [not there when it was set up]" in shown
    cold = "switched off, does nothing now (all files tagged cold=yes: move to Glacier Flexible from 2030-01-01 on)"
    assert f"cold: {cold} [not there when it was set up]" in shown

    code, doc, err = tw.run("check")
    assert code == 3, (doc, err)
    code, doc, err = tw.run("storage", tw.name, "--upload-days", "3")       # a dry run: a rule's date must not stop it
    assert code == 0, (doc, err)
    [removed] = [n for n in doc["plan"]["notes"] if "not in the recipe are removed" in n]
    assert all(w in removed for w in ("my-tmp (files in tmp/: expire after 2 days)", f"by-tag ({tagged})", f"cold ({cold})"))
    [changed] = [n for n in doc["plan"]["notes"] if n.startswith("Lifecycle rule ")]
    assert changed == ("Lifecycle rule abort-unfinished-uploads changes. Now: all files: unfinished uploads are cleared after "
                       "7 days. After: all files: unfinished uploads are cleared after 3 days.")
    assert len(tw.rules()) == 8                                             # nothing was changed

    code, doc, err = tw.run("storage", tw.name, "--upload-days", "3", "--apply", "--confirm", tw.name)
    assert code == 0, (doc, err)
    assert {r["ID"] for r in tw.rules()} == {"expire-objects", "expire-old-versions", "abort-unfinished-uploads",
                                             "expire-folder:landing/", "transition:/"}
    assert tw.run("check")[0] == 0


def test_a_rule_changed_switched_off_or_gone_shows_on_the_card(tw):
    tw.put({"ID": "expire-objects", "Status": "Disabled", "Filter": {"Prefix": ""}, "Expiration": {"Days": 365}},
           drop=("expire-objects", "expire-folder:landing/"))
    shown = tw.shown()
    assert ("expire-objects: switched off, does nothing now (all files: expire after 365 days) [changed by hand; it was "
            "set up as all files: expire after 365 days]") in shown
    assert "expire-folder:landing/: files in landing/: expire after 30 days [missing from the bucket]" in shown


def test_no_rules_at_all_says_nothing_expires(tw):
    tw.drop_all()
    shown = tw.shown()
    assert shown[0] == "none on the bucket now: nothing expires or moves"
    assert all(line.endswith("[missing from the bucket]") for line in shown[1:]) and len(shown) == 6


def test_small_files_allowed_to_move_is_shown(tw, monkeypatch):
    answer = {"Rules": tw.rules(), "TransitionDefaultMinimumObjectSize": "varies_by_storage_class"}
    class Client:
        def __getattr__(self, method):
            return (lambda **k: answer) if method == "get_bucket_lifecycle_configuration" else getattr(tw.s3, method)
    assert describe(Client(), tw.name, tw.account)["small_files_move"] is True
    assert "small_files_move" not in describe(tw.s3, tw.name, tw.account)
