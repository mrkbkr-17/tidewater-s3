"""B4: setup (the narrow role, keys, log buckets; dry run by default), install (console ensure)."""

import io
import json

import pytest
from tidewater_s3 import cli
from tidewater_s3.aws import ALLOWED
from tidewater_s3.settings import from_dict, SettingsError
from tidewater_s3.setup import (
    ACCOUNT_IAM_ACTION, DENIED, IAM_ACTION, TABLES_IAM_ACTION, TABLES_NEVER, NEW_KEY, POLICY_NAME, SETUP_ALLOWED, apply_setup, plan_setup, role_policy, trust_policy,
)
from tidewater_s3.lens import lens_config, lens_statement
from tidewater_s3.tiering import inventory_statement
from tidewater_toolkit import testing as kit

ACCOUNT = kit.ACCOUNT
S = from_dict({"regions": ["us-east-1", "eu-west-1"]})


class SetupFake(kit.FakeAws):
    def __init__(self):
        super().__init__(ACCOUNT, allow=SETUP_ALLOWED)


def missing(stubber, method, code="NoSuchEntity", params=None):
    stubber.add_client_error(method, service_error_code=code, http_status_code=404, expected_params=params)


def run(argv, aws=None):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(argv, aws=aws, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def test_the_role_may_make_every_call_the_tool_makes_and_never_objects():
    assert set(IAM_ACTION) == set(ALLOWED["s3"])
    policy = role_policy(managed=["b-one"])
    allowed = {a for st in policy["Statement"] if st["Effect"] == "Allow" for a in st["Action"]}
    assert allowed == {"cloudtrail:LookupEvents", "s3express:CreateBucket", "s3express:DeleteBucket",
        "s3express:GetBucketPolicy", "s3express:PutBucketPolicy", "s3express:TagResource", "s3express:ListTagsForResource",
        "s3express:GetEncryptionConfiguration", "s3express:PutEncryptionConfiguration",
        "s3express:GetLifecycleConfiguration", "s3express:PutLifecycleConfiguration"} | set(IAM_ACTION.values()) | {f"cloudwatch:{op}" for op in ALLOWED["cloudwatch"]} | {
        "sqs:GetQueueUrl", "sns:GetTopicAttributes", "lambda:GetFunctionConcurrency", "events:DescribeRule", "ec2:DescribeVpcs", "iam:ListRoles", "iam:ListUsers"} | {
        # Who can open this bucket needs these; all read only.
        "iam:GetAccountAuthorizationDetails", "iam:SimulatePrincipalPolicy", "kms:DescribeKey", "kms:GetKeyPolicy", "kms:ListGrants"} | {
        f"backup:{op}" for op in ALLOWED["backup"]} | {"backup:TagResource", "iam:PassRole", "iam:GetRole"} | {
        "access-analyzer:ListAnalyzers", "access-analyzer:ListFindings", "access-analyzer:GetFinding"} | {
        ACCOUNT_IAM_ACTION.get(op, f"s3:{op}") for op in ALLOWED["s3control"]} | {
        a for op in ALLOWED["s3tables"] + ALLOWED["glue"] for a in TABLES_IAM_ACTION[op]}
    assert set(TABLES_IAM_ACTION) == set(ALLOWED["s3tables"] + ALLOWED["glue"])
    assert set(TABLES_NEVER).isdisjoint(allowed)
    deny = next(st for st in policy["Statement"] if st["Effect"] == "Deny")
    assert {"s3:GetObject*", "s3:PutObject*", "s3:DeleteObject*", "s3:PutBucketAcl"} <= set(deny["Action"])
    assert not any(a.startswith(("s3:GetObject", "s3:PutObject", "s3:DeleteObject")) for a in allowed)
    assert set(DENIED).isdisjoint(allowed)


def test_the_only_object_reads_are_the_storage_lens_report_the_access_logs_and_inventory_manifests():
    s = from_dict({"regions": ["us-east-1"], "access_log_buckets": {"us-east-1": "demo-logs"}})
    policy = role_policy(s, managed=["b-one"])
    st = {x.get("Sid"): x for x in policy["Statement"]}
    folder = "arn:aws:s3:::demo-logs/storage-lens/StorageLens/*"
    assert st["ReadStorageLensReport"] == {"Sid": "ReadStorageLensReport", "Effect": "Allow",
                                           "Action": ["s3:GetObject"], "Resource": [folder]}
    assert st["ListStorageLensReport"]["Condition"] == {"StringLike": {"s3:prefix": "storage-lens/StorageLens/*"}}
    # The access logs' s3/ folder (the Forgotten tile's counts) is the other.
    logs = "arn:aws:s3:::demo-logs/s3/*"
    assert st["ReadAccessLogs"] == {"Sid": "ReadAccessLogs", "Effect": "Allow", "Action": ["s3:GetObject"],
                                    "Resource": [logs]}
    assert st["ListAccessLogs"]["Condition"] == {"StringLike": {"s3:prefix": "s3/*"}}
    # And the inventory reports' manifests, never the lists beside them.
    manifests = "arn:aws:s3:::demo-logs/inventory/*/tw-s3-inventory/*/manifest.json"
    assert st["ReadInventoryManifests"] == {"Sid": "ReadInventoryManifests", "Effect": "Allow",
                                            "Action": ["s3:GetObject"], "Resource": [manifests]}
    assert st["ListInventoryReports"]["Condition"] == {"StringLike": {"s3:prefix": "inventory/*"}}
    assert st["NeverReadObjects"]["NotResource"] == [folder, logs, manifests] and "Resource" not in st["NeverReadObjects"]
    assert "s3:GetObject*" in st["NeverReadObjects"]["Action"]
    assert {"s3:PutObject*", "s3:DeleteObject*"} <= set(st["NeverObjectsOrAcls"]["Action"])
    assert st["NeverObjectsOrAcls"]["Resource"] == "*"
    assert st["FreeStorageLensReport"]["Resource"] == "arn:aws:s3:*:*:storage-lens/tw-s3-free"
    # No other statement allows an object action.
    others = [x for x in policy["Statement"] if x["Effect"] == "Allow" and x.get("Sid") not in ("ReadStorageLensReport", "ReadAccessLogs", "ReadInventoryManifests")]
    assert not any(a.startswith(("s3:GetObject", "s3:PutObject", "s3:DeleteObject")) for x in others for a in x["Action"])


def test_trust_is_this_account_unless_set():
    assert trust_policy(S, ACCOUNT)["Statement"][0]["Principal"] == {"AWS": f"arn:aws:iam::{ACCOUNT}:root"}
    s = from_dict({"role_trusted": [f"arn:aws:iam::{ACCOUNT}:role/ops", f"arn:aws:iam::{ACCOUNT}:role/ci"]})
    assert trust_policy(s, ACCOUNT)["Statement"][0]["Principal"]["AWS"] == [
        f"arn:aws:iam::{ACCOUNT}:role/ops", f"arn:aws:iam::{ACCOUNT}:role/ci"]


def test_offline_plan_makes_everything_and_says_the_settings():
    plan = plan_setup(S, None, None, kms=True, log_buckets=True)
    ops = [c.operation for c in plan.calls]
    assert ops[:2] == ["CreateRole", "PutRolePolicy"]
    assert ops.count("CreateKey") == 2 and ops.count("CreateBucket") == 2
    assert set(plan.settings_lines) == {"role_arn", "kms_keys", "access_log_buckets"}
    eu = next(c for c in plan.calls if c.operation == "CreateBucket" and c.region == "eu-west-1")
    assert eu.parameters["CreateBucketConfiguration"] == {"LocationConstraint": "eu-west-1"}
    us = next(c for c in plan.calls if c.operation == "CreateBucket" and c.region == "us-east-1")
    assert "CreateBucketConfiguration" not in us.parameters


def test_regions_already_set_are_left_alone():
    s = from_dict({"regions": ["us-east-1"], "kms_keys": {"us-east-1": f"arn:aws:kms:us-east-1:{ACCOUNT}:key/abc"},
                   "access_log_buckets": {"us-east-1": "my-logs"}})
    plan = plan_setup(s, None, ACCOUNT, kms=True, log_buckets=True)
    # Offline, the free daily report cannot be looked up, so the plan turns it on (on by default).
    assert [c.operation for c in plan.calls] == ["CreateRole", "PutRolePolicy", "PutStorageLensConfiguration"]
    assert len(plan.already) == 2


def test_second_run_makes_nothing():
    aws = SetupFake()
    iam = aws.stubber("iam")
    role = {"Path": "/", "RoleName": "tidewater-buckets", "RoleId": "AROAEXAMPLEROLEID0001",
            "Arn": f"arn:aws:iam::{ACCOUNT}:role/tidewater-buckets", "CreateDate": "2026-01-01",
            "AssumeRolePolicyDocument": json.dumps(trust_policy(S, ACCOUNT))}
    iam.add_response("get_role", {"Role": role}, {"RoleName": "tidewater-buckets"})
    iam.add_response("get_role_policy", {"RoleName": "tidewater-buckets", "PolicyName": POLICY_NAME,
                                         "PolicyDocument": json.dumps(role_policy(account=ACCOUNT))},
                     {"RoleName": "tidewater-buckets", "PolicyName": POLICY_NAME})
    iam.add_response("list_attached_role_policies", {"AttachedPolicies": [], "IsTruncated": False},
                     {"RoleName": "tidewater-buckets"})
    iam.add_response("list_role_policies", {"PolicyNames": [POLICY_NAME], "IsTruncated": False},
                     {"RoleName": "tidewater-buckets"})
    for region in ("us-east-1", "eu-west-1"):
        aws.stubber("kms", region).add_response("list_aliases", {"Aliases": [
            {"AliasName": "alias/tidewater-buckets", "TargetKeyId": "1234abcd-12ab-34cd-56ef-1234567890ab"}]}, {})
        name = f"s3-access-logs-{ACCOUNT}-{region}"
        aws.stubber("s3", region).add_response("get_bucket_tagging", {"TagSet": [
            {"Key": "ManagedBy", "Value": "tidewater-buckets/setup"}]}, {"Bucket": name, "ExpectedBucketOwner": ACCOUNT})
        policy = {"Version": "2012-10-17", "Statement": [inventory_statement(name, ACCOUNT, "inventory")]}
        if region == "us-east-1":   # the default region also holds Storage Lens's free daily report
            policy["Statement"].append(lens_statement(name, ACCOUNT, region, "storage-lens"))
        aws.stubber("s3", region).add_response("get_bucket_policy", {"Policy": json.dumps(policy)},
                                               {"Bucket": name, "ExpectedBucketOwner": ACCOUNT})
    aws.stubber("s3control", "us-east-1").add_response(
        "get_storage_lens_configuration",
        {"StorageLensConfiguration": lens_config(ACCOUNT, f"s3-access-logs-{ACCOUNT}-us-east-1", "storage-lens")},
        {"ConfigId": "tw-s3-free", "AccountId": ACCOUNT})
    plan = plan_setup(S, aws.client, ACCOUNT, kms=True, log_buckets=True)
    assert plan.calls == [] and len(plan.already) == 10 and plan.refused == []


def test_loosened_role_permissions_are_put_back_and_foreign_log_bucket_refused():
    aws = SetupFake()
    iam = aws.stubber("iam")
    role = {"Path": "/", "RoleName": "tidewater-buckets", "RoleId": "AROAEXAMPLEROLEID0001",
            "Arn": f"arn:aws:iam::{ACCOUNT}:role/tidewater-buckets", "CreateDate": "2026-01-01",
            "AssumeRolePolicyDocument": json.dumps(trust_policy(S, ACCOUNT))}
    iam.add_response("get_role", {"Role": role}, {"RoleName": "tidewater-buckets"})
    wide = {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "s3:*", "Resource": "*"}]}
    iam.add_response("get_role_policy", {"RoleName": "tidewater-buckets", "PolicyName": POLICY_NAME,
                                         "PolicyDocument": json.dumps(wide)},
                     {"RoleName": "tidewater-buckets", "PolicyName": POLICY_NAME})
    s = from_dict({"regions": ["us-east-1"]})
    name = f"s3-access-logs-{ACCOUNT}-us-east-1"
    missing(aws.stubber("s3"), "get_bucket_tagging", "NoSuchTagSet", {"Bucket": name, "ExpectedBucketOwner": ACCOUNT})
    plan = plan_setup(s, aws.client, ACCOUNT, log_buckets=True)
    # Settings > S3's role line: what the live role has that this version would not give, and what it lacks.
    assert plan.role_check["exists"] and plan.role_check["drops"] == ["s3:*"] and "s3:CreateBucket" in plan.role_check["adds"]
    assert [c.operation for c in plan.calls] == ["PutRolePolicy"]
    assert "put back" in plan.calls[0].purpose
    assert plan.refused and "this setup made it" in plan.refused[0]
    assert "access_log_buckets" not in plan.settings_lines


def test_apply_fills_the_new_key_into_the_calls_after_it():
    s = from_dict({"regions": ["eu-west-1"]})
    plan = plan_setup(s, None, ACCOUNT, kms=True)
    aws = SetupFake()
    iam = aws.stubber("iam")
    for call in plan.calls[:2]:
        iam.add_response({"CreateRole": "create_role", "PutRolePolicy": "put_role_policy"}[call.operation],
                         {"Role": {"Path": "/", "RoleName": "tidewater-buckets", "RoleId": "AROAEXAMPLEROLEID0001",
                                   "Arn": f"arn:aws:iam::{ACCOUNT}:role/tidewater-buckets",
                                   "CreateDate": "2026-01-01"}} if call.operation == "CreateRole" else {},
                         call.parameters)
    kms = aws.stubber("kms", "eu-west-1")
    key = "1234abcd-12ab-34cd-56ef-1234567890ab"
    kms.add_response("create_key", {"KeyMetadata": {"KeyId": key}}, plan.calls[2].parameters)
    kms.add_response("enable_key_rotation", {}, {"KeyId": key})
    kms.add_response("create_alias", {}, {"AliasName": "alias/tidewater-buckets", "TargetKeyId": key})
    result = apply_setup(plan, aws.client, ACCOUNT)
    assert result.status == "done", result.message
    assert NEW_KEY not in json.dumps([c.parameters for c in plan.calls[:3]])
    for st in aws.stubbers.values():
        st.assert_no_pending_responses()


def test_apply_stops_at_a_failure_and_refuses_another_account():
    plan = plan_setup(S, None, ACCOUNT)
    aws = SetupFake()
    aws.stubber("iam").add_client_error("create_role", service_error_code="AccessDenied", http_status_code=403)
    result = apply_setup(plan, aws.client, ACCOUNT)
    assert result.status == "failed" and len(result.calls) == 1 and "missing a permission" in result.message
    assert apply_setup(plan, aws.client, "444455556666").status == "refused"


def test_setup_command_is_a_dry_run_by_default_and_offline_cannot_apply():
    code, out, _ = run(["setup", "--offline", "--kms"])
    assert code == 0 and "Dry run" in out and "named alias/tidewater-buckets" in out
    code, out, _ = run(["setup", "--offline", "--json"])
    doc = json.loads(out)
    assert doc["status"] == "planned" and doc["plan"]["calls"][0]["operation"] == "CreateRole"
    assert isinstance(doc["plan"]["calls"][1]["parameters"]["PolicyDocument"], dict)
    code, out, _ = run(["setup", "--offline", "--apply", "--json"])
    assert code == 1 and json.loads(out)["error"] == "aws"


@pytest.mark.usefixtures("role_named")
def test_setup_command_reads_then_applies():
    aws = SetupFake()
    iam = aws.stubber("iam")
    missing(iam, "get_role", params={"RoleName": "tidewater-buckets"})
    plan = plan_setup(from_dict({"role_trusted": [f"arn:aws:iam::{ACCOUNT}:role/people"]}), None, ACCOUNT)
    iam.add_response("create_role", {"Role": {"Path": "/", "RoleName": "tidewater-buckets",
                                              "RoleId": "AROAEXAMPLEROLEID0001",
                                              "Arn": f"arn:aws:iam::{ACCOUNT}:role/tidewater-buckets",
                                              "CreateDate": "2026-01-01"}}, plan.calls[0].parameters)
    iam.add_response("put_role_policy", {}, plan.calls[1].parameters)
    code, out, _ = run(["setup", "--apply", "--json"], aws=aws)
    doc = json.loads(out)
    assert code == 0 and doc["status"] == "done"
    assert doc["plan"]["settings"]["role_arn"] == f"arn:aws:iam::{ACCOUNT}:role/tidewater-buckets"


def test_role_arn_setting_is_checked():
    assert from_dict({"role_arn": f"arn:aws:iam::{ACCOUNT}:role/tidewater-buckets"}).role_arn
    with pytest.raises(SettingsError):
        from_dict({"role_arn": "tidewater-buckets"})
    with pytest.raises(SettingsError):
        from_dict({"kms_alias": "alias/aws/s3"})
    with pytest.raises(SettingsError):
        from_dict({"log_bucket_pattern": "logs-{region}"})


@pytest.fixture
def fake_console(tmp_path):
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    plugins = tmp_path / "plugins.d"
    answer = json.dumps({"contract": "v1", "version": "0.1.0", "plugins_dir": str(plugins)}).encode()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200 if self.path == "/v1/console.json" else 404)
            self.end_headers()
            if self.path == "/v1/console.json":
                self.wfile.write(answer)

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", plugins
    server.shutdown()
    server.server_close()


def test_install_plugs_into_a_running_console(tmp_path, fake_console, monkeypatch):
    url, plugins = fake_console
    monkeypatch.setenv("TIDEWATER_CONSOLE_PLUGINS_DIR", str(plugins))       # a folder outside ~/.config has to be named
    settings = tmp_path / "s.toml"
    settings.write_text(f'token_file = "{tmp_path}/tok"\nserve_port = 21105\n')
    code, out, _ = run(["install", "--settings", str(settings), "--console-url", url])
    assert code == 0 and "dry run" in out and not plugins.exists() and not (tmp_path / "tok").exists()
    code, out, _ = run(["install", "--settings", str(settings), "--console-url", url, "--apply", "--json",
                        "--dir", str(tmp_path / "units")])
    doc = json.loads(out)
    assert code == 0 and doc["status"] == "done"
    assert json.loads((plugins / "buckets.json").read_text()) == {
        "id": "buckets", "base_url": "http://127.0.0.1:21105", "manifest": "/v1/plugin.json",
        "token_file": f"{tmp_path}/tok"}
    unit = (tmp_path / "units" / "buckets-serve.service").read_text()
    assert f"tw-s3 serve --settings {settings.resolve()}" in unit
    code, out, _ = run(["install", "--settings", str(settings), "--console-url", url, "--apply", "--json"])
    assert code == 0 and json.loads(out)["status"] == "unchanged"


def test_install_sample_plugs_in_under_the_id_serve_sample_answers_as(tmp_path, fake_console, monkeypatch):
    # serve --sample answers as s3-sample; install must plug in under that id, or the console's token is refused.
    from tidewater_s3.sample import Sample
    from tidewater_s3.settings import load_settings
    url, plugins = fake_console
    monkeypatch.setenv("TIDEWATER_CONSOLE_PLUGINS_DIR", str(plugins))
    settings = tmp_path / "s.toml"
    settings.write_text(f'token_file = "{tmp_path}/tok"\nserve_port = 21105\n')
    code, out, _ = run(["install", "--sample", "--settings", str(settings), "--console-url", url, "--apply", "--json",
                        "--dir", str(tmp_path / "units")])
    assert code == 0 and json.loads(out)["status"] == "done", out
    served = Sample(load_settings(str(settings)), folder=tmp_path / "state")
    try:
        sid = served.settings.plugin_id
    finally:
        served.close()
    assert sid == "s3-sample" and not (plugins / "buckets.json").exists()
    assert json.loads((plugins / f"{sid}.json").read_text())["id"] == sid
    unit = (tmp_path / "units" / f"{sid}-serve.service").read_text()
    assert f"tw-s3 serve --sample --settings {settings.resolve()}" in unit
    # The setting sample = true does the same, with no flag.
    on = tmp_path / "on.toml"
    on.write_text(f'token_file = "{tmp_path}/tok"\nserve_port = 21105\nsample = true\n')
    code, out, _ = run(["install", "--settings", str(on), "--console-url", url, "--json"])
    assert code == 0 and f"{sid}.json" in out and "buckets.json" not in out, out


def test_install_with_no_console_and_no_console_command(tmp_path):
    settings = tmp_path / "s.toml"
    settings.write_text(f'token_file = "{tmp_path}/tok"\nconsole_start = ["no-such-console-command-here"]\n')
    code, out, _ = run(["install", "--settings", str(settings), "--console-url", "http://127.0.0.1:9", "--apply",
                        "--json"])
    doc = json.loads(out)
    assert code == 1 and doc["status"] == "needs-console"


@pytest.mark.parametrize("state", ["missing", "partial", "complete", "denied"])
def test_account_public_block(state):
    aws = SetupFake()
    missing(aws.stubber("iam"), "get_role")
    control = aws.stubber("s3control")
    params = {"AccountId": ACCOUNT}
    flags = {"BlockPublicAcls": True, "IgnorePublicAcls": True,
             "BlockPublicPolicy": True, "RestrictPublicBuckets": True}
    if state in ("missing", "denied"):
        missing(control, "get_public_access_block",
                "AccessDenied" if state == "denied" else "NoSuchPublicAccessBlockConfiguration", params)
    else:
        control.add_response("get_public_access_block", {"PublicAccessBlockConfiguration": {
            **flags, "IgnorePublicAcls": state == "complete"}}, params)
    if state == "denied":
        from botocore.exceptions import ClientError
        with pytest.raises(ClientError, match="AccessDenied"):
            plan_setup(S, aws.client, ACCOUNT, block_public_access=True)
        return
    plan = plan_setup(S, aws.client, ACCOUNT, block_public_access=True)
    plan.calls = [c for c in plan.calls if c.service == "s3control"]
    if state == "complete":
        assert not plan.calls and plan.already
        return
    expected = {**params, "PublicAccessBlockConfiguration": flags}
    assert [c.parameters for c in plan.calls] == [expected]
    control.add_response("put_public_access_block", {}, expected)
    assert apply_setup(plan, aws.client, ACCOUNT).status == "done"
    control.assert_no_pending_responses()


def test_offline_account_block_and_regional_logs():
    code, out, _ = run(["setup", "--offline", "--block-public-access"])
    assert code == 0 and "across all regions" in out and "Dry run" in out
    plan = plan_setup(from_dict({"account_regional_names": True}), None, ACCOUNT, log_buckets=True)
    create = next(c.parameters for c in plan.calls if c.operation == "CreateBucket")
    assert create["BucketNamespace"] == "account-regional"
    assert create["Bucket"].endswith(f"-{ACCOUNT}-us-east-1-an")



def test_request_metrics_only_on_the_buckets_setup_found():
    def stmts(policy, action):
        return [st for st in policy["Statement"] if action in st.get("Action", [])]
    assert stmts(role_policy(), "s3:PutMetricsConfiguration") == []          # offline: nowhere
    only = stmts(role_policy(managed=["b-two", "b-one"]), "s3:PutMetricsConfiguration")
    assert len(only) == 1 and only[0]["Resource"] == ["arn:aws:s3:::b-one", "arn:aws:s3:::b-two"]


def test_setup_finds_the_managed_buckets_by_their_tag():
    from tidewater_s3.setup import _managed_buckets
    aws = kit.FakeAws(kit.ACCOUNT, allow=SETUP_ALLOWED)
    s3 = aws.stubber("s3", "us-east-1")
    s3.add_response("list_buckets", {"Buckets": [{"Name": "mine"}, {"Name": "theirs"}, {"Name": "bare"}]}, {"MaxBuckets": 1000})
    s3.add_response("get_bucket_tagging", {"TagSet": [{"Key": "ManagedBy", "Value": "tidewater-buckets"}]},
                    {"Bucket": "mine", "ExpectedBucketOwner": kit.ACCOUNT})
    s3.add_response("get_bucket_tagging", {"TagSet": [{"Key": "ManagedBy", "Value": "someone-else"}]},
                    {"Bucket": "theirs", "ExpectedBucketOwner": kit.ACCOUNT})
    s3.add_client_error("get_bucket_tagging", service_error_code="NoSuchTagSet", http_status_code=404,
                        expected_params={"Bucket": "bare", "ExpectedBucketOwner": kit.ACCOUNT})
    assert _managed_buckets(from_dict({}), aws.client, kit.ACCOUNT) == ["mine"]
    s3.assert_no_pending_responses()
