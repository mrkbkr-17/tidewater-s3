"""A plan that has S3 start to delete old versions, or delete them sooner, is made only with the bucket's name typed back: on
the page, in the command and by the service, whatever the plan is called. One that keeps them longer, or deletes none, asks
nothing. Sample mode only: the made-up account, no AWS calls."""

from __future__ import annotations

import copy

import pytest
from tidewater_s3.apply import apply_plan, files_go, needs_name, old_versions_go
from tidewater_s3.plan import Plan
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.web import BucketsTool

from test_button_names import BUCKET, NOW, PERSON
from test_cli_output_coverage import no_aws, run, sample  # noqa: F401  (fixtures)

OLD = "expire-old-versions"
SOONER = [
    {"action": "storage", "fields": {"old_version_days": "1"}},
    # among other changes of the same plan
    {"action": "storage", "fields": {"old_version_days": "1", "upload_days": "30"}},
    {"action": "storage", "fields": {"old_version_days": "1", "upload_days": "30", "storage": "custom", "custom": "INTELLIGENT_TIERING:5"}},
]
ASKS_NOTHING = [
    {"action": "storage", "fields": {"old_version_days": "30"}},
    {"action": "storage", "fields": {"upload_days": "30"}},
    {"action": "change", "fields": {"description": "notes"}},
]


@pytest.fixture
def tool(sample):  # noqa: F811
    return BucketsTool(sample.settings, sample.aws, sample.state, clock=lambda: NOW.timestamp())


def config(sm):
    return sm.aws.world.buckets[BUCKET]["config"]


def rule(sm):
    return next(r for r in config(sm)["lifecycle"]["Rules"] if r["ID"] == OLD)


def planned(tool, body):
    answer = tool.plan({"type": "s3_bucket", "bucket": BUCKET, **body}, PERSON)
    assert answer["status"] == "planned", answer
    return answer


def refused_then_made(sm, tool, answer):
    was = copy.deepcopy(config(sm))
    assert answer["confirm_name"] == BUCKET
    for typed in ({}, {"confirm": ""}, {"confirm": BUCKET.upper()}, {"confirm": True}):
        with pytest.raises(PlanRefused) as e:
            tool.apply({"plan": answer["plan"], **typed}, PERSON)
        assert e.value.problems == {"confirm": f"type the bucket name back to apply ({BUCKET})"}
    assert config(sm) == was
    assert tool.apply({"plan": answer["plan"], "confirm": BUCKET}, PERSON)["status"] == "done"


@pytest.mark.parametrize("body", SOONER)
def test_the_service_refuses_without_the_name(sample, tool, body):  # noqa: F811
    refused_then_made(sample, tool, planned(tool, body))
    assert rule(sample)["NoncurrentVersionExpiration"]["NoncurrentDays"] == 1


@pytest.mark.parametrize("body", ASKS_NOTHING)
def test_keeping_them_longer_or_deleting_none_asks_nothing(tool, body):
    answer = planned(tool, body)
    assert answer["confirm_name"] is None
    assert tool.apply({"plan": answer["plan"]}, PERSON)["status"] == "done"


@pytest.mark.parametrize("by_hand", ["off", "longer", "gone"])
def test_repair_cannot_get_around_it(sample, tool, by_hand):  # noqa: F811
    if by_hand == "off":
        rule(sample)["Status"] = "Disabled"
    elif by_hand == "longer":
        rule(sample)["NoncurrentVersionExpiration"]["NoncurrentDays"] = 300
    else:
        config(sample)["lifecycle"]["Rules"].remove(rule(sample))
    answer = planned(tool, {"action": "fix"})
    assert answer["confirm_label"] == "Repair"
    refused_then_made(sample, tool, answer)


def test_repair_of_something_else_asks_nothing(sample, tool):  # noqa: F811
    rule(sample)["NoncurrentVersionExpiration"]["NoncurrentDays"] = 1       # the recipe keeps them longer
    assert planned(tool, {"action": "fix"})["confirm_name"] is None


@pytest.mark.parametrize("status,asks", [("Enabled", True), ("Suspended", True), (None, False)])
def test_only_a_bucket_that_can_have_old_versions_asks(tool, status, asks):
    plan = Plan.from_dict(planned(tool, SOONER[0])["plan"])
    plan.before["versioning"] = status
    assert needs_name(plan) is asks


def test_what_makes_the_plan_refuses_too(sample, tool, tmp_path):  # noqa: F811
    plan, was = Plan.from_dict(planned(tool, SOONER[0])["plan"]), copy.deepcopy(config(sample))
    result = apply_plan(plan, sample.aws.s3(plan.region), plan.account_id, settings=sample.settings, sleep=lambda s: None)
    assert result.status == "refused" and result.calls == [] and config(sample) == was
    assert result.message == ("This plan deletes earlier versions for good: type the bucket name back exactly to make it. "
                              "Nothing was changed.")
    path = tmp_path / "both.json"
    assert run(["change", BUCKET, "--retention", "7", "--old-version-days", "1", "--plan-file", str(path)], sample.aws)[0] == 0
    both = Plan.read(path)
    again = apply_plan(both, sample.aws.s3(both.region), both.account_id, settings=sample.settings, sleep=lambda s: None)
    assert files_go(both) and old_versions_go(both) and again.message == result.message


@pytest.mark.parametrize("asks", [True, False])
def test_check_gives_the_name_where_the_repair_needs_it(sample, tmp_path, asks):  # noqa: F811
    if asks:
        rule(sample)["Status"] = "Disabled"
    else:
        rule(sample)["NoncurrentVersionExpiration"]["NoncurrentDays"] = 1
    _, out, err = run(["check", "--fix-plan", "--plan-dir", str(tmp_path)], sample.aws)
    path = tmp_path / f"fix-{BUCKET}.json"
    line = f"  Saved to {path}. Apply it with: tw-s3 apply {path}" + (f" --confirm {BUCKET}" if asks else "")
    assert line in out.splitlines(), out + err


@pytest.mark.parametrize("command", ["storage", "change"])
def test_the_command_asks_for_confirm(sample, command):  # noqa: F811
    argv = [command, BUCKET, "--old-version-days", "1"]
    code, out, _ = run(argv, sample.aws)
    assert code == 0 and "Add --apply and --confirm with the bucket name." in out
    code, out, _ = run([*argv, "--apply"], sample.aws)
    assert code == 1 and f"Give --confirm {BUCKET} to make it." in out
    assert rule(sample)["NoncurrentVersionExpiration"]["NoncurrentDays"] != 1
    assert run([*argv, "--apply", "--confirm", BUCKET], sample.aws)[0] == 0
    assert rule(sample)["NoncurrentVersionExpiration"]["NoncurrentDays"] == 1


def test_a_change_of_several_things_asks_too(sample):  # noqa: F811
    argv = ["change", BUCKET, "--old-version-days", "1", "--description", "notes", "--retention", "7", "--add-folder", "tmp=3", "--apply"]
    was = copy.deepcopy(config(sample))
    assert run(argv, sample.aws)[0] == 1 and config(sample) == was
    assert run([*argv, "--confirm", BUCKET], sample.aws)[0] == 0


def test_a_saved_plan_and_the_way_back_ask_too(sample, tmp_path):  # noqa: F811
    path = str(tmp_path / "p.json")
    assert run(["storage", BUCKET, "--old-version-days", "1", "--plan-file", path], sample.aws)[0] == 0
    assert run(["apply", path], sample.aws)[0] == 1
    assert run(["apply", path, "--confirm", BUCKET], sample.aws)[0] == 0
    assert run(["storage", BUCKET, "--old-version-days", "30", "--apply", "--json"], sample.aws)[0] == 0
    code, out, _ = run(["storage", BUCKET, "--old-version-days", "20", "--apply"], sample.aws)
    assert code == 1 and "Nothing was changed." in out


def test_adopt_asks_and_takes_the_name(sample):  # noqa: F811
    name = "cf-templates-made-up-us-east-1"
    there = sample.aws.world.buckets[name]["config"]
    there["versioning"] = {"Status": "Enabled"}
    there.pop("lifecycle", None)
    there.pop("tagging")        # another tool's ManagedBy tag, which adopt refuses before it asks for the name
    argv = ["adopt", name, "--owner", "sam-rivera", "--personal", "--environment", "dev", "--sensitivity", "internal",
            "--retention", "never", "--apply"]
    code, out, err = run(argv, sample.aws)
    assert code == 1 and f"Give --confirm {name} to make it." in out, out + err
    code, out, err = run([*argv, "--confirm", name], sample.aws)
    assert code == 0, out + err
