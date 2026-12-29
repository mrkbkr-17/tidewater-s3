"""Network-only access: a managed bucket reached only from named VPC endpoints or VPCs.

The rule is recorded in one bucket tag (TwNetwork, like `vpce:vpce-0a1b2c3d4e5f60718` or `vpc:vpc-0a1b... vpc-...`)
and kept in the bucket's policy as one Deny statement (Sid TwNetworkOnly) that every plan rebuilding the policy keeps
(grants.policy). It refuses every S3 request that does not come through one of the named endpoints (aws:SourceVpce)
or VPCs (aws:SourceVpc), with fixed exceptions so it can never lock out:

- the tool's own role (role_name), so tw-s3 can always read the bucket and undo the rule (`tw-s3 network NAME any`);
- the backup role and the replication role (their ARN from the settings, else their name in this account);
- AWS services acting as themselves (aws:PrincipalIsAWSService), such as S3 access-log delivery and inventory.

Deny statements never make a bucket public, so Block Public Access and the other guardrails are unchanged.
The setting network_default gives new buckets a rule by data sensitivity (off by default).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from . import tags as TAGS
from .plan import Call, Plan, same
from .recipe import PlanRefused, TAG_MANAGED_BY

TAG_NETWORK = "TwNetwork"
SID = "TwNetworkOnly"
KINDS = {"vpce": "aws:SourceVpce", "vpc": "aws:SourceVpc"}
KIND_WORDS = {"vpce": "VPC endpoint", "vpc": "VPC"}
ID_RE = {"vpce": re.compile(r"vpce-[0-9a-f]{8,17}"), "vpc": re.compile(r"vpc-[0-9a-f]{8,17}")}
EXAMPLE = {"vpce": "vpce-0a1b2c3d4e5f60718", "vpc": "vpc-0a1b2c3d4e5f60718"}
MAX_IDS = 10            # a tag value holds at most 256 characters: 10 ids of 22 fit with room to spare
CHOICES = ("only", "any")
PLAN_OPS = ("PutBucketTagging", "PutBucketPolicy")


@dataclass(frozen=True)
class Rule:
    """One bucket's network rule: the only VPC endpoints, or the only VPCs, its files may be reached from."""

    kind: str                 # vpce or vpc
    ids: tuple[str, ...]      # sorted, no repeats

    @classmethod
    def parse(cls, kind: str, ids: Any) -> "Rule":
        """From what a person typed: ids as a list, or one text with commas or spaces between them."""
        if kind not in KINDS:
            raise PlanRefused({"kind": "vpce (VPC endpoints) or vpc (VPCs)"})
        items = ids if isinstance(ids, (list, tuple)) else [ids]
        found: list[str] = []
        for item in items:
            for one in re.split(r"[,\s]+", str(item or "").strip()):
                if not one:
                    continue
                one = one.lower()
                if not ID_RE[kind].fullmatch(one):
                    raise PlanRefused({kind: f"{one!r} is not a {KIND_WORDS[kind]} id, like {EXAMPLE[kind]}"})
                if one not in found:
                    found.append(one)
        if not found:
            raise PlanRefused({kind: f"name at least one {KIND_WORDS[kind]}, like {EXAMPLE[kind]}"})
        if len(found) > MAX_IDS:
            raise PlanRefused({kind: f"at most {MAX_IDS} {KIND_WORDS[kind]}s; name fewer"})
        return cls(kind, tuple(sorted(found)))

    @classmethod
    def from_tag(cls, value: str) -> "Rule":
        """The rule kept in the bucket's tag. Refused when the text is not exactly what tag writes, so a tag changed by hand
        is never half read."""
        kind, sep, rest = str(value).partition(":")
        try:
            rule = cls.parse(kind, rest.split(" ")) if sep and kind in KINDS else None
        except PlanRefused:
            rule = None
        if rule is None or rule.tag != value:
            raise PlanRefused({"network": f"the network rule's tag ({TAG_NETWORK}) was changed by hand; set it again "
                                          "with tw-s3 network NAME only, or any"})
        return rule

    @property
    def tag(self) -> str:
        """The rule as the bucket's tag keeps it, like vpce:ID ID; from_tag reads it back."""
        return f"{self.kind}:{' '.join(self.ids)}"

    @property
    def words(self) -> str:
        """The rule in a few words for pages and plans: only from VPC endpoint ... ."""
        what = KIND_WORDS[self.kind] + ("s" if len(self.ids) > 1 else "")
        return f"only from {what} {', '.join(self.ids)}"


def rule_of(tags: dict[str, str]) -> Rule | None:
    """The bucket's recorded rule, None when it has none; PlanRefused when the tag was changed by hand."""
    value = tags.get(TAG_NETWORK)
    return None if value is None else Rule.from_tag(value)


def exempt_arns(account: str, settings: Any) -> list[str]:
    """The roles the rule never refuses: the tool's, the backup role and the replication role."""
    out = [f"arn:aws:iam::{account}:role/{settings.role_name}",
           settings.backup_role_arn or f"arn:aws:iam::{account}:role/{settings.backup_role_name}",
           settings.replication_role_arn or f"arn:aws:iam::{account}:role/{settings.replication_role_name}"]
    return list(dict.fromkeys(out))


def _as_stored(values: list[str]) -> str | list[str]:
    """S3 keeps a one-item condition list as a plain string (["vpc-..."] is read back as
    "vpc-...", and every check would say the rule differed), so a single value is written the way S3 keeps it."""
    return values[0] if len(values) == 1 else values


def statement(bucket: str, rule: Rule, account: str, settings: Any) -> dict[str, Any]:
    """Deny every S3 request to the bucket that is not from the rule's endpoints or VPCs, except the fixed roles and
    AWS services. All three conditions must hold for the deny to apply."""
    return {"Sid": SID, "Effect": "Deny", "Principal": "*", "Action": "s3:*",
            "Resource": [f"arn:aws:s3:::{bucket}", f"arn:aws:s3:::{bucket}/*"],
            "Condition": {"StringNotEquals": {KINDS[rule.kind]: _as_stored(list(rule.ids))},
                          "ArnNotLike": {"aws:PrincipalArn": _as_stored(exempt_arns(account, settings))},
                          "BoolIfExists": {"aws:PrincipalIsAWSService": "false"}}}


def statement_for(bucket: str, tags: dict[str, str], account: str, settings: Any) -> dict[str, Any] | None:
    """The policy statement that holds the network rule in these tags, None when they hold none."""
    rule = rule_of(tags)
    return statement(bucket, rule, account, settings) if rule else None


def check_default(given: Any, sensitivities: tuple[str, ...]) -> dict[str, str]:
    """The setting network_default: {sensitivity = "vpce:ID[,ID]" or "vpc:ID[,ID]"}; returns it as tag values.
    Raises ValueError with plain words."""
    if not isinstance(given, dict):
        raise ValueError('network_default must be a table, like restricted = "vpce:vpce-0a1b2c3d4e5f60718"')
    out = {}
    for key, value in given.items():
        if key not in sensitivities:
            raise ValueError(f"network_default: {key!r} is not one of the sensitivities ({', '.join(sensitivities)})")
        kind, sep, rest = str(value).partition(":")
        try:
            if not isinstance(value, str) or not sep:
                raise PlanRefused({"network_default": ""})
            out[key] = Rule.parse(kind.strip(), rest).tag
        except PlanRefused:
            raise ValueError(f'network_default.{key} must be "vpce:" or "vpc:" and up to {MAX_IDS} ids, like '
                             f'"vpce:{EXAMPLE["vpce"]}"') from None
    return out


def default_rule(settings: Any, sensitivity: str) -> Rule | None:
    """A new bucket's rule from the setting network_default (none by default)."""
    value = (getattr(settings, "network_default", None) or {}).get(sensitivity)
    if not value:
        return None
    kind, _, rest = value.partition(":")
    return Rule.parse(kind, rest)


def _network_statements(policy: Any) -> list[dict[str, Any]]:
    rows = policy.get("Statement") if isinstance(policy, dict) else None
    if not isinstance(rows, list):
        rows = [rows]
    return [row for row in rows if isinstance(row, dict) and row.get("Sid") == SID]


def describe_rule(tags: dict[str, str], policy: dict[str, Any] | None = None, *,
                  bucket: str = "", account: str = "", settings: Any = None) -> str:
    """For the bucket page and `tw-s3 network NAME`: "any network", "only from VPC endpoint vpce-...", or what is
    wrong with it."""
    try:
        rule = rule_of(tags)
    except PlanRefused:
        return "changed by hand (the TwNetwork tag); tw-s3 check reports it"
    statements = _network_statements(policy)
    if rule is None:
        return "any network" + (" (a TwNetworkOnly statement is in the policy without its record; tw-s3 check "
                                "reports it)" if statements else "")
    if not statements:
        return rule.words + " (recorded, but missing from the policy; tw-s3 check repairs it)"
    if settings is not None and not same(statements, [statement(bucket, rule, account, settings)]):
        return f"policy differs from the recorded rule ({rule.words}); run tw-s3 check"
    return rule.words


def warnings(rule: Rule) -> list[str]:
    """What stops working, in plain words, for the plan."""
    out = [f"Every request to the bucket not made {rule.words} is refused: reading, writing and listing objects, and "
           "reading or changing its settings.",
           "What stops working from outside that network: downloads and uploads in the AWS console, tw-s3 files, get, "
           "put and link on a person's own sign-in, share links opened from home or a phone, apps and services running "
           "outside it, and people working from home or travelling unless their connection comes in through it.",
           "Never refused, so this can always be undone with tw-s3 network NAME any: the tool's own role, the backup "
           "and replication roles, and AWS services acting as themselves (such as access-log delivery)."]
    if rule.kind == "vpc":
        out.append("S3 sees the VPC only for requests through a VPC endpoint for S3 in it; a VPC without one reaches "
                   "S3 over the internet and is refused too.")
    return out


def plan_network(aws: Any, account: str, settings: Any, bucket: str, choice: str,
                 vpce: Any = (), vpc: Any = ()) -> Plan:
    """The plan of tw-s3 network and the bucket page: finds the bucket, then network_plan makes the calls. Changes nothing."""
    request = check_request(choice, vpce, vpc)   # refuse a bad request before reaching AWS
    from .change import locate
    region, client = locate(aws.s3, settings, bucket, account)
    return network_plan(client, account, settings, bucket, region, request)


def check_request(choice: str, vpce: Any = (), vpc: Any = ()) -> dict[str, Any]:
    """What was asked for (choice, kind, ids), checked before AWS is asked anything. Refused with the field that is wrong."""
    if choice not in CHOICES:
        raise PlanRefused({"choice": "only (with --vpce or --vpc) or any"})
    has = {k: v for k, v in (("vpce", vpce), ("vpc", vpc)) if v not in (None, "", (), [])}
    if choice == "any":
        if has:
            raise PlanRefused({"choice": "any takes no VPC endpoints or VPCs"})
        return {"choice": "any"}
    if len(has) != 1:
        raise PlanRefused({"vpce": "give VPC endpoints (--vpce) or VPCs (--vpc), not both" if has else
                                   f"name the VPC endpoints (--vpce {EXAMPLE['vpce']}) or VPCs (--vpc)"})
    (kind, ids), = has.items()
    rule = Rule.parse(kind, ids)
    return {"choice": "only", "kind": rule.kind, "ids": list(rule.ids)}


def network_plan(client: Any, account: str, settings: Any, bucket: str, region: str,
                 request: dict[str, Any]) -> Plan:
    """Also rebuilt at apply: what changed since the plan was made refuses it."""
    from .grants import delegate_of, grants, policy, policy_call
    from .policy_size import near
    from . import unread as UNREAD
    from .verify import describe
    kind = request.get("kind")
    request = check_request(request.get("choice", ""), request.get("ids") if kind == "vpce" else (),
                       request.get("ids") if kind == "vpc" else ())
    found = describe(client, bucket, account)
    tags = dict(found["tags"])
    if tags.get(TAG_MANAGED_BY) not in settings.marks:
        raise PlanRefused({"bucket": "the network rule is set only on a managed bucket (adopt it first)"})
    try:
        old_rule = rule_of(tags)
    except PlanRefused:
        old_rule = None          # changed by hand: replaced (only) or removed (any), and said so
        hand = True
    else:
        hand = False
    rule = Rule(request["kind"], tuple(request["ids"])) if request["choice"] == "only" else None
    new_tags = dict(tags)
    if rule and "TwScan" in tags:
        raise PlanRefused({"bucket": "the network rule would block upload scanning"})
    if rule:
        new_tags[TAG_NETWORK] = rule.tag
    else:
        new_tags.pop(TAG_NETWORK, None)
    TAGS.check_room(new_tags, "bucket", "the network rule")
    items = grants(tags)
    delegate = delegate_of(tags, account)
    want = policy(bucket, items, delegate, statement(bucket, rule, account, settings) if rule else None, tags)
    want, unread = UNREAD.keep(want, found.get("policy"))
    had = UNREAD.also(policy(bucket, items, delegate,
                             statement(bucket, old_rule, account, settings) if old_rule else None, tags), unread)
    notes: list[str] = []
    calls: list[Call] = []
    if rule:
        if rule != old_rule or not same(_network_statements(found.get("policy")), _network_statements(want)):
            notes += warnings(rule)
            if old_rule and rule != old_rule:
                notes.insert(0, f"Replaces the rule {old_rule.words}.")
    elif old_rule or hand:
        notes.append("The bucket can be reached from any network again (signed requests the bucket's own access rules "
                     "accept, as before).")
    if hand:
        notes.append(f"The network rule's tag ({TAG_NETWORK}) was changed by hand; it is "
                     + ("replaced." if rule else "removed."))
    if not same(found.get("policy"), want) and not same(found.get("policy"), had):
        notes.append("The bucket's access rules (its policy) differ from the record. This rewrites them: encrypted "
                     "connections only, the access recorded in the bucket's tags and the network rule.")
        notes += UNREAD.lost_note(found.get("policy"), want, had)
    tag_call = Call("PutBucketTagging", {"Bucket": bucket, "ExpectedBucketOwner": account,
                    "Tagging": {"TagSet": [{"Key": k, "Value": v} for k, v in sorted(new_tags.items())]}},
                    "Record the network rule" if rule else "Remove the network rule's record")
    policy_change = not same(found.get("policy"), want)
    if policy_change:
        notes += UNREAD.kept_note(found.get("policy"), unread)
    if rule:
        if new_tags != tags:
            calls.append(tag_call)
        if policy_change:
            calls.append(replace_text(policy_call(bucket, account, want, items), "Refuse requests not " + rule.words))
            if filling := near(want, items):
                notes.append(filling)
    else:
        if policy_change:
            calls.append(replace_text(policy_call(bucket, account, want, items), "Take the network rule out of the policy"))
        if new_tags != tags:
            calls.append(tag_call)
    if calls:
        # Asked when the plan is made, so the refusal comes then and says why; the apply makes this plan again, so it
        # is asked there too (asked only there, it read as "changed after the plan was made").
        _outside_accounts_allowed(items, account, settings)
    else:
        notes = ["Nothing to do: the bucket can already be reached from any network." if rule is None else
                 f"Nothing to do: the bucket is already reachable {rule.words}."]
    req = {"choice": request["choice"], **({"kind": rule.kind, "ids": list(rule.ids)} if rule else {})}
    return Plan(bucket, region, account, req, tuple(calls), {"tags": new_tags, "policy": want},
                tuple(notes), action="network", before={"tags": found["tags"], "policy": found.get("policy")})


def _outside_accounts_allowed(items: list[Any], account: str, settings: Any) -> None:
    """The plan writes the bucket's policy, with the access its tags record: refused while that gives access to an
    account the settings do not name, as every other change of the bucket is."""
    for grant in items:
        if grant.account not in (account, *settings.grant_accounts):
            raise PlanRefused({"bucket": "this bucket gives access to an AWS account that is not in the setting grant_accounts. "
                                         "Remove that access first, or add the account to the setting"})
        grant.validate(account, settings)


def replace_text(call: Call, text: str) -> Call:
    """The same call with other words for the person; a plan's calls cannot be changed in place."""
    return Call(call.operation, call.parameters, text, call.service)


def needs_name(plan: Plan) -> bool:
    """Turning the rule on, or changing who it lets in, cuts people off: the bucket name is typed back."""
    if not plan.calls or plan.request.get("choice") != "only":
        return False
    before = plan.before or {}
    return (before.get("tags", {}).get(TAG_NETWORK) != plan.expected["tags"].get(TAG_NETWORK)
            or not same(_network_statements(before.get("policy")), _network_statements(plan.expected.get("policy"))))


def doc(bucket: str, region: str, found: dict[str, Any], account: str = "", settings: Any = None) -> dict[str, Any]:
    """`tw-s3 network NAME` (and --json): the rule as recorded and whether the policy holds it."""
    tags = found.get("tags") or {}
    try:
        rule = rule_of(tags)
        recorded: dict[str, Any] | None = {"kind": rule.kind, "ids": list(rule.ids)} if rule else None
    except PlanRefused:
        recorded = {"changed_by_hand": tags.get(TAG_NETWORK, "")}
    in_policy = bool(_network_statements(found.get("policy")))
    return {"bucket": bucket, "region": region, "rule": recorded, "in_policy": in_policy,
            "words": describe_rule(tags, found.get("policy"), bucket=bucket, account=account, settings=settings)}


def text(d: dict[str, Any]) -> str:
    """The line tw-s3 network prints for one bucket."""
    return f"{d['bucket']} ({d['region']}): {d['words']}"
