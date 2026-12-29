"""People's own tags on a bucket: read in any shape, checked in plain words.

The forms draw tags as rows of Key and Value boxes (a "list" field with `pairs: true`; see tag_field). Every way
in takes the same shapes, so the CLI, the /v1 API, older consoles and the rows all agree:

- rows: [{"key": "env", "value": "dev"}, ...] (what the console's rows send);
- a mapping: {"env": "dev"};
- text, one per line: "env=dev" (an older console's single box), or a list of such strings (CLI --tag).

A bare word, like `test`, is a tag with an empty value (S3 allows that), never an error.
"""

from __future__ import annotations

import re
from typing import Any

from tidewater_toolkit import tags as RULES

from . import shown as NAMES
from .recipe import TAG_PROJECT, TAG_SCOPE, PlanRefused
from .settings import (
    RESERVED_TAG_KEYS, TAG_KEY_MAX as MAX_KEY, TAG_KEY_RE as KEY_RE, TAG_ONE as ONE, TAG_VALUE_MAX as MAX_VALUE, TAG_VALUE_RE as VALUE_RE, Settings,
)
from .systemtags import is_system

MAX_TAGS = 50          # S3's own limit, for every tag on the bucket together
MAX_OBJECT_TAGS = 10   # S3's own limit for the tags of one file (an object)
TOOL_KEY_RE = re.compile(r"Tw[A-Z]")
HINT = "A tag is a label like project = crm. Value can be left empty."
BOX_HELP = "One per line, like env=dev; a word alone is a tag with no value."
# Form fields a required tag can take its value from (the row is shown locked, filled from that field).
FROM_FIELD = {"Owner": "owner", "Environment": "environment", "DataSensitivity": "sensitivity",
              "Description": "description"}
SIZE_LIMIT_TAG = "TwSizeLimitGB"
# The field a required key the tool writes comes from, to name it when the bucket would end without it (an
# optional field left empty). Keys with no field (written from settings) are named on tags.
FIELD_OF = {**FROM_FIELD, "Purpose": "purpose", "Project": "project"}
# Keys every bucket has from a field the form requires: an empty one is refused by that field's own check.
ALWAYS = {"Owner", "Environment", "DataSensitivity"}


# Not the toolkit's tags.parse_tags: S3 also composes accents, as it keeps keys that way, and refuses in its own words.
def parse(value: Any) -> list[tuple[str, str]]:
    """Every shape a tag list arrives in, as (key, value) pairs in order. Empty rows are dropped."""
    if value is None or value == "":
        return []
    if isinstance(value, dict):
        if set(value) <= {"key", "value", "locked", "from"} and "key" in value:   # a single row
            value = [value]
        else:
            return [(NAMES.composed(str(k).strip()), "" if v is None else NAMES.composed(str(v).strip())) for k, v in value.items()
                    if str(k).strip() or str(v or "").strip()]
    if isinstance(value, str):
        value = re.split(r"[\n,]", value)   # commas never appear in a tag, so they part tags as lines do
    if not isinstance(value, (list, tuple)):
        raise PlanRefused({"tags": "send tags as rows of key and value, or one key=value per line"})
    out: list[tuple[str, str]] = []
    for item in value:
        if isinstance(item, dict):
            k = str(item.get("key") or "").strip()
            v = "" if item.get("value") is None else str(item.get("value")).strip()
        elif isinstance(item, str):
            k, _, v = item.partition("=")
            k, v = k.strip(), v.strip()
        else:
            raise PlanRefused({"tags": "give each tag as a key and a value, or text like env=dev"})
        if not k and not v:
            continue
        out.append((NAMES.composed(k), NAMES.composed(v)))
    return out


def hidden_tag(key: str) -> bool:
    """Tags the tool keeps among a bucket's other tags (TwGrant..., TwSizeLimitGB): never shown as rows. Tw and a capital
    letter: a person's Twitter or Two-year tag is theirs, and shown."""
    return TOOL_KEY_RE.match(key) is not None


def counted(text: str) -> str:
    """How long a key or value is as S3 counts it, saying why when that is more than a person would count."""
    n = NAMES.length(text)
    return str(n) + (" (S3 counts a rare letter as two)" if n != len(text) else "")


def pair_problem(key: Any, value: Any) -> str | None:
    """Why S3 would refuse one tag's key or value, in plain words, or None. Empty values are taken, empty keys not.
    The same rules as check() uses, for tags outside the bucket's own tag form (a file's tags, the stand-in AWS)."""
    if not isinstance(key, str) or not isinstance(value, str):
        return "a tag's key and value must be text"
    if not key:
        return "a tag key cannot be empty"
    if NAMES.length(key) > MAX_KEY:
        return f"{NAMES.visible(key)}: a key is at most {MAX_KEY} characters and this one has {counted(key)}"
    if key.lower().startswith("aws:"):
        return f"{key}: keys starting with aws: are kept by AWS; pick another key"
    if not KEY_RE.fullmatch(key):
        return (f"{NAMES.visible(key)}: a key may use letters, digits, spaces and + - = . _ : / @"
                + NAMES.not_taken(key, ONE))
    if NAMES.length(value) > MAX_VALUE:
        return f"{NAMES.visible(key)}: a value is at most {MAX_VALUE} characters and this one has {counted(value)}"
    if not VALUE_RE.fullmatch(value):
        return (f"{NAMES.visible(key)}: a value may use letters, digits, spaces and + - = . _ : / @"
                + NAMES.not_taken(value, ONE))
    return None


def object_tags_problem(pairs: list[tuple[Any, Any]]) -> str | None:
    """Why S3 would refuse a file's whole tag set, in plain words, or None: at most 10 tags, one per key, each a
    pair S3 takes (empty values are taken)."""
    if len(pairs) > MAX_OBJECT_TAGS:
        return (f"S3 allows at most {MAX_OBJECT_TAGS} tags on a file and this has {len(pairs)}: remove "
                f"{len(pairs) - MAX_OBJECT_TAGS} from it")
    seen: set[str] = set()
    for key, value in pairs:
        why = pair_problem(key, value)
        if why:
            return why
        if key in seen:
            return f"{NAMES.visible(key)}: the file has two tags with this key; keep one"
        seen.add(key)
    return None


def check_room(tags: dict[str, str], field: str = "tags", record: str = "") -> None:
    """PlanRefused when a bucket's whole tag set is over S3's limit (tags of AWS's own do not count).

    field: the form field the refusal belongs to. record: what the tool itself keeps as a tag here ("the grant")."""
    if len(tags) > MAX_TAGS:
        why = f" ({record} is kept in a tag)" if record else ""
        raise PlanRefused({field: f"S3 allows 50 tags on a bucket and this would make {len(tags)}{why}: remove "
                                  f"{len(tags) - MAX_TAGS} of the bucket's own tags first "
                                  "(tw-s3 change NAME --remove-tag KEY)"})


def check_room_to_manage(tags: dict[str, str]) -> None:
    """As check_room, for a bucket being chosen: its tags can only be changed in AWS until Tidewater manages it."""
    if (over := len(tags) - MAX_TAGS) > 0:
        raise PlanRefused({"tags": f"A bucket can have 50 tags. This one would have {len(tags)}. In AWS, remove {over} "
                                   f"tag{'' if over == 1 else 's'} you don't need, then choose the bucket again."})


def check_removable(key: str, settings: Settings) -> None:
    """Refuse to remove a tag that is not the person's to remove, with the reason, before the bucket is read."""
    if is_system(key.strip()):
        raise PlanRefused({"tags": f"{NAMES.visible(key)} cannot be removed: keys starting with aws: are kept by AWS; "
                                   "leave it out (it takes none of the 50 tags)"})
    if key != SIZE_LIMIT_TAG and (key.startswith("TwGrant") or key in tool_keys(settings)):
        raise PlanRefused({"tags": f"{key} is set by the tool or its settings and cannot be removed"})
    composed = NAMES.composed(key)
    if not KEY_RE.fullmatch(composed) or NAMES.length(composed) > MAX_KEY:      # S3 holds no such key
        raise PlanRefused({"tags": f"there is no tag {composed!r} to remove"})


def find_key(key: str, people: dict[str, str]) -> str | None:
    """The bucket's own spelling of a key a person typed: the same one, else the only one that differs just in spaces
    at its ends or in how an accent is written (a page or terminal shows those alike). None when there is none."""
    if key in people:
        return key

    def plain(text: str) -> str:
        return NAMES.composed(text.strip())
    near = [k for k in people if plain(k) == plain(key)]
    return near[0] if len(near) == 1 else None


def tool_keys(settings: Settings) -> set[str]:
    """Keys the tool or its settings write; people may not set them as their own tags."""
    return {*RESERVED_TAG_KEYS, TAG_PROJECT, *settings.extra_tags}


def check(pairs: list[tuple[str, str]], settings: Settings, *, skip: set[str] = frozenset(),
          now: dict[str, str] | None = None) -> dict[str, str]:
    """People's tags as a mapping, or PlanRefused({"tags": plain words}).

    skip: keys whose rows carry a value the form sets elsewhere (a locked Owner row); they are left out.
    now: the person's tags on the bucket. A row that says what is there already is kept exactly (spaces at the ends of
    a key or value too, which reading the rows takes off), whatever another tool put in it.
    """
    out: dict[str, str] = {}
    own = tool_keys(settings)
    there = {k.strip(): (k, v) for k, v in (now or {}).items()}
    for n, (k, v) in enumerate(pairs, 1):
        if k in skip:
            continue
        where = f"Tag {n}"
        real, value = there.get(k, (k, None))
        if value is not None and value.strip() == v and real not in out:
            out[real] = value
            continue
        if not k:
            raise PlanRefused({"tags": f"{where} has a value but no key: give it a key, like env"})
        if NAMES.length(k) > MAX_KEY:
            raise PlanRefused({"tags": f"{where}: a key is at most {MAX_KEY} characters and this one has {counted(k)}"})
        if k.lower().startswith("aws:"):
            raise PlanRefused({"tags": f"{k}: keys starting with aws: are kept by AWS; pick another key"})
        if not KEY_RE.fullmatch(k):
            raise PlanRefused({"tags": f"{NAMES.visible(k)}: a key may use letters, digits, spaces and + - = . _ : / @"
                                         + NAMES.not_taken(k, ONE)})
        if k == SIZE_LIMIT_TAG:
            raise PlanRefused({"tags": "set the size limit with Size limit (tw-s3 limit), not as a tag"})
        if k in own or (hidden_tag(k) and k not in (now or {})):
            field = FROM_FIELD.get(k)
            raise PlanRefused({"tags": f"{k} is set by the tool" + (f" from the {field.capitalize()} field" if field else "")
                               + "; pick another key"})
        if NAMES.length(v) > MAX_VALUE:
            raise PlanRefused({"tags": f"{k}: a value is at most {MAX_VALUE} characters and this one has {counted(v)}"})
        if not VALUE_RE.fullmatch(v):
            raise PlanRefused({"tags": f"{k}: a value may use letters, digits, spaces and + - = . _ : / @"
                                         + NAMES.not_taken(v, ONE)})
        if real in out:
            raise PlanRefused({"tags": f"{k} is there twice; keep one"})
        out[real] = v
    return out


def check_possible(pairs: list[tuple[str, str]]) -> None:
    """Refuse tags S3 could hold on no bucket, before the bucket's own are read. The rest of check() waits for those: a
    row that says what is there already is kept, whatever another tool put in it."""
    seen: set[str] = set()
    for n, (k, v) in enumerate(pairs, 1):
        if k in FROM_FIELD:
            continue
        if not k:
            raise PlanRefused({"tags": f"Tag {n} has a value but no key: give it a key, like env"})
        if NAMES.length(k) > MAX_KEY:
            raise PlanRefused({"tags": f"Tag {n}: a key is at most {MAX_KEY} characters and this one has {counted(k)}"})
        if k.lower().startswith("aws:"):
            raise PlanRefused({"tags": f"{k}: keys starting with aws: are kept by AWS; pick another key"})
        if not _text_at_all(k):
            raise PlanRefused({"tags": f"{NAMES.visible(k)}: a key may use letters, digits, spaces and + - = . _ : / @"
                                         + NAMES.not_taken(k, ONE)})
        if NAMES.length(v) > MAX_VALUE:
            raise PlanRefused({"tags": f"{k}: a value is at most {MAX_VALUE} characters and this one has {counted(v)}"})
        if not _text_at_all(v):
            raise PlanRefused({"tags": f"{k}: a value may use letters, digits, spaces and + - = . _ : / @"
                                         + NAMES.not_taken(v, ONE)})
        if k in seen:
            raise PlanRefused({"tags": f"{k} is there twice; keep one"})
        seen.add(k)


def _text_at_all(text: str) -> bool:
    """No control characters and no half letters (surrogates), which no tag can hold."""
    return not any(ord(c) < 32 or ord(c) == 127 or 0xD800 <= ord(c) <= 0xDFFF for c in text)


def rules(settings: Settings, *, strict: bool = True) -> RULES.TagRules:
    """The tag rules in force: the shared rules file every Tidewater tool reads (toolkit tags), else this
    tool's own required_tags and tag_suggestions. A broken file is refused (PlanRefused on tags); with
    strict=False (drawing a form) the tool's own settings are used instead, and the plan refuses."""
    try:
        return RULES.load_rules(settings.tag_rules_file or None, fallback_required=settings.required_tags,
                                fallback_suggested=settings.tag_suggestions)
    except RULES.TagRulesError as e:
        if not strict:
            return RULES.fallback_rules(settings.required_tags, settings.tag_suggestions)
        raise PlanRefused({"tags": str(e)}) from None


def listed(settings: Settings) -> RULES.TagRules | None:
    """The one list of tags, None on a computer with none (then S3's own required_tags count). A broken file is refused."""
    found = rules(settings)
    return found if found.source == "file" else None


def filled(settings: Settings, found: RULES.TagRules | None = None) -> set[str]:
    """Tags S3 fills in itself, beside Owner, Project and Environment. Description and Purpose have fields of their own: they are
    looked at where the list has them."""
    ruled = {k for k in ("Description", "Purpose") if found is not None and found.get(k) is not None}
    return tool_keys(settings) - set(RULES.BUILT_IN) - ruled


def list_check(settings: Settings, found: RULES.TagRules, pairs: list[tuple[str, str]], fields: dict[str, str],
               was: dict[str, str] | None = None, *, personal: bool = False) -> tuple[dict[str, str], str]:
    """The toolkit's check, the same for every tool, form and command: ({field: sentences}, what a change is offered).

    pairs: the person's own tags; fields: what the form's own fields set (Owner, Project, Environment and so on). was: a change: the
    tags the bucket has now. personal: a personal bucket has no Project tag, so none is asked for."""
    own = tool_keys(settings)
    skip = filled(settings, found) | ({TAG_PROJECT} if personal else set())
    rows = [{"key": k, "value": v} for k, v in fields.items() if k in FIELD_OF and k not in skip and v]
    rows += [{"key": k, "value": v} for k, v in pairs if k not in own and k not in FROM_FIELD]
    said = RULES.check_tags(found, rows, was, skip=skip)
    out: dict[str, str] = {}
    for key, words in said.problems.items():
        field = FIELD_OF.get(key, "tags")
        out[field] = f"{out[field]} {words}" if field in out else words
    return out, said.offer_words


def where(settings: Settings, found: RULES.TagRules | None = None) -> str:
    """Where a person changes the rules, in words."""
    r = found or rules(settings, strict=False)
    return "tag rules: Settings > Tags in the console" if r.source == "file" else "setting required_tags"


def required_keys(settings: Settings) -> list[str]:
    """The tags every new bucket must have, from the rules in force."""
    return rules(settings).required


def missing_required(people: dict[str, str], settings: Settings) -> list[str]:
    """Required keys with no value. Keys the tool writes itself always have one."""
    return rules(settings).missing(people, skip=tool_keys(settings))


def missing_tool_tags(final: dict[str, str], settings: Settings, *,
                      had: dict[str, str] | None = None) -> dict[str, str]:
    """Required keys the tool writes itself (from a field: Description, Purpose, Project) that the bucket would
    end without, as {field: plain words}. final: the bucket's whole tag set afterwards. had: its tags now (a
    change): only a key that loses its value is named, so a bucket made before the rule can still be changed."""
    found = rules(settings)
    own = tool_keys(settings)
    out: dict[str, str] = {}
    for k in found.required:
        if k not in own or k in ALWAYS or str(final.get(k) or "").strip():
            continue
        if k == TAG_PROJECT and final.get(TAG_SCOPE) == "personal":      # it has no project, as list_check says
            continue
        if had is not None and not str(had.get(k) or "").strip():
            continue
        words = (f"{k} is a required tag ({where(settings, found)}): keep a value" if had is not None
                 else RULES.missing_words([k]) + f" ({where(settings, found)})")
        field = FIELD_OF.get(k, "tags")
        out[field] = f"{out[field]}; {words}" if field in out else words
    return out


def drawn_rows(value: Any) -> Any:
    """Rows sent back as a form drew them, less the ones that set nothing: a row filled from a field (Owner,
    shown from the Owner field) and a locked row left empty (the Change form's rows when the bucket's tags could
    not be read start empty: empty there means keep). Text and mappings are returned as they are."""
    if isinstance(value, dict) and "key" in value and set(value) <= {"key", "value", "locked", "from", "choices"}:
        value = [value]
    if not isinstance(value, list):
        return value
    return [r for r in value if not (isinstance(r, dict) and
                                     ("from" in r or (r.get("locked") and not str(r.get("value") or "").strip())))]


def required_words(missing: list[str], settings: Settings | None = None) -> str:
    """The message for missing required tags, with where the rule is set."""
    return RULES.missing_words(missing) + f" ({where(settings) if settings is not None else 'setting required_tags'})"


def value_problems(final: dict[str, str], settings: Settings) -> dict[str, str]:
    """Values the rules do not allow, on the bucket's whole tag set (the tool's and the person's). A key the
    form fills from a field (Environment, Owner, ...) is named by that field; others by tags."""
    found = rules(settings)
    out: dict[str, str] = {}
    for rule, value in found.not_allowed(final):
        field = FROM_FIELD.get(rule.key, "tags")
        words = f"{rule.key} may be {RULES.choices_words(rule.values)}, not {value} ({where(settings, found)})"
        out[field] = f"{out[field]}; {words}" if field in out else words
    return out


def quick_keys(settings: Settings) -> list[str]:
    """The tags a form offers as suggestions. A broken rules file does not stop the form."""
    return rules(settings, strict=False).suggested


def tag_field(settings: Settings, *, key: str = "tags", label: str = "Tags",
              rows: list[dict[str, Any]] | None = None, help: str | None = None,
              current: dict[str, str] | None = None, from_list: bool = True) -> dict[str, Any]:
    """The tag rows a form draws: a "list" field with pairs: true (contract section 4, "Key and value rows").

    rows start the list: the required keys (locked; Owner follows the Owner field), then any given rows
    (a bucket's own tags on the Change form). A console without rows shows a box, one key=value per line.
    current: the bucket's tags now (Change form), so a locked row starts with the value it has. A row with
    "from" shows that field's value while the field has one, else its own.
    from_list: the console draws the field from its one list of tags (contract, "Tags from the one list"); an older one, or a
    computer without a list, draws the rows. current then says it is a change. False where the bucket's tags are not known.
    """
    given = {r["key"]: r.get("value", "") for r in (rows or [])}
    start: list[dict[str, Any]] = []
    found = rules(settings, strict=False)
    for k in found.required:
        row: dict[str, Any] = {"key": k, "value": given.get(k, (current or {}).get(k, "")), "locked": True}
        rule = found.get(k)
        if rule is not None and rule.values:
            row["choices"] = list(rule.values)
        if k in FROM_FIELD:
            row["from"] = FROM_FIELD[k]
        elif k in tool_keys(settings):
            continue   # written by the tool from its own settings; nothing to fill in
        start.append(row)
    have = {r["key"] for r in start}
    start += [r for r in (rows or []) if r["key"] not in have]
    # Today's console draws a "list" as one text box: it gets the same rows as text, one key=value per line
    # (a row whose value comes from another field is left out there; that field sets it).
    text = "\n".join(f"{r['key']}={r['value']}" for r in start if "from" not in r)
    hint = help or HINT
    return {"key": key, "label": label, "kind": "list", "default": text, "help": hint + " " + BOX_HELP,
            "pairs": True, "rows": start, "hint": hint, "quick_keys": quick_keys(settings), "add_label": "Add a tag",
            "key_label": "Key", "value_label": "Value",
            **({"source": "tags", "skip": sorted(filled(settings, found)),
                **({"was": {k: v for k, v in current.items() if not is_system(k) and not hidden_tag(k)}} if current is not None else {})}
               if from_list else {})}
