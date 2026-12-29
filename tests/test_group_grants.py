"""Group grants stay group grants (so a reader sees whom it is for): the Access card lists the group
("Data engineers (group): Read, whole bucket"), the bucket and key policies name the group's sign-in role as mapped in Settings > S3 >
Groups (so people who join later get it), a group with no role there cannot be picked and the page says why, and a
group's people who had their own grant at the same level move onto the group's. Offline: sample mode only."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from kept_people import who as who_is
from tidewater_s3 import directory as D
from tidewater_s3 import grants as GR
from tidewater_s3 import sample as SM
from tidewater_s3.aws import ALLOWED
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings
from tidewater_s3.setup import role_policy
from tidewater_s3.web import BucketsTool
from tidewater_toolkit.serve import Person

NOW = datetime(2026, 12, 15, 23, 30, tzinfo=timezone.utc)
PERSON = Person("sam-rivera", "admin")
SSO = "role/aws-reserved/sso.amazonaws.com/"
ROLE = "AWSReservedSSO_DataEngineer_1a2b3c4d5e6f7a8b"          # Data engineers' sign-in role in the sample
VIEW = "AWSReservedSSO_ViewOnlyAccess_0a1b2c3d4e5f6071"         # a sign-in role no group has yet


@pytest.fixture
def sample(tmp_path, monkeypatch):
    import boto3

    def no_session(*a, **k):
        raise AssertionError("sample mode made a boto3 session")
    monkeypatch.setattr(boto3, "Session", no_session)
    monkeypatch.setattr(boto3, "client", no_session)
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path / "state")      # sample mode turns group_grants on
    yield sm
    sm.close()


@pytest.fixture
def tool(sample):
    return BucketsTool(sample.settings, sample.aws, sample.state, clock=lambda: NOW.timestamp())


def plain(sample):
    return next(n for n in sample.aws.world.buckets if n.startswith("chen-li-"))


def kms_bucket(sample):
    return next(n for n in sample.aws.world.buckets if n.startswith("ledger-prod-use1-"))


def add(tool, bucket, who, level="read", folder=""):
    return tool.plan({"action": "grant", "bucket": bucket, "fields": {"who": who, "level": level, "folder": folder}},
                     PERSON)


def apply(tool, doc):
    done = tool.apply({"plan": doc["plan"]}, PERSON)
    assert done["status"] == "done", done
    return done


def policy(doc):
    return json.loads(next(c for c in doc["plan"]["calls"] if c["operation"] == "PutBucketPolicy")["parameters"]["Policy"])


def card(tool, bucket):
    return tool.page(f"buckets/{bucket}/who", {}, PERSON)


def access_lines(tool, bucket):
    return [f["value"] for f in card(tool, bucket)["facts"] if f["label"] == "Has access"]


def live_policy(sample, name):
    return json.loads(sample.aws.s3("us-east-1").get_bucket_policy(Bucket=name)["Policy"])


# ------------------------------------------------------------------ the plan and the policy

def test_a_group_is_one_grant_naming_its_sign_in_role(tool, sample):
    name, account = plain(sample), sample.aws.account_id()
    doc = add(tool, name, "group/data-engineers", "read")
    req = doc["plan"]["request"]
    assert req["principal"] == f"group:{account}:g-data-engineers:role:{ROLE}" and "principals" not in req
    assert req["who"] == "Data engineers"
    st = [s for s in policy(doc)["Statement"] if s["Sid"].startswith("TwGrant")]
    assert len(st) == 2   # objects, and listing the bucket
    for s in st:
        assert s["Principal"] == {"AWS": "*"}
        assert s["Condition"]["StringEquals"] == {"aws:PrincipalAccount": account}
        assert s["Condition"]["ArnLike"] == {"aws:PrincipalArn": [
            f"arn:aws:iam::{account}:role/{ROLE}", f"arn:aws:iam::{account}:role/*/{ROLE}"]}
        assert "aws:userid" not in json.dumps(s)     # no person is named: the group's role is
    notes = " ".join(doc["notes"])
    assert "Everyone in group Data engineers can list and read objects" in notes
    assert "People who join the group later get it too" in notes and "3 people in it today" in notes
    assert f"with the group's sign-in role {ROLE} (Settings > S3 > Groups)" in notes
    assert "Block Public Access stays on" in notes


def test_the_card_shows_the_group_not_its_people(tool, sample):
    name = plain(sample)
    apply(tool, add(tool, name, "group/data-engineers", "read"))
    assert access_lines(tool, name) == ["Data engineers (group): Read, whole bucket"]
    page = card(tool, name)
    fact = page["facts"][0]
    assert fact["label"] == "Has access"
    assert "also people who join later" in fact["details"] and "DataEngineer" in fact["details"]
    remove = next(a for a in page["actions"] if a["key"].startswith("remove-"))
    assert remove["label"] == "Remove Data engineers (Read)"
    planned = tool.plan(remove["plan"], PERSON)
    assert any(n.startswith("Everyone in group Data engineers loses Read access") for n in planned["notes"])
    apply(tool, planned)
    assert access_lines(tool, name) == ["No one is on this list right now."]


def test_a_folder_shows_on_the_line(tool, sample):
    name = plain(sample)
    apply(tool, add(tool, name, "group/platform-admins", "read-write", "reports"))
    assert access_lines(tool, name) == ["Platform admins (group): Read/write, folder reports/"]


def test_later_joiners_change_nothing_in_the_policy(tool, sample, monkeypatch):
    name = plain(sample)
    apply(tool, add(tool, name, "group/data-engineers", "read"))
    before = json.dumps(live_policy(sample, name), sort_keys=True)
    monkeypatch.setitem(SM.SAMPLE_MEMBERS, "Data engineers", ["Ana Ruiz", "Hana Sato", "Ivo Petrov", "Gus Lindqvist"])
    again = add(tool, name, "group/data-engineers", "read")
    assert again["status"] == "nothing to do"
    assert json.dumps(live_policy(sample, name), sort_keys=True) == before
    assert tool.page(f"buckets/{name}", {}, PERSON)["tone"] == "ok"   # the nightly check's view: as the recipe says


def test_after_apply_the_bucket_checks_clean(tool, sample):
    name = plain(sample)
    apply(tool, add(tool, name, "group/data-engineers", "admin"))
    assert tool.page(f"buckets/{name}", {}, PERSON)["tone"] == "ok"


# ------------------------------------------------------------------ refusals

def test_a_group_with_no_sign_in_role_is_refused_and_says_why(tool, sample):
    with pytest.raises(PlanRefused) as e:
        add(tool, plain(sample), "group/finance")
    msg = e.value.problems["who"]
    assert "Group Finance has no sign-in role yet" in msg and "Settings > S3 > Groups" in msg
    assert "add its people one by one" in msg


def test_a_group_with_no_sign_in_role_is_not_offered_and_the_form_says_why(tool, sample):
    form = tool.form("s3_bucket_access", {"bucket": plain(sample)}, PERSON)
    who = next(f for f in form["fields"] if f["key"] == "who")
    values = [c["value"] for c in who["choices"]]
    assert "group/data-engineers" in values and "group/platform-admins" in values
    assert "group/finance" not in values and who_is("farah.haddad") in values
    assert "Not offered: Finance (no sign-in role yet; pick one in Settings > S3 > Groups)." in form["line"]


def test_a_role_gone_from_the_account_is_refused(tool, sample, monkeypatch):
    monkeypatch.setattr(SM, "SAMPLE_ROLES", [r for r in SM.SAMPLE_ROLES if r["RoleName"] != ROLE])
    with pytest.raises(PlanRefused) as e:
        add(tool, plain(sample), "group/data-engineers")
    assert f"sign-in role {ROLE} is not in this account's sign-in roles any more" in e.value.problems["who"]


def test_two_groups_on_one_role_are_refused_in_the_settings():
    from tidewater_s3.settings import SettingsError, from_dict
    with pytest.raises(SettingsError, match="could not tell the two groups apart"):
        from_dict({"group_roles": {"data-engineers": ROLE, "finance": ROLE}})
    for bad in ({"Data": ROLE}, {"finance": "has,comma"}, {"finance": "x" * 65}):
        with pytest.raises(SettingsError):
            from_dict({"group_roles": bad})


@pytest.mark.parametrize("principal", [
    "group:123456789012:g-x:role:",                   # no role
    "group:123456789012:g-x:role:Ad,min",             # comma: not allowed in an S3 tag
    "group:123456789012:g-x:role:" + "R" * 65,        # role name too long
    "group:123456789012:g-x:",                        # no permission set
    "group:123456789012:g x:Admin",                   # space in the ID
    "group:12345678901:g-x:Admin",                    # short account
    "group:123456789012:g-x:Ad,min",                  # comma: not allowed in an S3 tag
    "group:123456789012:g-x:" + "/".join(["P"] * 7),  # more than six
    "group:123456789012:g-x:" + "A" * 33,             # name too long
])
def test_bad_group_principals_are_refused(principal):
    with pytest.raises(PlanRefused):
        GR.Grant.parse(principal, "read")


def test_a_group_grant_made_before_the_mapping_is_still_read():
    # Older group grants name the roles of the group's permission sets; they stay listed and removable.
    old = GR.Grant.parse("group:111122223333:g-x:DataEngineer", "read")
    assert old.is_group and old.permission_sets == ("DataEngineer",) and old.sign_in_role == ""
    assert old.sign_in_condition()["ArnLike"]["aws:PrincipalArn"][0].endswith(f"{SSO}AWSReservedSSO_DataEngineer_*")
    new = GR.Grant.parse(f"group:111122223333:g-x:role:{ROLE}", "read")
    assert new.sign_in_role == ROLE and new.permission_sets == () and new.group_id == "g-x"
    assert new.sid != old.sid


def test_a_group_from_another_account_or_replicate_is_refused():
    g = GR.Grant.parse("group:111122223333:g-x:role:Admin", "read")
    assert g.is_group and g.is_identity and not g.is_person and g.sign_in_role == "Admin"
    with pytest.raises(PlanRefused):
        g.validate("444455556666", Settings())
    with pytest.raises(PlanRefused):
        GR.Grant.parse("group:111122223333:g-x:role:Admin", "replicate")


# ------------------------------------------------------------------ moving from one grant per person

def test_a_group_grant_takes_over_its_peoples_own_grants_at_the_same_level(tool, sample):
    name = plain(sample)
    for who, level in ((who_is("ana.ruiz"), "read"), (who_is("hana.sato"), "read"), (who_is("ivo.petrov"), "read-write"),
                       (who_is("gus.lindqvist"), "read")):
        apply(tool, add(tool, name, who, level))
    doc = add(tool, name, "group/data-engineers", "read")
    notes = doc["notes"]
    assert "Ana Ruiz (ana.ruiz)'s own Read grant there is taken out: the group's grant covers it." in notes
    assert "Hana Sato (hana.sato)'s own Read grant there is taken out: the group's grant covers it." in notes
    assert "Ivo Petrov (ivo.petrov) keeps their own Read/write grant there as well." in notes
    tags = {t["Key"]: t["Value"] for t in next(c for c in doc["plan"]["calls"]
                                               if c["operation"] == "PutBucketTagging")["parameters"]["Tagging"]["TagSet"]}
    values = sorted(v for k, v in tags.items() if k.startswith("TwGrant"))
    assert sorted(v.split(" ")[0].split(":")[-1] for v in values) == sorted([ROLE, "gus.lindqvist", "ivo.petrov"])
    apply(tool, doc)
    lines = access_lines(tool, name)
    assert "Data engineers (group): Read, whole bucket" in lines and len(lines) == 3
    assert not any("Ana Ruiz" in l or "Hana Sato" in l for l in lines)


# ------------------------------------------------------------------ the bucket's own KMS key

def test_kms_bucket_group_statement_goes_in_and_out(tool, sample):
    name = kms_bucket(sample)
    apply(tool, add(tool, name, "group/data-engineers", "read"))
    page = card(tool, name)
    assert [f["value"] for f in page["facts"] if f["label"] == "Has access"] == ["Data engineers (group): Read, whole bucket"]
    remove = next(a for a in page["actions"] if a["key"].startswith("remove-"))
    planned = tool.plan(remove["plan"], PERSON)
    assert [c["operation"] for c in planned["plan"]["calls"]] == ["PutBucketPolicy", "PutKeyPolicy", "PutBucketTagging"]
    assert any("Group Data engineers can no longer use the bucket's KMS key" in n for n in planned["notes"])
    apply(tool, planned)
    assert tool.page(f"buckets/{name}", {}, PERSON)["tone"] == "ok"


# ------------------------------------------------------------------ names, permissions

def test_the_kept_list_finds_a_group_by_its_id_without_keeping_it(tool, sample):
    kept = tool._directory()
    assert D.group_name_for(kept, "g-data-engineers") == "Data engineers"
    assert "g-data-engineers" not in json.dumps(kept)
    assert D.group_name_for(kept, "g-nobody") == "" and D.group_name_for(None, "g-x") == ""


def test_role_and_allow_list_have_the_role_list(sample):
    st = {s.get("Sid"): s for s in role_policy(Settings(owner_directory="identity-center",
                                                        group_grants=True))["Statement"]}
    assert st["ListRolesAndUsers"]["Action"] == ["iam:ListRoles", "iam:ListUsers"] and list(D.ROLE_ACTIONS) == ["iam:ListRoles"]
    assert "ListSignInRoles" not in st          # one statement, always there
    assert "ReadGroupSignIn" not in st          # the permission-set reads are gone with the mapping
    assert "ListRolesAndUsers" in {s.get("Sid") for s in role_policy(Settings())["Statement"]}
    # The switch off (the default): the Owner list and group members, and the role list as always.
    off = {s.get("Sid") for s in role_policy(Settings(owner_directory="identity-center"))["Statement"]}
    assert {"ReadOwnerDirectory", "ReadGroupMembers", "ListRolesAndUsers"} <= off
    assert ALLOWED["iam"] == ("ListRoles", "ListUsers", "GetRole", "GetAccountAuthorizationDetails", "SimulatePrincipalPolicy") and ALLOWED["sso-admin"] == ("ListInstances",)


# ------------------------------------------------------------------ the switch (setting group_grants, off by default)

def off_tool(sample):
    """The same sample account with group_grants off (the default)."""
    import dataclasses
    return BucketsTool(dataclasses.replace(sample.settings, group_grants=False), sample.aws, sample.state,
                       clock=lambda: NOW.timestamp())


def test_the_switch_is_off_by_default():
    assert Settings().group_grants is False


def test_sample_mode_turns_the_switch_on_with_made_up_roles(sample, tool):
    # The fresh-install sample (a data lake) shows group grants: on, with made-up sign-in roles mapped.
    assert sample.settings.group_grants is True
    assert sample.settings.group_roles == SM.SAMPLE_GROUP_ROLES
    assert all(r in {x["RoleName"] for x in SM.SAMPLE_ROLES} for r in SM.SAMPLE_GROUP_ROLES.values())
    doc = add(tool, plain(sample), "group/data-engineers", "read")
    assert "principals" not in doc["plan"]["request"]
    assert ROLE in json.dumps(policy(doc))
    # Turning it off in the sample console's Settings is kept for that session (the in-memory settings).
    off = off_tool(sample)
    assert "principals" in add(off, plain(sample), "group/data-engineers", "read")["plan"]["request"]


def test_off_a_group_gives_each_person_their_own_grant(sample, monkeypatch):
    tool = off_tool(sample)
    monkeypatch.setattr(D, "refresh_roles", lambda *a, **k: pytest.fail("read the account's sign-in roles"))
    name, account = plain(sample), sample.aws.account_id()
    doc = add(tool, name, "group/data-engineers", "read")
    req = doc["plan"]["request"]
    assert req["principals"] == [f"person:{account}:{u}" for u in ("ana.ruiz", "hana.sato", "ivo.petrov")]
    assert "principal" not in req and "members" not in req
    assert any(n.startswith("Group Data engineers has 3 people today") for n in doc["notes"])
    assert "aws:userid" in json.dumps(policy(doc))
    apply(tool, doc)
    lines = access_lines(tool, name)
    assert len(lines) == 3 and not any("Data engineers" in line for line in lines)


def test_off_a_group_with_no_sign_in_role_still_gives_its_people(sample):
    # Finance has no sign-in role: not offered with the switch on, people one by one with it off.
    doc = add(off_tool(sample), plain(sample), "group/finance", "read")
    assert doc["plan"]["request"]["principals"] == [f"person:{sample.aws.account_id()}:farah.haddad"]


def test_off_the_form_line_says_each_person_and_on_says_one_grant(tool, sample):
    name = plain(sample)
    def line(t):
        return json.dumps(t.form("s3_bucket_access", {"bucket": name}, PERSON))
    on, off = line(tool), line(off_tool(sample))
    assert "A group stays one grant" in on and "each of its people their own grant" in off


def test_off_a_group_grant_made_earlier_still_shows_and_can_be_removed(tool, sample):
    name = plain(sample)
    apply(tool, add(tool, name, "group/data-engineers", "read"))
    off = off_tool(sample)
    assert access_lines(off, name) == ["Data engineers (group): Read, whole bucket"]
    remove = next(a for a in card(off, name)["actions"] if a["key"].startswith("remove-"))
    assert "Data engineers" in remove["label"]
    doc = off.plan(remove["plan"], PERSON)
    apply(off, doc)
    assert access_lines(off, name) == ["No one is on this list right now."]


def test_on_kms_bucket_gets_one_statement_and_off_one_per_person(tool, sample):
    name = kms_bucket(sample)

    def mine(doc):
        call = next(c for c in doc["plan"]["calls"] if c["operation"] == "PutKeyPolicy")
        return [s for s in json.loads(call["parameters"]["Policy"])["Statement"] if GR.is_mine(s, name)]
    assert len(mine(add(tool, name, "group/data-engineers", "read"))) == 1
    assert len(mine(add(off_tool(sample), name, "group/data-engineers", "read"))) == 3


def test_the_switch_is_a_console_setting():
    from tidewater_s3 import console_settings as CS
    from tidewater_s3.settings import CONSOLE_KEYS
    assert "group_grants" in CONSOLE_KEYS
    fields = {f.key: f for sec in CS.sections(Settings()) for f in sec.fields}
    assert fields["group_grants"].kind == "toggle" and not fields["group_grants"].needs_aws


# ------------------------------------------------------------------ Settings > S3 > Groups (each group's sign-in role)

def groups_section(tool):
    return next(s for s in tool.manifest(names=True)["settings"]["sections"] if s["key"] == "groups")


def test_the_groups_section_lists_each_group_with_the_accounts_sign_in_roles(tool):
    sec = groups_section(tool)
    fields = {f["key"]: f for f in sec["fields"]}
    assert list(fields) == ["group_grants", "group_role_data_engineers", "group_role_finance",
                            "group_role_platform_admins"]
    assert fields["group_role_finance"]["label"] == "Finance" and fields["group_role_finance"]["kind"] == "choice"
    values = [c["value"] for c in fields["group_role_finance"]["choices"]]
    # No role first, Identity Center's roles next, then other sign-in roles; a service role is not offered.
    assert values[0] == "-" and values[1:4] == sorted(values[1:4]) and all(v.startswith("AWSReservedSSO_") for v in values[1:4])
    assert values[4:] == ["partner-analysts"] and "nightly-export-lambda" not in values
    labels = {c["value"]: c["label"] for c in fields["group_role_finance"]["choices"]}
    assert labels[ROLE] == "DataEngineer (Identity Center)"
    assert fields["group_role_data_engineers"]["help"] == f"Its people sign in to this account with role {ROLE}"
    assert labels["partner-analysts"] == "partner-analysts (SAML sign-in)"
    assert "cannot be picked in Add access" in fields["group_role_finance"]["help"]
    assert "cannot be picked in Add access" in sec["line"]
    doc = tool.settings_doc()
    assert doc["values"]["group_role_data_engineers"] == ROLE and doc["values"]["group_role_finance"] == "-"


def test_the_page_says_which_groups_cannot_be_picked(tool):
    line = next(s for s in tool.settings_doc()["status"] if s["label"] == "Groups")
    assert line["line"] == ("2 of 3 groups have a sign-in role. Without one a group cannot be picked in Add access: "
                            "Finance.")


@pytest.mark.usefixtures("end_user_services")
def test_the_settings_count_the_groups_with_a_role_for_the_console(tool, sample, monkeypatch):
    import dataclasses
    assert tool.settings_doc()["groups"] == {"matched": 2, "total": 3}
    doc = tool.save_settings({"section": "groups", "values": {"group_role_finance": VIEW}}, PERSON)
    assert doc["groups"] == {"matched": 3, "total": 3}
    # Not known, as the Groups line says: no count, never a wrong "all".
    assert "groups" not in off_tool(sample).settings_doc()
    no_list = BucketsTool(dataclasses.replace(sample.settings, owner_directory=""), sample.aws, sample.state)
    assert "groups" not in no_list.settings_doc()
    monkeypatch.setattr(tool, "_sign_in_roles", lambda: {"roles": [], "error": "could not read IAM roles"})
    assert "groups" not in tool.settings_doc()


def test_picking_a_role_for_a_group_lets_it_be_picked(tool, sample):
    base = tool.settings_doc()["base"]
    doc = tool.save_settings({"section": "groups", "base": base,
                              "values": {"group_role_finance": VIEW}}, PERSON)
    assert doc["message"] == "Saved." and tool.s.group_roles["finance"] == VIEW
    assert doc["values"]["group_role_finance"] == VIEW
    assert next(s for s in doc["status"] if s["label"] == "Groups")["tone"] == "ok"
    planned = add(tool, plain(sample), "group/finance")
    assert planned["plan"]["request"]["principal"].endswith(f":role:{VIEW}")
    # No role again: Finance is refused once more.
    tool.save_settings({"section": "groups", "values": {"group_role_finance": "-"}}, PERSON)
    assert "finance" not in tool.s.group_roles
    with pytest.raises(PlanRefused):
        add(tool, plain(sample), "group/finance")


def test_one_role_for_two_groups_is_refused_on_save(tool):
    with pytest.raises(PlanRefused) as e:
        tool.save_settings({"section": "groups", "values": {"group_role_finance": ROLE}}, PERSON)
    assert "could not tell the two groups apart" in e.value.problems["group_role_finance"]
    assert "finance" not in tool.s.group_roles


def test_the_roles_are_kept_and_read_again_only_when_old(tool, sample, monkeypatch):
    first = tool._sign_in_roles()
    assert first["at"] and len(first["roles"]) == 4
    monkeypatch.setattr(D, "read_sign_in_roles", lambda *a, **k: pytest.fail("read again within the refresh hours"))
    assert tool._sign_in_roles()["roles"] == first["roles"]


def test_a_failed_role_read_keeps_the_list_and_says_why(tool, sample, monkeypatch):
    def denied(*a, **k):
        raise SM.SampleError("AccessDenied")
    monkeypatch.setattr(D, "read_sign_in_roles", denied)
    doc = D.refresh_roles(tool.s, sample.state, lambda: None, force=True)
    assert doc["error"] == "could not read IAM roles"
    line = next(s for s in tool.settings_doc()["status"] if s["label"] == "Groups")
    assert line["tone"] == "attention" and "ListRolesAndUsers" in line["details"]


def test_sign_in_roles_are_the_federated_ones_and_url_encoded_trust_is_read():
    from urllib.parse import quote

    class Iam:
        def get_paginator(self, name):
            assert name == "list_roles"

            class P:
                def paginate(self):
                    trust = {"Statement": [{"Effect": "Allow", "Principal": {"Federated": "arn:x"},
                                            "Action": ["sts:AssumeRoleWithWebIdentity"]}]}
                    return [{"Roles": [
                        {"RoleName": "oidc-team", "Path": "/", "AssumeRolePolicyDocument": quote(json.dumps(trust))},
                        {"RoleName": "tidewater-buckets", "Path": "/", "AssumeRolePolicyDocument": trust},
                        {"RoleName": "svc", "Path": "/", "AssumeRolePolicyDocument": {"Statement": {
                            "Effect": "Allow", "Principal": {"Service": "ec2.amazonaws.com"}, "Action": "sts:AssumeRole"}}},
                        {"RoleName": "AWSReservedSSO_Admin_0123456789abcdef", "Path": "/aws-reserved/sso.amazonaws.com/"}]}]
            return P()
    found = D.read_sign_in_roles(Iam(), ("tidewater-buckets",))
    assert found == {"roles": [{"name": "AWSReservedSSO_Admin_0123456789abcdef", "kind": "identity-center"},
                               {"name": "oidc-team", "kind": "web"}], "cut": False}
    assert D.role_label("oidc-team", "web") == "oidc-team (OpenID Connect sign-in)"


def test_no_role_list_yet_gives_a_typed_role_name(tool):
    from tidewater_s3 import console_settings as CS
    fields = CS.group_fields(tool.s, {"groups": {"finance": "Finance"}, "roles": None})
    assert fields[0].kind == "text" and fields[0].extra["max_length"] == 64
    assert CS.from_value(fields[0], " partner-analysts ", "") == "partner-analysts"
    with pytest.raises(ValueError):
        CS.from_value(fields[0], "not a role!", "")
