"""The dates S3 gives files, versions and uploads, also odd ones: 1970, far in the future,
the same second, another time zone, or none at all. One place sorts them, counts the days since and puts them in words.
Nothing here calls AWS.

Newest first is: the current version, then by date; what has the same date stays as S3 listed it; what has no date comes last.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable, TypeVar

from .state import when_text

T = TypeVar("T")
OLDEST = datetime.min.replace(tzinfo=timezone.utc)
LATEST = datetime.max.replace(microsecond=0, tzinfo=timezone.utc)
NO_DATE = "no date given"


def moment(value: Any) -> datetime | None:
    """A date in UTC; one without a time zone counts as UTC, never as this machine's zone. None when it is not a date."""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    try:
        return value.astimezone(timezone.utc)
    except OverflowError:           # within hours of year 1 or 9999
        return value.replace(tzinfo=timezone.utc)


def utc_text(value: Any) -> str:
    """2026-12-15T14:44:00Z, always with a year of four digits, so that these texts sort as the dates do; "" for no date."""
    t = moment(value)
    return t.replace(microsecond=0, tzinfo=None).isoformat() + "Z" if t else ""


def later(t: datetime, days: int) -> datetime:
    """t and some days, at most the last moment there is."""
    try:
        return t + timedelta(days=days)
    except OverflowError:
        return LATEST


def newest_first(entries: Iterable[T], of: Callable[[T], dict[str, Any]] = lambda e: e) -> list[T]:  # type: ignore[assignment,return-value]
    """Versions and delete markers as S3 lists them (of: gets that from an entry), in the order this module names."""
    return sorted(entries, key=lambda e: (bool(of(e).get("IsLatest")), moment(of(e).get("LastModified")) or OLDEST), reverse=True)


def days_since(value: Any, now: datetime) -> int | None:
    """Whole days since a date: 0 also when it is less than a day ahead (clocks differ), below 0 when it is further ahead,
    None without a date."""
    t = moment(value)
    if t is None:
        return None
    return (now - t).days if t <= now else -(t - now).days


def date_words(value: Any, before: str = "") -> str:
    """The date in this machine's zone, with before in front, or that there is none."""
    return before + when_text(value) if value else NO_DATE


def with_age(value: Any, days: int | None) -> str:
    """The date and how long ago that is."""
    if not value or days is None:
        return date_words(value)
    n = f"{abs(days)} day{'' if abs(days) == 1 else 's'}"
    return f"{when_text(value)} ({'today' if days == 0 else n + ' ago' if days > 0 else n + ' ahead of today'})"


__all__ = ["LATEST", "NO_DATE", "date_words", "days_since", "later", "moment", "newest_first", "utc_text", "with_age"]
