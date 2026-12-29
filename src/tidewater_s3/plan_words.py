"""Every plan in plain words, with the exact AWS calls under Details.

A plan is shown in two parts. First what it does, one plain line per call, for the person deciding: no API names,
no JSON, no AWS constants. Then **Details**: the exact calls in order, each with its service, its API operation, the
reason recorded in the plan and its parameters as the plan file holds them (a policy shown as the JSON it is). The plan
file itself is not changed: a call's recorded reason (purpose) stays as it was, so checksums of plans already saved
still hold; the plain line is worked out from it here when the plan is shown.

Used by every place a plan is printed or sent: tw-s3's plan text, the check's repair plans, setup's plan and the
console's /v1/plan answer.

The console's answer for six plans (new bucket, access point, give access, change settings, delete, empty) has plain
words only in view (see console_view). The exact calls, and any tw-s3
command a note names, are sent as its technical details, for the console to fold.
"""

from __future__ import annotations

import json
import re
from typing import Any

from tidewater_toolkit.plan import JSON_TEXT_PARAMETERS
from tidewater_toolkit.plan_words import DETAILS_HEAD, NONE_LINE, Rule, STEPS_HEAD, STORAGE_WORDS, field_of, rule, storage_line

from . import shown as NAMES

# Under a tag write to an existing bucket: apply adds the tags AWS keeps there itself (systemtags.py), which no plan can
# name, since AWS adds and drops them on its own.
SYSTEM_TAGS_LINE = "tags AWS itself keeps on the bucket (names starting aws:), if any, are sent back with these, unchanged"

# The plans whose console answer keeps plain words only in view; the others are sent as before.
PLAIN_IN_VIEW = frozenset({"create", "access-point", "grant", "change", "delete", "empty", "stop-managing"})
# The button on an access point's page that gives access through it (web.py's GIVE_TITLE; a test holds the two are
# the same words), and the link on the bucket's page that lists its points.
GIVE_ACCESS = "Give access"
POINTS_LINK = "Access points"
COMMANDS_HEAD = "From the command line:"

# (service, operation, the recorded reason it fits or None for any, the plain line). The first that fits is used; a
# call no rule fits is shown with its recorded reason, which most already are in plain words.
RULES: tuple[Rule, ...] = (
    rule("s3", "PutBucketTagging", r"^Set the tags \(ManagedBy marks it as managed by this tool\)$",
         "Label the bucket with its tags (owner, purpose and the rest), marking it as managed by this tool"),
    rule("s3", "PutBucketTagging", r"^Remove Tidewater's own tags$", "Remove Tidewater's own tags from the bucket"),
    rule("s3", "PutBucketTagging", r"^Record intended grant$", "Write the new access into the bucket's tags, as the record"),
    rule("s3", "PutBucketTagging", r"^Remove grant record$", "Take the access out of the bucket's tags, the record"),
    rule("s3", "PutBucketTagging", r"^Record (.+?)(?: in the bucket's tags)?$", r"Write \1 into the bucket's tags, as the record"),
    rule("s3", "PutBucketOwnershipControls", None,
         "Switch off per-object sharing (ACLs), so the bucket's own account owns every object"),
    rule("s3", "PutBucketEncryption", r"^(?!.*(?:S3-managed|AES256)).*KMS", "Encrypt new objects by default with this account's own key for the region (KMS)"),
    rule("s3", "PutBucketEncryption", r"S3-managed|AES256", "Encrypt new objects by default with keys S3 manages"),
    rule("s3", "PutBucketVersioning", r"^Switch versioning on$",
         "Keep earlier versions of objects that are replaced or deleted (versioning on)"),
    rule("s3", "PutBucketPolicy", r"^Enforce TLS and the managed object grants$",
         "Rewrite the bucket's access rules: encrypted connections only, plus the access given with this tool"),
    rule("s3", "PutBucketPolicy", r"^Require secure transport$", "Rewrite the bucket's access rules: encrypted connections only"),
    rule("s3", "PutBucketPolicy", r"^Refuse connections without TLS (.+)$",
         r"Rewrite the bucket's access rules: refuse connections not encrypted with TLS \1"),
    rule("s3", "PutBucketPolicy", r"^Refuse requests not only from (.+)$",
         r"Rewrite the bucket's access rules: refuse every request that does not come through \1"),
    rule("s3", "PutBucketPolicy", r"^(.*) out of the policy$", r"\1 out of the bucket's access rules"),
    rule("s3", "PutBucketLifecycleConfiguration", r"^(Objects (?:expire|are kept) .*)$",
         lambda m: "Set when S3 removes or moves objects: " + m.group(1)[0].lower() + m.group(1)[1:]),
    rule("s3", "PutBucketIntelligentTieringConfiguration", r"^Archive (the bucket|folder \S+): (.+)$",
         r"Move objects in \1 that no one reads to cheaper archive tiers: \2"),
    rule("s3", "PutBucketInventoryConfiguration", r"^An? (daily|weekly) inventory report \((.+)\) to (.+)$",
         r"Have S3 write a \1 list of the bucket's objects (\2) to \3"),
    rule("s3", "PutBucketNotificationConfiguration", None,
         "Send a message when objects change, keeping the messages already set up"),
    rule("s3", "PutBucketReplication", r"^copy new objects to (\S+) \(([A-Z_]+)\)$", storage_line),
    rule("s3control", "PutAccessPointPolicy", r"^Limit it to its folder and mode, TLS only$",
         "Limit the access point to its folder and its mode, encrypted connections only"),
    rule("kms", "CreateGrant", r"^Allow use of the bucket key$", "Let them use the bucket's encryption key (KMS)"),
)


def step(call: Any) -> str:
    """One call in plain words: a rule's line, else the reason the plan recorded, starting with a capital."""
    service, operation = field_of(call, "service") or "s3", field_of(call, "operation") or ""
    purpose = str(field_of(call, "purpose") or "").strip()
    for svc, op, pattern, words in RULES:
        if svc != service or op != operation:
            continue
        m = pattern.search(purpose) if pattern is not None else re.match(r"", purpose)
        if m:
            purpose = words(m)
            break
    for name, plain in STORAGE_WORDS.items():
        purpose = re.sub(rf"(?<![A-Za-z_]){name}(?![A-Za-z_])", plain, purpose)
    if not purpose:
        return "A change with no reason recorded (see Details)"
    return purpose[0].upper() + purpose[1:]


def parameters(call: Any) -> dict[str, Any]:
    """The call's parameters as the plan file holds them, a policy shown as the JSON it is."""
    params = dict(field_of(call, "parameters") or {})
    for key in JSON_TEXT_PARAMETERS:
        if isinstance(params.get(key), str):
            try:
                params[key] = json.loads(params[key])
            except json.JSONDecodeError:
                pass
    return params


def steps(calls: Any, indent: str = "  ") -> list[str]:
    """The calls of a plan as a list of steps, one line each."""
    return [f"{indent}- {step(c)}" for c in calls]


def details(calls: Any, indent: str = "  ") -> list[str]:
    """Each call numbered: "1. Operation: the recorded reason", then its service (and region, when the call has its
    own) and its parameters exactly."""
    lines: list[str] = []
    pad = indent + "   "
    calls = list(calls)
    new = any(field_of(c, "operation") == "CreateBucket" for c in calls)    # a new bucket has no tags of AWS's own
    for i, c in enumerate(calls, 1):
        lines.append(f"{indent}{i}. {field_of(c, 'operation')}: {field_of(c, 'purpose')}")
        where = f"service {field_of(c, 'service') or 's3'}"
        if field_of(c, "region"):
            where += f", region {field_of(c, 'region')}"
        lines.append(f"{pad}{where}; parameters: {NAMES.json_text(parameters(c))}")
        if field_of(c, "operation") == "PutBucketTagging" and not new:
            lines.append(f"{pad}{SYSTEM_TAGS_LINE}")
    return lines


def plan_lines(calls: Any, notes: Any = (), note_prefix: str = "Note: ") -> list[str]:
    """A plan's body: what it does in plain words, its notes, then Details. No calls: one line saying so (then the
    notes, which say why)."""
    calls = list(calls)
    notes = [f"{note_prefix}{n}" for n in notes]
    if not calls:
        return [NONE_LINE, *notes]
    return [STEPS_HEAD, *steps(calls), *notes, "", DETAILS_HEAD, *details(calls)]


_COMMAND_ASIDE = re.compile(r"\s*\((tw-s3 [^()]*)\)")
_POINT_GRANT = re.compile(r"^tw-s3 grant \S+ WHO MODE --access-point (\S+)$")
_SENTENCES = re.compile(r"(?<=[.!?])\s+(?=[A-Z])")


def where_to_give_access(point: str) -> str:
    """Where in the console access through a point is given: the plain words that stand in view for the command."""
    return f"To give it, open {POINTS_LINK} on the bucket's page, pick {point}, then choose {GIVE_ACCESS}."


def plain_note(note: str) -> tuple[str, list[str]]:
    """A note as it stands in view, and the tw-s3 commands taken out of it (they go under the technical details).
    A command in brackets is taken out of its sentence; a sentence that names a command any other way moves whole.
    The command that gives access through a point leaves a sentence saying where in the console that is done."""
    if "tw-s3 " not in note:
        return note, []
    commands: list[str] = []
    places: list[str] = []

    def aside(m: re.Match[str]) -> str:
        commands.append(m.group(1))
        if point := _POINT_GRANT.match(m.group(1)):
            places.append(where_to_give_access(point.group(1)))
        return ""
    kept = []
    for sentence in _SENTENCES.split(_COMMAND_ASIDE.sub(aside, note)):
        if "tw-s3 " in sentence:
            commands.append(sentence)
        else:
            kept.append(sentence)
    return " ".join([*kept, *places]).strip(), commands


def console_view(action: str, calls: Any, notes: Any = (), indent: str = "  ") -> dict[str, list[str]]:
    """What the console's plan answer says: summary (the one box in view), notes (in view, under it) and details (the
    technical details, folded). For the plans of PLAIN_IN_VIEW the summary is the plain steps alone, every note stays
    in view without the commands it named (costs, deletes and what cannot be undone are notes, so they stay), and
    details holds the exact calls and then those commands. Any other plan is sent as before: steps, then Details, in
    the one box. The plan itself, its file and --json are not changed: this is worked out when the plan is shown."""
    calls, notes = list(calls), [str(n) for n in notes]
    if action not in PLAIN_IN_VIEW:
        return {"summary": plan_lines(calls), "notes": notes, "details": details(calls, indent)}
    in_view, commands = [], []
    for note in notes:
        words, found = plain_note(note)
        commands += [c for c in found if c not in commands]
        if words:
            in_view.append(words)
    technical = details(calls, indent)
    if commands:
        technical += [COMMANDS_HEAD, *[f"{indent}{c}" for c in commands]]
    return {"summary": [STEPS_HEAD, *steps(calls, indent)] if calls else [NONE_LINE], "notes": in_view,
            "details": technical}


_HEAD = re.compile(r"^(\s*)Details, the exact AWS calls in order(?: \(\d+ calls?\))?:$")


def brief(text: str) -> str:
    """The text without its Details blocks, each replaced by one line saying how to see them: what a person reads in
    the terminal unless they ask for --details, as the calls with their policies are long.
    A block is its head and every line under it that is indented deeper."""
    out: list[str] = []
    lines = text.split("\n")
    i = 0
    while i < len(lines):
        head = _HEAD.match(lines[i])
        if not head:
            out.append(lines[i])
            i += 1
            continue
        pad, i, calls = head.group(1), i + 1, 0
        while i < len(lines) and lines[i].startswith(pad + " "):
            calls += bool(re.match(r"\s*\d+\. ", lines[i]))
            i += 1
        out.append(f"{pad}To see the exact AWS {'call' if calls == 1 else f'calls ({calls})'}, add --details.")
    return "\n".join(out)
