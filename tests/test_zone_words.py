"""Every time of day the S3 pages and the command line write carries its zone, as the Overview does ("today 14:20
ET"), so a person never reads a local time as UTC or the other way round.
Times are written in this machine's zone (TZ), with US zones by their family name (ET, CT, MT, PT).
The tests set TZ themselves; the rest of the suite runs in UTC (conftest.py). Made-up data only."""

from __future__ import annotations

import os
import re
import socket
import time
from datetime import datetime, timedelta, timezone

import pytest
from tidewater_s3 import console_settings as CS
from tidewater_s3 import exposure as EXPOSURE
from tidewater_s3 import files as FILES
from tidewater_s3 import forgotten as FORGOTTEN
from tidewater_s3 import limits as LIMITS
from tidewater_s3 import overview as O
from tidewater_s3 import tips as TIPS
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings
from tidewater_s3.state import clock_text, when_text, zone_word
from tidewater_s3.web import BucketsTool, S3Service, openapi_doc

from test_a11y_words import TIME_FIELDS, _addresses, shown

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
# A time of day, and what may follow it: seconds, then a zone word.
CLOCK = re.compile(r"(?<![\d:.])(\d{1,2}:\d{2})(:\d{2})?(?![\d:])")
ZONED = re.compile(r"\s(ET|CT|MT|PT|UTC)\b")


def zone(name: str):
    """Run in TZ name, then back to the suite's UTC."""
    os.environ["TZ"] = name
    time.tzset()


@pytest.fixture
def new_york():
    zone("America/New_York")
    yield
    zone("UTC")


def unzoned(text: str) -> list[str]:
    """Each time of day in text that no zone word follows."""
    return [m.group(0) for m in CLOCK.finditer(text) if not ZONED.match(text, m.end())]


def local_time(name: str, text: str) -> bool:
    """The setting for when the nightly check runs: the person types a time of day, and the help says it is local time."""
    return (name, text) == ("placeholder", "02:30") or name == "help" and text.startswith("Local time, like 02:30.")


# ------------------------------------------------------------------ the one helper


@pytest.mark.parametrize("tz, at, words", [
    ("America/New_York", "2026-12-18T14:30:00Z", "2026-12-18 09:30 ET"),       # winter: EST
    ("America/New_York", "2026-07-01T14:30:00Z", "2026-07-01 10:30 ET"),       # summer: EDT, its own offset
    ("America/New_York", "2026-12-18T02:30:00Z", "2026-12-17 21:30 ET"),       # the day moves too
    ("America/Chicago", "2026-12-18T14:30:00Z", "2026-12-18 08:30 CT"),
    ("America/Denver", "2026-12-18T14:30:00Z", "2026-12-18 07:30 MT"),
    ("America/Los_Angeles", "2026-07-01T14:30:00+00:00", "2026-07-01 07:30 PT"),
    ("UTC", "2026-12-18T14:30:00Z", "2026-12-18 14:30 UTC"),
    ("Europe/Berlin", "2026-12-18T14:30:00Z", "2026-12-18 15:30 CET"),
    ("America/New_York", "2026-12-18T19:30:00+05:00", "2026-12-18 09:30 ET"),  # any offset is read
])
def test_when_text_is_local_with_its_zone(tz, at, words):
    zone(tz)
    try:
        assert when_text(at) == words
        assert when_text(datetime.fromisoformat(at.replace("Z", "+00:00"))) == words
    finally:
        zone("UTC")


def test_when_text_leaves_what_it_cannot_read():
    for at in ("yesterday", "2026-12-18T02:30:00", "2026-12-18", "not 2026-12-18T02:30:00Z"):
        assert when_text(at) == at
    assert when_text(None) == when_text("") == "earlier"


def test_an_explicit_zone_wins_over_the_machine(new_york):
    berlin = timezone(timedelta(hours=1), "CET")
    assert when_text("2026-12-18T14:30:00Z", berlin) == "2026-12-18 15:30 CET"
    assert clock_text(NOW, timezone.utc) == "15:00 UTC"


def test_the_overview_and_the_rest_share_one_zone_word():
    assert O.zone_word is zone_word
    assert O.when(NOW, NOW, timezone(timedelta(hours=-5), "EST")) == "this morning 10:00 ET"


# ------------------------------------------------------------------ pages and command line, one by one


def test_sign_in_line_says_its_zone(new_york):
    base = {"kind": "role", "started": NOW - timedelta(hours=2), "renewals": 1, "keys_at": NOW - timedelta(minutes=12),
            "until": NOW + timedelta(minutes=48), "failed_at": None, "error": None}
    assert "good until 10:48 ET." in CS.sign_in_line(base, NOW)["line"]
    old = {**base, "until": NOW - timedelta(minutes=5)}
    assert "ran out at 09:55 ET." in CS.sign_in_line(old, NOW)["line"]
    failed = {**base, "failed_at": NOW - timedelta(seconds=30), "error": "The AWS sign-in has run out."}
    assert "still work until 10:48 ET." in CS.sign_in_line(failed, NOW)["line"]


def test_tips_limits_exposure_and_reads_say_their_zone(new_york):
    at = "2026-12-15T07:00:00Z"
    assert TIPS.text([], at) == "No savings tips (storage numbers from 2026-12-15 02:00 ET)."
    tip = {"bucket": "b", "title": "t", "saving": 1.0, "why": "w", "how": "h"}
    assert "numbers from 2026-12-15 02:00 ET):" in TIPS.text([tip], at)
    size = {"bucket": "b", "state": "near", "source": "settings", "size_gb": 9.0, "limit_gb": 10.0,
            "percent": 90.0}
    assert "(storage numbers from 2026-12-15 02:00 ET):" in LIMITS.text([size], at)
    found = EXPOSURE.summary([], EXPOSURE.weights(Settings()), at)
    assert "From the check of 2026-12-15 02:00 ET." in EXPOSURE.text(found)
    reads = FORGOTTEN.summary({"at": at, "buckets": {}}, [], NOW)
    assert "Access logs read 2026-12-15 02:00 ET." in FORGOTTEN.text(reads)


def test_files_list_and_link_say_their_zone(new_york):
    doc = {"bucket": "b", "prefix": "", "versions": True, "count": 1, "folders": [], "next": None,
           "files": [{"name": "a.txt", "key": "a.txt", "size": 3, "storage_class": "STANDARD", "modified": "2026-12-15T07:00:00Z",
                      "version_count": 1, "versions": [{"version_id": "v1", "deleted": False, "size": 3,
                                                        "storage_class": "STANDARD", "latest": True,
                                                        "modified": "2026-12-15T07:00:00Z"}]}]}
    text = FILES.list_text(doc)
    assert text.count("2026-12-15 02:00 ET") == 2 and unzoned(text) == [], text
    link = FILES.link_text({"url": "https://example.com/x", "hours": 2, "works_until": "2026-12-15T17:00:00Z",
                            "notes": []})
    assert "(until 2026-12-15 12:00 ET)." in link and unzoned(link) == []


# ------------------------------------------------------------------ every sample page


@pytest.fixture(scope="module")
def pages_in_new_york(tmp_path_factory):
    """Every page and form the sample reaches, built with the machine in New York (as the console would read them)."""
    import boto3

    zone("America/New_York")
    mp = pytest.MonkeyPatch()

    def refused(*a, **k):
        raise AssertionError("sample mode reached for AWS or the network")
    for target, name in ((boto3, "Session"), (boto3, "client"), (socket.socket, "connect"),
                         (socket, "create_connection"), (socket, "getaddrinfo")):
        mp.setattr(target, name, refused)
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path_factory.mktemp("zones") / "state")
    try:
        tool = BucketsTool(sm.settings, sm.aws, sm.state, clock=lambda: NOW.timestamp())
        svc = S3Service(tool, open=True, tool_id=sm.settings.plugin_id, openapi_doc=openapi_doc())
        status, manifest = svc.handle("GET", "/v1/plugin.json", {}, b"")
        assert status == 200
        queue = [t["page"]["source"] for t in manifest["tabs"]] + [r["form"] for r in manifest["request_types"]]
        queue += ["/v1/needs", "/v1/settings", "/v1/status", "/v1/agents"]
        out: dict[str, dict] = {"/v1/plugin.json": manifest}
        while queue and len(out) < 900:
            path = queue.pop(0)
            if path in out:
                continue
            status, doc = svc.handle("GET", path, {}, b"")
            out[path] = {"status": status, "doc": doc}
            found: list[str] = []
            _addresses(doc, found)
            queue += [f for f in found if f not in out]
        yield out
    finally:
        mp.undo()
        sm.close()
        zone("UTC")


def test_every_time_of_day_on_the_sample_pages_says_its_zone(pages_in_new_york):
    assert len(pages_in_new_york) > 300
    bare = [(u, p, t[:120]) for u, p, name, t in shown(pages_in_new_york)
            if name not in TIME_FIELDS and unzoned(t) and not (u == "/v1/settings" and local_time(name, t))]
    assert bare == [], "\n".join(map(str, bare))
    zoned = [t for _, _, _, t in shown(pages_in_new_york) if re.search(r"\d:\d\d ET\b", t)]
    assert zoned, "the sample shows no local time at all"
    assert "As of the check at 2026-12-14 21:30 ET;" in pages_in_new_york["/v1/pages/buckets"]["doc"]["line"]
