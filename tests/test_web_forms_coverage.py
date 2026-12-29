"""The S3 web forms on made-up readings: every New bucket field, the
folded Folders options, bad names, values of the wrong kind, and every refusal landing on a field the form draws,
so the console shows it next to that field. Sample mode only: the made-up account, no AWS calls."""

from __future__ import annotations

import dataclasses
import itertools
import json
import re
import time
from datetime import datetime, timezone

import pytest
from tidewater_s3 import owners as OWNERS
from tidewater_s3.recipe import CODE_RE, PlanRefused
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings
from signed_note import SECRET, signed
from tidewater_s3 import web as WEB
from tidewater_s3.web import BucketsTool, S3Service, SignedPerson, openapi_doc
from tidewater_toolkit.serve import NotFound, Person

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
PERSON = Person("sam-rivera", "admin")
WRONG_KINDS = [3, 3.5, True, ["a"], {"a": 1}]
ODD_DIGITS = ["²", "1²", "١٢", "½"]          # str.isdigit() or isnumeric() says yes; int() refuses or misreads
BUCKET_FORMS = ("notify", "cors", "replicate", "tiering", "storage", "inventory", "lock", "limit", "backup",
                "access", "grant", "change")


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


def make_tool(sample, **settings):
    s = dataclasses.replace(sample.settings, **settings) if settings else sample.settings
    return BucketsTool(s, sample.aws, sample.state, clock=lambda: NOW.timestamp())


@pytest.fixture
def tool(sample):
    return make_tool(sample)


@pytest.fixture
def bucket(sample):
    return next(n for n in sorted(sample.aws.world.buckets) if n.startswith("chen-li-"))


def drawn(tool, key="s3_bucket", **query):
    return tool.form(key, query, PERSON)


def keys(form):
    return [f["key"] for f in form["fields"]]


def new_fields(tool, **change):
    """The New bucket form as the console sends it untouched (its defaults), with Standard encryption picked."""
    form = drawn(tool)
    fields = {f["key"]: f["default"] for f in form["fields"] if f.get("default") not in (None, "")}
    return {**fields, "sensitivity": "internal", **change}


def plan(tool, fields, action="create", bucket=None, **body):
    return tool.plan({"type": "s3_bucket", "action": action, "fields": fields,
                      **({"bucket": bucket} if bucket else {}), **body}, PERSON)


def refused(tool, fields, action="create", bucket=None, **body):
    with pytest.raises(PlanRefused) as e:
        plan(tool, fields, action, bucket, **body)
    return e.value.problems


def form_fields_of(tool, key, bucket):
    form = drawn(tool, f"s3_bucket_{key}", bucket=bucket)
    return form, {f["key"]: f["default"] for f in form["fields"] if f.get("default") not in (None, "")}


# ------------------------------------------------------------------ New bucket: how it is drawn

def test_new_bucket_draws_the_name_then_basics_storage_tags_and_the_rest_in_rows(tool):
    form = drawn(tool)
    groups = [f.get("group") for f in form["fields"]]
    assert groups == ([None] + ["Basics"] * 5 + ["Storage", "Tags"] + ["Data protection"] * 3 + [None] * 4
                      + ["Folders"] * 2 + [None, None])
    assert keys(form) == ["name", "project", "owner", "environment", "region", "sensitivity", "storage", "tags",
                          "versioning", "object_lock", "lock_days",
                          "kind", "zone", "retention", "description", "layout", "folders", "code", "personal"]
    # The main window: `more: false`, so the console never folds these by its own rule.
    assert [f["key"] for f in form["fields"] if f.get("more") is False] == [
        "project", "owner", "environment", "region", "sensitivity", "storage", "tags"]
    # Under Advanced settings, the bucket kind first.
    assert [f["key"] for f in form["fields"] if f.get("more") is True] == [
        "kind", "zone", "retention", "description", "layout", "folders"]
    # The name (the big preview) and the two hidden fields.
    assert all("more" not in f for f in (form["fields"][0], *form["fields"][-2:]))
    # Data protection is its own locked box in the main window: no `more` on any of its fields (the console's rule).
    assert all("more" not in f for f in form["fields"] if f.get("group") == "Data protection")
    assert [c["label"] for c in form["chips"]] == ["Public access blocked", "ACLs off", "Encrypted",
                                                   "Versioned (standard buckets)", "Encrypted connections only"]
    assert form["submit"] == {"label": "Continue", "plan": {"type": "s3_bucket", "action": "create"}}
    code = next(f for f in form["fields"] if f["key"] == "code")
    assert CODE_RE.fullmatch(code["default"])


# ------------------------------------------------------------------ New bucket: the Data protection lock

def test_data_protection_carries_the_locked_hint_once_in_the_mockups_words(tool):
    form = drawn(tool)
    group = [f for f in form["fields"] if f.get("group") == "Data protection"]
    assert [f["key"] for f in group] == ["versioning", "object_lock", "lock_days"]
    assert ["locked" in f for f in group] == [True, False, False]          # the group's first field carries it
    assert group[0]["locked"] == {
        "line": "Set to the safe defaults. Most buckets never need to change these.",
        "button": "Change protection",
        "confirm": "I know what data this bucket will hold and want to set its protection myself.",
        "warning": "Object lock can never be turned off again once the bucket is made.",
        "summary": "Object lock off · earlier versions kept",
        "key": "protection_locked"}
    assert "protection_locked" not in keys(form)                           # the console's rule: not a field's own key
    assert {f["key"]: f.get("default") for f in group} == {"versioning": "on", "object_lock": "off", "lock_days": None}
    # No other form of this tool locks a group (Turn on object lock is asked for by name).
    lock_form = drawn(tool, "s3_bucket_lock", bucket=next(iter(sorted(tool.aws.world.buckets))))
    assert not any("locked" in f for f in lock_form["fields"])


def lock_of(answer):
    """What a plan says about object lock: its request's two entries and whether any call sets one."""
    off = {"label": "Object lock", "value": "Off"}           # the page's list of what was chosen says so
    said = json.dumps({**answer, "chosen": [c for c in answer["chosen"] if c != off]})
    return (answer["plan"]["request"].get("object_lock"), answer["plan"]["request"].get("lock_days"),
            "ObjectLock" in said or "object lock" in said.lower())


@pytest.mark.parametrize("sent", [
    {"object_lock": "compliance", "lock_days": "30"}, {"object_lock": "governance", "lock_days": 7},
    {"object_lock": "governance"}, {"lock_days": "30"}, {"object_lock": "nonsense", "lock_days": "many"},
    {"versioning": "off", "object_lock": "compliance"}])
def test_a_locked_form_plans_the_safe_defaults_whatever_the_page_sent(tool, sent):
    safe = plan(tool, new_fields(tool, code="k2m4"))
    locked = plan(tool, new_fields(tool, code="k2m4", protection_locked=True, **sent))
    assert lock_of(locked) == lock_of(safe) == (None, None, False)
    assert locked["plan"]["calls"] == safe["plan"]["calls"] and locked["plan"]["request"] == safe["plan"]["request"]


def test_an_unlocked_form_and_one_without_the_entry_use_the_fields_as_sent(tool):
    sent = {"object_lock": "governance", "lock_days": "30", "retention": "90"}
    unlocked = plan(tool, new_fields(tool, code="k2m4", protection_locked=False, **sent))
    older = plan(tool, new_fields(tool, code="k2m4", **sent))               # an older console, the command line
    assert lock_of(unlocked) == lock_of(older) == ("governance", 30, True)
    assert unlocked["plan"]["calls"] == older["plan"]["calls"]
    # Unlocked, a wrong answer in the group is still refused on its own field, so the console shows it there.
    assert set(refused(tool, new_fields(tool, protection_locked=False, lock_days="5"))) == {"lock_days"}
    assert set(refused(tool, new_fields(tool, protection_locked=False, object_lock="nonsense"))) == {"object_lock"}


@pytest.mark.parametrize("entry", ["true", "false", "yes", "", 1, 0, None, [], {}])
def test_only_a_plain_false_opens_the_lock(tool, entry):
    # A word, a number or nothing in the entry keeps the safe defaults: the lock never opens by accident.
    answer = plan(tool, new_fields(tool, code="k2m4", protection_locked=entry, object_lock="compliance", lock_days="30"))
    assert lock_of(answer) == (None, None, False)


def test_the_lock_entry_means_nothing_on_an_existing_buckets_lock_form(tool, bucket):
    # Turn on object lock on a bucket's page has no locked group: a stray entry never turns a lock on by itself.
    assert set(refused(tool, {"protection_locked": True, "object_lock": "governance"}, "lock", bucket)) == {"object_lock"}


def test_without_layouts_the_folded_group_holds_only_folders(sample):
    form = drawn(make_tool(sample, layouts={}))
    more = [f["key"] for f in form["fields"] if f.get("more")]
    assert "folders" in more and "layout" not in more and "layout" not in keys(form)


def test_delete_files_after_stays_in_view_when_the_settings_give_it_no_answer(sample):
    # Required and empty: never folded out of sight (no "never", no presets, no default).
    form = drawn(make_tool(sample, never_delete=False, retention_presets={}, default_retention=""))
    retention = next(f for f in form["fields"] if f["key"] == "retention")
    assert retention["required"] and retention.get("default") in (None, "") and retention["more"] is False


def test_purpose_is_asked_only_when_the_naming_rule_uses_it(sample):
    assert "purpose" not in keys(drawn(make_tool(sample)))
    form = drawn(make_tool(sample, name_pattern="{scope}-{purpose}-{environment}-{code}"))
    purpose = next(f for f in form["fields"] if f["key"] == "purpose")
    assert purpose["required"] and purpose["group"] == "Basics"
    assert keys(form).index("purpose") == keys(form).index("owner") + 1


def test_the_line_under_bucket_kind_follows_the_answer(tool):
    kind = next(f for f in drawn(tool)["fields"] if f["key"] == "kind")
    assert kind["label"] == "Bucket kind" and kind["default"] == "general"
    assert kind["choices"] == [{"value": "general", "label": "Standard bucket"},
                               {"value": "express", "label": "High-speed bucket"}]     # the values are as before
    general_words = ("Right for almost everything. Files are kept in several data centers, with versioning and "
                     "tiering.")
    assert kind["help"] == general_words                             # older consoles: the usual kind's line
    vary = kind["vary"]
    assert vary["field"] == "kind" and list(vary["values"]) == ["general", "express"]
    assert vary["values"]["general"]["help"] == general_words
    assert vary["values"]["express"]["help"] == (
        "For apps that read and write thousands of small files a second (S3 Express One Zone). Kept in one data "
        "center only, costs more, and has no versioning or tiering.")
    for answer, words in vary["values"].items():                     # each entry keeps its own answer
        assert words["label"] == kind["label"] and words["default"] == answer and words["required"] is True


def test_data_center_is_asked_for_only_with_a_high_speed_bucket(tool):
    zone = next(f for f in drawn(tool)["fields"] if f["key"] == "zone")
    assert zone["label"] == "Data center" and zone["help"] == "Only for a high-speed bucket, for example use1-az4"
    assert not zone.get("required") and zone["more"] is True
    vary = zone["vary"]
    assert vary["field"] == "kind" and list(vary["values"]) == ["express"]
    assert vary["values"]["express"]["required"] is True and vary["values"]["express"]["label"] == "Data center"
    assert "use1-az4" in vary["values"]["express"]["help"]


def test_storage_tiering_is_in_the_main_window_in_the_new_words(tool):
    storage = next(f for f in drawn(tool)["fields"] if f["key"] == "storage")
    assert storage["label"] == "Storage tiering" and storage["group"] == "Storage" and storage["more"] is False
    assert storage["width"] == "full"
    assert storage["help"] == "You can change this later."
    labels = {c["value"]: c["label"] for c in storage["choices"]}
    assert labels["smart"] == "Intelligent-Tiering (recommended)" and labels["standard"] == "Standard only"
    assert storage["default"] == "smart" and storage["allow_other"] and "custom" not in labels
    # A high-speed bucket has one tier: while that kind is chosen the field moves to Standard only.
    vary = storage["vary"]
    assert vary["field"] == "kind" and vary["values"]["general"]["default"] == storage["default"]
    assert vary["values"]["express"]["default"] == "standard"
    assert vary["values"]["express"]["help"] == ("A high-speed bucket keeps every file in one fast tier.")
    tags = next(f for f in drawn(tool)["fields"] if f["key"] == "tags")
    assert tags["group"] == "Tags" and tags["more"] is False


def test_the_form_as_drawn_plans_both_kinds_as_before(tool):
    # What a plan sends is unchanged: the form's own answers make a general bucket, and a high-speed one with
    # the answers the form moves to (Standard only) and a data center.
    general = plan(tool, new_fields(tool))
    assert general["bucket"] and "--x-s3" not in general["bucket"]
    express = plan(tool, new_fields(tool, kind="express", zone="use1-az4", storage="standard"))
    assert express["bucket"].endswith("--use1-az4--x-s3")
    # Left on Intelligent-Tiering, a high-speed bucket is refused on the Storage tiering field, as before.
    assert "storage" in refused(tool, new_fields(tool, kind="express", zone="use1-az4"))


ALIAS = {"us-east-1": "arn:aws:kms:us-east-1:111122223333:alias/tidewater-buckets"}


def test_a_high_speed_bucket_is_not_offered_your_own_key_when_the_settings_hold_an_alias(sample):
    aliased = make_tool(sample, kms_keys=ALIAS)
    field = next(f for f in drawn(aliased)["fields"] if f["key"] == "sensitivity")
    vary = field["vary"]["values"]["express"]
    assert field["vary"]["field"] == "kind" and vary["default"] == "internal"
    assert "cannot make a high-speed bucket with your own encryption key" in vary["help"]
    # The console leaves the hidden answer out of the list; Standard is never hidden, nor anything for a standard bucket.
    assert vary["hide"] == ["confidential"] and {c["value"] for c in field["choices"]} == {"internal", "confidential"}
    assert "hide" not in field["vary"]["values"]["general"]
    assert field["vary"]["values"]["general"]["help"] == field["help"]
    fields = new_fields(aliased, kind="express", zone="use1-az4", storage="standard")
    assert plan(aliased, fields)["bucket"].endswith("--x-s3")
    assert refused(aliased, {**fields, "sensitivity": "confidential"})["sensitivity"] == (
        "This version cannot make a high-speed bucket with your own encryption key. Pick Standard encryption, or a standard bucket.")
    # A key set by its ARN, by hand: as before.
    by_arn = make_tool(sample, kms_keys={"us-east-1": "arn:aws:kms:us-east-1:111122223333:key/1234abcd-12ab-34cd-56ef-1234567890ab"})
    assert "vary" not in next(f for f in drawn(by_arn)["fields"] if f["key"] == "sensitivity")


def test_the_line_under_environment_says_what_the_answer_does(tool, sample):
    env = next(f for f in drawn(tool)["fields"] if f["key"] == "environment")
    assert env["help"] == "Goes in the bucket's suggested name."
    # A naming pattern without {environment}: the line does not promise the name.
    other = make_tool(sample, name_pattern="{scope}-{region_short}-{code}")
    env = next(f for f in drawn(other)["fields"] if f["key"] == "environment")
    assert env["help"] == "A label, kept in a tag."


def test_the_line_under_environment_is_true_also_with_network_default(sample):
    # Two plans that differ only in Environment differ only in the name and the Environment tag, also when
    # network_default gives this sensitivity a rule; and a typed name is kept as typed.
    tool = make_tool(sample, network_default={"internal": "vpce:vpce-0a1b2c3d4e5f60718"})

    fields = new_fields(tool)   # once, so both plans carry the same code

    def calls(env, **more):
        answer = plan(tool, {**fields, "environment": env, "sensitivity": "internal", **more})
        # What a person reads and every AWS call with its parameters (not the plan's own id and hash).
        return answer, json.dumps({k: answer[k] for k in ("steps", "details", "notes", "summary")}, sort_keys=True)
    dev, dev_text = calls("dev")
    prod, prod_text = calls("prod")
    assert "-dev-" in dev["bucket"] and "-prod-" in prod["bucket"] and "vpce-0a1b2c3d4e5f60718" in dev_text
    same = prod_text.replace(prod["bucket"], dev["bucket"])
    assert "prod" in same
    # The answer itself, and the Environment tag (as a tag, in the tag list, and in the calls' text).
    same = re.sub(r'([Ee]nvironment[\\", ]+(?:Value[\\": ]+)?)prod\b', r"\1dev", same)
    assert same == dev_text
    typed, _ = calls("prod", name="my-own-typed-name")
    assert typed["bucket"] == "my-own-typed-name"


def test_the_new_bucket_plan_names_its_own_last_button(tool, bucket):
    # Every other form's plan names its own too: tests/test_button_names.py.
    assert plan(tool, new_fields(tool))["confirm_label"] == "Create bucket"
    assert plan(tool, {"limit_gb": "5"}, action="limit", bucket=bucket)["confirm_label"] == "Save changes"


def test_every_bucket_form_says_continue(tool, bucket):
    labels = {key: drawn(tool, f"s3_bucket_{key}", bucket=bucket)["submit"]["label"] for key in BUCKET_FORMS}
    cost = {k for k, v in labels.items() if v == "Show the plan and its cost"}      # these two keep their words
    assert cost == {"replicate", "backup"} and all(v == "Continue" for k, v in labels.items() if k not in cost)


# ------------------------------------------------------------------ New bucket: the Project pull-down

def project_field(tool, person=PERSON):
    return next(f for f in tool.form("s3_bucket", {}, person)["fields"] if f["key"] == "project")


def request_of(tool, **change):
    return plan(tool, new_fields(tool, **change))["plan"]["request"]


def test_project_is_one_pull_down_with_personal_first_then_the_projects_in_use(tool, sample):
    form = drawn(tool)
    assert "scope" not in keys(form)
    project = project_field(tool)
    me = project["default"]
    assert project["kind"] == "choice" and project["required"] is True and "vary" not in project
    assert project["choices"][0] == {"value": me, "label": f"Personal: just for you ({me})", "short": me}
    in_use = sorted({b["tags"]["Project"] for b in sample.state.last_check()["result"]["buckets"]
                     if b["tags"].get("Project")})
    assert len(in_use) > 1 and [c["value"] for c in project["choices"][1:]] == in_use
    assert all(c == {"value": c["value"], "label": c["value"]} for c in project["choices"][1:])
    # "Add a new project…" in the console: allow_other with the hint `other`, and the pattern a new name must fit.
    assert project["allow_other"] is True and project["pattern"] == "^[a-z][a-z0-9-]*$"
    assert project["other"] == {
        "label": "New project's short name", "placeholder": "like crm",
        "help": "Lower-case letters, digits and dashes. It starts the bucket's name.",
        "wrong": "Use lower-case letters, digits and dashes, starting with a letter. For example: crm"}
    assert project["help"] == "Starts the bucket's suggested name."
    hidden = next(f for f in form["fields"] if f["key"] == "personal")
    assert hidden["kind"] == "hidden" and hidden["default"] == me
    assert me == next(f for f in form["fields"] if f["key"] == "owner")["default"]      # the Owner list's "you"


def test_only_project_sends_the_add_a_new_hint(tool, bucket):
    forms = [drawn(tool), *(drawn(tool, f"s3_bucket_{key}", bucket=bucket) for key in BUCKET_FORMS)]
    hinted = {(form["title"], f["key"]) for form in forms for f in form["fields"] if "other" in f}
    assert hinted == {("New bucket", "project"), ("New bucket", "retention"), ("New bucket", "storage")}
    others = {f["key"] for form in forms for f in form["fields"] if f.get("allow_other") and "other" not in f}
    assert "owner" in others          # this one keeps the console's "Other…"


def test_personal_plans_a_personal_bucket_named_by_the_short_name(tool):
    me = project_field(tool)["default"]
    answer = plan(tool, new_fields(tool))
    assert answer["plan"]["request"]["scope"] == "personal" and answer["plan"]["request"]["short_name"] == me
    assert "project" not in answer["plan"]["request"] and answer["bucket"].startswith(me + "-")


@pytest.mark.parametrize("picked", ["crm", "brand-new"])      # one from the list, one typed under "Add a new project…"
def test_a_project_plans_a_project_bucket_named_and_tagged_by_it(tool, picked):
    answer = plan(tool, new_fields(tool, project=picked))
    request = answer["plan"]["request"]
    assert request["scope"] == "project" and request["project"] == picked and "short_name" not in request
    assert answer["bucket"].startswith(picked + "-")
    tags = next(c for c in answer["plan"]["calls"] if c["operation"] == "PutBucketTagging")["parameters"]["Tagging"]["TagSet"]
    assert {"Key": "Project", "Value": picked} in tags and {"Key": "Scope", "Value": "project"} in tags


def test_the_pull_down_sends_what_the_two_older_fields_sent(tool):
    """What a plan holds is the same from the new pull-down and from an older console's Project or Personal."""
    def request(fields):
        return plan(tool, fields)["plan"]["request"]
    new = new_fields(tool)
    me = new["personal"]
    old = {k: v for k, v in new.items() if k not in ("personal", "project")}
    assert request({**new, "project": "crm"}) == request({**old, "scope": "project", "project": "crm"})
    assert request(new) == request({**old, "scope": "personal", "project": me})


def test_the_older_scope_and_project_fields_are_still_taken(tool):
    old = {k: v for k, v in new_fields(tool).items() if k not in ("personal", "project")}
    answer = plan(tool, {**old, "scope": "project", "project": "crm"})
    assert answer["plan"]["request"]["project"] == "crm" and answer["bucket"].startswith("crm-")
    answer = plan(tool, {**old, "scope": "personal", "project": "jo"})
    assert answer["plan"]["request"]["short_name"] == "jo" and answer["bucket"].startswith("jo-")
    # A scope sent with the new form's fields wins: nothing is read into the pull-down's answer.
    answer = plan(tool, {**new_fields(tool, project="crm"), "scope": "personal"})
    assert answer["plan"]["request"]["scope"] == "personal" and answer["plan"]["request"]["short_name"] == "crm"
    # Plan input with neither scope nor the form's hidden field is a personal bucket, as before.
    answer = plan(tool, {**old, "project": "crm"})
    assert answer["plan"]["request"]["scope"] == "personal" and answer["plan"]["request"]["short_name"] == "crm"
    assert refused(tool, {**old, "scope": "team"}) == {"scope": "pick Project or Personal"}
    assert set(refused(tool, {**old, "scope": "project", "project": ""})) == {"project"}


def test_without_a_short_name_personal_is_named_by_the_owner(tool):
    local = Person("local", "", ("admin",))
    project = project_field(tool, local)
    assert project["choices"][0] == {"value": "personal", "label": "Personal: just for you"}
    assert project["default"] == "personal"
    form = tool.form("s3_bucket", {}, local)
    fields = {f["key"]: f["default"] for f in form["fields"] if f.get("default") not in (None, "")}
    code = fields["code"]
    # The console fills the name from the pull-down's value; the plan still names the bucket by its owner.
    answer = plan(tool, {**fields, "owner": "sales", "sensitivity": "internal", "name": f"personal-dev-use1-{code}"})
    request = answer["plan"]["request"]
    assert request["scope"] == "personal" and "short_name" not in request and "project" not in request
    assert answer["bucket"] == f"sales-dev-use1-{code}"


@pytest.mark.parametrize("key", ["s3_bucket", "s3_bucket_table_bucket"])
def test_a_sign_in_named_by_its_email_address_puts_no_address_in_a_name(tool, key):
    """AWS may send no display name: the person's name is then their user name, often the email address. Names can be seen by others."""
    form = tool.form(key, {}, Person("u-1", "ana.ruiz@example.com", ("admin",)))
    starts = {f["key"]: f.get("default") for f in form["fields"]}
    # The Owner row may have a value of its own, as the made-up list has another person with this tag.
    assert starts["project"] == OWNERS.picked_tag(starts["owner"]) == "ana-ruiz"
    assert "example" not in str([f.get("suggest") for f in form["fields"]])


@pytest.mark.parametrize("key", ["s3_bucket", "s3_bucket_table_bucket"])
def test_a_personal_name_and_the_owner_start_with_the_username(tool, key):
    form = tool.form(key, {}, SignedPerson("u-1", "Ana Ruiz", ("admin",), "admin", "aruiz"))
    starts = {f["key"]: f.get("default") for f in form["fields"]}
    assert (starts["project"], starts["personal"], starts["owner"]) == ("aruiz", "aruiz", "aruiz")


def test_the_username_comes_from_the_console_s_signed_note(tool):
    svc = S3Service(tool, SECRET, tool_id="s3")
    now = int(time.time())
    note = {"sub": "u-1", "name": "Ana Ruiz", "roles": ["admin"], "team": True, "aud": "s3", "iat": now, "exp": now + 120}
    for sent, starts in (({"short_name": "aruiz"}, "aruiz"), ({}, "ana-ruiz")):     # an older console, or no username: the name
        status, form = svc.handle("GET", "/v1/forms/s3_bucket", signed({**note, **sent}))
        assert status == 200 and next(f["default"] for f in form["fields"] if f["key"] == "project") == starts


def test_the_suggested_name_follows_the_pull_down_and_a_typed_one_is_kept(tool):
    fields = new_fields(tool, project="crm")
    suggested = f"crm-dev-use1-{fields['code']}"
    assert plan(tool, {**fields, "name": suggested})["bucket"] == suggested
    assert plan(tool, {**fields, "name": "my-own-name-1"})["bucket"] == "my-own-name-1"


def test_a_bad_new_project_is_refused_on_the_project_field(tool):
    assert set(refused(tool, new_fields(tool, project="Bad Name"))) == {"project"}


def test_known_projects_reads_only_names_the_form_would_take():
    check = {"result": {"buckets": [
        {"tags": {"Project": "crm"}}, {"tags": {"Project": "apps"}}, {"tags": {"Project": "crm"}},
        {"tags": {"Project": "Not A Slug"}}, {"tags": {"Project": 7}}, {"tags": {}}, {"tags": None}, {}, "odd"]}}
    assert WEB.known_projects(check) == ["apps", "crm"]
    assert WEB.known_projects(None) == [] and WEB.known_projects({"result": {"buckets": "x"}}) == []


def test_region_takes_other_only_when_the_settings_allow_any_region(sample):
    region = next(f for f in drawn(make_tool(sample))["fields"] if f["key"] == "region")
    assert not region.get("allow_other")
    region = next(f for f in drawn(make_tool(sample, regions=("us-east-1", "*")))["fields"] if f["key"] == "region")
    assert region.get("allow_other") and "*" not in json.dumps(region.get("choices"))


def encryption_field(tool, key="s3_bucket", **query):
    return next(f for f in drawn(tool, key, **query)["fields"] if f["key"] == "sensitivity")


def tagged(sample, sensitivity):
    """A made-up bucket this tool manages whose DataSensitivity tag says this."""
    for name, b in sorted(sample.aws.world.buckets.items()):
        tags = {t["Key"]: t["Value"] for t in (b["config"].get("tagging") or {}).get("TagSet", [])}
        if (tags.get("DataSensitivity") == sensitivity and tags.get("ManagedBy") == sample.settings.managed_by
                and "TwEmptying" not in tags):
            return name
    raise AssertionError(f"no made-up bucket tagged {sensitivity}")


def tag_of(sample, name):
    return next(t["Value"] for t in sample.aws.world.buckets[name]["config"]["tagging"]["TagSet"]
                if t["Key"] == "DataSensitivity")


def retag(sample, name, sensitivity):
    for t in sample.aws.world.buckets[name]["config"]["tagging"]["TagSet"]:
        if t["Key"] == "DataSensitivity":
            t["Value"] = sensitivity


STANDARD = {"value": "internal", "label": "Standard encryption"}
OWN_KEY = {"value": "confidential", "label": "Your own encryption key"}


def test_the_new_forms_ask_encryption_with_two_answers(tool):
    for key in ("s3_bucket", "s3_bucket_table_bucket"):
        field = encryption_field(tool, key)
        assert field["label"] == "Encryption" and field["required"] is True
        assert field["choices"] == [STANDARD, OWN_KEY] and field["default"] == "internal"
        assert field["help"] == (
            "The bucket is never open to the internet, whichever you pick. Your own key costs about $1 a month in each region."
            if key == "s3_bucket" else "Standard is right for most. No one on the internet can open it, whichever you pick.")
        assert "ensitivity" not in json.dumps({k: v for k, v in field.items() if k != "key"})


def test_encryption_help_names_the_regions_without_a_key(sample):
    tool = make_tool(sample, kms_keys={"us-east-1": "alias/made-up"})
    assert encryption_field(tool)["help"] == ("The bucket is never open to the internet, whichever you pick. "
                                              "Your own encryption key is not set up yet in eu-west-1. "
                                              "Your own key costs about $1 a month in each region.")
    one = encryption_field(make_tool(sample, kms_sensitivities=(), kms_everywhere=False, kms_keys={}))
    assert one["choices"] == [STANDARD] and one["help"] == "The bucket is never open to the internet."


def test_the_page_says_pick_standard_when_the_regions_own_key_is_not_set_up(sample):
    """The recipe's words say "pick a lower sensitivity" (the command line keeps them); the form has no such field."""
    tool = make_tool(sample, kms_keys={"us-east-1": "alias/made-up"})
    problems = refused(tool, new_fields(tool, sensitivity="confidential", region="eu-west-1"))
    assert problems["sensitivity"].startswith("Your own encryption key isn't set up in eu-west-1 yet, and this version "
                                              "cannot set it up from the console. Pick Standard encryption for now.")
    assert "ensitivity" not in problems["sensitivity"]


def test_with_kms_everywhere_only_your_own_key_is_offered(sample):
    tool = make_tool(sample, kms_everywhere=True)
    for key in ("s3_bucket", "s3_bucket_table_bucket"):
        field = encryption_field(tool, key)
        assert field["choices"] == [OWN_KEY] and field["default"] == "confidential"
    assert encryption_field(tool, "s3_bucket_change", bucket=tagged(sample, "internal"))["choices"] == [OWN_KEY]


@pytest.mark.parametrize("settings, standard, own, default", [
    (dict(default_sensitivity="internal"), "internal", "confidential", "internal"),
    (dict(default_sensitivity="public"), "public", "confidential", "public"),       # the settings' own word is kept
    (dict(default_sensitivity="restricted"), "internal", "restricted", "restricted"),
    (dict(kms_sensitivities=("restricted",)), "internal", "restricted", "internal"),
    (dict(sensitivities=("public", "secret"), kms_sensitivities=("secret",)), "public", "secret", "public"),
])
def test_what_each_answer_saves_follows_the_settings(sample, settings, standard, own, default):
    field = encryption_field(make_tool(sample, **settings))
    assert [c["value"] for c in field["choices"]] == [standard, own] and field["default"] == default


def test_each_answer_saves_its_tag_and_its_key_and_blocks_public_access(sample):
    # The help line's claim, also with network_default filled in for both answers.
    for settings in ({}, {"network_default": {"internal": "vpce:vpce-0a1b2c3d4e5f60718", "confidential": "vpc:vpc-0a1b2c3d4e5f60718"}}):
        tool = make_tool(sample, **settings)
        for choice, algorithm in (("internal", "AES256"), ("confidential", "aws:kms")):
            answer = plan(tool, new_fields(tool, sensitivity=choice))
            calls = {c["operation"]: c["parameters"] for c in answer["plan"]["calls"]}
            assert {t["Key"]: t["Value"] for t in calls["PutBucketTagging"]["Tagging"]["TagSet"]}["DataSensitivity"] == choice
            rule = calls["PutBucketEncryption"]["ServerSideEncryptionConfiguration"]["Rules"][0]
            assert rule["ApplyServerSideEncryptionByDefault"]["SSEAlgorithm"] == algorithm
            assert calls["PutPublicAccessBlock"]["PublicAccessBlockConfiguration"] == dict.fromkeys(
                ("BlockPublicAcls", "IgnorePublicAcls", "BlockPublicPolicy", "RestrictPublicBuckets"), True)
            assert any(n.startswith("Network:") for n in answer["notes"]) == bool(settings)
            assert '"Effect":"Allow"' not in calls["PutBucketPolicy"]["Policy"].replace(" ", "")


def test_the_older_sensitivities_still_plan_a_bucket(tool):
    # Nothing underneath changed: a console or a script that still sends public or restricted is answered as before.
    for old in ("public", "restricted"):
        assert plan(tool, new_fields(tool, sensitivity=old))["plan"]["request"]["sensitivity"] == old


def test_the_change_form_asks_encryption_and_only_moves_to_your_own_key(tool, sample):
    name = tagged(sample, "internal")
    field = encryption_field(tool, "s3_bucket_change", bucket=name)
    assert field["label"] == "Encryption" and field["choices"] == [STANDARD, OWN_KEY]
    assert field["help"] == "You can move to your own key, not back."
    assert not field.get("required") and field.get("default") in (None, "")
    assert plan(tool, {"sensitivity": "internal"}, "change", name)["status"] == "nothing to do"
    answer = plan(tool, {"sensitivity": "confidential"}, "change", name)
    assert answer["status"] == "planned"
    assert any(n.startswith("Encryption moves to your own key") for n in answer["notes"])
    back = refused(tool, {"sensitivity": "internal"}, "change", tagged(sample, "confidential"))
    assert back == {"sensitivity": "The bucket uses your own encryption key; a change cannot move it back to "
                                   "standard encryption. Leave Encryption as it is to change the rest."}


ONE_ANSWER = [(dict(kms_sensitivities=(), kms_everywhere=False), STANDARD), (dict(kms_everywhere=True), OWN_KEY)]


@pytest.mark.parametrize("settings, answer", ONE_ANSWER)
def test_the_change_form_fills_in_the_only_answer_under_encryption(sample, settings, answer):
    name = tagged(sample, "internal")
    tool = make_tool(sample, **settings)
    field = encryption_field(tool, "s3_bucket_change", bucket=name)
    assert field["choices"] == [answer] and field["default"] == answer["value"] and not field.get("required")
    assert field["help"] == "New files get the only encryption your settings allow."
    moved = plan(tool, {"sensitivity": field["default"]}, "change", name)
    assert moved["status"] == ("planned" if answer == OWN_KEY else "nothing to do")


def test_a_bucket_tagged_public_or_restricted_keeps_its_tag_on_the_change_form(tool, sample):
    public, restricted = tagged(sample, "public"), tagged(sample, "confidential")
    retag(sample, restricted, "restricted")
    for name, same, word in ((public, "internal", "public"), (restricted, "confidential", "restricted")):
        form = drawn(tool, "s3_bucket_change", bucket=name)
        assert encryption_field(tool, "s3_bucket_change", bucket=name)["choices"] == [STANDARD, OWN_KEY]
        untouched = {f["key"]: f["default"] for f in form["fields"] if f.get("default") not in (None, "")}
        for fields in (untouched, {**untouched, "sensitivity": same}, {"sensitivity": same}):
            answer = plan(tool, fields, "change", name)
            assert answer["status"] == "nothing to do", (name, fields, answer.get("summary"))
        assert tag_of(sample, name) == word
    # Public may move to your own key; restricted may not move back.
    answer = plan(tool, {"sensitivity": "confidential"}, "change", public)
    tags = next(c["parameters"]["Tagging"]["TagSet"] for c in answer["plan"]["calls"] if c["operation"] == "PutBucketTagging")
    assert {t["Key"]: t["Value"] for t in tags}["DataSensitivity"] == "confidential"
    assert set(refused(tool, {"sensitivity": "internal"}, "change", restricted)) == {"sensitivity"}


def test_the_bucket_pages_say_encryption_in_the_same_words(tool, sample):
    def facts(key):
        page = tool.page(key, {}, PERSON)
        found = {}
        def walk(x):
            if isinstance(x, dict):
                if "label" in x and "value" in x:
                    found.setdefault(x["label"], x)
                for v in x.values():
                    walk(v)
            elif isinstance(x, list):
                for v in x:
                    walk(v)
        walk(page)
        return found
    plain, own = facts(f"buckets/{tagged(sample, 'internal')}"), facts(f"buckets/{tagged(sample, 'confidential')}")
    assert plain["Encryption"]["value"] == "Standard encryption"
    assert own["Encryption"]["value"] == "Your own encryption key" and own["Encryption"]["details"].startswith("arn:aws:kms:")
    assert plain["Sensitivity"]["value"] == "internal"          # the tag's own line is as it was
    (region, name), = [k for k in sample.aws.world.table_buckets][:1]
    table = tool.page(f"tables/{name}", {"region": region}, PERSON)
    assert next(f for f in table["facts"] if f["label"] == "Encryption")["value"] == "Standard encryption"


def test_the_command_line_change_still_goes_by_the_list(sample):
    # by_key is the pages' only: without it a sensitivity is taken as named (public to internal is a change).
    from tidewater_s3.change import plan_change
    name = tagged(sample, "public")
    answer = plan_change(sample.aws.s3, sample.aws.world.account, sample.settings, name, sensitivity="internal")
    assert any(n.startswith("Sensitivity goes up from public to internal") for n in answer.notes)


def test_the_untouched_form_plans_a_bucket(tool):
    answer = plan(tool, new_fields(tool))
    assert answer["status"] == "planned" and answer["action"] == "create"
    assert re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", answer["bucket"])


# ------------------------------------------------------------------ New bucket: every field, wrong kinds

TEXT_FIELDS = ["owner", "scope", "project", "personal", "environment", "kind", "zone", "region", "description", "sensitivity", "object_lock",
               "storage", "layout", "name", "code"]


@pytest.mark.parametrize("key", TEXT_FIELDS)
@pytest.mark.parametrize("value", WRONG_KINDS)
def test_a_text_field_sent_as_another_kind_is_refused_on_that_field(tool, key, value):
    assert refused(tool, new_fields(tool, **{key: value})) == {key: "enter text"}


@pytest.mark.parametrize("key", ["folders", "transitions"])
@pytest.mark.parametrize("value", [3, True, {"a": 1}])
def test_a_list_field_sent_as_another_kind_is_refused_on_that_field(tool, key, value):
    problems = refused(tool, new_fields(tool, **{key: value}))
    assert set(problems) == {key} and "list" in problems[key]


@pytest.mark.parametrize("value", [3.5, True, ["a"], {"a": 1}, "forever", "-1", "²", "99999999999"])
def test_a_bad_retention_is_refused_on_the_retention_field(tool, value):
    problems = refused(tool, new_fields(tool, retention=value))
    assert problems == {"retention": "Enter after how many days files are deleted, from 1 to 3650."}


@pytest.mark.parametrize("value", [None, "", "   "])
def test_an_empty_retention_asks_for_one(tool, value):
    assert refused(tool, new_fields(tool, retention=value)) == {
        "retention": "Enter after how many days files are deleted, from 1 to 3650."}


@pytest.mark.parametrize("value", ODD_DIGITS)
def test_lock_days_in_other_digits_are_refused_not_a_502(tool, value):
    fields = new_fields(tool, object_lock="governance", lock_days=value)
    assert refused(tool, fields) == {"lock_days": "Enter the lock as a number of days, like 30."}


@pytest.mark.parametrize("value", [" ", "\t"])
def test_blank_lock_days_are_empty(tool, value):
    assert plan(tool, new_fields(tool, lock_days=value))["status"] == "planned"
    answer = plan(tool, new_fields(tool, object_lock="governance", lock_days=value, retention="30"))
    assert answer["plan"]["expected"]["tags"]["TwObjectLock"] == "governance=30"   # the bucket's own retention


def test_a_number_of_thousands_of_digits_is_refused_on_its_field(tool):
    """Python refuses to read more than 4,300 digits as a number, which came back as a failure of the tool."""
    many = "9" * 5000
    assert set(refused(tool, new_fields(tool, object_lock="governance", lock_days=many))) == {"lock_days"}


def test_lock_days_without_object_lock_are_refused(tool):
    assert refused(tool, new_fields(tool, lock_days="5")) == {"lock_days": "lock days go with object lock. Pick an object lock mode, or leave lock days empty."}
    assert refused(tool, new_fields(tool, lock_days=5)) == {"lock_days": "lock days go with object lock. Pick an object lock mode, or leave lock days empty."}


@pytest.mark.parametrize("value", ["GLACIER:²", "nonsense", "STANDARD_IA:10", "GLACIER:90+STANDARD_IA:200"])
def test_a_bad_storage_class_is_refused_on_the_storage_field(tool, value):
    problems = refused(tool, new_fields(tool, storage=value))
    assert set(problems) == {"storage"}


def test_every_new_bucket_refusal_is_on_a_field_the_form_draws(tool):
    drawn_keys = set(keys(drawn(tool)))
    tries = [dict(owner="Sam"), dict(project="Bad Name"), dict(environment="moon"),
             dict(region="ap-south-2"), dict(description="a\nb"), dict(sensitivity="secret"), dict(retention="0"),
             dict(versioning="off"), dict(object_lock="forever"), dict(lock_days="x"), dict(storage="x"),
             dict(tags="aws:x=1"), dict(layout="pond"), dict(folders="Bad Folder"), dict(name="Bad Name"),
             dict(retention="forever", storage="x", folders=3)]
    for change in tries:
        problems = refused(tool, new_fields(tool, **change))
        assert problems and set(problems) <= drawn_keys, (change, problems)


# ------------------------------------------------------------------ New bucket: the folded Folders options

def test_a_layout_makes_its_folders(tool):
    tags = plan(tool, new_fields(tool, layout="lake"))["plan"]["expected"]["tags"]
    assert set(tags["Folders"].split()) == {"landing=30", "raw", "curated"}


def test_a_typed_folder_the_layout_already_makes_replaces_the_layouts(tool):
    tags = plan(tool, new_fields(tool, layout="lake", folders="raw=10"))["plan"]["expected"]["tags"]
    assert set(tags["Folders"].split()) == {"landing=30", "curated", "raw=10"}
    tags = plan(tool, new_fields(tool, layout="lake", folders=["landing", "exports"]))["plan"]["expected"]["tags"]
    assert set(tags["Folders"].split()) == {"landing", "raw", "curated", "exports"}


def test_a_folder_typed_twice_is_still_refused(tool):
    assert refused(tool, new_fields(tool, folders="raw\nraw")) == {"folders": "folder 'raw' is listed twice"}
    assert refused(tool, new_fields(tool, layout="lake", folders="raw\nraw/")) == {
        "folders": "folder 'raw' is listed twice"}


@pytest.mark.parametrize("value", ["Bad Folder", "a/b/c/d", "a=²", "a=99999999", "-1", "Ünï"])
def test_a_bad_typed_folder_is_refused_on_folders(tool, value):
    problems = refused(tool, new_fields(tool, folders=value))
    assert set(problems) == {"folders"}


def test_a_folder_longer_than_retention_is_refused(tool):
    problems = refused(tool, new_fields(tool, folders="a=0", retention="30"))
    assert "use 1 to 30" in problems["folders"]


def test_an_unknown_layout_names_the_ones_there_are(tool):
    assert refused(tool, new_fields(tool, layout="pond")) == {"layout": "no layout called 'pond'; layouts: lake. Pick one of those layouts."}


# ------------------------------------------------------------------ New bucket: names

@pytest.mark.parametrize("name,words", [
    ("My Bucket", "lower-case letters"),
    (" Abc-def ", "lower-case letters"),
    ("198.51.100.7", "lower-case letters"),
    ("abc.def", "lower-case letters"),
    ("ab", "3 to 63"),
    ("x" * 64, "3 to 63"),
    ("xn--abc-def", "two hyphens"),
    ("abc--ol-s3", "two hyphens"),
    ("abc-def-s3alias", "keeps for itself"),
    ("sthree-abc", "keeps for itself"),
    ("abc\x00def", "lower-case letters"),
])
def test_a_bad_typed_name_is_refused_on_the_name_field(tool, name, words):
    problems = refused(tool, new_fields(tool, name=name))
    assert set(problems) == {"name"} and words in problems["name"]


def test_a_name_this_account_already_has_is_refused(tool, sample, bucket):
    assert refused(tool, new_fields(tool, name=bucket)) == {
        "name": "you already have a bucket with that name; pick another"}


def test_a_typed_name_is_kept_and_a_bad_code_gets_a_new_one(tool):
    assert plan(tool, new_fields(tool, name="my-own-bucket-1"))["bucket"] == "my-own-bucket-1"
    for code in ("ABCD", "x" * 300, "²²²²", "\x00"):
        name = plan(tool, new_fields(tool, code=code))["bucket"]
        assert CODE_RE.fullmatch(name.rsplit("-", 1)[1]), (code, name)


def test_the_body_must_hold_fields_as_an_object(tool):
    for fields in (["x"], "x"):
        with pytest.raises(PlanRefused) as e:
            tool.plan({"type": "s3_bucket", "action": "create", "fields": fields}, PERSON)
        assert e.value.problems == {"fields": "send an object of field values"}


# ------------------------------------------------------------------ bucket forms

@pytest.mark.parametrize("key", BUCKET_FORMS)
def test_every_bucket_form_needs_a_bucket(tool, key):
    with pytest.raises(PlanRefused) as e:
        drawn(tool, f"s3_bucket_{key}")
    assert "name the bucket" in e.value.problems["bucket"]


def test_an_unknown_form_is_not_found(tool):
    with pytest.raises(NotFound):
        drawn(tool, "s3_bucket_nothing")


@pytest.mark.parametrize("key", BUCKET_FORMS)
def test_every_bucket_form_plans_its_action_on_its_bucket(tool, bucket, key):
    form = drawn(tool, f"s3_bucket_{key}", bucket=bucket)
    assert form["submit"]["plan"]["bucket"] == bucket
    assert bucket in form["title"]


@pytest.mark.parametrize("key,field", [("tiering", "archive_days"), ("tiering", "deep_days"),
                                       ("storage", "old_version_days"), ("storage", "upload_days"),
                                       ("lock", "lock_days")])
@pytest.mark.parametrize("value", ODD_DIGITS)
def test_days_in_other_digits_are_refused_on_their_field_not_a_502(tool, bucket, key, field, value):
    form, fields = form_fields_of(tool, key, bucket)
    problems = refused(tool, {**fields, field: value}, form["submit"]["plan"]["action"], bucket)
    assert set(problems) == {field}


@pytest.mark.parametrize("key,field,value,words", [
    ("storage", "custom", "GLACIER:90+STANDARD_IA:200", "cannot follow"),
    ("storage", "folder", "Bad Folder", "folder="),
    ("cors", "origins", 3, "list"),
    ("cors", "origins", {"a": 1}, "list"),
    ("replicate", "destination", "nosuch-bucket-here", "no bucket of this name"),
    ("change", "retention", "forever", "whole number"),
    ("change", "retention", "0", "1 to"),
    ("change", "transitions", 3, "list"),
    ("change", "add_folders", "Bad", "not a folder"),
    ("change", "add_folders", True, "list"),
    ("change", "remove_folders", "zzz", "to remove"),
    ("change", "remove_folders", {"a": 1}, "list"),
    ("change", "own_tags", [{"key": "ManagedBy", "value": "x"}], "set by the tool"),
    ("access", "who", "arn:aws:iam::111122223333:group/x", "role or user ARN"),
    ("access", "level", "owner", "Read"),
])
def test_bucket_form_refusals_land_on_the_field_that_caused_them(tool, bucket, key, field, value, words):
    form, fields = form_fields_of(tool, key, bucket)
    if key == "storage":
        fields["storage"] = "custom" if field == "custom" else "smart"
    if key == "access":
        fields.setdefault("who", "arn:aws:iam::111122223333:role/made-up")
    if key == "change" and field == "own_tags":
        assert "own_tags" in keys(form)
    problems = refused(tool, {**fields, field: value}, form["submit"]["plan"]["action"], bucket)
    assert set(problems) == {field} and words in problems[field], problems
    assert field in keys(form)


def test_storage_steps_the_bucket_cannot_take_are_on_storage(tool, sample, bucket):
    form, fields = form_fields_of(tool, "storage", bucket)
    problems = refused(tool, {**fields, "storage": "nonsense"}, "storage", bucket)
    assert set(problems) == {"storage"}


def test_a_blank_change_retention_keeps_it(tool, bucket):
    assert plan(tool, {"retention": "   "}, "change", bucket)["status"] == "nothing to do"


def test_a_plain_refusal_is_one_sentence(tool, bucket):
    with pytest.raises(Exception) as e:
        tool.plan({"type": "s3_bucket", "action": "tiering", "bucket": bucket, "refusal": "plain",
                   "fields": {"choice": "on", "archive_days": "²"}}, PERSON)
    assert getattr(e.value, "status", None) == 422 and str(e.value).endswith(".")


# ------------------------------------------------------------------ over HTTP

def test_odd_digits_over_http_are_a_422_with_the_field(tool, sample):
    svc = S3Service(tool, open=True, tool_id=sample.settings.plugin_id, openapi_doc=openapi_doc())
    body = {"type": "s3_bucket", "action": "create",
            "fields": new_fields(tool, object_lock="compliance", lock_days="²")}
    status, doc = svc.handle("POST", "/v1/plan", {"content-type": "application/json"}, json.dumps(body).encode())
    assert status == 422 and doc["problems"] == {"lock_days": "Enter the lock as a number of days, like 30."}, doc
    body["fields"] = new_fields(tool, retention="forever")
    status, doc = svc.handle("POST", "/v1/plan", {"content-type": "application/json"}, json.dumps(body).encode())
    assert status == 422 and list(doc["problems"]) == ["retention"]



LOCK_DAYS_HELP = "Leave empty to lock files for as long as they are kept. If files are never deleted, enter a number of days."


def as_drawn(form, answers, key):
    """The field as the console draws it for these answers: its `vary` entry's words in place of its own."""
    field = next(f for f in form["fields"] if f["key"] == key)
    vary = field.get("vary") or {}
    words = (vary.get("values") or {}).get(str(answers.get(vary.get("field")) or ""), {})
    return {**field, **words}


def test_new_bucket_never_opens_in_a_state_it_refuses_without_saying_so_at_the_lock_days(tool):
    """108 states: kind x Data protection locked, unlocked or not sent x Object lock x lock days x Delete files after.
    Wherever the empty lock days box is what New bucket refuses, the box itself asks for the days before Continue, and
    the box is never `required`: with Object lock off, or with a number of days to keep files, empty is right."""
    form = drawn(tool)
    states, asked = 0, []
    for kind, locked, mode, days, retention in itertools.product(
            ("general", "express"), (True, False, None), ("off", "governance", "compliance"), ("", "30"),
            ("never", "30", "400")):
        states += 1
        answers = new_fields(tool, kind=kind, object_lock=mode, lock_days=days, retention=retention,
                             **({"zone": "use1-az4"} if kind == "express" else {}),
                             **({} if locked is None else {"protection_locked": locked}))
        try:
            plan(tool, answers)
            problems = {}
        except PlanRefused as e:
            problems = e.problems
        box = as_drawn(form, answers, "lock_days")
        assert box["help"] == LOCK_DAYS_HELP and not box.get("required")
        says = box.get("placeholder") == "With Object lock on, enter days"
        assert says == (retention == "never")
        if not days and "lock_days" in problems:
            assert says, (kind, locked, mode, retention, problems)
            asked.append((kind, locked, mode, retention))
    assert states == 108
    # Exactly these, as before the words changed: what the form accepts is the same.
    assert sorted(asked, key=str) == sorted(itertools.product(("general", "express"), (False, None),
                                                              ("governance", "compliance"), ("never",)), key=str)


def test_lock_days_help_is_the_same_on_both_forms_and_true_on_both(tool, sample):
    boxes = [next(f for f in drawn(tool, key, **q)["fields"] if f["key"] == "lock_days")
             for key, q in (("s3_bucket", {}), ("s3_bucket_lock", {"bucket": "any-bucket"}))]
    assert [b["help"] for b in boxes] == [LOCK_DAYS_HELP] * 2 and boxes[0]["label"] == boxes[1]["label"]
    assert "vary" not in boxes[1]                      # that form has no Delete files after to follow
    for retention in ("never", "30"):                  # an existing bucket of each kind, made here
        made = plan(tool, new_fields(tool, retention=retention, environment="dev", project=f"kept-{retention}"))["plan"]
        tool.apply({"plan": made}, PERSON)
        name, answers = made["bucket"], {"object_lock": "governance", "lock_days": ""}
        if retention == "never":
            assert "enter how many days" in refused(tool, answers, action="lock", bucket=name)["lock_days"]
            assert plan(tool, {**answers, "lock_days": "5"}, action="lock", bucket=name)["plan"]["request"]["lock_days"] == 5
        else:
            assert plan(tool, answers, action="lock", bucket=name)["plan"]["request"]["lock_days"] == 30


def test_help_about_old_versions_and_lock_days_says_what_the_code_does(tool, sample):
    """Old versions go the settings' days after they were replaced, whatever Delete files after says (the line said
    "after the retention"), but not before a longer lock on them ends; an empty lock box is refused when files are never
    deleted (the line said empty was fine), on New bucket and on Turn on object lock; 0 on the Storage form puts the
    settings' days back."""
    helps = {f["key"]: f.get("help") for f in drawn(tool)["fields"]}
    assert helps["versioning"] == (
        "Earlier versions are deleted 7 days after they are replaced, or when a longer lock ends.")
    other = {f["key"]: f.get("help") for f in drawn(make_tool(sample, old_version_days=30))["fields"]}
    assert other["versioning"] == (
        "Earlier versions are deleted 30 days after they are replaced, or when a longer lock ends.")
    for retention in ("never", "30"):          # the rule's days are the setting's, with and without a retention
        doc = plan(tool, new_fields(tool, retention=retention))
        rules = next(c for c in doc["plan"]["calls"] if c["operation"] == "PutBucketLifecycleConfiguration")
        old = next(r for r in rules["parameters"]["LifecycleConfiguration"]["Rules"] if r["ID"] == "expire-old-versions")
        assert old["NoncurrentVersionExpiration"] == {"NoncurrentDays": 7}
    assert helps["lock_days"] == LOCK_DAYS_HELP
    assert "lock_days" in refused(tool, new_fields(tool, retention="never", object_lock="governance", lock_days=""))
    kept = plan(tool, new_fields(tool, retention="30", object_lock="governance", lock_days=""))
    assert kept["plan"]["request"]["lock_days"] == 30
    assert any("it goes once its lock runs out" in n for n in kept["notes"])         # the longer lock wins, as the line says
    assert "retention" not in " ".join(str(h) for h in helps.values() if h and "ersion" in h)
    name = next(n for n in sample.aws.world.buckets if n.startswith("chen-li-"))
    storage = {f["key"]: f.get("help") for f in drawn(tool, "s3_bucket_storage", bucket=name)["fields"]}
    assert storage["old_version_days"] == (
        "Empty keeps it as it is; 0 goes back to the settings' default (7 days). Versioning stays on")
    on_lock = {f["key"]: f.get("help") for f in drawn(tool, "s3_bucket_lock", bucket=name)["fields"]}
    assert on_lock["lock_days"] == LOCK_DAYS_HELP      # lock-help's words, the same on both forms
    page = tool.page(f"buckets/{name}", {}, PERSON)
    versioning = next(f for f in page["facts"] if f["label"] == "Versioning")
    assert versioning["details"].endswith("lifecycle deletes an earlier version a set number of days after it was replaced "
                                          "or deleted (Storage shows how many), or when a longer lock on it ends")


def test_help_under_the_new_bucket_and_access_point_fields_is_one_short_true_sentence(tool, sample):
    # Short enough for a half-width column, so the console never cuts it with "more".
    from tidewater_s3 import web
    helps = {f["key"]: f.get("help") for f in drawn(tool)["fields"]}
    assert helps["owner"] == "Who is responsible for this data."
    assert helps["project"] == "Starts the bucket's suggested name."
    assert helps["environment"] == "Goes in the bucket's suggested name."
    # But the typed box under Network: the product owner's own words, kept whole, and that it stays as made.
    from tidewater_s3 import point_form
    assert point_form.VPC_HELP_TYPED == "Leave empty unless only one private AWS network should reach it. This can't be changed later."
    for line in (helps["owner"], helps["project"], helps["environment"],
                 web.PROJECT_HELP_IN_NAME, web.PROJECT_HELP_TAG_ONLY, web.ENVIRONMENT_HELP_TAG_ONLY):
        assert len(line) <= 50 and line.endswith(".") and line.count(". ") == 0     # 50: half of the card at 1280
    # The line under Project follows the naming pattern: first in the name, somewhere in it, or only a tag.
    assert web.project_help("{environment}-{scope}-{code}") == "Goes in the bucket's suggested name."
    assert web.project_help("{owner}-{environment}-{code}") == "A label, kept in a tag."
    moved = make_tool(sample, name_pattern="{environment}-{scope}-{code}")
    assert next(f for f in drawn(moved)["fields"] if f["key"] == "project")["help"] == "Goes in the bucket's suggested name."
