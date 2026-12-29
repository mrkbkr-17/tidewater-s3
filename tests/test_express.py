"""Directory control calls only, with stand-in answers and the installed SDK model."""
from dataclasses import replace
from io import StringIO
import json

import pytest
from botocore.session import get_session
from botocore.validate import validate_parameters

from tidewater_s3 import express
from tidewater_s3.apply import apply_plan
from tidewater_s3.aws import ALLOWED
from tidewater_s3.check import check
from tidewater_s3.cli import main
from tidewater_s3.plan import Plan
from tidewater_s3.recipe import BucketRequest, PlanRefused, build_plan
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings
from tidewater_s3.setup import role_policy


def _plain(rows):
    """Error rows without the request ID and time AWS's answer gave them (test_request_id_errors.py checks those)."""
    return [{k: v for k, v in row.items() if k not in ("details", "support")} for row in rows]



@pytest.fixture
def sm(tmp_path):
    sample = Sample(Settings(), folder=tmp_path / "state")
    yield sample
    sample.close()


REQ = BucketRequest("example", "cache", "dev", "internal", 30, "us-east-1", folders=("temp=5",))


def plan(req=REQ, settings=Settings(), **kw):
    return build_plan(req, settings, **{"chosen_name": "example-test", "kind": "express", "zone": "use1-az4", **kw})


def run(sm, p, confirm=None):
    return apply_plan(p, sm.aws.s3(p.region), sm.aws.account_id(), confirm=confirm,
                      settings=sm.settings, target_for=sm.aws.client)


def test_offline_cli_and_model(tmp_path):
    out = StringIO()
    path = tmp_path / "plan.json"
    assert main(["new", "--offline", "--kind", "express", "--zone", "use1-az4", "--owner", "example",
                 "--retention", "30", "--environment", "dev", "--sensitivity", "internal",
                 "--plan-file", str(path), "--json"], out=out) == 0
    assert json.loads(out.getvalue())["plan"]["request"]["kind"] == "express"
    p = Plan.read(path)
    assert p.bucket.endswith("--use1-az4--x-s3")
    model = get_session().get_service_model("s3")
    for call in p.calls:
        assert call.operation in ALLOWED["s3"]
        validate_parameters(call.parameters, model.operation_model(call.operation).input_shape)
        assert "ExpectedBucketOwner" not in call.parameters
    assert "ListDirectoryBuckets" in ALLOWED["s3"]
    assert "ListTagsForResource" in ALLOWED["s3control"]
    allowed = json.dumps([st for st in role_policy()["Statement"] if st["Effect"] == "Allow"])
    assert "s3express:ListAllMyDirectoryBuckets" in allowed
    assert "CreateSession" not in allowed


@pytest.mark.parametrize("options", [{"zone": ""}, {"zone": "us-east-1a"}, {"kind": "general"},
                                     {"chosen_name": "a" * 55}, {"zone": "use1-az0"}])
def test_bad_names_and_zones(options):
    with pytest.raises(PlanRefused):
        plan(**options)


def test_lifecycle_cost_and_key(sm):
    restricted = replace(REQ, sensitivity="restricted")
    with pytest.raises(PlanRefused, match="cannot make a high-speed bucket with your own encryption key"):
        plan(restricted, sm.settings)
    sm.settings = replace(sm.settings, kms_keys={REQ.region: sm.settings.kms_keys[REQ.region].replace(":alias/", ":key/")},
                          express_cents_per_hundred_gb=900)
    p = plan(restricted, sm.settings)
    assert "9.00" in p.notes[-1]
    assert p.expected["encryption"]["BucketKeyEnabled"]
    assert [r["ID"] for r in p.expected["lifecycle"]] == [
        "expire-objects", "abort-unfinished-uploads", "expire-folder:temp/"]
    assert run(sm, p).ok
    with pytest.raises(PlanRefused):
        plan(replace(REQ, old_version_days=5))


def test_roundtrip_drift_and_empty_delete(sm, tmp_path):
    p = plan(settings=sm.settings, own_tags={"Team": "example"})
    path = tmp_path / "saved"
    p.write(path)
    result = run(sm, Plan.read(path))
    assert result.ok, result
    assert run(sm, p).status == "refused"
    aws = sm.aws
    def entry():
        found = check(aws.s3, aws.account_id(), sm.settings, control_for=lambda r: aws.client("s3control", r))
        return next(b for b in found.buckets if b["bucket"] == p.bucket)
    assert entry()["status"] == "ok"
    aws.s3(p.region).put_bucket_policy(Bucket=p.bucket, Policy="{}")
    assert entry()["differences"][0]["setting"] == "policy"
    delete = express.delete_plan(aws, aws.account_id(), sm.settings, p.bucket)
    assert run(sm, delete).status == "refused"
    aws.world.profiles[p.bucket] = {"objects": 1}
    assert run(sm, delete, p.bucket).status == "refused"
    aws.world.profiles[p.bucket]["objects"] = 0
    assert run(sm, delete, p.bucket).ok


def test_directory_paging():
    class Pages:
        def list_directory_buckets(self, **kw):
            if not kw:
                return {"Buckets": [{"Name": "first--use1-az4--x-s3"}], "ContinuationToken": "next"}
            assert kw == {"ContinuationToken": "next"}
            return {"Buckets": [{"Name": "last--use1-az4--x-s3"}]}
    assert list(express.names(Pages())) == ["first--use1-az4--x-s3", "last--use1-az4--x-s3"]


def test_directory_listing_keeps_only_directory_names():
    # Moto (the CI S3 stand-in) answers ListDirectoryBuckets with general purpose buckets too.
    class Mixed:
        def list_directory_buckets(self, **kw):
            return {"Buckets": [{"Name": "lstest-dev-use1-ab12"}, {"Name": "logs--use1-az4--x-s3"}, {}]}
    assert list(express.names(Mixed())) == ["logs--use1-az4--x-s3"]


def test_no_network_default_bypass():
    with pytest.raises(PlanRefused, match="network"):
        plan(settings=Settings(network_default={"internal": "vpce:vpce-01234567"}))


def test_tags_changed_after_delete_preview(sm):
    p = plan(settings=sm.settings)
    assert run(sm, p).ok
    delete = express.delete_plan(sm.aws, sm.aws.account_id(), sm.settings, p.bucket)
    sm.aws.world.buckets[p.bucket]["config"]["tagging"]["TagSet"] = []
    assert run(sm, delete, p.bucket).status == "refused"
    with pytest.raises(PlanRefused):
        express.delete_plan(sm.aws, sm.aws.account_id(), sm.settings, p.bucket)


def test_cost_override_and_kind(sm):
    from datetime import datetime, timezone
    from tidewater_s3.stats import collect, latest
    bucket = next(b for b in sm.state.last_check()["result"]["buckets"] if b.get("kind") == "express")
    stats = collect(sm.aws.cloudwatch, [bucket], datetime.now(timezone.utc), prices={"ExpressOneZoneStorage": 0.2})
    assert latest(stats["size_gb"]["Express"]) == pytest.approx(10, abs=0.05)
    assert latest(stats["cost"]) == pytest.approx(2, abs=0.02)


def test_express_calls_cannot_cross_plan_types(sm):
    p = plan(settings=sm.settings)
    general = build_plan(REQ, sm.settings, chosen_name="example-general")
    assert run(sm, replace(general, calls=p.calls)).status == "refused"
    assert run(sm, replace(p, calls=general.calls)).status == "refused"
    assert p.bucket not in sm.aws.world.buckets


def test_regional_failure_does_not_hide_other_directory_buckets(sm):
    from tidewater_s3.sample import SampleError

    class Denied:
        def list_directory_buckets(self):
            raise SampleError("AccessDenied")

    result = check(sm.aws.s3, sm.aws.account_id(), sm.settings, regions=("us-east-1",),
                   control_for=lambda r: sm.aws.client("s3control", r))
    assert any(b.get("kind") == "express" for b in result.buckets)
    result = check(lambda r: Denied() if r == "eu-west-1" else sm.aws.s3(r),
                   sm.aws.account_id(), sm.settings, control_for=lambda r: sm.aws.client("s3control", r))
    assert any(b.get("kind") == "express" for b in result.buckets)
    assert {"bucket": "Directory buckets", "region": "eu-west-1", "error": "AccessDenied"} in _plain(result.errors)
