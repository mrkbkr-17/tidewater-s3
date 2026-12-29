"""The environments in force: the values of Environment on the one list of tags (Settings, Tags in the console), else the settings' own.

The list is the toolkit's file (tidewater_toolkit.tags), read again only when it changed. One that can't be read counts here as none:
a plan that sets tags refuses it in words (tags.rules). A bucket that is there keeps the environment it has, on the list or not.
"""

from __future__ import annotations

from typing import Any

from tidewater_toolkit import tags as RULES

TAG = "Environment"
_kept: dict[str, tuple[tuple[int, int], RULES.TagRule | None]] = {}      # path -> (time and size of the file, its rule)


def rule(settings: Any) -> RULES.TagRule | None:
    """What the list says about Environment, when there is a list and it has values for it."""
    path = RULES.rules_path(getattr(settings, "tag_rules_file", "") or None)
    try:
        now = path.stat()
        stamp = (now.st_mtime_ns, now.st_size)
        if (kept := _kept.get(str(path))) is not None and kept[0] == stamp:
            return kept[1]
        found = RULES.load_rules(path).get(TAG)
    except (OSError, RULES.TagRulesError):      # no list, or one that can't be read: the docstring
        return None
    found = found if found is not None and found.values else None
    _kept[str(path)] = (stamp, found)
    return found


def environments(settings: Any) -> tuple[str, ...]:
    """The environments people may pick: those of the shared tag list, else the setting's."""
    found = rule(settings)
    return found.values if found is not None else tuple(settings.environments)


def new_ones(settings: Any) -> bool:
    """Whether people may type an environment that is not on the list."""
    found = rule(settings)
    return found is not None and found.any_value


def problem(value: Any, settings: Any) -> str | None:
    """Why this environment can't be picked, or None."""
    if value in environments(settings) or (new_ones(settings) and isinstance(value, str) and value
                                           and RULES.value_problem(TAG, value) is None):
        return None
    return f"pick one of {', '.join(environments(settings))}"


def start(settings: Any) -> str:
    """What a form starts with: the settings' default while it is on the list, else the first one."""
    offered = environments(settings)
    return settings.default_environment if settings.default_environment in offered else offered[0]
