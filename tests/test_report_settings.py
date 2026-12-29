"""Bucket report settings through the sample and Moto (Inventory uses the sample shim)."""

import pytest
from botocore import xform_name

from tidewater_s3 import lens
from tidewater_s3.aws import AwsAccess
from tidewater_s3.recipe import BucketRequest, build_plan
from tidewater_s3.sample import SampleAws
from tidewater_s3.settings import Settings
from tidewater_s3.state import State
from tidewater_s3.tiering import INVENTORY_ID
from tidewater_s3.web import BucketsTool
from test_s3_round_trip import backend, supplement_moto  # noqa: F401


def test_report_settings(backend, tmp_path, monkeypatch):
    region = "us-east-1"
    settings = Settings(regions=(region,))
    aws = AwsAccess() if backend is None else SampleAws(backend)
    account = aws.account_id()
    plan = build_plan(BucketRequest("sales", "reports", "dev", "internal", 90, region), settings, account)
    client = aws.s3(region)
    for call in plan.calls:
        getattr(client, xform_name(call.operation))(**call.parameters)
    if backend is None:
        supplement_moto(monkeypatch, account, plan.bucket)
    tool = BucketsTool(settings, aws, State(tmp_path))

    def facts():
        page = tool.page(f"buckets/{plan.bucket}", {}, None)
        return {f["label"]: f["value"] for f in page["facts"]}

    before = facts()
    assert before["Inventory"] == "off"
    assert before["Storage Lens"] == "not configured"
    client.put_bucket_inventory_configuration(Bucket=plan.bucket, Id=INVENTORY_ID, InventoryConfiguration={
        "Id": INVENTORY_ID, "IsEnabled": True, "Schedule": {"Frequency": "Daily"},
        "IncludedObjectVersions": "All", "Filter": {"Prefix": "raw/"},
        "Destination": {"S3BucketDestination": {"Bucket": "arn:aws:s3:::example-log", "Format": "Parquet"}}})
    control = aws.client("s3control", region)
    control.put_storage_lens_configuration(AccountId=account, ConfigId=lens.LENS_ID,
        StorageLensConfiguration=lens.lens_config(account, "example-log", "reports"))
    after = facts()
    assert after["Inventory"] == "daily to example-log, Parquet, all versions, folder raw/"
    assert after["Storage Lens"] == "on, daily CSV to example-log/reports"


@pytest.mark.parametrize("config,words", [
    ({}, "status unknown, export destination missing"),
    ({"IsEnabled": False}, "paused, export destination missing"),
    ({"IsEnabled": True, "DataExport": {"S3BucketDestination": {"Arn": "arn:aws:s3:::example-log"}}},
     "on, daily (format missing) to example-log"),
])
def test_partial_lens(config, words):
    assert lens.describe_report(config) == words


def test_empty_response_is_not_a_confirmed_absence():
    class EmptyControl:
        def get_storage_lens_configuration(self, **kwargs):
            return {}

    assert "unknown" in lens.describe_report(lens.current(EmptyControl(), "example"))
