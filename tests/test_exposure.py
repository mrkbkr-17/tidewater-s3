"""Exposure score: four checks a bucket from what the nightly check read
(public access blocked, own account only, TLS only, encrypted), weighted by exposure_weights, as one score of 100
from one function. Made-up readings and the made-up sample; no AWS calls."""

from __future__ import annotations

import io
import json
import re
from datetime import datetime, timezone

import pytest

from conftest import ACCOUNT
from tidewater_s3 import exposure as E
from tidewater_s3 import express as X
from tidewater_s3.cli import main
from tidewater_s3.grants import Grant
from tidewater_s3.recipe import tls_only_policy
from tidewater_s3.sample import Sample
from tidewater_s3.settings import SettingsError, from_dict, load_settings
from tidewater_s3.state import State

NOW = datetime(2026, 12, 18, 3, 0, tzinfo=timezone.utc)
OTHER = "444455556666"          # AWS documentation example
THIRD = "777788889999"          # AWS documentation example
BLOCK = {"BlockPublicAcls": True, "IgnorePublicAcls": True, "BlockPublicPolicy": True, "RestrictPublicBuckets": True}
B = "made-up-bucket-use1-a1b2"


def found(policy=None, pab=BLOCK, algorithm="AES256", tags=None):
    return {"public_access_block": pab, "encryption": {"algorithm": algorithm, "kms_key": None},
            "policy": tls_only_policy(B) if policy is None else policy, "tags": tags or {}}


def with_statements(*extra):
    doc = tls_only_policy(B)
    doc["Statement"] += list(extra)
    return doc


def allow(principal, condition=None, sid="Hand", effect="Allow"):
    st = {"Sid": sid, "Effect": effect, "Principal": principal, "Action": "s3:GetObject",
          "Resource": f"arn:aws:s3:::{B}/*"}
    if condition:
        st["Condition"] = condition
    return st


def entry(name, facts, status="ok", differences=()):
    return {"bucket": name, "region": "us-east-1", "status": status, "message": "", "differences": list(differences),
            "tags": {}, "exposure": facts}


def good():
    return E.facts(found(), ACCOUNT)


# ------------------------------------------------------------------ facts from a reading

def test_an_access_point_open_to_anyone_fails_own_account():
    own = lambda **more: {c["key"]: c for c in E.checks({**good(), **more})}["own_account"]   # noqa: E731
    assert own()["ok"] and own(open_points=0)["ok"] and own(open_points=True)["ok"]
    assert (own(open_points=1)["ok"], own(open_points=1)["line"]) == (False, "An access point lets anyone in")
    assert own(open_points=2)["line"] == "2 access points let anyone in"
    assert own(open_points=1, public_policy=True)["line"] == "The policy and an access point let anyone in"
    assert own(open_points=3, public_policy=True, public_acl=True)["line"] == (
        "The policy, the bucket's ACL and 3 access points let anyone in")
    # The words kept before this job are the same, letter for letter.
    assert own(public_policy=True)["line"] == "The policy lets anyone in"
    assert own(public_acl=True)["line"] == "The bucket's ACL lets anyone in"
    assert own(public_policy=True, public_acl=True)["line"] == "The policy and the bucket's ACL let anyone in"


def test_only_a_point_no_switch_stops_is_counted():
    points = [{"anyone": "yes"}, {"anyone": "yes"}, {"anyone": "in the VPC"}, {"anyone": "blocked"}, {"anyone": "no"}, None]
    assert E.open_points(points, ["RestrictPublicBuckets"]) == 2
    assert E.open_points(points, ["BlockPublicAcls", "BlockPublicPolicy"]) == 0      # the bucket's switch stops them
    assert E.open_points(points, []) == 0
    assert E.open_points(points, None) == 2          # a damaged reading stops nothing
    assert E.open_points([], ["RestrictPublicBuckets"]) == 0


def test_an_open_point_lowers_the_score_and_is_for_review_never_repair():
    policy_differs = [{"setting": "policy", "expected": "x", "found": "y"}]
    rows = [entry("a-open", {**good(), "open_points": 1}, "differs", policy_differs), entry("b-fine", good())]
    found = E.summary(rows)
    assert [(r["bucket"], r["score"]) for r in found["rows"]] == [("a-open", 75), ("b-fine", 100)]
    assert found["value"] == 88 and found["tone"] == "attention"
    assert found["lowers"] == [{"key": "own_account", "label": "Only your AWS account", "points": 12.5,
                                "buckets": ["a-open"], "action": "review"}]
    assert "a-open: 75" in E.text(found) and "NOT An access point lets anyone in" in E.text(found)

def test_a_recipe_bucket_passes_all_four():
    f = good()
    assert f == {"public_off": [], "public_policy": False, "other_accounts": 0, "other_by_grant": 0,
                 "tls_only": True, "encryption": "AES256", "kms_expected": False}
    assert all(c["ok"] for c in E.checks(f))


@pytest.mark.parametrize("switch", ["BlockPublicAcls", "IgnorePublicAcls", "BlockPublicPolicy", "RestrictPublicBuckets"])
def test_each_block_public_access_switch_off_is_named(switch):
    f = E.facts(found(pab={**BLOCK, switch: False}), ACCOUNT)
    assert f["public_off"] == [switch]
    c = E.checks(f)[0]
    assert not c["ok"] and c["line"] == f"Block Public Access: 1 switch off ({switch})"


@pytest.mark.parametrize("pab", [None, {}, "damaged", {k: "true" for k in BLOCK}, {k: 1 for k in BLOCK}])
def test_no_block_or_a_damaged_reading_is_not_blocked(pab):
    f = E.facts(found(pab=pab), ACCOUNT)
    assert len(f["public_off"]) == 4 and E.checks(f)[0]["line"] == "Block Public Access off"


@pytest.mark.parametrize("principal", ["*", {"AWS": "*"}, ["*"], {"AWS": ["*", f"arn:aws:iam::{ACCOUNT}:root"]}])
def test_a_statement_for_anyone_is_public_and_not_own_account(principal):
    f = E.facts(found(policy=with_statements(allow(principal))), ACCOUNT)
    assert f["public_policy"] is True
    own = E.checks(f)[1]
    assert not own["ok"] and own["line"] == "The policy lets anyone in"
    # The block still on: public access passes, and says the block stops the statement.
    assert E.checks(f)[0]["ok"] and "the block stops it" in E.checks(f)[0]["line"]


def test_not_principal_allow_is_anyone_and_an_open_policy_with_the_block_off_says_so():
    st = {"Sid": "Odd", "Effect": "Allow", "NotPrincipal": {"AWS": f"arn:aws:iam::{OTHER}:root"}, "Action": "s3:*",
          "Resource": "*"}
    f = E.facts(found(policy=with_statements(st), pab=None), ACCOUNT)
    assert f["public_policy"] and E.checks(f)[0]["line"] == "Block Public Access off; the policy lets anyone in"


def test_anyone_with_a_condition_is_not_public():
    st = allow("*", {"StringEquals": {"aws:SourceVpce": "vpce-0madeup"}})
    f = E.facts(found(policy=with_statements(st)), ACCOUNT)
    assert f["public_policy"] is False and f["other_accounts"] == 0 and E.checks(f)[1]["ok"]


@pytest.mark.parametrize("principal", [
    {"AWS": f"arn:aws:iam::{OTHER}:root"}, {"AWS": OTHER}, {"AWS": [f"arn:aws:iam::{OTHER}:role/made-up"]},
    f"arn:aws:iam::{OTHER}:user/made-up", {"AWS": f"arn:aws:sts::{OTHER}:assumed-role/made-up/session"}])
def test_another_account_in_any_shape_is_counted(principal):
    f = E.facts(found(policy=with_statements(allow(principal))), ACCOUNT)
    assert f["other_accounts"] == 1 and f["other_by_grant"] == 0
    assert E.checks(f)[1] == {"key": "own_account", "label": "Only your AWS account", "ok": False,
                              "line": "1 other account let in"}


def test_principal_account_condition_and_counting_accounts_once():
    sts = [allow({"AWS": "*"}, {"StringEquals": {"aws:PrincipalAccount": [OTHER, ACCOUNT]}}, sid="A"),
           allow({"AWS": f"arn:aws:iam::{OTHER}:role/x"}, sid="B"), allow({"AWS": THIRD}, sid="C")]
    f = E.facts(found(policy=with_statements(*sts)), ACCOUNT)
    assert f["other_accounts"] == 2 and E.checks(f)[1]["line"] == "2 other accounts let in"


def test_own_account_services_and_denials_are_not_other_accounts():
    sts = [allow({"AWS": f"arn:aws:iam::{ACCOUNT}:role/reader"}, sid="Own"),
           allow({"Service": "logging.s3.amazonaws.com"}, sid="Svc"),
           allow({"AWS": f"arn:aws:iam::{OTHER}:root"}, sid="No", effect="Deny")]
    f = E.facts(found(policy=with_statements(*sts)), ACCOUNT)
    assert f["other_accounts"] == 0 and not f["public_policy"] and E.checks(f)[1]["line"] == "Only this account"


def test_a_tw_s3_grant_to_another_account_counts_and_says_so():
    s = from_dict({"grant_accounts": [OTHER]})
    g = Grant.parse(OTHER, "read")
    g.validate(ACCOUNT, s)
    tags = {g.sid: g.value}
    f = E.facts(found(policy=with_statements(*g.statements(B)), tags=tags), ACCOUNT, tags)
    assert f["other_accounts"] == 1 and f["other_by_grant"] == 1
    assert E.checks(f)[1]["line"] == "1 other account let in by tw-s3 grants"
    hand = allow({"AWS": THIRD}, sid="ByHand")
    f2 = E.facts(found(policy=with_statements(*g.statements(B), hand), tags=tags), ACCOUNT, tags)
    assert E.checks(f2)[1]["line"] == "2 other accounts let in (1 by tw-s3 grants)"


def test_grant_tags_changed_by_hand_count_as_policy():
    f = E.facts(found(policy=with_statements(allow({"AWS": OTHER}))), ACCOUNT, {"TwGrantbroken": "nonsense"})
    assert f["other_accounts"] == 1 and f["other_by_grant"] == 0


def test_a_person_grant_of_this_account_is_own_account():
    g = Grant.parse("person:" + ACCOUNT + ":made.up", "read")
    tags = {g.sid: g.value}
    f = E.facts(found(policy=with_statements(*g.statements(B)), tags=tags), ACCOUNT, tags)
    assert f["other_accounts"] == 0 and not f["public_policy"]


def test_no_account_number_or_policy_is_kept():
    sts = [allow({"AWS": f"arn:aws:iam::{OTHER}:root"}), allow({"AWS": THIRD}, sid="T")]
    kept = json.dumps(E.facts(found(policy=with_statements(*sts)), ACCOUNT))
    assert not re.search(r"[0-9]{12}", kept) and "Statement" not in kept


EXPRESS_ARN = "arn:aws:s3express:us-east-1:111122223333:bucket/logs--use1-az4--x-s3"


@pytest.mark.parametrize("change, ok", [
    ({}, True),
    ({"Action": ["s3express:CreateSession", "s3express:*"]}, True),
    ({"Action": "s3express:CreateSession"}, False),
    ({"Action": "s3:*"}, False),                                # not the actions of a high-speed bucket
    ({"Resource": EXPRESS_ARN + "/raw/*"}, False),
    ({"Resource": "arn:aws:s3:::logs/*"}, False),                # not S3 Express's actions
    ({"Condition": {"Bool": {"aws:SecureTransport": "true"}}}, False),
])
def test_tls_only_knows_the_rule_of_a_high_speed_bucket(change, ok):
    """The rule Tidewater itself gives a high-speed bucket counts on one it only looks at too."""
    assert X.arn("logs--use1-az4--x-s3", "us-east-1", "111122223333") == EXPRESS_ARN
    policy = {"Statement": [{**X.tls_only(EXPRESS_ARN), **change}]}
    assert E.facts({**found(), "policy": policy}, ACCOUNT)["tls_only"] is ok


@pytest.mark.parametrize("policy, ok", [
    (None, True),
    ({"Statement": []}, False),
    ({"Version": "2012-10-17"}, False),
    ({"Statement": {"Sid": "One", "Effect": "Deny", "Principal": "*", "Action": "s3:*", "Resource": "*",
                    "Condition": {"Bool": {"aws:SecureTransport": False}}}}, True),
    ({"Statement": [{"Effect": "Deny", "Principal": {"AWS": "*"}, "Action": ["s3:*"], "Resource": "*",
                     "Condition": {"BoolIfExists": {"aws:SecureTransport": ["false"]}}}]}, True),
    ({"Statement": [{"Effect": "Deny", "Principal": "*", "Action": "*", "Resource": "*",
                     "Condition": {"Bool": {"AWS:SecureTransport": "FALSE"}}}]}, True),
    ({"Statement": [tls_only_policy(B)["Statement"][1]]}, False),   # TLS 1.2 floor alone: plain HTTP not refused
    ({"Statement": [{**tls_only_policy(B)["Statement"][0], "Effect": "Allow"}]}, False),
    ({"Statement": [{**tls_only_policy(B)["Statement"][0], "Action": "s3:GetObject"}]}, False),
    ({"Statement": [{**tls_only_policy(B)["Statement"][0], "Principal": {"AWS": OTHER}}]}, False),
    ({"Statement": [{**tls_only_policy(B)["Statement"][0], "Condition": {"Bool": {"aws:SecureTransport": "true"}}}]}, False),
    ({"Statement": [{**tls_only_policy(B)["Statement"][0], "Condition": "damaged"}]}, False),
    ("damaged", False),
])
def test_tls_only(policy, ok):
    f = E.facts({**found(), "policy": tls_only_policy(B) if policy is None else policy}, ACCOUNT)
    assert f["tls_only"] is ok
    assert E.checks(f)[2]["line"] == ("Refuses requests without TLS" if ok else "Takes requests without TLS")


@pytest.mark.parametrize("algorithm, expected, ok, line", [
    ("AES256", None, True, "Encrypted with S3's keys"),
    ("aws:kms", "aws:kms", True, "Encrypted with a KMS key"),
    ("aws:kms:dsse", "aws:kms", True, "Encrypted with a KMS key"),
    ("AES256", "aws:kms", False, "S3's own keys; its sensitivity asks for a KMS key"),
    (None, "AES256", False, "No default encryption"),
    ("ROT13", None, False, "No default encryption"),
])
def test_encryption(algorithm, expected, ok, line):
    f = E.facts(found(algorithm=algorithm), ACCOUNT, expected_algorithm=expected)
    assert E.checks(f)[3]["ok"] is ok and E.checks(f)[3]["line"] == line


def test_a_damaged_encryption_reading_is_none():
    f = E.facts({**found(), "encryption": "damaged"}, ACCOUNT)
    assert f["encryption"] is None and not E.checks(f)[3]["ok"]


# ------------------------------------------------------------------ the score

def test_no_buckets_and_not_read_yet_are_never_a_zero():
    assert E.summary([])["value"] is None and E.summary([])["line"] == "No buckets yet"
    old = {"bucket": B, "status": "ok", "differences": []}            # a check kept before this job: no facts
    s = E.summary([old, {"bucket": "u", "status": "unreadable"}])
    assert s["value"] is None and s["segments"] is None and s["unknown"] == [B, "u"]
    assert s["line"] == "Worked out at the next nightly check"


def test_gone_buckets_and_junk_entries_are_left_out():
    s = E.summary([{"bucket": "gone", "status": "missing"}, "junk", {"bucket": ""}, {"status": "ok"},
                   entry(B, good())])
    assert [r["bucket"] for r in s["rows"]] == [B] and s["unknown"] == []


@pytest.mark.parametrize("damaged", [{}, {"public_off": "all"}, {**{k: None for k in E.FACT_KEYS}},
                                     "facts", {**good(), "other_accounts": True}])
def test_damaged_facts_are_not_read(damaged):
    s = E.summary([entry(B, damaged)])
    assert s["value"] is None and s["unknown"] == [B]


def test_all_passing_is_100_all_nine_segments_and_green():
    s = E.summary([entry("a", good()), entry("b", good())])
    assert (s["value"], s["segments"], s["tone"], s["lowers"]) == (100, 9, "ok", [])
    assert s["line"] == "Every bucket: closed to the public, only your AWS account, encrypted connections, encryption on"
    assert E.summary([entry("a", good())])["line"] == "closed to the public, only your AWS account, encrypted connections, encryption on"


def test_scores_weights_and_what_lowers_it():
    no_tls = {**good(), "tls_only": False}
    open_ = {**good(), "public_off": ["BlockPublicAcls"], "other_accounts": 1}
    s = E.summary([entry("a", good()), entry("b", no_tls), entry("c", open_)])
    rows = {r["bucket"]: r["score"] for r in s["rows"]}
    assert rows == {"a": 100, "b": 80, "c": 35}
    assert [r["bucket"] for r in s["rows"]] == ["c", "b", "a"]          # lowest first
    assert s["value"] == round((100 + 80 + 35) / 3) == 72
    assert [(x["key"], x["points"], x["buckets"]) for x in s["lowers"]] == [
        ("public_blocked", 13.3, ["c"]), ("own_account", 8.3, ["c"]), ("tls_only", 6.7, ["b"])]
    assert round(100 - sum(x["points"] for x in s["lowers"])) == s["value"]
    assert s["line"] == "Public access not blocked: 1 bucket · 2 more checks" and s["tone"] == "attention"


def test_weights_change_the_score_and_zero_leaves_a_check_out():
    no_tls = {**good(), "tls_only": False}
    w = {**E.DEFAULT_WEIGHTS, "tls_only": 0}
    s = E.summary([entry("b", no_tls)], w)
    assert s["value"] == 100 and s["lowers"] == [] and s["rows"][0]["lowers"] == []
    s = E.summary([entry("b", no_tls)], {"public_blocked": 10, "own_account": 10, "tls_only": 70, "encrypted": 10})
    assert s["value"] == 30 and s["weights"]["tls_only"] == 70


def test_under_100_never_lights_all_nine():
    assert E.segments(99) == 8 and E.segments(100) == 9 and E.segments(0) == 0 and E.segments(50) == 4
    assert E.segments(None) is None


def test_repair_when_the_recipe_puts_it_back_else_review():
    no_tls = {**good(), "tls_only": False}
    drifted = entry("b", no_tls, "differs", [{"setting": "policy", "expected": {}, "found": None}])
    s = E.summary([drifted, entry("c", {**good(), "other_by_grant": 1, "other_accounts": 1})])
    acts = {x["key"]: x["action"] for x in s["lowers"]}
    assert acts == {"own_account": "review", "tls_only": "repair"}
    # Not differing on that setting: the check found nothing the recipe would change.
    s = E.summary([entry("b", no_tls, "differs", [{"setting": "versioning"}])])
    assert s["lowers"][0]["action"] == "review"
    # Some buckets repairable, one not: review.
    s = E.summary([drifted, entry("d", no_tls)])
    assert s["lowers"][0]["action"] == "review"


def test_unknown_buckets_are_named_on_the_line():
    s = E.summary([entry("a", good()), {"bucket": "u", "status": "unreadable"}])
    assert s["value"] == 100 and s["line"].endswith("· 1 not read") and s["unknown"] == ["u"]


def test_the_text():
    no_tls = {**good(), "tls_only": False}
    out = E.text(E.summary([entry("a", good()), entry("b", no_tls), {"bucket": "u", "status": "unreadable"}],
                           as_of="2026-12-18T02:30:00Z"))
    assert out.splitlines()[0] == "Exposure: 90 of 100. Connections without encryption allowed: 1 bucket · 1 not read."
    assert "From the check of 2026-12-18 02:30 UTC." in out
    assert "  Connections without encryption allowed (-10): b (review: tw-s3 who NAME)" in out
    assert "  b: 80 · ok Block Public Access on · ok Only this account · NOT Takes requests without TLS" in out
    assert out.endswith("  u: not read at the last check")
    assert E.text(E.summary([])).startswith("Exposure: not known yet. No buckets yet.")


# ------------------------------------------------------------------ settings

def test_weights_from_the_settings_keep_defaults_for_checks_left_out():
    assert E.weights(from_dict({})) == E.DEFAULT_WEIGHTS == {"public_blocked": 40, "own_account": 25,
                                                             "tls_only": 20, "encrypted": 15}
    assert E.weights(from_dict({"exposure_weights": {"tls_only": 50}})) == {**E.DEFAULT_WEIGHTS, "tls_only": 50}
    assert E.weights(None) == E.DEFAULT_WEIGHTS


@pytest.mark.parametrize("value, words", [
    ({"tls": 10}, "'tls' is not a check"),
    ({"tls_only": True}, "exposure_weights.tls_only must be a whole number 0 to 100"),
    ({"tls_only": -1}, "0 to 100"), ({"tls_only": 101}, "0 to 100"), ({"tls_only": 2.5}, "0 to 100"),
    ({"tls_only": "20"}, "0 to 100"),
    ({k: 0 for k in E.CHECKS}, "at least one check must weigh more than 0"),
    ([1, 2], "must be a table"),
])
def test_bad_weights_are_refused(value, words):
    with pytest.raises(SettingsError, match=re.escape(words)):
        from_dict({"exposure_weights": value})


def test_a_settings_file_table(tmp_path):
    p = tmp_path / "s.toml"
    p.write_text(f'state_dir = "{tmp_path}"\n[exposure_weights]\npublic_blocked = 60\nencrypted = 0\n')
    s = load_settings(p, environ={})
    assert E.weights(s) == {"public_blocked": 60, "own_account": 25, "tls_only": 20, "encrypted": 0}


# ------------------------------------------------------------------ the check, the Overview and tw-s3 exposure

@pytest.fixture
def sample(tmp_path):
    s = Sample(from_dict({}), now=lambda: NOW, folder=tmp_path)
    yield s
    s.close()


def test_the_sample_check_keeps_facts_and_the_overview_card_agrees(sample):
    last = sample.state.last_check()
    buckets = last["result"]["buckets"]
    assert all(set(b["exposure"]) == set(E.FACT_KEYS) for b in buckets if b["status"] in ("ok", "differs"))
    kms = [b for b in buckets if b["exposure"]["kms_expected"]]
    assert kms and all(b["exposure"]["encryption"] == "aws:kms" for b in kms)
    found = E.summary(buckets, E.weights(sample.settings), last["at"])
    assert found["value"] == 96 and found["segments"] == 8
    assert {x["key"]: x["action"] for x in found["lowers"]} == {"own_account": "review", "tls_only": "repair"}
    from tidewater_s3.web import BucketsTool
    tool = BucketsTool(sample.settings, sample.aws, sample.state, clock=lambda: NOW.timestamp())
    board = tool._overview()["board"]
    card = next(p for r in board for p in r["panels"] if p.get("key") == "access")      # it opens the checks of every bucket
    pop = card["pop"]
    assert pop["value"] == "96" and pop["aside"]["kind"] == "split"
    seg = pop["rows"][0]["panels"][0]
    assert seg["kind"] == "segbars" and len(seg["items"]) == found["known"] and len(seg["names"]) == 4
    lowers = pop["rows"][1]["panels"][0]["rows"]
    assert [r["button"]["label"] for r in lowers] == ["Review", "Repair plan"]
    assert lowers[1]["button"]["action"]["plan"]["action"] == "fix"


def test_no_card_before_the_first_check(tmp_path):
    from tidewater_s3.web import BucketsTool
    s = from_dict({"state_dir": str(tmp_path)})
    tool = BucketsTool(s, None, State(tmp_path), clock=lambda: NOW.timestamp())
    assert tool.exposure([], None) is None and tool.exposure([], {"result": None}) is None


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    code = main(argv, out=out, err=err, inp=io.StringIO(""))
    return code, out.getvalue(), err.getvalue()


def settings_file(tmp_path, extra=""):
    p = tmp_path / "settings.toml"
    p.write_text(f'state_dir = "{tmp_path / "state"}"\n{extra}')
    return str(p)


def test_tw_s3_exposure_reads_the_kept_check(tmp_path):
    no_tls = {**good(), "tls_only": False}
    State(tmp_path / "state").save_check({"status": "differences", "clean": False, "managed": 2,
                                          "counts": {"ok": 2}, "unmanaged_skipped": 0,
                                          "buckets": [entry("a", good()), entry("b", no_tls)], "errors": []})
    code, out, err = run(["exposure", "--json", "--settings", settings_file(tmp_path)])
    doc = json.loads(out)
    assert code == 0 and err == "" and doc["value"] == 90 and doc["as_of"]
    code, out, _ = run(["exposure", "--settings", settings_file(tmp_path, "[exposure_weights]\ntls_only = 0\n")])
    assert code == 0 and out.startswith("Exposure: 100 of 100.")


def test_tw_s3_exposure_with_nothing_kept(tmp_path):
    code, out, _ = run(["exposure", "--json", "--settings", settings_file(tmp_path)])
    doc = json.loads(out)
    assert code == 0 and doc["value"] is None and doc["rows"] == [] and doc["line"] == "No buckets yet"
