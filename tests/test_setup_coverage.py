"""tw-s3 setup's plan and apply paths against an in-memory AWS (no AWS calls): every optional part, the plan made
again after apply (read-back: nothing left to do), and each refusal and read error."""

from __future__ import annotations

import json
from typing import Any

import pytest
from tidewater_toolkit.aws import NO_PERMISSION
from botocore.exceptions import ClientError
from tidewater_s3.settings import from_dict
from tidewater_s3.setup import (
    BACKUP_POLICIES, NEW_KEY, POLICY_NAME, REPLICATION_POLICY_NAME, SETUP_ALLOWED, _same_trust,
    apply_setup, managed_that_fit, plan_org_role, plan_setup, role_policy, settings_text, trust_policy,
)
from tidewater_toolkit import testing as kit
from tidewater_toolkit.aws import GuardedClient, allow_list
from tidewater_toolkit.plan import ACCOUNT_PLACEHOLDER

try:
    import tomllib
except ImportError:  # pragma: no cover
    import tomli as tomllib

ACCOUNT = kit.ACCOUNT
REGIONS = ["us-east-1", "eu-west-1"]
S = from_dict({"regions": REGIONS})
MANY_BUCKETS = 400          # managed buckets, more than setup's own role can name
ALL = dict(kms=True, log_buckets=True, block_public_access=True, backups=True, cost_tags=True, replication=True)


def err(code: str, op: str = "Call") -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": "made up"}}, op)


class FakeAws:
    """A small AWS in memory: what setup reads and writes, per service. fail[(service, method)] = code makes
    that call raise; the tool's allow-list stands in front of every client as in real use."""

    def __init__(self, account: str = ACCOUNT) -> None:
        self.account = account
        self.roles: dict[str, dict[str, Any]] = {}
        self.buckets: dict[str, dict[str, Any]] = {}
        self.public_block: dict[str, bool] | None = None
        self.lens: dict[str, Any] | None = None
        self.keys: dict[str, list[str]] = {}            # region -> key ids
        self.aliases: dict[str, dict[str, str]] = {}    # region -> alias -> key id
        self.vaults: set[tuple[str, str]] = set()
        self.cost_tags: dict[str, str] = {"Owner": "Inactive", "Project": "Inactive"}
        self.fail: dict[tuple[str, str], str] = {}
        self.page_size = 1000
        self.made: list[tuple[str, str, str]] = []      # (service, region, method) of each write
        self.allowed = allow_list(SETUP_ALLOWED)

    def client(self, service: str, region: str) -> Any:
        return GuardedClient(_Client(self, service, region), service, self.allowed[service])


class _Client:
    def __init__(self, aws: FakeAws, service: str, region: str) -> None:
        self.aws, self.service, self.region = aws, service, region

    def __getattr__(self, method: str) -> Any:
        impl = getattr(self, f"_{self.service}_{method}")

        def call(**kw: Any) -> Any:
            code = self.aws.fail.get((self.service, method))
            if code:
                raise err(code, method)
            if not method.startswith(("get_", "list_", "describe_")):
                self.aws.made.append((self.service, self.region, method))
            return impl(**kw)
        return call

    # ---- iam
    def _role(self, name: str) -> dict[str, Any]:
        if name not in self.aws.roles:
            raise err("NoSuchEntity")
        return self.aws.roles[name]

    def _iam_get_role(self, RoleName: str) -> dict[str, Any]:
        r = self._role(RoleName)
        return {"Role": {"RoleName": RoleName, "AssumeRolePolicyDocument": json.loads(r["trust"])}}

    def _iam_get_role_policy(self, RoleName: str, PolicyName: str) -> dict[str, Any]:
        r = self._role(RoleName)
        if PolicyName not in r["inline"]:
            raise err("NoSuchEntity")
        return {"RoleName": RoleName, "PolicyName": PolicyName, "PolicyDocument": json.loads(r["inline"][PolicyName])}

    def _iam_create_role(self, RoleName: str, AssumeRolePolicyDocument: str, **_: Any) -> dict[str, Any]:
        if RoleName in self.aws.roles:
            raise err("EntityAlreadyExists")
        self.aws.roles[RoleName] = {"trust": AssumeRolePolicyDocument, "inline": {}, "attached": set()}
        return {"Role": {"RoleName": RoleName}}

    def _iam_update_assume_role_policy(self, RoleName: str, PolicyDocument: str) -> dict[str, Any]:
        self._role(RoleName)["trust"] = PolicyDocument
        return {}

    def _iam_put_role_policy(self, RoleName: str, PolicyName: str, PolicyDocument: str) -> dict[str, Any]:
        self._role(RoleName)["inline"][PolicyName] = PolicyDocument
        return {}

    def _iam_list_attached_role_policies(self, RoleName: str) -> dict[str, Any]:
        return {"AttachedPolicies": [{"PolicyArn": a} for a in sorted(self._role(RoleName)["attached"])]}

    def _iam_list_role_policies(self, RoleName: str, **_: Any) -> dict[str, Any]:
        return {"PolicyNames": sorted(self._role(RoleName)["inline"])}

    def _iam_attach_role_policy(self, RoleName: str, PolicyArn: str) -> dict[str, Any]:
        self._role(RoleName)["attached"].add(PolicyArn)
        return {}

    # ---- s3
    def _bucket(self, Bucket: str, ExpectedBucketOwner: str | None = None) -> dict[str, Any]:
        if Bucket not in self.aws.buckets:
            raise err("NoSuchBucket")
        b = self.aws.buckets[Bucket]
        if ExpectedBucketOwner not in (None, b["owner"]):
            raise err("AccessDenied")
        return b

    def _s3_list_buckets(self, MaxBuckets: int, ContinuationToken: str | None = None) -> dict[str, Any]:
        names = sorted(self.aws.buckets)
        start = int(ContinuationToken or 0)
        page = names[start:start + self.aws.page_size]
        out: dict[str, Any] = {"Buckets": [{"Name": n} for n in page]}
        if start + self.aws.page_size < len(names):
            out["ContinuationToken"] = str(start + self.aws.page_size)
        return out

    def _s3_get_bucket_tagging(self, **kw: Any) -> dict[str, Any]:
        b = self._bucket(**kw)
        if not b["tags"]:
            raise err("NoSuchTagSet")
        return {"TagSet": [{"Key": k, "Value": v} for k, v in b["tags"].items()]}

    def _s3_get_bucket_policy(self, **kw: Any) -> dict[str, Any]:
        b = self._bucket(**kw)
        if b["policy"] is None:
            raise err("NoSuchBucketPolicy")
        return {"Policy": b["policy"]}

    def _s3_create_bucket(self, Bucket: str, ObjectOwnership: str, CreateBucketConfiguration: Any = None,
                          **_: Any) -> dict[str, Any]:
        if Bucket in self.aws.buckets:
            raise err("BucketAlreadyOwnedByYou")
        region = (CreateBucketConfiguration or {}).get("LocationConstraint", "us-east-1")
        assert region == self.region, "bucket made in the region its client is for"
        self.aws.buckets[Bucket] = {"owner": self.aws.account, "region": region, "tags": {}, "policy": None,
                                    "ownership": ObjectOwnership}
        return {}

    def _s3_put_public_access_block(self, PublicAccessBlockConfiguration: Any, **kw: Any) -> dict[str, Any]:
        self._bucket(**kw)["public_block"] = PublicAccessBlockConfiguration
        return {}

    def _s3_put_bucket_encryption(self, ServerSideEncryptionConfiguration: Any, **kw: Any) -> dict[str, Any]:
        self._bucket(**kw)["encryption"] = ServerSideEncryptionConfiguration
        return {}

    def _s3_put_bucket_lifecycle_configuration(self, LifecycleConfiguration: Any, **kw: Any) -> dict[str, Any]:
        self._bucket(**kw)["lifecycle"] = LifecycleConfiguration
        return {}

    def _s3_put_bucket_policy(self, Policy: str, **kw: Any) -> dict[str, Any]:
        json.loads(Policy)
        self._bucket(**kw)["policy"] = Policy
        return {}

    def _s3_put_bucket_tagging(self, Tagging: Any, **kw: Any) -> dict[str, Any]:
        self._bucket(**kw)["tags"] = {t["Key"]: t["Value"] for t in Tagging["TagSet"]}
        return {}

    # ---- s3control
    def _s3control_get_public_access_block(self, AccountId: str) -> dict[str, Any]:
        assert AccountId == self.aws.account
        if self.aws.public_block is None:
            raise err("NoSuchPublicAccessBlockConfiguration")
        return {"PublicAccessBlockConfiguration": dict(self.aws.public_block)}

    def _s3control_put_public_access_block(self, AccountId: str, PublicAccessBlockConfiguration: Any) -> dict[str, Any]:
        assert AccountId == self.aws.account
        self.aws.public_block = dict(PublicAccessBlockConfiguration)
        return {}

    def _s3control_get_storage_lens_configuration(self, ConfigId: str, AccountId: str) -> dict[str, Any]:
        if self.aws.lens is None or self.aws.lens["Id"] != ConfigId:
            raise err("NoSuchConfiguration")
        return {"StorageLensConfiguration": self.aws.lens}

    def _s3control_put_storage_lens_configuration(self, ConfigId: str, AccountId: str,
                                                  StorageLensConfiguration: Any) -> dict[str, Any]:
        assert AccountId == self.aws.account and StorageLensConfiguration["Id"] == ConfigId
        dest = StorageLensConfiguration["DataExport"]["S3BucketDestination"]
        assert dest["AccountId"] == self.aws.account
        self._bucket(dest["Arn"].rsplit(":", 1)[1])   # the report's bucket must be there
        self.aws.lens = StorageLensConfiguration
        return {}

    # ---- kms
    def _kms_list_aliases(self, Marker: str | None = None) -> dict[str, Any]:
        items = sorted(self.aws.aliases.get(self.region, {}).items())
        start = int(Marker or 0)
        page = items[start:start + self.aws.page_size]
        out: dict[str, Any] = {"Aliases": [{"AliasName": a, "TargetKeyId": k} for a, k in page],
                               "Truncated": start + self.aws.page_size < len(items)}
        if out["Truncated"]:
            out["NextMarker"] = str(start + self.aws.page_size)
        return out

    def _kms_create_key(self, **_: Any) -> dict[str, Any]:
        keys = self.aws.keys.setdefault(self.region, [])
        keys.append(f"{self.region}-key-{len(keys) + 1}")
        return {"KeyMetadata": {"KeyId": keys[-1]}}

    def _known_key(self, key: str) -> None:
        if key not in self.aws.keys.get(self.region, []):
            raise err("NotFoundException")

    def _kms_enable_key_rotation(self, KeyId: str) -> dict[str, Any]:
        self._known_key(KeyId)
        return {}

    def _kms_create_alias(self, AliasName: str, TargetKeyId: str) -> dict[str, Any]:
        self._known_key(TargetKeyId)
        self.aws.aliases.setdefault(self.region, {})[AliasName] = TargetKeyId
        return {}

    # ---- backup
    def _backup_describe_backup_vault(self, BackupVaultName: str) -> dict[str, Any]:
        if (self.region, BackupVaultName) not in self.aws.vaults:
            raise err("ResourceNotFoundException")
        return {"BackupVaultName": BackupVaultName}

    def _backup_create_backup_vault(self, BackupVaultName: str, **_: Any) -> dict[str, Any]:
        self.aws.vaults.add((self.region, BackupVaultName))
        return {}

    # ---- ce
    def _ce_list_cost_allocation_tags(self, TagKeys: list[str], Type: str, NextToken: str | None = None) -> dict[str, Any]:
        found = [k for k in TagKeys if k in self.aws.cost_tags]
        start = int(NextToken or 0)
        page = found[start:start + self.aws.page_size]
        out: dict[str, Any] = {"CostAllocationTags": [{"TagKey": k, "Type": Type, "Status": self.aws.cost_tags[k]}
                                                      for k in page]}
        if start + self.aws.page_size < len(found):
            out["NextToken"] = str(start + self.aws.page_size)
        return out

    def _ce_update_cost_allocation_tags_status(self, CostAllocationTagsStatus: list[dict[str, str]]) -> dict[str, Any]:
        errors = []
        for t in CostAllocationTagsStatus:
            if t["TagKey"] in self.aws.cost_tags:
                self.aws.cost_tags[t["TagKey"]] = t["Status"]
            else:
                errors.append({"TagKey": t["TagKey"], "Code": "TagKeysNotFoundException", "Message": "made up"})
        return {"Errors": errors}


def ops(plan) -> list[str]:
    return [c.operation for c in plan.calls]


def with_lines(settings_dict: dict[str, Any], plan) -> Any:
    """The settings with the lines setup printed added, read as TOML (as a person would paste them)."""
    return from_dict({**settings_dict, **tomllib.loads("\n".join(settings_text(plan.settings_lines)))})


# ------------------------------------------------------------ every part, applied and read back

@pytest.mark.parametrize("part", [*ALL, "all"])
def test_each_part_applies_and_the_next_plan_has_nothing_to_do(part):
    aws = FakeAws()
    flags = ALL if part == "all" else {part: True}
    plan = plan_setup(S, aws.client, ACCOUNT, **flags)
    assert plan.refused == [] and plan.calls
    result = apply_setup(plan, aws.client, ACCOUNT)
    assert (result.status, result.message) == ("done", "Done.")
    assert [c["ok"] for c in result.calls] == [True] * len(plan.calls)
    again = plan_setup(S, aws.client, ACCOUNT, **flags)
    assert (ops(again), again.refused) == ([], [])
    assert apply_setup(again, aws.client, ACCOUNT).message == "Nothing to do."
    # the lines it printed, pasted into the settings, read back the same way
    # the lines it printed, pasted into the settings: the role gains what they name (the plan says so), once
    pasted_settings = with_lines({"regions": REGIONS}, plan)
    pasted = plan_setup(pasted_settings, aws.client, ACCOUNT, **flags)
    if plan.then:
        assert ops(pasted) == ["PutRolePolicy"] and pasted.then == []
        assert apply_setup(pasted, aws.client, ACCOUNT).status == "done"
        pasted = plan_setup(pasted_settings, aws.client, ACCOUNT, **flags)
    else:
        assert "PutRolePolicy" not in ops(pasted)
    assert (ops(pasted), pasted.refused, pasted.then) == ([], [], [])


def test_everything_together_writes_what_each_part_needs():
    aws = FakeAws()
    plan = plan_setup(S, aws.client, ACCOUNT, **ALL)
    assert apply_setup(plan, aws.client, ACCOUNT).status == "done"
    assert set(aws.roles) == {S.role_name, S.backup_role_name, S.replication_role_name}
    assert aws.roles[S.backup_role_name]["attached"] == set(BACKUP_POLICIES)
    assert REPLICATION_POLICY_NAME in aws.roles[S.replication_role_name]["inline"]
    assert json.loads(aws.roles[S.role_name]["inline"][POLICY_NAME]) == role_policy(S, [], account=ACCOUNT)
    assert aws.public_block == {k: True for k in ("BlockPublicAcls", "IgnorePublicAcls", "BlockPublicPolicy",
                                                  "RestrictPublicBuckets")}
    assert aws.vaults == {(r, S.backup_vault) for r in REGIONS}
    assert aws.cost_tags == {"Owner": "Active", "Project": "Active"}
    logs = {f"s3-access-logs-{ACCOUNT}-{r}": r for r in REGIONS}
    assert {n: b["region"] for n, b in aws.buckets.items()} == logs
    # each region's alias names the key made in that region (NEW_KEY filled per region)
    assert {r: aws.aliases[r][S.kms_alias] for r in REGIONS} == {r: f"{r}-key-1" for r in REGIONS}
    assert plan.settings_lines["kms_keys"] == {r: f"arn:aws:kms:{r}:{ACCOUNT}:{S.kms_alias}" for r in REGIONS}
    assert plan.settings_lines["access_log_buckets"] == {r: n for n, r in logs.items()}
    # the default region's log bucket takes the Storage Lens report; the other does not allow it
    us, eu = (json.loads(aws.buckets[f"s3-access-logs-{ACCOUNT}-{r}"]["policy"]) for r in REGIONS)
    assert "StorageLens" in json.dumps(us) and "StorageLens" not in json.dumps(eu)
    assert aws.lens["DataExport"]["S3BucketDestination"]["Arn"].endswith(f"s3-access-logs-{ACCOUNT}-us-east-1")
    assert ("s3control", "us-east-1", "put_storage_lens_configuration") in aws.made


def test_offline_plan_applies_in_the_signed_in_account():
    aws = FakeAws()
    plan = plan_setup(S, None, None, kms=True, log_buckets=True, backups=True, replication=True,
                      block_public_access=True)
    assert plan.account_id == ACCOUNT_PLACEHOLDER
    result = apply_setup(plan, aws.client, ACCOUNT)
    assert result.status == "done", result.message
    assert ACCOUNT_PLACEHOLDER not in json.dumps([r["trust"] for r in aws.roles.values()])
    again = plan_setup(S, aws.client, ACCOUNT, kms=True, log_buckets=True, backups=True, replication=True,
                       block_public_access=True)
    assert (ops(again), again.refused) == ([], [])


def test_offline_cost_tags_billing_has_not_seen_stop_the_apply():
    aws = FakeAws()
    aws.cost_tags = {"Owner": "Inactive"}
    plan = plan_setup(S, None, None, cost_tags=True)
    result = apply_setup(plan, aws.client, ACCOUNT)
    assert result.status == "failed"
    assert result.calls[-1] == {"operation": "UpdateCostAllocationTagsStatus", "region": "us-east-1", "ok": False,
                                "error": "TagKeysNotFoundException"}
    assert "Project not turned on" in result.message


def test_apply_refuses_a_plan_for_another_account():
    plan = plan_setup(S, None, "444455556666")
    aws = FakeAws()
    result = apply_setup(plan, aws.client, ACCOUNT)
    assert (result.status, result.calls, aws.made) == ("refused", [], [])
    assert "another AWS account" in result.message


def test_apply_stops_at_the_first_failure_and_the_next_run_picks_up():
    aws = FakeAws()
    plan = plan_setup(S, aws.client, ACCOUNT, kms=True)
    aws.fail[("kms", "enable_key_rotation")] = "AccessDeniedException"
    result = apply_setup(plan, aws.client, ACCOUNT)
    assert result.status == "failed"
    assert result.calls[-1] == {"operation": "EnableKeyRotation", "region": "us-east-1", "ok": False,
                                "error": "AccessDeniedException"}
    assert len(result.calls) == ops(plan).index("EnableKeyRotation") + 1
    assert "Stopped at turning on the encryption key's yearly rotation in us-east-1" in result.message
    del aws.fail[("kms", "enable_key_rotation")]
    # no alias yet, so the next run makes a key again; then everything is there
    assert apply_setup(plan_setup(S, aws.client, ACCOUNT, kms=True), aws.client, ACCOUNT).status == "done"
    assert ops(plan_setup(S, aws.client, ACCOUNT, kms=True)) == []


def test_apply_a_call_the_allow_list_refuses_stops():
    plan = plan_setup(S, None, ACCOUNT)
    from tidewater_s3.setup import SetupCall
    plan.calls.insert(0, SetupCall("DeleteRole", {"RoleName": "x"}, "not allowed", "iam"))
    result = apply_setup(plan, FakeAws().client, ACCOUNT)
    assert result.status == "failed" and result.calls == [
        {"operation": "DeleteRole", "region": "us-east-1", "ok": False, "error": "CallRefused"}]


# ------------------------------------------------------------ the narrow role

def test_role_there_with_other_permissions_is_put_back():
    aws = FakeAws()
    apply_setup(plan_setup(S, aws.client, ACCOUNT), aws.client, ACCOUNT)
    aws.roles[S.role_name]["inline"][POLICY_NAME] = json.dumps(
        {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "s3:*", "Resource": "*"}]})
    plan = plan_setup(S, aws.client, ACCOUNT)
    assert ops(plan) == ["PutRolePolicy"] and "put back" in plan.calls[0].purpose
    assert plan.role_check["exists"] and "s3:*" in plan.role_check["drops"]


def test_role_there_without_its_policy_gets_it():
    aws = FakeAws()
    aws.roles[S.role_name] = {"trust": json.dumps(trust_policy(S, ACCOUNT)), "inline": {}, "attached": set()}
    plan = plan_setup(S, aws.client, ACCOUNT)
    assert ops(plan) == ["PutRolePolicy"] and plan.calls[0].purpose.startswith("set ")
    assert "role tidewater-buckets: there, trusted as set" in plan.already


@pytest.mark.parametrize("service,method", [("iam", "get_role"), ("iam", "get_role_policy")])
def test_role_read_errors_other_than_missing_stop_the_plan(service, method):
    aws = FakeAws()
    apply_setup(plan_setup(S, aws.client, ACCOUNT), aws.client, ACCOUNT)
    aws.fail[(service, method)] = "AccessDenied"
    with pytest.raises(ClientError):
        plan_setup(S, aws.client, ACCOUNT)


def test_managed_buckets_are_listed_across_pages_and_cut_to_what_the_role_holds():
    aws = FakeAws()
    aws.page_size = 50
    for i in range(MANY_BUCKETS):
        aws.buckets[f"b{i:04d}"] = {"owner": ACCOUNT, "region": "us-east-1", "tags": {"ManagedBy": S.managed_by},
                                    "policy": None}
    aws.buckets["someone-elses"] = {"owner": "444455556666", "region": "us-east-1", "tags": {"ManagedBy": S.managed_by},
                                    "policy": None}
    aws.buckets["untagged"] = {"owner": ACCOUNT, "region": "us-east-1", "tags": {}, "policy": None}
    plan = plan_setup(S, aws.client, ACCOUNT)
    fit = managed_that_fit(S, [f"b{i:04d}" for i in range(MANY_BUCKETS)], ACCOUNT)
    assert 0 < len(fit) < MANY_BUCKETS and len(plan.refused) == 1
    assert plan.refused[0].startswith(f"{MANY_BUCKETS - len(fit)} of {MANY_BUCKETS} managed buckets do not fit in the role")
    # The role is new, so the request metrics come with its policy call, not as "already there" (live test 2026-12-18).
    put = next(c for c in plan.calls if c.operation == "PutRolePolicy")
    assert f"request metrics allowed on {len(fit)} managed buckets" in put.purpose
    assert not any(a.startswith("request metrics allowed") for a in plan.already)
    put = json.loads(next(c for c in plan.calls if c.operation == "CreateRole").parameters["AssumeRolePolicyDocument"])
    assert put["Statement"][0]["Action"] == "sts:AssumeRole"


def test_buckets_that_cannot_be_listed_leave_request_metrics_off():
    aws = FakeAws()
    aws.fail[("s3", "list_buckets")] = "AccessDenied"
    plan = plan_setup(S, aws.client, ACCOUNT)
    assert plan.refused == [] and not any("request metrics" in a for a in plan.already)


@pytest.mark.parametrize("live", [
    "not json at all",                                       # unreadable text: a change, not a crash
    {"Version": "2012-10-17", "Statement": {"Effect": "Allow", "Action": "sts:AssumeRole"}},   # one statement, no list
])
def test_odd_live_trust_reads_as_different(live):
    assert _same_trust(live, trust_policy(S, ACCOUNT)) is False


# ------------------------------------------------------------ public access, KMS

def test_public_block_that_differs_is_set():
    aws = FakeAws()
    aws.public_block = {"BlockPublicAcls": True, "IgnorePublicAcls": True, "BlockPublicPolicy": False,
                        "RestrictPublicBuckets": True}
    assert "PutPublicAccessBlock" in ops(plan_setup(S, aws.client, ACCOUNT, block_public_access=True))


def test_public_block_read_error_stops_the_plan():
    aws = FakeAws()
    aws.fail[("s3control", "get_public_access_block")] = "AccessDenied"
    with pytest.raises(ClientError):
        plan_setup(S, aws.client, ACCOUNT, block_public_access=True)


def test_kms_alias_found_on_a_later_page_and_keys_in_the_settings():
    aws = FakeAws()
    aws.page_size = 2
    aws.keys["eu-west-1"] = ["k"]
    aws.aliases["eu-west-1"] = {"alias/a": "k", "alias/b": "k", "alias/c": "k", S.kms_alias: "k"}
    s = from_dict({"regions": REGIONS, "kms_keys": {"us-east-1": "arn:aws:kms:us-east-1:111122223333:key/abc"}})
    plan = plan_setup(s, aws.client, ACCOUNT, kms=True)
    assert [c for c in plan.calls if c.service == "kms"] == []
    assert "KMS key for us-east-1: set in the settings" in plan.already
    assert f"KMS key for eu-west-1: {S.kms_alias} is there" in plan.already
    assert plan.settings_lines["kms_keys"] == {"us-east-1": "arn:aws:kms:us-east-1:111122223333:key/abc",
                                               "eu-west-1": f"arn:aws:kms:eu-west-1:{ACCOUNT}:{S.kms_alias}"}


def test_kms_alias_with_no_key_makes_a_key():
    aws = FakeAws()
    aws.aliases["us-east-1"] = {S.kms_alias: ""}
    plan = plan_setup(from_dict({"regions": ["us-east-1"]}), aws.client, ACCOUNT, kms=True)
    assert ops(plan)[-3:] == ["CreateKey", "EnableKeyRotation", "CreateAlias"]
    assert plan.calls[-1].parameters["TargetKeyId"] == NEW_KEY


# ------------------------------------------------------------ backups

def test_backup_role_with_other_trust_and_one_policy_is_put_right():
    aws = FakeAws()
    apply_setup(plan_setup(S, aws.client, ACCOUNT, backups=True), aws.client, ACCOUNT)
    aws.roles[S.backup_role_name]["trust"] = json.dumps(trust_policy(S, ACCOUNT))
    aws.roles[S.backup_role_name]["attached"] = {BACKUP_POLICIES[0]}
    plan = plan_setup(S, aws.client, ACCOUNT, backups=True)
    backup_ops = [(c.operation, c.parameters.get("PolicyArn")) for c in plan.calls
                  if c.parameters.get("RoleName") == S.backup_role_name]
    assert backup_ops == [("UpdateAssumeRolePolicy", None), ("AttachRolePolicy", BACKUP_POLICIES[1])]
    assert apply_setup(plan, aws.client, ACCOUNT).status == "done"
    assert ops(plan_setup(S, aws.client, ACCOUNT, backups=True)) == []


def test_backup_vault_uses_the_regions_key_arn_and_access_denied_reads_as_missing():
    aws = FakeAws()
    aws.fail[("backup", "describe_backup_vault")] = "AccessDeniedException"
    key = "arn:aws:kms:us-east-1:111122223333:key/abc"
    s = from_dict({"regions": REGIONS, "kms_keys": {"us-east-1": key, "eu-west-1": "arn:aws:kms:eu-west-1:111122223333:alias/mine"}})
    plan = plan_setup(s, aws.client, ACCOUNT, backups=True)
    vaults = {c.region: c for c in plan.calls if c.operation == "CreateBackupVault"}
    assert vaults["us-east-1"].parameters["EncryptionKeyArn"] == key
    assert vaults["us-east-1"].purpose.endswith("(the region's key)")
    assert "EncryptionKeyArn" not in vaults["eu-west-1"].parameters
    assert vaults["eu-west-1"].purpose.endswith("(AWS Backup's key)")


@pytest.mark.parametrize("service,method", [("iam", "get_role"), ("backup", "describe_backup_vault")])
def test_backup_read_errors_stop_the_plan(service, method):
    aws = FakeAws()
    apply_setup(plan_setup(S, aws.client, ACCOUNT), aws.client, ACCOUNT)
    aws.fail[(service, method)] = "ThrottlingException"
    with pytest.raises(ClientError):
        plan_setup(S, aws.client, ACCOUNT, backups=True)


# ------------------------------------------------------------ replication

def test_replication_role_with_other_trust_and_permissions_is_put_back():
    aws = FakeAws()
    apply_setup(plan_setup(S, aws.client, ACCOUNT, replication=True), aws.client, ACCOUNT)
    r = aws.roles[S.replication_role_name]
    r["trust"] = json.dumps(trust_policy(S, ACCOUNT))
    r["inline"][REPLICATION_POLICY_NAME] = json.dumps({"Version": "2012-10-17", "Statement": []})
    plan = plan_setup(S, aws.client, ACCOUNT, replication=True)
    mine = [c for c in plan.calls if c.parameters.get("RoleName") == S.replication_role_name]
    assert [c.operation for c in mine] == ["UpdateAssumeRolePolicy", "PutRolePolicy"]
    assert "put back" in mine[1].purpose
    assert apply_setup(plan, aws.client, ACCOUNT).status == "done"
    assert ops(plan_setup(S, aws.client, ACCOUNT, replication=True)) == []


# ------------------------------------------------------------ each role's trust is looked at again before it is written

OTHERS_TRUST = json.dumps({"Version": "2012-10-17", "Statement": []})      # neither what setup makes nor the narrow role's
PARTS = [("backups", S.backup_role_name), ("replication", S.replication_role_name)]


@pytest.mark.parametrize("part, name", PARTS)
def test_another_roles_trust_is_put_right_though_it_differs_from_the_narrow_roles(part, name):
    aws = FakeAws()
    apply_setup(plan_setup(S, aws.client, ACCOUNT, **{part: True}), aws.client, ACCOUNT)
    aws.roles[name]["trust"] = OTHERS_TRUST
    plan = plan_setup(S, aws.client, ACCOUNT, **{part: True})
    assert ops(plan) == ["UpdateAssumeRolePolicy"]
    result = apply_setup(plan, aws.client, ACCOUNT)
    assert result.status == "done", result.message
    assert ops(plan_setup(S, aws.client, ACCOUNT, **{part: True})) == []


@pytest.mark.parametrize("part, name", PARTS)
def test_another_roles_trust_changed_since_the_plan_is_not_written_over(part, name):
    aws = FakeAws()
    apply_setup(plan_setup(S, aws.client, ACCOUNT, **{part: True}), aws.client, ACCOUNT)
    aws.roles[name]["trust"] = OTHERS_TRUST
    plan = plan_setup(S, aws.client, ACCOUNT, **{part: True})
    meanwhile = json.dumps(trust_policy(S, ACCOUNT))
    aws.roles[name]["trust"] = meanwhile
    result = apply_setup(plan, aws.client, ACCOUNT)
    assert result.status == "failed" and name in result.message and "changed in AWS while this ran" in result.message
    assert aws.roles[name]["trust"] == meanwhile


def test_replication_role_without_its_policy_gets_it():
    aws = FakeAws()
    apply_setup(plan_setup(S, aws.client, ACCOUNT, replication=True), aws.client, ACCOUNT)
    aws.roles[S.replication_role_name]["inline"].clear()
    plan = plan_setup(S, aws.client, ACCOUNT, replication=True)
    assert ops(plan) == ["PutRolePolicy"] and plan.calls[0].purpose.startswith("set ")
    assert f"replication role {S.replication_role_name}: there, trusted by S3 for this account" in plan.already


def test_replication_read_error_stops_the_plan():
    aws = FakeAws()
    apply_setup(plan_setup(S, aws.client, ACCOUNT, replication=True), aws.client, ACCOUNT)
    aws.fail[("iam", "get_role_policy")] = "ServiceFailure"
    with pytest.raises(ClientError):
        plan_setup(S, aws.client, ACCOUNT, replication=True)


# ------------------------------------------------------------ cost tags

def test_cost_tags_none_named():
    plan = plan_setup(from_dict({"regions": REGIONS, "cost_tags": []}), FakeAws().client, ACCOUNT, cost_tags=True)
    assert "cost tags: the setting cost_tags names none" in plan.already
    assert [c for c in plan.calls if c.service == "ce"] == []


def test_cost_tags_read_across_pages_with_one_on_and_one_not_seen():
    aws = FakeAws()
    aws.page_size = 1
    aws.cost_tags = {"Owner": "Active", "Team": "Inactive"}
    s = from_dict({"regions": REGIONS, "cost_tags": ["Owner", "Project", "Team", "Owner"]})
    plan = plan_setup(s, aws.client, ACCOUNT, cost_tags=True)
    assert "cost tag Owner: on in billing" in plan.already
    assert any(r.startswith("cost tag Project: billing has not seen it") for r in plan.refused)
    (call,) = [c for c in plan.calls if c.service == "ce"]
    assert call.parameters == {"CostAllocationTagsStatus": [{"TagKey": "Team", "Status": "Active"}]}


@pytest.mark.parametrize("code", ["AccessDeniedException", "AccessDenied"])
def test_cost_tags_refused_where_billing_cannot_be_read(code):
    aws = FakeAws()
    aws.fail[("ce", "list_cost_allocation_tags")] = code
    plan = plan_setup(S, aws.client, ACCOUNT, cost_tags=True)
    assert any("only the management account" in r for r in plan.refused)
    assert [c for c in plan.calls if c.service == "ce"] == []


def test_cost_tags_other_read_error_stops_the_plan():
    aws = FakeAws()
    aws.fail[("ce", "list_cost_allocation_tags")] = "LimitExceededException"
    with pytest.raises(ClientError):
        plan_setup(S, aws.client, ACCOUNT, cost_tags=True)


# ------------------------------------------------------------ log buckets, inventory, Storage Lens

def _log(region: str = "us-east-1") -> str:
    return f"s3-access-logs-{ACCOUNT}-{region}"


@pytest.mark.parametrize("tags,code,says", [
    ({"Owner": "someone"}, None, "There is already a bucket named"),
    ({}, None, "There is already a bucket named"),               # NoSuchTagSet
    (None, "AccessDenied", "cannot use it. " + NO_PERMISSION),
])
def test_log_bucket_name_taken_is_refused(tags, code, says):
    aws = FakeAws()
    if tags is not None:
        aws.buckets[_log()] = {"owner": ACCOUNT, "region": "us-east-1", "tags": tags, "policy": None}
    if code:
        aws.fail[("s3", "get_bucket_tagging")] = code
    plan = plan_setup(from_dict({"regions": ["us-east-1"]}), aws.client, ACCOUNT, log_buckets=True)
    assert any(says in r for r in plan.refused)
    assert [c for c in plan.calls if c.service in ("s3", "s3control")] == []
    assert "access_log_buckets" not in plan.settings_lines


@pytest.mark.parametrize("settings,says", [
    ({"log_bucket_pattern": "x" * 50 + "-{account}-{region}"}, "Access-log bucket in us-east-1:"),
    ({"log_bucket_pattern": "logs-{account}-{region}-an"}, "the -an suffix requires account regional names"),
])
def test_log_bucket_pattern_problems_are_refused(settings, says):
    plan = plan_setup(from_dict({"regions": ["us-east-1"], **settings}), None, ACCOUNT, log_buckets=True)
    assert any(r.startswith(says) or says in r for r in plan.refused)
    assert not any(c.operation == "CreateBucket" for c in plan.calls)


def test_log_bucket_in_another_region_says_where_and_has_no_lens_statement():
    plan = plan_setup(from_dict({"regions": ["us-east-1", "eu-west-1"]}), None, ACCOUNT,
                      log_buckets=True)
    us, eu = (c for c in plan.calls if c.operation == "CreateBucket")
    assert "CreateBucketConfiguration" not in us.parameters
    assert eu.parameters["CreateBucketConfiguration"] == {"LocationConstraint": "eu-west-1"}
    us_policy, eu_policy = (c.parameters["Policy"] for c in plan.calls if c.operation == "PutBucketPolicy")
    assert "storage-lens" in us_policy and "storage-lens" not in eu_policy
    (lens,) = [c for c in plan.calls if c.operation == "PutStorageLensConfiguration"]
    assert lens.region == "us-east-1"


def test_log_bucket_from_before_inventory_gets_the_statements_added():
    aws = FakeAws()
    s = from_dict({"regions": ["us-east-1"]})
    apply_setup(plan_setup(s, aws.client, ACCOUNT, log_buckets=True), aws.client, ACCOUNT)
    b = aws.buckets[_log()]
    old = json.loads(b["policy"])
    keep = [st for st in old["Statement"] if st.get("Sid") not in ("S3InventoryReports",) and
            "StorageLens" not in json.dumps(st)]
    b["policy"] = json.dumps({**old, "Statement": keep})
    plan = plan_setup(s, aws.client, ACCOUNT, log_buckets=True)
    (put,) = [c for c in plan.calls if c.operation == "PutBucketPolicy"]
    assert "inventory reports" in put.purpose and "Storage Lens" in put.purpose
    apply_setup(plan, aws.client, ACCOUNT)
    assert ops(plan_setup(s, aws.client, ACCOUNT, log_buckets=True)) == []
    assert json.loads(aws.buckets[_log()]["policy"])["Statement"][:len(keep)] == keep


@pytest.mark.parametrize("settled", [False, True])      # True: the installed package, which plans the log buckets apart
def test_a_log_buckets_policy_changed_after_the_plan_is_not_written_over(settled):
    aws = FakeAws()
    s = from_dict({"regions": ["us-east-1"]})
    apply_setup(plan_setup(s, aws.client, ACCOUNT, log_buckets=True, settled=settled), aws.client, ACCOUNT)
    b = aws.buckets[_log()]
    old = json.loads(b["policy"])
    b["policy"] = json.dumps({**old, "Statement": [st for st in old["Statement"] if st.get("Sid") != "S3InventoryReports"]})
    plan = plan_setup(s, aws.client, ACCOUNT, log_buckets=True, settled=settled)
    assert ops(plan)[-1] == "PutBucketPolicy"
    # Somebody adds a rule between the plan and the apply.
    theirs = {"Sid": "Theirs", "Effect": "Deny", "Principal": "*", "Action": "s3:DeleteObject", "Resource": f"arn:aws:s3:::{_log()}/*"}
    now = json.loads(b["policy"])
    b["policy"] = json.dumps({**now, "Statement": [*now["Statement"], theirs]})
    was = b["policy"]
    result = apply_setup(plan, aws.client, ACCOUNT)
    assert (result.status, result.calls[-1]["error"], b["policy"]) == ("failed", "Changed", was)
    # Run again, it adds its own statement beside theirs.
    assert apply_setup(plan_setup(s, aws.client, ACCOUNT, log_buckets=True, settled=settled), aws.client, ACCOUNT).status == "done"
    after = json.loads(b["policy"])["Statement"]
    assert theirs in after and any(st.get("Sid") == "S3InventoryReports" for st in after)


def test_log_bucket_with_no_policy_gets_one():
    aws = FakeAws()
    s = from_dict({"regions": ["us-east-1"], "storage_lens_report": False})
    aws.buckets[_log()] = {"owner": ACCOUNT, "region": "us-east-1", "policy": None,
                           "tags": {"ManagedBy": f"{S.managed_by}/setup"}}
    aws.fail[("s3", "get_bucket_policy")] = None
    plan = plan_setup(s, aws.client, ACCOUNT, log_buckets=True)
    # Setup's own, with no policy at all: one a cut-off setup left unfinished (the policy is its last call). It was
    # refused ("cannot read its policy"); now the run finishes it.
    assert plan.refused == [] and f"{_log()}: a setup that was cut off left it unfinished; this run finishes it" in plan.already
    assert ops(plan)[-4:] == ["PutPublicAccessBlock", "PutBucketEncryption", "PutBucketLifecycleConfiguration", "PutBucketPolicy"]
    assert apply_setup(plan, aws.client, ACCOUNT).status == "done"
    assert ops(plan_setup(s, aws.client, ACCOUNT, log_buckets=True)) == []


def test_named_log_bucket_not_made_by_setup_is_left_alone():
    aws = FakeAws()
    aws.buckets["my-logs"] = {"owner": ACCOUNT, "region": "us-east-1", "tags": {}, "policy": None}
    s = from_dict({"regions": ["us-east-1"], "access_log_buckets": {"us-east-1": "my-logs"},
                   "storage_lens_report": False})
    plan = plan_setup(s, aws.client, ACCOUNT, log_buckets=True)
    assert any(a.startswith("my-logs was not made by this setup") for a in plan.already)
    assert ops(plan) == ["CreateRole", "PutRolePolicy"] and plan.refused == []


def test_named_log_bucket_made_by_setup_with_unreadable_policy_is_refused():
    aws = FakeAws()
    s = from_dict({"regions": ["us-east-1"]})
    apply_setup(plan_setup(s, aws.client, ACCOUNT, log_buckets=True), aws.client, ACCOUNT)
    aws.fail[("s3", "get_bucket_policy")] = "AccessDenied"
    named = from_dict({"regions": ["us-east-1"], "access_log_buckets": {"us-east-1": _log()}})
    plan = plan_setup(named, aws.client, ACCOUNT, log_buckets=True)
    assert plan.refused == [f"{_log()}: cannot read its policy, so inventory reports cannot be set up. " + NO_PERMISSION]


def test_lens_report_off_in_the_settings_makes_no_lens_call():
    aws = FakeAws()
    plan = plan_setup(from_dict({"regions": ["us-east-1"], "storage_lens_report": False}), aws.client, ACCOUNT,
                      log_buckets=True)
    assert "PutStorageLensConfiguration" not in ops(plan)


def test_lens_report_that_differs_is_put_right():
    aws = FakeAws()
    s = from_dict({"regions": ["us-east-1"]})
    apply_setup(plan_setup(s, aws.client, ACCOUNT, log_buckets=True), aws.client, ACCOUNT)
    aws.lens = {**aws.lens, "IsEnabled": False}
    plan = plan_setup(s, aws.client, ACCOUNT, log_buckets=True)
    assert ops(plan) == ["PutStorageLensConfiguration"]


def test_lens_read_error_is_refused_and_the_rest_planned():
    aws = FakeAws()
    aws.fail[("s3control", "get_storage_lens_configuration")] = "AccessDenied"
    plan = plan_setup(from_dict({"regions": ["us-east-1"]}), aws.client, ACCOUNT, log_buckets=True)
    assert plan.refused == ["S3 Storage Lens: cannot read the report's configuration. " + NO_PERMISSION]
    assert "CreateBucket" in ops(plan) and "PutStorageLensConfiguration" not in ops(plan)


def test_plan_says_to_run_again_when_new_lines_widen_the_role():
    plan = plan_setup(S, None, ACCOUNT, kms=True, log_buckets=True)
    assert plan.then == ["run tw-s3 setup again once these lines are in the settings, so the role tidewater-buckets "
                         "may use the new KMS keys and read Storage Lens's daily report and the access logs"]
    assert plan.to_dict()["then"] == plan.then
    assert "then" not in plan_setup(S, None, ACCOUNT).to_dict()
    # keys already in the settings: nothing new for the role
    s = from_dict({"regions": ["us-east-1"], "kms_keys": {"us-east-1": "arn:aws:kms:us-east-1:111122223333:key/abc"}})
    assert plan_setup(s, None, ACCOUNT, kms=True).then == []


def test_settings_text_reads_back_as_toml():
    lines = {"role_arn": f"arn:aws:iam::{ACCOUNT}:role/r", "kms_keys": {"us-east-1": "alias/x", "eu-west-1": "alias/y"}}
    assert tomllib.loads("\n".join(settings_text(lines))) == lines


def test_the_lines_for_a_second_region_name_the_first_one_too():
    """A settings file holds each line once, so the one setup prints takes the place of the old one and loses nothing."""
    first = {"kms_keys": {"us-east-1": "arn:aws:kms:us-east-1:111122223333:key/abc"},
             "access_log_buckets": {"us-east-1": "own-logs"}}
    now = {"regions": REGIONS, **first}
    plan = plan_setup(from_dict(now), None, ACCOUNT, kms=True, log_buckets=True)
    after = with_lines(now, plan)
    for name, was in first.items():
        assert sorted(getattr(after, name)) == sorted(REGIONS), name
        assert getattr(after, name)["us-east-1"] == was["us-east-1"], name


@pytest.mark.parametrize("which", ["replication", "organization", "scanner"])
def test_a_list_aws_gives_back_in_another_order_is_no_change(which):
    settings = from_dict({"regions": REGIONS, "org_trusted": [f"arn:aws:iam::{ACCOUNT}:role/service"],
                          **({"scan_buckets": ["example-bucket"]} if which == "scanner" else {})})
    aws = FakeAws()

    def plan():
        if which == "organization":
            return plan_org_role(settings, aws.client, ACCOUNT)
        return plan_setup(settings, aws.client, ACCOUNT, replication=which == "replication")

    assert apply_setup(plan(), aws.client, ACCOUNT).status == "done"
    turned = 0
    for role in aws.roles.values():
        for name, text in role["inline"].items():
            doc = json.loads(text)
            for statement in doc["Statement"]:
                if isinstance(statement["Action"], list):
                    turned += len(statement["Action"]) > 1
                    statement["Action"].reverse()
            role["inline"][name] = json.dumps(doc)
    assert turned or which == "organization"        # that role has one action only
    assert ops(plan()) == []
    for role in aws.roles.values():                 # one permission less is still seen
        for name, text in role["inline"].items():
            doc = json.loads(text)
            doc["Statement"].pop()
            role["inline"][name] = json.dumps(doc)
    assert "PutRolePolicy" in ops(plan())
