"""Share links (presigned URLs) at the edges: the limits on how long they last, a bucket in another region, a sign-in
whose key is turned off or revoked, and files encrypted with a KMS key.

Offline only: the stand-in AWS (`SampleFiles`), boto3 clients with botocore's Stubber and made-up answers. Nothing
reaches AWS.
"""

from __future__ import annotations

import io
import json
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

import boto3
import pytest
from tidewater_toolkit.testing import ACCOUNT

from conftest import typed_in
from tidewater_s3 import cli
from tidewater_s3 import files as F
from tidewater_s3.cli import main
from tidewater_s3.sample import SampleError
from tidewater_s3.settings import Settings

from test_files import PERSON_ARN, StubSession

BUCKET = "example-presign-links"
KEY = "reports/2026-11.csv"
NOW = datetime(2026, 12, 21, 12, tzinfo=timezone.utc)
KMS_KEY = f"arn:aws:kms:us-east-1:{ACCOUNT}:key/00000000-1111-2222-3333-44444444abcd"
RAW = ("made-up refusal", "Traceback", "ClientError", "SampleError", "botocore", "https://")


def run(access, *argv):
    out, err = io.StringIO(), io.StringIO()
    code = main(list(argv), out=out, err=err, inp=typed_in(""), files=access)
    return code, out.getvalue(), err.getvalue()


def ok(access, *argv):
    code, out, err = run(access, argv[0], "--json", *argv[1:])
    assert code == 0 and not err, (argv, out, err)
    return json.loads(out)


def refused(access, *argv) -> str:
    code, out, err = run(access, *argv)
    assert code == 1 and not out, (argv, code, out, err)
    return err


def made(*, encryption=None, kind=F.SSO_SIGN_IN, ends=None):
    access = F.SampleFilesAccess(ACCOUNT, [BUCKET], NOW, encryption=encryption)
    access.sign_in_kind = lambda: kind
    access.sign_in_ends = lambda: ends
    return access


def plain_failure(said: str, code: str = "") -> None:
    assert "No link was made" in said or "no link was made" in said, said
    assert not any(word in said for word in RAW), said
    if code:
        assert code not in said, said


class NoCalls:
    """A sign-in whose every use is a failure: a refusal made before AWS is asked never touches it."""

    def __getattr__(self, name):
        raise AssertionError(f"asked the sign-in ({name}) before refusing the hours")


# ---------------------------------------------------------------------------------- expiry limits

@pytest.mark.parametrize("hours, seconds", [(1, 3600), (168, 604800)])
def test_the_signed_time_is_exactly_the_hours_at_both_limits(hours, seconds):
    session = boto3.Session(aws_access_key_id="made-up", aws_secret_access_key="made-up", region_name="us-east-1")
    client = F.FilesAccess(None, Settings(), session=session).client("s3", "us-east-1")
    doc = F.share_link(client, BUCKET, ACCOUNT, "a.txt", hours, Settings(), now=NOW, check=False)
    query = parse_qs(urlsplit(doc["url"]).query)
    assert query["X-Amz-Expires"] == [str(seconds)]
    assert doc["hours"] == hours and doc["ends"] == (NOW + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert doc["works_until"] == doc["ends"]


@pytest.mark.parametrize("hours", ["0", "-1", "169", "1000000"])
def test_wrong_hours_are_refused_before_the_sign_in_or_any_aws_call(hours):
    code, out, err = run(NoCalls(), "link", BUCKET, KEY, "--hours", hours)
    assert code == 1 and not out and "No link was made" in err and "1 to 168 hours" in err
    assert "asked the sign-in" not in err


@pytest.mark.parametrize("hours", ["0", "-3"])
def test_too_few_hours_say_at_least_one_and_name_s3s_limit(hours):
    code, out, err = run(NoCalls(), "link", BUCKET, KEY, "--hours", hours)
    assert code == 1 and not out and "Give --hours at least 1" in err and "7 days" in err


def test_too_many_hours_say_s3_allows_no_link_over_seven_days():
    code, out, err = run(NoCalls(), "link", BUCKET, KEY, "--hours", "169")
    assert code == 1 and not out
    assert "S3 allows no link over 7 days (168 hours), whatever the sign-in. No link was made." in err


def test_hours_over_the_setting_name_the_setting_and_the_highest_allowed(monkeypatch):
    monkeypatch.setattr(cli.LAST_GOOD, "load", lambda path=None, **k: (Settings(share_link_max_hours=12), "", []))
    code, out, err = run(NoCalls(), "link", BUCKET, KEY, "--hours", "13")
    assert code == 1 and not out and "1 to 12 hours" in err
    assert "share_link_max_hours setting is 12 hours" in err and "No link was made" in err


def test_the_default_and_the_highest_hours_follow_a_lower_setting(monkeypatch):
    monkeypatch.setattr(cli.LAST_GOOD, "load", lambda path=None, **k: (Settings(share_link_max_hours=12), "", []))
    assert ok(made(), "link", BUCKET, KEY)["hours"] == 12
    assert ok(made(), "link", BUCKET, KEY, "--hours", "12")["hours"] == 12
    monkeypatch.setattr(cli.LAST_GOOD, "load", lambda path=None, **k: (Settings(share_link_max_hours=7), "", []))
    assert ok(made(), "link", BUCKET, KEY)["hours"] == 7


@pytest.mark.parametrize("kind, most, sign_in_hours", [
    (F.SSO_SIGN_IN, 12, 20), (F.ROLE_SIGN_IN, 12, 48), (F.TEMPORARY_SIGN_IN, 36, 100)])
def test_a_sign_in_said_to_last_longer_than_its_kind_still_caps_the_link(kind, most, sign_in_hours):
    access = made()
    doc = F.share_link(access.files, BUCKET, ACCOUNT, "README.txt", 168, Settings(), now=NOW,
                       sign_in_ends=NOW + timedelta(hours=sign_in_hours), kind=kind)
    assert doc["ends"] == (NOW + timedelta(hours=168)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert doc["works_until"] == (NOW + timedelta(hours=most)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert f"lasts at most {most} hours" in doc["notes"][0] and "even if your sign-in says" in doc["notes"][0]


@pytest.mark.parametrize("kind, most", [(F.SSO_SIGN_IN, 12), (F.ROLE_SIGN_IN, 12), (F.TEMPORARY_SIGN_IN, 36)])
def test_a_known_sign_in_end_within_the_kind_limit_still_wins(kind, most):
    access = made()
    end = NOW + timedelta(hours=most)
    doc = F.share_link(access.files, BUCKET, ACCOUNT, "README.txt", 168, Settings(), now=NOW,
                       sign_in_ends=end, kind=kind)
    assert doc["works_until"] == end.strftime("%Y-%m-%dT%H:%M:%SZ")
    assert "Your sign-in runs out at" in doc["notes"][0] and f"at most {most} hours" in doc["notes"][0]


@pytest.mark.parametrize("kind, cut, uncut", [
    (F.TEMPORARY_SIGN_IN, 37, 36), (F.ROLE_SIGN_IN, 13, 12), (F.SSO_SIGN_IN, 13, 12)])
def test_unknown_sign_in_end_cuts_by_the_kind_limit_and_not_within_it(kind, cut, uncut):
    access = made()
    within = F.share_link(access.files, BUCKET, ACCOUNT, "README.txt", uncut, Settings(), now=NOW,
                          sign_in_ends=None, kind=kind)
    over = F.share_link(access.files, BUCKET, ACCOUNT, "README.txt", cut, Settings(), now=NOW,
                        sign_in_ends=None, kind=kind)
    assert within["works_until"] == within["ends"] and "unknown" in within["notes"][0]
    assert over["works_until"] == (NOW + timedelta(hours=uncut)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert f"lasts at most {uncut} hours" in over["notes"][0]
    assert "end time is unknown" in over["notes"][0] and "even if your sign-in says" not in over["notes"][0]


def test_a_permanent_key_has_no_kind_cut_and_says_what_can_turn_it_off():
    access = made(kind=F.PERMANENT_KEY)
    doc = F.share_link(access.files, BUCKET, ACCOUNT, "README.txt", 168, Settings(), now=NOW, sign_in_ends=None,
                       kind=F.PERMANENT_KEY)
    assert doc["works_until"] == doc["ends"]
    assert "does not run out by itself" in doc["notes"][0]
    assert not any("unknown" in note for note in doc["notes"])


def test_a_sign_in_end_already_past_is_refused_before_head_object():
    class Untouched(F.SampleFilesAccess):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            self.files.head_object = lambda **kw: (_ for _ in ()).throw(AssertionError("asked HeadObject"))

    access = Untouched(ACCOUNT, [BUCKET], NOW)
    with pytest.raises(F.FilesRefused, match="sign in again before making a link"):
        F.share_link(access.files, BUCKET, ACCOUNT, "README.txt", 1, Settings(), now=NOW,
                     sign_in_ends=NOW - timedelta(seconds=1), check=True)


def test_an_expired_sign_in_makes_no_link_on_the_command_line():
    access = made(ends=datetime.now(timezone.utc) - timedelta(minutes=5))
    err = refused(access, "link", BUCKET, KEY)
    assert "sign in again" in err and "no link was made" in err.lower() and "https://" not in err


def test_a_restored_copy_that_has_already_ended_is_refused_plainly():
    access = made(kind=F.PERMANENT_KEY)
    raw = access.files
    raw.put_object(Bucket=BUCKET, Key=KEY, Body=b"cold", StorageClass="GLACIER")
    version = raw.files[(BUCKET, KEY)][-1]
    version.restore = {"IsRestoreInProgress": False,
                       "RestoreExpiryDate": datetime.now(timezone.utc) - timedelta(hours=2)}
    err = refused(access, "link", BUCKET, KEY)
    assert "restored copy from the archive ended at" in err
    assert "Restore it for more days first" in err and "No link was made" in err
    assert "https://" not in err


def test_a_restored_copy_still_good_caps_the_link_as_before():
    access = made(kind=F.PERMANENT_KEY)
    raw = access.files
    raw.put_object(Bucket=BUCKET, Key=KEY, Body=b"cold", StorageClass="GLACIER")
    until = datetime.now(timezone.utc) + timedelta(hours=5)
    raw.files[(BUCKET, KEY)][-1].restore = {"IsRestoreInProgress": False, "RestoreExpiryDate": until}
    doc = ok(access, "link", BUCKET, KEY, "--hours", "168")
    assert doc["works_until"] < doc["ends"] and "restored copy is kept until" in doc["notes"][0]


# ---------------------------------------------------------------------------------- wrong region

@pytest.mark.parametrize("region, bucket, address", [
    ("us-east-1", "example-plain", "https://example-plain.s3.amazonaws.com/a.txt"),
    ("eu-west-1", "example-plain", "https://example-plain.s3.eu-west-1.amazonaws.com/a.txt"),
    ("me-south-1", "example-plain", "https://example-plain.s3.me-south-1.amazonaws.com/a.txt"),
    ("me-south-1", "example.dotted", "https://s3.me-south-1.amazonaws.com/example.dotted/a.txt"),
    ("ap-south-1", "example.dotted", "https://s3.ap-south-1.amazonaws.com/example.dotted/a.txt")])
def test_a_link_is_signed_for_the_buckets_region_and_addressed_there(region, bucket, address):
    session = boto3.Session(aws_access_key_id="made-up", aws_secret_access_key="made-up", region_name="eu-west-1")
    client = F.FilesAccess(None, Settings(), session=session).client("s3", region)
    url = client.presigned_get(bucket, "a.txt", 3600, ACCOUNT)
    split = urlsplit(url)
    assert url.split("?")[0] == address
    scope = parse_qs(split.query)["X-Amz-Credential"][0].split("/")
    assert scope[2] == region and scope[3:] == ["s3", "aws4_request"]


def test_the_command_line_links_to_the_region_head_bucket_names_for_another_region():
    """Signed into us-east-1; S3 says the bucket is in eu-west-1; the link is signed and addressed for eu-west-1."""
    session = StubSession()
    fa = F.FilesAccess("me", Settings(), session=session)
    fa.client("sts", "us-east-1")
    sts = session.stubbers["sts"]
    sts.add_response("get_caller_identity", {"Arn": PERSON_ARN, "Account": ACCOUNT, "UserId": "AROAEXAMPLE:dana"})
    home = fa.client("s3", "us-east-1")
    home_stub = session.stubbers["s3"]
    there = fa.client("s3", "eu-west-1")
    there_stub = session.stubbers["s3"]
    home_stub.add_client_error("head_bucket", "403", http_status_code=403,
                               response_meta={"HTTPHeaders": {"x-amz-bucket-region": "eu-west-1"}})
    there_stub.add_response("head_object", {"ContentLength": 5, "ServerSideEncryption": "AES256"},
                            {"Bucket": BUCKET, "Key": KEY, "ExpectedBucketOwner": ACCOUNT})
    code, out, err = run(fa, "link", BUCKET, KEY, "--json")
    assert code == 0 and not err, (out, err)
    doc = json.loads(out)
    url = urlsplit(doc["url"])
    assert url.hostname == f"{BUCKET}.s3.eu-west-1.amazonaws.com"
    assert parse_qs(url.query)["X-Amz-Credential"][0].split("/")[2] == "eu-west-1"
    home_stub.assert_no_pending_responses()
    there_stub.assert_no_pending_responses()
    assert home is not there


@pytest.mark.parametrize("code, words", [
    ("PermanentRedirect", "S3 could not use that endpoint"),
    ("AuthorizationHeaderMalformed", "AWS answered for another region"),
    ("IllegalLocationConstraintException", "AWS refused this region"),
    ("InvalidToken", "did not accept the sign-in in this region"),
    ("400", "S3 refused this without saying why")])
def test_wrong_region_refusals_make_no_link_and_say_what_to_do(monkeypatch, code, words):
    access = made()
    access.files.head_bucket = lambda **kw: (_ for _ in ()).throw(SampleError(code, "made-up refusal"))
    access.files.head_object = lambda **kw: (_ for _ in ()).throw(AssertionError("asked HeadObject"))
    err = refused(access, "link", BUCKET, KEY)
    plain_failure(err, code)
    assert words in err and "https://" not in err


def test_a_wrong_region_answer_in_json_is_one_plain_error_with_no_link():
    access = made()
    access.files.head_bucket = lambda **kw: (_ for _ in ()).throw(
        SampleError("AuthorizationHeaderMalformed", "made-up refusal"))
    code, out, err = run(access, "link", BUCKET, KEY, "--json")
    assert code == 1 and not err
    doc = json.loads(out)
    assert doc["status"] == "error" and doc["error"] == "aws"
    plain_failure(doc["message"], "AuthorizationHeaderMalformed")
    assert "AWS answered for another region" in doc["message"]


# ---------------------------------------------------------------------------------- revoked keys

@pytest.mark.parametrize("code, words", [
    ("InvalidAccessKeyId", "key may have been turned off, deleted or rotated"),
    ("InvalidClientTokenId", "does not know the sign-in's key"),
    ("UnrecognizedClientException", "does not know the sign-in's key"),
    ("IncompleteSignature", "does not know the sign-in's key"),
    ("InvalidSignatureException", "does not know the sign-in's key"),
    ("SignatureDoesNotMatch", "did not accept the sign-in's secret key"),
    ("ExpiredToken", "sign-in has run out"),
    ("ExpiredTokenException", "sign-in has run out"),
    ("TokenRefreshRequired", "sign-in has run out"),
    ("InvalidToken", "did not accept the sign-in in this region"),
    ("AccessDenied", "may not do that on")])
@pytest.mark.parametrize("as_json", [False, True])
def test_a_key_that_is_turned_off_or_revoked_gives_plain_words_and_no_link(code, words, as_json):
    access = made()
    access.files.head_object = lambda **kw: (_ for _ in ()).throw(SampleError(code, "made-up refusal"))
    argv = ["link", BUCKET, KEY] + (["--json"] if as_json else [])
    code_out, out, err = run(access, *argv)
    said = out if as_json else err
    assert code_out == 1 and (not err if as_json else not out)
    if as_json:
        doc = json.loads(out)
        assert doc["status"] == "error" and doc["error"] == "aws"
        said = doc["message"]
    plain_failure(said, code)
    assert words in said and "https://" not in said


@pytest.mark.parametrize("code", ["InvalidAccessKeyId", "SignatureDoesNotMatch", "ExpiredToken", "InvalidClientTokenId"])
def test_a_revoked_key_at_the_sign_in_lookup_is_refused_before_the_bucket_is_asked(code):
    access = made()
    access.who = lambda c=code: (_ for _ in ()).throw(SampleError(c, "made-up refusal"))
    access.files.head_bucket = lambda **kw: (_ for _ in ()).throw(AssertionError("asked HeadBucket"))
    access.files.head_object = lambda **kw: (_ for _ in ()).throw(AssertionError("asked HeadObject"))
    err = refused(access, "link", BUCKET, KEY)
    plain_failure(err, code)
    assert "https://" not in err


@pytest.mark.parametrize("kind", [F.SSO_SIGN_IN, F.ROLE_SIGN_IN, F.TEMPORARY_SIGN_IN, F.PERMANENT_KEY, None])
@pytest.mark.parametrize("as_json", [False, True])
def test_every_link_warns_that_a_revoked_key_or_removed_access_stops_it(kind, as_json):
    access = made(kind=kind)
    argv = ["link", BUCKET, KEY] + (["--json"] if as_json else [])
    code, out, err = run(access, *argv)
    assert code == 0 and not err
    notes = json.loads(out)["notes"] if as_json else out
    said = "\n".join(notes) if as_json else notes
    assert "turned off, deleted or revoked" in said
    assert "cannot cancel a link once made" in said
    assert "access to the file is removed" in said


def test_an_unknown_answer_while_making_a_link_still_says_no_link_was_made():
    access = made()
    access.files.head_object = lambda **kw: (_ for _ in ()).throw(SampleError("SomethingNobodyKnows", "made-up refusal"))
    err = refused(access, "link", BUCKET, KEY)
    plain_failure(err, "SomethingNobodyKnows")
    assert "CloudTrail" in err


def test_a_sign_in_that_is_gone_makes_no_link_and_says_so():
    from tidewater_toolkit.cli import NoAws

    class Gone:
        def __getattr__(self, name):
            raise NoAws("the AWS sign-in has run out")

    err = refused(Gone(), "link", BUCKET, KEY)
    plain_failure(err)
    assert "sign-in" in err.lower() or "sign in" in err.lower()


# ---------------------------------------------------------------------------------- KMS objects

def test_a_file_encrypted_with_a_kms_key_warns_plainly_and_still_makes_a_link():
    access = made(encryption={BUCKET: {"algorithm": "aws:kms", "kms_key": KMS_KEY}})
    doc = ok(access, "link", BUCKET, KEY)
    assert doc["url"].startswith("https://")
    note = next(n for n in doc["notes"] if "encrypted with a KMS key" in n)
    assert "kms:Decrypt" in note and "turned on" in note and ACCOUNT not in note     # the key's address is not shown
    assert "S3 checks that when the link is opened" in note and "stops working before it runs out" in note
    code, out, err = run(made(encryption={BUCKET: {"algorithm": "aws:kms", "kms_key": KMS_KEY}}), "link", BUCKET, KEY)
    assert code == 0 and "encrypted with a KMS key" in out and "kms:Decrypt" in out


@pytest.mark.parametrize("encrypt", [
    {"algorithm": "aws:kms:dsse", "kms_key": KMS_KEY},
    {"algorithm": "aws:kms", "kms_key": None},
    {"algorithm": "aws:kms", "kms_key": "alias/aws/s3"}])
def test_dual_layer_and_unnamed_and_aws_managed_kms_keys_all_get_the_warning(encrypt):
    access = made(encryption={BUCKET: encrypt})
    doc = ok(access, "link", BUCKET, KEY)
    note = next(n for n in doc["notes"] if "encrypted with a KMS key" in n)
    assert "kms:Decrypt" in note and "turned on" in note
    assert "arn:" not in note


@pytest.mark.parametrize("encryption", [None, {BUCKET: {"algorithm": "AES256"}}])
def test_a_file_not_encrypted_with_kms_gets_no_kms_warning(encryption):
    access = made(encryption=encryption)
    doc = ok(access, "link", BUCKET, KEY)
    assert not any("KMS" in n or "kms:Decrypt" in n for n in doc["notes"])


@pytest.mark.parametrize("code", ["KMS.DisabledException", "DisabledException", "KMS.KMSInvalidStateException",
                                  "KMSInvalidStateException", "KMS.NotFoundException"])
@pytest.mark.parametrize("as_json", [False, True])
def test_a_kms_key_that_cannot_be_used_gives_plain_words_and_no_link(code, as_json):
    access = made()
    access.files.head_object = lambda **kw: (_ for _ in ()).throw(SampleError(code, "made-up refusal"))
    argv = ["link", BUCKET, KEY] + (["--json"] if as_json else [])
    rc, out, err = run(access, *argv)
    said = json.loads(out)["message"] if as_json else err
    assert rc == 1 and (err == "" if as_json else out == "")
    plain_failure(said, code)
    assert "as it would not open: The bucket's KMS key" in said
    assert "KMS console" in said or "Use another key" in said


@pytest.mark.parametrize("code", ["KMS.AccessDeniedException"])
@pytest.mark.parametrize("as_json", [False, True])
def test_a_kms_permission_refusal_is_about_the_key_not_the_bucket_or_role(code, as_json):
    access = made()
    access.files.head_object = lambda **kw: (_ for _ in ()).throw(SampleError(code, "made-up refusal"))
    argv = ["link", BUCKET, KEY] + (["--json"] if as_json else [])
    rc, out, err = run(access, *argv)
    said = json.loads(out)["message"] if as_json else err
    assert rc == 1 and (err == "" if as_json else out == "")
    plain_failure(said, code)
    assert "does not let this sign-in use it" in said and "Ask the key's owner to allow it" in said
    assert "tool's role" not in said and "Ask the bucket's owner" not in said


def test_kms_errors_do_not_replace_the_sign_in_warning_or_other_notes():
    access = made(encryption={BUCKET: {"algorithm": "aws:kms", "kms_key": KMS_KEY}})
    doc = ok(access, "link", BUCKET, KEY)
    assert any("lasts at most 12 hours" in n for n in doc["notes"])      # the sample's SSO sign-in cap
    assert any("bucket stays private" in n for n in doc["notes"])
    assert any("cannot cancel a link once made" in n for n in doc["notes"])
    assert any("kms:Decrypt" in n for n in doc["notes"])
