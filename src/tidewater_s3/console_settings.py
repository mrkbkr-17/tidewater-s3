"""S3's own section under the console's Settings, where the tool is set up (contract v1, section 5, "Settings").

The manifest describes the settings (`settings`: sections of fields, built here from the settings in effect); the
service answers `GET /v1/settings` and `PUT /v1/settings` (web.py routes them here). A save is checked again
here (the field's kind, then the tool's own rules in settings.validate) and kept straight away in
`console-settings.toml` in the state folder (settings.py reads it after the settings file, before TW_S3_*
variables), so the hand-written settings file is never rewritten.

A field marked `needs_aws` changes something in AWS later (every managed bucket's recipe, or billing). Saving it
only records the wanted value: the page shows a waiting line and Needs you asks "Use the new ...?". A yes saves it;
AWS itself still changes only through each bucket's own repair plan, or `tw-s3 setup`, each confirmed first. The
tool never applies such a change by itself.

Status lines on top of the page: the tool's role against what this version needs (from the last `tw-s3 setup`
preview, which reads the live role), the Owner list from Identity Center, the shared tag rules, the nightly check's
timer, regions without a log bucket or key, and where saved values are kept. Status only, never actions.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tidewater_toolkit.measure import and_words
from tidewater_toolkit.serve import HttpError, Person
from tidewater_toolkit.settings import coerce

from . import keep as KEEP
from . import need_kinds as KINDS
from . import offered as OFFERED
from . import search_words as SEARCH
from . import tag_list as TAG_LIST
from . import trouble as TR
from .directory import NO_DIRECTORY
from .last_good import is_blank
from .recipe import PlanRefused
from .state import clock_text, plural, when_text
from .settings import (ANY_REGION, CONSOLE_KEYS, Settings, SettingsError, console_path, env_keys, from_dict,
                       read_console_file, write_console_file)

__all__ = ["WAITING_FILE", "ROLE_CHECK_FILE", "schema", "settings_doc", "save", "need_items", "answer",
           "save_role_check", "field_values"]

WAITING_FILE = "settings-waiting.json"
ROLE_CHECK_FILE = "role-check.json"
MAX_LIST_ITEMS = 100
ITEM_MAX = 200
TEXT_MAX = 2000
LIST_SEP = " = "


@dataclass(frozen=True)
class Field:
    """One setting on the page: how it is named, shown and checked, and whether it changes something in AWS later (needs_aws)."""

    key: str
    label: str
    kind: str                       # text, choice, toggle, list, number
    help: str = ""
    needs_aws: bool = False
    codec: str = ""                 # how the setting's value is shown: "" (as is), pairs, layouts, directory, group_role
    extra: dict[str, Any] = field(default_factory=dict)   # choices, min, max, step, unit, placeholder, max_length
    ref: str = ""                   # group_role: the group's slug (its entry in group_roles)
    asks_line: str = ""             # needs_aws: the console's line under "Asks you first" when the usual one
                                    # ("... still asks before it changes each bucket") is not true for this setting

    def describe(self, s: Settings) -> dict[str, Any]:
        """The field as the manifest gives it to the console, with its default when the setting has one the form can show."""
        out: dict[str, Any] = {"key": self.key, "label": self.label, "kind": self.kind}
        if self.help:
            out["help"] = self.help
        if self.needs_aws:
            out["needs_aws"] = True
            if self.asks_line:
                out["asks_line"] = self.asks_line
        out.update(self.extra)
        default = to_value(self, "" if self.codec == "group_role" else getattr(Settings(), self.key))
        if _check(out, default) is None and self.codec != "group_role":   # a group's role has no default
            out["default"] = default
        return out


@dataclass(frozen=True)
class Section:
    """One card of settings on the page."""

    key: str
    label: str
    line: str
    fields: tuple[Field, ...]


# What a needs_aws setting changes, said in the Needs you item and the waiting line.
RECIPE_NOTE = ("New buckets get it at once. Buckets you made or adopted before show as \"No longer matches your rules\" at the next "
               "check. Each one changes only through its own repair plan, which asks first.")
# Cost allocation tags change billing, not a bucket: the console's usual line does not fit, so it gets this one.
COST_TAGS_LINE = ("Saving here doesn't change AWS yet. The change waits under Needs you. Once you agree to it there, "
                  "billing splits costs by these tags only after someone who manages billing turns them on. "
                  "Tidewater never does that itself.")
AWS_NOTES = {
    "kms_everywhere": RECIPE_NOTE, "kms_sensitivities": RECIPE_NOTE, "extra_tags": RECIPE_NOTE,
    "old_version_days": RECIPE_NOTE, "unfinished_upload_days": RECIPE_NOTE,
    "cost_tags": ("AWS bills split costs by these tags only after someone turns them on. Someone who may manage billing"
                  " runs tw-s3 setup --cost-tags --apply in your organization's main account (AWS calls it the "
                  "management account). The tool never does it itself."),
}


NO_ROLE = "-"                       # the Groups choice for "no sign-in role" (the group cannot be picked)
MAX_GROUP_FIELDS = 39               # the console takes at most 40 fields a section (one is the switch)


def group_fields(s: Settings, lists: dict[str, Any] | None) -> list[Field]:
    """Settings > S3 > Groups: one field per Identity Center group (from the kept Owner list), its sign-in role.
    A choice of the account's sign-in roles (kept from iam:ListRoles) when they were read, else a typed role name."""
    from .directory import role_label
    lists = lists or {}
    groups = list((lists.get("groups") or {}).items())[:MAX_GROUP_FIELDS]
    kept = [r for r in (lists.get("roles") or {}).get("roles") or [] if isinstance(r, dict) and r.get("name")]
    out = []
    for slug, name in groups:
        key = "group_role_" + slug.replace("-", "_")
        if len(key) > 63:
            continue
        role = s.group_roles.get(slug, "")
        label = (name or slug)[:60]
        if kept:
            choices = [{"value": NO_ROLE, "label": "No role: cannot be picked in Add access"}]
            choices += [{"value": r["name"], "label": role_label(r["name"], r.get("kind", ""))} for r in kept]
            if role and role not in {r["name"] for r in kept}:
                choices.append({"value": role, "label": f"{role} (not in the account's last list)"[:80]})
            out.append(Field(key, label, "choice", codec="group_role", ref=slug, extra={"choices": choices},
                             help=(f"Its people sign in to this account with role {role}" if role else
                                   "No sign-in role yet, so this group cannot be picked in Add access")))
        else:
            out.append(Field(key, label, "text", codec="group_role", ref=slug,
                             extra={"max_length": 64, "placeholder": "IAM role name, like AWSReservedSSO_Data_..."},
                             help=(f"Its people sign in to this account with role {role}" if role else
                                   "No sign-in role yet, so this group cannot be picked in Add access")))
    return out


def sections(s: Settings, lists: dict[str, Any] | None = None) -> list[Section]:
    """The settings page as this install offers it (offered.py): without the switch of a feature it does not offer.
    The Identity Center switch stays while it is on, so that it can be turned off."""
    from dataclasses import replace
    gone = set()
    if not OFFERED.offered(s, "identity-center-owners") and s.owner_directory != "identity-center":
        gone.add("owner_directory")
        if not s.group_grants:
            gone.add("group_grants")        # a group is picked from that list: no list, no groups
    if not OFFERED.offered(s, "request-numbers"):
        gone.add("request_metrics_offer")
    found = _every_section(s, lists)
    if not gone:
        return found
    kept = [replace(sec, fields=tuple(f for f in sec.fields if f.key not in gone)) for sec in found]
    return [sec for sec in kept if sec.fields]      # a section with nothing left in it is not shown


def _every_section(s: Settings, lists: dict[str, Any] | None = None) -> list[Section]:
    """The settings page, built from the settings in effect (choices follow the lists in use). lists: the kept
    Identity Center groups ({slug: name}) and sign-in roles, for the Groups section."""
    envs = [{"value": x, "label": x} for x in TAG_LIST.environments(s)]
    return [
        Section("owners", "Owner list", "The names you can pick as Owner in New bucket and Change.", (
            Field("owner_directory", "Owner list from Identity Center", "toggle", codec="directory",
                  help="Also offer every user and group in AWS IAM Identity Center (names and sign-in names). The tool's role "
                       "needs three read permissions for it (see the role line above)"),
            Field("directory_refresh_hours", "Read the list again every", "number",
                  extra={"min": 1, "max": 168, "step": 1, "unit": "hours"}),
            Field("owners_from_buckets", "Offer owners already on buckets", "toggle",
                  help="Owners the last check found on buckets made or adopted with Tidewater"),
            Field("owner_people", "People", "list", codec="pairs",
                  help="One per line: short name = Display name, like ana-ruiz = Ana Ruiz"),
            Field("owner_groups", "Owner groups", "list", codec="pairs",
                  help="One per line: short name = Display name, like sales = Sales team"),
        )),
        Section("groups", "Groups", "The role each Identity Center group uses to sign in to this account. Access for a "
                                    "group is given to that role. So a group with no role cannot be picked in Add "
                                    "access.", (
            Field("group_grants", "Give access to the group itself", "toggle",
                  help="On: the group itself gets access, through its sign-in role below. People who join later have it"
                       " too. Off: each person in the group today gets their own access. When this is on, the tool also"
                       " reads the list of roles in your account (see the role line above)"),
            *group_fields(s, lists),
        )),
        Section("regions", "Regions", "Where new buckets may be made.", (
            Field("regions", "Regions", "list",
                  help="One per line, the default first, like us-east-1. Add * last to allow any standard AWS region"),
        )),
        Section("naming", "Bucket names", "How New bucket suggests a name. Existing buckets keep their names.", (
            Field("name_pattern", "Name pattern", "text", extra={"max_length": 120, "placeholder": "{scope}-{environment}-{region_short}-{code}"},
                  help="Uses {scope} (project, or owner for Personal), {environment}, {region_short} and {code} (4 "
                       "random letters and digits). If Settings > Naming has a pattern for S3, that one is used"),
            Field("reserved_names", "Names no one may use", "list", help="One bucket name per line"),
            Field("account_regional_names", "Account and region in every name", "toggle",
                  help="Ends new names with the account number and region (S3's account-regional names)"),
        )),
        Section("defaults", "New bucket defaults", "What the New bucket form starts with. People can change each.", (
            Field("default_environment", "Environment", "choice", extra={"choices": envs},
                  help="Empty: the first one on the list in Settings, Tags"),
            Field("default_retention", "Delete files after", "text", extra={"max_length": 40, "placeholder": "never"},
                  help="never, a retention preset name or a number of days. Empty: never"),
            Field("default_storage", "Storage", "text", extra={"max_length": 80, "placeholder": "smart"},
                  help="standard: files never move. smart: S3 moves files no one opens to cheaper storage "
                       "(Intelligent-Tiering, from day 0). Or a transition preset's name, or CLASS:DAYS"),
        )),
        Section("recipe", "Rules for every bucket", "What every bucket made or adopted with Tidewater gets, and the choices the forms offer.", (
            Field("kms_everywhere", "Own encryption key for every bucket", "toggle", needs_aws=True),
            Field("retention_presets", "Retention presets", "list", codec="pairs",
                  help="One per line: name = days, like standard = 365"),
            Field("never_delete", "Buckets may keep files until they are deleted", "toggle",
                  help="Off: every new bucket says after how many days its files are deleted"),
            Field("min_retention_days", "Shortest retention", "number", extra={"min": 1, "max": 3650, "step": 1, "unit": "days"}),
            Field("max_retention_days", "Longest retention", "number", extra={"min": 1, "max": 36500, "step": 1, "unit": "days"}),
            Field("old_version_days", "Keep earlier versions for", "number", needs_aws=True,
                  extra={"min": 1, "max": 3650, "step": 1, "unit": "days"}),
            Field("unfinished_upload_days", "Clear unfinished uploads after", "number", needs_aws=True,
                  extra={"min": 1, "max": 3650, "step": 1, "unit": "days"}),
            Field("layouts", "Folder layouts", "list", codec="layouts",
                  help="One per line: name = folder, folder=days, like lake = landing=30, raw, curated"),
        )),
        Section("check", "Nightly check", "Every night it looks for buckets that are not as they were set up.", (
            Field("check_time", "Runs at", "text", extra={"max_length": 5, "placeholder": "02:30"},
                  help=("Local time, like 02:30. If you installed with apt, a new time counts at once. If a timer runs "
                        "the check, run tw-s3 schedule again to move it")),
            Field("stale_check_hours", "Say it is late after", "number", extra={"min": 1, "max": 720, "step": 1, "unit": "hours"}),
        )),
        Section("console", "In the console", "How S3 shows in the console's menu and Home.", (
            Field("home_lead", "Show the S3 card first on Home", "toggle",
                  help="The Overview's total size card at the top of Home"),
            Field("menu_label", "Menu name", "text", extra={"max_length": 24}),
        )),
        Section("metrics", "Numbers and costs", "Storage numbers, paid request metrics and size alerts.", (
            Field("request_metrics_offer", "Offer request metrics", "toggle",
                  help="Bucket pages offer turning on paid request metrics. Each still shows its price and asks first"),
            Field("request_metrics_cents_per_month", "Request metrics price shown", "number",
                  extra={"min": 0, "max": 100000, "step": 1, "unit": "cents a month"}),
            Field("stats_refresh_hours", "Read storage numbers every", "number",
                  extra={"min": 1, "max": 168, "step": 1, "unit": "hours"},
                  help=("This runs even when no page is open. Once a day's new numbers are in, AWS (CloudWatch) is not "
                        "asked again that day")),
            Field("size_limit_gb", "Size limit for every bucket", "number",
                  extra={"min": 0, "max": 10000000, "step": 1, "unit": "GB"},
                  help="0: none. A bucket's own limit wins. Alerts only, nothing is blocked"),
            Field("size_warn_percent", "Warn at", "number", extra={"min": 1, "max": 100, "step": 1, "unit": "%"}),
            Field("tip_min_saving_cents", "Show savings tips from", "number",
                  extra={"min": 0, "max": 1000000, "step": 1, "unit": "cents a month"}),
            Field("monthly_budget_dollars", "Monthly S3 budget", "number",
                  extra={"min": 0, "max": 10000000, "step": 1, "unit": "dollars"},
                  help=("0: no budget. The Overview compares its cost estimate with it, and turns amber when over. "
                        "Counts storage only")),
            Field("cost_tags", "Cost allocation tags", "list", needs_aws=True, asks_line=COST_TAGS_LINE,
                  help="Tag keys billing splits costs by, one per line, like Owner"),
        )),
    ]


def _all_fields(s: Settings, lists: dict[str, Any] | None = None) -> dict[str, tuple[Section, Field]]:
    return {f.key: (sec, f) for sec in sections(s, lists) for f in sec.fields}


def _current(s: Settings, f: Field) -> Any:
    """The setting a field shows (a group's role is its entry in group_roles)."""
    return s.group_roles.get(f.ref, "") if f.codec == "group_role" else getattr(s, f.key)


def schema(s: Settings, lists: dict[str, Any] | None = None) -> dict[str, Any]:
    """The manifest's `settings`, each field with its everyday words for the console's search (search_words.py). lists: the names of groups
    and roles; left out of the manifest that anybody who reaches the port can read."""
    return {"line": "How this S3 tool is set up. The tool keeps what you save here. Anything that would change AWS "
                    "waits for your yes in Needs you.",
            "sections": [{"key": sec.key, "label": sec.label, "line": sec.line,
                          "fields": [{**f.describe(s), "words": SEARCH.field_words(f.key)} for f in sec.fields]} for sec in sections(s, lists)]}


# ------------------------------------------------------------ values: the setting <-> the field

def to_value(f: Field, v: Any) -> Any:
    """A setting's value as the field shows it."""
    if f.codec == "directory":
        return v == "identity-center"
    if f.codec == "group_role":
        return v or (NO_ROLE if f.kind == "choice" else "")
    if f.codec == "pairs":
        return [f"{k}{LIST_SEP}{x}" for k, x in (v or {}).items()]
    if f.codec == "layouts":
        return [f"{k}{LIST_SEP}{', '.join(x)}" for k, x in (v or {}).items()]
    if isinstance(v, tuple):
        return list(v)
    return v


def from_value(f: Field, v: Any, current: Any) -> Any:
    """A field's value as the setting keeps it; raises ValueError with plain words."""
    if f.codec == "directory":
        return "identity-center" if v else ""
    if f.codec == "group_role":
        v = v.strip()
        if v in ("", NO_ROLE):
            return ""
        if not re.fullmatch(r"[A-Za-z0-9_+=.@-]{1,64}", v):
            raise ValueError("an IAM role name: letters, digits and + = . @ _ -, at most 64")
        return v
    if f.codec in ("pairs", "layouts"):
        out: dict[str, Any] = {}
        for item in v:
            name, sep, rest = item.partition("=")
            name, rest = name.strip(), rest.strip()
            if not sep or not name or not rest:
                raise ValueError(f"{item!r}: write it as name = value")
            if name in out:
                raise ValueError(f"{name} is there twice")
            if f.codec == "layouts":
                out[name] = [x.strip() for x in rest.split(",") if x.strip()]
            elif isinstance(next(iter((current or {}).values()), None), int) or f.key == "retention_presets":
                if not re.fullmatch(r"[0-9]{1,6}", rest):
                    raise ValueError(f"{name}: a whole number of days")
                out[name] = int(rest)
            else:
                out[name] = rest
        return out
    if f.kind == "list":
        return tuple(x.strip() for x in v)
    if f.kind == "number":
        if isinstance(v, float) and v.is_integer():
            v = int(v)
        if not isinstance(v, int):
            raise ValueError("a whole number")
    if f.kind == "text":
        return v.strip()
    return v


def field_values(s: Settings, lists: dict[str, Any] | None = None) -> dict[str, Any]:
    """Every field's value now, as the form shows it. lists: the kept directory, for the choices made from it."""
    return {k: to_value(f, _current(s, f)) for k, (_, f) in _all_fields(s, lists).items()}


def _seen(s: Settings) -> dict[str, Any]:
    """What base fingerprints: every value, the groups' roles as one (so a group read since does not count)."""
    return {**field_values(s), "group_roles": dict(s.group_roles)}


def _check(described: dict[str, Any], v: Any) -> str | None:
    """A value against its field's kind (contract section 5): None when it fits, else plain words."""
    kind = described["kind"]
    if kind == "toggle":
        return None if isinstance(v, bool) else "pick on or off"
    if kind == "number":
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            return "give a number"
        if "min" in described and v < described["min"]:
            return f"give at least {described['min']}"
        if "max" in described and v > described["max"]:
            return f"give at most {described['max']}"
        return None
    allowed = {c["value"] for c in described.get("choices", [])}
    if kind == "choice":
        return None if isinstance(v, str) and (v == "" or v in allowed) else "pick one of the choices"
    if kind == "list":
        if not isinstance(v, list) or len(v) > MAX_LIST_ITEMS:
            return f"give a list of at most {MAX_LIST_ITEMS}"
        for item in v:
            if not isinstance(item, str) or not item.strip() or len(item) > ITEM_MAX \
                    or any(ord(c) < 32 or 0xD800 <= ord(c) < 0xE000 for c in item):
                return f"give each item as plain words, at most {ITEM_MAX} characters"
            if allowed and item not in allowed:
                return f"{item} is not one of the choices; pick from the list"
        return None if len(set(v)) == len(v) else "give each item once"
    if not isinstance(v, str) or any((ord(c) < 32 and c not in "\n\t") or 0xD800 <= ord(c) < 0xE000 for c in v):
        return "give plain words"
    return None if len(v) <= described.get("max_length", TEXT_MAX) else f"shorten it to at most {described.get('max_length', TEXT_MAX)} characters"


# ------------------------------------------------------------ reading

def _waiting(state: Any) -> dict[str, Any]:
    """The changes waiting for a yes. An entry of the wrong shape (not a table with a value of the setting's kind,
    as a damaged or hand-edited file can hold) is left out, so it can neither be shown nor said yes to."""
    doc = state._read(WAITING_FILE)
    if not isinstance(doc, dict):
        return {}
    out = {}
    for k, w in doc.items():
        if not isinstance(w, dict) or "value" not in w or k not in CONSOLE_KEYS:
            continue
        try:
            coerce(Settings, {k: w["value"]})
        except SettingsError:
            continue
        out[k] = w
    return out


def _saved_values(s: Settings) -> dict[str, Any]:
    """The values kept from the console, before a save adds to them. A kept file that can no longer be read, or
    holds a value of the wrong kind, is refused in plain words rather than written over or kept as it is."""
    try:
        kept: list[bytes] = []
        saved = read_console_file(s.state_dir, seen=kept.append)
        if kept and is_blank(kept[0]):      # the tool never writes it empty: what was saved in it is lost, not gone
            raise SettingsError(f"settings file is empty: {console_path(s.state_dir)}")
        coerce(Settings, saved)
    except SettingsError as e:
        raise HttpError(409, f"The settings kept from the console cannot be read ({e}). Nothing was saved: "
                             f"put the file right or remove it, then save again.") from e
    return saved


def _shown(f: Field, v: Any) -> str:
    v = to_value(f, v)
    if isinstance(v, bool):
        return "on" if v else "off"
    if isinstance(v, list):
        return ", ".join(v) if v else "none"
    if f.extra.get("unit") and v not in ("", None):
        return f"{v} {f.extra['unit']}"
    return str(v) if v not in ("", None) else "empty"


def _base(values: dict[str, Any], waiting: dict[str, Any]) -> str:
    raw = json.dumps({"v": values, "w": {k: w.get("value") for k, w in waiting.items()}}, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def settings_doc(s: Settings, state: Any, *, sample: bool = False, directory: dict[str, Any] | None = None,
                 timer_dir: Path | None = None,
                 roles: dict[str, Any] | None = None, sign_in: dict[str, Any] | None = None,
                 damage: str = "") -> dict[str, Any]:
    """GET /v1/settings."""
    lists = {"groups": (directory or {}).get("groups") or {}, "roles": roles}
    values = field_values(s, lists)
    fields = _all_fields(s, lists)
    waiting = {k: w for k, w in _waiting(state).items() if k in fields}
    lines = {k: f"Waiting for your yes in Needs you: {_shown(fields[k][1], w['value'])}." for k, w in waiting.items()}
    counts = groups_count(s, directory, roles) if OFFERED.END_USER_SERVICES else None
    return {"values": values, "base": _base(_seen(s), waiting), "waiting": lines, **({"groups": counts} if counts else {}),
            "sections": schema(s, lists)["sections"],       # with every group and role, as only an admin gets this answer
            "status": status_lines(s, state, sample=sample, directory=directory,
                                   timer_dir=timer_dir, roles=roles, sign_in=sign_in, damage=damage)}


def groups_count(s: Settings, directory: dict[str, Any] | None, roles: dict[str, Any] | None) -> dict[str, int] | None:
    """How many of Identity Center's groups have a sign-in role, for the console's End user services (its docs/console-plugins.md section 5).
    None where the Groups line cannot say it either (group grants or the Owner list off, roles not read, no groups yet): the
    console then goes by that line, so a count never says "all" where the line does not."""
    groups = (directory or {}).get("groups") or {}
    if not groups or not s.group_grants or s.owner_directory != "identity-center" or (roles and roles.get("error")):
        return None
    return {"matched": sum(slug in s.group_roles for slug in groups), "total": len(groups)}


def groups_line(s: Settings, directory: dict[str, Any] | None, roles: dict[str, Any] | None) -> dict[str, Any] | None:
    """The Groups status line (group_grants on): which groups have a sign-in role, and why the others cannot be
    picked in Add access."""
    if not s.group_grants:
        return None
    if s.owner_directory != "identity-center":
        return {"label": "Groups", "tone": "attention",
                "line": "No group can be picked in Add access, because the Owner list from Identity Center is off. Turn"
                        " it on under Owner list."}
    if roles and roles.get("error"):
        return {"label": "Groups", "tone": "attention",
                "line": "The account's roles could not be read the last time; groups keep the roles already "
                        f"picked. {roles.get('why') or TR.UNKNOWN}",
                "details": ("Usually the tool's role is missing a permission, ListRolesAndUsers (iam:ListRoles). See the"
                            " role line.")}
    groups = (directory or {}).get("groups") or {}
    missing = [n for slug, n in groups.items() if slug not in s.group_roles]
    if not groups:
        return {"label": "Groups", "tone": "idle", "line": "No groups in the Owner list yet."}
    if not missing:
        return {"label": "Groups", "tone": "ok",
                "line": f"Every group ({len(groups)}) has its sign-in role, so each can be picked in Add access."}
    shown = and_words(missing, most=5, commas_only=True)
    return {"label": "Groups", "tone": "idle",
            "line": f"{len(groups) - len(missing)} of {len(groups)} groups have a sign-in role. Without one a group "
                    f"cannot be picked in Add access: {shown}.",
            "details": "Pick each group's role under Groups. The bucket's rules (its policy) name that role, so AWS "
                       "knows who is in the group."}


def status_lines(s: Settings, state: Any, *, sample: bool = False, directory: dict[str, Any] | None = None,
                 timer_dir: Path | None = None,
                 roles: dict[str, Any] | None = None, sign_in: dict[str, Any] | None = None,
                 damage: str = "") -> list[dict[str, Any]]:
    """The lines on top of the page, at most eight: the role, the sign-in, the Owner list, groups, tags, regions, the nightly
    check and where changes are kept. Read from what is kept here; AWS is not asked. damage: why a settings file was not used."""
    out = [role_line(state._read(ROLE_CHECK_FILE), sample)]
    if damage:      # said when the service started; a restart looks at the file again
        out.insert(0, {"label": "Settings file", "tone": "attention",
                       "line": "A settings file could not be used when the service started, so its last good copy counts. "
                               "Put the file right, then restart the service.",
                       "details": damage})
    signed = sign_in_line(sign_in)
    if signed:
        out.append(signed)
    if s.owner_directory == "identity-center":
        d = directory or {}
        people, groups = len(d.get("people") or {}), len(d.get("groups") or {})
        if d.get("error") and d.get("none") is True:
            out.append({"label": "Owner list", "tone": "attention", "line": NO_DIRECTORY,
                        "details": f"Tidewater looked in {s.identity_center_region or s.regions[0]}. If Identity Center is in "
                                   "another AWS region, enter that region in the setting identity_center_region. If "
                                   "you have no Identity Center, switch off “Owner list from Identity Center”."})
        elif d.get("error"):
            out.append({"label": "Owner list", "tone": "attention",
                        "line": f"Identity Center, AWS's sign-in service for people, did not answer the last time. You still see the last list: "
                                f"{plural(people, 'person', 'people')} and {plural(groups, 'group', 'groups')}. {d.get('why') or TR.UNKNOWN}",
                        "details": "Usually the role lacks ReadOwnerDirectory or the directory key: see the role line."})
        elif d:
            out.append({"label": "Owner list", "tone": "ok",
                        "line": f"{plural(people, 'person', 'people')} and {plural(groups, 'group', 'groups')} from "
                                f"Identity Center, read {when_text(d.get('at'))}."})
        else:
            out.append({"label": "Owner list", "tone": "idle", "line": "Not read from Identity Center yet. It is read when someone "
                                                                       "next opens New bucket."})
    groups = groups_line(s, directory, roles)
    if groups:
        out.append(groups)
    out.append({"label": "Tags", "tone": "ok", "line": "Tags and environments are in Settings, Tags."})
    missing = [r for r in dict.fromkeys(s.regions) if r != ANY_REGION and r not in s.access_log_buckets]
    if missing and OFFERED.offered(s, "access-logs"):     # its words end in a setup step: not where that is not offered
        out.append({"label": "Regions", "tone": "attention",
                    "line": f"There is no log bucket in the settings for {', '.join(missing)}. To make one, run tw-s3 "
                            "setup --log-buckets. It first shows what it would do."})
    timer = timer_line(s, timer_dir)
    if timer:
        out.append(timer)
    if not sample:
        out.append({"label": "Where saved", "tone": "idle",
                    "line": "The tool keeps the changes you make here and uses them before its settings file. TW_S3_* "
                            "variables on the tool's computer come before both.",
                    "details": str(console_path(s.state_dir)).replace(str(Path.home()), "~", 1)})
    return out[:8]


def _ago(seconds: float) -> str:
    """12 seconds, 1 minute, 5 minutes, 2 hours 5 minutes, 3 days 4 hours."""
    s = max(0, int(seconds))
    if s < 60:
        return plural(s, "second", "seconds")
    m = s // 60
    if m < 60:
        return plural(m, "minute", "minutes")
    h, m = divmod(m, 60)
    if h < 48:
        return plural(h, "hour", "hours") + (f" {plural(m, 'minute', 'minutes')}" if m else "")
    d, h = divmod(h, 24)
    return plural(d, "day", "days") + (f" {plural(h, 'hour', 'hours')}" if h else "")


def sign_in_line(info: dict[str, Any] | None, now: datetime | None = None) -> dict[str, Any] | None:
    """The Sign-in status line: how old the service's AWS session is (AwsAccess.sign_in_status()), so a
    sign-in that stopped renewing shows here before pages fail. None in sample mode and with stand-ins."""
    if not isinstance(info, dict) or info.get("kind") not in ("role", "own"):
        return None
    now = now or datetime.now(timezone.utc)
    label, kind = "Sign-in", info["kind"]
    started, keys_at, until = info.get("started"), info.get("keys_at"), info.get("until")
    what = "The tool's keys for AWS" if kind == "role" else "The service's own sign-in"
    if info.get("failed_at") is not None:
        line = f"Renewing the sign-in failed {_ago((now - info['failed_at']).total_seconds())} ago: {info.get('error')}"
        if keys_at is not None and until is not None and until > now:
            line += f" The keys got {_ago((now - keys_at).total_seconds())} ago still work until {clock_text(until)}."
        return {"label": label, "tone": "broken", "line": line,
                "details": ("The tool tries again each time it asks AWS for something. Once this computer's sign-in "
                            "works again, you do not need to restart.")}
    if keys_at is None:
        return {"label": label, "tone": "idle",
                "line": "The tool has not signed in to AWS since it started. It does so when a page first needs AWS."}
    age = _ago((now - keys_at).total_seconds())
    since = (f" Renewed {plural(info.get('renewals') or 0, 'time', 'times')} since the first sign-in "
             f"{_ago((now - started).total_seconds())} ago, with no restart." if started is not None else "")
    if kind == "role":
        if until is not None and until <= now:
            return {"label": label, "tone": "attention",
                    "line": f"{what} are {age} old and ran out at {clock_text(until)}. It gets new ones the next time "
                            f"it reads from AWS.{since}"}
        good = f", good until {clock_text(until)}" if until is not None else ""
        return {"label": label, "tone": "ok",
                "line": f"{what} are {age} old{good}. New ones come by themselves, through this computer's own sign-in.{since}",
                "details": "The age is how long ago the tool got its keys from AWS. It gets new ones about every hour, "
                           "before the old ones run out. So the age stays under an hour while this computer's own "
                           "sign-in works."}
    return {"label": label, "tone": "ok",
            "line": f"{what} was read again {age} ago. If you renew it on this computer, the tool uses the new one "
                    f"within about a minute of its next read from AWS.{since}",
            "details": "That is how long ago the tool read its keys from the AWS files on this computer."}


def role_line(check: dict[str, Any] | None, sample: bool = False) -> dict[str, Any]:
    """The tool's role against what this version needs, from the last setup preview (status, not an action)."""
    label = "Tool's role"
    if not isinstance(check, dict):
        return {"label": label, "tone": "idle",
                "line": "Not checked yet. To compare the tool's role in AWS with what this version needs, run tw-s3 "
                        "setup. It only looks and changes nothing."}
    adds, drops = list(check.get("adds") or []), list(check.get("drops") or [])
    others = [str(o) for o in check.get("others") or []] if isinstance(check.get("others"), list) else []
    if check.get("unsure"):
        return {"label": label, "tone": "attention",
                "line": f"Setup could not tell whether the setup file made this role, so it changed nothing in it "
                        f"(setup preview, {when_text(check.get('at'))}). Run tw-s3 setup to see why and what to do.",
                **({"details": "\n".join(f"also has {o}" for o in others)} if others else {})}
    when = f" (setup preview, {when_text(check.get('at'))})"
    extra = (f" It also has {len(others)} other set{'s' if len(others) != 1 else ''} of permissions (polic{'ies' if len(others) != 1 else 'y'}) "
             f"added by hand. Setup leaves {'them' if len(others) != 1 else 'it'} alone." if others else "")
    extra_details = [f"also has {o}" for o in others]
    if not check.get("exists", True):
        return {"label": label, "tone": "broken", "line": "The role is not there yet: tw-s3 setup makes it" + when + "."}
    if not adds and not drops:
        if others:
            return {"label": label, "tone": "attention", "line": "The role has what this version needs" + when + "."
                    + extra, "details": "\n".join(extra_details)}
        return {"label": label, "tone": "ok", "line": "The role has what this version needs" + when + "."}
    parts = []
    if adds:
        parts.append(f"add {len(adds)} permission{'s' if len(adds) != 1 else ''}")
    if drops:
        parts.append(f"take away {len(drops)} added by hand")
    details = "\n".join([*(f"adds {a}" for a in adds), *(f"takes away {d}" for d in drops), *extra_details])
    return {"label": label, "tone": "attention",
            "line": "The tool's role in AWS is not up to date. Setup would " + " and ".join(parts) + when + "." + extra,
            "details": details}


def timer_line(s: Settings, folder: Path | None) -> dict[str, Any] | None:
    """When the nightly check's systemd timer on this machine runs at another time than check_time."""
    if folder is None:
        return None
    p = folder / f"{s.plugin_id}-check.timer"
    try:
        text = p.read_text(encoding="utf-8")
    except OSError:
        # No timer file on this machine (a container, cron): no line about it.
        return None
    m = re.search(r"OnCalendar=\S*\s*([0-9]{2}:[0-9]{2})", text)
    if not m or m.group(1) == s.check_time:
        return None
    return {"label": "Nightly check", "tone": "attention",
            "line": f"The timer on this computer still starts the check at {m.group(1)}, not {s.check_time}. To move it, "
                    "run tw-s3 schedule --dir again."}


# ------------------------------------------------------------ saving

def _held(state: Any):
    """The state folder's lock (state.State.locked) while the console file and the Needs you items are read,
    changed and written back: two saves or answers at once (two tabs, the service's threads) keep both.
    A stand-in state without a lock is used as it is."""
    hold = getattr(state, "locked", None)
    return hold() if callable(hold) else contextlib.nullcontext()


def save(s: Settings, state: Any, body: Any, person: Person, environ: dict[str, str] | None = None,
         lists: dict[str, Any] | None = None) -> tuple[Settings, str]:
    """PUT /v1/settings: one section's values -> (the settings now in effect, a message). Raises PlanRefused (422,
    problems per field) or HttpError (409 when someone else saved since base)."""
    with _held(state):
        return _save(s, state, body, person, environ, lists)


def _save(s: Settings, state: Any, body: Any, person: Person, environ: dict[str, str] | None,
          lists: dict[str, Any] | None) -> tuple[Settings, str]:
    if not isinstance(body, dict) or set(body) - {"section", "values", "base"}:
        raise HttpError(422, "Send a section and its values.")
    sec = next((x for x in sections(s, lists) if x.key == body.get("section")), None)
    if sec is None:
        raise HttpError(422, "No such settings section; reload Settings > S3.")
    values = body.get("values")
    if not isinstance(values, dict) or not values:
        raise HttpError(422, "Send the section's values.")
    fields = {f.key: f for f in sec.fields}
    waiting = _waiting(state)
    if body.get("base") is not None and body["base"] != _base(_seen(s), {k: w for k, w in waiting.items()
                                                                         if k in _all_fields(s)}):
        raise HttpError(409, "Someone else saved these settings since you opened them. Look again and redo your change.")
    problems: dict[str, str] = {}
    locked = env_keys(environ)
    new: dict[str, Any] = {}
    for k, v in values.items():
        f = fields.get(k)
        if f is None:
            problems[k] = "not a setting of this section; reload Settings > S3 and save again"
            continue
        why = _check(f.describe(s), v)
        if why:
            problems[k] = why
            continue
        try:
            setting = from_value(f, v, _current(s, f))
        except ValueError as e:
            problems[k] = str(e)
            continue
        if setting == _current(s, f):
            continue
        name = "group_roles" if f.codec == "group_role" else k
        if name in locked:
            problems[k] = f"set on the tool's machine by TW_S3_{name.upper()}; change it there"
            continue
        new[k] = setting
    if problems:
        raise PlanRefused(problems)
    # A group's role goes into group_roles (one setting for every group).
    roles = dict(s.group_roles)
    for k in [k for k in new if fields[k].codec == "group_role"]:
        ref, role = fields[k].ref, new.pop(k)
        if role:
            roles[ref] = role
        else:
            roles.pop(ref, None)
    if roles != s.group_roles:
        new["group_roles"] = roles
        fields = {**fields, "group_roles": Field("group_roles", "Groups", "list")}
    try:
        after = from_dict({k: _plain(v) for k, v in new.items()}, s)
    except SettingsError as e:
        if "group_roles" in str(e):
            # The group the message names last (the one just given a role another group has).
            named = [k for k, f in fields.items() if f.codec == "group_role" and k in values and
                     re.search(rf"\b{re.escape(f.ref)}\b", str(e))]
            raise PlanRefused({(named or list(values))[-1]: str(e).replace("group_roles: ", "")}) from e
        key = _blame(str(e), list(new) or list(values))
        raise PlanRefused({key: str(e).replace(key, fields[key].label.lower() if key in fields else key)}) from e
    now_aws = {k: v for k, v in new.items() if fields[k].needs_aws}
    now_plain = {k: v for k, v in new.items() if not fields[k].needs_aws}
    # A needs_aws field sent back at its current value drops what was waiting for it.
    for k in fields:
        if k in values and k not in now_aws and fields[k].needs_aws:
            waiting.pop(k, None)
    who = getattr(person, "name", "") or getattr(person, "id", "")
    for k, v in now_aws.items():
        waiting[k] = {"value": _plain(v), "by": who, "at": _now(state)}
    # What waits for a yes first: when the folder takes no files, nothing is saved, not one half.
    before = _waiting(state)
    if waiting != before:
        state._write(WAITING_FILE, waiting)
    if now_plain:
        saved = {**_saved_values(s), **{k: _plain(v) for k, v in now_plain.items()}}
        try:
            write_console_file(s.state_dir, saved)
        except OSError:
            if waiting != before:
                with contextlib.suppress(OSError):
                    # The first error is raised just below; this only tries to put the waiting file back.
                    state._write(WAITING_FILE, before)
            raise
        s = from_dict({k: _plain(v) for k, v in now_plain.items()}, s)
    del after
    if now_aws:
        return s, "Saved. Nothing in AWS changes until you say yes in Needs you."
    return s, "Saved." if now_plain else "Nothing changed."


def set_here(key: str, environ: dict[str, str] | None = None) -> None:
    """PlanRefused when a variable on the tool's machine sets this setting, so that a saved value would not count."""
    if key in env_keys(environ):
        raise PlanRefused({key: f"set on the tool's machine by TW_S3_{key.upper()}; change it there"})


def keep_one(s: Settings, state: Any, key: str, value: Any) -> Settings:
    """Save one setting that a plan changes, not a settings page: the settings now in effect."""
    with _held(state):
        set_here(key)
        after = from_dict({key: value}, s)
        write_console_file(s.state_dir, {**_saved_values(s), key: value})
        return after


def _plain(v: Any) -> Any:
    if isinstance(v, tuple):
        return list(v)
    return v


def _blame(message: str, keys: list[str]) -> str:
    return next((k for k in keys if k in message), keys[0])


def _now(state: Any) -> str:
    from .state import iso
    return iso(state.clock())


# ------------------------------------------------------------ Needs you

def need_items(s: Settings, state: Any) -> list[tuple[str, dict[str, Any], Field]]:
    """The changes that wait for a yes: (the item's id, what is kept of it, its field). One whose field is gone is left out."""
    fields = _all_fields(s)
    return [(f"setting:{k}", w, fields[k][1]) for k, w in _waiting(state).items() if k in fields]


def need_docs(s: Settings, state: Any, P: Any) -> list[dict[str, Any]]:
    """The same changes as items on the Needs you page, each saying the value now and the new one. P: the kit's page builder."""
    out = []
    for item_id, w, f in need_items(s, state):
        old, new = _shown(f, getattr(s, f.key)), _shown(f, w["value"])
        out.append(KINDS.row(P.need(
            item_id, f"Use the new {f.label.lower()}?",
            f"Changed in Settings > S3{(' by ' + w['by']) if w.get('by') else ''}: {new} (now {old}). "
            + AWS_NOTES.get(f.key, ""),
            choices=[P.choice("yes", "Yes, use it", "Saves it. " + AWS_NOTES.get(f.key, "")),
                     P.choice("no", f"No, keep {old}"[:80], "Drops the change.")],
            own_words=False, snooze=False, undo="You can change it back in Settings > S3 at any time.",
            details=f"setting {f.key}: {getattr(s, f.key)!r} -> {w['value']!r}", kind=KINDS.SETTING), "Answer yes or no"))
    return out


def answer(s: Settings, state: Any, need_id: str, body: dict[str, Any]) -> tuple[Settings, dict[str, Any]]:
    """A yes or no to a waiting change: yes saves the setting, no drops the change. Neither changes anything in AWS. Returns the
    settings now in effect and what to tell the person."""
    with _held(state):
        return _answer(s, state, need_id, body)


def _answer(s: Settings, state: Any, need_id: str, body: dict[str, Any]) -> tuple[Settings, dict[str, Any]]:
    key = need_id.split(":", 1)[1]
    waiting = _waiting(state)
    fields = _all_fields(s)
    if key not in waiting or key not in fields:
        raise HttpError(404, "This question is gone. It may be answered already. Reload Needs you.")
    pick = body.get("choice")
    if pick == "no":
        waiting.pop(key)
        state._write(WAITING_FILE, waiting)
        return s, {"status": "dropped", "message": "Kept as it was."}
    if pick != "yes":
        raise PlanRefused({"choice": "pick yes or no"})
    value = waiting[key]["value"]
    try:
        after = from_dict({key: value}, s)
    except SettingsError as e:
        raise PlanRefused({"choice": f"it no longer fits the other settings: {e}"}) from e
    write_console_file(s.state_dir, {**_saved_values(s), key: value})
    waiting.pop(key)
    try:
        state._write(WAITING_FILE, waiting)
    except OSError as e:        # the setting is saved and counts from now on; only the item stays
        return after, {"status": "done", "message": f"Saved, but this item stays listed, as {KEEP.why(e)} on the tool's machine. "
                                                    "Once that is put right, answer it once more. " + AWS_NOTES.get(key, "")}
    return after, {"status": "done", "message": "Saved. " + AWS_NOTES.get(key, "")}


# ------------------------------------------------------------ the role check (tw-s3 setup)

def save_role_check(state: Any, role: str, exists: bool, adds: list[str], drops: list[str],
                    others: list[str] | tuple[str, ...] = (), unsure: bool = False) -> None:
    """Kept by tw-s3 setup (dry run or apply), read by the settings page's role line. others: policies on the role
    besides setup's own (added by hand), which setup leaves as they are. unsure: setup could not tell whose role it is."""
    state._write(ROLE_CHECK_FILE, {"at": _now(state), "role": role, "exists": exists,
                                   "adds": sorted(adds), "drops": sorted(drops),
                                   **({"others": list(others)} if others else {}),
                                   **({"unsure": True} if unsure else {})})
