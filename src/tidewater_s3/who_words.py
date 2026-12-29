"""The words of "Who can open this bucket", for tw-s3 who and the Access card (who_card.py)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from . import levels as LEVELS
from . import who_opens as OPENS
from . import who_read as READ
from .state import local, parse_iso, plural

TITLE = "Who can open this bucket"
TILES = (("can_open", "Can open it"), ("can_read", "Can read"), ("can_write", "Can write"), ("admin", "Admin"),
         ("not_sure", "Not sure"))
MISSING_TITLE = "This list may be missing people"
MISSING = ("Tidewater only reads this bucket's own rules today. People and roles can also get in through their own AWS "
           "permissions. An administrator usually can.",
           "To show everyone, Tidewater needs to read your account's permission lists. It can only read them. It can't "
           "change anyone's access.")
REASONS = {OPENS.ADDED_HERE: "Added here", OPENS.OWN: "Own AWS permissions", OPENS.BOTH: "Both"}
UNSURE = {
    OPENS.LABEL: "Only if a label on the person matches a label on the files. Tidewater can't tell who that is ahead of time.",
    OPENS.OTHER_KEY: "The files are locked with a key from another AWS account. Tidewater can't read that key's rules.",
    OPENS.PATTERN: "Its permissions are written in a way Tidewater can't follow yet. Look at them in AWS to be sure.",
    OPENS.SECOND_STEP: "Only after a second sign-in step. Tidewater can't tell if this person uses one.",
}
CANT_SEE = ("Some limits your organization's main account can set on every bucket.",
            "Keys and roles that belong to another AWS account.",
            "Extra limits a person is given at the moment they sign in.")

# The Access card only (who_card.py).
PRESS = "Press a row to see why."
AGAIN = "Check again"
AGAIN_OPENS = "opens this card again with today's answer from AWS"      # the link's hover text: where it goes
MIGHT = "Might have access"
REMOVE = "Remove what was added here"
FOLDED = "Public access, network and encryption key"
READING = "Reading each user's and role's permissions"
GOES_ON = "You can close this card. The check keeps going."
HOW = "How Tidewater worked this out"
STEPS = ("It read this bucket's own rules.",
         "It read the permissions of every user, group and role in this AWS account.",
         "For each one, it followed AWS's own order: a \"no\" anywhere wins, then a \"yes\" from either place is enough.",
         "It checked that the bucket's encryption key lets them open the files.")
CANT_SEE_TITLE = "What it can't see"
HOW_END = ("Where one of these could change the answer, the row says \"Not sure\". Tidewater only reads. It never tries to open "
           "your files to test.")
FIND = {"label": "Find someone", "placeholder": "Type a name, like nightly or Hana",
        "kinds": [{"key": "all", "label": "Everyone"}, {"key": "person", "label": "People"}, {"key": "role", "label": "Roles"},
                  {"key": "group", "label": "Groups"}],
        "reasons": [{"key": OPENS.ADDED_HERE, "label": "Added here"}, {"key": OPENS.OWN, "label": "Own AWS permissions"}],
        "nobody": "No one matches.", "everyone": "Show everyone"}
# The steps of "Show me how"; how_to() puts the stack's name in. The setup file has to be written for this computer's own connection, which a card cannot
# do yet, so the card has no Download button and today's console is not given these steps.
HOW_TO = {
    "button": "Show me how", "later": "Not now",
    "line": "It takes about two minutes. You do it in AWS, the same way you connected.",
    "steps": ["Press Download the new setup file below.",
              "In AWS, open CloudFormation and choose the stack named {stack}.",
              "Press the Update button, then choose Replace existing template, and upload the file.",
              "Keep pressing the Next button, then the Submit button. Wait for \"UPDATE_COMPLETE\".",
              "Come back here and press Check again."],
    "see": "What you should see: this card lists everyone who can open the bucket, and why.",
    "undo": "To undo it: upload the earlier setup file the same way. Tidewater keeps a copy for you.",
    "reads_title": "What the new file lets Tidewater read",
    "reads": [{"text": "Each user's, group's and role's permissions", "names": "iam:GetAccountAuthorizationDetails"},
              {"text": "AWS's own answer for one user or role, as a second check", "names": "iam:SimulatePrincipalPolicy"},
              {"text": "The rules of the keys that lock your buckets", "names": "kms:GetKeyPolicy, kms:ListGrants"}],
    "ready": False}


def how_to(stack: str) -> dict[str, Any]:
    """The steps that give Tidewater the permissions this card needs, for the CloudFormation stack of this name."""
    return {**HOW_TO, "steps": [step.replace("{stack}", stack) for step in HOW_TO["steps"]]}


LEVEL_LINES = {
    ("admin", ""): "Can read, write and delete files, and change the bucket's settings.",
    ("read-write", ""): "Can read, add, change and delete files.",
    ("read-write", LEVELS.CANT_DELETE): "Can read and add files. Can't delete them.",
    ("read-write", LEVELS.CANT_ADD): "Can read and delete files. Can’t add them.",
    ("write", ""): "Can add, change and delete files. Can't read them.",
    ("write", LEVELS.CANT_DELETE): "Can add files. Can't read or delete them.",
    ("write", LEVELS.CANT_ADD): "Can delete files. Can’t read or add them.",
    ("read", ""): "Can read files. Can't change anything."}
ADDED_LINE = "Someone gave this access on this card, for {where}. It is in the bucket's own rules."
CHANGE_LINE = "Tidewater can't take this away. It is changed in IAM, AWS's permission system."
# What two of AWS's own policies do; said only when the name is AWS's (who_card.policies_of_aws).
DOES = {"AdministratorAccess": "do everything in this AWS account", "ReadOnlyAccess": "read everything in this AWS account"}
SIGN_INS = "People who sign in to AWS with this level."
A_JOB = "A job or program in your account."
PUBLIC_CLOSED = "Closed. No one outside your AWS account can open this bucket."
PRIVATE_NETWORK = "Only through your private network."
OWN_KEY = "This bucket has its own key. People you add here can use it."
ROOM = "Plenty. The bucket's rules use {size} of the {limit} that S3 allows."

# ------------------------------------------------------------ the lines for what is not known, or only in part
HALF = "The check did not finish. The list below is from {time}. Press Check again."
HALF_NOTHING = "The check did not finish. Press Check again."
OLD = "Checked {days} ago. Press Check again for today's answer."
ORGANIZATION = "Your organization may set limits Tidewater can't see from this account."
ONLY_FOLDER = "Only in the folder {folder}."
KEY_STOPS = "Can see the list of files. Can't open them: the encryption key doesn't allow it."
NAMES_ONLY = "Can see the list of files. Can't open them."
CANT_SEE_HEAD = "Can't see:"
OTHER_ACCOUNT = "It belongs to another AWS account. That account's own permissions have to allow it too."
KEY_UNREAD = "Tidewater could not read the rules of the key that locks the files."
OTHER_ONE = "The other user or role in this account can't open this bucket."
NOBODY = "Tidewater found no one who can open this bucket."
NAMES_LEVEL = "File names only"
UNREAD_ENTRY = "Tidewater could not read all of this account's permissions, so somebody may be missing here."
MORE = "{n} more"
MORE_WHERE = "To see everyone, run tw-s3 who and the bucket’s name in the terminal."
JOIN_LATER = "People who join later get the same access."


def _clock(at: Any, now: float) -> tuple[str, str]:
    """("today" or the date, "2:14 PM") in this computer's zone."""
    t = local(datetime.fromtimestamp(parse_iso(at), timezone.utc))
    today = local(datetime.fromtimestamp(now, timezone.utc)).date()
    return ("today" if t.date() == today else f"on {t.date().isoformat()}", t.strftime("%I:%M %p").lstrip("0"))


def time_of(at: Any, now: float) -> str:
    """When a check ran, as short as it can be: only the time for today, else the date and the time."""
    day, clock = _clock(at, now)
    return clock if day == "today" else f"{day.removeprefix('on ')} {clock}"


def checked_line(who: dict[str, Any], now: float) -> str:
    """The line that says how fresh the list is: when it was read, that it is old, or that the last check did not finish."""
    if who["failed_at"]:
        return HALF.format(time=time_of(who["read_at"], now))
    if who["days_old"] is not None:
        return OLD.format(days=plural(who["days_old"], "day", "days"))
    day, clock = _clock(who["read_at"], now)
    return (f"Checked {day} at {clock}. Looked at all {who['looked']} users and roles in "
            f"{plural(who['seconds'], 'second', 'seconds')}.")


def summary(rows: list[dict[str, Any]]) -> str:
    """Who can surely open the bucket, counted by kind. The not sure ones are not in it."""
    sure = [r["kind"] for r in rows if r["status"] == "can"]
    people = sum(k in ("user", "person") for k in sure)
    return (f"{plural(people, 'person', 'people')}, {plural(sure.count('role'), 'role', 'roles')} and "
            f"{plural(sure.count('group'), 'group', 'groups')}.")


def others_line(n: int) -> str:
    """The line for the users and roles that can't open the bucket (n is 1 or more)."""
    if n == 1:
        return OTHER_ONE
    return f"The other {n} users and roles in this account can't open this bucket."


def name(row: dict[str, Any]) -> str:
    """A row's name as people know it: for a role that Identity Center made, the name of its permission set."""
    return f"{row['sign_in']} (sign-in role)" if row.get("sign_in") else row["name"]


def kind(row: dict[str, Any]) -> str:
    """What a row is, in brackets after its name; a group with how many people are in it, when that is known."""
    if row["kind"] == "group":
        n = row.get("people_count")
        return "(group)" if n is None else f"(group, {plural(n, 'person', 'people')})"
    return "(person)" if row["kind"] in ("user", "person") else f"({row['kind']})"


def level(key: str | None, partial: str) -> str:
    """"Read/write, can't delete"."""
    words = LEVELS.PARTIAL_LABELS.get(partial)
    return LEVELS.LABELS.get(key or "", "") + (f", {words}" if words else "")


def why_unsure(row: dict[str, Any], who: dict[str, Any]) -> str:
    """Why it is not sure whether somebody can open the bucket, in one sentence."""
    kind_ = row["why_unsure"]
    if kind_ == "other_account":
        return OTHER_ACCOUNT
    if kind_ == OPENS.ORGANIZATION:
        return ORGANIZATION
    if kind_ == OPENS.OTHER_KEY and who["key_rules"] and not who["key_rules"]["other_account"]:
        return KEY_UNREAD
    return UNSURE.get(kind_, UNSURE[OPENS.PATTERN])


def added_here(n: int) -> str:
    """The heading while only the access given on this card is known."""
    return f"{n} added here. There may be more."


def checking(n: int) -> str:
    """The line above the list; with nobody added here only its first half."""
    return f"Checking now. The {n} added here {'is' if n == 1 else 'are'} shown already." if n else "Checking now."


def opened(row: dict[str, Any], who: dict[str, Any], aws_policies: frozenset[str] = frozenset()) -> list[tuple[str, str]]:
    """The lines of an opened row on the card: (the bold words, the rest)."""
    where = f"the folder {row['only_folder']}" if row["only_folder"] else "the whole bucket"
    out: list[tuple[str, str]] = []
    if row["status"] == "not_sure":
        out.append(("Why not sure.", why_unsure(row, who)))
        if row["level_if"]:
            out.append(("If it applies:", f"{level(row['level_if'], row['limited_if'])}, {where}."))
    else:
        if row["level"] is None:
            out.append((f"{NAMES_LEVEL}.", KEY_STOPS if row["key_stops"] else NAMES_ONLY))
        else:
            cut = "" if row["level"] == "admin" else row["limited"]
            out.append((f"{LEVELS.LABELS[row['level']]}.", LEVEL_LINES[row["level"], cut]))
        if row["reason"] in (OPENS.ADDED_HERE, OPENS.BOTH):
            out.append(("Added here.", ADDED_LINE.format(where=where)))
        if row["reason"] in (OPENS.OWN, OPENS.BOTH):
            # "Nobody added this here" would be untrue of somebody who has both.
            said = ["No one added this here."] if row["reason"] == OPENS.OWN else []
            if row["policy"]:
                said.append(f"A permission called {row['policy']} does it.")
                if row["policy"] in DOES and row["policy"] in aws_policies:
                    said.append(f"It lets {'this role' if row['kind'] == 'role' else 'them'} {DOES[row['policy']]}.")
            if said:
                out.append(("Own AWS permissions.", " ".join(said)))
            if row["reason"] == OPENS.OWN and row["only_folder"]:
                out.append(("", ONLY_FOLDER.format(folder=row["only_folder"])))
            out.append(("To change it:", CHANGE_LINE))
    if row["kind"] == "role" and (used := used_by(row)):
        out.append(("Who uses this role:", used))
    if row["kind"] == "group":
        n = row.get("people_count")
        out.append(("Who is in it:", JOIN_LATER if n is None else f"{plural(n, 'person', 'people')} today. {JOIN_LATER}"))
    return out


def used_by(row: dict[str, Any]) -> str:
    """Said only when the role's trust policy names one kind of user and it is one there are words for."""
    kinds = {u["kind"] for u in row.get("used_by") or []}
    return SIGN_INS if row.get("sign_in") or kinds == {"sign_in"} else A_JOB if kinds == {"service"} else ""


def small(row: dict[str, Any], shown: str = "") -> str:
    """The opened row's small print: AWS's full name, then where the access comes from."""
    center = {"group": f"Identity Center group {shown or row['name']}", "person": f"Identity Center user {row['name']}"}
    first = row.get("arn") or center.get(row["kind"], row["name"])
    here = row["reason"] in (OPENS.ADDED_HERE, OPENS.BOTH) and row["status"] == "can"
    return "  ·  ".join(filter(None, [first, "bucket policy" if here else "", row["policy"] or ""]))


def row_lines(row: dict[str, Any], who: dict[str, Any]) -> list[str]:
    """One row in text: its line, then what is worth saying under it."""
    first = f"{name(row)} {kind(row)}"
    under = []
    if row["status"] == "not_sure":
        out = f"{first}: Not sure. Might have access"
        under.append("Why not sure. " + why_unsure(row, who))
        if row["level_if"]:
            where = f"the folder {row['only_folder']}" if row["only_folder"] else "the whole bucket"
            under.append(f"If it applies: {level(row['level_if'], row['limited_if'])}, {where}.")
        return [out, *under]
    if row["level"] is None:
        return [first, KEY_STOPS if row["key_stops"] else NAMES_ONLY]
    out = f"{first}: {level(row['level'], row['limited'])}. {REASONS.get(row['reason'], '')}".rstrip()
    if row["only_folder"]:
        under.append(ONLY_FOLDER.format(folder=row["only_folder"]))
    if row["reason"] in (OPENS.OWN, OPENS.BOTH) and row["policy"]:
        nobody = "No one added this here. " if row["reason"] == OPENS.OWN else ""
        under.append(f"{nobody}A permission called {row['policy']} does it.")
    if row["key_stops"] and row["answers"].get("to_read") == "no" and row["answers"].get("to_list") == "yes":
        under.append(KEY_STOPS)
    return [out, *under]


def text(who: dict[str, Any], now: float) -> str:
    """The list on the command line."""
    rows = who["rows"]
    lines = [f"{TITLE}:"]
    if who["state"] != READ.READY:
        lines.append(f"  {added_here(len(rows))}")
        if who["state"] == READ.FAILED:
            lines.append(f"  {HALF_NOTHING}")
        else:
            lines += [f"  {MISSING_TITLE}", *(f"    {t}" for t in MISSING)]
        for r in rows:
            lines += _indented(row_lines(r, who))
        return "\n".join(lines)
    if rows:
        lines.append(f"  {summary(rows)}")
        lines.append("  " + ", ".join(f"{label} {who['totals'][key]}" for key, label in TILES))
    else:
        lines.append(f"  {NOBODY}")
    lines.append(f"  {checked_line(who, now)}")
    if not who["complete"]:
        lines.append(f"  {MISSING_TITLE}")
    for status, label in (("not_sure", "Not sure"), ("can", "Can open it")):
        some = [r for r in rows if r["status"] == status]
        if some:
            lines.append(f"  {label}")
            for r in some:
                lines += _indented(row_lines(r, who))
    if who["cannot_open"]:
        lines.append(f"  {others_line(who['cannot_open'])}")
    if who["second_check"] != "done":
        lines.append(f"  {ORGANIZATION}")
    lines += [f"  {CANT_SEE_HEAD}", *(f"    {t}" for t in CANT_SEE)]
    return "\n".join(lines)


def _indented(lines: list[str]) -> list[str]:
    return [f"    {lines[0]}", *(f"      {t}" for t in lines[1:])]
