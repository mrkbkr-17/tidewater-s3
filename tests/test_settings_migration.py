"""Settings files from earlier versions load, and upgrading one loses nothing.

tests/fixtures/upgrade/settings-*.toml hold every setting 0.4, 0.5.0, 0.6.0 and an unreleased version had, with
made-up values; the names come from each version's own settings.py in Git. Offline."""

from __future__ import annotations

import io
import json
import re
import shutil
import tomllib
from pathlib import Path

import pytest
from conftest import FakeAws

from tidewater_s3 import keep as KEEP
from tidewater_s3 import settings as ST
from tidewater_s3 import upgrade as UP
from tidewater_s3.cli import main
from tidewater_s3.console_settings import save
from tidewater_s3.settings import (RETIRED, Settings, SettingsError, console_path, load_settings, read_console_file,
                                   write_console_file)
from tidewater_s3.state import State

FIXTURES = Path(__file__).parent / "fixtures" / "upgrade"
OLD = sorted(p.name for p in FIXTURES.glob("settings-*.toml"))
WITH_RETIRED = ["settings-0.4.toml", "settings-0.5.toml", "settings-0.6.0.toml", "settings-unreleased.toml"]
EMOJI = chr(0x1F600)
HALVES = json.dumps(EMOJI)          # as versions up to 0.6.0 wrote it: two halves, which TOML refuses


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    import os
    for var in [v for v in os.environ if v.startswith(("TW_S3_", "BUCKETS_"))]:
        monkeypatch.delenv(var)


@pytest.fixture
def old(tmp_path):
    """A copy of one saved old file."""
    def copy(name: str) -> Path:
        return Path(shutil.copy(FIXTURES / name, tmp_path / "tw-s3.toml"))
    return copy


def run(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    return main([*argv], aws=FakeAws(), out=out, err=err), out.getvalue(), err.getvalue()


def plain(values: dict) -> dict:
    return json.loads(json.dumps(values))


def in_effect(path: Path) -> dict:
    return plain(load_settings(path, environ={}).to_dict())


def backups(folder: Path) -> list[Path]:
    return sorted(folder.glob("*.backup-*"))


def test_the_saved_files_cover_every_retired_setting():
    assert len(OLD) == 4
    held = {k for name in OLD for k in tomllib.loads((FIXTURES / name).read_text(encoding="utf-8"))}
    assert set(RETIRED) <= held and not set(RETIRED) & set(Settings().to_dict())


@pytest.mark.parametrize("name", OLD)
def test_an_old_file_loads_with_every_value_it_gives(old, name):
    path = old(name)
    given = tomllib.loads(path.read_text(encoding="utf-8"))
    got = in_effect(path)
    if given.get("managed_by") == ST.OLD_MARK:
        given["managed_by"] = ST.MARK           # the shipped mark got a new name (mark.py); both still count
    assert {k: got[k] for k in given if k not in RETIRED} == {k: v for k, v in given.items() if k not in RETIRED}
    default = plain(Settings().to_dict())
    assert {k: v for k, v in got.items() if k not in given} == {k: v for k, v in default.items() if k not in given}


@pytest.mark.parametrize("name", OLD)
def test_every_command_says_what_was_left_out(old, name):
    path = old(name)
    code, out, err = run("settings", "--json", "--settings", str(path))
    assert code == 0 and json.loads(out)["menu_label"]
    gone = [k for k in tomllib.loads(path.read_text(encoding="utf-8")) if k in RETIRED]
    assert bool(gone) == (name in WITH_RETIRED) == bool(err)
    assert all(k in err for k in gone) and err.count("\n") == bool(gone)


@pytest.mark.parametrize("name", WITH_RETIRED)
def test_upgrade_keeps_a_copy_and_every_setting(old, name):
    path = old(name)
    path.chmod(0o640)
    before, values = path.read_bytes(), in_effect(path)
    code, out, _ = run("settings", "--upgrade", "--settings", str(path))
    assert code == 0 and "Dry run" in out and path.read_bytes() == before and not backups(path.parent)
    code, out, err = run("settings", "--upgrade", "--apply", "--settings", str(path))
    [copy] = backups(path.parent)
    assert code == 0 and err == "" and str(copy) in out
    assert copy.read_bytes() == before and copy.stat().st_mode & 0o777 == path.stat().st_mode & 0o777 == 0o640
    assert in_effect(path) == values
    # Every old line is still there, the retired ones as comments.
    new = path.read_text(encoding="utf-8").splitlines()
    for line in before.decode().splitlines():
        assert line in new or f"# {line}" in new, line
    assert run("settings", "--settings", str(path))[2] == ""
    code, out, _ = run("settings", "--upgrade", "--apply", "--settings", str(path))
    assert code == 0 and "Nothing to do" in out and backups(path.parent) == [copy]


def test_upgrade_json(old):
    path = old("settings-unreleased.toml")
    doc = json.loads(run("settings", "--upgrade", "--json", "--settings", str(path))[1])
    assert doc["status"] == "planned" and doc["backup"] is None and doc["settings_file"] == str(path)
    lines = path.read_text(encoding="utf-8").splitlines()
    assert {r["setting"] for r in doc["retired"]} == set(RETIRED) - {"console_section"}
    assert all(lines[r["line"] - 1].startswith(r["setting"]) for r in doc["retired"])
    doc = json.loads(run("settings", "--upgrade", "--apply", "--json", "--settings", str(path))[1])
    assert doc["status"] == "done" and Path(doc["backup"]).exists()


@pytest.mark.parametrize("raw", [
    b'\xef\xbb\xbfregions = ["eu-west-1"]\r\nconsole_section = "data"\r\ncheck_time = "04:15"\r\n',
    b'regions = ["eu-west-1"]\rconsole_section = "data"\rcheck_time = "04:15"',
    b'regions = ["eu-west-1"]\ncheck_time = "04:15"\nconsole_section = "data"',
    b'check_time = "04:15"\n[console]\n  console_section = "data"   # where\nregions = ["eu-west-1"]\n',
    b'check_time = "04:15"\nregions = ["eu-west-1"]\n[console]\nconsole_section = "data"\n',
    b'check_time = "04:15"\nregions = ["eu-west-1"]\nconsole.console_section = """\ndata\n"""\n',
    b'check_time = "04:15"\nregions = ["eu-west-1"]\n"console_section" = [\n  "a]",\n]\n[a]\nwebsite_wait_minutes = 5\n',
], ids=["bom-crlf", "old-mac", "no-last-line-end", "group", "group-alone", "dotted-long-text", "quoted-and-group"])
def test_upgrade_keeps_the_file_as_it_is_written(tmp_path, raw):
    path = tmp_path / "s.toml"
    path.write_bytes(raw)
    values = in_effect(path)
    assert values["check_time"] == "04:15" and values["regions"] == ["eu-west-1"]
    assert run("settings", "--upgrade", "--apply", "--settings", str(path))[0] == 0
    assert in_effect(path) == values and UP.notes(path) == ""
    new = path.read_bytes()
    assert new.startswith(b"\xef\xbb\xbf") == raw.startswith(b"\xef\xbb\xbf")
    ends = re.compile(rb"\r\n|\r|\n")
    assert set(ends.findall(new)) == set(ends.findall(raw))


def test_a_line_shared_with_another_setting_is_left_alone(tmp_path):
    path = tmp_path / "s.toml"
    path.write_text('console = { console_section = "data", check_time = "04:15" }\n')
    before = path.read_bytes()
    assert in_effect(path)["check_time"] == "04:15"
    code, out, err = run("settings", "--upgrade", "--apply", "--settings", str(path))
    assert code == 1 and out == "" and "remove it by hand" in err
    assert path.read_bytes() == before and not backups(tmp_path)


def test_upgrade_through_a_link_keeps_the_link(old, tmp_path):
    real = old("settings-0.5.toml")
    (tmp_path / "home").mkdir()
    link = tmp_path / "home" / "link.toml"
    link.symlink_to(real)
    assert run("settings", "--upgrade", "--apply", "--settings", str(link))[0] == 0
    assert link.is_symlink() and "# console_section" in real.read_text(encoding="utf-8")


def test_a_file_changed_meanwhile_is_not_written_over(old):
    path = old("settings-0.5.toml")
    plan = UP.plan_upgrade(path)
    path.write_text('check_time = "05:00"\n')
    with pytest.raises(SettingsError, match="changed while it was being upgraded"):
        plan.apply()
    assert path.read_text() == 'check_time = "05:00"\n' and sorted(path.parent.iterdir()) == [path]


def test_two_copies_in_one_second_are_both_kept(old):
    path = old("settings-0.5.toml")
    made = {ST.backup_file(path) for _ in range(3)}
    assert len(made) == 3 and all(p.read_bytes() == path.read_bytes() for p in made)


def test_upgrade_refusals(tmp_path):
    code, _, err = run("settings", "--upgrade")
    assert code == 1 and "no settings file is named" in err
    code, _, err = run("settings", "--apply")
    assert code == 1 and "only goes with --upgrade" in err


def test_the_variable_names_the_file(old, monkeypatch):
    path = old("settings-0.4.toml")
    monkeypatch.setenv("TW_S3_SETTINGS", str(path))
    assert "console_section" in run("settings")[2]
    assert run("settings", "--upgrade", "--apply")[0] == 0 and len(backups(path.parent)) == 1


def test_a_table_with_a_retired_name_is_still_checked(tmp_path):
    path = tmp_path / "s.toml"
    path.write_text('[console_section]\nmenu_lable = "x"\n')
    with pytest.raises(SettingsError, match="did you mean menu_label"):
        load_settings(path, environ={})


# ------------------------------------------------------------ the console's own file

class Person:
    name = id = "sam"


def test_a_console_save_keeps_keys_it_does_not_know(tmp_path):
    path = console_path(str(tmp_path))
    path.write_text('menu_label = "Archive"\nfrom_a_newer_version = [1, { a = true }]\nsince = 2026-12-18T02:30:00Z\n'
                    '"odd key" = 1.5\n\n[newer_table]\n"a b" = "c"\nin = { x = [2026-12-18, 02:30:00] }\n')
    before = tomllib.loads(path.read_text())
    s = load_settings(environ={"TW_S3_STATE_DIR": str(tmp_path)})
    assert s.menu_label == "Archive"
    save(s, State(tmp_path), {"section": "check", "values": {"check_time": "05:15"}}, Person(), environ={})
    assert tomllib.loads(path.read_text(encoding="utf-8")) == {**before, "check_time": "05:15"}


def test_an_emoji_saved_from_the_console_is_read_again(tmp_path):
    s = load_settings(environ={"TW_S3_STATE_DIR": str(tmp_path)})
    save(s, State(tmp_path), {"section": "owners", "values": {"owner_groups": [f"sales = {EMOJI} Sales"]}}, Person(),
         environ={})
    assert load_settings(environ={"TW_S3_STATE_DIR": str(tmp_path)}).owner_groups == {"sales": f"{EMOJI} Sales"}


def test_a_console_file_an_old_version_broke_is_mended_with_a_copy(tmp_path):
    path = console_path(str(tmp_path))
    slash = json.dumps("\\")[1:-1]            # an escaped backslash before the letters is text, not half a character
    path.write_text(f'check_time = "04:15"\n\n[owner_groups]\n"sales" = {HALVES}\n"ops" = "{slash}{HALVES[2:7]}"\n')
    with pytest.raises(tomllib.TOMLDecodeError):
        tomllib.loads(path.read_text())
    before = path.read_bytes()
    s = load_settings(environ={"TW_S3_STATE_DIR": str(tmp_path)})
    assert s.check_time == "04:15" and s.owner_groups == {"sales": EMOJI, "ops": "\\" + HALVES[2:7]}
    assert path.read_bytes() == before and not backups(tmp_path)        # reading changes nothing
    write_console_file(str(tmp_path), {**read_console_file(str(tmp_path)), "check_time": "05:15"})
    [copy] = backups(tmp_path)
    assert copy.read_bytes() == before
    assert tomllib.loads(path.read_text(encoding="utf-8")) == {
        "check_time": "05:15", "owner_groups": {"sales": EMOJI, "ops": "\\" + HALVES[2:7]}}


def test_a_console_file_that_cannot_be_read_is_not_written_over(tmp_path):
    path = console_path(str(tmp_path))
    path.write_text("check_time = \n")
    with pytest.raises(SettingsError):
        write_console_file(str(tmp_path), {"check_time": "05:15"})
    assert path.read_text() == "check_time = \n"


def test_half_a_character_is_refused_on_its_field(tmp_path):
    from tidewater_s3.recipe import PlanRefused
    s = load_settings(environ={"TW_S3_STATE_DIR": str(tmp_path)})
    half = chr(0xD83D)
    for section, values in (("console", {"menu_label": half}), ("owners", {"owner_groups": [f"sales = {half}"]})):
        with pytest.raises(PlanRefused):
            save(s, State(tmp_path), {"section": section, "values": values}, Person(), environ={})
    assert not console_path(str(tmp_path)).exists()


def test_root_keeps_the_owner_of_the_file_and_of_its_copy(old, monkeypatch):
    """With sudo the new file and the copy belong to whoever owns the settings file, not to root."""
    path = old(WITH_RETIRED[0])
    path.chmod(0o640)
    owner, given = (path.stat().st_uid, path.stat().st_gid), []
    monkeypatch.setattr(KEEP.os, "fchown", lambda fd, uid, gid: given.append((uid, gid)))
    monkeypatch.setattr(KEEP.os, "geteuid", lambda: 0)
    plan = UP.plan_upgrade(path)
    plan.apply()
    assert given == [owner, owner]
    assert [p.stat().st_mode & 0o777 for p in (path, plan.backup)] == [0o640, 0o640]


def test_anybody_else_gives_no_file_away(old, monkeypatch):
    monkeypatch.setattr(KEEP.os, "fchown", lambda *_: pytest.fail("only root can"))
    monkeypatch.setattr(KEEP.os, "geteuid", lambda: 1000)
    UP.plan_upgrade(old(WITH_RETIRED[0])).apply()


def test_a_file_with_the_files_role_loads_and_says_what_is_left_in_aws(tmp_path):
    from tidewater_s3.settings import from_dict, retired_keys, without_retired
    old = {"files_role": "arn:aws:iam::111122223333:role/tidewater-s3-files", "files_role_name": "tidewater-s3-files"}
    assert [key for key, _ in retired_keys(old)] == list(old)
    assert from_dict(without_retired(old)) == Settings()
    assert "delete it in AWS" in RETIRED["files_role"] and "tidewater-s3-files" in RETIRED["files_role"]
