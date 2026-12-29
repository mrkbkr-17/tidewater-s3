"""tw-s3's command output on made-up readings: plain text and --json for every read and plan command in the sample's
world, errors (refusals, plan files, files and folders that cannot be used) as one JSON document or one plain line on
standard error, long tables (150 managed buckets, 300 size limits, long owner values) and long check values. No AWS
calls, no network."""

from __future__ import annotations

import io
import json
import os
import re
import socket
from dataclasses import replace
from types import SimpleNamespace

import pytest
import tidewater_s3.cli as cli
import tidewater_s3.owners as owners_module
from tidewater_s3.cli import EXIT_DIFFERS, EXIT_FAILED, EXIT_OK, main
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings, from_dict
from tidewater_s3.state import State
from tidewater_toolkit import console as kit_console

B = "crm-prod-use1-k3x9"          # managed, us-east-1, a grant and request metrics
DRIFTED = "dana-kowal-dev-use1-s5p2"  # managed, versioning suspended and its policy emptied by hand
OTHER = "ledger-prod-use1-f2a8"    # managed, us-east-1
NEW = ["new", "--owner", "sales", "--project", "crm", "--environment", "dev", "--sensitivity", "internal",
       "--retention", "365"]

# Words that must never reach a person: Python's None or reprs, "(s)" plurals, e-notation, NaN.
ODD_WORDS = [r"\bNone\b", r"\(s\)", r"\d\.?\de[+-]\d", r"\bnan\b", r"\binf\b", r"\{'", r"Traceback"]


def run(argv, aws=None, typed: str = ""):
    out, err = io.StringIO(), io.StringIO()
    code = main(argv, aws=aws, out=out, err=err, inp=io.StringIO(typed))
    return code, out.getvalue(), err.getvalue()


def strict_json(text: str):
    """One JSON document, as a strict reader takes it (no NaN or Infinity)."""
    def refuse(word):
        raise ValueError(f"{word} is not JSON")
    return json.loads(text, parse_constant=refuse)


def odd_words(text: str) -> list[str]:
    return [m.group(0) for p in ODD_WORDS for m in re.finditer(p, text)]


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
    sm = Sample(Settings(token_file=str(tmp_path / "console.token"), tag_rules_file=str(tmp_path / "tags.toml")),
                folder=tmp_path / "state")
    monkeypatch.setattr(cli.LAST_GOOD, "load", lambda path=None, **k: (sm.settings, "", []))
    yield sm
    sm.close()


def sample_buckets(sm) -> list[str]:
    return sorted(b["Name"] for b in sm.aws.s3("us-east-1").list_buckets()["Buckets"])


# ------------------------------------------------------------ every command, text and JSON

READS = [["settings"], ["regions"], ["tips"], ["sizes"], ["owners"], ["schedule"], ["schedule", "--kind", "cron"],
         ["setup", "--offline"], ["setup", "--offline", "--kms", "--log-buckets"],
         ["new", *NEW[1:], "--offline"], ["check"], ["check", "--fix-plan"]]

PER_BUCKET = [["who"], ["access"], ["storage"], ["empty"], ["inventory", "daily"], ["backup", "weekly"],
              ["change", "--retention", "30"], ["cors", "upload", "https://a.example", "https://b.example"],
              ["tiering", "on", "--archive", "120", "--deep", "200"], ["limit", "5"], ["grant", "chen-li", "read"],
              ["notify", "created", "arn:aws:sqs:us-east-1:111122223333:made-up"]]


def assert_both_ways(argv, aws):
    """The text has no odd words and the JSON is one strict document; an error is the same in both."""
    code, out, err = run(argv, aws)
    assert not odd_words(out + err), (argv, odd_words(out + err))
    if code == EXIT_FAILED:
        assert out == "" and (err.startswith("Refused: ") or err.startswith("Error (")), (argv, err)
    else:
        assert err == "" and out.endswith("\n") and not out.endswith("\n\n"), argv
    jcode, jout, jerr = run([*argv, "--json"], aws)
    doc = strict_json(jout)
    assert jcode == code and jerr == "", argv
    if code == EXIT_FAILED:
        assert doc["status"] == "error" and doc["error"] and doc["message"], argv
    return code, out, doc


@pytest.mark.parametrize("argv", READS, ids=lambda a: " ".join(a)[:40])
def test_read_commands_text_and_json(argv, sample):
    code, out, doc = assert_both_ways(argv, sample.aws)
    assert code in (EXIT_OK, EXIT_DIFFERS)
    assert isinstance(doc, (dict, list))


def test_every_bucket_and_every_plan_command_text_and_json(sample):
    seen = set()
    for name in sample_buckets(sample):
        for tail in PER_BUCKET:
            argv = [tail[0], name, *tail[1:], "--details"]
            code, out, doc = assert_both_ways(argv, sample.aws)
            seen.add(code)
            if code == EXIT_OK and "plan" in doc:
                plan = doc["plan"]
                assert f"Plan {plan['checksum']}" in out
                assert len([line for line in out.splitlines() if re.match(r"  \d+\. ", line)]) == len(plan["calls"])
    assert seen <= {EXIT_OK, EXIT_FAILED} and EXIT_OK in seen and EXIT_FAILED in seen


def test_openapi_is_one_json_document_with_or_without_json(sample):
    assert strict_json(run(["openapi"])[1]) == strict_json(run(["openapi", "--json"])[1])


def test_access_names_s3_managed_encryption_in_words(sample):
    code, out, _ = run(["access", "campaigns-qa-use1-m4q1"], sample.aws)
    assert code == EXIT_OK
    assert "  KMS key: Not used: S3-managed encryption, nothing extra to allow" in out and "None" not in out


# ------------------------------------------------------------ plurals

def test_sizes_says_one_bucket_over_its_limit(sample):
    code, out, _ = run(["sizes"], sample.aws)
    assert code == EXIT_OK and out.startswith("1 bucket over its size limit (storage numbers from ")


def test_sizes_says_buckets_over_their_limit(no_aws, monkeypatch, tmp_path):
    settings = from_dict({"state_dir": str(tmp_path), "size_limit_gb": 10})
    monkeypatch.setattr(cli.LAST_GOOD, "load", lambda path=None, **k: (settings, "", []))
    State(tmp_path).save_stats({"per_bucket": {"a": {"size_gb": 11}, "b": {"size_gb": 12}}})
    assert run(["sizes"])[1].startswith("2 buckets over their size limit (")


@pytest.mark.parametrize("origins, words", [(["https://a.example"], "1 website read"),
                                            (["https://a.example", "https://b.example"], "2 websites read")])
def test_cors_counts_websites_in_words(sample, origins, words):
    code, out, _ = run(["cors", B, "read", *origins, "--details"], sample.aws)
    assert code == EXIT_OK and f"  1. PutBucketCors: Let browsers on {words}" in out


@pytest.mark.parametrize("n, words", [(1, "Details, the exact AWS calls in order (1 call):"),
                                      (2, "Details, the exact AWS calls in order (2 calls):")])
def test_setup_counts_its_calls_in_words(n, words):
    call = SimpleNamespace(operation="CreateRole", region="us-east-1", purpose="make it", service="iam",
                           parameters={"RoleName": "made-up"})
    plan = SimpleNamespace(account_id="<account-id>", already=[], refused=[], calls=[call] * n, settings_lines=[],
                           then=[])
    assert words in cli._setup_text(plan, Settings(), SimpleNamespace(apply=False))


# ------------------------------------------------------------ errors: one JSON document, or one line on stderr

@pytest.mark.parametrize("argv, kind", [
    (["access", "no-such-bucket"], "refused"),
    (["change", "no-such-bucket"], "refused"),
    (["delete", OTHER, "--confirm", "nope"], "refused"),
    (["limit", B, "lots"], "refused"),
    (["apply", "/nonexistent/plan.json"], "plan"),
    (["new", *NEW[1:], "--offline", "--apply"], "aws"),
    (["check", "--plan-dir", "x"], "refused"),
], ids=lambda a: a if isinstance(a, str) else " ".join(a)[:30])
def test_errors_are_one_json_document_or_one_plain_line(sample, argv, kind):
    code, out, err = run(argv, sample.aws)
    assert code == EXIT_FAILED and out == "" and err.count("\n") >= 1 and not odd_words(err)
    code, out, err = run([*argv, "--json"], sample.aws)
    doc = strict_json(out)
    assert code == EXIT_FAILED and err == "" and doc["status"] == "error" and doc["error"] == kind


def test_owners_refresh_without_the_directory_setting_is_an_error(no_aws, monkeypatch, tmp_path):
    settings = from_dict({"state_dir": str(tmp_path)})
    monkeypatch.setattr(cli.LAST_GOOD, "load", lambda path=None, **k: (settings, "", []))
    aws = SimpleNamespace(client=lambda *a: pytest.fail("read AWS"))
    code, out, err = run(["owners", "--refresh", "--json"], aws)
    assert code == EXIT_FAILED and err == ""
    assert strict_json(out) == {"status": "error", "error": "settings",
                                "message": '--refresh needs the setting owner_directory = "identity-center". '
                                           'Set owner_directory = "identity-center" in the settings first.'}
    code, out, err = run(["owners", "--refresh"], aws)
    assert code == EXIT_FAILED and out == ""
    assert err == ('Error (settings): --refresh needs the setting owner_directory = "identity-center". '
                   'Set owner_directory = "identity-center" in the settings first.\n')


@pytest.fixture
def places(tmp_path):
    """A file where a folder should be, a read-only folder and a folder where a file should be."""
    a_file = tmp_path / "a-file"
    a_file.write_text("x")
    read_only = tmp_path / "read-only"
    read_only.mkdir()
    read_only.chmod(0o500)
    a_folder = tmp_path / "a-folder.json"
    a_folder.mkdir()
    yield SimpleNamespace(file=a_file, read_only=read_only, folder=a_folder, missing=tmp_path / "no" / "such")
    read_only.chmod(0o700)


def as_root() -> bool:
    return hasattr(os, "geteuid") and os.geteuid() == 0


@pytest.mark.parametrize("where, why", [
    ("file", "part of the path is a file, not a folder"),
    ("read_only", "permission denied"),
    ("folder", "it is a folder, not a file"),
    ("missing", "its folder does not exist"),
])
@pytest.mark.parametrize("command", [[*NEW[1:], "--offline"], None], ids=["new", "change"])
def test_a_plan_file_that_cannot_be_written_is_one_plain_line(sample, places, where, why, command):
    if where == "read_only" and as_root():
        pytest.skip("root writes anywhere")
    target = getattr(places, where)
    path = target if where == "folder" else target / "plan.json"
    argv = ["new", *command] if command else ["change", B, "--retention", "30"]
    code, out, err = run([*argv, "--plan-file", str(path)], sample.aws)
    assert code == EXIT_FAILED and out == "" and err == f"Error (file): Could not use {path}: {why}.\n"
    code, out, err = run([*argv, "--plan-file", str(path), "--json"], sample.aws)
    assert code == EXIT_FAILED and err == ""
    assert strict_json(out) == {"status": "error", "error": "file", "message": f"Could not use {path}: {why}."}


def test_a_plan_file_that_cannot_be_written_stops_before_apply(sample, places):
    before = sample_buckets(sample)
    code, _, err = run(["new", *NEW[1:], "--apply", "--plan-file", str(places.file / "p.json")], sample.aws)
    assert code == EXIT_FAILED and err.startswith("Error (file): ") and sample_buckets(sample) == before


@pytest.mark.parametrize("where", ["file", "read_only"])
def test_a_plan_folder_that_cannot_be_made_stops_check_before_it_keeps_anything(sample, places, where):
    if where == "read_only" and as_root():
        pytest.skip("root writes anywhere")
    folder = getattr(places, where) / "plans" if where == "read_only" else places.file
    state = State(sample.settings.state_dir)
    kept = state.last_check()
    code, out, err = run(["check", "--save", "--fix-plan", "--plan-dir", str(folder), "--json"], sample.aws)
    doc = strict_json(out)
    assert code == EXIT_FAILED and doc["error"] == "file" and str(folder) in doc["message"]
    assert state.last_check() == kept    # the check was not run, nor kept half-done


def test_a_plan_folder_is_made_with_its_parents(sample, tmp_path):
    folder = tmp_path / "new" / "plans"
    code, out, _ = run(["check", "--fix-plan", "--plan-dir", str(folder), "--json"], sample.aws)
    doc = strict_json(out)
    assert code == EXIT_DIFFERS and doc["plan_files"] == {DRIFTED: str(folder / f"fix-{DRIFTED}.json")}


@pytest.mark.parametrize("command", [["schedule"], ["install"]])
@pytest.mark.parametrize("where", ["file", "read_only"])
def test_a_units_folder_that_cannot_be_used_is_one_plain_line(sample, places, monkeypatch, command, where):
    if where == "read_only" and as_root():
        pytest.skip("root writes anywhere")
    monkeypatch.setattr(kit_console, "ensure", lambda *a, **k: pytest.fail("install touched the console"))
    folder = getattr(places, where)
    code, out, err = run([*command, "--dir", str(folder), "--apply"] if command == ["install"] else
                         [*command, "--dir", str(folder)])
    assert code == EXIT_FAILED and out == "" and err.startswith(f"Error (file): Could not use {folder}")
    assert "Traceback" not in err and list(places.read_only.iterdir()) == []


@pytest.mark.parametrize("content, words", [
    (b"\xff\xfe{}", "the plan file is not UTF-8 text, so not a plan file: "),
    (None, " is a folder, not a plan file"),
    (b"", "the plan file is not JSON"),
    (b"[1, 2]", "this is not a Tidewater S3 plan file"),
])
def test_a_plan_file_that_cannot_be_read_is_a_plan_error(sample, tmp_path, content, words):
    path = tmp_path / "plan.json"
    if content is None:
        path.mkdir()
    else:
        path.write_bytes(content)
    code, out, err = run(["apply", str(path)], sample.aws)
    assert code == EXIT_FAILED and out == "" and err.startswith("Error (plan): ") and words in err
    code, out, _ = run(["apply", str(path), "--json"], sample.aws)
    assert strict_json(out)["error"] == "plan" and words in strict_json(out)["message"]


def test_an_unreadable_plan_file_is_a_plan_error(sample, tmp_path):
    if as_root():
        pytest.skip("root reads anything")
    path = tmp_path / "plan.json"
    path.write_text("{}")
    path.chmod(0)
    try:
        code, _, err = run(["apply", str(path)], sample.aws)
    finally:
        path.chmod(0o600)
    assert code == EXIT_FAILED and err == (f"Error (plan): the plan file cannot be read (permission denied): {path}. "
                                       "Make the plan again (the same command with --plan-file) and apply that file.\n")


def test_other_os_errors_of_a_plan_file_are_named(monkeypatch, tmp_path):
    from tidewater_s3.plan import Plan, PlanError
    import tidewater_s3.plan as plan_module

    def broken(path):
        raise OSError(5, "Input/output error", str(path))
    monkeypatch.setattr(plan_module.kit, "read_file", broken)
    with pytest.raises(PlanError, match=r"^the plan file cannot be read \(input/output error\): "):
        Plan.read(tmp_path / "p.json")


@pytest.mark.parametrize("error, why", [
    (OSError(5, "Input/output error", "/x/p.json"), "input/output error"),
    (OSError(5, None, "/x/p.json"), "oserror"),
])
def test_file_message_for_other_errors(error, why):
    assert cli.file_message(error) == f"Could not use /x/p.json: {why}."


def test_an_os_error_without_a_file_is_not_a_file_error(sample, monkeypatch):
    class EndpointConnectionError(OSError):   # botocore's name for no network, as an OSError with no file
        pass

    def no_network(*a, **k):
        raise EndpointConnectionError(111, "Connection refused")
    monkeypatch.setattr(cli.NAME_FREE, "whose", no_network)     # the name check, the dry run's first S3 read
    code, out, _ = run(["new", *NEW[1:], "--name", "made-up-name", "--json"], sample.aws)
    doc = strict_json(out)
    assert code == EXIT_FAILED and doc["error"] == "aws" and doc["message"].startswith("Could not read from AWS")

    def bug(*a, **k):
        raise OSError("not a file and not the network")
    monkeypatch.setattr(cli.NAME_FREE, "whose", bug)
    code, out, err = run(["new", *NEW[1:], "--name", "made-up-name"], sample.aws)
    assert code == EXIT_FAILED and not out and "OSError" in err and "not a file" not in err
    # With --json it is still one JSON document, naming only its class.
    code, out, _ = run(["new", *NEW[1:], "--name", "made-up-name", "--json"], sample.aws)
    doc = strict_json(out)
    assert code == EXIT_FAILED and doc["error"] == "internal" and "not a file" not in doc["message"]


def test_an_aws_refusal_during_setup_is_one_plain_line(no_aws, monkeypatch, tmp_path):
    from botocore.exceptions import ClientError
    settings = from_dict({"state_dir": str(tmp_path)})
    monkeypatch.setattr(cli.LAST_GOOD, "load", lambda path=None, **k: (settings, "", []))

    def refused(*a, **k):
        raise ClientError({"Error": {"Code": "Throttling", "Message": "slow down"}}, "GetRole")
    monkeypatch.setattr(cli, "_setup", refused)
    code, out, err = run(["setup", "--json"], SimpleNamespace())
    doc = strict_json(out)
    assert code == EXIT_FAILED and doc["error"] == "aws" and "AWS was busy" in doc["message"]


# ------------------------------------------------------------ long tables

def test_check_of_150_more_buckets_lists_each_once(sample):
    for i in range(150):
        code, _, err = run(["new", *NEW[1:], "--project", f"p{i:03d}", "--code", f"z{i:03d}", "--apply"], sample.aws)
        assert code == EXIT_OK, err
    code, out, err = run(["check"], sample.aws)
    lines = out.splitlines()
    assert code == EXIT_DIFFERS and err == "" and lines[0] == "Managed buckets: 160 (ok 159, differs 1)"
    rows = [line for line in lines if re.match(r"  \S+ \([a-z0-9-]+\): (ok|differs)\. ", line)]
    assert len(rows) == 160 and len({r.split()[0] for r in rows}) == 160
    assert lines[-1] == "Differences found. Nothing was changed."
    code, out, _ = run(["check", "--json"], sample.aws)
    doc = strict_json(out)
    assert doc["managed"] == 160 and len(doc["buckets"]) == 160 and doc["counts"] == {"ok": 159, "differs": 1}


def test_sizes_of_300_buckets_over_first_then_by_percent(no_aws, monkeypatch, tmp_path):
    settings = from_dict({"state_dir": str(tmp_path), "size_limit_gb": 100})
    monkeypatch.setattr(cli.LAST_GOOD, "load", lambda path=None, **k: (settings, "", []))
    State(tmp_path).save_stats({"per_bucket": {f"b{i:03d}": {"size_gb": float(i) / 2} for i in range(1, 301)}})
    code, out, _ = run(["sizes"])
    lines = out.splitlines()
    assert code == EXIT_OK and lines[0].startswith("100 buckets over their size limit, ")
    assert len(lines) == 302 and lines[1].startswith("  b300: 150.0 GB of 100 GB (150%), over")
    assert lines[-2].startswith("  b001: 0.5 GB of 100 GB (0%), ok") and not odd_words(out)
    doc = strict_json(run(["sizes", "--json"])[1])
    assert doc["over"] == 100 and len(doc["buckets"]) == 300


@pytest.mark.parametrize("longest, width", [(8, 20), (20, 20), (31, 31), (40, 40), (55, 40)])
def test_owners_column_fits_the_longest_value_up_to_40(no_aws, monkeypatch, tmp_path, longest, width):
    settings = from_dict({"state_dir": str(tmp_path)})
    monkeypatch.setattr(cli.LAST_GOOD, "load", lambda path=None, **k: (settings, "", []))
    rows = [{"value": "x" * longest, "label": "Long"}, {"value": "ab", "label": "Short"}]
    monkeypatch.setattr(owners_module, "known_owners", lambda *a, **k: rows)
    code, out, _ = run(["owners"])
    lines = out.splitlines()
    assert code == EXIT_OK and lines[1] == "ab".ljust(width) + "  Short"
    assert lines[0] == "x" * longest + ("  Long" if longest >= width else " " * (width - longest) + "  Long")


# ------------------------------------------------------------ check's values in text

def test_drifted_policy_is_said_in_words_and_json_keeps_it_whole(sample):
    code, out, _ = run(["check"], sample.aws)
    assert code == EXIT_DIFFERS
    assert '      versioning: expected "Enabled", found "Suspended"' in out
    assert "      policy: expected a policy of 2 statements, found a policy with no statements" in out
    assert "  (Long values are shortened here; tw-s3 check --json shows them whole.)" in out
    assert max(len(line) for line in out.splitlines()) < 200
    doc = strict_json(run(["check", "--json"], sample.aws)[1])
    policy = next(d for b in doc["buckets"] for d in b["differences"] if d["setting"] == "policy")
    assert len(policy["expected"]["Statement"]) == 2 and policy["found"]["Statement"] == []


def check_doc(*differences):
    return {"managed": 1, "counts": {"differs": 1}, "clean": False, "errors": [],
            "buckets": [{"bucket": "b", "region": "us-east-1", "status": "differs", "message": "Differs.",
                         "differences": [{"setting": s, "expected": e, "found": f} for s, e, f in differences]}]}


def test_short_values_are_shown_whole_without_the_note():
    text = cli._check_text(check_doc(("retention", 30, 90), ("tags", {"Owner": "Émile"}, {"Owner": "Zoë"})))
    assert "      retention: expected 30, found 90" in text
    assert '      tags: expected {"Owner": "Émile"}, found {"Owner": "Zoë"}' in text    # as typed, not escaped
    assert "shortened" not in text


@pytest.mark.parametrize("expected, found, words", [
    ({"Statement": [{"Sid": "x" * 200}]}, {"Statement": {"Sid": "y"}},
     "expected a policy of 1 statement, which this tool cannot read in full, found a policy of 1 statement, which this tool cannot "
     "read in full, not the same"),
    ({"Statement": [{"Sid": "x" * 200}, {}]}, None, "expected a policy of 2 statements, which this tool cannot read in full, found null"),
    (["x" * 50] * 3, [], "expected a list of 3 items, found a list of 0 items"),
    ({"k": "v" * 200}, "short", 'expected {"k": "' + "v" * 112 + '…, found "short"'),
])
def test_long_values_are_said_in_words(expected, found, words):
    text = cli._check_text(check_doc(("setting", expected, found)))
    assert f"      setting: {words}" in text
    assert text.splitlines()[-1] == "Differences found. Nothing was changed."
    assert "  (Long values are shortened here; tw-s3 check --json shows them whole.)" in text


def test_settings_text_shows_words_as_typed(no_aws, monkeypatch, tmp_path):
    settings = replace(from_dict({"state_dir": str(tmp_path)}), menu_label="Almacén")
    monkeypatch.setattr(cli.LAST_GOOD, "load", lambda path=None, **k: (settings, "", []))
    code, out, _ = run(["settings"])
    assert code == EXIT_OK and 'menu_label = "Almacén"' in out
    assert strict_json(run(["settings", "--json"])[1])["menu_label"] == "Almacén"
