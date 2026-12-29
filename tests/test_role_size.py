"""Setup's own role stays within the length IAM takes: the list of managed buckets is cut by the policy's real length, and
the plan says which buckets are left out and what to do. Offline."""

from __future__ import annotations

import json

import pytest
from test_setup_coverage import ACCOUNT, FakeAws, ops
from test_setup_keeps_file_role import plan_with
from tidewater_s3 import setup
from tidewater_s3.settings import from_dict
from tidewater_s3.setup import (
    POLICY_NAME, ROLE_POLICY_MAX, ROLE_POLICY_ROOM, allowed_actions, apply_setup, managed_that_fit, plan_setup, role_policy,
)

KEY = "arn:aws:kms:{}:" + ACCOUNT + ":key/11111111-2222-3333-4444-55555555abcd"
PLAIN = from_dict({"regions": ["us-east-1"]})
ONE_KEY = from_dict({"regions": ["us-east-1"], "kms_keys": {"us-east-1": KEY.format("us-east-1")}})
TWO_KEYS = from_dict({"regions": ["us-east-1", "eu-west-1"],
                      "kms_keys": {r: KEY.format(r) for r in ("us-east-1", "eu-west-1")}})


def names(count: int, length: int) -> list[str]:
    return [f"b{i:04d}".ljust(length, "x") for i in range(count)]


def length(policy: dict) -> int:
    """As IAM counts it: without the white space."""
    return len(json.dumps(policy, separators=(",", ":")))


def account_with(buckets: list[str], settings) -> FakeAws:
    aws = FakeAws()
    for name in buckets:
        aws.buckets[name] = {"owner": ACCOUNT, "region": "us-east-1", "tags": {"ManagedBy": settings.managed_by}, "policy": None}
    return aws


def role_sent(plan) -> dict:
    return json.loads(next(c for c in plan.calls if c.operation == "PutRolePolicy" and c.parameters["PolicyName"] == POLICY_NAME)
                      .parameters["PolicyDocument"])


@pytest.mark.parametrize("settings", [PLAIN, ONE_KEY, TWO_KEYS])
@pytest.mark.parametrize("size", [5, 19, 40, 63])
def test_the_list_holds_as_many_as_fit_and_not_one_more(settings, size):
    every = names(400, size)
    fit = managed_that_fit(settings, every, ACCOUNT)
    most = ROLE_POLICY_MAX - ROLE_POLICY_ROOM
    assert fit == every[:len(fit)] and 0 < len(fit) < 400
    assert length(role_policy(settings, fit, account=ACCOUNT)) <= most
    assert length(role_policy(settings, every[:len(fit) + 1], account=ACCOUNT)) > most


def test_a_list_that_fits_is_left_whole():
    assert managed_that_fit(ONE_KEY, names(20, 19), ACCOUNT) == names(20, 19)
    assert managed_that_fit(ONE_KEY, [], ACCOUNT) == []


def test_a_role_with_no_room_at_all_names_no_bucket(monkeypatch):
    monkeypatch.setattr(setup, "ROLE_POLICY_MAX", 1000)
    assert managed_that_fit(ONE_KEY, names(3, 19), ACCOUNT) == []


def test_setup_sends_a_role_iam_takes_and_names_each_bucket_left_out():
    every = names(100, 19)      # under the old cut at 150, and over what IAM takes
    assert length(role_policy(ONE_KEY, every, account=ACCOUNT)) > ROLE_POLICY_MAX
    aws = account_with(every, ONE_KEY)
    plan = plan_setup(ONE_KEY, aws.client, ACCOUNT)
    sent = role_sent(plan)
    assert length(sent) <= ROLE_POLICY_MAX - ROLE_POLICY_ROOM
    named = [r.removeprefix("arn:aws:s3:::") for st in sent["Statement"] if st.get("Sid") == "ManagedBucketsOnly" for r in st["Resource"]]
    out = every[len(named):]
    assert named == every[:len(named)] and out
    assert plan.refused == [f"{len(out)} of 100 managed buckets do not fit in the role, because AWS limits its length: turn "
                            f"request metrics on or off for {', '.join(out)} in the S3 console instead, with a filter named "
                            "EntireBucket"]
    assert plan.blocked == []       # setup still makes the rest
    # The role gains no right: the same actions as with one bucket.
    assert allowed_actions(sent) == allowed_actions(role_policy(ONE_KEY, every[:1], account=ACCOUNT))
    # A second run finds the role as it should be, and still says who is left out.
    apply_setup(plan, aws.client, ACCOUNT)
    again = plan_setup(ONE_KEY, aws.client, ACCOUNT)
    assert "PutRolePolicy" not in ops(again) and again.refused == plan.refused


def test_the_setup_files_role_leaves_no_bucket_out(monkeypatch):
    monkeypatch.setattr(setup, "_managed_buckets", lambda *a: names(400, 19))
    plan = plan_with(role_policy(PLAIN, setup_file=True, account=ACCOUNT), PLAIN)
    assert not [r for r in plan.refused if "do not fit" in r]
