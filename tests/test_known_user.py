"""S3 added after another tool: the console hands its Connect AWS page the region the others use, and S3
leads there; what the person picks is taken, and AWS's own answer wins. S3's words speak of S3 only, as another tool on
the same computer may be connected already. The console and S3 together: tests/test_setup_steps_console.py.

Offline: the packaged computer of tests/test_setup_steps.py, AWS's documentation account, made-up data."""

from __future__ import annotations

import pytest
from test_connect import ACCOUNT, ADDRESS, KEY, VALUE_TEXT
from test_connect_routes import good, pc  # noqa: F401 - pc is a fixture

from tidewater_s3 import door as DOOR
from tidewater_s3 import identity as ID
from tidewater_s3 import nightly as N

needs_openssl = pytest.mark.skipif(not ID.shutil.which("openssl"), reason="needs the openssl command")


def value_in(region: str) -> str:
    """What AWS's Outputs tab gives for a stack made in that region."""
    parts = VALUE_TEXT.split(":")
    return ":".join([*parts[:3], region, *parts[4:]])


@needs_openssl
@pytest.mark.parametrize("region", ["eu-west-1", "ca-central-1", "eu-north-1"])
def test_every_way_to_aws_leads_to_the_region_given_and_none_to_the_shipped_one(pc, region):  # noqa: F811
    asked = {"region": region, "address": ADDRESS, "return_key": KEY}
    out = good(pc, "link", {**asked, "certificate": good(pc, "certificate")["certificate"]})
    assert out["upload"].startswith(f"https://{region}.console.aws.amazon.com/") and f"region={region}#" in out["upload"]
    assert out["parameters"]["BucketRegion"] == region
    text = good(pc, "file", asked)["text"]
    assert f'Default: "{region}"' in text and 'Default: "us-east-1"' not in text


@needs_openssl
def test_awss_own_answer_wins_over_the_region_asked_for(pc):  # noqa: F811
    good(pc, "file", {"region": "eu-west-1", "address": ADDRESS, "return_key": KEY})
    good(pc, "save", {"value": value_in("eu-west-2")})
    assert (pc.settings().account_id, pc.settings().default_region) == (ACCOUNT, "eu-west-2")
    now = good(pc, "where")             # what the console hands to the next tool
    assert (now["account"], now["region"]) == (ACCOUNT, "eu-west-2")


def test_not_connected_is_said_of_s3_not_of_the_computer_or_of_aws():
    for words in (N.NOT_SET_UP["title"], DOOR.NOT_CONNECTED, DOOR.WORDS):
        assert words.startswith("S3 ") and not words.startswith("S3 is off")
