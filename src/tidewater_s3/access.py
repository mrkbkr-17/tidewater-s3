"""How to reach a bucket: the AWS console link and copy boxes (S3 URI, HTTPS address, AWS CLI, boto3), with
who can reach it and what KMS asks of readers and writers. Read only: nothing here calls AWS or changes anything;
the caller passes what it already read (verify.describe and reach.reach_from).

The console draws the result as a pop-up card (contract v1 grows by two optional fields, older consoles ignore
them): a fact with `copy: true` is a copy box (its value in monospace with a Copy button), and a page's
`links[]` are buttons: `url` opens a new window, `open` shows another /v1/pages/ address in a pop-up card.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote, urlencode

from . import encryption as ENC
from . import unread as UNREAD
from .grants import grants, policy_statements
from .exposure import denies_plain_http
from .reach import beside_the_card, entry_line, fully_blocked
from .page_words import folder_names
from .recipe import PlanRefused, TAG_FOLDERS
from .settings import Settings

KEY = "<key>"
# On a page's card the file is named by one made-up example, never a pattern (<key> pasted into a browser
# shows AWS's raw Access Denied page), and every note is a plain sentence saying what the box is for.
PAGE_KEY = "report.csv"
LOOK_WORDS = "Just want to look at the files? Choose Open in AWS console."
APPS_GROUP = "For apps and scripts"
APPS_LINE = "Copy these into an app, a script or a terminal."
PAGE_DETAILS = {
    "uri": "The bucket's address for AWS's own tools.",
    "folders": "The bucket's folders, made with it.",
    "https": "For apps and scripts that sign in to AWS. In a browser it says Access Denied, because this bucket is private.",
    "https_open": "For apps and scripts that sign in to AWS.",
    "cli": "List the files, upload one, download one. Sign in to AWS in your terminal first.",
    "boto3": "List a folder and download one file.",
}
REACH_WORDS = {"grant": "Given with Grant access in this tool.", "policy": "From the bucket policy.",
               "network": "From the bucket policy's network rule.", "access-points": "Through the bucket's access points.",
               "analyzer-external": "Found by IAM Access Analyzer, from outside this account.",
               "analyzer-internal": "Found by IAM Access Analyzer, inside this account."}


def grant_count(count: int) -> str:
    """"1 grant by this tool", "3 grants by this tool"."""
    return f"{count} {'grant' if count == 1 else 'grants'} by this tool"


def reach_summary(count: int, others: int) -> str:
    """How many can reach the bucket: this tool's grants, and the entries others made."""
    return f"{grant_count(count)}, {others} other {'entry' if others == 1 else 'entries'}"


def s3_domain(region: str) -> str:
    """The end of S3's addresses in this region; AWS China has its own."""
    return "amazonaws.com.cn" if region.startswith("cn-") else "amazonaws.com"


def console_url(bucket: str, region: str, settings: Settings) -> str:
    """The bucket's own page in the AWS console (objects tab); the person signs in to AWS there."""
    query = urlencode({"region": region, "bucketType": "general", "tab": "objects"})
    return f"https://{region}.{settings.aws_console_domain}/s3/buckets/{quote(bucket, safe='')}?{query}"


def https_pattern(bucket: str, region: str, key: str = KEY) -> str:
    """Virtual-hosted address; a name with dots uses the path style (its TLS certificate would not match)."""
    if "." in bucket:
        return f"https://s3.{region}.{s3_domain(region)}/{bucket}/{key}"
    return f"https://{bucket}.s3.{region}.{s3_domain(region)}/{key}"


def _sentence(said: str) -> str:
    """A note as a plain sentence: a capital first, a full stop last."""
    said = said.strip()
    return f"{said[:1].upper()}{said[1:]}{'' if said.endswith(('.', '?', '!')) else '.'}" if said else ""


def _folders(tags: dict[str, str]) -> list[str]:
    # The names only: "landing=30" is the folder landing/ with its own 30 days, which are no part of a path.
    return folder_names(tags.get(TAG_FOLDERS, ""))


def _tls_only(found: dict[str, Any]) -> bool:
    return any(denies_plain_http(s) for s in policy_statements(found.get("policy")))


def access_doc(found: dict[str, Any], bucket: str, region: str, settings: Settings,
               reach: dict[str, Any] | None, *, sample: bool = False, page: bool = False) -> dict[str, Any]:
    """page: for the web pages, the HTTPS address names the file in plain words and says why a browser is refused;
    the command line keeps <key>."""
    tags = found.get("tags") or {}
    folders = _folders(tags)
    some = f"{folders[0]}/" if folders else ""
    key = PAGE_KEY if page else KEY       # one example file name on a page's card
    uri = f"s3://{bucket}/"
    cli = "\n".join([f"aws s3 ls {uri} --region {region}",
                     f"aws s3 cp ./report.csv {uri}{some}report.csv --region {region}",
                     f"aws s3 cp {uri}{some}{key} . --region {region}"])
    py = "\n".join(["import boto3", "",
                    f's3 = boto3.client("s3", region_name="{region}")',
                    'pages = s3.get_paginator("list_objects_v2")   # 1,000 files a page',
                    f'for page in pages.paginate(Bucket="{bucket}", Prefix="{some}"):',
                    '    for o in page.get("Contents", []):',
                    '        print(o["Key"])',
                    f's3.download_file("{bucket}", "{some}{key}", "local-copy")'])
    # The account's own block counts too when the who list read it (S3 takes the stricter of the two).
    blocked = fully_blocked(found.get("public_access_block")) or (reach or {}).get("public") == "blocked"
    https_words = []
    if blocked:
        https_words.append("signed requests only (public access is blocked)")
    if _tls_only(found):
        https_words.append("HTTPS only (the bucket policy refuses plain HTTP)")
    copies = [
        {"key": "uri", "label": "S3 URI", "value": uri, "details": "the bucket's address for AWS tools"},
        *([{"key": "folders", "label": "Folders", "value": "\n".join(f"{uri}{f}/" for f in folders),
            "details": "the folders the recipe made"}] if folders else []),
        {"key": "https", "label": "HTTPS address", "value": https_pattern(bucket, region, key),
         "details": "; ".join(https_words) or f"put the object's key in place of {KEY}"},
        {"key": "cli", "label": "AWS CLI", "value": cli,
         "details": "list, upload, download; sign in first (aws sso login or a profile)"},
        {"key": "boto3", "label": "Python (boto3)", "value": py, "details": "list a folder and download one object"},
    ]
    if page:
        for c in copies:
            c["details"] = PAGE_DETAILS["https" if blocked else "https_open"] if c["key"] == "https" else PAGE_DETAILS[c["key"]]
            if c["key"] == "https" and _tls_only(found):
                c["details"] += " Plain HTTP is refused."
    notes: list[dict[str, Any]] = []
    if reach is not None:
        others = [e for e in reach["entries"] if e["source"] != "grant"]
        granted = [e for e in reach["entries"] if e["source"] == "grant"]
        line = f"{reach_summary(len(granted), len(others))}; public access {reach['public']}"
        notes.append({"key": "who", "label": "Who can reach it", "value": line,
                      "details": " ".join(map(_sentence, beside_the_card(reach["notes"])) if page else reach["notes"]) or "People and roles in this account also reach it "
                                                                "through their own IAM policies."})
        for e in reach["entries"]:
            unread = UNREAD.CANNOT in str(e.get("note"))
            notes.append({"key": "reach", "label": "Reach", "value": entry_line(e),
                          "details": " ".join(x for x in (REACH_WORDS.get(e["source"], "Where it comes from: " + e["source"] + "."),
                                                          "Open to anyone." if e.get("public") else "",
                                                          _sentence(str(e["note"])) if unread else "") if x)
                          if page else e["source"] + ("; open to anyone" if e.get("public") else "")
                          + (f"; {e['note']}" if unread else "")})
    else:
        try:
            gs = grants(tags)
        except PlanRefused:
            gs = []
        notes.append({"key": "who", "label": "Who can reach it",
                      "value": f"{grant_count(len(gs))}; the rest could not be read just now",
                      "details": "People and roles in this account also reach it through their own IAM policies."})
    enc = found.get("encryption") or {}
    if ENC.aws_key(enc):
        notes.append({"key": "kms", "label": "KMS key",
                      "value": "AWS's own key for S3: nothing extra to allow inside this account, but other accounts "
                               "cannot read the files, whatever the bucket allows them",
                      "details": _sentence(ENC.AWS_KEY_WORDS) if page else ENC.AWS_KEY_WORDS})
    elif ENC.uses_kms(enc):
        notes.append({"key": "kms", "label": "KMS key",
                      "value": "Readers also need kms:Decrypt on the bucket's key, writers kms:GenerateDataKey; "
                               "grants made with Grant access include them. Without them S3 answers Access Denied.",
                      "details": f"The bucket uses its own KMS key: {enc['kms_key']}" if page else enc["kms_key"]})
    else:
        notes.append({"key": "kms", "label": "KMS key", "value": "Not used: S3-managed encryption, nothing extra to allow",
                      "details": "S3's own encryption (SSE-S3)." if page else "SSE-S3"})
    link = {"key": "aws-console", "label": "Open in AWS console", "url": console_url(bucket, region, settings),
            "details": ("sample data: this bucket is made up, so the AWS console will not find it" if sample else
                        "opens in a new window; sign in to AWS there")}
    return {"bucket": bucket, "region": region, "console_url": link["url"], "link": link,
            "copies": copies, "notes": notes, "sample": sample}


def text(doc: dict[str, Any]) -> str:
    """access_doc as tw-s3 access prints it."""
    lines = [f"How to access {doc['bucket']} ({doc['region']})", f"  AWS console: {doc['console_url']}"]
    for c in doc["copies"]:
        lines.append(f"  {c['label']}:")
        lines += [f"    {v}" for v in c["value"].split("\n")]
    for n in doc["notes"]:
        lines.append(f"  {n['label']}: {n['value']}")
    return "\n".join(lines)
