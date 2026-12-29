"""Every bucket S3 manages, as the list the Catalog tool shows (GET /v1/catalog, in parts).

The fields are fixed by the Catalog's plan ("The list the tools hand over"). Made only
from what the nightly check and the storage reading kept, so it costs nothing and asks AWS nothing. What is not known is null
or left out, never 0. Nothing known at all is the state never or failed, with why, not an empty list.

The console reads part after part. A part names the check it is from, so when a new check came in between, the console is
told to start over (AnotherCheck) and never joins two checks into one list.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Mapping
from typing import Any

from . import encryption as ENC
from . import nightly as NIGHTLY
from .recipe import TAG_DESCRIPTION, TAG_ENVIRONMENT, TAG_OWNER, TAG_PROJECT
from .redact import MASK, clean
from .state import iso, parse_iso

FROM = "s3"
MAX_THINGS = 200            # a part, by the plan
MAX_BYTES = 900_000         # of things in a part; the plan allows 1,000,000 for the whole part
GB = 1024 ** 3              # as the storage reading counts it

OFF = f"{NIGHTLY.OFF['title']}."
NOT_SET_UP = f"{NIGHTLY.NOT_SET_UP['title']}."
NO_CHECK = "S3 has not checked its buckets yet. It does so each night."
NOT_CHECKED = "S3 could not check its buckets yet. It tries again each night."
OLD_CHECK = "S3 could not check its buckets last time. This is the list from the check before."

_ARN = re.compile(r"\barn:aws\S*", re.I)
_AFTER = re.compile(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)~([A-Za-z0-9._-]{1,255})")


class AnotherCheck(Exception):
    """The list changed since the part before this one: read it again from the start."""


class NotAPart(Exception):
    """after is not a next this tool gave."""


def nothing(state: str, words: str, after: str | None = None) -> dict[str, Any]:
    """The answer without buckets, and why. In the middle of a list it is refused instead, so that the console starts again."""
    if after is not None:       # there was a list when the console began to read it
        raise AnotherCheck
    return {"from": FROM, "state": state, "words": words, "read_at": None, "next": None, "things": []}


def text(value: Any) -> str | None:
    """A tag as the list takes it: one line, with no ARN or account number in it. None when nothing is left to read.
    Hidden characters (one can turn the text after it round) are dropped first: the Catalog refuses a whole part for one,
    and they could split a number that is to be taken out."""
    if not isinstance(value, str):
        return None
    kinds = ((c, unicodedata.category(c)) for c in value)
    plain = "".join(" " if kind in ("Cc", "Cs") else c for c, kind in kinds if kind != "Cf")
    plain = clean(_ARN.sub(MASK, " ".join(plain.split())))
    return plain if plain.replace(MASK, "").strip() else None


def count(n: Any) -> str | None:
    """A number of files for people: 3,410 or 1.2 million."""
    if isinstance(n, bool) or not isinstance(n, (int, float)) or not 0 <= n < 1e15:
        return None
    return f"{int(n):,}" if n < 1e6 else f"{n / 1e6:,.1f}".removesuffix(".0") + " million"


def _default(enc: Any) -> dict[str, Any] | None:
    """A default encryption as verify.describe reads it, also from a directory bucket's rule, which is kept as AWS words it."""
    if not isinstance(enc, Mapping):
        return None
    rule = enc.get("ApplyServerSideEncryptionByDefault")
    if isinstance(rule, Mapping):
        return {"algorithm": rule.get("SSEAlgorithm"), "kms_key": rule.get("KMSMasterKeyID")}
    return dict(enc)


def encryption(entry: Mapping[str, Any], written: Any = None) -> str | None:
    """The bucket's default encryption in the words of the form, from its kept entry; None when it is not known. written: what a
    change just made wrote and read back (its plan's expected encryption), newer than the entry."""
    if (enc := _default(written)) is not None:
        return ENC.form_words(enc)
    for d in entry.get("differences") or []:
        if isinstance(d, Mapping) and d.get("setting") == "encryption":
            return ENC.form_words(_default(d.get("found")))
    if isinstance(entry.get("encryption"), str):        # kept after a change, until the next check
        return entry["encryption"]
    facts = entry.get("exposure")
    if not isinstance(facts, Mapping) or "encryption" not in facts:
        return None
    if facts["encryption"] == "aws:kms" and facts.get("kms_expected"):
        return ENC.OWN_KEY      # no difference, so it is the key the recipe names
    # The check keeps no key's name: KMS that the recipe did not ask for is only said to be a KMS key.
    return ENC.OWN_KEY_UNSURE if facts["encryption"] == "aws:kms" else ENC.form_words({"algorithm": facts["encryption"]})


def _thing(name: str, place: str, tags: Mapping[str, Any], size: Any, files: Any, encrypted: str | None, url: str) -> dict[str, Any]:
    known = isinstance(size, (int, float)) and not isinstance(size, bool) and 0 <= size < 1e12
    facts = (("Files", count(files)), ("Project", text(tags.get(TAG_PROJECT))),
             ("Environment", text(tags.get(TAG_ENVIRONMENT))), ("Encryption", encrypted))
    return {"id": f"{FROM}:{name}", "kind": "bucket", "name": name, "place": place,
            "description": text(tags.get(TAG_DESCRIPTION)), "owner": text(tags.get(TAG_OWNER)),
            "rows": None, "bytes": round(size * GB) if known else None,
            "facts": [[label, value] for label, value in facts if value], "columns": [], "use": None, "url": url}


def _newest(hist: Mapping[str, Any], name: str) -> tuple[Any, Any]:
    """(GB, files) on the newest day read; None for what is not known."""
    days = ((hist.get("buckets") or {}).get(name) or {}).get("days") or {}
    return tuple(days[max(days)][:2]) if days else (None, None)


def _part(things: list[dict[str, Any]], state: str, words: str, at: str, after: str | None) -> dict[str, Any]:
    """The things after the one the part before ended with, as many as fit."""
    if after is not None:
        found = _AFTER.fullmatch(after)
        if not found:
            raise NotAPart
        if found[1] != at:
            raise AnotherCheck
        things = [t for t in things if t["name"] > found[2]]
    room, some = MAX_BYTES, []
    for thing in things[:MAX_THINGS]:
        room -= len(json.dumps(thing)) + 2
        if room < 0:
            break
        some.append(thing)
    more = len(some) < len(things)
    return {"from": FROM, "state": state, "words": words, "read_at": at,
            "next": f"{at}~{some[-1]['name']}" if more else None, "things": some}


def listed(plugin_id: str, last: Mapping[str, Any] | None, hist: Mapping[str, Any], after: str | None = None) -> dict[str, Any]:
    """One part. last: the kept check (State.last_check); hist: the daily sizes (History.read)."""
    result, error = (last or {}).get("result"), (last or {}).get("error")
    try:
        at = iso(parse_iso((last or {}).get("at"))) if result else None
    except (ValueError, OverflowError, OSError):    # a damaged file: as if nothing was kept
        at = None
    if at is None:
        return nothing("failed", NOT_CHECKED, after) if error else nothing("never", NO_CHECK, after)
    things = []
    for entry in sorted(result["buckets"], key=lambda b: b["bucket"]):
        if entry.get("status") == "missing":        # gone from AWS
            continue
        name = entry["bucket"]
        # The Buckets tab with this bucket's card open (the console's ?open=ROW).
        things.append(_thing(name, entry.get("region") or "Region not known", entry.get("tags") or {}, *_newest(hist, name),
                             encryption(entry), f"/p/{plugin_id}/{plugin_id}?open={name}"))
    return _part(things, "failed" if error else "ok", OLD_CHECK if error else "", at, after)


# Sample mode hands over the sample Catalog's three buckets, so the sample tools fit together there. They are not among the
# sample's own buckets, so their link opens the Buckets tab with no card.
SAMPLE = (
    ("crm-prod-use1-a7f3", "Files the shop sends each night, before they are loaded into Redshift.", "Sam O.", 640, 1_200_000,
     "crm", "prod", ENC.OWN_KEY),
    ("finance-prod-use1-c1d8", "Signed monthly reports, as PDF.", "Lena K.", 12, 3410, "finance", "prod", ENC.OWN_KEY),
    ("shop-dev-use1-e5b2", "", "Sam O.", 3, 820, "shop", "dev", ENC.STANDARD))


def sample(plugin_id: str, at: float, after: str | None = None) -> dict[str, Any]:
    """The made-up buckets, in the same form."""
    things = [_thing(name, "us-east-1", {TAG_DESCRIPTION: words, TAG_OWNER: owner, TAG_PROJECT: project, TAG_ENVIRONMENT: env},
                     size, files, encrypted, f"/p/{plugin_id}/{plugin_id}")
              for name, words, owner, size, files, project, env, encrypted in SAMPLE]
    return _part(things, "ok", "", iso(at), after)
