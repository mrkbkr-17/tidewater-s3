"""What S3's web door answers, word for word, before a request reaches the service, and what it writes in the log. The server
itself is the toolkit's (serve.make_server); web.py gives it S3's sentences and choices. No AWS: made-up requests over a local
socket."""

from __future__ import annotations

import json
import socket
import threading
import time

import pytest
from tidewater_toolkit import serve
from tidewater_toolkit.testing import SECRET

from signed_note import signed
from tidewater_s3 import file_buttons as BUTTONS
from tidewater_s3 import web
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings

ON_PLAN = b"POST /v1/plan HTTP/1.1\r\nHost: x\r\n"
SAID = {
    "chunks": (ON_PLAN + b"Transfer-Encoding: chunked\r\n\r\n0\r\n\r\n", 411, "send the body with a Content-Length (not in chunks)"),
    "two lengths": (ON_PLAN + b"Content-Length: 2\r\nContent-Length: 5\r\n\r\n{}", 400,
                    "the request has two different Content-Length headers; send one"),
    "no length": (ON_PLAN + b"Content-Length: +2\r\n\r\n{}", 400,
                  "Content-Length must be a whole number of bytes; send the body's length"),
    "too large": (ON_PLAN + b"Content-Length: 1000001\r\n\r\n{}", 413, "the body is too large"),
    "far too large": (ON_PLAN + b"Content-Length: " + b"9" * 40 + b"\r\n\r\n{}", 413, "the body is too large"),
    "too large for a piece": (b"PUT /v1/files/upload/part HTTP/1.1\r\nContent-Length: 8388609\r\n\r\n{}", 413, "the body is too large"),
    "cut short": (ON_PLAN + b"Content-Length: 50\r\n\r\n{}", 400, "the body ended before its Content-Length; send the whole body"),
    "long address": (b"GET /v1/" + b"a" * 70_000 + b" HTTP/1.1\r\n\r\n", 414, "the address is too long"),
    "many headers": (b"GET /v1/status HTTP/1.1\r\n" + b"X: y\r\n" * 150 + b"\r\n", 431, "the request has too many or too long headers"),
    "other method": (b"BREW /v1/status HTTP/1.1\r\n\r\n", 501, "this service answers GET, POST and PUT"),
    "other version": (b"GET /v1/status HTTP/9.9\r\n\r\n", 505, "this service speaks HTTP/1.0 and HTTP/1.1"),
    "no HTTP": (b"GARBAGE\r\n\r\n", 400, "the request is not valid HTTP"),
}


@pytest.fixture
def service(tmp_path):
    sm = Sample(Settings(), folder=tmp_path / "state")
    yield web.S3Service(web.BucketsTool(sm.settings, sm.aws, sm.state), SECRET, tool_id=sm.settings.plugin_id,
                        openapi_doc=web.openapi_doc())
    sm.close()


@pytest.fixture
def server(service, monkeypatch):
    monkeypatch.setattr(serve, "BODY_SECONDS", 1)
    srv = web.make_server(service, "127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


def ask(server, data: bytes, close_write: bool = True) -> tuple[int, dict]:
    with socket.create_connection(server.server_address[:2], timeout=20) as s:
        s.sendall(data)
        if close_write:
            s.shutdown(socket.SHUT_WR)
        got = b""
        while chunk := s.recv(65536):
            got += chunk
    head, _, body = got.partition(b"\r\n\r\n")
    assert head.startswith(b"HTTP/1.0 ") and b"Content-Type: application/json" in head
    return int(head.split(b" ")[1]), json.loads(body or b"{}")


@pytest.mark.parametrize("case", SAID)
def test_a_request_that_never_reaches_the_service_is_answered_in_s3s_words(server, case):
    data, status, message = SAID[case]
    assert ask(server, data) == (status, {"status": "error", "message": message})


def test_a_caller_that_stalls_is_told(server):
    assert ask(server, ON_PLAN + b"Content-Length: 50\r\n\r\n{", close_write=False) == (
        408, {"status": "error", "message": "the request took too long to arrive; send it again"})


def test_a_stopping_service_takes_no_change_and_still_shows_pages(server, service):
    assert service.tool.changes is server.changes and server.request_queue_size == 128
    server.changes.stop()
    assert ask(server, ON_PLAN + b"Content-Length: 2\r\n\r\n{}") == (503, {"status": "error", "message": (
        "S3 is stopping, so nothing was changed. Try again in a minute.")})
    assert ask(server, b"GET /v1/health HTTP/1.1\r\n\r\n")[0] == 200 and not server.changes.under_way()


def test_the_log_names_only_known_addresses(server, capsys):
    for line in (b"GET /v1/health?who=ana HTTP/1.1", b"GET /v1/pages/buckets/ana HTTP/1.1", b"BREW /v1/health HTTP/1.1",
                 b"POST /v1/files/download HTTP/1.1"):
        ask(server, line + b"\r\n\r\n")
    ask(server, SAID["cut short"][0])
    time.sleep(0.1)
    assert capsys.readouterr().out.splitlines() == ["GET /v1/health 200", "GET - 401", "- /v1/health 501",
                                                    "POST /v1/files/download 401", "POST /v1/plan 400"]


def piece(note: dict[str, str], size: int) -> bytes:
    head = [b"PUT " + BUTTONS.PART.encode() + b"?bucket=b&key=k&upload=u&part=1 HTTP/1.1", b"Content-Length: %d" % size,
            *(f"{k}: {v}".encode() for k, v in note.items())]
    return b"\r\n".join(head) + b"\r\n\r\n" + b"x" * size


def note(service, **claims) -> dict[str, str]:
    now = int(time.time())
    return signed({"sub": "sam", "name": "Sam", "aud": service.tool_id, "iat": now, "exp": now + 60, **claims}, SECRET)


@pytest.mark.usefixtures("end_user_services")
def test_an_end_user_s_large_piece_comes_in_whole(server, service, monkeypatch):
    """Somebody without a role for S3 uploads from their own files page: the door must not ask for a role that only the other
    addresses need. Who they are is checked by the page's own rule once the piece is here."""
    came = []
    monkeypatch.setattr(BUTTONS, "answer", lambda _tool, method, path, _query, body, _read: came.append((method, path)) or {
        "status": "sent", "part": 1, "bytes": len(body), "sha256": "made-up"})
    end_user = note(service, roles=[], username="sam.rivera", groups=[], groups_complete=True, user_self_service_on=True)
    for who in (end_user, note(service, roles=["admin"], team=True)):
        status, doc = ask(server, piece(who, 2_000_000))
        assert (status, doc["bytes"]) == (200, 2_000_000)
    assert came == [("PUT", BUTTONS.PART)] * 2


@pytest.mark.usefixtures("end_user_services")
def test_a_large_piece_from_nobody_the_console_signed_is_refused(server, service):
    small, large = (ask(server, piece({}, size)) for size in (10, 2_000_000))
    assert small == large and small[0] == 401
    switched_off = note(service, roles=[], username="sam.rivera", groups=[], groups_complete=True, user_self_service_on=False)
    assert ask(server, piece(switched_off, 2_000_000)) == ask(server, piece(switched_off, 10)) and ask(server, piece(switched_off, 10))[0] == 403
