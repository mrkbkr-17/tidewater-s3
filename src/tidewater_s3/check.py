"""Check: read every managed bucket and list where it differs from the recipe.

The tags are the record: a bucket is managed when its ManagedBy tag carries this
tool's value (Settings.marks). Its other tags say what it was made from, so the
expected settings are rebuilt from them with today's settings. Check only reads: it
never changes, fixes or deletes anything, and never reads objects.

With every (S3 connected at View), the account's other buckets are read too and marked "theirs": what is true of any
bucket (its key, its copies, who gets in) is looked at, and nothing is compared with the recipe, which is not theirs.

With fix_plans, each bucket that differs also gets the plan that would put it back
(the same plan "tw-s3 apply" takes). Check never applies it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Iterator

from . import express
from . import mark as MARK
from . import trouble as TR
from .change import plan_fix, region_in
from . import access_points as AP
from . import acl as ACL
from . import cors as CORS
from . import denies as DENY
from . import door as DOOR
from . import exposure as EXPOSURE
from . import inventory_health as REPORTS
from . import key_health as KEYS
from . import offered as OFFERED
from . import policy_size as SIZE
from . import public_why as WHY
from . import region_keys as RK
from . import replication_health as COPIES
from . import unmanaged as OTHERS
from . import as_found as AS_FOUND
from .grants import OLD_KEY, TAG_ACCESS_POINTS, grants, key_diffs, with_grants
from .limits import TAG_SIZE_LIMIT, parse_limit
from .next_days import with_limits
from .plan import Plan
from .recipe import (is_normal_name, kept_shown, may_keep_name, TAG_DESCRIPTION, TAG_EMPTYING, TAG_ENVIRONMENT, TAG_MANAGED_BY, TAG_OWNER,
                     PlanRefused, build_plan, emptying, loose, mark_drift, refused_tags,
                     request_from_tags, tag_problems)
from .region_off import is_off, reached
from .settings import Settings
from .state import plural
from .systemtags import own, read_set
from .tags import hidden_tag
from .verify import describe, differences, error_code

NOT_OURS = ("NoSuchTagSet", "AccessDenied", "NoSuchBucket", "PermanentRedirect", "AllAccessDisabled")

# A sign-in that has run out or is missing (AWS's codes, or botocore's exception names): every call after it
# fails the same way, in every region, so the check stops instead of listing each bucket as "could not check".
# A code one region alone may answer (an opt-in region turned
# off: InvalidToken, InvalidClientTokenId) or no network to one region's address is not on this list: those stay
# per-bucket errors and the other buckets are read.
SIGNED_OUT_CODES = frozenset((
    "ExpiredToken", "ExpiredTokenException", "TokenRefreshRequired", "TokenRetrievalError", "UnauthorizedSSOTokenError", "SSOTokenLoadError",
    "SSOError", "NoCredentialsError", "PartialCredentialsError", "RefreshWithMFAUnsupportedError",
    "CredentialRetrievalError", "RoleSwitchFailed", DOOR.CODE, DOOR.OFF_CODE, DOOR.NOT_CONNECTED_CODE))


class CheckStopped(Exception):
    """The sign-in ran out part-way through the check: nothing after it could be read. looked: buckets looked at
    before it (managed, not managed or not readable); listed: buckets in the account's list."""

    def __init__(self, words: str, looked: int, listed: int) -> None:
        super().__init__(words)
        self.words, self.looked, self.listed = words, looked, listed

    def record(self) -> str:
        """What the check's record keeps (the Now line shows it after "The last check could not run: ")."""
        return f"it stopped after {self.looked} of {plural(self.listed, 'bucket')}. {self.words}"


def signed_out(e: BaseException) -> str | None:
    """Plain words when e is a sign-in that has run out or is missing; None for anything else."""
    names = {error_code(e), *(k.__name__ for k in type(e).__mro__)}
    if not names & SIGNED_OUT_CODES:
        return None
    from tidewater_toolkit.aws import SIGNED_OUT

    from .trouble import sign_in_trouble
    return sign_in_trouble(e) or SIGNED_OUT


@dataclass
class CheckResult:
    """What one check found, bucket by bucket, with those it could not read."""
    buckets: list[dict[str, Any]] = field(default_factory=list)
    skipped: int = 0
    errors: list[dict[str, Any]] = field(default_factory=list)
    plans: dict[str, Plan] = field(default_factory=dict)  # bucket -> fix plan, with fix_plans
    # Buckets whose tags this role was refused (counted in skipped, as another team's bucket is): a bucket the
    # kept check had as managed stays listed as not read (state.carry_unchecked), not dropped.
    refused: list[dict[str, Any]] = field(default_factory=list)
    # What is known of each bucket this tool does not manage (unmanaged.py), for the page that offers them.
    unmanaged: list[dict[str, Any]] = field(default_factory=list)
    # Their tags, as this check read them anyway: kept apart, for the search of the page that offers them (state.other_tags).
    other_tags: dict[str, dict[str, str]] = field(default_factory=dict)
    every: bool = False     # the buckets hold the whole account's, not only the managed ones

    @property
    def clean(self) -> bool:
        """Every bucket was read and is as it should be."""
        return not self.errors and all(b["status"] == "ok" for b in self.buckets)

    def to_dict(self) -> dict[str, Any]:
        """The result as --json prints it and the service keeps it."""
        counts: dict[str, int] = {}
        for b in self.buckets:
            counts[b["status"]] = counts.get(b["status"], 0) + 1
        return {"clean": self.clean, "managed": len(self.buckets), "counts": counts,
                "unmanaged_skipped": self.skipped, "unmanaged": self.unmanaged, "buckets": self.buckets,
                "errors": self.errors,
                **({"every": True} if self.every else {}),
                **({"refused": self.refused} if self.refused else {})}


LIST_PAGE = 1000   # buckets a ListBuckets page asks for


def list_buckets(client: Any, *, page_size: int = LIST_PAGE) -> list[dict[str, str]]:
    """Every bucket in the account with its region and the day it was made (when S3 says them).

    Always asked in pages: S3 names each bucket's region only when the request has a parameter (without one the
    check asked GetBucketLocation for every bucket), and refuses a request without pages in an account whose bucket
    quota is above 10,000. There is no limit: a list cut short would read as
    buckets that are gone. A page given twice stops it, or it would never end."""
    return [{"name": b["Name"], "region": b.get("BucketRegion", ""),
             **({"created": made} if (made := OTHERS.day(b.get("CreationDate"))) else {})} for b in bucket_pages(client, page_size=page_size)]


def bucket_pages(client: Any, *, page_size: int = LIST_PAGE) -> Iterator[dict[str, Any]]:
    """Every bucket as S3 lists it, page after page."""
    token: str | None = None
    seen: set[str] = set()
    while True:
        answer = client.list_buckets(MaxBuckets=page_size, **({"ContinuationToken": token} if token else {}))
        yield from answer.get("Buckets", [])
        token = answer.get("ContinuationToken")
        if not token:
            return
        if token in seen:
            raise PlanRefused({"buckets": ("S3 sent the same part of the bucket list twice, so the list is not complete."
                                           " Try again.")})
        seen.add(token)


def check(client_for: Callable[[str], Any], account_id: str, settings: Settings,
          regions: tuple[str, ...] | None = None, fix_plans: bool = False, kms_for=None,
          control_for: Callable[[str], Any] | None = None, scan_for=None,
          copies_for: Callable[[str, str], Any] | None = None, reports: REPORTS.Checker | None = None,
          every: bool = False) -> CheckResult:
    """client_for(region) gives an S3 client in that region; listing uses the default region's. control_for(region),
    when given, an S3 Control client for access points and regional directory bucket tags. copies_for(service, region),
    when given, the clients that look at what keeps S3 from copying a bucket with replication (replication_health.py).
    reports, when given, looks at whether this tool's inventory reports arrive and can be read (inventory_health.py)."""
    settings = RK.able(settings, kms_for)
    scans = {}
    if not OFFERED.scans(settings):     # the setup file's role may not ask GuardDuty: a refusal would hide the bucket
        scan_for = None
    result = CheckResult(every=every)
    key_lists: dict[str, _KeyLists] = {}   # region -> its key's grants, listed once
    points: dict[str, Any] = {}   # region -> its access points (read once), or the error code
    account_block: dict[str, Any] = {}   # "off": the account's own Block Public Access, once it was asked for
    off: dict[str, str] = {}      # opt-in regions that are off -> AWS's code: asked once, not for every bucket there
    keys = KEYS.Keys(kms_for, account_id, signed_out) if kms_for is not None else None
    home = client_for(settings.default_region)
    listed = list_buckets(home)
    for entry in listed:
        name, region, made = entry["name"], entry["region"], entry.get("created")
        try:
            if not region:
                region = region_in(home.get_bucket_location(Bucket=name, ExpectedBucketOwner=account_id))
            if regions and region not in regions:
                continue
            if region in off:
                result.errors.append({"bucket": name, "region": region, "error": off[region]})
                result.unmanaged.append(OTHERS.row(name, region, made, OTHERS.REGION_OFF))
                continue
            client = client_for(region)
            try:
                tags = own(read_set(   # AWS's own aws: tags left out (systemtags.py)
                    client.get_bucket_tagging(Bucket=name, ExpectedBucketOwner=account_id).get("TagSet")))
            except Exception as e:
                if every and error_code(e) == "NoSuchTagSet":
                    tags = {}
                elif every and error_code(e) == "NoSuchBucket":     # deleted since it was listed
                    continue
                elif not every and error_code(e) in NOT_OURS:
                    result.skipped += 1
                    if error_code(e) != "NoSuchBucket":     # deleted since it was listed
                        result.unmanaged.append(OTHERS.row(name, region, made, OTHERS.NONE if error_code(e) == "NoSuchTagSet"
                                                           else OTHERS.REFUSED))
                    if error_code(e) in ("AccessDenied", "AllAccessDisabled"):
                        result.refused.append(TR.row_support({"bucket": name, "region": region, "error": error_code(e)}, e))
                    continue
                else:       # with every, a refusal too: the bucket is listed as not read
                    raise
            theirs = tags.get(TAG_MANAGED_BY) not in settings.marks
            if theirs and not every:
                if (why := mark_drift(tags, settings)) is not None:
                    # Changed by hand to read the same but not exactly: named, not skipped as not ours (it
                    # dropped out of the check without a word).
                    result.buckets.append({
                        "bucket": name, "region": region, **search_fields(tags), "status": "unreadable",
                        "message": f"This tool no longer counts it as its own: {why}. Adopt it again to repair "
                                   f"it (tw-s3 adopt {name}).", "differences": []})
                    continue
                result.skipped += 1
                result.unmanaged.append(OTHERS.by_tags(name, region, made, tags))
                result.other_tags[name] = tags
                continue
            if theirs:
                try:
                    entry, found = _theirs(client, name, region, tags, account_id)
                except Exception as e:
                    if error_code(e) == "NoSuchBucket":
                        continue
                    raise
            else:
                entry, found = _one(client, name, region, tags, account_id, settings, kms_for, keys, key_lists)
            if scan_for and found is not None and not theirs:
                from .malware import check_scan, check_unrecorded
                if "TwScan" in tags:
                    check_scan(entry, tags, account_id, settings, scans, scan_for, found["policy"])
                else:   # a plan of ours with no record: a scan change that stopped half-way
                    check_unrecorded(entry, settings, scans, scan_for, signed_out)
            settings_off = [d["setting"] for d in entry["differences"] if d["setting"] != OLD_KEY]    # Remove mends that one
            if fix_plans and not theirs and AS_FOUND.TAG not in tags and entry["status"] == "differs" and found is not None and settings_off and not any(
                    x in ("KMS grants", "Key policy", "Malware scanning") for x in settings_off):
                try:
                    plan = plan_fix(client, account_id, settings, name, region, found=found)
                except Exception as e:  # the differences still stand; only the repair plan is missing
                    if (words := signed_out(e)) is not None:
                        raise CheckStopped(words, len(result.buckets) + result.skipped + len(result.errors),
                                           len(listed)) from e
                    entry["fix_plan_error"] = str(e) if isinstance(e, PlanRefused) else TR.why(e)
                else:
                    if keys is not None:
                        plan = KEYS.with_note(plan, keys.look(plan.expected.get("encryption"), region))
                    plan = DENY.note_plan(plan, settings, lambda: client, kms_for)
                    plan = with_limits(plan, settings.state_dir, datetime.now(timezone.utc).date())
                    result.plans[name] = plan
                    entry["fix_plan"] = plan.shown()
            if control_for is not None and found is not None:
                _account_block(entry, control_for, account_block, account_id, region)
            if control_for is not None and found is not None:   # after the repair plan: it cannot mend a point
                _access_points(entry, control_for, points, account_id, region, name, settings, tags)
            if keys is not None and found is not None:   # last: no repair plan mends a key
                KEYS.add_to_entry(entry, keys.look(found.get("encryption"), region),
                                  RK.named_as(settings, region, (found.get("encryption") or {}).get("kms_key")))
            if copies_for is not None and found is not None:   # no repair plan of this bucket mends its copies either
                COPIES.check_entry(entry, copies_for, client, name, region, account_id, settings.replication_role_name,
                                   found, signed_out, off, COPIES.aliases(settings))
            if reports is not None and found is not None:   # nor does one bring a report that did not come
                REPORTS.check_entry(entry, reports, client, name, region, account_id,
                                    settings.access_log_buckets.get(region), settings.inventory_prefix, signed_out)
            if found is not None:
                _cors(entry, client, name, account_id, settings)
                _policy_size(entry, found, tags)
            result.buckets.append(entry)
        except CheckStopped:
            raise
        except Exception as e:
            words = signed_out(e)
            if words:
                raise CheckStopped(words, len(result.buckets) + result.skipped + len(result.errors), len(listed)) from e
            code = error_code(e)
            if is_off(code, reached(e) or region):
                region = region or reached(e)       # finding the bucket can itself end in the region that is off
                off[region] = code
                result.unmanaged.append(OTHERS.row(name, region, made, OTHERS.REGION_OFF))
            # With the AWS answer's request ID and time, for a support case.
            result.errors.append(TR.row_support({"bucket": name, "region": region, "error": code}, e))
    if control_for:
        for region in express.regions_of(settings, regions):
            if region in off:       # said already, with its buckets
                continue
            try:
                client = client_for(region)
                directory = list(express.names(client))
            except Exception as exc:
                if words := signed_out(exc):
                    raise CheckStopped(words, len(listed), len(listed)) from exc
                result.errors.append(TR.row_support({"bucket": "Directory buckets", "region": region,
                                                     "error": error_code(exc)}, exc))
                continue
            for index, name in enumerate(directory):
                try:
                    item = express.check_one(client, control_for(region), name, region, account_id, settings, keys, every)
                    if item is None:
                        result.skipped += 1
                    else:
                        result.buckets.append(item)
                except Exception as exc:
                    if words := signed_out(exc):
                        raise CheckStopped(words, len(listed) + index, len(listed) + len(directory)) from exc
                    result.errors.append(TR.row_support({"bucket": name, "region": region, "error": error_code(exc)}, exc))
        result.buckets.sort(key=lambda entry: entry["bucket"])
    return result


class _KeyLists:
    """A key's grants, listed once for the whole check: most buckets have nobody given access and share one key, and a
    list for each of them would grow with the number of buckets. A refusal is kept as well."""

    def __init__(self, kms: Any) -> None:
        self.kms, self.seen = kms, {}

    def _once(self, method: str, args: dict[str, Any]) -> Any:
        key = (method, tuple(sorted(args.items())))
        if key not in self.seen:
            try:
                self.seen[key] = (getattr(self.kms, method)(**args), None)
            except Exception as e:  # noqa: BLE001 - raised below, for each bucket that asks
                self.seen[key] = (None, e)
        answer, error = self.seen[key]
        if error is not None:
            raise error
        return answer

    def describe_key(self, **args: Any) -> Any:
        return self._once("describe_key", args)

    def list_grants(self, **args: Any) -> Any:
        return self._once("list_grants", args)


def _account_block(entry: dict[str, Any], control_for: Callable[[str], Any], kept: dict[str, Any], account_id: str,
                   region: str) -> None:
    """For the Exposure score: the account's own Block Public Access, kept with a bucket whose own block has a switch
    off (S3 takes the stricter of the two). Read once a check, and only when there is such a bucket; one that could
    not be read is left out, so only the bucket's own switches count, as before."""
    facts = entry.get("exposure")
    if not isinstance(facts, dict) or not facts.get("public_off"):
        return
    if "off" not in kept:
        try:
            kept["off"] = WHY.account_block(control_for(region), account_id).off
        except Exception:
            # No S3 Control client: the score is then from the bucket's own switches, as before.
            kept["off"] = None
    if kept["off"] is not None:
        facts["account_off"] = list(kept["off"])


def _access_points(entry: dict[str, Any], control_for: Callable[[str], Any], points: dict[str, Any],
                   account_id: str, region: str, name: str, settings: Settings, tags: dict[str, str]) -> None:
    """Access points on the bucket made or changed by hand become differences. Points that cannot be read (the
    role predates access points) are said once per bucket, never a failed check."""
    try:
        if region not in points:
            points[region] = AP.list_points(control_for(region), account_id)
        listed = points[region]
        if isinstance(listed, str):
            raise RuntimeError(listed)
        if not any(p["bucket"] == name for p in listed) and tags.get(TAG_ACCESS_POINTS) != "on":
            return
        seen: list[dict[str, Any]] = []
        diffs = AP.check_points(control_for(region), account_id, region, name, settings, tags, listed, seen)
    except Exception as e:
        code = error_code(e) if not isinstance(e, RuntimeError) else str(e)
        points.setdefault(region, code)
        entry["access_points"] = TR.explain("not read", [code])
        return
    facts = entry.get("exposure")
    if isinstance(facts, dict) and (n := EXPOSURE.open_points(seen, EXPOSURE.effective_off(facts))):
        facts["open_points"] = n    # only where there is one, so a reading kept by an earlier version reads the same
    if diffs and not entry.get("theirs"):       # the account's own points on its own bucket are no trouble
        before = _differ_words(entry["differences"])
        entry["differences"] = entry["differences"] + diffs
        entry["status"] = "differs"
        # Only the count is said anew: the rest (MFA delete, an old key permission, settings as found) still holds.
        rest = entry["message"]
        for lead in (before, "As the recipe says.", "Its settings are as the recipe says."):
            rest = rest.removeprefix(lead).strip()
        entry["message"] = " ".join(filter(None, (
            _differ_words(entry["differences"]), rest,
            "Access points made or changed by hand are listed; this tool never changes them itself.")))


def _differ_words(diffs: list[dict[str, Any]]) -> str:
    """How many settings differ, as a sentence; "" for none. An old key permission has a sentence of its own, so it is not counted."""
    count = sum(d["setting"] != OLD_KEY for d in diffs)
    return "" if not count else "1 setting differs from the recipe." if count == 1 else f"{count} settings differ from the recipe."


def _cors(entry: dict[str, Any], client: Any, name: str, account_id: str, settings: Settings) -> None:
    """CORS rules that are too wide, in words. CORS is not in the recipe and makes nothing public by itself, so they are
    said and are no difference: the bucket's status and the check's exit code stay as they are."""
    try:
        risks = CORS.cors_risks(CORS.cors_rules(client, name, account_id), settings)
    except Exception as e:
        if signed_out(e) is not None:
            raise
        code = error_code(e)
        risks = [TR.explain("not read", [code])]
    if risks:
        entry["cors"] = risks


def _policy_size(entry: dict[str, Any], found: dict[str, Any], tags: dict[str, str]) -> None:
    """A bucket policy that is filling up (from 16 KB of the 20 KB S3 allows), in the words the bucket's page and
    tw-s3 who have, with what to merge. Like CORS it is said and is no difference: nothing is wrong yet, and no repair
    plan makes room. From the policy the check has read already: no request is added."""
    try:
        items = grants(tags)
    except PlanRefused:     # grant tags changed by hand: the size is still said, with the statements as they are
        items = []
    if filling := SIZE.near(found.get("policy"), items):
        entry["policy_size"] = filling


def search_fields(tags: dict[str, str]) -> dict[str, Any]:
    """What the Buckets list is searched and filtered by (the console's search box and chips),
    read from the bucket's tags: its owner, environment, description and the tags
    people read (the tool's own Tw* bookkeeping tags, such as grants and locks, are left out)."""
    out: dict[str, Any] = {"tags": {k: v for k, v in sorted(tags.items()) if not hidden_tag(k)}}
    # The access grants (TwGrant* tags: "<who> <mode> <folder>"), so the Overview counts them without asking AWS.
    grant_tags = [v for k, v in sorted(tags.items()) if k.startswith("TwGrant") and isinstance(v, str)]
    if grant_tags:
        out["grants"] = grant_tags
    for key, tag in (("owner", TAG_OWNER), ("environment", TAG_ENVIRONMENT), ("description", TAG_DESCRIPTION)):
        if tags.get(tag):
            out[key] = tags[tag]
    return out


def tag_facts(tags: dict[str, str], region: str) -> dict[str, Any]:
    """What a bucket's tags say for the savings tips (tips.py), the size alerts (limits.py) and the owner picker
    (owners.py). The service keeps the same after an apply, so a bucket's size alert does not go away until the next
    check because something else was changed."""
    req = request_from_tags(tags, region)
    limit = parse_limit(tags.get(TAG_SIZE_LIMIT))
    return {**({"retention_days": kept_shown(req.retention_days), "transitions": list(req.transitions), "owner": req.owner} if req else {}),
            **({"old_version_days": req.old_version_days} if req and req.old_version_days else {}),
            **({"upload_days": req.upload_days} if req and req.upload_days else {}),
            **({"size_limit_gb": limit} if limit else {})}


def _theirs(client: Any, name: str, region: str, tags: dict[str, str], account_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """The entry of a bucket Tidewater did not make (every). Tags of its own that are left on it say nothing here."""
    found = describe(client, name, account_id)
    fields = {k: v for k, v in search_fields(tags).items() if k != "grants"}
    return {"bucket": name, "region": region, **fields, "theirs": True, "status": "ok", "message": f"{AS_FOUND.STATUS}.",
            "differences": [], "exposure": EXPOSURE.facts(found, account_id, {}, None, ACL.read_acl(client, name, account_id, found))}, found


def _one(client: Any, name: str, region: str, tags: dict[str, str], account_id: str,
         settings: Settings, kms_for=None, keys: KEYS.Keys | None = None,
         key_lists: dict[str, _KeyLists] | None = None) -> tuple[dict[str, Any], dict[str, Any] | None]:
    settings = MARK.as_it_is(settings, tags)
    base = {"bucket": name, "region": region, **search_fields(tags)}
    req = request_from_tags(tags, region)
    if req is None:
        # Each tag named: missing (or there under another letter case), or holding what is not a number.
        why = "; ".join(tag_problems(tags)) or "a tag is missing or changed"
        return {**base, "status": "unreadable",
                "message": f"Its tags no longer say what it was made from: {why}. Adopt it again to repair them "
                           f"(tw-s3 adopt {name}).",
                "differences": []}, None
    if not may_keep_name(req.owner):
        # An Owner tag emptied by hand: not today's settings, and Change > Owner puts it right. Any other value may stay.
        # Shown as it is (a space at its end was hidden: 'chen-li' read as a good owner name).
        now = f"is {req.owner!r}" if req.owner.strip() else "is empty"
        near = loose(req.owner)
        hint = (f" ({near!r} would be: tag values must match exactly, letter case too)"
                if near != req.owner and is_normal_name(near) else "")
        return {**base, "status": "unreadable",
                "message": f"Its Owner tag {now}, not an owner name this tool takes{hint}; pick its owner with "
                           f"Change (tw-s3 change {name} --owner NAME).",
                "differences": []}, None
    try:
        # As the settings name the key; its ARN is looked up below, once there is a bucket to compare.
        plan = with_grants(build_plan(req, RK.as_written(settings), account_id, name=name), tags, settings)
        if TAG_EMPTYING in tags:  # S3 is emptying it; its empty rules are what is expected
            plan = emptying(plan, tags[TAG_EMPTYING])
    except PlanRefused as e:
        if (words := refused_tags(e.problems, tags, settings)) is not None:
            # A tag changed by hand ('DEV', 'Internal', 'staging-x'), not the settings: named, with its repair.
            return {**base, "status": "unreadable",
                    "message": f"Its tags no longer say what it was made from: {words}. Adopt it again to repair "
                               f"them (tw-s3 adopt {name}).", "differences": []}, None
        return {**base, "status": "unreadable",
                "message": f"Today's settings cannot rebuild its recipe ({e}).", "differences": []}, None
    try:
        found = describe(client, name, account_id)
    except Exception as e:
        if error_code(e) == "NoSuchBucket":
            return {**base, "status": "missing", "message": "The bucket is gone.", "differences": []}, None
        raise
    plan, key_words = RK.expect(plan, settings, found["encryption"], signed_out)
    diffs, as_found = differences(plan.expected, found), 0
    if AS_FOUND.TAG in tags:        # managed with only its tags: what was so on that day is no trouble
        diffs, as_found = AS_FOUND.split(diffs, found, settings, name)
    wanted = plan.expected["encryption"]
    # KMS refuses to list the grants of a key that is gone or going, which failed the whole bucket with a bare code.
    given, unread = bool(grants(tags)), ""
    seen = keys.look(wanted, region) if wanted["kms_key"] and keys is not None else None
    if wanted["kms_key"] and (given or kms_for is not None) and not (seen is not None and not seen.grants_readable):
        try:
            lists = {} if key_lists is None else key_lists
            if not given and region not in lists:
                lists[region] = _KeyLists(kms_for(region))
            # What the shared list shows is read again before it is reported: it may have been taken away since.
            if given or key_diffs(name, tags, wanted["kms_key"], lambda: lists[region], region):
                diffs += key_diffs(name, tags, wanted["kms_key"], lambda: kms_for(region), region)
        except Exception as e:
            # With nobody given access only an old key grant is looked for: a key that cannot be read must not cost
            # the bucket the rest of its check.
            if given or signed_out(e) is not None:
                raise
            if seen is None or not (seen.foreign or seen.unread):
                unread = " Old permissions on its encryption key could not be looked for."
    old = next((d["found"] for d in diffs if d["setting"] == OLD_KEY), "")
    message = _differ_words(diffs) or (
        "Its settings are as the recipe says." if old and not as_found else "" if as_found else "As the recipe says.")
    if as_found:
        message = f"{message} {AS_FOUND.words(as_found)}".strip()
    if old:
        message += (f" An old permission on its encryption key is left for {old}, with no access recorded here. Take it away "
                    f"with Remove on the Access card, or tw-s3 revoke {name} {old.split(', ')[0]} read --apply.")
    message += unread
    message += key_words
    if found.get("mfa_delete"):
        message += " MFA delete is on: only the AWS account's root user with an MFA code can turn it off."
    if TAG_EMPTYING in tags:
        message += f" S3 is emptying it (since {tags[TAG_EMPTYING]}); delete it once it is empty."
    return {**base, "status": "differs" if diffs else "ok", "message": message,
            **({"emptying": tags[TAG_EMPTYING]} if TAG_EMPTYING in tags else {}),
            "differences": diffs, **({"as_found": as_found} if AS_FOUND.TAG in tags else {}),
            **tag_facts(tags, region),
            # What the Exposure score is worked out from (exposure.py): counts and switch names, no account numbers.
            "exposure": EXPOSURE.facts(found, account_id, tags, plan.expected["encryption"].get("algorithm"),
                                        ACL.read_acl(client, name, account_id, found))}, found
