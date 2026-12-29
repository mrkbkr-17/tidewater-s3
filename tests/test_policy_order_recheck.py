"""The check before Apply compares plans by meaning, not text. AWS hands back the same policy (a
KMS key policy, a bucket policy) with its keys in another order from one read to the next, so a policy rebuilt at
apply time can be spelled differently from the planned one although nothing changed: that must still apply, and a
real change must still stop it. Offline: made-up sample account and pure functions."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest

from kept_people import who as who_is
from tidewater_s3 import network as NET
from tidewater_s3 import tables as T
from tidewater_s3.apply import apply_plan
from tidewater_s3.plan import Call, Plan, check_again, meaning, same
from tidewater_s3.sample import SAMPLE_VPCE, Sample
from tidewater_s3.settings import Settings
from tidewater_s3.web import BucketsTool
from tidewater_toolkit.serve import Person

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
PERSON = Person("sam-rivera", "admin")
SALES = "crm-prod-use1-k3x9"
SRC = Path(__file__).resolve().parents[1] / "src" / "tidewater_s3"


def flipped(value):
    """The same document with every object's keys in reverse order, as KMS or S3 may hand it back."""
    if isinstance(value, dict):
        return {k: flipped(value[k]) for k in reversed(list(value))}
    if isinstance(value, list):
        return [flipped(v) for v in value]
    return value


def respelled(text: str) -> str:
    out = json.dumps(flipped(json.loads(text)), indent=2)
    assert out != text
    return out


@pytest.fixture
def sm(tmp_path):
    s = Sample(Settings(), now=lambda: NOW, folder=tmp_path / "state")
    yield s
    s.close()


@pytest.fixture
def tool(sm):
    return BucketsTool(sm.settings, sm.aws, sm.state, clock=lambda: NOW.timestamp())


def run(sm, p, confirm=None):
    return apply_plan(p, sm.aws.s3(p.region), sm.aws.account_id(), confirm=confirm, settings=sm.settings,
                      target_for=lambda service, r: sm.aws.client(service, r),
                      kms_for=lambda r: sm.aws.client("kms", r))


def kms_bucket(sm):
    return next(n for n in sm.aws.world.buckets if n.startswith("ledger-prod-use1-"))


def grant(tool, bucket, who=who_is("ana.ruiz"), level="read"):
    return tool.plan({"action": "grant", "bucket": bucket, "fields": {"who": who, "level": level, "folder": ""}},
                     PERSON)


# ------------------------------------------------------------------ meaning

def test_meaning_ignores_key_order_in_policy_text_but_not_list_order_or_values():
    a = {"Policy": '{"a": 1, "b": {"c": 2, "d": [1, 2]}}', "x": "{not json", "n": 3}
    assert same(a, {"Policy": '{"b": {"d": [1, 2], "c": 2}, "a": 1}', "x": "{not json", "n": 3})
    assert not same(a, {"Policy": '{"b": {"d": [2, 1], "c": 2}, "a": 1}', "x": "{not json", "n": 3})
    assert not same(a, {"Policy": '{"b": {"d": [1, 2], "c": 9}, "a": 1}', "x": "{not json", "n": 3})
    assert not same(a, {**a, "n": 4}) and not same(a, {**a, "x": "{not json!"})
    assert meaning("[1]") == "[1]" and meaning("plain") == "plain" and same((1, 2), [1, 2])


def test_plans_compare_by_meaning_field_by_field():
    def plan(policy, purpose="Write the policy", before=None):
        return Plan("b", "us-east-1", "111122223333", {"do": "x"},
                    (Call("PutBucketPolicy", {"Bucket": "b", "Policy": policy}, purpose),),
                    {"policy": json.loads(policy)}, action="network", before=before)
    one = plan('{"Version": "2012-10-17", "Statement": [{"Sid": "A", "Effect": "Deny"}]}')
    other = plan('{"Statement": [{"Effect": "Deny", "Sid": "A"}], "Version": "2012-10-17"}')
    assert one != other and same(one, other)
    assert not same(one, plan('{"Version": "2012-10-17", "Statement": [{"Sid": "A", "Effect": "Allow"}]}'))
    assert not same(one, plan(one.calls[0].parameters["Policy"], purpose="Other words"))
    assert not same(one, plan(one.calls[0].parameters["Policy"], before={"tags": {}}))
    assert not same(one.calls[0], Call("PutBucketPolicy", dict(one.calls[0].parameters), one.calls[0].purpose, "s3control"))


def test_table_buckets_use_the_shared_comparison():
    assert T.check_again is check_again


def test_no_check_before_apply_compares_plan_text():
    """Every recheck goes through same(); a plain == on rebuilt plans would refuse a policy AWS only reordered."""
    plain = re.compile(r"(rebuilt|rebuild\(\)|after)(\.(calls|expected|before))?\s*!=\s*\(?plan\b|"
                       r"\(rebuilt\.\w+, [^)]*\)\s*!=")
    found = [f"{f.name}:{n}" for f in sorted(SRC.rglob("*.py"))
             for n, line in enumerate(f.read_text().splitlines(), 1) if plain.search(line)]
    assert found == []


# ------------------------------------------------------------------ access grants (key policy, bucket policy)

def test_a_grant_applies_when_kms_hands_the_key_policy_back_in_another_order(tool, sm):
    name = kms_bucket(sm)
    region = sm.aws.world.buckets[name]["region"]
    doc = grant(tool, name)
    assert "PutKeyPolicy" in [c["operation"] for c in doc["plan"]["calls"]]
    kms = sm.aws.client("kms", region)
    arn = kms.describe_key(KeyId="x")["KeyMetadata"]["Arn"]
    sm.aws.world.key_policies[region] = respelled(kms.get_key_policy(KeyId=arn, PolicyName="default")["Policy"])
    done = tool.apply({"plan": doc["plan"]}, PERSON)
    assert done["status"] == "done", done


def test_a_grant_applies_when_s3_hands_the_bucket_policy_back_in_another_order(tool, sm):
    name = kms_bucket(sm)
    doc = grant(tool, name)
    config = sm.aws.world.buckets[name]["config"]
    config["policy"] = respelled(config["policy"])
    done = tool.apply({"plan": doc["plan"]}, PERSON)
    assert done["status"] == "done", done


def test_a_grant_is_still_refused_when_the_key_policy_really_changed(tool, sm):
    name = kms_bucket(sm)
    region = sm.aws.world.buckets[name]["region"]
    doc = grant(tool, name)
    kms = sm.aws.client("kms", region)
    arn = kms.describe_key(KeyId="x")["KeyMetadata"]["Arn"]
    key = flipped(json.loads(kms.get_key_policy(KeyId=arn, PolicyName="default")["Policy"]))
    key["Statement"].append({"Sid": "Added meanwhile", "Effect": "Allow", "Principal": {"AWS": "*"},
                             "Action": "kms:Decrypt", "Resource": "*"})
    sm.aws.world.key_policies[region] = json.dumps(key)
    assert tool.apply({"plan": doc["plan"]}, PERSON)["status"] == "refused"


# ------------------------------------------------------------------ network rule (bucket policy)

def test_a_network_rule_applies_when_the_bucket_policy_comes_back_in_another_order(sm):
    p = NET.plan_network(sm.aws, sm.aws.account_id(), sm.settings, SALES, "only", ("vpce-0a1b2c3d4e5f60718",), ())
    config = sm.aws.world.buckets[SALES]["config"]
    config["policy"] = respelled(config["policy"])
    done = run(sm, p, confirm=SALES)
    assert done.status == "done", done.message


def test_a_network_rule_is_still_refused_when_the_bucket_policy_really_changed(sm):
    p = NET.plan_network(sm.aws, sm.aws.account_id(), sm.settings, SALES, "only", ("vpce-0a1b2c3d4e5f60718",), ())
    config = sm.aws.world.buckets[SALES]["config"]
    doc = flipped(json.loads(config["policy"]))
    doc["Statement"].append({"Sid": "Added meanwhile", "Effect": "Deny", "Principal": "*", "Action": "s3:GetObject",
                             "Resource": f"arn:aws:s3:::{SALES}/*"})
    config["policy"] = json.dumps(doc)
    done = run(sm, p, confirm=SALES)
    assert done.status == "refused" and "changed after the plan was made" in done.message


def test_grant_survives_statement_and_tag_reordering(tool, sm):
    name = kms_bucket(sm)
    assert tool.apply({"plan": grant(tool, name)["plan"]}, PERSON)["status"] == "done"
    doc = grant(tool, name, level="read-write")
    config = sm.aws.world.buckets[name]["config"]
    policy = json.loads(config["policy"])
    assert len(policy["Statement"]) > 1
    policy["Statement"].reverse()
    config["policy"] = json.dumps(policy)
    config["tagging"]["TagSet"].reverse()
    assert tool.apply({"plan": doc["plan"]}, PERSON)["status"] == "done"


def test_policy_alternatives_are_unordered_and_every_value_counts():
    def policy(items):
        return {"Policy": json.dumps({"Statement": [{"Effect": "Allow", "Action": items,
                "Principal": {"AWS": items}, "Resource": items, "Condition": {"StringEquals": {"x": items}}}]})}
    assert same(policy(["a", "b"]), policy(["b", "a"]))
    assert not same(policy(["a", "b"]), policy(["b", "b", "a"]))


@pytest.mark.parametrize("field", ["TagSet", "Grants", "Operations", "Transitions", "FilterRules"])
def test_unordered_members_keep_duplicates(field):
    a, b = {"Key": "a"}, {"Key": "b"}
    assert same({field: [a, b]}, {field: [b, a]})
    assert not same({field: [a, b]}, {field: [a, b, b]})


def test_calls_rules_and_unknown_lists_stay_ordered():
    calls = [Call("One", {}, "first"), Call("Two", {}, "second")]
    assert not same(calls, calls[::-1])
    for name in ("CORSRules", "CacheBehaviors", "unknown"):
        assert not same({name: {"Items": [1, 2]}}, {name: {"Items": [2, 1]}})


def test_cors_rules_keep_their_order():
    rows = [{"ID": "one"}, {"ID": "two"}]
    assert not same({"CORSRules": rows}, {"CORSRules": rows[::-1]})


def test_tag_values_are_literal_even_when_the_tag_is_named_policy():
    assert not same({"tags": {"Policy": '{"x":1}'}}, {"tags": {"Policy": '{"x": 1}'}})


def test_lifecycle_moves_compare_by_content_but_request_steps_keep_their_order():
    moves = [{"Days": 30}, {"Days": 90}]
    assert same({"transitions": moves}, {"transitions": moves[::-1]})
    assert not same({"transitions": ["a", "b"]}, {"transitions": ["b", "a"]})
