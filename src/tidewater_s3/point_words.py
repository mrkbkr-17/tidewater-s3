"""An access point in plain words: its network origin, and who its own policy lets in.

S3 fixes a point's network origin when the point is made: "VPC" (only requests that come through that VPC's S3
endpoint) or "Internet". Internet is not the same as public: it only means S3 does not look at where a request comes
from; the caller still needs to be let in.

Is a point open to anyone? Its policy is read like a bucket's (openness.py), with what Amazon S3 documents for points:
- conditions on the access point itself (s3:DataAccessPointArn, s3:DataAccessPointAccount) limit nobody here, since
  every request through the point meets them;
- S3 never counts a VPC-only point as public, so Block Public Access does not stop a policy there that names
  everyone: whoever is in that VPC gets through;
- elsewhere the point's own switch RestrictPublicBuckets stops it, and so does the bucket's.
Nothing here calls AWS.
"""

from __future__ import annotations

from typing import Any

from .grants import policy_statements
from .network import Rule
from .openness import effect_of, open_to_anyone
from .reach import all_but, shown_condition, statement_access, statement_who, where_words, _condition, _short

NO, BLOCKED, IN_VPC, YES = "no", "blocked", "in the VPC", "yes"
STOPS = "RestrictPublicBuckets"     # the switch that stops a policy already written for anyone
ABOUT_THE_POINT = ("s3:dataaccesspointarn", "s3:dataaccesspointaccount")
NO_POLICY = ("no policy of its own: only people and programs of this account whose own IAM permissions "
             "allow it get through")
UNREADABLE = "it has a policy this tool cannot read; look at it in the AWS console"
ANYONE_WORDS = {
    YES: "its policy lets anyone in, and its own Block Public Access does not stop it",
    BLOCKED: "its policy names anyone, but Block Public Access stops it",
    IN_VPC: "its policy lets in anyone in its VPC; Block Public Access does not stop that"}
SHOWN_LINES = 10
VPC_MEANS = ("From a VPC: the request must come through that VPC's S3 endpoint, so the AWS console and share links from "
             "home do not work through the point. The bucket's own address is not limited by it.")
ANY_MEANS = ("Any network (S3 calls it Internet): S3 does not look at where a request comes from. It does not make the "
             "point public: a caller still has to be let in.")
FIXED = "S3 fixes this when the point is made."


def network(p: dict[str, Any]) -> str:
    """The network origin of a point as read: p has network (S3's word) and vpc."""
    if p.get("network") == "VPC" or p.get("vpc"):
        return f"only from VPC {p['vpc']}" if p.get("vpc") else "only from a VPC (S3 did not say which)"
    return "any network" if p.get("network") == "Internet" else p.get("network") or "network not known"


def network_means(p: dict[str, Any]) -> str:
    """What the point's network setting means for who can use it, and that it cannot be changed later."""
    if p.get("network") == "VPC" or p.get("vpc"):
        return f"{VPC_MEANS} {FIXED}"
    return f"{ANY_MEANS} {FIXED}" if p.get("network") == "Internet" else FIXED


def with_bucket_rule(p: dict[str, Any], rule: Rule | None) -> str:
    """What the bucket's own network rule (tw-s3 network) adds for requests through this point; "" without one."""
    if rule is None:
        return ""
    if rule.kind == "vpc" and p.get("vpc") and p["vpc"] not in rule.ids:
        return (f"The bucket's own network rule lets requests in {rule.words}, not from this point's VPC: no one gets "
                "through this point, except the roles that rule never refuses.")
    return f"The bucket's own network rule counts here too: {rule.words}."


def _open(statement: dict[str, Any]) -> bool:
    cond = statement.get("Condition")
    if isinstance(cond, dict):
        cond = {op: {k: v for k, v in block.items() if str(k).lower() not in ABOUT_THE_POINT}
                if isinstance(block, dict) else block for op, block in cond.items()}
        statement = {**statement, "Condition": cond}
    return open_to_anyone(statement)


def anyone(found: dict[str, Any], bucket_block: dict[str, Any] | None = None) -> str:
    """Does the point's policy let anyone in: no, blocked, in the VPC or yes. bucket_block: the bucket's Block Public
    Access switches when they were read (None: only the point's own are looked at)."""
    if not any(_open(s) for s in policy_statements(found.get("policy"))):
        return NO
    if found.get("network") == "VPC":
        return IN_VPC
    switches = (found.get("public_access_block") or {}, bucket_block or {})
    return BLOCKED if any(s.get(STOPS) is True for s in switches) else YES


def _where(arn: str, resources: Any) -> str:
    """A point policy's resources: ARN is the point, ARN/object/KEY its files."""
    items = resources if isinstance(resources, list) else [resources]
    bucket = "arn:aws:s3:::point"
    words = where_words("point", [bucket + str(r).removeprefix(arn).removeprefix("/object")
                                  if str(r) == arn or str(r).startswith(arn + "/object/") else r for r in items])
    return ", ".join("the point" if w == "the bucket" else w for w in words.split(", "))


def allows(found: dict[str, Any], arn: str) -> list[str]:
    """Each statement of the point's policy in one line, those for anyone first."""
    doc = found.get("policy")
    if doc is None:
        return [NO_POLICY]
    statements = policy_statements(doc)
    if not statements:
        return [UNREADABLE if "unreadable" in doc else "its policy has no statements: it lets no one in by itself"]
    out = []
    for st in sorted(statements, key=lambda s: not _open(s)):
        who, what = statement_who(st), statement_access(st)
        place = (all_but(_where(arn, st["NotResource"]), "the point") if "NotResource" in st and "Resource" not in st else
                 _where(arn, st.get("Resource") or arn))
        line = f"{_short(who)} {'denied' if effect_of(st) == 'Deny' else 'can'} {what} on {_short(place)}"
        if condition := _condition(st.get("Condition")):
            line += f", only when {shown_condition(condition)}"
        out.append(line)
    return out


def shown(lines: list[str]) -> list[str]:
    """For a screen: the first few; --json has them all."""
    return lines if len(lines) <= SHOWN_LINES + 1 else [*lines[:SHOWN_LINES], f"and {len(lines) - SHOWN_LINES:,} more"]
