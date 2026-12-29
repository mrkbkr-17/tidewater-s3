"""web.py routes in sample mode and with stubbed AWS: the refusals, form errors and AWS failures the other tests
do not reach. Offline: the made-up sample account, with single reads swapped
for ones that fail the way AWS does. No AWS calls."""

from __future__ import annotations

import dataclasses
import json
from datetime import datetime, timezone

import pytest
import tidewater_s3.web as web
from tidewater_s3.apply import ApplyResult
from tidewater_s3.plan import PlanError
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.sample import Sample, SampleError
from tidewater_s3.settings import Settings
from tidewater_s3.state import CHECK_FILE, State
from tidewater_s3.web import ADMINS_ONLY, BucketsTool, S3Service, SignedPerson, openapi_doc
from tidewater_toolkit.serve import HttpError, NotFound, Person

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
PERSON = Person("sam-rivera", "admin")
MEMBER_BUCKET = "warehouse-prod-use1-u2h7"     # a managed bucket in the sample's analytics account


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
def tool(sample):
    return BucketsTool(sample.settings, sample.aws, sample.state, clock=lambda: NOW.timestamp())


def managed(sample, start="chen-li-"):
    return next(n for n in sample.aws.world.buckets if n.startswith(start))


def fails(code):
    """A stand-in for one AWS read that answers with this error code."""
    def read(*a, **k):
        raise SampleError(code)
    return read


def broken(*a, **k):
    raise RuntimeError("no AWS just now")


# ------------------------------------------------------------------ field readers

def test_field_readers_refuse_wrong_shapes():
    with pytest.raises(PlanRefused) as e:
        web._many({"a": 1})
    assert "list" in e.value.problems["fields"]
    with pytest.raises(PlanRefused) as e:
        web._yes({"versioning": "maybe"}, "versioning")
    assert e.value.problems == {"versioning": "pick yes or no"}
    with pytest.raises(PlanRefused) as e:
        web._text({"owner": 3}, "owner")
    assert e.value.problems == {"owner": "enter text"}
    assert web._text({"owner": None}, "owner") == ""
    assert web._days({"days": 30}, "days") == 30
    with pytest.raises(PlanRefused) as e:
        web._days({"days": "9" * 5000}, "days")
    assert set(e.value.problems) == {"days"}
    assert web._limit({"limit_gb": " OFF "}) is None
    assert web._when({"at": "not a time"}) is None


def test_lock_days_may_be_a_number(sample):
    assert web._lock({"object_lock": "governance", "lock_days": 7})["lock_days"] == 7


def test_name_template_waits_when_the_account_cannot_be_read(sample):
    s = dataclasses.replace(sample.settings, name_pattern="{account}-{purpose}-{code}")

    def no_account():
        raise HttpError(503, "no AWS")
    assert web._suggest_template(s, "ab12", no_account) is None
    assert "123456789012" not in (web._suggest_template(s, "ab12", lambda: "111122223333") or "")


# ------------------------------------------------------------------ the service's own settings route

def test_settings_route_takes_get_and_put_only(tool, sample):
    svc = S3Service(tool, open=True, tool_id=sample.settings.plugin_id, openapi_doc=openapi_doc())
    status, doc = svc.handle("DELETE", "/v1/settings", {}, b"")
    assert status == 405
    assert "GET or PUT" in json.dumps(doc)


# ------------------------------------------------------------------ Needs you answers

def test_only_an_admin_may_answer_a_setting(sample):
    tool = BucketsTool(sample.settings, sample.aws, sample.state, clock=lambda: NOW.timestamp())
    with pytest.raises(HttpError) as e:
        tool.answer("setting:anything", {}, SignedPerson("jo", "Jo", ("editor",), "editor"))
    assert e.value.status == 403
    assert e.value.message == ADMINS_ONLY


def test_a_repair_item_takes_repair_or_later(tool, sample):
    name = managed(sample)
    sample.state.save_check({"managed": 1, "buckets": [
        {"bucket": name, "region": "us-east-1", "status": "differs",
         "differences": [{"setting": "versioning", "expected": "Enabled", "found": "Suspended"}]}]})
    with pytest.raises(PlanRefused) as e:
        tool.answer(f"differs:{name}", {"choice": "something else"}, PERSON)
    assert e.value.problems == {"choice": "Pick \"See the repair plan\" or \"Not now\"."}


# ------------------------------------------------------------------ bucket pages when AWS fails a read

def unchecked(sample, start="chen-li-"):
    """A managed bucket the last check does not list (made after it)."""
    name = managed(sample, start)
    sample.state.refresh(name, None)
    return name


def test_detail_of_an_unchecked_bucket_that_s3_says_is_gone_is_not_found(tool, sample, monkeypatch):
    name = unchecked(sample)
    monkeypatch.setattr(web, "describe", fails("NoSuchBucket"))
    with pytest.raises(NotFound, match="no bucket"):
        tool.page(f"buckets/{name}", {}, PERSON)


def test_detail_of_a_checked_bucket_shows_the_kept_entry_when_a_read_fails(tool, sample, monkeypatch):
    name = managed(sample)
    sample.state.refresh(name, {"bucket": name, "region": "us-east-1", "status": "ok"})
    monkeypatch.setattr(web, "describe", fails("AccessDenied"))
    page = tool.page(f"buckets/{name}", {}, PERSON)
    assert page["kind"] == "detail"


def test_detail_in_another_account_that_cannot_be_read_says_so(tool, monkeypatch):
    monkeypatch.setattr(web, "describe", fails("AccessDenied"))
    with pytest.raises(HttpError) as e:
        tool.page(f"buckets/{MEMBER_BUCKET}", {"account": "analytics"}, PERSON)
    assert e.value.status == 502
    # Why, in plain words (was "through the account role" whatever the cause).
    assert str(e.value).startswith("Could not read this bucket. AWS refused this")


def test_detail_of_an_unmanaged_bucket_says_adopt_first(tool, sample, monkeypatch):
    name = managed(sample)
    real = web.describe

    def untagged(*a, **k):
        found = real(*a, **k)
        return {**found, "tags": {}}
    monkeypatch.setattr(web, "describe", untagged)
    with pytest.raises(NotFound, match="Tidewater doesn.t manage .* open Settings > Amazon S3"):
        tool.page(f"buckets/{name}", {}, PERSON)


def test_detail_with_hand_changed_grant_tags_says_invalid(tool, sample, monkeypatch):
    name = managed(sample)

    def bad(tags):
        raise PlanRefused({"tags": "bad grant tag"})
    monkeypatch.setattr(web, "grants", bad)
    page = tool.page(f"buckets/{name}", {}, PERSON)
    assert "Invalid grant tags" in json.dumps(page)


@pytest.mark.parametrize("card", ["who", "storage", "access"])
def test_cards_of_a_bucket_s3_says_is_gone_are_not_found(tool, sample, card, monkeypatch):
    name = managed(sample)
    monkeypatch.setattr(web, "describe", fails("NoSuchBucket"))
    with pytest.raises(NotFound, match="no bucket"):
        tool.page(f"buckets/{name}/{card}", {}, PERSON)


@pytest.mark.parametrize("card", ["who", "storage", "access"])
def test_cards_say_when_the_account_role_cannot_read_the_bucket(tool, sample, card, monkeypatch):
    name = managed(sample)
    monkeypatch.setattr(web, "describe", fails("AccessDenied"))
    with pytest.raises(HttpError) as e:
        tool.page(f"buckets/{name}/{card}", {}, PERSON)
    assert e.value.status == 502
    # Why, in plain words: the tool's role lacks a permission.
    assert str(e.value).startswith("Could not read this bucket. AWS refused this: the tool's role")


@pytest.mark.parametrize("card", ["storage", "access"])
def test_cards_when_the_bucket_cannot_be_located_just_now(tool, card, monkeypatch):
    def refused(*a, **k):
        raise PlanRefused({"bucket": "not in a region this tool manages"})
    monkeypatch.setattr(web, "locate", refused)
    # Its own reason, not "just now; try again in a minute".
    with pytest.raises(HttpError, match="not in a region this tool manages") as e:
        tool.page(f"buckets/some-bucket/{card}", {}, PERSON)
    assert e.value.status == 400 and "just now" not in str(e.value)


def test_storage_card_of_an_unmanaged_bucket_says_adopt_first(tool, sample, monkeypatch):
    name = managed(sample)
    real = web.describe
    monkeypatch.setattr(web, "describe", lambda *a, **k: {**real(*a, **k), "tags": {}})
    with pytest.raises(NotFound, match="Tidewater doesn.t manage .* open Settings > Amazon S3"):
        tool.page(f"buckets/{name}/storage", {}, PERSON)


def test_access_card_and_who_card_still_answer_when_access_analyzer_fails(tool, sample, monkeypatch):
    name = managed(sample)
    real_client = sample.aws.client

    def client(service, region):
        if service == "accessanalyzer":
            raise RuntimeError("no analyzer client")
        return real_client(service, region)
    monkeypatch.setattr(sample.aws, "client", client)
    monkeypatch.setattr(web.REACH, "reach_from", broken)
    assert tool.page(f"buckets/{name}/access", {}, PERSON)["kind"]
    who = tool.page(f"buckets/{name}/who", {}, PERSON)
    assert "Add access" in json.dumps(who)
    page = tool.page(f"buckets/{name}", {}, PERSON)
    assert "could not read just now" in json.dumps(page)


def test_who_card_with_hand_changed_grant_tags_says_so(tool, sample, monkeypatch):
    name = managed(sample)

    def bad(tags):
        raise PlanRefused({"tags": "bad grant tag"})
    monkeypatch.setattr(web, "grants", bad)
    assert "changed by hand" in json.dumps(tool.page(f"buckets/{name}/who", {}, PERSON))


def test_names_on_the_who_card_are_a_nicety(tool, sample, monkeypatch):
    name = managed(sample)
    monkeypatch.setattr(tool, "_directory", broken)
    assert tool.page(f"buckets/{name}/who", {}, PERSON)["kind"]


def test_who_card_in_another_account_plans_in_that_account(tool, sample):
    page = tool.page(f"buckets/{MEMBER_BUCKET}/who", {"account": "analytics"}, PERSON)
    add = next(a for a in page["actions"] if a["key"] == "add")
    assert add["form"].endswith("&account=analytics")
    assert page["facts"][0]["value"] == "analytics"


def test_live_differences_when_tags_or_settings_cannot_rebuild_it(tool, sample, monkeypatch):
    assert tool._live_differences("x", "us-east-1", {}, "111122223333", {})[0]["setting"] == "tags"
    name = managed(sample)
    account = sample.aws.account_id()
    tags = web.bucket_tags(sample.aws.s3("us-east-1"), name, account)

    def refused(*a, **k):
        raise PlanRefused({"retention": "not a preset any more"})
    monkeypatch.setattr(web, "build_plan", refused)
    out = tool._live_differences(name, "us-east-1", tags, account, {})
    assert out[0]["setting"] == "recipe"


# ------------------------------------------------------------------ forms

@pytest.mark.parametrize("key", ["storage", "lock", "access"])
def test_bucket_forms_ask_for_the_bucket(tool, key):
    with pytest.raises(PlanRefused) as e:
        tool.form(f"{web.REQUEST_TYPE}_{key}", {}, PERSON)
    assert e.value.problems == {"bucket": "name the bucket"}


def test_storage_form_without_its_folders_still_draws(tool, sample, monkeypatch):
    monkeypatch.setattr(web, "bucket_tags", broken)
    form = tool.form(f"{web.REQUEST_TYPE}_storage", {"bucket": managed(sample)}, PERSON)
    assert form["kind"] == "form"


# ------------------------------------------------------------------ plan refusals and AWS failures while planning

def test_new_bucket_needs_a_retention(tool):
    with pytest.raises(PlanRefused) as e:
        tool.plan({"action": "create", "fields": {"owner": "chen-li", "environment": "dev", "sensitivity": "internal",
                                                  "region": "us-east-1"}}, PERSON)
    assert "retention" in e.value.problems


def test_adopt_plans_through_plan_adopt(tool, monkeypatch):
    seen = {}

    def adopt(s3, account, s, bucket, req, **more):
        seen["bucket"] = bucket
        raise PlanRefused({"bucket": "made-up refusal"})
    monkeypatch.setattr(web, "plan_adopt", adopt)
    with pytest.raises(PlanRefused):
        tool.plan({"action": "adopt", "bucket": "old-bucket", "fields": {"owner": "chen-li"}}, PERSON)
    assert seen == {"bucket": "old-bucket"}


def test_plan_errors_and_aws_failures_while_planning(tool, sample, monkeypatch):
    name = managed(sample)

    def plan_error(*a, **k):
        raise PlanError("the plan is too big")
    monkeypatch.setattr(web, "plan_delete", plan_error)
    with pytest.raises(PlanRefused) as e:
        tool.plan({"action": "delete", "bucket": name}, PERSON)
    assert e.value.problems == {"plan": "the plan is too big"}

    monkeypatch.setattr(web, "plan_delete", fails("NoSuchBucket"))
    with pytest.raises(PlanRefused) as e:
        tool.plan({"action": "delete", "bucket": name}, PERSON)
    assert "no such bucket" in e.value.problems["bucket"]

    monkeypatch.setattr(web, "plan_delete", fails("AccessDenied"))
    with pytest.raises(HttpError) as e:
        tool.plan({"action": "delete", "bucket": name}, PERSON)
    assert e.value.status == 502 and "missing a permission" in str(e.value)

    def http(*a, **k):
        raise HttpError(503, "no AWS")
    monkeypatch.setattr(web, "plan_delete", http)
    with pytest.raises(HttpError) as e:
        tool.plan({"action": "delete", "bucket": name}, PERSON)
    assert e.value.status == 503


def test_access_plan_when_identity_center_fails_or_the_person_has_no_user_name(tool, sample, monkeypatch):
    name = managed(sample)
    body = {"action": "grant", "bucket": name, "fields": {"who": "someone", "level": "read"}}
    monkeypatch.setattr(web.DIRECTORY, "resolve", fails("ThrottlingException"))
    with pytest.raises(HttpError) as e:
        tool.plan(body, PERSON)
    assert e.value.status == 502 and "AWS was busy" in str(e.value)

    monkeypatch.setattr(web.DIRECTORY, "resolve", lambda *a, **k: {
        "kind": "user", "name": "Nobody", "people": [{"user_name": "", "name": "Nobody"}]})
    with pytest.raises(PlanRefused) as e:
        tool.plan(body, PERSON)
    assert "no user name" in e.value.problems["who"]


def test_apply_turns_a_plan_error_into_a_refusal_and_records_a_failed_apply(tool, sample, monkeypatch):
    name = managed(sample)
    doc = tool.plan({"action": "limit", "bucket": name, "fields": {"limit_gb": "50"}}, PERSON)

    def plan_error(*a, **k):
        raise PlanError("the plan changed")
    monkeypatch.setattr(web, "apply_plan", plan_error)
    with pytest.raises(PlanRefused) as e:
        tool.apply({"plan": doc["plan"]}, PERSON)
    assert e.value.problems == {"plan": "the plan changed"}

    failed = ApplyResult(name, "us-east-1", "failed", "PutBucketTagging: AccessDenied")
    monkeypatch.setattr(web, "apply_plan", lambda *a, **k: failed)
    assert tool.apply({"plan": doc["plan"]}, PERSON)["status"] == "failed"
    assert any(a["what"].startswith("Could not apply") for a in sample.state.activity())


# ------------------------------------------------------------------ kept files and reads that must never fail a page

def test_a_typed_name_is_kept_when_the_account_cannot_be_read(tool, sample, monkeypatch):
    tool.s = dataclasses.replace(tool.s, name_pattern="{account}-{purpose}-{code}")

    def no_account():
        raise HttpError(503, "no AWS")
    monkeypatch.setattr(tool, "_account", no_account)
    assert tool._untouched_name({"name": "my-own-name"}, "ab12") is False
    assert tool._untouched_name({"name": ""}, "ab12") is True


def test_pages_answer_with_a_broken_check_time_and_a_role_behind(tool, sample):
    last = sample.state.last_check()
    sample.state._write(CHECK_FILE, {**last, "at": "yesterday"})
    assert tool._last()[1] is None
    sample.state._write(web.CS.ROLE_CHECK_FILE, {"adds": ["cloudwatch:GetMetricData"]})
    assert "is missing a permission" in tool._stats_problem()
    assert "cloudwatch:GetMetricData" in tool._stats_problem()


def test_settings_page_answers_when_the_sign_in_roles_cannot_be_read(tool, monkeypatch):
    monkeypatch.setattr(web.DIRECTORY, "refresh_roles", broken)
    assert tool._sign_in_roles() is None
    monkeypatch.setattr(tool, "_directory", broken)
    assert tool._setting_lists()["groups"] == {}


def test_timer_folder_defaults_to_the_user_systemd_folder(tool):
    assert str(tool._timer_dir()).endswith(".config/systemd/user")


def test_old_list_entries_stay_as_they_are_when_the_account_cannot_be_read(tool, monkeypatch):
    def no_account():
        raise HttpError(503, "no AWS")
    monkeypatch.setattr(tool, "_account", no_account)
    entries = [{"bucket": "old-entry", "region": "us-east-1", "status": "ok"}]
    tool._fill_search_fields(entries)
    assert entries == [{"bucket": "old-entry", "region": "us-east-1", "status": "ok"}]


def test_every_line_of_the_settings_fits_the_console(tmp_path):
    """The console takes a section's line of at most 200 characters, and refuses the whole tool for a longer one."""
    for who in ("", "identity-center"):
        tool = BucketsTool(Settings(state_dir=str(tmp_path), owner_directory=who, group_grants=True), None, State(tmp_path))
        for names in (False, True):
            lines = [s.get("line", "") for s in tool.manifest(names=names)["settings"]["sections"]]
            assert lines and max(map(len, lines)) <= 200
