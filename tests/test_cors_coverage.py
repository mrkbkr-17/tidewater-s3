"""CORS coverage: the origins a plan takes and refuses, each shape, refusals before and after AWS is read, rules
made or changed by hand, the read-back compare and every apply path, on made-up readings. Offline: a hand-made S3
stand-in answers from a table and records every call; one end-to-end test runs on sample mode's made-up account."""

from __future__ import annotations

import copy
import io
import json
from dataclasses import replace
from datetime import datetime, timezone

import pytest
from botocore.exceptions import ClientError
from conftest import ACCOUNT
from tidewater_s3 import cli
from tidewater_s3.apply import apply_plan, needs_name
from tidewater_s3.cors import (ALLOWED_HEADERS, ANY, CHOICES, EXPOSE_HEADERS, MAX_ORIGINS, RULE_ID, SHAPES,
                               SHAPE_WORDS,
                               check_origins, cors_needs_name, cors_rules, describe_cors, own_rule, plan_cors, rule)
from tidewater_s3.plan import Call, Plan
from tidewater_s3.recipe import TAG_MANAGED_BY, PlanRefused
from tidewater_s3.settings import Settings, SettingsError, from_dict
from tidewater_s3.state import State
from tidewater_s3.web import BucketsTool
from tidewater_toolkit.serve import Person

S = Settings()
ANY_OK = from_dict({"cors_any_origin": True})
BUCKET = "made-up-web-assets-ab12"
OTHER = "made-up-other-bucket-cd34"
APP = "https://app.example.com"
ADMIN = "https://admin.example.org"
HAND = {"ID": "by-hand", "AllowedOrigins": ["*"], "AllowedMethods": ["GET", "POST", "DELETE"]}


def err(code: str, op: str = "Call") -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": "made up"}}, op)


class FakeS3:
    """The S3 calls a CORS plan and its apply make, answered from a table of made-up buckets. fail maps a method
    to an error code (or a list of codes, used up one per call); keep_as lets a test change what S3 stores."""

    def __init__(self, buckets: dict, region: str = "us-east-1") -> None:
        self.region = region
        self.buckets = buckets
        self.calls: list[tuple[str, dict]] = []
        self.fail: dict[str, object] = {}
        self.keep_as = None

    def _call(self, name: str, kw: dict) -> dict:
        self.calls.append((name, dict(kw)))
        code = self.fail.get(name)
        if isinstance(code, list):
            code = code.pop(0) if code else None
        if code:
            raise err(code, name)
        if kw.get("ExpectedBucketOwner") not in (None, ACCOUNT):
            raise err("AccessDenied", name)
        if kw["Bucket"] not in self.buckets:
            raise err("NoSuchBucket", name)
        return self.buckets[kw["Bucket"]]

    def get_bucket_location(self, **kw):
        b = self._call("get_bucket_location", kw)
        return {"LocationConstraint": None if b["region"] == "us-east-1" else b["region"]}

    def get_bucket_tagging(self, **kw):
        b = self._call("get_bucket_tagging", kw)
        if not b.get("tags"):
            raise err("NoSuchTagSet")
        return {"TagSet": [{"Key": k, "Value": v} for k, v in b["tags"].items()]}

    def get_bucket_cors(self, **kw):
        b = self._call("get_bucket_cors", kw)
        if not b.get("cors"):
            raise err("NoSuchCORSConfiguration")
        return {"CORSRules": copy.deepcopy(b["cors"])}

    def put_bucket_cors(self, **kw):
        b = self._call("put_bucket_cors", kw)
        rules = copy.deepcopy(kw["CORSConfiguration"]["CORSRules"])
        # S3's own limits: at most 100 rules, methods from its five, one * per origin.
        assert 0 < len(rules) <= 100
        for r in rules:
            assert set(r["AllowedMethods"]) <= {"GET", "PUT", "POST", "DELETE", "HEAD"}
            assert all(o.count("*") <= 1 for o in r["AllowedOrigins"])
        b["cors"] = self.keep_as(rules) if self.keep_as else rules
        return {}

    def delete_bucket_cors(self, **kw):
        self._call("delete_bucket_cors", kw)["cors"] = []
        return {}

    def names(self) -> list[str]:
        return [n for n, _ in self.calls]


class Aws:
    """Stands in for AwsAccess: one FakeS3 per region over the same buckets."""

    def __init__(self, buckets: dict) -> None:
        self.buckets = buckets
        self.clients: dict[str, FakeS3] = {}

    def s3(self, region: str) -> FakeS3:
        return self.clients.setdefault(region, FakeS3(self.buckets, region))

    def account_id(self) -> str:
        return ACCOUNT

    def calls(self) -> list[str]:
        return [n for c in self.clients.values() for n in c.names()]


def managed(region="us-east-1") -> dict:
    return {"region": region, "tags": {TAG_MANAGED_BY: S.managed_by, "Owner": "made-up-team"}, "cors": []}


@pytest.fixture
def world():
    return Aws({BUCKET: managed(), OTHER: managed(region="eu-west-1")})


def plan(world, shape="read", origins=(APP,), settings=S, bucket=BUCKET) -> Plan:
    return plan_cors(world, ACCOUNT, settings, bucket, shape, list(origins))


def roundtrip(p: Plan) -> Plan:
    return Plan.from_dict(json.loads(json.dumps(p.to_dict())))


def apply(world, p: Plan, settings=S, confirm=None):
    return apply_plan(p, world.s3(p.region), ACCOUNT, settings=settings, confirm=confirm, sleep=lambda s: None)


# ------------------------------------------------------------------------------------------------- origins taken

@pytest.mark.parametrize("given,stored", [
    ("https://app.example.com", APP),
    ("HTTPS://App.Example.COM", APP),
    ("https://app.example.com/", APP),
    ("  https://app.example.com  ", APP),
    ("https://app.example.com:443", APP),                       # a browser leaves the default port out
    ("https://app.example.com:0443", APP),
    ("https://app.example.com:8443", "https://app.example.com:8443"),
    ("https://app.example.com:08443", "https://app.example.com:8443"),
    ("https://app.example.com:80", "https://app.example.com:80"),  # 80 is not https's default
    ("https://app.example.com:65535", "https://app.example.com:65535"),
    ("https://app.example.com:1", "https://app.example.com:1"),
    ("http://localhost", "http://localhost"),
    ("http://localhost:80", "http://localhost"),
    ("http://localhost:3000", "http://localhost:3000"),
    ("https://localhost:443", "https://localhost"),
    ("http://127.0.0.1:8080", "http://127.0.0.1:8080"),
    ("https://xn--bcher-kva.example", "https://xn--bcher-kva.example"),
    ("https://a.b", "https://a.b"),
    ("https://192.0.2.10", "https://192.0.2.10"),
    ("https://" + "a" * 63 + ".example.com", "https://" + "a" * 63 + ".example.com"),
    ("https://my-app.example.co.uk", "https://my-app.example.co.uk"),
])
def test_origin_stored_as_a_browser_sends_it(given, stored):
    assert check_origins([given], S) == [stored]


@pytest.mark.parametrize("origin", [
    "https://app.example.com:0", "https://app.example.com:65536", "https://app.example.com:99999",
    "http://localhost:0", "http://localhost:70000",
])
def test_impossible_ports_refused(origin):
    with pytest.raises(PlanRefused, match="1 to 65535"):
        check_origins([origin], S)


@pytest.mark.parametrize("origin", [
    "http://app.example.com", "ftp://app.example.com", "ws://app.example.com", "file:///tmp/x", "null",
    "app.example.com", "//app.example.com", "https://", "https:///", "https://app",
    "https://*.example.com", "https://app.*.com", "*.example.com", "https://app.example.com/path",
    "https://app.example.com:443/x", "https://app.example.com?x=1", "https://app.example.com#top",
    "https://pat" + "@" + "app.example.com", "https://app.example.com:", "https://app.example.com:123456",
    "https://app.example.com:-1", "https://app.example.com:8a", "https://.example.com", "https://app..example.com",
    "https://app.example.com.", "https://-app.example.com", "https://app-.example.com", "https://my_app.example.com",
    "https://b\xfccher.example", "https://app.example.com//", "https://app example.com", "https://app\t.example.com",
    "https://" + "a" * 64 + ".example.com", "http://localhost.example.com", "http://127.0.0.1.example.com",
    "http://[::1]", "http://127.0.0.2", "http://0.0.0.0", "https://app.example.com\nhttps://evil.example.com",
])
def test_unsafe_or_malformed_origins_refused(origin):
    with pytest.raises(PlanRefused) as caught:
        check_origins([origin], S)
    assert "origins" in caught.value.problems


def test_refusal_names_the_origin_as_given():
    with pytest.raises(PlanRefused) as caught:
        check_origins(["https://App.Example.com/path"], S)
    assert "'https://App.Example.com/path'" in caught.value.problems["origins"]


def test_same_website_written_two_ways_is_kept_once_in_order():
    assert check_origins([ADMIN, "https://APP.example.com:443/", APP, f"{ADMIN}/"], S) == [ADMIN, APP]


def test_blank_origins_skipped():
    assert check_origins(["", "  ", APP, "/"], S) == [APP]


def test_at_most_twenty_websites_counted_after_duplicates():
    twenty = [f"https://a{i}.example.com" for i in range(MAX_ORIGINS)]
    assert check_origins(twenty, S) == twenty
    assert check_origins(twenty + [twenty[0] + ":443", twenty[1].upper()], S) == twenty
    with pytest.raises(PlanRefused, match="at most 20"):
        check_origins(twenty + ["https://a20.example.com"], S)


def test_any_origin_needs_the_setting_and_stands_alone():
    with pytest.raises(PlanRefused, match="cors_any_origin"):
        check_origins([ANY], S)
    assert check_origins([ANY], ANY_OK) == [ANY]
    assert check_origins([" * ", "*"], ANY_OK) == [ANY]
    for mixed in ([ANY, APP], [APP, ANY]):
        with pytest.raises(PlanRefused, match="alone"):
            check_origins(mixed, ANY_OK)
    with pytest.raises(PlanRefused):
        check_origins(["https://*"], ANY_OK)   # the setting allows * alone, not wildcards


# -------------------------------------------------------------------------------------- shapes and requests

@pytest.mark.parametrize("shape", list(SHAPES))
def test_each_shape_is_one_fixed_rule(world, shape):
    p = plan(world, shape, [APP, ADMIN])
    (call,) = p.calls
    assert call.operation == "PutBucketCors"
    assert call.parameters == {"Bucket": BUCKET, "ExpectedBucketOwner": ACCOUNT,
                               "CORSConfiguration": {"CORSRules": [rule([APP, ADMIN], shape, 3600)]}}
    (r,) = call.parameters["CORSConfiguration"]["CORSRules"]
    assert r["ID"] == RULE_ID and r["AllowedMethods"] == list(SHAPES[shape])
    assert set(r["AllowedMethods"]) <= {"GET", "PUT", "HEAD"}
    assert r["AllowedHeaders"] == list(ALLOWED_HEADERS) and r["ExposeHeaders"] == list(EXPOSE_HEADERS)
    assert p.expected == {"cors": [r]} and p.request == {"shape": shape, "origins": [APP, ADMIN]}
    assert own_rule(r) and not needs_name(p)
    assert f"{SHAPE_WORDS[shape]} from {APP}, {ADMIN}" in p.notes[0]   # the methods themselves are in Details


def test_call_words_name_the_shape_and_count(world):
    assert plan(world, "read-upload", [APP, ADMIN]).calls[0].purpose == \
        "Let browsers on 2 websites read and upload"


@pytest.mark.parametrize("seconds", [0, 1, 600, 86_400])
def test_max_age_from_the_settings(world, seconds):
    s = from_dict({"cors_max_age_seconds": seconds})
    p = plan(world, settings=s)
    assert p.expected["cors"][0]["MaxAgeSeconds"] == seconds
    assert f"for {seconds} seconds" in p.notes[0]


@pytest.mark.parametrize("bad", [-1, 86_401, True, 1.5, "3600"])
def test_max_age_setting_checked(bad):
    with pytest.raises((SettingsError, TypeError, ValueError)):
        from_dict({"cors_max_age_seconds": bad})


@pytest.mark.parametrize("shape", ["write", "READ", "", "delete", "post", "read,upload", "on"])
def test_unknown_shape_refused_before_aws_is_read(world, shape):
    with pytest.raises(PlanRefused, match="one of"):
        plan(world, shape)
    assert world.calls() == []


@pytest.mark.parametrize("origins", [[], [""], ["http://app.example.com"], [ANY], ["https://app.example.com:0"]])
def test_bad_websites_refused_before_aws_is_read(world, origins):
    with pytest.raises(PlanRefused) as caught:
        plan(world, "read", origins)
    assert "origins" in caught.value.problems and world.calls() == []


def test_off_takes_no_websites_and_ignores_any_given(world):
    world.buckets[BUCKET]["cors"] = [rule([APP], "read", 3600)]
    p = plan(world, "off", ["not even a website"])
    assert p.request == {"shape": "off", "origins": []}
    assert [c.operation for c in p.calls] == ["DeleteBucketCors"]
    assert p.calls[0].parameters == {"Bucket": BUCKET, "ExpectedBucketOwner": ACCOUNT}
    assert p.expected == {"cors": []} and any("no longer reach" in n for n in p.notes)


def test_choices_are_the_shapes_and_off():
    assert CHOICES == ("read", "upload", "read-upload", "off")


# ----------------------------------------------------------------------------------- what is read from AWS

def test_plan_reads_location_tags_and_cors_in_order(world):
    p = plan(world)
    assert world.calls() == ["get_bucket_location", "get_bucket_tagging", "get_bucket_cors"]
    assert p.region == "us-east-1" and p.action == "cors"
    assert p.before == {"tags": world.buckets[BUCKET]["tags"], "cors": []}


def test_bucket_in_another_region_is_read_there(world):
    p = plan(world, bucket=OTHER)
    assert p.region == "eu-west-1"
    assert world.clients["us-east-1"].names() == ["get_bucket_location"]
    assert world.clients["eu-west-1"].names() == ["get_bucket_tagging", "get_bucket_cors"]


@pytest.mark.parametrize("tags", [{}, {"Owner": "made-up-team"}, {TAG_MANAGED_BY: "someone-else"},
                                  {TAG_MANAGED_BY: S.managed_by.upper()}])
def test_only_managed_buckets(world, tags):
    world.buckets[BUCKET]["tags"] = tags
    with pytest.raises(PlanRefused, match="managed bucket"):
        plan(world)
    assert "get_bucket_cors" not in world.calls()


def test_missing_bucket_and_other_owner_refused(world):
    with pytest.raises(PlanRefused, match="no bucket"):
        plan(world, bucket="made-up-missing-bucket-ef56")
    world.s3("us-east-1").fail["get_bucket_location"] = "AccessDenied"
    with pytest.raises(PlanRefused, match="another account"):
        plan(world)


@pytest.mark.parametrize("method", ["get_bucket_tagging", "get_bucket_cors"])
def test_read_failures_are_raised_not_taken_as_none(world, method):
    world.s3("us-east-1").fail[method] = "AccessDenied"
    with pytest.raises(ClientError):
        plan(world)


def test_cors_rules_reads_none_as_empty(world):
    client = world.s3("us-east-1")
    assert cors_rules(client, BUCKET, ACCOUNT) == []
    world.buckets[BUCKET]["cors"] = [HAND]
    assert cors_rules(client, BUCKET, ACCOUNT) == [HAND]
    client.fail["get_bucket_cors"] = "SlowDown"
    with pytest.raises(ClientError):
        cors_rules(client, BUCKET, ACCOUNT)


# --------------------------------------------------------------------- plans against what is on the bucket

def test_same_rule_already_there_needs_nothing(world):
    world.buckets[BUCKET]["cors"] = [rule([APP], "read", 3600)]
    p = plan(world, "read", [APP + ":443/"])
    assert p.calls == () and not needs_name(p)
    assert not any("typed back" in n for n in p.notes)


@pytest.mark.parametrize("now,ask", [
    ((["https://other.example.com"], "read"), ("read", [APP])),
    (([APP], "read"), ("upload", [APP])),
    (([APP], "read"), ("read", [APP, ADMIN])),
    (([APP], "read-upload"), ("read", [APP])),
])
def test_a_different_own_rule_is_replaced_without_the_name(world, now, ask):
    world.buckets[BUCKET]["cors"] = [rule(now[0], now[1], 3600)]
    p = plan(world, ask[0], ask[1])
    assert [c.operation for c in p.calls] == ["PutBucketCors"] and not needs_name(p)
    assert not any("by hand" in n for n in p.notes)


def test_max_age_changed_in_the_settings_is_a_new_put(world):
    world.buckets[BUCKET]["cors"] = [rule([APP], "read", 3600)]
    p = plan(world, settings=from_dict({"cors_max_age_seconds": 60}))
    assert p.calls and not needs_name(p)


def test_off_with_nothing_there_needs_nothing(world):
    p = plan(world, "off")
    assert p.calls == () and p.expected == {"cors": []} and not needs_name(p)


def test_off_removing_the_own_rule_needs_no_name(world):
    world.buckets[BUCKET]["cors"] = [rule([APP], "upload", 3600)]
    p = plan(world, "off")
    assert [c.operation for c in p.calls] == ["DeleteBucketCors"] and not needs_name(p)


def test_hand_made_rules_are_listed_and_need_the_name(world):
    world.buckets[BUCKET]["cors"] = [HAND, {"AllowedOrigins": [ADMIN], "AllowedMethods": ["PUT"]}]
    for shape in ("read", "off"):
        p = plan(world, shape)
        assert needs_name(p)
        (note,) = [n for n in p.notes if "by hand" in n]
        assert note.startswith("Replaces 2 CORS rules made or changed by hand: ")
        assert "GET/POST/DELETE from any website (*) (not made by this tool)" in note
        assert f"upload from {ADMIN} (not made by this tool)" in note and "typed back" in note


def test_own_rule_beside_a_hand_made_one_lists_only_the_hand_made(world):
    world.buckets[BUCKET]["cors"] = [rule([APP], "read", 3600), HAND]
    p = plan(world)
    assert p.calls and needs_name(p)
    (note,) = [n for n in p.notes if "by hand" in n]
    assert note.startswith("Replaces 1 CORS rule made") and APP not in note


@pytest.mark.parametrize("change", [
    {"AllowedMethods": ["GET", "HEAD", "DELETE"]},
    {"AllowedMethods": ["GET", "POST"]},
    {"AllowedMethods": []},
    {"AllowedHeaders": ["*"]},
    {"AllowedHeaders": list(ALLOWED_HEADERS) + ["x-custom"]},
    {"ExposeHeaders": ["ETag", "x-amz-meta-secret"]},
    {"ExposeHeaders": []},
    {"AllowedOrigins": ["https://*.example.com"]},
    {"AllowedOrigins": [APP, ANY]},
    {"AllowedOrigins": ["http://app.example.com"]},
    {"AllowedOrigins": []},
])
def test_own_rule_changed_by_hand_counts_as_hand_made(world, change):
    world.buckets[BUCKET]["cors"] = [{**rule([APP], "read", 3600), **change}]
    assert not own_rule(world.buckets[BUCKET]["cors"][0])
    assert "(changed by hand)" in describe_cors(world.buckets[BUCKET]["cors"])
    p = plan(world)
    assert p.calls and needs_name(p)
    assert any("made or changed by hand" in n and "(changed by hand)" in n for n in p.notes)


def test_own_rule_with_another_max_age_or_any_origin_is_still_own():
    assert own_rule(rule([APP], "read", 60))
    assert own_rule(rule([ANY], "upload", 0))
    assert own_rule({k: v for k, v in rule([APP], "read", 3600).items() if k != "MaxAgeSeconds"})
    assert not own_rule({**rule([APP], "read", 3600), "ID": "tw-s3-cors-2"})


def test_any_origin_needs_the_name_even_over_an_own_rule(world):
    world.buckets[BUCKET]["cors"] = [rule([APP], "read", 3600)]
    p = plan(world, "read", [ANY], settings=ANY_OK)
    assert needs_name(p) and any("Any website may ask" in n for n in p.notes)


def test_any_origin_already_there_needs_nothing(world):
    world.buckets[BUCKET]["cors"] = [rule([ANY], "read", 3600)]
    p = plan(world, "read", [ANY], settings=ANY_OK)
    assert p.calls == () and not needs_name(p) and not cors_needs_name(p)


def test_narrowing_any_origin_to_named_websites_needs_no_name(world):
    world.buckets[BUCKET]["cors"] = [rule([ANY], "read-upload", 3600)]
    p = plan(world, "read", [APP])
    assert p.calls and not needs_name(p)


def test_notes_say_nothing_becomes_public(world):
    p = plan(world)
    assert any("does not make anything public" in n for n in p.notes)
    assert not any("Any website" in n for n in p.notes)


def test_plan_file_roundtrip_keeps_checksum_and_name_rule(world):
    world.buckets[BUCKET]["cors"] = [HAND]
    p = plan(world)
    again = roundtrip(p)
    assert again.checksum == p.checksum and again.before == p.before and needs_name(again)


# --------------------------------------------------------------------------------------------- describe

@pytest.mark.parametrize("rules,text", [
    ([], "off"),
    ([rule([APP], "read", 3600)], f"read from {APP}"),
    ([rule([APP, ADMIN], "upload", 3600)], f"upload from {APP}, {ADMIN}"),
    ([rule([ANY], "read-upload", 0)], "read-upload from any website (*)"),
    ([HAND], "GET/POST/DELETE from any website (*) (not made by this tool)"),
    ([{"ID": "x", "AllowedOrigins": [APP], "AllowedMethods": ["GET", "HEAD"]}],
     f"read from {APP} (not made by this tool)"),
    ([{"AllowedMethods": ["PUT"]}], "upload from no website (not made by this tool)"),
    ([{}], "nothing from no website (not made by this tool)"),
    ([rule([APP], "read", 3600), HAND], f"read from {APP}; GET/POST/DELETE from any website (*) (not made by this tool)"),
])
def test_describe(rules, text):
    assert describe_cors(rules) == text


# ------------------------------------------------------------------------------------------------- apply

def test_apply_writes_and_reads_back(world):
    p = roundtrip(plan(world, "read-upload", [APP, ADMIN]))
    world.clients.clear()
    result = apply(world, p)
    assert result.status == "done" and result.message == "CORS read back and as planned."
    assert world.s3("us-east-1").names() == ["get_bucket_location", "get_bucket_tagging", "get_bucket_cors",
                                             "put_bucket_cors", "get_bucket_cors"]
    assert world.buckets[BUCKET]["cors"] == p.expected["cors"]
    assert [c["operation"] for c in result.calls] == ["PutBucketCors"] and result.differences == []
    assert plan(world, "read-upload", [APP, ADMIN]).calls == ()


def test_apply_off_deletes_and_reads_back(world):
    world.buckets[BUCKET]["cors"] = [rule([APP], "read", 3600)]
    p = plan(world, "off")
    result = apply(world, p)
    assert result.status == "done" and world.buckets[BUCKET]["cors"] == []
    assert world.s3("us-east-1").names()[-2:] == ["delete_bucket_cors", "get_bucket_cors"]


def test_apply_with_nothing_to_do(world):
    world.buckets[BUCKET]["cors"] = [rule([APP], "read", 3600)]
    p = plan(world)
    result = apply(world, p)
    assert result.status == "done" and result.message == "Nothing needed changing."
    assert "put_bucket_cors" not in world.calls()


def test_apply_in_another_region(world):
    p = plan(world, bucket=OTHER)
    assert apply(world, p).status == "done"
    assert "put_bucket_cors" in world.clients["eu-west-1"].names()


@pytest.mark.parametrize("confirm,ok", [(None, False), ("", False), (OTHER, False), (BUCKET.upper(), False),
                                        (BUCKET, True)])
def test_hand_made_rules_replaced_only_with_the_name(world, confirm, ok):
    world.buckets[BUCKET]["cors"] = [HAND]
    p = plan(world)
    result = apply(world, p, confirm=confirm)
    assert (result.status == "done") is ok
    if not ok:
        assert result.status == "refused" and "typed back" in result.message
        assert world.buckets[BUCKET]["cors"] == [HAND] and "put_bucket_cors" not in world.calls()


def test_any_origin_applied_only_with_the_name(world):
    p = plan(world, "read", [ANY], settings=ANY_OK)
    assert apply(world, p, settings=ANY_OK).status == "refused"
    assert apply(world, p, settings=ANY_OK, confirm=BUCKET).status == "done"
    assert world.buckets[BUCKET]["cors"][0]["AllowedOrigins"] == [ANY]


@pytest.mark.parametrize("change", [
    lambda w: w.buckets[BUCKET].update(cors=[rule(["https://other.example.com"], "read", 3600)]),
    lambda w: w.buckets[BUCKET].update(cors=[HAND]),
    lambda w: w.buckets[BUCKET].update(tags={}),
    lambda w: w.buckets[BUCKET]["tags"].update(Owner="made-up-other-team"),
])
def test_apply_refuses_when_the_bucket_changed_since_the_plan(world, change):
    p = plan(world)
    change(world)
    before = copy.deepcopy(world.buckets[BUCKET]["cors"])
    result = apply(world, p, confirm=BUCKET)
    assert result.status == "refused" and "changed after the plan" in result.message
    assert world.buckets[BUCKET]["cors"] == before and "put_bucket_cors" not in world.calls()


@pytest.mark.parametrize("settings,origins", [
    (from_dict({"cors_max_age_seconds": 60}), [APP]),
    (S, [ANY]),                                          # cors_any_origin switched off since
])
def test_apply_refuses_when_the_settings_changed_since_the_plan(world, settings, origins):
    p = plan(world, "read", origins, settings=ANY_OK)
    result = apply(world, p, settings=settings, confirm=BUCKET)
    assert result.status == "refused" and "settings changed" in result.message
    assert "put_bucket_cors" not in world.calls()


def test_apply_refuses_when_aws_cannot_be_read_again(world):
    p = plan(world)
    world.s3("us-east-1").fail["get_bucket_tagging"] = "AccessDenied"
    result = apply(world, p)
    assert result.status == "refused" and "put_bucket_cors" not in world.calls()


def test_apply_refuses_a_plan_edited_by_hand(world):
    p = plan(world)
    loose = replace(p, calls=(Call("PutBucketCors", {**p.calls[0].parameters, "CORSConfiguration": {"CORSRules": [
        {**p.expected["cors"][0], "AllowedMethods": ["GET", "DELETE"]}]}}, "edited"),))
    assert apply(world, loose).status == "refused"
    assert world.buckets[BUCKET]["cors"] == []


def test_write_refused_by_aws(world):
    p = plan(world)
    world.s3("us-east-1").fail["put_bucket_cors"] = "AccessDenied"
    result = apply(world, p)
    assert result.status == "failed" and "missing a permission" in result.message
    assert "Nothing was changed" in result.message
    assert world.s3("us-east-1").names()[-1] == "put_bucket_cors"


def test_read_back_refused(world):
    p = plan(world)
    world.s3("us-east-1").fail["get_bucket_cors"] = [None, "AccessDenied"]   # apply's re-plan, then the read-back
    result = apply(world, p)
    assert result.status == "failed" and "could not be read back" in result.message
    assert world.buckets[BUCKET]["cors"] == p.expected["cors"]


@pytest.mark.parametrize("mangle", [
    lambda rules: [{k: v for k, v in r.items() if k != "ExposeHeaders"} for r in rules],
    lambda rules: [{**r, "AllowedOrigins": r["AllowedOrigins"][:1]} for r in rules],
    lambda rules: rules + [HAND],
    lambda rules: [],
])
def test_read_back_that_differs(world, mangle):
    world.s3("us-east-1").keep_as = mangle
    p = plan(world, "read", [APP, ADMIN])
    result = apply(world, p)
    assert result.status == "differs" and result.message == "Read back, and the CORS rules are not as planned."
    (d,) = result.differences
    assert d["setting"] == "cors" and d["expected"] == p.expected["cors"]


def test_off_read_back_still_there(world):
    world.buckets[BUCKET]["cors"] = [rule([APP], "read", 3600)]
    p = plan(world, "off")
    client = world.s3("us-east-1")
    client.delete_bucket_cors = lambda **kw: {}   # S3 said yes but kept the rule
    result = apply(world, p)
    assert result.status == "differs"


def test_cors_calls_only_in_cors_plans(world):
    for action in ("change", "fix", "adopt", "notify", "replicate"):
        for op in ("PutBucketCors", "DeleteBucketCors"):
            sneaky = Plan(BUCKET, "us-east-1", ACCOUNT, {}, (Call(op, {"Bucket": BUCKET}, "sneak"),), {},
                          action=action)
            assert apply(world, sneaky).status == "refused", (action, op)
    for op in ("PutBucketPolicy", "PutBucketTagging", "DeleteBucket", "PutBucketReplication"):
        mixed = Plan(BUCKET, "us-east-1", ACCOUNT, {"shape": "off", "origins": []},
                     (Call(op, {"Bucket": BUCKET}, "mixed"),), {}, action="cors")
        assert apply(world, mixed).status == "refused"
    assert world.calls() == []


# ---------------------------------------------------------------------------------------- the command line

def run_cli(world, *args):
    out = io.StringIO()
    code = cli.main(list(args), aws=world, out=out)
    return code, out.getvalue()


def test_cli_dry_run_writes_nothing(world, tmp_path):
    path = tmp_path / "cors.json"
    code, text = run_cli(world, "cors", BUCKET, "read", APP, "https://admin.example.org:443", "--plan-file", str(path))
    assert code == 0 and text.startswith(f"CORS for {BUCKET} in us-east-1") and "Dry run" in text
    assert f"Note: Reading from {APP}, {ADMIN}" in text
    assert Plan.read(path).request["origins"] == [APP, ADMIN]
    assert world.buckets[BUCKET]["cors"] == []


def test_cli_apply(world):
    code, text = run_cli(world, "cors", BUCKET, "upload", APP, "--apply")
    assert code == 0 and "CORS read back and as planned" in text
    assert world.buckets[BUCKET]["cors"] == [rule([APP], "upload", 3600)]
    code, text = run_cli(world, "cors", BUCKET, "upload", APP, "--apply")
    assert code == 0 and "PutBucketCors" not in text


def test_cli_apply_over_hand_made_rules_needs_confirm(world):
    world.buckets[BUCKET]["cors"] = [HAND]
    code, text = run_cli(world, "cors", BUCKET, "read", APP, "--apply")
    assert code != 0 and world.buckets[BUCKET]["cors"] == [HAND]
    code, text = run_cli(world, "cors", BUCKET, "read", APP, "--apply", "--confirm", BUCKET)
    assert code == 0 and world.buckets[BUCKET]["cors"] == [rule([APP], "read", 3600)]


def test_cli_refuses_bad_origin_and_shape(world, capsys):
    code, _ = run_cli(world, "cors", BUCKET, "read", "http://app.example.com")
    assert code != 0 and "'http://app.example.com': use https://" in capsys.readouterr().err
    assert world.calls() == []
    with pytest.raises(SystemExit):
        run_cli(world, "cors", BUCKET, "write", APP)


def test_cli_json(world):
    code, text = run_cli(world, "cors", BUCKET, "read", APP, "--json")
    doc = json.loads(text)
    assert code == 0 and doc["status"] == "planned" and doc["plan"]["action"] == "cors"


# --------------------------------------------------------------------------------------------- the console

def test_console_form(tmp_path, world):
    tool = BucketsTool(S, world, State(tmp_path / "state"))
    form = tool.form("s3_bucket_cors", {"bucket": BUCKET}, Person("pat"))
    shape, origins = form["fields"]
    assert [c["value"] for c in shape["choices"]] == list(CHOICES) and shape["default"] == "read"
    assert origins["key"] == "origins" and "localhost" in origins["help"]
    with pytest.raises(PlanRefused, match="name the bucket"):
        tool.form("s3_bucket_cors", {}, Person("pat"))


@pytest.mark.parametrize("origins", [f"{APP}\n{ADMIN}", f"{APP}, {ADMIN}", [APP, ADMIN], f"\n{APP}\n\n{ADMIN}/\n"])
def test_console_plan_takes_lines_commas_or_a_list(tmp_path, world, origins):
    tool = BucketsTool(S, world, State(tmp_path / "state"))
    doc = tool.plan({"type": "s3_bucket", "action": "cors", "bucket": BUCKET,
                     "fields": {"shape": "read", "origins": origins}}, Person("pat"))
    assert json.dumps([APP, ADMIN]) in json.dumps(doc)


def test_console_plan_refusals(tmp_path, world):
    tool = BucketsTool(S, world, State(tmp_path / "state"))
    for fields in ({"shape": "read", "origins": "http://app.example.com"}, {"shape": "write", "origins": APP},
                   {"shape": "read", "origins": ""}, {"shape": "read", "origins": [1, 2]}):
        with pytest.raises(PlanRefused):
            tool.plan({"type": "s3_bucket", "action": "cors", "bucket": BUCKET, "fields": fields}, Person("pat"))


# ------------------------------------------------------------------------- sample mode's made-up account

def test_sample_cors_end_to_end(tmp_path):
    from tidewater_s3 import sample as SM
    from tidewater_s3.sample import Sample
    now = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
    sm = Sample(Settings(), now=lambda: now, folder=tmp_path / "state")
    try:
        web = SM._name(next(b for b in SM.BUCKETS if b["key"] == "web-assets"), SM.ACCOUNT)
        (seeded,) = sm.aws.world.buckets[web]["config"]["cors"]["CORSRules"]
        assert own_rule(seeded) and describe_cors([seeded]) == "read from https://shop.example.com"
        p = plan_cors(sm.aws, SM.ACCOUNT, sm.settings, web, "read", ["https://shop.example.com"])
        assert p.calls == ()
        p = plan_cors(sm.aws, SM.ACCOUNT, sm.settings, web, "read-upload", ["https://shop.example.com", APP])
        assert not needs_name(p)
        result = apply_plan(p, sm.aws.s3(p.region), SM.ACCOUNT, settings=sm.settings, sleep=lambda s: None)
        assert result.status == "done", result.message
        assert sm.aws.world.buckets[web]["config"]["cors"]["CORSRules"] == p.expected["cors"]
        p = plan_cors(sm.aws, SM.ACCOUNT, sm.settings, web, "off")
        assert apply_plan(p, sm.aws.s3(p.region), SM.ACCOUNT, settings=sm.settings,
                          sleep=lambda s: None).status == "done"
        assert cors_rules(sm.aws.s3(p.region), web, SM.ACCOUNT) == []
    finally:
        sm.close()


def test_reordered_cors_members_need_no_rewrite(world):
    p = plan(world, "read-upload", [APP, ADMIN])
    assert apply(world, p).status == "done"
    again = roundtrip(plan(world, "read-upload", [APP, ADMIN]))
    for values in world.buckets[BUCKET]["cors"][0].values():
        if isinstance(values, list):
            values.reverse()
    assert plan(world, "read-upload", [APP, ADMIN]).calls == ()
    assert apply(world, again).status == "done"
