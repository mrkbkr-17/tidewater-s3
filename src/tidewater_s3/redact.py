"""Last line of defence for diagnostics. Never filter a usable plan or a requested share link."""
from __future__ import annotations

import os
import re
from typing import Any
from urllib.parse import unquote

from tidewater_toolkit.hide import HIDDEN, mask_text

from .undo_name import pattern as undo_name

MASK = "[redacted]"
_URL = re.compile(r"""(?i)https?://[^\s<>"']+""")
_SIGNED = re.compile(r"(?i)(?:x-amz-(?:credential|signature|security-token|algorithm)|awsaccesskeyid|signature)=")
_ID = re.compile(r"(?i)(?:AKIA|ASIA|AIDA|AROA)[A-Z0-9]{16}|(?<![0-9])[0-9]{12}(?![0-9])|\bv1(?:-needs)?\.[\w-]+\.[\w-]+|\beyJ[\w-]+\.[\w-]+\.[\w-]+")
# A person's AWS sign-in as the console hands it over (file_buttons.read_sign_in): v1. and one long base64 part.
_SIGN_IN = re.compile(r"\bv1\.[\w-]{40,}={0,2}")
# AWS's XML errors can quote the request: <SessionToken>, <Token-0>, <SecretAccessKey>.
_XML = re.compile(r"(?i)(<(?:SecretAccessKey|SessionToken|Token(?:-\d+)?|AWSAccessKeyId|Signature(?:Provided)?)>)[^<\s]+")
# A key, token or signature with no name beside it: 40 or more base64 signs in a row (a UUID or a bucket's name has "-").
_LONG = re.compile(r"[A-Za-z0-9+/=]{40,}")
# A plan's checksum is no secret, nor is a UUID (a KMS key's or a version's ID), and 12 digits in a row inside one are no
# account number: masked, the plan or the ID cannot be used. A UUID's last 12 are all digits about once in 280. The same
# goes for the end of an undo file's name, but not for the bucket's name in it, which can hold an account number.
_NO_ACCOUNT = re.compile(r"\bsha256:[0-9a-f]{64}\b|(?<![\w-])(?i:[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})(?![\w-])|"
                         + undo_name(MASK))
_FIELD = (r"(?:aws[-_ ]?)?(?:access[-_ ]?key(?:[-_ ]?id)?|secret(?:[-_ ]?access)?[-_ ]?key|"
          r"(?:security[-_ ]?|session[-_ ]?|access[-_ ]?|refresh[-_ ]?|continuation[-_ ]?)?token|"
          r"password|secret|signature|authorization|api[-_ ]?key|x-amz-credential)")
_SENSITIVE = re.compile(_FIELD, re.I)
# The account's permissions as IAM gives them (who_read.py): never in a diagnostic, not even in part.
_PERMISSIONS = re.compile(r"\b(?:UserDetail|GroupDetail|RoleDetail|UserPolicy|GroupPolicy|RolePolicy|PolicyVersion)List\b")
_ASSIGN = re.compile(rf"""(?ix)
    (?:\b{_FIELD}["']?\s*[:=]\s*["']?(?:bearer\s+)?|--{_FIELD}\s+|\bbearer\s+)[^\s'",;]+
""")


def _mask_ids(text: str) -> str:
    """Account numbers, keys and tokens masked, everywhere but inside a plan's checksum, a UUID or the end of an undo file's name."""
    out, at = [], 0
    for m in _NO_ACCOUNT.finditer(text):
        kept = m.start("checksum") if m["checksum"] else m.start()
        out += [_ID.sub(MASK, text[at:kept]), text[kept:m.end()]]
        at = m.end()
    return "".join([*out, _ID.sub(MASK, text[at:])])


def clean(text: str, *known: str | None) -> str:
    """Remove whole signed addresses, including the path, before masking individual values."""
    if _PERMISSIONS.search(text):
        return MASK
    text = _URL.sub(lambda m: MASK if _SIGNED.search(unquote(m[0])) or "@" in m[0] else m[0], text)
    values = (*known, *(os.getenv(k) for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY",
                                               "AWS_SESSION_TOKEN", "AWS_SECURITY_TOKEN")))
    for value in values:
        if value:
            text = text.replace(value, MASK)
    text = _SIGN_IN.sub(MASK, _XML.sub(lambda m: m[1] + MASK, _mask_ids(_ASSIGN.sub(MASK, text))))
    # The toolkit's shapes last (a private key, clientSecret, DB_PASSWORD): one mark for both, so a text reads the same.
    # What is masked already goes in as the toolkit's own mark, which it leaves alone: a text may come here twice.
    text = mask_text(text.replace(MASK, HIDDEN)).replace(HIDDEN, MASK)
    if "%" in text:
        decoded = unquote(text)
        if decoded != text and (_SIGNED.search(decoded) or _ASSIGN.search(decoded) or _mask_ids(decoded) != decoded
                                or any(value and value in decoded for value in values)):
            return MASK
    return text


def aws_said(text: str) -> str:
    """AWS's own words, fit for a page or a log: no ARN, account number, key or token (AWS can quote the request it
    refused). Long runs first: a number masked inside one would leave its two halves."""
    text = "".join(c if c.isprintable() else " " for c in text)
    text = _LONG.sub(MASK, re.sub(r"arn:[^\s,;'\"]+", "[ARN]", text))
    return clean(re.sub(r"[0-9]{12,}", "[number]", text))


def diagnostic(value: Any, *known: str | None) -> Any:
    """Clean before JSON encoding so quoting and nested field problems stay valid."""
    if isinstance(value, str):
        return clean(value, *known)
    if isinstance(value, dict):
        return {clean(str(k), *known): MASK if _SENSITIVE.fullmatch(str(k)) or _PERMISSIONS.search(str(k))
                else diagnostic(v, *known) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [diagnostic(v, *known) for v in value]
    if isinstance(value, int) and 10**11 <= value < 10**12:
        return MASK
    return value
