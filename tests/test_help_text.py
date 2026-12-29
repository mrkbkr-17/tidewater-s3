"""Every tw-s3 command's --help, read as a person would: a plain first line, every argument and flag described, and
examples that run. The commands are walked from the parser, so a new one is held to the same rules. The examples
are taken from the printed help and run as written in sample mode: no AWS, no network."""

from __future__ import annotations

import argparse
import contextlib
import io
import re
import shlex
import shutil

import pytest
import tidewater_s3.cli as cli
from test_examples_run import NEW, cut_short, guide_sample, offline, run  # noqa: F401 (two are fixtures)
from tidewater_s3 import help_examples as EX

B = "crm-prod-use1-k3x9"
E = "campaigns-qa-use1-m4q1"
ROLE = "arn:aws:iam::111122223333:role/reports"
MADE = "crm-dev-use1-a7f3"
# Accepted but left out of the help on purpose (argparse.SUPPRESS in cli.py); any other hidden flag fails.
HIDDEN = {("limit", "--confirm"), ("inventory", "--confirm")}
# What must be there before a command's examples make sense (an apply needs a plan).
BEFORE = {
    "apply": [f"{NEW} --code a7f3 --plan-file plan.json"],
    "undo": [f"limit {B} 700 --apply"],
    "revoke": [f"grant {B} {ROLE} read --apply"],
    "delete": [f"{NEW} --code a7f3 --apply"],
}
TYPED = {"delete": MADE, "rm": "README.txt"}


def walk(parser: argparse.ArgumentParser, path: tuple[str, ...] = ()):
    """(words after tw-s3, parser) for tw-s3 and every command under it, however deep."""
    yield path, parser
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, child in action.choices.items():
                yield from walk(child, (*path, name))


PARSERS = {" ".join(path): parser for path, parser in walk(cli._parser())}
COMMANDS = sorted(name for name in PARSERS if name)


def help_text(name: str, monkeypatch) -> str:
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.setenv("NO_COLOR", "1")
    out = io.StringIO()
    with contextlib.redirect_stdout(out), pytest.raises(SystemExit) as ended:
        cli.main([*name.split(), "--help"])
    assert ended.value.code == 0
    return out.getvalue()


def shown_examples(text: str) -> list[str]:
    """The commands under "examples:", as a shell would join them."""
    body = text.split("\nexamples:\n")[1].replace("\\\n", " ")
    return [line.strip() for line in body.splitlines() if line.startswith("  tw-s3 ")]


def test_the_walk_finds_every_command():
    assert len(COMMANDS) >= 47 and {"new", "check", "undo", "restore"} <= set(COMMANDS)
    assert set(EX.EXAMPLES) == set(PARSERS)


@pytest.mark.parametrize("name", COMMANDS)
def test_first_line_is_plain(name):
    line = PARSERS[name].description
    assert line[0].isupper() and line.endswith(".") and ". " not in line, line
    assert 15 <= len(line) <= 110, line
    # It starts with what the command does, and leaves out code words.
    assert line.split()[0].lower().rstrip(",") in VERBS, f"{name}: starts with {line.split()[0]!r}; say what it does first"
    assert not re.search(r"[_{}`/]|boto3|recipe|presigned|infrastructure|lifecycle", line), line


VERBS = {"add", "allow", "bring", "change", "copy", "delete", "download", "find", "have", "let", "list", "make", "move",
         "plan", "plug", "print", "run", "scan", "send", "set", "show", "stop", "take", "turn", "upload", "write"}


@pytest.mark.parametrize("name", sorted(PARSERS))
def test_every_argument_is_described(name):
    gaps = []
    for action in PARSERS[name]._actions:
        if isinstance(action, argparse._SubParsersAction):
            assert all(choice.help for choice in action._choices_actions)
            continue
        label = action.option_strings[-1] if action.option_strings else action.dest
        words = action.help or ""
        if words == argparse.SUPPRESS:
            if (name, label) not in HIDDEN:
                gaps.append(f"{label}: hidden")
        elif len(words.split()) < 2 or re.match(r"default\b", words):
            gaps.append(f"{label}: {words!r}")   # nothing, one word, or only its default
    assert not gaps, f"tw-s3 {name}: " + "; ".join(gaps)


@pytest.mark.parametrize("name", sorted(PARSERS))
def test_help_shows_its_examples(name, monkeypatch):
    text = help_text(name, monkeypatch)
    assert all(len(line) <= 80 for line in text.splitlines()), text
    shown = shown_examples(text)
    assert [shlex.split(line)[1:] for line in shown] == [shlex.split(command) for command, _ in EX.EXAMPLES[name]]
    if name:
        assert any(shlex.split(line)[1] == name for line in shown)
    for _, words in EX.EXAMPLES[name]:
        assert f"\n      {words}\n" in text


@pytest.mark.parametrize("name", sorted(PARSERS))
def test_examples_run(name, offline, guide_sample, monkeypatch, capsys):  # noqa: F811
    examples = shown_examples(help_text(name, monkeypatch))
    (offline / "july.csv").write_text("day,total\n1,2\n")
    for command in BEFORE.get(name, []):
        code, said = run(shlex.split(command), guide_sample.aws)
        assert code == 0, said
    if name == "undo":   # the real file's name holds the time; the example's name stands for it
        newest = max((offline / "state" / "undo").glob("*.json"))
        shutil.copy(newest, offline / shlex.split(examples[0])[2])
    for line in examples:
        argv = shlex.split(line)[1:]
        if argv[-1] != "--help" and argv[0] in cli.FILE_COMMANDS and "--sample" not in argv:
            argv.append("--sample")   # made-up files stand for the person's own sign-in
        if argv[0] == "apply" and "--resume" in argv:
            cut_short(offline)
        code, said = run(argv, guide_sample.aws, "" if "--confirm" in argv else TYPED.get(argv[0], ""))
        said += capsys.readouterr().out
        assert code in ({0, 3} if argv[0] == "check" else {0}) and "Traceback" not in said, f"{line}\n{said}"
        if argv[0] == "delete":   # made again for the next example
            assert run(shlex.split(BEFORE["delete"][0]), guide_sample.aws)[0] == 0


def test_a_command_with_no_examples_is_refused():
    with pytest.raises(KeyError):
        EX.epilog("no-such-command")
