"""Which buckets a check found not as set up have nothing for a repair plan to do: what is wrong is not one of the settings the
recipe writes, so the plan would have no steps. The pages offer none there, and lead to where the cause is said instead."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from .grants import OLD_KEY
from .inventory_health import SETTING as REPORTS
from .key_health import SETTING as KEY
from .replication_health import KEY_SETTING, SETTING as COPIES

# The differences of a check (check.py) that change.plan_fix makes no call for.
NEVER = frozenset({KEY, COPIES, KEY_SETTING, REPORTS, OLD_KEY, "KMS grants", "Key policy", "Malware scanning", "Access points"})
A_POINT = "Access point "               # and the point's name


def settings(entry: dict[str, Any]) -> list[str]:
    """The names of the settings a check found different in one bucket."""
    return [str(d.get("setting")) for d in entry.get("differences") or [] if isinstance(d, dict)]


def none_for(entry: dict[str, Any]) -> bool:
    """Whether a repair plan of this check's entry would have no steps. A high-speed bucket has no repair plan at all, nor has one
    that is managed with only its tags (as_found.py)."""
    found = settings(entry)
    return entry.get("status") == "differs" and (entry.get("kind") == "express" or "as_found" in entry or bool(found) and all(
        s in NEVER or s.startswith(A_POINT) for s in found))


def button(entry: dict[str, Any]) -> dict[str, Any]:
    """In the repair plan's place, with the words of the item under Needs you: the bucket's page names the cause and what to
    do, and an old key permission is taken away on its Access card."""
    page = f"/v1/pages/buckets/{quote(str(entry['bucket']), safe='')}"
    if set(settings(entry)) == {OLD_KEY}:
        return {"label": "Remove the old permission", "open": f"{page}/access"}
    return {"label": "See what is wrong", "open": page}
