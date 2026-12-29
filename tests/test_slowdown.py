"""AWS too busy or too slow, on the wire: SlowDown, 503, throttling and timeouts put into
listing, upload, copy (restore and class), delete and apply. Each command tries again with a growing wait, three times in all, then
stops with plain words that say what was done and what was not; nothing done before the trouble is done again.

Real botocore clients and their own retries, answered by the made-up files and account of sample mode before anything is
sent; the waits are noted, not waited. test_retry_throttle.py has the rule for each single call. Offline."""

import io
import json
import re
import shlex
import threading
from datetime import datetime, timezone

import boto3
import pytest
from botocore.awsrequest import AWSResponse
from botocore.exceptions import ConnectTimeoutError, ReadTimeoutError
from tidewater_toolkit.apply import method_name
from tidewater_toolkit.testing import ACCOUNT

from conftest import typed_in
from tidewater_s3 import cli
from tidewater_s3 import files as F
from tidewater_s3 import many as M
from tidewater_s3.retries import careful_session, wait_before
from tidewater_s3.sample import SampleAws
from tidewater_s3.settings import Settings
from tidewater_s3.step_names import step_start
from tidewater_s3.web import BucketsTool

from test_partial_failure_replay import CASES, NEW, NOW, _sample, apply, notes, plan, world

URL = "https://made-up.example.com"
BUCKET = "example-busy"


class Raw:
    def __init__(self, body):
        self.body = body

    def stream(self, **_):
        yield self.body


class Busy:
    """Real botocore clients over a stand-in: busy = {operation: [kind, ...]}, one kind for each of its next requests."""

    def __init__(self, monkeypatch):
        self.waits, self.sent, self.made, self.busy = [], [], [], {}
        for name, value in (("AWS_ACCESS_KEY_ID", "MADEUP"), ("AWS_SECRET_ACCESS_KEY", "made-up"),
                            ("AWS_EC2_METADATA_DISABLED", "true"), ("AWS_CONFIG_FILE", "/nonexistent"),
                            ("AWS_SHARED_CREDENTIALS_FILE", "/nonexistent")):
            monkeypatch.setenv(name, value)
        monkeypatch.delenv("AWS_PROFILE", raising=False)
        monkeypatch.setattr("botocore.endpoint.time.sleep", self.waits.append)

    def reset(self, busy):
        self.sent.clear()
        self.made.clear()
        self.waits.clear()
        self.busy = {op: list(kinds) for op, kinds in busy.items()}

    def session(self, inner_client):
        session = boto3.Session()
        now = threading.local()

        def params(params, event_name, **_):
            now.params = dict(params)

        def send(request, event_name, **_):
            _b, service, op = event_name.split(".")
            self.sent.append(op)
            kinds = self.busy.get(op) or []
            kind = kinds.pop(0) if kinds else None
            if kind == "timeout":
                raise ReadTimeoutError(endpoint_url=URL)
            if kind == "unreached":
                raise ConnectTimeoutError(endpoint_url=URL)
            if kind:
                return error(service, *kind)
            try:
                now.answer = getattr(inner_client({"s3-control": "s3control"}.get(service, service), "us-east-1"), method_name(op))(**now.params)
            except Exception as e:
                code = getattr(e, "response", {}).get("Error", {}).get("Code")
                if not code:
                    raise
                return error(service, 404 if code.startswith("NoSuch") or code == "404" else 400, code)
            self.made.append(op)
            return AWSResponse(URL, 200, {}, Raw(f"<Ok><{op}Result/></Ok>".encode() if service in XML else b"{}"))

        def after(parsed, http_response, **_):
            if http_response.status_code == 200:
                meta = parsed["ResponseMetadata"]
                parsed.clear()
                parsed.update({"ResponseMetadata": meta, **now.answer})
        session.events.register("provide-client-params", params)
        session.events.register("before-send", send)
        session.events.register("after-call", after)
        return session


XML = ("s3", "s3-control", "sts", "iam")          # the others here answer in JSON


def error(service, status, code):
    if service not in XML:
        return AWSResponse(URL, status, {"x-amzn-errortype": code}, Raw(json.dumps({"__type": code}).encode()))
    said = f"<Error><Code>{code}</Code><Message>made up</Message></Error>"
    return AWSResponse(URL, status, {}, Raw((said if service == "s3" else f"<ErrorResponse>{said}</ErrorResponse>").encode()))


SLOW, BUSY503, THROTTLED = (503, "SlowDown"), (503, "ServiceUnavailable"), (400, "ThrottlingException")
TURNED_DOWN = [SLOW, THROTTLED, "unreached"]            # AWS surely did nothing: any call may be sent again
IN_DOUBT = [BUSY503, "timeout"]                         # it may have: only a read is
turned_down = pytest.mark.parametrize("kind", TURNED_DOWN, ids=["slowdown", "throttled", "unreached"])
in_doubt = pytest.mark.parametrize("kind", IN_DOUBT, ids=["503", "timeout"])
trouble = pytest.mark.parametrize("kind", TURNED_DOWN + IN_DOUBT, ids=["slowdown", "throttled", "unreached", "503", "timeout"])
KEY = "a.txt"


@pytest.fixture
def place(monkeypatch, tmp_path):
    """The files commands on the wire: run(*argv, Operation=[kinds]) gives the exit code and the words."""
    monkeypatch.setenv("TW_S3_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(M, "BATCH", 3)
    monkeypatch.setattr(F, "COPY_AT_ONCE", 1)       # one at a time, so it is known which call meets the trouble
    wire = Busy(monkeypatch)
    sample = F.SampleFilesAccess(ACCOUNT, [BUCKET], datetime.now(timezone.utc))
    wire.raw = sample.files
    wire.raw.files.clear()

    class Sts:
        def get_caller_identity(self):
            return {"Arn": f"arn:aws:iam::{ACCOUNT}:user/made-up", "Account": ACCOUNT}
    wire.files = F.FilesAccess(None, Settings(), session=wire.session(lambda service, _: Sts() if service == "sts" else wire.raw))
    wire.first = wire.raw.put_object(Bucket=BUCKET, Key=KEY, Body=b"one")["VersionId"]
    wire.raw.put_object(Bucket=BUCKET, Key=KEY, Body=b"two")
    wire.source = tmp_path / "u.txt"
    wire.source.write_text("hello")

    def run(*argv, **busy):
        wire.reset(busy)
        out = io.StringIO()
        code = cli.main(list(argv), out=out, err=out, inp=typed_in(""), files=wire.files)
        return code, out.getvalue()
    wire.run = run
    wire.versions = lambda key: len(wire.raw.files.get((BUCKET, key), []))
    return wire


# command -> (its words, its one call that changes something, the file it changes, what it says when nothing was done)
CHANGES = {
    "put": (lambda p: ["put", BUCKET, str(p.source), "u.txt"], "PutObject", "u.txt", "Nothing was uploaded."),
    "restore": (lambda p: ["restore", BUCKET, KEY, p.first], "CopyObject", KEY, "Nothing was changed."),
    "class": (lambda p: ["class", "--apply", BUCKET, KEY, "STANDARD_IA"], "CopyObject", KEY, "Nothing was changed."),
    "rm": (lambda p: ["rm", BUCKET, KEY, "--confirm", KEY], "DeleteObject", KEY, "Nothing was deleted."),
}
changes = pytest.mark.parametrize("command", CHANGES)


# ------------------------------------------------------------------------------------------------ list

@trouble
def test_a_listing_is_tried_again_and_then_just_works(place, kind):
    code, said = place.run("files", BUCKET, ListObjectsV2=[kind, kind])
    assert code == 0 and KEY in said and place.sent.count("ListObjectsV2") == 3 and len(place.waits) == 2


@trouble
def test_a_listing_stops_after_three_tries_in_plain_words(place, kind):
    code, said = place.run("files", BUCKET, ListObjectsV2=[kind] * 9)
    assert code == 1 and place.sent.count("ListObjectsV2") == 3 and len(place.waits) == 2
    assert "Nothing was changed." in said and "Traceback" not in said
    assert not isinstance(kind, tuple) or ("AWS was busy" in said and "It was tried 3 times." in said and kind[1] not in said), said


# ------------------------------------------------------------------------------------------------ one file

@changes
@turned_down
def test_a_change_turned_down_twice_is_made_once(place, command, kind):
    argv, op, key, _ = CHANGES[command]
    before = place.versions(key)
    code, said = place.run(*argv(place), **{op: [kind, kind]})
    assert code == 0, said
    assert place.sent.count(op) == 3 and place.made.count(op) == 1 and place.versions(key) == before + 1


@changes
@turned_down
def test_a_change_turned_down_three_times_says_it_was_not_made(place, command, kind):
    """Was "A read from AWS failed", for a change, with no word of what was not done."""
    argv, op, key, nothing = CHANGES[command]
    before = place.versions(key)
    code, said = place.run(*argv(place), **{op: [kind] * 9})
    assert code == 1 and place.sent.count(op) == 3 and op not in place.made and place.versions(key) == before
    assert nothing in said and "A read from AWS" not in said and "Could not read" not in said and "may or may not" not in said, said
    assert not isinstance(kind, tuple) or "It was tried 3 times." in said
    again = shlex.split(re.search(r"Carry on with: (tw-s3 .+)", said)[1])[1:]
    code, said = place.run(*again, *(["--confirm", KEY] if command == "rm" else []))
    assert code == 0 and place.versions(key) == before + 1, said


@changes
@in_doubt
def test_a_change_in_doubt_is_sent_once_and_said_to_be_in_doubt(place, command, kind):
    argv, op, key, nothing = CHANGES[command]
    code, said = place.run(*argv(place), **{op: [kind] * 9})
    assert code == 1 and place.sent.count(op) == 1 and place.waits == []
    assert "may or may not have been made" in said and "it was not sent again" in said and f"tw-s3 versions {BUCKET} {key}" in said
    assert nothing not in said


@changes
@in_doubt
def test_trouble_before_the_change_says_that_nothing_was_done(place, command, kind):
    argv, op, _key, nothing = CHANGES[command]
    code, said = place.run(*argv(place), HeadBucket=[kind] * 9)
    assert code == 1 and op not in place.sent and place.sent.count("HeadBucket") == 3
    assert nothing in said and "Carry on with: tw-s3 " + command in said and "may or may not" not in said


# ------------------------------------------------------------------------------------------------ a folder

def folder(place, n=8):
    keys = [f"in/{i}.txt" for i in range(n)]
    for k in keys:
        place.raw.put_object(Bucket=BUCKET, Key=k, Body=b"x")
    return keys


def rm_folder(place, **busy):
    code, said = place.run("rm", BUCKET, "in/", "--folder", "--confirm", "in/", "--json", **busy)
    return code, json.loads(said)


def too_busy_for(place, monkeypatch, keys, times, then=None):
    """S3 answers a batch with 200 and says for these files, so many times each, that it is too busy. Returns the batches."""
    real, left, batches = place.raw.delete_objects, dict.fromkeys(keys, times), []

    def answer(**kw):
        asked = [o["Key"] for o in kw["Delete"]["Objects"]]
        batches.append(asked)
        if then and len(batches) == then[0]:
            raise then[1]
        busy = [k for k in asked if left.get(k)]
        for k in busy:
            left[k] -= 1
        done = [{"Key": k} for k in asked if k not in busy]
        found = real(**{**kw, "Delete": {"Objects": done}}) if done else {}
        return {**found, "Errors": [{"Key": k, "Code": "SlowDown", "Message": "made up"} for k in busy]}
    monkeypatch.setattr(place.raw, "delete_objects", answer)
    return batches


@turned_down
def test_a_folder_delete_stops_after_three_tries_and_goes_on_with_the_rest(place, kind):
    keys = folder(place)
    code, doc = rm_folder(place, DeleteObjects=[None, *[kind] * 3])
    assert code == 1 and place.sent.count("DeleteObjects") == 4 and place.made.count("DeleteObjects") == 1
    assert (doc["deleted_count"], doc["not_sent"], doc["unclear"], doc["failed"]) == (3, 5, [], []) and doc["stopped"]
    assert [place.versions(k) for k in keys] == [2] * 3 + [1] * 5
    code, doc = rm_folder(place)
    assert code == 0 and doc["deleted_count"] == 5 and [place.versions(k) for k in keys] == [2] * 8      # none deleted twice


def test_only_the_files_s3_was_too_busy_for_are_sent_again(place, monkeypatch):
    keys = folder(place)
    batches = too_busy_for(place, monkeypatch, [keys[1], keys[4]], 2)
    code, doc = rm_folder(place)
    assert code == 0 and doc["status"] == "deleted" and doc["deleted_count"] == 8 and doc["failed"] == []
    assert batches == [keys[:3], [keys[1]], [keys[1]], keys[3:6], [keys[4]], [keys[4]], keys[6:]]
    assert [place.versions(k) for k in keys] == [2] * 8
    assert [0.5 <= w <= 1 for w in place.waits[::2]] == [1 <= w <= 2 for w in place.waits[1::2]] == [True, True]


def test_an_s3_that_stays_too_busy_ends_the_folder_delete(place, monkeypatch):
    keys = folder(place)
    batches = too_busy_for(place, monkeypatch, [keys[1]], 99)
    code, said = place.run("rm", BUCKET, "in/", "--folder", "--confirm", "in/")
    assert code == 1 and batches == [keys[:3], [keys[1]], [keys[1]]]
    assert "Deleted 2 of 8 files" in said and "Stopped early. AWS was busy" in said
    assert "S3 refused 1 file" in said and f"  {keys[1]}: " in said and "as it stopped before them: 5 files" in said
    assert "The same command again deletes what is still there: tw-s3 rm --folder" in said
    assert [place.versions(k) for k in keys] == [2, 1, 2, 1, 1, 1, 1, 1]
    note = re.search(r"restore --deleted (\S+)", said)[1]
    code, said = place.run("restore", BUCKET, "--deleted", note)
    assert code == 0 and "Restored 2 of 2 files" in said


def test_a_second_try_without_an_answer_leaves_only_its_own_files_in_doubt(place, monkeypatch):
    keys = folder(place)
    batches = too_busy_for(place, monkeypatch, [keys[1]], 1, then=(2, ReadTimeoutError(endpoint_url=URL)))
    code, doc = rm_folder(place)
    assert code == 1 and len(batches) == 2 and doc["deleted_count"] == 2 and doc["not_sent"] == 5
    assert [f["key"] for f in doc["unclear"]] == [keys[1]] and doc["failed"] == []


def test_ctrl_c_during_the_wait_leaves_nothing_in_doubt(place, monkeypatch):
    keys = folder(place)
    too_busy_for(place, monkeypatch, [keys[1]], 1)

    def stop(_seconds):
        raise KeyboardInterrupt
    monkeypatch.setattr(M.time, "sleep", stop)
    code, doc = rm_folder(place)
    assert code == 1 and doc["deleted_count"] == 2 and doc["unclear"] == [] and "Ctrl-C" in doc["stopped"]
    assert len(doc["failed"]) + doc["not_sent"] == 6 and [f["key"] for f in doc["failed"]] == [keys[1]]


@turned_down
def test_bringing_a_folder_back_stops_and_makes_no_second_copy(place, kind):
    keys = folder(place, 5)
    note = rm_folder(place)[1]["undo_note"]
    code, said = place.run("restore", BUCKET, "--deleted", note, CopyObject=[None, None, *[kind] * 3])
    assert code == 1 and place.sent.count("CopyObject") == 5 and "Restored 2 of 5 files" in said
    assert "Stopped early." in said and "as it stopped before them: 3 files" in said
    code, said = place.run("restore", BUCKET, "--deleted", note)
    assert code == 0 and "Restored 3 of 5 files" in said and [place.versions(k) for k in keys] == [3] * 5


def test_the_wait_grows_and_has_a_cap():
    for again, most in ((1, 1), (2, 2), (3, 4), (9, 20)):
        assert all(most / 2 <= wait_before(again) <= most for _ in range(50))


# ------------------------------------------------------------------------------------------------ apply

@pytest.fixture
def account(monkeypatch, tmp_path):
    """The console's own apply on the wire, over a fresh made-up account."""
    wire = Busy(monkeypatch)
    sm = _sample(tmp_path)
    inner = sm.aws

    class OnTheWire(SampleAws):
        def client(self, service, region):
            session = careful_session(wire.session(lambda s, _r: inner.client(s, region)))
            return session.client(service, region_name=region)
    wire.sm, wire.tool = sm, BucketsTool(sm.settings, OnTheWire(inner.world, inner.members), sm.state, clock=lambda: NOW.timestamp())
    yield wire
    sm.close()


OPS = CASES["create"][2]


@turned_down
@pytest.mark.parametrize("at", range(len(OPS)))
def test_an_apply_sends_only_the_busy_step_again(account, at, kind):
    doc = plan(account.tool, {"action": "create", "fields": NEW})
    account.reset({OPS[at]: [kind, kind]})
    answer = apply(account.tool, doc)
    assert answer["status"] == "done", answer["result"]["message"]
    assert [op for op in account.made if op in OPS] == OPS                       # each step once, in order
    assert [op for op in account.sent if op in OPS] == [*OPS[:at], *[OPS[at]] * 3, *OPS[at + 1:]]


@turned_down
@pytest.mark.parametrize("case", ["create", "change", "grant", "access-point-add"])
def test_an_apply_that_stops_says_what_was_done_and_what_was_not(account, case, kind):
    _setup, body, ops = CASES[case]
    doc = plan(account.tool, body)
    account.reset({ops[1]: [kind] * 9})
    result = apply(account.tool, doc)["result"]
    assert result["status"] == "failed" and account.sent.count(ops[1]) == 3
    assert [op for op in account.made if op in ops] == ops[:1]                   # and nothing after the failed step
    assert result["message"].startswith(f"{step_start(ops[1])} failed.") and "Calls before it were made" in result["message"]
    assert [(c["operation"], c["ok"]) for c in result["calls"]] == [(ops[0], True), (ops[1], False)]
    assert (result.get("not_made") or []) == ops[2:]
    [path] = notes(account.sm)
    assert [c["made"] for c in json.loads(path.read_text())["calls"]] == [
        "yes", "unknown" if kind == "unreached" else "failed"] + ["no"] * (len(ops) - 2)     # an earlier try may have arrived


@pytest.mark.parametrize("at", range(1, len(OPS)))
def test_the_same_new_bucket_applied_again_is_not_created_twice(account, at):
    doc = plan(account.tool, {"action": "create", "fields": NEW})
    account.reset({OPS[at]: [SLOW] * 3})
    assert apply(account.tool, doc)["status"] == "failed"
    first = [op for op in account.made if op in OPS]
    account.reset({})
    assert apply(account.tool, doc)["status"] == "done"
    assert first == OPS[:at] and "CreateBucket" not in account.sent


@pytest.mark.parametrize("case", ["change", "storage"])
def test_a_new_plan_after_a_stop_holds_only_what_is_left(account, case):
    _setup, body, ops = CASES[case]
    account.reset({ops[1]: [SLOW] * 3})
    assert apply(account.tool, plan(account.tool, body))["status"] == "failed"
    account.reset({})
    rest = plan(account.tool, body)
    assert [c["operation"] for c in rest["plan"]["calls"]] == ops[1:]
    assert apply(account.tool, rest)["status"] == "done" and ops[0] not in account.sent


@in_doubt
def test_a_step_that_may_not_be_made_twice_is_sent_once(account, kind):
    doc = plan(account.tool, {"action": "create", "fields": NEW})
    before = world(account.sm)["buckets"].keys()
    account.reset({"CreateBucket": [kind] * 9})
    result = apply(account.tool, doc)["result"]
    assert result["status"] == "failed" and account.sent.count("CreateBucket") == 1 and "may or may not" in result["message"]
    assert world(account.sm)["buckets"].keys() == before
