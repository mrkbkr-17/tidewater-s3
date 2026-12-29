"""Compare the public help and README without dispatching any AWS operation."""

import re
import tomllib
from pathlib import Path

import pytest

from tidewater_s3.cli import main
from tidewater_s3.console_settings import sections
from tidewater_s3.settings import Settings, from_dict

README = (Path(__file__).resolve().parents[1] / "README.md").read_text()
COMMANDS = README.split("## Commands\n")[1].split("\n## ")[0]


@pytest.fixture
def command_help(capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "100")
    monkeypatch.setenv("NO_COLOR", "1")

    def help_text(*args):
        with pytest.raises(SystemExit) as exit_info:
            main([*args, "--help"])
        assert exit_info.value.code == 0
        return capsys.readouterr().out

    # Discover commands from the top-level usage, including newly added ones.
    top = help_text()
    assert top.splitlines()[0] == "usage: tw-s3 [-h] [--version] COMMAND ..."
    names = set(re.findall(r"^    (\S+)\s{2,}\S", top.split("COMMAND\n", 1)[1], re.M))
    return {name: help_text(name) for name in sorted(names)}


def test_command_help(command_help):
    names = command_help.keys()
    examples = COMMANDS.split("```")[1]
    assert set(re.findall(r"^tw-s3 (\S+)", examples, re.M)) == names
    syntax = COMMANDS.split("```text\n")[1].split("```")[0]
    lines = re.split(r"\n(?=tw-s3 )", syntax.strip())
    documented = {line.split()[1]: " ".join(line.split()) for line in lines}
    assert documented.keys() == names
    for name in sorted(names):
        usage = " ".join(command_help[name].split("\n\n")[0].split()[1:])
        shared = " [-h] [--json] [--settings FILE] [--profile NAME] [--details]"
        assert shared in usage
        assert documented[name] == usage.replace(shared, "")


def test_readme_settings():
    block = README.split("## Settings (TOML")[1].split("```toml")[1].split("```")[0]
    defaults = tomllib.loads(block)
    assert defaults == Settings().to_dict()
    assert from_dict(defaults) == Settings()

    cards = README.split("## Settings in the console")[1].split("cards (")[1].split("),")[0]
    assert " ".join(cards.split()).split(", ") == [card.label for card in sections(Settings())]


def test_feature_table_matches_command_help(command_help):
    table = README.split("## Every feature at a glance\n")[1].split("\n## ")[0]
    seen = set()
    for row in table.splitlines():
        if not row.startswith("| "):
            continue
        cell = row.split("|")[2].strip()
        if not cell.startswith("`"):
            continue
        name = None
        for snippet in re.findall(r"`([^`]+)`", cell):
            words = snippet.removeprefix("tw-s3 ").split()
            if not words[0].startswith("--"):
                name = words.pop(0)
            assert name in command_help, row
            seen.add(name)
            for word in words:
                if word.startswith("--"):
                    assert word in re.findall(r"--[a-z-]+", command_help[name]), row
    assert seen == command_help.keys()


def test_history_example_lists_all_help_choices(command_help):
    section = README.split("## History by month\n")[1].split("\n## ")[0]
    help_text = command_help["history"]
    for flag in ("--metric", "--range"):
        choices = re.search(rf"{flag} \{{([^}}]+)\}}", help_text)[1]
        assert f"[{flag} {choices.replace(',', '|')}]" in section
