"""Scan counts read GuardDuty's real metric (live test 2026-12-18): dimension names with spaces, and the hour
under way counted. Before, the counts were always empty in a real account."""
from datetime import datetime, timezone

from tidewater_s3 import malware as scan


class CW:
    def __init__(self):
        self.asked = None

    def get_metric_data(self, **kw):
        self.asked = kw
        return {"MetricDataResults": [{"Id": "scans", "Values": [1.0, 2.0], "StatusCode": "Complete"},
                                      {"Id": "threats", "Values": [1.0], "StatusCode": "Complete"}]}


def test_dimensions_are_guardduty_own_names():
    cw = CW()
    assert scan.counts(cw, "plan-1", "twlt-b") == {"scans": 3, "threats": 1}
    for q in cw.asked["MetricDataQueries"]:
        metric = q["MetricStat"]["Metric"]
        assert metric["Namespace"] == "AWS/GuardDuty/MalwareProtection"
        assert metric["Dimensions"] == [{"Name": "Malware Protection Plan Id", "Value": "plan-1"},
                                        {"Name": "Resource Name", "Value": "twlt-b"}]


def test_window_takes_in_the_hour_under_way():
    cw = CW()
    before = datetime.now(timezone.utc)
    scan.counts(cw, "plan-1", "twlt-b")
    assert cw.asked["EndTime"] > before
    assert (cw.asked["EndTime"] - cw.asked["StartTime"]).days == 1


def test_sample_answers_only_real_dimension_names(tmp_path):
    from tidewater_s3.sample import Sample
    from tidewater_s3.settings import Settings
    sample = Sample(Settings(), folder=tmp_path)
    try:
        cw = sample.aws.client("cloudwatch", "us-east-1")
        assert scan.counts(cw, "any", "any") == {"scans": 84, "threats": 1}
        now = datetime.now(timezone.utc)
        wrong = cw.get_metric_data(MetricDataQueries=[{"Id": "scans", "MetricStat": {"Period": 3600, "Stat": "Sum",
                                   "Metric": {"Namespace": "AWS/GuardDuty/MalwareProtection",
                                              "MetricName": "CompletedScanCount",
                                              "Dimensions": [{"Name": "ResourceName", "Value": "b"}]}}}],
                                   StartTime=now.replace(hour=0), EndTime=now)
        assert wrong["MetricDataResults"][0]["Values"] == []
    finally:
        sample.close()
