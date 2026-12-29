"""How a bucket's default encryption and one file's own encryption read in words. Nothing here calls AWS.

A bucket's setting says how new files are stored; a file keeps the encryption it was written with, so the two can
differ. S3 encrypts every new file with its own keys (SSE-S3) when a bucket sets nothing, since January 2023; only files
written before that can be without any.
"""

from __future__ import annotations

from typing import Any

S3, KMS, KMS_DUAL, CUSTOMER, NONE, OTHER, NOT_READ = (
    "s3", "kms", "kms-dual-layer", "customer-key", "none", "other", "not-read")
KINDS = (S3, KMS, KMS_DUAL, CUSTOMER, NONE, OTHER, NOT_READ)
ALGORITHMS = {"AES256": S3, "aws:kms": KMS, "aws:kms:dsse": KMS_DUAL}
AWS_KEY = "alias/aws/s3"
AWS_KEY_WORDS = "AWS's own encryption key for S3 in this account (aws/s3)"
NONE_WORDS = "No default set"
NONE_DETAILS = "S3 still encrypts new files, with its own keys"
STANDARD, OWN_KEY = "Standard encryption", "Your own encryption key"      # the forms' two answers (web.py)
OWN_KEY_UNSURE = "KMS key"      # KMS, and whose key it is was not kept


def uses_kms(enc: dict[str, Any] | None) -> bool:
    """Whether a bucket's default encryption uses a KMS key, AWS's own or one of the account's."""
    enc = enc or {}
    return bool(enc.get("kms_key")) or str(enc.get("algorithm") or "").startswith("aws:kms")


def aws_key(enc: dict[str, Any] | None) -> bool:
    """KMS with the key AWS manages: S3 names no key, or its alias. Nobody can change that key's policy."""
    key = str((enc or {}).get("kms_key") or "")
    return uses_kms(enc) and (not key or key == AWS_KEY or key.endswith(":" + AWS_KEY))


def bucket_words(enc: dict[str, Any] | None) -> tuple[str, str | None]:
    """(value, details) of a bucket's default encryption, as verify.describe reads it."""
    enc = enc or {}
    algorithm = enc.get("algorithm")
    if not algorithm:
        return NONE_WORDS, NONE_DETAILS
    words = {S3: "S3 managed", KMS: "KMS key", KMS_DUAL: "Dual-layer KMS"}.get(ALGORITHMS.get(algorithm, ""), str(algorithm))
    return words, AWS_KEY_WORDS if aws_key(enc) else enc.get("kms_key")


def form_words(enc: dict[str, Any] | None) -> str:
    """The forms' two answers, as the bucket has them now; anything else (AWS's own KMS key, dual-layer, none set) keeps its
    own words."""
    words = bucket_words(enc)[0]
    return words if aws_key(enc) else {"S3 managed": STANDARD, "KMS key": OWN_KEY}.get(words, words)


def of_file(head: dict[str, Any]) -> dict[str, Any]:
    """{kind, kms_key, bucket_key} of one file, from S3's HeadObject answer."""
    algorithm = head.get("ServerSideEncryption")
    kind = CUSTOMER if head.get("SSECustomerAlgorithm") else ALGORITHMS.get(algorithm, OTHER) if algorithm else NONE
    return {"kind": kind, "kms_key": head.get("SSEKMSKeyId") if kind in (KMS, KMS_DUAL) else None,
            "bucket_key": bool(head.get("BucketKeyEnabled")) if kind == KMS else None}


def unread(kind: str = NOT_READ) -> dict[str, Any]:
    """A file's encryption when it could not be read, in the shape of of_file. kind: why."""
    return {"kind": kind, "kms_key": None, "bucket_key": None}


def file_words(enc: dict[str, Any]) -> str:
    """One file's encryption in words, for a listing. enc: from of_file or unread."""
    key = f" {enc['kms_key']}" if enc.get("kms_key") else ""
    return {S3: "S3 managed", KMS: "KMS key" + key, KMS_DUAL: "Dual-layer KMS" + key,
            CUSTOMER: "a key its uploader keeps (SSE-C)", NONE: "not encrypted",
            OTHER: "encrypted in a way this tool does not know",
            NOT_READ: "encryption not read (your sign-in may not read this file, or it is gone)"}[enc["kind"]]
