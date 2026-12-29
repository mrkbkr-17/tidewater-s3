"""Files in a new bucket are kept until someone deletes them, unless a person or the settings say otherwise:
a default never deletes anyone's files."""

from __future__ import annotations

import dataclasses
import io
import json

import pytest

from tidewater_s3.cli import main
from tidewater_s3.plan_words import console_view
from tidewater_s3.recipe import BucketRequest, PlanRefused, build_plan, parse_retention, request_from_tags, request_parts
from tidewater_s3.settings import NEVER, Settings, SettingsError, validate

ACCOUNT = "111122223333"
S = Settings()


def request(**more) -> BucketRequest:
    return BucketRequest(**{**dict(owner="sales", purpose="", environment="dev", sensitivity="internal",
                                   retention_days=NEVER), **more})


def rules(plan):
    call = next(c for c in plan.calls if c.operation == "PutBucketLifecycleConfiguration")
    return {r["ID"]: r for r in call.parameters["LifecycleConfiguration"]["Rules"]}


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    code = main(list(argv), out=out, err=err)
    return code, out.getvalue(), err.getvalue()


NEW = ("new", "--owner", "sales", "--environment", "dev", "--sensitivity", "internal", "--offline")


def test_a_bucket_nobody_gave_days_never_deletes_files():
    code, out, _ = run(*NEW, "--json")
    plan = json.loads(out)["plan"]
    assert code == 0 and plan["request"]["retention_days"] == "never"
    lifecycle = next(c for c in plan["calls"] if c["operation"] == "PutBucketLifecycleConfiguration")
    assert not [r for r in lifecycle["parameters"]["LifecycleConfiguration"]["Rules"] if "Days" in r.get("Expiration", {})]


def test_the_screen_says_so_in_plain_words():
    assert "Files are kept until you delete them." in run(*NEW)[1]
    assert "Files are deleted 30 days after you add them." in run(*NEW, "--retention", "short")[1]


def test_old_copies_and_unfinished_uploads_are_still_cleared():
    assert set(rules(build_plan(request(), S, ACCOUNT))) >= {"expire-old-versions", "abort-unfinished-uploads"}
    assert "expire-objects" not in rules(build_plan(request(), S, ACCOUNT))


def test_a_folder_may_still_have_its_own_days():
    plan = build_plan(request(folders=("tmp=7",)), S, ACCOUNT)
    assert rules(plan)["expire-folder:tmp/"]["Expiration"] == {"Days": 7}
    with pytest.raises(PlanRefused, match="1 to 3650"):
        build_plan(request(folders=("tmp=9999",)), S, ACCOUNT)


def test_the_plan_says_first_that_a_folders_files_are_deleted():
    plan = build_plan(request(folders=("landing=30", "raw", "tmp=1")), S, ACCOUNT)
    says = ["Files in the folder landing/ are deleted 30 days after you add them.",
            "Files in the folder tmp/ are deleted 1 day after you add them."]
    assert list(plan.notes[:2]) == says and not any(n.startswith("Files in the folder raw/") for n in plan.notes)
    view = console_view(plan.action, plan.calls, plan.notes)
    assert view["notes"][:2] == says
    # Nothing else moves: the same notes after them, the same step, and none for a bucket that is there already.
    plain = build_plan(request(folders=("landing", "raw", "tmp")), S, ACCOUNT, chosen_name=plan.bucket)
    assert not any("are deleted" in n for n in plain.notes)
    assert any("objects are kept until deleted" in line and "folders landing/ (30 days)" in line for line in view["summary"])
    there = build_plan(request(folders=("landing=30",)), S, ACCOUNT, name="crm-dev-use1-k3x9")
    assert not any("are deleted" in n for n in there.notes)


def test_a_high_speed_buckets_plan_says_it_too():
    s = dataclasses.replace(S, regions=("us-east-1",))
    plan = build_plan(request(folders=("landing=30",)), s, ACCOUNT, kind="express", zone="use1-az4")
    assert plan.notes[0] == "Files in the folder landing/ are deleted 30 days after you add them."
    assert plan.notes[1].startswith("One zone only.")


def test_the_terminal_says_a_folders_days_once():
    out = run(*NEW, "--folder", "landing=30")[1]
    assert "In the folder landing/ they are deleted after 30 days." in out and "Files in the folder landing/" not in out
    assert run(*NEW, "--folder", "landing=30", "--details")[1].count("Files in the folder landing/ are deleted 30 days after you add them.") == 1


def test_the_tag_reads_back_as_never():
    tags = build_plan(request(), S, ACCOUNT).expected["tags"]
    assert tags["RetentionDays"] == "never"
    assert request_from_tags(tags, "us-east-1").retention_days == NEVER
    assert request_parts(tags)["retention_days"] == NEVER


def test_a_plan_file_reads_back_as_never():
    d = request().to_dict()
    assert d["retention_days"] == "never" and BucketRequest.from_dict(d).retention_days == NEVER


def test_a_lock_then_needs_its_own_days():
    with pytest.raises(PlanRefused) as e:
        build_plan(request(object_lock="governance"), S, ACCOUNT)
    assert "how many days" in e.value.problems["lock_days"]
    assert build_plan(request(object_lock="governance", lock_days=30), S, ACCOUNT)
    with pytest.raises(PlanRefused):
        build_plan(request(object_lock="governance", lock_days=99999), S, ACCOUNT)


def test_settings_can_ask_for_days_always():
    strict = dataclasses.replace(S, never_delete=False)
    assert S.new_retention == "never" and strict.new_retention == "short"
    with pytest.raises(PlanRefused, match="never_delete is off"):
        build_plan(request(), strict, ACCOUNT)
    with pytest.raises(SettingsError, match="never_delete is off"):
        validate(dataclasses.replace(strict, default_retention="never"))
    with pytest.raises(SettingsError, match="own meaning"):
        validate(dataclasses.replace(S, retention_presets={"never": 30}))


@pytest.mark.parametrize("text", ["never", "Never", " never "])
def test_never_is_understood(text):
    assert parse_retention(text, S) == NEVER
