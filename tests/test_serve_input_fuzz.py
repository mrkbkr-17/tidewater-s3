"""tw-s3 serve under odd input: odd addresses and query values, unicode and
control characters in names, bodies that are not JSON objects or are huge, deep or full of NaN, a wrong, missing,
non-ASCII or out-of-range person header, tampered plans, and raw HTTP a console would never send (bad or negative
Content-Length, chunks, slow callers, bad request lines, unknown methods). Every answer is one plain JSON line with a
4xx status, never a 500, a Python message, the console's token or this machine's folders; the server keeps answering.

Offline: the sample's made-up account; boto3 is never reached. Random choices are seeded, so a failure repeats."""

from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import io
import json
import random
import re
import socket
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl, quote, urlsplit

import pytest
import schema_check
import tidewater_s3.web as web
from tidewater_s3 import cli
from tidewater_s3.plan import Plan, PlanError
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings
from tidewater_s3.depth import MAX_DEPTH
from tidewater_s3.web import BucketsTool, S3Service, body_json, log_line, make_server, openapi_doc, state_relative
from tidewater_toolkit import serve
from tidewater_toolkit.plan import canonical
from signed_note import console_header
from tidewater_toolkit.testing import SECRET

from test_sample_pages import crawl, form_body

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
ADMIN = ("admin",)
PYTHON = re.compile(r"Traceback|File \"|KeyError|TypeError|AttributeError|ValueError|RecursionError|OverflowError|"
                    r"object at 0x|NoneType|not subscriptable|indices must be|object has no attribute|\bnan\b|<class ")
SURROGATE, RLO, NUL, ESC = chr(0xD800), chr(0x202E), chr(0), chr(0x1B)
# Odd address parts, as a console or a person typing an address could send them (percent-encoded).
ODD_PARTS = ["%00", "%FF", "%ED%A0%80", "..", "%2e%2e%2f%2e%2e", "a%2Fb", quote("日本語"), quote(RLO + "evil"),
             "%3Cscript%3E", "a" * 3000, "%25", "%0d%0aX-Bad:%201", quote("😀"), "%20", "-1",
             "99999999999999999999999", "NaN", "1e400"]
# Odd values in a JSON body, of every kind.
WEIRD = [None, [], {}, 5, -1, 0, 1.5, 1e308, True, "", " ", "x" * 5000, "日本語", SURROGATE, RLO + "x", "<b>", "../..",
         "a" + NUL + "b", "NaN", ["a"], {"a": 1}, "99999999999999999999"]
NOT_OBJECTS = {
    "empty list": b"[]", "null": b"null", "number": b"1", "text": b'"x"', "cut short": b"{", "not UTF-8": b"\xff\xfe{}",
    "byte order mark": b"\xef\xbb\xbf{}", "NaN": b'{"x": NaN}', "Infinity": b'{"x": -Infinity}',
    "too large": b'{"x": 1e999}', "5,000 digits": b'{"x": ' + b"9" * 5000 + b"}",
    "deep lists": b"[" * 100_000 + b"]" * 100_000, "deep objects": b'{"a":' * 20_000 + b"1" + b"}" * 20_000,
    "NaN deep inside": b'{"plan": {"calls": [{"parameters": {"x": NaN}}]}}',
}
BODY_ROUTES = [("POST", "/v1/plan"), ("POST", "/v1/apply"), ("PUT", "/v1/settings"), ("POST", "/v1/needs/x/answer")]


@pytest.fixture
def sample(tmp_path, monkeypatch):
    import boto3

    def no_session(*a, **k):
        raise AssertionError("the test made a boto3 session")
    monkeypatch.setattr(boto3, "Session", no_session)
    monkeypatch.setattr(boto3, "client", no_session)
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path / "state")
    yield sm
    sm.close()


@pytest.fixture
def svc(sample):
    tool = BucketsTool(sample.settings, sample.aws, sample.state, clock=lambda: NOW.timestamp())
    return S3Service(tool, SECRET, tool_id=sample.settings.plugin_id, openapi_doc=openapi_doc(),
                     clock=lambda: NOW.timestamp())


def hdr(sample, roles=ADMIN, person="sam-rivera"):
    return console_header(SECRET, person, roles, sample.settings.plugin_id, seconds=120, now=NOW.timestamp())


def enc(doc) -> bytes:
    """JSON as a client could send it: unicode as is, a lone surrogate as its UTF-8-like bytes (not valid UTF-8)."""
    return json.dumps(doc, ensure_ascii=False).encode("utf-8", "surrogatepass")


def plain(where, status, doc, tmp_path, ok=(200, 400, 401, 403, 404, 405, 409, 411, 413, 422)):
    """One answer as the console needs it: a known status, JSON with no NaN, a one-line message when refused, and
    no Python words, token or folder of this machine anywhere in it."""
    assert status in ok, (where, status, doc)
    text = json.dumps(doc, allow_nan=False)
    if status != 200:
        message = doc.get("message") or ""
        assert (message or doc.get("problems")) and "\n" not in message, (where, doc)
        assert not PYTHON.search(text), (where, PYTHON.search(text).group(0), text[:300])
    for secret in (SECRET, str(tmp_path), str(Path.home())):
        assert secret not in text, (where, "leaks", text[:300])
    return text


def sample_plans(svc, h):
    """Every form as it opens and every straight-to-plan button of the sample console."""
    _, plans, forms = crawl(lambda m, p, b=None: svc.handle(m, p, h, b""))
    return [form_body(f) for f in forms] + plans


# ------------------------------------------------------------------ odd addresses and query values

@pytest.mark.parametrize("part", ODD_PARTS)
def test_odd_address_parts_answer_in_plain_words(svc, sample, tmp_path, part):
    for path in (f"/v1/pages/{part}", f"/v1/pages/buckets/{part}", f"/v1/pages/buckets/{part}/files",
                 f"/v1/pages/tables/{part}", f"/v1/forms/{part}", f"/v1/needs/{part}/answer", f"/v1/{part}",
                 f"/{part}", f"/v1/pages/buckets?q={part}&account={part}", f"/v1/forms/s3_bucket?bucket={part}&do={part}",
                 f"/v1/needs?user={part}"):
        method = "POST" if path.endswith("/answer") else "GET"
        plain(path, *svc.handle(method, path, hdr(sample), b"{}" if method == "POST" else b""), tmp_path)


def test_every_sample_link_with_odd_parts_and_query_values_answers_plainly(svc, sample, tmp_path):
    h = hdr(sample)
    seen, _, _ = crawl(lambda m, p, b=None: svc.handle(m, p, h, b""))
    links = sorted(u for u in seen if u.startswith("/v1/pages/") or u.startswith("/v1/forms/"))
    assert len(links) > 100
    rnd = random.Random(11)
    tried = 0
    for url in links:
        parts = urlsplit(url)
        segs, query = parts.path.split("/"), parse_qsl(parts.query, keep_blank_values=True)
        for odd in rnd.sample(ODD_PARTS, 4):
            for i in range(3, len(segs)):                      # each part after /v1/pages/
                path = "/".join(segs[:i] + [odd] + segs[i + 1:]) + (f"?{parts.query}" if parts.query else "")
                plain(path, *svc.handle("GET", path, h, b""), tmp_path)
                tried += 1
            for j in range(len(query)):                        # each query value
                q = "&".join(f"{k}={odd if n == j else quote(v)}" for n, (k, v) in enumerate(query))
                plain(f"{parts.path}?{q}", *svc.handle("GET", f"{parts.path}?{q}", h, b""), tmp_path)
                tried += 1
    assert tried > 1000


def test_unicode_names_come_back_as_written_not_mangled(svc, sample):
    status, doc = svc.handle("GET", "/v1/pages/buckets/" + quote("日本語-bucket"), hdr(sample), b"")
    assert status == 404 and "日本語-bucket" in doc["message"]


# ------------------------------------------------------------------ bodies

@pytest.mark.parametrize("name", NOT_OBJECTS)
@pytest.mark.parametrize("method,path", BODY_ROUTES)
def test_a_body_that_is_not_a_json_object_is_400_in_plain_words(svc, sample, tmp_path, name, method, path):
    status, doc = svc.handle(method, path, hdr(sample), NOT_OBJECTS[name])
    plain(name, status, doc, tmp_path, ok=(400,))
    assert doc["message"].startswith("the body ")


def test_who_is_asking_comes_before_what_they_sent(svc):
    for method, path in BODY_ROUTES:
        status, doc = svc.handle(method, path, {}, NOT_OBJECTS["deep lists"])
        assert status == 401, (path, doc)


def test_a_body_at_the_size_limit_is_read_and_answered(svc, sample, tmp_path):
    filler = "x" * (serve.MAX_BODY - 100)
    for method, path in BODY_ROUTES:
        body = enc({"action": "create", "fields": {"purpose": filler}})
        assert len(body) <= serve.MAX_BODY
        plain(path, *svc.handle(method, path, hdr(sample), body), tmp_path)


def test_body_json_reads_plain_objects_and_refuses_the_rest():
    assert body_json(b"") == {}
    assert body_json(('{"a": [1, 2.5, ' + json.dumps("é") + "]}").encode()) == {"a": [1, 2.5, "é"]}
    for raw_body in NOT_OBJECTS.values():
        with pytest.raises(serve.HttpError) as e:
            body_json(raw_body)
        assert e.value.status == 400


def _depth(doc) -> int:
    return 1 + max(map(_depth, doc.values() if isinstance(doc, dict) else doc), default=0) \
        if isinstance(doc, (dict, list)) else 0


def test_the_depth_limit_is_the_tools_own_on_every_python():
    """json.loads stops at a depth that differs by Python version (3.14 reads 20,000 levels), so body_json counts."""
    def objects(n):
        return b'{"a":' * (n - 1) + b"{}" + b"}" * (n - 1)

    def lists(n):    # n levels, the outer object included, beside a flat neighbour
        return b'{"flat": [1], "a": ' + b"[" * (n - 1) + b"]" * (n - 1) + b"}"
    for made in (objects, lists):
        assert _depth(body_json(made(MAX_DEPTH))) == MAX_DEPTH
        for n in (MAX_DEPTH + 1, 900, 5000):
            with pytest.raises(serve.HttpError) as e:
                body_json(made(n))
            assert e.value.status == 400 and "nested too deeply" in str(e.value), n
    assert body_json(b'{"a": "' + b"[" * 5000 + b'"}') == {"a": "[" * 5000}     # brackets in a text are no depth


def test_the_plans_the_tool_makes_are_far_from_the_depth_limit(svc, sample):
    assert max(_depth({"plan": made}) for made in made_plans(svc, hdr(sample))) * 4 <= MAX_DEPTH


def test_every_form_and_plan_button_with_odd_values_never_crashes(svc, sample, tmp_path):
    h = hdr(sample)
    bodies = sample_plans(svc, h)
    assert len(bodies) > 100
    rnd = random.Random(5)
    for body in bodies:
        for key in [k for k in body if k != "fields"]:
            for value in rnd.sample(WEIRD, 4):
                plain(f"{key}={value!r:.30}", *svc.handle("POST", "/v1/plan", h, enc({**body, key: value})), tmp_path)
        for key in list(body.get("fields") or {}) + ["not-a-field"]:
            for value in rnd.sample(WEIRD, 3):
                doc = {**body, "fields": {**(body.get("fields") or {}), key: value}}
                plain(f"fields.{key}={value!r:.30}", *svc.handle("POST", "/v1/plan", h, enc(doc)), tmp_path)


def test_fields_of_the_wrong_kind_at_the_top_are_refused(svc, sample, tmp_path):
    h = hdr(sample)
    for key in ("action", "type", "fields", "account", "bucket", "savings_tip"):
        for value in WEIRD:
            status, doc = svc.handle("POST", "/v1/plan", h, enc({"action": "change", "bucket": "x", key: value}))
            plain(f"{key}={value!r:.30}", status, doc, tmp_path)


# ------------------------------------------------------------------ apply: tampered plans

def _paths(o, at=()):
    if isinstance(o, dict):
        for k, v in o.items():
            yield at + (k,)
            yield from _paths(v, at + (k,))
    elif isinstance(o, list):
        for i, v in enumerate(o[:3]):
            yield at + (i,)
            yield from _paths(v, at + (i,))


def _set(o, at, value):
    for k in at[:-1]:
        o = o[k]
    o[at[-1]] = value


def made_plans(svc, h):
    out = []
    for body in sample_plans(svc, h):
        status, doc = svc.handle("POST", "/v1/plan", h, enc(body))
        if status == 200 and isinstance(doc.get("plan"), dict) and doc["plan"].get("calls"):
            out.append(doc["plan"])
    return out


def test_a_plan_changed_anywhere_is_refused_unless_it_means_the_same(svc, sample, tmp_path):
    h = hdr(sample)
    good = made_plans(svc, h)
    assert len(good) > 50
    rnd = random.Random(3)
    applied_changed = []
    for made in rnd.sample(good, 25):
        for at in rnd.sample(list(_paths(made)), 12):
            for value in rnd.sample(WEIRD, 3):
                changed = copy.deepcopy(made)
                _set(changed, at, value)
                for confirm in ({}, {"confirm": value}):
                    status, doc = svc.handle("POST", "/v1/apply", h, enc({"plan": changed, **confirm}))
                    plain(f"{at}={value!r:.30}", status, doc, tmp_path)
                    if status == 200 and canonical(changed) != canonical(made):
                        # Only a change that reads back as the same plan (a call with no service is an S3 call).
                        again = Plan.from_dict(changed, check_sum=False).to_dict()
                        if canonical(again) != canonical(made):
                            applied_changed.append((at, value))
    assert applied_changed == []


def test_malformed_plans_say_what_is_wrong_in_plain_words(svc, sample, tmp_path):
    h = hdr(sample)
    made = made_plans(svc, h)[0]
    for change in (lambda d: d.update(calls="x"), lambda d: d.update(calls=["CreateBucket"]),
                   lambda d: d["calls"][0].update(parameters=None), lambda d: d["calls"].__setitem__(0, []),
                   lambda d: d.update(request=None), lambda d: d.pop("bucket"), lambda d: d.update(expected=[1])):
        broken = copy.deepcopy(made)
        change(broken)
        with pytest.raises(PlanError) as e:
            Plan.from_dict(broken)
        assert "malformed" in str(e.value) and not PYTHON.search(str(e.value)), str(e.value)
        status, doc = svc.handle("POST", "/v1/apply", h, enc({"plan": broken}))
        plain("apply", status, doc, tmp_path, ok=(422,))


def test_the_undo_note_is_named_inside_the_state_folder_not_this_machine(tmp_path):
    folder = tmp_path / "state"
    assert state_relative(str(folder / "undo" / "2026-12-15T150000-x.json"), folder) == "undo/2026-12-15T150000-x.json"
    assert state_relative("/elsewhere/note.json", folder) == "note.json"


def test_an_applied_plan_answers_with_the_undo_note_inside_the_state_folder(svc, sample, tmp_path):
    h = hdr(sample)
    for made in made_plans(svc, h):
        status, done = svc.handle("POST", "/v1/apply", h, enc({"plan": made, "confirm": made["bucket"]}))
        if status == 200 and done["result"].get("undo_file"):
            note = done["result"]["undo_file"]
            assert note.startswith("undo/") and not note.startswith("/"), note
            assert (sample.state.folder / note).is_file()
            plain("apply", status, done, tmp_path)
            return
    pytest.fail("no sample plan could be applied")


# ------------------------------------------------------------------ settings and Needs you

def test_settings_saves_with_odd_values_answer_plainly(svc, sample, tmp_path):
    h = hdr(sample)
    status, doc = svc.handle("GET", "/v1/settings", h, b"")
    assert status == 200
    keys = list(doc.get("values") or {})[:60] + ["not_a_setting"]
    assert len(keys) > 10
    rnd = random.Random(9)
    for key in keys:
        for value in rnd.sample(WEIRD, 6):
            for body in ({"values": {key: value}}, {key: value}):
                plain(f"{key}={value!r:.30}", *svc.handle("PUT", "/v1/settings", h, enc(body)), tmp_path)


def test_needs_answers_with_odd_ids_and_values_answer_plainly(svc, sample, tmp_path):
    h = hdr(sample)
    _, doc = svc.handle("GET", "/v1/needs?user=sam-rivera", h, b"")
    ids = [i["id"] for i in doc.get("items", [])][:3] + ["", "x" * 3000, "日本語", RLO]
    for need in ids:
        for key in ("choice", "own_words", "snooze_until"):
            for value in WEIRD:
                path = "/v1/needs/" + quote(need, safe="") + "/answer"
                plain(f"{need[:20]} {key}={value!r:.20}", *svc.handle("POST", path, h, enc({key: value})), tmp_path)


# ------------------------------------------------------------------ the person header

def signed(payload: bytes) -> dict[str, str]:
    """A header signed with the console's token around any payload: what only a broken console could send."""
    body = base64.urlsafe_b64encode(payload).rstrip(b"=").decode()
    sig = hmac.new(SECRET.encode(), f"v1.{body}".encode(), hashlib.sha256).digest()
    return {serve.PERSON_HEADER: f"v1.{body}.{base64.urlsafe_b64encode(sig).rstrip(b'=').decode()}"}


T = int(NOW.timestamp())
UNSIGNED = ["", "v1", "v1..", "v1...", "v2.a.b", "v1.é.ü", "v1.a." + chr(0xFF), "v1." + "a" * 100_000 + ".b",
            "v1.a.b" + NUL, "Bearer x", RLO + "v1.a.b"]
SIGNED = [b"[]", b"5", b"\xff", b"{}", b'{"sub":"x","iat":1e400,"exp":1e400}', b'{"sub":"x","iat":NaN,"exp":NaN}',
          json.dumps({"sub": "", "iat": T, "exp": T + 60}).encode(),
          json.dumps({"sub": "x", "iat": "t", "exp": T + 60}).encode(),
          json.dumps({"sub": "x", "iat": T, "exp": T + 60, "roles": 5}).encode(),
          json.dumps({"sub": "x", "iat": T, "exp": T + 10_000}).encode(),
          json.dumps({"sub": "x", "iat": T - 10_000, "exp": T - 9_900}).encode()]
PROTECTED = [("GET", "/v1/status", b""), ("GET", "/v1/needs", b""), ("POST", "/v1/needs/x/answer", b"{}"),
             ("GET", "/v1/agents", b""), ("GET", "/v1/pages/overview", b""), ("GET", "/v1/forms/s3_bucket", b""),
             ("POST", "/v1/plan", b"{}"), ("POST", "/v1/apply", b"{}"), ("GET", "/v1/settings", b""),
             ("PUT", "/v1/settings", b"{}")]


@pytest.mark.parametrize("value", UNSIGNED, ids=range(len(UNSIGNED)))
def test_a_wrong_or_odd_person_header_is_401_in_plain_words(svc, tmp_path, value):
    for method, path, body in PROTECTED:
        status, doc = svc.handle(method, path, {serve.PERSON_HEADER: value}, body)
        plain(path, status, doc, tmp_path, ok=(401,))


@pytest.mark.parametrize("payload", SIGNED, ids=range(len(SIGNED)))
def test_a_signed_header_with_an_odd_payload_is_401_in_plain_words(svc, tmp_path, payload):
    for method, path, body in PROTECTED:
        status, doc = svc.handle(method, path, signed(payload), body)
        plain(path, status, doc, tmp_path, ok=(401,))


def test_roles_given_as_text_never_make_changes(svc, sample, tmp_path):
    # "roles": "admin" is no list of roles (the kit reads it letter by letter); it must never pass the role check.
    header = signed(json.dumps({"sub": "x", "iat": T, "exp": T + 60, "roles": "admin"}).encode())
    status, doc = svc.handle("POST", "/v1/apply", header, b'{"plan": {}}')
    plain("apply", status, doc, tmp_path, ok=(401, 403))


@pytest.mark.parametrize("who", ["日本語", RLO + "evil", "<script>alert(1)</script>", "a" * 500, "x" + NUL + "y"])
def test_a_person_with_an_odd_name_reaches_every_page(svc, sample, tmp_path, who):
    h = console_header(SECRET, who, ADMIN, sample.settings.plugin_id, seconds=120, now=NOW.timestamp())
    for method, path, body in PROTECTED:
        plain(path, *svc.handle(method, path, h, body), tmp_path)
    plain("needs", *svc.handle("GET", "/v1/needs?user=" + quote(who), h, b""), tmp_path)


def test_a_person_without_a_change_role_is_403_for_changes(svc, sample, tmp_path):
    h = hdr(sample, roles=("viewer",))
    for method, path in (("POST", "/v1/apply"), ("PUT", "/v1/settings")):
        status, doc = svc.handle(method, path, h, b"{}")
        plain(path, status, doc, tmp_path, ok=(403,))


# ------------------------------------------------------------------ raw HTTP

@pytest.fixture
def server(svc, monkeypatch):
    monkeypatch.setattr(serve, "BODY_SECONDS", 1)
    srv = make_server(svc, "127.0.0.1", 0)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv
    srv.shutdown()
    srv.server_close()


def raw(srv, data: bytes, close_write: bool = True, wait: float = 10.0) -> bytes:
    with socket.create_connection(srv.server_address[:2], timeout=wait) as s:
        s.sendall(data)
        if close_write:
            s.shutdown(socket.SHUT_WR)
        out = b""
        while chunk := s.recv(65536):
            out += chunk
    return out


def request(sample, method="GET", path="/v1/status", headers=(), body=b"", person=True, path_encoding="latin-1"):
    lines = [f"{method} {path} HTTP/1.1", "Host: x", "Connection: close"]
    if person:
        lines += [f"{k}: {v}" for k, v in hdr(sample).items()]
    lines += [f"{k}: {v}" for k, v in headers]
    head = "\r\n".join(lines) + "\r\n\r\n"
    first, rest = head.split("\r\n", 1)
    return first.encode(path_encoding) + b"\r\n" + rest.encode("latin-1") + body


def answer(data: bytes) -> tuple[int, dict]:
    head, _, body = data.partition(b"\r\n\r\n")
    status = int(head.split(b" ")[1])
    assert b"Content-Type: application/json" in head, head
    return status, json.loads(body)


HTTP_CASES = {
    "Content-Length not a number": (("POST", "/v1/plan", [("Content-Length", "abc")], b"{}"), 400),
    "negative Content-Length": (("POST", "/v1/plan", [("Content-Length", "-1")], b"{}"), 400),
    "Content-Length with a sign": (("POST", "/v1/plan", [("Content-Length", "+2")], b"{}"), 400),
    "Content-Length in other digits": (("POST", "/v1/plan", [("Content-Length", chr(0x662))], b"{}"), 400),
    "huge Content-Length": (("POST", "/v1/plan", [("Content-Length", "9" * 40)], b"{}"), 413),
    "over the limit": (("POST", "/v1/plan", [("Content-Length", str(serve.MAX_BODY + 1))], b"{}"), 413),
    "two Content-Lengths": (("POST", "/v1/plan", [("Content-Length", "2"), ("Content-Length", "5")], b"{}"), 400),
    "in chunks": (("POST", "/v1/plan", [("Transfer-Encoding", "chunked")], b"2\r\n{}\r\n0\r\n\r\n"), 411),
    "body shorter than said": (("POST", "/v1/plan", [("Content-Length", "50")], b"{}"), 400),
    "deep body": (("POST", "/v1/plan", [("Content-Length", "200000")], b"[" * 100_000 + b"]" * 100_000), 400),
    "HEAD": (("HEAD", "/v1/status", [], b""), 405),
    "OPTIONS": (("OPTIONS", "/v1/status", [], b""), 405),
    "unknown method": (("BREW", "/v1/status", [], b""), 501),
    "address too long": (("GET", "/v1/pages/" + "a" * 70_000, [], b""), 414),
    "too many headers": (("GET", "/v1/status", [(f"X-{i}", "y") for i in range(150)], b""), 431),
    "address in raw UTF-8": (("GET", "/v1/pages/buckets/日本", [], b""), 404),
    "terminal codes in the address": (("GET", "/v1/pages/" + ESC + "[2J", [], b""), 404),
}


@pytest.mark.parametrize("case", HTTP_CASES)
def test_raw_http_a_console_never_sends_gets_a_plain_json_answer(server, sample, tmp_path, capsys, case):
    (method, path, headers, body), expected = HTTP_CASES[case]
    if case == "Content-Length in other digits":       # a header value as raw UTF-8 bytes
        data = request(sample, method, path, [], body).replace(b"\r\n\r\n", b"\r\nContent-Length: "
                                                                + chr(0x662).encode() + b"\r\n\r\n", 1)
    else:
        data = request(sample, method, path, headers, body,
                       path_encoding="utf-8" if case == "address in raw UTF-8" else "latin-1")
    got = raw(server, data)
    if method == "HEAD":
        assert int(got.split(b" ")[1]) == expected and got.endswith(b"\r\n\r\n")
    else:
        status, doc = answer(got)
        assert status == expected, (case, doc)
        plain(case, status, doc, tmp_path, ok=(expected,))
        if case == "address in raw UTF-8":
            assert "日本" in doc["message"]
    status, doc = answer(raw(server, request(sample, path="/v1/health")))
    assert status == 200 and doc["status"] == "up"            # still answering
    logged = capsys.readouterr()
    assert "Traceback" not in logged.out + logged.err and ESC not in logged.out
    assert SECRET not in logged.out and serve.PERSON_HEADER not in logged.out


@pytest.mark.parametrize("line", [b"GARBAGE\r\n\r\n", b"GET\r\n\r\n", b"GET /v1/status HTTP/9.9\r\n\r\n",
                                  b"GET /v1/status HTTP/1.1 extra\r\n\r\n", b"\x00\x01\x02\r\n\r\n"])
def test_a_bad_request_line_is_a_plain_error_and_the_log_survives(server, capsys, line):
    status, doc = answer(raw(server, line))
    assert 400 <= status <= 505 and doc["status"] == "error" and doc["message"]
    assert not PYTHON.search(json.dumps(doc))
    logged = capsys.readouterr()
    assert "Traceback" not in logged.out + logged.err


def test_a_caller_that_stops_sending_is_let_go(server, sample, tmp_path):
    started = time.monotonic()
    data = request(sample, "POST", "/v1/plan", [("Content-Length", "50")], b"{")
    status, doc = answer(raw(server, data, close_write=False))
    assert status == 408 and time.monotonic() - started < 8
    plain("slow", status, doc, tmp_path, ok=(408,))


def test_many_silent_callers_do_not_stop_the_service(server, sample):
    silent = [socket.create_connection(server.server_address[:2]) for _ in range(20)]
    try:
        for s in silent:
            s.sendall(b"POST /v1/plan HTTP/1.1\r\nContent-Length: 10\r\n\r\n")
        status, doc = answer(raw(server, request(sample, path="/v1/health")))
        assert status == 200
    finally:
        for s in silent:
            s.close()


def test_an_answer_that_is_not_json_is_a_plain_500(server, svc, sample, monkeypatch):
    monkeypatch.setattr(svc.tool, "status", lambda: {"tone": "ok", "value": float("nan")})
    status, doc = answer(raw(server, request(sample)))
    assert status == 500 and doc["message"] == "the tool failed (its answer was not JSON)"
    schema_check.surprises.clear()      # a broken answer on purpose (conftest.py would name it)


def test_over_http_odd_bodies_and_headers_answer_like_the_service(server, sample, tmp_path):
    for name, body in NOT_OBJECTS.items():
        data = request(sample, "POST", "/v1/plan", [("Content-Length", str(len(body)))], body)
        plain(name, *answer(raw(server, data)), tmp_path, ok=(400,))
    for value in ("v1." + chr(0xE9) + "." + chr(0xFC), "v1.a." + chr(0xFF) * 10):
        data = request(sample, person=False, headers=[(serve.PERSON_HEADER, value)])
        plain(value, *answer(raw(server, data)), tmp_path, ok=(401,))


def test_serve_on_the_command_line_uses_the_hardened_server(monkeypatch, tmp_path):
    made = []

    def seen(*asked):
        made.append(asked)
        raise ValueError("stop here")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(web, "make_server", seen)
    out, err = io.StringIO(), io.StringIO()
    assert cli.main(["serve", "--sample", "--open", "--port", "0"], out=out, err=err) == cli.EXIT_FAILED
    assert len(made) == 1 and "stop here" in err.getvalue()


def test_open_mode_still_listens_on_this_machine_only(svc):
    open_svc = S3Service(svc.tool, None, open=True, openapi_doc=openapi_doc())
    with pytest.raises(ValueError, match="this machine only"):
        make_server(open_svc, "0.0.0.0", 0)


def test_log_lines_have_no_terminal_codes_and_stay_short():
    assert log_line("GET /v1/" + ESC + "[2J\r\nX 200") == "GET /v1/?[2J??X 200"
    assert len(log_line("x" * 10_000)) == 300


def test_access_log_never_repeats_request_text(server, sample, capsys):
    marker = "example-private-path"
    raw(server, request(sample, path=f"/v1/pages/{marker}?X-Amz-Signature={marker}"))
    raw(server, f"{marker} / HTTP/1.0\r\n\r\n".encode())
    raw(server, f"GET /{marker} BAD\r\n\r\n".encode())
    logged = capsys.readouterr()
    assert marker not in logged.out + logged.err
    assert "501" in logged.out and "400" in logged.out


def test_service_scrubs_nested_error_and_authenticated_values(svc, sample, monkeypatch):
    headers = hdr(sample)
    value = next(iter(headers.values()))

    def refuse(*args):
        raise serve.HttpError(400, f"{SECRET} {value} " + "7" * 12)

    monkeypatch.setattr(svc, "_route", refuse)
    status, doc = svc.handle("GET", "/v1/status", headers)
    assert status == 400
    assert doc["message"] == "[redacted] [redacted] [redacted]"
