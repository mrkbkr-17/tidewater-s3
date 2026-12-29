"""Uploads stopped half-way leave parts: the listing, the cost and the bucket's clean-up rule say so plainly.

Runs on made-up answers and the sample, and on Moto in the extra run (TW_S3_TEST_MOTO=1). Offline either way."""

import json
from datetime import datetime, timedelta, timezone

import boto3
import pytest
from botocore.stub import Stubber

from conftest import ACCOUNT, FakeAws
from tidewater_s3 import files as F
from tidewater_s3 import uploads as U
from tidewater_s3.sample import SampleError
from tidewater_s3.settings import from_dict
from tidewater_s3.state import State
from tidewater_s3.web import BucketsTool

from test_cli_output_coverage import no_aws, sample  # noqa: F401  (fixtures)
from test_exit_codes import run
from test_multipart_resume import BUCKET, GB, MOTO, NOW, Listed, backend, place, upload  # noqa: F401  (fixtures)

SHOP = "shop-prod-use1-w7c2"
NO_RULE = "No rule on this bucket clears unfinished uploads: parts stay, and are charged, until someone clears them."


def rule(days, prefix="", status="Enabled", ident="clear"):
    return {"ID": ident, "Status": status, "Filter": {"Prefix": prefix}, "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": days}}


class Ruled(Listed):
    """Uploads as S3 lists them, with lifecycle rules: a list, or the error S3 answers with."""

    def __init__(self, uploads, parts, rules=()):
        super().__init__(uploads, parts)
        self.rules = rules

    def get_bucket_lifecycle_configuration(self, Bucket, ExpectedBucketOwner):
        assert (Bucket, ExpectedBucketOwner) == (BUCKET, ACCOUNT)
        if isinstance(self.rules, str):
            raise SampleError(self.rules)
        if not self.rules:
            raise SampleError("NoSuchLifecycleConfiguration")
        return {"Rules": list(self.rules)}


def look(uploads, rules=(), parts=None, **kw):
    doc = U.list_uploads(Ruled(uploads, parts or {u["UploadId"]: [GB] for u in uploads}, rules), BUCKET, ACCOUNT, "us-east-1", now=NOW, **kw)
    return doc, U.uploads_text(doc, kw.get("limit", U.DEFAULT_LIMIT))


def by_id(doc):
    return {u["upload_id"]: (u["clears_at"], u["overdue"]) for u in doc["uploads"]}


# ------------------------------------------------------------------------------------------------ the bucket's rule

def test_each_upload_says_when_the_rule_clears_it():
    # Started at noon: S3 acts at the first midnight UTC after the days are over, counted from the start.
    doc, text = look([upload(1, days=1), upload(2, days=10)], [rule(7)])
    assert by_id(doc) == {"u1": (F._iso(datetime(2026, 12, 26, tzinfo=timezone.utc)), False),
                          "u2": (F._iso(datetime(2026, 12, 17, tzinfo=timezone.utc)), True)}
    assert "cleared from 2026-12-2" in text and "due to be cleared at S3's next daily run" in text
    assert "Rule that clears unfinished uploads: all files, 7 days after the upload started (rule clear)." in text
    assert "a rule clears that one too" in text and "No rule" not in text


@pytest.mark.parametrize("rules", [(), [rule(7, status="Disabled")],
                                   [{"ID": "tmp", "Status": "Enabled", "Filter": {"Prefix": ""}, "Expiration": {"Days": 1}}]])
def test_no_rule_that_clears_them_is_said_with_what_to_do(rules):
    """None at all, one switched off, and one that only expires files (S3 leaves parts alone then)."""
    doc, text = look([upload(1)], rules)
    assert doc["rules_now"] == [] and by_id(doc) == {"u1": (None, False)}
    assert ", no rule clears it" in text and NO_RULE in text
    assert "tw-s3 check --fix-plan" in text and "S3 console" in text


def test_a_rule_for_a_folder_leaves_the_others():
    # The names are 1.bin and 2.bin: a rule's prefix is the start of a name.
    doc, text = look([upload(1), upload(2)], [rule(30, "1")])
    assert by_id(doc)["u1"][0] and by_id(doc)["u2"] == (None, False)
    assert "No rule covers 1 of the uploads listed" in text and "tw-s3 check --fix-plan" in text


def test_the_soonest_of_several_rules_counts_and_an_old_style_rule_is_read():
    old = {"ID": "old", "Status": "Enabled", "Prefix": "1", "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 3}}
    doc, _ = look([upload(1, days=1), upload(2, days=1)], [rule(7), old])
    assert by_id(doc)["u1"][0] < by_id(doc)["u2"][0]
    assert len(doc["rules_now"]) == 2


def test_rules_that_may_not_be_read_are_said_not_taken_as_none():
    doc, text = look([upload(1)], "AccessDenied")
    assert doc["rules_now"] is None and by_id(doc) == {"u1": (None, False)}
    assert "is not known" in text and "s3:GetLifecycleConfiguration" in text
    assert "no rule clears it" not in text and NO_RULE not in text


def test_another_error_on_the_rules_is_not_hidden():
    with pytest.raises(SampleError):
        look([upload(1)], "InternalError")


def test_nothing_left_behind_still_names_a_missing_rule():
    _, text = look([])
    assert "none: no parts are left behind to pay for" in text and NO_RULE in text
    _, text = look([], [rule(7)])
    assert "7 days after the upload started" in text and "No rule" not in text


# ------------------------------------------------------------------------------------------------ the cost

def test_sizes_that_cannot_be_read_are_never_a_cost_of_zero():
    _, text = look([upload(1)], [rule(7)], {"u1": SampleError("AccessDenied")})
    assert "Together: 1 upload, size and cost not known." in text and "$0" not in text


def test_a_class_without_a_price_is_never_a_cost_of_zero():
    _, text = look([upload(1, "SOMETHING_NEW")], [rule(7)])
    assert "$0" not in text and "Together: 1 upload, 1.0 GB, cost not known at list prices" in text


def test_past_the_limit_a_bigger_one_may_be_missing():
    doc, text = look([upload(1), upload(2)], [rule(7)], limit=1)
    assert doc["more"] and "S3 lists them by name, so a bigger one may be among those" in text


# ------------------------------------------------------------------------------------------------ S3's own answers

def test_a_directory_bucket_goes_on_without_an_upload_marker():
    client = boto3.client("s3", region_name="us-east-1", aws_access_key_id="example", aws_secret_access_key="example")
    stub, own = Stubber(client), {"Bucket": BUCKET, "ExpectedBucketOwner": ACCOUNT, "MaxUploads": F.PAGE_MAX}
    stub.add_response("list_multipart_uploads", {"IsTruncated": True, "NextKeyMarker": "token",
                                                 "Uploads": [{"Key": "a", "UploadId": "1"}]}, own)
    stub.add_response("list_multipart_uploads", {"IsTruncated": False, "Uploads": [{"Key": "b", "UploadId": "2"}]},
                      {**own, "KeyMarker": "token"})
    with stub:
        assert [u["Key"] for u in F.unfinished_uploads(client, BUCKET, ACCOUNT)] == ["a", "b"]
        stub.assert_no_pending_responses()


def test_from_the_cut_to_cleared(place):  # noqa: F811
    """An upload is cut, listed with no rule, then with one, cleared, and gone from the list; the file never appears."""
    code, _, err = place.cut(3)
    assert code == 1 and "cost storage until" in err and "when a rule clears them" in err
    assert NO_RULE in place.run("uploads", BUCKET)[1]
    config = {"Rules": [rule(7)]}
    if MOTO:
        place.raw.put_bucket_lifecycle_configuration(Bucket=BUCKET, LifecycleConfiguration=config)
    else:
        place.raw.lifecycle[BUCKET] = config
    code, out, _ = place.run("uploads", BUCKET, "--json")
    [left] = json.loads(out)["uploads"]
    started = datetime.fromisoformat(left["started_at"].replace("Z", "+00:00"))
    clears = datetime.fromisoformat(left["clears_at"].replace("Z", "+00:00"))
    assert code == 0 and timedelta(days=7) <= clears - started <= timedelta(days=8)
    assert MOTO or not left["overdue"]      # Moto says every upload started in 2010
    place.raw.abort_multipart_upload(Bucket=BUCKET, Key=left["key"], UploadId=left["upload_id"])
    assert "none: no parts are left behind to pay for" in place.run("uploads", BUCKET)[1]
    assert not place.raw.list_objects_v2(Bucket=BUCKET).get("Contents") or not MOTO      # the sample has its own files


# ------------------------------------------------------------------------------------------------ sample and console

def test_the_sample_shows_the_rule_and_the_day(sample):  # noqa: F811
    code, out, _ = run(["uploads", SHOP, "--sample"], sample.aws)
    assert code == 0 and "cleared from " in out and "Rule that clears unfinished uploads: all files" in out


def test_the_clean_up_plan_names_the_buckets_with_unfinished_uploads(tmp_path):
    tool = BucketsTool(from_dict({"regions": ["us-east-1"], "access_log_buckets": {"us-east-1": "demo-access-logs"}}),
                       FakeAws(), State(tmp_path))
    per = {f"demo-{i}": {"unfinished_uploads": {"bytes": i * 100 * GB, "dollars": i * 2.3}} for i in range(1, 4)}
    per["demo-0"] = {"old_versions": {"bytes": GB, "dollars": 1.0}}
    tool.state.save_lens_report({"day": "2026-12-18", "per_bucket": per, "buckets": sorted(per)})
    facts = tool._uploads_facts([{"bucket": b, "status": "ok"} for b in per])
    assert [f["label"] for f in facts] == [f"Unfinished uploads in demo-{i}" for i in (3, 2, 1)]
    assert "a month" in facts[0]["value"] and "tw-s3 uploads demo-3" in json.dumps(facts[0])
