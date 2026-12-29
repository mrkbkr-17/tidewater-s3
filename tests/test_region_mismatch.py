"""A bucket in another region than the sign-in's and the settings' first one: found and used in its own region, or
refused in plain words.

Moto answers for every bucket in every region, so here it is made as strict as S3 (strict_regions): a request sent to,
or signed for, another region than the bucket's gets S3's own redirect or refusal. Run with Moto in the extra CI run
(TW_S3_TEST_MOTO=1), as test_s3_round_trip.py; the last tests need no Moto.
"""

import io
import json
import os
import re
from types import SimpleNamespace
from urllib.parse import urlsplit

import boto3
import pytest
from tidewater_toolkit.testing import ACCOUNT

from tidewater_s3 import files as F
from tidewater_s3.cli import main
from tidewater_s3.settings import Settings

from test_s3_round_trip import backend  # noqa: F401  (blocks the network; Moto when asked for)

moto_only = pytest.mark.skipif(os.environ.get("TW_S3_TEST_MOTO") != "1", reason="runs with Moto (TW_S3_TEST_MOTO=1)")
BUCKET = "tw-elsewhere-example"
OPT_IN = {"me-south-1", "af-south-1"}     # off until an account turns them on; S3 refuses them in its own way
# (the sign-in's and the settings' region, the bucket's region)
PAIRS = [("us-east-1", "eu-west-1"), ("eu-west-1", "us-east-1"), ("eu-west-1", "ap-south-1"),
         ("us-east-1", "me-south-1")]


def where(request):
    """The region a request goes to, the one it is signed for, and its bucket ("" for a call on the account)."""
    url = urlsplit(request.url)
    host = re.fullmatch(r"(?:(?P<bucket>.+)\.)?s3(?:[.-](?P<region>[a-z]{2}-[a-z]+-\d))?\.amazonaws\.com", url.hostname)
    if host is None:
        return None
    auth = request.headers.get("Authorization", "")
    auth = auth.decode() if isinstance(auth, bytes) else auth
    signed = re.search(r"Credential=[^/]+/\d+/([a-z0-9-]+)/s3/", auth)
    bucket = host["bucket"] or url.path.lstrip("/").split("/")[0]
    region = host["region"] or "us-east-1"
    return region, signed.group(1) if signed else region, bucket


def s3_refusal(method, query, to, signed, home):
    """What S3 answers when a bucket's request reaches another region, or None when it is the right one."""
    if to == signed == home:
        return None
    if "location" in query and to == signed == "us-east-1" and home not in OPT_IN:
        return None       # us-east-1 tells where any bucket is, save in an opt-in region
    headers = {"x-amz-bucket-region": home, "content-type": "application/xml"}
    if method == "HEAD":
        return (400 if home in OPT_IN else 301), headers, ""
    if to in OPT_IN or home in OPT_IN:
        status, code, extra = 400, "IllegalLocationConstraintException", ""
        headers.pop("x-amz-bucket-region")
    elif signed != home and to == home:
        status, code, extra = 400, "AuthorizationHeaderMalformed", f"<Region>{home}</Region>"
    else:
        status, code, extra = 301, "PermanentRedirect", ""
    return status, headers, f"<Error><Code>{code}</Code><Message>wrong region</Message>{extra}</Error>"


@pytest.fixture
def strict_regions(backend, monkeypatch):
    """Moto, refusing as S3 does. .wrong and .right: the bucket requests refused for their region, and the others."""
    from moto.core.botocore_stubber import BotocoreStubber
    from moto.s3.models import s3_backends
    seen = SimpleNamespace(wrong=[], right=[])
    real = BotocoreStubber.process_request
    account = boto3.client("sts", region_name="us-east-1").get_caller_identity()["Account"]

    def answer(self, request):
        found = where(request)
        if found is not None and found[2]:
            to, signed, bucket = found
            held = s3_backends[account]["aws"].buckets.get(bucket)
            if held is not None:
                query = urlsplit(request.url).query
                refused = s3_refusal(request.method, query, to, signed, held.region_name)
                (seen.wrong if refused else seen.right).append((request.method, query, to, signed))
                if refused:
                    return refused
        return real(self, request)

    monkeypatch.setattr(BotocoreStubber, "process_request", answer)
    return seen


def make(region, name=BUCKET):
    client = boto3.client("s3", region_name=region)
    client.create_bucket(Bucket=name, **({} if region == "us-east-1" else
                                         {"CreateBucketConfiguration": {"LocationConstraint": region}}))
    return client


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    code = main([*argv, "--json"], out=out, err=err)
    return code, json.loads(out.getvalue() or "{}"), err.getvalue()


@pytest.fixture(params=PAIRS, ids=lambda p: f"{p[0]}-to-{p[1]}")
def pair(request, strict_regions, tmp_path, monkeypatch):
    """Signed in to one region, which is also the settings' only one; the bucket is in another."""
    home, there = request.param
    monkeypatch.setenv("AWS_DEFAULT_REGION", home)
    settings = tmp_path / "settings.toml"
    settings.write_text(f'regions = ["{home}"]\nstate_dir = "{tmp_path / "state"}"\n')
    monkeypatch.setenv("TW_S3_SETTINGS", str(settings))
    client = make(there)
    strict_regions.right.clear()
    return SimpleNamespace(home=home, there=there, client=client, seen=strict_regions)


def only_lookups_went_wrong(seen):
    """Only finding the region may reach the wrong one; nothing is read, listed or written there."""
    assert {(method, query) for method, query, *_ in seen.wrong} <= {("GET", "location"), ("HEAD", "")}
    seen.wrong.clear()


ADOPT = ["adopt", BUCKET, "--owner", "ci", "--project", "lstest", "--environment", "dev", "--sensitivity", "internal",
         "--retention", "365", "--apply", "--confirm", BUCKET]


# ------------------------------------------------------------ found and used

@moto_only
def test_files_are_put_listed_fetched_and_removed_in_the_buckets_region(pair, tmp_path):
    pair.client.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})   # rm needs it
    source = tmp_path / "a.txt"
    source.write_text("hello")
    for args in (["put", BUCKET, str(source), "in/a.txt"], ["files", BUCKET, "in"], ["files", BUCKET, "--versions"],
                 ["get", BUCKET, "in/a.txt", str(tmp_path / "b.txt")], ["link", BUCKET, "in/a.txt"],
                 ["rm", BUCKET, "in/a.txt", "--confirm", "in/a.txt"]):
        code, doc, err = run(*args)
        assert code == 0, (args, doc, err)
        if args[0] == "files":
            assert doc["region"] == pair.there and doc["count"] == 1
        if args[0] == "link":
            address = "s3" if pair.there == "us-east-1" else f"s3.{pair.there}"
            assert urlsplit(doc["url"]).hostname == f"{BUCKET}.{address}.amazonaws.com"
            assert f"%2F{pair.there}%2Fs3%2F" in doc["url"]
        assert pair.seen.wrong, "the first lookup starts from the sign-in's region"
        only_lookups_went_wrong(pair.seen)
    assert (tmp_path / "b.txt").read_text() == "hello"


@moto_only
def test_a_bucket_is_adopted_changed_checked_and_deleted_in_its_region(pair):
    for args in (ADOPT, ["change", BUCKET, "--old-version-days", "3", "--apply", "--confirm", BUCKET],
                 ["cors", BUCKET, "read", "https://app.example.com", "--apply"]):
        code, doc, err = run(*args)
        assert code == 0, (args, doc, err)
        assert doc["result"]["region"] == pair.there and doc["result"]["status"] == "done"
        only_lookups_went_wrong(pair.seen)
    for args in (["who", BUCKET], ["access", BUCKET], ["export", BUCKET], ["storage", BUCKET]):
        code, doc, err = run(*args)
        assert code == 0, (args, doc, err)
        only_lookups_went_wrong(pair.seen)
    assert pair.client.get_bucket_cors(Bucket=BUCKET)["CORSRules"]

    for regions, found in (([], 1), (["--region", pair.there], 1), (["--region", pair.home], 0)):
        code, doc, err = run("check", *regions)
        assert code == 0 and [b["region"] for b in doc["buckets"]] == [pair.there] * found, (doc, err)
        assert not doc["errors"]
        only_lookups_went_wrong(pair.seen)

    code, doc, err = run("delete", BUCKET, "--confirm", BUCKET)
    assert code == 0, (doc, err)
    only_lookups_went_wrong(pair.seen)
    assert BUCKET not in {b["Name"] for b in pair.client.list_buckets()["Buckets"]}


# ------------------------------------------------------------ refused plainly

@moto_only
def test_a_plan_for_a_bucket_made_again_elsewhere_is_refused(pair, tmp_path):
    assert run(*ADOPT)[0] == 0
    plan = tmp_path / "plan.json"
    code, doc, err = run("change", BUCKET, "--old-version-days", "3", "--plan-file", str(plan))
    assert code == 0, (doc, err)
    pair.client.delete_bucket(Bucket=BUCKET)
    make(pair.home)
    pair.seen.right.clear()
    code, doc, err = run("apply", str(plan), "--confirm", BUCKET)
    assert code != 0
    assert f"The bucket is in {pair.home}, not in {pair.there} as planned. Nothing was changed." in str(doc) + err
    assert all(method in ("GET", "HEAD") for method, *_ in pair.seen.right)


@moto_only
def test_a_target_in_the_settings_region_is_refused_for_a_bucket_elsewhere(pair):
    assert run(*ADOPT)[0] == 0
    code, doc, _ = run("notify", BUCKET, "created", f"arn:aws:sqs:{pair.home}:{ACCOUNT}:incoming")
    assert code != 0 and "in the bucket region" in doc["problems"]["target"]


@moto_only
def test_a_region_s3_does_not_name_is_refused_in_plain_words(pair, monkeypatch):
    """No answer names the region (a bare 400 to HeadBucket, as S3 also gives a run-out sign-in): nothing is guessed."""
    monkeypatch.setitem(globals(), "s3_refusal", lambda method, *a: (400, {}, "") if method == "HEAD" else (
        301, {"content-type": "application/xml"}, "<Error><Code>PermanentRedirect</Code><Message>m</Message></Error>"))
    pair.seen.wrong.clear()
    for args, words in ((["who", BUCKET], "S3 could not use that endpoint. Check the bucket's region and try again."),
                        (ADOPT, "S3 could not use that endpoint. Check the bucket's region and try again."),
                        (["files", BUCKET], "S3 refused this without saying why.")):
        code, doc, err = run(*args)
        assert code == 1 and doc["error"] == "aws", (doc, err)
        assert words in doc["message"]
        assert "Nothing was changed." in doc["message"]
        only_lookups_went_wrong(pair.seen)


# ------------------------------------------------------------ share links and S3-compatible providers (no Moto)

@pytest.mark.parametrize("region, bucket, address", [
    ("us-east-1", BUCKET, f"https://{BUCKET}.s3.amazonaws.com/a.txt"),
    ("eu-west-1", BUCKET, f"https://{BUCKET}.s3.eu-west-1.amazonaws.com/a.txt"),
    ("me-south-1", BUCKET, f"https://{BUCKET}.s3.me-south-1.amazonaws.com/a.txt"),
    ("me-south-1", "tw.dotted.example", "https://s3.me-south-1.amazonaws.com/tw.dotted.example/a.txt"),
])
def test_a_share_link_goes_to_the_buckets_region(region, bucket, address):
    session = boto3.Session(aws_access_key_id="made-up", aws_secret_access_key="made-up", region_name="eu-west-1")
    client = F.FilesAccess(None, Settings(), session=session).client("s3", region)
    assert client.presigned_get(bucket, "a.txt", 3600, ACCOUNT).split("?")[0] == address
