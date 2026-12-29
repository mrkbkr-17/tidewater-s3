"""Words and sizes of a row on the Buckets, Regions and Table buckets tabs (their cards: tabs_needs.py). Only from what the
tool keeps: nothing here asks AWS. An unknown size is said in words, never shown as zero."""

from __future__ import annotations

from typing import Any

from . import history as H
from .overview import Counts, size_text

IN_SYNC, DIFFERS = "In sync", "No longer matches your rules"
NOT_MEASURED = "not measured yet"


def row_line(*parts: Any) -> str:
    """"Nightly CRM exports · Sales team · prod · us-east-1": the parts that are known, each on one line."""
    return " · ".join(" ".join(p.split()) for p in parts if isinstance(p, str) and p.strip())


def bucket_gb(hist: dict[str, Any], c: Counts, name: str) -> float | None:
    """A bucket's size on the day the Overview's total is of; None when it was not measured that day."""
    return H.bucket_value(hist, name, c.last_day) if c.last_day and name in c.measured else None


def size_words(gb: float | None) -> str:
    """A size in words, or that it was not measured yet."""
    return NOT_MEASURED if gb is None else size_text(gb)
