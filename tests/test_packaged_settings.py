"""The command on a machine with the Debian package: it finds the package's settings by itself, follows what the pages
saved, and keeps a person's notes in a private folder of theirs, never in a home folder."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path

import pytest

from tidewater_s3 import last_good as LG
from tidewater_s3 import settings as S
from tidewater_s3.cli import main
from tidewater_s3.state import State


@pytest.fixture
def package(tmp_path, monkeypatch):
    """The package's files in a temporary folder, with a state folder only the service may write."""
    etc, state, people = tmp_path / "etc.toml", tmp_path / "state", tmp_path / "people"
    state.mkdir()
    people.mkdir()
    etc.write_text(f'state_dir = "{state}"\nregions = ["eu-west-1"]\n', encoding="utf-8")
    monkeypatch.setattr(S, "PACKAGED", etc)
    monkeypatch.setattr(S, "SERVICE_STATE", state)
    monkeypatch.setattr(S, "PEOPLE", people)
    monkeypatch.delenv("TW_S3_SETTINGS", raising=False)
    monkeypatch.delenv("BUCKETS_SETTINGS", raising=False)
    monkeypatch.setattr(S, "_owner", lambda folder: os.getuid() + 1)      # the service is another user
    return tmp_path


def test_the_command_finds_the_packages_settings_and_keeps_notes_apart(package):
    s = S.load_settings()
    assert s.regions == ("eu-west-1",)
    own = package / "people" / str(os.getuid())
    assert s.state_dir == str(own) and own.stat().st_mode & 0o777 == 0o700


def test_the_service_keeps_to_its_own_folder(package, monkeypatch):
    monkeypatch.setattr(S, "_owner", lambda folder: os.getuid())
    assert S.load_settings().state_dir == str(package / "state")
    assert not list((package / "people").iterdir())


def test_a_named_file_comes_first(package, tmp_path):
    other = tmp_path / "mine.toml"
    other.write_text('regions = ["us-west-2"]\n', encoding="utf-8")
    assert S.load_settings(other).regions == ("us-west-2",)
    assert S.load_settings(environ={"TW_S3_SETTINGS": str(other)}).regions == ("us-west-2",)


def test_what_the_pages_saved_counts_for_the_command_too(package):
    saved = S.write_console_file(str(package / "state"), {"request_metrics": True} if "request_metrics" in S.CONSOLE_KEYS
                                 else {S.CONSOLE_KEYS[0] if isinstance(S.CONSOLE_KEYS, tuple) else sorted(S.CONSOLE_KEYS)[0]:
                                       ["dev"]})
    assert saved.stat().st_mode & 0o777 == 0o644      # as open as the package's file, which is 0644 here
    (package / "etc.toml").chmod(0o640)
    S.close_saved_files()                             # what an older version left open closes when the service starts
    assert saved.stat().st_mode & 0o777 == 0o640
    assert S.write_console_file(str(package / "state"), {}).stat().st_mode & 0o777 == 0o640


@pytest.mark.parametrize("command", [["settings"], ["doctor"], ["regions", "--json"]])
def test_settings_closed_to_this_person_say_run_it_with_sudo(package, monkeypatch, command):
    monkeypatch.setattr(S.kit, "PACKAGED", (package,))
    (package / "etc.toml").chmod(0)
    if os.access(package / "etc.toml", os.R_OK):
        pytest.skip("root reads every file")
    out, err = io.StringIO(), io.StringIO()
    assert main(command, out=out, err=err) == 1
    said = json.loads(out.getvalue())["message"] if "--json" in command else err.getvalue().strip().removeprefix("Error (settings): ")
    assert said == S.kit.ADMIN_ONLY


def test_a_folder_someone_else_could_read_or_planted_is_refused(package):
    own = package / "people" / str(os.getuid())
    own.mkdir()
    own.chmod(0o755)
    with pytest.raises(S.SettingsError, match="not a private folder of yours"):
        S.load_settings()
    own.rmdir()
    own.symlink_to(package / "state")
    with pytest.raises(S.SettingsError, match="not a private folder of yours"):
        S.load_settings()


def test_a_missing_people_folder_says_what_to_do(package):
    (package / "people").rmdir()
    with pytest.raises(S.SettingsError, match="apt install --reinstall tidewater-s3"):
        S.load_settings()


def test_without_the_package_nothing_changes(package, monkeypatch):
    monkeypatch.setattr(S, "PACKAGED", package / "none.toml")
    assert S.settings_path() is None


def test_root_keeps_its_own_notes_too(package, monkeypatch):
    # root may write everywhere, but not in a folder whose owner could put a link there.
    monkeypatch.setattr(S.os, "access", lambda p, mode: True)
    assert S.load_settings().state_dir == str(package / "people" / str(os.getuid()))


@pytest.mark.parametrize("how", ["text", "path", "variable", "other way", "link"])
def test_naming_the_packages_file_keeps_notes_apart_too(package, monkeypatch, how):
    # sudo tw-s3 --settings /etc/tidewater/s3/settings.toml: the path given is a text, and the package's is a Path.
    named = str(package / "etc.toml")
    if how == "variable":
        monkeypatch.setenv("TW_S3_SETTINGS", named)
    elif how == "other way":
        named = str(package / "people" / ".." / "etc.toml")
    elif how == "link":
        (package / "link.toml").symlink_to(named)
        named = str(package / "link.toml")
    path = None if how == "variable" else Path(named) if how == "path" else named
    own = package / "people" / str(os.getuid())
    assert S.load_settings(path).state_dir == str(own)
    assert LG.load(path)[0].state_dir == str(own)
    assert not (package / "state" / LG.FOLDER).exists() and (own / LG.FOLDER).is_dir()      # the copies of the settings too


@pytest.mark.parametrize("started", [True, False])
def test_the_service_that_names_its_file_keeps_to_its_own_folder(package, monkeypatch, started):
    # The service names its settings file in TW_S3_SETTINGS; before its first start the state folder is not there.
    state = package / "service" / "state"
    state.parent.mkdir()
    (package / "etc.toml").write_text(f'state_dir = "{state}"\n', encoding="utf-8")
    monkeypatch.setattr(S, "SERVICE_STATE", state)
    monkeypatch.setattr(S.os, "getuid", lambda: 4711)
    monkeypatch.setattr(S, "_owner", lambda folder: 4711 if started or folder == str(state.parent) else None)
    monkeypatch.setenv("TW_S3_SETTINGS", str(package / "etc.toml"))
    assert S.load_settings().state_dir == str(state)
    assert not list((package / "people").iterdir())


@pytest.mark.skipif(not hasattr(os, "fork") or os.getuid() != 0, reason="needs root, to become another person")
def test_another_person_reads_what_the_pages_saved_and_nothing_else(tmp_path, monkeypatch):
    # As installed: the service made its state folder with UMask=0077.
    state = tmp_path / "state"
    monkeypatch.setattr(S, "SERVICE_STATE", state)
    before = os.umask(0o077)
    try:
        State(str(state))._write("last-check.json", {"secret": "no"})
        S.write_console_file(str(state), {"stale_check_hours": 12})
    finally:
        os.umask(before)
    for up in (tmp_path, *tmp_path.parents):
        if up != up.parent and str(up).startswith("/tmp/"):
            up.chmod(up.stat().st_mode | 0o011)
    child = os.fork()
    if not child:
        code = 9
        try:
            os.setgid(65534)
            os.setuid(65534)
            read = S.read_console_file(str(state)) == {"stale_check_hours": 12}
            shut = 0
            for what in (lambda: os.listdir(state), lambda: (state / "last-check.json").read_text()):
                try:
                    what()
                except PermissionError:
                    shut += 1
            code = 0 if read and shut == 2 else 8
        finally:
            os._exit(code)
    assert os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]) == 0


@pytest.mark.skipif(os.name == "nt", reason="modes are not used on Windows")
def test_any_other_state_folder_stays_private(tmp_path):
    S.write_console_file(str(tmp_path / "mine"), {"stale_check_hours": 12})
    assert (tmp_path / "mine").stat().st_mode & 0o777 == 0o700
