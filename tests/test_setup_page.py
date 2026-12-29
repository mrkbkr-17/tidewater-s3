"""S3's own page in the console and its seven steps (src/tidewater_s3/connect/page.py, served by web.py under
/v1/setup/page): the words within the contract's limits, whether S3 is on, the setup file, the value, the tests and save.

Offline: the packaged computer of tests/test_setup_steps.py, the stand-ins for CloudFormation, IAM Roles Anywhere and S3 of
tests/test_connect.py, and AWS's documentation account. Nothing here was run in AWS."""
from __future__ import annotations

import dataclasses
import json
import os
import re

import pytest
from standin_aws import Account
from test_connect import ACCOUNT, ADDRESS, ANSWER, CERT, KEY, REGION, S3, VALUE_TEXT, Stack, denied
from test_setup_steps import Computer
from tidewater_toolkit.serve import Person

from tidewater_s3 import connect as C
from tidewater_s3 import identity as ID
from tidewater_s3.connect import checks as CHECKS
from tidewater_s3.connect import page as PAGE
from tidewater_s3.connect import tpl as T
from tidewater_s3.web import openapi_doc

pytestmark = pytest.mark.skipif(not ID.shutil.which("openssl"), reason="needs the openssl command")
AT = PAGE.PREFIX
ASKED = {"level": PAGE.LEVEL, "region": REGION, "address": ADDRESS, "return_key": KEY, "change": False}
GIVEN = {"value": VALUE_TEXT, "level": PAGE.LEVEL}


@pytest.fixture
def pc(tmp_path, monkeypatch) -> Computer:
    for var in list(os.environ):
        if var.startswith(("TW_S3_", "BUCKETS_", "AWS_")):
            monkeypatch.delenv(var)
    monkeypatch.setattr(PAGE, "WAIT_SECONDS", 0.0)
    return Computer(tmp_path / "one", Account(), monkeypatch)


def good(pc, name="", body=None):
    status, doc = pc.ask("POST" if name else "GET", f"{AT}/{name}" if name else AT, body)
    assert status == 200, doc
    return doc


def refused(pc, name, body):
    status, doc = pc.ask("POST", f"{AT}/{name}", body)
    assert status >= 400
    return status, doc["error"]


def aws(monkeypatch, s3, post=None):
    monkeypatch.setattr(ID, "_post", post or (lambda url, headers, body: (201, ANSWER, "")))
    monkeypatch.setattr(CHECKS, "_s3", s3)


def connect(pc):
    good(pc, "file", ASKED)
    assert good(pc, "save", GIVEN) == {"saved": True}


# ------------------------------------------------------------ the page

def test_the_manifest_says_setup_page_and_keeps_the_step_for_an_older_console(pc):
    manifest = pc.ask("GET", "/v1/plugin.json", person=None)[1]
    assert manifest["setup_page"] is True and [s["id"] for s in manifest["setup_steps"]] == ["aws-connect"]
    pc.tool.setup = None            # Docker, a source install, sample mode
    assert "setup_page" not in pc.ask("GET", "/v1/plugin.json", person=None)[1] and pc.ask("GET", AT)[0] == 404


def test_the_words_keep_the_contracts_limits(pc):
    doc = good(pc)
    assert doc["on"] is False and not {"level", "account", "region_now"} & set(doc)
    assert (doc["name"], doc["things"], doc["stack"]) == ("Amazon S3", "buckets", "tidewater-s3")
    assert len(doc["name"]) <= 40 and len(doc["things"]) <= 30 and len(doc["shows"]) <= 300
    does = doc["does"]
    for rows in (does["can"], does["cannot"]):
        assert 1 <= len(rows) <= 8 and all(len(r["title"]) <= 120 and len(r["text"]) <= 400 for r in rows)
    assert 1 <= len(does["made"]) <= 8 and all(len(v) <= 120 for row in does["made"] for v in row.values())
    assert len(does["undo"]) <= 400 and len(does["rules"]) <= 60_000
    for level in doc["levels"]:
        assert re.fullmatch("[a-z][a-z0-9-]{0,39}", level["value"])
        assert len(level["title"]) <= 120 and len(level["text"]) <= 400 and len(level["allows"]) <= 400
    assert [level["value"] for level in doc["levels"] if level.get("suggested")] == [PAGE.LEVEL]
    assert len(doc["region"]["question"]) <= 120 and len(doc["region"]["lead"]) <= 400
    assert re.fullmatch(r"tidewater-[a-z0-9-]{1,60}[.](json|yaml)", doc["file"])
    assert not re.search(r"[<>*`]|https?://", json.dumps({k: v for k, v in doc.items() if k != "does"})
                         + json.dumps({k: v for k, v in does.items() if k != "rules"}))


def test_the_words_say_what_the_role_itself_allows(pc):
    """What the page says beyond "manage buckets" is in the role, and what it says it can't do is not."""
    does = good(pc)["does"]
    statements = json.loads(does["rules"].partition("\n\nManage\n")[2])["Statement"]
    def actions(effect):
        return {a for s in statements if s["Effect"] == effect for a in s["Action"]}
    may, never = actions("Allow"), actions("Deny")
    can, cannot = ({r["title"]: r["text"] for r in does[k]} for k in ("can", "cannot"))
    assert "rules of your encryption keys" in can["See your roles, users and private networks (VPCs)"]
    assert {"kms:GetKeyPolicy", "kms:PutKeyPolicy", "iam:GetAccountAuthorizationDetails"} <= may
    [own_key] = [s for s in statements if s["Effect"] == "Allow" and "kms:PutKeyPolicy" in s["Action"]]
    assert own_key["Condition"]["ForAnyValue:StringEquals"]["kms:ResourceAliases"] == does["made"][2]["name"]
    assert "names of files" in cannot["Open, copy, change or delete your files itself"] and "s3:ListBucketVersions" in may
    assert {"s3:GetObject*", "s3:PutObject*", "s3:DeleteObject*"} <= never
    assert "AWS Backup" in cannot["Change the rest of your account"] and "backup:UpdateBackupPlan" in may
    assert not any(a.startswith(("rds:", "redshift:")) for a in may)
    assert {a for a in may if a.startswith(("ec2:", "iam:"))} == {
        "ec2:DescribeVpcs", "iam:ListRoles", "iam:ListUsers", "iam:GetAccountAuthorizationDetails", "iam:SimulatePrincipalPolicy",
        "iam:PassRole", "iam:GetRole"}
    assert does["monthly"].startswith("About $1, plus") and len(does["monthly"]) <= 60       # the console refuses a longer one


def test_the_exact_rules_are_the_stacks_own(pc):
    text = good(pc)["does"]["rules"].replace("YOUR-ACCOUNT", ACCOUNT).replace("YOUR-REGION", REGION)
    look, full = text.removeprefix("View\n").split("\n\nManage\n")
    for said, level in ((look, "look"), (full, "full")):
        made = Stack(T.document(level=level), C.parameters(REGION, ADDRESS, CERT, key=KEY)).resource("TidewaterRole")
        assert json.loads(said) == made["Policies"][0]["PolicyDocument"]


def test_the_page_never_asks_aws(pc, monkeypatch):
    monkeypatch.setattr(pc.tool, "_account", lambda: pytest.fail("asked AWS"))
    good(pc)
    connect(pc)
    good(pc)


def test_on_names_the_level_the_account_and_the_region_until_disconnect(pc):
    connect(pc)
    doc = good(pc)
    assert (doc["on"], doc["level"], doc["account"], doc["region_now"]) == (True, PAGE.LEVEL, ACCOUNT, REGION)
    assert pc.ask("POST", "/v1/setup/connect/pause", {})[1] == {"state": "paused"}
    assert good(pc)["on"] is True                   # off for now is still on
    assert pc.ask("POST", "/v1/setup/connect/disconnect", {})[0] == 200
    assert good(pc)["on"] is False and "account" not in good(pc)


def test_on_after_todays_setup_and_with_a_role_from_the_settings(pc):
    assert pc.ask("POST", "/v1/setup/connect/certificate", {})[0] == 200
    assert pc.ask("POST", "/v1/setup/connect/save", {"value": VALUE_TEXT})[0] == 200
    assert good(pc)["on"] is True
    pc.ask("POST", "/v1/setup/connect/disconnect", {})
    pc.tool.s = dataclasses.replace(pc.tool.s, role_arn=f"arn:aws:iam::{ACCOUNT}:role/own")
    doc = good(pc)
    assert doc["on"] is True and doc["account"] == ACCOUNT and "region_now" not in doc     # no stack of ours


# ------------------------------------------------------------ who may ask

def test_only_the_console_team_is_answered_and_every_refusal_has_its_sentence(pc):
    for path in PAGE.PATHS:
        method = "GET" if path == AT else "POST"
        for person, status in ((None, 401), (Person("x", "X", ("viewer",)), 403), (Person("x", "X", ("editor",)), 403)):
            got, doc = pc.ask(method, path, None if method == "GET" else {}, person=person)
            assert got == status and doc["error"]
        assert pc.ask("POST" if method == "GET" else "GET", path, {} if method == "GET" else None)[0] == 405
    assert pc.ask("POST", AT + "/other", {})[0] == 404


def test_the_five_calls_are_in_the_openapi_document():
    paths = openapi_doc()["paths"]
    assert {p: list(paths[p]) for p in PAGE.PATHS} == {AT: ["get"], **{f"{AT}/{n}": ["post"] for n in PAGE.NAMES}}


# ------------------------------------------------------------ the setup file

def test_the_file_makes_todays_stack_with_the_contracts_two_outputs(pc):
    doc = good(pc, "file", ASKED)
    own = ID.ca_pem(ID.folder_of(pc.tool.s))
    assert list(doc) == ["text"] and "PRIVATE" not in doc["text"]
    today = C.setup_file(REGION, ADDRESS, own, key=KEY)
    assert doc["text"] == today.replace("  TidewaterConnection:\n", "  ConnectionValue:\n") != today
    assert "  FinishInTidewater:\n" in doc["text"]


def test_the_file_for_a_stack_that_is_there_carries_the_new_return_key(pc, monkeypatch):
    connect(pc)
    new = "another-made-up-key-0123456789"
    seen = []
    real = T.to_yaml
    monkeypatch.setattr(T, "to_yaml", lambda doc, head=(): seen.append(doc) or real(doc, head))
    good(pc, "file", {**ASKED, "return_key": new, "change": True})
    [doc] = seen
    assert set(doc["Parameters"]) == {"BucketRegion", "ComputerCertificate"}    # what AWS keeps from before stays true
    made = Stack(doc, {})
    assert made.output("FinishInTidewater") == f"{ADDRESS}/setup/aws?key={new}&from={VALUE_TEXT}"
    assert made.output("ConnectionValue") == VALUE_TEXT
    assert doc["Resources"] == C.document()["Resources"]        # the same role, sign-in and key


@pytest.mark.parametrize("change, status, words", [
    ({"level": "everything"}, 422, PAGE.NO_LEVEL), ({"level": None}, 422, PAGE.NO_LEVEL),
    ({"region": "cn-north-1"}, 422, "That is not an AWS region Tidewater can connect."),
    ({"address": "https://example.com/x?y=1"}, 422, "Tidewater’s own address is not one a link can go back to."),
    ({"return_key": "short"}, 422, "The link back to Tidewater could not be made. Start this step again."),
    ({"change": "yes"}, 400, PAGE.NOT_CHANGE), ({"change": True}, 409, PAGE.NO_STACK),
])
def test_the_file_refuses_in_one_sentence_and_makes_no_certificate(pc, change, status, words):
    assert refused(pc, "file", {**ASKED, **change}) == (status, words)
    assert not ID.status(ID.folder_of(pc.tool.s))["exists"]


def test_a_change_stays_in_the_stacks_region(pc):
    connect(pc)
    assert refused(pc, "file", {**ASKED, "region": "us-east-1", "change": True}) == (422, PAGE.OTHER_REGION)


# ------------------------------------------------------------ parse, test, save

def test_parse_reads_the_value_and_clears_an_access_key(pc):
    assert good(pc, "parse", {"value": VALUE_TEXT}) == {"account": ACCOUNT, "region": REGION, "stack": "tidewater", "level": "full"}
    status, doc = pc.ask("POST", AT + "/parse", {"value": "AKIA" + "IOSFODNN7EXAMPLE"})
    assert status == 422 and doc["clear"] is True and "AKIA" not in json.dumps(doc)


def test_test_sends_the_three_checks_and_no_empty_answer(pc, monkeypatch):
    good(pc, "file", ASKED)
    aws(monkeypatch, S3(["photos"], opens=denied("GetObject")))
    doc = good(pc, "test", GIVEN)
    assert list(doc) == ["checks"] and [set(c) for c in doc["checks"]] == [{"ok", "title", "sentence"}] * 3
    assert [c["ok"] for c in doc["checks"]] == [True, True, True]
    aws(monkeypatch, S3())
    assert [c["ok"] for c in good(pc, "test", GIVEN)["checks"]] == [True, True, None]
    assert good(pc)["on"] is False                  # a test saves nothing


def test_aws_said_no(pc, monkeypatch):
    good(pc, "file", ASKED)
    no = json.dumps({"message": f"Untrusted certificate for arn:aws:iam::{ACCOUNT}:role/x"}).encode()
    aws(monkeypatch, S3(["photos"]), post=lambda url, headers, body: (403, no, ""))
    doc = good(pc, "test", GIVEN)
    assert doc["checks"][0] == {"ok": False, "title": "This computer couldn’t sign in",
                                "sentence": "AWS answered, but it didn’t accept this computer.",
                                "exact": "AccessDeniedException: Untrusted certificate for [ARN]"}
    assert "try" not in doc                         # the console's own two lines fit
    aws(monkeypatch, S3(["photos"]))                # a role that opens a file
    assert good(pc, "test", GIVEN)["try"][0]["title"] == "Delete the stack tidewater in AWS"

    def nobody(url, headers, body):
        raise ID.IdentityError("no answer")
    aws(monkeypatch, S3(["photos"]), post=nobody)
    assert good(pc, "test", GIVEN)["try"][0]["title"] == "Check this computer’s network and clock"


def test_save_ends_with_the_connection_todays_setup_makes(pc):
    started = []
    pc.steps.on_done = lambda: started.append(True)
    connect(pc)
    assert C.connected(pc.settings()) == C.parse(VALUE_TEXT) and pc.steps.ready() and started == [True]
    assert refused(pc, "save", {"value": VALUE_TEXT}) == (422, PAGE.NO_LEVEL)
    assert refused(pc, "test", {"value": VALUE_TEXT, "level": "everything"}) == (422, PAGE.NO_LEVEL)
