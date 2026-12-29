"""The role changes ordinary bucket settings only in its own account: each action
of both roles on a bucket of the account and on another account's, the whole life of a bucket and a takeover with the
role enforced, and an install whose role is still the older one. Offline: a made-up account, no AWS, no sign-in."""

from __future__ import annotations

import json

import enforced_role as ER
import pytest
from test_button_names import ADOPT
from test_setup_keeps_file_role import OWNERS_ON, ROLE, S, plan_with, writes
from tidewater_s3 import setup
from tidewater_s3.connect import tpl
from tidewater_s3.setup import BEFORE_THE_BUCKET, allowed_actions, role_policy, setup_file_statements
from tidewater_s3.web import S3Service, openapi_doc
from tidewater_toolkit import testing as kit

ACCOUNT, REGION, OTHER = ER.ACCOUNT, ER.REGION, ER.OTHER_ACCOUNT
BUCKET = "arn:aws:s3:::example-data"
MINE = {"s3:ResourceAccount": ACCOUNT}
SIDS = ["MakeAndCheckBuckets", "MakeBuckets", "BeforeTheBucketIsThere"]
ROLES = {"the setup file's": lambda: ER.file_role(), "setup's own": lambda: role_policy(tpl.settings_for(ACCOUNT, REGION))}


def older(role: dict) -> dict:
    """The same role as it was before this job: one statement for every bucket, with no condition."""
    was = {"Sid": "MakeAndCheckBuckets", "Effect": "Allow", "Resource": "arn:aws:s3:::*",
           "Action": sorted(a for st in role["Statement"] if st.get("Sid") in SIDS for a in st["Action"])}
    return {**role, "Statement": [was if st.get("Sid") == SIDS[0] else st for st in role["Statement"]
                                  if st.get("Sid") not in SIDS[1:]]}


def on_every_bucket(role: dict) -> set[str]:
    return {a for st in role["Statement"] if st["Effect"] == "Allow" and st.get("Resource") == "arn:aws:s3:::*"
            for a in st["Action"]}


# ------------------------------------------------------------ each action, on whose bucket

@pytest.mark.parametrize("which", list(ROLES))
def test_every_action_is_allowed_on_the_accounts_own_buckets_and_none_that_reaches_another_accounts(which):
    role = ROLES[which]()
    actions = on_every_bucket(role)
    assert len(actions) >= 37 and {"s3:PutBucketPolicy", "s3:DeleteBucket", "s3:PutBucketTagging"} <= actions
    for action in sorted(actions):
        assert ER.verdict(role, action, BUCKET, MINE)[0] == "allowed", action
        # CreateBucket has no limit and needs none: S3 refuses a name that is taken, so it never lands on somebody's bucket.
        there = ER.verdict(role, action, BUCKET, {"s3:ResourceAccount": OTHER})[0]
        assert there == ("allowed" if action == "s3:CreateBucket" else "missing"), action
        # Before the bucket is there AWS may name no owner: only what making a bucket needs is allowed then.
        assert (ER.verdict(role, action, BUCKET, {})[0] == "allowed") == (action in BEFORE_THE_BUCKET | {"s3:CreateBucket"})


@pytest.mark.parametrize("which", list(ROLES))
def test_no_action_was_added_or_lost_and_every_statement_on_all_buckets_has_the_account(which):
    role = ROLES[which]()
    assert allowed_actions(role) == allowed_actions(older(role))
    wide = [st for st in role["Statement"] if st["Effect"] == "Allow" and st.get("Resource") == "arn:aws:s3:::*"]
    assert {st["Sid"]: st.get("Condition") for st in wide if st["Sid"] != "RequestNumbersAnyBucket"} == {
        "MakeAndCheckBuckets": {"StringEquals": MINE}, "MakeBuckets": None,
        "BeforeTheBucketIsThere": {"StringEqualsIfExists": MINE}}
    assert next(st for st in wide if st["Sid"] == "MakeBuckets")["Action"] == ["s3:CreateBucket"]


def test_the_file_names_the_account_by_awss_own_word_and_an_offline_plan_waits_for_it():
    made = tpl.document()["Resources"][tpl.ROLE]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
    for sid, operator in ((SIDS[0], "StringEquals"), (SIDS[2], "StringEqualsIfExists")):
        st = next(st for st in made if st.get("Sid") == sid)
        assert st["Condition"] == {operator: {"s3:ResourceAccount": {"Fn::Sub": "${AWS::AccountId}"}}}
    # Planned with no sign-in: the stand-in apply_setup fills in, never a statement with no limit.
    (put,) = writes(setup.plan_setup(S, None, None))
    assert put.parameters["PolicyDocument"].count(f'"s3:ResourceAccount": "{setup.ACCOUNT_PLACEHOLDER}"') == 3   # and access points


# ------------------------------------------------------------ the older role is known, and brought to today's

@pytest.mark.parametrize("settings", [S, OWNERS_ON])
@pytest.mark.parametrize("setup_file", [True, False])
def test_a_role_in_the_older_form_is_known_and_setup_writes_todays(setup_file, settings):
    today = role_policy(settings, setup_file=setup_file, account=kit.ACCOUNT)
    assert setup_file_statements(older(today), kit.ACCOUNT).the_files is setup_file
    plan = plan_with(older(today), settings)
    (put,) = writes(plan)
    assert plan.blocked == [] and plan.refused == [] and json.loads(put.parameters["PolicyDocument"]) == today
    # Nothing it could do is missing, so the role check does not call the older role behind.
    assert plan.role_check == {"exists": True, "adds": [], "drops": []}
    again = plan_with(today, settings)
    assert writes(again) == [] and f"role {ROLE}: its permissions are as they should be" in again.already


# ------------------------------------------------------------ a bucket's whole life, with the role enforced

@pytest.fixture(params=["today's role", "the older role"])
def install(request):
    """(the service's handle, the judge, the made-up account), with today's role or the one an install keeps until its
    stack is updated."""
    made, tool, judge = ER.build(check=False)
    if request.param == "the older role":
        judge.role = older(judge.role)
    service = S3Service(tool, None, open=True, tool_id=tool.s.plugin_id, openapi_doc=openapi_doc())

    def call(method: str, path: str, body: dict | None = None):
        return service.handle(method, path, {}, json.dumps(body).encode() if body is not None else b"")
    yield call, judge, made.aws.world
    judge.on = False        # the hooks stay in the process: off, they judge nothing
    made.close()


def do(call, action: str, bucket: str = "", **fields):
    """Plan it at the service's door, say yes, and give back the plan: it must end done, read back."""
    body = {"type": "s3_bucket", "action": action, "fields": fields, **({"bucket": bucket} if bucket else {})}
    status, planned = call("POST", "/v1/plan", body)
    assert status == 200 and planned["status"] == "planned", planned
    plan = planned["plan"]
    status, done = call("POST", "/v1/apply", {"plan": plan, "confirm": plan["bucket"]})
    assert status == 200 and done["status"] == "done", done
    return plan


def refused(judge) -> set[str]:
    """What the role refused, but for looking at a key of a region this install does not have."""
    return {c["action"] for c in judge.calls if c.get("verdict") not in (None, "allowed")
            and not (c["action"] == "kms:DescribeKey" and f":{REGION}:" not in c["resource"])}


NEW = {"owner": "web", "region": REGION, "project": "shop", "environment": "dev", "sensitivity": "internal", "retention": "never"}


@pytest.mark.parametrize("lock", [{}, {"object_lock": "governance", "lock_days": "1"}])
def test_a_bucket_is_made_changed_and_deleted(install, lock):
    call, judge, world = install
    made = do(call, "create", **NEW, **lock)
    name = made["bucket"]
    assert name in world.buckets and world.buckets[name]["lock_enabled"] is bool(lock)
    asked = {c["action"] for c in judge.calls if c.get("call") == "CreateBucket"}
    assert asked == {"s3:CreateBucket", "s3:PutBucketOwnershipControls"} | (
        {"s3:PutBucketObjectLockConfiguration", "s3:PutBucketVersioning"} if lock else set())
    do(call, "change", name, description="for the spring sale")
    do(call, "delete", name)
    assert name not in world.buckets and refused(judge) == set()


def test_a_bucket_of_the_same_account_is_taken_over(install):
    call, judge, world = install
    name = "cf-templates-made-up-us-east-1"
    world.buckets[name]["config"].pop("tagging")        # it says another tool manages it
    do(call, "adopt", name, **ADOPT)
    tags = {t["Key"]: t["Value"] for t in world.buckets[name]["config"]["tagging"]["TagSet"]}
    assert tags["ManagedBy"] == "tidewater-buckets" and refused(judge) == set()
    do(call, "change", name, description="taken over")
    assert refused(judge) == set()


def test_another_accounts_bucket_is_not_taken_over_and_nothing_is_written(install):
    call, judge, world = install
    world.others["somebody-elses-data"] = {}
    status, answer = call("POST", "/v1/plan", {"type": "s3_bucket", "action": "adopt", "bucket": "somebody-elses-data", "fields": ADOPT})
    assert status == 422 and "another account" in json.dumps(answer), answer
    assert not [c for c in judge.calls if c.get("call", "").startswith(("Put", "Delete", "Create"))]


def test_without_the_statement_for_a_bucket_not_there_yet_no_bucket_could_be_made(install):
    """Why the limit is not one condition on everything: if AWS names no owner before the bucket is there, that role could
    not even ask whether the name is free."""
    call, judge, _ = install
    judge.role = {**judge.role, "Statement": [
        {**st, "Condition": {"StringEquals": MINE}} if st.get("Sid") in SIDS else st for st in judge.role["Statement"]]}
    status, answer = call("POST", "/v1/plan", {"type": "s3_bucket", "action": "create", "fields": NEW})
    if status == 200 and answer["status"] == "planned":
        status, answer = call("POST", "/v1/apply", {"plan": answer["plan"], "confirm": answer["plan"]["bucket"]})
    assert answer.get("status") != "done" and "s3:GetBucketLocation" in refused(judge), answer
