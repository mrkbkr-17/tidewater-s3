"""AWS calls that time out or drop part-way through an apply. Every kind of apply is
run with the network going at every one of its calls, in four ways: the call was made and its answer lost, it was not made and
nobody can tell, AWS was never reached, or it was answered and the network went right after. From then on every read, write
and role switch fails until the network is back. For each: the result and the undo note say what was made, what may have been
and what never was; tw-s3 undo puts the account back or says plainly why not; planning again finishes; and an undo that is
itself cut off is finished by running it again. Last, real botocore clients against a small server on this machine that
drops connections. Offline: stand-in AWS only; boto3 and the network fail the first part."""

from __future__ import annotations

import json
import shutil
import socket
import threading

import pytest
from botocore.exceptions import ConnectionClosedError, EndpointConnectionError, ReadTimeoutError

from tidewater_s3 import retries
from tidewater_s3 import trouble as TR
from tidewater_s3 import undo as UNDO
from tidewater_s3.apply import apply_plan
from tidewater_s3.aws import RoleSwitchFailed
from tidewater_s3.plan import Plan
from tidewater_s3.recipe import PlanRefused
from test_partial_failure_replay import (ACCOUNT, CASES, CHEN, WRITES, apply, differences, made, no_aws,  # noqa: F401
                                         notes, plan, world)
from test_undo_file import ROUND, after, done, left, tidy, undo

URL = "https://s3.us-east-1.amazonaws.com"
ON_POINT = ROUND["grant-on-point"]
ALL = {**ROUND, **{c: CASES[c][:2] for c in CASES if c not in ROUND},
       "revoke-on-point": (after(CASES["access-point-add"][1], ON_POINT[1]),
                           {**ON_POINT[1], "fields": {**ON_POINT[1]["fields"], "do": "revoke"}})}


class Network:
    """Between the tool and the made-up AWS. From write number at on, the network is gone until back().
    shape: lost (that write is made, its answer never comes), silent (it is not made, and nobody can tell),
    unsent (AWS was never reached), after (that write is answered, and the network goes right after it)."""

    def __init__(self, aws, at, shape):
        self.aws, self.at, self.shape, self.down, self.writes = aws, at, shape, False, 0
        self.real = aws.client
        aws.client = self.client

    def back(self):
        self.aws.client = self.real

    def client(self, service, region):
        if self.down:       # the tool's role cannot be switched to either
            raise RoleSwitchFailed("arn:aws:iam::111122223333:role/made-up", EndpointConnectionError(endpoint_url=URL))
        inner, net = self.real(service, region), self

        class Wire:
            def __getattr__(self, name):
                fn = getattr(inner, name)
                if not callable(fn) or name.startswith("_") or name == "exceptions":
                    return fn

                def call(*a, **k):
                    if net.down:
                        raise EndpointConnectionError(endpoint_url=URL)
                    if not name.startswith(WRITES):
                        return fn(*a, **k)
                    net.writes += 1
                    if net.writes < net.at:
                        return fn(*a, **k)
                    net.down = True
                    if net.shape == "unsent":
                        raise EndpointConnectionError(endpoint_url=URL)
                    if net.shape == "silent":
                        raise ReadTimeoutError(endpoint_url=URL)
                    answer = fn(*a, **k)
                    if net.shape == "lost":
                        raise ConnectionClosedError(endpoint_url=URL)
                    return answer
                return call
        return Wire()


SHAPES = ("lost", "silent", "unsent", "after")
# How many calls each kind of apply makes; the first test holds this to the plans.
CALLS = {**{c: len(CASES[c][2]) for c in CASES},
         **dict.fromkeys((c for c in ROUND if c not in CASES), 1),
         "empty-stop": 2, "change-everything": 2, "scan-folder": 2, "grant-on-point": 2, "revoke-on-point": 2, "grant-person": 2,
         "grant-person-raised": 2, "tables-maintenance-off": 2}
DROPS = [pytest.param(case, at, shape, id=f"{case}-{shape}-at-{at}")
         for case in ALL for at in range(1, CALLS[case] + 1) for shape in SHAPES]


def dropped(make, case, at, shape):
    """The case applied while the network goes at its write number at, and the network back again."""
    setup, b = ALL[case]
    sm, aws, tool = make()
    if setup:
        setup(tool)
    shutil.rmtree(UNDO.folder_for(sm.settings.state_dir), ignore_errors=True)
    before = world(sm)
    doc = plan(tool, b)
    assert len(doc["plan"]["calls"]) == CALLS[case]
    net = Network(aws, at, shape)
    answer = apply(tool, doc)
    net.back()
    assert net.writes == at or (case, shape) == ("replicate", "after")      # nothing is sent after the drop
    return sm, aws, tool, before, doc, answer


def note_of(sm):
    [path] = notes(sm)
    return path, json.loads(path.read_text())


# What an undo says when it makes nothing.
NOTHING = "that apply changed nothing, so there is nothing to undo"
NOT_SHOWN = "and it does not show: things are as they were before it, so there is nothing to undo"
ONE_WAY = {"lock": "object lock can never be turned off again", "adopt": "taking an adoption back would loosen",
           "fix": "taking a repair back would loosen", "stop-managing": "only Tidewater's own tags were removed", "change-sensitivity": "would loosen the bucket"}


@pytest.mark.parametrize("case, at, shape", DROPS)
def test_a_drop_leaves_a_clear_state_and_a_way_back(made, case, at, shape):  # noqa: F811
    sm, aws, _tool, before, doc, answer = dropped(made, case, at, shape)
    ops, message = [c["operation"] for c in doc["plan"]["calls"]], answer["result"]["message"]
    path, note = note_of(sm)
    rows = [c["made"] for c in note["calls"]]
    assert [c["operation"] for c in note["calls"]] == ops and note["message"] == message
    if case == "replicate" and shape == "after" and at == 2:    # read back before the copy job starts: nothing is missing
        assert answer["status"] == "done"
        return
    assert answer["status"] == note["status"] == "failed"
    # No connection is the last try's error only: an earlier one may have arrived. These two make their calls with a loop of their own.
    own_loop = case.startswith(("tables", "backup")) or case == "replicate" and at == 2
    here = {"lost": "unknown", "silent": "unknown", "unsent": "failed" if own_loop else "unknown", "after": "yes"}[shape]
    assert rows[:at] == ["yes"] * (at - 1) + [here]
    rest = rows[at:]
    if shape == "after" and rest and rest[0] in ("failed", "unknown"):       # the next call met the dead network
        rest = rest[1:]
    assert set(rest) <= {"no"}
    # The message: never more sure than the tool is, never a call before the first, and always the network or the doubt.
    unsure = "unknown" in rows
    assert ("may or may not have" in message) is unsure
    assert ("Nothing was changed" in message) is (shape == "unsent" and at == 1 and own_loop), message
    assert ("Calls before it were made" in message) is (
        at > 1 and (shape != "after") or shape == "after" and (unsure or "failed" in rows)) or \
        case.startswith(("scan", "replicate")) or "further changes" in message, message
    assert unsure or "Check the network" in message or "check the network" in message or "Could not reach AWS" in message
    assert ("Every call of the plan was made" in message) is (shape == "after" and at == len(ops))
    assert "Error" not in message

    code, text = undo(path, aws)
    if shape == "unsent" and at == 1 and own_loop:
        assert code != 0 and NOTHING in text and world(sm) == before
    elif case in ONE_WAY and (ONE_WAY[case] in text or NOT_SHOWN in text):
        assert code != 0 and (NOT_SHOWN not in text or tidy(world(sm)) == tidy(before))
    elif code:      # the call in doubt was not made, so nothing is there to take back
        assert NOT_SHOWN in text or case == "tables-new-kms" and "left no table bucket" in text, text
        assert left(case, before, sm) == []
    else:
        assert left(case, before, sm) == []


ALREADY = ("already", "there is no access point", "no matching grant", "not being emptied", "so there is nothing to stop")


@pytest.mark.parametrize("case, at, shape", DROPS)
def test_after_a_drop_planning_again_finishes(made, case, at, shape):  # noqa: F811
    sm, _aws, tool, _before, doc, _answer = dropped(made, case, at, shape)
    asked = ALL[case][1]
    try:
        if asked["action"] == "create":
            assert apply(tool, doc)["status"] == "done"         # the same plan: it finishes the bucket it began
        else:
            if asked["action"] == "adopt" and (at > 7 or at == 7 and shape in ("lost", "after")):
                asked = {"action": "fix", "bucket": asked["bucket"]}        # its tags are written: repaired from now on
            again = plan(tool, asked)
            if case == "replicate" and at == 2 and shape != "after":     # lost: made, so it is refused below
                assert shape != "lost" and any("S3 lists no such copy job" in n for n in again["notes"]) is (shape == "silent")
            if again["plan"]["calls"]:
                assert apply(tool, again)["status"] == "done"
    except PlanRefused as e:
        running = case == "replicate" and at == 2 and shape in ("lost", "after") and "is still running (job " in str(e)
        assert running or any(w in str(e) for w in ALREADY), e      # the copy job was made: S3 lists it
    clean, _, other = made("clean")
    if ALL[case][0]:
        ALL[case][0](other)
    assert apply(other, plan(other, ALL[case][1]))["status"] == "done"
    assert [d for d in differences(tidy(world(clean)), tidy(world(sm)))
            if not (case == "replicate" and d.startswith("/jobs"))] == []


@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("case", list(ROUND))
def test_an_undo_cut_off_is_finished_by_running_it_again(made, case, shape):  # noqa: F811
    """Was refused: "the undo file is out of date ... Undo the later apply first", which would put the change back."""
    for at in range(1, 9):
        sm, aws, _tool, before, path = done(made, case, f"n{at}")
        net = Network(aws, at, shape)
        code, text = undo(path, aws)
        net.back()
        if net.writes < at:
            assert at > 1
            break
        if code:
            assert "run the same tw-s3 undo again" in text or "Every call of the plan was made" in text or \
                "Deleted, but could not confirm it is gone" in text, text
        code, text = undo(path, aws)
        assert code == 0 or "everything is already as it was before that apply" in text or "No managed directory" in text, text
        assert left(case, before, sm) == []


def test_a_grant_on_a_point_recorded_but_not_in_its_policy_is_finished(made):  # noqa: F811
    """Was refused: "already on the point ... that one is there already", though the policy did not let them in."""
    _sm, _aws, tool, *_ = dropped(made, "grant-on-point", 2, "unsent")
    again = plan(tool, ON_POINT[1])
    assert [c["operation"] for c in again["plan"]["calls"]] == ["PutAccessPointPolicy"]
    assert any("recorded on the point already" in n for n in again["notes"])
    assert apply(tool, again)["status"] == "done"
    with pytest.raises(PlanRefused, match="already on the point"):
        plan(tool, ON_POINT[1])


def test_an_undo_cut_off_still_never_writes_over_a_later_change(made):  # noqa: F811
    sm, aws, tool, _before, path = done(made, "change")
    net = Network(aws, 1, "after")
    undo(path, aws)
    net.back()
    doc = plan(tool, {"action": "change", "bucket": json.loads(path.read_text())["bucket"], "fields": {"description": "Later words"}})
    assert apply(tool, doc)["status"] == "done"
    now = world(sm)
    code, text = undo(path, aws)
    assert code != 0 and "changed since that apply: tags" in text and world(sm) == now


def test_a_lock_made_without_an_answer_is_never_said_not_to_be_there(made):  # noqa: F811
    sm, aws, *_ = dropped(made, "lock", 1, "lost")
    code, text = undo(note_of(sm)[0], aws)
    assert code != 0 and "can never be turned off again" in text and NOT_SHOWN not in text


@pytest.mark.parametrize("case", ["backup-on", "access-point-add", "scan-on", "replicate", "tables-new"])
def test_a_role_that_cannot_be_switched_to_before_the_first_call_changes_nothing(made, case):  # noqa: F811
    """Was an error out of the apply, and a note saying that the first call may have been made."""
    sm, aws, tool = made()
    before, doc = world(sm), plan(tool, ALL[case][1])

    def gone(_service, _region):
        raise RoleSwitchFailed("arn:aws:iam::111122223333:role/made-up", EndpointConnectionError(endpoint_url=URL))
    p = Plan.from_dict(doc["plan"])
    result = apply_plan(p, aws.s3(p.region), ACCOUNT, confirm=p.bucket, settings=sm.settings, target_for=gone, kms_for=gone)
    assert result.status in ("failed", "refused") and "Nothing was changed" in result.message
    assert "Could not reach AWS" in result.message
    assert world(sm) == before and notes(sm) == [] and not result.undo_file


def test_a_fault_of_the_tool_between_calls_marks_no_call_as_perhaps_made(made):  # noqa: F811
    sm, aws, tool = made()
    p = Plan.from_dict(plan(tool, ALL["change"][1])["plan"])

    def fault(_entry):
        raise ZeroDivisionError("made up")
    with pytest.raises(ZeroDivisionError):
        apply_plan(p, aws.s3(p.region), ACCOUNT, settings=sm.settings, on_call=fault, confirm=p.bucket)
    _path, note = note_of(sm)
    assert note["status"] == "stopped" and [c["made"] for c in note["calls"]] == ["yes", "no"]


@pytest.mark.parametrize("code", ["SSLError", "ResponseParserError", "ConnectionResetError", "BrokenPipeError", "TimeoutError"])
def test_every_way_a_connection_breaks_is_in_doubt_and_has_words(code):
    assert retries.unclear(code)
    assert TR.code_words(code) != TR.UNKNOWN and code not in TR.code_words(code)


# ------------------------------------------------------------ real botocore clients, connections that really drop

class Dropping:
    """A small HTTP server on this machine: it reads each request, counts it, and answers with raw bytes or hangs up."""

    def __init__(self, answer):
        self.answer, self.asked = answer, []
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self.sock.getsockname()[1]}"
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                conn.settimeout(5)
                got = b""
                while b"\r\n\r\n" not in got:
                    more = conn.recv(65536)
                    if not more:
                        break
                    got += more
                if got:
                    self.asked.append(got.split(b" ")[0].decode())
                    conn.sendall(self.answer)


@pytest.fixture
def server():
    started = []

    def start(answer):
        started.append(Dropping(answer))
        return started[-1]
    yield start
    for s in started:
        s.sock.close()


def real_client(url):
    import boto3
    from botocore.config import Config
    return retries.careful(boto3.client(
        "s3", region_name="us-east-1", endpoint_url=url, aws_access_key_id="made-up", aws_secret_access_key="made-up",
        config=Config(connect_timeout=2, read_timeout=2, retries={"mode": "standard", "total_max_attempts": 3},
                      s3={"addressing_style": "path"}, proxies={})))


CUT = b"HTTP/1.1 200 OK\r\nContent-Type: application/xml\r\nContent-Length: 500\r\n\r\n<Create"


@pytest.mark.parametrize("answer", [b"", CUT], ids=["hangs-up", "answer-cut-short"])
def test_a_real_client_sends_a_create_once_and_calls_it_in_doubt(server, answer):
    from tidewater_toolkit.apply import run_calls
    from tidewater_s3.plan import Call
    there = server(answer)
    client = real_client(there.url)
    run = run_calls([Call("CreateBucket", {"Bucket": "made-up-bucket"}, "made up")], lambda _c: client, sleep=lambda _s: None)
    assert not run.ok and retries.unclear(run.code), run.code
    assert there.asked == ["PUT"]


def test_a_real_client_with_nobody_there_is_not_in_doubt():
    from tidewater_toolkit.apply import run_calls
    from tidewater_s3.plan import Call
    with socket.create_server(("127.0.0.1", 0)) as s:
        url = f"http://127.0.0.1:{s.getsockname()[1]}"
    client = real_client(url)
    run = run_calls([Call("CreateBucket", {"Bucket": "made-up-bucket"}, "made up")], lambda _c: client, sleep=lambda _s: None)
    assert run.code == "EndpointConnectionError" and not retries.unclear(run.code)
