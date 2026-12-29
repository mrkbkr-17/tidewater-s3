"""S3 pages at the edges, with stand-in AWS: an empty account,
1,000+ buckets, odd names and regions, one bucket this sign-in may not read, and calls that fail, are slow or never
answer. Every page answers; one that cannot show its bucket says why in one plain line; nothing crashes (no 500,
no Python words). Crawls the sample service as the console does (tests/test_sample_pages.py), with the made-up
account changed before its check runs. Offline: boto3 and the network fail the tests."""

from __future__ import annotations

import copy
import json
import re
import socket
import time
from datetime import datetime, timezone

import pytest
import tidewater_s3.sample as SM
from botocore.exceptions import ConnectTimeoutError, EndpointConnectionError, ReadTimeoutError
from tidewater_s3.sample import Sample, SampleError
from tidewater_s3.settings import Settings
from tidewater_s3.web import BucketsTool, S3Service, openapi_doc

from test_sample_pages import crawl, form_body

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
ANSWERS = {200, 400, 403, 404, 422, 502, 503}      # never 500: every failure is a plain message
PYTHON = re.compile(r"Traceback|KeyError|TypeError|AttributeError|ValueError|object at 0x|\bnan\b|\bNoneType\b")
LEGACY = "My_Old_Bucket"    # us-east-1 buckets made before 2018 may have capitals and underscores
ODD = [("a.b.c", "us-east-1"), ("x" * 63, "ap-southeast-5"), ("123", "mx-central-1"),
       ("dots.and-dashes.example.com", "il-central-1"), ("a--b", "af-south-1"), ("xn--abc-123", "ap-east-2"),
       ("gov-one", "us-gov-west-1"), ("cn-one", "cn-north-1"), ("eu-old", "eu-west-1")]


def _plain(rows):
    """Error rows without the request ID and time AWS's answer gave them (test_request_id_errors.py checks those)."""
    return [{k: v for k, v in row.items() if k not in ("details", "support")} for row in rows]



@pytest.fixture
def no_aws(monkeypatch):
    import boto3

    def refused(*a, **k):
        raise AssertionError("sample mode reached for AWS or the network")
    for target, name in ((boto3, "Session"), (boto3, "client"), (socket.socket, "connect"),
                         (socket, "create_connection"), (socket, "getaddrinfo")):
        monkeypatch.setattr(target, name, refused)


class Stand:
    """One made-up client whose calls pass through rule(name, kwargs) first (which may raise as AWS does)."""

    def __init__(self, inner, rule):
        self._inner, self._rule = inner, rule

    def __getattr__(self, name):
        real = getattr(self._inner, name)
        if not callable(real):
            return real

        def call(*a, **k):
            self._rule(name, k)
            return real(*a, **k)
        return call


def world(tmp_path, monkeypatch, *, change=None, client=None, buckets=0):
    """The sample service, its made-up account changed by change(world) and every client wrapped by
    client(service, region, real) before the seeded check reads it."""
    build, made = SM.build_world, SM.SampleAws.client
    if change:
        def built(settings, now, extra=0):
            w, members = build(settings, now, extra)
            change(w)
            return w, members
        monkeypatch.setattr(SM, "build_world", built)
    if client:
        monkeypatch.setattr(SM.SampleAws, "client", lambda self, service, region: client(service, region,
                                                                                         made(self, service, region)))
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path / "state", buckets=buckets)
    tool = BucketsTool(sm.settings, sm.aws, sm.state, clock=lambda: NOW.timestamp())
    svc = S3Service(tool, open=True, tool_id=sm.settings.plugin_id, openapi_doc=openapi_doc())

    def call(method, path, body=None):
        return svc.handle(method, path, {}, json.dumps(body).encode() if body is not None else b"")
    return sm, call


def no_buckets(w):
    for part in (w.buckets, w.profiles, w.access_points, w.table_buckets, w.scans):
        part.clear()


def odd_names(w):
    """Copies of a managed bucket under odd names, in odd and opt-in regions, and one old-style name."""
    source = next(n for n in w.buckets if n.startswith("chen-li-"))
    for name, region in [*ODD, (LEGACY, "us-east-1")]:
        w.buckets[name] = {**copy.deepcopy(w.buckets[source]), "region": region}
        w.profiles[name] = copy.deepcopy(w.profiles.get(source, {}))


def refusing(prefix, code="AccessDenied"):
    """Every call about a bucket whose name starts with prefix is refused, as S3 does for a bucket policy that
    denies this role."""
    def wrap(service, region, real):
        def rule(name, k):
            if str(k.get("Bucket", "")).startswith(prefix) or prefix in json.dumps(k, default=str):
                raise SampleError(code, "Access Denied")
        return Stand(real, rule)
    return wrap


def failing(make, services=None):
    """Every read (get, list, head, describe; not the bucket list) fails with make()."""
    def wrap(service, region, real):
        def rule(name, k):
            if (services is None or service in services) and name.startswith(("get_", "list_", "head_", "describe_")) \
                    and name != "list_buckets":
                raise make()
        return Stand(real, rule)
    return wrap


def walk(call, forms_too=True):
    """Every page reachable from the manifest, every form sent as it opens, every straight-to-plan button:
    {path: (status, doc)}. Fails on any status outside ANSWERS, any error without a message, Python words."""
    seen, plans, forms = crawl(call)
    answers = dict(seen)
    if forms_too:
        for form in forms:
            answers[f"form {form['title']} {len(answers)}"] = call("POST", "/v1/plan", form_body(form))
        for body in plans:
            answers[f"plan {json.dumps(body)}"] = call("POST", "/v1/plan", body)
    for where, (status, doc) in answers.items():
        assert status in ANSWERS, (where, status, doc)
        if status != 200:
            message = doc.get("message") or ""
            assert (message or doc.get("problems")) and "\n" not in message, (where, doc)
        if not where.endswith("openapi.json"):
            assert not PYTHON.search(json.dumps(doc)), (where, PYTHON.search(json.dumps(doc)).group(0))
    return seen


def errors(seen):
    return {p: (s, d.get("message")) for p, (s, d) in seen.items() if s != 200}


# ------------------------------------------------------------------ an empty account

def test_an_empty_account_answers_every_page(no_aws, tmp_path, monkeypatch):
    sm, call = world(tmp_path, monkeypatch, change=no_buckets)
    seen = walk(call)
    pages = [p for p in seen if p.startswith("/v1/pages/")]
    assert {"/v1/pages/overview", "/v1/pages/buckets", "/v1/pages/regions", "/v1/pages/tables"} <= set(pages)
    assert errors({p: v for p, v in seen.items() if "account=" not in p}) == {}
    _, page = call("GET", "/v1/pages/buckets")
    assert page["rows"] == [] and page["line"].endswith("no other buckets in the account.")
    assert page["empty"].startswith("Tidewater doesn't manage any buckets yet")
    _, overview = call("GET", "/v1/pages/overview")
    assert "No buckets yet" in json.dumps(overview)


def test_buckets_gone_since_the_check_say_so_not_try_again(no_aws, tmp_path, monkeypatch):
    """The kept check lists buckets deleted since: their cards say there is no such bucket. They said "could not
    read bucket ... just now; try again in a minute", and a minute never helped."""
    sm, call = world(tmp_path, monkeypatch)
    names = sorted(n for n in sm.aws.world.buckets if not n.endswith("--x-s3"))
    no_buckets(sm.aws.world)
    seen = walk(call, forms_too=False)
    cards = {p: v for p, v in errors(seen).items() if p.split("?")[0].endswith(("/who", "/storage", "/access",
                                                                                 "/access-points"))}
    assert cards
    for path, (status, message) in cards.items():
        assert "just now" not in message, (path, message)
        assert status == 404 and message.startswith("no bucket "), (path, message)
    assert all(f"/v1/pages/buckets/{n}" in seen for n in names if f"/v1/pages/buckets/{n}" in seen)


# ------------------------------------------------------------------ odd names and regions

def test_odd_names_and_regions_answer_every_page(no_aws, tmp_path, monkeypatch):
    sm, call = world(tmp_path, monkeypatch, change=odd_names)
    seen = walk(call)
    _, page = call("GET", "/v1/pages/buckets")
    rows = {r["key"]: r for r in page["rows"]}
    for name, region in ODD:
        assert name in rows, name
        assert seen[f"/v1/pages/buckets/{name}"][0] == 200, name
        for card in ("who", "storage", "access", "access-points"):
            assert seen[f"/v1/pages/buckets/{name}/{card}"][0] == 200, (name, card)
        assert region in json.dumps(seen[f"/v1/pages/buckets/{name}"][1]), name
    # Only the old-style name may not open its cards, and it says why with the step, not "just now".
    others = {p: v for p, v in errors(seen).items() if "account=" not in p}
    assert others and all(LEGACY in p for p in others), others
    for path, (status, message) in others.items():
        assert status == 400 and "just now" not in message, (path, message)
        assert "not an S3 bucket name" in message, message
        if not path.endswith("/export"):
            assert message.endswith("Then reload this page."), message


def test_a_63_character_name_keeps_its_row_and_page_whole(no_aws, tmp_path, monkeypatch):
    sm, call = world(tmp_path, monkeypatch, change=odd_names)
    long = "x" * 63
    _, page = call("GET", "/v1/pages/buckets")
    row = next(r for r in page["rows"] if r["key"] == long)
    assert row["title"] == long and row["open"] == f"/v1/pages/buckets/{long}"
    status, detail = call("GET", f"/v1/pages/buckets/{long}")
    assert status == 200 and detail["title"] == long


# ------------------------------------------------------------------ one bucket this sign-in may not read

def test_one_bucket_refused_says_so_and_the_rest_answer(no_aws, tmp_path, monkeypatch):
    """Refused from the start: the check cannot tell it from another team's bucket (its tags are refused too), so
    it is counted with the buckets this tool does not manage; its pages say it may not be read."""
    sm, call = world(tmp_path, monkeypatch, client=refusing("chen-li-"))
    victim = next(n for n in sm.aws.world.buckets if n.startswith("chen-li-"))
    seen = walk(call)
    _, page = call("GET", "/v1/pages/buckets")
    assert victim not in {r["key"] for r in page["rows"]}
    assert "Tidewater doesn't manage 6 other buckets in this account" in page["line"], page["line"]
    for path in (f"/v1/pages/buckets/{victim}", *(f"/v1/pages/buckets/{victim}/{c}" for c in ("who", "storage",
                                                                                               "access"))):
        status, doc = call("GET", path)
        assert status == 403, (path, status, doc)
        assert doc["message"] == (f"Could not read bucket {victim!r}: it belongs to another account, or this sign-in "
                                  "may not read it. Sign in to the bucket's account, or ask its owner for access.")
    # Every other bucket opens.
    for row in page["rows"]:
        if not row["key"].endswith("--x-s3"):
            assert seen.get(row["open"], (200,))[0] == 200, row["key"]


def test_a_bucket_refused_after_the_check_shows_its_kept_page(no_aws, tmp_path, monkeypatch):
    """Read last night, refused now: the bucket page shows what the check kept; its cards say why."""
    sm, call = world(tmp_path, monkeypatch)
    victim = next(n for n in sm.aws.world.buckets if n.startswith("chen-li-"))
    real = sm.aws.client
    monkeypatch.setattr(sm.aws, "client", lambda service, region: refusing(victim)(service, region,
                                                                                   real(service, region)))
    status, doc = call("GET", f"/v1/pages/buckets/{victim}")
    assert status == 200 and doc["title"] == victim
    status, doc = call("GET", f"/v1/pages/buckets/{victim}/storage")
    assert status == 403 and "may not read it" in doc["message"]


def test_a_managed_bucket_refused_at_the_next_check_stays_listed(no_aws, tmp_path, monkeypatch):
    """Managed last night, its bucket policy changed by hand since so this role is refused: the next check kept it
    as not read, with AWS's code, instead of dropping it as another team's bucket (it vanished from the list)."""
    from tidewater_s3.check import check
    sm, call = world(tmp_path, monkeypatch)
    victim = next(n for n in sm.aws.world.buckets if n.startswith("chen-li-"))
    _, before = call("GET", "/v1/pages/buckets")
    real = sm.aws.client

    def client(service, region):
        return refusing(victim)(service, region, real(service, region))
    result = check(lambda region: client("s3", region), sm.aws.account_id(), sm.settings,
                   kms_for=lambda region: client("kms", region), control_for=lambda region: client("s3control", region),
                   scan_for=client)
    assert _plain(result.refused) == [{"bucket": victim, "region": "us-east-1", "error": "AccessDenied"}]
    sm.state.save_check({"status": "clean" if result.clean else "differences", **result.to_dict()})
    _, page = call("GET", "/v1/pages/buckets")
    row = next(r for r in page["rows"] if r["key"] == victim)
    assert row["status"] == "Could not be read at the last check" and row["tone"] == "attention"
    assert len(page["rows"]) == len(before["rows"])
    # It is listed, not counted as another team's. The sample's kept check names three more that this check can't find
    # (sample.UNMANAGED_ROWS), so the count goes from 5 to the 2 that are there.
    other = "Tidewater doesn't manage {} other buckets in this account, so it doesn't check them."
    assert before["line"].split("; ", 1)[1] == other.format(5) and len(SM.UNMANAGED_ROWS) == 3
    assert page["line"].split("; ", 1)[1] == other.format(2)


@pytest.mark.parametrize("refused", [None, "AccessDenied", [None, 3, "x"], [{"bucket": 5}], [{"bucket": "gone"}]])
def test_damaged_or_unknown_refusals_change_nothing(refused):
    from tidewater_s3.state import carry_unchecked
    before = {"at": "2026-12-14T02:30:00Z", "result": {"buckets": [{"bucket": "b1", "status": "ok"}]}}
    result = {"buckets": [], "errors": [], "unmanaged_skipped": 2, "refused": refused}
    assert carry_unchecked(result, before) == result


def test_a_refused_bucket_is_carried_once_even_if_also_an_error():
    from tidewater_s3.state import UNCHECKED, carry_unchecked
    before = {"at": "2026-12-14T02:30:00Z", "result": {"buckets": [{"bucket": "b1", "status": "ok", "region": "us-east-1"}]}}
    e = {"bucket": "b1", "region": "us-east-1", "error": "AccessDenied"}
    out = carry_unchecked({"buckets": [], "errors": [dict(e)], "unmanaged_skipped": 1, "refused": [dict(e)]}, before)
    assert [b["status"] for b in out["buckets"]] == [UNCHECKED]
    assert out["unmanaged_skipped"] == 1        # carried as the error, so the skipped count is left as it was


# ------------------------------------------------------------------ 1,000+ buckets, odd names and one refused

def test_twelve_hundred_buckets_with_odd_names_and_one_refused(no_aws, tmp_path, monkeypatch):
    sm, call = world(tmp_path, monkeypatch, change=odd_names, client=refusing("chen-li-"), buckets=1200)
    started = time.perf_counter()
    status, page = call("GET", "/v1/pages/buckets")
    took = time.perf_counter() - started
    assert status == 200 and took < 3.0, took
    keys = [r["key"] for r in page["rows"]]
    assert len(keys) == len(set(keys)) and len(keys) >= 1200
    assert {n for n, _ in ODD} <= set(keys)
    assert "could not be read" not in page["line"] and "no other buckets" not in page["line"]
    started = time.perf_counter()
    status, overview = call("GET", "/v1/pages/overview")
    assert status == 200 and time.perf_counter() - started < 8.0
    assert not PYTHON.search(json.dumps(overview))
    for name in ("a.b.c", "x" * 63, keys[600], keys[-1]):
        assert call("GET", f"/v1/pages/buckets/{name}")[0] == 200, name


# ------------------------------------------------------------------ calls that fail, are slow or never answer

FAILURES = {
    "busy": (lambda: SampleError("ServiceUnavailable", "Please reduce your request rate."), "AWS was busy"),
    "throttled": (lambda: SampleError("SlowDown", "Please reduce your request rate."), "AWS was busy"),
    "no answer in time": (lambda: ReadTimeoutError(endpoint_url="https://s3.us-east-1.amazonaws.com"),
                          "did not answer in time"),
    "slow to connect": (lambda: ConnectTimeoutError(endpoint_url="https://s3.us-east-1.amazonaws.com"),
                        "Could not reach AWS"),
    "no network": (lambda: EndpointConnectionError(endpoint_url="https://s3.us-east-1.amazonaws.com"),
                   "Could not reach AWS"),
    "all refused": (lambda: SampleError("AccessDenied", "Access Denied"), "may not read it"),
}


@pytest.mark.parametrize("kind", FAILURES)
def test_failed_reads_after_the_check_say_why_never_crash(no_aws, tmp_path, monkeypatch, kind):
    """The check ran last night; now every read fails this way. Pages from the kept check answer; every bucket
    card says why in plain words."""
    make, words = FAILURES[kind]
    sm, call = world(tmp_path, monkeypatch)
    real = sm.aws.client
    monkeypatch.setattr(sm.aws, "client", lambda service, region: failing(make)(service, region, real(service, region)))
    seen = walk(call)
    for tab in ("/v1/pages/overview", "/v1/pages/buckets", "/v1/status", "/v1/needs"):
        assert seen[tab][0] == 200, tab
    cards = {p: v for p, v in errors(seen).items() if p.startswith("/v1/pages/buckets/")}
    assert cards
    for path, (status, message) in cards.items():
        assert "just now; try again in a minute" not in message, (path, message)
        assert words in message or "no managed bucket" in message, (path, message)


@pytest.mark.parametrize("kind", FAILURES)
def test_failed_reads_during_the_check_say_why_never_crash(no_aws, tmp_path, monkeypatch, kind):
    """Every read failed during the check too: the Buckets list says how many could not be read and where,
    never "no other buckets"; member account pages say why, not "through the account role"."""
    make, words = FAILURES[kind]
    sm, call = world(tmp_path, monkeypatch, client=failing(make))
    seen = walk(call)
    _, page = call("GET", "/v1/pages/buckets")
    assert "could not be read in eu-west-1 and us-east-1" in page["line"] and "no other buckets" not in page["line"]
    members = {p: v for p, v in errors(seen).items() if "account=" in p}
    for path, (status, message) in members.items():
        assert "through the account role" not in message or "AccessDenied" in message or kind == "all refused", \
            (path, message)


def test_a_member_bucket_that_does_not_answer_says_so(no_aws, tmp_path, monkeypatch):
    """Was "Could not read this bucket through the account role; check the account's role" for a timeout."""
    sm, call = world(tmp_path, monkeypatch, client=failing(lambda: ReadTimeoutError(endpoint_url="https://s3")))
    status, doc = call("GET", "/v1/pages/buckets/warehouse-prod-use1-u2h7?account=analytics")
    assert status == 502
    assert doc["message"].startswith("Could not read this bucket. AWS did not answer in time")


def test_cloudwatch_down_leaves_every_page_whole(no_aws, tmp_path, monkeypatch):
    sm, call = world(tmp_path, monkeypatch, client=failing(lambda: SampleError("Throttling", "Rate exceeded"),
                                                           services={"cloudwatch"}))
    seen = walk(call)
    assert errors({p: v for p, v in seen.items() if "account=" not in p}) == {}


# ------------------------------------------------------------------ time limits on live calls

def test_every_live_client_has_time_limits(monkeypatch):
    """botocore's own limits are 60 s to connect, 60 s a read and up to 5 tries: one silent region held a page
    for minutes. Offline: the session is made, no call is sent."""
    from tidewater_s3 import aws as AWS
    session = AWS.reading_botocore_session(lambda: {}, None)
    config = session.get_default_client_config()
    assert (config.connect_timeout, config.read_timeout) == (5, 30)
    assert config.retries == {"mode": "standard", "total_max_attempts": 3}
    client = session.create_client("s3", region_name="us-east-1", aws_access_key_id="x", aws_secret_access_key="y")
    assert (client.meta.config.connect_timeout, client.meta.config.read_timeout) == (5, 30)
