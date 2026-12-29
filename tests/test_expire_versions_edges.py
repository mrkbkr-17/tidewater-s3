"""Rules that expire old versions and delete markers: every plan says what goes for good and from when, also for versions that
are in the bucket already, and the count of --count-files is what S3 then does. Offline: made-up versions, the made-up
account of sample mode, and the stand-in for other S3 providers."""

from datetime import timedelta

import pytest

from tidewater_s3 import removals as R
from tidewater_s3 import undo as UNDO
from tidewater_s3.change import plan_adopt, plan_change, plan_fix
from tidewater_s3.empty import plan_empty
from tidewater_s3.recipe import lifecycle_summary

from conftest import ACCOUNT
from test_accelerate_edges import PLAIN, S, WANTED, adoptable
from test_lock_existing import bucket, sample  # noqa: F401  (the fixture: the made-up account)
from test_next_days import GB, NOW, count, expire, move, old, plan, v
from tidewater_s3.sample import ACCOUNT as SAMPLE_ACCOUNT

GONE = "EARLIER VERSIONS ARE REMOVED FOR GOOD"
MARKERS = {"ID": "markers", "Status": "Enabled", "Filter": {"Prefix": ""}, "Expiration": {"ExpiredObjectDeleteMarker": True}}
OURS = {**old(7), "ID": "expire-old-versions", "Expiration": {"ExpiredObjectDeleteMarker": True}}


def said(before, after=(OURS,), versioning="Enabled", **kw):
    return " ".join(R.notes(lifecycle_summary(list(before)), lifecycle_summary(list(after)), versioning, **kw))


def off(rule):
    return {**rule, "Status": "Disabled"}


def where(prefix, rule):
    return {**rule, "ID": f"in {prefix}", "Filter": {"Prefix": prefix}}


# ------------------------------------------------------------ the words of a plan

@pytest.mark.parametrize("before, now", [
    ([], "nothing removes them from this bucket now"),
    ([expire(30)], "nothing removes them from this bucket now"),
    ([off(old(3))], "nothing removes them from this bucket now"),
    ([old(30)], "now they are kept 30 days"),
    ([where("tmp/", old(1))], "now only some are removed (files in tmp/: earlier versions are removed after 1 day)"),
    ([old(1, NewerNoncurrentVersions=3)], "now only some are removed (all files: earlier versions are removed after 1 day, except the newest 3)"),
])
def test_a_plan_that_starts_removing_old_versions_says_so(before, now):
    text = said(before)
    assert f"{GONE}: {now}." in text
    assert "replaced or deleted more than 7 days ago, those in the bucket already too, from its next daily run on" in text
    assert "They cannot be brought back." in text


@pytest.mark.parametrize("before", [[old(7)], [old(3)], [OURS], [old(30), {**old(2), "ID": "sooner"}]])
def test_nothing_is_said_when_they_go_that_soon_already(before):
    assert GONE not in said(before)


def test_a_bucket_that_never_had_versioning_has_no_old_versions():
    assert said([], versioning=None) == ""
    assert GONE in said([], versioning="Suspended")     # those from before the pause are still there


def test_the_lock_and_the_command_are_named():
    assert "object lock" not in said([]) and "tw-s3" not in said([])
    text = said([], locked=True, look="tw-s3 old-versions b --days {days}")
    assert "under object lock or a legal hold stays" in text and text.count("tw-s3 old-versions b --days 7") == 1


def test_delete_markers_are_named_once_a_rule_for_them_is_new():
    assert "Delete markers with nothing left under them are removed too" in said([old(7)])
    assert "Delete markers" not in said([old(7), MARKERS])
    assert "Delete markers" in said([old(7), off(MARKERS)])
    assert "Delete markers" not in said([], after=[old(7)])


# ------------------------------------------------------------ in the plans

def notes(p):
    return " ".join(p.notes)


def test_adopting_a_bucket_with_history_says_its_old_versions_go():
    aws = adoptable(PLAIN)
    assert GONE not in notes(plan_adopt(aws.s3, ACCOUNT, S, PLAIN, WANTED))          # versioning was never on
    aws.s3("us-east-1").put_bucket_versioning(Bucket=PLAIN, VersioningConfiguration={"Status": "Enabled"})
    p = plan_adopt(aws.s3, ACCOUNT, S, PLAIN, WANTED)
    assert f"{GONE}: nothing removes them from this bucket now." in notes(p)
    assert f"tw-s3 old-versions {PLAIN} --days {S.old_version_days}" in notes(p)
    assert UNDO.REMOVED_STAY in UNDO.steps(p, True)


def live(sample, name):  # noqa: F811
    return sample.aws.s3, SAMPLE_ACCOUNT, sample.settings, bucket(sample, name)


def rules_of(sample, name):  # noqa: F811
    return sample.aws.s3("us-east-1").get_bucket_lifecycle_configuration(Bucket=name)["Rules"]


def by_hand(sample, name, change):  # noqa: F811
    """The bucket's rules changed outside the tool."""
    s3 = sample.aws.s3("us-east-1")
    rules = [r for r in map(change, rules_of(sample, name)) if r]
    s3.put_bucket_lifecycle_configuration(Bucket=name, LifecycleConfiguration={"Rules": rules})


def test_a_repair_that_brings_the_rule_back_says_so(sample):  # noqa: F811
    s3, account, settings, name = live(sample, "ledger-prod-use1")
    by_hand(sample, name, lambda r: None if r["ID"] == "expire-old-versions" else r)
    p = plan_fix(s3("us-east-1"), account, settings, name, "us-east-1")
    assert f"{GONE}: nothing removes them from this bucket now." in notes(p)


def test_a_change_of_something_else_that_brings_the_rule_back_says_so(sample):  # noqa: F811
    s3, account, settings, name = live(sample, "ledger-prod-use1")
    by_hand(sample, name, lambda r: off(r) if r["ID"] == "expire-old-versions" else r)
    assert GONE in notes(plan_change(s3, account, settings, name, description="new words"))


def test_a_shorter_time_is_said_once_and_a_longer_one_removes_nothing(sample):  # noqa: F811
    s3, account, settings, name = live(sample, "ledger-prod-use1")
    shorter = plan_change(s3, account, settings, name, old_version_days=2)
    assert notes(shorter).count("cannot be brought back") == 1 and GONE not in notes(shorter)
    assert f"tw-s3 old-versions {name} --days 2" in notes(shorter)
    assert UNDO.REMOVED_STAY in UNDO.steps(shorter, True)
    longer = plan_change(s3, account, settings, name, old_version_days=90)
    assert "cannot be brought back" not in notes(longer) and UNDO.REMOVED_STAY not in UNDO.steps(longer, True)


def test_emptying_keeps_its_own_words(sample):  # noqa: F811
    s3, account, settings, name = live(sample, "ledger-prod-use1")
    p = plan_empty(s3, account, settings, name)
    assert "EVERYTHING IN THE BUCKET WILL BE REMOVED" in notes(p) and GONE not in notes(p)


# ------------------------------------------------------------ the count: what goes, and when

def line(lines, start):
    return next((x for x in lines if x.startswith(start)), "")


def test_versions_old_enough_already_go_at_the_next_run_and_the_rest_by_date():
    # Replaced 100, 50 and 5 days ago: the current file is 5 days old.
    rows = [v("a", 5), v("a", 50, latest=False), v("a", 100, latest=False), v("a", 200, latest=False)]
    lines = count(plan(old(30)), *rows)
    assert "3 earlier versions (3.0 GB) are removed for good" in lines[0]
    when = line(lines, "Earlier versions removed for good: ")
    day = (NOW + timedelta(days=26)).date().isoformat()          # 5 of 30 days are over; S3 acts at the midnight after
    assert when.startswith(f"Earlier versions removed for good: 2 at S3's next daily run, as they are old enough already; 1 on {day} (UTC).")
    assert "cannot be brought back" in when


def test_the_first_and_last_day_are_named():
    rows = [v("a", 5), v("a", 50, latest=False), v("b", 1), v("b", 50, latest=False)]
    first, last = ((NOW + timedelta(days=30 - n + 1)).date().isoformat() for n in (5, 1))
    assert f"2 from {first} to {last} (UTC)." in line(count(plan(old(30)), *rows), "Earlier versions removed")


def test_no_removal_no_words_on_it():
    lines = count(plan(old(300)), v("a", 5), v("a", 50, latest=False))
    assert not line(lines, "Earlier versions removed") and not line(lines, "A delete marker")


def test_a_marker_goes_once_nothing_is_under_it():
    alone = [v("a", 3, marker=True)]
    assert "1 delete marker is removed" in count(plan(MARKERS), *alone)[0]
    over = [*alone, v("a", 90, latest=False)]
    assert "delete marker" not in count(plan(MARKERS), *over)[0]             # the version under it stays, so it stays
    lines = count(plan(OURS), *over)
    assert "1 earlier version (1.0 GB) is removed for good; 1 delete marker is removed." in lines[0]
    assert "no deleted file comes back" in line(lines, "A delete marker goes only")


def test_a_marker_waits_for_the_last_version_under_it():
    # Deleted 5 days ago: its version goes in the last days of the window or after it, and the marker a run later.
    rows = [v("a", 5, marker=True), v("a", 90, latest=False)]
    assert "delete marker" in count(plan({**OURS, **old(33), "Expiration": MARKERS["Expiration"]}), *rows)[0]
    last = count(plan({**OURS, **old(34), "Expiration": MARKERS["Expiration"]}), *rows)[0]
    assert "1 earlier version" in last and "delete marker" not in last


def test_a_marker_without_a_rule_for_it_stays():
    assert "nothing that is in the bucket now" in count(plan(old(1)), v("a", 90, marker=True))[0]


def test_an_expiry_clears_a_marker_that_is_old_enough_itself():
    assert "1 delete marker is removed" in count(plan(expire(30)), v("a", 40, marker=True))[0]
    assert "nothing that is" in count(plan(expire(90)), v("a", 40, marker=True))[0]


def test_an_old_marker_goes_as_an_old_version_does():
    rows = [v("a", 10), v("a", 20, latest=False, marker=True), v("a", 30, latest=False)]
    assert "1 earlier version (1.0 GB) is removed for good; 1 delete marker is removed" in count(plan(old(5)), *rows)[0]
    assert "delete marker" not in count(plan(old(5, NewerNoncurrentVersions=1)), *rows)[0]


def test_a_rule_for_a_folder_leaves_other_markers():
    rows = [v("raw/a", 9, marker=True), v("other", 9, marker=True)]
    assert "1 delete marker " in count(plan(where("raw/", MARKERS)), *rows)[0]


def test_a_locked_version_keeps_the_marker_over_it():
    rows = [v("a", 5, marker=True), v("a", 10, latest=False)]
    assert "nothing that is" in count(plan(OURS, lock={"mode": "GOVERNANCE", "days": 365}), *rows)[0]


def test_what_the_rules_now_do_counts_markers_too():
    lines = count(plan(OURS, before=[expire(400)]), v("a", 9, marker=True))
    assert "in the same days: nothing moves or expires." in line(lines, "With the rules as they are now")
    lines = count(plan(OURS, before=[MARKERS]), v("a", 9, marker=True))
    assert line(lines, "With the rules as they are now") == "With the rules as they are now, the same happens in these days."


@pytest.mark.parametrize("page", [1, 2, 3, 5])
def test_markers_and_dates_are_the_same_whatever_the_page_size(page):
    rows = [v(f"k{k}", 6 * i + k, latest=i == 0, marker=i % 2 == 0) for k in range(4) for i in range(4)]
    p = plan(OURS, move(("GLACIER_IR", 2)), before=[old(20)])
    assert count(p, *rows, page=page) == count(p, *rows)
    assert GB and "delete marker" in count(p, *rows)[0]
