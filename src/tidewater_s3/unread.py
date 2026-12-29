"""What this tool cannot read in a bucket's policy, and how plans leave it alone.

S3 replaces a bucket's policy whole, and most plans build the new one from the bucket's record. A statement added by hand that
the tool understands is replaced, and named. One it does not understand (a condition test, condition key or part it has
no words for) is never dropped or reworded: it goes into the new policy word for word, and the plan names it. Where that cannot
work, the plan is refused before its first call:

- the policy as a whole cannot be read (no JSON, a name given twice, parts that are no statement, an unknown version);
- the statement has a name this tool uses for its own, so both cannot stay;
- S3 would refuse to take it again: it names a user or role that was deleted. S3 then shows an ID (AIDA..., AROA...) where
  the ARN was, and takes no policy with one;
- it uses ${...} in a policy of the 2008 version, where that is plain text and not a variable.

Nothing here calls AWS.
"""
from __future__ import annotations

import json
import re
from typing import Any, Iterable

from tidewater_toolkit.measure import and_words
from tidewater_toolkit.strict_json import Twice, once_each

from . import shown as NAMES
from .openness import as_list, statement_meaning
from .recipe import PlanRefused, tls_only_policy

VERSION, OLD_VERSION = "2012-10-17", "2008-10-17"
UNREADABLE = "unreadable"       # the key a policy that is no JSON object is kept under, as text
PARTS = {"Sid", "Effect", "Principal", "NotPrincipal", "Action", "NotAction", "Resource", "NotResource", "Condition"}
WHO = {"AWS", "Service", "Federated", "CanonicalUser"}
_NUMBERS = ("Equals", "NotEquals", "LessThan", "LessThanEquals", "GreaterThan", "GreaterThanEquals")
TESTS = {t.lower() for t in (
    "StringEquals", "StringNotEquals", "StringEqualsIgnoreCase", "StringNotEqualsIgnoreCase", "StringLike", "StringNotLike",
    *("Numeric" + n for n in _NUMBERS), *("Date" + n for n in _NUMBERS), "Bool", "BinaryEquals", "IpAddress", "NotIpAddress",
    "ArnEquals", "ArnLike", "ArnNotEquals", "ArnNotLike")}
# The condition keys AWS documents for every service and for S3 (lower case); "/" at the end: a name of one's own follows.
KEYS = frozenset("aws:" + k for k in (
    "calledvia calledviafirst calledvialast chatbotsourcearn currenttime ec2instancesourceprivateipv4 ec2instancesourcevpc "
    "epochtime federatedprovider multifactorauthage multifactorauthpresent principalaccount principalarn "
    "principalisawsservice principalorgid principalorgpaths principalservicename principalservicenameslist principaltype "
    "referer requestedregion resourceaccount resourceorgid resourceorgpaths securetransport sourceaccount sourcearn "
    "sourceidentity sourceip sourceorgid sourceorgpaths sourceowner sourcevpc sourcevpcarn sourcevpce tagkeys tokenissuetime "
    "useragent userid username viaawsservice vpceaccount vpceorgid vpceorgpaths vpcsourceip").split()) | frozenset(
    "s3:" + k for k in (
    "accessgrantsinstancearn accesspointnetworkorigin authtype dataaccesspointaccount dataaccesspointarn delimiter if-match "
    "if-none-match inventoryaccessibleoptionalfields jobsuspendedcause locationconstraint max-keys object-lock-legal-hold "
    "object-lock-mode object-lock-remaining-retention-days object-lock-retain-until-date objectcreationoperation prefix "
    "requestobjecttagkeys resourceaccount signatureage signatureversion tlsversion versionid x-amz-acl x-amz-content-sha256 "
    "x-amz-copy-source x-amz-grant-full-control x-amz-grant-read x-amz-grant-read-acp x-amz-grant-write "
    "x-amz-grant-write-acp x-amz-metadata-directive x-amz-object-ownership x-amz-server-side-encryption "
    "x-amz-server-side-encryption-aws-kms-key-id x-amz-server-side-encryption-customer-algorithm x-amz-storage-class "
    "x-amz-website-redirect-location").split()) | {"identitystore:userid"}
KEY_STARTS = ("aws:principaltag/", "aws:requesttag/", "aws:resourcetag/", "s3:existingobjecttag/", "s3:requestobjecttag/",
              "s3:buckettag/")
GONE = re.compile(r"(AIDA|AROA)[A-Z0-9]{12,}")      # IAM's own ID of a user or a role
NOTES = ("The bucket policy has ", "Statements of the bucket policy ")     # how this module's notes on a plan start
SHOWN = 5       # statements a note names before "and N more"


def load(text: Any) -> dict[str, Any]:
    """A policy's text as S3 gives it. What cannot be read whole is kept as {"unreadable": text}: shown, never sent. That
    includes a name given twice in one place: reading keeps only the last, so part of the policy would go unseen."""
    try:
        doc = json.loads(text, object_pairs_hook=once_each)
    except (TypeError, ValueError, RecursionError, Twice):
        doc = None
    return doc if isinstance(doc, dict) else {UNREADABLE: str(text)}


def broken(doc: Any) -> str:
    """Why the policy as a whole cannot be read; "" when it can (its statements are looked at one by one)."""
    if doc is None:
        return ""
    if not isinstance(doc, dict) or UNREADABLE in doc:
        return "it is not JSON that reads one way only"
    if extra := sorted(set(doc) - {"Version", "Id", "Statement"}):
        return f"it has a part this tool does not know ({_listed(map(_short, extra))})"
    if doc.get("Version", OLD_VERSION) not in (VERSION, OLD_VERSION):
        return f"it is of a version this tool does not know ({_short(doc['Version'])})"
    if not isinstance(doc.get("Statement"), (dict, list, type(None))):
        return "its statements are no list"
    if odd := [i for i, s in enumerate(rows(doc), 1) if not isinstance(s, dict)]:
        return f"{'parts' if len(odd) > 1 else 'part'} {_listed(map(str, odd))} of it {'are' if len(odd) > 1 else 'is'} no statement"
    return ""


def _short(value: Any) -> str:
    text = NAMES.visible(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False))
    return text if len(text) <= 80 else text[:79] + "…"


def _listed(items: Iterable[str]) -> str:
    return and_words(items, most=SHOWN, spare_one=True, commas_only=True)


def _texts(value: Any) -> bool:
    return bool(as_list(value)) and all(isinstance(v, str) for v in as_list(value))


def condition_puzzles(cond: Any) -> list[str]:
    """What this tool does not know in a condition, in words."""
    if cond is None or cond == {}:
        return []
    if not isinstance(cond, dict):
        return ["its condition is not written as one"]
    out = []
    for test, block in cond.items():
        base = str(test).lower().removeprefix("forallvalues:").removeprefix("foranyvalue:")
        if base != "null" and base.removesuffix("ifexists") not in TESTS:
            out.append(f"the condition test {_short(test)}")
        if not isinstance(block, dict):
            out.append(f"what {_short(test)} looks at")
            continue
        for key, value in block.items():
            low = str(key).lower()
            if low not in KEYS and not low.startswith(KEY_STARTS):
                out.append(f"the condition key {_short(key)}")
            elif not all(isinstance(v, (str, int, float)) for v in as_list(value)) or value is None:
                out.append(f"the value of {_short(key)}")
    return list(dict.fromkeys(out))


def puzzles(st: dict[str, Any]) -> list[str]:
    """What this tool cannot read in a statement, in words; [] when it reads all of it."""
    out = [f"the part {_short(k)}" for k in st if k not in PARTS]
    if st.get("Effect") not in ("Allow", "Deny"):
        out.append("its Effect")
    for part in ("Principal", "Action", "Resource"):
        there = [p for p in (part, "Not" + part) if p in st]
        if len(there) != 1:
            out.append(f"both {part} and Not{part}" if there else f"no {part}")
            continue
        value = st[there[0]]
        if part == "Principal" and isinstance(value, dict):
            good = bool(value) and set(value) <= WHO and all(map(_texts, value.values()))
        else:       # S3 takes ["*"] for everyone too
            good = _texts(value) and (part != "Principal" or set(as_list(value)) == {"*"})
        if not good and not (part != "Principal" and value == []):
            out.append(f"its {there[0]}")
    return out + condition_puzzles(st.get("Condition"))


def note(st: dict[str, Any]) -> str:
    """For a statement in a list: what this tool cannot read in it; "" when it reads all of it."""
    return f"{CANNOT} all of it: {_listed(found)}" if (found := puzzles(st)) else ""


CANNOT = "this tool cannot read"


def gone(st: dict[str, Any]) -> list[str]:
    """The IDs of deleted users and roles a statement names."""
    found = [v for part in ("Principal", "NotPrincipal") if isinstance(st.get(part), dict) for v in as_list(st[part].get("AWS"))]
    return [v for v in found if isinstance(v, str) and GONE.fullmatch(v)]


def gone_words(principal: str) -> str:
    """A principal in words: S3 shows a deleted user's or role's ID where its ARN was."""
    if not GONE.fullmatch(principal):
        return principal
    return f"{principal} (a {'user' if principal.startswith('AIDA') else 'role'} that was deleted)"


def rows(doc: Any) -> list[Any]:
    """The statements of a policy document; none when it is no document."""
    return as_list(doc.get("Statement")) if isinstance(doc, dict) else []


def names(doc: Any, items: list[dict[str, Any]]) -> list[str]:
    """Each statement by its name, or by its place in the policy."""
    at = {id(s): i for i, s in enumerate(rows(doc), 1)}
    return [_short(s["Sid"]) if s.get("Sid") else f"statement {at.get(id(s), '?')}" for s in items]


def _tools_own_name(sid: Any) -> bool:
    from .grants import DELEGATE_SID, PREFIX
    from .malware import DENY
    from .network import SID
    own = {DELEGATE_SID, DENY, SID, *(s["Sid"] for s in tls_only_policy("b")["Statement"])}
    return isinstance(sid, str) and (sid in own or sid.startswith(PREFIX))


def unread(doc: Any) -> list[dict[str, Any]]:
    """The statements this tool cannot read in full."""
    return [s for s in rows(doc) if isinstance(s, dict) and puzzles(s)]


def refuse_unsendable(doc: Any, items: list[dict[str, Any]] | None = None, field: str = "policy") -> None:
    """Refuse a plan that would send this policy, or these statements of it, again where S3 or this tool cannot take that."""
    if why := broken(doc):
        raise PlanRefused({field: f"this tool cannot read the bucket's policy: {why}. S3 replaces a policy whole, so what it says would be "
                                  "lost. Put it right in the AWS console first (the bucket, Permissions, Bucket policy)"})
    items = [s for s in rows(doc) if isinstance(s, dict)] if items is None else items
    if dead := [s for s in items if gone(s)]:
        ids = _listed(dict.fromkeys(i for s in dead for i in gone(s)))
        raise PlanRefused({field: f"the bucket's policy names a user or role that was deleted ({ids}, in {_listed(names(doc, dead))}), and "
                                  "S3 takes no policy with one. Take it out in the AWS console first (the bucket, Permissions, "
                                  "Bucket policy)"})


def keep(want: dict[str, Any], found: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The policy a plan should end with: want, and after it every statement of found that this tool cannot read, word for word.
    Also those statements. Refused where that cannot be done."""
    from .plan import same
    if not found or same(found, want):
        return want, []
    if broken(found):
        refuse_unsendable(found)
    ours = [statement_meaning(s) for s in want["Statement"]]
    kept = [s for s in unread(found) if statement_meaning(s) not in ours]
    if not kept:
        return want, []
    if own := [s for s in kept if _tools_own_name(s.get("Sid"))]:
        raise PlanRefused({"policy": f"{_listed(names(found, own))} in the bucket's policy has a name this tool uses for its own statements, "
                                     f"but says something it cannot read ({_listed(puzzles(own[0]))}). Take it out or rename it "
                                     "in the AWS console first (the bucket, Permissions, Bucket policy)"})
    doc = {**want, "Statement": [*want["Statement"], *kept]}
    if same(found, doc):        # nothing of it is sent
        return doc, kept
    refuse_unsendable(found, kept)
    if found.get("Version", OLD_VERSION) != VERSION and any("${" in json.dumps(s) for s in kept):
        raise PlanRefused({"policy": f"{_listed(names(found, kept))} in the bucket's policy cannot be read by this tool, and would mean "
                                     "something else in a policy of today's version (${...} is plain text in the 2008 one). Look at it in the "
                                     "AWS console first (the bucket, Permissions, Bucket policy)"})
    return doc, kept


def also(want: dict[str, Any], kept: list[dict[str, Any]]) -> dict[str, Any]:
    """Another policy with the same statements kept, to compare with."""
    return {**want, "Statement": [*want["Statement"], *kept]} if kept else want


def or_as_is(want: dict[str, Any], found: Any) -> dict[str, Any]:
    """keep for a plan that does not write the bucket's policy, only compares it afterwards: nothing to refuse."""
    try:
        return keep(want, found)[0]
    except PlanRefused:
        return want


def kept_note(found: Any, kept: list[dict[str, Any]]) -> list[str]:
    """The plan's note on the statements it keeps."""
    from .openness import open_to_anyone
    if not kept:
        return []
    why = _listed(f"{name} ({_listed(puzzles(s))})" for name, s in zip(names(found, kept), kept))
    wide = (f" {'It' if len(kept) == 1 else 'One of them'} may let anyone in, as this tool reads it."
            if any(map(open_to_anyone, kept)) else "")
    return [f"The bucket policy has {'a statement' if len(kept) == 1 else f'{len(kept)} statements'} this tool cannot read in full: {why}. "
            f"{'It stays' if len(kept) == 1 else 'They stay'} word for word; look at {'it' if len(kept) == 1 else 'them'} in the AWS "
            f"console (the bucket, Permissions, Bucket policy).{wide}"]


def lost_note(found: Any, *docs: dict[str, Any]) -> list[str]:
    """The plan's note on statements made by hand that this tool reads, and that are in none of docs: a new policy ends them."""
    ours = [statement_meaning(s) for doc in docs for s in doc["Statement"]]
    lost = [s for s in rows(found) if isinstance(s, dict) and statement_meaning(s) not in ours]
    return [f"Statements of the bucket policy not in its record are removed: {_listed(names(found, lost))}."] if lost else []


def view_notes(doc: Any) -> list[str]:
    """For the lists of who can reach a bucket: that its policy cannot be read as a whole."""
    return [f"This tool cannot read all of the bucket's policy: {why}. What is listed here may not be everything; look at it in "
            "the AWS console (the bucket, Permissions, Bucket policy)."] if (why := broken(doc)) else []


def policy_words(doc: Any) -> str:
    """A policy too long to show, in words."""
    if isinstance(doc, dict) and UNREADABLE in doc:
        return "a policy this tool cannot read"
    n, odd = len(rows(doc)), len(unread(doc)) + sum(not isinstance(s, dict) for s in rows(doc))
    if not n:
        return "a policy with no statements"
    return f"a policy of {n} statement{'' if n == 1 else 's'}" + (
        f", {'' if odd == n else f'{odd} of '}which this tool cannot read in full" if odd else "")
