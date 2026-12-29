"""The settings file under odd input, by property.

Whatever is in the settings file, the console's file or a TW_S3_ variable, the settings are either read or refused
with one SettingsError: one plain line, not too long, that names the setting and where it was given. Never another
exception. The values are made by a seeded random generator, so a failure repeats; SEEDS says how many rounds.
Made-up values in temp folders; no AWS.
"""
from __future__ import annotations

import io
import json
import os
import random
import re
from dataclasses import fields, replace
from pathlib import Path

import pytest
from tidewater_toolkit.settings import kinds

from tidewater_s3.cli import main
from tidewater_s3.console_settings import env_keys
from tidewater_s3.settings import (
    CONSOLE_KEYS,
    MAX_DIGITS,
    PATH_KEYS,
    Settings,
    SettingsError,
    console_path,
    load_settings,
    path_problem,
    plain_text,
    toml_text,
)

KINDS = kinds(Settings)
ALL = sorted(KINDS)
KNOWN = {f.name for f in fields(Settings)}
SEEDS = range(20)
ESC, RLO, NUL, BACKSLASH = chr(0x1B), chr(0x202E), chr(0), chr(92)
LONG_NUMBER, LONG_HEX = "9" * (MAX_DIGITS + 700), "0x" + "f" * MAX_DIGITS
# Words of Python or of a library that a person should never read.
PYTHON_WORDS = re.compile(r"Traceback|Errno|object has no attribute|NoneType|<class |set_int_max_str_digits|recursion|"
                          r"codec can't|unhashable|not subscriptable")


def _text(value: str) -> str:
    """value as a TOML text, every unusual character escaped."""
    out = []
    for c in value:
        n = ord(c)
        out.append(c if c.isascii() and c.isprintable() and c not in '"' + BACKSLASH
                   else BACKSLASH + ("u%04X" % n if n < 0x10000 else "U%08X" % n))
    return '"' + "".join(out) + '"'


TEXTS = ["", " ", "x", "x" * 3000, "a b " * 400, "a\nb", "02:30\n", "111122223333\n", NUL, ESC + "[31m", RLO + "x",
         chr(0x2028), "日本語", "١٢", "²", "１２３４５６７８９０１２", "it's", 'say "hi"', BACKSLASH, "{", "{}", "{0}", "{a.b}",
         "{scope", "*", "../..", "~", "~no-such-person/x", "http://[::1", "http://[bad/", "http://localhost:abc",
         "https://x:99999", "us-east-1", "STANDARD_IA:²", "GLACIER:" + "9" * 30, "arn:aws:kms:us-east-1:1:key/x"]
OTHER = ["0", "-1", "1", "9" * 30, LONG_NUMBER, LONG_HEX, "1.5", "nan", "-inf", "1e999", "true", "false", "2026-12-18",
         "02:30:00", "2026-12-18T02:30:00Z"]
SCALARS = [_text(t) for t in TEXTS] + OTHER
ODD_KEYS = ["us-east-1", "short", "", " ", "a b", "a'b", 'a"b', "日本", "a\nb", RLO + "x", ESC + "[2J", "a-b", "k" * 500,
            "*", "12", "dev", "public_blocked", "console_section", "website_price_class", "Regions", "menu_lable"]


def _key(r: random.Random) -> str:
    return _text(r.choice(ODD_KEYS) if r.random() < 0.5 else r.choice(ALL))


def _value(r: random.Random, depth: int = 0) -> str:
    kind = r.random()
    if depth > 2 or kind < 0.6:
        return r.choice(SCALARS)
    if kind < 0.8:
        return "[" + ", ".join(_value(r, depth + 1) for _ in range(r.randrange(4))) + "]"
    return "{" + ", ".join(f"{_key(r)} = {_value(r, depth + 1)}" for _ in range(r.randrange(4))) + "}"


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for var in [v for v in os.environ if v.startswith(("TW_S3_", "BUCKETS_"))]:
        monkeypatch.delenv(var)


class Reader:
    """Reads made-up settings from one place and holds every refusal to the rules."""

    def __init__(self, folder: Path):
        self.file, self.state = folder / "settings.toml", folder / "state"
        self.state.mkdir()
        self.env = {"TW_S3_STATE_DIR": str(self.state)}

    def read(self, file: str | bytes = "", console: str | None = None, **env: str) -> Settings | str:
        """The settings, or the words they were refused with."""
        self.file.write_bytes(file if isinstance(file, bytes) else file.encode())
        saved = console_path(str(self.state))
        saved.unlink(missing_ok=True)
        if console is not None:
            saved.write_text(console, encoding="utf-8")
        given = ascii(file or console or env)[:300]
        try:
            return load_settings(self.file, environ={**self.env, **env})
        except SettingsError as e:
            words = str(e)
        except Exception as e:          # the one thing that must never happen
            pytest.fail(f"{type(e).__name__} instead of a plain refusal for {given}: {str(e)[:200]}")
        assert plain_text(words), f"{given}: {words!r}"
        assert not PYTHON_WORDS.search(words), f"{given}: {words}"
        assert len(words) < 1200 + 2 * len(str(self.file)), f"{given}: {len(words)} characters"
        assert any(where in words for where in (str(self.file), str(saved), "(from the environment)", "TW_S3_")), words
        return words


@pytest.fixture
def reader(tmp_path):
    return Reader(tmp_path)


# ------------------------------------------------------------ every setting

def _shapes(value: str):
    yield "scalar", value
    yield "list", f"[{value}]"
    yield "table", f'{{"us-east-1" = {value}}}'
    yield "table", f"{{short = {value}}}"
    yield "table", f"{{short = [{value}]}}"
    if value.startswith('"'):
        yield "table", f'{{{value} = "x"}}'


def _wrong_kind(kind: str, shape: str, value: str) -> bool:
    if shape != "scalar" or kind in ("list", "table"):
        return shape != kind or (kind == "list" and not value.startswith('["'))
    is_kind = {"str": value.startswith('"'), "bool": value in ("true", "false"),
               "int": re.fullmatch(r"-?[0-9]+|0x[0-9a-f]+", value) is not None}
    return not is_kind[kind]


@pytest.mark.parametrize("name", ALL)
def test_an_odd_value_is_read_or_refused_naming_the_setting_and_its_line(reader, name):
    r = random.Random(name)
    inside = set(r.sample(SCALARS, 12))         # every value as it is; a dozen of them in lists and tables too
    for scalar in SCALARS:
        for shape, value in _shapes(scalar):
            if shape != "scalar" and scalar not in inside:
                continue
            got = reader.read(f"# made up\n{name} = {value}\n")
            if isinstance(got, str):
                assert name in got and f"{reader.file}, line 2: " in got, got
            else:
                assert not _wrong_kind(KINDS[name], shape, value), f"{name} took {value[:80]}"
            if name in CONSOLE_KEYS:
                got = reader.read(console=f"{name} = {value}\n")
                assert not isinstance(got, str) or name in got, got


ODD_VARIABLES = ["", " ", "x", "5", " 5 ", "1_0", "²", "١٢", "null", "[]", "[1]", "{", "{}", '{"a":', '{"a":1}', '{"a":null}',
                 '{"a":NaN}', '{"a\\nb":"x"}', LONG_NUMBER, '{"a":' + LONG_NUMBER + "}", "[" * 100_000, "a\nb", ESC, RLO,
                 chr(0xDCFF), "~no-such-person/x", "x" * 5000]


@pytest.mark.parametrize("name", ALL)
def test_an_odd_variable_is_read_or_refused_by_its_name(reader, name):
    var = "TW_S3_" + name.upper()
    for value in ODD_VARIABLES:
        got = reader.read(**{var: value})
        if isinstance(got, str):
            assert var in got, got


# ------------------------------------------------------------ whole files

@pytest.mark.parametrize("seed", SEEDS)
def test_a_random_file_is_read_or_refused_in_one_plain_line(reader, seed):
    r = random.Random(seed)
    for _ in range(100):
        text = "".join(f"[{_key(r)}]\n" if r.random() < 0.2 else f"{_key(r)} = {_value(r)}\n"
                       for _ in range(r.randrange(1, 4)))
        reader.read(text)
        reader.read(console=text)


GOOD = {"menu_label": "Files", "regions": ["eu-west-1", "us-east-1"], "size_warn_percent": 80, "home_lead": False,
        "check_time": "04:15", "monthly_budget_dollars": 25, "access_log_buckets": {"us-east-1": "made-up-logs"},
        "retention_presets": {"short": 30, "long": 400}, "owner_people": {"ana": "Ana B"}, "extra_tags": {"Team": "x y"}}


@pytest.mark.parametrize("seed", SEEDS)
def test_a_damaged_file_is_read_or_refused_in_one_plain_line(reader, seed):
    """A good file with bytes changed, left out, put in or doubled, as a bad save or a slip of the hand does."""
    r = random.Random(seed)
    good = toml_text(GOOD).encode()
    for _ in range(100):
        data = bytearray(good)
        for _ in range(r.randrange(1, 4)):
            at = r.randrange(len(data))
            how = r.randrange(5)
            if how == 0:
                data[at] = r.randrange(256)
            elif how == 1:
                del data[at:at + r.randrange(1, 30)]
            elif how == 2:
                data[at:at] = r.choice([b'"', b"'", b"[", b"]", b"{", b"}", b"=", b"\n", b"\r", b"#", b"\x00", b"\xff", b"."])
            elif how == 3:
                data[at:at] = data[at:at + r.randrange(1, 60)]
            else:
                del data[at + 1:]
        reader.read(bytes(data))


@pytest.mark.parametrize("seed", SEEDS)
def test_settings_left_out_keep_their_default(reader, seed):
    r = random.Random(seed)
    some = {k: v for k, v in GOOD.items() if r.random() < 0.5}
    want = {k: tuple(v) if isinstance(v, list) else v for k, v in some.items()}
    assert reader.read(toml_text(some)) == replace(Settings(), state_dir=str(reader.state), **want)


@pytest.mark.parametrize("seed", SEEDS)
def test_an_unknown_key_is_named_wherever_it_is(reader, seed):
    r = random.Random(seed)
    for _ in range(30):
        key = "".join(r.choice("abcdefgz_-AZ09 .é") for _ in range(r.randrange(1, 15)))
        if key in KNOWN:
            continue
        line = f"{_text(key)} = {r.choice(['1', 'true', _text('x'), '[]'])}\n"
        for text in (line, 'menu_label = "S3"\n' + line, "[names]\n" + line):
            got = reader.read(text)
            assert isinstance(got, str) and f"unknown setting {key!r}" in got, got


# ------------------------------------------------------------ what the properties found (fixed)

@pytest.mark.parametrize("text, words", [
    (f"\nserve_port = {LONG_NUMBER}\n", "line 2: serve_port holds a whole number of more than 4300 digits"),
    (f"[scan]\nscan_buckets = [{LONG_HEX}]\n", "line 2: scan_buckets holds a whole number of more than 4300 digits"),
    (f"[size_limits]\nmade-up = {LONG_NUMBER}\n", "line 1: size_limits holds a whole number of more than 4300 digits"),
    (f"# {LONG_NUMBER}\ncolour = {LONG_NUMBER}\n", "line 2: 'colour' holds a whole number of more than 4300 digits"),
    ("min_retention_days = 90\n", "line 1: retention_presets: 'short' is outside the allowed range "
                                  "(min_retention_days 90 to max_retention_days 3650)"),
    ('\nstate_dir = "~no-such-person/x"\n', "line 2: state_dir names a home folder this machine does not have"),
    ("\ntoken_file = " + _text("a" + NUL) + "\n", "line 2: token_file holds a NUL character"),
    ('naming_file = "' + "x" * 300 + '"\n', "line 1: naming_file is too long to be a path"),
    ('regions = ["' + "x y" * 1000 + '"]\n', "... (3000 characters)".replace("...", "...'")),
    ("[" + _text("a\nb" + RLO) + "]\ncolour = 1\n", "unknown setting 'colour' (in [a" + BACKSLASH + "nb"),
], ids=["digits", "hex", "in-a-table", "unknown-key", "range-names-the-setting", "no-home", "nul", "long-path",
        "long-value", "group-name"])
def test_tw_s3_says_what_was_a_traceback_or_unclear(tmp_path, monkeypatch, text, words):
    monkeypatch.setenv("HOME", str(tmp_path))       # no TW_S3_STATE_DIR: the file's own state_dir counts
    path = tmp_path / "settings.toml"
    path.write_text(text)
    out, err = io.StringIO(), io.StringIO()
    assert main(["settings", "--settings", str(path)], out=out, err=err) == 1
    said = err.getvalue()
    assert out.getvalue() == "" and said.startswith("Error (settings): ") and said.count("\n") == 1
    assert words in said and str(path) in said and "Traceback" not in said
    out, err = io.StringIO(), io.StringIO()
    assert main(["settings", "--settings", str(path), "--json"], out=out, err=err) == 1
    assert json.loads(out.getvalue())["error"] == "settings" and err.getvalue() == ""


def test_variables_with_too_deep_or_too_long_json_are_named(reader):
    said = reader.read(TW_S3_KMS_KEYS="[" * 100_000)
    assert "TW_S3_KMS_KEYS must be a JSON object" in said and said.endswith("(it is nested too deeply)")
    long = '{"made-up": ' + LONG_NUMBER + "}"
    with pytest.raises(SettingsError, match="SIZE_LIMITS must be a JSON object, .*a number in it is too long"):
        env_keys({"TW_S3_SIZE_LIMITS": long})
    assert reader.read(TW_S3_KMS_KEYS="[]") == 'TW_S3_KMS_KEYS must be a JSON object, like {"name": "value"}; it is a list'


def test_the_settings_path_itself_can_be_odd(tmp_path):
    env = {"TW_S3_STATE_DIR": str(tmp_path)}
    for path, words in (("~no-such-person/s.toml", "names a home folder this machine does not have"),
                        ("x" * 300, "is too long to be a path"), ("a" + NUL, "holds a NUL character")):
        with pytest.raises(SettingsError) as e:
            load_settings(path, environ=env)
        assert str(e.value).startswith("the settings file's path ") and words in str(e.value)


def test_a_machine_with_no_home_folder_is_refused_only_for_a_path_about_to_be_used(reader, monkeypatch):
    def no_home(self):
        if str(self).startswith("~"):
            raise RuntimeError("Could not determine home directory.")
        return self
    monkeypatch.setattr(Path, "expanduser", no_home)
    assert reader.read().token_file.startswith("~/")        # a container that names its state folder still works
    assert "set HOME" in reader.read(TW_S3_STATE_DIR="~/x")
    assert path_problem("~/x") is None and "set HOME" in path_problem("~/x", own_home=True)


@pytest.mark.skipif(os.geteuid() == 0, reason="root opens every folder")
def test_a_state_folder_this_person_may_not_open_is_named(tmp_path):
    shut = tmp_path / "shut"
    shut.mkdir()
    shut.chmod(0)
    try:
        s = load_settings(environ={"TW_S3_STATE_DIR": str(shut / "state")})
    except SettingsError as e:
        assert "state_dir cannot be read" in str(e) and str(shut) in str(e)
    else:
        assert s.state_dir == str(shut / "state")      # Python 3.14 says such a file is not there
    finally:
        shut.chmod(0o700)


def test_every_path_setting_is_checked():
    assert set(PATH_KEYS) == {n for n in ALL if n.endswith(("_file", "_dir"))}
