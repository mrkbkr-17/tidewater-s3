"""Storage tiers: the Storage card (presets, Intelligent-Tiering, custom
steps), old-version and unfinished-upload days per bucket, savings and catches in the plan, and new buckets on
Intelligent-Tiering by default. Offline: sample mode (made-up account) and pure functions."""

from __future__ import annotations

import io
import json
from datetime import datetime, timezone

import pytest

from tidewater_s3 import cli
from tidewater_s3 import transitions as T
from tidewater_s3.apply import needs_name
from tidewater_s3.recipe import BucketRequest, build_plan, request_from_tags, storage_notes
from tidewater_s3.sample import Sample
from tidewater_s3.settings import FOLDER_SPEC_RE, Settings, SettingsError, from_dict
from tidewater_s3.web import BucketsTool, openapi_doc
from tidewater_toolkit import serve

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
ACCOUNT = "111122223333"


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


def bucket(sample, prefix):
    return next(n for n in sample.aws.world.buckets if n.startswith(prefix + "-"))


def facts(doc, label):
    return [f["value"] for f in doc["facts"] if f["label"] == label]


def storage_plan(svc, name, **fields):
    return svc("POST", "/v1/plan", {"type": "s3_bucket", "action": "storage", "bucket": name, "fields": fields})


def lifecycle_moves(plan_doc):
    call = next(c for c in plan_doc["calls"] if c["operation"] == "PutBucketLifecycleConfiguration")
    return {r["ID"]: r["Transitions"] for r in call["parameters"]["LifecycleConfiguration"]["Rules"]
            if r.get("Transitions")}


def lifecycle_rule(plan_doc, rule_id):
    call = next(c for c in plan_doc["calls"] if c["operation"] == "PutBucketLifecycleConfiguration")
    return next(r for r in call["parameters"]["LifecycleConfiguration"]["Rules"] if r["ID"] == rule_id)


# ------------------------------------------------------------ steps

def test_chains_and_intelligent_tiering():
    assert T.parse_chain("INTELLIGENT_TIERING:0") == (("INTELLIGENT_TIERING", 0),)
    assert T.parse_chain("STANDARD_IA:30+GLACIER:90+DEEP_ARCHIVE:180") == (
        ("STANDARD_IA", 30), ("GLACIER", 90), ("DEEP_ARCHIVE", 180))
    rules = list(T.rules(["raw=STANDARD_IA:30+GLACIER_IR:90"]))
    assert rules == [{"ID": "transition:raw", "Status": "Enabled", "Filter": {"Prefix": "raw/"},
                      "Transitions": [{"StorageClass": "STANDARD_IA", "Days": 30},
                                      {"StorageClass": "GLACIER_IR", "Days": 90}]}]


@pytest.mark.parametrize("value,words", [
    ("GLACIER:0", "at least 1 day"),
    ("STANDARD_IA:10", "at least 30 days"),
    ("GLACIER:90+STANDARD_IA:120", "colder"),
    ("GLACIER_IR:90+GLACIER:60", "more days"),
    ("STANDARD_IA:30+GLACIER:40", "Standard IA at least 30 days"),
    ("ONEZONE_IA:30", "choose"),
    ("STANDARD_IA:30,GLACIER:90", "choose"),
])
def test_bad_chains_are_refused_in_plain_words(value, words):
    with pytest.raises(ValueError, match=words):
        T.parse_chain(value)


def test_smart_is_built_in_and_the_last_step_must_come_before_expiry():
    assert T.resolve(["smart"], {}, 30, [], FOLDER_SPEC_RE) == ("INTELLIGENT_TIERING:0",)
    with pytest.raises(ValueError, match="before expiry"):
        T.resolve(["STANDARD_IA:30+GLACIER:400"], {}, 365, [], FOLDER_SPEC_RE)


def test_catches_name_minimum_days_old_versions_reading_and_small_objects():
    lines = T.catches("GLACIER_IR:60+DEEP_ARCHIVE:90", 365, old_version_days=7)
    text = " ".join(lines)
    assert "128 KB" in text
    assert "moved on 30 days after reaching Glacier Instant" in text and "at least 90 days" in text
    assert "kept 7 days; S3 still bills it for 180 days in Deep Archive" in text
    assert "restored before reading" in text
    smart = " ".join(T.catches("INTELLIGENT_TIERING:0", 365, old_version_days=7))
    assert "monitoring" not in smart or "$0.0025" in smart
    assert "no fee to read" in smart and "archive tiers stay off" in smart and "bills" not in smart


def test_saving_line_has_ceiling_and_move_fee_from_the_overview():
    rule = next(T.rules(["INTELLIGENT_TIERING:0"]))
    line = T.savings(rule, {"standard_gb": 100.0, "standard_day": "2026-12-14", "objects": 2_000_000})
    assert "$1.90/month if nothing is read for 90 days" in line
    assert "about $20.00 for 2,000,000 objects" in line and "monitoring at most $5.00 a month" in line
    assert T.saving_sentence(rule, {"standard_gb": 100.0}) == "Could save up to $1.90 a month."
    assert T.saving_sentence(next(T.rules(["logs=STANDARD_IA:30"])), {"standard_gb": 0.01}) == \
        "logs/ could save less than a cent a month."
    glacier = T.savings(next(T.rules(["GLACIER:90"])), None)
    assert "how much shows" in T.saving_sentence(next(T.rules(["GLACIER:90"])), None)
    assert "unknown until the Overview" in glacier and "$0.03 per 1,000 objects" in glacier


# ------------------------------------------------------------ new buckets: Intelligent-Tiering by default

def test_new_bucket_form_starts_on_intelligent_tiering(svc):
    status, form = svc("GET", "/v1/forms/s3_bucket")
    field = next(f for f in form["fields"] if f["key"] == "storage")
    assert status == 200 and field["default"] == "smart" and field["group"] == "Storage"
    assert [c["value"] for c in field["choices"]][:1] == ["smart"] and "standard" in [c["value"] for c in field["choices"]]


def new_fields(**extra):
    return {"owner": "sales", "scope": "project", "project": "crm", "environment": "dev", "sensitivity": "internal",
            "retention": 365, "region": "us-east-1", **extra}


def test_new_bucket_plan_moves_to_intelligent_tiering_without_a_typed_name(svc, sample):
    status, answer = svc("POST", "/v1/plan", {"type": "s3_bucket", "action": "create", "fields": new_fields()})
    assert status == 200, answer
    assert lifecycle_moves(answer["plan"]) == {"transition:/": [{"StorageClass": "INTELLIGENT_TIERING", "Days": 0}]}
    assert answer["plan"]["expected"]["tags"]["TwTransitions"] == "INTELLIGENT_TIERING:0"
    assert answer["confirm_name"] is None
    assert any(n.startswith("Storage: Whole bucket: Intelligent-Tiering from day 0") for n in answer["notes"])
    status, done = svc("POST", "/v1/apply", {"plan": answer["plan"]})
    assert status == 200 and done["status"] == "done", done


def test_new_bucket_can_stay_in_standard_or_take_a_preset(svc):
    status, answer = svc("POST", "/v1/plan", {"type": "s3_bucket", "action": "create",
                                             "fields": new_fields(storage="standard")})
    assert status == 200 and lifecycle_moves(answer["plan"]) == {}
    assert "TwTransitions" not in answer["plan"]["expected"]["tags"]
    status, answer = svc("POST", "/v1/plan", {"type": "s3_bucket", "action": "create",
                                             "fields": new_fields(storage="archive")})
    assert status == 200 and answer["confirm_name"] == answer["bucket"]   # Glacier: typed name
    status, answer = svc("POST", "/v1/plan", {"type": "s3_bucket", "action": "create",
                                             "fields": new_fields(storage="STANDARD_IA:10")})
    assert status == 422 and "storage" in answer["problems"]


def test_the_default_follows_the_setting_and_a_bad_one_is_refused():
    s = from_dict({"default_storage": "standard"})
    req = BucketRequest("sales", "", "dev", "internal", 365, "us-east-1")
    from tidewater_s3.storage_card import new_bucket_moves
    assert new_bucket_moves(None, "", s) == () and new_bucket_moves(None, "", Settings()) == ("smart",)
    assert new_bucket_moves("archive", "", s) == ("archive",) and build_plan(req, s, ACCOUNT)
    with pytest.raises(SettingsError, match="default_storage"):
        from_dict({"default_storage": "GLACIER:0"})
    assert from_dict({"default_storage": "ia"}).default_storage == "ia"


def test_cli_new_defaults_to_smart_and_takes_storage(tmp_path):
    (tmp_path / "s.toml").write_text("")
    base = ["new", "--owner", "sales", "--environment", "dev", "--sensitivity", "internal", "--retention", "365",
            "--offline", "--json", "--settings", str(tmp_path / "s.toml")]
    out = io.StringIO()
    assert cli.main(base, out=out, err=io.StringIO()) == 0
    tags = json.loads(out.getvalue())["plan"]["expected"]["tags"]
    assert tags["TwTransitions"] == "INTELLIGENT_TIERING:0"
    out = io.StringIO()
    assert cli.main([*base, "--storage", "standard", "--old-version-days", "30", "--upload-days", "2"], out=out,
                    err=io.StringIO()) == 0
    doc = json.loads(out.getvalue())["plan"]
    assert "TwTransitions" not in doc["expected"]["tags"]
    assert doc["expected"]["tags"]["TwOldVersionDays"] == "30" and doc["expected"]["tags"]["TwUploadDays"] == "2"
    assert doc["expected"]["lifecycle"]["expire-old-versions"]["old_version_days"] == 30
    assert doc["expected"]["lifecycle"]["abort-unfinished-uploads"]["unfinished_upload_days"] == 2


# ------------------------------------------------------------ the Storage card

def test_bucket_page_links_the_storage_card(svc, sample):
    name = bucket(sample, "models-prod-euw1")
    status, page = svc("GET", f"/v1/pages/buckets/{name}")
    assert status == 200
    assert any(link["key"] == "storage" and link["open"] == f"/v1/pages/buckets/{name}/storage" for link in page["links"])
    assert facts(page, "Storage class") == ["Whole bucket: Intelligent-Tiering from day 0"]


def test_card_shows_moves_days_savings_and_catches(svc, sample):
    name = bucket(sample, "ledger-prod-use1")
    status, card = svc("GET", f"/v1/pages/buckets/{name}/storage")
    assert status == 200, card
    assert card["status"] == "Glacier Instant"
    assert facts(card, "Storage class") == ["Whole bucket: Glacier Instant after 90 days"]
    assert facts(card, "Earlier versions kept") == ["7 days"] and facts(card, "Unfinished uploads cleared after") == ["7 days"]
    saving = next(f for f in card["facts"] if f["label"] == "Saving")
    assert saving["value"] == "Could save up to $0.79 a month." and "Overview ceiling" in saving["details"]
    catches = " ".join(facts(card, "Catch"))
    assert "S3 still bills it for 90 days" in catches and "Object lock keeps each version 2555 days" in catches
    keys = [a["key"] for a in card["actions"]]
    assert keys == ["storage", "smart"] and card["actions"][0]["form"] == f"/v1/forms/s3_bucket_storage?bucket={name}"


def test_card_on_an_intelligent_tiering_bucket_offers_no_switch(svc, sample):
    status, card = svc("GET", f"/v1/pages/buckets/{bucket(sample, 'models-prod-euw1')}/storage")
    assert status == 200 and card["status"] == "Intelligent-Tiering"
    assert [a["key"] for a in card["actions"]] == ["storage"]


def test_storage_form_offers_presets_custom_and_the_bucket_folders(svc, sample):
    name = bucket(sample, "crm-prod-use1")
    status, form = svc("GET", f"/v1/forms/s3_bucket_storage?bucket={name}")
    assert status == 200
    keys = [f["key"] for f in form["fields"]]
    assert keys == ["folder", "storage", "custom", "old_version_days", "upload_days"]
    where = form["fields"][0]
    assert [c["value"] for c in where["choices"]] == ["/", "landing", "raw", "curated"]
    assert where["default"] == "/" and where["choices"][0]["label"] == "Whole bucket" and where["required"]
    values = [c["value"] for c in form["fields"][1]["choices"]]
    assert values[:2] == ["keep", "smart"] and {"ia", "instant", "archive", "deep", "standard", "custom"} <= set(values)
    assert form["submit"]["plan"] == {"type": "s3_bucket", "action": "storage", "bucket": name}


def test_use_intelligent_tiering_needs_no_typed_name_and_the_check_stays_clean(svc, sample):
    name = bucket(sample, "shop-prod-use1")
    status, answer = storage_plan(svc, name, storage="smart")
    assert status == 200 and answer["confirm_name"] is None, answer
    assert lifecycle_moves(answer["plan"]) == {"transition:/": [{"StorageClass": "INTELLIGENT_TIERING", "Days": 0}]}
    assert any("if nothing is read for 90 days" in n for n in answer["notes"])
    assert any("monitoring" in n for n in answer["notes"])
    status, done = svc("POST", "/v1/apply", {"plan": answer["plan"]})
    assert status == 200 and done["status"] == "done", done
    status, card = svc("GET", f"/v1/pages/buckets/{name}/storage")
    assert card["status"] == "Intelligent-Tiering"
    status, page = svc("GET", f"/v1/pages/buckets/{name}")
    assert page["tone"] == "ok"


def test_where_whole_bucket_value_plans_the_whole_bucket(svc, sample):
    name = bucket(sample, "shop-prod-use1")
    status, answer = storage_plan(svc, name, storage="smart", folder="/")
    assert status == 200, answer
    assert lifecycle_moves(answer["plan"]) == {"transition:/": [{"StorageClass": "INTELLIGENT_TIERING", "Days": 0}]}
    assert any(n.startswith("Could save") for n in answer["notes"])


def test_storage_choices_are_short_enough_not_to_be_cut_off():
    from tidewater_s3 import storage_card as SC
    labels = [c["label"] for c in SC.choices(Settings(), keep=True)]
    assert "Intelligent-Tiering" in labels and "Standard-IA after 30 days" in labels
    assert max(len(x) for x in labels) <= 30, labels
    assert SC.short_label([("STANDARD_IA", 30), ("GLACIER", 180)]) == "Standard-IA at 30, then Glacier Flexible at 180 days"


def test_new_bucket_storage_is_not_marked_optional(svc):
    status, form = svc("GET", "/v1/forms/s3_bucket")
    field = next(f for f in form["fields"] if f["key"] == "storage")
    assert field["required"] and field["default"] == "smart"


def test_glacier_preset_needs_the_typed_name(svc, sample):
    name = bucket(sample, "shop-prod-use1")
    status, answer = storage_plan(svc, name, storage="archive")
    assert status == 200 and answer["confirm_name"] == name
    status, doc = svc("POST", "/v1/apply", {"plan": answer["plan"]})
    assert status == 422 and "confirm" in json.dumps(doc)
    status, done = svc("POST", "/v1/apply", {"plan": answer["plan"], "confirm": name})
    assert status == 200 and done["status"] == "done", done


def test_a_folder_scope_keeps_the_other_folders_moves(svc, sample):
    name = bucket(sample, "crm-prod-use1")
    status, answer = storage_plan(svc, name, folder="curated", storage="smart")
    assert status == 200 and answer["confirm_name"] is None, answer
    svc("POST", "/v1/apply", {"plan": answer["plan"]})
    status, answer = storage_plan(svc, name, folder="raw", storage="custom", custom="STANDARD_IA:30+GLACIER:120")
    assert status == 200, answer
    assert lifecycle_moves(answer["plan"]) == {
        "transition:curated": [{"StorageClass": "INTELLIGENT_TIERING", "Days": 0}],
        "transition:raw": [{"StorageClass": "STANDARD_IA", "Days": 30}, {"StorageClass": "GLACIER", "Days": 120}]}
    assert answer["confirm_name"] == name
    # then the whole bucket cannot have moves of its own on top: S3 would apply both
    svc("POST", "/v1/apply", {"plan": answer["plan"], "confirm": name})
    status, answer = storage_plan(svc, name, storage="smart")
    assert status == 422 and "whole bucket's moves already cover every folder" in answer["problems"]["storage"]


def test_overlapping_scopes_are_refused(svc, sample):
    name = bucket(sample, "crm-prod-use1")
    status, answer = storage_plan(svc, name, storage="ia")
    svc("POST", "/v1/apply", {"plan": answer["plan"], "confirm": name})
    status, answer = storage_plan(svc, name, folder="raw", storage="archive")
    assert status == 422 and "cover the same files" in json.dumps(answer)


def test_standard_removes_moves_without_a_typed_name(svc, sample):
    name = bucket(sample, "ledger-prod-use1")
    status, answer = storage_plan(svc, name, storage="standard")
    assert status == 200 and lifecycle_moves(answer["plan"]) == {} and answer["confirm_name"] is None
    status, done = svc("POST", "/v1/apply", {"plan": answer["plan"]})
    assert status == 200 and done["status"] == "done", done


def test_old_versions_and_uploads_per_bucket(svc, sample):
    name = bucket(sample, "ledger-prod-use1")
    status, answer = storage_plan(svc, name, old_version_days="30", upload_days="3")
    assert status == 200, answer
    assert answer["confirm_name"] == name    # for the uploads that go sooner; the Glacier Instant move was already there
    assert lifecycle_rule(answer["plan"], "expire-old-versions")["NoncurrentVersionExpiration"] == {"NoncurrentDays": 30}
    assert lifecycle_rule(answer["plan"], "abort-unfinished-uploads")["AbortIncompleteMultipartUpload"] == {
        "DaysAfterInitiation": 3}
    notes = " ".join(answer["notes"])
    assert "Earlier versions are kept 30 days instead of 7" in notes and "after 3 days instead of 7" in notes
    status, done = svc("POST", "/v1/apply", {"plan": answer["plan"], "confirm": name})
    assert status == 200 and done["status"] == "done", done
    status, card = svc("GET", f"/v1/pages/buckets/{name}/storage")
    assert facts(card, "Earlier versions kept") == ["30 days"]
    # 0 goes back to the settings' default, and fewer days says what is lost
    status, answer = storage_plan(svc, name, old_version_days="0")
    assert status == 200 and "cannot be brought back" in " ".join(answer["notes"])
    assert "TwOldVersionDays" not in answer["plan"]["expected"]["tags"]


@pytest.mark.parametrize("fields,problem", [
    ({"storage": "custom"}, "custom"),
    ({"storage": "custom", "custom": "GLACIER:90+STANDARD_IA:200"}, "custom"),
    ({"old_version_days": "abc"}, "old_version_days"),
    ({"upload_days": "99999"}, "upload_days"),
    ({"storage": "smart", "folder": "Bad Folder"}, "folder"),
])
def test_storage_refusals(svc, sample, fields, problem):
    status, answer = storage_plan(svc, bucket(sample, "shop-prod-use1"), **fields)
    assert status == 422 and problem in answer["problems"], answer


def test_nothing_to_do(svc, sample):
    status, answer = storage_plan(svc, bucket(sample, "models-prod-euw1"), storage="smart")
    assert status == 200 and answer["status"] == "nothing to do"


# ------------------------------------------------------------ the record and the command line

def test_tags_round_trip_and_notes():
    req = BucketRequest("sales", "", "dev", "internal", 365, "us-east-1", transitions=("GLACIER:90",),
                        old_version_days=14, upload_days=2)
    plan = build_plan(req, Settings(), ACCOUNT)
    again = request_from_tags(plan.expected["tags"], "us-east-1")
    assert (again.old_version_days, again.upload_days, again.transitions) == (14, 2, ("GLACIER:90",))
    assert any("bills it for 90 days" in n for n in storage_notes(again, Settings()))
    assert needs_name(plan)


def test_cli_storage_shows_the_card_and_plans(sample):
    name = bucket(sample, "shop-prod-use1")
    out = io.StringIO()
    assert cli.main(["storage", name], aws=sample.aws, out=out, err=io.StringIO()) == 0
    assert "Storage class: Standard only" in out.getvalue() and "Earlier versions kept: 90 days" in out.getvalue()
    out = io.StringIO()
    assert cli.main(["storage", name, "smart", "--json"], aws=sample.aws, out=out, err=io.StringIO()) == 0
    doc = json.loads(out.getvalue())
    assert doc["status"] == "planned"
    out = io.StringIO()
    assert cli.main(["storage", name, "smart", "--apply"], aws=sample.aws, out=out, err=io.StringIO()) == 0, \
        out.getvalue()
    out = io.StringIO()
    assert cli.main(["storage", name, "deep", "--apply"], aws=sample.aws, out=out, err=io.StringIO()) != 0
