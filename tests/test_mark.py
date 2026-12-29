"""One mark for what S3 makes, ManagedBy = tidewater-s3, and what was made with tidewater-buckets goes on as it was.
Offline: made-up data, and a stand-in for AWS's simulator."""
from __future__ import annotations

import json
from dataclasses import replace

import pytest

from tidewater_s3 import mark, setup
from tidewater_s3.change import plan_change, plan_fix
from tidewater_s3.check import check
from tidewater_s3.connect import tpl
from tidewater_s3.settings import Settings, load_settings

from test_tables import sm  # noqa: F401  (a fixture)

ACCOUNT = "111122223333"
ROLE = f"arn:aws:iam::{ACCOUNT}:role/tidewater-buckets"
NEW, OLD = "tidewater-s3", "tidewater-buckets"


class Iam:
    def __init__(self, answer):
        self.answer, self.asked = answer, []

    def simulate_principal_policy(self, **kw):
        self.asked.append(kw)
        if isinstance(self.answer, Exception):
            raise self.answer
        return {"EvaluationResults": [{"EvalActionName": "s3express:CreateBucket", "EvalDecision": self.answer}]}


class Aws:
    def __init__(self, answer):
        self.iam = Iam(answer)

    def client(self, service, region):
        assert service == "iam"
        return self.iam


@pytest.fixture
def connected(tmp_path):
    mark._asked.clear()
    return Settings(state_dir=str(tmp_path), role_arn=ROLE, account_id=ACCOUNT)


def test_new_things_get_the_old_mark_until_the_role_allows_the_new_one(connected):
    assert mark.in_effect(connected).managed_by == OLD          # connected with an earlier setup file: nothing kept
    aws = Aws("implicitDeny")
    assert mark.learn(connected, aws, ACCOUNT).managed_by == OLD
    assert mark.learn(connected, aws, ACCOUNT).managed_by == OLD and len(aws.iam.asked) == 1       # not at every plan
    aws.iam.answer = "allowed"                                  # its stack was updated; the nightly check asks
    assert mark.learn(connected, aws, ACCOUNT, again=True).managed_by == NEW
    assert mark.in_effect(connected).managed_by == NEW          # kept
    asked = aws.iam.asked[-1]
    assert asked["PolicySourceArn"] == ROLE and asked["ActionNames"] == ["s3express:CreateBucket"]
    assert {"ContextKeyName": "aws:RequestTag/ManagedBy", "ContextKeyValues": [NEW], "ContextKeyType": "string"} in asked["ContextEntries"]
    aws.iam.answer = "implicitDeny"                             # an earlier file put back
    assert mark.learn(connected, aws, ACCOUNT, again=True).managed_by == OLD


def test_no_answer_changes_nothing(connected):
    assert mark.learn(connected, Aws(RuntimeError("AccessDenied")), ACCOUNT, again=True).managed_by == OLD
    mark.learn(connected, Aws("allowed"), ACCOUNT, again=True)
    assert mark.learn(connected, Aws(RuntimeError("Throttling")), ACCOUNT, again=True).managed_by == NEW
    mark.forget(connected, ROLE)                                # connected again, or disconnected
    assert mark.in_effect(connected).managed_by == OLD
    (mark._file(connected)).write_text("{damaged")
    assert mark.in_effect(connected).managed_by == OLD


def test_without_a_role_or_with_an_own_mark_nothing_is_asked(connected):
    aws = Aws("allowed")
    assert mark.learn(replace(connected, role_arn=""), aws, ACCOUNT).managed_by == NEW
    own = replace(connected, managed_by="platform-team")
    assert mark.learn(own, aws, ACCOUNT, again=True) == own and own.marks == ("platform-team",) and aws.iam.asked == []


def test_a_settings_file_from_before_reads_as_the_same_tool(tmp_path):
    path = tmp_path / "settings.toml"
    path.write_text(f'managed_by = "{OLD}"\nstate_dir = "{tmp_path}"\nrole_arn = "{ROLE}"\n')
    s = load_settings(str(path), {})
    assert s.managed_by == OLD and s.marks == (NEW, OLD)


@pytest.mark.parametrize("setup_file", [False, True])
def test_only_the_mark_changes_in_the_permissions(setup_file):
    """No action, resource or other condition is new: with the old mark alone the text is the one from before."""
    s = Settings(scan_buckets=("made-up",))
    now = json.dumps(setup.role_policy(s, setup_file=setup_file, account=ACCOUNT))
    named = [st["Sid"] for st in json.loads(now)["Statement"] if "/ManagedBy" in json.dumps(st)]
    assert named[:2] == ["CreateDirectoryBucket", "ManagedDirectoryBuckets"] and set(named[2:]) <= {
        "MakeBackupPlans", "ChangeOwnBackupPlans", "StartScans", "ChangeScans"}
    assert now.count(f'["{NEW}", "{OLD}"]') == len(named) and now.count(f'"{NEW}"') == len(named)
    own = json.dumps(setup.role_policy(replace(s, managed_by="own"), setup_file=setup_file, account=ACCOUNT))
    assert now.replace(f'["{NEW}", "{OLD}"]', '"own"') == own


def test_the_setup_file_takes_both_marks():
    text = json.dumps(tpl.role_rules())
    # High-speed buckets, and backup plans, limited by the tag as well.
    assert text.count(f'"aws:RequestTag/ManagedBy": ["{NEW}", "{OLD}"]') == 2
    assert text.count(f'"aws:ResourceTag/ManagedBy": ["{NEW}", "{OLD}"]') == 2


def _old(sm):
    """One of the made-up buckets, as one made with the old mark."""
    aws, s = sm.aws, sm.settings
    name = next(b["bucket"] for b in check(aws.s3, aws.account_id(), s).buckets if b["status"] == "ok"
                and "TwEmptying" not in {t["Key"] for t in aws.world.buckets[b["bucket"]]["config"]["tagging"]["TagSet"]})
    for t in aws.world.buckets[name]["config"]["tagging"]["TagSet"]:
        if t["Key"] == "ManagedBy":
            t["Value"] = OLD
    return aws, s, name


def test_a_bucket_with_the_old_mark_is_ours_and_is_not_tagged_again(sm):  # noqa: F811
    aws, s, name = _old(sm)
    assert s.managed_by == NEW
    entry = next(b for b in check(aws.s3, aws.account_id(), s).buckets if b["bucket"] == name)
    assert entry["status"] == "ok", entry
    assert plan_fix(aws.s3(entry["region"]), aws.account_id(), s, name, entry["region"]).calls == ()
    plan = plan_change(aws.s3, aws.account_id(), s, name, description="new words")
    call = next(c for c in plan.calls if c.operation == "PutBucketTagging")
    assert {t["Key"]: t["Value"] for t in call.parameters["Tagging"]["TagSet"]}["ManagedBy"] == OLD


def test_what_setup_made_is_known_by_either_mark():
    s = Settings()
    assert mark.setup_mark(s) == f"{NEW}/setup" and mark.setup_marks(s) == (f"{NEW}/setup", f"{OLD}/setup")
    assert mark.setup_mark(replace(s, managed_by=OLD)) == f"{NEW}/setup"
