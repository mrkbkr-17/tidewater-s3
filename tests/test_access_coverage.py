"""Access, grants, KMS key use, who can reach and the people and groups list: the refusals and edge paths the
other tests did not reach. Pure functions, made-up plans and small stand-ins for KMS, Access Analyzer, Identity
Center and IAM; no AWS calls."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from urllib.parse import quote

import pytest
from conftest import ACCOUNT
from tidewater_s3 import access as A
from tidewater_s3 import directory as D
from tidewater_s3 import grants as GR
from tidewater_s3 import openness as O
from tidewater_s3 import reach as R
from tidewater_s3.grants import Grant
from tidewater_s3.recipe import BucketRequest, PlanRefused, build_plan
from tidewater_s3.settings import Settings, from_dict
from tidewater_s3.state import State

REGION = "us-east-1"
KEY = f"arn:aws:kms:{REGION}:{ACCOUNT}:key/example"
S = from_dict({"kms_keys": {REGION: KEY}})
ROLE = f"arn:aws:iam::{ACCOUNT}:role/team/example"
OTHER = "9" * 12
NOW = datetime(2026, 12, 17, 1, 0, tzinfo=timezone.utc).timestamp()


def recipe():
    return build_plan(BucketRequest("sales", "reports", "dev", "internal", 90, REGION), S, ACCOUNT)


def before(base, *, grants=(), policy=None, kms=False):
    tags = {**base.expected["tags"], **{g.sid: g.value for g in grants}}
    doc = GR.policy(base.bucket, list(grants)) if policy is None else policy
    enc = {"algorithm": "aws:kms", "kms_key": KEY} if kms else {"algorithm": "AES256", "kms_key": None}
    return {"tags": tags, "policy": doc, "encryption": enc, **({"bucket_key": True} if kms else {})}


def plan(base, grant, *, revoke=False, kms_for=None, settings=S, found=None, extra=None):
    return GR.access_plan(ACCOUNT, settings, base.bucket, REGION, found or before(base), grant, revoke, kms_for, extra)


class Kms:
    """KMS stand-in: describe_key for an alias, list_grants in pages, the key policy."""

    def __init__(self, pages=(), policy=None):
        self.pages, self.policy, self.calls = list(pages) or [{"Grants": []}], policy, []

    def describe_key(self, KeyId):
        self.calls.append(("describe_key", KeyId))
        return {"KeyMetadata": {"Arn": KEY}}

    def list_grants(self, **kw):
        self.calls.append(("list_grants", kw))
        return self.pages[len([c for c in self.calls if c[0] == "list_grants"]) - 1]

    def get_key_policy(self, **kw):
        self.calls.append(("get_key_policy", kw))
        return {"Policy": json.dumps(self.policy)}


# ------------------------------------------------------------------ Grant.parse and the grant tags

def test_admin_is_for_the_whole_bucket():
    with pytest.raises(PlanRefused, match="Admin is for the whole bucket"):
        Grant.parse(ROLE, "admin", "data/in")
    assert Grant.parse(ROLE, "admin", "").folder == ""


def test_a_grant_over_the_tag_size_is_refused():
    long_role = f"arn:aws:iam::{ACCOUNT}:role/" + "/".join(["abcdefghij"] * 22) + "/etl"
    with pytest.raises(PlanRefused, match="grant exceeds the bucket tag size limit"):
        Grant.parse(long_role, "read")


def test_grant_tags_with_the_wrong_shape_or_changed_by_hand_are_refused():
    g = Grant.parse(ROLE, "read", "data")
    with pytest.raises(PlanRefused, match="invalid access tag"):
        GR.grants({g.sid: f"{ROLE} read"})
    with pytest.raises(PlanRefused, match="changed by hand"):
        GR.grants({g.sid: f"{ROLE} write data/"})          # the tag's value no longer matches its key
    with pytest.raises(PlanRefused, match="changed by hand"):
        GR.grants({GR.PREFIX + "0" * 24: g.value})
    assert GR.grants({g.sid: g.value, "Other": "x y"}) == [g]


def test_a_bucket_policy_over_20_kib_is_refused():
    doc = {"Version": "2012-10-17", "Statement": [{"Sid": "x" * 21000}]}
    with pytest.raises(PlanRefused, match="over the 20 KB S3 allows"):
        GR.policy_call("b", ACCOUNT, doc)


def test_with_grants_leaves_a_plan_without_grants_as_it_is():
    base = recipe()
    assert GR.with_grants(base, base.expected["tags"], S) is base


# ------------------------------------------------------------------ KMS grants and key policies

def test_key_grants_are_read_in_pages_through_an_alias():
    bucket = "b"
    g = Grant.parse(ROLE, "read")
    spec = GR.key_spec(bucket, g)
    mine = {"GrantId": "g2", **spec, "Operations": ["Decrypt"]}
    other = {"GrantId": "g1", "Name": "someone-else", "Operations": ["Decrypt"]}
    lookalike = {"GrantId": "g3", "Name": GR.key_prefix(bucket) + "TwGrantnothex", "Operations": ["Decrypt"]}
    kms = Kms([{"Grants": [other], "Truncated": True, "NextMarker": "m1"}, {"Grants": [mine, lookalike]}])
    state = GR.key_state(kms, f"arn:aws:kms:{REGION}:{ACCOUNT}:alias/data", bucket)
    assert state["key"] == KEY and list(state["entries"]) == ["g2"]
    assert kms.calls[2] == ("list_grants", {"KeyId": KEY, "Marker": "m1"})


def test_normal_form_sorts_lists_of_statements_and_one_item_lists():
    assert O._normal([{"b": 1}, {"a": 1}]) == [{"a": 1}, {"b": 1}]
    assert O._normal([{"a": [1]}]) == {"a": 1}
    st = {"Sid": "s", "Principal": "*", "Condition": {"StringEquals": {"AWS:X": ["v"]}, "Null": "odd"}}
    assert GR.normal_statement(st) == {"Sid": "s", "Principal": {"AWS": "*"},
                                       "Condition": {"StringEquals": {"aws:x": "v"}, "Null": "odd"}}


def test_key_policy_with_one_statement_not_a_list_is_read_and_kept():
    bucket = "b"
    own = {"Sid": "Root", "Effect": "Allow", "Principal": {"AWS": f"arn:aws:iam::{ACCOUNT}:root"},
           "Action": "kms:*", "Resource": "*"}
    kms = Kms(policy={"Version": "2012-10-17", "Statement": own})
    state = GR.key_policy_state(kms, "key/example", bucket)            # not an ARN: described first
    assert kms.calls[0] == ("describe_key", "key/example") and state["mine"] == []
    want = GR.key_statements(bucket, REGION, [Grant.parse(f"person:{ACCOUNT}:sam", "read")])
    call = GR.key_policy_call(state, bucket, want)
    assert json.loads(call.parameters["Policy"])["Statement"] == [own, *want]
    assert GR.key_policy_call({**state, "mine": want}, bucket, want) is None


def test_key_policy_with_only_this_buckets_statements_or_too_big_is_refused():
    bucket = "b"
    person = Grant.parse(f"person:{ACCOUNT}:sam", "read")
    mine = GR.key_statements(bucket, REGION, [person])
    with pytest.raises(PlanRefused, match="no statement of its own"):
        GR.key_policy_call({"key": KEY, "policy": {"Statement": mine}, "mine": mine}, bucket, [])
    big = {"Statement": [{"Sid": "Root", "Effect": "Allow", "Resource": "x" * GR.KEY_POLICY_SIZE}]}
    with pytest.raises(PlanRefused, match="over 32 KiB"):
        GR.key_policy_call({"key": KEY, "policy": big, "mine": []}, bucket, mine)


def test_key_diffs_name_grants_and_statements_that_differ():
    base = recipe()
    role, person = Grant.parse(ROLE, "read"), Grant.parse(f"person:{ACCOUNT}:sam", "read")
    tags = {g.sid: g.value for g in (role, person)}
    root = {"Sid": "Root", "Effect": "Allow", "Resource": "*"}
    kms = Kms(policy={"Statement": [root]})
    diffs = GR.key_diffs(base.bucket, tags, KEY, lambda: kms, REGION)
    assert [d["setting"] for d in diffs] == ["KMS grants", "Key policy"]
    assert GR.key_diffs(base.bucket, {}, KEY, lambda: Kms()) == []     # read too: an old key grant may be left there
    assert GR.key_diffs(base.bucket, tags, None, lambda: kms) == []


# ------------------------------------------------------------------ access_plan refusals

def test_nobody_or_more_than_one_to_remove_is_refused():
    base = recipe()
    with pytest.raises(PlanRefused, match="no one to grant"):
        plan(base, [])
    two = [Grant.parse(f"person:{ACCOUNT}:{n}", "read") for n in ("sam", "ana")]
    with pytest.raises(PlanRefused, match="one grant at a time"):
        plan(base, two, revoke=True)


def test_a_bucket_this_tool_does_not_manage_is_refused():
    base = recipe()
    found = before(base)
    found["tags"]["ManagedBy"] = "someone-else"
    with pytest.raises(PlanRefused, match="require a managed bucket"):
        plan(base, Grant.parse(ROLE, "read"), found=found)


def test_no_tag_space_left_is_refused():
    base = recipe()
    found = before(base)
    for i in range(50 - len(found["tags"])):
        found["tags"][f"Extra{i}"] = "x"
    with pytest.raises(PlanRefused, match="S3 allows 50 tags .*each grant is kept in a tag.*remove 1 of"):
        plan(base, Grant.parse(ROLE, "read"), found=found)


def test_removing_a_grant_never_puts_back_a_statement_no_longer_allowed():
    base = recipe()
    mine, outside = Grant.parse(ROLE, "read"), Grant.parse(OTHER, "read")
    # The outside account's statement is gone from the policy and the account is no longer in grant_accounts.
    found = before(base, grants=[mine, outside], policy=GR.policy(base.bucket, [mine]))
    with pytest.raises(PlanRefused, match="not in grant_accounts"):
        plan(base, mine, revoke=True, found=found)
    # Still in the policy: removing the other grant goes ahead and keeps it.
    found = before(base, grants=[mine, outside], policy=GR.policy(base.bucket, [mine, outside]))
    found["policy"]["Statement"].append({"Sid": "ByHand", "Effect": "Deny", "Principal": "*", "Action": "s3:*",
                                         "Resource": "*"})
    p = plan(base, mine, revoke=True, found=found)
    assert p.expected["policy"] == GR.policy(base.bucket, [outside])
    assert any("differ from the record" in n for n in p.notes)
    assert [c.operation for c in p.calls] == ["PutBucketPolicy", "PutBucketTagging"]


def test_a_group_grant_made_before_the_mapping_names_its_permission_sets():
    base = recipe()
    g = Grant.parse(f"group:{ACCOUNT}:g-1:DataEngineer/Analyst", "read")
    p = plan(base, g)
    assert any("permission sets (DataEngineer, Analyst)" in n for n in p.notes)
    assert any(n == "A permission set that denies S3 still wins." for n in p.notes)
    one = plan(base, Grant.parse(f"group:{ACCOUNT}:g-1:Analyst", "read"), extra={"members": ["sam"]})
    assert any("permission set (Analyst)" in n and "1 person in it today" in n for n in one.notes)


def test_kms_bucket_refusals():
    base = recipe()
    kms = Kms()
    roles = [Grant.parse(ROLE, "read"), Grant.parse(f"arn:aws:iam::{ACCOUNT}:role/other", "read")]
    with pytest.raises(PlanRefused, match="one grant at a time on a bucket with a KMS key"):
        plan(base, roles, kms_for=lambda r: kms, found=before(base, kms=True))
    g = roles[0]
    with pytest.raises(PlanRefused, match="configured KMS key and S3 Bucket Keys"):
        plan(base, g, kms_for=None, found=before(base, kms=True))
    with pytest.raises(PlanRefused, match="configured KMS key"):
        plan(base, g, kms_for=lambda r: kms, settings=from_dict({}), found=before(base, kms=True))
    no_bucket_key = before(base, kms=True)
    no_bucket_key["bucket_key"] = False
    with pytest.raises(PlanRefused, match="S3 Bucket Keys"):
        plan(base, g, kms_for=lambda r: kms, found=no_bucket_key)
    assert not kms.calls


def by_hand(base, g, **changed):
    """The bucket with this access recorded, and its key settings changed outside the tool."""
    return {**before(base, grants=[g], kms=True), **changed}


THEIR_KEY = {"encryption": {"algorithm": "aws:kms", "kms_key": KEY.replace("example", "by-hand")}}


@pytest.mark.parametrize("who", [ROLE, f"person:{ACCOUNT}:dana"])
@pytest.mark.parametrize("changed, settings, kms_for", [
    (THEIR_KEY, S, True), (THEIR_KEY, from_dict({}), True), ({}, S, False)])
def test_remove_works_though_the_buckets_key_was_changed_by_hand(who, changed, settings, kms_for):
    base, g, kms = recipe(), Grant.parse(who, "read"), Kms()
    p = plan(base, g, revoke=True, kms_for=(lambda r: kms) if kms_for else None, settings=settings, found=by_hand(base, g, **changed))
    assert [c.operation for c in p.calls] == ["PutBucketPolicy", "PutBucketTagging"]
    assert "The bucket's key stays as it is." in p.notes and set(p.expected) == {"tags", "policy"}
    assert not kms.calls            # another key's rules are not read, and not changed


def test_remove_with_only_s3_bucket_keys_off_takes_the_key_grant_too():
    base, g = recipe(), Grant.parse(ROLE, "read")
    kms = Kms([{"Grants": [{"GrantId": "g1", **GR.key_spec(base.bucket, g)}]}])
    p = plan(base, g, revoke=True, kms_for=lambda r: kms, found=by_hand(base, g, bucket_key=False))
    assert [c.operation for c in p.calls] == ["PutBucketPolicy", "RevokeGrant", "PutBucketTagging"]
    assert "The bucket's key stays as it is." in p.notes
    right = plan(base, g, revoke=True, kms_for=lambda r: Kms(kms.pages), found=by_hand(base, g))
    assert "The bucket's key stays as it is." not in right.notes


def test_a_key_grant_that_differs_must_be_removed_first():
    base = recipe()
    g = Grant.parse(ROLE, "read")
    spec = GR.key_spec(base.bucket, g)
    kms = Kms([{"Grants": [{"GrantId": "g1", **spec, "Operations": ["Decrypt", "Encrypt"]}]}])
    with pytest.raises(PlanRefused, match="key grant differs"):
        plan(base, g, kms_for=lambda r: kms, found=before(base, kms=True))
    # The same key grant already there: nothing to make for KMS.
    same = Kms([{"Grants": [{"GrantId": "g1", **spec}]}])
    p = plan(base, g, kms_for=lambda r: same, found=before(base, kms=True))
    assert "kms" not in {c.service for c in p.calls}


def test_unknown_default_encryption_is_refused_except_when_removing():
    base = recipe()
    g = Grant.parse(ROLE, "read")
    odd = before(base)
    odd["encryption"] = {"algorithm": "aws:kms:dsse", "kms_key": None}
    with pytest.raises(PlanRefused, match="unknown default encryption"):
        plan(base, g, found=odd)
    odd = before(base, grants=[g])
    odd["encryption"] = {"algorithm": "aws:kms:dsse", "kms_key": None}
    assert plan(base, g, revoke=True, found=odd).action == "revoke"


# ------------------------------------------------------------------ How to access, Who can reach

def test_access_card_counts_no_grants_when_the_tags_were_changed_by_hand():
    g = Grant.parse(ROLE, "read")
    found = {"tags": {g.sid: f"{ROLE} write /"}, "encryption": {"algorithm": "AES256"}}
    doc = A.access_doc(found, "b", REGION, Settings(), None)
    who = next(n for n in doc["notes"] if n["key"] == "who")
    assert who["value"].startswith("0 grants by this tool")


def test_reach_words_for_keys_plain_principals_and_other_resources():
    assert R.access_words(["kms:Decrypt", "kms:GenerateDataKey", "kms:Encrypt"]) == "read (key), write (key)"
    assert R.principal_words("arn:aws:iam::111122223333:root") == "arn:aws:iam::111122223333:root"
    assert R.where_words("b", ["arn:aws:s3:::other", "arn:aws:s3:::b/in/*"]) == "arn:aws:s3:::other, in/"


class Analyzer:
    """Access Analyzer stand-in: analyzers and findings in pages, one analyzer that cannot be read."""

    def __init__(self, findings=3, broken=()):
        self.findings, self.broken, self.calls = findings, broken, []

    def list_analyzers(self, **kw):
        self.calls.append(("list_analyzers", kw))
        if not kw:
            return {"analyzers": [{"arn": "a1", "name": "one", "type": "ACCOUNT", "status": "ACTIVE"}],
                    "nextToken": "t"}
        return {"analyzers": [{"arn": "a2", "name": "two", "type": "ACCOUNT", "status": "ACTIVE"},
                              {"arn": "a3", "name": "old", "type": "ACCOUNT", "status": "CREATING"}]}

    def list_findings_v2(self, **kw):
        self.calls.append(("list_findings_v2", kw))
        if kw["analyzerArn"] in self.broken:
            raise RuntimeError("no")
        n = int(kw.get("nextToken", "0"))
        more = n + 1 < self.findings
        return {"findings": [{"id": f"f{n}"}], **({"nextToken": str(n + 1)} if more else {})}

    def get_finding_v2(self, **kw):
        return {"findingDetails": [{"externalAccessDetails": {"isPublic": False, "action": ["s3:GetObject"],
                                                              "principal": {"AWS": OTHER}}}]}


def test_analyzers_and_findings_are_read_in_pages_and_cut_short(monkeypatch):
    monkeypatch.setattr(R, "MAX_FINDINGS", 2)
    client = Analyzer(findings=3, broken=("a2",))
    entries, names, notes = R.analyzer_part(client, "b", REGION)
    assert names == ["one", "two"]
    assert len(entries) == 2 and all(e["who"] == OTHER for e in entries)
    assert any("Could not read findings of analyzer two" in n for n in notes)
    assert any("more than 2 findings" in n for n in notes)
    assert ("list_analyzers", {"nextToken": "t"}) in client.calls


def test_reach_with_grant_tags_changed_by_hand_lists_them_as_policy():
    base = recipe()
    g = Grant.parse(ROLE, "read")
    found = before(base, grants=[g])
    found["tags"][g.sid] = f"{ROLE} write /"
    doc = R.reach_from(found, base.bucket, REGION, S, None)
    assert any("changed by hand" in n for n in doc["notes"])
    assert [e["source"] for e in doc["entries"]] == ["policy"]     # the grant's statement, made outside tw-s3


# ------------------------------------------------------------------ People and groups (Identity Center, IAM)

class Pages:
    def __init__(self, pages):
        self.pages = pages

    def paginate(self, **kw):
        return iter(self.pages)


class Ids:
    def __init__(self, users, groups):
        self.users, self.groups = users, groups

    def get_paginator(self, name):
        return Pages({"list_users": [{"Users": [u]} for u in self.users],
                      "list_groups": [{"Groups": [g]} for g in self.groups]}[name])


USERS = [{"UserName": "ana.ruiz", "DisplayName": "Ana Ruiz", "UserId": "u-1"},
         {"UserName": "aruiz2", "DisplayName": "Ana Ruiz", "UserId": "u-2"},
         {"UserName": "ben", "DisplayName": "Ben Okafor", "UserId": "u-3"}]
GROUPS = [{"DisplayName": "Sales team", "GroupId": "g-1"}, {"DisplayName": "Finance", "GroupId": "g-2"}]


def test_a_big_directory_is_cut_at_its_groups_or_its_people(monkeypatch):
    monkeypatch.setattr(D, "MAX_ENTRIES", 2)
    doc = D.read_identity_center(lambda s: Ids(USERS, GROUPS), "d-1234567890")
    assert doc["cut"] is True and doc["groups"] == {"finance": "Finance", "sales-team": "Sales team"}
    assert doc["people"] == []
    monkeypatch.setattr(D, "MAX_ENTRIES", 3)
    doc = D.read_identity_center(lambda s: Ids(USERS, GROUPS[:1]), "d-1234567890")
    assert doc["cut"] is True and len(doc["people"]) == 2


def test_a_typed_name_two_people_share_asks_for_the_user_name():
    pick = lambda typed: D.resolve(lambda s: Ids(USERS, GROUPS), "d-1234567890", typed)  # noqa: E731
    with pytest.raises(LookupError, match="more than one person"):
        pick("ana ruiz")
    assert pick("ARUIZ2")["people"] == [{"name": "Ana Ruiz (aruiz2)", "user_name": "aruiz2"}]
    with pytest.raises(LookupError, match="no one"):
        pick("zed")


def test_a_kept_list_with_a_broken_time_is_read_again(tmp_path):
    state = State(tmp_path, clock=lambda: NOW)
    on = Settings(state_dir=str(tmp_path), owner_directory="identity-center", group_grants=True,
                  identity_store_id="d-1234567890")
    state._write(D.DIRECTORY_FILE, {"at": "not a time", "people": {}, "groups": {}})
    assert D.refresh(on, state, None)["at"] == "not a time"          # no AWS: the kept list as it is
    fresh = D.refresh(on, state, lambda s: Ids(USERS, GROUPS))
    assert fresh["at"] != "not a time" and "ben" in [p["tag"] for p in fresh["people"]]
    state._write(D.ROLES_FILE, {"roles": [], "tried": None})
    assert D.refresh_roles(on, state, None) == {"roles": []}          # a time that is not text is dropped
    assert D.refresh_roles(Settings(state_dir=str(tmp_path)), state, None) is None   # group grants off


def test_trust_policies_in_every_shape_iam_hands_back():
    saml = {"Statement": [{"Effect": "Allow", "Principal": {"Federated": "arn:aws:iam::111122223333:saml-provider/x"},
                           "Action": "sts:AssumeRoleWithSAML"}]}
    assert D._trust(quote(json.dumps(saml))) == saml
    assert D._trust("%7Bnot json") == {}
    assert D._trust(quote("[1, 2]")) == {}
    assert D._trust(None) == {}
    odd = {"Statement": ["text", {"Effect": "Deny", "Principal": {"Federated": "x"}, "Action": "sts:AssumeRoleWithSAML"},
                         {"Effect": "Allow", "Principal": "*", "Action": "sts:AssumeRole"},
                         {"Effect": "Allow", "Principal": {"Federated": "x"}, "Action": "sts:AssumeRole"}]}
    assert D._sign_in_kind({"Path": "/", "AssumeRolePolicyDocument": odd}) == ""
    one = {"Statement": {"Effect": "Allow", "Principal": {"Federated": "x"}, "Action": ["sts:AssumeRoleWithWebIdentity"]}}
    assert D._sign_in_kind({"Path": "/", "AssumeRolePolicyDocument": quote(json.dumps(one))}) == "web"
