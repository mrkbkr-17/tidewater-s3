"""docs/settings.md matches the Settings code: every key once, its default, its console mark, a valid example.

Offline: reads the page and the Settings dataclass only, no AWS.
"""

import dataclasses
import re
import tomllib
from pathlib import Path

import pytest

from tidewater_s3.settings import CONSOLE_KEYS, Settings, from_dict

PAGE = (Path(__file__).resolve().parents[1] / "docs" / "settings.md").read_text()
ENTRY = re.compile(
    r"^### `(?P<key>[a-z_]+)`\n\n"
    r"Default: `(?P<default>[^\n]+)` · Settings > S3: (?P<console>yes|no)\n\n"
    r"(?P<text>.+?)\n\n"
    r"Example: `(?P<example>[^\n]+)`$",
    re.M | re.S,
)
ENTRIES = {m["key"]: m for m in ENTRY.finditer(PAGE)}
FIELDS = [f.name for f in dataclasses.fields(Settings)]


def test_every_key_listed_once():
    headings = re.findall(r"^### `([a-z_]+)`", PAGE, re.M)
    assert len(headings) == len(set(headings)), "a key is listed twice"
    assert len(ENTRIES) == len(headings), "an entry is missing its Default, mark, text or Example line"
    assert sorted(headings) == sorted(FIELDS)


@pytest.mark.parametrize("key", FIELDS)
def test_default_matches_code(key):
    documented = tomllib.loads(f"v = {ENTRIES[key]['default']}")["v"]
    assert documented == Settings().to_dict()[key]


@pytest.mark.parametrize("key", FIELDS)
def test_console_mark_matches_code(key):
    # These left the page for the one list of tags (Settings, Tags); a value saved there before still counts.
    left = {"environments", "sensitivities", "kms_sensitivities", "default_sensitivity", "extra_tags", "required_tags", "tag_suggestions"}
    assert (ENTRIES[key]["console"] == "yes") == (key in CONSOLE_KEYS - left)


@pytest.mark.parametrize("key", FIELDS)
def test_example_is_valid_and_not_the_default(key):
    example = tomllib.loads(ENTRIES[key]["example"])
    assert list(example) == [key]
    assert example[key] != Settings().to_dict()[key]
    changed = from_dict(example)  # runs the tool's own checks
    assert changed.to_dict()[key] == example[key]


def test_readme_points_here():
    readme = (Path(__file__).resolve().parents[1] / "README.md").read_text()
    assert "(docs/settings.md)" in readme.split("## Settings (TOML")[1].split("```toml")[0]
