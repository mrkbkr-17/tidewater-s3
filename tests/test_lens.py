"""S3 Storage Lens's free daily report: the plan to turn it on, apply, and the nightly read.
Made-up account, buckets and report rows; nothing reaches AWS."""

from __future__ import annotations

import gzip
import json
from datetime import datetime, timedelta, timezone

import pytest
from conftest import ACCOUNT, FakeAws
from tidewater_s3 import lens as LENS
from tidewater_s3 import overview as OV
from tidewater_s3.apply import apply_plan
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.settings import from_dict

LOG = "demo-access-logs"
S = from_dict({"regions": ["us-east-1"], "access_log_buckets": {"us-east-1": LOG}})
CONFIG = {"ConfigId": LENS.LENS_ID, "AccountId": ACCOUNT}


def policy(with_lens: bool = True) -> dict:
    st = [LENS.lens_statement(LOG, ACCOUNT, "us-east-1", "storage-lens")] if with_lens else []
    return {"Policy": json.dumps({"Version": "2012-10-17", "Statement": st})}


def missing(stub) -> None:
    stub.add_client_error("get_storage_lens_configuration", service_error_code="NoSuchConfiguration",
                          http_status_code=404, expected_params=CONFIG)


def test_turning_on_is_one_free_call_after_the_log_bucket_allows_it():
    aws = FakeAws()
    control, s3 = aws.stubber("s3control", "us-east-1"), aws.stub()
    missing(control)
    s3.add_response("get_bucket_policy", policy(False), {"Bucket": LOG, "ExpectedBucketOwner": ACCOUNT})
    with pytest.raises(PlanRefused) as e:
        LENS.plan_lens(aws.client("s3control", "us-east-1"), aws.s3("us-east-1"), ACCOUNT, S, True)
    assert "setup --log-buckets" in e.value.problems["destination"]

    missing(control)
    s3.add_response("get_bucket_policy", policy(), {"Bucket": LOG, "ExpectedBucketOwner": ACCOUNT})
    plan = LENS.plan_lens(aws.client("s3control", "us-east-1"), aws.s3("us-east-1"), ACCOUNT, S, True)
    assert [c.operation for c in plan.calls] == ["PutStorageLensConfiguration"]
    config = plan.calls[0].parameters["StorageLensConfiguration"]
    assert config["AccountLevel"] == {"BucketLevel": {}}          # free metrics only: nothing billed
    dest = config["DataExport"]["S3BucketDestination"]
    assert dest["Arn"] == f"arn:aws:s3:::{LOG}" and dest["Prefix"] == "storage-lens" and dest["Format"] == "CSV"
    assert plan.expected["storage_lens"] == {"enabled": True, "bucket": LOG, "prefix": "storage-lens",
                                             "format": "CSV", "paid_extras": False}
    assert any(n.startswith("Free") for n in plan.notes)
    assert plan.action == "lens" and plan.bucket == LOG


def test_apply_makes_the_plan_again_then_reads_it_back():
    aws = FakeAws()
    control, s3 = aws.stubber("s3control", "us-east-1"), aws.stub()
    missing(control)
    s3.add_response("get_bucket_policy", policy(), {"Bucket": LOG, "ExpectedBucketOwner": ACCOUNT})
    plan = LENS.plan_lens(aws.client("s3control", "us-east-1"), aws.s3("us-east-1"), ACCOUNT, S, True)
    config = plan.calls[0].parameters["StorageLensConfiguration"]
    s3.add_response("get_bucket_location", {}, {"Bucket": LOG, "ExpectedBucketOwner": ACCOUNT})
    missing(control)
    s3.add_response("get_bucket_policy", policy(), {"Bucket": LOG, "ExpectedBucketOwner": ACCOUNT})
    control.add_response("put_storage_lens_configuration", {}, {**CONFIG, "StorageLensConfiguration": config})
    control.add_response("get_storage_lens_configuration", {"StorageLensConfiguration": config}, CONFIG)
    result = apply_plan(plan, aws.s3("us-east-1"), ACCOUNT, settings=S, sleep=lambda _: None,
                        target_for=lambda service, region: aws.client(service, region))
    control.assert_no_pending_responses()
    assert result.status == "done", result.message


def test_already_on_is_nothing_to_do_and_off_removes_only_it():
    aws = FakeAws()
    control, s3 = aws.stubber("s3control", "us-east-1"), aws.stub()
    config = LENS.lens_config(ACCOUNT, LOG, "storage-lens")
    control.add_response("get_storage_lens_configuration", {"StorageLensConfiguration": config}, CONFIG)
    s3.add_response("get_bucket_policy", policy(), {"Bucket": LOG, "ExpectedBucketOwner": ACCOUNT})
    assert LENS.plan_lens(aws.client("s3control", "us-east-1"), aws.s3("us-east-1"), ACCOUNT, S, True).calls == ()
    control.add_response("get_storage_lens_configuration", {"StorageLensConfiguration": config}, CONFIG)
    off = LENS.plan_lens(aws.client("s3control", "us-east-1"), aws.s3("us-east-1"), ACCOUNT, S, False)
    assert [(c.operation, c.parameters) for c in off.calls] == [("DeleteStorageLensConfiguration", CONFIG)]


def test_a_lens_plan_makes_only_lens_calls():
    aws = FakeAws()
    control, s3 = aws.stubber("s3control", "us-east-1"), aws.stub()
    missing(control)
    s3.add_response("get_bucket_policy", policy(), {"Bucket": LOG, "ExpectedBucketOwner": ACCOUNT})
    plan = LENS.plan_lens(aws.client("s3control", "us-east-1"), aws.s3("us-east-1"), ACCOUNT, S, True)
    from dataclasses import replace
    sneaky = replace(plan, action="change")
    result = apply_plan(sneaky, aws.s3("us-east-1"), ACCOUNT, settings=S, target_for=lambda *_: None)
    assert result.status == "refused"


# ---- reading the report

HEADER = "version_number,configuration_id,report_date,aws_account_number,aws_region,storage_class,record_type,record_value,bucket_name,metric_name,metric_value\n"
GIB = 1024 ** 3


def row(bucket: str, metric: str, value: float, cls: str = "STANDARD", kind: str = "BUCKET") -> str:
    return f"V_1,{LENS.LENS_ID},2026-12-15,{ACCOUNT},us-east-1,{cls},{kind},,{bucket},{metric},{int(value)}\n"


class FakeS3:
    def __init__(self, files: dict[str, bytes]) -> None:
        self.files, self.asked = files, []

    def list_objects_v2(self, Bucket, Prefix, Delimiter=None, ContinuationToken=None):
        self.asked.append(("list", Prefix))
        keys = sorted(k for k in self.files if k.startswith(Prefix))
        if Delimiter:
            folders = sorted({Prefix + k[len(Prefix):].split(Delimiter)[0] + Delimiter for k in keys
                              if Delimiter in k[len(Prefix):]})
            return {"CommonPrefixes": [{"Prefix": f} for f in folders]}
        return {"Contents": [{"Key": k, "Size": len(self.files[k])} for k in keys]}

    def get_object(self, Bucket, Key):
        self.asked.append(("get", Key))

        class Body:
            def __init__(self, b): self.b = b
            def read(self): return self.b
        return {"Body": Body(self.files[Key])}


def test_the_reader_reads_the_newest_day_and_only_the_two_figures():
    folder = LENS.report_folder(S, ACCOUNT)
    old = HEADER + row("demo-logs", "NonCurrentVersionStorageBytes", 99 * GIB)
    new = (HEADER + row("demo-logs", "NonCurrentVersionStorageBytes", 10 * GIB)
           + row("demo-logs", "NonCurrentVersionStorageBytes", 4 * GIB, "STANDARD_IA")
           + row("demo-raw", "IncompleteMultipartUploadStorageBytes", 2 * GIB)
           + row("demo-raw", "StorageBytes", 500 * GIB)
           + row("demo-logs", "NonCurrentVersionStorageBytes", 7 * GIB, kind="ACCOUNT")
           + row("someone-elses", "NonCurrentVersionStorageBytes", 50 * GIB))
    fake = FakeS3({f"{folder}dt=2026-12-14/a.csv": old.encode(),
                   f"{folder}dt=2026-12-15/b.csv.gz": gzip.compress(new.encode())})
    reader = LENS.ReportReader(fake, LOG, folder)
    got = LENS.read_report(reader, {"demo-logs", "demo-raw"})
    assert got["day"] == "2026-12-15"
    assert got["old_versions"] == {"gb": 14.0, "dollars": round(10 * 0.023 + 4 * 0.0125, 2)}
    assert got["unfinished_uploads"] == {"gb": 2.0, "dollars": 0.05}
    assert "someone-elses" not in got["per_bucket"]
    assert all(k.startswith(folder) for _, k in fake.asked)


def test_the_reader_refuses_anything_outside_its_folder():
    reader = LENS.ReportReader(FakeS3({}), LOG, "storage-lens/StorageLens/1/")
    for key in ("inventory/x.csv", "storage-lens/StorageLens/1/../../secret"):
        with pytest.raises(PermissionError):
            reader.get(key)
    assert LENS.read_report(reader) is None     # nothing written yet


# ---- the Overview card

NOW = datetime(2026, 12, 16, 15, 0, tzinfo=timezone.utc)


def hidden_card(**kw) -> dict:
    i = OV.Inputs(result={"buckets": [{"bucket": "demo-logs", "status": "ok"}]}, check_at=NOW - timedelta(hours=3),
                  history={"buckets": {}}, stats=None, stats_at=None, stats_problem=None, tips=[], metrics_on=[],
                  activity=[], drift_since={}, hidden=kw.get("hidden"), timeline=None, needs=0, now=NOW)
    return next(p for r in OV.build(i)["board"] for p in r["panels"] if p.get("key") == "hidden")


def test_the_card_has_no_turn_on_button_it_waits_then_shows():
    off = hidden_card(hidden={"off": "Turned off in the tool's settings"})
    assert off["rows"][0]["missing"] == "Turned off in the tool's settings"
    assert off["button"]["label"] == "See the clean-up plan"
    waiting = hidden_card(hidden={"waiting": "S3 writes the first daily report within 48 hours of setup."})
    assert waiting["rows"][0]["missing"] == "Waiting for S3's first daily report"
    shown = hidden_card(hidden={"old_versions": {"gb": 14.0, "dollars": 0.28},
                                "unfinished_uploads": {"gb": 0.0, "dollars": 0.0}, "day": "2026-12-15"})
    assert shown["rows"][0]["figure"] == "14 GB · $0.28" and shown["rows"][1]["figure"] == "No data"
    assert shown["line"].startswith("From S3's daily report of Dec 15")


# ---- on by default: setup turns it on with the log bucket

def test_setup_turns_the_free_report_on_once():
    from tidewater_s3.setup import plan_setup
    offline = plan_setup(S, None, None, log_buckets=True)
    put = [c for c in offline.calls if c.operation == "PutStorageLensConfiguration"]
    assert len(put) == 1 and put[0].service == "s3control" and put[0].region == "us-east-1"
    assert put[0].parameters["StorageLensConfiguration"]["AccountLevel"] == {"BucketLevel": {}}
    fresh = from_dict({"regions": ["us-east-1"]})           # a new log bucket gets the report too
    assert any(c.operation == "PutStorageLensConfiguration" for c in plan_setup(fresh, None, None, log_buckets=True).calls)
    off = from_dict({"regions": ["us-east-1"], "access_log_buckets": {"us-east-1": LOG}, "storage_lens_report": False})
    assert not any(c.operation == "PutStorageLensConfiguration" for c in plan_setup(off, None, None, log_buckets=True).calls)


def test_setup_leaves_it_when_already_on():
    from tidewater_s3.setup import _plan_lens_report, SetupPlan
    aws = FakeAws()
    control = aws.stubber("s3control", "us-east-1")
    control.add_response("get_storage_lens_configuration",
                         {"StorageLensConfiguration": LENS.lens_config(ACCOUNT, LOG, "storage-lens")}, CONFIG)
    plan = SetupPlan(ACCOUNT)
    _plan_lens_report(plan, S, aws.client, ACCOUNT, LOG)
    assert plan.calls == [] and plan.already == ["S3 Storage Lens's free daily report is on"]


# ---- the tool: the nightly read, Hidden cost's states

def test_the_tool_reads_it_and_shows_it(tmp_path):
    from tidewater_s3.state import State
    from tidewater_s3.web import BucketsTool

    aws = FakeAws()
    tool = BucketsTool(S, aws, State(tmp_path / "state"))
    assert "48 hours" in tool._hidden([{"bucket": "demo-logs"}])["waiting"]
    no_log = BucketsTool(from_dict({"regions": ["us-east-1"]}), aws, State(tmp_path / "s2"))
    assert no_log._hidden([])["off"].startswith("Needs a log bucket")
    off = BucketsTool(from_dict({"regions": ["us-east-1"], "access_log_buckets": {"us-east-1": LOG},
                                 "storage_lens_report": False}), aws, State(tmp_path / "s3"))
    assert off._hidden([]) == {"off": "Turned off in the tool's settings"}

    folder = LENS.report_folder(S, ACCOUNT)
    fake = FakeS3({f"{folder}dt=2026-12-15/a.csv": (HEADER + row("demo-logs", "NonCurrentVersionStorageBytes", 3 * GIB)).encode()})
    aws.report_reader = lambda region, bucket, prefix: LENS.ReportReader(fake, bucket, prefix)
    tool._read_lens()
    got = tool._hidden([{"bucket": "demo-logs", "status": "ok"}])
    assert got["old_versions"] == {"gb": 3.0, "dollars": 0.07} and got["day"] == "2026-12-15"

    def broken(*_):
        raise RuntimeError("no network")
    aws.report_reader = broken
    tool._read_lens()     # a failed read keeps the last figures and says why
    assert tool.state.lens()["problem"] == "RuntimeError" and tool._hidden([{"bucket": "demo-logs"}])["old_versions"]
