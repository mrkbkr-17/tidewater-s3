"""Connect AWS in one visit, the S3 side (src/tidewater_s3/connect): the template, the
connection value and its parser, the three connection tests, and what is saved.

Offline: a small reader of the template's own functions stands in for CloudFormation, made-up answers stand in for
IAM Roles Anywhere and S3, the account is AWS's documentation account, and the real openssl command works on files in
a temporary folder. Nothing here was run in AWS."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from botocore.exceptions import ClientError
from tidewater_s3 import connect as C
from tidewater_s3 import identity as ID
from tidewater_s3 import setup as SETUP
from tidewater_s3.connect import checks as CHECKS
from tidewater_s3.connect import quick as LINK
from tidewater_s3.connect import saved as SAVE
from tidewater_s3.connect import tpl as T
from tidewater_s3.connect import value as VALUE
from tidewater_s3.settings import Settings, from_dict, load_settings
from tidewater_toolkit import testing as kit

ACCOUNT = kit.ACCOUNT
REGION = "eu-west-1"
ANCHOR_ID = "3f9c2a71-5b0e-4c1d-9a62-e0d4b7a81c55"
PROFILE_ID = "b81d04ce-7a23-4f6e-8c90-2d5f1e63a9b7"
COMPUTER = "b81d04ce"
ADDRESS = "https://tidewater.example:21090"
KEY = "made-up-return-key-0123456789"   # the console's return key for the step, made up
VALUE_ONE = f"tidewater-connect:1:{ACCOUNT}:{REGION}:{ANCHOR_ID}:{PROFILE_ID}"     # before the stack's name; still read
VALUE_TEXT = f"tidewater-connect:2:{ACCOUNT}:{REGION}:{ANCHOR_ID}:{PROFILE_ID}:tidewater"
CERT = "-----BEGIN CERTIFICATE-----\n" + "QUJD" * 16 + "\n" + "REVG" * 16 + "\nR0g=\n-----END CERTIFICATE-----\n"

needs_openssl = pytest.mark.skipif(not ID.shutil.which("openssl"), reason="needs the openssl command")


# ------------------------------------------------------------ a stand-in for CloudFormation

class Stack:
    """Reads a template the way CloudFormation does, for the functions connect's template uses."""

    def __init__(self, doc: dict[str, Any], parameters: dict[str, str], account: str = ACCOUNT, region: str = REGION,
                 anchor_id: str = ANCHOR_ID, profile_id: str = PROFILE_ID, name: str = "tidewater") -> None:
        self.doc, self.names = doc, {**parameters, "AWS::AccountId": account, "AWS::Region": region,
                                    "AWS::StackName": name}
        given = set(parameters) | {n for n, rule in doc["Parameters"].items() if "Default" in rule}
        assert given == set(doc["Parameters"])
        parameters = {**{n: rule["Default"] for n, rule in doc["Parameters"].items() if "Default" in rule}, **parameters}
        self.names.update(parameters)
        for name, value in parameters.items():
            rule = doc["Parameters"][name]
            assert "AllowedPattern" not in rule or re.fullmatch(rule["AllowedPattern"], value), name
        self.attrs = {
            "ThisComputer.TrustAnchorId": anchor_id,
            "ThisComputer.TrustAnchorArn": f"arn:aws:rolesanywhere:{region}:{account}:trust-anchor/{anchor_id}",
            "ThisComputerProfile.ProfileId": profile_id,
            "ThisComputerProfile.ProfileArn": f"arn:aws:rolesanywhere:{region}:{account}:profile/{profile_id}",
        }
        self.names["BucketKey"] = "1234abcd-12ab-34cd-56ef-1234567890ab"

    def read(self, v: Any) -> Any:
        if isinstance(v, list):
            return [self.read(x) for x in v]
        if not isinstance(v, dict):
            return v
        if len(v) == 1:
            (fn, arg), = v.items()
            if fn == "Ref":
                return self.names[arg]
            if fn == "Fn::GetAtt":
                return self.attrs[".".join(arg)]
            if fn == "Fn::Sub":
                text, own = (arg, {}) if isinstance(arg, str) else (arg[0], {k: self.read(x) for k, x in arg[1].items()})
                known = {**self.names, **self.attrs, **own}
                return re.sub(r"\$\{([^}]+)\}", lambda m: known[m.group(1)], text)
            if fn == "Fn::Join":
                return arg[0].join(self.read(arg[1]))
            if fn == "Fn::Split":
                return self.read(arg[1]).split(arg[0])
            if fn == "Fn::Select":
                return self.read(arg[1])[arg[0]]
            if fn == "Fn::Equals":
                return self.read(arg[0]) == self.read(arg[1])
            assert not fn.startswith("Fn::"), f"the stand-in does not know {fn}"
        return {k: self.read(x) for k, x in v.items()}

    def resource(self, name: str) -> dict[str, Any]:
        return self.read(self.doc["Resources"][name]["Properties"])

    def output(self, name: str) -> str:
        return self.read(self.doc["Outputs"][name]["Value"])


def stack(certificate: str = CERT, **kw: Any) -> Stack:
    return Stack(C.document(), LINK.parameters(kw.get("region", REGION), ADDRESS, certificate, key=KEY), **kw)


def settings(tmp_path: Path, **more: Any) -> Settings:
    return from_dict({"state_dir": str(tmp_path / "state"), **more})


# ------------------------------------------------------------ the role equals what tw-s3 setup makes

@needs_openssl
def test_the_role_is_the_one_tw_s3_setup_makes(tmp_path):
    """The proof the contract asks for: setup's own plan for the same account, region and computer makes the role
    with the same trust and the same rules as the stack, and the same trust anchor, profile and settings."""
    made = stack()
    connected = T.settings_for(ACCOUNT, REGION, settings(tmp_path))
    plan = SETUP.plan_setup(connected, None, ACCOUNT, kms=True, machine_identity=True, machine_id=COMPUTER,
                            settled=True)
    calls = {c.operation: json.loads(json.dumps(c.parameters).replace(
        SETUP.NEW_TRUST_ANCHOR, made.attrs["ThisComputer.TrustAnchorArn"])) for c in plan.calls}
    role = made.resource("TidewaterRole")

    assert role["AssumeRolePolicyDocument"] == json.loads(calls["CreateRole"]["AssumeRolePolicyDocument"])
    # The rules: setup's plan thing for thing, and the four statements only the setup file's role has (a fixed file
    # cannot name buckets or be made again when the Owner list is switched on; tests/test_role_setup_file.py holds
    # those four word for word). Nothing else differs, and nothing is in another order.
    planned = json.loads(calls["PutRolePolicy"]["PolicyDocument"])
    [policy] = role["Policies"]
    assert policy["PolicyName"] == calls["PutRolePolicy"]["PolicyName"] and set(policy) == {"PolicyName", "PolicyDocument"}
    rules = policy["PolicyDocument"]
    only_the_file = [st for st in rules["Statement"] if st not in planned["Statement"]]
    assert [st["Sid"] for st in only_the_file] == ["FindOwnerDirectory", "ReadOwnerDirectory", "ReadGroupMembers",
                                                   "RequestNumbersAnyBucket"]
    assert {**rules, "Statement": [st for st in rules["Statement"] if st not in only_the_file]} == planned
    for key in ("RoleName", "Description", "MaxSessionDuration", "Tags"):
        assert role[key] == calls["CreateRole"][key], key

    anchor = made.resource("ThisComputer")
    assert anchor["Name"] == calls["CreateTrustAnchor"]["name"] == plan.machine == f"tidewater-buckets-machine-{COMPUTER}"
    assert anchor["Enabled"] is calls["CreateTrustAnchor"]["enabled"] is True
    assert anchor["Source"]["SourceType"] == calls["CreateTrustAnchor"]["source"]["sourceType"]
    profile = made.resource("ThisComputerProfile")
    assert profile["RoleArns"] == calls["CreateProfile"]["roleArns"]
    assert profile["DurationSeconds"] == calls["CreateProfile"]["durationSeconds"]
    assert profile["Enabled"] is calls["CreateProfile"]["enabled"] is True
    tags = [{"Key": t["key"], "Value": t["value"]} for t in calls["CreateProfile"]["tags"]]
    assert anchor["Tags"] == profile["Tags"] == tags

    connection = C.parse(made.output("TidewaterConnection"))
    wanted = SAVE.lines(connection)
    assert plan.settings_lines["role_arn"] == wanted["role_arn"]
    assert plan.settings_lines["account_id"] == wanted["account_id"]


def test_the_roles_rules_and_trust_are_setups_own_functions():
    made = stack()
    role = made.resource("TidewaterRole")
    connected = T.settings_for(ACCOUNT, REGION)
    # setup_file: the file's role is setup's own, with the four statements a fixed file cannot be given later
    # (tests/test_role_setup_file.py holds the difference to exactly those).
    assert role["Policies"][0]["PolicyDocument"] == SETUP.role_policy(connected, setup_file=True)
    assert role["Policies"][0]["PolicyName"] == SETUP.POLICY_NAME
    name = SETUP.machine_name(Settings(), COMPUTER)
    assert role["AssumeRolePolicyDocument"] == {"Version": "2012-10-17", "Statement": [
        SETUP.machine_statement(made.attrs["ThisComputer.TrustAnchorArn"], name)]}       # this computer, not the whole account
    # In another account and region the same holds: nothing of one account is written into the template.
    other = stack(account="444455556666", region="us-west-2")
    assert other.resource("TidewaterRole")["Policies"][0]["PolicyDocument"] == SETUP.role_policy(
        T.settings_for("444455556666", "us-west-2"), setup_file=True)
    assert ACCOUNT not in C.template() and "444455556666" not in C.template()


def test_the_role_never_reads_objects_and_fits_iams_size():
    rules = stack().resource("TidewaterRole")["Policies"][0]["PolicyDocument"]
    never = next(st for st in rules["Statement"] if st.get("Sid") == "NeverObjectsOrAcls")
    assert never["Effect"] == "Deny" and never["Resource"] == "*"
    assert {"s3:GetObject*", "s3:PutObject*", "s3:DeleteObject*"} <= set(never["Action"])
    assert len(json.dumps(rules, separators=(",", ":"))) < 10240
    assert SETUP.trust_size(stack().resource("TidewaterRole")["AssumeRolePolicyDocument"]) < SETUP.TRUST_LIMIT


def test_the_key_is_the_one_setup_makes_and_finds_again():
    made = stack()
    plan = SETUP.plan_setup(from_dict({"regions": [REGION]}), None, ACCOUNT, kms=True)
    calls = {c.operation: c.parameters for c in plan.calls}
    key = made.resource("BucketKey")
    for name in ("Description", "KeyUsage", "KeySpec"):
        assert key[name] == calls["CreateKey"][name], name
    assert key["EnableKeyRotation"] is True and "EnableKeyRotation" in calls
    assert key["Tags"] == [{"Key": t["TagKey"], "Value": t["TagValue"]} for t in calls["CreateKey"]["Tags"]]
    alias = made.resource("BucketKeyAlias")
    assert alias == {"AliasName": calls["CreateAlias"]["AliasName"], "TargetKeyId": made.names["BucketKey"]}
    assert plan.settings_lines["kms_keys"] == SAVE.lines(C.parse(VALUE_TEXT))["kms_keys"]


# ------------------------------------------------------------ the template

def test_the_template_has_the_names_the_pages_show():
    doc = C.document()
    assert doc["Description"] == "Lets Tidewater for Amazon S3 manage buckets in this account. It cannot read objects."
    assert list(doc["Parameters"]) == ["BucketRegion", "TidewaterAddress", "ComputerCertificate", "ReturnKey"]
    key = doc["Parameters"]["ReturnKey"]
    assert key["AllowedPattern"] == "^[A-Za-z0-9_-]{20,64}$"
    assert key["Description"] == "Lets Tidewater know the link back came from this stack. Not a password."
    types = {name: r["Type"] for name, r in doc["Resources"].items()}
    assert types == {"TidewaterRole": "AWS::IAM::Role", "ThisComputer": "AWS::RolesAnywhere::TrustAnchor",
                     "ThisComputerProfile": "AWS::RolesAnywhere::Profile", "BucketKey": "AWS::KMS::Key",
                     "BucketKeyAlias": "AWS::KMS::Alias"}
    assert list(doc["Outputs"]) == ["FinishInTidewater", "TidewaterConnection"]
    assert doc["Outputs"]["FinishInTidewater"]["Description"] == (
        "Open this link to finish. It takes you back to Tidewater. There is nothing to copy.")
    assert doc["Outputs"]["TidewaterConnection"]["Description"] == (
        "Only needed if the link above can’t be used, for example on another computer.")
    made = stack()
    assert made.resource("TidewaterRole")["RoleName"] == "tidewater-buckets"
    assert made.resource("BucketKeyAlias")["AliasName"] == "alias/tidewater-buckets"


def test_the_resources_tab_has_five_lines_and_the_keys_alias_is_one():
    assert C.resources() == [("TidewaterRole", "AWS::IAM::Role"), ("ThisComputer", "AWS::RolesAnywhere::TrustAnchor"),
                             ("ThisComputerProfile", "AWS::RolesAnywhere::Profile"), ("BucketKey", "AWS::KMS::Key"),
                             ("BucketKeyAlias", "AWS::KMS::Alias")]
    assert {name for name, _ in C.resources()} == set(C.document()["Resources"])
    # The template's own text names each of them, the alias too.
    head = [line for line in C.template().splitlines() if line.startswith("#")]
    for name, _ in C.resources():
        assert sum(line.startswith(f"#   {name}: ") for line in head) == 1
    assert "#   BucketKeyAlias: the key's name, alias/tidewater-buckets. It is a line of its own in AWS, and free." in head


def test_the_outputs_give_the_value_and_the_way_back():
    made = stack()
    assert made.output("TidewaterConnection") == VALUE_TEXT and KEY not in VALUE_TEXT   # the value to paste carries no key
    assert made.output("FinishInTidewater") == f"{ADDRESS}/setup/aws?key={KEY}&from={VALUE_TEXT}"
    connection = C.parse(made.output("TidewaterConnection"))
    assert connection.trust_anchor_arn == made.attrs["ThisComputer.TrustAnchorArn"]
    assert connection.profile_arn == made.attrs["ThisComputerProfile.ProfileArn"]
    assert connection.role_arn == made.resource("ThisComputerProfile")["RoleArns"][0]
    assert connection.computer_name == made.resource("ThisComputer")["Name"]


def test_the_certificate_is_whole_again_inside_the_stack():
    """The link carries it on one line; the trust anchor gets it line by line, as openssl wrote it."""
    assert LINK.one_line(CERT).count("\n") == 0
    wanted = CERT
    assert stack().resource("ThisComputer")["Source"]["SourceData"]["X509CertificateData"] == wanted
    by_hand = Stack(C.document(), {**LINK.parameters(REGION, ADDRESS, CERT, key=KEY), "ComputerCertificate": CERT.strip()})
    assert by_hand.resource("ThisComputer")["Source"]["SourceData"]["X509CertificateData"] == wanted


def test_the_stack_must_be_in_the_region_picked():
    rule = C.document()["Rules"]["StackIsInTheBucketRegion"]["Assertions"][0]["Assert"]
    assert stack().read(rule) is True
    elsewhere = Stack(C.document(), LINK.parameters("us-west-2", ADDRESS, CERT, key=KEY))     # the stack itself is in REGION
    assert elsewhere.read(rule) is False


def test_the_yaml_is_the_document():
    text = C.template()
    assert text.startswith("# Tidewater for Amazon S3: connect an AWS account.\n")
    assert "\t" not in text and "!Sub" not in text and "!Ref" not in text
    for name in ("TidewaterRole:", "ThisComputer:", "ThisComputerProfile:", "BucketKey:", "FinishInTidewater:",
                 "TidewaterConnection:", "BucketRegion:", "TidewaterAddress:", "ComputerCertificate:"):
        assert f"  {name}\n" in text, name
    yaml = pytest.importorskip("yaml")      # not a dependency of the tool: the comparison runs where it is installed
    assert yaml.safe_load(text) == C.document()


def test_the_yaml_writer_keeps_awkward_values():
    doc = {"a": {"b:c": ["x", 1, True, {"d": []}, ["e", {"f": {}}]], "g": "line\n\"two\" ’"}, "h": False}
    text = T.to_yaml(doc, ("first", ""))
    assert text.splitlines()[:2] == ["# first", "#"]
    yaml = pytest.importorskip("yaml")
    assert yaml.safe_load(text) == doc


# ------------------------------------------------------------ the setting of the template that was taken out

def test_the_old_setting_for_a_new_account_is_ignored(monkeypatch):
    """TW_S3_CONNECT_NEW_ACCOUNT turned on a template that is gone. A computer that still has it starts with the same
    settings, and the one template stays as it is."""
    plain, settings = C.template(), load_settings(environ={})
    monkeypatch.setenv("TW_S3_CONNECT_NEW_ACCOUNT", "unproven")
    assert load_settings(environ={"TW_S3_CONNECT_NEW_ACCOUNT": "unproven"}) == settings
    assert C.template() == plain
    assert "NewAccount" not in plain and "AWS::Organizations" not in plain and "UNPROVEN" not in plain


# ------------------------------------------------------------ this computer's values

@pytest.mark.parametrize("region, address, certificate, words", [
    ("Europe", ADDRESS, CERT, "not an AWS region"),
    ("eu-west-1&x=1", ADDRESS, CERT, "not an AWS region"),
    ("cn-north-1", ADDRESS, CERT, "not an AWS region"),
    (REGION, "tidewater.example:21090", CERT, "address"),
    (REGION, "https://example.com/path?x=1", CERT, "address"),
    (REGION, "https://someone@example.com", CERT, "address"),
    (REGION, ADDRESS, "not a certificate", "certificate could not be read"),
    (REGION, ADDRESS, CERT + CERT, "certificate could not be read"),
])
def test_the_setup_file_refuses_what_it_cannot_carry(region, address, certificate, words):
    with pytest.raises(C.ConnectError, match=words):
        C.setup_file(region, address, certificate, key=KEY)


# ------------------------------------------------------------ the connection value and its parser

def test_parse_reads_the_value():
    c = C.parse(f"  {VALUE_TEXT}\n")
    assert c == C.Connection(ACCOUNT, REGION, ANCHOR_ID, PROFILE_ID)
    assert c.value == VALUE_TEXT and C.parse(c.value) == c
    assert c.computer_id == COMPUTER and ID.ID_RE.fullmatch(c.computer_id)
    assert c.role_arn == f"arn:aws:iam::{ACCOUNT}:role/tidewater-buckets"
    assert ID.ARN_RE.fullmatch(c.trust_anchor_arn) and ID.ARN_RE.fullmatch(c.profile_arn)
    assert c.to_dict() == {"account": ACCOUNT, "region": REGION, "trust_anchor_id": ANCHOR_ID, "profile_id": PROFILE_ID,
                           "stack": "tidewater"}


@pytest.mark.parametrize("given", ["", "   ", None, 7])
def test_parse_asks_for_a_value_first(given):
    with pytest.raises(C.ConnectError) as e:
        C.parse(given)
    assert str(e.value) == "Paste the value from AWS first." and e.value.clear is False


@pytest.mark.parametrize("given", [
    "arn:aws:cloudformation:us-east-1:444455556666:stack/tidewater",
    VALUE_TEXT.replace(":2:", ":3:"), VALUE_TEXT + ":more", VALUE_TEXT.replace(ACCOUNT, "1111"),
    VALUE_TEXT.replace(REGION, "Europe"), VALUE_TEXT.replace(ANCHOR_ID, "ta-0001"), VALUE_TEXT.upper(),
    VALUE_TEXT + "\n" + VALUE_TEXT, "tidewater-connect:", f"{ADDRESS}/setup/aws?key={KEY}&from={VALUE_TEXT}",
])
def test_parse_refuses_anything_else_in_the_pages_words(given):
    with pytest.raises(C.ConnectError) as e:
        C.parse(given)
    assert str(e.value) == ("That isn’t the value from AWS. It starts with tidewater-connect. Copy it again from the "
                            "Outputs tab.")
    assert e.value.clear is False and given not in str(e.value)


@pytest.mark.parametrize("given", ["AKIAEXAMPLEMADEUP", "ASIAEXAMPLEMADEUP", " AKIAEXAMPLEMADEUP made-up ",
                                   "aws_access_key_id = AKIAEXAMPLEMADEUP", "ASIA"])
def test_parse_says_an_access_key_is_one_and_never_repeats_it(given):
    with pytest.raises(C.ConnectError) as e:
        C.parse(given)
    assert str(e.value) == "That looks like an access key, so we cleared it. Tidewater never needs one."
    assert e.value.clear is True
    assert "EXAMPLE" not in str(e.value) and "EXAMPLE" not in repr(e.value) and e.value.args == (str(e.value),)


# ------------------------------------------------------------ the three connection tests

ANSWER = json.dumps({"credentialSet": [{"credentials": {
    "accessKeyId": "ASIAEXAMPLEMADEUP", "secretAccessKey": "made-up", "sessionToken": "made-up-token",
    "expiration": "2026-12-22T23:30:00Z"}}]}).encode()


def denied(op: str, code: str = "AccessDenied", words: str = "") -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": words or (
        f"User: arn:aws:sts::{ACCOUNT}:assumed-role/tidewater-buckets/x is not authorized to perform: s3:{op} "
        "with an explicit deny in an identity-based policy")}}, op)


class S3:
    """A made-up S3: its buckets, and what it answers when a file is opened."""

    def __init__(self, buckets=(), opens: Any = None, lists: Any = None) -> None:
        self.buckets, self.opens, self.lists, self.calls = list(buckets), opens, lists, []

    def __call__(self, keys: dict[str, Any], region: str) -> "S3":
        self.keys, self.region = dict(keys), region
        return self

    def list_buckets(self) -> dict[str, Any]:
        self.calls.append(("ListBuckets", {}))
        if self.lists is not None:
            raise self.lists
        return {"Buckets": [{"Name": b} for b in self.buckets]}

    def get_object(self, **params: Any) -> dict[str, Any]:
        self.calls.append(("GetObject", params))
        if self.opens is None:
            return {"Body": None}
        raise self.opens


def connected(tmp_path: Path) -> tuple[Settings, Any]:
    """A computer that has made its certificate and got the value back."""
    s = settings(tmp_path)
    C.certificate(s)
    return s, C.parse(VALUE_TEXT)


def run(s: Settings, connection: Any, s3: S3, post: Any = None, **kw: Any) -> list[dict[str, Any]]:
    post = post or (lambda url, headers, body: (201, ANSWER, ""))
    return [c.to_dict() for c in C.test(connection, s, post=post, s3=s3, wait=0, **kw)]


@needs_openssl
def test_certificate_is_made_once_and_its_key_stays(tmp_path):
    s = settings(tmp_path)
    first = C.certificate(s)
    folder = ID.folder_of(s)
    assert first.startswith("-----BEGIN CERTIFICATE-----") and first == C.certificate(s) == ID.ca_pem(folder)
    assert "PRIVATE" not in first and ID.private_ok(folder)
    assert sorted(p.name for p in tmp_path.rglob("*") if p.is_file() and "PRIVATE KEY" in p.read_text(errors="replace")) \
        == sorted((ID.CA_KEY, ID.MACHINE_KEY))
    made = stack(first)
    assert made.resource("ThisComputer")["Source"]["SourceData"]["X509CertificateData"] == first
    assert C.setup_file(REGION, ADDRESS, first, key=KEY)


@needs_openssl
def test_all_three_say_yes_in_the_pages_words(tmp_path):
    s, connection = connected(tmp_path)
    s3, seen = S3(opens=denied("GetObject")), {}

    def post(url, headers, body):
        seen.update(url=url, body=json.loads(body))
        return 201, ANSWER, ""

    assert run(s, connection, s3, post, probe=("a-public-bucket", "connect-s3.yaml")) == [
        {"key": "sign-in", "ok": True, "title": "This computer signed in by itself",
         "sentence": "Without your password, and without you."},
        {"key": "buckets", "ok": True, "title": "It can see your buckets", "sentence": "There are none yet."},
        {"key": "files", "ok": True, "title": "It was refused when it tried to open a file",
         "sentence": "That’s the proof that your files stay yours."}]
    assert seen["url"] == f"https://rolesanywhere.{REGION}.amazonaws.com/sessions"
    assert seen["body"] == {"durationSeconds": 3600, "profileArn": connection.profile_arn,
                            "roleArn": connection.role_arn, "trustAnchorArn": connection.trust_anchor_arn}
    # Only the two calls, and the file is asked for one byte at most.
    assert s3.calls == [("ListBuckets", {}), ("GetObject", {"Bucket": "a-public-bucket", "Key": "connect-s3.yaml",
                                                            "Range": "bytes=0-0"})]
    assert s3.region == REGION and s3.keys["AccessKeyId"] == "ASIAEXAMPLEMADEUP"
    # The computer's certificate now carries the name the stack's trust asks for.
    assert ID.status(ID.folder_of(s))["name"] == connection.computer_name == f"tidewater-buckets-machine-{COMPUTER}"
    assert ID.machine_id(ID.folder_of(s)) == COMPUTER
    assert ID.chain_ok(ID.folder_of(s))


@needs_openssl
def test_the_file_tried_is_in_the_first_bucket_when_there_is_one(tmp_path):
    s, connection = connected(tmp_path)
    s3 = S3(["photos", "logs"], opens=denied("GetObject"))
    checks = run(s, connection, s3)
    assert [c["ok"] for c in checks] == [True, True, True] and checks[1]["sentence"] == "There are 2."
    assert s3.calls[1] == ("GetObject", {"Bucket": "photos", "Key": CHECKS.TRY_KEY, "Range": "bytes=0-0"})
    assert run(s, connection, S3(["photos"], opens=denied("GetObject")))[1]["sentence"] == "There is one."
    # the bucket AWS makes for an uploaded template is named, so an empty account's "one" is not a puzzle
    assert run(s, connection, S3(["cf-templates-1a2b3c4d5e6f-us-east-1"], opens=denied("GetObject")))[1]["sentence"] == \
        "There is one, named cf-templates-…. AWS made it to hold the setup file you uploaded. You can leave it."
    assert run(s, connection, S3(["cf-templates-a-us-east-1", "cf-templates-b-us-west-2"], opens=denied("GetObject")))[1][
        "sentence"].startswith("There are 2, all named cf-templates-….")
    assert run(s, connection, S3(["cf-templates-a-us-east-1", "photos"], opens=denied("GetObject")))[1]["sentence"] == "There are 2."


@needs_openssl
def test_no_bucket_and_no_file_to_try_is_not_called_proof(tmp_path):
    s, connection = connected(tmp_path)
    s3 = S3()
    checks = run(s, connection, s3)
    # Neither yes nor no: it could not be tried yet. Never a pass.
    assert [c["ok"] for c in checks] == [True, True, None]
    assert checks[2]["title"] == "It couldn’t try to open a file yet" and s3.calls == [("ListBuckets", {})]
    assert checks[2]["sentence"] == "There is no bucket to try it on. This stays unproven until there is one."
    # A list that was refused leaves nothing to try either, and that is a plain no.
    unseen = run(s, connection, S3(lists=denied("ListAllMyBuckets")))
    assert [c["ok"] for c in unseen] == [True, False, False] and unseen[2]["title"] == "It couldn’t try to open a file"
    missing = run(s, connection, S3(opens=denied("GetObject", "NoSuchBucket", "The specified bucket does not exist")),
                  probe=("gone", "x"))
    assert missing[2]["ok"] is False and missing[2]["exact"] == "NoSuchBucket: The specified bucket does not exist"


@needs_openssl
def test_a_file_that_opens_is_a_no(tmp_path):
    s, connection = connected(tmp_path)
    checks = run(s, connection, S3(["photos"]))
    assert [c["ok"] for c in checks] == [True, True, False]
    assert checks[2]["title"] == "It could open a file" and "Delete the stack named tidewater" in checks[2]["sentence"]


@needs_openssl
def test_a_refused_list_is_a_no_with_awss_answer_masked(tmp_path):
    s, connection = connected(tmp_path)
    checks = run(s, connection, S3(lists=denied("ListBuckets")))
    assert [c["ok"] for c in checks] == [True, False, False]
    assert checks[1]["title"] == "It couldn’t see your buckets"
    assert checks[1]["exact"].startswith("AccessDenied: User: [ARN] is not authorized")
    assert ACCOUNT not in json.dumps(checks)


@needs_openssl
def test_a_refused_sign_in_gives_awss_exact_answer_and_tries_nothing_else(tmp_path, monkeypatch):
    s, connection = connected(tmp_path)
    s3, slept = S3(), []
    monkeypatch.setattr(CHECKS.time, "monotonic", lambda: sum(slept))      # the 12 seconds pass by the sleeps, not for real
    raw = json.dumps({"message": "Untrusted certificate. Insufficient certificate"}).encode()
    checks = [c.to_dict() for c in C.test(connection, s, post=lambda u, h, b: (403, raw, ""), s3=s3, wait=12,
                                         sleep=slept.append)]
    assert checks == [
        {"key": "sign-in", "ok": False, "title": "This computer couldn’t sign in",
         "sentence": "AWS answered, but it didn’t accept this computer.",
         "exact": "AccessDeniedException: Untrusted certificate. Insufficient certificate"},
        {"key": "buckets", "ok": False, "title": "It didn’t look for your buckets",
         "sentence": "Not tried, because this computer couldn’t sign in."},
        {"key": "files", "ok": False, "title": "It didn’t try to open a file",
         "sentence": "Not tried, because this computer couldn’t sign in."}]
    assert s3.calls == [] and not hasattr(s3, "keys")
    assert sum(slept) >= 12 > sum(slept[:-1])


@needs_openssl
def test_a_trust_made_a_moment_ago_is_tried_again(tmp_path, monkeypatch):
    s, connection = connected(tmp_path)
    answers = [(403, b'{"message": "not yet"}', ""), (201, ANSWER, "")]
    clock = iter(range(0, 1000, 5))
    monkeypatch.setattr(CHECKS.time, "monotonic", lambda: next(clock))
    slept: list[float] = []
    checks = C.test(connection, s, post=lambda u, h, b: answers.pop(0), s3=S3(["b"], opens=denied("GetObject")),
                    wait=30, sleep=slept.append)
    assert [c.ok for c in checks] == [True, True, True] and slept == [CHECKS.RETRY_SECONDS]


@needs_openssl
def test_aws_out_of_reach_is_said_so(tmp_path):
    s, connection = connected(tmp_path)

    def post(url, headers, body):
        raise OSError("made up: no network")

    checks = run(s, connection, S3(), post)
    assert checks[0]["ok"] is False and checks[0]["sentence"].startswith("AWS could not be reached.")
    assert "made up" not in json.dumps(checks)


@needs_openssl
def test_the_test_needs_the_certificate_the_stack_holds(tmp_path):
    with pytest.raises(C.ConnectError, match="has no certificate yet"):
        C.test(C.parse(VALUE_TEXT), settings(tmp_path), post=lambda *a: (201, ANSWER, ""), s3=S3(), wait=0)
    assert not ID.folder_of(settings(tmp_path)).exists()       # and it makes none: the stack would not know it


@needs_openssl
def test_a_computer_that_signs_in_another_way_is_left_alone(tmp_path):
    s, connection = connected(tmp_path)
    folder = ID.folder_of(s)
    other = f"arn:aws:rolesanywhere:{REGION}:{ACCOUNT}:trust-anchor/aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    ID.write_aws_config(folder, REGION, other, connection.profile_arn, connection.role_arn)
    before = (folder / ID.MACHINE_CERT).read_bytes()
    with pytest.raises(C.ConnectError, match="already signs in to AWS another way"):
        C.test(connection, s, post=lambda *a: (201, ANSWER, ""), s3=S3(), wait=0)
    with pytest.raises(C.ConnectError, match="already signs in to AWS another way"):
        C.save(connection, s)
    assert (folder / ID.MACHINE_CERT).read_bytes() == before


# ------------------------------------------------------------ what is saved

@needs_openssl
def test_save_writes_what_tw_s3_setup_writes(tmp_path):
    s, connection = connected(tmp_path)
    path, aws_config = tmp_path / "settings.toml", tmp_path / "aws" / "config"
    path.write_text(f'# mine\nstate_dir = "{tmp_path / "state"}"\n', encoding="utf-8")
    written = C.save(connection, s, path=path, aws_config=aws_config)
    folder = ID.folder_of(s)
    assert ID.config_arns(folder) == {"region": REGION, "trust_anchor_arn": connection.trust_anchor_arn,
                                      "profile_arn": connection.profile_arn, "role_arn": connection.role_arn}
    assert ID.config_is(folder, REGION, connection.trust_anchor_arn, connection.profile_arn, connection.role_arn)
    service = aws_config.read_text(encoding="utf-8")
    assert "[default]" in service and "credential_process" in service and connection.trust_anchor_arn in service
    saved = load_settings(path, environ={})
    assert saved.role_arn == connection.role_arn and saved.account_id == ACCOUNT
    assert saved.regions == (REGION,) and saved.default_region == REGION
    assert saved.kms_keys == {REGION: f"arn:aws:kms:{REGION}:{ACCOUNT}:alias/tidewater-buckets"}
    assert path.read_text(encoding="utf-8").startswith("# mine\n")
    assert written == {"sign_in": str(folder / ID.AWS_CONFIG), "settings": str(path),
                       "service_sign_in": str(aws_config), "lines": SAVE.lines(connection)}
    # The role's rules in the stack are the ones these saved settings ask setup for, as the setup file's role. Without
    # the file's own four statements it is what a later tw-s3 setup run would write, thing for thing.
    again = SETUP.role_policy(saved, setup_file=True)
    made = stack().resource("TidewaterRole")["Policies"][0]["PolicyDocument"]
    assert made == again
    plain = SETUP.role_policy(saved)
    extra = [st for st in made["Statement"] if st not in plain["Statement"]]
    assert [st["Sid"] for st in extra] == ["FindOwnerDirectory", "ReadOwnerDirectory", "ReadGroupMembers",
                                           "RequestNumbersAnyBucket"]
    assert [st for st in made["Statement"] if st not in extra] == plain["Statement"]
    for text in (service, path.read_text(encoding="utf-8"), json.dumps(written)):
        assert "PRIVATE" not in text and "made-up" not in text


@needs_openssl
def test_save_keeps_regions_someone_picked(tmp_path):
    s, connection = connected(tmp_path)
    s = from_dict({"state_dir": s.state_dir, "regions": ["us-west-2", REGION, "eu-central-1"]})
    path = tmp_path / "settings.toml"
    path.write_text(f'state_dir = "{s.state_dir}"\nregions = ["us-west-2", "{REGION}", "eu-central-1"]\n', encoding="utf-8")
    written = C.save(connection, s, path=path)
    assert written["service_sign_in"] is None and written["settings"] == str(path)
    assert load_settings(path, environ={}).regions == (REGION, "us-west-2", "eu-central-1")


# ------------------------------------------------------------ the words

def test_the_open_code_says_agree_not_the_other_word():
    for path in sorted((Path(C.__file__).parent).glob("*.py")) + [Path(__file__)]:
        text = path.read_text(encoding="utf-8").lower()
        assert "appro" + "ve" not in text and "appro" + "val" not in text, path.name
    assert ("appro" + "v") not in C.template().lower()


def test_nothing_private_or_secret_is_in_the_template():
    text = C.template()
    assert not re.search(r"[0-9]{12}", text) and "AKIA" not in text and "ASIA" not in text
    assert "192." + "168." not in text and "@" not in text.replace("${", "")


def test_a_setup_file_without_a_good_return_key_is_refused():
    """The console's return key is written into the stack; a missing or odd one would make a link back nobody keeps."""
    for key in ("", "short", "x" * 65, "has space in it 0123456789", "a/b" * 10, 7):
        with pytest.raises(C.ConnectError, match="link back to Tidewater"):
            C.setup_file(REGION, ADDRESS, CERT, key=key)
