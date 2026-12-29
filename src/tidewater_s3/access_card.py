"""The words of a bucket's Access card. Someone who does not know AWS reads two things at a glance: who can open this bucket, and whether it is
closed to the public. So the rows come in that order: each grant first ("Has access": a short name, AWS's full name
in the small print), then "Public access" (off and not shared only when that was read), then "Not checked" (and AWS's free extra check
when it is off), then the rest (the network rule in plain words, what else was found, the encryption key; the policy's
size only when it is filling up). Remove names who loses access.
Words only: nothing here reads AWS or changes what an action sends, and no fact about what is not checked is left out."""

from __future__ import annotations

import json
import re
from typing import Any

from tidewater_toolkit.measure import and_words

from . import acl as ACL
from . import network as NET
from . import policy_size as SIZE
from . import reach as REACH
from . import unread as UNREAD
from . import who_words as WORDS
from .directory import SSO_NAME_RE
from .grants import LEVEL_NAMES, LEVEL_OF, level_name

BUTTON_NAME = 32      # a longer name is cut on a button: one unbroken name runs off a phone's buttons
CLOSED, PARTLY, OPEN, NOT_READ = ("Closed to the public", "Not fully closed to the public", "Open to anyone",
                                  "Public access not read")
BLOCK = "Block Public Access, S3's switch that keeps the public out, "
ROW, PUBLIC, UNCHECKED, CHECKED, FREE_ROW, NETWORK, KEY = (
    "Has access", "Public access", "Not checked", "Also checked", "Free extra check", "Network", "Encryption key")
NOBODY = "No one is on this list right now."      # true before the first and after the last was removed
BY_HAND = "Could not be listed: the grant tags were changed by hand; tw-s3 check reports it."
# The one sentence that promises (round 3b): said only when the bucket's policy and the access given here were read and
# name nobody outside this account, and S3's old permissions (ACLs) are switched off for the bucket. In every other case
# the row says what was found (who outside) or what could not be read.
# "This bucket's own settings": the headline claims no more than the card reads (the policy, the access given here,
# ACLs off). What is not read at all (S3 Access Grants, a role of this account used from another) is not promised.
NOT_SHARED = "This bucket's own settings don't share it with anyone outside your AWS account."
OFF_LINE = "Off. " + NOT_SHARED
OFF_BASIS = ("Read for this: the bucket's policy and the access given here; neither names anyone outside this account. "
             "S3's old permissions (ACLs) are switched off for this bucket.")
OPEN_LINE = "On. Anyone on the internet can open this bucket."
UNREAD_LINE = "Not checked just now. Whether this bucket is shared outside your AWS account could not be read."
NOT_FULLY = "Off now, but S3's switch that keeps the public out is not fully on."
SHARED = "But it is shared outside your AWS account, with {who}; see the rows of this card."
UNKNOWN = "Whether it is shared with another AWS account is not known: {why}."
STOPPED = "A rule here is written for anyone, but S3's switch that keeps the public out stops it."
NAMED_AT_MOST = 3     # outside accounts the row names before "and N more"; each has a row of its own on the card
IN_ACCOUNT = ("People and roles in your AWS account may also have access through their own AWS permissions. You can "
              "look them up in IAM, AWS's permissions page.")
OTHER_ACCOUNTS = "Access from other AWS accounts through anything but this bucket's policy"
# A row of its own, only when AWS's free analyzer for outside access was looked for in the bucket's region and is not there.
# "This account has none set up in REGION" and not "It's off": an analyzer kept for a whole organization in another
# account of it cannot be seen from here, so only what this account shows is said.
FREE_LINE = ("AWS can also look for access from other accounts. This account has none set up in {region}. Turn it on "
             "in IAM, under Access Analyzer.")
FREE_SMALL = ("Until it is on, access from other AWS accounts through anything but this bucket's policy is not "
              "checked. No analyzer for outside access was found in this account in {region}. To turn it on: Create "
              "analyzer, zone of trust: account or organization.")
NOT_ASKED = "IAM Access Analyzer could not be asked just now. Only the bucket's own policy is listed."
BOTH_CHECKED = ("IAM Access Analyzer was asked too: access from other AWS accounts, and people and roles in your AWS "
                "account.")
INSIDE_CHECKED = "IAM Access Analyzer was asked too: people and roles in your AWS account."
KEY_LINE = ("This bucket has its own encryption key. People and roles you add here can use it, and lose that when you "
            "remove them.")
KEY_SMALL = ("People and groups get a statement in the key's policy (through S3, this bucket only); roles get a key "
             "grant. Both are taken away again with Remove.")
SHOWN_ABOVE = SIZE.LIMIT * 3 // 4     # the policy's size is a row only above three quarters of what S3 allows


def status(reach: dict[str, Any] | None) -> str:
    """The card's one-glance answer to "is it closed to the public?"."""
    if REACH.is_open(reach):
        return OPEN
    public = (reach or {}).get("public")
    return CLOSED if public == "blocked" else PARTLY if public else NOT_READ


def _who(g: Any, account: str, shown: str = "") -> tuple[str, str, str, str]:
    """(short name, kind in words, what tells it apart from another of the same name, kind to count by)."""
    if g.is_group:
        return shown or f"group {g.group_id}", "group", g.group_id, "group"
    if g.is_person:
        return shown or g.user_name, "person", g.user_name, "person"
    away = g.account != account
    tail = g.principal.split(":", 5)[5]
    if tail == "root":
        return (f"AWS account {g.account}", "another AWS account, all of it" if away else "this AWS account, all of it",
                "", "other account" if away else "this account")
    kind, _, path = tail.partition("/")
    name = path.rsplit("/", 1)[-1]
    sso = SSO_NAME_RE.fullmatch(name) if kind == "role" else None
    if sso:
        name, kind = sso.group(1), "sign-in role"
    return name, kind + (" in another AWS account" if away else ""), f"account {g.account}" if away else path, kind


def named(g: Any, account: str, shown: str = "") -> tuple[str, str]:
    """(short name, kind) of who a grant is for: an Identity Center sign-in role by its permission set's name, any
    other role or user by its own. shown: a person's or a group's display name when it is known."""
    return _who(g, account, shown)[:2]


def where(g: Any) -> str:
    """What a grant covers, in words: one folder or the whole bucket."""
    return f"folder {g.folder}" if g.folder else "whole bucket"


def lines(items: list[Any], account: str, shown: list[str]) -> list[dict[str, str]]:
    """For each grant, in order: name (who loses access, for the plan), line (the card's row) and button (its Remove
    button). Two rows or two buttons that would read the same also say what makes them different."""
    parts = [_who(g, account, s) for g, s in zip(items, shown)]

    def line(i: int, apart: bool) -> str:
        name, kind, extra, _ = parts[i]
        if kind == "person" and name.endswith(")") and not apart:      # Ana Ruiz (ana.r): the sign-in name says it is a person
            return f"{name}: {items[i].level}, {where(items[i])}"
        return f"{name} ({kind}{', ' + extra if apart and extra else ''}): {items[i].level}, {where(items[i])}"

    def button(i: int, apart: bool) -> str:
        return f"Remove {_cut(parts[i][0])} ({items[i].level}{', ' + where(items[i]) if apart else ''})"

    everyone = range(len(items))
    plain, short = [line(i, False) for i in everyone], [button(i, False) for i in everyone]
    rows = [line(i, plain.count(plain[i]) > 1) for i in everyone]
    presses = [button(i, short.count(short[i]) > 1) for i in everyone]
    out = []
    for i in everyone:
        # Still the same (a name cut short, or nothing more to tell them apart): numbered, row and button alike.
        numbered = rows.count(rows[i]) > 1 or presses.count(presses[i]) > 1
        out.append({"name": parts[i][0], "line": f"Grant {i + 1} · {rows[i]}" if numbered else rows[i],
                    "button": presses[i].replace("Remove ", f"Remove grant {i + 1}: ", 1) if numbered else presses[i]})
    return out


def _cut(name: str) -> str:
    return name if len(name) <= BUTTON_NAME else name[:BUTTON_NAME - 1] + "…"


def small_print(g: Any, missing: str | None) -> str:
    """Under a grant's row: AWS's full name for it, so two alike can be told apart. A remark only when something is
    not as it was made here (recorded but missing from the policy)."""
    remark = f"; {missing}" if missing else ""
    if g.is_group:
        return (f"Everyone in the group, also people who join later (Identity Center group {g.group_id}, signed in to "
                f"this account with {g.sign_in_role or ', '.join(g.permission_sets)}){remark}")
    if g.is_person:
        return f"Identity Center user {g.user_name}, signed in to this account{remark}"
    return f"{g.principal}{remark}"


def confirm_label(who: str, mode: str, principal: str = "") -> str:
    """The plan's confirm button, with the name the card's Remove button showed and the level as the card shows it."""
    return f"Remove {_cut(who)} ({level_name(mode, principal)})"


def _found(e: dict[str, Any], account: str) -> tuple[str, str]:
    """What an entry beyond the grants says about access from outside this account: ("no", ""), ("yes", who),
    ("stopped", "") for one written for anyone that Block Public Access stops, or ("unsure", why) when what was read
    cannot tell (an AWS service that may pass files on, access points, a name with no account in it)."""
    if e.get("effect") == "Deny" or e["source"] in ("network", "analyzer-internal"):
        return "no", ""
    if e.get("public"):
        return "stopped", ""      # written for anyone: either the card says On, or Block Public Access stops it
    ids = [i for i in re.findall(r"(?<![0-9])[0-9]{12}(?![0-9])", e["who"]) if i != account]
    named = ", ".join(dict.fromkeys(f"AWS account {i}" for i in ids))
    if e["source"] == "analyzer-external":
        return "yes", named or e["who"]
    if e["source"] == "acl":
        return (("yes", e["who"]) if e["who"].startswith("another AWS account") else
                ("no", "") if e["who"] in ACL.LOG_WRITERS.values() else
                ("unsure", "its old permissions (ACL) name someone this tool cannot place"))
    if e["source"] == "access-points":
        return "unsure", "it has access points, and each has rules of its own"
    if e["source"] != "policy":
        return "unsure", "an entry here is of a kind this tool cannot place"
    if e.get("note"):
        return "unsure", "this tool cannot read all of a rule in its policy"
    if ids:
        return "yes", named
    for part in e["who"].split(", "):
        if part.startswith("anyone"):
            return "unsure", "a rule in its policy is for anyone who meets its condition"
        if not re.search(r"(?<![0-9])[0-9]{12}(?![0-9])", part):
            return "unsure", ("its policy lets in an AWS service, which may pass files on" if "ervice" in part else
                              "a rule in its policy names someone this tool cannot place")
    return "no", ""


def _analyzer_note(note: str) -> bool:
    return note.startswith((REACH.NOT_READ, REACH.NO_OUTSIDE, REACH.NOT_LISTED, "Analyzer ")) or \
        "Could not read findings of analyzer" in note


def public_fact(items: list[Any] | None, account: str, reach: dict[str, Any] | None) -> tuple[str, str | None]:
    """(the line, its small print) of the row "Public access". "Off. This bucket's own settings don't share it with
    anyone outside your AWS account." only when the bucket's policy and the access given here were read and name nobody outside this
    account, ACLs are switched off, and Block Public Access is fully on. Anything less says what was found (who
    outside) or what could not be read; never more than was read."""
    if reach is None:
        return UNREAD_LINE, "The bucket's policy and Block Public Access could not be read just now."
    notes = [n for n in reach.get("notes", []) if not _analyzer_note(n)]
    block = _block(reach)
    if REACH.is_open(reach):
        return OPEN_LINE, " ".join([block, *notes])
    who, why, stopped = _outside(items, account, reach, notes)
    more = ([SHARED.format(who=and_words(who, most=NAMED_AT_MOST))] if who else []) + ([UNKNOWN.format(why="; ".join(why))] if why else []) + \
        [STOPPED] * stopped
    head = "Off." if reach.get("public") == "blocked" else NOT_FULLY
    return " ".join([head, *(more or [NOT_SHARED])]), " ".join([block, *([] if more else [OFF_BASIS]), *notes])


def _block(reach: dict[str, Any]) -> str:
    return BLOCK + ("is fully on." if reach.get("public") == "blocked" else "is not fully on.")


def _outside(items: list[Any] | None, account: str, reach: dict[str, Any], notes: list[str]) -> tuple[list[str], list[str], bool]:
    """(who outside this account it is shared with, why that is not known, whether a rule for anyone is stopped by Block
    Public Access), from the bucket's own settings, the access given here and AWS's analyzer for outside access."""
    seen = [_found(e, account) for e in reach.get("entries", []) if e["source"] != "grant"]
    seen += [("yes", f"AWS account {g.account}") for g in items or [] if not g.is_identity and g.account != account]
    if items is None:
        seen.append(("unsure", "the access given here could not be listed (its tags were changed by hand)"))
    if any(UNREAD.CANNOT in n.lower() for n in notes):
        seen.append(("unsure", "this tool cannot read all of its policy"))
    if ACL.acls_on(reach.get("object_ownership")):
        if any("its ACL could not be read" in n for n in notes):
            seen.append(("unsure", "its old permissions (ACL) could not be read"))
        seen.append(("unsure", "single files can carry old permissions (ACLs) of their own, which are not read here"))
    who, why = ([*dict.fromkeys(text for kind, text in seen if kind == k)] for k in ("yes", "unsure"))
    return who, why, any(kind == "stopped" for kind, _ in seen)


def unchecked_facts(reach: dict[str, Any] | None, asked: bool) -> list[tuple[str, str, str | None]]:
    """The rows (label, line, small print) after "Public": what this card did not check and where to look it up, and,
    only when AWS's free analyzer for outside access is off, a row that says so and where to turn it on. AWS's paid
    analyzer is not named. asked: whether IAM Access Analyzer could be asked at all."""
    if reach is None:
        return [(UNCHECKED, IN_ACCOUNT, f"{OTHER_ACCOUNTS} is not checked either: the policy and IAM Access Analyzer "
                                        "could not be read just now.")]
    notes = [n for n in reach.get("notes", []) if _analyzer_note(n)]
    no_outside = next((n for n in notes if n.startswith(REACH.NO_OUTSIDE)), None)
    no_inside = next((n for n in notes if n.startswith(REACH.NOT_LISTED)), None)
    unread = next((n for n in notes if n.startswith(REACH.NOT_READ)), None) or (None if asked else NOT_ASKED)
    rest = [n for n in notes if n not in (no_outside, no_inside, unread)]
    rows: list[tuple[str, str, str | None]] = []
    if no_inside or unread:
        small = [unread, f"{OTHER_ACCOUNTS} is not checked either."] if unread else []
        rows.append((UNCHECKED, IN_ACCOUNT, " ".join(small + rest) or None))
    else:
        rows.append((CHECKED, INSIDE_CHECKED if no_outside else BOTH_CHECKED, " ".join(rest) or None))
    if no_outside:
        region = no_outside[len(REACH.NO_OUTSIDE):].split(",", 1)[0]
        rows.append((FREE_ROW, FREE_LINE.format(region=region), FREE_SMALL.format(region=region)))
    return rows


def network_fact(e: dict[str, Any]) -> tuple[str, str]:
    """The network rule in plain words: where requests must come from, and in the small print who is never refused.
    The rule's condition is not shown as AWS writes it; tw-s3 who prints it whole."""
    through = e["who"].removeprefix("anyone not from ")
    line = (f"Only through your private network ({through})" if through != "the named networks" else
            "Only through the private networks its rule names")
    what = "everything in the bucket" if (e["access"], e["where"]) == ("everything", "the bucket, all objects") else \
        f"{e['access']} on {e['where']}"
    roles, plain = [], True
    try:
        cond = json.loads(e.get("condition") or "")
        roles = [str(a).rsplit("/", 1)[-1] for a in REACH.as_list(cond["ArnNotLike"]["aws:PrincipalArn"])]
        plain = (set(cond) == {"ArnNotLike", "BoolIfExists", "StringNotEquals"} and len(cond["StringNotEquals"]) == 1
                 and set(cond["StringNotEquals"]) <= set(NET.KINDS.values()) and set(cond["ArnNotLike"]) == {"aws:PrincipalArn"}
                 and cond["BoolIfExists"] == {"aws:PrincipalIsAWSService": "false"})
    except (ValueError, KeyError, TypeError, AttributeError):
        plain = False
    never = ("AWS services and the roles " + and_words(roles) if plain and roles else
             "the tool's, backup and replication roles and AWS services")
    return line, (f"Everyone else is refused, for {what}. Never refused: {never}. A rule made by tw-s3 (tw-s3 network)"
                  + ("." if plain else "; its condition is not as the tool writes it.") + " tw-s3 who shows it whole.")


def folded(rows: list[dict[str, Any]], found: dict[str, Any], reach: dict[str, Any], complete: bool,
           outside: bool) -> list[dict[str, Any]]:
    """The rows of the folded part "Public access, network and encryption key" once everyone who can open the bucket is
    listed: short lines, each only where it says no more than was read, with the longer line kept in the small
    print. "Not checked" goes when the list is complete, but for what is still not checked (access from other accounts).
    outside: somebody on the list may be used from outside this account."""
    # "Nobody outside your AWS account can open this bucket" promises more than the settings alone: only when AWS's free
    # analyzer for outside access was read too, and nobody on the list lets somebody else in.
    analyzed = not outside and not any(n.startswith((REACH.NOT_READ, REACH.NO_OUTSIDE)) or "Could not read findings" in n
                                       for n in reach.get("notes", [])) and not any(NOT_ASKED in (r.get("details") or "") for r in rows)
    out = []
    for r in rows:
        label, small = r["label"], r.get("details")
        if label == PUBLIC:
            r = {**r, "label": "Public"}
            if r["value"] == OFF_LINE and analyzed:
                r.update(value=WORDS.PUBLIC_CLOSED)
        elif label == UNCHECKED and complete:
            if not small:
                continue
            r = {"label": label, "value": small}
        elif label == NETWORK and r["value"].startswith("Only through your private network ("):
            r = {**r, "value": WORDS.PRIVATE_NETWORK, "details": f"{r['value']}. {small}"}
        elif label == KEY and r["value"] == KEY_LINE:
            r = {**r, "value": WORDS.OWN_KEY}
        out.append(r)
    used = SIZE.size(found.get("policy"))
    if used and used <= SHOWN_ABOVE:
        out.append({"label": "Room for more", "value": WORDS.ROOM.format(size=SIZE.kb(used), limit=SIZE.kb(SIZE.LIMIT))})
    return out


def size_fact(fact: tuple[str, str, str], size: int) -> tuple[str, str, str] | None:
    """reach.size_fact's row when the policy is above three quarters of what S3 allows; below that the card has no
    row for it (the bucket's own page shows the size always)."""
    return fact if size > SHOWN_ABOVE else None


# ------------------------------------------------------------ the "Who has access" card (the page's `access`)
# The same facts for a console that draws the card itself: one row for each grant with its level as a list, one line on
# public access, and what the list does not show. An older console goes on drawing the facts above.

TITLE = "Who has access"
EMPTY = NOBODY
EMPTY_BY_HAND = "The list of who has access can't be read: its record was changed by hand. tw-s3 check says what to do."
IS_OPEN = "Public. Anyone on the internet can open this bucket."
IS_CLOSED = "Not public."
IS_PARTLY = "Not public now, but S3's switch that keeps the public out is not fully on."
IS_SHARED = "It is shared outside your AWS account, with {who}."
STILL_UNKNOWN = "Whether anyone else outside it can open this bucket is not known: {why}."      # after IS_SHARED
CHANGE = "Change access"
MORE_TITLE = "What this list doesn't show"
WIDER, OTHERS, POINTS, RULES = ("People with wider AWS permissions", "Access from other AWS accounts", "Access points",
                                "Other rules on this bucket")
WIDER_TEXT = ("Some people and roles may open this bucket through their own AWS permissions, for example administrators. "
              "Look them up in IAM, AWS's permissions page.")
ANALYZER_OFF = ("AWS's free check, Access Analyzer, is not set up in this account in {region}, so access given in any other way is "
                "not checked. To turn it on, open Access Analyzer in IAM and create an analyzer for outside access.")
ANALYZER_ON = "AWS's free check, Access Analyzer, is on in {region} and was asked too."
ANALYZER_UNASKED = "AWS's free check, Access Analyzer, could not be asked just now, so access given in any other way is not checked."
RULES_SHOWN = 10      # a folded text names this many entries; tw-s3 who lists them all
NOW = "now"           # the value of a level that can no longer be given (an older grant's), while they have it
PICKED = ("read", "write", "read-write", "admin")


def public_part(items: list[Any] | None, account: str, reach: dict[str, Any] | None) -> dict[str, Any]:
    """access.public. closed: not public, shared with nobody outside this account as far as the bucket's own settings say,
    and Block Public Access fully on. open: anyone, or another AWS account, gets in. unknown: any part of that could
    not be read, or the switch is not fully on. The line never says more than was read (public_fact's rule)."""
    if reach is None:
        line, small = public_fact(items, account, reach)
        return {"state": "unknown", "line": line, "details": [small]}
    notes = [n for n in reach.get("notes", []) if not _analyzer_note(n)]
    found = [f"{REACH.entry_line(e)}; {REACH.entry_details(e)}" for e in reach.get("entries", []) if _is_outside(e, account)]
    if REACH.is_open(reach):
        return {"state": "open", "line": IS_OPEN, "details": [_block(reach), *notes, *found]}
    who, why, stopped = _outside(items, account, reach, notes)
    more = ([IS_SHARED.format(who=and_words(who, most=NAMED_AT_MOST))] if who else []) + \
        ([(STILL_UNKNOWN if who else UNKNOWN).format(why="; ".join(why))] if why else []) + [STOPPED] * stopped
    blocked = reach.get("public") == "blocked"
    return {"state": "open" if who else "closed" if blocked and not why else "unknown",
            "line": " ".join([IS_CLOSED if blocked else IS_PARTLY, *(more or [NOT_SHARED])]),
            "details": [_block(reach), *([] if more else [OFF_BASIS]), *notes, *found]}


def _is_outside(e: dict[str, Any], account: str) -> bool:
    return e["source"] != "grant" and (bool(e.get("public")) or _found(e, account)[0] != "no")


def levels(g: Any, account: str, accounts: Any) -> list[tuple[str, str]]:
    """(value, label) of each level this grantee can be given on the same folder: none for a replication role's copies, or
    another account the settings no longer allow; no Admin on a folder or for another account (the plan refuses both)."""
    if g.mode == "replicate" or g.account not in (account, *accounts):
        return []
    return [(v, LEVEL_NAMES[v]) for v in PICKED if v != "admin" or (not g.folder and g.account == account)]


def rows(items: list[Any], account: str, shown: list[str], accounts: Any, missing: list[str | None],
         can_give: bool) -> list[dict[str, Any]]:
    """The card's rows, one for each grant, in order, without their actions (web.py adds those). accounts: the other
    accounts access may be given to. can_give: access can be given on this bucket now. levels: [{value, label}], only where another level can be chosen; else level is its words."""
    parts = [_who(g, account, s) for g, s in zip(items, shown)]
    out = []
    for g, (name, kind, extra, _), lost in zip(items, parts, missing):
        # Another grantee of the same name and kind: what tells them apart is said on the row.
        apart = any(p[:2] == (name, kind) and o.principal != g.principal for o, p in zip(items, parts))
        row: dict[str, Any] = {"key": g.sid, "name": name, "details": [small_print(g, None)], "level": g.level,
                               "about": f"{kind[0].upper()}{kind[1:]}{', ' + extra if apart and extra else ''} · {where(g)}"}
        said = [f"{lost[0].upper()}{lost[1:]}."] if lost else []
        if can_give and (offered := levels(g, account, accounts)):
            # An older grant's level is not one that can be given today: it stands first, and today's of that name can be picked.
            now = [(NOW, g.level)] if g.older else []
            row["levels"] = [{"value": v, "label": label} for v, label in now + offered]
            row["level"] = NOW if now else LEVEL_OF[g.mode]
            kept = [o.level for o in items if o != g and (o.principal, o.folder) == (g.principal, g.folder) and o.mode != "replicate"]
            if kept:
                said.append(f"They also have {and_words(kept)} here. Choosing another level replaces "
                            f"{'both' if len(kept) == 1 else 'all of them'}.")
        if said:
            row["note"] = " ".join(said)
        out.append(row)
    return out


def more_part(items: list[Any] | None, account: str, reach: dict[str, Any] | None, asked: bool,
              points: list[str], rest: list[tuple[str, str]]) -> dict[str, Any]:
    """access.more: the two lines every bucket has, then what else was found that the rows do not show. points: the access
    points' lines. rest: (title, text) of the encryption key and the policy's size, when they have something to say."""
    entries = [e for e in (reach or {}).get("entries", []) if e["source"] != "grant"]
    notes = [n for n in (reach or {}).get("notes", []) if _analyzer_note(n)]
    inside = [e for e in entries if e["source"] == "analyzer-internal"]
    out = [(WIDER, WIDER_TEXT + (f" AWS's Access Analyzer found: {_entries(inside)}" if inside else "")),
           (OTHERS, " ".join([_shared_words(items, account, reach), *_analyzer_words(reach, notes, asked)]))]
    out += [(NETWORK, f"{line}. {small}") for line, small in (network_fact(e) for e in entries if e["source"] == "network")]
    if points:
        out.append((POINTS, "; ".join(points) + "."))
    if rules := [e for e in entries if e["source"] not in ("network", "analyzer-internal") and not _is_outside(e, account)]:
        out.append((RULES, _entries(rules)))
    return {"title": MORE_TITLE, "items": [{"title": title, "text": text} for title, text in [*out, *rest]]}


def _entries(entries: list[dict[str, Any]]) -> str:
    said = [f"{REACH.entry_line(e)} ({REACH.entry_details(e)})" for e in entries[:RULES_SHOWN]]
    over = len(entries) - RULES_SHOWN
    return "; ".join(said) + (f"; and {over} more, which tw-s3 who lists." if over > 0 else ".")


def _shared_words(items: list[Any] | None, account: str, reach: dict[str, Any] | None) -> str:
    """Whether the bucket's settings share it with another account, as far as they were read."""
    if reach is None:
        return "Whether this bucket's settings share it with another account could not be read just now."
    if REACH.is_open(reach):
        return "Anyone on the internet can open this bucket, so other accounts can too."
    who, why, _ = _outside(items, account, reach, [n for n in reach.get("notes", []) if not _analyzer_note(n)])
    return " ".join(([IS_SHARED.format(who=and_words(who, most=NAMED_AT_MOST))] if who else []) +
                    ([(STILL_UNKNOWN if who else UNKNOWN).format(why="; ".join(why))] if why else [])) or \
        "This bucket's settings don't share it with another account."


def _analyzer_words(reach: dict[str, Any] | None, notes: list[str], asked: bool) -> list[str]:
    """AWS's free check: on, not set up (and where to turn it on), or not asked; then any finding that could not be read."""
    unread = [n for n in notes if n.startswith(REACH.NOT_READ)]
    if reach is None or not asked or unread:
        return [ANALYZER_UNASKED, *unread]
    region = reach.get("region") or "this region"
    off = any(n.startswith(REACH.NO_OUTSIDE) for n in notes)
    rest = [n for n in notes if not n.startswith((REACH.NO_OUTSIDE, REACH.NOT_LISTED))]
    return [(ANALYZER_OFF if off else ANALYZER_ON).format(region=region), *rest]
