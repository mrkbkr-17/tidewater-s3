"""The role reads and changes access points, Express buckets and table buckets only in its own account:
each action of both roles on the account's own and on another
account's, each kind made and taken away with the role enforced, and an install whose role is still the older one.
Offline: a made-up account, no AWS, no sign-in."""

from __future__ import annotations

import copy
import json

import enforced_role as ER
import pytest
from make_old_state import NEW, POINT
from test_own_account import ROLES, S, do, plan_with, refused, writes
from tidewater_s3.connect import tpl
from tidewater_s3.setup import allowed_actions, role_policy, setup_file_statements
from tidewater_toolkit import testing as kit

ACCOUNT, REGION, OTHER = ER.ACCOUNT, ER.REGION, ER.OTHER_ACCOUNT
IF_THERE, PLAIN = "StringEqualsIfExists", "StringEquals"
# statement: (its account key, the test it is held to, a resource of its kind in the account named)
LIMITED = {
    "ManageAccessPoints": ("s3:ResourceAccount", IF_THERE, "arn:aws:s3:us-east-1:{}:accesspoint/example"),
    "DirectoryTags": ("s3express:ResourceAccount", IF_THERE, "arn:aws:s3express:us-east-1:{}:bucket/example--use1-az4--x-s3"),
    # Three reads, without the tag: a bucket Tidewater didn't make can be looked at too.
    "ReadDirectoryBuckets": ("s3express:ResourceAccount", IF_THERE, "arn:aws:s3express:us-east-1:{}:bucket/example--use1-az4--x-s3"),
    "CreateDirectoryBucket": ("s3express:ResourceAccount", IF_THERE, "arn:aws:s3express:us-east-1:{}:bucket/example--use1-az4--x-s3"),
    "ManagedDirectoryBuckets": ("s3express:ResourceAccount", PLAIN, "arn:aws:s3express:us-east-1:{}:bucket/example--use1-az4--x-s3"),
    "TableBuckets": ("aws:ResourceAccount", IF_THERE, "arn:aws:s3tables:us-east-1:{}:bucket/example"),
}
TAGGED = {"aws:RequestTag/ManagedBy": "tidewater-buckets", "aws:ResourceTag/ManagedBy": "tidewater-buckets"}


def older(role: dict) -> dict:
    """The same role as it was before this job: the five statements with no account in them."""
    role = copy.deepcopy(role)
    for st in role["Statement"]:
        if st.get("Sid") in LIMITED:
            key = LIMITED[st["Sid"]][0]
            left = {op: {k: v for k, v in tests.items() if k != key} for op, tests in st.pop("Condition").items()}
            if any(left.values()):
                st["Condition"] = {op: tests for op, tests in left.items() if tests}
    return role


@pytest.mark.parametrize("sid", list(LIMITED))
@pytest.mark.parametrize("which", list(ROLES))
def test_every_action_is_allowed_in_the_own_account_and_never_in_another(which, sid):
    role, (key, how, arn) = ROLES[which](), LIMITED[sid]
    st = next(st for st in role["Statement"] if st.get("Sid") == sid)
    assert st["Condition"][how][key] == ACCOUNT
    for action in st["Action"]:
        assert ER.verdict(role, action, arn.format(ACCOUNT), {**TAGGED, key: ACCOUNT})[0] == "allowed", action
        assert ER.verdict(role, action, arn.format(OTHER), {**TAGGED, key: OTHER})[0] == "missing", action
        assert ER.verdict(older(role), action, arn.format(OTHER), {**TAGGED, key: OTHER})[0] == "allowed", action   # what it mends
        # AWS names no owner: only what makes a thing, or asks whether it is there, may go on.
        assert (ER.verdict(role, action, arn.format(ACCOUNT), TAGGED)[0] == "allowed") == (how == IF_THERE), action


@pytest.mark.parametrize("which", list(ROLES))
def test_no_action_was_added_or_lost(which):
    role = ROLES[which]()
    assert allowed_actions(role) == allowed_actions(older(role)) and role != older(role)
    assert [st.get("Sid") for st in role["Statement"]] == [st.get("Sid") for st in older(role)["Statement"]]


def test_the_file_names_the_account_by_awss_own_word():
    made = tpl.document()["Resources"][tpl.ROLE]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
    for sid, (key, how, _) in LIMITED.items():
        assert next(st for st in made if st.get("Sid") == sid)["Condition"][how][key] == {"Fn::Sub": "${AWS::AccountId}"}


@pytest.mark.parametrize("setup_file", [True, False])
def test_a_role_in_the_older_form_is_known_and_setup_writes_todays(setup_file):
    today = role_policy(S, setup_file=setup_file, account=kit.ACCOUNT)
    assert setup_file_statements(older(today), kit.ACCOUNT).the_files is setup_file
    plan = plan_with(older(today), S)
    (put,) = writes(plan)
    assert plan.blocked == [] and plan.refused == [] and json.loads(put.parameters["PolicyDocument"]) == today
    assert plan.role_check == {"exists": True, "adds": [], "drops": []}


# ------------------------------------------------------------ each kind, with the role enforced

@pytest.fixture(params=["today's role", "the role before this job"])
def enforced(request):
    from tidewater_s3.web import S3Service, openapi_doc
    made, tool, judge = ER.build(check=False)
    if request.param == "the role before this job":
        judge.role = older(judge.role)
    service = S3Service(tool, None, open=True, tool_id=tool.s.plugin_id, openapi_doc=openapi_doc())

    def call(method: str, path: str, body: dict | None = None):
        return service.handle(method, path, {}, json.dumps(body).encode() if body is not None else b"")
    yield call, judge, made.aws.world
    judge.on = False
    made.close()


def test_an_access_point_is_made_and_removed(enforced):
    call, judge, world = enforced
    before = set(world.access_points)
    name = do(call, "create", **NEW["fields"])["bucket"]
    do(call, "access-point", name, **POINT["fields"])
    (point,) = {n for _, n in set(world.access_points) - before}
    do(call, "access-point", name, do="remove", point=point)
    assert set(world.access_points) == before and refused(judge) == set()


def test_an_express_bucket_is_made_and_deleted(enforced):
    call, judge, world = enforced
    name = do(call, "create", **{**NEW["fields"], "kind": "express", "zone": "use1-az4"})["bucket"]
    assert name in world.buckets
    do(call, "delete", name)
    assert name not in world.buckets and refused(judge) == set()


def test_a_table_bucket_is_made(enforced):
    call, judge, world = enforced
    do(call, "tables", do="new", name="web-lake", region=REGION, owner="web", environment="dev", sensitivity="internal",
       namespaces="a", file_removal="on")
    assert (REGION, "web-lake") in world.table_buckets and refused(judge) == set()
