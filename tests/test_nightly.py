"""The packaged service's own check (nightly.py): right after the web setup, then every night at check_time; what the pages
say meanwhile; and that it only reads. Offline: made-up accounts in memory."""

from __future__ import annotations

import argparse
import io
import threading
import time
from datetime import datetime, timezone

import pytest
from test_setup_steps import pc, world  # noqa: F401 (fixtures)
from tidewater_toolkit.serve import Person

from tidewater_s3 import alive as ALIVE
from tidewater_s3 import cli
from tidewater_s3 import identity as ID
from tidewater_s3 import nightly as N
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings
from tidewater_s3.state import CHECKING_FILE, State, iso
from tidewater_s3.web import BucketsTool

ANYONE = Person("p", "P", ())
RESULT = {"buckets": [], "errors": [], "managed": 0, "unmanaged_skipped": 0, "clean": True}
needs_openssl = pytest.mark.skipif(not ID.shutil.which("openssl"), reason="needs the openssl command")


def at(text: str) -> float:
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc).timestamp()


class Night:
    """A packaged service with a clock to turn. fails: how many of the next checks cannot run."""

    def __init__(self, folder, ready=True, **settings) -> None:
        self.now, self.ready, self.fails, self.runs = at("2026-12-22T10:00:00"), ready, 0, []
        self.state = State(folder, clock=lambda: self.now)
        self.tool = BucketsTool(Settings(state_dir=str(folder), **settings), None, self.state, clock=lambda: self.now)
        self.tool.setup = argparse.Namespace(ready=lambda: self.ready, manifest=lambda: [])
        self.nightly = self.tool.nightly = N.Nightly(self.tool, self.run)

    def run(self, settings, aws) -> bool:
        self.runs.append(self.now)
        self.fails -= 1
        self.state.save_check(None if self.fails >= 0 else RESULT, error="made up" if self.fails >= 0 else None)
        return self.fails < 0

    def until(self, text: str, step: int = 60) -> list[str]:
        """The checks that ran while the clock went on to this time."""
        before = len(self.runs)
        while self.now < at(text):
            self.now += step
            self.nightly.look()
        return [iso(t)[5:16] for t in self.runs[before:]]

    def again(self) -> None:
        """The service started again."""
        self.nightly = self.tool.nightly = N.Nightly(self.tool, self.run)


@pytest.fixture
def night(tmp_path):
    return Night(tmp_path)


# ------------------------------------------------------------ when

def test_the_first_at_once_then_one_every_night(night):
    assert night.nightly.look() and len(night.runs) == 1
    assert night.until("2026-12-25T12:00:00") == ["12-23T02:30", "12-24T02:30", "12-25T02:30"]


def test_the_time_is_a_setting_and_counts_without_a_restart(tmp_path):
    night = Night(tmp_path, check_time="04:15")
    night.nightly.look()
    assert night.until("2026-12-23T12:00:00") == ["12-23T04:15"]
    night.tool.save_settings({"section": "check", "values": {"check_time": "13:05"}}, ANYONE)
    assert night.until("2026-12-24T12:00:00") == ["12-23T13:05"]


def test_nothing_before_aws_is_set_up(tmp_path):
    night = Night(tmp_path, ready=False)
    assert night.until("2026-12-23T12:00:00") == []
    night.ready = True
    assert night.nightly.look()


def test_a_night_slept_through_is_made_up_for_and_a_restart_by_day_checks_nothing(night):
    night.nightly.look()
    night.again()
    assert not night.nightly.look()
    night.now = at("2026-12-23T09:00:00")
    night.again()
    assert night.nightly.look() and not night.nightly.look()


def test_one_that_could_not_run_is_tried_again_three_times_then_every_night_anew(night):
    night.fails = 6
    night.nightly.look()
    assert night.until("2026-12-23T02:29:00") == ["12-22T10:01", "12-22T10:06", "12-22T10:36"]
    assert night.until("2026-12-24T12:00:00") == ["12-23T02:30", "12-23T02:31", "12-23T02:36", "12-24T02:30"]
    assert night.state.last_check()["error"] is None


def test_a_check_that_cannot_be_kept_is_not_run_over_and_over(night, monkeypatch):
    monkeypatch.setattr(night.state, "save_check", lambda *a, **k: None)
    night.fails = 1000
    night.nightly.look()
    assert len(night.until("2026-12-22T20:00:00")) == len(N.RETRY)


def test_a_check_that_breaks_never_stops_the_service(night):
    night.nightly.run = lambda settings, aws: 1 / 0
    assert night.nightly.look() and not night.nightly.look()


def test_a_good_check_by_hand_ends_the_retries(night):
    night.fails = 1
    night.nightly.look()
    night.now += 5
    night.state.save_check(RESULT)
    assert night.until("2026-12-22T20:00:00") == []


def test_a_clock_set_back_does_not_put_it_off(night):
    night.now = at("2027-06-01T10:00:00")
    night.nightly.look()
    night.now = at("2026-12-22T10:00:00")
    assert night.nightly.look() and not night.nightly.look()


def test_not_while_another_check_runs(night):
    held = night.state.hold_checking()
    assert not night.nightly.look()
    held.release()
    assert night.nightly.look()


def test_the_thread_checks_when_setup_says_so_and_stops(tmp_path):
    night, ran = Night(tmp_path, ready=False), threading.Event()
    night.nightly = N.Nightly(night.tool, lambda s, a: ran.set() or True, every_seconds=60)
    thread = night.nightly.start()
    time.sleep(0.05)
    assert not ran.is_set()
    night.ready = True
    night.nightly.now()
    assert ran.wait(10)
    night.nightly.stop()
    thread.join(10)
    assert not thread.is_alive()


# ------------------------------------------------------------ the pages

def words(tool) -> list[str]:
    """What the status line, the check's own row, the Overview and the Buckets list say."""
    return [tool.status()["line"], tool.agents()[0]["line"], str(tool.page("overview", {}, ANYONE)),
            tool.page("buckets", {}, ANYONE)["empty"]]


def test_the_pages_say_what_happens_before_during_and_after_the_first_check(tmp_path):
    night = Night(tmp_path, ready=False)
    assert all("S3 is not connected to AWS yet" in w for w in words(night.tool))
    night.ready = True
    assert all("The first check starts in a moment" in w for w in words(night.tool))
    held = night.state.hold_checking()
    assert all(N.CHECKING in w for w in words(night.tool))
    assert "tw-s3 check --save" not in str(words(night.tool)) and "No check has run" not in str(words(night.tool))
    held.release()
    night.nightly.look()
    assert N.CHECKING not in str(words(night.tool)) and night.tool.status()["tone"] == "ok"
    held = night.state.hold_checking()          # the next night's: the last result stays beside it
    assert night.tool.status()["line"] == f"{N.CHECKING} No buckets to check yet."
    held.release()


def test_a_check_that_was_killed_is_not_said_to_run(night):
    (night.state.folder / CHECKING_FILE).touch()
    assert not night.state.checking() and not (night.state.folder / CHECKING_FILE).exists()


def test_without_the_package_the_words_stay_and_a_running_check_shows(tmp_path):
    tool = BucketsTool(Settings(state_dir=str(tmp_path)), None, State(tmp_path))
    assert tool.status()["line"] == ("No check has run yet. To run one now, type tw-s3 check --save on the tool's "
                                     "computer. Or set up the nightly check.")
    held = ALIVE.hold(tmp_path / CHECKING_FILE)
    assert tool.status()["line"].startswith(N.CHECKING)
    held.release()


def test_a_late_check_points_at_the_service(night):
    night.nightly.look()
    night.now += 50 * 3600
    assert "systemctl status tidewater-s3" in night.tool.status()["line"]


# ------------------------------------------------------------ the check itself

class Recorded:
    """The made-up account, with every call to it noted."""

    def __init__(self, inner) -> None:
        self.inner, self.calls = inner, []

    def account_id(self):
        return self.inner.account_id()

    def s3(self, region):
        return self.client("s3", region)

    def client(self, service, region):
        inner, calls = self.inner.client(service, region), self.calls

        class Client:
            def __getattr__(self, name):
                calls.append((service, name))
                return getattr(inner, name)
        return Client()


def test_the_services_check_only_reads_and_the_pages_see_it_run():
    sample = Sample(Settings())
    try:
        (sample.folder / "last-check.json").unlink()
        aws, seen = Recorded(sample.aws), []
        inner = aws.account_id
        aws.account_id = lambda: seen.append(sample.state.checking()) or inner()
        assert cli._kept_check(argparse.Namespace(settings=None))(sample.settings, aws) is True
        assert seen and all(seen) and not sample.state.checking()
        assert len(sample.state.last_check()["result"]["buckets"]) > 5
        assert len(aws.calls) > 50
        assert [c for c in aws.calls if not c[1].startswith(("get_", "list_", "head_", "describe_", "lookup_"))] == []
        # CloudWatch bills for each number read: only the scan counts of the one bucket someone turned scanning on for.
        assert [c for c in aws.calls if c[0] == "cloudwatch"] == [("cloudwatch", "get_metric_data")]
    finally:
        sample.close()


@needs_openssl
def test_setup_starts_the_first_check(pc, world):  # noqa: F811
    asked = []
    pc.tool.nightly = N.Nightly(pc.tool, lambda settings, aws: asked.append(settings.role_arn) or True)
    pc.steps.on_done = pc.tool.nightly.now
    assert not pc.steps.ready() and not pc.tool.nightly.look()
    pc.set_up()
    assert pc.steps.ready() and pc.tool.nightly.look() and asked == [pc.settings().role_arn]


@needs_openssl
def test_serve_runs_it_on_a_packaged_install_only(pc, world, tmp_path, monkeypatch):  # noqa: F811
    made, started = [], []
    monkeypatch.setattr("tidewater_s3.web.make_server", lambda service, host, port: made.append(service.tool) or argparse.Namespace(
        server_address=("127.0.0.1", 1)))
    monkeypatch.setattr(cli, "run_server", lambda server: None)
    monkeypatch.setattr(N.Nightly, "start", lambda self: started.append(self))
    for path, there in ((pc.etc, True), (tmp_path / "other.toml", False)):
        path.touch()
        args = argparse.Namespace(sample=False, sample_buckets=0, host=None, port=None, open=True, settings=str(path), json=False,
                                  command="serve", profile=None)
        assert cli._serve(args, pc.settings(), None, io.StringIO(), io.StringIO()) == 0
        assert (made[-1].nightly is not None) is there and len(started) == 1
    assert made[0].setup.on_done == made[0].nightly.now
