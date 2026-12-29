"""Shared tag rules (toolkit tags) in S3: the rules file wins over required_tags, allowed values are named by
their field, a change checks only what it changes, a broken file refuses, install starts the file (offline)."""

from __future__ import annotations

import json

from tidewater_s3 import tags as T
from tidewater_s3.settings import Settings

from test_tags import BASE, NEW, ask, bucket, make_sample, run, service_for, tagging  # noqa: F401
from test_b4 import fake_console  # noqa: F401  (fixture)

RULES = """
version = 1

[[tag]]
key = "Owner"
rule = "required"

[[tag]]
key = "Environment"
rule = "required"
values = ["dev", "prod"]

[[tag]]
key = "cost-center"
rule = "required"
values = ["cc-1", "cc-2"]

[[tag]]
key = "team"
rule = "suggested"
"""


def test_the_shared_file_wins_over_the_tools_own_settings(no_shared_tag_rules):
    s = Settings()
    assert T.required_keys(s) == ["Owner"] and T.quick_keys(s) == []
    no_shared_tag_rules.write_text(RULES)
    assert T.required_keys(s) == ["Owner", "Environment", "cost-center"] and T.quick_keys(s) == ["team"]
    assert T.missing_required({}, s) == ["cost-center"]          # Owner, Environment: written by the tool
    assert "Settings > Tags" in T.required_words(["cost-center"], s)


def test_new_form_rows_and_plan_follow_the_shared_rules(tmp_path, monkeypatch, no_shared_tag_rules):
    no_shared_tag_rules.write_text(RULES)
    sm = make_sample(tmp_path, monkeypatch)
    try:
        service = service_for(sm)
        form = ask(service, "GET", "/v1/forms/s3_bucket")[1]
        f = next(x for x in form["fields"] if x["key"] == "tags")
        assert {"key": "cost-center", "value": "", "locked": True, "choices": ["cc-1", "cc-2"]} in f["rows"]
        assert f["quick_keys"] == ["team"]
        status, doc = ask(service, "POST", "/v1/plan", {"type": "s3_bucket", "action": "create", "fields": NEW})
        assert status == 422 and doc["problems"]["tags"] == f["missing"] == "Pick a cost-center."     # it has a list
        status, doc = ask(service, "POST", "/v1/plan", {"type": "s3_bucket", "action": "create", "fields": {
            **NEW, "tags": "cost-center=cc-9"}})
        assert status == 422 and doc["problems"]["tags"] == '"cc-9" is not a value for cost-center. Pick one from the list.'
        status, doc = ask(service, "POST", "/v1/plan", {"type": "s3_bucket", "action": "create", "fields": {
            **NEW, "environment": "test", "tags": "cost-center=cc-1"}})
        assert status == 422 and "environment" in doc["problems"], doc
        status, doc = ask(service, "POST", "/v1/plan", {"type": "s3_bucket", "action": "create", "fields": {
            **NEW, "tags": "cost-center=cc-1"}})
        assert status == 200 and tagging(doc["plan"])["cost-center"] == "cc-1"
    finally:
        sm.close()


def test_a_change_checks_only_the_tags_it_changes(tmp_path, monkeypatch, no_shared_tag_rules):
    sm = make_sample(tmp_path, monkeypatch)
    try:
        service = service_for(sm)
        name = bucket(sm, "crm-prod")
        no_shared_tag_rules.write_text(RULES.replace('"cc-1", "cc-2"', '"cc-1", "cc-2", "cc-1001"'))
        status, doc = ask(service, "POST", "/v1/plan", {"type": "s3_bucket", "action": "change", "bucket": name,
                                                        "fields": {"tags": "cost-center=cc-7"}})
        assert status == 422 and "is not a value for cost-center" in doc["problems"]["tags"]
        status, doc = ask(service, "POST", "/v1/plan", {"type": "s3_bucket", "action": "change", "bucket": name,
                                                        "fields": {"tags": "team=blue"}})
        assert status == 200, doc
    finally:
        sm.close()


def test_a_broken_rules_file_refuses_in_plain_words(tmp_path, monkeypatch, no_shared_tag_rules):
    no_shared_tag_rules.write_text("[[tag]]\nkey = 'aws:x'\n")
    sm = make_sample(tmp_path, monkeypatch)
    try:
        service = service_for(sm)
        assert ask(service, "GET", "/v1/forms/s3_bucket")[0] == 200     # the form still draws
        status, doc = ask(service, "POST", "/v1/plan", {"type": "s3_bucket", "action": "create", "fields": NEW})
        assert status == 422 and "tag rules file" in doc["problems"]["tags"] and "kept by AWS" in doc["problems"]["tags"]
    finally:
        sm.close()
    code, out, err = run(BASE)
    assert code != 0 and "tag rules file" in out + err


def test_cli_new_values_and_missing_from_the_shared_file(no_shared_tag_rules):
    no_shared_tag_rules.write_text(RULES)
    code, out, err = run(BASE)
    assert code != 0 and "Pick a cost-center. Use --tag KEY=VALUE." in out + err
    code, out, err = run([*BASE, "--tag", "cost-center=cc-3"])
    assert code != 0 and "is not a value for cost-center" in out + err
    code, out, err = run([*BASE, "--tag", "cost-center=cc-2"])
    assert code == 0 and tagging(json.loads(out)["plan"])["cost-center"] == "cc-2"


def test_install_starts_the_rules_file_once(tmp_path, fake_console, no_shared_tag_rules):  # noqa: F811
    url, _ = fake_console
    settings = tmp_path / "s.toml"
    settings.write_text(f'token_file = "{tmp_path}/tok"\nserve_port = 21105\n')
    code, out, _ = run(["install", "--settings", str(settings), "--console-url", url])
    assert code == 0 and "would start" in out and not no_shared_tag_rules.exists()
    code, out, _ = run(["install", "--settings", str(settings), "--console-url", url, "--apply", "--json"])
    assert json.loads(out)["tag_rules"]["started"] is True
    assert 'key = "Owner"' in no_shared_tag_rules.read_text()
    no_shared_tag_rules.write_text(RULES)
    code, out, _ = run(["install", "--settings", str(settings), "--console-url", url, "--apply"])
    assert "left as it is" in out and no_shared_tag_rules.read_text() == RULES
