"""What a plan says and does when access changes level (findings 1, 2, 3 and 5 of
the security read):
- how long a deleted file's old version stays comes from the bucket's own versioning and clean-up rules;
- a new level replaces the old one for every kind of grantee, unless the person keeps both, and then the plan says what stays;
- after a grant on an access point that stopped part-way, Remove leaves nothing in force.
Offline: sample mode only."""

from __future__ import annotations

import json

import pytest
from test_levels import (ACCOUNT, DELETE, GET, GROUP, KINDS, LOCKED, ME, PLAIN, ROLE, SALES, USER, arn_of, cli_run, give, live,
                         nightly, on_point, planned, point_grants, point_policy, recorded, run, sm, tool)  # noqa: F401
from policy_standin import allowed

from tidewater_s3 import access_points as AP
from tidewater_s3 import goback
from tidewater_s3 import grants as GR
from tidewater_s3.apply import run_calls

WEEK = {"prefix": "", "status": "Enabled", "old_version_days": 7}
KEPT = "A file they replace or delete keeps its earlier version"


def words(folder="", versioning="Enabled", lock=None, **rules):
    return GR.kept_words({"versioning": versioning, "lifecycle": rules, "object_lock": lock}, folder)


@pytest.mark.parametrize("said,given", [
    (f"{KEPT} for 7 days, then it is gone for good.", {"a": WEEK}),
    (f"{KEPT} for 1 day, then it is gone for good.", {"a": WEEK | {"old_version_days": 1}, "b": WEEK}),
    (f"{KEPT}, and no rule on this bucket removes it.", {}),
    (f"{KEPT}, and no rule on this bucket removes it.", {"a": WEEK | {"status": "Disabled"}}),
    (f"{KEPT}, and no rule on this bucket removes it.", {"a": WEEK | {"prefix": "other/"}, "folder": "in/"}),
    (f"{KEPT} for 7 days, then it is gone for good.", {"a": WEEK | {"prefix": "in/"}, "folder": "in/"}),
    (f"{KEPT} for at least 7 days, then a clean-up rule may remove it for good.", {"a": WEEK | {"prefix": "in/"}}),
    (f"{KEPT} for at least 7 days, then a clean-up rule may remove it for good.", {"a": WEEK | {"newer_versions_kept": 3}}),
    (f"{KEPT} for at least 7 days, then a clean-up rule may remove it for good.", {"a": WEEK | {"filter": {"tags": {"x": "y"}}}}),
    (f"{KEPT} for at least 7 days, then a clean-up rule may remove it for good.",
     {"a": WEEK, "lock": {"mode": "GOVERNANCE", "days": 30}}),
])
def test_the_old_versions_time_is_the_buckets_own(said, given):
    assert words(**given) == said


def test_a_bucket_without_versioning_is_told_plainly_that_a_delete_is_final():
    assert "a delete or a replace is final" in words(versioning=None, a=WEEK)
    assert "take a delete or a replace as final" in words(versioning="Suspended", a=WEEK)


def pause(sm, bucket):
    sm.aws.s3("us-east-1").put_bucket_versioning(Bucket=bucket, VersioningConfiguration={"Status": "Suspended"})


@pytest.mark.parametrize("principal", [ROLE, USER, GROUP, KINDS["person"][0]])
def test_the_plan_reads_versioning_and_refuses_an_apply_when_it_changed_since(sm, principal):
    plan = planned(sm, PLAIN, principal, "read-write")
    assert any(n.startswith(f"{KEPT} for 7 days") and n.endswith(GR.NO_VERSION) for n in plan.notes)
    assert not any("earlier version" in n for n in planned(sm, PLAIN, principal, "read").notes)
    pause(sm, PLAIN)
    with pytest.raises(AssertionError, match="changed"):
        run(sm, plan)
    notes = planned(sm, PLAIN, principal, "write").notes
    assert any("Versioning is paused on this bucket" in n for n in notes) and not any(KEPT in n for n in notes)


def make_point(sm):
    run(sm, AP.plan_access_point(sm.aws, ACCOUNT, sm.settings, SALES, "add", "web", folder="raw", mode="read-write"), grant=False)


def test_a_grant_on_an_access_point_says_the_same_and_checks_it_again(sm):
    make_point(sm)
    plan = on_point(sm, "grant", ROLE, "write")
    assert any(n.startswith(f"{KEPT} for ") for n in plan.notes)
    pause(sm, SALES)
    with pytest.raises(AssertionError, match="changed"):
        run(sm, plan)
    assert any("Versioning is paused" in n for n in on_point(sm, "grant", ROLE, "write").notes)


@pytest.mark.parametrize("bucket", [PLAIN, LOCKED])
@pytest.mark.parametrize("principal", [ROLE, USER])
def test_a_lower_level_replaces_the_higher_one_and_undo_brings_it_back(sm, bucket, principal):
    first = give(sm, bucket, principal, "read-write")
    before = live(sm, bucket)
    plan = planned(sm, bucket, principal, "read")
    assert f"This replaces {principal}'s Read/write access there." in plan.notes
    run(sm, plan)
    assert recorded(sm, bucket) == [f"{principal} r /"] and nightly(sm, bucket)[0]["status"] == "ok"
    who = KINDS["role" if principal == ROLE else "single user"][1]
    if bucket == PLAIN:     # the other one lets in only its own network
        assert allowed(live(sm, bucket), who, GET, arn_of(bucket) + "/f")
    assert not allowed(live(sm, bucket), who, DELETE, arn_of(bucket) + "/f")
    run(sm, goback._grant_back(sm.aws, ACCOUNT, sm.settings, plan))
    assert recorded(sm, bucket) == [f"{principal} rw /"] and live(sm, bucket) == before
    assert first.request["mode"] == "rw"


def test_a_group_has_one_level_too(sm):
    give(sm, PLAIN, GROUP, "read-write")
    give(sm, PLAIN, GROUP, "read")
    assert recorded(sm, PLAIN) == [f"{GROUP} read /"]


def test_keep_both_is_a_choice_and_the_plan_says_what_the_other_one_still_allows(sm):
    give(sm, PLAIN, ROLE, "read-write")
    plan = run(sm, GR.plan_access(sm.aws.s3, ACCOUNT, sm.settings, PLAIN, ROLE, "read", keep=True))
    assert f"{ROLE} keeps Read/write access there and can still add and delete files." in plan.notes
    assert not any("This replaces" in n for n in plan.notes)
    assert recorded(sm, PLAIN) == [f"{ROLE} r /", f"{ROLE} rw /"]
    # Taking one out leaves the other, says so, and taking that back leaves both again.
    gone = run(sm, planned(sm, PLAIN, ROLE, "read", revoke=True))
    assert any(n.startswith(f"{ROLE} keeps Read/write access there and can still open, add and delete files") for n in gone.notes)
    run(sm, goback._grant_back(sm.aws, ACCOUNT, sm.settings, gone))
    assert recorded(sm, PLAIN) == [f"{ROLE} r /", f"{ROLE} rw /"]


def test_wider_access_that_stays_is_named_and_a_replication_grant_is_never_replaced(sm):
    give(sm, PLAIN, ROLE, "read-write")
    plan = planned(sm, PLAIN, ROLE, "read", "in")
    assert f"{ROLE} keeps Read/write access in the whole bucket and can still add and delete files." in plan.notes
    give(sm, PLAIN, USER, "replicate")
    plan = give(sm, PLAIN, USER, "read")
    assert f"{USER} keeps Replicate access there and can still receive replicated copies." in plan.notes
    assert f"{USER} replicate /" in recorded(sm, PLAIN) and f"{USER} r /" in recorded(sm, PLAIN)


def test_the_form_has_replace_picked_and_the_command_line_has_keep_both(sm, tool):
    for form in (tool.form("s3_bucket_access", {"bucket": PLAIN}, ME), tool.form("s3_bucket_grant", {"bucket": PLAIN}, ME)):
        field = next(f for f in form["fields"] if f["key"] == "other_levels")
        assert field["default"] == "replace" and [c["label"] for c in field["choices"]] == ["Replace it", "Keep both"]
    give(sm, PLAIN, ROLE, "read-write")
    body = {"action": "grant", "bucket": PLAIN, "fields": {"who": ROLE, "level": "read", "folder": ""}}

    def notes(**more):
        return " ".join(tool.plan(body | {"fields": body["fields"] | more}, ME)["notes"])
    assert "This replaces" in notes() and "This replaces" in notes(other_levels="replace")
    assert "can still add and delete files" in notes(other_levels="keep")
    with pytest.raises(GR.PlanRefused):
        notes(other_levels="both")
    code, said = cli_run(sm, "grant", PLAIN, ROLE, "read", "--keep-both", "--apply")
    assert code == 0 and "can still add and delete files" in said and len(recorded(sm, PLAIN)) == 2
    code, said = cli_run(sm, "grant", PLAIN, ROLE, "read", "--apply")
    assert code == 0 and "This replaces" in said and recorded(sm, PLAIN) == [f"{ROLE} r /"]


def stopped(sm, plan, after):
    """The first calls of a plan, as an apply that stopped behind them."""
    control = sm.aws.client("s3control", plan.region)
    done = run_calls(plan.calls[:after], lambda call: control if call.service == "s3control" else sm.aws.s3(plan.region),
                     sleep=lambda s: None)
    assert done.ok


@pytest.mark.parametrize("after", [1, 2])
@pytest.mark.parametrize("word", ["read-write", "rw"])
def test_after_a_stop_on_a_point_one_remove_leaves_nothing_in_force(sm, after, word):
    make_point(sm)
    run(sm, on_point(sm, "grant", ROLE, "read-write", saved=True))
    plan = on_point(sm, "grant", ROLE, "read-write")
    assert [c.operation for c in plan.calls] == ["TagResource", "PutAccessPointPolicy", "UntagResource"]
    stopped(sm, plan, after)
    assert point_grants(sm, "crm-prod-web") == [f"{ROLE} read-write", f"{ROLE} rw"]
    gone = run(sm, on_point(sm, "revoke", ROLE, word))
    assert point_grants(sm, "crm-prod-web") == [] and ROLE not in json.dumps(point_policy(sm, "crm-prod-web"))
    assert sum("loses" in n for n in gone.notes) == 2


@pytest.mark.parametrize("after", [1, 2])
def test_after_a_stop_on_a_point_giving_the_level_again_finishes_it(sm, after):
    make_point(sm)
    run(sm, on_point(sm, "grant", ROLE, "read-write"))
    stopped(sm, on_point(sm, "grant", ROLE, "read"), after)
    assert len(point_grants(sm, "crm-prod-web")) == 2
    plan = run(sm, on_point(sm, "grant", ROLE, "read"))
    assert any("stopped part-way" in n for n in plan.notes)
    assert point_grants(sm, "crm-prod-web") == [f"{ROLE} r"] and "s3:DeleteObject\"" not in json.dumps(
        [s for s in point_policy(sm, "crm-prod-web")["Statement"] if s["Effect"] == "Allow"])
    assert nightly(sm, SALES)[0]["status"] == "ok"


def test_a_point_replaces_keeps_and_goes_back_as_the_bucket_does(sm):
    make_point(sm)
    run(sm, on_point(sm, "grant", ROLE, "read-write"))
    plan = run(sm, on_point(sm, "grant", ROLE, "read"))
    assert f"This replaces {ROLE}'s Read/write access through the point." in plan.notes and point_grants(sm, "crm-prod-web") == [f"{ROLE} r"]
    back, left = goback._point_back(sm.aws, ACCOUNT, sm.settings, plan)
    run(sm, back)
    assert left == [] and point_grants(sm, "crm-prod-web") == [f"{ROLE} rw"]
    both = run(sm, AP.plan_access_point(sm.aws, ACCOUNT, sm.settings, SALES, "grant", "crm-prod-web", principal=ROLE,
                                        grant_mode="read", keep=True))
    assert f"{ROLE} keeps Read/write access there and can still add and delete files." in both.notes
    assert point_grants(sm, "crm-prod-web") == [f"{ROLE} r", f"{ROLE} rw"]
    back, _ = goback._point_back(sm.aws, ACCOUNT, sm.settings, both)
    run(sm, back)
    assert point_grants(sm, "crm-prod-web") == [f"{ROLE} rw"]


def test_the_undo_note_names_the_level_that_was_replaced(sm):
    from tidewater_s3.undo import steps
    give(sm, PLAIN, ROLE, "read-write")
    plan = give(sm, PLAIN, ROLE, "read")
    assert steps(plan, True)[0] == f"Take it back with tw-s3 grant {PLAIN} {ROLE} read-write --apply."
