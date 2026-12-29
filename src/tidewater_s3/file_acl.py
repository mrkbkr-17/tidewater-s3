"""The ACL of each file of a listing, on request: tw-s3 files NAME --acl.

Where ACLs are on for a bucket, a file can be shared by an ACL of its own, beside the bucket's policy and the bucket's
own ACL: with another account, or with anyone. S3's listings leave that out, so each file on the page is asked for its
own (GetObjectAcl, one small request a file or version, on the person's own sign-in). A file whose ACL lets anyone in is
flagged, with whether the bucket's Block Public Access stops it. Where ACLs are off no ACL counts, so none is asked for.

Read only: no ACL is ever changed. A file whose ACL the sign-in may not read is never taken for a closed one: it is
counted and named. Accounts are named by the start of their canonical ID, as in the bucket's own list; the whole ID is
neither shown nor put in --json.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any

from tidewater_toolkit.apply import error_code
from tidewater_toolkit.measure import and_words

from . import shown as NAMES
from .acl import grants_of
from .state import plural

AT_ONCE = 8             # files asked about side by side
NAMED = 5               # how many files a line names before it counts the rest
GRANTS_NAMED = 3        # how many grants a row names before it counts the rest
REFUSED = ("AccessDenied", "403")
GONE = ("NoSuchKey", "NoSuchVersion", "404", "NotFound")
NO_BLOCK = "NoSuchPublicAccessBlockConfiguration"
# What each permission of a file's ACL lets its holder do (a file's ACL has no WRITE).
CAN = {"READ": ("read",), "READ_ACP": ("read the ACL",), "WRITE_ACP": ("change the ACL",)}
CAN["FULL_CONTROL"] = tuple(w for words in tuple(CAN.values()) for w in words)
FLAG = "OPEN TO ANYONE"
NOT_READ = "ACL not read"
OWNER_ONLY = "ACL: its owner only"
OFF = ("ACLs are off for this bucket, so no file has an ACL of its own that counts: none was read. Only policies give "
       "access here.")
CLOSE = ("To close a file, switch ACLs off (tw-s3 adopt, or tw-s3 check --fix-plan for a bucket it manages) or have the "
         "bucket's Block Public Access ignore public ACLs; tw-s3 never changes an ACL itself.")


def _rows(doc: dict[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
    files = [*([doc["folder_marker"]] if doc.get("folder_marker") else []), *doc["files"]]
    if doc["versions"]:
        return [(f["key"], v["version_id"], v) for f in files for v in f["versions"]]
    return [(f["key"], "", f) for f in files]


def ignores_public(client: Any, bucket: str, owner: str) -> bool | None:
    """Whether the bucket's own Block Public Access ignores public ACLs; None when the sign-in may not read it."""
    try:
        answer = client.get_public_access_block(Bucket=bucket, ExpectedBucketOwner=owner)
    except Exception as e:
        # None is "cannot tell": the flag then says that it could not be read, never that the file is closed.
        return False if error_code(e) == NO_BLOCK else None
    return bool((answer.get("PublicAccessBlockConfiguration") or {}).get("IgnorePublicAcls"))


def add(client: Any, bucket: str, owner: str, doc: dict[str, Any], *, own: bool = True) -> None:
    """Gives each file or version of the page its acl ({grants, public}; None for a delete marker and where it was not
    read) and the page acl_view: what was looked at and which files are open to anyone. doc["acls_on"] False: nothing is
    asked. own False (another account's bucket): its Block Public Access is not ours to read."""
    rows = _rows(doc)
    if doc.get("acls_on") is False:
        for _, _, entry in rows:
            entry["acl"] = None
        doc["acl_view"] = {"read": False, "looked_at": 0, "shared": 0, "open_to_anyone": [], "blocked": None, "not_read": [],
                           "gone": 0, "folders_left_out": len(doc["folders"])}
        return

    def read(row: tuple[str, str, dict[str, Any]]) -> tuple[dict[str, Any] | None, str]:
        key, version_id, entry = row
        if entry.get("deleted"):
            return None, "marker"       # a delete marker has no ACL
        try:
            answer = client.get_object_acl(Bucket=bucket, Key=key, ExpectedBucketOwner=owner,
                                           **({"VersionId": version_id} if version_id else {}))
        except Exception as e:
            if error_code(e) in REFUSED:
                return None, "refused"
            if error_code(e) in GONE:
                return None, "gone"
            raise
        grants = [{"who": g["who"], "can": g["can"], "public": g["public"]} for g in grants_of(answer, CAN)]
        return {"grants": grants, "public": any(g["public"] for g in grants)}, "read"

    how: dict[str, list[str]] = {}
    with ThreadPoolExecutor(AT_ONCE) as pool:
        for (key, _, entry), (found, state) in zip(rows, pool.map(read, rows)):
            entry["acl"] = found
            how.setdefault(key, []).append(state)
    acls: dict[str, list[dict[str, Any]]] = {}
    for key, _, entry in rows:
        acls.setdefault(key, []).extend([entry["acl"]] if entry["acl"] else [])
    opened = [k for k, found in acls.items() if any(a["public"] for a in found)]
    doc["acl_view"] = {
        "read": True, "looked_at": len(how),
        "shared": sum(any(a["grants"] for a in found) for found in acls.values()),
        "open_to_anyone": opened,
        "blocked": (ignores_public(client, bucket, owner) if own else None) if opened else None,
        "not_read": [k for k, states in how.items() if "refused" in states],
        "gone": sum("gone" in states and "refused" not in states for states in how.values()),
        "folders_left_out": len(doc["folders"])}


def _grant(g: dict[str, Any]) -> str:
    return f"{g['who']} can {', '.join(g['can'])}"


def row_words(acl: dict[str, Any] | None, blocked: bool | None) -> str:
    """One file's or version's ACL: who it lets in beside its owner, with the flag first when that is anyone."""
    if acl is None:
        return NOT_READ
    if not acl["grants"]:
        return OWNER_ONLY
    more = len(acl["grants"]) - GRANTS_NAMED
    said = "ACL: " + "; ".join(map(_grant, acl["grants"][:GRANTS_NAMED])) + (f"; and {more} more" if more > 0 else "")
    if not acl["public"]:
        return said
    return f"{said} (stopped by Block Public Access)" if blocked else f"{FLAG}, {said}"


def _some(keys: list[str]) -> str:
    return and_words(map(NAMES.visible, keys), most=NAMED, commas_only=True)


def lines(doc: dict[str, Any]) -> list[str]:
    """Under a listing: which files are open to anyone, and what could not be told."""
    v = doc.get("acl_view")
    if not v:
        return []
    if not v["read"]:
        return [OFF]
    out, n, opened = [], v["looked_at"], v["open_to_anyone"]
    one = len(opened) == 1
    if not n:
        out.append("There is no file on this page to read an ACL of.")
    elif opened and v["blocked"]:
        out.append(f"{plural(len(opened), 'file')} on this page {'has' if one else 'have'} an ACL of {'its' if one else 'their'} own "
                   f"that lets anyone in: {_some(opened)}. This bucket's Block Public Access ignores public ACLs, so no one "
                   "gets in that way while it stays on.")
    elif opened:
        stops = ("This bucket's Block Public Access does not stop it; the account's own may." if v["blocked"] is False else
                 "Whether Block Public Access stops it could not be read.")
        out.append(f"{FLAG}: {plural(len(opened), 'file')} on this page, by an ACL of {'its' if one else 'their'} own: {_some(opened)}. "
                   f"{stops} {CLOSE}")
    elif len(v["not_read"]) < n:
        who = "No file whose ACL could be read" if v["not_read"] or v["gone"] else "No file on this page"
        out.append(f"{who} is open to anyone by an ACL of its own ({plural(n, 'file')} looked at"
                   + (f", {v['shared']} shared with someone named" if v["shared"] else "") + ").")
    if opened and doc["versions"]:
        out.append("An older version keeps its own ACL: one that is open stays open to whoever knows its version ID.")
    if v["not_read"]:
        many = len(v["not_read"]) != 1
        out.append(f"Your sign-in may not read the ACL of {plural(len(v['not_read']), 'file')}, so {'they' if many else 'it'} may be "
                   f"open too: {_some(v['not_read'])}. Reading one takes "
                   f"{'s3:GetObjectVersionAcl' if doc['versions'] else 's3:GetObjectAcl'}, which no tw-s3 grant gives; another "
                   "account's file shows its ACL only when that account allows it.")
    if v["gone"]:
        out.append(f"{plural(v['gone'], 'file')} went away while the ACLs were read.")
    if v["folders_left_out"] and n:
        many = v["folders_left_out"] != 1
        out.append(f"Files inside the {v['folders_left_out']} folder{'s' if many else ''} here were not looked at; name "
                   f"{'a' if many else 'the'} folder to look in it.")
    return out
