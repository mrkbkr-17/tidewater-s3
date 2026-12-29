"""Sample mode shows every newer feature with made-up data: access points, table buckets, export,
malware scanning and the organization's account list. Each is reached from the manifest the way the console does,
with AWS and the network refused.
"""

from __future__ import annotations

import json

import pytest
from test_sample_pages import NOW, crawl, no_aws, service  # noqa: F401  (no_aws is a fixture)
from tidewater_s3.malware import scan_fact
from tidewater_s3.sample import SAMPLE_HAND_TABLE_BUCKET, SAMPLE_ORG, SAMPLE_TABLE_BUCKET, SAMPLE_TABLES
from tidewater_s3.settings import Settings

CRM, SHOP = "crm-prod-use1-k3x9", "shop-prod-use1-w7c2"
SUPPORT = "prod-support-attachments-111122223333-eu-west-1"
LEDGER = "ledger-prod-use1-f2a8"


@pytest.fixture(scope="module")
def sample(tmp_path_factory):
    sm, call = service(Settings(), tmp_path_factory.mktemp("sample"))
    seen, _, _ = crawl(call)
    yield sm, call, seen
    sm.close()


def fact(doc: dict, label: str) -> dict:
    return next(f for f in doc["facts"] if f["label"] == label)


def test_every_seed_made_it(sample):
    sm, _, _ = sample
    assert sm.aws.world.seed_errors == []


def test_access_points(sample, no_aws):
    _, call, seen = sample
    listing = seen[f"/v1/pages/buckets/{CRM}/access-points"][1]
    assert [r["title"] for r in listing["rows"]] == ["sales-finance"]
    assert listing["rows"][0]["status"] == "As recorded"
    assert listing["example"] is True
    point = seen[f"/v1/pages/buckets/{CRM}/access-points/sales-finance"][1]
    assert fact(point, "Allows")["value"] == "Read only, folder curated/"
    assert fact(point, "Access")["value"] == "Farah Haddad (farah.haddad): Read"
    # The Multi-Region Access Point over the ledgers: listed only, no button to change it.
    ledger = seen[f"/v1/pages/buckets/{LEDGER}/access-points"][1]
    multi = [r for r in ledger["rows"] if r["title"] == "ledgers-everywhere"]
    assert len(multi) == 1 and multi[0]["facets"]["made"] == "Multi-Region"


@pytest.mark.usefixtures("end_user_services")
def test_access_points_and_files_draw_in_the_card(sample, no_aws):
    """The bucket card opens these as links; the console's pop-up draws facts and links only."""
    _, call, seen = sample
    listing = seen[f"/v1/pages/buckets/{CRM}/access-points"][1]
    assert listing["kind"] == "list" and listing["rows"]                  # still a list for a list-aware console
    assert [f["label"] for f in listing["facts"]] == [r["title"] for r in listing["rows"]]
    assert listing["links"] == [{"key": "sales-finance", "label": "sales-finance",
                                 "open": f"/v1/pages/buckets/{CRM}/access-points/sales-finance"}]
    assert listing["details"] == listing["line"]
    ledger = seen[f"/v1/pages/buckets/{LEDGER}/access-points"][1]
    assert any(f["label"] == "ledgers-everywhere" for f in ledger["facts"]) and ledger["links"] == []
    status, files = call("GET", f"/v1/pages/buckets/{CRM}/files")      # no page of S3 links to it: End user services opens it
    assert status == 200 and files["rows"]
    assert len(files["facts"]) == len(files["rows"])
    assert {link["open"] for link in files["links"]} == {r["open"] for r in files["rows"] if r.get("open")}


def test_table_buckets(sample, no_aws):
    _, _, seen = sample
    page = seen["/v1/pages/tables"][1]
    # What a table bucket is, in one plain line under the title, before the counts.
    assert page["line"].startswith("A table bucket holds Apache Iceberg tables that Athena, Redshift and EMR can query")
    assert {r["title"]: r["status"] for r in page["rows"]} == {
        SAMPLE_TABLE_BUCKET: "Made by this tool", SAMPLE_HAND_TABLE_BUCKET: "Made by hand (listed only)"}
    lake = seen[f"/v1/pages/tables/{SAMPLE_TABLE_BUCKET}?region=us-east-1"][1]
    assert fact(lake, "Namespaces")["details"].startswith(", ".join(sorted(SAMPLE_TABLES)) + ".")
    assert fact(lake, "Tables")["value"] == f"{sum(map(len, SAMPLE_TABLES.values()))} tables"
    assert lake["example"] is True


def test_export(sample, no_aws):
    _, _, seen = sample
    doc = seen[f"/v1/pages/buckets/{SHOP}/export"]
    assert doc[0] == 200
    facts = {f["label"]: f for f in doc[1]["facts"]}
    tofu, cfn = facts["OpenTofu / Terraform · main.tf.json"], facts["CloudFormation · template.json"]
    assert tofu["copy"] and cfn["copy"]
    assert json.loads(tofu["value"])["import"][0]["id"] == SHOP
    assert "Resources" in json.loads(cfn["value"])
    assert doc[1]["details"].startswith("Example. ")


def test_malware_scanning(sample, no_aws):
    _, _, seen = sample
    scanned = fact(seen[f"/v1/pages/buckets/{SUPPORT}"][1], "Malware scanning")
    assert scanned == {"label": "Malware scanning", "value": "on, folder tickets/",
                       "details": "84 scans, 1 threat found in the 24 hours before the last check"}
    assert fact(seen[f"/v1/pages/buckets/{CRM}"][1], "Malware scanning")["value"] == "off"
    check = next(c for c in seen["/v1/pages/overview"][1]["checks"] if c["label"] == "Malware")
    assert (check["tone"], check["line"]) == ("broken", "1 threat in 84 new files, in the 24 hours before the last check")
    assert f"/v1/forms/s3_bucket_scan?bucket={SUPPORT}" in seen


@pytest.mark.parametrize("scope,entry,want", [
    ("", None, "off"),
    ("all", None, "on, all uploads"),
    ("tickets/", {"scan": {}}, "on, folder tickets/"),
    ("all", {"scan": {"scans": 1, "threats": 0}}, "on, all uploads"),
])
def test_scan_fact_words(scope, entry, want):
    value, details = scan_fact(scope, entry)
    assert value == want and details
    if entry and entry["scan"]:
        assert details.startswith("1 scan, 0 threats found")
    elif scope:
        assert details == "Scan and threat counts come with the next check"


def test_organization_accounts(sample, no_aws):
    _, _, seen = sample
    page = seen["/v1/pages/accounts"][1]
    assert "Accounts from AWS Organizations" in page["line"]
    left_out = sum(a["State"] != "ACTIVE" for a in SAMPLE_ORG)
    assert f"{left_out} suspended or closed accounts are left out" in page["line"]
    labels = {r["status"] for r in page["rows"]}
    assert {"analytics", "example-shop", "sandbox"} <= labels      # each active account's buckets
    # Suspended and closed accounts are shown as rows saying they are left out, never read.
    assert sum(label.endswith("; left out") for label in labels) == left_out
    assert page["example"] is True
