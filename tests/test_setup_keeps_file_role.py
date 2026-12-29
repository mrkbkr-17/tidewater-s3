"""tw-s3 setup on a role the setup file made never takes away what only that file gives it.
Offline: a made-up account, no AWS, no sign-in.

How setup tells: by the role's own permissions as they are in AWS (setup.setup_file_statements), not by anything kept
on the computer. All four of the file's statements there: the file's role, kept. None, and no Sid only the file
writes: setup's own role, written exactly as before. Anything between: it cannot tell, so it stops and writes no
permissions (the safe way: nothing is taken away and nothing is added)."""

import json
from urllib.parse import quote

import pytest
from tidewater_s3.settings import from_dict
from tidewater_s3.setup import (
    FILE_ROLE_BUDGET, FILE_ROLE_KEPT, FILE_ROLE_UNSURE, POLICY_NAME, SETUP_ALLOWED, SETUP_FILE_EARLIER, allowed_actions, plan_setup,
    role_policy, setup_file_forms, setup_file_statements,
)
from tidewater_toolkit import testing as kit
from tidewater_toolkit.plan import ACCOUNT_PLACEHOLDER

ACCOUNT = kit.ACCOUNT
ROLE = "tidewater-buckets"
S = from_dict({"regions": ["us-east-1"]})
OWNERS_ON = from_dict({"regions": ["us-east-1"], "owner_directory": "identity-center"})

# The four statements, written out in full: what the setup file's role has and setup's own role lacks.
FOUR = [
    {"Sid": "FindOwnerDirectory", "Effect": "Allow", "Resource": "*", "Action": ["sso:ListInstances"]},
    {"Sid": "ReadOwnerDirectory", "Effect": "Allow",
     "Resource": ["arn:aws:identitystore::*:identitystore/*", "arn:aws:identitystore:::group/*",
                  "arn:aws:identitystore:::user/*"],
     "Action": ["identitystore:ListGroups", "identitystore:ListUsers"]},
    {"Sid": "ReadGroupMembers", "Effect": "Allow",
     "Resource": ["arn:aws:identitystore::*:identitystore/*", "arn:aws:identitystore:::*"],
     "Action": ["identitystore:ListGroupMemberships"]},
    {"Sid": "RequestNumbersAnyBucket", "Effect": "Allow", "Action": ["s3:PutMetricsConfiguration"],
     "Resource": "arn:aws:s3:::*", "Condition": {"StringEquals": {"s3:ResourceAccount": ACCOUNT}}},
]
# In the role of the setup files of 2026-12-25 and 26 only, and no part of how setup knows the file's role.
BUDGET = {"Sid": "ReadTidewaterBudget", "Effect": "Allow", "Action": ["budgets:ViewBudget"],
          "Resource": f"arn:aws:budgets::{ACCOUNT}:budget/tidewater-*"}
FIVE = {"s3:PutMetricsConfiguration", "sso:ListInstances", "identitystore:ListUsers", "identitystore:ListGroups",
        "identitystore:ListGroupMemberships"}
SIDS = sorted(st["Sid"] for st in FOUR)


def plan_with(live, settings=S):
    """Plan setup against a live role whose permissions are `live` (a dict, or IAM's encoded text)."""
    aws = kit.FakeAws(ACCOUNT, allow=SETUP_ALLOWED)
    iam = aws.stubber("iam")
    role = {"Path": "/", "RoleName": ROLE, "RoleId": "AROAEXAMPLEROLEID0001",
            "Arn": f"arn:aws:iam::{ACCOUNT}:role/{ROLE}", "CreateDate": "2026-01-01",
            "AssumeRolePolicyDocument": json.dumps({"Version": "2012-10-17", "Statement": [
                {"Effect": "Allow", "Principal": {"AWS": f"arn:aws:iam::{ACCOUNT}:root"}, "Action": "sts:AssumeRole"}]})}
    iam.add_response("get_role", {"Role": role}, {"RoleName": ROLE})
    iam.add_response("get_role_policy", {"RoleName": ROLE, "PolicyName": POLICY_NAME,
                                         "PolicyDocument": live if isinstance(live, str) else json.dumps(live)},
                     {"RoleName": ROLE, "PolicyName": POLICY_NAME})
    return plan_setup(settings, aws.client, ACCOUNT)


def writes(plan):
    return [c for c in plan.calls if c.operation == "PutRolePolicy" and c.parameters["PolicyName"] == POLICY_NAME]


def without(doc, *sids):
    return {**doc, "Statement": [st for st in doc["Statement"] if st.get("Sid") not in sids]}


def kept_line(plan):
    return [a for a in plan.already if "the setup file made this role" in a]


# ------------------------------------------------------------ setup after the setup file keeps the four

def test_the_files_role_as_the_file_wrote_it_is_left_alone_and_the_plan_says_so():
    plan = plan_with(role_policy(S, setup_file=True, account=ACCOUNT))
    assert writes(plan) == [] and plan.blocked == []
    assert kept_line(plan) == [FILE_ROLE_KEPT.format(name=ROLE)]
    assert plan.role_check["adds"] == [] and plan.role_check["drops"] == []
    assert f"role {ROLE}: its permissions are as they should be" in plan.already


@pytest.mark.parametrize("settings", [S, OWNERS_ON])
def test_when_setup_writes_the_files_role_the_four_are_in_what_it_writes_word_for_word(settings):
    """Something else in the role is behind (one statement of setup's gone), so setup writes the role: the four stay."""
    live = without(role_policy(settings, setup_file=True, account=ACCOUNT), "ListVpcs")
    plan = plan_with(live, settings)
    (put,) = writes(plan)
    written = json.loads(put.parameters["PolicyDocument"])
    assert [st for st in written["Statement"] if st.get("Sid") in SIDS] == FOUR[:3] + FOUR[3:]
    assert all(st in written["Statement"] for st in FOUR)
    assert written == role_policy(settings, setup_file=True, account=ACCOUNT)
    assert FIVE <= allowed_actions(written) and not (FIVE & set(plan.role_check["drops"]))
    assert plan.role_check == {"exists": True, "adds": ["ec2:DescribeVpcs"], "drops": []}
    assert kept_line(plan) == [FILE_ROLE_KEPT.format(name=ROLE)]
    sids = [st["Sid"] for st in written["Statement"] if "Sid" in st]
    assert len(sids) == len(set(sids))


def test_setup_adds_nothing_to_the_files_role_beyond_its_own_role_and_the_four():
    live = without(role_policy(S, setup_file=True, account=ACCOUNT), "ListVpcs")
    written = json.loads(writes(plan_with(live))[0].parameters["PolicyDocument"])
    assert [st for st in written["Statement"] if st not in FOUR] == role_policy(S, account=ACCOUNT)["Statement"]
    assert BUDGET not in written["Statement"]


@pytest.mark.parametrize("name", ["ReadTidewaterBudget", "Mine", None])
def test_an_older_role_that_may_read_the_budget_keeps_that_and_the_plan_says_so(name):
    older = role_policy(S, setup_file=True, account=ACCOUNT, budget=True)
    assert BUDGET in older["Statement"]
    if name == "ReadTidewaterBudget":       # as its file wrote it: nothing to write
        plan = plan_with(older)
        assert writes(plan) == [] and plan.blocked == [] and plan.role_check["drops"] == []
        assert kept_line(plan) == [FILE_ROLE_KEPT.format(name=ROLE) + FILE_ROLE_BUDGET]
    mine = {k: v for k, v in BUDGET.items() if k != "Sid"} | ({"Sid": name} if name else {})
    behind = without(older, "ListVpcs", "ReadTidewaterBudget")
    plan = plan_with({**behind, "Statement": [*behind["Statement"], mine]})
    (put,) = writes(plan)
    assert json.loads(put.parameters["PolicyDocument"]) == older and plan.role_check["drops"] == []
    assert kept_line(plan) == [FILE_ROLE_KEPT.format(name=ROLE) + FILE_ROLE_BUDGET]


def test_setups_own_role_is_never_given_the_budget():
    live = role_policy(S, account=ACCOUNT)
    plan = plan_with({**live, "Statement": [*live["Statement"], BUDGET]})
    (put,) = writes(plan)
    assert put.parameters["PolicyDocument"] == json.dumps(live) and kept_line(plan) == []


def test_the_role_is_known_as_iam_gives_it_back():
    """Encoded text, action names in another case and order, resources in another order, one value as a list."""
    doc = role_policy(S, setup_file=True, account=ACCOUNT)
    for st in doc["Statement"]:
        if st.get("Sid") == "ReadOwnerDirectory":
            st["Action"] = ["IdentityStore:listusers", "identitystore:ListGroups"]
            st["Resource"] = list(reversed(st["Resource"]))
        if st.get("Sid") == "RequestNumbersAnyBucket":
            st["Resource"] = [st["Resource"]]
        if st.get("Sid") == "FindOwnerDirectory":
            st["Action"] = "sso:ListInstances"
    assert setup_file_statements(quote(json.dumps(doc)), ACCOUNT) == (SIDS, [], [])
    assert kept_line(plan_with(quote(json.dumps(doc))))


# ------------------------------------------------------------ setup on its own install is as before

@pytest.mark.parametrize("settings", [S, OWNERS_ON])
def test_setups_own_role_is_not_taken_for_the_files(settings):
    """Also with the Owner list on: its two statements have the file's Sids but setup's own form."""
    assert setup_file_statements(role_policy(settings, ["example-data"], account=ACCOUNT), ACCOUNT) == ([], [], [])
    plan = plan_with(role_policy(settings, account=ACCOUNT), settings)
    assert writes(plan) == [] and plan.blocked == [] and plan.refused == [] and kept_line(plan) == []
    assert plan.role_check == {"exists": True, "adds": [], "drops": []}


@pytest.mark.parametrize("settings", [S, OWNERS_ON])
def test_setups_own_role_is_written_byte_for_byte_as_before(settings):
    plan = plan_with(without(role_policy(settings, account=ACCOUNT), "ListVpcs"), settings)
    (put,) = writes(plan)
    assert put.parameters["PolicyDocument"] == json.dumps(role_policy(settings, account=ACCOUNT))
    assert put.purpose == f"put back what {ROLE} may do (buckets only; never objects)"
    assert not (FIVE - allowed_actions(role_policy(settings, account=ACCOUNT))) & allowed_actions(put.parameters["PolicyDocument"])
    assert kept_line(plan) == [] and plan.blocked == []


def test_a_new_role_and_an_offline_plan_are_setups_own():
    plan = plan_setup(S, None, ACCOUNT)
    (put,) = writes(plan)
    assert put.parameters["PolicyDocument"] == json.dumps(role_policy(S, account=ACCOUNT))
    assert kept_line(plan) == [] and plan.blocked == []
    assert setup_file_statements(None, ACCOUNT) == ([], [], []) == setup_file_statements("not json", ACCOUNT)
    assert setup_file_statements({"Statement": "odd"}, ACCOUNT) == ([], [], [])


def test_a_role_from_a_setup_file_older_than_the_four_has_nothing_to_lose():
    """The file's role before 2026-12-23 was setup's role for the same settings: treated as setup's own, as it always was."""
    assert setup_file_statements(without(role_policy(S, setup_file=True, account=ACCOUNT), *SIDS), ACCOUNT) == ([], [], [])


# ------------------------------------------------------------ later forms of the four (finding 4 of the role read)

# Every form of the four a setup file was ever written with, oldest first, today's last. ONLY EVER ADD TO THIS LIST: a
# role out there keeps the form of the file it was made with.
FORMS = [
    [*FOUR[:3], {k: v for k, v in FOUR[3].items() if k != "Condition"}],       # 2026-12-23, commit 5f4de23
    FOUR,                                                                      # 2026-12-23, with the account condition
]


def by_sid(form):
    return sorted(form, key=lambda st: st["Sid"])


def test_the_four_never_change_without_the_list_of_earlier_forms_growing():
    known = [by_sid(form) for form in setup_file_forms(ACCOUNT)]                # today's first, then newest to oldest
    assert known[0] == by_sid(FORMS[-1]), (
        "one of the setup file's four statements changed: put the form it had at the end of setup.SETUP_FILE_EARLIER, "
        "and today's at the end of FORMS here")
    assert known == [by_sid(form) for form in reversed(FORMS)]
    assert len(SETUP_FILE_EARLIER) == len(FORMS) - 1


@pytest.mark.parametrize("form", range(len(FORMS)))
def test_a_role_from_every_setup_file_so_far_is_known_and_brought_to_todays_form(form):
    doc = without(role_policy(S, setup_file=True, account=ACCOUNT), *SIDS)
    live = {**doc, "Statement": [*doc["Statement"], *FORMS[form]]}
    assert setup_file_statements(live, ACCOUNT) == (SIDS, [], [])
    plan = plan_with(live)
    (put,) = writes(plan)
    assert plan.blocked == [] and kept_line(plan) and plan.role_check == {"exists": True, "adds": [], "drops": []}
    assert json.loads(put.parameters["PolicyDocument"]) == role_policy(S, setup_file=True, account=ACCOUNT)


def test_the_setup_files_role_needs_its_account_and_another_accounts_is_not_taken_for_it():
    assert ACCOUNT_PLACEHOLDER in json.dumps(role_policy(S, setup_file=True))      # never without a condition
    assert setup_file_statements(role_policy(S, setup_file=True, account="444455556666"), ACCOUNT).unsure


# ------------------------------------------------------------ the four under other names (finding 3): setup stops

@pytest.mark.parametrize("form", range(len(FORMS)))
@pytest.mark.parametrize("sids", [SIDS, SIDS[:1], SIDS[1:]])
@pytest.mark.parametrize("name", ["Mine", None])
def test_statements_under_other_names_stop_setup_and_nothing_is_taken_away(form, sids, name):
    doc = without(role_policy(S, setup_file=True, account=ACCOUNT), *SIDS)
    four = [{**{k: v for k, v in st.items() if k != "Sid"}, **({"Sid": name + st["Sid"]} if name else {})}
            if st["Sid"] in sids else st for st in FORMS[form]]
    found = setup_file_statements({**doc, "Statement": [*doc["Statement"], *four]}, ACCOUNT)
    assert found.renamed == sids and found.changed == [] and sorted([*found.there, *found.renamed]) == SIDS
    plan = plan_with({**doc, "Statement": [*doc["Statement"], *four]})
    (why,) = plan.blocked
    assert writes(plan) == [] and f"under another name: {', '.join(sids)}" in why and plan.role_check["drops"] == []


# ------------------------------------------------------------ a role it cannot classify: setup stops

def _changed(sid, **change):
    doc = role_policy(S, setup_file=True, account=ACCOUNT)
    return {**doc, "Statement": [{**st, **change} if st.get("Sid") == sid else st for st in doc["Statement"]]}


UNSURE = {
    "three of the four": without(role_policy(S, setup_file=True, account=ACCOUNT), "ReadGroupMembers"),
    "only request numbers": without(role_policy(S, setup_file=True, account=ACCOUNT), "FindOwnerDirectory", "ReadOwnerDirectory",
                                    "ReadGroupMembers"),
    "one of the four with another resource": _changed("ReadGroupMembers", Resource="*"),
    "one of the four under a condition": _changed("RequestNumbersAnyBucket", Condition={"Bool": {"aws:SecureTransport": "true"}}),
    "a Sid only the file writes, changed, on setup's own role": {**role_policy(S, account=ACCOUNT), "Statement": [
        *role_policy(S, account=ACCOUNT)["Statement"], {**FOUR[3], "Resource": "arn:aws:s3:::example-data"}]},
    "setup's Owner list statements beside the file's request numbers": {**role_policy(OWNERS_ON, account=ACCOUNT), "Statement": [
        *role_policy(OWNERS_ON, account=ACCOUNT)["Statement"], FOUR[3]]},
}


@pytest.mark.parametrize("case", list(UNSURE))
def test_a_role_it_cannot_tell_is_left_exactly_as_it_is_and_setup_stops(case):
    live = UNSURE[case]
    found = setup_file_statements(live, ACCOUNT)
    there, changed = found.there, found.changed
    assert found.unsure and changed and sorted(there + changed) == SIDS
    plan = plan_with(live)
    assert writes(plan) == []                                   # nothing taken away, nothing added
    (why,) = plan.blocked
    assert why in plan.refused and why.startswith(f"role {ROLE}: setup cannot tell whether the setup file made this role.")
    assert "Setup leaves the role’s permissions exactly as they are" in why and why.endswith("Then run setup again.")
    assert all(sid in why for sid in changed + there)
    assert plan.role_check["drops"] == [] and plan.role_check["unsure"] is True and kept_line(plan) == []
    assert f"role {ROLE}: its permissions are as they should be" not in plan.already


def test_the_stop_names_what_is_there_and_what_is_not():
    plan = plan_with(UNSURE["three of the four"])
    assert plan.blocked == [FILE_ROLE_UNSURE.format(
        name=ROLE, policy=POLICY_NAME,
        found="as the file writes them: FindOwnerDirectory, ReadOwnerDirectory, RequestNumbersAnyBucket; "
              "missing or changed: ReadGroupMembers")]
