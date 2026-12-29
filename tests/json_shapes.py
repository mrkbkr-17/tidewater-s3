"""The shape of real --json outputs, as text to keep and compare.

A shape is one line per key: where it is, whether it is always there ("?" when some objects lack it) and the kinds of
value seen. Names that are data (a bucket, a tag, a region) are written *, which the command's schema file tells: they
are the keys it does not name. Values are never kept, so a shape holds no name, date or amount."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import schema_check as SC

OPEN_LEVELS = 2     # how far a shape goes into the parts a schema leaves open (a plan's request, expected, before)
BY_NAME = {"tags", "lifecycle"}     # objects in those parts whose keys are data: tag names, rule names


def kind(value: Any, schema: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true/false"
    if isinstance(value, (int, float)):     # 5 and 5.0 are the same number where the schema says number
        types = schema.get("type", []) if isinstance(schema, dict) else []
        return "number" if "number" in types or isinstance(value, float) else "whole number"
    return "text" if isinstance(value, str) else "list" if isinstance(value, (list, tuple)) else "object"


def resolve(value: Any, schema: Any, path: Path) -> tuple[Any, Path]:
    """The part of the schema that describes this value: references followed, the choice it fits taken."""
    while isinstance(schema, dict):
        if "$ref" in schema:
            schema, path = SC._target(schema["$ref"], path)
            continue
        choices = schema.get("anyOf", [])
        fits = next((s for s in choices if not SC.problems(value, s, path)), None)
        if fits is None:
            break
        schema = fits
    return schema, path


class Shape:
    """Every output added is folded into one shape."""

    def __init__(self) -> None:
        self.kinds: dict[str, set[str]] = {}
        self.objects: dict[str, int] = {}       # how many objects were seen at a place
        self.holders: dict[str, int] = {}       # how many of them had this key
        self.named: dict[str, str] = {}         # a key's place -> the place of the object it is in

    def add(self, doc: Any, name: str) -> Shape:
        path = SC.SCHEMAS / name
        self._walk(doc, SC.load(path), path, "", None)
        return self

    def _walk(self, value: Any, schema: Any, path: Path, at: str, left: int | None) -> None:
        schema, path = resolve(value, schema, path)
        self.kinds.setdefault(at, set()).add(kind(value, schema))
        if left == 0 or (left is None and isinstance(schema, dict) and not set(schema) - SC.WORDS_ONLY):
            return      # deep enough, or the schema says any value may be here (what a difference found)
        left = None if left is None else left - 1
        schema = schema if isinstance(schema, dict) else {}
        if isinstance(value, dict):
            self.objects[at] = self.objects.get(at, 0) + 1
            rest = schema.get("additionalProperties")
            if rest == {} and left is None:      # left open: its keys are part of the shape, a little way down
                left = 0 if at.endswith(".parameters") else OPEN_LEVELS - 1
                if at.endswith(".parameters"):   # AWS's own names for the call, not this tool's
                    return
            for key, sub in value.items():
                known = key in schema.get("properties", {})
                if not known and (rest or at.rsplit(".", 1)[-1] in BY_NAME):
                    self._walk(sub, rest or {}, path, f"{at}.*", left)
                    continue
                place = f"{at}.{key}"
                self.named[place] = at
                self.holders[place] = self.holders.get(place, 0) + 1
                self._walk(sub, schema["properties"][key] if known else {}, path, place, left)
        elif isinstance(value, (list, tuple)):
            for item in value:
                self._walk(item, schema.get("items", {}), path, f"{at}[]", left)

    def lines(self) -> list[str]:
        out = []
        for at, kinds in sorted(self.kinds.items()):
            optional = at in self.named and self.holders[at] < self.objects[self.named[at]]
            out.append(f"{at or '(document)'}{'?' if optional else ''}: {' or '.join(sorted(kinds))}")
        return out


def declared(name: str) -> dict[str, set[str]]:
    """Every key a command's schema file names, by place, with the kinds it may have (an open part ends there)."""
    out: dict[str, set[str]] = {}
    path = SC.SCHEMAS / name
    words = {"string": "text", "integer": "whole number", "number": "number", "boolean": "true/false", "null": "null",
             "array": "list", "object": "object"}

    def walk(schema: Any, path: Path, at: str) -> None:
        if not isinstance(schema, dict):
            return
        if "$ref" in schema:
            walk(*SC._target(schema["$ref"], path), at)
        for sub in [*schema.get("anyOf", []), *schema.get("oneOf", [])]:
            walk(sub, path, at)
        types = schema.get("type", [])
        kinds = {words[t] for t in ([types] if isinstance(types, str) else types)}
        kinds |= {kind(v, {}) for v in [*schema.get("enum", []), *([schema["const"]] if "const" in schema else [])]}
        out.setdefault(at, set()).update(kinds)
        for key, sub in schema.get("properties", {}).items():
            walk(sub, path, f"{at}.{key}")
        if schema.get("additionalProperties"):
            walk(schema["additionalProperties"], path, f"{at}.*")
        if schema.get("items"):
            walk(schema["items"], path, f"{at}[]")
    walk(SC.load(path), path, "")
    return out
