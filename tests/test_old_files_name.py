"""A plan that has S3 start to delete current files, or delete them sooner, is made only with the bucket's name typed back: a
shorter retention, a folder's own days, a rule put back. On the page, in the command and by the service, whatever the plan is
called. One that keeps them longer, or deletes none, asks nothing. Sample mode only: the made-up account, no AWS calls."""

from __future__ import annotations

import copy
import json

import pytest
from tidewater_s3.apply import apply_plan, needs_name
from tidewater_s3.plan import Plan
from tidewater_s3.removals import files_sooner

from test_button_names import BUCKET
from test_cli_output_coverage import no_aws, run, sample  # noqa: F401  (fixtures)
from test_old_versions_name import config, planned, refused_then_made, tool  # noqa: F401  (tool is a fixture)

FILES = "expire-objects"
SOONER = [
    {"retention": "7"},
    {"add_folders": ["tmp=3"]},
    {"retention": "never", "add_folders": ["tmp=3"]},       # longer for the rest, sooner for one folder
    {"retention": "7", "description": "notes"},
]
ASKS_NOTHING = [{"retention": "60"}, {"retention": "never"}, {"add_folders": ["tmp"]}, {"add_folders": ["tmp=30"]},
                {"description": "notes"}]


def rule(sm, name=FILES):
    return next(r for r in config(sm)["lifecycle"]["Rules"] if r["ID"] == name)


@pytest.mark.parametrize("fields", SOONER)
def test_the_service_refuses_without_the_name(sample, tool, fields):  # noqa: F811
    answer = planned(tool, {"action": "change", "fields": fields})
    assert answer["confirm_label"] == "Save and delete old files"
    refused_then_made(sample, tool, answer)


@pytest.mark.parametrize("fields", ASKS_NOTHING)
def test_keeping_them_longer_or_deleting_none_asks_nothing(tool, fields):  # noqa: F811
    assert planned(tool, {"action": "change", "fields": fields})["confirm_name"] is None


def test_clearing_unfinished_uploads_sooner_asks_and_later_does_not(sample, tool):  # noqa: F811
    assert planned(tool, {"action": "storage", "fields": {"upload_days": "30"}})["confirm_name"] is None
    answer = planned(tool, {"action": "storage", "fields": {"upload_days": "1"}})
    made = apply_plan(Plan.from_dict(answer["plan"]), sample.aws.s3("us-east-1"), answer["plan"]["account_id"],
                      settings=sample.settings, sleep=lambda s: None)
    assert made.status == "refused" and made.calls == [] and made.message == (
        "This plan clears unfinished uploads for good: type the bucket name back exactly to make it. Nothing was changed.")
    refused_then_made(sample, tool, answer)


def test_a_repair_of_the_uploads_rule_alone_asks_nothing(sample, tool):  # noqa: F811
    rules = config(sample)["lifecycle"]["Rules"]
    rules.remove(next(r for r in rules if r["ID"] == "abort-unfinished-uploads"))
    assert planned(tool, {"action": "fix"})["confirm_name"] is None


@pytest.mark.parametrize("by_hand", ["off", "longer", "gone"])
def test_repair_cannot_get_around_it(sample, tool, by_hand):  # noqa: F811
    if by_hand == "off":
        rule(sample)["Status"] = "Disabled"
    elif by_hand == "longer":
        rule(sample)["Expiration"]["Days"] = 300
    else:
        config(sample)["lifecycle"]["Rules"].remove(rule(sample))
    answer = planned(tool, {"action": "fix"})
    assert answer["confirm_label"] == "Repair"
    refused_then_made(sample, tool, answer)


def test_repair_that_keeps_them_longer_asks_nothing(sample, tool):  # noqa: F811
    rule(sample)["Expiration"]["Days"] = 1
    assert planned(tool, {"action": "fix"})["confirm_name"] is None


def test_a_bucket_without_versioning_asks_too(tool):  # noqa: F811
    plan = Plan.from_dict(planned(tool, {"action": "change", "fields": {"retention": "7"}})["plan"])
    plan.before["versioning"] = None        # its files go at once, with no old version left
    assert needs_name(plan)


def test_what_makes_the_plan_refuses_too(sample, tool):  # noqa: F811
    plan = Plan.from_dict(planned(tool, {"action": "change", "fields": {"retention": "7"}})["plan"])
    was = copy.deepcopy(config(sample))
    result = apply_plan(plan, sample.aws.s3(plan.region), plan.account_id, settings=sample.settings, sleep=lambda s: None)
    assert result.status == "refused" and result.calls == [] and config(sample) == was
    assert result.message == "This plan deletes files sooner: type the bucket name back exactly to make it. Nothing was changed."


@pytest.mark.parametrize("options", [["--retention", "7"], ["--add-folder", "tmp=3"],
                                     ["--retention", "7", "--description", "notes", "--upload-days", "30"]])
def test_the_command_asks_for_confirm(sample, options):  # noqa: F811
    argv, was = ["change", BUCKET, *options], copy.deepcopy(config(sample))
    code, out, _ = run(argv, sample.aws)
    assert code == 0 and "Add --apply and --confirm with the bucket name." in out
    code, out, _ = run([*argv, "--apply"], sample.aws)
    assert code == 1 and f"Give --confirm {BUCKET} to make it." in out and config(sample) == was
    assert run([*argv, "--apply", "--confirm", BUCKET], sample.aws)[0] == 0


def test_a_saved_plan_asks_too(sample, tmp_path):  # noqa: F811
    path = str(tmp_path / "p.json")
    assert run(["change", BUCKET, "--retention", "7", "--plan-file", path], sample.aws)[0] == 0
    assert run(["apply", path], sample.aws)[0] == 1
    assert run(["apply", path, "--confirm", BUCKET], sample.aws)[0] == 0


def test_undo_asks_when_it_brings_back_fewer_days(sample):  # noqa: F811
    code, out, _ = run(["change", BUCKET, "--retention", "never", "--apply", "--json"], sample.aws)
    assert code == 0
    kept, was = json.loads(out)["result"]["undo_file"], copy.deepcopy(config(sample))
    code, out, err = run(["undo", kept, "--apply"], sample.aws)
    assert code == 1 and f"Give --confirm {BUCKET} to make it." in out and config(sample) == was, out + err
    code, out, err = run(["undo", kept, "--apply", "--confirm", BUCKET], sample.aws)
    assert code == 0 and rule(sample)["Expiration"]["Days"] < 60, out + err


def test_adopt_asks_when_it_starts_to_delete_files(sample):  # noqa: F811
    name = "cf-templates-made-up-us-east-1"
    sample.aws.world.buckets[name]["config"].pop("tagging", None)           # it says another tool manages it
    sample.aws.world.buckets[name]["config"].pop("versioning", None)        # so that only the files can ask
    sample.aws.world.buckets[name]["config"].pop("lifecycle", None)
    argv = ["adopt", name, "--owner", "sam-rivera", "--personal", "--environment", "dev", "--sensitivity", "internal", "--apply"]
    code, out, err = run([*argv, "--retention", "30"], sample.aws)
    assert code == 1 and f"Give --confirm {name} to make it." in out, out + err
    code, out, err = run([*argv, "--retention", "30", "--confirm", name], sample.aws)
    assert code == 0, out + err


def test_adopt_that_deletes_nothing_asks_nothing(sample):  # noqa: F811
    name = "cf-templates-made-up-us-east-1"
    sample.aws.world.buckets[name]["config"].pop("tagging", None)           # it says another tool manages it
    sample.aws.world.buckets[name]["config"].pop("versioning", None)
    sample.aws.world.buckets[name]["config"].pop("lifecycle", None)
    code, out, err = run(["adopt", name, "--owner", "sam-rivera", "--personal", "--environment", "dev", "--sensitivity",
                          "internal", "--retention", "never", "--apply"], sample.aws)
    assert code == 0, out + err


def one(**rule):
    return {"r": {"status": "Enabled", "prefix": "", **rule}}


@pytest.mark.parametrize("found,expected,asks", [
    (None, one(expire_days=30), True),
    (one(expire_days=30), one(expire_days=30), False),
    (one(expire_days=30, prefix="tmp/"), one(expire_days=30), True),            # now for every file, not one folder
    (one(expire_days=30), one(expire_days=30, prefix="tmp/"), False),
    (one(expire_days=30, filter={"tags": {"a": "b"}}), one(expire_days=30), True),
    (one(expire_days=30), one(expire_days=7, status="Disabled"), False),
    (one(expire_date="2027-02-01 00:00:00+00:00"), one(expire_date="2027-02-01T00:00:00Z"), False),
    (one(expire_date="2027-02-01"), one(expire_date="2027-01-01"), True),
    (None, one(old_version_days=1), False),
])
def test_which_rules_delete_files_sooner(found, expected, asks):
    assert files_sooner(found, expected) is asks
