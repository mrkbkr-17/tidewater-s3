"""Sample mode: the made-up files of a bucket say the region the sample made the bucket in, not always us-east-1.
Offline: sample mode only, no AWS."""

import io
import json
from datetime import datetime, timezone

import pytest

from tidewater_s3 import files as F
from tidewater_s3.cli import main
from tidewater_s3.sample import BUCKETS, Sample
from tidewater_s3.settings import Settings

EU = "models-prod-euw1-t8n5"         # a made-up bucket in eu-west-1
US = "crm-prod-use1-k3x9"            # a made-up bucket in us-east-1
ACCOUNT = "111122223333"
NOW = datetime(2026, 12, 22, tzinfo=timezone.utc)


def tw(*argv):
    out, err = io.StringIO(), io.StringIO()
    code = main([*argv, "--sample"], out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def test_the_sample_still_has_buckets_in_two_regions():
    assert {b["region"] for b in BUCKETS} == {"us-east-1", "eu-west-1"}


@pytest.mark.parametrize("command", [("files",), ("uploads",), ("versions", "notes/plan.md"), ("old-versions",)])
@pytest.mark.parametrize("bucket, region", [(EU, "eu-west-1"), (US, "us-east-1")])
def test_a_file_command_names_the_buckets_own_region(command, bucket, region):
    name, *rest = command
    code, out, err = tw(name, bucket, *rest, "--json")
    assert code == 0, err
    assert json.loads(out)["region"] == region


def test_every_made_up_bucket_answers_with_the_region_the_sample_made_it_in():
    sample = Sample(Settings())
    try:
        world = sample.aws.world
        assert len({b["region"] for b in world.buckets.values()}) > 1
        for name, bucket in world.buckets.items():
            code, out, err = tw("files", name, "--json")
            assert code == 0, (name, err)
            assert json.loads(out)["region"] == bucket["region"], name
    finally:
        sample.close()


def test_a_made_up_link_names_the_region_as_a_real_one_does():
    code, out, err = tw("link", EU, "README.txt", "--json")
    assert code == 0, err
    assert json.loads(out)["url"].startswith(f"https://{EU}.s3.eu-west-1.amazonaws.com/README.txt?example-link-made-up")
    code, out, err = tw("link", US, "README.txt", "--json")
    assert code == 0, err
    assert json.loads(out)["url"].startswith(f"https://{US}.s3.amazonaws.com/README.txt?example-link-made-up")


def test_the_stand_in_answers_head_bucket_with_the_region_it_was_given():
    files = F.SampleFiles([EU, US], NOW, regions={EU: "eu-west-1"})
    assert files.head_bucket(Bucket=EU) == {"BucketRegion": "eu-west-1"}
    assert files.head_bucket(Bucket=US) == {"BucketRegion": F.SAMPLE_REGION}     # not named: where it always was
    assert F.bucket_region(files, EU, ACCOUNT) == "eu-west-1"


def test_a_stand_in_given_no_regions_is_as_before():
    access = F.SampleFilesAccess(ACCOUNT, [EU], NOW)
    client = access.client("s3", access.home_region())
    assert access.home_region() == "us-east-1" and F.bucket_region(client, EU, ACCOUNT) == "us-east-1"
    assert client.presigned_get(EU, "a b.txt", 60, ACCOUNT, "v1") == (
        f"https://{EU}.s3.amazonaws.com/a%20b.txt?example-link-made-up&expires=60&versionId=v1")


def test_the_access_stand_in_passes_the_regions_on():
    access = F.SampleFilesAccess(ACCOUNT, [EU], NOW, regions={EU: "eu-west-1"})
    assert F.bucket_region(access.client("s3", access.home_region()), EU, ACCOUNT) == "eu-west-1"
