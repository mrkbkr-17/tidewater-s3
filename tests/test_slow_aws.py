"""Slow or throttled AWS: tried again with a growing wait, then a plain message, never a hang.

The first part runs real botocore clients answered before anything is sent (test_retry_throttle.py's wire). The second
runs in the extra CI run (TW_S3_TEST_MOTO=1): the tool talks over a real socket to a server on this machine that is slow
or throttles on purpose and passes the rest to Moto, so the time limits are botocore's own at work, only shorter.
"""

from __future__ import annotations

import io
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from botocore.exceptions import ClientError, ConnectTimeoutError, EndpointConnectionError, ReadTimeoutError
from test_retry_throttle import CLIENTS, raises, says, wire  # noqa: F401

from tidewater_s3 import retries as R
from tidewater_s3.aws import AwsAccess
from tidewater_s3.cli import main

TRIES = R.RETRIES["total_max_attempts"]
SLOW_WORDS = "AWS did not answer in time"
BUSY_WORDS = "AWS was busy and turned this down."


# ------------------------------------------------------------ the pause

@pytest.fixture
def clock(monkeypatch):
    class Clock:
        now = 1000.0

        def monotonic(self):
            return self.now
    c = Clock()
    monkeypatch.setattr(R, "time", c)
    return c


def silent(call, kind=ReadTimeoutError, times=R.SILENT_CALLS):
    for _ in range(times):
        with pytest.raises(kind):
            call()


LIST = {"files": lambda c: c.list_objects_v2(Bucket="made-up")}


@pytest.mark.parametrize("kind", [ReadTimeoutError, ConnectTimeoutError, EndpointConnectionError])
@pytest.mark.parametrize("who", CLIENTS)
def test_reads_fail_at_once_after_two_silent_calls(wire, clock, who, kind):  # noqa: F811
    client = CLIENTS[who]("s3")

    def read():
        return LIST.get(who, lambda c: c.list_buckets())(client)
    wire.answer = raises(kind)
    silent(read, kind)
    assert len(wire.sent) == TRIES * R.SILENT_CALLS
    silent(read, kind, times=50)                                   # the same error, nothing sent, no wait
    assert len(wire.sent) == TRIES * R.SILENT_CALLS


def test_one_read_is_tried_again_after_the_pause(wire, clock):  # noqa: F811
    s3 = CLIENTS["tool"]("s3")
    wire.answer = raises(ReadTimeoutError)
    silent(s3.list_buckets)
    clock.now += R.PAUSE_SECONDS
    sent = len(wire.sent)
    silent(s3.list_buckets, times=5)
    assert len(wire.sent) == sent + TRIES                          # one call went out, then paused again
    clock.now += R.PAUSE_SECONDS
    wire.answer = says(403, "AccessDenied")                        # a refusal is an answer: no pause after it
    sent = len(wire.sent)
    for _ in range(5):
        with pytest.raises(ClientError):
            s3.list_buckets()
    assert len(wire.sent) == sent + 5


def test_an_answer_in_between_starts_the_count_again(wire, clock):  # noqa: F811
    s3 = CLIENTS["tool"]("s3")
    for _ in range(4):
        wire.answer = raises(ReadTimeoutError)
        silent(s3.list_buckets, times=R.SILENT_CALLS - 1)
        wire.answer = says(503, "SlowDown")                        # busy is an answer too
        sent = len(wire.sent)
        with pytest.raises(ClientError):
            s3.list_buckets()
        assert len(wire.sent) > sent


def test_the_pause_is_for_one_service_in_one_region_and_never_for_a_write(wire, clock):  # noqa: F811
    access = AwsAccess()
    wire.answer = raises(ReadTimeoutError)
    silent(access.client("s3", "us-east-1").list_buckets)
    for send in (access.client("s3", "eu-west-1").list_buckets, lambda: access.client("kms", "us-east-1").describe_key(KeyId="made-up"),
                 lambda: access.client("s3", "us-east-1").create_bucket(Bucket="made-up")):
        sent = len(wire.sent)
        silent(send, times=1)
        assert len(wire.sent) > sent
    sent = len(wire.sent)
    silent(access.client("s3", "us-east-1").list_buckets, times=1)     # another client of the same sign-in
    assert len(wire.sent) == sent


# ------------------------------------------------------------ on Moto, over a real socket

LIMIT = 0.4          # seconds the tool waits for an answer here, instead of 30
BUCKETS = [f"tw-slow-example-{i:02d}" for i in range(40)]
moto_run = pytest.mark.skipif(os.environ.get("TW_S3_TEST_MOTO") != "1", reason="runs with Moto (TW_S3_TEST_MOTO=1)")
BUSY = b"<Error><Code>SlowDown</Code><Message>made up</Message></Error>"


@pytest.fixture
def server(monkeypatch):
    """server.trouble(method, path) says "slow", "busy" or None (Moto answers); every request is in server.asked."""
    from moto import mock_aws
    from moto.core.botocore_stubber import BotocoreStubber
    from botocore.awsrequest import AWSPreparedRequest
    from botocore.compat import HTTPHeaders

    for key in tuple(os.environ):
        if key.startswith("AWS_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setitem(R.CALL_LIMITS, "read_timeout", LIMIT)
    over = threading.Event()
    moto, one = BotocoreStubber(), threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_):
            pass

        def answer(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.server.asked.append((self.command, self.path))
            kind = self.server.trouble(self.command, self.path)
            if kind == "slow":
                over.wait(30)                                      # far past the limit; let go when the test ends
                self.close_connection = True
                return
            if kind == "busy":
                status, headers, out = 503, {}, BUSY
            else:
                # The service and region are in the signature: Credential=KEY/DATE/REGION/SERVICE/aws4_request
                region, service = self.headers["Authorization"].split("Credential=")[1].split("/")[2:4]
                host = f"{service}.{region}.amazonaws.com"
                sent = HTTPHeaders()
                for k, v in self.headers.items():
                    sent[k] = host if k.lower() == "host" else v
                with one:
                    status, headers, out = moto.process_request(
                        AWSPreparedRequest(self.command, f"https://{host}{self.path}", sent, body, False))
            out = out.encode() if isinstance(out, str) else out
            self.send_response(status)
            for k, v in headers.items():
                if k.lower() not in ("content-length", "connection", "transfer-encoding", "date", "server"):
                    self.send_header(k, str(v))
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(out)
        do_GET = do_PUT = do_POST = do_DELETE = do_HEAD = answer

    with mock_aws():
        import boto3
        s3 = boto3.client("s3")
        for name in BUCKETS:
            s3.create_bucket(Bucket=name)
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        httpd.daemon_threads = True
        httpd.asked, httpd.trouble = [], lambda *_: None
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        yield httpd
        over.set()
        httpd.shutdown()
        httpd.server_close()


def aws_at(server):
    return AwsAccess(endpoint_url=f"http://localhost:{server.server_address[1]}")


def check(server, *more):
    out, err = io.StringIO(), io.StringIO()
    start = time.monotonic()
    code = main(["check", *more], aws=aws_at(server), out=out, err=err)
    return code, out.getvalue(), err.getvalue(), time.monotonic() - start


def first(times, kind, when=lambda method, path: True):
    """The first `times` matching requests get this trouble, the rest an answer."""
    left = [times]

    def trouble(method, path):
        if left[0] and when(method, path):
            left[0] -= 1
            return kind
        return None
    return trouble


@moto_run
def test_the_server_passes_calls_to_moto(server):
    code, out, err, _ = check(server, "--json")
    doc = json.loads(out)
    assert code == 0 and doc["unmanaged_skipped"] == len(BUCKETS) and not doc["errors"], err


@moto_run
@pytest.mark.parametrize("kind", ["slow", "busy"])
def test_a_call_that_works_on_the_last_try_is_just_an_answer(server, kind):
    server.trouble = first(TRIES - 1, kind, lambda method, path: "/?" in path or path == "/")
    start = time.monotonic()
    found = aws_at(server).client("s3", "us-east-1").list_buckets()
    assert {b["Name"] for b in found["Buckets"]} == set(BUCKETS)
    assert len(server.asked) == TRIES
    if kind == "slow":
        assert time.monotonic() - start >= LIMIT * (TRIES - 1)     # it really waited for each


@moto_run
@pytest.mark.parametrize("kind, words", [("slow", SLOW_WORDS), ("busy", BUSY_WORDS)])
def test_a_bucket_list_never_answered_ends_in_a_plain_line(server, kind, words):
    server.trouble = lambda method, path: kind if method == "GET" else None
    code, out, err, took = check(server)
    text = out + err
    assert code == 1 and words in text and "Traceback" not in text and "endpoint" not in text, text
    assert len([a for a in server.asked if a[0] == "GET"]) == TRIES and took < 15


@moto_run
def test_a_check_does_not_wait_for_every_bucket_of_a_silent_aws(server):
    """The list is answered, then nothing: the rest is said to be unread after two calls, not after forty."""
    server.trouble = lambda method, path: "slow" if "tw-slow-example" in path else None
    code, out, err, took = check(server, "--json")
    doc = json.loads(out)
    # The list of directory buckets comes right after, from the same service and region: paused too.
    assert code != 0 and {e["bucket"] for e in doc["errors"]} == {*BUCKETS, "Directory buckets"}, err
    assert {e["error"] for e in doc["errors"]} == {"ReadTimeoutError"}
    assert len([a for a in server.asked if "tw-slow-example" in a[1]]) == TRIES * R.SILENT_CALLS
    assert took < 20
    code, out, err, _ = check(server)
    assert code != 0 and (out + err).count(SLOW_WORDS) == 1 and "Traceback" not in out + err


@moto_run
def test_one_slow_bucket_does_not_stop_the_others(server):
    server.trouble = lambda method, path: "slow" if BUCKETS[7] in path else None
    _code, out, err, _ = check(server, "--json")
    doc = json.loads(out)
    assert [e["bucket"] for e in doc["errors"]] == [BUCKETS[7]], err
    assert doc["unmanaged_skipped"] == len(BUCKETS) - 1


@moto_run
@pytest.mark.parametrize("kind, sent", [("slow", 1), ("busy", TRIES)])
def test_a_new_bucket_is_not_asked_for_again_when_the_answer_is_unclear(server, kind, sent):
    server.trouble = lambda method, path: kind if method == "PUT" else None
    with pytest.raises((ReadTimeoutError, ClientError)):
        aws_at(server).client("s3", "us-east-1").create_bucket(Bucket="tw-slow-new")
    assert len(server.asked) == sent
