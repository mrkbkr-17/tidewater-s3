"""New table bucket: the calm form's words, its refusals in the same sentences, and its plan page.

The layout is New bucket's (new_form.py), and so are its tags: the same shared part (web.py, _new_tags_field). Only words and hints for
the console are here. The request, the plan and the calls are tables.py's, which checks every answer itself.
"""

from __future__ import annotations

import re
from typing import Any

from . import new_form as NEW
from . import tables as TABLES
from .plan import Plan
from .recipe import day_words

LINE = "A table bucket holds tables instead of files. Tools like Athena and Spark make the tables and read them."
PROMISE = {"line": "Private and encrypted.", "more": "What does that mean?",
           "points": ["No one on the internet can open it.", "Every table is encrypted.", "Tidewater can't read what is in your tables."]}
NAME_LABEL = "Table bucket name"
# The length has a sentence of its own, which the tool says; so has a name AWS keeps for itself.
NAME_PATTERN = "^[a-z0-9][a-z0-9-]+[a-z0-9]$"
NAME_WRONG = "Use 3 to 63 lowercase letters, digits and dashes for the name, like crm-dev-use1-a7f3."
NAME_MISSING = "Enter a name, or use the suggested one."
PROJECT_HELP = "Starts the suggested name."
PERSONAL_HELP = "Your own name starts the suggested name."
IN_NAME = "Goes in the suggested name."
PROJECT_MISSING = "Enter a short name for the project, like crm."
PROJECT_WRONG = "Use lowercase letters, digits and dashes, starting with a letter, like crm."
OWNER_MISSING = NEW.OWNER_MISSING.replace("this bucket", "this table bucket")
PROJECT_OTHER = {"label": "New project's short name", "placeholder": "like crm", "wrong": PROJECT_WRONG}
CLOSED = "No one on the internet can open it, whichever you pick."
RIGHT_FOR_MOST = "Standard is right for most."
NO_KEY = "Your own key isn't set up yet."
ONE_KIND = "No one on the internet can open it."
KEY_CARD = {**NEW.KEY_CARD,
            "lines": [NEW.KEY_CARD["lines"][0].replace("for most buckets", "for most table buckets"), *NEW.KEY_CARD["lines"][1:]],
            "good_to_know": NEW.KEY_CARD["good_to_know"].replace("files encrypted", "tables encrypted")}

STORAGE = {"standard": ("Standard", "Best when the tables are read often. Used for tables made from now on.", "Standard storage"),
           "intelligent-tiering": ("Intelligent-Tiering", "AWS moves data no one reads to a cheaper tier. No fee to read it back. Used for "
                                   "tables made from now on.", "Intelligent-Tiering")}
CLEAN_UP = {"on": ("On (recommended)", "When a table changes, old files can be left behind. S3 sets them aside, then deletes them. Deleted "
                   "files can't be brought back.", "unused files cleaned up"),
            "off": ("Off", "Old files that no table uses are never deleted. You keep paying for them.", "unused files kept")}
NAMESPACES_HELP = ("A namespace keeps related tables together, like a schema in a database. Put a comma between them. You can add more "
                   "later.")
CONNECT_LABEL = "Use with Athena, Redshift and EMR"
NOT_NOW = "Lets these tools list the tables. You can do this later on the Table buckets page."
NEED = "One of these needs your answer"
DAYS_PATTERN = "^([1-9][0-9]{0,2}|[12][0-9]{3}|3[0-5][0-9]{2}|36[0-4][0-9]|3650)$"
DAYS_WRONG = {"unreferenced_days": f"Enter after how many days unused files are set aside, from 1 to {TABLES.MAX_DAYS}.",
              "noncurrent_days": f"Enter after how many days unused files are deleted, from 1 to {TABLES.MAX_DAYS}."}
DAYS_LABEL = {"unreferenced_days": "Set aside after (days)", "noncurrent_days": "Then delete after (days)"}

TITLE = "Check the new table bucket"
LEAD = "Nothing has been made yet. Check this, then create the table bucket."
FIXED = "The name and region can't be changed later."
KEPT = "Files no table uses any more are never deleted, and you pay for them."
UPKEEP = "S3 tidies every new table by itself: it joins small files and removes old versions of the table."
NOT_CONNECTED = "Athena, Redshift and EMR don't list these tables until you connect them on the Table buckets page."
KEY_GONE = "If your encryption key is ever deleted, the tables can't be opened again."
# Notes of the plan that the page says in its own lines, and those for its technical details. Any other note stays in view.
SAID = ("A table bucket for Apache Iceberg tables in ", "Unreferenced file removal: ", "Compaction and snapshot expiry are set per table",
        "Cost: table storage about ", "The analytics services integration ", "Lake Formation: the catalog is made in IAM access mode")
KEY_NOTE = re.compile(r"The \S+ KMS key's policy gains one statement ")

NO_NAMESPACE = "None yet. A table needs a namespace."
NEXT_LABEL = "Next: make a table"
NEXT = "Tidewater doesn't make tables. Make them with a tool like Athena or Spark."
NEXT_CONNECT = "To use Athena, connect it first on the Table buckets page."
NEXT_CONNECTED = "Athena, Redshift and EMR are connected."


def connects(region: str) -> str:
    """The line that says how far connecting reaches: the whole region."""
    return (f"Connects every table bucket in {region}, not only this one. People still need permission in AWS to read the tables.")


def already(region: str) -> str:
    """The line shown when the region is connected already."""
    return f"Already connected for every table bucket in {region}."


def encryption_help(has_key: bool, kinds: int) -> str:
    """The line under Encryption: which kind suits most people, or why there is no choice."""
    if kinds < 2:
        return ONE_KIND
    return f"{RIGHT_FOR_MOST if has_key else NO_KEY} {CLOSED}"


def by_answer(field: dict[str, Any], helps: dict[str, str]) -> dict[str, Any]:
    """The line under the field follows its own answer (the console's vary, as Bucket kind does), each entry keeping that answer."""
    words = {"label": field["label"], "placeholder": "", "required": bool(field.get("required"))}
    return field | {"vary": {"field": field["key"], "values": {v: {**words, "default": v, "help": h} for v, h in helps.items()}}}


def _choice(key: str, label: str, answers: dict[str, tuple[str, str, str]], default: str) -> dict[str, Any]:
    field = {"key": key, "label": label, "kind": "choice", "required": True, "default": default, "help": answers[default][1],
             "choices": [{"value": v, "label": name, "line": line} for v, (name, line, _) in answers.items()]}
    return by_answer(field, {v: line for v, (_, line, _) in answers.items()}) | {
        "row": {"says": {"values": {v: says for v, (_, _, says) in answers.items()}}}}


def analytics_key(region: str, regions: list[str]) -> str:
    """The field that asks about connecting: one for the only region, else one for each, as a line can follow only one other answer."""
    return "analytics" if len(regions) == 1 else f"analytics-{region}"


def _connect(region: str, regions: list[str], on: bool | None) -> dict[str, Any]:
    grey = {"disabled": True} if on else {}
    field = {"key": analytics_key(region, regions), "label": CONNECT_LABEL, "kind": "choice", "required": True, "default": "no",
             "help": already(region) if on else NOT_NOW,
             "choices": [{"value": "no", "label": "Not now", **grey}, {"value": "yes", "label": "Connect", **grey}],
             "row": {"says": {"values": {"no": "Athena connected" if on else "Athena not connected", "yes": "connects Athena"}}}}
    if not on:
        field = by_answer(field, {"no": NOT_NOW, "yes": connects(region)})
    return field | ({} if len(regions) == 1 else {"only_when": {"field": "region", "values": [region]}})


def advanced(settings: Any, regions: list[str], connected: dict[str, bool | None]) -> list[dict[str, Any]]:
    """The fields of the row Advanced settings. connected: whether each region is already connected, None when that was not read."""
    store = settings.tables_storage_class
    untouched = [STORAGE[store][2], CLEAN_UP["on"][2], "no namespaces"]
    if len(regions) == 1 and connected.get(regions[0]) is not None:
        untouched.append("Athena connected" if connected[regions[0]] else "Athena not connected")
    fields = [
        _choice("storage", "Storage for new tables", STORAGE, store),
        _choice("file_removal", "Clean up unused files", CLEAN_UP, "on"),
        *({"key": key, "label": DAYS_LABEL[key], "kind": "text", "required": True, "default": str(days), "pattern": DAYS_PATTERN,
           "missing": DAYS_WRONG[key], "wrong": DAYS_WRONG[key], "only_when": {"field": "file_removal", "values": ["on"]},
           "row": {"needs": NEED}}
          for key, days in (("unreferenced_days", settings.tables_unreferenced_days), ("noncurrent_days", settings.tables_noncurrent_days))),
        {"key": "namespaces", "label": "Namespaces", "kind": "text", "help": NAMESPACES_HELP, "placeholder": "sales, web_events",
         "width": "full", "row": {}},
        *(_connect(r, regions, connected.get(r)) for r in regions)]
    row = {"key": "more", "label": NEW.MORE_ROW["label"], "untouched": " · ".join(untouched)}
    return [{**f, "row": {**row, **f["row"]}} for f in fields]


# ------------------------------------------------------------ refusals in the form's own sentences

def name_wrong(name: str, region: str) -> str:
    """What is wrong with this name, in the form's words; a name that fits can only be taken."""
    if not name:
        return NAME_MISSING
    if len(name) > 63:
        return f"The name has {len(name)} characters. AWS allows 63. Edit it to make it shorter."
    if not TABLES.NAME_RE.fullmatch(name):
        return NAME_WRONG
    if start := next((p for p in TABLES.RESERVED_PREFIXES if name.startswith(p)), ""):
        return f"AWS keeps names that start with {start} for itself. Edit the name."
    if end := next((p for p in TABLES.RESERVED_SUFFIXES if name.endswith(p)), ""):
        return f"AWS keeps names that end with {end} for itself. Edit the name."
    return f"You already have a table bucket named {name} in {region}. Use another name."


def namespaces_wrong(names: list[str], there: list[str] | None = None) -> str | None:
    """there: the names the table bucket has already, where that is known."""
    if bad := next((n for n in names if not TABLES.NS_RE.fullmatch(n)), None):
        return f'Change "{bad}". Use lowercase letters, digits and underscores, like web_events.'
    if bad := next((n for n in names if n.startswith("aws")), None):
        return f'Change "{bad}". AWS keeps names that start with aws for itself.'
    if twice := next((n for i, n in enumerate(names) if n in names[:i]), None):
        return f"{twice} is there twice. Keep one."
    if taken := next((n for n in names if n in (there or ())), None):
        return f"This table bucket already has {taken}. Use another name."
    if len(names) > TABLES.MAX_NAMESPACES:
        return f"Add {TABLES.MAX_NAMESPACES} at a time. You have {len(names)}."
    return None


def form_words(problems: dict[str, str], name: str, region: str, project: str, namespaces: list[str]) -> dict[str, str]:
    """A refused New table bucket in the sentences the form has for the same mistakes; the command line keeps its own words."""
    out = {**problems, **{k: words for k, words in DAYS_WRONG.items() if k in problems}}
    # A naming rule that can't be read, or that needs an answer the form doesn't have, is said as it came.
    if "name" in out and "name_pattern" not in out["name"] and "Settings > Naming" not in out["name"]:
        out["name"] = name_wrong(name, region)
    if "project" in out:
        if not project:
            out["project"] = PROJECT_MISSING
        elif not re.fullmatch(NEW.PROJECT_PATTERN, project):
            out["project"] = PROJECT_WRONG
    if "namespaces" in out and (words := namespaces_wrong(namespaces)):
        out["namespaces"] = words
    if "who owns it" in out.get("owner", ""):
        out["owner"] = OWNER_MISSING
    return out


# ------------------------------------------------------------ the plan page

def _chosen(plan: Plan, connects_now: bool, connected: bool | None, settings: Any,
            owners: dict[str, str]) -> list[dict[str, Any]]:
    asked = plan.request
    removal, own_key = asked["removal"], plan.expected["bucket"]["encryption"]["algorithm"] == "aws:kms"
    mine = asked.get("short_name") or asked["owner"]
    tags = [f"{k}={v}" if v else k for k, v in (asked.get("tags") or {}).items()]
    rows = [("Project", asked.get("project") or (f"Personal: just for you ({mine})" if asked.get("scope") == "personal" else "")),
            ("Environment", asked["environment"]), ("Owner", owners.get(asked["owner"], asked["owner"])), ("Region", plan.region),
            ("Encryption", "Your own encryption key" if own_key else "Standard encryption"), (NEW.TAGS_LABEL, ", ".join(tags) or "None"),
            ("Storage for new tables", STORAGE[asked["storage"]][0]),
            ("Clean up unused files", f"On: {day_words(removal['unreferenced_days'])}, then {day_words(removal['noncurrent_days'])}"
             if removal["status"] == "enabled" else "Off"),
            ("Namespaces", ", ".join(asked["namespaces"]) or "None"),
            ("Athena, Redshift and EMR", "Connect" if connects_now else "Already connected" if connected else "Not now")]
    return [{"label": NAME_LABEL, "value": plan.bucket, "name": True}, *({"label": k, "value": v} for k, v in rows if v)]


def plan_page(plan: Plan, notes: list[str], settings: Any, connected: bool | None,
              owners: dict[str, str]) -> tuple[dict[str, Any], list[str]]:
    """What the console's plan page of a new table bucket shows beside the steps, and the notes it leaves to the technical details.
    owners: the name shown for an owner tag. connected: whether Athena and the others are connected in the region now; None when that could not be read."""
    removal = plan.request["removal"]
    connects_now = any(c.operation == "CreateCatalog" for c in plan.calls)
    good = [FIXED, f"Files no table uses any more are set aside after {day_words(removal['unreferenced_days'])} and deleted "
            f"{day_words(removal['noncurrent_days'])} later. They can't be brought back." if removal["status"] == "enabled" else KEPT, UPKEEP]
    if connects_now:
        good.append(f"Every table bucket in {plan.region} is connected to Athena, Redshift and EMR, not only this one. People still need "
                    "permission in AWS to read the tables.")
    elif connected is False:
        good.append(NOT_CONNECTED)
    if plan.expected["bucket"]["encryption"]["algorithm"] == "aws:kms":
        good.append(KEY_GONE)
    left = [n for n in notes if n.startswith(SAID) or KEY_NOTE.match(n)]
    price = f"${settings.tables_cents_per_hundred_gb_month / 10_000:.4f}"
    return {"title": TITLE, "lead": LEAD,
            "cost": f"An empty table bucket costs nothing. Tables cost about {price} per GB a month, plus reading, writing and upkeep by S3.",
            "good_title": "Good to know before you create it", "good_to_know": good + [n for n in notes if n not in left],
            "chosen": _chosen(plan, connects_now, connected, settings, owners)}, left


def next_step(analytics: str) -> str:
    """On the page of a table bucket without tables. analytics: tables.catalog_words, or "not read"."""
    return " ".join(filter(None, (NEXT, NEXT_CONNECTED if analytics.startswith("on") else NEXT_CONNECT if analytics == "off" else "")))


# ------------------------------------------------------------ Add namespaces, on a table bucket that is there

ADD_TITLE = "Add namespaces"
ADD_LINE = "A namespace keeps related tables together, like a schema in a database."
ADD_HELP = "Name each one after what its tables are about. Put a comma between them."
ADD_MISSING = "Enter at least one name, like sales."
ADD_CHECK = "Check the new namespaces"
ADD_LEAD = "Nothing has been made yet. Check this, then add the namespaces."
ADD_GOOD = ("A namespace costs nothing.", "Only a namespace without tables can be deleted.")


def add_label(names: Any) -> str:
    """The button's words, for one namespace or more."""
    return "Add namespace" if len(names or ()) == 1 else ADD_TITLE


def add_form(bucket: str, there: list[str] | None) -> dict[str, Any]:
    """The words and the field of the form. there: the namespaces it has now; None when they could not be read, and nothing is said."""
    has = "" if there is None else f" It has: {', '.join(there[:50])}{', …' if len(there) > 50 else ''}." if there else " It has none yet."
    # The console has no place for a name under a form's title, so the first line starts with it.
    return {"title": ADD_TITLE, "line": f"{bucket}. {ADD_LINE}", "fields": [
        {"key": "namespaces", "label": "Names", "kind": "text", "required": True, "help": ADD_HELP + has,
         "placeholder": "sales, web_events", "missing": ADD_MISSING, "width": "full"}]}


def add_page(plan: Plan, notes: list[str]) -> dict[str, Any]:
    """What the console's plan page of new namespaces shows beside the steps."""
    return {"title": ADD_CHECK, "lead": ADD_LEAD, "good_title": "Good to know", "good_to_know": [*ADD_GOOD, *notes],
            "chosen": [{"label": NAME_LABEL, "value": plan.bucket, "name": True},
                       {"label": "Namespaces to add", "value": ", ".join(plan.request["namespaces"])}]}
