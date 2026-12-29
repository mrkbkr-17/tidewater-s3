"""Every tw-s3 command exits with a documented code, and --json always answers one JSON document.
The codes (docs/json-output.md, "Exit codes"): 0 done, 1 refused or failed
(the JSON error's kind says why: settings, refused, aws, plan, file, ...), 2 wrong usage, 3 differences found.

Each of the 48 subcommands runs on the made-up sample account, then with settings that cannot be read, with an AWS
sign-in that is gone, and with a wrong command line, in text and with --json. No AWS calls, no network."""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import tidewater_s3.cli as cli
from test_cli_output_coverage import no_aws, sample  # noqa: F401
from tidewater_s3.cli import EXIT_DIFFERS, EXIT_FAILED, EXIT_OK, EXIT_USAGE
from tidewater_s3.settings import SettingsError
from tidewater_toolkit import console as kit_console
from tidewater_toolkit.cli import NoAws

ROOT = Path(__file__).resolve().parents[1]
FAKE_KEY = "AKIA" + "Z" * 16   # shaped like an access key, made up here so no key sits in the file
B = "crm-prod-use1-k3x9"        # managed, us-east-1, a grant
OTHER = "ledger-prod-use1-f2a8"  # managed, us-east-1
NEW = ["--owner", "sales", "--project", "crm", "--environment", "dev", "--sensitivity", "internal", "--retention", "365"]
DOCUMENTED = {EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_DIFFERS}
# Every kind a JSON error can name (docs/json-output.md lists each one).
ERROR_KINDS = {"settings", "refused", "plan", "aws", "file", "console", "serve", "token", "usage", "internal", "stopped"}

# One everyday command line per subcommand, on the sample (@T: a temporary folder; @PLAN: a saved plan;
# @UNDO: the undo file of an apply).
COMMANDS = {
    "access": ["access", B],
    "access-point": ["access-point", B, "list"],
    "accounts": ["accounts"],
    "adopt": ["adopt", OTHER],
    "apply": ["apply", "@PLAN"],
    "backup": ["backup", B, "weekly"],
    "change": ["change", B, "--retention", "30"],
    "check": ["check"],
    "copy-jobs": ["copy-jobs", B],
    "cors": ["cors", B, "upload", "https://a.example"],
    "delete": ["delete", B, "--confirm", B],
    "doctor": ["doctor"],
    "empty": ["empty", B],
    "export": ["export", B],
    "exposure": ["exposure"],
    "files": ["files", B, "--sample"],
    "get": ["get", B, "x.txt", "@T/dl", "--sample"],
    "grant": ["grant", B, "111122223333", "read"],
    "history": ["history"],
    "install": ["install", "--dir", "@T/units"],
    "inventory": ["inventory", B, "daily"],
    "limit": ["limit", B, "5"],
    "link": ["link", B, "x.txt", "--sample"],
    "lock": ["lock", B],
    "network": ["network", B],
    "new": ["new", *NEW, "--offline"],
    "notify": ["notify", B, "created", "arn:aws:sqs:us-east-1:111122223333:made-up"],
    "openapi": ["openapi"],
    "owners": ["owners"],
    "put": ["put", B, "@T/up.txt", "--sample"],
    "reads": ["reads"],
    "regions": ["regions"],
    "replicate": ["replicate", B, OTHER],
    "class": ["class", B, "x.txt", "GLACIER", "--sample"],
    "restore": ["restore", B, "x.txt", "v1", "--sample"],
    "revoke": ["revoke", B, "111122223333", "read"],
    "rm": ["rm", B, "x.txt", "--confirm", "x.txt", "--sample"],
    "scan": ["scan", B, "on"],
    "schedule": ["schedule"],
    "serve": ["serve", "--open", "--port", "0"],
    "settings": ["settings"],
    "setup": ["setup", "--offline"],
    "sizes": ["sizes"],
    "stop-managing": ["stop-managing", B],
    "storage": ["storage", B],
    "tables": ["tables", "list"],
    "tiering": ["tiering", B, "on"],
    "tips": ["tips"],
    "undo": ["undo", "@UNDO"],
    "uploads": ["uploads", B, "--sample"],
    "old-versions": ["old-versions", B, "--sample"],
    "versions": ["versions", B, "notes/plan.md", "--sample"],
    "uninstall": ["uninstall"],
    "who": ["who", B],
}
# Commands that never ask AWS (they read the settings, kept numbers or nothing): a gone sign-in changes nothing.
NO_AWS = {"accounts", "exposure", "history", "install", "openapi", "owners", "reads", "regions", "schedule", "serve",
          "settings", "sizes", "tips", "uninstall", "new", "setup"}


def subcommands() -> list[str]:
    action = next(a for a in cli._parser()._actions if a.dest == "command")
    return sorted(action.choices)


def strict_json(text: str):
    """Exactly one JSON document, as a strict reader takes it (no NaN or Infinity, nothing after it)."""
    def refuse(word):
        raise ValueError(f"{word} is not JSON")
    return json.loads(text, parse_constant=refuse)


def run(argv, aws=None, files=None):
    out, err = io.StringIO(), io.StringIO()
    try:
        code = cli.main(argv, aws=aws, out=out, err=err, inp=io.StringIO(""), files=files)
    except SystemExit as e:   # argparse: --help, --version and wrong command lines
        code = e.code
    return code, out.getvalue(), err.getvalue()


@pytest.fixture
def places(sample, tmp_path, monkeypatch):
    """The sample, a file to upload, saved plans to apply, a console that is not there and a server that is never
    started."""
    (tmp_path / "up.txt").write_text("hi\n")

    class Server:
        server_address = ("127.0.0.1", 8123)

        def server_close(self):
            pass
    monkeypatch.setattr("tidewater_s3.web.make_server", lambda *a, **k: Server())
    monkeypatch.setattr(cli, "run_server", lambda server: None)

    def no_console(*a, **k):
        raise kit_console.ConsoleError("no console answers at http://127.0.0.1:1 (connection refused)")
    monkeypatch.setattr(kit_console, "ensure", no_console)
    return SimpleNamespace(sample=sample, tmp=tmp_path, plans=iter(range(1000)))


def argv_for(name, places):
    """The command line; apply gets a plan of its own each time (an applied plan is not applied twice)."""
    argv = []
    for a in COMMANDS[name]:
        if a == "@PLAN":
            plan = places.tmp / f"plan-{next(places.plans)}.json"
            code, _, _ = run(["limit", B, "5", "--plan-file", str(plan)], places.sample.aws)
            assert code == EXIT_OK and plan.is_file()
            a = str(plan)
        if a == "@UNDO":       # the undo file of an apply made just now
            n = str(next(places.plans) + 1001)
            assert run(["limit", B, n, "--apply"], places.sample.aws)[0] == EXIT_OK
            a = max(str(p) for p in (Path(places.sample.settings.state_dir) / "undo").glob("*.json"))
        argv.append(a.replace("@T", str(places.tmp)))
    return argv


def check_answer(argv, code, doc):
    """The code is a documented one and agrees with the document."""
    assert code in DOCUMENTED, (argv, code)
    if isinstance(doc, dict) and doc.get("status") == "error":
        assert code in (EXIT_FAILED, EXIT_USAGE), (argv, code)
        assert doc["error"] in ERROR_KINDS and doc["message"], (argv, doc)
        assert (doc["error"] == "usage") == (code == EXIT_USAGE), (argv, doc)
    elif code == EXIT_FAILED:
        # Exit 1 with the command's own document: an apply or setup that stopped, a read that failed.
        assert isinstance(doc, dict) and doc.get("status") not in ("done", "planned", "clean", None) \
            or argv[0] == "accounts", (argv, doc)
    if code == EXIT_DIFFERS:
        assert doc.get("status") in ("differences", "differs"), (argv, doc)


# ------------------------------------------------------------ the list covers every command

def test_every_subcommand_has_a_command_line_here():
    assert sorted(COMMANDS) == subcommands()
    assert NO_AWS <= set(COMMANDS)


def test_the_codes_are_the_documented_ones():
    assert (EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_DIFFERS) == (0, 1, 2, 3)
    docs = (ROOT / "docs" / "json-output.md").read_text(encoding="utf-8")
    table = docs.split("## Exit codes", 1)[1].split("\n## ", 1)[0]
    for code in DOCUMENTED:
        assert re.search(rf"^\| {code} \|", table, re.M), code
    for kind in ERROR_KINDS:
        assert f"`{kind}`" in table, kind
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "0 ok, 1 refused or failed, 2 wrong usage, 3 differences found" in readme
    assert "0 ok, 1 refused or failed, 2 wrong usage, 3 differences found" in cli.__doc__


# ------------------------------------------------------------ every command on the sample

@pytest.mark.parametrize("name", sorted(COMMANDS))
def test_every_command_on_the_sample(name, places):
    argv = argv_for(name, places)
    jcode, jout, jerr = run([*argv, "--json"], places.sample.aws)
    assert jerr == "", (argv, jerr)
    doc = strict_json(jout)
    check_answer(argv, jcode, doc)
    code, out, err = run(argv_for(name, places), places.sample.aws)
    assert code == jcode, (argv, code, jcode)
    if isinstance(doc, dict) and doc.get("status") == "error":
        assert out == "" and (err.startswith("Refused: ") or err.startswith("Error (")), (argv, out, err)
    else:
        assert out.endswith("\n") and "Traceback" not in out + err, argv


def test_the_sample_reaches_every_code_but_usage(places):
    seen = set()
    for name in COMMANDS:
        seen.add(run([*argv_for(name, places), "--json"], places.sample.aws)[0])
    assert seen == {EXIT_OK, EXIT_FAILED, EXIT_DIFFERS}


# ------------------------------------------------------------ settings that cannot be used

# doctor looks at the rest all the same and names the settings as missing (tests/test_doctor.py).
@pytest.mark.parametrize("name", sorted(set(COMMANDS) - {"doctor"}))
def test_bad_settings_exit_1_for_every_command(name, places, monkeypatch):
    def bad(path=None, **k):
        raise SettingsError("line 3: retention_days must be a number, not 'lots'")
    argv = argv_for(name, places)
    monkeypatch.setattr(cli.LAST_GOOD, "load", bad)
    code, out, err = run([*argv, "--json"], places.sample.aws)
    doc = strict_json(out)
    assert code == EXIT_FAILED and err == "" and doc["status"] == "error" and doc["error"] == "settings", (argv, doc)
    assert "retention_days" in doc["message"]
    code, out, err = run(argv, places.sample.aws)
    assert code == EXIT_FAILED and out == "" and err.startswith("Error (settings): "), (argv, err)


def test_a_settings_file_that_breaks_the_reader_is_one_json_document(places, monkeypatch):
    def broken(path=None, **k):
        raise RuntimeError(f"a reader bug with words that must not show: {FAKE_KEY}")
    monkeypatch.setattr(cli.LAST_GOOD, "load", broken)
    code, out, err = run(["tips", "--json"], places.sample.aws)
    doc = strict_json(out)
    assert code == EXIT_FAILED and err == "" and doc["error"] == "internal" and "AKIA" not in out


# ------------------------------------------------------------ the AWS sign-in is gone

class Gone:
    """Every AWS call fails as a sign-in that ran out does."""

    def __getattr__(self, name):
        def call(*a, **k):
            raise NoAws("the AWS sign-in has run out")
        return call


# doctor names the gone sign-in among its parts, not as an error (tests/test_doctor.py).
@pytest.mark.parametrize("name", sorted(set(COMMANDS) - {"doctor"}))
def test_aws_errors_exit_1_for_every_command_that_asks_aws(name, places):
    argv = [a for a in argv_for(name, places) if a != "--sample"]   # the files commands on the person's own sign-in
    code, out, err = run([*argv, "--json"], Gone(), Gone())
    doc = strict_json(out)
    assert err == ""
    check_answer(argv, code, doc)
    if name in NO_AWS:
        expected, _, _ = run([*argv, "--json"], places.sample.aws)
        if name == "accounts":   # the kept list, never AWS
            assert code == EXIT_OK
        else:
            assert code == expected, (argv, code, expected)
    else:
        assert code == EXIT_FAILED and doc["status"] == "error" and doc["error"] == "aws", (argv, doc)
    tcode, tout, terr = run([a for a in argv_for(name, places) if a != "--sample"], Gone(), Gone())
    assert tcode == code
    if name not in NO_AWS:
        assert tout == "" and terr.startswith("Error (aws): ") and terr.count("\n") == 1, (argv, terr)


@pytest.mark.parametrize("argv", [["new", *NEW], ["setup"], ["accounts", "--refresh"], ["owners", "--refresh"]],
                         ids=lambda a: " ".join(a)[:20])
def test_aws_errors_on_the_online_forms(argv, places):
    code, out, err = run([*argv, "--json"], Gone(), Gone())
    doc = strict_json(out)
    assert err == "" and code in (EXIT_OK, EXIT_FAILED)
    check_answer(argv, code, doc)
    if argv[0] in ("new", "setup"):
        assert code == EXIT_FAILED and doc["error"] == "aws"


# ------------------------------------------------------------ refusals

@pytest.mark.parametrize("argv", [
    ["access", "no-such-bucket"], ["change", "no-such-bucket", "--retention", "30"], ["delete", B, "--confirm", "nope"],
    ["limit", B, "lots"], ["grant", B, "chen-li", "read"], ["adopt", OTHER], ["check", "--region", "us-est1"],
    ["empty", "no-such-bucket"], ["tiering", B, "on", "--archive", "5"], ["rm", B, "x.txt", "--sample"],
], ids=lambda a: " ".join(a)[:30])
def test_refusals_exit_1_with_kind_refused(argv, places):
    code, out, err = run([*argv, "--json"], places.sample.aws)
    doc = strict_json(out)
    assert code == EXIT_FAILED and err == "" and doc["status"] == "error" and doc["error"] == "refused", (argv, doc)
    code, out, err = run(argv, places.sample.aws)
    assert code == EXIT_FAILED and out == "" and err.startswith(("Refused: ", "Error (refused): ")), (argv, err)


# ------------------------------------------------------------ wrong command lines

@pytest.mark.parametrize("name", sorted(COMMANDS))
def test_a_wrong_command_line_exits_2_and_json_still_parses(name, places):
    argv = [*argv_for(name, places), "--no-such-flag"]
    code, out, err = run([*argv, "--json"], places.sample.aws)
    doc = strict_json(out)
    assert code == EXIT_USAGE and err == "" and doc == {
        "status": "error", "error": "usage", "message": doc["message"]}
    assert "--no-such-flag" in doc["message"] and doc["message"].endswith("Run tw-s3 --help to see how it is used.")
    code, out, err = run(argv, places.sample.aws)
    assert code == EXIT_USAGE and out == ""


@pytest.mark.parametrize("argv", [["--json"], ["frobnicate", "--json"], ["new", "--owner", "s", "--json"],
                                  ["schedule", "--kind", "launchd", "--json"], ["limit", "--json"]],
                         ids=lambda a: " ".join(a))
def test_usage_errors_before_a_command_answer_json(argv, no_aws):
    code, out, err = run(argv)
    doc = strict_json(out)
    assert code == EXIT_USAGE and err == "" and doc["error"] == "usage"
    assert "\n" not in doc["message"] and "Run tw-s3" in doc["message"]
    for flag in ("--help", "--version"):
        assert run([flag])[0] == EXIT_OK


def test_json_after_a_double_dash_is_not_asked_for(no_aws, capsys):
    code, out, err = run(["frobnicate", "--", "--json"])
    assert code == EXIT_USAGE and out == "" and "usage:" in capsys.readouterr().err + err


@pytest.mark.parametrize("argv", [["serve", "--sample-buckets", "5", "--open", "--port", "0"],
                                  ["serve", "--sample", "--sample-buckets", "-1", "--open", "--port", "0"]],
                         ids=["without sample", "below 0"])
def test_serve_option_mistakes_are_usage_errors(argv, places):
    code, out, err = run([*argv, "--json"], places.sample.aws)
    assert code == EXIT_USAGE and err == "" and strict_json(out)["error"] == "usage"
    code, out, err = run(argv, places.sample.aws)
    assert code == EXIT_USAGE and out == "" and err.startswith("Error (usage): ")


# ------------------------------------------------------------ serve

def test_serve_json_is_one_document(places):
    code, out, err = run(["serve", "--open", "--port", "0", "--json"], places.sample.aws)
    doc = strict_json(out)
    assert code == EXIT_OK and err == "" and doc["status"] == "serving" and doc["open"] is True
    assert doc["url"] == "http://127.0.0.1:8123/v1/" and doc["sample"] is False


def test_serve_on_a_port_in_use_is_plain_words(places, monkeypatch):
    def busy(*a, **k):
        raise OSError(98, "Address already in use")
    monkeypatch.setattr("tidewater_s3.web.make_server", busy)
    code, out, err = run(["serve", "--open", "--port", "8123", "--json"], places.sample.aws)
    doc = strict_json(out)
    assert code == EXIT_FAILED and doc["error"] == "serve" and "Errno" not in doc["message"]
    assert doc["message"].startswith("Could not listen on 127.0.0.1 port 8123: address already in use.")


# ------------------------------------------------------------ a bug still answers JSON

def test_an_unexpected_error_is_one_json_document_with_json(places, monkeypatch):
    def bug(*a, **k):
        raise KeyError(f"secret-looking words {FAKE_KEY}")
    monkeypatch.setattr(cli, "_tips", bug)
    code, out, err = run(["tips", "--json"], places.sample.aws)
    doc = strict_json(out)
    assert code == EXIT_FAILED and err == "" and doc["status"] == "error" and doc["error"] == "internal"
    assert "KeyError" in doc["message"] and "AKIA" not in doc["message"]
    code, out, err = run(["tips"], places.sample.aws)
    assert code == EXIT_FAILED and not out and "KeyError" in err and FAKE_KEY not in err


# ------------------------------------------------------------ the installed program's own exit status

def tw_s3(*args, env=None):
    exe = Path(sys.executable).parent / "tw-s3"
    return subprocess.run([str(exe), *args], capture_output=True, text=True, timeout=120,
                          env={**os.environ, **(env or {})})


def test_the_installed_program_exits_with_the_codes(tmp_path):
    home = {"HOME": str(tmp_path), "AWS_CONFIG_FILE": str(tmp_path / "none"),
            "AWS_SHARED_CREDENTIALS_FILE": str(tmp_path / "none")}
    bad = tmp_path / "bad.toml"
    bad.write_text("retention_days = = 3\n")
    done = tw_s3("settings", "--json", "--settings", str(bad), env=home)
    assert done.returncode == EXIT_FAILED and strict_json(done.stdout)["error"] == "settings" and done.stderr == ""
    done = tw_s3("check", "--nope", "--json", env=home)
    assert done.returncode == EXIT_USAGE and strict_json(done.stdout)["error"] == "usage" and done.stderr == ""
    done = tw_s3("check", "--nope", env=home)
    assert done.returncode == EXIT_USAGE and done.stdout == "" and done.stderr.startswith("usage: ")
    done = tw_s3("openapi", "--json", env=home)
    assert done.returncode == EXIT_OK and isinstance(strict_json(done.stdout), dict)
