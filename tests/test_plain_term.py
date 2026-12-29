"""tw-s3 in a plain terminal: LANG=C or another locale that is not UTF-8, NO_COLOR,
a very narrow window, output sent to a file, a reader that goes away, a full disk, no home folder. Every command still
prints readable lines and its own exit code, with no stack trace.

The commands run as a person runs them, in a process of their own with the real standard output and error; AWS is the
sample's stand-in. All offline, made-up names.
"""

from __future__ import annotations

import errno
import io
import os
import subprocess
import sys

import pytest
from tidewater_s3 import cli
from tidewater_s3 import plain_term as TERM
from tidewater_s3.cli import EXIT_FAILED, main

BUCKET = "shop-prod-use1-w7c2"      # one of the sample's buckets
NOT_TEXT = chr(0xDCE9)              # how Python holds a byte that is not text (here 0xE9 typed in a UTF-8 terminal)

# cli.main as the tw-s3 command runs it (its own standard output and error), on the sample's stand-in for AWS.
DRIVER = """
import os, sys
if os.environ.get("TEST_NO_HOME_KNOWN"):
    import pwd
    def nobody(*a, **k):
        raise KeyError("uid not found")
    pwd.getpwuid = nobody
from tidewater_s3 import cli
if os.environ.get("TEST_NO_SAMPLE"):
    sys.exit(cli.main(sys.argv[1:]))
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings
sample = Sample(Settings(), folder=os.environ["TEST_STATE"])
try:
    code = cli.main(sys.argv[1:], aws=sample.aws)
finally:
    sample.close()
sys.exit(code)
"""

UTF8 = {"LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "PYTHONUTF8": "1"}
ASCII = {"LANG": "C", "LC_ALL": "C", "PYTHONCOERCECLOCALE": "0", "PYTHONUTF8": "0"}     # Python may not move to UTF-8
PLAIN = {**ASCII, "NO_COLOR": "1", "TERM": "dumb", "COLUMNS": "20", "LINES": "5"}
LATIN1 = {**PLAIN, "PYTHONIOENCODING": "latin-1"}


def run(tmp_path, argv, env, *, home: str | None = "missing", stdout=None, stderr=None, **more):
    """One command in its own process, its output in files (never a terminal). home: None for no HOME at all."""
    work = tmp_path / f"run{len(list(tmp_path.iterdir()))}"
    work.mkdir()
    full = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "TEST_STATE": str(tmp_path / "state"),
            "TW_S3_STATE_DIR": str(tmp_path / "state"), **env, **more}
    if home is not None:
        full["HOME"] = str(tmp_path / home)
    with open(work / "out", "wb") as o, open(work / "err", "wb") as e:
        done = subprocess.run([sys.executable, "-c", DRIVER, *argv], env=full, cwd=work, stdin=subprocess.DEVNULL,
                              stdout=stdout or o, stderr=stderr or e, timeout=120)
    return done.returncode, (work / "out").read_bytes(), (work / "err").read_bytes()


def plain_enough(out: bytes, err: bytes) -> None:
    both = out + err
    assert b"Traceback" not in both and b"Exception ignored" not in both, both[-600:]
    assert b"(internal)" not in both and b"UnicodeEncodeError" not in both, both[-600:]
    assert b"\x1b" not in both, "a colour or cursor code"


# ------------------------------------------------------------ characters the terminal cannot show

@pytest.mark.parametrize("char,plain", [("·", "-"), ("−", "-"), ("…", "..."), ("—", "-"), ("×", "x"), ("²", "2"),
                                        ("é", "e"), ("É", "E"), ("５", "5"), ("’", "'"), ("→", "->"), ("ß", "ss"),
                                        ("a", "a"), ("日", "?"), (NOT_TEXT, "?"), ("😀", "?")])
def test_a_character_ascii_cannot_show_has_a_plain_stand_in(char, plain):
    assert TERM.stand_in(char) == plain


def test_a_character_the_encoding_can_show_stays():
    assert TERM.stand_in("·", "latin-1") == "·" and TERM.stand_in("é", "latin-1") == "é"
    assert TERM.stand_in("…", "latin-1") == "..." and TERM.stand_in("日", "utf-8") == "日"


def test_the_commands_own_stream_writes_any_name_in_any_encoding():
    raw = io.BytesIO()
    kept = TERM.Kept(io.TextIOWrapper(raw, encoding="ascii"))
    kept.write("café · ５ files … 日本 " + NOT_TEXT + "\n")
    kept.flush()
    assert raw.getvalue() == b"cafe - 5 files ... ?? ?\n" and kept.lost is None


def test_a_utf_8_terminal_is_written_as_before_and_bytes_that_are_not_text_do_not_stop_it():
    raw = io.BytesIO()
    kept = TERM.Kept(io.TextIOWrapper(raw, encoding="utf-8"))
    kept.write("café · … " + NOT_TEXT + "\n")
    kept.flush()
    assert raw.getvalue() == "café · … ?\n".encode() and kept.lost is None


# The four whose own words have such characters stopped with an internal error; the rest never did and still must not.
COMMANDS = [["reads"], ["exposure"], ["history"], ["history", "--metric", "cost"], ["owners"], ["check"], ["tips"],
            ["doctor"], ["regions"], ["files", "--sample", BUCKET], ["who", BUCKET], ["--help"], ["new", "--help"],
            ["files", "--sample", "no-such-bucket-here"], ["apply", "nosuch.json"], ["nosuch"]]


@pytest.mark.parametrize("argv", COMMANDS, ids=" ".join)
def test_every_command_reads_the_same_in_an_ascii_terminal(tmp_path, argv):
    want, out8, err8 = run(tmp_path, argv, {**UTF8, "COLUMNS": "20"})
    code, out, err = run(tmp_path, argv, PLAIN)
    assert code == want
    plain_enough(out, err)
    (out + err).decode("ascii")                                     # every byte is one the terminal shows
    assert out.count(b"\n") == out8.count(b"\n") and err.count(b"\n") == err8.count(b"\n")


def test_what_the_command_says_is_only_spelled_plainer(tmp_path):
    _, out8, _ = run(tmp_path, ["owners"], UTF8)
    code, out, err = run(tmp_path, ["owners"], PLAIN)
    assert (code, err) == (0, b"")
    assert "·" in out8.decode("utf-8") and out.decode("ascii") == out8.decode("utf-8").replace("·", "-")


def test_a_latin_1_terminal_keeps_what_it_can_show(tmp_path):
    _, out8, _ = run(tmp_path, ["history"], UTF8)
    code, out, err = run(tmp_path, ["history"], LATIN1)
    assert (code, err) == (0, b"")
    assert "·" in out.decode("latin-1") and out.decode("latin-1") == out8.decode("utf-8").replace("−", "-")


def test_lang_c_by_itself_works_too(tmp_path):      # Python moves a C locale to UTF-8 unless told not to
    code, out, err = run(tmp_path, ["reads"], {"LANG": "C", "NO_COLOR": "1"}, home=None)
    assert code == 0
    plain_enough(out, err)


def test_json_was_ascii_already_and_is_the_same(tmp_path):
    _, out8, _ = run(tmp_path, ["owners", "--json"], UTF8)
    code, out, err = run(tmp_path, ["owners", "--json"], PLAIN)
    assert (code, err) == (0, b"") and out == out8 and out.isascii()


def test_a_name_typed_in_bytes_that_are_not_text_is_refused_in_one_line(tmp_path):
    code, out, err = run(tmp_path, ["files", "--sample", BUCKET, os.fsdecode(b"caf\xe9/")], PLAIN)
    assert code == EXIT_FAILED and out == b"" and err.count(b"\n") == 1 and err.startswith(b"Error (refused): ")
    plain_enough(out, err)


# ------------------------------------------------------------ a very narrow window

@pytest.mark.parametrize("columns", ["1", "0", "20", "abc", "-5", "100000"])
def test_help_in_any_window_width(tmp_path, columns):
    code, out, err = run(tmp_path, ["files", "--help"], {**PLAIN, "COLUMNS": columns}, TEST_NO_SAMPLE="1")
    assert (code, err) == (0, b"")
    plain_enough(out, err)
    text = out.decode("ascii")
    assert all(word in text for word in ("usage: tw-s3 files", "--versions", "--limit", "--agree-to-pay", "examples:"))


def test_a_narrow_window_changes_no_line_of_a_command(tmp_path):
    wide = run(tmp_path, ["check"], {**PLAIN, "COLUMNS": "200"})
    assert run(tmp_path, ["check"], {**PLAIN, "COLUMNS": "1"}) == wide and wide[0] == cli.EXIT_DIFFERS


# ------------------------------------------------------------ a reader that goes away, a full disk

def closed_pipe() -> int:
    r, w = os.pipe()
    os.close(r)
    return w


@pytest.mark.parametrize("argv,want", [(["settings"], 0), (["check"], cli.EXIT_DIFFERS), (["check", "--json"], cli.EXIT_DIFFERS),
                                       (["uninstall"], 0), (["--help"], 0)],
                         ids=lambda v: " ".join(v) if isinstance(v, list) else None)
def test_a_reader_that_went_away_is_not_an_error(tmp_path, argv, want):
    w = closed_pipe()
    try:
        code, _, err = run(tmp_path, argv, PLAIN, stdout=w)
    finally:
        os.close(w)
    # The work's own exit code and not a word: before, 120 with Python's "Exception ignored", or 1 "could not reach AWS".
    assert (code, err) == (want, b"")


def test_standard_error_that_went_away_changes_nothing(tmp_path):
    w = closed_pipe()
    try:
        code, out, _ = run(tmp_path, ["nosuch"], PLAIN, stderr=w)
        assert (code, out) == (cli.EXIT_USAGE, b"")
        code, out, _ = run(tmp_path, ["check"], PLAIN, stderr=w)
        assert code == cli.EXIT_DIFFERS and out.startswith(b"Managed buckets: ")
    finally:
        os.close(w)


@pytest.mark.skipif(not os.path.exists("/dev/full"), reason="no /dev/full on this machine")
@pytest.mark.parametrize("argv,want", [(["settings"], EXIT_FAILED), (["--help"], EXIT_FAILED), (["check"], cli.EXIT_DIFFERS),
                                       (["nosuch"], cli.EXIT_USAGE)], ids=lambda v: " ".join(v) if isinstance(v, list) else None)
def test_a_full_disk_is_said_in_one_line(tmp_path, argv, want):
    with open("/dev/full", "wb") as full:
        code, _, err = run(tmp_path, argv, PLAIN, stdout=full)
    assert code == want                         # 1 where it would have been 0; its own code otherwise
    plain_enough(b"", err)
    if argv != ["nosuch"]:                      # that one prints nothing on standard output, so nothing was lost
        assert err.count(b"\n") == 1 and err.startswith(b"Error (file): Could not write this command's output: no space")


class Breaks(io.StringIO):
    """A stream that takes some writes, then fails every one."""

    def __init__(self, error: Exception, after: int = 0) -> None:
        super().__init__()
        self.error, self.left = error, after

    def write(self, text: str) -> int:
        if self.left <= 0:
            raise self.error
        self.left -= 1
        return super().write(text)


def test_nothing_the_command_writes_can_stop_it_part_way():
    # An apply writes between its steps: a closed pipe there must never leave it half done.
    kept = TERM.Kept(Breaks(BrokenPipeError(errno.EPIPE, "Broken pipe"), after=1))
    assert [kept.write("step 1\n"), kept.write("step 2\n"), kept.write("step 3\n")] == [7, 7, 7]
    kept.flush()
    assert TERM.gone(kept.lost) and kept.getvalue() == "step 1\n"
    err = io.StringIO()
    assert TERM.finish(0, kept, err) == 0 and TERM.finish(3, kept, err) == 3 and err.getvalue() == ""


@pytest.mark.parametrize("error,why", [(OSError(errno.ENOSPC, "No space left on device"), "no space is left where it goes"),
                                       (OSError(errno.EIO, "Input/output error"), "input/output error"),
                                       (ValueError("I/O operation on closed file"), "it is closed")])
def test_output_lost_for_another_reason_is_one_line_and_not_exit_0(error, why):
    kept, err = TERM.Kept(Breaks(error)), io.StringIO()
    kept.write("a line\n")
    assert TERM.finish(0, kept, err, EXIT_FAILED) == EXIT_FAILED
    assert err.getvalue() == (f"Error (file): Could not write this command's output: {why}. The command itself ran to "
                              "its end; only what it printed is missing.\n")
    assert TERM.finish(cli.EXIT_DIFFERS, kept, io.StringIO(), EXIT_FAILED) == cli.EXIT_DIFFERS


def test_standard_output_closed_by_the_shell_is_as_a_reader_gone():
    kept = TERM.Kept(None)
    assert kept.write("x") == 1 and not kept.isatty() and TERM.finish(0, kept, io.StringIO()) == 0


def test_a_stream_a_caller_passes_is_left_as_it_is(monkeypatch):
    def never(stream):
        raise AssertionError("a caller's stream was wrapped")
    monkeypatch.setattr(TERM, "Kept", never)
    out, err = io.StringIO(), io.StringIO()
    assert main(["regions"], out=out, err=err) == 0 and out.getvalue().startswith("us-east-1")


# ------------------------------------------------------------ no home folder

@pytest.mark.parametrize("argv,want", [(["tips"], 0), (["sizes"], 0), (["settings"], 0), (["regions"], 0), (["uninstall"], 0),
                                       (["doctor"], EXIT_FAILED), (["files", "--sample", BUCKET], 0)],
                         ids=lambda v: " ".join(v) if isinstance(v, list) else None)
def test_a_home_folder_that_is_not_there(tmp_path, argv, want):
    # HOME names a folder that does not exist, and the state folder is the default one inside it.
    work = tmp_path / "w"
    work.mkdir()
    done = subprocess.run([sys.executable, "-c", DRIVER, *argv], cwd=work, stdin=subprocess.DEVNULL, capture_output=True,
                          timeout=120, env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path / "missing"), "TEST_NO_SAMPLE": "1", **PLAIN})
    assert done.returncode == want, done.stderr
    plain_enough(done.stdout, done.stderr)
    assert not (tmp_path / "missing").exists()          # reading never makes it


@pytest.mark.parametrize("argv", [["tips"], ["files", "--sample", BUCKET], ["check"]], ids=" ".join)
def test_a_machine_that_does_not_say_where_home_is(tmp_path, argv):
    # No HOME and no entry for the user (a container run as a bare number): one line that names the way out.
    code, out, err = run(tmp_path, argv, PLAIN, home=None, TEST_NO_SAMPLE="1", TEST_NO_HOME_KNOWN="1", TW_S3_STATE_DIR="~/state")
    assert code == EXIT_FAILED and out == b"" and err.count(b"\n") == 1
    assert err.startswith(b"Error (settings): ") and b"state_dir is in your home folder" in err and b"(set HOME)" in err
    plain_enough(out, err)


def test_no_home_but_a_state_folder_named_works(tmp_path):
    code, out, err = run(tmp_path, ["reads"], PLAIN, home=None, TEST_NO_HOME_KNOWN="1")
    assert (code, err) == (0, b"") and out.startswith(b"Forgotten")
