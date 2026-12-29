"""Tag rules on New bucket and Change: required keys (the person's own and
the ones the tool writes from a field), allowed values, the tool's own tags, rows sent back as drawn, S3's 50 tags.
Offline: sample mode's made-up account, made-up rules; boto3 and the shared rules file of this machine are never used."""

from __future__ import annotations

import json

import pytest
from tidewater_s3 import change as CHANGE
from tidewater_s3 import tags as T
from tidewater_s3 import web as WEB
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.settings import Settings, from_dict

from test_tags import BASE, NEW, ask, bucket, live_tags, make_sample, run, service_for, tagging


def rules_file(path, *rules):
    """A made-up shared rules file: (key, rule, values) tuples."""
    out = ["version = 1"]
    for key, rule, values in rules:
        out += ["[[tag]]", f'key = "{key}"', f'rule = "{rule}"', "values = [" + ", ".join(f'"{v}"' for v in values) + "]"]
    path.write_text("\n".join(out) + "\n")


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A sample console factory: settings in, (service, sample) out; closed at the end."""
    made = []

    def start(settings=None):
        sm = make_sample(tmp_path / str(len(made)), monkeypatch, settings)
        made.append(sm)
        return service_for(sm), sm
    yield start
    for sm in made:
        sm.close()


def create(service, **fields):
    return ask(service, "POST", "/v1/plan", {"type": "s3_bucket", "action": "create", "fields": {**NEW, **fields}})


def change(service, name, **fields):
    return ask(service, "POST", "/v1/plan", {"type": "s3_bucket", "action": "change", "bucket": name, "fields": fields})


def rows_of(form, key):
    return next(f for f in form["fields"] if f["key"] == key)["rows"]


# ------------------------------------------------------------ the rules in force

def test_tool_settings_are_the_rules_when_there_is_no_file(no_shared_tag_rules):
    s = from_dict({"required_tags": ["Owner", "cost-center"], "tag_suggestions": ["cost-center", "team"]})
    r = T.rules(s)
    assert r.source == "tool" and r.required == ["Owner", "cost-center"] and r.suggested == ["team"]
    assert T.where(s) == "setting required_tags"
    assert T.required_words(["cost-center"]).endswith("(setting required_tags)")


def test_a_broken_file_draws_forms_from_the_tools_settings_but_refuses_plans(no_shared_tag_rules):
    no_shared_tag_rules.write_text("version = 2\n")
    s = from_dict({"required_tags": ["Owner", "cost-center"]})
    assert T.rules(s, strict=False).required == ["Owner", "cost-center"]
    assert [r["key"] for r in T.tag_field(s)["rows"]] == ["Owner", "cost-center"]
    for call in (lambda: T.required_keys(s), lambda: T.missing_required({}, s), lambda: T.value_problems({}, s)):
        with pytest.raises(PlanRefused) as e:
            call()
        assert "tag rules file" in e.value.problems["tags"]


def test_tool_keys_include_project_and_extra_tags():
    s = from_dict({"extra_tags": {"CostCentre": "lab"}})
    keys = T.tool_keys(s)
    assert {"Owner", "ManagedBy", "Project", "Description", "CostCentre"} <= keys
    with pytest.raises(PlanRefused) as e:
        T.check([("CostCentre", "x")], s)
    assert "CostCentre is set by the tool; pick another key" == e.value.problems["tags"]
    with pytest.raises(PlanRefused) as e:
        T.check([("Description", "x")], s)
    assert "from the Description field" in e.value.problems["tags"]
    with pytest.raises(PlanRefused) as e:
        T.check([("Project", "x")], s)
    assert "Project is set by the tool; pick another key" == e.value.problems["tags"]
    assert T.check([("Owner", "x"), ("team", "a")], s, skip={"Owner"}) == {"team": "a"}


def test_value_problems_name_the_field_and_join_on_one_field(no_shared_tag_rules):
    rules_file(no_shared_tag_rules, ("Environment", "required", ["dev", "prod"]),
               ("cost-center", "required", ["cc-1"]), ("team", "suggested", ["blue", "green"]))
    s = Settings()
    found = T.value_problems({"Environment": "test", "cost-center": "cc-9", "team": "red", "other": "x"}, s)
    assert found["environment"].startswith("Environment may be dev or prod, not test (tag rules: Settings")
    assert found["tags"].startswith("cost-center may be cc-1, not cc-9")
    assert "; team may be blue or green, not red" in found["tags"]
    assert T.value_problems({"team": "", "cost-center": "cc-1"}, s) == {}     # an empty suggested value is fine


# ------------------------------------------------------------ tag rows a form draws

def test_rows_carry_choices_current_values_and_skip_tool_written_keys(no_shared_tag_rules):
    rules_file(no_shared_tag_rules, ("Owner", "required", []), ("Environment", "required", ["dev", "prod"]),
               ("Purpose", "required", []), ("cost-center", "required", ["cc-1", "cc-2"]), ("team", "suggested", []))
    s = Settings()
    f = T.tag_field(s, key="own_tags", rows=[{"key": "team", "value": "blue"}, {"key": "cost-center", "value": "cc-2"}],
                    current={"Owner": "sales", "Environment": "prod", "cost-center": "cc-1"})
    assert f["rows"] == [
        {"key": "Owner", "value": "sales", "locked": True, "from": "owner"},
        {"key": "Environment", "value": "prod", "locked": True, "choices": ["dev", "prod"], "from": "environment"},
        {"key": "cost-center", "value": "cc-2", "locked": True, "choices": ["cc-1", "cc-2"]},   # given rows win
        {"key": "team", "value": "blue"}]
    assert f["default"] == "cost-center=cc-2\nteam=blue"          # rows from a field are left to that field
    assert f["quick_keys"] == ["team"] and f["key"] == "own_tags"


# ------------------------------------------------------------ New bucket: the person's own required keys

def test_new_required_key_empty_blank_or_filled(world):
    service, _ = world(from_dict({"required_tags": ["Owner", "cost-center", "team"]}))
    status, doc = create(service, tags=[{"key": "cost-center", "value": "  ", "locked": True}])
    assert status == 422 and doc["problems"]["tags"] == "Enter a cost-center and a team."
    status, doc = create(service, tags="cost-center=cc-1\nteam=blue")
    assert status == 200 and {"cost-center": "cc-1", "team": "blue"}.items() <= tagging(doc["plan"]).items()


def test_new_rows_sent_back_as_drawn_are_read(world, no_shared_tag_rules):
    rules_file(no_shared_tag_rules, ("Owner", "required", []), ("Environment", "required", ["dev", "prod"]),
               ("cost-center", "required", ["cc-1", "cc-2"]))
    service, _ = world()
    rows = rows_of(ask(service, "GET", "/v1/forms/s3_bucket")[1], "tags")
    for r in rows:
        if r["key"] == "cost-center":
            r["value"] = "cc-2"
        elif "from" in r:
            r["value"] = "something the console showed"    # the field's value wins
    status, doc = create(service, tags=rows)
    assert status == 200, doc
    tags = tagging(doc["plan"])
    assert tags["cost-center"] == "cc-2" and tags["Owner"] == "sales" and tags["Environment"] == "dev"


def test_new_refuses_the_tools_keys_as_own_tags(world):
    service, _ = world()       # (sample mode never uses extra_tags; tool_keys above covers them)
    for key, words in (("Project", "Project is set by the tool"),
                       ("TwObjectLock", "set by the tool"),
                       ("TwGrantabc", "set by the tool")):
        status, doc = create(service, tags=f"{key}=x")
        assert status == 422 and words in doc["problems"]["tags"], (key, doc)
    # A row for a key a field fills (Owner, Environment, DataSensitivity, Description) is the locked row: the field wins.
    status, doc = create(service, tags="DataSensitivity=public")
    assert status == 200 and tagging(doc["plan"])["DataSensitivity"] == "internal"


def test_new_counts_fifty_tags_with_the_tools(world):
    service, _ = world()
    status, doc = create(service)
    tool = len(tagging(doc["plan"]))
    room = 50 - tool
    status, doc = create(service, tags=[{"key": f"k{i}", "value": ""} for i in range(room)])
    assert status == 200 and len(tagging(doc["plan"])) == 50
    status, doc = create(service, tags=[{"key": f"k{i}", "value": ""} for i in range(room + 1)])
    assert status == 422 and f"the tool sets {tool}, so keep {room} of your own at most" in doc["problems"]["tags"]


def test_new_bad_tag_and_missing_required_are_one_answer(world):
    service, _ = world(from_dict({"required_tags": ["Owner", "cost-center"]}))
    status, doc = create(service, tags="aws:x=1")
    assert status == 422 and "kept by AWS" in doc["problems"]["tags"]


# ------------------------------------------------------------ New bucket: required keys the tool writes from a field

WITH_PURPOSE = {"name_pattern": "{scope}-{purpose}-{environment}-{region_short}-{code}"}


@pytest.mark.parametrize("key, field, fields, settings", [
    ("Description", "description", {}, {}),
    ("Purpose", "purpose", {}, WITH_PURPOSE),
])
def test_new_required_key_from_an_empty_field_is_asked_for(world, no_shared_tag_rules, key, field, fields, settings):
    rules_file(no_shared_tag_rules, ("Owner", "required", []), (key, "required", []))
    service, _ = world(from_dict(settings))
    if key == "Purpose":
        assert "purpose" in [f["key"] for f in ask(service, "GET", "/v1/forms/s3_bucket")[1]["fields"]]
    status, doc = create(service, **fields)
    assert status == 422, doc
    assert doc["problems"][field] == f"Enter a {key}.", doc


def test_new_required_purpose_with_no_purpose_field_says_what_to_change(world, no_shared_tag_rules):
    rules_file(no_shared_tag_rules, ("Owner", "required", []), ("Purpose", "required", []), ("team", "required", []))
    service, _ = world()          # the default naming rule has no {purpose}: the form has no Purpose field
    assert "purpose" not in [f["key"] for f in ask(service, "GET", "/v1/forms/s3_bucket")[1]["fields"]]
    status, doc = create(service, tags="team=blue")
    assert status == 422 and "purpose" not in doc["problems"]
    assert "Enter a Purpose, but" in doc["problems"]["tags"] and "put {purpose} in the naming rule" in doc["problems"]["tags"]
    status, doc = create(service, tags="team=blue", purpose="exports")      # an API caller may still send it
    assert status == 200 and tagging(doc["plan"])["Purpose"] == "exports"


def test_new_required_tool_keys_filled_from_their_fields(world, no_shared_tag_rules):
    rules_file(no_shared_tag_rules, ("Owner", "required", []), ("Description", "required", []),
               ("Purpose", "required", []), ("Project", "required", []), ("Scope", "required", []))
    service, _ = world()
    status, doc = create(service, description="Nightly exports", purpose="exports")
    assert status == 200, doc
    tags = tagging(doc["plan"])
    assert tags["Description"] == "Nightly exports" and tags["Purpose"] == "exports" and tags["Project"] == "crm"


def test_cli_new_required_description_names_the_option(no_shared_tag_rules):
    rules_file(no_shared_tag_rules, ("Owner", "required", []), ("Description", "required", []))
    code, out, err = run(BASE)
    assert code != 0 and "Enter a Description." in out + err and "--description" in out + err
    code, out, _ = run([*BASE, "--description", "CRM exports"])
    assert code == 0 and tagging(json.loads(out)["plan"])["Description"] == "CRM exports"


# ------------------------------------------------------------ Change

def test_change_own_rows_keep_required_values_and_allow_old_gaps(world):
    service, sm = world(from_dict({"required_tags": ["Owner", "cost-center", "team"]}))
    name = bucket(sm, "crm-prod")          # has cost-center, never had team (made before the rule)
    rows = rows_of(ask(service, "GET", f"/v1/forms/s3_bucket_change?bucket={name}")[1], "own_tags")
    assert {"key": "team", "value": "", "locked": True} in rows
    status, doc = change(service, name, own_tags=rows)             # sent back as drawn: nothing to refuse
    assert status == 200, doc
    rows = [r if r["key"] != "cost-center" else {**r, "value": ""} for r in rows]
    status, doc = change(service, name, own_tags=rows)
    assert status == 422 and doc["problems"]["own_tags"].startswith("cost-center is a required tag (setting required_tags)")


def test_change_checks_values_it_sets_not_the_ones_already_there(world, no_shared_tag_rules):
    rules_file(no_shared_tag_rules, ("Owner", "required", []), ("env", "suggested", ["dev", "test"]), ("team", "suggested", []),
               ("Environment", "required", ["dev", "test", "prod"]))
    service, sm = world()
    name = bucket(sm, "crm-prod")          # env = prod, allowed before the rule
    assert change(service, name, tags="team=blue")[0] == 200
    status, doc = change(service, name, tags="env=staging")
    assert status == 422 and "is not a value for env" in doc["problems"]["tags"]
    assert change(service, name, tags="env=dev")[0] == 200


def test_change_remove_tags_refusals(world):
    service, sm = world()
    name = bucket(sm, "crm-prod")
    for key, words in (("TwSizeLimitGB", "tw-s3 limit NAME off"), ("Owner", "set by the tool"),
                       ("ManagedBy", "set by the tool"), ("TwGrantx", "set by the tool"),
                       ("Project", "set by the tool"), ("nope", "there is no tag 'nope' to remove")):
        status, doc = change(service, name, remove_tags=[key])
        assert status == 422 and words in doc["problems"]["tags"], (key, doc)
    status, doc = change(service, name, remove_tags=["env"])
    assert status == 200 and "env" not in tagging(doc["plan"])


def test_change_rows_cannot_take_the_tools_keys(world):
    service, sm = world()
    name = bucket(sm, "crm-prod")
    for key in ("TwGrantx", "ManagedBy", "Project", "TwSizeLimitGB"):
        status, doc = change(service, name, own_tags=[{"key": key, "value": "1"}])
        assert status == 422 and "own_tags" in doc["problems"], (key, doc)


def test_change_fallback_rows_sent_back_as_drawn(world, monkeypatch):
    """The Change form when the bucket's tags cannot be read: rows add or change, the locked rows start empty.
    Sent back as drawn, the locked rows change nothing (Owner follows its field, an empty required row keeps
    the bucket's value)."""
    service, sm = world(from_dict({"required_tags": ["Owner", "cost-center"]}))
    name = bucket(sm, "crm-prod")

    def unreadable(*a, **k):
        raise RuntimeError("AccessDenied")
    with monkeypatch.context() as m:
        m.setattr(WEB, "bucket_tags", unreadable)
        form = ask(service, "GET", f"/v1/forms/s3_bucket_change?bucket={name}")[1]
    assert not any("source" in f for f in form["fields"])        # the one list can't show tags nobody could read
    rows = rows_of(form, "tags")
    assert [r["key"] for r in rows] == ["Owner", "cost-center"] and all(r["value"] == "" for r in rows)
    status, doc = change(service, name, tags=[*rows, {"key": "team", "value": "blue"}], remove_tags="env")
    assert status == 200, doc
    after = tagging(doc["plan"])
    assert after["team"] == "blue" and after["cost-center"] == "cc-1001" and after["Owner"] == "sales"
    assert "env" not in after
    filled = [{**r, "value": "cc-2"} if r["key"] == "cost-center" else r for r in rows]
    status, doc = change(service, name, tags=filled)
    assert status == 200 and tagging(doc["plan"])["cost-center"] == "cc-2"
    status, doc = change(service, name, tags="Owner=ana")          # typed by hand: still refused
    assert status == 422 and "Owner field" in doc["problems"]["tags"]


def test_change_counts_fifty_tags_once(world):
    service, sm = world()
    name = bucket(sm, "crm-prod")          # a project bucket: Project is the tool's and the bucket's
    have = live_tags(sm, name)
    room = 50 - len(have)
    status, doc = change(service, name, tags=[{"key": f"k{i}", "value": ""} for i in range(room)])
    assert status == 200, doc
    assert len(tagging(doc["plan"])) == 50
    status, doc = change(service, name, tags=[{"key": f"k{i}", "value": ""} for i in range(room + 1)])
    assert status == 422 and "S3 allows 50 tags" in doc["problems"]["tags"]


def test_change_offers_a_required_description_it_would_lose(sample_aws, no_shared_tag_rules):
    rules_file(no_shared_tag_rules, ("Owner", "required", []), ("Description", "required", []))
    sm, name = sample_aws
    plan = CHANGE.plan_change(sm.aws.s3, sm.aws.world.account, sm.settings, name, description="", own_tags=[])
    assert any("Your settings now ask for Description." in n for n in plan.notes)
    plan = CHANGE.plan_change(sm.aws.s3, sm.aws.world.account, sm.settings, name, description="New words")
    assert plan.expected["tags"]["Description"] == "New words"


def test_change_may_leave_a_required_description_a_bucket_never_had(sample_aws, no_shared_tag_rules):
    rules_file(no_shared_tag_rules, ("Owner", "required", []), ("Description", "required", []), ("team", "suggested", []))
    sm, name = sample_aws
    tagset = sm.aws.world.buckets[name]["config"]["tagging"]["TagSet"]
    tagset[:] = [t for t in tagset if t["Key"] != "Description"]
    plan = CHANGE.plan_change(sm.aws.s3, sm.aws.world.account, sm.settings, name, set_tags={"team": "blue"})
    assert "Description" not in plan.expected["tags"] and plan.expected["tags"]["team"] == "blue"


def test_drawn_rows_drop_rows_that_set_nothing():
    assert T.drawn_rows({"key": "Owner", "value": "", "locked": True, "from": "owner"}) == []
    assert T.drawn_rows({"key": "team", "value": "blue"}) == [{"key": "team", "value": "blue"}]
    assert T.drawn_rows([{"key": "cc", "value": " ", "locked": True}, {"key": "cc2", "value": "x", "locked": True},
                         "env=dev"]) == [{"key": "cc2", "value": "x", "locked": True}, "env=dev"]
    assert T.drawn_rows("env=dev") == "env=dev" and T.drawn_rows({"env": "dev"}) == {"env": "dev"}


def test_required_keys_with_no_field_are_named_together_on_tags(no_shared_tag_rules):
    rules_file(no_shared_tag_rules, ("Owner", "required", []), ("Folders", "required", []),
               ("TwObjectLock", "required", []))
    found = T.missing_tool_tags({"Owner": "sales"}, Settings())
    assert list(found) == ["tags"] and "Please fill in Folders" in found["tags"] and "; Please fill in TwObjectLock" in found["tags"]
    # A change names only keys that lose a value; Owner is left to its field's own check.
    assert T.missing_tool_tags({"Owner": ""}, Settings(), had={"Owner": "x"}) == {}
    assert "keep a value" in T.missing_tool_tags({}, Settings(), had={"Folders": "raw"})["tags"]


def test_change_with_a_broken_rules_file_refuses_in_plain_words(world, no_shared_tag_rules):
    service, sm = world()
    name = bucket(sm, "crm-prod")
    no_shared_tag_rules.write_text("version = 'one'\n")
    status, doc = change(service, name, tags="team=blue")
    assert status == 422 and "tag rules file" in doc["problems"]["tags"]


@pytest.fixture
def sample_aws(tmp_path, monkeypatch):
    sm = make_sample(tmp_path, monkeypatch)
    yield sm, bucket(sm, "crm-prod")
    sm.close()
