"""Tags AWS keeps on a bucket itself: keys starting `aws:`.

GuardDuty's CreateMalwareProtectionPlan adds `aws:guardduty:malware-protection-enabled` to the
bucket. PutBucketTagging replaces the whole tag set, and S3 refuses one that leaves such a tag out ("System tags
cannot be removed by requester", InvalidTag); a set may carry it only while the bucket has it. So the tool's reads
leave system tags out (no plan's calls name them, checks never compare them), and every tag write in an apply puts back
the system tags the bucket has at that moment. People still see them: the bucket's
page and its Change form list them, and a plan that writes the bucket's tags says in a note that they stay.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from tidewater_toolkit.apply import error_code

from . import shown as NAMES

PREFIX = "aws:"


def is_system(key: Any) -> bool:
    """Whether a tag key is one AWS keeps (people and tools may not set or remove it)."""
    return str(key).lower().startswith(PREFIX)


def read_set(tag_set: Any) -> dict[str, str]:
    """A tag set as AWS answers it ([{"Key", "Value"}]), as a mapping. A tag with no value may come without its Value
    (Moto and some S3-compatible stores leave the empty one out); it is kept, as the empty text it is."""
    return {t["Key"]: t.get("Value") or "" for t in tag_set or []}


class OwnTags(dict):
    """A bucket's tags without AWS's own, which it keeps aside in `system`: to show people, never to plan or compare.
    A plain copy ({**tags}, dict(tags)) leaves them behind."""

    system: dict[str, str]


def own(tags: dict[str, str]) -> OwnTags:
    """The tags without AWS's own (those are in the answer's `system`)."""
    out = OwnTags({k: v for k, v in tags.items() if not is_system(k)})
    out.system = {k: v for k, v in sorted(tags.items()) if is_system(k)}
    return out


def kept_by_aws(tags: Any) -> dict[str, str]:
    """AWS's own tags that were on the bucket when these were read; {} when there are none or it is not known."""
    return dict(getattr(tags, "system", None) or {})


def listed(system: dict[str, str]) -> str:
    """AWS's own tags in one line, a tag with no value as its key alone."""
    return ", ".join(NAMES.visible(f"{k} = {v}" if v else k) for k, v in system.items())


def note_plan(plan: Any) -> Any:
    """The plan with a note naming the tags AWS keeps on the bucket, when it writes the bucket's tags."""
    system = kept_by_aws((plan.before or {}).get("tags"))
    if not system or not any(c.operation == "PutBucketTagging" for c in plan.calls):
        return plan
    note = (f"Tags AWS keeps on this bucket itself stay as they are: {listed(system)}. No one else can change them, and they "
            "take none of the 50 tags.")
    return plan if note in plan.notes else replace(plan, notes=(*plan.notes, note))


class TagsChanged(Exception):
    """The bucket's tags are no longer those the plan was made from. Its name is its error code (trouble.py has the words)."""


class KeepSystemTags:
    """An S3 client whose put_bucket_tagging keeps the bucket's system tags; every other call passes through.

    before: the bucket's own tags as the plan found them. The write replaces the whole set, so when they are others by then it is
    not made: a tag somebody added meanwhile would be lost. S3 has no conditional write for tags, so a moment stays."""

    def __init__(self, client: Any, before: dict[str, str] | None = None) -> None:
        self._client = client
        self._before = before

    def __getattr__(self, name: str) -> Any:
        return getattr(self._client, name)

    def _tags_now(self, kw: dict[str, Any]) -> dict[str, str] | None:
        read = {k: kw[k] for k in ("Bucket", "ExpectedBucketOwner") if k in kw}
        try:
            answer = self._client.get_bucket_tagging(**read)
        except Exception as e:
            if error_code(e) == "NoSuchTagSet":
                return {}
            if self._before is not None:
                raise     # cannot tell whether somebody's tag would be lost
            return None   # cannot tell: send the planned set as it is, and S3 says if it is refused
        return read_set(answer.get("TagSet"))

    def _with_system(self, kw: dict[str, Any]) -> dict[str, Any]:
        now = self._tags_now(kw)
        planned = list(((kw.get("Tagging") or {}).get("TagSet")) or [])
        # As planned already: an earlier try, or the run this one goes on from, made the write.
        if now is not None and self._before is not None and own(now) not in (self._before, own(read_set(planned))):
            raise TagsChanged
        system = None if now is None else [{"Key": k, "Value": v} for k, v in now.items() if is_system(k)]
        if system is None or (not system and not any(is_system(t.get("Key")) for t in planned)):
            return kw
        tag_set = [t for t in planned if not is_system(t.get("Key"))] + system
        return {**kw, "Tagging": {**kw["Tagging"], "TagSet": tag_set}}

    def put_bucket_tagging(self, **kw: Any) -> Any:
        """Write the bucket's tags with AWS's own added, as S3 refuses a write that leaves those out."""
        try:
            return self._client.put_bucket_tagging(**self._with_system(kw))
        except Exception as e:
            # AWS may add or drop its own tag between the read and the write (GuardDuty right after a plan is made
            # or deleted): read once more and try again.
            if error_code(e) != "InvalidTag":
                raise
            return self._client.put_bucket_tagging(**self._with_system(kw))


def keep_system_tags(client: Any, before: dict[str, str] | None = None) -> Any:
    """Wrap a client once (None stays None). before: as for KeepSystemTags; None when there is nothing to compare with."""
    return client if client is None or isinstance(client, KeepSystemTags) else KeepSystemTags(client, before)
