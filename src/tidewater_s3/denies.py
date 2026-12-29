"""An explicit deny, told apart from a missing permission.

AWS refuses a call for one of two reasons: no policy allows it, or a policy says Deny. The fixes differ: a missing
permission is given by setup, an explicit deny only goes when whoever wrote it takes it out. Two parts:

- read() and refusal_words(): what AWS's own refusal says (the action, whether it is a deny, which kind of policy), in this tool's
  words. AWS's text is matched, never shown: it holds account numbers and session names.
- foresee(), note_plan() and stops(): a plan whose calls the bucket's policy or the KMS key's policy denies says so before
  anything is changed. Organization policies (SCPs, RCPs), permissions boundaries and VPC endpoint policies cannot be read by
  the tool's role, so those are named only once AWS refuses.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from typing import Any, Callable, Iterable

from tidewater_toolkit.apply import error_code

from .express_name import is_express
from .openness import as_list, effect_of, like as _like
from .plan import Plan

CODES = frozenset({"AccessDenied", "AccessDeniedException", "UnauthorizedOperation", "UnauthorizedAccess",
                   "AuthorizationError", "AuthorizationErrorException", "403", "KMS.AccessDeniedException"})
_ACTION = re.compile(r"not authorized to perform:?\s+([a-z0-9-]{2,30}:[A-Za-z]{2,64})\b")
_KIND = (r"(identity-based policy|resource-based policy|service control policy|resource control policy|permissions boundary|"
         r"session policy|VPC endpoint policy)")
_DENY = re.compile(r"with an explicit deny(?: in an? " + _KIND + r")?", re.IGNORECASE)
_NO_ALLOW = re.compile(r"because no " + _KIND + r" allows", re.IGNORECASE)


@dataclass(frozen=True)
class Refusal:
    """Why AWS refused a call, as read from its own message."""

    explicit: bool          # a policy says Deny; False: no policy allows it
    action: str = ""        # like s3:PutBucketTagging; "" when AWS did not name it
    kind: str = ""          # AWS's name for the kind of policy, in lower case; "" when it did not say


def read(e: BaseException | None) -> Refusal | None:
    """What AWS's refusal says about its reason; None when it is no refusal, or says only "Access Denied" (S3 does that for
    callers outside the bucket's organization). The first AWS answer among the error's causes decides."""
    seen: set[int] = set()
    cur = e
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        response = getattr(cur, "response", None)
        if isinstance(response, dict):
            if error_code(cur) not in CODES:
                return None
            # Quoted parts are names (a file may be called anything), never the reason.
            said = re.sub(r'"[^"]*"', '""', str((response.get("Error") or {}).get("Message") or ""))
            action = m[1] if (m := _ACTION.search(said)) else ""
            if deny := _DENY.search(said):
                return Refusal(True, action, (deny[1] or "").lower())
            if missing := _NO_ALLOW.search(said):
                return Refusal(False, action, missing[1].lower())
            return None
        cur = cur.__cause__ or cur.__context__
    return None


def _resource(action: str) -> str:
    """Whose policy a resource-based one is, by the action."""
    if action.startswith("kms:"):
        return "the KMS key's policy"
    if action.startswith("s3:"):
        return "the access point's or the bucket's policy" if "AccessPoint" in action else "the bucket's policy"
    return "the policy on what the call is about"


def where(refusal: Refusal, own: bool = False) -> str:
    """Where the policy sits, in words."""
    whose = "your sign-in" if own else "the tool's role"
    return {"identity-based policy": f"a policy on {whose} in IAM",
            "resource-based policy": _resource(refusal.action),
            "service control policy": "a service control policy (SCP) in AWS Organizations",
            "resource control policy": "a resource control policy (RCP) in AWS Organizations",
            "permissions boundary": f"the permissions boundary of {whose} in IAM",
            "session policy": "the policy this session was started with",
            "vpc endpoint policy": "the policy of the VPC endpoint the call went through"}.get(refusal.kind, "")


ANYWHERE = ("AWS did not say where. Look at the bucket's policy, the KMS key's policy, the organization's policies (SCPs and RCPs) "
            "and the policies in IAM")


def heard(client: Any) -> Refusal | None:
    """What AWS said of the last call this client was refused (trouble.Noting keeps it); None when it gave no reason."""
    return (getattr(client, "heard", None) or {}).get("refusal")


def refusal_words(refusal: Refusal, own: bool = False) -> str:
    """The refusal in plain words with what to do. own: the call was made on the person's own sign-in."""
    whose = "your sign-in" if own else "the tool's role"
    what = refusal.action or "this call"
    place = where(refusal, own)
    if refusal.explicit:
        at = f"The deny is in {place}" if place else ANYWHERE
        return (f"AWS refused this: a policy explicitly denies {whose} {what}. {at}. No added permission gets past an explicit "
                "deny: ask whoever manages that policy to change it, then try again.")
    if refusal.kind not in ("", "identity-based policy", "resource-based policy"):
        return (f"AWS refused this: {place} does not allow {what}, and it has to as well. Ask whoever manages that policy "
                "to allow it, then try again.")
    if own:
        return (f"Your own sign-in has no permission for {what} here. Ask the bucket's owner for access (tw-s3 grant, or the "
                "Access card), then try again.")
    return (f"AWS refused this: the tool's role is missing the permission {what}; nothing denies it. Run the tool's setup again, "
            "or ask whoever manages the AWS account.")


UNDONE = {"link": " No link was made."}


def own_refusal(e: BaseException, command: str) -> str:
    """For a file command on the person's own sign-in that a policy explicitly denies: why, and that nothing was done; ""
    for any other refusal, where asking for access is the answer."""
    denied = read(e)
    if denied is None or not denied.explicit:
        return ""
    return refusal_words(denied, own=True) + UNDONE.get(command, " Nothing was changed.")


# ------------------------------------------------------------ before a change: what the policies in sight deny

@dataclass(frozen=True)
class Hit:
    """A statement in a policy the tool can see that refuses, or may refuse, a call it is about to plan."""

    action: str
    policy: str         # "the bucket's policy" or "the KMS key's policy"
    sid: str
    sure: bool          # False: it depends on a condition the tool cannot check from here


def _all(verdicts: Iterable[bool | None]) -> bool | None:
    """True when all are, False when one is not, None when that cannot be told."""
    got = list(verdicts)
    return False if False in got else None if None in got else True


def _who(st: dict[str, Any], role: str, account: str) -> bool | None:
    """Whether the statement is about the caller. Without a role in the settings, only everyone or the whole account is."""
    given = st["NotPrincipal"] if "NotPrincipal" in st else st.get("Principal")
    names = {str(n) for n in as_list(given.get("AWS") if isinstance(given, dict) else given) if n is not None}
    named = bool(names & {"*", account, f"arn:aws:iam::{account}:root"}) or bool(role and role in names)
    if "NotPrincipal" not in st:
        return named
    return None if named or not role else True     # AWS wants the session named there too, which the tool cannot tell


def _one(op: str, key: str, wanted: list[str], context: dict[str, str]) -> bool | None:
    """One condition: True, False, or None when it depends on something the tool does not know."""
    op, key = op.lower().removesuffix("ifexists"), key.lower()
    if key == "s3:tlsversion":       # this tool's calls use TLS 1.2 or newer
        try:
            return False if op == "numericlessthan" and all(float(v) <= 1.2 for v in wanted) else None
        except ValueError:
            return None
    if key not in context or not wanted or any("${" in v for v in wanted):
        return None
    have = context[key]
    if op == "null":
        return all(v.lower() == "false" for v in wanted)
    if op == "bool":
        return any(v.lower() == have for v in wanted)
    base = op.replace("not", "", 1)
    if base in ("stringequals", "stringequalsignorecase", "stringlike", "arnequals", "arnlike"):
        fold = base.endswith("ignorecase")
        wild = base in ("stringlike", "arnequals", "arnlike")
        hit = any(_like(have, v) if wild else have.lower() == v.lower() if fold else have == v for v in wanted)
        return hit != (base != op)
    return None


def _condition(condition: Any, context: dict[str, str]) -> bool | None:
    if not condition:
        return True
    if not isinstance(condition, dict):
        return None
    return _all(_one(str(op), str(key), [str(v).lower() if isinstance(v, bool) else str(v) for v in as_list(value)], context)
                if isinstance(block, dict) else None
                for op, block in condition.items() for key, value in (block.items() if isinstance(block, dict) else [("", "")]))


def judge(st: dict[str, Any], action: str, resource: str, role: str, account: str, region: str = "") -> bool | None:
    """Whether a statement denies the caller this action on this resource: True, False, or None when it may."""
    if effect_of(st) != "Deny":
        return False
    acts = [str(a).lower() for a in as_list(st["NotAction"] if "NotAction" in st else st.get("Action"))]
    things = [str(r) for r in as_list(st["NotResource"] if "NotResource" in st else st.get("Resource"))]
    context = {"aws:principalaccount": account, "aws:securetransport": "true", "aws:principalisawsservice": "false",
               "aws:resourceaccount": account, "s3:resourceaccount": account}
    if role:
        context["aws:principalarn"] = role
    if region:
        context["aws:requestedregion"] = region
    return _all((_who(st, role, account),
                 any(_like(action.lower(), a) for a in acts) != ("NotAction" in st),
                 any(_like(resource, t) for t in things) != ("NotResource" in st),
                 _condition(st.get("Condition"), context)))


def as_policy(given: Any) -> dict[str, Any]:
    """A policy as a dict, from its text or a dict; {} for anything else, so a damaged one is read as no policy."""
    if isinstance(given, str):
        try:
            given = json.loads(given)
        except ValueError:
            return {}
    return given if isinstance(given, dict) else {}


def _hit(policy: Any, action: str, resource: str, plan: Plan, role: str, name: str) -> Hit | None:
    from .grants import policy_statements
    from .network import SID as NETWORK_SID
    maybe = None
    for st in policy_statements(policy):
        found = judge(st, action, resource, role, plan.account_id, plan.region)
        sid = str(st.get("Sid") or "")
        shown = sid if re.fullmatch(r"[A-Za-z0-9 _.-]{1,80}", sid) else ""
        if found:
            return Hit(action, name, shown, True)
        # The tool's own network rule says itself what it stops.
        if found is None and maybe is None and sid != NETWORK_SID:
            maybe = Hit(action, name, shown, False)
    return maybe


def foresee(plan: Plan, role: str, s3: Callable[[], Any] | None, kms_for: Callable[[str], Any] | None) -> list[Hit]:
    """The plan's calls that the bucket's policy or a KMS key's policy denies, each action once. The policy is the one the
    plan was made on, else it is read. A policy the plan itself writes counts for the calls after it. Best effort: a policy
    that cannot be read says nothing."""
    from .setup import IAM_ACTION
    if plan.action in ("create", "tables") or not plan.calls or not plan.account_known or is_express(plan.bucket):
        return []
    bucket_arn = f"arn:aws:s3:::{plan.bucket}"
    policies: dict[str, dict[str, Any]] = {}

    def current(at: str) -> dict[str, Any]:
        if at not in policies:
            try:
                if at != bucket_arn:
                    policies[at] = as_policy(kms_for(plan.region).get_key_policy(KeyId=at, PolicyName="default")["Policy"]
                                           if kms_for else None)
                elif isinstance(plan.before, dict) and "policy" in plan.before:
                    policies[at] = as_policy(plan.before["policy"])
                else:
                    policies[at] = as_policy(s3().get_bucket_policy(Bucket=plan.bucket, ExpectedBucketOwner=plan.account_id)["Policy"]
                                           if s3 else None)
            except Exception:
                # The docstring: best effort, a policy that cannot be read says nothing and AWS still has the last word.
                policies[at] = {}
        return policies[at]

    hits: dict[str, Hit] = {}
    for call in plan.calls:
        if call.service == "s3" and call.parameters.get("Bucket") == plan.bucket and call.operation in IAM_ACTION:
            at, action, name = bucket_arn, IAM_ACTION[call.operation], "the bucket's policy"
        elif call.service == "kms" and str(call.parameters.get("KeyId", "")).startswith("arn:"):
            at, action, name = call.parameters["KeyId"], f"kms:{call.operation}", "the KMS key's policy"
        else:
            continue
        hit = _hit(current(at), action, at, plan, role, name)
        if hit:
            hits.setdefault(action, hit)
        if not (hit and hit.sure) and call.operation in ("PutBucketPolicy", "PutKeyPolicy"):
            policies[at] = as_policy(call.parameters.get("Policy"))
    return list(hits.values())


def _named(hits: list[Hit]) -> str:
    sids = list(dict.fromkeys(h.sid for h in hits if h.sid))
    return ", ".join(h.action for h in hits) + (f" (statement {', '.join(sids)})" if sids else "")


def _sure_refusal(policy: str, whose: str, named: str) -> str:
    return (f"AWS would refuse this plan: {policy} explicitly denies {whose} {named}. No added permission gets past an explicit "
            "deny: ask whoever manages that policy to change it, then plan again.")


def _maybe_refusal(policy: str, named: str) -> str:
    return (f"AWS may refuse this plan: {policy} explicitly denies {named} under a condition tw-s3 cannot check from here. If the "
            "change is refused, look there first.")


def lines(hits: list[Hit], role: str) -> list[str]:
    """The plan's notes on the denies it would meet: the sure ones, then those that depend on a condition."""
    whose = "the tool's role" if role else "this sign-in"
    out = []
    for policy in dict.fromkeys(h.policy for h in hits):
        sure = [h for h in hits if h.policy == policy and h.sure]
        maybe = [h for h in hits if h.policy == policy and not h.sure]
        if sure:
            out.append(_sure_refusal(policy, whose, _named(sure)))
        if maybe:
            out.append(_maybe_refusal(policy, _named(maybe)))
    return out


def note_plan(plan: Plan, settings: Any, s3: Callable[[], Any] | None, kms_for: Callable[[str], Any] | None) -> Plan:
    """The plan with a note for each explicit deny it would meet, first among its notes."""
    role = getattr(settings, "role_arn", "") or ""
    new = [n for n in lines(foresee(plan, role, s3, kms_for), role) if n not in plan.notes]
    return replace(plan, notes=(*new, *plan.notes)) if new else plan


def stops(plan: Plan, settings: Any, client: Any, kms_for: Callable[[str], Any] | None) -> str:
    """Why an apply makes no call at all: a deny that surely refuses one of them would leave the plan half made. "" to go on."""
    role = getattr(settings, "role_arn", "") or ""
    sure = [h for h in foresee(plan, role, lambda: client, kms_for) if h.sure]
    return " ".join([*lines(sure, role), "Nothing was changed."]) if sure else ""
