"""What can this person open: "Who can open this bucket" turned round. user_self_service.py asks it for the signed-in person.

For one user or role, or one sign-in of a role, and the buckets of the account: which they can open and how, through what
(their own rule, a group, the bucket's rule, an access point), and "not sure" with the reason wherever it is not settled.
Every pair is worked out by who_opens.row_for and AWS's second answer by who_read.second_check, the same code that lists
everybody for one bucket, so both directions say the same.

Only about themselves. The caller says who is signed in (SignedIn) and may ask about that identity only; anybody else is refused before
anything is read, unless the caller is on the console team. The answer is built field by field (_shown) and holds nothing
of other people: no other names, no groups the person is not in, no text of a bucket's rules (a statement's name, or a list of
folders left out, can name somebody else).

Never a no on a guess. A bucket that could not be read is not sure. So is one with a rule for one sign-in of a role, when
only the role was asked about. When the account's permissions were not read, or the person is not in them, there is no
list at all, and the state says why.

Reads only what the who-can-open work reads. Each bucket and each key is read once (read_buckets), for as many people as
are asked about; past a limit it stops, and left_out says how many buckets were not looked at.

Not counted: roles the person could switch to, S3 Access Grants, directory buckets and table buckets.
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from typing import Any

from . import acl as ACL
from . import who_opens as OPENS
from . import who_read as READ
from .change import bucket_region
from .check import list_buckets, signed_out
from .levels import NO, UNSURE, YES
from .state import State
from .verify import describe

VERSION = 1
MAX_BUCKETS = 500           # looked at in one go; the rest is counted in left_out
NOT_MATCHED = "not_matched"     # a state beside who_read's: the account has no such user or role
NOT_READ, ONE_SIGN_IN = "not_read", "one_sign_in"   # reasons for not sure, beside who_opens.UNSURE_KINDS
REFUSED = "You can only ask about your own access."
OWN_RULE, GROUP, BUCKET_RULE, ACCESS_POINT = "own_rule", "group", "bucket_rule", "access_point"


class NotYours(Exception):
    """Somebody asked about another person's access and is not on the console team."""


@dataclass(frozen=True)
class SignedIn:
    """Who is asking, as the caller knows it. arn: their AWS identity (a user, a role, or one sign-in of a role as AWS names
    it, arn:aws:sts::ACCOUNT:assumed-role/ROLE/SIGN-IN); "" when it is not known. team: on the console team."""

    arn: str
    team: bool = False


@dataclass
class Reading:
    """What was read of the account's buckets. unread: (name, region) of those that could not be read; refused: how many of
    them for a missing permission; ended: the sign-in ran out on the way. tags: each read bucket's own."""

    buckets: list[OPENS.Bucket] = field(default_factory=list)
    unread: list[tuple[str, str]] = field(default_factory=list)
    left_out: int = 0
    refused: int = 0
    ended: bool = False
    tags: dict[str, dict[str, str]] = field(default_factory=dict)


def allowed(signed_in: SignedIn, about: str = "") -> str:
    """The identity to answer for: the signed-in one, or for the console team the one asked about. Raises NotYours, with
    the same words whether or not that other identity exists."""
    if about and about != signed_in.arn and signed_in.team is not True:
        raise NotYours(REFUSED)
    return about or signed_in.arn


def find(permissions: Any, account: str, arn: str) -> OPENS.Who | None:
    """The user or role behind an ARN; for one sign-in of a role, the role with that sign-in's name."""
    people = OPENS.identities(permissions, account)[0]
    if m := re.fullmatch(r"arn:aws[a-z-]*:sts::([0-9]{12}):assumed-role/([^/]+)/(.+)", arn):
        role = next((w for w in people if w.kind == "role" and w.name == m[2] and m[1] == account), None)
        return replace(role, session=m[3]) if role else None
    return next((w for w in people if arn and w.arn == arn), None)


def read_buckets(aws: Any, account: str, settings: Any, limit: int = MAX_BUCKETS, workers: int = 1) -> Reading:
    """Every bucket's rules, each read once, up to the limit, workers at a time. Raises only when the buckets cannot be listed."""
    home = aws.s3(settings.default_region)
    listed = list_buckets(home)
    out = Reading(left_out=max(0, len(listed) - limit))
    keys: dict[tuple[str, str], Any] = {}

    def one(entry: dict[str, str]) -> tuple[str, str, OPENS.Bucket | None, dict[str, str]]:
        name, region = entry["name"], entry["region"]
        if not out.ended:
            try:
                region = region or bucket_region(home, name, account)
                client = aws.s3(region)
                found = describe(client, name, account)
                acl = ACL.read_acl(client, name, account, found)
                return name, region, READ.bucket_facts(aws, account, region, name, found, acl, keys)[0], found.get("tags") or {}
            except Exception as e:  # noqa: BLE001 - this bucket is not sure; the others still count
                out.ended = out.ended or bool(signed_out(e))    # the sign-in ran out: the rest would only fail the same way
                out.refused += READ.error_code(e) in READ.REFUSED
        return name, region, None, {}

    if workers > 1:
        with ThreadPoolExecutor(workers) as pool:
            found_all = list(pool.map(one, listed[:limit]))
    else:
        found_all = [one(entry) for entry in listed[:limit]]
    for name, region, bucket, tags in found_all:
        if bucket is None:
            out.unread.append((name, region))
        else:
            out.buckets.append(bucket)
            out.tags[name] = tags
    return out


# ------------------------------------------------------------ one row

def _through(answers: list[dict[str, Any]]) -> list[dict[str, str]]:
    """What gives the access, each once. Of the person's own rules AWS's evaluation names the first that is enough."""
    out: list[dict[str, str]] = []
    for a in answers:
        found = []
        if a["reason"] in (OPENS.OWN, OPENS.BOTH):
            found.append({"kind": GROUP, "name": a["group"], "policy": a["policy"] or ""} if a["group"] else
                         {"kind": OWN_RULE, "policy": a["policy"] or ""})
        if a["reason"] in (OPENS.ADDED_HERE, OPENS.BOTH):
            found.append({"kind": ACCESS_POINT, "name": a["access_point"]} if a["access_point"] else {"kind": BUCKET_RULE})
        out += [f for f in found if f not in out]
    return out


def _part(answer: dict[str, Any]) -> dict[str, Any]:
    """One of the five answers. only: the folder or start of a name it is limited to; some_files: limited in a way not told
    here (a list of what is left out can name other people's folders)."""
    pattern = answer["pattern"] or ""
    told = answer["folder"] or (None if pattern.startswith("all but ") else pattern or None)
    return {"answer": answer["answer"], "only": told, "some_files": bool(pattern) and told is None, "why_unsure": answer["unsure"]}


def _shown(row: dict[str, Any], bucket: OPENS.Bucket, session: str) -> dict[str, Any]:
    """The row as the person sees it: only what is named here, never a copy of the whole row."""
    answers = row["answers"]
    status = READ.status_of(row)
    puzzles = [a["unsure"] for cap in ("read", "add", "delete", "settings", "list") if (a := answers[cap])["unsure"]]
    if status == "cannot" and not session and row["kind"] == "role" and any(
            a["session"] and a["answer"] == NO for a in answers.values()):
        status, puzzles = "not_sure", [ONE_SIGN_IN]
    counted = [a for a in answers.values() if a["answer"] == (YES if status == "can" else UNSURE)]
    parts = {READ.ASKED[cap]: _part(a) for cap, a in answers.items()}
    return {"bucket": bucket.name, "region": bucket.region, "status": status, "level": row["level"], "limited": row["partial"],
            "level_if": row["level_if"], "limited_if": row["partial_if"], "through": _through(counted),
            "only_some_files": any(p["only"] or p["some_files"] for p in parts.values()),
            "why_unsure": puzzles[0] if puzzles else None, "needs_network": any(a["network"] for a in counted),
            "key_stops": any(a["key"] == "stops" for a in answers.values()), "answers": parts}


def _unread(name: str, region: str) -> dict[str, Any]:
    return {"bucket": name, "region": region, "status": "not_sure", "level": None, "limited": "", "level_if": None,
            "limited_if": "", "through": [], "only_some_files": False, "why_unsure": NOT_READ, "needs_network": False,
            "key_stops": False, "answers": {}}


def _second(iam: Any, pairs: list[tuple[OPENS.Bucket, dict[str, Any]]]) -> tuple[list[tuple[OPENS.Bucket, dict[str, Any]]], str]:
    """AWS's own answer on the buckets with a yes or a not sure, the unsure ones first (who_read.second_check)."""
    out = list(pairs)
    todo = [i for i, (_, row) in enumerate(pairs) if any(a["answer"] in (YES, UNSURE) for a in row["answers"].values())
            and not pairs[i][0].express]        # AWS's second answer is not asked about those
    todo.sort(key=lambda i: not pairs[i][1]["unsure"])
    state = "done" if len(todo) <= READ.MAX_SECOND else "partly"
    for n, i in enumerate(todo[:READ.MAX_SECOND]):
        bucket, row = pairs[i]
        checked, said = READ.second_check(iam, bucket.name, [row])
        if said != "done":
            return out, "partly" if n else said
        out[i] = (bucket, checked[0])
    return out, state


# ------------------------------------------------------------ the whole answer

def answer(who: OPENS.Who, reading: Reading, iam: Any = None) -> dict[str, Any]:
    """The buckets one identity can open, or might, from what was read. iam: a client for AWS's second answer; None: not asked."""
    pairs = [(b, OPENS.row_for(who, b)) for b in reading.buckets]
    second = "not_made"
    if iam is not None:
        pairs, second = _second(iam, pairs)
    looked = [_shown(row, bucket, who.session) for bucket, row in pairs]
    rows = [r for r in looked if r["status"] != "cannot"] + [_unread(*u) for u in reading.unread]
    rows.sort(key=lambda r: (r["status"] != "can", r["bucket"]))
    return {"rows": rows, "looked": len(looked), "cannot_open": len(looked) + len(reading.unread) - len(rows),
            "not_read": len(reading.unread), "left_out": reading.left_out, "second_check": second}


def what_opens(aws: Any, account: str, settings: Any, signed_in: SignedIn, about: str = "", state: State | None = None,
               reading: Reading | None = None, limit: int = MAX_BUCKETS) -> dict[str, Any]:
    """What the signed-in person can open; for the console team also somebody else (about, an ARN). reading: what
    read_buckets gave before, to answer for several people from one reading. Raises NotYours, and nothing of AWS's."""
    arn = allowed(signed_in, about)
    out: dict[str, Any] = {"version": VERSION, "state": READ.FAILED, "read_at": None, "person": None, "rows": [], "looked": 0,
                           "cannot_open": None, "not_read": 0, "left_out": 0, "second_check": "not_made"}
    if not arn:
        return {**out, "state": NOT_MATCHED}
    copy = READ.kept(state, account)
    if copy is None or copy["state"] != READ.READY:
        copy = READ.refresh(state, aws, account, settings.default_region)
    out.update(state=copy["state"], read_at=copy.get("read_at"))
    if copy["state"] != READ.READY:
        return out
    who = find(copy["document"], account, arn)
    if who is None:
        return {**out, "state": NOT_MATCHED}
    out["person"] = {"kind": who.kind, "name": who.name, "sign_in": who.session}
    if reading is None:
        try:
            reading = read_buckets(aws, account, settings, limit)
        except Exception:  # noqa: BLE001 - no list of buckets: said as a state, never as "nothing"
            return {**out, "state": READ.FAILED}
    return {**out, **answer(who, reading, READ._iam(aws, settings))}

