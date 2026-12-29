"""Tag drift reports coverage: what the nightly check, tw-s3 check
and the pages say when a managed bucket's tags were changed by hand: recipe tags missing, extra tags, values
changed, names or values changed only in letter case, and odd letters (spaces at the ends, no-break and zero-width
spaces, full-width digits, line breaks, accents), on sample mode's made-up account and made-up tags; and that the
repair the check names (adopt it again) works. Made-up readings only; boto3 and the network fail the tests."""

from __future__ import annotations

import json
from importlib import import_module

import pytest

from test_change_coverage import apply as apply_here
from test_change_coverage import set_tags, tags_of
from test_verify_coverage import (DRIFTED, EMPTYING, GRANTED, SIMPLE, account, aws, by_name,  # noqa: F401
                                  no_aws, run, run_check, sample, S)
from tidewater_s3.change import plan_adopt, plan_change, plan_fix
from tidewater_s3.cli import EXIT_DIFFERS, EXIT_FAILED, EXIT_OK, _check_text
from tidewater_s3.recipe import (EXACT_NAME, EXACT_VALUE, BucketRequest, PlanRefused, build_plan, loose,
                                 managed_by_drift, near_key, refused_tags, request_from_tags, request_parts,
                                 tag_problems)
from tidewater_s3.settings import Settings
from tidewater_s3.verify import NO_TAG, difference_text, differences

CK = import_module("tidewater_s3.check")      # the module: the package exports a function of the same name
ACCOUNT = "123456789012"
NBSP, ZWSP, FW3, FW0, E_ACUTE = chr(0xA0), chr(0x200B), chr(0xFF13), chr(0xFF10), chr(0xE9)
TAGS = {"Owner": "sales", "Environment": "dev", "DataSensitivity": "internal", "RetentionDays": "30",
        "ManagedBy": "tidewater-buckets"}
NO_REQ = BucketRequest("", "", "", "", 0)


def entry(tags, settings=None):
    """One bucket's check entry when its tags alone decide it (unreadable before any AWS read)."""
    doc, found = CK._one(None, "made-up-bucket", "us-east-1", tags, ACCOUNT, settings or Settings())
    assert found is None
    return doc


def without(tags, *keys):
    return {k: v for k, v in tags.items() if k not in keys}


def renamed(tags, key, new):
    return {**without(tags, key), new: tags[key]}


def checked(aws, account, S, bucket=SIMPLE, **kw):
    return by_name(run_check(aws, account, S, **kw))[bucket]


def adopt(aws, account, S, bucket=SIMPLE, req=NO_REQ):
    return plan_adopt(aws.s3, account, S, bucket, req)


# ------------------------------------------------------------ missing recipe tags

@pytest.mark.parametrize("key", ["Owner", "Environment", "DataSensitivity", "RetentionDays"])
def test_each_missing_recipe_tag_is_named_with_the_repair(key):
    doc = entry(without(TAGS, key))
    assert doc["status"] == "unreadable" and doc["differences"] == []
    assert doc["message"] == (f"Its tags no longer say what it was made from: its {key} tag is missing. "
                              "Adopt it again to repair them (tw-s3 adopt made-up-bucket).")


def test_all_four_missing_are_named_together():
    doc = entry({"ManagedBy": "tidewater-buckets"})
    assert ": its Owner and Environment and DataSensitivity and RetentionDays tags are missing." in doc["message"]


@pytest.mark.parametrize("key", ["Owner", "Environment", "DataSensitivity", "RetentionDays"])
@pytest.mark.parametrize("how", [str.lower, str.upper, lambda k: k + " ", lambda k: " " + k,
                                 lambda k: k[:2] + ZWSP + k[2:], lambda k: k + NBSP])
def test_a_recipe_tag_renamed_in_letter_case_or_odd_letters_names_the_tag_that_is_there(key, how):
    other = how(key)
    doc = entry(renamed(TAGS, key, other))
    assert f"its {key} tag is missing (there is one named {other!r}: {EXACT_NAME})" in doc["message"]


def test_a_tag_of_another_name_is_not_taken_for_a_missing_one():
    assert "there is one named" not in entry(renamed(TAGS, "Environment", "Env"))["message"]


# ------------------------------------------------------------ values that are not numbers

@pytest.mark.parametrize("tag,value,words", [
    ("RetentionDays", "thirty", "its RetentionDays tag is 'thirty', not a number of days or never"),
    ("RetentionDays", "", "its RetentionDays tag is '', not a number of days or never"),
    ("RetentionDays", "30 days", "its RetentionDays tag is '30 days', not a number of days or never"),
    ("TwOldVersionDays", "x", "its TwOldVersionDays tag is 'x', not a number of days"),
    ("TwUploadDays", "7d", "its TwUploadDays tag is '7d', not a number of days"),
    ("TwObjectLock", "governance=x", "its TwObjectLock tag is 'governance=x', not MODE=DAYS"),
    ("TwObjectLock", "governance=", "its TwObjectLock tag is 'governance=', not MODE=DAYS"),
])
def test_a_number_tag_changed_to_words_is_named_with_its_value(tag, value, words):
    doc = entry({**TAGS, tag: value})
    assert doc["status"] == "unreadable" and f"made from: {words}. Adopt it again" in doc["message"]
    assert "a tag is missing or changed" not in doc["message"]


def test_a_missing_tag_and_a_bad_number_are_named_together():
    words = tag_problems({**without(TAGS, "Owner"), "RetentionDays": "x"})
    assert words == ["its Owner tag is missing", "its RetentionDays tag is 'x', not a number of days or never"]


def test_tags_that_read_have_no_problems():
    assert tag_problems(TAGS) == [] and request_from_tags(TAGS, "us-east-1") is not None


# ------------------------------------------------------------ values the settings do not take

@pytest.mark.parametrize("tag,value,close", [
    ("Environment", "DEV", "dev"), ("Environment", "Dev", "dev"), ("Environment", " dev", "dev"),
    ("Environment", "dev" + NBSP, "dev"), ("Environment", "d" + ZWSP + "ev", "dev"),
    ("Environment", "staging-x", None), ("Environment", "", None),
    ("DataSensitivity", "Internal", "internal"), ("DataSensitivity", "INTERNAL ", "internal"),
    ("DataSensitivity", "secret", None),
    ("Scope", "Personal", "personal"), ("Scope", "team", None),
])
def test_a_list_value_changed_by_hand_names_the_tag_not_the_settings(tag, value, close):
    doc = entry({**TAGS, tag: value})
    assert doc["status"] == "unreadable" and not doc["message"].startswith("Today's settings")
    assert f"its {tag} tag is {value!r}, not one the settings take (pick" in doc["message"]
    assert (f"{close!r} is, but {EXACT_VALUE}" in doc["message"]) == (close is not None)
    assert doc["message"].endswith("Adopt it again to repair them (tw-s3 adopt made-up-bucket).")


@pytest.mark.parametrize("tag,value,why", [
    ("RetentionDays", "-5", "a whole number from"),
    ("RetentionDays", "0", "a whole number from"),
    ("Folders", "raw/ " + E_ACUTE + "t" + E_ACUTE + "/", "is not a folder"),
    ("Folders", "Raw", "is not a folder"),
    ("Description", "line one\nline two", "up to 256 characters"),
    ("Description", "tab\there", "up to 256 characters"),
])
def test_other_values_changed_by_hand_name_the_tag(tag, value, why):
    doc = entry({**TAGS, tag: value})
    assert f"its {tag} tag is {value!r}, not one the settings take (" in doc["message"] and why in doc["message"]


def test_the_refusal_is_still_the_settings_when_a_listed_value_is_refused_for_another_reason():
    # confidential is one of the settings' sensitivities; the plan is refused for the KMS key the settings lack.
    words = refused_tags({"sensitivity": "needs a KMS key"}, {**TAGS, "DataSensitivity": "confidential"}, Settings())
    assert words is None


def test_a_refusal_about_no_tag_is_left_to_the_settings():
    s = Settings()
    assert refused_tags({"region": "not in service"}, TAGS, s) is None
    assert refused_tags({}, TAGS, s) is None
    # A field whose tag the bucket does not carry: not the tag's doing.
    assert refused_tags({"project": "name the project"}, TAGS, s) is None


def test_two_tags_changed_by_hand_are_both_named():
    doc = entry({**TAGS, "Environment": "DEV", "DataSensitivity": "Internal"})
    assert "its Environment tag is 'DEV'" in doc["message"] and "its DataSensitivity tag is 'Internal'" in doc["message"]


def test_a_lock_mode_in_capitals_is_named_with_the_mode_it_reads_as():
    doc = entry({**TAGS, "TwObjectLock": "Governance=10"})
    assert "its TwObjectLock tag is 'Governance=10', not one the settings take" in doc["message"]
    assert f"'governance' is, but {EXACT_VALUE}" in doc["message"]


# ------------------------------------------------------------ the Owner tag

@pytest.mark.parametrize("value", ["sa" + ZWSP + "les", "sales" + NBSP])
def test_an_owner_tag_with_hidden_letters_is_shown_as_it_is_with_the_name_it_reads_as(value):
    doc = entry({**TAGS, "Owner": value})
    assert doc["message"].startswith(f"Its Owner tag is {value!r}, not an owner name this tool takes ('sales' would "
                                     f"be: {EXACT_VALUE}); pick its owner with Change")


def test_an_owner_that_reads_as_no_owner_name_gets_no_hint():
    doc = entry({**TAGS, "Owner": "Sales" + ZWSP + " Team"})
    assert "not an owner name this tool takes; pick" in doc["message"]


# ------------------------------------------------------------ the ManagedBy tag

@pytest.mark.parametrize("tags,words", [
    ({**TAGS, "ManagedBy": "TIDEWATER-BUCKETS"},
     f"its ManagedBy tag is 'TIDEWATER-BUCKETS', not 'tidewater-buckets' ({EXACT_VALUE})"),
    ({**TAGS, "ManagedBy": "tidewater-buckets "},
     f"its ManagedBy tag is 'tidewater-buckets ', not 'tidewater-buckets' ({EXACT_VALUE})"),
    (renamed(TAGS, "ManagedBy", "managedby"), f"its ManagedBy tag is named 'managedby' ({EXACT_NAME})"),
    (renamed(TAGS, "ManagedBy", "ManagedBy "), f"its ManagedBy tag is named 'ManagedBy ' ({EXACT_NAME})"),
])
def test_a_managed_by_tag_changed_only_in_letters_is_named(tags, words):
    assert managed_by_drift(tags, "tidewater-buckets") == words


@pytest.mark.parametrize("tags", [TAGS, {**TAGS, "ManagedBy": "made-up-tool"}, without(TAGS, "ManagedBy"),
                                  renamed({**TAGS, "ManagedBy": "made-up-tool"}, "ManagedBy", "managedby"),
                                  {**TAGS, "ManagedBy": "tidewater buckets"}])
def test_a_managed_by_tag_that_is_exact_or_names_something_else_is_not_drift(tags):
    assert managed_by_drift(tags, "tidewater-buckets") is None


@pytest.mark.parametrize("change", [
    lambda t: {**t, "ManagedBy": t["ManagedBy"].upper()},
    lambda t: {**t, "ManagedBy": t["ManagedBy"] + NBSP},
    lambda t: renamed(t, "ManagedBy", "managedBy"),
])
def test_the_check_names_a_bucket_whose_managed_by_tag_changed_in_letters_instead_of_skipping_it(aws, account, S,
                                                                                               change):
    before = run_check(aws, account, S)
    set_tags(aws, SIMPLE, change(tags_of(aws, SIMPLE)))
    r = run_check(aws, account, S, fix_plans=True)
    b = by_name(r)[SIMPLE]
    assert b["status"] == "unreadable" and b["message"].startswith("This tool no longer counts it as its own: ")
    assert b["message"].endswith(f"Adopt it again to repair it (tw-s3 adopt {SIMPLE}).")
    assert r.skipped == before.skipped and len(r.buckets) == len(before.buckets)
    assert SIMPLE not in r.plans and b["owner"] == "chen-li"


def test_a_bucket_another_tool_manages_is_still_skipped(aws, account, S):
    before = run_check(aws, account, S)
    set_tags(aws, SIMPLE, {**tags_of(aws, SIMPLE), "ManagedBy": "made-up-tool"})
    r = run_check(aws, account, S)
    assert SIMPLE not in by_name(r) and r.skipped == before.skipped + 1


# ------------------------------------------------------------ the helpers

def test_loose_reads_text_as_a_person_would():
    assert loose(" DEV" + NBSP) == "dev" and loose("d" + ZWSP + "ev") == "dev" and loose(FW3 + FW0) == "30"
    assert loose(None) == "" and loose(3) == ""


def test_near_key_finds_only_another_name_that_reads_the_same():
    assert near_key({"environment": "x", "Environment": "y"}, "Environment") == "environment"
    assert near_key({"Environment": "y"}, "Environment") is None and near_key({"Env": "y"}, "Environment") is None


def test_request_parts_keeps_each_readable_tag_on_its_own():
    tags = {"Owner": "sales", "environment": "qa", "RetentionDays": "x", "TwTransitions": "STANDARD_IA:30",
            "TwObjectLock": "governance=10", "TwOldVersionDays": "60", "TwUploadDays": "bad", "Folders": "a b",
            "Scope": "project", "Project": "crm", "Description": "made up"}
    assert request_parts(tags) == {"owner": "sales", "environment": "qa", "scope": "project", "project": "crm",
                                   "description": "made up", "folders": ("a", "b"),
                                   "transitions": ("STANDARD_IA:30",), "object_lock": "governance", "lock_days": 10,
                                   "old_version_days": 60}


def test_request_parts_takes_no_project_from_a_personal_bucket():
    assert "project" not in request_parts({"Scope": "personal", "Project": "crm"})


# ------------------------------------------------------------ extra tags and changed values on a readable bucket

@pytest.mark.parametrize("extra", [
    {"cost-center": "cc-1"}, {"Cost-Center": "CC-1 "}, {"t" + E_ACUTE + "am": "caf" + E_ACUTE},
    {"note": "a" + ZWSP + "b"}, {"TwFoo": "made up"}, {"purpose": "x"}, {"owner": "someone-else"},
])
def test_tags_people_added_with_any_letters_are_not_drift(aws, account, S, extra):
    set_tags(aws, SIMPLE, {**tags_of(aws, SIMPLE), **extra})
    b = checked(aws, account, S)
    assert b["status"] == "ok" and b["differences"] == []


def test_a_recipe_value_changed_to_another_valid_one_is_read_as_the_new_recipe(aws, account, S):
    set_tags(aws, SIMPLE, {**tags_of(aws, SIMPLE), "Environment": "qa"})
    b = checked(aws, account, S)
    assert b["status"] == "ok" and b["environment"] == "qa"


@pytest.mark.parametrize("value", [" 30", "30 ", FW3 + FW0, "030", "+30"])
def test_a_number_written_another_way_is_a_tag_difference_the_repair_puts_back(aws, account, S, value):
    set_tags(aws, SIMPLE, {**tags_of(aws, SIMPLE), "RetentionDays": value})
    b = checked(aws, account, S, fix_plans=True)
    assert b["status"] == "differs" and b["differences"] == [
        {"setting": "tag RetentionDays", "expected": "30", "found": value}]
    plan = plan_fix(aws.s3("us-east-1"), account, S, SIMPLE, "us-east-1")
    assert [c.operation for c in plan.calls] == ["PutBucketTagging"]
    assert apply_here(plan, aws, account, S).status == "done"
    assert tags_of(aws, SIMPLE)["RetentionDays"] == "30" and checked(aws, account, S)["status"] == "ok"


def test_settings_tags_removed_or_changed_are_named_and_shown_in_words():
    s = Settings(extra_tags={"CostCenter": "cc-1", "Team": "data"})
    plan = build_plan(BucketRequest("sales", "", "dev", "internal", 30, "us-east-1"), s, ACCOUNT)
    found = {**plan.expected, "tags": {**without(plan.expected["tags"], "CostCenter"), "Team": "Data",
                                       "costcenter": "cc-1"}}
    diffs = differences(plan.expected, found)
    assert diffs == [{"setting": "tag CostCenter", "expected": "cc-1", "found": None},
                     {"setting": "tag Team", "expected": "data", "found": "Data"}]
    assert [difference_text(d) for d in diffs] == [f"expected 'cc-1', found {NO_TAG}", "expected 'data', found 'Data'"]


def test_a_grant_tag_that_should_not_be_there_reads_in_words():
    d = {"setting": "tag TwGrant1", "expected": None, "found": "x read"}
    assert difference_text(d) == f"expected {NO_TAG}, found 'x read'"
    # Other settings keep their own empty value.
    assert difference_text({"setting": "policy", "expected": {"a": 1}, "found": None}) == "expected {'a': 1}, found None"


def test_the_check_text_shows_a_missing_tag_in_words():
    doc = {"managed": 1, "clean": False, "counts": {"differs": 1}, "errors": [], "buckets": [{
        "bucket": "made-up-bucket", "region": "us-east-1", "status": "differs",
        "message": "3 settings differ from the recipe.", "differences": [
            {"setting": "tag CostCenter", "expected": "cc-1", "found": None},
            {"setting": "tag TwGrant1", "expected": None, "found": "x read"},
            {"setting": "logging", "expected": {"bucket": "logs"}, "found": None}]}]}
    text = _check_text(doc)
    assert f'tag CostCenter: expected "cc-1", found {NO_TAG}' in text
    assert f'tag TwGrant1: expected {NO_TAG}, found "x read"' in text
    assert 'logging: expected {"bucket": "logs"}, found null' in text


# ------------------------------------------------------------ tw-s3 check, text and JSON

def test_tw_s3_check_names_the_changed_tag_in_text_and_json(aws, account, S):
    set_tags(aws, SIMPLE, {**tags_of(aws, SIMPLE), "Environment": "DEV"})
    code, text = run(["check"], aws)
    assert code == EXIT_DIFFERS
    assert (f"{SIMPLE} (us-east-1): unreadable. Its tags no longer say what it was made from: its Environment tag "
            f"is 'DEV', not one the settings take (pick one of dev, qa, prod; 'dev' is, but {EXACT_VALUE}). Adopt "
            f"it again to repair them (tw-s3 adopt {SIMPLE}).") in text
    code, out = run(["check", "--json"], aws)
    b = next(b for b in json.loads(out)["buckets"] if b["bucket"] == SIMPLE)
    assert code == EXIT_DIFFERS and b["status"] == "unreadable" and "'DEV'" in b["message"]


def test_tw_s3_check_names_a_managed_by_tag_in_capitals(aws, account, S):
    set_tags(aws, SIMPLE, {**tags_of(aws, SIMPLE), "ManagedBy": "Tidewater-Buckets"})
    code, text = run(["check"], aws)
    assert code == EXIT_DIFFERS
    assert "This tool no longer counts it as its own: its ManagedBy tag is 'Tidewater-Buckets'" in text


# ------------------------------------------------------------ the repair: adopt it again

@pytest.mark.parametrize("change,req", [
    (lambda t: without(t, "Environment"), BucketRequest("", "", "dev", "", 0)),
    (lambda t: renamed(t, "Environment", "Environment "), NO_REQ),
    (lambda t: {**t, "RetentionDays": "thirty"}, BucketRequest("", "", "", "", 30)),
    (lambda t: {**t, "ManagedBy": t["ManagedBy"].upper()}, NO_REQ),
    (lambda t: renamed(t, "ManagedBy", "managedby"), NO_REQ),
    (lambda t: {**t, "TwUploadDays": "soon"}, NO_REQ),
])
def test_adopt_again_repairs_what_the_check_names(aws, account, S, change, req):
    set_tags(aws, SIMPLE, change(tags_of(aws, SIMPLE)))
    assert checked(aws, account, S)["status"] == "unreadable"
    plan = adopt(aws, account, S, req=req)
    assert plan.notes[0].startswith("This tool manages it already; its tags are written again")
    assert apply_here(plan, aws, account, S).status == "done"
    tags = tags_of(aws, SIMPLE)
    assert tags["ManagedBy"] == S.managed_by and tags["Environment"] == "dev" and tags["RetentionDays"] == "30"
    assert "TwUploadDays" not in tags
    assert checked(aws, account, S)["status"] == "ok"


def test_adopt_again_on_the_command_line_from_a_missing_tag_to_a_clean_check(aws, account, S):
    set_tags(aws, SIMPLE, without(tags_of(aws, SIMPLE), "DataSensitivity"))
    code, text = run(["adopt", SIMPLE], aws)
    assert code == EXIT_FAILED and "sensitivity: pick one of" in text
    code, text = run(["adopt", SIMPLE, "--sensitivity", "internal", "--apply"], aws)
    assert code == EXIT_OK and "Result: done." in text
    assert checked(aws, account, S)["status"] == "ok"
    code, text = run(["adopt", SIMPLE], aws)        # it reads again: managed, nothing to adopt
    assert code == EXIT_FAILED and "this tool already manages it" in text


def test_adopt_again_with_a_value_in_capitals_needs_the_right_value_given(aws, account, S):
    set_tags(aws, SIMPLE, {**tags_of(aws, SIMPLE), "Environment": "DEV"})
    with pytest.raises(PlanRefused, match="environment: pick one of"):
        adopt(aws, account, S)
    plan = adopt(aws, account, S, req=BucketRequest("", "", "dev", "", 0))
    assert plan.expected["tags"]["Environment"] == "dev"


def test_adopt_again_reads_a_tag_renamed_in_letter_case_and_says_the_old_one_stays(aws, account, S):
    set_tags(aws, SIMPLE, renamed(tags_of(aws, SIMPLE), "Environment", "environment"))
    plan = adopt(aws, account, S)
    assert plan.expected["tags"]["Environment"] == "dev"
    assert (f"Its tag named 'environment' stays as a tag of people's own; remove it with Change if it is not wanted "
            f"(tw-s3 change {SIMPLE} --remove-tag environment).") in plan.notes
    apply_here(plan, aws, account, S)
    apply_here(plan_change(aws.s3, account, S, SIMPLE, remove_tags=["environment"]), aws, account, S)
    assert "environment" not in tags_of(aws, SIMPLE) and checked(aws, account, S)["status"] == "ok"


@pytest.mark.parametrize("bucket,owner", [(GRANTED, "sales"), (EMPTYING, "marketing")])
def test_adopt_again_keeps_grants_and_emptying(aws, account, S, bucket, owner):
    before = tags_of(aws, bucket)
    set_tags(aws, bucket, without(before, "Owner"))
    plan = adopt(aws, account, S, bucket, BucketRequest(owner, "", "", "", 0))
    assert apply_here(plan, aws, account, S).status == "done"
    assert tags_of(aws, bucket) == before
    assert checked(aws, account, S, bucket)["status"] == "ok"


def test_adopt_again_keeps_storage_moves_and_old_versions_in_the_plan(aws, account, S):
    tags = {**without(tags_of(aws, SIMPLE), "Environment"), "TwTransitions": "INTELLIGENT_TIERING:0",
            "TwOldVersionDays": "20"}
    set_tags(aws, SIMPLE, tags)
    plan = adopt(aws, account, S, req=BucketRequest("", "", "dev", "", 0))
    assert plan.expected["tags"]["TwTransitions"] == "INTELLIGENT_TIERING:0"
    assert plan.expected["tags"]["TwOldVersionDays"] == "20"


def test_adopt_still_refuses_a_managed_bucket_that_reads(aws, account, S):
    with pytest.raises(PlanRefused, match="already manages it"):
        adopt(aws, account, S, DRIFTED)


def test_the_fix_plan_points_to_adopt_and_adopt_takes_it(aws, account, S):
    set_tags(aws, SIMPLE, without(tags_of(aws, SIMPLE), "Owner"))
    with pytest.raises(PlanRefused, match="adopt it again"):
        plan_fix(aws.s3("us-east-1"), account, S, SIMPLE, "us-east-1")
    assert adopt(aws, account, S, req=BucketRequest("chen-li", "", "", "", 0)).expected["tags"]["Owner"] == "chen-li"
