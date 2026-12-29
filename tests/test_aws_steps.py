"""The pages with steps on AWS (aws_steps.py): the zone ID for a high-speed bucket, and turning off MFA delete. Made-up buckets
only; nothing reaches AWS. Every answer is also held to its schema file (conftest.py)."""

from __future__ import annotations

import json
import re
import shlex

import pytest
from test_mfa_delete_edges import NOW, bucket, mfa_on, no_aws, sample  # noqa: F401 - fixtures

from tidewater_s3 import aws_steps as STEPS
from tidewater_s3.mfa_delete import HOW
from tidewater_s3.protection import MFA_DELETE_DETAILS
from tidewater_s3.settings import Settings
from tidewater_s3.web import BucketsTool, S3Service, SignedPerson, openapi_doc

URL = re.compile(r"https://(?:[a-z0-9-]+\.)*console\.aws\.amazon\.com(?:[/?#][\x21-\x5b\x5d-\x7e]*)?")     # what the console opens
ADMIN, NO_ADMIN = SignedPerson("a", "A", (), "admin"), SignedPerson("e", "E", (), "")


def tool_of(sm):
    return BucketsTool(sm.settings, sm.aws, sm.state, clock=lambda: NOW.timestamp())


def get(sm, path):
    svc = S3Service(tool_of(sm), open=True, tool_id=sm.settings.plugin_id, openapi_doc=openapi_doc())
    return svc.handle("GET", path, {}, b"")


def sound(page):
    """The format's own test: the account, a button to AWS inside a step, and facts that say the same."""
    doc = page["aws_steps"]
    assert doc["version"] == 1 and doc["account"] == "managed" and all(s["title"] for s in doc["steps"])
    urls = [s["button"]["url"] for s in doc["steps"] if "button" in s]
    assert urls and all(URL.fullmatch(u) for u in urls)
    said = json.dumps(page["facts"], ensure_ascii=False)
    assert all(s["title"] in said for s in doc["steps"]) and all(u in said for u in urls) and "`" not in said
    assert not re.search(r"[0-9]{12}", doc["prompt"])
    return doc


def test_the_zone_page_opens_the_region_of_the_form(sample):  # noqa: F811
    status, page = get(sample, "/v1/pages/zone-id?region=us-east-1")
    assert status == 200 and page["title"] == "Find the zone ID in AWS"
    steps = sound(page)["steps"]
    assert steps[0]["line"] == "The button opens the bucket's region, US East (N. Virginia)."
    assert steps[0]["button"]["url"] == "https://us-east-1.console.aws.amazon.com/ec2/home?region=us-east-1#Home:"
    assert steps[2]["line"] == ("High-speed buckets work in `use1-az4`, `use1-az5` and `use1-az6`. A name like `us-east-1a` "
                                "isn't the ID.")
    other = next(r for r in sample.settings.regions if r not in ("us-east-1", "*"))
    assert f"region={other}#" in get(sample, f"/v1/pages/zone-id?region={other}")[1]["aws_steps"]["steps"][0]["button"]["url"]
    assert get(sample, "/v1/pages/zone-id")[0] == 200
    for wrong in ("nowhere", "us-east-1.example.com%2F", "ap-east-1"):
        assert get(sample, f"/v1/pages/zone-id?region={wrong}")[0] in (400, 404)


def test_any_region_takes_a_region_of_standard_aws_only():
    s = Settings(regions=("us-east-1", "*"))
    assert "High-speed" not in STEPS.zone_page(s, "eu-south-2")["aws_steps"]["steps"][2]["line"]
    assert STEPS.zone_page(s, "cn-north-1") is None and STEPS.zone_page(s, "*") is None


def test_turning_off_mfa_delete(sample):  # noqa: F811
    name, number = bucket(sample, "chen-li"), sample.aws.account_id()
    address = f"/v1/pages/buckets/{name}/mfa-delete"
    assert get(sample, address)[1]["title"] == name                  # off: the bucket's page, without the link
    assert address not in json.dumps(get(sample, f"/v1/pages/buckets/{name}")[1])
    mfa_on(sample, name)
    assert address in [x.get("open") for x in get(sample, f"/v1/pages/buckets/{name}")[1]["links"]]
    page = get(sample, address)[1]
    doc = sound(page)
    assert doc["number"] == number and doc["account_line"].startswith("Sign in as the root user.")
    assert all(s["button"]["direct"] for s in doc["steps"] if "button" in s)
    command = doc["steps"][2]["copy"][0]["text"]
    assert command == (f"aws s3api put-bucket-versioning --bucket {name} --versioning-configuration Status=Enabled,MFADelete=Disabled "
                       f"--mfa 'arn:aws:iam::{number}:mfa/root-account-mfa-device 123456'")
    assert len(shlex.split(command)) == 9 and {"label": "Command", "value": command, "copy": True} in page["facts"]
    check = doc["steps"][-1]["check"]
    assert "said" not in check
    again = get(sample, check["open"])[1]
    assert again["aws_steps"]["steps"][-1]["check"]["said"] == "Not there yet. AWS can take a minute."
    sample.aws.world.buckets[name]["config"]["versioning"] = {"Status": "Enabled"}
    done = get(sample, check["open"])[1]
    assert done["title"] == name and "aws_steps" not in done


def test_a_paused_bucket_stays_paused(sample):  # noqa: F811
    name = bucket(sample, "chen-li")
    mfa_on(sample, name, status="Suspended")
    assert "Status=Suspended,MFADelete=Disabled" in json.dumps(get(sample, f"/v1/pages/buckets/{name}/mfa-delete")[1])


def test_only_an_admin_is_told_the_account_number(sample):  # noqa: F811
    name, number = bucket(sample, "chen-li"), sample.aws.account_id()
    mfa_on(sample, name)
    for key in ("zone-id", f"buckets/{name}/mfa-delete"):
        assert number in json.dumps(tool_of(sample).page(key, {}, ADMIN))
        assert number not in json.dumps(tool_of(sample).page(key, {}, NO_ADMIN))
    line = tool_of(sample).page(f"buckets/{name}/mfa-delete", {}, NO_ADMIN)["aws_steps"]["steps"][2]
    assert "ACCOUNT_NUMBER" in line["line"] and "::ACCOUNT_NUMBER:mfa/" in line["copy"][0]["text"]


def test_a_bucket_of_another_account_has_the_steps_as_facts_only():
    page = STEPS.mfa_page(Settings(), "example-reports-a7f3", "us-east-1", {"versioning": "Enabled"}, number="444455556666", label="team b")
    assert "aws_steps" not in page and page["facts"][0] == {"label": "Account", "value": "team b"}
    assert STEPS.mfa_address("example-reports-a7f3", "team b", check=True).endswith("/mfa-delete?check=1&account=team%20b")


@pytest.mark.parametrize("words", [HOW, MFA_DELETE_DETAILS])
def test_nothing_says_the_aws_console_can_turn_it_off(words):
    assert "Properties" not in words and "the AWS console can't" in words and "command" in words
