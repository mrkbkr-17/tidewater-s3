"""How big a bucket's policy is, and what to merge when it nears the 20 KB S3 allows.

Sizes are of the policy without spaces, as this tool sends it. Two kinds of advice:

- Grants made by tw-s3 (one or two statements each). One that a wider grant of the same person or role already covers can
  go. Several people or roles with the same level and folder can be one grant to a group or role they share. Several
  folders for the same person can be one grant on the folder above them, which also opens what else is in it: said.
- Statements made by hand that differ in one thing only (who, actions or resources) can be one statement that means the
  same.

The tool never merges by itself: each of these is somebody's choice. Nothing here calls AWS.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Any, Iterable

from tidewater_toolkit.measure import and_words

from .recipe import PlanRefused

LIMIT = 20480
NEAR = LIMIT * 8 // 10      # from here on the size comes with what to merge
SHOWN = 3                   # merges named, and names in each, before "and N more"


def body(doc: Any) -> str:
    """The policy as it is sent: JSON without spaces, which is also how its size counts here."""
    return json.dumps(doc, separators=(",", ":"), ensure_ascii=False)


def size(doc: Any) -> int:
    """Its size in bytes as sent; 0 for no policy."""
    return len(body(doc).encode("utf-8", "surrogatepass")) if doc else 0


def kb(n: int) -> str:
    """Rounded up, so a policy just over the limit never reads as 20 KB."""
    tenths = -(-n * 10 // 1024)
    return f"{tenths // 10}.{tenths % 10} KB" if tenths % 10 else f"{tenths // 10} KB"


def words(doc: Any) -> str:
    """The size beside the limit, for a page or a note."""
    return f"{kb(size(doc))} of the {kb(LIMIT)} S3 allows" if doc else "no policy"


@dataclass(frozen=True)
class Merge:
    """One piece of advice: what can go or become one, and the bytes that saves."""

    text: str
    saves: int
    parts: frozenset[Any]      # grants, or numbers of statements made by hand

    @property
    def of_grants(self) -> bool:
        """Whether it is about grants tw-s3 made (so tw-s3 revoke does it), not statements made by hand."""
        return not any(isinstance(p, int) for p in self.parts)


def _names(items: Iterable[str]) -> str:
    return and_words(dict.fromkeys(items), most=SHOWN, spare_one=True)


# ------------------------------------------------------------ grants made by tw-s3

def _who(g: Any) -> str:
    if g.is_person:
        return g.user_name
    if g.is_group:
        return f"group {g.sign_in_role or g.group_id}"
    tail = g.principal.split(":", 5)[5]
    return f"account {g.account}" if tail == "root" else tail.rsplit("/", 1)[-1]


def _where(folder: str) -> str:
    return folder or "the whole bucket"


def _bucket(doc: Any) -> str:
    """The name in the policy's own ARNs (a saving is worked out with it); a name of ordinary length without one."""
    found = re.search(r"arn:aws:s3:::([^/\"*]+)", body(doc))
    return found.group(1) if found else "b" * 25


def _covers(wide: Any, g: Any) -> bool:
    if wide == g or wide.principal != g.principal or not g.folder.startswith(wide.folder):
        return False

    def may(x: Any) -> set[str]:
        actions = x.statements("b")[0]["Action"]
        return {actions} if isinstance(actions, str) else set(actions)
    # A grant that lists file names is covered only by one that lists too (an older Read for a role does not).
    return may(g) <= may(wide) and (wide.lists or not g.lists)


def _above(folders: list[str]) -> str:
    """The folder that holds them all, "" for the bucket."""
    parts = os.path.commonprefix([f.split("/")[:-1] for f in folders])
    return "/".join(parts) + "/" if parts else ""


def _grant_merges(items: list[Any], bucket: str) -> list[Merge]:
    def _bytes(g: Any) -> int:
        return sum(size(s) + 1 for s in g.statements(bucket))
    out = []
    for g in items:
        if wide := next((w for w in items if _covers(w, g)), None):
            out.append(Merge(f"{_who(g)}'s {g.level} on {_where(g.folder)} can go: their {wide.level} on "
                             f"{_where(wide.folder)} covers it", _bytes(g), frozenset([g])))
    together: dict[Any, list[Any]] = {}
    for g in items:
        if not g.is_group and g.mode != "replicate" and not g.principal.endswith(":root"):
            together.setdefault(("people", g.is_person, g.account, g.mode, g.folder), []).append(g)
        if g.folder:
            together.setdefault(("folders", g.principal, g.mode), []).append(g)
    for key, same in together.items():
        if len(same) < 2:
            continue
        level, total = same[0].level, sum(map(_bytes, same))
        if key[0] == "people":
            shared = "group they share (setting group_grants)" if key[1] else "role they share"
            out.append(Merge(f"merge {level} on {_where(same[0].folder)} for {_names(_who(g) for g in same)} ({len(same)} "
                             f"grants) into one for a {shared}", total - max(map(_bytes, same)), frozenset(same)))
        else:
            above = _above([g.folder for g in same])
            one = type(same[0])(same[0].principal, same[0].mode, above)
            out.append(Merge(f"merge {_who(one)}'s {level} on {_names(g.folder for g in same)} into one on {_where(above)}, "
                             "which also opens what else is there", total - _bytes(one), frozenset(same)))
    return out


# ------------------------------------------------------------ statements made by hand

def _list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, list) else [value]


def _statement_merges(statements: list[Any]) -> list[Merge]:
    """Statements that are the same but for who, the actions or the resources: one with both lists means the same."""
    out = []
    for part in ("Principal", "Action", "Resource"):
        alike: dict[str, list[int]] = {}
        for i, s in enumerate(statements):
            if not isinstance(s, dict) or part not in s:
                continue
            if part == "Principal" and not (isinstance(s[part], dict) and set(s[part]) == {"AWS"}):
                continue     # "*" or a service: nothing to list together
            rest = {k: sorted(map(str, v)) if isinstance(v, list) else v for k, v in s.items() if k not in ("Sid", part)}
            alike.setdefault(json.dumps(rest, sort_keys=True), []).append(i)
        for found in alike.values():
            if len(found) < 2:
                continue
            same = [statements[i] for i in found]
            values = [v for s in same for v in _list(s[part]["AWS"] if part == "Principal" else s[part])]
            values = [v for i, v in enumerate(values) if v not in values[:i]]
            one = {**same[0], part: {"AWS": values} if part == "Principal" else values}
            names = [str(statements[i].get("Sid") or f"number {i + 1}") for i in found]
            what = {"Principal": "who they name", "Action": "their actions", "Resource": "their resources"}[part]
            out.append(Merge(f"merge statements {_names(names)} into one (only {what} differ)",
                             sum(size(s) + 1 for s in same) - size(one) - 1, frozenset(found)))
    return out


# ------------------------------------------------------------ the words

def merges(doc: Any, items: Iterable[Any] = ()) -> list[Merge]:
    """What could be merged, the biggest saving first, no grant or statement in two of them."""
    items = sorted(items, key=lambda g: (_who(g), g.folder, g.mode))
    made = {s["Sid"] for g in items for s in g.statements("b")}
    statements = (doc or {}).get("Statement", [])
    statements = [s if not (isinstance(s, dict) and (s.get("Sid") in made or str(s.get("Sid")).startswith("Tw"))) else None
                  for s in (statements if isinstance(statements, list) else [statements])]
    left = [m for m in _grant_merges(items, _bucket(doc)) + _statement_merges(statements) if m.saves > 0]
    out: list[Merge] = []
    used: set[Any] = set()
    for m in sorted(left, key=lambda m: (-m.saves, m.text)):
        if not used & m.parts:
            out.append(m)
            used |= m.parts
    return out


def advice(doc: Any, items: Iterable[Any] = ()) -> str:
    """What to merge, in words, or "" when nothing can be."""
    said = _said(doc, merges(doc, items))
    return f"To make room: {said}" if said else ""


def _said(doc: Any, found: list[Merge]) -> str:
    if not found:
        return ""
    said = "; ".join(f"{m.text} (saves about {kb(m.saves)})" for m in found[:SHOWN])
    more = f"; and {len(found) - SHOWN} more" if len(found) > SHOWN else ""
    short = size(doc) - sum(m.saves for m in found) > LIMIT
    return f"{said}{more}." + (" That alone is not enough: also take out what no one needs." if short else "")


def near(doc: Any, items: Iterable[Any] = ()) -> str | None:
    """A note for a policy that is filling up: how big it is and what to merge. None with room to spare."""
    if size(doc) < NEAR:
        return None
    more = advice(doc, items) or "Take out access no one needs before it is full."
    return f"The bucket policy is filling up: {words(doc)}. {more}"


def checked(doc: Any, items: Iterable[Any] = (), field: str = "grants") -> str:
    """The policy as it is sent; refused, with what to merge first, when S3 would not take it."""
    if size(doc) > LIMIT:
        found = merges(doc, items)
        how = ("take out access no one needs (tw-s3 revoke), then try again." if not found else
               f"{_said(doc, found)} Revoke those (tw-s3 revoke), then add what replaces them." if found[0].of_grants else
               f"{_said(doc, found)} Change those in the policy, then try again.")
        raise PlanRefused({field: f"the policy would be {kb(size(doc))}, over the {kb(LIMIT)} S3 allows. Make room first: {how}"})
    return body(doc)
