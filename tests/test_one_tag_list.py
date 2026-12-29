"""S3's forms, commands and settings on the one list of tags (Settings, Tags in the console). Offline: sample mode's made-up account."""

from __future__ import annotations

import json

import pytest

from tidewater_s3 import asked
from tidewater_s3 import tag_list as TL
from tidewater_s3.check import check
from tidewater_s3.recipe import BucketRequest, PlanRefused
from tidewater_s3.settings import Settings

from test_tags import BASE, NEW, ask, bucket, make_sample, run, service_for, tagging

LIST = """
[[tag]]
key = "Owner"
rule = "required"

[[tag]]
key = "Project"
rule = "required"
values = ["crm", "ledger"]

[[tag]]
key = "Environment"
rule = "required"
values = ["dev", "live"]

[[tag]]
key = "cost-center"
rule = "required"
values = ["cc-1", "cc-2"]
"""


@pytest.fixture
def listed(tmp_path, monkeypatch, no_shared_tag_rules):
    no_shared_tag_rules.write_text(LIST)
    sm = make_sample(tmp_path, monkeypatch)
    yield sm, service_for(sm), no_shared_tag_rules
    sm.close()


def fields(form):
    return {f["key"]: f for f in form["fields"]}


def test_new_bucket_takes_its_choices_and_its_tags_from_the_list(listed):
    _, service, path = listed
    got = fields(ask(service, "GET", "/v1/forms/s3_bucket")[1])
    assert [c["value"] if isinstance(c, dict) else c for c in got["environment"]["choices"]] == ["dev", "live"]
    assert got["environment"]["default"] == "dev" and not got["environment"].get("allow_other")
    assert [c["value"] if isinstance(c, dict) else c for c in got["project"]["choices"]][1:] == ["crm", "ledger"] and not got["project"].get("allow_other")
    tags = got["tags"]
    assert tags["source"] == "tags" and "was" not in tags and {"ManagedBy", "DataSensitivity", "RetentionDays"} <= set(tags["skip"])
    assert not {"Owner", "Project", "Environment"} & set(tags["skip"]) and tags["rows"] and tags["help"]     # an older console draws these
    path.write_text(LIST.replace('"ledger"]', '"ledger"]\nnew_values = true').replace('"live"]', '"live"]\nnew_values = true'))
    got = fields(ask(service, "GET", "/v1/forms/s3_bucket")[1])
    assert got["project"]["allow_other"] and got["environment"]["allow_other"]


@pytest.mark.parametrize("answers, field, words", [
    ({"tags": []}, "tags", "Pick a cost-center."),
    ({"tags": [{"key": "cost-center", "value": "cc-9"}]}, "tags", '"cc-9" is not a value for cost-center. Pick one from the list.'),
    ({"tags": [{"key": "cost-center", "value": "cc-1"}, {"key": "costcenter", "value": "x"}]}, "tags",
     "Use cost-center, so it's spelled the same everywhere."),
    ({"tags": [{"key": "cost-center", "value": "cc-1"}, {"key": "mood", "value": "x"}]}, "tags",
     '"mood" is not on the list. Pick a tag from the list.'),
    ({"tags": "cost-center=cc-1", "project": "other"}, "project", '"other" is not a value for Project. Pick one from the list.'),
])
def test_the_api_refuses_in_the_toolkits_words(listed, answers, field, words):
    _, service, _ = listed
    status, doc = ask(service, "POST", "/v1/plan", {"type": "s3_bucket", "action": "create", "fields": {**NEW, **answers}})
    assert status == 422 and doc["problems"][field] == words, doc


def test_the_command_checks_the_same_rules(no_shared_tag_rules):
    no_shared_tag_rules.write_text(LIST)
    code, out, err = run([*BASE, "--tag", "mood=x", "--tag", "cost-center=cc-1"])
    assert code != 0 and "is not on the list. Pick a tag from the list." in out + err
    code, out, err = run([*BASE, "--tag", "cost-center=cc-1"])
    assert code == 0 and tagging(json.loads(out)["plan"])["cost-center"] == "cc-1", out + err


def test_a_personal_bucket_is_not_asked_for_a_project(listed):
    _, service, _ = listed
    status, doc = ask(service, "POST", "/v1/plan", {"type": "s3_bucket", "action": "create", "fields": {
        **NEW, "scope": "personal", "project": "ana", "tags": "cost-center=cc-1"}})
    assert status == 200 and "Project" not in tagging(doc["plan"]), doc


def test_a_bucket_from_before_the_list_keeps_what_it_has(listed):
    """Its environment, prod, is not on the list: it is still as it was set up, can be changed, and keeps its tags."""
    sm, service, _ = listed
    name = bucket(sm, "crm-prod")
    entry = next(b for b in check(sm.aws.s3, sm.aws.account_id(), sm.settings).buckets if b["bucket"] == name)
    assert entry["status"] == "ok", entry
    for url in (f"/v1/forms/s3_bucket_change?bucket={name}", f"/v1/forms/tags?id={name}"):
        status, form = ask(service, "GET", url)
        field = next(f for f in form["fields"] if f.get("source") == "tags")
        assert status == 200 and {"Owner", "Project", "Environment"} <= set(field["was"]) and "TwOldVersionDays" not in field["was"]
    assert [f["key"] for f in form["fields"]] == ["own_tags"]
    kept = [{"key": k, "value": v} for k, v in field["was"].items() if k not in {"Owner", "Project", "Environment", *field["skip"]}]
    body = {**form["submit"]["plan"], "fields": {"own_tags": [r for r in kept if r["key"] != "cost-center"]}}
    status, doc = ask(service, "POST", "/v1/plan", body)
    assert status == 200 and "cost-center" not in tagging(doc["plan"]), doc       # a missing one is only offered
    assert "Your settings now ask for cost-center." in json.dumps(doc)
    after = tagging(doc["plan"])
    assert after["Environment"] == "prod" and after["ManagedBy"] == "tidewater-s3" and all(after[r["key"]] == r["value"] for r in kept
                                                                                         if r["key"] != "cost-center")
    status, doc = ask(service, "POST", "/v1/plan", {**body, "fields": {"own_tags": [*kept, {"key": "mood", "value": "x"}]}})
    assert status == 422 and doc["problems"]["own_tags"] == '"mood" is not on the list. Pick a tag from the list.'


def test_an_environment_picked_now_must_be_on_the_list(listed):
    sm, *_ = listed
    with pytest.raises(PlanRefused) as e:
        asked.adopt(sm.settings, BucketRequest(owner="sales", purpose="", environment="qa", sensitivity="internal", retention_days=30,
                                               region="us-east-1"))
    assert e.value.problems == {"environment": "pick one of dev, live"}


def test_without_a_list_the_settings_count(no_shared_tag_rules):
    s = Settings(environments=("dev", "qa"), default_environment="qa")
    assert TL.environments(s) == ("dev", "qa") and TL.start(s) == "qa" and not TL.new_ones(s)
    no_shared_tag_rules.write_text("not toml [")
    assert TL.environments(s) == ("dev", "qa")
    no_shared_tag_rules.write_text(LIST)
    assert TL.environments(s) == ("dev", "live") and TL.start(s) == "dev"


def test_the_settings_page_points_to_the_one_list(listed):
    _, service, _ = listed
    shown = {f["key"] for sec in service.tool.manifest()["settings"]["sections"] for f in sec["fields"]}
    assert not shown & {"required_tags", "tag_suggestions", "extra_tags", "environments", "sensitivities", "kms_sensitivities"}
    assert "cost_tags" in shown
    assert "Tags and environments are in Settings, Tags." in [x["line"] for x in service.tool.settings_doc()["status"]]
