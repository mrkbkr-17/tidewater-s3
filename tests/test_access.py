"""How to access: the AWS console link and the copy-box pop-up card, from the sample account. Offline."""

from __future__ import annotations

import io
import json
from datetime import datetime, timezone

import pytest
from tidewater_s3 import access as A
from tidewater_s3 import cli
from tidewater_s3.sample import MEMBERS, Sample
from tidewater_s3.settings import Settings, SettingsError, load_settings
from tidewater_s3.web import BucketsTool, openapi_doc
from tidewater_toolkit import serve

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)


@pytest.fixture
def sample(tmp_path, monkeypatch):
    import boto3

    def no_session(*a, **k):
        raise AssertionError("made a boto3 session")
    monkeypatch.setattr(boto3, "Session", no_session)
    monkeypatch.setattr(boto3, "client", no_session)
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path / "state")
    yield sm
    sm.close()


@pytest.fixture
def get(sample):
    tool = BucketsTool(sample.settings, sample.aws, sample.state, clock=lambda: NOW.timestamp())
    service = serve.Service(tool, open=True, tool_id=sample.settings.plugin_id, openapi_doc=openapi_doc())

    def call(path: str, want: int = 200):
        status, doc = service.handle("GET", path, {}, b"")
        assert status == want, (path, doc)
        return doc
    return call


def name(sample, prefix):
    return next(n for n in sample.aws.world.buckets if n.startswith(prefix + "-"))


def facts(doc):
    return {f["label"]: f for f in doc["facts"]}


def test_console_url_and_https_pattern():
    s = Settings()
    assert A.console_url("prod-x", "eu-west-1", s) == \
        "https://eu-west-1.console.aws.amazon.com/s3/buckets/prod-x?region=eu-west-1&bucketType=general&tab=objects"
    assert A.https_pattern("prod-x", "eu-west-1") == "https://prod-x.s3.eu-west-1.amazonaws.com/<key>"
    # A name with dots would not match the TLS certificate: path style.
    assert A.https_pattern("a.b", "us-east-1") == "https://s3.us-east-1.amazonaws.com/a.b/<key>"
    assert A.https_pattern("x", "cn-north-1").endswith(".amazonaws.com.cn/<key>")


def test_console_domain_setting_is_checked(tmp_path):
    f = tmp_path / "s.toml"
    f.write_text('aws_console_domain = "console.amazonaws-us-gov.com"\n')
    s = load_settings(f)
    assert A.console_url("b", "us-gov-west-1", s).startswith("https://us-gov-west-1.console.amazonaws-us-gov.com/s3/")
    f.write_text('aws_console_domain = "evil.example.com"\n')
    with pytest.raises(SettingsError):
        load_settings(f)


def test_bucket_page_links_open_the_console_and_the_access_card(sample, get):
    b = name(sample, "crm-prod-use1")
    links = {l["key"]: l for l in get(f"/v1/pages/buckets/{b}")["links"]}
    assert links["aws-console"]["url"].startswith(f"https://us-east-1.console.aws.amazon.com/s3/buckets/{b}?")
    assert links["aws-console"]["new_window"] is True
    assert "made up" in links["aws-console"]["details"]     # sample mode says the bucket is not in AWS
    assert links["access"]["open"] == f"/v1/pages/buckets/{b}/access"
    # The card it opens is a detail page the console can already draw.
    card = get(links["access"]["open"])
    assert card["kind"] == "detail" and card["title"] == f"How to access {b}" and card["example"] is True
    assert card["links"][0]["url"] == links["aws-console"]["url"]


def test_access_card_copy_boxes(sample, get):
    b = name(sample, "crm-prod-use1")
    f = facts(get(f"/v1/pages/buckets/{b}/access"))
    copies = [k for k, v in f.items() if v.get("copy")]
    assert copies[0] == "S3 URI"
    assert {"S3 URI", "HTTPS address", "AWS CLI", "Python (boto3)"} <= set(copies)
    assert f["S3 URI"]["value"] == f"s3://{b}/"
    assert f["HTTPS address"]["value"] == f"https://{b}.s3.us-east-1.amazonaws.com/report.csv"
    assert f["HTTPS address"]["details"].startswith("For apps and scripts that sign in to AWS. In a browser it says Access Denied, "
                                                    "because this bucket is private.")
    assert f["HTTPS address"]["details"].endswith("Plain HTTP is refused.")
    assert f["S3 URI"]["details"] == "The bucket's address for AWS's own tools."
    assert f["AWS CLI"]["details"] == "List the files, upload one, download one. Sign in to AWS in your terminal first."
    assert f["Python (boto3)"]["details"] == "List a folder and download one file."
    # Every grey note is a plain sentence, and the whole card is headed as being for apps and scripts.
    assert all(v["details"][:1].isupper() and v["details"].rstrip().endswith((".", "?")) or v["details"].startswith("The bucket uses its own KMS key: ")
               for v in f.values() if v.get("details"))
    page = get(f"/v1/pages/buckets/{b}/access")
    assert page["line"] == "Just want to look at the files? Choose Open in AWS console."
    # Region stays in view; every way below is one closed row under "For apps and scripts" (all of them open made the card too long).
    assert page["facts"][0] == {"label": "Region", "value": "us-east-1"}
    assert all(x.get("group") == "For apps and scripts" and x.get("fold") is True and x.get("details") for x in page["facts"][1:])
    assert f"aws s3 ls s3://{b}/ --region us-east-1" in f["AWS CLI"]["value"]
    assert 'boto3.client("s3", region_name="us-east-1")' in f["Python (boto3)"]["value"]
    # One word for the file on the whole card: no <key> pattern in any copy box of the page.
    assert all("<key>" not in v["value"] for v in f.values() if v.get("copy") and isinstance(v.get("value"), str))
    assert f"aws s3 cp s3://{b}/" in f["AWS CLI"]["value"] and "report.csv . --region" in f["AWS CLI"]["value"]
    assert 'report.csv", "local-copy")' in f["Python (boto3)"]["value"]
    # Who can reach it: the sample's read grant to the analytics account is counted and listed.
    assert f["Who can reach it"]["value"].startswith("1 grant by this tool")
    assert not f["Who can reach it"].get("copy") and not f["KMS key"].get("copy")
    reach = [x for x in get(f"/v1/pages/buckets/{b}/access")["facts"] if x["label"] == "Reach"]
    assert any(MEMBERS["analytics"] in x["value"] for x in reach)


def test_kms_note_follows_the_bucket_encryption(sample, get):
    kms = facts(get(f"/v1/pages/buckets/{name(sample, 'ledger-prod-use1')}/access"))["KMS key"]
    assert "kms:Decrypt" in kms["value"] and kms["details"].startswith("The bucket uses its own KMS key: arn:aws:kms:us-east-1:")
    plain = facts(get(f"/v1/pages/buckets/{name(sample, 'shop-prod-use1')}/access"))["KMS key"]
    assert plain["value"].startswith("Not used: S3-managed")


def test_unmanaged_or_unknown_bucket_has_no_card(sample, get):
    get("/v1/pages/buckets/old-website-backup-2019/access", 404)
    get("/v1/pages/buckets/no-such-bucket-here/access", 404)


def test_member_account_card(sample, get):
    rows = get("/v1/pages/accounts")["rows"]
    member = next(r for r in rows if "/warehouse-prod-" in r["key"])
    page = get(member["open"])
    links = {l["key"]: l for l in page["links"]}
    assert links["access"]["open"].endswith("/access?account=" + member["status"])
    assert "sign in to the" in links["aws-console"]["details"]
    card = get(links["access"]["open"])
    assert facts(card)["Account"]["value"] == member["status"]


def test_cli_access(sample):
    b = name(sample, "ledger-prod-use1")
    out = io.StringIO()
    assert cli.main(["access", b, "--json"], aws=sample.aws, out=out, err=io.StringIO()) == 0
    doc = json.loads(out.getvalue())
    assert doc["console_url"].startswith("https://us-east-1.console.aws.amazon.com/s3/buckets/")
    assert [c["key"] for c in doc["copies"]][0] == "uri"
    out = io.StringIO()
    assert cli.main(["access", b], aws=sample.aws, out=out, err=io.StringIO()) == 0
    text = out.getvalue()
    assert text.startswith(f"How to access {b} (us-east-1)") and "kms:Decrypt" in text


def test_bucket_encryption_shows_only_the_key_when_present(sample, get):
    standard = name(sample, "campaigns-qa-use1")
    encrypted = name(sample, "ledger-prod-use1")
    plain = facts(get(f"/v1/pages/buckets/{standard}"))["Encryption"]
    kms = facts(get(f"/v1/pages/buckets/{encrypted}"))["Encryption"]
    assert plain["value"] == "Standard encryption" and not plain.get("details")
    assert kms["value"] == "Your own encryption key" and kms["details"].startswith("arn:aws:kms:")
