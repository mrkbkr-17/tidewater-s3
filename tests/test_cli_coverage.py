"""tw-s3's command line, every subcommand: --help, usage errors, refusals and exit codes, with stubbed or made-up
AWS only (the sample's world, the in-memory setup AWS, fakes). No AWS calls, no network."""

from __future__ import annotations

import io
import json
import socket

import pytest
import tidewater_s3.cli as cli
import tidewater_s3.console_settings as console_settings
import tidewater_s3.directory as D
from tidewater_s3 import __version__
from tidewater_s3.cli import EXIT_DIFFERS, EXIT_FAILED, EXIT_OK, EXIT_USAGE, main
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings, from_dict
from tidewater_s3.state import State, iso
from tidewater_toolkit import console as kit_console
from test_setup_coverage import ACCOUNT, MANY_BUCKETS
from test_setup_coverage import FakeAws as SetupAws

B = "crm-prod-use1-k3x9"  # a managed sample bucket (us-east-1)


def subcommands() -> list[str]:
    parser = cli._parser()
    action = next(a for a in parser._actions if a.dest == "command")
    return sorted(action.choices)


def run(argv, aws=None, typed: str = ""):
    out, err = io.StringIO(), io.StringIO()
    try:
        code = main(argv, aws=aws, out=out, err=err, inp=io.StringIO(typed))
    except SystemExit as e:  # --help, --version and usage errors
        code = e.code if isinstance(e.code, int) else EXIT_FAILED
    return code, out.getvalue(), err.getvalue()


@pytest.fixture
def no_aws(monkeypatch):
    """boto3 and the network fail the test."""
    import boto3

    def refused(*a, **k):
        raise AssertionError("reached for AWS or the network")
    monkeypatch.setattr(boto3, "Session", refused)
    monkeypatch.setattr(boto3, "client", refused)
    monkeypatch.setattr(socket.socket, "connect", refused)
    monkeypatch.setattr(socket, "create_connection", refused)


@pytest.fixture
def sample(no_aws, monkeypatch, tmp_path):
    """The sample's made-up account, with its settings in place of a settings file."""
    sm = Sample(Settings(token_file=str(tmp_path / "console.token"), tag_rules_file=str(tmp_path / "tags.toml")),
                folder=tmp_path / "state")
    monkeypatch.setattr(cli.LAST_GOOD, "load", lambda path=None, **k: (sm.settings, "", []))
    return sm


class AccountAws(SetupAws):
    """The in-memory setup AWS with a signed-in account, as SetupAccess has."""

    def account_id(self) -> str:
        return self.account


@pytest.fixture
def setup_settings(no_aws, monkeypatch, tmp_path):
    s = from_dict({"regions": ["us-east-1", "eu-west-1"], "state_dir": str(tmp_path / "state"),
                   "role_trusted": [f"arn:aws:iam::{ACCOUNT}:role/people"]})
    monkeypatch.setattr(cli.LAST_GOOD, "load", lambda path=None, **k: (s, "", []))
    return s


# ------------------------------------------------------------ help, usage and version

def test_every_subcommand_is_listed():
    assert subcommands() == sorted([
        "access", "access-point", "accounts", "adopt", "apply", "backup", "change", "check", "class", "copy-jobs", "cors", "delete", "doctor", "empty", "export", "exposure", "files", "get", "grant",
        "history", "install", "inventory", "limit", "link", "lock", "network", "new", "notify", "old-versions", "openapi", "owners", "put", "reads",
        "regions", "replicate", "restore", "revoke", "rm", "schedule", "serve", "settings", "setup", "sizes", "stop-managing", "storage",
        "scan", "tables", "tiering", "tips", "undo", "uninstall", "uploads", "versions", "who"])


@pytest.mark.parametrize("command", subcommands())
def test_every_subcommand_has_help_and_exits_0(command, no_aws, capsys):
    code, _, _ = run([command, "--help"])
    out = capsys.readouterr().out
    assert code == EXIT_OK
    assert out.startswith("usage: ") and f" {command}" in out.splitlines()[0]
    assert "--json" in out and "--settings" in out


def test_top_level_help_names_every_subcommand(no_aws, capsys):
    code, _, _ = run(["--help"])
    out = capsys.readouterr().out
    assert code == EXIT_OK
    assert all(c in out for c in subcommands())


def test_version(no_aws, capsys):
    code, out, _ = run(["--version"])
    assert code == EXIT_OK and __version__ in out + capsys.readouterr().out


@pytest.mark.parametrize("argv", [
    [],                                          # no subcommand
    ["frobnicate"],                              # unknown subcommand
    ["new", "--owner", "sales"],                 # required options missing
    ["check", "--no-such-flag"],                 # unknown flag
    ["schedule", "--kind", "launchd"],           # not one of the choices
    ["grant", B, "role", "everything"],          # mode not one of the choices
    ["new", "--owner", "s", "--purpose", "p", "--environment", "dev", "--sensitivity", "internal",
     "--retention", "standard", "--lock-days", "many"],  # not a number
])
def test_usage_errors_exit_2_and_change_nothing(argv, no_aws, capsys):
    code, out, err = run(argv)
    assert code == EXIT_USAGE and out == ""
    assert "usage:" in capsys.readouterr().err + err


def test_exit_codes_are_the_documented_ones():
    assert (EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_DIFFERS) == (0, 1, 2, 3)


# ------------------------------------------------------------ new

def test_new_offline_with_apply_is_refused(no_aws):
    code, out, _ = run(["new", "--owner", "sales", "--purpose", "exports", "--environment", "dev",
                        "--sensitivity", "internal", "--retention", "standard", "--offline", "--apply", "--json"])
    doc = json.loads(out)
    assert code == EXIT_FAILED and doc["error"] == "aws" and "--offline" in doc["message"]


def test_new_with_a_name_you_already_have_is_refused(sample):
    code, out, _ = run(["new", "--owner", "sales", "--project", "crm", "--environment", "prod", "--sensitivity",
                        "internal", "--retention", "standard", "--name", B, "--json"], sample.aws)
    doc = json.loads(out)
    assert code == EXIT_FAILED and doc["error"] == "refused"
    assert "already have a bucket with that name" in doc["problems"]["name"]


# ------------------------------------------------------------ access, check

def test_access_still_answers_when_who_can_reach_cannot_be_read(sample, monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("analyzer down")
    monkeypatch.setattr(cli.REACH, "reach_from", broken)
    code, out, _ = run(["access", B, "--json"], sample.aws)
    assert code == EXIT_OK and json.loads(out)["bucket"] == B


def test_check_that_cannot_list_the_buckets_says_so_and_saves_why(sample, monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("list failed")
    monkeypatch.setattr(cli, "check", broken)
    code, out, _ = run(["check", "--save", "--json"], sample.aws)
    doc = json.loads(out)
    assert code == EXIT_FAILED and doc["error"] == "aws" and "Could not list the buckets" in doc["message"]
    kept = State(sample.settings.state_dir).last_check()
    assert "could not list the buckets" in kept["error"]


def test_check_without_save_does_not_write_the_error(sample, monkeypatch):
    before = State(sample.settings.state_dir).last_check()
    monkeypatch.setattr(cli, "check", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    code, _, err = run(["check"], sample.aws)
    assert code == EXIT_FAILED and "Could not list the buckets" in err
    assert State(sample.settings.state_dir).last_check() == before


def test_check_refusals(sample):
    code, out, _ = run(["check", "--plan-dir", "fixes", "--json"], sample.aws)
    assert code == EXIT_FAILED and "plan_dir" in json.loads(out)["problems"]
    code, out, _ = run(["check", "--save", "--region", "us-east-1", "--json"], sample.aws)
    assert code == EXIT_FAILED and "save" in json.loads(out)["problems"]


def test_check_text_lists_buckets_that_could_not_be_checked():
    doc = {"managed": 1, "counts": {"ok": 1}, "clean": False,
           "buckets": [{"bucket": "a", "region": "us-east-1", "status": "ok", "message": "As the recipe says.",
                        "differences": []}],
           "errors": [{"bucket": "b", "error": "AccessDenied"}]}
    text = cli._check_text(doc)
    assert "  b: could not check" in text and text.endswith("1 bucket could not be checked. Nothing was changed.")


# ------------------------------------------------------------ serve, schedule, install

def test_run_server_stops_on_ctrl_c_and_closes():
    seen = []

    class Server:
        def serve_forever(self):
            seen.append("serving")
            raise KeyboardInterrupt

        def server_close(self):
            seen.append("closed")
    cli.run_server(Server())
    assert seen == ["serving", "closed"]


def test_run_server_closes_on_other_errors_too():
    seen = []

    class Server:
        def serve_forever(self):
            raise OSError("socket gone")

        def server_close(self):
            seen.append("closed")
    with pytest.raises(OSError):
        cli.run_server(Server())
    assert seen == ["closed"]


def test_schedule_and_install_carry_the_profile(sample, monkeypatch, tmp_path):
    code, out, _ = run(["schedule", "--profile", "lab", "--json"], sample.aws)
    files = json.loads(out)["files"]
    assert code == EXIT_OK and any("--profile lab" in text for text in files.values())

    real_ensure = kit_console.ensure

    def ensure(plug_in, url, **kw):
        info = {"contract": kit_console.CONTRACT, "version": "test", "plugins_dir": str(tmp_path / "plugins")}
        return real_ensure(plug_in, url, fetch=lambda u: info, start=None, plugins_dir=str(tmp_path / "plugins"), **kw)
    monkeypatch.setattr(kit_console, "ensure", ensure)
    code, out, _ = run(["install", "--profile", "lab", "--console-url", "http://127.0.0.1:9", "--json"], sample.aws)
    doc = json.loads(out)
    assert code == EXIT_OK and "--profile lab" in json.dumps(doc["service_unit"])


def test_install_with_no_console_fails_plainly(sample, monkeypatch):
    def no_console(url):
        raise kit_console.ConsoleError("no console answers there")
    monkeypatch.setattr(kit_console, "console_url", no_console)
    code, out, _ = run(["install", "--json"], sample.aws)
    doc = json.loads(out)
    assert code == EXIT_FAILED and doc["error"] == "console" and doc["message"] == "no console answers there"
    code, _, err = run(["install"], sample.aws)
    assert code == EXIT_FAILED and "no console answers there" in err


# ------------------------------------------------------------ setup

def test_setup_with_an_account_id_and_apply_is_refused(setup_settings):
    code, out, _ = run(["setup", "--account-id", ACCOUNT, "--apply", "--json"], AccountAws())
    doc = json.loads(out)
    assert code == EXIT_FAILED and doc["error"] == "aws" and "--account-id" in doc["message"]


def test_setup_that_cannot_read_what_is_there_says_sign_in(setup_settings, monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("read failed")
    monkeypatch.setattr(cli, "plan_setup", broken)
    code, out, _ = run(["setup", "--json"], AccountAws())
    doc = json.loads(out)
    assert code == EXIT_FAILED and doc["error"] == "aws" and "Could not read what is there" in doc["message"]


def test_setup_apply_then_nothing_to_make(setup_settings):
    aws = AccountAws()
    code, out, _ = run(["setup", "--apply"], aws)
    assert code == EXIT_OK and "Result: done." in out and aws.made
    code, out, _ = run(["setup"], aws)
    assert code == EXIT_OK and "Nothing to make: everything is there." in out and "Dry run" not in out
    kept = State(setup_settings.state_dir)._read(console_settings.ROLE_CHECK_FILE)
    assert kept["exists"] is True and kept["adds"] == [] and kept["drops"] == []


def test_setup_goes_on_when_the_role_line_cannot_be_kept(setup_settings, monkeypatch):
    def unwritable(*a, **k):
        raise OSError("read-only folder")
    monkeypatch.setattr(console_settings, "save_role_check", unwritable)
    code, out, _ = run(["setup", "--apply", "--json"], AccountAws())
    assert code == EXIT_OK and json.loads(out)["status"] == "done"


def test_setup_apply_with_parts_it_will_not_touch_exits_1(setup_settings):
    aws = AccountAws()
    for i in range(MANY_BUCKETS):
        aws.buckets[f"b{i:04d}"] = {"owner": ACCOUNT, "region": "us-east-1",
                                    "tags": {"ManagedBy": setup_settings.managed_by}, "policy": None}
    code, out, _ = run(["setup", "--json"], aws)
    assert code == EXIT_OK and json.loads(out)["plan"]["refused"]           # a dry run is not a failure
    code, out, _ = run(["setup", "--apply"], aws)
    assert code == EXIT_FAILED and "Will not touch:" in out and "Result: done." in out


# ------------------------------------------------------------ owners, regions

def test_owners_with_none_known_says_where_to_name_them(no_aws, tmp_path):
    toml = tmp_path / "s.toml"
    toml.write_text(f'state_dir = "{tmp_path}"\n')
    code, out, _ = run(["owners", "--settings", str(toml)])
    assert code == EXIT_OK and out.startswith("No known owners yet")


def test_owners_note_a_failed_directory_read(no_aws, tmp_path):
    toml = tmp_path / "s.toml"
    toml.write_text(f'state_dir = "{tmp_path}"\nowner_directory = "identity-center"\n'
                    '[owner_groups]\nsales = "Sales team"\n')
    # The kept list after a failed read (tried just now, so it is not read again; no AWS is given anyway).
    state = State(str(tmp_path))
    state._write(D.DIRECTORY_FILE, {"people": {}, "groups": {}, "tried": iso(state.clock()),
                                    "error": "could not read Identity Center"})
    code, out, _ = run(["owners", "--settings", str(toml)])
    assert code == EXIT_OK
    assert out.startswith("Note: could not read Identity Center; showing the list from never.")
    code, out, _ = run(["owners", "--settings", str(toml), "--json"])
    assert code == EXIT_OK and json.loads(out)[0]["value"] == "sales"   # JSON stays a plain list


def test_regions_text_marks_a_region_kept_only_for_existing_buckets(no_aws, tmp_path):
    toml = tmp_path / "s.toml"
    toml.write_text('regions = ["us-east-1"]\n[kms_keys]\n"eu-west-1" = "arn:aws:kms:eu-west-1:111122223333:alias/old"\n')
    code, out, _ = run(["regions", "--settings", str(toml)])
    assert code == EXIT_OK
    assert "eu-west-1\n  not offered for new buckets (named in the settings for existing ones)" in out
    assert "us-east-1 (default)" in out


def test_setup_incomplete_alias_listing_explains_stop(setup_settings, monkeypatch):
    from test_setup_coverage import _Client

    monkeypatch.setattr(_Client, "_kms_list_aliases", lambda self: {"Truncated": True})
    aws = AccountAws()
    code, out, _ = run(["setup", "--kms", "--apply", "--json"], aws)
    assert code == EXIT_FAILED and not aws.made
    assert "encryption keys in us-east-1" in json.loads(out)["message"]
