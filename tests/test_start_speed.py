"""How fast tw-s3 starts.

Most of the time tw-s3 needs to start goes to loading its own modules: about 125 of them, a tenth of a second on the
reference machine and a second or more on a slow one. `tw-s3 --version` needs none of them and `tw-s3 --help` needs
only the command line's own words, so start.py answers both before the rest is loaded. These tests keep it so:

* what is loaded, by name: the same on any machine, so it runs everywhere. A new import at the top of start.py,
  cli_parser.py or the package fails here by name.
* the time, against Python's own start on the same machine in the same run (the reference machine's budget, as in
  speed.py: off where TW_S3_SPEED_BUDGETS=off).

Every tw-s3 here is a real process, started as the command starts. No AWS: the lists are the sample's or read nothing.
"""

from __future__ import annotations

import argparse
import json
import os
import pkgutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module

import pytest
import speed
import tidewater_s3
from tidewater_s3 import cli, cli_parser, start

BUCKET = "crm-prod-use1-k3x9"       # one of the sample's
# Runs tw-s3 as the installed command does, then says which modules were loaded (on the last line of standard error).
PROBE = """
import json, sys
from tidewater_s3.start import main
try:
    code = main()
except SystemExit as e:
    code = e.code
sys.stdout.flush()
sys.stderr.write("\\nLOADED " + json.dumps(sorted(sys.modules)))
sys.exit(code)
"""
START = "import sys; from tidewater_s3.start import main; sys.exit(main())"
# Never needed to print the version or the help: AWS's library, the network, other programs, and the standard
# library's slower parts.
HEAVY = {"boto3", "botocore", "s3transfer", "urllib3", "http", "ssl", "socket", "email", "subprocess", "concurrent",
         "logging", "inspect", "dataclasses"}
PACKAGE = "tidewater_s3"
PLAIN_TERM = f"{PACKAGE}.plain_term"     # how every command writes: any locale, a closed pipe, a full disk
HELP_NEEDS = {PACKAGE, f"{PACKAGE}.start", PLAIN_TERM, f"{PACKAGE}.cli_parser", f"{PACKAGE}.help_examples"}
KIT_FOR_HELP = {"tidewater_toolkit", "tidewater_toolkit.cli", "tidewater_toolkit.hide"}
# From Python 3.14 on, argparse itself loads these two to print any help, also one with no colour: argparse.py,
# HelpFormatter._set_color, "from _colorize import can_colorize, decolor, get_theme" (line 211 in 3.14.4);
# _colorize.py line 5, "from dataclasses import dataclass, field, Field"; dataclasses.py line 5, "import inspect".
# No import of ours: python_help_loads() asks a bare argparse on the same Python, so only what Python itself loads
# is let through, only for the help, and only from 3.14 on. Older versions are held to all of HEAVY, as before.
PYTHON_OWN = {"dataclasses", "inspect"}
BARE_HELP = """
import argparse, json, sys
argparse.ArgumentParser(prog="bare").format_help()
print(json.dumps(sorted(sys.modules)))
"""


def python_help_loads(env: dict[str, str]) -> set[str]:
    """The modules of PYTHON_OWN that this Python's argparse loads by itself to format a help; none before 3.14."""
    if sys.version_info < (3, 14):
        return set()
    done = subprocess.run([sys.executable, "-c", BARE_HELP], capture_output=True, text=True, env=env, cwd=env["HOME"],
                          stdin=subprocess.DEVNULL, timeout=120)
    assert done.returncode == 0, done.stderr
    return PYTHON_OWN & set(json.loads(done.stdout))


@pytest.fixture
def env(tmp_path):
    """A machine with no settings, no state and no AWS sign-in, 80 columns wide."""
    keep = {k: v for k, v in os.environ.items() if not k.startswith(("AWS_", "TW_S3_", "BUCKETS_"))}
    return {**keep, "HOME": str(tmp_path), "USERPROFILE": str(tmp_path), "COLUMNS": "80",
            "AWS_CONFIG_FILE": str(tmp_path / "none"), "AWS_SHARED_CREDENTIALS_FILE": str(tmp_path / "none"),
            "AWS_EC2_METADATA_DISABLED": "true"}


def loaded(argv: list[str], env: dict[str, str]) -> tuple[int, str, str, set[str]]:
    done = subprocess.run([sys.executable, "-c", PROBE, *argv], capture_output=True, text=True, env=env, cwd=env["HOME"],
                          stdin=subprocess.DEVNULL, timeout=120)
    err, _, names = done.stderr.rpartition("\nLOADED ")
    assert names, done.stderr
    return done.returncode, done.stdout, err, set(json.loads(names))


def tops(names: set[str]) -> set[str]:
    return {n.split(".")[0] for n in names}


def own(names: set[str]) -> set[str]:
    return {n for n in names if n.split(".")[0] == PACKAGE}


# ------------------------------------------------------------------ what is loaded

def test_version_loads_only_the_package_and_the_start(env):
    code, out, err, names = loaded(["--version"], env)
    assert (code, out, err) == (0, f"tw-s3 {tidewater_s3.__version__}\n", "")
    assert own(names) == {PACKAGE, f"{PACKAGE}.start", PLAIN_TERM}
    assert not tops(names) & (HEAVY | {"tidewater_toolkit", "argparse"}), sorted(tops(names) & (HEAVY | {"tidewater_toolkit", "argparse"}))


@pytest.mark.parametrize("argv", [["--help"], ["-h"], ["files", "--help"], ["tables", "new", "-h"], ["new", "--owner", "sales", "--help"]],
                         ids=" ".join)
def test_help_loads_only_the_command_line(argv, env, monkeypatch):
    code, out, err, names = loaded(argv, env)
    assert code == 0 and err == "" and out.startswith("usage: tw-s3")
    assert own(names) == HELP_NEEDS, sorted(own(names) - HELP_NEEDS)
    assert {n for n in names if n.split(".")[0] == "tidewater_toolkit"} <= KIT_FOR_HELP
    heavy = HEAVY - python_help_loads(env)
    assert not tops(names) & heavy, sorted(tops(names) & heavy)
    # and it is the help the whole tool gives: the same parser, asked here without the light start
    monkeypatch.setenv("COLUMNS", "80")
    parser = cli._parser()
    for word in argv:
        commands = next((a for a in parser._actions if isinstance(a, argparse._SubParsersAction)), None)
        if commands is None or word not in commands.choices:
            break       # tables new: new is a word of tables, whose help it is
        parser = commands.choices[word]
    assert out == parser.format_help()


def test_help_is_the_same_without_the_light_start(env):
    """python -m tidewater_s3.cli and the old name, buckets, go straight to cli.py; they print the same help."""
    light = subprocess.run([sys.executable, "-c", START, "grant", "--help"], capture_output=True, text=True, env=env, timeout=120)
    whole = subprocess.run([sys.executable, "-m", "tidewater_s3.cli", "grant", "--help"], capture_output=True, text=True, env=env,
                           timeout=120)
    assert light.returncode == whole.returncode == 0 and light.stderr == whole.stderr == ""
    assert light.stdout == whole.stdout.replace("usage: cli.py", "usage: tw-s3") and "read-write" in light.stdout


@pytest.mark.parametrize("argv,words", [
    (["nope", "--help"], "invalid choice: 'nope'"),
    (["--help", "--nope"], ""),                         # help is asked first: it is given, as before
    (["grant", BUCKET, "--nope", "--help"], ""),
])
def test_a_wrong_command_line_with_help_in_it_is_answered_as_before(argv, words, env):
    light = subprocess.run([sys.executable, "-c", START, *argv], capture_output=True, text=True, env=env, timeout=120)
    whole = subprocess.run([sys.executable, "-c", "import sys; from tidewater_s3.cli import main; sys.exit(main())", *argv],
                           capture_output=True, text=True, env=env, timeout=120)
    assert (light.returncode, light.stdout, light.stderr) == (whole.returncode, whole.stdout, whole.stderr)
    assert words in light.stderr and light.returncode == (2 if words else 0)


def test_a_wrong_command_line_with_json_and_help_is_one_json_document(env):
    done = subprocess.run([sys.executable, "-c", START, "--json", "nope", "--help"], capture_output=True, text=True, env=env, timeout=120)
    doc = json.loads(done.stdout)
    assert done.returncode == 2 and doc["status"] == "error" and doc["error"] == "usage"


def test_everything_else_goes_to_the_whole_tool(monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(cli, "main", lambda argv=None: seen.append(argv) or 7)
    for argv in (["sizes"], ["--version", "--json"], ["get", BUCKET, "--", "-h"], ["rm", BUCKET, "--", "--help"], []):
        assert start.main(argv) == 7
    assert seen == [["sizes"], ["--version", "--json"], ["get", BUCKET, "--", "-h"], ["rm", BUCKET, "--", "--help"], []]
    assert start.main(["--version"]) == 0 and capsys.readouterr().out == f"tw-s3 {tidewater_s3.__version__}\n"
    assert seen[5:] == []


@pytest.mark.parametrize("argv", [["sizes"], ["files", BUCKET, "--sample"], ["history"], ["tips"]], ids=" ".join)
def test_a_list_that_needs_no_aws_loads_none_of_awss_library(argv, env):
    """boto3 is the slowest thing tw-s3 loads (more than all of its own modules together) and is loaded only by a
    command that reaches AWS. botocore's list of errors alone is allowed: the stand-in AWS answers with them."""
    code, out, err, names = loaded(argv, env)
    assert code == 0, err
    assert not tops(names) & {"boto3", "s3transfer", "urllib3"}
    assert {n for n in names if n.startswith("botocore")} <= {"botocore", "botocore.exceptions"} | {
        n for n in names if n.startswith("botocore.vendored")}
    # Only serve needs the pages, and only install, doctor and uninstall the console's module: each slows every start.
    assert not names & {f"{PACKAGE}.web", "tidewater_toolkit.console"}
    if "--sample" in argv:
        assert "README.txt" in out


# ------------------------------------------------------------------ written as every command writes (plain_term.py)

ASCII = {"LANG": "C", "LC_ALL": "C", "PYTHONCOERCECLOCALE": "0", "PYTHONUTF8": "0", "COLUMNS": "80"}
WHOLE = "import sys; from tidewater_s3.cli import main; sys.exit(main())"
ANSWERED_HERE = [["--version"], ["--help"], ["files", "--help"]]


def test_the_failed_exit_code_is_the_tools():
    assert start.FAILED == cli.EXIT_FAILED


@pytest.mark.parametrize("argv", ANSWERED_HERE, ids=" ".join)
def test_a_terminal_that_is_not_utf8_gets_the_same_as_from_the_whole_tool(argv, env):
    plain = {**env, **ASCII}
    light = subprocess.run([sys.executable, "-c", START, *argv], capture_output=True, env=plain, timeout=120)
    whole = subprocess.run([sys.executable, "-c", WHOLE, *argv], capture_output=True, env=plain, timeout=120)
    assert (light.returncode, light.stdout, light.stderr) == (whole.returncode, whole.stdout, whole.stderr) and light.stdout
    assert light.returncode == 0 and light.stderr == b"" and light.stdout.isascii()


@pytest.mark.parametrize("argv", ANSWERED_HERE, ids=" ".join)
def test_a_reader_that_went_away_is_not_an_error(argv, env):
    r, w = os.pipe()
    os.close(r)
    try:
        done = subprocess.run([sys.executable, "-c", START, *argv], stdout=w, stderr=subprocess.PIPE, env=env, timeout=120)
    finally:
        os.close(w)
    assert (done.returncode, done.stderr) == (0, b"")


@pytest.mark.skipif(not os.path.exists("/dev/full"), reason="no /dev/full on this machine")
@pytest.mark.parametrize("argv", ANSWERED_HERE, ids=" ".join)
def test_a_full_disk_is_said_in_one_line(argv, env):
    with open("/dev/full", "wb") as full:
        done = subprocess.run([sys.executable, "-c", START, *argv], stdout=full, stderr=subprocess.PIPE, env=env, timeout=120)
    assert done.returncode == cli.EXIT_FAILED and done.stderr.count(b"\n") == 1
    assert done.stderr.startswith(b"Error (file): Could not write this command's output: no space")


# ------------------------------------------------------------------ the words the command line takes

@pytest.mark.parametrize("name", sorted(cli_parser.OWN))
def test_the_command_lines_words_are_their_modules_own(name):
    """cli_parser.py writes these out so that --help loads no other module; each must stay what its module says."""
    module, there = cli_parser.OWN[name]
    theirs = getattr(import_module(f"{PACKAGE}.{module}"), there)
    ours = getattr(cli_parser, name)
    assert ours == (tuple(theirs) if isinstance(theirs, (dict, list, tuple)) else theirs), f"{module}.{there} changed: change cli_parser.{name} too"


def test_every_written_out_word_is_in_the_list():
    """A constant added to cli_parser.py without a line in OWN would not be held to its module."""
    written = {n for n, v in vars(cli_parser).items() if n.isupper() and isinstance(v, (tuple, int)) and not isinstance(v, bool)}
    assert written - {"TABLE_COMMANDS"} == set(cli_parser.OWN) - {"SETTINGS_ENV"}


def test_a_storage_class_is_read_as_class_moves_reads_it():
    from tidewater_s3 import class_moves
    for word in ("glacier_ir", "glacier-ir", "Standard", "DEEP_ARCHIVE", "deep-archive", ""):
        assert cli_parser.storage_class(word) == class_moves.choice(word)


# ------------------------------------------------------------------ the package, loaded bit by bit

FRESH = """
import sys
import tidewater_s3
assert not [m for m in sys.modules if m.startswith("tidewater_s3.")], "the package loads its modules only when asked"
assert callable(tidewater_s3.check) and tidewater_s3.check.__module__ == "tidewater_s3.check"
import tidewater_s3.check                     # Python would put the module check.py in the function's place
from tidewater_s3.check import check as the_function
from tidewater_s3 import check
assert check is the_function is tidewater_s3.check
assert sys.modules["tidewater_s3.check"].check is check
from tidewater_s3 import build_plan, Settings, files
assert tidewater_s3.build_plan is build_plan is sys.modules["tidewater_s3.recipe"].build_plan
assert tidewater_s3.files is files is sys.modules["tidewater_s3.files"] and tidewater_s3.apply is sys.modules["tidewater_s3.apply"]
assert set(tidewater_s3.__all__) <= set(dir(tidewater_s3))
for name in tidewater_s3.__all__:
    assert getattr(tidewater_s3, name) is not None
for name in ("nope", "_nope", "__wrapped__"):
    assert not hasattr(tidewater_s3, name)
tidewater_s3.check = len
assert tidewater_s3.check is len
del tidewater_s3.check
assert tidewater_s3.check is the_function
print("as before")
"""


def test_the_package_gives_its_names_as_before_and_loads_them_when_asked(env):
    done = subprocess.run([sys.executable, "-c", FRESH], capture_output=True, text=True, env=env, timeout=120)
    assert done.stdout == "as before\n", done.stderr


def test_check_is_the_function_here_too(monkeypatch):
    assert tidewater_s3.check is sys.modules["tidewater_s3.check"].check
    monkeypatch.setattr(tidewater_s3, "check", len)
    assert tidewater_s3.check is len
    monkeypatch.undo()
    assert tidewater_s3.check is sys.modules["tidewater_s3.check"].check


def test_every_module_loads_on_its_own(env):
    """Before, the package loaded apply.py first, and with it half the tool, whatever was asked for; a module that
    only loaded after another had been would have gone unseen. Each is now loaded alone, in a new Python."""
    names = sorted(m.name for m in pkgutil.walk_packages(tidewater_s3.__path__, f"{PACKAGE}."))
    assert len(names) > 100

    def alone(name: str) -> tuple[str, str]:
        done = subprocess.run([sys.executable, "-c", f"import {name}"], capture_output=True, text=True, env=env, timeout=300)
        return name, done.stderr.strip().splitlines()[-1] if done.returncode else ""

    with ThreadPoolExecutor(max_workers=min(8, os.cpu_count() or 2)) as pool:
        failed = [(name, why) for name, why in pool.map(alone, names) if why]
    assert not failed, failed


# ------------------------------------------------------------------ the time

def took(code: str, argv: list[str], env: dict[str, str]) -> float:
    started = time.perf_counter()
    done = subprocess.run([sys.executable, "-c", code, *argv], capture_output=True, env=env, cwd=env["HOME"], stdin=subprocess.DEVNULL,
                          timeout=120)
    assert done.returncode == 0, done.stderr
    return time.perf_counter() - started


# What each may take, in starts of Python itself on the same machine (measured at the same moment), plus SLACK
# seconds. On the reference machine, where Python starts in 0.013 s: the version 1.2 starts (it was 9), the help 2.5
# (it was 9), a list 9 (as it was: a command that does something still loads the whole tool).
BUDGET = {"--version": 2.0, "--help": 4.0, "files --help": 4.0, "sizes": 14.0}
SLACK = 0.03
TRIES = 7


@pytest.mark.skipif(not speed.BUDGETS, reason="time budgets are off (TW_S3_SPEED_BUDGETS=off)")
def test_the_start_stays_inside_its_budget(env):
    best = {what: float("inf") for what in ("python", *BUDGET)}
    for _ in range(TRIES):      # turn about, so that a busy moment slows them all
        best["python"] = min(best["python"], took("pass", [], env))
        for what in BUDGET:
            best[what] = min(best[what], took(START, what.split(), env))
    for what, starts in BUDGET.items():
        assert best[what] <= starts * best["python"] + SLACK, (
            f"tw-s3 {what} took {best[what]:.3f} s; Python alone starts in {best['python']:.3f} s here, and the budget is "
            f"{starts:g} starts and {SLACK} s. Something new is loaded at the start: python -X importtime shows what")
