"""CORS rules at S3's limits: many rules, wildcards, methods and headers S3 does not take, refused or said plainly.
Offline: the sample account's stand-in AWS and made-up readings only.

The stand-in AWS refuses CORS configurations S3 would refuse (more than 100 rules, no rounds, methods outside
GET, PUT, HEAD, POST and DELETE, at most one * in an origin or header, empty parts, long IDs, negative max age),
keeps valid ones whole, and a refused put leaves the old rules. The bucket page, check and plan say plainly when a
rule read back names a method or header S3 does not take and name no blank for an empty origin. The tool's own
input stays at its limits (20 websites, no wildcards, known shapes).
"""

from __future__ import annotations

import io
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from botocore import xform_name
from tidewater_toolkit.testing import ACCOUNT

from tidewater_s3.cli import main
from tidewater_s3.cors import MAX_ORIGINS, check_origins, cors_risks, cors_rules, describe_cors, plan_cors, rule
from tidewater_s3.recipe import BucketRequest, PlanRefused, build_plan
from tidewater_s3.sample import FakeS3, SampleAws, SampleError, World
from tidewater_s3.settings import Settings
from tidewater_s3.state import State
from tidewater_s3.web import BucketsTool

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
REGION = "us-east-1"
S = Settings(regions=(REGION,))
BUCKET = "made-up-cors-limits"
APP = "https://app.example.com"
PLAN = build_plan(BucketRequest("sales", "reports", "dev", "internal", 90, REGION), S, ACCOUNT)
B = PLAN.bucket


def hand(*origins, methods=("GET",), **more):
    return {"AllowedOrigins": list(origins), "AllowedMethods": list(methods), **more}


def good(**more):
    return {"AllowedOrigins": [APP], "AllowedMethods": ["GET"], **more}


# ------------------------------------------------------------ the stand-in AWS: what the sample keeps and refuses

@pytest.fixture
def world():
    w = World(ACCOUNT, lambda: NOW)
    w.add(BUCKET, REGION)
    return w


@pytest.fixture
def s3(world):
    return FakeS3(world, REGION)


def put(s3, *rules, **config):
    payload = config or {"CORSRules": list(rules)}
    return s3.put_bucket_cors(Bucket=BUCKET, CORSConfiguration=payload)


def test_the_sample_takes_a_hundred_rules_and_refuses_a_hundred_and_one(s3):
    hundred = [good(ID=f"made-up-{i}") for i in range(100)]
    put(s3, *hundred)
    assert s3.get_bucket_cors(Bucket=BUCKET)["CORSRules"] == hundred
    with pytest.raises(SampleError) as e:
        put(s3, *hundred, good())
    assert e.value.response["Error"]["Code"] == "MalformedXML" and "at most 100 CORS rules" in str(e.value)
    assert len(s3.get_bucket_cors(Bucket=BUCKET)["CORSRules"]) == 100   # the old rules stay


@pytest.mark.parametrize("config, said", [
    ({}, "at least one rule"), ({"CORSRules": []}, "at least one rule"), ({"CORSRules": "GET"}, "at least one rule"),
    ({"CORSRules": [7]}, "not well-formed"),
], ids=["no rules key", "empty", "text", "rule not an object"])
def test_the_sample_needs_at_least_one_rule(s3, config, said):
    with pytest.raises(SampleError) as e:
        put(s3, **config)
    assert e.value.response["Error"]["Code"] == "MalformedXML" and said in str(e.value)


def test_the_sample_refuses_a_config_that_is_not_an_object(s3):
    with pytest.raises(SampleError) as e:
        s3.put_bucket_cors(Bucket=BUCKET, CORSConfiguration="GET")
    assert e.value.response["Error"]["Code"] == "MalformedXML"


def test_the_sample_takes_every_method_one_wildcard_and_the_longest_id(s3):
    rules = [
        good(ID="x" * 255, AllowedMethods=["GET", "PUT", "HEAD", "POST", "DELETE"],
             AllowedOrigins=["*", "https://*.example.com", "https://app.example.com:*"],
             AllowedHeaders=["*", "x-amz-*", "Authorization"], ExposeHeaders=["ETag", "x-amz-*"],
             MaxAgeSeconds=0),
        good(MaxAgeSeconds=86400),
    ]
    put(s3, *rules)
    assert s3.get_bucket_cors(Bucket=BUCKET)["CORSRules"] == rules


@pytest.mark.parametrize("methods, said", [
    (["OPTIONS"], "is not a CORS method"), (["PATCH"], "is not a CORS method"), (["get"], "is not a CORS method"),
    (["GET", "OPTIONS"], "is not a CORS method"), ([""], "is not a CORS method"), ([7], "is not a CORS method"),
], ids=["OPTIONS", "PATCH", "lower case", "one of two", "empty", "number"])
def test_the_sample_refuses_a_method_s3_does_not_take(s3, methods, said):
    with pytest.raises(SampleError) as e:
        put(s3, good(AllowedMethods=methods))
    assert e.value.response["Error"]["Code"] == "MalformedXML" and said in str(e.value)
    assert "GET, PUT, HEAD, POST or DELETE" in str(e.value)


@pytest.mark.parametrize("methods", [[], None, "GET"], ids=["empty list", "missing", "text"])
def test_the_sample_needs_at_least_one_method(s3, methods):
    rule_ = {"AllowedOrigins": [APP]}
    if methods is not None:
        rule_["AllowedMethods"] = methods
    with pytest.raises(SampleError) as e:
        put(s3, rule_)
    assert e.value.response["Error"]["Code"] == "MalformedXML" and "at least one method" in str(e.value)


@pytest.mark.parametrize("origins, said", [
    ([""], "must be text, not empty"), ([None], "must be text, not empty"), ([7], "must be text, not empty"),
    (["https://*.*.example.com"], "at most one *"), (["**"], "at most one *"),
], ids=["empty text", "None", "number", "two in a domain", "two alone"])
def test_the_sample_refuses_an_origin_s3_would_refuse(s3, origins, said):
    with pytest.raises(SampleError) as e:
        put(s3, good(AllowedOrigins=origins))
    assert e.value.response["Error"]["Code"] == "MalformedXML" and said in str(e.value)


@pytest.mark.parametrize("origins", [[], None, APP], ids=["empty list", "missing", "text"])
def test_the_sample_needs_at_least_one_origin(s3, origins):
    rule_ = {"AllowedMethods": ["GET"]}
    if origins is not None:
        rule_["AllowedOrigins"] = origins
    with pytest.raises(SampleError) as e:
        put(s3, rule_)
    assert e.value.response["Error"]["Code"] == "MalformedXML" and "at least one origin" in str(e.value)


@pytest.mark.parametrize("key", ["AllowedHeaders", "ExposeHeaders"])
@pytest.mark.parametrize("headers, said", [
    ([""], "must be text, not empty"), ([None], "must be text, not empty"), ([7], "must be text, not empty"),
    (["x-*-*"], "at most one *"), (["**"], "at most one *"),
], ids=["empty text", "None", "number", "two stars", "two alone"])
def test_the_sample_refuses_a_header_s3_would_refuse(s3, key, headers, said):
    with pytest.raises(SampleError) as e:
        put(s3, good(**{key: headers}))
    assert e.value.response["Error"]["Code"] == "MalformedXML" and said in str(e.value)


@pytest.mark.parametrize("key", ["AllowedHeaders", "ExposeHeaders"])
def test_the_sample_refuses_a_header_list_given_as_text(s3, key):
    with pytest.raises(SampleError) as e:
        put(s3, good(**{key: "x-amz-*"}))
    assert e.value.response["Error"]["Code"] == "MalformedXML"


def test_the_sample_refuses_a_long_id_and_a_bad_max_age(s3):
    with pytest.raises(SampleError) as e:
        put(s3, good(ID="x" * 256))
    assert e.value.response["Error"]["Code"] == "MalformedXML" and "at most 255 characters" in str(e.value)
    with pytest.raises(SampleError) as e:
        put(s3, good(ID=7))
    assert e.value.response["Error"]["Code"] == "MalformedXML"
    for age in (-1, True, "60", 1.5):
        with pytest.raises(SampleError) as e:
            put(s3, good(MaxAgeSeconds=age))
        assert e.value.response["Error"]["Code"] == "MalformedXML"
        assert "MaxAgeSeconds must be a whole number of seconds" in str(e.value)


def test_a_refused_put_leaves_the_rules_as_they_were(s3):
    put(s3, good(ID="before"))
    before = s3.get_bucket_cors(Bucket=BUCKET)
    with pytest.raises(SampleError):
        put(s3, good(AllowedMethods=["GET"]), good(AllowedMethods=["PATCH"]))
    assert s3.get_bucket_cors(Bucket=BUCKET) == before


def test_get_returns_a_copy_of_the_rules(s3):
    put(s3, good(ID="kept"))
    got = s3.get_bucket_cors(Bucket=BUCKET)
    got["CORSRules"][0]["AllowedMethods"].append("DELETE")
    assert s3.get_bucket_cors(Bucket=BUCKET)["CORSRules"][0]["AllowedMethods"] == ["GET"]


# ------------------------------------------------------------ bad methods and headers said plainly

def test_describe_names_bad_methods_and_headers():
    rules = [
        hand(APP, methods=("GET", "PATCH")),
        hand(APP, methods=("get",), AllowedHeaders=["x-*-*", ""]),
        hand("", methods=("OPTIONS",), ExposeHeaders=["**"]),
    ]
    assert describe_cors(rules) == (
        f"GET/PATCH from {APP} (not made by this tool; S3 does not take PATCH as a method); "
        f"get from {APP} (not made by this tool; S3 does not take get as a method; "
        "S3 does not take x-*-* (more than one *) and an empty header); "
        "OPTIONS from no website (not made by this tool; S3 does not take OPTIONS as a method; "
        "S3 does not take ** (more than one *))"
    )


def test_describe_shows_no_blank_for_an_empty_origin():
    assert describe_cors([hand("", methods=("GET",))]) == "GET from no website (not made by this tool)"
    assert describe_cors([hand("", APP, methods=("GET",))]) == f"GET from {APP} (not made by this tool)"


def test_describe_leaves_the_methods_s3_takes_alone():
    assert describe_cors([hand(APP, methods=("DELETE", "POST"))]) == f"DELETE/POST from {APP} (not made by this tool)"
    assert describe_cors([hand(APP, AllowedHeaders=["*", "x-amz-*"], ExposeHeaders=["*"])]) == \
        f"GET from {APP} (not made by this tool)"


def test_risks_name_methods_and_headers_s3_does_not_take():
    assert cors_risks([hand(APP, methods=("GET", "PATCH"))], S) == [
        "Rules name a method S3 does not take: PATCH. S3 CORS takes GET, PUT, HEAD, POST and DELETE."]
    assert cors_risks([hand(APP, methods=("PATCH",)), hand(APP, methods=("OPTIONS", "PATCH"))], S) == [
        "Rules name a method S3 does not take (2 of 2 rules): PATCH and OPTIONS. "
        "S3 CORS takes GET, PUT, HEAD, POST and DELETE."]
    assert cors_risks([hand(APP, AllowedHeaders=["x-*-*", ""])], S) == [
        "Rules name a header S3 does not take: x-*-* (more than one *) and an empty header. "
        "A header cannot be empty and may have at most one *."]
    assert cors_risks([hand(APP, ExposeHeaders=["**"])], S) == [
        "Rules name a header S3 does not take: ** (more than one *). "
        "A header cannot be empty and may have at most one *."]


def test_risks_name_a_bad_rule_among_many_even_when_describe_cuts_it():
    rules = [hand(f"https://a{i}.example.com") for i in range(6)] + [hand(APP, methods=("PATCH",))]
    said = cors_risks(rules, S)
    assert said == ["Rules name a method S3 does not take (1 of 7 rules): PATCH. "
                    "S3 CORS takes GET, PUT, HEAD, POST and DELETE."]
    assert "PATCH" not in describe_cors(rules)       # only five rules are named in the line


def test_a_wide_rule_with_a_bad_method_gives_both_lines():
    said = cors_risks([hand("*", methods=("GET", "PATCH"), AllowedHeaders=["*"])], S)
    assert any(s.startswith("Any website may send requests with sign-in details") for s in said)
    assert any(s.startswith("Rules name a method S3 does not take: PATCH.") for s in said)


# ------------------------------------------------------------ the bucket page, the check and a plan

@pytest.fixture
def made(tmp_path, monkeypatch):
    world = World(ACCOUNT, lambda: NOW)
    aws = SampleAws(world)
    client = aws.s3(REGION)
    for call in PLAN.calls:
        getattr(client, xform_name(call.operation))(**call.parameters)
    settings = tmp_path / "settings.toml"
    settings.write_text(f'regions = ["{REGION}"]\nstate_dir = "{tmp_path.as_posix()}/state"\n')
    monkeypatch.setenv("TW_S3_SETTINGS", str(settings))
    tool = BucketsTool(S, aws, State(tmp_path / "pages"))

    def run(*argv):
        out, err = io.StringIO(), io.StringIO()
        code = main(["cors", B, *argv], aws=aws, out=out, err=err)
        return code, out.getvalue(), err.getvalue()

    def seed(*rules):
        world.buckets[B]["config"]["cors"] = {"CORSRules": list(rules)}

    def fact(label):
        [found] = [f for f in tool.page(f"buckets/{B}", {}, None)["facts"] if f["label"] == label]
        return found

    return SimpleNamespace(world=world, aws=aws, client=client, tool=tool, run=run, seed=seed, fact=fact)


BAD = [hand(APP, methods=("GET", "PATCH"), AllowedHeaders=["x-*-*"])]


def test_the_bucket_page_says_bad_methods_and_headers_plainly(made):
    made.seed(*BAD)
    cors = made.fact("CORS")["value"]
    assert "S3 does not take PATCH as a method" in cors and "S3 does not take x-*-* (more than one *)" in cors
    wide = made.fact("CORS too wide")["value"]
    assert "Rules name a method S3 does not take: PATCH." in wide
    assert "Rules name a header S3 does not take: x-*-* (more than one *)." in wide
    assert "replaces the rules with one safe rule" in made.fact("CORS too wide")["details"]


def test_the_check_says_them_and_keeps_the_status(made):
    def entry():
        out, err = io.StringIO(), io.StringIO()
        code = main(["check", "--json"], aws=made.aws, out=out, err=err)
        [found] = [e for e in json.loads(out.getvalue())["buckets"] if e["bucket"] == B]
        return code, found

    code, before = entry()
    made.seed(*BAD)
    after_code, after = entry()
    assert after_code == code and after["status"] == before["status"]
    assert after["cors"] == cors_risks(BAD, S)
    out, err = io.StringIO(), io.StringIO()
    main(["check"], aws=made.aws, out=out, err=err)
    text = out.getvalue()
    assert "      CORS: Rules name a method S3 does not take: PATCH." in text
    assert "the CORS lines are no differences" in text


def test_a_plan_over_a_bad_rule_names_it_and_replaces_it_with_the_name(made):
    made.seed(*BAD)
    code, out, err = made.run("read", APP, "--json")
    plan = json.loads(out)["plan"]
    [note] = [n for n in plan["notes"] if n.startswith("Replaces")]
    assert "S3 does not take PATCH as a method" in note and "S3 does not take x-*-* (more than one *)" in note
    assert made.run("read", APP, "--apply")[0] != 0
    assert made.run("read", APP, "--apply", "--confirm", B)[0] == 0
    assert cors_rules(made.client, B, ACCOUNT) == [rule([APP], "read", S.cors_max_age_seconds)]


def test_a_plan_over_a_hundred_rules_applies_on_the_sample(made):
    made.seed(*[hand(f"https://a{i}.example.com", ID=f"made-up-{i}") for i in range(100)])
    code, out, err = made.run("read", APP, "--json")
    [note] = [n for n in json.loads(out)["plan"]["notes"] if n.startswith("Replaces")]
    assert "Replaces 100 CORS rules made or changed by hand" in note and len(note) < 800
    assert made.run("read", APP, "--apply", "--confirm", B)[0] == 0
    assert cors_rules(made.client, B, ACCOUNT) == [rule([APP], "read", S.cors_max_age_seconds)]
    # After the apply the tool's own rule is the only one, and the sample keeps it as S3 would.
    assert made.run("read", APP)[0] == 0


# ------------------------------------------------------------ the tool's own input limits stay

def test_the_tool_takes_twenty_websites_and_refuses_more_and_wildcards():
    twenty = [f"https://a{i}.example.com" for i in range(MAX_ORIGINS)]
    assert check_origins(twenty, S) == twenty
    with pytest.raises(PlanRefused, match="at most 20"):
        check_origins(twenty + ["https://a20.example.com"], S)
    for bad in ("https://*.example.com", "https://app.*.com", "*"):
        with pytest.raises(PlanRefused):
            check_origins([bad], S)


def test_a_plan_writes_twenty_websites_and_the_sample_keeps_them(made):
    origins = [f"https://a{i}.example.com" for i in range(MAX_ORIGINS)]
    assert made.run("read", *origins, "--apply")[0] == 0
    assert cors_rules(made.client, B, ACCOUNT) == [rule(origins, "read", S.cors_max_age_seconds)]


def test_the_tool_refuses_an_unknown_shape_before_aws_is_read(made):
    before = made.world.buckets[B]["config"].get("cors")
    with pytest.raises(PlanRefused) as caught:
        plan_cors(made.aws, ACCOUNT, S, B, "OPTIONS", [APP])
    assert "one of" in caught.value.problems["shape"]
    assert made.world.buckets[B]["config"].get("cors") == before
