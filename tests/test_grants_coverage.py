"""Grants and the people-and-groups checks, deeper: policy shapes as people write them by hand (one statement
object, junk entries, wildcards, NotAction, any case), missing and damaged sign-in roles and kept lists, and
refusals of every input shape. Pure functions and sample mode on made-up readings; no AWS calls."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest
from kept_people import kept as kept_list
from conftest import ACCOUNT
from tidewater_s3 import console_settings as CS
from tidewater_s3 import directory as D
from tidewater_s3 import grants as GR
from tidewater_s3 import owners as O
from tidewater_s3 import reach as R
from tidewater_s3 import sample as SM
from tidewater_s3.grants import Grant
from tidewater_s3.recipe import BucketRequest, PlanRefused, build_plan
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings, from_dict
from tidewater_s3.state import State, iso
from tidewater_s3.web import BucketsTool
from tidewater_toolkit.serve import Person

REGION = "us-east-1"
KEY = f"arn:aws:kms:{REGION}:{ACCOUNT}:key/example"
S = from_dict({"kms_keys": {REGION: KEY}})
ROLE_X = f"arn:aws:iam::{ACCOUNT}:role/team/x"
ROLE_Y = f"arn:aws:iam::{ACCOUNT}:role/team/y"
NOW = datetime(2026, 12, 17, 6, 0, tzinfo=timezone.utc)
PERSON = Person("sam-rivera", "admin")
OTHER = "9" * 12                                              # another account (made up)
SSO_ROLE = "AWSReservedSSO_DataEngineer_1a2b3c4d5e6f7a8b"     # Data engineers' sign-in role in the sample


def base():
    return build_plan(BucketRequest("sales", "reports", "dev", "internal", 90, REGION), S, ACCOUNT)


def found(plan, items, policy=None, kms=False):
    tags = {**plan.expected["tags"], **{g.sid: g.value for g in items}}
    doc = GR.policy(plan.bucket, list(items)) if policy is None else policy
    enc = {"algorithm": "aws:kms", "kms_key": KEY} if kms else {"algorithm": "AES256", "kms_key": None}
    return {"tags": tags, "policy": doc, "encryption": enc, **({"bucket_key": True} if kms else {})}


def access(plan, before, grant, revoke=False, kms_for=None, extra=None, settings=S):
    return GR.access_plan(ACCOUNT, settings, plan.bucket, REGION, before, grant, revoke, kms_for, extra)


def hand(bucket, **over):
    st = {"Sid": "Hand", "Effect": "Allow", "Principal": {"AWS": ROLE_Y}, "Action": "s3:GetObject",
          "Resource": f"arn:aws:s3:::{bucket}/*"}
    return {**st, **over}


def calls(plan):
    return [c.operation for c in plan.calls]


def put_policy(plan):
    return json.loads(next(c for c in plan.calls if c.operation == "PutBucketPolicy").parameters["Policy"])


# ------------------------------------------------------------------ policy_statements: every shape

@pytest.mark.parametrize("doc, n", [
    (None, 0), ({}, 0), ("text", 0), ([], 0), ({"Statement": None}, 0), ({"Statement": "x"}, 0),
    ({"Statement": {"Sid": "a"}}, 1), ({"Statement": [{"Sid": "a"}, "junk", 3, None, {"Sid": "b"}]}, 2),
    ({"Statement": 7}, 0),
])
def test_policy_statements_reads_every_shape(doc, n):
    out = GR.policy_statements(doc)
    assert len(out) == n and all(isinstance(s, dict) for s in out)


# ------------------------------------------------------------------ removing a grant: hand-written policies

def test_removing_a_grant_from_a_one_statement_policy_does_not_crash():
    p = base()
    x, y = Grant.parse(ROLE_X, "read"), Grant.parse(ROLE_Y, "write")
    before = found(p, [x, y], policy={"Version": "2012-10-17", "Statement": hand(p.bucket)})
    out = access(p, before, x, revoke=True)
    assert calls(out) == ["PutBucketPolicy", "PutBucketTagging"]
    assert "access rules (its policy) differ from the record" in " ".join(out.notes)
    sids = [s["Sid"] for s in put_policy(out)["Statement"]]
    assert y.sid in sids and x.sid not in sids and "Hand" not in sids


def test_removing_a_grant_with_junk_statements_does_not_crash():
    p = base()
    x, y = Grant.parse(ROLE_X, "read"), Grant.parse(ROLE_Y, "write")
    out = access(p, found(p, [x, y], policy={"Statement": None}), x, revoke=True)
    assert y.sid in [s["Sid"] for s in put_policy(out)["Statement"]]
    for statement in ("junk", 5, ["nested"]):      # not read, so not written over (test_policy_edges.py)
        with pytest.raises(PlanRefused, match="cannot read the bucket's policy"):
            access(p, found(p, [x, y], policy={"Statement": statement}), x, revoke=True)


def test_removing_never_puts_back_a_dropped_account_whatever_the_policy_shape():
    p = base()
    other = Grant.parse(OTHER, "read")
    x = Grant.parse(ROLE_X, "read")
    allowed = from_dict({"kms_keys": {REGION: KEY}, "grant_accounts": [OTHER]})
    tags = found(p, [x, other])["tags"]
    # The other account was dropped from grant_accounts and its statement is gone from a one-statement policy.
    before = {**found(p, [x, other]), "tags": tags, "policy": {"Statement": hand(p.bucket)}}
    with pytest.raises(PlanRefused) as e:
        access(p, before, x, revoke=True)
    assert "grant_accounts" in e.value.problems["principal"]
    # With it still allowed, the removal goes ahead.
    assert "PutBucketPolicy" in calls(access(p, before, x, revoke=True, settings=allowed))


def test_removing_with_no_policy_at_all_puts_the_rest_back():
    p = base()
    x, y = Grant.parse(ROLE_X, "read"), Grant.parse(ROLE_Y, "read")
    out = access(p, found(p, [x, y], policy={}), x, revoke=True)
    assert y.sid in [s["Sid"] for s in put_policy(out)["Statement"]]
    out = access(p, {**found(p, [x, y]), "policy": None}, x, revoke=True)
    assert calls(out)[0] == "PutBucketPolicy"


def test_adding_over_a_one_statement_policy_replaces_it_and_says_drift():
    p = base()
    x = Grant.parse(ROLE_X, "read")
    out = access(p, found(p, [], policy={"Statement": hand(p.bucket)}), x)
    assert calls(out) == ["PutBucketTagging", "PutBucketPolicy"]
    assert "access rules (its policy) differ from the record" in " ".join(out.notes)
    assert [s["Sid"] for s in put_policy(out)["Statement"]][-1] == x.sid


def test_adding_again_what_is_already_there_makes_no_calls():
    p = base()
    x = Grant.parse(ROLE_X, "read")
    assert calls(access(p, found(p, [x]), x)) == []


# ------------------------------------------------------------------ who can reach: policy shapes

def reach(plan, items=(), policy=None, tags=None):
    doc = found(plan, list(items), policy=policy)
    if tags is not None:
        doc["tags"] = tags
    return R.reach_from(doc, plan.bucket, REGION, S, None)


def test_reach_reads_a_one_statement_policy():
    p = base()
    doc = reach(p, policy={"Statement": hand(p.bucket)})
    e = [x for x in doc["entries"] if x["source"] == "policy"]
    assert len(e) == 1 and e[0]["who"] == ROLE_Y and e[0]["access"] == "read" and e[0]["where"] == "all objects"


def test_reach_skips_junk_statements():
    p = base()
    doc = reach(p, policy={"Statement": ["junk", None, 4, hand(p.bucket)]})
    assert [x["sid"] for x in doc["entries"] if x["source"] == "policy"] == ["Hand"]


def test_reach_finds_a_grant_in_a_one_statement_policy_and_none_missing():
    p = base()
    x = Grant.parse(ROLE_X, "read")
    st = x.statements(p.bucket)[0]
    doc = reach(p, [x], policy={"Statement": st})
    g = next(e for e in doc["entries"] if e["source"] == "grant")
    assert "note" not in g
    assert not [e for e in doc["entries"] if e["source"] == "policy"]


def test_reach_marks_a_grant_missing_from_a_policy_with_no_statements():
    p = base()
    x = Grant.parse(ROLE_X, "read")
    g = next(e for e in reach(p, [x], policy={"Statement": "x"})["entries"] if e["source"] == "grant")
    assert "missing from the policy" in g["note"]


@pytest.mark.parametrize("actions, words", [
    ("S3:*", "everything"), (["*"], "everything"), ("s3:Get*", "read, settings"),
    ("s3:*Object", "read, write, delete"), ("s3:List*", "list"), ("s3:Put*", "write, settings"),
    ("S3:GETOBJECT", "read"), ("s3:Delete*", "delete, settings"), ("kms:*", "read (key), write (key)"),
    ("ec2:*", "settings"), ("s3:GetObject?ersion", "read"), ([], "nothing"), (None, "nothing"),
    (["s3:GetObject", "s3:get*"], "read, settings"),
    ("s3:Get[Oo]bject*", "settings"),      # IAM has only * and ?: brackets are letters, so this opens no file
])
def test_access_words_reads_wildcards_and_any_case(actions, words):
    assert R.access_words(actions) == words


def test_a_wildcard_allow_to_anyone_is_public_and_said_in_words():
    p = base()
    st = hand(p.bucket, Principal="*", Action="s3:Get*", Sid="Open")
    doc = reach(p, policy={"Statement": [st]})
    e = next(x for x in doc["entries"] if x["sid"] == "Open")
    assert e["who"] == "anyone" and e["access"] == "read, settings" and e["public"]
    assert doc["notes"][0].startswith("Something here is open to anyone")


@pytest.mark.parametrize("over, who, access, public", [
    ({"Principal": {"AWS": ["*"]}}, "anyone", "read", True),
    ({"Principal": {"AWS": [ROLE_X, ROLE_Y]}}, f"{ROLE_X}, {ROLE_Y}", "read", False),
    ({"Principal": {"Service": "logging.s3.amazonaws.com"}}, "Service logging.s3.amazonaws.com", "read", False),
    ({"Principal": "*", "Condition": {"IpAddress": {"aws:SourceIp": "192.0.2.0/24"}}}, "anyone", "read", False),
    ({"Principal": "*", "Effect": "Deny"}, "anyone", "read", False),
    ({"NotAction": "s3:DeleteObject", "Action": None}, ROLE_Y, "everything except delete", False),
])
def test_reach_words_for_hand_written_statements(over, who, access, public):
    p = base()
    st = {k: v for k, v in hand(p.bucket, **over).items() if v is not None}
    e = next(x for x in reach(p, policy={"Statement": [st]})["entries"] if x["source"] == "policy")
    assert (e["who"], e["access"], e["public"]) == (who, access, public)


def test_reach_words_for_not_principal_and_not_resource():
    p = base()
    st = {"Sid": "Odd", "Effect": "Deny", "NotPrincipal": {"AWS": ROLE_X}, "Action": "s3:*",
          "NotResource": f"arn:aws:s3:::{p.bucket}/public/*"}
    e = next(x for x in reach(p, policy={"Statement": st})["entries"] if x["source"] == "policy")
    # NotPrincipal and NotResource turn the statement round: everyone but ROLE_X, everywhere but public/.
    assert e["who"] == f"anyone except {ROLE_X}" and e["access"] == "everything" and e["where"] == "all but public/"
    assert e["effect"] == "Deny" and e["public"] is False
    assert "denied" in R.text(reach(p, policy={"Statement": st}))


def test_reach_for_an_unmanaged_bucket_lists_grant_statements_as_policy():
    p = base()
    x = Grant.parse(ROLE_X, "read")
    doc = reach(p, [x], tags={})
    assert not doc["managed"] and [e["source"] for e in doc["entries"]] == ["policy"]
    assert doc["notes"][0].startswith("Not managed by this tool")


# ------------------------------------------------------------------ key policy shapes

class Kms:
    def __init__(self, policy):
        self.policy, self.calls = policy, []

    def describe_key(self, KeyId):
        self.calls.append(("describe_key", KeyId))
        return {"KeyMetadata": {"Arn": KEY}}

    def get_key_policy(self, **kw):
        self.calls.append(("get_key_policy", kw))
        return {"Policy": json.dumps(self.policy)}

    def list_grants(self, **kw):
        return {"Grants": []}


ROOT = {"Sid": "Root", "Effect": "Allow", "Principal": {"AWS": f"arn:aws:iam::{ACCOUNT}:root"}, "Action": "kms:*",
        "Resource": "*"}


def test_key_policy_with_junk_statements_is_read_and_junk_kept():
    p = base()
    person = Grant.parse(f"person:{ACCOUNT}:ana.ruiz", "read")
    state = GR.key_policy_state(Kms({"Statement": ["junk", ROOT]}), KEY, p.bucket)
    assert state["mine"] == []
    want = GR.key_statements(p.bucket, REGION, [person])
    call = GR.key_policy_call(state, p.bucket, want)
    doc = json.loads(call.parameters["Policy"])
    assert doc["Statement"][:2] == ["junk", ROOT] and doc["Statement"][2]["Sid"].endswith(person.sid)


def test_key_policy_with_no_statement_key_is_refused():
    p = base()
    person = Grant.parse(f"person:{ACCOUNT}:ana.ruiz", "read")
    state = GR.key_policy_state(Kms({"Version": "2012-10-17"}), KEY, p.bucket)
    with pytest.raises(PlanRefused, match="no statement of its own"):
        GR.key_policy_call(state, p.bucket, GR.key_statements(p.bucket, REGION, [person]))


def test_a_key_named_by_id_is_looked_up_to_its_arn():
    k = Kms({"Statement": [ROOT]})
    assert GR.key_policy_state(k, "example", "b")["key"] == KEY and k.calls[0] == ("describe_key", "example")


def test_key_statements_read_back_in_another_spelling_are_the_same():
    p = base()
    person = Grant.parse(f"person:{ACCOUNT}:ana.ruiz", "write")
    want = GR.key_statements(p.bucket, REGION, [person])
    back = json.loads(json.dumps(want))[0]
    back["Principal"] = "*"
    back["Action"] = list(reversed(back["Action"])) + [back["Action"][0]]
    back["Condition"] = {op: {k.upper(): v for k, v in keys.items()} for op, keys in back["Condition"].items()}
    back["Condition"]["StringLike"]["AWS:USERID"] = [back["Condition"]["StringLike"]["AWS:USERID"]]
    state = {"key": KEY, "policy": {"Statement": [ROOT, back]}, "mine": [back]}
    assert GR.key_policy_call(state, p.bucket, want) is None


def test_a_key_statement_of_another_bucket_with_a_look_alike_sid_is_not_mine():
    assert not GR.is_mine({"Sid": "TwS3-sales-TwGrantnothex"}, "sales")
    assert not GR.is_mine({"Sid": "TwS3-sales-x-TwGrant" + "a" * 24}, "sales")
    assert GR.is_mine({"Sid": "TwS3-sales-TwGrant" + "a" * 24}, "sales")
    assert not GR.is_mine("TwS3-sales-TwGrant" + "a" * 24, "sales") and not GR.is_mine(None, "sales")


# ------------------------------------------------------------------ refusals: every input shape

@pytest.mark.parametrize("principal, mode, folder, field", [
    (123456789012, "read", "", "principal"), (None, "read", "", "principal"), ([ROLE_X], "read", "", "principal"),
    (ROLE_X, ["read"], "", "mode"), (ROLE_X, None, "", "mode"), (ROLE_X, {"read": 1}, "", "mode"),
    (ROLE_X, "read", 5, "folder"), (ROLE_X, "read", None, "folder"), (ROLE_X, "read", ["a/"], "folder"),
    (ROLE_X, "READ", "", "mode"), (ROLE_X, "read ", "", "mode"), (ROLE_X, "", "", "mode"),
    ("", "read", "", "principal"), ("arn:aws:iam::12345678901:role/x", "read", "", "principal"),
    (f"arn:aws:iam::{ACCOUNT}:group/x", "read", "", "principal"), (f"arn:aws:sts::{ACCOUNT}:assumed-role/x/y", "read", "", "principal"),
    (f"arn:aws:iam::{ACCOUNT}:role/", "read", "", "principal"), (f"arn:aws:iam::{ACCOUNT}:role/a b", "read", "", "principal"),
    (ROLE_X, "read", "a//b/", "folder"), (ROLE_X, "read", "/data/", "folder"), (ROLE_X, "read", "../x", "folder"),
    (ROLE_X, "read", "da*ta", "folder"), (ROLE_X, "read", "a b", "folder"), (ROLE_X, "admin", "data/", "folder"),
    (f"person:{ACCOUNT}:", "read", "", "principal"), (f"person:{ACCOUNT}:a b", "read", "", "principal"),
    (f"person:{ACCOUNT}:" + "a" * 65, "read", "", "principal"), (f"person:{ACCOUNT}:ana", "replicate", "", "mode"),
    (f"group:{ACCOUNT}:g-1:role:", "read", "", "principal"), (f"group:{ACCOUNT}:g-1:role:a,b", "read", "", "principal"),
    (f"group:{ACCOUNT}:g_1:role:x", "read", "", "principal"), (f"group:{ACCOUNT}:g-1", "read", "", "principal"),
    (f"group:{ACCOUNT}:g-1:role:x", "replicate", "", "mode"),
])
def test_every_bad_input_is_a_refusal_never_a_crash(principal, mode, folder, field):
    with pytest.raises(PlanRefused) as e:
        Grant.parse(principal, mode, folder)
    assert field in e.value.problems


def test_request_grants_from_a_plan_file_of_the_wrong_shape_refuses():
    with pytest.raises(PlanRefused):
        GR.request_grants({"principals": [1, 2], "mode": "read"})
    with pytest.raises(PlanRefused):
        GR.request_grants({"principal": None, "mode": "read"})
    with pytest.raises(PlanRefused):
        GR.request_grants({"principal": ROLE_X, "mode": "read", "folder": 3})


@pytest.mark.parametrize("folder, kept", [("data", "data/"), ("data/", "data/"), ("a/b.c/d=e_f-g", "a/b.c/d=e_f-g/"),
                                          ("", "")])
def test_folders_are_kept_with_one_slash(folder, kept):
    g = Grant.parse(ROLE_X, "read", folder)
    assert g.folder == kept and g.value.endswith(kept or "/")


def test_an_account_number_is_its_root_and_names_the_account():
    g = Grant.parse(OTHER, "replicate")
    assert g.principal == f"arn:aws:iam::{OTHER}:root" and g.account == OTHER
    with pytest.raises(PlanRefused, match="grant_accounts"):
        g.validate(ACCOUNT, S)
    g.validate(ACCOUNT, from_dict({"grant_accounts": [OTHER]}))
    with pytest.raises(PlanRefused, match="this account only"):
        Grant.parse(OTHER, "admin").validate(ACCOUNT, from_dict({"grant_accounts": [OTHER]}))


def test_people_and_groups_of_another_account_are_refused_even_if_listed():
    allowed = from_dict({"grant_accounts": [OTHER]})
    for p in (f"person:{OTHER}:ana", f"group:{OTHER}:g-1:role:r"):
        with pytest.raises(PlanRefused, match="another account"):
            Grant.parse(p, "read").validate(ACCOUNT, allowed)


@pytest.mark.parametrize("value", ["", "one", "a b", "a b c d", " a b c", "a  b c"])
def test_a_grant_tag_that_is_not_three_words_is_invalid(value):
    with pytest.raises(PlanRefused) as e:
        GR.grants({"TwGrantX": value})
    assert e.value.problems["grants"].startswith(("invalid access tag.", "access tag changed by hand.")) or \
        "principal" in e.value.problems or "mode" in e.value.problems


def test_a_grant_tag_under_the_wrong_key_is_changed_by_hand():
    g = Grant.parse(ROLE_X, "read")
    with pytest.raises(PlanRefused, match="changed by hand"):
        GR.grants({"TwGrant" + "0" * 24: g.value})
    with pytest.raises(PlanRefused, match="changed by hand"):
        GR.grants({g.sid: g.value.replace(" /", " data/")})
    assert GR.grants({g.sid: g.value, "Other": "x y z"}) == [g]


def test_remove_when_nothing_matches_or_level_differs_is_refused():
    p = base()
    x = Grant.parse(ROLE_X, "read")
    with pytest.raises(PlanRefused, match="no matching grant"):
        access(p, found(p, [x]), Grant.parse(ROLE_X, "write"), revoke=True)
    with pytest.raises(PlanRefused, match="no matching grant"):
        access(p, found(p, [x]), Grant.parse(ROLE_X, "read", "data"), revoke=True)


def test_a_person_given_a_new_level_replaces_the_old_and_another_folder_stays():
    p = base()
    old = Grant.parse(f"person:{ACCOUNT}:ana", "read")
    elsewhere = Grant.parse(f"person:{ACCOUNT}:ana", "read", "data")
    new = Grant.parse(f"person:{ACCOUNT}:ana", "read-write")
    out = access(p, found(p, [old, elsewhere]), new, extra={"who": "Ana Ruiz"})
    tags = out.expected["tags"]
    assert old.sid not in tags and elsewhere.sid in tags and new.sid in tags
    assert "This replaces Ana Ruiz's Read access there." in out.notes


def test_a_role_given_a_new_level_has_that_one_unless_both_are_kept():
    p = base()
    old, new = Grant.parse(ROLE_X, "read"), Grant.parse(ROLE_X, "write")
    tags = access(p, found(p, [old]), new).expected["tags"]
    assert old.sid not in tags and new.sid in tags
    tags = access(p, found(p, [old]), new, extra={"keep": True}).expected["tags"]
    assert old.sid in tags and new.sid in tags


# ------------------------------------------------------------------ group grants: words and policy

def test_a_group_grant_names_its_role_at_any_path():
    g = Grant.parse(f"group:{ACCOUNT}:g-1:role:{SSO_ROLE}", "read", "data")
    cond = g.sign_in_condition()
    assert cond["ArnLike"]["aws:PrincipalArn"] == [f"arn:aws:iam::{ACCOUNT}:role/{SSO_ROLE}",
                                                   f"arn:aws:iam::{ACCOUNT}:role/*/{SSO_ROLE}"]
    assert "StringLike" not in cond and cond["StringEquals"] == {"aws:PrincipalAccount": ACCOUNT}
    st = g.statements("b")
    assert st[1]["Condition"]["StringLike"]["s3:prefix"] == ["data/", "data/*"]
    assert "StringLike" not in st[0]["Condition"]          # the object statement does not carry the folder test
    assert g.words("Data engineers") == "Everyone in group Data engineers can list and read objects, in folder data/."


def test_a_group_grant_on_a_role_named_role_is_an_older_permission_set_grant():
    g = Grant.parse(f"group:{ACCOUNT}:g-1:role", "read")
    assert g.sign_in_role == "" and g.permission_sets == ("role",)


def test_a_group_plan_without_members_says_so_and_with_one_person():
    p = base()
    g = Grant.parse(f"group:{ACCOUNT}:g-1:role:{SSO_ROLE}", "read")
    notes = " ".join(access(p, found(p, []), g, extra={"who": "Data"}).notes)
    assert "people who leave lose it." in notes and "today" not in notes
    notes = " ".join(access(p, found(p, []), g, extra={"who": "Data", "members": ["ana"]}).notes)
    assert "1 person in it today." in notes


def test_a_group_grant_keeps_a_members_own_grant_at_another_level_and_names_it():
    p = base()
    own = Grant.parse(f"person:{ACCOUNT}:ana", "admin")
    g = Grant.parse(f"group:{ACCOUNT}:g-1:role:{SSO_ROLE}", "read")
    out = access(p, found(p, [own]), g, extra={"who": "Data", "members": ["ana"], "member_names": [""]})
    assert own.sid in out.expected["tags"]
    assert "ana keeps their own Admin grant there as well." in out.notes


def test_removing_a_group_says_people_with_their_own_keep_it():
    p = base()
    g = Grant.parse(f"group:{ACCOUNT}:g-1:role:{SSO_ROLE}", "read")
    out = access(p, found(p, [g]), g, revoke=True, extra={"who": "Data"})
    assert out.notes[0] == "Everyone in group Data loses Read access in the whole bucket (people with their own grant keep it)."


# ------------------------------------------------------------------ sign-in roles: trust policy shapes

def role(trust, path="/", name="r"):
    return {"RoleName": name, "Path": path, "AssumeRolePolicyDocument": trust}


@pytest.mark.parametrize("trust, kind", [
    ({"Statement": {"Effect": "Allow", "Principal": {"Federated": "arn:p"}, "Action": "STS:AssumeRoleWithSAML"}}, "saml"),
    ({"Statement": [{"Effect": "Allow", "Principal": {"Federated": "arn:p"},
                     "Action": ["sts:TagSession", "sts:assumerolewithwebidentity"]}]}, "web"),
    ({"Statement": [{"Effect": "Allow", "Principal": {"Federated": "arn:p"}, "Action": None}]}, ""),
    ({"Statement": [{"Effect": "Allow", "Principal": {"Federated": "arn:p"}, "Action": 5}]}, ""),
    ({"Statement": [{"Effect": "Deny", "Principal": {"Federated": "arn:p"}, "Action": "sts:AssumeRoleWithSAML"}]}, ""),
    ({"Statement": [{"Effect": "Allow", "Principal": "*", "Action": "sts:AssumeRoleWithSAML"}]}, ""),
    ({"Statement": [{"Effect": "Allow", "Principal": {"Federated": ""}, "Action": "sts:AssumeRoleWithSAML"}]}, ""),
    ({"Statement": ["junk", {"Effect": "Allow", "Principal": {"Federated": "x"}, "Action": "sts:AssumeRoleWithSAML"}]},
     "saml"),
    ({"Statement": "junk"}, ""), ("%7Bnot json", ""), ("[]", ""), (None, ""), (42, ""),
])
def test_sign_in_kind_for_every_trust_shape(trust, kind):
    assert D._sign_in_kind(role(trust)) == kind


def test_identity_center_roles_by_path_and_a_missing_path():
    assert D._sign_in_kind(role(None, path="/aws-reserved/sso.amazonaws.com/eu-west-1/")) == "identity-center"
    assert D._sign_in_kind({"RoleName": "x", "Path": None}) == ""
    assert D._sign_in_kind({}) == ""


def test_role_labels_are_cut_to_80():
    long = D.role_label("AWSReservedSSO_" + "P" * 90 + "_0123456789abcdef")
    assert len(long) == 80 and long == "P" * 80          # a long permission set name leaves no room for the kind
    assert len(D.role_label("r" * 100, "saml")) == 80
    assert D.role_label("plain") == "plain (role sign-in)"
    assert D.role_label("ops", "identity-center") == "ops (Identity Center)"


class Iam:
    def __init__(self, pages):
        self.pages = pages

    def get_paginator(self, name):
        pages = self.pages

        class P:
            def paginate(self):
                return pages
        return P()


def test_read_sign_in_roles_cuts_at_the_most_and_skips_nameless_and_its_own():
    saml = {"Statement": {"Effect": "Allow", "Principal": {"Federated": "x"}, "Action": "sts:AssumeRoleWithSAML"}}
    roles = [role(saml, name=f"r{i:03d}") for i in range(D.MAX_ROLES + 3)]
    roles += [role(saml, name=""), role(saml, name="tool")]
    out = D.read_sign_in_roles(Iam([{"Roles": roles[:100]}, {"Roles": roles[100:]}, {}]), ("tool",))
    assert out["cut"] and len(out["roles"]) == D.MAX_ROLES
    assert "tool" not in [r["name"] for r in out["roles"]] and "" not in [r["name"] for r in out["roles"]]


# ------------------------------------------------------------------ kept lists: damaged files

def state(tmp_path):
    return State(tmp_path, clock=lambda: NOW.timestamp())


DAMAGED_DIRECTORIES = [
    {"people": [], "groups": "x", "group_match": None},
    {"people": [3, "x", {"name": "Ana"}, {"name": 1, "sign_in": "a", "tag": "a", "pick": "p"}], "groups": {"sales": ["Sales"]}},
    {"at": 12, "tried": [], "error": {"x": 1}, "store": None},
]


@pytest.mark.parametrize("doc", DAMAGED_DIRECTORIES)
def test_a_damaged_kept_directory_reads_as_text_tables(tmp_path, doc):
    st = state(tmp_path)
    st._write(D.DIRECTORY_FILE, doc)
    kept = D.cached(st)
    assert kept["people"] == []
    for k in ("groups", "group_match"):
        assert isinstance(kept[k], dict)
        assert all(isinstance(a, str) and isinstance(b, str) for a, b in kept[k].items())
    for k in ("at", "tried", "error", "store"):
        assert k not in kept or isinstance(kept[k], str)
    # Every reader of the list copes.
    s = from_dict({"owner_directory": "identity-center"})
    O.owner_names(s, kept)
    O.known_owners(s, None, "Ana", "ana", directory=kept)
    assert D.name_for(kept, "ana") == "" and D.group_name_for(kept, "g-1") == ""
    CS.group_fields(from_dict({"owner_directory": "identity-center", "group_grants": True}), {"groups": kept["groups"]})
    CS.status_lines(s, st, directory=kept)


def test_a_kept_directory_that_is_not_an_object_is_none(tmp_path):
    st = state(tmp_path)
    for doc in ([], "x", 3):
        st._write(D.DIRECTORY_FILE, doc)
        assert D.cached(st) is None


def test_a_damaged_kept_time_is_read_again(tmp_path):
    st = state(tmp_path)
    st._write(D.DIRECTORY_FILE, {"at": 12, "people": {}, "groups": {}})
    s = from_dict({"owner_directory": "identity-center"})
    read = []

    def client_for(service):
        read.append(service)
        raise RuntimeError("offline")
    doc = D.refresh(s, st, client_for)
    assert read and doc["error"] == "could not read Identity Center" and doc["tried"] == iso(NOW.timestamp())


def test_name_for_and_group_name_for_read_lists_of_the_wrong_shape():
    kept = {"people": "x", "group_match": "x", "groups": []}
    assert D.name_for(kept, "ana") == "" and D.group_name_for(kept, "g") == ""
    assert D.name_for(kept_list(("Ana Ruiz", "ana")), " ANA ") == "Ana Ruiz (ana)"
    assert D.name_for({"people": []}, "ana") == ""
    assert D.group_name_for(None, "g") == "" and D.name_for({}, "ana") == ""


DAMAGED_ROLES = [
    {"at": iso(NOW.timestamp()), "roles": "AWSReservedSSO_x"},
    {"at": iso(NOW.timestamp()), "roles": {"name": "x"}},
    {"at": iso(NOW.timestamp()), "roles": 7},
    {"at": iso(NOW.timestamp()), "roles": ["x", None, {"name": 3}, {"name": ""}, {"kind": "saml"},
                                           {"name": "ok", "kind": 5}]},
    {"at": 3, "tried": {}, "error": [], "roles": None},
]


@pytest.mark.parametrize("doc", DAMAGED_ROLES)
def test_damaged_kept_roles_read_as_name_and_kind_text(tmp_path, doc):
    st = state(tmp_path)
    st._write(D.ROLES_FILE, doc)
    kept = D.cached_roles(st)
    assert all(set(r) == {"name", "kind"} and isinstance(r["name"], str) and r["name"] and isinstance(r["kind"], str)
               for r in kept["roles"])
    for k in ("at", "tried", "error"):
        assert k not in kept or isinstance(kept[k], str)
    s = from_dict({"owner_directory": "identity-center", "group_grants": True})
    fields = CS.group_fields(s, {"groups": {"sales": "Sales"}, "roles": kept})
    assert len(fields) == 1
    CS.groups_line(s, {"groups": {"sales": "Sales"}}, kept)


def test_kept_roles_keep_good_entries_and_give_missing_kinds_as_empty(tmp_path):
    st = state(tmp_path)
    st._write(D.ROLES_FILE, {"at": "t", "roles": [{"name": "ok", "kind": 5}, {"name": "a", "kind": "saml"}, "x"]})
    assert D.cached_roles(st)["roles"] == [{"name": "ok", "kind": ""}, {"name": "a", "kind": "saml"}]
    st._write(D.ROLES_FILE, ["x"])
    assert D.cached_roles(st) is None


def test_refresh_roles_off_or_with_no_iam_or_negative_age(tmp_path):
    st = state(tmp_path)
    assert D.refresh_roles(from_dict({}), st, lambda: pytest.fail("read")) is None
    on = from_dict({"group_grants": True})
    assert D.refresh_roles(on, st, None) is None
    future = iso(NOW.timestamp() + 7200)                   # a kept time ahead of the clock is read again
    st._write(D.ROLES_FILE, {"at": future, "roles": [{"name": "old", "kind": "saml"}]})
    trust = {"Statement": {"Effect": "Allow", "Principal": {"Federated": "x"}, "Action": "sts:AssumeRoleWithSAML"}}
    doc = D.refresh_roles(on, st, lambda: Iam([{"Roles": [role(trust, name="new")]}]))
    assert doc["roles"] == [{"name": "new", "kind": "saml"}] and doc["at"] == iso(NOW.timestamp())


# ------------------------------------------------------------------ missing roles in the console (sample mode)

@pytest.fixture
def sample(tmp_path, monkeypatch):
    import boto3

    def no_session(*a, **k):
        raise AssertionError("sample mode made a boto3 session")
    monkeypatch.setattr(boto3, "Session", no_session)
    monkeypatch.setattr(boto3, "client", no_session)
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path / "state")
    sm.state.clock = lambda: NOW.timestamp()  # Keep the role cache on the same clock as the sample.
    yield sm
    sm.close()


@pytest.fixture
def tool(sample):
    return BucketsTool(sample.settings, sample.aws, sample.state, clock=lambda: NOW.timestamp())


def plain(sample):
    return next(n for n in sample.aws.world.buckets if n.startswith("chen-li-"))


def add(tool, bucket, who, level="read"):
    return tool.plan({"action": "grant", "bucket": bucket, "fields": {"who": who, "level": level, "folder": ""}},
                     PERSON)


@pytest.mark.parametrize("doc", DAMAGED_ROLES[:4])
def test_a_damaged_kept_role_list_refuses_a_group_as_its_role_is_not_listed(tool, sample, doc):
    sample.state._write(D.ROLES_FILE, doc)
    with pytest.raises(PlanRefused) as e:
        add(tool, plain(sample), "group/data-engineers")
    assert "is not in this account's sign-in roles any more" in e.value.problems["who"]
    # The settings page still opens, and offers the group's role as not in the last list.
    sec = next(s for s in tool.manifest(names=True)["settings"]["sections"] if s["key"] == "groups")
    assert sec["fields"]
    tool.settings_doc()


@pytest.mark.parametrize("doc", [
    {"at": iso(NOW.timestamp()), "roles": [], "error": "could not read IAM roles"},
    {"at": iso(NOW.timestamp()), "roles": [], "cut": True},
])
def test_a_role_list_that_failed_or_was_cut_never_refuses_the_mapped_role(tool, sample, doc):
    sample.state._write(D.ROLES_FILE, doc)
    planned = add(tool, plain(sample), "group/data-engineers")
    assert planned["plan"]["request"]["principal"].endswith(f":role:{SSO_ROLE}")


def test_a_role_list_never_read_does_not_refuse(tool, sample, monkeypatch):
    monkeypatch.setattr(tool, "_sign_in_roles", lambda: None)
    assert add(tool, plain(sample), "group/data-engineers")["plan"]["request"]["principal"].endswith(SSO_ROLE)


def test_a_role_gone_shows_in_the_settings_choice_as_not_in_the_last_list(tool, sample, monkeypatch):
    monkeypatch.setattr(SM, "SAMPLE_ROLES", [r for r in SM.SAMPLE_ROLES if r["RoleName"] != SSO_ROLE])
    sec = next(s for s in tool.manifest(names=True)["settings"]["sections"] if s["key"] == "groups")
    field = next(f for f in sec["fields"] if f["key"] == "group_role_data_engineers")
    assert {"value": SSO_ROLE, "label": f"{SSO_ROLE} (not in the account's last list)"[:80]} in field["choices"]


@pytest.mark.parametrize("doc", DAMAGED_DIRECTORIES)
def test_a_damaged_kept_directory_never_breaks_the_access_card_or_form(tool, sample, doc):
    sample.state._write(D.DIRECTORY_FILE, {**doc, "at": iso(NOW.timestamp())} if "at" not in doc else doc)
    name = plain(sample)
    page = tool.page(f"buckets/{name}/who", {}, PERSON)
    assert page["facts"]
    form = tool.form("s3_bucket_access", {"bucket": name}, PERSON)
    assert any(f["key"] == "who" for f in form["fields"])
    tool.settings_doc()
    tool.page("buckets", {}, PERSON)
