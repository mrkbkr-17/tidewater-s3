"""Why S3 does not copy a bucket's files, in plain words, and how many copies failed.

A rule can read as it should while every copy fails: the role S3 copies with is gone, versioning is off at either end, the
destination is gone, or the key for the copies is in another region or does not work. S3 says none of that on the rule; each
file is only marked FAILED. This looks at those things for the bucket page and tw-s3 copy-jobs, and also at whether the
policy of either end's key shuts the role out, and at object lock on here but not there. Read only, and only for a bucket
that has rules switched on: IAM GetRole, the destination's region and versioning, object lock at both ends, KMS DescribeKey
and GetKeyPolicy (ListGrants when the policy does not let the role in).

A rule an earlier version made may name the copies' key by the alias in the settings (region_keys.py says why a bucket must
not). Its copies work today and stop once the alias is deleted, so it is said apart from the causes, with the command that
sets the same replication again.

S3 counts failed copies (CloudWatch, OperationsFailedReplication, in the source bucket's region) only for a rule with S3
replication metrics on, which cost extra, so the rules this tool makes have none; that is said rather than shown as zero.
The same goes for how far the copies are behind (ReplicationLatency, OperationsPendingReplication, in the destination's
region: each day's highest).
"""

from __future__ import annotations

import json
import shlex
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from fnmatch import fnmatchcase
from typing import Any, Callable

from . import copy_status as FILES
from . import key_health as KEYS
from . import partitions as PARTS
from . import stats as ST
from . import trouble as TR
from .change import bucket_region
from .grants import key_policy_state, policy_statements
from .openness import as_list
from .protection import read_lock
from .recipe import PlanRefused
from .region_keys import is_alias
from .region_off import is_off, reached, region_trouble
from .replication import RULE_ID, describe_replication, replication
from .settings import Settings
from .verify import describe, error_code

PROBLEM = "Replication problem"     # the lines on the bucket page
SETTING = "Replication"             # the difference in a check
WANTED = "rules S3 can copy with"
KEY_SETTING = "Replication key"     # a rule that names the copies' key by its alias: on the page, and the difference in a check
BY_ARN, BY_ALIAS = "the key's own ARN", "the key's alias"
NEEDS_A_LOOK = "Its settings are as the recipe says, but its replication needs a look."
FAILED = "Failed copies"
WAITING = "Copies waiting"
IAM_REGION = "us-east-1"            # IAM is global; its endpoint lives here
S3_SERVICE = "s3.amazonaws.com"
DAYS = 7
LOOKED_AT = 10                      # destinations looked at for one page
ARN = "arn:aws:s3:::"


@dataclass(frozen=True)
class Problem:
    """says: the whole sentence, no full stop. fix: what to do."""

    says: str
    fix: str


@dataclass
class Health:
    """What look found about one bucket's replication: the causes that stop copies, and what could not be looked at."""

    problems: list[Problem] = field(default_factory=list)
    unread: list[str] = field(default_factory=list)     # what could not be looked at, a sentence each
    regions: dict[str, str] = field(default_factory=dict)   # the destinations that answered -> their region
    bad_keys: set[str] = field(default_factory=set)     # the copies' keys that are a cause in problems
    by_alias: list[Problem] = field(default_factory=list)   # copies that work until the key's alias is deleted


def active(config: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The replication rules that are switched on."""
    return [r for r in (config or {}).get("Rules") or [] if r.get("Status") == "Enabled"]


def _dest(rule: dict[str, Any]) -> tuple[str, str]:
    """(bucket, the other account the rule names, or "")."""
    dest = rule.get("Destination") or {}
    return str(dest.get("Bucket") or "").removeprefix(ARN), str(dest.get("Account") or "")


def _again(bucket: str, dest: str) -> str:
    return f"tw-s3 replicate {bucket} {dest}, with the folder and options the rule has now"


def aliases(settings: Settings) -> frozenset[str]:
    """The keys the settings name by an alias: a rule set again names those by their ARN, and no other alias."""
    return frozenset(key for key in settings.kms_keys.values() if is_alias(key))


def _set_again(bucket: str, rule: dict[str, Any]) -> str:
    """The command that plans the rule of this tool as it is now."""
    dest, flt = rule.get("Destination") or {}, rule.get("Filter") or {}
    folder = flt.get("Prefix") or (flt.get("And") or {}).get("Prefix") or rule.get("Prefix") or ""
    kept = dest.get("StorageClass") or "STANDARD"
    words = ["tw-s3", "replicate", bucket, _dest(rule)[0], *(["--folder", folder] if folder else []),
             *(["--storage-class", kept] if kept != "STANDARD" else []),
             *(["--deletes"] if (rule.get("DeleteMarkerReplication") or {}).get("Status") == "Enabled" else [])]
    return shlex.join(words)


def _named_by_alias(bucket: str, rule: dict[str, Any]) -> Problem:
    return Problem(
        f"The rule that copies to {_dest(rule)[0]} names the copies' encryption key by the key's alias. Copies work now, but if "
        "that alias is deleted (deleting the stack in AWS does that), S3 can no longer copy new files",
        "Set replication again with the same answers, on the bucket's page (Set replication) or with "
        f"{_set_again(bucket, rule)} (it shows the plan; add --apply to make the change). The rule then names the key itself. "
        "Copies already made stay as they are.")


def look(client_for: Callable[[str, str], Any], config: dict[str, Any] | None, versioning: str | None, bucket: str, region: str,
         account: str, role_name: str, encryption: dict[str, Any] | None = None,
         off: dict[str, str] | None = None, key_aliases: Collection[str] = ()) -> Health:
    """client_for(service, region). versioning and encryption: the bucket's own, as verify.describe reads them. role_name:
    the role setup makes. off: the opt-in regions found off so far -> AWS's code (a check's own list); a destination there
    is not asked again, and one found off here is added. Never raises for an answer it did not get: that is in unread, and
    the rest still counts. key_aliases: the settings' own (aliases()), to find a rule of this tool that names its key by one."""
    out = Health()
    off = {} if off is None else off
    rules = active(config)
    if not rules:
        return out
    role = str((config or {}).get("Role") or "")
    _role(out, client_for, role, bucket, account, role_name)
    if versioning != "Enabled":
        out.problems.append(Problem("Versioning is off in this bucket, and S3 copies nothing without it",
                                    "The repair plan turns it on."))
    ends: dict[tuple[str, str], list[str]] = {}         # destination -> the keys its copies get
    from_kms = False
    for rule in rules:
        keys = ends.setdefault(_dest(rule), [])
        kms = ((rule.get("SourceSelectionCriteria") or {}).get("SseKmsEncryptedObjects") or {}).get("Status") == "Enabled"
        from_kms = from_kms or kms
        key = ((rule.get("Destination") or {}).get("EncryptionConfiguration") or {}).get("ReplicaKmsKeyID")
        if kms and key and key not in keys:
            keys.append(key)
    if from_kms and (encryption or {}).get("kms_key"):
        _key(out, client_for, encryption or {}, region, account, role, "kms:Decrypt", "The bucket's own KMS key",
             "files encrypted with it are not copied", KEYS.NEW_KEY + ".")
    locked = _locked(out, client_for, bucket, region, account)
    for (dest, other), keys in list(ends.items())[:LOOKED_AT]:
        if other and other != account:
            out.unread.append(f"{dest} is in another account, so its versioning and key are not looked at.")
        elif dest:
            _destination(out, client_for, dest, keys, bucket, region, account, role, locked, off)
    for rule in rules:
        key = ((rule.get("Destination") or {}).get("EncryptionConfiguration") or {}).get("ReplicaKmsKeyID")
        # A key that does not work is a cause above already, and the way out there is the same.
        if rule.get("ID") == RULE_ID and key in key_aliases and key not in out.bad_keys:
            out.by_alias.append(_named_by_alias(bucket, rule))
    if len(ends) > LOOKED_AT:
        out.unread.append(f"Only the first {LOOKED_AT} of {len(ends)} destinations were looked at.")
    return out


def _role(out: Health, client_for: Callable[[str, str], Any], arn: str, bucket: str, account: str, ours: str) -> None:
    bits = arn.split(":", 5)
    if len(bits) != 6 or not bits[5].startswith("role/"):
        return
    name = bits[5].rsplit("/", 1)[1]
    if bits[4] != account:
        out.unread.append("The role S3 copies with is in another account, so it is not looked at.")
        return
    mine = bits[5] == f"role/{ours}"
    setup = "tw-s3 setup --replication shows what it would do; with --apply it "
    try:
        role = client_for("iam", IAM_REGION).get_role(RoleName=name)["Role"]
    except Exception as e:
        if error_code(e) in ("NoSuchEntity", "NoSuchEntityException"):
            out.problems.append(Problem(
                f"The role S3 copies with is gone ({name}), so every copy fails",
                setup + "makes the role again." if mine else
                f"Make the role again in IAM, or set replication again to use this tool's role: {_again(bucket, 'DEST')}."))
        elif TR.trouble_words(error_code(e)) == TR.trouble_words("AccessDenied"):
            out.unread.append("The role S3 copies with could not be looked at (iam:GetRole)" + (
                "; tw-s3 setup gives the tool's role that permission." if mine else
                f": the tool may look only at its own, {ours}."))
        else:
            out.unread.append("The role S3 copies with could not be looked at just now.")
        return
    if not s3_may_use(role.get("AssumeRolePolicyDocument")):
        out.problems.append(Problem(
            f"S3 may not use the role it copies with ({name}): the role's trust does not name S3, so every copy fails",
            setup + "puts the trust back." if mine else f"Let {S3_SERVICE} use the role in IAM (its trust policy)."))


def s3_may_use(trust: Any) -> bool:
    """Whether a role's trust lets S3 take it on. Conditions are not weighed; a trust that cannot be read is no problem."""
    if isinstance(trust, str):
        try:
            trust = json.loads(trust)
        except ValueError:
            return True
    if not isinstance(trust, dict):
        return True
    for st in as_list(trust.get("Statement")):
        who = st.get("Principal")
        services = as_list(who.get("Service")) if isinstance(who, dict) else as_list(who)
        if (st.get("Effect") == "Allow" and {S3_SERVICE, "*"} & set(services)
                and {"sts:assumerole", "sts:*", "*"} & {str(a).lower() for a in as_list(st.get("Action"))}):
            return True
    return False


def _locked(out: Health, client_for: Callable[[str, str], Any], bucket: str, region: str, account: str) -> bool:
    """Whether object lock is on in the bucket itself (also when turned on by hand)."""
    try:
        return read_lock(client_for("s3", region), bucket, account) is not None
    except Exception:
        out.unread.append("Whether object lock is on in this bucket could not be read just now, so it is not compared with the "
                          "destination's.")
        return False


def _destination(out: Health, client_for: Callable[[str, str], Any], dest: str, keys: list[str], bucket: str, region: str,
                 account: str, role: str, locked: bool, off: dict[str, str]) -> None:
    """The bucket's own region says where the destination is; the destination's region is asked only when it can answer:
    not one outside the standard regions (partitions.py), and an opt-in region that is off (region_off.py) once."""
    there = ""
    try:
        there = bucket_region(client_for("s3", region), dest, account)
        if (apart := PARTS.region_refusal(there)) is not None:
            out.unread.append(f"{dest} is not looked at: {apart}.")
            return
        if there in off:
            out.unread.append(f"{dest} is not looked at: {region_trouble(there)}")
            return
        client = client_for("s3", there)
        state = client.get_bucket_versioning(Bucket=dest, ExpectedBucketOwner=account).get("Status")
    except Exception as e:
        if there and is_off(error_code(e), reached(e) or there):
            off[there] = str(error_code(e))
            out.unread.append(f"{dest} is not looked at: {region_trouble(there)}")
            return
        cause = e.__cause__ if isinstance(e, PlanRefused) and e.__cause__ is not None else e
        if error_code(cause) == "NoSuchBucket":
            out.problems.append(Problem(f"The destination is gone: there is no bucket {dest}, so every copy to it fails",
                                        f"Set replication to another bucket, or turn it off: tw-s3 replicate {bucket} DEST|off."))
        elif isinstance(e, PlanRefused):
            out.unread.append(f"{dest} could not be looked at: it belongs to another account, or the tool's role may not read it.")
        else:
            out.unread.append(f"{dest} could not be looked at just now.")
        return
    if state != "Enabled":
        out.problems.append(Problem(f"Versioning is off at the destination ({dest}), so every copy to it fails",
                                    f"Turn it on there: if this tool manages {dest}, its repair plan does."))
    out.regions[dest] = there
    if locked:
        try:
            if read_lock(client, dest, account) is None:
                out.problems.append(Problem(
                    f"Object lock is on in this bucket and off at the destination ({dest}), so the copies to it fail",
                    f"Turn it on there; it can never be turned off again. If this tool manages {dest}: tw-s3 lock {dest}."))
        except Exception:
            out.unread.append(f"Whether object lock is on at {dest} could not be read just now.")
    for key in keys:
        at, _ = KEYS.parts(key)
        what, lost = "The KMS key for the copies", f"files encrypted with a KMS key are not copied to {dest}"
        again = f"Set replication again to use the destination's own key: {_again(bucket, dest)}."
        before = len(out.problems)
        if at and at != there:
            out.problems.append(Problem(f"{what} is in another region ({at}) than the destination ({there}), so {lost}", again))
        else:
            _key(out, client_for, {"algorithm": "aws:kms", "kms_key": key}, there, account, role, "kms:Encrypt", what, lost,
                 again, f" to {dest}")
        if len(out.problems) > before:
            out.bad_keys.add(key)


def _key(out: Health, client_for: Callable[[str, str], Any], enc: dict[str, Any], region: str, account: str, role: str,
         action: str, what: str, lost: str, again: str, to: str = "") -> None:
    """One key S3 copies with: whether it works, and whether its policy lets the role do the one thing it needs."""
    name = what[0].lower() + what[1:] + to
    try:
        found = KEYS.look(lambda r: client_for("kms", r), enc, region, account)
    except Exception:
        out.unread.append(f"{what}{to} could not be looked at just now.")
        return
    if KEYS.counts(found, enc["kms_key"]):     # another account's key that works was somebody's choice
        fix = found.fix or ""
        # A command is copied as it is; KEYS's other way out (a new key in the settings) does not change a rule.
        out.problems.append(Problem(f"{what} is {found.short}, so {lost}",
                                    fix if "aws kms" in fix else f"{fix}." if "AWS KMS" in fix else again))
        return
    if found is not None and found.unread:
        out.unread.append(f"{what}{to} could not be looked at: the tool's role may not read it.")
    if found is None or found.unread or found.foreign or role.split(":", 5)[4:5] != [account]:
        return      # AWS's own key, or a policy (or a role) of another account, which cannot be read from here
    try:
        kms = client_for("kms", region)
        state = key_policy_state(kms, enc["kms_key"], "")
        refused = shut_out(state["policy"], role, account, action) or (
            not let_in(state["policy"], role, account, action) and not _granted(kms, state["key"], role, action))
    except Exception as e:
        why = ("the tool's role may not read its policy" if TR.trouble_words(error_code(e)) == TR.trouble_words("AccessDenied")
               else "its policy could not be read just now")
        out.unread.append(f"Whether the role S3 copies with may use {name} is not known: {why}.")
        return
    if refused:
        out.problems.append(Problem(
            f"{what} refuses the role S3 copies with ({role.rsplit('/', 1)[-1]}): its key policy does not let the role use it, "
            f"so {lost}",
            f"In AWS KMS ({region}), let the role {role} use the key {state['key']}: its key policy must allow {action} and deny "
            "it nowhere (Key users, Add)."))


def _names_role(statement: dict[str, Any], role: str, account: str) -> bool:
    who = statement.get("Principal")
    names = as_list(who.get("AWS")) if isinstance(who, dict) else as_list(who)
    # The account itself hands the choice to IAM, where the replication role has its permissions.
    return bool({role, account, f"arn:aws:iam::{account}:root", "*"} & {str(n) for n in names})


def _covers(statement: dict[str, Any], action: str) -> bool:
    return any(fnmatchcase(action.lower(), str(a).lower()) for a in as_list(statement.get("Action")))


def let_in(policy: Any, role: str, account: str, action: str) -> bool:
    """Whether a key policy may let the role do action. Doubt (a condition, NotPrincipal, NotAction) counts as yes, so a
    key that works is never called a problem."""
    return any(st.get("Effect") == "Allow" and ("NotPrincipal" in st or _names_role(st, role, account))
               and ("NotAction" in st or _covers(st, action)) for st in policy_statements(policy))


def shut_out(policy: Any, role: str, account: str, action: str) -> bool:
    """Whether a key policy surely denies the role action: named, and with no condition."""
    return any(st.get("Effect") == "Deny" and not st.get("Condition") and _names_role(st, role, account)
               and _covers(st, action) for st in policy_statements(policy))


def _granted(kms: Any, key: str, role: str, action: str) -> bool:
    """Whether a grant on the key gives the role what the policy does not."""
    marker = None
    while True:
        page = kms.list_grants(KeyId=key, **({"Marker": marker} if marker else {}))
        if any(g.get("GranteePrincipal") == role and action.removeprefix("kms:") in (g.get("Operations") or [])
               for g in page.get("Grants") or []):
            return True
        marker = page.get("NextMarker") if page.get("Truncated") else None
        if not marker:
            return False


# ------------------------------------------------------------ the check (and so the Buckets list)

def check_entry(entry: dict[str, Any], client_for: Callable[[str, str], Any], client: Any, bucket: str, region: str, account: str,
                role_name: str, found: dict[str, Any], stops: Callable[[Exception], Any],
                off: dict[str, str] | None = None, key_aliases: Collection[str] = ()) -> None:
    """What keeps S3 from copying, as one difference of a check's entry, with each cause and what to do in its message: a
    bucket whose copies all fail is not as it should be, though every setting is as the recipe says. One request
    (GetBucketReplication) for a bucket without rules switched on; the rest only for one that has them. Failed and late
    counts are left to the bucket page and tw-s3 copy-jobs: they do not say that copies fail now. What could not be looked
    at is said and is no difference; only an error that stops the check (a sign-in that ran out) is raised. off: the
    check's opt-in regions that are off (look). A rule that names the copies' key by an alias of key_aliases is a difference
    of its own (KEY_SETTING): its copies work, until the alias is deleted."""
    try:
        config = replication(client, bucket, account)
    except Exception as e:
        if stops(e):
            raise
        entry["message"] += " Its replication could not be looked at" + (
            ": the tool's role may not read it." if TR.trouble_words(error_code(e)) == TR.trouble_words("AccessDenied")
            else " just now.")
        return
    health = look(client_for, config, found.get("versioning"), bucket, region, account, role_name, found.get("encryption"), off,
                  key_aliases)
    if health.unread:
        entry["message"] += f" Part of its replication could not be looked at: tw-s3 copy-jobs {bucket} says what."
    if not health.problems and not health.by_alias:
        return
    n = len(health.problems)
    if n:
        entry["differences"] = [*entry["differences"], {
            "setting": SETTING, "expected": WANTED, "found": f"{n} cause{'' if n == 1 else 's'} that stop{'s' if n == 1 else ''} copies"}]
    if health.by_alias:
        entry["differences"] = [*entry["differences"], {"setting": KEY_SETTING, "expected": BY_ARN, "found": BY_ALIAS}]
    if entry["status"] == "ok":
        entry["status"] = "differs"
        entry["message"] = entry["message"].replace("As the recipe says.", NEEDS_A_LOOK, 1)
    entry["message"] += "".join(f" Replication: {p.says}. {p.fix}" for p in [*health.problems, *health.by_alias])


def not_copied(entry: dict[str, Any]) -> bool:
    """Whether a check's entry says something stops S3 from copying the bucket's files now."""
    return any(isinstance(d, dict) and d.get("setting") == SETTING for d in entry.get("differences") or [])


def only(entry: dict[str, Any]) -> bool:
    """Whether that is all a check's entry has: the settings are as the recipe says, so a repair plan would have no calls."""
    return (entry.get("status") == "differs" and not_copied(entry)
            and all(isinstance(d, dict) and d.get("setting") in (SETTING, KEY_SETTING) for d in entry["differences"]))


def said(entry: dict[str, Any]) -> str:
    """What the check said stops the copies, each cause with what to do (check_entry's sentences), or the few words of the
    difference. Not a rule that names its key by the alias, which comes after them: its copies work."""
    found = next((str(d.get("found")) for d in entry.get("differences") or [] if isinstance(d, dict) and d.get("setting") == SETTING), "")
    message = entry.get("message") if isinstance(entry.get("message"), str) else ""
    causes = message.split(f" {SETTING}: ")[1:]
    n = found.split(" ", 1)[0]
    if causes and n.isdecimal():
        return " ".join(c.strip() for c in causes[:int(n)])
    return f"The check found {found}." if found else ""


def kept(entry: dict[str, Any], plan: Any) -> list[dict[str, Any]]:
    """The replication trouble the last check found, when an applied plan touched neither versioning nor the rules. Versioning
    does not change how a rule names its key."""
    made = {c.operation for c in plan.calls}
    if made & {"PutBucketReplication", "DeleteBucketReplication"}:
        return []
    still = (KEY_SETTING,) if "PutBucketVersioning" in made else (SETTING, KEY_SETTING)
    return [d for d in entry.get("differences") or [] if isinstance(d, dict) and d.get("setting") in still]


# ------------------------------------------------------------ how many failed

def counted(config: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The rules whose failed copies S3 counts. A paused one too: its failures of this week are still there."""
    return [r for r in (config or {}).get("Rules") or []
            if ((r.get("Destination") or {}).get("Metrics") or {}).get("Status") == "Enabled" and r.get("ID") and _dest(r)[0]]


def failed(cloudwatch: Any, config: dict[str, Any] | None, bucket: str, now: datetime) -> dict[str, int]:
    """Failed copies by destination over the last DAYS days, today included."""
    rules = counted(config)
    queries = [ST._query(f"r{i}", "OperationsFailedReplication", {
        "SourceBucket": bucket, "DestinationBucket": _dest(r)[0], "RuleId": r["ID"]}, "Sum") for i, r in enumerate(rules)]
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    got = ST._fetch(cloudwatch, queries, midnight - timedelta(days=DAYS - 1), midnight + timedelta(days=1))
    out: dict[str, int] = {}
    for i, r in enumerate(rules):
        out[_dest(r)[0]] = out.get(_dest(r)[0], 0) + int(sum(got.get(f"r{i}", {}).values()))
    return out


def failed_words(by_dest: dict[str, int]) -> str:
    """The failed copies in words: the total, and the destinations with the most."""
    total = sum(by_dest.values())
    if not total:
        return f"none counted in the last {DAYS} days"
    some = sorted(((n, d) for d, n in by_dest.items() if n), key=lambda x: (-x[0], x[1]))
    where = "" if len(by_dest) == 1 else f" ({', '.join(f'{n:,} to {d}' for n, d in some[:LOOKED_AT])})"
    return f"{total:,} in the last {DAYS} days{where}"


def failed_details(config: dict[str, Any] | None, bucket: str, total: int) -> str:
    """What the number counts, which rules it leaves out, and how to find and copy the files again."""
    rules, on = len((config or {}).get("Rules") or []), len(counted(config))
    said = [] if rules == on else [f"Counted for {on} of {rules} rules: the others have no S3 replication metrics."]
    said.append("S3 counts each file, delete or tag it gave up on, also ones copied since.")
    if total:
        said.append(f"Which files: tw-s3 files {bucket} --replication. Fix the cause, then copy them again: "
                    f"tw-s3 replicate {bucket} DEST --existing.")
    return " ".join(said)


NOT_COUNTED = "Failed copies are not counted here: that needs S3 replication metrics on the rule, which cost extra."


# ------------------------------------------------------------ how far behind

@dataclass(frozen=True)
class Behind:
    """One destination on the last day S3 has numbers for: the most waiting at once, the longest a copy was behind."""

    dest: str
    day: str
    waiting: int
    seconds: int


def behind(cloudwatch_for: Callable[[str], Any], config: dict[str, Any] | None, bucket: str, regions: dict[str, str],
           now: datetime) -> list[Behind]:
    """For each destination whose region is known, by rule with S3 replication metrics that is switched on: today, or
    yesterday when today has none yet. S3 keeps these numbers in the destination's region."""
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    by_region: dict[str, list[tuple[str, str, str]]] = {}
    for i, r in enumerate(counted(config)):
        dest = _dest(r)[0]
        if r.get("Status") == "Enabled" and dest in regions:
            by_region.setdefault(regions[dest], []).append((str(i), dest, r["ID"]))
    found: dict[str, Behind] = {}
    for region, rules in by_region.items():
        queries = [ST._query(f"{kind}{i}", metric, {"SourceBucket": bucket, "DestinationBucket": dest, "RuleId": rule}, "Maximum")
                   for i, dest, rule in rules
                   for kind, metric in (("w", "OperationsPendingReplication"), ("l", "ReplicationLatency"))]
        got = ST._fetch(cloudwatch_for(region), queries, midnight - timedelta(days=1), midnight + timedelta(days=1))
        for i, dest, _ in rules:
            waiting, late = got.get(f"w{i}", {}), got.get(f"l{i}", {})
            if not waiting and not late:
                continue
            day = max([*waiting, *late])
            one = Behind(dest, day, int(waiting.get(day, 0)), int(late.get(day, 0)))
            was = found.get(dest)
            if was is None or (one.seconds, one.waiting) > (was.seconds, was.waiting):
                found[dest] = one
    return sorted(found.values(), key=lambda b: (-b.seconds, b.dest))


def is_late(found: list[Behind]) -> bool:
    """Whether any destination was behind for longer than LATE_HOURS."""
    return any(b.seconds > FILES.LATE_HOURS * 3600 for b in found)


def _for(seconds: int) -> str:
    if seconds < 60:
        return "less than a minute"
    n, unit = (seconds // 60, "minute") if seconds < 3600 else (seconds // 3600, "hour") if seconds < 48 * 3600 else (
        seconds // 86400, "day")
    return f"{n:,} {unit}{'' if n == 1 else 's'}"


def behind_words(found: list[Behind]) -> str:
    """What waits to be copied, per destination, in words."""
    said = []
    for b in found[:LOOKED_AT]:
        if not b.waiting and not b.seconds:
            said.append(f"none to {b.dest} on {b.day}")
        else:
            said.append(f"up to {b.waiting:,} to {b.dest} on {b.day}, the copies up to {_for(b.seconds)} behind"
                        + (" (LATE)" if is_late([b]) else ""))
    return "; ".join(said) or "no numbers from S3 yet"


def behind_details(found: list[Behind], bucket: str) -> str:
    """Where the numbers come from and, when the copies are late, what to do."""
    said = "The highest of that day (UTC), from S3's replication metrics; files, deletes and tags count alike."
    if is_late(found):
        said += (f" S3 copies most files within minutes and large ones within hours, so over {FILES.LATE_HOURS} hours is late. "
                 f"Fix any Replication problem first; with none named, see which files wait: tw-s3 files {bucket} --replication.")
    return said


# ------------------------------------------------------------ all of it, for the bucket page and tw-s3 copy-jobs

def numbers(cloudwatch_for: Callable[[str], Any], config: dict[str, Any] | None, bucket: str, region: str,
            regions: dict[str, str], now: datetime) -> list[tuple[str, str, str]]:
    """(label, value, details) for the failed and the waiting copies, where S3 counts them; empty where it does not."""
    out = []
    if not counted(config):
        return out
    try:
        by_dest = failed(cloudwatch_for(region), config, bucket, now)
        out.append((FAILED, failed_words(by_dest), failed_details(config, bucket, sum(by_dest.values()))))
    except Exception as e:
        out.append((FAILED, TR.why(e), ""))
    if any(_dest(r)[0] in regions for r in active({"Rules": counted(config)})):
        try:
            found = behind(cloudwatch_for, config, bucket, regions, now)
            out.append((WAITING, behind_words(found), behind_details(found, bucket)))
        except Exception as e:
            out.append((WAITING, TR.why(e), ""))
    return out


def report(aws: Any, client: Any, bucket: str, region: str, account: str, role_name: str, now: datetime,
           key_aliases: Collection[str] = ()) -> dict[str, Any]:
    """The bucket's replication for tw-s3 copy-jobs: {on, rules, causes, key_by_alias, numbers, not_seen}. on and rules are
    null when S3 did not say. key_by_alias: a rule that names the copies' key by an alias of key_aliases (look); no cause, as
    its copies work. Never raises: the one-time copies still show."""
    doc: dict[str, Any] = {"on": None, "rules": None, "causes": [], "key_by_alias": [], "numbers": [], "not_seen": []}
    try:
        config = replication(client, bucket, account)
        doc.update(on=bool(active(config)), rules=describe_replication(config))
        if not doc["on"]:
            return doc
        found = describe(client, bucket, account)
    except Exception as e:
        doc["not_seen"].append(f"The bucket's replication could not be looked at: {TR.why(e).rstrip('.')}.")
        return doc
    health = look(aws.client, config, found.get("versioning"), bucket, region, account, role_name, found.get("encryption"),
                  key_aliases=key_aliases)
    doc["causes"] = [{"says": f"{p.says}.", "fix": p.fix} for p in health.problems]
    doc["key_by_alias"] = [{"says": f"{p.says}.", "fix": p.fix} for p in health.by_alias]
    doc["numbers"] = [{"label": label, "value": value, "details": details} for label, value, details in
                      numbers(aws.cloudwatch, config, bucket, region, health.regions, now)]
    doc["not_seen"] = health.unread + ([] if counted(config) else [NOT_COUNTED])
    return doc


def report_text(doc: dict[str, Any], bucket: str) -> list[str]:
    """What tw-s3 copy-jobs prints about the bucket's replication, from report."""
    if doc["rules"] is None:
        return [f"Replication of {bucket}: not known.", *(f"  {u}" for u in doc["not_seen"])]
    lines = [f"Replication of {bucket}: {doc['rules']}"]
    if not doc["on"]:
        return lines + (["  Every rule is paused, so S3 copies nothing new."] if doc["rules"] != "off" else [])
    for p in doc["causes"]:
        lines += [f"  {PROBLEM.upper()}: {p['says']}", f"    What to do: {p['fix']}"]
    if doc["causes"]:
        lines.append("  S3 does not try failed files again by itself. After the fix, copy them again: "
                     f"tw-s3 replicate {bucket} DEST --existing, with the folder and options the rule has now.")
    else:
        lines.append("  Nothing found that keeps S3 from copying new files.")
    for p in doc["key_by_alias"]:
        lines += [f"  {KEY_SETTING.upper()}: {p['says']}", f"    What to do: {p['fix']}"]
    for n in doc["numbers"]:
        lines.append(f"  {n['label']}: {n['value']}" + (f". {n['details']}" if n["details"] else ""))
    lines += [f"  {u}" for u in doc["not_seen"]]
    lines.append(f"  Each file's own state: tw-s3 files {bucket} --replication")
    return lines
