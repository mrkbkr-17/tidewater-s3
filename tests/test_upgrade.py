"""Made-up files following the early S3 writers. See the handoff for the source revisions."""

import io
import shutil
from pathlib import Path

import pytest
from conftest import FakeAws
from tidewater_s3.cli import main
from tidewater_s3.history import BACKFILL_DAYS, History
from tidewater_s3.settings import Settings, SettingsError, load_settings
from tidewater_s3.state import State


@pytest.fixture
def old(tmp_path):
    return shutil.copytree(Path(__file__).parent / "fixtures" / "upgrade", tmp_path / "old")


def test_early_settings_and_repair(old):
    path = old / "early.toml"
    before = path.read_text()
    err = io.StringIO()
    assert main(["settings", "--settings", str(path)], aws=FakeAws(), out=io.StringIO(), err=err) == 0
    assert str(path) in err.getvalue() and "console_section" in err.getvalue() and "--upgrade" in err.getvalue()
    assert path.read_text() == before
    path.write_text(before.split("console_section")[0])
    settings = load_settings(environ={"TW_S3_SETTINGS": str(path), "TW_S3_STATE_DIR": str(old)})
    assert settings.regions == ("eu-west-1",)
    assert settings.menu_label == "Archive" and settings.check_time == "04:15"
    assert settings.home_lead == Settings().home_lead


def test_grouped_setting(old):
    path = old / "early.toml"
    path.write_text("[console]\n" + path.read_text())
    assert load_settings(path, environ={}).regions == ("eu-west-1",)


def test_console_type_error_names_the_file(old):
    path = old / "console-settings.toml"
    path.write_text("check_time = 415")
    with pytest.raises(SettingsError) as error:
        load_settings(environ={"TW_S3_STATE_DIR": str(old)})
    assert str(path) in str(error.value) and "check_time must be text" in str(error.value)


def test_first_new_check(old):
    state = State(old)
    assert state.entry("example-project")["status"] == "ok"
    assert state.snoozed("example-item")
    state.save_check(state.last_check()["result"])
    again = State(old)
    assert again.last_check()["result"]["managed"] == 1
    assert again.activity()[0]["what"] == "Check finished"
    assert len(again.activity()) == 2
    assert not again.snoozed("example-item")


def test_first_new_history_reading(old):
    history = History(old)
    assert history.needs_backfill()
    history.merge({"example-project": {"2026-12-16": [3, 11, 0.07]}}, backfill_days=BACKFILL_DAYS)
    assert History(old).read()["buckets"]["example-project"]["days"] == {
        "2026-12-15": [2, 10, 0.05], "2026-12-16": [3, 11, 0.07]}
    assert not history.needs_backfill()
