"""Settings file reader and Settings > S3 coverage.

Temp folders and made-up values only; no AWS calls. Covers: every setting left out keeps its default, every setting
given a value of the wrong kind is refused by name (file, console file and TW_S3_* variables), files that are
missing, empty, not TOML, not UTF-8 or a folder, the console's kept file damaged after the service started, and
damaged waiting changes.
"""

from __future__ import annotations

import json
import os
from dataclasses import fields, replace
from datetime import datetime, timezone
from pathlib import Path

import pytest
from tidewater_s3 import console_settings as CS
from tidewater_s3.sample import Sample
from tidewater_s3.settings import (CONSOLE_KEYS, MAX_RETENTION_DAYS, Settings, SettingsError, console_path, from_dict,
                                   load_settings, read_console_file, read_toml, toml_text, write_console_file)
from tidewater_s3.web import BucketsTool, S3Service, openapi_doc
from tidewater_toolkit.settings import kinds

NOW = datetime(2026, 12, 15, 19, 0, tzinfo=timezone.utc)
ARABIC_30 = chr(0x663) + chr(0x660)      # "30" in Arabic-Indic digits: str.isdigit() says yes
SUPER_2 = chr(0xB2)                      # superscript two: isdigit() says yes, int() refuses it
KINDS = kinds(Settings)
WRONG = {"str": [5, True, ["a"], {"a": "b"}, 1.5],
         "int": ["5", 1.5, True, ["1"], {"a": 1}],
         "bool": ["true", 1, ["x"], {"a": True}],
         "list": ["a", [1], [["a"]], {"a": "b"}, 3],
         "table": ["a", [1], 3, True]}
MESSAGE = {"str": "must be text", "int": "must be a whole number", "bool": "must be true or false",
           "list": "must be a list of text values", "table": "must be a table"}


@pytest.fixture
def clean_env(monkeypatch):
    for var in [v for v in os.environ if v.startswith(("TW_S3_", "BUCKETS_"))]:
        monkeypatch.delenv(var)


def _load(tmp_path: Path, text: str | bytes | None = None, environ: dict[str, str] | None = None) -> Settings:
    env = {"TW_S3_STATE_DIR": str(tmp_path / "state"), **(environ or {})}
    if text is None:
        return load_settings(None, environ=env)
    p = tmp_path / "settings.toml"
    p.write_bytes(text.encode() if isinstance(text, str) else text)
    return load_settings(p, environ=env)


# ------------------------------------------------------------ defaults and missing keys

def test_defaults_are_valid_and_every_setting_has_a_kind():
    assert from_dict({}) == Settings()
    assert set(KINDS) == {f.name for f in fields(Settings)}
    assert set(KINDS.values()) <= set(WRONG)


def test_no_file_and_an_empty_file_both_give_the_defaults(tmp_path, clean_env):
    want = replace(Settings(), state_dir=str(tmp_path / "state"))
    assert _load(tmp_path) == want
    assert _load(tmp_path, "") == want
    assert _load(tmp_path, "# only a comment\n") == want


@pytest.mark.parametrize("name", sorted(KINDS))
def test_each_setting_given_its_default_changes_nothing(name):
    assert from_dict({name: Settings().to_dict()[name]}) == Settings(), name


def test_a_file_naming_one_setting_keeps_the_rest_at_their_defaults(tmp_path, clean_env):
    s = _load(tmp_path, 'menu_label = "Buckets"\n[retention]\nold_version_days = 14\n')
    d, base = s.to_dict(), Settings().to_dict()
    assert {k for k in d if d[k] != base[k]} == {"menu_label", "old_version_days", "state_dir"}
    assert (s.menu_label, s.old_version_days) == ("Buckets", 14)


def test_the_settings_file_variable_is_read_and_a_path_given_wins(tmp_path, clean_env):
    a, b = tmp_path / "a.toml", tmp_path / "b.toml"
    a.write_text('menu_label = "From A"\n')
    b.write_text('menu_label = "From B"\n')
    env = {"TW_S3_SETTINGS": str(a), "TW_S3_STATE_DIR": str(tmp_path / "state")}
    assert load_settings(None, environ=env).menu_label == "From A"
    assert load_settings(b, environ=env).menu_label == "From B"


# ------------------------------------------------------------ wrong kinds

@pytest.mark.parametrize("name", sorted(KINDS))
def test_every_setting_of_the_wrong_kind_is_refused_by_name(name):
    for value in WRONG[KINDS[name]]:
        with pytest.raises(SettingsError) as e:
            from_dict({name: value})
        assert str(e.value).startswith(f"{name} {MESSAGE[KINDS[name]]}, like {name} = "), (name, value)


def test_an_unknown_setting_or_group_is_refused(tmp_path, clean_env):
    with pytest.raises(SettingsError, match="unknown setting 'menu_lable'"):
        _load(tmp_path, 'menu_lable = "S3"\n')
    with pytest.raises(SettingsError, match=r"unknown setting 'menu_lable' \(in \[names\]\)"):
        _load(tmp_path, '[names]\nmenu_lable = "S3"\n')


def test_toml_values_python_reads_as_other_types_are_refused(tmp_path, clean_env):
    for line, why in [("check_time = 02:30:00", "check_time must be text"),
                      ("serve_port = 21101.0", "serve_port must be a whole number"),
                      ("home_lead = 1", "home_lead must be true or false"),
                      ("regions = [1]", "regions must be a list of text values"),
                      ("kms_keys = []", "kms_keys must be a table")]:
        with pytest.raises(SettingsError, match=why):
            _load(tmp_path, line + "\n")


@pytest.mark.parametrize("table,value,why", [
    ("retention_presets", {"short": "30"}, "whole number of days"),
    ("retention_presets", {"short": True}, "whole number of days"),
    ("retention_presets", {"Short": 30}, "lowercase name"),
    ("layouts", {"lake": "raw"}, "list of folders"),
    ("layouts", {"lake": []}, "list of folders"),
    ("layouts", {"lake": [5]}, "is not a folder"),
    ("extra_tags", {"Team": 5}, "is not a valid tag"),
    ("extra_tags", {"Team": "a\nb"}, "at most 256"),
    ("extra_tags", {"Team": "x" * 257}, "at most 256"),
    ("size_limits", {"my-bucket": "10"}, "whole GB"),
    ("size_limits", {"my-bucket": 0}, "whole GB"),
    ("kms_keys", {"us-east-1": 5}, "KMS key or alias ARNs"),
    ("access_log_buckets", {"us-east-1": ["logs"]}, "not a bucket name"),
    ("org_accounts", {"lab": 123456789012}, "twelve-digit"),
    ("owner_people", {"ana": 5}, "plain text"),
    ("group_roles", {"data": 5}, "IAM role name"),
    ("transition_presets", {"cold": 5}, "CLASS:DAYS"),
])
def test_a_table_entry_of_the_wrong_kind_is_refused(table, value, why):
    with pytest.raises(SettingsError, match=why):
        from_dict({table: value})


def test_environment_overrides_of_the_wrong_kind_name_the_variable(tmp_path, clean_env):
    for var, value, why in [("TW_S3_SERVE_PORT", "abc", "TW_S3_SERVE_PORT must be a whole number"),
                            ("TW_S3_HOME_LEAD", "maybe", "TW_S3_HOME_LEAD must be true or false"),
                            ("TW_S3_KMS_KEYS", "{bad", "TW_S3_KMS_KEYS must be a JSON object"),
                            ("TW_S3_KMS_KEYS", "[1]", "TW_S3_KMS_KEYS must be a JSON object, like .*; it is a list")]:
        with pytest.raises(SettingsError, match=why):
            _load(tmp_path, environ={var: value})
    s = _load(tmp_path, 'menu_label = "File"\n', {"TW_S3_MENU_LABEL": "Env", "TW_S3_REGIONS": "eu-west-1, *,",
                                                  "TW_S3_HOME_LEAD": "no"})
    assert (s.menu_label, s.regions, s.home_lead) == ("Env", ("eu-west-1", "*"), False)


# ------------------------------------------------------------ values the reader now refuses (fixed by this job)

@pytest.mark.parametrize("values,why", [
    ({"max_retention_days": 10 ** 30}, f"at most {MAX_RETENTION_DAYS}"),
    ({"max_retention_days": MAX_RETENTION_DAYS + 1}, f"at most {MAX_RETENTION_DAYS}"),
    ({"environments": ["dev", "dev"]}, "environments must list each choice once"),
    ({"sensitivities": ["public", "internal", "internal", "confidential", "restricted"]}, "each choice once"),
    ({"menu_label": "S\n3"}, "on one line"),
    ({"menu_label": "S3\x00"}, "on one line"),
    ({"menu_label": "S3\x7f"}, "on one line"),
    ({"serve_host": ""}, "serve_host must be a host name"),
    ({"serve_host": "127.0.0.1 "}, "serve_host must be a host name"),
    ({"state_dir": ""}, "state_dir must name a path"),
    ({"state_dir": "  "}, "state_dir must name a path"),
    ({"token_file": ""}, "token_file must name a path"),
    ({"default_retention": ARABIC_30}, "default_retention must be"),
    ({"default_retention": SUPER_2}, "default_retention must be"),
    ({"default_retention": " 30 "}, "default_retention must be"),
    ({"default_retention": "+30"}, "default_retention must be"),
])
def test_values_that_would_break_later_are_refused_when_settings_load(values, why):
    with pytest.raises(SettingsError, match=why):
        from_dict(values)


def test_edges_still_accepted():
    s = from_dict({"max_retention_days": MAX_RETENTION_DAYS, "default_retention": "36500", "menu_label": "S3 <b>",
                   "extra_tags": {"Team": "", "Area": "Donn" + chr(0xE9) + "es/Ops = 1+2 @ x_y.z:w-"},
                   "serve_host": "::1"})
    assert s.default_retention == "36500" and s.extra_tags["Area"].startswith("Donn")
    assert from_dict({"extra_tags": {"Team": "x" * 256}}).extra_tags["Team"] == "x" * 256
    assert from_dict({"default_retention": "30"}).default_retention == "30"


# ------------------------------------------------------------ damaged files

@pytest.mark.parametrize("content,why", [
    (b"\xff\xfe menu", "not UTF-8 text"),
    (b"regions = [\"us-east-1\"", "not valid TOML"),
    (b"menu_label = ", "not valid TOML"),
])
def test_a_damaged_settings_file_is_a_plain_settings_error(tmp_path, content, why, clean_env):
    with pytest.raises(SettingsError, match=why):
        _load(tmp_path, content)


def test_a_settings_path_that_is_a_folder_missing_or_unreadable(tmp_path, clean_env):
    with pytest.raises(SettingsError, match="is a folder, not a file"):
        load_settings(tmp_path, environ={"TW_S3_STATE_DIR": str(tmp_path)})
    with pytest.raises(SettingsError, match="settings file not found"):
        load_settings(tmp_path / "nope.toml", environ={"TW_S3_STATE_DIR": str(tmp_path)})
    p = tmp_path / "locked.toml"
    p.write_text('menu_label = "x"\n')
    p.chmod(0)
    try:
        if os.access(p, os.R_OK):
            pytest.skip("running as a user that reads every file")
        with pytest.raises(SettingsError, match="cannot be read"):
            read_toml(p)
    finally:
        p.chmod(0o600)


def test_a_damaged_console_file_names_itself_when_settings_load(tmp_path, clean_env):
    state = tmp_path / "state"
    state.mkdir()
    cf = console_path(str(state))
    for content, why in [(b"\xff\xfe", "not UTF-8"), (b"regions = [", "not valid TOML"),
                         (b"regions = 5", "regions must be a list of text values")]:
        cf.write_bytes(content)
        with pytest.raises(SettingsError) as e:
            _load(tmp_path)
        assert why in str(e.value)
    cf.unlink()
    cf.mkdir()
    with pytest.raises(SettingsError, match="is a folder"):
        _load(tmp_path)


def test_console_file_keys_it_may_not_hold_are_ignored_and_its_rules_still_apply(tmp_path, clean_env):
    state = tmp_path / "state"
    state.mkdir()
    console_path(str(state)).write_text('state_dir = "/elsewhere"\nrole_arn = "x"\nnot_a_setting = 1\n'
                                        'menu_label = "Kept"\n')
    s = _load(tmp_path)
    assert (s.menu_label, s.role_arn, s.state_dir) == ("Kept", "", str(state))
    console_path(str(state)).write_text("size_warn_percent = 500\n")
    with pytest.raises(SettingsError, match=r"console-settings\.toml, line 1: size_warn_percent must be 1 to 100 \(a value saved from the console\)"):
        _load(tmp_path)


def test_toml_text_round_trips_what_the_console_keeps_and_refuses_other_types(tmp_path):
    values = {"menu_label": 'Quote " and \\ back', "home_lead": False, "size_warn_percent": 80,
              "environments": ["dev", "prod"], "retention_presets": {"short": 30, "two words": 2},
              "extra_tags": {"Team": "Data"}, "role_arn": "dropped"}
    write_console_file(str(tmp_path), values)
    assert read_console_file(str(tmp_path)) == {k: v for k, v in values.items() if k in CONSOLE_KEYS}
    with pytest.raises(TypeError):
        toml_text({"x": None})


# ------------------------------------------------------------ Settings > S3 with damaged kept files

@pytest.fixture
def svc(tmp_path, monkeypatch, clean_env):
    import boto3

    def no_session(*a, **k):
        raise AssertionError("made a boto3 session")
    monkeypatch.setattr(boto3, "Session", no_session)
    monkeypatch.setattr(boto3, "client", no_session)
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path / "state")
    tool = BucketsTool(sm.settings, sm.aws, sm.state, clock=lambda: NOW.timestamp())
    tool.timer_dir = tmp_path / "no-timers"
    service = S3Service(tool, open=True, tool_id=sm.settings.plugin_id, openapi_doc=openapi_doc())

    def call(method: str, path: str, body: dict | None = None, expect: int = 200):
        status, doc = service.handle(method, path, {}, json.dumps(body).encode() if body is not None else b"")
        assert status == expect, (path, status, doc)
        return doc
    call.sample, call.tool = sm, tool
    yield call
    sm.close()


@pytest.mark.parametrize("waiting", [
    {"extra_tags": "x"}, {"extra_tags": {}}, {"extra_tags": {"value": 5}}, {"kms_everywhere": {"value": "yes"}},
    {"old_version_days": {"value": [1]}}, {"cost_tags": {"value": "Owner"}}, {"role_arn": {"value": "x"}},
    ["x"], "text", {"old_version_days": {"value": True}},
])
def test_a_damaged_waiting_change_is_left_out_not_a_crash(svc, waiting):
    svc.sample.state._write(CS.WAITING_FILE, waiting)
    assert svc("GET", "/v1/settings")["waiting"] == {}
    assert not [i for i in svc("GET", "/v1/needs")["items"] if i["id"].startswith("setting:")]
    key = next(iter(waiting)) if isinstance(waiting, dict) else "x"
    svc("POST", f"/v1/needs/setting:{key}/answer", {"choice": "yes"}, expect=404)
    assert svc("PUT", "/v1/settings", {"section": "metrics", "values": {"size_warn_percent": 80}})["message"] == "Saved."


def test_good_waiting_changes_beside_a_damaged_one_still_show_and_apply(svc):
    svc.sample.state._write(CS.WAITING_FILE, {"extra_tags": "x", "old_version_days": {"value": 14, "by": "Sam"}})
    assert svc("GET", "/v1/settings")["waiting"] == {"old_version_days": "Waiting for your yes in Needs you: 14 days."}
    assert svc("POST", "/v1/needs/setting:old_version_days/answer", {"choice": "yes"})["status"] == "done"
    assert svc.tool.s.old_version_days == 14


@pytest.mark.parametrize("content,why", [
    (b"\xff\xfe", "not UTF-8"),
    (b"regions = [", "not valid TOML"),
    (b"size_warn_percent = 'x'", "size_warn_percent must be a whole number"),
])
def test_a_console_file_damaged_after_start_is_not_written_over(svc, content, why):
    p = console_path(svc.tool.s.state_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(content)
    doc = svc("PUT", "/v1/settings", {"section": "metrics", "values": {"size_warn_percent": 80}}, expect=409)
    assert why in doc["message"] and "Nothing was saved" in doc["message"]
    assert p.read_bytes() == content and svc.tool.s.size_warn_percent != 80
    svc("PUT", "/v1/settings", {"section": "recipe", "values": {"old_version_days": 14}})
    doc = svc("POST", "/v1/needs/setting:old_version_days/answer", {"choice": "yes"}, expect=409)
    assert "Nothing was saved" in doc["message"] and p.read_bytes() == content
    assert svc("GET", "/v1/settings")["waiting"], "the change still waits for when the file is put right"
    p.unlink()
    assert svc("POST", "/v1/needs/setting:old_version_days/answer", {"choice": "yes"})["status"] == "done"


@pytest.mark.parametrize("days", [SUPER_2, ARABIC_30, "-5", "3.5", "1e3"])
def test_retention_preset_days_must_be_plain_digits(svc, days):
    doc = svc("PUT", "/v1/settings", {"section": "recipe", "values": {"retention_presets": [f"short = {days}"]}},
              expect=422)
    assert doc["problems"]["retention_presets"] == "short: a whole number of days"


def test_text_fields_refuse_what_the_settings_refuse(svc):
    doc = svc("PUT", "/v1/settings", {"section": "defaults", "values": {"default_retention": ARABIC_30}}, expect=422)
    assert "number of days" in doc["problems"]["default_retention"]
    doc = svc("PUT", "/v1/settings", {"section": "console", "values": {"menu_label": "S\n3"}}, expect=422)
    assert "one line" in doc["problems"]["menu_label"]
    svc("PUT", "/v1/settings", {"section": "defaults", "values": {"default_retention": " 30 "}})
    assert svc.tool.s.default_retention == "30", "the form's spaces are trimmed"
    doc = svc("PUT", "/v1/settings", {"section": "recipe", "values": {"max_retention_days": 36501}}, expect=422)
    assert doc["problems"] == {"max_retention_days": "give at most 36500"}
    svc("PUT", "/v1/settings", {"section": "recipe", "values": {"max_retention_days": 36500}})
    assert svc.tool.s.max_retention_days == 36500


@pytest.mark.parametrize("section,key,value,why", [
    ("metrics", "size_warn_percent", "80", "give a number"),
    ("metrics", "size_warn_percent", True, "give a number"),
    ("metrics", "size_warn_percent", 80.5, "give a whole number"),
    ("console", "home_lead", "yes", "pick on or off"),
    ("console", "menu_label", 5, "give plain words"),
    ("console", "menu_label", "x" * 25, "shorten it to at most 24 characters"),
    ("naming", "reserved_names", "dev", "give a list of at most 100"),
    ("naming", "reserved_names", ["dev", "dev"], "give each item once"),
    ("naming", "reserved_names", ["dev", 5], "give each item as plain words, at most 200 characters"),
    ("naming", "reserved_names", ["dev", " "], "give each item as plain words, at most 200 characters"),
    ("defaults", "default_environment", "secret", "pick one of the choices"),
    ("defaults", "default_environment", "nope", "pick one of the choices"),
])
def test_console_values_of_the_wrong_kind_are_refused_per_field(svc, section, key, value, why):
    doc = svc("PUT", "/v1/settings", {"section": section, "values": {key: value}}, expect=422)
    assert doc["problems"][key] == why


def test_the_page_says_when_the_timer_runs_at_another_time(svc, tmp_path):
    folder = tmp_path / "timers"
    folder.mkdir()
    (folder / f"{svc.tool.s.plugin_id}-check.timer").write_text("[Timer]\nOnCalendar=*-*-* 04:15:00\n")
    lines = {x["label"]: x for x in CS.status_lines(svc.tool.s, svc.sample.state, timer_dir=folder)}
    assert "still starts the check at 04:15, not 02:30" in lines["Nightly check"]["line"]


def test_a_settings_file_breaking_a_rule_is_named_without_the_console_file(tmp_path, clean_env):
    with pytest.raises(SettingsError) as e:
        _load(tmp_path, "size_warn_percent = 0\n")
    assert str(e.value).endswith("settings.toml, line 1: size_warn_percent must be 1 to 100")
    assert "console" not in str(e.value).replace(str(tmp_path), "")     # the folder's own name may say it
