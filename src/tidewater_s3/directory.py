"""The owner list from AWS IAM Identity Center: its users and groups, read now and then and kept.

With the setting `owner_directory = "identity-center"` the Owner picker (owners.py) also offers every
user and group in the account's Identity Center directory, so people pick a real name instead of typing
one. Kept of a user: the display name, the sign-in name as the pages show it, the Owner tag made from it, and one-way
fingerprints of the user ID, the sign-in name and the addresses, so the signed-in person is shown once, as "NAME (SIGN-IN
NAME, you)". A sign-in name that is an email address is kept up to the @; only when two people have the same part before
it are both kept, and shown, whole. Kept of a group: its name, the slug made from it, and a fingerprint of its ID (so a
group's grant on the Access card shows its name). No other addresses, no IDs, and nothing about who is in which group. The
Access card reads a group's people live when a group is picked (resolve); they are never kept.

Sign-in roles (setting group_grants): the roles of this account people sign in with (IAM roles that trust a SAML or
OpenID Connect provider, like Identity Center's AWSReservedSSO_ roles), read with iam:ListRoles and kept beside the
list (`sign-in-roles.json`: role names only). Settings > S3 > Groups maps each group to one of them
(setting group_roles); a group's grant names that role.

- Reads: `sso-admin ListInstances` (to find the directory, unless `identity_store_id` names it) and
  `identitystore ListUsers` / `ListGroups`, in `identity_center_region` (default: the first region).
- Kept in the state folder (`owner-directory.json`, owner-only) and read again after
  `directory_refresh_hours`; `tw-s3 owners --refresh` reads it at once. When AWS does not answer, the
  last list is kept and the reason is noted; the picker never waits on it twice in a row.
- The tool's role needs three read-only permissions for it (`tw-s3 setup` adds them when the setting
  is on; see the README, "Owner list from Identity Center").
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from contextlib import suppress
from typing import Any, Callable

from tidewater_toolkit.naming import short_name

from . import door as DOOR
from . import trouble as TR
from .owners import kept_people, name_table as _names, person_slug, plain_sign_in, shown_name, sort_key
from .recipe import MAX_SLUG

__all__ = ["DIRECTORY_FILE", "IDENTITY_CENTER", "MAX_ENTRIES", "cached", "read_identity_center", "refresh",
           "resolve", "every_group", "group_people", "slugs_for", "IAM_ACTIONS", "GRANT_ACTIONS", "ROLE_ACTIONS",
           "ROLES_FILE", "MAX_ROLES", "read_sign_in_roles", "refresh_roles", "cached_roles", "role_label", "group_name_for"]

IDENTITY_CENTER = "identity-center"
# Said on Settings > S3 and by tw-s3 owners when the account has no Identity Center (the role may read it, and AWS
# answers with none).
NO_DIRECTORY = "No Identity Center was found for this AWS account, so there are no people or groups to list."
DIRECTORY_FILE = "owner-directory.json"
MAX_ENTRIES = 5000          # users and groups together; a bigger directory is cut and says so
# What the tool's role needs, all read only (setup.py adds them when owner_directory is on).
IAM_ACTIONS = ("identitystore:ListGroups", "identitystore:ListUsers", "sso:ListInstances")
# The Access card (grants for people) also reads who is in a group, when a group is picked; read only.
GRANT_ACTIONS = ("identitystore:ListGroupMemberships",)
# A group's grant (setting group_grants): the account's sign-in roles, for Settings > S3 > Groups; read only.
ROLE_ACTIONS = ("iam:ListRoles",)
ROLES_FILE = "sign-in-roles.json"
MAX_ROLES = 199             # the console shows at most 200 choices (one is "no role")
SSO_PATH = "/aws-reserved/sso.amazonaws.com/"
SSO_NAME_RE = re.compile(r"AWSReservedSSO_(.+)_[0-9a-f]{16}")


def _user_name(u: dict[str, Any]) -> str:
    """A user's readable name: the display name, else given and family name, else "" (the sign-in name is then shown)."""
    name = (u.get("DisplayName") or "").strip()
    if not name:
        n = u.get("Name") or {}
        name = (n.get("Formatted") or " ".join(x for x in (n.get("GivenName"), n.get("FamilyName")) if x) or "").strip()
    return _plain(name)


def _add_sign_ins(users: list[dict[str, Any]]) -> None:
    """Give each user sign_in (their sign-in name as shown), tag (what a new Owner tag says; "" when nothing makes one) and
    pick (what their row in Who stands for). An address is shown up to the @, unless somebody else has the same part."""
    def part(u: dict[str, Any]) -> str:
        return short_name(u["user_name"]) or u["user_name"]
    shared = Counter(part(u).casefold() for u in users)
    for u in users:
        u["sign_in"] = plain_sign_in(u["user_name"] if shared[part(u).casefold()] > 1 else part(u))
        u["tag"] = person_slug(u["user_name"]) or person_slug(u["name"]) or ""
        u["pick"] = fingerprint(u["user_name"]) if u["user_name"].strip() else ""


def _shown(u: dict[str, Any]) -> str:
    return shown_name(u["name"], u["sign_in"])


def fingerprint(value: str) -> str:
    """A one-way fingerprint of a sign-in name, user ID or address (so the signed-in person can be found in the
    list without keeping the value itself)."""
    return hashlib.sha256(("tw-s3-owner:" + (value or "").strip().lower()).encode()).hexdigest()[:20]


def _user_keys(u: dict[str, Any]) -> list[str]:
    """Fingerprints of what the console's sign-in may name a person by: the user ID, the user name, the
    addresses and external IDs. Only fingerprints are kept, never the values."""
    values = [u.get("UserId"), u.get("UserName")]
    values += [e.get("Value") for e in u.get("Emails") or [] if isinstance(e, dict)]
    values += [e.get("Id") for e in u.get("ExternalIds") or [] if isinstance(e, dict)]
    return sorted({fingerprint(v) for v in values if isinstance(v, str) and v.strip()})


def _plain(text: str) -> str:
    """Display names go into the form's labels: control characters and angle brackets out, at most 80."""
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]*>", "", text))     # a tab or line break between words stays a space
    return re.sub(r"[\x00-\x1f\x7f<>]", "", text)[:80].strip()


def slugs_for(names: list[str], taken: set[str]) -> dict[str, str]:
    """{slug: name} for the groups' names, in order; a second one with the same slug gets a number (data-team-2). Names that
    make no valid slug are left out (they can still be typed with Other...)."""
    out: dict[str, str] = {}
    for name in names:
        base = person_slug(name)
        if not base:
            continue
        slug, n = base, 2
        while slug in taken or slug in out:
            tail = f"-{n}"
            slug = base[:MAX_SLUG - len(tail)].rstrip("-") + tail
            n += 1
        out[slug] = name
    return out


class NoIdentityCenter(LookupError):
    """AWS answered, and the account has no Identity Center in the region asked."""


def _store(client_for: Callable[[str], Any], store_id: str) -> str:
    if store_id:
        return store_id
    instances = []
    for page in client_for("sso-admin").get_paginator("list_instances").paginate():
        instances += page.get("Instances", [])
    stores = [i["IdentityStoreId"] for i in instances if i.get("IdentityStoreId")]
    if not stores:
        raise NoIdentityCenter("no Identity Center in this account and region (set identity_store_id or "
                               "identity_center_region)")
    return stores[0]


def _read_all(client_for: Callable[[str], Any], store_id: str) -> dict[str, Any]:
    """Everything the lists are made from, in memory only: users (name, keys, user name, id, and _add_sign_ins' three) and
    groups (name, id). Groups get their slugs exactly as in the kept list, so one picked in a form names the same group."""
    store_id = _store(client_for, store_id)
    ids = client_for("identitystore")
    users: list[dict[str, Any]] = []
    groups: list[dict[str, Any]] = []
    cut = False
    for page in ids.get_paginator("list_groups").paginate(IdentityStoreId=store_id):
        groups += [{"name": _plain(g.get("DisplayName") or ""), "id": g.get("GroupId", "")}
                   for g in page.get("Groups", [])]
        if len(groups) >= MAX_ENTRIES:
            cut = True
            break
    for page in ids.get_paginator("list_users").paginate(IdentityStoreId=store_id):
        users += [{"name": _user_name(u), "keys": _user_keys(u), "user_name": u.get("UserName") or "",
                   "id": u.get("UserId", "")} for u in page.get("Users", [])]
        if len(users) + len(groups) >= MAX_ENTRIES:
            cut = True
            break
    _add_sign_ins(users)
    # Everybody and every group as read, also those the list leaves out (group_people).
    every = {"all_users": users, "all_groups": groups}
    groups = sorted((g for g in groups if g["name"]), key=lambda g: sort_key(g["name"]))[:MAX_ENTRIES]
    people = sorted((u for u in users if _shown(u)), key=lambda u: (sort_key(_shown(u)), u["user_name"]))[:max(0, MAX_ENTRIES - len(groups))]
    group_slugs: dict[str, dict[str, Any]] = {}
    for slug, name in slugs_for([g["name"] for g in groups], set()).items():
        group_slugs[slug] = next(g for g in groups if g["name"] == name and g not in group_slugs.values())
    return {"store": store_id, "groups": group_slugs, "people": people, "cut": cut, "client": ids, **every}


def read_identity_center(client_for: Callable[[str], Any], store_id: str = "") -> dict[str, Any]:
    """{store, people: [{name, sign_in, tag, pick, keys}], groups: {slug: name}, group_match, cut} from Identity Center.

    client_for(service) -> a client in the directory's region (sso-admin, identitystore)."""
    raw = _read_all(client_for, store_id)
    # Groups by a fingerprint of their ID, so the Access card can show a group grant's name (the ID is not kept).
    group_match = {fingerprint(g["id"]): s for s, g in raw["groups"].items() if g.get("id")}
    return {"store": raw["store"], "groups": {s: g["name"] for s, g in raw["groups"].items()},
            "people": [{k: u[k] for k in ("name", "sign_in", "tag", "pick", "keys")} for u in raw["people"]],
            "group_match": group_match, "cut": raw["cut"]}


def resolve(client_for: Callable[[str], Any], store_id: str, pick: str) -> dict[str, Any]:
    """Who a pick on the Access card means, read live from Identity Center:
    {kind: person | group, name, people: [{name, user_name}]}, a person's name as shown_name gives it.

    pick: "user/<fingerprint of the sign-in name>" or "group/<slug>" from the list, or a typed sign-in name or display
    name. The fingerprint stands for the sign-in name itself, so a list that changed since can't give somebody else."""
    raw = _read_all(client_for, store_id)
    kind, _, slug = pick.partition("/")
    if kind == "group" and slug in raw["groups"]:
        g = raw["groups"][slug]
        members: set[str] = set()
        for page in raw["client"].get_paginator("list_group_memberships").paginate(
                IdentityStoreId=raw["store"], GroupId=g["id"]):
            members |= {(m.get("MemberId") or {}).get("UserId", "") for m in page.get("GroupMemberships", [])}
        # From everybody read, not from the list of slugs: a name that makes no slug (one in Chinese, say) is a member too.
        named = [u for u in raw["all_users"] if u["id"] and u["id"] in members]
        people = sorted(({"name": _shown(u) or u["user_name"], "user_name": u["user_name"]} for u in named),
                        key=lambda p: (sort_key(p["name"]), p["user_name"]))
        return {"kind": "group", "name": g["name"], "id": g["id"], "store": raw["store"], "people": people}
    typed = pick.strip().lower()
    if kind == "user" and slug:
        found = [u for u in raw["all_users"] if u["pick"] == slug]
    else:
        found = [u for u in raw["all_users"] if typed and typed in (u["user_name"].lower(), u["name"].lower(), _shown(u).lower())]
    if len(found) == 1:
        shown = _shown(found[0])
        return {"kind": "person", "name": shown, "people": [{"name": shown, "user_name": found[0]["user_name"]}]}
    if found:
        raise LookupError("more than one person has that name; type their Identity Center user name")
    raise LookupError("no one in Identity Center has that name or user name")


def every_group(client_for: Callable[[str], Any], store_id: str) -> dict[str, Any]:
    """Every group of Identity Center, read live and never kept: {groups: [{id, name}], complete}, by name.

    Only the groups are read, nobody in them. A group whose name has nothing to show is named by its ID, so none is left
    out unsaid. complete is False when there are more than MAX_ENTRIES groups; the first ones read are given."""
    store_id = _store(client_for, store_id)
    groups: list[dict[str, str]] = []
    for page in client_for("identitystore").get_paginator("list_groups").paginate(IdentityStoreId=store_id):
        groups += [{"id": g["GroupId"], "name": _plain(g.get("DisplayName") or "") or g["GroupId"]}
                   for g in page.get("Groups", [])]
        if len(groups) > MAX_ENTRIES:
            break
    return {"groups": sorted(groups[:MAX_ENTRIES], key=lambda g: (sort_key(g["name"]), g["id"])),
            "complete": len(groups) <= MAX_ENTRIES}


def group_people(client_for: Callable[[str], Any], store_id: str, group: str) -> dict[str, Any]:
    """Who is in one group, read live and never kept: {group, people: [{name, user_name}], complete}.

    group: the group's name exactly as Identity Center has it, or its ID. complete is False when somebody in it could not
    be named (a directory larger than is read), so a short list never passes for the whole one."""
    raw = _read_all(client_for, store_id)
    asked = group.strip()
    found = [g for g in raw["all_groups"] if asked and asked in (g["id"], g["name"])]
    if len(found) > 1:
        raise LookupError("More than one group has that name; ask by the group's ID instead")
    if not found:
        raise LookupError("Identity Center has too many people and groups to read them all, and that group is not among "
                          "those read" if raw["cut"] else "Identity Center has no group with that name")
    members: set[str] = set()
    for page in raw["client"].get_paginator("list_group_memberships").paginate(
            IdentityStoreId=raw["store"], GroupId=found[0]["id"]):
        members |= {(m.get("MemberId") or {}).get("UserId", "") for m in page.get("GroupMemberships", [])}
    named = [u for u in raw["all_users"] if u["id"] and u["id"] in members]
    people = sorted(({"name": u["name"] or u["sign_in"], "user_name": u["user_name"]} for u in named),
                    key=lambda p: (sort_key(p["name"]), p["user_name"]))
    return {"group": found[0]["name"], "people": people, "complete": members == {u["id"] for u in named}}


def group_name_for(kept: dict[str, Any] | None, group_id: str) -> str:
    """A group's display name from the kept list (by the fingerprint of its ID), or ""."""
    if not kept:
        return ""
    slug = _names(kept.get("group_match")).get(fingerprint(group_id))
    return _names(kept.get("groups")).get(slug, "") if slug else ""


def name_for(kept: dict[str, Any] | None, user_name: str) -> str:
    """A person as the pages show them, from the kept list (by the fingerprint of their sign-in name), or ""."""
    pick = fingerprint(user_name)
    return next((_shown(p) for p in kept_people((kept or {}).get("people")) if p["pick"] == pick), "")


def tag_for(kept: dict[str, Any] | None, sign_in: str) -> str:
    """The Owner tag of the person who signs in as this, from the kept list, or ""."""
    key = fingerprint(sign_in)
    return next((p["tag"] for p in kept_people((kept or {}).get("people")) if key in p["keys"]), "") if sign_in else ""


def cached(state: Any) -> dict[str, Any] | None:
    """The kept list ({at, store, people, groups, cut, error?}), or None. Tables of the wrong shape read as empty
    and entries of the wrong shape are left out, so the pages never fail on a damaged file. An older file has a table of
    people without their sign-in names: it reads as none, so the list is read again."""
    doc = state._read(DIRECTORY_FILE)
    if not isinstance(doc, dict) or (isinstance(doc.get("people"), dict) and doc["people"]):
        return None
    doc = {**doc, "people": kept_people(doc.get("people")), **{k: _names(doc.get(k)) for k in ("groups", "group_match")}}
    for k in ("at", "tried", "error", "store"):
        if k in doc and not isinstance(doc[k], str):
            del doc[k]
    return doc


def refresh(settings: Any, state: Any, client_for: Callable[[str], Any] | None, *,
            force: bool = False) -> dict[str, Any] | None:
    """The kept list, read again from Identity Center when it is older than directory_refresh_hours
    (or force). A failed read keeps the last list, notes why and its time (so the next try waits a
    full refresh period too). None when the setting is off."""
    from .state import iso, parse_iso
    if settings.owner_directory != IDENTITY_CENTER:
        return None
    kept = cached(state)
    now = state.clock()
    if kept and not force:
        try:
            age = (now - parse_iso(kept.get("tried") or kept["at"])) / 3600
        except (KeyError, TypeError, ValueError):
            age = None
        if age is not None and 0 <= age < settings.directory_refresh_hours:
            return kept
    if client_for is None or DOOR.is_off():     # off for now: the kept list, and no failed try noted
        return kept
    try:
        fresh = read_identity_center(client_for, settings.identity_store_id)
    except Exception as e:  # noqa: BLE001 - any AWS trouble: keep the last list
        code = (getattr(e, "response", None) or {}).get("Error", {}).get("Code") or type(e).__name__
        with state.locked():
            newer = cached(state)
            if newer and newer.get("at") != (kept or {}).get("at"):
                return newer            # another process read it meanwhile: its list stays, not the one from before
            # none: AWS answered that there is no Identity Center, which the pages say plainly (not "did not answer").
            none = isinstance(e, NoIdentityCenter)
            doc = {**{k: v for k, v in (kept or {"people": [], "groups": {}}).items() if k != "none"},
                   "tried": iso(now), "error": "could not read Identity Center",
                   "why": NO_DIRECTORY if none else TR.code_words(code), **({"none": True} if none else {})}
            with suppress(OSError):     # the list is good now; only the next look reads it again
                state._write(DIRECTORY_FILE, doc)
        return doc
    doc = {"at": iso(now), **fresh}
    with suppress(OSError):     # the list is good now; only the next look reads it again
        state._write(DIRECTORY_FILE, doc)
    return doc


# ------------------------------------------------------------ sign-in roles (Settings > S3 > Groups)

def _trust(doc: Any) -> dict[str, Any]:
    """A role's trust policy as IAM hands it back (a dict, or URL-encoded JSON text)."""
    if isinstance(doc, dict):
        return doc
    if isinstance(doc, str):
        import json
        from urllib.parse import unquote
        try:
            found = json.loads(unquote(doc))
        except ValueError:
            return {}
        return found if isinstance(found, dict) else {}
    return {}


def _sign_in_kind(role: dict[str, Any]) -> str:
    """"identity-center", "saml", "web" when people sign in with this role (its trust allows a SAML or OpenID
    Connect provider), else ""."""
    if (role.get("Path") or "").startswith(SSO_PATH):
        return "identity-center"
    statements = _trust(role.get("AssumeRolePolicyDocument")).get("Statement") or []
    for st in statements if isinstance(statements, list) else [statements]:
        if not isinstance(st, dict) or st.get("Effect") != "Allow":
            continue
        actions = st.get("Action") or []
        # IAM action names are case-insensitive (STS:AssumeRoleWithSAML is the same action).
        actions = [str(a).lower() for a in ([actions] if isinstance(actions, str) else
                                            actions if isinstance(actions, list) else [])]
        principal = st.get("Principal") or {}
        if not isinstance(principal, dict) or not principal.get("Federated"):
            continue
        if "sts:assumerolewithsaml" in actions:
            return "saml"
        if "sts:assumerolewithwebidentity" in actions:
            return "web"
    return ""


def role_label(name: str, kind: str = "") -> str:
    """A sign-in role as Settings shows it: Identity Center's roles by their permission set's name."""
    m = SSO_NAME_RE.fullmatch(name)
    if m or kind == "identity-center":
        return f"{m.group(1) if m else name} (Identity Center)"[:80]
    return f"{name} ({'SAML' if kind == 'saml' else 'OpenID Connect' if kind == 'web' else 'role'} sign-in)"[:80]


def read_sign_in_roles(iam: Any, skip: tuple[str, ...] = ()) -> dict[str, Any]:
    """{roles: [{name, kind}], cut} from iam:ListRoles: only roles people sign in with (Identity Center's, or a
    trust that allows a SAML or OpenID Connect provider), Identity Center's first; role names only."""
    roles: list[dict[str, str]] = []
    for page in iam.get_paginator("list_roles").paginate():
        for r in page.get("Roles", []):
            kind = _sign_in_kind(r)
            name = r.get("RoleName") or ""
            if kind and name and name not in skip:
                roles.append({"name": name, "kind": kind})
    roles.sort(key=lambda r: (r["kind"] != "identity-center", r["name"].lower()))
    return {"roles": roles[:MAX_ROLES], "cut": len(roles) > MAX_ROLES}


def cached_roles(state: Any) -> dict[str, Any] | None:
    """The kept sign-in roles ({at, roles, cut, error?}), or None. Roles that are not {name, kind} text are left
    out, so Settings and Add access never fail on a damaged file."""
    doc = state._read(ROLES_FILE)
    if not isinstance(doc, dict):
        return None
    roles = doc.get("roles") if isinstance(doc.get("roles"), list) else []
    doc = {**doc, "roles": [{"name": r["name"], "kind": r.get("kind") if isinstance(r.get("kind"), str) else ""}
                            for r in roles if isinstance(r, dict) and isinstance(r.get("name"), str) and r["name"]]}
    for k in ("at", "tried", "error"):
        if k in doc and not isinstance(doc[k], str):
            del doc[k]
    return doc


# Not one with refresh above: the same shape, but another list, kept and answered in another form.
def refresh_roles(settings: Any, state: Any, iam_for: Callable[[], Any] | None, *,
                  force: bool = False) -> dict[str, Any] | None:
    """The kept sign-in roles, read again when older than directory_refresh_hours (or force); a failed read keeps
    the last list and notes why. None when group grants are off."""
    from .state import iso, parse_iso
    if not settings.group_grants:
        return None
    kept = cached_roles(state)
    now = state.clock()
    if kept and not force:
        try:
            age = (now - parse_iso(kept.get("tried") or kept["at"])) / 3600
        except (KeyError, TypeError, ValueError):
            age = None
        if age is not None and 0 <= age < settings.directory_refresh_hours:
            return kept
    if iam_for is None or DOOR.is_off():
        return kept
    try:
        fresh = read_sign_in_roles(iam_for(), (settings.role_name,))
    except Exception as e:  # noqa: BLE001 - any AWS trouble: keep the last list
        code = (getattr(e, "response", None) or {}).get("Error", {}).get("Code") or type(e).__name__
        with state.locked():
            newer = cached_roles(state)
            if newer and newer.get("at") != (kept or {}).get("at"):
                return newer
            doc = {**(kept or {"roles": []}), "tried": iso(now), "error": "could not read IAM roles", "why": TR.code_words(code)}
            with suppress(OSError):     # the list is good now; only the next look reads it again
                state._write(ROLES_FILE, doc)
        return doc
    doc = {"at": iso(now), **fresh}
    with suppress(OSError):     # the list is good now; only the next look reads it again
        state._write(ROLES_FILE, doc)
    return doc
