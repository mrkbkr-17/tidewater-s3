"""GET /v1/tags: which tags the managed buckets have. Made-up data; an AWS access that fails the test when used."""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
from schema_check import against
from test_not_in_use import NOW, service
from test_who_may_change import ADMIN, REFUSED
from tidewater_s3 import door as DOOR
from tidewater_s3 import tags_in_use as T
from tidewater_s3.check import search_fields
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings
from tidewater_s3.web import BucketsTool

AT = "2026-12-15T07:10:00Z"
OWN = {"ManagedBy": "tidewater-buckets", "DataSensitivity": "internal", "RetentionDays": "never", "Scope": "project", "Folders": "raw",
       "TwOldVersionDays": "7", "created-by": "x", "aws:cloudformation:stack-name": "y"}


def bucket(name, status="ok", **tags):
    return {"bucket": name, "region": "us-east-1", "status": status, "differences": [], "tags": tags}


THREE = (bucket("a", Project="crm", env="dev", **OWN), bucket("b", Project="crm", Environment="dev", Twitter=""), bucket("c", Project="web"))


def listed(*buckets, at=AT, settings=None, **more):
    doc = T.listed({"at": at, "result": {"buckets": list(buckets)}, "error": None, **more}, settings)
    assert against(doc, "service/tags.json") == []
    return doc


def test_every_bucket_with_its_tags_without_what_tidewater_writes_and_spellings_apart():
    assert listed(*THREE) == {"read_at": AT, "total": 3, "tags": [
        {"key": "Environment", "values": [{"value": "dev", "count": 1}]},
        {"key": "Project", "values": [{"value": "crm", "count": 2}, {"value": "web", "count": 1}]},
        {"key": "Twitter", "values": [{"value": "", "count": 1}]}, {"key": "env", "values": [{"value": "dev", "count": 1}]}],
        "things": [{"id": "a", "name": "a", "tags": {"Project": "crm", "env": "dev"}},
                   {"id": "b", "name": "b", "tags": {"Project": "crm", "Environment": "dev", "Twitter": ""}},
                   {"id": "c", "name": "c", "tags": {"Project": "web"}}]}


def test_never_read_says_so_and_read_with_none_is_an_empty_list():
    for last in (None, {"at": AT, "result": None, "error": "refused"}, {"at": "x", "result": {"buckets": [*THREE]}},
                 {"at": None, "result": {"buckets": [*THREE]}}):
        assert T.listed(last) == T.never() == {"read_at": None, "total": 0, "tags": [], "things": []}
    assert listed() == {"read_at": AT, "total": 0, "tags": [], "things": []}


def test_the_settings_own_lists_go_with_it_once_somebody_set_them():
    assert listed(settings=Settings())["own_list"] == [{"key": "Environment", "rule": "required", "values": ["dev", "qa", "prod"]}]
    s = Settings(environments=("dev", "live"), required_tags=("Owner", "cost-center"), tag_suggestions=("team",), extra_tags={"Unit": "a"})
    assert [(r["key"], r["rule"], r.get("values")) for r in listed(settings=s)["own_list"]] == [
        ("Environment", "required", ["dev", "live"]), ("Owner", "required", None), ("cost-center", "required", None),
        ("Unit", "suggested", ["a"]), ("team", "suggested", None)]


def test_a_failed_check_keeps_the_time_aws_was_read_and_gone_or_unknown_buckets_are_not_counted():
    unknown = {"bucket": "d", "status": "ok"}
    doc = listed(*THREE, bucket("gone", "missing", Project="crm"), unknown, error="refused", failed_at="2026-12-16T07:10:00Z")
    assert doc["read_at"] == AT and [t["name"] for t in doc["things"]] == ["a", "b", "c"]


def test_the_nightly_check_keeps_every_tag_whole():
    tags = {f"key-{n}": "v" * 256 for n in range(40)}
    assert search_fields(tags)["tags"] == tags
    long = listed(bucket("a", **{"k" * 200: "v" * 300}))["tags"][0]
    assert (len(long["key"]), len(long["values"][0]["value"])) == (128, 256)


# ------------------------------------------------------------------ the address

def ask(svc, who, method="GET"):
    return svc.handle(method, "/v1/tags", who, b"")


def test_the_address_answers_an_admin_from_what_is_kept(tmp_path, monkeypatch):
    svc = service(tmp_path)
    assert ask(svc, ADMIN) == (200, {**T.never(), "own_list": T.own_list(svc.tool.s)})
    svc.tool.state.save_check({"buckets": [*THREE]})
    read_at = svc.tool.state.last_check()["at"]
    status, doc = ask(svc, ADMIN)
    assert status == 200 and doc["read_at"] == read_at and len(doc["things"]) == doc["total"] == 3 and doc["own_list"]
    assert {ask(svc, who)[0] for who in REFUSED.values()} <= {401, 403}
    assert ask(svc, {})[0] == 401 and ask(svc, ADMIN, method="POST")[0] in (400, 405)
    svc.tool.setup = SimpleNamespace(ready=lambda: False)
    assert ask(svc, ADMIN)[1] == T.never()
    svc.tool.setup = None
    monkeypatch.setattr(DOOR, "is_off", lambda: True)
    assert ask(svc, ADMIN)[1] == T.never()


def test_ten_thousand_buckets_are_quick(tmp_path):
    svc = service(tmp_path)
    svc.tool.state.save_check({"buckets": [bucket(f"b-{n:05d}", Project=f"p{n % 50}", Description=f"Bucket {n}", **OWN,
                                                  **{f"t{i}": str(n % 7) for i in range(10)}) for n in range(10_000)]})
    start = time.perf_counter()
    status, doc = ask(svc, ADMIN)
    took = time.perf_counter() - start
    print(f"{took:.2f} s")
    assert status == 200 and doc["total"] == 10_000 and 0 < len(doc["things"]) <= 10_000
    assert took < 5         # generous: a busy computer


def test_the_sample_has_tags_and_the_buckets_page_the_same_buckets(tmp_path):
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path / "state")
    try:
        tool = BucketsTool(sm.settings, sm.aws, sm.state, clock=lambda: NOW.timestamp())
        doc = tool.tags_in_use()
        assert against(doc, "service/tags.json") == [] and doc["read_at"] == sm.state.last_check()["at"]
        assert {t["name"] for t in doc["things"]} == {r["key"] for r in tool._list()["rows"]}
        keys = {t["key"] for t in tool.tags_in_use()["tags"]}
        assert {"Owner", "Environment"} <= keys and not any(map(T.private, keys))
        print(keys)
    finally:
        sm.close()
