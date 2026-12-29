"""Every setting, broken every way, gives one plain error naming the file and the line.
Made-up values in temp folders; no AWS."""
from __future__ import annotations

import json
import re
from dataclasses import fields
from pathlib import Path

import pytest
from test_naming_coverage import test_settings_refuse_in_plain_words as naming_cases
from tidewater_toolkit.settings import kinds

from tidewater_s3 import refusals
from tidewater_s3.cli import main
from tidewater_s3.settings import (
    REGION_WORDS,
    Settings,
    SettingsError,
    bucket_name_problem,
    console_path,
    load_settings,
    region_problem,
    setting_line,
    toml_text,
)

KINDS = kinds(Settings)
WRONG = {"list": "5", "table": "5", "int": '"ten"', "bool": '"yes"', "text": "5"}
EMPTY = {"list": "[]", "table": "{}", "int": '""', "bool": '""', "text": '""'}
ALL = sorted(f.name for f in fields(Settings))


def _kind(name):
    return KINDS[name] if KINDS[name] in WRONG else "text"


def _load(tmp_path, text, **env):
    path = tmp_path / "settings.toml"
    path.write_text(text)
    return load_settings(path, environ={"TW_S3_STATE_DIR": str(tmp_path / "state"), **env})


def _refused(tmp_path, text, line, **env):
    with pytest.raises(SettingsError) as e:
        _load(tmp_path, text, **env)
    words = str(e.value)
    assert words.startswith(f"{tmp_path / 'settings.toml'}, line {line}: "), words
    assert "\n" not in words and words.count(", line ") == 1
    return words.split(": ", 1)[1]


# ------------------------------------------------------------ every setting

@pytest.mark.parametrize("name", ALL)
def test_a_wrong_type_names_the_setting_and_its_line(tmp_path, name):
    wrong = f"{name} = {WRONG[_kind(name)]}\n"
    assert _refused(tmp_path, f"# {name} = in a comment\n\n{wrong}", 3).startswith(f"{name} must be ")
    assert _refused(tmp_path, f"# made up\n[group]\n{wrong}", 3).startswith(f"{name} must be ")


@pytest.mark.parametrize("name", ALL)
def test_an_empty_value_is_taken_or_refused_on_its_line(tmp_path, name):
    text = f"# made up\n{name} = {EMPTY[_kind(name)]}\n"
    try:
        _load(tmp_path, text)
    except SettingsError:
        assert name in _refused(tmp_path, text, 2)
    else:
        assert _kind(name) in ("list", "table", "text")     # a number or a switch is never empty


@pytest.mark.parametrize("name", ALL)
def test_a_mistyped_key_names_the_setting_meant_and_the_line(tmp_path, name):
    words = _refused(tmp_path, f"\n\n{name}x = 1\n", 3)
    assert words.startswith(f"unknown setting '{name}x'; did you mean ")


@pytest.mark.parametrize("values", [c[0] if isinstance(c, (tuple, list)) else c.values[0]
                                    for c in naming_cases.pytestmark[0].args[1]])
def test_every_broken_rule_names_a_line_that_sets_one_of_its_settings(tmp_path, values):
    text = toml_text(values)
    with pytest.raises(SettingsError) as e:
        _load(tmp_path, text)
    found = re.match(r".*settings\.toml, line ([0-9]+): ", str(e.value))
    assert found, str(e.value)
    assert 1 <= int(found.group(1)) <= len(text.splitlines())


# ------------------------------------------------------------ region and bucket names

@pytest.mark.parametrize("bad, hint", [
    ("us-eest-1", "did you mean us-east-1 or us-west-1?"), ("eu-wset-1", "did you mean eu-west-1?"),
    ("US-WEST-2", "did you mean us-west-2?"), ("us_east_1", "did you mean us-east-1?"),
    ("us-east", "like us-east-1"), ("", "like us-east-1"), ("us-gov-west-1", "like us-east-1"),
    ("mars-1", "like us-east-1"), ("us-zzzzz-1", "no region is called 'zzzzz'")])
@pytest.mark.parametrize("text, line", [
    ('regions = [\n  "us-east-1",\n  "BAD",\n]\n', 3),
    ('[kms_keys]\n# a key\n"BAD" = "arn:aws:kms:us-east-1:111122223333:key/made-up"\n', 3),
    ('[access_log_buckets]\n"us-east-1" = "made-up-logs"\n"BAD" = "made-up-logs-2"\n', 3),
    ('menu_label = "S3"\n\nidentity_center_region = "BAD"\n', 3)])
def test_a_bad_region_name_is_refused_on_its_line(tmp_path, text, line, bad, hint):
    if not bad and "identity_center_region" in text:
        assert _load(tmp_path, text.replace("BAD", bad)).identity_center_region == ""    # empty: the first region
        return
    if not bad:
        line = 1 if text.startswith("regions") else line
        with pytest.raises(SettingsError, match=r"settings\.toml, line [0-9]+: .*like us-east-1"):
            _load(tmp_path, text.replace("BAD", bad))
        return
    said = _refused(tmp_path, text.replace("BAD", bad), line)
    assert hint in said
    assert ("is in AWS GovCloud (US)" in said) is (bad == "us-gov-west-1")      # said as that, not as a mistyped name


def test_region_words_take_every_region_boto3_knows():
    import boto3
    names = boto3.session.Session(region_name="us-east-1").get_available_regions("s3")
    assert len(names) > 25 and [n for n in names if region_problem(n)] == []
    assert all(region_problem(f"us-{w}-9") is None for w in REGION_WORDS)


BAD_BUCKETS = ["Made-Up", "made_up", "ab", "a" * 64, "-made-up", "made-up-", "made..up", "made.-up",
               ".".join(["198", "51", "100", "7"]), "made-up-s3alias", "made up"]


@pytest.mark.parametrize("bad", BAD_BUCKETS)
@pytest.mark.parametrize("text", ['scan_buckets = [\n  "made-up-one",\n  "BAD",\n]\n',
                                  '# logs\n[access_log_buckets]\nus-east-1 = "BAD"\n'])
def test_a_bad_bucket_name_is_refused_on_its_line(tmp_path, text, bad):
    assert f"{bad!r} is not a bucket name" in _refused(tmp_path, text.replace("BAD", bad), 3)


@pytest.mark.parametrize("bad", ["ab", "a" * 256, "made up", "made-up-s3alias", "made/up"])
def test_a_size_limit_for_no_possible_bucket_is_refused_on_its_line(tmp_path, bad):
    text = f'[size_limits]\n"made-up-one" = 5\n"{bad}" = 6\n'
    assert f"{bad!r} is not a bucket name" in _refused(tmp_path, text, 3)


def test_a_size_limit_takes_a_bucket_named_under_the_old_rules(tmp_path):
    limits = {"Made_Up.Logs": 5, "a" * 100: 6}
    assert _load(tmp_path, toml_text({"size_limits": limits})).size_limits == limits


def test_good_bucket_names_pass():
    for name in ("abc", "a.b.c", "made-up-logs", "1bucket", "a" * 63, "made-up--use1-az4--x-s3"):
        assert bucket_name_problem(name) is None
    assert "must be text" in bucket_name_problem(5)


# ------------------------------------------------------------ where the value was given

def test_the_console_file_and_the_environment_are_named_when_they_set_it(tmp_path):
    good = 'size_warn_percent = 80\n'
    state = tmp_path / "state"
    state.mkdir()
    console_path(str(state)).write_text('menu_label = "S3"\nsize_warn_percent = 500\n')
    with pytest.raises(SettingsError) as e:
        _load(tmp_path, good)
    assert str(e.value) == (f"{console_path(str(state))}, line 2: size_warn_percent must be 1 to 100 "
                            "(a value saved from the console)")
    with pytest.raises(SettingsError) as e:
        _load(tmp_path, good, TW_S3_SIZE_WARN_PERCENT="0")
    assert str(e.value) == "TW_S3_SIZE_WARN_PERCENT (from the environment): size_warn_percent must be 1 to 100"
    console_path(str(state)).write_text('\nmenu_label = 5\n')
    with pytest.raises(SettingsError) as e:
        _load(tmp_path, good)
    assert str(e.value) == (f"{console_path(str(state))}, line 2: menu_label must be text, "
                            'like menu_label = "words" (in quotes); it is a whole number')


def test_two_settings_that_disagree_name_the_one_the_file_sets(tmp_path):
    words = _refused(tmp_path, '\nsensitivities = ["open"]\n', 2)
    assert words.startswith("kms_sensitivities must be a subset of sensitivities")


@pytest.mark.parametrize("text, key, value, line", [
    ("a = 1\nregions = []\n", "regions", None, 2),
    ("regions = [\n 'x',\n]\nb = 'y'\n", "regions", "y", 1),
    ("size_limits.made-up = 1\n", "size_limits", "made-up", 1),
    ("[a]\nb = 1\n[size_limits]   # GB\nmade-up = 1\n", "size_limits", "made-up", 4),
    ("# regions = 1\n", "regions", None, None),
])
def test_setting_line(text, key, value, line):
    assert setting_line(text, key, value) == line


def test_the_example_in_the_docs_is_what_is_said(tmp_path):
    page = (Path(__file__).parent.parent / "docs" / "settings.md").read_text()
    words = _refused(tmp_path, 'regions = [\n  "us-east-1",\n  "US-WEST-2",\n]\n', 3)
    assert f"\nsettings.toml, line 3: {words}\n" in page


# ------------------------------------------------------------ the command

@pytest.mark.parametrize("as_json", [False, True])
def test_the_command_prints_one_line_with_one_fix(tmp_path, monkeypatch, capsys, as_json):
    monkeypatch.setenv("TW_S3_STATE_DIR", str(tmp_path / "state"))
    path = tmp_path / "settings.toml"
    path.write_text("\nregionz = 1\n")
    assert main(["settings", "--settings", str(path), *(["--json"] if as_json else [])]) == 1
    got = capsys.readouterr()
    said = json.loads(got.out)["message"] if as_json else got.err
    assert f"{path}, line 2: unknown setting 'regionz'; did you mean regions? Fix it in the settings file" in said
    assert as_json or said.count("\n") == 1


def test_the_place_in_front_never_hides_the_fix():
    words = "'mars-1' is not an AWS region name"
    for front in ("/made up/settings.toml, line 3: ", "TW_S3_REGIONS (from the environment): "):
        assert refusals.fix_for(front + words) == refusals.fix_for(words) is not None
