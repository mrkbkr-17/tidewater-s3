"""Every plan tw-s3 shows reads in plain words, with the exact AWS calls under Details.

A plan is shown in this order: what it does, one plain line per call (no API names, no JSON, no AWS constants, no
ARNs), its notes (plain too), then **Details**: every call numbered in order with its API operation, the reason the
plan file records, its service and its parameters exactly as the plan holds them. Checked on the made-up sample for
every per-bucket plan command on every bucket, new buckets (general, directory, table), access points, setup with every
option, the check's repair plans and the console's /v1/plan answer. The plan file is not
changed: plans saved before still verify. boto3 and the network fail the tests."""

from __future__ import annotations

import io
import json
import re
import socket
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import tidewater_s3.cli as cli
from tidewater_s3 import plan_words as W
from tidewater_s3.cli import EXIT_OK, main
from tidewater_s3.plan import Call, Plan
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings
from tidewater_s3.web import BucketsTool, S3Service, openapi_doc

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
ACCOUNT = "111122223333"
SQS = f"arn:aws:sqs:us-east-1:{ACCOUNT}:made-up"
ROLE = f"arn:aws:iam::{ACCOUNT}:role/made-up"
VPCE = "vpce-0123456789abcdef0"
# An API operation's name (PutBucketTagging, CreateGrant ...), an AWS constant (INTELLIGENT_TIERING, BUCKET_OWNER),
# JSON, or an ARN: none belongs in the plain part of a plan.
API_NAME = re.compile(r"\b(Put|Get|Create|Delete|Update|List|Head|Restore|Attach|Detach|Tag|Untag|Enable|Disable|Abort|Copy|"
                      r"Revoke)[A-Z][A-Za-z]+\b")
CONSTANT = re.compile(r"\b[A-Z][A-Z0-9]+_[A-Z0-9_]+\b")

PER_BUCKET = [["empty"], ["empty", "--stop"], ["inventory", "daily"], ["inventory", "off"], ["backup", "weekly"],
              ["backup", "off"], ["change"], ["change", "--retention", "30"], ["change", "--add-folder", "raw"],
              ["change", "--owner", "sales"], ["change", "--sensitivity", "confidential"],
              ["cors", "upload", "https://a.example"], ["cors", "off"], ["tiering", "on", "--archive", "120"],
              ["tiering", "off"], ["limit", "5"], ["limit", "off"], ["grant", ROLE, "read"], ["revoke", ROLE, "read"],
              ["notify", "created", SQS], ["lock", "governance", "--lock-days", "30"], ["storage", "ia"],
              ["storage", "--old-version-days", "30"], ["replicate", "ledger-prod-use1-f2a8"],
              ["network", "only", "--vpce", VPCE], ["network", "any"], ["scan", "on"], ["scan", "off"],
              ["access-point", "add", "rd"], ["adopt", "--owner", "sales", "--purpose", "web", "--environment", "dev",
                                              "--sensitivity", "internal", "--retention", "365"]]
NEW = [["new", "--owner", "sales", "--purpose", "web", "--environment", "dev", "--sensitivity", "internal",
        "--retention", "365"],
       ["new", "--owner", "sales", "--purpose", "ledger", "--environment", "prod", "--sensitivity", "confidential",
        "--retention", "2555", "--object-lock", "governance", "--lock-days", "30"],
       ["new", "--kind", "express", "--zone", "use1-az4", "--owner", "sales", "--purpose", "fast", "--environment",
        "dev", "--sensitivity", "internal", "--retention", "30"],
       ["tables", "new", "made-tb", "--owner", "sales", "--environment", "dev", "--sensitivity", "internal"]]


def plain_problem(text: str) -> str | None:
    """Why a line is not plain words, or None."""
    for pattern, what in ((API_NAME, "an API name"), (CONSTANT, "an AWS constant")):
        if m := pattern.search(text):
            return f"{what} ({m.group(0)})"
    if "{" in text or '"' in text:
        return "JSON"
    if "arn:aws" in text:
        return None if text.startswith(("A message goes to arn:", "arn:")) or " to arn:" in text or \
            text.startswith("Arn:") else "an ARN"
    return None


def step_problem(text: str) -> str | None:
    if "arn:aws" in text:
        return "an ARN"
    if not text[:1].isupper():
        return "does not start with a capital"
    return plain_problem(text)


# ------------------------------------------------------------ the sample, as the command line runs it

@pytest.fixture(scope="module")
def sample(tmp_path_factory):
    import boto3

    mp = pytest.MonkeyPatch()

    def refused(*a, **k):
        raise AssertionError("reached for AWS or the network")
    for target, name in ((boto3, "Session"), (boto3, "client"), (socket.socket, "connect"),
                         (socket, "create_connection")):
        mp.setattr(target, name, refused)
    folder = tmp_path_factory.mktemp("plan-words")
    sm = Sample(Settings(token_file=str(folder / "console.token"), tag_rules_file=str(folder / "tags.toml")),
                now=lambda: NOW, folder=folder / "state")
    mp.setattr(cli.LAST_GOOD, "load", lambda path=None, **k: (sm.settings, "", []))
    yield sm
    mp.undo()
    sm.close()


def run(sm: Sample, argv: list[str]) -> tuple[int, str]:
    out = io.StringIO()
    try:
        code = main(argv, aws=sm.aws, out=out, err=io.StringIO(), inp=io.StringIO(""))
    except SystemExit as e:   # argparse refusing a command a bucket does not take
        return int(e.code or 2), ""
    return code, out.getvalue()


def sections(out: str) -> dict[str, list[str]]:
    """The plan text cut at its headings: steps, notes, details, and what follows."""
    lines = out.splitlines()
    i, j = lines.index(W.STEPS_HEAD), lines.index(W.DETAILS_HEAD)
    k = next((n for n in range(j + 1, len(lines)) if not lines[n].startswith("  ")), len(lines))
    steps = [x for x in lines[i + 1:j] if x.startswith("  - ")]
    notes = [x for x in lines[i + 1:j] if x.startswith("Note: ")]
    return {"head": lines[:i], "steps": steps, "notes": notes, "details": lines[j + 1:k], "tail": lines[k:],
            "between": [x for x in lines[i + 1:j] if x not in steps and x not in notes]}


def assert_details(details: list[str], calls: list[dict], indent: str = "  ") -> None:
    """Two lines a call: "N. Operation: recorded reason", then its service and its parameters, exactly. A tag write to
    an existing bucket has a third: what apply adds to it."""
    tag_writes = 0 if any(c["operation"] == "CreateBucket" for c in calls) else [c["operation"] for c in calls].count("PutBucketTagging")
    said = [n for n, line in enumerate(details) if line == f"{indent}   {W.SYSTEM_TAGS_LINE}"]
    assert len(said) == tag_writes and all('"Tagging": ' in details[n - 1] for n in said), details
    details = [line for n, line in enumerate(details) if n not in said]
    assert len(details) == 2 * len(calls), details
    for n, c in enumerate(calls, 1):
        head, where = details[2 * n - 2], details[2 * n - 1]
        assert head == f"{indent}{n}. {c['operation']}: {c['purpose']}"
        prefix = f"{indent}   service {c.get('service') or 's3'}"
        if c.get("region"):
            prefix += f", region {c['region']}"
        assert where.startswith(prefix + "; parameters: "), where
        assert json.loads(where.split("; parameters: ", 1)[1]) == W.parameters(c)


def check_plan_text(argv: list[str], out: str, doc: dict) -> None:
    plan = doc["plan"]
    s = sections(out)
    assert s["head"][:2] == [s["head"][0], f"Plan {plan['checksum']}"]
    assert s["between"] == [""], (argv, s["between"])        # one blank line before Details, nothing else
    assert [x[4:] for x in s["steps"]] == [W.step(c) for c in plan["calls"]]
    for line in s["steps"]:
        assert not step_problem(line[4:]), (argv, line, step_problem(line[4:]))
    assert [x[6:] for x in s["notes"]] == plan["notes"]
    for note in plan["notes"]:
        assert not plain_problem(note), (argv, note, plain_problem(note))
    assert_details(s["details"], plan["calls"])
    assert any(x.startswith("Dry run: nothing was changed in AWS.") for x in s["tail"]), argv


def test_every_sample_plan_reads_plain_then_details(sample):
    """Every per-bucket plan on every made-up bucket and every new bucket: plain steps, plain notes, Details."""
    names = sorted(b["Name"] for b in sample.aws.s3("us-east-1").list_buckets()["Buckets"])
    commands = [[t[0], name, *t[1:]] for name in names for t in PER_BUCKET] + NEW
    planned, nothing, ops = 0, 0, set()
    for argv in commands:
        code, out = run(sample, [*argv, "--details"])
        if code != EXIT_OK:
            continue
        jcode, jout = run(sample, [*argv, "--json"])
        doc = json.loads(jout)
        if not doc.get("plan"):
            continue
        if not doc["plan"]["calls"]:
            assert W.NONE_LINE in out and W.STEPS_HEAD not in out and W.DETAILS_HEAD not in out, argv
            for note in doc["plan"]["notes"]:
                assert f"Note: {note}" in out and not plain_problem(note), (argv, note)
            nothing += 1
            continue
        check_plan_text(argv, out, doc)
        planned += 1
        ops |= {c["operation"] for c in doc["plan"]["calls"]}
    # wide enough to mean something: most commands planned somewhere, many kinds of call seen
    assert planned >= 150 and nothing > 50, (planned, nothing)
    assert len(ops) >= 25, sorted(ops)


def test_access_point_and_replicate_plans_name_storage_in_words(sample):
    code, out = run(sample, ["replicate", "campaigns-qa-use1-m4q1", "ledger-prod-use1-f2a8", "--details"])
    assert code == EXIT_OK
    s = sections(out)
    assert "  - Have S3 copy new objects to ledger-prod-use1-f2a8, stored as Standard" in s["steps"]
    assert any("(STANDARD)" in d for d in s["details"])          # the recorded reason stays as the plan file has it
    assert any('"StorageClass": "STANDARD"' in d for d in s["details"])


def test_setup_with_every_option_reads_plain_then_details(sample):
    for extra in (["--kms", "--block-public-access", "--backups", "--replication", "--log-buckets",
                   "--cost-tags"], ["--org-role"]):
        code, out = run(sample, ["setup", "--offline", "--details", *extra])
        jcode, jout = run(sample, ["setup", "--offline", "--json", *extra])
        assert code == jcode == EXIT_OK
        calls = json.loads(jout)["plan"]["calls"]
        lines = out.splitlines()
        if not calls:   # the organization role with nobody to trust yet: nothing to make, said so
            assert "Nothing to make: everything is there." in lines and "This makes:" not in lines
            continue
        j = next(n for n, x in enumerate(lines) if x.startswith("Details, the exact AWS calls in order ("))
        assert lines[j - 1] == ""
        end = lines.index("Already there:") if "Already there:" in lines else j
        parts = [x[4:] for x in lines[:end] if x.startswith("  - ")]
        assert parts and not [(x, why) for x in parts if (why := step_problem(x))]
        assert_details(lines[j + 1:j + 1 + 2 * len(calls)], calls)


def test_the_checks_repair_plans_read_plain_then_details(sample):
    code, out = run(sample, ["check", "--fix-plan", "--details"])
    _, jout = run(sample, ["check", "--fix-plan", "--json"])
    doc = json.loads(jout)
    fixes = [b for b in doc["buckets"] if b.get("fix_plan")]
    assert fixes, "the sample has drift to repair"
    lines = out.splitlines()
    for b in fixes:
        calls = b["fix_plan"]["calls"]
        i = lines.index(f"To repair {b['bucket']}:")
        steps = lines[i + 1:i + 1 + len(calls)]
        assert steps == [f"    - {W.step(c)}" for c in calls]
        for x in steps:
            assert not step_problem(x[6:]), x
        assert lines[i + 1 + len(calls)] == "  Details, the exact AWS calls in order:"
        start = i + 2 + len(calls)
        assert_details(lines[start:start + 2 * len(calls)], calls, indent="    ")


# ------------------------------------------------------------ the console's /v1/plan answer

def test_the_consoles_plan_answer_is_plain_then_details(sample):
    tool = BucketsTool(sample.settings, sample.aws, sample.state, clock=lambda: NOW.timestamp())
    svc = S3Service(tool, open=True, tool_id=sample.settings.plugin_id, openapi_doc=openapi_doc())
    bodies = [{"action": "grant", "bucket": "ledger-prod-euw1-r6d3", "fields": {"principal": ROLE, "mode": "read"}},
              {"action": "cors", "bucket": "campaigns-qa-use1-m4q1",
               "fields": {"shape": "upload", "origins": ["https://a.example"]}},
              {"action": "backup", "bucket": "campaigns-qa-use1-m4q1", "fields": {"schedule": "weekly"}},
              {"action": "metrics", "bucket": "campaigns-qa-use1-m4q1", "on": True},
              {"action": "change", "bucket": "chen-li-dev-use1-a9r4", "fields": {"sensitivity": "confidential"}}]
    answered = 0
    for body in bodies:
        status, a = svc.handle("POST", "/v1/plan", {}, json.dumps({"type": "s3_bucket", **body}).encode())
        if status != 200 or not a["plan"]["calls"]:
            continue
        calls = a["plan"]["calls"]
        assert a["steps"] == [W.step(c) for c in calls]
        for st in a["steps"]:
            assert not step_problem(st), (body, st)
        assert_details(a["details"], calls)
        if body["action"] in W.PLAIN_IN_VIEW:
            # the box in view: the plain steps alone; the exact calls are the technical details
            assert a["summary"] == [W.STEPS_HEAD, *[f"  - {x}" for x in a["steps"]]]
            # no command in these notes, so every note stays as it is; an access plan names its bucket first
            named = [f"This is for the bucket {body['bucket']}."] if body["action"] == "grant" else []
            assert a["notes"] == [*named, *a["plan"]["notes"]]
        else:
            # any other plan, as before: plain steps first, then Details (notes come as their own list)
            assert a["summary"] == [W.STEPS_HEAD, *[f"  - {x}" for x in a["steps"]], "", W.DETAILS_HEAD, *a["details"]]
        for note in a["notes"]:
            assert not plain_problem(note), (body, note)
        answered += 1
    assert answered >= 4


IN_VIEW_BODIES = [
    {"action": "create", "fields": {"owner": "sales", "purpose": "web", "environment": "dev", "sensitivity": "internal",
                                    "retention": 365}},
    {"action": "access-point", "bucket": "campaigns-qa-use1-m4q1", "fields": {"do": "add", "point": "rd", "mode": "read"}},
    {"action": "grant", "bucket": "ledger-prod-euw1-r6d3", "fields": {"principal": ROLE, "mode": "read"}},
    {"action": "change", "bucket": "chen-li-dev-use1-a9r4", "fields": {"sensitivity": "confidential"}},
    {"action": "empty", "bucket": "chen-li-dev-use1-a9r4"},
]


def console(sample) -> S3Service:
    tool = BucketsTool(sample.settings, sample.aws, sample.state, clock=lambda: NOW.timestamp())
    return S3Service(tool, open=True, tool_id=sample.settings.plugin_id, openapi_doc=openapi_doc())


def test_the_six_plans_show_plain_words_only_with_the_calls_as_technical_details(sample):
    """New bucket, access point, give access, change settings and empty, as the console gets them (delete is the same
    code, checked on a made-up plan below): in view the plain steps and the notes; the exact calls, every one, in
    details; the plan itself as the command line and the plan file have it."""
    svc, seen = console(sample), set()
    for body in IN_VIEW_BODIES:
        status, a = svc.handle("POST", "/v1/plan", {}, json.dumps({"type": "s3_bucket", **body}).encode())
        assert status == 200 and a["plan"]["calls"], body
        calls = a["plan"]["calls"]
        assert a["summary"] == [W.STEPS_HEAD, *[f"  - {W.step(c)}" for c in calls]]
        for line in [*a["summary"][1:], *a["notes"]]:
            assert not plain_problem(line[4:] if line.startswith("  - ") else line), (body, line)
            assert "tw-s3 " not in line and "parameters:" not in line, (body, line)
        n = len(W.details(calls))
        assert a["details"][:n] == W.details(calls)
        assert_details([x for x in a["details"][:n]], calls)
        assert Plan.from_dict(a["plan"]).checksum == a["plan"]["checksum"]      # the plan is sent as it was made
        seen.add(a["action"])
    assert seen == {"create", "access-point", "grant", "change", "empty"}


def test_what_cannot_be_undone_stays_in_view(sample):
    status, a = console(sample).handle("POST", "/v1/plan", {}, json.dumps(
        {"type": "s3_bucket", "action": "empty", "bucket": "chen-li-dev-use1-a9r4"}).encode())
    assert status == 200 and a["confirm_name"] == "chen-li-dev-use1-a9r4"
    assert a["notes"] == a["plan"]["notes"]
    assert any(n.startswith("EVERYTHING IN THE BUCKET WILL BE REMOVED") and "cannot be brought back" in n for n in a["notes"])
    status, a = console(sample).handle("POST", "/v1/plan", {}, json.dumps({"type": "s3_bucket", **IN_VIEW_BODIES[0]}).encode())
    assert any("$0.0025 a month" in n for n in a["notes"])        # what it costs, too


def test_the_grant_command_is_only_in_the_technical_details_and_the_plan_says_where_in_the_console(sample):
    svc = console(sample)
    status, a = svc.handle("POST", "/v1/plan", {}, json.dumps({"type": "s3_bucket", **IN_VIEW_BODIES[1]}).encode())
    assert status == 200
    command = "tw-s3 grant campaigns-qa-use1-m4q1 WHO MODE --access-point campaigns-qa-rd"
    assert f"({command})" in a["plan"]["notes"][0]             # the plan file and --json hold the note as before
    assert a["notes"][1] == ("Access point campaigns-qa-rd: read only, the whole bucket. No one gets anything through it until "
                             "they are granted it. To give it, open Access points on the bucket's page, pick campaigns-qa-rd, "
                             "then choose Give access.")
    assert a["notes"][2:] == a["plan"]["notes"][1:]
    assert not [x for x in [*a["summary"], *a["notes"]] if "tw-s3" in x or "--access-point" in x]
    end = a["details"].index("Other notes:")       # the calm page says these in its own words
    assert a["details"][end + 1:] == a["notes"] and a["good_to_know"]
    assert a["details"][end - 2:end] == [W.COMMANDS_HEAD, f"  {command}"]
    assert_details(a["details"][:end - 2], a["plan"]["calls"])
    # the place the sentence names is there: the bucket's page links its access points, and a point's page has the button
    import tidewater_s3.web as web
    assert W.GIVE_ACCESS == web.GIVE_TITLE == "Give access" and W.POINTS_LINK == "Access points"
    src = (Path(__file__).resolve().parents[1] / "src" / "tidewater_s3" / "web.py").read_text()
    assert 'P.action("grant", GIVE_TITLE, primary=True' in src
    assert '{"key": "access-points", "label": "Access points"' in src


def test_a_note_in_view_loses_its_command_and_nothing_else():
    assert W.plain_note("Plain words. More of them.") == ("Plain words. More of them.", [])
    assert W.plain_note("It stays (tw-s3 change b --remove-tag k). And this.") == \
        ("It stays. And this.", ["tw-s3 change b --remove-tag k"])
    assert W.plain_note("A hold stays. To see holds: tw-s3 files NAME --versions --object-lock.") == \
        ("A hold stays.", ["To see holds: tw-s3 files NAME --versions --object-lock."])
    assert W.plain_note("Costs $1.05 a month (about 3 GB). Cannot be undone.") == \
        ("Costs $1.05 a month (about 3 GB). Cannot be undone.", [])
    words, commands = W.plain_note("Made. No one gets in until granted (tw-s3 grant b WHO MODE --access-point p).")
    assert words == "Made. No one gets in until granted. " + W.where_to_give_access("p")
    assert commands == ["tw-s3 grant b WHO MODE --access-point p"]


@pytest.mark.parametrize("action", sorted(W.PLAIN_IN_VIEW))
def test_console_view_of_each_of_the_six_plans(action):
    call = Call("DeleteBucket", {"Bucket": "b"}, "Delete the bucket")
    notes = ["The bucket is deleted; this cannot be undone.", "See it first (tw-s3 show b)."]
    view = W.console_view(action, [call], notes)
    assert view == {"summary": [W.STEPS_HEAD, "  - Delete the bucket"],
                    "notes": ["The bucket is deleted; this cannot be undone.", "See it first."],
                    "details": ["  1. DeleteBucket: Delete the bucket", '     service s3; parameters: {"Bucket": "b"}',
                                W.COMMANDS_HEAD, "  tw-s3 show b"]}
    assert W.console_view(action, [], ["Nothing to do: it is as asked."]) == {
        "summary": [W.NONE_LINE], "notes": ["Nothing to do: it is as asked."], "details": []}


def test_console_view_of_any_other_plan_is_as_before():
    call = Call("PutBucketCors", {"Bucket": "b"}, "Let browsers on 1 website upload")
    notes = ["Undo with tw-s3 cors b off."]
    assert W.console_view("cors", [call], notes) == {"summary": W.plan_lines([call]), "notes": notes,
                                                     "details": W.details([call])}
    assert W.PLAIN_IN_VIEW == {"create", "access-point", "grant", "change", "delete", "empty", "stop-managing"}


# ------------------------------------------------------------ the words themselves

@pytest.mark.parametrize("service, operation, purpose, words", [
    ("s3", "PutBucketTagging", "Set the tags (ManagedBy marks it as managed by this tool)",
     "Label the bucket with its tags (owner, purpose and the rest), marking it as managed by this tool"),
    ("s3", "PutBucketTagging", "Record intended grant", "Write the new access into the bucket's tags, as the record"),
    ("s3", "PutBucketTagging", "Remove grant record", "Take the access out of the bucket's tags, the record"),
    ("s3", "PutBucketTagging", "Record the network rule", "Write the network rule into the bucket's tags, as the record"),
    ("s3", "PutBucketOwnershipControls", "Switch ACLs off (bucket owner enforced)",
     "Switch off per-object sharing (ACLs), so the bucket's own account owns every object"),
    ("s3", "PutBucketEncryption", "Default encryption with S3-managed keys",
     "Encrypt new objects by default with keys S3 manages"),
    ("s3", "PutBucketEncryption", "Set AES256 encryption", "Encrypt new objects by default with keys S3 manages"),
    ("s3", "PutBucketEncryption", "Default encryption with the region's KMS key",
     "Encrypt new objects by default with this account's own key for the region (KMS)"),
    ("s3", "PutBucketVersioning", "Switch versioning on",
     "Keep earlier versions of objects that are replaced or deleted (versioning on)"),
    ("s3", "PutBucketPolicy", "Enforce TLS and the managed object grants",
     "Rewrite the bucket's access rules: encrypted connections only, plus the access given with this tool"),
    ("s3", "PutBucketPolicy", "Require secure transport", "Rewrite the bucket's access rules: encrypted connections only"),
    ("s3", "PutBucketPolicy", "Refuse connections without TLS 1.2 or newer",
     "Rewrite the bucket's access rules: refuse connections not encrypted with TLS 1.2 or newer"),
    ("s3", "PutBucketPolicy", f"Refuse requests not only from VPC endpoint {VPCE}",
     f"Rewrite the bucket's access rules: refuse every request that does not come through VPC endpoint {VPCE}"),
    ("s3", "PutBucketPolicy", "Take the network rule out of the policy",
     "Take the network rule out of the bucket's access rules"),
    ("s3", "PutBucketPolicy", "Let access points of this account reach the bucket",
     "Let access points of this account reach the bucket"),
    ("s3", "PutBucketLifecycleConfiguration", "Objects expire after 30 days; earlier versions after 7 days",
     "Set when S3 removes or moves objects: objects expire after 30 days; earlier versions after 7 days"),
    ("s3", "PutBucketIntelligentTieringConfiguration", "Archive the bucket: archive access after 120 days",
     "Move objects in the bucket that no one reads to cheaper archive tiers: archive access after 120 days"),
    ("s3", "PutBucketIntelligentTieringConfiguration", "Archive folder raw/: deep archive access after 200 days",
     "Move objects in folder raw/ that no one reads to cheaper archive tiers: deep archive access after 200 days"),
    ("s3", "PutBucketInventoryConfiguration", "A weekly inventory report (all versions, CSV) to logs-b",
     "Have S3 write a weekly list of the bucket's objects (all versions, CSV) to logs-b"),
    ("s3", "PutBucketNotificationConfiguration", "Set notifications and preserve previous destinations",
     "Send a message when objects change, keeping the messages already set up"),
    ("s3", "PutBucketReplication", "copy new objects to b2 (GLACIER_IR)", "Have S3 copy new objects to b2, stored as Glacier Instant"),
    ("s3control", "PutAccessPointPolicy", "Limit it to its folder and mode, TLS only",
     "Limit the access point to its folder and its mode, encrypted connections only"),
    ("kms", "CreateGrant", "Allow use of the bucket key", "Let them use the bucket's encryption key (KMS)"),
    ("backup", "DeleteBackupPlan", "remove the backup plan", "Remove the backup plan"),
    ("s3", "PutBucketCors", "Let browsers on 1 website upload", "Let browsers on 1 website upload"),
])
def test_each_rule_says_its_call_in_plain_words(service, operation, purpose, words):
    assert W.step(Call(operation, {}, purpose, service)) == words
    assert W.step({"service": service, "operation": operation, "purpose": purpose}) == words
    assert not step_problem(words)


def test_a_rule_fits_only_its_own_service_and_operation():
    # the same words on another call are left as recorded
    assert W.step(Call("PutBucketTagging", {}, "Switch versioning on")) == "Switch versioning on"
    assert W.step(Call("CreateGrant", {}, "Allow use of the bucket key", "s3")) == "Allow use of the bucket key"


def test_a_call_with_no_reason_still_has_a_line():
    assert W.step(Call("PutBucketTagging", {}, "")) == "A change with no reason recorded (see Details)"
    assert W.step({"operation": "X", "parameters": {}}) == "A change with no reason recorded (see Details)"


def test_storage_class_names_read_as_words_anywhere_in_a_step():
    assert W.step(Call("X", {}, "move to DEEP_ARCHIVE then STANDARD_IA")) == \
        "Move to Glacier Deep Archive then Standard-IA"
    assert W.step(Call("X", {}, "MY_STANDARD_IA_THING stays")) == "MY_STANDARD_IA_THING stays"


def test_details_show_a_policy_as_the_json_it_is_and_keep_the_plan_file_as_it_was():
    policy = {"Version": "2012-10-17", "Statement": [{"Sid": "A", "Effect": "Deny", "Principal": "*",
                                                      "Action": "s3:*", "Resource": "arn:aws:s3:::b"}]}
    call = Call("PutBucketPolicy", {"Bucket": "b", "Policy": json.dumps(policy)}, "Require secure transport")
    (head, where) = W.details([call])
    assert head == "  1. PutBucketPolicy: Require secure transport"
    assert json.loads(where.split("; parameters: ", 1)[1]) == {"Bucket": "b", "Policy": policy}
    assert W.parameters({"parameters": {"Policy": "{not json"}}) == {"Policy": "{not json"}
    plan = Plan("b", "us-east-1", ACCOUNT, {}, (call,), {})
    # the plan file holds the recorded reason and the policy as text, as before: saved plans still verify
    assert plan.to_dict()["calls"] == [{"service": "s3", "operation": "PutBucketPolicy",
                                        "purpose": "Require secure transport",
                                        "parameters": {"Bucket": "b", "Policy": json.dumps(policy)}}]
    assert Plan.from_dict(json.loads(json.dumps(plan.to_dict()))).checksum == plan.checksum


def test_plan_lines_with_and_without_calls():
    call = Call("PutBucketVersioning", {"Bucket": "b"}, "Switch versioning on")
    assert W.plan_lines([call], ["A note."]) == [
        W.STEPS_HEAD, "  - Keep earlier versions of objects that are replaced or deleted (versioning on)",
        "Note: A note.", "", W.DETAILS_HEAD, "  1. PutBucketVersioning: Switch versioning on",
        '     service s3; parameters: {"Bucket": "b"}']
    assert W.plan_lines([], ["Nothing to do: it is on."]) == [W.NONE_LINE, "Note: Nothing to do: it is on."]
    region_call = SimpleNamespace(operation="CreateRole", purpose="make it", service="iam", region="us-east-1",
                                  parameters={"RoleName": "r"})
    assert W.details([region_call])[1] == '     service iam, region us-east-1; parameters: {"RoleName": "r"}'


def test_no_module_prints_calls_the_old_way():
    """One place makes a plan's text: no "Calls, in order:" list of bare API names is left in the code."""
    src = Path(__file__).resolve().parents[1] / "src" / "tidewater_s3"
    found = [str(p) for p in src.rglob("*.py") if '"Calls, in order:"' in p.read_text() or "calls_text(" in p.read_text()]
    assert found == []
