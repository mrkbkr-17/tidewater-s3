"""Connect AWS, the upload way (src/tidewater_s3/connect/): the setup file written for this computer, AWS's page it is
uploaded on, the route that hands the file out, and the connection value that names its stack (version 2; version 1
is still read).

Offline: the stand-in for CloudFormation of tests/test_connect.py, the packaged computer of tests/test_setup_steps.py,
AWS's documentation account and made-up ids. Nothing here was run in AWS. Not yet tried by anyone: that the file's
Defaults show filled in on AWS's "Specify stack details" page."""
from __future__ import annotations

import dataclasses
import json
import os
from urllib.parse import urlsplit

import pytest
from standin_aws import Account
from test_connect import ACCOUNT, ADDRESS, ANCHOR_ID, KEY, ANSWER, CERT, PROFILE_ID, REGION, VALUE_ONE, VALUE_TEXT, Stack
from test_connect import S3 as FakeS3
from test_setup_steps import Computer

from tidewater_s3 import connect as C
from tidewater_s3 import identity as ID
from tidewater_s3.connect import quick as QUICK
from tidewater_s3.connect import routes as ROUTES
from tidewater_s3.connect import saved as SAVED
from tidewater_s3.connect import tpl as T
from tidewater_s3.settings import from_dict

needs_openssl = pytest.mark.skipif(not ID.shutil.which("openssl"), reason="needs the openssl command")
AT = "/v1/setup/connect/"
LEADING_ZERO = "0" + ACCOUNT[1:]
NAMED = f"tidewater-connect:2:{ACCOUNT}:{REGION}:{ANCHOR_ID}:{PROFILE_ID}:files-for-ana"


# ------------------------------------------------------------ the setup file

def test_the_setup_file_is_the_template_with_the_three_values_as_defaults():
    text = C.setup_file(REGION, ADDRESS + "/", CERT, key=KEY)
    doc = T.document(defaults=C.parameters(REGION, ADDRESS, CERT, key=KEY))
    assert text == T.to_yaml(doc, (*T.head(), "", QUICK.FILLED_IN))
    assert {n: rule["Default"] for n, rule in doc["Parameters"].items()} == {
        "BucketRegion": REGION, "TidewaterAddress": ADDRESS, "ComputerCertificate": QUICK.one_line(CERT), "ReturnKey": KEY}
    for name, value in C.parameters(REGION, ADDRESS, CERT, key=KEY).items():
        assert f"    Default: {json.dumps(value)}\n" in text
    # Without the Defaults it is the template, thing for thing.
    for rule in doc["Parameters"].values():
        del rule["Default"]
    assert doc == C.document()
    assert "Default" not in C.template()


def test_the_stack_made_from_the_file_needs_nothing_typed():
    """Every parameter has its Default, each one AWS's own pattern accepts, and the stack comes out as from the link."""
    doc = T.document(defaults=C.parameters(REGION, ADDRESS, CERT, key=KEY))
    made = Stack(doc, {})
    assert made.output("TidewaterConnection") == VALUE_TEXT
    assert made.output("FinishInTidewater") == f"{ADDRESS}/setup/aws?key={KEY}&from={VALUE_TEXT}"
    assert made.resource("ThisComputer")["Source"]["SourceData"]["X509CertificateData"] == CERT
    assert made.read(doc["Rules"]["StackIsInTheBucketRegion"]["Assertions"][0]["Assert"]) is True
    assert made.resource("TidewaterRole") == Stack(C.document(), C.parameters(REGION, ADDRESS, CERT, key=KEY)).resource("TidewaterRole")


def test_the_file_holds_no_key_and_nothing_of_the_account():
    text = C.setup_file(REGION, ADDRESS, CERT, key=KEY)
    assert "PRIVATE" not in text and ACCOUNT not in text and "AKIA" not in text


@pytest.mark.parametrize("region, address, certificate, words", [
    ("Europe", ADDRESS, CERT, "not an AWS region"), ("cn-north-1", ADDRESS, CERT, "not an AWS region"),
    (REGION, "https://example.com/path?x=1", CERT, "address"), (REGION, ADDRESS, "not a certificate", "could not be read"),
    (REGION, ADDRESS, CERT + '"\nResources: {}', "could not be read"),
])
def test_the_file_refuses_what_the_link_refuses(region, address, certificate, words):
    with pytest.raises(C.ConnectError, match=words):
        C.setup_file(region, address, certificate, key=KEY)


@pytest.mark.parametrize("account", [ACCOUNT, LEADING_ZERO])
def test_with_an_account_the_file_has_one_rule_more_and_nothing_else_changes(account):
    plain, text = C.setup_file(REGION, ADDRESS, CERT, key=KEY), C.setup_file(REGION, ADDRESS, CERT, key=KEY, account=account)
    added = (
        '  StackIsInTheRightAccount:\n    Assertions:\n      - Assert:\n          "Fn::Equals":\n'
        '            - Ref: "AWS::AccountId"\n'
        f'            - "{account}"\n'                         # in quotes: a leading zero stays
        f'        AssertDescription: "This is another AWS account. Switch to account {account} and upload the file again."\n')
    # Right before Resources, so inside Rules, after the region's. Taken out, the file is the plain one to the byte: the
    # role, its policy and its trust are the same.
    assert text.count(added + "Resources:\n") == 1 and text.replace(added, "") == plain
    values = C.parameters(REGION, ADDRESS, CERT, key=KEY)
    before, after = T.document(defaults=values), T.document(defaults=values, account=account)
    assert list(after["Rules"]) == ["StackIsInTheBucketRegion", "StackIsInTheRightAccount"]
    assert after["Resources"]["TidewaterRole"] == before["Resources"]["TidewaterRole"]
    assert {**after, "Rules": None} == {**before, "Rules": None}
    rule = after["Rules"]["StackIsInTheRightAccount"]["Assertions"][0]["Assert"]
    assert Stack(after, {}).read(rule) is (account == ACCOUNT)      # the stand-in's account is ACCOUNT


def test_without_an_account_the_file_has_only_the_regions_rule():
    text = C.setup_file(REGION, ADDRESS, CERT, key=KEY)
    assert text == C.setup_file(REGION, ADDRESS, CERT, key=KEY, account=None)
    assert list(T.document()["Rules"]) == ["StackIsInTheBucketRegion"] and "RightAccount" not in text + C.template()


BAD_ACCOUNTS = ["", " ", "12345678901", "1234567890123", "4444-5555-6666", f" {ACCOUNT}", f"{ACCOUNT}\n", "44445555666a",
                "٤٤٤٤٥٥٥٥٦٦٦٦", '444455556666"\nResources: {}', 444455556666, True, [ACCOUNT], {}]


@pytest.mark.parametrize("account", BAD_ACCOUNTS)
def test_an_account_that_is_not_twelve_digits_is_refused(account):
    with pytest.raises(C.ConnectError) as e:
        C.setup_file(REGION, ADDRESS, CERT, key=KEY, account=account)
    assert str(e.value) == "That is not an AWS account number. It has exactly 12 digits."


def test_defaults_must_be_the_parameters_and_no_other():
    with pytest.raises(ValueError):
        T.document(defaults={"BucketRegion": REGION})


# ------------------------------------------------------------ AWS's page for the upload

def test_the_upload_address_is_awss_create_stack_page_with_the_name_filled_in():
    assert C.upload_address(REGION) == (f"https://{REGION}.console.aws.amazon.com/cloudformation/home?region={REGION}"
                                        "#/stacks/create/template?stackName=tidewater-s3")
    assert urlsplit(C.upload_address("us-east-1")).hostname == "us-east-1.console.aws.amazon.com"


@pytest.mark.parametrize("region", ["", None, "cn-north-1", "us-gov-west-1", "eu-west-1#/x", "EU-WEST-1", 7])
def test_the_upload_address_refuses_what_is_not_a_region(region):
    with pytest.raises(C.ConnectError, match="not an AWS region"):
        C.upload_address(region)


# ------------------------------------------------------------ the value names its stack

def test_the_value_is_version_two_and_ends_with_the_stacks_name():
    assert T.VALUE_VERSION == "2"
    made = Stack(C.document(), C.parameters(REGION, ADDRESS, CERT, key=KEY), name="files-for-ana")
    assert made.output("TidewaterConnection") == NAMED
    c = C.parse(NAMED)
    assert c.stack == "files-for-ana" and c.value == NAMED and c.to_dict()["stack"] == "files-for-ana"
    assert c == dataclasses.replace(C.parse(VALUE_TEXT), stack="files-for-ana")


def test_version_one_is_still_read_as_the_stack_named_tidewater():
    c = C.parse(VALUE_ONE)
    assert c == C.parse(VALUE_TEXT) and c.stack == "tidewater"
    assert c.value == VALUE_TEXT        # written again, it is version 2


@pytest.mark.parametrize("given", [
    VALUE_ONE + ":tidewater",                                   # a name on version 1
    VALUE_TEXT.rsplit(":", 1)[0],                               # version 2 with no name
    VALUE_TEXT.rsplit(":", 1)[0] + ":",
    VALUE_TEXT.rsplit(":", 1)[0] + ":9lives", VALUE_TEXT.rsplit(":", 1)[0] + ":my_stack",
    VALUE_TEXT.rsplit(":", 1)[0] + ":a b", VALUE_TEXT.rsplit(":", 1)[0] + ":" + "a" * 129,
    VALUE_TEXT.replace(":2:", ":3:"), VALUE_TEXT + "&x=1", VALUE_TEXT + "/../x",
])
def test_parse_refuses_a_name_no_stack_can_have_and_other_versions(given):
    with pytest.raises(C.ConnectError) as e:
        C.parse(given)
    assert str(e.value) == ("That isn’t the value from AWS. It starts with tidewater-connect. Copy it again from the "
                            "Outputs tab.")


def test_the_longest_name_a_stack_can_have_is_read():
    assert C.parse(VALUE_TEXT.rsplit(":", 1)[0] + ":" + "a" * 128).stack == "a" * 128


# ------------------------------------------------------------ the stack's name on this computer

def connected(tmp_path, value):
    s = from_dict({"state_dir": str(tmp_path / "state")})
    C.certificate(s)
    connection = C.parse(value)
    path, aws_config = tmp_path / "settings.toml", tmp_path / "aws" / "config"
    path.write_text(f'state_dir = "{tmp_path / "state"}"\n', encoding="utf-8")
    C.save(connection, s, path=path, aws_config=aws_config)
    return s, connection, path, aws_config


@needs_openssl
def test_disconnect_names_the_stack_the_value_gave(tmp_path):
    s, connection, path, aws_config = connected(tmp_path, NAMED)
    assert C.connected(s) == connection and C.connected(s).stack == "files-for-ana"
    out = C.disconnect(s, path=path, aws_config=aws_config)
    assert out["stack"] == "files-for-ana" and out["was"]["stack"] == "files-for-ana"
    assert out["link"] == C.stack_link(REGION, "files-for-ana")
    assert "#/stacks?filteringText=files-for-ana&" in out["link"]
    assert not (tmp_path / "state" / SAVED.STACK_FILE).exists()
    assert C.connected(s) is None


@needs_openssl
def test_the_name_is_always_kept_and_a_new_connection_forgets_the_old_one(tmp_path):
    s, connection, path, aws_config = connected(tmp_path, NAMED)
    assert (tmp_path / "state" / SAVED.STACK_FILE).read_text() == "files-for-ana\n"
    C.save(C.parse(VALUE_ONE), s, path=path, aws_config=aws_config)
    assert (tmp_path / "state" / SAVED.STACK_FILE).read_text() == "tidewater\n"
    assert C.connected(s).stack == "tidewater"


@needs_openssl
def test_a_damaged_name_file_reads_as_tidewater(tmp_path):
    s, connection, path, aws_config = connected(tmp_path, NAMED)
    (tmp_path / "state" / SAVED.STACK_FILE).write_text("not a name&x=1\n")
    assert C.connected(s).stack == "tidewater"


def test_the_stack_link_refuses_a_name_no_stack_can_have():
    for wrong in ("", "a&b", "9x", None, "x" * 129):
        with pytest.raises(C.ConnectError, match="not a name a stack can have"):
            C.stack_link(REGION, wrong)


@needs_openssl
def test_a_role_that_opens_a_file_says_which_stack_to_delete(tmp_path):
    s = from_dict({"state_dir": str(tmp_path / "state")})
    C.certificate(s)
    checks = C.test(C.parse(NAMED), s, post=lambda u, h, b: (201, ANSWER, ""), s3=FakeS3(["photos"]), wait=0)
    assert (checks[2].ok, checks[2].sentence) == (False, "The role in AWS allows more than the one Tidewater made. Delete the stack "
                                                         "named files-for-ana in AWS and connect again.")


# ------------------------------------------------------------ the routes

@pytest.fixture
def pc(tmp_path, monkeypatch) -> Computer:
    for var in list(os.environ):
        if var.startswith(("TW_S3_", "BUCKETS_", "AWS_")):
            monkeypatch.delenv(var)
    monkeypatch.setattr(ROUTES, "WAIT_SECONDS", 0.0)
    return Computer(tmp_path / "one", Account(), monkeypatch)


def call(pc, name, body=None, **kw):
    return pc.ask("POST", AT + name, {} if body is None else body, **kw)


@needs_openssl
def test_file_gives_the_setup_file_with_this_computers_own_certificate(pc):
    status, doc = call(pc, "file", {"region": REGION, "address": ADDRESS, "return_key": KEY})
    assert status == 200 and list(doc) == ["name", "level", "text"] and doc["level"] == "full" and doc["name"] == "tidewater-s3-setup.yaml"
    own = ID.ca_pem(ID.folder_of(pc.tool.s))            # made by this call: none had been asked for yet
    assert doc["text"] == C.setup_file(REGION, ADDRESS, own, key=KEY)
    assert call(pc, "certificate")[1] == {"certificate": own}
    assert "PRIVATE" not in doc["text"]
    # A certificate in the request is not used: the file is for this computer.
    assert call(pc, "file", {"region": REGION, "address": ADDRESS, "return_key": KEY, "certificate": CERT})[1] == doc


@needs_openssl
@pytest.mark.parametrize("body, status, words", [
    ({"region": "cn-north-1", "address": ADDRESS}, 422, "That is not an AWS region Tidewater can connect."),
    ({"region": REGION}, 422, "Tidewater’s own address is not one a link can go back to."),
    ({"region": REGION, "address": ADDRESS, "return_key": KEY, "new": {"name": "Files", "email": "files@example.com"}}, 422,
     "Making a new account from here is not ready yet. Pick an account you already have."),
    ({"region": 5, "address": ADDRESS}, 400, "That isn’t something Tidewater can read. Start this step again."),
])
def test_file_refuses_in_one_sentence_and_makes_no_certificate_for_a_bad_answer(pc, body, status, words):
    got, doc = call(pc, "file", body)
    assert (got, doc["error"]) == (status, words)
    assert not ID.status(ID.folder_of(pc.tool.s))["exists"]


@needs_openssl
def test_file_is_the_level_that_was_chosen_and_says_which(pc):
    """View's file must never be Manage's: the console sends the level, and the answer names it."""
    asked = {"region": REGION, "address": ADDRESS, "return_key": KEY}
    status, doc = call(pc, "file", {**asked, "level": "look"})
    own = ID.ca_pem(ID.folder_of(pc.tool.s))
    assert status == 200 and doc["level"] == "look" and doc["text"] == C.setup_file(REGION, ADDRESS, own, key=KEY, level="look")
    assert "s3:CreateBucket" not in doc["text"] and "AWS::KMS::Key" not in doc["text"]
    full = call(pc, "file", {**asked, "level": "full"})[1]
    assert full == call(pc, "file", asked)[1] and "s3:CreateBucket" in full["text"]
    for bad in ("all", "", 5, None):
        assert call(pc, "file", {**asked, "level": bad})[0] == 400


@needs_openssl
def test_file_takes_the_account_when_the_console_knows_it(pc):
    asked = {"region": REGION, "address": ADDRESS, "return_key": KEY}
    status, doc = call(pc, "file", {**asked, "account": LEADING_ZERO})
    own = ID.ca_pem(ID.folder_of(pc.tool.s))
    assert status == 200 and doc["text"] == C.setup_file(REGION, ADDRESS, own, key=KEY, account=LEADING_ZERO)
    plain = C.setup_file(REGION, ADDRESS, own, key=KEY)
    assert call(pc, "file", asked)[1]["text"] == call(pc, "file", {**asked, "account": None})[1]["text"] == plain


@needs_openssl
@pytest.mark.parametrize("account", ["", "12345", 444455556666, [ACCOUNT]])
def test_file_refuses_a_bad_account_and_makes_no_certificate(pc, account):
    status, doc = call(pc, "file", {"region": REGION, "address": ADDRESS, "return_key": KEY, "account": account})
    assert (status, doc["error"]) == (422, "That is not an AWS account number. It has exactly 12 digits.")
    assert not ID.status(ID.folder_of(pc.tool.s))["exists"]


@needs_openssl
def test_file_answers_only_who_the_other_calls_answer(pc):
    assert call(pc, "file", {"region": REGION, "address": ADDRESS, "return_key": KEY}, person=None)[0] == 401
    assert pc.ask("GET", AT + "file")[0] == 405


@needs_openssl
def test_link_gives_both_ways_and_parse_the_stack(pc):
    certificate = call(pc, "certificate")[1]["certificate"]
    status, doc = call(pc, "link", {"region": REGION, "address": ADDRESS, "return_key": KEY, "certificate": certificate})
    assert status == 200 and list(doc) == ["link", "upload", "parameters"]
    assert doc["link"] == "" and doc["upload"] == C.upload_address(REGION)
    assert call(pc, "parse", {"value": NAMED})[1] == {"account": ACCOUNT, "region": REGION, "stack": "files-for-ana"}
    assert call(pc, "parse", {"value": VALUE_ONE})[1] == {"account": ACCOUNT, "region": REGION, "stack": "tidewater"}
