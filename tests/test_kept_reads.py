"""Disconnect from AWS also deletes what S3 read from AWS and keeps on this computer (kept_reads.py), by a fixed list of names; what
the person set, the record of changes and what undo needs stay. Offline, made-up data, files in a temporary folder."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from schema_check import against
from test_connect_leave import saved
from test_connect_routes import call, good, pc  # noqa: F401 (pc is the fixture)
from test_disconnect_now import connect, on, wire  # noqa: F401 (fixtures)

from tidewater_s3 import carry_on, check_log, clean_up, console_settings, directory, door, growth, history, many, state, undo, who_read
from tidewater_s3 import connect as C
from tidewater_s3 import identity as ID
from tidewater_s3 import kept_reads as READS
from tidewater_s3 import settings as SETTINGS
from tidewater_s3.connect import saved as SAVED
from tidewater_s3.state import State

pytestmark = pytest.mark.skipif(not ID.shutil.which("openssl"), reason="needs the openssl command")
STAY = (SETTINGS.CONSOLE_FILE, console_settings.WAITING_FILE, state.ACTIVITY_FILE, state.SNOOZE_FILE, state.METRICS_FILE,
        state.PREVIEW_FILE, clean_up.FILE, f"{undo.FOLDER}/a.json", f"{many.FOLDER}/a.jsonl", f"{carry_on.FOLDER}/a.json",
        "last-good-settings/a/settings.toml", "something-else.json")
LENS = {"on": True, "at": "2026-12-20T00:00:00Z", "read_at": "2026-12-26T00:00:00Z", "problem": None, "report": {"day": "2026-12-25"}}


def fill(folder: Path) -> None:
    for name in (*READS.FILES, *STAY):
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}", encoding="utf-8")
    (folder / READS.REPORT_FILE).write_text(json.dumps(LENS), encoding="utf-8")


def gone(folder: Path) -> bool:
    return not [n for n in READS.FILES if (folder / n).exists()]


def stayed(folder: Path) -> bool:
    kept = json.loads((folder / READS.REPORT_FILE).read_text(encoding="utf-8"))
    return all((folder / n).is_file() for n in STAY) and kept == {"on": True, "at": LENS["at"]}


def test_the_list_is_the_names_the_modules_write():
    assert set(READS.FILES) == {
        state.CHECK_FILE, state.OTHER_TAGS_FILE, state.DRIFT_FILE, state.BROKE_FILE, state.STATS_FILE, state.STATS_PROBLEM_FILE, state.INVENTORY_FILE,
        state.ORG_FILE, state.READS_FILE, "outside.json", history.HISTORY_FILE, history.DAMAGED_FILE, growth.FILE, check_log.LOG_FILE,
        directory.DIRECTORY_FILE, directory.ROLES_FILE, who_read.FILE, console_settings.ROLE_CHECK_FILE}
    assert READS.REPORT_FILE == state.LENS_FILE
    assert not set(READS.FILES) & set(STAY) and SAVED.LEFT_FILE not in READS.FILES


def test_what_was_read_goes_and_the_rest_stays(on):  # noqa: F811
    folder = on.tool.state.folder
    member = folder / "accounts" / "444455556666"
    fill(folder)
    fill(member)
    chosen = folder / READS.MANY_FOLDER / "later.json"
    chosen.parent.mkdir()
    chosen.write_text('{"mode": "manage"}')
    lists = on.tool.who_lists
    asked = good(on, "where")
    assert asked["deletes_read"] is True and against(asked, "service/setup-connect.json") == []
    doc = good(on, "disconnect")
    assert doc["was"] and doc["read_deleted"] is True and against(doc, "service/setup-connect.json") == []
    assert not chosen.exists() and on.tool.many.later()["mode"] == "choose"
    assert gone(folder) and gone(member) and stayed(folder) and stayed(member)
    assert on.tool.who_lists is not lists
    assert SAVED.left(on.tool.s)            # what stays in AWS, for apt


def test_turn_off_for_now_deletes_nothing(on):  # noqa: F811
    fill(on.tool.state.folder)
    good(on, "pause")
    assert all((on.tool.state.folder / n).exists() for n in READS.FILES)
    assert json.loads((on.tool.state.folder / READS.REPORT_FILE).read_text(encoding="utf-8")) == LENS


def test_nothing_ever_connected_deletes_nothing(pc):  # noqa: F811
    fill(pc.tool.state.folder)
    assert "read_deleted" not in good(pc, "disconnect")
    assert all((pc.tool.state.folder / n).exists() for n in READS.FILES)


def test_one_that_cannot_be_deleted_is_said_and_the_same_call_again_deletes_it(on):  # noqa: F811
    folder = on.tool.state.folder
    fill(folder)
    stuck = folder / state.STATS_FILE
    stuck.unlink()
    stuck.mkdir()                           # a folder in its place can't be deleted as a file
    doc = good(on, "disconnect")
    assert doc["was"] and doc["read_deleted"] is False and good(on, "where")["connected"] is False
    assert not [n for n in READS.FILES if n != state.STATS_FILE and (folder / n).exists()]
    stuck.rmdir()
    stuck.write_text("{}", encoding="utf-8")
    again = good(on, "disconnect")
    assert again["was"] is None and again["read_deleted"] is True and gone(folder) and stayed(folder)


def test_a_reading_under_way_puts_nothing_back_until_the_next_connection(on):  # noqa: F811
    kept = on.tool.state
    good(on, "disconnect")
    days = {"a-bucket": {"2026-12-25": [1.0, 2, 0.1]}}

    def write_all() -> None:
        kept.save_check({"buckets": []})
        kept.save_stats({"per_bucket": {}})
        kept.save_lens_report({"day": "2026-12-25"})
        history.History(kept.folder).merge(days)

    write_all()
    assert gone(kept.folder) and "report" not in kept.lens()
    kept.set_lens(True)                     # a choice is still kept
    assert kept.lens()["on"] is True
    connect(on)
    assert not door.is_disconnected()
    write_all()
    assert kept.last_check() and kept.stats() and history.History(kept.folder).read()["buckets"]


def test_nothing_outside_the_state_folder_is_touched(tmp_path):
    s, _, path, aws_config = saved(tmp_path)
    top, outside = Path(s.state_dir), tmp_path / "outside"
    fill(outside)
    (top / "accounts").mkdir()
    os.symlink(outside, top / "accounts" / "444455556666")
    os.symlink(outside / state.STATS_FILE, top / state.STATS_FILE)
    assert C.disconnect(s, path=path, aws_config=aws_config)["read_deleted"] is True
    assert all((outside / n).exists() for n in READS.FILES) and not (top / state.STATS_FILE).is_symlink()


def test_the_one_switch_takes_it_back(on, monkeypatch):  # noqa: F811
    monkeypatch.setattr(READS, "ON", False)
    folder = on.tool.state.folder
    fill(folder)
    assert "deletes_read" not in good(on, "where") and "read_deleted" not in good(on, "disconnect")
    assert [n for n in READS.FILES if not (folder / n).exists()] == [who_read.FILE]     # as before
