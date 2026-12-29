"""Is a policy statement open to anyone? Read from the statement alone, whatever shape it was written in.

A statement for anyone ("*") with a condition is not always limited: "only over HTTPS", "only with this referer" or
"only from 0.0.0.0/0" name nobody, so anyone can meet them. limits_who says whether a condition ties the request to
somebody or somewhere fixed. It follows what Amazon S3 documents for Block Public Access ("The meaning of public"):
fixed accounts, organizations, principals, VPCs, endpoints, access points, source resources and address ranges limit it;
wildcards, policy variables and very wide ranges do not. What cannot be read is taken as open: a false alarm is looked
at, a missed one is not. Nothing here calls AWS.
"""

from __future__ import annotations

import ipaddress
import json
import re
from typing import Any

# Condition keys that say who or where from, by what their values look like (lower case).
PLAIN_KEYS = {"aws:principalaccount", "aws:principalorgid", "aws:sourceaccount", "aws:sourceowner", "aws:sourceorgid",
              "aws:sourcevpc", "aws:sourcevpce", "aws:vpceaccount", "aws:vpceorgid", "aws:principalservicename",
              "s3:dataaccesspointaccount"}
PATH_KEYS = {"aws:principalorgpaths", "aws:sourceorgpaths", "aws:vpceorgpaths"}   # o-ORG/r-ROOT/...: the organization
ARN_KEYS = {"aws:principalarn", "aws:sourcearn", "aws:sourcevpcarn", "s3:dataaccesspointarn"}
USER_KEYS = {"aws:userid"}                                                         # ROLE-ID:SESSION
EXACT = {"stringequals", "stringequalsignorecase"}
PATTERN = {"stringlike", "arnlike", "arnequals"}        # ArnEquals takes wildcards too
WIDEST = {4: 8, 6: 32}      # a range wider than this is as good as everyone (S3's own rule)


def as_list(value: Any) -> list[Any]:
    """A policy value as a list: AWS takes one item or a list of them everywhere."""
    return value if isinstance(value, list) else [] if value is None else [value]


def like(value: str, pattern: str) -> bool:
    """IAM's wildcards: * and ? only (fnmatch would read [ ] too). Never by a regular expression: whoever may write a
    bucket's policy chooses the pattern, and one of twenty stars would keep the whole service busy for good."""
    v = p = mark = 0
    star = -1                # the last * met; what it covers grows when the rest does not fit
    while v < len(value):
        if p < len(pattern) and pattern[p] == "*":
            star, mark, p = p, v, p + 1
        elif p < len(pattern) and pattern[p] in ("?", value[v]):
            v, p = v + 1, p + 1
        elif star >= 0:
            mark += 1
            v, p = mark, star + 1
        else:
            return False
    return not pattern[p:].strip("*")


def _normal(value: Any, *, lower_keys: bool = False, repeats: bool = False) -> Any:
    """One spelling for policy values AWS treats as the same: a one-item list is its item, lists of plain values
    are sorted without repeats (repeats: they stay), condition key names are case-insensitive."""
    if isinstance(value, dict):
        return {(k.lower() if lower_keys else k): _normal(v, repeats=repeats) for k, v in value.items()}
    if isinstance(value, list):
        items = [_normal(v, repeats=repeats) for v in value]
        if all(isinstance(v, (str, int, float, bool)) for v in items):
            items = sorted(items if repeats else set(items), key=lambda v: (type(v).__name__, str(v)))
        else:
            items = sorted(items, key=lambda v: json.dumps(v, sort_keys=True))
        return items[0] if len(items) == 1 else items
    return value


def normal_statement(statement: dict[str, Any], repeats: bool = False) -> dict[str, Any]:
    """A key policy statement as AWS means it, whatever order or shape it is read back in (KMS may reorder
    conditions, actions and values, and write a one-item list as a plain value)."""
    out = {}
    for k, v in statement.items():
        if k == "Condition" and isinstance(v, dict):
            out[k] = {op: _normal(keys, lower_keys=isinstance(keys, dict), repeats=repeats) for op, keys in v.items()}
        elif k in ("Principal", "NotPrincipal") and v == "*":
            out[k] = {"AWS": "*"}
        else:
            out[k] = _normal(v, repeats=repeats)
    return out


def _each(value: Any, change: Any) -> Any:
    return [change(v) for v in value] if isinstance(value, list) else change(value)


def _as_text(value: Any) -> Any:
    """A condition value as the text AWS compares: true and "true", 1.2 and "1.2" are the same there."""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value) if isinstance(value, (int, float)) else value


def _root(principal: Any) -> Any:
    """An account number is short for that account's root ARN."""
    return f"arn:aws:iam::{principal}:root" if re.fullmatch(r"[0-9]{12}", str(principal)) else principal


def statement_meaning(statement: dict[str, Any], repeats: bool = False) -> dict[str, Any]:
    """Two statements AWS reads the same give the same here. On top of normal_statement: actions in any case, true and
    1.2 in a condition with or without quotes, an account by its number or its root ARN. Only for comparing: what is
    kept in plans and sent to AWS stays as written."""
    out = dict(statement)
    for k, v in statement.items():
        if k in ("Action", "NotAction"):
            out[k] = _each(v, lambda a: a.lower() if isinstance(a, str) else a)
        elif k in ("Principal", "NotPrincipal") and isinstance(v, dict) and "AWS" in v:
            out[k] = {**v, "AWS": _each(v["AWS"], _root)}
        elif k == "Condition" and isinstance(v, dict):
            out[k] = {op: {key: _each(x, _as_text) for key, x in block.items()} if isinstance(block, dict) else block
                      for op, block in v.items()}
    return normal_statement(out, repeats)


def effect_of(statement: dict[str, Any]) -> str:
    """Allow or Deny; anything that is not plainly Deny is read as Allow, so it is looked at."""
    return "Deny" if str(statement.get("Effect", "Allow")).lower() == "deny" else "Allow"


def is_anyone(principal: Any) -> bool:
    """True when the principal includes everyone: "*", {"AWS": "*"} or "*" among a list of others."""
    if isinstance(principal, dict):
        return any("*" in as_list(v) for v in principal.values())
    return "*" in as_list(principal)


def _fixed(key: str, value: Any, pattern: bool) -> bool:
    """One condition value names somebody or somewhere fixed."""
    if isinstance(value, int) and not isinstance(value, bool):
        value = str(value)      # an account number written without quotes
    if not isinstance(value, str) or not value or "${" in value:
        return False
    wild = re.compile(r"[*?]")
    if key in ARN_KEYS:
        parts = value.split(":", 5)
        if len(parts) < 6:
            return not (pattern and wild.search(value))
        if not pattern:
            return True
        # A fixed account, or (S3 names carry no account) a fixed resource name.
        return bool(re.fullmatch(r"[0-9]{12}", parts[4]) or
                    (parts[4] == "" and parts[5].split("/")[0] and not wild.search(parts[5].split("/")[0])))
    if not pattern:
        return True
    if key in PATH_KEYS:
        value = value.split("/")[0]
    elif key in USER_KEYS:
        value = value.split(":")[0]
    return not wild.search(value)


def _narrow(value: Any) -> bool:
    """An address range that is not (nearly) the whole internet."""
    try:
        net = ipaddress.ip_network(str(value), strict=False)
    except ValueError:
        return False
    return net.prefixlen >= WIDEST[net.version]


def limits_who(condition: Any) -> bool:
    """True when the condition ties the request to somebody or somewhere fixed. All parts of a condition must hold,
    so one that does is enough; the values of one key are alternatives, so each of them must."""
    if not isinstance(condition, dict):
        return False
    for op, block in condition.items():
        if not isinstance(block, dict):
            continue
        # "ForAllValues:" and "...IfExists" also hold when the request does not carry the key at all.
        low = str(op).lower().removeprefix("foranyvalue:")
        for key, value in block.items():
            name, values = str(key).lower(), as_list(value)
            if not values:
                continue
            if low == "ipaddress":
                found = name == "aws:sourceip" and all(_narrow(v) for v in values)
            elif low == "bool":
                found = name == "aws:principalisawsservice" and all(str(v).lower() == "true" for v in values)
            elif low in EXACT | PATTERN:
                found = (name in PLAIN_KEYS | PATH_KEYS | ARN_KEYS | USER_KEYS
                         and all(_fixed(name, v, low in PATTERN) for v in values))
            else:
                found = False
            if found:
                return True
    return False


def open_to_anyone(statement: dict[str, Any]) -> bool:
    """An Allow for everyone (or everyone but a few) that no condition limits to somebody."""
    if effect_of(statement) == "Deny":
        return False
    anyone = is_anyone(statement.get("Principal")) or (
        "NotPrincipal" in statement and "Principal" not in statement and not is_anyone(statement["NotPrincipal"]))
    return anyone and not limits_who(statement.get("Condition"))
