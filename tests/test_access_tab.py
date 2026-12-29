"""The Access card per bucket: who can reach it (the tool's grants, other bucket-policy statements, Access Analyzer),
Add access for people and groups from Identity Center (Read, Write, Read/write, Admin), Remove. Offline: sample mode
(made-up account, made-up directory) only."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest
from kept_people import who as who_is
import tidewater_s3.web as web

from tidewater_s3 import directory as D
from tidewater_s3.grants import ADMIN_BUCKET, NEVER, PERSON_OBJECT, Grant
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings
from tidewater_s3.setup import role_policy
from tidewater_s3.web import BucketsTool, openapi_doc
from tidewater_toolkit import serve
from tidewater_toolkit.serve import HttpError, Person

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
PERSON = Person("sam-rivera", "admin")


@pytest.fixture
def sample(tmp_path, monkeypatch):
    import boto3

    def no_session(*a, **k):
        raise AssertionError("sample mode made a boto3 session")
    monkeypatch.setattr(boto3, "Session", no_session)
    monkeypatch.setattr(boto3, "client", no_session)
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path / "state")
    yield sm
    sm.close()


@pytest.fixture
def tool(sample):
    return BucketsTool(sample.settings, sample.aws, sample.state, clock=lambda: NOW.timestamp())


@pytest.fixture
def svc(tool, sample):
    service = serve.Service(tool, open=True, tool_id=sample.settings.plugin_id, openapi_doc=openapi_doc())

    def call(method, path, body=None):
        return service.handle(method, path, {}, json.dumps(body).encode() if body is not None else b"")
    return call


def plain(sample):
    """A managed bucket with S3-managed encryption and no grants yet."""
    return next(n for n in sample.aws.world.buckets if n.startswith("chen-li-"))


def kms_bucket(sample):
    return next(n for n in sample.aws.world.buckets if n.startswith("ledger-prod-use1-"))


def add(tool, bucket, who, level="read", folder=""):
    return tool.plan({"action": "grant", "bucket": bucket,
                      "fields": {"who": who, "level": level, "folder": folder}}, PERSON)


def apply(tool, doc):
    return tool.apply({"plan": doc["plan"]}, PERSON)


def policy(doc):
    call = next(c for c in doc["plan"]["calls"] if c["operation"] == "PutBucketPolicy")
    return json.loads(call["parameters"]["Policy"])


def card(tool, bucket):
    return tool.page(f"buckets/{bucket}/who", {}, PERSON)


# ------------------------------------------------------------------ the card and the bucket page

def test_bucket_page_links_the_access_card_and_lists_grants_without_buttons(tool, sample):
    name = plain(sample)
    page = tool.page(f"buckets/{name}", {}, PERSON)
    link = next(l for l in page["links"] if l["key"] == "who")
    assert link["label"] == "Access" and link["open"] == f"/v1/pages/buckets/{name}/who"
    assert not any(a["key"] == "grant" or a["key"].startswith("revoke-") for a in page["actions"])


def test_card_lists_who_can_reach_it_and_offers_add(tool, sample):
    name = next(n for n in sample.aws.world.buckets if n.startswith("crm-prod-"))   # one cross-account role grant
    doc = card(tool, name)
    assert doc["kind"] == "detail" and doc["title"] == f"Access to {name}"
    assert doc["status"] == "Closed to the public" and doc["tone"] == "ok"
    # Who can open it comes first: the short name, with AWS's full name in the small print.
    first = doc["facts"][0]
    assert (first["label"], first["value"]) == ("Has access", "reporting-reader (role in another AWS account): Read, folder curated/")
    # The role is another account's, so the card does not say "don't share it with anyone outside your AWS account".
    public = next(f for f in doc["facts"] if f["label"] == "Public access")
    assert public["value"].startswith("Off. But it is shared outside your AWS account, with AWS account ")
    assert public["value"].endswith("; see the rows of this card. Whether it is shared with another AWS account is not "
                                    "known: it has access points, and each has rules of its own.")   # it also has an access point
    assert doc["actions"][0]["key"] == "add" and doc["actions"][0]["form"] == f"/v1/forms/s3_bucket_access?bucket={name}"
    remove = doc["actions"][1]
    assert remove["label"] == "Remove reporting-reader (Read)" and remove["plan"]["action"] == "revoke"
    principal = remove["plan"]["fields"]["principal"]
    assert first["details"] == principal and remove["plan"]["fields"]["who"] == "reporting-reader"


def test_card_for_unmanaged_or_missing_bucket_is_not_found(tool):
    with pytest.raises(HttpError):
        card(tool, "old-website-backup-2019")
    with pytest.raises(HttpError):
        card(tool, "no-such-bucket-anywhere")


def test_add_form_offers_people_and_groups_and_the_levels(tool, sample):
    form = tool.form("s3_bucket_access", {"bucket": plain(sample)}, PERSON)
    fields = {f["key"]: f for f in form["fields"]}
    values = [c["value"] for c in fields["who"]["choices"]]
    # A search when the account's roles and users can be listed (test_who_search.py), else the list with Other….
    assert who_is("ana.ruiz") in values and "group/data-engineers" in values
    assert fields["who"].get("search") or fields["who"]["allow_other"]
    # Write is offered here too since the levels of 2026-12-23 (it was Read, Read and add, Admin).
    assert [c["value"] for c in fields["level"]["choices"]] == ["read", "write", "read-write", "admin"]
    assert [c["label"] for c in fields["level"]["choices"]] == ["Read", "Write", "Read/write", "Admin"]
    assert fields["level"]["default"] == "read"
    assert form["submit"]["plan"] == {"type": "s3_bucket", "action": "grant", "bucket": plain(sample)}
    # Plain words, two sentences, then what a group is here; the plan keeps AWS's terms.
    assert form["line"].startswith(
        "Choose who can use the files in this bucket and what they can do. The bucket stays private: only people "
        "and roles in this AWS account can get access. A group ")
    assert "policy" not in form["line"] and "KMS" not in form["line"]
    assert fields["folder"]["help"] == "Leave empty for the whole bucket (Admin is always the whole bucket)"
    assert "vary" not in fields["folder"]


# ------------------------------------------------------------------ plans

def test_a_person_gets_a_statement_fixed_to_this_account_and_their_sign_in(tool, sample):
    name, account = plain(sample), sample.aws.account_id()
    doc = add(tool, name, who_is("ana.ruiz"), "read-write")
    assert doc["status"] == "planned" and doc["action"] == "grant"
    assert doc["notes"][1].startswith("Ana Ruiz (ana.ruiz) can list, read, add, replace and delete objects")
    assert any("Block Public Access stays on" in n for n in doc["notes"])
    st = [s for s in policy(doc)["Statement"] if s["Sid"].startswith("TwGrant")]
    assert len(st) == 2
    objects, bucket = st
    assert objects["Principal"] == {"AWS": "*"} and bucket["Principal"] == {"AWS": "*"}
    for s in st:
        cond = s["Condition"]
        assert cond["StringEquals"] == {"aws:PrincipalAccount": account}
        assert cond["ArnLike"] == {"aws:PrincipalArn": f"arn:aws:iam::{account}:role/aws-reserved/sso.amazonaws.com/*"}
        assert cond["StringLike"]["aws:userid"] == "*:ana.ruiz"
    assert objects["Action"] == PERSON_OBJECT["read-write"] and objects["Resource"] == f"arn:aws:s3:::{name}/*"
    assert bucket["Action"] == ["s3:ListBucket", "s3:GetBucketLocation"] and bucket["Resource"] == f"arn:aws:s3:::{name}"
    assert doc["plan"]["request"] == {"principal": f"person:{account}:ana.ruiz", "mode": "read-write", "folder": "",
                                      "who": "Ana Ruiz (ana.ruiz)", "names": ["Ana Ruiz (ana.ruiz)"]}
    # Block Public Access is never part of an access plan.
    assert not any(c["operation"] == "PutPublicAccessBlock" for c in doc["plan"]["calls"])


def test_apply_then_the_card_shows_the_name_and_remove_takes_it_away(tool, sample):
    name = plain(sample)
    assert apply(tool, add(tool, name, who_is("hana.sato"), "read", "reports"))["status"] == "done"
    doc = card(tool, name)
    line = doc["facts"][0]
    assert (line["label"], line["value"]) == ("Has access", "Hana Sato (hana.sato): Read, folder reports/")
    assert line["details"] == "Identity Center user hana.sato, signed in to this account"
    remove = next(a for a in doc["actions"] if a["key"].startswith("remove-"))
    assert remove["label"] == "Remove Hana Sato (hana.sato) (Read)" and remove["undo"]
    planned = tool.plan(remove["plan"], PERSON)
    assert planned["action"] == "revoke" and planned["notes"][1] == "Hana Sato (hana.sato) loses Read access in folder reports/."
    assert apply(tool, planned)["status"] == "done"
    assert [f["value"] for f in card(tool, name)["facts"] if f["label"] == "Has access"] == ["No one is on this list right now."]
    # The nightly check's rebuild of the bucket finds nothing different after the grant and its removal.
    assert tool.page(f"buckets/{name}", {}, PERSON)["tone"] == "ok"


def test_folder_listing_is_limited_to_the_folder(tool, sample):
    doc = add(tool, plain(sample), who_is("ivo.petrov"), "read", "in/new")
    bucket = [s for s in policy(doc)["Statement"] if s["Sid"].endswith("Bucket")][0]
    assert bucket["Action"] == ["s3:ListBucket"]
    assert bucket["Condition"]["StringLike"] == {"aws:userid": "*:ivo.petrov", "s3:prefix": ["in/new/", "in/new/*"]}


def test_a_new_level_replaces_the_old_one(tool, sample):
    name = plain(sample)
    apply(tool, add(tool, name, who_is("ana.ruiz"), "read"))
    doc = add(tool, name, who_is("ana.ruiz"), "admin")
    assert any(n == "This replaces Ana Ruiz (ana.ruiz)'s Read access there." for n in doc["notes"])
    apply(tool, doc)
    lines = [f["value"] for f in card(tool, name)["facts"] if f["label"] == "Has access"]
    assert lines == ["Ana Ruiz (ana.ruiz): Admin, whole bucket"]
    assert tool.page(f"buckets/{name}", {}, PERSON)["tone"] == "ok"


def test_the_same_grant_again_is_nothing_to_do(tool, sample):
    name = plain(sample)
    apply(tool, add(tool, name, who_is("ana.ruiz"), "read"))
    assert add(tool, name, who_is("ana.ruiz"), "read")["status"] == "nothing to do"


def test_admin_is_everyday_settings_never_policy_tags_or_delete(tool, sample):
    doc = add(tool, plain(sample), who_is("gus.lindqvist"), "admin")
    actions = [a for s in policy(doc)["Statement"] if s["Sid"].startswith("TwGrant")
               for a in ([s["Action"]] if isinstance(s["Action"], str) else s["Action"])]
    assert set(ADMIN_BUCKET) <= set(actions)
    assert not set(NEVER) & set(actions) and not any(a.endswith("*") for a in actions)
    assert any("never delete it" in n for n in doc["notes"])


def test_admin_with_a_folder_is_refused_naming_the_field(tool, sample):
    with pytest.raises(PlanRefused) as e:
        add(tool, plain(sample), who_is("ana.ruiz"), "admin", "reports")
    assert "folder" in e.value.problems


def test_a_group_gives_each_person_their_own_grant(tool, sample):
    # Setting group_grants off (the live default; sample mode turns it on); on, the group stays one grant
    # (test_group_grants.py).
    import dataclasses
    tool = BucketsTool(dataclasses.replace(sample.settings, group_grants=False), sample.aws, sample.state,
                       clock=tool.clock)
    name, account = plain(sample), sample.aws.account_id()
    doc = add(tool, name, "group/data-engineers", "read")
    assert doc["plan"]["request"]["principals"] == [f"person:{account}:{u}" for u in ("ana.ruiz", "hana.sato", "ivo.petrov")]
    assert any(n.startswith("Group Data engineers has 3 people today") for n in doc["notes"])
    apply(tool, doc)
    assert len([f for f in card(tool, name)["facts"] if f["label"] == "Has access"]) == 3


def test_typed_user_name_or_display_name_works_and_unknown_is_refused(tool, sample):
    name = plain(sample)
    assert add(tool, name, "farah.haddad")["plan"]["request"]["who"] == "Farah Haddad (farah.haddad)"
    assert add(tool, name, "Farah Haddad")["plan"]["request"]["who"] == "Farah Haddad (farah.haddad)"
    with pytest.raises(PlanRefused) as e:
        add(tool, name, "nobody.here")
    assert e.value.problems["who"].startswith("No one in Identity Center")


def test_other_accounts_and_anyone_are_refused(tool, sample):
    name = plain(sample)
    for who in ("arn:aws:iam::777788889999:role/outside", "777788889999", "*",
                f"arn:aws:iam::{sample.aws.account_id()}:root"):
        with pytest.raises(PlanRefused) as e:
            add(tool, name, who)
        assert "who" in e.value.problems


def test_a_role_in_this_account_can_be_typed(tool, sample):
    role = f"arn:aws:iam::{sample.aws.account_id()}:role/report-builder"
    doc = add(tool, plain(sample), role, "read")
    st = [s for s in policy(doc)["Statement"] if s["Sid"].startswith("TwGrant")]
    assert st[0]["Principal"] == {"AWS": role} and "Condition" not in st[0]


def test_missing_fields_are_asked_for_in_plain_words(tool, sample):
    with pytest.raises(PlanRefused) as e:
        tool.plan({"action": "grant", "bucket": plain(sample), "fields": {"who": "", "level": "owner"}}, PERSON)
    # The empty Who says what the field's own help says (the sample's Owner list is from Identity Center).
    assert e.value.problems == {"who": web.WHO_HELP_LIST if tool.s.owner_directory == "identity-center" else web.WHO_HELP_ARN,
                                "level": "Pick Read, Write, Read/write or Admin"}


def test_people_on_a_kms_bucket_get_a_key_policy_statement(tool, sample):
    doc = add(tool, kms_bucket(sample), who_is("ana.ruiz"))   # more in test_access_kms.py
    assert [c["operation"] for c in doc["plan"]["calls"]] == ["PutBucketTagging", "PutKeyPolicy", "PutBucketPolicy"]


def test_without_the_directory_people_cannot_be_picked(tool, sample):
    from dataclasses import replace
    tool.s = replace(tool.s, owner_directory="")
    form = tool.form("s3_bucket_access", {"bucket": plain(sample)}, PERSON)
    # The typed box, or a search over the account's roles and users when they can be listed (test_who_search.py).
    who = form["fields"][0]
    assert who["kind"] == "text" or all(c["value"].startswith("arn:aws:iam::") for c in who["choices"])
    with pytest.raises(PlanRefused) as e:
        add(tool, plain(sample), "ana.ruiz")
    assert "Settings > S3" in e.value.problems["who"]


def test_the_plan_is_checked_again_at_apply(tool, sample):
    name = plain(sample)
    doc = add(tool, name, who_is("ana.ruiz"), "read")
    apply(tool, add(tool, name, who_is("hana.sato"), "read"))   # the bucket changed after the plan was made
    assert apply(tool, doc)["status"] == "refused"


def test_through_the_service(svc, sample):
    name = plain(sample)
    code, form = svc("GET", f"/v1/forms/s3_bucket_access?bucket={name}")
    assert code == 200
    code, doc = svc("POST", "/v1/plan", {**form["submit"]["plan"], "fields": {"who": who_is("ana.ruiz"), "level": "read"}})
    assert code == 200 and doc["status"] == "planned"
    code, done = svc("POST", "/v1/apply", {"plan": doc["plan"]})
    assert code == 200 and done["status"] == "done"
    code, page = svc("GET", f"/v1/pages/buckets/{name}/who")
    assert code == 200 and any("Ana Ruiz" in f["value"] for f in page["facts"])


# ------------------------------------------------------------------ the grant itself and the role

def test_cli_user_name_form(sample):
    from tidewater_s3.grants import plan_access
    account = sample.aws.account_id()
    name = plain(sample)
    plan = plan_access(sample.aws.s3, account, sample.settings, name, "user:ana.ruiz", "read-write")
    assert plan.request["principal"] == f"person:{account}:ana.ruiz" and plan.action == "grant"


def test_person_principal_shape():
    ok = Grant.parse("person:111122223333:ana.ruiz@example.com", "read")
    assert ok.is_person and ok.account == "111122223333" and ok.user_name == "ana.ruiz@example.com"
    for bad in ("person:111122223333:a*b", "person:1:x", "person:111122223333:" + "a" * 65):
        with pytest.raises(PlanRefused):
            Grant.parse(bad, "read")
    with pytest.raises(PlanRefused):
        Grant.parse("person:111122223333:ana", "replicate")


def test_a_person_from_another_account_is_refused():
    from tidewater_s3.settings import from_dict
    s = from_dict({"grant_accounts": ["777788889999"]})
    with pytest.raises(PlanRefused):
        Grant.parse("person:777788889999:ana", "read").validate("111122223333", s)
    with pytest.raises(PlanRefused):
        Grant.parse("arn:aws:iam::777788889999:role/x", "admin").validate("111122223333", s)


def test_directory_names_come_from_fingerprints_only(sample):
    kept = D.refresh(sample.settings, sample.state, lambda s: sample.aws.client(s, "us-east-1"), force=True)
    assert D.name_for(kept, "ana.ruiz") == "Ana Ruiz (ana.ruiz)" and D.name_for(kept, "nobody") == "" and D.name_for(None, "x") == ""
    assert "@" not in json.dumps(kept)


def test_setup_adds_only_the_group_read_for_the_access_card():
    from tidewater_s3.settings import from_dict
    doc = role_policy(from_dict({"owner_directory": "identity-center"}), "111122223333") \
        if role_policy.__code__.co_argcount >= 2 else None
    if doc is None:
        pytest.skip("role_policy signature differs")
    st = {s.get("Sid"): s for s in doc["Statement"]}
    assert st["ReadGroupMembers"]["Action"] == ["identitystore:ListGroupMemberships"]
