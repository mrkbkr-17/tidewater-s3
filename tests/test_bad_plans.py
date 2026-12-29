"""A plan file or an undo file that is cut short, edited by hand, from a newer version or for another bucket:
refused in one plain line that names the file and says what is wrong, before AWS is asked
anything, even who is signed in. The stand-in AWS (sample mode's made-up account) would answer: every question is counted, and there must be
none. The same for the undo note of tw-s3 rm --folder. Offline: boto3 and the network fail the tests."""

from __future__ import annotations

import io
import json

import pytest

import tidewater_s3.cli as cli
from tidewater_s3 import many as MANY
from tidewater_s3 import plan as PLAN
from tidewater_s3 import undo as UNDO
from test_partial_failure_replay import CHEN, CRM, made, no_aws, notes, run, world  # noqa: F401
from test_plan_tamper import ready, resealed
from test_undo_file import done, undo

KINDS = ["create", "change", "delete", "limit-on", "grant", "cors-on"]
UNDOABLE = ["create", "limit-on", "grant", "cors-on"]


class Asked:
    """The stand-in AWS, with every question put to it written down, also who is signed in."""

    def __init__(self, inner):
        self._inner, self.questions = inner, []

    def __getattr__(self, name):
        self.questions.append(name)
        return getattr(self._inner, name)


def other(name):
    return CRM if name != CRM else CHEN


def newer(doc):
    return resealed(doc, version=PLAN.PLAN_VERSION + 1, wishes=["a field of a later version"])


def twice(raw, name):
    """A second bucket name at the top: a reader sees one, the tool would take the other."""
    return '{"bucket": ' + json.dumps(name) + "," + raw.lstrip()[1:]


CUT, EDITED = "is cut short: its end is missing", "the plan file was changed after it was made"
# what happened to a plan file: (the file's new text, from its text and what it holds; the words)
PLANS = {
    "empty": (lambda raw, doc: "", "it is empty"),
    "cut short at once": (lambda raw, doc: raw[:1], CUT),
    "cut short in the middle": (lambda raw, doc: raw[: len(raw) // 2], CUT),
    "cut short before its last bracket": (lambda raw, doc: raw.rstrip()[:-1], CUT),
    "cut short after a bracket": (lambda raw, doc: raw[: raw.index("}") + 1], CUT),
    "its end lost in a crash": (lambda raw, doc: raw[:200] + chr(0) * 200, CUT),
    "a comma taken out": (lambda raw, doc: raw.replace(",", "", 1), "it was edited by hand, or is another kind of file"),
    "a value edited": (lambda raw, doc: {**doc, "notes": ["nothing to see"]}, EDITED),
    "a call taken out": (lambda raw, doc: {**doc, "calls": doc["calls"][1:]}, EDITED),
    "a field added": (lambda raw, doc: {**doc, "force": True}, EDITED),
    "its checksum taken out": (lambda raw, doc: {k: v for k, v in doc.items() if k != "checksum"}, EDITED),
    "a name given twice": (lambda raw, doc: twice(raw, other(doc["bucket"])), "it gives the same name twice"),
    "from a newer version": (lambda raw, doc: newer(doc), "made by a newer tw-s3"),
    "of a kind only a newer version makes": (lambda raw, doc: resealed(doc, action="later"), "does not make this kind of plan (later)"),
    "its bucket changed": (lambda raw, doc: {**doc, "bucket": other(doc["bucket"])}, EDITED),
    "another bucket everywhere": (lambda raw, doc: raw.replace(doc["bucket"], other(doc["bucket"])), EDITED),
    "an undo file": (lambda raw, doc: {"kind": UNDO.KIND, "version": UNDO.VERSION, "plan": doc}, "that is an undo file, not a plan file"),
}
DAMAGED = "the undo file is damaged"
UNDOS = {
    "empty": (lambda raw, doc: "", "it is not whole JSON: cut short or edited"),
    "cut short in the middle": (lambda raw, doc: raw[: len(raw) // 2], "it is not whole JSON: cut short or edited"),
    "cut short before its last bracket": (lambda raw, doc: raw.rstrip()[:-1], "it is not whole JSON: cut short or edited"),
    "its plan edited": (lambda raw, doc: {**doc, "plan": {**doc["plan"], "notes": ["x"]}}, "the plan in it was changed"),
    "its start edited": (lambda raw, doc: {**doc, "started": "yesterday"}, "it does not say when the apply started"),
    "its calls edited": (lambda raw, doc: {**doc, "calls": []}, "what it says was made is not its plan's calls"),
    "a name given twice": (lambda raw, doc: twice(raw, other(doc["bucket"])), "it gives the same name twice"),
    "from a newer version": (lambda raw, doc: {**doc, "version": UNDO.VERSION + 1}, "written by a newer tw-s3"),
    "its plan from a newer version": (lambda raw, doc: {**doc, "plan": newer(doc["plan"])}, "written by a newer tw-s3"),
    "of a kind only a newer version makes": (lambda raw, doc: {**doc, "action": "later", "plan": resealed(doc["plan"], action="later")},
                                             "if a newer tw-s3 wrote the file, upgrade this one"),
    "its bucket changed": (lambda raw, doc: {**doc, "bucket": other(doc["bucket"])}, "its bucket is not its plan's"),
    "another bucket everywhere": (lambda raw, doc: raw.replace(doc["bucket"], other(doc["bucket"])), "the plan in it was changed"),
    "a plan file": (lambda raw, doc: doc["plan"], "that is a plan file, not an undo file"),
}


def spoil(path, damage):
    raw = path.read_text()
    bad = damage(raw, json.loads(raw))
    path.write_text(bad if isinstance(bad, str) else json.dumps(bad))


def refused(argv, path, words, sm, aws):
    """Exit 1, one plain line with the file's name and the words, the same in --json; AWS asked nothing, nothing changed."""
    was, files, asked = world(sm), [(p.name, p.read_bytes()) for p in notes(sm)], Asked(aws)
    for more in ([], ["--json"]):
        code, text = run([*argv, *more], asked)
        said = json.loads(text)["message"] if more else text
        assert asked.questions == [], text
        assert code == 1 and words in said and path.name in said, text
        assert len(said.strip().splitlines()) == 1 and "Traceback" not in said, text
        assert not any(w in said for w in ("delimiter", "char ", "Expecting", "Unterminated", "KeyError")), text
    assert aws.writes() == [] and world(sm) == was
    assert [(p.name, p.read_bytes()) for p in notes(sm)] == files


# ------------------------------------------------------------ apply

@pytest.mark.parametrize("case", KINDS)
@pytest.mark.parametrize("what", PLANS)
def test_a_bad_plan_file_is_refused_before_aws_is_asked(made, tmp_path, what, case):
    sm, aws, _tool, doc = ready(made, case)
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(doc, indent=2) + "\n")
    damage, words = PLANS[what]
    spoil(path, damage)
    refused(["apply", str(path), "--confirm", doc["bucket"]], path, words, sm, aws)


@pytest.mark.parametrize("case", KINDS)
def test_a_plan_file_for_another_bucket_than_named(made, tmp_path, case):
    """Whole, but not the file that was meant: --confirm names another bucket. Also where the plan needs no name."""
    sm, aws, _tool, doc = ready(made, case)
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(doc))
    mine = other(doc["bucket"])
    refused(["apply", str(path), "--confirm", mine], path, f"is for the bucket {doc['bucket']}, not {mine}", sm, aws)
    code, text = run(["apply", str(path), "--confirm", doc["bucket"]], aws)
    assert code == 0 and aws.writes(), text                        # the whole file, with its own bucket, is made


def test_a_delete_plan_without_the_name_asks_aws_nothing(made, tmp_path):
    sm, aws, _tool, doc = ready(made, "delete")
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(doc))
    asked = Asked(aws)
    code, text = run(["apply", str(path)], asked)
    assert code == 1 and f"--confirm {doc['bucket']}" in text and asked.questions == []


def test_a_plan_file_cut_anywhere_is_refused(made, tmp_path):
    sm, aws, _tool, doc = ready(made, "limit-on")
    raw = json.dumps(doc, indent=2)
    path, asked = tmp_path / "plan.json", Asked(aws)
    for n in range(len(raw)):
        path.write_text(raw[:n])
        with pytest.raises(PLAN.PlanError) as e:
            PLAN.Plan.read(path)
        assert str(path) in str(e.value) and ("cut short" in str(e.value) if n else "it is empty" in str(e.value)), (n, str(e.value))
    for n in range(0, len(raw), 200):
        path.write_text(raw[:n])
        assert run(["apply", str(path)], asked)[0] == 1
    assert asked.questions == []


def test_a_plan_that_does_not_say_how_things_were(made, tmp_path):
    """Its checksum worked out again: apply would have had nothing to hold the bucket against."""
    sm, aws, _tool, doc = ready(made, "change")
    path = tmp_path / "plan.json"
    for before in (None, [], "x"):
        path.write_text(json.dumps(resealed(doc, before=before)))
        refused(["apply", str(path)], path, "it does not say how things were before", sm, aws)


def test_export_names_the_file_too(made, tmp_path):
    _sm, aws, _tool, doc = ready(made, "create")
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(doc)[:300])
    code, text = run(["export", "--plan-file", str(path)], Asked(aws))
    assert code == 1 and f"{path}: the plan file is not JSON (it {CUT})" in text


# ------------------------------------------------------------ undo

@pytest.mark.parametrize("case", UNDOABLE)
@pytest.mark.parametrize("what", UNDOS)
def test_a_bad_undo_file_is_refused_before_aws_is_asked(made, what, case):
    sm, aws, _tool, _before, path = done(made, case)
    name = json.loads(path.read_text())["bucket"]
    damage, words = UNDOS[what]
    spoil(path, damage)
    for argv in (["undo", str(path)], ["undo", str(path), "--apply", "--confirm", name], ["undo", path.name]):
        refused(argv, path, words, sm, aws)


@pytest.mark.parametrize("case", UNDOABLE)
def test_an_undo_file_for_another_bucket_than_named(made, case):
    sm, aws, _tool, _before, path = done(made, case)
    name = json.loads(path.read_text())["bucket"]
    refused(["undo", str(path), "--apply", "--confirm", other(name)], path, f"is for the bucket {name}, not {other(name)}", sm, aws)
    code, text = undo(path, aws)
    assert code == 0, text


def test_an_undo_file_cut_anywhere_is_refused(made):
    sm, aws, _tool, _before, path = done(made, "limit-on")
    raw, asked = path.read_text().rstrip(), Asked(aws)
    for n in range(0, len(raw), 50):
        path.write_text(raw[:n])
        code, text = run(["undo", str(path), "--apply", "--confirm", CHEN], asked)
        assert code == 1 and DAMAGED in text and path.name in text, (n, text)
    assert asked.questions == [] and aws.writes() == []


# ------------------------------------------------------------ the undo note of rm --folder

HEAD = {"kind": MANY.KIND, "version": MANY.VERSION, "bucket": "made-up-files", "account_id": "111122223333",
        "region": "us-east-1", "folder": "in/", "count": 2, "started_at": "2026-12-22T10:00:00Z"}
SENDING = {"sending": [{"key": f"in/{n}", "version_id": f"v{n}", "bytes": 1} for n in (1, 2)]}
ANSWERED = {"answered": [{"key": f"in/{n}", "deleted": "yes", "marker": f"m{n}"} for n in (1, 2)]}
FOLDER_NOTES = {
    "empty": ("", "is not an undo note of tw-s3 rm --folder"),
    "its first line cut short": (json.dumps(HEAD)[:40], "is not an undo note of tw-s3 rm --folder"),
    "a line cut short": (json.dumps(HEAD) + "\n" + json.dumps(SENDING)[:30] + "\n", "line 2 is not whole"),
    "edited": ("\n".join(map(json.dumps, (HEAD, {"sending": [{"key": "in/1"}]}, ANSWERED))) + "\n", "a line does not hold what it should"),
    "a name given twice": (twice(json.dumps(HEAD), "another-bucket") + "\n", "line 1 gives the same name twice"),
    "without a format number": (json.dumps({**HEAD, "version": "1"}) + "\n", "it has no format number"),
    "from a newer version": (json.dumps({**HEAD, "version": MANY.VERSION + 1}) + "\n", "upgrade tw-s3"),
    "for another bucket": ("\n".join(map(json.dumps, ({**HEAD, "bucket": "another-bucket"}, SENDING, ANSWERED))) + "\n",
                           "is for the bucket another-bucket"),
    "no file in it": (json.dumps(HEAD) + "\n", "names no file that was deleted"),
}


@pytest.mark.parametrize("what", FOLDER_NOTES)
def test_a_bad_folder_note_is_refused_before_aws_is_asked(tmp_path, monkeypatch, what):
    """Before, the sign-in and the bucket's region were asked first."""
    monkeypatch.setenv("TW_S3_STATE_DIR", str(tmp_path / "state"))
    data, words = FOLDER_NOTES[what]
    path, files = tmp_path / "note.jsonl", Asked(object())
    path.write_text(data)
    out = io.StringIO()
    code = cli.main(["restore", "made-up-files", "--deleted", str(path)], files=files, out=out, err=out, inp=io.StringIO(""))
    text = out.getvalue()
    assert files.questions == [], text
    assert code == 1 and words in text and path.name in text and len(text.strip().splitlines()) == 1, text
