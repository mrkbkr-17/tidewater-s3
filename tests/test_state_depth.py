"""The tool's own files, damaged and very deeply nested: every reader of the state folder and of the undo notes treats
them as unreadable, at the shared depth limit, on every Python.
Before, each reader left the limit to json.loads: Python 3.14 reads 20,000 levels, older versions stop at about
1,000, and some readers let that RecursionError out of the command. Each file here would be a good one but for one
member that is too deep, so only the depth decides. Made-up values; no AWS."""
from __future__ import annotations

import json

import pytest
from tidewater_toolkit.strict_json import Twice, once_each

from tidewater_s3 import carry_on as CARRY
from tidewater_s3 import goback as GOBACK
from tidewater_s3 import history as H
from tidewater_s3 import many as MANY
from tidewater_s3 import state as STATE
from tidewater_s3 import undo as UNDO
from tidewater_s3.depth import MAX_DEPTH, loads
from tidewater_s3.files import FilesRefused
from tidewater_s3.recipe import PlanRefused

# Just past the limit; within what every Python reads; past what the older ones read; past what 3.14 reads.
PAST = (MAX_DEPTH + 1, 900, 5000, 100_000)
BOTH = [(MAX_DEPTH, True), *((n, False) for n in PAST)]


def deep(doc: dict, n: int) -> str:
    """doc as JSON with one more member, so that the whole is n levels deep (doc itself is far shallower)."""
    return json.dumps({**doc, "extra": "@"}).replace('"@"', "[" * (n - 1) + "]" * (n - 1))


def test_the_helper_makes_the_depth_it_says():
    for n in (2, 5, MAX_DEPTH):
        doc, levels = json.loads(deep({"a": 1}, n)), 0
        while isinstance(doc, (dict, list)):
            doc, levels = (doc["extra"] if isinstance(doc, dict) else (doc[0] if doc else None)), levels + 1
        assert levels == n


def test_the_shared_reader_reads_to_the_limit_and_no_further():
    for n in (2, MAX_DEPTH - 1, MAX_DEPTH):
        assert loads(deep({"a": 1}, n)) == json.loads(deep({"a": 1}, n))
    for text in [*(deep({"a": 1}, n) for n in PAST), "[" * 100_000, '{"a":' * (MAX_DEPTH + 1), '{"a": ', ""]:
        with pytest.raises(ValueError):
            loads(text)
    assert loads(b'{"a": 1}') == {"a": 1}
    assert loads('{"a": "' + "[" * 5000 + '"}') == {"a": "[" * 5000}        # brackets in a text are no depth
    with pytest.raises(Twice):                                         # how to read is passed on
        loads('{"a": 1, "a": 2}', object_pairs_hook=once_each)


@pytest.mark.parametrize("n, read", BOTH)
def test_a_state_file(tmp_path, n, read):
    (tmp_path / STATE.DRIFT_FILE).write_text(deep({"reports": "2026-12-01T08:00:00Z"}, n))
    state = STATE.State(tmp_path)
    assert state.drift_since() == ({"reports": "2026-12-01T08:00:00Z"} if read else {})
    assert (state._read(STATE.DRIFT_FILE) is not None) is read


@pytest.mark.parametrize("n, read", BOTH)
def test_the_size_history(tmp_path, n, read):
    path = tmp_path / H.HISTORY_FILE
    path.write_text(deep({"buckets": {"reports": {"days": {"2026-12-01": [1, 2, 3]}}}}, n))
    body, history = path.read_bytes(), H.History(tmp_path)
    assert list(history.read()["buckets"]) == (["reports"] if read else [])
    kept = history._set_aside()                 # as before the history is written anew
    if read:
        assert kept is None and path.read_bytes() == body
    else:                                       # kept beside the new one, as any history that cannot be read
        assert kept == tmp_path / H.DAMAGED_FILE and kept.read_bytes() == body and not path.exists()


@pytest.mark.parametrize("n, read", BOTH)
def test_the_undo_notes(tmp_path, n, read):
    note = {"kind": UNDO.KIND, "plan_checksum": "c1", "action": "create", "status": "failed", "bucket": "reports",
            "account_id": "111122223333", "region": "eu-west-1", "calls": [{"operation": "CreateBucket", "made": "yes"}]}
    path = tmp_path / "20261201T080000Z-reports.json"
    path.write_text(deep(note, n))
    assert (UNDO._load(path) is not None) is read
    assert [p for p, _doc in UNDO._each(tmp_path)] == ([path] if read else [])
    assert UNDO.made_bucket(tmp_path, "c1") is read
    assert UNDO.made_here(tmp_path, "reports", "111122223333", "eu-west-1") is read


@pytest.mark.parametrize("n, read", BOTH)
def test_the_file_that_says_which_change_holds_a_bucket(tmp_path, n, read):
    path = tmp_path / ".bucket-0.claim"
    path.write_text(deep({"action": "create", "undo": False, "began": "2026-12-01T08:00:00Z"}, n))
    assert bool(UNDO._first(path)) is read      # words in brackets only: left out when it cannot be read


@pytest.mark.parametrize("n, read", BOTH)
def test_a_copy_under_way(tmp_path, n, read):
    place = CARRY.Place(tmp_path, "copy", "reports", "big.bin")
    place.close()
    left = {"kind": CARRY.KIND, "version": CARRY.VERSION, "upload_id": "u", "etag": "e", "sent": "1", "size": 10, "step": 5,
            "started_at": "2026-12-01T08:00:00Z"}
    place.path.write_text(deep(left, n))
    again = CARRY.Place(tmp_path, "copy", "reports", "big.bin")
    try:
        assert (again.doc is not None) is read          # None: the copy starts over
    finally:
        again.close()


@pytest.mark.parametrize("n, read", BOTH)
def test_the_files_a_restore_brought_back(tmp_path, n, read):
    first = CARRY.Brought(tmp_path, "restore", "reports", "closed/")
    first.add("closed/a.csv", "v1")
    first.close(whole=False)
    with open(first._path, "ab") as f:
        f.write(deep({"run": "2026-12-01T08:00:00Z", "key": "closed/b.csv", "version_id": "v2"}, n).encode() + b"\n")
    again = CARRY.Brought(tmp_path, "restore", "reports", "closed/")
    assert again.earlier == {"closed/a.csv": "v1", **({"closed/b.csv": "v2"} if read else {})}     # the good lines stay


@pytest.mark.parametrize("n, read", BOTH)
def test_the_undo_note_of_many_deleted_files(tmp_path, n, read):
    head = {"kind": MANY.KIND, "version": MANY.VERSION, "bucket": "reports", "account_id": "111122223333",
            "region": "eu-west-1", "folder": "old/", "count": 1, "started_at": "2026-12-01T08:00:00Z"}
    lines = [json.dumps(head), deep({"sending": [{"key": "old/a.csv", "version_id": "v1", "bytes": 3}]}, n)]
    path = tmp_path / "note.jsonl"
    path.write_text("".join(line + "\n" for line in lines))
    if read:
        assert list(MANY.read_note(str(path), str(tmp_path))["files"]) == ["old/a.csv"]
    else:
        with pytest.raises(FilesRefused) as e:
            MANY.read_note(str(path), str(tmp_path))
        assert "is damaged (line 2 is not whole)" in str(e.value)


@pytest.mark.parametrize("n, read", BOTH)
def test_an_undo_file_given_to_undo(tmp_path, n, read):
    path = tmp_path / "note.json"
    path.write_text(deep({"kind": "something else"}, n))
    with pytest.raises(PlanRefused) as e:
        GOBACK._read(path)
    assert ("the undo file is damaged (it is not whole JSON: cut short or edited)" in e.value.problems["file"]) is not read
