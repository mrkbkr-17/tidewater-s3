"""Page responses on an empty account. conftest checks each answer against schemas/."""
from dataclasses import replace

import pytest
from tidewater_s3.aws import AwsAccess
from tidewater_s3.sample import SampleAws
from tidewater_s3.settings import Settings
from tidewater_s3.state import State
from tidewater_s3.web import BUCKET_PAGE_PARTS, PAGE_KEYS, BucketsTool, S3Service, openapi_doc
from tidewater_toolkit.testing import ACCOUNT

from test_s3_round_trip import backend


@pytest.fixture
def service(tmp_path, backend):
    settings = Settings(org_accounts={"example": ACCOUNT}, regions=("us-east-1",), state_dir=str(tmp_path))
    aws = AwsAccess() if backend is None else SampleAws(backend)
    if backend is not None:
        aws.sample = False  # Exercise the same live page branches as Moto.
    tool = BucketsTool(settings, aws, State(tmp_path))
    tool.sync_stats = True
    return S3Service(tool, None, open=True, tool_id=settings.plugin_id, openapi_doc=openapi_doc())


def get(service, path, expected):
    status, doc = service.handle("GET", "/v1/pages/" + path)
    assert status == expected, (path, status, doc.get("message"))
    if status != 200:
        assert doc["status"] == ("refused" if status == 422 else "error")
        assert doc["message"].strip() and len(doc["message"].splitlines()) == 1
    return doc


@pytest.mark.parametrize("page", (*PAGE_KEYS, "overview/charts"))
def test_empty_account(service, page):
    doc = get(service, page, 200)
    if page in ("buckets", "tables"):
        assert doc["rows"] == []
    if page == "accounts":
        assert [row["status"] for row in doc["rows"]] == ["No buckets"]


CARDS = ("", *("/" + part for part in BUCKET_PAGE_PARTS if part != "files"), "/access-points/example-point")


@pytest.mark.parametrize("card", CARDS)
def test_bucket_pages(service, card):
    get(service, "buckets/bad%20id" + card, 400 if card else 404)
    # What grew is read in the bucket's own account only: any other account is told to open S3 there.
    get(service, "buckets/example-missing" + card + "?account=unknown", 404 if card == "/growth" else 422)
    get(service, "buckets/example-missing" + card, 400 if card == "/export" else 404)


@pytest.mark.usefixtures("end_user_services")
def test_files_instructions(service):
    doc = get(service, "buckets/example-missing/files", 200)
    assert doc["kind"] == "detail"
    assert any(f.get("copy") for f in doc["facts"])


@pytest.mark.parametrize("path", [
    "unknown", "buckets/example-missing/unknown", "tables/bad%20id",
    "tables/example-missing", "tables/example-missing?region=unknown",
])
def test_unknown_page_or_table(service, path):
    get(service, path, 404)


def test_bad_point(service):
    get(service, "buckets/example-bucket/access-points/bad%20id", 400)


@pytest.mark.parametrize("path", ["overview%2fcharts", "buckets/example-bucket%2Ffiles"])
def test_encoded_slash_cannot_select_another_page(service, path):
    get(service, path, 400)


def test_overview_explains_missing_readings(service, monkeypatch):
    monkeypatch.setattr(service.tool, "_stats", lambda: None)
    service.tool.state.save_check({"buckets": [{"bucket": "example-bucket", "region": "us-east-1", "status": "ok"}]})
    service.tool.state.save_stats_problem("Throttling")
    tiles = get(service, "overview", 200)["board"][0]["panels"]
    for tile in tiles[:2]:
        assert tile["missing"]["line"]
