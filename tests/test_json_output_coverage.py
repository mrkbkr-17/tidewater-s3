"""Every tw-s3 --json output, on the made-up sample account: each
document keeps its shape (the keys and kinds below are the contract scripts and the console can rely on; a new key
means a change here and in docs/json-output.md), an account with no buckets and no kept numbers answers the same
shape with empty lists, nothing secret reaches the output (keys, tokens, AWS's own error words), and every account
number in it is the signed-in account or one the settings name. No AWS calls, no network."""

from __future__ import annotations

import json
import re
import shutil
from dataclasses import fields, replace

import pytest
import tidewater_s3.cli as cli
from botocore.exceptions import ClientError, EndpointConnectionError
from test_cli_output_coverage import NEW, PER_BUCKET, READS, no_aws, run, sample, sample_buckets  # noqa: F401
from tidewater_s3.cli import EXIT_DIFFERS, EXIT_FAILED, EXIT_OK
from tidewater_s3.settings import Settings

# ------------------------------------------------------------ the contract
# A spec is a kind ("str", "int", "num", "bool", "null", "any", or kinds joined by "|"), a list of one spec (every
# item), or a dict of specs: "key?" is a key that may be left out, "*" any other key.

CALL = {"service": "str", "operation": "str", "purpose": "str", "parameters": {"*": "any"}, "region?": "str"}
PLAN = {"kind": "str", "version": "int", "created_by": "str", "bucket": "str", "region": "str", "account_id": "str",
        "action?": "str", "request?": {"*": "any"}, "calls": [CALL], "expected?": {"*": "any"},
        "before?": "any", "notes": ["str"], "checksum": "str"}
PLANNED = {"status": "str", "plan": PLAN, "plan_file": "str|null"}
SUPPORT = {"request_id": "str", "extended_request_id?": "str", "at": "str"}      # for a support case
ERROR = {"status": "str", "error": "str", "message": "str", "problems?": {"*": "str"}, "details?": "str", "support?": SUPPORT}
DIFFERENCE = {"setting": "str", "expected": "any", "found": "any"}
CHECK_ENTRY = {"kind?": "str", "zone?": "str", "bucket": "str", "region": "str", "status": "str", "message": "str", "differences": [DIFFERENCE],
               "tags": {"*": "str"}, "owner?": "str", "environment?": "str", "description?": "str",
               "grants?": ["str"], "emptying?": "str", "retention_days?": "int", "transitions?": ["str"],
               "old_version_days?": "int", "upload_days?": "int",
               "fix_plan?": PLAN, "fix_plan_error?": "str", "scan?": {"scans?": "int", "threats?": "int"},
               "cors?": ["str"], "policy_size?": "str",
               "exposure?": {"public_off": ["str"], "public_policy": "bool", "other_accounts": "int",
                             "other_by_grant": "int", "tls_only": "bool", "encryption": "str|null",
                             "kms_expected": "bool", "public_acl?": "bool", "acl_accounts?": "int", "open_points?": "int",
                             "account_off?": ["str"]}}
CHECK = {"status": "str", "clean": "bool", "managed": "int", "counts": {"*": "int"}, "unmanaged_skipped": "int",
         "unmanaged": [{"bucket": "str", "region": "str", "created": "str|null", "reason": "str", "managed_by?": "str"}],
         "buckets": [CHECK_ENTRY], "errors": [{"bucket": "str", "region": "str|null", "error": "str", "why": "str"}],
         "plan_files?": {"*": "str"}}
SHAPES = {
    "settings": {"*": "any"},
    "regions": {"regions": [{"region": "str", "default": "bool", "new_buckets": "bool", "kms_key": "str",
                             "access_log_bucket": "str", "sensitivities": ["str"]}]},
    "tips": {"at": "str|null", "total_saving": "num",
             "tips": [{"bucket": "str", "kind": "str", "saving": "num", "title": "str", "why": "str", "how": "str"}]},
    "sizes": {"at": "str|null", "over": "int",
              "buckets": [{"bucket": "str", "size_gb": "num", "limit_gb": "num", "source": "str", "percent": "num",
                           "state": "str"}]},
    "owners": [{"value": "str", "label": "str", "kind": "str", "buckets": "int", "you": "bool"}],
    "exposure": {"value": "int|null", "unit": "str", "segments": "int|null", "tone": "str|null", "line": "str",
                 "as_of": "str|null", "weights": {"*": "int"}, "known": "int", "unknown": ["str"],
                 "lowers": [{"key": "str", "label": "str", "points": "num", "buckets": ["str"], "action": "str"}],
                 "rows": [{"bucket": "str", "score": "int",
                           "checks": [{"key": "str", "label": "str", "ok": "bool", "line": "str"}],
                           "lowers": [{"key": "str", "label": "str", "line": "str", "points": "int",
                                       "action": "str"}]}]},
    "history": {"metric": "str", "label": "str", "unit": "str|null", "range": "str", "ranges": ["str"], "metrics": ["str"],
                "months": [{"month": "str", "label": "str", "short": "str", "end": "str|null", "value": "num|null",
                            "text": "str|null", "last_year": "num|null", "partial": "bool", "buckets": "int"}],
                "stats": [{"value": "str", "label": "str"}], "since": "str|null", "line": "str", "kept": "bool"},
    "schedule": {"kind": "str", "at": "str", "files": {"*": "str"}, "written": ["str"], "install": ["str"]},
    "setup": {"status": "str", "plan": {"account_id": "str", "already": ["str"], "refused": ["str"], "calls": [CALL],
                                        "settings": {"*": "str"}}},
    "new": PLANNED,
    "check": CHECK,
    "who": {"bucket": "str", "region": "str", "managed": "bool", "public": "str", "public_off": ["str"], "account_off?": ["str"],
            "policy_bytes": "int",
            "object_ownership": "str|null", "analyzers": ["str"], "notes": ["str"], "entries": [{"*": "str|bool"}],
            "identities": {"*": "any"}},      # its whole shape: schemas/cli/who.json, held by test_schemas.py
    "access": {"bucket": "str", "region": "str", "console_url": "str", "sample": "bool",
               "link": {"key": "str", "label": "str", "url": "str", "details": "str"},
               "copies": [{"key": "str", "label": "str", "value": "str", "details": "str"}],
               "notes": [{"key": "str", "label": "str", "value": "str", "details": "str"}]},
    "storage": {"bucket": "str", "region": "str", "status": "str", "facts": [{"label": "str", "value": "str"}]},
}
PLAN_COMMANDS = {"empty", "inventory", "backup", "change", "cors", "tiering", "limit", "grant", "notify"}
ERROR_KINDS = {"settings", "refused", "plan", "aws", "file", "console", "serve"}


def kind_of(v) -> str:
    return ("null" if v is None else "bool" if isinstance(v, bool) else "int" if isinstance(v, int) else
            "num" if isinstance(v, float) else "str" if isinstance(v, str) else type(v).__name__)


def problems(doc, spec, at: str = "$") -> list[str]:
    """Where doc does not follow spec ([] when it does)."""
    if isinstance(spec, str):
        kinds = spec.split("|")
        k = kind_of(doc)
        ok = "any" in kinds or k in kinds or (k == "int" and "num" in kinds)
        return [] if ok else [f"{at}: {k}, expected {spec}"]
    if isinstance(spec, list):
        if not isinstance(doc, list):
            return [f"{at}: {kind_of(doc)}, expected a list"]
        return [p for i, item in enumerate(doc) for p in problems(item, spec[0], f"{at}[{i}]")]
    if not isinstance(doc, dict):
        return [f"{at}: {kind_of(doc)}, expected an object"]
    out = []
    for key, sub in spec.items():
        if key == "*":
            continue
        name = key.rstrip("?")
        if name in doc:
            out += problems(doc[name], sub, f"{at}.{name}")
        elif not key.endswith("?"):
            out.append(f"{at}.{name}: missing")
    known = {k.rstrip("?") for k in spec}
    for key in doc:
        if key not in known:
            out += problems(doc[key], spec["*"], f"{at}.{key}") if "*" in spec else [f"{at}.{key}: not in the contract"]
    return out


def doc_of(argv, aws):
    code, out, err = run([*argv, "--json"], aws)
    assert err == "", (argv, err)
    return code, json.loads(out, parse_constant=lambda w: pytest.fail(f"{w} in {argv}"))


def follows(argv, aws, spec=None):
    code, doc = doc_of(argv, aws)
    spec = ERROR if code == EXIT_FAILED else (spec or SHAPES[argv[0]])
    assert problems(doc, spec) == [], (argv, problems(doc, spec)[:5])
    if code == EXIT_FAILED:
        assert doc["status"] == "error" and doc["error"] in ERROR_KINDS and doc["message"], (argv, doc)
        assert ("problems" in doc) == (doc["error"] == "refused"), (argv, doc)
    return code, doc


def test_the_contract_checker_names_what_is_wrong():
    assert problems({"a": 1, "b": [1, "x"]}, {"a": "str", "b": ["int"], "c?": "bool"}) == \
        ["$.a: int, expected str", "$.b[1]: str, expected int"]
    assert problems({"x": None}, {"x?": "str|null"}) == [] and problems({}, {"x": "any"}) == ["$.x: missing"]
    assert problems({"extra": 1}, {}) == ["$.extra: not in the contract"]
    assert problems([1], {"a": "str"}) == ["$: list, expected an object"]
    assert problems({"a": True}, {"a": "int"}) == ["$.a: bool, expected int"]       # True is not a count
    assert problems({"a": 3}, {"a": "num"}) == []                                    # a whole number is a number


# ------------------------------------------------------------ every command keeps its shape

@pytest.mark.parametrize("argv", READS, ids=lambda a: " ".join(a)[:40])
def test_every_read_command_follows_its_contract(argv, sample):
    code, doc = follows(argv, sample.aws)
    assert code in (EXIT_OK, EXIT_DIFFERS)


def test_settings_json_is_every_setting_and_only_them(sample):
    _, doc = follows(["settings"], sample.aws)
    assert list(doc) == [f.name for f in fields(Settings)]


def test_every_bucket_and_plan_command_follows_its_contract(sample):
    seen = {}
    for name in sample_buckets(sample):
        for tail in PER_BUCKET:
            argv = [tail[0], name, *tail[1:]]
            spec = PLANNED if tail[0] in PLAN_COMMANDS else SHAPES[tail[0]]
            code, doc = follows(argv, sample.aws, spec)
            seen.setdefault(tail[0], set()).add(code)
            if code == EXIT_OK and "plan" in doc:
                assert doc["plan"]["bucket"] == name and doc["plan"]["account_id"] == sample.aws.account_id()
                assert doc["plan_file"] is None and doc["status"] in ("planned", "nothing to do"), doc["status"]
                assert (doc["status"] == "nothing to do") == (doc["plan"]["calls"] == []), doc["status"]
    # every command answered at least once with its own document, not only refusals
    assert all(EXIT_OK in codes for cmd, codes in seen.items() if cmd != "grant"), seen


def test_the_check_entries_follow_the_contract_with_and_without_repair_plans(sample):
    _, doc = follows(["check", "--fix-plan"], sample.aws)
    assert doc["plan_files"] == {} and any("fix_plan" in b for b in doc["buckets"])
    _, plain = follows(["check"], sample.aws)
    assert "plan_files" not in plain and not any("fix_plan" in b for b in plain["buckets"])
    assert [b["bucket"] for b in plain["buckets"]] == [b["bucket"] for b in doc["buckets"]]


def test_the_same_readings_give_the_same_document(sample):
    for argv in [*READS, ["who", "crm-prod-use1-k3x9"], ["access", "crm-prod-use1-k3x9"]]:
        if argv[0] in ("new",):
            continue   # a new name's 4 characters are random (pinned in tests, still drawn per run)
        assert doc_of(argv, sample.aws) == doc_of(argv, sample.aws), argv


def test_every_json_document_is_plain_ascii_on_one_last_line_break(sample):
    for argv in [*READS, *[[t[0], "crm-prod-use1-k3x9", *t[1:]] for t in PER_BUCKET]]:
        _, out, _ = run([*argv, "--json"], sample.aws)
        assert out.isascii() and (out.endswith("}\n") or out.endswith("]\n")) and out.count("\n") > 1, argv


@pytest.mark.parametrize("argv", [["who", "no-such-bucket-here"], ["access", "no-such-bucket-here"],
                                  ["storage", "no-such-bucket-here"], ["limit", "crm-prod-use1-k3x9", "lots"],
                                  ["check", "--plan-dir", "x"], ["check", "--save", "--region", "us-east-1"],
                                  ["apply", "/no/such/plan.json"]],
                         ids=lambda a: " ".join(a)[:40])
def test_errors_follow_the_error_contract(argv, sample):
    code, _ = follows(argv, sample.aws)
    assert code == EXIT_FAILED


# ------------------------------------------------------------ empty results

@pytest.fixture
def empty(sample):
    """The sample account with no buckets at all and no kept numbers or checks."""
    sample.aws.world.buckets.clear()
    shutil.rmtree(sample.settings.state_dir, ignore_errors=True)
    return sample


@pytest.mark.parametrize("argv", READS, ids=lambda a: " ".join(a)[:40])
def test_every_read_command_keeps_its_shape_with_nothing_there(argv, empty):
    code, _ = follows(argv, empty.aws)
    assert code == EXIT_OK


def test_an_empty_account_answers_empty_lists_not_missing_keys(empty):
    assert doc_of(["check"], empty.aws) == (EXIT_OK, {"status": "clean", "clean": True, "managed": 0, "counts": {},
                                                      "unmanaged_skipped": 0, "unmanaged": [], "buckets": [], "errors": []})
    assert doc_of(["check", "--fix-plan"], empty.aws)[1]["plan_files"] == {}
    assert doc_of(["tips"], empty.aws) == (EXIT_OK, {"at": None, "total_saving": 0.0, "tips": []})
    assert doc_of(["sizes"], empty.aws) == (EXIT_OK, {"at": None, "over": 0, "buckets": []})
    owners = doc_of(["owners"], empty.aws)[1]
    assert owners and all(o["buckets"] == 0 for o in owners)   # the settings' people and groups, on no buckets


def test_no_owners_anywhere_is_an_empty_list(empty, monkeypatch):
    bare = replace(empty.settings, owner_people={}, owner_groups={})
    monkeypatch.setattr(cli.LAST_GOOD, "load", lambda path=None, **k: (bare, "", []))
    assert doc_of(["owners"], empty.aws) == (EXIT_OK, [])
    assert run(["owners"], empty.aws)[1].startswith("No known owners yet")


def test_kept_numbers_with_no_buckets_in_them(sample):
    """Kept storage numbers and a check that hold no buckets: empty lists, the kept time still given."""
    from tidewater_s3.state import State
    st = State(sample.settings.state_dir)
    kept = st.stats()
    assert kept and kept.get("at") and kept["stats"].get("per_bucket")
    st.save_stats({**kept["stats"], "per_bucket": {}})
    sample.aws.world.buckets.clear()
    run(["check", "--save"], sample.aws)
    _, tips = follows(["tips"], sample.aws)
    _, sizes = follows(["sizes"], sample.aws)
    assert tips["tips"] == [] and tips["total_saving"] == 0 and sizes["buckets"] == [] and sizes["over"] == 0
    assert isinstance(tips["at"], str) and isinstance(sizes["at"], str)


def test_only_unmanaged_buckets_is_an_empty_clean_check(sample):
    managed = {b["bucket"] for b in doc_of(["check"], sample.aws)[1]["buckets"]}
    for name in managed:
        del sample.aws.world.buckets[name]
    code, doc = follows(["check", "--fix-plan"], sample.aws)
    assert code == EXIT_OK and doc["buckets"] == [] and doc["managed"] == 0 and doc["unmanaged_skipped"] > 0
    assert doc["counts"] == {} and doc["plan_files"] == {} and doc["status"] == "clean"


def test_a_region_with_no_buckets_is_an_empty_check_and_says_where(sample):
    code, doc = follows(["check", "--region", "ap-south-1"], sample.aws)
    assert code == EXIT_OK and doc["buckets"] == [] and doc["managed"] == 0
    _, out, _ = run(["check", "--region", "ap-south-1", "--region", "ap-south-1"], sample.aws)
    assert out.splitlines()[-1] == "No managed buckets in ap-south-1; nothing to check."
    _, out, _ = run(["check", "--region", "ap-south-1", "--region", "sa-east-1"], sample.aws)
    assert out.splitlines()[-1] == "No managed buckets in ap-south-1 or sa-east-1; nothing to check."


@pytest.mark.parametrize("region", ["us-est1", "US-EAST-1", "useast1", "", "us-east-1 ", "mars"])
def test_a_mistyped_region_is_refused_not_an_empty_clean_check(region, sample):
    """It used to find no buckets and answer clean, exit 0 (so a typo in a script looked like all was well)."""
    code, doc = follows(["check", "--region", region], sample.aws)
    assert code == EXIT_FAILED and doc["error"] == "refused" and "not an AWS region name" in doc["problems"]["region"]
    code, out, err = run(["check", "--region", "us-east-1", "--region", region], sample.aws)
    assert code == EXIT_FAILED and out == "" and repr(region) in err


def test_two_mistyped_regions_are_named_together(sample):
    _, doc = doc_of(["check", "--region", "xx", "--region", "yy"], sample.aws)
    assert doc["problems"] == {"region": "'xx', 'yy' are not AWS region names, like us-east-1. Pick a region in service (tw-s3 regions lists them)."}


def test_a_mistyped_region_is_refused_before_aws_is_asked(sample):
    class Untouchable:
        def __getattr__(self, name):
            raise AssertionError(f"asked AWS ({name})")
    code, doc = doc_of(["check", "--region", "nowhere"], Untouchable())
    assert code == EXIT_FAILED and doc["error"] == "refused"


# ------------------------------------------------------------ nothing secret

# Made up, and put together at run time so the repository's own privacy scan does not take them for real ones.
SECRET_KEY = "wJalrXUtnFEMI/K7MDENG/" + "bPxRfiCYMADEUPKEY1"
KEY_ID = "AKIA" + "IOSFODNN7MADEUP1"
SESSION = "FwoGZXIvYXdz" + "EMADEUPSESSION" + "0123456789abcdef"
CONSOLE_WORDS = "made-up-console-" + "q" * 40
OTHER_ACCOUNT = "9999" + "8888" + "7777"
EMAIL = "pat" + "@" + "example.com"
LEAKY = (f"User: arn:aws:sts::{OTHER_ACCOUNT}:assumed-role/Admin/{EMAIL} is not authorized; "
         f"key {KEY_ID} secret {SECRET_KEY}")
NEVER = [SECRET_KEY, KEY_ID, SESSION, CONSOLE_WORDS, OTHER_ACCOUNT, EMAIL, "assumed-role/Admin"]
KEY_PATTERNS = [r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b", r"aws_secret_access_key", r"SessionToken", r"SecretAccessKey"]


def secret_problems(text: str) -> list[str]:
    return [s for s in NEVER if s in text] + [m.group(0) for p in KEY_PATTERNS for m in re.finditer(p, text)]


@pytest.fixture
def planted(sample, monkeypatch, tmp_path):
    """Keys in the environment and in ~/.aws, and a console token in the token file: none may be printed."""
    import os
    from pathlib import Path
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", KEY_ID)
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", SECRET_KEY)
    monkeypatch.setenv("AWS_SESSION_TOKEN", SESSION)
    aws_dir = Path(os.environ["HOME"]) / ".aws"
    aws_dir.mkdir(parents=True, exist_ok=True)
    (aws_dir / "credentials").write_text(f"[default]\naws_access_key_id = {KEY_ID}\n"
                                         f"aws_secret_access_key = {SECRET_KEY}\naws_session_token = {SESSION}\n")
    Path(sample.settings.token_file).write_text(CONSOLE_WORDS + "\n")
    os.chmod(sample.settings.token_file, 0o600)
    return sample


def every_command(sm):
    names = sample_buckets(sm)
    return [*READS, *[[t[0], n, *t[1:]] for n in names for t in PER_BUCKET],
            ["check", "--region", "eu-west-1"], ["owners", "--refresh"]]


def test_no_key_token_or_secret_in_any_output(planted):
    for argv in every_command(planted):
        for tail in (["--json"], []):
            code, out, err = run([*argv, *tail], planted.aws)
            assert secret_problems(out + err) == [], (argv, tail, secret_problems(out + err))


class Leaky:
    """The sample account, but the named calls (or every call: "*") fail with an AWS answer whose own words hold a
    role session with a person's email, another account's number and a key: AWS's words are never shown."""

    sample = True

    def __init__(self, inner, ops=("*",), code="AccessDenied", account=False, exc=None):
        self.inner, self.ops, self.code, self.account, self.exc = inner, set(ops), code, account, exc

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def error(self, op):
        return self.exc(op) if self.exc else ClientError({"Error": {"Code": self.code, "Message": LEAKY}}, op)

    def account_id(self):
        if self.account:
            raise self.error("GetCallerIdentity")
        return self.inner.account_id()

    def s3(self, region):
        return self.client("s3", region)

    def client(self, service, region):
        inner, me = self.inner.client(service, region), self

        class Proxy:
            def __getattr__(self, name):
                fn = getattr(inner, name)
                if not callable(fn) or name.startswith("_"):
                    return fn

                def call(*a, **k):
                    if "*" in me.ops or name in me.ops:
                        raise me.error(name)
                    return fn(*a, **k)
                return call
        return Proxy()


def endpoint_error(op):
    return EndpointConnectionError(endpoint_url=f"https://s3.amazonaws.com/?who={LEAKY}")


FAILING = [{"ops": ["*"]}, {"ops": ["list_buckets"]}, {"ops": ["get_bucket_tagging"]}, {"ops": ["get_bucket_policy"]},
           {"ops": ["get_bucket_location"]}, {"ops": ["get_bucket_encryption", "get_bucket_lifecycle_configuration"]},
           {"ops": ["list_analyzers", "list_findings", "list_findings_v2"]},
           {"ops": ["list_roles", "list_users", "list_groups", "list_instances"]},
           {"ops": [], "account": True}, {"ops": ["*"], "code": "SomethingNew"}, {"ops": ["*"], "code": "ExpiredToken"},
           {"ops": ["*"], "exc": endpoint_error}, {"ops": [], "account": True, "exc": endpoint_error}]


@pytest.mark.parametrize("how", FAILING, ids=lambda h: (",".join(h["ops"]) or "account")[:30] + h.get("code", ""))
def test_aws_own_error_words_never_reach_the_output(how, sample):
    aws = Leaky(sample.aws, **how)
    for argv in every_command(sample)[:40] + [["check", "--fix-plan"], ["check", "--save"]]:
        code, out, err = run([*argv, "--json"], aws)
        assert secret_problems(out + err) == [], (argv, how, secret_problems(out + err), out[:300])
        doc = json.loads(out)
        if code == EXIT_FAILED:
            assert problems(doc, ERROR) == [], (argv, doc)
        code, out, err = run(argv, aws)
        assert secret_problems(out + err) == [], (argv, how, "text")


def test_a_check_that_cannot_read_some_buckets_names_aws_codes_only(sample):
    aws = Leaky(sample.aws, ops=["get_bucket_policy"], code="InternalError")
    code, doc = follows(["check"], aws)
    assert code == EXIT_DIFFERS and doc["errors"]
    assert {e["error"] for e in doc["errors"]} == {"InternalError"}


# ------------------------------------------------------------ account numbers

ACCOUNT_NUMBER = re.compile(r"(?<![0-9A-Za-z])[0-9]{12}(?![0-9A-Za-z])")   # not inside a checksum


def allowed_accounts(sm) -> set[str]:
    """The signed-in account and the accounts the settings name (in lists, tables and ARNs)."""
    s = sm.settings.to_dict()
    return {sm.aws.account_id(), *ACCOUNT_NUMBER.findall(json.dumps(s))}


def test_every_account_number_is_the_signed_in_one_or_from_the_settings(sample, tmp_path):
    allowed = allowed_accounts(sample)
    for argv in every_command(sample):
        _, out, _ = run([*argv, "--json"], sample.aws)
        # a path of the test's own temp folder can hold digits: take it out before looking
        found = set(ACCOUNT_NUMBER.findall(out.replace(str(tmp_path), "")))
        assert found <= allowed, (argv, found - allowed)


def test_another_accounts_number_in_a_bucket_policy_is_the_bucket_not_the_tool(sample):
    """Reads show what the bucket holds (a grant to an account the settings name); nothing is added."""
    _, doc = doc_of(["check"], sample.aws)
    seen = set(ACCOUNT_NUMBER.findall(json.dumps(doc)))
    assert seen <= allowed_accounts(sample)


@pytest.mark.parametrize("argv", [["new", *NEW[1:], "--offline"], ["setup", "--offline"],
                                  ["setup", "--offline", "--kms", "--log-buckets"]],
                         ids=lambda a: " ".join(a)[:40])
def test_offline_plans_hold_a_placeholder_not_the_signed_in_account(argv, sample, monkeypatch):
    bare = replace(sample.settings, kms_keys={}, access_log_buckets={}, org_accounts={}, grant_accounts=(),
                   replication_accounts=(), event_accounts=(), role_arn="", backup_role_arn="",
                   replication_role_arn="")
    monkeypatch.setattr(cli.LAST_GOOD, "load", lambda path=None, **k: (bare, "", []))

    class NoAccount:
        def __getattr__(self, name):
            raise AssertionError(f"asked AWS ({name})")
    code, out, _ = run([*argv, "--json"], NoAccount())
    if code == EXIT_FAILED:
        pytest.skip(json.loads(out)["message"])
    doc = json.loads(out)
    assert doc["plan"]["account_id"] == "<account-id>"
    assert ACCOUNT_NUMBER.findall(out) == [], argv


def test_error_documents_hold_no_account_number_aws_gave(sample):
    for how in FAILING:
        for argv in (["check"], ["who", "crm-prod-use1-k3x9"], ["limit", "crm-prod-use1-k3x9", "5"]):
            code, out, _ = run([*argv, "--json"], Leaky(sample.aws, **how))
            if code == EXIT_FAILED:
                assert ACCOUNT_NUMBER.findall(out) == [], (argv, how, out)


# ------------------------------------------------------------ tips and sizes after a check that found no buckets

def test_a_check_with_no_buckets_leaves_no_tips_or_sizes_for_gone_buckets():
    """A bucket deleted since its numbers were kept (request metrics on, over its limit) is no tip and not "over"
    once a check has run and found no managed buckets; it was kept as if there were no check at all."""
    from tidewater_s3 import limits as LIMITS
    from tidewater_s3 import tips as TIPS
    s = Settings(size_limits={"gone-prod-use1-a1b2": 1}, request_metrics_cents_per_month=500)
    stats = {"per_bucket": {"gone-prod-use1-a1b2": {"size_gb": 50.0, "region": "us-east-1"}}}
    assert TIPS.tips(stats, None, s, ["gone-prod-use1-a1b2"])                      # no check yet: kept
    assert LIMITS.sizes(stats, None, s)
    assert TIPS.tips(stats, {"buckets": []}, s, ["gone-prod-use1-a1b2"]) == []     # a check that found none
    assert LIMITS.sizes(stats, {"buckets": []}, s) == []
    damaged = {"buckets": [None, {"bucket": 5}]}                                    # nothing readable: as no check
    assert TIPS.tips(stats, damaged, s, ["gone-prod-use1-a1b2"])
    assert LIMITS.sizes(stats, damaged, s)
