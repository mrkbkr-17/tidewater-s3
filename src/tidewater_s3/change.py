"""Plans for buckets that already exist: change, adopt, fix (from check) and delete.

Each one reads the bucket's settings (never its objects), works out the calls that bring it
to the recipe, and returns a Plan like a create plan: shown first, made only when applied.
The plan keeps the settings it was made from ("before"); apply refuses if they have changed
since, so the calls that were reviewed are the calls that are made.

Guardrails stay fixed: no plan here can loosen public access, ACLs, encryption, TLS or
versioning. A change may raise a bucket's sensitivity, never lower it. Delete takes only an
empty bucket this tool manages; the tool never deletes objects.
"""

from __future__ import annotations

import json
import re
from fnmatch import fnmatchcase
from dataclasses import replace
from typing import Any, Callable, Iterable

from . import acl as ACL
from . import mark as MARK
from . import mfa_delete as MFA
from . import who_pays as PAYS
from . import archive as ARCH
from . import as_found as AS_FOUND
from . import shown as NAMES
from . import tags as TAGS
from . import lifecycle as LIFECYCLE
from . import policy_size as SIZE
from . import region_keys as RK
from . import removals as REMOVALS
from . import stats as ST
from . import unread as UNREAD
from .grants import grants, policy_statements, with_grants
from .openness import statement_meaning
from .systemtags import own, read_set
from .tags import hidden_tag
from .plan import Call, Plan
from .transitions import NONE_WORDS, saving_sentence, savings, split as split_spec
from .recipe import (DESCRIPTION_RE, SLUG_WORDS, TAG_DESCRIPTION, TAG_EMPTYING, TAG_MANAGED_BY, TAG_OBJECT_LOCK, BucketRequest, PlanRefused, build_plan, day_words, emptying, folder_spec, is_normal_name, kept_shown,
                     mark_drift, may_keep_name, near_key, parse_folder, picked_name_problems, request_from_tags, request_parts, storage_notes)
from .settings import NEVER, RESERVED_TAG_KEYS, Settings
from .verify import describe, differences, error_code

BUCKET_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
# The call that sets each setting the recipe proves.
SETTING_CALLS = {
    "public_access_block": "PutPublicAccessBlock",
    "object_ownership": "PutBucketOwnershipControls",
    "encryption": "PutBucketEncryption",
    "bucket_key": "PutBucketEncryption",
    "versioning": "PutBucketVersioning",
    "lifecycle": "PutBucketLifecycleConfiguration",
    "policy": "PutBucketPolicy",
    "tags": "PutBucketTagging",
    "logging": "PutBucketLogging",
    "object_lock": "PutObjectLockConfiguration",
}
# Old buckets in Ireland can answer with the region's former name.
LEGACY_LOCATIONS = {"EU": "eu-west-1"}

ClientFor = Callable[[str], Any]


def possible_name(bucket: Any) -> bool:
    """Could S3 have a bucket of this name: its characters and length, no two dots in a row, not an IP address."""
    return (isinstance(bucket, str) and BUCKET_NAME_RE.fullmatch(bucket) is not None and ".." not in bucket
            and not re.fullmatch(r"[0-9]+([.][0-9]+){3}", bucket))


def check_name(bucket: str) -> None:
    """Refuse what cannot be a bucket's name, before AWS is asked."""
    if not possible_name(bucket):
        raise PlanRefused({"bucket": "is not an S3 bucket name"})


# S3's answers when it does not say where a bucket is: it can be in an opt-in region, which no other region answers for.
ELSEWHERE = frozenset({"IllegalLocationConstraintException", "PermanentRedirect", "301", "400"})


def _listed_region(client: Any, bucket: str) -> str:
    """The bucket's region by the account's own list, which names it also when the region is off; "" when it does not."""
    from .check import list_buckets
    try:
        return next((b["region"] for b in list_buckets(client) if b["name"] == bucket), "")
    except Exception:
        return ""      # the first answer is the one to explain


def region_in(answer: dict[str, Any]) -> str:
    """The region a GetBucketLocation answer means: S3 names none for us-east-1, and the oldest buckets in Ireland say EU."""
    location = answer.get("LocationConstraint") or "us-east-1"
    return LEGACY_LOCATIONS.get(location, location)


def bucket_region(client: Any, bucket: str, account_id: str) -> str:
    """The bucket's region, or PlanRefused when it is not a bucket in this account."""
    try:
        answer = client.get_bucket_location(Bucket=bucket, ExpectedBucketOwner=account_id)
    except Exception as e:
        code = error_code(e)
        if code == "NoSuchBucket":
            raise PlanRefused({"bucket": "there is no bucket of this name in this account"}) from e
        if code in ("AccessDenied", "403"):
            raise PlanRefused({"bucket": "it belongs to another account, or this sign-in may not read it"}) from e
        if code in ELSEWHERE and (listed := _listed_region(client, bucket)):
            return listed
        raise
    return region_in(answer)


def locate(client_for: ClientFor, settings: Settings, bucket: str, account_id: str) -> tuple[str, Any]:
    """(the bucket's region, an S3 client there); refused when the bucket is not in this account."""
    check_name(bucket)
    region = bucket_region(client_for(settings.default_region), bucket, account_id)
    return region, client_for(region)


def bucket_tags(client: Any, bucket: str, account_id: str) -> dict[str, str]:
    """The bucket's tags without AWS's own; {} when it has none."""
    try:
        answer = client.get_bucket_tagging(Bucket=bucket, ExpectedBucketOwner=account_id)
    except Exception as e:
        if error_code(e) == "NoSuchTagSet":
            return {}
        raise
    return own(read_set(answer.get("TagSet")))   # AWS's own aws: tags left out


def emptiness(client: Any, bucket: str, account_id: str) -> str | None:
    """None when the bucket holds nothing; else what it holds. Lists at most one entry; never reads contents."""
    owner = {"Bucket": bucket, "ExpectedBucketOwner": account_id}
    versions = client.list_object_versions(**owner, MaxKeys=1)
    if versions.get("Versions"):
        return "it holds objects or earlier versions of objects"
    if versions.get("DeleteMarkers"):
        return "it holds delete markers left from deleted objects"
    uploads = client.list_multipart_uploads(**owner, MaxUploads=1)
    if uploads.get("Uploads"):
        return "it holds unfinished uploads"
    return None


def not_empty(client: Any, bucket: str, account_id: str, tags: dict[str, str]) -> tuple[str, str] | None:
    """None when the bucket holds nothing; else (what it holds, what to do first), in plain words."""
    held = emptiness(client, bucket, account_id)
    if held is None:
        return None
    if "unfinished uploads" not in held:
        held = _held_words(client, bucket, account_id) or held
    if TAG_EMPTYING in tags:
        first = (f"S3 has been emptying it since {tags[TAG_EMPTYING]}, about once a day; delete it when S3 is done "
                 "(a few days in all)")
    else:
        first = "the bucket can be deleted once it is empty (tw-s3 empty has S3 remove them)"
    return held, first + _lock_words(client, bucket, account_id)


def _held_words(client: Any, bucket: str, account_id: str) -> str | None:
    """What the bucket holds, told apart by one page of versions: S3 lists a deleted file's marker before its old versions,
    so the first entry alone does not say. None when a page does not tell (more than one, or the read failed)."""
    try:
        page = client.list_object_versions(Bucket=bucket, ExpectedBucketOwner=account_id, MaxKeys=1000)
    except Exception:
        # The docstring: None when the read failed, and the caller then says only that it is not empty.
        return None
    versions = page.get("Versions") or []
    if any(v.get("IsLatest") for v in versions):
        return "it holds objects or earlier versions of objects"
    if page.get("IsTruncated"):
        return None
    if versions:
        return ("it holds earlier versions of objects: every file in it is deleted already, but S3 keeps the earlier versions, which a "
                "plain list does not show")
    if page.get("DeleteMarkers"):
        return "it holds delete markers left from deleted objects, which a plain list does not show"
    return None


def _lock_words(client: Any, bucket: str, account_id: str) -> str:
    """Why emptying a bucket with object lock can take long; "" without a lock, or when it cannot be read."""
    from .empty import HELD
    from .protection import lock_text, read_lock
    try:
        lock = read_lock(client, bucket, account_id)
    except Exception:
        # The docstring: words added to a refusal, left out when the lock cannot be read.
        return ""
    if not lock:
        return ""
    return (f". Object lock is on ({lock_text(lock)}): S3 removes a locked version only after its lock runs out. "
            + HELD.rstrip("."))


# ------------------------------------------------------------ the shared step

SHORTER, GONE = "Earlier versions are kept ", "They cannot be brought back."


def see_old_versions(bucket: str) -> str:
    """The command that lists what a rule for old versions would remove; the days are filled in later."""
    return f"tw-s3 old-versions {bucket} --days {{days}}"


def _people_tags(found_tags: dict[str, str], settings: Settings) -> dict[str, str]:
    """Tags people added on top of the recipe's: kept as they are by every plan. The mark of a bucket managed with only its tags
    stays with them; only the plan for its settings takes it off (plan_adopt)."""
    return {k: v for k, v in found_tags.items() if k == AS_FOUND.TAG or k not in RESERVED_TAG_KEYS and k not in settings.extra_tags}


def _recorded(tags: dict[str, str]) -> list[Any]:
    try:
        return grants(tags)
    except PlanRefused:
        return []


def converge(target: Plan, found: dict[str, Any], action: str, tags: dict[str, str],
             notes: Iterable[str] = (), overview=None, settings: Settings | None = None, client: Any = None,
             alias: str = "") -> Plan:
    """The calls of target (a full recipe for this bucket) whose setting is not yet as the recipe says.

    tags: the whole tag set the bucket should end with (S3 replaces the set in one call). client: reads the bucket's ACL
    when the plan switches ACLs off, to say whose access that ends and what S3 wants removed first.
    alias: the settings' alias for the region's key; a bucket that names the key by it moves to the ARN of the same key.
    """
    target = RK.not_by_alias(target, found["encryption"])
    renamed = RK.same_key(alias, target.expected["encryption"], found["encryption"])
    # Access given with a key hangs on the key itself, not on the name the bucket gives it.
    if grants(found["tags"]) and target.expected["encryption"] != found["encryption"] and not renamed:
        raise PlanRefused({"grants": "revoke access before changing encryption, then grant it again"})
    if tags != found.get("tags"):
        TAGS.check_room(tags)   # every plan that writes the tag set, before any of its calls is made
    policy, unread = UNREAD.keep(target.expected["policy"], found.get("policy"))
    expected = {**target.expected, "tags": tags, "policy": policy}
    calls: list[Call] = []
    notes = list(notes)
    keep_notes = [n for n in target.notes if "account ID is filled in" not in n]
    for call in target.calls:
        if call.operation == "CreateBucket":
            continue
        setting = next(k for k, op in SETTING_CALLS.items() if op == call.operation)
        shown = {k: expected[k] for k, op in SETTING_CALLS.items() if op == call.operation and k in expected}
        if setting == "tags":
            if tags != found.get("tags"):
                calls.append(Call(call.operation, {**call.parameters, "Tagging": {
                    "TagSet": [{"Key": k, "Value": v} for k, v in tags.items()]}}, call.purpose))
        elif differences(shown, found):
            if setting == "policy" and unread:
                call = replace(call, parameters={**call.parameters, "Policy": SIZE.checked(policy, _recorded(tags))})
            calls.append(call)
    if action == "change":
        # The tags first: they say what the bucket is meant to be, and check repairs a bucket to its tags. If a
        # later call fails, the repair then finishes the change instead of undoing it (a sensitivity raised by
        # a change stopped after its encryption call would otherwise be repaired back to the weaker encryption).
        calls.sort(key=lambda c: c.operation != "PutBucketTagging")
    if renamed and any(call.operation == "PutBucketEncryption" for call in calls):
        keep_notes.append(RK.RENAMED)
    if client is not None and any(map(ACL.switches_off, calls)):
        keep_notes.append(ACLS_OFF if action == "adopt" else ACL.adopt_note(ACL.read_acl(client, target.bucket, target.account_id, found)))
    if expected.get("logging") is None and found.get("logging"):
        keep_notes.append("Access logging is on, to a bucket the settings do not name; it is left as it is.")
    if action == "adopt" and client is not None and (fast := PAYS.adopt_note(client, target.bucket, target.account_id,
                                                                             target.region)):
        keep_notes.append(fast)
    for call in calls:
        if call.operation != "PutBucketLifecycleConfiguration":
            continue
        moves = [r for r in call.parameters["LifecycleConfiguration"]["Rules"] if r.get("Transitions")]
        if moves and action == "adopt":
            keep_notes.append(MOVES)
        elif moves:
            # What it costs first (minimum days, early-delete fees, restores), then what it may save.
            if settings is not None:
                keep_notes.extend(storage_notes(BucketRequest.from_dict(target.request), settings))
            keep_notes.extend(f"{saving_sentence(rule, overview)} {savings(rule, overview)}" for rule in moves)
            keep_notes.append("Objects already older than a step's days move at the next lifecycle run (about "
                              "once a day). Savings are ceilings from list prices.")
        if any(rule.get("transitions") for rule in (found.get("lifecycle") or {}).values()):
            keep_notes.append("Existing transition rules are replaced. Objects already moved stay in their tier.")
        was, will = ([r.get("transitions") for _, r in sorted((x.get("lifecycle") or {}).items()) if r.get("transitions")]
                     for x in (found, expected))
        there = {c: gb for c, gb in (ARCH.held(overview) or {}).items() if c in ARCH.COLD}
        if action != "empty" and was != will and (there or any(t.get("StorageClass") in ARCH.COLD for steps in was for t in steps)):
            keep_notes.append("Files archived already stay archived, whatever the new rules say: a rule never brings one back. To open "
                              f"or move one, restore it first. {ARCH.restore_words(there)}")
        gone = sorted(set(found.get("lifecycle") or {}) - set(expected.get("lifecycle") or {}))
        if gone and action != "adopt":   # adopt says so in its own notes
            # S3 replaces the whole lifecycle in one call (change and fix
            # removed a rule added by hand without a word).
            names = ", ".join(map(LIFECYCLE.name_text, gone)) if action == "empty" else LIFECYCLE.removed_text(found.get("lifecycle"), gone)
            keep_notes.append(f"Lifecycle rules not in the recipe are removed: {names}.")
        keep_notes.extend(LIFECYCLE.changed_notes(found.get("lifecycle"), expected.get("lifecycle")))
        if action != "empty" and not any(n.startswith(SHORTER) and GONE in n for n in notes):   # those say so themselves
            keep_notes.extend(REMOVALS.notes(found.get("lifecycle"), expected.get("lifecycle"), found.get("versioning"),
                                             locked=bool(expected.get("object_lock")), look=see_old_versions(target.bucket)))
        if found.get("small_files_move"):
            keep_notes.append("The bucket let files under 128 KB move to other storage classes too. S3 goes back to its "
                              "usual rule with this change: they stay in Standard.")
    if action != "adopt" and any(call.operation == "PutBucketPolicy" for call in calls):    # adopt names them in its own notes
        keep_notes += UNREAD.lost_note(found.get("policy"), expected["policy"])
    if not calls:
        keep_notes.append("Nothing to do: every setting is already as the recipe says" + (", but for the bucket policy." if unread else "."))
    keep_notes += UNREAD.kept_note(found.get("policy"), unread)
    return Plan(bucket=target.bucket, region=target.region, account_id=target.account_id, request=target.request,
                calls=tuple(calls), expected=expected, notes=(*keep_notes, *notes), action=action, before=found)


# ------------------------------------------------------------ change

LOCK_FIRST = ("Object lock comes first: S3 removes a locked version only after its lock runs out, and one under a legal "
              "hold only after someone removes the hold, whatever these rules say.")


def _level(settings: Settings, sensitivity: str) -> int:
    return settings.sensitivities.index(sensitivity) if sensitivity in settings.sensitivities else -1


def plan_change(client_for: ClientFor, account_id: str, settings: Settings, bucket: str, *,
                retention_days: int | None = None, sensitivity: str | None = None,
                add_folders: Iterable[str] = (), remove_folders: Iterable[str] = (),
                transitions: Iterable[str] = (), overview=None,
                storage_scope: tuple[str, str] | None = None,
                old_version_days: int | None = None, upload_days: int | None = None,
                set_tags: dict[str, str] | None = None, remove_tags: Iterable[str] = (),
                owner: str | None = None, description: str | None = None,
                own_tags: Any = None, savings_tip: str = "", put_back: dict[str, str] | None = None,
                by_key: bool = False, owner_names: dict[str, str] | None = None) -> Plan:
    """Change a managed bucket: owner (its Owner tag), description (its Description tag), retention, sensitivity (up only), folders, people's tags.

    by_key: the sensitivity comes from the pages' Encryption question (standard, or your own key), so one that asks
    for the kind of key the bucket already has changes nothing: its tag stays as it is.

    owner_names: the name shown for an owner tag (owners.owner_names), for the plan's words only.

    put_back: the person's tags an undo brings back, exactly as the bucket had them (whatever tool wrote them), so
    they are not checked as typed ones are.

    Logging always follows the settings for the bucket's region, so a change also picks up a
    newly named access-log bucket. Anything else found loosened is put back at the same time.
    """
    region, client = locate(client_for, settings, bucket, account_id)
    found = describe(client, bucket, account_id)
    tags = found["tags"]
    if tags.get(TAG_MANAGED_BY) not in settings.marks:
        raise PlanRefused({"bucket": "this tool does not manage it (no ManagedBy tag with its value); adopt it first"})
    settings = MARK.as_it_is(settings, tags)
    current = request_from_tags(tags, region)
    if current is None:
        raise PlanRefused({"bucket": "its tags no longer say what it was made from; adopt it again to repair them"})
    if savings_tip == "cold" and current.transitions:
        raise PlanRefused({"storage": "Storage moves have changed. Check the bucket again."})
    if savings_tip == "old-versions":
        kept = current.old_version_days or settings.old_version_days
        if kept <= 1:
            raise PlanRefused({"old_version_days": "Earlier versions already have the shortest lifetime. Refresh Save money."})
        old_version_days = kept - 1
    if TAG_EMPTYING in tags:
        raise PlanRefused({"bucket": "S3 is emptying it; stop emptying first (tw-s3 empty NAME --stop)"})
    if by_key and current.sensitivity in settings.kms_required and not settings.kms_keys.get(region):
        # Neither answer under Encryption can work here, so neither is given as the step.
        raise PlanRefused({"kms": f"this bucket needs its own encryption key in {region}, and there is none yet"})

    problems: dict[str, str] = {}
    new_owner = (owner or "").strip() or current.owner
    # The owner it has may stay, and an undo (put_back) brings back the one it had; a new one follows the naming rule.
    stays = new_owner == current.owner or put_back is not None
    if not (may_keep_name(new_owner) if stays else is_normal_name(new_owner)):
        problems["owner"] = SLUG_WORDS
    if by_key and sensitivity in settings.sensitivities and (
            (sensitivity in settings.kms_required) == (current.sensitivity in settings.kms_required)):
        sensitivity = None
    new_sensitivity = sensitivity or current.sensitivity
    if sensitivity and sensitivity != current.sensitivity and sensitivity in settings.sensitivities:
        lower = _level(settings, sensitivity) < _level(settings, current.sensitivity)
        weaker_key = current.sensitivity in settings.kms_required and sensitivity not in settings.kms_required
        if lower or weaker_key:
            problems["sensitivity"] = ("The bucket uses your own encryption key; a change cannot move it back to "
                                       "standard encryption." if by_key and weaker_key else
                                       f"{current.sensitivity} to {sensitivity} would loosen the bucket; a change may "
                                       "only move it up the list. Refused")

    folders: dict[str, int | None] = dict(parse_folder(s) for s in current.folders)
    for spec in add_folders:
        try:
            name, days = parse_folder(spec)
        except ValueError:
            problems["folders"] = f"{spec!r} is not a folder like landing or landing=30"
            continue
        folders[name] = days
    for raw in remove_folders:
        name = str(raw).strip().strip("/")
        if name not in folders:
            problems["folders"] = f"there is no folder {name!r} to remove"
        else:
            del folders[name]

    people = _people_tags(tags, settings)
    before = dict(people)
    try:
        listed = TAGS.listed(settings)
    except PlanRefused as e:   # the shared list cannot be read
        problems.update(e.problems)
        listed = None
    if listed is not None:      # the one list: what is on the bucket already stays allowed, and what is put back was there
        try:
            typed = [*TAGS.parse(TAGS.drawn_rows(own_tags)), *TAGS.parse(TAGS.drawn_rows(set_tags))]
            problems.update(TAGS.list_check(settings, listed, typed, {}, {**tags, **(put_back or {})})[0])
        except PlanRefused as e:
            problems.update(e.problems)
        own_tags = TAGS.drawn_rows(own_tags)
    if own_tags is not None and "tags" not in problems:
        # The form's rows: the whole set of the person's own tags afterwards. Tags the tool keeps among them
        # (grants, a size limit) are not shown as rows and stay as they are.
        try:
            wanted = TAGS.check(TAGS.parse(own_tags), settings, skip=set(TAGS.FROM_FIELD),
                                now={k: v for k, v in people.items() if not hidden_tag(k)})
        except PlanRefused as e:
            problems.update(e.problems)
            wanted = {k: v for k, v in people.items() if not hidden_tag(k)}
        people = {**{k: v for k, v in people.items() if hidden_tag(k)}, **wanted}
    for key in remove_tags:
        if key == "TwSizeLimitGB":
            problems["tags"] = "remove the size limit with tw-s3 limit NAME off (or the bucket page's Size limit)"
            continue
        try:
            TAGS.check_removable(key, settings)
        except PlanRefused as e:
            problems.update(e.problems)
            continue
        there = TAGS.find_key(key, people)
        if there is None:
            problems["tags"] = f"there is no tag {key!r} to remove"
        else:
            del people[there]
    people.update(put_back or {})
    if set_tags and "tags" not in problems:
        try:
            people.update(TAGS.check(TAGS.parse(TAGS.drawn_rows(set_tags)), settings))
        except PlanRefused as e:
            problems.update(e.problems)
    try:
        required = TAGS.required_keys(settings)
    except PlanRefused as e:   # the shared rules file cannot be read
        problems.update(e.problems)
        required = []
    dropped = [k for k in required if listed is None and before.get(k, "").strip() and not people.get(k, "").strip()]
    if dropped and "tags" not in problems:
        problems["tags"] = (f"{' and '.join(dropped)} {'is a required tag' if len(dropped) == 1 else 'are required tags'}"
                            f" ({TAGS.where(settings)}): keep a value")
    days = current.retention_days if retention_days is None else retention_days
    if current.object_lock and isinstance(days, int) and settings.min_retention_days <= days < current.lock_days:
        # Said on the field the person changed: the lock itself is not theirs to shorten here.
        problems["retention_days"] = (f"object lock keeps each new version for {day_words(current.lock_days)} and this tool never "
                                      f"shortens a lock; set the retention to {day_words(current.lock_days)} or more")
    if problems:
        raise PlanRefused(problems)

    moves = tuple(transitions)
    if storage_scope is not None:
        # The Storage card: one scope (the whole bucket, or a folder) changes; the others stay as they are.
        folder, value = storage_scope
        kept = [s for s in current.transitions if split_spec(s)[0] != folder]
        if value and value not in NONE_WORDS:
            kept.append(f"{folder}={value}" if folder else value)
        moves = tuple(kept) or ("off",)
    new_description = current.description if description is None else NAMES.composed(description)
    req = replace(current, owner=new_owner, sensitivity=new_sensitivity, retention_days=days, region=region,
                  folders=tuple(folder_spec(n, d) for n, d in folders.items()),
                  transitions=() if moves == ("off",) else moves or current.transitions,
                  description=new_description,
                  old_version_days=current.old_version_days if old_version_days is None else old_version_days,
                  upload_days=current.upload_days if upload_days is None else upload_days)  # object lock, scope and project are kept as made
    target = build_plan(req, settings, account_id, name=bucket)
    # Allowed values: only for tags this change sets or changes, so a bucket made before a rule can still
    # be changed in other ways.
    after = {**people, **target.expected["tags"]}
    changed = {k: v for k, v in after.items() if tags.get(k) != v}
    offer = ""
    if listed is not None:
        bad, offer = TAGS.list_check(settings, listed, [(k, v) for k, v in people.items() if not hidden_tag(k)], after,
                                     {**tags, **(put_back or {})}, personal=current.scope != "project")
    else:
        if lost := TAGS.missing_tool_tags(after, settings, had=tags):
            raise PlanRefused(lost)
        bad = TAGS.value_problems(changed, settings)
    if bad:
        raise PlanRefused(bad)
    target = with_grants(target, tags, settings)
    notes: list[str] = [offer] if offer and (own_tags is not None or set_tags) else []
    if " ".join((new_description or "").split()) != current.description:
        notes.append("Description goes to: " + (" ".join(new_description.split()) or "(none)") + ".")
    if new_owner != current.owner:
        shown = owner_names or {}
        notes.append(f"Owner changes from {shown.get(current.owner, current.owner)} to {shown.get(new_owner, new_owner)}. The Owner "
                     f"tag will say {new_owner}. The bucket's name stays {bucket}: S3 cannot rename a bucket.")
    if days == NEVER and current.retention_days != NEVER:
        notes.append(f"Files are kept until someone deletes them, instead of {day_words(current.retention_days)}: S3 stops "
                     "removing them, and storage is paid for as long as they stay.")
    elif days < current.retention_days:
        notes.append(f"Retention goes down from {kept_shown(current.retention_days)} to {day_words(days)}: S3 removes objects older "
                     f"than {day_words(days)} once the rule is in place (lifecycle runs about once a day).")
    for name, d in folders.items():
        before = dict(parse_folder(s) for s in current.folders)
        if d is not None and (name not in before or before[name] is None or d < before[name]):
            notes.append(f"Files in {name}/ older than {day_words(d)} will be removed by S3.")
    o_was = current.old_version_days or settings.old_version_days
    o_now = req.old_version_days or settings.old_version_days
    if o_now < o_was:
        notes.append(f"{SHORTER}{day_words(o_now)} instead of {o_was}: S3 removes older ones once the rule "
                     f"is in place (lifecycle runs about once a day). {GONE} To see them first: "
                     + see_old_versions(bucket).format(days=o_now))
    elif o_now > o_was:
        notes.append(f"Earlier versions are kept {day_words(o_now)} instead of {o_was}: more safety against mistakes, more "
                     "storage paid for.")
    if current.object_lock and (o_now < o_was or days < current.retention_days or any("will be removed by S3" in n for n in notes)):
        notes.append(LOCK_FIRST)
    u_was = current.upload_days or settings.unfinished_upload_days
    u_now = req.upload_days or settings.unfinished_upload_days
    if u_now != u_was:
        notes.append(f"Unfinished multipart uploads are cleared after {day_words(u_now)} instead of {u_was} (their parts "
                     "are billed as Standard until then; an upload still running past it has to start again).")
    if new_sensitivity != current.sensitivity:
        notes.append((f"Encryption moves to your own key (the bucket's sensitivity tag goes from {current.sensitivity} "
                      f"to {new_sensitivity})." if by_key else
                      f"Sensitivity goes up from {current.sensitivity} to {new_sensitivity}.") + " New objects use the new "
                     "encryption; objects already there keep the encryption they were written with.")
    if AS_FOUND.TAG in tags:     # managed with only its tags: a change of its tags leaves the settings, any other is refused
        return AS_FOUND.tags_plan(target, found, "change", {**people, **target.expected["tags"]}, notes)
    plan = converge(target, found, "change", {**people, **target.expected["tags"]}, notes, overview, settings, client,
                    RK.alias_of(settings, region))
    return MFA.check(plan, found)


# ------------------------------------------------------------ adopt

def adopted_folder_note(prefix: str, days: int) -> str:
    """What the plan that adopts a bucket says first about a folder (landing/) with days: files there already go too."""
    return (f"Files in the folder {prefix} are deleted {day_words(days)} after they were added. Files that are already older "
            "are deleted too, and that can start right away.")


def _locked(client: Any, target: Plan, found: dict[str, Any]) -> bool:
    """Object lock is on, or this plan puts it on. describe reads the lock only of a bucket whose tags name it, so one
    locked by hand is asked for here. A read that fails leaves the note out: it is words, and adopting goes on."""
    from .protection import read_lock
    if target.expected.get("object_lock") or found.get("object_lock"):
        return True
    try:
        return read_lock(client, target.bucket, target.account_id) is not None
    except Exception:
        # The docstring: a note left out, never a refusal.
        return False


def _with_folder_days(target: Plan, client: Any, found: dict[str, Any]) -> Plan:
    """The target with a note for each folder with days, first among the notes: the bucket may hold older files already,
    and the calls' own line only names the days. Read from the rules, so a bucket being emptied has none. With object lock
    the change plan's own words come right after them: a locked version stays until its lock ends."""
    says = [adopted_folder_note(f"{name}/", days) for name, days in map(parse_folder, target.request.get("folders") or ())
            if days is not None and f"expire-folder:{name}/" in target.expected["lifecycle"]]
    if says and _locked(client, target, found):
        says.append(LOCK_FIRST)
    return replace(target, notes=(*says, *target.notes))


def _plain_sensitivity(settings: Settings) -> str:
    """The DataSensitivity a bucket managed with only its tags gets, as nobody is asked: the settings' own start value, else
    the first that needs no key (internal as shipped). "public" would say something about the files that nobody said."""
    free = [s for s in settings.sensitivities if s not in settings.kms_required] or list(settings.sensitivities)
    return settings.default_sensitivity or next((s for s in free if s != "public"), free[0] if free else "")


def _adopt_tags(client: Any, account_id: str, settings: Settings, bucket: str, region: str, found: dict[str, Any],
                req: BucketRequest, own_tags: Any) -> Plan:
    """Manage a bucket with only its tags: one call. Its settings stay as they are, so nothing that is only about settings
    (ACLs, MFA delete) stops it, and the tags claim no folders, days or storage moves for it."""
    tags = found["tags"]
    target, after = adopted_tags(settings, account_id, bucket, region, tags, req, own_tags)
    TAGS.check_room_to_manage(after)
    plan = AS_FOUND.tags_plan(target, found, "adopt", after, _tags_lost(tags, after))
    n = AS_FOUND.count(RK.not_by_alias(target, found["encryption"]), found)
    return replace(plan, request={**plan.request, "only_tags": True, "as_found": n})


def adopted_tags(settings: Settings, account_id: str, bucket: str, region: str, tags: dict[str, str], req: BucketRequest,
                 own_tags: Any) -> tuple[Plan, dict[str, str]]:
    """(the recipe the tags are taken from, the whole tag set) of a bucket managed with only its tags, from the tags it has now.
    Asks AWS nothing, so many buckets are worked out from one read of each one's tags (manage_tags.py)."""
    from .empty import today
    req = replace(req, region=region, retention_days=NEVER, folders=(), transitions=(), old_version_days=0, upload_days=0,
                  object_lock="", lock_days=0, sensitivity=req.sensitivity or _plain_sensitivity(settings))
    target = build_plan(req, settings, account_id, name=bucket)
    people = _people_tags(tags, settings)
    if own_tags:
        people.update(TAGS.check(TAGS.parse(TAGS.drawn_rows(own_tags)), settings, skip=set(TAGS.FROM_FIELD), now=people))
    if missing := TAGS.missing_required(people, settings):
        raise PlanRefused({"tags": TAGS.required_words(missing, settings)})
    after = {**people, **target.expected["tags"], AS_FOUND.TAG: today()}
    if lost := TAGS.missing_tool_tags(after, settings):
        raise PlanRefused(lost)
    if bad := TAGS.value_problems({k: v for k, v in after.items() if tags.get(k) != v}, settings):
        raise PlanRefused(bad)
    return target, after


MFA_WORDS = ("It needs a code from the root user before old copies can be deleted (AWS calls it MFA delete). Turn that off in AWS "
             "first, or pick Only its tags.")
ACLS_OFF = "Old-style permissions (ACLs) are switched off. Access given only that way stops."
MOVES = "Files move to cheaper storage, as your settings say. Moving can cost a fee per file."


def acl_words(acl: dict[str, Any]) -> str:
    """Why S3 would refuse to switch the bucket's ACLs off; "" when nothing is known to be in the way."""
    if not ACL.in_the_way(acl):
        return ""
    who = ["another AWS account" if g["who"].startswith("another AWS account") else g["who"] for g in acl["grants"]]
    return f"Its old-style permissions (ACLs) give {' and '.join(dict.fromkeys(who))} access. Remove that in AWS first, or pick Only its tags."


def _rules_go(names: list[str], one: str, many: str, then: tuple[str, str]) -> str:
    return f"{one if len(names) == 1 else many}: {', '.join(names)}. {then[len(names) > 1]}"


def plan_adopt(client_for: ClientFor, account_id: str, settings: Settings, bucket: str,
               req: BucketRequest, *, tags_only: bool = False, own_tags: Any = None) -> Plan:
    """Bring a bucket made some other way under the recipe. Its name is kept.

    tags_only: only its tags change, and the tag TwAsFound says so (as_found.py). own_tags: the person's tags to add then, as
    the form sends them. Without tags_only, a bucket that has TwAsFound gets its settings changed too, and loses that tag.

    Fields left empty in req are read from the bucket's tags when they hold them.
    The notes say plainly what the plan takes away (policy statements, lifecycle rules, ACLs).
    """
    region, client = locate(client_for, settings, bucket, account_id)
    found = describe(client, bucket, account_id)
    tags = found["tags"]
    managed = tags.get(TAG_MANAGED_BY)
    if problems := picked_name_problems(req, tags):
        raise PlanRefused(problems)
    # Adopted again: a managed bucket whose tags no longer say its recipe
    # (a recipe tag removed or changed by hand), or whose ManagedBy tag reads as this tool's but not exactly. The
    # check names these and says to adopt it again; adopt refused every managed bucket, so nothing could repair them.
    settings = MARK.as_it_is(settings, tags)
    again = mark_drift(tags, settings) is not None or (
        managed in settings.marks and not _recipe_reads(tags, region, settings, account_id, bucket))
    as_found = AS_FOUND.TAG in tags and managed in settings.marks and not tags_only
    if managed in settings.marks and (tags_only or not again and not as_found):   # asked first: a managed bucket's grant tags are its own
        raise PlanRefused({"bucket": "this tool already manages it; use change, or check --fix-plan to repair it"})
    if again and tags_only:     # managed buckets were refused above: this one's ManagedBy tag is only nearly this tool's
        raise PlanRefused({"bucket": "This bucket’s ManagedBy tag is almost the same as Tidewater’s, so Tidewater can’t manage it with tags only. "
                                     "Remove that tag in AWS first, or let Tidewater manage its settings too."})
    if again:
        return _adopt_again(target_req=req, region=region, found=found, settings=settings, account_id=account_id,
                            bucket=bucket, client=client)
    if grants(tags):
        raise PlanRefused({"grants": "it carries this tool's access grant tags but this tool does not manage it; "
                                     "remove those tags, then adopt it"})
    if managed and not as_found:
        raise PlanRefused({"bucket": f"its ManagedBy tag says another tool manages it ({managed}); "
                                     "remove that tag first if it should move to this one"})
    from_tags = request_from_tags({**tags, TAG_MANAGED_BY: ""}, region)
    if from_tags is not None:
        req = BucketRequest(req.owner or from_tags.owner, req.purpose or from_tags.purpose,
                            req.environment or from_tags.environment, req.sensitivity or from_tags.sensitivity,
                            req.retention_days or from_tags.retention_days, region,
                            tuple(req.folders) or from_tags.folders,
                            scope=req.scope or from_tags.scope,
                            project=req.project or (from_tags.project if not req.scope else ""),
                            description=req.description or from_tags.description,
                            # Kept days and storage moves from the tags too
                            # (adopting a bucket whose tags held them went back to the settings' defaults).
                            transitions=tuple(req.transitions) or from_tags.transitions,
                            old_version_days=req.old_version_days or from_tags.old_version_days,
                            upload_days=req.upload_days or from_tags.upload_days,
                            **({"object_lock": from_tags.object_lock, "lock_days": from_tags.lock_days} if as_found else {}))
    elif not req.description and DESCRIPTION_RE.fullmatch(words := tags.get(TAG_DESCRIPTION, "")):
        req = replace(req, description=words)   # a Description someone wrote by hand is kept
    if tags_only:
        return _adopt_tags(client, account_id, settings, bucket, region, found, req, own_tags)
    req = replace(req, region=region)
    target = build_plan(req, settings, account_id, name=bucket)
    if as_found:        # what was turned on for it since stays (a scan)
        target = with_grants(target, tags, settings)
    target = _with_folder_days(target, client, found)
    exp = target.expected
    people = {k: v for k, v in _people_tags(tags, settings).items() if k != AS_FOUND.TAG}
    TAGS.check_room_to_manage({**people, **exp["tags"]})
    notes = _adoption_notes(found, exp, {**people, **exp["tags"]}, req.retention_days, RK.alias_of(settings, region))
    if found.get("object_ownership") != ACL.OFF and (why := acl_words(ACL.read_acl(client, bucket, account_id, found))):
        raise PlanRefused({"bucket": why})
    plan = converge(target, found, "adopt", {**people, **exp["tags"]}, notes, client=client,
                    alias=RK.alias_of(settings, region))
    plan = _say_versions_go(plan, found)
    try:
        return MFA.check(plan, found)
    except PlanRefused as e:
        raise PlanRefused({"bucket": MFA_WORDS}) from e


def _old_version_days(exp: dict[str, Any]) -> int:
    """After how many days the plan's rules for the whole bucket delete old copies; 0 when none does."""
    return next((r["old_version_days"] for r in LIFECYCLE.rules_in(exp["lifecycle"]).values()
                 if not r.get("prefix") and r.get("old_version_days")), 0)


def _adoption_notes(found: dict[str, Any], exp: dict[str, Any], after: dict[str, str], retention_days: int, alias: str) -> list[str]:
    """What adopting takes away or starts, in plain words: the same for a first adoption and for adopting again.

    found: the bucket as it is; exp: the settings the plan ends with; after: the whole tag set it ends with."""
    notes = _tags_lost(found["tags"], after)
    if found.get("public_access_block") != exp["public_access_block"]:
        notes.append("Public access is blocked. People and sites that read it without signing in to AWS can't any more.")
    whole = [r for r in LIFECYCLE.rules_in(exp["lifecycle"]).values() if not r.get("prefix")]
    had = LIFECYCLE.rules_in(found.get("lifecycle")).values()
    old_days = _old_version_days(exp)
    upload_days = next((r["unfinished_upload_days"] for r in whole if r.get("unfinished_upload_days")), 0)
    if found.get("versioning") != "Enabled":
        notes.append((f"Old copies are kept for {day_words(old_days)}. " if old_days else "Old copies are kept. ")
                     + "When someone replaces or deletes a file, you can get it back. AWS can pause this later, but not remove it.")
    if upload_days and not any(r.get("unfinished_upload_days") for r in had):
        notes.append(f"Unfinished uploads are removed after {day_words(upload_days)}. You pay for them, but they can't be used.")
    if found.get("encryption") != exp["encryption"] and not RK.same_key(alias, exp["encryption"],
                                                                        found.get("encryption")):
        notes.append("New files are encrypted the way your settings say. Files already there keep their encryption.")
    if exp.get("logging") and exp["logging"] != found.get("logging"):
        notes.append("A log of who opens files is turned on. Storing the log costs a little.")
    ours = {s["Sid"]: statement_meaning(s) for s in exp["policy"]["Statement"]}
    there = [(s, s.get("Sid") if isinstance(s.get("Sid"), str) else json.dumps(s.get("Sid")) if s.get("Sid") else None)
             for s in policy_statements(found.get("policy"))]
    dropped = [sid or f"statement {i + 1}" for i, (s, sid) in enumerate(there) if sid not in ours and not UNREAD.puzzles(s)]
    changed = [sid for s, sid in there if sid in ours and statement_meaning(s) != ours[sid]]
    if dropped:
        notes.append(_rules_go([str(d) for d in dropped], "This access rule is removed", "These access rules are removed",
                               ("Whatever uses it can't reach the files any more.", "Whatever uses them can't reach the files any more.")))
    if any(m not in [statement_meaning(s) for s, _ in there] for m in ours.values()):
        notes.append("Only secure connections (HTTPS) work. Very old programs may stop working.")
    if changed:
        notes.append(f"These statements of the bucket policy have a name this tool uses but say something else; its own replace "
                     f"them: {', '.join(changed)}.")
    gone = sorted(set(found.get("lifecycle") or {}) - set(exp["lifecycle"]))
    if gone:
        notes.append(_rules_go([LIFECYCLE.name_text(g) for g in gone], "This cleanup rule is removed", "These cleanup rules are removed",
                               ("Files it used to delete stay.", "Files they used to delete stay.")))
    if retention_days != NEVER:
        notes.append(f"Files are deleted after {day_words(retention_days)}. Files that are already older go too, within about a day.")
    return notes


def _say_versions_go(plan: Plan, found: dict[str, Any]) -> Plan:
    """The plan with a first note that old copies are deleted, when its calls start that or do it sooner."""
    days = _old_version_days(plan.expected)
    if not days or not REMOVALS.versions_go(found.get("lifecycle"), found.get("versioning"), plan.calls):
        return plan
    return replace(plan, notes=(f"Old copies are deleted after {day_words(days)}. That includes the old copies there now, within "
                                "about a day. They can't be brought back.", *plan.notes))


def _tags_lost(tags: dict[str, str], after: dict[str, str]) -> list[str]:
    """The note naming each tag there now that adopting overwrites or removes (names the tool keeps its record under)."""
    lost = [f"{k} goes from {v!r} to {after[k]!r}" if k in after else f"{k} ({v!r}) is removed"
            for k, v in sorted(tags.items()) if after.get(k) != v]
    return [f"Tags under names this tool uses itself change: {'; '.join(lost)}. Every other tag stays."] if lost else []


def _recipe_reads(tags: dict[str, str], region: str, settings: Settings, account_id: str, bucket: str) -> bool:
    """The bucket's tags still say a recipe today's settings rebuild (what check and fix need)."""
    req = request_from_tags(tags, region)
    if req is None or not may_keep_name(req.owner):
        return False
    try:
        build_plan(req, RK.as_written(settings), account_id, name=bucket)
    except PlanRefused:
        return False
    return True


def _adopt_again(target_req: BucketRequest, region: str, found: dict[str, Any], settings: Settings,
                 account_id: str, bucket: str, client: Any) -> Plan:
    """Adopt a managed bucket again: what the person gives, and for the rest each recipe tag still readable
    (storage moves, object lock, old versions, grants and emptying kept as they are); its tags are rewritten."""
    tags, req, parts = found["tags"], target_req, request_parts(found["tags"])
    req = BucketRequest(req.owner or parts.get("owner", ""), req.purpose or parts.get("purpose", ""),
                        req.environment or parts.get("environment", ""),
                        req.sensitivity or parts.get("sensitivity", ""),
                        req.retention_days or parts.get("retention_days", 0), region,
                        tuple(req.folders) or parts.get("folders", ()),
                        transitions=parts.get("transitions", ()),
                        object_lock=parts.get("object_lock", ""), lock_days=parts.get("lock_days", 0),
                        scope=req.scope or parts.get("scope", ""),
                        project=req.project or (parts.get("project", "") if not req.scope else ""),
                        description=req.description or parts.get("description", ""),
                        old_version_days=parts.get("old_version_days", 0), upload_days=parts.get("upload_days", 0))
    target = with_grants(build_plan(req, settings, account_id, name=bucket), tags, settings)
    if TAG_EMPTYING in tags:
        target = emptying(target, tags[TAG_EMPTYING])
    target = _with_folder_days(target, client, found)
    exp = target.expected
    notes = [f"This tool manages it already; its tags are written again as the recipe says (Owner {req.owner}, "
             f"Environment {req.environment}, DataSensitivity {req.sensitivity}, RetentionDays {kept_shown(req.retention_days)})."]
    notes += [f"Its tag named {k!r} stays as a tag of people's own; remove it with Change if it is not wanted "
              f"(tw-s3 change {bucket} --remove-tag {k})."
              for k in sorted(tags) if k not in RESERVED_TAG_KEYS and any(near_key({k: "", r: ""}, r) == k
                                                                          for r in RESERVED_TAG_KEYS)]
    people = {k: v for k, v in _people_tags(tags, settings).items() if k != AS_FOUND.TAG}
    alias = RK.alias_of(settings, region)
    notes += _adoption_notes(found, exp, {**people, **exp["tags"]}, req.retention_days, alias)
    plan = converge(target, found, "adopt", {**people, **exp["tags"]}, notes, client=client, alias=alias)
    return MFA.check(_say_versions_go(plan, found), found)


# ------------------------------------------------------------ fix (from check)

def _delivery_allowed(policy: Any, log: str, bucket: str, prefix: str, account: str) -> bool:
    """Recognize setup and source-scoped delivery grants. Treat uncertain denies conservatively."""
    from .recipe import tls_only_policy

    def values(value):
        return value if isinstance(value, list) else [value]

    def matches_source(conditions):
        facts = {"aws:sourceaccount": account, "aws:sourcearn": f"arn:aws:s3:::{bucket}"}
        for op, terms in conditions.items():
            if op not in ("StringEquals", "ArnEquals", "ArnLike", "StringLike") or not isinstance(terms, dict):
                return False
            for key, expected in terms.items():
                actual = facts.get(key.lower())
                if actual is None:
                    return False
                if op.endswith("Like"):
                    if not any(isinstance(v, str) and "[" not in v and fnmatchcase(actual, v) for v in values(expected)):
                        return False
                elif actual not in values(expected):
                    return False
        return True

    def overlaps_folder(resource):
        # A deny may cover only some of the files S3 will write.
        literal = re.split(r"[*?]", str(resource), maxsplit=1)[0]
        return folder.startswith(literal) or literal.startswith(folder)

    service = "logging.s3.amazonaws.com"
    folder = f"arn:aws:s3:::{log}/{prefix}"
    allowed = False
    if not isinstance(policy, dict):
        return False
    for rule in values(policy.get("Statement")):
        if not isinstance(rule, dict):
            return False
        principal = rule.get("Principal")
        services = values(principal.get("Service")) if isinstance(principal, dict) else values(principal)
        actions = values(rule.get("Action"))
        resources = values(rule.get("Resource"))
        conditions = rule.get("Condition", {})
        if rule.get("Effect") == "Deny":
            if statement_meaning({"Condition": conditions}) in [statement_meaning({"Condition": r["Condition"]})
                                                                for r in tls_only_policy(log)["Statement"]]:
                continue
            if "NotPrincipal" not in rule and "*" not in services and service not in services:
                continue
            if "NotAction" not in rule and not any(fnmatchcase("s3:putobject", str(a).lower()) for a in actions):
                continue
            if "NotResource" in rule or any(overlaps_folder(r) for r in resources):
                return False
        if (rule.get("Effect") != "Allow" or not isinstance(principal, dict) or service not in services
                or not any(str(a).lower() in ("s3:putobject", "s3:*", "*") for a in actions)
                or not any(isinstance(r, str) and r.endswith("*") and folder.startswith(r[:-1]) for r in resources)
                or not isinstance(conditions, dict)):
            continue
        if matches_source(conditions):
            allowed = True
    return allowed


def _check_delivery(client: Any, account: str, bucket: str, logging: dict[str, str]) -> None:
    from .check import signed_out

    log = logging["bucket"]
    try:
        response = client.get_bucket_policy(Bucket=log, ExpectedBucketOwner=account)
        policy = json.loads(response["Policy"])
    except Exception as exc:
        if signed_out(exc):
            raise
        if error_code(exc) != "NoSuchBucketPolicy":
            raise PlanRefused({"logging": f"Cannot read the policy of log bucket {log}. Check that the bucket "
                               "exists and that you can read its policy before repairing access logging."}) from exc
        policy = {}
    if not _delivery_allowed(policy, log, bucket, logging["prefix"], account):
        raise PlanRefused({"logging": f"Cannot confirm that S3 can deliver access logs to {log}/{logging['prefix']}. "
                           "Check the log bucket policy. It must let logging.s3.amazonaws.com write files "
                           "(s3:PutObject) from this bucket to that folder without a rule blocking delivery."})


def plan_fix(client: Any, account_id: str, settings: Settings, bucket: str, region: str,
             found: dict[str, Any] | None = None) -> Plan:
    """The calls that put a managed bucket back as its recipe says. Never applied by check itself."""
    found = found if found is not None else describe(client, bucket, account_id)
    if found["tags"].get(TAG_MANAGED_BY) not in settings.marks:
        # Its recipe tags may still be there (another tool, or a copy), but repairing would take it over.
        raise PlanRefused({"bucket": "this tool repairs only buckets it manages (ManagedBy tag); adopt it first"})
    settings = MARK.as_it_is(settings, found["tags"])
    req = request_from_tags(found["tags"], region)
    if req is None:
        raise PlanRefused({"bucket": "its tags no longer say what it was made from; adopt it again to repair them"})
    target = build_plan(req, settings, account_id, name=bucket)
    target = with_grants(target, found["tags"], settings)
    if TAG_EMPTYING in found["tags"]:  # a bucket being emptied keeps its empty rules
        target = emptying(target, found["tags"][TAG_EMPTYING])
    plan = converge(target, found, "fix", {**_people_tags(found["tags"], settings), **target.expected["tags"]}, client=client,
                    alias=RK.alias_of(settings, region))
    plan = MFA.check(plan, found)
    if any(call.operation == "PutBucketLogging" for call in plan.calls):
        _check_delivery(client, account_id, bucket, plan.expected["logging"])
    return plan


# ------------------------------------------------------------ delete

def half_made(client: Any, account_id: str, settings: Settings, bucket: str, region: str, tags: dict[str, str]) -> bool:
    """Whether this bucket without the ManagedBy tag is one this tool began to make and could not finish: by the undo note of
    that creation, the bucket's tags and the day S3 lists for it (undo.made_this)."""
    from . import undo as UNDO
    from .check import bucket_pages
    folder = UNDO.folder_for(settings.state_dir)
    if tags or not UNDO.made_here(folder, bucket, account_id, region):
        return False        # S3 is asked for its list only when there is a note
    created = next((b.get("CreationDate") for b in bucket_pages(client) if b["Name"] == bucket), None)
    return UNDO.made_this(folder, bucket, account_id, region, tags, created)


def plan_delete(client_for: ClientFor, account_id: str, settings: Settings, bucket: str,
                any_client: Callable[[str, str], Any] | None = None) -> Plan:
    """Delete an empty bucket this tool manages. Anything in it, and the plan is refused.

    any_client(service, region): also refuse while something still uses the bucket (still_in_use.py)."""
    region, client = locate(client_for, settings, bucket, account_id)
    tags = bucket_tags(client, bucket, account_id)
    # A new bucket whose apply stopped before its tags were written is this tool's by its undo note:
    # deleting it is that note's undo.
    unmarked = tags.get(TAG_MANAGED_BY) not in settings.marks
    if unmarked and not half_made(client, account_id, settings, bucket, region, tags):
        raise PlanRefused({"bucket": "this tool deletes only buckets it manages (ManagedBy tag)"})
    held_grants = grants(tags)
    if held_grants:
        n = len(held_grants)
        raise PlanRefused({"grants": f"it still gives access through {n} grant{'' if n == 1 else 's'}; remove "
                                     f"{'it' if n == 1 else 'them'} on its Access card first (tw-s3 revoke on the "
                                     "command line), then delete the bucket"})
    from . import still_in_use as USE
    problems: dict[str, str] = {}
    held = not_empty(client, bucket, account_id, tags)
    if held:
        problems["bucket"] = f"it is not empty: {held[0]}. This tool never deletes objects; {held[1]}"
    use = USE.look(any_client, region, account_id, settings, bucket, tags) if any_client else USE.InUse()
    if use.first:
        problems["in_use"] = f"it is still in use, so end that first: {use.words()}"
    if problems:
        raise PlanRefused(problems)
    req = request_from_tags(tags, region)
    call = Call("DeleteBucket", {"Bucket": bucket, "ExpectedBucketOwner": account_id}, "Delete the empty bucket")
    notes = ("Deleting cannot be undone, and the name becomes free for anyone to take.",
             "Apply checks again that it is empty, and needs the bucket name typed back.",
             *(("It has no ManagedBy tag: this tool made it, by its undo note, in an apply that stopped before the "
                "tags were written.",) if unmarked else ()),
             *(("Object lock does not stop this: the bucket is empty, so no locked version is left in it.",)
               if TAG_OBJECT_LOCK in tags else ()),
             *use.notes)
    return Plan(bucket=bucket, region=region, account_id=account_id, request=req.to_dict() if req else {},
                calls=(call,), expected={"exists": False}, notes=notes, action="delete", before={"tags": tags})


METRICS_ID = "EntireBucket"


def request_metrics_on(client: Any, bucket: str, account_id: str) -> bool:
    """Whether this tool's request-metrics configuration is on for the bucket."""
    try:
        client.get_bucket_metrics_configuration(Bucket=bucket, Id=METRICS_ID, ExpectedBucketOwner=account_id)
        return True
    except Exception as e:
        if error_code(e) in ("NoSuchConfiguration", "NoSuchMetricsConfiguration"):
            return False
        raise


def metrics_calls(bucket: str, account_id: str, on: bool, now: bool) -> tuple[Call, ...]:
    """The one call that turns this tool's request metrics on or off, or none. Apply holds a plan's calls to this too."""
    if on == now:
        return ()
    owner = {"Bucket": bucket, "Id": METRICS_ID, "ExpectedBucketOwner": account_id}
    if on:
        return (Call("PutBucketMetricsConfiguration", {**owner, "MetricsConfiguration": {"Id": METRICS_ID}},
                     f"Turn on request metrics for the whole bucket {bucket}"),)
    return (Call("DeleteBucketMetricsConfiguration", owner, "Turn off request metrics"),)


def plan_metrics(client_for: ClientFor, account_id: str, settings: Settings, bucket: str, on: bool) -> Plan:
    """Turn request metrics on or off for a managed bucket. Turning them on costs money, so the plan
    says how much before anyone confirms it."""
    if not ST.has_request_numbers(bucket):
        raise PlanRefused({"bucket": "request numbers are not offered for S3 Express One Zone buckets. Pick another bucket"})
    region, client = locate(client_for, settings, bucket, account_id)
    tags = bucket_tags(client, bucket, account_id)
    if tags.get(TAG_MANAGED_BY) not in settings.marks:
        raise PlanRefused({"bucket": "this tool turns request metrics on only for buckets it manages"})
    now = request_metrics_on(client, bucket, account_id)
    calls = metrics_calls(bucket, account_id, on, now)
    cost = f"${settings.request_metrics_cents_per_month / 100:.2f}"
    if on:
        notes = (f"Cost: up to about {cost} a month for this bucket (CloudWatch charges for each of the 16 "
                 "request numbers, only for hours with requests). Turning them off stops the charge.",
                 "Numbers appear in CloudWatch about 15 minutes after the first requests; no data is read.")
    else:
        notes = ("Stops the request-metrics charge. Numbers already in CloudWatch stay until they expire.",)
    if not calls:
        notes = (f"Request metrics are already {'on' if on else 'off'}; nothing to do.",)
    req = request_from_tags(tags, region)
    return Plan(bucket=bucket, region=region, account_id=account_id, request=req.to_dict() if req else {},
                calls=calls, expected={"request_metrics": on}, notes=notes, action="metrics",
                before={"request_metrics": now})
