import io
import json

from conftest import ACCOUNT, FakeAws, owner, stub_calls, stub_describe
from tidewater_s3.cli import main
from tidewater_s3.plan import Plan
from tidewater_s3.recipe import BucketRequest, build_plan
from tidewater_s3.settings import Settings

NEW = ["new", "--owner", "sales", "--purpose", "exports", "--environment", "dev", "--sensitivity", "internal",
       "--retention", "standard"]


def run(argv, aws=None):
    out, err = io.StringIO(), io.StringIO()
    code = main(argv, aws=aws or FakeAws(), out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def test_new_is_a_dry_run_and_json_shows_the_exact_calls():
    code, out, _ = run([*NEW, "--offline", "--json"])
    doc = json.loads(out)
    assert code == 0 and doc["status"] == "planned"
    assert doc["plan"]["account_id"] == "<account-id>"
    assert doc["plan"]["request"]["retention_days"] == 365
    assert doc["plan"]["calls"][0]["operation"] == "CreateBucket"


def test_new_text_uses_the_signed_in_account():
    code, out, _ = run(NEW)
    assert code == 0 and "sales-dev-use1-ab12" in out and "Nothing has been made yet." in out and "--code ab12" in out


def test_new_without_aws_access_says_how_to_plan_offline():
    code, out, _ = run([*NEW, "--json"], aws=FakeAws(account=None))
    doc = json.loads(out)
    assert code == 1 and doc["error"] == "aws" and "--offline" in doc["message"]


def test_refused_request_lists_problems():
    code, out, _ = run(["new", "--owner", "X", "--purpose", "exports", "--environment", "dev",
                        "--sensitivity", "restricted", "--retention", "30", "--json"])
    doc = json.loads(out)
    assert code == 1 and doc["status"] == "error" and set(doc["problems"]) == {"owner"}
    code, _, err = run(["new", "--owner", "sales", "--purpose", "exports", "--environment", "dev",
                        "--sensitivity", "restricted", "--retention", "30"])
    assert code == 1 and "encryption key" in err


def test_plan_file_then_apply(tmp_path):
    f = tmp_path / "p.json"
    code, out, _ = run([*NEW, "--offline", "--plan-file", str(f)])
    assert code == 0 and f.exists() and "tw-s3 apply" in out

    bound = Plan.read(f).with_account(ACCOUNT)
    aws = FakeAws()
    stub = aws.stub()
    stub.add_client_error("get_bucket_location", service_error_code="NoSuchBucket", http_status_code=404,
                          expected_params=owner(bound))
    stub_calls(stub, bound)
    stub_describe(stub, bound)
    code, out, _ = run(["apply", str(f), "--json"], aws=aws)
    doc = json.loads(out)
    assert code == 0 and doc["status"] == "done" and doc["result"]["bucket"] == bound.bucket


def test_apply_refuses_an_edited_plan(tmp_path):
    f = tmp_path / "p.json"
    data = build_plan(BucketRequest("sales", "exports", "dev", "internal", 90), Settings(), ACCOUNT).to_dict()
    data["calls"][4]["parameters"]["VersioningConfiguration"]["Status"] = "Suspended"
    f.write_text(json.dumps(data))
    code, out, _ = run(["apply", str(f), "--json"])
    assert code == 1 and json.loads(out)["error"] == "plan"


def test_new_apply_in_one_step():
    aws = FakeAws()
    plan = build_plan(BucketRequest("sales", "exports", "dev", "internal", 365,
                                    transitions=("INTELLIGENT_TIERING:0",)), Settings(), ACCOUNT)   # the default storage
    stub = aws.stub()
    stub.add_client_error("get_bucket_location", service_error_code="NoSuchBucket", http_status_code=404,
                          expected_params=owner(plan))
    stub_calls(stub, plan)
    stub_describe(stub, plan, change={"get_bucket_encryption": RuntimeError("ServerSideEncryptionConfigurationNotFoundError")})
    code, out, _ = run([*NEW, "--apply"], aws=aws)
    assert code == 3 and "Result: differs" in out and "encryption" in out


def test_check_exit_codes():
    aws = FakeAws()
    aws.stub().add_response("list_buckets", {"Buckets": []}, {"MaxBuckets": 1000})
    aws.stub().add_response("list_directory_buckets", {"Buckets": []}, {})
    code, out, _ = run(["check", "--json"], aws=aws)
    assert code == 0 and json.loads(out)["status"] == "clean"


def test_settings_command_and_bad_settings(tmp_path):
    code, out, _ = run(["settings", "--json"])
    assert code == 0 and json.loads(out)["managed_by"] == "tidewater-s3"
    bad = tmp_path / "s.toml"
    bad.write_text("regions = []")
    code, out, _ = run(["settings", "--settings", str(bad), "--json"])
    assert code == 1 and json.loads(out)["error"] == "settings"


def test_new_takes_a_name_of_your_own():
    code, out, _ = run(["new", "--owner", "sales", "--purpose", "exports", "--environment", "dev",
                        "--sensitivity", "internal", "--retention", "30", "--name", "my-own-bucket",
                        "--offline", "--json"])
    assert code == 0 and json.loads(out)["plan"]["bucket"] == "my-own-bucket"
    code, out, _ = run(["new", "--owner", "sales", "--purpose", "exports", "--environment", "dev",
                        "--sensitivity", "internal", "--retention", "30", "--name", "Bad_Name", "--offline", "--json"])
    assert code == 1 and "name" in json.loads(out)["problems"]
