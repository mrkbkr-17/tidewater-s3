"""Connect AWS in one visit, the S3 routes (src/tidewater_s3/connect/routes.py, served by web.py under
/v1/setup/connect/): the calls as the build contract's table has them (file: tests/test_connect_upload.py), who may ask, how a refusal is said, and
the manifest's setup step.

Offline: the packaged computer of tests/test_setup_steps.py, made-up answers for IAM Roles Anywhere and S3, AWS's
documentation account, and the real openssl command on files in a temporary folder. Nothing here was run in AWS."""
from __future__ import annotations

import json
import os

import pytest
from standin_aws import Account
from test_connect import ACCOUNT, ADDRESS, ANSWER, KEY, REGION, S3, VALUE_TEXT, denied
from test_setup_steps import Computer
from tidewater_toolkit.serve import Person

from tidewater_s3 import connect as C
from tidewater_s3 import identity as ID
from tidewater_s3.connect import checks as CHECKS
from tidewater_s3.connect import routes as ROUTES
from tidewater_s3.web import openapi_doc

pytestmark = pytest.mark.skipif(not ID.shutil.which("openssl"), reason="needs the openssl command")
KEY = "AKIA" + "IOSFODNN7EXAMPLE"       # AWS's documentation key id
AT = "/v1/setup/connect/"


@pytest.fixture
def pc(tmp_path, monkeypatch) -> Computer:
    for var in list(os.environ):
        if var.startswith(("TW_S3_", "BUCKETS_", "AWS_")):
            monkeypatch.delenv(var)
    monkeypatch.setattr(ROUTES, "WAIT_SECONDS", 0.0)
    return Computer(tmp_path / "one", Account(), monkeypatch)


def call(pc: Computer, name: str, body=None, **kw):
    return pc.ask("POST", AT + name, {} if body is None else body, **kw)


def good(pc: Computer, name: str, body=None):
    status, doc = call(pc, name, body)
    assert status == 200, doc
    return doc


def aws(monkeypatch, s3: S3, post=None) -> S3:
    """Made-up AWS behind the test call: Roles Anywhere's answer and S3."""
    monkeypatch.setattr(ID, "_post", post or (lambda url, headers, body: (201, ANSWER, "")))
    monkeypatch.setattr(CHECKS, "_s3", s3)
    return s3


# ------------------------------------------------------------ the manifest

def test_the_manifest_lists_one_setup_step_named_aws_connect(pc):
    steps = pc.ask("GET", "/v1/plugin.json", person=None)[1]["setup_steps"]
    assert steps == [{"id": "aws-connect", "title": "Connect AWS", "kind": "aws-connect",
                      "description": "See what Tidewater will do in your AWS account. Nothing is made until you say "
                                     "so on AWS’s own page.",
                      "endpoint": "/v1/setup/connect"}]


def test_the_twelve_calls_are_in_the_openapi_document():
    paths = openapi_doc()["paths"]
    assert [p for p in paths if p.startswith(AT)] == [AT + n for n in ("certificate", "template", "link", "file",
                                                                       "parse", "test", "save", "where", "disconnect",
                                                                       "pause", "resume", "budget")]
    assert all(list(paths[AT + n]) == ["post"] for n in ROUTES.NAMES)


# ------------------------------------------------------------ who may ask, and how

def test_the_calls_answer_only_the_person_the_other_setup_routes_answer(pc):
    for name in ROUTES.NAMES:
        assert call(pc, name, person=None)[0] == 401
        assert call(pc, name, person=Person("x", "X", ("editor",)))[0] == 403
        assert pc.ask("GET", AT + name)[0] == 405
    assert call(pc, "other")[0] == 404 and pc.ask("POST", "/v1/setup/connect", {})[0] == 404
    assert pc.ask("POST", AT + "parse", None)[0] == 422         # no body at all: an empty value
    status, doc = pc.service.handle("POST", AT + "parse", {}, b"[not json")
    assert status == 401
    pc.service.open = True
    assert call(pc, "certificate")[0] == 403
    pc.service.open = False
    pc.tool.setup = None            # Docker, a source install, sample mode: no setup, so no connect
    assert call(pc, "certificate")[0] == 404


# ------------------------------------------------------------ certificate, template, link

def test_certificate_gives_the_public_certificate_and_makes_it_once(pc):
    first = good(pc, "certificate")
    assert list(first) == ["certificate"] and first["certificate"].startswith("-----BEGIN CERTIFICATE-----")
    assert "PRIVATE" not in json.dumps(first)
    assert good(pc, "certificate", {"anything": 1}) == first
    assert first["certificate"] == ID.ca_pem(ID.folder_of(pc.tool.s))


@pytest.mark.parametrize("old_setting", [None, "unproven"])
def test_template_gives_the_yaml_and_refuses_a_new_account(pc, monkeypatch, old_setting):
    if old_setting:         # the setting that is gone: S3 starts with it and answers the same
        monkeypatch.setenv("TW_S3_CONNECT_NEW_ACCOUNT", old_setting)
        pc.restart()
    assert good(pc, "template", {"new_account": False}) == {"template": C.template()} == good(pc, "template")
    status, doc = call(pc, "template", {"new_account": True})
    assert status == 422 and doc["error"] == "Making a new account from here is not ready yet. Pick an account you " \
                                             "already have." and "clear" not in doc
    assert call(pc, "template", {"new_account": "yes"})[0] == 400


def test_link_is_empty_with_the_upload_way(pc):
    certificate = good(pc, "certificate")["certificate"]
    doc = good(pc, "link", {"region": REGION, "address": ADDRESS, "return_key": KEY, "certificate": certificate})
    assert doc == {"link": "", "upload": C.upload_address(REGION), "parameters": C.parameters(REGION, ADDRESS, certificate, key=KEY)}
    assert list(doc["parameters"]) == ["BucketRegion", "TidewaterAddress", "ComputerCertificate", "ReturnKey"]


@pytest.mark.parametrize("change, status, words", [
    ({"region": "cn-north-1"}, 422, "That is not an AWS region Tidewater can connect."),
    ({"address": "https://tidewater.example/path"}, 422, "Tidewater’s own address is not one a link can go back to."),
    ({"certificate": "not one"}, 422, "This computer’s certificate could not be read. Start this step again."),
    ({"new": {"name": "Files", "email": "files@example.com"}}, 422,
     "Making a new account from here is not ready yet. Pick an account you already have."),
    ({"region": 5}, 400, "That isn’t something Tidewater can read. Start this step again."),
])
def test_link_refuses_what_it_cannot_carry_in_one_sentence(pc, change, status, words):
    body = {"region": REGION, "address": ADDRESS, "return_key": KEY, "certificate": good(pc, "certificate")["certificate"], **change}
    got, doc = call(pc, "link", body)
    assert (got, doc["error"]) == (status, words) and doc["message"] == words and doc["status"] == "error"


# ------------------------------------------------------------ parse

def test_parse_names_the_account_the_region_and_the_stack_and_nothing_else(pc):
    assert good(pc, "parse", {"value": f"  {VALUE_TEXT}\n"}) == {"account": ACCOUNT, "region": REGION, "stack": "tidewater"}


@pytest.mark.parametrize("given", [KEY, f"aws_access_key_id = {KEY}", "ASIA" + "Y" * 16])
def test_parse_says_an_access_key_is_one_and_the_box_is_cleared(pc, given):
    status, doc = call(pc, "parse", {"value": given})
    assert status == 422 and doc["clear"] is True
    assert doc["error"] == "That looks like an access key, so we cleared it. Tidewater never needs one."
    assert given not in json.dumps(doc) and given[:12] not in json.dumps(doc)


@pytest.mark.parametrize("given, words", [
    ("", "Paste the value from AWS first."), (None, "Paste the value from AWS first."),
    (7, "Paste the value from AWS first."),
    ("tidewater-connect:2:nothing-like-it-zz", "That isn’t the value from AWS. It starts with tidewater-connect. "
                                               "Copy it again from the Outputs tab."),
    (VALUE_TEXT + ":more:zz", "That isn’t the value from AWS. It starts with tidewater-connect. Copy it again from "
                              "the Outputs tab."),
])
def test_parse_refuses_anything_else_and_never_repeats_it(pc, given, words):
    for name in ("parse", "test", "save"):
        status, doc = call(pc, name, {"value": given})
        assert (status, doc["error"]) == (422, words) and "clear" not in doc
        assert "zz" not in json.dumps(doc)


# ------------------------------------------------------------ test

def test_test_gives_three_checks_in_order_with_the_four_fields(pc, monkeypatch):
    good(pc, "certificate")
    s3 = aws(monkeypatch, S3(["photos"], opens=denied("GetObject")))
    doc = good(pc, "test", {"value": VALUE_TEXT})
    assert doc == {"checks": [
        {"ok": True, "title": "This computer signed in by itself", "sentence": "Without your password, and without you.",
         "exact": ""},
        {"ok": True, "title": "It can see your buckets", "sentence": "There is one.", "exact": ""},
        {"ok": True, "title": "It was refused when it tried to open a file",
         "sentence": "That’s the proof that your files stay yours.", "exact": ""}]}
    assert [c[0] for c in s3.calls] == ["ListBuckets", "GetObject"]
    assert "ASIAEXAMPLEMADEUP" not in json.dumps(doc) and "made-up" not in json.dumps(doc)


def test_an_account_with_no_bucket_never_has_the_third_test_pass(pc, monkeypatch):
    good(pc, "certificate")
    s3 = aws(monkeypatch, S3())
    first, second, third = good(pc, "test", {"value": VALUE_TEXT})["checks"]
    assert first["ok"] is True and second == {"ok": True, "title": "It can see your buckets",
                                              "sentence": "There are none yet.", "exact": ""}
    assert third == {"ok": None, "title": "It couldn’t try to open a file yet",
                     "sentence": "There is no bucket to try it on. This stays unproven until there is one.", "exact": ""}
    assert s3.calls == [("ListBuckets", {})]            # nothing was opened, so nothing is called proof


def test_a_refused_sign_in_gives_awss_exact_answer_at_once(pc, monkeypatch):
    good(pc, "certificate")
    refused = json.dumps({"message": f"Untrusted certificate for arn:aws:iam::{ACCOUNT}:role/x"}).encode()
    s3 = aws(monkeypatch, S3(["photos"]), post=lambda url, headers, body: (403, refused, ""))
    checks = good(pc, "test", {"value": VALUE_TEXT})["checks"]
    assert [c["ok"] for c in checks] == [False, False, False]
    assert checks[0]["title"] == "This computer couldn’t sign in"
    assert checks[0]["exact"] == "AccessDeniedException: Untrusted certificate for [ARN]" and s3.calls == []


def test_a_file_that_opens_and_a_list_refused_are_plain_nos(pc, monkeypatch):
    good(pc, "certificate")
    aws(monkeypatch, S3(["photos"]))
    assert [c["ok"] for c in good(pc, "test", {"value": VALUE_TEXT})["checks"]] == [True, True, False]
    aws(monkeypatch, S3(lists=denied("ListAllMyBuckets")))
    checks = good(pc, "test", {"value": VALUE_TEXT})["checks"]
    assert [c["ok"] for c in checks] == [True, False, False] and ACCOUNT not in checks[1]["exact"]


def test_test_and_save_need_the_certificate_first(pc):
    for name in ("test", "save"):
        status, doc = call(pc, name, {"value": VALUE_TEXT})
        assert status == 422 and doc["error"] == "This computer has no certificate yet. Start again from the page " \
                                                 "before AWS."


# ------------------------------------------------------------ save

def test_save_writes_the_files_and_the_running_service_goes_on_with_them(pc):
    good(pc, "certificate")
    started = []
    pc.steps.on_done = lambda: started.append(True)
    assert not pc.tool.s.role_arn and not pc.steps.ready()
    assert good(pc, "save", {"value": VALUE_TEXT}) == {"saved": True}
    connection = C.parse(VALUE_TEXT)
    saved = pc.settings()
    assert saved.role_arn == connection.role_arn and saved.account_id == ACCOUNT and saved.regions == (REGION,)
    assert saved.kms_keys == {REGION: f"arn:aws:kms:{REGION}:{ACCOUNT}:alias/tidewater-buckets"}
    assert pc.etc.read_text(encoding="utf-8").startswith("# kept words\n")
    service = (pc.data / "aws" / "config").read_text(encoding="utf-8")
    assert "[default]" in service and "credential_process" in service and connection.trust_anchor_arn in service
    assert ID.config_arns(ID.folder_of(saved))["profile_arn"] == connection.profile_arn
    # The service itself: the new settings, a sign-in that works, its first check asked for.
    assert pc.tool.s.role_arn == connection.role_arn and pc.steps.ready() and started == [True]
    assert good(pc, "save", {"value": VALUE_TEXT}) == {"saved": True}       # again changes nothing
    assert "PRIVATE" not in service + pc.etc.read_text(encoding="utf-8")


def test_nothing_is_saved_when_the_value_is_refused(pc):
    good(pc, "certificate")
    before = pc.etc.read_text(encoding="utf-8")
    assert call(pc, "save", {"value": KEY})[1]["clear"] is True
    assert pc.etc.read_text(encoding="utf-8") == before and not (pc.data / "aws" / "config").exists()
    assert KEY not in pc.everything_on_disk()
