"""tw-s3 check after a scan change that stopped half-way, and AWS's own tags in check's JSON (live test 2026-12-18).

Live, `scan on` made the GuardDuty plan and then its TwScan record tag was refused; the check said "ok" for that
bucket, because it only looked at GuardDuty for buckets with a TwScan record. Now a plan this tool made on a bucket
with no record makes the bucket differ (the console's attention tone). GuardDuty's
aws:guardduty:malware-protection-enabled tag also showed among the bucket's tags in check's JSON; AWS's own tags are
left out there, as from every other tag read.
"""
import json

import pytest

from tidewater_s3 import malware as scan
from tidewater_s3.apply import apply_plan
from tidewater_s3.check import CheckStopped, check
from tidewater_s3.plan import Plan
from tidewater_s3.recipe import TAG_MANAGED_BY
from tidewater_s3.sample import ACCOUNT, SCAN_SYSTEM_TAG, Sample, SampleError
from tidewater_s3.settings import Settings
from tidewater_s3.systemtags import KeepSystemTags
from tidewater_s3.web import STATUS_TONE

BUCKET = "crm-prod-use1-k3x9"


@pytest.fixture
def sm(tmp_path):
    sample = Sample(Settings(), folder=tmp_path)
    sample.aws.world.scans.clear()
    yield sample
    sample.close()


def run(sm, p):
    saved = Plan.from_dict(json.loads(json.dumps(p.to_dict())))
    return apply_plan(saved, sm.aws.s3(p.region), ACCOUNT, confirm=BUCKET, settings=sm.settings,
                      target_for=sm.aws.client)


def checked(sm, **kw):
    return check(sm.aws.s3, ACCOUNT, sm.settings, scan_for=sm.aws.client, fix_plans=True,
                 kms_for=lambda region: sm.aws.client("kms", region), **kw)


def row(sm):
    return next(b for b in checked(sm).buckets if b["bucket"] == BUCKET)


def raw_tags(sm):
    return {t["Key"]: t["Value"] for t in sm.aws.world.buckets[BUCKET]["config"]["tagging"]["TagSet"]}


def half_made(sm, monkeypatch, folder=""):
    """scan on whose record tag is refused after GuardDuty made the plan, as live."""
    def refused(self, **kw):
        raise SampleError("InvalidTag", "System tags cannot be removed by requester")

    with monkeypatch.context() as m:
        m.setattr(KeepSystemTags, "put_bucket_tagging", refused)
        result = run(sm, scan.plan_scan(sm.aws, ACCOUNT, sm.settings, BUCKET, "on", folder))
    assert result.status == "failed", result.message
    assert "TwScan" not in raw_tags(sm) and SCAN_SYSTEM_TAG in raw_tags(sm)


def test_plan_without_record_differs_not_ok(sm, monkeypatch):
    assert row(sm)["status"] == "ok"
    half_made(sm, monkeypatch)
    got = row(sm)
    assert got["status"] == "differs" and STATUS_TONE[got["status"]] == "attention"
    assert got["differences"][-1] == {"setting": "Malware scanning", "expected": "off (no TwScan record)",
                                      "found": "on, all uploads"}
    assert "TwScan record is missing" in got["message"]
    assert f"tw-s3 scan {BUCKET} on)" in got["message"] and f"tw-s3 scan {BUCKET} off" in got["message"]
    assert "fix_plan" not in got and "scan" not in got   # the generic repair never touches scanning


def test_finishing_it_with_scan_on_makes_it_ok(sm, monkeypatch):
    half_made(sm, monkeypatch)
    p = scan.plan_scan(sm.aws, ACCOUNT, sm.settings, BUCKET, "on")
    assert [c.operation for c in p.calls] == ["PutBucketTagging"]
    assert run(sm, p).status == "done"
    got = row(sm)
    assert got["status"] == "ok", got
    assert raw_tags(sm)["TwScan"] == "all"


def test_stopping_it_with_scan_off_makes_it_ok(sm, monkeypatch):
    half_made(sm, monkeypatch)
    p = scan.plan_scan(sm.aws, ACCOUNT, sm.settings, BUCKET, "off")
    assert [c.operation for c in p.calls] == ["DeleteMalwareProtectionPlan"]
    assert run(sm, p).status == "done"
    assert row(sm)["status"] == "ok" and not sm.aws.world.scans


def test_folder_named_in_the_repair(sm, monkeypatch):
    half_made(sm, monkeypatch, folder="incoming")
    got = row(sm)
    assert got["differences"][-1]["found"] == "on, folder incoming/"
    assert f"tw-s3 scan {BUCKET} on --folder incoming)" in got["message"]
    assert run(sm, scan.plan_scan(sm.aws, ACCOUNT, sm.settings, BUCKET, "on", "incoming")).status == "done"
    assert row(sm)["status"] == "ok"


def test_another_tools_plan_is_not_ours(sm):
    gd = sm.aws.client("guardduty", "us-east-1")
    gd.create_malware_protection_plan(Role=scan.role(ACCOUNT), Actions=scan.ACTIONS,
                                      ProtectedResource={"S3Bucket": {"BucketName": BUCKET}},
                                      Tags={TAG_MANAGED_BY: "someone-else"})
    assert row(sm)["status"] == "ok"


@pytest.mark.parametrize("code", ["AccessDeniedException", "BadRequestException"])
def test_guardduty_not_readable_says_nothing_and_asks_once(sm, monkeypatch, code):
    asked = []

    def refused(self, **kw):
        asked.append(self.region)
        raise SampleError(code, "no")

    from tidewater_s3.sample import FakeService
    monkeypatch.setattr(FakeService, "list_malware_protection_plans", refused)
    result = checked(sm)
    # The sample's one recorded scan (eu-west-1) still fails to read, as before; every bucket without a record is
    # as it was: GuardDuty refusing is no difference.
    assert [e["bucket"] for e in result.errors] == ["prod-support-attachments-111122223333-eu-west-1"]
    assert not any(d["setting"] == "Malware scanning" for b in result.buckets for d in b["differences"])
    assert next(b for b in result.buckets if b["bucket"] == BUCKET)["status"] == "ok"
    assert asked.count("us-east-1") == 1   # one try for the region's many buckets (eu-west-1's recorded scan asks too)


def test_signed_out_at_guardduty_stops_the_check(sm, monkeypatch):
    from tidewater_s3.sample import FakeService

    def expired(self, **kw):
        raise SampleError("ExpiredToken", "expired")

    monkeypatch.setattr(FakeService, "list_malware_protection_plans", expired)
    with pytest.raises(CheckStopped):
        checked(sm)


def test_without_scan_reads_guardduty_is_not_asked(sm, monkeypatch):
    half_made(sm, monkeypatch)
    result = check(sm.aws.s3, ACCOUNT, sm.settings)
    assert next(b for b in result.buckets if b["bucket"] == BUCKET)["status"] == "ok"


def test_aws_tags_left_out_of_check_json(sm):
    assert run(sm, scan.plan_scan(sm.aws, ACCOUNT, sm.settings, BUCKET, "on")).status == "done"
    assert SCAN_SYSTEM_TAG in raw_tags(sm)
    result = checked(sm)
    assert SCAN_SYSTEM_TAG not in json.dumps(result.to_dict())
    got = next(b for b in result.buckets if b["bucket"] == BUCKET)
    assert got["status"] == "ok" and got["tags"] and not any(k.lower().startswith("aws:") for k in got["tags"])
