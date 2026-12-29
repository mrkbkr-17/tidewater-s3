"""tw-s3 setup's role and trust checks against an in-memory IAM (no AWS calls): the role check's adds and drops
(case, IAM's encoded text, NotAction, odd documents), kept machine sign-in actions, trusted roles added by hand,
principals in another order, other policies on the role, and a settings file that is missing or unreadable."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import quote

import pytest
from tidewater_toolkit.aws import NO_PERMISSION
from test_cli_coverage import AccountAws, run
from test_setup_coverage import ACCOUNT, S, FakeAws, ops
from tidewater_s3 import cli, console_settings as CS
from tidewater_s3.cli import EXIT_FAILED, EXIT_OK
from tidewater_s3.settings import from_dict
from tidewater_s3.setup import (
    KEPT_TRUST_ACTIONS, NOBODY_NAMED, POLICY_NAME, SETUP_ALLOWED, _same_trust, allowed_actions, apply_setup, kept_trust_actions, machine_name,
    machine_statement, plan_setup, role_policy, trust_policy, trusted_principals,
)
from tidewater_s3.state import State

OTHER = "arn:aws:iam::111122223333:role/extra"
A = "arn:aws:iam::111122223333:role/a"
B = "arn:aws:iam::111122223333:role/b"


def doc_of(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


def made() -> FakeAws:
    """The narrow role made by setup, as it should be."""
    aws = FakeAws()
    assert apply_setup(plan_setup(S, aws.client, ACCOUNT), aws.client, ACCOUNT).status == "done"
    return aws


def live_policy(aws: FakeAws) -> dict[str, Any]:
    return json.loads(aws.roles[S.role_name]["inline"][POLICY_NAME])


def set_policy(aws: FakeAws, doc: Any) -> None:
    aws.roles[S.role_name]["inline"][POLICY_NAME] = doc if isinstance(doc, str) else json.dumps(doc)


def set_trust(aws: FakeAws, doc: dict[str, Any]) -> None:
    aws.roles[S.role_name]["trust"] = json.dumps(doc)


# ------------------------------------------------------------ the role check (adds and drops)

def test_a_role_as_setup_made_it_checks_clean():
    plan = plan_setup(S, made().client, ACCOUNT)
    assert ops(plan) == [] and plan.role_check == {"exists": True, "adds": [], "drops": []}


def test_no_role_yet_adds_everything_and_drops_nothing():
    plan = plan_setup(S, FakeAws().client, ACCOUNT)
    assert plan.role_check["exists"] is False and plan.role_check["drops"] == []
    assert set(plan.role_check["adds"]) == allowed_actions(role_policy(S))


def test_offline_plan_has_no_role_check():
    assert plan_setup(S, None, None).role_check is None


def test_action_names_in_another_case_are_the_same_permission():
    aws = made()
    text = json.dumps(live_policy(aws)).replace('"s3:CreateBucket"', '"S3:createBUCKET"')
    set_policy(aws, text)
    plan = plan_setup(S, aws.client, ACCOUNT)
    assert plan.role_check == {"exists": True, "adds": [], "drops": []}
    assert ops(plan) == [] and "role tidewater-buckets: its permissions are as they should be" in plan.already


def test_actions_in_another_order_are_the_same_policy():
    aws = made()
    doc = live_policy(aws)
    for st in doc["Statement"]:
        if isinstance(st.get("Action"), list):
            st["Action"].reverse()
    set_policy(aws, doc)
    assert ops(plan_setup(S, aws.client, ACCOUNT)) == []


def test_policy_as_iams_encoded_text_reads_its_actions():
    policy = role_policy(S)
    assert allowed_actions(quote(json.dumps(policy))) == allowed_actions(policy) == allowed_actions(json.dumps(policy))


def test_policy_answered_as_encoded_text_checks_clean():
    aws = made()

    class Encoded(FakeAws):
        pass
    real = aws.client

    def client(service: str, region: str) -> Any:
        c = real(service, region)
        if service != "iam":
            return c

        class Wrap:
            def __getattr__(self, name: str) -> Any:
                fn = getattr(c, name)
                if name != "get_role_policy":
                    return fn
                return lambda **kw: {**fn(**kw), "PolicyDocument": quote(json.dumps(fn(**kw)["PolicyDocument"]))}
        return Wrap()
    plan = plan_setup(S, client, ACCOUNT)
    assert plan.role_check == {"exists": True, "adds": [], "drops": []} and ops(plan) == []


def test_extra_actions_added_by_hand_are_drops_and_put_back():
    aws = made()
    doc = live_policy(aws)
    doc["Statement"].append({"Sid": "ByHand", "Effect": "Allow", "Action": ["ec2:RunInstances", "s3:GetObject"],
                             "Resource": "*"})
    set_policy(aws, doc)
    plan = plan_setup(S, aws.client, ACCOUNT)
    assert plan.role_check["drops"] == ["ec2:RunInstances", "s3:GetObject"] and plan.role_check["adds"] == []
    assert ops(plan) == ["PutRolePolicy"] and "put back" in plan.calls[0].purpose


def test_a_missing_permission_is_an_add():
    aws = made()
    doc = live_policy(aws)
    doc["Statement"] = [st for st in doc["Statement"] if st.get("Sid") != "ReadStorageNumbers"]
    set_policy(aws, doc)
    plan = plan_setup(S, aws.client, ACCOUNT)
    assert plan.role_check["adds"] == ["cloudwatch:GetMetricData"] and plan.role_check["drops"] == []


def test_not_action_added_by_hand_shows_as_a_drop():
    aws = made()
    doc = live_policy(aws)
    doc["Statement"].append({"Effect": "Allow", "NotAction": ["iam:*", "s3:GetObject"], "Resource": "*"})
    set_policy(aws, doc)
    plan = plan_setup(S, aws.client, ACCOUNT)
    assert plan.role_check["drops"] == ["all actions except iam:*, s3:GetObject"]
    assert ops(plan) == ["PutRolePolicy"]


def test_deny_statements_are_not_counted_as_allowed():
    assert allowed_actions({"Statement": [{"Effect": "Deny", "Action": "s3:*", "Resource": "*"}]}) == set()


@pytest.mark.parametrize("doc,want", [
    ({"Statement": {"Effect": "Allow", "Action": "s3:*"}}, {"s3:*"}),                 # one statement, not a list
    ({"Statement": [{"Effect": "Allow", "Action": ["a:B", 3, None]}]}, {"a:B"}),      # junk in the list
    ({"Statement": [{"Effect": "Allow", "Action": {"odd": 1}}]}, set()),               # a table, not a list
    ({"Statement": [{"Effect": "Allow", "NotAction": "s3:GetObject"}]}, {"all actions except s3:GetObject"}),
    ({"Statement": ["junk", 4]}, set()),
    ({"Statement": "junk"}, set()),
    ("not json", set()),
    ("%7Bbroken", set()),
    ([1, 2], set()),
    (None, set()),
    ({}, set()),
])
def test_odd_policy_documents_read_without_a_crash(doc, want):
    assert allowed_actions(doc) == want


def test_role_with_a_junk_policy_is_put_back_and_says_what_it_adds():
    aws = made()
    set_policy(aws, {"Version": "2012-10-17", "Statement": "junk"})
    plan = plan_setup(S, aws.client, ACCOUNT)
    assert ops(plan) == ["PutRolePolicy"] and plan.role_check["drops"] == []
    assert set(plan.role_check["adds"]) == allowed_actions(role_policy(S))


# ------------------------------------------------------------ other policies on the role (added by hand)

def test_policies_attached_by_hand_are_named_and_left_alone():
    aws = made()
    aws.roles[S.role_name]["attached"].add("arn:aws:iam::aws:policy/AdministratorAccess")
    aws.roles[S.role_name]["inline"]["by-hand"] = json.dumps({"Statement": []})
    plan = plan_setup(S, aws.client, ACCOUNT)
    others = ["arn:aws:iam::aws:policy/AdministratorAccess", "inline by-hand"]
    assert plan.role_check == {"exists": True, "adds": [], "drops": [], "others": others}
    assert ops(plan) == [] and not any("Detach" in o or "Delete" in o for o in ops(plan))
    assert any("also has arn:aws:iam::aws:policy/AdministratorAccess, inline by-hand, not from setup" in a
               for a in plan.already)


def test_other_policies_listed_across_pages():
    aws = made()
    real = aws.client

    def client(service: str, region: str) -> Any:
        c = real(service, region)
        if service != "iam":
            return c

        class Paged:
            def __getattr__(self, name: str) -> Any:
                return getattr(c, name)

            def list_attached_role_policies(self, RoleName: str, Marker: str | None = None) -> dict[str, Any]:
                return ({"AttachedPolicies": [{"PolicyArn": "arn:p1"}], "IsTruncated": True, "Marker": "m"}
                        if Marker is None else {"AttachedPolicies": [{"PolicyArn": "arn:p2"}, "junk"],
                                                "IsTruncated": False})

            def list_role_policies(self, RoleName: str, Marker: str | None = None) -> dict[str, Any]:
                return ({"PolicyNames": [POLICY_NAME, "x"], "IsTruncated": True, "Marker": "m"}
                        if Marker is None else {"PolicyNames": ["y", 5], "IsTruncated": True})   # no marker: stop
        return Paged()
    plan = plan_setup(S, client, ACCOUNT)
    assert plan.role_check["others"] == ["arn:p1", "arn:p2", "inline x", "inline y"]


@pytest.mark.parametrize("method", ["list_attached_role_policies", "list_role_policies"])
def test_other_policies_that_cannot_be_listed_say_so_and_the_plan_goes_on(method):
    aws = made()
    aws.fail[("iam", method)] = "AccessDenied"
    plan = plan_setup(S, aws.client, ACCOUNT)
    assert ops(plan) == [] and "others" not in plan.role_check
    assert "role tidewater-buckets: could not list its other policies, so they were not checked. " + NO_PERMISSION \
        in plan.already


def test_listing_other_policies_is_a_read_on_the_allow_list():
    assert "ListRolePolicies" in SETUP_ALLOWED["iam"] and "ListAttachedRolePolicies" in SETUP_ALLOWED["iam"]
    assert not any(op.startswith(("Detach", "DeleteRole")) for op in SETUP_ALLOWED["iam"])


def test_a_new_role_lists_no_other_policies():
    aws = FakeAws()
    aws.fail[("iam", "list_role_policies")] = "AccessDenied"   # never asked: there is no role yet
    plan = plan_setup(S, aws.client, ACCOUNT)
    assert "others" not in plan.role_check and not any("could not list" in a for a in plan.already)


# ------------------------------------------------------------ who may switch to the role

def test_a_trusted_role_added_by_hand_is_named_when_setup_takes_it_out():
    aws = made()
    doc = trust_policy(S, ACCOUNT)
    doc["Statement"][0]["Principal"]["AWS"] = [doc["Statement"][0]["Principal"]["AWS"], OTHER]
    set_trust(aws, doc)
    plan = plan_setup(S, aws.client, ACCOUNT)
    assert ops(plan) == ["UpdateAssumeRolePolicy"]
    assert plan.calls[0].purpose == f"set who may switch to {S.role_name} (no longer: {OTHER}; not in role_trusted)"
    assert apply_setup(plan, aws.client, ACCOUNT).status == "done"
    assert trusted_principals(json.loads(aws.roles[S.role_name]["trust"])) == [f"arn:aws:iam::{ACCOUNT}:root"]
    assert ops(plan_setup(S, aws.client, ACCOUNT)) == []


def test_a_trust_with_a_whole_statement_added_by_hand_is_set_back():
    aws = made()
    doc = trust_policy(S, ACCOUNT)
    doc["Statement"].append({"Effect": "Allow", "Principal": {"AWS": OTHER}, "Action": "sts:AssumeRole"})
    set_trust(aws, doc)
    plan = plan_setup(S, aws.client, ACCOUNT)
    assert ops(plan) == ["UpdateAssumeRolePolicy"] and OTHER in plan.calls[0].purpose


def test_a_trust_that_only_changed_its_action_does_not_name_anyone():
    aws = made()
    doc = trust_policy(S, ACCOUNT)
    doc["Statement"][0]["Action"] = ["sts:AssumeRole", "sts:GetFederationToken"]
    set_trust(aws, doc)
    plan = plan_setup(S, aws.client, ACCOUNT)
    assert plan.calls[0].purpose == f"set who may switch to {S.role_name}"


def test_trusted_roles_in_another_order_are_the_same_trust():
    s = from_dict({"regions": ["us-east-1"], "role_trusted": [A, B]})
    aws = FakeAws()
    apply_setup(plan_setup(s, aws.client, ACCOUNT), aws.client, ACCOUNT)
    doc = json.loads(aws.roles[s.role_name]["trust"])
    doc["Statement"][0]["Principal"]["AWS"].reverse()      # IAM may answer in its own order
    set_trust(aws, doc)
    plan = plan_setup(s, aws.client, ACCOUNT)
    assert "UpdateAssumeRolePolicy" not in ops(plan) and "role tidewater-buckets: there, trusted as set" in plan.already


def test_one_trusted_role_as_a_list_of_one_is_the_same_trust():
    doc = trust_policy(S, ACCOUNT)
    doc["Statement"][0]["Principal"]["AWS"] = [doc["Statement"][0]["Principal"]["AWS"]]
    assert _same_trust(doc, trust_policy(S, ACCOUNT))


def test_a_role_named_twice_in_the_settings_is_trusted_once():
    s = from_dict({"regions": ["us-east-1"], "role_trusted": [A, A, B]})
    assert trust_policy(s, ACCOUNT)["Statement"][0]["Principal"]["AWS"] == [A, B]
    s1 = from_dict({"regions": ["us-east-1"], "role_trusted": [A, A]})
    assert trust_policy(s1, ACCOUNT)["Statement"][0]["Principal"]["AWS"] == A


def test_a_role_taken_out_of_the_settings_is_named_on_the_next_run():
    s2 = from_dict({"regions": ["us-east-1"], "role_trusted": [A, B]})
    aws = FakeAws()
    apply_setup(plan_setup(s2, aws.client, ACCOUNT), aws.client, ACCOUNT)
    s1 = from_dict({"regions": ["us-east-1"], "role_trusted": [A]})
    plan = plan_setup(s1, aws.client, ACCOUNT)
    assert ops(plan) == ["UpdateAssumeRolePolicy"] and f"(no longer: {B}; not in role_trusted)" in plan.calls[0].purpose


@pytest.mark.parametrize("doc,want", [
    ({"Statement": [{"Effect": "Allow", "Principal": {"AWS": A}}]}, [A]),
    ({"Statement": {"Effect": "Allow", "Principal": {"AWS": [A, B, A, 3]}}}, [A, B]),
    ({"Statement": [{"Effect": "Deny", "Principal": {"AWS": A}}]}, []),
    ({"Statement": [{"Effect": "Allow", "Principal": "*"}]}, []),
    ({"Statement": [{"Effect": "Allow", "Principal": {"Service": "s3.amazonaws.com"}}]}, []),
    ({"Statement": [{"Effect": "Allow", "Principal": {"AWS": {"odd": 1}}}]}, []),
    ({"Statement": ["junk"]}, []),
    ("not json", []),
    (quote(json.dumps({"Statement": [{"Effect": "Allow", "Principal": {"AWS": A}}]})), [A]),
    (None, []),
])
def test_trusted_principals_of_odd_documents(doc, want):
    assert trusted_principals(doc) == want


# ------------------------------------------------------------ kept actions (machine sign-in)

@pytest.mark.parametrize("kept", [list(KEPT_TRUST_ACTIONS), ["sts:TagSession"], ["STS:SetSourceIdentity"]])
def test_kept_actions_with_an_extra_trusted_role_keep_the_actions_and_drop_the_role(kept):
    aws = made()
    doc = trust_policy(S, ACCOUNT)
    doc["Statement"][0]["Principal"]["AWS"] = [OTHER, doc["Statement"][0]["Principal"]["AWS"]]
    doc["Statement"][0]["Action"] = ["sts:AssumeRole", *kept]
    set_trust(aws, doc)
    plan = plan_setup(S, aws.client, ACCOUNT)
    assert ops(plan) == ["UpdateAssumeRolePolicy"] and OTHER in plan.calls[0].purpose
    sent = json.loads(plan.calls[0].parameters["PolicyDocument"])
    assert {a.lower() for a in sent["Statement"][0]["Action"]} == {"sts:assumerole", *(k.lower() for k in kept)}
    assert apply_setup(plan, aws.client, ACCOUNT).status == "done"
    again = plan_setup(S, aws.client, ACCOUNT)
    assert ops(again) == [] and any("keeps" in a and "machine sign-in" in a for a in again.already)


def test_kept_actions_in_their_own_statement_are_kept():
    live = {"Statement": [{"Effect": "Allow", "Principal": {"AWS": A}, "Action": "sts:AssumeRole"},
                          {"Effect": "Allow", "Principal": {"AWS": A}, "Action": "sts:TagSession"}]}
    assert kept_trust_actions(live) == ["sts:TagSession"]


def test_kept_actions_on_a_role_whose_policy_was_changed_by_hand_check_both():
    aws = made()
    doc = trust_policy(S, ACCOUNT, keep=KEPT_TRUST_ACTIONS)
    set_trust(aws, doc)
    pol = live_policy(aws)
    pol["Statement"].append({"Effect": "Allow", "Action": "iam:CreateUser", "Resource": "*"})
    set_policy(aws, pol)
    plan = plan_setup(S, aws.client, ACCOUNT)
    assert ops(plan) == ["PutRolePolicy"] and plan.role_check["drops"] == ["iam:CreateUser"]
    assert any("keeps sts:SetSourceIdentity, sts:TagSession" in a for a in plan.already)


# ------------------------------------------------------------ the role line in Settings > S3

def test_role_line_names_other_policies_when_nothing_else_differs():
    line = CS.role_line({"at": "2026-12-17T09:00:00Z", "exists": True, "adds": [], "drops": [],
                         "others": ["arn:aws:iam::aws:policy/AdministratorAccess"]})
    assert line["tone"] == "attention"
    assert line["line"].startswith("The role has what this version needs")
    assert "It also has 1 other set of permissions (policy) added by hand. Setup leaves it alone." in line["line"]
    assert line["details"] == "also has arn:aws:iam::aws:policy/AdministratorAccess"


def test_role_line_with_drops_and_others_lists_both():
    line = CS.role_line({"at": "t", "exists": True, "adds": [], "drops": ["ec2:RunInstances"],
                         "others": ["inline a", "inline b"]})
    assert "Setup would take away 1 added by hand" in line["line"] and "2 other sets of permissions" in line["line"]
    assert line["details"].splitlines() == ["takes away ec2:RunInstances", "also has inline a", "also has inline b"]


@pytest.mark.parametrize("others", ["junk", 3, None, []])
def test_role_line_with_odd_others_reads_as_none(others):
    line = CS.role_line({"at": "t", "exists": True, "adds": [], "drops": [], "others": others})
    assert line["tone"] == "ok"


def test_save_role_check_keeps_others_only_when_there_are_some(tmp_path):
    state = State(str(tmp_path / "s"))
    CS.save_role_check(state, "r", True, [], [])
    assert "others" not in state._read(CS.ROLE_CHECK_FILE)
    CS.save_role_check(state, "r", True, [], [], others=["inline x"])
    assert state._read(CS.ROLE_CHECK_FILE)["others"] == ["inline x"]


# ------------------------------------------------------------ tw-s3 setup from the command line

@pytest.fixture
def cli_settings(monkeypatch, tmp_path):
    s = from_dict({"regions": ["us-east-1"], "state_dir": str(tmp_path / "state"), "role_trusted": [A]})
    monkeypatch.setattr(cli.LAST_GOOD, "load", lambda path=None, **k: (s, "", []))
    return s


def test_cli_apply_keeps_other_policies_in_the_role_line(cli_settings):
    aws = AccountAws()
    assert run(["setup", "--apply"], aws)[0] == EXIT_OK
    aws.roles[cli_settings.role_name]["attached"].add("arn:aws:iam::aws:policy/ReadOnlyAccess")
    set_policy_doc = json.loads(aws.roles[cli_settings.role_name]["inline"][POLICY_NAME])
    set_policy_doc["Statement"].append({"Effect": "Allow", "Action": "ec2:*", "Resource": "*"})
    aws.roles[cli_settings.role_name]["inline"][POLICY_NAME] = json.dumps(set_policy_doc)
    code, out, _ = run(["setup"], aws)
    assert code == EXIT_OK and "also has arn:aws:iam::aws:policy/ReadOnlyAccess, not from setup" in out
    kept = State(cli_settings.state_dir)._read(CS.ROLE_CHECK_FILE)
    assert kept["drops"] == ["ec2:*"] and kept["others"] == ["arn:aws:iam::aws:policy/ReadOnlyAccess"]
    code, out, _ = run(["setup", "--apply"], aws)
    assert code == EXIT_OK and "Result: done." in out
    kept = State(cli_settings.state_dir)._read(CS.ROLE_CHECK_FILE)
    assert (kept["adds"], kept["drops"], kept["others"]) == ([], [], ["arn:aws:iam::aws:policy/ReadOnlyAccess"])


def test_cli_plan_names_a_trusted_role_it_takes_out(cli_settings):
    aws = AccountAws()
    run(["setup", "--apply"], aws)
    doc = trust_policy(cli_settings, ACCOUNT)
    doc["Statement"][0]["Principal"]["AWS"] = [OTHER, doc["Statement"][0]["Principal"]["AWS"]]
    aws.roles[cli_settings.role_name]["trust"] = json.dumps(doc)
    code, out, _ = run(["setup", "--json"], aws)
    calls = json.loads(out)["plan"]["calls"]
    assert code == EXIT_OK and [c["operation"] for c in calls] == ["UpdateAssumeRolePolicy"]
    assert f"no longer: {OTHER}" in calls[0]["purpose"]


# ------------------------------------------------------------ a settings file that is missing or unreadable

@pytest.fixture
def no_aws_reached(monkeypatch):
    import boto3

    def refused(*a, **k):
        raise AssertionError("reached for AWS")
    monkeypatch.setattr(boto3, "Session", refused)
    monkeypatch.setattr(boto3, "client", refused)


def test_setup_with_a_missing_settings_file_names_it_and_reaches_no_aws(no_aws_reached, tmp_path):
    missing = tmp_path / "nowhere" / "s3.toml"
    code, out, err = run(["setup", "--settings", str(missing), "--json"])
    doc = json.loads(out)
    assert code == EXIT_FAILED and doc["error"] == "settings" and str(missing) in doc["message"]


def test_setup_with_a_missing_settings_file_from_the_environment(no_aws_reached, tmp_path, monkeypatch):
    missing = tmp_path / "gone.toml"
    monkeypatch.setenv("TW_S3_SETTINGS", str(missing))
    code, out, _ = run(["setup", "--offline", "--json"])
    assert code == EXIT_FAILED and str(missing) in json.loads(out)["message"]


@pytest.mark.parametrize("content,word", [(b"\xff\xfe not text", "UTF-8"), (None, "folder"), (b"regions = [", "not valid TOML")])
def test_setup_with_an_unreadable_settings_file_says_why(no_aws_reached, tmp_path, content, word):
    p = tmp_path / "s3.toml"
    if content is None:
        p.mkdir()
    else:
        p.write_bytes(content)
    code, out, _ = run(["setup", "--settings", str(p), "--json"])
    doc = json.loads(out)
    assert code == EXIT_FAILED and doc["error"] == "settings" and str(p) in doc["message"] and word in doc["message"]


def test_setup_offline_with_no_settings_file_plans_with_the_defaults(no_aws_reached, tmp_path, monkeypatch):
    monkeypatch.delenv("TW_S3_SETTINGS", raising=False)
    monkeypatch.delenv("BUCKETS_SETTINGS", raising=False)
    monkeypatch.setenv("TW_S3_STATE_DIR", str(tmp_path / "state"))
    code, out, _ = run(["setup", "--offline", "--json"])
    doc = json.loads(out)
    assert code == EXIT_OK and [c["operation"] for c in doc["plan"]["calls"]] == ["CreateRole", "PutRolePolicy"]
    trust = doc_of(doc["plan"]["calls"][0]["parameters"]["AssumeRolePolicyDocument"])
    assert trust["Statement"][0]["Principal"]["AWS"].endswith(":root") and "role_check" not in doc["plan"]
    assert not (tmp_path / "state" / CS.ROLE_CHECK_FILE).exists()   # offline compares nothing, keeps nothing


def test_setup_with_a_settings_file_without_role_trusted_trusts_the_account(no_aws_reached, tmp_path):
    p = tmp_path / "s3.toml"
    p.write_text('regions = ["us-east-1"]\nstate_dir = "%s"\n' % (tmp_path / "state"), encoding="utf-8")
    code, out, _ = run(["setup", "--settings", str(p), "--account-id", "123456789012", "--json"])
    doc = json.loads(out)
    trust = doc_of(doc["plan"]["calls"][0]["parameters"]["AssumeRolePolicyDocument"])
    assert code == EXIT_OK and trust["Statement"][0]["Principal"]["AWS"] == "arn:aws:iam::123456789012:root"


# ------------------------------------------------------------ the other roles setup makes

@pytest.mark.parametrize("part", ["backups", "replication"])
def test_other_roles_read_errors_other_than_missing_stop_the_plan(part):
    from botocore.exceptions import ClientError
    aws = FakeAws()
    aws.fail[("iam", "get_role")] = "AccessDenied"
    with pytest.raises(ClientError):
        plan_setup(S, aws.client, ACCOUNT, **{part: True})


# ------------------------------------------------------------ a computer with its own sign-in: not the whole account beside it

COMPUTER = machine_statement(f"arn:aws:rolesanywhere:us-east-1:{ACCOUNT}:trust-anchor/ta-1", machine_name(S, "0a1b2c3d"))


def with_computer() -> FakeAws:
    """The role as an earlier version left it: the whole account, and a computer."""
    aws = made()
    doc = trust_policy(S, ACCOUNT, keep=KEPT_TRUST_ACTIONS)
    aws.roles[S.role_name]["trust"] = json.dumps({**doc, "Statement": [*doc["Statement"], COMPUTER]})
    return aws


def test_a_role_a_computer_uses_stops_trusting_the_whole_account_at_the_next_setup():
    aws = with_computer()
    plan = plan_setup(S, aws.client, ACCOUNT)
    assert ops(plan) == ["UpdateAssumeRolePolicy"] and f"no longer: arn:aws:iam::{ACCOUNT}:root" in plan.calls[0].purpose
    assert json.loads(plan.calls[0].parameters["PolicyDocument"])["Statement"] == [COMPUTER]
    assert apply_setup(plan, aws.client, ACCOUNT).status == "done" and ops(plan_setup(S, aws.client, ACCOUNT)) == []


def test_setup_stops_when_it_knows_nobody_who_may_use_the_role():
    aws = FakeAws()
    plan = plan_setup(S, aws.client, ACCOUNT, kms=True, named=True)
    assert plan.blocked == [NOBODY_NAMED] and apply_setup(plan, aws.client, ACCOUNT).status != "done" and not aws.roles
    # A computer that uses the role, or somebody named, is enough; offline nobody can say whether a computer does.
    assert not plan_setup(S, with_computer().client, ACCOUNT, named=True).blocked
    assert not plan_setup(from_dict({"regions": ["us-east-1"], "role_trusted": [A]}), aws.client, ACCOUNT, named=True).blocked
    assert not plan_setup(S, None, ACCOUNT, named=True).blocked


def test_people_named_in_role_trusted_stay_beside_the_computer():
    s = from_dict({"regions": ["us-east-1"], "role_trusted": [A]})
    doc = json.loads(plan_setup(s, with_computer().client, ACCOUNT).calls[0].parameters["PolicyDocument"])
    assert doc["Statement"][0]["Principal"] == {"AWS": A} and doc["Statement"][1] == COMPUTER
