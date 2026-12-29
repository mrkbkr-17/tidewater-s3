"""MFA delete on a bucket: shown on the bucket page and checked before any plan or apply touches versions.

S3's GetBucketVersioning answers MFADelete "Enabled" when MFA delete is on. With it on, S3 asks for the AWS
account root user's MFA code (the x-amz-mfa step) to delete an object version or change versioning state, and it
does not allow a lifecycle configuration at all on such a bucket. tw-s3 runs with its own role, has no prompt for
a code, and never sends one, so plans that would delete versions (lifecycle rules, or deleting a version) or
change versioning say plainly that they need the root MFA step and stop before any call is made. apply checks
again, for a plan made before MFA delete was turned on.
"""

from __future__ import annotations

from typing import Any, Iterable

ROOT_MFA_STEP = "root MFA step"
# Not one with protection.MFA_DELETE_DETAILS: people read both sentences, and they differ.
# The AWS console cannot turn it off (AWS's guide, "Configuring MFA delete"): only a command or the API, as the root user.
HOW = ("Only the root user can turn MFA delete off, and only with a command: the AWS console can't. The bucket's page in "
       "Tidewater shows the steps")
TURN_OFF = f"{HOW}. Then make the plan again."


def is_on(found: dict[str, Any] | None) -> bool:
    """Whether describe() read MFA delete as on for this bucket."""
    return bool(found and found.get("mfa_delete"))


def changes_versioning(calls: Iterable[Any]) -> bool:
    """A call that sets the bucket's versioning state (S3 asks for MFA when MFA delete is on)."""
    return any(getattr(c, "operation", "") == "PutBucketVersioning" for c in calls)


def writes_lifecycle(calls: Iterable[Any]) -> bool:
    """A call that writes lifecycle rules (S3 does not allow them on a bucket with MFA delete on)."""
    return any(getattr(c, "operation", "") == "PutBucketLifecycleConfiguration" for c in calls)


def _rule_deletes_versions(rule: Any) -> bool:
    if not isinstance(rule, dict):
        return False
    if rule.get("NoncurrentVersionExpiration"):
        return True
    expiration = rule.get("Expiration")
    return isinstance(expiration, dict) and bool(expiration)


def deletes_versions(calls: Iterable[Any]) -> bool:
    """A call that would have S3 delete object versions: lifecycle expiration, or deleting a named version."""
    for call in calls:
        operation = getattr(call, "operation", "")
        params = getattr(call, "parameters", None) or {}
        if operation == "PutBucketLifecycleConfiguration":
            rules = (params.get("LifecycleConfiguration") or {}).get("Rules") or []
            if any(_rule_deletes_versions(rule) for rule in rules):
                return True
        elif operation == "DeleteObject" and params.get("VersionId"):
            return True
        elif operation == "DeleteObjects":
            objects = (params.get("Delete") or {}).get("Objects") or []
            if any(isinstance(obj, dict) and obj.get("VersionId") for obj in objects):
                return True
    return False


def problems(calls: Iterable[Any], found: dict[str, Any] | None) -> dict[str, str]:
    """What stops a plan on a bucket with MFA delete on, by field; {} when nothing in the plan needs the root MFA step."""
    if not is_on(found):
        return {}
    calls = tuple(calls)
    versioning = changes_versioning(calls)
    lifecycle = writes_lifecycle(calls)
    deletes = deletes_versions(calls)
    out = {
        "versioning": (
            "MFA delete is on for this bucket: changing versioning needs the root MFA step (the AWS account's root "
            "user signs in with an MFA code, which tw-s3 cannot ask for). " + TURN_OFF
        ),
        "lifecycle": (
            "MFA delete is on for this bucket: S3 does not allow lifecycle rules with MFA delete on, and this plan "
            "would have S3 delete object versions. That needs the root MFA step first. " + TURN_OFF
            if deletes else
            "MFA delete is on for this bucket: S3 does not allow lifecycle rules with MFA delete on, and this plan "
            "would change them. That needs the root MFA step first. " + TURN_OFF
        ),
        "versions": (
            "MFA delete is on for this bucket: deleting an object version needs the root MFA step (the AWS account's "
            "root user signs in with an MFA code, which tw-s3 cannot ask for). " + TURN_OFF
        ),
    }
    if not versioning:
        del out["versioning"]
    if not lifecycle:
        del out["lifecycle"]
    if not (deletes and not lifecycle):
        del out["versions"]
    return out


def apply_message(problems: dict[str, str]) -> str:
    """What an apply says when it refuses a plan because of MFA delete."""
    return " ".join(problems.values()) + " Nothing was changed."


def check(plan: Any, found: dict[str, Any] | None) -> Any:
    """Raise PlanRefused when plan makes calls that need the root MFA step; else return plan."""
    if found_problems := problems(plan.calls, found):
        from .recipe import PlanRefused
        raise PlanRefused(found_problems)
    return plan


__all__ = ["HOW", "ROOT_MFA_STEP", "TURN_OFF", "apply_message", "check", "changes_versioning", "deletes_versions", "is_on", "problems",
           "writes_lifecycle"]
