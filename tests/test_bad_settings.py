"""A settings file that is empty, half written, of the wrong types or has unknown keys:
tw-s3 and its service start with the last good copy, one plain line names the file and the
key, and the damaged file and the settings in it are never written over. Temp folders and made-up values; no AWS."""

from __future__ import annotations

import io
import json
import os

import pytest
from conftest import FakeAws
from tidewater_s3 import cli
from tidewater_s3 import last_good as LG
from tidewater_s3 import settings as S
from tidewater_s3 import web
from tidewater_s3.web import BucketsTool

GOOD = 'regions = ["eu-west-1", "us-west-2"]\nmenu_label = "Files"\nmonthly_budget_dollars = 70\n'
SAVED = 'size_warn_percent = 61\nstale_check_hours = 50\n'
# name: (what is in the file now, words the line must have; KEY stands for the setting)
DAMAGE = {
    "empty": (b"", "is empty"),
    "blank-lines": (b"\n \n\t\n", "is empty"),
    "only-a-byte-order-mark": (S.UTF8_BOM, "is empty"),
    "half-a-line": (b'regions = ["eu-west-1", "us-w', "not valid TOML"),
    "half-a-key": (b"monthly_budg", "not valid TOML"),
    "zeros-after-a-power-cut": (b"\x00" * 90, "not UTF-8 text"),
    "wrong-type": (b'\nmonthly_budget_dollars = "seventy"\n', "line 2: monthly_budget_dollars must be"),
    "wrong-list": (b"regions = 5\n", "line 1: regions must be a list"),
    "not-allowed": (b'regions = ["US-WEST-2"]\n', "line 1: regions: 'US-WEST-2'"),
}
UNKNOWN = {"unknown-key": (b'menu_label = "Files"\nregoins = ["eu-west-1"]\n', "line 2: unknown setting 'regoins'"),
           "unknown-key-in-a-group": (b"[names]\nmenu_lable = 'x'\n", "line 2: unknown setting 'menu_lable' (in [names])")}
CASES = [("settings", n) for n in (*DAMAGE, *UNKNOWN)] + [("console", n) for n in DAMAGE]


@pytest.fixture
def files(tmp_path, monkeypatch):
    """A settings file that names its own state folder, and a file saved from the console in it."""
    for var in [v for v in os.environ if v.startswith(("TW_S3_", "BUCKETS_"))]:
        monkeypatch.delenv(var)
    state = tmp_path / "state"
    state.mkdir()
    own = tmp_path / "tw-s3.toml"
    own.write_text(f'state_dir = "{state}"\n{GOOD}', encoding="utf-8")
    saved = S.console_path(str(state))
    saved.write_text(SAVED, encoding="utf-8")
    return {"settings": own, "console": saved}


def tw(files, *argv):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main([*argv, "--settings", str(files["settings"])], aws=FakeAws(), out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def in_effect(files):
    code, out, err = tw(files, "settings", "--json")
    assert code == 0, err
    return json.loads(out), err


@pytest.fixture
def serve(files, monkeypatch):
    """tw-s3 serve up to where it would answer: (what it says, the service's tool)."""
    def start():
        seen = []
        real = web.S3Service
        monkeypatch.setattr("tidewater_s3.web.S3Service", lambda tool, *a, **k: (seen.append(tool), real(tool, *a, **k))[1])
        monkeypatch.setattr(BucketsTool, "keep_stats_fresh", lambda self, stop, **k: None)
        monkeypatch.setattr(cli, "run_server", lambda server: server.server_close())
        code, out, err = tw(files, "serve", "--open", "--port", "0", "--json")
        assert code == 0 and json.loads(out)["status"] == "serving", err
        return err, seen[-1]
    return start


def one_line(err, path, words):
    assert err.count("\n") == 1 and "Traceback" not in err
    assert str(path) in err and words in err and "goes on with the last good copy: " in err
    copy = err.rstrip("\n").rpartition("last good copy: ")[2]
    assert os.path.isfile(copy) and os.stat(copy).st_mode & 0o777 == 0o600


@pytest.mark.parametrize("which,damage", CASES)
def test_the_command_starts_with_the_last_good_settings(files, which, damage):
    before, err = in_effect(files)
    assert err == "" and before["monthly_budget_dollars"] == 70 and before["size_warn_percent"] == 61
    content, words = {**DAMAGE, **UNKNOWN}[damage]
    files[which].write_bytes(content)
    for _ in range(2):           # the damaged file does not take the good copy's place
        now, err = in_effect(files)
        assert now == before
        one_line(err, files[which], words)
    assert files[which].read_bytes() == content


@pytest.mark.parametrize("which,damage", CASES)
def test_the_service_starts_with_the_last_good_settings(files, serve, which, damage):
    err, tool = serve()
    before = tool.s
    assert err == "" and before.size_warn_percent == 61
    assert not any(x["label"] == "Settings file" for x in tool.settings_doc()["status"])
    content, words = {**DAMAGE, **UNKNOWN}[damage]
    files[which].write_bytes(content)
    err, tool = serve()
    assert tool.s == before
    one_line(err, files[which], words)
    line = tool.settings_doc()["status"][0]
    assert line["label"] == "Settings file" and line["tone"] == "attention" and words in line["details"]
    assert files[which].read_bytes() == content


def test_both_files_damaged_at_once(files):
    before, _ = in_effect(files)
    files["settings"].write_bytes(b"regions = [")
    files["console"].write_bytes(b"")
    now, err = in_effect(files)
    assert now == before and err.count("\n") == 1 and str(files["settings"]) in err
    assert LG.NAMES["settings"] in err and S.CONSOLE_FILE in err


def test_a_good_file_counts_again_and_becomes_the_copy(files):
    in_effect(files)
    files["settings"].write_bytes(b"")
    in_effect(files)
    good = files["settings"]
    good.write_text(f'state_dir = "{files["console"].parent}"\nmenu_label = "New"\n', encoding="utf-8")
    now, err = in_effect(files)
    assert err == "" and now["menu_label"] == "New" and now["monthly_budget_dollars"] != 70
    good.write_bytes(b"menu_label = ")
    assert in_effect(files)[0]["menu_label"] == "New"


def test_a_change_in_one_file_that_the_other_cannot_go_with(files):
    """The console's value was fine until the settings file changed: the line names it, and the old pair counts."""
    files["settings"].write_text(files["settings"].read_text() + 'environments = ["dev", "lab"]\n')
    files["console"].write_text('default_environment = "lab"\n')
    before, err = in_effect(files)
    assert err == "" and before["default_environment"] == "lab"
    files["settings"].write_text(files["settings"].read_text().replace('"lab"', '"prod"'))
    now, err = in_effect(files)
    assert now == before and "default_environment" in err and err.count("\n") == 1


@pytest.mark.parametrize("damage", [n for n in (*DAMAGE, *UNKNOWN) if DAMAGE.get(n, ("", ""))[1] != "is empty"])
def test_a_file_that_never_worked_is_refused_as_before(files, damage):
    content, words = {**DAMAGE, **UNKNOWN}[damage]
    files["settings"].write_bytes(content)
    code, out, err = tw(files, "settings")
    assert code == 1 and out == "" and err.startswith("Error (settings): ") and words in err and err.count("\n") == 1


def test_a_file_that_is_gone_or_a_wrong_variable_is_refused_as_before(files, monkeypatch):
    in_effect(files)
    monkeypatch.setenv("TW_S3_REGIONS", "US-WEST-2")
    code, _, err = tw(files, "settings")
    assert code == 1 and "TW_S3_REGIONS (from the environment)" in err
    monkeypatch.delenv("TW_S3_REGIONS")
    files["settings"].unlink()
    code, _, err = tw(files, "settings")
    assert code == 1 and "settings file not found" in err


def test_a_console_file_taken_away_is_not_brought_back(files):
    in_effect(files)
    files["console"].unlink()
    now, err = in_effect(files)
    assert err == "" and now["size_warn_percent"] != 61
    files["settings"].write_bytes(b"")
    assert in_effect(files)[0] == now


def test_comments_only_is_somebodys_choice(files):
    in_effect(files)
    files["settings"].write_text("# nothing set\n")
    now, err = in_effect(files)
    assert err == "" and now["monthly_budget_dollars"] != 70


@pytest.mark.parametrize("argv", [("setup",), ("uninstall",), ("settings", "--upgrade")])
@pytest.mark.parametrize("damage", ["empty", "wrong-type"])
def test_setup_uninstall_and_upgrade_go_by_the_file_itself(files, argv, damage):
    in_effect(files)
    files["settings"].write_bytes(DAMAGE[damage][0])
    code, out, err = tw(files, *argv)
    assert code == 1 and out == "" and err.startswith("Error (settings): ") and DAMAGE[damage][1] in err


@pytest.mark.parametrize("damage", ["empty", "wrong-type"])
def test_doctor_names_the_damage(files, damage):
    in_effect(files)
    files["settings"].write_bytes(DAMAGE[damage][0])
    code, out, _ = tw(files, "doctor", "--offline", "--json")
    part = next(p for p in json.loads(out)["parts"] if p["id"] == "settings")
    assert code == 1 and part["state"] == "missing" and DAMAGE[damage][1] in part["words"]


def test_a_console_file_emptied_while_the_service_runs_is_not_written_over(files, serve):
    _, tool = serve()
    from tidewater_s3 import console_settings as CS
    from tidewater_toolkit.serve import HttpError
    files["console"].write_bytes(b"")
    with pytest.raises(HttpError, match="is empty.*Nothing was saved"):
        CS._saved_values(tool.s)
    assert files["console"].read_bytes() == b""


def test_a_folder_that_takes_no_copy_stops_nothing(files, monkeypatch):
    def full(*a, **k):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(LG, "write_whole", full)
    now, err = in_effect(files)
    assert err == "" and now["monthly_budget_dollars"] == 70


def test_only_the_newest_copies_stay(files, tmp_path, monkeypatch):
    monkeypatch.setattr(LG, "KEEP", 3)
    for i in range(6):
        p = tmp_path / f"s{i}.toml"
        p.write_text(f"monthly_budget_dollars = {i + 1}\n")
        in_effect({"settings": p})
    root = next(iter(LG.load(p)[2]), None) or LG._folder(p, None).parent
    assert len(list(root.iterdir())) == 3
    p.write_bytes(b"")
    assert in_effect({"settings": p})[0]["monthly_budget_dollars"] == 6


def test_the_packages_service_and_a_person_each_keep_their_own_copy(files, tmp_path, monkeypatch):
    people = tmp_path / "people"
    people.mkdir()
    monkeypatch.setattr(S, "PACKAGED", files["settings"])
    monkeypatch.setattr(S, "SERVICE_STATE", files["console"].parent)
    monkeypatch.setattr(S, "PEOPLE", people)
    for uid, root in ((os.getuid(), files["console"].parent), (os.getuid() + 1, people / str(os.getuid()))):
        monkeypatch.setattr(S, "_owner", lambda folder, uid=uid: uid)
        assert LG.load()[1] == ""
        good = files["settings"].read_bytes()
        files["settings"].write_bytes(b"")
        s, damage, copies = LG.load()
        assert s.regions == ("eu-west-1", "us-west-2") and "is empty" in damage
        assert [c.parent.parent for c in copies] == [root / LG.FOLDER]
        files["settings"].write_bytes(good)


def test_the_folder_of_the_copies_has_no_digits_and_the_earlier_name_is_still_read(files):
    p = files["settings"]
    LG.load(p)
    folder = LG._folder(p, None)
    assert folder.is_dir()
    assert folder.name.isalpha() and len(folder.name) == 16
    folder.rename(LG._earlier(folder, p))            # as an earlier build left it
    good = p.read_bytes()
    p.write_bytes(b"")
    s, damage, copies = LG.load(p)
    assert s.regions == ("eu-west-1", "us-west-2") and "is empty" in damage and copies[0].read_bytes() == good
    p.write_bytes(good)
    assert LG.load(p)[1] == "" and folder.is_dir()   # a good load keeps the copies under today's name
