"""Every tw-s3 dry run on made-up readings: nothing is changed (no AWS write of any service, no file in the state
folder or home), the plan is printed (its checksum, every call numbered, the dry-run line or "nothing to do"),
--json says the same, --confirm without --apply is still a dry run, --plan-file saves exactly the plan shown and
nothing on a refusal, a plan applied once is nothing to do the second time, refusals and AWS errors change nothing.
Stand-in AWS answers only: the sample's made-up account behind a recorder, boto3 and the network refused."""

from __future__ import annotations

import hashlib
import io
import json
import re
import socket
from pathlib import Path
from typing import Any

import pytest
import tidewater_s3.cli as cli
from conftest import typed_in
from botocore.exceptions import ClientError
from tidewater_s3.cli import EXIT_DIFFERS, EXIT_FAILED, EXIT_OK, main
from tidewater_s3.plan import Plan
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings

ACCOUNT = "111122223333"                 # the sample's made-up account
B = "chen-li-dev-use1-a9r4"              # managed, us-east-1, no CORS, tiering, inventory, limit or grants
CRM = "crm-prod-use1-k3x9"               # managed, with a grant
EMPTYING = "campaigns-qa-use1-m4q1"      # managed, S3 is emptying it
LOCKED = "ledger-prod-use1-f2a8"         # managed, object lock on
UNMANAGED = "old-website-backup-2019"    # not managed
SQS = f"arn:aws:sqs:us-east-1:{ACCOUNT}:made-up"
ROLE = f"arn:aws:iam::{ACCOUNT}:role/made-up"
READS = ("get_", "list_", "head_", "describe_")


# ------------------------------------------------------------ the stand-in account, recorded

class Recorded:
    """Wraps a stand-in client: every call is kept as (service, method)."""

    def __init__(self, client: Any, service: str, log: list[tuple[str, str]]) -> None:
        self._client, self._service, self._log = client, service, log

    def __getattr__(self, name: str) -> Any:
        value = getattr(self._client, name)
        if not callable(value) or name == "get_paginator":
            return value

        def call(*a: Any, **k: Any) -> Any:
            self._log.append((self._service, name))
            return value(*a, **k)
        return call


def record(aws: Any, log: list[tuple[str, str]]) -> Any:
    """Every client of the sample comes from aws.client (s3 and cloudwatch too), so that one is recorded."""
    client = aws.client
    aws.client = lambda service, region: Recorded(client(service, region), service, log)
    return aws


def writes(log: list[tuple[str, str]]) -> list[tuple[str, str]]:
    return [c for c in log if not c[1].startswith(READS)]


def files(*folders: Path) -> dict[str, str]:
    return {str(p): hashlib.sha256(p.read_bytes()).hexdigest()
            for f in folders if f.exists() for p in sorted(f.rglob("*")) if p.is_file()}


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


class World:
    def __init__(self, sm: Sample, home: Path, state: Path) -> None:
        self.sm, self.home, self.state = sm, home, state
        self.log: list[tuple[str, str]] = []
        self.aws = record(sm.aws, self.log)

    def run(self, argv: list[str], typed: str = "") -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        code = main(argv, aws=self.aws, out=out, err=err, inp=typed_in(typed))
        return code, out.getvalue(), err.getvalue()

    def dry(self, argv: list[str], typed: str = "") -> tuple[int, str, str]:
        """Runs a command that must change nothing: no AWS write, no file in the state folder or home."""
        self.log.clear()
        before = files(self.state, self.home)
        result = self.run(argv, typed)
        assert writes(self.log) == [], (argv, writes(self.log))
        assert files(self.state, self.home) == before, argv
        return result

    def buckets(self) -> list[str]:
        return sorted(b["Name"] for b in self.sm.aws.s3("us-east-1").list_buckets()["Buckets"])


@pytest.fixture
def world(no_aws, monkeypatch, tmp_path):
    home = Path(str(tmp_path / "home"))
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    sm = Sample(Settings(token_file=str(tmp_path / "console.token"), tag_rules_file=str(tmp_path / "tags.toml")),
                folder=tmp_path / "state")
    monkeypatch.setattr(cli.LAST_GOOD, "load", lambda path=None, **k: (sm.settings, "", []))
    yield World(sm, home, tmp_path / "state")
    sm.close()


# ------------------------------------------------------------ what a dry run prints

def numbered(out: str) -> list[str]:
    return [line for line in out.splitlines() if re.match(r"  \d+\. ", line)]


def assert_printed(out: str, doc: dict[str, Any]) -> None:
    """The text shows the JSON's plan: its checksum, each call in order, and either the dry-run line or no calls."""
    plan = doc["plan"]
    assert f"Plan {plan['checksum']}" in out
    assert [line.split(". ", 1)[1].split(":", 1)[0] for line in numbered(out)] == [c["operation"] for c in plan["calls"]]
    if plan["calls"]:
        assert doc["status"] == "planned"
        assert "Details, the exact AWS calls in order:" in out and "Dry run: nothing was changed in AWS." in out
        assert "What this plan does:" in out
        assert "Calls: none" not in out and "Nothing to do" not in out
    else:
        assert doc["status"] == "nothing to do"
        assert "Calls: none, nothing to do." in out and "Details, the exact AWS calls" not in out
        assert "Dry run" not in out and "typed back" not in out
        assert any(n.startswith("Nothing to do") for n in plan["notes"]), plan["notes"]
    for note in plan["notes"]:
        assert f"Note: {note}" in out


PER_BUCKET = [["empty"], ["empty", "--stop"], ["inventory", "daily"], ["inventory", "weekly", "--versions", "all"],
              ["inventory", "off"], ["backup", "weekly"], ["backup", "off"], ["change"],
              ["change", "--retention", "30"], ["change", "--add-folder", "raw"], ["change", "--owner", "sales"],
              ["change", "--sensitivity", "confidential"], ["cors", "upload", "https://a.example"],
              ["cors", "read-upload", "https://a.example", "https://b.example"], ["cors", "off"],
              ["cors", "read", "*"], ["tiering", "on", "--archive", "120"], ["tiering", "on", "--deep", "200",
                                                                            "--folder", "raw"],
              ["tiering", "off"], ["limit", "5"], ["limit", "off"], ["grant", ROLE, "read"],
              ["grant", ROLE, "write", "--folder", "raw"], ["revoke", ROLE, "read"],
              ["notify", "created", SQS], ["lock", "governance", "--lock-days", "30"],
              ["storage", "ia"], ["storage", "smart"], ["storage", "--old-version-days", "30"],
              ["replicate", "ledger-prod-use1-f2a8"], ["adopt", "--owner", "sales", "--purpose", "web",
                                                       "--environment", "dev", "--sensitivity", "internal",
                                                       "--retention", "365"]]


def test_every_plan_command_on_every_bucket_changes_nothing_and_prints_its_plan(world):
    """Text and --json, on all thirteen made-up buckets: no write of any service, no file, the plan printed."""
    seen: dict[str, set[int]] = {}
    for name in world.buckets():
        for tail in PER_BUCKET:
            argv = [tail[0], name, *tail[1:]]
            code, out, err = world.dry([*argv, "--details"])
            jcode, jout, jerr = world.dry([*argv, "--json"])
            doc = json.loads(jout)
            assert jcode == code and jerr == "", argv
            seen.setdefault(" ".join(tail), set()).add(code)
            if code == EXIT_OK:
                assert err == "", argv
                assert_printed(out, doc)
            else:
                assert code == EXIT_FAILED and out == "" and err.startswith(("Refused: ", "Error (")), (argv, err)
                assert doc["status"] == "error" and "plan" not in doc
    # every command planned somewhere, and was refused somewhere (an unmanaged bucket at least)
    # any origin needs a setting the sample leaves off; no sample bucket has this made-up role's grant to revoke
    assert [t for t, codes in seen.items() if EXIT_OK not in codes] == ["cors read *", f"revoke {ROLE} read"], seen
    assert all(EXIT_FAILED in codes for codes in seen.values()), seen


def test_confirm_without_apply_is_still_a_dry_run(world):
    """--confirm with the right name, as for a real apply, changes nothing without --apply."""
    for tail in (["empty"], ["backup", "off"], ["cors", "read", "https://a.example"], ["tiering", "on", "--archive",
                 "120"], ["lock", "governance", "--lock-days", "30"], ["storage", "glacier"], ["notify", "created", SQS],
                 ["replicate", "ledger-prod-use1-f2a8"], ["change", "--transition", "STANDARD_IA:30"]):
        argv = [tail[0], B, *tail[1:], "--confirm", B]
        code, out, err = world.dry(argv)
        assert code in (EXIT_OK, EXIT_FAILED), (argv, err)
        if code == EXIT_OK:
            assert "Result:" not in out, argv
            assert "Dry run: nothing was changed in AWS." in out or "Calls: none, nothing to do." in out, argv


@pytest.mark.parametrize("tail, how", [
    (["inventory", "daily"], "Add --apply to make it."),
    (["limit", "5"], "Add --apply to make it."),
    (["empty"], "Add --apply and --confirm with the bucket name."),
    (["tiering", "on", "--archive", "120"], "Add --apply and --confirm with the bucket name."),
    (["lock", "governance", "--lock-days", "30"], "Add --apply and --confirm with the bucket name."),
    (["notify", "created", SQS], "Add --apply to make it."),
])
def test_the_dry_run_line_says_what_applying_needs(world, tail, how, tmp_path):
    code, out, _ = world.dry([tail[0], B, *tail[1:]])
    assert code == EXIT_OK and out.rstrip().endswith(f"Dry run: nothing was changed in AWS. {how}")
    if "--confirm" in how:      # saved to a file, it is applied with tw-s3 apply and the name
        f = str(tmp_path / "p.json")
        code, out, _ = world.run([tail[0], B, *tail[1:], "--plan-file", f])
        assert code == EXIT_OK and "Apply with --confirm and the bucket name." in out


# ------------------------------------------------------------ --plan-file

@pytest.mark.parametrize("tail", [["inventory", "daily"], ["cors", "upload", "https://a.example"], ["limit", "5"],
                                  ["tiering", "on", "--archive", "120"], ["grant", ROLE, "read"],
                                  ["notify", "created", SQS], ["change", "--retention", "30"], ["empty"],
                                  ["storage", "--old-version-days", "30"]])
def test_a_saved_plan_is_the_plan_shown_and_apply_makes_exactly_its_calls(world, tmp_path, tail):
    f = tmp_path / "plan.json"
    world.log.clear()
    code, out, _ = world.run([tail[0], B, *tail[1:], "--plan-file", str(f), "--json"])
    assert code == EXIT_OK and writes(world.log) == []
    doc = json.loads(out)
    saved = Plan.read(str(f))
    assert saved.checksum == doc["plan"]["checksum"] and doc["plan_file"] == str(f)
    assert [c.operation for c in saved.calls] == [c["operation"] for c in doc["plan"]["calls"]]
    world.log.clear()
    code, out, err = world.run(["apply", str(f), "--confirm", B])
    assert code == EXIT_OK, err
    made = [m for _, m in writes(world.log)]
    wanted = [re.sub(r"(?<!^)([A-Z])", r"_\1", c.operation).lower() for c in saved.calls]
    assert made == wanted
    # applied once, the same dry run is nothing to do
    code, out, _ = world.dry([tail[0], B, *tail[1:]])
    assert code == EXIT_OK and "Calls: none, nothing to do." in out


@pytest.mark.parametrize("tail", [["cors", "read", "*"], ["limit", "0"], ["lock", "governance", "--lock-days", "30"],
                                  ["tiering", "on", "--archive", "10"], ["empty", "--stop"]])
def test_a_refused_plan_saves_no_file(world, tmp_path, tail):
    f = tmp_path / "plan.json"
    code, out, err = world.dry([tail[0], LOCKED, *tail[1:], "--plan-file", str(f)])
    assert code in (EXIT_FAILED, 2) and not f.exists()


def test_new_with_a_plan_file_saves_it_and_reads_only(world, tmp_path):
    f = tmp_path / "new.json"
    code, out, err = world.run(["new", "--owner", "sales", "--project", "crm", "--environment", "dev",
                                "--sensitivity", "internal", "--retention", "365", "--plan-file", str(f)])
    assert code == EXIT_OK and writes(world.log) == []
    assert f"Nothing has been made yet. The plan is saved in {f}. To make it: tw-s3 apply {f}\n" in out
    assert "is new each run" not in out    # the file keeps the name
    assert Plan.read(str(f)).bucket in out


def test_new_offline_dry_run_reaches_nothing_and_keeps_the_account_out(no_aws, tmp_path, monkeypatch):
    monkeypatch.setattr(cli.LAST_GOOD, "load", lambda path=None, **k: (Settings(), "", []))
    out, err = io.StringIO(), io.StringIO()
    code = main(["new", "--owner", "sales", "--project", "crm", "--environment", "dev", "--sensitivity", "internal",
                 "--retention", "365", "--offline", "--json"], out=out, err=err)
    doc = json.loads(out.getvalue())
    assert code == EXIT_OK and doc["status"] == "planned" and "<account-id>" in json.dumps(doc["plan"])
    out = io.StringIO()
    code = main(["new", "--owner", "sales", "--project", "crm", "--environment", "dev", "--sensitivity", "internal",
                 "--retention", "365", "--offline", "--apply"], out=out, err=err)
    assert code == EXIT_FAILED and "--apply needs AWS; leave out --offline" in err.getvalue()


# ------------------------------------------------------------ twice: nothing to do the second time

TWICE = [["inventory", "daily"], ["backup", "weekly"], ["cors", "upload", "https://a.example"],
         ["tiering", "on", "--archive", "120"], ["tiering", "on", "--deep", "200", "--folder", "raw"],
         ["limit", "5"], ["grant", ROLE, "read"], ["notify", "created", SQS], ["storage", "--old-version-days", "30"],
         ["replicate", CRM], ["empty"], ["change", "--add-folder", "raw"], ["change", "--owner", "sales"],
         ["change", "--sensitivity", "confidential"]]


@pytest.mark.parametrize("tail", TWICE, ids=lambda t: " ".join(t)[:30])
def test_applied_once_the_same_dry_run_is_nothing_to_do(world, tail):
    argv = [tail[0], B, *tail[1:]]
    takes_confirm = tail[0] not in ("grant", "revoke", "inventory", "limit")
    code, out, err = world.run([*argv, "--apply", *(["--confirm", B] if takes_confirm else [])])
    assert code == EXIT_OK, err
    code, out, err = world.dry(argv)
    jcode, jout, _ = world.dry([*argv, "--json"])
    assert code == jcode == EXIT_OK
    doc = json.loads(jout)
    assert doc["plan"]["calls"] == []
    assert_printed(out, doc)
    # and an --apply of it makes nothing
    code, out, err = world.dry([*argv, "--apply", *(["--confirm", B] if takes_confirm else [])])
    assert code == EXIT_OK and "Calls: none, nothing to do." in out


@pytest.mark.parametrize("tail, words", [
    (["cors", "off"], "Nothing to do: CORS is already off."),
    (["tiering", "off"], "Nothing to do: archive tiers are already off for the bucket."),
    (["tiering", "off", "--folder", "raw"], "Nothing to do: archive tiers are already off for folder raw/."),
    (["inventory", "off"], "Nothing to do: this tool's inventory report is already off."),
    (["backup", "off"], "Nothing to do: backups are already as asked."),
    (["limit", "off"], "Nothing to do: it has no size limit of its own; "),
])
def test_off_when_already_off_is_nothing_to_do_and_says_nothing_else(world, tail, words):
    """Was: cors off said "Browsers can no longer reach the bucket", tiering off "Objects already archived stay
    archived", inventory off "No new reports are written", and limit off was refused."""
    code, out, err = world.dry([tail[0], B, *tail[1:]])
    assert code == EXIT_OK, err
    assert f"Note: {words}" in out and "Calls: none, nothing to do." in out
    for misleading in ("can no longer reach", "stay archived", "No new reports", "goes;", "PutBucketTagging"):
        assert misleading not in out, (tail, misleading)


def test_the_same_cors_tiering_and_limit_again_never_ask_for_the_name(world):
    world.run(["cors", B, "read", "*", "--apply", "--confirm", B])   # refused: needs the setting
    for tail in (["tiering", "on", "--archive", "120"], ["limit", "7"]):
        world.run([tail[0], B, *tail[1:], "--apply", "--confirm", B] if tail[0] == "tiering"
                  else [tail[0], B, *tail[1:], "--apply"])
        code, out, _ = world.dry([tail[0], B, *tail[1:]])
        assert code == EXIT_OK and "typed back" not in out and "Only the bucket's tags change" not in out
    assert "Nothing to do: its size limit is already 7 GB." in out


# ------------------------------------------------------------ refusals change nothing

@pytest.mark.parametrize("argv, words", [
    (["adopt", CRM, "--owner", "sales", "--purpose", "web", "--environment", "dev", "--sensitivity", "internal",
      "--retention", "365"], "this tool already manages it"),
    (["lock", LOCKED, "governance", "--lock-days", "30"], "object lock is already on"),
    (["change", EMPTYING, "--retention", "30"], "stop emptying first"),
    (["empty", B, "--stop"], "it is not being emptied"),
    (["delete", UNMANAGED, "--plan-file", "x.json"], "deletes only buckets it manages"),
    (["delete", B, "--json"], "it is not empty"),
    (["cors", B, "read", "*"], "any origin (*) needs the setting cors_any_origin"),
    (["grant", B, "chen-li", "read"], "use a role or user ARN or an account number"),
    (["limit", B, "0"], "whole GB from 1 to"),
    (["storage", B, "ia"], "objects expire after 30 days, so they cannot move after 30"),
])
def test_refusals_say_why_and_change_nothing(world, argv, words, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    code, out, err = world.dry(argv)
    assert code == EXIT_FAILED and words in (out + err), (out, err)
    assert not (tmp_path / "x.json").exists()


def test_adopt_of_a_managed_bucket_with_grants_says_it_is_managed_not_unmanaged(world):
    """Was: "grants: reserved access tags on unmanaged bucket" for a bucket this tool manages."""
    code, _, err = world.dry(["adopt", CRM, "--owner", "sales", "--purpose", "web", "--environment", "dev",
                              "--sensitivity", "internal", "--retention", "365"])
    assert code == EXIT_FAILED and "already manages it" in err and "unmanaged" not in err


def test_delete_asks_for_the_name_and_stops_on_enter(world, tmp_path):
    """A bucket made empty for the test: delete shows the plan, asks, and Enter changes nothing."""
    code, out, err = world.run(["new", "--owner", "sales", "--project", "crm", "--environment", "qa",
                                "--sensitivity", "internal", "--retention", "30", "--apply"])
    assert code == EXIT_OK, err
    made = next(b for b in world.buckets() if b.startswith("crm-qa-"))
    code, out, err = world.dry(["delete", made, "--details"], typed="\n")
    assert code == EXIT_FAILED and "Stopped: nothing was deleted." in out
    assert f"Type the bucket name to delete it ({made})" in err and "DeleteBucket" in out
    code, out, err = world.dry(["delete", made], typed="not-it\n")
    assert code != EXIT_OK and "DeleteBucket: ok" not in out
    code, out, err = world.dry(["delete", made, "--json"])
    assert code == EXIT_FAILED and f"with --json, give --confirm {made}" in out
    f = tmp_path / "delete.json"
    code, out, _ = world.run(["delete", made, "--plan-file", str(f)])   # the plan file is the one thing written
    assert writes(world.log) == []
    assert code == EXIT_OK and f.exists() and "Apply with --confirm and the bucket name." in out
    assert made in world.buckets()


def test_an_aws_refusal_while_planning_changes_nothing(world, monkeypatch):
    real = world.sm.aws.s3

    class Refusing:
        def __init__(self, client):
            self._client = client

        def __getattr__(self, name):
            if name == "get_bucket_tagging":
                def refuse(**kw):
                    raise ClientError({"Error": {"Code": "AccessDenied", "Message": "made up"}}, "GetBucketTagging")
                return refuse
            return getattr(self._client, name)
    world.aws.s3 = lambda region: Refusing(real(region))
    for tail in (["cors", "upload", "https://a.example"], ["limit", "5"], ["empty"], ["change", "--retention", "30"],
                 ["inventory", "daily"], ["tiering", "off"]):
        code, out, err = world.dry([tail[0], B, *tail[1:]])
        assert code == EXIT_FAILED and "Nothing was changed" in err and "missing a permission" in err, (tail, err)


# ------------------------------------------------------------ reads only: check --fix-plan and setup --offline

def test_check_fix_plan_reads_only_and_keeps_nothing_without_save(world, tmp_path):
    code, out, err = world.dry(["check", "--fix-plan", "--details"])
    assert code == EXIT_DIFFERS and "1. PutBucketVersioning: Switch versioning on" in out   # shown, not made
    d = tmp_path / "plans"
    code, out, err = world.run(["check", "--fix-plan", "--plan-dir", str(d)])
    assert writes(world.log) == [] and any(d.iterdir())
    for f in d.iterdir():
        assert Plan.read(str(f)).action == "fix"


def test_setup_offline_dry_run_reaches_nothing_and_writes_nothing(no_aws, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(cli.LAST_GOOD, "load", lambda path=None, **k: (Settings(state_dir=str(tmp_path / "state")), "", []))
    for extra in ([], ["--kms", "--log-buckets"]):
        out, err = io.StringIO(), io.StringIO()
        before = files(tmp_path)
        code = main(["setup", "--offline", *extra], out=out, err=err)
        assert code == EXIT_OK and "Dry run: nothing was changed. Add --apply to make it." in out.getvalue()
        assert files(tmp_path) == before
