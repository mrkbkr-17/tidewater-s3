"""End to end, offline: build the wheel, install it in a fresh environment, serve it in sample mode and call
every /v1/ route over HTTP. No AWS: the server runs with no credentials, no AWS config and a proxy that leads
nowhere, so any call that tried to leave this machine would fail. Skipped where uv is missing."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import venv
from pathlib import Path
from urllib.parse import quote
from urllib.request import ProxyHandler, Request, build_opener

import boto3
import pytest
import tidewater_toolkit
from tidewater_toolkit.serve import check_manifest

ROOT = Path(__file__).resolve().parent.parent
UV = shutil.which("uv")
pytestmark = pytest.mark.skipif(UV is None, reason="uv is needed to build the wheel")
OPEN = build_opener(ProxyHandler({}))   # straight to 127.0.0.1, whatever proxy is set


def _wheel(tmp: Path) -> Path:
    out = tmp / "dist"
    command = [UV, "build", "--wheel", "--out-dir", str(out), str(ROOT)]
    # From uv's cache when it holds the build backend; a fresh CI runner may fetch it once (never AWS).
    if subprocess.run([*command, "--offline"], capture_output=True, timeout=300).returncode != 0:
        subprocess.run(command, check=True, capture_output=True, timeout=300)
    (wheel,) = out.glob("tidewater_s3-*.whl")
    return wheel


def _exe(env: Path, name: str) -> Path:
    return env / "Scripts" / (name + ".exe") if os.name == "nt" else env / "bin" / name


def _environment(tmp: Path, wheel: Path, kit: Path | None = None) -> Path:
    """A new virtual environment with only the wheel installed; its dependencies (boto3, the kit) are read
    from this test's own environment through a .pth file, so nothing is downloaded. kit: a folder that holds
    another copy of the kit to use instead (tests/test_deb_leaves_out.py); it is listed first, so it is found before
    this environment's own copy wherever the two folders are (their names in order put the wrong one first under /tmp)."""
    env = tmp / "venv"
    venv.EnvBuilder(with_pip=False).create(env)
    py = _exe(env, "python")
    site = Path(subprocess.run([py, "-c", "import sysconfig; print(sysconfig.get_paths()['purelib'])"],
                               check=True, capture_output=True, text=True).stdout.strip())
    deps = dict.fromkeys([str(kit or Path(tidewater_toolkit.__file__).parent.parent), str(Path(boto3.__file__).parent.parent)])
    (site / "zz-test-deps.pth").write_text("\n".join(deps) + "\n")
    subprocess.run([UV, "pip", "install", "--python", str(py), "--no-deps", "--offline", str(wheel)], check=True,
                   capture_output=True, timeout=300)
    return env


def test_wheel_serves_sample_mode_and_answers_every_route(tmp_path):
    serve_and_call_every_route(_environment(tmp_path, _wheel(tmp_path)), tmp_path)


def serve_and_call_every_route(env: Path, tmp_path: Path) -> None:
    where = subprocess.run([_exe(env, "python"), "-c", "import tidewater_s3; print(tidewater_s3.__file__)"],
                           check=True, capture_output=True, text=True, cwd=tmp_path).stdout
    assert where.startswith(str(env)), where       # the installed wheel, not the working copy

    home = tmp_path / "home"
    home.mkdir()
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("AWS_", "TW_S3_", "BUCKETS_"))}
    clean.update(HOME=str(home), USERPROFILE=str(home), AWS_CONFIG_FILE=str(home / "none"), AWS_SHARED_CREDENTIALS_FILE=str(home / "none"),
                 AWS_EC2_METADATA_DISABLED="true", HTTPS_PROXY="http://127.0.0.1:9", HTTP_PROXY="http://127.0.0.1:9",
                 NO_PROXY="")
    server = subprocess.Popen([_exe(env, "tw-s3"), "serve", "--sample", "--open", "--port", "0"], cwd=tmp_path,
                              env=clean, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        line = server.stdout.readline()
        assert "sample data (plug-in id s3-sample), no AWS" in line, line
        base = line.split(" at ", 1)[1].split("/v1/", 1)[0]

        def call(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
            data = json.dumps(body).encode() if body is not None else None
            req = Request(base + path, data=data, method=method, headers={"Content-Type": "application/json"})
            try:
                with OPEN.open(req, timeout=30) as r:
                    return r.status, json.loads(r.read())
            except Exception as e:   # urllib raises on 4xx and 5xx
                if hasattr(e, "code"):
                    return e.code, json.loads(e.read())
                raise

        def get(path: str) -> dict:
            status, doc = call("GET", path)
            assert status == 200, (path, doc)
            return doc

        assert get("/v1/health") == {"status": "up", "contract": "v1"}
        manifest = get("/v1/plugin.json")
        assert check_manifest(manifest) == [] and manifest["id"] == "s3-sample"
        assert "/v1/plan" in get("/v1/openapi.json")["paths"]
        assert get("/v1/status")["tone"] == "attention"
        assert get("/v1/agents")["agents"]
        needs = get("/v1/needs?user=sample")["items"]
        assert len(needs) == 3        # a threat a malware scan found is one of them

        overview = None
        for tab in manifest["tabs"]:
            page = get(tab["page"]["source"])
            assert page["kind"] == tab["page"]["kind"]
            if page["kind"] == "summary":
                overview = page
            for row in page.get("rows", []):
                if row.get("open"):
                    assert get(row["open"])["kind"] == "detail"
        assert overview and overview["example"] is True and overview["asks"]["count"] == 3
        assert overview["cards"][0]["series"] and overview["board"]

        for rt in manifest["request_types"]:
            assert get(rt["form"])["kind"] == "form"
        name = next(r["key"] for r in get("/v1/pages/buckets")["rows"] if r["key"].startswith("crm-prod-use1-"))
        for form in ("change", "notify", "grant", "backup", "cors", "replicate", "tiering", "inventory", "limit"):
            assert get(f"/v1/forms/s3_bucket_{form}?bucket={name}")["kind"] == "form"

        status, planned = call("POST", "/v1/plan", {"type": "s3_bucket", "action": "create", "fields": {
            "owner": "ops", "purpose": "runbooks", "environment": "dev", "sensitivity": "internal",
            "retention": "short"}})
        assert status == 200, planned
        status, done = call("POST", "/v1/apply", {"plan": planned["plan"]})
        assert status == 200 and done["status"] == "done", done
        assert any(r["key"].startswith("ops-dev-use1-") for r in get("/v1/pages/buckets")["rows"])

        status, answered = call("POST", f"/v1/needs/{quote(needs[0]['id'])}/answer",
                                {"snooze_until": "2099-01-01T00:00:00Z"})
        assert status == 200 and answered["status"] == "snoozed"
        assert len(get("/v1/needs")["items"]) == 2
        assert call("GET", "/v1/pages/nothing-here")[0] == 404
    finally:
        server.terminate()
        server.wait(timeout=10)
