"""G7 S3 Access Points: offline, on the made-up account (sample mode's stand-in AWS behind the tool's allow-list)."""

import io
import json
import sys
from dataclasses import replace

import pytest
from tidewater_toolkit.aws import NO_PERMISSION

from tidewater_s3 import access_points as AP
from tidewater_s3 import cli
from tidewater_s3.apply import apply_plan, needs_name
from tidewater_s3.aws import ALLOWED
from tidewater_s3.change import plan_change
from tidewater_s3.check import check
from tidewater_s3.exposure import facts as exposure_facts
from tidewater_s3.grants import DELEGATE_SID, TAG_ACCESS_POINTS
from tidewater_s3.page_words import explain
from tidewater_s3.plan import Call, Plan
from tidewater_s3.reach import who_can_reach
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings, SettingsError, from_dict
from tidewater_s3.setup import role_policy
from tidewater_s3.verify import describe
from tidewater_s3 import point_form as POINT
from tidewater_s3 import web
from tidewater_s3.web import REQUEST_TYPE, BucketsTool
from tidewater_toolkit.serve import NotFound, Person

SALES = "crm-prod-use1-k3x9"       # sales' project bucket: the sample's point sales-finance is on it
SCRATCH = "dana-kowal-dev-use1-s5p2"
ME = Person("sam-rivera", "Sam", ("admin",))


@pytest.fixture
def sm(tmp_path):
    s = Sample(Settings(), folder=tmp_path / "state")
    yield s
    s.close()


def names(sm):
    return sorted(sm.aws.world.buckets)


def bucket(sm, start):
    return next(n for n in sm.aws.world.buckets if n.startswith(start))


def plan(sm, name, do, point="", **kw):
    return AP.plan_access_point(sm.aws, sm.aws.account_id(), sm.settings, name, do, point, **kw)


def run(sm, p, confirm=None):
    p = Plan.from_dict(json.loads(json.dumps(p.to_dict())), check_sum=False)
    aws = sm.aws
    return apply_plan(p, aws.s3(p.region), aws.account_id(), confirm=confirm, settings=sm.settings,
                      target_for=lambda service, r: aws.client(service, r))


def points(sm):
    return {n: p for (_, n), p in sm.aws.world.access_points.items()}


def bucket_policy(sm, name):
    return json.loads(sm.aws.world.buckets[name]["config"]["policy"])


def tags_of(sm, name):
    return {t["Key"]: t["Value"] for t in sm.aws.world.buckets[name]["config"]["tagging"]["TagSet"]}


def tool(sm):
    t = BucketsTool(sm.settings, sm.aws, sm.state)
    t.sample = True
    return t


# ------------------------------------------------------------ the sample's own point

def test_the_sample_has_one_point_with_one_grant_and_a_multi_region_point(sm):
    assert sm.aws.world.seed_errors == []
    (name, p), = points(sm).items()
    assert name == "sales-finance" and p["Bucket"] == SALES and p["NetworkOrigin"] == "Internet"
    assert p["Tags"]["TwFolder"] == "curated/" and p["Tags"]["TwMode"] == "read"
    assert any(v == f"person:{sm.aws.account_id()}:farah.haddad read" for v in p["Tags"].values())
    assert tags_of(sm, SALES)[TAG_ACCESS_POINTS] == "on"
    assert any(s["Sid"] == DELEGATE_SID for s in bucket_policy(sm, SALES)["Statement"])
    assert sm.aws.world.multi_region[0]["Name"] == "ledgers-everywhere"


# ------------------------------------------------------------ add

def test_add_makes_a_private_point_limited_to_its_folder_and_delegates_once(sm):
    name = SCRATCH
    p = plan(sm, name, "add", "team", folder="/reports/2026/", mode="read")
    acct = sm.aws.account_id()
    assert p.action == "access-point" and p.request["point"] == "dana-kowal-dev-team"
    assert [c.operation for c in p.calls] == ["CreateAccessPoint", "PutAccessPointPolicy", "PutBucketTagging",
                                              "PutBucketPolicy"]
    assert [c.service for c in p.calls] == ["s3control", "s3control", "s3", "s3"]
    create = p.calls[0].parameters
    assert create["PublicAccessBlockConfiguration"] == AP.ALL_ON and "VpcConfiguration" not in create
    assert create["BucketAccountId"] == acct and create["Bucket"] == name
    record = {t["Key"]: t["Value"] for t in create["Tags"]}
    assert record == {"ManagedBy": sm.settings.managed_by, "TwBucket": name, "TwFolder": "reports/2026/",
                      "TwMode": "read"}
    doc = json.loads(p.calls[1].parameters["Policy"])
    sids = [s["Sid"] for s in doc["Statement"]]
    assert sids == ["TwApTlsOnly", "TwApFolderOnly", "TwApListFolderOnly", "TwApReadOnly"]
    arn = f"arn:aws:s3:us-east-1:{acct}:accesspoint/dana-kowal-dev-team"
    assert doc["Statement"][1]["NotResource"] == [arn, f"{arn}/object/reports/2026/*"]
    assert all(s["Effect"] == "Deny" for s in doc["Statement"])
    policy = json.loads(p.calls[3].parameters["Policy"])
    delegate = next(s for s in policy["Statement"] if s["Sid"] == DELEGATE_SID)
    assert delegate["Condition"] == {"StringEquals": {"s3:DataAccessPointAccount": acct}}
    assert "s3:DeleteBucket" not in delegate["Action"] and "s3:PutBucketPolicy" not in delegate["Action"]
    assert not needs_name(p)
    assert any("No one gets anything through it" in n for n in p.notes)
    result = run(sm, p)
    assert result.status == "done", result.message
    assert tags_of(sm, name)[TAG_ACCESS_POINTS] == "on"
    # A second point: the bucket already delegates, so only the point's own calls.
    second = plan(sm, name, "add", "ops", mode="read-write", vpc="vpc-0a1b2c3d4e5f60718")
    assert [c.operation for c in second.calls] == ["CreateAccessPoint", "PutAccessPointPolicy"]
    assert second.calls[0].parameters["VpcConfiguration"] == {"VpcId": "vpc-0a1b2c3d4e5f60718"}
    assert [s["Sid"] for s in json.loads(second.calls[1].parameters["Policy"])["Statement"]] == ["TwApTlsOnly"]
    assert any("people at home cannot use it" in n for n in second.notes)
    # The network is kept as made: the plan says so in view (a note, not the technical details); not for an open point.
    assert any(AP.FIXED_NETWORK in n for n in second.notes) and not any(AP.FIXED_NETWORK in n for n in p.notes)
    from tidewater_s3 import plan_words
    assert any(AP.FIXED_NETWORK in n for n in plan_words.console_view("access-point", second.calls, second.notes)["notes"])
    assert run(sm, second).status == "done"
    assert points(sm)["dana-kowal-dev-ops"]["NetworkOrigin"] == "VPC"


@pytest.mark.parametrize("short,folder,vpc,mode,field", [
    ("Team", "", "", "read", "point"), ("a" * 31, "", "", "read", "point"), ("t_x", "", "", "read", "point"),
    ("team", "../x", "", "read", "folder"), ("team", "a/*", "", "read", "folder"),
    ("team", "", "vpc-12", "read", "vpc"), ("team", "", "", "write", "mode")])
def test_add_refuses_bad_requests_before_any_change(sm, short, folder, vpc, mode, field):
    with pytest.raises(PlanRefused) as e:
        plan(sm, SCRATCH, "add", short, folder=folder, vpc=vpc, mode=mode)
    assert field in e.value.problems
    assert "dana-kowal-dev-team" not in points(sm)


def test_add_refuses_a_name_taken_and_an_unmanaged_bucket(sm):
    with pytest.raises(PlanRefused, match="You already have an access point named dana-kowal-dev-team. Use another short name."):
        assert run(sm, plan(sm, SCRATCH, "add", "team")).status == "done"
        plan(sm, SCRATCH, "add", "team", folder="other")
    with pytest.raises(PlanRefused, match="only on a managed bucket"):
        plan(sm, "old-website-backup-2019", "add", "web")


def test_names_follow_the_setting_and_s3s_rules(sm):
    s = replace(sm.settings, access_point_pattern="{environment}-{owner}-{point}")
    p = AP.plan_access_point(sm.aws, sm.aws.account_id(), s, SCRATCH, "add", "lab")
    assert p.request["point"] == "dev-dana-kowal-lab"
    s = replace(sm.settings, access_point_pattern="{bucket}-{point}")
    with pytest.raises(PlanRefused, match="The full name has 55 characters. AWS allows 50. Use a shorter one."):
        AP.plan_access_point(sm.aws, sm.aws.account_id(), s, SCRATCH, "add", "a-rather-long-short-name-xyzab")
    assert AP.name_problem("team-s3alias") and AP.name_problem("xn--team") and AP.name_problem("a--b")
    assert AP.name_problem("ok-name") is None


@pytest.mark.parametrize("pattern", ["{owner}", "{point}-{region}", "{point}_x", "Team-{point}", ""])
def test_the_pattern_setting_is_checked(pattern):
    with pytest.raises(SettingsError, match="access_point_pattern"):
        from_dict({"access_point_pattern": pattern})


def test_the_pattern_setting_takes_the_bucket_values():
    assert from_dict({"access_point_pattern": "{environment}-{bucket}-{point}"}).access_point_pattern


# ------------------------------------------------------------ grants on a point

def test_a_grant_on_a_point_goes_in_its_policy_aimed_at_the_point(sm):
    acct = sm.aws.account_id()
    p = plan(sm, SALES, "grant", "sales-finance", principal="user:ana.ruiz", grant_mode="read")
    assert [c.operation for c in p.calls] == ["TagResource", "PutAccessPointPolicy"]
    doc = json.loads(p.calls[1].parameters["Policy"])
    arn = f"arn:aws:s3:us-east-1:{acct}:accesspoint/sales-finance"
    mine = [s for s in doc["Statement"] if s["Sid"].startswith("TwGrant")]
    assert {s["Resource"] for s in mine} == {f"{arn}/object/curated/*", arn}
    assert all("s3:GetBucketLocation" not in (s["Action"] if isinstance(s["Action"], list) else [s["Action"]])
               for s in mine)
    listing = next(s for s in mine if s["Resource"] == arn)
    assert listing["Condition"]["StringLike"]["s3:prefix"] == ["curated/", "curated/*"]
    assert run(sm, p).status == "done"
    # The bucket's own policy is not touched by a grant on a point.
    assert not any(s["Sid"].startswith("TwGrant") and "ana.ruiz" in json.dumps(s)
                   for s in bucket_policy(sm, SALES)["Statement"])
    again = plan(sm, SALES, "revoke", "sales-finance", principal="user:ana.ruiz", grant_mode="read")
    assert [c.operation for c in again.calls] == ["PutAccessPointPolicy", "UntagResource"]
    assert run(sm, again).status == "done"


def test_grants_on_a_point_are_at_most_its_mode_and_never_twice(sm):
    with pytest.raises(PlanRefused, match="This access point is read only"):
        plan(sm, SALES, "grant", "sales-finance", principal="user:ana.ruiz", grant_mode="read-write")
    with pytest.raises(PlanRefused, match="already on the point"):
        plan(sm, SALES, "grant", "sales-finance", principal="user:farah.haddad", grant_mode="read")
    with pytest.raises(PlanRefused, match="no matching grant"):
        plan(sm, SALES, "revoke", "sales-finance", principal="user:ana.ruiz", grant_mode="read")
    with pytest.raises(PlanRefused):
        plan(sm, SALES, "grant", "sales-finance", principal="arn:aws:iam::123456789012:role/x", grant_mode="read")
    with pytest.raises(PlanRefused, match="there is no access point"):
        plan(sm, SALES, "grant", "sales-nothing", principal="user:ana.ruiz", grant_mode="read")


def test_a_bucket_with_its_own_kms_key_takes_grants_on_the_bucket_instead(sm):
    name = bucket(sm, "ledger-prod-use1")
    assert describe(sm.aws.s3("us-east-1"), name, sm.aws.account_id())["encryption"]["kms_key"]
    assert run(sm, plan(sm, name, "add", "audit")).status == "done"
    with pytest.raises(PlanRefused) as e:
        plan(sm, name, "grant", "ledger-prod-audit", principal="user:ana.ruiz", grant_mode="read")
    assert e.value.problems == {"kms": "This bucket has its own encryption key, so give access with Add access on the bucket's page, "
                                       "not on an access point. That also lets them use the key."}


def test_give_access_is_not_offered_on_a_point_of_a_bucket_with_its_own_key(sm):
    name = bucket(sm, "ledger-prod-use1")
    adding = plan(sm, name, "add", "audit")
    assert adding.notes[0].endswith("No one can be given access through it. " + AP.OWN_KEY_POINT)     # nor does the plan point to it
    assert run(sm, adding).status == "done"
    t = BucketsTool(sm.settings, sm.aws, sm.state)
    page = t.page(f"buckets/{name}/access-points/ledger-prod-audit", {}, ME)
    assert [a["key"] for a in page["actions"]] == ["remove-point"]
    [told] = [f for f in page["facts"] if f["label"] == "Give access"]
    assert told["value"] == "On the bucket's page" and told["details"] == AP.OWN_KEY_POINT
    # A bucket without its own key keeps the button.
    other = t.page(f"buckets/{SALES}/access-points/sales-finance", {}, ME)
    assert other["actions"][0]["key"] == "grant" and not any(f["label"] == "Give access" for f in other["facts"])


# ------------------------------------------------------------ remove

def test_remove_needs_the_name_and_the_last_point_takes_the_delegation_away(sm):
    p = plan(sm, SALES, "remove", "sales-finance")
    assert needs_name(p)
    assert [c.operation for c in p.calls] == ["DeleteAccessPoint", "PutBucketPolicy", "PutBucketTagging"]
    assert any("1 grant go with it" in n for n in p.notes)
    assert run(sm, p).status == "refused" and "sales-finance" in points(sm)
    assert run(sm, p, confirm=SALES).status == "done"
    assert points(sm) == {}
    assert TAG_ACCESS_POINTS not in tags_of(sm, SALES)
    assert not any(s["Sid"] == DELEGATE_SID for s in bucket_policy(sm, SALES)["Statement"])
    # The bucket's own grant is still there.
    assert any(s["Sid"].startswith("TwGrant") for s in bucket_policy(sm, SALES)["Statement"])


def test_remove_keeps_the_delegation_while_another_point_of_the_tools_is_there(sm):
    assert run(sm, plan(sm, SALES, "add", "web")).status == "done"
    p = plan(sm, SALES, "remove", "sales-finance")
    assert [c.operation for c in p.calls] == ["DeleteAccessPoint"]


def test_points_made_by_hand_are_listed_never_changed(sm):
    control = sm.aws.client("s3control", "us-east-1")
    control.create_access_point(AccountId=sm.aws.account_id(), Name="hand-made", Bucket=SALES)
    for do in ("remove", "grant"):
        with pytest.raises(PlanRefused, match="not made by this tool"):
            plan(sm, SALES, do, "hand-made", principal="user:ana.ruiz", grant_mode="read")
    doc = AP.listing(sm.aws, sm.aws.account_id(), sm.settings, SALES)
    hand = next(p for p in doc["access_points"] if p["name"] == "hand-made")
    assert hand["managed"] is False and hand["status"] == "by hand"
    assert "made by hand" in AP.text(doc)
    # The last point of the tool's goes: the hand-made one does not keep the delegation.
    assert [c.operation for c in plan(sm, SALES, "remove", "sales-finance").calls] == [
        "DeleteAccessPoint", "PutBucketPolicy", "PutBucketTagging"]


# ------------------------------------------------------------ apply, check and drift

def test_apply_refuses_a_plan_made_before_the_point_changed(sm):
    p = plan(sm, SALES, "grant", "sales-finance", principal="user:ana.ruiz", grant_mode="read")
    points(sm)["sales-finance"]["Policy"] = json.dumps({"Version": "2012-10-17", "Statement": []})
    result = run(sm, p)
    assert result.status == "refused" and "changed after the plan was made" in result.message


def test_apply_keeps_access_point_calls_to_access_point_plans(sm):
    p = plan(sm, SALES, "grant", "sales-finance", principal="user:ana.ruiz", grant_mode="read")
    other = replace(p, action="cors")
    assert run(sm, other).status == "refused"
    sneaky = replace(p, calls=(*p.calls, Call("PutBucketVersioning", {"Bucket": SALES, "VersioningConfiguration": {"Status": "Suspended"}}, "sneaked in")))
    result = run(sm, sneaky)
    assert result.status == "refused" and "only access point calls" in result.message


def test_the_check_reports_points_changed_or_made_by_hand(sm):
    acct = sm.aws.account_id()

    def sales():
        result = check(sm.aws.s3, acct, sm.settings, control_for=lambda r: sm.aws.client("s3control", r))
        return next(b for b in result.buckets if b["bucket"] == SALES)
    assert sales()["status"] == "ok"
    points(sm)["sales-finance"]["Policy"] = json.dumps({"Version": "2012-10-17", "Statement": []})
    sm.aws.client("s3control", "us-east-1").create_access_point(AccountId=acct, Name="hand-made", Bucket=SALES)
    entry = sales()
    assert entry["status"] == "differs"
    found = {d["setting"]: d["found"] for d in entry["differences"]}
    assert found["Access point sales-finance"] == "its policy was changed by hand"
    assert found["Access point hand-made"] == "made by hand"
    assert "never changes them itself" in entry["message"]
    # The bucket's own repair plan has nothing to do for a point.
    assert "fix_plan" not in entry or not any("AccessPoint" in c["operation"] for c in entry["fix_plan"]["calls"])


def test_a_point_made_by_hand_leaves_the_rest_of_the_checks_words(sm):
    """The words on MFA delete (and on an old key permission, below) were replaced by the count of settings."""
    acct = sm.aws.account_id()
    sm.aws.world.buckets[SALES]["config"]["versioning"] = {"Status": "Enabled", "MFADelete": "Enabled"}

    def sales():
        result = check(sm.aws.s3, acct, sm.settings, control_for=lambda r: sm.aws.client("s3control", r))
        return next(b for b in result.buckets if b["bucket"] == SALES)
    before = sales()
    assert before["message"].startswith("As the recipe says. MFA delete is on")
    sm.aws.client("s3control", "us-east-1").create_access_point(AccountId=acct, Name="hand-made", Bucket=SALES)
    after = sales()
    assert after["message"] == before["message"].replace("As the recipe says.", "1 setting differs from the recipe.") + (
        " Access points made or changed by hand are listed; this tool never changes them itself.")


def test_an_old_key_permission_is_still_said_and_not_counted_beside_a_point_made_by_hand():
    from tidewater_s3.grants import OLD_KEY
    entry = {"status": "differs", "differences": [{"setting": OLD_KEY, "expected": "", "found": "someone"}],
             "message": "Its settings are as the recipe says. An old permission on its encryption key is left for someone."}
    points = [{"bucket": "b", "name": "p"}]
    with pytest.MonkeyPatch.context() as m:
        m.setattr(AP, "check_points", lambda *a: [{"setting": "Access point p", "expected": "", "found": "made by hand"}])
        sys.modules["tidewater_s3.check"]._access_points(entry, lambda r: None, {"r": points}, "1", "r", "b", None, {})
    assert entry["message"] == (
        "1 setting differs from the recipe. An old permission on its encryption key is left for someone. "
        "Access points made or changed by hand are listed; this tool never changes them itself.")


def test_the_check_says_when_points_cannot_be_read_and_carries_on(sm):
    class Denied:
        def list_tags_for_resource(self, **kw):
            return sm.aws.client("s3control", "us-east-1").list_tags_for_resource(**kw)
        def list_access_points(self, **kw):
            from tidewater_s3.sample import SampleError
            raise SampleError("AccessDenied")
    result = check(sm.aws.s3, sm.aws.account_id(), sm.settings, control_for=lambda r: Denied())
    entry = next(b for b in result.buckets if b["bucket"] == SALES)
    assert entry["access_points"] == "not read. " + NO_PERMISSION and entry["status"] == "ok"
    assert not result.errors


def test_a_change_plan_keeps_the_delegation_and_its_record(sm):
    p = plan_change(sm.aws.s3, sm.aws.account_id(), sm.settings, SALES, description="Nightly exports")
    put = next(c for c in p.calls if c.operation == "PutBucketPolicy") if any(
        c.operation == "PutBucketPolicy" for c in p.calls) else None
    assert any(s["Sid"] == DELEGATE_SID for s in p.expected["policy"]["Statement"])
    assert p.expected["tags"][TAG_ACCESS_POINTS] == "on"
    assert put is None or DELEGATE_SID in put.parameters["Policy"]


def test_the_record_tag_cannot_be_set_or_removed_by_hand(sm):
    with pytest.raises(PlanRefused, match="set by the tool"):
        plan_change(sm.aws.s3, sm.aws.account_id(), sm.settings, SALES, remove_tags=[TAG_ACCESS_POINTS])


def test_the_delegation_is_the_tools_own_in_who_can_reach_it_and_not_public(sm):
    doc = who_can_reach(sm.aws, sm.aws.account_id(), sm.settings, SALES)
    entry = next(e for e in doc["entries"] if e.get("sid") == DELEGATE_SID)
    assert entry["source"] == "access-points" and entry["who"] == "access points of this account"
    assert entry["public"] is False
    found = describe(sm.aws.s3("us-east-1"), SALES, sm.aws.account_id())
    assert exposure_facts(found, sm.aws.account_id(), found["tags"])["public_policy"] is False


# ------------------------------------------------------------ multi-region, allowed calls, role

def test_multi_region_points_are_read_in_us_west_2_and_listed_only(sm):
    ledgers = bucket(sm, "ledger-prod-use1")
    got = AP.multi_region(lambda r: sm.aws.client("s3control", r), sm.aws.account_id(), ledgers)
    assert [m["name"] for m in got] == ["ledgers-everywhere"] and got[0]["public_blocked"]
    assert AP.multi_region(lambda r: sm.aws.client("s3control", r), sm.aws.account_id(), SCRATCH) == []
    doc = AP.listing(sm.aws, sm.aws.account_id(), sm.settings, ledgers)
    assert doc["multi_region"][0]["name"] == "ledgers-everywhere" and "listed only" in AP.text(doc)
    with pytest.raises(Exception):   # never made, changed or removed: not in the allowed calls
        sm.aws.client("s3control", "us-west-2").create_multi_region_access_point(AccountId="1", Details={})


def test_allowed_calls_and_the_role_plan_name_every_access_point_call():
    assert set(AP.CONTROL_READS + AP.CONTROL_CHANGES) <= set(ALLOWED["s3control"])
    doc = role_policy(Settings())
    by_sid = {s.get("Sid"): s for s in doc["Statement"]}
    assert by_sid["ListAccessPoints"]["Action"] == ["s3:ListAccessPoints", "s3:ListMultiRegionAccessPoints"]
    manage = by_sid["ManageAccessPoints"]
    assert manage["Resource"] == "arn:aws:s3:*:*:accesspoint/*"
    assert set(manage["Action"]) == {"s3:CreateAccessPoint", "s3:DeleteAccessPoint", "s3:GetAccessPoint",
                                     "s3:GetAccessPointPolicy", "s3:GetAccessPointPolicyStatus",
                                     "s3:PutAccessPointPolicy", "s3:TagResource", "s3:UntagResource", "s3:ListTagsForResource"}
    assert not any(a.startswith("s3:") and "AccessPoint" in a for a in by_sid["BatchReplicationJobs"]["Action"])
    # Still never objects.
    assert not any("s3:GetObject" == a for s in doc["Statement"] if s.get("Effect") == "Allow"
                   for a in (s["Action"] if isinstance(s["Action"], list) else [s["Action"]])
                   if s.get("Sid") not in ("ReadStorageLensReport", "ReadAccessLogs", "ReadInventoryManifests"))


# ------------------------------------------------------------ command line

def cli_run(sm, *argv):
    out, err = io.StringIO(), io.StringIO()
    import tidewater_s3.cli as c
    old = c.LAST_GOOD.load
    c.LAST_GOOD.load = lambda path=None, **k: (sm.settings, "", [])
    try:
        code = cli.main(list(argv), aws=sm.aws, out=out, err=err)
    finally:
        c.LAST_GOOD.load = old
    return code, out.getvalue() + err.getvalue()


def test_cli_list_add_grant_and_remove(sm):
    code, said = cli_run(sm, "access-point", SALES, "list")
    assert code == 0 and "sales-finance: read only, folder curated/, any network, 1 grant" in said
    code, said = cli_run(sm, "access-point", SALES, "list", "--json")
    doc = json.loads(said)
    assert doc["access_points"][0]["grants"][0]["mode"] == "read" and doc["multi_region"] == []
    code, said = cli_run(sm, "access-point", SALES, "add", "web", "--folder", "raw", "--mode", "read-write",
                         "--details")
    assert code == 0 and "Access point on" in said and "CreateAccessPoint" in said and "crm-prod-web" not in points(sm)
    code, said = cli_run(sm, "access-point", SALES, "add", "web", "--folder", "raw", "--mode", "read-write", "--apply")
    assert code == 0 and "crm-prod-web" in points(sm)
    code, said = cli_run(sm, "grant", SALES, "user:ana.ruiz", "write", "--access-point", "crm-prod-web", "--apply")
    # Write given today is recorded with its own word (w: it deletes); an older "write" stays as it is (test_levels.py).
    assert code == 0 and "ana.ruiz w\"" in json.dumps(points(sm)["crm-prod-web"]["Tags"])
    code, said = cli_run(sm, "grant", SALES, "user:ana.ruiz", "write", "--access-point", "crm-prod-web", "--folder", "x")
    assert code != 0 and "leave out --folder" in said
    code, said = cli_run(sm, "access-point", SALES, "remove", "crm-prod-web", "--apply")
    assert code != 0 and "--confirm" in said and "crm-prod-web" in points(sm)
    code, said = cli_run(sm, "access-point", SALES, "remove", "crm-prod-web", "--apply", "--confirm", SALES)
    assert code == 0 and "crm-prod-web" not in points(sm)
    code, said = cli_run(sm, "access-point", SALES, "remove")
    assert code != 0 and "name the access point" in said


# ------------------------------------------------------------ console

def test_the_access_points_page_lists_points_with_search_filters_and_paging(sm):
    t = tool(sm)
    doc = t.page(f"buckets/{SALES}/access-points", {}, ME)
    assert doc["kind"] == "list" and doc["example"] is True
    assert [r["key"] for r in doc["rows"]] == ["sales-finance"]
    assert doc["rows"][0]["facets"] == {"mode": "Read only", "network": "Internet", "made": "This tool"}
    assert {f["key"] for f in doc["filters"]} == {"mode", "network", "made"} and doc["search"]
    assert doc["actions"][0]["form"].startswith(f"/v1/forms/{REQUEST_TYPE}_access_point?bucket=")
    control = sm.aws.client("s3control", "us-east-1")
    for i in range(130):
        control.create_access_point(AccountId=sm.aws.account_id(), Name=f"team-{i:03d}", Bucket=SALES)
    first = t.page(f"buckets/{SALES}/access-points", {}, ME)
    assert len(first["rows"]) == 101 and first["rows"][-1]["key"] == "next"
    second = t.page(f"buckets/{SALES}/access-points", {"after": "100"}, ME)
    assert len(second["rows"]) == 31 and second["rows"][-1]["key"] != "next"
    found = t.page(f"buckets/{SALES}/access-points", {"q": "team-12"}, ME)
    assert [r["key"] for r in found["rows"]] == [f"team-{i}" for i in range(120, 130)]
    ledgers = bucket(sm, "ledger-prod-use1")
    multi = t.page(f"buckets/{ledgers}/access-points", {}, ME)
    assert multi["rows"][0]["status"] == "Multi-Region (listed only)"


def test_a_point_page_offers_add_access_remove_and_its_grants(sm):
    t = tool(sm)
    doc = t.page(f"buckets/{SALES}/access-points/sales-finance", {}, ME)
    assert doc["kind"] == "detail" and doc["status"] == "As recorded"
    facts = {f["label"]: f["value"] for f in doc["facts"]}
    assert facts["Allows"] == "Read only, folder curated/" and facts["Block Public Access"] == "On"
    keys = [a["key"] for a in doc["actions"]]
    assert keys[0] == "grant" and keys[-1] == "remove-point"
    assert doc["actions"][-1]["confirm_name"] == SALES
    with pytest.raises(NotFound):
        t.page(f"buckets/{SALES}/access-points/sales-nothing", {}, ME)
    with pytest.raises(NotFound):
        t.page("buckets/old-website-backup-2019/access-points", {}, ME)


def test_console_plans_add_grant_and_remove_and_applies_them(sm):
    t = tool(sm)
    form = t.form(f"{REQUEST_TYPE}_access_point", {"bucket": SALES}, ME)
    assert [f["key"] for f in form["fields"] if f["kind"] != "hidden"] == ["point", "folder", "mode", "vpc"]
    # As the console sends it ({...submit.plan, fields: answers}): the fixed do: add rides in a hidden field.
    sent = {f["key"]: f.get("default", "") for f in form["fields"]} | {"point": "web2", "folder": "raw", "mode": "read"}
    assert t.plan({**form["submit"]["plan"], "fields": sent}, ME)["status"] == "planned"
    body = {"type": REQUEST_TYPE, "action": "access-point", "bucket": SALES,
            "fields": {"do": "add", "point": "web", "folder": "raw", "mode": "read-write"}}
    planned = t.plan(body, ME)
    assert t.apply({"plan": planned["plan"]}, ME)["status"] == "done"
    grant_form = t.form(f"{REQUEST_TYPE}_access_point_grant", {"bucket": SALES, "point": "crm-prod-web"}, ME)
    assert grant_form["submit"]["plan"]["fields"] == {"do": "grant", "point": "crm-prod-web"}
    sent = {f["key"]: f.get("default", "") for f in grant_form["fields"]} | {"who": "ana.ruiz", "level": "read"}
    assert t.plan({**grant_form["submit"]["plan"], "fields": sent}, ME)["status"] == "planned"
    planned = t.plan({**body, "fields": {"do": "grant", "point": "crm-prod-web", "who": "ana.ruiz", "level": "write"}}, ME)
    assert t.apply({"plan": planned["plan"]}, ME)["status"] == "done"
    planned = t.plan({**body, "fields": {"do": "grant", "point": "crm-prod-web", "who": "group/data-engineers",
                                         "level": "read"}}, ME)
    assert ":role:AWSReservedSSO_DataEngineer_" in planned["plan"]["request"]["principal"]
    with pytest.raises(PlanRefused, match="Only a role or user in this account"):
        t.plan({**body, "fields": {"do": "grant", "point": "crm-prod-web",
                                   "who": "arn:aws:iam::444455556666:role/x", "level": "read"}}, ME)
    planned = t.plan({**body, "fields": {"do": "remove", "point": "crm-prod-web"}}, ME)
    with pytest.raises(PlanRefused, match="type the bucket name back"):
        t.apply({"plan": planned["plan"]}, ME)
    assert t.apply({"plan": planned["plan"], "confirm": SALES}, ME)["status"] == "done"
    assert "crm-prod-web" not in points(sm)


def test_the_access_card_shows_who_is_granted_on_each_point(sm):
    t = tool(sm)
    doc = t.page(f"buckets/{SALES}/who", {}, ME)
    shown = [f["value"] for f in doc["facts"] if f["label"] == "Access point"]
    assert shown == ["sales-finance: Farah Haddad (farah.haddad), Read"]
    reach = next(f for f in doc["facts"] if f["label"] == "Reach" and "access points" in f["value"])
    assert "made by tw-s3 for access points" in reach["details"]
    # The tool's own statement for access points is listed; with points, "don't share it" is not promised.
    public = next(f for f in doc["facts"] if f["label"] == "Public access")
    assert "don't share it" not in public["value"] and public["value"].startswith("Off. ")
    assert public["value"].endswith("Whether it is shared with another AWS account is not known: it has access points, "
                                    "and each has rules of its own.")
    links = {l["key"] for l in t.page(f"buckets/{SALES}", {}, ME)["links"]}
    assert "access-points" in links


# ------------------------------------------------------------ Give access on a point (never more than the point allows)

def test_give_access_on_a_read_only_point_offers_only_read_and_says_why(sm):
    """The sample's sales-finance point is read only, folder curated/: the form offers Read alone, with the line why,
    says what the point covers, and the plan refuses Add files with the same sentence."""
    t = tool(sm)
    form = t.form(f"{REQUEST_TYPE}_access_point_grant", {"bucket": SALES, "point": "sales-finance"}, ME)
    level = next(f for f in form["fields"] if f["key"] == "level")
    assert [c["value"] for c in level["choices"]] == ["read"] and level["help"] == "This access point is read only."
    assert form["title"] == "Give access on access point sales-finance"
    assert form["line"] == ("Choose who can use this access point and what they can do. "
                            "They only reach the folder curated/.")
    body = {"type": REQUEST_TYPE, "action": "access-point", "bucket": SALES,
            "fields": {"do": "grant", "point": "sales-finance", "who": "ana.ruiz", "level": "write"}}
    with pytest.raises(PlanRefused) as e:
        t.plan(body, ME)
    assert e.value.problems == {"level": "This access point is read only. Choose Read, or give the access on the bucket itself."}


def test_give_access_on_a_read_write_point_names_what_each_level_allows(sm):
    t = tool(sm)
    planned = t.plan({"type": REQUEST_TYPE, "action": "access-point", "bucket": SALES,
                      "fields": {"do": "add", "point": "web", "folder": "", "mode": "read-write"}}, ME)
    t.apply({"plan": planned["plan"]}, ME)
    form = t.form(f"{REQUEST_TYPE}_access_point_grant", {"bucket": SALES, "point": "crm-prod-web"}, ME)
    level = next(f for f in form["fields"] if f["key"] == "level")
    # The names and the line under the choice since 2026-12-23: the line follows the
    # choice, and the old version's being kept is said in the plan (the last line here).
    assert [c["label"] for c in level["choices"]] == ["Read", "Write", "Read/write"]
    assert level["help"] == "Open and download files."
    assert {k: v["help"] for k, v in level["vary"]["values"].items()} == {
        "read": "Open and download files.", "write": "Add, change and delete files, not open them.",
        "read-write": "Open, add, change and delete files."}
    doc = t.plan({"type": REQUEST_TYPE, "action": "access-point", "bucket": SALES,
                  "fields": {"do": "grant", "point": "crm-prod-web", "who": "ana.ruiz", "level": "read-write"}}, ME)
    assert any("keeps its earlier version for 7 days, then it is gone for good. No level can delete a version directly" in n
               for n in doc["notes"])
    assert form["line"].endswith("It covers the whole bucket.")


def test_without_identity_center_a_bare_name_is_refused_on_both_give_access_forms(sm):
    """One check for both forms: without Identity Center a name could be nobody, so only an ARN of this account."""
    from dataclasses import replace
    t = tool(sm)
    t.s = replace(t.s, owner_directory="")
    form = t.form(f"{REQUEST_TYPE}_access_point_grant", {"bucket": SALES, "point": "sales-finance"}, ME)
    who = next(f for f in form["fields"] if f["key"] == "who")
    # The typed box with its example, or a search over the account's roles and users when they can be listed
    # (test_who_search.py).
    assert (who["help"] == web.WHO_HELP_ARN and "111122223333" in who["help"] if who["kind"] != "choice"
            else who["search"] is True and all(c["value"].startswith("arn:aws:iam::") for c in who["choices"]))
    for body in ({"type": REQUEST_TYPE, "action": "access-point", "bucket": SALES,
                  "fields": {"do": "grant", "point": "sales-finance", "who": "ana.ruiz", "level": "read"}},
                 {"type": REQUEST_TYPE, "action": "grant", "bucket": SALES, "fields": {"who": "ana.ruiz", "level": "read"}}):
        with pytest.raises(PlanRefused) as e:
            t.plan(body, ME)
        assert e.value.problems["who"].startswith(web.WHO_HELP_ARN)
    role = f"arn:aws:iam::{sm.aws.account_id()}:role/reports-app"
    assert t.plan({"type": REQUEST_TYPE, "action": "access-point", "bucket": SALES,
                   "fields": {"do": "grant", "point": "sales-finance", "who": role, "level": "read"}}, ME)["status"] == "planned"


def test_the_refusals_say_what_the_who_help_says(sm):
    """The scan reads refusals as written, so the words are written out there; they stay the field's own help."""
    from dataclasses import replace
    t = tool(sm)
    for directory, help_words in (("identity-center", web.WHO_HELP_LIST), ("", web.WHO_HELP_ARN)):
        t.s = replace(t.s, owner_directory=directory)
        with pytest.raises(PlanRefused) as e:
            t._refuse_empty_who()
        assert e.value.problems == {"who": help_words}


def test_only_from_vpc_lists_the_regions_vpcs_and_falls_back_to_typing_an_id(sm, monkeypatch):
    """With the role's ec2:DescribeVpcs the field is a pull-down (Any network first, name and id, Other… for an id); when
    the list cannot be read it is the typed box saying how to get the list. "any" plans as no VPC."""
    t = tool(sm)

    class Ec2:
        def __init__(self, vpcs):
            self.vpcs = vpcs

        def get_paginator(self, op):
            assert op == "describe_vpcs"
            vpcs = self.vpcs

            class Pages:
                def paginate(self):
                    if isinstance(vpcs, Exception):
                        raise vpcs
                    return [{"Vpcs": vpcs}]
            return Pages()
    real = t.aws.client
    vpcs = [{"VpcId": "vpc-0a1b2c3d4e5f60718", "Tags": [{"Key": "Name", "Value": "apps"}]}, {"VpcId": "vpc-1234abcd"}]
    monkeypatch.setattr(t.aws, "client", lambda service, region: Ec2(vpcs) if service == "ec2" else real(service, region))
    field = next(f for f in t.form(f"{REQUEST_TYPE}_access_point", {"bucket": SALES}, ME)["fields"] if f["key"] == "vpc")
    assert field["kind"] == "choice" and field["default"] == "any" and field["allow_other"] is True
    assert [c["label"] for c in field["choices"]] == ["Any network", "apps (vpc-0a1b2c3d4e5f60718)", "vpc-1234abcd"]
    assert field["vary"]["values"]["any"]["help"] == POINT.VPC_HELP_ANY and field["help"] == POINT.VPC_HELP_ONE
    assert field["row"]["says"] == {"other": "Only from {answer}", "values": {
        "any": "Works from any network", "vpc-0a1b2c3d4e5f60718": "Only from apps", "vpc-1234abcd": "Only from vpc-1234abcd"}}
    listed = next(f for f in explain(t.form(f"{REQUEST_TYPE}_access_point", {"bucket": SALES}, ME))["fields"] if f["key"] == "vpc")
    assert listed["help"] == field["help"]                       # no explanation of VPC is added after it
    body = {"type": REQUEST_TYPE, "action": "access-point", "bucket": SALES,
            "fields": {"do": "add", "point": "web", "folder": "", "mode": "read", "vpc": "any"}}
    assert t.plan(body, ME)["plan"]["request"].get("vpc", "") == ""
    vpcs = Exception("AccessDenied: not authorized to perform ec2:DescribeVpcs")
    field = next(f for f in t.form(f"{REQUEST_TYPE}_access_point", {"bucket": SALES}, ME)["fields"] if f["key"] == "vpc")
    assert field.get("kind", "text") == "text" and field["help"] == POINT.VPC_HELP_TYPED
    assert field["help"].startswith("Leave empty unless only one private AWS network should reach it.")     # the product owner's words
    served = next(f for f in explain(t.form(f"{REQUEST_TYPE}_access_point", {"bucket": SALES}, ME))["fields"] if f["key"] == "vpc")
    assert served["help"] == field["help"]                       # no explanation of VPC is added after it: one line
    assert field["placeholder"] == "vpc-0a1b2c3d4e5f60718"       # what an id looks like, in the box


def test_the_access_point_form_says_what_an_access_point_is_and_where_to_give_access(sm):
    form = tool(sm).form(f"{REQUEST_TYPE}_access_point", {"bucket": SALES}, ME)
    assert form["title"] == "New access point" and form["look"] == "calm"
    assert form["line"] == (f"An access point is a second address for the bucket {SALES}, with its own rules. Use one to give an app or "
                            "team access to just one folder.")
    by = {f["key"]: f for f in form["fields"]}
    assert by["point"]["help"] == "Its full name will be crm-prod-.... The project and environment come from the bucket."
    assert by["point"]["help_typed"] == "Its full name will be crm-prod-{answer}. The project and environment come from the bucket."
    assert by["folder"]["help"] == "Leave it empty for the whole bucket."
    assert by["mode"]["help"] == "No one gets access yet. You choose who after it is made."
