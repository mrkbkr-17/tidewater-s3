"""People on buckets with their own KMS key (Access card): one statement per person in the key's policy, with the
bucket policy's conditions, shown in the plan and taken out with the grant. Offline: sample mode and pure functions."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from kept_people import who as who_is
from tidewater_s3 import grants as GR
from tidewater_s3.aws import ALLOWED
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings, from_dict
from tidewater_s3.setup import role_policy
from tidewater_s3.web import BucketsTool
from tidewater_toolkit.serve import Person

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


def kms_bucket(sample):
    return next(n for n in sample.aws.world.buckets if n.startswith("ledger-prod-use1-"))


def region_of(sample, name):
    return sample.aws.world.buckets[name]["region"]


def add(tool, bucket, who, level="read", folder=""):
    return tool.plan({"action": "grant", "bucket": bucket,
                      "fields": {"who": who, "level": level, "folder": folder}}, PERSON)


def apply(tool, doc):
    return tool.apply({"plan": doc["plan"]}, PERSON)


def ops(doc):
    return [c["operation"] for c in doc["plan"]["calls"]]


def key_doc(doc):
    call = next(c for c in doc["plan"]["calls"] if c["operation"] == "PutKeyPolicy")
    return call, json.loads(call["parameters"]["Policy"])


def live_key(sample, name):
    """The sample account's key policy for the bucket's region (the default one until something writes it)."""
    kms = sample.aws.client("kms", region_of(sample, name))
    arn = kms.describe_key(KeyId="x")["KeyMetadata"]["Arn"]
    return json.loads(kms.get_key_policy(KeyId=arn, PolicyName="default")["Policy"])


def mine(sample, name):
    return [s for s in live_key(sample, name)["Statement"] if GR.is_mine(s, name)]


def card(tool, bucket):
    return tool.page(f"buckets/{bucket}/who", {}, PERSON)


# ------------------------------------------------------------------ the plan

def test_a_person_gets_one_key_statement_with_the_same_conditions(tool, sample):
    name, account = kms_bucket(sample), sample.aws.account_id()
    region = region_of(sample, name)
    doc = add(tool, name, who_is("ana.ruiz"), "read")
    assert doc["status"] == "planned"
    assert ops(doc) == ["PutBucketTagging", "PutKeyPolicy", "PutBucketPolicy"]
    call, new = key_doc(doc)
    assert call["parameters"]["KeyId"].startswith(f"arn:aws:kms:{region}:") and ":alias/" not in call["parameters"]["KeyId"]
    assert call["parameters"]["PolicyName"] == "default" and "BypassPolicyLockoutSafetyCheck" not in call["parameters"]
    assert "key policy" in call["purpose"]
    st = [s for s in new["Statement"] if GR.is_mine(s, name)]
    assert len(st) == 1
    s = st[0]
    assert s["Principal"] == {"AWS": "*"} and s["Action"] == ["kms:Decrypt"] and s["Resource"] == "*"
    cond = s["Condition"]
    assert cond["StringEquals"] == {"aws:PrincipalAccount": account, "kms:ViaService": f"s3.{region}.amazonaws.com"}
    assert cond["ArnLike"] == {"aws:PrincipalArn": f"arn:aws:iam::{account}:role/aws-reserved/sso.amazonaws.com/*"}
    assert cond["StringLike"] == {"aws:userid": "*:ana.ruiz",
                                  "kms:EncryptionContext:aws:s3:arn": [f"arn:aws:s3:::{name}", f"arn:aws:s3:::{name}/*"]}
    # The key's own statement is kept, first.
    assert new["Statement"][0]["Sid"] == "Enable IAM User Permissions"
    note = next(n for n in doc["notes"] if "key's policy" in n)
    assert "Ana Ruiz" in note and region in note and "other statements are kept" in note
    # People never get a KMS grant.
    assert not any(c["operation"] == "CreateGrant" for c in doc["plan"]["calls"])


@pytest.mark.parametrize("level, actions", [("read", ["kms:Decrypt"]),
                                            ("read-write", ["kms:Decrypt", "kms:GenerateDataKey"]),
                                            ("admin", ["kms:Decrypt", "kms:GenerateDataKey"])])
def test_key_actions_follow_the_level(tool, sample, level, actions):
    _, new = key_doc(add(tool, kms_bucket(sample), who_is("hana.sato"), level))
    assert [s for s in new["Statement"] if GR.is_mine(s, kms_bucket(sample))][0]["Action"] == actions


def test_a_group_puts_one_statement_per_person_in_one_call(tool, sample):
    # Setting group_grants off (the live default; sample mode turns it on): each of the group's people today gets
    # their own statement.
    import dataclasses
    tool = BucketsTool(dataclasses.replace(sample.settings, group_grants=False), sample.aws, sample.state,
                       clock=lambda: NOW.timestamp())
    name = kms_bucket(sample)
    doc = add(tool, name, "group/data-engineers", "read-write")
    assert ops(doc).count("PutKeyPolicy") == 1
    _, new = key_doc(doc)
    users = sorted(s["Condition"]["StringLike"]["aws:userid"] for s in new["Statement"] if GR.is_mine(s, name))
    assert users == ["*:ana.ruiz", "*:hana.sato", "*:ivo.petrov"]


def test_a_group_puts_one_statement_for_the_group_in_one_call(tool, sample):
    # Setting group_grants on: the group stays one grant.
    import dataclasses
    tool = BucketsTool(dataclasses.replace(sample.settings, group_grants=True), sample.aws, sample.state,
                       clock=lambda: NOW.timestamp())
    name, account = kms_bucket(sample), sample.aws.account_id()
    doc = add(tool, name, "group/data-engineers", "read-write")
    assert ops(doc).count("PutKeyPolicy") == 1
    _, new = key_doc(doc)
    st = [s for s in new["Statement"] if GR.is_mine(s, name)]
    assert len(st) == 1
    cond = st[0]["Condition"]
    role = "AWSReservedSSO_DataEngineer_1a2b3c4d5e6f7a8b"   # the group's sign-in role (Settings > S3 > Groups)
    assert cond["ArnLike"] == {"aws:PrincipalArn": [f"arn:aws:iam::{account}:role/{role}",
                                                    f"arn:aws:iam::{account}:role/*/{role}"]}
    assert "aws:userid" not in cond["StringLike"]
    assert cond["StringEquals"]["kms:ViaService"].startswith("s3.")
    assert any("one statement for group Data engineers" in n for n in doc["notes"])


# ------------------------------------------------------------------ apply, the card, remove

def test_apply_writes_the_key_policy_and_remove_takes_the_statement_out(tool, sample):
    name = kms_bucket(sample)
    done = apply(tool, add(tool, name, who_is("hana.sato"), "read", "reports"))
    assert done["status"] == "done", done
    assert [s["Condition"]["StringLike"]["aws:userid"] for s in mine(sample, name)] == ["*:hana.sato"]
    page = card(tool, name)
    assert any(f["label"] == "Encryption key" and "own encryption key" in f["value"] and "key's policy" in f["details"] for f in page["facts"])
    remove = next(a for a in page["actions"] if a["key"].startswith("remove-"))
    planned = tool.plan(remove["plan"], PERSON)
    assert ops(planned) == ["PutBucketPolicy", "PutKeyPolicy", "PutBucketTagging"]
    assert any("can no longer use the bucket's KMS key" in n for n in planned["notes"])
    call, new = key_doc(planned)
    assert not any(GR.is_mine(s, name) for s in new["Statement"]) and "Remove" in call["purpose"]
    assert apply(tool, planned)["status"] == "done"
    assert mine(sample, name) == []
    assert live_key(sample, name)["Statement"][0]["Sid"] == "Enable IAM User Permissions"
    assert tool.page(f"buckets/{name}", {}, PERSON)["tone"] == "ok"


def test_a_new_level_replaces_the_key_statement(tool, sample):
    name = kms_bucket(sample)
    apply(tool, add(tool, name, who_is("ana.ruiz"), "read"))
    apply(tool, add(tool, name, who_is("ana.ruiz"), "read-write"))
    st = mine(sample, name)
    assert len(st) == 1 and sorted(st[0]["Action"]) == ["kms:Decrypt", "kms:GenerateDataKey"]
    assert add(tool, name, who_is("ana.ruiz"), "read-write")["status"] == "nothing to do"


def test_other_statements_and_other_buckets_are_kept(tool, sample):
    name = kms_bucket(sample)
    region = region_of(sample, name)
    other = GR.key_statement(name + "-copy", region, GR.Grant.parse(f"person:{sample.aws.account_id()}:ivo.petrov", "read"))
    hand = {"Sid": "Someone else's", "Effect": "Allow", "Principal": {"AWS": "arn:aws:iam::111122223333:role/x"},
            "Action": "kms:Decrypt", "Resource": "*"}
    doc = live_key(sample, name)
    doc["Statement"] += [hand, other]
    sample.aws.world.key_policies[region] = json.dumps(doc)
    assert not GR.is_mine(other, name)          # a longer bucket name is not this bucket's
    apply(tool, add(tool, name, who_is("ana.ruiz")))
    sids = [s["Sid"] for s in live_key(sample, name)["Statement"]]
    assert sids[:3] == ["Enable IAM User Permissions", "Someone else's", other["Sid"]] and len(sids) == 4
    remove = next(a for a in card(tool, name)["actions"] if a["key"].startswith("remove-"))
    apply(tool, tool.plan(remove["plan"], PERSON))
    assert [s["Sid"] for s in live_key(sample, name)["Statement"]] == sids[:3]


def test_a_key_policy_changed_after_the_plan_is_refused_at_apply(tool, sample):
    name = kms_bucket(sample)
    region = region_of(sample, name)
    doc = add(tool, name, who_is("ana.ruiz"))
    key = live_key(sample, name)
    key["Statement"].append({"Sid": "Added meanwhile", "Effect": "Allow",
                             "Principal": {"AWS": "arn:aws:iam::111122223333:role/x"}, "Action": "kms:Decrypt",
                             "Resource": "*"})
    sample.aws.world.key_policies[region] = json.dumps(key)
    assert apply(tool, doc)["status"] == "refused"
    assert mine(sample, name) == []


def test_nightly_check_finds_a_statement_taken_out_by_hand_and_a_new_plan_puts_it_back(tool, sample):
    from tidewater_s3.check import check
    name = kms_bucket(sample)
    region = region_of(sample, name)
    apply(tool, add(tool, name, who_is("ana.ruiz")))
    key = live_key(sample, name)
    key["Statement"] = [s for s in key["Statement"] if not GR.is_mine(s, name)]
    sample.aws.world.key_policies[region] = json.dumps(key)
    result = check(sample.aws.s3, sample.aws.account_id(), sample.settings, fix_plans=True,
                   kms_for=lambda r: sample.aws.client("kms", r))
    entry = next(b for b in result.buckets if b["bucket"] == name)
    assert [d["setting"] for d in entry["differences"]] == ["Key policy"] and name not in result.plans
    again = add(tool, name, who_is("ana.ruiz"))
    assert ops(again) == ["PutKeyPolicy"]
    assert apply(tool, again)["status"] == "done" and len(mine(sample, name)) == 1


def test_a_role_on_a_bucket_with_people_still_gets_a_key_grant_and_leaves_the_key_policy(tool, sample):
    name = kms_bucket(sample)
    apply(tool, add(tool, name, who_is("ana.ruiz")))
    before = live_key(sample, name)
    role = f"arn:aws:iam::{sample.aws.account_id()}:role/report-builder"
    doc = add(tool, name, role, "read")
    assert "CreateGrant" in ops(doc) and "PutKeyPolicy" not in ops(doc)
    assert apply(tool, doc)["status"] == "done"
    assert live_key(sample, name) == before


# ------------------------------------------------------------------ limits and the role

def test_key_policy_call_refuses_a_policy_with_no_statement_of_its_own_and_one_too_big():
    g = GR.Grant.parse("person:111122223333:ana", "read")
    want = [GR.key_statement("b1", "us-east-1", g)]
    with pytest.raises(PlanRefused):
        GR.key_policy_call({"key": "arn:k", "policy": {"Statement": []}, "mine": []}, "b1", want)
    big = {"Statement": [{"Sid": "Own", "Effect": "Allow", "Principal": {"AWS": "x"}, "Action": "kms:*",
                          "Resource": "*", "Pad": "x" * GR.KEY_POLICY_SIZE}]}
    with pytest.raises(PlanRefused) as e:
        GR.key_policy_call({"key": "arn:k", "policy": big, "mine": []}, "b1", want)
    assert "32 KiB" in e.value.problems["kms"]
    same = {"key": "arn:k", "policy": {"Statement": [{"Sid": "Own"}] + want}, "mine": want}
    assert GR.key_policy_call(same, "b1", want) is None


def test_the_role_may_read_and_write_only_the_configured_keys_policy_with_the_lockout_check_on():
    key = "arn:aws:kms:us-east-1:111122223333:key/abc"
    doc = role_policy(from_dict({"kms_keys": {"us-east-1": key}}))
    allow = [s for s in doc["Statement"] if "kms:PutKeyPolicy" in s["Action"] and s["Effect"] == "Allow"]
    deny = [s for s in doc["Statement"] if "kms:PutKeyPolicy" in s["Action"] and s["Effect"] == "Deny"]
    assert len(allow) == 1 and allow[0]["Resource"] == key and "Condition" not in allow[0]
    assert allow[0]["Action"] == ["kms:GetKeyPolicy", "kms:PutKeyPolicy"]
    assert deny == [{"Effect": "Deny", "Resource": key, "Action": ["kms:PutKeyPolicy"],
                     "Condition": {"Bool": {"kms:BypassPolicyLockoutSafetyCheck": "true"}}}]
    assert {"GetKeyPolicy", "PutKeyPolicy"} <= set(ALLOWED["kms"])


# ------------------------------------------------------------------ read-back when KMS reshapes the policy

def test_read_back_is_done_when_kms_hands_the_statements_back_in_another_order(tool, sample):
    from tidewater_s3.check import check
    name = kms_bucket(sample)
    done = apply(tool, add(tool, name, who_is("ana.ruiz"), "read-write"))
    assert done["status"] == "done", done
    st = mine(sample, name)[0]
    assert st["Action"] == ["kms:GenerateDataKey", "kms:Decrypt"]      # the sample reshapes it, as KMS may
    assert list(st["Condition"]) == ["StringLike", "ArnLike", "StringEquals"]
    assert add(tool, name, who_is("ana.ruiz"), "read-write")["status"] == "nothing to do"
    result = check(sample.aws.s3, sample.aws.account_id(), sample.settings, fix_plans=True,
                   kms_for=lambda r: sample.aws.client("kms", r))
    entry = next(b for b in result.buckets if b["bucket"] == name)
    assert not any(d["setting"] == "Key policy" for d in entry["differences"])


def test_a_second_person_after_a_reshaped_policy_applies_and_reads_back(tool, sample):
    name = kms_bucket(sample)
    assert apply(tool, add(tool, name, who_is("ana.ruiz")))["status"] == "done"
    assert apply(tool, add(tool, name, who_is("hana.sato"), "read-write"))["status"] == "done"
    assert len(mine(sample, name)) == 2


def test_normal_statements_ignore_order_and_shape_but_not_meaning():
    g = GR.Grant.parse("person:111122223333:ana.ruiz", "read-write")
    want = GR.key_statement("b", "us-east-1", g)
    shaped = json.loads(json.dumps(want))
    shaped["Action"] = list(reversed(shaped["Action"]))
    shaped["Principal"] = "*"
    shaped["Condition"] = {op: {k.upper(): (v[::-1] if isinstance(v, list) else [v]) for k, v in keys.items()}
                           for op, keys in reversed(list(shaped["Condition"].items()))}
    assert GR.normal_statements([shaped]) == GR.normal_statements([want])
    wider = json.loads(json.dumps(want))
    wider["Condition"]["StringLike"]["aws:userid"] = "*"
    assert GR.normal_statements([wider]) != GR.normal_statements([want])
    fewer = json.loads(json.dumps(want))
    fewer["Action"] = ["kms:Decrypt"]
    assert GR.normal_statements([fewer]) != GR.normal_statements([want])
