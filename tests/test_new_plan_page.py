"""The plan page of a new bucket: what is good to know, everything you chose, and that no note of the plan goes missing. The days
said are the days in the plan's own calls. Sample mode only: no AWS calls."""

from __future__ import annotations

import dataclasses
from datetime import datetime, timezone

import pytest
from schema_check import against
from tidewater_s3 import new_words as WORDS
from tidewater_s3 import web as WEB
from tidewater_s3.recipe import build_plan
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings
from tidewater_s3.web import BucketsTool
from tidewater_toolkit.serve import Person

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
PERSON = Person("sam-rivera", "admin")
KEPT = "Files are kept until you delete them."
OPEN = {"protection_locked": False}


@pytest.fixture
def ask(tmp_path, monkeypatch):
    import boto3

    def no_session(*a, **k):
        raise AssertionError("sample mode made a boto3 session")
    monkeypatch.setattr(boto3, "Session", no_session)
    monkeypatch.setattr(boto3, "client", no_session)
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path / "state")

    def answer(settings=None, **change):
        tool = BucketsTool(dataclasses.replace(sm.settings, **(settings or {})), sm.aws, sm.state, clock=lambda: NOW.timestamp())
        start = {f["key"]: f["default"] for f in tool.form("s3_bucket", {}, PERSON)["fields"] if f.get("default") not in (None, "")}
        doc = tool.plan({"type": "s3_bucket", "action": "create", "fields": {**start, **change}}, PERSON)
        assert against(doc, "service/plan.json") == []
        # Nothing goes missing: each note is in view or, word for word, in the technical details.
        assert all(n in doc["good_to_know"] or n in doc["details"] for n in doc["notes"])
        return doc
    yield answer
    sm.close()


def chosen(doc):
    return {c["label"]: c["value"] for c in doc["chosen"]}


def rules(doc):
    return next(c for c in doc["plan"]["calls"] if c["operation"] == "PutBucketLifecycleConfiguration")["parameters"][
        "LifecycleConfiguration"]["Rules"]


def old_days(doc):
    return next(r["NoncurrentVersionExpiration"]["NoncurrentDays"] for r in rules(doc) if "NoncurrentVersionExpiration" in r)


def test_a_plain_bucket_is_two_lines_and_a_name(ask):
    doc = ask()
    assert doc["title"] == "Check the new bucket" and doc["confirm_label"] == "Create bucket"
    assert doc["lead"] == "Nothing has been made yet. Check this, then create the bucket."
    assert doc["cost"] == "An empty bucket costs nothing. You pay for what you store in it."
    assert doc["good_title"] == "Good to know before you create it"
    assert doc["good_to_know"] == [KEPT, f"If you replace or delete a file, the old copy is kept for {old_days(doc)} days, so you can "
                                         "get it back."]
    assert doc["chosen"][0] == {"label": "Bucket name", "value": doc["bucket"], "name": True}
    assert chosen(doc)["Storage tiering"] == "Intelligent-Tiering" and chosen(doc)["Object lock"] == "Off"
    assert "confirm_warning" not in doc and doc["confirm_name"] is None
    assert doc["summary"] and doc["steps"] and doc["notes"]              # an older console's page


def test_own_days_and_a_folder_with_days_are_the_days_s3_gets(ask):
    doc = ask(retention="standard", folders="raw, exports=30")
    days = {r["Filter"]["Prefix"]: r["Expiration"]["Days"] for r in rules(doc) if "Days" in r.get("Expiration", {})}
    assert days == {"": 365, "exports/": 30}
    assert doc["good_to_know"][:2] == ["Files are deleted 365 days after you add them. S3 does this by itself.",
                                       "Files in the folder exports/ are deleted 30 days after you add them."]
    assert len(set(doc["good_to_know"])) == len(doc["good_to_know"])        # the folder's sentence once
    assert chosen(doc)["Folders"] == "raw, exports=30"


def test_own_steps_and_an_archive_keep_their_fees_in_view(ask):
    doc = ask(storage="STANDARD_IA:30+GLACIER:90")
    good = doc["good_to_know"]
    assert "Reading archived files back costs a fee and can take hours." in good
    assert "Standard-IA: reading costs $0.01 per GB." in good
    assert any("still bills it for 90 days in Glacier Flexible" in g for g in good)
    assert chosen(doc)["Storage tiering"] == "Standard-IA at 30, then Glacier Flexible at 90 days"
    assert "Reading archived files back costs a fee and can take hours." not in ask(storage="ia")["good_to_know"]
    assert chosen(ask(storage="standard"))["Storage tiering"] == "Standard only"


def test_own_key_tags_and_project(ask):
    doc = ask(sensitivity="confidential", project="crm", tags="cost-center=4200\ntest", description="Nightly exports")
    said = chosen(doc)
    assert said["Encryption"] == "Your own encryption key" and said["Project"] == "crm"
    assert said["Tags"] == "cost-center=4200, test" and said["Description"] == "Nightly exports"


def test_governance_says_the_lock_first_and_the_locks_own_days(ask):
    doc = ask(**OPEN, object_lock="governance", lock_days="30")
    assert old_days(doc) == 7
    assert doc["good_to_know"][:5] == [
        "Object lock can never be turned off again. Each file version is locked for 30 days.",
        "Only a special permission can remove a lock.",
        "You pay for a locked file until its lock runs out. The bucket can’t be deleted before then.", KEPT,
        "If you replace or delete a file, the old copy is kept for 30 days, so you can get it back."]
    assert "confirm_warning" not in doc and chosen(doc)["Object lock"] == "Governance mode"


def test_compliance_warns_and_asks_for_the_name(ask):
    doc = ask(**OPEN, object_lock="compliance", lock_days="3")
    assert doc["confirm_warning"] == {
        "title": "Compliance mode can't be undone.",
        "line": "No one can delete a locked file before its lock runs out, not even the root user. You keep paying for it until then."}
    assert doc["confirm_name"] == doc["bucket"] and "Only a special permission can remove a lock." not in doc["good_to_know"]


def test_high_speed_says_one_data_center_no_old_versions_and_its_price(ask):
    doc = ask(kind="express", zone="use1-az4", storage="standard", retention="30", tags="team=blue")
    good = doc["good_to_know"]
    assert good[:3] == ["Files are deleted 30 days after you add them. S3 does this by itself.",
                        "Files are kept in one data center only. If that data center is lost, the files are lost too.",
                        "A deleted or replaced file can't be brought back: this kind of bucket keeps no earlier versions."]
    assert "Storing 100 GB costs about $11 a month, plus requests and transfer." in good and not any("old copy" in g for g in good)
    assert chosen(doc)["Data center"] == "use1-az4" and chosen(doc)["Tags"] == "team=blue"
    assert chosen(doc)["Bucket kind"] == "High-speed bucket"


def test_a_network_rule_and_no_log_bucket_stay_in_view(ask):
    doc = ask({"network_default": {"internal": "vpce:vpce-0a1b2c3d4e5f60718"}, "access_log_buckets": {}})
    assert any(g.startswith("Network: ") and "vpce-0a1b2c3d4e5f60718" in g for g in doc["good_to_know"])
    assert "No record of who used it is kept: no log bucket is set up in this region." in doc["good_to_know"]


def test_a_note_nobody_has_thought_of_is_in_view(ask, monkeypatch):
    def with_note(*a, **k):
        plan = build_plan(*a, **k)
        return dataclasses.replace(plan, notes=(*plan.notes, "Something quite new about this bucket."))
    monkeypatch.setattr(WEB, "build_plan", with_note)
    doc = ask()
    assert doc["good_to_know"][-1] == "Something quite new about this bucket."
    assert WORDS.NOTES_HEAD in doc["details"] and "Something quite new about this bucket." not in doc["details"]
