"""Sample data and the sample server, with a temp home.

The made-up account seeded at awkward hours (before the 02:30 check, before the 06:10 storage reading, New Year,
a leap day) still starts clean and every page answers; every bucket in it and its member accounts is a made-up one
with a name S3 would take; two samples never share a thing; and tw-s3 serve --sample run for real over HTTP from a
temp home with real-looking settings answers every page, never writes to that home or the real state folder, and
removes its own temporary folder when it stops. Offline: boto3 and any network but this machine's loopback refused.
"""

from __future__ import annotations

import io
import json
import re
import socket
import tempfile
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from tidewater_s3 import cli
from tidewater_s3.sample import ACCOUNT, MEMBERS, Sample, sample_settings
from tidewater_s3.settings import Settings, load_settings
from tidewater_s3.web import BucketsTool, S3Service, openapi_doc

MADE_UP_ACCOUNTS = {ACCOUNT, *MEMBERS.values()}
START = ["/v1/plugin.json", "/v1/health", "/v1/status", "/v1/needs", "/v1/agents", "/v1/settings", "/v1/openapi.json"]
LINK = re.compile(r"^/v1/(pages|forms)/")
# What S3 takes as a bucket name (general purpose buckets).
S3_NAME = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
# Real-looking values a real install's settings might hold (all made up here); none may reach the sample.
REAL_ACCOUNT = "2109876" + "54321"     # made up; built from parts so the scrub check does not take it for a real one
REAL = {
    "role_arn": f"arn:aws:iam::{REAL_ACCOUNT}:role/real-looking-reader",
    "kms": f"arn:aws:kms:us-east-1:{REAL_ACCOUNT}:key/0f0f0f0f-real-look",
    "log": f"real-looking-access-logs-{REAL_ACCOUNT}",
}


@pytest.fixture
def no_aws(monkeypatch):
    """boto3 refused; a network connection anywhere but this machine's loopback fails the test."""
    import boto3

    def refused(*a, **k):
        raise AssertionError("sample mode reached for AWS")
    monkeypatch.setattr(boto3, "Session", refused)
    monkeypatch.setattr(boto3, "client", refused)
    real_connect = socket.socket.connect

    def connect(self, address):
        host = address[0] if isinstance(address, tuple) else address
        if host not in ("127.0.0.1", "localhost", "::1"):
            raise AssertionError(f"sample mode reached for the network: {host}")
        return real_connect(self, address)
    monkeypatch.setattr(socket.socket, "connect", connect)


def links(doc, found: list) -> None:
    if isinstance(doc, dict):
        for v in doc.values():
            links(v, found)
    elif isinstance(doc, list):
        for v in doc:
            links(v, found)
    elif isinstance(doc, str) and LINK.match(doc):
        found.append(doc)


def crawl(get) -> dict[str, tuple[int, object]]:
    """Every page and form reachable from the manifest: {path: (status, doc)}."""
    seen: dict[str, tuple[int, object]] = {}
    queue = list(START)
    while queue:
        path = queue.pop(0)
        if path in seen:
            continue
        seen[path] = get(path)
        found: list[str] = []
        links(seen[path][1], found)
        queue += [p for p in found if p not in seen]
    return seen


def in_memory(sm: Sample, now: datetime):
    tool = BucketsTool(sm.settings, sm.aws, sm.state, clock=lambda: now.timestamp())
    svc = S3Service(tool, open=True, tool_id=sm.settings.plugin_id, openapi_doc=openapi_doc())

    def get(path: str):
        return svc.handle("GET", path, {}, b"")
    return get


def at(iso: str) -> datetime:
    return datetime.fromisoformat(iso.replace("Z", "+00:00"))


# ------------------------------------------------------------------ seeded at awkward hours

AWKWARD = [
    datetime(2026, 12, 16, 1, 0, tzinfo=timezone.utc),      # before the night's 02:30 check: yesterday's
    datetime(2026, 12, 16, 2, 29, tzinfo=timezone.utc),     # a minute before it
    datetime(2026, 12, 16, 2, 30, tzinfo=timezone.utc),     # the very minute of it
    datetime(2026, 12, 16, 5, 0, tzinfo=timezone.utc),      # before the 06:10 storage reading
    datetime(2027, 1, 1, 0, 5, tzinfo=timezone.utc),        # New Year: the check and a month of numbers are last year's
    datetime(2028, 2, 29, 23, 59, tzinfo=timezone.utc),     # a leap day, a minute to midnight
    datetime(2026, 3, 1, 0, 0, tzinfo=timezone.utc),        # the day after February, at midnight
]


@pytest.mark.parametrize("now", AWKWARD, ids=lambda d: d.strftime("%Y-%m-%dT%H%M"))
def test_seeded_at_any_hour_the_sample_starts_clean_and_every_page_answers(now, tmp_path, no_aws):
    sm = Sample(Settings(), now=lambda: now, folder=tmp_path / "state")
    assert sm.aws.world.seed_errors == []
    check = sm.state.last_check()
    stats = sm.state.stats()
    when = at(check["at"])
    # Last night's check: at 02:30 of today or yesterday, never later than now, never more than a day ago.
    assert when <= now and now - when < timedelta(days=1) and (when.hour, when.minute) == (2, 30)
    assert at(stats["at"]) <= now and now - at(stats["at"]) < timedelta(days=1)
    for a in sm.state.activity():
        assert at(a["at"]) <= now, a
        assert "from" not in a or at(a["from"]) <= at(a["at"]), a
    seen = crawl(in_memory(sm, now))
    failed = {p: s for p, (s, _) in seen.items() if s != 200}
    assert not failed, failed
    assert len(seen) > 20


# ------------------------------------------------------------------ made-up buckets only

def every_world(sm: Sample):
    yield sm.aws.world
    yield from sm.aws.members.values()


def test_every_bucket_is_made_up_and_a_name_s3_would_take(tmp_path, no_aws):
    sm = Sample(Settings(), folder=tmp_path)
    regions = set(sm.settings.regions)
    names = []
    for w in every_world(sm):
        assert w.account in MADE_UP_ACCOUNTS
        for name, b in w.buckets.items():
            names.append(name)
            assert S3_NAME.match(name) and ".." not in name and not name.startswith("xn--"), name
            assert b["region"] in regions, (name, b["region"])
            for number in re.findall(r"\d{12}", name):
                assert number in MADE_UP_ACCOUNTS, name
            assert b["created"] <= w.now(), name
    # A bucket name is unique across all of AWS: the made-up accounts never share one.
    assert len(names) == len(set(names))
    # Storage numbers are never below zero, and each managed bucket has some.
    for w in every_world(sm):
        for name, profile in w.profiles.items():
            assert name in w.buckets
            assert all(v >= 0 for v in profile.get("sizes", {}).values()), name


def test_a_real_install_s_settings_never_reach_the_made_up_account(tmp_path, no_aws):
    base = Settings(role_arn=REAL["role_arn"], kms_keys={"us-east-1": REAL["kms"]},
                    access_log_buckets={"us-east-1": REAL["log"]}, regions=("us-east-1", "ap-southeast-2"),
                    org_accounts={"real-looking": REAL_ACCOUNT}, state_dir=str(tmp_path / "real-state"))
    sm = Sample(base, folder=tmp_path / "sample-state")
    s = sm.settings
    said = json.dumps({"settings": repr(s), "buckets": sorted(n for w in every_world(sm) for n in w.buckets)})
    assert REAL_ACCOUNT not in said and "ap-southeast-2" not in said
    assert s.state_dir == str(tmp_path / "sample-state") and not (tmp_path / "real-state").exists()
    # sample_settings alone keeps the state folder it was given: Sample always replaces it.
    assert sample_settings(base).state_dir == base.state_dir


def test_two_samples_share_nothing_and_close_leaves_a_given_folder(tmp_path, no_aws):
    one, two = Sample(Settings()), Sample(Settings())
    try:
        assert one.folder != two.folder and one.folder.is_dir() and two.folder.is_dir()
        name = next(iter(one.aws.world.buckets))
        one.aws.world.buckets[name]["config"]["tagging"] = {"TagSet": [{"Key": "changed", "Value": "in one"}]}
        assert two.aws.world.buckets[name]["config"]["tagging"] != one.aws.world.buckets[name]["config"]["tagging"]
        one.state.add_activity("only in one")
        assert not any(a["what"] == "only in one" for a in two.state.activity())
    finally:
        one.close()
        two.close()
    assert not one.folder.exists() and not two.folder.exists()
    one.close()   # a second close is harmless
    given = Sample(Settings(), folder=tmp_path / "given")
    given.close()
    assert (tmp_path / "given").is_dir() and any((tmp_path / "given").iterdir())


def test_real_bucket_names_in_the_settings_never_reach_the_sample(tmp_path, no_aws):
    """A real install's reserved names and per-bucket size limits name its real buckets (with the account number
    in them): the sample used to show the reserved names on Settings and carry the size limits along."""
    now = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
    real_bucket = f"real-looking-reports-{REAL_ACCOUNT}"
    base = Settings(reserved_names=(real_bucket, "admin"), size_limits={real_bucket: 100})
    sm = Sample(base, now=lambda: now, folder=tmp_path)
    assert sm.settings.reserved_names == () and real_bucket not in sm.settings.size_limits
    assert sm.settings.size_limits == {"models-prod-euw1-t8n5": 500}
    seen = crawl(in_memory(sm, now))
    said = json.dumps({p: d for p, (_, d) in seen.items()})
    assert REAL_ACCOUNT not in said and real_bucket not in said


# ------------------------------------------------------------------ tw-s3 serve --sample for real, temp home

def files_under(folder: Path) -> dict[str, bytes]:
    return {str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def http_get(base: str, path: str):
    try:
        with urllib.request.urlopen(base + path, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def test_serve_sample_over_http_from_a_temp_home_answers_every_page_and_leaves_no_trace(
        tmp_path, monkeypatch, no_aws):
    import os
    home = Path(os.environ["HOME"])            # conftest: a fresh folder per test
    real_state = home / ".local" / "state" / "tidewater-s3-real"
    config = home / ".config" / "tidewater" / "s3.toml"
    config.parent.mkdir(parents=True)
    config.write_text(
        f'state_dir = "{real_state}"\n'
        f'role_arn = "{REAL["role_arn"]}"\n'
        'regions = ["us-east-1"]\n'
        f'[kms_keys]\n"us-east-1" = "{REAL["kms"]}"\n'
        f'[access_log_buckets]\n"us-east-1" = "{REAL["log"]}"\n')
    assert load_settings(config).role_arn == REAL["role_arn"]    # the file is read as a real install's
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp))
    before = files_under(home)
    seen: dict = {}

    def fake_run(server):
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            seen["folders"] = [p.name for p in tmp.iterdir()]
            seen["pages"] = crawl(lambda p: http_get(base, p))
        finally:
            server.shutdown()
            server.server_close()

    monkeypatch.setattr(cli, "run_server", fake_run)
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(["serve", "--sample", "--open", "--port", "0", "--settings", str(config)], out=out, err=err)
    assert code == 0, err.getvalue()
    assert "sample data (plug-in id s3-sample), no AWS" in out.getvalue()
    pages = seen["pages"]
    failed = {p: s for p, (s, _) in pages.items() if s != 200}
    assert not failed, failed
    assert len(pages) > 20
    said = json.dumps({p: d for p, (_, d) in pages.items()})
    for value in (REAL_ACCOUNT, REAL["log"], str(real_state), str(home)):
        assert value not in said, value
    for number in set(re.findall(r"(?<![\w.])\d{12}(?![\w.])", said)):
        assert number in MADE_UP_ACCOUNTS, number
    # While it ran it kept its state in one temporary folder of its own; when it stopped that folder went.
    assert len(seen["folders"]) == 1 and seen["folders"][0].startswith("tw-s3-sample-")
    assert list(tmp.iterdir()) == []
    # The home is as it was: no state folder, no settings written, nothing new.
    assert files_under(home) == before and not real_state.exists()
