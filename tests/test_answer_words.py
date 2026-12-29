"""What the pages say of an apply (answer_words.py), beside the command line's sentences. Sample mode's made-up account; no AWS calls."""

from __future__ import annotations

import shutil

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError, ReadTimeoutError
from tidewater_s3 import answer_words as ANSWER
from tidewater_s3 import manage_run as RUN
from tidewater_s3 import undo as UNDO
from tidewater_s3.apply import ApplyResult

from test_change_certainty import CHANGE, LIMIT, answer_with, make_plan, set_tags, tags_of
from test_partial_failure_replay import CHEN, NEW, apply, made, no_aws, plan  # noqa: F401
from test_plan_tamper import resealed

CHANGED = "Something else just changed this bucket's tags, so Tidewater left them alone. Check the changes again, then confirm."
LOST = "Tidewater lost the connection to AWS. The change may have been made. Look at the bucket before you try again."
EXPRESS = {**NEW, "kind": "express", "zone": "use1-az4"}


def test_tags_changed_meanwhile(made):  # noqa: F811
    sm, aws, tool = made()
    doc, reads = plan(tool, LIMIT), []

    def read(real, **k):
        reads.append(1)
        if len(reads) == 2:     # after the comparison, before the write
            set_tags(sm, CHEN, {**tags_of(sm, CHEN), "Added": "by hand"})
        return real(**k)
    answer_with(aws, "get_bucket_tagging", read)
    answer = apply(tool, doc)
    assert (answer["status"], answer["message"]) == ("failed", CHANGED)
    assert "were not written over" in answer["result"]["message"]       # the command line's words, as the undo note has them
    assert any(a.get("details") == CHANGED for a in tool.state.activity())


@pytest.mark.parametrize("error, words", [
    (ReadTimeoutError(endpoint_url="https://made-up"), LOST), (EndpointConnectionError(endpoint_url="https://made-up"), LOST),
    (ClientError({"Error": {"Code": "InternalError"}, "ResponseMetadata": {"HTTPStatusCode": 500}}, "PutBucketTagging"), None)],
    ids=["no answer", "not reached", "an error inside AWS"])
def test_only_a_lost_connection_is_called_one(made, error, words):  # noqa: F811
    """An error inside AWS is an answer: the page then shows the result's own message."""
    _sm, aws, tool = made()
    doc = plan(tool, CHANGE)

    def fails(_real, **_k):
        raise error
    answer_with(aws, "put_bucket_tagging", fails)
    answer = apply(tool, doc)
    assert answer["status"] == "failed" and answer.get("message") == words


def test_a_plan_file_that_says_too_little_and_a_bucket_not_managed(made):  # noqa: F811
    sm, aws, tool = made()
    doc = plan(tool, LIMIT)["plan"]
    assert ANSWER.answer(make_plan(sm, aws, resealed(doc, before={}))) == (
        "Tidewater can't tell how this bucket was before, so nothing was changed. Check the changes again, then confirm.")
    set_tags(sm, CHEN, {"Team": "somebody else"})
    assert ANSWER.answer(make_plan(sm, aws, resealed(doc, before={**doc["before"], "tags": {"Team": "somebody else"}}))) == (
        "Tidewater doesn't manage this bucket, so nothing was changed. Choose it in Settings > Amazon S3 first.")


@pytest.mark.parametrize("fields", [NEW, EXPRESS], ids=["ordinary", "high-speed"])
def test_a_name_that_is_there(made, fields):  # noqa: F811
    sm, aws, tool = made()
    doc = plan(tool, {"action": "create", "fields": fields})
    assert make_plan(sm, aws, doc["plan"]).status == "done"
    shutil.rmtree(UNDO.folder_for(sm.settings.state_dir))       # nothing says that this plan made it
    answer = apply(tool, doc)
    assert (answer["status"], answer["message"]) == ("refused", "A bucket with this name already exists. Choose another name.")


def test_a_high_speed_bucket_is_deleted_or_still_shown(made):  # noqa: F811
    sm, aws, tool = made()
    doc = plan(tool, {"action": "create", "fields": EXPRESS})["plan"]
    assert make_plan(sm, aws, doc).status == "done"
    gone, kept = plan(tool, {"action": "delete", "bucket": doc["bucket"]})["plan"], aws.client
    answer_with(aws, "delete_bucket", lambda _real, **_k: {})     # accepted, and the bucket stays
    assert ANSWER.answer(make_plan(sm, aws, gone)) == "AWS accepted the delete, but still shows the bucket. Look again in a few minutes."
    aws.client = kept
    shutil.rmtree(UNDO.folder_for(sm.settings.state_dir))
    assert ANSWER.answer(make_plan(sm, aws, gone)) == "The bucket is deleted."


@pytest.mark.parametrize("tail", ANSWER.NOT_KEPT)
def test_a_note_that_could_not_be_kept_is_still_said(tail):
    result = ApplyResult("b", "us-east-1", "done", f"Deleted.{tail} be kept.", kind=ANSWER.DELETED)
    assert ANSWER.answer(result) == f"The bucket is deleted.{tail} be kept."


@pytest.mark.parametrize("call, problem", [
    ({"error": "TagsChanged"}, RUN.CHANGED), ({"error": "ReadTimeoutError", "unknown": True}, RUN.LOST),
    ({"error": "InternalError"}, RUN.NO_ANSWER_WRITING)])
def test_several_buckets_give_the_same_reasons(call, problem):
    result = {"status": "failed", "calls": [{"operation": "PutBucketTagging", "ok": False, **call}]}
    assert RUN.Work(None, None, None, None, None)._outcome(None, result, "us-east-1") == problem
    assert problem is RUN.NO_ANSWER_WRITING or (CHANGED + LOST).startswith(problem[0].replace("’", "'")) or problem[0] in LOST
