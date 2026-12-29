"""Requester Pays and transfer acceleration: two bucket settings that change who pays, or what, in plain words. Read only:
the tool sets neither, and they are no part of the recipe.

Agreeing to pay: only with --agree-to-pay OWNER on tw-s3 files and get, for that one command. It names the account that owns the
bucket, so S3 refuses when the bucket is someone else's after all. files.Agreed sends the header, for reads only; nothing else in the tool does.

Requester Pays: S3 charges the account that makes a request for it and for the download, and refuses a request from
another account that does not say it agrees to pay (the header x-amz-request-payer). The bucket's own account needs no
header and pays for its own requests, share links signed by its people included. Storage stays on the owner's bill.

Transfer acceleration: a second address for the bucket, through AWS's edge locations, at an extra price per GB. Only
requests sent to that address use it. Once on it can only be suspended, never removed. S3 offers it only for names
without dots, not for directory buckets, and not in every partition (not in AWS GovCloud (US) or China). tw-s3 never
uses that address, whatever the AWS profile says (retries.NO_ACCELERATE): its downloads, uploads and share links cost as usual.
"""

from __future__ import annotations

from typing import Any, Callable

from .express_name import is_express


def is_on(ask: Callable[..., dict[str, Any]], bucket: str, account: str) -> bool | None:
    """ask: the client's get_bucket_request_payment. Whether one of the account's own buckets is Requester Pays. None: it could not be read, which stops nothing, as the
    bucket's own account pays for its requests either way."""
    if is_express(bucket):
        return False        # directory buckets do not have it
    try:
        payer = ask(Bucket=bucket, ExpectedBucketOwner=account).get("Payer")
    except Exception:
        # None is "cannot tell": nothing is said about who pays.
        return None
    return {"Requester": True, "BucketOwner": False}.get(payer)


def listing_words(on: bool | None, agreed: bool) -> str:
    """The line under a listing: who pays for it, when that is not simply the bucket's own account as usual."""
    if agreed:
        return ("Requester Pays: S3 charged your account for this listing, as you agreed. Downloads are charged to it too." if on else
                "S3 did not say that it charged your account, so this bucket's owner pays for this listing.")
    return ("Requester Pays is on: this listing is charged to this account, which owns the bucket. Other accounts pay for "
            "their own requests and downloads." if on else "")


def copy_words(bucket: str, on: bool | None, destination: str, dest_on: bool | None, dest_account: str) -> str:
    """The note in a replication plan: who pays for the copies. dest_account: "" when it is the bucket's own account."""
    if dest_account:
        text = (f"Who pays: this account for sending the copies, account {dest_account} for storing them. S3 does not copy to a "
                f"Requester Pays bucket in another account, and the tool cannot look there: make sure Requester Pays is off on {destination}.")
    else:
        text = f"Who pays: this account, for sending the copies and for storing them, as it owns {bucket} and {destination}."
    named = [name for name, is_set in ((bucket, on), (destination, dest_on)) if is_set]
    if named:
        text += (f" Requester Pays is on for {' and '.join(named)}; that charges other accounts for their own requests, not for "
                 "S3's copying.")
    unread = [name for name, is_set in ((bucket, on), (destination, False if dest_account else dest_on)) if is_set is None]
    if unread:
        text += f" Whether {' and '.join(unread)} is Requester Pays could not be read (tw-s3 setup shows a missing permission)."
    return text


def requester_pays(client: Any, bucket: str, account: str) -> tuple[str, str]:
    """(value, details) for the bucket page."""
    payer = client.get_bucket_request_payment(Bucket=bucket, ExpectedBucketOwner=account).get("Payer")
    if payer == "Requester":
        return ("on: other accounts pay for their own requests and downloads",
                "S3 refuses a request from another account unless it agrees to pay (AWS CLI: --request-payer requester), "
                "and any request without a sign-in. This account still pays for storage, its own requests and share "
                "links its people make")
    if payer == "BucketOwner":
        return "off", "this account pays for every request and download, whoever makes it"
    return "not known", "S3 did not say who pays"


# Partitions where AWS does not offer transfer acceleration (region names start so).
NOT_OFFERED_IN = ("cn-", "us-gov-", "us-iso")
# What S3 answers when a bucket or a region cannot have it at all.
NOT_OFFERED_CODES = frozenset({"NotImplemented", "MethodNotAllowed", "UnsupportedOperation", "InvalidRequest"})
TOOL_USES_USUAL = ("tw-s3's downloads, uploads and share links always use the usual address, so they never cost the extra, "
                   "whatever your AWS profile says")


def cannot_accelerate(bucket: str, region: str = "") -> str:
    """Why S3 cannot turn transfer acceleration on for this bucket, in plain words, or "" when it can."""
    if is_express(bucket):
        return "directory buckets do not have it"
    if "." in bucket:
        return "S3 offers it only for bucket names without dots, and this name has dots"
    if region.startswith(NOT_OFFERED_IN):
        return f"AWS does not offer it in {region}"
    return ""


def acceleration(client: Any, bucket: str, account: str, region: str = "") -> tuple[str, str]:
    """(value, details) for the bucket page. Not asked when S3 cannot have it for this bucket (no call is made)."""
    if why := cannot_accelerate(bucket, region):
        return "not available", f"{why}; requests go straight to the bucket's region, which works as usual"
    try:
        status = client.get_bucket_accelerate_configuration(Bucket=bucket, ExpectedBucketOwner=account).get("Status")
    except Exception as e:
        code = (getattr(e, "response", None) or {}).get("Error", {}).get("Code")
        if code in NOT_OFFERED_CODES:
            return "not available", ("S3 says it does not offer it for this bucket here; requests go straight to the "
                                     "bucket's region, which works as usual")
        raise
    if status == "Enabled":
        return "on", (f"only requests sent to {bucket}.s3-accelerate.amazonaws.com use it, through AWS's edge locations, and "
                      f"they cost extra per GB; the usual address works as before. {TOOL_USES_USUAL}")
    if status == "Suspended":
        return "off (suspended)", "it was on before; requests to the accelerated address are refused, the usual address works"
    return ("off", "requests go straight to the bucket's region") if not status else (str(status), "as S3 names it")


def adopt_note(client: Any, bucket: str, account: str, region: str = "") -> str:
    """The note in an adopt plan when acceleration is on: the recipe leaves it as it is. "" when off, not available or
    not readable (adopting goes on either way: it changes nothing about acceleration)."""
    if cannot_accelerate(bucket, region):
        return ""
    try:
        status = client.get_bucket_accelerate_configuration(Bucket=bucket, ExpectedBucketOwner=account).get("Status")
    except Exception:
        # A note for adopt only: left out when it cannot be read.
        return ""
    if status != "Enabled":
        return ""
    return (f"Transfer acceleration is on and is left as it is: the recipe does not set it. Requests sent to "
            f"{bucket}.s3-accelerate.amazonaws.com still cost extra per GB; {TOOL_USES_USUAL}.")
