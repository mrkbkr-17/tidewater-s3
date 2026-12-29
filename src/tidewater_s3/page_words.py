"""Plain words on the S3 pages and cards.

AWS's own terms stay where a person needs them (to find the same thing in AWS), and each is explained once on every
page and form that uses it: explain() adds the term's one-line hint beside its first use, unless the page already
says it. A term is one row of TERMS; a new page needs nothing more. Here too: storage class codes and folder tags
in words, and "not known" for what could not be read, so no page shows GLACIER_IR, landing=30 or an empty value.
"""

from __future__ import annotations

import copy
import re
from typing import Any

from . import transitions as T
from .recipe import day_words, parse_folder

NOT_TAGGED = "not tagged"
NOT_KNOWN = "not known"
# Not the toolkit's STORAGE_WORDS: the pages say Deep Archive where a plan says Glacier Deep Archive.
CLASS_NAMES = {"STANDARD": "Standard", "ONEZONE_IA": "One Zone-IA", **T.LABELS}

# (the term as shown, its hint, words that show the page explains it already)
TERMS: tuple[tuple[str, str, str], ...] = (
    (r"\bCORS\b", "CORS: which websites may use these files from a browser", r"browser"),
    (r"\bTLS\b", "TLS only: connections must be encrypted (https)", r"https|plain HTTP"),
    (r"\bACLs?\b", "ACLs: S3's old permissions set file by file", r"file by file"),
    (r"\bKMS\b", "KMS key: an encryption key of your own, kept by AWS", r"encryption key"),
    (r"\bARNs?\b", "ARN: AWS's full name for one thing", r"AWS's full name"),
    (r"\bVPCs?\b", "VPC: a private network in AWS; a VPC endpoint is its own door to S3", r"private (AWS )?network"),
    (r"\bGuardDuty\b", "GuardDuty: AWS's scanner for malware in new uploads", r"malware"),
    (r"\bIceberg\b", "Iceberg: an open table format that many query engines read", r"open table format"),
    (r"\b[Nn]amespaces?\b", "Namespace: a group of tables, like a database", r"group of tables|keeps related tables together"),
    (r"\b[Cc]ompaction\b", "Compaction: S3 joins small files so queries run faster; snapshots are a table's earlier states",
     r"joins small files"),
    (r"\bnoncurrent\b", "Files marked noncurrent are set aside, no longer used by any table", r"set aside"),
    (r"\b[Ll]ifecycle\b", "Lifecycle: S3's own rules that move or remove objects by age", r"by age"),
    (r"\b[Vv]ersioning\b", "Versioning: S3 keeps the earlier version of a replaced or deleted object", r"(old|earlier) version"),
    (r"\b[Oo]bject lock\b", "Object lock: locked objects cannot be deleted or overwritten until the lock runs out",
     r"cannot be deleted|can never be turned off"),
    (r"\bIntelligent-Tiering\b", "Intelligent-Tiering: S3 keeps objects no one reads in cheaper storage", r"cheaper"),
    (r"\bStandard-IA\b|\bInfrequent Access\b", "Standard-IA (Infrequent Access): cheaper to keep, costs more to read",
     r"costs more to read|[Rr]eading costs|reading them back costs"),
    (r"\bGlacier\b|\bDeep Archive\b", "Glacier and Deep Archive: the cheapest storage, for data read rarely",
     r"read rarely|[Rr]eading costs|must be restored"),
    (r"\bIdentity Center\b", "Identity Center: AWS's sign-in list of people and groups", r"sign-in list"),
    (r"\bCloudWatch\b", "CloudWatch: AWS's own measurements of what each bucket holds", r"AWS's own measurements"),
    (r"\bBlock Public Access\b", "Block Public Access: S3's switch that keeps the public out", r"keeps the public out"),
    (r"\bExpress\b", "Express: the fastest storage, kept in one data center", r"one data center"),
    (r"\bIAM\b", "IAM: AWS's permission system for people and roles", r"AWS's permission system"),
    (r"\bGlue Data Catalog\b", "Glue Data Catalog: the list of tables AWS's query tools look in", r"list of tables"),
)
COMPILED = tuple((re.compile(term), hint, re.compile(said)) for term, hint, said in TERMS)


# The check's sentences are kept, printed and sent as they are (--json, the saved check); a page says the same thing as the
# Overview does: a bucket is as it was set up, or not.
SET_UP = (("Its settings are as the recipe says", "Its settings are as they were set up"), ("As the recipe says", "As set up"),
          ("1 setting differs from the recipe", "1 setting no longer matches your rules"),
          ("settings differ from the recipe", "settings no longer match your rules"),
          ("changed by hand; the recipe says", "changed by hand; it was set up as"),
          ("not in the recipe", "not there when it was set up"))


def as_set_up(text: str) -> str:
    """A sentence of the check or of a lifecycle rule in the pages' words; any other text comes back as it is."""
    for said, plain in SET_UP:
        text = text.replace(said, plain)
    return text


def class_name(code: Any) -> str:
    """GLACIER_IR -> Glacier Instant; a class this tool has no name for, as S3 writes it."""
    return CLASS_NAMES.get(str(code), str(code)) if code else NOT_KNOWN


def folder_names(tag: str) -> list[str]:
    """The folders in a Folders tag without their days: "landing=30 raw" -> ["landing", "raw"]."""
    out = []
    for spec in tag.split():
        try:
            out.append(parse_folder(spec)[0])
        except ValueError:      # changed by hand: shown as it is
            if spec.strip("/"):
                out.append(spec.strip("/"))
    return out


def folders_text(tag: str) -> str:
    """"landing=30 raw" -> "landing/ (kept 30 days), raw/"; "none" without folders."""
    out = []
    for spec in tag.split():
        try:
            name, days = parse_folder(spec)
        except ValueError:
            out.append(f"{spec} (changed by hand)")
            continue
        out.append(f"{name}/" + (f" (kept {day_words(days)})" if days else ""))
    return ", ".join(out) or "none"


def days_text(value: Any) -> str:
    """A retention tag as days in words; "not known" when it is missing or not a number."""
    text = str(value or "").strip()
    if text == "never":
        return "until deleted"
    return day_words(int(text)) if text.isascii() and text.isdigit() else NOT_KNOWN


def _texts(item: dict[str, Any]) -> list[str]:
    """What a person reads of one fact or form field. A box to copy from (a command, code) is not prose."""
    out = [item.get(k) for k in ("label", "details", "help", "group_line")]
    out += [] if item.get("copy") else [item.get("value")]
    out += [c.get("label") if isinstance(c, dict) else c for c in item.get("choices") or []]
    out += [c.get("line") for c in item.get("choices") or [] if isinstance(c, dict)]
    return [t for t in out if isinstance(t, str)]


def _add(item: dict[str, Any], key: str, hint: str) -> None:
    before = (item.get(key) or "").rstrip()
    item[key] = f"{before}{'' if before.endswith(('.', '?', '!')) else '.'} {hint}" if before else hint


def explain(doc: Any) -> Any:
    """The page or form with each AWS term it uses explained once, beside its first use. Other documents (the
    Overview's board, charts) come back as they are."""
    if not isinstance(doc, dict) or doc.get("kind") not in ("detail", "form", "list"):
        return doc
    doc = copy.deepcopy(doc)
    # A list drawn as a card (files, access points) carries facts too.
    items, key = (doc["facts"], "details") if doc.get("facts") else (doc.get("fields") or [], "help")
    items = [i for i in items if isinstance(i, dict) and i.get("kind") != "hidden"]
    top = " ".join(t for t in (doc.get("title"), doc.get("line")) if isinstance(t, str))
    for term, hint, said in COMPILED:
        page = " ".join([top, *(t for i in items for t in _texts(i))])
        if not term.search(page) or said.search(page):
            continue
        item = next((i for i in items if any(term.search(t) for t in _texts(i))), None)
        if item is not None:
            _add(item, key, hint)
        else:
            _add(doc, "line", hint)
    return doc


__all__ = ["CLASS_NAMES", "NOT_KNOWN", "NOT_TAGGED", "TERMS", "class_name", "days_text", "explain", "folder_names",
           "folders_text"]
