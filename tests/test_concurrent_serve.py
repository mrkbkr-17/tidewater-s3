"""Two pages or commands at once against tw-s3 serve: no answer is mixed with
another's, none is half from before a change and half from after it, and nothing the service keeps in memory is lost or
made twice. Requests go over a real socket to this machine only; the made-up account of sample mode, or a stand-in
session, answers for AWS. tests/test_concurrency.py covers the files (state, undo, history) under two writers."""

from __future__ import annotations

import json
import shutil
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from http.client import HTTPConnection
from typing import Any, Callable

import boto3
import pytest

from tidewater_s3 import console_settings as CS
from tidewater_s3 import undo as UNDO
from tidewater_s3 import web
from tidewater_s3.aws import AwsAccess
from tidewater_s3.sample import Sample, SampleAws
from tidewater_s3.settings import Settings, read_console_file
from tidewater_s3.state import CHECK_FILE, State
from tidewater_s3.web import BucketsTool
from tidewater_toolkit.serve import Person

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
PERSON = Person("someone", "admin")


@pytest.fixture
def no_aws(monkeypatch):
    def refused(*a: Any, **k: Any) -> Any:
        raise AssertionError("reached for AWS")
    monkeypatch.setattr(boto3, "Session", refused)
    monkeypatch.setattr(boto3, "client", refused)


@pytest.fixture
def sample(no_aws, tmp_path):
    sm = Sample(Settings(token_file=str(tmp_path / "console.token"), tag_rules_file=str(tmp_path / "tags.toml"),
                         state_dir=str(tmp_path / "state")), now=lambda: NOW, folder=tmp_path / "state")
    shutil.rmtree(UNDO.folder_for(sm.settings.state_dir), ignore_errors=True)
    yield sm
    sm.close()


@pytest.fixture
def tool(sample):
    return BucketsTool(sample.settings, SampleAws(sample.aws.world, sample.aws.members), sample.state,
                       clock=lambda: NOW.timestamp())


@pytest.fixture
def server(tool):
    service = web.S3Service(tool, open=True, tool_id=tool.s.plugin_id, openapi_doc={"openapi": "3.1.0"})
    srv = web.make_server(service, "127.0.0.1", 0)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def often():
    """Python changes threads far more often than it would, so a race shows in a short test."""
    before = sys.getswitchinterval()
    sys.setswitchinterval(1e-5)
    yield
    sys.setswitchinterval(before)


def _ask(server, method: str, path: str, body: Any = None) -> tuple[int, Any]:
    conn = HTTPConnection("127.0.0.1", server.server_address[1], timeout=60)
    try:
        conn.request(method, path, None if body is None else json.dumps(body), {"Content-Type": "application/json"})
        r = conn.getresponse()
        return r.status, json.loads(r.read())
    finally:
        conn.close()


def _together(*jobs: Callable[[], Any]) -> list[Any]:
    """Run the jobs at the same moment; what each returned, or the error it raised."""
    gate = threading.Barrier(len(jobs))

    def go(job: Callable[[], Any]) -> Any:
        gate.wait(30)
        try:
            return job()
        except Exception as e:   # noqa: BLE001 - the test looks at it
            return e
    with ThreadPoolExecutor(len(jobs)) as pool:
        return list(pool.map(go, jobs))


def _managed(sample) -> list[str]:
    return [b["bucket"] for b in sample.state.last_check()["result"]["buckets"]
            if b["status"] == "ok" and not b["bucket"].endswith("--x-s3")]


def _changeable(sample, server, n: int) -> list[str]:
    """n buckets whose description can be changed (one being emptied cannot)."""
    out = [b for b in _managed(sample)[:n + 4] if _ask(server, "POST", "/v1/plan", {
        "action": "change", "bucket": b, "fields": {"description": "Made-up probe"}})[1]["status"] == "planned"]
    assert len(out) >= n
    return out[:n]


def _change(server, bucket: str, description: str) -> dict[str, Any]:
    status, doc = _ask(server, "POST", "/v1/plan", {"action": "change", "bucket": bucket,
                                                     "fields": {"description": description}})
    assert status == 200 and doc["status"] == "planned", doc
    return doc["plan"]


# ------------------------------------------------------------ pages at once

def test_every_page_asked_at_once_answers_as_it_does_alone(sample, server, often):
    buckets = _managed(sample)[:6]
    paths = ["/v1/status", "/v1/needs", "/v1/agents", "/v1/plugin.json", "/v1/settings", "/v1/forms/bucket",
             *(f"/v1/pages/{k}" for k in ("overview", "buckets", "accounts", "regions", "tables", "tips", "cleanup",
                                          "request-metrics")),
             *(f"/v1/pages/buckets/{b}{tail}" for b in buckets for tail in ("", "/who", "/storage", "/access"))]
    for p in paths:
        _ask(server, "GET", p)        # whatever a first look keeps is kept now
    alone = {p: _ask(server, "GET", p) for p in paths}
    with ThreadPoolExecutor(24) as pool:
        for p, got in zip(paths * 3, pool.map(lambda p: _ask(server, "GET", p), paths * 3)):
            if p == "/v1/forms/bucket":      # each New bucket form has its own random code
                assert got[0] == alone[p][0]
                continue
            assert got == alone[p], p


@pytest.mark.usefixtures("end_user_services")
def test_the_made_up_files_are_dated_by_the_services_own_clock(sample, server):
    """They were dated by the computer's, so the same page asked again a minute later said something else."""
    status, page = _ask(server, "GET", f"/v1/pages/buckets/{_managed(sample)[0]}/files")
    assert status == 200 and "modified 2026-11-15 15:00 UTC" in json.dumps(page)      # README.txt: 30 days before NOW


def test_plans_made_at_once_are_each_about_their_own_bucket(sample, server, often):
    buckets = _changeable(sample, server, 6)
    docs = _together(*(lambda b=b: _change(server, b, f"Made-up words for {b}") for b in buckets))
    for b, plan in zip(buckets, docs):
        assert plan["bucket"] == b
        assert f"Made-up words for {b}" in json.dumps(plan)
        assert not any(f"Made-up words for {o}" in json.dumps(plan) for o in buckets if o != b)


def test_pages_stay_right_while_buckets_are_made_and_deleted(sample, server, often):
    """The list of buckets changes under the pages that read it; sample mode failed on it now and then."""
    world, stop = sample.aws.world, threading.Event()
    client = SampleAws(world).s3("us-east-1")

    def churn() -> None:
        n = 0
        while not stop.is_set():
            n += 1
            client.create_bucket(Bucket=f"made-up-churn-{n % 7}-{n}")
            client.delete_bucket(Bucket=f"made-up-churn-{n % 7}-{n}", ExpectedBucketOwner=world.account)
    t = threading.Thread(target=churn)
    t.start()
    try:
        for status, doc in _together(*(lambda p=p: _ask(server, "GET", p) for p in
                                       ["/v1/pages/accounts", "/v1/pages/regions", "/v1/pages/tables"] * 8)):
            assert status == 200, doc
            assert "Could not list" not in json.dumps(doc)
    finally:
        stop.set()
        t.join(30)


def test_a_page_is_from_before_a_check_or_from_after_it_never_both(sample, server, monkeypatch):
    """A check is saved while an answer that reads the last check several times is put together."""
    state = sample.state
    before = _ask(server, "GET", "/v1/status")[1]
    old = state.last_check()
    new = json.loads(json.dumps(old["result"]))
    for b in new["buckets"]:
        b.update(status="differs", differences=[{"setting": "versioning", "expected": "Enabled", "found": "Suspended"}])
    real, looks = State.last_check, []

    def last_check(self: State) -> Any:
        doc = real(self)
        looks.append(1)
        if len(looks) == 1:
            t = threading.Thread(target=lambda: State(state.folder)._write(CHECK_FILE, {**old, "result": new}))
            t.start()
            t.join(30)
        return doc
    monkeypatch.setattr(State, "last_check", last_check)
    during = _ask(server, "GET", "/v1/status")[1]
    monkeypatch.setattr(State, "last_check", real)
    after = _ask(server, "GET", "/v1/status")[1]
    assert len(looks) >= 2 and before != after
    assert during == before


# ------------------------------------------------------------ settings saved at once

def _save(tool, section: str, **values: Any) -> dict[str, Any]:
    return tool.save_settings({"section": section, "values": values}, PERSON)


def _section_of(tool, key: str) -> str:
    return next(x.key for x in CS.sections(tool.s, tool._setting_lists()) if any(f.key == key for f in x.fields))


def test_two_settings_saved_at_once_are_both_in_effect(tool, monkeypatch):
    """Both saves were kept in the file, but the running service went on with one of them until it was restarted."""
    real, gate = CS.save, threading.Barrier(2)

    def slow(*a: Any, **k: Any) -> Any:
        try:
            gate.wait(1)          # both saves have begun, when nothing keeps them apart
        except threading.BrokenBarrierError:
            pass
        return real(*a, **k)
    monkeypatch.setattr(CS, "save", slow)
    one, two = _section_of(tool, "size_warn_percent"), _section_of(tool, "max_retention_days")
    got = _together(lambda: _save(tool, one, size_warn_percent=71), lambda: _save(tool, two, max_retention_days=4000))
    assert [g["message"] for g in got] == ["Saved.", "Saved."], got
    kept = read_console_file(tool.s.state_dir)
    assert (kept["size_warn_percent"], kept["max_retention_days"]) == (71, 4000)
    assert (tool.s.size_warn_percent, tool.s.max_retention_days) == (71, 4000)


def test_a_second_tab_with_the_old_settings_open_is_told_so(tool):
    base = tool.settings_doc()["base"]
    section = _section_of(tool, "size_warn_percent")
    got = _together(*(lambda n=n: tool.save_settings({"section": section, "values": {"size_warn_percent": n},
                                                      "base": base}, PERSON) for n in (61, 62)))
    saved = [g for g in got if isinstance(g, dict)]
    refused = [g for g in got if isinstance(g, web.HttpError)]
    assert len(saved) == 1 and len(refused) == 1 and refused[0].status == 409, got
    assert tool.s.size_warn_percent == read_console_file(tool.s.state_dir)["size_warn_percent"]


def test_one_request_keeps_the_settings_it_began_with(tool, server, monkeypatch):
    """Settings saved while a page or a plan is being made count from the next request on, also in the threads a page
    reads several buckets or accounts with."""
    seen: list[int] = []
    first = tool.s.old_version_days
    real = tool.status

    def status() -> dict[str, Any]:
        seen.append(tool.s.old_version_days)
        t = threading.Thread(target=lambda: setattr(tool, "s", replace(tool.s, old_version_days=first + 5)))
        t.start()
        t.join(30)
        seen.append(tool.s.old_version_days)
        with ThreadPoolExecutor(2) as pool:
            seen.extend(pool.map(tool.with_request(lambda _: tool.s.old_version_days), range(2)))
        return real()
    monkeypatch.setattr(tool, "status", status)
    assert _ask(server, "GET", "/v1/status")[0] == 200
    assert seen == [first] * 4
    assert tool.s.old_version_days == first + 5


# ------------------------------------------------------------ one plan sent twice in the same moment

def test_the_same_plan_sent_twice_at_once_is_made_once(sample, tool, server):
    """A double click: both requests passed the "being applied right now" look before either had begun."""
    plan = _change(server, _changeable(sample, server, 1)[0], "Made-up double click")
    real, writes, gate = tool._not_again, [], threading.Barrier(2)

    def not_again(p: Any) -> None:
        real(p)
        try:
            gate.wait(1)
        except threading.BrokenBarrierError:
            pass
    tool._not_again = not_again

    class Counting(SampleAws):
        def client(self, service: str, region: str) -> Any:
            inner = super().client(service, region)

            class C:
                def __getattr__(self, name: str) -> Any:
                    if name.startswith("put_"):
                        writes.append(name)
                    return getattr(inner, name)
            return C()
    tool.aws = Counting(sample.aws.world, sample.aws.members)
    got = _together(*(lambda: _ask(server, "POST", "/v1/apply", {"plan": plan}),) * 2)
    assert sorted(s for s, _ in got) == [200, 422], got
    refused = next(d for s, d in got if s == 422)
    assert "being applied right now" in refused["message"]
    assert len(writes) == len(plan["calls"])
    assert len(list(UNDO.folder_for(tool.s.state_dir).glob("*.json"))) == 1


def test_a_plan_can_be_sent_again_after_its_apply_ended(sample, tool, server):
    """The claim on a plan goes with its apply, also when the apply fails on an unexpected error."""
    plan = _change(server, _changeable(sample, server, 1)[0], "Made-up again")
    aws, tool.aws = tool.aws, type("Broken", (SampleAws,), {"s3": lambda self, r: 1 / 0})(sample.aws.world)
    assert _ask(server, "POST", "/v1/apply", {"plan": plan})[0] == 500
    tool.aws = aws
    assert _ask(server, "POST", "/v1/apply", {"plan": plan})[0] == 200


# ------------------------------------------------------------ the first storage reading

def test_two_pages_at_once_make_the_first_storage_reading_once(tool, monkeypatch):
    """Each CloudWatch number costs money: the second page waits for the first one's reading and shows it."""
    for p in tool.state.folder.glob("stats*.json"):
        p.unlink()
    assert tool.state.stats() is None
    real, readings = tool._read_stats, []

    def read(*a: Any) -> Any:
        readings.append(1)
        time.sleep(0.2)
        return real(*a)
    monkeypatch.setattr(tool, "_read_stats", read)
    one, two = _together(tool._stats, tool._stats)
    assert len(readings) == 1 and one and one["per_bucket"] == two["per_bucket"]


# ------------------------------------------------------------ the AWS access the requests share

class _SlowSession:
    """A stand-in boto3 session that, like the real one, must not make two clients at the same moment."""
    made: list[tuple[str, str]] = []
    busy = 0
    clashes = 0

    def client(self, service: str, region_name: str = "", **_: Any) -> Any:
        cls = type(self)
        cls.busy += 1
        cls.clashes += cls.busy > 1
        time.sleep(0.02)
        cls.busy -= 1
        cls.made.append((service, region_name))
        return object()


def test_clients_are_made_one_at_a_time_and_once(monkeypatch):
    """boto3 does not promise that a session may make clients in two threads at once."""
    class Session(_SlowSession):
        made: list[tuple[str, str]] = []
    sessions: list[Any] = []

    def factory(**_: Any) -> Any:
        time.sleep(0.02)
        sessions.append(Session())
        return sessions[-1]
    access = AwsAccess(session_factory=factory)
    _together(*(lambda i=i: access.client(("s3", "kms")[i % 2], "us-east-1") for i in range(8)))
    assert len(sessions) == 1 and Session.clashes == 0
    assert sorted(Session.made) == [("kms", "us-east-1"), ("s3", "us-east-1")]


def test_the_account_is_never_empty_or_the_old_one_when_the_sign_in_changes(monkeypatch):
    """The sign-in is read again about once a minute. When it was for another account by then, a page asking at that
    moment could get no account at all, or the old account kept for the new keys."""
    asked = threading.Event()
    go_on = threading.Event()

    class Sts:
        numbers = iter(["111122223333", "444455556666"])

        def get_caller_identity(self) -> dict[str, str]:
            number = next(self.numbers)
            if number.startswith("1"):
                asked.set()
                go_on.wait(10)
            return {"Account": number}

    class Session:
        def client(self, service: str, **_: Any) -> Any:
            return Sts()
    access = AwsAccess(session_factory=lambda **_: Session())
    with ThreadPoolExecutor(1) as pool:
        answer = pool.submit(access.account_id)
        assert asked.wait(10)
        access.forget_account()          # new keys came in while AWS was being asked with the old ones
        go_on.set()
        assert answer.result(30) == "444455556666"
    assert access.account_id() == "444455556666"


def test_many_callers_at_once_are_all_taken(server):
    """The listening socket kept five callers waiting at most; more had to try again a second later."""
    assert server.request_queue_size >= 100
    got = _together(*(lambda: _ask(server, "GET", "/v1/health"),) * 60)
    assert all(g == (200, {"status": "up", "contract": "v1"}) for g in got), got
