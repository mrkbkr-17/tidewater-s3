"""How deep lists and objects may sit inside each other in what the tool is given: one limit, on every Python.

json.loads alone is no limit: where it gives up (RecursionError) depends on the Python version and the stack, and 3.14
reads 20,000 levels. JSON is therefore counted in its text, before it is read, so that text which is deep and also cut
short is refused in the same words everywhere (the toolkit's strict_json.too_deep, with its limit).
"""

from __future__ import annotations

import json
from typing import Any

from tidewater_toolkit.strict_json import MAX_DEPTH


def loads(text: str | bytes, **how: Any) -> Any:
    """json.loads for the tool's own files (the state folder, undo notes): ValueError for what is nested past the
    limit too, so a reader's "damaged or unreadable" is the same on every Python. Read first, then counted: for these
    files only whether they can be used matters, not the words, and a large file is counted faster once read."""
    try:
        doc = json.loads(text, **how)
    except RecursionError:
        raise ValueError from None      # nested too deeply for this Python: the reader says what follows
    if doc_too_deep(doc):
        raise ValueError                # nested past the tool's own limit: the same
    return doc


def doc_too_deep(doc: Any, limit: int = MAX_DEPTH) -> bool:
    """The same of a document already read (TOML), looked at level by level, never by recursion."""
    level = [doc] if isinstance(doc, (dict, list)) else []
    for _ in range(limit):
        level = [v for o in level for v in (o.values() if isinstance(o, dict) else o) if isinstance(v, (dict, list))]
        if not level:
            return False
    return True
