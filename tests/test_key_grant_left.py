"""A replaced grant that stopped part-way on a bucket with its own key: the old key grant goes with the next Give or Remove
(finding 4 of the security read). Offline: sample mode only."""

from __future__ import annotations

import pytest
from test_levels import LOCKED, ROLE, USER, give, nightly, planned, recorded, run, sm  # noqa: F401

from tidewater_s3 import grants as GR
from tidewater_s3.apply import run_calls

LEFT = "stopped part-way and left an old permission on the bucket's encryption key"


def key_grants(sm, bucket=LOCKED):
    """(who, operations) of this bucket's key grants, as KMS lists them."""
    found = [g for g in sm.aws.world.grants if g.get("Name", "").startswith(GR.key_prefix(bucket))]
    return sorted((g["GranteePrincipal"], tuple(sorted(g["Operations"]))) for g in found)


def stop_after(sm, plan, operation):
    """The plan's calls up to and with this one, as an apply that stopped behind it."""
    last = [c.operation for c in plan.calls].index(operation) + 1
    kms = sm.aws.client("kms", plan.region)
    done = run_calls(plan.calls[:last], lambda c: kms if c.service == "kms" else sm.aws.s3(plan.region), sleep=lambda s: None)
    assert done.ok


BOTH, READ = ("Decrypt", "GenerateDataKey"), ("Decrypt",)


@pytest.mark.parametrize("stop", ["PutBucketTagging", "CreateGrant"])
@pytest.mark.parametrize("who", [ROLE, USER])
def test_giving_the_level_again_takes_the_old_key_grant_away(sm, who, stop):
    give(sm, LOCKED, who, "read-write")
    stop_after(sm, planned(sm, LOCKED, who, "read"), stop)
    assert (who, BOTH) in key_grants(sm)
    plan = run(sm, planned(sm, LOCKED, who, "read"))
    assert sum(LEFT in n for n in plan.notes) == 1
    assert key_grants(sm) == [(who, READ)] and nightly(sm, LOCKED)[0]["status"] == "ok"


@pytest.mark.parametrize("stop", ["PutBucketTagging", "CreateGrant"])
@pytest.mark.parametrize("who", [ROLE, USER])
def test_remove_after_the_stop_leaves_no_key_grant(sm, who, stop):
    give(sm, LOCKED, who, "read-write")
    stop_after(sm, planned(sm, LOCKED, who, "read"), stop)
    plan = run(sm, planned(sm, LOCKED, who, "read", revoke=True))
    assert any(LEFT in n for n in plan.notes)
    assert key_grants(sm) == [] and recorded(sm, LOCKED) == []


def test_only_the_same_grantees_unrecorded_key_grants_go(sm):
    """The role's recorded grant in a folder, a key grant made by hand and another grantee's leftover all stay."""
    give(sm, LOCKED, ROLE, "read-write", "in")
    give(sm, LOCKED, USER, "read-write")
    stop_after(sm, planned(sm, LOCKED, USER, "read"), "CreateGrant")
    kms = sm.aws.client("kms", planned(sm, LOCKED, ROLE, "read").region)
    kms.create_grant(KeyId="x", Name="made-by-hand", GranteePrincipal=ROLE, Operations=["Decrypt"])
    plan = planned(sm, LOCKED, ROLE, "read")
    assert not any(LEFT in n for n in plan.notes) and not any(c.operation == "RevokeGrant" for c in plan.calls)
    # A change to the one it belongs to takes exactly one key grant: the leftover.
    plan = run(sm, planned(sm, LOCKED, USER, "read"))
    assert [c.operation for c in plan.calls].count("RevokeGrant") == 1
    assert key_grants(sm) == sorted([(ROLE, BOTH), (USER, READ)])
    assert any(g.get("Name") == "made-by-hand" for g in sm.aws.world.grants)


def test_a_replacement_that_did_not_stop_says_nothing_of_it(sm):
    give(sm, LOCKED, ROLE, "read-write")
    plan = give(sm, LOCKED, ROLE, "read")
    assert not any(LEFT in n for n in plan.notes)
    assert [c.operation for c in plan.calls].count("RevokeGrant") == 1 and key_grants(sm) == [(ROLE, READ)]
