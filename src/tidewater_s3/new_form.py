"""The New bucket form's calm layout: what stands beside the
fields, which row a field is in, the help cards, and what is said when an answer is missing or does not fit.

All of it is optional words and hints for the console ("look": "calm"); an older console ignores them and draws the same fields.
What the form sends, the plan and the calls to AWS do not follow from anything here. The tool still checks every answer itself:
form_words() gives its refusals the same sentences the form has.
"""

from __future__ import annotations

import re
from typing import Any

from tidewater_toolkit import tags as RULES
from tidewater_toolkit.measure import and_words

from . import express
from .recipe import day_words, parse_folder
from .settings import NEVER_WORD, Settings

LOOK = "calm"
KIND, EXPRESS = "kind", "express"
_POINTS = ("No one on the internet can open it.", "Every file is encrypted, and only encrypted connections are accepted.",
           "An overwritten or deleted file is kept as an earlier version.", "Only your AWS account owns the files.")
PROMISE = {"line": "Private, encrypted and versioned.", "more": "What does that mean?", "points": list(_POINTS),
           "when": {"field": KIND, "values": {EXPRESS: {"line": "Private and encrypted.",
                                                        "points": [_POINTS[0], _POINTS[1], _POINTS[3]]}}}}
# The rows under "Already set for you" (Owner is one of them on New table bucket only; on New bucket it is a main field).
OWNER_ROW = {"key": "owner", "label": "Owner"}
PROTECTION_ROW = {"key": "protection", "label": "Data protection",
                  "off": {"field": KIND, "values": [EXPRESS], "line": "Not available on a high-speed bucket"}}
# `untouched`: what the closed row says while each of its fields still has the answer it opened with.
MORE_ROW = {"key": "more", "label": "Advanced settings",
            "untouched": "Bucket kind, automatic deletion, description and folders"}
LOCK_DAYS_MISSING = "Lock days are missing"

NAME_PATTERN = "^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$"
NAME_WRONG = "Use 3 to 63 lower-case letters, digits and dashes for the bucket name. For example: crm-dev-use1-tkb2"
OWNER_MISSING = "Please pick an Owner (who is responsible for this bucket)."
PROJECT_PATTERN = "^[a-z][a-z0-9-]*$"
PROJECT_MISSING = "Please name the project, like crm (it starts the bucket's name)."
PROJECT_WRONG = "Use lower-case letters, digits and dashes, starting with a letter. For example: crm"
STEPS_WRONG = "Enter at least one step for storage tiering, like STANDARD_IA:30."
LOCK_DAYS_WRONG = "Enter the lock as a number of days, like 30."
OWN_KEY_COST = "Your own key costs about $1 a month in each region."
STORAGE_LINES = {"smart": "AWS moves a file to a cheaper tier when no one reads it. No fee to read it back.",
                 "standard": "Files stay in the standard tier. Best when everything is read often."}
STEPS_OTHER = {"entry": "Your own steps…", "label": "Your own steps", "placeholder": "STANDARD_IA:30",
               "help": "The storage class and after how many days, like STANDARD_IA:30.", "wrong": STEPS_WRONG, "inline": True}
TAGS_LABEL = "Other tags"
TAGS_HELP = "Tidewater adds the owner, project and environment tags for you."
FOLDERS_HELP = "Put a comma between folders. Add =30 to delete that folder's files after 30 days."
_STEP = "[A-Z_]+:[0-9]+"
STEPS = rf"{_STEP}(\s*[+,]\s*{_STEP})*"
ZONE_PATTERN = "^[a-z]{2,5}[0-9]+-az[1-9][0-9]*$"

# The regions of express.ZONES as AWS's console names them (the same AWS page).
REGION_NAMES = {
    "us-east-1": "US East (N. Virginia)", "us-east-2": "US East (Ohio)", "us-west-1": "US West (N. California)",
    "us-west-2": "US West (Oregon)", "ap-east-1": "Asia Pacific (Hong Kong)", "ap-south-2": "Asia Pacific (Hyderabad)",
    "ap-southeast-3": "Asia Pacific (Jakarta)", "ap-southeast-4": "Asia Pacific (Melbourne)", "ap-south-1": "Asia Pacific (Mumbai)",
    "ap-northeast-3": "Asia Pacific (Osaka)", "ap-northeast-2": "Asia Pacific (Seoul)", "ap-southeast-1": "Asia Pacific (Singapore)",
    "ap-southeast-2": "Asia Pacific (Sydney)", "ap-southeast-7": "Asia Pacific (Thailand)", "ap-northeast-1": "Asia Pacific (Tokyo)",
    "eu-central-1": "Europe (Frankfurt)", "eu-west-1": "Europe (Ireland)", "eu-west-2": "Europe (London)", "eu-south-1": "Europe (Milan)",
    "eu-west-3": "Europe (Paris)", "eu-north-1": "Europe (Stockholm)", "il-central-1": "Israel (Tel Aviv)",
    "ca-central-1": "Canada (Central)", "sa-east-1": "South America (São Paulo)", "af-south-1": "Africa (Cape Town)",
}

KEY_CARD = {
    "title": "Set up your own encryption key",
    "lines": ["Standard encryption is right for most buckets. With your own key, you decide who may use it. It costs about $1 a month "
              "in each region.",
              "The person who manages your AWS account sets it up once in each region. It is done with a command, not in the AWS "
              "console."],
    "steps": ["On the computer Tidewater runs on, sign in to AWS as someone who may create encryption keys.",
              "Run `tw-s3 setup --kms`. It shows what it would make and changes nothing.",
              "Read the list, then run `tw-s3 setup --kms --apply`.",
              "Save the settings line it prints.",
              "Come back here and open this form again."],
    "see": "You can pick Your own encryption key.",
    "good_to_know": "If the key is ever deleted, files encrypted with it can't be opened again.",
    "source": "From Tidewater's own setup guide.",
}


def zone_codes(zones: tuple[str, ...]) -> str:
    """Availability Zone IDs in a sentence, each in backticks so the console sets it in monospace."""
    return and_words([f"`{z}`" for z in zones])


def zone_card(regions: list[str], default: str, any_region: bool = False) -> dict[str, Any]:
    """The "?" beside Data center. With one region it names that region; with more, the one picked on the form."""
    one = len(regions) == 1 and not any_region
    named = f"{REGION_NAMES.get(default, default)}" if one else "the one you picked on this form"
    example = express.zone_example(default)
    see = f"An ID like `{example}`." if example else "The ID ends in `-az` and a number."
    for region in regions:
        if zones := express.ZONES.get(region):
            see += f" High-speed buckets work in {zone_codes(zones)} in {'this region' if one else REGION_NAMES[region]}."
    return {
        "title": "Find the zone ID in AWS",
        "lines": ["AWS calls a data center a zone, and each zone has an ID. The bucket is fastest in the same zone as the app that "
                  "uses it."],
        "steps": ["Open the AWS console and sign in to the account the bucket goes in.",
                  f"At the top right, check that the region is {named}.",
                  "Open EC2. You start on the EC2 Dashboard.",
                  "Find the Service health panel. It shows this region's zones and their IDs.",
                  "Copy the ID of the zone your app runs in, and enter it here."],
        "see": see,
        "different": f"A name like `{default}a` is not the ID: it can mean another data center in another account. If you don't know "
                     "which zone the app runs in, ask the person who runs it.",
        "source": "Checked in AWS's own guides, \"AZ IDs\" and \"S3 Express One Zone Availability Zones and Regions\". No one has "
                  "confirmed it on real AWS yet.",
    }


def foot(region: str) -> str:
    """The line under the New bucket form when there is one region, so nothing to pick."""
    return f"Region: {region}, the only one turned on in Settings."


def days_wrong(s: Settings) -> str:
    """What the form says under a number of days outside the limits in Settings."""
    return f"Enter after how many days files are deleted, from {s.min_retention_days} to {s.max_retention_days}."


def days_other(s: Settings) -> dict[str, Any]:
    """The own-number entry of the Delete files after choice: its labels, and its words for a wrong number."""
    return {"entry": "Your own number of days…", "label": "Number of days", "placeholder": "like 90", "wrong": days_wrong(s),
            "inline": True}


def row_words(s: Settings) -> dict[str, dict[str, Any]]:
    """What a closed row says for a field in it: its answer in words of their own, or that it is missing."""
    days = {"1": 1, **s.retention_presets}
    return {KIND: {"says": {"values": {"general": "Standard bucket", EXPRESS: "High-speed bucket"}}},
            "retention": {"says": {"values": {NEVER_WORD: "files kept until you delete them",
                                              **{k: f"files deleted after {day_words(n)}" for k, n in days.items()}},
                                   "other": "files deleted after {answer} days"}},
            "lock_days": {"needs": LOCK_DAYS_MISSING}}


def or_own(choices: list[dict[str, Any]], own: str) -> str:
    """The pattern of a list that also takes an own answer: one of the list's values, or one that fits `own`."""
    return f"^({'|'.join([*(re.escape(c['value']) for c in choices), own])})$"


def key_anywhere(s: Settings, regions: list[str], any_region: bool) -> bool:
    """Whether a region this form offers has the person's own key, so that it can be picked at all."""
    return bool(s.kms_keys) if any_region else any(r in s.kms_keys for r in regions)


def tags_missing(missing: list[str], rules: RULES.TagRules) -> str:
    """"Enter a cost-center.", "Pick a tier." for a tag with a list, or one sentence for several."""
    said, before = [], ""
    for key in missing:
        verb = "pick " if (rule := rules.get(key)) is not None and rule.values else "enter "
        said.append(f"{verb if verb != before else ''}{'an' if key[:1].lower() in 'aeiou' else 'a'} {key}")
        before = verb
    words = and_words(said)
    return words[:1].upper() + words[1:] + "."


def ask_first(field: dict[str, Any], rules: RULES.TagRules) -> dict[str, Any]:
    """The tag rows, with the hints that put the required ones still without a value on top of the form."""
    empty = [r["key"] for r in field["rows"] if r.get("locked") and "from" not in r and not r["value"]]
    if not empty:
        return field
    return {**field, "ask_first": True, "missing": tags_missing(empty, rules),
            "hint_first": f"Your settings ask for {'this tag' if len(empty) == 1 else 'these tags'} on every bucket."}


def _bad_folder(folders: Any) -> str | None:
    items = re.split(r"[\n,]", folders) if isinstance(folders, str) else folders if isinstance(folders, list) else []
    for item in items:
        if isinstance(item, str) and item.strip():
            try:
                parse_folder(item.strip())
            except ValueError:
                return item.strip()
    return None


def form_words(problems: dict[str, str], fields: dict[str, Any], s: Settings) -> dict[str, str]:
    """A refused New bucket plan in the sentences the form itself has for the same mistakes; any other refusal is as it came.
    The command line keeps the recipe's words."""
    out = dict(problems)

    def typed(key: str) -> str | None:
        value = fields.get(key)
        return value.strip() if isinstance(value, str) else None
    if "name" in out and (name := typed("name")) and not re.fullmatch(NAME_PATTERN, name):
        out["name"] = NAME_WRONG
    if "project" in out and (project := typed("project")) and not re.fullmatch(PROJECT_PATTERN, project):
        out["project"] = PROJECT_WRONG
    if "retention" in out and str(fields.get("retention")).strip().lower() != NEVER_WORD:
        out["retention"] = days_wrong(s)
    if "storage" in out and (steps := typed("storage")) and steps not in s.transition_presets and not re.fullmatch(STEPS, steps):
        out["storage"] = STEPS_WRONG
    if "lock_days" in out and (days := typed("lock_days")) and not (days.isascii() and days.isdigit()):
        out["lock_days"] = LOCK_DAYS_WRONG
    if "folders" in out and (bad := _bad_folder(fields.get("folders"))):
        out["folders"] = f'Change the folder "{bad}" to a name, like raw, or a name and days, like raw=30.'
    return out


__all__ = ["ask_first", "form_words", "tags_missing", "zone_card", "zone_codes"]
