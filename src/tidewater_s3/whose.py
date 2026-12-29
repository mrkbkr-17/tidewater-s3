"""Whose the files in a bucket are, where ACLs are on.

With ACLs off ("bucket owner enforced", what the recipe sets) the bucket's own account owns every file. With them on, a
file another account uploaded belongs to that account: the bucket's account sees it in listings and may delete it, but
may not open it, and neither the bucket's policy nor a grant reaches it. S3 then answers only "access denied".

S3 names accounts here by canonical ID. Those are compared and then dropped: they are never shown or put in --json.
Everything here is asked on the person's own sign-in, reads only, and what cannot be read never stops a listing.
"""

from __future__ import annotations

from typing import Any

from tidewater_toolkit.apply import error_code

from .express_name import is_express
from .acl import acls_on

NO_CONTROLS = "OwnershipControlsNotFoundError"      # an old bucket where the choice was never made: ACLs are on
MARK = "another account's file"
TAKE_OVER = ("switch ACLs off, which makes every file in the bucket this account's (tw-s3 adopt, or tw-s3 check --fix-plan for a "
             "bucket it manages)")
EXPLAINED = (f"{MARK[0].upper()}{MARK[1:]}: ACLs are on for this bucket, so a file belongs to the account that uploaded it. This "
             "bucket's account can delete it but not open it, unless that account lets it. To open it, have it uploaded again with "
             f"the ACL bucket-owner-full-control, or {TAKE_OVER}.")
MIXED = ("ACLs are on for this bucket and the files here belong to more than one account. Your sign-in may not read which one "
         "is the bucket's own (s3:GetBucketAcl), so they are not marked.")


def on(client: Any, bucket: str, account: str) -> bool | None:
    """Whether ACLs are on for one of the account's own buckets; None when that could not be read."""
    if is_express(bucket):
        return False        # directory buckets have none
    try:
        answer = client.get_bucket_ownership_controls(Bucket=bucket, ExpectedBucketOwner=account)
    except Exception as e:
        return True if error_code(e) == NO_CONTROLS else None
    rules = (answer.get("OwnershipControls") or {}).get("Rules") or [{}]
    return acls_on(rules[0].get("ObjectOwnership"))


def bucket_owner(client: Any, bucket: str, account: str) -> str | None:
    """The canonical ID of the bucket's own account; None when the sign-in may not read it."""
    try:
        return (client.get_bucket_acl(Bucket=bucket, ExpectedBucketOwner=account).get("Owner") or {}).get("ID")
    except Exception:
        # None is "cannot tell": nothing is said about whose it is.
        return None


def mark(client: Any, bucket: str, account: str, doc: dict[str, Any]) -> None:
    """other_owner on each file and version of a page listed with its owners: whether it is another account's (None: not
    known, or a delete marker). mixed_owners on the page: there is more than one owner, but not which is the bucket's."""
    rows = [*doc["files"], *([doc["folder_marker"]] if doc.get("folder_marker") else [])]
    rows += [v for f in rows for v in f.get("versions") or []]
    found = {id(r): r.pop("owner_id", None) for r in rows}
    owners = {i for i in found.values() if i}
    mine = bucket_owner(client, bucket, account) if owners else None
    for r in rows:
        theirs = found[id(r)]
        r["other_owner"] = theirs != mine if theirs and mine else None
    doc["mixed_owners"] = mine is None and len(owners) > 1


def words(doc: dict[str, Any]) -> list[str]:
    """The line under a listing, when there is something to say."""
    rows = [*doc["files"], *([doc["folder_marker"]] if doc.get("folder_marker") else [])]
    if any(r.get("other_owner") for f in rows for r in (f, *(f.get("versions") or []))):
        return [EXPLAINED]
    return [MIXED] if doc.get("mixed_owners") else []


def _owner_of(client: Any, bucket: str, account: str, key: str, version_id: str) -> str | None:
    """The canonical ID of the account that owns a file, from a listing: S3 tells it there, also for one it refuses to open."""
    asked = {"Bucket": bucket, "Prefix": key, "ExpectedBucketOwner": account}
    if version_id:
        entries = client.list_object_versions(**asked).get("Versions") or []
    else:
        entries = client.list_objects_v2(**asked, MaxKeys=1, FetchOwner=True).get("Contents") or []
    return next(((e.get("Owner") or {}).get("ID") for e in entries
                 if e["Key"] == key and (not version_id or e.get("VersionId") == version_id)), None)


def not_ours(client: Any, bucket: str, account: str, key: str) -> dict[str, Any] | None:
    """The current version of a file that is another account's, as HeadObject would name it (ContentLength, VersionId), from a
    listing. None when it is not another account's, or that cannot be told."""
    try:
        if on(client, bucket, account) is not True:
            return None
        entries = client.list_object_versions(Bucket=bucket, Prefix=key, ExpectedBucketOwner=account).get("Versions") or []
        mine = bucket_owner(client, bucket, account)
    except Exception:
        # None is "cannot tell": the refusal is told as S3 gave it.
        return None
    for e in entries:
        theirs = (e.get("Owner") or {}).get("ID")
        if e["Key"] == key and e.get("IsLatest"):
            return ({"ContentLength": e.get("Size", 0), "VersionId": e.get("VersionId")}
                    if theirs and mine and theirs != mine else None)
    return None


def why_refused(client: Any, bucket: str, account: str, key: str, version_id: str = "") -> str:
    """Why S3 refused to open a file, when it is another account's; "" when it is not, or that cannot be told."""
    try:
        if on(client, bucket, account) is not True:
            return ""
        theirs, mine = _owner_of(client, bucket, account, key, version_id), bucket_owner(client, bucket, account)
    except Exception:
        # Words added to a refusal only: left out when it cannot be read.
        return ""
    if not theirs or not mine or theirs == mine:
        return ""
    return (f"S3 refused {key}: it belongs to another account, which uploaded it while ACLs were on for {bucket}. The bucket's "
            "account can delete such a file but not open it, and no grant changes that. Have it uploaded again with the ACL "
            f"bucket-owner-full-control, or {TAKE_OVER}. Nothing was changed.")
