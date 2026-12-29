"""The Storage card's output (and the bucket page's Storage class line) and the container image's answers: empty
buckets, long names, many storage classes, damaged readings and tags changed by hand. Made-up readings, a made-up
account and sample mode only; no AWS calls."""

from __future__ import annotations

import io
import json
import math
import os
from datetime import datetime, timezone

import pytest

from tidewater_s3 import image
from tidewater_s3 import storage_card as SC
from tidewater_s3 import transitions as T
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.sample import Sample, _set_tags, _tags
from tidewater_s3.settings import Settings, from_dict
from tidewater_s3.setup import SetupCall, SetupPlan
from tidewater_s3.web import BucketsTool, openapi_doc
from tidewater_toolkit import serve

S = from_dict({})
NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
NAME = "zz-made-up-bucket"
LONG = "a" * 59 + "-x1y"          # 63 characters: the longest bucket name S3 allows
FOLDER60 = "f" * 60               # the longest folder the tool keeps


def tags(**more):
    base = {"Owner": "made-up-team", "Environment": "dev", "DataSensitivity": "internal", "RetentionDays": "365",
            "ManagedBy": S.managed_by}
    base.update({k: v for k, v in more.items() if v is not None})
    return base


def card(t=None, reading=None, lifecycle=None, name=NAME, label=""):
    found = {"tags": tags() if t is None else t}
    if lifecycle is not None:
        found["lifecycle"] = lifecycle
    return SC.card(S, found, name, "us-east-1", reading, label)


def values(doc, label):
    return [f["value"] for f in doc["facts"] if f["label"] == label]


def details(doc, label):
    return [f.get("details") for f in doc["facts"] if f["label"] == label]


# ------------------------------------------------------------------ empty buckets

def test_empty_bucket_without_moves_shows_zero_in_standard():
    doc = card(reading={"standard_gb": 0, "objects": 0, "standard_day": "2026-12-14"})
    assert values(doc, "Storage class") == ["Standard only"]
    assert values(doc, "In Standard now") == ["0 B"]
    assert details(doc, "In Standard now") == ["CloudWatch, 2026-12-14"]
    assert values(doc, "Saving") == [] and doc["status"] == "Standard" and not doc["smart"]


@pytest.mark.parametrize("spec", ["INTELLIGENT_TIERING:0", "STANDARD_IA:30", "GLACIER:90"])
def test_empty_bucket_with_moves_says_nothing_to_save_yet(spec):
    doc = card(tags(TwTransitions=spec), {"standard_gb": 0.0, "objects": 0})
    assert values(doc, "Saving") == ["Could save nothing yet: nothing is in Standard now."]
    (maths,) = details(doc, "Saving")
    assert "$0.00/month" in maths and "0 GB in Standard" in maths
    assert "Moving costs" in maths and "objects, once." in maths          # no "about $0.00 for 0 objects"


def test_empty_folder_scope_says_nothing_to_save_yet():
    doc = card(tags(TwTransitions="logs=STANDARD_IA:30", Folders="logs"), {"standard_gb": 0})
    assert values(doc, "Saving") == ["logs/ could save nothing yet: nothing is in Standard now."]


def test_a_few_bytes_still_says_less_than_a_cent():
    doc = card(tags(TwTransitions="STANDARD_IA:30"), {"standard_gb": 0.00001})
    assert values(doc, "Saving") == ["Could save less than a cent a month."]
    assert values(doc, "In Standard now") == ["under 0.01 GB"]


def test_no_reading_yet_says_when_the_saving_shows():
    doc = card(tags(TwTransitions="INTELLIGENT_TIERING:0"), None)
    assert values(doc, "Saving") == ["Could save money; how much shows once the Overview has storage numbers."]
    assert values(doc, "In Standard now") == []
    assert "Monthly saving unknown" in details(doc, "Saving")[0]


def test_saving_sentence_without_a_reading_or_with_zero():
    rule = next(T.rules(["STANDARD_IA:30"]))
    assert T.saving_sentence(rule, None).startswith("Could save money;")
    assert T.saving_sentence(rule, {"standard_gb": 0}) == "Could save nothing yet: nothing is in Standard now."
    assert T.saving_sentence(rule, {"standard_gb": 100}) == "Could save up to $1.05 a month."


# ------------------------------------------------------------------ damaged readings

@pytest.mark.parametrize("gb", [math.nan, math.inf, -math.inf, -3, "12", True, False, [1], {"gb": 1}])
def test_a_size_that_is_not_a_number_is_unknown_not_a_crash(gb):
    doc = card(tags(TwTransitions="STANDARD_IA:30"), {"standard_gb": gb, "objects": 5})
    assert values(doc, "In Standard now") == []
    assert values(doc, "Saving") == ["Could save money; how much shows once the Overview has storage numbers."]
    assert "nan" not in json.dumps(doc).lower().replace("financ", "")


@pytest.mark.parametrize("reading", [["x"], "12 GB", 7, True])
def test_a_reading_of_the_wrong_shape_is_no_reading(reading):
    doc = card(tags(TwTransitions="INTELLIGENT_TIERING:0"), reading)
    assert values(doc, "In Standard now") == []
    assert values(doc, "Saving")[0].startswith("Could save money;")


@pytest.mark.parametrize("objects, said", [
    (1, "about less than a cent for 1 object at most"),
    (1200.0, "1,200 objects at most"),
    (12_345_678, "12,345,678 objects at most"),
])
def test_object_counts_in_the_saving_maths(objects, said):
    doc = card(tags(TwTransitions="STANDARD_IA:30"), {"standard_gb": 10, "objects": objects})
    assert said in details(doc, "Saving")[0]


@pytest.mark.parametrize("objects", [2.5, -3, True, math.nan, math.inf, "100", None])
def test_an_object_count_that_is_not_a_whole_number_is_left_out(objects):
    doc = card(tags(TwTransitions="STANDARD_IA:30"), {"standard_gb": 10, "objects": objects})
    (maths,) = details(doc, "Saving")
    assert maths.endswith("Moving costs $0.01 per 1,000 objects, once.")


@pytest.mark.parametrize("day", [None, 20261214, "", ["2026-12-14"]])
def test_a_reading_day_that_is_not_text_reads_last_reading(day):
    doc = card(reading={"standard_gb": 2.5, "standard_day": day})
    assert details(doc, "In Standard now") == ["CloudWatch, last reading"]


def test_the_bucket_region_prices_the_saving(monkeypatch):
    """A made-up region whose Standard costs twice us-east-1's: the card prices at the bucket's region, whatever
    region (or none) the kept reading names."""
    from tidewater_s3 import prices as PRICES
    monkeypatch.setitem(PRICES.PRICES, "xx-test-1",
                        dict(PRICES.PRICES["us-east-1"], StandardStorage=0.046, StandardIAStorage=0.025))
    t = tags(TwTransitions="STANDARD_IA:30")
    east = card(t, {"standard_gb": 1000})
    assert values(east, "Saving") == ["Could save up to $10.50 a month."]
    for reading in ({"standard_gb": 1000}, {"standard_gb": 1000, "region": "us-east-1"},
                    {"standard_gb": 1000, "region": 7}):
        dear = SC.card(S, {"tags": t}, NAME, "xx-test-1", reading)
        assert values(dear, "Saving") == ["Could save up to $21.00 a month."]
    unknown = SC.card(S, {"tags": t}, NAME, "xx-test-1", None)
    assert "Saves $0.02100 per eligible" in details(unknown, "Saving")[0]


def test_reading_numbers_keeps_only_what_it_can_read():
    assert SC.reading_numbers(None) is None and SC.reading_numbers([1]) is None
    assert SC.reading_numbers({}) == {}
    assert SC.reading_numbers({"standard_gb": 3, "objects": 4.0, "standard_day": "d", "region": "eu-west-1",
                               "other": 1}) == {"standard_gb": 3.0, "objects": 4, "standard_day": "d",
                                                "region": "eu-west-1"}


# ------------------------------------------------------------------ many storage classes

def test_a_chain_through_every_colder_class():
    spec = "STANDARD_IA:30+GLACIER_IR:90+GLACIER:180+DEEP_ARCHIVE:300"
    doc = card(tags(TwTransitions=spec, RetentionDays="3650"), {"standard_gb": 5000, "objects": 12_345_678})
    assert doc["status"] == "Deep Archive" and not doc["smart"]
    assert values(doc, "Storage class") == ["Whole bucket: Standard-IA after 30 days, then Glacier Instant after 90 "
                                            "days, then Glacier Flexible after 180 days, then Deep Archive after 300 "
                                            "days"]
    assert details(doc, "Storage class") == [spec]
    (maths,) = details(doc, "Saving")
    assert "Moving costs $0.11 per 1,000 objects once" in maths          # 0.01 + 0.02 + 0.03 + 0.05
    catches = values(doc, "Catch")
    for tier in ("STANDARD_IA", "GLACIER_IR", "GLACIER", "DEEP_ARCHIVE"):
        assert sum(c.startswith(T.LABELS[tier] + ":") for c in catches) == 1, tier
    assert len(catches) == len(set(catches))


@pytest.mark.parametrize("tier", list(T.TIERS))
def test_each_class_alone_names_the_card(tier):
    days = 0 if tier == "INTELLIGENT_TIERING" else 30 if tier == "STANDARD_IA" else 90
    doc = card(tags(TwTransitions=f"{tier}:{days}"), {"standard_gb": 50, "objects": 1000})
    assert doc["status"] == T.LABELS[tier]
    assert doc["smart"] is (tier == "INTELLIGENT_TIERING")
    assert len(values(doc, "Saving")) == 1


def test_many_folders_each_with_their_own_class():
    specs = ["a=STANDARD_IA:30", "b=INTELLIGENT_TIERING:0", "c=GLACIER_IR:60", "d=GLACIER:90", "e=DEEP_ARCHIVE:200"]
    doc = card(tags(TwTransitions=" ".join(specs), Folders="a b c d e=300"), {"standard_gb": 10, "objects": 10})
    assert doc["status"] == "Standard" and not doc["smart"]
    assert doc["folders"] == ["a", "b", "c", "d", "e"]
    assert [v.split(":")[0] for v in values(doc, "Storage class")] == ["a/", "b/", "c/", "d/", "e/"]
    assert [v.split(" ")[0] for v in values(doc, "Saving")] == ["a/", "b/", "c/", "d/", "e/"]
    assert all("Folder size unknown" in d for d in details(doc, "Saving"))


def test_other_lifecycle_moves_are_listed_whatever_their_keys():
    life = {"transition:/": {"transitions": [1]}, "made-by-hand": {"transitions": [1]}, 7: {"transitions": [1]},
            "expire-only": {"expiration": 30}, "junk": "text"}
    doc = card(tags(TwTransitions="INTELLIGENT_TIERING:0"), None, life)
    assert values(doc, "Other moves") == ["made-by-hand, 7"]


@pytest.mark.parametrize("life", [["rule"], "text", None, {}])
def test_a_lifecycle_of_the_wrong_shape_lists_no_other_moves(life):
    assert values(card(lifecycle=life), "Other moves") == []


# ------------------------------------------------------------------ long names

def test_the_longest_bucket_and_folder_names():
    doc = card(tags(TwTransitions=f"{FOLDER60}=STANDARD_IA:30", Folders=FOLDER60), {"standard_gb": 1}, name=LONG,
               label="made-up-account")
    assert len(LONG) == 63
    assert values(doc, "Storage class") == [f"{FOLDER60}/: Standard-IA after 30 days"]
    assert values(doc, "Saving")[0].startswith(f"{FOLDER60}/ could save")
    assert values(doc, "Account") == ["made-up-account"] and doc["folders"] == [FOLDER60]


def test_three_level_folders_with_expiry():
    doc = card(tags(TwTransitions="raw/sales/eu=GLACIER_IR:90", Folders="raw/sales/eu=120"), {"standard_gb": 3})
    assert values(doc, "Storage class") == ["raw/sales/eu/: Glacier Instant after 90 days"]
    assert any("raw/sales/eu/" in c and "at least 90 days" in c for c in values(doc, "Catch"))
    assert doc["folders"] == ["raw/sales/eu"]


# ------------------------------------------------------------------ tags changed by hand

def test_missing_tags_are_refused_plainly():
    with pytest.raises(PlanRefused):
        card({"ManagedBy": S.managed_by})


@pytest.mark.parametrize("bad", ["garbage", "STANDARD_IA:5", "GLACIER:90+STANDARD_IA:120", "x=y=GLACIER:9x"])
def test_a_move_changed_by_hand_is_named_and_the_card_still_shows(bad):
    doc = card(tags(TwTransitions=f"{bad} logs=INTELLIGENT_TIERING:0", Folders="logs"), {"standard_gb": 4})
    assert values(doc, "Changed by hand") == [bad]
    assert values(doc, "Storage class") == ["logs/: Intelligent-Tiering from day 0"]
    assert len(values(doc, "Saving")) == 1


def test_a_folder_changed_by_hand_is_named_and_the_moves_still_show():
    doc = card(tags(TwTransitions="STANDARD_IA:30", Folders="Bad_Folder logs=60"), {"standard_gb": 4})
    assert values(doc, "Changed by hand") == ["Bad_Folder"]
    assert doc["folders"] == ["logs"]
    assert values(doc, "Catch")


@pytest.mark.parametrize("raw", ["-5", "0"])
def test_old_version_and_upload_days_below_one_use_the_settings(raw):
    doc = card(tags(TwOldVersionDays=raw, TwUploadDays=raw, TwTransitions="GLACIER:90"))
    assert values(doc, "Earlier versions kept") == [f"{S.old_version_days} days"]
    assert values(doc, "Unfinished uploads cleared after") == [f"{S.unfinished_upload_days} days"]
    assert details(doc, "Earlier versions kept")[0].startswith("the settings' default")
    assert not any("-5" in c for c in values(doc, "Catch"))


def test_own_old_version_and_upload_days_are_named():
    doc = card(tags(TwOldVersionDays="45", TwUploadDays="3"))
    assert values(doc, "Earlier versions kept") == ["45 days"]
    assert details(doc, "Unfinished uploads cleared after")[0].startswith("this bucket's own")


def test_describe_tag():
    assert SC.describe_tag("") == ""
    assert SC.describe_tag("INTELLIGENT_TIERING:0 logs=STANDARD_IA:30") == (
        "Whole bucket: Intelligent-Tiering from day 0; logs/: Standard-IA after 30 days")
    assert SC.describe_tag("nonsense") == "nonsense (changed by hand)"


# ------------------------------------------------------------------ the pages, in sample mode

@pytest.fixture
def sample(tmp_path, monkeypatch):
    import boto3

    def no_session(*a, **k):
        raise AssertionError("sample mode made a boto3 session")
    monkeypatch.setattr(boto3, "Session", no_session)
    monkeypatch.setattr(boto3, "client", no_session)
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path / "state")
    yield sm
    sm.close()


@pytest.fixture
def svc(sample):
    tool = BucketsTool(sample.settings, sample.aws, sample.state, clock=lambda: NOW.timestamp())
    service = serve.Service(tool, open=True, tool_id=sample.settings.plugin_id, openapi_doc=openapi_doc())

    def call(method, path, body=None):
        return service.handle(method, path, {}, json.dumps(body).encode() if body is not None else b"")
    return call


def managed(sample):
    w = sample.aws.world
    return next(n for n in sorted(w.buckets) if _tags(w, n).get("ManagedBy") == sample.settings.managed_by
                and "TwEmptying" not in _tags(w, n))


def test_pages_with_a_move_changed_by_hand(sample, svc):
    name = managed(sample)
    w = sample.aws.world
    _set_tags(w, name, {**_tags(w, name), "TwTransitions": "GLACIER:9x"})
    status, page = svc("GET", f"/v1/pages/buckets/{name}")
    assert status == 200, page
    assert "GLACIER:9x (changed by hand)" in json.dumps(page)
    status, page = svc("GET", f"/v1/pages/buckets/{name}/storage")
    assert status == 200, page
    assert any(f["label"] == "Changed by hand" and f["value"] == "GLACIER:9x" for f in page["facts"])


@pytest.mark.parametrize("reading", [{"standard_gb": "lots", "objects": "many"}, {"standard_gb": None},
                                     {"standard_gb": 0, "objects": 0}])
def test_storage_page_with_odd_kept_readings(sample, svc, reading):
    name = managed(sample)
    sample.state.save_stats({"per_bucket": {name: reading}})
    status, page = svc("GET", f"/v1/pages/buckets/{name}/storage")
    assert status == 200, page
    assert page["kind"] == "detail" and page["title"] == f"Storage for {name}"


# ------------------------------------------------------------------ the image's answers

def call(n):
    return SetupCall("PutUserPolicy", {"UserName": "u"}, f"step {n}", "iam")


def test_summary_numbers_every_call_then_what_is_there_and_refused():
    plan = SetupPlan("111122223333", [call(i) for i in range(12)])
    plan.already.append("role: there")
    plan.refused.append("too many keys")
    lines = image.summary(plan)
    assert lines[0] == "What this plan does:" and lines[1] == "  - Step 0" and lines[12] == "  - Step 11"
    assert lines[13:16] == ["Already there: role: there", "Will not do: too many keys", ""]
    assert lines[16] == "Details, the exact AWS calls in order:"
    assert lines[17] == "  1. PutUserPolicy: step 0" and lines[-2] == "  12. PutUserPolicy: step 11"
    assert lines[18].startswith("     service iam, region ") and "; parameters: " in lines[18]


def test_summary_of_nothing_to_make():
    assert image.summary(SetupPlan("111122223333", [])) == ["Nothing to make: everything is there."]


def test_plan_doc_keeps_long_names_and_many_calls():
    long_user = "r" * 64
    plan = SetupPlan("111122223333", [SetupCall("CreateUser", {"UserName": long_user}, "make it", "iam")] * 30)
    doc = image.plan_doc(plan, "ap-southeast-2")
    assert len(doc["calls"]) == 30 and long_user in json.dumps(doc["calls"][0])
    assert doc["region"] == "ap-southeast-2" and doc["kind"] == image.PLAN_KIND
    json.dumps(doc)


@pytest.fixture
def clean_env(monkeypatch):
    for k in list(os.environ):
        if k.startswith(("TW_S3_", "AWS_")):
            monkeypatch.delenv(k)
    yield
    for k in list(os.environ):
        if k.startswith("TW_S3_"):
            os.environ.pop(k)


@pytest.mark.parametrize("stdin", ["", "[]", '"text"', "{", '{"contract": "v1", "step": "plan"}',
                                   '{"contract": "v1", "step": "plan", "cloud": {"region": "us-east-1"}}',
                                   "x" * (image.MAX_INPUT + 10), json.dumps({"contract": "v1", "step": "plan",
                                   "cloud": {"access_key_id": "a", "secret_access_key": "b", "session_token": "c",
                                             "region": "mars-north-9"}})])
def test_every_refusal_is_one_json_line_with_no_input_echoed(tmp_path, clean_env, stdin):
    out = io.StringIO()
    code = image.main(["setup", "plan"], stdin=io.StringIO(stdin), stdout=out, data=tmp_path,
                      access_for=lambda cloud: pytest.fail("no access without a valid input"))
    text = out.getvalue()
    assert code == 1 and text.endswith("\n") and text.count("\n") == 1
    doc = json.loads(text)
    assert set(doc) == {"message"} and len(doc["message"]) < 200
    assert "xxxx" not in text


def test_an_unexpected_failure_names_only_its_kind(tmp_path, clean_env):
    hidden = "made-up-words-" + "kept-out"

    def boom(cloud):
        raise RuntimeError(hidden)
    doc = {"contract": "v1", "step": "plan", "cloud": {"access_key_id": "a", "secret_access_key": hidden,
                                                         "session_token": "c", "region": "us-east-1"}}
    out = io.StringIO()
    assert image.main(["setup", "plan"], stdin=io.StringIO(json.dumps(doc)), stdout=out, data=tmp_path,
                      access_for=boom) == 1
    assert json.loads(out.getvalue()) == {"message": "setup failed (RuntimeError)"}
    assert hidden not in out.getvalue()


@pytest.mark.parametrize("argv", [[], ["setup"], ["setup", "show"], ["serve", "now"], ["setup", "plan", "x"]])
def test_wrong_use_is_one_json_line(tmp_path, clean_env, argv):
    out = io.StringIO()
    assert image.main(argv, stdin=io.StringIO(""), stdout=out, data=tmp_path) == 2
    assert json.loads(out.getvalue()) == {"message": "use: setup plan | setup apply | serve"}


def test_version_line(tmp_path):
    out = io.StringIO()
    assert image.main(["version"], stdout=out, data=tmp_path) == 0
    assert out.getvalue().startswith("tw-s3 ") and out.getvalue().endswith("(install contract v1)\n")
