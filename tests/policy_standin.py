"""A stand-in for how S3 judges one request against a resource policy (a bucket's or an access point's), for the
offline tests of what each access level allows (tests/test_levels.py). Not AWS: it knows only what the tool's own
policies use, and fails loudly on anything else, so a policy this cannot judge is never read as "refused".

The rules it follows are AWS's published ones: an explicit Deny wins; without a matching Allow the request is refused;
a statement matches when its principal, action, resource and every condition match; a condition on a key the request
does not carry is false, except for the negated operators (StringNotEquals, StringNotLike), which are then true.
The caller is taken to have no rights of its own (no identity policy), so the answer is what the policy alone gives.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Who:
    """Who asks. arn: the IAM role or user (for a signed-in person, the role they signed in with); userid: the
    session's aws:userid (ROLEID:session-name; Identity Center sets the session name to the user name)."""
    arn: str
    userid: str = ""
    keys: dict[str, str] = field(default_factory=dict)

    @property
    def account(self) -> str:
        return self.arn.split(":")[4]

    def context(self) -> dict[str, str]:
        out = {"aws:PrincipalArn": self.arn, "aws:PrincipalAccount": self.account, "aws:SecureTransport": "true",
               "s3:TlsVersion": "1.3"}
        if self.userid:
            out["aws:userid"] = self.userid
        return {**out, **self.keys}


def _list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _like(pattern: str, value: str, fold: bool = False) -> bool:
    """IAM's wildcard match: * any run of characters, ? one."""
    rx = "".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in pattern)
    return re.fullmatch(rx, value, re.IGNORECASE | re.DOTALL if fold else re.DOTALL) is not None


def _principal(statement: dict[str, Any], who: Who) -> bool:
    p = statement["Principal"]
    if p == "*":
        return True
    assert set(p) == {"AWS"}, f"a principal this stand-in does not know: {p}"
    for one in _list(p["AWS"]):
        if one == "*" or one == who.arn or one in (who.account, f"arn:aws:iam::{who.account}:root"):
            return True
        assert "*" not in one, f"a wildcard inside a principal is not valid IAM: {one}"
    return False


OPERATORS = {
    "StringEquals": (lambda want, got: want == got, False),
    "StringNotEquals": (lambda want, got: want == got, True),
    "StringLike": (lambda want, got: _like(want, got), False),
    "StringNotLike": (lambda want, got: _like(want, got), True),
    "ArnLike": (lambda want, got: _like(want, got), False),
    "ArnEquals": (lambda want, got: _like(want, got), False),
    "Bool": (lambda want, got: str(want).lower() == str(got).lower(), False),
    "NumericLessThan": (lambda want, got: float(got) < float(want), False),
    "ArnNotLike": (lambda want, got: _like(want, got), True),
}


def _conditions(statement: dict[str, Any], context: dict[str, str]) -> bool:
    for operator, keys in (statement.get("Condition") or {}).items():
        if_exists = operator.endswith("IfExists")       # true when the request does not carry the key
        operator = operator.removesuffix("IfExists")
        assert operator in OPERATORS, f"a condition operator this stand-in does not know: {operator}"
        test, negated = OPERATORS[operator]
        for key, wanted in keys.items():
            got = next((v for k, v in context.items() if k.lower() == key.lower()), None)
            if got is None:
                if not negated and not if_exists:
                    return False
                continue
            hit = any(test(str(w), got) for w in _list(wanted))
            if hit == negated:
                return False
    return True


def _matches(statement: dict[str, Any], who: Who, action: str, resource: str, context: dict[str, str]) -> bool:
    assert set(statement) <= {"Sid", "Effect", "Principal", "Action", "Resource", "NotResource", "Condition"}, statement
    if not _principal(statement, who):
        return False
    if not any(_like(a, action, fold=True) for a in _list(statement["Action"])):
        return False
    if "Resource" in statement:
        if not any(_like(r, resource) for r in _list(statement["Resource"])):
            return False
    elif any(_like(r, resource) for r in _list(statement["NotResource"])):
        return False
    return _conditions(statement, context)


def allowed(policy: dict[str, Any], who: Who, action: str, resource: str, keys: dict[str, str] | None = None) -> bool:
    """Whether the policy alone lets who do action on resource. keys: the request's own condition keys (s3:prefix)."""
    context = {**who.context(), **(keys or {})}
    hits = [s for s in _list(policy["Statement"]) if _matches(s, who, action, resource, context)]
    if any(s["Effect"] == "Deny" for s in hits):
        return False
    return any(s["Effect"] == "Allow" for s in hits)


# ------------------------------------------------------------ S3's requests, as the actions and keys they are judged by

NO_PREFIX = object()    # a listing sent with no prefix at all, the key left out of the request altogether


def can_list(policy: dict[str, Any], who: Who, bucket_arn: str, prefix: Any = "") -> bool:
    """ListObjectsV2 on the bucket (or access point) with this prefix. S3 judges it as s3:ListBucket on the bucket
    itself with the key s3:prefix; a request with no prefix is tried both ways by the tests: the key empty (prefix="")
    and the key not there (NO_PREFIX)."""
    return allowed(policy, who, "s3:ListBucket", bucket_arn, {} if prefix is NO_PREFIX else {"s3:prefix": prefix})


def can(policy: dict[str, Any], who: Who, action: str, object_arn: str) -> bool:
    return allowed(policy, who, action, object_arn)


def through_point(point_policy: dict[str, Any], bucket_policy: dict[str, Any], who: Who, action: str,
                  point_resource: str, bucket_resource: str, keys: dict[str, str] | None = None) -> bool:
    """A request made through an access point: the point's own policy must allow it, and the bucket's policy must
    let it pass (the tool's delegation statement, which holds for requests through a point of this account)."""
    account = point_resource.split(":")[4]
    via = {**(keys or {}), "s3:DataAccessPointAccount": account}
    return (allowed(point_policy, who, action, point_resource, keys)
            and allowed(bucket_policy, who, action, bucket_resource, via))
