"""The bucket page's Archive tiers row says "on" once archive tiers are on.

The console's fresh-install check (scenario data-lake) makes a project bucket with the lake layout, presses Archive
tiers, picks on, plans and applies, opens the bucket again and reads the line under "Archive tiers": it must start
"on". The row used to start "archive after 90 days", so the check failed although the tiers were on. Replayed here
the way the console sends it, in sample mode on made-up data, offline.
"""

from __future__ import annotations

import re

import pytest
from test_sample_pages import NOW, no_aws, service  # noqa: F401  (no_aws is a fixture)
from tidewater_s3.settings import Settings
from tidewater_s3.tiering import describe_tiering, tiering_id


@pytest.fixture
def call(tmp_path, no_aws):  # noqa: F811
    _, call = service(Settings(), tmp_path)
    return call


def facts(call, name: str) -> dict[str, str]:
    status, page = call("GET", f"/v1/pages/buckets/{name}")
    assert status == 200, page
    return {f["label"]: f["value"] for f in page["facts"]}


def plan_apply(call, body: dict, name: str = "") -> dict:
    status, planned = call("POST", "/v1/plan", {"type": "s3_bucket", **body})
    assert status == 200, planned
    status, done = call("POST", "/v1/apply", {"plan": planned["plan"], "confirm": name or planned["plan"]["bucket"]})
    assert status == 200 and done["status"] == "done", done
    return planned["plan"]


def new_lake_bucket(call) -> str:
    status, form = call("GET", "/v1/forms/s3_bucket")
    assert status == 200
    fields = {f["key"]: f["default"] for f in form["fields"] if f.get("default") is not None}
    fields.update(scope="project", project="twcheck", environment="dev", owner="samantha-rivera", layout="lake",
                  sensitivity="internal", description="landing zone - made up")
    return plan_apply(call, {"action": "create", "fields": fields})["bucket"]


def check_reads(value: str) -> bool:
    """What the fresh-install check does: /^on/ on the line under the label."""
    return bool(re.match(r"^on", value or ""))


def test_data_lake_archive_tiers_row_reads_on_after_apply(call):
    name = new_lake_bucket(call)
    assert facts(call, name)["Archive tiers"] == "off"
    status, form = call("GET", f"/v1/forms/s3_bucket_tiering?bucket={name}")
    assert status == 200
    fields = {f["key"]: f.get("default", "") for f in form["fields"]}
    assert fields["choice"] == "on"           # the check picks on; the form starts there too
    plan_apply(call, {"action": "tiering", "bucket": name, "fields": fields}, name)
    row = facts(call, name)["Archive tiers"]
    assert check_reads(row), row
    assert row == "on: archive after 90 days, deep archive after 180 days (whole bucket)"
    plan_apply(call, {"action": "tiering", "bucket": name, "fields": {**fields, "choice": "off"}}, name)
    assert facts(call, name)["Archive tiers"] == "off"


def test_folder_tiers_row_reads_on(call):
    name = new_lake_bucket(call)
    plan_apply(call, {"action": "tiering", "bucket": name,
                      "fields": {"choice": "on", "folder": "raw/", "archive_days": "90", "deep_days": ""}}, name)
    assert facts(call, name)["Archive tiers"] == "on: archive after 90 days (folder raw/)"


def test_only_paused_tiers_do_not_read_on():
    paused = {"Id": tiering_id(""), "Status": "Disabled", "Filter": {},
              "Tierings": [{"Days": 90, "AccessTier": "ARCHIVE_ACCESS"}]}
    row = describe_tiering([paused])
    assert not check_reads(row) and "(paused)" in row
    running = {**paused, "Id": tiering_id("raw/"), "Status": "Enabled", "Filter": {"Prefix": "raw/"}}
    assert describe_tiering([paused, running]).startswith("on: ")
