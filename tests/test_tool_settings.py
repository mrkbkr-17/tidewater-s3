"""Settings > S3 in the console (contract v1 section 5, "Settings"). Offline,
made-up names only: the sample account, a temporary state folder, no AWS."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone

import pytest
from tidewater_s3 import console_settings as CS
from tidewater_s3 import owners as O
from tidewater_s3.directory import fingerprint, read_identity_center
from tidewater_s3.sample import Sample
from tidewater_s3.settings import (CONSOLE_KEYS, Settings, console_path, from_dict, load_settings, read_console_file,
                                   write_console_file)
from tidewater_s3.setup import allowed_actions
from tidewater_s3.state import State
from tidewater_s3.web import BucketsTool, S3Service, openapi_doc
from tidewater_toolkit.serve import Person

NOW = datetime(2026, 12, 15, 19, 0, tzinfo=timezone.utc)
SAM = Person("sam-rivera", "Sam Rivera", ("admin",))
KEY = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")


@pytest.fixture
def sample(tmp_path, monkeypatch):
    import boto3

    def no_session(*a, **k):
        raise AssertionError("made a boto3 session")
    monkeypatch.setattr(boto3, "Session", no_session)
    monkeypatch.setattr(boto3, "client", no_session)
    for var in [v for v in __import__("os").environ if v.startswith(("TW_S3_", "BUCKETS_"))]:
        monkeypatch.delenv(var)
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path / "state")
    yield sm
    sm.close()


@pytest.fixture
def tool(sample, tmp_path):
    t = BucketsTool(sample.settings, sample.aws, sample.state, clock=lambda: NOW.timestamp())
    t.timer_dir = tmp_path / "no-timers"
    return t


@pytest.fixture
def svc(tool, sample):
    service = S3Service(tool, open=True, tool_id=sample.settings.plugin_id, openapi_doc=openapi_doc())

    def call(method: str, path: str, body: dict | None = None, expect: int = 200):
        status, doc = service.handle(method, path, {}, json.dumps(body).encode() if body is not None else b"")
        assert status == expect, (path, status, doc)
        return doc
    return call


# ------------------------------------------------------------ the description

def test_manifest_describes_the_settings_within_the_contract(tool):
    d = tool.manifest(names=True)["settings"]
    assert 0 < len(d["sections"]) <= 12 and len(d.get("line", "")) <= 200
    keys = [f["key"] for s in d["sections"] for f in s["fields"]]
    assert len(keys) == len(set(keys)) <= 120, "field keys are unique across sections"
    groups = {k for k in keys if k.startswith("group_role_")}   # each group's sign-in role: one setting, group_roles
    assert groups and "group_roles" in CONSOLE_KEYS
    assert set(keys) - groups <= CONSOLE_KEYS, "every field is a setting the console file may hold"
    for s in d["sections"]:
        assert KEY.fullmatch(s["key"]) and 0 < len(s["label"]) <= 40 and len(s.get("line", "")) <= 200
        assert 0 < len(s["fields"]) <= 40
        for f in s["fields"]:
            assert KEY.fullmatch(f["key"]) and 0 < len(f["label"]) <= 60
            assert f["kind"] in ("text", "choice", "toggle", "list", "number")
            assert len(f.get("help", "")) <= 300 and len(f.get("unit", "")) <= 20 and len(f.get("placeholder", "")) <= 80
            if f["kind"] == "choice":
                assert f["choices"]
            if "default" in f:
                assert CS._check(f, f["default"]) is None, f["key"]
    labels = [s["label"] for s in d["sections"]]
    assert labels == ["Owner list", "Groups", "Regions", "Bucket names", "New bucket defaults", "Rules for every bucket",
                      "Nightly check", "In the console", "Numbers and costs"]
    aws = {f["key"] for s in d["sections"] for f in s["fields"] if f.get("needs_aws")}
    assert aws == {"cost_tags", "kms_everywhere", "old_version_days",
                   "unfinished_upload_days"}
    # The console's usual line under "Asks you first" says Tidewater still asks before it changes each bucket: true
    # of the five recipe settings (each bucket's own repair plan asks), not of cost allocation tags (billing).
    own = {f["key"]: f["asks_line"] for s in d["sections"] for f in s["fields"] if "asks_line" in f}
    assert list(own) == ["cost_tags"] and len(own["cost_tags"]) <= 300 and "billing" in own["cost_tags"]


def test_get_answers_every_value_with_status_lines(svc, sample):
    doc = svc("GET", "/v1/settings")
    assert doc["values"]["owner_directory"] is True          # sample mode turns the directory list on
    assert doc["values"]["regions"] == ["us-east-1", "eu-west-1"]
    assert doc["values"]["retention_presets"] == ["short = 30", "standard = 365", "long = 2555"]
    assert isinstance(doc["base"], str) and doc["waiting"] == {}
    role = doc["status"][0]
    assert role["label"] == "Tool's role" and role["tone"] == "attention" and "add 2 permissions" in role["line"]
    assert "access-analyzer:ListFindings" in role["details"] and " UTC)" in role["line"]
    owners = next(x for x in doc["status"] if x["label"] == "Owner list")
    assert owners["line"].startswith("6 people and 3 groups from Identity Center")
    assert all(set(s) <= {"label", "tone", "line", "details"} for s in doc["status"]) and len(doc["status"]) <= 8
    assert not any(s["label"] == "Where saved" for s in doc["status"]), "sample mode names no folder"


# ------------------------------------------------------------ saving

def test_saving_a_section_keeps_it_in_the_console_file(svc, tool, sample):
    base = svc("GET", "/v1/settings")["base"]
    doc = svc("PUT", "/v1/settings", {"section": "metrics", "base": base,
                                      "values": {"request_metrics_offer": False, "size_warn_percent": 80}})
    assert doc["message"] == "Saved." and doc["values"]["request_metrics_offer"] is False
    assert tool.s.size_warn_percent == 80
    assert read_console_file(sample.settings.state_dir) == {"request_metrics_offer": False, "size_warn_percent": 80}
    assert oct(console_path(sample.settings.state_dir).stat().st_mode & 0o777) == "0o600"
    # The same base again: someone saved since, so 409.
    svc("PUT", "/v1/settings", {"section": "metrics", "base": base, "values": {"size_warn_percent": 70}}, expect=409)


def test_console_file_sits_between_the_settings_file_and_the_environment(tmp_path):
    state = tmp_path / "state"
    f = tmp_path / "settings.toml"
    f.write_text(f'state_dir = "{state}"\nsize_warn_percent = 50\nstale_check_hours = 40\nregions = ["eu-west-1"]\n')
    write_console_file(str(state), {"size_warn_percent": 75, "regions": ["us-east-1", "*"], "role_arn": "ignored",
                                    "layouts": {"lake": ["landing=30", "raw"]}, "owner_people": {"ana-ruiz": "Ana Ruiz"}})
    s = load_settings(str(f), environ={})
    assert (s.size_warn_percent, s.regions, s.stale_check_hours) == (75, ("us-east-1", "*"), 40)
    assert s.layouts == {"lake": ["landing=30", "raw"]} and s.owner_people == {"ana-ruiz": "Ana Ruiz"}
    assert s.role_arn == "", "only the console's keys are read from its file"
    s = load_settings(str(f), environ={"TW_S3_SIZE_WARN_PERCENT": "60"})
    assert s.size_warn_percent == 60


def test_a_setting_set_by_the_environment_is_refused_on_its_field(tool, monkeypatch):
    monkeypatch.setenv("TW_S3_STALE_CHECK_HOURS", "48")
    with pytest.raises(CS.PlanRefused) as e:
        tool.save_settings({"section": "check", "values": {"stale_check_hours": 30}}, SAM)
    assert "TW_S3_STALE_CHECK_HOURS" in e.value.problems["stale_check_hours"]


def test_values_are_checked_by_kind_then_by_the_tools_own_rules(svc):
    doc = svc("PUT", "/v1/settings", {"section": "metrics", "values": {"size_warn_percent": 120}}, expect=422)
    assert doc["problems"] == {"size_warn_percent": "give at most 100"}
    doc = svc("PUT", "/v1/settings", {"section": "metrics", "values": {"stats_refresh_hours": 1, "region": "x"}},
              expect=422)
    assert doc["problems"] == {"region": "not a setting of this section; reload Settings > S3 and save again"}
    doc = svc("PUT", "/v1/settings", {"section": "naming", "values": {"name_pattern": "{scope}-{environment}"}},
              expect=422)
    assert doc["problems"]["name_pattern"].startswith("name pattern must contain {code}")
    doc = svc("PUT", "/v1/settings", {"section": "recipe", "values": {"retention_presets": ["short 30"]}}, expect=422)
    assert "name = value" in doc["problems"]["retention_presets"]
    doc = svc("PUT", "/v1/settings", {"section": "defaults", "values": {"default_retention": "forever"}}, expect=422)
    assert "preset" in doc["problems"]["default_retention"]
    svc("PUT", "/v1/settings", {"section": "nope", "values": {"x": 1}}, expect=422)


def test_only_an_admin_may_save(tool):
    from tidewater_s3.web import SignedPerson
    from tidewater_toolkit.serve import HttpError
    with pytest.raises(HttpError) as e:
        tool.save_settings({"section": "metrics", "values": {"size_warn_percent": 80}}, SignedPerson("jo", "Jo", ("editor",), "editor"))
    assert e.value.status == 403
    tool.save_settings({"section": "metrics", "values": {"size_warn_percent": 80}}, SignedPerson("sam-rivera", "Sam Rivera", ("admin",), "admin"))


# ------------------------------------------------------------ settings that change AWS wait for a yes

def test_a_needs_aws_setting_waits_for_a_yes_in_needs_you(svc, tool, sample):
    doc = svc("PUT", "/v1/settings", {"section": "recipe", "values": {"old_version_days": 14, "min_retention_days": 2}})
    assert "until you say yes" in doc["message"]
    assert doc["values"]["old_version_days"] == 7 and doc["values"]["min_retention_days"] == 2
    assert doc["waiting"] == {"old_version_days": "Waiting for your yes in Needs you: 14 days."}
    assert read_console_file(sample.settings.state_dir) == {"min_retention_days": 2}, "nothing waiting is saved"
    items = [i for i in svc("GET", "/v1/needs")["items"] if i["id"] == "setting:old_version_days"]
    assert len(items) == 1 and items[0]["choices"][0]["key"] == "yes"
    assert "repair plan" in items[0]["why"] and "by Sam" not in items[0]["why"]
    done = svc("POST", "/v1/needs/setting:old_version_days/answer", {"choice": "yes"})
    assert done["status"] == "done" and tool.s.old_version_days == 14
    assert read_console_file(sample.settings.state_dir)["old_version_days"] == 14
    assert svc("GET", "/v1/settings")["waiting"] == {}
    assert not [i for i in svc("GET", "/v1/needs")["items"] if i["id"].startswith("setting:")]


def test_no_drops_the_waiting_change_and_sending_it_back_drops_it_too(svc, tool):
    svc("PUT", "/v1/settings", {"section": "metrics", "values": {"cost_tags": ["Owner", "Project", "CostCenter"]}})
    item = next(i for i in svc("GET", "/v1/needs")["items"] if i["id"] == "setting:cost_tags")
    assert "tw-s3 setup --cost-tags" in item["why"]
    assert svc("POST", "/v1/needs/setting:cost_tags/answer", {"choice": "no"})["status"] == "dropped"
    assert tool.s.cost_tags == ("Owner", "Project")
    svc("PUT", "/v1/settings", {"section": "recipe", "values": {"kms_everywhere": True}})
    assert "kms_everywhere" in svc("GET", "/v1/settings")["waiting"]
    svc("PUT", "/v1/settings", {"section": "recipe", "values": {"kms_everywhere": False}})
    assert svc("GET", "/v1/settings")["waiting"] == {}
    svc("POST", "/v1/needs/setting:kms_everywhere/answer", {"choice": "yes"}, expect=404)


# ------------------------------------------------------------ what the settings change

def test_new_bucket_defaults_come_from_the_settings(svc):
    svc("PUT", "/v1/settings", {"section": "defaults", "values": {
        "default_environment": "qa", "default_retention": "long"}})
    form = svc("GET", "/v1/forms/s3_bucket")
    got = {f["key"]: f.get("default") for f in form["fields"]}
    assert (got["environment"], got["retention"]) == ("qa", "long")


def test_request_metrics_not_offered_when_turned_off(svc, sample):
    name = next(n for n in sample.aws.world.buckets if n.startswith("models-"))
    keys = lambda: {a["key"] for a in svc("GET", f"/v1/pages/buckets/{name}")["actions"]}  # noqa: E731
    assert "metrics-on" in keys()
    svc("PUT", "/v1/settings", {"section": "metrics", "values": {"request_metrics_offer": False}})
    assert "metrics-on" not in keys()
    doc = svc("POST", "/v1/plan", {"type": "s3_bucket", "action": "metrics", "bucket": name, "on": True}, expect=422)
    assert "Settings > S3" in doc["problems"]["on"]


def test_lead_card_and_menu_name_follow_the_settings(svc):
    svc("PUT", "/v1/settings", {"section": "console", "values": {"home_lead": False, "menu_label": "Buckets"}})
    m = svc("GET", "/v1/plugin.json")
    assert "home" not in m and m["section"] == {"label": "Buckets", "group": "AWS"}


# ------------------------------------------------------------ status lines

def test_role_line_words():
    assert CS.role_line(None)["tone"] == "idle"
    ok = CS.role_line({"at": "t", "exists": True, "adds": [], "drops": []})
    assert ok["tone"] == "ok"
    behind = CS.role_line({"at": "t", "exists": True, "adds": ["a:B"], "drops": ["kms:Decrypt"]})
    assert behind["line"].startswith("The tool's role in AWS is not up to date. Setup would add 1 permission and")
    assert "takes away kms:Decrypt" in behind["details"]
    assert CS.role_line({"at": "t", "exists": False})["tone"] == "broken"


def test_allowed_actions_reads_allow_statements_only():
    doc = {"Statement": [{"Effect": "Allow", "Action": "s3:GetBucketTagging"},
                         {"Effect": "Allow", "Action": ["kms:Decrypt", "sso:ListInstances"]},
                         {"Effect": "Deny", "Action": ["s3:GetObject"]}]}
    assert allowed_actions(doc) == {"s3:GetBucketTagging", "kms:Decrypt", "sso:ListInstances"}
    assert allowed_actions(json.dumps(doc)) == allowed_actions(doc)


def test_timer_line_when_the_timer_runs_at_another_time(tmp_path):
    s = from_dict({"check_time": "03:15"})
    assert CS.timer_line(s, tmp_path) is None
    (tmp_path / f"{s.plugin_id}-check.timer").write_text("[Timer]\nOnCalendar=*-*-* 02:30:00\n")
    assert "still starts the check at 02:30, not 03:15" in CS.timer_line(s, tmp_path)["line"]
    s = from_dict({"check_time": "02:30"})
    assert CS.timer_line(s, tmp_path) is None


def test_role_check_saved_by_setup_shows_on_the_page(tool, tmp_path):
    CS.save_role_check(tool.state, "tidewater-buckets", True, [], ["kms:Decrypt"])
    role = tool.settings_doc()["status"][0]
    assert role["tone"] == "attention" and "Setup would take away 1 added by hand" in role["line"]


# ------------------------------------------------------------ the Owner list: you once

class _Pages:
    def __init__(self, pages):
        self.pages = pages

    def paginate(self, **kw):
        return self.pages


class _Ids:
    def __init__(self, users, groups):
        self.users, self.groups = users, groups

    def get_paginator(self, name):
        return _Pages([{"Users": self.users}] if name == "list_users" else [{"Groups": self.groups}])


def test_signed_in_person_is_merged_with_their_directory_entry():
    users = [{"UserId": "u-1", "UserName": "pat.example", "DisplayName": "Patricia Example",
              "Emails": [{"Value": "pat@example.com"}]},
             {"UserId": "u-2", "UserName": "lee", "DisplayName": "Lee Sample"}]
    doc = read_identity_center(lambda service: _Ids(users, [{"DisplayName": "Data team"}]), "d-0000000000")
    assert "pat@example.com" not in json.dumps(doc) and "u-1" not in json.dumps(doc), "only fingerprints are kept"
    assert [p["tag"] for p in doc["people"] if fingerprint("PAT@example.com") in p["keys"]] == ["pat-example"]
    rows = O.known_owners(Settings(), None, "Pat", "pat@example.com", directory=doc)
    mine = [r for r in rows if r["you"]]
    assert len(mine) == 1 and mine[0]["value"] == "pat-example" and mine[0]["label"] == "Patricia Example (pat.example, you) · person"
    assert not any(r["value"] == "pat" for r in rows), "no second row for the sign-in's short name"
    # Without a match, the name still finds the row, else the person is added.
    rows = O.known_owners(Settings(), None, "Lee Sample", "someone-else", directory=doc)
    assert [r["value"] for r in rows if r["you"]] == ["lee"]


def test_sample_owner_list_shows_the_signed_in_person_once(tool):
    form = tool.form("s3_bucket", {}, SAM)
    owner = next(f for f in form["fields"] if f["key"] == "owner")
    mine = [c for c in owner["choices"] if "you)" in c["label"]]
    assert [c["value"] for c in mine] == ["sam-rivera"] and owner["default"] == "sam-rivera"
    assert mine[0]["label"].startswith("Samantha Rivera (sam-rivera, you) · person")
    assert not any(c["value"] == "samantha-rivera" for c in owner["choices"])


def test_console_file_round_trips_every_kind(tmp_path):
    values = {"home_lead": False, "regions": ["us-east-1"], "size_limit_gb": 0, "name_pattern": 'a"b',
              "retention_presets": {"short": 30}, "extra_tags": {"Cost Center": "42"}}
    write_console_file(str(tmp_path), values)
    assert read_console_file(str(tmp_path)) == values
    assert State(tmp_path)._read("console-settings.toml") is None   # TOML, not JSON
