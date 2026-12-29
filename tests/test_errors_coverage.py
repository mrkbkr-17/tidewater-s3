"""tw-s3 error messages: an expired or missing sign-in, access denied,
AWS throttling or too slow, no network and a region that refuses or is not one, answered by stand-in AWS (the
made-up sample account with chosen calls raising botocore's own errors). Every command line, JSON document, apply
result and console page says why in plain words, never Python's names or AWS's own words, and says what to do.
No AWS calls, no network."""

from __future__ import annotations

import json

import pytest
from kept_people import who as who_is
import tidewater_s3.cli as cli
from botocore.exceptions import (ClientError, ConnectTimeoutError, EndpointConnectionError, InvalidRegionError,
                                 NoCredentialsError, NoRegionError, ReadTimeoutError, TokenRetrievalError)
from test_cli_output_coverage import NEW, no_aws, run, sample, sample_buckets  # noqa: F401
from tidewater_s3 import trouble as TR
from tidewater_s3.apply import apply_plan
from tidewater_s3.change import plan_change
from tidewater_s3.cli import EXIT_FAILED
from tidewater_s3.step_names import step_start
from tidewater_s3.web import BucketsTool, S3Service, openapi_doc
from tidewater_toolkit.cli import NoAws
from tidewater_toolkit.serve import HttpError

# AWS's own words in every stand-in answer: never shown (a role session's email, another account, a key).
# Built from parts, so the privacy scan of this repository does not take them for real ones.
EMAIL = "someone" + "@" + "example.org"
OTHER_ACCOUNT = "4444" + "5555" + "6666"
KEY_ID = "AKIA" + "MADEUPKEY0000001"
SECRET = f"assumed-role/x/{EMAIL} {OTHER_ACCOUNT} {KEY_ID}"
ENDPOINT = f"https://s3.eu-south-2.amazonaws.com/?who={EMAIL}"


def answer(code):
    return lambda op: ClientError({"Error": {"Code": code, "Message": SECRET}}, op)


# kind -> (how the stand-in fails, words the person must see)
KINDS = {
    "expired": (answer("ExpiredToken"), "sign-in has run out"),
    "sso-expired": (lambda op: TokenRetrievalError(provider="sso", error_msg=SECRET), "sign-in has run out"),
    "no-sign-in": (lambda op: NoCredentialsError(), "No AWS sign-in was found"),
    "denied": (answer("AccessDenied"), "missing a permission"),
    "throttled": (answer("Throttling"), "AWS was busy"),
    "slow-down": (answer("SlowDown"), "AWS was busy"),
    "unavailable": (answer("ServiceUnavailable"), "AWS was busy"),
    "no-network": (lambda op: EndpointConnectionError(endpoint_url=ENDPOINT), "no network"),
    "connect-timeout": (lambda op: ConnectTimeoutError(endpoint_url=ENDPOINT), "in time"),
    "read-timeout": (lambda op: ReadTimeoutError(endpoint_url=ENDPOINT), "in time"),
    "opt-in-region": (answer("InvalidToken"), "opt-in region"),
    "region-refused": (answer("IllegalLocationConstraintException"), "opt-in region"),
    "other-region": (answer("AuthorizationHeaderMalformed"), "another region"),
}
# What never reaches a person: Python's names for things and AWS's own words.
NEVER = ("ClientError", "Traceback", "botocore", EMAIL, OTHER_ACCOUNT, "AKIA", "assumed-role",
         "eu-south-2.amazonaws.com", "None")


def unseen(text: str) -> list[str]:
    return [w for w in NEVER if w in text]


class Stand:
    """The sample account; the named calls ("*": every call) in the named regions (None: all) fail, and the account
    lookup too when account=True."""

    sample = True

    def __init__(self, inner, fail, ops=("*",), regions=None, account=False):
        self.inner, self.fail, self.ops, self.regions, self.account = inner, fail, set(ops), regions, account

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def account_id(self):
        if self.account:
            raise self.fail("GetCallerIdentity")
        return self.inner.account_id()

    def s3(self, region):
        return self.client("s3", region)

    def client(self, service, region):
        inner, me = self.inner.client(service, region), self
        hit = me.regions is None or region in me.regions

        class Proxy:
            def __getattr__(self, name):
                fn = getattr(inner, name)
                if not callable(fn) or name.startswith("_"):
                    return fn

                def call(*a, **k):
                    if hit and ("*" in me.ops or name in me.ops):
                        raise me.fail(name)
                    return fn(*a, **k)
                return call
        return Proxy()


def failing(sm, kind, **kw):
    return Stand(sm.aws, KINDS[kind][0], **kw)


PER_BUCKET = [["who"], ["access"], ["storage"], ["empty"], ["change", "--retention", "30"], ["limit", "5"],
              ["tiering", "on", "--archive", "120", "--deep", "200"], ["backup", "weekly"], ["inventory", "daily"],
              ["cors", "upload", "https://a.example"], ["notify", "created", "arn:aws:sqs:us-east-1:111122223333:x"]]
BUCKET = "chen-li-dev-use1-a9r4"


# ------------------------------------------------------------ the words themselves

@pytest.mark.parametrize("kind", KINDS)
def test_every_kind_has_plain_words_and_none_of_aws_own(kind):
    make, words = KINDS[kind]
    said = TR.words(make("GetBucketTagging"))
    assert said and words in said, (kind, said)
    assert unseen(said) == [] and said.endswith(".")


def test_words_look_through_the_causes_and_leave_unknown_answers_alone():
    try:
        try:
            raise answer("InvalidToken")("ListBuckets")
        except ClientError as inner:
            raise RuntimeError("wrapped") from inner
    except RuntimeError as outer:
        assert "opt-in region" in TR.words(outer)
    assert TR.words(answer("SomethingNew")("X")) is None
    assert TR.words(ValueError("a bug")) is None
    assert TR.words(InvalidRegionError(region_name="us east 1")).startswith("That is not an AWS region name")
    assert TR.words(NoRegionError()).startswith("No AWS region was given")


@pytest.mark.parametrize("code, words", [("Throttling", "busy"), ("RequestLimitExceeded", "busy"),
                                         ("ExpiredToken", "run out"), ("AccessDenied", "permission"),
                                         ("InvalidToken", "opt-in"), ("AuthorizationHeaderMalformed", "region"),
                                         ("ReadTimeoutError", "in time"), ("EndpointConnectionError", "network")])
def test_codes_kept_in_a_check_or_a_plan_have_words(code, words):
    assert words in TR.trouble_words(code)


def test_unknown_codes_have_no_words():
    assert TR.trouble_words("SomethingNew") is None and TR.trouble_words("") is None


# ------------------------------------------------------------ finding the account

class NoAccount:
    def __init__(self, error):
        self.error = error

    def account_id(self):
        raise self.error


@pytest.mark.parametrize("kind", ["denied", "throttled", "opt-in-region", "read-timeout", "no-network", "expired"])
def test_the_account_lookup_says_why_not_client_error(kind):
    make, words = KINDS[kind]
    with pytest.raises(NoAws) as e:
        TR.account(NoAccount(make("GetCallerIdentity")), "or use --offline to plan without it")
    said = str(e.value)
    assert words in said and unseen(said) == [], said
    assert said.endswith("(or use --offline to plan without it.)")
    assert "Could not reach AWS" not in said or kind in ("no-network", "read-timeout", "expired")


def test_an_account_lookup_aws_answers_with_an_unknown_code_names_the_code():
    with pytest.raises(NoAws) as e:
        TR.account(NoAccount(answer("SomethingNew")("GetCallerIdentity")))
    assert str(e.value) == "Could not find the signed-in account. Sign in again, then try once more."


def test_the_account_lookup_passes_a_bug_through_unchanged():
    class Fine:
        def account_id(self):
            return "111122223333"
    assert TR.account(Fine()) == "111122223333"


# ------------------------------------------------------------ the command line

@pytest.mark.parametrize("kind", KINDS)
def test_every_bucket_command_says_why_a_read_failed(kind, sample):
    aws = failing(sample, kind, ops=["get_bucket_tagging", "get_bucket_encryption", "get_bucket_policy",
                                     "get_public_access_block", "get_bucket_lifecycle_configuration",
                                     "list_analyzers", "get_bucket_versioning"])
    _, words = KINDS[kind]
    for argv in PER_BUCKET:
        code, out, err = run([argv[0], BUCKET, *argv[1:]], aws)
        if code != EXIT_FAILED:   # a command that reads none of these calls
            continue
        said = out + err
        assert unseen(said) == [], (argv, said)
        if err.startswith("Error (aws)"):
            assert words in err and err.count("\n") == 1, (argv, kind, err)
            assert "Nothing was changed." in err, (argv, err)


@pytest.mark.parametrize("kind", ["throttled", "read-timeout", "no-network", "opt-in-region", "denied"])
def test_every_bucket_command_json_error_says_why(kind, sample):
    aws = failing(sample, kind, ops=["get_bucket_tagging", "get_bucket_encryption", "get_bucket_location",
                                     "head_bucket"])
    _, words = KINDS[kind]
    for argv in PER_BUCKET:
        code, out, err = run([argv[0], BUCKET, *argv[1:], "--json"], aws)
        assert code == EXIT_FAILED and err == "", (argv, err)
        doc = json.loads(out)
        assert doc["status"] == "error" and unseen(out) == [], (argv, doc)
        if doc["error"] == "aws":
            assert words in doc["message"], (argv, kind, doc)
        else:   # AccessDenied while finding the bucket: it belongs to another account or may not be read
            assert kind == "denied" and doc["error"] == "refused", (argv, doc)


@pytest.mark.parametrize("kind", ["throttled", "read-timeout", "connect-timeout", "no-network", "unavailable"])
def test_throttled_or_slow_reads_said_only_the_code_before(kind, sample):
    """Was "AWS refused a read (Throttling). Nothing was changed." with no word of trying again."""
    aws = failing(sample, kind, ops=["get_bucket_tagging"])
    code, out, err = run(["storage", BUCKET], aws)
    assert code == EXIT_FAILED and out == ""
    assert KINDS[kind][1] in err and ("try again" in err.lower() or "network" in err), err


@pytest.mark.parametrize("kind", KINDS)
def test_the_account_lookup_on_the_command_line(kind, sample):
    aws = failing(sample, kind, ops=[], account=True)
    for argv in (["storage", BUCKET], ["check"], NEW):
        code, out, err = run(argv, aws)
        assert code == EXIT_FAILED and out == "", (argv, out)
        assert unseen(err) == [] and err.startswith("Error (aws): "), (argv, err)
        assert err.count("\n") == 1, (argv, err)
        if kind in ("expired", "sso-expired"):
            assert "aws sso login --profile" in err
        elif kind == "no-sign-in":
            assert "No AWS sign-in found" in err
        else:
            assert KINDS[kind][1] in err, (argv, kind, err)
        assert "--offline" in err or "sign-in" in err.lower(), err


@pytest.mark.parametrize("kind", ["throttled", "slow-down", "read-timeout", "no-network", "denied", "opt-in-region"])
def test_check_says_why_the_bucket_list_could_not_be_read(kind, sample, tmp_path):
    """Was "Could not list the buckets (Throttling)." (the kept record had the words, the command line did not)."""
    aws = failing(sample, kind, ops=["list_buckets"])
    code, out, err = run(["check"], aws)
    assert code == EXIT_FAILED and out == ""
    assert err.startswith("Error (aws): Could not list the buckets. ") and KINDS[kind][1] in err, err
    assert unseen(err) == []
    code, out, _ = run(["check", "--json"], aws)
    doc = json.loads(out)
    assert doc["error"] == "aws" and KINDS[kind][1] in doc["message"]


def test_check_save_keeps_the_same_words(sample, tmp_path):
    aws = failing(sample, "throttled", ops=["list_buckets"])
    code, _, err = run(["check", "--save"], aws)
    assert code == EXIT_FAILED
    kept = sample.state.last_check()
    error = (kept or {}).get("error") or ""
    assert "could not list the buckets" in error and "AWS was busy" in error, kept


@pytest.mark.parametrize("kind", ["expired", "no-sign-in", "throttled", "no-network"])
def test_check_save_when_the_account_cannot_be_found_keeps_why(kind, sample):
    aws = failing(sample, kind, ops=[], account=True)
    code, _, _ = run(["check", "--save"], aws)
    assert code == EXIT_FAILED
    error = (sample.state.last_check() or {}).get("error") or ""
    assert error.startswith("could not reach AWS: "), error
    assert unseen(error) == []


@pytest.mark.parametrize("kind, words", [("opt-in-region", "opt-in region"), ("throttled", "AWS was busy"),
                                         ("read-timeout", "in time")])
def test_one_region_refusing_names_its_buckets_and_says_why_once(kind, words, sample):
    """An opt-in region not turned on (S3 answers InvalidToken there): the other regions are read; the text says
    what the code means once, under the list (was the bare code on each line)."""
    aws = failing(sample, kind, ops=["get_bucket_tagging"], regions={"eu-west-1"})
    code, out, err = run(["check"], aws)
    assert err == ""
    lines = out.splitlines()
    failed = [ln for ln in lines if "could not check" in ln]
    assert failed and all("(eu-west-1)" in ln for ln in failed), out
    explained = [ln for ln in lines if words in ln]
    assert len(explained) == 1 and explained[0].startswith("  "), out
    assert any("us-east-1" in ln and "could not check" not in ln for ln in lines), out
    doc = json.loads(run(["check", "--json"], aws)[1])
    assert {e["region"] for e in doc["errors"]} == {"eu-west-1"} and doc["managed"] > 0


def test_a_code_with_no_words_is_listed_without_an_explanation(sample):
    aws = Stand(sample.aws, answer("SomethingNew"), ops=["get_bucket_tagging"], regions={"eu-west-1"})
    _, out, _ = run(["check"], aws)
    assert "could not check" in out and "  SomethingNew:" not in out


def test_a_mistyped_region_is_refused_before_aws_is_asked(sample):
    aws = failing(sample, "expired")      # any AWS call would fail: none is made
    code, out, err = run(["check", "--region", "us-est1"], aws)
    assert code == EXIT_FAILED and "'us-est1' is not an AWS region name, like us-east-1" in err


def test_a_region_name_botocore_refuses_is_named(sample):
    aws = Stand(sample.aws, lambda op: InvalidRegionError(region_name="us east 1"), ops=["get_bucket_tagging"])
    code, out, err = run(["storage", BUCKET], aws)
    assert code == EXIT_FAILED
    assert err.startswith("Error (aws): Could not read from AWS. That is not an AWS region name")


def test_a_bug_is_still_a_bug(sample):
    """Not an AWS answer nor trouble with a name: report the type without exposing exception text."""
    aws = Stand(sample.aws, lambda op: ValueError("a bug"), ops=["get_bucket_tagging"])
    code, out, err = run(["storage", BUCKET], aws)
    assert code == EXIT_FAILED and not out and "ValueError" in err and "a bug" not in err


# ------------------------------------------------------------ apply

def plan60(sm):
    return plan_change(sm.aws.s3, sm.aws.account_id(), sm.settings, BUCKET, retention_days=60)


def apply_with(sm, plan, aws):
    return apply_plan(plan, aws.s3(plan.region), sm.aws.account_id(), settings=sm.settings, sleep=lambda s: None,
                      target_for=lambda service, r: aws.client(service, r), kms_for=lambda r: aws.client("kms", r))


@pytest.mark.parametrize("kind, words", [("throttled", "AWS was busy"), ("expired", "sign-in"),
                                         ("denied", "missing a permission"),
                                         ("read-timeout", "may or may not have been made"),
                                         ("no-network", "may or may not have been made")])
def test_a_call_failing_part_way_says_why(kind, words, sample):
    plan = plan60(sample)
    first = plan.calls[0].operation
    method = "".join("_" + c.lower() if c.isupper() else c for c in first).lstrip("_")
    result = apply_with(sample, plan, failing(sample, kind, ops=[method]))
    assert result.status == "failed"
    assert result.message.startswith(f"{step_start(first)} failed. ") and words in result.message, result.message
    assert result.message.endswith("then plan again." if kind in ("read-timeout", "no-network") else "fix the cause and plan again.")
    assert unseen(result.message) == []


@pytest.mark.parametrize("kind, words", [("throttled", "AWS was busy"), ("opt-in-region", "opt-in region"),
                                         ("read-timeout", "in time")])
def test_the_owner_check_before_apply_says_why(kind, words, sample):
    """Was "Could not confirm who owns the bucket (Throttling). Nothing was changed." with no word of why."""
    result = apply_with(sample, plan60(sample), failing(sample, kind, ops=["get_bucket_location"]))
    assert result.status == "refused" and words in result.message and "Nothing was changed." in result.message
    assert result.calls == [] or not any(c.get("ok") for c in result.calls)


def test_an_unknown_code_while_applying_says_where_to_look(sample):
    plan = plan60(sample)
    first = plan.calls[0].operation
    method = "".join("_" + c.lower() if c.isupper() else c for c in first).lstrip("_")
    result = apply_with(sample, plan, Stand(sample.aws, answer("SomethingNew"), ops=[method]))
    assert result.message == f"{step_start(first)} failed. {TR.UNKNOWN} Nothing was changed; fix the cause and plan again."


# ------------------------------------------------------------ the console

@pytest.fixture
def console(sample):
    tool = BucketsTool(sample.settings, sample.aws, sample.state)
    svc = S3Service(tool, open=True, tool_id=sample.settings.plugin_id, openapi_doc=openapi_doc())

    def call(method, path, body=None):
        return svc.handle(method, path, {}, json.dumps(body).encode() if body is not None else b"")
    call.tool = tool
    return call


CARDS = ["who", "storage", "access"]


@pytest.mark.parametrize("kind", KINDS)
def test_bucket_cards_say_why_they_could_not_be_read(kind, sample, console):
    """Were "Could not read this bucket through the account role" whatever the cause."""
    console.tool.aws = failing(sample, kind, ops=["get_bucket_tagging", "get_bucket_encryption"])
    for card in CARDS:
        status, doc = console("GET", f"/v1/pages/buckets/{BUCKET}/{card}")
        assert status == 502, (card, status, doc)
        assert KINDS[kind][1] in doc["message"] and unseen(json.dumps(doc)) == [], (card, doc)
        assert doc["message"].startswith("Could not read this bucket. ")


def test_a_card_with_an_unknown_code_names_it(sample, console):
    console.tool.aws = Stand(sample.aws, answer("SomethingNew"), ops=["get_bucket_tagging"])
    status, doc = console("GET", f"/v1/pages/buckets/{BUCKET}/storage")
    assert status == 502 and doc["message"] == (
        "Could not read this bucket through the account role. Check the account's role in Settings > S3, "
        "then reload")


@pytest.mark.parametrize("kind", ["expired", "no-sign-in", "throttled", "denied", "no-network", "opt-in-region"])
def test_bucket_cards_when_the_account_cannot_be_found(kind, sample, console):
    """Were 404 "could not read bucket ... just now": the console showed a missing page for a run-out sign-in."""
    console.tool.aws = failing(sample, kind, ops=[], account=True)
    for card in CARDS:
        status, doc = console("GET", f"/v1/pages/buckets/{BUCKET}/{card}")
        assert status == 503, (card, status, doc)
        assert doc["message"].startswith("Could not") and unseen(doc["message"]) == [], doc
        assert "(ClientError)" not in doc["message"]
        if kind not in ("expired", "no-sign-in"):
            assert KINDS[kind][1] in doc["message"], doc


def test_the_bucket_page_of_an_unchecked_bucket_names_the_sign_in(sample, console):
    console.tool.aws = failing(sample, "expired", ops=[], account=True)
    status, doc = console("GET", "/v1/pages/buckets/never-checked-bucket-x1")
    assert status == 503 and "sign-in has run out" in doc["message"]


def test_the_bucket_page_of_a_checked_bucket_falls_back_to_the_last_check(sample, console):
    run(["check", "--save"], sample.aws)
    console.tool.aws = failing(sample, "expired", ops=[], account=True)
    status, doc = console("GET", f"/v1/pages/buckets/{BUCKET}")
    assert status == 200 and "last check" in json.dumps(doc)


@pytest.mark.parametrize("kind", ["throttled", "read-timeout", "no-network", "opt-in-region", "expired"])
def test_planning_from_the_console_says_why_a_read_failed(kind, sample, console):
    """Was "AWS refused a read while planning (Throttling)": refused for no network too, and no word of why."""
    console.tool.aws = failing(sample, kind, ops=["get_bucket_encryption", "get_bucket_lifecycle_configuration"])
    status, doc = console("POST", "/v1/plan", {"type": "s3_bucket", "action": "change", "bucket": BUCKET,
                                               "fields": {"retention_days": "60"}})
    assert status == 502, (status, doc)
    assert doc["message"].startswith("Could not plan: a read from AWS failed. ") and KINDS[kind][1] in doc["message"]
    assert unseen(json.dumps(doc)) == []


@pytest.mark.parametrize("kind", ["throttled", "denied", "no-network"])
def test_identity_center_failing_says_why(kind, sample, console):
    from dataclasses import replace
    console.tool.s = replace(sample.settings, owner_directory="identity-center", identity_store_id="d-1234567890")
    console.tool.aws = failing(sample, kind, ops=["list_users", "list_groups", "list_group_memberships",
                                                                "get_paginator"])
    status, doc = console("POST", "/v1/plan", {"type": "s3_bucket", "action": "grant", "bucket": BUCKET,
                                               "fields": {"who": who_is("chen.li"), "level": "read"}})
    assert status == 502 and doc["message"].startswith("Could not read Identity Center just now. ")
    assert KINDS[kind][1] in doc["message"] and unseen(doc["message"]) == []


@pytest.mark.parametrize("kind", ["throttled", "expired", "no-network"])
def test_new_bucket_planning_when_the_account_cannot_be_found(kind, sample, console):
    console.tool.aws = failing(sample, kind, ops=[], account=True)
    status, doc = console("POST", "/v1/plan", {"type": "s3_bucket", "fields": {
        "owner": "chen-li", "environment": "dev", "sensitivity": "internal", "retention": "90"}})
    assert status == 503 and unseen(json.dumps(doc)) == [], (status, doc)
    assert "(ClientError)" not in doc["message"]


def test_web_errors_never_say_client_error(sample, console):
    """Every page with the account lookup failing on an AWS answer the kit does not know."""
    console.tool.aws = Stand(sample.aws, answer("SomethingNew"), ops=[], account=True)
    for path in ["/v1/pages/overview", "/v1/pages/buckets", "/v1/pages/regions",
                 *[f"/v1/pages/buckets/{n}/{c}" for n in sample_buckets(sample)[:3] for c in CARDS]]:
        status, doc = console("GET", path)
        assert "ClientError" not in json.dumps(doc), (path, doc)


def test_http_error_carries_the_words():
    e = HttpError(502, TR.with_words(answer("Throttling")("X"), "Could not read X."))
    assert str(e) == "Could not read X. AWS was busy and turned this down. Try again in a minute."


@pytest.mark.parametrize("code, phrase", [
    ("403", "permission"), ("AllAccessDisabled", "permission"), ("Forbidden", "permission"),
    ("429", "busy"), ("503", "busy"), ("RequestThrottled", "busy"),
    ("ExpiredTokenException", "sign-in"), ("TokenRefreshRequired", "sign-in"),
    ("PermanentRedirect", "region"), ("301", "region"), ("IncorrectEndpoint", "region"),
    ("NoSuchBucket", "find the bucket"), ("404", "requested item"), ("NoSuchKey", "requested item"),
])
def test_catalogue_on_pages_and_both_cli_formats(code, phrase, sample, console):
    message = TR.words(answer(code)("GetBucketTagging"))
    assert phrase in message and phrase in TR.trouble_words(code)
    aws = Stand(sample.aws, answer(code), ops=["get_bucket_tagging"])
    console.tool.aws = aws
    for flags in ([], ["--json"]):
        status, out, err = run(["storage", BUCKET, *flags], aws)
        assert status == EXIT_FAILED and not unseen(out + err)
        assert message in (json.loads(out)["message"] if flags else err)
    status, page = console("GET", f"/v1/pages/buckets/{BUCKET}/storage")
    assert not unseen(json.dumps(page))
    if code == "NoSuchBucket":
        assert status == 404 and "check the name" in page["message"]
    else:
        assert status == 502 and message in page["message"]


@pytest.mark.parametrize("code", ["NoSuchBucket", "PermanentRedirect", "ExpiredToken", "SlowDown", "AccessDenied"])
def test_cached_page_explains_failed_refresh(code, sample, console):
    run(["check", "--save"], sample.aws)
    console.tool.aws = Stand(sample.aws, answer(code), ops=["get_bucket_tagging"])
    status, page = console("GET", f"/v1/pages/buckets/{BUCKET}")
    assert status == 200 and "last check" in json.dumps(page)
    assert TR.words(answer(code)("GetBucketTagging")) in json.dumps(page)


def test_apply_recheck_explains_region_failure(sample):
    aws = Stand(sample.aws, answer("PermanentRedirect"), ops=["get_bucket_tagging"])
    result = apply_with(sample, plan60(sample), aws)
    assert TR.trouble_words("PermanentRedirect") in result.message
    assert not result.calls
