"""The bucket recipe: one checked request becomes the exact calls for a safe bucket.

Guardrails are fixed here, never read from settings, so nothing can loosen them:
public access blocked (all four switches), ACLs off (bucket owner enforced),
default encryption on (a KMS key for the sensitivities that need one, and a
refusal rather than weaker encryption when the region has no key), versioning
on, and a bucket policy refusing connections without TLS 1.2 or newer.

Only checked values reach a call: names are short lowercase slugs, choices come
from the settings' lists, retention is a whole number in range, regions match
the AWS pattern and must be in service; the rest is fixed text from this file.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import asdict, dataclass, replace
from typing import Any

from tidewater_toolkit import naming as NAMING
from tidewater_toolkit.cli import Refused
from tidewater_toolkit.dates import day_words  # noqa: F401  (others take it from here)
# The shared naming rule (toolkit 0.5): the parts and the S3 adapter.
from tidewater_toolkit.naming import CODE_CHARS, CODE_RE, new_code, region_short  # noqa: F401

from . import partitions as PARTITIONS
from . import refusals as REFUSALS
from . import shown as NAMES
from . import tag_list as TAG_LIST
from . import transitions as storage
from .plan import ACCOUNT_PLACEHOLDER, Call, Plan
from .settings import FOLDER_SPEC_RE, NEVER, NEVER_WORD, REGION_RE, SLUG_RE, TAG_VALUE_MAX as MAX_TAG_VALUE, TAG_VALUE_RE, Settings, pattern_hyphen_problem

MAX_BUCKET_LEN = 63
ACCOUNT_ID_LEN = 12
MIN_SLUG, MAX_SLUG = 2, 20
# AWS's own rule: CreateBucket in this region takes no LocationConstraint; every other region needs one.
NO_LOCATION_CONSTRAINT = "us-east-1"
# Prefixes and suffixes S3 keeps for itself.
S3_RESERVED_PREFIXES = ("xn--", "sthree-", "amzn-s3-demo-")
S3_RESERVED_SUFFIXES = ("-s3alias", "--ol-s3", "--x-s3", ".mrap")

# The tag keys this tool writes. With the ManagedBy tag they are the record: check reads them back.
TAG_MANAGED_BY = "ManagedBy"
TAG_OWNER = "Owner"
TAG_PURPOSE = "Purpose"
TAG_ENVIRONMENT = "Environment"
TAG_SENSITIVITY = "DataSensitivity"
TAG_RETENTION = "RetentionDays"
TAG_FOLDERS = "Folders"
# Naming: who the bucket is for. Scope is "project" or "personal"; Project names the project.
# Description is free words (it replaced Purpose in the form; Purpose stays readable on older buckets).
TAG_SCOPE = "Scope"
TAG_PROJECT = "Project"
TAG_DESCRIPTION = "Description"
SCOPES = ("project", "personal")
DESCRIPTION_RE = re.compile(r"[\w .:/=+@-]*")
# Object lock, recorded as "mode=days", like governance=30. Only ever set when the bucket is made.
TAG_OBJECT_LOCK = "TwObjectLock"
# Set while S3 empties the bucket by lifecycle; the value is the day emptying started (YYYY-MM-DD).
TAG_EMPTYING = "TwEmptying"
# The Storage card: a bucket's own old-version and unfinished-upload days.
# Without them, the settings' old_version_days and unfinished_upload_days apply, as before.
TAG_OLD_VERSIONS = "TwOldVersionDays"
TAG_UPLOADS = "TwUploadDays"
MAX_KEEP_DAYS = 3650
EMPTY_RULE_ID = "tw-s3-empty"
EMPTY_MARKERS_RULE_ID = "tw-s3-empty-markers"
LOCK_MODES = ("governance", "compliance")
MAX_FOLDER_LEN = 60


class PlanRefused(Refused):
    """The request cannot become a plan. problems maps each field to what is wrong, in plain words, each with the
    step that fixes it (refusals.plain: one line, the fix added when the words do not say it)."""

    def __init__(self, problems: dict[str, str]) -> None:
        super().__init__(REFUSALS.plain_problems(problems))


@dataclass(frozen=True)
class BucketRequest:
    """What a person asks for when they make a bucket; build_plan turns it into the exact settings."""

    owner: str
    # Older buckets' short Purpose word (its own tag, and {purpose} in an older name_pattern). New buckets
    # leave it empty and use description, scope and project.
    purpose: str
    environment: str
    sensitivity: str
    retention_days: int
    region: str = ""
    # Folders (prefixes), each "name" or "name=days" (its own expiry, no longer than the bucket's).
    folders: tuple[str, ...] = ()
    transitions: tuple[str, ...] = ()
    # Object lock, only for a new bucket: "" (none), "governance" or "compliance"; lock_days 0 means the
    # bucket's own retention.
    object_lock: str = ""
    lock_days: int = 0
    # Naming: scope "project" (project names it) or "personal" (the owner); "" on buckets made before.
    scope: str = ""
    project: str = ""
    description: str = ""
    # A personal bucket's short name for its name (the New bucket form's "Your short name", the signed-in person's
    # by default); empty means the owner.
    short_name: str = ""
    # Storage card: days old versions are kept and days before unfinished uploads are cleared; 0: the settings'.
    old_version_days: int = 0
    upload_days: int = 0

    @property
    def scope_name(self) -> str:
        """What a name's {scope} becomes: the project's name, or the owner for a personal bucket."""
        return self.project if self.scope == "project" else (self.short_name or self.owner)

    def to_dict(self) -> dict[str, Any]:
        """The request as a plan keeps it. Fields that are not used are left out, so the plans of older buckets read, and
        count to the same checksum, as when they were made."""
        d = asdict(self)
        d["folders"] = list(self.folders)
        d["retention_days"] = kept_shown(self.retention_days)
        d["transitions"] = list(self.transitions)
        if not self.object_lock:  # plans without object lock read as they did before there was one
            del d["object_lock"], d["lock_days"]
        for key in ("scope", "project", "description", "short_name", "old_version_days", "upload_days"):
            # plans of older buckets read as they did
            if not d[key]:
                del d[key]
        return d

    @staticmethod
    def from_dict(d: dict[str, Any]) -> "BucketRequest":
        """The request read back from a plan; a missing field gets its default. Nothing is checked here (build_plan does)."""
        return BucketRequest(owner=d.get("owner", ""), purpose=d.get("purpose", ""),
                             environment=d.get("environment", ""), sensitivity=d.get("sensitivity", ""),
                             retention_days=kept_read(d.get("retention_days", 0)), region=d.get("region", ""),
                             transitions=tuple(d.get("transitions") or ()),
                             folders=tuple(d.get("folders") or ()),
                             object_lock=d.get("object_lock", ""), lock_days=d.get("lock_days", 0),
                             scope=d.get("scope", ""), project=d.get("project", ""),
                             description=d.get("description", ""), short_name=d.get("short_name", ""),
                             old_version_days=d.get("old_version_days", 0), upload_days=d.get("upload_days", 0))


def kept_shown(days: int) -> int | str:
    """The kept days as plans, tags and answers write them: a number, or never."""
    return NEVER_WORD if days == NEVER else days


SLUG_WORDS = f"use {MIN_SLUG} to {MAX_SLUG} lowercase letters, digits and single hyphens, starting with a letter"


def is_normal_name(value: Any) -> bool:
    """Whether an owner or project follows the naming rule. What a person picks or types must; see may_keep_name."""
    return isinstance(value, str) and MIN_SLUG <= len(value) <= MAX_SLUG and SLUG_RE.fullmatch(value) is not None


def may_keep_name(value: Any) -> bool:
    """Whether a bucket that is there may keep this owner or project, like "Data team": any tag value AWS takes that says
    something. AWS takes no control or invisible characters in a tag (TAG_VALUE_RE)."""
    return isinstance(value, str) and bool(value.strip()) and NAMES.length(value) <= MAX_TAG_VALUE and TAG_VALUE_RE.fullmatch(value) is not None


def picked_name_problems(req: BucketRequest, tags: dict[str, str]) -> dict[str, str]:
    """The owner and project asked for a bucket that is there, when they are new to it and not normal names. The value its
    tag has already is no new pick, so it may stay (check_request looks at that one)."""
    asked = (("owner", TAG_OWNER, req.owner), ("project", TAG_PROJECT, req.project if req.scope == "project" else ""))
    # A form sends its answers without the spaces around them.
    return {field: SLUG_WORDS for field, tag, value in asked
            if value and value not in (tags.get(tag), tags.get(tag, "").strip()) and not is_normal_name(value)}


def kept_read(value: Any) -> Any:
    """The days files are kept, from a plan or a request: the word for never becomes the number the recipe works with."""
    return NEVER if value == NEVER_WORD else value


def parse_retention(value: Any, settings: Settings) -> int:
    """A whole number of days, its digits as text, or a preset name from the settings."""
    if isinstance(value, bool) or isinstance(value, float):
        raise PlanRefused({"retention_days": "enter a whole number of days or a preset name"})
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if text.lower() == NEVER_WORD:
        return NEVER
    if text in settings.retention_presets:
        return settings.retention_presets[text]
    if re.fullmatch(r"[0-9]{1,5}", text):
        return int(text)
    presets = ", ".join(f"{k} ({v})" for k, v in settings.retention_presets.items())
    never = f"{NEVER_WORD}, " if settings.never_delete else ""
    raise PlanRefused({"retention_days": f"enter {never}a whole number of days or a preset: {presets}"})


def parse_folder(spec: str) -> tuple[str, int | None]:
    """'landing' -> ('landing', None); 'landing=30' or 'landing:30' -> ('landing', 30). ValueError if not a folder."""
    if not isinstance(spec, str) or not FOLDER_SPEC_RE.fullmatch(spec.strip().strip("/")):
        raise ValueError(spec)
    text = spec.strip().strip("/").replace(":", "=")
    name, _, days = text.partition("=")
    return name, (int(days) if days else None)


def folder_note(prefix: str, days: int) -> str:
    """What a new bucket's plan says first about a folder (landing/) with days of its own: its files are deleted."""
    return f"Files in the folder {prefix} are deleted {day_words(days)} after you add them."


def folder_spec(name: str, days: int | None) -> str:
    """A folder as the recipe writes it: name, or name=days with its own expiry."""
    return f"{name}={days}" if days is not None else name


def layout_folders(layout: str, settings: Settings) -> tuple[str, ...]:
    """The folders of one layout in the settings; refused, with the layouts there are, for a name that is none."""
    if layout not in settings.layouts:
        names = ", ".join(settings.layouts) or "none in the settings"
        raise PlanRefused({"layout": f"no layout called {layout!r}; layouts: {names}"})
    return tuple(settings.layouts[layout])


def _check_folders(folders: tuple[str, ...], retention: Any, settings: Settings) -> tuple[tuple[str, ...], str | None]:
    """The folders in their usual form, or a problem in plain words."""
    out: list[str] = []
    seen: dict[str, int | None] = {}
    for spec in folders:
        try:
            name, days = parse_folder(spec)
        except ValueError:
            return (), (f"{spec!r} is not a folder: use one to three lowercase names joined by /, "
                        "optionally =days, like landing or raw/sales=30")
        if len(name) > MAX_FOLDER_LEN:
            return (), f"folder {name!r} is longer than {MAX_FOLDER_LEN} characters"
        if name in seen:
            if seen[name] != days:
                said = " and ".join("no days of its own" if d is None else day_words(d) for d in (seen[name], days))
                return (), f"folder {name!r} is listed twice, with {said}; keep one of them"
            return (), f"folder {name!r} is listed twice"
        for other in seen:
            if name.startswith(other + "/") or other.startswith(name + "/"):
                outer, inner = sorted((name, other), key=len)
                return (), (f"folder {inner!r} is inside another folder on the list, {outer!r}, so the rules of both would "
                            "cover its files; list only one of them")
        if days is not None:
            top = retention if isinstance(retention, int) and not isinstance(retention, bool) else settings.max_retention_days
            top = settings.max_retention_days if top == NEVER else top
            if not settings.min_retention_days <= days <= top:
                # S3 keeps the shorter of two expiry rules, so a folder can only expire sooner than the bucket.
                return (), (f"folder {name!r} expires after {days} days; use {settings.min_retention_days} to "
                            f"{top} (no longer than the bucket's own retention)")
        seen[name] = days
        out.append(folder_spec(name, days))
    if len(" ".join(out)) > MAX_TAG_VALUE:
        return (), f"the folder list is too long to record in the {TAG_FOLDERS} tag ({MAX_TAG_VALUE} characters)"
    return tuple(out), None


def check_request(req: BucketRequest, settings: Settings, existing: bool = False) -> BucketRequest:
    """The request with its defaults filled in, or PlanRefused listing every problem.

    existing: the bucket is already there (change, adopt, check), so its region need not be one
    offered for new buckets today, only a real region name, and it may keep an owner or project
    that is no normal name (may_keep_name). A new pick is held to the rule by picked_name_problems.
    """
    problems: dict[str, str] = {}
    scope = req.scope or ("" if existing else "personal")   # a new bucket says nothing: it is the owner's own
    project = req.project if scope == "project" else ""
    short_name = req.short_name if scope == "personal" else ""
    for key, v in (("owner", req.owner), ("purpose", req.purpose), ("project", project or short_name)):
        if v in (None, ""):
            if key == "owner":
                problems[key] = "Please pick an Owner (who is responsible for this bucket)."
            elif key == "project" and scope == "project":
                problems[key] = "Please name the project, like crm (it starts the bucket's name)."
            continue
        keeps = existing and (key == "owner" or key == "project" and scope == "project")
        if not (may_keep_name(v) if keeps else is_normal_name(v)):
            problems[key] = SLUG_WORDS
    if scope not in ("", *SCOPES):
        problems["scope"] = "pick Project or Personal"
    description = NAMES.composed(NAMES.plain_spaces(req.description)) if isinstance(req.description, str) else req.description
    if not isinstance(description, str) or NAMES.length(description) > MAX_TAG_VALUE or not DESCRIPTION_RE.fullmatch(description):
        problems["description"] = (f"up to {MAX_TAG_VALUE} characters: letters, digits, spaces and . : / = + - @ _")
    else:
        description = " ".join(description.split())
    # A bucket that is there keeps the environment it has, also one taken off the one list since (asked.adopt checks a new pick).
    if not (existing and req.environment and TAG_LIST.rule(settings) is not None) and (why := TAG_LIST.problem(req.environment, settings)):
        problems["environment"] = why
    if req.sensitivity not in settings.sensitivities:
        problems["sensitivity"] = f"pick one of {', '.join(settings.sensitivities)}"
    days = req.retention_days
    if days == NEVER and (settings.never_delete or existing):
        pass
    elif days == NEVER:
        problems["retention_days"] = "the settings ask for a number of days (never_delete is off)"
    elif isinstance(days, bool) or not isinstance(days, int) or not (
            settings.min_retention_days <= days <= settings.max_retention_days):
        problems["retention_days"] = (f"a whole number from {settings.min_retention_days} "
                                      f"to {settings.max_retention_days}")
    region = req.region or settings.default_region
    if apart := PARTITIONS.region_refusal(region):      # AWS China, GovCloud and the like: said as that
        problems["region"] = apart
    elif not isinstance(region, str) or not REGION_RE.fullmatch(region):
        problems["region"] = "is not an AWS region name, like us-east-1"
    elif not existing and not settings.allows_region(region):
        offered = [r for r in settings.regions if r != "*"]
        problems["region"] = f"is not a region in service; pick {' or '.join(offered)}"
    folders, problem = _check_folders(tuple(req.folders or ()), days, settings)
    if problem:
        problems["folders"] = problem
    lock_days = req.lock_days
    if req.object_lock not in ("", *LOCK_MODES):
        problems["object_lock"] = f"pick {' or '.join(LOCK_MODES)}, or leave it out"
    elif not req.object_lock:
        if lock_days:
            problems["lock_days"] = "lock days go with object lock"
    elif isinstance(lock_days, bool) or not isinstance(lock_days, int) or lock_days < 0:
        problems["lock_days"] = "a whole number of days"
    elif isinstance(days, int) and not isinstance(days, bool):
        lock_days = lock_days or days
        if lock_days == NEVER:
            problems["lock_days"] = ("Files in this bucket are never deleted, so enter how many days each version stays locked, "
                                     "like 30.")
        elif lock_days > settings.max_retention_days and days == NEVER:
            problems["lock_days"] = f"a whole number of days, 1 to {settings.max_retention_days}"
        elif lock_days > days:
            # Lifecycle can only remove a version once its lock has run out; a longer lock would keep
            # objects past the bucket's own retention.
            problems["lock_days"] = (f"1 to {days} days (no longer than the bucket keeps objects): S3 can remove a version only "
                                     f"once its lock has run out, so a lock of {day_words(lock_days)} would keep files too long")
    for key, v in (("old_version_days", req.old_version_days), ("upload_days", req.upload_days)):
        if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= MAX_KEEP_DAYS:
            problems[key] = f"a whole number of days, 1 to {MAX_KEEP_DAYS} (0 or empty: the settings' default)"
    if problems:
        raise PlanRefused(problems)
    try:
        moves = storage.resolve(req.transitions, settings.transition_presets, days,
                                list(map(parse_folder, folders)), FOLDER_SPEC_RE)
    except ValueError as exc:
        raise PlanRefused({"transitions": str(exc)}) from exc
    return BucketRequest(req.owner, req.purpose, req.environment, req.sensitivity, days, region, folders, moves,
                         req.object_lock, lock_days if req.object_lock else 0, scope, project, description,
                         short_name, req.old_version_days, req.upload_days)


def name_pattern(settings: Settings, *, strict: bool = True) -> str:
    """The pattern new bucket names follow: the shared naming file's s3 pattern (the console's Settings > Naming),
    else this tool's own name_pattern. A broken naming file refuses plans in plain words (strict), while forms
    still draw with the tool's own pattern."""
    try:
        pattern = NAMING.load_naming(settings.naming_file or None, fallback={"s3": settings.name_pattern}).pattern("s3")
        if problem := pattern_hyphen_problem(pattern):
            # The shared rule allows hyphens anywhere between the parts; S3's names here never start or end with
            # one nor hold two in a row, so such a pattern could never make a name.
            raise NAMING.NamingError(f"the S3 bucket pattern {pattern} {problem}")
        return pattern
    except NAMING.NamingError as e:
        if not strict:
            return settings.name_pattern
        raise PlanRefused({"name": f"{e}; fix it on Settings > Naming, or type a name yourself"}) from e


def bucket_name(req: BucketRequest, settings: Settings, account_id: str = ACCOUNT_PLACEHOLDER,
                code: str = "") -> str:
    """The suggested name from the naming pattern (name_pattern). Raises PlanRefused when the pattern needs a value
    the request lacks."""
    pattern = settings.creation_pattern(name_pattern(settings))
    region = req.region or settings.default_region
    values = {"environment": req.environment, "owner": req.owner, "purpose": req.purpose, "account": account_id,
              "region": region, "region_short": region_short(region), "code": code or new_code(),
              "scope": req.scope_name, "project": req.project}
    for key in re.findall(r"{([a-z_]+)}", pattern):
        if not values.get(key):
            what = {"purpose": "a Purpose word (--purpose)", "project": "a project (--project)"}.get(key, key)
            raise PlanRefused({"name": f"the settings' name_pattern uses {{{key}}}: give {what}, or type a name "
                                       "yourself"})
    return pattern.format(**values)


def name_problem(name: str, account_known: bool) -> str | None:
    """Why S3 would refuse this name, or None. With the account unknown, it is measured at 12 digits."""
    real = name.replace(ACCOUNT_PLACEHOLDER, "0" * ACCOUNT_ID_LEN) if not account_known else name
    if len(real) > MAX_BUCKET_LEN:
        over = len(real) - MAX_BUCKET_LEN
        return (f"the bucket name would be {over} character{'s' if over != 1 else ''} over S3's "
                f"{MAX_BUCKET_LEN}-character limit; use a shorter project or owner name")
    if real.startswith(S3_RESERVED_PREFIXES) or real.endswith(S3_RESERVED_SUFFIXES):
        return "the bucket name starts or ends with text S3 keeps for itself"
    if len(real) < 3 or not re.fullmatch(r"[a-z0-9][a-z0-9-]*[a-z0-9]", real) or "--" in real:
        return "the bucket name must be lowercase letters, digits and single hyphens"
    return None


def chosen_name_problem(name: str) -> str | None:
    """Why S3 would refuse a name the person typed, or None (S3's general-purpose bucket rules)."""
    if not 3 <= len(name) <= MAX_BUCKET_LEN:
        return f"a bucket name is 3 to {MAX_BUCKET_LEN} characters"
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*[a-z0-9]", name):
        return "use lowercase letters, digits and hyphens, starting and ending with a letter or digit"
    if "--" in name:
        return "no two hyphens in a row"
    if name.startswith(S3_RESERVED_PREFIXES) or name.endswith(S3_RESERVED_SUFFIXES):
        return "the name starts or ends with text S3 keeps for itself"
    return None


def access_log_statement(name: str, account: str) -> dict[str, Any]:
    """Lets S3's log service write into the log bucket, for this account's buckets only."""
    return {
        "Sid": "S3ServerAccessLogs", "Effect": "Allow", "Principal": {"Service": "logging.s3.amazonaws.com"},
        "Action": "s3:PutObject", "Resource": f"arn:aws:s3:::{name}/*",
        "Condition": {"StringEquals": {"aws:SourceAccount": account}}}


def tls_only_policy(bucket: str) -> dict[str, Any]:
    """The policy every bucket starts with: no request without TLS, nor with a TLS older than 1.2."""
    resources = [f"arn:aws:s3:::{bucket}", f"arn:aws:s3:::{bucket}/*"]
    return {
        "Version": "2012-10-17",
        "Statement": [
            {"Sid": "DenyWithoutTLS", "Effect": "Deny", "Principal": "*", "Action": "s3:*",
             "Resource": resources, "Condition": {"Bool": {"aws:SecureTransport": "false"}}},
            {"Sid": "DenyTLSBelow12", "Effect": "Deny", "Principal": "*", "Action": "s3:*",
             "Resource": resources, "Condition": {"NumericLessThan": {"s3:TlsVersion": "1.2"}}},
        ],
    }


def tags_for(req: BucketRequest, settings: Settings) -> dict[str, str]:
    """All tags of a new bucket: the owner's and the settings' own, and those the check reads the request back from."""
    folders = {TAG_FOLDERS: " ".join(req.folders)} if req.folders else {}
    return {
        **folders,
        **({"TwTransitions": " ".join(req.transitions)} if req.transitions else {}),
        **({TAG_OBJECT_LOCK: f"{req.object_lock}={req.lock_days}"} if req.object_lock else {}),
        **({TAG_OLD_VERSIONS: str(req.old_version_days)} if req.old_version_days else {}),
        **({TAG_UPLOADS: str(req.upload_days)} if req.upload_days else {}),
        **{k: NAMES.composed(v) for k, v in settings.extra_tags.items()},
        TAG_OWNER: req.owner,
        **({TAG_PURPOSE: req.purpose} if req.purpose else {}),
        **({TAG_SCOPE: req.scope} if req.scope else {}),
        **({TAG_PROJECT: req.project} if req.project else {}),
        **({TAG_DESCRIPTION: req.description} if req.description else {}),
        TAG_ENVIRONMENT: req.environment,
        TAG_SENSITIVITY: req.sensitivity,
        TAG_RETENTION: str(kept_shown(req.retention_days)),
        TAG_MANAGED_BY: settings.managed_by,
    }


def tag_count_problem(own_tags: dict[str, str] | None, tags: dict[str, str]) -> str | None:
    """Why S3 would refuse a new bucket's whole tag set for its count, in plain words, or None. tags: own + tool."""
    own = len(own_tags or {})
    if len(tags) - own > 50:
        return ("S3 allows 50 tags on a bucket and the tool sets "
                f"{len(tags) - own} with the settings' extra_tags: take some out of extra_tags first")
    if len(tags) > 50:
        return (f"S3 allows 50 tags on a bucket; the tool sets {len(tags) - own}, "
                f"so keep {50 - len(tags) + own} of your own at most")
    return None


def new_tag_problem(own_tags: dict[str, str] | None, req: BucketRequest, settings: Settings,
                    kind: str = "general") -> str | None:
    """For a new bucket, why S3 would refuse its whole tag set for its count, in plain words, or None. Used before
    the signed-in account is looked up, so a bucket too full of tags is refused before any AWS call."""
    tags = {**(own_tags or {}), **tags_for(req, settings)}
    if kind != "express":
        from .network import TAG_NETWORK, default_rule
        if rule := default_rule(settings, req.sensitivity):
            tags[TAG_NETWORK] = rule.tag
    return tag_count_problem(own_tags, tags)


def _days_tag(value: str | None) -> int:
    """A kept-days tag's whole number of days; 0 (the settings' default) for none or below 1, as the Storage card
    reads it (-5 set by hand was read as -5, and change was refused)."""
    return max(0, int(value or 0))


def request_from_tags(tags: dict[str, str], region: str) -> BucketRequest | None:
    """The request a managed bucket was made from, read back from its tags; None if they are incomplete."""
    try:
        days = NEVER if tags[TAG_RETENTION] == NEVER_WORD else int(tags[TAG_RETENTION])
        folders = tuple(tags.get(TAG_FOLDERS, "").split())
        mode, _, lock = tags.get(TAG_OBJECT_LOCK, "").partition("=")
        return BucketRequest(owner=tags[TAG_OWNER], purpose=tags.get(TAG_PURPOSE, ""), environment=tags[TAG_ENVIRONMENT],
                             sensitivity=tags[TAG_SENSITIVITY], retention_days=days, region=region, folders=folders,
                             transitions=tuple(tags.get("TwTransitions", "").split()),
                             object_lock=mode, lock_days=int(lock) if mode else 0,
                             scope=tags.get(TAG_SCOPE, ""),
                             project=tags.get(TAG_PROJECT, "") if tags.get(TAG_SCOPE) == "project" else "",
                             description=tags.get(TAG_DESCRIPTION, ""),
                             old_version_days=_days_tag(tags.get(TAG_OLD_VERSIONS)),
                             upload_days=_days_tag(tags.get(TAG_UPLOADS)))
    except (KeyError, ValueError):
        return None


# ------------------------------------------------------------ tags people changed by hand

# The tag each request field is read back from, so a refusal of a hand-changed tag names the tag, not the settings.
TAG_OF_FIELD = {"owner": TAG_OWNER, "purpose": TAG_PURPOSE, "environment": TAG_ENVIRONMENT,
                "sensitivity": TAG_SENSITIVITY, "retention_days": TAG_RETENTION, "folders": TAG_FOLDERS,
                "transitions": "TwTransitions", "object_lock": TAG_OBJECT_LOCK, "lock_days": TAG_OBJECT_LOCK,
                "scope": TAG_SCOPE, "project": TAG_PROJECT, "description": TAG_DESCRIPTION,
                "old_version_days": TAG_OLD_VERSIONS, "upload_days": TAG_UPLOADS}
RECIPE_TAGS = (TAG_OWNER, TAG_ENVIRONMENT, TAG_SENSITIVITY, TAG_RETENTION)   # request_from_tags needs all four
RESERVED_RECIPE = (TAG_OWNER, TAG_PURPOSE, TAG_ENVIRONMENT, TAG_SENSITIVITY, TAG_RETENTION, TAG_FOLDERS, TAG_SCOPE,
                   TAG_PROJECT, TAG_DESCRIPTION)
EXACT_NAME = "tag names must match exactly, letter case too"
EXACT_VALUE = "tag values must match exactly, letter case too"


def loose(text: Any) -> str:
    """Text as a person would read it: no invisible characters, no spaces around, any letter case."""
    s = unicodedata.normalize("NFKC", text) if isinstance(text, str) else ""
    return "".join(c for c in s if unicodedata.category(c) != "Cf").strip().casefold()


def near_key(tags: dict[str, str], key: str) -> str | None:
    """Another tag whose name reads as key (other letter case, spaces or invisible characters), if any."""
    return next((k for k in sorted(tags) if k != key and loose(k) == loose(key)), None)


def _whole_number(value: Any) -> bool:
    try:
        int(value)
    except (TypeError, ValueError):
        return False
    return True


def tag_problems(tags: dict[str, str]) -> list[str]:
    """Why request_from_tags cannot read a bucket's recipe from its tags, one phrase per tag; empty when it can."""
    missing, wrong = [], []
    for key in RECIPE_TAGS:
        if key not in tags:
            missing.append(key)
    if missing:
        words = f"its {' and '.join(missing)} tag{'s are' if len(missing) > 1 else ' is'} missing"
        near = [(k, n) for k in missing if (n := near_key(tags, k))]
        if near:
            words += " (" + "; ".join(f"there is one named {n!r}" for _, n in near) + f": {EXACT_NAME})"
        wrong.append(words)
    if tags.get(TAG_RETENTION, NEVER_WORD) != NEVER_WORD and not _whole_number(tags[TAG_RETENTION]):
        wrong.append(f"its {TAG_RETENTION} tag is {tags[TAG_RETENTION]!r}, not a number of days or never")
    for key in (TAG_OLD_VERSIONS, TAG_UPLOADS):
        if tags.get(key) and not _whole_number(tags[key]):
            wrong.append(f"its {key} tag is {tags[key]!r}, not a number of days")
    mode, _, days = tags.get(TAG_OBJECT_LOCK, "").partition("=")
    if mode and not _whole_number(days):
        wrong.append(f"its {TAG_OBJECT_LOCK} tag is {tags[TAG_OBJECT_LOCK]!r}, not MODE=DAYS")
    return wrong


def _close_choice(value: str, choices: tuple[str, ...]) -> str | None:
    return next((c for c in choices if c != value and loose(c) == loose(value)), None)


def refused_tags(problems: dict[str, str], tags: dict[str, str], settings: Settings) -> str | None:
    """A refusal of a bucket's recipe in words about its tags, when every refused field is read from a tag the
    bucket carries: "its Environment tag is 'DEV', not one the settings take (...)". None otherwise (the
    refusal is about something else, such as a region or grant, and today's settings are named)."""
    choices = {"environment": TAG_LIST.environments(settings), "sensitivity": tuple(settings.sensitivities),
               "scope": ("project", "personal"), "object_lock": LOCK_MODES}
    if not problems or any(f not in TAG_OF_FIELD or TAG_OF_FIELD[f] not in tags for f in problems):
        return None
    # A value of a list the settings name (an environment, a sensitivity) refused for another reason, such as a
    # KMS key not set up for confidential: the settings, not the tag.
    if any(f in choices and tags[TAG_OF_FIELD[f]].partition("=")[0] in choices[f] for f in problems):
        return None
    parts = []
    for f, why in problems.items():
        tag = TAG_OF_FIELD[f]
        value, hint = tags[tag], ""
        if f == "object_lock":
            value = value.partition("=")[0]
        if (close := _close_choice(value, choices.get(f, ()))) is not None:
            hint = f"; {close!r} is, but {EXACT_VALUE}"
        value = tags[tag]
        parts.append(f"its {tag} tag is {value!r}, not one the settings take ({why}{hint})")
    return "; ".join(dict.fromkeys(parts))


def managed_by_drift(tags: dict[str, str], managed_by: str) -> str | None:
    """Why a bucket's ManagedBy tag, changed by hand, no longer says this tool although it still reads as this
    tool's name (other letter case, spaces or invisible characters, in its value or its name); None when it
    says this tool exactly, or names something else."""
    value = tags.get(TAG_MANAGED_BY)
    if value == managed_by:
        return None
    if value is not None:
        return f"its ManagedBy tag is {value!r}, not {managed_by!r} ({EXACT_VALUE})" if loose(value) == loose(managed_by) \
            else None
    key = near_key(tags, TAG_MANAGED_BY)
    if key is not None and loose(tags[key]) == loose(managed_by):
        return f"its ManagedBy tag is named {key!r} ({EXACT_NAME})"
    return None


def mark_drift(tags: dict[str, str], settings: Settings) -> str | None:
    """managed_by_drift for each mark of this tool, the new one and the one from before."""
    return next((why for mark in settings.marks if (why := managed_by_drift(tags, mark)) is not None), None)


def request_parts(tags: dict[str, str]) -> dict[str, Any]:
    """Each recipe field its tags still hold readably, one by one: what adopting a managed bucket again keeps
    from them where the person gives nothing. A tag missing under its own name is read from one named the same
    in another letter case ('environment' for Environment), the likeliest hand change."""
    tags = {**{k: tags[n] for k in RESERVED_RECIPE if k not in tags and (n := near_key(tags, k))}, **tags}
    out: dict[str, Any] = {}
    for f, tag in (("owner", TAG_OWNER), ("purpose", TAG_PURPOSE), ("environment", TAG_ENVIRONMENT),
                   ("sensitivity", TAG_SENSITIVITY), ("scope", TAG_SCOPE), ("description", TAG_DESCRIPTION)):
        if tags.get(tag):
            out[f] = tags[tag]
    if tags.get(TAG_SCOPE) == "project" and tags.get(TAG_PROJECT):
        out["project"] = tags[TAG_PROJECT]
    if tags.get(TAG_RETENTION) == NEVER_WORD:
        out["retention_days"] = NEVER
    elif _whole_number(tags.get(TAG_RETENTION)):
        out["retention_days"] = int(tags[TAG_RETENTION])
    if tags.get(TAG_FOLDERS):
        out["folders"] = tuple(tags[TAG_FOLDERS].split())
    if tags.get("TwTransitions"):
        out["transitions"] = tuple(tags["TwTransitions"].split())
    mode, _, days = tags.get(TAG_OBJECT_LOCK, "").partition("=")
    if mode and _whole_number(days):
        out["object_lock"], out["lock_days"] = mode, int(days)
    for f, tag in (("old_version_days", TAG_OLD_VERSIONS), ("upload_days", TAG_UPLOADS)):
        if tags.get(tag) and _whole_number(tags[tag]):
            out[f] = int(tags[tag])
    return out


def build_plan(req: BucketRequest, settings: Settings, account_id: str | None = None,
               name: str | None = None, chosen_name: str | None = None, code: str = "",
               own_tags: dict[str, str] | None = None, kind: str = "general", zone: str = "") -> Plan:
    """The exact calls for a new bucket. Raises PlanRefused if the request or name is not allowed.

    name: only for an existing bucket (change, adopt, check), whose name is kept as it is.
    chosen_name: a new bucket's name typed by the person; empty means the suggested one (name_pattern).
    code: the suggested name's 4 random characters (a form or --code keeps the one shown); empty: new ones.
    own_tags: a new bucket's tags of the person's own, already checked (tags.check); the tool's tags win.
    """
    if kind == "express" and settings.account_regional_names:
        # Directory names have their own zonal namespace.
        settings = replace(settings, account_regional_names=False)
    req = check_request(req, settings, existing=name is not None)
    account = account_id or ACCOUNT_PLACEHOLDER
    if account != ACCOUNT_PLACEHOLDER and not re.fullmatch(r"[0-9]{12}", account):
        raise PlanRefused({"account_id": "must be 12 digits"})
    region = req.region
    if code and not CODE_RE.fullmatch(code):
        raise PlanRefused({"code": "4 lowercase letters or digits"})
    chosen = (chosen_name or "").strip()
    if name is not None:
        suggested = name
    elif chosen:
        try:
            suggested = bucket_name(req, settings, account, code)
        except PlanRefused:
            suggested = ""   # the pattern needs a value this request leaves out; the typed name is used
    else:
        suggested = bucket_name(req, settings, account, code)
    if name is not None and chosen:
        raise PlanRefused({"name": "an existing bucket keeps its name"})
    bucket = name or chosen or suggested
    if kind not in ("general", "express") or (zone and kind != "express"):
        raise PlanRefused({"kind": "Choose express for a zone, or general without a zone."})
    regional = kind == "general" and name is None and settings.account_regional_names
    if regional and chosen:
        suffix = f"-{account}-{region}-an"
        if chosen.endswith("-an") and not chosen.endswith(suffix):
            raise PlanRefused({"name": "the regional suffix must match this account and region"})
        bucket = chosen if chosen.endswith(suffix) else chosen + suffix
    if name is None and not regional and bucket.endswith("-an"):
        raise PlanRefused({"name": "the -an suffix requires account regional names"})
    if name is None and chosen:
        problem = name_problem(bucket, account != ACCOUNT_PLACEHOLDER) if regional else chosen_name_problem(chosen)
        if problem:
            raise PlanRefused({"name": problem})
        if chosen in settings.reserved_names or bucket in settings.reserved_names:
            raise PlanRefused({"name": "that name is kept back in the settings; pick another"})
    elif name is None:
        problem = name_problem(bucket, account != ACCOUNT_PLACEHOLDER)
        if problem:
            raise PlanRefused({"name": problem})
        if bucket in settings.reserved_names:
            raise PlanRefused({"name": "that name is reserved in the settings; type another name"})

    notes: list[str] = []
    if regional:
        notes.append("Only this account can create this name in the selected region.")
    elif name is None and chosen and chosen != suggested:
        notes.append((f"Your own name; the suggested one was {suggested}. " if suggested else "Your own name. ")
                     + "Bucket names are shared by every AWS account: if someone else already has it, S3 refuses "
                       "it at the first step and nothing is made.")
    elif name is None and "{account}" not in settings.creation_pattern(name_pattern(settings, strict=False)):
        notes.append("The name ends in a random code so it is unlikely to be taken; bucket names are shared by "
                     "every AWS account, so if it is, S3 refuses it at the first step and nothing is made.")
    if account == ACCOUNT_PLACEHOLDER:
        notes.append("The account ID is filled in when the plan is applied.")

    if req.sensitivity in settings.kms_required:
        key = settings.kms_keys.get(region)
        if not key:
            # A KMS key works only in its own region. Never fall back to weaker encryption.
            # Plain words for the person; how to fix it is in the README ("Set up an AWS account").
            if settings.kms_everywhere:
                raise PlanRefused({"sensitivity": f"All buckets require KMS. Set up a key in {region} first."})
            raise PlanRefused({"sensitivity": f"{req.sensitivity.capitalize()} buckets need their own encryption key "
                                              f"in {region}, and none is set up there yet. Pick a lower sensitivity "
                                              f"for now, or set up the key first (a small monthly "
                                              f"cost). A weaker lock is never used instead."})
        if kind != "express" and account != ACCOUNT_PLACEHOLDER:
            # By its own ARN, never the alias: the alias goes with the stack, the key stays (region_keys.py). Express keeps
            # refusing an alias: its encryption asks for key permissions the role does not have.
            from .region_keys import arn_for
            key = arn_for(settings, region)
        encryption_rule: dict[str, Any] = {
            "ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "aws:kms", "KMSMasterKeyID": key},
            "BucketKeyEnabled": True}
        encryption_text = "Default encryption with the region's KMS key"
    else:
        encryption_rule = {"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}
        encryption_text = "Default encryption with S3-managed keys"

    # Every call after the first says which account must own the bucket, so a call can never
    # land on a bucket of the same name in someone else's account.
    owner = {"ExpectedBucketOwner": account}
    create: dict[str, Any] = {"Bucket": bucket, "ObjectOwnership": "BucketOwnerEnforced"}
    if regional:
        create["BucketNamespace"] = "account-regional"
    if region != NO_LOCATION_CONSTRAINT:
        create["CreateBucketConfiguration"] = {"LocationConstraint": region}
    if req.object_lock:
        # Object lock can only be switched on when a bucket is made, and never off again.
        create["ObjectLockEnabledForBucket"] = True
        notes.extend(lock_notes(req.object_lock, req.lock_days))
    o = req.old_version_days or settings.old_version_days
    if req.object_lock and req.lock_days > o:
        # Lifecycle cannot remove a locked version: the old-versions rule waits for the lock.
        notes.append(f"Earlier versions are kept {day_words(req.lock_days)}, not {day_words(o)}: lifecycle cannot remove "
                     f"a version while it is locked, so it goes once its lock runs out.")
    u = req.upload_days or settings.unfinished_upload_days
    tags = {**(own_tags or {}), **tags_for(req, settings)}
    bucket_policy = tls_only_policy(bucket)
    if name is None:
        # Network-only: a new bucket of a sensitivity named in network_default is reachable only from those endpoints or VPCs.
        from .network import TAG_NETWORK, default_rule, statement as network_statement
        if rule := default_rule(settings, req.sensitivity):
            if kind == "express":
                raise PlanRefused({"sensitivity": "This sensitivity requires network-only access. Choose a general bucket."})
            tags[TAG_NETWORK] = rule.tag
            bucket_policy["Statement"].append(network_statement(bucket, rule, account, settings))
            notes.append(f"Network: {req.sensitivity} buckets are reachable {rule.words} (setting network_default). "
                         "From anywhere else, the AWS console, share links and people's own sign-ins are refused; "
                         "the tool's, backup and replication roles are not. Undo with tw-s3 network NAME any.")
    if problem := tag_count_problem(own_tags, tags):
        raise PlanRefused({"tags": problem})
    if own_tags:
        notes.append("Your own tags: " + ", ".join(f"{k} = {v}" if v else f"{k} (no value)"
                                                   for k, v in own_tags.items()) + ".")
    folder_rules: list[dict[str, Any]] = []
    for spec in req.folders:
        fname, fdays = parse_folder(spec)
        if fdays is not None:
            folder_rules.append({"ID": f"expire-folder:{fname}/", "Status": "Enabled", "Filter": {"Prefix": f"{fname}/"},
                                 "Expiration": {"Days": fdays}})
    if name is None:    # first among the notes: the calls' own line says "kept until deleted" and only names the days
        notes[:0] = [folder_note(r["Filter"]["Prefix"], r["Expiration"]["Days"]) for r in folder_rules]
    folder_text = ""
    if req.folders:
        shown = ", ".join(f"{parse_folder(s)[0]}/" + (f" ({parse_folder(s)[1]} days)" if parse_folder(s)[1] else "")
                          for s in req.folders)
        folder_text = f"; folders {shown}"
        notes.append("Folders are prefixes, recorded in the Folders tag; no placeholder objects are written, "
                     "so a folder shows in the S3 console once the first file lands in it.")
    if name is None and req.transitions:
        notes.append("Storage: " + "; ".join(storage.describe_spec(s) for s in req.transitions) +
                     ". Lifecycle moves objects about once a day. Change it on the bucket's Storage card.")
        notes.extend(storage_notes(req, settings))

    calls = [
        Call("CreateBucket", create, f"Create the bucket in {region}"),
        Call("PutPublicAccessBlock", {
            "Bucket": bucket, **owner,
            "PublicAccessBlockConfiguration": {
                "BlockPublicAcls": True, "IgnorePublicAcls": True,
                "BlockPublicPolicy": True, "RestrictPublicBuckets": True}},
             "Block all public access"),
        Call("PutBucketOwnershipControls", {
            "Bucket": bucket, **owner,
            "OwnershipControls": {"Rules": [{"ObjectOwnership": "BucketOwnerEnforced"}]}},
             "Switch ACLs off (bucket owner enforced)"),
        Call("PutBucketEncryption", {
            "Bucket": bucket, **owner, "ServerSideEncryptionConfiguration": {"Rules": [encryption_rule]}},
             encryption_text),
        Call("PutBucketVersioning", {
            "Bucket": bucket, **owner, "VersioningConfiguration": {"Status": "Enabled"}},
             "Switch versioning on"),
        Call("PutBucketLifecycleConfiguration", {
            "Bucket": bucket, **owner,
            "LifecycleConfiguration": {"Rules": [
                *([] if req.retention_days == NEVER else [
                    {"ID": "expire-objects", "Status": "Enabled", "Filter": {"Prefix": ""},
                     "Expiration": {"Days": req.retention_days}}]),
                {"ID": "expire-old-versions", "Status": "Enabled", "Filter": {"Prefix": ""},
                 "NoncurrentVersionExpiration": {"NoncurrentDays": o},
                 "Expiration": {"ExpiredObjectDeleteMarker": True}},
                {"ID": "abort-unfinished-uploads", "Status": "Enabled", "Filter": {"Prefix": ""},
                 "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": u}},
                *folder_rules,
                *storage.rules(req.transitions),
            ]}},
             ("Objects are kept until deleted" if req.retention_days == NEVER else
              f"Objects expire after {day_words(req.retention_days)}") + f"; earlier versions after {day_words(o)}; "
             f"unfinished uploads after {day_words(u)}" + folder_text +
             "".join(f"; {storage.describe_spec(s)}" for s in req.transitions)),
        Call("PutBucketPolicy", {
            "Bucket": bucket, **owner, "Policy": json.dumps(bucket_policy, separators=(",", ":"))},
             "Refuse connections without TLS 1.2 or newer" + (", and requests from other networks"
                                                             if len(bucket_policy["Statement"]) > 2 else "")),
        Call("PutBucketTagging", {
            "Bucket": bucket, **owner,
            "Tagging": {"TagSet": [{"Key": k, "Value": v} for k, v in tags.items()]}},
             "Set the tags (ManagedBy marks it as managed by this tool)"),
    ]
    if kind == "express":
        from .express import create
        made = create(req, settings, account, bucket, zone, tags, encryption_rule,
                      calls[5].parameters["LifecycleConfiguration"]["Rules"])
        first = () if name else [folder_note(r["Filter"]["Prefix"], r["Expiration"]["Days"]) for r in folder_rules]
        return replace(made, notes=(*first, *made.notes))
    lock = None
    if req.object_lock:
        lock = {"mode": req.object_lock.upper(), "days": req.lock_days}
        calls.append(Call("PutObjectLockConfiguration", {
            "Bucket": bucket, **owner, "ObjectLockConfiguration": {
                "ObjectLockEnabled": "Enabled",
                "Rule": {"DefaultRetention": {"Mode": lock["mode"], "Days": req.lock_days}}}},
            f"Object lock, {req.object_lock} mode: each new object version is locked for {day_words(req.lock_days)}"))
    log_bucket = settings.access_log_buckets.get(region)
    logging = None
    if log_bucket:
        logging = {"bucket": log_bucket, "prefix": f"s3/{bucket}/"}
        calls.append(Call("PutBucketLogging", {
            "Bucket": bucket, **owner,
            "BucketLoggingStatus": {"LoggingEnabled": {"TargetBucket": log_bucket, "TargetPrefix": logging["prefix"]}}},
            f"Send access logs to {log_bucket}"))
    else:
        notes.append(f"Access logging is left out: the settings name no access-log bucket in {region}.")

    default = encryption_rule["ApplyServerSideEncryptionByDefault"]
    expected = {
        "public_access_block": calls[1].parameters["PublicAccessBlockConfiguration"],
        "object_ownership": "BucketOwnerEnforced",
        "encryption": {"algorithm": default["SSEAlgorithm"], "kms_key": default.get("KMSMasterKeyID")},
        # A KMS bucket's S3 Bucket Key (fewer KMS requests, so a lower KMS bill): compared by check and put back by
        # fix like the rest.
        **({"bucket_key": True} if encryption_rule.get("BucketKeyEnabled") else {}),
        "versioning": "Enabled",
        "lifecycle": lifecycle_summary(calls[5].parameters["LifecycleConfiguration"]["Rules"]),
        "policy": bucket_policy,
        "tags": tags,
        "logging": logging,
        **({"object_lock": lock} if lock else {}),
    }
    return Plan(bucket=bucket, region=region, account_id=account, request=req.to_dict(), calls=tuple(calls),
                expected=expected, notes=tuple(notes))


def storage_notes(req: BucketRequest, settings: Settings) -> list[str]:
    """The catches of the request's storage class moves (the Storage card and plans), each said once."""
    o = req.old_version_days or settings.old_version_days
    expiries = [parse_folder(f) for f in req.folders]
    out: list[str] = []
    lock = req.lock_days if req.object_lock else 0
    for spec in req.transitions:
        folder, steps = storage.split(spec)
        # Every folder rule over this folder expires its objects; S3 removes them at the earliest.
        expiry = min((d for n, d in expiries if d and (folder + "/").startswith(n + "/")), default=None)
        for line in storage.catches(spec, req.retention_days, expiry, o, lock):
            if line not in out:
                out.append(line)
        # The moves of the whole bucket, or of a folder, reach a folder inside it with its own, shorter expiry
        # too: objects there are removed sooner after a move, so S3's minimum days can bite there and not in the
        # rest (a folder's moves over raw/sales=45 said nothing).
        for name, days in expiries:
            if name != folder and (not folder or name.startswith(folder + "/")):
                # Only the steps files there live to see: expiring between two steps, they were billed for the first
                # one's minimum days and nothing said so.
                chain = storage.chain_text([s for s in steps if days and s[1] < days])
                if chain:
                    for line in storage.catches(f"{name}={chain}", req.retention_days, days, o, lock):
                        if line not in out:
                            out.append(line)
    return out


LEGAL_HOLD = ("A file version may also have a legal hold, which someone sets by hand: it has no end date and keeps the version "
              "until it is removed, whatever the mode")


def who_lifts(mode: Any) -> str:
    """Who can get past a lock that has not run out, the difference between S3's two modes."""
    if str(mode).lower() == "compliance":
        return "no one can delete it or shorten its lock before that, not even the account's root user"
    return "before that, only someone with the special permission s3:BypassGovernanceRetention can delete it"


def lock_for_good(mode: Any, days: int | None) -> list[str]:
    """What an apply that set a default lock leaves behind and no undo takes back, for its undo note."""
    long = f"for {day_words(days)}" if days else "until its lock runs out"
    return [f"What cannot be undone: every file version written with this default lock on is locked {long}, in "
            f"{str(mode).lower()} mode: {who_lifts(mode)}. The bucket can be deleted only when its last locked version "
            f"is gone. {LEGAL_HOLD}."]


def lock_notes(mode: str, days: int) -> list[str]:
    """What object lock means, in plain words, for the plan's notes."""
    common = (f"Object lock stays on this bucket for good (S3 cannot switch it off). Each new object version is "
              f"locked for {day_words(days)} after it is written; storage for locked versions is billed until the lock "
              f"runs out and lifecycle can remove them. The bucket can be deleted only once it is empty, so not "
              f"before the last lock runs out. {LEGAL_HOLD}.")
    if mode == "compliance":
        return [f"COMPLIANCE MODE CANNOT BE UNDONE. For {day_words(days)} after an object version is written, no one can "
                "delete or overwrite it or shorten its lock: not you, not an admin, not the account's root user. "
                "Apply needs the bucket name typed back.", common]
    return ["Governance mode: no one can delete or overwrite a locked object version unless they hold the special "
            "bypass permission (s3:BypassGovernanceRetention), which this tool's role never has.", common]


def _rule_filter(rule: dict[str, Any]) -> dict[str, Any]:
    """The parts of a rule's filter beyond one folder (tags, sizes, or several joined by And), {} for none. Only rules
    made by hand have them; without this a changed tag or folder inside And read as no change."""
    f = rule.get("Filter") or {}
    both = f.get("And") or {}
    tags = [*(both.get("Tags") or ()), *([f["Tag"]] if f.get("Tag") else ())]
    parts = {"tags": {t["Key"]: t.get("Value", "") for t in tags},
             "larger_than": both.get("ObjectSizeGreaterThan", f.get("ObjectSizeGreaterThan")),
             "smaller_than": both.get("ObjectSizeLessThan", f.get("ObjectSizeLessThan"))}
    parts = {k: v for k, v in parts.items() if v not in (None, {})}
    prefix = both.get("Prefix", f.get("Prefix")) or ""
    return {"prefix": prefix, **parts} if parts or both else {}


def _steps(moves: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Storage moves as JSON can hold them: a move on a date comes back from AWS as a datetime."""
    return [{**m, "Date": str(m["Date"])} if m.get("Date") else m for m in moves]


def lifecycle_summary(rules: list[dict[str, Any]]) -> dict[str, Any]:
    """The lifecycle rules that matter, by rule name, without the fields AWS adds on its own."""
    out: dict[str, Any] = {}
    for r in rules:
        out[str(r.get("ID"))] = {
            **({"transitions": _steps(r["Transitions"])} if r.get("Transitions") else {}),
            "status": r.get("Status"),
            # A rule for the whole bucket can come back as Filter {} or {"Prefix": ""}; both mean every object.
            "prefix": "" if r.get("Filter") == {} else (r.get("Filter") or {}).get("Prefix", r.get("Prefix")),
            "expire_days": r.get("Expiration", {}).get("Days"),
            # False is the same as leaving it out: kept apart, it would be a difference that fix can never clear.
            "remove_delete_markers": r.get("Expiration", {}).get("ExpiredObjectDeleteMarker") or None,
            "old_version_days": r.get("NoncurrentVersionExpiration", {}).get("NoncurrentDays"),
            "unfinished_upload_days": r.get("AbortIncompleteMultipartUpload", {}).get("DaysAfterInitiation"),
            # Fields the recipe never sets: shown only when a rule has them, so one added by hand is a difference.
            **({"old_version_moves": r["NoncurrentVersionTransitions"]} if r.get("NoncurrentVersionTransitions") else {}),
            **({"newer_versions_kept": r["NoncurrentVersionExpiration"]["NewerNoncurrentVersions"]}
               if (r.get("NoncurrentVersionExpiration") or {}).get("NewerNoncurrentVersions") else {}),
            **({"expire_date": str(r["Expiration"]["Date"])} if (r.get("Expiration") or {}).get("Date") else {}),
            **({"filter": only} if (only := _rule_filter(r)) else {}),
        }
    return out


# ------------------------------------------------------------ emptying

def empty_rules() -> list[dict[str, Any]]:
    """The lifecycle rules that have S3 remove everything: current objects after a day (each leaves a delete
    marker), old versions a day after they stop being current, unfinished uploads after a day, then the
    delete markers left with nothing behind them. S3 does not allow Days and ExpiredObjectDeleteMarker in one
    rule, hence two."""
    return [
        {"ID": EMPTY_RULE_ID, "Status": "Enabled", "Filter": {"Prefix": ""},
         "Expiration": {"Days": 1}, "NoncurrentVersionExpiration": {"NoncurrentDays": 1},
         "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 1}},
        {"ID": EMPTY_MARKERS_RULE_ID, "Status": "Enabled", "Filter": {"Prefix": ""},
         "Expiration": {"ExpiredObjectDeleteMarker": True}},
    ]


def emptying(plan: Plan, since: str) -> Plan:
    """A bucket's full recipe while it is being emptied: the lifecycle is only the empty rules, and the
    TwEmptying tag says since when. Check, fix and change use it, so the nightly check never puts the
    recipe's lifecycle back on a bucket S3 is emptying."""
    rules = empty_rules()
    tags = {**plan.expected["tags"], TAG_EMPTYING: since}
    calls = []
    for call in plan.calls:
        if call.operation == "PutBucketLifecycleConfiguration":
            call = Call(call.operation, {**call.parameters, "LifecycleConfiguration": {"Rules": rules}},
                        "Have S3 remove every object, earlier version, delete marker and unfinished upload "
                        "(lifecycle, about once a day)")
        elif call.operation == "PutBucketTagging":
            call = Call(call.operation, {**call.parameters, "Tagging": {
                "TagSet": [{"Key": k, "Value": v} for k, v in tags.items()]}}, call.purpose)
        calls.append(call)
    return replace(plan, calls=tuple(calls),
                   expected={**plan.expected, "lifecycle": lifecycle_summary(rules), "tags": tags})


def empties(plan: Plan) -> bool:
    """The plan sets the expire-everything rule."""
    return any(r.get("ID") == EMPTY_RULE_ID for c in plan.calls if c.operation == "PutBucketLifecycleConfiguration"
               for r in c.parameters["LifecycleConfiguration"]["Rules"])
