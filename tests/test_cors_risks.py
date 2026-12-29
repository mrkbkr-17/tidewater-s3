"""CORS rules that are too wide, said plainly on the bucket page and in the check: any website with sign-in details, and
methods that change files. They are no difference: status and exit code stay as the recipe's settings make them.

Runs on the made-up account of sample mode, and on Moto in the extra run (TW_S3_TEST_MOTO=1). Offline either way.
"""

import io
import json
import sys
from dataclasses import replace

import pytest

from tidewater_s3.check import CheckStopped
from tidewater_s3.cli import main
from tidewater_s3.cors import cors_risks, rule

from test_cors_view import APP, B, S, backend, bucket, hand  # noqa: F401  (fixtures)

SIGN_IN = "Any website may send requests with sign-in details"
CHECK = sys.modules["tidewater_s3.check"]   # the package's own name "check" is the function
ANY_OK = replace(S, cors_any_origin=True)


@pytest.mark.parametrize("rules,found", [
    ([], []), ([{}], []), ([hand(APP)], []), ([hand("*")], []),
    ([rule([APP], "read-upload", 3600)], []),
    ([hand("https://*.example.com")], []),                                # the page's wildcard line says it
    ([hand("http://localhost:*", AllowedHeaders=["*"])], []),
    ([hand("*", AllowedHeaders=["Content-Type", "x-amz-*"])], []),
    ([hand("https://*")], [SIGN_IN]),                                     # needs no allowed header
    ([hand("https://app.example.com*")], [SIGN_IN]),
    ([hand("*", AllowedHeaders=["*"])], [SIGN_IN]),
    ([hand("*", AllowedHeaders=["authorization"])], [SIGN_IN]),
    ([hand("*", AllowedHeaders=["Auth*"])], [SIGN_IN]),
    ([hand("*", methods=("GET", "PUT"))], ["Any website may send PUT requests"]),
    ([hand("*", methods=("PUT", "POST", "DELETE"))], ["Any website may send PUT, POST and DELETE requests"]),
    ([hand(APP, methods=("GET", "PUT"))], []),
    ([hand(APP, methods=("GET", "DELETE"))], ["Websites may send DELETE requests, which"]),
    ([hand(APP, methods=("POST", "DELETE"))], ["Websites may send POST and DELETE requests, which"]),
    ([hand("https://*", methods=("DELETE",))], [SIGN_IN, "Any website may send DELETE requests"]),
    ([hand(APP), hand("https://*"), hand(APP, methods=("POST",))],
     [SIGN_IN + " (1 of 3 rules)", "Websites may send POST requests (1 of 3 rules)"]),
])
def test_what_is_too_wide(rules, found):
    said = cors_risks(rules, S)
    assert len(said) == len(found) and all(s.startswith(f) for s, f in zip(said, found)), said


def test_the_tools_own_any_website_rule_is_silent_only_while_the_setting_allows_it():
    own = rule(["*"], "read-upload", 3600)
    assert cors_risks([own], ANY_OK) == []
    assert len(cors_risks([own], S)) == 2
    assert len(cors_risks([{**own, "AllowedMethods": ["DELETE"]}], ANY_OK)) == 2   # changed by hand


# ------------------------------------------------------------ the bucket page and the check

def too_wide(b):
    return [f for f in b.tool.page(f"buckets/{B}", {}, None)["facts"] if f["label"] == "CORS too wide"]


def run_check(b, *argv):
    out, err = io.StringIO(), io.StringIO()
    code = main(["check", *argv], aws=b.aws, out=out, err=err)
    return code, out.getvalue()


def entry(b):
    code, out = run_check(b, "--json")
    [found] = [e for e in json.loads(out)["buckets"] if e["bucket"] == B]
    return code, found


def test_safe_rules_add_nothing(bucket):  # noqa: F811
    for rules in ([], [rule([APP], "read-upload", 3600)]):
        if rules:
            bucket.put(*rules)
        assert too_wide(bucket) == [] and "cors" not in entry(bucket)[1]
        assert "CORS" not in run_check(bucket)[1]


def test_wide_rules_are_said_and_are_no_difference(bucket):  # noqa: F811
    code, before = entry(bucket)
    bucket.put(hand("https://*", methods=("GET", "PUT", "DELETE"), AllowedHeaders=["*"]), hand(APP))
    [fact] = too_wide(bucket)
    assert SIGN_IN in fact["value"] and "PUT and DELETE" in fact["value"] and "tw-s3 cors" in fact["details"]
    after_code, after = entry(bucket)
    assert " ".join(after.pop("cors")) == fact["value"]
    assert after_code == code and after == before
    text = run_check(bucket)[1]
    assert f"      CORS: {SIGN_IN} (1 of 2 rules)" in text and "the CORS lines are no differences" in text


class Broken(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


def test_rules_that_cannot_be_read_are_said(bucket, monkeypatch):  # noqa: F811
    def refuse(*a):
        raise Broken("AccessDenied")
    code = entry(bucket)[0]
    monkeypatch.setattr(CHECK.CORS, "cors_rules", refuse)
    after_code, found = entry(bucket)
    assert after_code == code and found["cors"][0].startswith("not read")


def test_a_sign_in_that_ran_out_stops_the_check(bucket, monkeypatch):  # noqa: F811
    def expired(*a):
        raise Broken("ExpiredToken")
    monkeypatch.setattr(CHECK.CORS, "cors_rules", expired)
    with pytest.raises(CheckStopped):
        CHECK.check(bucket.aws.s3, bucket.aws.account_id(), S)
