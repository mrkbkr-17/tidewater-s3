"""What the pages keep about a bucket after an apply.

The service puts a changed bucket's new state into the last check, so pages show it before the next nightly one. That
record left out what the size alert and the savings tips go by: a bucket over its size limit lost its Needs you item
as soon as anything else about it was changed (access, the network rule, storage), until the next check. Made-up data
only; AWS and the network are refused."""

from __future__ import annotations

import pytest
from test_sample_pages import FORM_CASES, Settings, form_body, no_aws, service  # noqa: F401
from tidewater_s3.check import tag_facts

BUCKET = "crm-prod-use1-k3x9"


def apply(call, key: str, answers: dict | None = None) -> None:
    query, given = FORM_CASES[key]
    _, form = call("GET", f"/v1/forms/{key}{query}")
    status, planned = call("POST", "/v1/plan", form_body(form, given if answers is None else answers))
    assert status == 200 and planned["status"] == "planned", planned
    status, done = call("POST", "/v1/apply", {"plan": planned["plan"], "confirm": planned.get("confirm_name") or ""})
    assert status == 200 and done["status"] == "done", done


@pytest.mark.parametrize("key", [k for k, (query, _) in FORM_CASES.items()
                                 if BUCKET in query and k != "s3_bucket_limit"])
def test_the_size_alert_stays_after_another_change(no_aws, tmp_path, key):  # noqa: F811
    sample, call = service(Settings(), tmp_path)
    apply(call, "s3_bucket_limit")           # 123 GB: the sample's bucket holds more
    item = f"size:{BUCKET}"
    assert item in [i["id"] for i in call("GET", "/v1/needs")[1]["items"]]
    apply(call, key)
    assert item in [i["id"] for i in call("GET", "/v1/needs")[1]["items"]]
    # What is kept is what the bucket's tags now say, as the nightly check would write it.
    world = sample.aws.world.buckets[BUCKET]
    tags = {t["Key"]: t["Value"] for t in world["config"]["tagging"]["TagSet"]}
    assert tags["TwSizeLimitGB"] == "123"
    kept = sample.state.entry(BUCKET)
    assert {k: kept.get(k) for k in tag_facts(tags, world["region"])} == tag_facts(tags, world["region"])


def test_a_removed_limit_is_gone(no_aws, tmp_path):  # noqa: F811
    _, call = service(Settings(), tmp_path)
    apply(call, "s3_bucket_limit")
    apply(call, "s3_bucket_limit", {"limit_gb": "off"})
    apply(call, "s3_bucket_access")
    assert f"size:{BUCKET}" not in [i["id"] for i in call("GET", "/v1/needs")[1]["items"]]
