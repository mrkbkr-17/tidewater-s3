"""Who on Give access as a search: the names of the account's IAM roles and users,
read when the form opens and kept in memory only (nothing is written to the state folder).

The list is a help for picking, never a permission: the plan checks a pick by the same rules as a typed value
(web.py: _typed_who, _check_point, _point_principal). When AWS refuses the listing, or it fails, read() raises and
the form shows the typed box as before. Left out: AWS's service-linked roles (path /aws-service-role/, used by AWS
services only) and the tool's own role.
"""

from __future__ import annotations

from typing import Any

SERVICE_PATH = "/aws-service-role/"
MAX_EACH = 1000          # roles, and users, listed at most; past it the field also takes a typed ARN
PLACEHOLDER = "Search roles and users"
PLACEHOLDER_DIRECTORY = "Search groups, people, roles and users"
# One line each at the field's real width (half of the card at 1280 wide is about 50 letters): longer ones are cut with "more".
HELP = "Search by name: a role or user in your account."
# With the Owner list on, the choices say "Identity Center group": the line says what that is in its own words, so
# the explanation of the term (page_words.py) is not added after it, which made it two lines. The grey words in the
# box already say "Search groups, people, roles and users".
HELP_DIRECTORY = "Groups and people are from AWS's sign-in list."
# Past MAX_EACH the box also takes typed words; a typed value that is no ARN is refused with an example of one.
HELP_CUT = "Search by name, or type one that is not listed."
# Said in the plan of a grant to a single user (grants.py, access_points.py), no longer under the search.
USER_NOTE = "A single user's access has to be given again if you later move people to IAM Identity Center or Entra."
# The link after the help: where someone who is not in the list is added. AWS's own page
# for users and roles, a fixed address with nothing of this account in it. Pressing it opens AWS in the person's own
# browser and sign-in; the tool asks AWS nothing for it. An older console leaves it out, so no help line speaks of it.
LINK_LABEL = "Add a user or role in AWS"
LINK_DOMAIN, LINK_PATH = "console.aws.amazon.com", "/iam/"
KIND_GROUP, KIND_PERSON, KIND_ROLE, KIND_USER = "Identity Center group", "Identity Center person", "Role", "User"


def _names(iam: Any, operation: str, key: str, name_key: str, marker: str) -> tuple[list[dict[str, str]], bool]:
    out: list[dict[str, str]] = []
    for page in iam.get_paginator(operation).paginate():
        for item in page.get(key, []):
            name, arn, path = item.get(name_key), item.get("Arn"), item.get("Path") or "/"
            if not isinstance(name, str) or not name or not isinstance(arn, str) or marker not in arn:
                continue
            if isinstance(path, str) and path.startswith(SERVICE_PATH):
                continue
            out.append({"name": name, "arn": arn})
            if len(out) > MAX_EACH:
                return sorted(out[:MAX_EACH], key=lambda r: r["name"].lower()), True
    return sorted(out, key=lambda r: r["name"].lower()), False


def read(iam: Any, own_role: str = "") -> dict[str, Any]:
    """{roles: [{name, arn}], users: [{name, arn}], cut} from iam:ListRoles and iam:ListUsers, each by name.
    Raises what AWS raises: the caller then shows the typed box."""
    roles, cut_roles = _names(iam, "list_roles", "Roles", "RoleName", ":role/")
    users, cut_users = _names(iam, "list_users", "Users", "UserName", ":user/")
    return {"roles": [r for r in roles if r["name"] != own_role], "users": users, "cut": cut_roles or cut_users}


def choices(directory: list[dict[str, str]], listing: dict[str, Any]) -> list[dict[str, str]]:
    """Identity Center groups, then its people (both only when the Owner list is on), then roles, then single
    users. A label is "name · kind": the console shows the name with its kind quieter beside it."""
    groups = [{"value": c["value"], "label": f"{c['label'].removeprefix('Group: ')} · {KIND_GROUP}"}
              for c in directory if c["value"].startswith("group/")]
    people = [{"value": c["value"], "label": f"{c['label']} · {KIND_PERSON}"}
              for c in directory if not c["value"].startswith("group/")]
    roles = [{"value": r["arn"], "label": f"{r['name']} · {KIND_ROLE}"} for r in listing["roles"]]
    users = [{"value": u["arn"], "label": f"{u['name']} · {KIND_USER}"} for u in listing["users"]]
    return groups + people + roles + users


def with_link(field: dict[str, Any], console_domain: str) -> dict[str, Any]:
    """The field with its link to AWS's page for users and roles. Without it where AWS's console has another address
    (GovCloud, China): the web console makes no link of those, and this page would be the wrong AWS."""
    if console_domain != LINK_DOMAIN:
        return field
    return field | {"help_link": {"label": LINK_LABEL, "url": f"https://{LINK_DOMAIN}{LINK_PATH}"}}


def help_words(directory: bool, listing: dict[str, Any]) -> str:
    """The one line under the search: what to search for, or, past the cut, that a missing one can be typed."""
    if listing["cut"]:
        return HELP_CUT
    return HELP_DIRECTORY if directory else HELP
