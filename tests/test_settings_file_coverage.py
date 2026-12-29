"""Settings file reading coverage.

Made-up files in temp folders only; no AWS calls. The console-settings coverage job (39ba9b3) tested every setting
left out, of the wrong kind, unknown, and files that are empty, not TOML, not UTF-8 or a folder. This adds odd
encodings (a byte-order mark, UTF-16 and UTF-32, Latin-1, Windows and old Mac line ends, NUL bytes), files nested
too deeply, TOML values Python reads as dates, floats or tables of tables, unknown keys inside group tables and near
misses, text that breaks a line or reads backwards, and the same files through tw-s3 itself.
"""

from __future__ import annotations

import io
import json
import os
from pathlib import Path

import pytest
from conftest import FakeAws
from tidewater_s3.cli import main
from tidewater_s3.settings import (Settings, SettingsError, console_path, from_dict, load_settings, plain_text,
                                   read_console_file, read_toml)

TEXT = 'menu_label = "Files"\nhome_lead = false\nregions = ["eu-west-1", "us-east-1"]\n'
BOM = b"\xef\xbb\xbf"
E_ACUTE = chr(0xE9)
LINE_SEP, PARA_SEP, RLO, RLI, LRM, NEL = chr(0x2028), chr(0x2029), chr(0x202E), chr(0x2067), chr(0x200E), chr(0x85)
LONE_SURROGATE = chr(0xDCFF)          # how Python hands over a byte that is not UTF-8 in an environment variable
PACKAGE = chr(0x1F4E6)
FAMILY = chr(0x1F469) + chr(0x200D) + chr(0x1F467)   # an emoji joined with a zero-width joiner: still plain text


@pytest.fixture
def clean_env(monkeypatch):
    for var in [v for v in os.environ if v.startswith(("TW_S3_", "BUCKETS_"))]:
        monkeypatch.delenv(var)


def _file(tmp_path: Path, content: bytes, name: str = "settings.toml") -> Path:
    p = tmp_path / name
    p.write_bytes(content)
    return p


def _load(tmp_path: Path, content: bytes | None = None, environ: dict[str, str] | None = None) -> Settings:
    env = {"TW_S3_STATE_DIR": str(tmp_path / "state"), **(environ or {})}
    return load_settings(None if content is None else _file(tmp_path, content), environ=env)


def _expect_files_text(s: Settings) -> None:
    assert (s.menu_label, s.home_lead, s.regions) == ("Files", False, ("eu-west-1", "us-east-1"))


# ------------------------------------------------------------ encodings that are UTF-8 after all (fixed: BOM)

@pytest.mark.parametrize("content", [
    TEXT.encode(),
    BOM + TEXT.encode(),                                   # Notepad's "UTF-8 with BOM": was "Invalid statement"
    TEXT.replace("\n", "\r\n").encode(),                    # Windows line ends
    BOM + TEXT.replace("\n", "\r\n").encode(),
    TEXT.replace("\n", "\r").encode(),                       # old Mac line ends, read as before
    ("# r" + E_ACUTE + "glages\n" + TEXT).encode(),          # accents in a comment
], ids=["plain", "bom", "crlf", "bom-crlf", "cr", "accented-comment"])
def test_utf8_files_read_the_same_whatever_their_mark_or_line_ends(tmp_path, clean_env, content):
    _expect_files_text(_load(tmp_path, content))


def test_a_file_holding_only_a_bom_or_blank_lines_gives_the_defaults(tmp_path, clean_env):
    for content in (BOM, BOM + b"\r\n", b"  \n\t\r\n", b"# nothing yet\n"):
        assert _load(tmp_path, content) == _load(tmp_path)


def test_a_bom_is_taken_off_once_only(tmp_path, clean_env):
    with pytest.raises(SettingsError, match="not valid TOML"):
        _load(tmp_path, BOM + BOM + TEXT.encode())


def test_accented_and_emoji_text_is_kept_as_written(tmp_path, clean_env):
    label = "Donn" + E_ACUTE + "es " + PACKAGE
    s = _load(tmp_path, BOM + ('menu_label = "' + label + '"\n[owner_people]\nana = "Ana ' + FAMILY + '"\n').encode())
    assert s.menu_label == label and s.owner_people == {"ana": "Ana " + FAMILY}


# ------------------------------------------------------------ encodings that are not UTF-8 (fixed: named as such)

@pytest.mark.parametrize("codec", ["utf-16", "utf-16-le", "utf-16-be", "utf-32", "utf-32-be"])
def test_utf16_and_utf32_files_are_named_with_what_to_do(tmp_path, clean_env, codec):
    p = _file(tmp_path, TEXT.encode(codec))
    with pytest.raises(SettingsError) as e:
        load_settings(p, environ={"TW_S3_STATE_DIR": str(tmp_path)})
    assert str(e.value) == f"settings file is not UTF-8 text: {p} (it looks like UTF-16 or UTF-32; save it as UTF-8)"


@pytest.mark.parametrize("content", [
    ('menu_label = "Donn' + E_ACUTE + 'es"\n').encode("latin-1"),
    b"menu_label = \x93S3\x94\n",                          # Windows-1252 curly quotes
    b"menu_label = \"S3\"\n\xc3",                          # cut part-way through a character
    b'menu_label = "\xed\xa0\x80"\n',                        # a surrogate written as UTF-8 bytes
], ids=["latin-1", "cp1252", "cut-character", "encoded-surrogate"])
def test_other_encodings_are_not_utf8_text_naming_the_file(tmp_path, clean_env, content):
    p = _file(tmp_path, content)
    with pytest.raises(SettingsError) as e:
        load_settings(p, environ={"TW_S3_STATE_DIR": str(tmp_path)})
    assert str(e.value) == f"settings file is not UTF-8 text: {p}"


@pytest.mark.parametrize("content,why", [
    (b'menu_label = "S3"\x00\n', "Expected newline"),          # one NUL byte in UTF-8 text: TOML names it
    (b'menu_label = "S\x003"\n', "Illegal character"),
    ("menu_label = " + chr(0x201C) + "S3" + chr(0x201D) + "\n", "Invalid value"),   # curly quotes typed by a phone
    ("menu_label" + chr(0xA0) + '= "S3"\n', "Expected '='"),   # a no-break space after the key
    (chr(0x200B) + 'menu_label = "S3"\n', "Invalid statement"),   # a zero-width space before it
    ('menu_label = "' + "\\" + 'ud800"\n', "not a Unicode scalar value"),
    ('menu_label = "a"\nmenu_label = "b"\n', "Cannot overwrite a value"),
    ('[kms_keys]\n[kms_keys]\n', "Cannot declare"),
], ids=["nul", "nul-in-text", "curly-quotes", "nbsp", "zwsp", "escaped-surrogate", "twice", "table-twice"])
def test_odd_characters_are_plain_toml_errors_naming_the_file(tmp_path, clean_env, content, why):
    p = _file(tmp_path, content if isinstance(content, bytes) else content.encode())
    with pytest.raises(SettingsError) as e:
        load_settings(p, environ={"TW_S3_STATE_DIR": str(tmp_path)})
    assert str(e.value).startswith("settings file is not valid TOML: ") and why in str(e.value)
    assert str(p) in str(e.value)


@pytest.mark.parametrize("content", [
    b"regions = " + b"[" * 5000 + b"]" * 5000 + b"\n",
    b"kms_keys = " + b"{a = " * 3000 + b"1" + b"}" * 3000 + b"\n",
], ids=["lists", "tables"])
def test_a_file_nested_too_deeply_is_a_plain_error_not_a_crash(tmp_path, clean_env, content):
    p = _file(tmp_path, content)                         # was RecursionError out of tw-s3
    with pytest.raises(SettingsError) as e:
        load_settings(p, environ={"TW_S3_STATE_DIR": str(tmp_path)})
    assert str(e.value) == f"settings file is not valid TOML: lists or tables nested too deeply: {p}"


def test_the_console_file_is_read_the_same_way(tmp_path, clean_env):
    state = tmp_path / "state"
    state.mkdir()
    cf = console_path(str(state))
    cf.write_bytes(BOM + b'menu_label = "Kept"\r\n')
    assert read_console_file(str(state)) == {"menu_label": "Kept"} and _load(tmp_path).menu_label == "Kept"
    for content, why in [('menu_label = "Kept"\n'.encode("utf-16"), "looks like UTF-16"),
                         (b"regions = " + b"[" * 5000 + b"]" * 5000, "nested too deeply")]:
        cf.write_bytes(content)
        with pytest.raises(SettingsError) as e:
            _load(tmp_path)
        assert str(e.value).startswith(f"{cf}: ") and why in str(e.value)


def test_read_toml_gives_the_table_and_keeps_its_missing_file_words(tmp_path):
    assert read_toml(_file(tmp_path, BOM + b"[names]\r\nmenu_label = 'x'\r\n")) == {"names": {"menu_label": "x"}}
    with pytest.raises(SettingsError, match="settings file not found: "):
        read_toml(tmp_path / "gone.toml")


# ------------------------------------------------------------ unknown keys (fixed: the key itself, a near name)

@pytest.mark.parametrize("line,message", [
    ('menu_lable = "S3"', "unknown setting 'menu_lable'; did you mean menu_label?"),
    ('Menu_Label = "S3"', "unknown setting 'Menu_Label'; did you mean menu_label?"),
    ('menu-label = "S3"', "unknown setting 'menu-label'; did you mean menu_label?"),
    ('" menu_label" = "S3"', "unknown setting ' menu_label'; did you mean menu_label?"),
    ('REGIONS = ["us-east-1"]', "unknown setting 'REGIONS'; did you mean regions?"),
    ("colour = 1", "unknown setting 'colour'"),
    ('"" = 1', "unknown setting ''"),
    ("[names]\nmenu_lable = 'S3'", "unknown setting 'menu_lable' (in [names]); did you mean menu_label?"),
    ("[names]\nmenu_label = 'S3'\ncolour = 1", "unknown setting 'colour' (in [names])"),
    ("names = 5", "unknown setting 'names'"),
    ("[names.more]\nmenu_label = 'S3'", "unknown setting 'more' (in [names])"),
], ids=["typo", "capitals", "hyphen", "space", "upper", "far", "empty", "in-group", "far-in-group", "group-not-table",
        "group-in-group"])
def test_an_unknown_key_is_named_with_the_nearest_setting(tmp_path, clean_env, line, message):
    with pytest.raises(SettingsError) as e:
        _load(tmp_path, (line + "\n").encode())
    where, _, words = str(e.value).partition(", line ")
    assert where.endswith(".toml") and words.split(": ", 1)[1] == message   # file and line in front


def test_group_tables_and_quoted_keys_still_read(tmp_path, clean_env):
    s = _load(tmp_path, b'"menu_label" = "Q"\n[names]\n[serve]\nserve_port = 21102\nhome_lead = false\n')
    assert (s.menu_label, s.serve_port, s.home_lead) == ("Q", 21102, False)
    assert from_dict({"names": {}}) == Settings()
    with pytest.raises(SettingsError, match="unknown setting 'menu_lable'; did you mean menu_label"):
        from_dict({"menu_lable": "x"})           # the console and tests build settings this way too


def test_an_unknown_key_in_the_console_file_is_still_ignored(tmp_path, clean_env):
    state = tmp_path / "state"
    state.mkdir()
    console_path(str(state)).write_text('menu_lable = "x"\nmenu_label = "Kept"\n')
    assert _load(tmp_path).menu_label == "Kept"


# ------------------------------------------------------------ missing keys and TOML kinds Python reads otherwise

def test_a_file_naming_only_grouped_settings_keeps_the_rest(tmp_path, clean_env):
    s = _load(tmp_path, b"[retention]\nmin_retention_days = 2\n")
    assert s.min_retention_days == 2 and s.menu_label == Settings().menu_label and s.regions == Settings().regions


@pytest.mark.parametrize("line,message", [
    ("check_time = 2026-12-17", "check_time must be text"),
    ("check_time = 2026-12-17T02:30:00Z", "check_time must be text"),
    ("check_time = 2026-12-17 02:30:00", "check_time must be text"),
    ("serve_port = inf", "serve_port must be a whole number"),
    ("monthly_budget_dollars = nan", "monthly_budget_dollars must be a whole number"),
    ("monthly_budget_dollars = 1e3", "monthly_budget_dollars must be a whole number"),
    ("serve_port = 99999999999999999999999999", "serve_port must be 1 to 65535"),
    ("serve_port = 0x5265", None),                       # hexadecimal is a whole number in TOML: 21093
    ("home_lead = 'true'", "home_lead must be true or false"),
    ("home_lead = True", "not valid TOML"),
    ("[[kms_keys]]\na = 1", "kms_keys must be a table"),
    ("[menu_label]\na = 1", "menu_label must be text"),
    ("menu_label.x = 'S3'", "menu_label must be text"),
    ("regions = [{a = 1}]", "regions must be a list of text values"),
    ('regions = ["us-east-1", 1]', "regions must be a list of text values"),
    ("regions = []", "regions must name at least one region"),
    ('regions = """us-east-1"""', "regions must be a list of text values"),
    ('[kms_keys]\n"us-east-1\\n" = "arn:aws:kms:us-east-1:111122223333:key/x"', "is not the name of a standard AWS region"),
    ('environments = ["dev", "' + "e" + chr(0x301) + '"]', "choices use lowercase letters"),
    ('regions = ["us' + chr(0xFF0D) + 'east-1"]', "is not the name of a standard AWS region"),
], ids=["date", "datetime", "local-datetime", "inf", "nan", "float", "huge", "hex", "quoted-bool", "capital-bool",
        "array-of-tables", "table-for-text", "dotted", "table-in-list", "mixed-list", "empty-list", "multi-line-text",
        "line-break-in-key", "combining-accent", "full-width-hyphen"])
def test_toml_kinds_python_reads_otherwise_are_named(tmp_path, clean_env, line, message):
    if message is None:
        assert _load(tmp_path, (line + "\n").encode()).serve_port == 0x5265
        return
    with pytest.raises(SettingsError, match=message):
        _load(tmp_path, (line + "\n").encode())


# ------------------------------------------------------------ text that breaks a line or reads backwards (fixed)

@pytest.mark.parametrize("char", [LINE_SEP, PARA_SEP, RLO, RLI, LRM, NEL, LONE_SURROGATE, "\x1b", "\t"],
                         ids=["line-sep", "para-sep", "rtl-override", "rtl-isolate", "ltr-mark", "next-line",
                              "surrogate", "escape", "tab"])
def test_menu_label_and_owner_names_refuse_hidden_breaks_and_direction_changes(char):
    assert not plain_text("S3" + char)
    with pytest.raises(SettingsError, match="menu_label must be 1 to 24 characters, on one line"):
        from_dict({"menu_label": "S3" + char})
    for table in ("owner_people", "owner_groups"):
        with pytest.raises(SettingsError, match=f"{table}: the name for ana must be plain text"):
            from_dict({table: {"ana": "Ana" + char + "Smith"}})


def test_plain_text_still_takes_accents_emoji_and_other_scripts():
    for text in ("Donn" + E_ACUTE + "es", PACKAGE + " S3", FAMILY, chr(0x5D0) + chr(0x5D1), chr(0x6F22) + chr(0x5B57),
                 "S3 <b>", ""):
        assert plain_text(text), ascii(text)
    assert from_dict({"menu_label": chr(0x5D0) + chr(0x5D1) + " S3"}).menu_label.endswith("S3")
    with pytest.raises(SettingsError, match="plain text"):
        from_dict({"owner_people": {"ana": "Ana <b>"}})


def test_a_variable_holding_bytes_that_are_not_utf8_is_refused_not_shown(tmp_path, clean_env):
    with pytest.raises(SettingsError, match="menu_label must be"):
        _load(tmp_path, environ={"TW_S3_MENU_LABEL": "S3" + LONE_SURROGATE})


# ------------------------------------------------------------ through tw-s3 itself

def _cli(argv):
    out, err = io.StringIO(), io.StringIO()
    code = main(argv, aws=FakeAws(), out=out, err=err)
    return code, out.getvalue(), err.getvalue()


@pytest.mark.parametrize("content,words", [
    (TEXT.encode("utf-16"), "looks like UTF-16"),
    (("menu_label = 'Donn" + E_ACUTE + "es'\n").encode("latin-1"), "not UTF-8 text"),
    (b"regions = " + b"[" * 5000 + b"]" * 5000, "nested too deeply"),
    (b"Menu_Label = 'S3'\n", "did you mean menu_label?"),
    (("menu_label = 'S3" + RLO + "'\n").encode(), "on one line"),
], ids=["utf-16", "latin-1", "deep", "capital-key", "rtl"])
def test_tw_s3_names_a_bad_file_in_one_line_or_one_json_document(tmp_path, clean_env, monkeypatch, content, words):
    monkeypatch.setenv("TW_S3_STATE_DIR", str(tmp_path / "state"))
    p = _file(tmp_path, content)
    code, out, err = _cli(["settings", "--settings", str(p)])
    assert code == 1 and out == "" and err.startswith("Error (settings): ") and words in err
    assert err.count("\n") == 1 and "Traceback" not in err
    code, out, err = _cli(["settings", "--settings", str(p), "--json"])
    doc = json.loads(out)
    assert code == 1 and err == "" and doc["error"] == "settings" and words in doc["message"]


def test_tw_s3_reads_a_bom_and_windows_line_ends(tmp_path, clean_env, monkeypatch):
    monkeypatch.setenv("TW_S3_STATE_DIR", str(tmp_path / "state"))
    p = _file(tmp_path, BOM + TEXT.replace("\n", "\r\n").encode())
    code, out, _ = _cli(["settings", "--settings", str(p), "--json"])
    assert code == 0 and json.loads(out)["menu_label"] == "Files"
