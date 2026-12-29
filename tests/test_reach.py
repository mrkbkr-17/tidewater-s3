"""E6 Who can reach it: a read-only list from grants, the bucket policy and IAM Access Analyzer (all stubbed)."""

import io
import json

import pytest

from conftest import ACCOUNT, owner, stub_describe
from tidewater_s3 import cli
from tidewater_s3 import reach as R
from tidewater_s3.aws import ALLOWED
from tidewater_s3.grants import Grant, policy
from tidewater_s3.recipe import BucketRequest, build_plan
from tidewater_s3.settings import from_dict

REGION = "us-east-1"
S = from_dict({})
ROLE = f"arn:aws:iam::{ACCOUNT}:role/team/example"
OTHER = "9" * 12
ANALYZER = f"arn:aws:access-analyzer:{REGION}:{ACCOUNT}:analyzer/example"
INTERNAL = f"arn:aws:access-analyzer:{REGION}:{ACCOUNT}:analyzer/inside"


def recipe():
    return build_plan(BucketRequest("sales", "reports", "dev", "internal", 90, REGION), S, ACCOUNT)


def with_state(base, items, extra=()):
    doc = policy(base.bucket, items)
    doc["Statement"].extend(extra)
    tags = {**base.expected["tags"], **{g.sid: g.value for g in items}}
    return {"get_bucket_policy": {"Policy": json.dumps(doc)},
            "get_bucket_tagging": {"TagSet": [{"Key": k, "Value": v} for k, v in tags.items()]}}


def read(aws, base, change):
    aws.stub().add_response("get_bucket_location", {}, owner(base))
    stub_describe(aws.stub(), base, change=change)


def analyzers(aws, *items):
    aws.stubber("accessanalyzer", REGION).add_response("list_analyzers", {"analyzers": [
        {"arn": arn, "name": arn.rsplit("/", 1)[1], "type": kind, "status": "ACTIVE",
         "createdAt": "2026-12-01T00:00:00Z"} for arn, kind in items]}, {})


def findings(aws, analyzer, bucket, details):
    st = aws.stubber("accessanalyzer", REGION)
    ids = [f"f{i}" for i in range(len(details))]
    st.add_response("list_findings_v2", {"findings": [
        {"id": i, "resource": f"arn:aws:s3:::{bucket}", "resourceType": "AWS::S3::Bucket",
         "resourceOwnerAccount": ACCOUNT, "status": "ACTIVE", "createdAt": "2026-12-01T00:00:00Z",
         "updatedAt": "2026-12-01T00:00:00Z", "analyzedAt": "2026-12-01T00:00:00Z"} for i in ids]},
        {"analyzerArn": analyzer, "filter": {"resource": {"eq": [f"arn:aws:s3:::{bucket}"]},
                                              "status": {"eq": ["ACTIVE"]}}})
    for i, d in zip(ids, details):
        st.add_response("get_finding_v2", {"id": i, "resource": f"arn:aws:s3:::{bucket}",
                                           "resourceType": "AWS::S3::Bucket", "resourceOwnerAccount": ACCOUNT,
                                           "status": "ACTIVE", "createdAt": "2026-12-01T00:00:00Z",
                                           "updatedAt": "2026-12-01T00:00:00Z", "analyzedAt": "2026-12-01T00:00:00Z",
                                           "findingDetails": [d]}, {"analyzerArn": analyzer, "id": i})


def run(argv, aws):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(argv, aws=aws, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


HAND = {"Sid": "ByHand", "Effect": "Allow", "Principal": {"AWS": f"arn:aws:iam::{OTHER}:role/etl"},
        "Action": ["s3:GetObject", "s3:ListBucket"], "Resource": ["arn:aws:s3:::BUCKET", "arn:aws:s3:::BUCKET/in/*"],
        "Condition": {"StringEquals": {"aws:PrincipalOrgID": "o-example"}}}


def hand(bucket):
    return json.loads(json.dumps(HAND).replace("BUCKET", bucket))


def test_lists_grants_hand_made_statements_and_findings(aws):
    base = recipe()
    g = Grant.parse(ROLE, "read", "data")
    read(aws, base, with_state(base, [g], [hand(base.bucket)]))
    analyzers(aws, (ANALYZER, "ACCOUNT"), (INTERNAL, "ACCOUNT_INTERNAL_ACCESS"))
    findings(aws, ANALYZER, base.bucket, [{"externalAccessDetails": {
        "action": ["s3:GetObject"], "principal": {"AWS": f"arn:aws:iam::{OTHER}:role/etl"}, "isPublic": False,
        "condition": {}, "sources": [{"type": "BUCKET_POLICY"}]}}])
    findings(aws, INTERNAL, base.bucket, [{"internalAccessDetails": {
        "action": ["s3:PutObject", "s3:DeleteObject"], "principal": {"AWS": f"arn:aws:iam::{ACCOUNT}:role/loader"},
        "principalOwnerAccount": ACCOUNT, "sources": [{"type": "POLICY"}]}}])
    code, out, _ = run(["who", base.bucket, "--json"], aws)
    assert code == 0
    doc = json.loads(out)
    assert doc["public"] == "blocked" and doc["managed"] is True and doc["analyzers"] == ["example", "inside"]
    rows = [(e["source"], e["who"], e["access"], e["where"]) for e in doc["entries"]]
    assert rows == [("grant", ROLE, "read", "data/"),
                    ("policy", f"arn:aws:iam::{OTHER}:role/etl", "read, list", "the bucket, in/"),
                    ("analyzer-external", f"arn:aws:iam::{OTHER}:role/etl", "read", "the bucket"),
                    ("analyzer-internal", f"arn:aws:iam::{ACCOUNT}:role/loader", "write, delete", "the bucket")]
    assert "PrincipalOrgID" in doc["entries"][1]["condition"]
    assert doc["entries"][2]["via"] == "BUCKET_POLICY"
    assert doc["notes"] == []
    aws.stub().assert_no_pending_responses()
    aws.stubber("accessanalyzer", REGION).assert_no_pending_responses()


def test_text_and_no_analyzer_says_what_is_not_seen(aws):
    base = recipe()
    read(aws, base, with_state(base, []))
    analyzers(aws)
    code, out, _ = run(["who", base.bucket], aws)
    assert code == 0
    assert "No one beyond the account's own IAM policies" in out
    assert "No IAM Access Analyzer for outside access is on in us-east-1" in out
    assert "internal-access analyzer (paid" in out


@pytest.mark.parametrize("failure, status, why", [
    ("AccessDeniedException", 403, "missing a permission"),
    ("ThrottlingException", 429, "AWS was busy"),
])
def test_analyzer_failure_still_lists_the_policy(aws, failure, status, why):
    base = recipe()
    read(aws, base, with_state(base, [], [hand(base.bucket)]))
    aws.stubber("accessanalyzer", REGION).add_client_error("list_analyzers", service_error_code=failure,
                                                         http_status_code=status)
    code, out, _ = run(["who", base.bucket, "--json"], aws)
    doc = json.loads(out)
    assert code == 0 and [e["source"] for e in doc["entries"]] == ["policy"]
    assert failure not in doc["notes"][0] and why in doc["notes"][0]
    assert ("setup" in doc["notes"][0]) == (status == 403)


def test_finding_for_a_granted_account_is_marked(aws):
    base = recipe()
    g = Grant.parse(OTHER, "read")
    read(aws, base, with_state(base, [g]))
    analyzers(aws, (ANALYZER, "ORGANIZATION"))
    findings(aws, ANALYZER, base.bucket, [{"externalAccessDetails": {
        "action": ["s3:GetObject"], "principal": {"AWS": OTHER}, "isPublic": False, "condition": {}}}])
    doc = R.who_can_reach(aws, ACCOUNT, S, base.bucket)
    assert doc["entries"][0]["source"] == "grant" and "note" not in doc["entries"][0]
    assert doc["entries"][1]["note"] == "matches a grant made by tw-s3"


def test_public_and_missing_statement_are_called_out():
    base = recipe()
    g = Grant.parse(ROLE, "write")
    found = {"tags": {**base.expected["tags"], g.sid: g.value},
             "policy": {"Statement": [{"Sid": "Open", "Effect": "Allow", "Principal": "*", "Action": "s3:GetObject",
                                       "Resource": f"arn:aws:s3:::{base.bucket}/*"}]},
             "public_access_block": {"BlockPublicAcls": True, "IgnorePublicAcls": True,
                                     "BlockPublicPolicy": False, "RestrictPublicBuckets": True}}
    doc = R.reach_from(found, base.bucket, REGION, S, None)
    assert doc["public"] == "not fully blocked"
    assert doc["entries"][0]["note"].startswith("recorded but missing")
    assert doc["entries"][1]["who"] == "anyone" and doc["entries"][1]["public"] is True
    # RestrictPublicBuckets is on, so the bucket's block stops the public statement (mixed; see test_reach_coverage).
    assert doc["notes"][0].startswith("A policy statement is written for anyone, but this bucket's Block Public")


def test_unmanaged_bucket_lists_everything_as_policy():
    found = {"tags": {}, "policy": {"Statement": [{"Sid": "TwGrant" + "0" * 24, "Effect": "Allow",
                                                   "Principal": {"AWS": ROLE}, "Action": "s3:*",
                                                   "Resource": "arn:aws:s3:::other"}]}}
    doc = R.reach_from(found, "other", REGION, S, None)
    assert doc["managed"] is False and doc["entries"][0]["access"] == "everything"
    assert "Not managed" in doc["notes"][0]


@pytest.mark.parametrize("who, word, level, line", [
    (ROLE, "read", "Read, can't list", "can read, can't list, on data/"),
    (ROLE, "write", "Write, can't delete", "can write, can't delete, on data/"),
    (ROLE, "read-write", "Read/write, can't delete", "can read-write, can't delete, on data/"),
    (f"person:{ACCOUNT}:ana", "write", "Write, can't delete", "can write, can't delete, on data/"),
    (f"person:{ACCOUNT}:ana", "read-write", "Read/write", "can read-write on data/"),
    (ROLE, "r", "Read", "can read on data/"),
    (ROLE, "w", "Write", "can write on data/"),
    (ROLE, "rw", "Read/write", "can read-write on data/"),
])
def test_an_older_grant_and_todays_are_told_apart(who, word, level, line):
    base = recipe()
    g = Grant.parse(who, word, "data")
    found = {"tags": {**base.expected["tags"], g.sid: g.value}, "policy": policy(base.bucket, [g])}
    doc = R.reach_from(found, base.bucket, REGION, S, None)
    [entry] = [e for e in doc["entries"] if e["source"] == "grant"]
    assert entry["level"] == level and entry["access"] in ("read", "write", "read-write") and "note" not in entry
    assert R.entry_line(entry) == f"{g.who} {line}" and f"  {g.who} {line} (grant made by tw-s3)" in R.text(doc)


def test_words():
    assert R.access_words(["s3:GetObjectVersion", "s3:PutObject", "s3:GetBucketPolicy"]) == "read, write, settings"
    assert R.access_words("*") == "everything" and R.access_words([]) == "nothing"
    assert R.where_words("b", ["arn:aws:s3:::b/*", "arn:aws:s3:::b"]) == "all objects, the bucket"
    assert R.principal_words({"AWS": ["*", ROLE]}) == f"anyone, {ROLE}"
    assert R.principal_words({"Service": "logging.s3.amazonaws.com"}) == "Service logging.s3.amazonaws.com"


def test_reads_only():
    assert set(ALLOWED["accessanalyzer"]) == {"ListAnalyzers", "ListFindingsV2", "GetFindingV2"}
