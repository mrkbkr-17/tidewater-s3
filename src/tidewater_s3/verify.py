"""Read a bucket's settings back (never its objects) and compare them with what the recipe expects."""

from __future__ import annotations

from typing import Any, Iterable

from tidewater_toolkit.apply import error_code

from . import lifecycle as LIFECYCLE
from . import unread as UNREAD
from .encryption import uses_kms
from .plan import same
from .recipe import lifecycle_summary
from .systemtags import own, read_set

__all__ = ["NO_TAG", "describe", "difference_text", "differences", "error_code", "tags_to_go", "tags_written"]

# A tag a difference finds missing (or one that should not be there) reads in words, not as None or null.
NO_TAG = "no such tag"
LONG_POLICY = 2000   # characters: a policy longer than this is counted in words on a page, not printed


def tag_side(setting: Any, value: Any) -> str | None:
    """NO_TAG for the missing side of a tag difference; None for anything else (shown as it is)."""
    return NO_TAG if value is None and isinstance(setting, str) and setting.startswith("tag ") else None


def rules_text(d: dict[str, Any]) -> str:
    """The lifecycle difference in words, rule by rule; "" for any other difference."""
    return LIFECYCLE.difference(d.get("expected"), d.get("found")) if d.get("setting") == "lifecycle" else ""


def difference_text(d: dict[str, Any]) -> str:
    """"expected 'x', found 'y'" for one difference, as the pages show it; lifecycle rules in words."""
    if words := rules_text(d):
        return words
    def side(v: Any) -> str:
        return tag_side(d.get("setting"), v) or repr(v)
    was, now = side(d.get("expected")), side(d.get("found"))
    if d.get("setting") == "policy" and max(len(was), len(now)) > LONG_POLICY:     # up to 20 KB each: in words
        was, now = (UNREAD.policy_words(v) if v else side(v) for v in (d.get("expected"), d.get("found")))
        now += ", not the same" if was == now else ""
    return f"expected {was}, found {now}"


def default_encryption(config: dict[str, Any] | None) -> dict[str, Any]:
    """{algorithm, kms_key} of a bucket's ServerSideEncryptionConfiguration; both None when it sets nothing."""
    rule = ((config or {}).get("Rules") or [{}])[0]
    default = rule.get("ApplyServerSideEncryptionByDefault", {})
    return {"algorithm": default.get("SSEAlgorithm"), "kms_key": default.get("KMSMasterKeyID")}


def describe(client: Any, bucket: str, account_id: str) -> dict[str, Any]:
    """The bucket's current settings, in the same shape as a plan's expected settings."""
    owner = {"Bucket": bucket, "ExpectedBucketOwner": account_id}

    def read(method: str, missing: tuple[str, ...] = ()) -> dict[str, Any] | None:
        try:
            return getattr(client, method)(**owner)
        except Exception as e:
            if error_code(e) in missing:
                return None
            raise

    pab = read("get_public_access_block", ("NoSuchPublicAccessBlockConfiguration",))
    ownership = read("get_bucket_ownership_controls", ("OwnershipControlsNotFoundError",))
    encryption = read("get_bucket_encryption", ("ServerSideEncryptionConfigurationNotFoundError",))
    versioning = read("get_bucket_versioning") or {}
    lifecycle = read("get_bucket_lifecycle_configuration", ("NoSuchLifecycleConfiguration",))
    policy = read("get_bucket_policy", ("NoSuchBucketPolicy",))
    tagging = read("get_bucket_tagging", ("NoSuchTagSet",))
    logging = (read("get_bucket_logging") or {}).get("LoggingEnabled")

    config = (encryption or {}).get("ServerSideEncryptionConfiguration") or {}
    default = default_encryption(config)
    bucket_key = (config.get("Rules") or [{}])[0].get("BucketKeyEnabled", False)
    rules = (ownership or {}).get("OwnershipControls", {}).get("Rules") or [{}]
    tags = own(read_set((tagging or {}).get("TagSet")))   # AWS's own aws: tags left out
    # Object lock is read only for buckets the tool made with it (its tag), so other buckets cost no extra call.
    lock = {"object_lock": object_lock(read("get_object_lock_configuration", ("ObjectLockConfigurationNotFoundError",)))} \
        if "TwObjectLock" in tags else {}
    return {
        "public_access_block": (pab or {}).get("PublicAccessBlockConfiguration"),
        "object_ownership": rules[0].get("ObjectOwnership"),
        **({"bucket_key": bucket_key} if uses_kms(default) else {}),
        "encryption": default,
        "versioning": versioning.get("Status"),
        # S3 returns MFADelete only for a bucket configured with MFA delete; on reads as True (mfa_delete.py).
        **({"mfa_delete": True} if str(versioning.get("MFADelete") or "").lower() == "enabled" else {}),
        "lifecycle": lifecycle_summary((lifecycle or {}).get("Rules", [])),
        "policy": UNREAD.load(policy["Policy"]) if policy else None,
        "tags": tags,
        "logging": {"bucket": logging["TargetBucket"], "prefix": logging.get("TargetPrefix", "")} if logging else None,
        **lock,
        # S3 leaves files under 128 KB in Standard unless the bucket says otherwise (by hand only).
        **({"small_files_move": True}
           if (lifecycle or {}).get("TransitionDefaultMinimumObjectSize") == "varies_by_storage_class" else {}),
    }


def object_lock(answer: dict[str, Any] | None) -> dict[str, Any] | None:
    """{"mode", "days"} of the bucket's default retention; None when object lock is off. A retention set in years
    (by hand: the tool sets days) adds "years", so it reads as what it is rather than as no days."""
    config = (answer or {}).get("ObjectLockConfiguration") or {}
    if config.get("ObjectLockEnabled") != "Enabled":
        return None
    rule = (config.get("Rule") or {}).get("DefaultRetention") or {}
    out = {"mode": rule.get("Mode"), "days": rule.get("Days")}
    if rule.get("Years") is not None:
        out["years"] = rule["Years"]
    return out


def _whole_bucket(rules: Any) -> Any:
    """A 0.1 plan's rules name no folder, as every rule was for all files."""
    if not isinstance(rules, dict):
        return rules
    return {k: {"prefix": "", **r} if isinstance(r, dict) and "filter" not in r else r for k, r in rules.items()}


def tags_written(plan: Any) -> dict[str, str] | None:
    """The bucket's tags as the plan's own call writes them; None when it writes none."""
    call = next((c for c in plan.calls if c.service == "s3" and c.operation == "PutBucketTagging"), None)
    return None if call is None else {t["Key"]: t.get("Value", "") for t in call.parameters.get("Tagging", {}).get("TagSet", [])}


def tags_to_go(plan: Any) -> list[str]:
    """The names of the tags the plan takes away: on the bucket before it, and not in the set it writes."""
    after = tags_written(plan)
    return [] if after is None else sorted(set((plan.before or {}).get("tags") or {}) - set(after))


def differences(expected: dict[str, Any], found: dict[str, Any], gone: Iterable[str] = ()) -> list[dict[str, Any]]:
    """Where a bucket differs from what it should be. Empty means all as expected.

    Tags: every tag the recipe sets must be there with its value; tags people added on top
    are theirs and are not a difference. gone: the tags a plan just took away (tags_to_go); one still there is a difference.
    """
    out: list[dict[str, Any]] = []
    for key, want in expected.items():
        if key == "tags":
            have_tags = found.get("tags") or {}
            for name in sorted(set(have_tags) - set(want)):
                if name.startswith("TwGrant"):
                    out.append({"setting": f"tag {name}", "expected": None, "found": have_tags[name]})
            for name in sorted(want):
                if want[name] != have_tags.get(name):
                    out.append({"setting": f"tag {name}", "expected": want[name], "found": have_tags.get(name)})
        elif key == "logging" and want is None:
            continue  # the settings name no log bucket here: logging is left to people, and on is never looser
        elif key == "bucket_key" and expected.get("encryption") != found.get("encryption"):
            continue  # the encryption itself differs: one difference, and putting it back sets the Bucket Key too
        elif not same(_whole_bucket(want) if key == "lifecycle" else want, found.get(key)):
            out.append({"setting": key, "expected": want, "found": found.get(key)})
    have, said = found.get("tags") or {}, {d["setting"] for d in out}
    out += [{"setting": f"tag {name}", "expected": None, "found": have[name]} for name in gone
            if name in have and f"tag {name}" not in said]
    return out
