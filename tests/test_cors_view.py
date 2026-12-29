"""CORS rules as the bucket page and a plan show them: none, many, odd and wildcard rules, wildcards said plainly.

Runs on the made-up account of sample mode, and on Moto in the extra run (TW_S3_TEST_MOTO=1), where the rules go
through real requests and come back as S3 returns them. Offline either way.
"""

import io
import json
from types import SimpleNamespace

import pytest
from botocore import xform_name
from tidewater_toolkit.testing import ACCOUNT

from tidewater_s3.aws import AwsAccess
from tidewater_s3.cli import main
from tidewater_s3.cors import cors_rules, cors_warning, describe_cors, origin_reach, rule
from tidewater_s3.recipe import BucketRequest, build_plan
from tidewater_s3.sample import SampleAws
from tidewater_s3.settings import Settings
from tidewater_s3.state import State
from tidewater_s3.web import BucketsTool

from test_s3_round_trip import backend  # noqa: F401  (the fixture: Moto, or the sample with no network)

REGION = "us-east-1"
S = Settings(regions=(REGION,))
PLAN = build_plan(BucketRequest("sales", "reports", "dev", "internal", 90, REGION), S, ACCOUNT)
B = PLAN.bucket
APP = "https://app.example.com"
PLAIN = "websites that may reach the bucket from a browser"


def hand(*origins, methods=("GET",), **more):
    return {"AllowedOrigins": list(origins), "AllowedMethods": list(methods), **more}


@pytest.fixture
def bucket(backend, tmp_path, monkeypatch):  # noqa: F811
    """A bucket the tool made, whose CORS rules a test then sets by hand."""
    aws = AwsAccess() if backend is None else SampleAws(backend)
    if backend is not None:
        aws.sample = False
    client = aws.s3(REGION)
    for call in PLAN.calls:
        getattr(client, xform_name(call.operation))(**call.parameters)
    settings = tmp_path / "settings.toml"
    settings.write_text(f'regions = ["{REGION}"]\nstate_dir = "{tmp_path.as_posix()}/state"\n')
    monkeypatch.setenv("TW_S3_SETTINGS", str(settings))
    tool = BucketsTool(S, aws, State(tmp_path / "pages"))

    def put(*rules):
        client.put_bucket_cors(Bucket=B, CORSConfiguration={"CORSRules": list(rules)})

    def run(*argv):
        out, err = io.StringIO(), io.StringIO()
        code = main(["cors", B, *argv], aws=aws, out=out, err=err)
        return code, out.getvalue(), err.getvalue()

    def fact():
        [found] = [f for f in tool.page(f"buckets/{B}", {}, None)["facts"] if f["label"] == "CORS"]
        return found

    return SimpleNamespace(aws=aws, tool=tool, put=put, run=run, fact=fact, rules=lambda: cors_rules(client, B, ACCOUNT))


# ------------------------------------------------------------ what a wildcard lets in

@pytest.mark.parametrize("origin,reach", [
    (APP, ""), ("http://localhost:3000", ""), ("null", ""), ("", ""),
    ("*", "any website"), ("https://*", "any website"), ("http*", "any website"), ("http*://", "any website"),
    ("*://app.example.com", "http or https"), ("http*://app.example.com:8443", "http or https"),
    ("https://*.com", "any website"), ("https://app.*", "any website"),
    ("https://app.example.com*", "any website"),        # https://app.example.com.other.example
    ("https://*example.com", "any website"),            # https://notexample.com
    ("https://*.example.com", "any website under example.com"),
    ("HTTPS://*.Example.COM", "any website under example.com"),
    ("*.example.com", "any website under example.com"),
    ("https://*.example.com:8443", "any website under example.com"),
    ("https://*-dev.example.com", "any website under example.com"),
    ("https://app.*.example.com", "any website under example.com"),
    ("https://*.eu.example.com", "any website under eu.example.com"),
    ("http://localhost:*", "any port"), ("https://app.example.com:80*", "any port"),
])
def test_what_a_wildcard_lets_in(origin, reach):
    assert origin_reach(origin) == reach


@pytest.mark.parametrize("rules,text", [
    ([], ""), ([hand(APP)], ""), ([{}], ""),
    ([hand("*")], "any website may ask."),
    ([hand(APP), hand("*"), hand("https://*.example.com")], "any website may ask (1 of 3 rules)."),
    ([hand("https://*.example.com")], "not named one by one may ask."),
    ([hand("http://localhost:*"), hand(APP)], "not named one by one may ask (1 of 2 rules)."),
])
def test_the_warning(rules, text):
    assert (text in cors_warning(rules)) if text else cors_warning(rules) == ""


# ------------------------------------------------------------ the bucket page

def test_no_rules_show_as_off(bucket):
    assert bucket.rules() == []
    assert bucket.fact()["value"] == "off" and bucket.fact()["details"] == PLAIN
    code, out, _ = bucket.run("off")
    assert code == 0 and "already off" in out


def test_the_tools_own_rule_shows_without_a_warning(bucket):
    assert bucket.run("read", APP, "--apply")[0] == 0
    assert bucket.rules() == [rule([APP], "read", S.cors_max_age_seconds)]
    assert bucket.fact()["value"] == f"read from {APP}" and bucket.fact()["details"] == PLAIN


@pytest.mark.parametrize("origin,value,warned", [
    ("*", "any website (*)", "any website may ask."),
    ("https://app.example.com*", "any website (https://app.example.com*)", "any website may ask."),
    ("https://*.example.com", "any website under example.com (https://*.example.com)", "not named one by one"),
    ("http://localhost:*", "any port (http://localhost:*)", "not named one by one"),
])
def test_a_wildcard_is_flagged(bucket, origin, value, warned):
    bucket.put(hand(origin))
    found = bucket.fact()
    assert found["value"] == f"GET from {value} (not made by this tool)"
    assert found["details"].startswith("Wildcard: ") and warned in found["details"]


def test_the_tools_own_any_website_rule_is_flagged_too(bucket):
    bucket.put(rule(["*"], "read", 3600))
    assert bucket.fact()["value"] == "read from any website (*)"
    assert "any website may ask" in bucket.fact()["details"]


def test_a_rule_with_only_what_s3_asks_for(bucket):
    bucket.put(hand(APP, methods=("DELETE", "POST")))
    assert bucket.fact()["value"] == f"DELETE/POST from {APP} (not made by this tool)"


def test_a_hundred_rules_show_short_with_the_wildcard_first(bucket):
    many = [hand(*[f"https://a{i}-{n}.example.com" for n in range(30)], ID=f"made-up-{i}") for i in range(99)]
    many.append(hand(*[f"https://b{n}.example.com" for n in range(30)], "*", ID="last"))
    bucket.put(*many)
    assert len(bucket.rules()) == 100                                  # read whole
    found = bucket.fact()
    assert found["value"].startswith("100 rules: GET from any website (*), https://b0.example.com")
    assert "and 26 more" in found["value"] and found["value"].endswith("; and 95 more")
    assert len(found["value"]) < 1200 and "(1 of 100 rules)" in found["details"]


# ------------------------------------------------------------ plans over such rules

def test_a_plan_over_many_rules_is_short_in_words_and_whole_in_json(bucket):
    many = [hand(f"https://a{i}.example.com", ID=f"made-up-{i}") for i in range(99)] + [hand("*", ID="last")]
    bucket.put(*many)
    plan = json.loads(bucket.run("read", APP, "--json")[1])["plan"]
    [note] = [n for n in plan["notes"] if n.startswith("Replaces")]
    assert "Replaces 100 CORS rules" in note and "any website (*)" in note and len(note) < 800
    assert plan["before"]["cors"] == bucket.rules() and len(plan["before"]["cors"]) == 100


def test_hand_made_wildcard_rules_are_replaced_only_with_the_name(bucket):
    bucket.put(hand("*", methods=("GET", "PUT", "POST", "DELETE", "HEAD"), AllowedHeaders=["*"]), hand(APP))
    before = bucket.rules()
    assert bucket.run("read", APP, "--apply")[0] != 0 and bucket.rules() == before
    assert bucket.run("read", APP, "--apply", "--confirm", B)[0] == 0
    assert bucket.rules() == [rule([APP], "read", S.cors_max_age_seconds)]


@pytest.mark.parametrize("origin", ["*", "https://*.example.com", "http://localhost:*", "https://app.example.com*"])
def test_the_tool_itself_makes_no_wildcard_rule(bucket, origin):
    code, out, err = bucket.run("read", origin, "--apply")
    assert code != 0 and "origins" in out + err and bucket.rules() == []


def test_describe_keeps_odd_values_readable():
    assert describe_cors([{"AllowedOrigins": APP, "AllowedMethods": "GET"}]) == f"GET from {APP} (not made by this tool)"
    assert describe_cors([hand(7, methods=(8,))]) == "8 from 7 (not made by this tool)"
