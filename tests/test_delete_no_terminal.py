"""tw-s3 delete (and files rm) with no --confirm where nobody can type: a page, a script, a pipe, a service.

Before, the prompt read nothing from a pipe or a closed input and said "Stopped: nothing was deleted." (or waited on a
caller that never types). Now it refuses at once, before AWS is asked, in one plain line naming --confirm NAME; it
never prompts and never says Stopped. All offline, made-up names.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys

import pytest
from conftest import Typed
from tidewater_s3 import cli
from tidewater_s3.cli import EXIT_FAILED, main, no_terminal

BUCKET = "crm-qa-ab12"


class NoAwsAtAll:
    """Any use of AWS fails the test: the refusal must come first."""

    def __getattr__(self, name):
        raise AssertionError(f"AWS was asked ({name}) before the refusal")


class Closed(io.StringIO):
    def isatty(self) -> bool:
        raise ValueError("I/O operation on closed file")


class ReadOnly:
    """An input with readline only (no isatty), as some wrappers give."""

    def __init__(self, text: str = "") -> None:
        self.text = text
        self.read_from = False

    def readline(self) -> str:
        self.read_from = True
        return self.text


def run(argv, inp, aws=None, files=None):
    out, err = io.StringIO(), io.StringIO()
    code = main(argv, aws=aws or NoAwsAtAll(), out=out, err=err, inp=inp, files=files)
    return code, out.getvalue(), err.getvalue()


@pytest.mark.parametrize("inp", [io.StringIO(""), io.StringIO(BUCKET + "\n"), Closed(""), ReadOnly(BUCKET + "\n")],
                         ids=["empty pipe", "name piped in", "closed input", "no isatty"])
def test_delete_without_a_terminal_refuses_at_once_naming_confirm(inp):
    code, out, err = run(["delete", BUCKET], inp)
    assert code == EXIT_FAILED
    assert out == ""
    assert err.count("\n") == 1, err                       # one plain line
    assert err.startswith("Refused: confirm: ")
    assert f"--confirm {BUCKET}" in err and "no terminal" in err and "nothing was deleted" in err
    assert "Stopped" not in out + err and "Type the" not in out + err   # never prompts
    if isinstance(inp, ReadOnly):
        assert not inp.read_from                             # nothing read from a pipe


class Refusing:
    """Stand-in AWS that cannot be reached: the command gets past the confirm step and stops at AWS."""

    def account_id(self):
        from tidewater_toolkit.cli import NoAws
        raise NoAws("no sign-in (made up for the test)")

    def __getattr__(self, name):
        from tidewater_toolkit.cli import NoAws
        raise NoAws("no sign-in (made up for the test)")


@pytest.mark.parametrize("extra", [["--confirm", BUCKET], ["--plan-file", "plan.json"]])
def test_confirm_or_plan_file_without_a_terminal_is_not_refused_for_the_name(extra, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    code, out, err = run(["delete", BUCKET, *extra], io.StringIO(""), aws=Refusing())
    assert code == EXIT_FAILED and "no terminal" not in out + err   # it went on, to AWS (refused there, made up)
    assert "Stopped" not in out + err


def test_delete_at_a_terminal_still_asks():
    code, out, err = run(["delete", BUCKET], Typed("\n"), aws=Refusing())
    assert "no terminal" not in out + err               # a terminal: the plan is read first (here AWS is not there)


def test_no_terminal_reads_isatty():
    assert no_terminal(io.StringIO("x")) and no_terminal(Closed()) and no_terminal(ReadOnly()) and no_terminal(None)
    assert not no_terminal(Typed("x"))


def test_files_rm_without_a_terminal_refuses_before_any_read():
    class Files:
        def __getattr__(self, name):
            raise AssertionError(f"the files sign-in was used ({name}) before the refusal")

    code, out, err = run(["rm", BUCKET, "a.csv"], io.StringIO("a.csv\n"), files=Files())
    assert code == EXIT_FAILED and "--confirm a.csv" in out + err and "no terminal" in out + err
    assert "Stopped" not in out + err and "Type the" not in out + err


def test_a_real_process_with_no_terminal_refuses_at_once(tmp_path):
    """tw-s3 delete run as a script would run it: standard input from nothing, no AWS sign-in at all."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("AWS_")}
    env.update({"HOME": str(tmp_path), "AWS_CONFIG_FILE": str(tmp_path / "none"),
                "AWS_SHARED_CREDENTIALS_FILE": str(tmp_path / "none"), "AWS_EC2_METADATA_DISABLED": "true"})
    done = subprocess.run([sys.executable, "-c", "import sys; from tidewater_s3.cli import main; sys.exit(main())",
                           "delete", BUCKET], stdin=subprocess.DEVNULL, capture_output=True, text=True, env=env,
                          cwd=tmp_path, timeout=60)
    assert done.returncode == EXIT_FAILED, done.stderr
    assert f"--confirm {BUCKET}" in done.stderr and "no terminal" in done.stderr
    assert "Stopped" not in done.stdout + done.stderr and "Type the" not in done.stderr
