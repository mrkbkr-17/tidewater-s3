"""A lifecycle plan says what moves or expires in the next 30 days and the money, before it is saved: upper limits from the
sizes kept each day, and a count file by file with --count-files.

Runs on the sample's made-up account, and on Moto in the extra run (TW_S3_TEST_MOTO=1). Offline either way."""

import random
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from tidewater_s3 import files as F
from tidewater_s3 import next_days as N
from tidewater_s3.plan import Call, Plan
from tidewater_s3.recipe import BucketRequest, build_plan, lifecycle_summary
from tidewater_s3.settings import Settings

from test_cli_output_coverage import no_aws, sample  # noqa: F401  (fixtures)
from test_exit_codes import run
from test_s3_round_trip import backend  # noqa: F401  (Moto, or the sample with no network)

NOW = datetime(2026, 12, 19, 12, tzinfo=timezone.utc)
TODAY = NOW.date()
GB = 1024 ** 3
BUCKET = "crm-dev-use1-a7f3"
OWNER = "111122223333"
SHOP = "shop-prod-use1-w7c2"


def expire(days, where=""):
    return {"ID": f"expire {where}", "Status": "Enabled", "Filter": {"Prefix": where}, "Expiration": {"Days": days}}


def old(days, **more):
    return {"ID": "old", "Status": "Enabled", "Filter": {"Prefix": ""},
            "NoncurrentVersionExpiration": {"NoncurrentDays": days, **more}}


def move(*steps, where="", **more):
    return {"ID": f"move {where}", "Status": "Enabled", "Filter": {"Prefix": where},
            "Transitions": [{"StorageClass": c, "Days": d} for c, d in steps], **more}


def plan(*rules, before=(), action="change", versioning="Enabled", lock=None, small=False):
    was = {"lifecycle": lifecycle_summary(list(before)), "versioning": versioning, **({"small_files_move": True} if small else {})}
    after = {"lifecycle": lifecycle_summary(list(rules)), "versioning": versioning, **({"object_lock": lock} if lock else {})}
    call = Call("PutBucketLifecycleConfiguration", {"Bucket": BUCKET, "LifecycleConfiguration": {"Rules": list(rules)}}, "rules")
    return Plan(BUCKET, "us-east-1", OWNER, {}, (call,), after, action=action, before=was)


def v(key, age, size=GB, cls="STANDARD", latest=True, marker=False):
    return {"Key": key, "LastModified": NOW - timedelta(days=age), "IsLatest": latest, "marker": marker,
            **({} if marker else {"Size": size, "StorageClass": cls})}


class Listing:
    """list_object_versions over made-up versions, a few a page."""

    def __init__(self, *versions, page=1000):
        self.rows, self.page, self.calls = sorted(versions, key=lambda r: (r["Key"], -r["LastModified"].timestamp())), page, 0

    def list_object_versions(self, Bucket, MaxKeys, ExpectedBucketOwner, KeyMarker="", VersionIdMarker="0"):
        assert (Bucket, ExpectedBucketOwner) == (BUCKET, OWNER)
        self.calls += 1
        at = int(VersionIdMarker)
        rows, end = self.rows[at:at + self.page], at + self.page
        out = {"Versions": [r for r in rows if not r["marker"]], "DeleteMarkers": [r for r in rows if r["marker"]],
               "IsTruncated": end < len(self.rows)}
        return {**out, "NextKeyMarker": rows[-1]["Key"], "NextVersionIdMarker": str(end)} if out["IsTruncated"] else out


def count(p, *versions, **kw):
    return N.count(p, Listing(*versions, **kw), OWNER, NOW)


def days(*sizes, objects=1000, last=TODAY - timedelta(days=1)):
    """A history whose newest day is last; sizes in GB, oldest first."""
    return {"buckets": {BUCKET: {"days": {(last - timedelta(days=len(sizes) - 1 - i)).isoformat(): [gb, objects, 0.0]
                                          for i, gb in enumerate(sizes)}}}}


# ------------------------------------------------------------ the count

def test_files_that_move_with_the_fee_and_the_saving():
    lines = count(plan(move(("STANDARD_IA", 30))), v("a", 100, 100 * GB), v("b", 5, 100 * GB), v("c", 100, 1000))
    assert lines[0] == "In the next 30 days: 2 files (200.0 GB) move to Standard-IA."       # b turns 30 in time; c is too small
    assert lines[1] == "Spent once: less than a cent for the moves. What storage costs then goes down by $2.10 a month."
    assert lines[2] == "With the rules as they are now, in the same days: nothing moves or expires."
    assert "3 versions, listed and not opened" in lines[-1]


def test_the_window_ends_after_thirty_days():
    # Written at noon: S3 acts at the midnight after the days are over, so age 0 is one day too late for 30 days.
    assert "1 file " in count(plan(expire(30)), v("a", 1), v("b", 0))[0]
    assert "nothing that is in the bucket now" in count(plan(expire(90)), v("a", 59))[0]
    assert "1 file " in count(plan(expire(90)), v("a", 61))[0]


def test_an_expired_file_is_charged_until_its_old_version_goes():
    [first, money, stays, *_] = count(plan(expire(10), old(60)), v("a", 20, 100 * GB))
    assert first == "In the next 30 days: 1 file (100.0 GB) expires."
    assert money == "Nothing is charged for this. Storage then costs the same as today."
    assert stays.startswith("A file that expires stays as an earlier version")
    [first, money, *_] = count(plan(expire(10), old(7)), v("a", 20, 100 * GB))
    assert first.endswith("1 file (100.0 GB) expires; 1 earlier version (100.0 GB) is removed for good.")
    assert money == "Nothing is charged for this. What storage costs then goes down by $2.30 a month."


def test_without_versioning_an_expired_file_is_gone_at_once():
    lines = count(plan(expire(10), versioning=None), v("a", 20, 100 * GB))
    assert "goes down by $2.30" in lines[1] and not any("stays as an earlier version" in line for line in lines)


def test_old_versions_count_from_when_they_were_replaced():
    rows = [v("a", 10), v("a", 400, latest=False), v("b", 2, latest=True, marker=True), v("b", 400, latest=False)]
    assert "2 earlier versions" in count(plan(old(30)), *rows)[0]           # replaced 10 and 2 days ago: both in time
    assert "1 earlier version " in count(plan(old(39)), *rows)[0]
    assert "nothing that is" in count(plan(old(50)), *rows)[0]


def test_the_newest_old_versions_a_rule_keeps_stay():
    rows = [v("a", i, latest=i == 1) for i in range(1, 6)]
    assert "4 earlier versions" in count(plan(old(1)), *rows)[0]
    assert "2 earlier versions" in count(plan(old(1, NewerNoncurrentVersions=2)), *rows)[0]


def test_a_lock_keeps_an_old_version():
    rows = [v("a", 5), v("a", 10, latest=False)]
    assert "1 earlier version " in count(plan(old(1)), *rows)[0]
    assert "nothing that is" in count(plan(old(1), lock={"mode": "GOVERNANCE", "days": 365}), *rows)[0]


def test_steps_due_together_are_one_move_to_the_coldest():
    p = plan(move(("STANDARD_IA", 30), ("GLACIER", 90)))
    assert count(p, v("a", 200))[0] == "In the next 30 days: 1 file (1.0 GB) moves to Glacier Flexible."
    assert count(p, v("a", 65))[0] == "In the next 30 days: 1 file (1.0 GB) moves to Standard-IA; 1 file (1.0 GB) moves to Glacier Flexible."
    assert "nothing that is" in count(p, v("a", 200, cls="DEEP_ARCHIVE"))[0]     # never back to a warmer class


def test_a_file_that_expires_first_does_not_move():
    assert count(plan(expire(30), move(("GLACIER", 30))), v("a", 40))[0] == "In the next 30 days: 1 file (1.0 GB) expires."


def test_an_early_delete_fee_is_counted():
    # 30 days in Glacier Flexible at most, of a minimum of 90: at least 59 days are charged.
    lines = count(plan(expire(30), old(1)), v("a", 20, 1000 * GB, "GLACIER"))
    assert "early-delete fees" in lines[1] and lines[1].startswith("Spent once: at least $7.08 ")


def test_intelligent_tiering_costs_more_at_first():
    lines = count(plan(move(("INTELLIGENT_TIERING", 0))), *[v(f"f{i}", 5, 1024 ** 2) for i in range(4000)])
    assert lines[1] == "Spent once: $0.04 for the moves. What storage costs then goes up by $0.01 a month."
    assert "no one has read it for 30 days" in lines[2]


def test_folders_sizes_tags_and_rules_switched_off():
    rows = [v("raw/a", 50), v("other", 50), v("raw/small", 50, 10)]
    assert "1 file " in count(plan(expire(30, "raw/a")), *rows)[0]
    off = {**expire(1), "ID": "off", "Status": "Disabled"}
    tagged = {**expire(1), "ID": "t", "Filter": {"Tag": {"Key": "k", "Value": "v"}}}
    sized = {"ID": "s", "Status": "Enabled", "Filter": {"ObjectSizeGreaterThan": 5}, "Transitions": [{"StorageClass": "GLACIER", "Days": 1}]}
    lines = count(plan(expire(900), before=[off, tagged, sized]), *rows)
    assert "in the same days: 3 files (2.0 GB) move to Glacier Flexible." in lines[1]
    assert "1 rule on the bucket now goes by tags" in lines[2]


def test_small_files_move_only_where_the_bucket_says_so():
    rules = [move(("GLACIER", 1))]
    lines = count(plan(*rules, before=rules, small=True), v("a", 50, 10))
    assert "nothing that is" in lines[0] and "1 file (10 bytes) moves to Glacier Flexible" in lines[1]


def test_rules_on_a_date():
    soon, late = NOW + timedelta(days=5), NOW + timedelta(days=50)
    def on(when):
        return {**expire(1), "Expiration": {"Date": when}}
    assert "1 file " in count(plan(on(soon)), v("a", 1))[0]
    assert "nothing that is" in count(plan(on(late)), v("a", 500))[0]


@pytest.mark.parametrize("page", [1, 2, 3, 7, 1000])
def test_the_count_is_the_same_whatever_the_page_size(page):
    rows = [v(f"k{k}", 3 * i + k, latest=i == 0, marker=i == 1) for k in range(5) for i in range(4)]
    p = plan(expire(9), old(8), move(("GLACIER_IR", 2)), before=[expire(40)])
    assert count(p, *rows, page=page) == count(p, *rows)


def test_a_bucket_with_too_many_versions_says_so(monkeypatch):
    monkeypatch.setattr(N, "MAX_PAGES", 2)
    lines = count(plan(expire(9)), *[v(f"k{i}", 50) for i in range(9)], page=3)
    assert "only the first" in lines[-1] and "the real numbers are higher" in lines[-1]


def test_a_page_listed_twice_stops_the_count():
    class Stuck:
        def list_object_versions(self, **kw):
            return {"IsTruncated": True, "NextKeyMarker": "a"}
    with pytest.raises(F.FilesRefused, match="same page of files twice"):
        N.count(plan(expire(9)), Stuck(), OWNER, NOW)


# ------------------------------------------------------------ the limits

def test_limits_name_the_size_the_fee_and_the_saving():
    lines = N.limits(plan(move(("STANDARD_IA", 60)), expire(365), old(7)), days(*range(1, 101)), {"standard_gb": 500.0}, TODAY)
    assert lines[0] == ("In the next 30 days at most 72 GB in the whole bucket moves to Standard-IA after 60 days. Moving costs at most "
                        "$0.01, once. Storage then costs at most $0.76 a month less.")
    assert "at most 1 GB in the whole bucket expires, after 365 days. It stays as earlier versions for 7 days more" in lines[1]
    assert "sizes up to 2026-12-18" in lines[-1] and "--count-files" in lines[-1]


def test_limits_stop_at_what_is_in_standard_and_name_a_folder():
    [line, _] = N.limits(plan(move(("GLACIER", 1), where="raw/")), days(50, 50), {"standard_gb": 8.0}, TODAY)
    assert "at most 8 GB in raw/ moves" in line and "the folder's own is not known" in line


def test_limits_when_nothing_is_there_or_nothing_is_known():
    assert N.limits(plan(expire(9)), days(0, 0, objects=0), None, TODAY)[0] == (
        "In the next 30 days nothing is there to expire after 9 days (in the whole bucket).")
    for history in ({"buckets": {}}, days(None)):
        [line] = N.limits(plan(expire(9)), history, None, TODAY)
        assert "is not known" in line


def test_limits_say_which_rules_are_there_already():
    lines = N.limits(plan(expire(9), old(3), before=[expire(9)]), days(5), None, TODAY)
    assert lines[0].endswith("The rules do this already.")


def test_the_limit_is_never_below_the_count():
    rng = random.Random(7)
    for _ in range(150):
        files = []
        for i in range(30):
            born = rng.randrange(1, 200)
            files.append((born, rng.choice((0, 0, rng.randrange(0, born))), rng.randrange(1, 9)))     # written, removed (days ago), GB
        sizes = [float(sum(gb for born, gone, gb in files if born >= ago and not gone > ago)) for ago in range(200, 0, -1)]
        age = rng.randrange(1, 220)
        there = [v(f"k{i}", born, gb * GB) for i, (born, gone, gb) in enumerate(files) if not gone]
        rules = N.Rules({"lifecycle": lifecycle_summary([expire(age)]), "versioning": "Enabled"}, "us-east-1", NOW)
        for r in there:
            rules.version(r["Key"], r["Size"], "STANDARD", r["LastModified"], None, 0)
        most = N._most(days(*sizes)["buckets"][BUCKET]["days"], age, TODAY, 0)
        assert rules.tally.expired[1] / GB <= most, (age, files)


# ------------------------------------------------------------ in the plans

def test_which_plans_have_it():
    assert all(N.applies(plan(expire(9), action=a)) for a in ("change", "adopt", "fix", "lock"))
    assert not N.applies(plan(expire(9), action="empty"))
    assert not N.applies(build_plan(BucketRequest("ana", "crm", "dev", "internal", 90, "us-east-1"), Settings(), OWNER))


def test_a_plan_on_the_command_line_has_the_limits_and_saves_nothing(sample):  # noqa: F811
    code, out, _ = run(["storage", SHOP, "STANDARD_IA:30"], sample.aws)
    assert code == 0 and "In the next 30 days at most" in out and "These are limits, not a count" in out


@pytest.mark.parametrize("argv", [["storage", SHOP, "STANDARD_IA:30"], ["change", SHOP, "--retention", "30"]])
def test_count_files_counts_in_the_plan(sample, argv):  # noqa: F811
    code, out, _ = run([*argv, "--count-files"], sample.aws)
    assert code == 0 and "Counted on your own sign-in: 7 versions" in out and "These are limits" not in out


def test_count_files_needs_a_change_to_count_for(sample):  # noqa: F811
    code, out, err = run(["storage", SHOP, "--count-files"], sample.aws)
    assert code == 1 and "name the change to count for" in out + err
    code, out, _ = run(["change", SHOP, "--description", "new words", "--count-files"], sample.aws)
    assert code == 0 and "No files were counted: this plan changes no lifecycle rule." in out


def test_a_sign_in_that_may_not_list_is_told_so():
    class No:
        def list_object_versions(self, **kw):
            error = Exception("no")
            error.response = {"Error": {"Code": "AccessDenied"}}
            raise error
    with pytest.raises(F.FilesRefused, match="may not list the file versions"):
        N.count(plan(expire(9)), No(), OWNER, NOW)


def test_a_sign_in_of_another_account_is_refused(sample):  # noqa: F811
    from tidewater_s3.cli import main
    import io
    out, err = io.StringIO(), io.StringIO()
    files = SimpleNamespace(sample=True, who=lambda: {"account": "123456789012"})
    code = main(["storage", SHOP, "smart", "--count-files"], aws=sample.aws, out=out, err=err, files=files)
    assert code == 1 and "is for another account than this bucket's" in out.getvalue() + err.getvalue()


def test_a_real_listing_is_read(backend):  # noqa: F811
    """S3's own answer: versions and a delete marker, on Moto or the sample."""
    if backend is None:
        import boto3
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        client.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
        owner = boto3.client("sts", region_name="us-east-1").get_caller_identity()["Account"]
    else:
        access = F.SampleFilesAccess(OWNER, [BUCKET], datetime.now(timezone.utc))
        client, owner = access.client("s3", "us-east-1"), OWNER
        client.files.clear()
    for body in (b"one", b"two"):
        client.put_object(Bucket=BUCKET, Key="a", Body=body)
    client.put_object(Bucket=BUCKET, Key="b", Body=b"gone")
    client.delete_object(Bucket=BUCKET, Key="b")
    later = datetime.now(timezone.utc) + timedelta(days=40)
    lines = N.count(plan(expire(1), old(1)), client, owner, later)
    assert lines[0] == "In the next 30 days: 1 file (3 bytes) expires; 3 earlier versions (10 bytes) are removed for good; 1 delete marker is removed."
    assert "3 versions, listed" in lines[-1]
