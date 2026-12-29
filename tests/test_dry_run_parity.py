"""Dry run against real run: every changing tw-s3 command's dry run lists exactly the AWS calls its --apply makes.

Each step runs a command twice from the same state, without and then with --apply, and records every call where it
leaves the tool (boto3's own call on Moto, the stand-in client on the sample). The dry run must make no changing call.
The calls it lists, in the text and in --json, must be the changing calls the real run then makes: the same ones, in
the same order, each with the same service, region and parameters. Offline.

On Moto with TW_S3_TEST_MOTO=1, else on the sample account. Where the two lists may differ, the dry run says so: an id
AWS gives during the run (<new-...-id>), and the tags AWS itself keeps on a bucket, sent back with a tag write."""

from __future__ import annotations

import argparse
import io
import json
import os
import re
from typing import Any

import pytest
from botocore.client import BaseClient
from tidewater_toolkit import testing as kit
from test_s3_round_trip import backend, supplement_moto  # noqa: F401  (backend is a fixture)

from tidewater_s3 import cli as CLI
from tidewater_s3.backups import NEW_PLAN
from tidewater_s3.plan_words import SYSTEM_TAGS_LINE, parameters
from tidewater_s3.sample import SCAN_SYSTEM_TAG, SampleAws
from tidewater_s3.setup import NEW_KEY

MOTO = os.environ.get("TW_S3_TEST_MOTO") == "1"
READS = ("Get", "List", "Head", "Describe")
ACCOUNT = "123456789012" if MOTO else kit.ACCOUNT      # Moto's own made-up account, or the toolkit's
REGION = "us-east-1"
QUEUE = "arn:aws:sqs:us-east-1:{account}:incoming"
ROLE = "arn:aws:iam::{account}:role/reports"
VPCE = "vpce-0123456789abcdef0"


# ------------------------------------------------------------ the recorder

class Calls:
    """Every changing call as the tool sent it, also one that then failed: service, region, operation, parameters, and
    the answer. Taken before boto3 adds its own random request token to some calls."""

    def __init__(self) -> None:
        self.made: list[dict[str, Any]] = []

    def send(self, service: str, region: str, operation: str, params: dict[str, Any], do: Any) -> Any:
        entry = {"service": service, "region": region, "operation": operation, "answer": None}
        if not operation.startswith(READS):
            self.made.append({**entry, "parameters": json.loads(json.dumps(params))})
            entry = self.made[-1]
        entry["answer"] = do()
        return entry["answer"]


class Recorded:
    """A stand-in client whose calls are kept; names are turned back into AWS's (put_bucket_cors: PutBucketCors)."""

    def __init__(self, client: Any, service: str, region: str, calls: Calls) -> None:
        self._client, self._service, self._region, self._calls = client, service, region, calls

    def __getattr__(self, name: str) -> Any:
        value = getattr(self._client, name)
        if not callable(value) or name == "get_paginator":
            return value

        def call(**params: Any) -> Any:
            operation = "".join(w.title() for w in name.split("_"))
            return self._calls.send(self._service, self._region, operation, params, lambda: value(**params))
        return call


def record_moto(monkeypatch: Any, calls: Calls) -> None:
    """Outermost, so a call is kept as the tool sent it whoever answers it (Moto, or the sample for what Moto lacks)."""
    inner = BaseClient._make_api_call

    def call(client: Any, operation: str, params: dict[str, Any]) -> Any:
        region = client.meta.region_name.replace("aws-global", REGION)     # IAM's and billing's one endpoint
        return calls.send(client.meta.service_model.service_name, region, operation, params,
                          lambda: inner(client, operation, params))
    monkeypatch.setattr(BaseClient, "_make_api_call", call)


# ------------------------------------------------------------ what a dry run lists

def listed(text: str) -> list[dict[str, Any]]:
    """The calls under Details in a plan's text: operation, service, region (setup's only) and parameters."""
    lines, found = text.splitlines(), []
    for i, line in enumerate(lines):
        if m := re.match(r"  \d+\. (\w+): ", line):
            where = re.match(r"     service (\w+)(?:, region ([\w-]+))?; parameters: (.*)", lines[i + 1])
            assert where, lines[i + 1]
            found.append({"operation": m[1], "service": where[1], "region": where[2], "parameters": json.loads(where[3])})
    return found


def same_calls(shown: list[dict[str, Any]], made: list[dict[str, Any]], region: str, text: str) -> None:
    """shown (a dry run's) is exactly made (the real run's)."""
    assert [c["operation"] for c in shown] == [c["operation"] for c in made]
    ids: dict[tuple[str, str], str] = {}     # what AWS answered during the run, per region
    for want, got in zip(shown, made):
        where = want.get("region") or region
        assert (want.get("service") or "s3", where) == (got["service"], got["region"]), want["operation"]
        planned = json.dumps(want["parameters"])
        for mark in (NEW_PLAN, NEW_KEY):
            if mark in planned:
                planned = planned.replace(mark, ids[where, mark])
        sent = parameters(got)               # a policy as the JSON it is, as the dry run shows it
        if got["operation"] == "PutBucketTagging":
            tags = sent["Tagging"]["TagSet"]
            kept = [t for t in tags if t["Key"].startswith("aws:")]
            sent = {**sent, "Tagging": {"TagSet": [t for t in tags if t not in kept]}}
            assert not kept or SYSTEM_TAGS_LINE in text, "the dry run does not say AWS's own tags go with the call"
        assert json.loads(planned) == sent, want["operation"]
        if got["operation"] == "CreateBackupPlan":
            ids[where, NEW_PLAN] = got["answer"]["BackupPlanId"]
        if got["operation"] == "CreateKey":
            ids[where, NEW_KEY] = got["answer"]["KeyMetadata"]["KeyId"]


class Parity:
    """Runs commands, each as a dry run and then for real, and compares the two."""

    def __init__(self, aws: Any, calls: Calls, tmp: Any) -> None:
        self.aws, self.calls, self.tmp = aws, calls, tmp
        self.account, self.name = ACCOUNT, NAME

    def run(self, argv: list[str]) -> tuple[int, str, list[dict[str, Any]]]:
        out, err = io.StringIO(), io.StringIO()
        self.calls.made = []
        code = CLI.main(argv, aws=self.aws, out=out, err=err, inp=io.StringIO())
        assert err.getvalue() == "", (argv, err.getvalue())
        return code, out.getvalue(), self.calls.made

    def filled(self, argv: tuple[str, ...]) -> list[str]:
        return [a.replace("{bucket}", self.name).replace("{account}", self.account) for a in argv]

    def check(self, *argv: str, dry: tuple[str, ...] = (), real: tuple[str, ...] = ("--apply",),
              codes: tuple[int, ...] = (0,)) -> dict[str, Any]:
        """argv with dry's words added must change nothing; with real's, make the calls the dry run listed."""
        base = self.filled(argv)
        code, text, made = self.run([*base, *self.filled(dry), "--details"])
        assert code == 0 and made == [], (base, code, made)
        code, out, made = self.run([*base, *self.filled(dry), "--json"])
        assert code == 0 and made == [], (base, code, made)
        doc = json.loads(out)
        code, out, made = self.run([*base, *self.filled(real), "--json"])
        assert code in codes, (base, out)
        assert made, f"{base} changed nothing, so it compares nothing"
        region = doc["plan"].get("region") or REGION
        same_calls(doc["plan"]["calls"], made, region, text)
        same_calls(listed(text), made, region, text)
        return json.loads(out)


@pytest.fixture
def start(tmp_path, monkeypatch, backend):  # noqa: F811
    """start(lines, supplement): settings with these lines, and the recorder. supplement: the sample answers the API
    families Moto lacks (as in test_s3_round_trip.py)."""
    def begin(lines: str = "", supplement: bool = False) -> Parity:
        settings = tmp_path / "settings.toml"
        settings.write_text(f'regions = ["us-east-1"]\nstate_dir = "{tmp_path / "state"}"\n'
                            + lines.replace("{account}", ACCOUNT), encoding="utf-8")
        monkeypatch.setenv("TW_S3_SETTINGS", str(settings))
        calls = Calls()
        if backend is None:
            if supplement:
                supplement_moto(monkeypatch, ACCOUNT, NAME)
            record_moto(monkeypatch, calls)
            return Parity(None, calls, tmp_path)
        aws = SampleAws(backend)
        client = aws.client
        aws.client = lambda service, region: Recorded(client(service, region), service, region, calls)
        return Parity(aws, calls, tmp_path)
    return begin


NAME = "lstest-dev-use1-ab12"
LOG = "example-log-bucket"
LOG_LINE = f'access_log_buckets = {{ us-east-1 = "{LOG}" }}\n'
WHO = ("--owner", "ci", "--project", "lstest", "--environment", "dev", "--sensitivity", "internal", "--retention", "365")
CONFIRM = ("--apply", "--confirm", "{bucket}")
# Moto reads a days-only lock back with Years=0, and a replication rule without its folder: the read-back then differs
# (exit 3). The calls, which is what these tests compare, are the same.
LOCK_CODES = FOLDER_CODES = (0, 3) if MOTO else (0,)


def client(p: Parity, service: str) -> Any:
    if p.aws is not None:
        return p.aws.client(service, REGION)
    import boto3
    return boto3.client(service, region_name=REGION)


def new(p: Parity, *more: str, **kw: Any) -> dict[str, Any]:
    doc = p.check("new", *WHO, "--code", "ab12", *more, **kw)
    assert doc["plan"]["bucket"] == NAME and doc["plan"]["account_id"] == ACCOUNT
    return doc


# ------------------------------------------------------------ the commands

# name: (settings lines, the sample supplements Moto, steps). Each step: the command, then what the real run adds.
PLAIN: dict[str, tuple[str, bool, list[tuple[tuple[str, ...], tuple[str, ...]]]]] = {
    "change": ("", False, [
        (("change", "{bucket}", "--retention", "90", "--add-folder", "raw=30", "--tag", "team=data"), CONFIRM),
        (("change", "{bucket}", "--owner", "sales", "--remove-folder", "raw", "--remove-tag", "team"), ("--apply",)),
        (("change", "{bucket}", "--transition", "GLACIER:60"), CONFIRM)]),
    "storage": ("", False, [
        (("storage", "{bucket}", "GLACIER:90", "--old-version-days", "14"), CONFIRM),
        (("storage", "{bucket}", "standard"), ("--apply",))]),
    "limit": ("", False, [(("limit", "{bucket}", "500"), ("--apply",)), (("limit", "{bucket}", "off"), ("--apply",))]),
    "stop-managing": ("", False, [(("stop-managing", "{bucket}"), ("--apply",))]),
    "cors": ("", False, [
        (("cors", "{bucket}", "read-upload", "https://app.example.com"), ("--apply",)),
        (("cors", "{bucket}", "off"), ("--apply",))]),
    "grant": ("", False, [
        (("grant", "{bucket}", ROLE, "read-write", "--folder", "reports"), ("--apply",)),
        (("revoke", "{bucket}", ROLE, "read-write", "--folder", "reports"), ("--apply",))]),
    "access-point": ("", False, [
        (("access-point", "{bucket}", "add", "reports", "--folder", "reports/"), ("--apply",))]),
    "network": ("", False, [
        (("network", "{bucket}", "only", "--vpce", VPCE), CONFIRM), (("network", "{bucket}", "any"), CONFIRM)]),
    "empty": ("", False, [
        (("empty", "{bucket}"), CONFIRM), (("empty", "{bucket}", "--stop"), ("--apply",))]),
    "lock": ("", False, [(("lock", "{bucket}", "--lock-days", "30"), CONFIRM)]),
    "tiering": ("", True, [
        (("tiering", "{bucket}", "on", "--archive", "90", "--deep", "180"), CONFIRM),
        (("tiering", "{bucket}", "off"), ("--apply",))]),
    "backup": ('backup_role_arn = "arn:aws:iam::{account}:role/example-role"\n', True, [
        (("backup", "{bucket}", "daily"), ("--apply",)), (("backup", "{bucket}", "weekly", "--days", "60"), ("--apply",)),
        (("backup", "{bucket}", "off"), CONFIRM)]),
    "scan": ("", True, [
        (("scan", "{bucket}", "on"), CONFIRM), (("scan", "{bucket}", "on", "--folder", "in"), CONFIRM),
        (("scan", "{bucket}", "off"), CONFIRM)]),
}


@pytest.mark.parametrize("name", PLAIN)
def test_the_dry_run_lists_exactly_the_calls_made(start, name):
    lines, supplement, steps = PLAIN[name]
    p = start(lines, supplement)
    new(p)
    for argv, real in steps:
        p.check(*argv, real=real, codes=LOCK_CODES if name == "lock" else (0,))


@pytest.mark.parametrize("more, real", [
    (("--folder", "raw=30", "--folder", "curated", "--tag", "team=data", "--storage", "GLACIER:90"), CONFIRM),
    (("--object-lock", "governance", "--lock-days", "30"), ("--apply",))])
def test_new(start, more, real):
    new(start(), *more, real=real, codes=LOCK_CODES if "--object-lock" in more else (0,))


def test_delete(start):
    """delete has no --apply: --plan-file is its dry run, --confirm the real one."""
    p = start()
    new(p)
    p.check("delete", "{bucket}", dry=("--plan-file", str(p.tmp / "d.json")), real=("--confirm", "{bucket}"))


@pytest.mark.skipif(MOTO, reason="Moto has no directory buckets of its own (it lists ordinary ones as such)")
def test_directory_bucket(start):
    p = start()
    p.check("new", *WHO, "--name", "example-test", "--kind", "express", "--zone", "use1-az4")
    name = "example-test--use1-az4--x-s3"
    p.check("delete", name, dry=("--plan-file", str(p.tmp / "d.json")), real=("--confirm", name))


def test_adopt(start):
    p = start()
    client(p, "s3").create_bucket(Bucket="example-unmanaged-bucket")
    p.check("adopt", "example-unmanaged-bucket", *WHO, real=("--apply", "--confirm", "example-unmanaged-bucket"))


def test_notify(start):
    p = start()
    new(p)
    if MOTO:
        client(p, "sqs").create_queue(QueueName="incoming")
    p.check("notify", "{bucket}", "created", QUEUE, real=CONFIRM)


def log_bucket(p: Parity) -> None:
    """The region's log bucket, letting S3 write access logs, inventory and Storage Lens reports there."""
    from tidewater_s3.lens import lens_statement
    from tidewater_s3.recipe import access_log_statement
    from tidewater_s3.settings import load_settings
    from tidewater_s3.tiering import inventory_statement
    s, s3 = load_settings(p.tmp / "settings.toml"), client(p, "s3")
    s3.create_bucket(Bucket=LOG)
    s3.put_bucket_policy(Bucket=LOG, Policy=json.dumps({"Version": "2012-10-17", "Statement": [
        access_log_statement(LOG, ACCOUNT), inventory_statement(LOG, ACCOUNT, s.inventory_prefix),
        lens_statement(LOG, ACCOUNT, REGION, s.storage_lens_prefix)]}))


def test_inventory_and_a_bucket_with_access_logs(start):
    p = start(LOG_LINE, True)
    log_bucket(p)
    assert "PutBucketLogging" in [c["operation"] for c in new(p)["plan"]["calls"]]
    p.check("inventory", "{bucket}", "weekly")
    p.check("inventory", "{bucket}", "daily", "--versions", "all")
    p.check("inventory", "{bucket}", "off")


@pytest.mark.parametrize("action", ["metrics", "lens"])
def test_plans_made_on_the_console_only(start, action):
    """Request metrics and Storage Lens have no command of their own: their plan, saved, is applied with tw-s3 apply."""
    from tidewater_s3.change import plan_metrics
    from tidewater_s3.lens import plan_lens
    from tidewater_s3.settings import load_settings
    p = start(LOG_LINE, True)
    log_bucket(p)
    new(p)
    settings, s3, control = load_settings(p.tmp / "settings.toml"), client(p, "s3"), client(p, "s3control")
    for on in (True, False):
        plan = (plan_metrics(lambda region: s3, ACCOUNT, settings, NAME, on) if action == "metrics" else
                plan_lens(control, s3, ACCOUNT, settings, on))
        file = plan.write(p.tmp / f"{on}.json")
        code, _, made = p.run(["apply", str(file), "--confirm", plan.bucket])
        assert code == 0 and made
        same_calls(plan.shown()["calls"], made, REGION, "")

def test_replicate(start):
    p = start('replication_role_arn = "arn:aws:iam::{account}:role/example-role"\n', True)
    new(p)
    client(p, "s3").create_bucket(Bucket="example-copy")
    p.check("adopt", "example-copy", *WHO, real=("--apply", "--confirm", "example-copy"))
    p.check("replicate", "{bucket}", "example-copy", "--folder", "reports", real=CONFIRM, codes=FOLDER_CODES)
    p.check("replicate", "{bucket}", "off", real=CONFIRM)
    made = p.check("replicate", "{bucket}", "example-copy", "--existing")["plan"]["calls"]
    assert [c["operation"] for c in made] == ["PutBucketReplication", "CreateJob"]


def test_grant_on_an_access_point_then_remove_the_point(start):
    p = start()
    new(p)
    p.check("access-point", "{bucket}", "add", "reports")
    out = json.loads(p.run(["access-point", NAME, "list", "--json"])[1])
    [found] = out["access_points"]
    p.check("grant", "{bucket}", ROLE, "read", "--access-point", found["name"])
    p.check("revoke", "{bucket}", ROLE, "read", "--access-point", found["name"])
    p.check("access-point", "{bucket}", "remove", found["name"], real=CONFIRM)


def test_tables(start):
    p = start("", True)
    lake = "example-lake"
    p.check("tables", "new", lake, "--owner", "ci", "--environment", "dev", "--sensitivity", "internal",
            "--namespace", "sales")
    p.check("tables", "namespace", lake, "add", "ops")
    p.check("tables", "maintenance", lake, "on", "--unreferenced-days", "5", "--noncurrent-days", "9")
    p.check("tables", "maintenance", lake, "off")
    p.check("tables", "delete", lake, real=("--apply", "--confirm", lake))


def test_tables_analytics(start):
    p = start("", True)
    for choice in ("on", "off"):
        p.check("tables", "analytics", choice, real=("--apply", "--confirm", "s3tablescatalog"))


def test_undo(start):
    """The way back is a plan like any other: its dry run lists what it makes."""
    p = start()
    new(p)
    note = p.check("limit", "{bucket}", "500")["result"]["undo_file"]
    p.check("undo", note)


def test_a_saved_plan_and_a_repair_plan(start):
    """apply FILE makes the calls the dry run that saved FILE listed; so does the plan check --fix-plan saves."""
    p = start()
    new(p)
    file = str(p.tmp / "limit.json")
    _, text, made = p.run(["limit", NAME, "500", "--details", "--plan-file", file])
    assert made == []
    code, _, made = p.run(["apply", file])
    assert code == 0 and made
    same_calls(listed(text), made, REGION, text)
    client(p, "s3").put_bucket_versioning(Bucket=NAME, VersioningConfiguration={"Status": "Suspended"})
    code, out, made = p.run(["check", "--fix-plan", "--plan-dir", str(p.tmp / "plans"), "--json"])
    assert code == 3 and made == []
    [saved] = json.loads(out)["plan_files"].values()
    shown = json.loads(open(saved, encoding="utf-8").read())["calls"]
    code, _, made = p.run(["apply", saved, "--confirm", NAME])
    assert code == 0 and made
    same_calls([{**c, "parameters": parameters(c)} for c in shown], made, REGION, "")


# ------------------------------------------------------------ tags AWS keeps itself

@pytest.mark.skipif(MOTO, reason="Moto refuses every aws: tag, also one the bucket has")
def test_tags_aws_keeps_are_sent_back_and_the_dry_run_says_so(start):
    """GuardDuty marks a scanned bucket with a tag of its own. Found by this job: every later tag write sends it too,
    and no dry run said so."""
    p = start()
    new(p)
    p.check("scan", "{bucket}", "on", real=CONFIRM)
    p.check("limit", "{bucket}", "500")
    [call] = p.calls.made
    assert SCAN_SYSTEM_TAG in [t["Key"] for t in call["parameters"]["Tagging"]["TagSet"]]


# ------------------------------------------------------------ setup

SETUP_LINES = ('backup_vault = "example-vault"\ncost_tags = ["Owner", "Project"]\nscan_buckets = ["made-up-uploads"]\n'
               'org_trusted = ["arn:aws:iam::444455556666:role/example-service"]\n')


def setup_world(p: Parity, monkeypatch: Any, backups: bool = False) -> Any:
    """Where setup runs. The sample has no IAM to write to, so off Moto it is the setup tests' stand-in account. Moto
    refuses the role's policy (it does not know that Storage Lens and access point ARNs have a region, as AWS's do), so
    its policy check is off; AWS's own backup policies, which it leaves out by default, are loaded."""
    if p.aws is None:
        from moto.core.config import default_user_config
        monkeypatch.setitem(default_user_config["iam"], "load_aws_managed_policies", backups)   # slow to load
        from moto.iam.policy_validation import IAMPolicyDocumentValidator
        monkeypatch.setattr(IAMPolicyDocumentValidator, "validate", lambda self: None)
        client(p, "organizations").create_organization(FeatureSet="ALL")
        return None
    from test_uninstall_roundtrip import World
    world = World()
    inner = world.client
    world.client = lambda service, region: Recorded(inner(service, region), service, region, p.calls)
    world.account_id = lambda: ACCOUNT
    p.aws = world
    return world


@pytest.mark.usefixtures("role_named")
@pytest.mark.parametrize("options", [(), ("--kms",), ("--log-buckets",), ("--block-public-access",), ("--backups",),
                                     ("--replication",), ("--cost-tags",), ("--org-role",),
                                     ("--kms", "--log-buckets", "--backups", "--replication")], ids=" ".join)
def test_setup(start, monkeypatch, options):
    if MOTO and "--cost-tags" in options:
        pytest.skip("Moto has no billing tags (ListCostAllocationTags)")
    p = start(SETUP_LINES)
    setup_world(p, monkeypatch, "--backups" in options)
    p.check("setup", *options)


@pytest.mark.usefixtures("role_named")
def test_setup_in_two_regions(start, monkeypatch):
    """Each region's new key has its own id, put where the dry run says <new-key-id>."""
    p = start(SETUP_LINES)
    file = p.tmp / "settings.toml"
    file.write_text(file.read_text(encoding="utf-8").replace('["us-east-1"]', '["us-east-1", "eu-west-1"]'), encoding="utf-8")
    setup_world(p, monkeypatch)
    calls = p.check("setup", "--kms", "--log-buckets")["plan"]["calls"]
    assert {c["region"] for c in calls if c["operation"] == "CreateKey"} == {"us-east-1", "eu-west-1"}


def test_the_container_installer(start, monkeypatch, tmp_path):
    """tw-s3-image: setup plan is the dry run, setup apply the real one (the access key is made last in both)."""
    from tidewater_s3 import image
    from tidewater_s3.setup import SetupAccess
    p = start()
    access = setup_world(p, monkeypatch) or SetupAccess(None)
    cloud = {"access_key_id": "made-up", "secret_access_key": "made-up", "session_token": "made-up", "region": REGION}
    data = tmp_path / "data"
    data.mkdir()
    for key, value in image.container_env(data).items():     # the installer sets these itself; put back afterwards
        monkeypatch.setenv(key, value)

    def step(word: str, **more: Any) -> dict[str, Any]:
        p.calls.made, out = [], io.StringIO()
        doc = {"contract": image.CONTRACT, "step": word, "cloud": cloud, **more}
        code = image.main(["setup", word], io.StringIO(json.dumps(doc)), out, data, lambda _cloud: access,
                          lambda *a: "")
        assert code == 0, out.getvalue()
        return json.loads(out.getvalue())
    shown = step("plan")
    assert p.calls.made == []
    step("apply", plan=shown["plan"])
    text = "\n".join(shown["summary"])
    same_calls([{**c, "parameters": parameters(c)} for c in shown["plan"]["calls"]], p.calls.made, REGION, text)
    same_calls(listed(text), p.calls.made, REGION, text)


# ------------------------------------------------------------ nothing left out

# install changes files on this machine and the console, settings --upgrade the settings file; never AWS. put, rm and restore change one file on the person's
# own sign-in and have no dry run to compare (rm asks for the name first).
# class shows its one copy in words, not as calls: tests/test_class_moves.py compares the two.
NO_AWS_DRY_RUN = {"install", "settings", "put", "rm", "restore", "class"}
OWN_TEST = {"new", "delete", "adopt", "notify", "inventory", "replicate", "tables", "undo", "apply", "setup", "revoke"}


def test_every_changing_command_is_compared():
    """A new command that can change something fails here until a test above compares its two runs."""
    [commands] = [a.choices for a in CLI._parser()._actions if isinstance(a, argparse._SubParsersAction)]
    applies = {n for n, c in commands.items() if any("--apply" in a.option_strings for a in c._actions)}
    changing = applies | {"apply", "delete", "put", "rm", "restore"}
    assert changing == set(PLAIN) | OWN_TEST | NO_AWS_DRY_RUN
