"""Tags AWS keeps on a bucket (aws:...) survive every tag write (live test 2026-12-18).

GuardDuty's CreateMalwareProtectionPlan tags the bucket aws:guardduty:malware-protection-enabled; S3 then refuses a
PutBucketTagging that leaves it out (InvalidTag, "System tags cannot be removed by requester"), so scan on failed
half-way live. The sample account now behaves the same way.
"""
import json

import pytest

from tidewater_s3 import malware as scan
from tidewater_s3.apply import apply_plan
from tidewater_s3.change import bucket_tags, plan_change
from tidewater_s3.check import check
from tidewater_s3.plan import Plan
from tidewater_s3.sample import ACCOUNT, SCAN_SYSTEM_TAG, Sample, SampleError
from tidewater_s3.settings import Settings
from tidewater_s3.systemtags import KeepSystemTags, is_system, keep_system_tags, own
from tidewater_s3.verify import describe

BUCKET = "crm-prod-use1-k3x9"


@pytest.fixture
def sm(tmp_path):
    sample = Sample(Settings(), folder=tmp_path)
    yield sample
    sample.close()


def raw_tags(sm):
    return {t["Key"]: t["Value"] for t in sm.aws.world.buckets[BUCKET]["config"]["tagging"]["TagSet"]}


def run(sm, p, confirm=BUCKET):
    saved = Plan.from_dict(json.loads(json.dumps(p.to_dict())))
    return apply_plan(saved, sm.aws.s3(p.region), ACCOUNT, confirm=confirm, settings=sm.settings,
                      target_for=sm.aws.client)


def row(sm):
    result = check(sm.aws.s3, ACCOUNT, sm.settings, scan_for=sm.aws.client)
    return next(b for b in result.buckets if b["bucket"] == BUCKET)


def test_scan_on_then_off_keeps_guardduty_tag(sm):
    sm.aws.world.scans.clear()
    p = scan.plan_scan(sm.aws, ACCOUNT, sm.settings, BUCKET, "on")
    assert not any(is_system(t["Key"]) for c in p.calls if c.operation == "PutBucketTagging"
                   for t in c.parameters["Tagging"]["TagSet"])
    result = run(sm, p)
    assert result.status == "done", result.message
    tags = raw_tags(sm)
    assert tags["TwScan"] == "all" and SCAN_SYSTEM_TAG in tags
    assert row(sm)["status"] == "ok"
    assert not scan.plan_scan(sm.aws, ACCOUNT, sm.settings, BUCKET, "on").calls
    off = scan.plan_scan(sm.aws, ACCOUNT, sm.settings, BUCKET, "off")
    assert run(sm, off).status == "done"
    tags = raw_tags(sm)
    assert "TwScan" not in tags and SCAN_SYSTEM_TAG not in tags
    assert row(sm)["status"] == "ok"


def test_other_tag_writes_on_a_scanned_bucket(sm):
    sm.aws.world.scans.clear()
    assert run(sm, scan.plan_scan(sm.aws, ACCOUNT, sm.settings, BUCKET, "on")).status == "done"
    p = plan_change(sm.aws.s3, ACCOUNT, sm.settings, BUCKET, description="changed while scanned")
    assert run(sm, p).status == "done"
    assert raw_tags(sm)["Description"] == "changed while scanned" and SCAN_SYSTEM_TAG in raw_tags(sm)


def test_sample_refuses_like_s3(sm):
    s3 = sm.aws.s3("us-east-1")
    sm.aws.world.buckets[BUCKET]["config"]["tagging"]["TagSet"].append({"Key": SCAN_SYSTEM_TAG, "Value": ""})
    mine = [{"Key": k, "Value": v} for k, v in raw_tags(sm).items() if not is_system(k)]
    with pytest.raises(SampleError) as e:
        s3.put_bucket_tagging(Bucket=BUCKET, Tagging={"TagSet": mine})
    assert e.value.response["Error"]["Code"] == "InvalidTag"
    with pytest.raises(SampleError):
        s3.put_bucket_tagging(Bucket=BUCKET, Tagging={"TagSet": mine + [{"Key": "aws:made-up", "Value": ""}]})
    keep_system_tags(s3).put_bucket_tagging(Bucket=BUCKET, Tagging={"TagSet": mine + [{"Key": "Extra", "Value": "1"}]})
    assert raw_tags(sm)["Extra"] == "1" and SCAN_SYSTEM_TAG in raw_tags(sm)


def test_reads_leave_system_tags_out(sm):
    sm.aws.world.buckets[BUCKET]["config"]["tagging"]["TagSet"].append({"Key": "aws:cloudformation:stack-name",
                                                                        "Value": "x"})
    s3 = sm.aws.s3("us-east-1")
    assert not any(is_system(k) for k in bucket_tags(s3, BUCKET, ACCOUNT))
    assert not any(is_system(k) for k in describe(s3, BUCKET, ACCOUNT)["tags"])
    assert own({"aws:x": "1", "AWS:Y": "2", "Owner": "a"}) == {"Owner": "a"}


class Stub:
    def __init__(self, tags=None, read_error=None, fail_first=None):
        self.tags, self.read_error, self.fail_first, self.puts, self.reads = tags, read_error, fail_first, [], 0

    def get_bucket_tagging(self, **kw):
        self.reads += 1
        if self.read_error:
            raise SampleError(self.read_error)
        if self.tags is None:
            raise SampleError("NoSuchTagSet")
        return {"TagSet": [{"Key": k, "Value": v} for k, v in self.tags.items()]}

    def put_bucket_tagging(self, **kw):
        self.puts.append(kw)
        if self.fail_first:
            code, self.fail_first = self.fail_first, None
            raise SampleError(code)
        return {}

    def other(self):
        return "passed through"


def put(stub, tag_set):
    keep_system_tags(stub).put_bucket_tagging(Bucket="b", ExpectedBucketOwner="1", Tagging={"TagSet": tag_set})
    return stub.puts[-1]


def test_wrapper_sends_plan_unchanged_without_system_tags():
    sent = [{"Key": "Owner", "Value": "a"}]
    assert put(Stub({"Owner": "old"}), sent)["Tagging"]["TagSet"] == sent
    assert put(Stub(None), sent)["Tagging"]["TagSet"] == sent
    assert put(Stub(read_error="AccessDenied"), sent)["Tagging"]["TagSet"] == sent


def test_wrapper_adds_bucket_system_tags_and_drops_planned_ones():
    got = put(Stub({"Owner": "a", "aws:k": "v"}), [{"Key": "Owner", "Value": "b"}, {"Key": "aws:old", "Value": ""}])
    assert got["Tagging"]["TagSet"] == [{"Key": "Owner", "Value": "b"}, {"Key": "aws:k", "Value": "v"}]
    assert got["Bucket"] == "b" and got["ExpectedBucketOwner"] == "1"
    assert put(Stub({}), [{"Key": "aws:old", "Value": ""}])["Tagging"]["TagSet"] == []


def test_wrapper_reads_again_once_on_invalid_tag_only():
    stub = Stub({"aws:k": "v"}, fail_first="InvalidTag")
    put(stub, [])
    assert len(stub.puts) == 2 and stub.reads == 2
    stub = Stub({}, fail_first="AccessDenied")
    with pytest.raises(SampleError):
        put(stub, [])
    assert len(stub.puts) == 1


def test_wrapper_passes_other_calls_and_wraps_once():
    stub = Stub()
    wrapped = keep_system_tags(stub)
    assert wrapped.other() == "passed through"
    assert keep_system_tags(wrapped) is wrapped and isinstance(wrapped, KeepSystemTags)
    assert keep_system_tags(None) is None
