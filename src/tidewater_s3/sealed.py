"""What a plan's own words must agree on, read from the plan alone, before anything is asked of AWS.

A plan file's checksum finds a file edited by hand. It is not a signature: somebody who edits a file and works the
checksum out again has a file that reads as whole. So a plan is also refused when its parts do not belong together:
a call that names another bucket or account than the plan does (calls swapped between two plans), a call its kind of
plan never makes, the same setting written twice, or a guardrail turned off. What only the bucket can tell (the plan is
out of date) is apply's to find, before its first change.
"""

from __future__ import annotations

from typing import Any

__all__ = ["ACTIONS", "problem"]

# What a plan does. "create" makes a new bucket; the others act on one that exists.
ACTIONS = ("create", "change", "adopt", "fix", "delete", "metrics", "grant", "revoke", "notify", "backup", "cors", "tiering", "inventory", "replicate",
           "empty", "limit", "lock", "storage", "lens", "access-point", "network", "scan", "tables", "stop-managing")

_RECIPE = frozenset({"PutPublicAccessBlock", "PutBucketOwnershipControls", "PutBucketEncryption", "PutBucketVersioning",
                     "PutBucketLifecycleConfiguration", "PutBucketPolicy", "PutBucketTagging", "PutBucketLogging",
                     "PutObjectLockConfiguration"})
# The kinds apply does not plan again before it makes them: the calls each may hold, every one an S3 call made once.
# (The other kinds are planned again from the bucket as it is and compared whole.)
CALLS = {"create": _RECIPE | {"CreateBucket"}, "change": _RECIPE, "adopt": _RECIPE, "fix": _RECIPE, "storage": _RECIPE,
         "empty": _RECIPE, "limit": frozenset({"PutBucketTagging"}), "stop-managing": frozenset({"PutBucketTagging"}),
         "lock": frozenset({"PutObjectLockConfiguration", "PutBucketTagging"}), "delete": frozenset({"DeleteBucket"}),
         "metrics": frozenset({"PutBucketMetricsConfiguration", "DeleteBucketMetricsConfiguration"})}
_ACCOUNT = ("ExpectedBucketOwner", "AccountId", "BucketAccountId")
CATALOG = "s3tablescatalog"      # the one name of a tables plan that is no table bucket's (tables.CATALOG)


def _under(value: Any, *names: str) -> Any:
    for name in names:
        value = value.get(name) if isinstance(value, dict) else None
    return value


def _elsewhere(plan: Any, call: Any) -> str | None:
    """The other bucket or account a call names, in words, or None."""
    p, bucket = call.parameters, plan.bucket
    if any(key in p and p[key] != plan.account_id for key in _ACCOUNT):
        return "another AWS account"
    named = []
    if call.service == "s3" or "Bucket" in p:
        named.append(p.get("Bucket") == bucket)
    if call.service == "s3tables":
        named += [p[key] == f"arn:aws:s3tables:{plan.region}:{plan.account_id}:bucket/{bucket}"
                  for key in ("tableBucketARN", "resourceArn") if key in p]
        if call.operation == "CreateTableBucket":
            named.append(p.get("name") == bucket)
    scanned = _under(p, "ProtectedResource", "S3Bucket", "BucketName")
    if scanned is not None:
        named.append(scanned == bucket)
    copied = _under(p, "ManifestGenerator", "S3JobManifestGenerator", "SourceBucket")
    if copied is not None:
        named.append(str(copied).endswith(f":::{bucket}"))
    return None if all(named) else "another bucket"


def _loosens(call: Any) -> bool:
    """A guardrail call that would turn its guardrail off: the tool never makes one."""
    p = call.parameters
    if call.operation == "PutBucketVersioning":
        return _under(p, "VersioningConfiguration", "Status") != "Enabled"
    if call.operation == "PutPublicAccessBlock":
        block = p.get("PublicAccessBlockConfiguration")
        return not (isinstance(block, dict) and len(block) == 4 and all(v is True for v in block.values()))
    return False


def problem(plan: Any) -> str | None:
    """Why the plan's parts do not belong together, in a few words, or None when they do."""
    if plan.action == "tables":
        name = CATALOG if plan.request.get("do") == "analytics" else plan.request.get("name")
        if (name, plan.request.get("region")) != (plan.bucket, plan.region):
            return "what it asks for is for another table bucket or region"
    may, made = CALLS.get(plan.action), set()
    for call in plan.calls:
        if where := _elsewhere(plan, call):
            return f"its {call.operation} call is for {where}"
        if _loosens(call):
            return f"its {call.operation} call turns a guardrail off"
        if may is None:
            continue
        if call.service != "s3" or call.operation not in may:
            return f"this kind of plan never makes a {call.operation} call"
        if call.operation in made:
            return f"it makes the {call.operation} call twice"
        made.add(call.operation)
    return None
