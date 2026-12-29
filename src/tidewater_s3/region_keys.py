"""The region's KMS key by its own ARN, where a bucket is given it or compared with it.

The settings name the key by its alias (tw-s3 setup and Connect AWS write alias/tidewater-buckets), and the role's permissions
follow that alias. A bucket must not: AWS looks an alias up at each upload, and deleting the stack deletes the alias and keeps
the key, so new uploads to such a bucket would fail. The ARN comes from KMS (kms:DescribeKey, which the role has for this key).

naming() gives settings a way to ask; settings without one (a plan made offline) keep the alias, and apply fills the ARN in.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from . import trouble as TR
from .encryption import aws_key
from .plan import Plan
from .recipe import PlanRefused, build_plan
from .settings import Settings
from .verify import error_code

KEPT_SECONDS = 300          # an alias can be pointed at another key: asked again after this
UNREAD_SECONDS = 30         # and sooner when KMS refused, as somebody may be fixing it

# Where a plan's calls and expected settings hold a bucket's key.
KEY_FIELDS = frozenset({"KMSMasterKeyID", "ReplicaKmsKeyID", "kms_key"})

FILLED_IN = "The settings name the encryption key by its alias. The key's own ARN is filled in when the plan is applied."
RENAMED = ("The bucket names its encryption key by the key's alias now. This names the key itself, so uploads keep working if the "
           "alias is deleted. It is the same key: files already there open as before.")
BY_ALIAS = (" It names its encryption key by the key's alias. If that alias is deleted (deleting the stack in AWS does that), new "
            "uploads to it fail. The repair plan names the key itself.")
NOT_COMPARED = " Its encryption key was not compared: the key in the settings could not be looked up."


class RegionKeys(dict):
    """kms_keys as the settings hold them, with a way to ask KMS for a key's ARN. Equal to the plain dict."""

    def __init__(self, keys: Any = (), kms_for: Callable[[str], Any] | None = None) -> None:
        super().__init__(keys)
        self.kms_for = kms_for
        self.kept: dict[str, tuple[float, str | PlanRefused]] = {}


def is_alias(key: Any) -> bool:
    """Whether this names a KMS key by an alias's ARN, not by the key's own."""
    return isinstance(key, str) and ":alias/" in key


def naming(settings: Settings, kms_for: Callable[[str], Any] | None) -> Settings:
    """The same settings, asking this sign-in's KMS."""
    return replace(settings, kms_keys=RegionKeys(settings.kms_keys, kms_for))


def able(settings: Settings, kms_for: Callable[[str], Any] | None) -> Settings:
    """naming(), unless the settings can ask already."""
    if kms_for is None or getattr(settings.kms_keys, "kms_for", None) is not None:
        return settings
    return naming(settings, kms_for)


def as_written(settings: Settings) -> Settings:
    """The settings with no way to ask: the key stays as they name it."""
    return replace(settings, kms_keys=dict(settings.kms_keys))


def alias_of(settings: Settings, region: str) -> str:
    """The alias ARN the settings give for the region; "" when they name the key itself, or none."""
    key = settings.kms_keys.get(region)
    return key if is_alias(key) else ""


def arn_for(settings: Settings, region: str) -> str:
    """The region's key as a bucket is to name it. PlanRefused when KMS refuses or has no such alias; any other error (a sign-in
    that ran out, AWS too busy) is raised as it is."""
    key = settings.kms_keys.get(region, "")
    keys = settings.kms_keys
    kms_for = getattr(keys, "kms_for", None)
    if not is_alias(key) or kms_for is None:
        return key
    at, held = keys.kept.get(region, (0.0, None))
    if held is None or time.monotonic() - at > (UNREAD_SECONDS if isinstance(held, PlanRefused) else KEPT_SECONDS):
        held = _ask(kms_for, key, region)
        keys.kept[region] = (time.monotonic(), held)
    if isinstance(held, PlanRefused):
        raise held
    return held


def _ask(kms_for: Callable[[str], Any], key: str, region: str) -> str | PlanRefused:
    try:
        return kms_for(region).describe_key(KeyId=key)["KeyMetadata"]["Arn"]
    except Exception as e:
        code = error_code(e)
        if code == "NotFoundException":
            return PlanRefused({"sensitivity": f"AWS has no key named {key.split(':', 5)[5]} in {region} any more, so the bucket "
                                               "cannot be given its key. Connect AWS again, or name a working key in the settings (kms_keys)"})
        if TR.trouble_words(code) != TR.trouble_words("AccessDenied"):
            raise
        return PlanRefused({"sensitivity": f"this tool may not look up the encryption key in {region} (kms:DescribeKey). Run "
                                           "tw-s3 setup again, then plan again"})


def is_region_key(settings: Settings, region: str, key: str | None) -> bool:
    """Whether a bucket's key is the settings' key for the region, by its alias or its ARN."""
    if not key:
        return False
    return key == settings.kms_keys.get(region) or key == arn_for(settings, region)


def named_as(settings: Settings, region: str, key: str | None) -> str | None:
    """The settings' key, under the name the bucket gives it when that is the same key."""
    try:
        if is_region_key(settings, region, key):
            return key
    except Exception:
        # Only to tell whether somebody chose this key: without an answer the settings' own words stand.
        pass
    return settings.kms_keys.get(region)


def arn_of(settings: Settings, region: str, key: str | None) -> str | None:
    """A bucket's key by its ARN when the bucket names it by the settings' alias; any other key as it is."""
    return arn_for(settings, region) if key and key == alias_of(settings, region) else key


def keep(settings: Settings, region: str, enc: dict[str, Any] | None) -> Settings:
    """For a plan that does not touch the encryption (a limit, a lock, emptying): a bucket on the region's key, by either name
    or when KMS does not say, keeps the name it has."""
    key = (enc or {}).get("kms_key")
    if not key or not alias_of(settings, region):
        return settings
    try:
        ours = getattr(settings.kms_keys, "kms_for", None) is None or is_region_key(settings, region, key)
    except PlanRefused:
        ours = True
    return replace(settings, kms_keys={**settings.kms_keys, region: key}) if ours else as_written(settings)


def keyless(req: Any, settings: Settings, region: str, found: dict[str, Any], account: str, bucket: str) -> Plan:
    """The recipe for a plan that needs no key (emptying, a size limit). As keep(); and where the bucket is to have a key of its
    own and the settings name none for its region, the encryption stays as the bucket has it: neither set nor compared."""
    if req.sensitivity not in settings.kms_required or settings.kms_keys.get(region):
        return build_plan(req, keep(settings, region, found["encryption"]), account, name=bucket)
    # The recipe refuses to be made without a key, so it gets a word in its place, taken out again below.
    plan = build_plan(req, replace(settings, kms_keys={**settings.kms_keys, region: "none"}), account, name=bucket)
    as_it_is = {k: found[k] for k in ("encryption", "bucket_key") if k in found}
    return replace(plan, calls=tuple(c for c in plan.calls if c.operation != "PutBucketEncryption"),
                   expected={**{k: v for k, v in plan.expected.items() if k not in ("encryption", "bucket_key")}, **as_it_is})


def same_key(alias: str, target: dict[str, Any], found: dict[str, Any] | None) -> bool:
    """Whether the bucket's encryption (found) differs from the wanted one only in naming the same key by its alias."""
    found = found or {}
    return bool(alias) and found.get("kms_key") == alias and not is_alias(target.get("kms_key")) \
        and found.get("algorithm") == target.get("algorithm")


def expect(plan: Plan, settings: Settings, found: dict[str, Any] | None,
           stops: Callable[[Exception], Any]) -> tuple[Plan, str]:
    """A recipe made with as_written() settings, its key by ARN, to compare a bucket's encryption (found) with; and what to add
    to the check's message. When KMS does not say which key it is, a key of the bucket's own is not called a difference.
    stops: whether an error ends the whole check."""
    enc, region = plan.expected["encryption"], plan.region
    if not is_alias(enc.get("kms_key")):
        return plan, ""
    found, words = found or {}, ""
    try:
        arn = arn_for(settings, region)
        if is_alias(arn):       # nothing to ask with
            raise LookupError(region)
        want = {**enc, "kms_key": arn}
    except Exception as e:
        if stops(e):
            raise
        own = found.get("kms_key") and not aws_key(found) and found.get("algorithm") == enc["algorithm"]
        want = dict(found) if own else enc
        words = NOT_COMPARED if own and found["kms_key"] != enc["kms_key"] else ""
    if same_key(enc["kms_key"], want, found):
        words = BY_ALIAS
    return replace(plan, expected={**plan.expected, "encryption": want}), words


def not_by_alias(target: Plan, found: dict[str, Any] | None) -> Plan:
    """A recipe made with settings that cannot ask KMS (a program of one's own), for a bucket that names its key by ARN: the key
    stays as it is. The alias is never written over an ARN."""
    enc, found = target.expected["encryption"], found or {}
    if not is_alias(enc.get("kms_key")) or ":key/" not in str(found.get("kms_key")) or found.get("algorithm") != enc["algorithm"]:
        return target
    return _named(target, {enc["kms_key"]: found["kms_key"]})


def _named(plan: Plan, names: dict[str, str]) -> Plan:
    """The plan with each key in names called by its other name, in its calls and in what is read back after them."""
    def swap(value: Any) -> Any:
        if isinstance(value, dict):
            return {k: names.get(v, v) if k in KEY_FIELDS and isinstance(v, str) else swap(v) for k, v in value.items()}
        return [swap(v) for v in value] if isinstance(value, list) else value

    return replace(plan, calls=tuple(replace(c, parameters=swap(c.parameters)) for c in plan.calls), expected=swap(plan.expected))


def fill(plan: Plan, settings: Settings) -> Plan:
    """A plan that sets the settings' alias on a bucket or on its copies (made offline, or by an earlier version), with the
    key's own ARN. A plan that sets no alias is given back as it is, and KMS is not asked."""
    aliases = {alias: region for region in settings.kms_keys if (alias := alias_of(settings, region))}
    used: set[str] = set()

    def look(value: Any) -> None:
        for k, v in value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ():
            if k in KEY_FIELDS and isinstance(v, str) and v in aliases:
                used.add(v)
            look(v)

    for call in plan.calls:
        if call.operation in ("PutBucketEncryption", "PutBucketReplication"):
            look(call.parameters)
    return _named(plan, {alias: arn_for(settings, aliases[alias]) for alias in sorted(used)}) if used else plan
