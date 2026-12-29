import json

import pytest
from conftest import ACCOUNT
from tidewater_s3.plan import ACCOUNT_PLACEHOLDER, Plan, PlanError
from tidewater_s3.recipe import BucketRequest, build_plan
from tidewater_s3.settings import Settings

REQ = BucketRequest("sales", "exports", "dev", "internal", 90)


def test_round_trip_through_a_file(tmp_path):
    plan = build_plan(REQ, Settings(), ACCOUNT)
    f = plan.write(tmp_path / "p.json")
    again = Plan.read(f)
    assert again == plan and again.checksum == plan.checksum
    assert json.loads(f.read_text())["checksum"].startswith("sha256:")


def test_a_hand_edited_plan_is_refused(tmp_path):
    f = build_plan(REQ, Settings(), ACCOUNT).write(tmp_path / "p.json")
    data = json.loads(f.read_text())
    data["calls"][1]["parameters"]["PublicAccessBlockConfiguration"]["BlockPublicPolicy"] = False
    f.write_text(json.dumps(data))
    with pytest.raises(PlanError, match="changed after it was made"):
        Plan.read(f)


@pytest.mark.parametrize("change, words", [
    ({"kind": "something-else"}, "not a Tidewater S3 plan"),
    ({"version": 99}, "made by a newer tw-s3"),
])
def test_wrong_kind_or_version(change, words):
    data = {**build_plan(REQ, Settings(), ACCOUNT).to_dict(), **change}
    with pytest.raises(PlanError, match=words):
        Plan.from_dict(data)


def test_unreadable_files(tmp_path):
    with pytest.raises(PlanError, match="not found"):
        Plan.read(tmp_path / "missing.json")
    (tmp_path / "x.json").write_text("{")
    with pytest.raises(PlanError, match="not JSON"):
        Plan.read(tmp_path / "x.json")


def test_account_is_filled_in_everywhere_and_only_once():
    plan = build_plan(REQ, Settings(), None)
    bound = plan.with_account(ACCOUNT)
    text = json.dumps(bound.to_dict())
    assert ACCOUNT_PLACEHOLDER not in text
    assert bound.bucket == "sales-dev-use1-ab12"
    assert json.loads(bound.calls[6].parameters["Policy"])["Statement"][0]["Resource"][0].endswith(bound.bucket)
    assert not any("account ID" in n for n in bound.notes)
    assert bound.with_account(ACCOUNT) is bound
    with pytest.raises(PlanError, match="different AWS account"):
        bound.with_account("444455556666")
    with pytest.raises(PlanError, match="12 digits"):
        plan.with_account("123")


def test_preview_shows_policy_as_json():
    shown = build_plan(REQ, Settings(), ACCOUNT).shown()
    policy_call = next(c for c in shown["calls"] if c["operation"] == "PutBucketPolicy")
    assert isinstance(policy_call["parameters"]["Policy"], dict)
