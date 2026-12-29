"""Exposure: how open each managed bucket is, from what the nightly check read, as one score of 100.

Four checks a bucket, each from the bucket's own settings as the check read them (never its objects):

- public_blocked: all four Block Public Access switches on, on the bucket or for the whole account (S3 takes the
  stricter of the two, switch by switch). The account's own block is read only on a night when some bucket has a
  switch off (account_off, kept with that bucket's facts); where it could not be read, only the bucket's count.
- own_account: no bucket-policy statement lets another account (or anyone) in; grants tw-s3 made to accounts in
  grant_accounts or replication_accounts count too, since they are still another account's way in. An access point
  on the bucket whose own policy lets anyone in, with no Block Public Access switch stopping it, fails it too
  (open_points: the check counts them once it has read the bucket's points).
- tls_only: the policy refuses requests made without TLS (the recipe's DenyWithoutTLS statement, or one like it).
- encrypted: default encryption on, and with a KMS key when the bucket's recipe asks for one.

The check keeps only the facts (switches off, how many other accounts, never which), in each bucket's entry under
"exposure". summary() is the one function the Exposure tile, its pop-up, the Overview card and `tw-s3 exposure`
use, so they agree. Each check's weight is the setting exposure_weights (a check left out keeps its default; 0
leaves it out of the score). A bucket's score is the weight of its checks that pass, of 100; the account's is
the buckets' average. Opening the page asks AWS nothing.
"""

from __future__ import annotations

import re
from typing import Any, Iterable

from tidewater_toolkit.measure import and_words, counted as plural

from . import unread as UNREAD
from .acl import LOG_WRITERS
from .grants import grants, policy_statements
from .openness import as_list, effect_of, is_anyone, open_to_anyone
from .point_words import STOPS, YES
from .reach import STOPPED_BY, switches_off
from .state import when_text

CHECKS = ("public_blocked", "own_account", "tls_only", "encrypted")
LABELS = {"public_blocked": "Public access blocked", "own_account": "Only your AWS account", "tls_only": ("Encrypted connections only"),
          "encrypted": "Encrypted"}
DEFAULT_WEIGHTS = {"public_blocked": 40, "own_account": 25, "tls_only": 20, "encrypted": 15}
# What the check reads for each (a recipe difference on it means the repair plan puts it back).
RECIPE_SETTING = {"public_blocked": "public_access_block", "own_account": "policy", "tls_only": "policy",
                  "encrypted": "encryption"}
# What lowers the score, in words (the tile's line and tw-s3 exposure).
FAILED = {"public_blocked": "Public access not blocked", "own_account": "Other accounts let in",
          "tls_only": "Connections without encryption allowed", "encrypted": "Not encrypted as asked"}
SEGMENTS = 9
ENCRYPTED = ("AES256", "aws:kms", "aws:kms:dsse")
ACCOUNT_RE = re.compile(r"^(?:arn:aws[a-z-]*:(?:iam|sts)::)?([0-9]{12})(?::|$)")
FACT_KEYS = ("public_off", "public_policy", "other_accounts", "other_by_grant", "tls_only", "encryption",
             "kms_expected")


def weights(settings: Any = None) -> dict[str, int]:
    """The weight of each check: the defaults, then the setting exposure_weights."""
    given = getattr(settings, "exposure_weights", None) or {}
    return {k: given[k] if isinstance(given.get(k), int) and not isinstance(given.get(k), bool) else v
            for k, v in DEFAULT_WEIGHTS.items()}


def _accounts(st: dict[str, Any]) -> set[str]:
    """Account numbers an Allow statement lets in: from its AWS principals and the conditions that name an account
    (aws:PrincipalAccount, aws:PrincipalArn, s3:DataAccessPointAccount)."""
    found: set[str] = set()
    principal = st.get("Principal")
    values = principal.get("AWS") if isinstance(principal, dict) else principal
    for p in as_list(values):
        m = ACCOUNT_RE.match(str(p))
        if m:
            found.add(m.group(1))
    cond = st.get("Condition")
    if isinstance(cond, dict):
        for op, block in cond.items():
            if isinstance(block, dict) and str(op).lower().startswith(("stringequals", "stringlike", "arnequals", "arnlike")):
                for key, v in block.items():
                    if str(key).lower() in ("aws:principalaccount", "s3:dataaccesspointaccount"):
                        found |= {str(x) for x in as_list(v) if re.fullmatch(r"[0-9]{12}", str(x))}
                    elif str(key).lower() == "aws:principalarn":
                        found |= {m.group(1) for x in as_list(v) if (m := ACCOUNT_RE.match(str(x)))}
    return found


# A whole high-speed (directory) bucket in a policy: its files are not named apart, as they are for the other buckets.
_EXPRESS_BUCKET = re.compile(r"arn:aws:s3express:[^:]*:[^:]*:bucket/[^/]+")


def _whole_bucket(st: dict[str, Any]) -> bool:
    """Whether a statement is about every request to a bucket: S3's actions on all its files, or for a high-speed bucket
    S3 Express's own actions on the bucket. Not when it names one folder only: the rest still takes plain HTTP."""
    actions = {str(a).lower() for a in as_list(st.get("Action"))}
    named = [str(r) for r in as_list(st["Resource"])] if "Resource" in st else None
    if actions & {"s3:*", "*"} and (named is None or any(r.endswith("*") and "/" not in r or r.endswith("/*") and r.count("/") == 1
                                                         for r in named)):
        return True
    return bool(actions & {"s3express:*", "*"}) and any(_EXPRESS_BUCKET.fullmatch(r) for r in named or [])


def denies_plain_http(st: dict[str, Any]) -> bool:
    """Whether a policy statement refuses every request to the bucket that comes without TLS, whoever sends it."""
    if st.get("Effect") != "Deny" or not is_anyone(st.get("Principal")):
        return False
    if not _whole_bucket(st):
        return False
    cond = st.get("Condition")
    if not isinstance(cond, dict) or len(cond) != 1 or any(isinstance(b, dict) and len(b) != 1 for b in cond.values()):
        return False        # all parts must hold, so a second one leaves some plain HTTP requests through
    for op, block in cond.items():
        if str(op) in ("Bool", "BoolIfExists") and isinstance(block, dict):
            for key, v in block.items():
                if str(key).lower() == "aws:securetransport" and any(str(x).lower() == "false" for x in as_list(v)):
                    return True
    return False


def facts(found: dict[str, Any], account_id: str, tags: dict[str, str] | None = None,
          expected_algorithm: str | None = None, acl: dict[str, Any] | None = None) -> dict[str, Any]:
    """What the nightly check keeps for exposure, from a bucket's reading (verify.describe). Counts and switch
    names only: never the other accounts' numbers or the policy itself. acl (acl.read_acl) counts where ACLs are on."""
    statements = policy_statements(found.get("policy"))
    try:
        sids = [s["Sid"] for g in grants(tags or {}) for s in g.statements("x")]
    except Exception:       # grant tags changed by hand: the check names them; here they are policy like any other
        sids = []
    # What cannot be read counts as open: a false alarm is looked at.
    public_policy, others, by_grant = bool(UNREAD.broken(found.get("policy"))), set(), set()
    for st in statements:
        if effect_of(st) == "Deny":
            continue
        accounts = _accounts(st) - {account_id}
        if open_to_anyone(st):
            public_policy = True
        others |= accounts
        if st.get("Sid") in sids:
            by_grant |= accounts
    acl_grants = (acl or {}).get("grants") or []
    by_acl = sum(not g["public"] and g["principal"] not in LOG_WRITERS for g in acl_grants)
    algorithm = (found.get("encryption") or {}).get("algorithm") if isinstance(found.get("encryption"), dict) else None
    return {"public_off": switches_off(found.get("public_access_block")), "public_policy": public_policy,
            "other_accounts": len(others), "other_by_grant": len(by_grant & others),
            "tls_only": any(denies_plain_http(s) for s in statements),
            "encryption": algorithm if isinstance(algorithm, str) else None,
            "kms_expected": str(expected_algorithm or "").startswith("aws:kms"),
            # Only where the ACL gives somebody something, so a reading kept by an earlier version reads the same.
            **({"public_acl": True} if any(g["public"] for g in acl_grants) else {}),
            **({"acl_accounts": by_acl} if by_acl else {})}


def effective_off(f: dict[str, Any]) -> list[str]:
    """The switches that neither the bucket's block nor the account's own has on; the bucket's alone where the
    account's was not read (a reading kept by an earlier version, or a role that may not read it)."""
    off = [str(x) for x in f.get("public_off") or []]
    account = f.get("account_off")
    return [k for k in off if k in account] if isinstance(account, list) else off


def open_points(points: Iterable[dict[str, Any]], public_off: Any) -> int:
    """How many of a bucket's access points (access_points.judge) are open to anyone: the point's policy lets anyone
    in, its own switch does not stop it, and neither does the bucket's or the account's (public_off: the switches
    that are off in both, effective_off). A VPC-only point is not counted: only who is in that VPC gets through it."""
    if STOPS not in (public_off if isinstance(public_off, list) else [STOPS]):
        return 0
    return sum(isinstance(p, dict) and p.get("anyone") == YES for p in points)


def _open_points(f: dict[str, Any]) -> int:
    n = f.get("open_points")
    return n if isinstance(n, int) and not isinstance(n, bool) and n > 0 else 0


def lets_anyone_in(f: Any) -> bool:
    """Whether the last check found the bucket open to everyone: its policy, its ACL or an access point lets anyone in, and
    neither the bucket's nor the account's block stops it. As everywhere here, what could not be read counts as open."""
    if not _is_facts(f):
        return False
    off = effective_off(f)
    return bool(f["public_policy"] and STOPPED_BY["policy"] in off or f.get("public_acl") and STOPPED_BY["acl"] in off or _open_points(f))


def _is_facts(f: Any) -> bool:
    return (isinstance(f, dict) and all(k in f for k in FACT_KEYS) and isinstance(f["public_off"], list)
            and isinstance(f["other_accounts"], int) and not isinstance(f["other_accounts"], bool))


def checks(f: dict[str, Any]) -> list[dict[str, Any]]:
    """The bucket's four checks: {key, label, ok, line}."""
    bucket_off, off = [str(x) for x in f["public_off"]], effective_off(f)
    stops = " (a policy statement is written for anyone; the block stops it)" if f["public_policy"] else ""
    if not bucket_off:
        public = "Block Public Access on" + stops
    elif not off:
        public = ("Block Public Access on for the whole account" + stops + "; the bucket's own is "
                  + ("off" if len(bucket_off) == 4 else "partly on"))
    elif len(off) == 4:
        public = "Block Public Access off" + ("; the policy lets anyone in" if f["public_policy"] else "")
    else:
        public = (f"Block Public Access: {plural(len(off), 'switch', 'switches')} off ({', '.join(off)})"
                  + (", on the bucket and for the account" if len(off) != len(bucket_off) else ""))
    n, mine = f["other_accounts"], min(f["other_by_grant"], f["other_accounts"])
    by_acl = f.get("acl_accounts") or 0
    points = _open_points(f)
    if f["public_policy"] or f.get("public_acl") or points:
        by = [*(["the policy"] if f["public_policy"] else []), *(["the bucket's ACL"] if f.get("public_acl") else []),
              *(["an access point" if points == 1 else plural(points, "access point")] if points else [])]
        own = and_words(by) + (" let anyone in" if len(by) > 1 or points > 1 else " lets anyone in")
        own, own_ok = own[0].upper() + own[1:], False
    elif n:
        own = f"{plural(n, 'other account')} let in" + (
            "" if not mine else " by tw-s3 grants" if mine == n else f" ({mine} by tw-s3 grants)")
        own_ok = False
    elif by_acl:
        own, own_ok = f"{plural(by_acl, 'other account')} let in by the bucket's ACL", False
    else:
        own, own_ok = "Only this account", True
    algo = f["encryption"]
    if algo not in ENCRYPTED:
        enc, enc_ok = "No default encryption", False
    elif f["kms_expected"] and not str(algo).startswith("aws:kms"):
        enc, enc_ok = "S3's own keys; its sensitivity asks for a KMS key", False
    else:
        enc, enc_ok = ("Encrypted with a KMS key" if str(algo).startswith("aws:kms") else "Encrypted with S3's keys"), True
    return [
        {"key": "public_blocked", "label": LABELS["public_blocked"], "ok": not off, "line": public},
        {"key": "own_account", "label": LABELS["own_account"], "ok": own_ok, "line": own},
        {"key": "tls_only", "label": LABELS["tls_only"], "ok": bool(f["tls_only"]),
         "line": "Refuses requests without TLS" if f["tls_only"] else "Takes requests without TLS"},
        {"key": "encrypted", "label": LABELS["encrypted"], "ok": enc_ok, "line": enc},
    ]


def score_of(found_checks: list[dict[str, Any]], w: dict[str, int]) -> int:
    """0 to 100: the share of the checks' weights that are met. w: each check's weight; all zero counts as 100."""
    whole = sum(w[c["key"]] for c in found_checks)
    if whole <= 0:
        return 100
    return round(100 * sum(w[c["key"]] for c in found_checks if c["ok"]) / whole)


def segments(score: int | None) -> int | None:
    """How many of the tile's nine segments are lit (a score under 100 never lights all nine)."""
    if score is None:
        return None
    lit = round(score * SEGMENTS / 100)
    return min(lit, SEGMENTS - 1) if score < 100 else SEGMENTS


def _action(b: dict[str, Any], key: str) -> str:
    """repair: the recipe's repair plan puts it back (the check found it differs there); else review. No repair plan
    mends an access point, so an open one is always for review."""
    setting = RECIPE_SETTING[key]
    if key == "own_account" and _open_points(b.get("exposure") or {}):
        return "review"
    if b.get("status") == "differs" and any(isinstance(d, dict) and d.get("setting") == setting
                                            for d in b.get("differences") or []):
        return "repair"
    return "review"


def summary(buckets: Iterable[dict[str, Any]], w: dict[str, int] | None = None,
            as_of: str | None = None) -> dict[str, Any]:
    """The Exposure tile and its pop-up from the last check's buckets. One function, so the tile, the pop-up, the
    Overview card and tw-s3 exposure agree. {value: score of 100 or None, unit, segments (lit of 9), tone, line,
    rows: [{bucket, score, checks, lowers}], lowers: [{key, label, points, buckets, action}], known, unknown,
    weights, as_of}. value is None (never a 0 standing in for unknown) until a check has read some bucket."""
    w = {**DEFAULT_WEIGHTS, **(w or {})}
    rows: list[dict[str, Any]] = []
    unknown: list[str] = []
    for b in buckets:
        name = b.get("bucket") if isinstance(b, dict) else None
        if not isinstance(name, str) or not name or b.get("status") == "missing":
            continue
        f = b.get("exposure")
        if b.get("status") not in ("ok", "differs") or not _is_facts(f):
            unknown.append(name)
            continue
        found = checks(f)
        lowers = [{"key": c["key"], "label": c["label"], "line": c["line"], "points": w[c["key"]],
                   "action": _action(b, c["key"])} for c in found if not c["ok"] and w[c["key"]] > 0]
        rows.append({"bucket": name, "score": score_of(found, w), "checks": found, "lowers": lowers})
    rows.sort(key=lambda r: (r["score"], r["bucket"]))
    out: dict[str, Any] = {"weights": w, "rows": rows, "unknown": sorted(unknown), "known": len(rows),
                           "as_of": as_of, "value": None, "unit": "of 100", "segments": None, "tone": None,
                           "lowers": []}
    if not rows:
        out["line"] = ("Worked out at the next nightly check" if unknown else "No buckets yet")
        return out
    value = round(sum(r["score"] for r in rows) / len(rows))
    whole = sum(w.values()) or 1
    lowers = []
    for key in CHECKS:
        hit = [r for r in rows if any(x["key"] == key for x in r["lowers"])]
        if hit:
            acts = {x["action"] for r in hit for x in r["lowers"] if x["key"] == key}
            lowers.append({"key": key, "label": LABELS[key],
                           "points": round(100 * w[key] * len(hit) / whole / len(rows), 1),
                           "buckets": [r["bucket"] for r in hit], "action": "repair" if acts == {"repair"} else "review"})
    lowers.sort(key=lambda x: (-x["points"], CHECKS.index(x["key"])))
    if not lowers:
        line = ("Every bucket: " if len(rows) > 1 else "") + "closed to the public, only your AWS account, encrypted connections, encryption on"
    else:
        top = lowers[0]
        line = f"{FAILED[top['key']]}: {plural(len(top['buckets']), 'bucket')}"
        if len(lowers) > 1:
            line += f" · {plural(len(lowers) - 1, 'more check')}"
    if unknown:
        line += f" · {len(unknown)} not read"
    out.update(value=value, segments=segments(value), tone="ok" if value == 100 and not lowers else "attention",
               lowers=lowers, line=line)
    return out


def text(found: dict[str, Any]) -> str:
    """tw-s3 exposure: the score and its line, what lowers it, then each bucket's four checks."""
    head = "Exposure: " + (f"{found['value']} of 100" if found["value"] is not None else "not known yet")
    lines = [f"{head}. {found['line']}."]
    if found.get("as_of"):
        lines.append(f"From the check of {when_text(found['as_of'])}.")
    w = found["weights"]
    lines.append("Weights: " + ", ".join(f"{LABELS[k]} {w[k]}" for k in CHECKS))
    for x in found["lowers"]:
        lines.append(f"  {FAILED[x['key']]} (-{x['points']:g}): {', '.join(x['buckets'])} "
                     f"({'repair plan: tw-s3 check --fix-plan' if x['action'] == 'repair' else 'review: tw-s3 who NAME'})")
    for r in found["rows"]:
        lines.append(f"  {r['bucket']}: {r['score']} · " + " · ".join(
            ("ok " if c["ok"] else "NOT ") + c["line"] for c in r["checks"]))
    for name in found["unknown"]:
        lines.append(f"  {name}: not read at the last check")
    return "\n".join(lines)
