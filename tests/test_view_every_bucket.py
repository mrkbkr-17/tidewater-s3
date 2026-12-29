"""At View every bucket of the account is read like a managed one, its CloudWatch numbers once a day. Offline, on the sample's made-up account."""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta

import pytest
from test_sample_pages import NOW, crawl, service

from tidewater_s3 import state as STATE
from tidewater_s3 import view_only as VIEW
from tidewater_s3.check import check
from tidewater_s3.sample import SampleError
from tidewater_s3.settings import Settings

WORDS = ("Tidewater manages", "doesn't manage", "doesn’t manage", "managed bucket", "Not managed", "all as set up")


def read(sm, every=True):
    aws = sm.aws
    return check(aws.s3, aws.account_id(), sm.settings, kms_for=lambda r: aws.client("kms", r),
                 control_for=lambda r: aws.client("s3control", r), scan_for=aws.client, copies_for=aws.client, every=every)


FAST_REFUSED = ("get_bucket_policy", "get_bucket_encryption", "get_bucket_lifecycle_configuration")


def older_role(sm):
    """The role before it could read the settings of every high-speed bucket: a high-speed bucket's settings could be
    read only where Tidewater's tag is on it."""
    real = sm.aws.world.refuse_denied

    def refuse(service, region, method, kw):
        if service == "s3" and str(kw.get("Bucket")).endswith("--x-s3") and method in FAST_REFUSED:
            raise SampleError("AccessDenied", "Access Denied")
        return real(service, region, method, kw)
    sm.aws.world.refuse_denied = refuse


@pytest.fixture
def view(tmp_path, monkeypatch):
    """The sample at View, where Tidewater made none of the buckets: no tag of its own is on them."""
    monkeypatch.setattr(VIEW, "on", lambda tool: True)
    sm, call = service(Settings(), tmp_path)
    for name, b in sm.aws.world.buckets.items():
        b["config"].pop("tagging", None)
        if name.endswith("--x-s3"):
            b["config"]["tagging"] = {"TagSet": []}
    return sm, call


def test_every_bucket_is_an_entry_and_nothing_is_written(view):
    sm, _ = view
    before = json.dumps(sm.aws.world.buckets, default=str, sort_keys=True)
    got = read(sm).to_dict()
    general = {n for n in sm.aws.world.buckets if not n.endswith("--x-s3")}
    assert general <= {b["bucket"] for b in got["buckets"]} and got["unmanaged_skipped"] == 0 and got["every"] is True
    assert all(b["theirs"] and "exposure" in b for b in got["buckets"] if b["bucket"] in general)
    assert json.dumps(sm.aws.world.buckets, default=str, sort_keys=True) == before
    assert read(sm, every=False).to_dict()["buckets"] == [] and "every" not in read(sm, every=False).to_dict()


def test_the_pages_show_them_without_a_word_of_managing(view):
    sm, call = view
    sm.state.save_check(read(sm).to_dict())
    rows = call("GET", "/v1/pages/buckets")[1]["rows"]
    assert len(rows) >= 10 and "As you found it" in {r["status"] for r in rows} and "As set up" not in {r["status"] for r in rows}
    fast = next(r for r in rows if r["key"].endswith("--x-s3"))
    assert fast["status"] == "As you found it"
    page = call("GET", fast["open"])[1]
    facts = {f["label"]: f["value"] for f in page["facts"]}
    assert page["status"] == "As you found it" and page["actions"] == [] and facts["Encryption"] == "Standard encryption"
    assert facts["Public"] == "No" and "Rule" in facts and facts["Who can reach it"] and facts["Access points"] == "not read for a high-speed bucket"
    assert [x["key"] for x in page["links"]] == ["storage", "who"] and all(call("GET", x["open"])[0] == 200 for x in page["links"])
    who = call("GET", fast["open"] + "/who")[1]
    assert who["status"] == "Closed to the public" and "ACLs are on" not in json.dumps(who)
    first = call("GET", "/v1/pages/overview")[1]
    checks = {c["label"]: c for c in first["checks"]}
    for cards in (first, call("GET", "/v1/pages/buckets")[1]["board"]):
        said = json.dumps(cards)
        assert "othing wrong found" in said and "In sync" not in said and "as set up" not in said
    assert "Public access blocked" in checks and not {"Tags", "Clean-up rule", "Access log"} & set(checks)     # no rules were compared
    seen = crawl(call)[0]
    mine = {p: d for p, (s, d) in seen.items() if p.startswith("/v1/pages/") and "tables" not in p and "account" not in p}
    name = rows[0]["key"]
    for part in ("", "/who", "/storage", "/access", "/access-points"):
        assert call("GET", f"/v1/pages/buckets/{name}{part}")[0] == 200, part
    said = {w: p for p, d in mine.items() for w in WORDS if w in json.dumps(d, ensure_ascii=False)}
    assert said == {}
    assert "/v1/forms/" not in json.dumps(mine) and '"plan": {' not in json.dumps(mine)


def test_with_the_older_role_a_high_speed_bucket_says_it_could_not_be_read(view):
    sm, call = view
    older_role(sm)
    got = read(sm)
    assert [e["error"] for e in got.errors if e["bucket"].endswith("--x-s3")] == ["AccessDenied"]
    (sm.state.folder / STATE.CHECK_FILE).unlink()
    sm.state.save_check(got.to_dict())
    fast = next(r for r in call("GET", "/v1/pages/buckets")[1]["rows"] if r["key"].endswith("--x-s3"))
    assert fast["status"] == "Could not be read at the last check" and call("GET", fast["open"])[0] == 200


def test_a_high_speed_buckets_key_that_is_off_is_said(view):
    sm, _ = view
    name = next(n for n in sm.aws.world.buckets if n.endswith("--x-s3"))
    key = f"arn:aws:kms:us-east-1:{sm.aws.account_id()}:key/not-there"
    sm.aws.world.buckets[name]["config"]["encryption"] = {"Rules": [{"ApplyServerSideEncryptionByDefault": {
        "SSEAlgorithm": "aws:kms", "KMSMasterKeyID": key}}]}
    sm.aws.world.key_states = {key: {"KeyState": "Disabled"}}
    entry = next(b for b in read(sm).buckets if b["bucket"] == name)
    assert entry["theirs"] and entry["status"] == "differs" and "KMS key" in entry["message"]


def test_a_bucket_that_refuses_is_listed_as_not_read_and_the_rest_goes_on(view):
    sm, call = view
    real, name = sm.aws.world.refuse_denied, sorted(n for n in sm.aws.world.buckets if not n.endswith("--x-s3"))[0]

    def refuse(service, region, method, kw):
        if service == "s3" and kw.get("Bucket") == name:
            raise SampleError("AccessDenied", "Access Denied")
        return real(service, region, method, kw)
    sm.aws.world.refuse_denied = refuse
    got = read(sm)
    assert [e["bucket"] for e in got.errors if e["bucket"] == name] == [name] and len(got.buckets) >= 9
    (sm.state.folder / STATE.CHECK_FILE).unlink()
    sm.state.save_check(got.to_dict())
    row = next(r for r in call("GET", "/v1/pages/buckets")[1]["rows"] if r["key"] == name)
    assert row["status"] == "Could not be read at the last check"
    assert call("GET", "/v1/pages/overview")[0] == 200
    # Back at Manage, a bucket that is not Tidewater's does not stay in the list.
    back = STATE.carry_unchecked(read(sm, every=False).to_dict(), sm.state.last_check())
    assert back["buckets"] == []


@pytest.mark.parametrize("on", [True, False])
def test_numbers_are_read_once_a_day_at_view_and_as_before_at_manage(view, monkeypatch, on):
    monkeypatch.setattr(VIEW, "on", lambda tool: on)
    sm, call = view
    sm.state.save_check(read(sm).to_dict())
    tool = call.__closure__ and next(c.cell_contents for c in call.__closure__ if hasattr(c.cell_contents, "tool")).tool
    (sm.state.folder / STATE.STATS_FILE).unlink()
    asked = []
    cloud = sm.aws.cloudwatch
    monkeypatch.setattr(sm.aws, "cloudwatch", lambda region: asked.append(region) or cloud(region))
    now = [NOW]
    tool.clock = sm.state.clock = lambda: now[0].timestamp()
    tool.sync_stats = True
    tool._settings = replace(tool._settings, stats_refresh_hours=1)      # somebody who asked for every hour; the sample's own is 48
    monkeypatch.setattr(tool, "_caught_up", lambda kept: False)      # yesterday's numbers are missing all day
    tool._stats()
    first = len(asked)
    assert first
    for _ in range(23):
        now[0] += timedelta(hours=1)
        tool._stats()
    assert (len(asked) == first) is on
    now[0] += timedelta(hours=1)
    tool._stats()
    assert len(asked) > first


def test_a_region_without_an_answer_does_not_start_a_second_reading(view, monkeypatch):
    sm, call = view
    sm.state.save_check(read(sm).to_dict())
    tool = next(c.cell_contents for c in call.__closure__ if hasattr(c.cell_contents, "tool")).tool
    kept = sm.state.stats()["stats"]["per_bucket"]
    (sm.state.folder / STATE.STATS_FILE).unlink()
    asked, cloud = [], sm.aws.cloudwatch
    regions = sorted({b["region"] for b in sm.state.last_check()["result"]["buckets"]})

    def one_silent(region):
        asked.append(region)
        if region == regions[0]:
            raise SampleError("ServiceUnavailable", "busy")
        return cloud(region)
    monkeypatch.setattr(sm.aws, "cloudwatch", one_silent)
    tool.sync_stats = True
    sm.state.save_stats({"per_bucket": kept, "metrics_on": []})
    now = NOW + timedelta(days=2)
    tool.clock = sm.state.clock = lambda: now.timestamp()
    tool._stats()
    first = len(asked)
    tool._stats()
    assert len(asked) == first and first
    assert set(sm.state.stats()["stats"]["per_bucket"]) >= {b for b, r in kept.items() if r["region"] == regions[0]}
    assert sm.state.stats_problem()
