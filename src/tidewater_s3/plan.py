"""A plan: the exact, ordered AWS calls for one bucket, and what it must look like afterwards.

The same plan is what the preview shows, what a plan file holds, and what apply
makes, so a preview is never a guess. A plan file carries a checksum: apply
refuses a file that was changed by hand after it was made, so the file that was
reviewed is exactly the file that is applied.

Sealing, checksums, plan files and the account placeholder are the kit's (tidewater_toolkit.plan);
the fields of a bucket plan are this tool's own.

The account ID may be unknown when a plan is made (no AWS access, or made for
someone else to review). Then the plan holds ACCOUNT_PLACEHOLDER, and apply
fills in the account it runs in, the one change apply ever makes to a plan.
"""

from __future__ import annotations

import errno
import json
import os
import re
import secrets
import stat
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field, fields, is_dataclass, replace
from pathlib import Path
from typing import Any

from tidewater_toolkit import plan as kit
from tidewater_toolkit.plan import ACCOUNT_PLACEHOLDER, PlanError

from . import sealed as SEALED
from .keep import NO_ROOM
from .openness import statement_meaning
from .refusals import plain
from .sealed import ACTIONS

__all__ = ["ACCOUNT_PLACEHOLDER", "ACTIONS", "Call", "MadeOtherwise", "Plan", "PlanError", "check_again", "meaning", "same"]

PLAN_KIND = "tidewater-s3/plan"
# Plan files made before the rename (0.4 and earlier) say this; they are still read.
LEGACY_PLAN_KIND = "tidewater-buckets/plan"
PLAN_VERSION = 1
UNDO_KIND = "tidewater-s3/undo"      # undo.KIND: an undo file given for a plan file is said to be one


@dataclass(frozen=True)
class Call(kit.Call):
    """One AWS API call (the kit's Call); a call with no service named is an S3 call."""

    service: str = "s3"

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Call":
        """One call read from a plan file or a request, or PlanError in words a person can use."""
        # The kit's message ends in Python's own words ("string indices must be integers"); the person reading it
        # on the console or the command line gets what a call needs instead.
        if not isinstance(d, Mapping) or not isinstance(d.get("operation"), str) or not isinstance(d.get("parameters"), Mapping):
            raise PlanError("a call in the plan is malformed (each call needs an operation and its parameters)")
        return super().from_dict(d)


@dataclass(frozen=True)
class Plan:
    """One reviewed change to one bucket: the exact AWS calls in order, the settings expected after them and, for a bucket
    that is there, the settings the plan was made on. Its checksum covers all of it, so what is applied is what was read."""

    bucket: str
    region: str
    account_id: str
    request: dict[str, Any]
    calls: tuple[Call, ...]
    expected: dict[str, Any]
    notes: tuple[str, ...] = ()
    created_by: str = field(default="tidewater-s3")
    action: str = "create"
    # For a plan on an existing bucket: its settings when the plan was made. Apply refuses if they
    # have changed since, so the calls reviewed are the calls that make sense.
    before: dict[str, Any] | None = None
    # The plan file's kind: PLAN_KIND, or LEGACY_PLAN_KIND for a file made before the rename (the
    # kind is part of the checksum, so an old file keeps its own).
    kind: str = PLAN_KIND

    @property
    def account_known(self) -> bool:
        """False for a plan made offline, whose account number is a placeholder until apply fills it in."""
        return self.account_id != ACCOUNT_PLACEHOLDER

    def body(self) -> dict[str, Any]:
        """What the checksum covers: every field, as the plan file keeps it."""
        body = {
            "kind": self.kind, "version": PLAN_VERSION, "created_by": self.created_by,
            "bucket": self.bucket, "region": self.region, "account_id": self.account_id,
            "request": self.request, "calls": [c.to_dict() for c in self.calls],
            "expected": self.expected, "notes": list(self.notes),
        }
        if self.action != "create":  # a create plan reads as it did in the first version
            body["action"] = self.action
            body["before"] = self.before
        return body

    @property
    def checksum(self) -> str:
        """The checksum of the body; a plan changed by hand no longer has the one in its file."""
        return kit.checksum(self.body())

    def to_dict(self) -> dict[str, Any]:
        """The plan as it is saved and sent: the body with its checksum."""
        return kit.seal(self.body())

    def shown(self) -> dict[str, Any]:
        """The preview: as to_dict, with policies shown as JSON."""
        return {**self.to_dict(), "calls": [c.shown() for c in self.calls]}

    def with_account(self, account_id: str) -> "Plan":
        """The plan with the account placeholder filled in. A plan for another account is refused."""
        body = kit.fill_account(self.body(), self.account_id, account_id)
        if body is None:
            return self
        notes = tuple(n for n in body["notes"] if "account ID is filled in" not in n)
        return Plan(bucket=body["bucket"], region=body["region"], account_id=body["account_id"],
                    request=body["request"], calls=tuple(Call.from_dict(c) for c in body["calls"]),
                    expected=body["expected"], notes=notes, created_by=body["created_by"],
                    action=body.get("action", "create"), before=body.get("before"), kind=self.kind)

    # ------------------------------------------------------------ files

    def write(self, path: str | Path) -> Path:
        """Written aside, then renamed, so two runs saving one file, or an apply reading it meanwhile, never meet a
        half-written or mixed plan. Written in place, as before, where that
        cannot be: a pipe or /dev/stdout, a file that may not be changed (refused), a folder that takes no new files. On
        a full or read-only disk no half plan is left and a plan that was there stays."""
        doc, real = self.to_dict(), Path(os.path.realpath(path))      # through a link, to the file it names
        tmp = real.with_name(f".plan-{secrets.token_hex(8)}.tmp")
        mode = None
        try:
            mode = real.stat().st_mode if real.exists() else None
            if mode is not None and not (stat.S_ISREG(mode) and os.access(real, os.W_OK)):
                return kit.write_file(path, doc)
            os.close(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666))     # as the umask says
        except OSError as e:
            if mode is None or e.errno in NO_ROOM or e.errno == errno.EROFS or isinstance(e, kit.PlanNotSaved):
                raise _unwritten(e, path) from e
            return self._write_in_place(path, real, doc)
        try:
            kit.write_file(tmp, doc)
            if mode is not None:
                os.chmod(tmp, stat.S_IMODE(mode))
            os.replace(tmp, real)
        except BaseException as e:
            with suppress(OSError):
                # The first error is raised just below; the temp file is only tidied.
                tmp.unlink(missing_ok=True)
            if isinstance(e, OSError):
                raise _unwritten(e, path) from e
            raise
        return Path(path)

    @staticmethod
    def _write_in_place(path: str | Path, real: Path, doc: dict[str, Any]) -> Path:
        """Over the file that is there (the kit's write_file always renames a new file over it, which this folder does not
        allow); when that fails half-way, what it held is put back in the room it had."""
        old = real.read_bytes() if os.access(real, os.R_OK) else b""
        try:
            real.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
            return Path(path)
        except OSError as e:
            with suppress(OSError):
                # The first error is raised just below; this only tries to put the old plan back.
                real.write_bytes(old)
            raise _unwritten(e, path) from e

    @staticmethod
    def from_dict(d: dict[str, Any], check_sum: bool = True) -> "Plan":
        """A plan read back, or PlanError. check_sum: also refuse one whose checksum does not match its content."""
        kind = LEGACY_PLAN_KIND if isinstance(d, dict) and d.get("kind") == LEGACY_PLAN_KIND else PLAN_KIND
        version = d.get("version") if isinstance(d, dict) and d.get("kind") == kind else PLAN_VERSION
        if version != PLAN_VERSION and isinstance(version, int) and not isinstance(version, bool):
            # The kit's words name two numbers and no way on.
            raise PlanError(f"the plan file was made by {'a newer' if version > PLAN_VERSION else 'an earlier'} tw-s3, in a "
                            f"format this one does not read (format {version}); make the plan again with this tw-s3"
                            + (", or upgrade it" if version > PLAN_VERSION else ""))
        kit.check_header(d, kind, PLAN_VERSION, "Tidewater S3")
        try:
            plan = Plan(bucket=str(d["bucket"]), region=str(d["region"]), account_id=str(d["account_id"]),
                        request=dict(d["request"]), calls=tuple(Call.from_dict(c) for c in d["calls"]),
                        expected=dict(d["expected"]), notes=tuple(str(n) for n in d.get("notes", [])),
                        created_by=str(d.get("created_by", "tidewater-buckets")),
                        action=str(d.get("action", "create")), before=d.get("before"), kind=kind)
            if plan.action not in ACTIONS:
                raise PlanError(f"this tw-s3 does not make this kind of plan ({plan.action[:40]}): another version made the file, "
                                "for something tw-s3 no longer does or does not do yet, or the file was changed. Nothing was "
                                "changed; plan what you want with one of its commands (tw-s3 --help)")
        except (KeyError, TypeError, ValueError) as e:
            if isinstance(e, PlanError):
                raise
            raise PlanError(f"the plan file is malformed ({_plain(e)})") from e
        if check_sum:
            # A field no plan of this action has is outside the checksum (a create plan's file has no "before"),
            # so it could change what apply does unseen: a file holding one was changed after it was made.
            if extra := sorted(set(d) - set(plan.body()) - {"checksum"}):
                raise PlanError(f"the plan file was changed after it was made (it holds {', '.join(map(str, extra))}, "
                                "which this plan never has); make it again")
            kit.check_checksum(d, plan.checksum)
            # The same over the file as it stands: what reading leaves out or turns into text (a field added to a call,
            # a number for a name) was changed by hand too.
            kit.check_checksum(d, kit.checksum({k: v for k, v in d.items() if k != "checksum"}))
            if plan.action != "create" and not isinstance(plan.before, dict):
                raise PlanError("the plan file is malformed (it does not say how things were before)")
            if why := SEALED.problem(plan):
                raise PlanError(f"the plan file was changed after it was made ({why}); make it again")
        return plan

    @staticmethod
    def read(path: str | Path) -> "Plan":
        """The plan in a file, or one PlanError that names the file and says what is wrong with it. Asks AWS nothing."""
        try:
            return Plan._read(path)
        except PlanError as e:
            words = str(e)
            raise (e if str(path) in words else PlanError(f"{path}: {plain(words, 'plan')}")) from e.__cause__

    @staticmethod
    def _read(path: str | Path) -> "Plan":
        try:
            doc = kit.read_file(path)
        except PlanError as e:
            if isinstance(e.__cause__, json.JSONDecodeError):
                raise PlanError(f"the plan file is not JSON ({_not_whole(e.__cause__)})") from e.__cause__
            raise
        except UnicodeDecodeError as e:
            raise PlanError(f"the plan file is not UTF-8 text, so not a plan file: {path}") from e
        except IsADirectoryError as e:
            raise PlanError(f"{path} is a folder, not a plan file") from e
        except PermissionError as e:
            raise PlanError(f"the plan file cannot be read (permission denied): {path}") from e
        except OSError as e:
            raise PlanError(f"the plan file cannot be read ({(e.strerror or e.__class__.__name__).lower()}): {path}") from e
        if isinstance(doc, dict) and doc.get("kind") == UNDO_KIND:
            raise PlanError("that is an undo file, not a plan file; use tw-s3 undo to take back the apply it is of")
        return Plan.from_dict(doc)


def _unwritten(e: OSError, path: str | Path) -> OSError:
    """The same error as a plain OSError of its kind (the kit's is also a PlanError), naming the plan file asked for and
    not the temp file beside it."""
    return OSError(e.errno, e.strerror, str(path)) if e.errno else e


def _not_whole(e: json.JSONDecodeError) -> str:
    """Why a file is not JSON, without the parser's own words ("Expecting ',' delimiter: line 3 column 8")."""
    text = e.doc.strip()
    if not text:
        return "it is empty"
    if text.startswith("{") and (not text.endswith("}") or e.pos >= len(e.doc.rstrip())):
        return "it is cut short: its end is missing"
    return "it was edited by hand, or is another kind of file"


def _plain(e: Exception) -> str:
    """What is wrong with a plan file, without Python's own words."""
    if isinstance(e, KeyError) and e.args:
        return f"it has no {str(e.args[0])[:40]}"
    return "a part of it has the wrong kind of value"


# Keep unrecognized lists ordered. In particular calls
# and CORS rules must keep their reviewed order.
_UNORDERED = {
    "TagSet", "Tags", "TargetGrants", "Grants", "Operations",
    "AllowedMethods", "AllowedOrigins", "AllowedHeaders", "ExposeHeaders",
    "TopicConfigurations", "QueueConfigurations", "LambdaFunctionConfigurations",
    "Events", "FilterRules", "Tierings", "OptionalFields", "Transitions",
}


def meaning(value: Any) -> Any:
    """Compare AWS collections without mutating the preview or dropping duplicates."""
    return _meaning(value, "", False)


def _meaning(value: Any, field_name: str, unordered: bool) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return (type(value).__name__, {f.name: meaning(getattr(value, f.name)) for f in fields(value)})
    if isinstance(value, Mapping):
        if field_name == "tags":  # tag names are arbitrary, even "Policy"
            return dict(value)
        # IAM statement lists and their alternatives (actions, principals,
        # resources and condition values) are unordered, including in KMS.
        statement = "Effect" in value and ("Action" in value or "NotAction" in value)
        if statement:
            # One item or a list of one, "*" or {"AWS": "*"}: AWS reads them the same. A value listed twice still counts.
            value = statement_meaning(dict(value), repeats=True)
        elif isinstance(value.get("Statement"), Mapping):
            value = {**value, "Statement": [value["Statement"]]}
        result = {}
        for k, v in value.items():
            free = unordered or statement or k == "Statement" or k in _UNORDERED
            # Lifecycle summaries contain objects. The requested steps are ordered strings.
            if k == "transitions" and isinstance(v, list) and all(isinstance(t, dict) for t in v):
                free = True
            result[k] = _meaning(v, k, free)
        return result
    if isinstance(value, (list, tuple)):
        items = [_meaning(v, field_name, False) for v in value]
        if unordered:
            items.sort(key=lambda item: json.dumps(item, sort_keys=True, default=str))
        return items
    if isinstance(value, str) and field_name in ("", "Policy", "policy") and value.lstrip().startswith("{"):
        try:
            return ("json", meaning(json.loads(value)))
        except ValueError:
            pass
    return value


def same(a: Any, b: Any) -> bool:
    """True when two plans (or plan parts) mean the same: see meaning."""
    return meaning(a) == meaning(b)


class MadeOtherwise(ValueError):
    """A plan made again is not the same, though its bucket is as the plan found it: an earlier version of the tool made
    the file, or the settings changed since. trouble.recheck has the words."""


def check_again(now: Plan, plan: Plan, calls: Callable[[Any], Any] = tuple, before: bool = True) -> None:
    """Before an apply: now is the plan made again from how things are. ValueError when it is not the same plan, and
    MadeOtherwise when that is not the bucket's doing.
    calls: how to read the calls; before: whether how things were is compared too, or left to the caller."""
    def made(p: Plan) -> Any:
        return calls(replace(c, purpose=_said_now(c.purpose)) for c in p.calls), p.expected
    if same(made(now), made(plan)) and (not before or same(now.before, plan.before)):
        return
    if _agree(meaning(now.before), meaning(plan.before)):
        raise MadeOtherwise("plan changed")
    raise ValueError("plan changed")


def _said_now(purpose: str) -> str:
    """What a call is for in this version's words, where an earlier one said the same in others. Only those
    are let through: the words may be all that names the bucket, as a call to end backups holds IDs alone."""
    purpose = re.sub(r"^(Let browsers on (\d+) website)\(s\)", lambda m: m[1] + ("" if m[2] == "1" else "s"), purpose)
    return re.sub(r"^(stop backing up )\['arn:aws:s3:::([a-z0-9.-]+)'\]$", r"\1\2", purpose)


def _agree(a: Any, b: Any) -> bool:
    """Whether two readings say the same in everything both hold: an earlier version read fewer settings."""
    if isinstance(a, Mapping) and isinstance(b, Mapping):
        return all(_agree(a[k], b[k]) for k in a if k in b)
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(map(_agree, a, b))
    return a == b
