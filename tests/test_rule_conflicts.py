"""Lifecycle rules that overlap or conflict are found before they are saved, named in plain words, and the plan refused
with the fix; those made by hand show on the Storage card.

Runs on the sample's made-up account, and on Moto in the extra run (TW_S3_TEST_MOTO=1). Offline either way."""

import itertools

import pytest

from tidewater_s3.recipe import BucketRequest, PlanRefused, build_plan, check_request, lifecycle_summary, storage_notes
from tidewater_s3.rule_conflicts import conflicts, covers, meet
from tidewater_s3.settings import Settings

from test_lifecycle_rules import tw  # noqa: F401
from test_s3_round_trip import backend  # noqa: F401  (backend: Moto, or the sample with no network)

S = Settings()


def rule(ident, where="", **does):
    return {"ID": ident, "Status": "Enabled", "Filter": where if isinstance(where, dict) else {"Prefix": where}, **does}


def expire(ident, where, days):
    return rule(ident, where, Expiration={"Days": days})


def move(ident, where, *steps):
    return rule(ident, where, Transitions=[{"StorageClass": c, "Days": d} for c, d in steps])


def old(ident, where, days, newest=None):
    return rule(ident, where, NoncurrentVersionExpiration={
        "NoncurrentDays": days, **({"NewerNoncurrentVersions": newest} if newest else {})})


def tag(key, value):
    return {"Tag": {"Key": key, "Value": value}}


def said(*rules):
    return conflicts(lifecycle_summary(list(rules)).items())


# ------------------------------------------------------------ pairs of rules

def test_a_folder_meant_to_be_kept_longer_is_named_with_the_fix():
    assert said(expire("all", "", 30), expire("keep", "keep/", 900)) == [
        "Rules all and keep both expire files in keep/: the first after 30 days, the second after 900 days. S3 goes by "
        "whichever removes them first, so the second does not count there. Remove one of the two, or give them the same days."]


@pytest.mark.parametrize("a,b,words", [
    (expire("a", "", 30), expire("b", "", 60), "both expire all files"),
    (expire("a", "tmp/", 2), expire("b", tag("keep", "yes"), 900), "some of the same files (a: files in tmp/; b: all files tagged keep=yes)"),
    (old("a", "", 3), old("b", "", 30), "both remove earlier versions of all files"),
    (old("a", "", 7), old("b", "", 7, newest=3), "the second after 7 days except the newest 3"),
    (rule("a", "", AbortIncompleteMultipartUpload={"DaysAfterInitiation": 1}),
     rule("b", "", AbortIncompleteMultipartUpload={"DaysAfterInitiation": 7}), "both clear unfinished uploads of all files"),
    (expire("a", "", 30), move("b", "raw/", ("GLACIER", 90)),
     "Rule b moves files in raw/ to Glacier Flexible after 90 days, but rule a expires them after 30 days, so they never move"),
    (expire("a", "", 90), move("b", "", ("STANDARD_IA", 30), ("GLACIER", 90)), "to Glacier Flexible after 90 days"),
    (move("a", "", ("GLACIER", 30)), move("b", "raw/", ("STANDARD_IA", 60)), "S3 never moves files back to a warmer class"),
    (move("a", "", ("GLACIER", 30)), move("b", "raw/", ("GLACIER", 60)), "moves them there after 30 days"),
])
def test_each_kind_of_conflict_is_named_whatever_the_order(a, b, words):
    [line], [other] = said(a, b), said(b, a)
    for text in (line, other):
        assert words in text
        assert "Remove one of the two" in text or "Move them sooner" in text


@pytest.mark.parametrize("a,b", [
    (expire("a", "", 365), expire("b", "tmp/", 2)),                       # a folder with fewer days: how folders work
    (expire("a", "", 30), expire("b", "", 30)),
    (expire("a", "log/", 30), expire("b", "logs/", 60)),                  # two folders whose names start the same
    (expire("a", tag("k", "1"), 30), expire("b", tag("k", "2"), 60)),     # a file has one value for a tag
    (expire("a", {"ObjectSizeLessThan": 100}, 3), expire("b", {"ObjectSizeGreaterThan": 99}, 60)),
    (old("a", "", 3, newest=5), old("b", "", 30)),                        # the newest 5 stay until day 30
    (expire("a", "tmp/", 2), move("b", "", ("GLACIER", 90))),             # tmp/ goes first, the rest moves
    (move("a", "", ("STANDARD_IA", 30)), move("b", "raw/", ("GLACIER", 90))),
    (expire("a", "", 30), {**expire("b", "", 60), "Status": "Disabled"}),
    (expire("a", "", 30), old("b", "", 60)),
])
def test_rules_that_get_along_are_not_named(a, b):
    assert said(a, b) == said(b, a) == []


def test_sizes_and_tags_decide_which_files_two_rules_share():
    [a, b, c] = lifecycle_summary([
        rule("a", {"And": {"Prefix": "raw/", "Tags": [{"Key": "k", "Value": "1"}]}}), rule("b", "raw/"),
        rule("c", {"ObjectSizeGreaterThan": 10})]).values()
    assert covers(b, a) and not covers(a, b)
    assert meet(a, c) and not covers(c, a) and not covers(a, c)


def test_damaged_rules_never_stop_it():
    assert conflicts([("a", "text"), ("b", {"transitions": [1, {"StorageClass": "NEW", "Days": 1}]}), ("c", {})]) == []


# ------------------------------------------------------------ a request, before anything is saved

def request(**kw):
    return BucketRequest("ci", "", "dev", "internal", kw.pop("retention_days", 365), project="lc", scope="project", **kw)


def refusal(**kw):
    with pytest.raises(PlanRefused) as e:
        build_plan(request(**kw), S)
    return e.value.problems


def test_no_accepted_request_holds_a_conflict():
    """Every mix of folders, moves and days the tool takes gives rules that are at peace with each other."""
    folders = ((), ("raw",), ("raw=20",), ("raw=100", "tmp=1"), ("raw/a=45",), ("raw=365",))
    moves = ((), ("smart",), ("STANDARD_IA:30+GLACIER:90",), ("raw=GLACIER:30",), ("raw/a=GLACIER_IR:40", "tmp=smart"))
    planned = 0
    for f, m, days in itertools.product(folders, moves, (30, 365)):
        try:
            plan = build_plan(request(folders=f, transitions=m, retention_days=days), S)
        except PlanRefused:
            continue
        planned += 1
        assert conflicts(plan.expected["lifecycle"].items()) == [], (f, m, days)
    assert planned > 20


def test_overlapping_moves_are_refused_naming_both_and_the_fix():
    assert refusal(transitions=("raw/a=GLACIER_IR:60", "raw=GLACIER:90"))["transitions"] == (
        "two sets of storage moves cover the same files: raw/ has GLACIER:90, and raw/a/ inside it has GLACIER_IR:60; set "
        "one of the two to standard (no moves) first")
    words = refusal(transitions=("smart", "raw=GLACIER:90"))["transitions"]
    assert "INTELLIGENT_TIERING:0" in words and "raw/ has its own (GLACIER:90)" in words


def test_a_move_after_the_folders_expiry_names_the_folder_and_the_fix():
    words = refusal(folders=("raw=30",), transitions=("raw/a=GLACIER:90",))["transitions"]
    assert "folder raw expires objects after 30 days, so those in raw/a/ cannot move after 90; choose fewer days" in words


@pytest.mark.parametrize("folders", [("raw=40", "raw/a=30"), ("raw/a=30", "raw=40")])
def test_a_folder_in_a_folder_names_the_inner_one_first_whatever_the_order(folders):
    assert refusal(folders=folders)["folders"].startswith("folder 'raw/a' is inside another folder on the list, 'raw', so")


def test_a_folder_twice_with_other_days_says_both():
    assert refusal(folders=("raw=40", "raw"))["folders"] == (
        "folder 'raw' is listed twice, with 40 days and no days of its own; keep one of them")


def test_a_folder_that_expires_between_two_steps_names_the_first_steps_minimum():
    notes = storage_notes(check_request(request(folders=("raw=45",), transitions=("GLACIER_IR:30+DEEP_ARCHIVE:180",)), S), S)
    assert any(n.startswith("In raw/,") and "Glacier Instant for at least 90 days" in n for n in notes), notes


# ------------------------------------------------------------ tw-s3 on a real round trip

def test_a_refused_change_leaves_the_rules_alone(tw):  # noqa: F811
    before = tw.rules()
    code, doc, err = tw.run("storage", tw.name, "GLACIER:90", "--folder", "landing", "--apply", "--confirm", tw.name)
    assert code != 0 and "cover the same files" in str(doc) + err
    assert tw.rules() == before


def test_a_conflict_made_by_hand_shows_on_the_storage_card(tw):  # noqa: F811
    def shown():
        code, doc, err = tw.run("storage", tw.name)
        assert code == 0, (doc, err)
        return [f["value"] for f in doc["facts"] if f["label"] == "Conflict"]
    assert shown() == []
    tw.put(expire("keep-me", "keep/", 900))
    [line] = shown()
    assert line.startswith("Rules expire-objects and keep-me both expire files in keep/: the first after 365 days")


