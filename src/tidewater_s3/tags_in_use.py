"""Which tags the managed buckets have, for the console's one list of tags (GET /v1/tags).

Made only from what the last nightly check kept, which is every tag of each bucket S3 manages: it asks AWS nothing. The shape is
the toolkit's (tidewater_toolkit.tags_used), the same in every Tidewater tool: read_at (when AWS was read, null when it never was),
total, tags with their counts, and things, one row a bucket with its tags. A thing's id is the bucket's name, which
/v1/forms/tags?id= takes.

- What S3 writes for itself (its mark, the sensitivity, how it set the bucket up) and AWS's own aws: tags are left out.
- own_list: the environments and tags kept in S3's own settings until now, which the console takes onto the one list once.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from typing import Any

from tidewater_toolkit import tags as RULES
from tidewater_toolkit import tags_used as USED

from .recipe import TAG_FOLDERS, TAG_RETENTION, TAG_SCOPE
from .settings import Settings
from .state import iso, parse_iso
from .systemtags import is_system
from .tags import MAX_KEY, MAX_VALUE

PATH = "/v1/tags"
# In any spelling, as the list of tags refuses them: Tidewater's marks. Tw and a capital letter, so Twitter is a person's.
_MARKS = {"managedby", "datasensitivity", "createdby"}
_NOTE = re.compile(r"[Tt]w[A-Z]")
_NOTES = {TAG_RETENTION, TAG_FOLDERS, TAG_SCOPE}      # how S3 set the bucket up; the forms ask for these in fields of their own


def private(key: str) -> bool:
    """A tag Tidewater or AWS writes for itself."""
    return (is_system(key) or key in _NOTES or _NOTE.match(key) is not None
            or re.sub(r"[^a-z0-9]", "", key.lower()) in _MARKS)


def _buckets(result: Mapping[str, Any]) -> Iterator[tuple[str, dict[str, str]]]:
    """(name, its tags) of each managed bucket whose tags are known; one gone from AWS has none."""
    for entry in result.get("buckets") or []:
        tags = entry.get("tags")
        if entry.get("status") != "missing" and isinstance(tags, Mapping):
            yield entry["bucket"], {k[:MAX_KEY]: v[:MAX_VALUE] for k, v in tags.items()
                                    if isinstance(k, str) and isinstance(v, str) and not private(k)}


def own_list(settings: Settings) -> list[dict[str, Any]]:
    """S3's own lists as rows of the one list: the environments, and the tags somebody set (a default is nobody's choice)."""
    first = Settings()
    rows: dict[str, dict[str, Any]] = {"Environment": {"key": "Environment", "rule": "required", "values": list(settings.environments)}}
    if settings.required_tags != first.required_tags:
        for key in settings.required_tags:
            rows.setdefault(key, {"key": key, "rule": "required"})
    for key, value in settings.extra_tags.items():
        rows.setdefault(key, {"key": key, "rule": "suggested", "values": [value], "new_values": True} if value
                        else {"key": key, "rule": "suggested"})
    for key in settings.tag_suggestions:
        rows.setdefault(key, {"key": key, "rule": "suggested"})
    return [r for r in rows.values() if not private(r["key"])]


def never() -> dict[str, Any]:
    """The answer when nothing was read yet: no tags, no time."""
    return USED.answer([], None)


def listed(last: Mapping[str, Any] | None, settings: Settings | None = None) -> dict[str, Any]:
    """The answer. last: the kept check (State.last_check); settings: where own_list comes from."""
    result = (last or {}).get("result")
    try:
        at = iso(parse_iso((last or {}).get("at"))) if result else None
    except (ValueError, TypeError, OverflowError, OSError):     # a damaged file: as if nothing was kept
        at = None
    things = [] if at is None else [{"id": name, "name": name, "tags": tags} for name, tags in sorted(_buckets(result))]
    own = own_list(settings) if settings is not None else None
    if own is not None:
        try:
            RULES.parse_rules({"tag": own})
        except RULES.TagRulesError:     # a name the one list doesn't take, set by hand: the tags are still told
            own = None
    return USED.answer(things, at, own_list=own)
