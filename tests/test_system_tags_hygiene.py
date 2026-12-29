"""Tags AWS adds itself (keys starting aws:) are never planned, diffed or mixed with the bucket's own.
Follows the live test of 2026-12-18 (GuardDuty's
aws:guardduty:malware-protection-enabled): every place the tool reads tags leaves them out, so no plan sets them,
the check never compares them and its JSON and the listings never show them; every tag write puts back the ones the
bucket has. Where people are shown them, apart from their own (a bucket's page, its Change form, a plan's note):
test_tag_shown_edges.py. Offline: the sample's made-up account."""
import io
import json

import pytest

from tidewater_s3 import access_points as AP
from tidewater_s3 import cli
from tidewater_s3 import tables as T
from tidewater_s3.apply import apply_plan
from tidewater_s3.check import check
from tidewater_s3.plan import Plan
from tidewater_s3.sample import SAMPLE_TABLE_BUCKET, SCAN_SYSTEM_TAG, Sample
from tidewater_s3.settings import Settings
from tidewater_s3.systemtags import is_system

BUCKET = "crm-prod-use1-k3x9"            # the sample's bucket with the access point sales-finance
EXPRESS = "example-cache--use1-az4--x-s3"
SYSTEM = {SCAN_SYSTEM_TAG: "", "aws:cloudformation:stack-name": "made-up-stack"}


@pytest.fixture
def sm(tmp_path, monkeypatch):
    import boto3

    def no_session(*a, **k):
        raise AssertionError("sample mode made a boto3 session")
    monkeypatch.setattr(boto3, "Session", no_session)
    monkeypatch.setattr(boto3, "client", no_session)
    s = Sample(Settings(), folder=tmp_path / "state")
    yield s
    s.close()


def acct(sm):
    return sm.aws.account_id()


def add_system(sm, name):
    """As AWS does: its own tags appear on the bucket without the tool."""
    sm.aws.world.buckets[name]["config"]["tagging"]["TagSet"] += [{"Key": k, "Value": v} for k, v in SYSTEM.items()]


def raw(sm, name):
    return {t["Key"]: t["Value"] for t in sm.aws.world.buckets[name]["config"]["tagging"]["TagSet"]}


def no_system(value):
    """Nothing anywhere in a document names an aws: tag key (keys or Key/Value pairs)."""
    text = json.dumps(value)
    return not any(k in text for k in SYSTEM)


def run(sm, p, confirm=None):
    p = Plan.from_dict(json.loads(json.dumps(p.to_dict())))
    return apply_plan(p, sm.aws.s3(p.region), acct(sm), confirm=confirm, settings=sm.settings,
                      target_for=lambda service, r: sm.aws.client(service, r))


def checked(sm, **kw):
    aws = sm.aws
    return check(aws.s3, acct(sm), sm.settings, control_for=lambda r: aws.client("s3control", r),
                 scan_for=aws.client, **kw)


def row(result, name):
    return next(b for b in result.buckets if b["bucket"] == name)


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


# ------------------------------------------------------------ the check (general purpose buckets)

def test_check_neither_shows_nor_compares_system_tags(sm):
    before = row(checked(sm), BUCKET)
    add_system(sm, BUCKET)
    after = row(checked(sm), BUCKET)
    assert not any(is_system(k) for k in after["tags"])
    assert after["status"] == before["status"] and after["differences"] == before["differences"]
    assert after["tags"] == before["tags"] and no_system(after)


def test_check_json_on_the_command_line_has_no_system_tags(sm):
    add_system(sm, BUCKET)
    code, said = cli_run(sm, "check", "--json")
    assert BUCKET in said   # 3 when the sample's other buckets differ
    assert no_system(json.loads(said))


def test_a_repair_plan_never_names_system_tags_and_keeps_them(sm):
    add_system(sm, BUCKET)
    env = raw(sm, BUCKET)["Environment"]
    sm.aws.world.buckets[BUCKET]["config"]["versioning"] = {"Status": "Suspended"}
    result = checked(sm, fix_plans=True)
    entry = row(result, BUCKET)
    assert entry["status"] == "differs" and BUCKET in result.plans
    plan = result.plans[BUCKET]
    assert no_system(plan.to_dict()) and no_system(entry["fix_plan"])
    assert run(sm, plan, confirm=BUCKET).status == "done"
    assert all(raw(sm, BUCKET).get(k) == v for k, v in SYSTEM.items()) and raw(sm, BUCKET)["Environment"] == env
    assert row(checked(sm), BUCKET)["status"] == "ok"


def test_adopt_again_never_names_system_tags(sm):
    add_system(sm, BUCKET)
    code, said = cli_run(sm, "adopt", BUCKET, "--json")
    assert no_system(said)


def test_how_to_reach_a_bucket_shows_no_system_tags(sm):
    add_system(sm, BUCKET)
    code, said = cli_run(sm, "access", BUCKET, "--json")
    assert no_system(said)


# ------------------------------------------------------------ directory buckets (S3 Express One Zone)

def test_directory_bucket_check_leaves_system_tags_out(sm):
    aws = sm.aws
    before = row(checked(sm), EXPRESS)
    add_system(sm, EXPRESS)
    after = row(checked(sm), EXPRESS)
    assert after["status"] == before["status"] == "ok" and after["differences"] == []
    assert after["tags"] == before["tags"] and no_system(after)
    from tidewater_s3 import express
    assert not any(is_system(k) for k in express.read_tags(aws.client("s3control", "us-east-1"), EXPRESS,
                                                            "us-east-1", acct(sm)))


# ------------------------------------------------------------ access points

def point(sm, name="sales-finance"):
    return next(p for (_, n), p in sm.aws.world.access_points.items() if n == name)


def test_access_point_system_tags_are_not_read_shown_or_a_change_by_hand(sm):
    before = row(checked(sm), BUCKET)
    point(sm)["Tags"].update(SYSTEM)
    after = row(checked(sm), BUCKET)
    assert after["differences"] == before["differences"] and after["status"] == before["status"]
    doc = AP.listing(sm.aws, acct(sm), sm.settings, BUCKET)
    p = next(p for p in doc["access_points"] if p["name"] == "sales-finance")
    assert p["status"] != "changed" and not p["problems"] and no_system(doc)
    found = AP.read_point(sm.aws.client("s3control", "us-east-1"), acct(sm), "us-east-1", "sales-finance")
    assert not any(is_system(k) for k in found["tags"])


def test_access_point_plans_never_tag_or_untag_system_tags(sm):
    point(sm)["Tags"].update(SYSTEM)
    p = AP.plan_access_point(sm.aws, acct(sm), sm.settings, BUCKET, "remove", "sales-finance")
    assert no_system(p.to_dict())
    p = AP.plan_access_point(sm.aws, acct(sm), sm.settings, BUCKET, "add", "team", mode="read")
    assert no_system(p.to_dict())


# ------------------------------------------------------------ table buckets (S3 Tables)

def test_table_bucket_show_and_list_leave_system_tags_out(sm):
    before = T.show(sm.aws, acct(sm), sm.settings, SAMPLE_TABLE_BUCKET)
    sm.aws.world.table_buckets["us-east-1", SAMPLE_TABLE_BUCKET]["tags"].update(SYSTEM)
    after = T.show(sm.aws, acct(sm), sm.settings, SAMPLE_TABLE_BUCKET)
    assert after["status"] == before["status"] and after["differences"] == before["differences"]
    assert after["tags"] == before["tags"] and no_system(after)
    assert no_system(T.listing(sm.aws, acct(sm), sm.settings))


def test_table_bucket_plans_never_name_system_tags(sm):
    sm.aws.world.table_buckets["us-east-1", SAMPLE_TABLE_BUCKET]["tags"].update(SYSTEM)
    p = T.plan_tables(sm.aws, acct(sm), sm.settings, "maintenance", SAMPLE_TABLE_BUCKET, "",
                      unreferenced_days=5)
    assert no_system(p.to_dict())
    assert run(sm, p, confirm=SAMPLE_TABLE_BUCKET).status == "done"
    assert all(sm.aws.world.table_buckets["us-east-1", SAMPLE_TABLE_BUCKET]["tags"].get(k) == v
               for k, v in SYSTEM.items())


# ------------------------------------------------------------ the S3-compatible engine on AWS
