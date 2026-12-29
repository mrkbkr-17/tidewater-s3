"""B2: folders, any region, change, adopt, check --fix-plan and delete of empty buckets. All through Stubber."""

import io
import json

import pytest
from conftest import ACCOUNT, FakeAws, owner, stub_describe, typed_in
from tidewater_s3.apply import apply_plan
from tidewater_s3.change import plan_adopt, plan_change, plan_delete
from tidewater_s3.check import check
from tidewater_s3.cli import main
from tidewater_s3.plan import Plan
from tidewater_s3.recipe import BucketRequest, PlanRefused, build_plan, request_from_tags
from tidewater_s3.settings import SettingsError, from_dict

KEY_EU = "arn:aws:kms:eu-west-1:111122223333:key/abcd"
KEY_US = "arn:aws:kms:us-east-1:111122223333:key/efgh"
S = from_dict({"regions": ["us-east-1", "eu-west-1"], "kms_keys": {"eu-west-1": KEY_EU, "us-east-1": KEY_US},
               "layouts": {"lake": ["landing=30", "curated"]}})
REQ = BucketRequest("sales", "exports", "dev", "internal", 90, "us-east-1")


def at(stub, plan, region="us-east-1"):
    """get_bucket_location answering with the bucket's region."""
    stub.add_response("get_bucket_location", {} if region == "us-east-1" else {"LocationConstraint": region},
                      owner(plan))


def made(req=REQ, settings=S):
    return build_plan(req, settings, ACCOUNT)


# ------------------------------------------------------------ folders

def test_folders_become_prefix_rules_and_a_tag():
    plan = made(BucketRequest("sales", "lake", "dev", "internal", 90, "us-east-1", ("landing=30", "curated", "raw/sales:7")))
    rules = next(c for c in plan.calls if c.operation == "PutBucketLifecycleConfiguration").parameters[
        "LifecycleConfiguration"]["Rules"]
    folder_rules = {r["ID"]: (r["Filter"]["Prefix"], r["Expiration"]["Days"]) for r in rules if r["ID"].startswith("expire-folder")}
    assert folder_rules == {"expire-folder:landing/": ("landing/", 30), "expire-folder:raw/sales/": ("raw/sales/", 7)}
    assert plan.expected["tags"]["Folders"] == "landing=30 curated raw/sales=7"
    assert any("no placeholder objects" in n for n in plan.notes)
    again = request_from_tags(plan.expected["tags"], "us-east-1")
    assert again.folders == ("landing=30", "curated", "raw/sales=7")


@pytest.mark.parametrize("folders, words", [
    (("landing=120",), "no longer than the bucket"),
    (("Landing",), "not a folder"),
    (("a/b/c/d",), "not a folder"),
    (("landing", "landing=5"), "listed twice"),
    (("raw", "raw/sales"), "inside another folder"),
    (tuple(f"folder-number-{i:03d}" for i in range(20)), "too long"),
])
def test_bad_folders_are_refused(folders, words):
    with pytest.raises(PlanRefused) as e:
        made(BucketRequest("sales", "lake", "dev", "internal", 90, "us-east-1", folders))
    assert words in e.value.problems["folders"]


def test_layouts_come_from_settings_and_are_checked():
    code, out, _ = run(["new", "--owner", "sales", "--purpose", "lake", "--environment", "dev", "--sensitivity",
                        "internal", "--retention", "90", "--layout", "lake", "--folder", "exports=10",
                        "--offline", "--json"], settings=S)
    assert code == 0 and json.loads(out)["plan"]["request"]["folders"] == ["landing=30", "curated", "exports=10"]
    code, out, _ = run(["new", "--owner", "sales", "--purpose", "lake", "--environment", "dev", "--sensitivity",
                        "internal", "--retention", "90", "--layout", "nope", "--offline", "--json"], settings=S)
    assert code == 1 and "lake" in json.loads(out)["problems"]["layout"]
    with pytest.raises(SettingsError, match="not a folder"):
        from_dict({"layouts": {"x": ["Bad Folder"]}})


# ------------------------------------------------------------ regions

def test_any_commercial_region_with_star_and_keys_per_region():
    s = from_dict({"regions": ["us-east-1", "*"], "kms_keys": {"ap-south-2": "arn:aws:kms:ap-south-2:111122223333:alias/data"}})
    plan = build_plan(BucketRequest("sales", "exports", "dev", "restricted", 90, "ap-south-2"), s, ACCOUNT)
    create = plan.calls[0].parameters
    assert create["CreateBucketConfiguration"] == {"LocationConstraint": "ap-south-2"}
    assert plan.expected["encryption"]["kms_key"].endswith("alias/data")
    with pytest.raises(PlanRefused, match="encryption key in mx-central-1") as refused:
        build_plan(BucketRequest("sales", "exports", "dev", "restricted", 90, "mx-central-1"), s, ACCOUNT)
    assert "kms" not in str(refused.value).lower()   # plain words: no setting names
    assert build_plan(BucketRequest("sales", "exports", "dev", "internal", 90, "mx-central-1"), s, ACCOUNT)


@pytest.mark.parametrize("regions", [["us-gov-west-1"], ["cn-north-1"], ["*"], ["us-iso-east-1"]])
def test_only_commercial_regions_and_a_real_default(regions):
    with pytest.raises(SettingsError):
        from_dict({"regions": regions})


def test_a_region_no_longer_offered_still_rebuilds_for_existing_buckets():
    old = made(BucketRequest("sales", "exports", "dev", "internal", 90, "eu-west-1"))
    today = from_dict({"regions": ["us-east-1"]})
    with pytest.raises(PlanRefused):
        build_plan(BucketRequest("sales", "exports", "dev", "internal", 90, "eu-west-1"), today, ACCOUNT)
    assert build_plan(BucketRequest("sales", "exports", "dev", "internal", 90, "eu-west-1"), today, ACCOUNT,
                      name=old.bucket).region == "eu-west-1"


def test_regions_command_shows_what_each_region_can_make():
    s = from_dict({"regions": ["us-east-1", "*"], "kms_keys": {"eu-west-1": KEY_EU},
                   "access_log_buckets": {"us-east-1": "logs-us"}})
    code, out, _ = run(["regions", "--json"], settings=s)
    rows = {r["region"]: r for r in json.loads(out)["regions"]}
    assert code == 0 and rows["us-east-1"]["default"] and rows["us-east-1"]["access_log_bucket"] == "logs-us"
    assert "restricted" not in rows["us-east-1"]["sensitivities"] and "restricted" in rows["eu-west-1"]["sensitivities"]
    assert "*" in rows
    code, out, _ = run(["regions"], settings=s)
    assert "any other commercial region" in out


# ------------------------------------------------------------ change

def test_change_retention_makes_only_the_calls_needed_and_applies(aws):
    old = made()
    stub = aws.stub()
    at(stub, old)
    stub_describe(stub, old, change={"get_bucket_tagging": {"TagSet": [
        *old.calls[7].parameters["Tagging"]["TagSet"], {"Key": "CostCentre", "Value": "42"}]}})
    plan = plan_change(aws.s3, ACCOUNT, S, old.bucket, retention_days=30, set_tags={"Team": "blue"})
    assert plan.action == "change" and [c.operation for c in plan.calls] == [
        "PutBucketTagging", "PutBucketLifecycleConfiguration"]
    tags = {t["Key"]: t["Value"] for t in plan.calls[0].parameters["Tagging"]["TagSet"]}
    assert tags["RetentionDays"] == "30" and tags["CostCentre"] == "42" and tags["Team"] == "blue"
    assert any("from 90 to 30 days" in n for n in plan.notes)

    # Survives a plan file, then apply: same settings as before, the calls, then the proof.
    plan = Plan.from_dict(json.loads(json.dumps(plan.to_dict())))
    target = build_plan(BucketRequest("sales", "exports", "dev", "internal", 30, "us-east-1"), S, ACCOUNT, name=old.bucket)
    at(stub, old)
    stub_describe(stub, old, change={"get_bucket_tagging": {"TagSet": [
        *old.calls[7].parameters["Tagging"]["TagSet"], {"Key": "CostCentre", "Value": "42"}]}})
    # The tags are read once more just before they are written, so that one added at the last moment stays.
    stub.add_response("get_bucket_tagging", {"TagSet": [*old.calls[7].parameters["Tagging"]["TagSet"],
                                                        {"Key": "CostCentre", "Value": "42"}]}, owner(old))
    for c in plan.calls:
        stub.add_response(c.operation == "PutBucketTagging" and "put_bucket_tagging" or "put_bucket_lifecycle_configuration",
                          {}, c.parameters)
    stub_describe(stub, target, change={"get_bucket_tagging": {"TagSet": plan.calls[0].parameters["Tagging"]["TagSet"]}})
    result = apply_plan(plan, aws.s3("us-east-1"), ACCOUNT, sleep=lambda s: None, confirm=old.bucket)
    assert result.status == "done" and result.message.startswith("Changed"), result.message
    stub.assert_no_pending_responses()


def test_change_refuses_loosening_and_bad_tags(aws):
    old = made(BucketRequest("sales", "exports", "dev", "confidential", 90, "us-east-1"))
    stub = aws.stub()
    at(stub, old)
    stub_describe(stub, old)
    with pytest.raises(PlanRefused) as e:
        plan_change(aws.s3, ACCOUNT, S, old.bucket, sensitivity="internal", set_tags={"ManagedBy": "me"},
                    remove_folders=["nope"])
    assert set(e.value.problems) == {"sensitivity", "tags", "folders"}
    assert "loosen" in e.value.problems["sensitivity"]


def test_change_sensitivity_up_switches_to_the_regions_key_and_puts_back_drift(aws):
    old = made()
    stub = aws.stub()
    at(stub, old)
    stub_describe(stub, old, change={"get_bucket_versioning": {"Status": "Suspended"}})
    plan = plan_change(aws.s3, ACCOUNT, S, old.bucket, sensitivity="restricted", add_folders=["landing=7"])
    ops = [c.operation for c in plan.calls]
    assert ops == ["PutBucketTagging", "PutBucketEncryption", "PutBucketVersioning", "PutBucketLifecycleConfiguration"]
    assert plan.expected["encryption"] == {"algorithm": "aws:kms", "kms_key": KEY_US}
    assert any("Sensitivity goes up" in n for n in plan.notes)
    assert any("landing/ older than 7 days" in n for n in plan.notes)


def test_change_needs_a_managed_bucket(aws):
    stub = aws.stub()
    old = made()
    at(stub, old)
    stub_describe(stub, old, change={"get_bucket_tagging": {"TagSet": [{"Key": "Owner", "Value": "x"}]}})
    with pytest.raises(PlanRefused, match="adopt it first"):
        plan_change(aws.s3, ACCOUNT, S, old.bucket, retention_days=30)
    stub.add_client_error("get_bucket_location", service_error_code="NoSuchBucket", http_status_code=404,
                          expected_params={"Bucket": "no-such-bucket", "ExpectedBucketOwner": ACCOUNT})
    with pytest.raises(PlanRefused, match="no bucket of this name"):
        plan_change(aws.s3, ACCOUNT, S, "no-such-bucket", retention_days=30)
    with pytest.raises(PlanRefused, match="not an S3 bucket name"):
        plan_change(aws.s3, ACCOUNT, S, "Bad_Name", retention_days=30)


def test_nothing_to_change_is_said_plainly(aws):
    old = made()
    stub = aws.stub()
    at(stub, old)
    stub_describe(stub, old)
    plan = plan_change(aws.s3, ACCOUNT, S, old.bucket)
    assert plan.calls == () and any("Nothing to do" in n for n in plan.notes)


def test_apply_refuses_when_the_bucket_changed_since_the_plan(aws):
    old = made()
    stub = aws.stub()
    at(stub, old)
    stub_describe(stub, old)
    plan = plan_change(aws.s3, ACCOUNT, S, old.bucket, retention_days=30)
    at(stub, old)
    stub_describe(stub, old, change={"get_bucket_tagging": {"TagSet": [
        *old.calls[7].parameters["Tagging"]["TagSet"], {"Key": "Added", "Value": "later"}]}})
    result = apply_plan(plan, aws.s3("us-east-1"), ACCOUNT, confirm=old.bucket)
    assert result.status == "refused" and "changed after the plan" in result.message and result.calls == []


# ------------------------------------------------------------ adopt

def test_adopt_lists_what_it_takes_away_and_brings_the_bucket_in_line(aws):
    target = made(BucketRequest("sales", "exports", "dev", "internal", 90, "eu-west-1"))
    name = "old-handmade-bucket"
    eu, home = aws.stub("eu-west-1"), aws.stub("us-east-1")
    home.add_response("get_bucket_location", {"LocationConstraint": "EU"}, {"Bucket": name, "ExpectedBucketOwner": ACCOUNT})
    o = {"Bucket": name, "ExpectedBucketOwner": ACCOUNT}
    eu.add_response("get_public_access_block", {"PublicAccessBlockConfiguration": {
        "BlockPublicAcls": False, "IgnorePublicAcls": False, "BlockPublicPolicy": False, "RestrictPublicBuckets": False}}, o)
    eu.add_response("get_bucket_ownership_controls", {"OwnershipControls": {"Rules": [{"ObjectOwnership": "ObjectWriter"}]}}, o)
    eu.add_response("get_bucket_encryption", {"ServerSideEncryptionConfiguration": {"Rules": [
        {"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]}}, o)
    eu.add_response("get_bucket_versioning", {}, o)
    eu.add_response("get_bucket_lifecycle_configuration", {"Rules": [
        {"ID": "move-to-glacier", "Status": "Enabled", "Filter": {"Prefix": ""}, "Transitions": [{"Days": 30, "StorageClass": "GLACIER"}]}]}, o)
    eu.add_response("get_bucket_policy", {"Policy": json.dumps({"Version": "2012-10-17", "Statement": [
        {"Sid": "PartnerRead", "Effect": "Allow", "Principal": {"AWS": "arn:aws:iam::444455556666:root"},
         "Action": "s3:GetObject", "Resource": f"arn:aws:s3:::{name}/*"}]})}, o)
    eu.add_response("get_bucket_tagging", {"TagSet": [{"Key": "Team", "Value": "blue"}]}, o)
    eu.add_response("get_bucket_logging", {}, o)

    plan = plan_adopt(aws.s3, ACCOUNT, S, name, BucketRequest("sales", "exports", "dev", "internal", 90))
    assert plan.action == "adopt" and plan.bucket == name and plan.region == "eu-west-1"
    assert [c.operation for c in plan.calls] == [
        "PutPublicAccessBlock", "PutBucketOwnershipControls", "PutBucketVersioning",
        "PutBucketLifecycleConfiguration", "PutBucketPolicy", "PutBucketTagging"]
    text = " ".join(plan.notes)
    for words in ("Public access is blocked.", "Old-style permissions (ACLs) are switched off.", "This access rule is removed: PartnerRead.",
                  "This cleanup rule is removed: move-to-glacier.", "When someone replaces or deletes a file, you can get it back.",
                  "Files are deleted after 90 days. Files that are already older go too"):
        assert words in text
    tags = {t["Key"]: t["Value"] for t in plan.calls[-1].parameters["Tagging"]["TagSet"]}
    assert tags["Team"] == "blue" and tags["ManagedBy"] == "tidewater-s3"
    assert target.expected["lifecycle"] == plan.expected["lifecycle"]
    eu.assert_no_pending_responses()


def test_adopt_refuses_buckets_already_managed(aws):
    old = made()
    stub = aws.stub()
    at(stub, old)
    stub_describe(stub, old)
    with pytest.raises(PlanRefused, match="already manages"):
        plan_adopt(aws.s3, ACCOUNT, S, old.bucket, BucketRequest("", "", "", "", 0))
    at(stub, old)
    stub_describe(stub, old, change={"get_bucket_tagging": {"TagSet": [{"Key": "ManagedBy", "Value": "other-tool"}]}})
    with pytest.raises(PlanRefused, match="another tool"):
        plan_adopt(aws.s3, ACCOUNT, S, old.bucket, BucketRequest("", "", "", "", 0))


def test_adopt_reads_missing_fields_from_tags(aws):
    old = made()
    tags = [t for t in old.calls[7].parameters["Tagging"]["TagSet"] if t["Key"] != "ManagedBy"]
    stub = aws.stub()
    at(stub, old)
    stub_describe(stub, old, change={"get_bucket_tagging": {"TagSet": tags}})
    plan = plan_adopt(aws.s3, ACCOUNT, S, old.bucket, BucketRequest("", "", "", "", 0))
    assert plan.request["owner"] == "sales" and [c.operation for c in plan.calls] == ["PutBucketTagging"]


# ------------------------------------------------------------ check --fix-plan

def test_check_fix_plan_holds_only_the_repairs_and_is_never_applied(aws, tmp_path):
    plan = made()
    stub = aws.stub()
    stub.add_response("list_buckets", {"Buckets": [{"Name": plan.bucket, "BucketRegion": "us-east-1"}]}, {"MaxBuckets": 1000})
    stub.add_response("get_bucket_tagging", {"TagSet": plan.calls[7].parameters["Tagging"]["TagSet"]}, owner(plan))
    loose = {"get_public_access_block": {"PublicAccessBlockConfiguration": {
        "BlockPublicAcls": True, "IgnorePublicAcls": True, "BlockPublicPolicy": False, "RestrictPublicBuckets": True}}}
    stub_describe(stub, plan, change=loose)
    result = check(aws.s3, ACCOUNT, S, fix_plans=True)
    fix = result.plans[plan.bucket]
    assert fix.action == "fix" and [c.operation for c in fix.calls] == ["PutPublicAccessBlock"]
    assert result.buckets[0]["fix_plan"]["calls"][0]["operation"] == "PutPublicAccessBlock"
    # what the savings tips need, from the tags
    assert result.buckets[0]["retention_days"] == plan.request["retention_days"] and result.buckets[0]["transitions"] == []
    stub.assert_no_pending_responses()  # no Put call was made

    # The CLI saves it as a plan "tw-s3 apply" takes.
    aws2 = FakeAws()
    s2 = aws2.stub()
    s2.add_response("list_buckets", {"Buckets": [{"Name": plan.bucket, "BucketRegion": "us-east-1"}]}, {"MaxBuckets": 1000})
    s2.add_response("get_bucket_tagging", {"TagSet": plan.calls[7].parameters["Tagging"]["TagSet"]}, owner(plan))
    stub_describe(s2, plan, change=loose)
    code, out, _ = run(["check", "--fix-plan", "--details", "--plan-dir", str(tmp_path)], aws=aws2, settings=S)
    assert code == 3 and "To repair" in out and "PutPublicAccessBlock" in out
    saved = Plan.read(tmp_path / f"fix-{plan.bucket}.json")
    assert saved.action == "fix" and saved.checksum == fix.checksum


def test_plan_dir_needs_fix_plan():
    code, out, _ = run(["check", "--plan-dir", "x", "--json"])
    assert code == 1 and "fix-plan" in json.loads(out)["message"]


# ------------------------------------------------------------ delete

def empty(stub, plan, versions=None, uploads=None):
    stub.add_response("list_object_versions", versions or {}, {**owner(plan), "MaxKeys": 1})
    if not versions:
        stub.add_response("list_multipart_uploads", uploads or {}, {**owner(plan), "MaxUploads": 1})


def tagging(stub, plan, tags=None):
    stub.add_response("get_bucket_tagging", {"TagSet": tags if tags is not None else plan.calls[7].parameters["Tagging"]["TagSet"]},
                      owner(plan))


def test_delete_an_empty_managed_bucket_with_the_name_typed_back(aws):
    plan = made()
    stub = aws.stub()
    at(stub, plan)
    tagging(stub, plan)
    empty(stub, plan)
    delete = plan_delete(aws.s3, ACCOUNT, S, plan.bucket)
    assert [c.operation for c in delete.calls] == ["DeleteBucket"] and delete.action == "delete"

    assert apply_plan(delete, aws.s3("us-east-1"), ACCOUNT, confirm="wrong").status == "refused"
    at(stub, plan)
    tagging(stub, plan)
    empty(stub, plan)
    stub.add_response("delete_bucket", {}, owner(plan))
    stub.add_client_error("get_bucket_location", service_error_code="NoSuchBucket", http_status_code=404,
                          expected_params=owner(plan))
    result = apply_plan(delete, aws.s3("us-east-1"), ACCOUNT, confirm=plan.bucket, sleep=lambda s: None)
    assert result.status == "done" and "gone" in result.message
    stub.assert_no_pending_responses()


@pytest.mark.parametrize("versions, uploads, words", [
    ({"Versions": [{"Key": "a", "VersionId": "1"}]}, None, "objects"),
    ({"DeleteMarkers": [{"Key": "a", "VersionId": "1"}]}, None, "delete markers"),
    (None, {"Uploads": [{"Key": "a", "UploadId": "1"}]}, "unfinished uploads"),
])
def test_delete_refuses_anything_not_empty(aws, versions, uploads, words):
    plan = made()
    stub = aws.stub()
    at(stub, plan)
    tagging(stub, plan)
    empty(stub, plan, versions, uploads)
    with pytest.raises(PlanRefused) as e:
        plan_delete(aws.s3, ACCOUNT, S, plan.bucket)
    assert words in e.value.problems["bucket"] and "never deletes objects" in e.value.problems["bucket"]


def test_delete_refuses_buckets_it_does_not_manage(aws):
    plan = made()
    stub = aws.stub()
    at(stub, plan)
    stub.add_client_error("get_bucket_tagging", service_error_code="NoSuchTagSet", http_status_code=404,
                          expected_params=owner(plan))
    with pytest.raises(PlanRefused, match="only buckets it manages"):
        plan_delete(aws.s3, ACCOUNT, S, plan.bucket)


def test_delete_apply_checks_emptiness_again(aws):
    plan = made()
    stub = aws.stub()
    at(stub, plan)
    tagging(stub, plan)
    empty(stub, plan)
    delete = plan_delete(aws.s3, ACCOUNT, S, plan.bucket)
    at(stub, plan)
    tagging(stub, plan)
    empty(stub, plan, versions={"Versions": [{"Key": "new-file", "VersionId": "2"}]})
    result = apply_plan(delete, aws.s3("us-east-1"), ACCOUNT, confirm=plan.bucket)
    assert result.status == "refused" and "not empty" in result.message and result.calls == []


def test_cli_delete_asks_for_the_name_and_json_needs_confirm(tmp_path):
    plan = made()

    def ready():
        aws = FakeAws()
        stub = aws.stub()
        at(stub, plan)
        tagging(stub, plan)
        empty(stub, plan)
        return aws, stub

    aws, _ = ready()
    code, out, _ = run(["delete", plan.bucket], aws=aws, settings=S, inp="\n")
    assert code == 1 and "nothing was deleted" in out

    aws, _ = ready()
    code, out, _ = run(["delete", plan.bucket, "--json"], aws=aws, settings=S)
    assert code == 1 and "--confirm" in json.loads(out)["message"]

    aws, stub = ready()
    at(stub, plan)
    tagging(stub, plan)
    empty(stub, plan)
    stub.add_response("delete_bucket", {}, owner(plan))
    stub.add_client_error("get_bucket_location", service_error_code="NoSuchBucket", http_status_code=404,
                          expected_params=owner(plan))
    code, out, err = run(["delete", plan.bucket], aws=aws, settings=S, inp=plan.bucket + "\n")
    assert code == 0 and "Type the bucket name" in err and "gone" in out

    aws, _ = ready()
    f = tmp_path / "d.json"
    code, out, _ = run(["delete", plan.bucket, "--plan-file", str(f)], aws=aws, settings=S)
    assert code == 0 and "--confirm" in out
    code, out, _ = run(["apply", str(f), "--json"], settings=S)
    assert code == 1 and "--confirm" in json.loads(out)["message"]


def test_cli_change_and_adopt_are_dry_runs_by_default(tmp_path):
    plan = made()
    aws = FakeAws()
    stub = aws.stub()
    at(stub, plan)
    stub_describe(stub, plan)
    f = tmp_path / "c.json"
    code, out, _ = run(["change", plan.bucket, "--retention", "short", "--tag", "Team=blue", "--plan-file", str(f)],
                       aws=aws, settings=S)
    assert code == 0 and out.startswith(f"Change {plan.bucket}") and "Dry run" in out
    assert Plan.read(f).action == "change"
    # A bare word is a tag with no value, not an error.
    aws = FakeAws()
    stub = aws.stub()
    at(stub, plan)
    stub_describe(stub, plan)
    code, out, _ = run(["change", plan.bucket, "--tag", "novalue", "--json"], aws=aws, settings=S)
    assert code == 0, out
    call = next(c for c in json.loads(out)["plan"]["calls"] if c["operation"] == "PutBucketTagging")
    assert {"Key": "novalue", "Value": ""} in call["parameters"]["Tagging"]["TagSet"]

    aws = FakeAws()
    stub = aws.stub()
    at(stub, plan)
    stub_describe(stub, plan)
    code, out, _ = run(["adopt", plan.bucket, "--json"], aws=aws, settings=S)
    assert code == 1 and "already manages" in json.loads(out)["message"]


def run(argv, aws=None, settings=None, inp=""):
    import tempfile
    from pathlib import Path
    out, err = io.StringIO(), io.StringIO()
    extra = []
    if settings is not None:
        f = Path(tempfile.mkdtemp()) / "s.toml"
        f.write_text(_toml(settings.to_dict()))
        extra = ["--settings", str(f)]
    code = main([*argv, *extra], aws=aws or FakeAws(), out=out, err=err, inp=typed_in(inp))
    return code, out.getvalue(), err.getvalue()


def _toml(d):
    lines = []
    for k, v in d.items():
        if isinstance(v, dict):
            inner = ", ".join(f"{json.dumps(a)} = {json.dumps(b)}" for a, b in v.items())
            lines.append(f"{k} = {{ {inner} }}")
        else:
            lines.append(f"{k} = {json.dumps(v)}")
    return "\n".join(lines) + "\n"


def test_a_chosen_name_replaces_the_suggested_one():
    s = from_dict({})
    req = BucketRequest("sales", "exports", "dev", "internal", 90, "us-east-1")
    plan = build_plan(req, s, ACCOUNT, chosen_name="my-own-bucket")
    assert plan.bucket == "my-own-bucket" and plan.calls[0].parameters["Bucket"] == "my-own-bucket"
    assert build_plan(req, s, ACCOUNT, chosen_name="  ").bucket == "sales-dev-use1-ab12"
    with pytest.raises(PlanRefused, match="keeps its name"):
        build_plan(req, s, ACCOUNT, name="old-bucket", chosen_name="new-bucket")
    with pytest.raises(PlanRefused, match="kept back"):
        build_plan(req, from_dict({"reserved_names": ["my-own-bucket"]}), ACCOUNT, chosen_name="my-own-bucket")


@pytest.mark.parametrize("tier", ["STANDARD_IA", "GLACIER_IR", "GLACIER", "DEEP_ARCHIVE"])
def test_transition_apply_and_rebuild(aws, tier):
    old = made()
    stub = aws.stub()
    at(stub, old)
    stub_describe(stub, old)
    settings = from_dict({"transition_presets": {"cold": tier + ":35"}}, S)
    plan = plan_change(aws.s3, ACCOUNT, settings, old.bucket, transitions=["raw/data=cold"])
    rule = plan.calls[1].parameters["LifecycleConfiguration"]["Rules"][-1]
    assert rule["Filter"] == {"Prefix": "raw/data/"}
    assert rule["Transitions"] == [{"StorageClass": tier, "Days": 35}]
    assert any("Folder size unknown" in n for n in plan.notes)
    target = made(request_from_tags(plan.expected["tags"], old.region))
    assert plan.expected == target.expected
    assert apply_plan(plan, aws.s3(old.region), ACCOUNT).status == "refused"
    at(stub, old)
    stub_describe(stub, old)
    stub.add_response("get_bucket_tagging", old.calls[7].parameters["Tagging"], owner(old))    # read again just before the write
    stub.add_response("put_bucket_tagging", {}, plan.calls[0].parameters)
    stub.add_response("put_bucket_lifecycle_configuration", {}, plan.calls[1].parameters)
    stub_describe(stub, target)
    assert apply_plan(plan, aws.s3(old.region), ACCOUNT, confirm=old.bucket).status == "done"
    for specs in ([], ["off"]):
        at(stub, target)
        stub_describe(stub, target)
        change = plan_change(aws.s3, ACCOUNT, S, old.bucket, transitions=specs)
        assert change.expected == (old if specs else target).expected
        assert bool(change.calls) == bool(specs)
    stub.assert_no_pending_responses()


@pytest.mark.parametrize("specs", [("STANDARD_IA:29",), ("GLACIER:0",), ("GLACIER:90",),
                                   ("raw=ia", "raw/log=instant"), ("ia", "raw=ia"),
                                   ("*=ia",), ("other",), ("landing=ia",)])
def test_invalid_transitions(specs):
    with pytest.raises(PlanRefused, match="transition|choose|expiry|days|folder"):
        made(BucketRequest("sales", "exports", "dev", "internal", 90, "us-east-1", ("landing=30",), specs))


def test_transition_cli(aws):
    plan = made()
    at(aws.stub(), plan)
    stub_describe(aws.stub(), plan)
    code, out, _ = run(["change", plan.bucket, "--transition", "ia"], aws=aws, settings=S)
    assert code == 0 and "Standard-IA after 30 days" in out and "--confirm" in out
    with pytest.raises(SettingsError):
        from_dict({"transition_presets": {"soon": "STANDARD_IA:5"}})
