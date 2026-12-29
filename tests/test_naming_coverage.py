"""Naming, regions, tags and the New bucket form's checks: every refusal path, in plain words.
Offline, made-up names and documentation account numbers only."""

from __future__ import annotations

import pytest
from conftest import ACCOUNT
from tidewater_s3 import console_settings as CS
from tidewater_s3 import tags as T
from tidewater_s3.recipe import (BucketRequest, PlanRefused, build_plan, check_request, chosen_name_problem,
                                 name_problem)
from tidewater_s3.settings import SettingsError, from_dict

S = from_dict({"regions": ["us-east-1", "eu-west-1", "*"]})
DOC = "111122223333"


def req(**kw):
    base = dict(owner="ana-ruiz", purpose="", environment="dev", sensitivity="internal", retention_days=90,
                region="us-east-1")
    return BucketRequest(**{**base, **kw})


# ------------------------------------------------------------ settings: names, regions, scopes, tags

BAD_SETTINGS = [
    ({"name_pattern": "{scope}-{color}-{code}"}, "may use only"),
    ({"name_pattern": "data-{environment}-{code}"}, "must contain {scope}"),
    ({"name_pattern": "{scope}-{environment}"}, "must contain {code} or {account}"),
    ({"name_pattern": "{scope}_{code}"}, "only lowercase letters"),
    ({"regions": ["*", "us-east-1"]}, "at least one region first"),
    ({"regions": []}, "at least one region first"),
    ({"regions": ["us-east-1", "Mars-1"]}, "not the name of a standard AWS region"),
    ({"environments": ["dev", "Prod"]}, "choices use lowercase"),
    ({"sensitivities": ["internal", "very--secret"]}, "choices use lowercase"),
    ({"environments": [], "default_environment": ""}, "must not be empty"),
    ({"kms_sensitivities": ["top-secret"]}, "subset of sensitivities"),
    ({"min_retention_days": 30, "max_retention_days": 10}, "min_retention_days"),
    ({"retention_presets": {"Short": 30}}, "lowercase name"),
    ({"retention_presets": {"forever": 999999}}, "outside the allowed range"),
    ({"old_version_days": 0}, "old_version_days"),
    ({"event_accounts": ["12345"]}, "twelve-digit strings"),
    ({"org_accounts": {"Main": DOC}}, "lowercase slugs"),
    ({"org_accounts": {"one": DOC, "two": DOC}}, "only once"),
    ({"grant_accounts": ["abc"]}, "twelve-digit account numbers"),
    ({"kms_keys": {"us-east-1": "not-an-arn"}}, "KMS key or alias ARNs"),
    ({"kms_keys": {"us-east-1": f"arn:aws:kms:eu-west-1:{DOC}:key/abc"}}, "in another region"),
    ({"access_log_buckets": {"us-east-1": "Bad_Bucket"}}, "not a bucket name"),
    ({"transition_presets": {"none": "GLACIER_IR:30"}}, "needs a lowercase name"),
    ({"transition_presets": {"cold": "NOPE:30"}}, "choose STANDARD_IA"),
    ({"layouts": {"Lake": ["raw"]}}, "list of folders"),
    ({"layouts": {"lake": ["Raw Data"]}}, "is not a folder"),
    ({"managed_by": ""}, "managed_by"),
    ({"extra_tags": {"aws:x": "y"}}, "are kept by AWS"),
    ({"extra_tags": {"Owner": "y"}}, "set by the tool itself"),
    ({"extra_tags": {"TwGrantX": "y"}}, "set by the tool itself"),
    ({"plugin_id": "S3!"}, "plugin_id"),
    ({"menu_label": "  "}, "menu_label"),
    ({"serve_port": 0}, "serve_port"),
    ({"serve_url": "ftp://x"}, "serve_url"),
    ({"check_time": "25:00"}, "check_time"),
    ({"stats_refresh_hours": 0}, "stats_refresh_hours"),
    ({"request_metrics_cents_per_month": -1}, "request_metrics"),
    ({"stale_check_hours": 0}, "stale_check_hours"),
    ({"role_arn": "arn:aws:iam::1:role/x"}, "role_arn"),
    ({"role_name": "bad role"}, "role_name"),
    ({"role_trusted": ["nope"]}, "not an IAM ARN"),
    ({"kms_alias": "alias/aws/s3"}, "kms_alias"),
    ({"log_bucket_pattern": "logs-{region}"}, "log_bucket_pattern"),
    ({"log_retention_days": 0}, "log_retention_days"),
    ({"aws_console_domain": "example.com"}, "aws_console_domain"),
    ({"console_url": "ftp://x"}, "console_url"),
    ({"backup_role_name": "bad role"}, "backup_role_name"),
    ({"backup_role_arn": "nope"}, "backup_role_arn"),
    ({"backup_vault": "x"}, "backup_vault"),
    ({"backup_cents_per_gb_month": -1}, "backup_cents"),
    ({"cost_tags": ["aws:x"]}, "are kept by AWS"),
    ({"cost_tags": ["a,b"]}, "not a tag key of your own"),
    ({"cost_tags": [f"K{i}" for i in range(21)]}, "at most 20"),
    ({"required_tags": [f"K{i}" for i in range(21)]}, "at most 20"),
    ({"tag_suggestions": ["aws:cost"]}, "are kept by AWS"),
    ({"tag_suggestions": ["a,b"]}, "is not a tag key"),
    ({"tip_min_saving_cents": -1}, "tip_min_saving_cents"),
    ({"monthly_budget_dollars": -1}, "monthly_budget_dollars"),
    ({"tip_growth_percent": 0}, "tip_growth_percent"),
    ({"size_limit_gb": -1}, "size_limit_gb"),
    ({"size_limits": {"my-bucket": 0}}, "size_limits.my-bucket"),
    ({"size_warn_percent": 0}, "size_warn_percent"),
    ({"cors_max_age_seconds": -1}, "cors_max_age"),
    ({"tiering_archive_days": 30}, "tiering_archive_days"),
    ({"tiering_deep_days": 100}, "tiering_deep_days"),
    ({"storage_lens_prefix": "Bad/Prefix"}, "storage_lens_prefix must be"),
    ({"storage_lens_prefix": "same", "inventory_prefix": "same"}, "must differ"),
    ({"inventory_prefix": "Bad/Prefix"}, "inventory_prefix must be"),
    ({"replication_accounts": ["1"]}, "replication_accounts"),
    ({"replication_transfer_cents_per_gb": 101}, "replication_transfer"),
    ({"owner_people": {"A": "Ana (made up)"}}, "owner slug"),
    ({"owner_groups": {"data": "<b>x</b>"}}, "plain text"),
    ({"owner_people": {"ana": "Ana"}, "owner_groups": {"ana": "Ana's group"}}, "must not share"),
    ({"owner_people": {f"p{i}": "P" for i in range(1001)}}, "at most 1000"),
    ({"group_roles": {f"g{i}": f"r{i}" for i in range(501)}}, "at most 500"),
    ({"group_roles": {"Data Team": "r1"}}, "group's short name"),
    ({"group_roles": {"data": "bad role"}}, "IAM role name"),
    ({"group_roles": {"data": "r1", "ops": "r1"}}, "both use role r1"),
    ({"owner_directory": "ldap"}, "owner_directory"),
    ({"identity_store_id": "store-1"}, "identity_store_id"),
    ({"identity_center_region": "Mars"}, "identity_center_region"),
    ({"directory_refresh_hours": 0}, "directory_refresh_hours"),
    ({"console_start": ["tw", ""]}, "console_start"),
    ({"default_environment": "moon"}, "default_environment"),
    ({"default_sensitivity": "moon"}, "default_sensitivity"),
    ({"default_retention": "forever"}, "default_retention"),
    ({"default_retention": "999999"}, "default_retention"),
    ({"default_storage": "NOPE:5"}, "default_storage"),
]


@pytest.mark.parametrize("values, words", BAD_SETTINGS, ids=[str(i) for i in range(len(BAD_SETTINGS))])
def test_settings_refuse_in_plain_words(values, words):
    with pytest.raises(SettingsError, match=words.replace("{", r"\{").replace("}", r"\}").replace("(", r"\(")):
        from_dict(values)


def test_good_settings_pass():
    s = from_dict({"regions": ["eu-west-1", "*"], "default_retention": "45", "name_pattern": "{owner}-{account}-x"})
    assert s.default_region == "eu-west-1" and s.allows_region("ap-southeast-2") and not s.allows_region("Mars")


# ------------------------------------------------------------ names and the New bucket form

def test_name_problem_reserved_prefix_and_bad_text():
    assert "keeps for itself" in name_problem("xn--data-use1-a7f3", True)
    assert "keeps for itself" in name_problem("data-use1-a7f3-s3alias", True)
    assert "lowercase" in name_problem("Data-use1", True)
    assert name_problem("data-use1-a7f3", True) is None


@pytest.mark.parametrize("name, words", [
    ("ab", "3 to 63"), ("x" * 64, "3 to 63"), ("Data", "lowercase"), ("-data", "lowercase"), ("da--ta", "two hyphens"),
    ("xn--data", "two hyphens"), ("sthree-data", "keeps for itself"), ("data--ol-s3", "two hyphens"),
    ("data-x-s3alias", "keeps for itself")])
def test_chosen_name_problems(name, words):
    assert words in chosen_name_problem(name)


def test_chosen_name_fine():
    assert chosen_name_problem("team-data-2026") is None


def test_folder_name_too_long_is_refused():
    with pytest.raises(PlanRefused) as e:
        check_request(req(folders=("a" * 61,)), S)
    assert "longer than 60 characters" in str(e.value.problems)


def test_folder_listed_twice_is_refused():
    with pytest.raises(PlanRefused) as e:
        check_request(req(folders=("landing", "landing=30")), S)
    assert "listed twice" in str(e.value.problems)


@pytest.mark.parametrize("field, value", [("old_version_days", -1), ("upload_days", 99999), ("old_version_days", True)])
def test_keep_days_out_of_range(field, value):
    with pytest.raises(PlanRefused) as e:
        check_request(req(**{field: value}), S)
    assert field in e.value.problems and "whole number" in e.value.problems[field]


@pytest.mark.parametrize("account", ["12345", "abcdefghijkl", "1234567890123"])
def test_bad_account_number_is_refused(account):
    with pytest.raises(PlanRefused) as e:
        build_plan(req(), S, account, code="a7f3")
    assert e.value.problems == {"account_id": "must be 12 digits. Give the twelve-digit account number."}


def test_region_outside_the_list_and_scope_words():
    tight = from_dict({"regions": ["us-east-1"]})
    with pytest.raises(PlanRefused) as e:
        build_plan(req(region="eu-west-1"), tight, ACCOUNT, code="a7f3")
    assert "region" in e.value.problems
    with pytest.raises(PlanRefused) as e:
        build_plan(req(scope="team"), S, ACCOUNT, code="a7f3")
    assert "scope" in e.value.problems
    with pytest.raises(PlanRefused) as e:
        build_plan(req(scope="project", project=""), S, ACCOUNT, code="a7f3")
    assert "project" in e.value.problems
    with pytest.raises(PlanRefused):
        build_plan(req(), S, ACCOUNT, code="A7F3!")


# ------------------------------------------------------------ tags

def test_tag_rows_of_another_shape_are_refused():
    with pytest.raises(PlanRefused) as e:
        T.parse([42])
    assert "key and a value" in e.value.problems["tags"]
    with pytest.raises(PlanRefused):
        T.parse(42)
    assert T.parse({"key": "team", "value": None}) == [("team", "")]
    assert T.parse("env=dev, team") == [("env", "dev"), ("team", "")]


def test_required_tag_written_by_the_tool_has_no_row():
    s = from_dict({"required_tags": ["Owner", "Environment", "RetentionDays", "cost-centre"]})
    rows = T.tag_field(s)["rows"]
    by_key = {r["key"]: r for r in rows}
    assert "RetentionDays" not in by_key and by_key["cost-centre"]["locked"]
    assert by_key["Owner"]["from"] == "owner" and by_key["Environment"]["from"] == "environment"


# ------------------------------------------------------------ Settings > S3 form checks

@pytest.mark.parametrize("described, value, words", [
    ({"kind": "toggle"}, "yes", "on or off"),
    ({"kind": "toggle"}, True, None),
    ({"kind": "number"}, True, "a number"),
    ({"kind": "number"}, float("nan"), "a number"),
    ({"kind": "number", "min": 1}, 0, "at least 1"),
    ({"kind": "number", "max": 5}, 6, "at most 5"),
    ({"kind": "number", "min": 1, "max": 5}, 3, None),
    ({"kind": "choice", "choices": [{"value": "a"}]}, "b", "one of the choices"),
    ({"kind": "choice", "choices": [{"value": "a"}]}, "", None),
    ({"kind": "list"}, "x", "a list of at most"),
    ({"kind": "list"}, [" "], "plain words"),
    ({"kind": "list"}, ["a\x01"], "plain words"),
    ({"kind": "list", "choices": [{"value": "a"}]}, ["b"], "b is not one of the choices"),
    ({"kind": "list"}, ["a", "a"], "each item once"),
    ({"kind": "list"}, ["a", "b"], None),
    ({"kind": "text"}, 5, "plain words"),
    ({"kind": "text"}, "a\x02", "plain words"),
    ({"kind": "text", "max_length": 3}, "abcd", "at most 3 characters"),
    ({"kind": "text"}, "line one\nline two", None),
])
def test_settings_form_value_checks(described, value, words):
    got = CS._check(described, value)
    assert (got is None) if words is None else (words in got)


def F(key, kind, codec=""):
    return CS.Field(key, key, kind, codec=codec) if codec else CS.Field(key, key, kind)


def test_settings_form_values_read_back():
    assert CS.from_value(F("owner_directory", "toggle", "directory"), True, "") == "identity-center"
    assert CS.from_value(F("owner_directory", "toggle", "directory"), False, "") == ""
    role = F("group_role_data", "choice", "group_role")
    assert CS.from_value(role, " ", "") == "" and CS.from_value(role, CS.NO_ROLE, "") == ""
    assert CS.from_value(role, "DataEngineers", "") == "DataEngineers"
    with pytest.raises(ValueError, match="IAM role name"):
        CS.from_value(role, "bad role", "")
    pairs = F("retention_presets", "list", "pairs")
    assert CS.from_value(pairs, ["short = 30"], {}) == {"short": 30}
    for bad, words in ((["short"], "name = value"), (["a=1", "a=2"], "twice"), (["a=soon"], "whole number")):
        with pytest.raises(ValueError, match=words):
            CS.from_value(pairs, bad, {})
    assert CS.from_value(F("extra_tags", "list", "pairs"), ["team = data"], {"x": "y"}) == {"team": "data"}
    assert CS.from_value(F("size_limits", "list", "pairs"), ["lake = 5"], {"x": 1}) == {"lake": 5}
    assert CS.from_value(F("layouts", "list", "layouts"), ["lake = raw, clean,"], {}) == {"lake": ["raw", "clean"]}
    assert CS.from_value(F("regions", "list"), [" us-east-1 "], ()) == ("us-east-1",)
    assert CS.from_value(F("size_limit_gb", "number"), 5.0, 0) == 5
    with pytest.raises(ValueError, match="whole number"):
        CS.from_value(F("size_limit_gb", "number"), 5.5, 0)
    assert CS.from_value(F("menu_label", "text"), "  S3 ", "") == "S3"
    assert CS.from_value(F("group_grants", "toggle"), True, False) is True


# ------------------------------------------------------------ Settings > S3: groups, status lines, saving

class St:
    """A state folder in memory: only what console_settings reads and writes."""
    def __init__(self):
        self.d = {}

    def _read(self, name):
        return self.d.get(name)

    def _write(self, name, value):
        self.d[name] = value


GROUPS = {"data-engineers": "Data engineers (made up)", "finance": "Finance (made up)"}


def test_group_fields_skip_long_keys_and_keep_a_role_not_in_the_last_list():
    s = from_dict({"group_roles": {"data-engineers": "OldRole"}})
    lists = {"groups": {**GROUPS, "g" + "x" * 60: "Long (made up)"},
             "roles": {"roles": [{"name": "DataRole", "kind": "identity-center"}, "junk"]}}
    fields = {f.key: f for sec in CS.sections(s, lists) for f in sec.fields}
    assert not any(k.startswith("group_role_gx") for k in fields)
    de = fields["group_role_data_engineers"]
    assert {"value": "OldRole", "label": "OldRole (not in the account's last list)"} in de.extra["choices"]
    assert "OldRole" in de.help
    assert "No sign-in role yet" in fields["group_role_finance"].help


@pytest.mark.parametrize("settings, directory, roles, tone, words", [
    ({}, None, None, None, None),
    ({"group_grants": True}, None, None, "attention", "Owner list from Identity Center is off"),
    ({"group_grants": True, "owner_directory": "identity-center"}, {"groups": GROUPS}, {"error": "AccessDenied"},
     "attention", "could not be read"),
    ({"group_grants": True, "owner_directory": "identity-center"}, {}, None, "idle", "No groups"),
    ({"group_grants": True, "owner_directory": "identity-center", "group_roles": {"data-engineers": "A", "finance": "B"}},
     {"groups": GROUPS}, None, "ok", "Every group (2)"),
    ({"group_grants": True, "owner_directory": "identity-center"},
     {"groups": {f"g{i}": f"G{i}" for i in range(7)}}, None, "idle", "and 2 more"),
])
def test_groups_line(settings, directory, roles, tone, words):
    line = CS.groups_line(from_dict(settings), directory, roles)
    if tone is None:
        assert line is None
    else:
        assert line["tone"] == tone and words in line["line"]


def test_status_lines_for_the_owner_list_tags_and_regions():
    s = from_dict({"owner_directory": "identity-center", "regions": ["us-east-1", "*"]})
    lines = CS.status_lines(s, St(), sample=True, directory={"error": "could not read Identity Center", "why": "AWS was busy."})
    by = {line["label"]: line for line in lines}
    assert by["Owner list"]["tone"] == "attention" and "AWS was busy." in by["Owner list"]["line"]
    assert by["Tags"]["line"] == "Tags and environments are in Settings, Tags."
    assert "us-east-1" in by["Regions"]["line"] and "Where saved" not in by
    lines = CS.status_lines(s, St(), directory={"people": {"a": 1}, "groups": {}, "at": "2026-12-15T19:00:00Z"})
    by = {line["label"]: line for line in lines}
    assert by["Owner list"]["tone"] == "ok" and "1 person" in by["Owner list"]["line"] and "Where saved" in by
    by = {line["label"]: line for line in CS.status_lines(s, St(), directory={})}
    assert "Not read" in by["Owner list"]["line"]


def test_waiting_value_with_a_unit_is_shown_with_it():
    f = CS.Field("size_limit_gb", "Size limit", "number", extra={"unit": "GB"})
    assert CS._shown(f, 5) == "5 GB" and CS._shown(f, "") == "empty"
    assert CS._shown(CS.Field("regions", "Regions", "list"), ()) == "none"
    assert CS._shown(CS.Field("group_grants", "Group grants", "toggle"), True) == "on"


def test_save_refusals():
    s, st, who = S, St(), None
    sec = CS.sections(s)[0].key
    for body, words in (([], "Send a section"), ({"section": sec, "extra": 1}, "Send a section"),
                        ({"section": "nope", "values": {"a": 1}}, "No such settings section"),
                        ({"section": sec, "values": {}}, "Send the section's values"),
                        ({"section": sec, "values": "x"}, "Send the section's values"),
                        ({"section": sec, "values": {"a": 1}, "base": "stale"}, "Someone else saved")):
        with pytest.raises(CS.HttpError) as e:
            CS.save(s, st, body, who)
        assert words in str(e.value)


def test_answer_paths(tmp_path):
    s = from_dict({"state_dir": str(tmp_path)})
    st = St()
    with pytest.raises(CS.HttpError):
        CS.answer(s, st, "setting:regions", {"choice": "yes"})
    st.d[CS.WAITING_FILE] = {"regions": {"value": ["Mars-1"]}}
    with pytest.raises(PlanRefused) as e:
        CS.answer(s, st, "setting:regions", {"choice": "maybe"})
    assert e.value.problems == {"choice": "pick yes or no"}
    with pytest.raises(PlanRefused) as e:
        CS.answer(s, st, "setting:regions", {"choice": "yes"})
    assert "no longer fits the other settings" in e.value.problems["choice"]
    st.d[CS.WAITING_FILE] = {"regions": {"value": ["eu-west-1"]}}
    after, doc = CS.answer(s, st, "setting:regions", {"choice": "yes"})
    assert after.regions == ("eu-west-1",) and doc["status"] == "done" and st.d[CS.WAITING_FILE] == {}


# ------------------------------------------------------------ the console's own settings file

def test_a_broken_console_file_names_itself(tmp_path):
    from tidewater_s3.settings import CONSOLE_FILE, load_settings
    (tmp_path / CONSOLE_FILE).write_text("regions = [\n")
    with pytest.raises(SettingsError, match=CONSOLE_FILE):
        load_settings(environ={"TW_S3_STATE_DIR": str(tmp_path)})


def test_saved_values_that_break_the_rules_say_where_they_are(tmp_path):
    from tidewater_s3.settings import CONSOLE_FILE, load_settings, write_console_file
    write_console_file(str(tmp_path), {"regions": ["*"]})
    with pytest.raises(SettingsError, match=CONSOLE_FILE + r", line [0-9]+: regions .*\(a value saved from the console\)"):
        load_settings(environ={"TW_S3_STATE_DIR": str(tmp_path)})


def test_console_file_refuses_a_value_it_cannot_write():
    from tidewater_s3.settings import toml_text
    with pytest.raises(TypeError, match="cannot write NoneType"):
        toml_text({"menu_label": None})
