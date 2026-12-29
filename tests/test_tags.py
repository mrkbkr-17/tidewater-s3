"""Tag rows on the New bucket and Change forms: any shape in, bare words allowed, plain checks (offline)."""

from __future__ import annotations

import io
import json
from datetime import datetime, timezone

import pytest
from tidewater_s3 import cli
from tidewater_s3 import tags as T
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.sample import SAMPLE_OWN_TAGS, Sample
from tidewater_s3.settings import Settings, SettingsError, from_dict
from tidewater_s3.web import BucketsTool, openapi_doc
from tidewater_toolkit import serve

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
NEW = {"owner": "sales", "scope": "project", "project": "crm", "environment": "dev", "sensitivity": "internal",
       "retention": "long"}


def make_sample(tmp_path, monkeypatch, settings=None):
    import boto3

    def no_session(*a, **k):
        raise AssertionError("made a boto3 session")
    monkeypatch.setattr(boto3, "Session", no_session)
    monkeypatch.setattr(boto3, "client", no_session)
    return Sample(settings or Settings(), now=lambda: NOW, folder=tmp_path / "state")


@pytest.fixture
def sample(tmp_path, monkeypatch):
    sm = make_sample(tmp_path, monkeypatch)
    yield sm
    sm.close()


def service_for(sm):
    tool = BucketsTool(sm.settings, sm.aws, sm.state, clock=lambda: NOW.timestamp())
    return serve.Service(tool, open=True, tool_id=sm.settings.plugin_id, openapi_doc=openapi_doc())


def ask(service, method, path, body=None):
    return service.handle(method, path, {}, json.dumps(body).encode() if body is not None else b"")


@pytest.fixture
def svc(sample):
    service = service_for(sample)

    def call(method, path, body=None, want=200):
        status, doc = ask(service, method, path, body)
        assert status == want, (path, doc)
        return doc
    return call


def bucket(sample, prefix):
    return next(n for n in sample.aws.world.buckets if n.startswith(prefix + "-") and "copy" not in n)


def live_tags(sample, name):
    return {t["Key"]: t["Value"] for t in sample.aws.world.buckets[name]["config"]["tagging"]["TagSet"]}


def tagging(plan):
    call = next(c for c in plan["calls"] if c["operation"] == "PutBucketTagging")
    return {t["Key"]: t["Value"] for t in call["parameters"]["Tagging"]["TagSet"]}


# ------------------------------------------------------------ parse and check

def test_parse_takes_every_shape():
    assert T.parse(None) == [] and T.parse("") == [] and T.parse([]) == []
    assert T.parse([{"key": "env", "value": "dev"}, {"key": "test", "value": ""}, {"key": "", "value": ""}]) == \
        [("env", "dev"), ("test", "")]
    assert T.parse({"env": "dev", "test": None}) == [("env", "dev"), ("test", "")]
    assert T.parse("env=dev\ntest\n\n cost-center = 12 ") == [("env", "dev"), ("test", ""), ("cost-center", "12")]
    assert T.parse("env=dev, test") == [("env", "dev"), ("test", "")]       # commas part tags too
    assert T.parse(["env=dev", "test"]) == [("env", "dev"), ("test", "")]   # CLI --tag
    assert T.parse({"key": "env", "value": "dev", "locked": True}) == [("env", "dev")]
    assert T.parse(["a=b=c"]) == [("a", "b=c")]                              # = may be in a value
    with pytest.raises(PlanRefused):
        T.parse(42)


def test_a_bare_word_is_a_key_with_an_empty_value():
    assert T.check(T.parse("test"), Settings()) == {"test": ""}


@pytest.mark.parametrize("rows, words", [
    ([("", "dev")], "has a value but no key"),
    ([("k" * 129, "")], "at most 128"),
    ([("env", "v" * 257)], "at most 256"),
    ([("aws:created", "x")], "kept by AWS"),
    ([("AWS:x", "x")], "kept by AWS"),
    ([("bad,key", "x")], "a key may use"),
    ([("env", "a<b")], "a value may use"),
    ([("env", "1"), ("env", "2")], "env is there twice"),
    ([("Owner", "x")], "Owner is set by the tool from the Owner field"),
    ([("ManagedBy", "x")], "set by the tool"),
    ([("TwGrant1", "x")], "set by the tool"),
    ([("TwSizeLimitGB", "5")], "Size limit"),
])
def test_check_says_what_is_wrong_in_plain_words(rows, words):
    with pytest.raises(PlanRefused) as e:
        T.check(rows, Settings())
    assert words in e.value.problems["tags"] and "--tag" not in e.value.problems["tags"]


def test_limits_hold_at_the_edges():
    ok = T.check([("k" * 128, "v" * 256), ("x", "")], Settings())
    assert len(ok) == 2
    assert T.check([("owner", "ana"), ("project", "crm")], Settings()) == {"owner": "ana", "project": "crm"}


def test_required_and_suggestions_settings():
    s = from_dict({"required_tags": ["Owner", "cost-center"], "tag_suggestions": ["env", "team"]})
    assert s.required_tags == ("Owner", "cost-center") and s.tag_suggestions == ("env", "team")
    assert T.missing_required({}, s) == ["cost-center"]        # Owner is always written by the tool
    assert T.missing_required({"cost-center": "  "}, s) == ["cost-center"]
    assert T.missing_required({"cost-center": "12"}, s) == []
    assert "Please fill in cost-center" in T.required_words(["cost-center"])
    for bad in ({"required_tags": ["aws:x"]}, {"tag_suggestions": ["bad,key"]}, {"required_tags": [f"k{i}" for i in range(21)]}):
        with pytest.raises(SettingsError):
            from_dict(bad)


# ------------------------------------------------------------ New bucket form and plan

def test_new_form_has_tag_rows_with_owner_locked(svc):
    form = svc("GET", "/v1/forms/s3_bucket")
    f = next(x for x in form["fields"] if x["key"] == "tags")
    assert f["kind"] == "list" and f["pairs"] is True and f["add_label"] == "Add a tag"
    assert f["quick_keys"] == [] and f["source"] == "tags" and "ManagedBy" in f["skip"] and "was" not in f
    assert f["label"] == "Other tags" and f["hint"] == "Tidewater adds the owner, project and environment tags for you."
    assert "ask_first" not in f and "missing" not in f          # no required tag is empty
    assert f["rows"] == [{"key": "Owner", "value": "", "locked": True, "from": "owner"}]
    # A console without rows draws one text box: same rows as text, the Owner row left to the Owner field.
    assert f["default"] == "" and f["help"].startswith(f["hint"]) and "One per line" in f["help"]
    assert f["key_label"] == "Key" and f["value_label"] == "Value"


def test_new_plan_takes_rows_text_and_bare_words(svc):
    rows = [{"key": "Owner", "value": "ignored", "locked": True, "from": "owner"},
            {"key": "env", "value": "dev"}, {"key": "test", "value": ""}, {"key": "", "value": ""}]
    plan = svc("POST", "/v1/plan", {"type": "s3_bucket", "action": "create", "fields": {**NEW, "tags": rows}})["plan"]
    tags = tagging(plan)
    assert tags["env"] == "dev" and tags["test"] == "" and tags["Owner"] == "sales"
    assert any("Your own tags: env = dev, test (no value)." in n for n in plan["notes"])
    # An older console's single box: one per line, a bare word is fine.
    plan = svc("POST", "/v1/plan", {"type": "s3_bucket", "action": "create", "fields": {**NEW, "tags": "test"}})["plan"]
    assert tagging(plan)["test"] == ""


def test_new_plan_refuses_a_bad_tag_beside_other_problems(sample):
    service = service_for(sample)
    status, doc = ask(service, "POST", "/v1/plan", {"type": "s3_bucket", "action": "create",
                                                    "fields": {**NEW, "owner": "", "tags": [{"key": "aws:x", "value": "1"}]}})
    assert status == 422
    text = json.dumps(doc)
    assert "Please pick an Owner" in text and "kept by AWS" in text and "--tag" not in text


def test_required_tags_are_prefilled_rows_and_asked_in_plain_words(tmp_path, monkeypatch):
    sm = make_sample(tmp_path, monkeypatch, from_dict({"required_tags": ["Owner", "cost-center"]}))
    try:
        service = service_for(sm)
        form = ask(service, "GET", "/v1/forms/s3_bucket")[1]
        f = next(x for x in form["fields"] if x["key"] == "tags")
        assert f["rows"] == [{"key": "Owner", "value": "", "locked": True, "from": "owner"},
                                {"key": "cost-center", "value": "", "locked": True}]
        status, doc = ask(service, "POST", "/v1/plan", {"type": "s3_bucket", "action": "create", "fields": {
            **NEW, "tags": f["rows"]}})
        assert status == 422
        text = json.dumps(doc)
        assert doc["problems"]["tags"] == f["missing"] == "Enter a cost-center." and "--tag" not in text
        assert f["ask_first"] is True and f["hint_first"] == "Your settings ask for this tag on every bucket."
        status, doc = ask(service, "POST", "/v1/plan", {"type": "s3_bucket", "action": "create", "fields": {
            **NEW, "tags": [{"key": "cost-center", "value": "cc-7"}]}})
        assert status == 200 and tagging(doc["plan"])["cost-center"] == "cc-7"
    finally:
        sm.close()


def test_new_plan_counts_s3s_fifty_tags(svc, sample):
    service = service_for(sample)
    many = [{"key": f"k{i}", "value": ""} for i in range(45)]
    status, doc = ask(service, "POST", "/v1/plan", {"type": "s3_bucket", "action": "create", "fields": {**NEW, "tags": many}})
    assert status == 422 and "S3 allows 50 tags" in json.dumps(doc)


# ------------------------------------------------------------ Change form and plan

def test_change_form_shows_the_buckets_own_tags_as_rows(svc, sample):
    name = bucket(sample, "crm-prod")
    form = svc("GET", f"/v1/forms/s3_bucket_change?bucket={name}")
    keys = [f["key"] for f in form["fields"]]
    assert "own_tags" in keys and "remove_tags" not in keys and "tags" not in keys
    f = next(x for x in form["fields"] if x["key"] == "own_tags")
    assert f["pairs"] is True
    assert f["rows"] == [{"key": "Owner", "value": "sales", "locked": True, "from": "owner"},
                            *[{"key": k, "value": v} for k, v in SAMPLE_OWN_TAGS["sales-exports"].items()]]
    assert "Take a tag out to remove it" in f["hint"]
    assert f["default"] == "cost-center=cc-1001\nenv=prod\nreviewed="


def test_change_from_the_text_box_of_a_console_without_rows(svc, sample):
    name = bucket(sample, "crm-prod")
    form = svc("GET", f"/v1/forms/s3_bucket_change?bucket={name}")
    box = next(x for x in form["fields"] if x["key"] == "own_tags")["default"]
    edited = box.replace("env=prod\n", "") + "\ntest"
    after = tagging(svc("POST", "/v1/plan", {"type": "s3_bucket", "action": "change", "bucket": name,
                                             "fields": {"own_tags": edited}})["plan"])
    assert "env" not in after and after["test"] == "" and after["reviewed"] == "" and after["cost-center"] == "cc-1001"


def test_change_rows_remove_add_and_keep_the_tools_tags(svc, sample):
    name = bucket(sample, "crm-prod")
    before = live_tags(sample, name)
    sample.aws.world.buckets[name]["config"]["tagging"]["TagSet"].append({"Key": "TwSizeLimitGB", "Value": "50"})
    rows = [{"key": "Owner", "value": "", "locked": True, "from": "owner"},
            {"key": "cost-center", "value": "cc-1002"}, {"key": "team", "value": ""}]
    plan = svc("POST", "/v1/plan", {"type": "s3_bucket", "action": "change", "bucket": name,
                                    "fields": {"own_tags": rows}})["plan"]
    after = tagging(plan)
    assert after["cost-center"] == "cc-1002" and after["team"] == ""
    assert "env" not in after and "reviewed" not in after                  # rows removed
    assert after["TwSizeLimitGB"] == "50" and after["Owner"] == before["Owner"]
    assert after["ManagedBy"] == before["ManagedBy"]
    done = svc("POST", "/v1/apply", {"plan": plan})
    assert done["status"] == "done", done
    assert "env" not in live_tags(sample, name)


def test_change_with_a_bare_word_in_the_old_tags_field(svc, sample):
    name = bucket(sample, "crm-prod")
    plan = svc("POST", "/v1/plan", {"type": "s3_bucket", "action": "change", "bucket": name,
                                    "fields": {"tags": "test"}})["plan"]
    assert tagging(plan)["test"] == "" and tagging(plan)["env"] == "prod"   # added; the others stay


def test_change_keeps_a_required_tag(tmp_path, monkeypatch):
    sm = make_sample(tmp_path, monkeypatch, from_dict({"required_tags": ["Owner", "cost-center"]}))
    try:
        service = service_for(sm)
        name = bucket(sm, "crm-prod")
        status, doc = ask(service, "POST", "/v1/plan", {"type": "s3_bucket", "action": "change", "bucket": name,
                                                        "fields": {"own_tags": [{"key": "env", "value": "prod"}]}})
        assert status == 422 and "cost-center is a required tag" in json.dumps(doc)
        form = ask(service, "GET", f"/v1/forms/s3_bucket_change?bucket={name}")[1]
        f = next(x for x in form["fields"] if x["key"] == "own_tags")
        assert f["rows"][:2] == [{"key": "Owner", "value": "sales", "locked": True, "from": "owner"},
                                    {"key": "cost-center", "value": "cc-1001", "locked": True}]
        assert [r["key"] for r in f["rows"]].count("cost-center") == 1
        status, doc = ask(service, "POST", "/v1/plan", {"type": "s3_bucket", "action": "change", "bucket": name,
                                                        "fields": {"own_tags": [{"key": "cost-center", "value": "cc-1"}]}})
        assert status == 200
    finally:
        sm.close()


# ------------------------------------------------------------ CLI

def run(argv):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(argv, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


BASE = ["new", "--owner", "sales", "--project", "crm", "--environment", "dev", "--sensitivity", "internal",
        "--retention", "365", "--offline", "--json"]


def test_cli_new_tags_and_bare_words():
    code, out, _ = run([*BASE, "--tag", "env=dev", "--tag", "test"])
    assert code == 0
    tags = tagging(json.loads(out)["plan"])
    assert tags["env"] == "dev" and tags["test"] == ""


def test_cli_new_missing_required_tag_names_the_option(tmp_path):
    settings = tmp_path / "s.toml"
    settings.write_text('required_tags = ["Owner", "cost-center"]\n')
    code, out, err = run([*BASE, "--settings", str(settings)])
    assert code != 0
    text = out + err
    assert "Please fill in cost-center" in text and "--tag cost-center=VALUE" in text
