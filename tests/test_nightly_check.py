"""The nightly check gets set up and a late one says why.

On one computer the Overview's last full check was 45 hours old: `tw-s3 install` wrote the service's unit but never
the nightly check's timer, so the only check was one run by hand. Now install writes the timer beside the
service (same settings file and AWS profile, so it signs in the same way), and the Now line says when no timer
is installed on a machine that has systemd user units. No AWS calls.
"""

from __future__ import annotations

import io
import json

import pytest
from conftest import FakeAws
from test_b3 import NOW, S, check_doc, entry
from test_install_coverage import (console, home, install, local_plugins, no_machine_console_settings,  # noqa: F401
                                   run)
from tidewater_s3.state import State
from tidewater_s3.web import BucketsTool


def units_from(doc):
    return {name: text for name, text in doc["check_timer"].items()}


# ------------------------------------------------------------ install writes the timer too

def test_install_writes_the_nightly_check_with_the_services_settings_and_profile(console, tmp_path):
    settings = tmp_path / "s.toml"
    settings.write_text('check_time = "03:15"\n')
    units = tmp_path / "units"
    code, doc, _ = install(console.url, "--apply", "--dir", str(units), "--settings", str(settings),
                           "--profile", "machine-profile")
    assert code == 0
    assert sorted(p.name for p in units.iterdir()) == ["buckets-check.service", "buckets-check.timer",
                                                       "buckets-serve.service"]
    serve = (units / "buckets-serve.service").read_text()
    check = (units / "buckets-check.service").read_text()
    timer = (units / "buckets-check.timer").read_text()
    tail = f"--settings {settings.resolve()} --profile machine-profile\n"
    assert f"ExecStart=/usr/bin/env tw-s3 serve {tail}" in serve
    assert f"ExecStart=/usr/bin/env tw-s3 check --save --json {tail}" in check
    assert "Type=oneshot" in check and "SuccessExitStatus=3" in check   # differences found is not a failed run
    assert "OnCalendar=*-*-* 03:15:00" in timer and "Persistent=true" in timer   # a missed night runs at start
    assert doc["check_install"] == ["cp buckets-check.service buckets-check.timer ~/.config/systemd/user/",
                                    "systemctl --user daemon-reload",
                                    "systemctl --user enable --now buckets-check.timer"]
    assert units_from(doc) == {p: (units / p).read_text() for p in ("buckets-check.service", "buckets-check.timer")}


def test_install_and_schedule_write_the_same_timer(console, tmp_path):
    settings = tmp_path / "s.toml"
    settings.write_text("")
    _, doc, _ = install(console.url, "--settings", str(settings), "--profile", "p1")
    code, out, _ = run(["schedule", "--settings", str(settings), "--profile", "p1", "--json"])
    assert code == 0 and json.loads(out)["files"] == doc["check_timer"]
    assert doc["written"] == []          # the dry run writes nothing


def test_install_without_a_profile_leaves_it_out_of_the_timer(console, tmp_path):
    _, doc, _ = install(console.url)
    assert "ExecStart=/usr/bin/env tw-s3 check --save --json\n" in doc["check_timer"]["buckets-check.service"]


def test_sample_install_writes_no_timer(console, tmp_path):
    units = tmp_path / "units"
    code, doc, out = install(console.url, "--sample", "--dir", str(units))
    assert code == 0 and doc["check_timer"] == {} and doc["check_install"] == []
    assert [p.name for p in units.iterdir()] == ["s3-sample-serve.service"]
    code, out, _ = run(["install", "--console-url", console.url, "--sample"])
    assert "Add --dir DIR to write a systemd unit (s3-sample-serve.service) that keeps it running.\n" in out + "\n"
    assert "nightly check" not in out


# ------------------------------------------------------------ a late check says why

@pytest.fixture
def tool(tmp_path):
    clock = [NOW]
    state = State(tmp_path / "state", clock=lambda: clock[0])
    t = BucketsTool(S, FakeAws(), state, clock=lambda: clock[0])
    t.timer_dir = tmp_path / "systemd-user"
    state.save_check(check_doc(entry()))
    clock[0] += 45 * 3600
    return t


def test_a_late_check_names_the_missing_timer(tool):
    tool.timer_dir.mkdir()
    tone, line = tool._check_tone()
    assert tone == "attention"
    assert line == ("The last check is 45 hours old. This computer has no timer for the nightly check (buckets-check.timer). "
                    "To make one, run tw-s3 schedule --dir DIR.")


def test_a_late_check_with_the_timer_installed_asks(tool):
    tool.timer_dir.mkdir()
    (tool.timer_dir / "buckets-check.timer").write_text("[Timer]\nOnCalendar=*-*-* 02:30:00\n")
    assert tool._check_tone() == ("attention", "The last check is 45 hours old. Is the nightly check running?")


def test_no_systemd_folder_asks_instead(tool):
    # A container or a cron machine: no user units folder, so the tool cannot tell and only asks.
    assert tool._check_tone()[1].endswith("Is the nightly check running?")


def test_an_unreadable_timer_folder_asks_instead(tool, monkeypatch):
    tool.timer_dir.mkdir()
    real = type(tool.timer_dir).is_dir

    def broken(self):
        if self == tool.timer_dir:
            raise PermissionError("no")
        return real(self)
    monkeypatch.setattr(type(tool.timer_dir), "is_dir", broken)
    assert tool._check_tone()[1].endswith("Is the nightly check running?")


def test_a_fresh_check_says_nothing_of_the_timer(tool):
    tool.timer_dir.mkdir()
    tool.clock = lambda: NOW + 3600
    assert tool._check_tone() == ("ok", "1 bucket checked, as set up.")


def test_sample_mode_never_looks_for_a_timer(tool):
    tool.timer_dir.mkdir()
    tool.sample = True
    assert tool._check_tone()[1].endswith("Is the nightly check running?")
