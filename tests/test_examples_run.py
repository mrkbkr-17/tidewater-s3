"""Every command example in README.md, DEMO.md and examples/ runs, offline, and prints what the docs show.

README: each tw-s3 line in a fenced block (not the help syntax list, which tests/test_help_drift.py keeps) is listed
in EXAMPLES below with the exact commands that stand for it, placeholders filled in with the sample's made-up
buckets; a new example without an entry fails the test. They run in one sample-mode account (tw-s3 serve --sample's
made-up data), in order, so a plan file made by one is applied by the next. DEMO.md: every step of examples/demo.sh
is run in-process with the demo's own settings and its output compared with DEMO.md, line for line. examples/: the
timer and cron files match what tw-s3 schedule writes.

No AWS: boto3 sessions and clients fail the test, the network is refused, a console is faked.
"""

from __future__ import annotations

import io
import json
import os
import re
import shlex
import socket
import subprocess
from pathlib import Path

import pytest
import tidewater_s3.cli as cli
from conftest import typed_in
from tidewater_s3 import __version__
from tidewater_s3 import many as MANY
from tidewater_s3.cli import main
from tidewater_s3.sample import SAMPLE_TABLE_BUCKET, Sample
from tidewater_s3.settings import Settings, load_settings
from tidewater_s3.state import State
from tidewater_s3.web import BucketsTool, S3Service, openapi_doc
from tidewater_toolkit import console as kit_console

ROOT = Path(__file__).resolve().parents[1]
FENCE = re.compile(r"^(\x60\x60\x60|~~~)(\w*)\n(.*?)^\1", re.M | re.S)

B = "crm-prod-use1-k3x9"          # a managed sample bucket (us-east-1)
EU = "ledger-prod-euw1-r6d3"      # another, in eu-west-1 (a replication target)
LOOSE = "old-website-backup-2019"  # made elsewhere: adopt brings it in
EMPTIED = "campaigns-qa-use1-m4q1"  # a managed sample bucket the examples empty
ROLE = "arn:aws:iam::111122223333:role/reports"
QUEUE = "arn:aws:sqs:us-east-1:111122223333:incoming"
NEW = "new --owner sales --project crm --environment dev --sensitivity internal --retention standard"

OK = {0}
# README example (as written, comment and spacing dropped) -> the commands that stand for it, in sample mode.
# A command is (argv, exit codes it may end with, typed confirmation).
HOME_NEW = ("new --profile home --owner me --environment dev --sensitivity internal "
            "--plan-file first.json")
EXPRESS_NEW = ("new --offline --kind express --zone use1-az4 --name example-cache --owner example "
               "--environment dev --sensitivity internal --retention 30")
EXAMPLES: dict[str, list[tuple[str, set[int], str]]] = {
    f"tw-s3 {EXPRESS_NEW}": [(EXPRESS_NEW, OK, "")],
    "tw-s3 export example-project --out main.tf.json": [(f"export {B} --out main.tf.json", OK, "")],
    "tw-s3 export --plan-file plan.json --format cloudformation --out template.json": [
        ("export --plan-file first.json --format cloudformation --out template.json", OK, "")],
    "tw-s3 export --all --format terraform --out modules": [("export --all --format terraform --out modules", OK, "")],
    "tw-s3 export example-project --format tofu --out main.tf.json": [(f"export {B} --format tofu --out other.tf.json", OK, "")],
    "tw-s3 setup --kms --log-buckets --profile home": [("setup --kms --log-buckets --offline --profile home", OK, "")],
    "tw-s3 setup --kms --log-buckets --profile home --apply": [
        ("setup --kms --log-buckets --offline --profile home", OK, "")],
    f"tw-s3 {HOME_NEW}": [(HOME_NEW, OK, "")],
    "tw-s3 apply first.json --profile home": [("apply first.json --profile home", OK, "")],
    "tw-s3 doctor --profile home": [("doctor --profile home", OK, "")],
    "tw-s3 delete NAME --profile home": [
        (NEW + " --name first-steps-bucket --apply", OK, ""),
        ("delete first-steps-bucket --profile home", OK, "first-steps-bucket")],
    "tw-s3 setup --offline": [("setup --offline", OK, "")],
    "tw-s3 --version": [("--version", OK, "")],
    "tw-s3 setup --kms --log-buckets": [("setup --kms --log-buckets --offline", OK, "")],
    # --apply needs AWS (it reads the account first): offline, the dry run of the same setup stands for it.
    "tw-s3 setup --kms --log-buckets --apply": [("setup --kms --log-buckets --offline", OK, "")],
    "tw-s3 install": [("install", OK, "")],
    # 1: something is missing (a machine with no AWS CLI, as the sign-in is left out).
    "tw-s3 doctor": [("doctor", OK, "")],
    "tw-s3 doctor [--offline]": [("doctor", OK, ""), ("doctor --offline", {0, 1}, "")],
    "tw-s3 uninstall": [("uninstall", OK, "")],
    "tw-s3 uninstall --json": [("uninstall --json", OK, "")],
    "tw-s3 uninstall --account-id ACCOUNT": [("uninstall --account-id 111122223333", OK, "")],
    "tw-s3 uninstall --stays-in-aws": [("uninstall --stays-in-aws", OK, "")],
    "tw-s3 uninstall [--account-id ACCOUNT] [--stays-in-aws]": [
        ("uninstall", OK, ""), ("uninstall --account-id 111122223333", OK, ""), ("uninstall --stays-in-aws", OK, "")],
    "tw-s3 install --apply --dir units": [("install --apply --dir units", OK, "")],
    "tw-s3 serve": [("serve", OK, "")],
    f"tw-s3 {NEW}": [(NEW, OK, ""), (NEW + " --offline", OK, "")],
    "tw-s3 new ... --personal": [(NEW.replace("--project crm", "--personal").replace("sales", "ana-ruiz"), OK, "")],
    'tw-s3 new ... --description "Nightly CRM exports"': [(NEW + ' --description "Nightly CRM exports"', OK, "")],
    "tw-s3 new ... --code a7f3": [(NEW + " --code a7f3", OK, "")],
    "tw-s3 new ... --folder landing=30 --folder curated": [(NEW + " --folder landing=30 --folder curated", OK, "")],
    "tw-s3 new ... --layout lake": [(NEW + " --layout lake", OK, "")],
    "tw-s3 new ... --name my-own-bucket": [(NEW + " --name my-own-bucket", OK, "")],
    "tw-s3 new ... --object-lock [--lock-days 30]": [(NEW + " --object-lock", OK, ""),
                                                     (NEW + " --object-lock --lock-days 30", OK, "")],
    "tw-s3 new ... --plan-file plan.json": [(NEW + " --code a7f3 --plan-file plan.json", OK, "")],
    "tw-s3 apply plan.json [--resume]": [("apply plan.json", OK, ""), ("apply plan.json --resume", OK, "")],
    # UNDO_FILE: the newest undo file (its name holds the time); the limit's here.
    "tw-s3 undo FILE [--apply]": [(f"limit {B} 700 --apply", OK, ""), ("undo UNDO_FILE", OK, ""),
                                  ("undo UNDO_FILE --apply", OK, "")],
    "tw-s3 change NAME --retention 90 --add-folder exports=7 --tag Team=blue": [
        (f"change {B} --retention 90 --add-folder exports=7 --tag Team=blue", OK, "")],
    "tw-s3 grant NAME PRINCIPAL MODE [--folder PATH] [--plan-file FILE]": [
        (f"grant {B} {ROLE} read", OK, ""), (f"grant {B} {ROLE} read --folder data/in --plan-file grant.json", OK, ""),
        ("apply grant.json", OK, "")],
    "tw-s3 revoke NAME PRINCIPAL MODE [--folder PATH] [--plan-file FILE]": [
        (f"revoke {B} {ROLE} read --folder data/in", OK, ""),
        (f"revoke {B} {ROLE} read --folder data/in --plan-file revoke.json", OK, "")],
    "tw-s3 adopt NAME --owner ... [--project P | --personal] --environment ... --sensitivity ... --retention ...": [
        (f"adopt {LOOSE} --owner sales --project web --environment prod --sensitivity internal --retention standard",
         OK, ""),
        (f"adopt {LOOSE} --owner ana-ruiz --personal --environment prod --sensitivity internal --retention standard",
         OK, "")],
    # Delete takes an empty bucket: one made here first; the name is typed back.
    "tw-s3 stop-managing NAME": [(f"stop-managing {EMPTIED}", OK, "")],
    "tw-s3 delete NAME": [(NEW + " --name my-own-bucket --apply", OK, ""),
                          ("delete my-own-bucket", OK, "my-own-bucket")],
    # Stop needs a bucket being emptied: EMPTIED is emptied first (name typed back).
    "tw-s3 empty NAME [--stop]": [(f"empty {B}", OK, ""), (f"empty {EMPTIED} --apply --confirm {EMPTIED}", OK, ""),
                                  (f"empty {EMPTIED} --stop", OK, "")],
    # Off needs a limit of its own: one is set first.
    "tw-s3 limit NAME GB|off": [(f"limit {B} 500", OK, ""), (f"limit {B} 500 --apply", OK, ""),
                                (f"limit {B} off", OK, "")],
    "tw-s3 sizes": [("sizes", OK, "")],
    "tw-s3 owners [--refresh]": [("owners", OK, ""), ("owners --refresh", OK, "")],
    "tw-s3 change NAME --owner ana-ruiz": [(f"change {B} --owner ana-ruiz", OK, "")],
    "tw-s3 backup NAME daily|weekly|monthly|off [--days 35]": [
        (f"backup {B} {p}", OK, "") for p in ("daily", "weekly", "monthly", "off")] + [
        (f"backup {B} daily --days 35", OK, "")],
    "tw-s3 replicate NAME DEST|off [--folder F] [--existing]": [
        (f"replicate {B} {EU}", OK, ""), (f"replicate {B} {EU} --folder raw --existing", OK, ""),
        (f"replicate {B} off", OK, "")],
    "tw-s3 notify NAME created TARGET": [(f"notify {B} created {QUEUE}", OK, "")],
    "tw-s3 cors NAME read ORIGIN": [(f"cors {B} read https://app.example.com", OK, ""), (f"cors {B}", OK, "")],
    "tw-s3 scan NAME on --folder incoming": [(f"scan {B} on --folder incoming", OK, "")],
    "tw-s3 network NAME only --vpce vpce-0a1b2c3d4e5f60718": [
        (f"network {B} only --vpce vpce-0a1b2c3d4e5f60718", OK, ""), (f"network {B}", OK, "")],
    "tw-s3 access-point NAME add analysts --folder reports/": [(f"access-point {B} add analysts --folder reports/", OK, ""),
                                                             (f"access-point {B} list", OK, "")],
    "tw-s3 tables new sales-lake --owner sales --environment prod --sensitivity internal": [
        ("tables new sales-lake --owner sales --environment prod --sensitivity internal --apply", OK, ""),
        ("tables list", OK, ""), ("tables show sales-lake", OK, ""), ("tables namespace sales-lake add orders --apply", OK, ""),
        ("tables maintenance sales-lake off --apply", OK, ""),
        ("tables analytics on --region eu-west-1 --apply --confirm s3tablescatalog", OK, ""),
        ("tables delete sales-lake --apply --confirm sales-lake", OK, "")],
    "tw-s3 storage NAME": [(f"storage {B}", OK, "")],
    "tw-s3 tiering NAME on": [(f"tiering {B} on", OK, "")],
    "tw-s3 inventory NAME weekly": [(f"inventory {B} weekly", OK, "")],
    "tw-s3 lock NAME --lock-days 30": [(f"lock {B} --lock-days 30", OK, "")],
    "tw-s3 copy-jobs NAME": [(f"copy-jobs {B}", OK, "")],
    "tw-s3 who NAME": [(f"who {B}", OK, "")],
    # Files (plan G1) on the own sign-in: --sample stands for it with made-up files (no AWS, no profile read).
    "tw-s3 files example-bucket --replication": [(f"files {B} --replication --sample", OK, "")],
    f"tw-s3 files {B} reports/ --profile me": [(f"files {B} reports/ --profile me --sample", OK, "")],
    f"tw-s3 get {B} reports/2026-11.csv --profile me": [(f"get {B} reports/2026-11.csv --profile me --sample", OK, "")],
    f"tw-s3 put {B} ./notes.md notes/ --profile me": [(f"put {B} ./2026-11.csv notes/ --profile me --sample", OK, "")],
    f"tw-s3 uploads {B} --profile me": [(f"uploads {B} --profile me --sample", OK, "")],
    f"tw-s3 old-versions {B} --profile me": [(f"old-versions {B} --profile me --sample", OK, "")],
    f"tw-s3 versions {B} notes/plan.md --profile me": [(f"versions {B} notes/plan.md --profile me --sample", OK, "")],
    f"tw-s3 link {B} reports/2026-11.csv --hours 24 --profile me": [
        (f"link {B} reports/2026-11.csv --hours 24 --profile me --sample", OK, "")],
    f"tw-s3 rm {B} notes/notes.md --profile me": [(f"rm {B} README.txt --profile me --sample", OK, "README.txt")],
    f"tw-s3 restore {B} notes/notes.md VERSION --profile me": [
        (f"restore {B} notes/plan.md v5a --profile me --sample", OK, "")],
    f"tw-s3 class {B} reports/2026-11.csv GLACIER_IR --profile me": [
        (f"class {B} reports/2026-11.csv GLACIER_IR --profile me --sample", OK, "")],
    "tw-s3 access NAME": [(f"access {B}", OK, "")],
    "tw-s3 tips": [("tips", OK, "")],
    "tw-s3 reads": [("reads", OK, "")],
    "tw-s3 exposure": [("exposure", OK, "")],
    # G9: the accounts from the settings (no AWS); --refresh reads Organizations only when the settings say so.
    "tw-s3 accounts [--refresh]": [("accounts", OK, ""), ("accounts --refresh", OK, "")],
    # Planned offline here: nobody to trust in the sample's settings, so it says so and plans no call.
    "tw-s3 setup --org-role": [("setup --org-role --offline", OK, "")],
    "tw-s3 setup --machine-identity [--apply]": [("setup --machine-identity --offline", OK, "")],
    # It looks in AWS before it plans, so offline it says so; tests/test_setup_machine_cli.py runs the rest.
    "tw-s3 setup --remove-machine-identity [--delete-machine-keys] [--disable-only] [--machine ID] [--apply]": [
        ("setup --remove-machine-identity --offline", {1}, "leave out --offline")],
    "tw-s3 history --metric cost --range all": [("history --metric cost --range all", OK, "")],
    # 3: differences found (the sample's nightly check found a bucket changed by hand).
    "tw-s3 check [--region us-east-1] [--fix-plan [--plan-dir DIR]]": [
        ("check", {0, 3}, ""), ("check --region us-east-1", {0, 3}, ""),
        ("check --fix-plan --plan-dir fixes", {0, 3}, "")],
    "tw-s3 regions": [("regions", OK, "")],
    "tw-s3 settings": [("settings", OK, "")],
    "tw-s3 settings --upgrade [--apply] --settings home.toml": [
        ("settings --upgrade --settings home.toml", OK, ""), ("settings --upgrade --apply --settings home.toml", OK, "")],
    "tw-s3 serve [--port 21101] [--open]": [("serve --port 21101", OK, ""), ("serve --open", OK, "")],
    "tw-s3 serve --sample --open": [("serve --sample --open", OK, "")],
    "tw-s3 check --save": [("check --save", {0, 3}, "")],
    "tw-s3 schedule [--kind systemd|cron] [--dir DIR]": [
        ("schedule", OK, ""), ("schedule --kind cron", OK, ""), ("schedule --kind systemd --dir timers", OK, "")],
    "tw-s3 openapi": [("openapi", OK, "")],
    "tw-s3 setup [--block-public-access] [--kms] [--cost-tags] [--log-buckets] [--backups] [--replication] "
    "[--offline] [--apply]": [
        ("setup --offline", OK, ""),
        ("setup --block-public-access --kms --cost-tags --log-buckets --backups --replication --offline", OK, "")],
    "tw-s3 install [--console-url URL] [--dir DIR] [--sample] [--apply]": [
        ("install --console-url http://127.0.0.1:9 --dir units --sample", OK, "")],
    "tw-s3 install --sample --apply": [("install --sample --apply", OK, "")],
    "tw-s3 serve --sample": [("serve --sample", OK, "")],
    # 20, not 2,000: the same code path, a fifth of a second instead of five seconds.
    "tw-s3 serve --sample --sample-buckets 2000": [("serve --sample --sample-buckets 20", OK, "")],
    "tw-s3 grant example-bucket arn:aws:iam::111122223333:role/reports read --folder data/in": [
        (f"grant {B} {ROLE} read --folder data/in", OK, "")],
    "tw-s3 storage NAME smart": [(f"storage {B} smart", OK, "")],
    "tw-s3 storage NAME STANDARD_IA:30+GLACIER:180 --folder raw --apply --confirm NAME": [
        (f"storage {B} STANDARD_IA:30+GLACIER:180 --folder raw --apply --confirm {B}", OK, "")],
    "tw-s3 storage NAME STANDARD_IA:30 --count-files": [(f"storage {B} STANDARD_IA:30 --folder raw --count-files", OK, "")],
    "tw-s3 storage NAME --old-version-days 30 --upload-days 3 --apply --confirm NAME": [
        (f"storage {B} --old-version-days 30 --upload-days 3 --apply --confirm {B}", OK, "")],
    "tw-s3 change NAME --old-version-days 0": [(f"change {B} --old-version-days 0", OK, "")],
    'tw-s3 notify example-bucket created "$TARGET_ARN" --folder incoming --plan-file events.json': [
        (f"notify {B} created {QUEUE} --folder incoming --plan-file events.json", OK, "")],
    "tw-s3 network example-bucket only --vpce vpce-0a1b2c3d4e5f60718 --plan-file net.json": [
        (f"network {B} only --vpce vpce-0a1b2c3d4e5f60718 --plan-file net.json", OK, "")],
    "tw-s3 access-point example-bucket add finance --folder reports/ --plan-file ap.json": [
        (f"access-point {B} add reports --folder reports/ --plan-file ap.json", OK, "")],
    "tw-s3 cors example-bucket": [(f"cors {B}", OK, "")],
    "tw-s3 cors example-bucket read-upload https://app.example.com --plan-file cors.json": [
        (f"cors {B} read-upload https://app.example.com --plan-file cors.json", OK, "")],
    "tw-s3 tables new sales-lake --owner sales --environment prod --sensitivity internal --namespace orders --plan-file lake.json": [
        ("tables new sales-lake --owner sales --environment prod --sensitivity internal --namespace orders "
         "--plan-file lake.json", OK, "")],
    "tw-s3 replicate example-bucket example-copy --storage-class STANDARD_IA --plan-file rep.json": [
        (f"replicate {B} {EU} --storage-class STANDARD_IA --plan-file rep.json", OK, "")],
    "tw-s3 tiering example-bucket on --folder raw --archive 90 --deep 180 --plan-file tiering.json": [
        (f"tiering {B} on --folder raw --archive 90 --deep 180 --plan-file tiering.json", OK, "")],
    "tw-s3 inventory example-bucket weekly": [(f"inventory {B} weekly", OK, "")],
    "tw-s3 setup --backups": [("setup --backups --offline", OK, "")],
    "tw-s3 backup example-bucket daily --days 35": [(f"backup {B} daily --days 35", OK, "")],
    "tw-s3 setup --cost-tags": [("setup --cost-tags --offline", OK, "")],
    "tw-s3 owners --refresh": [("owners --refresh", OK, "")],
    "tw-s3 copy-jobs example-bucket": [(f"copy-jobs {B}", OK, "")],
    "tw-s3 who example-bucket": [(f"who {B}", OK, "")],
    "tw-s3 who example-bucket --check-again": [(f"who {B} --check-again", OK, "")],
    "tw-s3 lock NAME [MODE] [--lock-days N]": [
        (f"lock {B}", OK, ""), (f"lock {B} governance --lock-days 30", OK, ""),
        (f"lock {B} compliance --lock-days 30", OK, "")],
    "tw-s3 lock NAME --lock-days N --apply --confirm NAME": [
        (f"lock {B} --lock-days 30 --apply --confirm {B}", OK, "")],
}


def readme_examples() -> list[str]:
    """Each tw-s3 line in README.md's fenced blocks, in order (the text block is the help's syntax list), then those of
    docs/from-source.md, where the README's steps for a copy of the repository went."""
    found = []
    for _, lang, body in FENCE.findall((ROOT / "README.md").read_text() + "\n" + (ROOT / "docs" / "from-source.md").read_text()):
        if lang == "text":
            continue
        for line in body.splitlines():
            if line.strip().startswith("tw-s3 "):
                found.append(" ".join(re.sub(r"\s+#.*$", "", line).split()))
    return found


@pytest.fixture
def offline(monkeypatch, tmp_path):
    """No AWS and no network; a console that answers, with its plug-ins folder in tmp_path; serve returns at once."""
    import boto3

    def refused(*a, **k):
        raise AssertionError("an example reached for AWS")

    def no_network(*a, **k):
        raise AssertionError(f"an example reached for the network: {a[1:] or k}")
    monkeypatch.setattr(boto3, "Session", refused)
    monkeypatch.setattr(boto3, "client", refused)
    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setattr(socket, "create_connection", no_network)
    monkeypatch.setattr(socket, "getaddrinfo", no_network)

    real_ensure = kit_console.ensure
    plugins = tmp_path / "console-plugins"

    def ensure(plug_in, url, **kw):
        info = {"contract": kit_console.CONTRACT, "version": "test", "plugins_dir": str(plugins)}

        def no_start(command):
            raise AssertionError("an example started a console")
        return real_ensure(plug_in, url, fetch=lambda u: info, start=no_start, plugins_dir=str(plugins), **kw)
    ensure.__wrapped__ = real_ensure
    monkeypatch.setattr(kit_console, "ensure", ensure)

    class Server:
        server_address = ("127.0.0.1", 21101)

    monkeypatch.setattr("tidewater_s3.web.make_server", lambda service, host, port: Server())
    monkeypatch.setattr(cli, "run_server", lambda server: None)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))       # what Windows goes by
    return tmp_path


def run(argv: list[str], aws=None, typed: str = "") -> tuple[int, str]:
    out, err = io.StringIO(), io.StringIO()
    try:
        code = main(argv, aws=aws, out=out, err=err, inp=typed_in(typed + "\n" if typed else ""))
    except SystemExit as e:  # --version and usage errors
        code = e.code if isinstance(e.code, int) else 1
    return code, out.getvalue() + err.getvalue()


def test_every_readme_example_has_its_commands():
    shown = readme_examples()
    assert len(shown) > 40
    # Parse complete lines before the sample substitutions can hide a typo.
    parser = cli._parser()
    for line in shown:
        if any(marker in line for marker in ("...", "[", "|", "--version")):
            continue
        parser.parse_args(["30" if word == "N" else word for word in shlex.split(line)[1:]])
    missing = [e for e in shown if e not in EXAMPLES]
    assert not missing, "README examples with no entry in EXAMPLES:\n" + "\n".join(missing)
    gone = [e for e in EXAMPLES if e not in shown]
    assert not gone, "EXAMPLES entries the README no longer shows:\n" + "\n".join(gone)


@pytest.fixture
def guide_sample(offline, monkeypatch):
    # A computer whose list of tags lets people type their own (tw-s3 install starts a stricter one and leaves this as it is).
    (offline / "tags.toml").write_text('other_tags = true\n\n[[tag]]\nkey = "Owner"\nrule = "required"\n')
    base = Settings(token_file=str(offline / "console.token"), tag_rules_file=str(offline / "tags.toml"),
                    console_url="http://127.0.0.1:9")
    (offline / "console.token").write_text("made-up-token-for-these-tests-only-0000\n")
    (offline / "console.token").chmod(0o600)
    if not (offline / "home.toml").exists():
        (offline / "home.toml").write_text('regions = ["us-east-1"]\nconsole_section = "data"\n')
    sm = Sample(base, folder=offline / "state")
    monkeypatch.setattr(cli.LAST_GOOD, "load", lambda path=None, **k: (sm.settings, "", []))
    return sm


def cut_short(offline):
    """The newest apply, as if it had stopped before its end: what apply --resume is for (a plan is made once)."""
    path = max((offline / "state" / "undo").glob("*.json"))
    path.write_text(json.dumps({**json.loads(path.read_text()), "status": "failed"}))


def test_every_readme_example_runs_in_sample_mode(offline, guide_sample, capsys):
    sm = guide_sample
    failed = []
    for example in readme_examples():
        for argv, codes, typed in EXAMPLES[example]:
            if "UNDO_FILE" in argv:
                argv = argv.replace("UNDO_FILE", max(p.name for p in (offline / "state" / "undo").glob("*.json")))
            if argv == "apply plan.json --resume":
                cut_short(offline)
            code, said = run(shlex.split(argv), sm.aws, typed)
            said += capsys.readouterr().out
            if code not in codes or "Traceback" in said:
                failed.append(f"{example}\n  tw-s3 {argv} -> exit {code}\n    " + said.strip().replace("\n", "\n    "))
    assert not failed, "\n".join(failed)
    # Nothing outside the test's own folder: the console's plug-in file went to the faked console's folder.
    assert (offline / "console-plugins" / f"{sm.settings.plugin_id}.json").exists()


def guide_commands():
    """Run fenced examples everywhere and inline references in current guides."""
    docs = ROOT / "docs"
    for path in [ROOT / "README.md", *sorted(docs.rglob("*.md"))]:
        text = path.read_text()
        if path.name != "README.md":
            for _, _, body in FENCE.findall(text):
                yield from re.findall(r"^\s*tw-s3 (.+)", body.replace("\\\n", " "), re.M)
        if path.name in {"status.md", "decisions.md"} or {"handoff", "review"} & set(path.parts):
            continue
        if path.name == "errors.md":   # quotes what the tool says; test_error_catalogue.py checks its commands
            continue
        for line in re.findall(r"`tw-s3 ([^`\n]+)`", FENCE.sub("", text)):
            if line != "...":
                yield line


# Fill in syntax fragments with sample data. Complete examples go through unchanged.
INLINE = {
    "COMMAND --help": "new --help",
    "adopt NAME": f"adopt {LOOSE}",      # again, for a bucket managed with only its tags: made so first, below
    "change --tag": "change NAME --tag example",
    "new --name": "new ... --name example-project",
    "new --kind express": EXPRESS_NEW,
    "new --kind express --zone use1-az4 ...": EXPRESS_NEW,
    "new --object-lock": "new ... --object-lock",
    "new --storage standard|smart|PRESET|CLASS:DAYS": "new ... --storage smart",
    "tables new": "tables new sales-lake --owner sales --environment prod --sensitivity internal",
    "tables new NAME ...": "tables new sales-lake --owner sales --environment prod --sensitivity internal",
    "tables show NAME": f"tables show {SAMPLE_TABLE_BUCKET}",   # NAME is a table bucket here, not the ordinary bucket B
    "network NAME only|any": "network NAME any",
    "network NAME only --vpce ID[,ID] | --vpc ID[,ID]": "network NAME only --vpce vpce-0a1b2c3d4e5f60718",
    "scan NAME on [--folder F] | off": "scan NAME on --folder reports/",
    "delete NAME": "delete my-own-bucket",
    "delete NAME --confirm NAME": "delete my-own-bucket --confirm my-own-bucket",
    "empty NAME --stop": f"empty {EMPTIED} --stop",
    "put NAME FILE [KEY]": "put NAME upload.txt notes/upload.txt",
    "restore NAME KEY VERSION": "restore NAME notes/plan.md v5a",
    "class NAME KEY CLASS": "class NAME README.txt GLACIER_IR",
    "uninstall --settings FILE": "uninstall --settings home.toml",
    "settings --upgrade": "settings --upgrade --settings home.toml",
}


def test_guide_commands(offline, guide_sample, monkeypatch, capsys):
    sm = guide_sample
    (offline / "upload.txt").write_text("sample")
    values = {"NAME": B, "DEST-BUCKET": EU, "ROLE-ARN": ROLE, "WHO": ROLE, "MODE": "read",
              "AP": "reports", "FOLDER": "reports/", "PREFIX": "reports/", "F": "reports/",
              "KEY": "README.txt", "DEST": "download.txt", "FILE": "module.tf.json", "N": "2",
              "NOTE": "deleted.jsonl", "DIR": "units", "SLUG": "sales", "VPC_ID": "vpc-0a1b2c3d4e5f60718"}
    note = MANY.Note(offline, B, sm.aws.world.account, "us-east-1", "reports/", 1)      # for restore --deleted NOTE
    note.write({"sending": [{"key": "README.txt", "version_id": "v0a", "bytes": 1}]})
    note.close()
    note.path.rename(offline / "deleted.jsonl")
    commands = set(guide_commands())
    commands.update(e.removeprefix("tw-s3 ") for e in readme_examples()
                    if e.startswith("tw-s3 setup ") and "[" not in e)
    failed = []
    # The setup of a sandbox with all its parts. The live test's guide gives this number; the guide is no part of a public copy.
    preview, preview_calls = "setup --profile tw-sandbox --kms --backups --replication --log-buckets", 18
    commands.add(preview)
    for line in sorted(commands):
        command = INLINE.get(line, line).replace("new ...", NEW)
        args = [values.get(word, word) for word in shlex.split(
            re.sub(r"\[([^]]+)\]", r"\1", command))]
        args = [word.split("|")[0] for word in args]  # one example per syntax line
        name = args[0]
        if len(args) == 1 and name in {
            "access", "access-point", "adopt", "apply", "backup", "change", "cors", "delete",
            "empty", "export", "files", "grant", "inventory", "limit", "link", "lock", "network",
            "new", "notify", "replicate", "revoke", "scan", "stop-managing", "storage", "tables", "tiering", "undo", "who",
        }:
            args.append("--help")  # feature index names a command, with no operands
        if "--remove-machine-identity" in args:         # it looks in AWS first; test_setup_machine_cli.py runs these
            cli._parser().parse_args(args)
            continue
        if name == "setup":
            if "--offline" not in args:
                args.append("--offline")
            if "--apply" in args:
                code, output = run(args, sm.aws)
                assert code == 1 and "--apply needs AWS" in output, line
                args.remove("--apply")  # also verify the matching preview
        if name in {"files", "get", "put", "uploads", "old-versions", "versions", "link", "rm", "restore", "class"}:
            args.append("--sample")
        if "--access-point" in args:
            assert run(["access-point", B, "add", "reports", "--folder", "reports/", "--apply"], sm.aws)[0] == 0
            args[args.index("--access-point") + 1] = next(iter(sm.aws.world.access_points))[1]
        if name == "delete" and "--help" not in args:
            assert run(shlex.split(NEW + " --name my-own-bucket --apply"), sm.aws)[0] == 0
        if line == "adopt NAME":
            assert run(shlex.split(f"adopt {LOOSE} --only-tags --owner sales --project web --environment prod --apply"), sm.aws)[0] == 0
        if "--remove-tag" in args:
            assert run(["change", B, "--tag", "test", "--apply"], sm.aws)[0] == 0
        if "--stop" in args:
            assert run(["empty", EMPTIED, "--apply", "--confirm", EMPTIED], sm.aws)[0] == 0
        if name == "limit" and "off" in args:
            assert run(["limit", B, "500", "--apply"], sm.aws)[0] == 0
        code, output = run(args, sm.aws, {"delete": "my-own-bucket", "rm": "reports/" if "--folder" in args else "README.txt"}.get(name, ""))
        output += capsys.readouterr().out
        if code not in ({0, 3} if name == "check" else OK):
            failed.append((line, output[:150]))
            continue
        if "--json" in args:
            json.loads(output)
        if line == preview:
            with monkeypatch.context() as patch:
                patch.setattr(cli.LAST_GOOD, "load", lambda path=None, **k: (Settings(), "", []))
                code, output = run([*args, "--json"], sm.aws)
            assert code == 0
            assert len(json.loads(output)["plan"]["calls"]) == preview_calls
    assert not failed, str(failed)


def test_json_guide_matches_serve_and_usage(offline, guide_sample):
    guide = (ROOT / "docs/json-output.md").read_text()
    code, output = run(["serve", "--sample", "--json"], guide_sample.aws)
    assert code == 0
    row = next(line for line in guide.splitlines() if line.startswith("| `serve` |"))
    assert set(re.findall(r"[a-z_]+", row.split("{")[1].split("}")[0])) == set(json.loads(output)) | {"serving"}
    code, output = run(["check", "--unknown", "--json"], guide_sample.aws)
    assert f"{code} wrong usage" in guide.split("## Exit codes")[0]
    kinds = guide.split("KIND is one of ")[1].split(".")[0]
    assert f"`{json.loads(output)['error']}`" in kinds


# ---------------------------------------------------------------------------------------------- DEMO.md


def demo_steps() -> list[tuple[str, str]]:
    """DEMO.md's ($ command, what it printed) pairs, in order, from its one text block."""
    body = FENCE.search((ROOT / "DEMO.md").read_text()).group(3)
    steps: list[tuple[str, list[str]]] = []
    for line in body.splitlines():
        if line.startswith("$ "):
            steps.append((line[2:], []))
        elif line.startswith("# ") and re.match(r"# \d+\. ", line):
            steps.append(("", []))           # a heading ends the step before it
        elif steps:
            steps[-1][1].append(line)
    return [(cmd, "\n".join(out).strip("\n")) for cmd, out in steps if cmd]


def demo_script() -> tuple[str, list[list[str]]]:
    """examples/demo.sh: its settings file and the argv of each tw-s3 step (t ...)."""
    text = (ROOT / "examples" / "demo.sh").read_text()
    toml = re.search(r"<<'TOML'\n(.*?)^TOML$", text, re.M | re.S).group(1)
    joined = text.replace("\\\n", " ")
    steps = [shlex.split(m) for m in re.findall(r"^t (.*)$", joined, re.M)]
    return toml, steps


def test_a_demo_that_ends_early_leaves_no_folder(tmp_path):
    """Its trap named the service before there was one, which bash -u refuses, so the folder stayed."""
    text = (ROOT / "examples" / "demo.sh").read_text()
    early = text[:text.index('cd "$DEMO"')] + "exit 7\n"
    done = subprocess.run(["bash", "-c", early], env={"PATH": os.environ["PATH"], "TMPDIR": str(tmp_path)}, capture_output=True, text=True)
    assert (done.returncode, done.stderr, list(tmp_path.iterdir())) == (7, "", [])


def test_demo_prints_what_demo_md_shows(offline, monkeypatch):
    # The demo's install finds no console (nothing answers at its address).
    real_ensure = kit_console.ensure.__wrapped__
    monkeypatch.setattr(kit_console, "ensure", lambda plug_in, url, **kw: real_ensure(
        plug_in, url, fetch=lambda u: None, start=lambda c: "not started in tests", **kw))
    toml, steps = demo_script()
    (offline / "demo.toml").write_text(toml)
    monkeypatch.setenv("TW_S3_SETTINGS", "demo.toml")
    shown = demo_steps()
    tw = [(cmd, out) for cmd, out in shown if cmd.startswith("tw-s3 ")]
    assert [c for c, _ in tw] == ["tw-s3 " + " ".join(a) for a in steps], "DEMO.md and examples/demo.sh list different steps"
    script = (ROOT / "examples" / "demo.sh").read_text()
    differ = []
    for argv, (cmd, expected) in zip(steps, tw):
        if argv[:2] == ["apply", "plan.json"]:
            # demo.sh edits the plan by hand first (sed), so apply refuses it.
            assert """sed -i.bak 's/"Days": 365/"Days": 3650/' plan.json""" in script
            plan = offline / "plan.json"
            plan.write_text(plan.read_text().replace('"Days": 365', '"Days": 3650'))
        code, said = run(argv)
        if said.strip("\n") != expected:
            differ.append(f"$ {cmd} (exit {code})\n--- DEMO.md\n{expected}\n--- now\n{said.strip()}")
    assert not differ, "\n\n".join(differ)

    # Step 7, the service: what curl printed is the service's JSON with two-space indents.
    settings = load_settings("demo.toml")
    svc = S3Service(BucketsTool(settings, None, State(settings.state_dir)), open=True, tool_id=settings.plugin_id,
                    openapi_doc=openapi_doc())
    curls = {cmd: out for cmd, out in shown if cmd.startswith("curl ")}
    health = svc.handle("GET", "/v1/health", {}, b"")
    assert json.dumps(health[1] if isinstance(health, tuple) else health, indent=2) == \
        curls["curl -s http://127.0.0.1:21199/v1/health"]
    manifest = svc.handle("GET", "/v1/plugin.json", {}, b"")
    text = json.dumps(manifest[1] if isinstance(manifest, tuple) else manifest, indent=2)
    assert text[:300] + " ..." == curls["curl -s http://127.0.0.1:21199/v1/plugin.json | head -c 300"]


def test_demo_md_names_the_version_it_shows():
    head = (ROOT / "DEMO.md").read_text().split("\x60\x60\x60")[0]
    assert f"(version {__version__})" in head


# ---------------------------------------------------------------------------------------------- examples/


@pytest.mark.parametrize("kind,files", [("systemd", ["buckets-check.service", "buckets-check.timer"]),
                                         ("cron", ["buckets-check.cron"])])
def test_example_timer_files_match_schedule(offline, kind, files):
    code, _ = run(["schedule", "--kind", kind, "--dir", "out"])
    assert code == 0
    for name in files:
        assert (offline / "out" / name).read_text() == (ROOT / "examples" / kind / name).read_text(), name


def test_readme_install_steps_match_schedule(offline):
    code, said = run(["schedule"])
    assert code == 0
    steps = said.split("in the folder with the files:\n", 1)[1].strip().splitlines()
    blocks = [body for _, _, body in FENCE.findall((ROOT / "README.md").read_text())]
    assert any(body.strip().splitlines() == [s.strip() for s in steps] for body in blocks)
