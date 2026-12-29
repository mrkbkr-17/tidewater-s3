"""The tool behind `tw-s3 serve`: what the /v1/ service answers (console plug-in contract v1).

The kit's serve module does the HTTP, the JSON and the person check; this module supplies the
answers: the manifest, the Now box line, Needs you items, the agent row, pages and forms as data,
and plan and apply. It has no page of its own: a console draws the pages with its own parts.

Plan and apply are the same functions as the command line's. /v1/plan returns the sealed plan;
/v1/apply makes only a plan this service showed (kept in previewed.json for 7 days) and that comes back exactly as
it was made (its checksum), after the
person's confirm (and, for a delete, the bucket name typed back). What a console does between
the two is up to the console.

Pages and the Now box read the last check (state.py), kept fresh by the nightly check and by
every apply made through the service; a bucket's own page reads that bucket live.
"""

from __future__ import annotations

import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext, suppress
from http.server import ThreadingHTTPServer
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterator, NoReturn
from urllib.parse import parse_qs, quote, urlsplit

from tidewater_toolkit import needs as TELL
from tidewater_toolkit import pages as P
from tidewater_toolkit import serve, strict_json
from tidewater_toolkit.cli import NoAws
from tidewater_toolkit.dates import read_kept
from tidewater_toolkit.measure import and_words
from tidewater_toolkit.serve import HttpError, NotFound, Person

from .express_name import is_express
from .redact import clean, diagnostic
from . import alive as ALIVE
from . import file_buttons as BUTTONS
from . import mark as MARK
from . import versions_card as VCARD
from . import express
from . import undo as UNDO
from . import name_free as NAME_FREE
from . import acl as ACL
from . import page_words as PW
from . import answer_words as ANSWER
from . import shown as NAMES
from . import plan_words as WORDS
from . import __version__
from .backups import CHOICES as BACKUP_CHOICES, describe_backup, find as find_backup, plan_backup
from .cors import CHOICES as CORS_CHOICES, RISKS_END, cors_risks, cors_rules, cors_warning, describe_cors, plan_cors
from . import tables as TABLES
from . import network as NET
from . import nightly as NIGHTLY
from .tiering import (INVENTORY_CHOICES, TIERING_CHOICES, VERSIONS as INVENTORY_VERSIONS, describe_inventory,
                      describe_tiering, inventory_configs, plan_inventory, plan_tiering, tiering_configs,
                      tiering_details)
from .replication import (STORAGE_CLASSES as REPLICATION_CLASSES, describe_replication, plan_replication, replication,
                          replication_details)
from .event_words import describe_notifications, notification_details, target_states
from .events import EVENTS, notifications, plan_notify
from .grants import LEVEL_LINES, LEVEL_NAMES, LEVEL_OF, MODES, TYPED, grants, level_name, plan_access, with_grants
from .apply import apply_plan, needs_name
from .aws import AwsAccess
from .check import list_buckets, search_fields, signed_out, tag_facts
from . import stats as ST
from . import stopping as STOPPING
from . import history as HISTORY
from . import in_turn as TURN
from . import next_days as NEXT
from . import months as MONTHS
from . import overview as OV
from . import overview_d as OVD
from . import overview_needs as NEEDS
from . import malware as SCANS
from . import tabs_d as TABS
from . import tabs_needs as ROWS
from . import prices as PRICES
from .region_off import region_off, region_trouble
from . import reach as REACH
from . import access as ACCESS
from . import access_card as CARD
from . import policy_size as SIZE
from . import tips as TIPS
from . import offered as OFFERED
from . import page_refusals as REFUSED
from . import trouble as TR
from . import account_guard as GUARD
from .connect import page as SETUP_PAGE
from .connect import routes as CONNECT
from . import asked as ASKED
from .change import locate, plan_adopt, plan_change, plan_delete, plan_fix, plan_metrics, request_metrics_on
from .empty import plan_empty
from .lock import plan_lock
from . import lens as LENS
from . import access_points as AP
from . import point_words as WAY_IN
from . import exposure as EXPOSURE
from . import org as ORG
from . import forgotten as FORGOTTEN
from . import catalog_list as CATALOG
from . import not_in_use as UNUSED
from . import limits as LIMITS
from . import clean_up as CLEANUP
from . import metrics_card as METRICS
from . import owners as OWNERS
from . import directory as DIRECTORY
from . import who_list as WHO
from . import who_card as WHO_CARD
from . import who_read as WHO_READ
from . import who_words as WHO_WORDS
from . import grants as GRANTS
from . import grew as GREW
from . import broke as BROKE
from . import unmanaged as UNMANAGED
from . import choose as CHOOSE
from . import manage_list as MANAGE_LIST
from . import manage_many as MANY
from . import growth as GROWTH
from . import systemtags as SYSTEM
from . import tags as TAGS
from . import tag_list as TAG_LIST
from . import tags_in_use as IN_USE
from . import protection as PROTECTION
from . import aws_steps as STEPS
from . import mfa_delete as MFA
from . import console_settings as CS
from . import archive as ARCH
from . import encryption as ENC
from . import denies as DENY
from . import door as DOOR
from . import key_health as KEYS
from . import need_kinds as KINDS
from . import marked_files as MARKED
from . import search_words as SEARCH
from .malware import DENY as SCAN_DENY
from . import as_found as AS_FOUND
from . import stop_managing as STOP
from . import no_steps as NO_STEPS
from . import replication_health as COPIES
from . import batch_jobs as JOBS
from . import inventory_health as REPORTS
from . import public_why as WHY
from . import region_keys as RK
from . import who_pays as PAYS
from . import files as FILES
from . import dates as DATES
from . import how as HOW
from . import storage_card as STORAGE
from . import new_form as NEW
from . import new_words as NEW_WORDS
from . import table_form as TABLE_FORM
from . import point_form as POINT
from . import user_self_service as MINE
from . import view_only as VIEW_ONLY
from .change import bucket_tags, check_name
from .plan import Plan, PlanError
from .recipe import (SCOPES, TAG_DESCRIPTION, TAG_PROJECT, TAG_SCOPE, CODE_RE, name_pattern, new_code, region_short,
                     TAG_EMPTYING, TAG_FOLDERS, TAG_MANAGED_BY, TAG_OWNER, TAG_PURPOSE, TAG_RETENTION, TAG_SENSITIVITY,
                     BucketRequest, PlanRefused, bucket_name, build_plan, emptying, layout_folders, new_tag_problem, parse_retention,
                     request_from_tags, tags_for, is_normal_name)
from .settings import REGION_RE, ANY_REGION, NEVER_WORD, Settings, region_table
from .keep import StateFolderError, why as KEEP_WHY
from .state import (CLOCK_MOVED, CUT_SHORT, READING_FILE, STATS_FILE, UNCHECKED, UNTIL_NEXT_CHECK, State, all_as_recipe, as_checked, has_theirs, in_sync_words, is_ahead, iso, kept_seconds, one_look,
                    parse_iso, plural, problem_parts, own_settings, read_at)
from .verify import default_encryption, describe, difference_text, differences, error_code

REQUEST_TYPE = "s3_bucket"
# The last button of a plan page: every plan names its own, so the console's "Make these changes"
# is only its fallback. A thing being made says what is made, giving access says Give access, taking it away Remove
# access, and a plain edit says Save changes. A plan that deletes something, removes files or turns off a protection never
# says Save changes: it says what it does. A delete names the kind of thing, not the thing: the console's button does
# not wrap, and a 63-letter name is wider than a 320-pixel screen (the name is in the plan and in the box to type).
# Request metrics and Storage Lens keep their own "Turn on ..." words.
CONFIRM_LABELS = {"create": "Create bucket", "grant": "Give access", "revoke": "Remove access", "adopt": "Manage bucket",
                  "fix": "Repair", "delete": "Delete bucket", STOP.ACTION: "Stop managing"}
SAVE_CHANGES = "Save changes"
POINT_LABELS = {"add": "Create access point", "grant": "Give access", "revoke": "Remove access",
                "remove": "Delete access point"}
TABLE_LABELS = {"new": "Create table bucket", "delete": "Delete table bucket"}
EMPTY_LABEL, STOP_EMPTY_LABEL = "Empty bucket", "Stop emptying"
OLD_FILES_LABEL, OLD_VERSIONS_LABEL = "Save and delete old files", "Delete earlier versions"
FILE_REMOVAL_ON_LABEL, FILE_REMOVAL_SOONER_LABEL = "Turn on file removal", "Save and delete files sooner"
ANALYTICS_OFF_LABEL = "Turn off analytics"
# A protection turned off: the action, the answer in the plan's request that turns it off, the button.
OFF_LABELS = {"backup": ("schedule", "off", "Turn off backups"), "scan": ("choice", "off", "Turn off malware scanning"),
              "network": ("choice", "any", "Turn off network-only access")}
REPLICATION_OFF_LABEL = "Turn off replication"


def _sooner(new: Any, was: Any) -> bool:
    """A number of days that is new, or shorter than it was."""
    return isinstance(new, int) and not isinstance(new, bool) and (not isinstance(was, int) or new < was)


def _removes_sooner(plan: Plan) -> str:
    """The button of a plan whose lifecycle call has S3 remove files, or old versions, that it kept until now: a rule
    with an expiry that is new or shorter than the bucket had. "" for any other plan."""
    if not any(c.operation == "PutBucketLifecycleConfiguration" for c in plan.calls):
        return ""
    new, was = plan.expected.get("lifecycle"), (plan.before or {}).get("lifecycle")
    new, was = new if isinstance(new, dict) else {}, was if isinstance(was, dict) else {}
    rules = [(rule, was.get(name) if isinstance(was.get(name), dict) else {}) for name, rule in new.items()
             if isinstance(rule, dict)]
    if any(_sooner(rule.get("expire_days"), old.get("expire_days")) for rule, old in rules):
        return OLD_FILES_LABEL
    if any(_sooner(rule.get("old_version_days"), old.get("old_version_days")) for rule, old in rules):
        return OLD_VERSIONS_LABEL
    return ""


def _table_label(plan: Plan, do: str) -> str:
    if do == "namespace":
        return TABLE_FORM.add_label(plan.request.get("namespaces"))
    if do == "analytics" and plan.request.get("choice") == "off":
        return ANALYTICS_OFF_LABEL
    if do == "maintenance":
        new = plan.request.get("removal")
        was = ((plan.before or {}).get("bucket") or {}).get("removal")
        new, was = new if isinstance(new, dict) else {}, was if isinstance(was, dict) else {}
        if new.get("status") == "enabled" and was.get("status") != "enabled":
            return FILE_REMOVAL_ON_LABEL
        if new.get("status") == "enabled" and any(_sooner(new.get(k), was.get(k))
                                                  for k in ("unreferenced_days", "noncurrent_days")):
            return FILE_REMOVAL_SOONER_LABEL
    return TABLE_LABELS.get(do, SAVE_CHANGES)


def confirm_label(plan: Plan) -> str:
    """The words on the last button of this plan's page."""
    do = str(plan.request.get("do") or "")
    if plan.action == "access-point":
        return POINT_LABELS.get(do, SAVE_CHANGES)
    if plan.action == "tables":
        return _table_label(plan, do)
    if plan.action == "empty":
        return STOP_EMPTY_LABEL if plan.request.get("stop") else EMPTY_LABEL
    if plan.action in OFF_LABELS:
        key, off, label = OFF_LABELS[plan.action]
        return label if plan.request.get(key) == off else SAVE_CHANGES
    if plan.action == "replicate":
        return REPLICATION_OFF_LABEL if "replication" in plan.expected and plan.expected["replication"] is None else SAVE_CHANGES
    if plan.action == "adopt" and AS_FOUND.TAG in ((plan.before or {}).get("tags") or {}):
        return "Change settings"        # managed with only its tags until now: the plan for its settings
    return CONFIRM_LABELS.get(plan.action) or _removes_sooner(plan) or SAVE_CHANGES


OWNER_HELP = "Who is responsible for this data."
# Give access (the bucket's Access card and an access point): the levels by the names they have everywhere (Read,
# Write, Read/write, Admin), the same for every kind of grantee, and under the choice
# one line saying what the picked level allows (grants.LEVEL_LINES; the line follows the choice, level_field).
# The plan says how long a deleted file's old version is kept, from the bucket's own rules (grants.kept_words).
GIVE_TITLE = "Give access"
GIVE_READ = {"value": "read", "label": LEVEL_NAMES["read"]}
GIVE_WRITE = {"value": "write", "label": LEVEL_NAMES["write"]}
GIVE_READ_WRITE = {"value": "read-write", "label": LEVEL_NAMES["read-write"]}
GIVE_ADMIN = {"value": "admin", "label": LEVEL_NAMES["admin"]}
GIVE_LEVELS = (GIVE_READ, GIVE_WRITE, GIVE_READ_WRITE, GIVE_ADMIN)
GIVE_LINE = ("Choose who can use the files in this bucket and what they can do. The bucket stays private: only people "
             "and roles in this AWS account can get access.")


def level_field(choices: Any, help: str = "") -> dict[str, Any]:
    """The Access choice of both Give access forms. Its help is the picked level's own line: the field follows its
    own answer (the console's vary, as Bucket kind does), each entry keeping that answer. help: one fixed line
    instead (a read-only access point, which offers Read alone)."""
    field = P.field("level", "Access", "choice", required=True, default="read", choices=list(choices),
                    help=help or LEVEL_LINES["read"])
    if help:
        return field
    words = {"label": "Access", "placeholder": "", "required": True}
    return field | {"vary": {"field": "level", "values": {
        c["value"]: {**words, "default": c["value"], "help": LEVEL_LINES[c["value"]]} for c in choices}}}


READ_ONLY_POINT = "This access point is read only."
# Someone who picks Read expects Read: replacing is picked at the start, keeping both is a choice the person makes.
OTHER_LEVELS = ({"value": "replace", "label": "Replace it"}, {"value": "keep", "label": "Keep both"})


def other_levels_field() -> dict[str, Any]:
    """The question on every form that gives access: what happens to a level they already have on the same folder."""
    return P.field("other_levels", "If they already have access there", "choice", default="replace", choices=list(OTHER_LEVELS),
                   help="Another level on the same folder.")


def keeps_both(fields: dict[str, Any]) -> bool:
    """Whether Keep both was picked; left out (an API caller, an older page) is Replace it."""
    picked = _text(fields, "other_levels")
    if picked not in ("", "replace", "keep"):
        raise PlanRefused({"other_levels": "Pick Replace it or Keep both"})
    return picked == "keep"
WHO_HELP_LIST = ("Pick a person or a group, or choose Other… and type an Identity Center user name or the ARN of a role "
                 "in this account.")
WHO_HELP_ARN = "Type the ARN of a role or user in this account, like arn:aws:iam::111122223333:role/reports-app."
NOTIFY_LINE = ("Events can go to a queue (SQS), a topic (SNS), a function (Lambda) or a rule on the default event bus "
               "(EventBridge).")
KIND_LABEL = "Bucket kind"
GENERAL_KIND_HELP = ("Right for almost everything. Files are kept in several data centers, with versioning and "
                     "tiering.")
EXPRESS_KIND_HELP = ("For apps that read and write thousands of small files a second (S3 Express One Zone). Kept in "
                     "one data center only, costs more, and has no versioning or tiering.")
ZONE_HELP = "Only for a high-speed bucket"
ZONE_HELP_EXPRESS = "The zone ID of the data center closest to the app that uses the bucket"
STORAGE_LABEL = "Storage tiering"
STORAGE_LABELS = {"smart": "Intelligent-Tiering (recommended)", "standard": "Standard only"}
STORAGE_HELP = "You can change this later."
NO_EXPRESS_POINTS = ("Access points", "not read for a high-speed bucket", "Listing them needs a permission Tidewater does not have.")
EXPRESS_ENCRYPTION_HELP = ("This version cannot make a high-speed bucket with your own encryption key, so it gets "
                           "Standard encryption.")
STORAGE_HELP_EXPRESS = "A high-speed bucket keeps every file in one fast tier."
# The line under Environment on the New bucket form, one short sentence. The first is used while
# the naming pattern has {environment} (the default has); the second when it has not. "Suggested": a name the person
# types is kept as typed. Either way it is also kept in the Environment tag, and nothing else changes.
ENVIRONMENT_HELP = "Goes in the bucket's suggested name."
ENVIRONMENT_HELP_TAG_ONLY = "A label, kept in a tag."
# The bucket forms ask Encryption with two answers. The field's key is still "sensitivity" and
# its value a sensitivity from the settings, so the DataSensitivity tag, the KMS rule, the exposure check and
# network_default work as before; buckets tagged with another sensitivity are left as they are.
ENCRYPTION_LABEL = "Encryption"
STANDARD_ENCRYPTION, OWN_KEY = ENC.STANDARD, ENC.OWN_KEY
ENCRYPTION_HELP = "The bucket is never open to the internet, whichever you pick."
ENCRYPTION_HELP_ONE = "The bucket is never open to the internet."        # the settings leave one answer
ENCRYPTION_CHANGE_HELP = "You can move to your own key, not back."
# The settings allow one kind, and a change brings the bucket to it.
ENCRYPTION_ONE_HELP = "New files get the only encryption your settings allow."
# The recipe's refusal when a sensitivity needs its own key and the region has none, and the page's words for it.
NO_KEY_YET = re.compile(r"need their own encryption key in ([a-z0-9-]+), and none is set up there yet\. Pick a lower sensitivity")
NO_KEY_FOR_TABLES = re.compile(r"data needs a KMS key, and none is set for ([a-z0-9-]+) ")
OWN_KEY_NOT_SET_UP = ("Your own encryption key isn't set up in {region} yet, and this version cannot set it up from the "
                      "console. Pick Standard encryption for now.")
NEVER_PICKED = "public"     # the forms never save this word on their own: it reads as open to the internet


def standard_sensitivity(s: Settings) -> str | None:
    """What "Standard encryption" saves: default_sensitivity when that needs no key, else the first sensitivity
    that needs none (internal with the settings as shipped). None when every sensitivity needs a key."""
    free = [x for x in s.sensitivities if x not in s.kms_required]
    if s.default_sensitivity in free:
        return s.default_sensitivity
    return next((x for x in free if x != NEVER_PICKED), free[0] if free else None)


def own_key_sensitivity(s: Settings) -> str | None:
    """What "Your own encryption key" saves: default_sensitivity when that needs a key, else the first sensitivity
    that needs one (confidential with the settings as shipped, also with kms_everywhere). None when none does."""
    need = list(dict.fromkeys(x for x in (*s.kms_sensitivities, *s.kms_required) if x in s.kms_required))
    if s.default_sensitivity in need:
        return s.default_sensitivity
    return next((x for x in need if x != NEVER_PICKED), need[0] if need else None)


def encryption_choices(s: Settings) -> list[dict[str, str]]:
    """The answers the settings leave, Standard first: only the own key with kms_everywhere on."""
    return [{"value": v, "label": label} for v, label in ((standard_sensitivity(s), STANDARD_ENCRYPTION),
                                                         (own_key_sensitivity(s), OWN_KEY)) if v]


def encryption_default(s: Settings) -> str | None:
    """Standard is picked at the start, unless default_sensitivity names one that needs a key or there is no Standard."""
    own = own_key_sensitivity(s)
    return own if own and s.default_sensitivity == own else standard_sensitivity(s) or own


def encryption_help(s: Settings) -> str:
    """The line under Encryption on the two New forms, with the regions that have no key yet."""
    choices = encryption_choices(s)
    missing = [r for r in s.regions if r != ANY_REGION and r not in s.kms_keys] if own_key_sensitivity(s) else []
    return ((ENCRYPTION_HELP if len(choices) > 1 else ENCRYPTION_HELP_ONE)
            + (f" {OWN_KEY} is not set up yet in {', '.join(missing)}." if missing else ""))
# A bucket page's status when every setting is as the recipe says, yet something it leans on does not work.
KEY_STATUS, COPIES_STATUS = "Its KMS key needs a look", "Its replication needs a look"
REPORTS_STATUS = "Its inventory reports need a look"
# Home (the console's contract, section 4): the small tiles under the hero, and the timeline's shortest span.
HERO_TILES = ("Buckets", "Est. monthly cost", "Over size limit", "Possible saving")
# The console's Home draws the first two small figures only: what it costs and what could be saved go first.
CARD_ORDER = ("Est. monthly cost", "Possible saving", "Buckets")
TIMELINE_MIN_SECONDS = 60
BUCKET_HISTORY = 8          # a bucket page's history: its newest changes and the last check
CHECK_WORDS = ("Check:", "The check could not run")


# ------------------------------------------------------------------ only admins

# The console is for its admins alone. Its signed note says so (its docs/console-plugins.md): roles ["admin"], team true.
ADMIN = "admin"
ADMINS_ONLY = "S3 is only for admins of Tidewater."
UNKNOWN_ROLE = ("The console did not say in a way S3 knows that you are an admin, so S3 is closed to you. "
                "Update the console and S3 together, then sign in again.")


@dataclass(frozen=True)
class SignedPerson(Person):
    """Someone the console signed: role is "admin", or "" for somebody who only has End user services (S3Service._files_person).
    Every signed request is one of these; a plain Person is no console's: --open on this machine, the command line, the timers.
    short_name: the start of their AWS username, when the console knows it: for the names and
    the Owner that Tidewater suggests, never to decide what somebody may do."""
    role: str = ""
    short_name: str = ""


def signed_role(claims: dict[str, Any]) -> str:
    """"admin", or HttpError(403). Exactly that one role with "team" true; anything else is not an admin: none, two, another word, the
    viewer and editor of an older console, a console that sends no "team"."""
    roles = claims.get("roles")
    if roles is None or roles == []:
        raise HttpError(403, ADMINS_ONLY)
    if roles != [ADMIN] or claims.get("team") is not True:
        raise HttpError(403, UNKNOWN_ROLE)
    return ADMIN


def is_admin(person: Person | None) -> bool:
    """An admin the console signed, or this machine's own (no console), who may do all."""
    return not isinstance(person, SignedPerson) or person.role == ADMIN


def admins_only(person: Person | None) -> None:
    """HttpError(403) for anybody else. Asked at the service's door for every address under /v1/ but the open ones and End user
    services', and once more where something is changed or names are given."""
    if not is_admin(person):
        raise HttpError(403, ADMINS_ONLY)


GROUPS = "/v1/groups"
GROUP_PEOPLE = "/v1/group-people"

TIPS_NOTE = "Plan it shows a preview. Nothing changes until you confirm."
CLEANUP_NOTE = "Each bucket opens its own plan. Nothing changes from this card."
NO_POINTS = "No access points yet. Add one per team or folder."
NO_LIMIT = "the Set a size limit button sets one; nothing is ever blocked"


ACTIONS = ("create", "change", "adopt", "fix", "delete", "metrics", "grant", "revoke", "notify", "backup", "cors", "storage",
           "replicate", "tiering", "inventory", "empty", "limit", "lock", "lens", "access-point", "network", "scan", "tables",
           STOP.ACTION, CLEANUP.ACTION)
# An action that opens straight on its plan (no form) marks its plan body so: a refused plan then comes back as
# one plain sentence and no per-field problems. A console keeps such a card open and shows the sentence in it;
# per-field problems have no field to sit beside there, and a console closes the card to show them by a form's
# fields, so the reason was never seen.
ON_CARD = {"refusal": "plain"}
PARTIAL_TRAIL = "Check not complete: AWS's change history (CloudTrail) could not all be read"
STATUS_TEXT = {"ok": "As set up", "differs": TABS.DIFFERS, "missing": "Gone",
               "unreadable": "Its tags no longer say how it was set up",
               UNCHECKED: "Could not be read at the last check"}
STATUS_TONE = {"ok": "ok", "differs": "attention", "missing": "broken", "unreadable": "attention",
               UNCHECKED: "attention"}
# The chip of a Buckets row: In sync, or No longer matches your rules.
CHIP_TEXT = {**STATUS_TEXT, "ok": TABS.IN_SYNC}
# A status the tool does not know (a damaged or hand-edited kept check): one plain word, so the Status chip finds it.
STATUS_UNKNOWN = "Not known; the next check reads it again"
OLD_SHOWN = 8      # Clean-up plan: the buckets whose old versions cost the most, then one line for the rest
TIPS_SHOWN = 50     # Ways to save: the largest 50, then one line for the rest


def plan_request_schema() -> dict[str, Any]:
    """The JSON Schema of POST /v1/plan's body (also in the OpenAPI document)."""
    text = {"type": "string"}
    many = {"oneOf": [{"type": "array", "items": text}, text], "description": "a list, or text with one per line or comma"}
    days = {"oneOf": [{"type": "integer"}, text], "description": "whole days, or empty"}
    row = {"type": "object", "properties": {"key": text, "value": text}, "required": ["key"]}
    tag_rows = {"oneOf": [{"type": "array", "items": {"oneOf": [row, text]}},
                          {"type": "object", "additionalProperties": text}, text],
                "description": "tags of your own: rows of {key, value}, a {key: value} object, or key=value text, one "
                               "per line or comma; a bare word is a key with an empty value"}
    return {"type": "object", "properties": {
        "type": {"const": REQUEST_TYPE},
        "account": {"type": "string", "description": "Configured organization account label"},
        "action": {"enum": list(ACTIONS), "default": "create"},
        "savings_tip": {"enum": ["cold", "old-versions", "request-metrics"],
                        "description": "Preview a current Save money suggestion for this bucket"},
        "bucket": {"type": "string", "description": "the bucket, for every action but create"},
        "refusal": {"enum": ["plain"], "description": "plain: a refused plan is answered with one plain sentence and no "
                                                      "per-field problems (actions that open straight on their plan)"},
        "on": {"type": "boolean", "description": "metrics or lens: true turns it on, false off (also taken in fields)"},
        "fields": {"type": "object", "properties": {
            "event": {"enum": list(EVENTS)}, "target": text,
            "shape": {"enum": list(CORS_CHOICES)}, "origins": many,
            "destination": text, "account": text, "storage_class": {"enum": list(REPLICATION_CLASSES)},
            "deletes": {"enum": ["no", "yes"]}, "existing": {"enum": ["no", "yes"]},
            "choice": {"enum": list(dict.fromkeys((*TIERING_CHOICES, *NET.CHOICES))),
                       "description": "tiering, scan, table maintenance: on or off; network: only or any"},
            "archive_days": days, "deep_days": days,
            "frequency": {"enum": list(INVENTORY_CHOICES)}, "versions": {"enum": list(INVENTORY_VERSIONS)},
            "stop": {"enum": ["no", "yes"], "description": "empty: yes stops emptying"},
            "clean": {"enum": ["old", "uploads", "idle", "empty", "move", "rule"], "description": "clean-up: which thing"},
            "pick": {"enum": ["default", "longer", "move", "empty", "delete", "keep", "stop", "show"],
                     "description": "clean-up: the answer; it becomes a storage, empty, delete or change plan"},
            "limit_gb": {"oneOf": [{"type": "integer"}, text], "description": "limit: whole GB, or off"},
            "owner": text, "purpose": text, "environment": text, "sensitivity": text,
            "retention": {"oneOf": [{"type": "integer"}, text], "description": "never, days, or a preset name"},
            "region": text, "layout": text, "folders": many, "transitions": many,
            "storage": {**text, "description": "create or storage: smart, a transition preset, standard, custom "
                                               "(then custom), or keep (storage only)"},
            "custom": {**text, "description": "CLASS:DAYS[+CLASS:DAYS...]"},
            "old_version_days": days, "upload_days": days, "add_folders": many, "remove_folders": many,
            "principal": {**text, "description": "grant/revoke: a role or user ARN, an account number, or user:NAME "
                                                 "(an Identity Center user of this account)"},
            "mode": {"enum": [*MODES, CHOOSE.ONLY_TAGS, CHOOSE.SETTINGS_TOO],
                     "description": "grant or revoke: what the access allows; adopt, from the form: tags (only its tags) or settings (its settings too)"},
            "folder": text,
            "do": {"enum": list(dict.fromkeys((*AP.DOS, *TABLES.DOS))),
                   "description": "access-point: add, remove, grant or revoke (on a point); tables: new, namespace, "
                                  "maintenance, analytics or delete"},
            "namespaces": {**many, "description": "tables new or namespace: namespaces, like sales"},
            "unreferenced_days": {**days, "description": "tables: days before unreferenced files are marked noncurrent"},
            "noncurrent_days": {**days, "description": "tables: days before noncurrent files are deleted"},
            "file_removal": {"enum": ["on", "off"], "description": "tables new: unreferenced file removal"},
            "analytics": {"enum": ["no", "yes"], "description": "tables new: also turn on the analytics integration (from the form with several "
                                                                "regions: analytics-REGION, one for each)"},
            "name": {**text, "description": "create: your own bucket name; tables new: the table bucket's name"},
            "point": {**text, "description": "access-point: a short name (add) or the point's full name"},
            "vpc": {**text, "description": "access-point add: only requests from this VPC"},
            "who": {**text, "description": "grant from the Access card: user/ID or group/SLUG from the list, an "
                                           "Identity Center user name, or a role ARN in this account"},
            "level": {"enum": ["read", "write", "read-write", "admin", "r", "w", "rw"],
                      "description": "grant from the Access card (read, write, read-write, admin) or on an access "
                                     "point (read, write, read-write); r, w and rw are saved words, sent by Remove"},
            "other_levels": {"enum": ["replace", "keep"],
                             "description": "grant: what happens to access they already have on the same folder at another "
                                            "level (replace when left out)"},
            "tags": tag_rows, "own_tags": {**tag_rows, "description": "change: the bucket's own tags afterwards "
                                           "(rows left out are removed); shapes as tags"},
            "remove_tags": many,
            "kind": {"enum": ["general", "express", *NET.KINDS],
                     "description": "create: general or express; network: vpce (VPC endpoints) or vpc"},
            "ids": {**many, "description": "network only: VPC endpoint or VPC ids"},
            "schedule": {"enum": list(BACKUP_CHOICES), "description": "backup: how often, or off"},
            "days": {**days, "description": "backup: days each backup is kept (default 35)"},
            "scope": {"enum": list(SCOPES), "description": "create: a project's bucket or a personal one"},
            "project": {**text, "description": "create: the project (scope project) or the short name (personal); "
                                               "without scope, with personal: the New bucket form's Project answer"},
            "personal": {**text, "description": "create, from the form: which answer of project means a personal bucket"},
            "description": {**text, "description": "create or change: what the bucket holds, in a few words"},
            "code": {**text, "description": "create: the short code the form suggested for the name"},
            "bucket": {**text, "description": "the bucket, when not given at the top of the body"},
            "only_tags": {"description": "adopt: yes changes only its tags and leaves every setting as it was found",
                          "oneOf": [{"type": "boolean"}, text]},
            "on": {"type": "boolean", "description": "metrics or lens: true turns it on, false off"},
            "zone": {**text, "description": "Availability Zone ID required for Express"},
            "versioning": {"enum": ["on"], "description": "Always on for general buckets, unavailable for Express"},
            "object_lock": {"enum": ["off", "governance", "compliance"], "description": "create (new bucket), or lock (turn it on for an existing bucket; never off again)"},
            "lock_days": {"oneOf": [{"type": "integer"}, text], "description": "default: the retention"},
            "protection_locked": {"type": "boolean", "description": "create, from the form: true while its Data protection box "
                                  "is locked (no object lock, whatever object_lock and lock_days say); false or left out: they are read"}}}}}


# The pages and forms this service answers, as the OpenAPI document lists them (tests/test_openapi_drift.py checks
# them against page() and form() and every link the sample console shows).
PAGE_KEYS = ("overview", "buckets", "accounts", "regions", "tables", "tips", "cleanup", "request-metrics", "check",
             "clean-up", "clean-up-rule", "zone-id")
CHECK_PAGE = "check"        # the nightly check's own page: the console's agent page reads it (its figures, How it works, runs)
CHECK_RUNS = 30             # the latest checks listed on it
BUCKET_PAGE_PARTS = ("access", "who", "storage", "growth", "export", "files", "access-points", "mfa-delete")
FORM_KEYS = (REQUEST_TYPE, *(f"{REQUEST_TYPE}_{k}" for k in (
    "adopt", "change", "notify", "cors", "scan", "network", "access_point", "access_point_grant", "table_bucket", "table_namespace",
    "table_maintenance", "replicate", "tiering", "storage", "inventory", "lock", "limit", "backup", "access",
    "grant", "metrics", "clean_up")), "tags")


def _page_paths(page: dict[str, Any], form: dict[str, Any]) -> dict[str, Any]:
    """The /v1/pages/ addresses with more than one part and the query each page and form reads: the kit's
    /v1/pages/{key} takes one part only."""
    def q(name: str, what: str, enum: list[str] | None = None) -> dict[str, Any]:
        return {"name": name, "in": "query", "required": False, "description": what,
                "schema": {"type": "string", **({"enum": enum} if enum else {})}}

    def path(name: str, what: str, enum: tuple[str, ...] | None = None) -> dict[str, Any]:
        return {"name": name, "in": "path", "required": True, "description": what,
                "schema": {"type": "string", **({"enum": list(enum)} if enum else {})}}

    def get(base: dict[str, Any], summary: str, params: list[dict[str, Any]]) -> dict[str, Any]:
        return {"get": {**base, "summary": summary, "parameters": params}}

    account = q("account", "an organization account's label: the page of that account's bucket")
    after, words = q("after", "the next page of a long list starts after this"), q("q", "words to search for")
    parts, card, files = BUCKET_PAGE_PARTS, "files, ", [
        q("prefix", "files: the folder"), q("region", "files: the bucket's region"),
        q("versions", "files: the versions of the one file named in prefix, for a console that draws the files page", ["1"])]
    not_files, both = "files or ", "files and access points"
    if not OFFERED.END_USER_SERVICES:       # the files page belongs to it
        parts, card, files, not_files, both = tuple(p for p in parts if p != "files"), "", [], "", "access points"
    return {
        "/v1/pages/{key}": get(page, "A page as data: summary, list, detail or form", [
            path("key", "the page", PAGE_KEYS), after, {**words, "description": "tables, clean-up, clean-up-rule: words to search for"},
            q("show", "clean-up, clean-up-rule: which rows, by the page's own round buttons; off, none, own or same opens the "
                      "buckets of the card Rule to keep it clean instead, and grew-30 or grew-90, with a kind behind it "
                      "(grew-30-all, -new, -bigger, -files, -old, -uploads, -class, -unknown), those of the card Buckets that grew most"),
            q("page", "clean-up, clean-up-rule: the page of the list, from 1"),
            q("region", "zone-id: the region picked on the New bucket form"),
            q(CLEANUP.RULE_Q, "clean-up, clean-up-rule: words to search for in the rule's buckets"),
            q(CLEANUP.RULE_AT, "clean-up, clean-up-rule: the page of the rule's buckets, from 1"),
            q(GREW.Q, "clean-up, clean-up-rule: words to search for in the buckets that grew"),
            q(GREW.AT, "clean-up, clean-up-rule: the page of the buckets that grew, from 1"),
            q("again", "clean-up, clean-up-rule: report (on clean-up also 1) reads S3's daily report once more, at most once a minute; "
                       "sizes reads S3's daily numbers once more, at most once a minute; "
                       "rule (on clean-up-rule also 1) starts the packaged service's own check, at most "
                       "once a minute")]),
        "/v1/pages/overview/charts": get(page, "The Overview's charts over time", [
            q("range", "a range of days", [k for k, _ in OVD.CHART_RANGES]),
            q("from", "the first day, YYYY-MM-DD (with to)"), q("to", "the last day, YYYY-MM-DD (with from)")]),
        "/v1/pages/buckets/{bucket}": get(page, "One bucket's page", [path("bucket", "the bucket"), account]),
        "/v1/pages/buckets/{bucket}/{part}": get(page, "A card of one bucket: access, who has access, storage, why it "
                                                     f"grew, export, {card}access points or how to turn off MFA delete", [
            path("bucket", "the bucket"), path("part", "the card", parts),
            {**account, "description": f"an organization account's label (not {not_files}growth)"},
            q("days", "growth: over how many days", [str(n) for n in GROWTH.WINDOWS]),
            q("again", "who has access: Check again's mark, as the page's own link gives it (1 or 2)"),
            q("check", "MFA delete: Check it now was pressed; once it is off, the answer is the bucket's page", ["1"]),
            *files, {**after, "description": f"{both}: the next page"}, {**words, "description": f"{both}: words to search for"}]),
        CHOOSE.PAGE: get(page, "Which bucket?: the buckets S3 does not manage, to choose one", [
            {**words, "description": "part of a name or region"}, after]),
        CHOOSE.PAGE + "/{bucket}": get(page, "Why one of those buckets can't be managed, and what to do", [
            path("bucket", "the bucket"), q("again", "read that bucket again now", ["1"])]),
        "/v1/pages/buckets/{bucket}/access-points/{point}": get(page, "One access point of a bucket", [
            path("bucket", "the bucket"), path("point", "the access point's name"), account]),
        "/v1/pages/tables/{bucket}": get(page, "One table bucket's page", [
            path("bucket", "the table bucket"), q("region", "the table bucket's region")]),
        "/v1/forms/{key}": get(form, "A form as data", [
            path("key", "the form", FORM_KEYS), q("bucket", "the bucket the form is for"),
            q("account", "an organization account's label: the form for that account's bucket"),
            q("region", "table forms: the table bucket's region"), q("point", "access point grant: the point"),
            q("kind", "clean up: which thing of the bucket", list(CLEANUP.LABELS)),
            q("id", "tags: the bucket, as things of /v1/tags names it")]),
    }


def openapi_doc() -> dict[str, Any]:
    """The service's OpenAPI document: the toolkit's, with S3's own addresses and what each may answer."""
    doc = serve.openapi("Tidewater S3", __version__,
                        "Safe S3 buckets: plan, apply with read-back, nightly check. Console plug-in contract v1.",
                        plan_request_schema())
    # The contract's settings endpoints (section 5, "Settings"): the tool's own section under Settings.
    ok = {"description": "OK", "content": {"application/json": {"schema": {"type": "object"}}}}
    err = {"$ref": "#/components/responses/Error"} if "Error" in doc.get("components", {}).get("responses", {}) else ok
    body = {"type": "object", "required": ["section", "values"], "properties": {
        "section": {"type": "string"}, "values": {"type": "object"},
        "base": {"type": "string", "description": "the base GET answered; 409 when someone saved since"}}}
    paths = doc.setdefault("paths", {})
    pages = {k: v for k, v in paths["/v1/pages/{key}"]["get"].items() if k not in ("summary", "parameters")}
    forms = {k: v for k, v in paths["/v1/forms/{key}"]["get"].items() if k not in ("summary", "parameters")}
    paths.update(_page_paths(pages, forms))
    paths[SELF_SERVICE] = {"get": {
        "summary": "The buckets the signed-in person can use. Who they are comes only from the signed header: its fields username (the "
                   "Identity Center sign-in name), groups (their groups' IDs) and groups_complete, sent for this address only",
        "parameters": [{"name": "again", "in": "query", "required": False, "schema": {"type": "string", "enum": ["1"]}, "description":
                        "Refresh was pressed: read AWS again unless that was done in the last minute. While the answer has refreshing, "
                        "ask once more a few seconds later, without this"}],
        "responses": {"200": ok, "401": err, "403": err}}}
    paths[MY_ACCESS] = {"get": {**paths[SELF_SERVICE]["get"], "deprecated": True, "summary":
                                f"The earlier address of {SELF_SERVICE}, for a console from before the new name: the same answer, the same checks"}}
    paths["/v1/settings"] = {
        "get": {"summary": "The settings' values, waiting lines and status lines", "responses": {"200": ok, "401": err}},
        "put": {"summary": "Save one section (a setting that changes AWS waits for a yes in Needs you)",
                "requestBody": {"required": True, "content": {"application/json": {"schema": body}}},
                "responses": {"200": ok, "401": err, "409": err, "422": err}}}
    paths["/v1/unused"] = {"get": {
        "summary": "The buckets no one read, for the Costs tool: the console reads it and passes it on, never from a browser. "
                   "Only what is kept; AWS is not asked", "responses": {"200": ok, "401": err, "403": err}}}
    paths[GREW.PATH] = {"get": {
        "summary": "The buckets that cost more than some days ago and why, for the Costs tool: the console reads it and passes it "
                   "on, never from a browser. Only what is kept; AWS is not asked",
        "parameters": [{"name": "days", "in": "query", "required": False, "description": "over how many days, 30 to start with",
                        "schema": {"type": "string", "enum": [str(n) for n in GROWTH.WINDOWS]}}],
        "responses": {"200": ok, "401": err, "403": err, "405": err}}}
    paths[BROKE.PATH] = {"get": {
        "summary": "For the console's Weekly summary: what broke in the last 7 days, from when to when and why. Only what is kept; AWS "
                   "is not asked",
        "parameters": [{"name": "example", "in": "query", "required": False, "schema": {"type": "string", "enum": ["empty", "wrong"]},
                        "description": "sample mode only: a week in which nothing broke, or one with a failed sign-in"}],
        "responses": {"200": ok, "401": err, "403": err, "405": err, "409": err}}}
    paths["/v1/catalog"] = {"get": {
        "summary": "Every bucket S3 manages, for the Catalog tool, in parts: the console reads them and passes them on, never from "
                   "a browser. For the console and its admins only. Only what is kept; AWS is not asked",
        "parameters": [{"name": "after", "in": "query", "required": False, "schema": {"type": "string"},
                        "description": "next of the part before; 409 when S3 has a newer list since: start over"}],
        "responses": {"200": ok, "400": err, "401": err, "403": err, "409": err}}}
    paths[IN_USE.PATH] = {"get": {
        "summary": "The tags on the buckets S3 manages and how many buckets have each value, for the console's list of tags. Only what "
                   "is kept; AWS is not asked. read_at is null when AWS was never read. own_list: the tags of S3's own settings, as rows of that list",
        "responses": {"200": ok, "401": err, "403": err, "405": err}}}
    paths[UNMANAGED.PATH] = {"get": {
        "summary": "The buckets of the account S3 does not manage, for choosing one: a search in the last check's list, "
                   f"{UNMANAGED.FIRST} rows and then {UNMANAGED.MORE} more at a time. Only what is kept; AWS is not asked",
        "parameters": [
            {"name": "q", "in": "query", "required": False, "schema": {"type": "string"}, "description": "part of a name or region"},
            {"name": "after", "in": "query", "required": False, "schema": {"type": "string"}, "description": "next of the part before"}],
        "responses": {"200": ok, "401": err, "403": err, "405": err}}}
    paths.update(MANY.openapi_paths(ok, err))
    paths[GROUPS] = {"get": {
        "summary": "Every Identity Center group, by name and ID, read live; admins only",
        "responses": {"200": ok, "401": err, "403": err, "404": err, "502": err}}}
    paths[GROUP_PEOPLE] = {"get": {
        "summary": "The people in one Identity Center group, read live; admins only",
        "parameters": [{"name": "group", "in": "query", "required": True, "description": "the group's name in Identity Center, "
                        "exactly, or its ID", "schema": {"type": "string"}}],
        "responses": {"200": ok, "400": err, "401": err, "403": err, "404": err, "502": err}}}
    # The console's first run (its docs/tool-steps.md), served on a packaged install only.
    answers = {"200": ok, "401": err, "403": err, "404": err, "422": err}
    # The Files card's buttons (file_buttons.py): each call carries the person's own
    # short-lived AWS sign-in in a header, used for that call only.
    word = {"type": "string"}
    sign_in = {"name": BUTTONS.SIGN_IN_HEADER, "in": "header", "required": False, "schema": word,
               "description": "the person's own short-lived AWS sign-in: v1. and the base64url of a JSON object with "
                              "access_key_id, secret_access_key, session_token and, when known, expires. Not needed "
                              "in sample mode."}
    refusals_f = {"200": ok, "400": err, "401": err, "403": err, "404": err, "405": err, "409": err, "503": err}
    named = {"bucket": word, "key": word, "region": word}

    def files_post(what: str, properties: dict[str, Any], required: list[str], **more: Any) -> dict[str, Any]:
        sent = {"type": "object", "required": required, "properties": properties}
        return {"post": {"summary": what, "parameters": [sign_in], "responses": {**refusals_f, **more},
                         "requestBody": {"required": True, "content": {"application/json": {"schema": sent}}}}}

    def in_query(name: str, what: str, required: bool = True) -> dict[str, Any]:
        return {"name": name, "in": "query", "required": required, "description": what, "schema": word}

    paths[BUTTONS.DOWNLOAD] = files_post("Files: a link to one file that lasts about a minute, signed with the person's "
                                         "sign-in", named, ["bucket", "key"])
    paths[BUTTONS.START] = files_post("Files: begin an upload; a name that is already there is asked about first. With upload: carry on "
                                      "one that was cut, and say which pieces AWS has",
                                      {**named, "size": {"type": "integer"}, "content_type": word, "upload": word, "replace": {"type": "boolean"},
                                       "if_exists": {"type": "string", "enum": ["replace", "keep-both"]}},
                                      ["bucket", "key", "size"], **{"429": err})
    paths[BUTTONS.PART] = {"put": {
        "summary": "Files: one piece of an upload, as bytes", "responses": {**refusals_f, "413": err, "429": err},
        "parameters": [sign_in, in_query("bucket", "the bucket"), in_query("key", "the file's whole name"),
                       in_query("upload", "the upload, as start answered it"),
                       in_query("part", "the piece's number, from 1"),
                       in_query("region", "the bucket's region", False),
                       {"name": BUTTONS.PART_SUM_HEADER, "in": "header", "required": False, "schema": word,
                        "description": "the piece's SHA-256 in base64, when the browser made one: compared on arrival"}],
        "requestBody": {"required": True, "content": {"application/octet-stream": {
            "schema": {"type": "string", "format": "binary", "maxLength": BUTTONS.PART_BYTES}}}}}}
    paths[BUTTONS.FINISH] = files_post("Files: put the pieces together, after comparing what S3 holds with the size",
                                       {**named, "upload": word, "size": {"type": "integer"}, "replace": {"type": "boolean"}},
                                       ["bucket", "key", "upload", "size"])
    paths[BUTTONS.STOP] = files_post("Files: stop an upload and clear its pieces at S3", {**named, "upload": word},
                                     ["bucket", "key", "upload"])
    if not OFFERED.END_USER_SERVICES:
        for path in (SELF_SERVICE, MY_ACCESS, *BUTTONS.PATHS):
            del paths[path]
    # Connect AWS in one visit (connect/routes.py): the seven calls the console's setup pages ask, the four of its cards
    # in Settings, AWS connection (where, disconnect, pause, resume), and the monthly budget as AWS has it (budget).
    joint = {"type": "boolean", "description": "true when the console made one stack for all tools; left out, the stack is S3's own"}
    text, refusals = {"type": "string"}, {**answers, "400": err, "405": err}
    for name, what, sent in (
            ("certificate", "this computer's certificate (made on the first call)", {}),
            ("template", "the CloudFormation template", {"new_account": {"type": "boolean"}}),
            ("link", "AWS's page where the setup file is uploaded, with the parameters; link is always empty",
             {"region": text, "address": text, "certificate": text, "return_key": text}),
            ("file", "the setup file to upload: the template written for this computer",
             {"region": text, "address": text, "return_key": text, "level": text}),
            ("parse", "the account, region and stack a connection value names", {"value": text, "joint": joint}),
            ("test", "the three tests; they reach AWS and change nothing", {"value": text, "joint": joint}),
            ("save", "write this computer's sign-in and the settings", {"value": text, "joint": joint}),
            ("where", "whether this computer is connected, where the stack is on AWS's page, and what stays on the buckets", {}),
            ("disconnect", "take this computer's sign-in away; the running service stops using AWS at once", {}),
            ("pause", "turn S3 off for now: nothing uses AWS, and this computer keeps its key", {}),
            ("resume", "connect again with the kept key, after asking AWS once who this computer is", {}),
            ("budget", "the optional monthly budget as AWS has it: null when there is none, a refusal when it can't be read; "
                       "it asks AWS, and changes nothing there. Kept for five minutes; fresh asks again now",
             {"fresh": {"type": "boolean"}})):
        page = "Settings, AWS connection" if name in CONNECT.LEAVING else "First run, Connect AWS"
        paths[f"{CONNECT.PREFIX}/{name}"] = {
            "post": {"summary": f"{page}: {what}", "responses": refusals,
                     "requestBody": {"required": True, "content": {"application/json": {
                         "schema": {"type": "object", "properties": sent}}}}}}
    # S3's own page in the console (connect/page.py): its words and where it stands, and the four calls of its seven steps.
    paths[SETUP_PAGE.PREFIX] = {"get": {
        "summary": "S3's page, turn on: the words of the seven steps and whether S3 is on; AWS is not asked", "responses": refusals}}
    for name, what, sent in (
            ("file", "the setup file to upload; change: for the stack that is there already",
             {"level": text, "region": text, "address": text, "return_key": text, "change": {"type": "boolean"}}),
            ("part", "S3's part of one setup file for all tools; only a console with one_setup_file on asks for it",
             {"level": text, "region": text}),
            ("parse", "the account, region and stack the value from AWS names", {"value": text, "joint": joint}),
            ("test", "the three tests; they reach AWS and change nothing", {"value": text, "level": text, "joint": joint}),
            ("save", "write this computer's sign-in and the settings", {"value": text, "level": text, "joint": joint})):
        paths[f"{SETUP_PAGE.PREFIX}/{name}"] = {
            "post": {"summary": f"S3's page, turn on: {what}", "responses": refusals,
                     "requestBody": {"required": True, "content": {"application/json": {
                         "schema": {"type": "object", "properties": sent}}}}}}
    return doc


def _endpoint(s: Settings) -> dict[str, str]:
    """endpoint_url for AwsAccess only when the setting is on (tests and development)."""
    return {"endpoint_url": s.endpoint_url} if s.endpoint_url else {}


def _sign_in_status(aws: Any) -> dict[str, Any] | None:
    """The AWS session's age for the Sign-in status line (AwsAccess.sign_in_status); None for stand-ins without it."""
    status = getattr(aws, "sign_in_status", None)
    try:
        return status() if callable(status) else None
    except Exception:  # a status line never breaks the settings page
        return None


def plain_reason(problems: dict[str, str]) -> str:
    """Field problems as one plain sentence, without the field names: "It still gives access ...; remove ...".
    Each problem's own words, first letter capital, ending in a full stop."""
    words = "; ".join(str(v).strip().rstrip(".") for v in problems.values() if str(v).strip())
    words = words or "This plan cannot be made"
    return words[0].upper() + words[1:] + "."


def _refused(body: dict[str, Any], problems: dict[str, str]) -> Exception:
    """A refused plan: per-field problems for a form, one plain sentence for an action that opens on its plan."""
    if body.get("refusal") == "plain":
        return HttpError(422, plain_reason(problems))
    return PlanRefused(problems)


def _many(value: Any, key: str = "fields") -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, str):
        return [v.strip() for v in value.replace("\n", ",").split(",") if v.strip()]
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return [v.strip() for v in value if v.strip()]
    raise PlanRefused({key: "send a list of text, or text with one per line"})


MAX_DIGITS = 18     # of a whole number typed in a form


def _whole(text: str) -> int | None:
    """Digits 0-9 only, as a number; None for anything else ("²" passes str.isdigit but int() refuses it), also for more
    digits than any answer here has: Python refuses to read thousands of them."""
    text = text.strip()
    return int(text) if len(text) <= MAX_DIGITS and text.isascii() and text.isdigit() else None


def _with_typed(layout: tuple[str, ...], typed: list[str]) -> tuple[str, ...]:
    """New bucket's folders: the layout's, then the ones typed under Folders. A typed folder the layout already
    makes replaces the layout's (it may add =days), instead of being refused as listed twice."""
    names = {t.partition("=")[0].strip().strip("/") for t in typed}
    return (*(f for f in layout if f.partition("=")[0].strip().strip("/") not in names), *typed)


# Problems the planners name by their own word (the command line's), put on the field the web form shows, so the
# console draws each next to its field (contract: a problem under any other key is only shown above the form).
def _on_fields(problems: dict[str, str], action: str, fields: dict[str, Any]) -> dict[str, str]:
    def to(old: str, new: str) -> None:
        if old in problems and new not in problems:
            problems[new] = problems.pop(old)
    problems = dict(problems)
    if action in ("create", "adopt", "change"):
        to("retention_days", "retention")
    if action == "storage" and problems.get("transitions", "").startswith("use folder="):
        to("transitions", "folder")   # the steps are a preset's, so the Where folder made them unreadable
    if action == "storage" and _text(fields, "storage") == STORAGE.CUSTOM:
        to("transitions", "custom")
    if action in ("create", "storage") and "transitions" not in fields:
        to("transitions", "storage")
    if action == "change":
        if "own_tags" in fields:
            to("tags", "own_tags")
        if "folders" in problems:
            to("folders", "remove_folders" if "remove" in problems["folders"] else "add_folders")
    if action == "grant" and "who" in fields and "principal" not in fields:
        to("principal", "who")
    if action == "network":
        to("vpce", "ids")
        to("vpc", "ids")
    said = problems.get("sensitivity", "")
    if (m := NO_KEY_YET.search(said) if action in ("create", "adopt", "change") else
            NO_KEY_FOR_TABLES.search(said) if action == "tables" else None):
        # The forms ask Encryption, not sensitivity: the recipe's words (kept for the command line) say "pick a lower
        # sensitivity", which the page has no field for. Same refusal, the page's words.
        problems["sensitivity"] = OWN_KEY_NOT_SET_UP.format(region=m.group(1))
    return problems


def _own_tags(value: Any, s: Settings) -> tuple[dict[str, str], dict[str, str]]:
    """A new bucket's tag rows: (the person's own tags, problems). Required tags with no value are a problem in
    plain words; the Owner row's value comes from the Owner field, so it is not read here."""
    try:
        own = TAGS.check(TAGS.parse(value), s, skip=set(TAGS.FROM_FIELD))
    except PlanRefused as e:
        return {}, dict(e.problems)
    try:
        if TAGS.listed(s) is not None:      # _new_tags asks the one list
            return own, {}
        missing = TAGS.missing_required(own, s)
    except PlanRefused as e:   # the shared rules file cannot be read: say so on the tags field
        return own, dict(e.problems)
    return own, ({"tags": NEW.tags_missing(missing, TAGS.rules(s))} if missing else {})


def _yes(fields: dict[str, Any], key: str) -> bool:
    v = fields.get(key, False)
    if isinstance(v, bool):
        return v
    if v in (None, "", "no"):
        return False
    if v == "yes":
        return True
    raise PlanRefused({key: "yes or no"})


def _lock(fields: dict[str, Any]) -> dict[str, Any]:
    """The new-bucket form's Data protection fields (protection.py) as BucketRequest arguments. While the form's
    group is locked (PROTECTION.locked) nothing in it is read: no object lock, whatever the page sent."""
    if "protection_locked" in fields and PROTECTION.locked(fields):   # absent: an older console, the command line
        return {}
    PROTECTION.check_versioning(fields.get("versioning"))
    mode = _text(fields, "object_lock")
    raw = fields.get("lock_days")
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        days = 0
    elif isinstance(raw, int) and not isinstance(raw, bool):
        days = raw
    elif isinstance(raw, str) and _whole(raw) is not None:
        days = _whole(raw)
    else:
        raise PlanRefused({"lock_days": "a whole number of days, or empty"})
    if mode in ("", "off"):
        if days:
            raise PlanRefused({"lock_days": "lock days go with object lock"})
        return {}
    return {"object_lock": mode, "lock_days": days}


def _days(fields: dict[str, Any], key: str) -> int | None:
    v = fields.get(key)
    if v is None or v == "":
        return None
    if isinstance(v, int) and not isinstance(v, bool):
        return v
    if isinstance(v, str) and _whole(v) is not None and len(v.strip()) <= 4:
        return _whole(v)
    raise PlanRefused({key: "whole days"})


def _vpc(fields: dict[str, Any]) -> str:
    """Network: an id, or empty for any network (the list's first choice says it in words)."""
    vpc = _text(fields, "vpc")
    return "" if vpc == POINT.ANY_NETWORK else vpc


def _text(fields: dict[str, Any], key: str) -> str:
    v = fields.get(key, "")
    if v is None:
        return ""
    if not isinstance(v, str):
        raise PlanRefused({key: "enter text"})
    return v.strip()


# The service's sign-in is fixed on its machine, so the page says what to do there, not a command's flags.
WRONG_ACCOUNT = ("The service is signed in to another AWS account than the one its settings are for (account_id or "
                 "role_arn). Nothing was read or changed. Fix the service's AWS profile or its settings file, then "
                 "restart it.")
# On Tables before AWS is connected, after nightly.NOT_SET_UP's title.
TABLES_NOT_SET_UP = "Finish the setup in the console. Your table buckets then show here."


class NotSetUp(HttpError):
    """The packaged service has no AWS sign-in because its setup in the console is not finished. A 409, not a 503: nothing
    failed, and the console puts its own "something went wrong" in place of a 503's words."""


# Plans being applied by this process: (state folder, the plan's checksum).
_APPLYING: set[tuple[str, str]] = set()
_APPLYING_LOCK = threading.Lock()


@contextmanager
def _only_apply(folder: Any, checksum: str) -> Iterator[None]:
    """One apply of a plan at a time. The undo note says so too (undo.under_way), but only once it is written: two
    requests in the same moment (a double click) both came before that."""
    key = (str(folder), checksum)
    with _APPLYING_LOCK:
        if key in _APPLYING:
            raise PlanRefused({"plan": "this plan is being applied right now; wait for it to end, then reload the page. "
                                       "Nothing was made twice"})
        _APPLYING.add(key)
    try:
        yield
    finally:
        with _APPLYING_LOCK:
            _APPLYING.discard(key)


# AWS refuses the tool's own sign-in or role (aws.AwsAccess.connection_lost): its Needs you item.
LOST_ITEM = "aws-lost:"
LOST_TITLE = "Tidewater cannot sign in to AWS"


class BucketsTool:
    """S3 as a tool of the console: its pages, forms, plans, applies, questions and settings, for one AWS account. S3Service takes the
    requests and calls it. Pages read what the last check kept where they can, so that they do not wait for AWS."""

    def __init__(self, settings: Settings, aws: Any, state: State, clock: Callable[[], float] = time.time) -> None:
        # With a way to ask this sign-in for a region key's own ARN (region_keys.py).
        self._settings = RK.naming(settings, self._kms)     # in effect now; a request keeps those it began with (one_request)
        self._request = threading.local()
        self.aws = aws
        self.state = state
        self.clock = clock
        # The console's web setup (setup_steps.SetupSteps), on a packaged install only (cli._serve); None anywhere else.
        self.setup: Any = None
        # The packaged service's own first and nightly check (nightly.Nightly); None where a timer or a person runs it.
        self.nightly: Any = None
        # Some or all of the buckets you already have, from Settings (manage_many.py). changes: the server's count of changes
        # under way (stopping.Changes), so a run stops between two buckets when the service does; None without a server.
        self.many = MANY.Many(self)
        self.changes: Any = None
        self._many_sample: Any = None
        self._many_sample_lock = threading.Lock()
        self._copies_seen: dict[str, tuple[Any, list[tuple[str, str, str]]]] = {}     # _copy_numbers
        # Sample mode (sample.py): made-up data, labelled as such on every summary page.
        self.sample = bool(getattr(aws, "sample", False))
        # Give access: "" until a form showed Who as a search, then "account" (roles and users) or "directory" (with
        # Identity Center's groups and people too). Only picks the words for a Who left empty; in memory only.
        self._who_listed = ""
        # Storage numbers: read again in the background when old (never while a page waits), one reading at a time.
        # sync_stats: read while the page waits instead (tests).
        self.sync_stats = False
        self._refresh_lock = threading.Lock()
        self._refreshing: threading.Thread | None = None
        # Who can open a bucket (the Access card): worked out beside the page, in memory only; shared with _member's tools.
        self.who_lists = WHO_CARD.Lists()
        self.who_state = self.state             # where the account's permissions are kept; _member shares it for the own account
        self.my_reading = MINE.Kept()
        self._first_reading = threading.Lock()
        self._first_tries = 0
        # The Overview's times ("last night 02:30") in this machine's own zone, like the nightly check's time.
        self.tz = datetime.now().astimezone().tzinfo

    def forget_readings(self) -> None:
        """After Disconnect from AWS: what was read of the account and is held in memory only."""
        self.who_lists, self.my_reading = WHO_CARD.Lists(), MINE.Kept()

    # ------------------------------------------------------------ several requests at once

    @property
    def s(self) -> Settings:
        """The settings: within a request, those it began with, so a save in another tab never gives a page or a plan
        that follows the old settings in one half and the new ones in the other."""
        kept = getattr(self._request, "settings", None)
        return self._settings if kept is None else kept

    def _kms(self, region: str) -> Any:
        return self.aws.client("kms", region)

    @s.setter
    def s(self, settings: Settings) -> None:
        self._settings = settings = RK.naming(settings, self._kms)
        if getattr(self._request, "settings", None) is not None:
            self._request.settings = settings     # the request that saved them goes on with them

    @contextmanager
    def one_request(self, settings: Settings | None = None) -> Iterator[None]:
        """For the time of one request, s gives the settings it began with (or the ones given), whatever another request saves."""
        before = getattr(self._request, "settings", None)
        self._request.settings = settings or before or self._settings
        try:
            yield
        finally:
            self._request.settings = before

    def with_request(self, work: Callable[..., Any]) -> Callable[..., Any]:
        """work, for another thread, with the settings this request has."""
        settings = self.s

        def run(*args: Any) -> Any:
            with self.one_request(settings):
                return work(*args)
        return run

    # ------------------------------------------------------------ AWS

    def _connected(self) -> None:
        """Refused in plain words once this computer was disconnected from AWS (door.py), before anything is looked up."""
        if not self.sample:
            DOOR.check()

    def _account(self) -> str:
        self._connected()
        try:
            return GUARD.signed_in(self.aws, self.s)
        except NoAws as e:
            if self.setup is not None and not self.setup.ready():
                raise NotSetUp(409, "S3 is not connected to AWS yet. Finish the setup in the console, then try again.") from e
            raise HttpError(503, str(e)) from e
        except GUARD.WrongAccount as e:
            raise HttpError(409, WRONG_ACCOUNT) from e

    def _guarded(self) -> Any:
        """The AWS access once its account is the settings' own, for reads in the background (account_guard.py)."""
        self._connected()
        return GUARD.guarded(self.aws, self.s)

    def _is_on(self) -> bool:
        """Whether S3 is connected and not off for now, as status() has it. Read from this computer, never from AWS."""
        return self.sample or not (DOOR.is_off() or (self.setup is not None and not self.setup.ready()))

    # ------------------------------------------------------------ manifest

    def manifest(self, names: bool = False) -> dict[str, Any]:
        """names: with the company's groups and sign-in roles in the settings, for an admin only. The address is open to anybody."""
        pid, on = self.s.plugin_id, self._is_on()
        doc = {
            "contract": serve.CONTRACT, "id": pid, "name": "S3 buckets (sample data)" if self.sample else "S3 buckets",
            "version": __version__,
            "base_url": self.s.base_url, "section": {"label": self.s.menu_label, "group": "AWS"}, "openapi": "/v1/openapi.json",
            "tabs": [
                {"key": f"{pid}-overview", "label": "Overview",
                 "who": ["everyone"], "page": {"kind": "summary", "source": "/v1/pages/overview"}},
                # find: Ctrl K finds buckets (contract section 4, "Search and filters"); not on All accounts,
                # which asks AWS live.
                {"key": pid, "label": "Buckets", "who": ["everyone"], "find": True,
                 "page": {"kind": "list", "source": "/v1/pages/buckets"}},
                {"key": f"{pid}-clean-up", "label": CLEANUP.TITLE, "who": ["everyone"],
                 "page": {"kind": "list", "source": CLEANUP.PAGE}},
                *([{"key": f"{pid}-accounts", "label": "All accounts", "who": ["everyone"],
                    "page": {"kind": "list", "source": "/v1/pages/accounts"}}] if self._org_on() else []),
                {"key": f"{pid}-regions", "label": "Regions",
                 "who": ["everyone"], "page": {"kind": "list", "source": "/v1/pages/regions"}},
                # Table buckets (S3 Tables); Glue and Redshift plug-ins link here later.
                {"key": f"{pid}-tables", "label": "Tables",
                 "who": ["everyone"], "page": {"kind": "list", "source": "/v1/pages/tables"}},
            ],
            # No form while S3 is not connected: its plan would be refused.
            "request_types": [{"key": REQUEST_TYPE, "label": "New bucket", "form": f"/v1/forms/{REQUEST_TYPE}"}] if on else [],
            # What the console's search finds besides names (search_words.py); an older console leaves it out.
            "tasks": SEARCH.tasks(pid, f"/v1/forms/{REQUEST_TYPE}", self.s.scan_cents_per_gb,
                                  scanning=self._offers("malware-scanning"), on=on),
            "needs_you": KINDS.manifest(OFFERED.scans(self.s)),      # the console may read Needs you while no page is open (needs_alone)
            # End user services (user_self_service.py). The console looks for this mark by its earlier name.
            **({"my_access": True} if OFFERED.END_USER_SERVICES else {}),
            # Settings > Naming shows how new access points are named (S3's own setting, not in the shared naming file).
            "naming": {"access_point": self.s.access_point_pattern},
            "agents": [{"key": f"{pid}-check", "label": "Amazon S3 nightly check", "page": f"/v1/pages/{CHECK_PAGE}"}],
            "now_checks": [{"key": pid, "label": "S3"}],
            # Home (the console's contract, section 4): the Overview's hero leads Home.
            **({"home": {"lead": f"{pid}-overview"}} if self.s.home_lead else {}),
            # The tool's own section under the console's Settings (contract section 5, "Settings").
            "settings": CS.schema(self.s, self._setting_lists() if names else None),
            # Connect AWS in one visit (connect/routes.py). setup_page: a console that knows it turns S3 on from
            # its own page, in seven steps (connect/page.py), and leaves the step out; an older one runs the step.
            **({"setup_steps": [CONNECT.step()], "setup_page": True} if self.setup is not None else {}),
        }
        for tab in doc["tabs"]:
            tab["words"] = SEARCH.tab_words(pid, tab["key"])
        return doc

    # ------------------------------------------------------------ settings (console Settings > S3)

    # Where the nightly check's systemd timer is looked for (the settings page says when it runs at another time).
    timer_dir: Any = None
    # What is wrong with a settings file the service started without (last_good.py); "" when all is well.
    settings_damage: str = ""

    def settings_doc(self) -> dict[str, Any]:
        """GET /v1/settings: the settings page's values and status lines (console_settings.py)."""
        # Live: the kept list only (the page never waits on AWS); sample mode reads its made-up directory.
        directory = (self._directory() if self.sample else DIRECTORY.cached(self.state)) \
            if self.s.owner_directory == DIRECTORY.IDENTITY_CENTER else None
        return CS.settings_doc(self.s, self.state, sample=self.sample, directory=directory,
                               timer_dir=None if self.sample else self._timer_dir(), roles=self._sign_in_roles(),
                               sign_in=None if self.sample else _sign_in_status(self.aws), damage=self.settings_damage)

    def _sign_in_roles(self) -> dict[str, Any] | None:
        """The account's sign-in roles for Settings > S3 > Groups (kept; read again after directory_refresh_hours,
        a failed read keeps the last list). None when group grants are off."""
        aws = self.aws
        try:
            return DIRECTORY.refresh_roles(self.s, self.state,
                                           (lambda: self._guarded().client("iam", "us-east-1")) if aws is not None else None)
        except Exception:  # noqa: BLE001 - the settings page and manifest never fail on it
            return None

    def _setting_lists(self) -> dict[str, Any]:
        """The kept groups and sign-in roles the Groups section is built from (never waits on Identity Center)."""
        if self.s.owner_directory != DIRECTORY.IDENTITY_CENTER:
            return {"groups": {}, "roles": None}
        try:
            kept = self._directory() if self.sample else DIRECTORY.cached(self.state)
        except Exception:  # noqa: BLE001
            kept = None
        return {"groups": (kept or {}).get("groups") or {}, "roles": self._sign_in_roles()}

    def _timer_dir(self) -> Any:
        from pathlib import Path
        return self.timer_dir if self.timer_dir is not None else Path("~/.config/systemd/user").expanduser()

    def save_settings(self, body: dict[str, Any], person: Person) -> dict[str, Any]:
        """PUT /v1/settings: saves one section, for an admin only, and answers with the settings as they are then."""
        admins_only(person)
        lists = self._setting_lists()
        # From the settings in effect now, not the request's, and in effect before another save may begin: of two
        # saves at once the service went on with only one until its next start (the file kept both).
        with CS._held(self.state):
            self.s, message = CS.save(self._settings, self.state, body, person, lists=lists)
        return {**self.settings_doc(), "message": message}

    # ------------------------------------------------------------ the last check

    def _last(self) -> tuple[dict[str, Any] | None, float | None]:
        last = self.state.last_check()
        if not last:
            return None, None
        try:
            hours = (self.clock() - parse_iso(last["at"])) / 3600
        except ValueError:
            hours = None
        return last, hours

    def _lost(self) -> dict[str, Any] | None:
        """Since when, and in which words, AWS refuses the tool's own sign-in or role (aws.AwsAccess.connection_lost);
        None while calls work, and with stand-ins and the sample. Asks AWS nothing."""
        look = getattr(self.aws, "connection_lost", None)
        found = look() if callable(look) else None
        return found if isinstance(found, dict) else None

    def _back(self) -> datetime | None:
        """When a call to AWS first worked after _lost, or since the service began (aws.AwsAccess.connection_back)."""
        look = getattr(self.aws, "connection_back", None)
        found = look() if callable(look) else None
        return found if isinstance(found, datetime) else None

    def _broke_notes(self) -> dict[str, Any]:
        """What was noted of what broke, with the sign-in as it is now. Asks AWS nothing and writes nothing."""
        kept = self.state.broke()
        if not callable(getattr(self.aws, "connection_lost", None)):
            return BROKE.sound(kept)
        now = BROKE.after_look(kept, self._lost(), self._back(), self.clock())
        return {**now, "from": BROKE.sound(kept)["from"]}      # only a look that was kept counts as the first

    def broke(self, example: str = "") -> dict[str, Any]:
        """GET /v1/pages/broke: what broke in the last 7 days, for the console's Weekly summary (broke.py). From what is kept; asks
        AWS nothing."""
        last, _ = self._last()
        if self.sample:
            return BROKE.sample(last, self.clock(), self.s.stale_check_hours, example)
        self._connected()
        if self.setup is not None and not self.setup.ready():
            raise NotSetUp(409, "S3 is not connected to AWS yet. Finish the setup in the console, then try again.")
        return BROKE.answer(self._broke_notes(), last, self.clock(), self.s.stale_check_hours,
                            callable(getattr(self.aws, "connection_lost", None)))

    def since_when(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The things under Needs you with since when each is so, where that is known (broke.with_since)."""
        return BROKE.with_since(items, self._broke_notes(), self.state.drift_since(), CS._waiting(self.state), self._cut_items(),
                                self._size_items(), lambda: HISTORY.History(self.state.folder).read()) if items else items

    def _lost_item(self) -> str | None:
        """The Needs you id of a lost connection, unless it is put off. Named by when it began, so a later one shows."""
        lost = self._lost()
        item = f"{LOST_ITEM}{iso(lost['at'].timestamp())}" if lost else None
        return None if item is None or self.state.snoozed(item) else item

    def _check_tone(self, then: bool = False) -> tuple[str, str]:
        """The check's tone and line. then: as the check found it, without the buckets added since (beside the check's time)."""
        # Without AWS the last check's "all as set up" says nothing about now.
        tone, line = ("broken", lost["words"]) if (lost := self._lost()) else self._check_line(then)
        if self.state.trouble is not None:      # until a file can be written again (recover looks every few minutes)
            return "broken" if tone == "broken" else "attention", f"{self.state.trouble.on_page} Until then no check, plan or " \
                f"storage number is kept. {line}"
        return tone, line

    def _no_check(self) -> dict[str, str] | None:
        """Before the first check: what the pages say while it runs, or while the service has yet to run it."""
        if self.state.checking():
            return NIGHTLY.FIRST
        return self.nightly.waiting() if self.nightly is not None else None

    def _empty_notice(self, last: dict[str, Any] | None) -> dict[str, str] | None:
        """Why a page has no buckets to show; None when a check found none."""
        if not (last or {}).get("result") and (self.state.checking() or not last):
            if words := self._no_check():
                return words
        return OV.empty_notice((last or {}).get("result") or None, (last or {}).get("error"))

    def _check_line(self, then: bool = False) -> tuple[str, str]:
        last, _ = self._last()
        if not last:
            words = self._no_check()
            if words is None:
                return "attention", ("No check has run yet. To run one now, type tw-s3 check --save on the tool's "
                                     "computer. Or set up the nightly check.")
            return "attention" if words is NIGHTLY.NOT_SET_UP else "idle", \
                f"{words['title']}{'' if words['title'].endswith('…') else '.'} {words['line']}"
        tone, line = self._last_check_line(then)
        return (tone, f"{NIGHTLY.CHECKING} {line}") if self.state.checking() else (tone, line)

    def _last_check_line(self, then: bool = False) -> tuple[str, str]:
        last, hours = self._last()
        if last.get("error"):
            tone = "broken" if self.needs(Person(id=""), "") else "attention"
            return tone, f"The last check could not run: {last['error']}"
        r = last.get("result") or {}
        r = as_checked(r) if then else r
        errors = len(r.get("errors", []))
        where = _regions_words(_error_regions(r))
        parts = problem_parts(r, plain=True) + (
            [f"{errors} could not be checked" + (f" (in {where})" if where else "")] if errors else [])
        if self.state.outside_partial():
            parts.insert(0, PARTIAL_TRAIL)
        if parts:
            return "attention", "; ".join(parts) + "."
        if is_ahead(last["at"], self.clock()):
            return "attention", (f"The last check is dated {CS.when_text(last['at'])}, {CLOCK_MOVED}, then run "
                                 "tw-s3 check --save.")
        if hours is not None and hours > self.s.stale_check_hours:
            return "attention", f"The last check is {int(hours)} hours old. " + self._timer_hint()
        return "ok", all_as_recipe(r.get("managed", 0), has_theirs(r)) + "."

    def _timer_hint(self) -> str:
        """Why the check may be late: on a machine with systemd user units but no nightly check timer,
        say so: a check run by hand looks like a nightly one until it is old. Elsewhere (a container, cron), ask."""
        if self.nightly is not None:
            return (f"The service should check every night at {self.s.check_time}, so something may be wrong. To look, run "
                    "systemctl status tidewater-s3.")
        folder = None if self.sample else self._timer_dir()
        name = f"{self.s.plugin_id}-check.timer"
        try:
            missing = folder is not None and folder.is_dir() and not (folder / name).exists()
        except OSError:
            # Cannot look at the timer folder: no hint, rather than a wrong one.
            missing = False
        if missing:
            return (f"This computer has no timer for the nightly check ({name}). To make one, run tw-s3 schedule "
                    "--dir DIR.")
        return "Is the nightly check running?"

    def status(self) -> dict[str, Any]:
        """GET /v1/status: the tool's one line and numbers in the console. Not connected, or off for now, comes before what the last
        check found. Asks AWS nothing."""
        if not self.sample and DOOR.is_off():
            # The key tells the console to lead to Connect again, for people outside its team too.
            return {**P.status_line("idle", f"{NIGHTLY.OFF['title']}. {NIGHTLY.OFF['line']}"), "off_for_now": True}
        if self.setup is not None and self.state.trouble is None and not self.setup.ready():
            # Not connected (yet, or any more), whatever the last check said: the console leads to the step.
            return {**P.status_line("idle", f"{NIGHTLY.NOT_SET_UP['title']}. {NIGHTLY.NOT_SET_UP['line']}"),
                    "setup_step": CONNECT.STEP_ID}
        tone, line = self._check_tone()
        last, hours = self._last()
        r = (last or {}).get("result") or {}
        bad = sum(1 for b in r.get("buckets", []) if b.get("status") not in ("ok", UNCHECKED))
        cut = len(self._cut_items())
        if cut:
            tone = "attention" if tone == "ok" else tone
            line = f"A restart stopped {plural(cut, 'change')} partway. See Needs you. {line}"
        numbers = [{"label": "Buckets", "value": r.get("managed", 0)},
                   {"label": "Differ", "value": bad},
                   {"label": "Could not check", "value": len(r.get("errors", []))}]
        if hours is not None and not is_ahead(last["at"], self.clock()):
            numbers.append({"label": "Hours since the last check", "value": max(0.0, round(hours, 1))})
        return P.status_line(tone, line, numbers)

    # ------------------------------------------------------------ needs

    def _need_items(self) -> list[tuple[str, dict[str, Any]]]:
        last, _ = self._last()
        r = (last or {}).get("result") or {}
        return [(f"differs:{b['bucket']}", b) for b in r.get("buckets", []) if b.get("status") == "differs" and b.get("kind") != "express"]

    def _cut_items(self) -> dict[str, dict[str, Any]]:
        """Applies a restart cut short that nobody has dealt with yet, by Needs you id (undo.py; no AWS call)."""
        return {f"cut:{stem}": doc for stem, doc in UNDO.cut_short(UNDO.folder_for(self.s.state_dir)).items()}

    def recover(self) -> list[dict[str, Any]]:
        """What a restart left half-done, found when the service starts and every few minutes after: applies with no
        outcome and nobody running them get one in their undo note, a record on the bucket and a Needs you item; a
        reading of the storage numbers cut short is said on the Overview and made again. Nothing is sent to AWS from
        here and no write is ever repeated: finishing or undoing is a plan someone applies.
        Returns the applies found."""
        if self.state.folder.is_dir():
            with suppress(OSError):
                self.state.room()       # sets or clears state.trouble, which the status line and the Overview show
        found = UNDO.settle(UNDO.folder_for(self.s.state_dir), self.clock)
        for doc in found:
            name, calls = str(doc.get("bucket")), doc.get("calls") or []
            with suppress(OSError):     # its note has the outcome, and Needs you goes by that
                self.state.add_activity(f"A restart stopped a change to {name} part-way", "attention", details=doc["message"],
                                        kind="change", bucket=name)
            if doc.get("action") == "metrics" and calls and all(c.get("made") == "yes" for c in calls):
                # Made, only not noted here: the pages would say these billed metrics are off.
                expected = (doc.get("plan") or {}).get("expected") or {}
                with suppress(OSError):
                    # The folder takes no files: Needs you goes by the undo note, which has the outcome.
                    self.state.set_metrics(name, bool(expected.get("request_metrics")))
        marker = self.state.folder / READING_FILE
        state, held = ALIVE.take(marker)
        if state == ALIVE.LEFT and held is not None:
            try:
                began = iso(marker.stat().st_mtime)
                if began >= str((self.state.stats() or {}).get("at") or ""):     # no whole reading since
                    self.state.save_stats_problem(CUT_SHORT)
            finally:
                held.release()
        self.state.tidy()
        with suppress(Exception):       # the folder takes no files, say: noted at the next look, and nothing here waits for it
            if self.state.folder.is_dir() and callable(getattr(self.aws, "connection_lost", None)):
                self.state.note_sign_in(self._lost(), self._back())
        return found

    def _size_items(self) -> dict[str, dict[str, Any]]:
        """Buckets over their size limit, from the kept storage numbers (no AWS call), by Needs you id."""
        last, _ = self._last()
        kept = self.state.stats() or {}
        found = LIMITS.sizes(kept.get("stats"), (last or {}).get("result"), self.s)
        return {f"size:{a['bucket']}": {**a, "at": kept.get("at")} for a in LIMITS.over(found)}

    def needs(self, person: Person, user: str) -> list[dict[str, Any]]:
        """The questions under Needs you, for an admin; nobody else has any."""
        if not is_admin(person):
            return []
        last, _ = self._last()
        out = []
        if (lost := self._lost()) and (item := self._lost_item()):
            out.append(KINDS.row(P.need(
                              item, LOST_TITLE, lost["words"],
                              choices=[P.choice("again", "Check again", "Asks AWS once if the sign-in works. Changes nothing."),
                                       P.choice("later", "Not now", "Hides this for a day.")],
                              own_words=False, snooze=True, kind=KINDS.LOST), "Check the sign-in again", broken=True))
        out += [MARKED.need(b, last, self.s) for item_id, b in MARKED.found(last).items()
                if not self.state.snoozed(item_id)]
        out += CS.need_docs(self.s, self.state, P)
        for item_id, doc in self._cut_items().items():
            if not self.state.snoozed(item_id):
                out.append(_cut_need(item_id, doc))
        for item_id, a in self._size_items().items():
            if self.state.snoozed(item_id):
                continue
            name = a["bucket"]
            out.append(KINDS.row(P.need(
                item_id, f"Bucket {name} is over its size limit",
                f"{LIMITS.line(a)} (storage numbers from {CS.when_text(a['at'])}). Nothing is blocked: S3 keeps taking uploads. "
                "Raise the limit, or ask its owner to tidy it.",
                action=P.action("limit", "Change the size limit", form=f"/v1/forms/{REQUEST_TYPE}_limit?bucket={name}"),
                snooze=True, undo="Nothing changes until you confirm a plan.",
                details=f"The limit comes from the {a['source']}. The size counts every kind of S3 storage, and earlier versions too.",
                kind=KINDS.SIZE), "Change the size limit"))
        for item_id, b in self._need_items():
            if self.state.snoozed(item_id):
                continue
            diffs = b.get("differences", [])
            names = ", ".join(d["setting"] for d in diffs)
            if whose := _only_old_keys(b):
                out.append(KINDS.row(P.need(
                    item_id, f"Old permission on the key of bucket {b['bucket']}",
                    f"The check at {CS.when_text(b.get('read_at') or last['at'])} found an old permission on the bucket's encryption key, for "
                    f"{whose[0]}{f' and {len(whose) - 1} more' if len(whose) > 1 else ''}, with no access recorded here.",
                    action=P.action("remove-old-key", "Remove", plan=self._old_key_remove(b["bucket"], whose[0])),
                    snooze=True, undo="Give them access again with Add access if they need it.",
                    details="\n".join(whose), kind=KINDS.OLD_ACCESS), "Remove the old permission"))
                continue
            if KEYS.only(b):
                # Its settings are as it was set up: a repair plan would have no calls, so none is offered.
                out.append(KINDS.row(P.need(
                    item_id, f"Bucket {b['bucket']}: its encryption key needs a look",
                    " ".join(x for x in (f"The check at {CS.when_text(b.get('read_at') or last['at'])} found the bucket's settings as set up, "
                                         "but its encryption key does not work.", KEYS.said(b)) if x),
                    choices=[P.choice("wait", "Hide until the next check", "The next check looks at the key again."),
                             P.choice("later", "Not now", "Hides this for a day.")],
                    own_words=False, snooze=True, undo="Nothing in AWS changes from here.",
                    details="No plan here fixes an encryption key: it is turned on or kept in AWS KMS.", kind=KINDS.KEY),
                    "See what is wrong", broken=KEYS.broken(b)))
                continue
            is_open, stopped, own = EXPOSURE.lets_anyone_in(b.get("exposure")), COPIES.not_copied(b), "as_found" in b
            kind = KINDS.PUBLIC if is_open else KINDS.BACKUP if stopped else KINDS.CHANGED
            if COPIES.only(b) and kind == KINDS.BACKUP:
                # As with a key: no repair plan of this bucket fixes its copies, so none is offered.
                out.append(KINDS.row(P.need(
                    item_id, f"Bucket {b['bucket']}: its files are not copied",
                    f"The check at {CS.when_text(b.get('read_at') or last['at'])} found that S3 cannot copy the bucket's files. {COPIES.said(b)}",
                    choices=[P.choice("wait", "Hide until the next check", "The next check looks at the copies again."),
                             P.choice("later", "Not now", "Hides this for a day.")],
                    own_words=False, snooze=True, undo="Nothing in AWS changes from here.", kind=KINDS.BACKUP),
                    "See what is wrong", broken=True))
                continue
            out.append(KINDS.row(P.need(
                item_id, f"Bucket {b['bucket']}" + (": its files are not copied" if kind == KINDS.BACKUP else " no longer matches your rules"),
                f"The check at {CS.when_text(b.get('read_at') or last['at'])} found settings that no longer match your rules: {names or 'see details'}."
                + (f" S3 cannot copy the bucket's files. {COPIES.said(b)}" if stopped else ""),
                # Managed with only its tags: no repair plan is offered, as it would change what nobody asked for.
                choices=[P.choice("wait", "Hide until the next check", "The next check looks at it again.") if own else
                         P.choice("repair", "See the repair plan",
                                  "Shows every step that puts it right. Nothing changes until you confirm."),
                         P.choice("later", "Not now", "Hides this for a day.")],
                own_words=False, snooze=True, undo="Nothing in AWS changes from here." if own else "Nothing changes until you confirm the plan.",
                details="\n".join(f"{d['setting']}: {difference_text(d)}"
                                  for d in b.get("differences", [])) or None,
                kind=kind),
                "See what is wrong" if own else "See the repair plan", broken=stopped or KEYS.broken(b)))
        return out

    def needs_alone(self) -> dict[str, Any]:
        """What an admin has under Needs you now, for the console while no page is open; the toolkit's service lets its own header
        read this and nothing else. All of it from what is kept: AWS is not asked. read_at: the last check that ran."""
        with self.one_request(), one_look():
            last, _ = self._last()
            try:
                read_at = datetime.fromtimestamp(parse_iso(last["at"]), timezone.utc) if last and last.get("result") else None
            except (ValueError, OverflowError, OSError):     # a damaged time: not known
                read_at = None
            items = [{**n, "id": KINDS.alone_id(n)} for n in self.needs(Person(id=""), "")]
            return TELL.answer(items, asked_aws=False, read_at=read_at)

    @staticmethod
    def _old_key_remove(name: str, principal: str) -> dict[str, Any]:
        """Remove for an old key grant. The level is only there because Remove always has one: the plan goes by who."""
        return {"type": REQUEST_TYPE, "action": "revoke", "bucket": name,
                "fields": {"principal": principal, "mode": "read", "folder": ""}}

    def _old_keys(self, name: str, region: str, found: dict[str, Any], items: list[Any]) -> list[str]:
        """Who has an old key grant of the tool's on this bucket and no recorded access. [] when it cannot be read: the
        nightly check says that."""
        key = (found.get("encryption") or {}).get("kms_key")
        if not key:
            return []
        try:
            if not RK.is_region_key(self.s, region, key):       # by its alias or its ARN
                return []
            entries = GRANTS.key_state(self.aws.client("kms", region), key, name)["entries"]
        except Exception:  # noqa: BLE001 - one line of the card, never the card
            return []
        return sorted({v["GranteePrincipal"] for v in GRANTS.old_key_grants(name, entries, items).values()})

    def answer(self, need_id: str, body: dict[str, Any], person: Person) -> dict[str, Any]:
        """An answer to a question under Needs you: hide it for a while, or see the plan that fixes it. Nothing in AWS changes here:
        a plan is applied on its own, after it was seen."""
        if need_id.startswith("setting:"):
            admins_only(person)
            with CS._held(self.state):
                self.s, result = CS.answer(self._settings, self.state, need_id, body)
            return result
        if need_id.startswith("cut:") and "snooze_until" not in body:
            return self._answer_cut(need_id, body, person)
        if need_id.startswith("size:"):
            if need_id not in self._size_items():
                raise NotFound(("This question is gone. The bucket is no longer over its limit, or its limit changed. "
                                "Reload Needs you."))
            if "snooze_until" not in body:
                raise PlanRefused({"choice": "Choose \"Change the size limit\", or hide this question for a while."})
        if need_id.startswith(LOST_ITEM) and "snooze_until" not in body and body.get("choice") != "later":
            return self._answer_lost(body)
        found = ((self._lost() if need_id == self._lost_item() else None) if need_id.startswith(LOST_ITEM) else
                 MARKED.found(self._last()[0]).get(need_id) if need_id.startswith(MARKED.ITEM) else
                 self._cut_items().get(need_id) if need_id.startswith("cut:") else
                 dict(self._need_items()).get(need_id) if not need_id.startswith("size:") else {})
        if found is None:
            raise NotFound("This question is gone. It may be answered already, or a newer check cleared it.")
        if "own_words" in body:
            raise PlanRefused({"own_words": "This question does not take typed words"})
        if "snooze_until" in body:
            try:
                parse_iso(body["snooze_until"])
            except (ValueError, TypeError) as e:
                raise PlanRefused({"snooze_until": "a time like 2026-12-16T09:00:00Z"}) from e
            self.state.snooze(need_id, str(body["snooze_until"]))
            return {"status": "snoozed", "until": body["snooze_until"]}
        pick = body.get("choice")
        if pick == "later":
            until = iso(self.clock() + 86400)
            self.state.snooze(need_id, until)
            return {"status": "snoozed", "until": until}
        if need_id.startswith(MARKED.ITEM):
            if pick == "wait":
                self.state.snooze(need_id, UNTIL_NEXT_CHECK)
                return {"status": "snoozed", "until": UNTIL_NEXT_CHECK}
            if pick not in ("block", "open"):
                raise PlanRefused({"choice": "pick one of the item's choices"})
            planned = self._plan_marked(pick == "block", person)
            return {**planned, "status": "plan" if planned["status"] == "planned" else planned["status"]}
        if (copies := COPIES.only(found) and not EXPOSURE.lets_anyone_in(found.get("exposure"))) or KEYS.only(found):
            if pick == "wait":
                self.state.snooze(need_id, UNTIL_NEXT_CHECK)
                return {"status": "snoozed", "until": UNTIL_NEXT_CHECK}
            if copies:
                raise PlanRefused({"choice": "No repair plan fixes this. Pick “Not now”, or “Hide until the next check”."})
            raise PlanRefused({"choice": "Pick \"Hide until the next check\" or \"Not now\": no repair plan fixes an encryption key."})
        if pick == "repair":
            result = self.plan({"type": REQUEST_TYPE, "action": "fix", "bucket": found["bucket"]}, person)
            if result["plan"]["calls"]:
                # Only shown: the question stays until the plan is made, which puts the bucket's new state in the kept check.
                return {**result, "status": "plan"}
            self.state.snooze(need_id, UNTIL_NEXT_CHECK)        # no step to make: the next check looks again
            return {**result, "status": "nothing to do"}
        raise PlanRefused({"choice": "Pick \"See the repair plan\" or \"Not now\"."})

    def _plan_marked(self, block: bool, person: Person) -> dict[str, Any]:
        """The one plan that blocks marked files in every scanned bucket, or opens them again (marked_files.py)."""
        admins_only(person)
        self._connected()
        CS.set_here(MARKED.SETTING)
        account = self._account()
        try:
            doc, plans = MARKED.make(self.aws, account, self.s, self._last()[0], block)
        except PlanRefused:
            raise
        except Exception as e:
            raise HttpError(502, TR.with_words(e, "Could not plan: a read from AWS failed.")) from e
        answer = MARKED.shown(doc, plans)
        if answer["status"] == "planned":
            self.state.remember_preview(doc["checksum"])
            for plan in plans:
                UNDO.planned_again(UNDO.folder_for(self.s.state_dir), plan.checksum)
        return answer

    def _apply_marked(self, doc: dict[str, Any], person: Person) -> dict[str, Any]:
        """Make that plan: the setting first, then each bucket. Nothing changed in AWS: the setting is put back."""
        admins_only(person)
        account = self._account()
        try:
            block, plans = MARKED.read(doc, account)
        except PlanError as e:
            raise PlanRefused({"plan": str(e)}) from e
        mark = doc["checksum"]
        with _only_apply(UNDO.folder_for(self.s.state_dir), mark):
            if not self.state.previewed(mark):
                raise PlanRefused({"plan": "this plan was not shown by this service in the last 7 days, or was already applied; "
                                           "plan it again, review it, then apply. Nothing was changed"})
            started = self.clock()
            with CS._held(self.state):
                before = self._settings.scan_deny_threats
                if before != block:
                    self.s = CS.keep_one(self._settings, self.state, MARKED.SETTING, block)
            self.state.forget_preview(mark)
            results = MARKED.apply(self.aws, account, self.s, plans)
            saved = before == block or not plans or MARKED.touched(results)
            with CS._held(self.state):
                if not saved:
                    self.s = CS.keep_one(self._settings, self.state, MARKED.SETTING, before)
                for plan, made in results:
                    self._keep_apply(plan, made, "Blocked marked files in" if block else "Opened marked files again in", person, started)
                    entry = self.state.entry(plan.bucket)
                    if made.status == "done" and entry is not None:
                        self.state.refresh(plan.bucket, {**{k: v for k, v in entry.items() if k != MARKED.MARK},
                                                         **({MARKED.MARK: True} if block else {})})
                last = self._last()[0]
                if block and MARKED.all_blocked(last, self.s):
                    for item_id in MARKED.found(last):      # dealt with, until a check finds a threat again
                        self.state.snooze(item_id, UNTIL_NEXT_CHECK)
            return MARKED.result(doc, block, results, saved)

    def _answer_lost(self, body: dict[str, Any]) -> dict[str, Any]:
        """Check again: one call that asks AWS who this is; when it works, the item and the status are gone."""
        if body.get("choice") != "again":
            raise PlanRefused({"choice": "pick again or later"})
        if self._lost():
            try:
                self.aws.look_again()
            except Exception as e:
                raise HttpError(409, TR.why(e)) from e
        return {"status": "done", "message": "AWS accepts the sign-in again."}

    def _answer_cut(self, need_id: str, body: dict[str, Any], person: Person) -> dict[str, Any]:
        """An apply cut short: show a new bucket's plan again, hide the item for a day, or mark it dealt with."""
        doc = self._cut_items().get(need_id)
        if doc is None:
            raise NotFound(("This question is gone. The change may be finished, undone or answered already. Reload Needs"
                            " you."))
        if "own_words" in body:
            raise PlanRefused({"own_words": "This question does not take typed words"})
        pick = body.get("choice")
        if pick == "later":
            until = iso(self.clock() + 86400)
            self.state.snooze(need_id, until)
            return {"status": "snoozed", "until": until}
        admins_only(person)
        if pick == "dealt":
            UNDO.set_seen(UNDO.folder_for(self.s.state_dir), need_id.split(":", 1)[1], iso(self.clock()))
            return {"status": "done", "message": "Marked as dealt with. Its undo note is kept."}
        if pick == "finish" and doc.get("action") == "create":
            try:
                plan = Plan.from_dict(doc["plan"]).with_account(self._account())
            except PlanError as e:
                raise PlanRefused({"plan": str(e)}) from e
            return {**self._planned(plan), "status": "plan"}
        raise PlanRefused({"choice": "pick one of the item's choices"})

    # ------------------------------------------------------------ agents

    def next_run(self) -> str:
        """When the nightly check runs next."""
        hour, minute = (int(x) for x in self.s.check_time.split(":"))
        # The wall clock of this machine, as its timer goes by: the zone's offset on the night itself, which is another
        # one when summer time starts or ends in between.
        now = datetime.fromtimestamp(self.clock())
        at = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if at.timestamp() <= self.clock():
            at += timedelta(days=1)
        return iso(at.timestamp())

    def agents(self) -> list[dict[str, Any]]:
        """The nightly check as the console's list of agents shows it."""
        tone, line = self._check_tone(then=True)
        last, _ = self._last()
        r = as_checked((last or {}).get("result") or {})
        return [P.agent(f"{self.s.plugin_id}-check", "Amazon S3 nightly check", tone if last else "idle",
                        last_run=last["at"] if last else None, next_run=self.next_run(),
                        count={"label": "buckets checked", "value": r.get("managed", 0)}, line=line)]

    def _check_page(self) -> dict[str, Any]:
        """The nightly check's page for the console's agent page (its docs/console-plugins.md, "Home and agent pages"):
        the last check's figures, how it works step by step (how.py) and the latest checks. Reads what is kept: no AWS."""
        last, _ = self._last()
        r = (last or {}).get("result")
        cards = []
        if isinstance(r, dict):
            r = as_checked(r)
            bad = sum(1 for b in r.get("buckets", []) if b.get("status") not in ("ok", UNCHECKED))
            unread = len(r.get("errors", []))
            cards = [P.card("Buckets checked", r.get("managed", 0)),
                     P.card(TABS.DIFFERS, bad, tone="attention" if bad else "ok"),
                     P.card("Could not check", unread, tone="attention" if unread else "ok")]
        runs = []
        for i, a in enumerate(reversed([a for a in self.state.local_activity() if a.get("kind") == "check"][-CHECK_RUNS:])):
            words = a["what"].removeprefix("Check: ")
            runs.append({"key": f"{a['at']}-{i}", "title": "Check", "status": words[:1].upper() + words[1:],
                         "tone": a.get("tone") if a.get("tone") in P.TONES else "idle", "at": a["at"]})
        page = P.summary("Amazon S3 nightly check", self._check_tone(then=True)[1], cards)
        page["how"] = HOW.check_how(self.s.check_time, self.nightly is not None, self.sample,
                                    bool(getattr(self.s, "access_log_reads", False)))
        if runs:
            page["runs"] = runs
        return page

    # ------------------------------------------------------------ pages

    def page(self, key: str, query: dict[str, str], person: Person) -> dict[str, Any]:
        """GET /v1/pages/KEY: one page. Every page of the sample says that its data is an example."""
        page = self._page(key, query, person)
        if self.sample and isinstance(page, dict) and page.get("kind") in ("summary", "list", "detail"):
            page["example"] = True        # every sample page says Example data, not only the Overview and two cards
        return page

    def _page(self, key: str, query: dict[str, str], person: Person) -> dict[str, Any]:
        kind, _, name = key.partition("/")
        name = name.partition("/")[0]
        if key == CHOOSE.UNDER or key.startswith(CHOOSE.UNDER + "/"):
            return self._choose(key.removeprefix(CHOOSE.UNDER).strip("/"), query, person)
        if kind == "buckets" and name:              # before AWS is asked whose sign-in this is
            try:
                check_name(name)
            except PlanRefused as e:
                if key.count("/") == 1 and not ASKED.OLD_NAME_RE.fullmatch(name):     # an old name's bucket can be there
                    raise NotFound(f"no bucket {name!r}; check the name on the Buckets page") from e
                raise _locate_refused(name, e) from e
        elif kind == "tables" and name:
            try:
                ASKED.table_bucket(self.s, "show", name)
            except PlanRefused as e:
                raise NotFound(str(e)) from e
        if key == "accounts" and self._org_on():
            return {**self._accounts(), "head": {"needs": self._needs_count(person)}}
        if key.startswith("buckets/") and key.endswith("/export") and key.count("/") == 2:
            from . import export

            name = key.split("/")[1]
            tool = self._member(query["account"]) if "account" in query else self
            try:
                region, data = export.read(tool.aws, tool.s, tool._account(), name)
                facts = [{**P.fact(label, export.render(name, region, data, fmt)), "copy": True}
                         for fmt, label in (("tofu", "OpenTofu / Terraform · main.tf.json"),
                                            ("cloudformation", "CloudFormation · template.json"))]
            except PlanRefused as e:
                raise HttpError(400, str(e)) from e
            except HttpError:
                raise
            except Exception as e:
                raise _read_trouble(e) from e
            return P.detail(f"Export {name}", facts, details=("Example. " if self.sample else "") + export.NOTE)
        if key.startswith("buckets/") and key.count("/") == 1 and "account" in query:
            label = query["account"]
            return self._member(label)._detail(key.split("/", 1)[1], label, person)
        if key.startswith("buckets/") and key.endswith("/who") and key.count("/") == 2:
            name = key.split("/")[1]
            if "account" in query:
                return self._member(query["account"])._who(name, query["account"], person, again=query.get("again", ""))
            return self._who(name, person=person, again=query.get("again", ""))
        if key.startswith("buckets/") and key.endswith("/storage") and key.count("/") == 2:
            name = key.split("/")[1]
            if "account" in query:
                return self._member(query["account"])._storage(name, query["account"])
            return self._storage(name)
        if key.startswith("buckets/") and key.endswith("/growth") and key.count("/") == 2:
            if "account" in query:
                raise NotFound("this bucket is in another account; open S3 in that account to see what grew")
            return GREW.bucket_page(self, key.split("/")[1], query)
        if OFFERED.END_USER_SERVICES and key.startswith("buckets/") and key.endswith("/files") and key.count("/") == 2:
            if "account" in query:
                raise NotFound("files of another account's bucket: sign in to that account and use tw-s3 files")
            return self._files(key.split("/")[1], query)
        if key.startswith("buckets/") and key.endswith("/access-points") and key.count("/") == 2:
            name = key.split("/")[1]
            if "account" in query:
                return self._member(query["account"])._access_points(name, query, query["account"])
            return self._access_points(name, query)
        if key.startswith("buckets/") and key.split("/")[2:3] == ["access-points"] and key.count("/") == 3:
            name, point = key.split("/")[1], key.split("/")[3]
            if "account" in query:
                return self._member(query["account"])._access_point(name, point, query["account"])
            return self._access_point(name, point)
        if key.startswith("buckets/") and key.endswith("/mfa-delete") and key.count("/") == 2:
            name = key.split("/")[1]
            if "account" in query:
                return self._member(query["account"])._mfa_delete(name, query, person, query["account"])
            return self._mfa_delete(name, query, person)
        if key == "zone-id" and (page := STEPS.zone_page(self.s, query.get("region", ""), self._number_for(person))):
            return page
        if key.startswith("buckets/") and key.endswith("/access") and key.count("/") == 2:
            name = key.split("/")[1]
            if "account" in query:
                return self._member(query["account"])._access(name, query["account"])
            return self._access(name)
        if key == "overview":
            return self._overview(person)
        if key == "overview/charts":
            return self._charts(query)
        if key == "buckets":
            return self._list(person)
        if key.startswith("buckets/") and key.count("/") == 1:
            return self._detail(key.split("/", 1)[1], person=person)
        if key == "regions":
            return self._regions(person)
        if key == "tables":
            return self._tables_page(query, person)
        if key.startswith("tables/") and key.count("/") == 1:
            return self._table_bucket(key.split("/", 1)[1], query)
        if key == "tips":
            return self._tips_page()
        if key == "cleanup":
            return self._cleanup_page()
        if key == "clean-up":
            return CLEANUP.page(self, query, person)
        if key == "clean-up-rule":
            return CLEANUP.rule_page(self, query, person)
        if key == "request-metrics":
            return self._metrics_page()
        if key == "check":      # CHECK_PAGE, which the manifest's agent names
            return self._check_page()
        raise NotFound(f"no page {key!r}; reload the console")

    # ------------------------------------------------------------ the Overview's pop-up lists

    def _tips_page(self) -> dict[str, Any]:
        """Show every tip with its own preview action."""
        last, _ = self._last()
        r = (last or {}).get("result") or {}
        st = (self.state.stats() or {}).get("stats")
        found = self._tips(TIPS.tips(st, r, self.s, self.state.metrics_on())) if (st or r) else []
        facts = [P.fact(f"{t['bucket']}: {t['title']}", OVD.saving_words(t), t["why"])
                 for t in found[:TIPS_SHOWN]]
        if len(found) > TIPS_SHOWN:
            # Largest first: an account with many buckets has hundreds of tips, too many for one card.
            rest = found[TIPS_SHOWN:]
            facts.append(P.fact(f"{len(rest):,} more ways to save", f"{OV.money(TIPS.total(rest))} a month",
                                "These save less. To list them all, run tw-s3 tips."))
        actions = []
        for tip in found[:TIPS_SHOWN]:
            button = self._tip_button(tip)
            if button:
                actions.append({**button["action"], "label": f"Plan it · {tip['bucket']} · {tip['title']}"})
        doc = P.detail("Ways to save", facts or [P.fact("Nothing to save found", "—")],
                       status=f"Up to {OV.money(TIPS.total(found))} a month" if found else None, tone="ok",
                       actions=actions, details=TIPS_NOTE)
        # One button per bucket, also for one with two tips, its name shortened (the whole name on hover).
        shown = list(dict.fromkeys(t["bucket"] for t in found if t["bucket"]))[:8]
        doc["links"] = [{"details": f"opens the page of the bucket {b}", **_link(f"open-{b}", f"Open {b}", open=f"/v1/pages/buckets/{b}")}
                        for b in shown]
        return doc

    def _cleanup_page(self) -> dict[str, Any]:
        """See the clean-up plan: what the hidden cost is made of, and each bucket with no clean-up rule (its repair
        plan puts the recipe's rule back)."""
        last, _ = self._last()
        buckets = ((last or {}).get("result") or {}).get("buckets", [])
        hidden = self._hidden(buckets) or {}
        facts = []
        if hidden.get("cut"):
            facts.append(P.fact("S3's daily report (Storage Lens)", "Only part of the report was read. Totals may be low."))
        for key, label in (("old_versions", "Earlier versions"), ("unfinished_uploads", "Unfinished uploads")):
            if hidden.get("gone"):
                break
            v = hidden.get(key)
            cost = f"{OV.money(v['dollars'])} a month" if v and v.get("dollars") is not None else "cost not known yet"
            facts.append(P.fact(label, f"{OV.size_text(v['gb'])} · {cost}" if v else
                                "Not known yet: waiting for S3's first daily report" if hidden.get("waiting") else
                                "Not known. This number comes from S3's free daily report (Storage Lens)."))
        facts += self._old_versions_facts(buckets)
        facts += self._uploads_facts(buckets)
        facts.append(P.fact("How they are cleared", f"Earlier versions after {self.s.old_version_days} days and unfinished "
                            f"uploads after {self.s.unfinished_upload_days} days, by each bucket's clean-up rule",
                            ("You can change these days in Settings > S3 > Rules for every bucket. Older buckets keep "
                             "their rule until you say yes to their repair plan.")))
        no_rule = [b["bucket"] for b in buckets if any(_setting_is(d["setting"], ("lifecycle",)) for d in b.get("differences", []))]
        actions = [P.action(f"repair-{n}", f"Repair {n}", plan={"type": REQUEST_TYPE, "action": "fix", "bucket": n, **ON_CARD},
                            undo="Nothing changes until you confirm the plan.")
                   for n in [b["bucket"] for b in buckets if b["bucket"] in no_rule and not NO_STEPS.none_for(b)][:6]]
        return P.detail("Clean-up plan", facts, actions=actions,
                        status=OV.plural(len(no_rule), "bucket") + " with a missing or changed clean-up rule" if no_rule else
                        "The check found no missing or changed clean-up rule", tone="attention" if no_rule else "ok",
                        details=CLEANUP_NOTE)

    def _hidden_facts(self, buckets: list[dict[str, Any]], key: str, label: str, more: str) -> list[dict[str, Any]]:
        """What old versions or unfinished uploads cost in each bucket, the biggest cost first, from the same report as the
        totals. more: the line under each, with the bucket's name put in."""
        names = [b["bucket"] for b in buckets if b.get("status") != "missing"]
        maker = getattr(self.aws, "hidden_cost", None)
        if maker:
            rows = {n: maker([n])[key] for n in names}
        elif not self.s.storage_lens_report:
            return []
        else:
            per = (self.state.lens().get("report") or {}).get("per_bucket") or {}
            rows = {n: LENS.totals({n: per[n]})[key] for n in names if n in per}
        rows = {n: v for n, v in rows.items() if v["gb"]}
        top = sorted(rows, key=lambda n: (-(rows[n]["dollars"] or 0), -rows[n]["gb"], n))
        out = [P.fact(f"{label} in {n}", f"{OV.size_text(rows[n]['gb'])} · "
                      + (f"{OV.money(rows[n]['dollars'])} a month" if rows[n]["dollars"] is not None else "cost not known yet"),
                      more.format(n)) for n in top[:OLD_SHOWN]]
        if len(top) > OLD_SHOWN:
            out.append(P.fact(f"{label} in other buckets", f"{OV.plural(len(top) - OLD_SHOWN, 'more bucket')}, each with a smaller cost"))
        return out

    def _old_versions_facts(self, buckets: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return self._hidden_facts(buckets, "old_versions", "Earlier versions",
                                  "To see them by age, oldest first, and the rule that clears them, run tw-s3 old-versions {}")

    def _uploads_facts(self, buckets: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return self._hidden_facts(buckets, "unfinished_uploads", "Unfinished uploads",
                                  "To see each one, its cost and when a rule clears it, run tw-s3 uploads {}")

    def _metrics_buckets(self) -> tuple[list[str], list[str]]:
        """The managed buckets of the last check: those request numbers can be on for, and the S3 Express ones."""
        last, _ = self._last()
        managed = [b["bucket"] for b in ((last or {}).get("result") or {}).get("buckets", []) if b.get("status") != "missing"]
        return [b for b in managed if ST.has_request_numbers(b)], [b for b in managed if not ST.has_request_numbers(b)]

    def _metrics_page(self) -> dict[str, Any]:
        """Request numbers: how many buckets have them on, and the button to the card that turns them on (_metrics_form)."""
        buckets, express_ones = self._metrics_buckets()
        on = set(self.state.metrics_on())
        now_on = [b for b in buckets if b in on]
        off = len(buckets) - len(now_on)
        can = self._offers("request-numbers")
        return P.detail("Request numbers", [
            P.fact("On now", f"{len(now_on):,} of {OV.plural(len(buckets), 'bucket')}" if buckets else
                   "Tidewater doesn't manage any buckets yet" if not express_ones else "No bucket they are offered for",
                   ", ".join(now_on[:12]) + (f" and {len(now_on) - 12:,} more" if len(now_on) > 12 else "") if now_on else None),
        ], actions=[METRICS.open_action()] if off and can and self.s.request_metrics_offer else [],
            status=("Off for every bucket" if not now_on else "On for every bucket" if not off else
                    f"On for {len(now_on):,} of {len(buckets):,}") if buckets else None,
            tone="ok" if buckets and not off else None,
            details=METRICS.NOT_OFFERED if off and can and not self.s.request_metrics_offer else None)

    def _metrics_form(self) -> dict[str, Any]:
        """Turn on request numbers: pick the bucket from a list to search (metrics_card.py)."""
        if not self._offers("request-numbers"):
            raise NotFound(f"no form {REQUEST_TYPE}_metrics; reload the console")
        if not self.s.request_metrics_offer:
            raise PlanRefused({"on": "request metrics are turned off in Settings > S3 (Offer request metrics)"})
        buckets, express_ones = self._metrics_buckets()
        return METRICS.form(buckets, set(self.state.metrics_on()), OV.money(self.s.request_metrics_cents_per_month / 100),
                            express=bool(express_ones), plan={"type": REQUEST_TYPE, "action": "metrics", "on": True})

    def _new_action(self) -> dict[str, Any]:
        return P.action("new", "New bucket", form=f"/v1/forms/{REQUEST_TYPE}", primary=True)

    def _stats(self) -> dict[str, Any] | None:
        """The storage numbers, from the cache (stats.json in the state folder). Opening a page never waits on AWS
        once there is a reading: a reading older than stats_refresh_hours, or one made before request metrics or the
        bucket list changed, is read again in the background (GetMetricData, many numbers per call, one region at
        a time; never a call per bucket). Only the very first reading is made while the page waits. None: none yet."""
        last, _ = self._last()
        buckets = [{"bucket": b["bucket"], "region": b.get("region", "")}
                   for b in ((last or {}).get("result") or {}).get("buckets", []) if b.get("region")]
        metrics_on = self.state.metrics_on()
        kept = self.state.stats()
        if kept:
            try:
                age = (self.clock() - parse_iso(kept["at"])) / 3600
            except ValueError:
                age = None
            same = (sorted(kept["stats"].get("per_bucket", {})) == sorted(b["bucket"] for b in buckets)
                    and kept["stats"].get("metrics_on", []) == metrics_on)
            if is_ahead(kept["at"], self.clock()):
                age = None          # read while the clock was ahead: read again now, not once the clock gets there
            if age is not None and VIEW_ONLY.on(self) and age < max(VIEW_ONLY.NUMBERS_HOURS, self.s.stats_refresh_hours):
                return kept["stats"]    # a bucket that is new since then gets its numbers with the next day's reading
            if age is not None and same and (age < self.s.stats_refresh_hours or self._caught_up(kept)):
                return kept["stats"]
            if buckets and not self.sync_stats:
                self._refresh_later(buckets, metrics_on)
                return kept["stats"]
        if not buckets:
            # A check that lists no managed bucket at all (an empty account, or the last one deleted): the kept
            # reading is of buckets no longer here, so nothing shows (its objects and tips are not this account's).
            if last and isinstance(last.get("result"), dict) and not last["result"].get("buckets"):
                return None
            return kept["stats"] if kept else None
        if kept:
            return self._refresh_stats(buckets, metrics_on) or kept["stats"]
        # The very first reading: pages opened at once wait for one of them to make it (CloudWatch bills each number).
        tries = self._first_tries
        with self._first_reading:
            if tries != self._first_tries:
                self.state.look_again(STATS_FILE)
                return (self.state.stats() or {}).get("stats")
            try:
                return self._refresh_stats(buckets, metrics_on)
            finally:
                self._first_tries += 1

    def _caught_up(self, kept: dict[str, Any]) -> bool:
        """True when the kept reading already holds yesterday's numbers (UTC), the newest S3 publishes, for every
        bucket S3 measures, and was made today: reading again before the next day starts would return the same
        numbers and only cost money. So a reading more than once a day (stats_refresh_hours below 24) calls CloudWatch only until the
        new day's numbers have arrived for all of them (S3 sends each bucket's at its own time). A bucket with no
        number in the reading at all (new, or never held anything) does not hold it back."""
        try:
            read_day = datetime.fromtimestamp(parse_iso(kept["at"]), timezone.utc).date()
        except (ValueError, KeyError, TypeError):
            return False
        today = datetime.fromtimestamp(self.clock(), timezone.utc).date()
        days = [pb.get("last_day") for pb in (kept.get("stats") or {}).get("per_bucket", {}).values()
                if isinstance(pb, dict) and pb.get("last_day")]
        return read_day == today and bool(days) and min(days) >= (today - timedelta(days=1)).isoformat()

    def keep_stats_fresh(self, stop: threading.Event, every_seconds: float = 600.0,
                         at_once: bool = False) -> threading.Thread:
        """While the service runs, look every few minutes whether the storage numbers are due (stats_refresh_hours,
        or a new day's numbers not read yet), whether or not anyone has a page open. Looking is free; only a due
        reading calls CloudWatch, in the background as when a page opens. Each look also asks AWS once whether the
        connection is still there (look_at_connection) and finds applies another
        process (tw-s3 apply) left cut short. at_once: look now too, as after a reading a restart cut short."""
        def run() -> None:
            wait = 0.0 if at_once else every_seconds
            while not stop.wait(wait):
                wait = every_seconds
                for look in (self.recover, *(() if DOOR.is_off() else (self.look_at_connection, self._stats))):
                    try:
                        self.with_request(look)()
                    except Exception:
                        pass    # the next look tries again; pages still show the last numbers
        t = threading.Thread(target=run, daemon=True, name="tw-s3-stats-timer")
        t.start()
        return t

    def look_at_connection(self) -> None:
        """The packaged service asks AWS who it is (the call Check again makes; it needs no permission and costs nothing), so
        a deleted role shows within minutes and not at the next page that needs AWS. Why it failed is kept by aws.py."""
        look = getattr(self.aws, "look_again", None)
        if self.nightly is not None and self.nightly.ready() and callable(look):
            with suppress(Exception):       # aws.py has noted a lost connection for the pages; other trouble passes
                look()

    def _refresh_later(self, buckets: list[dict[str, str]], metrics_on: list[str]) -> None:
        if DOOR.is_off():
            return
        with self._refresh_lock:
            if self._refreshing is not None and self._refreshing.is_alive():
                return
            self._refreshing = threading.Thread(target=self.with_request(self._refresh_stats), args=(buckets, metrics_on), daemon=True,
                                                name="tw-s3-stats")
            self._refreshing.start()

    def _refresh_stats(self, buckets: list[dict[str, str]], metrics_on: list[str]) -> dict[str, Any] | None:
        """Read the storage numbers now, keep them, and add them to the daily history (the first reading after an
        install reaches back history.BACKFILL_DAYS, so 90 days show at once). Held by a lock file meanwhile, so a
        restart during it is found (recover); the files are each written whole, so the last numbers stay."""
        try:
            self.state.room()
        except OSError:
            return None     # CloudWatch bills each number, and these could not be kept: the last ones stay
        held = ALIVE.hold(self.state.folder / READING_FILE)
        try:
            return self._read_stats(buckets, metrics_on)
        finally:
            if held is not None:
                held.release()

    def _read_stats(self, buckets: list[dict[str, str]], metrics_on: list[str]) -> dict[str, Any] | None:
        try:
            now = datetime.fromtimestamp(self.clock(), timezone.utc)
            prices = self.s.storage_prices
            daily = VIEW_ONLY.on(self)
            self._guarded()
            fresh = ST.collect(self.aws.cloudwatch, buckets, now, prices=prices, metrics_on=metrics_on)
            classes = fresh.pop("classes", {})
            hist = HISTORY.History(self.state.folder)
            if fresh["per_bucket"] and hist.needs_backfill():
                back = ST.collect(self.aws.cloudwatch, buckets, now, prices=prices, days=HISTORY.BACKFILL_DAYS)
                if not back["errors"] or daily and back["per_bucket"]:      # at View asked for once, whatever answered
                    with suppress(OSError):
                        GROWTH.keep_classes(self.state, back["classes"], back["daily"])
                        # The backfill is asked for again at the next reading.
                        hist.merge(back["daily"], {b["bucket"]: b["region"] for b in buckets},
                                   backfill_days=HISTORY.BACKFILL_DAYS)
        except Exception:
            return None     # no AWS just now: the last numbers, if any
        fresh["metrics_on"] = metrics_on
        if not fresh["per_bucket"]:
            with suppress(OSError):
                # Only the note of why is not kept; the page shows the last numbers.
                self.state.save_stats_problem(", ".join(sorted({e["error"] for e in fresh["errors"]})) or "no answer")
            return None     # CloudWatch did not answer in any region
        with suppress(OSError):     # the disk filled up meanwhile: shown now, read again later
            hist.merge(fresh["daily"], {b["bucket"]: b["region"] for b in buckets})
            GROWTH.keep_classes(self.state, classes, fresh["daily"])
            self._read_lens()
            if fresh["errors"] and daily:
                # Kept as today's reading all the same, or the regions that answered would be asked, and billed, again within
                # minutes. A region that did not answer keeps its last numbers.
                silent = {e["region"] for e in fresh["errors"]}
                last = ((self.state.stats() or {}).get("stats") or {}).get("per_bucket", {})
                fresh["per_bucket"].update({b["bucket"]: last[b["bucket"]] for b in buckets
                                            if b["region"] in silent and b["bucket"] in last})
            if not fresh["errors"] or daily:
                self.state.save_stats(fresh)
            if fresh["errors"]:
                self.state.save_stats_problem(", ".join(sorted({e["error"] for e in fresh["errors"]})))
        return fresh

    def _overview(self, person: Person | None = None) -> dict[str, Any]:
        TURN.take(self.state.folder)
        tone, line = self._check_tone()
        last, _ = self._last()
        r = (last or {}).get("result") or {}
        buckets = r.get("buckets", [])
        regions = sorted({b.get("region", "") for b in buckets})
        st = self._stats() or {}
        kept = self.state.stats()
        found_tips = self._tips(TIPS.tips(st or None, r, self.s, self.state.metrics_on())) if (st or r) else []
        hist = self._daily_history(st, buckets)
        now = datetime.fromtimestamp(self.clock(), timezone.utc)
        problem = self._empty_notice(last) if not buckets else None
        if problem and tone == "ok":
            tone, line = "attention", f"{problem['title']}. {problem['line']}"
        checks = self._health_checks(st)
        inputs = OV.Inputs(
            empty_notice=problem,
            result=r if last and last.get("result") else None, check_at=_when(last), history=hist, stats=st or None,
            stats_at=_when(kept) if st else None, stats_problem=self._stats_problem(), stats_cut=self.state.stats_problem() == CUT_SHORT, tips=found_tips, metrics_on=self.state.metrics_on(),
            activity=self.state.activity(),
            drift_since=self.state.drift_since(), hidden=self._hidden(buckets), timeline=self._timeline(),
            needs=self._needs_count(person, checks),
            now=now, tz=self.tz, budget=float(self.s.monthly_budget_dollars), metrics_price=self.s.request_metrics_cents_per_month / 100,
            metrics_offer=self.s.request_metrics_offer, metrics_can=self._offers("request-numbers"),
            prices_note=_prices_note(_unpriced(buckets)),
            new_action=self._new_action(), sample=self.sample, forgotten=self.forgotten(buckets, hist, now),
            forgotten_gone=not self._offers("access-logs"),
            exposure=self.exposure(buckets, last), account=GUARD.settings_account(self.s)[0],
            repair_action=_repair_action)
        board = OV.build(inputs)
        c = board["counts"]
        # Cards for consoles that do not draw the board yet (and Home's tool card): the same counts as the board.
        cards = [P.card("Buckets", c.buckets, details=", ".join(regions) or None,
                        context=(f"nothing wrong found in {c.ok}" if has_theirs(r) else f"{c.ok} as set up") if c.buckets else None)]
        if c.total_gb is not None:
            _, unit = OV.size(c.total_gb)
            series = [v for v in HISTORY.totals(hist, HISTORY.day_list(c.last_day, 30), only=c.measured) if v is not None]
            week = HISTORY.totals(hist, HISTORY.day_list(c.last_day, 8), only=c.measured)
            grow = week[-1] - week[0] if week[0] is not None and week[-1] is not None else None
            # Keep the Home headline compact and the trend in the same unit.
            divisor = OV.TB if unit == "TB" else 1
            if divisor != 1:
                series = [v / divisor for v in series]
            cards.insert(0, P.card("Total size", _round(c.total_gb / divisor), unit, series=series or None, tone=tone,
                                   context=f"{'+' if grow >= 0 else '−'}{OV.size_text(abs(grow))} this week" if grow is not None else None))
        if st:
            cost = HISTORY.totals(hist, [c.last_day], only=c.measured, field=2)[0] if c.last_day else None
            # The board's numbers (the history of the buckets measured on its day), so a bucket taken out since the
            # last reading is not counted here while the board leaves it out.
            objs = HISTORY.totals(hist, HISTORY.day_list(c.last_day, 30), only=c.measured, field=1) if c.last_day else []
            if objs and objs[-1] is not None:
                cards.append(P.card("Objects", int(objs[-1]), series=objs))
            if cost is not None:
                note = _prices_note(_unpriced(buckets))
                cards.append(P.card("Est. monthly cost", round(cost, 2), "$",
                                    details="Storage only, at list price" + (f"; {note}." if note else ".")))
        if found_tips:
            cards.append(P.card("Possible saving", TIPS.total(found_tips), "$",
                                context="Monthly estimate from " + OV.plural(len(found_tips), "tip")))
        found_sizes = LIMITS.sizes(st or None, r, self.s)
        size_over = LIMITS.over(found_sizes)
        if found_sizes:
            cards.append(P.card("Over size limit", len(size_over), of=len(found_sizes),
                                tone="attention" if size_over else "ok",
                                context=", ".join(a["bucket"] for a in size_over[:3]) or "all within their limits",
                                details="Buckets with a size limit; nothing is blocked."))
        cards[1:] = sorted(cards[1:], key=lambda card: CARD_ORDER.index(card["label"]) if card["label"] in CARD_ORDER else len(CARD_ORDER))

        activity = [P.event(a["at"], a["what"], tone=a.get("tone"), details=a.get("details"))
                    for a in self.state.activity()[-12:]]
        bar = [{"label": STATUS_TEXT.get(k, k), "value": v, "tone": STATUS_TONE.get(k, "attention")}
               for k, v in sorted(r.get("counts", {}).items())] or None
        doc = P.summary(self.s.menu_label or "S3", line, cards, bar, checks=checks, activity=activity, example=self.sample)
        doc["board"] = board["board"]
        doc["head"] = board["head"]
        # Problems first (overview_needs.py): the console draws Needs you above the board.
        whole = bool(r) and not (last or {}).get("error") and not r.get("errors") and not self._lost()
        said = NEEDS.clear(inputs, c, checks, whole)
        doc["needs_first"] = {"clear": said} if said else {}
        if c.buckets:
            per = MONTHS.folded(hist)      # once for the History card's 12 views (1,000 buckets: seconds otherwise)
            month_rows: dict[str, list[dict[str, Any]]] = {}     # and each metric's months once, not once a range

            def card(metric: str, span: str) -> dict[str, Any]:
                return MONTHS.card(hist, metric, span, per, month_rows)
            buttons = {"tip_button": self._tip_button, "forgotten_button": self._forgotten_button,
                       "exposure_button": self._exposure_button}
            d = NEEDS.build(inputs, board["board"], card, c, **buttons, folded=per)
            doc["board"] = d["board"]
            doc["line"] = d["line"]
            if d["check"]:
                doc["head"]["check"] = d["check"]
        self._warn_incomplete(doc["head"], c)
        doc["asks"] = self._asks(person or Person(id=""), checks)
        # With buckets the board has the scans among the health checks and Express One Zone under "Also in this account".
        if not c.buckets:
            doc["line"] += SCANS.summary(r.get("buckets", []))
        count = sum(b.get("kind") == "express" for b in r.get("buckets", []))
        if count and not c.buckets:
            doc["line"] += f" · {OV.plural(count, 'bucket')} on S3 Express One Zone (fastest, one data center)"
        doc["hero"] = self._hero(cards, line, 30 if c.total_gb is not None else 0)
        doc["timeline"] = self._timeline()
        return doc

    def _health_checks(self, st: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """The Overview's health checks, from what is kept (st: the storage numbers just read, when they were). Asks AWS
        nothing."""
        last, _ = self._last()
        r = (last or {}).get("result") or {}
        buckets = r.get("buckets", [])
        st = ((self.state.stats() or {}).get("stats") or {}) if st is None else st
        problem = self._empty_notice(last) if not buckets else None
        found_sizes = LIMITS.sizes(st or None, r, self.s)
        size_over = LIMITS.over(found_sizes)
        checks = []
        if self.state.outside_partial():
            checks.append(P.check("Outside changes", "attention",
                                  "AWS's change history (CloudTrail) is not complete. Some changes may be missing."))
        at = last["at"] if last and last.get("result") else None
        # Only buckets the check could read count (a gone bucket, or one with no readable recipe, is neither
        # as the recipe says nor differing).
        applicable = [b for b in buckets if b.get("status") not in ("missing", "unreadable", UNCHECKED)]
        not_read = len(buckets) - len(applicable)
        for label, settings in GUARDRAILS:
            read = [b for b in applicable if b.get("kind") != "express" or label not in ("Earlier versions kept", "Access log")]
            # A bucket Tidewater did not make is compared with no rules: only what the Exposure score looks at is known of it.
            theirs = [b for b in read if b.get("theirs")]
            read = [b for b in read if not b.get("theirs") or label in EXPOSED and "exposure" in b]
            if theirs and not read:
                continue
            # One taken over with settings of its own is not "as set up". Only what is known of this setting counts: a change since, or
            # what the Exposure score saw. Its other settings are no trouble, but no pass either.
            read, unknown = _judged(read, label, settings), len(read)
            if unknown and not read:
                checks.append(P.check(label, "idle", AS_FOUND.STATUS, at=read_at(applicable, at)))
                continue
            off = [b["bucket"] for b in read if any(_setting_is(d["setting"], settings) for d in b.get("differences", []))
                   or b.get("theirs") and not all(c["ok"] for c in EXPOSURE.checks(b["exposure"]) if c["key"] == EXPOSED[label])]
            if problem:
                checks.append(P.check(label, "idle", problem["title"]))
            elif applicable and not read:
                checks.append(P.check(label, "idle", "Not offered for high-speed buckets (S3 Express One Zone)", at=at))
            elif not read:
                checks.append(P.check(label, "idle", "No buckets made or adopted here to check" if not buckets else
                                      "No bucket could be read", at=at))
            elif off:
                checks.append(P.check(label, "attention",
                                      f"{len(off)} of {OV.plural(len(read), 'bucket')} " + (
                                          ("needs a look" if len(off) == 1 else "need a look") if theirs else
                                          "differs" if len(off) == 1 else "differ"), at=read_at(read, at),
                                      details=", ".join(off)))
            else:
                checks.append(P.check(label, "ok", all_as_recipe(len(read), any(map(own_settings, read))) +
                                      (f"; {not_read} not read" if not_read else ""), at=read_at(read, at)))
        # A saving tip is no failed check: it stands under Possible saving.
        if scan := _scan_check(buckets, at):
            checks.append(scan)
        if found_sizes:
            near = [a for a in found_sizes if a["state"] == "near"]
            detail = "; ".join(f"{a['bucket']}: {LIMITS.line(a)}, {a['state']}. The limit comes from the {a['source']}"
                               for a in found_sizes)
            if size_over:
                checks.append(P.check("Size limits", "attention", f"{len(size_over)} of {len(found_sizes)} over their "
                                      "limit" + (f", {len(near)} near it" if near else ""), details=detail))
            else:
                checks.append(P.check("Size limits", "ok", f"All {len(found_sizes)} within their limit"
                                      + (f"; {len(near)} near it" if near else ""), details=detail))
        return checks

    def _count_of(self, person: Person, checks: list[dict[str, Any]] | None = None) -> tuple[int, int]:
        """The one number of what needs this person, everywhere (header, Home, All accounts), and how many health checks need
        a look. What needs them: the open Needs you items, the number the console's own badge shows."""
        looks = sum(c["tone"] in ("attention", "broken") for c in (self._health_checks() if checks is None else checks))
        return len(self.needs(person, person.id)), looks

    def _daily_history(self, st: dict[str, Any], buckets: list[dict[str, Any]]) -> dict[str, Any]:
        """The daily history, with the kept reading's newest days added when it does not have them yet, and a zero for
        each bucket known to be empty (_empty_buckets)."""
        store = HISTORY.History(self.state.folder)
        hist = store.read()
        if st.get("daily") and (HISTORY.last_day(hist) or "") < max((d for b in st["daily"].values() for d in b), default=""):
            hist = store.merge(st["daily"], {n: pb.get("region", "") for n, pb in st.get("per_bucket", {}).items()})
        return self._with_empty(hist, st, buckets)

    def _with_empty(self, hist: dict[str, Any], st: dict[str, Any], buckets: list[dict[str, Any]]) -> dict[str, Any]:
        names = {b["bucket"] for b in buckets if b.get("status") != "missing"}
        empty, day = self._empty_buckets(st)
        return HISTORY.with_empty(hist, names, names & empty, day)

    def _empty_buckets(self, st: dict[str, Any]) -> tuple[set[str], str]:
        """The buckets known to hold nothing, and the report's day: S3's daily report (Storage Lens) lists them with
        nothing in them, and CloudWatch answered for them with no size at all. One source alone is not enough: a new
        bucket has no size yet either, and an old report says nothing about today."""
        report = self.state.lens().get("report") if self.s.storage_lens_report else None
        if not isinstance(report, dict) or not isinstance(report.get("empty"), list):
            return set(), ""
        day = report.get("day")
        today = datetime.fromtimestamp(self.clock(), timezone.utc).date()
        if not HISTORY._is_day(day) or (today - HISTORY._parse(day)).days > OV.LENS_LATE_DAYS:
            return set(), ""
        read = st.get("per_bucket") or {}
        return {n for n in report["empty"] if isinstance(n, str) and isinstance(read.get(n), dict)
                and read[n].get("size_gb") is None and not read[n].get("objects")}, day

    def _needs_count(self, person: Person | None = None, checks: list[dict[str, Any]] | None = None) -> int:
        """The header's "needs you", the same on every tab (_count_of)."""
        return self._count_of(person or Person(id=""), checks)[0]

    def _tab_inputs(self, person: Person | None = None) -> tuple[OV.Inputs, OV.Counts]:
        """What the Buckets and Regions tabs show above their rows, and the shared counts: the kept check, reading and
        history only. Unlike the Overview they never make the first storage reading, so they never wait on AWS."""
        TURN.take(self.state.folder)
        last, _ = self._last()
        result = (last or {}).get("result") or None
        kept = self.state.stats()
        st = (kept or {}).get("stats") or {}
        buckets = (result or {}).get("buckets", [])
        i = OV.Inputs(
            result=result, check_at=_when(last), history=self._daily_history(st, buckets), stats=st or None,
            stats_at=_when(kept) if st else None, stats_problem=self._stats_problem(),
            stats_cut=self.state.stats_problem() == CUT_SHORT, tips=[], metrics_on=[], activity=[], drift_since={},
            hidden=None, timeline=None, needs=self._needs_count(person),
            now=datetime.fromtimestamp(self.clock(), timezone.utc), tz=self.tz, budget=float(self.s.monthly_budget_dollars),
            sample=self.sample, repair_action=_repair_action, prices_note=_prices_note(_unpriced(buckets)))
        return i, OV.counts(i.result, i.history)

    def _tab_head(self, i: OV.Inputs, c: OV.Counts) -> dict[str, Any]:
        """The Overview's header pills, on a tab."""
        head = OV._head(i, c)
        if check := OVD.check_pill(i, c):
            head["check"] = check
        self._warn_incomplete(head, c)
        return head

    def _warn_incomplete(self, head: dict[str, Any], c: OV.Counts) -> None:
        """An incomplete check is an amber pill, never green and never red: the same on the Overview, Buckets and
        Regions. With drift, the drift and its repair plan stay first."""
        if lost := self._lost():
            head["check"] = {"text": "Not connected to AWS", "tone": "broken", "details": lost["words"]}
            at = (self._last()[0] or {}).get("at")
            head["fresh"] = {"text": f"Old: from {CS.when_text(at)}" if isinstance(at, str) else "Nothing read yet", "tone": "attention",
                             "details": "AWS can't be read now. This page shows what was read before."}
            return
        last, _ = self._last()
        partial = self.state.outside_partial()
        if not (partial or (last or {}).get("error") or ((last or {}).get("result") or {}).get("errors")
                or c.ok + len(c.drifted) < c.buckets):
            return
        warning = PARTIAL_TRAIL if partial else "Check incomplete"
        if c.drifted and head.get("check"):
            head["check"]["text"] += " · " + warning
        else:
            head["check"] = {"text": warning, "tone": "attention", "details": self._check_tone()[1]}

    # ------------------------------------------------------------ the Overview's buttons (nothing changes on a tap)

    def _offers(self, feature: str, region: str | None = None) -> bool:
        """Whether this install offers the feature: offered.py, the one list. An install made with tw-s3 setup
        offers every one."""
        return OFFERED.offered(self.s, feature, region)

    def _own_key(self, bucket: str) -> bool:
        """Whether the last check saw the bucket marked for a key of its own. Not known counts as yes."""
        marked = ((self.state.entry(bucket) or {}).get("tags") or {}).get(TAG_SENSITIVITY)
        return not isinstance(marked, str) or marked in self.s.kms_required

    def _tips(self, found: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The tips to show: not the one that ends in turning request numbers off, where that is not offered."""
        return found if self._offers("request-numbers") else [t for t in found if t.get("kind") != "request-metrics"]

    def _tip_button(self, t: dict[str, Any]) -> dict[str, Any] | None:
        name, kind = t.get("bucket"), t.get("kind")
        if not name or kind not in ("cold", "old-versions", "request-metrics"):
            return None
        plan = {"type": REQUEST_TYPE, "bucket": name, **ON_CARD, "savings_tip": kind}
        if kind == "request-metrics":
            plan.update(action="metrics", on=False)
            undo = "You can turn request numbers on again at any time."
        else:
            plan.update(action="storage")
            undo = ("If you stop the rule later, files it already moved stay in Infrequent Access." if kind == "cold" else
                    "Keeping earlier versions one day less permanently removes older copies. They cannot be restored.")
        return {"label": "Plan it", "action": P.action(f"tip-{kind}-{name}", "Plan it", plan=plan, undo=undo)}

    def _forgotten_button(self, name: str) -> dict[str, Any]:
        """A forgotten bucket's card: its Storage card, where a move to a cheaper class is a plan."""
        return {"label": "Plan it", "open": f"/v1/pages/buckets/{name}/storage"}

    def _exposure_button(self, x: dict[str, Any]) -> dict[str, Any] | None:
        """What lowers the score: the repair plan when the recipe puts it back, else the first bucket's access page."""
        found = x.get("buckets") or []
        if not found:
            return None
        if x.get("action") == "repair":
            return {"label": "Repair plan", "action": P.action(f"repair-{found[0]}", "Repair plan",
                                                               plan={"type": REQUEST_TYPE, "action": "fix", "bucket": found[0], **ON_CARD},
                                                               undo="Nothing changes until you confirm the plan.")}
        return {"label": "Review", "open": f"/v1/pages/buckets/{found[0]}/access"}

    def _charts(self, query: dict[str, str]) -> dict[str, Any]:
        """The Overview's charts over time (overview_d.charts_page), from the kept daily history. Asks AWS nothing."""
        TURN.take(self.state.folder)
        last, _ = self._last()
        r = (last or {}).get("result") or {}
        st = self._stats() or {}
        hist = self._with_empty(HISTORY.History(self.state.folder).read(), st, r.get("buckets", []))
        now = datetime.fromtimestamp(self.clock(), timezone.utc)
        inputs = OV.Inputs(result=r if last and last.get("result") else None, check_at=_when(last), history=hist,
                           stats=st or None, stats_at=None, stats_problem=None, tips=[], metrics_on=self.state.metrics_on(),
                           activity=self.state.activity(), drift_since={}, hidden=None, timeline=None, needs=0,
                           now=now, tz=self.tz)
        return OVD.charts_page(inputs, OV.counts(inputs.result, hist), st, query, example=self.sample)

    def _stats_problem(self) -> str | None:
        """Why the storage numbers cannot be read, in plain words (the role is behind, or CloudWatch refused)."""
        check = self.state._read(CS.ROLE_CHECK_FILE)
        check = check if isinstance(check, dict) else None
        adds = set((check or {}).get("adds") or [])
        needed = {"cloudwatch:GetMetricData", "cloudwatch:ListMetrics"} & adds
        if needed:
            return ("The storage numbers cannot be read. The tool's role in AWS is missing a permission (" + ", ".join(sorted(needed))
                    + "). Settings > S3 shows the change.")
        problem = self.state.stats_problem()
        if problem == CUT_SHORT:
            return ("The tool stopped while it was reading the storage numbers. It reads them again by itself. Until "
                    "then you see the last complete numbers.")
        if problem:
            return TR.explain(("AWS (CloudWatch) refused to give the storage numbers the last time. See the health "
                               "checks in Settings > S3."),
                              problem.split(", "))
        return None

    def _hidden(self, buckets: list[dict[str, Any]]) -> dict[str, Any] | None:
        """Old versions and unfinished uploads ({gb, dollars} each) from S3 Storage Lens's free daily report (read
        with the storage numbers, kept in the state folder). {"waiting": ...} while turned on but no report has come
        yet; {"off": why} when it is turned off or has nowhere to go. On by default: setup turns
        it on with the log bucket. Sample mode makes the figures up from its own profiles."""
        maker = getattr(self.aws, "hidden_cost", None)
        if maker:
            return maker([b["bucket"] for b in buckets])
        if not self.s.storage_lens_report:
            return {"off": "Turned off in the tool's settings"}
        if not self.s.access_log_buckets.get(LENS.lens_region(self.s)):
            if not self._offers("storage-report", LENS.lens_region(self.s)):
                return {"gone": True}       # nothing a person here can do about it: its tiles are not shown
            return {"off": "Needs a log bucket. Setup makes it."}
        lens = self.state.lens()
        report = lens.get("report")
        if not report:
            why = f" Last try: {lens['problem']}." if lens.get("problem") else ""
            return {"waiting": "S3 writes the first daily report within 48 hours of setup." + why}
        names = {b["bucket"] for b in buckets if b.get("status") != "missing"}
        out = {**LENS.totals(report.get("per_bucket") or {}, names), "day": report.get("day")}
        if report.get("cut"):
            out["cut"] = True
        elif isinstance(report.get("buckets"), list):     # a report kept by an older version has no bucket list
            out["not_in_report"] = sorted(names - set(report["buckets"]))
        return out

    def exposure(self, buckets: list[dict[str, Any]], last: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """The Exposure tile's numbers (exposure.summary) from the last check; None before any check. Asks AWS
        nothing."""
        if not last or not last.get("result"):
            return None
        return EXPOSURE.summary(buckets, EXPOSURE.weights(self.s), last.get("at") if isinstance(last.get("at"), str) else None)

    def history_card(self, metric: str = "data", span: str = "1y") -> dict[str, Any]:
        """The History card's months and stats (months.card) from the kept daily history. Asks AWS nothing."""
        return MONTHS.card(HISTORY.History(self.state.folder).read(), metric, span)

    def forgotten(self, buckets: list[dict[str, Any]], hist: dict[str, Any], now: datetime) -> dict[str, Any] | None:
        """The Forgotten tile's numbers (forgotten.summary) from what the nightly access-log pass kept; None when
        reading the access logs is turned off. Asks AWS nothing."""
        if not self.s.access_log_reads or not self._offers("access-logs"):
            return None
        return FORGOTTEN.summary(self.state.access_reads(), buckets, now, self.s.forgotten_after_days,
                                 FORGOTTEN.sizes_from(hist))

    def unused(self, person: Person) -> dict[str, Any]:
        """GET /v1/unused: the buckets nobody read, for Costs (not_in_use.py). The console passes it on, so it holds every
        name, whoever asks. From what is kept; asks AWS nothing."""
        from tidewater_toolkit.unused import same_as     # only a toolkit with this address calls this
        if not self.s.access_log_reads:
            return UNUSED.nothing("never", UNUSED.OFF)
        if not self._offers("access-logs"):
            return UNUSED.nothing("never", UNUSED.NO_LOGS)
        TURN.take(self.state.folder)
        last, _ = self._last()
        buckets = ((last or {}).get("result") or {}).get("buckets") or []
        return UNUSED.listed(same_as, self.s.plugin_id, self.state.access_reads(), buckets,
                             FORGOTTEN.sizes_from(HISTORY.History(self.state.folder).read()), self.s.forgotten_after_days,
                             (last or {}).get("account"))

    def grew(self, days: str = "") -> dict[str, Any]:
        """GET /v1/grew: the buckets that cost more than some days ago and why, for Costs (grew.py). From what is kept; asks AWS
        nothing."""
        TURN.take(self.state.folder)
        return GREW.for_costs(self, days)

    def unmanaged(self, person: Person, words: str = "", after: str = "") -> dict[str, Any]:
        """GET /v1/unmanaged: one part of a search in the buckets S3 does not manage (unmanaged.py). Only for somebody who may
        choose one. From what is kept; asks AWS nothing."""
        admins_only(person)
        TURN.take(self.state.folder)
        return self._unmanaged(words, after)

    def _unmanaged(self, words: str = "", after: str = "") -> dict[str, Any]:
        return UNMANAGED.search(self._last()[0], words, after, MARK.setup_marks(self.s))

    def _choose(self, name: str, query: dict[str, str], person: Person) -> dict[str, Any]:
        """Which bucket?, and why one of them can't be managed (choose.py). For somebody who may choose one."""
        admins_only(person)
        if not name:
            words = query.get("q", "").strip()
            again = {"key": "again", "label": CHOOSE.LOOK_AGAIN, "open": f"{CHOOSE.PAGE}?again=1", "in_place": True}
            may = CLEANUP._may_check(self)
            if query.get("again") and may:
                CLEANUP._check_again(self)
            return CHOOSE.picker(self._unmanaged(words, query.get("after", "")), words, query.get("after", ""), again if may else None)
        check_name(name)
        row = UNMANAGED.kept_row(self._last()[0], name)
        if query.get("again") or row["reason"] == UNMANAGED.NONE:
            row = self._look(row)[0]
        return CHOOSE.cannot(row)

    def _look(self, row: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """One bucket read now (choose.look), and what was read put into the kept list."""
        self._connected()
        try:
            now, found = CHOOSE.look(self.aws, self.s, self._account(), row)
        except PlanRefused:
            if self.sample and row["reason"] != UNMANAGED.NONE:     # the sample's made-up reasons have no bucket behind them
                return row, None
            raise
        except HttpError:
            raise
        except Exception as e:
            raise _read_trouble(e) from e
        if now.get("managed_by") not in self.s.marks:
            self.state.keep_unmanaged(now, found["tags"] if found else None)
        return now, found

    def _choose_form(self, bucket: str, person: Person, retention: list[dict[str, str]]) -> dict[str, Any]:
        """Manage a bucket you already have, filled from its own tags."""
        row, found = self._look(UNMANAGED.kept_row(self._last()[0], bucket))
        if row.get("managed_by") in self.s.marks:
            raise PlanRefused({"bucket": f"Tidewater manages {bucket} already. Open it on the Buckets page."})
        if found is None:
            title, because, _ = CHOOSE.reason(row)
            raise PlanRefused({"bucket": f"{title}. {because}"})
        owner = self._owner_field(person, required=True)
        mine = OWNERS.personal_start(person, owner.get("default"))
        return CHOOSE.form(self.s, self._account(), row, found, owner=owner, projects=known_projects(self.state.last_check()),
                           other=dict(PROJECT_OTHER) | {"help": "Lower-case letters, digits and dashes."},
                           personal=(mine or PERSONAL_PICK, f"{PERSONAL_LABEL} ({mine})" if mine else PERSONAL_LABEL),
                           retention=retention, client=self.aws.s3(row["region"]))

    def catalog(self, person: Person, after: str | None = None) -> dict[str, Any]:
        """GET /v1/catalog: one part of the list of every bucket S3 manages, for the Catalog tool (catalog_list.py). It holds
        every name, so only the console itself, which passes it on, or its admins get it. From what is kept; asks AWS nothing."""
        admins_only(person)
        try:
            if self.sample:
                return CATALOG.sample(self.s.plugin_id, parse_iso((self._last()[0] or {}).get("at") or iso(self.clock())), after)
            if DOOR.is_off():
                return CATALOG.nothing("never", CATALOG.OFF, after)
            if self.setup is not None and not self.setup.ready():
                return CATALOG.nothing("never", CATALOG.NOT_SET_UP, after)
            TURN.take(self.state.folder)
            last, _ = self._last()
            sizes = self._with_empty(HISTORY.History(self.state.folder).read(), (self.state.stats() or {}).get("stats") or {},
                                     ((last or {}).get("result") or {}).get("buckets") or [])
            return CATALOG.listed(self.s.plugin_id, last, sizes, after)
        except CATALOG.AnotherCheck as e:
            raise HttpError(409, "S3 has a newer list of its buckets now. Read it again from the start.") from e
        except CATALOG.NotAPart as e:
            raise HttpError(400, "The list for the catalog has no such part. Read it again from the start.") from e

    def tags_in_use(self) -> dict[str, Any]:
        """GET /v1/tags: the managed buckets' tags and how many have each value, for the console's list of tags (tags_in_use.py).
        From what is kept; asks AWS nothing."""
        if not self.sample and (DOOR.is_off() or self.setup is not None and not self.setup.ready()):
            return IN_USE.never()
        TURN.take(self.state.folder)
        return IN_USE.listed(self._last()[0], self.s)

    def _read_lens(self) -> None:
        """Read the newest Storage Lens report (only its folder; lens.ReportReader) when it is on. Errors are kept
        as a code, never raised: Hidden cost then says the last try failed."""
        if not self.s.storage_lens_report or not self.s.access_log_buckets.get(LENS.lens_region(self.s)) \
                or not hasattr(self.aws, "report_reader"):
            return
        try:
            account = self._account()
            region = LENS.lens_region(self.s)
            reader = self.aws.report_reader(region, LENS.destination(self.s), LENS.report_folder(self.s, account))
            report = LENS.read_report(reader, files_too=True)
            files = (report or {}).pop("files", {})
            self.state.save_lens_report(report)
            GROWTH.keep_report(self.state, report, files)
        except StateFolderError:
            pass
        except Exception as e:
            self.state.save_lens_report(None, problem=error_code(e) or type(e).__name__)

    def _hero(self, cards: list[dict[str, Any]], line: str, days: int) -> dict[str, Any]:
        """Home's lead card (contract section 4, hero): the Overview's first card (Total size with its trend
        and the check's tone, or Buckets before there are storage numbers), with the next cards as tiles."""
        first, rest = cards[0], cards[1:]
        hero = {k: first[k] for k in ("label", "value", "unit", "of", "tone", "series") if k in first}
        hero["tone"] = first.get("tone") or self._check_tone()[0]
        hero["line"] = " ".join(x for x in (None if self._lost() else first.get("context"), line) if x) or None
        if first.get("series"):
            hero["window"] = f"Daily, last {days} days"
        hero["tiles"] = [c for c in rest if c["label"] in HERO_TILES][:3] or None
        return {k: v for k, v in hero.items() if v is not None}

    def _bucket_history(self, name: str, last: dict[str, Any] | None,
                        entry: dict[str, Any] | None) -> list[dict[str, Any]]:
        """A bucket page's short history (contract: detail): the changes recorded for it and the last
        check's word on it, newest first, at most BUCKET_HISTORY. Records kept before the bucket was named in them
        are matched by their last word, the bucket's name."""
        out = []
        for a in self.state.activity():
            if a.get("kind") == "check":
                continue
            mine = a.get("bucket") == name if isinstance(a.get("bucket"), str) else a["what"].endswith(f" {name}")
            if mine:
                out.append(P.event(a["at"], a["what"], tone=a.get("tone"),
                                   details=a.get("details") if isinstance(a.get("details"), str) else None))
        # A bucket read again since then has the change itself in this list; what the check said of it is not kept.
        if last and entry and ("read_at" not in entry or entry.get("status") == UNCHECKED) and isinstance(last.get("at"), str):
            status = entry.get("status") or "unknown"
            words = AS_FOUND.STATUS if entry.get("theirs") and status == "ok" else STATUS_TEXT.get(status, status)
            out.append(P.event(last["at"], f"Nightly check: {words}",
                               tone=STATUS_TONE.get(status, "attention")))
        return sorted(out, key=lambda e: kept_seconds(e["at"]) or 0.0, reverse=True)[:BUCKET_HISTORY]

    def _timeline(self) -> dict[str, Any]:
        """Home's "Last 24 hours" (contract section 4, timeline): one lane for the nightly check, one for the
        recorded bucket changes. A span runs from when the work began to when it ended; older
        entries without a start, and very short work, are drawn TIMELINE_MIN_SECONDS long so they show."""
        now = self.clock()
        since = now - 24 * 3600
        spans: dict[str, list[dict[str, Any]]] = {"check": [], "change": []}
        for a in self.state.activity():
            try:
                to = parse_iso(a["at"])
                began = parse_iso(a["from"]) if a.get("from") else to
            except (KeyError, TypeError, ValueError):
                continue
            began = min(began, to - TIMELINE_MIN_SECONDS)
            if to <= since or began > now:
                continue
            kind = a.get("kind") or ("check" if str(a.get("what", "")).startswith(CHECK_WORDS) else "change")
            span = {"from": iso(began), "to": iso(to), "what": a.get("what", ""), "tone": a.get("tone")}
            spans.setdefault(kind, []).append({k: v for k, v in span.items() if v is not None})
        pid = self.s.plugin_id
        lanes = [{"key": f"{pid}-check", "label": "Nightly check", "ink": "teal",
                  "spans": sorted(spans["check"], key=lambda s: s["from"])},
                 {"key": f"{pid}-changes", "label": "Changes", "ink": "accent",
                  "spans": sorted(spans["change"], key=lambda s: s["from"])}]
        return {"title": "Last 24 hours", "lanes": lanes,
                "totals": [{"label": "Changes applied", "value": len(spans["change"])},
                           {"label": "Checks run", "value": len(spans["check"])}]}

    def _asks(self, person: Person, checks: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        """Home's questions card (contract section 4, asks): the header's count (_needs_count), in words."""
        n, looks = self._count_of(person, checks)
        if not n and not looks:
            return {"count": 0, "title": "Needs you", "line": "Nothing needs you.", "tone": "ok"}
        if not n:
            line = f"{looks} {'thing needs' if looks == 1 else 'things need'} a look: see Health checks."
        elif self._lost_item():
            line = f"{LOST_TITLE}." if n == 1 else f"{LOST_TITLE}, and {n - 1} more."
        else:
            line = "One question about your buckets." if n == 1 else f"{n} questions about your buckets."
        return {"count": n, "title": "Needs you", "tone": "attention", "line": line}

    def _org_on(self) -> bool:
        """All accounts is there when the settings list accounts or read them from AWS Organizations."""
        return bool(self.s.org_accounts) or self.s.org_accounts_from == ORG.FROM_ORGANIZATIONS

    def _org_listing(self, force: bool = False) -> ORG.Listing:
        """The accounts All accounts covers: the settings table, merged with AWS Organizations' list (kept, read
        again daily) when org_accounts_from is "organizations". Every page, form, plan and apply of a listed account comes
        through here, so a sign-in for another account than the settings' is refused before a list is read, kept or used."""
        named = GUARD.settings_account(self.s)[0]
        if named:
            self._account()
        return ORG.listing(self.s.org_accounts, self.s.org_accounts_from, self.state, self._read_org, self.clock,
                           self.s.org_refresh_hours, force=force, via=self.s.org_role_arn, named=named)

    def _read_org(self) -> list[dict[str, str]]:
        """AWS Organizations' account list, through the read-only role in the management account (org_role_arn;
        empty: the service's own sign-in). Sample mode's made-up AWS answers it itself."""
        if getattr(self.aws, "sample", False):
            return ORG.read_accounts(self.aws.client("organizations", ORG.REGION))
        access = AwsAccess(self.aws.profile, self.s.org_role_arn or None, **_endpoint(self.s))
        return ORG.read_accounts(access.client("organizations", ORG.REGION))

    def _member(self, label: str, number: str | None = None) -> BucketsTool:
        if number is None:
            accounts = self._org_listing().accounts if isinstance(label, str) else {}
            if not isinstance(label, str) or label not in accounts:
                raise PlanRefused({"account": "Choose a configured account"})
            number = accounts[label]
        role = f"arn:aws:iam::{number}:role/{self.s.role_name}"
        try:
            # Sample mode's made-up AWS has its own member accounts; it never switches to a real role.
            for_account = getattr(self.aws, "for_account", None)
            aws = for_account(number) if for_account else AwsAccess(self.aws.profile, role,
                                                                    **_endpoint(self.s))
            found = aws.account_id()
        except Exception as e:
            # Name the account and say why in plain words (a role refused, the sign-in run out), never the
            # error's details: the console shows this line as it is.
            raise _member_trouble(503, label, _account_words(e)) from e
        if found != number:
            raise _member_trouble(502, label, "the tool's role turned out to be in another account. Check org_accounts "
                                              "and role_name in the settings.")
        # Keep credentials and cached facts local to this request and account.
        settings = MARK.in_effect(replace(self.s, account_id=number, role_arn=role, org_accounts={},
                                          org_accounts_from=ORG.FROM_SETTINGS))
        state = self.state if role == self.s.role_arn else State(self.state.folder / "accounts" / number, clock=self.state.clock)
        member = BucketsTool(settings, aws, state, self.clock)
        member.who_lists = self.who_lists       # this tool lives for one request; the lists stay (their key has the account)
        if self._is_own(number):
            member.who_state = self.state       # one copy of the account's permissions, the one the nightly check reads anew
        return member

    def _is_own(self, number: str) -> bool:
        """Whether this is the account the service itself is signed in to."""
        try:
            return number == (self.s.account_id or self.aws.account_id())
        except Exception:  # noqa: BLE001 - not known now: the account keeps a copy of its own
            return False

    def _inventory(self, label: str, number: str | None = None) -> list[dict[str, str]] | str:
        """The account's buckets, or why they could not be listed (plain words, never AWS's details)."""
        try:
            member = self._member(label, number)
            return list_buckets(member.aws.s3(self.s.default_region))
        except Exception as e:
            # One unavailable role must not hide the other accounts or expose AWS errors.
            return getattr(e, "reason", None) or TR.words(e) or f"S3's list of buckets could not be read. {TR.UNKNOWN}"

    def _accounts(self) -> dict[str, Any]:
        rows = []
        failed = 0
        found = self._org_listing()
        listed = found.accounts
        accounts = len(listed)
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = pool.map(self.with_request(self._inventory), listed, listed.values())
        for label, buckets in zip(listed, results):
            if isinstance(buckets, str):
                failed += 1
                rows.append(P.row(label, label, ("The buckets could not be listed. Check that the tool's role works in "
                                                 "this account."), "broken", details=buckets))
                continue
            if not buckets:
                rows.append(P.row(label, label, "No buckets", "idle"))
            # By name within each account (a listing in pages, or a stand-in, may come out of order). Buckets in
            # every region are listed; a listing that does not say a bucket's region shows none (opening the
            # bucket finds it).
            for bucket in sorted(buckets, key=lambda b: b["name"]):
                name = bucket["name"]
                region = bucket.get("region")
                rows.append(P.row(f"{label}/{name}", name, label, "idle", details=region if isinstance(region, str) and region else None,
                                  open=f"/v1/pages/buckets/{quote(name, safe='')}?account={quote(label, safe='')}"))
        how = "Open a bucket made or adopted with Tidewater to see its settings and plan changes."
        if failed == accounts:
            line = (("The account could not be read. " if accounts == 1 else f"None of the {accounts} accounts could be read. ")
                    + "Check this computer's sign-in to AWS, and the tool's role in " + ("the account." if accounts == 1 else "each account."))
        elif failed:
            line = f"The buckets in {plural(accounts, 'account')}, read from AWS just now; {plural(failed, 'account')} could not be read. {how}"
        else:
            line = f"The buckets in {plural(accounts, 'account')}, read from AWS just now. {how}"
        if not accounts:
            line = "No accounts to read."
        for a in found.left_out:
            # Suspended and closed accounts: named, never read (their roles cannot be used).
            rows.append(P.row(f"left-out/{a['label']}", a["label"], f"{a['words']} in AWS Organizations; left out",
                              "idle", details=a.get("name") or None))
        if found.source == ORG.FROM_ORGANIZATIONS:
            line = f"{line} {ORG.summary_line(found)}"
        return P.list_page("All accounts", rows, line=line, empty="No accounts are set up.")

    def _list(self, person: Person | None = None) -> dict[str, Any]:
        last, _ = self._last()
        r = (last or {}).get("result") or {}
        rows = []
        names = _distinct_names(self._owner_names())
        self._fill_search_fields(r.get("buckets", []))
        # By name, as S3 lists them (an entry an apply added, or a hand-edited file, may be out of order). A blank
        # name opens no page and is left out; a name listed twice (a hand-edited or half-written file) is one row,
        # its last entry, as State.refresh keeps the newest.
        kept = {b["bucket"]: b for b in r.get("buckets", []) if b["bucket"].strip()}
        inputs, c = self._tab_inputs(person)
        ink = OVD.inks(inputs.history, c, [n for n, b in kept.items() if b.get("status") != "missing"])
        for name, b in sorted(kept.items()):
            # A bucket whose only trouble is its KMS key or its copies says so. Where the plan would have no steps there is no repair
            # button: the row opens the bucket's page, which names the cause.
            look = KEY_STATUS if KEYS.only(b) else COPIES_STATUS if COPIES.only(b) else \
                AS_FOUND.STATUS if b["status"] == "ok" and (b.get("as_found") or b.get("theirs")) else None
            act = _repair_action(name, "Repair bucket") if b["status"] == "differs" and not NO_STEPS.none_for(b) else None
            if b["status"] == "differs" and (whose := _only_old_keys(b)):
                act = P.action("remove-old-key", "Remove old key permission", plan={**self._old_key_remove(name, whose[0]), **ON_CARD},
                               undo="Give them access again with Add access if they need it.")
            bits = _search_bits(b, names)
            where = bits.get("facets", {})
            gone = b.get("status") == "missing"
            gb = TABS.size_words(TABS.bucket_gb(inputs.history, c, name))
            # The chip and the size beside the name, what it is for under it, then owner, environment and region.
            line = bits.get("line")
            size = {"rich": ROWS.rich([] if gone else [ROWS.figure("Size", gb)], where, ROWS.BUCKET_FACETS)}
            details = _list_details(b)
            rows.append({**P.row(name, name, look or CHIP_TEXT.get(b["status"], STATUS_UNKNOWN),
                                 STATUS_TONE.get(b["status"], "attention"), open=f"/v1/pages/buckets/{quote(name, safe='')}",
                                 action=act, details=details if details != where.get("region") else None),
                         **bits, **({"line": line} if line else {}), **({"ink": ink[name]} if name in ink else {}), **size})
        skipped = r.get("unmanaged_skipped", 0)
        if isinstance(skipped, int):        # its own log buckets are nobody's to choose
            skipped = max(0, skipped - len(UNMANAGED.log_buckets(UNMANAGED.sound(r.get("unmanaged")) or [], MARK.setup_marks(self.s))))
        others = ("no other buckets in the account" if not skipped else
                  "Tidewater doesn't manage 1 other bucket in this account, so it doesn't check it" if skipped == 1 else
                  f"Tidewater doesn't manage {skipped} other buckets in this account, so it doesn't check them")
        when = (f"the check at {CS.when_text(last['at'])}" if last and isinstance(last.get("at"), str) and last["at"].strip()
                else "the last check")
        # Buckets the check could not read at all (never read before, so not kept as unchecked rows): said, never
        # "no other buckets in the account" over an account whose buckets AWS refused or did not answer for.
        unread = [e for e in r.get("errors") or [] if isinstance(e, dict) and e.get("bucket") not in kept]
        # Refused tags count toward skipped. With no rows, distinguish them from known unmanaged buckets.
        if not rows and isinstance(r.get("refused"), list):
            refused = [e for e in r["refused"] if isinstance(e, dict) and isinstance(e.get("bucket"), str)]
            unread.extend(refused)
            skipped = max(0, skipped - len(refused))
        why = ""
        if unread:
            where = _regions_words(_error_regions({"errors": unread}))
            codes = sorted({(str(e.get("error") or "no answer"), str(e.get("region") or "")) for e in unread})
            others = (f"{plural(len(unread), 'other bucket')} could not be read" + (f" in {where}" if where else "")
                      + (f"; Tidewater doesn't manage {skipped} more, so it doesn't check {'it' if skipped == 1 else 'them'}" if isinstance(skipped, int) and skipped > 0
                         and not isinstance(skipped, bool) else ""))
            why = " " + " ".join(dict.fromkeys(TR.code_words(c, r) for c, r in codes))
        line = f"As of {when}; {others}.{why}" if last and last.get("result") else self._check_tone()[1]
        if (last or {}).get("daily_summary"):
            line = f"Results from {when} · {last['daily_summary']}. The list also shows changes made since then. {others[:1].upper() + others[1:]}.{why}"
        if last and last.get("result") and isinstance(last.get("error"), str) and last["error"].strip():
            # The latest check could not run; the list is the last full check's.
            line += f" The latest check could not run: {last['error'].strip()}"
        problem = self._empty_notice(last) if not rows else None
        empty = "Tidewater doesn't manage any buckets yet. Make one with New bucket."
        if problem:
            empty = f"{problem['title']}{'' if problem['title'].endswith('…') else '.'} {problem['line']}"
        # The console's search offers this page's buttons too, so the form is not here either while S3 is not connected.
        doc = P.list_page("Buckets", rows, line=line, actions=[self._new_action()] if self._is_on() else [], empty=empty)
        # Search and chips (contract section 4, "Search and filters"); older consoles ignore them.
        # The settings' environments in order, then any a bucket carries that the settings no longer list (one
        # taken out, or a tag set by hand), so every row's chip value can be picked.
        envs = [e for e in TAG_LIST.environments(self.s) if isinstance(e, str)]
        envs += sorted({e for r in rows if (e := r.get("facets", {}).get("environment")) and e not in envs}, key=lambda e: (OWNERS.sort_key(e), e))
        statuses = list(CHIP_TEXT.values()) + [s for s in (KEY_STATUS, COPIES_STATUS, STATUS_UNKNOWN,
                                                          *([AS_FOUND.STATUS] if any(b.get("theirs") for b in kept.values()) else [])) if any(r["status"] == s for r in rows)]
        doc.update(noun={"one": "bucket", "many": "buckets"},
                   search={"placeholder": "Search buckets by name, description, owner, region or tag"},
                   filters=[{"key": "status", "label": "Status", "values": statuses},
                            {"key": "environment", "label": "Environment", **({"values": envs} if envs else {})},
                            {"key": "region", "label": "Region"},
                            {"key": "owner", "label": "Owner"}])
        if any(b.get("kind") == "express" for b in kept.values()):
            for row in rows:
                row.setdefault("facets", {})["kind"] = kept[row["key"]].get("kind", "general")
            doc["filters"].append({"key": "kind", "label": "Kind", "values": ["general", "express"]})
        doc["head"] = self._tab_head(inputs, c)
        if board := ROWS.buckets_board(inputs, c):
            doc["board"] = board
        if self._is_on() and not VIEW_ONLY.on(self):     # at View the list has every bucket already
            others = MANAGE_LIST.Buckets(self.state, self.s)
            to_choose = others.of(MANAGE_LIST.OFF)       # not those that can't be chosen: the page behind the button would have nothing to tick
            if not rows and not problem and to_choose:
                doc.update(CHOOSE.none_yet())
            elif to_choose or others.state == "old":
                doc["links"] = [CHOOSE.link()]
        return doc

    def _fill_search_fields(self, buckets: list[Any]) -> None:
        """Entries kept before the list had search fields, and not checked since,
        have no tags, so the list showed no environment, description or tags for them
        (no nightly check had run to fill them in). Read each such bucket's tags once (GetBucketTagging, which the
        check already uses), keep them in the last check and show them. One that cannot be read stays as it was;
        the next check fills it in."""
        old = [b for b in buckets if isinstance(b, dict) and isinstance(b.get("bucket"), str) and "tags" not in b
               and b.get("status") != "missing"]
        if not old:
            return
        try:
            account = self._account()
        except HttpError:
            # No account just now: the list shows as before, and the next look tries again (the docstring).
            return

        def read(b: dict[str, Any]) -> dict[str, str] | None:
            try:
                return bucket_tags(self.aws.s3(b.get("region") or self.s.default_region), b["bucket"], account)
            except Exception:
                # The docstring: one that cannot be read stays as it was; the next check fills it in.
                return None
        with ThreadPoolExecutor(max_workers=8) as pool:
            found = list(pool.map(self.with_request(read), old))
        for b, tags in zip(old, found):
            if tags is not None:
                fields = search_fields(tags)
                with suppress(OSError):     # shown now, looked up again next time
                    self.state.fill_search_fields(b, fields)
                b.update(fields)

    def _owner_names(self) -> dict[str, str]:
        """Owner tag -> the name people know it by, on every page (owners.owner_names). Never waits on AWS: live, the kept
        Identity Center list only (sample mode reads its made-up one)."""
        directory = None
        if self.s.owner_directory == DIRECTORY.IDENTITY_CENTER:
            directory = self._directory() if self.sample else DIRECTORY.cached(self.state)
        return OWNERS.owner_names(self.s, directory)

    def _owner_fact(self, tag: Any) -> dict[str, Any]:
        """The Owner line of a bucket's page."""
        return P.fact("Owner", self._owner_names().get(tag, tag) if isinstance(tag, str) and tag else PW.NOT_TAGGED)

    def _theirs(self, tags: dict[str, str]) -> bool:
        """Whether a bucket is one Tidewater did not make or take over."""
        return tags.get(TAG_MANAGED_BY) not in self.s.marks

    def _shows(self, tags: dict[str, str]) -> bool:
        """Whether the pages show a bucket with these tags: at View every one, else only the managed ones."""
        return not self._theirs(tags) or VIEW_ONLY.on(self)

    def _reach(self, doc: dict[str, Any]) -> dict[str, Any]:
        """REACH.for_pages, without the note that a bucket is not managed: at View that is no news."""
        doc = REACH.for_pages(doc)
        return {**doc, "notes": [n for n in doc["notes"] if n != REACH.NOT_MANAGED]}

    def _read_bucket(self, name: str, account: str) -> tuple[str, Any, dict[str, Any]]:
        """(region, S3 client, settings) of a bucket as S3 has it now. A high-speed bucket is not found by its name alone: the last
        check says its region."""
        if is_express(name):
            region = str((self.state.entry(name) or {}).get("region") or "")
            if not region:
                raise NotFound("Run a check to read this directory bucket.")
            client = self.aws.s3(region)
            return region, client, express.describe(client, self.aws.client("s3control", region), name, region, account)
        return self._describe(name, account)

    def _describe(self, name: str, account: str, read: Callable[[Any, str, str], Any] | None = None) -> tuple[str, Any, Any]:
        """(region, S3 client, what read gives: its settings when no other read is named) of a bucket found by its name."""
        region, client = locate(self.aws.s3, self.s, name, account)
        return region, client, (read or describe)(client, name, account)

    def _found(self, name: str, read: Callable[[str, str], tuple[str, Any, Any]], account: str | None = None) -> tuple[str, str, Any, Any]:
        """(account, region, S3 client, what was read) for a page of one bucket. Every page that starts with this read says the
        same when it fails: no such bucket, another account's, or why AWS did not answer. A bucket's first page
        (_detail) does not use it, as it falls back on the last check. account: when the caller looked it up; a failure
        of that look is then the caller's."""
        try:
            account = self._account() if account is None else account
            return account, *read(name, account)
        except HttpError:   # the account could not be found, or S3 is off for now: why, in plain words
            raise
        except PlanRefused as e:
            raise _locate_refused(name, e) from e
        except Exception as e:
            if error_code(e) == "NoSuchBucket":
                raise NotFound(f"no bucket {name!r}; check the name on the Buckets page") from e
            raise _read_trouble(e) from e

    def _must_show(self, name: str, tags: dict[str, str]) -> None:
        """The refusal for a bucket the pages do not show."""
        if not self._shows(tags):
            not_managed(name)

    def _size_facts(self, name: str) -> list[dict[str, Any]]:
        """How big the bucket is, from CloudWatch's last kept reading; nothing before the first one."""
        kept = (self.state.stats() or {}).get("stats", {}).get("per_bucket", {}).get(name)
        if kept is None:
            return []
        empty, day = self._empty_buckets({"per_bucket": {name: kept}})
        if name in empty:
            return [P.fact("Size", OV.size_text(0), details=f"Empty in S3's daily report of {day}"),
                    P.fact("Objects", OV.plural(0, "object"))]
        return [P.fact("Size", OV.size_text(kept["size_gb"]) if kept.get("size_gb") is not None else "not known yet",
                       details=f"empty since {kept['empty_since']}: S3 reports no size for an empty bucket"
                       if kept.get("empty_since") else "CloudWatch, once a day"),
                P.fact("Objects", OV.plural(kept["objects"], "object") if kept.get("objects") is not None else "not known yet")]

    def _high_speed_theirs(self, name: str) -> dict[str, Any] | None:
        """The page of a high-speed bucket Tidewater did not make: its settings, what was checked and who can open it. None when they
        can't be read now (an older role may not); the page then shows the last check, as before."""
        try:
            account = self._account()
            region, _, found = self._read_bucket(name, account)
        except Exception:  # noqa: BLE001 - the last check is shown
            return None
        tags = found["tags"]
        if not (self._theirs(tags) and self._shows(tags)):
            return None
        key, key_facts = self._key_facts(found, region, account)
        key = KEYS.of_kind(key, "directory")
        broken = KEYS.counts(key, None)
        encryption, details = ENC.form_words(found["encryption"]), ENC.bucket_words(found["encryption"])[1]
        facts = [P.fact("Region", region), P.fact("Kind", "S3 Express One Zone"),
                 P.fact("Zone", name.split("--")[-2], "the one data center that keeps it"),
                 self._owner_fact(tags.get(TAG_OWNER)), P.fact("Sensitivity", tags.get(TAG_SENSITIVITY) or PW.NOT_TAGGED),
                 P.fact("Encryption", encryption, details=details),
                 *([P.fact(KEYS.SETTING, f"{key.says}.", details=key.fix)] if key is not None and key.says else key_facts),
                 *[f for f in STORAGE.card_theirs(found, region, None)["facts"] if f["label"] != "Region"],
                 P.fact(*REACH.size_fact(found, self.s)),
                 # Without the pointer to the page of its access points, which this bucket does not have here.
                 *[{**f, "details": f["details"].replace(f" {WHY.POINTS}", "")} if f.get("details") else f for f in
                   self._reach_facts(found, name, region, account, ACL.read_acl(None, name, account, found))],
                 P.fact(*NO_EXPRESS_POINTS), *self._size_facts(name)]
        doc = P.detail(name, facts, status=KEY_STATUS if broken else AS_FOUND.STATUS, tone="attention" if broken else "ok",
                       details="Private, no ACLs or versioning.")
        doc["links"] = [x for x in self._links(name, region) if x["key"] in ("storage", "who")]
        return doc

    def _detail(self, name: str, label: str = "", person: Person | None = None) -> dict[str, Any]:
        entry = self.state.entry(name)
        if is_express(name):
            if not entry:
                raise NotFound("Run a check to read this directory bucket.")
            if entry.get("theirs") and (doc := self._high_speed_theirs(name)) is not None:
                return doc
            return P.detail(name, [P.fact("Kind", "S3 Express One Zone"), P.fact("Region", entry["region"]),
                                   P.fact("Zone", name.split("--")[-2], "the one data center that keeps it"),
                                   self._owner_fact(entry.get("owner")),
                                   P.fact("Last check", PW.as_set_up(str(entry.get("message") or PW.NOT_KNOWN)),
                                          ", ".join(d["setting"] for d in entry.get("differences", [])) or None)],
                            details="Private, no ACLs or versioning. " + express.NO_EMPTY,
                            actions=[P.action("delete", "Delete (empty buckets only)", confirm_name=name,
                                     plan={"type": REQUEST_TYPE, "action": "delete", "bucket": name, **ON_CARD},
                                     undo="Cannot be undone.")])
        facts: list[dict[str, Any]] = []
        theirs = bool((entry or {}).get("theirs"))
        read_problem = None
        read_details: str | None = None      # read_problem, then the AWS answer's request ID and time
        tone, status = "idle", "Not read"
        unread: BaseException | None = None
        try:
            account = self._account()
            region, client = locate(self.aws.s3, self.s, name, account)
            found = describe(client, name, account)
        except (HttpError, PlanRefused) as e:
            if entry is None and isinstance(e, HttpError):
                raise   # the account could not be found: why in plain words, not "no managed bucket"
            if entry is None:
                # A bucket this sign-in may not read, or a name S3 no longer takes, says so; only one that is not
                # there is "no managed bucket".
                trouble = _locate_refused(name, e) if isinstance(e, PlanRefused) else None
                if trouble is not None and trouble.status == 403:
                    raise trouble from e
                raise NotFound(f"no managed bucket {name!r}; check the name on the Buckets page") from e
            read_problem = TR.words(e)
            read_details = TR.with_case(read_problem, e)
            found, region = None, entry.get("region", "")
        except Exception as e:
            read_problem = TR.words(e)
            read_details = TR.with_case(read_problem, e)
            if error_code(e) == "NoSuchBucket" and entry is None:
                raise NotFound(f"no bucket {name!r}; check the name on the Buckets page") from e
            if entry is None and read_problem:
                raise _read_trouble(e) from e
            unread = e
            found, region = None, entry.get("region", "") if entry else ""
        if label and found is None and entry is None:
            # Why, in plain words (AWS busy, no answer in time, no network); it said "through the account role"
            # whatever the cause.
            if unread is not None:
                raise _read_trouble(unread) from unread
            raise HttpError(502, "Could not read this bucket through the account role; check the account's role in "
                                 "Settings > S3, then reload")
        if found is not None:
            tags = found.get("tags", {})
            theirs = self._theirs(tags)
            if not self._shows(tags):
                if label:
                    return P.detail(name, [P.fact("Account", label), P.fact("Region", region)],
                                    status="Unmanaged", tone="idle", details="Adopt from the command line first.")
                not_managed(name)
            encryption, encryption_details = ENC.form_words(found.get("encryption")), ENC.bucket_words(found.get("encryption"))[1]
            key, key_facts = self._key_facts(found, region, account)
            scope = tags.get(TAG_SCOPE, "")
            facts += [self._owner_fact(tags.get(TAG_OWNER)),
                      *([P.fact("For", f"project {tags.get(TAG_PROJECT) or PW.NOT_TAGGED}" if scope == "project" else "personal")]
                        if scope else []),
                      *([P.fact("Description", tags[TAG_DESCRIPTION])] if tags.get(TAG_DESCRIPTION) else []),
                      *([P.fact("Purpose", tags[TAG_PURPOSE])] if tags.get(TAG_PURPOSE) else []),
                      P.fact("Sensitivity", tags.get(TAG_SENSITIVITY) or PW.NOT_TAGGED),
                      # Read from Tidewater's own tags, so nothing is known of them where it did not write those.
                      *([] if theirs else [
                          P.fact("Objects kept", PW.days_text(tags.get(TAG_RETENTION))),
                          P.fact("Storage class", STORAGE.describe_tag(tags.get("TwTransitions", "")) or "Standard only",
                                 details="moves, earlier versions and unfinished uploads: the Storage card"),
                          P.fact("Folders", PW.folders_text(tags.get(TAG_FOLDERS, "")))]),
                      *([P.fact("Tags kept by AWS", SYSTEM.listed(aws_tags),
                                details="AWS or one of its services set these; no one else can change them, and they take "
                                        "none of the 50 tags")] if (aws_tags := SYSTEM.kept_by_aws(tags)) else []),
                      P.fact("Encryption", encryption, details=encryption_details),
                      *key_facts,
                      P.fact("Object ownership", *ACL.ownership_words(found.get("object_ownership"))),
                      P.fact("Access logging", "on" if found.get("logging") else "off"),
                      *([P.fact("Malware scanning", *_scan_words(tags.get("TwScan", ""), entry, OFFERED.scans(self.s)))]
                        if not theirs and (tags.get("TwScan") or self._offers("malware-scanning")) else []),   # off, its words name the button
                      *([] if theirs else [P.fact("Network", NET.describe_rule(tags, found.get("policy"), bucket=name,
                                                                              account=account, settings=self.s),
                                                  details="where requests may come from")]),
                      P.fact(*REACH.size_fact(found, self.s))]
            try:
                metrics = request_metrics_on(client, name, account)
            except Exception:
                # The kept answer is shown when S3 gives none.
                metrics = name in self.state.metrics_on()
            cost = f"${self.s.request_metrics_cents_per_month / 100:.2f}"
            facts.append(P.fact("Request metrics", "on" if metrics else "off",
                                details=f"up to about {cost} a month while on" if metrics else None))
            # A part that could not be read says why as its value; the AWS answer's request ID and time go at the end of
            # its details, for a support case (TR.with_case).
            backup_details: str | None = "AWS Backup; restores are made there"
            try:
                backup = describe_backup(find_backup(self.aws.client("backup", region), name))
            except Exception as e:
                backup, backup_details = TR.why(e), TR.with_case(backup_details, e)
            facts.append(P.fact("Backups", backup, details=backup_details))
            cors_details = "websites that may reach the bucket from a browser"
            risks: list[str] = []
            try:
                rules = cors_rules(client, name, account)
                cors = describe_cors(rules)
                risks = cors_risks(rules, self.s)
                if warning := cors_warning(rules):
                    cors_details = f"{warning} These are the {cors_details}."
            except Exception as e:
                cors, cors_details = TR.why(e), TR.with_case(cors_details, e) or cors_details
            facts.append(P.fact("CORS", cors, details=cors_details))
            if risks:
                facts.append(P.fact("CORS too wide", " ".join(risks), details=RISKS_END))
            copies_details = f"S3 copies new objects to another {'' if theirs else 'managed '}bucket"
            copy_facts: list[dict[str, Any]] = []
            copies_broken = False
            try:
                config = replication(client, name, account)
                copies = describe_replication(config)
                copies_details = replication_details(config, name, ENC.uses_kms(found.get("encryption")))
                copies_broken, copy_facts, more = self._copy_facts(config, found, name, region, account)
                copies_details = " ".join([copies_details.rstrip(), *more])
                if theirs:
                    copies_details = copies_details.replace("another managed bucket", "another bucket")
            except Exception as e:
                copies, copies_details = TR.why(e), TR.with_case(copies_details, e) or copies_details
            facts += [P.fact("Replication", copies, details=copies_details), *copy_facts]
            sends_details = "messages S3 sends when objects change"
            try:
                config = notifications(client, name, account)
                targets = target_states(self.aws.client, config, account, self.with_request)
                sends = describe_notifications(config, targets, account)
                sends_details = notification_details(config, targets, account)
            except Exception as e:
                sends, sends_details = TR.why(e), TR.with_case(sends_details, e) or sends_details
            facts.append(P.fact("Event notifications", sends, details=sends_details))
            for title, read_setting in (("Requester Pays", PAYS.requester_pays),
                                        ("Transfer acceleration", lambda c, n, a: PAYS.acceleration(c, n, a, region))):
                try:
                    value, more = read_setting(client, name, account)
                except Exception as e:
                    value, more = TR.why(e), TR.with_case(None, e)
                facts.append(P.fact(title, value, details=more))
            tiers_details = "Intelligent-Tiering objects archived after days unread"
            try:
                archives = tiering_configs(client, name, account)
                tiers = describe_tiering(archives)
                tiers_details = tiering_details(archives, tags, region)
            except PlanRefused as e:
                tiers = e.problems["bucket"]
            except Exception as e:
                tiers, tiers_details = TR.why(e), TR.with_case(tiers_details, e) or tiers_details
            facts.append(P.fact("Archive tiers", tiers, details=tiers_details))
            inventory_details = "S3's scheduled lists of objects"
            report_facts: list[dict[str, Any]] = []
            reports_broken = False
            try:
                lists = inventory_configs(client, name, account)
                inventory = describe_inventory(lists)
                reports_broken, report_facts, more = self._report_facts(lists, client, name, region, account)
                inventory_details = ". ".join([inventory_details, *more])
            except PlanRefused as e:
                inventory = e.problems["bucket"]
            except Exception as e:
                inventory, inventory_details = TR.why(e), TR.with_case(inventory_details, e) or inventory_details
            facts += [P.fact("Inventory", inventory, details=inventory_details), *report_facts]
            home = LENS.lens_region(self.s)
            report_case: str | None = None
            try:
                report = LENS.describe_report(LENS.current(self.aws.client("s3control", home), account))
            except Exception as e:
                report, report_case = TR.why(e), TR.with_case(None, e)
            details = f"This tool's account report in {home}"
            if not self.s.storage_lens_report:
                details += ". Reading reports is off in settings."
            elif not self.s.access_log_buckets.get(home) and self._offers("storage-report", home):
                details += ". Set up the access-log bucket to read reports."
            if report_case:
                details = f"{details.rstrip('.')}. {report_case}"
            facts.append(P.fact("Storage Lens", report, details=details))
            protection = PROTECTION.detail_facts(client, name, account, found)
            facts += protection
            if TAG_EMPTYING in tags and not theirs:
                facts.append(P.fact("Emptying", f"S3 is emptying it, since {tags[TAG_EMPTYING]}",
                                    details="lifecycle removes every object, earlier version and delete marker within a "
                                            "few days; delete the bucket once it is empty"))
            facts += self._reach_facts(found, name, region, account, ACL.read_acl(client, name, account, found))
            diffs = [] if theirs else self._live_differences(name, region, tags, account, found)
            tone = "attention" if diffs else "ok"
            as_found = 0 if theirs else self._as_found(name, region, tags, account, found)
            status = STATUS_TEXT["differs"] if diffs else AS_FOUND.STATUS if theirs or as_found else STATUS_TEXT["ok"]
            if as_found:
                facts.append(P.fact("Settings", AS_FOUND.words(as_found).rstrip("."), details="Nothing changes until you choose to. You see each change first."))
            if KEYS.counts(key, RK.named_as(self.s, region, (found.get("encryption") or {}).get("kms_key"))) and not diffs:
                tone, status = "attention", KEY_STATUS
            elif copies_broken and not diffs:
                tone, status = "attention", COPIES_STATUS
            elif reports_broken and not diffs:
                tone, status = "attention", REPORTS_STATUS
            facts += [P.fact(f"Differs: {d['setting']}", "no longer matches your rules",
                             details=PW.as_set_up(difference_text(d))) for d in diffs]
        elif entry is not None:
            tone, status = STATUS_TONE.get(entry["status"], "attention"), STATUS_TEXT.get(entry["status"], entry["status"])
            facts.append(P.fact("Read", "could not read it just now; showing the last check", details=read_details))
            facts += [P.fact(f"Differs: {d['setting']}", "no longer matches your rules",
                             details=PW.as_set_up(difference_text(d))) for d in entry.get("differences", [])]
        facts += self._size_facts(name)
        stats_doc = (self.state.stats() or {}).get("stats")
        tagged = LIMITS.parse_limit(found["tags"].get(LIMITS.TAG_SIZE_LIMIT)) if found is not None and not self._theirs(found["tags"]) else None
        limit, source = LIMITS.limit_for(name, {"size_limit_gb": tagged} if found is not None else entry, self.s)
        if limit:
            sized = LIMITS.sizes(stats_doc, {"buckets": [{"bucket": name, "size_limit_gb": limit}]}, self.s)
            facts.append(P.fact("Size limit", f"{limit:,} GB" + (f": {LIMITS.line(sized[0])}, {sized[0]['state']}"
                                                                if sized else ""),
                                details=f"from the {source}; over it the Overview and Needs you say so, nothing "
                                        "is blocked"))
        elif not VIEW_ONLY.on(self):        # its words name the button that sets one
            facts.append(P.fact("Size limit", "none", details=NO_LIMIT))
        for t in self._tips(TIPS.tips(stats_doc, {"buckets": [entry]} if entry else None, self.s, self.state.metrics_on())):
            if t["bucket"] == name:
                facts.append(P.fact("Savings tip", f"{t['title']}: up to ${t['saving']:.2f} a month",
                                    details=f"{t['why']} How: {t['how']}"))
        facts.insert(0, P.fact("Region", region))
        last, _ = self._last()
        history = self._bucket_history(name, last, entry)
        actions = [P.action("change", "Change settings", form=f"/v1/forms/{REQUEST_TYPE}_change?bucket={name}")]
        if (tone == "attention" and status not in (KEY_STATUS, COPIES_STATUS, REPORTS_STATUS)   # no repair plan of this bucket mends those
                and not (found is not None and AS_FOUND.TAG in found["tags"])
                and not (found is None and entry is not None and NO_STEPS.none_for(entry))):    # nor, not read now, what the last check found
            actions.append(P.action("repair", "See the repair plan",
                                    plan={"type": REQUEST_TYPE, "action": "fix", "bucket": name, **ON_CARD}))
        if found is not None and (metrics or self.s.request_metrics_offer) and self._offers("request-numbers"):
            cost = f"${self.s.request_metrics_cents_per_month / 100:.2f}"
            actions.append(
                P.action("metrics-off", "Turn off request metrics",
                         plan={"type": REQUEST_TYPE, "action": "metrics", "bucket": name, **ON_CARD, "on": False},
                         undo="You can turn them on again at any time.") if metrics else
                P.action("metrics-on", "Turn on request metrics",
                         plan={"type": REQUEST_TYPE, "action": "metrics", "bucket": name, **ON_CARD, "on": True},
                         undo=f"Costs up to about {cost} a month; you can turn them off at any time to stop it."))
        if found is not None and TAG_EMPTYING in found.get("tags", {}):
            actions.append(P.action("empty-stop", "Stop emptying",
                                    plan={"type": REQUEST_TYPE, "action": "empty", "bucket": name, **ON_CARD,
                                          "fields": {"stop": "yes"}},
                                    undo="What S3 removed already is gone; the rest is kept."))
        elif found is not None:
            actions.append(P.action("empty", "Empty (S3 removes everything)",
                                    plan={"type": REQUEST_TYPE, "action": "empty", "bucket": name, **ON_CARD},
                                    confirm_name=name,
                                    undo="What S3 removes cannot be brought back; you can stop it to keep what is left."))
        actions.append(P.action("delete", "Delete (empty buckets only)",
                                plan={"type": REQUEST_TYPE, "action": "delete", "bucket": name, **ON_CARD},
                                confirm_name=name, undo="Cannot be undone; the name becomes free for anyone."))
        if found is not None:
            if AS_FOUND.TAG in found["tags"]:
                actions.insert(1, P.action("adopt", AS_FOUND.SEE_CHANGES, plan={"type": REQUEST_TYPE, "action": "adopt", "bucket": name, **ON_CARD},
                                           undo="Nothing changes until you choose to. You see each change first."))
            actions.append(P.action(STOP.ACTION, "Stop managing", plan={"type": REQUEST_TYPE, "action": STOP.ACTION, "bucket": name, **ON_CARD},
                                    undo="The bucket and its files stay in AWS. " + STOP.AGAIN))
            actions.append(P.action("notify", "Set event notifications", form=f"/v1/forms/{REQUEST_TYPE}_notify?bucket={name}"))
            if self._offers("backups"):
                actions.append(P.action("backup", "Set backups", form=f"/v1/forms/{REQUEST_TYPE}_backup?bucket={name}"))
            actions.append(P.action("cors", "Set browser access (CORS)", form=f"/v1/forms/{REQUEST_TYPE}_cors?bucket={name}"))
            if self._offers("malware-scanning"):
                actions.append(P.action("scan", "Set malware scanning", form=f"/v1/forms/{REQUEST_TYPE}_scan?bucket={name}"))
                if SCAN_DENY in tags and not label:
                    actions.append(P.action("open-marked", MARKED.STOP_LABEL,
                                            plan={"type": REQUEST_TYPE, "action": "scan", "fields": {"choice": MARKED.OPEN}, **ON_CARD},
                                            undo="Nothing changes until you confirm the plan."))
            actions.append(P.action("network", "Set network-only access",
                                    form=f"/v1/forms/{REQUEST_TYPE}_network?bucket={name}"))
            if self._offers("replication"):
                actions.append(P.action("replicate", "Set replication", form=f"/v1/forms/{REQUEST_TYPE}_replicate?bucket={name}"))
            actions.append(P.action("tiering", "Set archive tiers", form=f"/v1/forms/{REQUEST_TYPE}_tiering?bucket={name}"))
            if self._offers("inventory-reports", region):
                actions.append(P.action("inventory", "Set inventory reports",
                                        form=f"/v1/forms/{REQUEST_TYPE}_inventory?bucket={name}"))
            actions.append(P.action("limit", "Set a size limit", form=f"/v1/forms/{REQUEST_TYPE}_limit?bucket={name}"))
            if PROTECTION.offer_lock(found, protection):
                actions.append(P.action("lock", "Turn on object lock", form=f"/v1/forms/{REQUEST_TYPE}_lock?bucket={name}"))
            # Grants are added and removed on the Access card (links); here they are listed only.
            try:
                kept = self._directory_kept()
                for g in [] if theirs else grants(tags):
                    facts.append(P.fact("Access", self._grant_line(g, kept), details=g.value))
            except PlanRefused:
                facts.append(P.fact("Access", "Invalid grant tags"))
        if label:
            facts.insert(0, P.fact("Account", label))
            _for_account(actions, label)
        doc = P.detail(name, facts, status=status, tone=tone, history=history, actions=actions, details=name)
        if region:
            doc["links"] = self._links(name, region, label)
            if theirs:      # an export writes down what Tidewater set up
                doc["links"] = [x for x in doc["links"] if x["key"] != "export"]
            if MFA.is_on(found):
                doc["links"].append({"key": "mfa-delete", "label": STEPS.MFA_TITLE, "open": STEPS.mfa_address(name, label),
                                     "details": "the steps on AWS, for the account's root user"})
        return doc

    # ------------------------------------------------------------ steps on AWS (aws_steps.py)

    def _number_for(self, person: Person | None) -> str:
        """The account's number for a page of steps: an admin's only, and "" when it is not known just now."""
        if not is_admin(person):
            return ""
        try:
            return self._account()
        except Exception:  # noqa: BLE001 - the steps are right without it; the console says the account in words
            return ""

    def _mfa_delete(self, name: str, query: dict[str, str], person: Person, label: str = "") -> dict[str, Any]:
        """How to turn off MFA delete; the bucket's own page once it is off (Check it now asks with check=1)."""
        account, region, _, found = self._found(name, self._describe)
        if (found.get("tags") or {}).get(TAG_MANAGED_BY) not in self.s.marks or not MFA.is_on(found):
            return self._detail(name, label, person)
        return STEPS.mfa_page(self.s, name, region, found, number=account if is_admin(person) else "", label=label,
                              checked=query.get("check") == "1")

    # ------------------------------------------------------------ S3 Access Points

    AP_PAGE = 100   # rows a page on the Access points list (search and filters on top; built for 1,000+)

    def _vpcs(self, region: str) -> list[dict[str, Any]] | None:
        """The region's private networks (VPCs) to pick from; None when they cannot be listed (a connection made before the
        role could, or AWS did not answer)."""
        try:
            pages = self.aws.client("ec2", region).get_paginator("describe_vpcs").paginate()
            return [v for page in pages for v in page.get("Vpcs", [])][:200]
        except Exception:
            return None             # the form then has a box for the id, and a plan names the network by its id

    def _new_point_fields(self, bucket: str) -> list[dict[str, Any]]:
        """New access point: the full name's shape from the bucket's tags, and the networks of its region."""
        try:
            _, region, _, tags = self._point_reads(bucket)
        except Exception:
            return POINT.fields(None, None)     # the form still opens; the plan reads the bucket again and says what is wrong
        try:
            shape = AP.name_template(self.s, bucket, tags)
        except PlanRefused:
            shape = None                        # a person's own pattern this bucket has no value for: the plan says so
        return POINT.fields(shape, self._vpcs(region))

    def _vpc_said(self, plan: Plan) -> str:
        """The network of a new access point as the form names it: its name and id, or the id alone."""
        vpc = str(plan.request.get("vpc") or "")
        found = next((v for v in self._vpcs(plan.region) or () if v.get("VpcId") == vpc), None) if vpc else None
        return POINT.vpc_label(found) if found else vpc

    def _point_mode(self, bucket: str, point: str) -> tuple[str, str]:
        """The point's mode and folder as its record says, for the Give access form; ("", "") when they cannot be read
        just now (the form then offers every level, and the plan refuses one the point does not allow)."""
        try:
            account, region, control, _ = self._point_reads(bucket)
            found = AP.point_from({**AP.read_point(control, account, region, point), "name": point}, self.s)
        except Exception:
            # Silence is right here: the form still opens with every level, and the plan reads the point again and
            # refuses, in plain words, a level it does not allow.
            return "", ""
        return (found.mode, found.folder) if found else ("", "")

    def _has_own_key(self, name: str, region: str, account: str) -> bool:
        """Whether the bucket's files are encrypted with a key of its own; False when that cannot be read just now."""
        try:
            found = self.aws.s3(region).get_bucket_encryption(Bucket=name, ExpectedBucketOwner=account)
            return bool(default_encryption(found["ServerSideEncryptionConfiguration"])["kms_key"])
        except Exception:
            # Silence is right here: the button is then shown, and the plan reads the bucket again and refuses plainly.
            return False

    def _point_reads(self, name: str) -> tuple[str, str, Any, dict[str, str]]:
        account, region, _, tags = self._found(name, lambda name, account: self._describe(name, account, bucket_tags), self._account())
        self._must_show(name, tags)
        return account, region, self.aws.client("s3control", region), tags

    def _access_points(self, name: str, query: dict[str, str], label: str = "") -> dict[str, Any]:
        """The bucket's access points: one row each (search, filters, 100 a page), New access point, and the
        Multi-Region Access Points that include the bucket (listed only)."""
        account, region, control, tags = self._point_reads(name)
        try:
            points = AP.describe_points(control, account, region, name, self.s,
                                        AP.bucket_block(self.aws.s3(region), name, account, control))
        except Exception as e:
            raise _read_trouble(e) from e
        rule = AP.bucket_rule(tags)
        wide = [p["name"] for p in points if p["anyone"] in (WAY_IN.YES, WAY_IN.IN_VPC)]
        ours, others = sum(1 for p in points if p["managed"]), sum(1 for p in points if p["status"] == "by hand")
        unread = len(points) - ours - others
        words = query.get("q", "").strip().lower()
        if words:
            points = [p for p in points if words in " ".join([p["name"], p["folder"], p["vpc"]] +
                                                              [g["who"] for g in p["grants"]]).lower()]
        try:
            start = max(0, int(query.get("after", "0") or 0))
        except ValueError:
            start = 0
        page_points = points[start:start + self.AP_PAGE]
        base = f"/v1/pages/buckets/{quote(name, safe='')}/access-points"
        suffix = f"?account={quote(label)}" if label else ""
        rows = []
        for p in page_points:
            tone = "ok" if p["status"] == "ok" else "attention" if p["managed"] or p["name"] in wide else "idle"
            status = {"ok": "As recorded", "changed": "Changed by hand", "by hand": "Made by hand (listed only)",
                      AP.NOT_READ: "Could not be read"}[p["status"]]
            status = {WAY_IN.YES: "Open to anyone", WAY_IN.IN_VPC: "Open to anyone in its VPC"}.get(p["anyone"], status)
            said = [AP.point_line(p), WAY_IN.ANYONE_WORDS.get(p["anyone"], ""), WAY_IN.with_bucket_rule(p, rule)]
            rows.append({**P.row(p["name"], p["name"], status, tone, open=f"{base}/{quote(p['name'], safe='')}{suffix}",
                                 details="; ".join(x for x in said if x)),
                         "facets": {"mode": {"read": "Read only", "read-write": "Read and write"}.get(p["mode"], "Not known"),
                                    "network": {"VPC": "VPC only", "Internet": "Internet"}.get(p["network"], "Not known"),
                                    "made": ("This tool" if p["managed"] else "Not known" if p["status"] == AP.NOT_READ
                                             else "By hand")},
                         "search": " ".join([p["folder"], p["vpc"]] + [g["who"] for g in p["grants"]])})
        if start + self.AP_PAGE < len(points):
            rows.append(P.row("next", "Next page", "more", "idle",
                              open=f"{base}?after={start + self.AP_PAGE}" + (f"&q={quote(words)}" if words else "")
                                   + (f"&account={quote(label)}" if label else "")))
        try:
            multi = AP.multi_region(lambda r: self.aws.client("s3control", r), account, name)
        except Exception:
            # Said below: "Multi-Region Access Points could not be read just now.".
            multi = None
        for m in multi or []:
            rows.append({**P.row("mrap-" + m["name"], m["name"], "Multi-Region (listed only)", "idle",
                                 details=AP.multi_line(m)),
                         "facets": {"mode": "Not known", "network": "Internet", "made": "Multi-Region"}})
        line = (f"{plural(ours, 'access point')} made by this tool, {others} by hand, in {region}. "
                + (f"{unread} could not be read. " if unread else "")
                + (f"Look first at {', '.join(wide[:5])}{' and more' if len(wide) > 5 else ''}: the policy there lets "
                   "anyone in. " if wide else
                   f"Each has its own policy; none{' that could be read' if unread else ''} lets anyone in. ")
                + AP.OTHER_ACCOUNTS_NOTE + " " + AP.MULTI_REGION_NOTE
                + ("" if multi is not None else " Multi-Region Access Points could not be read just now."))
        add = P.action("add-access-point", POINT.TITLE,
                       form=f"/v1/forms/{REQUEST_TYPE}_access_point?bucket={quote(name, safe='')}"
                            + (f"&account={quote(label)}" if label else ""), primary=True)
        doc = P.list_page(f"Access points of {name}", rows, line=line, actions=[add],
                          empty=NO_POINTS)
        doc.update(noun={"one": "access point", "many": "access points"},
                   search={"placeholder": "Search access points by name, folder, VPC or who is granted"},
                   filters=[{"key": "mode", "label": "Access", "values": ["Read only", "Read and write", "Not known"]},
                            {"key": "network", "label": "Network", "values": ["Internet", "VPC only", "Not known"]},
                            {"key": "made", "label": "Made by", "values": ["This tool", "By hand", "Multi-Region", "Not known"]}])
        if self.sample:
            doc["example"] = True
        return _card_view(doc)

    def _access_point(self, name: str, point: str, label: str = "") -> dict[str, Any]:
        """One access point: what it allows, its network, its grants (each with Remove), Add access, Remove."""
        if problem := AP.name_problem(point):
            raise HttpError(400, problem)
        account, region, control, tags = self._point_reads(name)
        try:
            found = {**AP.read_point(control, account, region, point), "name": point}
        except Exception as e:
            raise _read_trouble(e) from e
        if not found["exists"] or found.get("bucket") != name:
            raise NotFound(f"no access point {point!r} on {name}; reload the bucket's page")
        [p] = AP.settle_open([AP.judge(found, region, account, self.s)],
                             AP.bucket_block(self.aws.s3(region), name, account, control))
        network, also = WAY_IN.network(p), WAY_IN.with_bucket_rule(p, AP.bucket_rule(tags))
        facts = [P.fact("Region", region), P.fact("Network", network[0].upper() + network[1:],
                                                 details=" ".join(x for x in (WAY_IN.network_means(p), also) if x))]
        if label:
            facts.insert(0, P.fact("Account", label))
        off = REACH.switches_off(found.get("public_access_block"))
        facts.append(P.fact("Block Public Access", "On" if not off else "Off" if len(off) == len(AP.ALL_ON) else "Partly on",
                            details="always on for points this tool makes; S3 fixes it when a point is made"
                                    + (". Not stopped: " + ", ".join(w for k, w in REACH.SWITCHES if k in off) if off else "")))
        facts.append(P.fact("Address", AP.point_arn(region, account, point), details="use it in place of the bucket name"))
        actions: list[dict[str, Any]] = []
        if p["managed"] and p["mode"]:
            facts.insert(1, P.fact("Allows", ("Read only" if p["mode"] == "read" else "Read and write") + ", "
                                   + (f"folder {p['folder']}" if p["folder"] else "the whole bucket")))
            kept = self._directory_kept()
            for g in AP.point_from(found, self.s).grants:
                shown = (self._group_name(g, kept) if g.is_group else
                         (DIRECTORY.name_for(kept, g.user_name) or g.user_name) if g.is_person else g.principal)
                facts.append(P.fact("Access", f"{shown}: {g.level}", details=g.who))
                actions.append(P.action("remove-" + g.sid.lower(), CARD.confirm_label(shown, g.mode, g.principal),
                                        plan={"type": REQUEST_TYPE, "action": "access-point", "bucket": name, **ON_CARD,
                                              "fields": {"do": "revoke", "point": point, "principal": g.principal,
                                                         "level": g.mode}},
                                        undo=f"To undo this: add them again with {GIVE_TITLE}."))
            if self._has_own_key(name, region, account):      # always refused there (access_points.py), so not offered
                facts.append(P.fact(GIVE_TITLE, "On the bucket's page", details=AP.OWN_KEY_POINT))
            else:
                actions.insert(0, P.action("grant", GIVE_TITLE, primary=True,
                                           form=f"/v1/forms/{REQUEST_TYPE}_access_point_grant?bucket={quote(name, safe='')}"
                                                f"&point={quote(point, safe='')}"))
        if p["status"] != "ok":
            facts += [P.fact("Policy", line) for line in WAY_IN.shown(p["allows"])]
        if p["managed"]:
            # Also for the tool's own point whose record was changed by hand: removing it is the way back.
            actions.append(P.action("remove-point", "Remove access point",
                                    plan={"type": REQUEST_TYPE, "action": "access-point", "bucket": name, **ON_CARD,
                                          "fields": {"do": "remove", "point": point}},
                                    confirm_name=name, undo="To undo this: add it again; its grants must be added again too."))
        for problem in [*p["problems"], *filter(None, [WAY_IN.ANYONE_WORDS.get(p["anyone"])])]:
            facts.append(P.fact("Attention", problem))
        if label:
            _for_account(actions, label)
        status = {"ok": "As recorded", "changed": "Changed by hand", "by hand": "Made by hand: listed, never changed"}[p["status"]]
        status = {WAY_IN.YES: "Open to anyone", WAY_IN.IN_VPC: "Open to anyone in its VPC"}.get(p["anyone"], status)
        page = P.detail(f"Access point {point}", facts, actions=actions, status=status,
                        tone="ok" if p["status"] == "ok" else "attention", details=f"on s3://{name}/")
        if self.sample:
            page["example"] = True
        return page

    # ------------------------------------------------------------ table buckets (S3 Tables)

    def _new_table_bucket_action(self) -> dict[str, Any]:
        return P.action("new-table-bucket", "New table bucket", form=f"/v1/forms/{REQUEST_TYPE}_table_bucket", primary=True)

    def _tables_page(self, query: dict[str, str], person: Person | None = None) -> dict[str, Any]:
        """Every table bucket in the regions in service: one row each (search, filters, 100 a page), New table bucket,
        and the analytics services integration per region (on or off)."""
        try:
            doc = TABLES.listing(self.aws, self._account(), self.s)
        except NotSetUp:        # nothing failed: an empty list that says so, as on Buckets
            return P.list_page("Table buckets", [], line=TABLES.WHAT, empty=f"{NIGHTLY.NOT_SET_UP['title']}. {TABLES_NOT_SET_UP}",
                               actions=[self._new_table_bucket_action()])
        except HttpError:
            raise   # the account could not be found, or is not the settings': why, in plain words
        except Exception as e:
            raise _read_trouble(e) from e
        found = doc["buckets"]
        words = query.get("q", "").strip().lower()
        if words:
            found = [b for b in found if words in " ".join((b["name"], b["region"], b["owner"], b["environment"],
                                                             b["sensitivity"])).lower()]
        try:
            start = max(0, int(query.get("after", "0") or 0))
        except ValueError:
            start = 0
        rows, names = [], self._owner_names()
        for b in found[start:start + self.AP_PAGE]:
            facets = {"region": b["region"], "made": "This tool" if b["managed"] else "Not known" if b.get("unread") else "By hand",
                      "sensitivity": b["sensitivity"] or "Not tagged"}
            facets.update({k: v for k, v in (("owner", names.get(b["owner"], b["owner"])), ("environment", b["environment"])) if v})
            look = {"rich": ROWS.rich([ROWS.figure("Created", b["created"][:10])] if b["created"] else [], facets, ROWS.TABLE_FACETS)}
            rows.append({**P.row(f"{b['region']}/{b['name']}", b["name"],
                                 "Made by this tool" if b["managed"] else
                                 "Its tags could not be read just now" if b.get("unread") else "Made by hand (listed only)",
                                 "ok" if b["managed"] else "idle",
                                 open=f"/v1/pages/tables/{quote(b['name'], safe='')}?region={quote(b['region'])}",
                                 ),
                         **look, "facets": facets,
                         "search": " ".join((b["owner"], b["environment"], b["sensitivity"]))})
        if start + self.AP_PAGE < len(found):
            rows.append(P.row("next", "Next page", "more", "idle",
                              open=f"/v1/pages/tables?after={start + self.AP_PAGE}" + (f"&q={quote(words)}" if words else "")))
        ours = sum(1 for b in doc["buckets"] if b["managed"])
        unread = sum(1 for b in doc["buckets"] if b.get("unread"))
        line = TABLES.WHAT + f" {plural(ours, 'table bucket')} made by this tool, {len(doc['buckets']) - ours - unread} by hand."
        if unread:      # never counted as made by hand: nobody knows
            line += f" For {unread} more, the tags could not be read just now, so who made {'it' if unread == 1 else 'them'} is not known."
        if doc["analytics"]:   # nothing read (refused): say nothing rather than "integration: ."
            line += " Analytics services integration: " + "; ".join(f"{r} {w}" for r, w in doc["analytics"].items()) + "."
        line += " The tool never reads or writes table data."
        if doc["errors"]:
            denied = [r for r, c in doc["errors"].items() if "AccessDenied" in str(c)]
            other = {r: c for r, c in doc["errors"].items() if r not in denied}
            if denied:
                line += (f" Could not read table buckets in {', '.join(denied)}: the tool's role may not read S3 Tables "
                         "yet (tw-s3 setup adds it, with your yes).")
            if other:
                line = " ".join(dict.fromkeys([f"{line} Not read just now: {', '.join(other)}.",
                                               *(TR.code_words(c, r) for r, c in other.items())]))
        actions = [self._new_table_bucket_action()]
        for r, state in doc["analytics"].items():
            if state == "off":
                actions.append(P.action(f"analytics-on-{r}", f"Turn on analytics in {r}",
                                        plan={"type": REQUEST_TYPE, "action": "tables", "bucket": TABLES.CATALOG, **ON_CARD,
                                              "fields": {"do": "analytics", "choice": "on", "region": r}},
                                        undo="You can turn it off again at any time; the table buckets are not touched either way."))
            elif state == "on (made by this tool)":
                off = P.action(f"analytics-off-{r}", f"Turn off analytics in {r}",
                               plan={"type": REQUEST_TYPE, "action": "tables", "bucket": TABLES.CATALOG, **ON_CARD,
                                     "fields": {"do": "analytics", "choice": "off", "region": r}})
                actions.append({**off, "warn": True})      # the console's mark for "turns something off": a red button
        page = P.list_page("Table buckets", rows, line=line, actions=actions,
                           empty="No table buckets yet. Make one for Apache Iceberg tables.")
        page.update(noun={"one": "table bucket", "many": "table buckets"},
                    search={"placeholder": "Search table buckets by name, region, owner or sensitivity"},
                    filters=[{"key": "region", "label": "Region", "values": TABLES.regions(self.s)},
                             {"key": "made", "label": "Made by", "values": ["This tool", "By hand"]},
                             {"key": "sensitivity", "label": "Sensitivity",
                              "values": [*self.s.sensitivities, "Not tagged"]}])
        page["filters"] += [{"key": "environment", "label": "Environment"}, {"key": "owner", "label": "Owner"}]
        page["head"] = self._tab_head(*self._tab_inputs(person))
        if board := ROWS.tables_board(doc):
            page["board"] = board
        if self.sample:
            page["example"] = True
        return page

    def _table_bucket(self, name: str, query: dict[str, str]) -> dict[str, Any]:
        """One table bucket: its settings, namespaces and table count (names only), File removal, Add namespaces, Delete."""
        region = query.get("region", "")
        if region and TABLES.region_problem(region, self.s):
            raise NotFound(f"{region} is not a region in service")
        try:
            doc = TABLES.show(self.aws, self._account(), self.s, name, region)
        except PlanRefused as e:
            raise NotFound(str(e)) from e
        except HttpError:
            raise
        except Exception as e:
            raise _read_trouble(e) from e
        r = doc["region"]
        names = self._owner_names()
        by_ns = ", ".join(f"{ns} ({n})" for ns, n in doc["tables_by_namespace"].items())
        facts = [P.fact("Region", r),
                 P.fact("Owner", names.get(doc["owner"], doc["owner"]) or "Not tagged",
                        details=" · ".join(filter(None, (doc["environment"], doc["sensitivity"]))) or None),
                 P.fact("Encryption", *({"AES256": (STANDARD_ENCRYPTION,), "aws:kms": (OWN_KEY, doc["encryption"].get("key") or None)}
                                        .get(doc["encryption"].get("algorithm"), (TABLES.encryption_words(doc["encryption"]),)))),
                 *([P.fact(KEYS.SETTING, doc["key_trouble"]["says"], details=doc["key_trouble"]["fix"] or None)]
                   if doc.get("key_trouble") else []),
                 P.fact("Storage class", PW.class_name(doc["storage_class"]) if doc["storage_class"] else "Not read", details="for new tables"),
                 P.fact("Unreferenced file removal", TABLES.removal_words(doc["file_removal"]).capitalize()),
                 P.fact("Compaction and snapshot expiry", "Per table, on by default",
                        details="S3 turns both on for every new table; set them per table in your engine"),
                 P.fact("Namespaces", OV.plural(len(doc["namespaces"]), "namespace") if doc["namespaces"] or not doc["managed"] else
                        TABLE_FORM.NO_NAMESPACE,
                        details=", ".join(doc["namespaces"][:50]) + (" …" if len(doc["namespaces"]) > 50 else "")
                                or None),
                 P.fact("Tables", TABLES.tables_words(doc), details=(by_ns + ". " if by_ns else "")
                        + "Names only: the tool never reads or writes table data"),
                 *([P.fact(TABLE_FORM.NEXT_LABEL, TABLE_FORM.next_step(doc["analytics"]))] if doc["managed"] and not doc["tables"] else []),
                 P.fact("Analytics services integration", doc["analytics"].capitalize(),
                        details=f"lets Athena, Redshift and EMR find these tables (Glue Data Catalog {TABLES.CATALOG} in {r})"),
                 {**P.fact("ARN", doc["arn"]), "copy": True}]
        for d in doc["differences"]:
            facts.append(P.fact("Attention", f"{d['setting']}: expected {d['expected']}, found {d['found']}"))
        actions: list[dict[str, Any]] = []
        at = f"bucket={quote(name, safe='')}&region={quote(r)}"
        if doc["managed"]:
            actions.append(P.action("add-namespace", TABLE_FORM.ADD_TITLE, form=f"/v1/forms/{REQUEST_TYPE}_table_namespace?{at}",
                                    primary=True))
            actions.append(P.action("file-removal", "Change file removal", form=f"/v1/forms/{REQUEST_TYPE}_table_maintenance?{at}"))
            if not doc["tables"]:
                actions.append(P.action("delete-table-bucket", "Delete table bucket", confirm_name=name,
                                        plan={"type": REQUEST_TYPE, "action": "tables", "bucket": name, **ON_CARD,
                                              "fields": {"do": "delete", "region": r}},
                                        undo="Cannot be undone. You can make a new table bucket of the same name."))
        status = TABLES.STATUS_WORDS[doc["status"]].capitalize()
        page = P.detail(f"Table bucket {name}", facts, actions=actions, status=status,
                        tone={"ok": "ok", "differs": "attention"}.get(doc["status"], "idle"),
                        details="Apache Iceberg tables kept by S3" + ("" if doc["managed"] else
                                                                      "; made by hand: listed, never changed"))
        if self.sample:
            page["example"] = True
        return page

    def _plan_tables(self, account: str, bucket: str, fields: dict[str, Any]) -> Any:
        do, name, region, kw = self._tables_request(bucket, fields, account)
        plan = TABLES.plan_tables(self.aws, account, self.s, do, name, region, **kw)
        if do == "namespace" and (words := TABLE_FORM.namespaces_wrong(kw["namespaces"], plan.before["bucket"]["namespaces"])):
            raise PlanRefused({"namespaces": words})
        return plan

    def _namespaces_there(self, bucket: str, region: str) -> list[str] | None:
        """The table bucket's namespaces, for the form that adds some; None when AWS gave no answer."""
        try:
            self._connected()
            region = region or TABLES.find(lambda r: self.aws.client(TABLES.SERVICE, r), self.s, bucket)
            found = TABLES.read_bucket(self.aws.client(TABLES.SERVICE, region), TABLES.bucket_arn(region, self._account(), bucket))
        except Exception:       # the form still opens; the plan says what is wrong
            return None
        return found["namespaces"] if found else None

    def _table_named(self, fields: dict[str, Any], account: str = ASKED.ANY_ACCOUNT) -> tuple[str, bool]:
        """(the new table bucket's name, whether it is the suggested one). fields: with scope, as _project_pick leaves them. A name the
        person typed is kept whatever project and environment say; the plan puts the right suggestion in for the region picked."""
        typed, scope = _text(fields, "name"), _text(fields, "scope")
        if not scope:       # a caller of the address that names it, as before there was a suggestion
            return typed, False
        code = _text(fields, "code")
        code = code if CODE_RE.fullmatch(code) else ""
        number = re.compile(r"[0-9]{12}")
        filled = re.sub(r"{([a-z_]+)}", lambda m: _text(fields, m.group(1)), self._table_name_template(code, lambda: account) or "")
        if typed and number.sub("", typed) != number.sub("", filled):
            return typed, False
        project = _text(fields, "project")
        req = BucketRequest(owner=_text(fields, "owner"), purpose=_text(fields, "purpose"), environment=_text(fields, "environment"),
                            sensitivity="", retention_days=0, region=_text(fields, "region") or TABLES.regions(self.s)[0], scope=scope,
                            project=project if scope == "project" else "", short_name=project if scope == "personal" else "")
        return bucket_name(req, replace(self.s, account_regional_names=False), account, code), True

    def _table_form_words(self, problems: dict[str, str], fields: dict[str, Any]) -> dict[str, str]:
        try:
            name = self._table_named(fields)[0]
        except PlanRefused:
            name = _text(fields, "name")
        return TABLE_FORM.form_words(problems, name, _text(fields, "region") or TABLES.regions(self.s)[0], _text(fields, "project"),
                                     _many(fields.get("namespaces"), "namespaces"))

    def _table_tags(self, tool: dict[str, str], fields: dict[str, Any]) -> tuple[dict[str, str], dict[str, str]]:
        """The person's own tags on a new table bucket and what is wrong with its tags, checked as New bucket's are. tool: those the tool
        writes. The form asks no Description and no Purpose tag, so none is missed."""
        s = self.s
        try:
            found = TAGS.listed(s)
            problems = {} if found is None else TAGS.list_check(s, found, TAGS.parse(fields.get("tags")), tool,
                                                                personal=TAG_PROJECT not in tool)[0]
            own, wrong = _own_tags(fields.get("tags"), s) if "tags" not in problems else ({}, {})
            problems |= wrong
            if found is None and not problems:
                final = {**own, **tool}
                problems = {**TAGS.missing_tool_tags(final, s), **TAGS.value_problems(final, s)}
        except PlanRefused as e:
            return {}, dict(e.problems)
        return own, {k: v for k, v in problems.items() if k not in ("description", "purpose")}

    def _new_table_request(self, bucket: str, fields: dict[str, Any], account: str) -> tuple[str, str, str, dict[str, Any]]:
        """New table bucket's answers, every problem said at once. Asks AWS nothing."""
        fields = _project_pick(fields)
        region, scope, project = _text(fields, "region"), _text(fields, "scope"), _text(fields, "project")
        connect = "analytics" if "analytics" in fields else TABLE_FORM.analytics_key(region, [])
        problems: dict[str, str] = {}
        name, suggested = bucket, False
        if not name:
            try:
                name, suggested = self._table_named(fields, account)
            except PlanRefused as e:
                problems, suggested = dict(e.problems), True
        spaces = _many(fields.get("namespaces"), "namespaces")
        kw = dict(owner=_text(fields, "owner"), environment=_text(fields, "environment"),
                  sensitivity=_text(fields, "sensitivity"), storage=_text(fields, "storage"),
                  choice=_text(fields, "file_removal") or "on", namespaces=spaces, analytics=_yes(fields, connect),
                  unreferenced_days=fields.get("unreferenced_days"), noncurrent_days=fields.get("noncurrent_days"))
        if scope:
            kw |= {"scope": scope, **({"project": project} if scope == "project" else {"short_name": project})}
        try:
            TABLES.check_request("new", self.s, name, region, **kw)
        except PlanRefused as e:
            problems = {**e.problems, **problems}
        tool = TABLES.tags_for({**kw, "removal": {"status": "disabled"}}, self.s)
        own, wrong = self._table_tags(tool, fields)
        problems = {**wrong, **problems}
        if scope and TABLE_FORM.namespaces_wrong(spaces):       # one written twice too, which a command only takes once
            problems.setdefault("namespaces", "one is there twice; keep one")
        if suggested and {"project", "environment", "owner", "purpose"} & set(problems):
            problems.pop("name", None)      # the answer it is made from is what is wrong
        if problems:
            raise PlanRefused(problems)
        return "new", name, region, {**kw, "tags": own}

    def _tables_request(self, bucket: str, fields: dict[str, Any], account: str = ASKED.ANY_ACCOUNT) -> tuple[str, str, str, dict[str, Any]]:
        """(do, table bucket, region, the rest) of a table bucket form or button."""
        do = _text(fields, "do")
        if do not in TABLES.DOS:
            raise PlanRefused({"do": f"one of {', '.join(TABLES.DOS)}"})
        if do == "new":
            return self._new_table_request(bucket, fields, account)
        removal = {"unreferenced_days": _days(fields, "unreferenced_days"), "noncurrent_days": _days(fields, "noncurrent_days")}
        kw: dict[str, Any] = {}
        if not bucket and do != "analytics":
            raise PlanRefused({"bucket": "name the table bucket"})
        if do == "namespace":
            spaces = _many(fields.get("namespaces"), "namespaces")
            if words := TABLE_FORM.namespaces_wrong(spaces) if spaces else TABLE_FORM.ADD_MISSING:
                raise PlanRefused({"namespaces": words})
            kw = {"namespaces": spaces}
        elif do == "maintenance":
            kw = {"choice": _text(fields, "choice") or "on", **removal}
        elif do == "analytics":
            kw, bucket = {"choice": _text(fields, "choice") or "on"}, ""
        return do, bucket, _text(fields, "region"), kw

    def _point_grant_facts(self, name: str, region: str, account: str, tags: dict[str, str]) -> list[dict[str, Any]]:
        """For the Access card: who is granted on each of the bucket's access points, and each point made by hand.
        Asked for every bucket (one list request where it has none): a bucket with none of the tool's own has no
        record of points, and one made by hand there is a way in all the same."""
        if is_express(name):
            return [P.fact(*NO_EXPRESS_POINTS)]
        try:
            control = self.aws.client("s3control", region)
            points = AP.describe_points(control, account, region, name, self.s,
                                        AP.bucket_block(self.aws.s3(region), name, account, control))
        except Exception:
            return [P.fact("Access points", "could not be read just now")]
        kept = self._directory_kept()
        out = []
        for p in points:
            if not p["managed"]:
                said = ("could not be read" if p["status"] == AP.NOT_READ else
                        {WAY_IN.YES: "open to anyone, made by hand", WAY_IN.IN_VPC: "open to anyone in its VPC, made by hand"}.get(
                            p["anyone"], "made by hand (listed only)"))
                out.append(P.fact("Access point", f"{p['name']}: {said}", details=AP.point_line(p)))
                continue
            if not p["grants"]:
                out.append(P.fact("Access point", f"{p['name']}: no one granted yet", details=AP.point_line(p)))
            for g in p["grants"]:
                who = (DIRECTORY.name_for(kept, g["who"].removeprefix("Identity Center user ")) or g["who"])
                out.append(P.fact("Access point", f"{p['name']}: {who}, {level_name(g['mode'], g.get('principal', ''))}", details=AP.point_line(p)))
        return out

    # ------------------------------------------------------------ how to access (links and copy boxes)

    def _links(self, name: str, region: str, label: str = "") -> list[dict[str, Any]]:
        """Contract v1 grows (unknown fields are ignored): url opens a new window, open a pop-up card. No link to the files page: it
        belongs to the console's End user services."""
        link = dict(ACCESS.access_doc({}, name, region, self.s, None, sample=self.sample)["link"])
        if label:
            link["details"] = f"sign in to the {label} account in AWS first; " + link["details"]
        page = f"/v1/pages/buckets/{name}/access" + (f"?account={quote(label)}" if label else "")
        who = f"/v1/pages/buckets/{name}/who" + (f"?account={quote(label)}" if label else "")
        storage = f"/v1/pages/buckets/{name}/storage" + (f"?account={quote(label)}" if label else "")
        export_page = f"/v1/pages/buckets/{name}/export" + (f"?account={quote(label)}" if label else "")
        points = f"/v1/pages/buckets/{name}/access-points" + (f"?account={quote(label)}" if label else "")
        return [{**link, "new_window": True},
                {"key": "export", "label": "Export", "open": export_page,
                 "details": "Copy OpenTofu, Terraform or CloudFormation code"},
                {"key": "storage", "label": "Storage", "open": storage,
                 "details": "storage class moves (Intelligent-Tiering, Infrequent Access, Glacier), earlier versions, "
                            "unfinished uploads; savings and catches"},
                {"key": "who", "label": "Access", "open": who,
                 "details": "who can reach this bucket; add or remove access for people from Identity Center"},
                {"key": "access-points", "label": "Access points", "open": points,
                 "details": "one address per team or folder, each with its own policy; the bucket stays private"},
                {"key": "access", "label": "How to access", "open": page,
                 "details": "S3 URI, HTTPS address, AWS CLI and Python to copy; who can reach it"}]

    # ------------------------------------------------------------ the Access card (who can reach it; add, remove)

    def _directory_kept(self) -> dict[str, Any] | None:
        try:
            return self._directory()
        except Exception:  # noqa: BLE001 - names are a nicety; the user name still shows
            return None

    def _grant_line(self, g: Any, kept: dict[str, Any] | None) -> str:
        where = f"folder {g.folder}" if g.folder else "whole bucket"
        if g.is_group:
            # The group itself, not the people in it: "admins · Read".
            return f"{self._group_name(g, kept)} · {g.level}" + (f", {where}" if g.folder else "")
        if g.is_person:
            who = DIRECTORY.name_for(kept, g.user_name) or g.user_name
        else:
            who = g.principal
        return f"{who}: {g.level}, {where}"

    @staticmethod
    def _group_name(g: Any, kept: dict[str, Any] | None) -> str:
        return DIRECTORY.group_name_for(kept, g.group_id) or f"group {g.group_id}"

    def _who(self, name: str, label: str = "", person: Person | None = None, again: str = "") -> dict[str, Any]:
        """The Access card: who can open the bucket (who_card.py: everyone, once the account's permissions were read;
        until then the tool's grants), then the folded part (public access, network, key, what else reaches it), Add
        access (people and groups from Identity Center) and Remove on each grant. again: Check again's mark (who_card.Lists)."""
        account, region, client, found = self._found(name, self._read_bucket)
        tags = found.get("tags") or {}
        self._must_show(name, tags)
        theirs = self._theirs(tags)
        try:
            analyzer = self.aws.client("accessanalyzer", region)
        except Exception:
            # Without the analyzer the reach is worked out from the policy and grants alone.
            analyzer = None
        try:
            acl = ACL.read_acl(client, name, account, found)
            reach = self._reach(REACH.reach_from(found, name, region, self.s, analyzer, acl, WHY.account_off(self.aws, region, account)))
        except Exception:
            # The page then says the rest could not be read just now.
            acl = reach = None
        kept = self._directory_kept()
        facts: list[dict[str, Any]] = []
        removals: list[dict[str, Any]] = []
        lost: list[str | None] = []
        key_words: tuple[str, str] | None = None
        actions: list[dict[str, Any]] = [
            P.action("add", "Add access", form=f"/v1/forms/{REQUEST_TYPE}_access?bucket={name}", primary=True)]
        try:
            items = [] if theirs else grants(tags)
        except PlanRefused:
            items = None
        others = [e for e in (reach or {}).get("entries", []) if e["source"] != "grant"]
        # The card's words and their order (access_card.py): who can open it first, then whether it is closed to the
        # public, then what was not checked, then the rest.
        is_open = REACH.is_open(reach)
        if not items:
            facts.append(P.fact(CARD.ROW, CARD.BY_HAND if items is None else CARD.NOBODY))
        shown = [(self._group_name(g, kept) if g.is_group else DIRECTORY.name_for(kept, g.user_name) or g.user_name)
                 if g.is_identity else "" for g in items or []]
        for g, words in zip(items or [], CARD.lines(items or [], account, shown)):
            missing = next((e.get("note") for e in (reach or {}).get("entries", [])
                            if e["source"] == "grant" and e.get("principal") == g.principal
                            and e["access"] == LEVEL_OF[g.mode] and e["where"] == (g.folder or "all objects")), None)
            # The short name first, AWS's full name in the small print. The plan's fields name the grant exactly as
            # before; who is the name the plan and its confirm button show (it was sent for people and groups already).
            facts.append(P.fact(CARD.ROW, words["line"], details=CARD.small_print(g, missing)))
            lost.append(missing)
            removals.append(P.action("remove-" + g.sid.lower(), words["button"],
                                    plan={"type": REQUEST_TYPE, "action": "revoke", "bucket": name, **ON_CARD,
                                          "fields": {"principal": g.principal, "mode": g.mode, "folder": g.folder,
                                                     "who": words["name"]}},
                                    undo="To undo this: add them again with Add access."))
        actions += removals
        first, facts = facts, []        # the rows of who; from here on the folded part
        facts.append(P.fact(CARD.PUBLIC, *CARD.public_fact(items, account, reach)))
        facts += [P.fact(*row) for row in CARD.unchecked_facts(reach, analyzer is not None)]
        size = CARD.size_fact(REACH.size_fact(found, self.s), SIZE.size(found.get("policy")))
        if size:
            facts.append(P.fact(*size))
        for index, principal in enumerate(self._old_keys(name, region, found, items) if items is not None else [], 1):
            facts.append(P.fact(GRANTS.OLD_KEY, f"{principal}: no access recorded here",
                                details="An earlier change left it on the bucket's encryption key. Remove takes it away."))
            actions.append(P.action(f"remove-old-key-{index}", f"Remove old key permission {index}",
                                    plan={**self._old_key_remove(name, principal), **ON_CARD},
                                    undo="Give them access again with Add access if they need it."))
        for e in others:
            if e["source"] == "network":
                facts.append(P.fact(CARD.NETWORK, *CARD.network_fact(e)))
        for e in others:
            if e["source"] != "network":
                facts.append(P.fact("Reach", REACH.entry_line(e), details=REACH.entry_details(e)))
        points = self._point_grant_facts(name, region, account, tags)
        facts += points
        aws_key = ENC.aws_key(found.get("encryption"))
        if aws_key:
            key_words = (f"This bucket uses {ENC.AWS_KEY_WORDS}: other accounts cannot read its files, "
                         "and access cannot be added here until the bucket has the encryption its recipe asks for.", "") if not theirs else (
                f"This bucket uses {ENC.AWS_KEY_WORDS}: other accounts cannot read its files.", "")
        elif ENC.uses_kms(found.get("encryption")):
            key_words = (CARD.KEY_LINE, CARD.KEY_SMALL)
        if key_words:
            facts.append(P.fact(CARD.KEY, key_words[0], details=key_words[1] or None))
        who, number = (None, 1) if reach is None else self._who_listing(name, region, account, found, acl, reach, items, again, label)
        who_page = f"/v1/pages/buckets/{name}/who?again={number}" + (f"&account={quote(label)}" if label else "")
        removes = {g: a for g, a in zip(items or [], removals)}
        if reach is None:       # the bucket itself could not be read: no list can rest on that
            who = {"state": WHO_READ.FAILED, "rows": []}
        full = who is not None and who["state"] == WHO_READ.READY
        if full:
            facts = CARD.folded(facts, found, reach, who["complete"], WHO_CARD.lets_outside_in(who, account))
        people = WHO_CARD.data(
            who, self.clock(), grants=list(items or []), actions=removes, again=who_page, folded=facts,
            shown=lambda r: self._who_shown(r, kept), added=WHO_CARD.added_rows(items or [], account),
            aws_policies=(who or {}).get("aws_policies", frozenset()), stack=CONNECT.stack_of(self.s))
        if full:
            # A grant that is on no row (its statement is gone from the policy, or the tags were changed by hand) is still said.
            on_rows = {r["action"] for row in people["rows"] for r in row["remove"]}
            first = [{**f, "group": WHO_WORDS.TITLE} for f, g in zip(first, items or []) if removes[g]["key"] not in on_rows] + (
                [{**f, "group": WHO_WORDS.TITLE} for f in first] if items is None else [])
            facts = WHO_CARD.facts(people) + first + [{**f, "group": WHO_WORDS.FOLDED} for f in facts]
        else:
            facts = [{**f, "group": WHO_WORDS.TITLE, **({} if i else {"group_line": WHO_CARD.heading(people)})}
                     for i, f in enumerate(first)] + [{**f, "group": WHO_WORDS.FOLDED} for f in facts]
        # The same as one part, `access`, for a console that draws the card itself (Who has access). Every level is
        # the plan Add access makes for that person and folder.
        rows = CARD.rows(items or [], account, shown, self.s.grant_accounts, lost, not aws_key)
        changes: list[dict[str, Any]] = []
        for g, row, removal in zip(items or [], rows, removals):
            row["remove"] = removal
            for level in row.get("levels", []):
                if level["value"] == row["level"]:
                    continue                # the level they have: nothing to ask for
                level["action"] = P.action(f"level-{level['value']}-{g.sid.lower()}", CARD.CHANGE,
                                           plan={"type": REQUEST_TYPE, "action": "grant", "bucket": name, **ON_CARD,
                                                 "fields": {"principal": g.principal, "mode": level["value"], "folder": g.folder,
                                                            "who": row["name"]}},
                                           undo="You can choose another level at any time.")
                changes.append(level["action"])
        rest = [(CARD.KEY, " ".join(filter(None, key_words)))] if key_words else []
        rest += [(size[0], f"{size[1]}. {size[2]}")] if size else []
        access = {"title": CARD.TITLE, "sub": f"{name} · {label}" if label else name, "add": actions[0],
                  "public": CARD.public_part(items, account, reach), "rows": rows,
                  "empty": CARD.EMPTY_BY_HAND if items is None else CARD.EMPTY,
                  "more": CARD.more_part(items, account, reach, analyzer is not None,
                                         [f"{p['label']}: {p['value']}" if p["label"] != "Access point" else p["value"] for p in points],
                                         rest)}
        if label:
            facts.insert(0, P.fact("Account", label))
            _for_account(actions + changes, label)
        page = P.detail(f"Access to {name}", facts, actions=actions, details=f"s3://{name}/", status=CARD.status(reach),
                        tone="ok" if (reach or {}).get("public") == "blocked" and not is_open else "attention")
        page["who"] = people
        page["links"] = [{"key": "check-again", "label": WHO_WORDS.AGAIN, "open": who_page, "details": WHO_WORDS.AGAIN_OPENS}]
        if people["state"] == WHO_CARD.CHECKING:
            page["busy"] = WHO_WORDS.checking(0).rstrip(".")     # the console reads the card again by itself until it is done
            page["links"] = []
        page["access"] = access
        if self.sample:
            page["example"] = True
        return page

    def _who_shown(self, row: dict[str, Any], kept: dict[str, Any] | None) -> str:
        """The name shown for a person or group from Identity Center; "" for a user or role of the account."""
        if row.get("source") != "identity_center":
            return ""
        if row["kind"] == "person":
            return DIRECTORY.name_for(kept, row["name"])
        names = (kept or {}).get("groups") or {}
        return names.get(row["name"], "") or DIRECTORY.group_name_for(kept, row["name"]) or row["name"]

    def _who_listing(self, name: str, region: str, account: str, found: dict[str, Any], acl: Any, reach: dict[str, Any],
                     items: list[Any] | None, again: str, label: str = "") -> tuple[dict[str, Any] | None, int]:
        """(who_read.listing's answer or None while it is worked out, the next Check again's mark)."""
        doc = {**reach, "bucket": name, "region": region}
        seen = {"found": found, "acl": acl, "grants": list(items or [])}
        copy = WHO_READ.kept(self.who_state, account) or {}
        rests_on = json.dumps([found.get(k) for k in ("policy", "encryption", "bucket_key", "public_access_block", "object_ownership",
                                                      "tags")] + [acl, self.s.group_roles], sort_keys=True, default=str)
        # Settings > S3 > Groups names the home account's sign-in roles, which another account never has: its own sign-in roles
        # are rows of their own, so there no group is called not sure for a role of the wrong account.
        aws, settings, state = self.aws, replace(self.s, group_roles={}) if label else self.s, self.who_state

        def work(pressed: bool) -> dict[str, Any]:
            who = WHO_READ.listing(aws, account, settings, doc, seen, state, pressed)
            # Read here, not on the page: a request keeps the state files as it first saw them (state.one_look).
            return {**who, "aws_policies": WHO_CARD.policies_of_aws(WHO_READ.kept(state, account))}
        pressed = int(again) if again in ("1", "2") else 0
        return self.who_lists.ask((account, name), rests_on, self.with_request(work), pressed, str(copy.get("read_at") or ""))

    def user_self_service(self, me: serve.AwsPerson) -> dict[str, Any]:
        """GET /v1/user-self-service (user_self_service.py): the buckets the signed-in person can use. me: who the toolkit read in the signed header.
        Whether Refresh asks (?again=1) comes from _route_one, as the toolkit hands on only who is asking."""
        newer = False
        try:
            account = self._account()
        except HttpError as e:          # why is for who runs the tool, not for this page
            snapshot = self.my_reading.last(GUARD.settings_account(self.s)[0]) if e.status == 503 else None
            if snapshot is None:
                return MINE.nothing(MINE.READ.FAILED)
            account, stale = snapshot.account, True
        else:
            aws, settings, state = self.aws, self.s, self.state
            snapshot, stale = self.my_reading.ask(
                account, self.with_request(lambda: MINE.read(aws, account, settings, state, self.clock)),
                getattr(_SEEN, "again", False))
            if snapshot is None:
                return MINE.nothing(MINE.READING, account)
            newer = self.my_reading.newer(snapshot)
        doc = MINE.answer(me, account, snapshot, self.s, self._directory_kept(), self._owner_names(), stale)
        return {**doc, "refreshing": True} if newer else doc

    my_access = user_self_service       # the name the toolkit calls it by

    def _who_choices(self, person: Person | None) -> list[dict[str, str]]:
        kept = self._directory_kept()
        if not kept:
            return []
        # A person's row stands for their sign-in name (its fingerprint), so it is theirs also when the list changes.
        people = [{"value": f"user/{p['pick']}", "label": OWNERS.shown_name(p["name"], p["sign_in"])}
                  for p in OWNERS.kept_people(kept.get("people")) if p["pick"]]
        # A group stays one grant: only groups with a sign-in role (Settings > S3 > Groups) can be picked.
        groups = [{"value": f"group/{slug}", "label": f"Group: {n}"} for slug, n in (kept.get("groups") or {}).items()
                  if not self.s.group_grants or slug in self.s.group_roles]
        return people + groups

    def _who_field(self, person: Person | None) -> dict[str, Any]:
        """Who with its link to AWS's page for users and roles, whichever way the field is drawn."""
        return WHO.with_link(self._who_box(person), self.s.aws_console_domain)

    def _who_box(self, person: Person | None) -> dict[str, Any]:
        """Who on Give access (the bucket's and an access point's): a search over the account's roles and users,
        after Identity Center's groups and people when the Owner list is on (who_list.py). The names are read as
        the form opens and kept nowhere. When AWS refuses the listing, or it fails or is empty: the box as before.
        A pick is checked by the plan as a typed value is."""
        directory = self._who_choices(person)
        try:
            listing = WHO.read(self._guarded().client("iam", "us-east-1"), self.s.role_name)
        except Exception:  # noqa: BLE001 - refused or failed: the typed box, never a broken form
            listing = None
        if not listing or not (listing["roles"] or listing["users"]):
            self._who_listed = ""
            return (P.field("who", "Who", "choice", choices=directory, required=True, allow_other=True, help=WHO_HELP_LIST)
                    if directory else P.field("who", "Who", required=True, help=WHO_HELP_ARN))
        self._who_listed = "directory" if directory else "account"
        f = P.field("who", "Who", "choice", choices=WHO.choices(directory, listing), required=True,
                    allow_other=bool(listing["cut"]), help=WHO.help_words(bool(directory), listing))
        f["search"] = True
        f["placeholder"] = WHO.PLACEHOLDER_DIRECTORY if directory else WHO.PLACEHOLDER
        return f

    def _unmapped_line(self) -> str:
        """Why some groups are not in Who (the Add access form says so)."""
        missing = self._unmapped_groups()
        if not missing:
            return ""
        shown = and_words(missing, most=4, commas_only=True)
        return (f" Not offered: {shown} (no sign-in role yet; pick one in Settings > S3 > Groups).")

    def _unmapped_groups(self) -> list[str]:
        """Groups in the Owner list with no sign-in role (group_grants on): they cannot be picked in Add access."""
        if not self.s.group_grants:
            return []
        kept = self._directory_kept() or {}
        return [n for slug, n in (kept.get("groups") or {}).items() if slug not in self.s.group_roles]

    def _plan_who(self, account: str, bucket: str, fields: dict[str, Any]) -> Any:
        """Add access from the Access card: a person or group from Identity Center, or a role in this account."""
        who, level, folder = self._check_who(fields)
        keep = keeps_both(fields)
        kms = lambda r: self.aws.client("kms", r)  # noqa: E731
        if who.startswith("arn:"):
            if who.split(":")[4:5] != [account]:
                raise PlanRefused({"who": "Only a role or user in this account; other accounts are not offered here"})
            return plan_access(self.aws.s3, account, self.s, bucket, who, level, folder, False, kms, keep=keep)
        region = self.s.identity_center_region or self.s.regions[0]
        aws = self.aws
        try:
            found = DIRECTORY.resolve(lambda service: aws.client(service, region), self.s.identity_store_id, who)
        except LookupError as e:
            raise PlanRefused({"who": str(e)[:1].upper() + str(e)[1:]}) from e
        except Exception as e:
            raise HttpError(502, TR.with_words(e, "Could not read Identity Center just now.")) from e
        people = [p for p in found["people"] if p["user_name"]]
        if found["kind"] == "group" and self.s.group_grants:
            return self._plan_group(account, bucket, found, people, level, folder, who.partition("/")[2], keep)
        if not people:
            raise PlanRefused({"who": f"Group {found['name']} has no one in it" if found["kind"] == "group"
                               else "That person has no user name in Identity Center"})
        # Setting group_grants off (the default): a group's people today each get their own grant, as before.
        principals = [f"person:{account}:{p['user_name']}" for p in people]
        extra = {"who": found["name"], "names": [p["name"] for p in people]}
        return plan_access(self.aws.s3, account, self.s, bucket,
                           principals if found["kind"] == "group" else principals[0], level, folder, False, kms,
                           extra, keep=keep)

    def every_group(self, person: Person) -> dict[str, Any]:
        """Every Identity Center group (name and ID), for the console's People page, read live with the tool's own role and
        never kept. Admins only, as who is in a group is."""
        admins_only(person)
        self._account()         # connected, and to the account the settings name
        region = self.s.identity_center_region or self.s.regions[0]
        aws = self.aws
        try:
            return DIRECTORY.every_group(lambda service: aws.client(service, region), self.s.identity_store_id)
        except DIRECTORY.NoIdentityCenter as e:
            raise NotFound(str(e)) from e
        except Exception as e:
            raise HttpError(502, TR.with_words(e, "Could not read the groups in Identity Center.")) from e

    def group_people(self, group: str, person: Person) -> dict[str, Any]:
        """The people in one Identity Center group, for the console's roles, read live with the tool's own role and never
        kept. group: its name exactly as Identity Center has it, or its ID. Admins only: the answer names people."""
        admins_only(person)
        if not group.strip():
            raise HttpError(400, "name the group: its name in Identity Center, or its ID")
        self._account()         # connected, and to the account the settings name
        region = self.s.identity_center_region or self.s.regions[0]
        aws = self.aws
        try:
            return DIRECTORY.group_people(lambda service: aws.client(service, region), self.s.identity_store_id, group)
        except LookupError as e:
            raise NotFound(str(e)) from e
        except Exception as e:
            raise HttpError(502, TR.with_words(e, "Could not read who is in this group.")) from e

    def _check_who(self, fields: dict[str, Any]) -> tuple[str, str, str]:
        """(who, level, folder) of the Access card's form, refused when one could never be right. Asks AWS nothing."""
        who, level, folder = _text(fields, "who"), _text(fields, "level"), _text(fields, "folder")
        problems: dict[str, str] = {}
        if not who:
            problems["who"] = self._who_empty()
        if level not in ("read", "write", "read-write", "admin"):
            problems["level"] = "Pick Read, Write, Read/write or Admin"
        if level == "admin" and folder.strip("/"):
            problems["folder"] = "Admin is for the whole bucket; leave Folder empty"
        if problems:
            raise PlanRefused(problems)
        if who.isdigit() or (who.startswith("arn:") and ":root" in who):
            raise PlanRefused({"who": "Only a role or user in this account; other accounts are not offered here"})
        ASKED.grant(who if who.startswith("arn:") else "user:someone", level, folder)
        if not who.startswith("arn:"):
            self._typed_who(who)
            if not who.isprintable() or len(who) > 1024:      # never a name there, so the list is not read for it
                raise PlanRefused({"who": "No one in Identity Center has that name or user name; check the spelling"})
        return who, level, folder

    def _plan_point(self, account: str, bucket: str, fields: dict[str, Any]) -> Any:
        """Access points: add (short name, folder, mode, VPC), remove, and grant or revoke on a point. Who on a grant
        is a person or group from the list (as Add access), a user name, or a role ARN in this account."""
        do = _text(fields, "do")
        if do not in AP.DOS:
            raise PlanRefused({"do": f"one of {', '.join(AP.DOS)}"})
        point = _text(fields, "point")
        self._check_point(fields)
        if do in ("add", "remove"):
            return AP.plan_access_point(self.aws, account, self.s, bucket, do, point, folder=_text(fields, "folder"),
                                        mode=_text(fields, "mode") or "read", vpc=_vpc(fields))
        level = _text(fields, "level") or _text(fields, "mode")
        principal, shown = _text(fields, "principal"), ""
        if not principal:
            principal, shown = self._point_principal(account, _text(fields, "who"))
        elif principal.startswith(("person:", "group:")):       # Remove on the point's page: the name its row shows
            kind, who = principal.split(":")[0], (principal.split(":") + ["", ""])[2]
            shown = (DIRECTORY.name_for if kind == "person" else DIRECTORY.group_name_for)(self._directory_kept(), who)
        return AP.plan_access_point(self.aws, account, self.s, bucket, do, point, principal=principal,
                                    grant_mode=level, keep=do == "grant" and keeps_both(fields), who=shown)

    def _check_point(self, fields: dict[str, Any]) -> None:
        """Refuses an access point form whose name, folder, VPC or who could never be right. Asks AWS nothing."""
        do, point = _text(fields, "do"), _text(fields, "point")
        if do not in AP.DOS:
            raise PlanRefused({"do": f"one of {', '.join(AP.DOS)}"})
        if not point and do != "add":           # a new one's empty box: the form's own sentence (check_short)
            raise PlanRefused({"point": "name the access point"})
        ASKED.access_point(do, point, _text(fields, "folder"), _vpc(fields))
        if do not in ("grant", "revoke"):
            return
        level = _text(fields, "level") or _text(fields, "mode")
        principal, who = _text(fields, "principal"), _text(fields, "who")
        if not principal and not who:
            self._refuse_empty_who()
        if not principal and not who.startswith("arn:"):
            self._typed_who(who)                # a name is only ever an Identity Center person or group
        if not principal and "/" in who and not who.startswith("arn:"):
            return                              # a pick from the list, which is read to know whose it is
        if not principal and who.startswith("arn:") and ":root" in who:
            raise PlanRefused({"who": "Only a role or user in this account"})
        try:
            ASKED.grant(principal or (who if who.startswith("arn:") else f"user:{who}"), level, "", point)
        except PlanRefused as e:
            raise PlanRefused({"who" if k == "principal" and not principal else k: v for k, v in e.problems.items()}) from e

    def _typed_who(self, who: str) -> None:
        """Who on Give access (the bucket's and an access point's), when it is not an ARN: a name is an Identity Center
        person or group, so without Identity Center it is refused, saying what to type instead."""
        if not who.startswith("arn:") and self.s.owner_directory != DIRECTORY.IDENTITY_CENTER:
            if not self._offers("identity-center-owners"):     # the same words, without the switch this install has not
                raise PlanRefused({"who": WHO_HELP_ARN})
            raise PlanRefused({"who": f"{WHO_HELP_ARN} To pick people instead, turn on the Owner list from Identity Center in "
                                      "Settings > S3."})

    def _refuse_empty_who(self) -> None:
        """Who left empty: refused, in _who_empty's words."""
        raise PlanRefused({"who": self._who_empty()})

    def _who_empty(self) -> str:
        """Who left empty: the same words as the field's own help (after the search: pick from the list)."""
        if self._who_listed:
            return ("Choose a group, person, role or user from the list first." if self._who_listed == "directory"
                    else "Choose a role or user from the list first.")
        return WHO_HELP_LIST if self.s.owner_directory == DIRECTORY.IDENTITY_CENTER else WHO_HELP_ARN

    def _point_principal(self, account: str, who: str) -> tuple[str, str]:
        """(principal, the name shown for it or "") for a grant on an access point: a role ARN of this account, a user name, or a person or
        group picked from the list (a group by its sign-in role, Settings > S3 > Groups)."""
        if not who:
            self._refuse_empty_who()
        if who.startswith("arn:"):
            if who.split(":")[4:5] != [account] or ":root" in who:
                raise PlanRefused({"who": "Only a role or user in this account"})
            return who, ""
        self._typed_who(who)
        if "/" not in who:
            return f"person:{account}:{who}", DIRECTORY.name_for(self._directory_kept(), who)
        region = self.s.identity_center_region or self.s.regions[0]
        aws = self.aws
        try:
            found = DIRECTORY.resolve(lambda service: aws.client(service, region), self.s.identity_store_id, who)
        except LookupError as e:
            raise PlanRefused({"who": str(e)[:1].upper() + str(e)[1:]}) from e
        except Exception as e:
            raise HttpError(502, TR.with_words(e, "Could not read Identity Center just now.")) from e
        if found["kind"] == "group":
            role = self.s.group_roles.get(who.partition("/")[2], "")
            if not role:
                raise PlanRefused({"who": f"Group {found['name']} has no sign-in role yet (Settings > S3 > Groups)"})
            return f"group:{account}:{found['id']}:role:{role}", found["name"]
        people = [p for p in found["people"] if p["user_name"]]
        if not people:
            raise PlanRefused({"who": "That person has no user name in Identity Center"})
        return f"person:{account}:{people[0]['user_name']}", found["name"]

    def _plan_group(self, account: str, bucket: str, found: dict[str, Any], people: list[dict[str, str]],
                    level: str, folder: str, slug: str, keep: bool = False) -> Any:
        """A group stays one grant: the policy names the group's sign-in
        role, as mapped in Settings > S3 > Groups (setting group_roles), so people who join later get it too. A
        group with no role there cannot be picked."""
        gname = found["name"]
        role = self.s.group_roles.get(slug, "")
        if not role:
            raise PlanRefused({"who": f"Group {gname} has no sign-in role yet, so it cannot be given access as a "
                                      "group. Pick its role in Settings > S3 > Groups, or add its people one by one."})
        kept = self._sign_in_roles()
        names = {r.get("name") for r in (kept or {}).get("roles") or [] if isinstance(r, dict)}
        if kept and kept.get("at") and not kept.get("error") and not kept.get("cut") and role not in names:
            raise PlanRefused({"who": f"Group {gname}'s sign-in role {role} is not in this account's sign-in roles "
                                      "any more. Pick its role again in Settings > S3 > Groups."})
        principal = f"group:{account}:{found['id']}:role:{role}"
        extra = {"who": gname, "members": [p["user_name"] for p in people], "member_names": [p["name"] for p in people]}
        return plan_access(self.aws.s3, account, self.s, bucket, principal, level, folder, False,
                           lambda r: self.aws.client("kms", r), extra, keep=keep)

    def _storage(self, name: str, label: str = "") -> dict[str, Any]:
        """The Storage card: moves per scope, old versions, unfinished uploads, savings and catches."""
        _, region, _, found = self._found(name, self._read_bucket)
        self._must_show(name, found.get("tags") or {})
        reading = (self.state.stats() or {}).get("stats", {}).get("per_bucket", {}).get(name)
        doc = STORAGE.card_theirs(found, region, reading) if self._theirs(found.get("tags") or {}) else \
            STORAGE.card(self.s, found, name, region, reading, label)
        actions = [P.action("storage", "Change storage", form=f"/v1/forms/{REQUEST_TYPE}_storage?bucket={name}",
                            primary=True)]
        if not doc["smart"]:
            actions.append(P.action("smart", "Use Intelligent-Tiering",
                                    plan={"type": REQUEST_TYPE, "action": "storage", "bucket": name, **ON_CARD,
                                          "fields": {"storage": "smart"}},
                                    undo="You can change storage back at any time; objects already moved stay until read "
                                         "(no fee to read them)."))
        if label:
            _for_account(actions, label)
        page = P.detail(f"Storage for {name}", doc["facts"], actions=actions, details=f"s3://{name}/",
                        status=doc["status"], tone="ok")
        if self.sample:
            page["example"] = True
        return page

    # ------------------------------------------------------------ the Files card (own sign-in only)

    def _files(self, name: str, query: dict[str, str]) -> dict[str, Any]:
        """Files of a bucket. The tool's role never touches objects: a console that draws the files page gets it, on the person's
        own sign-in, and an older one the commands to run on that sign-in. Sample mode lists made-up files."""
        self._file_bucket(name)     # the commands-only card bypasses locate, but still embeds the name in commands
        try:
            prefix = FILES.check_prefix(FILES.clean_prefix(query.get("prefix", "")))
        except FILES.FilesRefused as e:
            raise HttpError(400, str(e)) from e
        # A console that draws the files page gets the buttons, on the person's own sign-in (file_buttons.py).
        if BUTTONS.draws():
            return BUTTONS.page(self, name, prefix, query)
        if self.sample:
            many = {name: n} if (n := self.aws.world.profiles.get(name, {}).get("files", 0)) else None
            files = FILES.SampleFilesAccess(self._account(), [name], datetime.fromtimestamp(self.clock(), timezone.utc), many)
            files.files.lock_as(name, self.aws.world.buckets.get(name))
            return self._files_list(name, files.client("s3", "us-east-1"), files.account, prefix, query, example=True)
        given = query.get("region", "")
        region = given if REGION_RE.fullmatch(given) else (self.s.regions or ("us-east-1",))[0]
        link = {**ACCESS.access_doc({}, name, region, self.s, None)["link"], "key": "aws-upload",
                "label": "Upload in AWS", "new_window": True,
                "details": "opens this bucket on AWS's own website, in a new window; sign in there, then Upload"}
        facts = [P.fact("Upload or download in your browser", "Tidewater has no upload button yet. Use Upload in AWS on "
                        "this page: it opens this bucket on AWS's own website.")]
        facts += [{**P.fact(c["label"], c["value"], c.get("details")), "copy": True}
                  for c in FILES.how_lines(name, prefix)]
        facts.append(P.fact("Why your own sign-in", "The console signs no one in to AWS, and the tool's own role "
                            "never reads or writes files."))
        page = P.detail(f"Files in {name}", facts, details=f"s3://{name}/{NAMES.visible(prefix)}")
        page["links"] = [link]
        return page

    def _file_tags(self, name: str, region: str) -> dict[str, str]:
        """A bucket's tags (its owner, who was given access here), read with the tool's role; {} when they can't be read."""
        try:
            return bucket_tags(self.aws.s3(region), name, self._account())
        except Exception:  # noqa: BLE001 - not known: AWS decides on the person's own sign-in
            return {}

    def _sign_in_answers(self, arn: str, name: str, ask: bool) -> dict[str, Any] | None:
        """What this AWS sign-in may do in the bucket, from the reading behind End user services. ask: that page is on, so a reading that
        is not there or old is made; else only one that is there counts."""
        account = self._account()
        if ask:
            aws, settings, state = self.aws, self.s, self.state
            snapshot = self.my_reading.ask(account, self.with_request(lambda: MINE.read(aws, account, settings, state, self.clock)))[0]
        else:
            snapshot = self.my_reading.last(account)
        return MINE.for_sign_in(snapshot, arn, name)

    def _file_bucket(self, name: str) -> str:
        """The bucket a files call names, refused when it is no bucket name. Any bucket of the account: AWS decides."""
        try:
            check_name(name)
        except PlanRefused as e:
            raise _locate_refused(name, e) from e
        return name

    @staticmethod
    def _owner_of(tags: dict[str, str]) -> str:
        owner = (tags.get(TAG_OWNER) or "").strip()
        return f"the owner, {owner}," if owner else "the bucket's owner"

    FILES_PAGE = 200   # folders and files a page of the Files card asks for

    def _files_list(self, name: str, client: Any, owner: str, prefix: str, query: dict[str, str], *,
                    example: bool, buttons: bool = False) -> dict[str, Any]:
        """buttons: for the files page (file_buttons.py): each file's row is marked and has its time as changed, the
        line does not send the person to the commands, and the folder as the bucket has it comes back too."""
        try:
            doc = FILES.list_files(client, name, owner, prefix, after=query.get("after", ""),
                                   search=query.get("q", ""), limit=self.FILES_PAGE)
        except FILES.FilesRefused as e:
            raise NotFound(str(e)) from e
        except Exception as e:
            if buttons and not (query.get("after") and error_code(e) == "InvalidArgument"):
                BUTTONS._refuse(e, name, "list files")
            if error_code(e) in ("AccessDenied", "403"):
                raise HttpError(403, f"your access to {name} does not reach this folder; open a folder it reaches, or "
                                    "ask the bucket's owner") from e
            if query.get("after") and error_code(e) == "InvalidArgument":
                # An old or edited next-page address: S3 refuses its mark.
                raise HttpError(400, "this page's place in the folder is no longer valid (an old or edited address): "
                                     "open the folder again from its first page") from e
            raise _read_trouble(e) from e
        prefix = doc["prefix"]     # as the bucket has it (a slash in front may have been dropped)
        base = f"/v1/pages/buckets/{name}/files"
        rows = []
        if doc["up"] is not None:
            rows.append(P.row("..", "Up one folder", "folder", "idle", open=f"{base}?prefix={quote(doc['up'])}"))
        rows += [P.row(f["key"], NAMES.visible(f["name"]), "folder", "idle", open=f"{base}?prefix={quote(f['key'])}")
                 for f in doc["folders"]]
        own = doc["folder_marker"]     # a file with the folder's own name: shown only when there is something in it
        if own and FILES.is_marker(own["key"], own["size"]):
            own = None
        for f in [*([own] if own else []), *doc["files"]]:
            kind, at = FILES.class_words(f["storage_class"]), DATES.utc_text(f["modified"])
            said = [kind, ARCH.words(f["archive"]), DATES.date_words(f["modified"], "modified ")]
            if buttons:     # the time has a column of its own; under the name only what is out of the ordinary
                said = ["" if f["storage_class"] in (None, "", "STANDARD") else kind, said[1], "" if at else DATES.NO_DATE]
            rows.append({**P.row(f["key"], NAMES.visible(f["name"]) or FILES.OWN_NAME, FILES.size_words(f["size"]), "ok",
                                 details="; ".join(filter(None, said)) or None),
                         **({"file": True, **({"changed": at} if at else {})} if buttons else {}),
                         **({"open": VCARD.address(name, f["key"])} if buttons and VCARD.opens(name, f["key"]) else {})})
        if query.get("after"):
            # A later page: a way back to the folder's first page.
            rows.insert(1 if doc["up"] is not None else 0,
                        P.row(FILES.FIRST_ROW, "First page", "more", "idle", open=f"{base}?prefix={quote(prefix)}"))
        if doc["next"]:
            rows.append(P.row(FILES.NEXT_ROW, "Next page", "more", "idle",
                              open=f"{base}?prefix={quote(prefix)}&after={quote(doc['next'])}"))
        more = f" A page stops at {self.FILES_PAGE}; there are more on the next page." if doc["next"] else ""
        line = (f"s3://{name}/{NAMES.visible(prefix)}: {plural(len(doc['folders']), 'folder')}, {plural(len(doc['files']), 'file')}"
                f" on this page.{more}"
                + ("" if buttons else " Download, upload and share links: tw-s3 get, put and link on your own sign-in."))
        empty = "No files here."
        if not doc["folders"] and not doc["files"] and not own:
            if query.get("q"):
                empty = "No names match your search on this page."
            elif doc["next"] or query.get("after"):
                empty = "No files or folders on this page."
            else:
                empty = "This folder is empty." if prefix else "This bucket is empty."
                if doc["only_deleted"]:
                    empty += " " + FILES.deleted_words(name, prefix)
            # Navigation rows hide the list's empty message, including in the pop-up card.
            if rows:
                line = f"{empty} {line}"
        page = P.list_page(f"Files in {name}", rows, line=line, empty=empty)
        if buttons:
            return {**page, "prefix": prefix}
        if example:
            page["example"] = True
        return _card_view(page)

    def _access(self, name: str, label: str = "") -> dict[str, Any]:
        """The How to access pop-up card: copy boxes are facts with copy: true (older consoles show plain facts)."""
        account, region, client, found = self._found(name, self._describe)
        self._must_show(name, found.get("tags") or {})
        try:
            reach = self._reach(REACH.reach_from(found, name, region, self.s, self.aws.client("accessanalyzer", region),
                                     ACL.read_acl(client, name, account, found), WHY.account_off(self.aws, region, account)))
        except Exception:
            reach = None
        doc = ACCESS.access_doc(found, name, region, self.s, reach, sample=self.sample, page=True)
        # A person who only wants to look is sent to AWS's own page first (the line, the button, the region stay in view);
        # every way below is for apps and scripts, one closed row each (fold) with what it is for, opened by a press.
        ways = [{**P.fact(c["label"], c["value"], c.get("details")), "copy": True} for c in doc["copies"]]
        ways += [P.fact(n["label"], n["value"], n.get("details")) for n in doc["notes"]]
        for f in ways:
            f.update(group=ACCESS.APPS_GROUP, fold=True)
        ways[0]["group_line"] = ACCESS.APPS_LINE
        facts = [P.fact("Region", region)] + ([P.fact("Account", label)] if label else []) + ways
        page = P.detail(f"How to access {name}", facts, details=f"s3://{name}/")
        page["line"] = ACCESS.LOOK_WORDS
        link = dict(doc["link"], new_window=True)
        if label:
            link["details"] = f"sign in to the {label} account in AWS first; " + link["details"]
        page["links"] = [link]
        if self.sample:
            page["example"] = True
        return page

    def _reach_facts(self, found: dict[str, Any], name: str, region: str, account: str,
                     acl: dict[str, Any]) -> list[dict[str, Any]]:
        """Why it is or is not public (public_why.py), then who can reach it, beyond the grants listed as Access facts (those have their Revoke actions)."""
        try:
            analyzer = self.aws.client("accessanalyzer", region)
        except Exception:
            analyzer = None
        try:
            block = WHY.account_block(self.aws.client("s3control", region), account)
        except Exception as e:
            block = WHY.AccountBlock(None, TR.with_case(TR.why(e), e) or "")
        try:
            doc = self._reach(REACH.reach_from(found, name, region, self.s, analyzer, acl, block.off))
        except Exception:
            doc = None
        finding = any(e["source"] == "analyzer-external" and e["public"] for e in (doc or {}).get("entries", []))
        why = [P.fact(*line) for line in WHY.explain(found, acl, block, name, finding)]
        if doc is None:
            return [*why, P.fact("Who can reach it", "could not read just now")]
        others = [e for e in doc["entries"] if e["source"] != "grant"]
        grants_n = len(doc["entries"]) - len(others)
        summary = ACCESS.reach_summary(grants_n, len(others))
        out = [*why, P.fact("Who can reach it", summary, details=" ".join(REACH.beside_the_card(doc["notes"])) or None)]
        for e in others:
            out.append(P.fact("Reach", REACH.entry_line(e), details=REACH.entry_details(e)))
        return out

    def _key_facts(self, found: dict[str, Any], region: str, account: str) -> tuple[KEYS.Key | None, list[dict[str, Any]]]:
        """The bucket's KMS key as KMS has it now, and its line on the page: none when there is nothing to say."""
        try:
            key = KEYS.look(self._kms, found.get("encryption"), region, account)
        except Exception as e:
            return None, [P.fact(KEYS.SETTING, TR.why(e), details=TR.with_case(None, e))]
        return key, [P.fact(KEYS.SETTING, f"{key.says}.", details=key.fix)] if key is not None and key.says else []

    def _copy_facts(self, config: dict[str, Any] | None, found: dict[str, Any], name: str, region: str,
                    account: str) -> tuple[bool, list[dict[str, Any]], list[str]]:
        """What keeps S3 from copying (a line each), how many copies failed and how many wait; then what to add to the Replication
        line's details. Nothing is asked for a bucket without rules."""
        if not (config or {}).get("Rules"):
            return False, [], []
        health = COPIES.look(self.aws.client, config, found.get("versioning"), name, region, account,
                             self.s.replication_role_name, found.get("encryption"), key_aliases=COPIES.aliases(self.s))
        facts = [P.fact(COPIES.PROBLEM, f"{p.says}.", details=p.fix) for p in health.problems]
        facts += [P.fact(COPIES.KEY_SETTING, f"{p.says}.", details=p.fix) for p in health.by_alias]
        more = list(health.unread)
        facts += [P.fact(label, value, details=details or None) for label, value, details in
                  self._copy_numbers(config, name, region, health.regions)]
        if not COPIES.counted(config):
            more.append(COPIES.NOT_COUNTED)
        # This tool's one-time copies (replicate --existing): the newest, and any still running or waiting for a yes.
        seen = JOBS.read(lambda: self.aws.client("s3control", region), account, name)
        if seen["unread"]:
            more.append(f"{seen['unread']}.")
        shown = [d for i, d in enumerate(seen["jobs"]) if i == 0 or d["status"] in JOBS.BLOCKS][:3]
        for d in shown:
            facts.append(P.fact(JOBS.SETTING, d["words"], details=f"Job {d['job_id']}, S3 status {d['status']}. "
                                                                  f"tw-s3 copy-jobs {name} lists them all."))
        return bool(health.problems or health.by_alias), facts, more

    def _copy_numbers(self, config: dict[str, Any] | None, name: str, region: str, regions: dict[str, str]) -> list[tuple[str, str, str]]:
        """COPIES.numbers; at View asked once a day for a bucket, and kept in memory."""
        now = datetime.fromtimestamp(self.clock(), timezone.utc)
        kept = self._copies_seen.get(name) if VIEW_ONLY.on(self) else None
        if kept is None or kept[0] != now.date():
            kept = self._copies_seen[name] = (now.date(), COPIES.numbers(self.aws.cloudwatch, config, name, region, regions, now))
        return kept[1]

    def _report_facts(self, configs: list[dict[str, Any]], client: Any, name: str, region: str,
                      account: str) -> tuple[bool, list[dict[str, Any]], list[str]]:
        """Whether this tool's inventory reports arrive and can be read (inventory_health.py), with the last good date,
        which is kept; then what to add to the Inventory line's details. Nothing is asked for a bucket without one."""
        config = REPORTS.ours(configs)
        more = [REPORTS.NOT_CHECKED] if len(configs) > (config is not None) else []
        if config is None or not hasattr(self.aws, "inventory_reader"):
            return False, [], more
        log = self.s.access_log_buckets.get(region)
        kept = self.state.inventory(name)
        if not REPORTS.looked_for(config, log, self.s.inventory_prefix):
            return False, [], [REPORTS.NOT_CHECKED]
        if config.get("IsEnabled") is not True:
            return False, [P.fact(REPORTS.LABEL, f"Paused. {REPORTS.last_good(kept.get('good'))}")], more
        health, keep = REPORTS.watch(self.aws.inventory_reader, client, name, region, config, kept, account, log,
                                     self.s.inventory_prefix, self.state.clock())
        try:
            self.state.keep_inventory(name, keep)
        except OSError:
            pass        # a state folder that cannot be written must not take the page away
        return health.broken, [P.fact(REPORTS.LABEL, health.says, details=health.details)], more

    def _as_found(self, name: str, region: str, tags: dict[str, str], account: str, found: dict[str, Any]) -> int:
        """How many settings of a bucket managed with only its tags are as they were found; 0 for any other bucket."""
        if AS_FOUND.TAG not in tags:
            return 0
        return AS_FOUND.split(self._live_differences(name, region, tags, account, found, every=True), found, self.s, name)[1]

    def _live_differences(self, name: str, region: str, tags: dict[str, str], account: str,
                          found: dict[str, Any], every: bool = False) -> list[dict[str, Any]]:
        """every: those that are as they were found too (as_found.py)."""
        req = request_from_tags(tags, region)
        if req is None:
            return [{"setting": "tags", "expected": "the recipe's tags", "found": "missing or changed"}]
        try:
            plan = with_grants(build_plan(req, RK.as_written(MARK.as_it_is(self.s, tags)), account, name=name), tags, self.s)
            plan, _ = RK.expect(plan, self.s, found.get("encryption"), lambda e: signed_out(e) is not None)
            if TAG_EMPTYING in tags:  # as the nightly check, a bucket being emptied expects its empty rules
                plan = emptying(plan, tags[TAG_EMPTYING])
            diffs = differences(plan.expected, found)
            return AS_FOUND.split(diffs, found, self.s, name)[0] if AS_FOUND.TAG in tags and not every else diffs
        except PlanRefused as e:
            return [{"setting": "recipe", "expected": "today's settings can rebuild it", "found": REFUSED.line(e.problems)}]

    def _regions(self, person: Person | None = None) -> dict[str, Any]:
        rows = []
        last, _ = self._last()
        result = (last or {}).get("result") or {}
        refused = _error_regions(result)
        inputs, c = self._tab_inputs(person)
        table = region_table(self.s)
        named = {r["region"] for r in table if r["region"] != ANY_REGION}
        here: dict[str, list[dict[str, Any]]] = {}      # the kept buckets by the row they belong to
        sizes: dict[str, float] = {}                    # and the measured GB of each real region
        for b in result.get("buckets", []):
            region = b.get("region")
            if not isinstance(region, str) or not region.strip() or b.get("status") == "missing":
                continue
            here.setdefault(region if region in named else ANY_REGION, []).append(b)
            if (gb := TABS.bucket_gb(inputs.history, c, b["bucket"])) is not None:
                sizes[region] = sizes.get(region, 0.0) + gb
        for r in table:
            name = "Any other standard AWS region" if r["region"] == ANY_REGION else r["region"]
            can = ", ".join(r["sensitivities"]) or ("nothing yet: every sensitivity level needs your own encryption key "
                                                    "there, and there is none")
            extra = [] if r["new_buckets"] else ["existing buckets only"]
            extra += ["default"] if r["default"] else []
            found = here.get(r["region"], [])
            states = {b.get("status") for b in found}
            tone = "idle" if not r["new_buckets"] else "ok" if r["sensitivities"] else "attention"
            details = f"Encryption key (KMS): {r['kms_key'] or 'none'}; log bucket: {r['access_log_bucket'] or 'none'}"
            # One chip: what needs a look first, then how its buckets are, then whether it is ready for one.
            if r["region"] in refused:   # the last check could not read buckets here
                details += "; " + _refused_words(refused.pop(r["region"]), r["region"])
                chip, tone = "Could not be read", "attention"
            elif "differs" in states:
                chip, tone = ROWS.region_chip(sum(b.get("status") == "differs" for b in found)), "attention"
            elif states - {"ok"}:
                chip, tone = "Not all read", "attention"
            elif r["new_buckets"] and not r["sensitivities"]:
                chip = "Needs an encryption key"
            elif found:
                chip, tone = in_sync_words({"buckets": found})[0], "ok"
            else:
                chip = "Ready" if r["new_buckets"] else "Not offered"
            gb = [g for b in found if (g := TABS.bucket_gb(inputs.history, c, b["bucket"])) is not None]
            held = TABS.size_words(sum(gb) if gb else None)
            makes = f"Can make: {can}" + (f" ({', '.join(extra)})" if extra else "")
            row = P.row(r["region"], name, chip, tone, details=details)
            figures = [ROWS.figure("Buckets", f"{len(found):,}")] if result else []
            rows.append({**row, "line": makes, "rich": ROWS.rich(figures + ([ROWS.figure("Size", held)] if found else []))})
        line = "Where you can make buckets, and how sensitive their files may be."
        told = set(refused)
        if refused:   # regions the settings do not name, where the last check found buckets it could not read
            line += " " + "; ".join(f"{region}: {_refused_words(codes, region)}" for region, codes in sorted(refused.items())) + "."
        if ANY_REGION not in {r["region"] for r in table} and (others := [
                b for b in here.get(ANY_REGION, []) if b["region"] not in told]):
            line += (f" {plural(len(others), 'bucket')} in regions not in the settings: "
                     f"{', '.join(sorted({b['region'] for b in others}))}.")
        doc = P.list_page("Regions", rows, line=line)
        doc["head"] = self._tab_head(inputs, c)
        shown = [r for r in table if r["region"] != ANY_REGION]
        if board := ROWS.regions_board(shown, self.s.default_region, sizes, inputs, c, logs=self._offers("access-logs")):
            doc["board"] = board
        return doc

    # ------------------------------------------------------------ forms

    def many_tool(self) -> Any:
        """The tool the pages for many buckets work on: this one, in sample mode one with a larger made-up account."""
        if not self.sample:
            return self
        with self._many_sample_lock:
            if self._many_sample is None:
                from .many_sample import build
                self._many_sample = build(self.s, self.state.folder / "many-sample", self.clock)
                self._many_sample.changes = self.changes
            return self._many_sample

    def _sample_of(self, bucket: Any) -> Any:
        """Sample mode: the larger account's tool for a bucket that only that account has, once its pages were opened; else None."""
        other = self._many_sample
        return other if other is not None and bucket in other.aws.world.buckets and bucket not in self.aws.world.buckets else None

    def form(self, key: str, query: dict[str, str], person: Person) -> dict[str, Any]:
        """GET /v1/forms/KEY: one form, with its fixed answers as hidden fields."""
        if other := self._sample_of(query.get("bucket")):
            return other.form(key, query, person)
        return carry_fixed_fields(self._form(key, query, person))

    def _form(self, key: str, query: dict[str, str], person: Person) -> dict[str, Any]:
        if key == TAGS_FORM:        # the console opens it from Settings, Tags, with an id of GET /v1/tags
            bucket = query.get("id", "")
            if not bucket:
                raise PlanRefused({"id": "name the bucket"})
            check_name(bucket)
            return P.form(f"Change the tags of {bucket}", self._change_tag_fields(bucket)[:1], submit_label="Continue",
                          plan={"type": REQUEST_TYPE, "action": "change", "bucket": bucket})
        if bucket := query.get("bucket", ""):       # before the member account's role or the bucket is asked for
            if key in (f"{REQUEST_TYPE}_table_namespace", f"{REQUEST_TYPE}_table_maintenance"):
                ASKED.table_bucket(self.s, "show", bucket, query.get("region", ""))
            else:
                check_name(bucket)
        if key == f"{REQUEST_TYPE}_access_point_grant" and query.get("point"):
            ASKED.access_point("grant", query["point"])
        if not OFFERED.asks(self.s, key.removeprefix(f"{REQUEST_TYPE}_")):      # as a form that does not exist
            raise NotFound(f"no form {key!r}; reload the console")
        if "account" in query:
            label = query["account"]
            form = self._member(label).form(key, {k: v for k, v in query.items() if k != "account"}, person)
            form["submit"]["plan"]["account"] = label
            form["title"] += f" ({label})"
            return form
        s = self.s
        retention = [*([{"value": NEVER_WORD, "label": "Never: kept until you delete them"}] if s.never_delete else []),
                     *({"value": k, "label": f"{k} ({v} days)"} for k, v in s.retention_presets.items())]
        encryption = P.field("sensitivity", ENCRYPTION_LABEL, "choice", choices=encryption_choices(s), required=True,
                             help=encryption_help(s), default=encryption_default(s))
        if key == f"{REQUEST_TYPE}_adopt":
            if not query.get("bucket"):
                raise PlanRefused({"bucket": "name the bucket: ?bucket=NAME"})
            return self._choose_form(query["bucket"], person, retention)
        if key == REQUEST_TYPE:
            regions = [r for r in s.regions if r != ANY_REGION]
            any_region = ANY_REGION in s.regions
            standard, own_key = standard_sensitivity(s), own_key_sensitivity(s)
            if own_key:
                if not NEW.key_anywhere(s, regions, any_region):    # grey: no region of this form has a key yet
                    encryption["choices"] = [{**c, "disabled": True} if c["value"] == own_key else c for c in encryption["choices"]]
                else:
                    encryption["help"] += " " + NEW.OWN_KEY_COST
                encryption["help_card"] = dict(NEW.KEY_CARD)
            if standard and own_key_sensitivity(s) and not express.own_key_offered(s):
                # With a high-speed bucket the list leaves out your own key (`hide`), goes back to Standard and says why. A console
                # that does not know `hide` still lists it; picked there, it is refused in the same words (express.create).
                words = {"label": ENCRYPTION_LABEL, "placeholder": "", "required": True}
                encryption |= {"vary": {"field": "kind", "values": {
                    "general": {**words, "default": encryption["default"], "help": encryption["help"]},
                    "express": {**words, "default": standard, "help": f"{ENCRYPTION_HELP} {EXPRESS_ENCRYPTION_HELP}",
                                "hide": [own_key_sensitivity(s)]}}}}
            code = new_code()
            pattern = s.creation_pattern(name_pattern(s, strict=False))
            # The console fills suggestions in one pass, so the Project field cannot follow the Owner and feed
            # the name in the same step: it starts with the signed-in person's username instead (Personal is
            # the default), and the plan puts the right name in when the person changes Owner or region.
            # Two sets of layout hints on the same fields (console contract section 4). `look: calm` (new_form.py):
            # the fields in this order without headings, then the rows under
            # "Already set for you" (`row`). A console that does not know it goes by `group`, `more` and the chips,
            # and one older still draws the fields in this order with the line.
            owner = self._owner_field(person, required=True) | {"missing": NEW.OWNER_MISSING}
            mine = OWNERS.personal_start(person, owner.get("default"))
            personal = mine or PERSONAL_PICK      # the Personal choice's value: it starts the suggested name
            projects = TAGS.rules(s, strict=False).get(TAG_PROJECT)
            offered = self._project_choices(personal, mine, projects)
            only = regions[0] if len(regions) == 1 and not any_region else None     # said under the form, not asked
            basics = [
                # One pull-down in place of Project or Personal and the box beside it:
                # Personal first, then the projects the managed buckets already use (the kept check),
                # and "Add a new project…" for a new one. The plan reads it back as scope and project
                # (_project_pick), so plan input and the command line are as they were.
                P.field("project", "Project", "choice", required=True, default=personal,
                        allow_other=projects is None or projects.any_value, choices=offered,
                        help=project_help(pattern), pattern=PROJECT_PATTERN)
                | {"other": dict(PROJECT_OTHER), "missing": NEW.PROJECT_MISSING, "wrong": NEW.PROJECT_WRONG},
                owner,
                *([P.field("purpose", "Purpose", required=True, help="A short word for the name, like exports",
                           pattern="^[a-z][a-z0-9-]*$")] if "{purpose}" in pattern else []),
                P.field("environment", "Environment", "choice", choices=TAG_LIST.environments(s), required=True,
                        default=TAG_LIST.start(s), allow_other=TAG_LIST.new_ones(s),
                        help=ENVIRONMENT_HELP if "{environment}" in pattern else ENVIRONMENT_HELP_TAG_ONLY),
                *([] if only else [P.field("region", "Region", "choice", choices=regions, default=s.default_region, required=True,
                                           allow_other=any_region)]),
                encryption,
            ]
            # Under Advanced settings: the bucket kind first, in plain words. The
            # line under it follows its own answer (one entry per answer, each keeping that answer).
            kind_words = {"label": KIND_LABEL, "placeholder": "", "required": True}
            zone = express.zone_example(s.default_region)
            such_as = f", for example {zone}" if zone else ""
            rare = [
                P.field("kind", KIND_LABEL, "choice", choices=[
                    {"value": "general", "label": "Standard bucket"},
                    {"value": "express", "label": "High-speed bucket"}], default="general", required=True,
                        help=GENERAL_KIND_HELP)
                 | {"vary": {"field": "kind", "values": {
                     "general": {**kind_words, "default": "general", "help": GENERAL_KIND_HELP},
                     "express": {**kind_words, "default": "express", "help": EXPRESS_KIND_HELP}}}},
                # The console's `vary` changes a field's words, never hides it: the field stays, and says whom it is for.
                P.field("zone", "Data center", help=ZONE_HELP + such_as)
                 | {"vary": {"field": "kind", "values": {
                     "express": {"label": "Data center", "placeholder": zone, "default": "", "required": True,
                                 "help": ZONE_HELP_EXPRESS + such_as + "."}}}}
                 | {"only_when": {"field": "kind", "values": ["express"]}, "pattern": NEW.ZONE_PATTERN,
                    "missing": express.zone_problem("", s.default_region),
                    "wrong": express.zone_problem(f"{s.default_region}a", s.default_region),
                    "help_card": NEW.zone_card(regions, s.default_region, any_region) | STEPS.zone_help(regions, any_region)},
                P.field("retention", "Delete files after", "choice", choices=retention, required=True,
                        default=s.new_retention or None, allow_other=True,
                        pattern=NEW.or_own(retention, f"[0-9]{{1,{len(str(s.max_retention_days))}}}"))
                | {"other": NEW.days_other(s), "missing": NEW.days_wrong(s), "wrong": NEW.days_wrong(s)},
                P.field("description", "Description") | {"placeholder": "like Nightly CRM exports"},
            ]
            folded = []
            if s.layouts:
                folded.append(P.field("layout", "Folder layout", "choice", choices=list(s.layouts),
                                      help="Folders made at the start."))
            folded.append(P.field("folders", "Folders", help=NEW.FOLDERS_HELP) | {"placeholder": "raw, exports=30"})
            storage_choices = [{**c, "label": STORAGE_LABELS.get(c["value"], c["label"]),
                                **({"line": NEW.STORAGE_LINES[c["value"]]} if c["value"] in NEW.STORAGE_LINES else {})}
                               for c in STORAGE.choices(s, keep=False) if c["value"] != STORAGE.CUSTOM]
            storage_words = {"label": STORAGE_LABEL, "placeholder": "", "required": True}
            # A high-speed bucket has one tier and is refused with any moves: while that kind is the answer, the
            # field is Standard only, with nothing else to pick (and goes back to its own start after).
            storage = P.field("storage", STORAGE_LABEL, "choice", choices=storage_choices, allow_other=True,
                              required=True, default=s.default_storage, help=STORAGE_HELP,
                              pattern=NEW.or_own(storage_choices, NEW.STEPS)) | {
                "other": dict(NEW.STEPS_OTHER), "missing": NEW.STEPS_WRONG, "wrong": NEW.STEPS_WRONG,
                "vary": {"field": "kind", "values": {
                    "general": {**storage_words, "default": s.default_storage, "help": STORAGE_HELP},
                    "express": {**storage_words, "default": "standard", "help": STORAGE_HELP_EXPRESS, "allow_other": False,
                                "hide": [c["value"] for c in storage_choices if c["value"] != "standard"]}}}}
            # `more: false` keeps Storage tiering and Tags in the main window (the console would fold a field
            # that already has its answer); `more: true` folds the rest. A required field with no starting
            # answer is never folded (Delete files after, when the settings give it none).
            says = NEW.row_words(s)
            fields = [P.field("name", "Bucket name", help="Filled in with a suggestion ("
                              + _pattern_words(pattern) + "); change it to name the bucket yourself.",
                              pattern=NEW.NAME_PATTERN, suggest=self._name_suggestion(code))
                      | {"wrong": NEW.NAME_WRONG, "suffix": {"field": "kind", "values": {"express": "--{zone}--x-s3"}}},
                      *({**f, "group": "Basics", "more": False} for f in basics),
                      {**storage, "group": "Storage", "more": False, "width": "full"},   # room for its line of help
                      {**self._new_tags_field(), "group": "Tags", "more": False},
                      # Data protection is its own box in the main window, greyed until the person ticks its box
                      # (the hint `locked`): no `more` on any of its fields, as the console's contract asks. An
                      # older console draws the three fields openly and folds them by its own rule.
                      *({**f, "row": {**NEW.PROTECTION_ROW, **says.get(f["key"], {})}} for f in PROTECTION.form_fields(s.old_version_days)),
                      *({**f, "row": {**NEW.MORE_ROW, **says.get(f["key"], {})},
                         "more": not (f.get("required") and f.get("default") in (None, ""))} for f in rare),
                      *({**f, "row": NEW.MORE_ROW, "group": "Folders", "more": True} for f in folded),
                      *([P.field("region", "Region", "hidden", default=only)] if only else []),
                      P.field("code", "Code", "hidden", default=code),
                      # Sent back as it came: which answer of Project is Personal (_project_pick).
                      P.field("personal", "Personal", "hidden", default=personal)]
            form = P.form("New bucket", fields, submit_label="Continue",
                          plan={"type": REQUEST_TYPE, "action": "create"},
                          line="Every bucket gets the fixed guardrails: public access blocked, ACLs off, "
                               "encryption and TLS only. General buckets also have versioning.")
            form["chips"] = list(GUARDRAIL_CHIPS)
            form |= {"look": NEW.LOOK, "promise": NEW.PROMISE, **({"foot": NEW.foot(only)} if only else {})}
            return form
        if key == f"{REQUEST_TYPE}_notify":
            bucket = query.get("bucket", "")
            if not bucket:
                raise PlanRefused({"bucket": "name the bucket"})
            return P.form(f"Event notifications for {bucket}", [
                P.field("event", "Object event", "choice", choices=tuple(EVENTS), required=True),
                P.field("folder", "Folder", help="Leave empty for the whole bucket"),
                P.field("target", "Send to (its ARN)", required=True,
                        help="AWS's full name (ARN) of where the events go.")],
                submit_label="Continue", plan={"type": REQUEST_TYPE, "action": "notify", "bucket": bucket},
                line=NOTIFY_LINE)
        if key == f"{REQUEST_TYPE}_cors":
            bucket = query.get("bucket", "")
            if not bucket:
                raise PlanRefused({"bucket": "name the bucket"})
            return P.form(f"CORS for {bucket}", [
                P.field("shape", "Browsers may", "choice", required=True, default="read",
                        choices=[{"value": "read", "label": "read (GET, HEAD)"},
                                 {"value": "upload", "label": "upload (PUT)"},
                                 {"value": "read-upload", "label": "read and upload (GET, PUT, HEAD)"},
                                 {"value": "off", "label": "off (remove CORS)"}]),
                P.field("origins", "Websites", "list",
                        help="One per line, like https://app.example.com (http:// only for localhost)")],
                submit_label="Continue", plan={"type": REQUEST_TYPE, "action": "cors", "bucket": bucket},
                line="Replaces the bucket's CORS rules with one rule. Requests still need a valid signature.")
        if key == f"{REQUEST_TYPE}_scan":
            bucket = query.get("bucket", "")
            if not bucket:
                raise PlanRefused({"bucket": "name the bucket"})
            return P.form(f"Malware scanning for {bucket}", [
                P.field("choice", "Scan new uploads", "choice", required=True, default="on", choices=[
                    {"value": "on", "label": "On"}, {"value": "off", "label": "Off"}]),
                P.field("folder", "Folder", help="Leave empty for all uploads or to switch off")],
                submit_label="Continue", plan={"type": REQUEST_TYPE, "action": "scan", "bucket": bucket},
                line="GuardDuty tags scanned objects. Charges apply.")
        if key == f"{REQUEST_TYPE}_network":
            bucket = query.get("bucket", "")
            if not bucket:
                raise PlanRefused({"bucket": "name the bucket"})
            return P.form(f"Network-only access for {bucket}", [
                P.field("choice", "Requests may come from", "choice", required=True, default="only", choices=[
                    {"value": "only", "label": "Only the networks below"},
                    {"value": "any", "label": "Any network (take the rule off)"}]),
                P.field("kind", "Networks are", "choice", default="vpce", choices=[
                    {"value": "vpce", "label": "VPC endpoints (vpce-...)"},
                    {"value": "vpc", "label": "VPCs (through their S3 endpoints)"}]),
                P.field("ids", "Network ids", "list", help=f"One per line, like {NET.EXAMPLE['vpce']}; at most {NET.MAX_IDS}")],
                submit_label="Continue", plan={"type": REQUEST_TYPE, "action": "network", "bucket": bucket},
                line="Everything else is refused, the AWS console and share links from home too; the tool's, backup "
                     "and replication roles never are.")
        if key == f"{REQUEST_TYPE}_access_point":
            bucket = query.get("bucket", "")
            if not bucket:
                raise PlanRefused({"bucket": "name the bucket"})
            return P.form(POINT.TITLE, self._new_point_fields(bucket), submit_label="Continue",
                          plan={"type": REQUEST_TYPE, "action": "access-point", "bucket": bucket, "fields": {"do": "add"}},
                          line=POINT.line(bucket)) | {"look": NEW.LOOK}
        if key == f"{REQUEST_TYPE}_table_bucket":
            return self._table_bucket_form(person, encryption)
        if key in (f"{REQUEST_TYPE}_table_namespace", f"{REQUEST_TYPE}_table_maintenance"):
            bucket, region = query.get("bucket", ""), query.get("region", "")
            if not bucket:
                raise PlanRefused({"bucket": "name the table bucket"})
            if key.endswith("namespace"):
                return P.form(**TABLE_FORM.add_form(bucket, self._namespaces_there(bucket, region)), submit_label="Continue",
                              plan={"type": REQUEST_TYPE, "action": "tables", "bucket": bucket,
                                    "fields": {"do": "namespace", "region": region}}) | {"look": NEW.LOOK}
            return P.form(f"File removal for {bucket}", [
                P.field("choice", "Unreferenced file removal", "choice", required=True, default="on", choices=[
                    {"value": "on", "label": "On"}, {"value": "off", "label": "Off"}]),
                P.field("unreferenced_days", "Marked noncurrent after (days)", default=str(s.tables_unreferenced_days)),
                P.field("noncurrent_days", "Deleted after (days)", default=str(s.tables_noncurrent_days),
                        help="Deleted files cannot be brought back")],
                submit_label="Continue",
                plan={"type": REQUEST_TYPE, "action": "tables", "bucket": bucket,
                      "fields": {"do": "maintenance", "region": region}},
                line="Files no table refers to any more (left by compaction and expired snapshots) are marked "
                     "noncurrent, then deleted.")
        if key == f"{REQUEST_TYPE}_access_point_grant":
            bucket, point = query.get("bucket", ""), query.get("point", "")
            if not bucket or not point:
                raise PlanRefused({"bucket": "name the bucket and the access point"})
            mode, folder = self._point_mode(bucket, point)
            who = self._who_field(person)
            # A read-only point offers only Read (the point's own rules refuse writes, and so does the plan).
            levels = [GIVE_READ] if mode == "read" else [GIVE_READ, GIVE_WRITE, GIVE_READ_WRITE]
            reach = (f"They only reach the folder {folder}." if folder else
                     "It covers the whole bucket." if mode else "They only reach what the access point covers.")
            return P.form(f"{GIVE_TITLE} on access point {point}", [
                who,
                level_field(levels, READ_ONLY_POINT if mode == "read" else ""),
                *([] if mode == "read" else [other_levels_field()])],
                submit_label="Continue",
                plan={"type": REQUEST_TYPE, "action": "access-point", "bucket": bucket,
                      "fields": {"do": "grant", "point": point}},
                line=f"Choose who can use this access point and what they can do. {reach}")
        if key == f"{REQUEST_TYPE}_replicate":
            bucket = query.get("bucket", "")
            if not bucket:
                raise PlanRefused({"bucket": "name the bucket"})
            no_yes = [{"value": "no", "label": "no"}, {"value": "yes", "label": "yes"}]
            return P.form(f"Replication for {bucket}", [
                P.field("destination", "Copy to (a managed bucket), or off", required=True,
                        help="off stops copying; copies already made are kept"),
                P.field("folder", "Folder", help="Leave empty for the whole bucket"),
                P.field("account", "Destination account", help="Only for another account (setting replication_accounts)"),
                P.field("storage_class", "Storage class of the copies", "choice", 
                        choices=[{"value": c, "label": PW.class_name(c)} for c in REPLICATION_CLASSES],
                        default="STANDARD"),
                P.field("deletes", "Copy deletes too", "choice", choices=no_yes, default="no"),
                P.field("existing", "Also copy what is already there, once", "choice", choices=no_yes, default="no",
                        help="S3 Batch Replication: charged per object, cost in the plan")],
                submit_label="Show the plan and its cost",
                plan={"type": REQUEST_TYPE, "action": "replicate", "bucket": bucket},
                line="S3 copies new objects; the tool never reads them. Replaces the bucket's replication rules.")
        if key == f"{REQUEST_TYPE}_tiering":
            bucket = query.get("bucket", "")
            if not bucket:
                raise PlanRefused({"bucket": "name the bucket"})
            return P.form(f"Archive tiers for {bucket}", [
                P.field("choice", "Archive tiers", "choice", choices=TIERING_CHOICES, required=True, default="on"),
                P.field("folder", "Folder", help="Leave empty for the whole bucket"),
                P.field("archive_days", "Archive Access after (days unread)", default=str(s.tiering_archive_days),
                        pattern="^[0-9]{0,3}$", help="90 to 730; empty to skip this tier"),
                P.field("deep_days", "Deep Archive Access after (days unread)", default=str(s.tiering_deep_days),
                        pattern="^[0-9]{0,3}$", help="180 to 730; empty to skip this tier")],
                submit_label="Continue", plan={"type": REQUEST_TYPE, "action": "tiering", "bucket": bucket},
                line="Only Intelligent-Tiering objects move. Archived objects must be restored (hours) before reading.")
        if key == f"{REQUEST_TYPE}_clean_up":
            return CLEANUP.form(self, query)
        if key == f"{REQUEST_TYPE}_storage":
            bucket = query.get("bucket", "")
            if not bucket:
                raise PlanRefused({"bucket": "name the bucket"})
            try:   # the bucket's folders, for the Where choice; a plain Folder box if it cannot be read now
                account = self._account()
                _, client = locate(self.aws.s3, s, bucket, account)
                folders = [f.partition("=")[0] for f in bucket_tags(client, bucket, account).get(TAG_FOLDERS, "").split()]
            except Exception:
                # A plain Folder box when the folders cannot be read now.
                folders = []
            return P.form(f"Storage for {bucket}", STORAGE.form_fields(s, folders), submit_label="Continue",
                          plan={"type": REQUEST_TYPE, "action": "storage", "bucket": bucket}, line=STORAGE.LINE)
        if key == f"{REQUEST_TYPE}_inventory":
            bucket = query.get("bucket", "")
            if not bucket:
                raise PlanRefused({"bucket": "name the bucket"})
            return P.form(f"Inventory reports for {bucket}", [
                P.field("frequency", "Report", "choice", choices=INVENTORY_CHOICES, required=True, default="weekly"),
                P.field("versions", "Versions listed", "choice", choices=INVENTORY_VERSIONS, default="current")],
                submit_label="Continue", plan={"type": REQUEST_TYPE, "action": "inventory", "bucket": bucket},
                line="S3 writes a CSV list of the objects to the region's access-log bucket.")
        if key == f"{REQUEST_TYPE}_lock":
            bucket = query.get("bucket", "")
            if not bucket:
                raise PlanRefused({"bucket": "name the bucket"})
            return P.form(f"Turn on object lock for {bucket}", PROTECTION.existing_fields(),
                          submit_label="Continue", plan={"type": REQUEST_TYPE, "action": "lock", "bucket": bucket},
                          line=PROTECTION.EXISTING_LINE)
        if key == f"{REQUEST_TYPE}_metrics":
            return self._metrics_form()
        if key == f"{REQUEST_TYPE}_limit":
            bucket = query.get("bucket", "")
            if not bucket:
                raise PlanRefused({"bucket": "name the bucket"})
            return P.form(f"Size limit for {bucket}", [
                P.field("limit_gb", "Size limit (GB), or off", required=True, pattern="^([0-9]{1,8}|off)$",
                        help="Whole GB. off removes the bucket's own limit (a limit in the settings then applies)")],
                submit_label="Continue", plan={"type": REQUEST_TYPE, "action": "limit", "bucket": bucket},
                line="Over the limit, the Overview and Needs you say so. Nothing is blocked: S3 has no size quota.")
        if key == f"{REQUEST_TYPE}_backup":
            bucket = query.get("bucket", "")
            if not bucket:
                raise PlanRefused({"bucket": "name the bucket"})
            price = f"${s.backup_cents_per_gb_month / 100:.2f}"
            return P.form(f"Backups for {bucket}", [
                P.field("schedule", "Back up", "choice", choices=BACKUP_CHOICES, required=True, default="daily",
                        help="At 05:00 UTC. off removes the plan; backups already made are kept"),
                P.field("days", "Keep each backup for (days)", default="35", pattern="^[0-9]{1,4}$")],
                submit_label="Show the plan and its cost",
                plan={"type": REQUEST_TYPE, "action": "backup", "bucket": bucket},
                line=f"AWS Backup storage costs about {price} per GB a month; the plan shows the estimate.")
        if key == f"{REQUEST_TYPE}_access":
            bucket = query.get("bucket", "")
            if not bucket:
                raise PlanRefused({"bucket": "name the bucket"})
            who = self._who_field(person)
            return P.form(f"{GIVE_TITLE} to {bucket}", [
                who,
                level_field(GIVE_LEVELS),
                P.field("folder", "Folder", help="Leave empty for the whole bucket (Admin is always the whole bucket)"),
                other_levels_field()],
                submit_label="Continue", plan={"type": REQUEST_TYPE, "action": "grant", "bucket": bucket},
                # What it does and what stays safe; the policies it writes are in the plan's exact changes.
                line=GIVE_LINE + (("" if not s.owner_directory else " A group stays one grant: people who join it "
                                   "later get access too." if s.group_grants else
                                   " A group gives each of its people their own grant.")) + self._unmapped_line())
        if key == f"{REQUEST_TYPE}_grant":
            bucket = query.get("bucket", "")
            if not bucket:
                raise PlanRefused({"bucket": "name the bucket"})
            modes = tuple(m for m in TYPED if m != "replicate" or self._offers("replicate-access-with-key")
                          or not self._own_key(bucket))
            return P.form(f"Grant access to {bucket}", [
                P.field("principal", "Role or user ARN, or account number", required=True),
                P.field("mode", "Object access", "choice", choices=modes, required=True),
                P.field("folder", "Folder", help="Leave empty for the whole bucket"),
                other_levels_field()],
                submit_label="Continue", plan={"type": REQUEST_TYPE, "action": "grant", "bucket": bucket})
        if key == f"{REQUEST_TYPE}_change":
            bucket = query.get("bucket", "")
            if not bucket:
                raise PlanRefused({"bucket": "name the bucket: ?bucket=NAME"})
            now = (self.state.entry(bucket) or {}).get("owner")
            answers = encryption_choices(s)
            fields = [
                self._owner_field(person, required=False, now=now),
                P.field("description", "Description", help="New words for what it holds; leave empty to keep them"),
                P.field("retention", "Delete files after", "choice", choices=retention, allow_other=True,
                        help="Leave empty to keep it as it is"),
                # No answer keeps the bucket as it is. An answer the bucket already has (a bucket tagged public is on
                # Standard, a restricted one on its own key) changes nothing either: plan_change, by_key.
                # The only answer the settings leave is filled in: without a default the console would start at "None".
                P.field("sensitivity", ENCRYPTION_LABEL, "choice", choices=answers,
                        help=ENCRYPTION_ONE_HELP if len(answers) == 1 else ENCRYPTION_CHANGE_HELP,
                        default=answers[0]["value"] if len(answers) == 1 else None),
                P.field("transitions", "Storage transitions", "list",
                        help="Replace all rules, one per line. Use [folder=]CLASS:DAYS or a preset. "
                             "Blank keeps rules, off clears them. " +
                             ", ".join(f"{k} ({v})" for k, v in s.transition_presets.items())),
                P.field("add_folders", "Add folders", "list", help="One per line: name or name=days"),
                P.field("remove_folders", "Remove folders", "list"),
                *self._change_tag_fields(bucket),
            ]
            return P.form(f"Change {bucket}", fields, submit_label="Continue",
                          plan={"type": REQUEST_TYPE, "action": "change", "bucket": bucket},
                          line="A change that would loosen a guardrail is refused.")
        raise NotFound(f"no form {key!r}; reload the console")

    def _table_bucket_form(self, person: Person, encryption: dict[str, Any]) -> dict[str, Any]:
        """New table bucket: New bucket's calm layout and parts, with the words of table_form.py."""
        s, regions = self.s, TABLES.regions(self.s)
        only = regions[0] if len(regions) == 1 else None      # said under the form, not asked
        code = new_code()
        pattern = name_pattern(s, strict=False)
        owner = self._owner_field(person, required=True) | {"missing": TABLE_FORM.OWNER_MISSING, "row": NEW.OWNER_ROW}
        mine = OWNERS.personal_start(person, owner.get("default"))
        personal = mine or PERSONAL_PICK
        projects = TAGS.rules(s, strict=False).get(TAG_PROJECT)
        starts = pattern.startswith(("{scope}", "{project}"))
        named = "{scope}" in pattern or "{project}" in pattern
        project = P.field("project", "Project", "choice", required=True, default=personal, pattern=PROJECT_PATTERN,
                          allow_other=projects is None or projects.any_value, choices=self._project_choices(personal, mine, projects),
                          help=TABLE_FORM.PROJECT_HELP if starts else TABLE_FORM.IN_NAME if named else PROJECT_HELP_TAG_ONLY) | {
            "other": dict(TABLE_FORM.PROJECT_OTHER), "missing": TABLE_FORM.PROJECT_MISSING, "wrong": TABLE_FORM.PROJECT_WRONG}
        if starts:
            project = TABLE_FORM.by_answer(project, {personal: TABLE_FORM.PERSONAL_HELP})
        own_key, kinds = own_key_sensitivity(s), len(encryption["choices"])
        encryption = {**encryption, "help": TABLE_FORM.encryption_help(any(r in s.kms_keys for r in regions), kinds)}
        if own_key:
            encryption["help_card"] = dict(TABLE_FORM.KEY_CARD)
            keyless = [r for r in regions if r not in s.kms_keys]
            if len(keyless) == len(regions):        # grey: no region of this form has a key yet
                encryption["choices"] = [{**c, "disabled": True} if c["value"] == own_key else c for c in encryption["choices"]]
            elif keyless and kinds > 1:             # in a region without one the list leaves it out and says why
                words = {"label": ENCRYPTION_LABEL, "placeholder": "", "required": True}
                encryption["vary"] = {"field": "region", "values": {
                    r: {**words, "default": standard_sensitivity(s), "help": TABLE_FORM.encryption_help(False, kinds), "hide": [own_key]}
                    for r in keyless}}
        fields = [
            P.field("name", TABLE_FORM.NAME_LABEL, pattern=TABLE_FORM.NAME_PATTERN, suggest=self._table_name_template(code))
            | {"wrong": TABLE_FORM.NAME_WRONG},
            project,
            *([P.field("purpose", "Purpose", required=True, help="A short word for the name, like exports", pattern="^[a-z][a-z0-9-]*$")]
              if "{purpose}" in pattern else []),
            P.field("environment", "Environment", "choice", choices=TAG_LIST.environments(s), required=True, default=TAG_LIST.start(s),
                    allow_other=TAG_LIST.new_ones(s), help=TABLE_FORM.IN_NAME if "{environment}" in pattern else ENVIRONMENT_HELP_TAG_ONLY),
            *([] if only else [P.field("region", "Region", "choice", choices=regions, required=True, default=regions[0])]),
            encryption,
            {**self._new_tags_field(), "more": False},
            owner,
            *TABLE_FORM.advanced(s, regions, {r: self._table_connected(r) for r in regions}),
            *([P.field("region", "Region", "hidden", default=only)] if only else []),
            P.field("code", "Code", "hidden", default=code),
            P.field("personal", "Personal", "hidden", default=personal)]
        form = P.form("New table bucket", fields, submit_label="Continue", line=TABLE_FORM.LINE,
                      plan={"type": REQUEST_TYPE, "action": "tables", "fields": {"do": "new"}})
        return form | {"intro": TABLE_FORM.LINE, "look": NEW.LOOK, "promise": TABLE_FORM.PROMISE, **({"foot": NEW.foot(only)} if only else {})}

    def _table_connected(self, region: str) -> bool | None:
        """Whether Athena, Redshift and EMR are connected to the region's table buckets; None when AWS gave no answer."""
        try:
            self._connected()
            return TABLES.read_catalog(self.aws.client("glue", region)) is not None
        except Exception:       # the form still opens, and asks as if they were not
            return None

    def _table_name_template(self, code: str, account: Callable[[], str] | None = None) -> str | None:
        """New bucket's name template without the ending of account regional names, which table buckets don't have."""
        s = replace(self.s, account_regional_names=False)
        return _suggest_template(s, code, account or (self._account if "{account}" in name_pattern(s, strict=False) else None))

    def _new_tags_field(self) -> dict[str, Any]:
        """The tag part of New bucket and of New table bucket: one part, so what is changed here reaches both."""
        return NEW.ask_first(TAGS.tag_field(self.s, label=NEW.TAGS_LABEL, help=NEW.TAGS_HELP), TAGS.rules(self.s, strict=False))

    def _project_choices(self, personal: str, mine: str | None, rule: Any) -> list[Any]:
        """The Project pull-down of the two New forms: Personal first, then the projects there are."""
        return [{"value": personal, "label": f"{PERSONAL_LABEL} ({mine})" if mine else PERSONAL_LABEL, **({"short": mine} if mine else {})},
                *(p for p in self._projects(rule) if p != personal)]

    def _projects(self, rule: Any) -> list[str]:
        """The projects New bucket offers: the list's, then those used before where new ones are allowed. One that could not start a
        bucket's name is left out."""
        named = [v for v in rule.values if re.fullmatch(PROJECT_PATTERN, v)] if rule is not None else []
        before = known_projects(self.state.last_check()) if rule is None or rule.any_value else []
        return list(dict.fromkeys([*named, *before]))

    def _change_tag_fields(self, bucket: str) -> list[dict[str, Any]]:
        """The bucket's own tags as rows (the whole set afterwards: own_tags). If they cannot be read, rows that
        add or change tags (tags) and a box for keys to remove, so nothing is removed by not being shown."""
        try:
            region, client = locate(self.aws.s3, self.s, bucket, self._account())
            found = bucket_tags(client, bucket, self._account())
        except Exception:
            return [TAGS.tag_field(self.s, label="Add or change tags", from_list=False,
                                   help=TAGS.HINT + " The tags could not be read now, so these are added or changed; "
                                        "the bucket's other tags stay."),
                    P.field("remove_tags", "Remove tags", "list", help="Keys to remove, one per line")]
        own = [{"key": k, "value": v} for k, v in found.items()
               if k not in TAGS.tool_keys(self.s) and not TAGS.hidden_tag(k)]
        aws_tags = SYSTEM.kept_by_aws(found)
        kept = f" AWS keeps these itself, and they stay: {SYSTEM.listed(aws_tags)}." if aws_tags else ""
        return [TAGS.tag_field(self.s, key="own_tags", rows=own, current=found,
                               help=TAGS.HINT + " Take a tag out to remove it. Tags the tool sets are not shown." + kept)]

    def _directory(self, as_kept: bool = False) -> dict[str, Any] | None:
        """The kept Identity Center owner list (directory.py), read again when older than
        directory_refresh_hours; None when the setting is off. A failed read keeps the last list. as_kept: never read again now."""
        if self.s.owner_directory != DIRECTORY.IDENTITY_CENTER:
            return None
        if as_kept:
            return DIRECTORY.cached(self.state)
        region = self.s.identity_center_region or self.s.regions[0]
        aws = self.aws
        return DIRECTORY.refresh(self.s, self.state,
                                 (lambda service: self._guarded().client(service, region)) if aws is not None else None)

    def _owner_field(self, person: Person | None, *, required: bool, now: str | None = None, as_kept: bool = False) -> dict[str, Any]:
        """Owner: a searchable list of known people and groups (owners.py), a typed slug as the fallback. plan() reads
        a pick with OWNERS.read_pick.

        `search: true` asks the console for a type-to-filter list; a console that does not know it shows the
        same choices as a plain list with Other… (contract v1: unknown fields are ignored)."""
        known = OWNERS.known_owners(self.s, self.state.last_check(), getattr(person, "name", ""),
                                    getattr(person, "id", ""), directory=self._directory(as_kept),
                                    short_name=getattr(person, "short_name", ""))
        # Tag rules naming the Owner values allowed: offer only those (picking another would be refused), with an
        # allowed value no one carries yet as its own row; nothing else may be typed.
        rule = TAGS.rules(self.s, strict=False).get(TAG_OWNER)
        allowed = list(rule.values) if rule is not None and rule.values else None
        if allowed is not None:
            have = {o["value"] for o in known}
            known = [o for o in known if o["value"] in allowed] + [
                {"value": v, "label": v, "kind": "owner", "buckets": 0, "you": False} for v in allowed
                if v not in have and is_normal_name(v)]
            known.sort(key=lambda r: (not r["you"], OWNERS.sort_key(r["label"]), r["value"]))
        if required:
            help = OWNER_HELP
        else:
            # One line. That only the Owner tag changes and the name stays is said by the plan (plan_change's note).
            help = (f"Now: {now}. " if now else "") + "Leave empty to keep it."
        if not known:
            mine = OWNERS.person_slug(getattr(person, "name", "")) if required and getattr(person, "id", "") != "local" else None
            mine = mine if allowed is None or mine in allowed else None
            return P.field("owner", "Owner", required=required, default=mine,
                           help="Who owns the data, like sales" if required else help, pattern="^[a-z][a-z0-9-]*$")
        choices = OWNERS.choices(known)
        me = next((c["value"] for c, o in zip(choices, known) if o["you"]), None)
        f = P.field("owner", "Owner", "choice", choices=choices,
                    required=required, allow_other=allowed is None, help=help, pattern="^[a-z][a-z0-9-]*$",
                    default=me if required else None)   # New bucket: the signed-in person, editable
        f["search"] = True
        f["placeholder"] = "Search people and groups"
        return f

    def _name_suggestion(self, code: str) -> str | None:
        """name_pattern as a template of the form's fields (the console fills it as they change): {scope} is
        the Project field (which follows the Owner until typed in), the account's number, the default region's
        short code and this form's random code are filled in here. When the person picks another region or
        Personal, the plan puts the right name in (see _untouched_name)."""
        return _suggest_template(self.s, code, self._account if "{account}" in name_pattern(self.s, strict=False) else None)

    def _untouched_name(self, fields: dict[str, Any], code: str) -> bool:
        """True when the name field still holds what the console filled in from the suggestion."""
        typed = _text(fields, "name")
        if not typed:
            return True
        # None when the account cannot be read just now (_suggest_template catches that): the typed name is kept.
        template = _suggest_template(self.s, code, self._account if "{account}" in name_pattern(self.s, strict=False) else None)
        if not template:
            return False
        return typed == re.sub(r"{([a-z_]+)}", lambda m: _text(fields, m.group(1)), template)

    def _name_is_free(self, plan: Plan, account: str | None) -> None:
        """Refuse a name this account already uses, another account's, or one this tool deleted lately from another
        region (name_free.py)."""
        if held := NAME_FREE.held_back(UNDO.folder_for(self.s.state_dir), plan.bucket, account, plan.region):
            raise PlanRefused({"name": held})
        try:
            owner = NAME_FREE.whose(self.aws.s3(plan.region), plan.bucket, account) if account else NAME_FREE.FREE
        except Exception as e:
            if off := region_off(e, plan.region):
                raise PlanRefused({"region": region_trouble(off)}) from e
            return  # the apply step still stops before anything is made
        if owner != NAME_FREE.FREE:
            raise PlanRefused({"name": NAME_FREE.MINE_TAKEN if owner == NAME_FREE.MINE else NAME_FREE.OTHER_TAKEN})

    # ------------------------------------------------------------ plan and apply

    def _for_the_page(self, problems: dict[str, str], action: str, fields: dict[str, Any]) -> dict[str, str]:
        """A planner's refusal as the pages say it: each problem on the form's field, no step the console does not have."""
        typed = _text(fields, "principal") or _text(fields, "who")
        typed = typed.split(":")[4] if typed.startswith("arn:") and typed.count(":") > 4 else typed
        own = {self.s.account_id, *self.s.role_arn.split(":")[4:5]} - {""}
        outside = bool(own) and typed.isdigit() and typed not in {*own, *self.s.grant_accounts}
        held = [f.key for f in OFFERED.FILE_INSTALL if not self._offers(f.key)]
        on_form = _on_fields(problems, action, fields)
        if action == "create":
            on_form = NEW.form_words(on_form, fields, self.s)
        elif action == "tables" and _text(fields, "do") == "new" and {"scope", "personal"} & set(fields):      # sent by the form
            on_form = self._table_form_words(on_form, _project_pick(fields))
        return REFUSED.words(on_form, action, outside_typed=outside and action != "revoke", held=held)

    def plan(self, body: dict[str, Any], person: Person) -> dict[str, Any]:
        """POST /v1/plan: what a form's answers would change, as a plan to look at. Changes nothing in AWS. Answers that can't be right
        are refused before AWS is asked anything."""
        if body.get("type", REQUEST_TYPE) != REQUEST_TYPE:
            raise PlanRefused({"type": f"this tool plans {REQUEST_TYPE} requests only"})
        if isinstance(body.get("bucket"), str) and (other := self._sample_of(body["bucket"])):
            return other.plan(body, person)
        action = body.get("action", "create")
        if action not in ACTIONS or not OFFERED.asks(self.s, action):     # not offered here: as one that does not exist
            raise PlanRefused({"action": f"one of {', '.join(a for a in ACTIONS if OFFERED.asks(self.s, a))}"})
        fields = body.get("fields") or {}
        if not isinstance(fields, dict):
            raise PlanRefused({"fields": "an object of field values"})
        fields = OWNERS.read_pick(fields)
        if action == "adopt":
            fields = _project_pick(CHOOSE.fields_of(fields, self.s))
        if action == "scan" and "account" not in body and fields.get("choice") in (MARKED.BLOCK, MARKED.OPEN):
            return self._plan_marked(fields["choice"] == MARKED.BLOCK, person)
        bucket = str(body.get("bucket") or fields.get("bucket") or "")
        if action not in ("create", "lens", "tables") and not bucket:
            raise PlanRefused({"bucket": "name the bucket"})
        if action == CLEANUP.ACTION:        # an answer of the Clean up tab: one of the plans below, asked for and checked as such
            clean, pick = _text(fields, "clean"), _text(fields, "pick")
            try:
                asked, more = CLEANUP.as_plan(self, bucket, clean, pick, other="account" in body)
            except PlanRefused as e:
                raise _refused(body, self._for_the_page(e.problems, action, fields)) from e
            return CLEANUP.worded(self.plan(asked, person), more, CLEANUP.back_to(bucket, clean, pick))
        try:     # before AWS is asked anything, the signed-in account included
            self._asked(action, bucket, fields, tip=bool(body.get("savings_tip")))
        except PlanRefused as e:
            raise _refused(body, self._for_the_page(e.problems, action, fields)) from e
        self._connected()
        if "account" in body:
            member = self._member(body["account"])
            return member.plan({k: v for k, v in body.items() if k != "account"}, person)
        account = self._account()
        if action in MAKES:      # which mark the AWS role allows, asked once when it is not known yet
            self.s = MARK.learn(self.s, self.aws, account)
        s = self.s
        try:
            kind = body.get("savings_tip")
            if kind:
                last, _ = self._last()
                stats = (self.state.stats() or {}).get("stats") or {}
                tips = TIPS.tips(stats, (last or {}).get("result"), s, self.state.metrics_on())
                tip = next((t for t in tips if t["bucket"] == bucket and t["kind"] == kind), None)
                if not tip or action != ("metrics" if kind == "request-metrics" else "storage"):
                    raise PlanRefused({"plan": "This tip has changed. Refresh Save money."})
                if kind == "request-metrics":
                    plan = plan_metrics(self.aws.s3, account, s, bucket, on=False)
                else:
                    plan = plan_change(self.aws.s3, account, s, bucket, savings_tip=kind,
                                       storage_scope=("", TIPS.ia_choice(s)[0]) if kind == "cold" else None,
                                       overview=stats.get("per_bucket", {}).get(bucket))
                if plan.calls:
                    saving = OVD.saving_words(tip)
                    if kind == "old-versions":
                        saving += " This assumes all the growth is old copies. Bigger files could mean no saving."
                    plan = replace(plan, notes=(saving, *plan.notes))
            elif action == "lens":
                on = bool(body.get("on", fields.get("on", True)))
                region = LENS.lens_region(s)
                plan = LENS.plan_lens(self.aws.client("s3control", region), self.aws.s3(region), account, s, on)
            elif action in ("create", "adopt"):
                req = self._bucket_request(action, fields)
                if action == "create":
                    code = _text(fields, "code")
                    code = code if CODE_RE.fullmatch(code) else ""
                    chosen = "" if self._untouched_name(fields, code) else _text(fields, "name")
                    own, tag_problems = self._new_tags(req, fields)
                    try:
                        plan = build_plan(req, s, account, chosen_name=chosen, code=code, own_tags=own,
                                          kind=_text(fields, "kind") or "general", zone=_text(fields, "zone"))
                    except PlanRefused as e:
                        raise PlanRefused({**e.problems, **tag_problems}) from e
                    if tag_problems:
                        raise PlanRefused(tag_problems)
                    if not is_express(plan.bucket):
                        self._name_is_free(plan, account)
                else:
                    plan = plan_adopt(self.aws.s3, account, s, bucket, req, tags_only=_yes(fields, "only_tags"),
                                      own_tags=fields.get("tags") or None)
            elif action == "notify":
                plan = plan_notify(self.aws, account, s, bucket, _text(fields, "target"),
                                   _text(fields, "event"), _text(fields, "folder"))
            elif action == "access-point":
                plan = self._plan_point(account, bucket, fields)
            elif action == "scan":
                from .malware import plan_scan
                plan = plan_scan(self.aws, account, s, bucket, _text(fields, "choice"), _text(fields, "folder"))
            elif action == "tables":
                plan = self._plan_tables(account, bucket, fields)
            elif action == "network":
                plan = NET.plan_network(self.aws, account, s, bucket, *self._network_request(fields))
            elif action == "cors":
                plan = plan_cors(self.aws, account, s, bucket, _text(fields, "shape"),
                                 _many(fields.get("origins"), "origins"))
            elif action == "replicate":
                plan = plan_replication(self.aws, account, s, bucket, _text(fields, "destination"),
                                        _text(fields, "folder"), _text(fields, "account"),
                                        _text(fields, "storage_class") or "STANDARD", _yes(fields, "deletes"),
                                        _yes(fields, "existing"),
                                        (self.state.stats() or {}).get("stats", {}).get("per_bucket", {}).get(bucket))
            elif action == "tiering":
                if (_text(fields, "choice") == "on" and "archive_days" in fields and "deep_days" in fields
                        and _days(fields, "archive_days") is None and _days(fields, "deep_days") is None):
                    # The form says "empty to skip this tier": both sent empty is no tier at all, not the
                    # defaults (left out, as by an API caller, they are the settings' defaults).
                    raise PlanRefused({"archive_days": "give days for Archive Access, Deep Archive Access or both, "
                                                       "or choose off"})
                plan = plan_tiering(self.aws, account, s, bucket, _text(fields, "choice"), _text(fields, "folder"),
                                    _days(fields, "archive_days"), _days(fields, "deep_days"))
            elif action == "inventory":
                plan = plan_inventory(self.aws, account, s, bucket, _text(fields, "frequency"),
                                      _text(fields, "versions") or "current",
                                      (self.state.stats() or {}).get("stats", {}).get("per_bucket", {}).get(bucket))
            elif action == "backup":
                plan = plan_backup(self.aws, account, s, bucket, _text(fields, "schedule"),
                                   _text(fields, "days") or 35,
                                   (self.state.stats() or {}).get("stats", {}).get("per_bucket", {}).get(bucket))
            elif action == "grant" and "who" in fields and "principal" not in fields:
                plan = self._plan_who(account, bucket, fields)
            elif action in ("grant", "revoke"):
                plan = plan_access(self.aws.s3, account, s, bucket, _text(fields, "principal"),
                                   _text(fields, "mode"), _text(fields, "folder"), action == "revoke",
                                   lambda r: self.aws.client("kms", r),
                                   {"who": _text(fields, "who")} if _text(fields, "who") else None,
                                   keep=action == "grant" and keeps_both(fields))
            elif action == "change":
                raw = fields.get("retention")
                raw = "" if isinstance(raw, str) and not raw.strip() else raw
                plan = plan_change(self.aws.s3, account, s, bucket, owner=_text(fields, "owner") or None,
                                   description=_text(fields, "description") or None,
                                   retention_days=parse_retention(raw, s) if raw not in (None, "") else None,
                                   sensitivity=_text(fields, "sensitivity") or None, by_key=True,
                                   transitions=_many(fields.get("transitions"), "transitions"),
                                   overview=(self.state.stats() or {}).get("stats", {}).get("per_bucket", {}).get(bucket),
                                   add_folders=_many(fields.get("add_folders"), "add_folders"),
                                   remove_folders=_many(fields.get("remove_folders"), "remove_folders"),
                                   set_tags=fields.get("tags") or None, remove_tags=_many(fields.get("remove_tags"), "remove_tags"),
                                   own_tags=fields.get("own_tags") if "own_tags" in fields else None,
                                   owner_names=self._owner_names())
            elif action == "storage":
                value = STORAGE.scope_value(_text(fields, "storage"), _text(fields, "custom"))
                plan = plan_change(self.aws.s3, account, s, bucket,
                                   storage_scope=None if value is None else (_text(fields, "folder").strip("/"), value),
                                   old_version_days=_days(fields, "old_version_days"),
                                   upload_days=_days(fields, "upload_days"),
                                   overview=(self.state.stats() or {}).get("stats", {}).get("per_bucket", {}).get(bucket))
            elif action == "fix":
                region, client = locate(self.aws.s3, s, bucket, account)
                plan = plan_fix(client, account, s, bucket, region)
                try:
                    plan = KEYS.with_note(plan, KEYS.look(self._kms, plan.expected.get("encryption"), region, account))
                except Exception:
                    pass   # KMS gave no answer about the key: the plan stands without a word on it
            elif action == "lock":
                lock = _lock({k: v for k, v in fields.items() if k != "versioning"})
                if not lock:
                    raise PlanRefused({"object_lock": "pick governance mode or compliance mode"})
                plan = plan_lock(self.aws.s3, account, s, bucket, lock["object_lock"], lock["lock_days"])
            elif action == "limit":
                plan = LIMITS.plan_limit(self.aws.s3, account, s, bucket, _limit(fields))
            elif action == STOP.ACTION:
                plan = STOP.plan_stop(self.aws.s3, account, s, bucket, self.aws.client)
            elif action == "empty":
                plan = plan_empty(self.aws.s3, account, s, bucket, stop=_yes(fields, "stop"))
            elif action == "metrics":
                if bool(body.get("on", fields.get("on", True))) and not s.request_metrics_offer:
                    raise PlanRefused({"on": "request metrics are turned off in Settings > S3 (Offer request metrics)"})
                plan = plan_metrics(self.aws.s3, account, s, bucket, on=bool(body.get("on", fields.get("on", True))))
                if plan.expected.get("request_metrics") and not plan.calls and "bucket" in fields:   # picked on the card
                    raise PlanRefused({"bucket": "Request numbers are already on for this bucket. Pick another one."})
            else:
                plan = (express.delete_plan(self.aws, account, s, bucket) if is_express(bucket)
                        else plan_delete(self.aws.s3, account, s, bucket, self.aws.client))
            plan = AS_FOUND.check(plan, self.aws.s3)
        except PlanError as e:
            raise _refused(body, {"plan": str(e)}) from e
        except PlanRefused as e:
            raise _refused(body, self._for_the_page(e.problems, action, fields)) from e
        except HttpError:
            raise
        except Exception as e:
            code = error_code(e)
            if code == "NoSuchBucket":
                raise _refused(body, {"bucket": "there is no such bucket in this account"}) from e
            raise HttpError(502, TR.with_words(e, "Could not plan: a read from AWS failed.")) from e
        extra: dict[str, Any] = {}
        if plan.action == "metrics" and plan.expected.get("request_metrics") and plan.calls:
            price = OV.money(s.request_metrics_cents_per_month / 100)
            extra = {"cost": f"About {price} a month, billed by AWS, until you turn it off.",
                     "confirm_label": f"Turn on for {price} a month"}
        elif plan.action == "lens" and plan.request.get("on") and plan.calls:
            extra = {"confirm_label": "Turn on (free)"}
        elif plan.action == "revoke" and plan.calls and _text(fields, "who"):
            # The Access card's Remove button named who loses access; the confirm button says the same.
            extra = {"confirm_label": CARD.confirm_label(_text(fields, "who"), _text(fields, "mode"), _text(fields, "principal"))}
        elif plan.action == "grant" and plan.calls and _text(fields, "who") and _text(fields, "principal"):
            # Another level picked on a row of the Access card: it may be a lower one, so not "Give access".
            extra = {"confirm_label": CARD.CHANGE}
        return self._planned(plan, extra)

    def _bucket_request(self, action: str, fields: dict[str, Any]) -> BucketRequest:
        """The New bucket or Adopt form's fields as a request. Asks AWS nothing."""
        s = self.s
        folders = _with_typed(layout_folders(_text(fields, "layout"), s) if _text(fields, "layout") else (),
                              _many(fields.get("folders"), "folders"))
        raw = fields.get("retention")
        raw = "" if isinstance(raw, str) and not raw.strip() else raw
        if action == "create" and raw in (None, ""):
            raise PlanRefused({"retention": "choose when files are deleted (never keeps them)"})
        if action == "create":
            fields = _project_pick(fields)
        scope = _text(fields, "scope") or ("personal" if action == "create" else "")
        req = BucketRequest(owner=_text(fields, "owner"), purpose=_text(fields, "purpose"),
                            environment=_text(fields, "environment"), sensitivity=_text(fields, "sensitivity"),
                            retention_days=parse_retention(raw, s) if raw not in (None, "") else 0,
                            region=_text(fields, "region"), folders=folders,
                            scope=scope, project=_text(fields, "project") if scope == "project" else "",
                            short_name=_text(fields, "project") if scope == "personal" and action == "create" else "",
                            description=_text(fields, "description"),
                            **(_lock(fields) if action == "create" else {}),
                            **({"transitions": tuple(_many(fields.get("transitions"), "transitions")) or
                                STORAGE.new_bucket_moves(re.sub(r"\s*[+,]\s*", "+", _text(fields, "storage"))      # steps with commas too
                                                         or ("standard" if _text(fields, "kind") == "express" else None),
                                                         _text(fields, "custom"), s)}
                               if action == "create" else {}))
        return req

    def _new_tags(self, req: BucketRequest, fields: dict[str, Any]) -> tuple[dict[str, str], dict[str, str]]:
        """A new bucket's own tags, and what is wrong with its tags. Asks AWS nothing."""
        s = self.s
        try:
            found = TAGS.listed(s)
            tag_problems = {} if found is None else TAGS.list_check(
                s, found, TAGS.parse(fields.get("tags")), tags_for(req, s), personal=req.scope != "project")[0]
        except PlanRefused as e:
            return {}, dict(e.problems)
        own, wrong = _own_tags(fields.get("tags"), s) if "tags" not in tag_problems else ({}, {})
        tag_problems |= wrong
        if found is not None or not tag_problems:
            final = {**own, **tags_for(req, s)}
            if found is None:
                tag_problems = {**TAGS.missing_tool_tags(final, s), **TAGS.value_problems(final, s)}
            if why := new_tag_problem(own, req, s, _text(fields, "kind") or "general"):
                tag_problems["tags"] = "; ".join(filter(None, (tag_problems.get("tags"), why)))
            if "purpose" in tag_problems and "{purpose}" not in s.creation_pattern(name_pattern(s, strict=False)):
                # The form has no Purpose field with this naming rule: say what to change instead.
                tag_problems["tags"] = "; ".join(filter(None, (tag_problems.get("tags"), (
                    f"{tag_problems.pop('purpose').rstrip('.')}, but New bucket has no Purpose field with this naming "
                    "rule: take Purpose off the required tags, or put {purpose} in the naming rule"))))
        return own, tag_problems

    def _asked(self, action: str, bucket: str, fields: dict[str, Any], tip: bool = False) -> None:
        """Refuses names, folders, tags, ARNs and ids that could never be right (asked.py), before AWS is asked even
        whose sign-in this is. tip: a Save money button, whose fields are the tool's own."""
        s = self.s
        if action == "create":
            req = self._bucket_request(action, fields)
            code = _text(fields, "code")
            code = code if CODE_RE.fullmatch(code) else ""
            name = _text(fields, "name")
            if name:     # the form's own suggestion is no typed name, whatever account is in it (_untouched_name)
                number = re.compile(r"[0-9]{12}")
                template = _suggest_template(s, code, lambda: ASKED.ANY_ACCOUNT) or ""
                suggested = re.sub(r"{([a-z_]+)}", lambda m: _text(fields, m.group(1)), template)
                if number.sub(ASKED.ANY_ACCOUNT, name) == number.sub(ASKED.ANY_ACCOUNT, suggested):
                    name = ""
            ASKED.new(s, req, name, _text(fields, "kind"), self._new_tags(req, fields)[1])
            return
        if action == "tables":
            do, name, region, kw = self._tables_request(bucket, fields)
            ASKED.table_bucket(s, do, name, region, **kw)
            return
        if action == "lens":
            return
        check_name(bucket)
        if tip:
            return
        folder = _text(fields, "folder")
        if action == "adopt":
            ASKED.adopt(s, self._bucket_request(action, fields), self.state.other_tags().get(bucket))
        elif action == "change":
            ASKED.change(s, owner=_text(fields, "owner"), description=_text(fields, "description"),
                         add_folders=_many(fields.get("add_folders"), "add_folders"),
                         remove_folders=_many(fields.get("remove_folders"), "remove_folders"),
                         transitions=_many(fields.get("transitions"), "transitions"), set_tags=fields.get("tags") or None,
                         own_tags=fields.get("own_tags"), remove_tags=_many(fields.get("remove_tags"), "remove_tags"))
        elif action == "storage":
            ASKED.storage(s, folder.strip("/"), STORAGE.scope_value(_text(fields, "storage"), _text(fields, "custom")))
        elif action == "notify":
            ASKED.notify(_text(fields, "target"), folder)
        elif action == "scan":
            ASKED.scan(folder)
        elif action == "replicate":
            ASKED.replicate(_text(fields, "destination"), folder, _text(fields, "account"))
        elif action == "tiering":
            ASKED.tiering(folder)
        elif action == "network":
            ASKED.network(*self._network_request(fields))
        elif action == "access-point":
            self._check_point(fields)
        elif action == "grant" and "who" in fields and "principal" not in fields:
            self._check_who(fields)
        elif action in ("grant", "revoke"):
            ASKED.grant(_text(fields, "principal"), _text(fields, "mode"), folder)

    @staticmethod
    def _network_request(fields: dict[str, Any]) -> tuple[str, Any, Any]:
        """(choice, VPC endpoints, VPCs) of the network form."""
        choice, kind = _text(fields, "choice"), _text(fields, "kind") or "vpce"
        ids = _many(fields.get("ids"), "ids") if choice == "only" else []
        if choice == "only" and kind not in NET.KINDS:
            raise PlanRefused({"kind": "VPC endpoints or VPCs"})
        return choice, ids if kind == "vpce" else (), ids if kind == "vpc" else ()

    def _planned(self, plan: Plan, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        """A plan as the console shows it, remembered as shown (/v1/apply makes no other)."""
        extra = extra or {}
        plan = SYSTEM.note_plan(plan)
        plan = KEYS.note_plan(plan, self._kms)
        plan = DENY.note_plan(plan, self.s, lambda: self.aws.s3(plan.region), self._kms)
        plan = NEXT.with_limits(plan, self.s.state_dir, datetime.fromtimestamp(self.clock(), timezone.utc).date())
        if plan.calls:
            self.state.remember_preview(plan.checksum)
            UNDO.planned_again(UNDO.folder_for(self.s.state_dir), plan.checksum)
        named: dict[str, Any] = {"confirm_label": confirm_label(plan)} if plan.calls else {}     # extra's own words win
        if named.get("confirm_label") == ANALYTICS_OFF_LABEL:
            named["warn"] = True        # the plan card in red too; the button and the plan are marked apart
        # In view: plain words (summary, notes). The exact calls, and a command a note named, are the technical details.
        view = WORDS.console_view(plan.action, plan.calls, plan.notes)
        if plan.calls and plan.action in ("grant", "revoke", "access-point"):
            view["notes"] = [f"This is for the bucket {plan.bucket}.", *view["notes"]]     # no step names it
        if plan.action == "create" and plan.calls:       # the calm plan page; an older console shows the rest as before
            page, left = NEW_WORDS.plan_page(plan, view["notes"], self.s, self._owner_names())
            extra = {**page, **extra}
            view["details"] = [*view["details"], *([NEW_WORDS.NOTES_HEAD, *left] if left else [])]
        elif plan.action == "tables" and plan.request.get("do") == "new" and plan.calls:
            page, left = TABLE_FORM.plan_page(plan, view["notes"], self.s, self._table_connected(plan.region), self._owner_names())
            extra = {**page, **extra}
            view["details"] = [*view["details"], *([NEW_WORDS.NOTES_HEAD, *left] if left else [])]
        elif plan.action == "tables" and plan.request.get("do") == "namespace" and plan.calls:
            extra = {**TABLE_FORM.add_page(plan, view["notes"]), **extra}
        elif plan.action == "access-point" and plan.calls:
            page, left = POINT.plan_page(plan, view["notes"], self._vpc_said(plan) if plan.request.get("do") == "add" else "")
            extra = {**page, **extra}
            view["details"] = [*view["details"], *([NEW_WORDS.NOTES_HEAD, *left] if left else [])]
        elif plan.action == "adopt" and plan.calls:
            page, left = CHOOSE.plan_page(plan, view["notes"], self.s)
            extra = {**page, **extra}
            view["details"] = [*view["details"], *([NEW_WORDS.NOTES_HEAD, *left] if left else [])]
        elif plan.action == STOP.ACTION and plan.calls:
            page = CHOOSE.stop_page(plan, view["notes"])
            extra = {**page, **extra}
            view["details"] = [*view["details"], NEW_WORDS.NOTES_HEAD, page["lead"]]     # said at the top already
        return {**named, **extra, "status": "planned" if plan.calls else "nothing to do", "plan": plan.to_dict(),
                "shown": plan.shown(), "summary": view["summary"], "steps": [WORDS.step(c) for c in plan.calls],
                "details": view["details"], "notes": view["notes"],
                "bucket": plan.bucket, "region": plan.region, "action": plan.action,
                "confirm_name": plan.bucket if needs_name(plan) else None, "apply": "/v1/apply"}

    def _not_again(self, plan: Plan) -> None:
        """Refuse the same plan sent twice around a restart (a console trying again, a page left open): while its apply
        still runs, or after one was cut short, until it was planned again from how things are now. A new bucket's plan
        goes on: apply finishes that bucket without making it again (resume)."""
        folder = UNDO.folder_for(self.s.state_dir)
        if UNDO.under_way(folder, plan.checksum):
            raise PlanRefused({"plan": "this plan is being applied right now; wait for it to end, then reload the page. "
                                       "Nothing was made twice"})
        if plan.action != "create" and UNDO.cut_unplanned(folder, plan.checksum):
            raise PlanRefused({"plan": "a restart stopped this plan part-way the last time, so part of it may already be "
                                       "done. Make the plan again, check it, then apply it. This time nothing was changed"})

    def apply(self, body: dict[str, Any], person: Person) -> dict[str, Any]:
        """POST /v1/apply: makes a plan's changes, for an admin only. Only a plan this service showed in the last days is
        made, and only once."""
        admins_only(person)
        self._connected()
        doc = body.get("plan")
        if not isinstance(doc, dict):
            raise PlanRefused({"plan": "send the plan exactly as /v1/plan returned it"})
        if isinstance(doc.get("bucket"), str) and (other := self._sample_of(doc["bucket"])):
            return other.apply(body, person)
        if MARKED.is_one(doc):
            return self._apply_marked(doc, person)
        try:
            plan = Plan.from_dict(doc)
        except PlanError as e:
            raise PlanRefused({"plan": str(e)}) from e
        # Route only by the verified plan, never a caller-supplied role or apply hint.
        found = self._org_listing() if self._org_on() else ORG.Listing(ORG.FROM_SETTINGS)
        for label, number in found.accounts.items():
            # The service's own account, listed only by AWS Organizations, is applied here, with its own state;
            # an account the settings list is switched to as before.
            if number == plan.account_id and not (found.origin.get(label) == ORG.FROM_ORGANIZATIONS
                                                   and number == self._account()):
                return self._member(label, number).apply(body, person)
        # Only a plan this service showed (POST /v1/plan) is made: a plan built or changed elsewhere, even with a
        # good checksum, was never reviewed here.
        try:
            plan.with_account(self._account())     # a plan for another account says so first
        except PlanError as e:
            raise PlanRefused({"plan": str(e)}) from e
        folder, filled = UNDO.folder_for(self.s.state_dir), plan.with_account(self._account()).checksum
        if not self.state.previewed(plan.checksum):
            if UNDO.spent(folder, filled):
                raise PlanRefused({"plan": "this plan was already applied, and a plan is made once; make it again from how "
                                           "things are now, review it, then apply. Nothing was changed"})
            raise PlanRefused({"plan": "this plan was not shown by this service in the last 7 days; plan it again, "
                                       "review it, then apply. Nothing was changed"})
        with _only_apply(folder, plan.checksum):
            # Again, now that no other request is making it: one sent in the same moment may have just made it.
            if not self.state.previewed(plan.checksum):
                raise PlanRefused({"plan": "this plan was already applied, and a plan is made once; make it again from how "
                                           "things are now, review it, then apply. Nothing was changed"})
            self._not_again(plan)
            earlier = UNDO.names(folder)
            answer = self._make(plan, body, person)     # one cut short keeps its preview: _not_again says so
            if UNDO.spent(folder, filled, besides=earlier):
                with suppress(OSError):     # the change is made; only a second apply of it goes by the bucket again
                    self.state.forget_preview(plan.checksum)
            return answer

    def _make(self, plan: Plan, body: dict[str, Any], person: Person) -> dict[str, Any]:
        """Make a plan's changes, once apply() has found that it may be."""
        confirm = body.get("confirm")
        if needs_name(plan) and confirm != plan.bucket:
            raise PlanRefused({"confirm": f"type the bucket name back to apply ({plan.bucket})"})
        account = self._account()
        started = self.clock()
        # A new bucket an earlier apply of this same plan made before it stopped (its undo note says CreateBucket was
        # made) is finished, as tw-s3 apply --resume does; the console has no resume switch.
        # Gone again since (deleted as the note's undo says): applied anew.
        resume = plan.action == "create" and UNDO.made_bucket(UNDO.folder_for(self.s.state_dir), plan.checksum)
        left = UNDO.stopped_before(UNDO.folder_for(self.s.state_dir), plan.with_account(account)) if resume else None
        try:
            result = apply_plan(plan, self.aws.s3(plan.region), account, confirm=confirm, settings=self.s,
                                target_for=lambda service, r: self.aws.client(service, r),
                                kms_for=lambda r: self.aws.client("kms", r), resume=resume, goes_on=left)
            if resume and result.status == "refused" and result.message.startswith("Resume needs"):
                result = apply_plan(plan, self.aws.s3(plan.region), account, confirm=confirm, settings=self.s,
                                    target_for=lambda service, r: self.aws.client(service, r),
                                    kms_for=lambda r: self.aws.client("kms", r))
        except PlanError as e:
            raise PlanRefused({"plan": str(e)}) from e
        if result.status == "done" and plan.action in ("adopt", STOP.ACTION):
            result.message = ANSWER.with_not_kept(CHOOSE.done(plan), result.message)
        verb = {"tables": "Changed table buckets:", "scan": "Set malware scanning for", "network": "Set the network rule of", "access-point": "Changed access points of", "tiering": "Set archive tiers for", "inventory": "Set inventory reports for", "replicate": "Set replication for", "cors": "Set CORS for", "backup": "Set backups for", "notify": "Configured notifications for", "grant": "Granted access to", "revoke": "Revoked access to", "create": "Made", "change": "Changed", "adopt": "Now manages", "fix": "Repaired", "delete": "Deleted", STOP.ACTION: "Stopped managing",
                "empty": "Stopped emptying" if plan.request.get("stop") else "Started emptying",
                "limit": "Set the size limit of" if plan.request.get("limit_gb") else "Removed the size limit of",
                "lock": "Turned on object lock for",
                "metrics": "Request metrics " + ("on" if plan.expected.get("request_metrics") else "off") + " for",
                "lens": ("Turned on S3's free daily report, written to" if plan.request.get("on")
                         else "Turned off S3's free daily report in"),
                }.get(plan.action, "Applied")
        # What the pages keep about this apply is read, changed and written back under the state folder's lock,
        # so two applies at once (or a check finishing) never put back an entry the other replaced.
        try:
            self._keep_apply(plan, result, verb, person, started)
        except OSError as e:
            # What AWS did is done and must be told as it is, not as a failure of the tool.
            if result.status != "refused":
                result.message += (f" The pages could not note this ({KEEP_WHY(e)} on the tool's machine), so they may show it "
                                   "only after the next check that is kept.")
        doc = result.to_dict()
        if doc.get("undo_file"):
            # The console's person sees where the note is inside the tool's state folder, not this machine's folders
            # (home folder, user name); the command line prints the full path.
            doc["undo_file"] = state_relative(doc["undo_file"], self.state.folder)
        # The console says a message beside the status in place of its own "Done." and of the result's message, so the
        # pages' words go there. The result keeps the command line's, as its undo note has them.
        said = result.message if result.status == "done" and plan.action in ("adopt", STOP.ACTION) else ANSWER.answer(result)
        return {"status": result.status, **({"message": said} if said else {}), "result": doc}

    def _keep_apply(self, plan: Plan, result: Any, verb: str, person: Person, started: float) -> None:
        """What the pages keep about an apply: the activity, and the bucket as it is now."""
        with CS._held(self.state):
            if result.status in ("done", "differs"):
                CLEANUP.note_apply(self.state, plan, datetime.fromtimestamp(self.clock(), timezone.utc).date())
                self.state.add_activity(f"{verb} {plan.bucket}", "ok" if result.status == "done" else "attention",
                                        details=f"by {person.name or person.id}", kind="change", started=started,
                                        bucket=plan.bucket, apart=plan.action == "adopt")
            elif result.status in ("failed",):
                self.state.add_activity(f"Could not apply to {plan.bucket}", "broken",
                                        details=ANSWER.answer(result) or result.message,
                                        kind="change", started=started, bucket=plan.bucket, apart=plan.action == "adopt")
            if result.status in ("done", "differs") and plan.action == "metrics":
                self.state.set_metrics(plan.bucket, bool(plan.expected.get("request_metrics")))
            elif result.status in ("done", "differs") and plan.action == "lens":
                self.state.set_lens(bool(plan.request.get("on")))
            elif result.status in ("done", "differs") and plan.action == "inventory":
                self.state.set_inventory(plan.bucket, bool(plan.expected.get("inventory")))
            elif result.status in ("done", "differs") and plan.action == "limit":
                entry = self.state.entry(plan.bucket)
                if entry is not None:
                    entry = {k: v for k, v in entry.items() if k != "size_limit_gb"}
                    gb = plan.request.get("limit_gb")
                    self.state.refresh(plan.bucket, {**entry, **({"size_limit_gb": gb} if gb else {})})
            elif result.status in ("done", "differs") and plan.action not in ("notify", "backup", "cors", "replicate", "tiering", "inventory",
                                                                                  "access-point", "scan", "tables"):
                if plan.action in ("delete", STOP.ACTION):     # out of the lists, the check, the costs and the warnings
                    let_go = plan.action == STOP.ACTION
                    if let_go:
                        self.many.let_go(plan.bucket)
                    self.state.refresh(plan.bucket, None, others=int(let_go), unmanaged=UNMANAGED.by_tags(
                        plan.bucket, plan.region, None, plan.expected.get("tags") or {}) if let_go else None)
                    self.state.set_metrics(plan.bucket, False)
                    self.state.keep_inventory(plan.bucket, None)
                else:
                    before = self.state.entry(plan.bucket) or {}
                    diffs = [*result.differences, *KEYS.kept(before, plan), *COPIES.kept(before, plan),
                             *REPORTS.kept_difference(before, plan)]
                    tags = plan.expected.get("tags")
                    # The list's search fields: from the tags the plan wrote, else as the last check had them.
                    # What the savings tips and the size alert go by is kept too.
                    found = {**search_fields(tags), **tag_facts(tags, plan.region)} if isinstance(tags, dict) and tags else \
                        {k: before[k] for k in ("owner", "environment", "description", "tags", "grants", "retention_days",
                                                "transitions", "old_version_days", "upload_days", "size_limit_gb") if k in before}
                    encrypted = CATALOG.encryption(before, plan.expected.get("encryption"))
                    theirs = plan.request.get("as_found", before.get("as_found", 0)) if AS_FOUND.TAG in (tags or {}) else None
                    self.state.refresh(plan.bucket, {
                        "bucket": plan.bucket, "region": plan.region, "status": "differs" if diffs else "ok",
                        "read_at": iso(self.clock()),
                        "message": ("1 setting differs from the recipe." if len(diffs) == 1 else
                                    f"{len(diffs)} settings differ from the recipe." if diffs else
                                    AS_FOUND.words(theirs or 0) or "As the recipe says."),
                        **({} if theirs is None else {"as_found": theirs}),
                        **{k: plan.request[k] for k in ("kind", "zone") if k in plan.request},
                        "differences": diffs, **({"encryption": encrypted} if encrypted else {}), **found},
                        others=-int(plan.action == "adopt" and not before))


# A page's links[] are buttons under its title: a label is one short line, a whole long name goes in details (the
# button's hover text). tests/test_page_links.py sweeps every page.
LINK_LABEL_MAX = 40
LINK_DETAILS_MAX = 200


def short_label(text: str, limit: int = LINK_LABEL_MAX) -> str:
    """One line of at most limit characters: a long name keeps its start and its end (a file's extension, a bucket's
    region and suffix) with an ellipsis between."""
    text = " ".join(str(text).split())
    if len(text) <= limit:
        return text
    tail = (limit - 1) * 2 // 5
    return text[:limit - 1 - tail].rstrip() + "…" + text[-tail:].lstrip()


def _link(key: str, label: str, **target: Any) -> dict[str, Any]:
    """A links[] button whose label may be a long name: shortened, the whole name as its hover text."""
    short = short_label(label)
    return {"key": key, "label": short, **target, **({"details": label} if short != label else {})}

def _card_view(doc: dict[str, Any]) -> dict[str, Any]:
    """A list page that the bucket card opens as a link (Access points, Files) also as the pop-up card draws it: the
    console shows a linked page with its facts and links only, so each row is a fact too, each row that opens a page
    a link button, and the list's line the card's details. The rows stay for a console that draws lists in a card."""
    rows = doc.get("rows") or []
    facts = [P.fact(r["title"], r.get("status") or "", r.get("details")) for r in rows]
    doc["facts"] = facts or [P.fact("Nothing here", doc.get("empty") or "Nothing yet.")]
    doc["links"] = [_link(r["key"], r["title"], open=r["open"]) for r in rows if r.get("open")]
    if doc.get("line") and not doc.get("details"):
        doc["details"] = doc["line"]
    return doc


def _scan_words(scope: str, entry: dict[str, Any] | None, counted: bool = True) -> tuple[str, str | None]:
    """counted: whether the check here counts scans (offered.scans); without it no count is promised."""
    from .malware import scan_fact

    value, details = scan_fact(scope, entry)
    return value, details if counted or "scans" in ((entry or {}).get("scan") or {}) else None


def _read_trouble(e: BaseException) -> HttpError:
    """A bucket card that could not be read: why in plain words (a run-out sign-in, no network, AWS busy, a region
    refusing), else where to look."""
    if TR.words(e):
        return HttpError(502, TR.with_words(e, "Could not read this bucket."))
    return HttpError(502, "Could not read this bucket through the account role. "
                           "Check the account's role in Settings > S3, then reload")


def _locate_refused(name: str, e: PlanRefused) -> HttpError:
    """A bucket card whose bucket could not be found or read (locate refused): its own reason, in plain words. A
    bucket that is gone, one this sign-in may not read and a name S3 no longer takes each need another next step."""
    problems = getattr(e, "problems", None)
    words = str(e)
    if words.startswith("bucket: "):
        words = words[len("bucket: "):]
    if isinstance(problems, dict) and "there is no bucket" in str(problems.get("bucket", "")):
        return NotFound(f"no bucket {name!r}; check the name on the Buckets page")
    if "may not read" in words:
        return HttpError(403, f"Could not read bucket {name!r}: it belongs to another account, or this sign-in may "
                              "not read it. Sign in to the bucket's account, or ask its owner for access.")
    return HttpError(400, f"Could not read bucket {name!r}: {words.rstrip('.')}. Then reload this page.")


def _account_words(e: BaseException) -> str:
    """Why a member account could not be read, in plain words (the console shows them as they are)."""
    words = TR.words(e)
    if words:
        return words if words.endswith(".") else words + "."
    return "could not switch to the tool role. Check the role and that it trusts this machine's sign-in."


def _member_trouble(status: int, label: str, reason: str) -> HttpError:
    reason = reason[:1].upper() + reason[1:]
    e = HttpError(status, f"Account {label}: {reason}")
    e.reason = reason  # type: ignore[attr-defined]
    return e


CUT_MADE = {"yes": "made", "skipped": "there already", "unknown": "may or may not be made", "failed": "refused by AWS",
            "no": "never made"}


def _cut_need(item_id: str, doc: dict[str, Any]) -> dict[str, Any]:
    """The Needs you item of an apply a restart cut short: what was made, what was not, and the ways on."""
    calls = [c for c in doc.get("calls") or [] if isinstance(c, dict)]
    more = UNDO.maybe_more(doc)       # the note may have stopped before the apply did
    count = {k: sum(c.get("made") == k for c in calls) for k in CUT_MADE}
    made, total = count["yes"] + count["skipped"], len(calls)
    if made == total:
        state = f"All {total} steps were made, but the result was not read back." if total != 1 else \
            "Its one step was made, but the result was not read back."
    else:
        parts = [f"{made} of {plural(total, 'step')} {'was' if made == 1 else 'were'} made"]
        if count["unknown"]:
            parts.append("one may or may not have been made")
        if count["failed"]:
            parts.append("one was refused by AWS")
        if count["no"]:
            parts.append("the rest was not, as far as the undo note says" if more else "the rest was never made")
        state = and_words(parts) + "."
        if more:
            state += f" {UNDO.MAYBE_MORE}"
    fate = {**CUT_MADE, "no": "not made, as far as the undo note says"} if more else CUT_MADE
    new = doc.get("action") == "create"
    choices = [P.choice("finish", "See the plan again", "Shows the same plan; applying it finishes the bucket and does "
                        "not make it a second time.")] if new else []
    choices += [P.choice("later", "Not now", "Hides this for a day."),
                P.choice("dealt", "It is dealt with", "Hides this for good; the undo note is kept.")]
    return KINDS.row(P.need(
        item_id, f"A restart stopped a change to {doc.get('bucket')} part-way",
        f"The tool stopped while it was applying a plan begun {CS.when_text(doc.get('started'))}. {state} Nothing is made "
        "again by itself" + (": finish it, or undo it." if new else ": plan the change again to finish it, or undo it."),
        choices=choices, own_words=False, snooze=True, undo="Nothing changes until you confirm a plan.",
        details="\n".join([f"{c.get('operation')}: {fate.get(str(c.get('made')), 'not known')}" for c in calls]
                          + ["To undo:"] + [str(x) for x in doc.get("undo") or []]), kind=KINDS.CUT),
        "See the plan again" if new else "See what was made")


def _distinct_names(names: dict[str, str]) -> dict[str, str]:
    """Owner slug -> the name the Buckets list shows. Two owners known by the same name (a person in the settings
    and the same person in Identity Center under another slug, or two groups both called Data) get their slug
    beside it, so the Owner chip keeps them apart instead of merging their buckets."""
    seen: dict[str, int] = {}
    for name in names.values():
        seen[name.casefold()] = seen.get(name.casefold(), 0) + 1
    return {slug: f"{name} ({slug})" if seen[name.casefold()] > 1 and name != slug else name
            for slug, name in names.items()}


def _search_bits(entry: dict[str, Any], names: dict[str, str]) -> dict[str, Any]:
    """A Buckets row's search fields (contract section 4, "Search and filters"): the description as its second
    line, chips' values (the owner by the name people know), and its tags. Entries kept by an
    older version lack some; they fill in at the next check."""
    owner = entry.get("owner") if isinstance(entry.get("owner"), str) else ""
    who = names.get(owner, owner)
    facets = {k: v for k, v in (("region", entry.get("region")), ("environment", entry.get("environment")),
                                ("owner", who)) if isinstance(v, str) and v}
    out: dict[str, Any] = {"facets": facets} if facets else {}
    # The description is the row's second line: a line break or tab typed into the tag reads as a space.
    if isinstance(entry.get("description"), str) and (line := " ".join(entry["description"].split())):
        out["line"] = line
    if owner and owner != who:
        out["words"] = owner   # the slug finds it too
    # Only text tags (a damaged kept entry may hold numbers or lists; the console shows key = value).
    tags = {k: v for k, v in entry["tags"].items() if isinstance(k, str) and isinstance(v, str)} \
        if isinstance(entry.get("tags"), dict) else {}
    if tags:
        out["tags"] = tags
    return out


def _limit(fields: dict[str, Any]) -> int | None:
    """The Size limit form's field: whole GB, or off (None)."""
    raw = fields.get("limit_gb")
    if isinstance(raw, str) and raw.strip().lower() == "off":
        return None
    gb = LIMITS.parse_limit(raw)
    if gb is None:
        raise PlanRefused({"limit_gb": f"whole GB from 1 to {LIMITS.MAX_LIMIT_GB}, or off"})
    return gb


# What a plan of these makes in AWS gets this tool's mark.
TAGS_FORM = "tags"
MAKES = ("create", "adopt", "tables", "scan", "access-point", "backup")

# The New bucket form's Project pull-down.
PROJECT_PATTERN = NEW.PROJECT_PATTERN
PERSONAL_LABEL = "Personal: just for you"
PERSONAL_PICK = "personal"      # the Personal choice's value when the signed-in person has no short name
# The line under Project, one short sentence. "Suggested": a name the person types is kept as typed.
PROJECT_HELP = "Starts the bucket's suggested name."
PROJECT_HELP_IN_NAME = "Goes in the bucket's suggested name."
PROJECT_HELP_TAG_ONLY = "A label, kept in a tag."


def project_help(pattern: str) -> str:
    """The line under Project that is true for this naming pattern: it starts the name (the default), is somewhere
    in it, or is not in it at all (a pattern on {owner}: a project is then only the Project tag)."""
    if pattern.startswith(("{scope}", "{project}")):
        return PROJECT_HELP
    return PROJECT_HELP_IN_NAME if "{scope}" in pattern or "{project}" in pattern else PROJECT_HELP_TAG_ONLY
# The console's words for "Add a new project…" (console contract section 4, "A pull-down that takes a new answer").
PROJECT_OTHER = {"label": "New project's short name", "placeholder": "like crm",
                 "help": "Lower-case letters, digits and dashes. It starts the bucket's name.",
                 "wrong": NEW.PROJECT_WRONG}


def known_projects(last_check: dict[str, Any] | None) -> list[str]:
    """The projects the managed buckets already use, sorted: each Project tag in the kept check, once. Only names
    the form would take (one like "Example project", which a bucket may keep, is not offered: picking it would be refused)."""
    result = last_check.get("result") if isinstance(last_check, dict) else None
    buckets = result.get("buckets") if isinstance(result, dict) else None
    found = set()
    for b in buckets if isinstance(buckets, list) else []:
        tags = b.get("tags") if isinstance(b, dict) else None
        project = tags.get(TAG_PROJECT) if isinstance(tags, dict) else None
        if is_normal_name(project):
            found.add(project)
    return sorted(found)


def _project_pick(fields: dict[str, Any]) -> dict[str, Any]:
    """The Project pull-down's answer as the two fields a plan has always taken: Personal is scope personal with
    the person's short name, anything else is scope project with that name. Fields that say scope themselves (an
    older console, a plan written by hand) or do not carry the form's hidden field are left as they came."""
    if "scope" in fields or "personal" not in fields:     # "personal": the form's hidden field
        return fields
    personal, project = _text(fields, "personal"), _text(fields, "project")
    if project in ("", personal):
        # Without a short name the owner names the bucket, as before.
        return {**fields, "scope": "personal", "project": "" if personal == PERSONAL_PICK else personal}
    return {**fields, "scope": "project"}


def _pattern_words(pattern: str) -> str:
    """name_pattern in words, like project-environment-region-code."""
    words = {"scope": "project or owner", "region_short": "region", "code": "random code"}
    return re.sub(r"{([a-z_]+)}", lambda m: words.get(m.group(1), m.group(1).replace("_", " ")), pattern)


def _suggest_template(s: Settings, code: str, account: Callable[[], str] | None) -> str | None:
    """The New bucket form's name template: {project}, {owner}, {environment}, {region}, {purpose} stay for the
    console to fill from the fields; the rest is filled in. None when the account cannot be read just now."""
    pattern = s.creation_pattern(name_pattern(s, strict=False))
    out = pattern.replace("{scope}", "{project}").replace("{region_short}", region_short(s.default_region))
    out = out.replace("{code}", code)
    if "{account}" in out:
        try:
            out = out.replace("{account}", account() if account else "")
        except HttpError:
            return None   # no AWS just now: the field stays empty and the suggested name is used
    return out


# The New bucket form's chips: the fixed guardrails every managed bucket gets (console contract "Form layout").
GUARDRAIL_CHIPS = ({"label": "Public access blocked", "details": "Block Public Access on, all four settings"},
                   {"label": "ACLs off", "details": "Object ownership: bucket owner enforced"},
                   {"label": "Encrypted", "details": "Default encryption on every object"},
                   {"label": "Versioned (standard buckets)", "details": "A high-speed bucket does not keep earlier versions"},
                   {"label": "Encrypted connections only", "details": "The bucket policy refuses plain HTTP"})

# The guardrails the nightly check proves, as the Overview lists them, and the settings behind each.
GUARDRAILS = (("Encryption", ("encryption", "bucket_key", KEYS.SETTING)), ("Public access blocked", ("public_access_block", "object_ownership")),
              ("Earlier versions kept", ("versioning",)), ("Clean-up rule", ("lifecycle",)), ("Encrypted connections only", ("policy",)),
              ("Access log", ("logging",)), ("Tags", ("tag", "tags")))
# Those the Exposure score has an answer for (exposure.CHECKS), also of a bucket Tidewater did not make.
EXPOSED = {"Encryption": "encrypted", "Public access blocked": "public_blocked", "Encrypted connections only": "tls_only"}


def _judged(buckets: list[dict[str, Any]], label: str, settings: tuple[str, ...]) -> list[dict[str, Any]]:
    """The buckets a health check can say something about. One taken over with settings of its own (as_found.py) counts where the setting
    changed since, or where the Exposure score looked at it and found it right."""
    def known(b: dict[str, Any]) -> bool:
        if b.get("theirs") or not own_settings(b) or any(_setting_is(d["setting"], settings) for d in b.get("differences", [])):
            return True
        return label in EXPOSED and "exposure" in b and any(c["ok"] for c in EXPOSURE.checks(b["exposure"]) if c["key"] == EXPOSED[label])
    return [b for b in buckets if known(b)]


def _scan_check(buckets: list[dict[str, Any]], at: str | None) -> dict[str, Any] | None:
    """The malware scans as a health check, from the counts the last check kept (malware.summary); None where no bucket is
    scanned. A count that was not read is not a pass."""
    kept = [b["scan"] for b in buckets if "scan" in b]
    if not kept:
        return None
    said = SCANS.summary(buckets).split(": ", 1)[1]
    threats = sum(k.get("threats") or 0 for k in kept)
    if threats and all("scans" in k for k in kept):
        said = (f"{OV.plural(threats, 'threat')} in {OV.plural(sum(k['scans'] for k in kept), 'new file')}, "
                "in the 24 hours before the last check")
        return P.check("Malware", "broken", said, at=at)
    whole = all("scans" in k and "threats" in k for k in kept)
    return P.check("Malware", "broken" if threats else "ok" if whole else "idle", said, at=at, details="In the 24 hours before the last check.")


def not_managed(name: str) -> NoReturn:
    """The refusal for anything asked of a bucket Tidewater doesn't manage."""
    raise NotFound(f"Tidewater doesn't manage {name}. To start, open Settings > Amazon S3.")


def _for_account(actions: list[dict[str, Any]], label: str) -> None:
    """Make a card's buttons act on another account's bucket: the plan or the form of each names that account. A label is a
    lowercase slug (settings.org_accounts, org.label_for), so it stands in an address as it is."""
    for action in actions:
        if "plan" in action:
            action["plan"]["account"] = label
        else:
            action["form"] += f"&account={label}"


def _setting_is(setting: str, names: tuple[str, ...]) -> bool:
    return setting in names or ("tag" in names and setting.startswith("tag "))


def _when(doc: dict[str, Any] | None) -> datetime | None:
    """A kept document's time ({"at": ISO}) as a datetime, or None."""
    return DATES.moment(read_kept((doc or {}).get("at"), needs_zone=True))


def _error_regions(result: dict[str, Any]) -> dict[str, list[str]]:
    """The regions where the last check could not read a bucket: {region: [error code per bucket]} (an error with
    no region, when even the bucket's location could not be read, is left out)."""
    out: dict[str, list[str]] = {}
    errors = result.get("errors") if isinstance(result, dict) else None
    for e in errors if isinstance(errors, list) else []:
        if isinstance(e, dict) and isinstance(e.get("region"), str) and e["region"].strip():
            out.setdefault(e["region"].strip(), []).append(str(e.get("error") or "no answer"))
    return out


def _regions_words(found: dict[str, list[str]]) -> str:
    """"af-south-1", "af-south-1 and me-south-1", or three and "N more regions"."""
    return and_words(sorted(found), most=3, more="region")


def _refused_words(codes: list[str], region: str) -> str:
    """"the last check could not read 2 buckets", then why."""
    n = len(codes)
    text = f"the last check could not read {n} bucket{'' if n == 1 else 's'}"
    return TR.explain(text, sorted(set(codes)), region).rstrip(".")


def _only_old_keys(entry: dict[str, Any]) -> list[str]:
    """Who has an old key permission, when that is all a checked bucket has wrong: no repair plan mends it, Remove does."""
    diffs = entry.get("differences") or []
    return str(diffs[0]["found"]).split(", ") if diffs and all(d["setting"] == GRANTS.OLD_KEY for d in diffs) else []


def _repair_action(name: str, label: str = "See the repair plan") -> dict[str, Any]:
    return P.action("repair", label, plan={"type": REQUEST_TYPE, "action": "fix", "bucket": name, **ON_CARD},
                    undo="Nothing changes until you confirm the plan.")


def _list_details(b: dict[str, Any]) -> str | None:
    """The Buckets row's second line: its region, and for a bucket the last check could not read, why and when it
    was last read."""
    region = b.get("region") if isinstance(b.get("region"), str) and b["region"].strip() else None
    if b.get("kind") == "express":
        region = f"High-speed (S3 Express One Zone) · {region} · {b.get('zone', '')}"
    if b.get("status") != UNCHECKED:
        return region
    why = "not read at the last check"
    when = f"; this is how it was on {b['read_at']}" if isinstance(b.get("read_at"), str) and b["read_at"] else ""
    text = "; ".join(x for x in (region, why + when) if x)
    return TR.explain(text, [str(b.get("error") or "")], b.get("region"))


def _unpriced(buckets: list[dict[str, Any]]) -> list[str]:
    """The regions of these buckets without prices of their own; high-speed buckets have a price table of their own."""
    return sorted({r for b in buckets if isinstance(r := b.get("region"), str)
                   and not PRICES.known_region(r, b.get("kind") == "express")})


def _prices_note(regions: list[str]) -> str | None:
    """Said on the cost card when a region has no prices of its own in prices.py (us-east-1's are used)."""
    other = [r for r in regions if r and not PRICES.known_region(r)]
    if len(other) > 3:      # many regions: the card's line stays short
        return f"{PRICES.DEFAULT_REGION} prices used for {', '.join(other[:3])} and {len(other) - 3} more regions"
    return f"{PRICES.DEFAULT_REGION} prices used for {', '.join(other)}" if other else None


def _round(gb: float) -> float:
    return round(gb, 2) if gb >= 0.01 or gb == 0 else (round(gb, 6) or gb)


# ------------------------------------------------------------------ what a request may hold

_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


BODY_WORDS = {
    strict_json.NOT_TEXT: "the body is not JSON (it is not UTF-8 text); send a JSON object in UTF-8",
    strict_json.TOO_DEEP: "the body is not JSON this service reads (it is nested too deeply); send a flatter JSON object",
    strict_json.NOT_JSON: "the body is not JSON; send a JSON object",
    strict_json.NOT_OBJECT: "the body must be a JSON object; send one instead",
}


def body_json(body: bytes) -> dict[str, Any]:
    """A request body as a JSON object, or HttpError(400) in S3's own plain words. A name given twice is taken as it always
    was here: the last value counts."""
    return serve.json_body(body, words=BODY_WORDS, twice=True)


def state_relative(path: str, folder: Any) -> str:
    """A file in the state folder as the console shows it: its place inside the folder (undo/<note>.json)."""
    from pathlib import Path
    p, base = Path(path), Path(folder)
    try:
        return p.relative_to(base).as_posix()
    except ValueError:
        return p.name


def log_line(text: str, limit: int = 300) -> str:
    """One log line: control characters (terminal codes, line breaks) shown as ?, at most limit characters."""
    text = _CONTROL.sub("?", clean(text))
    return text if len(text) <= limit else text[:limit - 1] + "…"


# The AWS answer behind the refusal a request ends on, from _route to handle (each request has its own thread).
_SEEN = threading.local()


SELF_SERVICE = "/v1/user-self-service"
MY_ACCESS = "/v1/my-access"             # its earlier name: a console from before the new one still asks it
FILES_PAGE_RE = re.compile(r"/v1/pages/buckets/([^/%]+)/files")
PLUGIN = "/v1/plugin.json"
# A letter, digit, dash, dot, underscore or tilde sent encoded: the characters no address needs to encode (RFC 3986, 2.3).
ENCODED_PLAIN = re.compile(r"%(?:3[0-9]|[46][1-9a-f]|[57][0-9a]|2[de]|5f|7e)", re.IGNORECASE)


class S3Service(serve.Service):
    """The kit's service plus the contract's settings endpoints (GET and PUT /v1/settings, section 5), and odd input
    refused in plain words before the kit's routes see it."""

    def handle(self, method: str, target: str, headers: dict[str, str] | None = None,
               body: bytes = b"") -> tuple[int, Any]:
        """One request, answered. A refusal is cleaned on its way out: no secrets, no control characters, and AWS's own answer only
        under details."""
        _SEEN.found = None
        status, doc = super().handle(method, target, headers, body)
        found, _SEEN.found = _SEEN.found, None
        if isinstance(doc, dict) and (status != 200 or doc.get("status") in ("failed", "refused", "error", "stopped")):
            doc = diagnostic(doc, self.secret, *(v for k, v in (headers or {}).items()
                                                if k.lower() == serve.PERSON_HEADER.lower()),
                             *BUTTONS.secrets(headers))
            # A refusal that names what was sent (a region, a bucket) keeps to one line: line breaks and terminal
            # codes in the request show as ?, as in the log.
            if isinstance(doc.get("message"), str):
                doc["message"] = _CONTROL.sub("?", doc["message"])
            if isinstance(doc.get("problems"), dict):
                if status == 422:       # for a person: no field's name from the code; the names stay in problems
                    REFUSED.on_page(doc, {k: f.label for k, (_, f) in CS._all_fields(self.tool.s).items()}
                                    if target.partition("?")[0] == "/v1/settings" else None)
                doc["problems"] = {k: _CONTROL.sub("?", v) if isinstance(v, str) else v for k, v in doc["problems"].items()}
            if status != 200 and found:     # under details, for a support case; never in the message
                doc = TR.with_support(doc, found)
            if status != 200 and "message" in doc and target.partition("?")[0].startswith(SETUP_PAGE.PREFIX):
                doc.setdefault("error", doc["message"])     # the page's contract: every refusal has its sentence there
        return status, doc

    def person(self, headers: dict[str, str]) -> Person:
        """Who the console signed, with their role for S3."""
        person, claims = self._signed(headers)
        if claims is None:
            return person
        return SignedPerson(person.id, person.name, person.roles, signed_role(claims), str(claims.get("short_name") or ""))

    def body_limit(self, method: str, target: str) -> int:
        """The largest body in bytes: one piece of an upload is larger than any JSON this service reads."""
        piece = OFFERED.END_USER_SERVICES and method == "PUT" and target.partition("?")[0].rstrip("/") == BUTTONS.PART
        return BUTTONS.PART_BYTES if piece else serve.MAX_BODY

    def _files_person(self, headers: dict[str, str]) -> Person:
        """Who asks for the files page or one of its calls. AWS decides there, on their own sign-in, so somebody without a role for this tool
        is let in too, when the console signed that End user services is on and who they are in AWS."""
        person, claims = self._signed(headers)
        if claims is None:
            return person
        on, name = claims.get("user_self_service_on") is True, ""
        if "username" in claims:
            value = next(v for k, v in headers.items() if k.lower() == serve.PERSON_HEADER.lower())
            name = serve.read_aws_person(self.secret or "", value, self.clock(), self.tool_id).username or ""
        BUTTONS.signed(name, on)
        if claims.get("roles") == [] and on and name:
            return SignedPerson(person.id, person.name, person.roles, "")
        return SignedPerson(person.id, person.name, person.roles, signed_role(claims))

    def _signed(self, headers: dict[str, str]) -> tuple[Person, dict[str, Any] | None]:
        """Who the console signed and all it signed; None in open mode, where nobody signs."""
        # A header with letters outside ASCII (the kit's signature check raises TypeError on them) or a signed payload
        # whose times are out of range (OverflowError) is malformed, not a failure of the tool.
        try:
            person = super().person(headers)
            if self.open:
                return person, None
            value = next(v for k, v in headers.items() if k.lower() == serve.PERSON_HEADER.lower())
            claims = json.loads(serve._unb64(value.split(".")[1]))      # its signature was checked just above
        except (TypeError, OverflowError, ValueError) as e:
            raise HttpError(401, "the person header is malformed; sign in to the console again") from e
        if self.tool_id and claims.get("aud") != self.tool_id:      # the kit lets an empty one pass
            raise HttpError(401, "the person header is not for this tool; open it from the console again")
        return person, claims

    def _route(self, method: str, target: str, headers: dict[str, str], body: bytes) -> Any:
        """One request, with the settings it began with; a page also reads each kept file once."""
        one_request = getattr(self.tool, "one_request", nullcontext)
        try:
            with TURN.asked(), one_request(), one_look() if method == "GET" else nullcontext(), BUTTONS.asked(headers):
                doc = self._route_one(method, target, headers, body)
                return VIEW_ONLY.clean(self.tool, urlsplit(target).path.rstrip("/"), doc) if method == "GET" else doc
        except StateFolderError as e:   # what an apply did in AWS is answered before this (_make)
            raise HttpError(503, f"The tool's state folder cannot be written: {e.why}. Nothing was changed in AWS. Make room "
                                 "there or correct the folder's permissions, then try again") from e
        except Exception as e:          # the AWS answer behind a refusal, for handle's details
            _SEEN.found = TR.support(e)
            raise

    def _from_admin(self, headers: dict[str, str]) -> bool:
        """Whether an admin asks at an open address, where a missing or wrong note is no refusal."""
        try:
            return is_admin(self.person(headers))
        except HttpError:
            return False

    def _setup_step(self, method: str, step: str, person: Person, body: bytes) -> Any:
        """Connect AWS (connect/): only for someone the console signed, who may change the settings."""
        steps = getattr(self.tool, "setup", None)
        if steps is None:
            raise NotFound()
        if self.open:
            raise HttpError(403, "setup needs the console's token: this service was started with --open")
        admins_only(person)
        if step == "page" or step.startswith("page/"):
            return SETUP_PAGE.answer(steps, method, step.removeprefix("page").lstrip("/"),
                                     body_json(body) if method == "POST" else {})
        if step == "connect" or step.startswith("connect/"):
            return CONNECT.answer(steps, method, step.removeprefix("connect").lstrip("/"),
                                  body_json(body) if method == "POST" else {})
        raise NotFound()

    def _route_one(self, method: str, target: str, headers: dict[str, str], body: bytes) -> Any:
        try:
            path = urlsplit(target).path.rstrip("/") or "/"
        except ValueError as e:    # "//[x/v1/status": not an address
            raise HttpError(400, "the address is not valid; open the page from the console again") from e
        # S3's checks compare the address as it was sent and the toolkit decodes it later, so a plain letter sent encoded
        # (%63rm for crm) would pass them as another name. Nothing that sends an address right encodes these.
        if path.startswith("/v1/") and ENCODED_PLAIN.search(path):
            admins_only(self.person(headers))
            raise HttpError(400, "the address is not valid; open the page from the console again")
        if method == "GET" and path == PLUGIN:
            return self.tool.manifest(names=self._from_admin(headers))
        # The toolkit decodes each segment then joins them. A slash inside an id
        # would otherwise select a different page (for example a bucket's Files card).
        if method == "GET" and path.startswith("/v1/pages/") and "%2f" in path.lower():
            self.person(headers)
            raise HttpError(400, "A name cannot contain a slash. Open the page from the console again.")
        if OFFERED.END_USER_SERVICES and path in (SELF_SERVICE, MY_ACCESS):
            # The one thing open to somebody without a role, at its two addresses: what they can use themselves. The toolkit checks
            # the signed header and hands my_access who they are in AWS.
            if self.open:
                raise HttpError(403, "End user services needs a console that says who the person is in AWS. "
                                     "Start S3 without --open, then open this page from the console.")
            self._signed(headers)       # the toolkit lets a note through that names no tool
            _SEEN.again = parse_qs(urlsplit(target).query).get("again") == ["1"]
            try:
                return super()._route(method, path, headers, body)
            finally:
                _SEEN.again = False
        if OFFERED.END_USER_SERVICES and path in BUTTONS.PATHS:
            # The Files page's buttons (file_buttons.py). A piece of an upload is bytes, not JSON, so they are answered before the
            # body is read below.
            self._files_person(headers)
            query = {k: v[-1] for k, v in parse_qs(urlsplit(target).query).items()}
            return BUTTONS.answer(self.tool, method, path, query, body, body_json)
        if OFFERED.END_USER_SERVICES and method == "GET" and (page := FILES_PAGE_RE.fullmatch(path)):
            person = self._files_person(headers)
            query = {k: v[-1] for k, v in parse_qs(urlsplit(target).query, keep_blank_values=True).items()}
            if "prefix" in query:
                BUTTONS.at_folder()
            if isinstance(person, SignedPerson) and not person.role:
                # The files page and nothing beside it: no other account's, no commands card.
                if "account" in query or not BUTTONS.draws():
                    raise HttpError(403, ADMINS_ONLY)
                return PW.explain(self.tool.page(f"buckets/{page[1]}/files", query, person))
        if path.startswith("/v1/") and path not in serve.OPEN_PATHS:
            admins_only(person := self.person(headers))
            # The level View: whatever would change something in AWS ends here, for every address below (view_only.py).
            if (hidden := VIEW_ONLY.refuse(self.tool, method, path, lambda: body_json(body), person)) is not None:
                return hidden
        if path.startswith(BUTTONS.BASE + "/") or path in (SELF_SERVICE, MY_ACCESS):     # the known ones: End user services is off
            raise NotFound()
        if method in serve.CHANGING and path not in serve.OPEN_PATHS and path.startswith("/v1/"):
            body_json(body)        # after who is asking (401, above): what they sent (400)
        if path == "/v1/settings":
            if method == "GET":
                return self.tool.settings_doc()
            if method == "PUT":
                return self.tool.save_settings(body_json(body), person)
            raise HttpError(405, "use GET or PUT")
        if path == GREW.PATH:
            if method != "GET":
                raise HttpError(405, "use GET")
            return self.tool.grew((parse_qs(urlsplit(target).query).get("days") or [""])[-1])
        if path == UNMANAGED.PATH:
            if method != "GET":
                raise HttpError(405, "use GET")
            query = parse_qs(urlsplit(target).query)
            return self.tool.unmanaged(person, (query.get("q") or [""])[-1], (query.get("after") or [""])[-1])
        # The file has an address among the pages, as the console asks, but is none of the tool's pages: it is answered here only.
        if path in (MANY.BASE, MANY.NOTES.FILE) or path.startswith(MANY.BASE + "/"):
            person = self.person(headers)
            query = {k: v[-1] for k, v in parse_qs(urlsplit(target).query).items()}
            return MANY.answer(self.tool.many_tool().many, method, path, query, lambda: body_json(body), person)
        if path == BROKE.PATH:
            if method != "GET":
                raise HttpError(405, "use GET")
            return self.tool.broke((parse_qs(urlsplit(target).query).get("example") or [""])[-1])
        if path == IN_USE.PATH:
            if method != "GET":
                raise HttpError(405, "use GET")
            return self.tool.tags_in_use()
        if path == GROUPS:
            if method != "GET":
                raise HttpError(405, "use GET; reload the console")
            return self.tool.every_group(person)
        if path == GROUP_PEOPLE:
            if method != "GET":
                raise HttpError(405, "use GET; reload the console")
            return self.tool.group_people((parse_qs(urlsplit(target).query).get("group") or [""])[-1], person)
        if path.startswith("/v1/setup/"):
            return self._setup_step(method, path.removeprefix("/v1/setup/"), person, body)
        doc = super()._route(method, target, headers, body)
        if method == "GET" and path == serve.NEEDS_PATH and isinstance(doc, dict) and isinstance(doc.get("items"), list):
            doc = {**doc, "items": self.tool.since_when(doc["items"])}
        # Each AWS term explained once on the page or form that uses it (page_words.TERMS).
        return PW.explain(doc) if method == "GET" and path.startswith(("/v1/pages/", "/v1/forms/")) else doc


# What the web server says when a request never reaches the service, in S3's own sentences (the toolkit's DOOR_WORDS have others).
HTTP_WORDS = {
    "chunks": "send the body with a Content-Length (not in chunks)",
    "two-lengths": "the request has two different Content-Length headers; send one",
    "length": "Content-Length must be a whole number of bytes; send the body's length",
    "too-large": "the body is too large",
    "short": "the body ended before its Content-Length; send the whole body",
    "slow": "the request took too long to arrive; send it again",
    "stopping": "S3 is stopping, so nothing was changed. Try again in a minute.",
    "address": "the address is too long",
    "headers": "the request has too many or too long headers",
    "method": "this service answers GET, POST and PUT",
    "version": "this service speaks HTTP/1.0 and HTTP/1.1",
    "unreadable": "the request is not valid HTTP",
    "answer": "the tool failed (its answer was not JSON)",
}
HTTP_METHODS = ("GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS")
# The addresses a log line names. Any other shows as "-": it can hold a bucket's or a person's name.
LOGGED = frozenset(("/v1/status", "/v1/health", "/v1/settings", "/v1/plan", "/v1/apply",
                    *CONNECT.PATHS, *SETUP_PAGE.PATHS, *BUTTONS.PATHS))


def _log_request(method: str | None, target: str, said: Any) -> None:
    """One line for the log: the method, the address if it may be named, and the status."""
    if not str(said).isdigit():
        if said:        # not a status: the caller did not wait
            print(log_line("HTTP caller left before the answer"), flush=True)
        return          # what Python's server says by itself can repeat the request
    path = target.partition("?")[0]
    print(log_line(f"{method if method in HTTP_METHODS else '-'} {path if path in LOGGED else '-'} {said}"), flush=True)


class _AtTheDoor:
    """The service as the web server sees it. Before it takes a large piece of an upload, the toolkit's server asks who
    sends it (person). S3Service.person also asks for a role, which somebody who uploads from their own files page does not
    have, so here the console's signature is enough. _route checks the rest once the piece is here."""

    def __init__(self, service: S3Service) -> None:
        self.open, self.handle, self.body_limit = service.open, service.handle, service.body_limit
        self._signed = service._signed

    def person(self, headers: dict[str, str]) -> Person:
        """Who the console signed."""
        return self._signed(headers)[0]


def make_server(service: S3Service, host: str, port: int) -> ThreadingHTTPServer:
    """The toolkit's web server for S3, with S3's sentences and choices (serve.Door says what each one does). Open mode only
    on loopback. server.changes counts the changes under way; cli.run_server waits for them on a stop signal."""
    changes = STOPPING.Changes()
    server = serve.make_server(_AtTheDoor(service), host, port, serve.Door(   # type: ignore[arg-type]
        changes=changes, answer_slow=True, waiting=128, methods=HTTP_METHODS, always_status=True, utf8_address=True,
        strict_answer=True, show_errors=False, log=_log_request, words=HTTP_WORDS))
    service.listens_on = host       # open mode answers only requests for this address (the toolkit checks it)
    server.changes = service.tool.changes = changes     # type: ignore[attr-defined]
    return server


def carry_fixed_fields(form: dict[str, Any]) -> dict[str, Any]:
    """The console sends a form as {...submit.plan, fields: <the form's answers>} (contract, "An action with a form"),
    so fixed values kept in submit.plan.fields (do: new, the region) never reached the plan: the tool refused it with
    "do: pick one of ...". Each fixed value also becomes a hidden field, so it is one of the answers."""
    fixed = ((form.get("submit") or {}).get("plan") or {}).get("fields") or {}
    keys = {f.get("key") for f in form.get("fields") or []}
    for k, v in fixed.items():
        if k not in keys and isinstance(v, (str, int, float, bool)):
            form.setdefault("fields", []).append({"key": k, "label": k, "kind": "hidden", "default": v})
    return form
