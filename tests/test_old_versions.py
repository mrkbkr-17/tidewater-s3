"""Old versions: what they cost a month, oldest first, and the lifecycle rule that would trim them, before it is saved
(tw-s3 old-versions, and the Clean-up plan's line for each bucket).

Runs on made-up listings and the sample, and on Moto in the extra run (TW_S3_TEST_MOTO=1). Offline either way."""

import json
from datetime import datetime, timedelta, timezone

import pytest

from conftest import ACCOUNT, FakeAws
from tidewater_s3 import files as F
from tidewater_s3 import old_versions as O
from tidewater_s3.settings import from_dict
from tidewater_s3.state import State
from tidewater_s3.web import BucketsTool

from test_cli_output_coverage import no_aws, sample  # noqa: F401  (fixtures)
from test_exit_codes import run
from test_next_days import BUCKET, GB, NOW, OWNER, Listing, expire, old, v
from test_s3_round_trip import backend  # noqa: F401  (Moto, or the sample with no network)

SHOP = "shop-prod-use1-w7c2"


class Answer(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class Bucket(Listing):
    """A made-up listing with lifecycle rules; rules: a list, or the error S3 answers with."""

    def __init__(self, *versions, rules=(), page=1000):
        for i, r in enumerate(versions):
            r.setdefault("VersionId", f"v{i}")
        super().__init__(*versions, page=page)
        self.rules = rules

    def list_object_versions(self, Prefix="", **kw):
        kept = self.rows
        self.rows = [r for r in kept if r["Key"].startswith(Prefix)]
        try:
            return super().list_object_versions(**kw)
        finally:
            self.rows = kept

    def get_bucket_versioning(self, Bucket, ExpectedBucketOwner):
        return {"Status": "Enabled"}

    def get_bucket_lifecycle_configuration(self, Bucket, ExpectedBucketOwner):
        assert (Bucket, ExpectedBucketOwner) == (BUCKET, OWNER)
        if isinstance(self.rules, str):
            raise Answer(self.rules)
        if not self.rules:
            raise Answer("NoSuchLifecycleConfiguration")
        return {"Rules": list(self.rules)}


def look(*versions, rules=(), page=1000, prefix="", days=30, **kw):
    return O.look(Bucket(*versions, rules=rules, page=page), BUCKET, OWNER, "us-east-1", prefix, days=days, now=NOW, **kw)


# a was replaced 400 and 100 days ago; b was deleted 10 days ago; c was never replaced.
ROWS = [("a", 100, True), ("a", 400, False), ("a", 500, False), ("c", 900, True)]


def rows():
    return [*(v(k, age, 100 * GB, latest=latest) for k, age, latest in ROWS),
            v("b", 10, marker=True), v("b", 700, 10 * GB, latest=False)]


def test_the_cost_by_age_and_the_oldest_first():
    doc = look(*rows())
    assert (doc["count"], doc["bytes"], doc["file_count"]) == (3, 210 * GB, 2)
    assert doc["monthly_cost"] == pytest.approx(210 * 0.023)
    assert [(r["key"], r["days"]) for r in doc["old_versions"]] == [("a", 400), ("a", 100), ("b", 10)]
    assert [(a["from_days"], a["count"]) for a in doc["by_age"]] == [(365, 1), (90, 1), (30, 0), (7, 1), (0, 0)]
    assert sum(a["monthly_cost"] for a in doc["by_age"]) == pytest.approx(doc["monthly_cost"])
    text = O.text(doc)
    assert "Together: 3 earlier versions, 210.0 GB, $4.83 a month, of 2 files" in text
    assert text.index("a year or more") < text.index("90 days to a year") < text.index("7 to 30 days")


def test_the_rule_that_trims_them_is_shown_and_not_saved():
    doc = look(*rows())
    trim, text = doc["trim"], O.text(doc)
    assert trim["next_run"]["count"] == 2 and trim["in_30_days"]["count"] == 3 and trim["in_30_days_now"]["count"] == 0
    assert "on the bucket now: none, so earlier versions stay" in text
    assert "A rule that trims them: all files: earlier versions are removed after 30 days" in text
    assert "At S3's next daily run it removes 2 earlier versions, 200.0 GB, $4.60 a month." in text
    assert "gone for good" in text and "Nothing was changed." in text
    assert text.endswith(f"tw-s3 storage {BUCKET} --old-version-days 30")


def test_rules_there_already_are_compared():
    doc = look(*rows(), rules=[expire(400), old(30)])
    assert not doc["trim"]["trims_more"] and len(doc["rules_now"]) == 1
    text = O.text(doc)
    assert "In the next 30 days they remove 3 earlier versions" in text and "A rule of 30 days removes no more than that." in text
    assert "tw-s3 storage" not in text
    sooner = look(*rows(), rules=[old(30)], days=5)      # the same three in 30 days, but one of them at once
    assert sooner["trim"]["trims_more"] and sooner["trim"]["next_run"]["count"] == 3


def test_a_rule_for_a_folder_one_that_keeps_some_and_one_switched_off():
    two = [v("a", 100), v("a", 200, latest=False), v("x/a", 100), v("x/a", 200, latest=False)]
    folder = {**old(30), "Filter": {"Prefix": "x/"}}
    assert look(*two, rules=[folder])["trim"]["in_30_days_now"]["count"] == 1
    assert look(*two, rules=[old(30, NewerNoncurrentVersions=1)])["trim"]["in_30_days_now"]["count"] == 0
    off = look(*two, rules=[{**old(30), "Status": "Disabled"}])
    assert off["rules_now"] == [] and off["trim"]["trims_more"]


def test_rules_that_may_not_be_read_are_said_not_taken_as_none():
    doc = look(*rows(), rules="AccessDenied")
    assert doc["rules_now"] is None and doc["trim"]["in_30_days_now"] is None
    assert "not known, as your sign-in may not read them (s3:GetLifecycleConfiguration)" in O.text(doc)
    with pytest.raises(Answer):
        look(*rows(), rules="InternalError")


def test_a_folder_the_limit_and_the_pages():
    many = [v(f"f/{i}", 5, latest=True) for i in range(6)] + [v(f"f/{i}", 50 + i, latest=False) for i in range(6)]
    doc = look(*many, *rows(), prefix="f", limit=2, days=1)
    assert doc["prefix"] == "f/" and doc["count"] == 6 and doc["more"] and len(doc["old_versions"]) == 2
    assert "these numbers are for this folder only" in O.text(doc, 2) and "The oldest 2:" in O.text(doc, 2)
    for page in (1, 2, 5):
        assert look(*many, *rows(), page=page) == look(*many, *rows())


def test_small_files_and_early_delete_fees():
    doc = look(v("a", 5), v("a", 10, 1000, "GLACIER_IR", latest=False), days=1)
    assert doc["monthly_cost"] > 0 and "under $0.01 a month" in O.text(doc)        # charged as 128 KB, never $0
    dear = look(v("a", 5), v("a", 10, 1000 * GB, "GLACIER", latest=False), days=1)
    assert dear["trim"]["early_delete_cost"] > 5 and "Early-delete fees for that: at least $" in O.text(dear)


def test_no_old_versions_and_too_many(monkeypatch):
    text = O.text(look(v("a", 5)))
    assert "none: nothing is paid for earlier versions" in text and "removes nothing that is an earlier version now" in text
    monkeypatch.setattr("tidewater_s3.next_days.MAX_PAGES", 1)
    doc = look(*rows(), page=3)
    assert doc["cut"] and "the real numbers are higher" in O.text(doc)


@pytest.mark.parametrize("kw", [{"limit": 0}, {"limit": 1001}, {"days": 0}, {"days": 3651}])
def test_numbers_out_of_range_are_refused(kw):
    with pytest.raises(F.FilesRefused, match="from 1 to"):
        look(*rows(), **kw)


# ------------------------------------------------------------ the command and the page

def test_the_command_on_made_up_files(sample):  # noqa: F811
    code, out, _ = run(["old-versions", SHOP, "--days", "1", "--sample"], sample.aws)
    assert code == 0 and "notes/plan.md" in out and f"tw-s3 storage {SHOP} --old-version-days 1" in out
    code, out, _ = run(["old-versions", SHOP, "reports/", "--sample", "--json"], sample.aws)
    doc = json.loads(out)
    assert code == 0 and doc["count"] == 0 and doc["prefix"] == "reports/" and doc["rules_now"]
    assert run(["old-versions", SHOP, "--days", "0", "--sample"], sample.aws)[0] == 1


def test_the_clean_up_plan_names_the_buckets_that_cost_the_most(tmp_path):
    tool = BucketsTool(from_dict({"regions": ["us-east-1"], "access_log_buckets": {"us-east-1": "demo-access-logs"}}),
                       FakeAws(), State(tmp_path))
    per = {f"demo-{i}": {"old_versions": {"bytes": i * 100 * GB, "dollars": i * 2.3}} for i in range(1, 11)}
    per["gone"] = {"old_versions": {"bytes": GB, "dollars": 99.0}}
    tool.state.save_lens_report({"day": "2026-12-18", "per_bucket": per, "buckets": sorted(per)})
    facts = tool._old_versions_facts([{"bucket": b, "status": "ok"} for b in per if b != "gone"] + [{"bucket": "gone", "status": "missing"}])
    assert [f["label"] for f in facts[:2]] == ["Earlier versions in demo-10", "Earlier versions in demo-9"]
    assert "$23 a month" in facts[0]["value"] and "tw-s3 old-versions demo-10" in json.dumps(facts[0])
    assert facts[-1]["value"].startswith("2 more buckets") and "gone" not in json.dumps(facts)


def test_a_real_listing_and_rule_are_read(backend):  # noqa: F811
    """S3's own answers: versions, a delete marker and the rules, on Moto or the sample."""
    if backend is None:
        import boto3
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        client.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
        owner = boto3.client("sts", region_name="us-east-1").get_caller_identity()["Account"]
    else:
        client, owner = F.SampleFilesAccess(ACCOUNT, [BUCKET], datetime.now(timezone.utc)).client("s3", "us-east-1"), ACCOUNT
        client.files.clear()
    for body in (b"one", b"two"):
        client.put_object(Bucket=BUCKET, Key="a", Body=body)
    client.put_object(Bucket=BUCKET, Key="b", Body=b"gone")
    client.delete_object(Bucket=BUCKET, Key="b")
    later = datetime.now(timezone.utc) + timedelta(days=40)
    doc = O.look(client, BUCKET, owner, "us-east-1", days=30, now=later)
    assert (doc["count"], doc["bytes"], doc["rules_now"], doc["trim"]["next_run"]["count"]) == (2, 7, [], 2)
    rule = {"Rules": [O.trim_rule(30)]}                  # the rule shown is one S3 takes
    if backend is None:
        client.put_bucket_lifecycle_configuration(Bucket=BUCKET, LifecycleConfiguration=rule)
    else:
        client.lifecycle[BUCKET] = rule
    assert O.look(client, BUCKET, owner, "us-east-1", days=30, now=later)["trim"]["trims_more"] is False
