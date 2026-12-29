"""Buckets in us-east-1 (S3 gives no region name for it), in Ireland under its old name EU, and in an opt-in region that
is off for the account: the right region is named and asked, and a region that is off is said in one plain line.

With Moto in the extra CI run (TW_S3_TEST_MOTO=1), made as strict about regions as S3 (test_region_mismatch.py) and with
some regions off; the other tests need no Moto.
"""

import io
import json
import re
from types import SimpleNamespace
from urllib.parse import urlsplit

import boto3
import pytest
from botocore.exceptions import ClientError

from tidewater_s3 import retries
from tidewater_s3 import trouble as TR
from tidewater_s3.cli import EXIT_DIFFERS, main
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.region_off import DEFAULT_ON, NOTED, is_off, opt_in, reached, region_off
from tidewater_s3.sample import SampleError

from test_region_mismatch import ADOPT, BUCKET, make, moto_only, run, strict_regions  # noqa: F401
from test_s3_round_trip import backend  # noqa: F401
from test_bucket_name_taken import form_fields
from test_change_coverage import no_aws  # noqa: F401
from test_regions_page_coverage import NOW, PERSON, doc, ent, err, kept, plain, regions_page, rows, sample, tool  # noqa: F401

OFF = "me-south-1"
OFF_WORDS = (f"The region {OFF} looks turned off for this account. AWS keeps some regions off until you turn them on. Do that in "
             "the AWS console (Account, AWS Regions). If it is on already, sign in again.")


# ------------------------------------------------------------ which regions, which answers

def test_the_opt_in_regions_are_those_not_on_for_every_account():
    known = set(boto3.session.Session().get_available_regions("s3"))
    assert DEFAULT_ON <= known
    assert all(opt_in(r) for r in known - DEFAULT_ON)
    for region in (*DEFAULT_ON, "cn-north-1", "us-gov-west-1", "us-iso-east-1", "EU", "", "*", None, 5, "me-south"):
        assert not opt_in(region), region


@pytest.mark.parametrize("code, region, off", [
    ("InvalidToken", OFF, True), ("InvalidAccessKeyId", OFF, True), ("InvalidClientTokenId", OFF, True),
    ("InvalidToken", "eu-west-1", False), ("InvalidToken", "", False), ("InvalidToken", None, False),
    ("AccessDenied", OFF, False), ("ExpiredToken", OFF, False), ("SlowDown", OFF, False), ("NoSuchBucket", OFF, False)])
def test_only_a_refused_sign_in_in_an_opt_in_region_is_a_region_off(code, region, off):
    assert is_off(code, region) is off
    assert (TR.code_words(code, region) == OFF_WORDS) is off
    e = ClientError({"Error": {"Code": code}, "ResponseMetadata": {NOTED: region}}, "GetBucketTagging")
    assert (TR.words(e) == OFF_WORDS) is off
    assert region_off(RuntimeError("no cause")) is None


def test_the_region_asked_for_is_used_when_the_answer_names_none():
    assert region_off(SampleError("InvalidToken")) is None
    assert region_off(SampleError("InvalidToken"), OFF) == OFF
    outer = RuntimeError("outer")
    outer.__cause__ = SampleError("InvalidToken")
    assert region_off(outer, OFF) == OFF


@pytest.mark.parametrize("url, region", [
    (f"https://{BUCKET}.s3.me-south-1.amazonaws.com/?tagging", OFF), ("https://s3.me-south-1.amazonaws.com/a.b/k", OFF),
    ("https://sts.me-south-1.amazonaws.com/", OFF), ("https://1.s3-control.eu-west-1.amazonaws.com/v20180820", "eu-west-1"),
    (f"https://{BUCKET}.s3.amazonaws.com/", ""), ("https://me-south-1.example.com/", ""), ("http://localhost:4566/", "")])
def test_a_refused_answer_keeps_the_region_it_came_from(url, region):
    client = retries.careful(boto3.client("s3", region_name="us-east-1", aws_access_key_id="made-up",
                                          aws_secret_access_key="made-up"))
    body = b"<Error><Code>InvalidToken</Code><Message>m</Message></Error>"
    answer = SimpleNamespace(status_code=400, headers={}, content=body, url=url)
    parsed = {"Error": {"Code": "InvalidToken"}, "ResponseMetadata": {}}
    client.meta.events.register("before-call", lambda **kw: (answer, parsed))
    with pytest.raises(ClientError) as caught:
        client.get_bucket_tagging(Bucket=BUCKET)
    assert reached(caught.value) == region


# ------------------------------------------------------------ the check and the pages, without Moto

class Elsewhere:
    """The sample account, with its Ireland buckets moved to an opt-in region that is off. asked: every call sent there."""

    def __init__(self, inner):
        self.inner, self.asked = inner, []
        self.moved = sorted(n for n, b in inner.world.buckets.items() if b["region"] == "eu-west-1")
        for name in self.moved:
            inner.world.buckets[name]["region"] = OFF

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def s3(self, region):
        return self.client("s3", region)

    def client(self, service, region):
        if region != OFF:
            return self.inner.client(service, region)
        asked = self.asked

        class Off:
            def __getattr__(self, name):
                def call(*a, **k):
                    asked.append((service, name))
                    raise SampleError("InvalidToken")
                return call
        return Off()


def cli(argv, aws):
    out, err_ = io.StringIO(), io.StringIO()
    code = main(argv, aws=aws, out=out, err=err_, inp=io.StringIO(""))
    return code, out.getvalue(), err_.getvalue()


def test_the_check_says_a_region_is_off_once_and_asks_it_once(sample):
    aws = Elsewhere(sample.aws)
    assert len(aws.moved) > 1, "more than one bucket there, or the test shows nothing"
    code, out, err_ = cli(["check"], aws)
    assert code == EXIT_DIFFERS and err_ == ""
    lines = [ln for ln in out.splitlines() if OFF in ln]
    assert len(lines) == 1 and lines[0].startswith(f"  {OFF_WORDS} Not checked there: "), out
    assert "could not check" not in out and "  Why" not in out
    assert "(us-east-1): ok" in out, "the other regions are read"
    assert [c for c in aws.asked if c[0] == "s3"] == [("s3", "get_bucket_tagging")]
    found = json.loads(cli(["check", "--json"], aws)[1])
    assert len(found["errors"]) == len(aws.moved)
    assert {(e["region"], e["error"], e["why"]) for e in found["errors"]} == {(OFF, "InvalidToken", OFF_WORDS)}


def test_another_failure_beside_the_region_off_keeps_its_own_line():
    from tidewater_s3.cli import _check_text
    text = _check_text({"managed": 0, "counts": {}, "buckets": [], "clean": False, "errors": [
        err("a", OFF), err("b", OFF, "AccessDenied"), *(err(f"c{i}", OFF) for i in range(4))]})
    assert f"  {OFF_WORDS} Not checked there: a, c0, c1 and 2 more." in text
    assert f"  b ({OFF}): could not check" in text and text.count(OFF_WORDS) == 1
    assert "6 buckets could not be checked." in text


def test_the_pages_name_the_region_that_is_off(sample, tmp_path):
    st = kept(tmp_path, doc(ent("a"), ent("b", OFF)), doc(ent("a"), errors=[err("b", OFF), err("new", OFF)]))
    page = tool(sample, st).page("buckets", {}, PERSON)
    assert rows(page)["b"]["details"].endswith(OFF_WORDS) and f"could not be read in {OFF}; " in page["line"] and page["line"].endswith(f". {OFF_WORDS}")
    regions = regions_page(sample, st, **plain(regions=["us-east-1", OFF]))
    assert rows(regions)[OFF]["details"].endswith(OFF_WORDS.rstrip("."))
    assert OFF not in rows(regions)["us-east-1"].get("details", "")


def test_the_new_bucket_form_refuses_a_region_that_is_off(sample):
    aws = Elsewhere(sample.aws)
    t = tool(sample, regions=["us-east-1", OFF])
    t.aws = aws
    body = {"type": "s3_bucket", "action": "create", "fields": form_fields(t, name="tw-new-example", region=OFF)}
    with pytest.raises(PlanRefused) as refused:
        t.plan(body, PERSON)
    assert refused.value.problems == {"region": OFF_WORDS}
    assert {name for _, name in aws.asked} == {"get_bucket_location"}


# ------------------------------------------------------------ with Moto, as strict as S3

@pytest.fixture
def account(strict_regions, monkeypatch, tmp_path):
    """Signed in to us-east-1. .off: the regions that are off (add to it once a bucket is there); .asked: the requests they
    got; .legacy: Ireland answers with its old name."""
    from moto.core.botocore_stubber import BotocoreStubber
    from moto.s3.models import s3_backends
    got = SimpleNamespace(off=set(), asked=[], legacy=False, seen=strict_regions)
    strict = BotocoreStubber.process_request

    def homes():
        return {name: b.region_name for held in s3_backends.values() for name, b in held["aws"].buckets.items()}

    def answer(self, request):
        url = urlsplit(request.url)
        region = re.search(r"[.-]([a-z]{2}-[a-z]+-\d)[.]amazonaws[.]com$", url.hostname or "")
        if region and region[1] in got.off:
            got.asked.append((request.method, region[1]))
            return 400, {"content-type": "application/xml"}, (
                "" if request.method == "HEAD" else
                "<Error><Code>InvalidToken</Code><Message>The provided token is malformed</Message></Error>")
        status, headers, body = strict(self, request)
        if got.legacy and "location" in url.query and status == 200:
            body = body if isinstance(body, str) else body.decode()
            body = body.replace("eu-west-1", "EU")
        if url.path == "/" and "max-buckets" in url.query:      # S3 names each bucket's region here; Moto does not
            body = body if isinstance(body, str) else body.decode()
            assert "<BucketRegion>" not in body
            body = re.sub(r"<Name>([^<]+)</Name>", lambda m: f"{m[0]}<BucketRegion>{homes()[m[1]]}</BucketRegion>", body)
        return status, headers, body

    monkeypatch.setattr(BotocoreStubber, "process_request", answer)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    settings = tmp_path / "settings.toml"
    settings.write_text(f'regions = ["us-east-1", "eu-west-1", "{OFF}"]\nstate_dir = "{tmp_path / "state"}"\n')
    monkeypatch.setenv("TW_S3_SETTINGS", str(settings))
    return got


@moto_only
@pytest.mark.parametrize("legacy", [False, True], ids=["eu-west-1", "EU"])
@pytest.mark.parametrize("region", ["us-east-1", "eu-west-1"])
def test_the_region_is_named_right_on_the_check_and_a_plan(account, region, legacy):
    account.legacy = legacy
    client = make(region)
    said = client.get_bucket_location(Bucket=BUCKET)["LocationConstraint"]
    assert said == (None if region == "us-east-1" else "EU" if legacy else region)
    code, found, err_ = run(*ADOPT)
    assert code == 0, (found, err_)
    assert found["result"]["region"] == region and found["result"]["status"] == "done"
    code, found, err_ = run("check")
    assert [b["region"] for b in found["buckets"]] == [region], (found, err_)
    code, found, err_ = run("change", BUCKET, "--old-version-days", "3")
    assert code == 0 and found["plan"]["region"] == region, (found, err_)
    # Only finding the bucket may start elsewhere; nothing is read or written in a wrong region.
    assert {(m, q) for m, q, *_ in account.seen.wrong} <= {("GET", "location"), ("HEAD", "")}


@moto_only
def test_a_region_off_is_one_line_in_the_check_and_the_others_are_read(account):
    make("us-east-1")
    assert run(*ADOPT)[0] == 0
    for i in range(3):
        make(OFF, f"tw-off-{i}-example")
    account.off.add(OFF)
    out = io.StringIO()
    assert main(["check"], out=out, err=io.StringIO()) == EXIT_DIFFERS
    lines = [ln for ln in out.getvalue().splitlines() if OFF in ln]
    assert lines == [f"  {OFF_WORDS} Not checked there: tw-off-0-example, tw-off-1-example, tw-off-2-example."]
    assert f"{BUCKET} (us-east-1): ok" in out.getvalue()


@moto_only
@pytest.mark.parametrize("args", [
    ["change", BUCKET, "--old-version-days", "3"], ADOPT, ["delete", BUCKET, "--confirm", BUCKET], ["who", BUCKET],
    ["export", BUCKET], ["files", BUCKET]], ids=lambda a: a[0])
def test_a_command_on_a_bucket_in_a_region_off_says_so(account, args):
    make(OFF)
    account.off.add(OFF)
    code, found, err_ = run(*args)
    assert code != 0 and OFF_WORDS in json.dumps(found) + err_, (found, err_)
    assert {method for method, _ in account.asked} <= {"GET", "HEAD"}, "nothing is changed there"


@moto_only
def test_a_new_bucket_in_a_region_off_is_refused_before_anything_is_made(account):
    account.off.add(OFF)
    new = ["new", "--name", "tw-new-example", "--owner", "ci", "--project", "lstest", "--environment", "dev",
           "--sensitivity", "internal", "--region", OFF]
    for more in ([], ["--apply"]):
        code, found, err_ = run(*new, *more)
        assert code != 0 and OFF_WORDS in json.dumps(found) + err_, (found, err_)
    assert {method for method, _ in account.asked} <= {"GET", "HEAD"}
    assert boto3.client("s3", region_name="us-east-1").list_buckets()["Buckets"] == []
