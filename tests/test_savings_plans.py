"""Follow the buttons of the Tips page through the offline console service."""

from test_dry_run_coverage import record, writes
from test_sample_pages import NOW, Settings, no_aws, service  # noqa: F401


def test_savings_previews(tmp_path, no_aws):
    sample, call = service(Settings(), tmp_path)
    sample.state.clock = lambda: NOW.timestamp()      # as the service's, or the numbers saved here are from its future
    log = []
    record(sample.aws, log)
    stats = sample.state.stats()["stats"]
    _, initial = call("GET", "/v1/pages/tips")
    names = {a["plan"]["bucket"] for a in initial["actions"]}
    names.add(next(iter(stats["per_bucket"])))
    for name in names:
        stats["per_bucket"][name].update(first_day="2026-11-01", last_day="2026-12-01",
                                         first_size_gb=100, size_gb=300, first_objects=500, objects=500)
    sample.state.save_stats(stats)
    _, page = call("GET", "/v1/pages/tips")
    plans = [a["plan"] for a in page["actions"]]
    assert {p["savings_tip"] for p in plans} == {"cold", "old-versions", "request-metrics"}
    for body in plans:
        code, result = call("POST", "/v1/plan", body)
        assert code == 200, result
        assert result["status"] == "planned"
        assert result["bucket"] == body["bucket"]
        assert "a month" in result["notes"][0]
        if body["savings_tip"] == "old-versions":
            assert "cannot be brought back" in " ".join(result["notes"])
            assert "no saving" in result["notes"][0]
        elif body["savings_tip"] == "cold":
            assert result["confirm_name"] == body["bucket"]
        else:
            assert result["plan"]["expected"]["request_metrics"] is False
    sample.state.save_stats({})
    cold = next(p for p in plans if p["savings_tip"] == "cold")
    assert call("POST", "/v1/plan", cold)[0] >= 400
    assert not writes(log)
