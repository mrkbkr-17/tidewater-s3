"""Errors that are caught and not passed on.

Two things are checked. First, the cases this job put right: each now says what went wrong. Second, a rule for the whole package: where
the code catches a wide error (Exception, OSError, or a bare except) and goes on without a word, a comment beside it says why silence is
right. A new quiet catch without one fails here, so somebody has to think about it.

A catch that names the one error it expects (not a date, not a number, a tag changed by hand) is an answer and not a quiet error, and is
left to its function's own tests. Offline: temp folders, sample mode's made-up account and made-up answers; no network.
"""

from __future__ import annotations

import ast
import json
import tokenize
from pathlib import Path

import pytest
from botocore.exceptions import ClientError

import tidewater_s3
import tidewater_s3.console_settings as console_settings
from tidewater_s3 import alive as ALIVE
from tidewater_s3 import carry_on as CARRY
from tidewater_s3 import history as H
from tidewater_s3 import keep as KEEP
from tidewater_s3 import tables as T
from tidewater_s3 import undo as UNDO
from tidewater_s3.cli import EXIT_OK
from tidewater_s3.settings import from_dict
from tidewater_s3.setup import SetupPlan, _plan_inventory_writes

from test_cli_coverage import AccountAws, no_aws, run, setup_settings  # noqa: F401  (two are fixtures)
from test_tables import LAKE, ME, sm, tool  # noqa: F401  (sm is a fixture)

SRC = Path(tidewater_s3.__file__).parent
ACCOUNT, REGION = "111122223333", "us-east-1"
DAY = {"a": {"2026-12-15": [1.0, 1, 0.1]}}


def refused(code: str, operation: str = "GetBucketTagging") -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": "made up"}}, operation)


# ------------------------------------------------------------ put right: a size history that cannot be read is kept

@pytest.mark.parametrize("body", [b"\xff\xfe", b'{"buckets": {"a": {"days"', b"[]", b'{"buckets": []}'])
def test_a_history_that_cannot_be_read_is_kept_beside_the_new_one(tmp_path, body):
    (tmp_path / H.HISTORY_FILE).write_bytes(body)
    doc = H.History(tmp_path).merge(DAY)
    assert (tmp_path / H.DAMAGED_FILE).read_bytes() == body            # before: written over without a trace
    assert doc["started_anew"] == {"kept": H.DAMAGED_FILE}
    kept = json.loads((tmp_path / H.HISTORY_FILE).read_text())
    assert kept["buckets"]["a"]["days"] == DAY["a"] and kept["started_anew"] == {"kept": H.DAMAGED_FILE}
    assert H.History(tmp_path).read()["buckets"]["a"]["days"] == DAY["a"]


@pytest.mark.parametrize("body", [None, b"", b'{"buckets": {}}'])
def test_no_history_an_empty_one_or_a_good_one_leaves_nothing_beside_it(tmp_path, body):
    if body is not None:
        (tmp_path / H.HISTORY_FILE).write_bytes(body)
    doc = H.History(tmp_path).merge(DAY)
    assert not (tmp_path / H.DAMAGED_FILE).exists() and "started_anew" not in doc


def test_a_damaged_bucket_entry_alone_does_not_set_the_history_aside(tmp_path):
    (tmp_path / H.HISTORY_FILE).write_text(json.dumps({"buckets": {"a": {"days": DAY["a"]}, "b": "text"}}))
    H.History(tmp_path).merge({"c": {"2026-12-15": [2.0, 2, 0.2]}})
    assert not (tmp_path / H.DAMAGED_FILE).exists()
    assert set(H.History(tmp_path).read()["buckets"]) == {"a", "c"}


# ------------------------------------------------------------ put right: a table bucket whose tags cannot be read

def test_a_table_bucket_whose_tags_cannot_be_read_is_not_called_made_by_hand(sm, monkeypatch):  # noqa: F811
    whole = T.tags_of

    def one_refused(client, arn):
        if arn.endswith("/" + LAKE):
            raise refused("AccessDeniedException", "ListTagsForResource")
        return whole(client, arn)
    monkeypatch.setattr(T, "tags_of", one_refused)
    doc = T.listing(sm.aws, sm.aws.account_id(), sm.settings)
    lake = next(b for b in doc["buckets"] if b["name"] == LAKE)
    others = [b for b in doc["buckets"] if b["name"] != LAKE]
    assert lake["unread"] and lake["managed"] is False and all("unread" not in b for b in others)
    line = next(x for x in T.list_text(doc).splitlines() if x.startswith(LAKE + " "))
    assert T.UNREAD_MADE in line and "by hand" not in line                # before: "by hand (listed only)"
    page = tool(sm).page("tables", {}, ME)
    row = next(r for r in page["rows"] if r["title"] == LAKE)
    assert row["status"] == "Its tags could not be read just now" and row["facets"]["made"] == "Not known"
    assert "the tags could not be read just now" in json.dumps(page) and "who made it is not known" in json.dumps(page)


def test_table_buckets_whose_tags_are_read_say_who_made_them_as_before(sm):  # noqa: F811
    doc = T.listing(sm.aws, sm.aws.account_id(), sm.settings)
    assert all("unread" not in b for b in doc["buckets"])
    assert "by hand (listed only)" in T.list_text(doc) and T.UNREAD_MADE not in T.list_text(doc)


# ------------------------------------------------------------ put right: setup and a log bucket whose tags cannot be read

class LogBucket:
    def __init__(self, error: Exception | None = None, tags: dict[str, str] | None = None) -> None:
        self.error, self.tags, self.asked = error, tags or {}, []

    def get_bucket_tagging(self, **kw):
        self.asked.append("GetBucketTagging")
        if self.error:
            raise self.error
        return {"TagSet": [{"Key": k, "Value": v} for k, v in self.tags.items()]}

    def get_bucket_policy(self, **kw):
        self.asked.append("GetBucketPolicy")
        return {"Policy": "{}"}


def inventory_plan(log: LogBucket) -> SetupPlan:
    plan = SetupPlan(ACCOUNT)
    settings = from_dict({"regions": [REGION], "access_log_buckets": {REGION: "my-logs"}})
    _plan_inventory_writes(plan, settings, lambda *a: log, ACCOUNT, REGION, "my-logs", named=True)
    return plan


@pytest.mark.parametrize("error", [refused("AccessDenied"), refused("SlowDown"), TimeoutError("no answer")])
def test_setup_says_when_a_log_buckets_tags_cannot_be_read(error):
    log = LogBucket(error)
    plan = inventory_plan(log)
    said = " ".join(plan.already)
    assert "my-logs: cannot read its tags" in said and "is not known" in said
    assert "this setup did not make it" not in said and "no tag says this setup made it" not in said                           # before: said so without knowing
    assert plan.calls == [] and plan.refused == [] and log.asked == ["GetBucketTagging"]     # and it is left as it is


@pytest.mark.parametrize("log", [LogBucket(refused("NoSuchTagSet")), LogBucket(tags={"ManagedBy": "somebody-else"})])
def test_setup_still_leaves_a_log_bucket_it_did_not_make(log):
    plan = inventory_plan(log)
    assert any("not made by this setup" in a for a in plan.already) and "cannot read its tags" not in " ".join(plan.already)
    assert plan.calls == [] and log.asked == ["GetBucketTagging"]


# ------------------------------------------------------------ put right: setup when the console's role line cannot be kept

def unwritable(*a, **k):
    raise KEEP.StateFolderError("/made/up/state", OSError(28, "No space left on device"))


def test_setup_says_when_its_result_cannot_be_kept_for_the_settings_page(setup_settings, monkeypatch):  # noqa: F811
    monkeypatch.setattr(console_settings, "save_role_check", unwritable)
    code, out, _ = run(["setup"], AccountAws())
    assert code == EXIT_OK and "Dry run" in out                           # setup itself goes on, as before
    assert out.count("Note: the console's Settings page does not know of this run") == 1
    assert "cannot be written" in out
    code, out, _ = run(["setup", "--apply"], AccountAws())
    assert code == EXIT_OK and "Result: done." in out                     # the role is made: never told as a failure
    assert out.rstrip().splitlines()[-1].startswith("Note: the console's Settings page does not know of this run")


def test_setup_says_nothing_of_the_kind_when_it_is_kept(setup_settings):  # noqa: F811
    code, out, _ = run(["setup"], AccountAws())
    assert code == EXIT_OK and "Settings page does not know" not in out
    code, out, _ = run(["setup", "--apply", "--json"], AccountAws())
    assert code == EXIT_OK and json.loads(out)["status"] == "done"


# ------------------------------------------------------------ silence that is right, shown on a few of the kinds

def test_a_folder_that_takes_no_files_takes_no_locks_and_the_work_goes_on(tmp_path):
    assert ALIVE.claim(tmp_path / "none" / ".x.running") == (ALIVE.FREE, None)
    assert ALIVE.take(tmp_path / "none" / ".x.running") == (ALIVE.FREE, None)


def test_a_file_brought_back_counts_also_when_its_note_cannot_be_written(tmp_path):
    brought = CARRY.Brought(tmp_path / "state", "restore", "bucket", "folder/")
    brought._path = tmp_path / "none" / "x.restored"        # a folder that is gone meanwhile
    brought.add("folder/a.csv", "v1")            # no error: the file is back in S3 either way
    brought.close(whole=False)


def test_a_write_that_fails_raises_the_first_error_and_leaves_no_temp_file(tmp_path, monkeypatch):
    def full(*a, **k):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(KEEP.os, "replace", full)
    with pytest.raises(KEEP.StateFolderError) as e:
        KEEP.write_whole(tmp_path / "x.json", "{}")
    assert "cannot be written" in e.value.words and list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("body", [b"\xff\xfe", b"{", b"[]", b'{"kind": "something else"}'])
def test_an_undo_note_that_cannot_be_read_counts_for_nothing(tmp_path, body):
    (tmp_path / "note-x.json").write_bytes(body)
    assert UNDO._load(tmp_path / "note-x.json") is None
    assert UNDO.made_bucket(tmp_path, "abc") is False and UNDO.made_bucket(tmp_path / "none", "abc") is False


# ------------------------------------------------------------ the rule: a quiet catch says why

WIDE = {"Exception", "BaseException", "OSError"}
# Another job is changing the console's Files card (this job was told to keep off it): its part of web.py is looked at when that
# job is in. Nothing else is left out.
LEFT_OUT = {"web.py": ("the Files card", "forms")}


def comment_lines(path: Path) -> set[int]:
    with tokenize.open(path) as f:
        return {t.start[0] for t in tokenize.generate_tokens(f.readline) if t.type == tokenize.COMMENT}


def caught(handler: ast.ExceptHandler) -> set[str]:
    if handler.type is None:
        return {"BaseException"}
    kinds = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return {ast.unparse(k).split(".")[-1] for k in kinds}


def quiet(handler: ast.ExceptHandler) -> bool:
    """It goes on with a fixed answer: nothing is raised, nothing is called, and the error itself is not looked at."""
    inside = [n for stmt in handler.body for n in ast.walk(stmt)]
    return not any(isinstance(n, (ast.Raise, ast.Call)) for n in inside) and \
        not any(isinstance(n, ast.Name) and n.id == handler.name for n in inside)


def left_out(path: Path, lines: list[str]) -> range:
    if path.name not in LEFT_OUT:
        return range(0)
    first, after = LEFT_OUT[path.name]
    marks = [i + 1 for i, text in enumerate(lines) if text.strip().startswith("# -----")]
    start = next(i for i in marks if first in lines[i - 1])
    return range(start, next(i for i in marks if i > start and after in lines[i - 1]))


def quiet_catches(path: Path) -> list[tuple[int, bool]]:
    """(line, whether a comment beside it says why) for each quiet catch of a wide error and each suppress() block."""
    text = path.read_text(encoding="utf-8")
    comments, skip, out = comment_lines(path), left_out(path, text.splitlines()), []
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.ExceptHandler) and caught(node) & WIDE and quiet(node):
            out.append((node.lineno, bool(comments & set(range(node.lineno, node.end_lineno + 1)))))
        elif isinstance(node, ast.With) and any("suppress(" in ast.unparse(i.context_expr) for i in node.items):
            out.append((node.lineno, bool(comments & set(range(node.lineno, node.end_lineno + 1)))))
    return sorted((line, said) for line, said in out if line not in skip)


def test_every_quiet_catch_of_a_wide_error_says_why_in_a_comment():
    found = {p: quiet_catches(p) for p in sorted(SRC.rglob("*.py"))}
    unsaid = [f"{p.relative_to(SRC)}:{line}" for p, rows in found.items() for line, said in rows if not said]
    assert unsaid == [], ("an error is caught here and nothing is said or done about it: say what went wrong and what to do, or add "
                          "a comment on why silence is right (tests/test_quiet_errors.py)")
    assert sum(len(rows) for rows in found.values()) > 100       # the rule looks at something


def test_the_rule_tells_a_quiet_catch_from_one_that_says_or_does_something(tmp_path):
    (tmp_path / "m.py").write_text('''
def a():
    try:
        x()
    except Exception:
        return None
def b():
    try:
        x()
    except Exception:  # cannot tell: the caller says so
        return None
def c():
    try:
        x()
    except Exception as e:
        return words(e)
def d():
    try:
        x()
    except ValueError:
        return None
def e():
    try:
        x()
    except (OSError, ValueError):
        pass
def f():
    try:
        x()
    except:
        y = 1
def g():
    with suppress(OSError):
        x()
def h():
    try:
        x()
    except OSError:
        raise Gone()
''')
    assert quiet_catches(tmp_path / "m.py") == [(5, False), (10, True), (25, False), (30, False), (33, False)]


def test_no_script_or_hook_throws_an_exit_code_away_without_a_comment():
    root = SRC.parent.parent
    for path in [*sorted((root / "scripts").glob("*.sh")), *sorted((root / "hooks").iterdir())]:
        lines = path.read_text(encoding="utf-8").splitlines()
        for i, line in enumerate(lines):
            if "|| true" in line or "set +e" in line:
                near = lines[max(0, i - 2):i + 1]
                assert any("#" in x for x in near), f"{path.name}:{i + 1} drops an exit code and does not say why"
