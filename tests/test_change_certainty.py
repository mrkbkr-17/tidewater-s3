"""A change never says more than it knows: a tag that should be gone is looked for, a lost answer is never "nothing was changed", an
old undo note does not give a later bucket away, a plan file made by hand meets the ManagedBy tag, a tag added at the last moment is
not written over, and a delete is "deleted" once S3 no longer shows the bucket. Sample mode's made-up account; no AWS calls."""

from __future__ import annotations

import copy
import json
import shutil
from datetime import timedelta

import pytest
from tidewater_s3 import undo as UNDO
from tidewater_s3.apply import apply_plan
from tidewater_s3.plan import Plan
from tidewater_s3.sample import ACCOUNT

from test_partial_failure_replay import CAMPAIGNS, CHEN, NEW, failed_half_way, made, no_aws, notes, plan, run  # noqa: F401
from test_plan_tamper import resealed

STOP = {"action": "stop-managing", "bucket": CAMPAIGNS}
LIMIT = {"action": "limit", "bucket": CHEN, "fields": {"limit_gb": "50"}}
CHANGE = {"action": "change", "bucket": CHEN, "fields": {"description": "Made-up"}}


def make_plan(sm, aws, doc, sleep=lambda _s: None):
    """Apply the plan straight, without the waits."""
    p = doc if isinstance(doc, Plan) else Plan.from_dict(doc)
    return apply_plan(p, aws.s3(p.region), ACCOUNT, sleep=sleep, confirm=p.bucket, settings=sm.settings,
                      target_for=aws.client, kms_for=lambda r: aws.client("kms", r))


def answer_with(aws, method, instead):
    """instead(real, **parameters) answers every call of this name."""
    real = aws.client

    def client(service, region):
        inner = real(service, region)

        class Other:
            def __getattr__(self, name):
                fn = getattr(inner, name)
                return (lambda **k: instead(fn, **k)) if name == method else fn
        return Other()
    aws.client = client


def tags_of(sm, bucket):
    return {t["Key"]: t["Value"] for t in sm.aws.world.buckets[bucket]["config"]["tagging"]["TagSet"]}


def set_tags(sm, bucket, tags):
    sm.aws.world.buckets[bucket]["config"]["tagging"] = {"TagSet": [{"Key": k, "Value": v} for k, v in tags.items()]}


# ------------------------------------------------------------ tags that should be gone

def test_tags_that_stay_are_never_called_done(made):
    sm, aws, tool = made()
    doc = plan(tool, STOP)["plan"]
    answer_with(aws, "put_bucket_tagging", lambda _real, **_k: {})        # accepted, and the old tags stay
    result = make_plan(sm, aws, doc)
    assert result.status == "differs" and "tag ManagedBy" in result.message
    assert {"setting": "tag ManagedBy", "expected": None, "found": tags_of(sm, CAMPAIGNS)["ManagedBy"]} in result.differences


def test_tags_s3_shows_late_are_waited_for(made):
    sm, aws, tool = made()
    doc, old, waits, late = plan(tool, STOP)["plan"], copy.deepcopy(tags_of(sm, CAMPAIGNS)), [], [0]

    def read(real, **k):
        if "ManagedBy" in tags_of(sm, CAMPAIGNS) or late[0]:
            return real(**k)
        late[0] = 1             # the first look after the write still shows the old tags
        return {"TagSet": [{"Key": k, "Value": v} for k, v in old.items()]}
    answer_with(aws, "get_bucket_tagging", read)
    result = make_plan(sm, aws, doc, sleep=waits.append)
    assert result.status == "done" and waits == [1.5], result.message


# ------------------------------------------------------------ a lost answer

def test_a_lost_answer_then_no_connection_never_says_nothing_was_changed(made):
    from botocore.exceptions import ConnectTimeoutError
    sm, aws, tool = made()
    doc = plan(tool, LIMIT)["plan"]

    def lost(real, **k):
        real(**k)               # the first try arrived; botocore raises only the last one's error
        raise ConnectTimeoutError(endpoint_url="https://s3.invalid")
    answer_with(aws, "put_bucket_tagging", lost)
    result = make_plan(sm, aws, doc)
    assert result.status == "failed" and "may or may not have been made" in result.message
    assert "Nothing was changed" not in result.message
    note = json.loads(notes(sm)[-1].read_text())
    assert note["calls"][0]["made"] == "unknown" and UNDO.NOTHING not in note["undo"]


# ------------------------------------------------------------ an old note of a creation that stopped

def half_made(made, case="create"):
    """A bucket whose creation stopped after its first call."""
    sm, aws, tool, _before, doc, _answer = failed_half_way(made, case, 2)
    return sm, aws, tool, doc["bucket"], sm.aws.world.buckets[doc["bucket"]]


def test_a_half_made_bucket_is_deleted_by_its_note(made):
    sm, aws, _tool, name, _bucket = half_made(made)
    code, text = run(["delete", name, "--confirm", name], aws)
    assert code == 0 and name not in sm.aws.world.buckets, text


@pytest.mark.parametrize("other", ["made later", "tagged by somebody"])
def test_an_old_note_does_not_give_a_later_bucket_away(made, other):
    sm, aws, _tool, name, bucket = half_made(made)
    if other == "made later":
        bucket["created"] += timedelta(hours=2)
    else:
        set_tags(sm, name, {"Team": "somebody else"})
    code, text = run(["delete", name, "--confirm", name], aws)
    assert code != 0 and "deletes only buckets it manages" in text and name in sm.aws.world.buckets


# ------------------------------------------------------------ a plan file made by hand

@pytest.mark.parametrize("body", [CHANGE, LIMIT], ids=["change", "limit"])
def test_a_plan_made_by_hand_does_not_reach_an_unmanaged_bucket(made, body):
    sm, aws, tool = made()
    doc = plan(tool, body)["plan"]
    tags = {"Team": "somebody else"}
    set_tags(sm, doc["bucket"], tags)
    result = make_plan(sm, aws, resealed(doc, before={**doc["before"], "tags": tags}))
    assert result.status == "refused" and "does not manage the bucket" in result.message, result.message
    assert tags_of(sm, doc["bucket"]) == tags and aws.writes() == []


def test_a_plan_that_does_not_say_how_the_bucket_was_is_refused(made):
    sm, aws, tool = made()
    doc = plan(tool, LIMIT)["plan"]
    result = make_plan(sm, aws, resealed(doc, before={}))
    assert result.status == "refused" and "does not say how the bucket was" in result.message, result.message
    assert aws.writes() == []


# ------------------------------------------------------------ a tag added at the last moment

def test_a_tag_added_just_before_the_write_is_kept(made):
    sm, aws, tool = made()
    doc, reads = plan(tool, LIMIT)["plan"], []

    def read(real, **k):
        reads.append(1)
        if len(reads) == 2:     # after the comparison, before the write
            set_tags(sm, CHEN, {**tags_of(sm, CHEN), "Added": "by hand"})
        return real(**k)
    answer_with(aws, "get_bucket_tagging", read)
    result = make_plan(sm, aws, doc)
    assert result.status == "failed" and "were not written over" in result.message and "Nothing was changed" in result.message
    assert tags_of(sm, CHEN)["Added"] == "by hand" and aws.writes() == []


# ------------------------------------------------------------ deleting a high-speed bucket

def test_a_high_speed_bucket_is_deleted_only_once_s3_no_longer_shows_it(made):
    sm, aws, tool = made()
    doc = plan(tool, {"action": "create", "fields": {**NEW, "kind": "express", "zone": "use1-az4"}})["plan"]
    assert make_plan(sm, aws, doc).status == "done"
    gone = plan(tool, {"action": "delete", "bucket": doc["bucket"]})["plan"]
    kept = aws.client
    answer_with(aws, "delete_bucket", lambda _real, **_k: {})     # accepted, and the bucket stays
    result = make_plan(sm, aws, gone)
    assert result.status == "failed" and "still shows the bucket" in result.message
    aws.client = kept
    shutil.rmtree(UNDO.folder_for(sm.settings.state_dir))
    result = make_plan(sm, aws, gone)
    assert result.status == "done" and "confirms the bucket is gone" in result.message, result.message
