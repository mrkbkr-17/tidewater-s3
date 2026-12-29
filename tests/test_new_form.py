"""The New bucket form's calm layout: the names the console reads, the words agreed for it, the same
words in the tool's own refusals, and the same plan as before from the same answers. Sample mode only: no AWS calls."""

from __future__ import annotations

import dataclasses
import re
from datetime import datetime, timezone

import pytest
from schema_check import against
from tidewater_s3 import express
from tidewater_s3 import new_form as NEW
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings
from tidewater_s3.web import BucketsTool
from tidewater_toolkit.serve import Person

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
PERSON = Person("sam-rivera", "admin")
KEY = {"us-east-1": "arn:aws:kms:us-east-1:111122223333:alias/tidewater-buckets"}
ONE = {"regions": ("us-east-1",), "kms_keys": KEY}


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


def make(sample, **settings):
    return BucketsTool(dataclasses.replace(sample.settings, **settings), sample.aws, sample.state, clock=lambda: NOW.timestamp())


def drawn(tool):
    form = tool.form("s3_bucket", {}, PERSON)
    assert against(form, "pages/form.json") == []
    return form, {f["key"]: f for f in form["fields"]}


def start(fields):
    """What a console sends for the form left as it opened."""
    return {k: f["default"] for k, f in fields.items() if f.get("default") not in (None, "")}


def plan(tool, fields):
    return tool.plan({"type": "s3_bucket", "action": "create", "fields": fields}, PERSON)


def refused(tool, fields):
    with pytest.raises(PlanRefused) as e:
        plan(tool, fields)
    return e.value.problems


def test_the_form_asks_for_the_calm_layout_with_the_mockups_promise(sample):
    form, _ = drawn(make(sample))
    assert form["look"] == "calm" and form["chips"] and form["line"]             # older consoles keep the chips
    promise = form["promise"]
    assert promise["line"] == "Private, encrypted and versioned." and promise["more"] == "What does that mean?"
    assert promise["points"] == ["No one on the internet can open it.",
                                 "Every file is encrypted, and only encrypted connections are accepted.",
                                 "An overwritten or deleted file is kept as an earlier version.",
                                 "Only your AWS account owns the files."]
    fast = promise["when"]["values"]["express"]
    assert promise["when"]["field"] == "kind" and fast["line"] == "Private and encrypted."
    assert fast["points"] == [p for p in promise["points"] if "earlier version" not in p]


def test_the_rows_hold_the_settled_answers(sample):
    _, fields = drawn(make(sample))
    rows = {}
    for key, f in fields.items():
        if "row" in f:
            rows.setdefault(f["row"]["label"], []).append(key)
    assert rows == {"Data protection": ["versioning", "object_lock", "lock_days"],
                    "Advanced settings": ["kind", "zone", "retention", "description", "layout", "folders"]}
    said = {key: f["row"]["untouched"] for key, f in fields.items() if "untouched" in f.get("row", {})}
    assert said == dict.fromkeys(rows["Advanced settings"], "Bucket kind, automatic deletion, description and folders")
    assert fields["object_lock"]["row"]["off"] == {"field": "kind", "values": ["express"],
                                                   "line": "Not available on a high-speed bucket"}
    assert not any("ptional" in str(f.get("help")) for f in fields.values())


def test_the_closed_rows_say_their_answers_in_words(sample):
    _, fields = drawn(make(sample, retention_presets={"short": 30, "day": 1}))
    assert fields["kind"]["row"]["says"] == {"values": {"general": "Standard bucket", "express": "High-speed bucket"}}
    assert {c["value"] for c in fields["kind"]["choices"]} == {"general", "express"}
    says = fields["retention"]["row"]["says"]
    assert says == {"values": {"never": "files kept until you delete them", "short": "files deleted after 30 days",
                               "day": "files deleted after 1 day", "1": "files deleted after 1 day"},
                    "other": "files deleted after {answer} days"}
    assert {c["value"] for c in fields["retention"]["choices"]} <= set(says["values"])


def test_the_lock_days_say_when_they_are_needed(sample):
    """They are needed exactly where the tool refuses without them: a lock on, and files that are never deleted."""
    tool = make(sample)
    _, fields = drawn(tool)
    days = fields["lock_days"]
    assert days["row"]["needs"] == "Lock days are missing" and not days.get("required")
    assert days["only_when"] == {"field": "object_lock", "values": ["governance", "compliance"]}
    assert days["required_then"] == {"field": "retention", "values": ["never"]}
    base = {**start(fields), "project": "crm", "protection_locked": False, "object_lock": "governance"}
    base.pop("lock_days", None)
    assert "lock_days" in refused(tool, {**base, "retention": "never"})
    assert plan(tool, {**base, "retention": "90"})["status"] == "planned"


def test_one_region_is_said_under_the_form_and_several_are_asked(sample):
    form, fields = drawn(make(sample, **ONE))
    assert fields["region"]["kind"] == "hidden" and fields["region"]["default"] == "us-east-1"
    assert form["foot"] == "Region: us-east-1, the only one turned on in Settings."
    for regions in (("us-east-1", "eu-west-1"), ("us-east-1", "*")):
        form, fields = drawn(make(sample, regions=regions))
        assert fields["region"]["kind"] == "choice" and "foot" not in form
        assert list(fields).index("region") == list(fields).index("environment") + 1


def test_your_own_key_is_grey_only_when_no_region_has_one(sample):
    def field(**settings):
        f = drawn(make(sample, **settings))[1]["sensitivity"]
        return f, next(c for c in f["choices"] if c["label"] == "Your own encryption key")
    f, own = field(regions=("us-east-1",), kms_keys={})
    assert own["disabled"] is True
    assert f["help"] == ("The bucket is never open to the internet, whichever you pick. Your own encryption key is not set up "
                         "yet in us-east-1.")
    f, own = field(**ONE)
    assert "disabled" not in own and f["help"].endswith("whichever you pick. Your own key costs about $1 a month in each region.")
    f, own = field(regions=("us-east-1", "eu-west-1"), kms_keys=KEY)
    assert "disabled" not in own and "not set up yet in eu-west-1." in f["help"]
    assert f["vary"]["values"]["express"]["help"] == (
        "The bucket is never open to the internet, whichever you pick. This version cannot make a high-speed bucket with your own "
        "encryption key, so it gets Standard encryption.")
    card = f["help_card"]
    assert card["title"] == "Set up your own encryption key" and len(card["steps"]) == 5
    assert "`tw-s3 setup --kms`" in card["steps"][1] and "`tw-s3 setup --kms --apply`" in card["steps"][2]


def test_storage_tiering_says_what_each_choice_does(sample):
    _, fields = drawn(make(sample))
    storage = fields["storage"]
    lines = {c["value"]: c.get("line") for c in storage["choices"]}
    assert lines["smart"] == "AWS moves a file to a cheaper tier when no one reads it. No fee to read it back."
    assert lines["standard"] == "Files stay in the standard tier. Best when everything is read often."
    assert {v for k, v in lines.items() if k not in ("smart", "standard")} == {None}        # the settings' own presets
    fast = storage["vary"]["values"]["express"]
    assert fast["allow_other"] is False and set(lines) - set(fast["hide"]) == {"standard"} == {fast["default"]}
    assert storage["other"]["inline"] is True and fields["retention"]["other"]["inline"] is True


@pytest.mark.parametrize("key,good,bad", [
    ("storage", ["smart", "standard", "ia", "STANDARD_IA:30", "STANDARD_IA:30+GLACIER:90", "STANDARD_IA:30, GLACIER:90"],
     ["STANDARD_IA", "standard_ia:30", "30", "STANDARD_IA:"]),
    ("retention", ["never", "short", "90", "3650"], ["-1", "3 days", "forever", "12345"]),
    ("zone", ["use1-az4", "apne1-az1"], ["us-east-1a", "use1", "USE1-AZ4"]),
    ("name", ["crm-dev-use1-tkb2"], ["CRM", "ab", "a_b_c"]),
    ("lock_days", ["30", ""], ["x", "1.5"]),
])
def test_each_pattern_takes_its_lists_own_values_and_refuses_what_does_not_fit(sample, key, good, bad):
    field = drawn(make(sample))[1][key]
    assert field["wrong"].endswith((".", "tkb2"))
    assert all(re.search(field["pattern"], v) for v in good) and not any(re.search(field["pattern"], v) for v in bad)


@pytest.mark.parametrize("key,value,more", [
    ("name", "My Bucket", {}), ("project", "Bad Name", {}), ("storage", "STANDARD_IA", {}), ("retention", "forever", {}),
    ("retention", "9999", {}), ("lock_days", "x", {"object_lock": "governance"}),
    ("zone", "us-east-1a", {"kind": "express", "storage": "standard"})])
def test_the_tool_refuses_in_the_forms_own_words(sample, key, value, more):
    tool = make(sample)
    _, fields = drawn(tool)
    assert refused(tool, {**start(fields), **more, key: value}) == {key: fields[key]["wrong"]}


def test_a_missing_data_center_and_days_and_a_bad_folder(sample):
    tool = make(sample, regions=("eu-south-1",), kms_keys={})
    _, fields = drawn(tool)
    fast = {**start(fields), "kind": "express", "storage": "standard"}
    assert refused(tool, fast) == {"zone": fields["zone"]["missing"]} == {
        "zone": "Enter the data center's zone ID, such as eus1-az3."}
    assert refused(tool, {**start(fields), "object_lock": "governance"}) == {
        "lock_days": "Files in this bucket are never deleted, so enter how many days each version stays locked, like 30."}
    assert refused(tool, {**start(fields), "folders": "raw, My Files"}) == {
        "folders": 'Change the folder "My Files" to a name, like raw, or a name and days, like raw=30.'}
    # A refusal the form has no words for is as it was: steps that are written right and still cannot be.
    assert "at least 30 days" in refused(tool, {**start(fields), "storage": "STANDARD_IA:5"})["storage"]


def test_the_limits_in_the_words_are_the_settings(sample):
    _, fields = drawn(make(sample, min_retention_days=7, max_retention_days=900, retention_presets={"short": 30}))
    assert fields["retention"]["wrong"] == "Enter after how many days files are deleted, from 7 to 900."


def test_required_tags_without_a_value_are_asked_first(sample):
    tool = make(sample, required_tags=("Owner", "cost-center", "app-id"))
    tags = drawn(tool)[1]["tags"]
    assert tags["ask_first"] is True and tags["hint_first"] == "Your settings ask for these tags on every bucket."
    assert tags["missing"] == "Enter a cost-center and an app-id."
    assert refused(tool, {**start(drawn(tool)[1]), "tags": tags["rows"]}) == {"tags": tags["missing"]}
    assert "ask_first" not in drawn(make(sample))[1]["tags"]


def test_the_data_center_and_its_help(sample):
    zone = drawn(make(sample, **ONE))[1]["zone"]
    assert zone["only_when"] == {"field": "kind", "values": ["express"]}
    assert zone["missing"] == "Enter the data center's zone ID, such as use1-az4."
    assert zone["wrong"] == "Enter a zone ID, such as use1-az4. A name like us-east-1a is not the ID."
    card = zone["help_card"]
    assert "US East (N. Virginia)" in card["steps"][1]
    assert card["see"] == ("An ID like `use1-az4`. High-speed buckets work in `use1-az4`, `use1-az5` and `use1-az6` in this "
                           "region.")
    both = drawn(make(sample, regions=("us-east-1", "eu-west-1")))[1]["zone"]["help_card"]
    assert card["open"] == "/v1/pages/zone-id?region=us-east-1" and "open_with" not in card
    assert (both["open"], both["open_with"]) == ("/v1/pages/zone-id", "region")
    assert "the one you picked on this form" in both["steps"][1] and "`euw1-az3` in Europe (Ireland)." in both["see"]
    unknown = NEW.zone_card(["eu-south-2"], "eu-south-2")
    assert "High-speed" not in unknown["see"] and "eu-south-2." in unknown["steps"][1]
    assert set(NEW.REGION_NAMES) == set(express.ZONES)


# What the console of before this layout sent: a zone and lock days box always there, folders one per line.
@pytest.mark.parametrize("before,now", [
    ({}, {}),
    ({"project": "crm", "environment": "prod", "sensitivity": "confidential"},) * 2,
    ({"retention": "90", "folders": "raw\nexports=30", "description": "Nightly exports"},
     {"retention": "90", "folders": "raw, exports=30", "description": "Nightly exports"}),
    ({"storage": "STANDARD_IA:30+GLACIER:90"}, {"storage": "STANDARD_IA:30, GLACIER:90"}),
    ({"protection_locked": False, "object_lock": "compliance", "lock_days": "30"},) * 2,
    ({"kind": "express", "zone": "use1-az4", "storage": "standard", "protection_locked": True, "versioning": "on", "object_lock": "off"},
     {"kind": "express", "zone": "use1-az4", "storage": "standard", "versioning": None, "object_lock": None}),
    ({"tags": "cost-center=4200"}, {"tags": [{"key": "Owner", "value": "", "from": "owner", "locked": True},
                                              {"key": "cost-center", "value": "4200"}]}),
])
def test_the_same_answers_make_the_same_plan_as_before(sample, before, now):
    tool = make(sample, **ONE)
    base = start(drawn(tool)[1])
    old = plan(tool, {**base, "region": "us-east-1", "zone": "", "lock_days": "", **before})
    new = plan(tool, {k: v for k, v in {**base, **now}.items() if v is not None})
    assert old["plan"] == new["plan"] and old["plan"]["checksum"] == new["plan"]["checksum"]
