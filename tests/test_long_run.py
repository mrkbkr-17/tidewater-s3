"""tw-s3 serve runs for weeks: what it holds must not grow with the requests it answered.

Two looks. The real service (tw-s3 serve --sample, its own process) answers 10,000 requests over a socket: every page
and form, odd addresses, plans, changes, settings saves and callers who hang up; the objects Python holds, its open files,
threads and state folder must stay where they were after the first few thousand. The memory the system counts has only a
loose limit: Python gives it back in large pieces, so it climbs in steps to a level (64 MB from 30,000 requests to 50,000)
while the objects stay the same. Then each kind of request is counted alone in this process. A leak planted on purpose
must be found by both. Made-up data only: no AWS keys, and the way out is a closed port."""

from __future__ import annotations

import gc
import itertools
import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
import weakref
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.client import HTTPConnection
from pathlib import Path
from typing import Any, Callable

import pytest
from test_sample_pages import FORM_CASES, SALES_QUERY, form_body
from tidewater_s3 import undo as UNDO
from tidewater_s3.plan import Plan
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings
from tidewater_s3.state import PREVIEW_FILE, PREVIEW_MAX
from tidewater_s3.web import BucketsTool, S3Service, openapi_doc

REQUESTS, WARM_UP, PART, CALLERS = 10_000, 4_000, 1_000, 4
OBJECTS = 1_000             # over the 6,000 requests measured (it moves by about 150); one kept for each would be 6,000
MEMORY_KB = 20_000
STATE_BYTES = 450_000       # the files of the state folder, once what has a limit of its own is set aside: undo notes (200) and
#                             the plans shown (PREVIEW_MAX, for 7 days), which are counted instead. About 434,000 today, most of
#                             it the sample's own made-up past, there from the start: history.json (107,000), growth.json
#                             (82,000) and stats.json (34,000). A leak shows in STATE_GROWTH, long before it shows here
STATE_GROWTH = 10_000       # bytes, from the first reading to the last; two kept for each request would be 12,000
KEPT_PER_REQUEST = 0.5      # objects; keeping so much as each request's address is 1
START = ["/v1/plugin.json", "/v1/health", "/v1/status", "/v1/needs", "/v1/agents", "/v1/settings", "/v1/openapi.json"]
LINK = re.compile(r'"(/v1/(?:pages|forms)/[^"{]+)"')
Ask = Callable[..., "tuple[int, Any]"]


def every_address(ask: Ask) -> list[str]:
    """Every page and form linked from any answer, as a console finds them."""
    found, seen = set(START), set()
    while found - seen:
        for path in sorted(found - seen):
            seen.add(path)
            found |= set(LINK.findall(json.dumps(ask("GET", path)[1])))
    assert len(seen) > 200
    return sorted(seen)


class Mix:
    """The kinds of request, each asked with a new number so nothing kept by address or name is met twice."""

    def __init__(self, ask: Ask) -> None:
        self.ask, self.n = ask, itertools.count()
        self.addresses = every_address(ask)
        self.plans = [form_body(ask("GET", f"/v1/forms/{k}{q}")[1], a) for k, (q, a) in FORM_CASES.items()]
        self.change = form_body(ask("GET", f"/v1/forms/s3_bucket_change{SALES_QUERY}")[1], {"description": "x"})

    def page(self) -> int:
        return self.ask("GET", self.addresses[next(self.n) % len(self.addresses)])[0]

    def odd(self) -> int:
        n = next(self.n)
        path = self.addresses[n % len(self.addresses)]
        if n % 2:
            return self.ask("GET", f"{path.partition('?')[0]}-{n}")[0]
        return self.ask("GET", f"{path}{'&' if '?' in path else '?'}region=us-odd-{n}&account={n:012d}&bucket=b{n}&prefix=p{n}")[0]

    def plan(self) -> int:
        n = next(self.n)
        body = json.loads(json.dumps(self.plans[n % len(self.plans)]))
        if n % 3 == 0:
            body["bucket"] = f"nobody-has-{n}"
        return self.ask("POST", "/v1/plan", body)[0]

    def make(self, body: dict[str, Any], confirm: Any = True) -> str:
        status, doc = self.ask("POST", "/v1/plan", body)
        assert status == 200 and doc["status"] == "planned", doc
        status, done = self.ask("POST", "/v1/apply", {"plan": doc["plan"], "confirm": confirm or doc["plan"]["bucket"]})
        assert status == 200, done
        return doc["plan"]["bucket"]

    def apply(self) -> int:
        self.make({**self.change, "fields": {**self.change["fields"], "description": f"Reports number {next(self.n)}"}})
        return 200

    def bucket(self) -> int:
        """A bucket made and deleted again."""
        name = self.make(form_body(self.ask("GET", "/v1/forms/s3_bucket")[1], {}))
        self.make({"type": "s3_bucket", "action": "delete", "bucket": name}, confirm=None)
        return 200

    def save(self) -> int:
        base = self.ask("GET", "/v1/settings")[1]["base"]
        status, doc = self.ask("PUT", "/v1/settings", {"section": "metrics", "base": base,
                                                       "values": {"size_warn_percent": 60 + next(self.n) % 30}})
        assert status == 200, doc
        return status


# ------------------------------------------------------------------------------------- the real service, 10,000 requests

# Planted on purpose, one for each thing measured: the service keeps something of every request it answers.
LEAKS = {
    "objects": "kept.append(a[1] + ' ')",
    "memory": "kept.append(bytearray(16384))",
    "files": "kept.append(open(os.devnull))",
    "threads": "t = threading.Thread(target=threading.Event().wait, daemon=True); t.start()",
    "state folder": "open(os.path.join(os.environ['TMPDIR'], 'left-behind'), 'a').write(a[1])",
}
# The command as it is, with one address more: how many objects it holds.
# It takes Ctrl-C's signal even when started where that is switched off (as under a script's "&"): the stop below is one.
COUNTED = """
import gc, os, signal, sys, threading
signal.signal(signal.SIGINT, signal.default_int_handler)
from tidewater_s3 import cli, web
kept, answer = [], web.S3Service.handle
def handle(self, *a, **k):
    if a[1] == "/objects":
        gc.collect()
        return 200, sys.getallocatedblocks()
    {leak}
    return answer(self, *a, **k)
web.S3Service.handle = handle
sys.exit(cli.main(sys.argv[1:]))
"""


class Service:
    def __init__(self, folder: Path, leak: str | None = None) -> None:
        self.tmp, self.log = folder / "tmp", folder / "serve.log"
        self.tmp.mkdir(parents=True)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("AWS_", "TW_S3_", "TIDEWATER_"))}
        closed = dict.fromkeys(("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"), "http://127.0.0.1:9")
        # A file or socket left for Python to close says so in the log.
        env.update(closed, HOME=str(folder), TMPDIR=str(self.tmp), AWS_EC2_METADATA_DISABLED="true",
                   PYTHONDONTWRITEBYTECODE="1", PYTHONUNBUFFERED="1", PYTHONWARNINGS="always::ResourceWarning")
        code = COUNTED.format(leak=LEAKS[leak] if leak else "pass")
        with self.log.open("wb") as out:
            self.process = subprocess.Popen([sys.executable, "-c", code, "serve", "--sample", "--open", "--port", "0"],
                                            stdout=out, stderr=subprocess.STDOUT, env=env)
        self.port = 0
        for _ in range(600):
            found = re.search(r"http://127\.0\.0\.1:(\d+)/v1/", self.log.read_text(errors="replace"))
            if found:
                self.port = int(found[1])
                return
            if self.process.poll() is not None:
                break
            time.sleep(0.1)
        self.stop()
        pytest.fail(f"tw-s3 serve did not start:\n{self.log.read_text(errors='replace')[-2000:]}")

    def ask(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        conn = HTTPConnection("127.0.0.1", self.port, timeout=60)
        try:
            conn.request(method, path, None if body is None else json.dumps(body), {"Content-Type": "application/json"})
            answer = conn.getresponse()
            return answer.status, json.loads(answer.read())
        finally:
            conn.close()

    def hang_up(self, n: int) -> int:
        """A caller who leaves: before the answer, inside the request line, inside the body, or after nonsense."""
        sent = (b"GET /v1/pages/overview HTTP/1.1\r\n\r\n", b"GET /v1/pa", b'POST /v1/plan HTTP/1.1\r\nContent-Length: 500\r\n\r\n{"a"',
                b"\x00\xff nonsense\r\n\r\n", b"")[n % 5]
        with socket.create_connection(("127.0.0.1", self.port), timeout=60) as s:
            s.sendall(sent)
        return 0

    def holds(self) -> dict[str, int]:
        """What the process holds now that nobody is asking (its last threads get a moment to end)."""
        objects = self.ask("GET", "/objects")[1]
        proc, before = Path(f"/proc/{self.process.pid}"), None
        for _ in range(50):
            status = (proc / "status").read_text()
            now = {"memory": int(re.search(r"VmRSS:\s+(\d+)", status)[1]),
                   "threads": int(re.search(r"Threads:\s+(\d+)", status)[1]), "files": len(os.listdir(proc / "fd"))}
            if now == before:
                break
            before = now
            time.sleep(0.1)
        kept = [p for p in self.tmp.rglob("*") if p.is_file()]
        shown = [p for p in kept if p.name == PREVIEW_FILE]
        return {**now, "objects": objects, "undo notes": sum(p.parent.name == "undo" for p in kept),
                "plans shown": sum(len(json.loads(p.read_text())) for p in shown),
                "state": sum(p.stat().st_size for p in kept if p.parent.name != "undo" and p not in shown)}

    def stop(self) -> int:
        if self.process.poll() is None:
            self.process.send_signal(signal.SIGINT)     # as Ctrl-C
            try:
                self.process.wait(15)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        return self.process.returncode


def grown(parts: list[dict[str, int]]) -> list[str]:
    """What grew from the first reading to the last, in words. Threads and files are counts: one more is too many."""
    first, last = parts[0], parts[-1]
    out = [f"{k}: {first[k]} then {last[k]}" for k in ("threads", "files") if last[k] > first[k]]
    if last["objects"] - first["objects"] > OBJECTS:
        out.append(f"objects: {first['objects']} then {last['objects']}")
    if last["memory"] - first["memory"] > MEMORY_KB:
        out.append(f"memory: {first['memory']} KB then {last['memory']} KB")
    if last["state"] > STATE_BYTES or last["state"] - first["state"] > STATE_GROWTH:
        out.append(f"state folder: {first['state']} bytes then {last['state']}")
    return out


def soak(service: Service, warm_up: int, requests: int) -> tuple[list[dict[str, int]], Counter]:
    """Of each 100 requests: 60 pages and forms, 18 odd addresses, 15 plans, 5 who hang up, a change and a save (the
    change and the save are two requests each)."""
    mix, parts, answers = Mix(service.ask), [], Counter()

    def one(n: int) -> int:
        k = n % 100
        return (mix.apply() if k == 50 else mix.save() if k == 99 else service.hang_up(n // 20) if k % 20 == 7
                else mix.plan() if k % 20 in (3, 11, 17) else mix.odd() if k % 5 == 4 else mix.page())
    with ThreadPoolExecutor(CALLERS) as pool:
        for start in range(0, requests, PART):
            answers.update(pool.map(one, range(start, start + PART)))
            if start + PART >= warm_up:
                parts.append(service.holds())
    return parts, answers


needs_proc = pytest.mark.skipif(not Path("/proc/self/fd").is_dir(), reason="reads /proc (Linux)")


@needs_proc
def test_ten_thousand_requests_leave_memory_files_and_threads_where_they_were(tmp_path):
    service = Service(tmp_path / "run")
    try:
        parts, answers = soak(service, WARM_UP, REQUESTS)
        assert answers.total() == REQUESTS and answers[200] > REQUESTS * 0.7, answers
        assert not set(answers) - {0, 200, 400, 404, 422}, answers      # 0: hung up. Never a 500
        assert not grown(parts), parts
        assert parts[-1]["undo notes"] <= 200 and 0 < parts[-1]["plans shown"] <= PREVIEW_MAX
    finally:
        code = service.stop()
    log = service.log.read_text(errors="replace")
    assert code == 0 and "ResourceWarning" not in log and "Traceback" not in log, log[-2000:]
    assert not list(service.tmp.iterdir())      # the sample's folder goes with it


def test_the_service_stops_at_once_also_when_started_with_ctrl_c_switched_off(tmp_path):
    """Not the machine's load: started under a script's "&" the service never took the stop, and was killed after 15 s."""
    before = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        service = Service(tmp_path / "run")
    finally:
        signal.signal(signal.SIGINT, before)
    assert service.ask("GET", "/v1/health")[0] == 200
    started = time.monotonic()
    assert service.stop() == 0 and time.monotonic() - started < 5, service.log.read_text(errors="replace")[-2000:]
    assert not list(service.tmp.iterdir())


@needs_proc
@pytest.mark.parametrize("leak", LEAKS)
def test_a_planted_leak_is_found(tmp_path, leak):
    service = Service(tmp_path / "run", leak)
    try:
        if leak in ("files", "threads"):            # a few hundred show it, and more would run into the system's limit on open files
            mix = Mix(service.ask)
            parts = [service.holds()]
            for _ in range(20):
                mix.page()
            parts.append(service.holds())
        else:
            parts, _ = soak(service, 1_000, 4_000)
    finally:
        service.stop()
    assert leak in [g.partition(":")[0] for g in grown(parts)], parts


# ------------------------------------------------------------------------------------- each kind of request, exactly

@pytest.fixture(scope="module")
def inside(tmp_path_factory):
    """The sample service in this process, with a clock the test moves."""
    import boto3

    def refused(*a: Any, **k: Any) -> Any:
        raise AssertionError("sample mode reached for AWS")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(boto3, "Session", refused)
        mp.setattr(boto3, "client", refused)
        at = [datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc).timestamp()]
        sm = Sample(Settings(), now=lambda: datetime.fromtimestamp(at[0], timezone.utc),
                    folder=tmp_path_factory.mktemp("long-run") / "state")
        tool = BucketsTool(sm.settings, sm.aws, sm.state, clock=lambda: at[0])
        svc = S3Service(tool, open=True, tool_id=sm.settings.plugin_id, openapi_doc=openapi_doc())

        def ask(method: str, path: str, body: Any = None) -> tuple[int, Any]:
            return svc.handle(method, path, {}, b"" if body is None else json.dumps(body).encode())
        mix = Mix(ask)

        def hour() -> int:
            """An hour later: the storage numbers are read again in the background when they are due."""
            at[0] += 3600
            status = ask("GET", "/v1/pages/overview")[0]
            if tool._refreshing is not None:
                tool._refreshing.join(60)
            return status
        mix.hour = hour
        yield mix, sm, svc
        sm.close()


def kept(one: Callable[[], Any], times: int) -> float:
    """Objects Python still holds for each call, once the caches with a limit have filled. Measured again when there
    are many: a leak shows every time, something else in this test run only once."""
    least = float("inf")
    for _ in range(times):
        one()
    for _ in range(3):
        gc.collect()
        before = sys.getallocatedblocks()
        for _ in range(times):
            one()
        gc.collect()
        least = min(least, (sys.getallocatedblocks() - before) / times)
        if least < KEPT_PER_REQUEST:
            break
    return least


# times; objects a call may leave (a bucket made and deleted is five requests, and its names are in caches with a limit)
KINDS = {"page": (1500, KEPT_PER_REQUEST), "odd": (1500, KEPT_PER_REQUEST), "plan": (1000, KEPT_PER_REQUEST),
         "save": (400, KEPT_PER_REQUEST), "apply": (60, 5.0), "bucket": (60, 5.0), "hour": (200, 5.0)}


@pytest.mark.parametrize("kind", KINDS)
def test_no_kind_of_request_leaves_anything_behind(inside, kind):
    mix, sm, _ = inside
    times, most = KINDS[kind]
    clients = len(sm.aws._clients)
    assert kept(getattr(mix, kind), times) < most
    # Every AWS client is kept for the next page, so an address must not be able to make one for a region of its own.
    assert len(sm.aws._clients) <= clients + 12 and not [r for _, r in sm.aws._clients if "odd" in r]


def test_one_small_thing_kept_for_each_request_is_found(inside, monkeypatch):
    mix, _, svc = inside
    addresses, answer = [], svc.handle
    monkeypatch.setattr(svc, "handle", lambda m, target, *a: (addresses.append(target + " "), answer(m, target, *a))[1])
    assert kept(mix.page, 1500) >= 0.9


def test_an_apply_reads_the_undo_notes_one_at_a_time(tmp_path, monkeypatch):
    """200 notes are kept, each with its whole plan: an apply held them all at once, only to number its own."""
    class Note(dict):
        """A dict that can be counted while it lives."""

    folder, live, most, load = tmp_path / "undo", weakref.WeakValueDictionary(), [0], UNDO._load
    folder.mkdir()
    for n in range(50):
        (folder / f"20261215T150000{n:03d}Z-b-change-{n}.json").write_text(json.dumps(
            {"kind": UNDO.KIND, "turn": n + 1, "status": "done", "plan_checksum": f"sha256:{n}", "bucket": f"b{n}", "calls": []}))

    def counted(path: Path) -> Any:
        doc = load(path)
        if doc is None:
            return None
        doc = Note(doc)
        live[id(doc)] = doc
        most[0] = max(most[0], len(live))
        return doc
    monkeypatch.setattr(UNDO, "_load", counted)
    plan = Plan(bucket="b", region="us-east-1", account_id="111122223333", request={}, calls=(), expected={}, action="change")
    note = UNDO.UndoNote(folder, plan)
    note.start()
    assert note.doc["turn"] == 51
    assert UNDO.spent(folder, "sha256:none") is None and not UNDO.under_way(folder, "sha256:none")
    assert not UNDO.cut_unplanned(folder, "sha256:none")
    note.finish("refused", "nothing was made")
    assert 1 <= most[0] <= 3
