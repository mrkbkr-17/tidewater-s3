"""AWS outside its standard regions (AWS China, GovCloud, the European Sovereign Cloud, the isolated regions), and regions
newer than the tool knows: a region, an ARN or a sign-in of another partition is said as that, before AWS is asked, and
the rest is read; a new standard region works without a release. Offline, on the stand-in AWS.
"""

import io
import json

import pytest

from tidewater_s3 import partitions as P
from tidewater_s3 import prices as PRICES
from tidewater_s3 import trouble as TR
from tidewater_s3.account_guard import WrongAccount, signed_in
from tidewater_s3.aws import AwsAccess
from tidewater_s3.cli import EXIT_DIFFERS, main
from tidewater_s3.events import target_parts
from tidewater_s3.recipe import PlanRefused, region_short
from tidewater_s3.region_off import DEFAULT_ON, is_off, opt_in
from tidewater_s3.sample import SampleError
from tidewater_s3.settings import Settings, SettingsError, from_dict, region_problem

from test_change_coverage import no_aws  # noqa: F401
from test_regions_page_coverage import NOW, PERSON, plain, regions_page, rows, sample, tool  # noqa: F401

APART = "which AWS keeps apart from its standard regions, with accounts and sign-ins of its own"
OUTSIDE = {"cn-north-1": "AWS China", "cn-northwest-1": "AWS China", "us-gov-west-1": "AWS GovCloud (US)",
           "us-gov-east-1": "AWS GovCloud (US)", "eusc-de-east-1": "the AWS European Sovereign Cloud",
           "us-iso-east-1": "an isolated AWS cloud", "us-isob-east-1": "an isolated AWS cloud",
           "eu-isoe-west-1": "an isolated AWS cloud", "us-isof-south-1": "an isolated AWS cloud"}
NEWER = "ap-southeast-9"      # no such region today: one AWS could add after this release
NEW = ["new", "--name", "tw-new-example", "--owner", "ci", "--project", "lstest", "--environment", "dev",
       "--sensitivity", "internal"]


def region_says(region):
    return f"{region} is in {OUTSIDE[region]}, {APART}. tw-s3 works in the standard regions only: use one of those, like us-east-1"


def cli(argv, aws):
    out, err = io.StringIO(), io.StringIO()
    code = main(argv, aws=aws, out=out, err=err, inp=io.StringIO(""))
    return code, out.getvalue(), err.getvalue()


def move(sample, region):
    """The sample's Ireland buckets, now in this region."""
    moved = sorted(n for n, b in sample.aws.world.buckets.items() if b["region"] == "eu-west-1")
    for name in moved:
        sample.aws.world.buckets[name]["region"] = region
    assert len(moved) > 1
    return moved


# ------------------------------------------------------------ which partition

@pytest.mark.parametrize("region", sorted(OUTSIDE))
def test_a_region_outside_the_standard_ones_is_named_as_that(region):
    assert P.partition_name(P.region_partition(region)) == OUTSIDE[region]
    assert P.region_refusal(region) == region_says(region)
    assert region_problem(region) == f"'{region}'" + region_says(region).removeprefix(region)
    assert not opt_in(region), "not a region to turn on"


def test_every_standard_region_and_one_nobody_knows_yet_is_standard():
    import boto3
    known = set(boto3.session.Session().get_available_regions("s3"))
    assert len(known) > 25 and DEFAULT_ON <= known
    for region in (*known, NEWER, "zz-central-1", "mx-central-1"):
        assert P.region_partition(region) == "aws" and P.region_refusal(region) is None, region
    for partition in ("aws-cn", "aws-us-gov", "aws-eusc", "aws-iso", "aws-iso-b"):
        for region in boto3.session.Session().get_available_regions("s3", partition_name=partition):
            assert P.region_partition(region) not in ("", "aws"), region
    for no_region in ("", "*", "EU", None, 5, "us-east", "US-EAST-1", " cn-north-1"):
        assert P.region_partition(no_region) == "" and P.region_refusal(no_region) is None, no_region


@pytest.mark.parametrize("arn, name", [
    ("arn:aws-cn:iam::111122223333:role/reports", "AWS China"),
    ("arn:aws-us-gov:kms:us-gov-west-1:111122223333:key/0000", "AWS GovCloud (US)"),
    ("arn:aws-eusc:sqs:eusc-de-east-1:111122223333:incoming", "the AWS European Sovereign Cloud"),
    ("arn:aws-iso:iam::111122223333:root", "an isolated AWS cloud"),
    ("arn:aws-iso-b:iam::111122223333:root", "an isolated AWS cloud"),
    ("arn:aws-later:iam::111122223333:root", "another part of AWS (aws-later)")])
def test_an_arn_outside_the_standard_regions_is_named_as_that(arn, name):
    start = arn.split(":")[1]
    assert P.arn_refusal(arn) == (f"an ARN that starts arn:{start}: is in {name}, {APART}. tw-s3 works in the standard "
                                "regions only: use an ARN that starts arn:aws:")
    assert f"for an account in {name}, " in P.sign_in_refusal(arn)


def test_a_standard_arn_and_other_text_have_no_such_words():
    for text in ("arn:aws:iam::111122223333:role/reports", "arn:aws:s3:::bucket", "", None, 7, "aws-cn", "111122223333",
                 "person:arn:aws-cn:x", "arn:awscn:iam::1:root"):
        assert P.arn_refusal(text) is None and P.sign_in_refusal(text) is None, text


# ------------------------------------------------------------ the settings

@pytest.mark.parametrize("region", ["cn-north-1", "us-gov-west-1", "eusc-de-east-1", "us-iso-east-1"])
@pytest.mark.parametrize("key", ["regions", "kms_keys", "access_log_buckets", "identity_center_region"])
def test_the_settings_say_why_such_a_region_is_refused(region, key):
    value = {"regions": ["us-east-1", region], "kms_keys": {region: f"arn:aws:kms:{region}:111122223333:key/a"},
             "access_log_buckets": {region: "logs-example"}, "identity_center_region": region}[key]
    with pytest.raises(SettingsError) as refused:
        from_dict({key: value}, Settings())
    assert str(refused.value) == f"{key}: '{region}'" + region_says(region).removeprefix(region)


@pytest.mark.parametrize("key, value", [
    ("role_arn", "arn:aws-cn:iam::111122223333:role/tidewater-buckets"),
    ("role_trusted", ["arn:aws:iam::111122223333:root", "arn:aws-us-gov:iam::111122223333:root"]),
    ("org_role_arn", "arn:aws-us-gov:iam::111122223333:role/org"),
    ("org_trusted", ["arn:aws-cn:iam::111122223333:role/home"]),
    ("kms_keys", {"us-east-1": "arn:aws-cn:kms:us-east-1:111122223333:key/a"}),
    ("backup_role_arn", "arn:aws-iso:iam::111122223333:role/backup"),
    ("replication_role_arn", "arn:aws-eusc:iam::111122223333:role/copy")])
def test_the_settings_say_why_such_an_arn_is_refused(key, value):
    with pytest.raises(SettingsError) as refused:
        from_dict({key: value}, Settings())
    words = str(refused.value)
    assert words.startswith(f"{key}: an ARN that starts arn:aws-") and APART in words
    assert words.endswith("use an ARN that starts arn:aws:")


def test_a_mistyped_region_keeps_its_own_words():
    assert region_problem("us-eest-1") == "'us-eest-1' is not an AWS region name (no region is called 'eest'); did you mean us-east-1 or us-west-1?"
    assert region_problem("US_EAST_1") == "'US_EAST_1' is not the name of a standard AWS region, like us-east-1; did you mean us-east-1?"
    assert region_problem(NEWER) is None and region_problem("us-east-1") is None


# ------------------------------------------------------------ commands and forms, before AWS is asked

class Unasked:
    """An AWS that fails the test when anything is asked of it."""

    def __getattr__(self, name):
        raise AssertionError(f"AWS was asked ({name})")


@pytest.mark.parametrize("region", ["cn-north-1", "us-gov-west-1", "eusc-de-east-1", "us-isob-east-1"])
def test_a_new_bucket_there_is_refused_in_plain_words(sample, region):
    for more in ([], ["--apply"], ["--json"]):
        code, out, err = cli([*NEW, "--region", region, *more], sample.aws)
        assert code != 0 and region_says(region) in out + err, (out, err)
        assert "is not an AWS region name" not in out + err and "Pick a region in service" not in out + err
    assert "tw-new-example" not in sample.aws.world.buckets


@pytest.mark.parametrize("region", ["cn-north-1", "us-gov-east-1"])
def test_a_check_of_such_a_region_is_refused_before_aws_is_asked(sample, region):
    code, out, err = cli(["check", "--region", region], Unasked())
    assert code != 0 and err.strip() == f"Refused: region: {region_says(region)}"
    code, out, err = cli(["check", "--region", "nowhere"], Unasked())
    assert "'nowhere' is not an AWS region name, like us-east-1" in err


def test_a_grant_to_someone_outside_the_standard_regions_says_so(sample):
    bucket = sorted(n for n, b in sample.aws.world.buckets.items() if b["region"] == "us-east-1" and "prod" in n)[0]
    code, out, err = cli(["grant", bucket, "arn:aws-cn:iam::111122223333:role/reports", "read"], sample.aws)
    assert code != 0 and err.strip() == "Refused: principal: " + P.arn_refusal("arn:aws-cn:iam::1:root"), err
    code, out, err = cli(["grant", bucket, "arn:aws:iam::111122223333:nothing/reports", "read"], sample.aws)
    assert "use a role or user ARN or an account number" in err


def test_a_notification_target_outside_the_standard_regions_says_so():
    with pytest.raises(PlanRefused) as refused:
        target_parts("arn:aws-us-gov:sqs:us-gov-west-1:111122223333:incoming")
    assert refused.value.problems == {"target": P.arn_refusal("arn:aws-us-gov:sqs:us-gov-west-1:111122223333:incoming")}
    assert target_parts("arn:aws:sqs:us-east-1:111122223333:incoming")[0] == "sqs"
    with pytest.raises(PlanRefused) as refused:
        target_parts("arn:aws:sqs:cn-north-1:111122223333:incoming")
    assert "use an SQS, SNS, Lambda or default EventBridge rule ARN" in refused.value.problems["target"]


def test_the_new_bucket_form_refuses_such_a_region(sample):
    from test_bucket_name_taken import form_fields
    t = tool(sample)
    body = {"type": "s3_bucket", "action": "create", "fields": form_fields(t, name="tw-new-example", region="cn-north-1")}
    with pytest.raises(PlanRefused) as refused:
        t.plan(body, PERSON)
    assert refused.value.problems == {"region": region_says("cn-north-1")}


# ------------------------------------------------------------ the sign-in itself

class Caller:
    """A sign-in that AWS names with this ARN. asked: the services a client was made for."""

    def __init__(self, arn):
        self.arn, self.asked = arn, []

    def client(self, service, **kwargs):
        self.asked.append(service)
        assert service == "sts", f"{service} was asked"
        arn = self.arn

        class Sts:
            def get_caller_identity(self):
                return {"Account": "111122223333", "Arn": arn, "UserId": "made-up"}
        return Sts()


@pytest.mark.parametrize("arn, name", [
    ("arn:aws-cn:iam::111122223333:user/sam", "AWS China"),
    ("arn:aws-us-gov:sts::111122223333:assumed-role/admin/sam", "AWS GovCloud (US)"),
    ("arn:aws-eusc:sts::111122223333:assumed-role/admin/sam", "the AWS European Sovereign Cloud"),
    ("arn:aws-iso:iam::111122223333:user/sam", "an isolated AWS cloud")])
def test_a_sign_in_outside_the_standard_regions_is_refused_before_anything_is_read(arn, name):
    caller = Caller(arn)
    aws = AwsAccess(session_factory=lambda: caller)
    with pytest.raises(WrongAccount) as refused:
        signed_in(aws, Settings())
    assert refused.value.words == (
        f"this sign-in is for an account in {name}, {APART}. tw-s3 works in the standard regions only. Nothing was read "
        "or changed. Use the profile of an account in the standard regions (--profile NAME)")
    for command in (["check"], ["check", "--json"], [*NEW], ["who", "crm-prod-use1-k3x9"]):
        code, out, err = cli(command, aws)
        said = out + err
        assert code != 0 and f"this sign-in is for an account in {name}" in said, (command, said)
        assert "Sign in again" not in said and "arn:" not in said and "111122223333" not in said
    assert set(caller.asked) == {"sts"}, "only who is signed in was asked"


def test_a_standard_sign_in_goes_on_as_before():
    caller = Caller("arn:aws:sts::111122223333:assumed-role/admin/sam")
    aws = AwsAccess(session_factory=lambda: caller)
    assert signed_in(aws, Settings()) == "111122223333" and aws.caller_arn == caller.arn
    assert signed_in(AwsAccess(session_factory=lambda: Caller(None)), Settings()) == "111122223333"


def test_a_stand_in_without_an_arn_goes_on_as_before(sample):
    assert signed_in(sample.aws, sample.settings) == sample.aws.world.account


# ------------------------------------------------------------ buckets there are named, and the rest is read

@pytest.mark.parametrize("region", ["cn-north-1", "us-gov-west-1"])
def test_the_check_names_such_buckets_and_reads_the_rest(sample, region):
    moved = move(sample, region)
    code, out, err = cli(["check"], sample.aws)
    assert code == EXIT_DIFFERS and err == ""
    there = [ln for ln in out.splitlines() if f"({region})" in ln]
    assert there and all(region_says(region) in ln and "unreadable" in ln for ln in there), out
    assert "is not an AWS region name" not in out
    assert out.count("(us-east-1): ok") >= 5, "the other regions are read"
    found = json.loads(cli(["check", "--json"], sample.aws)[1])
    assert {b["region"] for b in found["buckets"]} == {"us-east-1", region}
    code, out, err = cli(["change", moved[0], "--old-version-days", "3"], sample.aws)
    assert code != 0 and err.strip() == f"Refused: region: {region_says(region)}"


# ------------------------------------------------------------ a region newer than the tool knows

def test_a_region_newer_than_the_tool_is_read_like_any_other(sample, monkeypatch):
    import tidewater_s3.cli as CLI
    assert not PRICES.known_region(NEWER) and region_short(NEWER) == "apse9"
    moved = move(sample, NEWER)
    settings = from_dict({"regions": ["us-east-1", NEWER]}, sample.settings)
    monkeypatch.setattr(CLI.LAST_GOOD, "load", lambda path=None, **k: (settings, "", []))
    code, out, err = cli(["check"], sample.aws)
    assert err == "" and f"models-prod-euw1-t8n5 ({NEWER}): ok. As the recipe says." in out, out
    # All but the log bucket, as before. Each bucket's own line is counted: the line of the bucket in us-east-1 that copies
    # to one of the moved ones names the new region too (the rule's key stayed in Ireland), and rightly so.
    assert sum(ln.split()[1:2] == [f"({NEWER}):"] for ln in out.splitlines()) == len(moved) - 1
    assert f"than the destination ({NEWER})" in out
    code, out, err = cli(["check", "--region", NEWER, "--json"], sample.aws)
    assert {b["region"] for b in json.loads(out)["buckets"]} == {NEWER}
    code, out, err = cli(["regions"], sample.aws)
    assert code == 0 and f"\n{NEWER}\n" in out
    code, out, err = cli([*NEW, "--region", NEWER], sample.aws)
    assert code == 0 and f"New bucket: tw-new-example (region {NEWER})" in out, (out, err)
    code, out, err = cli(["who", moved[0]], sample.aws)
    assert code == 0 and f"({NEWER})" in out
    page = regions_page(sample, **plain(regions=["us-east-1", NEWER]))
    assert rows(page)[NEWER]["title"] == NEWER


def test_any_region_in_the_settings_takes_a_newer_one_and_no_other_partition():
    s = from_dict({"regions": ["us-east-1", "*"]}, Settings())
    assert s.allows_region(NEWER) and s.allows_region("mx-central-1")
    for region in OUTSIDE:
        assert not s.allows_region(region), region


def test_a_newer_region_that_is_off_is_said_as_an_opt_in_region():
    assert opt_in(NEWER) and is_off("InvalidToken", NEWER)
    assert TR.code_words("InvalidToken", NEWER).startswith(f"The region {NEWER} looks turned off for this account.")
    assert TR.region_off(SampleError("InvalidClientTokenId"), NEWER) == NEWER
    for region in OUTSIDE:
        assert not is_off("InvalidToken", region), region
