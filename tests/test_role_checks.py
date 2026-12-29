"""The findings of the security read of the setup file's role, each held by a
test: apply looks again at whether the bucket is managed before it switches request metrics; tw-s3 setup makes no call
at all when something is in the way; and nothing here gave any role a right it had not. Offline: made-up accounts, a
stand-in AWS, no sign-in."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_apply_safety import SIMPLE, S, account, apply, aws, no_aws, sample  # noqa: F401  (fixtures)
from test_cli_coverage import AccountAws, run, setup_settings  # noqa: F401  (fixture)
from tidewater_s3 import console_settings, setup
from tidewater_s3.change import METRICS_ID, plan_metrics
from tidewater_s3.cli import EXIT_FAILED, EXIT_OK
from tidewater_s3.connect import tpl
from tidewater_s3.plan import Plan
from tidewater_s3.settings import Settings, from_dict
from tidewater_s3.setup import POLICY_NAME, apply_setup, plan_setup, role_policy
from tidewater_s3.state import State
from tidewater_toolkit import plan as kit_plan
from tidewater_toolkit import testing as kit

ACCOUNT = kit.ACCOUNT
ROLE = "tidewater-buckets"


# ------------------------------------------------------------ finding 1: request metrics are asked again at apply

def by_hand(plan: Plan, change) -> Plan:
    """A plan file edited by hand, its checksum worked out again, read as apply reads one."""
    doc = json.loads(json.dumps(plan.to_dict()))
    change(doc)
    doc["checksum"] = kit_plan.checksum({k: v for k, v in doc.items() if k != "checksum"})
    return Plan.from_dict(doc)


def retag(aws, bucket, managed_by):  # noqa: F811
    config = aws.world.buckets[bucket]["config"]
    tags = {t["Key"]: t["Value"] for t in config["tagging"]["TagSet"]}
    assert tags.pop("ManagedBy")
    tags.update({"ManagedBy": managed_by} if managed_by else {})
    config["tagging"] = {"TagSet": [{"Key": k, "Value": v} for k, v in tags.items()]}


def untag(aws, bucket=SIMPLE):  # noqa: F811
    retag(aws, bucket, None)


def test_an_honest_plan_still_turns_request_metrics_on_and_off(aws, account, S):  # noqa: F811
    for on in (True, False):
        result = apply(plan_metrics(aws.s3, account, S, SIMPLE, on=on), aws, account, S)
        assert result.status == "done", result.message
    assert aws.writes() == ["put_bucket_metrics_configuration", "delete_bucket_metrics_configuration"]


@pytest.mark.parametrize("on", [True, False])
def test_a_bucket_whose_tag_went_since_the_plan_is_refused(aws, account, S, on):  # noqa: F811
    if not on:
        assert apply(plan_metrics(aws.s3, account, S, SIMPLE, on=True), aws, account, S).status == "done"
    plan = plan_metrics(aws.s3, account, S, SIMPLE, on=on)
    made = aws.writes()
    untag(aws)
    result = apply(plan, aws, account, S)
    assert result.status == "refused" and "does not manage the bucket" in result.message
    assert "Nothing was changed" in result.message and aws.writes() == made


def test_a_bucket_another_tool_manages_is_refused(aws, account, S):  # noqa: F811
    plan = plan_metrics(aws.s3, account, S, SIMPLE, on=True)
    retag(aws, SIMPLE, "someone-elses-tool")
    assert apply(plan, aws, account, S).status == "refused" and aws.writes() == []


def test_the_notes_hand_made_plan_file_is_refused(aws, account, S):  # noqa: F811
    """The security read's case: a bucket without the tag, a file whose checksum was worked out again and whose price
    note was left out. It used to be applied, and the bucket's tags were never read."""
    honest = plan_metrics(aws.s3, account, S, SIMPLE, on=True)
    untag(aws)
    plan = by_hand(honest, lambda d: d.update(notes=[]))
    result = apply(plan, aws, account, S)
    assert result.status == "refused" and "does not manage the bucket" in result.message and aws.writes() == []


def _another_id(doc):
    doc["calls"][0]["parameters"]["Id"] = "somebody-elses"


def _another_inner_id(doc):
    doc["calls"][0]["parameters"]["MetricsConfiguration"]["Id"] = "somebody-elses"


def _a_filter(doc):
    doc["calls"][0]["parameters"]["MetricsConfiguration"]["Filter"] = {"Prefix": "a/"}


@pytest.mark.parametrize("on, change", [(True, _another_id), (False, _another_id), (True, _another_inner_id),
                                        (True, _a_filter), (True, lambda d: d.update(calls=[]))])
def test_a_call_that_is_not_this_tools_own_configuration_is_refused(aws, account, S, on, change):  # noqa: F811
    if not on:
        assert apply(plan_metrics(aws.s3, account, S, SIMPLE, on=True), aws, account, S).status == "done"
    honest = plan_metrics(aws.s3, account, S, SIMPLE, on=on)
    assert honest.calls[0].parameters["Id"] == METRICS_ID == "EntireBucket"
    made = aws.writes()
    result = apply(by_hand(honest, change), aws, account, S)
    assert result.status == "refused" and "this tool's own request metrics" in result.message
    assert aws.writes() == made


def test_tags_that_cannot_be_read_stop_it(aws, account, S, monkeypatch):  # noqa: F811
    from tidewater_s3 import apply as APPLY
    plan = plan_metrics(aws.s3, account, S, SIMPLE, on=True)

    def broken(*a):
        raise RuntimeError("no answer")
    monkeypatch.setattr(APPLY, "bucket_tags", broken)
    result = apply(plan, aws, account, S)
    assert result.status == "failed" and result.message.startswith("Could not read the bucket's tags. Nothing was changed.")
    assert aws.writes() == []


# ------------------------------------------------------------ finding 2: setup --apply on something in the way

def file_role_aws(settings, *left_out: str, rename: bool = False) -> AccountAws:
    """An account whose role is the setup file's with these statements left out, trusted by somebody else."""
    aws = AccountAws()  # noqa: F811
    doc = role_policy(settings, setup_file=True, account=aws.account)
    doc["Statement"] = [st for st in doc["Statement"] if st.get("Sid") not in left_out]
    if rename:
        four = {st["Sid"] for st in setup.setup_file_forms(aws.account)[0]}
        doc["Statement"] = [{**st, "Sid": "Mine" + st["Sid"]} if st.get("Sid") in four else st for st in doc["Statement"]]
    trust = {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "sts:AssumeRole", "Principal": {
        "AWS": f"arn:aws:iam::{aws.account}:role/somebody"}}]}
    aws.roles[ROLE] = {"trust": json.dumps(trust), "inline": {POLICY_NAME: json.dumps(doc)}, "attached": set()}
    return aws


def kept(settings):
    return State(settings.state_dir)._read(console_settings.ROLE_CHECK_FILE)


CASES = {"three of the four": dict(left_out=("ReadGroupMembers",)),
         "three of the four, and behind": dict(left_out=("ReadGroupMembers", "ListVpcs")),
         "all four under other names": dict(left_out=(), rename=True)}


@pytest.mark.parametrize("flags", [[], ["--kms", "--log-buckets"]])
@pytest.mark.parametrize("case", list(CASES))
def test_setup_apply_on_a_role_it_cannot_tell_makes_no_call_and_says_why(setup_settings, case, flags):  # noqa: F811
    aws = file_role_aws(setup_settings, *CASES[case]["left_out"], rename=CASES[case].get("rename", False))  # noqa: F811
    before = json.dumps(aws.roles[ROLE], default=sorted)
    code, out, _ = run(["setup", "--apply", *flags], aws)
    assert code == EXIT_FAILED and aws.made == [] and json.dumps(aws.roles[ROLE], default=sorted) == before
    assert "Setup stopped, and nothing was changed." in out and "setup cannot tell whether the setup file made this role" in out
    for never in ("Result: done", "everything is there", "This makes:", "This changes:", "Put these lines"):
        assert never not in out
    check = kept(setup_settings)
    assert check["unsure"] is True and check["drops"] == []
    assert check["adds"] == (["ec2:DescribeVpcs"] if "ListVpcs" in CASES[case]["left_out"] else [])
    line = console_settings.role_line(check)
    assert line["tone"] == "attention" and "could not tell" in line["line"] and "has what this version needs" not in line["line"]


def test_the_same_in_json(setup_settings):  # noqa: F811
    aws = file_role_aws(setup_settings, "ReadGroupMembers")  # noqa: F811
    code, out, _ = run(["setup", "--apply", "--json"], aws)
    doc = json.loads(out)
    assert code == EXIT_FAILED and aws.made == []
    assert doc["status"] == doc["result"]["status"] == "refused" and doc["result"]["calls"] == []
    assert doc["result"]["message"].startswith("Setup stopped, and nothing was changed.")
    assert doc["plan"]["role_check"]["unsure"] is True


def test_the_dry_run_says_that_apply_would_stop(setup_settings):  # noqa: F811
    aws = file_role_aws(setup_settings, "ReadGroupMembers")  # noqa: F811
    code, out, _ = run(["setup"], aws)
    assert code == EXIT_OK and aws.made == [] and setup.WOULD_STOP in out
    assert "Add --apply to make it" not in out and "everything is there" not in out
    assert kept(setup_settings)["unsure"] is True


def test_anything_else_in_the_way_stops_the_whole_run_too(setup_settings):  # noqa: F811
    """A log bucket of somebody else's name: before, the role and the rest were made around it."""
    aws = AccountAws()  # noqa: F811
    name = setup.log_bucket_name(setup_settings, aws.account, "us-east-1")
    aws.buckets[name] = {"owner": aws.account, "region": "us-east-1", "tags": {"Owner": "someone"}, "policy": None}
    code, out, _ = run(["setup", "--log-buckets", "--apply"], aws)
    assert code == EXIT_FAILED and aws.made == [] and "There is already a bucket named" in out
    assert "Result: done" not in out


def test_apply_setup_itself_never_makes_a_plan_with_something_in_the_way():
    aws = AccountAws()  # noqa: F811
    plan = plan_setup(from_dict({"regions": ["us-east-1"]}), aws.client, aws.account)
    plan.block("something is there")
    result = apply_setup(plan, aws.client, aws.account)
    assert result.status == "refused" and "something is there" in result.message and aws.made == []


def test_a_role_that_was_put_right_is_said_to_be_right_again(setup_settings):  # noqa: F811
    aws = file_role_aws(setup_settings)  # noqa: F811
    code, out, _ = run(["setup", "--apply"], aws)
    assert code == EXIT_OK and "Result: done." in out
    assert "unsure" not in kept(setup_settings) and kept(setup_settings)["adds"] == []


# ------------------------------------------------------------ finding 6: what the role can read about people

def test_setup_says_that_the_role_reads_contact_details_exactly_when_it_does():
    from tidewater_s3.setup_words import READS_PEOPLE, role_words
    for on in (True, False):
        s = from_dict({"regions": ["us-east-1"], **({"owner_directory": "identity-center"} if on else {})})
        assert (READS_PEOPLE in role_words(plan_setup(s, None, ACCOUNT), s)) is on
    assert "email addresses and other contact details" in READS_PEOPLE


@pytest.mark.parametrize("page", ["README.md", "docs/connect-aws.md"])
def test_the_guide_and_the_readme_say_it_and_that_it_is_there_from_the_start(page):
    text = " ".join((Path(__file__).parent.parent / page).read_text(encoding="utf-8").split())
    assert "email addresses and other contact details" in text and "from the start, also while" in text


# ------------------------------------------------------------ no action was added to any role

BEFORE = Path(__file__).parent / "fixtures" / "role-actions-2026-12-23.json"
KEY = {"us-east-1": f"arn:aws:kms:us-east-1:{ACCOUNT}:alias/tidewater-buckets"}
SETTINGS = {
    "none": (None, ()), "default": (Settings(), ()), "two managed buckets": (Settings(), ("example-a", "example-b")),
    "owner list": (Settings(owner_directory="identity-center"), ()),
    "owner list and groups": (Settings(owner_directory="identity-center", group_grants=True), ()),
    "groups": (Settings(group_grants=True), ()), "a key": (Settings(kms_keys=KEY), ()),
}


def actions(doc) -> list[list[str]]:
    listed = [(st["Effect"], a) for st in doc["Statement"]
              for a in (st["Action"] if isinstance(st["Action"], list) else [st["Action"]])]
    return [list(x) for x in sorted(set(listed))]


def role_actions() -> dict[str, list[list[str]]]:
    out = {name: actions(role_policy(s, managed)) for name, (s, managed) in SETTINGS.items()}
    made = tpl.document()["Resources"][tpl.ROLE]["Properties"]["Policies"]
    return {**out, "the setup file": actions(made[0]["PolicyDocument"])}


def test_every_role_has_the_actions_it_had_before_this_job_and_no_other():
    """tests/fixtures/role-actions-2026-12-23.json was written by this same reading of the code at commit 8a772f1. A new
    right needs the owner's yes, and then this file. Since then every role also refuses one action more."""
    before = json.loads(BEFORE.read_text(encoding="utf-8"))
    assert role_actions() == {name: sorted([*rows, ["Deny", "s3express:CreateSession"]]) for name, rows in before.items()}
