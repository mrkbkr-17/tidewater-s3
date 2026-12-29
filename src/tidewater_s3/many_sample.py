"""Sample mode's second made-up account, with 300 buckets: only for the pages that manage many at once (manage_many.py). The other
sample pages keep the account of sample.py. Two of its buckets fail on purpose, one has nearly as many tags as S3 allows.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import manage_tags as MT
from . import mark as MARK
from . import unmanaged as U
from .change import adopted_tags
from .check import search_fields, tag_facts
from .sample import ACCOUNT, SampleAws, SampleError, World, _set_tags
from .state import State

BUCKETS = 300
WHERE = ("us-east-1", "us-east-1", "us-west-2", "eu-west-1")
NAMES = ("sales", "app", "video", "sensor", "survey", "crm", "shipping", "helpdesk", "loyalty", "test", "web-shop", "finance", "photo", "partner")
KINDS = ("logs", "exports", "photos", "reports", "archive", "uploads", "backup")
YEARS = (2021, 2022, 2023)
MANAGED = [(project, env) for project in ("crm", "finance", "web-shop") for env in ("dev", "test", "stage", "prod")]
SETUP_FILES = "cf-templates-1x8k2example-us-east-1"
LOGS = "tidewater-logs-us-east-1-example"
TERRAFORM = ("network-state-files", "cluster-state-files", "dns-state-files", "build-artifacts-main")
REFUSED = ("hr-letters", "payroll-2021")            # only rows of the kept list: nothing can be read of them
REGION_OFF = ("cape-town-backup", "af-south-1")
FULL, NO_WRITES, SLOW = "photo-uploads-2021", "crm-reports-2022", "app-photos-2021"


class ManyWorld(World):
    """The second account. The first write to one bucket gets no answer, and isn't made."""

    def __init__(self, now: Any) -> None:
        super().__init__(ACCOUNT, now)
        self._slow = True

    def refuse_denied(self, service: str, region: str, name: str, kw: dict[str, Any]) -> None:
        """The stand-in's own refusals, then one write that gets no answer."""
        super().refuse_denied(service, region, name, kw)
        if self._slow and name == "put_bucket_tagging" and kw.get("Bucket") == SLOW:
            self._slow = False
            raise SampleError("ReadTimeoutError", "Read timeout on the made-up endpoint")


def _day(i: int, year: int) -> datetime:
    return datetime(year, 1 + i % 12, 1 + i % 28, 9, tzinfo=timezone.utc)


def _own_tags(i: int, project: str) -> dict[str, str]:
    """Some have a few of the tags already, as in a real account."""
    return {**({"Owner": ("data-team", "chen-li")[i % 2]} if i % 7 == 0 else {}), **({"Project": project} if i % 11 == 0 else {}),
            **({"Environment": ("dev", "prod")[i % 2]} if i % 5 == 0 else {})}


def build_world(settings: Any, now: Any) -> tuple[ManyWorld, dict[str, Any], dict[str, dict[str, str]]]:
    """(the account, the check that is kept of it, the tags of the buckets Tidewater doesn't manage)."""
    w, managed, others, tags_of = ManyWorld(now), [], [], {}

    def other(name: str, region: str, made: datetime, tags: dict[str, str]) -> None:
        w.add(name, region, made)
        if tags:
            _set_tags(w, name, tags)
        tags_of[name] = tags
        others.append(U.by_tags(name, region, made.date().isoformat(), tags))
    for i, (project, env) in enumerate(MANAGED):
        name = f"{project}-{env}-use1-{'abcdefghjkmn'[i]}{i % 8 + 2}{'pqrstuvwxyza'[i]}{i % 7 + 3}"
        answers = MT.Answers("data-team", project, env if env in settings.environments else settings.environments[0], {})
        req, own = MT.request_for(answers, {}, "us-east-1")
        tags = adopted_tags(settings, ACCOUNT, name, "us-east-1", {}, req, own)[1]
        w.add(name, "us-east-1", _day(i, 2024))
        _set_tags(w, name, tags)
        managed.append({"bucket": name, "region": "us-east-1", "status": "ok", "message": "As the recipe says.", "differences": [],
                        **search_fields(tags), **tag_facts(tags, "us-east-1")})
    other(SETUP_FILES, "us-east-1", _day(3, 2022), {})
    other(LOGS, "us-east-1", _day(5, 2024), {"ManagedBy": MARK.setup_marks(settings)[0]})
    for i, name in enumerate(TERRAFORM):
        other(name, "us-east-1", _day(i, 2024), {"ManagedBy": "terraform"})
    others += [U.row(name, "us-east-1", "2021-04-12", U.REFUSED) for name in REFUSED]
    others.append(U.row(*REGION_OFF, "2022-05-09", U.REGION_OFF))
    names = [(a, f"{a}-{b}-{y}", y) for y in YEARS for b in KINDS for a in NAMES]
    for i, (a, name, year) in enumerate(names[:BUCKETS - len(managed) - len(others)]):
        full = {f"cost-part-{n}": "shared" for n in range(1, 49)} if name == FULL else {}
        other(name, WHERE[i % len(WHERE)], _day(i, year), {**_own_tags(i, a), **full})
    w.buckets[NO_WRITES]["config"]["policy"] = {"Version": "2012-10-17", "Statement": [
        {"Sid": "KeepTags", "Effect": "Deny", "Principal": "*", "Action": "s3:PutBucketTagging", "Resource": f"arn:aws:s3:::{NO_WRITES}"}]}
    result = {"buckets": managed, "errors": [], "managed": len(managed), "unmanaged": others, "unmanaged_skipped": len(others), "clean": True}
    return w, result, tags_of


def build(settings: Any, folder: Path, clock: Any) -> Any:
    """The tool of the second account: made up like the first, with a state folder of its own inside the first's."""
    from .web import BucketsTool
    folder.mkdir(mode=0o700, exist_ok=True)
    # The regions its buckets are in, and storage numbers read as often as S3 is shipped with, so the cost is the real one.
    s = replace(settings, state_dir=str(folder), regions=tuple(dict.fromkeys(WHERE)), stats_refresh_hours=type(settings)().stats_refresh_hours)
    world, result, tags = build_world(s, lambda: datetime.fromtimestamp(clock(), timezone.utc))
    now = datetime.fromtimestamp(clock(), timezone.utc)
    night = now.replace(hour=2, minute=30, second=0, microsecond=0)
    night -= timedelta(days=int(night > now))
    State(folder, clock=night.timestamp).save_check(result)
    state = State(folder, clock=clock)
    state.save_other_tags(tags)
    return BucketsTool(s, SampleAws(world), state, clock=clock)
