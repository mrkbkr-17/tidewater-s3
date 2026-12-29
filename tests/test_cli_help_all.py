"""Every tw-s3 command answers --help (and -h) with a plain usage line and exits 0, run as the installed
commands in their own process: tw-s3 and each of its subcommands, the old name buckets, and the image's
tw-s3-image. A guard loaded at start-up (sitecustomize) refuses and records any network use, any
subprocess and any file opened for writing, so help is proven to make no AWS call and change nothing.
HOME, the AWS settings and the image's data folder point into an empty temporary folder."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import tidewater_s3.cli as cli

BIN = Path(sys.executable).parent
GUARD = '''
import os, sys

_log = os.environ["TW_HELP_GUARD_LOG"]
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC


def _record(what):
    fd = os.open(_log, os.O_WRONLY | os.O_APPEND)  # the log itself is left out by the hook
    os.write(fd, (what + "\\n").encode())
    os.close(fd)


def _hook(event, args):
    if event in ("socket.connect", "socket.getaddrinfo", "socket.gethostbyname", "socket.sendto",
                 "subprocess.Popen", "os.system", "os.exec", "os.posix_spawn", "os.fork"):
        _record(f"{event} {args[:2]!r}")
        raise RuntimeError(f"help reached for {event}")
    if event == "open" and args[0] != _log:
        mode, flags = args[1], args[2]
        if (mode and any(c in str(mode) for c in "wax+")) or (mode is None and flags & _WRITE_FLAGS):
            _record(f"write {args[0]!r}")
            raise RuntimeError("help opened a file for writing")
    if event in ("os.mkdir", "os.remove", "os.rename", "os.rmdir", "shutil.rmtree", "os.chmod", "os.chown"):
        _record(f"{event} {args[:1]!r}")
        raise RuntimeError(f"help reached for {event}")


open(_log, "a").close()
sys.addaudithook(_hook)
'''


def subcommands() -> list[str]:
    action = next(a for a in cli._parser()._actions if a.dest == "command")
    return sorted(action.choices)


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    root = tmp_path_factory.mktemp("help")
    guard = root / "guard"
    guard.mkdir()
    (guard / "sitecustomize.py").write_text(GUARD)
    home = root / "home"
    home.mkdir()
    keep = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "LC_ALL", "SYSTEMROOT")}
    env = {**keep,
           "PYTHONPATH": str(guard), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1",
           "HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config"), "XDG_STATE_HOME": str(home / ".state"),
           "XDG_CACHE_HOME": str(home / ".cache"), "TMPDIR": str(home / "tmp"),
           "AWS_CONFIG_FILE": str(home / "no-aws-config"), "AWS_SHARED_CREDENTIALS_FILE": str(home / "no-aws-creds"),
           "AWS_EC2_METADATA_DISABLED": "true", "AWS_PROFILE": "help-test-none",
           "TW_S3_DATA": str(home / "data"), "COLUMNS": "80", "NO_COLOR": "1"}
    return root, home, env


def run(world, program: str, *args: str) -> tuple[subprocess.CompletedProcess, list[str]]:
    root, home, env = world
    log = root / f"guard-{program}-{'-'.join(args) or 'none'}.log"
    exe = BIN / program
    assert exe.exists(), f"{program} is not installed beside {sys.executable}"
    done = subprocess.run([str(exe), *args], env={**env, "TW_HELP_GUARD_LOG": str(log)},
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
    seen = log.read_text().splitlines() if log.exists() else ["the guard did not load"]
    assert not any(home.iterdir()), f"help left files in HOME: {sorted(p.name for p in home.iterdir())}"
    return done, seen


def assert_plain_help(done, seen, usage_start: str, stderr: str = ""):
    assert seen == [], seen
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stderr == stderr
    lines = done.stdout.splitlines()
    assert lines and lines[0].startswith(usage_start), lines[:1]
    assert "Traceback" not in done.stdout and "None" not in done.stdout.split("\n\n")[0]
    # The usage line wraps at 80 columns at most, and has no list of every command in braces.
    usage = done.stdout.split("\n\n")[0]
    assert all(len(line) <= 80 for line in usage.splitlines()), usage
    assert not re.search(r"\{[^}]*(,[^}]*){6,}\}", usage), usage
    return done.stdout


# ------------------------------------------------------------ the guard itself

def test_the_guard_catches_network_writes_and_subprocesses(world):
    root, home, env = world
    for i, code in enumerate([
        "import socket; socket.getaddrinfo('localhost', 443)",
        "import socket; socket.create_connection(('127.0.0.1', 9))",
        "open('x', 'w')",
        "import subprocess; subprocess.run(['true'])",
        "import boto3; boto3.client('sts', region_name='us-east-1').get_caller_identity()",
    ]):
        log = root / f"self-test-{i}.log"
        # Made-up keys, so boto3 gets as far as the network (where the guard stops it).
        fake = {"AWS_ACCESS_KEY_ID": "made-up", "AWS_SECRET_ACCESS_KEY": "made-up"}
        base = {k: v for k, v in env.items() if k != "AWS_PROFILE"}
        done = subprocess.run([sys.executable, "-c", code], env={**base, **fake, "TW_HELP_GUARD_LOG": str(log)},
                              cwd=root, capture_output=True, text=True, timeout=60)
        assert done.returncode != 0, code
        assert log.read_text().strip(), code
    assert not (root / "x").exists() and not any(home.iterdir())


# ------------------------------------------------------------ tw-s3

@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_top_level_help(world, flag):
    done, seen = run(world, "tw-s3", flag)
    out = assert_plain_help(done, seen, "usage: tw-s3 ")
    assert out.splitlines()[0] == "usage: tw-s3 [-h] [--version] COMMAND ..."
    listed = re.findall(r"^    (\S+)\s{2,}\S", out.split("COMMAND\n", 1)[1], re.M)
    assert sorted(listed) == subcommands()


def test_no_command_is_a_usage_error_not_a_crash(world):
    done, seen = run(world, "tw-s3")
    assert seen == [] and done.returncode == 2 and done.stdout == ""
    assert done.stderr.startswith("usage: tw-s3 [-h] [--version] COMMAND ...")
    assert "Traceback" not in done.stderr


@pytest.mark.parametrize("flag", ["--help", "-h"])
@pytest.mark.parametrize("command", subcommands())
def test_every_subcommand_help(world, command, flag):
    done, seen = run(world, "tw-s3", command, flag)
    out = assert_plain_help(done, seen, f"usage: tw-s3 {command} [-h] [--json] [--settings FILE] [--profile NAME]")
    # Under the usage line, one sentence says what the command does (the words of the commands list).
    description = out.split("\n\n")[1]
    assert description[0].isupper() and description.rstrip().endswith("."), description
    assert "--json" in out and "--settings" in out and "--profile" in out


def test_every_subcommand_says_what_it_does_in_the_list_words():
    parser = cli._parser()
    action = next(a for a in parser._actions if a.dest == "command")
    for choice in action._choices_actions:
        words = choice.help
        assert action.choices[choice.dest].description == words[0].upper() + words[1:] + "."


@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_version_and_help_together(world, flag):
    done, seen = run(world, "tw-s3", flag, "--version")
    assert_plain_help(done, seen, "usage: tw-s3 [-h] [--version] COMMAND ...")


# ------------------------------------------------------------ the image's entry point

@pytest.mark.parametrize("flag", ["--help", "-h", "help"])
def test_image_help(world, flag):
    done, seen = run(world, "tw-s3-image", flag)
    out = assert_plain_help(done, seen, "usage: tw-s3-image ")
    assert out.splitlines()[0] == "usage: tw-s3-image {setup plan | setup apply | serve | --version}"
    for word in ("setup plan", "setup apply", "serve", "--version"):
        assert f"  {word} " in out


def test_image_version_still_answers(world):
    done, seen = run(world, "tw-s3-image", "--version")
    assert seen == [] and done.returncode == 0 and done.stdout.startswith("tw-s3 ")
    assert "install contract" in done.stdout


@pytest.mark.parametrize("args", [["setup", "--help"], ["serve", "--help"], ["--helpme"]])
def test_image_other_words_stay_the_contract_answer(world, args):
    # Only a bare --help, -h or help is help; anything else keeps the contract's JSON answer, exit 2.
    done, seen = run(world, "tw-s3-image", *args)
    assert seen == [] and done.returncode == 2
    assert done.stdout == '{"message": "use: setup plan | setup apply | serve"}\n'
