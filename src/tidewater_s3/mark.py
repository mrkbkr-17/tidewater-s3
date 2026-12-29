"""The mark on what S3 makes: ManagedBy = tidewater-s3, as every Tidewater tool has one. It was tidewater-buckets before.

- Both are this tool's (Settings.marks). What has the old mark keeps it: nothing is tagged again by itself, and a change to such a
  bucket writes the mark it has (as_it_is).
- New things get the new mark once the AWS role allows it. A role made with an earlier setup file lets S3 make a high-speed bucket or a
  scan only with the old one, so S3 writes the old one until the stack is updated (in_effect).
- Whether the role allows it is asked of AWS's own simulator, with a permission the role has already: by the nightly check, and when
  something is made while it is not known yet, at most once in ASK_AGAIN seconds (learn). Only a yes or a no is kept, in the state
  folder, by role; no answer changes nothing.

An own managed_by in the settings is one mark: it is used as it is.
"""

from __future__ import annotations

import json
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Mapping

from .recipe import TAG_MANAGED_BY as TAG
from .settings import MARK, OLD_MARK, Settings

FILE = "mark-allowed.json"
ASK_AGAIN = 600.0
IAM_REGION = "us-east-1"
_asked: dict[tuple[str, str], float] = {}       # (state folder, role) -> when AWS was asked, by this process


def _one_of_ours(settings: Any) -> bool:
    return settings.managed_by in (MARK, OLD_MARK)


def _file(settings: Any) -> Path:
    return Path(settings.state_dir).expanduser() / FILE


def _kept(settings: Any) -> list[str]:
    """The roles that allow the new mark. A note that can't be read counts as none: the old mark works with every role."""
    try:
        doc = json.loads(_file(settings).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):  # none kept yet, or damaged: the docstring
        return []
    roles = doc.get("roles") if isinstance(doc, dict) else None
    return [r for r in roles if isinstance(r, str)] if isinstance(roles, list) else []


def in_effect(settings: Settings) -> Settings:
    """The settings with the mark new things get. Without a role of S3's own nothing is limited to the old mark."""
    if not _one_of_ours(settings):
        return settings
    mark = MARK if not settings.role_arn or settings.role_arn in _kept(settings) else OLD_MARK
    return settings if mark == settings.managed_by else replace(settings, managed_by=mark)


def as_it_is(settings: Settings, tags: dict[str, str]) -> Settings:
    """The settings to work on something that is there already: it keeps the mark it has."""
    mark = tags.get(TAG)
    return settings if mark == settings.managed_by or mark not in settings.marks else replace(settings, managed_by=mark)


def as_planned(settings: Settings, plan: Any) -> Settings:
    """The settings to make a plan again with, before it is applied. A plan made before the new mark was in effect gives the old one to
    what it makes. That mark still counts and works with every role, so the plan is good; only a plan made now would say the new one.
    PutBucketTagging is left out: it repeats the mark the bucket has already."""
    given = {mark for c in plan.calls if c.operation != "PutBucketTagging" for mark in _given(c.parameters)}
    return as_it_is(settings, {TAG: OLD_MARK}) if given == {OLD_MARK} else settings


def _given(value: Any) -> list[Any]:
    """Every ManagedBy value in a call, in either form AWS takes tags: {name: value} or {"Key": name, "Value": value}."""
    if isinstance(value, Mapping):
        here = [value[TAG]] if TAG in value else [value.get("Value")] if value.get("Key") == TAG else []
        return here + [mark for v in value.values() for mark in _given(v)]
    if isinstance(value, (list, tuple)):
        return [mark for v in value for mark in _given(v)]
    return []


def allowed(iam: Any, settings: Any, account: str) -> bool | None:
    """AWS's answer: may the role make a high-speed bucket with the new mark? None: no answer that counts."""
    region = settings.default_region
    try:
        page = iam.simulate_principal_policy(
            PolicySourceArn=settings.role_arn, ActionNames=["s3express:CreateBucket"],
            ResourceArns=[f"arn:aws:s3express:{region}:{account}:bucket/tidewater--x-az1--x-s3"],
            ContextEntries=[{"ContextKeyName": f"aws:RequestTag/{TAG}", "ContextKeyValues": [MARK], "ContextKeyType": "string"},
                            {"ContextKeyName": "s3express:ResourceAccount", "ContextKeyValues": [account],
                             "ContextKeyType": "string"}])
        said = {r.get("EvalDecision") for r in page["EvaluationResults"]}
    except Exception:
        # Refused, busy or not reached: not known, so what is kept stays. The old mark goes on working.
        return None
    return said == {"allowed"} if said else None


def learn(settings: Settings, aws: Any, account: str, *, again: bool = False) -> Settings:
    """The settings with the mark in effect now, after asking AWS where that is needed. again: ask also when a yes is kept (the
    nightly check), so a stack put back to an earlier file is noticed."""
    role = settings.role_arn
    if not role or not account or not _one_of_ours(settings):
        return in_effect(settings)
    key = (str(_file(settings)), role)
    known = role in _kept(settings)
    if again or not (known or time.monotonic() - _asked.get(key, -ASK_AGAIN) < ASK_AGAIN):
        _asked[key] = time.monotonic()
        try:
            iam = aws.client("iam", IAM_REGION)
        except Exception:
            # No sign-in now: as no answer above.
            return in_effect(settings)
        answer = allowed(iam, settings, account)
        if answer is not None and answer != known:
            _keep(settings, role, answer)
    return in_effect(settings)


def _keep(settings: Any, role: str, yes: bool) -> None:
    from .keep import write_whole
    roles = [r for r in _kept(settings) if r != role] + ([role] if yes else [])
    try:
        _file(settings).parent.mkdir(parents=True, exist_ok=True)
        write_whole(_file(settings), json.dumps({"version": 1, "roles": roles}) + "\n")
    except OSError:
        pass        # not kept: the old mark goes on, and AWS is asked again later


def forget(settings: Any, role: str) -> None:
    """A connection made or taken away: the next stack may be from another setup file."""
    _asked.pop((str(_file(settings)), role), None)
    if role in _kept(settings):
        _keep(settings, role, False)


def setup_mark(settings: Any) -> str:
    """The mark on what setup makes (the role, the key, the log buckets). No permission names it."""
    return f"{MARK if _one_of_ours(settings) else settings.managed_by}/setup"


def setup_marks(settings: Any) -> tuple[str, ...]:
    """Every mark setup may have put on what it made, the earlier one too."""
    return tuple(f"{m}/setup" for m in settings.marks)


def in_rules(settings: Any) -> Any:
    """The mark in the role's permissions: the new and the old one, or the settings' own."""
    return list(settings.marks) if len(settings.marks) > 1 else settings.managed_by
