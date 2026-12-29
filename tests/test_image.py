"""The container image's entry point: install contract v1 (setup plan, setup apply, serve). Offline, stubbed AWS."""

import io
import json
import os
import stat

import pytest
from tidewater_s3 import image
from tidewater_s3.setup import POLICY_NAME, SETUP_ALLOWED, role_policy, trust_policy
from tidewater_s3.settings import from_dict
from tidewater_toolkit import testing as kit

ACCOUNT = kit.ACCOUNT
ROLE = f"arn:aws:iam::{ACCOUNT}:role/tidewater-buckets"
USER = "tidewater-s3-runner"
KEY_ID = "TESTKEYID0000000001"          # made up
KEY_TEXT = "made-up-text-for-tests-only"  # made up
CLOUD = {"access_key_id": "made-up", "secret_access_key": "made-up", "session_token": "made-up",
         "region": "us-east-1", "account_id": ACCOUNT}


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in list(os.environ):
        if k.startswith(("TW_S3_", "BUCKETS_", "AWS_")):
            monkeypatch.delenv(k)
    yield
    for k in list(os.environ):
        if k.startswith("TW_S3_"):
            os.environ.pop(k)


class Fake(kit.FakeAws):
    def __init__(self):
        super().__init__(ACCOUNT, allow=SETUP_ALLOWED)


def nothing_there(iam):
    iam.add_client_error("get_role", service_error_code="NoSuchEntity", http_status_code=404)
    iam.add_client_error("get_user", service_error_code="NoSuchEntity", http_status_code=404)


def all_there(iam, keys=(KEY_ID,)):
    settings = from_dict({"regions": ["us-east-1"]})
    role = {"Path": "/", "RoleName": "tidewater-buckets", "RoleId": "AROAEXAMPLEROLEID0001", "Arn": ROLE,
            "CreateDate": "2026-01-01", "AssumeRolePolicyDocument": json.dumps(trust_policy(settings, ACCOUNT))}
    iam.add_response("get_role", {"Role": role}, {"RoleName": "tidewater-buckets"})
    iam.add_response("get_role_policy", {"RoleName": "tidewater-buckets", "PolicyName": POLICY_NAME,
                                         "PolicyDocument": json.dumps(role_policy(settings, account=ACCOUNT))})
    iam.add_response("get_user", {"User": user()}, {"UserName": USER})
    iam.add_response("get_user_policy", {"UserName": USER, "PolicyName": image.RUNNER_POLICY,
                                         "PolicyDocument": json.dumps(image.runner_policy(ROLE))})
    iam.add_response("list_access_keys", {"AccessKeyMetadata": [
        {"UserName": USER, "AccessKeyId": k, "Status": "Active"} for k in keys]}, {"UserName": USER})


def user():
    return {"Path": "/", "UserName": USER, "UserId": "AIDAEXAMPLEUSERID0001",
            "Arn": f"arn:aws:iam::{ACCOUNT}:user/{USER}", "CreateDate": "2026-01-01"}


def run(args, doc, tmp_path, aws, check=lambda *a: ""):
    out = io.StringIO()
    code = image.main(args, stdin=io.StringIO(json.dumps(doc)), stdout=out, data=tmp_path,
                      access_for=lambda cloud: aws, check_key=check)
    return code, json.loads(out.getvalue())


def test_plan_on_an_empty_account_makes_the_role_and_the_runner(tmp_path):
    aws = Fake()
    nothing_there(aws.stubber("iam"))
    code, a = run(["setup", "plan"], {"contract": "v1", "step": "plan", "cloud": CLOUD}, tmp_path, aws)
    assert code == 0
    ops = [c["operation"] for c in a["plan"]["calls"]]
    assert ops == ["CreateRole", "PutRolePolicy", "CreateUser", "PutUserPolicy", "CreateAccessKey"]
    assert a["summary"][0] == "What this plan does:" and a["summary"][1].startswith("  - Make the narrow role")
    assert [s for s in a["summary"] if s.startswith("  - ")] and len([s for s in a["summary"] if s.startswith("  - ")]) == 5
    assert "Details, the exact AWS calls in order:" in a["summary"] and "  1. CreateRole: make the narrow role" in " ".join(a["summary"])
    assert "No monthly AWS cost" in a["cost"]
    policy = json.loads(a["plan"]["calls"][3]["parameters"]["PolicyDocument"])
    assert policy["Statement"] == [{"Sid": "SwitchToTheNarrowRoleOnly", "Effect": "Allow",
                                    "Action": "sts:AssumeRole", "Resource": ROLE}]
    assert list(tmp_path.iterdir()) == []  # a plan writes nothing


def test_apply_makes_the_plan_and_keeps_the_key_only_in_the_data_folder(tmp_path):
    aws = Fake()
    nothing_there(aws.stubber("iam"))
    _, a = run(["setup", "plan"], {"contract": "v1", "step": "plan", "cloud": CLOUD}, tmp_path, aws)
    aws = Fake()
    iam = aws.stubber("iam")
    nothing_there(iam)
    calls = a["plan"]["calls"]
    iam.add_response("create_role", {"Role": {"Path": "/", "RoleName": "tidewater-buckets", "RoleId": "AROAEXAMPLEROLEID0001",
                                              "Arn": ROLE, "CreateDate": "2026-01-01"}}, calls[0]["parameters"])
    iam.add_response("put_role_policy", {}, calls[1]["parameters"])
    iam.add_response("create_user", {"User": user()}, calls[2]["parameters"])
    iam.add_response("put_user_policy", {}, calls[3]["parameters"])
    iam.add_response("create_access_key", {"AccessKey": {"UserName": USER, "AccessKeyId": KEY_ID, "Status": "Active",
                                                         "SecretAccessKey": KEY_TEXT}}, {"UserName": USER})
    seen = []
    code, b = run(["setup", "apply"], {"contract": "v1", "step": "apply", "cloud": CLOUD, "plan": a["plan"]}, tmp_path,
                  aws, check=lambda *args: seen.append(args) or "")
    assert code == 0 and b["status"] == "done"
    assert KEY_TEXT not in json.dumps(b) and KEY_ID not in json.dumps(b)
    creds = tmp_path / "aws" / "credentials"
    assert KEY_TEXT in creds.read_text() and stat.S_IMODE(creds.stat().st_mode) == 0o600
    assert stat.S_IMODE((tmp_path / "aws").stat().st_mode) == 0o700
    assert (tmp_path / "settings.toml").read_text() == f'role_arn = "{ROLE}"\nregions = ["us-east-1"]\n'
    assert image.saved_key_id(tmp_path) == KEY_ID
    assert seen[0][1:] == (ROLE, "us-east-1", ACCOUNT)
    iam.assert_no_pending_responses()


def test_second_run_finds_everything_and_makes_nothing(tmp_path):
    image.write_private(tmp_path / "aws" / "credentials",
                        f"[default]\naws_access_key_id = {KEY_ID}\naws_secret_access_key = {KEY_TEXT}\n")
    image.write_private(tmp_path / "settings.toml", f'role_arn = "{ROLE}"\nregions = ["us-east-1"]\n')
    aws = Fake()
    all_there(aws.stubber("iam"))
    code, a = run(["setup", "plan"], {"contract": "v1", "step": "plan", "cloud": CLOUD}, tmp_path, aws)
    assert code == 0 and a["plan"]["calls"] == []
    assert any("key is kept" in line for line in a["summary"])


def test_a_runner_with_two_other_keys_is_refused_at_apply(tmp_path):
    aws = Fake()
    all_there(aws.stubber("iam"), keys=("TESTKEYID0000000002", "TESTKEYID0000000003"))
    code, a = run(["setup", "plan"], {"contract": "v1", "step": "plan", "cloud": CLOUD}, tmp_path, aws)
    assert code == 0 and any("two access keys" in line for line in a["summary"])
    aws = Fake()
    all_there(aws.stubber("iam"), keys=("TESTKEYID0000000002", "TESTKEYID0000000003"))
    code, b = run(["setup", "apply"], {"contract": "v1", "step": "apply", "cloud": CLOUD, "plan": a["plan"]},
                  tmp_path, aws)
    assert code == 1 and "two access keys" in b["message"]


def test_apply_refuses_a_plan_that_no_longer_fits(tmp_path):
    aws = Fake()
    nothing_there(aws.stubber("iam"))
    code, b = run(["setup", "apply"], {"contract": "v1", "step": "apply", "cloud": CLOUD,
                                       "plan": {"account_id": ACCOUNT, "calls": []}}, tmp_path, aws)
    assert code == 1 and "show the plan again" in b["message"]


def test_wrong_account_and_missing_sign_in_are_plain_messages(tmp_path):
    aws = Fake()
    code, b = run(["setup", "plan"], {"contract": "v1", "step": "plan", "cloud": {**CLOUD, "account_id": "444455556666"}},
                  tmp_path, aws)
    assert code == 1 and "another AWS account" in b["message"]
    code, b = run(["setup", "plan"], {"contract": "v1", "step": "plan", "cloud": None}, tmp_path, aws)
    assert code == 1 and "sign-in first" in b["message"]
    code, b = run(["setup", "plan"], {"contract": "v2", "step": "plan", "cloud": CLOUD}, tmp_path, aws)
    assert code == 1 and "contract v1" in b["message"]


def test_a_failed_read_says_why_without_details(tmp_path):
    aws = Fake()
    aws.stubber("iam").add_client_error("get_role", service_error_code="AccessDenied", http_status_code=403)
    code, b = run(["setup", "plan"], {"contract": "v1", "step": "plan", "cloud": CLOUD}, tmp_path, aws)
    assert code == 1 and "AccessDenied" not in b["message"] and "manage IAM" in b["message"]


def test_serve_before_setup_says_so(tmp_path, capsys):
    assert image.main(["serve"], data=tmp_path) == 1
    assert "not set up yet" in capsys.readouterr().err


def test_container_settings_win_and_point_aws_at_the_data_folder(tmp_path):
    image.write_private(tmp_path / "settings.toml", f'role_arn = "{ROLE}"\nregions = ["eu-west-1"]\nplugin_id = "x"\n')
    s = image.load(tmp_path, "us-east-1")
    assert s.plugin_id == "s3" and s.serve_host == "0.0.0.0" and s.serve_port == 8080
    assert s.token_file == "/run/tidewater/console.token" and s.state_dir == str(tmp_path / "state")
    assert s.regions == ("eu-west-1",) and s.role_arn == ROLE
    env = image.container_env(tmp_path)
    assert env["AWS_SHARED_CREDENTIALS_FILE"] == str(tmp_path / "aws" / "credentials")


def test_version_and_usage(tmp_path):
    out = io.StringIO()
    assert image.main(["--version"], stdout=out, data=tmp_path) == 0 and "contract v1" in out.getvalue()
    out = io.StringIO()
    assert image.main(["setup", "destroy"], stdout=out, data=tmp_path) == 2


def test_setup_refuses_a_sign_in_for_another_account_than_the_settings(tmp_path):
    """The account guard (tests/test_account_guard.py has the rest)."""
    other = ROLE.replace(ACCOUNT, "444455556666")
    image.write_private(tmp_path / "settings.toml", f'role_arn = "{other}"\nregions = ["us-east-1"]\n')
    fake = Fake()
    doc = {"cloud": {"region": "us-east-1", "account_id": ACCOUNT}}
    for step in (image.setup_plan, image.setup_apply):
        with pytest.raises(image.SetupFailed, match="another AWS account than the one this install's settings name"):
            step(doc, tmp_path, fake)
