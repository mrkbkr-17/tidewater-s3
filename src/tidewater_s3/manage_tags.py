"""Which tags a bucket gets when several are managed with one form, worked out from the tags it has (manage_many.py).

The rule: a tag that is on the bucket wins. The answers of the form are added only where a tag is missing, and a bucket on which any tag
would be replaced or dropped is left out, with the reason. AWS replaces a bucket's whole tag set at once, so what is written is always
the whole set, the bucket's own tags included. The tags themselves are worked out where one bucket's are (change.adopted_tags).

Nothing here talks to AWS.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from . import new_form as NEW
from . import owners as OWNERS
from . import tags as TAGS
from . import unmanaged as U
from .as_found import TAG as AS_FOUND_TAG
from .change import adopted_tags
from .recipe import (TAG_DESCRIPTION, TAG_ENVIRONMENT, TAG_MANAGED_BY, TAG_OF_FIELD, TAG_OWNER, TAG_PROJECT, TAG_PURPOSE,
                     TAG_SENSITIVITY, BucketRequest, PlanRefused, picked_name_problems)
from .settings import Settings

ASKED = (("owner", TAG_OWNER), ("project", TAG_PROJECT), ("environment", TAG_ENVIRONMENT))
MISSING = {"owner": "Pick an owner.", "project": "Pick a project.", "environment": "Pick an environment."}
# Why a bucket is left out, besides the reasons of the list (manage_list.py).
FULL, TAG, MANAGED = "full", "tag", "on"
CANNOT_USE = "One of its tags has a value Tidewater can’t use."      # how the reason of one bucket starts (_cannot_use)
MANAGED_WORDS = "Tidewater manages it already."


@dataclass(frozen=True)
class Answers:
    """What was answered once for all of the buckets. tags: the other tags the settings ask for."""
    owner: str
    project: str
    environment: str
    tags: dict[str, str]

    def to_dict(self) -> dict[str, Any]:
        """As kept in a plan."""
        return {"owner": self.owner, "project": self.project, "environment": self.environment, "tags": dict(self.tags)}

    @staticmethod
    def from_dict(d: dict[str, Any]) -> Answers:
        """From a kept plan."""
        return Answers(str(d["owner"]), str(d["project"]), str(d["environment"]), {str(k): str(v) for k, v in d["tags"].items()})

    def wanted(self) -> list[tuple[str, str]]:
        """The tags asked for, in the order of the form."""
        return [*((tag, getattr(self, field)) for field, tag in ASKED), *self.tags.items()]


@dataclass(frozen=True)
class Judged:
    """One bucket: the whole tag set it gets, or why it is left out."""
    after: dict[str, str] | None = None
    reason: str = ""
    why: str = ""


def read(fields: Any, s: Settings) -> Answers:
    """The form's fields, or PlanRefused with a sentence for each mistake. Asks AWS nothing."""
    if not isinstance(fields, dict):
        raise PlanRefused({"fields": "an object of field values"})
    fields = OWNERS.read_pick(fields)
    got = {k: str(fields.get(k) or "").strip() for k, _ in ASKED}
    problems = {k: MISSING[k] for k, v in got.items() if not v}
    if got["project"] and not re.fullmatch(NEW.PROJECT_PATTERN, got["project"]):
        problems["project"] = NEW.PROJECT_WRONG
    if got["environment"] and got["environment"] not in s.environments:
        problems["environment"] = MISSING["environment"]
    own: dict[str, str] = {}
    try:
        own = TAGS.check(TAGS.parse(TAGS.drawn_rows(fields.get("tags"))), s, skip=set(TAGS.FROM_FIELD))
        if missing := TAGS.missing_required(own, s):
            problems["tags"] = NEW.tags_missing(missing, TAGS.rules(s))
    except PlanRefused as e:
        problems.update(e.problems)
    answers = Answers(**got, tags=own)
    if not problems:
        try:        # as on a bucket without a tag: what is refused here would be refused for each of them
            _after(answers, {}, s, "a-bucket", s.default_region, None)
        except PlanRefused as e:
            problems.update(e.problems)
        problems.update(picked_name_problems(request_for(answers, {}, s.default_region)[0], {}))
    if problems:
        raise PlanRefused(problems)
    return answers


def request_for(answers: Answers, tags: dict[str, str], region: str) -> tuple[BucketRequest, dict[str, str]]:
    """(what is asked for this bucket, the other tags to add): its own tags first, the answers where it has none."""
    has = {field: tags.get(tag, getattr(answers, field)) for field, tag in ASKED}
    return (BucketRequest(has["owner"], tags.get(TAG_PURPOSE, ""), has["environment"], tags.get(TAG_SENSITIVITY, ""), 0, region,
                          scope="project", project=has["project"], description=tags.get(TAG_DESCRIPTION, "")),
            {k: v for k, v in answers.tags.items() if k not in tags})


def _after(answers: Answers, tags: dict[str, str], s: Settings, bucket: str, region: str, account: str | None) -> dict[str, str]:
    req, own = request_for(answers, tags, region)
    return adopted_tags(s, account or "", bucket, region, tags, req, own or None)[1]


def _cannot_use(key: str, tags: dict[str, str]) -> Judged:
    """A tag of the bucket's own that Tidewater can't work with. Its form for one bucket asks for another value."""
    value = tags.get(key, "")
    which = f"Its {key} tag says “{value}”." if value else f"Its {key} tag is empty."
    return Judged(reason=TAG, why=f"{CANNOT_USE} {which} Choose the bucket on its own to change it.")


def judge(answers: Answers, tags: dict[str, str], s: Settings, bucket: str, region: str, account: str) -> Judged:
    """What happens to a bucket with these tags."""
    from .manage_list import KINDS, curly, why_not
    if tags.get(TAG_MANAGED_BY) in s.marks:
        return Judged(reason=MANAGED, why=MANAGED_WORDS)
    row = U.by_tags(bucket, region, None, tags)
    if row["reason"] != U.NONE:
        return Judged(reason=KINDS[row["reason"]], why=why_not(KINDS[row["reason"]], row))
    try:
        after = _after(answers, tags, s, bucket, region, account)
    except PlanRefused as e:
        for field in e.problems:
            if (key := TAG_OF_FIELD.get(field)) in tags:
                return _cannot_use(key, tags)
        return Judged(reason=TAG, why=curly(next(iter(e.problems.values()))))
    # The rule of this module, held to whatever the plan of one bucket does with a name it uses itself.
    if changed := next((k for k, v in tags.items() if after.get(k) != v), None):
        return _cannot_use(changed, tags)
    try:
        TAGS.check_room_to_manage(after)
    except PlanRefused as e:
        return Judged(reason=FULL, why=curly(e.problems["tags"]))
    return Judged(after=after)


def same_but_the_day(a: dict[str, str], b: dict[str, str]) -> bool:
    """Whether two tag sets are the same, but for the day in the tag of a bucket managed with only its tags."""
    return {**a, AS_FOUND_TAG: ""} == {**b, AS_FOUND_TAG: ""}
