"""The Overview's storage numbers and the request-metrics switch (made-up buckets, stubbed AWS)."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from botocore.stub import ANY
from conftest import ACCOUNT, FakeAws
from test_b3 import NAME, NOW, check_doc, entry, world  # noqa: F401 (fixture)
from tidewater_s3 import stats as ST

GB = ST.GB
NOW_DT = datetime.fromtimestamp(NOW, timezone.utc)


def answers(days=10, gb=2.0, objects=100, extra=None):
    """CloudWatch's answer for one bucket: Standard storage growing 0.1 GB a day, objects steady."""
    def series(f):
        ts = [NOW_DT - timedelta(days=i) for i in range(days)]
        return {"Timestamps": ts, "Values": [f(i) for i in range(days)], "StatusCode": "Complete"}
    out = [{"Id": "s0_0", "Label": "", **series(lambda i: (gb - 0.1 * i) * GB)},
           {"Id": "o0", "Label": "", **series(lambda i: objects)}]
    return {"MetricDataResults": out + (extra or [])}


def test_collect_adds_up_size_objects_and_cost():
    aws = FakeAws()
    stub = aws.stubber("cloudwatch", "us-east-1")
    stub.add_response("get_metric_data", answers(), {"MetricDataQueries": ANY, "StartTime": ANY, "EndTime": ANY})
    st = ST.collect(lambda r: aws.client("cloudwatch", r), [{"bucket": NAME, "region": "us-east-1"}], NOW_DT)
    stub.assert_no_pending_responses()
    assert len(st["days"]) == ST.DAYS and st["days"][-1] == NOW_DT.strftime("%Y-%m-%d")
    assert list(st["size_gb"]) == ["Standard"] and ST.latest(st["size_gb"]["Standard"]) == 2.0
    assert ST.latest(st["objects"]) == 100 and ST.latest(st["cost"]) == round(2.0 * 0.023, 2)
    assert st["per_bucket"][NAME]["size_gb"] == 2.0 and st["requests"] == {} and st["errors"] == []
    assert st["per_bucket"][NAME]["standard_gb"] == 2.0
    assert st["size_gb"]["Standard"][0] is None   # days with no reading stay empty, not zero


def test_collect_reads_request_numbers_only_where_turned_on():
    aws = FakeAws()
    stub = aws.stubber("cloudwatch", "us-east-1")
    req = {"Id": "r0_0", "Label": "", "Timestamps": [NOW_DT], "Values": [42.0], "StatusCode": "Complete"}
    stub.add_response("get_metric_data", answers(extra=[req]), {"MetricDataQueries": ANY, "StartTime": ANY, "EndTime": ANY})
    st = ST.collect(lambda r: aws.client("cloudwatch", r), [{"bucket": NAME, "region": "us-east-1"}], NOW_DT,
                    metrics_on=[NAME])
    assert st["requests"]["Requests"][NAME][-1] == 42.0 and set(st["requests"]) == {"Requests", "Refused requests", "S3 errors"}


def test_overview_shows_cards_charts_and_keeps_the_numbers(world):
    world.state.save_check(check_doc(entry()))
    stub = world.aws.stubber("cloudwatch", "us-east-1")
    stub.add_response("get_metric_data", answers(), {"MetricDataQueries": ANY, "StartTime": ANY, "EndTime": ANY})
    over = world.call("GET", "/v1/pages/overview")[1]
    cards = {c["label"]: c for c in over["cards"]}
    assert cards["Total size"]["value"] == 2.0 and cards["Total size"]["context"] == "+0.7 GB this week"
    assert cards["Objects"]["value"] == 100 and cards["Est. monthly cost"]["unit"] == "$"
    # The daily charts left the Overview (2026-12-16 brief): the board draws the same numbers.
    data = next(p for r in over["board"] for p in r["panels"] if p.get("key") == "size")
    assert "charts" not in over and data["value"] == "2" and data["unit"] == "GB"
    # read again from the state folder, not CloudWatch, until stats_refresh_hours have passed
    assert world.call("GET", "/v1/pages/overview")[1]["cards"] == over["cards"]
    stub.assert_no_pending_responses()


def test_request_metrics_turn_on_with_the_cost_shown_then_off(world):
    world.state.save_check(check_doc(entry()))
    s3 = world.aws.stub()
    me = {"Bucket": NAME, "ExpectedBucketOwner": ACCOUNT}
    cfg = {"Bucket": NAME, "Id": "EntireBucket", "ExpectedBucketOwner": ACCOUNT}
    tags = {"TagSet": [{"Key": "ManagedBy", "Value": "tidewater-buckets"}, {"Key": "Owner", "Value": "sales"}]}
    s3.add_response("get_bucket_location", {}, me)
    s3.add_response("get_bucket_tagging", tags, me)
    s3.add_client_error("get_bucket_metrics_configuration", service_error_code="NoSuchConfiguration",
                        http_status_code=404, expected_params=cfg)
    code, planned = world.call("POST", "/v1/plan", {"type": "s3_bucket", "action": "metrics", "bucket": NAME, "on": True})
    assert code == 200, planned
    assert "4.80" in " ".join(planned["plan"]["notes"])
    assert [c["operation"] for c in planned["plan"]["calls"]] == ["PutBucketMetricsConfiguration"]
    # A paid extra: the price first, and the confirm button repeats it (build brief 2026-12-16).
    assert planned["cost"].startswith("About $4.80 a month") and planned["confirm_label"] == "Turn on for $4.80 a month"

    s3.add_response("get_bucket_location", {}, me)
    s3.add_response("get_bucket_tagging", tags, me)          # apply asks again whether the bucket is managed
    s3.add_client_error("get_bucket_metrics_configuration", service_error_code="NoSuchConfiguration",
                        http_status_code=404, expected_params=cfg)
    s3.add_response("put_bucket_metrics_configuration", {}, {**cfg, "MetricsConfiguration": {"Id": "EntireBucket"}})
    s3.add_response("get_bucket_metrics_configuration", {"MetricsConfiguration": {"Id": "EntireBucket"}}, cfg)
    code, done = world.call("POST", "/v1/apply", {"plan": planned["plan"]})
    s3.assert_no_pending_responses()
    assert code == 200 and done["status"] == "done", done
    assert world.state.metrics_on() == [NAME]
    assert world.state.activity()[-1]["what"] == f"Request metrics on for {NAME}"

    s3.add_response("get_bucket_location", {}, me)
    s3.add_response("get_bucket_tagging", tags, me)
    s3.add_response("get_bucket_metrics_configuration", {"MetricsConfiguration": {"Id": "EntireBucket"}}, cfg)
    code, off = world.call("POST", "/v1/plan", {"type": "s3_bucket", "action": "metrics", "bucket": NAME, "on": False})
    assert [c["operation"] for c in off["plan"]["calls"]] == ["DeleteBucketMetricsConfiguration"]
    assert "cost" not in off and off["confirm_label"] == "Save changes"
    json.dumps(off)


def test_hourly_reading_stops_once_the_new_day_is_in_until_the_next_day(world):
    # Once a day by default, as each reading costs money. Somebody who sets one hour pays only until the newest day's numbers are in.
    assert world.tool.s.stats_refresh_hours == 24
    world.tool._settings = replace(world.tool._settings, stats_refresh_hours=1)
    world.tool.sync_stats = True
    reads = []
    real = world.tool._refresh_stats
    world.tool._refresh_stats = lambda *a: reads.append(1) or real(*a)
    world.state.save_check(check_doc(entry()))
    stub = world.aws.stubber("cloudwatch", "us-east-1")
    stub.add_response("get_metric_data", answers(), {"MetricDataQueries": ANY, "StartTime": ANY, "EndTime": ANY})
    world.call("GET", "/v1/pages/overview")
    stub.assert_no_pending_responses()
    start_day = NOW_DT.date()
    # Hours later the same day: the reading already holds the newest day, so no call (the stub has no answer left).
    step = 3 * 3600
    while datetime.fromtimestamp(world.clock[0] + step, timezone.utc).date() == start_day:
        world.clock[0] += step
        world.call("GET", "/v1/pages/overview")
    assert len(reads) == 1
    # The next day: a reading is due again.
    world.clock[0] += step
    stub.add_response("get_metric_data", answers(), {"MetricDataQueries": ANY, "StartTime": ANY, "EndTime": ANY})
    world.call("GET", "/v1/pages/overview")
    stub.assert_no_pending_responses()
    assert len(reads) == 2


def test_the_service_looks_on_its_own_without_a_page_open(world, monkeypatch):
    import threading
    looked = threading.Event()
    monkeypatch.setattr(world.tool, "_stats", lambda: looked.set())
    stop = threading.Event()
    t = world.tool.keep_stats_fresh(stop, every_seconds=0.01)
    assert looked.wait(2)
    stop.set()
    t.join(2)
    assert not t.is_alive()
