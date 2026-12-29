"""Who can open a bucket: yes, no or not sure for every user and role of the account, worked out here.

Pure functions: nothing in this module calls AWS. It is given what was already read (the bucket's policy, its
encryption and that key's policy and grants, its access points and their policies) and one document of the account's
permissions in the shape of iam:GetAccountAuthorizationDetails (users, groups, roles, managed policies, permission
boundaries, trust policies). reach.who_can_reach stays the entry point for the bucket's own rules.

For each user and role and for read, list, add, delete and settings it answers yes, no or unsure, with the reason
(added_here: the bucket's own rules; own_permissions: the identity's IAM policies; both), the policy that does it, why
it is unsure (label, other_key, pattern, second_step, organization) and the folder when the allow is narrower than the
bucket. levels.py turns the answers into Read, Write, Read/write or Admin.

The order is AWS's documented one (IAM User Guide, "Policy evaluation logic" and "Permissions boundaries"; KMS
Developer Guide, "Default key policy"; S3 User Guide, "Configuring IAM policies for using access points"):

1. An explicit Deny that applies wins, wherever it is written.
2. In one account an Allow in the identity's own policies or in the bucket policy is enough.
3. A permission boundary limits the identity's own allows, and a bucket-policy allow that names a role; not one that
   names an IAM user or a role session, and not one for everyone that is narrowed by aws:PrincipalArn.
4. Through an access point both the point's policy and the bucket's policy must allow.
5. With a KMS key of the bucket's own, reading also needs kms:Decrypt and adding kms:GenerateDataKey; the key's policy
   must name the identity, or hand over to IAM (the account as principal) so that the identity's own allow counts; a
   KMS grant counts too.

The safety rule: whatever is not fully understood gives unsure, never no. A no means every policy that counts was
read whole and none allows, or a Deny that was read whole applies. Not modelled: organization policies and session
policies (they can only take away), and a single file's own ACL. The bucket's ACL counts only as a doubt: where ACLs are
on and it is open to everyone, or was not read, a no for listing, adding or deleting becomes unsure. Block Public Access
matters here only through IgnorePublicAcls, which stops such an ACL; it never limits the account's own users and roles.

Conditions. Facts of the identity and the bucket are folded (aws:PrincipalArn, aws:PrincipalAccount, aws:username,
aws:userid, the access point a request comes through, kms:ViaService). What the caller chooses per request (TLS, the
listing prefix, encryption headers) is taken as something they can meet. A network condition (a VPC, an endpoint, an
address range) is taken the same way, and the answer says network: true. Every other condition gives unsure.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from functools import lru_cache
from typing import Any
from urllib.parse import unquote

from . import levels as LEVELS
from .express_name import is_express
from .acl import OFF as ACL_OFF
from .levels import NO, UNSURE, YES
from .openness import as_list, like

ADDED_HERE, OWN, BOTH = "added_here", "own_permissions", "both"
LABEL, OTHER_KEY, PATTERN, SECOND_STEP, ORGANIZATION = "label", "other_key", "pattern", "second_step", "organization"
UNSURE_KINDS = (LABEL, OTHER_KEY, PATTERN, SECOND_STEP, ORGANIZATION)
VERSION = 1

PARTS = {"Sid", "Effect", "Principal", "NotPrincipal", "Action", "NotAction", "Resource", "NotResource", "Condition"}
VAR = "$" + "{"                         # how a policy variable starts
UNREADABLE = "unreadable"               # a policy document that could not be read (also unread.UNREADABLE's key)
MAX_PATTERN = 2048                      # a longer resource pattern is not followed
SSO_PATH = "/aws-reserved/sso.amazonaws.com/"
SSO_ROLE = "AWSReservedSSO_"

# Three-way matching of one part of a statement.
_NO, _MAYBE, _YES = 0, 1, 2
# A condition on one key: true, false, the caller's choice, the caller's network, one session of a role only, unknown.
_T, _F, _FREE, _NET, _SESSION, _U = "true", "false", "free", "network", "session", "unknown"
_MOST = "most"                          # true for the role at large, false for one session of it
_ABSENT = object()                      # a key that is never in such a request

CHOICE_KEYS = frozenset((
    "aws:securetransport", "s3:tlsversion", "s3:prefix", "s3:delimiter", "s3:max-keys", "s3:signatureversion",
    "s3:authtype", "s3:signatureage", "s3:x-amz-content-sha256", "s3:x-amz-server-side-encryption", "s3:x-amz-acl",
    "s3:x-amz-storage-class", "s3:versionid", "aws:useragent", "aws:referer"))
NETWORK_KEYS = frozenset(("aws:sourcevpce", "aws:sourcevpc", "aws:sourceip", "aws:vpcsourceip"))
LABEL_KEYS = ("aws:principaltag/", "aws:requesttag/", "aws:resourcetag/", "s3:existingobjecttag/",
              "s3:requestobjecttag/", "aws:tagkeys", "s3:requestobjecttagkeys")
SECOND_STEP_KEYS = ("aws:multifactorauthpresent", "aws:multifactorauthage")
ORGANIZATION_KEYS = ("aws:principalorgid", "aws:principalorgpaths", "aws:resourceorgid", "aws:resourceorgpaths")
CONTEXT_KEY = "kms:encryptioncontext:aws:s3:arn"
# operator -> (how values are compared, negated)
OPERATORS = {"stringequals": ("equals", False), "stringnotequals": ("equals", True),
             "stringequalsignorecase": ("nocase", False), "stringnotequalsignorecase": ("nocase", True),
             "stringlike": ("like", False), "stringnotlike": ("like", True),
             "arnequals": ("arn", False), "arnlike": ("arn", False), "arnnotequals": ("arn", True),
             "arnnotlike": ("arn", True), "bool": ("nocase", False), "null": ("null", False)}

ALL = ("all",)                          # a scope: every file of the bucket
_RANK = {"all": 0, "prefix": 1, "except": 2, "other": 3}
_COVERS, _APART, _PART, _UNKNOWN = "covers", "apart", "part", "unknown"


@lru_cache(maxsize=1 << 16)
def _like(text: str, pattern: str) -> bool:
    return like(text, pattern)


def _arn_like(value: str, pattern: str) -> bool:
    """ArnLike and ArnEquals: part by part between the colons, so a star never runs from one part into the next."""
    v, p = value.split(":", 5), pattern.split(":", 5)
    if len(v) != 6 or len(p) != 6:
        return _like(value, pattern)
    return all(_like(a, b) for a, b in zip(v, p))


@lru_cache(maxsize=1 << 14)
def _rest(pattern: str, start: str) -> frozenset[str]:
    """What is left of a wildcard pattern once it has matched the fixed text start: every pattern the text after start
    may still have to match. Empty: the pattern matches nothing that begins with start. Steps through the pattern's
    places, so twenty stars cost no more than one."""
    pattern = re.sub(r"\*+", "*", pattern)

    def closed(places: set[int]) -> set[int]:
        out, todo = set(places), list(places)
        while todo:
            i = todo.pop()
            if i < len(pattern) and pattern[i] == "*" and i + 1 not in out:
                out.add(i + 1)
                todo.append(i + 1)
        return out

    places = closed({0})
    for c in start:
        places = closed({i if pattern[i] == "*" else i + 1 for i in places
                         if i < len(pattern) and pattern[i] in ("*", "?", c)})
        if not places:
            return frozenset()
    return frozenset(pattern[i:] for i in places)


def _scope(rest: str) -> tuple[Any, ...] | None:
    """One pattern for the file's name as a scope: everything, a folder or the start of a name, or some other pattern."""
    if not rest:
        return None                     # the pattern ends where file names begin: no file
    if rest == "*":
        return ALL
    if rest.endswith("*") and not re.search(r"[*?]", rest[:-1]):
        return ("prefix", rest[:-1])
    return ("other", rest)


def _head(scope: tuple[Any, ...]) -> str:
    """The fixed text every name in a scope starts with."""
    if scope[0] == "prefix":
        return str(scope[1])
    return re.split(r"[*?]", str(scope[1]), maxsplit=1)[0] if scope[0] == "other" else ""


def _both(a: tuple[Any, ...], b: tuple[Any, ...]) -> tuple[Any, ...] | None | str:
    """Where two allows that must both hold overlap: a scope, None (nowhere) or "?" (cannot tell)."""
    if a == b or b == ALL:
        return a
    if a == ALL:
        return b
    if a[0] == "prefix" and b[0] == "prefix":
        return a if a[1].startswith(b[1]) else b if b[1].startswith(a[1]) else None
    if "except" in (a[0], b[0]):
        return "?"
    ha, hb = _head(a), _head(b)
    return "?" if ha.startswith(hb) or hb.startswith(ha) else None


def _against(deny: tuple[Any, ...], allow: tuple[Any, ...]) -> Any:
    """What a Deny's scope does to an Allow's: covers it, is apart from it, leaves part of it (still a yes), narrows
    it to a scope, or cannot be told."""
    if deny == ALL or deny == allow:
        return _COVERS
    if deny[0] == "prefix":
        if allow == ALL:
            return _PART
        if allow[0] == "except":
            return _UNKNOWN
        head = _head(allow)
        if head.startswith(deny[1]):
            return _COVERS
        return _PART if deny[1].startswith(head) else _APART
    if deny[0] == "except":             # everything but these folders is denied
        kept = deny[1]
        if allow == ALL:
            return ("prefix", kept[0]) if len(kept) == 1 else _PART
        if allow[0] == "except":
            return _UNKNOWN
        head = _head(allow)
        if any(head.startswith(p) for p in kept):
            return _APART
        if allow[0] == "prefix":
            inside = [p for p in kept if p.startswith(head)]
            return _COVERS if not inside else ("prefix", inside[0]) if len(inside) == 1 else _PART
        return _UNKNOWN
    if allow == ALL or allow[0] == "except":
        return _UNKNOWN
    hd, ha = _head(deny), _head(allow)
    return _UNKNOWN if hd.startswith(ha) or ha.startswith(hd) else _APART


@dataclass
class Who:
    """One identity as the rules see it. kind: user, role, or member (whoever is in a group: nobody in particular)."""

    kind: str
    name: str
    arn: str = ""
    ident: str = ""                     # IAM's own ID (AIDA..., AROA...)
    account: str = ""
    path: str = "/"
    session: str = ""                   # a role's session name, when one session is asked about
    policies: list[tuple[str, str, Any]] = field(default_factory=list)      # (policy name, group or "", document)
    boundary: tuple[str, Any] | None = None                                 # (policy name, document)
    groups: list[str] = field(default_factory=list)
    trust: Any = None


@dataclass
class Ask:
    """One question: may this action be done on this target. kind: object, bucket or key. target: the ARN, or for an
    object the text every object ARN there starts with."""

    action: str
    kind: str
    target: str
    facts: dict[str, Any]
    notes: set[str] = field(default_factory=set)


@dataclass(frozen=True)
class Hit:
    """One statement that matches, surely or maybe."""

    sure: bool
    kind: str = ""                      # why not sure
    scope: tuple[Any, ...] = ALL
    where: str = OWN                    # OWN or ADDED_HERE
    policy: str = ""
    group: str = ""
    sid: str = ""
    via: str = ""                       # how a resource policy names the identity: user, role, session, anyone, account
    by_arn: bool = False                # for anyone, narrowed by aws:PrincipalArn
    network: bool = False
    point: str = ""

    def unsure(self, kind: str = PATTERN) -> "Hit":
        """The same match, but not sure, with why (kind); one that was not sure already keeps its own reason."""
        return self if not self.sure else replace(self, sure=False, kind=kind or PATTERN)


@dataclass
class Session:
    """aws:userid of a role when no one session is asked about: ROLE-ID:any-session-name."""

    role_id: str


@dataclass
class Context:
    """The encryption context S3 gives KMS: the bucket's ARN with an S3 Bucket Key, else the object's."""

    bucket_arn: str
    bucket_key: bool


@dataclass
class Bucket:
    """What is known of the bucket, as it was read."""

    name: str
    account: str
    region: str = ""
    policy: Any = None
    encryption: Any = None
    bucket_key: bool = False
    key: Any = None                     # {"arn", "manager", "policy", "grants"}; policy or grants None: not read
    points: list[Any] = field(default_factory=list)
    access_grants: bool = False         # the account has an S3 Access Grants instance (a way in not followed here)
    acl_open: bool = False              # the bucket's ACL lets everyone in, or may (it was not read)

    @property
    def express(self) -> bool:
        """A high-speed bucket (S3 Express One Zone): its own kind of ARN, and sessions in the place of file actions."""
        return is_express(self.name)

    @property
    def arn(self) -> str:
        """The bucket's ARN. A high-speed bucket's also names its region and account."""
        if self.express:
            return f"arn:aws:s3express:{self.region}:{self.account}:bucket/{self.name}"
        return f"arn:aws:s3:::{self.name}"


# ------------------------------------------------------------ reading one statement

def document(doc: Any) -> Any:
    """A policy document as an object. IAM hands documents over URL-encoded; anything that is no JSON object is
    UNREADABLE."""
    if isinstance(doc, dict):
        return doc
    if isinstance(doc, str) and doc != UNREADABLE:
        for text in (doc, unquote(doc)):
            try:
                found = json.loads(text)
            except ValueError:
                continue
            if isinstance(found, dict):
                return found
    return UNREADABLE


def _statements(doc: Any) -> list[Any]:
    """A document's statements; None stands for one that cannot be read (or for a whole document that cannot)."""
    doc = document(doc)
    if not isinstance(doc, dict):
        return [None]
    rows = doc.get("Statement")
    rows = [rows] if isinstance(rows, dict) else rows
    if not isinstance(rows, list):
        return [None]
    return [row if isinstance(row, dict) else None for row in rows]


def _kind_of(key: str) -> str:
    """Why a condition on this key cannot be told ahead of time."""
    if key.startswith(LABEL_KEYS):
        return LABEL
    if key in SECOND_STEP_KEYS:
        return SECOND_STEP
    return ORGANIZATION if key in ORGANIZATION_KEYS else PATTERN


def _text(value: Any) -> str | None:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return value if isinstance(value, str) else None


def _compare(how: str, fact: Any, value: str) -> Any:
    """One value of a condition against what is known of the key: True, False, _SESSION or _U."""
    if isinstance(fact, Session):
        start = fact.role_id + ":"
        if how in ("like", "arn"):
            rest = _rest(value, start) if fact.role_id and len(value) <= MAX_PATTERN else None
            if rest is None:
                return _U
            return True if "*" in rest else _SESSION if any(rest) else False
        if not fact.role_id:
            return _U
        return _SESSION if (value.lower() if how == "nocase" else value).startswith(
            start.lower() if how == "nocase" else start) else False
    if how == "equals":
        return fact == value
    if how == "nocase":
        return fact.lower() == value.lower()
    return _arn_like(fact, value) if how == "arn" else _like(fact, value)


def _context(how: str, fact: Context, wanted: list[str]) -> str:
    """A condition on the encryption context S3 gives KMS: the bucket's ARN with an S3 Bucket Key, else the ARN of
    the file. True for sure only when the values cover what this bucket sends."""
    wild = how in ("like", "arn")
    start = fact.bucket_arn + "/"
    whole = any(_like(fact.bucket_arn, v) if wild else v == fact.bucket_arn for v in wanted)
    files = wild and any("*" in _rest(v, start) for v in wanted if len(v) <= MAX_PATTERN)
    some = any(bool(_rest(v, start)) if wild and len(v) <= MAX_PATTERN else v.startswith(start) for v in wanted)
    if (whole and (files or fact.bucket_key)) or (files and not fact.bucket_key):
        return _T
    return _U if whole or some else _F


def _entry(op: Any, key: Any, values: Any, facts: dict[str, Any]) -> tuple[str, str]:
    """One operator on one key: (_T, _F, _FREE, _NET, _SESSION, _MOST or _U, why unknown)."""
    if not isinstance(op, str) or not isinstance(key, str):
        return _U, PATTERN
    name, k = op.lower(), key.lower()
    if_exists = name.endswith("ifexists")
    how, negated = OPERATORS.get(name.removesuffix("ifexists"), ("", False))
    wanted = [_text(v) for v in as_list(values)]
    if not wanted or any(v is None or VAR in v for v in wanted):
        return _U, _kind_of(k)
    if k in NETWORK_KEYS:
        return _NET, ""
    if k in CHOICE_KEYS:
        return _FREE, ""
    if not how or k not in facts:       # a set operator, numbers, dates, a key nothing is known of: not followed
        return _U, _kind_of(k)
    fact = facts[k]
    if how == "null":
        if wanted not in (["true"], ["false"]) or if_exists:
            return _U, PATTERN
        return (_T if (fact is _ABSENT) == (wanted == ["true"]) else _F), ""
    if fact is _ABSENT:
        return (_T if negated or if_exists else _F), ""
    if isinstance(fact, Context):
        state = _context(how, fact, [v for v in wanted if v is not None])
        return ({_T: _F, _F: _T}.get(state, state) if negated else state), PATTERN if state == _U else ""
    found = [_compare(how, fact, v) for v in wanted]
    if True in found:
        return (_F if negated else _T), ""
    if _U in found:
        return _U, PATTERN
    if _SESSION in found:
        return (_MOST if negated else _SESSION), ""
    return (_T if negated else _F), ""


def _condition(st: dict[str, Any], ask: Ask, deny: bool) -> tuple[int, str, bool]:
    """Does the statement's condition hold: (_NO, _MAYBE or _YES, why maybe, through a network). For an Allow, what
    the caller chooses counts as met; for a Deny, as avoided."""
    if "Condition" not in st:
        return _YES, "", False
    cond = st["Condition"]
    if not isinstance(cond, dict):
        return _MAYBE, PATTERN, False
    found = [_entry(op, key, values, ask.facts) if isinstance(block, dict) else (_U, PATTERN)
             for op, block in cond.items() for key, values in (block.items() if isinstance(block, dict) else [("", None)])]
    states = [state for state, _ in found]
    if _F in states:
        return _NO, "", False
    if _SESSION in states:
        ask.notes.add("session")        # it holds for one session of the role only, not for the role
        return _NO, "", False
    if _MOST in states:
        ask.notes.add("session")        # it holds for the role, except for one session of it
    network = _NET in states
    if deny and (network or _FREE in states):
        if network:
            ask.notes.add("network")    # the Deny is avoided by coming through the named network
        return _NO, "", False
    if _U in states:
        return _MAYBE, next(kind for state, kind in found if state == _U), network
    return _YES, "", network


def _action(st: dict[str, Any], action: str) -> int:
    if ("Action" in st) == ("NotAction" in st):
        return _MAYBE
    negated = "NotAction" in st
    items = as_list(st["NotAction" if negated else "Action"])
    if any(isinstance(i, str) and _like(action, i.lower()) for i in items):
        return _NO if negated else _YES
    if not items or any(not isinstance(i, str) for i in items):
        return _MAYBE
    return _YES if negated else _NO


def _named(kind: Any, value: Any, who: Who, ask: Ask) -> Any:
    """One principal of a resource policy against the identity: how it names it (user, role, session, anyone,
    account), None (somebody else) or _MAYBE."""
    if not isinstance(value, str) or not isinstance(kind, str):
        return _MAYBE
    if kind in ("Service", "Federated"):
        return None
    if kind != "AWS":
        return _MAYBE                   # CanonicalUser may be this account's own
    if value == "*":
        return "anyone"
    if root := re.fullmatch(r"([0-9]{12})|arn:aws[a-z-]*:iam::([0-9]{12}):root", value):
        return "account" if (root[1] or root[2]) == who.account else None
    if value and value in (who.arn, who.ident):
        return who.kind if who.kind in ("user", "role") else _MAYBE
    if session := re.fullmatch(r"arn:aws[a-z-]*:sts::([0-9]{12}):assumed-role/([^/]+)/(.+)", value):
        if who.kind == "role" and session[1] == who.account and session[2] == who.name:
            if who.session:
                return "session" if session[3] == who.session else None
            ask.notes.add("session")
        return None
    if re.fullmatch(r"arn:aws[a-z-]*:(?:iam|sts)::[0-9]{12}:[^*?]+", value) or re.fullmatch(r"A[A-Z0-9]{15,}", value):
        return None
    return _MAYBE


_VIA = {"account": 1, "anyone": 2, "role": 3, "user": 4, "session": 4}


def _principal(st: dict[str, Any], who: Who, ask: Ask) -> tuple[int, str]:
    """(_NO, _MAYBE or _YES, how the identity is named) for a resource policy's statement."""
    if ("Principal" in st) == ("NotPrincipal" in st):
        return _MAYBE, ""
    negated = "NotPrincipal" in st
    value = st["NotPrincipal" if negated else "Principal"]
    if value == "*":
        found = ["anyone"]
    elif isinstance(value, dict) and value:
        found = [_named(kind, item, who, ask) for kind, items in value.items() for item in (as_list(items) or [None])]
    else:
        found = [_MAYBE]
    names = [f for f in found if isinstance(f, str)]
    if negated:
        # Everyone but the ones named. AWS's guide: with a Deny it always applies to an identity that has a permission
        # boundary; and whether naming the identity alone exempts it depends on the account being named too.
        if st.get("Effect") == "Deny" and who.boundary is not None:
            return _YES, "anyone"
        return (_MAYBE, "") if names or _MAYBE in found else (_YES, "anyone")
    if names:
        return _YES, max(names, key=lambda n: _VIA[n])
    return (_MAYBE, "") if _MAYBE in found else (_NO, "")


def _resource(st: dict[str, Any], who: Who, ask: Ask) -> tuple[int, list[tuple[Any, ...]], str]:
    """(_NO, _MAYBE or _YES, the scopes it covers, why maybe)."""
    if ("Resource" in st) == ("NotResource" in st):
        return _MAYBE, [ALL], PATTERN
    negated = "NotResource" in st
    patterns, odd = [], ""
    for item in as_list(st["NotResource" if negated else "Resource"]) or [None]:
        if isinstance(item, str) and who.kind == "user":
            item = re.sub(r"\$\{aws:username\}", lambda _: who.name, item, flags=re.IGNORECASE)
        if not isinstance(item, str) or VAR in item or len(item) > MAX_PATTERN:
            odd = LABEL if isinstance(item, str) and "principaltag/" in item.lower() else odd or PATTERN
        else:
            patterns.append(item)
    if ask.kind != "object":
        if any(_like(ask.target, p) for p in patterns):
            return (_NO if negated else _YES), [ALL], ""
        if odd:
            return _MAYBE, [ALL], odd
        return (_YES if negated else _NO), [ALL], ""
    scopes = sorted({s for p in patterns for rest in _rest(p, ask.target) if (s := _scope(rest))},
                    key=lambda s: (_RANK[s[0]], str(s[1:])))
    if ALL in scopes:
        scopes = [ALL]
    if not negated:
        return (_YES, scopes, "") if scopes else (_MAYBE, [ALL], odd) if odd else (_NO, [], "")
    if ALL in scopes:
        return _NO, [], ""
    if odd or any(s[0] != "prefix" for s in scopes):
        return _MAYBE, [ALL], odd or PATTERN
    return _YES, [("except", tuple(s[1] for s in scopes))] if scopes else [ALL], ""


def _read(doc: Any, who: Who, ask: Ask, *, resource: bool = False, **marks: Any) -> tuple[list[Hit], list[Hit]]:
    """(allows, denies): the statements of one document that match the question, surely or maybe. resource: a
    resource policy (the bucket's, an access point's, a key's), where the statement must also name the identity."""
    allows: list[Hit] = []
    denies: list[Hit] = []
    for st in _statements(doc):
        if st is None:
            hit = Hit(False, PATTERN, **marks)
            allows.append(hit)
            denies.append(hit)
            continue
        effect = st.get("Effect")
        sides = {"Allow": [allows], "Deny": [denies]}.get(effect if isinstance(effect, str) else "", [allows, denies])
        odd = len(sides) == 2 or bool(set(st) - PARTS)
        action = _action(st, ask.action)
        if action == _NO:
            continue
        named, via = _principal(st, who, ask) if resource else (_YES, "")
        if named == _NO:
            continue
        place, scopes, why = _resource(st, who, ask)
        if place == _NO:
            continue
        cond = st.get("Condition")
        by_arn = isinstance(cond, dict) and any(
            isinstance(key, str) and key.lower() == "aws:principalarn"
            for block in cond.values() if isinstance(block, dict) for key in block)
        sid = st.get("Sid") if isinstance(st.get("Sid"), str) else ""
        for side in sides:
            holds, kind, network = _condition(st, ask, side is denies)
            if holds == _NO:
                continue
            sure = not odd and min(action, named, place, holds) == _YES
            for scope in scopes:
                side.append(Hit(sure, "" if sure else kind or why or PATTERN, scope, sid=sid, via=via, by_arn=by_arn,
                                network=network, **marks))
    return allows, denies


# ------------------------------------------------------------ one question, one identity

def _better(a: Hit | None, b: Hit | None) -> Hit | None:
    if a is None or b is None:
        return a or b
    return b if (not b.sure, _RANK[b.scope[0]]) < (not a.sure, _RANK[a.scope[0]]) else a


def _within(hit: Hit, limits: list[Hit]) -> Hit | None:
    """An allow that only counts where one of the limits allows too (a boundary, the other side of an access point,
    a key policy that hands over to IAM)."""
    best = None
    for limit in limits:
        scope = _both(hit.scope, limit.scope)
        if scope is None:
            continue
        if scope == "?":
            found = hit.unsure()
        else:
            found = replace(hit, scope=scope, network=hit.network or limit.network)
            if not limit.sure:
                found = found.unsure(limit.kind)
        best = _better(best, found)
    return best


def _settle(allows: list[Hit], denies: list[Hit]) -> list[Hit]:
    """The allows that are left once every Deny has had its say."""
    out = []
    for hit in allows:
        alive: Hit | None = hit
        for deny in denies:
            assert alive is not None
            what = _against(deny.scope, alive.scope)
            if what == _APART:
                continue
            if not deny.sure:
                alive = alive.unsure(deny.kind)
            elif what == _COVERS:
                alive = None
                break
            elif isinstance(what, tuple):
                alive = replace(alive, scope=what)
            elif what == _UNKNOWN:
                alive = alive.unsure()
        if alive is not None:
            out.append(alive)
    return out


def _decide(who: Who, ask: Ask, doc: Any, *, has_policy: bool = True, only: str | None = None, soft: bool = False,
            key: bool = False) -> list[Hit]:
    """Every allow that stands for one question, from the identity's own policies and one resource policy.
    only: count the own allows of this group alone, and no resource policy's (what the group gives). soft: the own
    allows count as maybe (AWS's guide does not say they are enough there). key: a KMS key, where the own allows count
    only as far as the key's policy hands over to IAM."""
    own: list[Hit] = []
    denies: list[Hit] = []
    for name, group, policy in who.policies:
        allows, more = _read(policy, who, ask, where=OWN, policy=name, group=group)
        own += [a for a in allows if only is None or group == only]
        denies += more
    limits = None
    if who.boundary is not None:
        limits, more = _read(who.boundary[1], who, ask, where=OWN, policy=who.boundary[0])
        denies += more
    theirs: list[Hit] = []
    if has_policy:
        theirs, more = _read(doc, who, ask, resource=True, where=ADDED_HERE)
        denies += more

    def bounded(hit: Hit) -> Hit | None:
        return hit if limits is None else _within(hit, limits)

    found: list[Hit | None] = []
    handed = [t for t in theirs if t.via == "account"]
    for hit in own:
        hit = hit.unsure() if soft else hit
        found.append(bounded(_within(hit, handed) if key else hit) if not key or handed else None)
    for hit in theirs if only is None else []:
        if hit.via in ("user", "session") or (hit.via == "anyone" and (hit.by_arn or limits is None)):
            found.append(hit)
        elif hit.via == "role":
            found.append(bounded(hit))
        elif hit.via == "anyone":
            found.append(bounded(hit) or hit.unsure())      # everyone, with a boundary that does not allow: not said
        elif hit.via == "account" and not key:
            found.append(hit.unsure())  # the account named, in the same account: AWS's guide does not say it is enough
        elif not hit.via:
            found.append(hit.unsure())
    return _settle([f for f in found if f is not None], denies)


def _facts(who: Who, bucket: Bucket, point: Any = None) -> dict[str, Any]:
    """What is fixed about a request this identity makes for the bucket (condition keys in lower case)."""
    facts: dict[str, Any] = {
        "aws:principalaccount": who.account, "aws:principalisawsservice": "false",
        "aws:resourceaccount": bucket.account, "s3:resourceaccount": bucket.account,
        "s3express:resourceaccount": bucket.account,
        "aws:principaltype": "AssumedRole" if who.kind == "role" else "User",
        "s3:dataaccesspointarn": _ABSENT, "s3:dataaccesspointaccount": _ABSENT, "s3:accesspointnetworkorigin": _ABSENT}
    if who.kind != "member":
        facts["aws:principalarn"] = who.arn
    if who.kind == "user":
        facts["aws:username"] = who.name
        if who.ident:
            facts["aws:userid"] = who.ident
    elif who.kind == "role":
        facts["aws:username"] = _ABSENT
        facts["aws:userid"] = f"{who.ident}:{who.session}" if who.session and who.ident else Session(who.ident)
    if point is not None:
        facts["s3:dataaccesspointarn"] = point["arn"]
        facts["s3:dataaccesspointaccount"] = bucket.account
        if point.get("network") in ("VPC", "Internet"):
            facts["s3:accesspointnetworkorigin"] = point["network"]
        else:
            del facts["s3:accesspointnetworkorigin"]
    return facts


def _point_arn(bucket: Bucket, point: Any) -> str:
    arn = point.get("arn") if isinstance(point, dict) else None
    if isinstance(arn, str) and arn:
        return arn
    return f"arn:aws:s3:{bucket.region}:{bucket.account}:accesspoint/{point.get('name')}"


def _through_points(who: Who, bucket: Bucket, action: str, kind: str, notes: set[str]) -> list[Hit]:
    """Allows that hold only through one of the bucket's access points: the point's policy and the bucket's policy
    must both allow (the bucket's usually by handing over to the account's points)."""
    out: list[Hit] = []
    for point in bucket.points:
        if not isinstance(point, dict) or not isinstance(point.get("name"), str):
            out.append(Hit(False, PATTERN, where=ADDED_HERE))
            continue
        point = {**point, "arn": _point_arn(bucket, point)}
        facts = _facts(who, bucket, point)
        object_ask = kind == "object"
        bucket_side = _decide(who, Ask(action, kind, bucket.arn + "/" if object_ask else bucket.arn, facts, notes),
                              bucket.policy, has_policy=bucket.policy is not None, soft=True)
        if not bucket_side:
            continue
        policy = point["policy"] if "policy" in point else UNREADABLE
        point_side = _decide(who, Ask(action, kind, point["arn"] + ("/object/" if object_ask else ""), facts, notes),
                             policy, has_policy=policy is not None, soft=True)
        for hit in point_side:
            if found := _within(hit, bucket_side):
                out.append(replace(found, where=ADDED_HERE, point=point["name"],
                                   network=found.network or point.get("network") == "VPC"))
    return out


def _answer(hits: list[Hit], notes: set[str]) -> dict[str, Any]:
    """One answer from the allows that stand."""
    sure = [h for h in hits if h.sure]
    counted = sure or hits
    best = None
    for hit in counted:
        best = _better(best, hit)
    places = {h.where for h in counted}
    own = next((h for h in counted if h.where == OWN), None)
    here = next((h for h in counted if h.where == ADDED_HERE), None)
    scope = best.scope if best else ALL
    return {
        "answer": YES if sure else UNSURE if hits else NO,
        "reason": None if not counted else BOTH if len(places) == 2 else places.pop(),
        "policy": own.policy if own else None,
        "group": (own.group or None) if own else None,
        "sid": (here.sid or None) if here else None,
        "unsure": None if sure or not hits else next((h.kind for h in hits if h.kind), PATTERN),
        "folder": scope[1] if scope[0] == "prefix" and scope[1].endswith("/") else None,
        "pattern": None if scope == ALL or (scope[0] == "prefix" and scope[1].endswith("/")) else
        scope[1] + "*" if scope[0] == "prefix" else "all but " + ", ".join(scope[1]) if scope[0] == "except" else scope[1],
        "access_point": (best.point or None) if best else None,
        "network": bool(counted) and (("network" in notes) or any(h.network for h in counted)),
        "key": None,
    }


_ORDER = {NO: 0, UNSURE: 1, YES: 2}


def _key_check(who: Who, bucket: Bucket, operation: str) -> tuple[str, str]:
    """May the identity use the bucket's key for this operation (Decrypt, GenerateDataKey): (yes, no or unsure, why
    unsure). A bucket with S3's own keys or AWS's own KMS key needs nothing more."""
    if bucket.encryption is not None and not isinstance(bucket.encryption, dict):
        return UNSURE, PATTERN
    enc = bucket.encryption or {}
    algorithm, named = enc.get("algorithm"), enc.get("kms_key")
    if algorithm in (None, "AES256"):
        return YES, ""
    key = bucket.key if isinstance(bucket.key, dict) else {}
    arn = key.get("arn") if isinstance(key.get("arn"), str) else named if isinstance(named, str) else ""
    if not isinstance(algorithm, str) or not algorithm.startswith("aws:kms"):
        return UNSURE, PATTERN
    if key.get("manager") == "AWS" or (not named and not key) or str(named).endswith("alias/aws/s3"):
        return YES, ""                  # AWS's own key for S3: everyone in the account who may use S3 may use it
    parts = arn.split(":")
    if len(parts) < 6 or parts[4] != bucket.account or "policy" not in key or key["policy"] is None:
        return UNSURE, OTHER_KEY        # another account's key, or one whose rules were not read
    facts = {**_facts(who, bucket), "kms:calleraccount": bucket.account,
             CONTEXT_KEY: Context(bucket.arn, bucket.bucket_key is True)}
    if bucket.region and not bucket.express:       # through which name S3 asks for those is not known here: such a rule is "not sure"
        facts["kms:viaservice"] = f"s3.{bucket.region}.amazonaws.com"
    notes: set[str] = set()
    hits = _decide(who, Ask("kms:" + operation.lower(), "key", arn, facts, notes), key["policy"], key=True)
    if any(h.sure for h in hits):
        return YES, ""
    # A KMS grant names one identity and its operations; a Deny still wins over it.
    grants = key.get("grants")
    # (asked as if the key's policy allowed everyone, with its own Deny statements kept)
    stopped = _decide(who, Ask("kms:" + operation.lower(), "key", arn, facts, notes), {"Statement": [
        {"Effect": "Allow", "Principal": "*", "Action": "kms:*", "Resource": "*"}, *_statements(key["policy"])]}, key=True)
    maybe = bool(hits)
    for grant in grants if isinstance(grants, list) else [None]:
        if not isinstance(grant, dict) or not isinstance(grant.get("GranteePrincipal"), str) or \
                not isinstance(grant.get("Operations"), list) or not all(isinstance(o, str) for o in grant["Operations"]):
            maybe = maybe or bool(stopped)
            continue
        if grant.get("GranteePrincipal") != who.arn or not who.arn or operation not in grant["Operations"]:
            continue
        limits = grant.get("Constraints") or {}
        plain = not limits or (bucket.bucket_key is True and limits in (
            {"EncryptionContextSubset": {"aws:s3:arn": bucket.arn}}, {"EncryptionContextEquals": {"aws:s3:arn": bucket.arn}}))
        if plain and who.boundary is None and any(h.sure for h in stopped):
            return YES, ""
        maybe = maybe or bool(stopped)
    if maybe:
        return UNSURE, next((h.kind for h in hits if h.kind), OTHER_KEY if not isinstance(grants, list) else PATTERN)
    return NO, ""


def _questions(bucket: Bucket, cap: str) -> list[tuple[str, dict[str, Any]]]:
    """(action, what is fixed about that request) for one answer; a yes to any of them is enough."""
    if not bucket.express:
        return [(action, {}) for action in LEVELS.ACTIONS[cap]]
    if cap == "settings":
        return [(action, {}) for action in LEVELS.EXPRESS_SETTINGS]
    return [(LEVELS.SESSION, {"s3express:sessionmode": mode}) for mode in LEVELS.SESSION_MODES[cap]]


def _one(who: Who, bucket: Bucket, cap: str, action: str, fixed: dict[str, Any], only: str | None) -> dict[str, Any]:
    action = action.lower()
    kind = "object" if action in LEVELS.OBJECT_ACTIONS else "bucket"
    notes: set[str] = set()
    ask = Ask(action, kind, bucket.arn + "/" if kind == "object" else bucket.arn, {**_facts(who, bucket), **fixed}, notes)
    hits = _decide(who, ask, bucket.policy, has_policy=bucket.policy is not None, only=only)
    if bucket.points and only is None and cap != "settings" and not any(h.sure and h.scope == ALL for h in hits):
        hits += _through_points(who, bucket, action, kind, notes)
    answer = _answer(hits, notes)
    # An ACL of a bucket gives listing and writing, never reading (acl.py).
    if answer["answer"] == NO and cap != "settings" and (bucket.access_grants or (bucket.acl_open and cap != "read")):
        answer.update(answer=UNSURE, unsure=PATTERN)
    answer["session"] = "session" in notes      # a rule here is for one session of the role only: not counted
    return answer


def _capability(who: Who, bucket: Bucket, cap: str, only: str | None = None) -> dict[str, Any]:
    best: dict[str, Any] | None = None
    for action, fixed in _questions(bucket, cap):
        found = _one(who, bucket, cap, action, fixed, only)
        if best is None or _ORDER[found["answer"]] > _ORDER[best["answer"]]:
            best = found
        if best["answer"] == YES:
            break
    assert best is not None
    operation = {"read": "Decrypt", "add": "GenerateDataKey"}.get(cap)
    if operation and best["answer"] != NO:
        state, kind = _key_check(who, bucket, operation)
        if state == NO:
            best.update(answer=NO, key="stops", unsure=None)      # the bucket's rules allow it; the key does not
        elif state == UNSURE and best["answer"] == YES:
            best.update(answer=UNSURE, unsure=kind, key="unsure")
    return best


def answers_for(who: Who, bucket: Bucket, only: str | None = None) -> dict[str, Any]:
    """The five answers for one identity: read, list, add, delete and settings."""
    return {cap: _capability(who, bucket, cap, only) for cap in LEVELS.ACTIONS}


# ------------------------------------------------------------ the account's permissions document

def _rows(value: Any) -> list[Any]:
    return [] if value is None else value if isinstance(value, list) else [UNREADABLE]


def _managed(doc: dict[str, Any]) -> dict[str, tuple[str, Any]]:
    """The managed policies by ARN: (name, the default version's document)."""
    out: dict[str, tuple[str, Any]] = {}
    for p in _rows(doc.get("Policies")):
        if not isinstance(p, dict) or not isinstance(p.get("Arn"), str):
            continue
        current = [v.get("Document") for v in _rows(p.get("PolicyVersionList"))
                   if isinstance(v, dict) and v.get("IsDefaultVersion") is True]
        out[p["Arn"]] = (str(p.get("PolicyName") or p["Arn"].rsplit("/", 1)[-1]),
                         current[0] if len(current) == 1 else UNREADABLE)
    return out


def _attached(entry: dict[str, Any], inline: str, managed: dict[str, tuple[str, Any]], group: str = "") -> list[tuple[str, str, Any]]:
    """An identity's (or a group's) own policies: inline ones, then the managed ones attached. One that is not in the
    document (an AWS-managed policy that was not fetched) is kept as unreadable, so nothing is taken as a no."""
    out: list[tuple[str, str, Any]] = []
    for p in _rows(entry.get(inline)):
        out.append((str(p.get("PolicyName") or ""), group, p.get("PolicyDocument", UNREADABLE)) if isinstance(p, dict)
                   else ("", group, UNREADABLE))
    for p in _rows(entry.get("AttachedManagedPolicies")):
        arn = p.get("PolicyArn") if isinstance(p, dict) else None
        name, policy = managed.get(arn, ("", UNREADABLE)) if isinstance(arn, str) else ("", UNREADABLE)
        out.append((name or str((p.get("PolicyName") if isinstance(p, dict) else "") or arn or ""), group, policy))
    return out


def _boundary(entry: dict[str, Any], managed: dict[str, tuple[str, Any]]) -> tuple[str, Any] | None:
    found = entry.get("PermissionsBoundary")
    if found is None:
        return None
    arn = found.get("PermissionsBoundaryArn") if isinstance(found, dict) else None
    if not isinstance(arn, str):
        return ("", UNREADABLE)
    return managed.get(arn, (arn.rsplit("/", 1)[-1], UNREADABLE))


def identities(doc: Any, account: str) -> tuple[list[Who], dict[str, dict[str, Any]], bool]:
    """(users and roles of this account, the IAM groups by name, whether every entry could be read)."""
    if not isinstance(doc, dict):
        return [], {}, False
    managed = _managed(doc)
    whole = True
    groups: dict[str, dict[str, Any]] = {}
    for g in _rows(doc.get("GroupDetailList")):
        if not isinstance(g, dict) or not isinstance(g.get("GroupName"), str):
            whole = False
            continue
        groups[g["GroupName"]] = {"name": g["GroupName"], "arn": g.get("Arn") if isinstance(g.get("Arn"), str) else "",
                                  "policies": _attached(g, "GroupPolicyList", managed, g["GroupName"])}
    out: list[Who] = []
    for kind, listed, name_key, id_key, inline in (("user", "UserDetailList", "UserName", "UserId", "UserPolicyList"),
                                                   ("role", "RoleDetailList", "RoleName", "RoleId", "RolePolicyList")):
        for e in _rows(doc.get(listed)):
            if not isinstance(e, dict) or not isinstance(e.get("Arn"), str) or not isinstance(e.get(name_key), str):
                whole = False
                continue
            if f":{account}:" not in e["Arn"]:
                continue
            who = Who(kind, e[name_key], e["Arn"], e[id_key] if isinstance(e.get(id_key), str) else "", account,
                      e["Path"] if isinstance(e.get("Path"), str) else "/", policies=_attached(e, inline, managed),
                      boundary=_boundary(e, managed), trust=e.get("AssumeRolePolicyDocument"))
            for name in _rows(e.get("GroupList")) if kind == "user" else []:
                if isinstance(name, str) and name in groups:
                    who.groups.append(name)
                    who.policies += groups[name]["policies"]
                else:
                    who.policies.append(("", str(name) if isinstance(name, str) else "", UNREADABLE))
            out.append(who)
    return out, groups, whole


def sign_in_level(who: Who) -> str:
    """The Identity Center permission set a sign-in role was made for (AWSReservedSSO_NAME_suffix), else ""."""
    if who.kind != "role" or not who.path.startswith(SSO_PATH) or not who.name.startswith(SSO_ROLE):
        return ""
    return who.name[len(SSO_ROLE):].rsplit("_", 1)[0]


def who_uses(trust: Any) -> list[dict[str, str]]:
    """Who may use a role, from its trust policy: [{"kind": service, account, user, role, sign_in, federated, anyone
    or unknown, "name": ...}], in the order written, each once. Conditions are not followed here."""
    out: list[dict[str, str]] = []
    for st in _statements(trust):
        if st is None or st.get("Effect") != "Allow":
            found = [("unknown", "")] if st is None else []
        elif st.get("Principal") == "*":
            found = [("anyone", "")]
        elif isinstance(st.get("Principal"), dict):
            found = []
            for kind, items in st["Principal"].items():
                for item in as_list(items):
                    if not isinstance(item, str):
                        found.append(("unknown", ""))
                    elif kind == "Service":
                        found.append(("service", item))
                    elif kind == "Federated":
                        found.append(("sign_in" if ":saml-provider/AWSSSO_" in item else "federated", item))
                    elif kind == "AWS" and item == "*":
                        found.append(("anyone", ""))
                    elif kind == "AWS" and re.fullmatch(r"[0-9]{12}|arn:aws[a-z-]*:iam::[0-9]{12}:root", item):
                        found.append(("account", re.search(r"[0-9]{12}", item)[0]))     # type: ignore[index]
                    elif kind == "AWS" and re.fullmatch(r"arn:aws[a-z-]*:iam::[0-9]{12}:(user|role)/.+", item):
                        found.append((item.split(":")[5].split("/")[0], item))
                    else:
                        found.append(("unknown", item))
        else:
            found = [("unknown", "")]
        out += [{"kind": kind, "name": name} for kind, name in found if {"kind": kind, "name": name} not in out]
    return out


# ------------------------------------------------------------ the whole list

def _reason(answers: dict[str, Any]) -> str | None:
    """A row's reason from its four answers: the yes ones when there are any, else the unsure ones."""
    for wanted in (YES, UNSURE):
        found = {a["reason"] for cap, a in answers.items() if cap in LEVELS.FOUR and a["answer"] == wanted and a["reason"]}
        if found:
            return BOTH if len(found) > 1 or BOTH in found else found.pop()
    return None


def _row(answers: dict[str, Any], **first: Any) -> dict[str, Any]:
    return {**first, "answers": answers, **LEVELS.summary(answers), "reason": _reason(answers)}


def remade(row: dict[str, Any], answers: dict[str, Any]) -> dict[str, Any]:
    """A row with other answers: its level and reason worked out again (who_read.second_check)."""
    return {**row, **_row(answers)}


def signed_in_person(name: str, bucket: Bucket) -> dict[str, Any]:
    """Somebody from Identity Center, by sign-in name, as the bucket's own rules see them: one session of a sign-in role
    that has no permissions of its own. What their sign-in role gives besides is on the role's own row."""
    who = Who("role", f"{SSO_ROLE}any_0000000000000000", f"arn:aws:iam::{bucket.account}:role{SSO_PATH}{SSO_ROLE}any_0000000000000000",
              "AROA0000000000000000", bucket.account, SSO_PATH, session=name)
    return _row(answers_for(who, bucket), kind="person", source="identity_center", name=name)


def _most(found: list[dict[str, Any]]) -> dict[str, Any]:
    """The widest of several identities' answers, answer by answer."""
    return {cap: max((f[cap] for f in found), key=lambda a: _ORDER[a["answer"]]) for cap in LEVELS.ACTIONS}


def bucket_of(name: str, account: str, found: Any = None, *, region: str = "", key: Any = None, points: Any = None,
              access_grants: bool = False, acl: Any = None) -> Bucket:
    """The bucket's facts from what verify.describe read (policy, encryption, bucket_key), the key's own facts
    ({"arn", "manager", "policy", "grants"}) and the bucket's access points as access_points.read_point reads them
    (each with its name). acl: the bucket's ACL as acl.read_acl reads it; where ACLs are on and it is not given, a no
    for listing, adding or deleting becomes unsure."""
    found = found if isinstance(found, dict) else {}
    return Bucket(name, account, region, found.get("policy"), found.get("encryption"), found.get("bucket_key") is True,
                  key, list(points) if isinstance(points, (list, tuple)) else [] if points is None else [UNREADABLE],
                  access_grants, _acl_open(found, acl))


def _acl_open(found: dict[str, Any], acl: Any) -> bool:
    """Whether the bucket's own ACL lets everyone in, or may: ACLs on, public ones not ignored, and one open to
    everyone or an ACL that was not read."""
    if "object_ownership" not in found and acl is None:
        return False                    # nothing was said about ACLs at all
    ownership = found["object_ownership"] if "object_ownership" in found else \
        acl.get("ownership") if isinstance(acl, dict) else None
    block = found.get("public_access_block")
    if ownership == ACL_OFF or (isinstance(block, dict) and block.get("IgnorePublicAcls") is True):
        return False
    grants = acl.get("grants") if isinstance(acl, dict) else None
    if not isinstance(grants, list) or acl.get("error"):
        return True
    return any(not isinstance(g, dict) or g.get("public") is not False for g in grants)


def row_for(who: Who, bucket: Bucket) -> dict[str, Any]:
    """One user or role against one bucket. The one place such a pair is worked out: who_can_open asks it for everybody and
    one bucket, own_access.py for one person and every bucket."""
    row = _row(answers_for(who, bucket), kind=who.kind, name=who.name, arn=who.arn, id=who.ident, path=who.path)
    if who.kind == "user":
        row["groups"] = list(who.groups)
    else:
        row["used_by"] = who_uses(who.trust)
        row["sign_in"] = sign_in_level(who)
    return row


def who_can_open(bucket: Bucket, permissions: Any, group_roles: dict[str, str] | None = None) -> dict[str, Any]:
    """Every user and role of the account with its answers, then the groups.

    permissions: the account's document (iam:GetAccountAuthorizationDetails). group_roles: Identity Center groups and
    their sign-in roles (the setting group_roles, Settings > S3 > Groups).
    An IAM group's answers are what the group itself gives: the widest any of its people gets from the group's own
    policies (everything that stops that person counted), or, with nobody in it, what a newcomer would get.
    An Identity Center group's answers are its sign-in role's.
    """
    people, groups, whole = identities(permissions, bucket.account)
    rows = []
    by_role: dict[str, dict[str, Any]] = {}
    for who in people:
        row = row_for(who, bucket)
        if who.kind == "role":
            by_role[who.name] = row
        rows.append(row)
    group_rows = []
    for name, group in sorted(groups.items()):
        members = [w for w in people if name in w.groups]
        newcomer = Who("member", "", account=bucket.account, policies=list(group["policies"]), groups=[name])
        found = [answers_for(w, bucket, only=name) for w in members] or [answers_for(newcomer, bucket, only=name)]
        group_rows.append(_row(_most(found), kind="group", source="iam", name=name, arn=group["arn"],
                               people=sorted(w.name for w in members)))
    for slug, role in sorted((group_roles or {}).items()):
        mapped = by_role.get(role)
        answers = mapped["answers"] if mapped else {
            cap: {**_answer([Hit(False, PATTERN)], set()), "reason": None, "session": False} for cap in LEVELS.ACTIONS}
        group_rows.append(_row(answers, kind="group", source="identity_center", name=slug, role=role,
                               role_found=mapped is not None))
    return {"version": VERSION, "bucket": bucket.name, "complete": whole, "identities": rows, "groups": group_rows}
