"""Access points coverage: names, policies, network origin, changes
by hand and refusals, offline on the sample's made-up account and small stand-ins for S3 Control."""

import json
from dataclasses import replace

import pytest

from tidewater_s3 import access_points as AP
from tidewater_s3.change import locate
from tidewater_s3.grants import Grant, TAG_ACCESS_POINTS
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.sample import SampleError
from tidewater_s3.settings import Settings

from test_access_points import ME, SALES, SCRATCH, cli_run, plan, points, run, sm, tags_of, tool  # noqa: F401

ACCT = "111122223333"
VPC = "vpc-0a1b2c3d4e5f60718"


def tags(sm, name="sales-finance"):
    return points(sm)[name]["Tags"]


def grant_key(sm, name="sales-finance"):
    return next(k for k in tags(sm, name) if k.startswith("TwGrant"))


def raw_plan(sm, bucket, request):
    region, client = locate(sm.aws.s3, sm.settings, bucket, sm.aws.account_id())
    return AP.access_point_plan(sm.aws.client("s3control", region), client, sm.aws.account_id(), sm.settings, bucket,
                                region, request)


def listed(sm, bucket=SALES):
    return {p["name"]: p for p in AP.listing(sm.aws, sm.aws.account_id(), sm.settings, bucket)["access_points"]}


# ------------------------------------------------------------ names

@pytest.mark.parametrize("name,ok", [
    ("abc", True), ("a" * 50, True), ("ab", False), ("a" * 51, False), ("-abc", False), ("abc-", False),
    ("ab_c", False), ("Abc", False), ("a--b", False), ("xn--abc", False), ("team-s3alias", False),
    ("team--ol-s3", False), ("team-s3", True), ("9lives", True)])
def test_access_point_names_follow_s3s_rules(name, ok):
    assert (AP.name_problem(name) is None) is ok


@pytest.mark.parametrize("short", ["", "a" * 31, "-x", "x-", "UP", "a b", None, 7])
def test_a_short_name_of_the_wrong_shape_is_refused(short):
    with pytest.raises(PlanRefused) as e:
        AP.point_name(Settings(), "b", {"Owner": "dana"}, short)
    assert "point" in e.value.problems


def test_a_pattern_needing_a_value_the_bucket_lacks_is_refused():
    s = replace(Settings(), access_point_pattern="{environment}-{point}")
    with pytest.raises(PlanRefused, match="uses {environment}, which this bucket has no value for"):
        AP.point_name(s, "b", {"Owner": "dana"}, "team")
    assert AP.point_name(s, "b", {"Environment": "Dev"}, "team") == "dev-team"   # always lower case


def test_a_short_name_of_one_character_and_the_whole_name_at_its_limits():
    s = replace(Settings(), access_point_pattern="{bucket}-{point}")
    assert AP.point_name(s, "b" * 48, {}, "x") == "b" * 48 + "-x"
    with pytest.raises(PlanRefused, match="The full name has 51 characters. AWS allows 50"):
        AP.point_name(s, "b" * 49, {}, "x")
    with pytest.raises(PlanRefused, match="AWS keeps names that end with -s3alias for itself"):
        AP.point_name(replace(Settings(), access_point_pattern="{point}-s3alias"), "b", {}, "team")


@pytest.mark.parametrize("folder,want", [
    ("", ""), ("/", ""), ("  /a/b/ ", "a/b/"), ("a", "a/"), ("a.b/c_d=1/", "a.b/c_d=1/")])
def test_folders_are_literal_paths_ending_in_a_slash(folder, want):
    assert AP.check_folder(folder) == want


@pytest.mark.parametrize("folder", ["a//b", "./a", "a/../b", "a/*", "a b", "a?", None, ["a"]])
def test_folders_with_wildcards_dots_or_gaps_are_refused(folder):
    with pytest.raises(PlanRefused, match="literal folder" if folder == "a b" else "Enter one folder without"):
        AP.check_folder(folder)


@pytest.mark.parametrize("vpc,want", [(None, ""), ("", ""), (f" {VPC} ", VPC), ("vpc-0a1b2c3d", "vpc-0a1b2c3d")])
def test_vpc_ids_short_and_long(vpc, want):
    assert AP.check_vpc(vpc) == want


@pytest.mark.parametrize("vpc", ["vpc-0A1B2C3D", "vpc-123", "vpce-0a1b2c3d", "subnet-0a1b2c3d", 12, ["vpc-0a1b2c3d"]])
def test_other_ids_are_not_a_vpc(vpc):
    with pytest.raises(PlanRefused, match="a VPC id"):
        AP.check_vpc(vpc)


# ------------------------------------------------------------ policies

def test_a_read_write_point_on_the_whole_bucket_has_only_the_tls_statement():
    p = AP.Point("ops", "b", "", "read-write")
    doc = p.policy("us-east-1", ACCT)
    arn = AP.point_arn("us-east-1", ACCT, "ops")
    assert doc["Statement"] == [{"Sid": "TwApTlsOnly", "Effect": "Deny", "Principal": {"AWS": "*"}, "Action": "s3:*",
                                 "Resource": [arn, f"{arn}/object/*"],
                                 "Condition": {"Bool": {"aws:SecureTransport": "false"}}}]
    assert p.words() == "ops: read and write, the whole bucket"
    assert p.record(Settings())["TwFolder"] == "/" and "TwVpc" not in p.record(Settings())


def test_a_read_point_denies_every_write_on_every_object():
    doc = AP.Point("r", "b", "f/", "read").policy("eu-west-1", ACCT)
    deny = next(s for s in doc["Statement"] if s["Sid"] == "TwApReadOnly")
    assert {"s3:PutObject", "s3:DeleteObject", "s3:DeleteObjectVersion", "s3:AbortMultipartUpload"} <= set(deny["Action"])
    assert deny["Resource"] == f"arn:aws:s3:eu-west-1:{ACCT}:accesspoint/r/object/*"
    assert all(s["Effect"] == "Deny" for s in doc["Statement"])


def test_grant_statements_are_aimed_at_the_point_and_never_at_the_bucket():
    g = Grant.parse(f"arn:aws:iam::{ACCT}:role/etl", "read-write", "f/")
    p = AP.Point("w", "b", "f/", "read-write", VPC, (g,))
    doc = p.policy("us-east-1", ACCT)
    text = json.dumps(doc)
    assert "arn:aws:s3:::b" not in text and "s3:GetBucketLocation" not in text
    mine = [s for s in doc["Statement"] if s["Sid"].startswith("TwGrant")]
    assert mine and all(s["Effect"] == "Allow" for s in mine)
    record = p.record(Settings())
    assert record["TwVpc"] == VPC and record[g.sid] == f"{g.principal} read-write"
    assert p.words().endswith(f", only from {VPC}")
    assert p.expected("us-east-1", ACCT, Settings())["network"] == "VPC"


def test_aiming_keeps_a_single_action_a_string():
    out = AP._aimed({"Sid": "x", "Action": ["s3:ListBucket", "s3:GetBucketLocation"], "Resource": "arn:aws:s3:::b"},
                    "b", "arn:ap")
    assert out["Action"] == "s3:ListBucket" and out["Resource"] == "arn:ap"


# ------------------------------------------------------------ reading points

class Pages:
    """S3 Control stand-in: points in pages of two, a policy that is not JSON, errors on demand."""

    def __init__(self, n=5, policy="not json", error_get="", error_policy="", error_tags=False):
        self.n, self.policy, self.error_get, self.error_policy, self.error_tags = n, policy, error_get, error_policy, error_tags
        self.calls = []

    def list_access_points(self, **kw):
        self.calls.append(kw)
        start = int(kw.get("NextToken") or 0)
        names = [f"p{i}" for i in range(self.n)][start:start + 2]
        more = start + 2 < self.n
        return {"AccessPointList": [{"Name": n, "Bucket": "b", "NetworkOrigin": "VPC",
                                     "VpcConfiguration": {"VpcId": VPC}} for n in reversed(names)],
                **({"NextToken": str(start + 2)} if more else {})}

    def get_access_point(self, **kw):
        if self.error_get:
            raise SampleError(self.error_get)
        return {"Bucket": "b", "NetworkOrigin": "Internet"}

    def get_access_point_policy(self, **kw):
        if self.error_policy:
            raise SampleError(self.error_policy)
        return {"Policy": self.policy}

    def list_tags_for_resource(self, **kw):
        if self.error_tags:
            raise SampleError("AccessDenied")
        return {}


def test_points_are_read_in_pages_and_sorted():
    c = Pages(n=5)
    got = AP.list_points(c, ACCT, "b")
    assert [p["name"] for p in got] == ["p0", "p1", "p2", "p3", "p4"]
    assert [k.get("NextToken") for k in c.calls] == [None, "2", "4"] and all(k["Bucket"] == "b" for k in c.calls)
    assert got[0]["vpc"] == VPC and got[0]["network"] == "VPC"
    assert "Bucket" not in Pages(n=1).calls and all("Bucket" not in k for k in (lambda c: (AP.list_points(c, ACCT), c.calls)[1])(Pages(n=1)))


def test_a_policy_that_is_not_json_is_kept_as_unreadable_and_judged_changed():
    found = AP.read_point(Pages(policy="{not json"), ACCT, "us-east-1", "p0")
    assert found["policy"] == {"unreadable": "{not json"} and found["tags"] == {}
    assert AP.read_point(Pages(policy=""), ACCT, "us-east-1", "p0")["policy"] is None
    assert AP._policy(None) is None and AP._policy(b"\xff") == {"unreadable": "b'\\xff'"}


def test_a_point_with_no_policy_reads_as_none_and_other_errors_are_raised():
    assert AP.read_point(Pages(error_policy="NoSuchAccessPointPolicy"), ACCT, "us-east-1", "p0")["policy"] is None
    assert AP.read_point(Pages(error_get="NoSuchAccessPoint"), ACCT, "us-east-1", "p0") == {"exists": False}
    with pytest.raises(SampleError):
        AP.read_point(Pages(error_get="AccessDenied"), ACCT, "us-east-1", "p0")
    with pytest.raises(SampleError):
        AP.read_point(Pages(error_policy="AccessDenied"), ACCT, "us-east-1", "p0")


def test_unreadable_tags_keep_the_delegation_rather_than_cut_a_point_off():
    assert AP._ours(Pages(error_tags=True), ACCT, "us-east-1", "p0", Settings()) is True
    assert AP._ours(Pages(), ACCT, "us-east-1", "p0", Settings()) is False


class MultiPages:
    def __init__(self):
        self.tokens = []

    def list_multi_region_access_points(self, **kw):
        self.tokens.append(kw.get("NextToken"))
        if not kw.get("NextToken"):
            return {"AccessPoints": [{"Name": "z", "Status": "READY", "Regions": [{"Bucket": "b", "Region": "eu-west-1"}],
                                      "PublicAccessBlock": {"BlockPublicAcls": True}}], "NextToken": "t"}
        return {"AccessPoints": [{"Name": "a", "Status": "READY", "Regions": [{"Bucket": "b", "Region": "us-east-1"}]},
                                 {"Name": "other", "Regions": [{"Bucket": "c", "Region": "us-east-1"}]}]}


def test_multi_region_points_are_read_in_pages_from_us_west_2_only():
    m, regions = MultiPages(), []
    got = AP.multi_region(lambda r: (regions.append(r), m)[1], ACCT, "b")
    assert regions == ["us-west-2"] and m.tokens == [None, "t"]
    assert [p["name"] for p in got] == ["a", "z"]
    assert [p["public_blocked"] for p in got] == [False, False]   # no switches, or not all of them on


def test_the_list_says_when_multi_region_points_cannot_be_read(sm):
    real = sm.aws.client

    def client(service, region):
        if region == AP.MRAP_REGION:
            raise SampleError("AccessDenied")
        return real(service, region)
    sm.aws.client = client
    doc = AP.listing(sm.aws, sm.aws.account_id(), sm.settings, SALES)
    assert doc["multi_region_error"] == "AccessDenied" and doc["multi_region"] == []
    assert "Multi-Region Access Points could not be read." in AP.text(doc)


def test_a_bucket_with_no_points_lists_none(sm):
    doc = AP.listing(sm.aws, sm.aws.account_id(), sm.settings, SCRATCH)
    assert doc["access_points"] == [] and "  none" in AP.text(doc)


# ------------------------------------------------------------ network origin

def test_a_vpc_point_is_made_vpc_only_and_listed_with_its_vpc(sm):
    assert run(sm, plan(sm, SCRATCH, "add", "lab", folder="x", vpc=VPC)).status == "done"
    made = points(sm)["dana-kowal-dev-lab"]
    assert made["NetworkOrigin"] == "VPC" and made["VpcConfiguration"] == {"VpcId": VPC} and made["Tags"]["TwVpc"] == VPC
    p = listed(sm, SCRATCH)["dana-kowal-dev-lab"]
    assert p["status"] == "ok" and p["vpc"] == VPC and f", only from VPC {VPC}, 0 grants" in AP.point_line(p)


@pytest.mark.parametrize("change,problem", [
    (lambda p: p["Tags"].update(TwVpc=VPC), "its network is not as recorded"),
    (lambda p: p.update(NetworkOrigin="VPC", VpcConfiguration={"VpcId": VPC}), "its network is not as recorded"),
    (lambda p: p["Tags"].update(TwBucket=SCRATCH), "its record names another bucket"),
    (lambda p: p["PublicAccessBlockConfiguration"].update(RestrictPublicBuckets=False),
     "a Block Public Access switch is off")])
def test_what_s3_fixes_at_making_is_reported_and_grants_are_refused_before_any_change(sm, change, problem):
    change(points(sm)["sales-finance"])
    p = listed(sm)["sales-finance"]
    assert p["status"] == "changed" and problem in p["problems"]
    assert f"(changed by hand: {problem}" in AP.point_line(p)
    before = json.dumps(points(sm)["sales-finance"], sort_keys=True)
    for do, gmode, who in (("grant", "read", "user:ana.ruiz"), ("revoke", "read", "user:farah.haddad")):
        with pytest.raises(PlanRefused, match="remove it and add it again"):
            plan(sm, SALES, do, "sales-finance", principal=who, grant_mode=gmode)
    assert json.dumps(points(sm)["sales-finance"], sort_keys=True) == before
    # Removing it is the way back.
    assert run(sm, plan(sm, SALES, "remove", "sales-finance"), confirm=SALES).status == "done"


# ------------------------------------------------------------ changes by hand to the record

@pytest.mark.parametrize("key,value", [("TwMode", "write"), ("TwMode", ""), ("TwFolder", ""), ("TwFolder", "*"),
                                       ("TwFolder", "../x/"), ("TwFolder", "curated")])
def test_a_record_changed_by_hand_is_reported_never_rebuilt_into_a_policy(sm, key, value):
    tags(sm)[key] = value
    p = listed(sm)["sales-finance"]
    assert p["managed"] and p["status"] == "changed" and p["mode"] == ""
    assert p["problems"][0].startswith("sales-finance: its record (tags) was changed by hand")
    assert AP.point_line(p).startswith("sales-finance: sales-finance: its record")
    with pytest.raises(PlanRefused, match="record \\(tags\\) was changed by hand") as e:
        plan(sm, SALES, "grant", "sales-finance", principal="user:ana.ruiz", grant_mode="read")
    assert "remove" in e.value.problems["point"]   # the fix names the way back, not a repair that does not exist


@pytest.mark.parametrize("value", ["garbage", "user:farah.haddad", "", "user:farah.haddad read-write"])
def test_a_grant_tag_changed_by_hand_is_reported(sm, value):
    tags(sm)[grant_key(sm)] = value
    p = listed(sm)["sales-finance"]
    assert p["status"] == "changed" and "a grant tag was changed by hand" in p["problems"][0]


def test_a_grant_tag_above_its_points_mode_is_a_change_by_hand_even_with_the_right_key(sm):
    g = Grant.parse(f"person:{sm.aws.account_id()}:ana.ruiz", "read-write", "curated/")
    tags(sm)[g.sid] = f"{g.principal} read-write"
    p = listed(sm)["sales-finance"]
    assert p["status"] == "changed" and "a grant tag was changed by hand" in p["problems"][0]


def test_the_tools_own_point_with_a_broken_record_can_still_be_removed(sm):
    tags(sm)["TwMode"] = "everything"
    p = plan(sm, SALES, "remove", "sales-finance")
    assert [c.operation for c in p.calls] == ["DeleteAccessPoint", "PutBucketPolicy", "PutBucketTagging"]
    assert any("record (tags) was changed by hand; it is removed as it is" in n for n in p.notes)
    assert run(sm, p, confirm=SALES).status == "done" and points(sm) == {}
    assert TAG_ACCESS_POINTS not in tags_of(sm, SALES)


def test_the_console_offers_remove_on_a_point_whose_record_was_changed_by_hand(sm):
    tags(sm)["TwFolder"] = "*"
    doc = tool(sm).page(f"buckets/{SALES}/access-points/sales-finance", {}, ME)
    assert doc["status"] == "Changed by hand"
    assert [a["key"] for a in doc["actions"]] == ["remove-point"]
    assert any(f["label"] == "Attention" and "record (tags)" in f["value"] for f in doc["facts"])
    row = tool(sm).page(f"buckets/{SALES}/access-points", {}, ME)["rows"][0]
    assert row["facets"]["mode"] == "Not known" and row["status"] == "Changed by hand"


def test_a_hand_made_point_tagged_like_the_tools_is_judged_by_its_record(sm):
    control = sm.aws.client("s3control", "us-east-1")
    control.create_access_point(AccountId=sm.aws.account_id(), Name="copycat", Bucket=SALES,
                                Tags=[{"Key": "ManagedBy", "Value": sm.settings.managed_by}])
    p = listed(sm)["copycat"]
    assert p["managed"] and p["status"] == "changed"


def test_a_policy_put_back_by_a_grant_says_so(sm):
    points(sm)["sales-finance"]["Policy"] = json.dumps({"Version": "2012-10-17", "Statement": []})
    p = plan(sm, SALES, "grant", "sales-finance", principal="user:ana.ruiz", grant_mode="read")
    assert any("puts back the policy its record says" in n for n in p.notes)
    assert run(sm, p).status == "done"
    assert listed(sm)["sales-finance"]["status"] == "ok"


def test_a_point_with_two_grants_reads_back_as_made_whatever_order_they_were_given(sm):
    for who in ("user:ana.ruiz", "user:zoe.lam", "user:bo.chen"):
        assert run(sm, plan(sm, SALES, "grant", "sales-finance", principal=who, grant_mode="read")).status == "done"
        assert listed(sm)["sales-finance"]["status"] == "ok", who
    control = sm.aws.client("s3control", "us-east-1")
    assert AP.check_points(control, sm.aws.account_id(), "us-east-1", SALES, sm.settings, tags_of(sm, SALES)) == []
    sids = [s["Sid"] for s in json.loads(points(sm)["sales-finance"]["Policy"])["Statement"] if s["Sid"].startswith("TwGrant")]
    assert sids == sorted(sids)


# ------------------------------------------------------------ the check

def test_the_check_reports_a_missing_bucket_record_reading_points_itself(sm):
    control = sm.aws.client("s3control", "us-east-1")
    acct = sm.aws.account_id()
    t = {k: v for k, v in tags_of(sm, SALES).items() if k != TAG_ACCESS_POINTS}
    diffs = AP.check_points(control, acct, "us-east-1", SALES, sm.settings, t)
    assert diffs == [{"setting": "Access points", "expected": "the bucket's access point record",
                      "found": "no record (TwAccessPoints tag missing)"}]
    assert AP.check_points(control, acct, "us-east-1", SALES, sm.settings, tags_of(sm, SALES)) == []
    # Read once a region: only this bucket's points are judged.
    region_points = AP.list_points(control, acct)
    assert AP.check_points(control, acct, "us-east-1", SCRATCH, sm.settings, {}, region_points) == []


def test_the_check_names_a_broken_record(sm):
    tags(sm)["TwMode"] = "x"
    control = sm.aws.client("s3control", "us-east-1")
    diffs = AP.check_points(control, sm.aws.account_id(), "us-east-1", SALES, sm.settings, tags_of(sm, SALES))
    assert diffs[0]["setting"] == "Access point sales-finance" and "record (tags)" in diffs[0]["found"]


# ------------------------------------------------------------ refusals

def test_refusals_from_a_plan_file_or_body_of_the_wrong_shape(sm):
    with pytest.raises(PlanRefused, match="one of add, remove"):
        plan(sm, SALES, "rename", "sales-finance")
    for request, field in (({"do": ["add"], "point": "x"}, "do"), ({"do": "add", "point": "team", "mode": ["read"]}, "mode"),
                           ({"do": "add", "point": "team", "mode": {"r": 1}}, "mode"),
                           ({"do": "add", "point": "team", "folder": 3}, "folder"),
                           ({"do": "add", "point": "team", "vpc": 3}, "vpc"),
                           ({"do": "remove", "point": "x"}, "point"), ({"do": "grant", "point": ["a"]}, "point"),
                           ({"do": "grant", "point": "sales-finance", "principal": 5, "grant_mode": "read"}, "principal")):
        with pytest.raises(PlanRefused) as e:
            raw_plan(sm, SALES if request.get("do") != "add" else SCRATCH, request)
        assert field in e.value.problems, request


def test_a_name_taken_by_a_point_on_another_bucket_or_not_the_tools(sm):
    control = sm.aws.client("s3control", "us-east-1")
    control.create_access_point(AccountId=sm.aws.account_id(), Name="dana-kowal-dev-team", Bucket=SALES)
    with pytest.raises(PlanRefused, match="You already have an access point named dana-kowal-dev-team"):
        plan(sm, SCRATCH, "add", "team")
    with pytest.raises(PlanRefused, match="is on another bucket"):
        plan(sm, SCRATCH, "remove", "sales-finance")


def test_no_tag_space_left_on_the_bucket_or_the_point(sm):
    extra = {f"k{i}": "v" for i in range(50 - len(tags_of(sm, SCRATCH)))}
    sm.aws.world.buckets[SCRATCH]["config"]["tagging"]["TagSet"] += [{"Key": k, "Value": v} for k, v in extra.items()]
    with pytest.raises(PlanRefused, match="the access point record is kept in a tag") as e:
        plan(sm, SCRATCH, "add", "team")
    assert "remove 1 of the bucket's own tags first" in e.value.problems["bucket"]
    t = tags(sm)
    t.update({f"x{i}": "v" for i in range(50 - len(t))})
    with pytest.raises(PlanRefused, match="the point has no tag space left") as e:
        plan(sm, SALES, "grant", "sales-finance", principal="user:ana.ruiz", grant_mode="read")
    assert "Revoke a grant" in e.value.problems["principal"]


def test_a_grant_for_another_account_not_in_grant_accounts_is_refused(sm):
    with pytest.raises(PlanRefused, match="grant_accounts"):
        plan(sm, SALES, "grant", "sales-finance", principal="123456789012", grant_mode="read")


def test_a_read_write_point_takes_read_write_and_write_grants(sm):
    assert run(sm, plan(sm, SALES, "add", "rw", folder="raw", mode="read-write")).status == "done"
    for mode in ("write", "read-write"):
        p = plan(sm, SALES, "grant", "crm-prod-rw", principal="user:ana.ruiz", grant_mode=mode)
        assert run(sm, p).status == "done"
        # The new level replaces the one before (tests/test_level_changes.py has Keep both).
        assert listed(sm)["crm-prod-rw"]["status"] == "ok" and len(listed(sm)["crm-prod-rw"]["grants"]) == 1
    with pytest.raises(PlanRefused, match="on a read-write point: read, write, read-write"):
        plan(sm, SALES, "grant", "crm-prod-rw", principal="user:ana.ruiz", grant_mode="admin")


def test_the_command_line_refuses_a_bad_vpc_and_folder_before_any_change(sm):
    code, said = cli_run(sm, "access-point", SALES, "add", "web", "--vpc", "vpc-12")
    assert code != 0 and "a VPC id" in said and "crm-prod-web" not in points(sm)
    code, said = cli_run(sm, "access-point", SALES, "add", "web", "--folder", "a/*")
    assert code != 0 and "Enter one folder without * or ?" in said
    code, said = cli_run(sm, "access-point", SCRATCH, "list")
    assert code == 0 and "none" in said
