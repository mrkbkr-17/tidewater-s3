"""Deleting a bucket that is not empty, holds only old versions, is locked, replicated or still in use: the plan is refused
in plain words that say what to do first, on the command line, in a saved plan's apply and on the console; an empty one
that nothing uses is deleted. All on the stand-in AWS, which refuses as S3 does; no AWS, no network."""

from __future__ import annotations

import json

import pytest
from test_bucket_name_taken import AWS, Calls, new, no_aws, refusal, result, run, sample  # noqa: F401  (fixtures)
from tidewater_s3 import still_in_use as USE
from tidewater_s3.access_points import list_points
from tidewater_s3.apply import apply_plan
from tidewater_s3.change import plan_delete
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.sample import SampleError
from tidewater_s3.web import BucketsTool
from tidewater_toolkit.serve import HttpError, Person

NAME, SOURCE = "made-up-to-delete-2v6c", "made-up-copies-from-8n3e"
REGION = "us-east-1"
PERSON = Person("sam-rivera", "admin")
NOW = {"Key": "reports/a.csv", "VersionId": "v2", "IsLatest": True}
OLD = {"Key": "reports/a.csv", "VersionId": "v1", "IsLatest": False}
MARKER = {"Key": "reports/a.csv", "VersionId": "m1", "IsLatest": True}
UPLOAD = {"Key": "big.bin", "UploadId": "u1"}


def ok(*argv):
    code, out, err = run([*argv, "--json"])
    assert code == 0, (argv, out, err)
    return json.loads(out)


@pytest.fixture
def bucket(sample):
    assert new(NAME, apply=True)[0] == 0
    return sample


def delete(*more):
    return run(["delete", NAME, "--confirm", NAME, "--json", *more])


def refused(sample) -> dict:
    code, out, _ = delete()
    assert code != 0 and NAME in sample.aws.world.buckets
    return refusal(out)


def plan(sample):
    return plan_delete(sample.aws.s3, sample.aws.account_id(), sample.settings, NAME, sample.aws.client)


def make(sample, p):
    return apply_plan(p, sample.aws.s3(REGION), sample.aws.account_id(), confirm=NAME, settings=sample.settings,
                      target_for=sample.aws.client, sleep=lambda s: None)


# ------------------------------------------------------------ nothing in the way

def test_an_empty_bucket_nothing_uses_is_deleted(bucket):
    p = plan(bucket)
    assert [c.operation for c in p.calls] == ["DeleteBucket"] and not any("Could not look" in n for n in p.notes)
    code, out, _ = delete()
    assert code == 0 and result(out)["status"] == "done" and NAME not in bucket.aws.world.buckets


def test_planning_only_reads(bucket, monkeypatch):
    calls = Calls(monkeypatch, bucket)
    plan(bucket)
    assert calls.made and calls.writes() == []


# ------------------------------------------------------------ not empty

@pytest.mark.parametrize("held, says, silent", [
    ({"Versions": [NOW, OLD]}, "objects or earlier versions", "deleted already"),
    ({"Versions": [OLD], "DeleteMarkers": [MARKER]}, "every file in it is deleted already", "unfinished"),
    ({"DeleteMarkers": [MARKER]}, "delete markers left from deleted objects, which a plain list does not show", "earlier versions"),
    ({"Uploads": [UPLOAD]}, "unfinished uploads", "deleted already")])
def test_what_is_in_it_is_said_with_what_to_do(bucket, held, says, silent):
    bucket.aws.world.held[NAME] = held
    problems = refused(bucket)
    assert list(problems) == ["bucket"]
    assert says in problems["bucket"] and "tw-s3 empty" in problems["bucket"] and silent not in problems["bucket"]


def test_more_versions_than_one_page_are_not_called_deleted(bucket):
    bucket.aws.world.held[NAME] = {"Versions": [{**OLD, "VersionId": f"v{i}"} for i in range(1001)]}
    assert "deleted already" not in refused(bucket)["bucket"]


def test_a_bucket_s3_is_emptying_says_wait_not_empty_it_again(bucket):
    ok("empty", NAME, "--apply", "--confirm", NAME)
    bucket.aws.world.held[NAME] = {"Versions": [OLD]}
    said = refused(bucket)["bucket"]
    assert "S3 has been emptying it since" in said and "tw-s3 empty" not in said
    del bucket.aws.world.held[NAME]
    assert delete()[0] == 0


# ------------------------------------------------------------ locked

def test_a_locked_bucket_with_versions_says_the_lock_and_holds(bucket):
    ok("lock", NAME, "--lock-days", "30", "--apply", "--confirm", NAME)
    bucket.aws.world.held[NAME] = {"Versions": [NOW]}
    said = refused(bucket)["bucket"]
    assert "Object lock is on (governance mode, 30 days)" in said and "legal hold" in said and "--object-lock" in said


def test_an_empty_locked_bucket_can_go_and_the_plan_says_why(bucket):
    ok("lock", NAME, "--lock-days", "30", "--apply", "--confirm", NAME)
    assert any("Object lock does not stop this" in n for n in plan(bucket).notes)
    assert delete()[0] == 0 and NAME not in bucket.aws.world.buckets


def test_a_lock_that_cannot_be_read_leaves_the_rest_of_the_words(bucket, monkeypatch):
    from tidewater_s3 import protection

    def denied(*a):
        raise SampleError("AccessDenied")
    monkeypatch.setattr(protection, "read_lock", denied)
    bucket.aws.world.held[NAME] = {"Versions": [NOW]}
    said = refused(bucket)["bucket"]
    assert "tw-s3 empty" in said and "Object lock" not in said


# ------------------------------------------------------------ replicated

@pytest.fixture
def copied(bucket):
    assert new(SOURCE, apply=True)[0] == 0
    ok("replicate", SOURCE, NAME, "--apply", "--confirm", SOURCE)
    return bucket


def test_a_bucket_another_copies_to_is_kept_until_the_copying_ends(copied):
    problems = refused(copied)
    assert list(problems) == ["in_use"]
    assert f"{SOURCE} copies new files to it" in problems["in_use"]
    assert f"tw-s3 replicate {SOURCE} off" in problems["in_use"]
    ok("replicate", SOURCE, "off", "--apply", "--confirm", SOURCE)
    assert delete()[0] == 0


def test_a_paused_rule_does_not_keep_it(copied):
    copied.aws.world.buckets[SOURCE]["config"]["replication"]["Rules"][0]["Status"] = "Disabled"
    assert plan(copied).calls


def test_a_bucket_that_copies_elsewhere_can_go_and_says_the_copies_stay(copied):
    p = plan_delete(copied.aws.s3, copied.aws.account_id(), copied.settings, SOURCE, copied.aws.client)
    assert any(f"It copies new files to {NAME}: the copies already there stay" in n for n in p.notes)


# ------------------------------------------------------------ still in use

def points(sample):
    return [p["name"] for p in list_points(sample.aws.client("s3control", REGION), sample.aws.account_id(), NAME)]


def test_access_points_are_named_with_how_to_remove_them(bucket):
    ok("access-point", NAME, "add", "partners", "--apply")
    point = points(bucket)[0]
    said = refused(bucket)["in_use"]
    assert f"1 access point leads to it: {point}" in said and f"tw-s3 access-point {NAME} remove POINT" in said
    ok("access-point", NAME, "remove", point, "--apply", "--confirm", NAME)
    assert delete()[0] == 0


def test_backups_are_turned_off_first(bucket):
    ok("backup", NAME, "daily", "--apply")
    assert f"tw-s3 backup {NAME} off" in refused(bucket)["in_use"]
    ok("backup", NAME, "off", "--apply", "--confirm", NAME)
    assert delete()[0] == 0


def test_malware_scanning_is_turned_off_first(bucket):
    ok("scan", NAME, "on", "--apply", "--confirm", NAME)
    assert f"tw-s3 scan {NAME} off" in refused(bucket)["in_use"]
    ok("scan", NAME, "off", "--apply", "--confirm", NAME)
    assert delete()[0] == 0


def test_the_access_log_bucket_of_the_settings_is_kept(bucket):
    bucket.settings.access_log_buckets[REGION] = NAME
    said = refused(bucket)["in_use"]
    assert f"send access logs of {REGION} to it" in said and "access_log_buckets" in said


def test_a_multi_region_access_point_is_a_note(bucket):
    bucket.aws.world.multi_region.append({"Name": "everywhere", "Status": "READY",
                                          "Regions": [{"Bucket": NAME, "Region": REGION}]})
    assert any("Multi-Region Access Point everywhere" in n for n in plan(bucket).notes)


def test_everything_in_the_way_is_said_at_once(copied):
    ok("backup", NAME, "daily", "--apply")
    ok("access-point", NAME, "add", "partners", "--apply")
    copied.aws.world.held[NAME] = {"Versions": [NOW]}
    problems = refused(copied)
    assert set(problems) == {"bucket", "in_use"}
    assert all(w in problems["in_use"] for w in ("access point", "AWS Backup", SOURCE))


def test_many_names_are_cut_short():
    assert USE._names([f"b{i}" for i in range(7)]) == "b0, b1, b2, b3, b4 and 2 more"


def test_reads_that_fail_are_said_and_do_not_stop_the_plan(bucket):
    real = bucket.aws.client

    def client(service, region):
        if service in ("s3control", "backup"):
            raise SampleError("AccessDenied")
        return real(service, region)
    p = plan_delete(bucket.aws.s3, bucket.aws.account_id(), bucket.settings, NAME, client)
    note = next(n for n in p.notes if n.startswith("Could not look at"))
    assert "access points" in note and "backups" in note and "replication from" not in note


def test_other_buckets_that_cannot_be_read_are_counted(bucket, monkeypatch):
    real = USE.replication

    def some(client, name, account):
        if name != NAME:
            raise SampleError("AccessDenied")
        return real(client, name, account)
    monkeypatch.setattr(USE, "replication", some)
    others = len([n for n in bucket.aws.world.buckets if n != NAME and not n.endswith("--x-s3")])
    assert any(f"replication of {others} other buckets" in n for n in plan(bucket).notes)


# ------------------------------------------------------------ apply looks again

def test_apply_refuses_what_came_after_the_plan(bucket):
    p = plan(bucket)
    bucket.aws.world.held[NAME] = {"DeleteMarkers": [MARKER]}
    done = make(bucket, p)
    assert done.status == "refused" and "What to do first" in done.message and "tw-s3 empty" in done.message
    del bucket.aws.world.held[NAME]
    ok("backup", NAME, "daily", "--apply")
    done = make(bucket, p)
    assert done.status == "refused" and f"tw-s3 backup {NAME} off" in done.message
    assert NAME in bucket.aws.world.buckets and done.calls == []


def test_s3s_own_refusal_over_access_points_reads_plainly(bucket, monkeypatch):
    ok("access-point", NAME, "add", "partners", "--apply")
    monkeypatch.setattr(USE, "look", lambda *a: USE.InUse())     # the read that would have found it was refused
    p = plan(bucket)
    done = make(bucket, p)
    assert done.status == "failed" and "Access points still lead to the bucket" in done.message
    assert "Nothing was changed" in done.message and "BucketHasAccessPointsAttached" not in done.message


# ------------------------------------------------------------ the stand-in, and the console

@pytest.mark.parametrize("held, code", [({"Versions": [OLD]}, "BucketNotEmpty"), ({"DeleteMarkers": [MARKER]}, "BucketNotEmpty")])
def test_the_stand_in_keeps_a_bucket_with_versions_or_markers(bucket, held, code):
    bucket.aws.world.held[NAME] = held
    with pytest.raises(SampleError) as e:
        bucket.aws.s3(REGION).delete_bucket(Bucket=NAME)
    assert e.value.response["Error"]["Code"] == code


def test_the_console_says_the_same(copied):
    tool = BucketsTool(copied.settings, copied.aws, copied.state)
    body = {"type": "s3_bucket", "action": "delete", "bucket": NAME}
    with pytest.raises(PlanRefused) as e:
        tool.plan(body, PERSON)
    assert f"tw-s3 replicate {SOURCE} off" in e.value.problems["in_use"]
    with pytest.raises(HttpError) as e:
        tool.plan({**body, "refusal": "plain"}, PERSON)
    assert SOURCE in str(e.value)
