"""Reading and keeping the account's permissions, for "Who can open this bucket".

One read of iam:GetAccountAuthorizationDetails gives every user, group and role with their policies. It is made for the
whole account, not per bucket: with the nightly check, when someone asks again (Check again, tw-s3 who --check-again),
and by tw-s3 who when nothing is kept yet. The kept copy is one file in the state folder, readable by its owner only,
with the time it was read. Never logged: an error is kept as its kind and time only, and redact.py masks the document
wherever a diagnostic would hold it. Disconnect from AWS deletes it.

What a read can end in (the state of the list, "identities" in tw-s3 who --json):
- ready: the account was read. A later read that fails half-way leaves the last whole copy, with failed_at.
- needs_permission: AWS refused the first call. No error: the tool's role was made before it had this right.
- failed: the read did not finish and nothing is kept.

who_opens.py works the answers out; second_check() then asks AWS's own simulator (iam:SimulatePrincipalPolicy) about
those who came out yes or not sure. It can only make an answer more careful: where AWS says something else, not sure;
where AWS says the organization does not allow it, no. A no is never turned into a yes. AWS does not take a bucket's
own policy in for a role, so an access the bucket's rules give is only held against a Deny and the organization.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from typing import Any

from tidewater_toolkit.aws import every_page

from . import access_points as POINTS
from . import levels as LEVELS
from . import who_opens as OPENS
from .express_name import is_express
from .encryption import aws_key, uses_kms
from .grants import Grant
from .levels import NO, UNSURE, YES
from .state import State, is_ahead, iso, parse_iso
from .verify import error_code

FILE = "account-permissions.json"
VERSION = 1             # of the kept file
LIST_VERSION = 1        # of "identities" in tw-s3 who --json
READY, NEEDS_PERMISSION, FAILED = "ready", "needs_permission", "failed"
REFUSED = ("AccessDenied", "AccessDeniedException")
MAX_PAGES = 1000        # 1,000 entries a page: far more than any account has
MAX_SECOND = 100        # identities asked about in the second check, the unsure ones first; the rest is said
OURS = ["User", "Role", "Group", "LocalManagedPolicy"]
AWS_MANAGED = ["AWSManagedPolicy"]
LISTS = ("UserDetailList", "GroupDetailList", "RoleDetailList", "Policies")

# The parts of an entry the answers are worked out from. Everything else (dates, tags, instance profiles, a role's
# last use) is not kept.
KEEP = {
    "UserDetailList": ("Path", "UserName", "UserId", "Arn", "UserPolicyList", "GroupList", "AttachedManagedPolicies",
                       "PermissionsBoundary"),
    "GroupDetailList": ("Path", "GroupName", "GroupId", "Arn", "GroupPolicyList", "AttachedManagedPolicies"),
    "RoleDetailList": ("Path", "RoleName", "RoleId", "Arn", "AssumeRolePolicyDocument", "RolePolicyList",
                       "AttachedManagedPolicies", "PermissionsBoundary"),
    "Policies": ("PolicyName", "Arn", "PolicyVersionList"),
}
# The names of the five answers in --json.
ASKED = {"read": "to_read", "list": "to_list", "add": "to_add", "delete": "to_delete", "settings": "to_change_settings"}
INLINE = ("UserPolicyList", "GroupPolicyList", "RolePolicyList")


class HalfRead(Exception):
    """AWS's list stopped before its end."""


# ------------------------------------------------------------ reading

def _pages(iam: Any, kinds: list[str]) -> Iterator[dict[str, Any]]:
    half = HalfRead("Incomplete account reading")
    for page in every_page(iam.get_account_authorization_details, sent="Marker", more="IsTruncated", most=MAX_PAGES,
                           repeated=half, too_many=half, Filter=kinds, MaxItems=1000):
        if not isinstance(page, dict):
            raise half
        yield page


def _document(doc: Any) -> Any:
    """URL-decoded and read; one that cannot be read stays "unreadable", so nothing is taken as a no from it."""
    return OPENS.document(doc)


def _entry(kind: str, entry: Any) -> Any:
    if not isinstance(entry, dict):
        return OPENS.UNREADABLE         # kept as that: somebody may be missing, and the list says so
    out = {k: entry[k] for k in KEEP[kind] if entry.get(k) is not None}
    if "AssumeRolePolicyDocument" in out:
        out["AssumeRolePolicyDocument"] = _document(out["AssumeRolePolicyDocument"])
    for key in INLINE:
        if isinstance(out.get(key), list):
            out[key] = [{"PolicyName": p.get("PolicyName"), "PolicyDocument": _document(p.get("PolicyDocument"))}
                        if isinstance(p, dict) else OPENS.UNREADABLE for p in out[key]]
    if isinstance(out.get("PolicyVersionList"), list):
        out["PolicyVersionList"] = [{"IsDefaultVersion": True, "Document": _document(v.get("Document"))}
                                    for v in out["PolicyVersionList"]
                                    if isinstance(v, dict) and v.get("IsDefaultVersion") is True]
    return out


def _used(document: dict[str, list[Any]]) -> set[str]:
    """The ARNs of the managed policies somebody has, or is limited by, that are not in the document yet."""
    found: set[str] = set()
    for kind in LISTS[:3]:
        for entry in document[kind]:
            if not isinstance(entry, dict):
                continue
            attached = entry.get("AttachedManagedPolicies")
            found |= {p["PolicyArn"] for p in (attached if isinstance(attached, list) else [])
                      if isinstance(p, dict) and isinstance(p.get("PolicyArn"), str)}
            limit = entry.get("PermissionsBoundary")
            if isinstance(limit, dict) and isinstance(limit.get("PermissionsBoundaryArn"), str):
                found.add(limit["PermissionsBoundaryArn"])
    return found - {p["Arn"] for p in document["Policies"] if isinstance(p, dict) and "Arn" in p}


def read_document(iam: Any) -> dict[str, list[Any]]:
    """The account's users, groups, roles and the managed policies they use. The policies AWS manages come from one
    pass of their own, made once and only as far as needed. Raises what AWS raises, or HalfRead."""
    out: dict[str, list[Any]] = {kind: [] for kind in LISTS}
    for page in _pages(iam, OURS):
        for kind in LISTS:
            rows = page.get(kind)
            if rows is not None and not isinstance(rows, list):
                raise HalfRead("Incomplete account reading")
            out[kind] += [_entry(kind, row) for row in rows or []]
    wanted = {arn for arn in _used(out) if ":iam::aws:policy/" in arn}
    if wanted:
        for page in _pages(iam, AWS_MANAGED):
            for row in page.get("Policies") or []:
                if isinstance(row, dict) and row.get("Arn") in wanted:
                    out["Policies"].append(_entry("Policies", row))
                    wanted.discard(row["Arn"])
            if not wanted:
                break           # one not found stays out: it reads as not sure
    return out


# ------------------------------------------------------------ keeping

def kept(state: State | None, account: str) -> dict[str, Any] | None:
    """What was kept of this account: {state, read_at, seconds, document, failed_at}; None when nothing usable."""
    doc = state._read(FILE) if state is not None else None
    if not isinstance(doc, dict) or doc.get("version") != VERSION or doc.get("account") != account:
        return None
    if doc.get("state") == READY:
        document = doc.get("document")
        try:
            parse_iso(doc.get("read_at") or "")
        except (TypeError, ValueError):
            return None
        if not isinstance(document, dict) or any(not isinstance(document.get(kind), list) for kind in LISTS):
            return None
    elif doc.get("state") not in (NEEDS_PERMISSION, FAILED):
        return None
    return doc


def refresh(state: State | None, aws: Any, account: str, region: str,
            clock: Callable[[], float] | None = None) -> dict[str, Any]:
    """Read the account now and keep it. Never raises for AWS or for a full state folder: what came of it is in the
    answer (the same as kept())."""
    import time
    clock = clock or (state.clock if state is not None else time.time)
    before = kept(state, account)
    begun = clock()
    first = {"version": VERSION, "account": account}
    calls = _Counted()
    try:
        iam = aws.client("iam", region)
        document = read_document(calls.of(iam))
        doc = {**first, "state": READY, "read_at": iso(clock()), "seconds": max(1, round(clock() - begun)),
               "document": document}
    except Exception as e:  # noqa: BLE001 - any failure is a state of the list, never the command's or the check's
        if error_code(e) in REFUSED and calls.made == 1:
            doc = {**first, "state": NEEDS_PERMISSION, "read_at": iso(clock())}     # an earlier copy goes with the right
        elif before is not None and before["state"] == READY:
            doc = {**before, "failed_at": iso(clock())}
        else:
            doc = {**first, "state": FAILED, "failed_at": iso(clock())}
    if state is not None:
        try:
            with state._locked():
                state._write(FILE, doc, compact=True)      # indented, it is about twice the size
        except OSError:
            # The state folder takes no files (keep.StateFolderError): this answer is still used, only not kept.
            pass
    return doc


class _Counted:
    """The IAM client with its calls counted: a refusal of the first call is a missing right, a later one a half read."""

    def __init__(self) -> None:
        self.made = 0

    def of(self, iam: Any) -> Any:
        self._iam = iam
        return self

    def get_account_authorization_details(self, **kw: Any) -> Any:
        self.made += 1
        return self._iam.get_account_authorization_details(**kw)


def forget(folder: Any) -> None:
    """Take the kept copies away (Disconnect from AWS): this account's, and those of the accounts under All accounts."""
    from pathlib import Path
    top = Path(folder).expanduser()
    for path in (top / FILE, *top.glob(f"accounts/*/{FILE}")):
        path.unlink(missing_ok=True)


def days_old(read_at: Any, now: float, stale_hours: int) -> int | None:
    """How many days ago, once the copy is older than the setting stale_check_hours; None while it is not."""
    try:
        age = now - parse_iso(read_at)
    except (TypeError, ValueError):
        return None
    if is_ahead(read_at, now) or age <= stale_hours * 3600:
        return None
    return max(1, int(age // 86400))


# ------------------------------------------------------------ the bucket's side

def key_facts(kms_for: Callable[[str], Any], region: str, encryption: Any) -> dict[str, Any] | None:
    """The bucket's own KMS key as who_opens.bucket_of takes it. What KMS did not give is left out, never empty."""
    if not isinstance(encryption, dict) or not uses_kms(encryption) or aws_key(encryption):
        return None
    named = str(encryption.get("kms_key"))
    out: dict[str, Any] = {"arn": named if named.startswith("arn:") and ":key/" in named else None}
    try:
        parts = named.split(":")
        kms = kms_for(parts[3] if len(parts) > 5 and parts[3] else region)
        about = kms.describe_key(KeyId=named)["KeyMetadata"]
        out.update(arn=about["Arn"], manager=about.get("KeyManager"))
    except Exception:  # noqa: BLE001 - another account's key, or no right to it: its rules are not known
        return out
    if out["manager"] == "AWS":
        return out
    try:
        out["policy"] = json.loads(kms.get_key_policy(KeyId=out["arn"], PolicyName="default")["Policy"])
    except Exception:  # noqa: BLE001 - as above
        return out
    try:
        grants: list[Any] = []
        marker, seen = None, set()
        while True:
            page = kms.list_grants(KeyId=out["arn"], **({"Marker": marker} if marker else {}))
            grants += page["Grants"]
            if not page.get("Truncated"):
                break
            marker = page.get("NextMarker")
            if not marker or marker in seen:
                raise HalfRead("Incomplete account reading")
            seen.add(marker)
        out["grants"] = grants
    except Exception:  # noqa: BLE001 - grants not read: who_opens then says not sure, never no
        out["grants"] = None
    return out


def point_facts(control_for: Callable[[str], Any], account: str, region: str, bucket: str) -> tuple[Any, list[dict[str, Any]]]:
    """(the bucket's access points for who_opens.bucket_of, [{name, public}]: AWS's own word on whether a point's
    policy is open to anyone, null when it was not given). Points that could not be listed: "unreadable"."""
    try:
        control = control_for(region)
        listed = POINTS.list_points(control, account, bucket)
    except Exception:  # noqa: BLE001 - not known, so nobody's no is sure
        return OPENS.UNREADABLE, []
    points, shown = [], []
    for item in listed:
        name = item["name"]
        try:
            found = POINTS.read_point(control, account, region, name)
            if not found["exists"]:
                continue                # removed since the list was read
            points.append({"name": name, "arn": item["arn"] or POINTS.point_arn(region, account, name),
                           "network": found["network"], "policy": found["policy"]})
        except Exception:  # noqa: BLE001 - a point without its policy reads as not sure
            points.append({"name": name, "arn": item["arn"] or POINTS.point_arn(region, account, name),
                           "network": item["network"]})
        public = None
        try:
            answer = control.get_access_point_policy_status(AccountId=account, Name=name)
            public = (answer.get("PolicyStatus") or {}).get("IsPublic")
        except Exception as e:  # noqa: BLE001 - only a second word on the point
            public = False if error_code(e) == "NoSuchAccessPointPolicy" else None
        shown.append({"name": name, "public": public if isinstance(public, bool) else None})
    return points, shown


def bucket_facts(aws: Any, account: str, region: str, name: str, found: dict[str, Any], acl: Any,
                 keys: dict[tuple[str, str], Any] | None = None) -> tuple[OPENS.Bucket, dict[str, Any] | None, list[dict[str, Any]]]:
    """(the bucket as who_opens takes it, its key's facts, its access points for the page), from what was read of it.
    keys: kept by the caller over many buckets, so a key that several of them use is read once."""
    encryption = found.get("encryption")
    at = (region, str(encryption.get("kms_key") if isinstance(encryption, dict) else ""))
    if keys is not None and at in keys:
        key = keys[at]
    else:
        key = key_facts(lambda r: aws.client("kms", r), region, encryption)
        if keys is not None and key is not None:
            keys[at] = key
    # Listing the access points of a high-speed bucket is a permission of its own, which the role does not have: the page says so.
    points, shown = ([], []) if is_express(name) else point_facts(lambda r: aws.client("s3control", r), account, region, name)
    return OPENS.bucket_of(name, account, found, region=region, key=key, points=points, acl=acl), key, shown


# ------------------------------------------------------------ the second check

# Condition keys who_opens settles by itself, or counts as the caller's choice: AWS's simulator is not told them, so
# where it says one is missing, its answer is no other opinion.
SETTLED = OPENS.CHOICE_KEYS | OPENS.NETWORK_KEYS | frozenset((
    "aws:principalarn", "aws:principalaccount", "aws:principaltype", "aws:principalisawsservice", "aws:username", "aws:userid",
    "aws:resourceaccount", "s3:resourceaccount", "s3:dataaccesspointarn", "s3:dataaccesspointaccount",
    "s3:accesspointnetworkorigin"))
SERVICE_LINKED = "/aws-service-role/"       # organization policies do not limit these roles


def _simulate(iam: Any, arn: str, actions: list[str], resource: str) -> dict[str, dict[str, Any]]:
    """AWS's answer per action (lower case)."""
    out: dict[str, dict[str, Any]] = {}
    marker, seen = None, set()
    while True:
        page = iam.simulate_principal_policy(
            PolicySourceArn=arn, ActionNames=actions, ResourceArns=[resource],
            ContextEntries=[{"ContextKeyName": "aws:SecureTransport", "ContextKeyValues": ["true"], "ContextKeyType": "boolean"}],
            **({"Marker": marker} if marker else {}))
        for r in page["EvaluationResults"]:
            out[str(r["EvalActionName"]).lower()] = r
        if not page.get("IsTruncated"):
            return out
        marker = page.get("Marker")
        if not marker or marker in seen:
            raise HalfRead("Incomplete account reading")
        seen.add(marker)


def _weigh(answer: dict[str, Any], results: list[dict[str, Any] | None], own_role: bool) -> dict[str, Any]:
    """One answer after AWS's word on its actions. own_role: the role asked about is the identity itself."""
    given = [r for r in results if isinstance(r, dict)]
    if not given or len(given) != len(results):
        return answer
    missing = [{str(k).lower() for k in r.get("MissingContextValues") or []} for r in given]
    blocked = [(r.get("OrganizationsDecisionDetail") or {}).get("AllowedByOrganizations") is False for r in given]
    if all(blocked):
        if own_role and not answer["access_point"] and not any(missing):
            return {**answer, "answer": NO, "reason": None, "unsure": None, "second": "organization"}
        return {**answer, "answer": UNSURE, "unsure": OPENS.ORGANIZATION, "second": "organization"}
    if answer["answer"] != YES or answer["access_point"] or not own_role:
        return answer                   # not sure stays not sure
    left = [r for r, stop in zip(given, blocked) if not stop]
    said = {r.get("EvalDecision") for r in left}
    if "allowed" in said or any(m and m <= SETTLED for m in missing):
        return {**answer, "second": "agrees"} if "allowed" in said else answer
    # A role's or user's bucket-policy allow is not in AWS's answer, so only a Deny speaks against it.
    if answer["reason"] == OPENS.OWN or said == {"explicitDeny"}:
        return {**answer, "answer": UNSURE, "unsure": OPENS.PATTERN, "second": "differs"}
    return answer


def _second(iam: Any, row: dict[str, Any], arn: str, bucket: str, own_role: bool) -> dict[str, Any]:
    answers = dict(row["answers"])
    asked = [cap for cap in LEVELS.ACTIONS if answers[cap]["answer"] in (YES, UNSURE)]
    groups: dict[str, list[str]] = {}
    for cap in asked:
        on_files = LEVELS.ACTIONS[cap][0].lower() in LEVELS.OBJECT_ACTIONS
        where = f"arn:aws:s3:::{bucket}" + (f"/{answers[cap]['folder'] or ''}*" if on_files else "")
        groups.setdefault(where, []).append(cap)
    for where, caps in groups.items():
        found = _simulate(iam, arn, [a for cap in caps for a in LEVELS.ACTIONS[cap]], where)
        for cap in caps:
            answers[cap] = _weigh(answers[cap], [found.get(a.lower()) for a in LEVELS.ACTIONS[cap]], own_role)
    return OPENS.remade(row, answers)


def second_check(iam: Any, bucket: str, rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], str]:
    """(the rows after AWS's own answer, how far it came: done, partly, not_allowed). Only rows with a yes or a not
    sure are asked about. Without the right nothing changes. A high-speed bucket is not asked about ("not_made"): its sessions are
    not the file actions asked here."""
    out = list(rows)
    if is_express(bucket):
        return out, "not_made"
    sign_in = next((r["arn"] for r in rows if r["kind"] == "role" and r.get("sign_in")), "")

    def open_(row: dict[str, Any]) -> bool:
        return any(a["answer"] in (YES, UNSURE) for a in row["answers"].values())
    todo = []
    for i, row in enumerate(rows):
        if not open_(row) or row.get("outside") or str(row.get("path") or "").startswith(SERVICE_LINKED):
            continue
        if row.get("source") == "identity_center":
            if row["kind"] == "person" and sign_in:
                todo.append((i, sign_in, False))    # their sign-in role is not known: any one shows the organization's limits
        elif row.get("arn"):
            todo.append((i, row["arn"], True))
    todo.sort(key=lambda t: not rows[t[0]]["unsure"])       # the unsure ones first
    state = "done" if len(todo) <= MAX_SECOND else "partly"
    for n, (i, arn, own_role) in enumerate(todo[:MAX_SECOND]):
        try:
            out[i] = _second(iam, rows[i], arn, bucket, own_role)
        except Exception as e:  # noqa: BLE001 - the answers stand as they were worked out here
            code = error_code(e)
            if code in REFUSED:
                state = "partly" if n else "not_allowed"
                break
            state = "partly"
            if code != "NoSuchEntity":      # gone since the account was read; anything else: AWS is busy or away
                break
    # Only this account's roles: another account's may have the same name, and its answers are not known here.
    by_name = {r["name"]: r for r in out if r["kind"] == "role" and not r.get("outside")}
    for i, row in enumerate(out):           # a group from Identity Center is its sign-in role
        if row["kind"] == "group" and row.get("source") == "identity_center" and row.get("role") in by_name:
            out[i] = OPENS.remade(row, by_name[row["role"]]["answers"])
    return out, state


# ------------------------------------------------------------ the list

def _outside(grant: Grant) -> dict[str, Any]:
    """A grant to another account, or somebody there: that account's own permissions have to allow it too."""
    level, partial = LEVELS.of_grant(grant.mode)
    kind = {"root": "account", "user": "user"}.get(grant.principal.split(":")[5].split("/")[0], "role")
    name = grant.account if kind == "account" else grant.principal.rsplit("/", 1)[-1]
    return {"kind": kind, "name": name, "arn": grant.principal, "outside": True, "level": None, "partial": "",
            "level_if": level, "partial_if": partial, "unsure": True, "reason": OPENS.ADDED_HERE,
            "folder": grant.folder or None, "answers": {}}


def _granted(grant: Grant) -> dict[str, Any]:
    """A grant as a row, when only the bucket's own rules were read."""
    level, partial = LEVELS.of_grant(grant.mode, grant.is_identity)
    kind = "person" if grant.is_person else "group" if grant.is_group else grant.principal.split(":")[5].split("/")[0]
    name = grant.user_name or grant.group_id or grant.principal.rsplit("/", 1)[-1]
    return {"kind": kind, "name": name, **({} if grant.is_identity else {"arn": grant.principal}), "level": level,
            "partial": partial, "level_if": level, "partial_if": partial, "unsure": False, "reason": OPENS.ADDED_HERE,
            "folder": grant.folder or None, "answers": {},
            **({"source": "identity_center"} if grant.is_identity else {})}


def status_of(row: dict[str, Any]) -> str:
    """can, not_sure or cannot. Somebody who only sees the file names is on the list too."""
    names = (row["answers"].get("list") or {}).get("answer")
    if row["level"] or (names == YES and not row["level_if"]):
        return "can"
    return "not_sure" if row["level_if"] or names == UNSURE else "cannot"


def _shown(row: dict[str, Any]) -> dict[str, Any]:
    """One row as --json gives it."""
    answers = row["answers"]
    # What a row's reason, policy and folder are told from: the widest answer that counts.
    main = next((answers[c] for want in (YES, UNSURE) for c in ("settings", "read", "add", "delete", "list")
                 if c in answers and answers[c]["answer"] == want), {})
    own = next((a["policy"] for a in answers.values() if a["answer"] != NO and a["policy"]), None)
    puzzles = [answers[c]["unsure"] for c in ("read", "add", "delete", "settings", "list") if c in answers and answers[c]["unsure"]]
    out = {"name": row["name"], "kind": row["kind"], "status": status_of(row), "level": row["level"], "limited": row["partial"],
           "level_if": row["level_if"], "limited_if": row["partial_if"], "reason": row["reason"] or main.get("reason"),
           "policy": own, "why_unsure": puzzles[0] if puzzles else "other_account" if row.get("outside") else None,
           "only_folder": row.get("folder") or main.get("folder"), "needs_network": any(a["network"] for a in answers.values()),
           "key_stops": any(a["key"] == "stops" for a in answers.values()),
           "answers": {ASKED[cap]: a["answer"] for cap, a in answers.items()}}
    for key in ("arn", "source", "sign_in", "role", "used_by"):
        if row.get(key):
            out[key] = row[key]
    if row["kind"] == "group" and "people" in row:
        out["people_count"] = len(row["people"])
    return out


def _in_policy(doc: dict[str, Any], grants: list[Grant]) -> list[Grant]:
    """The grants whose statements are in the policy now (reach_from marks one that is missing with a note)."""
    missing = {(e.get("principal"), e.get("where")) for e in doc["entries"] if e["source"] == "grant" and e.get("note")}
    return [g for g in grants if (g.principal, g.folder or "all objects") not in missing]


def _extra(grants: list[Grant], bucket: OPENS.Bucket) -> list[dict[str, Any]]:
    """People from Identity Center given access here (they are no users of the account), and other accounts."""
    people = sorted({g.user_name for g in grants if g.is_person})
    return [OPENS.signed_in_person(name, bucket) for name in people] + [
        _outside(g) for g in grants if not g.is_identity and g.account != bucket.account]


def _groups(settings: Any, grants: list[Grant], document: dict[str, Any]) -> dict[str, str]:
    """Identity Center groups and their sign-in roles: Settings > S3 > Groups, and those a grant here names."""
    out = dict(settings.group_roles)
    for g in grants:
        if not g.is_group or g.sign_in_role in out.values():
            continue
        role = g.sign_in_role or next((r["RoleName"] for r in document["RoleDetailList"] if isinstance(r, dict) and any(
            str(r.get("RoleName", "")).startswith(f"{OPENS.SSO_ROLE}{name}_") for name in g.permission_sets)), "")
        if role not in out.values() or not role:
            out[g.group_id] = role
    return out


def listing(aws: Any, account: str, settings: Any, doc: dict[str, Any], seen: dict[str, Any], state: State | None,
            again: bool = False) -> dict[str, Any]:
    """"identities" of tw-s3 who --json: everyone who can open the bucket, or might. doc and seen: what
    reach.who_can_reach answered and read. again: read the account now, whatever is kept."""
    import time
    now = (state.clock if state is not None else time.time)()
    copy = None if again else kept(state, account)
    if copy is None or copy["state"] != READY:      # nothing to show yet: the right may be there by now
        copy = refresh(state, aws, account, settings.default_region)
    grants = _in_policy(doc, seen["grants"])
    out: dict[str, Any] = {"version": LIST_VERSION, "state": copy["state"], "read_at": copy.get("read_at"),
                           "failed_at": copy.get("failed_at"), "seconds": copy.get("seconds"), "days_old": None,
                           "complete": False, "looked": 0, "cannot_open": None, "second_check": "not_made", "key_rules": None,
                           "access_points": []}
    if copy["state"] != READY:
        rows = [_shown(_granted(g) if g.is_identity or g.account == account else _outside(g)) for g in grants]
    else:
        out["days_old"] = days_old(copy["read_at"], now, settings.stale_check_hours)
        found, region = seen["found"], doc["region"]
        bucket, key, out["access_points"] = bucket_facts(aws, account, region, doc["bucket"], found, seen["acl"])
        if key is not None:
            owner = (key["arn"] or str(found["encryption"].get("kms_key"))).split(":")
            out["key_rules"] = {"other_account": len(owner) > 5 and owner[4] != account,
                                "rules_known": key.get("manager") == "AWS" or "policy" in key}
        answer = OPENS.who_can_open(bucket, copy["document"], _groups(settings, grants, copy["document"]))
        everyone = answer["identities"] + answer["groups"] + _extra(grants, bucket)
        checked, out["second_check"] = second_check(_iam(aws, settings), doc["bucket"], everyone)
        rows = [r for r in map(_shown, checked) if r["status"] != "cannot"]
        out["complete"], out["looked"] = answer["complete"], len(answer["identities"])
        # The first rows of the answer are the account's own users and roles, in the same order.
        out["cannot_open"] = sum(status_of(r) == "cannot" for r in checked[:out["looked"]])
    kinds = {"group": 1, "account": 3}
    rows.sort(key=lambda r: (r["status"] != "not_sure", kinds.get(r["kind"], 0 if r["kind"] != "role" else 2), r["name"].lower()))
    out["totals"] = counts(rows)
    out["rows"] = rows
    return out


def _iam(aws: Any, settings: Any) -> Any:
    try:
        return aws.client("iam", settings.default_region)
    except Exception:  # noqa: BLE001 - second_check then finds it cannot ask
        return None


def counts(rows: list[dict[str, Any]]) -> dict[str, int]:
    """The five numbers over the list, worked out once: Can open it, Can read, Can write, Admin, Not sure."""
    sure = [r for r in rows if r["status"] == "can"]
    return {"can_open": len(sure), "can_read": sum(r["level"] in ("read", "read-write", "admin") for r in sure),
            "can_write": sum(r["level"] in ("write", "read-write", "admin") for r in sure),
            "admin": sum(r["level"] == "admin" for r in sure), "not_sure": len(rows) - len(sure)}
