"""The tests GitHub's Windows run stopped on (test_naming.py and the demo in test_examples_run.py, 2026-12-24), run again with
our modules seeing Windows as far as this system can show it: os.name says "nt", the names Windows lacks are hidden
(test_windows_calls.py), locks go through msvcrt, and text written with no line end named gets Windows' own (\\r\\n).
A stand-in, not Windows: paths are still this system's, and Python's own library and the dependencies see this system."""

from __future__ import annotations

import errno
import os
import types
from datetime import datetime, timedelta, timezone

import pytest

from tidewater_s3 import alive, keep, state
from tidewater_s3 import last_good as LG
from test_examples_run import offline, test_demo_prints_what_demo_md_shows  # noqa: F401 (run here again)
from test_naming import *  # noqa: F401,F403 (every test of it, run here again)
from test_windows_calls import as_on_windows, own, tw  # noqa: F401

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the real thing is there")


def _msvcrt():
    import fcntl
    found = types.SimpleNamespace(LK_LOCK=1, LK_NBLCK=2, used=0)

    def locking(fd, mode, size):
        found.used += 1
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | (fcntl.LOCK_NB if mode == found.LK_NBLCK else 0))
        except OSError as e:
            raise PermissionError(errno.EACCES, "Permission denied") from e      # as Windows says it
    found.locking = locking
    return found


@pytest.fixture(autouse=True)
def windows(as_on_windows, monkeypatch):  # noqa: F811
    def fdopen(fd, mode="r", *args, **kw):
        if "b" not in mode and "r" not in mode and kw.get("newline") is None:
            kw["newline"] = "\r\n"
        return os.fdopen(fd, mode, *args, **kw)
    as_on_windows["os"].__dict__.update(name="nt", fdopen=fdopen)
    stand_in = _msvcrt()
    for module in (state, alive):
        monkeypatch.setattr(module, "msvcrt", stand_in, raising=False)
        monkeypatch.delattr(module, "fcntl")
    return stand_in


def test_the_stand_in_is_seen(windows, tmp_path):
    assert keep.os.name == state.os.name == "nt" and os.name != "nt"
    with state.State(str(tmp_path / "state")).locked():
        pass
    assert windows.used == 1


def test_the_kept_copy_of_a_settings_file_written_on_windows_is_the_same_and_can_be_used(own):  # noqa: F811
    """Notepad ends lines with \\r\\n. The copy got \\r\\r\\n, which is not TOML, so there was no good copy to go back to."""
    raw = own.read_bytes().replace(b"\n", b"\r\n")
    own.write_bytes(raw)
    assert tw("settings", "--json", "--settings", str(own))[0] == 0
    assert (LG._folder(str(own), None) / "settings.toml").read_bytes() == raw
    own.write_bytes(b'regions = ["us-ea')
    code, out, err = tw("settings", "--json", "--settings", str(own))
    assert code == 0 and '"us-east-1"' in out and "not valid TOML" in err


@pytest.mark.parametrize("name, hours, shown", [
    ("Coordinated Universal Time", 0, "UTC"), ("Eastern Daylight Time", -4, "ET"), ("Pacific Standard Time", -8, "PT"),
    ("W. Europe Standard Time", 1, "+0100"), ("CET", 1, "CET")])
def test_windows_long_zone_names_are_shown_short(name, hours, shown):
    at = datetime(2026, 12, 24, 9, 44, tzinfo=timezone(timedelta(hours=hours), name))
    assert state.zone_word(at) == shown
