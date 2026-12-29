"""tw-s3 serve and its /v1/ plug-in API with the console's token: the person header, the manifest and OpenAPI, every
route's wrong method, bad body and refusal, AWS trouble in plain words, the real HTTP server, and the container's
serve. Offline: the sample's made-up account and stand-ins; boto3 and the
network fail the tests. No AWS calls."""

from __future__ import annotations

import io
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import pytest
import tidewater_s3.web as web
from botocore.exceptions import ClientError, NoCredentialsError
from tidewater_s3 import cli, image
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings
from tidewater_s3.web import BucketsTool, S3Service, openapi_doc
from tidewater_toolkit import serve
from tidewater_toolkit.aws import NO_PERMISSION
from signed_note import console_header
from tidewater_toolkit.testing import SECRET

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
OTHER_SECRET = "other-token-" + "y" * 32   # made up
ADMIN = ("admin",)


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
def tool(sample):
    return BucketsTool(sample.settings, sample.aws, sample.state, clock=lambda: NOW.timestamp())


@pytest.fixture
def svc(tool, sample):
    return S3Service(tool, SECRET, tool_id=sample.settings.plugin_id, openapi_doc=openapi_doc(),
                     clock=lambda: NOW.timestamp())


def hdr(sample, roles=ADMIN, secret=SECRET, audience=None, seconds=120, now=None, person="sam-rivera"):
    return console_header(secret, person, roles, sample.settings.plugin_id if audience is None else audience,
                          seconds=seconds, now=NOW.timestamp() if now is None else now)


def body(doc):
    return json.dumps(doc).encode()


# Every route behind the token: (method, path, body).
PROTECTED = [
    ("GET", "/v1/status", b""), ("GET", "/v1/needs", b""), ("POST", "/v1/needs/x/answer", b"{}"),
    ("GET", "/v1/agents", b""), ("GET", "/v1/pages/overview", b""), ("GET", "/v1/pages/buckets", b""),
    ("GET", "/v1/forms/s3_bucket", b""), ("POST", "/v1/plan", b"{}"), ("POST", "/v1/apply", b"{}"),
    ("GET", "/v1/settings", b""), ("PUT", "/v1/settings", b"{}"),
]


# ------------------------------------------------------------------ the service needs the token

def test_a_service_without_the_token_is_refused_unless_open(tool):
    with pytest.raises(ValueError, match="token"):
        S3Service(tool, None, tool_id="s3", openapi_doc=openapi_doc())
    with pytest.raises(ValueError, match="token"):
        S3Service(tool, "", tool_id="s3", openapi_doc=openapi_doc())


def test_open_endpoints_answer_without_the_person_header(svc, sample):
    status, health = svc.handle("GET", "/v1/health")
    assert status == 200 and health == {"status": "up", "contract": "v1"}
    status, m = svc.handle("GET", "/v1/plugin.json")
    assert status == 200 and serve.check_manifest(m) == [] and m["id"] == sample.settings.plugin_id
    assert m["openapi"] == "/v1/openapi.json"
    for tab in m["tabs"]:
        assert tab["page"]["source"].startswith("/v1/pages/")
    status, doc = svc.handle("GET", "/v1/openapi.json")
    assert status == 200 and doc == openapi_doc() == json.loads((ROOT / "openapi.json").read_text())
    assert {"/v1/settings", "/v1/plan", "/v1/apply", "/v1/plugin.json"} <= set(doc["paths"])
    # a trailing slash and a query string are the same endpoint
    assert svc.handle("GET", "/v1/health/?x=1")[0] == 200


@pytest.mark.parametrize("method,path,data", PROTECTED)
def test_every_other_route_needs_a_signed_person(svc, sample, method, path, data):
    status, doc = svc.handle(method, path, {}, data)
    assert status == 401 and doc["status"] == "error" and "missing" in doc["message"]
    for bad, words in [
        (hdr(sample, secret=OTHER_SECRET), "signature does not match"),
        (hdr(sample, audience="another-tool"), "another tool"),
        (hdr(sample, now=NOW.timestamp() - 3600), "expired"),
        (hdr(sample, now=NOW.timestamp() + 3600), "not plausible"),
        ({serve.PERSON_HEADER: "v1.not-base64!.x"}, ""),
        ({serve.PERSON_HEADER: "something else"}, "v1 form"),
    ]:
        status, doc = svc.handle(method, path, bad, data)
        assert status == 401, (path, bad)
        assert words in doc["message"]
        assert SECRET not in json.dumps(doc) and OTHER_SECRET not in json.dumps(doc)


def test_the_header_name_is_read_in_any_case(svc, sample):
    (name, value), = hdr(sample).items()
    assert svc.handle("GET", "/v1/status", {name.lower(): value})[0] == 200
    assert svc.handle("GET", "/v1/status", {name.upper(): value})[0] == 200


def test_a_signed_person_reaches_every_page_of_the_manifest(svc, sample):
    m = svc.handle("GET", "/v1/plugin.json")[1]
    h = hdr(sample)
    for tab in m["tabs"]:
        status, page = svc.handle("GET", tab["page"]["source"], h)
        assert status == 200 and page["kind"] == tab["page"]["kind"], tab
    for rt in m["request_types"]:
        status, form = svc.handle("GET", rt["form"], h)
        assert status == 200 and form["fields"], rt
    status, st = svc.handle("GET", "/v1/status", h)
    assert status == 200 and st["tone"] in ("ok", "attention", "broken", "idle")
    assert svc.handle("GET", "/v1/needs?user=sam-rivera", h)[0] == 200
    assert "agents" in svc.handle("GET", "/v1/agents", h)[1]
    status, settings = svc.handle("GET", "/v1/settings", h)
    assert status == 200 and settings


# ------------------------------------------------------------------ errors in plain words

@pytest.mark.parametrize("method,path", [
    ("POST", "/v1/health"), ("PUT", "/v1/plugin.json"), ("DELETE", "/v1/openapi.json"), ("POST", "/v1/status"),
    ("POST", "/v1/needs"), ("GET", "/v1/needs/x/answer"), ("POST", "/v1/agents"), ("POST", "/v1/pages/overview"),
    ("POST", "/v1/forms/s3_bucket"), ("GET", "/v1/plan"), ("GET", "/v1/apply"), ("PATCH", "/v1/settings"),
    ("DELETE", "/v1/settings/"),
])
def test_a_wrong_method_is_405_and_says_which(svc, sample, method, path):
    status, doc = svc.handle(method, path, hdr(sample), b"")
    assert status == 405 and doc["message"].startswith("use ")


@pytest.mark.parametrize("path", ["/", "/v2/status", "/v1/nothing", "/v1/pages", "/v1/forms/a/b", "/v1/plan/x",
                                  "/v1/needs/x", "/v1/pages/no-such-page", "/v1/forms/no-such-form"])
def test_unknown_addresses_are_404(svc, sample, path):
    status, doc = svc.handle("GET", path, hdr(sample))
    assert status == 404 and doc["status"] == "error"


@pytest.mark.parametrize("method,path", [("POST", "/v1/plan"), ("POST", "/v1/apply"), ("PUT", "/v1/settings"),
                                         ("POST", "/v1/needs/x/answer")])
def test_a_body_that_is_not_a_json_object_is_400(svc, sample, method, path):
    h = hdr(sample, ADMIN)
    for data, words in [(b"{not json", "not JSON"), (b"\xff\xfe", "not JSON"), (b"[1, 2]", "JSON object"),
                        (b'"text"', "JSON object")]:
        status, doc = svc.handle(method, path, h, data)
        assert status == 400 and words in doc["message"], (path, data)


def test_refusals_are_422_with_their_problems(svc, sample):
    h = hdr(sample, ADMIN)
    status, doc = svc.handle("POST", "/v1/plan", h, body({"type": "s3_bucket", "action": "create", "fields": {}}))
    assert status == 422 and doc["status"] == "refused" and doc["problems"]
    status, doc = svc.handle("POST", "/v1/apply", h, body({"plan": {"not": "a plan"}}))
    assert status == 422 and doc["status"] == "refused"
    status, doc = svc.handle("POST", "/v1/needs/no-such-need/answer", h, body({"answer": "later"}))
    assert status in (404, 422)


def test_settings_change_needs_a_change_role(svc, sample):
    current = svc.handle("GET", "/v1/settings", hdr(sample))[1]
    status, doc = svc.handle("PUT", "/v1/settings", hdr(sample, ("editor",)), body({"section": "general", "values": {}}))
    assert status == 403 and doc["status"] == "error"
    assert svc.handle("GET", "/v1/settings", hdr(sample))[1] == current


def test_apply_needs_a_change_role(svc, sample):
    status, doc = svc.handle("POST", "/v1/apply", hdr(sample, ("viewer",)), body({"plan": {}}))
    assert status == 403 and doc["status"] == "error"


class Boom(Exception):
    pass


def aws_error(code):
    return ClientError({"Error": {"Code": code, "Message": "made up " + SECRET}}, "ListBuckets")


@pytest.mark.parametrize("error,status,kind", [
    (Boom("details " + SECRET), 500, None),
    (NoCredentialsError(), 500, "aws-sign-in"),
    (aws_error("ExpiredToken"), 500, "aws-sign-in"),
    (aws_error("AccessDenied"), 503, "aws-trouble"),
    (aws_error("Throttling"), 503, "aws-trouble"),
])
def test_failures_say_what_kind_and_never_the_details(svc, sample, tool, monkeypatch, error, status, kind):
    def fail(*a, **k):
        raise error
    monkeypatch.setattr(tool, "status", fail)
    monkeypatch.setattr(tool, "page", fail)
    monkeypatch.setattr(tool, "settings_doc", fail)
    for path in ("/v1/status", "/v1/pages/overview", "/v1/settings"):
        got, doc = svc.handle("GET", path, hdr(sample))
        assert got == status and doc["status"] == "error", path
        assert doc.get("error") == kind
        text = json.dumps(doc)
        assert SECRET not in text and "details" not in text and "made up" not in text
        if kind is None:
            assert doc["message"] == "the tool failed (Boom)"


# ------------------------------------------------------------------ the real HTTP server

def serving(service, host="127.0.0.1"):
    server = serve.make_server(service, host, 0)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def call(base, method, path, headers=None, data=None):
    req = urllib.request.Request(base + path, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, dict(r.headers), json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), json.load(e)


def test_over_http_the_token_errors_and_headers_hold(svc, sample, capsys):
    server, base = serving(svc)
    try:
        status, headers, doc = call(base, "GET", "/v1/plugin.json")
        assert status == 200 and doc["id"] == sample.settings.plugin_id
        assert headers["Content-Type"] == "application/json" and headers["Cache-Control"] == "no-store"
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert call(base, "GET", "/v1/status")[0] == 401
        assert call(base, "GET", "/v1/status", hdr(sample, secret=OTHER_SECRET))[0] == 401
        status, _, st = call(base, "GET", "/v1/status", hdr(sample))
        assert status == 200 and "tone" in st
        assert call(base, "DELETE", "/v1/plan", hdr(sample))[0] == 405
        assert call(base, "GET", "/nothing")[0] == 404
        status, _, doc = call(base, "POST", "/v1/plan", hdr(sample), b"{oops")
        assert status == 400 and "not JSON" in doc["message"]
        status, _, doc = call(base, "POST", "/v1/plan", {**hdr(sample), "Content-Length": str(serve.MAX_BODY + 1)},
                              b"")
        assert status == 413 and "too large" in doc["message"]
        status, _, doc = call(base, "PUT", "/v1/settings", hdr(sample, ("editor",)), b"{}")
        assert status == 403
    finally:
        server.shutdown()
        server.server_close()
    logged = capsys.readouterr().out
    assert "GET /v1/status 401" in logged and SECRET not in logged and serve.PERSON_HEADER not in logged


def test_open_mode_listens_on_this_machine_only(tool, sample):
    open_svc = S3Service(tool, open=True, tool_id=sample.settings.plugin_id, openapi_doc=openapi_doc())
    with pytest.raises(ValueError, match="this machine only"):
        serve.make_server(open_svc, "0.0.0.0", 0)
    server, base = serving(open_svc)
    try:
        status, _, st = call(base, "GET", "/v1/status")      # no header needed
        assert status == 200 and "tone" in st
    finally:
        server.shutdown()
        server.server_close()


# ------------------------------------------------------------------ tw-s3 serve on the command line

def run_cli(args):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(args, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def settings_toml(tmp_path, token):
    path = tmp_path / "settings.toml"
    path.write_text(f'token_file = "{token}"\nstate_dir = "{tmp_path / "state"}"\nregions = ["us-east-1"]\n')
    return str(path)


@pytest.fixture
def no_aws(monkeypatch):
    import boto3

    def no_session(*a, **k):
        raise AssertionError("the test made a boto3 session")
    monkeypatch.setattr(boto3, "Session", no_session)
    monkeypatch.setattr(boto3, "client", no_session)


def test_serve_refuses_a_token_file_others_can_read_or_too_short(tmp_path, no_aws):
    token = tmp_path / "console.token"
    token.write_text(SECRET + "\n")
    os.chmod(token, 0o644)
    code, _, err = run_cli(["serve", "--sample", "--settings", settings_toml(tmp_path, token)])
    assert code == 1 and "chmod 600" in err and "--open" in err and SECRET not in err
    os.chmod(token, 0o600)
    token.write_text("short\n")
    code, _, err = run_cli(["serve", "--sample", "--settings", settings_toml(tmp_path, token)])
    assert code == 1 and "too short" in err and "short\n" not in err


def test_serve_with_the_token_answers_the_console_over_http(tmp_path, monkeypatch, no_aws):
    token = serve.make_token_file(tmp_path / "console.token")
    secret = serve.read_token(token)
    seen, stopped = {}, []
    real_keep = BucketsTool.keep_stats_fresh

    def keep(self, stop, every_seconds=600.0, at_once=False):
        stopped.append(stop)
        return real_keep(self, stop, every_seconds, at_once)

    def fake_run(server):
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            seen["manifest"] = call(base, "GET", "/v1/plugin.json")
            seen["none"] = call(base, "GET", "/v1/pages/buckets")
            h = console_header(secret, "sam-rivera", ("admin",), "s3-sample")
            seen["buckets"] = call(base, "GET", "/v1/pages/buckets", h)
            seen["other"] = call(base, "GET", "/v1/status", console_header(secret, "sam-rivera", ("admin",), "buckets"))
        finally:
            server.shutdown()
            server.server_close()

    monkeypatch.setattr(BucketsTool, "keep_stats_fresh", keep)
    monkeypatch.setattr(cli, "run_server", fake_run)
    code, out, _ = run_cli(["serve", "--sample", "--port", "0", "--settings", settings_toml(tmp_path, token)])
    assert code == 0 and "console token required" in out and "sample data (plug-in id s3-sample)" in out
    assert secret not in out
    assert seen["manifest"][0] == 200 and seen["manifest"][2]["id"] == "s3-sample"
    assert seen["none"][0] == 401
    assert seen["buckets"][0] == 200 and seen["buckets"][2].get("example") is True
    assert seen["other"][0] == 401 and "another tool" in seen["other"][2]["message"]
    assert stopped and stopped[0].is_set()   # the storage-numbers timer stops with the server


def test_serve_says_so_when_the_port_is_taken(tmp_path, no_aws):
    import socket
    token = serve.make_token_file(tmp_path / "console.token")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        port = s.getsockname()[1]
        code, _, err = run_cli(["serve", "--sample", "--port", str(port), "--settings", settings_toml(tmp_path, token)])
    assert code == 1 and err


def test_run_server_closes_the_socket_when_stopped():
    class Server:
        closed = False

        def serve_forever(self):
            raise KeyboardInterrupt

        def server_close(self):
            self.closed = True
    s = Server()
    cli.run_server(s)
    assert s.closed


# ------------------------------------------------------------------ the container's serve

@pytest.fixture
def clean_env(monkeypatch):
    for k in list(os.environ):
        if k.startswith(("TW_S3_", "AWS_")):
            monkeypatch.delenv(k)
    yield
    for k in list(os.environ):
        if k.startswith(("TW_S3_", "AWS_")):
            os.environ.pop(k)


def set_up(data):
    image.write_private(data / "aws" / "credentials", "[default]\naws_access_key_id = TESTKEYID0000000001\n"
                                                      "aws_secret_access_key = made-up\n")
    image.write_private(data / "settings.toml", 'regions = ["us-east-1"]\n')


def test_container_serve_runs_tw_s3_serve_with_the_container_settings(tmp_path, monkeypatch, clean_env):
    seen = {}

    def fake_main(argv):
        seen["argv"] = argv
        seen["env"] = {k: os.environ[k] for k in image.container_env(tmp_path)}
        return 0
    monkeypatch.setattr(cli, "main", fake_main)
    (tmp_path / "settings.toml").unlink(missing_ok=True)
    image.write_private(tmp_path / "aws" / "credentials", "[default]\n")
    assert image.main(["serve"], data=tmp_path) == 1          # credentials but no settings yet
    set_up(tmp_path)
    assert image.main(["serve"], data=tmp_path) == 0
    assert seen["argv"] == ["serve", "--settings", str(tmp_path / "settings.toml")]
    assert seen["env"]["TW_S3_TOKEN_FILE"] == image.TOKEN_FILE and seen["env"]["TW_S3_SERVE_PORT"] == "8080"
    assert seen["env"]["AWS_EC2_METADATA_DISABLED"] == "true"


def test_container_serve_end_to_end_needs_the_console_token(tmp_path, monkeypatch, clean_env, no_aws):
    """The image's serve with the token where the container keeps it (moved into tmp_path), in sample mode."""
    set_up(tmp_path)
    (tmp_path / "settings.toml").write_text('regions = ["us-east-1"]\nsample = true\n')
    token = serve.make_token_file(tmp_path / "run" / "console.token")
    secret = serve.read_token(token)
    real_env = image.container_env

    def env(data):
        return {**real_env(data), "TW_S3_TOKEN_FILE": str(token), "TW_S3_SERVE_HOST": "127.0.0.1"}
    monkeypatch.setattr(image, "container_env", env)
    real_make = web.make_server
    ports = []

    def any_free_port(service, host, port):
        ports.append(port)
        return real_make(service, host, 0)       # the container's 8080, on a free port here
    monkeypatch.setattr("tidewater_s3.web.make_server", any_free_port)
    seen = {}

    def fake_run(server):
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            seen["health"] = call(base, "GET", "/v1/health")
            seen["anon"] = call(base, "GET", "/v1/status")
            # the container's id is always s3 (container_env wins over the settings file, also in sample mode)
            seen["ok"] = call(base, "GET", "/v1/status", console_header(secret, "sam-rivera", ("admin",), "s3"))
        finally:
            server.shutdown()
            server.server_close()
    monkeypatch.setattr(cli, "run_server", fake_run)
    assert image.main(["serve"], data=tmp_path) == 0
    assert seen["health"][0] == 200 and seen["anon"][0] == 401 and seen["ok"][0] == 200
    assert ports == [image.PORT]
    token.unlink()
    assert image.main(["serve"], data=tmp_path) == 1          # no token: refused, nothing served


def test_main_with_no_argv_reads_sys_argv_and_drops_to_the_data_owner(tmp_path, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(image, "drop_to_data_owner", lambda data: calls.append(data))
    monkeypatch.setattr(sys, "argv", ["tw-s3-image", "serve"])
    monkeypatch.setenv("TW_S3_DATA", str(tmp_path))
    assert image.main() == 1 and calls == [tmp_path]
    assert "not set up yet" in capsys.readouterr().err


def test_drop_to_data_owner(tmp_path, monkeypatch):
    moves = []
    monkeypatch.setattr(os, "setgroups", lambda g: moves.append(("groups", g)), raising=False)
    monkeypatch.setattr(os, "setgid", lambda g: moves.append(("gid", g)))
    monkeypatch.setattr(os, "setuid", lambda u: moves.append(("uid", u)))
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    image.drop_to_data_owner(tmp_path)                       # not root: nothing to do
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    image.drop_to_data_owner(tmp_path / "missing")           # no data folder: nothing to do
    assert moves == []

    import stat as stat_mod

    class St:
        st_uid, st_gid, st_mode = 0, 0, stat_mod.S_IFDIR | 0o700
    real_stat = Path.stat
    monkeypatch.setattr(Path, "stat", lambda self, **k: St() if self == tmp_path else real_stat(self, **k))
    image.drop_to_data_owner(tmp_path)                       # owned by root: stay
    assert moves == []
    St.st_uid, St.st_gid = 1234, 2345
    monkeypatch.setenv("HOME", "/root")
    image.drop_to_data_owner(tmp_path)
    assert moves == [("groups", []), ("gid", 2345), ("uid", 1234)] and os.environ["HOME"] == str(tmp_path)


# ------------------------------------------------------------------ the container's setup: errors in plain words

from tidewater_s3.setup import SetupCall, SetupPlan, SetupResult  # noqa: E402
from test_image import ACCOUNT, CLOUD, ROLE, USER, Fake, all_there, nothing_there, user  # noqa: E402


def run_image(args, doc, data, aws, check=lambda *a: "", raw=None):
    out = io.StringIO()
    code = image.main(args, stdin=io.StringIO(raw if raw is not None else json.dumps(doc)), stdout=out, data=data,
                      access_for=lambda cloud: aws, check_key=check)
    return code, json.loads(out.getvalue())


PLAN_IN = {"contract": "v1", "step": "plan", "cloud": CLOUD}


def test_setup_input_must_be_one_v1_object_with_a_commercial_region(tmp_path, clean_env):
    aws = Fake()
    for raw, words in [("{not json", "one JSON object"), ("", "install contract v1"), ("[1]", "install contract v1")]:
        code, a = run_image(["setup", "plan"], None, tmp_path, aws, raw=raw)
        assert code == 1 and words in a["message"]
    code, a = run_image(["setup", "apply"], PLAN_IN, tmp_path, aws)       # the plan step's input to apply
    assert code == 1 and "apply step" in a["message"]
    code, a = run_image(["setup", "plan"], {**PLAN_IN, "cloud": {**CLOUD, "region": "us-gov-west-1x"}}, tmp_path, aws)
    assert code == 1 and "commercial AWS region" in a["message"]
    code, a = run_image(["setup", "plan"], {**PLAN_IN, "cloud": {**CLOUD, "session_token": ""}}, tmp_path, aws)
    assert code == 1 and "sign-in first" in a["message"]


def test_the_admin_sign_in_is_used_only_for_the_run(monkeypatch):
    import boto3
    made = []
    monkeypatch.setattr(boto3, "Session", lambda **k: made.append(k) or "session")
    access = image.access_from(CLOUD)
    assert made == []                         # nothing made until a call is needed
    assert access._factory() == "session"
    assert made == [{"aws_access_key_id": "made-up", "aws_secret_access_key": "made-up",
                     "aws_session_token": "made-up", "region_name": "us-east-1"}]
    assert not any(k.startswith("AWS_") and v == "made-up" for k, v in os.environ.items())


def test_a_refused_sign_in_says_so_without_details(tmp_path, clean_env):
    class NoSignIn:
        def account_id(self):
            raise aws_error("InvalidClientTokenId")
    code, a = run_image(["setup", "plan"], PLAN_IN, tmp_path, NoSignIn())
    assert code == 1 and a["message"].startswith("AWS could not confirm the sign-in.")
    assert "Sign in again" in a["message"]
    assert SECRET not in json.dumps(a)


def test_unreadable_runner_user_or_policy_stops_the_plan(tmp_path, clean_env):
    aws = Fake()
    iam = aws.stubber("iam")
    iam.add_client_error("get_role", service_error_code="NoSuchEntity", http_status_code=404)
    iam.add_client_error("get_user", service_error_code="AccessDenied", http_status_code=403)
    code, a = run_image(["setup", "plan"], PLAN_IN, tmp_path, aws)
    assert code == 1 and "AccessDenied" not in a["message"] and "manage IAM" in a["message"]

    aws = Fake()
    iam = aws.stubber("iam")
    iam.add_client_error("get_role", service_error_code="NoSuchEntity", http_status_code=404)
    iam.add_response("get_user", {"User": user()}, {"UserName": USER})
    iam.add_client_error("get_user_policy", service_error_code="AccessDenied", http_status_code=403)
    code, a = run_image(["setup", "plan"], PLAN_IN, tmp_path, aws)
    assert code == 1 and "AccessDenied" not in a["message"] and "manage IAM" in a["message"]


def test_a_runner_with_no_policy_gets_it_and_a_url_encoded_policy_is_read(tmp_path, clean_env):
    from urllib.parse import quote
    aws = Fake()
    iam = aws.stubber("iam")
    iam.add_client_error("get_role", service_error_code="NoSuchEntity", http_status_code=404)
    iam.add_response("get_user", {"User": user()}, {"UserName": USER})
    iam.add_client_error("get_user_policy", service_error_code="NoSuchEntity", http_status_code=404)
    iam.add_response("list_access_keys", {"AccessKeyMetadata": []}, {"UserName": USER})
    code, a = run_image(["setup", "plan"], PLAN_IN, tmp_path, aws)
    ops = [c["operation"] for c in a["plan"]["calls"]]
    assert code == 0 and "PutUserPolicy" in ops and "CreateUser" not in ops and "CreateAccessKey" in ops
    assert image._doc(quote(json.dumps(image.runner_policy(ROLE)))) == image.runner_policy(ROLE)


def test_saved_key_id_needs_the_key_line(tmp_path):
    assert image.saved_key_id(tmp_path) == ""
    image.write_private(tmp_path / "aws" / "credentials", "[default]\nregion = us-east-1\n")
    assert image.saved_key_id(tmp_path) == ""


def fixed_plan(calls=(), refused=()):
    return SetupPlan(ACCOUNT, list(calls), refused=list(refused), settings_lines={"role_arn": ROLE})


class Access:
    """Stands in for the admin's sign-in: the account, and an IAM client for the runner's key."""

    def __init__(self, key_error=None):
        self.key_error = key_error

    def account_id(self):
        return ACCOUNT

    def client(self, service, region):
        test = self

        class Iam:
            def create_access_key(self, UserName):
                if test.key_error:
                    raise test.key_error
                return {"AccessKey": {"AccessKeyId": "TESTKEYID0000000009", "SecretAccessKey": "made-up-" + SECRET}}
        return Iam()


def apply_doc(plan):
    return {"contract": "v1", "step": "apply", "cloud": CLOUD, "plan": image.plan_doc(plan, "us-east-1")}


def test_apply_stops_on_a_failed_step_a_failed_key_and_a_key_that_does_not_switch(tmp_path, monkeypatch, clean_env):
    key = SetupCall("CreateAccessKey", {"UserName": USER}, "make one access key", "iam")
    role = SetupCall("CreateRole", {"RoleName": "tidewater-buckets"}, "make the narrow role", "iam")
    plan = fixed_plan([role, key])
    monkeypatch.setattr(image, "plan_install", lambda *a: plan)

    monkeypatch.setattr(image, "apply_setup", lambda *a: SetupResult("failed", message="Stopped at making the role (X)."))
    code, a = run_image(["setup", "apply"], apply_doc(plan), tmp_path, Access())
    assert code == 1 and a["message"] == "Stopped at making the role (X)."
    assert not (tmp_path / "aws").exists()

    monkeypatch.setattr(image, "apply_setup", lambda *a: SetupResult("done"))
    code, a = run_image(["setup", "apply"], apply_doc(plan), tmp_path, Access(aws_error("LimitExceeded")))
    assert code == 1 and "Stopped at making the runner's access key. " in a["message"] and "again" in a["message"]
    assert not (tmp_path / "aws" / "credentials").exists()

    code, a = run_image(["setup", "apply"], apply_doc(plan), tmp_path, Access(), check=lambda *a: "could not switch yet")
    assert code == 0 and a == {"status": "differs", "read_back": "could not switch yet"}
    assert SECRET in (tmp_path / "aws" / "credentials").read_text() and SECRET not in json.dumps(a)


def test_setup_failures_inside_the_plan_and_settings_are_plain(tmp_path, monkeypatch, clean_env):
    def refused(*a):
        raise image.SetupFailed("made-up refusal")
    monkeypatch.setattr(image, "plan_install", refused)
    code, a = run_image(["setup", "plan"], PLAN_IN, tmp_path, Access())
    assert code == 1 and a["message"] == "made-up refusal"

    def bug(*a):
        raise KeyError("secret-looking " + SECRET)
    monkeypatch.setattr(image, "plan_install", bug)
    code, a = run_image(["setup", "plan"], PLAN_IN, tmp_path, Access())
    assert code == 1 and "could not read what is in the account" in a["message"] and SECRET not in json.dumps(a)

    monkeypatch.setattr(image, "setup_plan", bug)
    code, a = run_image(["setup", "plan"], PLAN_IN, tmp_path, Access())
    assert code == 1 and a["message"] == "setup failed (KeyError)"

    monkeypatch.undo()
    (tmp_path / "settings.toml").write_text('menu_label = ""\n')
    code, a = run_image(["setup", "plan"], PLAN_IN, tmp_path, Access())
    assert code == 1 and a["message"].startswith("the settings file in the data folder:")


class Sts:
    def __init__(self, answers):
        self.answers = list(answers)
        self.asked = []

    def assume_role(self, **k):
        self.asked.append(k)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return {}


def test_check_runner_reads_the_saved_key_and_waits_for_it_to_work(tmp_path, monkeypatch):
    import boto3
    creds = tmp_path / "credentials"
    assert image.check_runner(str(creds), ROLE, "us-east-1", ACCOUNT) == "the runner's key is not in the data folder"
    image.write_private(creds, "[default]\naws_access_key_id = TESTKEYID0000000001\naws_secret_access_key = made-up\n")
    sts = Sts([aws_error("AccessDenied"), {}])
    sessions = []

    class Session:
        def __init__(self, **k):
            sessions.append(k)

        def client(self, service):
            assert service == "sts"
            return sts
    monkeypatch.setattr(boto3, "Session", Session)
    sleeps = []
    monkeypatch.setattr(image.time, "sleep", lambda s: sleeps.append(s))
    assert image.check_runner(str(creds), ROLE, "us-east-1", ACCOUNT) == ""
    assert sleeps == [5] and [a["RoleArn"] for a in sts.asked] == [ROLE, ROLE]
    assert sessions[0]["aws_access_key_id"] == "TESTKEYID0000000001" and sessions[0]["region_name"] == "us-east-1"

    sts.answers = [aws_error("AccessDenied")]
    msg = image.check_runner(str(creds), ROLE, "us-east-1", ACCOUNT, wait=-1)
    assert msg == f"the runner's key could not switch to the role yet; serve tries again on each call. {NO_PERMISSION}"


# ------------------------------------------------------------------ storage numbers behind the pages

def kept_stats(sample, at, per_bucket=None, metrics_on=None):
    (sample.state.folder / "stats.json").write_text(json.dumps({"at": at, "stats": {
        "per_bucket": per_bucket or {}, "metrics_on": metrics_on or []}}))


def test_a_kept_reading_with_a_broken_time_is_read_again(tool, sample, monkeypatch):
    calls = []
    monkeypatch.setattr(tool, "_refresh_later", lambda b, m: calls.append(b))
    kept_stats(sample, "not a time")
    assert tool._stats() == {"per_bucket": {}, "metrics_on": []} and calls
    assert tool._caught_up({}) is False and tool._caught_up({"at": "nope", "stats": {}}) is False


def test_the_timer_keeps_looking_after_a_failed_look(tool, monkeypatch):
    looks = []

    def fail():
        looks.append(1)
        raise RuntimeError("no AWS just now")
    monkeypatch.setattr(tool, "_stats", fail)
    stop = threading.Event()
    t = tool.keep_stats_fresh(stop, every_seconds=0.001)
    deadline = time.monotonic() + 5
    while len(looks) < 3 and time.monotonic() < deadline:
        time.sleep(0.01)
    stop.set()
    t.join(5)
    assert len(looks) >= 3 and not t.is_alive()


def test_only_one_background_reading_at_a_time(tool, monkeypatch):
    class Busy:
        def is_alive(self):
            return True
    tool._refreshing = Busy()
    monkeypatch.setattr(web.threading, "Thread", lambda *a, **k: pytest.fail("a second reading started"))
    tool._refresh_later([{"bucket": "b", "region": "us-east-1"}], [])


def test_the_first_reading_reaches_back_and_a_partial_one_is_noted(tool, sample, monkeypatch):
    buckets = [{"bucket": "made-up-bucket", "region": "us-east-1"}, {"bucket": "made-up-two", "region": "eu-west-1"}]
    asked = []

    def collect(client_for, bs, now, metrics_on=(), days=None, **k):
        asked.append(days)
        return {"per_bucket": {"made-up-bucket": {"region": "us-east-1"}},
                "daily": {"made-up-bucket": {"2026-12-14": [1.0, 1, 0.1]}}, "classes": {},
                "errors": [] if days else [{"region": "eu-west-1", "error": "AccessDenied"}]}
    monkeypatch.setattr(web.ST, "collect", collect)
    merged = []
    monkeypatch.setattr(web.HISTORY.History, "needs_backfill", lambda self: True)
    monkeypatch.setattr(web.HISTORY.History, "merge", lambda self, d, r=None, **k: merged.append(d) or {})
    monkeypatch.setattr(tool, "_read_lens", lambda: None)
    fresh = tool._refresh_stats(buckets, [])
    assert fresh["errors"] and asked == [None, web.HISTORY.BACKFILL_DAYS] and len(merged) == 2
    assert sample.state.stats_problem() == "AccessDenied"



def test_a_reading_that_fails_outright_keeps_the_last_numbers(tool, monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("no AWS just now")
    monkeypatch.setattr(web.ST, "collect", broken)
    assert tool._refresh_stats([{"bucket": "made-up-bucket", "region": "us-east-1"}], []) is None


def test_the_overview_catches_the_history_up_with_newer_numbers(tool, sample):
    person = serve.Person("sam-rivera", "Sam")
    before = tool.page("overview", {}, person)
    (sample.state.folder / "history.json").unlink()       # history behind the kept numbers
    after = tool.page("overview", {}, person)
    assert after["kind"] == before["kind"]
    assert json.loads((sample.state.folder / "history.json").read_text())   # merged again from the numbers


def test_size_limits_all_within_says_how_many_are_near(tool, monkeypatch):
    near = {"bucket": "made-up-bucket", "size_gb": 9.0, "limit_gb": 10, "percent": 90.0, "state": "near",
            "source": "settings"}
    ok = {**near, "bucket": "made-up-two", "size_gb": 1.0, "percent": 10.0, "state": "ok"}
    monkeypatch.setattr(web.LIMITS, "sizes", lambda *a: [near, ok])
    page = tool.page("overview", {}, serve.Person("sam-rivera", "Sam"))
    text = json.dumps(page)
    assert "All 2 within their limit; 1 near it" in text


def test_access_card_in_a_member_account_keeps_the_account_on_every_button(tool, sample):
    person = serve.Person("sam-rivera", "Sam")
    for name in sorted(sample.aws.world.buckets):
        try:
            page = tool._who(name, "analytics", person)
        except Exception:
            continue
        plans = [a for a in page.get("actions", []) if "plan" in a]
        if plans:
            break
    else:
        pytest.fail("no sample bucket with a grant")
    assert all(a["plan"]["account"] == "analytics" for a in plans)
    assert all(a["form"].endswith("&account=analytics") for a in page["actions"] if "form" in a)
    assert page["facts"][0]["label"] == "Account"
