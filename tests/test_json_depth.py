"""One depth limit for JSON and TOML the tool is given, in the same words on every Python.
Python 3.14 reads 20,000 levels of JSON; older versions stop at about 1,000. Made-up
values; no AWS."""
from __future__ import annotations

import io
import json

import pytest
from tidewater_toolkit.serve import HttpError
from tidewater_toolkit.settings import kinds
from tidewater_toolkit.strict_json import too_deep

from tidewater_s3 import image
from tidewater_s3.depth import MAX_DEPTH, doc_too_deep
from tidewater_s3.settings import Settings, SettingsError, console_path, env_keys, load_settings
from tidewater_s3.web import body_json

TABLES = sorted(name for name, kind in kinds(Settings).items() if kind == "table")


def nested(n: int) -> str:
    """A JSON object n levels deep, itself included."""
    return '{"a": ' + "[" * (n - 1) + "]" * (n - 1) + "}" if n > 1 else "{}"


# Past the limit but far within what every Python reads; past what the older ones read; the same cut short.
DEEP = {"just past": nested(MAX_DEPTH + 1), "900": nested(900), "5000": nested(5000), "100000": nested(100_000),
        "cut short": "[" * 100_000, "cut short objects": '{"a":' * (MAX_DEPTH + 1)}


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    import os
    for var in [v for v in os.environ if v.startswith(("TW_S3_", "BUCKETS_"))]:
        monkeypatch.delenv(var)


def test_the_text_and_the_document_are_counted_alike():
    for n in (1, 2, MAX_DEPTH - 1, MAX_DEPTH, MAX_DEPTH + 1, 300):
        assert too_deep(nested(n)) is doc_too_deep(json.loads(nested(n))) is (n > MAX_DEPTH), n
    side_by_side = "[" + ", ".join(["[{}]"] * 1000) + "]"
    assert not too_deep(side_by_side) and not doc_too_deep(json.loads(side_by_side))
    assert not too_deep("") and not too_deep("7") and not doc_too_deep(7)


@pytest.mark.parametrize("text", ["[" * 500, '"' + "[" * 500, chr(92) + '"' + "{" * 500, chr(92), "a\n" + "[" * 500])
def test_brackets_inside_a_text_are_no_depth(text):
    assert not too_deep(json.dumps({"k": text, text: [text]}))
    assert too_deep(json.dumps({"k": text}) + "[" * (MAX_DEPTH + 1))      # and the count goes on after it


def test_a_long_text_without_its_end_is_looked_at_once():
    assert not too_deep('"' + (chr(92) + "a") * 500_000)
    assert not too_deep('"' + "[" * 1_000_000 + chr(92))


@pytest.mark.parametrize("deep", DEEP.values(), ids=DEEP)
def test_every_table_variable_is_refused_past_the_limit(tmp_path, deep):
    assert "kms_keys" in TABLES and "size_limits" in TABLES
    for name in TABLES:
        env = {"TW_S3_STATE_DIR": str(tmp_path), "TW_S3_" + name.upper(): deep}
        words = f'TW_S3_{name.upper()} must be a JSON object, like {{"name": "value"}} (it is nested too deeply)'
        for read in (lambda: load_settings(environ=env), lambda: env_keys(env)):
            with pytest.raises(SettingsError) as e:
                read()
            assert str(e.value) == words


def test_a_variable_at_the_limit_goes_on_to_the_settings_own_checks():
    assert env_keys({"TW_S3_KMS_KEYS": nested(MAX_DEPTH)}) == {"kms_keys"}
    assert env_keys({"TW_S3_MENU_LABEL": "[" * 5000}) == {"menu_label"}        # not JSON: no depth to count


@pytest.mark.parametrize("toml", [
    "kms_keys = {a = " + "[" * (MAX_DEPTH - 1) + "]" * (MAX_DEPTH - 1) + "}\n",       # the file itself is one level
    "regions = " + "[" * 5000 + "]" * 5000 + "\n",
    "kms_keys" + ".a" * MAX_DEPTH + " = 1\n",
    "kms_keys" + ".a" * 3000 + " = 1\n",                                             # 3.14 reads this one
], ids=["just-past", "lists", "dotted-key", "long-dotted-key"])
def test_the_settings_files_have_the_same_limit(tmp_path, toml):
    env = {"TW_S3_STATE_DIR": str(tmp_path)}
    p = tmp_path / "settings.toml"
    p.write_text(toml)
    words = "settings file is not valid TOML: lists or tables nested too deeply: "
    with pytest.raises(SettingsError) as e:
        load_settings(p, environ=env)
    assert str(e.value) == f"{words}{p}"
    saved = console_path(str(tmp_path))
    saved.write_text(toml)
    with pytest.raises(SettingsError) as e:
        load_settings(environ=env)
    assert f"{words}{saved}" in str(e.value)


@pytest.mark.parametrize("deep", DEEP.values(), ids=DEEP)
def test_a_request_body_is_refused_in_the_same_words_also_when_cut_short(deep):
    with pytest.raises(HttpError) as e:
        body_json(deep.encode())
    assert e.value.status == 400
    assert str(e.value) == "the body is not JSON this service reads (it is nested too deeply); send a flatter JSON object"


@pytest.mark.parametrize("deep", DEEP.values(), ids=DEEP)
def test_the_container_setup_input_is_refused_in_one_line(tmp_path, deep):
    out = io.StringIO()
    code = image.main(["setup", "plan"], stdin=io.StringIO(deep), stdout=out, data=tmp_path,
                      access_for=lambda cloud: pytest.fail("no access without a valid input"))
    assert code == 1 and json.loads(out.getvalue()) == {"message": "setup needs one JSON object on standard input"}
