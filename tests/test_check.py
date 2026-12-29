from conftest import ACCOUNT, stub_describe
from tidewater_s3.check import check
from tidewater_s3.recipe import BucketRequest, build_plan
from tidewater_s3.settings import from_dict

S = from_dict({"regions": ["us-east-1", "eu-west-1"]})


def tagging(stub, plan, tags=None):
    p = {c.operation: c.parameters for c in plan.calls}
    stub.add_response("get_bucket_tagging", {"TagSet": tags if tags is not None else p["PutBucketTagging"]["Tagging"]["TagSet"]},
                      {"Bucket": plan.bucket, "ExpectedBucketOwner": ACCOUNT})


def test_finds_managed_buckets_by_tag_and_reports_differences(aws):
    good = build_plan(BucketRequest("sales", "exports", "dev", "internal", 90, "us-east-1"), S, ACCOUNT)
    drifted = build_plan(BucketRequest("hr", "files", "prod", "public", 30, "eu-west-1"), S, ACCOUNT)
    home, eu = aws.stub("us-east-1"), aws.stub("eu-west-1")
    home.add_response("list_buckets", {"Buckets": [
        {"Name": good.bucket, "BucketRegion": "us-east-1"},
        {"Name": "someone-elses-bucket", "BucketRegion": "us-east-1"},
        {"Name": "untagged-bucket"},
    ], "ContinuationToken": "next"}, {"MaxBuckets": 1000})
    home.add_response("list_buckets", {"Buckets": [{"Name": drifted.bucket, "BucketRegion": "eu-west-1"}]},
                      {"MaxBuckets": 1000, "ContinuationToken": "next"})
    # 1: ours, as the recipe says
    tagging(home, good)
    stub_describe(home, good)
    # 2: tagged, but not by this tool
    home.add_response("get_bucket_tagging", {"TagSet": [{"Key": "ManagedBy", "Value": "someone-else"}]},
                      {"Bucket": "someone-elses-bucket", "ExpectedBucketOwner": ACCOUNT})
    # 3: no region in the listing, no tags
    home.add_response("get_bucket_location", {}, {"Bucket": "untagged-bucket", "ExpectedBucketOwner": ACCOUNT})
    home.add_client_error("get_bucket_tagging", service_error_code="NoSuchTagSet", http_status_code=404,
                          expected_params={"Bucket": "untagged-bucket", "ExpectedBucketOwner": ACCOUNT})
    # 4: ours, in another region, with public access unblocked and logging untouched
    tagging(eu, drifted)
    stub_describe(eu, drifted, change={"get_public_access_block": {"PublicAccessBlockConfiguration": {
        "BlockPublicAcls": True, "IgnorePublicAcls": True, "BlockPublicPolicy": False, "RestrictPublicBuckets": True}}})

    result = check(aws.s3, ACCOUNT, S)
    doc = result.to_dict()
    assert not result.clean and doc["managed"] == 2 and doc["unmanaged_skipped"] == 2
    assert doc["counts"] == {"ok": 1, "differs": 1}
    bad = next(b for b in doc["buckets"] if b["status"] == "differs")
    assert bad["region"] == "eu-west-1" and [d["setting"] for d in bad["differences"]] == ["public_access_block"]
    home.assert_no_pending_responses()
    eu.assert_no_pending_responses()


def test_region_filter_and_unreadable_tags(aws):
    plan = build_plan(BucketRequest("sales", "exports", "dev", "internal", 90, "us-east-1"), S, ACCOUNT)
    home = aws.stub("us-east-1")
    home.add_response("list_buckets", {"Buckets": [
        {"Name": plan.bucket, "BucketRegion": "us-east-1"},
        {"Name": "elsewhere", "BucketRegion": "eu-west-1"},
    ]}, {"MaxBuckets": 1000})
    tagging(home, plan, tags=[{"Key": "ManagedBy", "Value": "tidewater-buckets"}])
    result = check(aws.s3, ACCOUNT, S, regions=("us-east-1",))
    assert result.to_dict()["counts"] == {"unreadable": 1}
    assert "tags no longer say" in result.buckets[0]["message"]


def test_a_failing_bucket_is_an_error_not_a_crash(aws):
    home = aws.stub("us-east-1")
    home.add_response("list_buckets", {"Buckets": [{"Name": "x-bucket", "BucketRegion": "us-east-1"}]}, {"MaxBuckets": 1000})
    home.add_client_error("get_bucket_tagging", service_error_code="InternalError", http_status_code=500,
                          expected_params={"Bucket": "x-bucket", "ExpectedBucketOwner": ACCOUNT})
    result = check(aws.s3, ACCOUNT, S)
    assert result.errors == [{"bucket": "x-bucket", "region": "us-east-1", "error": "InternalError"}]
    assert not result.clean


def test_nothing_managed_is_clean(aws):
    aws.stub("us-east-1").add_response("list_buckets", {"Buckets": []}, {"MaxBuckets": 1000})
    assert check(aws.s3, ACCOUNT, S).clean
