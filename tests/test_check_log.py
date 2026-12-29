"""The log of a nightly check run by cron keeps its last nights. Made-up data, no AWS calls."""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest
from test_b3 import run, settings_file
from tidewater_s3 import check_log as L
from tidewater_s3 import cli


def night(n, **more):
    return json.dumps({"status": "clean", "night": n, "buckets": [{"name": "a"}], **more}, indent=2) + "\n"


def nights(text):
    return [int(line.split(":")[1].strip(" ,")) for line in text.splitlines() if line.startswith('  "night"')]


def test_the_last_nights_stay_with_room_for_tonights(tmp_path):
    log = tmp_path / "check.log"
    log.write_text("".join(night(n) for n in range(40)))
    assert L.shorten(tmp_path) is True
    assert log.read_text() == "".join(night(n) for n in range(27, 40)) and L.NIGHTS == 14
    assert L.shorten(tmp_path) is False         # nothing more to take out


def test_lines_beside_a_nights_document_go_and_stay_with_it(tmp_path):
    log = tmp_path / "check.log"
    log.write_text("old words\n" + night(1) + '{"status": "error"}\n' + "a warning\n" + night(3) + "cut off here\n")
    assert L.shorten(tmp_path, nights=2) is True
    assert log.read_text() == "a warning\n" + night(3) + "cut off here\n"


def test_a_very_large_log_keeps_whole_nights_within_the_size(tmp_path):
    log = tmp_path / "check.log"
    log.write_text("".join(night(n) for n in range(10)))
    room = len(night(1)) * 3 + 20
    assert L.shorten(tmp_path, max_bytes=room) is True
    assert log.read_text() == "".join(night(n) for n in (7, 8, 9))
    log.write_text("no document ends here\n" * 100)
    assert L.shorten(tmp_path, max_bytes=100) is True
    assert log.read_text() == "no document ends here\n" * 4


def test_no_log_or_no_file_is_left_alone(tmp_path):
    assert L.shorten(tmp_path) is False and list(tmp_path.iterdir()) == []
    (tmp_path / "check.log").mkdir()
    assert L.shorten(tmp_path) is False


@pytest.mark.skipif(os.name == "nt", reason="cron's shell")
def test_what_the_shell_appends_afterwards_follows_the_kept_nights(tmp_path):
    """The shell opened the file before the check shortens it, as with a line installed long ago."""
    log = tmp_path / "check.log"
    log.write_text("".join(night(n) for n in range(30)))
    code = f"from tidewater_s3 import check_log as L; L.shorten({str(tmp_path)!r}); print({night(30)!r}, end='')"
    with log.open("ab") as shell:
        subprocess.run([sys.executable, "-c", code], stdout=shell, stderr=subprocess.STDOUT, check=True)
    assert nights(log.read_text()) == list(range(17, 31)) and "\0" not in log.read_text()


@pytest.mark.parametrize("off", [False, True])
def test_a_kept_check_shortens_the_log_and_another_does_not(tmp_path, monkeypatch, off):
    from types import SimpleNamespace
    log = tmp_path / "check.log"
    old = "".join(night(n) for n in range(20))
    log.write_text(old)
    settings = SimpleNamespace(state_dir=str(tmp_path))
    monkeypatch.setattr(cli, "_check_now", lambda *a: 0)

    def check_off():
        if off:
            raise RuntimeError("S3 is off")
    monkeypatch.setattr(cli.DOOR, "check_off", check_off)

    def check(save):
        try:
            cli._check(SimpleNamespace(save=save), settings, None, None, None)
        except RuntimeError:
            assert off
    check(False)
    assert log.read_text() == old
    check(True)
    assert nights(log.read_text()) == list(range(7, 20))


def test_schedule_says_the_limit_for_cron_only(tmp_path):
    s = settings_file(tmp_path)
    code, out, _ = run(["schedule", "--kind", "cron", "--settings", s])
    assert code == 0 and "/check.log, keeps the last 14 nights." in out
    assert "nights" not in run(["schedule", "--settings", s])[1]
