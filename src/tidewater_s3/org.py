"""All accounts from AWS Organizations.

With the setting `org_accounts_from = "organizations"` the All accounts tab reads its list of accounts from AWS
Organizations (ListAccounts, read only) instead of only the `org_accounts` table in the settings. The call is made
from the management account or a delegated administrator, through the read-only role `tw-s3 setup --org-role`
plans there (setting `org_role_arn`; empty: the service's own sign-in). The list is kept in the state folder
(`org-accounts.json`) and read again once it is older than `org_refresh_hours` (24: daily); a failed read is tried
again after an hour, and until then the last list read (or the settings table alone) is used, saying why.

Rules: the settings table stays as the fallback and wins where both name an account (its label is
used). Suspended and closed accounts (and accounts being closed) are left out and shown as such. Only an account's
number, name and state are kept: never its email address, ARN or join details.
"""

from __future__ import annotations

import re
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any, Callable

from . import door as DOOR
from .account_guard import WrongAccount
from .state import State, iso, kept_seconds, when_text

__all__ = ["REGION", "Listing", "listing", "read_accounts", "label_for", "merge", "text", "words"]

REGION = "us-east-1"            # Organizations is global; its endpoint lives here
FROM_ORGANIZATIONS = "organizations"
FROM_SETTINGS = "settings"
RETRY_AFTER_FAILURE = 3600      # seconds before a failed read is tried again
MAX_PAGES = 1000                # ListAccounts gives at most 20 a page: 20,000 accounts, far above AWS's quotas
MAX_NAME = 50                   # an account name is at most 50 characters in Organizations
ACTIVE = "ACTIVE"
RESERVED = frozenset({"left-out"})   # the All accounts page keys left-out rows "left-out/LABEL"
# Organizations' account states (State; the older Status for answers without it) that are left out, in words.
LEFT_OUT = {"SUSPENDED": "Suspended", "PENDING_CLOSURE": "Being closed", "CLOSED": "Closed"}
NUMBER_RE = re.compile(r"^[0-9]{12}$")


class OrgReadError(Exception):
    """The account list could not be read in full (the reason is plain words)."""


def read_accounts(client: Any) -> list[dict[str, str]]:
    """Every account of the organization, page by page: [{id, name, state}]. Accounts are kept once (by number),
    in the order AWS lists them; an entry without a twelve-digit number is skipped."""
    found: dict[str, dict[str, str]] = {}
    token: str | None = None
    seen: set[str] = set()
    for _ in range(MAX_PAGES):
        answer = client.list_accounts(**({"NextToken": token} if token else {}))
        for a in answer.get("Accounts") or []:
            number = a.get("Id") if isinstance(a, dict) else None
            if not isinstance(number, str) or not NUMBER_RE.fullmatch(number):
                continue
            name = a.get("Name")
            found[number] = {"id": number, "name": _clean(name) if isinstance(name, str) else "",
                             "state": _state(a.get("State") or a.get("Status"))}
        token = answer.get("NextToken")
        if not token:
            return list(found.values())
        if not isinstance(token, str) or token in seen:
            # A page token given twice (or not text) would list the same pages again until MAX_PAGES.
            raise OrgReadError("AWS Organizations gave the same page of accounts twice; stopped there.")
        seen.add(token)
    raise OrgReadError(f"AWS Organizations listed more than {MAX_PAGES} pages of accounts; stopped there.")


def _clean(name: str) -> str:
    """An account name on one line, at most 50 characters (shown as it is in the console and the terminal):
    control characters (a terminal's colour or cursor codes, say) are dropped."""
    shown = "".join(c if c.isprintable() else " " for c in name)
    return " ".join(shown.split())[:MAX_NAME]


def _state(value: Any) -> str:
    """An account state as Organizations writes it (capitals and _), ACTIVE when missing; other characters are
    dropped, so an odd state is still left out and shown in plain words."""
    state = re.sub(r"[^A-Z0-9_]", "", str(value or ACTIVE).upper())[:30]
    return state or "UNKNOWN"


def label_for(name: str, number: str, taken: set[str]) -> str:
    """A console label for an account from Organizations: its name as a lowercase slug (like the settings
    table's labels), "account-" and the number's last four digits when the name gives none; the last four
    digits added when the label is taken, the whole number when that is taken too."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40].strip("-")
    if slug and not slug[0].isalpha():
        slug = f"account-{slug}"[:40].strip("-")
    slug = slug or f"account-{number[-4:]}"
    taken = taken | RESERVED
    for candidate in (slug, f"{slug}-{number[-4:]}", f"{slug}-{number}"):
        if candidate not in taken:
            return candidate
    raise OrgReadError("two accounts have the same number")   # cannot happen: numbers are kept once


@dataclass
class Listing:
    """The accounts the All accounts tab covers, and those left out."""
    source: str                                                   # settings | organizations
    accounts: dict[str, str] = field(default_factory=dict)        # label -> number, the ones read
    origin: dict[str, str] = field(default_factory=dict)          # label -> settings | organizations | both
    names: dict[str, str] = field(default_factory=dict)           # label -> the name in Organizations
    left_out: list[dict[str, str]] = field(default_factory=list)  # [{label, id, name, state, words}]
    read_at: str | None = None                                    # when Organizations was last read in full
    problem: str | None = None                                    # why the last read failed (plain words)
    org_total: int | None = None                                  # accounts in the organization (last read)

    def to_dict(self) -> dict[str, Any]:
        """The accounts as tw-s3 accounts --json and the API give them."""
        return {"source": self.source, "read_at": self.read_at, "problem": self.problem,
                "organization_accounts": self.org_total,
                "accounts": [{"label": label, "id": number, "from": self.origin.get(label, FROM_SETTINGS),
                              **({"name": self.names[label]} if label in self.names else {})}
                             for label, number in self.accounts.items()],
                "left_out": list(self.left_out)}


def merge(table: dict[str, str], org: list[dict[str, str]] | None) -> Listing:
    """The settings table and the organization's list as one: the table first, in its order (its labels win),
    then the organization's other active accounts by label. Suspended and closed accounts are left out, also
    when the table names them. org None: Organizations was never read; the table alone."""
    listing = Listing(FROM_ORGANIZATIONS)
    label_of = {number: label for label, number in table.items()}
    taken = set(table)
    later: dict[str, str] = {}
    left: set[str] = set()
    for a in org or []:
        number, state = a["id"], a.get("state", ACTIVE)
        label = label_of.get(number)
        if label is None:
            label = label_for(a.get("name", ""), number, taken)
            taken.add(label)
        if a.get("name"):
            listing.names[label] = a["name"]
        if state != ACTIVE:
            left.add(number)
            listing.left_out.append({"label": label, "id": number, "name": a.get("name", ""), "state": state,
                                     "words": LEFT_OUT.get(state, state.replace("_", " ").capitalize())})
            continue
        if number in label_of:
            listing.origin[label] = "both"
        else:
            later[label] = number
            listing.origin[label] = FROM_ORGANIZATIONS
    for label, number in table.items():
        if number not in left:
            listing.accounts[label] = number
            listing.origin.setdefault(label, FROM_SETTINGS)
    for label in sorted(later):
        listing.accounts[label] = later[label]
    listing.left_out.sort(key=lambda a: a["label"])
    listing.org_total = len(org) if org is not None else None
    return listing


def words(e: BaseException) -> str:
    """Why Organizations could not be read, in plain words (never AWS's message: it can name accounts)."""
    from .trouble import UNKNOWN, words as aws_trouble

    if isinstance(e, OrgReadError):
        return str(e)
    code = ((getattr(e, "response", None) or {}).get("Error") or {}).get("Code") if isinstance(
        getattr(e, "response", None), dict) else None
    if code == "AWSOrganizationsNotInUseException":
        return ("This account is not in an organization (AWS Organizations groups accounts together). Sign in to the "
                "organization's main account (AWS calls it the management account). Or name the accounts in the setting"
                " org_accounts.")
    if code in ("AccessDeniedException", "AccessDenied"):
        return ("AWS Organizations refused the account list. Only the organization's main account, or an account it put"
                " in charge (a delegated administrator), may read it. The tool reads it through the role that tw-s3 "
                "setup --org-role makes (setting org_role_arn).")
    if code == "TooManyRequestsException":
        return "AWS Organizations is busy; the account list is read again within the hour."
    return aws_trouble(e) or f"AWS Organizations' account list could not be read. {UNKNOWN}"


def listing(table: dict[str, str], source: str, state: State, read: Callable[[], list[dict[str, str]]],
            clock: Callable[[], float], refresh_hours: int = 24, force: bool = False, via: str = "",
            named: str = "") -> Listing:
    """The accounts as the settings say: the table alone (source "settings"), or merged with Organizations' list,
    read again when the kept one is older than refresh_hours (or force). read() makes the AWS call. via: the role
    it is read through (org_role_arn); a list kept from another role (another organization, perhaps) is read
    again at once and never used in its place. named: the account the settings are for (account_guard.py), kept with
    the list; a list without it, or with another, may be from a wrong sign-in and is not used either. A WrongAccount
    from read() goes on to the caller, and nothing is kept."""
    if source != FROM_ORGANIZATIONS:
        return Listing(FROM_SETTINGS, dict(table), {label: FROM_SETTINGS for label in table})
    doc = state.org_accounts()
    if doc.get("via", via) != via:            # kept before org_role_arn changed (a list without "via": older)
        doc = {}
    if named and doc.get("for") != named:     # kept before the sign-in was checked, or for another account's settings
        doc = {}
    mark = {"via": via, **({"for": named} if named else {})}
    now = clock()
    read_at = kept_seconds(doc.get("read_at"))
    tried_at = kept_seconds(doc.get("tried_at"))
    fresh = (read_at is not None and 0 <= now - read_at < refresh_hours * 3600
             and isinstance(doc.get("accounts"), list))
    waiting = bool(doc.get("problem")) and tried_at is not None and 0 <= now - tried_at < RETRY_AFTER_FAILURE
    if (force or not (fresh or waiting)) and not DOOR.is_off():     # off for now: the kept list, no failed try noted
        try:
            accounts = read()
            doc = {"read_at": iso(now), "tried_at": iso(now), "accounts": accounts, **mark}
        except WrongAccount:
            raise
        except Exception as e:  # one failed read keeps the last list (or the table alone)
            doc = {**doc, "tried_at": iso(now), "problem": words(e), **mark}
        with suppress(OSError):         # the list is good now; only the next look reads it again
            state.save_org_accounts(doc)
    kept = doc.get("accounts")
    found = merge(table, _valid(kept) if isinstance(kept, list) else None)
    found.read_at = doc.get("read_at") if isinstance(doc.get("read_at"), str) else None
    found.problem = doc.get("problem") if isinstance(doc.get("problem"), str) else None
    return found


def _valid(kept: list[Any]) -> list[dict[str, str]]:
    """The kept list, without entries a hand edit or damage broke; an account kept twice is used once (the last)."""
    found: dict[str, dict[str, str]] = {}
    for a in kept:
        if isinstance(a, dict) and isinstance(a.get("id"), str) and NUMBER_RE.fullmatch(a["id"]):
            found[a["id"]] = {"id": a["id"], "name": _clean(a["name"]) if isinstance(a.get("name"), str) else "",
                              "state": _state(a.get("state"))}
    return list(found.values())


def summary_line(found: Listing) -> str:
    """One line on where the list came from (the All accounts page and tw-s3 accounts)."""
    if found.source == FROM_SETTINGS:
        return "Accounts from the settings (org_accounts)."
    out = []
    if found.read_at:
        out.append(f"Accounts from AWS Organizations, read at {when_text(found.read_at)}, and the settings.")
    else:
        out.append("AWS Organizations has not been read yet; accounts from the settings only.")
    if found.left_out:
        n = len(found.left_out)
        out.append(f"{n} suspended or closed account{'s are' if n != 1 else ' is'} left out.")
    if found.problem:
        out.append(f"The last read failed: {found.problem}"
                   + (" The list read before is used." if found.read_at else ""))
    return " ".join(out)


def text(found: Listing) -> str:
    """What tw-s3 accounts prints: one line per account with where it is named, then those left out and why."""
    lines = [summary_line(found)]
    width = max((len(label) for label in (*found.accounts, *(a["label"] for a in found.left_out))), default=5)
    for label, number in found.accounts.items():
        where = {"both": "settings and Organizations", FROM_ORGANIZATIONS: "Organizations"}.get(
            found.origin.get(label, ""), "settings")
        name = found.names.get(label)
        lines.append(f"  {label:<{width}}  {number}  from {where}" + (f"  ({name})" if name else ""))
    for a in found.left_out:
        lines.append(f"  {a['label']:<{width}}  {a['id']}  left out: {a['words'].lower()}"
                     + (f"  ({a['name']})" if a.get("name") else ""))
    if not found.accounts and not found.left_out:
        lines.append("  No accounts are set up.")
    return "\n".join(lines)
