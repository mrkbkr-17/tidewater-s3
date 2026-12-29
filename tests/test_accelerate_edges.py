"""Transfer acceleration on, off, suspended or not available (a name with dots, a directory bucket, a partition without it):
the bucket page, the adopt plan and downloads say it plainly, and tw-s3 never sends anything to the accelerated address,
even when the AWS profile asks for it (s3 = use_accelerate_endpoint = true).

Offline: the stand-in AWS of sample mode refuses as S3 does; boto3 clients only sign links or are stubbed.
"""

from datetime import datetime, timezone

import boto3
import pytest
from botocore.config import Config
from tidewater_toolkit.testing import ACCOUNT

from tidewater_s3 import who_pays as W
from tidewater_s3.change import plan_adopt
from tidewater_s3.recipe import BucketRequest
from tidewater_s3.retries import NO_ACCELERATE, call_limits
from tidewater_s3.sample import FakeS3, SampleAws, SampleError, World
from tidewater_s3.settings import Settings

from test_files import access
from test_notifications_view import BUCKET, bucket  # noqa: F401  (bucket: a fixture, one managed bucket)
from test_page_api import get, service  # noqa: F401  (the fixture: the service over Moto or the sample account)
from test_s3_round_trip import backend  # noqa: F401  (the fixture: Moto, or the sample with no network)
from test_who_pays_view import FAST, Answers

REGION = "us-east-1"
PLAIN, DOTTED, DIRECTORY = "web-assets-k3x9", "web.assets.example", "fast-cache--use1-az4--x-s3"
USUAL = "never cost the extra"


def code(e) -> str:
    return e.value.response["Error"]["Code"]


class Never:
    """A client that must not be asked: no call is made when S3 cannot have acceleration for the bucket."""

    def __getattr__(self, name):
        raise AssertionError(f"called {name}")


class Refusing:
    def __init__(self, code):
        self.code = code

    def get_bucket_accelerate_configuration(self, **kw):
        raise SampleError(self.code)


# ------------------------------------------------------------------------------------------ what S3 can have

@pytest.mark.parametrize("name, region, words", [
    (DOTTED, REGION, "names without dots"),
    (DIRECTORY, REGION, "directory buckets do not have it"),
    (PLAIN, "us-gov-west-1", "AWS does not offer it in us-gov-west-1"),
    (PLAIN, "cn-north-1", "AWS does not offer it in cn-north-1"),
    (PLAIN, "us-isob-east-1", "AWS does not offer it in us-isob-east-1")])
def test_buckets_that_cannot_have_it_say_why_without_asking(name, region, words):
    assert words in W.cannot_accelerate(name, region)
    value, details = W.acceleration(Never(), name, ACCOUNT, region)
    assert value == "not available" and words in details and "works as usual" in details


@pytest.mark.parametrize("region", [REGION, "eu-west-1", "ap-southeast-2", "me-central-1", ""])
def test_a_plain_name_in_a_commercial_region_can_have_it(region):
    assert W.cannot_accelerate(PLAIN, region) == ""


@pytest.mark.parametrize("answer", ["NotImplemented", "MethodNotAllowed", "UnsupportedOperation", "InvalidRequest"])
def test_s3_saying_it_is_not_offered_reads_as_not_available(answer):
    value, details = W.acceleration(Refusing(answer), PLAIN, ACCOUNT, REGION)
    assert value == "not available" and answer not in details and "says it does not offer it for this bucket" in details


def test_a_refusal_for_another_reason_is_not_hidden():
    with pytest.raises(SampleError):
        W.acceleration(Refusing("AccessDenied"), PLAIN, ACCOUNT, REGION)


def test_on_says_the_tool_does_not_use_the_accelerated_address():
    value, details = W.acceleration(Answers({"Status": "Enabled"}), PLAIN, ACCOUNT, REGION)
    assert value == "on" and f"{PLAIN}.s3-accelerate.amazonaws.com" in details and USUAL in details
    value, details = W.acceleration(Answers({"Status": "Suspended"}), PLAIN, ACCOUNT, REGION)
    assert value == "off (suspended)" and USUAL not in details


# ------------------------------------------------------------------------------------------ the stand-in AWS

def world():
    w = World(ACCOUNT, lambda: datetime.now(timezone.utc))
    for name, region in ((PLAIN, REGION), (DOTTED, REGION), ("gov-files-k3x9", "us-gov-west-1"),
                         ("china-files-k3x9", "cn-north-1")):
        w.add(name, region)
    w.add(DIRECTORY, REGION)
    return w, FakeS3(w, REGION)


def test_the_stand_in_keeps_on_and_suspended_and_reads_never_set_as_empty():
    _, s3 = world()
    assert s3.get_bucket_accelerate_configuration(Bucket=PLAIN) == {}
    for status in ("Enabled", "Suspended"):
        s3.put_bucket_accelerate_configuration(Bucket=PLAIN, AccelerateConfiguration={"Status": status})
        assert s3.get_bucket_accelerate_configuration(Bucket=PLAIN, ExpectedBucketOwner=ACCOUNT) == {"Status": status}


def test_the_stand_in_refuses_as_s3_does():
    _, s3 = world()
    with pytest.raises(SampleError) as e:
        s3.put_bucket_accelerate_configuration(Bucket=DOTTED, AccelerateConfiguration={"Status": "Enabled"})
    assert code(e) == "InvalidRequest" and "periods" in str(e.value)
    assert s3.get_bucket_accelerate_configuration(Bucket=DOTTED) == {}
    for name in (DIRECTORY, "gov-files-k3x9", "china-files-k3x9"):
        for call in (lambda: s3.get_bucket_accelerate_configuration(Bucket=name),
                     lambda: s3.put_bucket_accelerate_configuration(Bucket=name, AccelerateConfiguration={"Status": "Enabled"})):
            with pytest.raises(SampleError) as e:
                call()
            assert code(e) == "NotImplemented"
    with pytest.raises(SampleError) as e:
        s3.put_bucket_accelerate_configuration(Bucket=PLAIN, AccelerateConfiguration={"Status": "On"})
    assert code(e) == "MalformedXML"
    with pytest.raises(SampleError) as e:
        s3.get_bucket_accelerate_configuration(Bucket=PLAIN, ExpectedBucketOwner="9" + ACCOUNT[1:])   # another account
    assert code(e) == "AccessDenied"


@pytest.mark.parametrize("name, region, value", [
    (PLAIN, REGION, "off"), (DOTTED, REGION, "not available"), (DIRECTORY, REGION, "not available"),
    ("gov-files-k3x9", "us-gov-west-1", "not available"), ("china-files-k3x9", "cn-north-1", "not available")])
def test_each_kind_of_bucket_reads_right_on_the_stand_in(name, region, value):
    _, s3 = world()
    assert W.acceleration(s3, name, ACCOUNT, region)[0] == value


def test_a_stand_in_bucket_whose_region_has_no_acceleration_reads_not_available_even_unnamed():
    _, s3 = world()     # the region not passed: S3's own answer says it
    value, details = W.acceleration(s3, "gov-files-k3x9", ACCOUNT)
    assert value == "not available" and "says it does not offer it for this bucket" in details


# ------------------------------------------------------------------------------------------ the bucket page

def test_the_bucket_page_says_the_tool_uses_the_usual_address(service, bucket):  # noqa: F811
    bucket.put_bucket_accelerate_configuration(Bucket=BUCKET, AccelerateConfiguration={"Status": "Enabled"})
    shown = {f["label"]: f for f in get(service, f"buckets/{BUCKET}", 200)["facts"]}[FAST]
    assert shown["value"] == "on" and USUAL in shown["details"]


# ------------------------------------------------------------------------------------------ the adopt plan

S = Settings(regions=(REGION,))
WANTED = BucketRequest("web", "assets", "dev", "internal", 90, REGION)


def adoptable(name, status=None):
    w = World(ACCOUNT, lambda: datetime.now(timezone.utc))
    aws = SampleAws(w)
    aws.sample = False
    aws.s3(REGION).create_bucket(Bucket=name)
    if status:      # set by hand in the console: the tool's role may not
        FakeS3(w, REGION).put_bucket_accelerate_configuration(Bucket=name, AccelerateConfiguration={"Status": status})
    return aws


def test_adopting_a_bucket_with_acceleration_on_says_it_is_left_as_it_is():
    notes = " ".join(plan_adopt(adoptable(PLAIN, "Enabled").s3, ACCOUNT, S, PLAIN, WANTED).notes)
    assert "Transfer acceleration is on and is left as it is" in notes and f"{PLAIN}.s3-accelerate.amazonaws.com" in notes
    assert USUAL in notes


@pytest.mark.parametrize("status", [None, "Suspended"])
def test_adopting_a_bucket_with_acceleration_off_says_nothing_of_it(status):
    notes = " ".join(plan_adopt(adoptable(PLAIN, status).s3, ACCOUNT, S, PLAIN, WANTED).notes)
    assert "acceleration" not in notes


def test_adopting_a_bucket_with_dots_asks_nothing_about_acceleration():
    aws = adoptable(DOTTED)
    asked = []
    s3 = aws.s3(REGION)
    real = s3.get_bucket_accelerate_configuration
    s3.get_bucket_accelerate_configuration = lambda **kw: asked.append(kw) or real(**kw)
    notes = " ".join(plan_adopt(aws.s3, ACCOUNT, S, DOTTED, WANTED).notes)
    assert "acceleration" not in notes and not asked


def test_a_role_that_may_not_read_it_does_not_stop_the_adopt_plan():
    aws = adoptable(PLAIN, "Enabled")

    def refused(**kw):
        raise SampleError("AccessDenied")
    aws.s3(REGION).get_bucket_accelerate_configuration = refused
    plan = plan_adopt(aws.s3, ACCOUNT, S, PLAIN, WANTED)
    assert plan.calls and "acceleration" not in " ".join(plan.notes)


def test_the_tool_still_never_changes_it():
    from tidewater_s3.aws import CHANGES
    assert "PutBucketAccelerateConfiguration" not in CHANGES


# ------------------------------------------------------------------ downloads and share links: never accelerated

@pytest.fixture
def accelerating_profile(tmp_path, monkeypatch):
    """An AWS profile whose s3 section turns the accelerated address on for every client, as some people set it."""
    config = tmp_path / "aws-config"
    config.write_text("[default]\nregion = us-east-1\ns3 =\n    use_accelerate_endpoint = true\n")
    monkeypatch.setenv("AWS_CONFIG_FILE", str(config))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "none"))
    for name in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    return config


def link(client, name):
    return client.generate_presigned_url("get_object", Params={"Bucket": name, "Key": "a b.csv"}, ExpiresIn=60).split("?")[0]


def test_the_profile_setting_would_send_to_the_accelerated_address_without_the_fix(accelerating_profile):
    raw = boto3.Session(aws_access_key_id="testing", aws_secret_access_key="testing").client(
        "s3", region_name="eu-west-1", config=Config(s3={"addressing_style": "virtual"}))
    assert link(raw, PLAIN).startswith(f"https://{PLAIN}.s3-accelerate.amazonaws.com/")
    with pytest.raises(Exception, match="cannot be used with S3 Accelerate"):
        link(raw, DOTTED)


@pytest.mark.parametrize("name, address", [
    (PLAIN, f"https://{PLAIN}.s3.eu-west-1.amazonaws.com/a%20b.csv"),
    (DOTTED, f"https://s3.eu-west-1.amazonaws.com/{DOTTED}/a%20b.csv")])
def test_files_clients_use_the_usual_address_whatever_the_profile_says(accelerating_profile, name, address):
    import tidewater_s3.files as F

    class Real:
        def client(self, service, region_name=None, config=None):
            return boto3.Session(aws_access_key_id="testing", aws_secret_access_key="testing").client(
                service, region_name=region_name, config=config)
    fa = F.FilesAccess("me", Settings(), session=Real())
    files = fa.client("s3", "eu-west-1")
    assert files.presigned_get(name, "a b.csv", 60, ACCOUNT).split("?")[0] == address


@pytest.mark.parametrize("name, address", [
    (PLAIN, f"https://{PLAIN}.s3.eu-west-1.amazonaws.com/"),
    (DOTTED, f"https://s3.eu-west-1.amazonaws.com/{DOTTED}")])
def test_the_roles_clients_use_the_usual_address_whatever_the_profile_says(accelerating_profile, name, address):
    raw = boto3.Session(aws_access_key_id="testing", aws_secret_access_key="testing").client(
        "s3", region_name="eu-west-1", config=call_limits())
    sent = []

    def stop(request, **kw):
        sent.append(request.url.split("?")[0])
        return type("Http", (), {"status_code": 200, "headers": {}, "content": b"", "raw": None})()
    raw.meta.events.register("before-send.s3.GetBucketVersioning", stop)
    try:
        raw.get_bucket_versioning(Bucket=name)
    except Exception:
        pass        # the made-up empty answer may not parse; only the address matters
    assert sent and sent[0].rstrip("/") == address.rstrip("/")


def test_call_limits_keeps_other_s3_settings_and_adds_no_acceleration():
    config = call_limits(s3={"addressing_style": "path"})
    assert config.s3 == {"addressing_style": "path", **NO_ACCELERATE}
    assert call_limits().s3 == NO_ACCELERATE


def test_a_download_from_a_bucket_with_dots_goes_through(tmp_path):
    files, stub, _ = access()
    body = b"made-up,data\n"
    from botocore.response import StreamingBody
    import io
    stub.add_response("get_object", {"Body": StreamingBody(io.BytesIO(body), len(body)), "ContentLength": len(body)},
                      {"Bucket": DOTTED, "Key": "a.csv", "ExpectedBucketOwner": ACCOUNT, "ChecksumMode": "ENABLED"})
    import tidewater_s3.files as F
    doc = F.get_file(files.client("s3", "us-east-1"), DOTTED, ACCOUNT, "a.csv", str(tmp_path / "a.csv"))
    assert doc["bytes"] == len(body) and (tmp_path / "a.csv").read_bytes() == body
    stub.assert_no_pending_responses()
