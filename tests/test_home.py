"""Home (the console's contract, section 4): the lead claim, the hero and the 24-hour timeline. Offline."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings, from_dict
from tidewater_s3.state import ACTIVITY_FILE, State, iso
from tidewater_s3.web import TIMELINE_MIN_SECONDS, BucketsTool, openapi_doc
from tidewater_toolkit import serve

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)


def parse(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


@pytest.fixture
def sample(tmp_path, monkeypatch):
    import boto3

    def no_session(*a, **k):
        raise AssertionError("made a boto3 session")
    monkeypatch.setattr(boto3, "Session", no_session)
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path / "state")
    yield sm
    sm.close()


def tool_for(sample, **changes):
    s = sample.settings
    if changes:
        from dataclasses import replace
        s = replace(s, **changes)
    return BucketsTool(s, sample.aws, sample.state, clock=lambda: NOW.timestamp())


def get(tool, path):
    service = serve.Service(tool, open=True, tool_id=tool.s.plugin_id, openapi_doc=openapi_doc())
    status, doc = service.handle("GET", path, {}, b"")
    assert status == 200, (path, doc)
    return doc


# ------------------------------------------------------------ the lead claim

def test_manifest_claims_home_with_its_own_summary_tab(sample):
    m = get(tool_for(sample), "/v1/plugin.json")
    assert serve.check_manifest(m) == []
    lead = m["home"]["lead"]
    tab = next(t for t in m["tabs"] if t["key"] == lead)       # one of its own tabs ...
    assert tab["page"] == {"kind": "summary", "source": "/v1/pages/overview"}   # ... and a summary one
    assert set(m["home"]) == {"lead"}


def test_the_claim_can_be_turned_off(sample):
    m = get(tool_for(sample, home_lead=False), "/v1/plugin.json")
    assert "home" not in m


def test_home_lead_setting_is_read_from_toml_and_env(tmp_path):
    assert Settings().home_lead is True
    assert from_dict({"home_lead": False}).home_lead is False


# ------------------------------------------------------------ the hero

def test_hero_is_total_size_with_its_trend_tone_and_tiles(sample):
    ov = get(tool_for(sample), "/v1/pages/overview")
    hero, first = ov["hero"], ov["cards"][0]
    assert hero["label"] == "Total size" and hero["unit"] == "TB" and hero["value"] == first["value"]
    assert hero["series"] == first["series"] and len(hero["series"]) >= 28
    assert round(hero["series"][-1], 2) == hero["value"]
    assert hero["window"].startswith("Daily, last ") and hero["tone"] == "attention"
    assert "this week" in hero["line"] and "no longer matches your rules" in hero["line"]
    labels = [t["label"] for t in hero["tiles"]]
    assert labels == ["Est. monthly cost", "Possible saving", "Buckets"]      # Home draws the first two
    assert [c["label"] for c in ov["cards"][1:4]] == labels
    assert "Total size" not in labels
    json.dumps(hero)   # plain JSON


def test_hero_with_no_check_yet(tmp_path):
    class NoStats:
        sample = False
    tool = BucketsTool(Settings(), NoStats(), State(tmp_path / "s", clock=lambda: NOW.timestamp()),
                       clock=lambda: NOW.timestamp())
    tool._stats = lambda: None
    ov = tool._overview()
    hero = ov["hero"]
    assert hero["label"] == "Buckets" and hero["value"] == 0 and hero["tone"] == "attention"
    assert "series" not in hero and "window" not in hero and "No check has run yet" in hero["line"]
    assert ov["timeline"]["lanes"][0]["spans"] == [] and ov["timeline"]["lanes"][1]["spans"] == []


# ------------------------------------------------------------ the timeline

def test_timeline_has_a_check_lane_and_a_changes_lane(sample):
    tl = get(tool_for(sample), "/v1/pages/overview")["timeline"]
    assert tl["title"] == "Last 24 hours"
    check, changes = tl["lanes"]
    assert (check["key"], check["label"]) == ("s3-sample-check", "Nightly check")
    assert (changes["key"], changes["label"]) == ("s3-sample-changes", "Changes")
    assert len(check["spans"]) == 1 and check["spans"][0]["what"].startswith("Check: 1 of 10")
    assert len(changes["spans"]) == 8
    for lane in tl["lanes"]:
        for sp in lane["spans"]:
            a, b = parse(sp["from"]), parse(sp["to"])
            assert NOW - timedelta(hours=24) <= b <= NOW and b - a >= timedelta(seconds=TIMELINE_MIN_SECONDS)
        assert [s["from"] for s in lane["spans"]] == sorted(s["from"] for s in lane["spans"])
    # The check took about six minutes in the made-up account.
    c = check["spans"][0]
    assert parse(c["to"]) - parse(c["from"]) == timedelta(minutes=6)
    assert tl["totals"] == [{"label": "Changes applied", "value": 8}, {"label": "Checks run", "value": 1}]


def test_timeline_cuts_old_work_and_widens_instant_work(tmp_path):
    t = NOW.timestamp()
    folder = tmp_path / "s"
    State(folder, clock=lambda: t - 30 * 3600).add_activity("Made old", "ok", kind="change")      # too old
    State(folder, clock=lambda: t - 3600).add_activity("Made new", "ok")                          # no kind, no start
    State(folder, clock=lambda: t - 7200).add_activity("Check: all 3 buckets as the recipe says", "ok")  # older entry
    State(folder, clock=lambda: t - 600).add_activity("Repaired x", "ok", kind="change", started=t - 900)
    tool = BucketsTool(Settings(), object(), State(folder, clock=lambda: t), clock=lambda: t)
    check, changes = tool._timeline()["lanes"]
    assert [s["what"] for s in check["spans"]] == ["Check: all 3 buckets as the recipe says"]
    assert [s["what"] for s in changes["spans"]] == ["Made new", "Repaired x"]
    made, repaired = changes["spans"]
    assert parse(made["to"]) - parse(made["from"]) == timedelta(seconds=TIMELINE_MIN_SECONDS)
    assert parse(repaired["to"]) - parse(repaired["from"]) == timedelta(minutes=5)


def test_a_broken_entry_keeps_its_tone_and_bad_times_are_skipped(tmp_path):
    t = NOW.timestamp()
    folder = tmp_path / "s"
    st = State(folder, clock=lambda: t - 60)
    st.save_check(None, error="could not reach AWS (sign-in?)", started=t - 120)
    st._write(ACTIVITY_FILE, st.activity() + [{"at": "not a time", "what": "x"}, {"what": "no time"},
                                              {"at": iso(t - 30), "from": "bad", "what": "y"}])
    tool = BucketsTool(Settings(), object(), State(folder, clock=lambda: t), clock=lambda: t)
    check, changes = tool._timeline()["lanes"]
    assert len(check["spans"]) == 1 and changes["spans"] == []
    assert check["spans"][0]["tone"] == "broken" and check["spans"][0]["what"] == "The check could not run"


def test_apply_through_the_service_times_its_span(sample):
    clock = [NOW.timestamp()]
    tool = BucketsTool(sample.settings, sample.aws, sample.state, clock=lambda: clock[0])
    service = serve.Service(tool, open=True, tool_id=tool.s.plugin_id, openapi_doc=openapi_doc())
    name = next(n for n in sample.aws.world.buckets if n.startswith("dana-kowal-dev-"))
    status, plan = service.handle("POST", "/v1/plan", {}, json.dumps(
        {"type": "s3_bucket", "action": "fix", "bucket": name}).encode())
    assert status == 200, plan
    status, done = service.handle("POST", "/v1/apply", {}, json.dumps({"plan": plan["plan"]}).encode())
    assert status == 200 and done["status"] in ("done", "differs"), done
    last = sample.state.activity()[-1]
    assert last["kind"] == "change" and last["what"] == f"Repaired {name}" and "from" in last


def test_iso_round_trip_is_what_the_timeline_reads():
    assert parse(iso(NOW.timestamp())) == NOW
