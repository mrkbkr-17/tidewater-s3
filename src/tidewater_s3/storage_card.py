"""The Storage card: where a bucket's objects are kept and for how long.

A pop-up card from the bucket page (links, like Access): the storage class moves per scope (whole bucket or a
folder), how long old versions are kept, when unfinished multipart uploads are cleared, the saving each move
could bring and its catches. Change storage opens the form; its plan is an ordinary change plan.
"""

from __future__ import annotations

import dataclasses
import math
from typing import Any

from tidewater_toolkit import pages as P

from . import lifecycle as LIFECYCLE
from . import mark as MARK
from . import page_words as PW
from . import rule_conflicts as RULE_CONFLICTS
from . import transitions as T
from .overview import size_text
from .recipe import (TAG_EMPTYING, PlanRefused, build_plan, emptying, parse_folder, request_from_tags,
                     storage_notes)
from .settings import Settings

KEEP = "keep"
WHOLE = "/"           # the Where box's value for the whole bucket (shown as "Whole bucket", never empty)
CUSTOM = "custom"
CUSTOM_RE = "^$|^[A-Z_]+:[0-9]{1,5}(\\+[A-Z_]+:[0-9]{1,5}){0,4}$"


def choices(s: Settings, *, keep: bool) -> list[dict[str, str]]:
    """Storage choices: Intelligent-Tiering, the settings' presets, Standard only, custom steps."""
    out = [{"value": KEEP, "label": "Leave as it is"}] if keep else []
    out.append({"value": "smart", "label": "Intelligent-Tiering"})
    seen = {"Intelligent-Tiering"}
    for name, value in s.transition_presets.items():
        if name == "smart":
            continue
        try:
            steps = T.parse_chain(value)
        except ValueError:
            continue
        label = short_label(steps)
        if label in seen:
            label = f"{label} ({name})"
        seen.add(label)
        out.append({"value": name, "label": label})
    out.append({"value": "standard", "label": "Standard only (no moves)"})
    out.append({"value": CUSTOM, "label": "Custom steps"})
    return out


def short_label(steps: list[tuple[str, int]]) -> str:
    """A choice label short enough for the box on a phone: 'Standard-IA after 30 days', 'Standard-IA at 30, then Glacier
    Flexible at 180 days'."""
    if len(steps) == 1:
        t, d = steps[0]
        return f"{T.LABELS[t]} after {d} days" if d else T.LABELS[t]
    return ", then ".join(f"{T.LABELS[t]} at {d}" for t, d in steps) + " days"


def scope_value(choice: str, custom: str) -> str | None:
    """What one scope becomes: None leaves the moves as they are; "standard" removes them."""
    if choice in ("", KEEP):
        return None
    if choice == CUSTOM:
        if not custom:
            raise PlanRefused({"custom": "type the steps, like STANDARD_IA:30+GLACIER:180"})
        return custom.replace(" ", "")
    return choice


def new_bucket_moves(choice: str | None, custom: str, s: Settings) -> tuple[str, ...]:
    """A new bucket's moves: the form's or command's choice, else the settings' default_storage."""
    value = s.default_storage if choice in (None, "") else (scope_value(choice, custom) or s.default_storage)
    return () if value in T.NONE_WORDS else (value,)


def form_fields(s: Settings, folders: list[str]) -> list[dict[str, Any]]:
    """The fields of the storage form: where, which class, custom steps and how long old versions stay."""
    folder = P.field("folder", "Where", "choice", required=True, default=WHOLE,
                     choices=[{"value": WHOLE, "label": "Whole bucket"}, *({"value": f, "label": f + "/"} for f in folders)],
                     allow_other=True, help="The whole bucket, or one folder (its own moves replace the bucket's there)"
                     # With no folder to pick the longer line about typing one does not fit on two lines.
                     if folders else "Or type a folder; its moves replace the bucket's.")
    return [
        folder,
        P.field("storage", "Storage class", "choice", choices=choices(s, keep=True), required=True, default=KEEP),
        P.field("custom", "Custom steps", pattern=CUSTOM_RE,
                help="For Custom steps: CLASS:DAYS joined by +, like STANDARD_IA:30+GLACIER:180. Classes: "
                     + ", ".join(T.TIERS)),
        P.field("old_version_days", "Keep earlier versions for (days)", pattern="^[0-9]{0,4}$",
                help=f"Empty keeps it as it is; 0 goes back to the settings' default ({s.old_version_days} days). "
                     "Versioning stays on"),
        P.field("upload_days", "Clear unfinished uploads after (days)", pattern="^[0-9]{0,4}$",
                help=f"Empty keeps it as it is; 0 goes back to the settings' default ({s.unfinished_upload_days} days)"),
    ]


def reading_numbers(reading: Any) -> dict[str, Any] | None:
    """The reading's parts the card uses, each only when it can be read (a hand-edited or half-written stats file must
    not stop the card): a size or count that is not a finite number of 0 or more is unknown, never a saving."""
    if not isinstance(reading, dict):
        return None
    out: dict[str, Any] = {}
    gb = reading.get("standard_gb")
    if not isinstance(gb, bool) and isinstance(gb, (int, float)) and math.isfinite(gb) and gb >= 0:
        out["standard_gb"] = float(gb)
    n = reading.get("objects")
    if not isinstance(n, bool) and isinstance(n, (int, float)) and math.isfinite(n) and n >= 0 and n == int(n):
        out["objects"] = int(n)
    for key in ("standard_day", "region"):
        if isinstance(reading.get(key), str) and reading[key]:
            out[key] = reading[key]
    return out


def readable(req: Any) -> tuple[Any, list[str]]:
    """The request with only the moves and folders its tags still spell out, and what was left out (tags changed by
    hand): the card shows the rest instead of failing."""
    moves, folders, bad = [], [], []
    for spec in req.transitions:
        try:
            T.split(spec)
            moves.append(spec)
        except ValueError:
            bad.append(spec)
    for f in req.folders:
        try:
            parse_folder(f)
            folders.append(f)
        except ValueError:
            bad.append(f)
    return dataclasses.replace(req, transitions=tuple(moves), folders=tuple(folders)), bad


def describe_tag(value: str) -> str:
    """The bucket page's Storage class: each move described, one changed by hand shown as it is."""
    out = []
    for spec in value.split():
        try:
            out.append(T.describe_spec(spec))
        except ValueError:
            out.append(f"{spec} (changed by hand)")
    return "; ".join(out)


def rule_facts(s: Settings, found: dict[str, Any], req: Any, name: str) -> list[dict[str, Any]]:
    """The lifecycle rules S3 has for the bucket now, each in words, and what differs from the recipe."""
    lifecycle = found.get("lifecycle")
    if not isinstance(lifecycle, dict):
        return []
    try:
        plan = build_plan(req, MARK.as_it_is(s, found.get("tags") or {}), "", name=name)
        since = (found.get("tags") or {}).get(TAG_EMPTYING)
        want = (emptying(plan, since) if since else plan).expected["lifecycle"]
    except PlanRefused:      # tags or settings no recipe can be made from: the rules alone
        want = None
    rows = LIFECYCLE.compared(want if want is not None else lifecycle, lifecycle)
    out = [P.fact("Rule", f"{ident}: {words}" + (f" [{PW.as_set_up(off)}]" if off else "")) for ident, words, off in rows]
    if not LIFECYCLE.rules_in(lifecycle):
        out.insert(0, P.fact("Rule", "none on the bucket now: nothing expires or moves"))
    out += [P.fact("Conflict", line) for line in RULE_CONFLICTS.conflicts(LIFECYCLE.rules_in(lifecycle).items())]
    if found.get("small_files_move"):
        out.append(P.fact("Small files", f"files under {T.SMALL_KB} KB move too (set by hand)"))
    return out


def card_theirs(found: dict[str, Any], region: str, reading: dict[str, Any] | None) -> dict[str, Any]:
    """The card of a bucket Tidewater did not make (at View): the rules S3 has for it, and nothing of a recipe."""
    numbers = reading_numbers(reading) or {}
    facts: list[dict[str, Any]] = [P.fact("Region", region)]
    if numbers.get("standard_gb") is not None:
        facts.append(P.fact("In Standard now", size_text(numbers["standard_gb"]), details=f"CloudWatch, {numbers.get('standard_day', 'last reading')}"))
    lifecycle = found.get("lifecycle")
    lifecycle = lifecycle if isinstance(lifecycle, dict) else {}
    rules = LIFECYCLE.rules_in(lifecycle)
    facts += [P.fact("Rule", f"{ident}: {words}") for ident, words, _ in LIFECYCLE.compared(lifecycle, lifecycle)]
    if not rules:
        facts.append(P.fact("Rule", "none on the bucket now: nothing expires or moves"))
    facts += [P.fact("Conflict", line) for line in RULE_CONFLICTS.conflicts(rules.items())]
    return {"facts": facts, "status": "Has rules" if rules else "No rules", "smart": True, "folders": []}


LINE = ("Moves to Standard-IA or Glacier (reading costs more or needs a restore), and keeping earlier versions for fewer days, "
        "need the bucket name typed back; Intelligent-Tiering does not. Each plan shows the saving and the catches.")


def card(s: Settings, found: dict[str, Any], name: str, region: str, reading: dict[str, Any] | None,
         label: str = "") -> dict[str, Any]:
    """The bucket page's storage card: today's moves, what they cost or save, and the form to change them."""
    tags = found.get("tags") or {}
    req = request_from_tags(tags, region)
    if req is None:
        raise PlanRefused({"bucket": "its tags no longer say what it was made from; adopt it again to repair them"})
    req, bad = readable(req)
    # Priced at the bucket's region (where the card found it), with or without numbers.
    reading = {**(reading_numbers(reading) or {}), "region": region}
    facts: list[dict[str, Any]] = [P.fact("Region", region)] + ([P.fact("Account", label)] if label else [])
    if not req.transitions:
        facts.append(P.fact("Storage class", "Standard only", details="no lifecycle moves; every object stays in "
                                                                     "S3 Standard"))
    for spec in req.transitions:
        facts.append(P.fact("Storage class", T.describe_spec(spec), details=spec))
    if bad:
        facts.append(P.fact("Changed by hand", ", ".join(bad),
                            details="tags this tool cannot read (moves or folders edited outside it); Change storage "
                                    "or a repair writes them again"))
    own_o = req.old_version_days if req.old_version_days > 0 else 0
    own_u = req.upload_days if req.upload_days > 0 else 0
    if own_o != req.old_version_days or own_u != req.upload_days:
        req = dataclasses.replace(req, old_version_days=own_o, upload_days=own_u)
    o = own_o or s.old_version_days
    u = own_u or s.unfinished_upload_days
    facts.append(P.fact("Earlier versions kept", f"{o} days",
                        details=("this bucket's own" if own_o else "the settings' default") +
                                "; versioning is always on, so replaced and deleted objects are kept this long"))
    facts.append(P.fact("Unfinished uploads cleared after", f"{u} days",
                        details=("this bucket's own" if own_u else "the settings' default") +
                                "; parts of multipart uploads never finished are billed until cleared"))
    if reading and reading.get("standard_gb") is not None:
        facts.append(P.fact("In Standard now", size_text(reading['standard_gb']),
                            details=f"CloudWatch, {reading.get('standard_day', 'last reading')}"))
    for rule in T.rules(req.transitions):
        facts.append(P.fact("Saving", T.saving_sentence(rule, reading), details=T.savings(rule, reading)))
    for line in storage_notes(req, s):
        facts.append(P.fact("Catch", line))
    facts += rule_facts(s, found, req, name)
    lifecycle = found.get("lifecycle")
    lifecycle = lifecycle if isinstance(lifecycle, dict) else {}
    ours = {r["ID"] for r in T.rules(req.transitions)}
    other = [str(k) for k, v in lifecycle.items() if isinstance(v, dict) and v.get("transitions") and k not in ours]
    if other:
        facts.append(P.fact("Other moves", ", ".join(other),
                            details="lifecycle moves not made by this tool; the next change or repair replaces them"))
    whole = next((sp for sp in req.transitions if not T.split(sp)[0]), None)
    status = ("Intelligent-Tiering" if whole and T.split(whole)[1][-1][0] == "INTELLIGENT_TIERING" else
              T.LABELS[T.split(whole)[1][-1][0]] if whole else "Standard")
    return {"facts": facts, "status": status, "smart": bool(whole) and status == "Intelligent-Tiering",
            "folders": [parse_folder(f)[0] for f in req.folders]}


__all__ = ["CUSTOM", "KEEP", "LINE", "WHOLE", "short_label", "card", "describe_tag", "readable", "reading_numbers", "choices", "form_fields", "new_bucket_moves", "scope_value"]
