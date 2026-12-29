"""S3's part of the one setup file for all tools (src/tidewater_s3/connect/part.py): today's file with other logical names and
nothing else changed. Switched off: only a console with its setting on asks. Offline; nothing here was run in AWS."""
from __future__ import annotations

import json
import re

import pytest
from test_connect import ACCOUNT, ADDRESS, CERT, KEY, REGION, VALUE_TEXT, Stack
from test_setup_page import ASKED, good, pc, refused  # noqa: F401 (pc is the fixture)

from tidewater_s3 import connect as C
from tidewater_s3 import identity as ID
from tidewater_s3.connect import page as PAGE
from tidewater_s3.connect import part as PART
from tidewater_s3.connect import tpl as T

pytestmark = pytest.mark.skipif(not ID.shutil.which("openssl"), reason="needs the openssl command")


def names_back(value):
    """The part's text with today's names in it again: plain text work, not the code under test."""
    text = json.dumps(value)
    for old, new in PART.NAMES.items():
        text = re.sub(rf"\b{new}\b", old, text)
    return json.loads(text)


def test_with_the_names_put_back_it_is_todays_file():
    part, today = PART.part(CERT), T.document()
    assert names_back(part["resources"]) == today["Resources"]         # the role's name, trust and rules, the key, everything
    assert names_back(part["value"]) == today["Outputs"][T.CONNECTION]["Value"]
    [certificate] = names_back(part["parameters"]).values()
    assert certificate.pop("Default") == C.parameters(REGION, ADDRESS, CERT, key=KEY)["ComputerCertificate"]
    assert certificate == today["Parameters"]["ComputerCertificate"]
    # What the part leaves to the console, and nothing more: a new rule or parameter in today's file must be looked at here.
    assert set(today["Rules"]) == {"StackIsInTheBucketRegion"} and "Conditions" not in today
    assert set(today["Parameters"]) == {"BucketRegion", "TidewaterAddress", "ComputerCertificate", "ReturnKey"}


def test_every_name_is_s3s_own_and_every_reference_is_there():
    part = PART.part(CERT)
    assert (part["tool"], part["label"], part["conditions"], part["rules"]) == ("s3", "S3", {}, {})
    own = {*part["parameters"], *part["resources"]}
    assert all(re.fullmatch("S3[A-Za-z0-9]+", name) for name in own) and not own & set(PART.SHARED)
    text = json.dumps([part["resources"], part["value"]])
    used = {n.split(".")[0] for n in re.findall(r"\$\{([^}]+)\}", text)} | set(re.findall(r'"Ref": "([^"]+)"', text)) | set(
        re.findall(r'"Fn::GetAtt": \["([^"]+)"', text))
    assert {n for n in used if not n.startswith("AWS::")} - {"ComputerId", "Body"} <= own | set(PART.SHARED)
    assert [line.split(":")[0] for line in part["makes"]] == ["S3Role", "S3ThisComputer", "S3ThisComputerProfile", "S3BucketKey",
                                                              "S3BucketKeyAlias"]


def test_in_a_joint_stack_it_makes_todays_role_and_gives_todays_value():
    part = PART.part(CERT)
    shared = {"TidewaterRegion": REGION, "TidewaterAddress": ADDRESS, "ReturnKey": KEY}
    doc = {"Parameters": {**{n: {"Type": "String"} for n in shared}, **part["parameters"]}, "Resources": part["resources"],
           "Outputs": {"One": {"Value": part["value"]}}}
    joint, today = Stack(doc, shared), Stack(C.document(), C.parameters(REGION, ADDRESS, CERT, key=KEY))
    joint.attrs = {"S3" + name: value for name, value in today.attrs.items()}
    joint.names["S3BucketKey"] = today.names["BucketKey"]
    for old in today.doc["Resources"]:
        assert joint.resource(PART.NAMES[old]) == today.resource(old), old
    assert joint.output("One") == VALUE_TEXT and ACCOUNT in VALUE_TEXT


def test_a_name_it_does_not_know_is_an_error():
    for value in ({"Ref": "Other"}, {"Fn::Sub": "${Other.Arn}"}, {"Fn::GetAtt": ["Other", "Arn"]}, {"DependsOn": "Other"}):
        with pytest.raises(KeyError):
            PART.renamed(value)
    with pytest.raises(ValueError):
        PART.renamed({"Condition": "Other"})


def test_the_call_gives_the_same_part_each_time_and_leaves_todays_file(pc):  # noqa: F811
    file = good(pc, "file", ASKED)
    part = good(pc, "part", ASKED)
    assert part == PART.part(ID.ca_pem(ID.folder_of(pc.tool.s))) == good(pc, "part", {"level": PAGE.LEVEL})
    assert "PRIVATE" not in json.dumps(part) and good(pc, "file", ASKED) == file


@pytest.mark.parametrize("change, words", [({"level": "everything"}, PAGE.NO_LEVEL),
                                           ({"region": "cn-north-1"}, "That is not an AWS region Tidewater can connect.")])
def test_the_call_refuses_and_makes_no_certificate(pc, change, words):  # noqa: F811
    assert refused(pc, "part", {**ASKED, **change}) == (422, words)
    assert not ID.status(ID.folder_of(pc.tool.s))["exists"]
