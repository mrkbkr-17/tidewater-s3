"""The sample service with the setup file's role REALLY ENFORCED. Offline.

What a normal install has: the role exactly as the setup file gives it (connect/tpl.py, nothing added, no bucket
names), and the settings exactly as Connect AWS saves them (tpl.settings_for: one region, that region's key, nothing
else switched on). Here that role is held against every call the made-up AWS account of sample mode is asked: the
call's IAM action, the resource it is made on and the statement's conditions. A call the role does not allow is
answered as AWS answers it (AccessDenied, with the action and the resource), and every call and its verdict is written
to a file, one JSON line each, so a refusal on a page can be traced to the right that is missing.

The made-up account itself is sample mode's own (the buckets, keys, access points and the rest are there as if made
before, with whatever rights that took); only what the service asks from now on is judged.

    python tests/enforced_role.py --port P [--calls FILE] [--no-check] [--no-role]

No product code is changed: the judge is hooked in where sample mode already refuses what a made-up policy denies
(sample.World.refuse_denied). Tests: tests/test_enforced_role.py (the judge) and tests/test_press_b.py (the walk).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
from dataclasses import replace
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

import botocore.session
from botocore import xform_name
from tidewater_s3 import sample as SAMPLE
from tidewater_s3 import setup
from tidewater_s3.connect import tpl
from tidewater_s3.settings import Settings

ACCOUNT, REGION = SAMPLE.ACCOUNT, "us-east-1"
OTHER_ACCOUNT = "444455556666"      # whose the made-up world's `others` are
ROLE_SESSION = f"arn:aws:sts::{ACCOUNT}:assumed-role/{Settings().role_name}/tidewater"
PREFIX = {"sso-admin": "sso", "s3control": "s3"}
# AWS's own code for a refusal, by service (the tool reads both).
PLAIN_CODE = {"s3", "s3control", "iam", "sts", "cloudwatch"}
PASSED_TO = {"backup": "backup.amazonaws.com", "s3": "s3.amazonaws.com", "s3control": "batchoperations.s3.amazonaws.com",
             "guardduty": "malware-protection-plan.guardduty.amazonaws.com"}


# ------------------------------------------------------------ the role, out of the setup file

def _plain(value: Any, account: str, region: str) -> Any:
    """Template text back to a policy: AWS's own names for the account and the region filled in."""
    if isinstance(value, dict):
        if set(value) == {"Fn::Sub"} and isinstance(value["Fn::Sub"], str):
            return value["Fn::Sub"].replace("${AWS::AccountId}", account).replace("${BucketRegion}", region)
        return {k: _plain(v, account, region) for k, v in value.items()}
    return [_plain(v, account, region) for v in value] if isinstance(value, list) else value


def file_role(account: str = ACCOUNT, region: str = REGION) -> dict[str, Any]:
    """The one policy of the role in the setup file, for this account and the region picked. Nothing added."""
    made = tpl.document()["Resources"][tpl.ROLE]["Properties"]["Policies"]
    assert [p["PolicyName"] for p in made] == [setup.POLICY_NAME]
    role = _plain(made[0]["PolicyDocument"], account, region)
    assert "Fn::" not in json.dumps(role) and "${" not in json.dumps(role)
    return role


def install_settings(account: str = ACCOUNT, region: str = REGION) -> Settings:
    """The settings Connect AWS saves on a new install: the defaults, the region, the role and the region's key."""
    return tpl.settings_for(account, region)


# ------------------------------------------------------------ a call: its actions, resources and what conditions read

_session = botocore.session.get_session()
_OPS: dict[str, dict[str, str]] = {}


def operation(service: str, method: str) -> str:
    if service not in _OPS:
        try:
            names = _session.get_service_model(service).operation_names
        except Exception:  # noqa: BLE001 - a service botocore does not know: the name as it is
            names = []
        _OPS[service] = {xform_name(op): op for op in names}
    return _OPS[service].get(method, "".join(p.title() for p in method.split("_")))


def _all(value: Any) -> list[Any]:
    return [value] if isinstance(value, (str, bool)) else list(value or [])


def _hit(patterns: Any, value: str) -> bool:
    return any(fnmatchcase(value.lower(), str(p).lower()) for p in _all(patterns))


def _find(doc: Any, key: str) -> list[Any]:
    """Every value kept under this key, however deep (a role handed over, a tag given on create)."""
    out: list[Any] = []
    if isinstance(doc, dict):
        for k, v in doc.items():
            if k == key:
                out.append(v)
            out += _find(v, key)
    elif isinstance(doc, (list, tuple)):
        for v in doc:
            out += _find(v, key)
    return out


def _tags(doc: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    for found in _find(doc, "Tags") + _find(doc, "TagSet") + _find(doc, "tags"):
        if isinstance(found, dict):
            out.update({str(k): str(v) for k, v in found.items()})
        else:
            out.update({str(t.get("Key", t.get("key"))): str(t.get("Value", t.get("value")))
                        for t in found if isinstance(t, dict)})
    return out


def _is_express(name: Any) -> bool:
    return str(name or "").endswith("--x-s3")


Need = tuple[str, list[str], dict[str, Any]]
# The directory-bucket actions the tool's roles ever name (setup.py); a call on such a bucket is one of these or none.
EXPRESS_ACTIONS = {a for st in setup.role_policy(Settings(), setup_file=True)["Statement"]
                   for a in ([st["Action"]] if isinstance(st["Action"], str) else st["Action"]) if a.startswith("s3express:")}


def _owner(key: str, arn: str, there: bool) -> dict[str, Any]:
    """The owner's account as AWS fills it: the ARN's account, and no key while the thing is not there (the harder case,
    as for buckets in needs)."""
    return {key: arn.split(":")[4]} if there else {}


def needs(world: Any, service: str, region: str, method: str, kw: dict[str, Any]) -> list[Need]:
    """What AWS checks for this call: (action, the resources each of which must be allowed, what conditions read)."""
    op, account = operation(service, method), world.account
    bucket = kw.get("Bucket")
    out: list[Need] = []
    if service == "s3" and (op == "ListDirectoryBuckets" or _is_express(bucket)):
        if op == "ListDirectoryBuckets":
            return [("s3express:ListAllMyDirectoryBuckets", ["*"], {})]
        arn = f"arn:aws:s3express:{region}:{account}:bucket/{bucket}"
        kept = (world.buckets.get(bucket) or {}).get("config", {}).get("tagging")
        ctx = {"aws:RequestTag/ManagedBy": _tags(kw).get("ManagedBy"), "aws:ResourceTag/ManagedBy": _tags(kept).get("ManagedBy"),
               **_owner("s3express:ResourceAccount", arn, bucket in world.buckets)}
        action = "s3express:" + setup.IAM_ACTION.get(op, f"s3:{op}").split(":")[1]
        if action in EXPRESS_ACTIONS:
            out.append((action, [arn], ctx))
            if op == "CreateBucket":
                out.append(("s3express:TagResource", [arn], ctx))
            return out
        # A call S3 has no directory-bucket action for (the tool's own code for those buckets never sends it): what AWS
        # would check is not known offline, so it is judged as the same call on a general bucket and the made-up
        # account answers as it does.
    if service == "s3":
        if op == "GetObject":
            return [("s3:GetObject", [f"arn:aws:s3:::{bucket}/{kw.get('Key', '')}"], {})]
        if op == "ListObjectsV2":
            return [("s3:ListBucket", [f"arn:aws:s3:::{bucket}"], {})]
        # AWS fills s3:ResourceAccount with the bucket owner's account. Whether it sends the key while no such bucket is
        # there its pages do not say, so here it does not: the harder case, which the role must stand.
        owner = account if bucket in world.buckets else OTHER_ACCOUNT if bucket in world.others else None
        arns, ctx = [f"arn:aws:s3:::{bucket}" if bucket else "*"], {"s3:ResourceAccount": owner} if owner else {}
        out.append((setup.IAM_ACTION.get(op, f"s3:{op}"), arns, ctx))
        if op == "CreateBucket":      # what AWS also checks for the headers of this call (its API page, Permissions)
            out += [(a, arns, ctx) for a in ([] if "ObjectOwnership" not in kw else ["s3:PutBucketOwnershipControls"])
                    + (["s3:PutBucketObjectLockConfiguration", "s3:PutBucketVersioning"]
                       if kw.get("ObjectLockEnabledForBucket") else [])]
        if op == "PutBucketReplication":
            for role in _find(kw, "Role"):
                out.append(("iam:PassRole", [str(role)], {"iam:PassedToService": PASSED_TO["s3"]}))
        return out
    if service == "s3control":
        arn = str(kw.get("ResourceArn") or "")
        if ":s3express:" in arn:
            kept = (world.buckets.get(arn.rsplit("/", 1)[-1]) or {}).get("config", {}).get("tagging")
            return [(f"s3express:{op}", [arn], {"aws:RequestTag/ManagedBy": _tags(kw).get("ManagedBy"),
                                                "aws:ResourceTag/ManagedBy": _tags(kept).get("ManagedBy"),
                                                **_owner("s3express:ResourceAccount", arn, arn.rsplit("/", 1)[-1] in world.buckets)})]
        action = setup.ACCOUNT_IAM_ACTION.get(op, f"s3:{op}")
        if arn:
            resource = arn
        elif "Name" in kw and "AccessPoint" in op:
            resource = f"arn:aws:s3:{region}:{account}:accesspoint/{kw['Name']}"
        elif "JobId" in kw:
            resource = f"arn:aws:s3:{region}:{account}:job/{kw['JobId']}"
        elif "ConfigId" in kw:
            resource = f"arn:aws:s3:{region}:{account}:storage-lens/{kw['ConfigId']}"
        else:
            resource = "*"
        point = ":accesspoint/" in resource and any(p["AccessPointArn"] == resource for p in world.access_points.values())
        ctx = _owner("s3:ResourceAccount", resource, point)
        out.append((action, [resource], ctx))
        if op == "CreateAccessPoint":
            out.append(("s3:TagResource", [resource], ctx))
        if op == "CreateJob":
            out.append(("iam:PassRole", [str(kw.get("RoleArn"))], {"iam:PassedToService": PASSED_TO["s3control"]}))
        return out
    if service == "kms":
        key = str(kw.get("KeyId") or "")
        named = key.split(":", 5)[-1] if key.startswith("arn:") else key
        key_region = key.split(":")[3] if key.startswith("arn:") else region
        key_account = key.split(":")[4] if key.startswith("arn:") else account
        # The made-up account has one key per region, under the alias the settings name it by.
        aliases = [Settings().kms_alias] if key_account == account else []
        ident = named.removeprefix("key/") if named.startswith("key/") else "made-up-key"
        ctx = {"kms:ResourceAliases": aliases, "kms:GrantOperations": list(kw.get("Operations") or []),
               "kms:GrantConstraintType": next(iter(kw.get("Constraints") or {}), None),
               "kms:BypassPolicyLockoutSafetyCheck": "true" if kw.get("BypassPolicyLockoutSafetyCheck") else "false"}
        return [(f"kms:{op}", [f"arn:aws:kms:{key_region}:{key_account}:key/{ident}" if key else "*"], ctx)]
    if service == "iam":
        if "RoleName" in kw:
            return [(f"iam:{op}", [f"arn:aws:iam::{account}:role/{kw['RoleName']}"], {})]
        return [(f"iam:{op}", ["*"], {})]
    if service == "s3tables":
        arn = kw.get("tableBucketARN") or kw.get("resourceArn") or (
            f"arn:aws:s3tables:{region}:{account}:bucket/{kw['name']}" if op == "CreateTableBucket" else "*")
        there = any(str(arn).endswith(f":bucket/{name}") or f":bucket/{name}/" in str(arn) for _, name in world.table_buckets)
        return [(a, [str(arn)], _owner("aws:ResourceAccount", str(arn), there))
                for a in setup.TABLES_IAM_ACTION.get(op, [f"s3tables:{op}"])]
    if service == "glue":
        for a in setup.TABLES_IAM_ACTION.get(op, [f"glue:{op}"]):
            out.append((a, [f"arn:aws:glue:{region}:{account}:connection/aws:s3tables"] if a == "glue:PassConnection" else
                        [f"arn:aws:glue:{region}:{account}:catalog", f"arn:aws:glue:{region}:{account}:catalog/s3tablescatalog"], {}))
        return out
    if service == "guardduty":
        ident = kw.get("MalwareProtectionPlanId") or "*"
        out.append((f"guardduty:{op}", [f"arn:aws:guardduty:{region}:{account}:malware-protection-plan/{ident}"], {}))
        if op in ("CreateMalwareProtectionPlan", "UpdateMalwareProtectionPlan"):
            if op.startswith("Create"):
                out.append(("guardduty:TagResource", out[0][1], {}))
            for role in _find(kw, "Role"):
                out.append(("iam:PassRole", [str(role)], {"iam:PassedToService": PASSED_TO["guardduty"]}))
        return out
    if service == "backup":
        # The tag given with a new plan, and the tag of the plan that is there (no key when it has none).
        given, kept = (kw.get("BackupPlanTags") or {}).get("ManagedBy"), (
            (world.backup_plans.get(kw.get("BackupPlanId")) or {}).get("tags") or {}).get("ManagedBy")
        ctx = {**({"aws:RequestTag/ManagedBy": given} if given else {}), **({"aws:ResourceTag/ManagedBy": kept} if kept else {})}
        out.append((f"backup:{op}", ["*"], ctx))
        if op == "CreateBackupPlan":
            out.append(("backup:TagResource", ["*"], ctx))
        if op == "CreateBackupSelection":
            for role in _find(kw, "IamRoleArn"):
                out.append(("iam:PassRole", [str(role)], {"iam:PassedToService": PASSED_TO["backup"]}))
        return out
    if service == "identitystore":
        store = f"arn:aws:identitystore::{account}:identitystore/{kw.get('IdentityStoreId', 'd-0000000000')}"
        more = {"ListUsers": ["arn:aws:identitystore:::user/*"], "ListGroups": ["arn:aws:identitystore:::group/*"],
                "ListGroupMemberships": [f"arn:aws:identitystore:::group/{kw.get('GroupId', '*')}",
                                         "arn:aws:identitystore:::membership/*"]}.get(op, [])
        return [(f"identitystore:{op}", [store, *more], {})]
    if service == "accessanalyzer":
        return [(setup.ANALYZER_IAM_ACTION.get(op, f"access-analyzer:{op}"), ["*"], {})]
    return [(f"{PREFIX.get(service, service)}:{op}", ["*"], {})]


# ------------------------------------------------------------ the verdict

def _test(operator: str, wanted: Any, have: Any) -> bool:
    """One condition test, for the operators the role uses. An operator not known here does not hold."""
    wanted = [str(w) for w in _all(wanted)]
    if operator in ("StringEquals", "StringEqualsIfExists", "Bool"):
        return have is not None and not isinstance(have, list) and str(have) in wanted
    if operator == "ForAnyValue:StringEquals":
        return any(str(h) in wanted for h in _all(have))
    if operator == "ForAllValues:StringEquals":
        return all(str(h) in wanted for h in _all(have))
    return False


def _holds(statement: dict[str, Any], ctx: dict[str, Any]) -> tuple[bool, str]:
    for operator, tests in (statement.get("Condition") or {}).items():
        for key, wanted in tests.items():
            if operator.endswith("IfExists") and key not in ctx:
                continue
            if key not in ctx or not _test(operator, wanted, ctx[key]):
                return False, f"{operator} {key}: wants {wanted}, the call has {ctx.get(key)!r}"
    return True, ""


def verdict(role: dict[str, Any], action: str, resource: str, ctx: dict[str, Any] | None = None) -> tuple[str, str]:
    """("allowed", the statement) | ("refused", the Deny statement) | ("missing", why): as AWS decides it, the
    conditions with it."""
    ctx = ctx or {}
    near = ""
    for n, st in enumerate(role["Statement"]):
        if st["Effect"] == "Deny" and _hit(st["Action"], action) and _hit(st.get("Resource", "*"), resource) and _holds(st, ctx)[0]:
            return "refused", st.get("Sid") or f"statement {n + 1}"
    for n, st in enumerate(role["Statement"]):
        if st["Effect"] != "Allow" or not _hit(st["Action"], action):
            continue
        name = st.get("Sid") or f"statement {n + 1}"
        if not _hit(st["Resource"], resource):
            near = near or f"{name} allows it, but not on this resource"
            continue
        ok, why = _holds(st, ctx)
        if ok:
            return "allowed", name
        near = f"{name} allows it only on a condition that does not hold ({why})"
    return "missing", near or "no statement names the action"


# A client's own helpers, not calls to AWS. A paged call is judged when its pager is asked for (enforce).
NOT_CALLS = {"get_paginator", "can_paginate", "get_waiter", "close"}
# The request of the service a call is made for ("GET /v1/pages/buckets"); "" in the background.
NOW = threading.local()


class Judge:
    """Holds each call against the role; keeps every call and verdict (calls) and writes them to a file."""

    def __init__(self, role: dict[str, Any], path: str = "", refuse: bool = True) -> None:
        self.role, self.path, self.refuse = role, path, refuse
        self.on = False
        self.calls: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    def note(self, line: dict[str, Any]) -> None:
        with self._lock:
            self.calls.append(line)
            if self.path:
                with open(self.path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(line) + "\n")

    def judge(self, world: Any, service: str, region: str, method: str, kw: dict[str, Any]) -> None:
        if not self.on or method in NOT_CALLS:
            return
        for action, resources, ctx in needs(world, service, region, method, kw):
            for resource in resources:
                found, why = verdict(self.role, action, resource, ctx)
                self.note({"service": service, "region": region, "call": operation(service, method), "action": action,
                           "resource": resource, "verdict": found, "why": why, "during": getattr(NOW, "request", "")})
                if found != "allowed" and self.refuse:
                    code = "AccessDenied" if service in PLAIN_CODE else "AccessDeniedException"
                    tail = ("with an explicit deny in an identity-based policy" if found == "refused" else
                            f"because no identity-based policy allows the {action} action")
                    raise SAMPLE.SampleError(code, f"User: {ROLE_SESSION} is not authorized to perform: {action} on "
                                                   f"resource: {resource} {tail}")


_NOW: dict[str, Judge] = {}      # the judge the hooks ask: the latest one handed to enforce


class _Latest:
    """Stands where the hooks hold a judge, and passes each question to the latest one."""

    def __getattr__(self, name: str) -> Any:
        return getattr(_NOW["judge"], name)


def enforce(judge: Judge) -> None:
    """Hooks the judge in before sample mode's own made-up refusals, for every made-up account and reader. The hooks
    are put in once in a process; a later judge takes the place of the one before."""
    first = "judge" not in _NOW
    _NOW["judge"] = judge
    if not first:
        return
    judge = _Latest()       # type: ignore[assignment]
    earlier = SAMPLE.World.refuse_denied

    def refuse(self: Any, service: str, region: str, name: str, kw: dict[str, Any]) -> None:
        judge.judge(self, service, region, name, kw)
        earlier(self, service, region, name, kw)

    SAMPLE.World.refuse_denied = refuse       # type: ignore[method-assign]
    pager = SAMPLE.FakeService.get_paginator

    def get_paginator(self: Any, name: str) -> Any:
        """A paged call (the roles, the VPCs, the people): judged when the pager is asked for; what it is asked with is
        not known yet, so on the widest resource of its kind."""
        with self.w.one_call:
            judge.judge(self.w, self.service, self.region, name, {})
        return pager(self, name)

    SAMPLE.FakeService.get_paginator = get_paginator     # type: ignore[method-assign]

    def reader(self: Any, region: str, bucket: str, folder: str) -> Any:
        from tidewater_s3.inventory_health import InventoryReader
        world = self.world

        def check(name: str, kw: dict[str, Any]) -> None:
            judge.judge(world, "s3", region, name, kw)
        return InventoryReader(SAMPLE._OneAtATime(SAMPLE._ReportFiles(world), world.one_call, check), bucket, folder)

    SAMPLE.SampleAws.inventory_reader = reader     # type: ignore[method-assign]
    other = SAMPLE.SampleAws.for_account

    def for_account(self: Any, number: str) -> Any:
        if judge.on and number != self.world.account:
            judge.note({"service": "sts", "region": "", "call": "AssumeRole", "action": "sts:AssumeRole",
                        "resource": f"arn:aws:iam::{number}:role/*", "verdict": "missing", "why": "no statement names the action"})
            raise SAMPLE.SampleError("AccessDenied", f"User: {ROLE_SESSION} is not authorized to perform: sts:AssumeRole")
        return other(self, number)

    SAMPLE.SampleAws.for_account = for_account     # type: ignore[method-assign]


# ------------------------------------------------------------ the service

def connect(settings: Settings) -> None:
    """This computer's sign-in as Connect AWS saves it, in the install's own state folder: what tells the pages that
    the setup file made this install (offered.by_setup_file). Its settings file and AWS config are throwaway ones there."""
    from tidewater_s3 import connect as C
    folder = Path(settings.state_dir) / "connect-aws"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "settings.toml"
    path.write_text(f'state_dir = "{settings.state_dir}"\n', encoding="utf-8")
    C.certificate(settings)
    ids = "3f9c2a71-5b0e-4c1d-9a62-e0d4b7a81c55:b81d04ce-7a23-4f6e-8c90-2d5f1e63a9b7"
    C.save(C.parse(f"tidewater-connect:2:{ACCOUNT}:{REGION}:{ids}:tidewater"), settings, path=path,
           aws_config=folder / "config")


def build(calls: str = "", plugin_id: str = "", check: bool = True, refuse: bool = True,
          connected: bool = True) -> tuple[Any, Any, Judge]:
    """(the made-up install, the tool, the judge): the made-up account as sample mode seeds it, then the settings of a
    normal install and the judge on, then one kept check with that role, as the service runs right after setup."""
    from tidewater_s3 import cli
    from tidewater_s3.web import BucketsTool

    judge = Judge(file_role(), calls, refuse)
    enforce(judge)
    made = SAMPLE.Sample(Settings())
    settings = replace(install_settings(), state_dir=made.settings.state_dir, plugin_id=plugin_id or made.settings.plugin_id,
                       stats_refresh_hours=made.settings.stats_refresh_hours)
    if connected:
        connect(settings)
    made.settings = settings
    made.aws.world.role_arn = settings.role_arn
    judge.on = True
    if check:
        run = cli._kept_check(argparse.Namespace(settings=None, profile=None))
        judge.note({"marker": "check", "ran": bool(run(settings, made.aws))})
    tool = BucketsTool(settings, made.aws, made.state)
    return made, tool, judge


def main(argv: list[str] | None = None) -> int:
    from tidewater_s3.web import S3Service, make_server, openapi_doc

    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--calls", default=os.environ.get("TW_S3_ROLE_CALLS", ""))
    parser.add_argument("--plugin-id", default=os.environ.get("TW_S3_PLUGIN_ID", ""))
    parser.add_argument("--no-check", action="store_true")
    parser.add_argument("--no-role", action="store_true",
                        help="the control: the same install, every call judged and written down, none refused")
    args = parser.parse_args(argv)
    made, tool, _ = build(args.calls, args.plugin_id, check=not args.no_check, refuse=not args.no_role)
    inner = S3Service.handle

    def handle(self: Any, method: str, target: str, headers: Any = None, body: bytes = b"") -> Any:
        NOW.request = f"{method} {target.split('?')[0]}"
        try:
            return inner(self, method, target, headers, body)
        finally:
            NOW.request = ""

    S3Service.handle = handle     # type: ignore[method-assign]
    try:
        service = S3Service(tool, None, open=True, tool_id=tool.s.plugin_id, openapi_doc=openapi_doc())
        server = make_server(service, "127.0.0.1", args.port)
        how = "only watched (the control)" if args.no_role else "enforced"
        sys.stdout.write(f"Serving at http://127.0.0.1:{server.server_address[1]}/v1/ with the setup file's role {how}\n")
        sys.stdout.flush()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
    finally:
        made.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
