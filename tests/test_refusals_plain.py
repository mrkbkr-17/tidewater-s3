"""Every refusal says in one plain line what went wrong and how to fix it.

The scan reads every refusal in the source (PlanRefused field words, problems[...] = words, FilesRefused,
SettingsError, PlanError, OrgReadError, HttpError and NotFound in the console service, and the command line's
fail(...) lines), puts a stand-in for each {value}, and fails when one, as the tool shows it (refusals.plain), is
not one line or says no step. SampleError is left out: it stands in for AWS's own error codes in sample mode, and
those go through trouble.py's words like a real AWS answer. Then real runs on the made-up sample: the command line
in text and --json, and the console service's 422s. No AWS calls.
"""
from __future__ import annotations

import ast
import io
import json
import pathlib
import re
import socket
from datetime import datetime, timezone

import pytest

from tidewater_s3 import cli
from tidewater_s3 import refusals as R
from tidewater_s3.web import ADMINS_ONLY
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings
from tidewater_s3.files import FilesRefused
from tidewater_s3.recipe import PlanRefused

SRC = pathlib.Path(__file__).resolve().parents[1] / "src" / "tidewater_s3"
STAND_IN = "VALUE"
# Refusals and where their words go: the kind of fix plain() may add when no entry has one.
KINDS = {"PlanRefused": "", "FilesRefused": "", "SettingsError": "settings", "PlanError": "plan",
         "OrgReadError": "", "HttpError": "", "NotFound": "", "fail": ""}
# Messages that end with words made at run time, which say the step: trouble.py's words for an AWS answer, or an
# account's reason (_account_words). Words with no letters of their own ("VALUE: VALUE") are scanned where made.
# Functions that return a field's problem words (None when the value is good); their words become refusals.
PROBLEM_FUNCTIONS = {"_check", "name_problem", "chosen_name_problem", "pattern_hyphen_problem", "tag_count_problem", "namespaces_wrong"}
RUNTIME_TAIL = {"Could not read this bucket (VALUE). VALUE", "Account VALUE: VALUE"}


def _words(node: ast.AST, named: dict[str, ast.AST] | None = None) -> str | None:
    """The words of a string, f-string or + of strings, a stand-in for each value; None for anything else.
    named: the words kept under a name in capitals; an f-string that starts from one is read with its words in place."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        first = node.values[:1]
        return "".join(v.value if isinstance(v, ast.Constant)
                       else (_words((named or {}).get(ast.unparse(v.value), v)) if v in first else None) or STAND_IN for v in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        a, b = _words(node.left, named), _words(node.right, named)
        if a is None and b is None:
            return None
        return (a if a is not None else STAND_IN) + (b if b is not None else STAND_IN)
    if isinstance(node, ast.IfExp):
        a = _words(node.body, named)
        return a if a is not None else _words(node.orelse, named)
    return None


def named_words(tree: ast.Module) -> dict[str, ast.AST]:
    """The words a file keeps under a name in capitals, by the name as that file writes it: its own (METRICS_OFF), and those
    of the package's files it imports (METRICS.ALREADY_ON, OUT_TAKEN)."""
    def own(t: ast.Module) -> dict[str, ast.AST]:
        return {a.id: n.value for n in t.body if isinstance(n, ast.Assign) for a in n.targets
                if isinstance(a, ast.Name) and a.id.isupper() and _words(n.value) is not None}

    def file(name: str) -> dict[str, ast.AST]:
        path = SRC / (name.replace(".", "/") + ".py")
        return own(ast.parse(path.read_text(encoding="utf-8"))) if path.is_file() else {}

    names = own(tree)
    for n in ast.walk(tree):
        if not isinstance(n, ast.ImportFrom) or n.level != 1:
            continue
        for a in n.names:
            called = a.asname or a.name
            if n.module is None:
                names.update({f"{called}.{k}": v for k, v in file(a.name).items()})
            elif a.name.isupper() and a.name in (there := file(n.module)):
                names[called] = there[a.name]
    return names


def _branches(node: ast.AST) -> list[ast.AST]:
    """Both sides of an if-else, each scanned on its own."""
    return _branches(node.body) + _branches(node.orelse) if isinstance(node, ast.IfExp) else [node]


def scan() -> list[tuple[str, int, str, str, str]]:
    """(file, line, kind, field, words) for every refusal in the source with words of its own."""
    found: list[tuple[str, int, str, str, str]] = []

    def add(f: pathlib.Path, line: int, kind: str, field: str, node: ast.AST) -> None:
        for branch in _branches(node):
            words = _words(names.get(ast.unparse(branch), branch), names)
            if words is not None and re.search(r"[A-Za-z]", words.replace(STAND_IN, "")) and words not in RUNTIME_TAIL:
                found.append((str(f.relative_to(SRC)), line, kind, field, words))

    for f in sorted(SRC.rglob("*.py")):
        if f.name == "sample.py":
            continue   # AWS codes in sample mode
        tree = ast.parse(f.read_text(encoding="utf-8"))
        names = named_words(tree)
        for n in ast.walk(tree):
            if isinstance(n, ast.Call):
                fn = n.func
                name = fn.id if isinstance(fn, ast.Name) else fn.attr if isinstance(fn, ast.Attribute) else ""
                name = "FilesRefused" if name == "FilesRefused" else name
                if name in KINDS and name != "fail" and n.args:
                    arg = n.args[1] if name == "HttpError" and len(n.args) > 1 else n.args[0]
                    if name == "HttpError" and isinstance(n.args[0], ast.Constant) and n.args[0].value >= 500:
                        if not (isinstance(arg, ast.Constant) or isinstance(arg, ast.JoinedStr)):
                            continue
                    if isinstance(arg, ast.Dict):
                        for k, v in zip(arg.keys, arg.values):
                            add(f, n.lineno, name, k.value if isinstance(k, ast.Constant) else STAND_IN, v)
                    else:
                        add(f, n.lineno, name, "", arg)
                if name == "fail" and len(n.args) >= 5:
                    kind = n.args[3].value if isinstance(n.args[3], ast.Constant) else ""
                    add(f, n.lineno, "fail:" + str(kind), "", n.args[4])
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in PROBLEM_FUNCTIONS:
                for r in ast.walk(n):
                    if isinstance(r, ast.Return) and r.value is not None:
                        add(f, r.lineno, "PlanRefused", n.name, r.value)
            if isinstance(n, ast.Assign) and len(n.targets) == 1:
                t = n.targets[0]
                if isinstance(t, ast.Subscript) and isinstance(t.value, ast.Name) and "problems" in t.value.id:
                    key = t.slice.value if isinstance(t.slice, ast.Constant) else STAND_IN
                    add(f, n.lineno, "PlanRefused", str(key), n.value)
                if isinstance(t, ast.Name) and "problems" in t.id and isinstance(n.value, ast.Dict):
                    for k, v in zip(n.value.keys, n.value.values):
                        if k is not None:
                            add(f, n.lineno, "PlanRefused", k.value if isinstance(k, ast.Constant) else STAND_IN, v)
    return found


FOUND = scan()


def _kind(kind: str) -> str:
    return kind.split(":", 1)[1] if kind.startswith("fail:") else KINDS[kind]


def test_the_scan_finds_the_refusals():
    kinds = {k.split(":")[0] for _, _, k, _, _ in FOUND}
    assert len(FOUND) > 450
    assert {"PlanRefused", "FilesRefused", "SettingsError", "PlanError", "HttpError", "NotFound", "fail"} <= kinds


@pytest.mark.parametrize("where,line,kind,field,words", FOUND,
                         ids=[f"{w}:{ln}:{fd}" for w, ln, _, fd, _ in FOUND])
def test_every_refusal_is_one_plain_line_with_its_step(where, line, kind, field, words):
    shown = R.plain(words, _kind(kind))
    assert "\n" not in shown and "  " not in shown.strip(), shown
    # The sentence for somebody who is no admin is the owner's own and has no step (docs/errors.md says what to do).
    assert R.has_step(shown) or words == ADMINS_ONLY, f"{where}:{line} says no step: {shown!r}"
    assert not re.search(r"\b(None(?! of these )|Traceback|Exception|KeyError|ValueError|TypeError)\b", shown), shown
    assert len(shown) <= 400, shown


def test_no_fix_entry_is_unused_or_hidden():
    used = {R.entry_for(w) for _, _, _, _, w in FOUND} - {None}
    # Entries also used by words built at run time (the region refusal, joined lists).
    runtime = {"* are not AWS region names*", "there is no such bucket in this account", "* is not an AWS region name*",
               "cannot read the * access-log bucket*"}
    unused = [start for i, (start, _) in enumerate(R.FIXES) if i not in used and start not in runtime]
    assert not unused, unused


def test_no_entry_adds_a_step_to_words_that_say_one():
    """A fix entry is for words with no step; one matching words that have their step would say it twice."""
    for where, line, kind, _, words in FOUND:
        i = R.entry_for(words)
        if i is not None:
            assert not R.STEP.search(words.replace(STAND_IN, "x")), (where, line, words, R.FIXES[i][0])


def test_every_fix_is_a_step_and_a_sentence():
    for start, fix in R.FIXES:
        assert R.has_step(fix), (start, fix)
        assert fix[0].isupper() and fix.endswith("."), fix
    for fix in R.KIND_FIXES.values():
        assert R.has_step(fix) and fix.endswith(".")


def test_plain_adds_the_fix_once():
    once = R.plain("S3 allows 50 tags on a bucket; the tool sets 12, so keep 38 of your own at most")
    assert R.plain(once) == once
    assert once.count("Remove a tag") == 1
    assert R.plain("one of a, b") == "pick one of a, b"
    assert R.plain("is not an S3 bucket name").startswith("is not an S3 bucket name. Check the name")
    # A name that holds a step word does not hide the entry's fix.
    assert "Check the name" in R.plain("There is no bucket run-check-logs in this account.")
    assert R.plain("two\nlines") == "two lines"


def test_plan_refused_and_files_refused_carry_the_step():
    e = PlanRefused({"tags": "S3 allows 50 tags on a bucket; the tool sets 12, so keep 38 of your own at most", "do": "one of list, show"})
    assert e.problems["tags"].endswith("then try again.")
    assert e.problems["do"] == "pick one of list, show"
    again = PlanRefused({**e.problems})
    assert again.problems == e.problems
    assert "\n" not in str(e)
    assert str(FilesRefused("S3 takes files up to 48.8 TB.")).endswith("Split the file into smaller ones.")


# ------------------------------------------------------------------ real runs (made-up sample, no AWS)

NOW = datetime(2026, 12, 18, 9, 0, tzinfo=timezone.utc)


@pytest.fixture
def sample(tmp_path, monkeypatch):
    import boto3

    def refused(*a, **k):
        raise AssertionError("reached for AWS or the network")
    monkeypatch.setattr(boto3, "Session", refused)
    monkeypatch.setattr(boto3, "client", refused)
    monkeypatch.setattr(socket.socket, "connect", refused)
    sm = Sample(Settings(token_file=str(tmp_path / "console.token"), tag_rules_file=str(tmp_path / "tags.toml")),
                now=lambda: NOW, folder=tmp_path / "state")
    monkeypatch.setattr(cli.LAST_GOOD, "load", lambda path=None, **k: (sm.settings, "", []))
    yield sm
    sm.close()


def _run(argv, aws=None):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(argv, aws=aws, out=out, err=err, inp=io.StringIO(""))
    return code, out.getvalue(), err.getvalue()


def _managed(sm) -> str:
    return next(n for n in sorted(sm.aws.world.buckets) if n.startswith("chen-li-"))


def _refusals(sm):
    b = _managed(sm)
    return [["cors", b, "read", "https://a.example.com:99999"], ["limit", b, "lots"], ["check", "--region", "mars-1"],
            ["change", "Bad_Name", "--retention", "30"], ["tiering", b, "on", "--archive", "1"],
            ["network", b, "only", "--vpce", "nope"], ["backup", b, "weekly", "--days", "0"],
            ["change", b, "--tag", "x" * 200 + "=y"]]


def test_cli_refusals_are_one_line_each_with_their_step(sample):
    for argv in _refusals(sample):
        code, out, err = _run(argv, aws=sample.aws)
        assert code == 1 and not out, (argv, out, err)
        lines = err.splitlines()
        assert lines and all(ln.startswith(("Refused: ", "Error (")) for ln in lines), (argv, err)
        assert all(R.has_step(ln) for ln in lines), (argv, err)


def test_cli_json_refusals_carry_the_same_words(sample):
    for argv in _refusals(sample):
        code, out, err = _run([*argv, "--json"], aws=sample.aws)
        doc = json.loads(out)
        assert code == 1 and doc["status"] == "error", (argv, doc)
        assert "\n" not in doc["message"] and R.has_step(doc["message"]), (argv, doc)
        for words in (doc.get("problems") or {}).values():
            assert R.has_step(words), (argv, words)
        if doc.get("problems"):
            code, _, text = _run(argv, aws=sample.aws)
            assert text.splitlines() == [f"Refused: {k}: {v}" for k, v in doc["problems"].items()]


def test_cli_settings_error_says_where_to_fix_it(tmp_path):
    bad = tmp_path / "s.toml"
    bad.write_text("serve_port = 70000\n", encoding="utf-8")
    code, out, err = _run(["settings", "--settings", str(bad)])
    assert code == 1 and err.count("\n") == 1 and err.startswith("Error (settings): "), err
    assert "Fix it in the settings file" in err
    code, out, err = _run(["settings", "--json", "--settings", str(bad)])
    doc = json.loads(out)
    assert doc["error"] == "settings" and "Fix it in the settings file" in doc["message"]


def test_cli_plan_file_error_says_how_to_fix_it(sample, tmp_path):
    plan = tmp_path / "plan.json"
    plan.write_text("{not json", encoding="utf-8")
    code, out, err = _run(["apply", str(plan)], aws=sample.aws)
    assert code == 1 and err.count("\n") == 1 and R.has_step(err), err


def test_console_service_422_is_one_line_with_the_step(sample):
    from tidewater_s3.web import BucketsTool, S3Service, openapi_doc
    tool = BucketsTool(sample.settings, sample.aws, sample.state, clock=lambda: NOW.timestamp())
    svc = S3Service(tool, open=True, tool_id=sample.settings.plugin_id, openapi_doc=openapi_doc())
    b = _managed(sample)
    for fields in ({"choice": "on", "archive_days": "1"}, {"choice": "sometimes"}):
        body = {"type": "s3_bucket", "action": "tiering", "bucket": b, "fields": fields}
        status, doc = svc.handle("POST", "/v1/plan", {"content-type": "application/json"}, json.dumps(body).encode())
        assert status == 422 and "\n" not in doc["message"] and R.has_step(doc["message"]), doc
        assert all(R.has_step(v) for v in doc["problems"].values()), doc
        status, doc = svc.handle("POST", "/v1/plan", {"content-type": "application/json"},
                                 json.dumps({**body, "refusal": "plain"}).encode())
        assert status == 422 and R.has_step(doc["message"]) and doc["message"].endswith("."), doc
    status, doc = svc.handle("GET", "/v1/pages/no-such-page", {}, b"")
    assert status == 404 and R.has_step(doc["message"]), doc


@pytest.mark.parametrize("folder", ["/tmp/fresh-install-x", "/srv/moto-ci-fix/run", "C:/Users/me/try again"])
def test_a_path_in_the_words_is_no_step(folder):
    """A plan file in a folder named like a step still gets the plan step
    (the job's own temp folder held "install")."""
    words = f"the plan file cannot be read (permission denied): {folder}/plan.json"
    assert not R.has_step(words)
    assert R.fix_for(words, "plan") == R.KIND_FIXES["plan"]
    assert R.has_step("Run tw-s3 check, then see /tmp/report")
