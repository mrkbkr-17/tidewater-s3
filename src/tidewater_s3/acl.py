"""Object ownership and the bucket's own ACL, S3's old permissions, in plain words. Read only: no ACL is ever changed.

Object ownership says whether ACLs count at all. "Bucket owner enforced" (what the recipe sets) switches them off: only
policies give access, and an ACL left from before does nothing, so it is not asked for. With any other choice, and on
an old bucket where none was ever made, ACLs are on, and a grant in the bucket's ACL works beside the policy.

Two of S3's grantee groups are everyone: AllUsers (anyone, no sign-in) and AuthenticatedUsers (anyone with any AWS
account, not only yours). Block Public Access stops both while its switch IgnorePublicAcls is on.

A bucket's ACL gives listing and writing, never reading: each file has an ACL of its own for that, which is not read
here (one request per file, on files the tool's role may not touch). Where ACLs are on, the notes say so.
"""

from __future__ import annotations

from typing import Any

from tidewater_toolkit.apply import error_code

from . import trouble as TR

OFF = "BucketOwnerEnforced"
# Object ownership as S3 names it -> (in words, what it means).
OWNERSHIP = {
    OFF: ("ACLs off", "the bucket's own account owns every file, and only policies give access"),
    "BucketOwnerPreferred": ("ACLs on, bucket owner preferred",
                             "ACLs can give access beside the policy; files others upload belong to this account only "
                             "when they are sent with the ACL bucket-owner-full-control"),
    "ObjectWriter": ("ACLs on, the uploader owns each file",
                     "ACLs can give access beside the policy; a file another account uploads belongs to that account"),
}
NOT_SET = ("ACLs on (never set)", "as on buckets made before April 2023: ACLs can give access beside the policy, and a "
                                  "file another account uploads belongs to that account")
GROUPS = "http://acs.amazonaws.com/groups/"
EVERYONE = {GROUPS + "global/AllUsers": "anyone",
            GROUPS + "global/AuthenticatedUsers": "anyone with an AWS account (any account, not only yours)"}
LOG_DELIVERY = GROUPS + "s3/LogDelivery"
# The account AWS's content network (CDN) writes its legacy standard logs from, as AWS's guide names it: AWS's own, not a
# stranger's.
CDN_LOGS = "c4c1ede66af53448b93c283ce9448c4ba468c9432aa01d700d3878632f77d2d0"
LOG_WRITERS = {LOG_DELIVERY: "S3's log delivery service", CDN_LOGS: "AWS's log delivery for its content network (CDN)"}
NAMED_AT_MOST = 5       # grants named in one sentence (S3 allows 100 in an ACL)
# What each permission of a bucket's ACL lets its holder do.
CAN = {"READ": ("list",), "WRITE": ("write",), "READ_ACP": ("read the ACL",), "WRITE_ACP": ("change the ACL",)}
CAN["FULL_CONTROL"] = tuple(w for words in tuple(CAN.values()) for w in words)
ORDER = CAN["FULL_CONTROL"]


def acls_on(ownership: Any) -> bool:
    """Whether ACLs count on a bucket with this Object Ownership setting; one that could not be read counts as on."""
    return ownership != OFF


def ownership_words(ownership: Any) -> tuple[str, str]:
    """(value, details) for a page; a choice S3 adds later is shown as S3 names it."""
    if ownership is None:
        return NOT_SET
    return OWNERSHIP.get(ownership, (str(ownership), "a choice this version does not know; ACLs may give access"))


def read_acl(client: Any, bucket: str, account: str, found: dict[str, Any]) -> dict[str, Any]:
    """{"ownership", "on", "grants", "error"}: the grants to others than the bucket's owner, one per grantee. Never
    raises: an ACL that cannot be read is said in the notes, and the rest of the page still shows."""
    ownership = found.get("object_ownership")
    out: dict[str, Any] = {"ownership": ownership, "on": acls_on(ownership), "grants": [], "error": None}
    if out["on"]:
        try:
            out["grants"] = grants_of(client.get_bucket_acl(Bucket=bucket, ExpectedBucketOwner=account))
        except Exception as e:
            code = error_code(e) or type(e).__name__
            out["error"] = TR.why(e)
            out["denied"] = code == "AccessDenied"
    return out


def grants_of(answer: dict[str, Any], can: dict[str, tuple[str, ...]] | None = None) -> list[dict[str, Any]]:
    """[{who, principal, can, public}] from GetBucketAcl: the owner's own grant left out, one entry per grantee.
    can: what each permission lets its holder do, when it is not a bucket's ACL (file_acl.py: a file's own)."""
    can = can or CAN
    order = can["FULL_CONTROL"]
    owner = (answer.get("Owner") or {}).get("ID")
    by: dict[str, dict[str, Any]] = {}
    for g in answer.get("Grants") or []:
        grantee = g.get("Grantee") or {}
        ident = grantee.get("URI") or grantee.get("ID") or grantee.get("EmailAddress") or ""
        if owner and grantee.get("ID") == owner:
            continue
        if ident in EVERYONE:
            who, public = EVERYONE[ident], True
        elif ident in LOG_WRITERS:
            who, public = LOG_WRITERS[ident], False
        elif grantee.get("URI"):     # a group nobody told us about: looked at, not passed over
            who, public = f"the S3 group {ident.rsplit('/', 1)[-1]}", True
        elif grantee.get("ID"):
            who, public = f"another AWS account (canonical ID {ident[:8]}…)", False
        else:
            who, public = ident or "no one named", False
        entry = by.setdefault(ident, {"who": who, "principal": ident, "can": [], "public": public})
        entry["can"] += [w for w in can.get(g.get("Permission"), (str(g.get("Permission")),)) if w not in entry["can"]]
    for entry in by.values():
        entry["can"].sort(key=lambda w: order.index(w) if w in order else len(order))
    return sorted(by.values(), key=lambda e: (not e["public"], e["who"]))


def entries(acl: dict[str, Any], public_off: list[str], account_off: Any = None) -> list[dict[str, Any]]:
    """The grants as entries of the who list (reach.py). account_off: the account's own switches that are off; None
    when that block was not read."""
    out = []
    for g in acl["grants"]:
        notes = []
        if g["public"]:
            notes.append("this bucket's Block Public Access stops it" if "IgnorePublicAcls" not in public_off else
                         "open to anyone, unless the account's own Block Public Access stops it" if account_off is None else
                         "open to anyone: no Block Public Access stops it" if "IgnorePublicAcls" in account_off else
                         "the account's own Block Public Access stops it")
        if "change the ACL" in g["can"]:
            notes.append("whoever may change the ACL can give themselves and others more")
        out.append({"source": "acl", "who": g["who"], "principal": g["principal"], "access": ", ".join(g["can"]),
                    "where": "the bucket", "effect": "Allow", "condition": "", "public": g["public"],
                    **({"note": "; ".join(notes)} if notes else {})})
    return out


def notes(acl: dict[str, Any]) -> list[str]:
    """What the list cannot show about ACLs; nothing where they are off."""
    if not acl["on"]:
        return []
    out = []
    if acl["error"]:
        out.append(f"ACLs are on for this bucket and its ACL could not be read. {acl['error']}"
                   + (" The tool's role may predate this: tw-s3 setup adds the permission s3:GetBucketAcl."
                      if acl.get("denied") else "") + " It may give access that is not listed.")
    out.append("ACLs are on, so a single file can also be shared, even with anyone, by an ACL of its own; those are not "
               "read here.")
    if acl["ownership"] != "BucketOwnerPreferred":
        out.append("A file another account uploaded belongs to that account: the bucket policy and the grants listed here do not "
                   "reach it, and this account cannot open it (tw-s3 files marks such files).")
    else:
        out.append("A file another account uploaded without the ACL bucket-owner-full-control belongs to that account: the bucket "
                   "policy and the grants listed here do not reach it (tw-s3 files marks such files).")
    return out


def _named(grants: list[dict[str, Any]]) -> str:
    more = len(grants) - NAMED_AT_MOST
    return "; ".join(f"{g['who']} can {', '.join(g['can'])}" for g in grants[:NAMED_AT_MOST]) + (
        f"; and {more} more" if more > 0 else "")


def switches_off(call: Any) -> bool:
    """Whether a plan's call turns ACLs off."""
    if call.operation != "PutBucketOwnershipControls":
        return False
    rules = (call.parameters.get("OwnershipControls") or {}).get("Rules") or [{}]
    return rules[0].get("ObjectOwnership") == OFF


def in_the_way(acl: dict[str, Any]) -> str:
    """The grants for which S3 would refuse to switch ACLs off, so that an apply can say so before its first call; "" when none
    are known (an ACL that could not be read is left to S3's own answer)."""
    return _named(acl["grants"]) if acl["on"] else ""


def adopt_note(acl: dict[str, Any]) -> str:
    """Adopt switches ACLs off: whose access that ends, and what S3 asks for first."""
    lead = ("ACLs will be switched off: access given by ACLs stops. Files other accounts uploaded then belong to this account, and "
            "the bucket policy counts for them too. Uploads that set an ACL other than bucket-owner-full-control are refused. ")
    if not acl["grants"]:
        return lead + ("S3 refuses this step while the bucket's own ACL grants access to anyone else; "
                       + ("its ACL could not be read, so look at it first." if acl["error"] else
                          "it grants none now."))
    logs = any(g["principal"] in LOG_WRITERS for g in acl["grants"])
    return (lead + f"The bucket's own ACL gives access now: {_named(acl['grants'])}. S3 refuses this step until "
            f"{'that grant is' if len(acl['grants']) == 1 else 'those grants are'} removed, so remove "
            f"{'it' if len(acl['grants']) == 1 else 'them'} first."
            + (" Logs are delivered here through such a grant and stop without it: send them to another bucket first." if logs else ""))
