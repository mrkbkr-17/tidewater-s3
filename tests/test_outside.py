"""Made-up CloudTrail management events only."""

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest

from tidewater_s3 import outside
from tidewater_s3.aws import USER_AGENT, reading_botocore_session
from tidewater_s3.state import State

NOW = datetime(2026, 12, 18, tzinfo=timezone.utc)
BUCKET = "example-project"
CHECK = [{"bucket": BUCKET, "region": "us-east-1"}]


def event(**fields):
    data = dict(eventSource="s3.amazonaws.com", eventCategory="Management", readOnly=False,
                eventName="PutBucketPolicy", requestParameters={"bucketName": BUCKET},
                userIdentity={"type": "IAMUser"}, userAgent="example-browser")
    return {"EventId": "example-event", "EventTime": NOW - timedelta(hours=2),
            "CloudTrailEvent": json.dumps({**data, **fields})}


@pytest.mark.parametrize("fields", [
    {"eventSource": "other"}, {"eventCategory": "Data"}, {"readOnly": True},
    {"errorCode": "AccessDenied"}, {"errorMessage": "example"}, {"eventName": "GetBucketPolicy"},
    {"requestParameters": {"bucketName": "another-bucket"}}, {"requestParameters": None},
    {"userIdentity": {}}, {"userIdentity": {"type": "AssumedRole", "arn": "example/tool/tidewater-buckets"}},
    {"userAgent": f"example {USER_AGENT}"},
])
def test_skip(fields):
    assert outside.change(event(**fields), {BUCKET}, NOW - timedelta(days=90), NOW) is None


def test_marker():
    assert USER_AGENT in reading_botocore_session(lambda: {}, None).user_agent().split()


def test_saved_activity(tmp_path, monkeypatch):
    state = State(tmp_path, clock=NOW.timestamp)
    state.add_activity("Local", kind="change")
    aws = Mock()
    lookup = aws.client.return_value.lookup_events
    pause = Mock()
    monkeypatch.setattr(outside.time, "sleep", pause)
    lookup.side_effect = [
        {"Events": [event(), {}, {"CloudTrailEvent": "bad"}], "NextToken": "next"},
        {"Events": [event(), dict(event(), EventId="old", EventTime=NOW - timedelta(days=91))]},
        PermissionError(), {"Events": [event()]},
    ]
    outside.refresh(state, aws, CHECK)
    aws.client.assert_called_once_with("cloudtrail", "us-east-1")
    pause.assert_called_once()
    first, second = [c.kwargs for c in lookup.call_args_list]
    assert first["StartTime"] == NOW - timedelta(days=90)
    assert second == dict(first, NextToken="next")
    for _ in range(2):
        outside.refresh(state, aws, CHECK)
    row, local = state.activity()
    assert row["tone"] == "attention" and row["what"] == "Outside Tidewater · PutBucketPolicy · example-project"
    assert local["what"] == "Local"
    assert "example-browser" not in (tmp_path / "outside.json").read_text()
    state.add_activity("Later")
    assert len(state.activity()) == 3
    assert len(State(tmp_path, clock=lambda: NOW.timestamp() + 90 * 86400).activity()) == 2


def test_incomplete_history(tmp_path, monkeypatch):
    state = State(tmp_path, clock=NOW.timestamp)
    aws = Mock()
    lookup = aws.client.return_value.lookup_events
    lookup.side_effect = [{"Events": [event()], "NextToken": "more"}, PermissionError(), {"Events": []}]
    monkeypatch.setattr(outside, "MAX_PAGES", 1)
    for _ in range(2):
        outside.refresh(state, aws, CHECK)
        assert state.outside_partial() and len(state.activity()) == 1
    outside.refresh(state, aws, CHECK)
    assert not state.outside_partial() and not state.activity()
