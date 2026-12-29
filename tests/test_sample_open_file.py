"""Sample mode has one made-up file with an ACL of its own that lets anyone read it, in the made-up bucket found with ACLs
on and no Block Public Access of its own, so tw-s3 files --acl has something to flag. Offline: sample mode only, no AWS."""

import io
import json
from datetime import datetime, timezone

from tidewater_s3 import file_acl as FILE_ACL
from tidewater_s3 import files as F
from tidewater_s3.cli import main

OPEN_IN = F.SAMPLE_OPEN_IN           # found in the account: ACLs on, no Block Public Access of its own
ACLS_OFF = "crm-prod-use1-k3x9"      # a made-up bucket the tool made: ACLs off
ACLS_ON = "cf-templates-made-up-us-east-1"      # the other made-up bucket found with ACLs on
NOW = datetime(2026, 12, 22, tzinfo=timezone.utc)


def tw(*argv):
    out, err = io.StringIO(), io.StringIO()
    code = main([*argv, "--sample"], out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def test_the_acl_view_flags_the_open_file_in_its_row_and_under_the_listing():
    code, out, err = tw("files", OPEN_IN, "--acl")
    assert code == 0, err
    [row] = [x for x in out.splitlines() if x.lstrip().startswith(F.SAMPLE_OPEN)]
    assert row.endswith(f"{FILE_ACL.FLAG}, ACL: anyone can read")
    [under] = [x for x in out.splitlines() if x.startswith(FILE_ACL.FLAG + ": ")]
    assert f"1 file on this page, by an ACL of its own: {F.SAMPLE_OPEN}." in under
    assert "This bucket's Block Public Access does not stop it" in under
    # the made-up file beside it is its owner's only
    [other] = [x for x in out.splitlines() if x.lstrip().startswith("README.txt")]
    assert other.endswith(FILE_ACL.OWNER_ONLY)


def test_json_names_the_open_file():
    code, out, err = tw("files", OPEN_IN, "--acl", "--json")
    assert code == 0, err
    doc = json.loads(out)
    view = doc["acl_view"]
    assert view["read"] and view["open_to_anyone"] == [F.SAMPLE_OPEN] and view["blocked"] is False
    [found] = [f for f in doc["files"] if f["key"] == F.SAMPLE_OPEN]
    assert found["acl"]["public"] and [g["can"] for g in found["acl"]["grants"]] == [["read"]]


def test_each_version_of_the_open_file_has_the_flag():
    code, out, err = tw("files", OPEN_IN, "--acl", "--versions")
    assert code == 0, err
    assert f"{FILE_ACL.FLAG}, ACL: anyone can read" in out and "An older version keeps its own ACL" in out


def test_the_other_made_up_buckets_have_no_such_file():
    for bucket, read in ((ACLS_ON, True), (ACLS_OFF, False)):
        code, out, err = tw("files", bucket, "--acl", "--json")
        assert code == 0, err
        doc = json.loads(out)
        assert F.SAMPLE_OPEN not in [f["key"] for f in doc["files"]]
        assert doc["acl_view"]["read"] is read and doc["acl_view"]["open_to_anyone"] == []


def test_without_the_acl_view_the_file_is_listed_as_any_other():
    code, out, err = tw("files", OPEN_IN)
    assert code == 0, err
    assert F.SAMPLE_OPEN in out and FILE_ACL.FLAG not in out and "ACL:" not in out


def test_the_stand_in_answers_for_the_open_file():
    files = F.SampleFiles([OPEN_IN], NOW)
    files.acls_on.add(OPEN_IN)
    files.open_file(OPEN_IN)
    grants = files.get_object_acl(Bucket=OPEN_IN, Key=F.SAMPLE_OPEN)["Grants"]
    assert [(g["Grantee"].get("URI", "").rsplit("/", 1)[-1], g["Permission"]) for g in grants[1:]] == [("AllUsers", "READ")]
    assert files.head_object(Bucket=OPEN_IN, Key=F.SAMPLE_OPEN)["ContentType"].startswith("text/html")
    # Block Public Access ignores public ACLs unless the bucket is named as letting them in
    assert files.get_public_access_block(Bucket=OPEN_IN)["PublicAccessBlockConfiguration"]["IgnorePublicAcls"] is True
    files.public_acls_let_in.add(OPEN_IN)
    assert files.get_public_access_block(Bucket=OPEN_IN)["PublicAccessBlockConfiguration"]["IgnorePublicAcls"] is False
    # with ACLs off for the bucket no grant counts, as S3
    files.acls_on.discard(OPEN_IN)
    assert len(files.get_object_acl(Bucket=OPEN_IN, Key=F.SAMPLE_OPEN)["Grants"]) == 1
