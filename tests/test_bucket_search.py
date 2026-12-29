"""Buckets list search fields: what the console's search box, chips and
Ctrl K read (contract section 4, "Search and filters"). Offline, made-up data."""

from __future__ import annotations

from test_sample import get, sample, svc  # noqa: F401  (fixtures)
from kept_people import kept as kept_list
from tidewater_s3.check import search_fields
from tidewater_s3.owners import owner_names
from tidewater_s3.settings import Settings
from tidewater_s3.web import _search_bits


def test_search_fields_from_tags_leave_out_bookkeeping():
    tags = {"Owner": "ana-ruiz", "Environment": "dev", "Description": "Scratch space", "ManagedBy": "tidewater-s3",
            "CostCenter": "cc-12", "TwObjectLock": "governance=30", "TwGrantabc": "x"}
    f = search_fields(tags)
    assert f["owner"] == "ana-ruiz" and f["environment"] == "dev" and f["description"] == "Scratch space"
    assert f["tags"] == {"CostCenter": "cc-12", "Description": "Scratch space", "Environment": "dev",
                         "ManagedBy": "tidewater-s3", "Owner": "ana-ruiz"}
    assert search_fields({}) == {"tags": {}}


def test_row_bits_name_the_owner_and_keep_the_slug_findable():
    entry = {"bucket": "b", "region": "eu-west-1", "owner": "ana-ruiz", "environment": "dev",
             "description": "Scratch space", "tags": {"CostCenter": "cc-12"}}
    bits = _search_bits(entry, {"ana-ruiz": "Ana Ruiz"})
    assert bits == {"facets": {"region": "eu-west-1", "environment": "dev", "owner": "Ana Ruiz"},
                    "line": "Scratch space", "words": "ana-ruiz", "tags": {"CostCenter": "cc-12"}}
    # An entry kept before this job: region only, nothing invented.
    assert _search_bits({"bucket": "b", "region": "us-east-1"}, {}) == {"facets": {"region": "us-east-1"}}
    assert _search_bits({"bucket": "b", "owner": "ops"}, {})["facets"]["owner"] == "ops"


def test_owner_names_settings_win_over_the_directory():
    s = Settings(owner_people={"ana-ruiz": "Ana R."}, owner_groups={"ops": "Operations"})
    d = kept_list(("Ana Ruiz", "ana.ruiz"), ("Lee Park", "lee.park"), groups={"ops": "Ops team"})
    assert owner_names(s, d) == {"ana-ruiz": "Ana R. (ana.ruiz)", "lee-park": "Lee Park (lee.park)", "ops": "Operations"}
    assert owner_names(Settings(), None) == {}


def test_buckets_page_sends_search_chips_and_rows(svc, sample):
    page = get(svc, "/v1/pages/buckets")
    assert page["noun"] == {"one": "bucket", "many": "buckets"}
    assert "description" in page["search"]["placeholder"]
    assert [f["key"] for f in page["filters"]] == ["status", "environment", "region", "owner", "kind"]
    assert page["filters"][0]["values"][:2] == ["In sync", "No longer matches your rules"]
    rows = page["rows"]
    assert all(set(r["facets"]) == {"region", "environment", "owner", "kind"} for r in rows)
    assert all(r["tags"] and not any(k.startswith("Tw") for k in r["tags"]) for r in rows)
    sales = next(r for r in rows if r["key"].startswith("crm-prod-use1-"))
    assert sales["line"] == "Nightly CRM exports" and sales["facets"]["owner"] == "Sales team" and sales["facets"]["environment"] == "prod"
    assert sales["tags"]["Owner"] == "sales" and sales["facets"]["owner"] == "Sales team"
    assert sales["words"] == "sales"
    # The Environment chip lists the settings' environments in order; every row's value is one of them.
    assert {r["facets"]["environment"] for r in rows} <= set(page["filters"][1]["values"])


def test_buckets_tab_is_found_by_ctrl_k_but_not_all_accounts(svc):
    tabs = {t["label"]: t for t in get(svc, "/v1/plugin.json")["tabs"]}
    assert tabs["Buckets"]["find"] is True
    assert "find" not in tabs.get("All accounts", {})


def test_entries_kept_before_search_fill_in_from_the_buckets_tags(svc, sample):
    """Live, the kept entries came from a check run before the search fields existed
    and no check ran since, so a bucket tagged Environment=dev had no environment chip. The list reads such a
    bucket's tags once and keeps them."""
    get(svc, "/v1/pages/buckets")
    last = sample.state.last_check()
    for b in last["result"]["buckets"]:     # as an older check kept them: owner, no search fields
        for k in ("environment", "description", "tags"):
            b.pop(k, None)
    sample.state._write("last-check.json", last)
    rows = get(svc, "/v1/pages/buckets")["rows"]
    sales = next(r for r in rows if r["key"].startswith("crm-prod-use1-"))
    assert sales["facets"]["environment"] == "prod" and sales["line"] == "Nightly CRM exports"
    assert sales["tags"]["Environment"] == "prod"
    kept = sample.state.entry(sales["key"])
    assert kept["environment"] == "prod" and "tags" in kept      # kept: the next page view reads nothing
    calls = []
    real = sample.aws.s3
    sample.aws.s3 = lambda region: calls.append(region) or real(region)
    try:
        get(svc, "/v1/pages/buckets")
    finally:
        sample.aws.s3 = real
    assert calls == []


def test_a_new_bucket_shows_its_search_fields_before_the_next_check(svc, sample):
    body = {"type": "s3_bucket", "action": "create", "fields": {
        "owner": "hr", "purpose": "payslips", "environment": "prod", "sensitivity": "restricted",
        "retention": "long", "region": "eu-west-1", "description": "Monthly payslips", "tags": "CostCenter=cc-7"}}
    status, planned = svc("POST", "/v1/plan", body)
    assert status == 200, planned
    status, done = svc("POST", "/v1/apply", {"plan": planned["plan"]})
    assert status == 200 and done["status"] == "done", done
    row = next(r for r in get(svc, "/v1/pages/buckets")["rows"] if r["key"] == "hr-prod-euw1-ab12")
    assert row["line"] == "Monthly payslips" and row["rich"]["facets"] == ["owner", "environment", "region"] and row["facets"]["region"] == "eu-west-1"
    assert row["tags"].get("CostCenter") == "cc-7" and row["facets"]["environment"] == "prod"
