"""An old key grant of someone who has no recorded access any more: the nightly check reports it, Remove takes it away, and a
key grant the tool did not make is never touched. Offline: sample
mode only."""

from __future__ import annotations

import copy
import json

import pytest
from test_key_grant_left import BOTH, READ, key_grants
from test_levels import (ACCOUNT, LOCKED, ME, ROLE, USER, card, cli_run, give, kms_for, live, nightly, planned, recorded, run,  # noqa: F401
                         sm, tool)

from tidewater_s3 import goback, undo
from tidewater_s3 import grants as GR
from tidewater_s3.check import check
from tidewater_s3.recipe import PlanRefused

OTHER = f"arn:aws:iam::{ACCOUNT}:role/other-app"


def leave(sm, who, level="read-write", folder=""):
    """Access given and removed, with the key grant still there, as an earlier build could leave it."""
    give(sm, LOCKED, who, level, folder)
    kept = [copy.deepcopy(g) for g in sm.aws.world.grants if g["GranteePrincipal"] == who]
    run(sm, planned(sm, LOCKED, who, level, folder, revoke=True))
    sm.aws.world.grants += kept


def old_key(entry):
    return [d["found"] for d in entry["differences"] if d["setting"] == GR.OLD_KEY]


@pytest.mark.parametrize("who", [ROLE, USER])
@pytest.mark.parametrize("folder", ["", "in"])
def test_the_check_reports_it_and_remove_takes_it_away(sm, who, folder):
    leave(sm, who, folder=folder)
    assert recorded(sm, LOCKED) == [] and key_grants(sm) == [(who, BOTH)]
    entry, result = nightly(sm, LOCKED)
    assert entry["status"] == "differs" and old_key(entry) == [who]
    assert f"tw-s3 revoke {LOCKED} {who} read --apply" in entry["message"] and LOCKED not in result.plans
    policy = live(sm, LOCKED)
    plan = run(sm, planned(sm, LOCKED, who, "read", revoke=True))
    assert [c.operation for c in plan.calls] == ["RevokeGrant"]
    assert "no access recorded on this bucket" in plan.notes[0]
    assert key_grants(sm) == [] and live(sm, LOCKED) == policy
    assert nightly(sm, LOCKED)[0]["status"] == "ok"
    with pytest.raises(PlanRefused, match="no matching grant"):
        planned(sm, LOCKED, who, "read", revoke=True)


def test_only_what_the_tool_made_is_found_or_taken(sm):
    leave(sm, ROLE)
    mine = next(g for g in sm.aws.world.grants if g["GranteePrincipal"] == ROLE)
    foreign = [{**copy.deepcopy(mine), **change, "GrantId": f"foreign-{i}", "GranteePrincipal": OTHER} for i, change in enumerate((
        {"Name": "made-by-hand"}, {"Name": ""}, {"Name": GR.key_prefix("another-bucket") + mine["Name"][-30:]},
        {"Constraints": {}}, {"Operations": ["Decrypt", "ReEncryptFrom"]}))]
    sm.aws.world.grants += foreign
    assert old_key(nightly(sm, LOCKED)[0]) == [ROLE]
    with pytest.raises(PlanRefused, match="no matching grant"):
        planned(sm, LOCKED, OTHER, "read", revoke=True)
    plan = planned(sm, LOCKED, ROLE, "read", revoke=True)
    assert [c.to_dict()["parameters"]["GrantId"] for c in plan.calls] == [mine["GrantId"]]


def test_somebody_with_recorded_access_is_not_an_old_one(sm):
    give(sm, LOCKED, ROLE, "read")
    leave(sm, USER)
    entry, _ = nightly(sm, LOCKED)
    assert old_key(entry) == [USER] and len(entry["differences"]) == 1
    with pytest.raises(PlanRefused, match="no matching grant"):      # the wrong level is still the wrong level
        planned(sm, LOCKED, ROLE, "write", revoke=True)


def test_two_old_ones_go_one_at_a_time_and_each_apply_ends_well(sm):
    leave(sm, ROLE)
    leave(sm, USER)
    assert old_key(nightly(sm, LOCKED)[0]) == [", ".join(sorted([ROLE, USER]))]
    give(sm, LOCKED, OTHER, "read")            # somebody else's change neither takes them nor ends "not as planned"
    run(sm, planned(sm, LOCKED, ROLE, "read", revoke=True))
    assert key_grants(sm) == sorted([(USER, BOTH), (OTHER, READ)])
    run(sm, planned(sm, LOCKED, USER, "read", revoke=True))
    assert key_grants(sm) == [(OTHER, READ)] and nightly(sm, LOCKED)[0]["status"] == "ok"


def test_undo_says_it_is_not_put_back(sm):
    leave(sm, ROLE)
    plan = planned(sm, LOCKED, ROLE, "read", revoke=True)
    with pytest.raises(PlanRefused, match="not put back"):
        goback._grant_back(sm.aws, ACCOUNT, sm.settings, plan)
    said = " ".join(undo.steps(plan, True))
    assert "not put back" in said and "tw-s3 grant" not in said


def test_a_key_that_cannot_be_read_does_not_cost_the_bucket_its_check(sm):
    class Refused(Exception):
        response = {"Error": {"Code": "AccessDeniedException", "Message": "no"}}

    class NoGrants:
        def __init__(self, inner):
            self.inner = inner

        def __getattr__(self, name):
            return getattr(self.inner, name)

        def list_grants(self, **kw):
            raise Refused("no")
    assert recorded(sm, LOCKED) == []
    result = check(sm.aws.s3, ACCOUNT, sm.settings, kms_for=lambda r: NoGrants(kms_for(sm)(r)))
    entry = next(b for b in result.buckets if b["bucket"] == LOCKED)
    assert entry["status"] == "ok" and "could not be looked for" in entry["message"]


def test_the_access_card_offers_remove_for_it(sm, tool):
    before = card(tool, LOCKED)
    assert not any(f["label"] == GR.OLD_KEY for f in before["facts"])
    leave(sm, ROLE)
    page = card(tool, LOCKED)
    assert [f["value"] for f in page["facts"] if f["label"] == GR.OLD_KEY] == [f"{ROLE}: no access recorded here"]
    button = next(a for a in page["actions"] if a["key"] == "remove-old-key-1")
    plan = tool.plan(button["plan"], ME)["plan"]
    assert [c["operation"] for c in plan["calls"]] == ["RevokeGrant"]


def test_needs_you_offers_remove_and_not_an_empty_repair_plan(sm, tool):
    leave(sm, ROLE)
    _, result = nightly(sm, LOCKED)
    sm.state.save_check(result.to_dict())
    item = next(n for n in tool.needs(ME, ME.id) if n["id"] == f"differs:{LOCKED}")
    assert "choices" not in item and ROLE in item["why"]
    assert [c["operation"] for c in tool.plan(item["action"]["plan"], ME)["plan"]["calls"]] == ["RevokeGrant"]
    assert '"remove-old-key"' in json.dumps(tool.page("buckets", {}, ME))


def test_the_command_line_takes_it_away(sm):
    leave(sm, ROLE)
    code, said = cli_run(sm, "revoke", LOCKED, ROLE, "read", "--apply")
    assert code == 0 and "no access recorded on this bucket" in said and key_grants(sm) == []
