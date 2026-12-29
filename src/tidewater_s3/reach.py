"""Who can reach a bucket: a read-only list from the bucket's own policy, the tool's grants and IAM Access Analyzer.

Nothing here changes anything. Sources, each entry saying which one it came from:

- grant: a grant the tool made (tw-s3 grant), read from the bucket's TwGrant tags.
- policy: a statement in the bucket policy that the tool did not make (added by hand or by another
  tool). TLS-only denials and the tool's own grant statements are not repeated.
- acl: a grant in the bucket's own ACL (S3's old permissions), where object ownership leaves ACLs on (acl.py).
- analyzer-external: an active IAM Access Analyzer finding: someone outside the analyzer's zone of
  trust (another account, or anyone) can reach the bucket. Free analyzers (type ACCOUNT or
  ORGANIZATION) make these.
- analyzer-internal: an active internal-access finding: a role or user inside the account or
  organization reaches the bucket through its own IAM policies. Only the paid internal-access
  analyzers make these; without one, people reaching it through their own IAM policies are not seen,
  and the list says so.

Analyzers are regional: only the ones in the bucket's region are read. If none is on, the list says
so and how to turn one on; the tool never makes one.
"""

from __future__ import annotations

import json
import re
from typing import Any, Callable


from . import acl as ACL
from . import express as EXPRESS
from . import shown as NAMES
from . import trouble as TR
from .change import locate
from .grants import CANT_DELETE, CANT_LIST, DELEGATE_SID, LEVEL_OF, grants, policy_statements
from . import network as NET
from . import policy_size as SIZE
from . import unread as UNREAD
from .openness import as_list, effect_of, is_anyone, like, open_to_anyone, statement_meaning
from .recipe import PlanRefused, TAG_MANAGED_BY, tls_only_policy
from .settings import Settings
from .verify import describe

EXTERNAL_TYPES = ("ACCOUNT", "ORGANIZATION")
INTERNAL_TYPES = ("ACCOUNT_INTERNAL_ACCESS", "ORGANIZATION_INTERNAL_ACCESS")
SOURCE_TEXT = {"grant": "grant made by tw-s3", "policy": "bucket policy, added outside tw-s3",
               "access-points": "bucket policy, made by tw-s3 for access points: each point's own policy says who",
               "network": "bucket policy, network rule made by tw-s3 (tw-s3 network)",
               "acl": "bucket ACL, S3's old permissions",
               "analyzer-external": "Access Analyzer: from outside", "analyzer-internal": "Access Analyzer: inside"}
OPEN_NOTE = "open to anyone, unless Block Public Access stops it"
OPEN_CONDITION = "; its condition does not limit who gets in"
UNKNOWN_CONDITION = "; whether its condition limits who gets in is not known"
SHOWN = 5            # names or places a line lists before "and N more"; --json has them all
SHOWN_CONDITION = 300   # characters of a condition on a line
MAX_FINDINGS = 200   # per analyzer; a bucket with more is cut short and says so
# How three of analyzer_part's notes start, so a page can tell them from the others (the Access card, access_card.py).
NOT_READ = "Could not read IAM Access Analyzer in "
NO_OUTSIDE = "No IAM Access Analyzer for outside access is on in "
NOT_LISTED = "Roles and users in this account that reach the bucket through their own IAM policies "
# Block Public Access's four switches, in the order S3 lists them, and what each stops in plain words.
SWITCHES = (("BlockPublicAcls", "new public ACLs"), ("IgnorePublicAcls", "public ACLs"),
            ("BlockPublicPolicy", "new public policies"), ("RestrictPublicBuckets", "public policies"))


def switches_off(pab: Any) -> list[str]:
    """The Block Public Access switches not on (all four when nothing is set or the reading is damaged). Only a
    real true counts as on: a reading of "false" or 1 is not one S3 sends, so it is not taken as blocking."""
    pab = pab if isinstance(pab, dict) else {}
    return [k for k, _ in SWITCHES if pab.get(k) is not True]


def fully_blocked(pab: Any) -> bool:
    """Whether all four Block Public Access switches are surely on."""
    return not switches_off(pab)


# Actions a wildcard is tried against (lower case), per word access_words gives.
WILDCARD_SAMPLES = (
    ("read", ("s3:getobject", "s3:getobjectversion", "s3express:createsession")),
    ("write", ("s3:putobject", "s3:restoreobject", "s3:abortmultipartupload", "s3express:createsession")),
    ("delete", ("s3:deleteobject", "s3:deleteobjectversion", "s3express:createsession")),
    ("list", ("s3:listbucket", "s3:listbucketversions", "s3:listbucketmultipartuploads", "s3express:createsession")),
    ("settings", ("s3:getbucketpolicy", "s3:putbucketpolicy", "s3:deletebucket", "s3:putlifecycleconfiguration",
                  "s3:getbuckettagging", "s3:putbuckettagging", "s3:putencryptionconfiguration")),
    ("read (key)", ("kms:decrypt",)),
    ("write (key)", ("kms:generatedatakey", "kms:encrypt")),
)


def access_words(actions: Any) -> str:
    """S3 actions in plain words: read, write, delete, list, settings, or everything."""
    items = as_list(actions)
    words: list[str] = []

    def add(word: str) -> None:
        if word not in words:
            words.append(word)

    for a in items:
        a = str(a)
        low = re.sub(r"\*+", "*", a.lower())
        if low in ("*", "s3:*", "s3express:*"):
            return "everything"
        if "*" in low or "?" in low:
            # A wildcard (s3:Get*, s3:*Object): every kind of access it can match, as IAM reads it (any case).
            for word, samples in WILDCARD_SAMPLES:
                if any(_like(low, s) for s in samples):
                    add(word)
            if not any(any(_like(low, s) for s in samples) for _, samples in WILDCARD_SAMPLES):
                add("settings")
            continue
        if low == "s3express:createsession":        # a session on a high-speed bucket: its files, all of it
            for word in ("read", "write", "delete", "list"):
                add(word)
        elif low.startswith("s3:getobject"):
            add("read")
        elif low.startswith(("s3:putobject", "s3:restoreobject", "s3:abortmultipartupload")):
            add("write")
        elif low.startswith("s3:deleteobject"):
            add("delete")
        elif low.startswith("s3:list"):
            add("list")
        elif low.startswith(("kms:decrypt",)):
            add("read (key)")
        elif low.startswith(("kms:generatedatakey", "kms:encrypt")):
            add("write (key)")
        else:
            add("settings")
    order = ["read", "write", "delete", "list", "settings", "read (key)", "write (key)"]
    return ", ".join(sorted(words, key=order.index)) or "nothing"


def _excepted(actions: Any) -> str:
    """NotAction in words. A kind of access is named only when all of it that counts is left out; else the action itself is
    named: "everything except settings" for one harmless setting would hide that the others are given."""
    words: list[str] = []
    for a in as_list(actions):
        low = re.sub(r"\*+", "*", str(a).lower())
        if low in ("*", "s3:*", "s3express:*"):
            return "everything"
        whole = [word for word, samples in WILDCARD_SAMPLES
                 if _like(low, samples[0]) and (word != "settings" or all(_like(low, s) for s in samples))]
        words += whole or [NAMES.visible(a)]
    return ", ".join(dict.fromkeys(words))


def _like(pattern: str, text: str) -> bool:
    """IAM's wildcards: * and ? only."""
    return like(text, pattern)


def statement_access(st: dict[str, Any]) -> str:
    """What a statement is about, in words, from its Action or NotAction."""
    if "Action" in st or "NotAction" not in st:
        return access_words(st.get("Action"))
    left_out = _excepted(st["NotAction"])
    return "nothing" if left_out == "everything" else f"everything except {left_out}" if left_out else "everything"


def statement_where(bucket: str, st: dict[str, Any]) -> str:
    """Where a statement counts, in words, from its Resource or NotResource."""
    if "Resource" in st or "NotResource" not in st:
        return where_words(bucket, st.get("Resource"))
    return all_but(where_words(bucket, st["NotResource"]), "the bucket")


def all_but(words: str, itself: str) -> str:
    """What a NotResource leaves, in words: everything but words. itself: what is left when all objects are among
    the exceptions."""
    left_out = words.split(", ")
    if "all objects" in left_out:
        return "nothing" if itself in left_out else itself
    return "all but " + words


def statement_who(st: dict[str, Any]) -> str:
    """Who a statement is about. NotPrincipal turns it round: everyone except the ones named (with Allow, that is anyone)."""
    if "NotPrincipal" in st and "Principal" not in st:
        return ("no one (its NotPrincipal leaves everyone out)" if is_anyone(st["NotPrincipal"]) else
                "anyone except " + principal_words(st["NotPrincipal"]))
    return principal_words(st.get("Principal"))


def principal_words(principal: Any) -> str:
    """{"AWS": arn} or "*" in plain words."""
    if principal in ("*", {"AWS": "*"}, ["*"]):
        return "anyone"
    if principal in (None, "", {}):
        return "no one named"
    if isinstance(principal, list):
        return ", ".join(dict.fromkeys("anyone" if p == "*" else str(p) for p in principal)) or "no one"
    if isinstance(principal, dict):
        parts = []
        for kind, value in sorted(principal.items()):
            values = as_list(value)
            parts += ["anyone" if v == "*" else (UNREAD.gone_words(str(v)) if kind == "AWS" else f"{kind} {v}") for v in values]
        return ", ".join(dict.fromkeys(parts)) or "no one"
    return str(principal)


def _places(bucket: str, resource: Any) -> list[str]:
    """One resource of a bucket's policy in words. A wildcard in the bucket's part counts when it can mean this bucket."""
    text = re.sub(r"\*+", "*", str(resource))
    both = ["the bucket", "all objects"]
    if text == "*":
        return both
    arn = re.fullmatch(r"arn:aws[a-z-]*:(?:s3:::|s3express:[^:]*:[^:]*:bucket/)([^/]*)(?:/(.*))?", text, re.DOTALL)
    if not arn or not _like(arn[1], bucket):
        # "bucket*" is met above; what is left is another bucket, or no S3 resource at all.
        return [NAMES.visible(resource)]
    key = arn[2]
    if key is None:
        return both if arn[1].endswith("*") else ["the bucket"]
    start = key.removesuffix("*")
    if not start:
        return ["all objects"]
    if start == key or start.endswith("/") or re.search(r"[*?]", start):
        return [NAMES.prefix(start if start.endswith("/") else key)]
    return [f"names starting with {NAMES.prefix(start)}"]       # "a*" is more than the one file "a"


def where_words(bucket: str, resources: Any) -> str:
    """Where a statement's resources point, in words: the bucket, all objects, a folder."""
    out = [words for r in as_list(resources) for words in _places(bucket, r)]
    return ", ".join(dict.fromkeys(out)) or "the bucket"


def _condition(cond: Any) -> str:
    return NAMES.visible(json.dumps(cond, sort_keys=True, separators=(",", ":"), ensure_ascii=False)) if cond else ""


def _network_words(st: dict[str, Any]) -> str:
    """"from VPC endpoint vpce-..." from a network rule statement (made by tw-s3 or changed by hand)."""
    cond = st.get("Condition")
    cond = cond.get("StringNotEquals") if isinstance(cond, dict) else None
    cond = cond if isinstance(cond, dict) else {}
    for kind, key in NET.KINDS.items():
        if key in cond:
            ids = cond[key] if isinstance(cond[key], list) else [cond[key]]
            return f"from {NET.KIND_WORDS[kind]}{'s' if len(ids) > 1 else ''} {', '.join(map(str, ids))}"
    return "from the named networks"


def _policy_entries(bucket: str, policy: dict[str, Any] | None, managed: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # Left out only when it says exactly what the tool writes: one of its names on a changed statement hides nothing.
    ours = [statement_meaning(s) for s in tls_only_policy(bucket)["Statement"] + managed]
    out = []
    for st in policy_statements(policy):
        if statement_meaning(st) in ours:
            continue
        sid = st.get("Sid")
        sid = sid if isinstance(sid, str) else "" if sid is None else json.dumps(sid)
        effect, public = effect_of(st), open_to_anyone(st)
        if sid == NET.SID and effect == "Deny" and is_anyone(st.get("Principal")):
            # Network-only: everyone is refused unless the request comes through the named endpoints or VPCs (fixed roles and
            # AWS services excepted); the Access Analyzer view shows it so nobody wonders why a request fails.
            out.append({"source": "network", "who": "anyone not " + _network_words(st),
                        "access": statement_access(st), "where": statement_where(bucket, st),
                        "effect": "Deny", "condition": _condition(st.get("Condition")),
                        "sid": sid, "public": False,
                        "note": "the tool's, backup and replication roles and AWS services are never refused"})
            continue
        if sid == DELEGATE_SID and not public:
            # Access points: object access only through access points of this account; each point's own policy says who.
            out.append({"source": "access-points", "who": "access points of this account",
                        "access": statement_access(st), "where": statement_where(bucket, st),
                        "effect": effect, "condition": _condition(st.get("Condition")),
                        "sid": sid, "public": False})
            continue
        limits = UNKNOWN_CONDITION if UNREAD.condition_puzzles(st.get("Condition")) else OPEN_CONDITION
        note = OPEN_NOTE + (limits if st.get("Condition") else "") if public else ""
        note = "; ".join(filter(None, (note, UNREAD.note(st))))
        out.append({
            "source": "policy", "who": statement_who(st),
            "access": statement_access(st), "where": statement_where(bucket, st),
            "effect": effect, "condition": _condition(st.get("Condition")),
            "sid": sid, "public": public, **({"note": note} if note else {})})
    return out


def _analyzers(client: Any) -> list[dict[str, Any]]:
    found, args = [], {}
    while True:
        page = client.list_analyzers(**args)
        found += [a for a in page.get("analyzers", [])
                  if a.get("status") == "ACTIVE" and a.get("type") in EXTERNAL_TYPES + INTERNAL_TYPES]
        if not page.get("nextToken"):
            return found
        args = {"nextToken": page["nextToken"]}


def _findings(client: Any, analyzer: str, arn: str) -> tuple[list[dict[str, Any]], bool]:
    """Active findings' details for this bucket; True when cut short at MAX_FINDINGS."""
    ids: list[str] = []
    more = False
    args: dict[str, Any] = {"analyzerArn": analyzer, "filter": {
        "resource": {"eq": [arn]}, "status": {"eq": ["ACTIVE"]}}}
    while True:
        page = client.list_findings_v2(**args)
        ids += [f["id"] for f in page.get("findings", [])]
        more = bool(page.get("nextToken"))
        if not more or len(ids) >= MAX_FINDINGS:
            break
        args["nextToken"] = page["nextToken"]
    out = []
    for ident in ids[:MAX_FINDINGS]:
        doc = client.get_finding_v2(analyzerArn=analyzer, id=ident)
        for detail in doc.get("findingDetails", []):
            ext, inner = detail.get("externalAccessDetails"), detail.get("internalAccessDetails")
            if ext:
                out.append({"source": "analyzer-external", "who": "anyone" if ext.get("isPublic")
                            else principal_words(ext.get("principal")),
                            "access": access_words(ext.get("action")), "where": "the bucket", "effect": "Allow",
                            "condition": _condition(ext.get("condition")), "public": bool(ext.get("isPublic")),
                            "via": ", ".join(s.get("type", "") for s in ext.get("sources") or []), "finding": ident})
            elif inner:
                out.append({"source": "analyzer-internal", "who": principal_words(inner.get("principal")),
                            "access": access_words(inner.get("action")), "where": "the bucket", "effect": "Allow",
                            "condition": _condition(inner.get("condition")), "public": False,
                            "via": ", ".join(s.get("type", "") for s in inner.get("sources") or []), "finding": ident})
    # Cut short: more than MAX_FINDINGS read, or exactly that many with another page still to come.
    return out, len(ids) > MAX_FINDINGS or (more and len(ids) >= MAX_FINDINGS)


def analyzer_part(client: Any, bucket: str, region: str, arn: str = "") -> tuple[list[dict[str, Any]], list[str], list[str]]:
    """(entries, analyzer names, notes) from IAM Access Analyzer in the bucket's region. arn: a high-speed bucket's own."""
    arn = arn or f"arn:aws:s3:::{bucket}"
    notes: list[str] = []
    try:
        analyzers = _analyzers(client)
    except Exception as e:
        why = TR.words(e) or "Check whether the role may read its findings."
        return [], [], [f"{NOT_READ}{region}. {why} "
                        "Only the bucket's own policy is listed."]
    entries: list[dict[str, Any]] = []
    for a in analyzers:
        try:
            found, cut = _findings(client, a["arn"], arn)
        except Exception as e:
            notes.append(TR.with_words(e, f"Could not read findings of analyzer {a.get('name')}."))
            continue
        entries += found
        if cut:
            notes.append(f"Analyzer {a.get('name')} has more than {MAX_FINDINGS} findings for this bucket; "
                         "the first are listed.")
    types = {a.get("type") for a in analyzers}
    if not types & set(EXTERNAL_TYPES):
        notes.append(f"{NO_OUTSIDE}{region}, so access from other "
                     "accounts through anything but this policy is not checked. It is free: turn it on in "
                     "the IAM console, Access Analyzer, Create analyzer (zone of trust: account or organization).")
    if not types & set(INTERNAL_TYPES):
        notes.append(f"{NOT_LISTED}"
                     "are not listed: that needs an internal-access analyzer (paid, per resource checked).")
    return entries, [a.get("name", "") for a in analyzers], notes


def who_can_reach(aws: Any, account: str, settings: Settings, bucket: str,
                  analyzer_for: Callable[[str], Any] | None = None, seen: dict[str, Any] | None = None) -> dict[str, Any]:
    """The read-only list. aws: has s3(region) (and client(service, region) when analyzer_for is not given).
    seen: a dict that gets what was read of the bucket (found, acl, grants), for who_read.listing."""
    region, client = locate(aws.s3, settings, bucket, account)
    found = describe(client, bucket, account)
    from .public_why import account_off     # it reads this module, so not at the top
    acl = ACL.read_acl(client, bucket, account, found)
    if seen is not None:
        seen.update(found=found, acl=acl, grants=recorded(found, settings))
    doc = reach_from(found, bucket, region, settings,
                     (analyzer_for or (lambda r: aws.client("accessanalyzer", r)))(region),
                     acl, account_off(aws, region, account))
    if filling := SIZE.near(found.get("policy"), recorded(found, settings)):
        doc["notes"].append(filling)
    return doc


def recorded(found: dict[str, Any], settings: Settings) -> list[Any]:
    """The grants in the bucket's tags; none for a bucket not the tool's, or with tags changed by hand."""
    tags = found.get("tags") or {}
    try:
        return grants(tags) if tags.get(TAG_MANAGED_BY) in settings.marks else []
    except PlanRefused:
        return []


def size_fact(found: dict[str, Any], settings: Settings) -> tuple[str, str, str]:
    """The pages' line for how full the policy is: its label, the size, and what to merge once it is filling up."""
    doc = found.get("policy")
    more = SIZE.advice(doc, recorded(found, settings)) if SIZE.size(doc) >= SIZE.NEAR else ""
    return ("Policy size", SIZE.words(doc), more or "S3 refuses a bucket policy over this; each grant adds to it")


def reach_from(found: dict[str, Any], bucket: str, region: str, settings: Settings, analyzer: Any,
               acl: dict[str, Any] | None = None, account_off: Any = None) -> dict[str, Any]:
    """The list from what was already read: found (verify.describe), acl (acl.read_acl; None: not asked for) and
    account_off (the account's own block's switches that are off, public_why.py; None: not read)."""
    tags = found.get("tags") or {}
    notes: list[str] = []
    managed = tags.get(TAG_MANAGED_BY) in settings.marks
    if not managed:
        notes.append(NOT_MANAGED)
    entries: list[dict[str, Any]] = []
    managed_statements: list[dict[str, Any]] = []
    try:
        items = grants(tags) if managed else []
    except PlanRefused:
        items = []
        notes.append("The grant tags were changed by hand; tw-s3 check reports it. Their statements are listed "
                     "as policy.")
    statements = [statement_meaning(s) for s in policy_statements(found.get("policy"))]
    for g in items:
        mine = g.statements(bucket)
        in_policy = all(statement_meaning(s) in statements for s in mine)
        if in_policy:
            managed_statements += mine
        entries.append({"source": "grant", "who": g.who, "principal": g.principal, "access": LEVEL_OF[g.mode], "level": g.level,
                        "where": g.folder or "all objects", "effect": "Allow", "condition": "", "public": False,
                        **({} if in_policy else {"note": "recorded but missing from the policy; tw-s3 check repairs it"})})
    if found.get("arn"):        # a high-speed bucket (express.describe): the same rule against plain HTTP, in its own words
        managed_statements.append(EXPRESS.tls_only(found["arn"]))
    entries += _policy_entries(bucket, found.get("policy"), managed_statements)
    notes += UNREAD.view_notes(found.get("policy"))
    # A repair leaves a statement it cannot read; it takes the others out.
    stays = any(open_to_anyone(s) for s in UNREAD.unread(found.get("policy"))) or bool(UNREAD.broken(found.get("policy")))
    off = switches_off(found.get("public_access_block"))
    if acl is not None:
        entries += ACL.entries(acl, off, account_off)
        notes += ACL.notes(acl)
    a_entries, names, a_notes = analyzer_part(analyzer, bucket, region, found.get("arn") or "") if analyzer is not None else ([], [], [])
    # An outside finding for a principal the tool granted is the grant seen again: mark it, keep it.
    granted = {g.principal for g in items if not g.is_identity} | {g.account for g in items if not g.is_identity}
    for e in a_entries:
        if e["source"] == "analyzer-external" and any(p in e["who"] for p in granted):
            e["note"] = "matches a grant made by tw-s3"
    entries += a_entries
    notes += a_notes
    public = {e["source"] for e in entries if e.get("public")}
    both_off = off if account_off is None else [k for k in off if k in account_off]   # S3 takes the stricter

    def whose(source: str) -> str:
        return "this bucket's" if STOPPED_BY[source] not in off else "the account's"
    if any(_gets_in(e, both_off) for e in entries):
        notes.insert(0, "Something here is open to anyone; tw-s3 check --fix-plan shows how to put the guardrails back"
                        + (". It leaves a statement it cannot read as it is: change that in the AWS console." if stays else "."))
    else:
        # Mixed: written for anyone, but the bucket's block stops public ACLs or public policies from working.
        if "acl" in public:
            notes.insert(0, f"The bucket's ACL has a grant for everyone, but {whose('acl')} Block Public Access stops it; "
                            "remove the grant, so nothing opens if the block is ever switched off.")
        if "policy" in public:
            notes.insert(0, f"A policy statement is written for anyone, but {whose('policy')} Block Public Access stops it "
                            "(only this account and AWS services get in); "
                            + ("this tool cannot read all of it, so take it out in the AWS console." if stays else
                               "tw-s3 check --fix-plan removes it."))
    if off:
        what = ", ".join(words for k, words in SWITCHES if k in off)
        notes.append(("Block Public Access is not set on this bucket" if len(off) == len(SWITCHES) else
                      f"Block Public Access on this bucket does not stop {what}") +
                     ("; the account's own Block Public Access (tw-s3 setup --block-public-access) may still stop "
                      "public access, and was not read here." if account_off is None else
                      "; the account's own stops all of it." if not both_off else
                      "; the account's own does not stop all of it either."))
    return {"bucket": bucket, "region": region, "managed": managed,
            # public: with the account's own block when it was read; public_off stays the bucket's own switches.
            "public": "not fully blocked" if both_off else "blocked", "public_off": off,
            **({} if account_off is None else {"account_off": [k for k, _ in SWITCHES if k in account_off]}),
            "policy_bytes": SIZE.size(found.get("policy")),
            "object_ownership": found.get("object_ownership"), "analyzers": names, "entries": entries, "notes": notes}


# On the console's pages the commands in the notes above are the button of the bucket's page that does the same (web.py's
# _repair_action; a test holds the two are the same words). The terminal keeps the commands.
REPAIR_BUTTON = "See the repair plan"
_ON_PAGES = (("tw-s3 check --fix-plan shows how to put the guardrails back",
              f"choose {REPAIR_BUTTON} on the bucket's page to put the guardrails back"),
             ("tw-s3 check --fix-plan removes it", f"{REPAIR_BUTTON} on the bucket's page removes it"),
             (" (tw-s3 setup --block-public-access)", ""))


def for_pages(doc: dict[str, Any]) -> dict[str, Any]:
    """reach_from's answer with its notes as the console says them: a button where the terminal names a command."""
    def said(note: str) -> str:
        for command, words in _ON_PAGES:
            note = note.replace(command, words)
        return note
    return {**doc, "notes": [said(n) for n in doc["notes"]]}


ON_THE_CARD = ("The bucket's Access card lists the roles and users of this account that reach it through their own permissions, "
               "once the tool may read them.")


NOT_MANAGED = "Not managed by this tool: everything in its policy is listed as made outside tw-s3."


def beside_the_card(notes: list[str]) -> list[str]:
    """The notes of a page that is not the Access card: it, not AWS's paid analyzer, has the account's own roles and users."""
    return [ON_THE_CARD if n.startswith(NOT_LISTED) else n for n in notes]


# The Block Public Access switch that stops what is written for anyone, by where it is written.
STOPPED_BY = {"policy": "RestrictPublicBuckets", "acl": "IgnorePublicAcls"}


def _gets_in(e: dict[str, Any], off: list[str]) -> bool:
    return bool(e.get("public")) and (e["source"] not in STOPPED_BY or STOPPED_BY[e["source"]] in off)


def is_open(doc: dict[str, Any] | None) -> bool:
    """Anyone gets in now: a finding says so, or a statement or ACL grant for anyone that neither the bucket's own
    block stops nor the account's (when that was read)."""
    if not doc:
        return False
    account = doc.get("account_off")
    off = doc["public_off"] if account is None else [k for k in doc["public_off"] if k in account]
    return any(_gets_in(e, off) for e in doc.get("entries", []))


# Not the toolkit's and_words: this one writes the rest as 1,200, puts anyone first and shows one name more before it cuts.
def _short(words: str) -> str:
    """A long list of names or places cut to the first few, "anyone" always among them."""
    items = words.split(", ")
    if len(items) <= SHOWN + 1:
        return words
    items.sort(key=lambda w: not w.startswith("anyone"))
    return ", ".join(items[:SHOWN]) + f" and {len(items) - SHOWN:,} more"


def entry_line(e: dict[str, Any]) -> str:
    """One entry in a line, the same on the command line and the pages. A grant from before today's levels says what it
    cannot do, as its level does everywhere: "can read-write, can't delete, on all objects"."""
    verb = "denied" if e.get("effect") == "Deny" else "can"
    less = next((words for words in (CANT_DELETE, CANT_LIST) if str(e.get("level", "")).endswith(words)), "")
    return f"{_short(e['who'])} {verb} {e['access']}{less + ',' if less else ''} on {_short(e['where'])}"


def shown_condition(condition: str) -> str:
    """A condition short enough for one line; --json has the whole."""
    return condition if len(condition) <= SHOWN_CONDITION else condition[:SHOWN_CONDITION - 1] + "…"


def entry_details(e: dict[str, Any]) -> str:
    """Where an entry was read from and what else is known, for a page's fact."""
    extra = [f"{k}: {shown_condition(e[k]) if k == 'condition' else e[k]}" for k in ("condition", "via", "note") if e.get(k)]
    return "; ".join([SOURCE_TEXT[e["source"]], *extra])


def text(doc: dict[str, Any], everyone: bool = False) -> str:
    """everyone: the account's own users and roles are listed above it, so it does not say that they are not."""
    lines = [f"Who can reach {doc['bucket']} ({doc['region']}); public access {doc['public']}:"]
    if not doc["entries"]:
        lines.append("  No one beyond the account's own IAM policies.")
    for e in doc["entries"]:
        lines.append(f"  {entry_line(e)} ({SOURCE_TEXT[e['source']]})")
        for key, label in (("condition", "only when"), ("via", "through"), ("note", "note")):
            if e.get(key):
                lines.append(f"    {label}: {shown_condition(e[key]) if key == 'condition' else e[key]}")
    if doc["policy_bytes"]:
        lines.append(f"  Bucket policy: {SIZE.kb(doc['policy_bytes'])} of the {SIZE.kb(SIZE.LIMIT)} S3 allows.")
    if ACL.acls_on(doc["object_ownership"]):
        lines.append(f"  Object ownership: {ACL.ownership_words(doc['object_ownership'])[0]}.")
    lines += [f"  Note: {n}" for n in doc["notes"] if not (everyone and n.startswith(NOT_LISTED))]
    return "\n".join(lines)
