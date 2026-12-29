"""The S3 Regions page and the region settings: defaults, KMS keys, access-log buckets, refusals, and that what
the page says can be made is what New bucket makes. Offline, made-up settings and documentation account numbers only.
No AWS calls."""

from __future__ import annotations

import dataclasses
import io
import json
from datetime import datetime, timezone

import pytest
from conftest import ACCOUNT
from tidewater_s3 import console_settings as CS
from tidewater_s3.cli import EXIT_OK, main
from tidewater_s3.recipe import BucketRequest, PlanRefused, build_plan
from tidewater_s3.sample import Sample
from tidewater_s3.settings import ANY_REGION, Settings, SettingsError, from_dict, region_table
from tidewater_s3.setup import log_bucket_name, regions_of
from tidewater_s3.web import BucketsTool
from tidewater_toolkit.serve import Person

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
PERSON = Person("sam-rivera", "admin")
DOC = "111122223333"


def key(region, name="data"):
    return f"arn:aws:kms:{region}:{DOC}:alias/{name}"


def req(region, sensitivity="internal"):
    return BucketRequest("sales", "exports", "dev", sensitivity, 90, region)


def rows(s):
    return {r["region"]: r for r in region_table(s)}


@pytest.fixture
def no_aws(monkeypatch):
    import socket

    import boto3

    def refused(*a, **k):
        raise AssertionError("reached for AWS or the network")
    monkeypatch.setattr(boto3, "Session", refused)
    monkeypatch.setattr(boto3, "client", refused)
    monkeypatch.setattr(socket, "create_connection", refused)


@pytest.fixture
def sample(tmp_path, no_aws):
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path / "state")
    yield sm
    sm.close()


def page(sample, **changes):
    s = dataclasses.replace(sample.settings, **changes)
    tool = BucketsTool(s, sample.aws, sample.state, clock=lambda: NOW.timestamp())
    return tool.page("regions", {}, PERSON)


def cli(settings_text, tmp_path, *extra):
    toml = tmp_path / "s.toml"
    toml.write_text(settings_text)
    out, err = io.StringIO(), io.StringIO()
    code = main(["regions", "--settings", str(toml), *extra], out=out, err=err, inp=io.StringIO(""))
    return code, out.getvalue()


# ------------------------------------------------------------ the table behind the page and the command

def test_defaults_one_region_no_keys_no_logs():
    s = Settings()
    table = region_table(s)
    assert [r["region"] for r in table] == ["us-east-1"]
    one = table[0]
    assert one["default"] and one["new_buckets"] and one["kms_key"] is None and one["access_log_bucket"] is None
    # Without a key only the sensitivities that need none can be made.
    assert one["sensitivities"] == [x for x in s.sensitivities if x not in s.kms_sensitivities]
    assert one["sensitivities"] and len(one["sensitivities"]) < len(s.sensitivities)


def test_order_regions_then_key_only_then_log_only_then_any():
    s = from_dict({"regions": ["eu-west-1", "us-east-1", "*"],
                   "kms_keys": {"ap-south-2": key("ap-south-2"), "eu-west-1": key("eu-west-1")},
                   "access_log_buckets": {"ca-central-1": "logs-ca", "us-east-1": "logs-us"}})
    table = region_table(s)
    assert [r["region"] for r in table] == ["eu-west-1", "us-east-1", "ap-south-2", "ca-central-1", ANY_REGION]
    assert [r["region"] for r in table if r["default"]] == ["eu-west-1"]   # the first listed, and only it
    # With *, regions named only for a key or a log bucket are open to new buckets too.
    assert all(r["new_buckets"] for r in table)
    by = {r["region"]: r for r in table}
    assert by["ap-south-2"]["sensitivities"] == list(s.sensitivities)
    assert by["us-east-1"]["access_log_bucket"] == "logs-us" and by["us-east-1"]["kms_key"] is None
    assert by[ANY_REGION]["kms_key"] is None and by[ANY_REGION]["access_log_bucket"] is None
    assert by[ANY_REGION]["sensitivities"] == [x for x in s.sensitivities if x not in s.kms_required]


def test_regions_named_only_for_existing_buckets_without_star():
    s = from_dict({"regions": ["us-east-1"], "kms_keys": {"eu-west-1": key("eu-west-1")},
                   "access_log_buckets": {"ap-south-2": "logs-ap"}})
    by = rows(s)
    assert by["eu-west-1"]["new_buckets"] is False and by["ap-south-2"]["new_buckets"] is False
    assert not by["eu-west-1"]["default"] and ANY_REGION not in by


def test_a_region_listed_twice_is_one_row():
    s = from_dict({"regions": ["us-east-1", "eu-west-1", "us-east-1", "*", "*"],
                   "access_log_buckets": {"eu-west-1": "logs-eu"}})
    assert [r["region"] for r in region_table(s)] == ["us-east-1", "eu-west-1", ANY_REGION]


def test_kms_everywhere_needs_a_key_for_every_sensitivity():
    s = from_dict({"regions": ["us-east-1", "eu-west-1", "*"], "kms_everywhere": True,
                   "kms_keys": {"eu-west-1": key("eu-west-1")}})
    by = rows(s)
    assert by["us-east-1"]["sensitivities"] == [] and by[ANY_REGION]["sensitivities"] == []
    assert by["eu-west-1"]["sensitivities"] == list(s.sensitivities)


def test_own_kms_sensitivities():
    s = from_dict({"regions": ["us-east-1"], "sensitivities": ["open", "team", "secret"],
                   "kms_sensitivities": ["secret"], "default_sensitivity": ""})
    assert rows(s)["us-east-1"]["sensitivities"] == ["open", "team"]


# ------------------------------------------------------------ what the page says is what New bucket makes

SETS = [
    {"regions": ["us-east-1", "eu-west-1", "*"], "kms_keys": {"eu-west-1": key("eu-west-1")},
     "access_log_buckets": {"us-east-1": "logs-us"}},
    {"regions": ["us-east-1", "*"], "kms_everywhere": True, "kms_keys": {"ap-south-2": key("ap-south-2")}},
    {"regions": ["eu-west-1"], "kms_keys": {"eu-west-1": key("eu-west-1"), "us-west-2": key("us-west-2")}},
]


@pytest.mark.parametrize("values", SETS)
def test_every_sensitivity_listed_is_made_and_every_other_refused(values):
    s = from_dict(values)
    for r in region_table(s):
        region = "mx-central-1" if r["region"] == ANY_REGION else r["region"]   # a region the settings do not name
        for sensitivity in s.sensitivities:
            if r["new_buckets"] and sensitivity in r["sensitivities"]:
                plan = build_plan(req(region, sensitivity), s, ACCOUNT)
                assert plan.region == region
                assert plan.expected["encryption"]["kms_key"] == (r["kms_key"] if sensitivity in s.kms_required
                                                                  else None)
            else:
                with pytest.raises(PlanRefused):
                    build_plan(req(region, sensitivity), s, ACCOUNT)


def test_refusal_without_a_key_names_the_region_in_plain_words():
    s = from_dict({"regions": ["us-east-1"]})
    with pytest.raises(PlanRefused) as e:
        build_plan(req("us-east-1", "restricted"), s, ACCOUNT)
    words = e.value.problems["sensitivity"]
    assert "us-east-1" in words and "never used instead" in words and "kms" not in words.lower()
    s = from_dict({"regions": ["us-east-1"], "kms_everywhere": True})
    with pytest.raises(PlanRefused, match="Set up a key in us-east-1"):
        build_plan(req("us-east-1", "public"), s, ACCOUNT)


def test_a_region_not_in_service_names_the_ones_that_are():
    s = from_dict({"regions": ["us-east-1", "eu-west-1"]})
    with pytest.raises(PlanRefused) as e:
        build_plan(req("ap-south-2"), s, ACCOUNT)
    assert e.value.problems["region"] == "is not a region in service; pick us-east-1 or eu-west-1"


def test_no_region_given_uses_the_default():
    s = from_dict({"regions": ["eu-west-1", "us-east-1"]})
    plan = build_plan(BucketRequest("sales", "exports", "dev", "internal", 90, ""), s, ACCOUNT)
    assert plan.region == "eu-west-1"


def test_the_region_log_bucket_gets_the_access_logs_and_no_other():
    s = from_dict({"regions": ["us-east-1", "eu-west-1"], "access_log_buckets": {"eu-west-1": "logs-eu"}})
    plan = build_plan(req("eu-west-1"), s, ACCOUNT)
    logging = [c for c in plan.calls if c.operation == "PutBucketLogging"]
    assert len(logging) == 1
    target = logging[0].parameters["BucketLoggingStatus"]["LoggingEnabled"]
    assert target == {"TargetBucket": "logs-eu", "TargetPrefix": f"s3/{plan.bucket}/"}
    plan = build_plan(req("us-east-1"), s, ACCOUNT)
    assert not [c for c in plan.calls if c.operation == "PutBucketLogging"]
    assert any("no access-log bucket in us-east-1" in n for n in plan.notes)


def test_the_kms_key_of_the_bucket_region_is_used_never_another():
    s = from_dict({"regions": ["us-east-1", "eu-west-1"],
                   "kms_keys": {"us-east-1": key("us-east-1", "us"), "eu-west-1": key("eu-west-1", "eu")}})
    for region, alias in (("us-east-1", "alias/us"), ("eu-west-1", "alias/eu")):
        plan = build_plan(req(region, "restricted"), s, ACCOUNT)
        enc = next(c for c in plan.calls if c.operation == "PutBucketEncryption").parameters
        rule = enc["ServerSideEncryptionConfiguration"]["Rules"][0]
        assert rule["ApplyServerSideEncryptionByDefault"]["KMSMasterKeyID"].endswith(alias)
        assert rule["BucketKeyEnabled"] is True


# ------------------------------------------------------------ refusals in the settings

BAD = [
    ({"regions": ["us-east-1"], "kms_keys": {"eu-west-1": key("us-east-1")}}, "is in another region"),
    ({"regions": ["us-east-1"], "kms_keys": {"us-east-1": "alias/data"}}, "KMS key or alias ARNs"),
    ({"regions": ["us-east-1"], "kms_keys": {"us-east-1": f"arn:aws:kms:us-east-1:{DOC}:grant/x"}}, "KMS key or alias"),
    ({"regions": ["us-east-1"], "kms_keys": {"us-east-1": f"arn:aws:kms:us-east-1:123:key/x"}}, "KMS key or alias"),
    ({"regions": ["us-east-1"], "kms_keys": {"US-East-1": key("us-east-1")}}, "not the name of a standard AWS region"),
    ({"regions": ["us-east-1"], "kms_keys": {"cn-north-1": key("cn-north-1")}}, "kms_keys: 'cn-north-1' is in AWS China, which AWS keeps apart"),
    ({"regions": ["us-east-1"], "access_log_buckets": {"us-gov-west-1": "logs"}}, "access_log_buckets: 'us-gov-west-1' is in AWS GovCloud .US., which AWS keeps apart"),
    ({"regions": ["us-east-1"], "access_log_buckets": {"us-east-1": "Logs"}}, "not a bucket name"),
    ({"regions": ["us-east-1"], "access_log_buckets": {"us-east-1": "ab"}}, "not a bucket name"),
    ({"regions": ["us-east-1"], "access_log_buckets": {"us-east-1": "logs_x"}}, "not a bucket name"),
    ({"regions": ["us-east-1"], "access_log_buckets": {"us-east-1": "-logs"}}, "not a bucket name"),
    ({"regions": ["us-east-1"], "access_log_buckets": {"us-east-1": "a" * 64}}, "not a bucket name"),
    ({"regions": ["us-east-1"], "access_log_buckets": {"us-east-1": "logs..x"}}, "not a bucket name"),
    ({"regions": ["us-east-1"], "access_log_buckets": {"us-east-1": "logs.-x"}}, "not a bucket name"),
    ({"regions": ["us-east-1"], "access_log_buckets": {"us-east-1": "logs-.x"}}, "not a bucket name"),
    ({"regions": ["us-east-1"], "access_log_buckets": {"us-east-1": ".".join(["198", "51", "100", "7"])}}, "not a bucket name"),
    ({"log_bucket_pattern": "logs-{account}"}, "log_bucket_pattern must hold"),
    ({"log_bucket_pattern": "Logs-{account}-{region}"}, "log_bucket_pattern must hold"),
    ({"regions": ["us-east-1", "eu-west-1x"]}, "not the name of a standard AWS region"),
]


@pytest.mark.parametrize("values,words", BAD)
def test_bad_region_settings_are_refused_in_plain_words(values, words):
    with pytest.raises(SettingsError, match=words):
        from_dict(values)


@pytest.mark.parametrize("bucket", ["logs.example-x", "a.b.c", "abc", "a" * 63, "s3-access-logs-111122223333-us-east-1"])
def test_good_log_bucket_names_are_kept(bucket):
    s = from_dict({"regions": ["us-east-1"], "access_log_buckets": {"us-east-1": bucket}})
    assert rows(s)["us-east-1"]["access_log_bucket"] == bucket


def test_good_key_shapes_are_kept():
    for arn in (key("us-east-1"), f"arn:aws:kms:us-east-1:{DOC}:key/1234abcd-12ab-34cd-56ef-1234567890ab",
                f"arn:aws:kms:us-east-1:{DOC}:alias/team/data_1"):
        assert rows(from_dict({"kms_keys": {"us-east-1": arn}}))["us-east-1"]["kms_key"] == arn


# ------------------------------------------------------------ setup's regions and log bucket names

def test_setup_regions_and_log_bucket_names():
    s = from_dict({"regions": ["us-east-1", "eu-west-1", "*"]})
    assert regions_of(s) == ["us-east-1", "eu-west-1"]
    assert log_bucket_name(s, DOC, "eu-west-1") == f"s3-access-logs-{DOC}-eu-west-1"
    s = from_dict({"log_bucket_pattern": "logs-{region}-{account}"})
    assert log_bucket_name(s, DOC, "us-east-1") == f"logs-us-east-1-{DOC}"
    s = from_dict({"account_regional_names": True})
    assert log_bucket_name(s, DOC, "us-east-1") == f"s3-access-logs-{DOC}-us-east-1-an"


# ------------------------------------------------------------ the Regions page

def test_regions_page_rows(sample):
    doc = page(sample, regions=("us-east-1", "eu-west-1", "*"), kms_keys={"eu-west-1": key("eu-west-1")},
               access_log_buckets={"us-east-1": "logs-us", "ca-central-1": "logs-ca"})
    assert doc["kind"] == "list" and doc["title"] == "Regions" and doc["example"] is True
    by = {r["key"]: r for r in doc["rows"]}
    assert list(by) == ["us-east-1", "eu-west-1", "ca-central-1", ANY_REGION]
    assert by["us-east-1"]["title"] == "us-east-1" and "(default)" in by["us-east-1"]["line"]
    assert by["us-east-1"]["tone"] == "attention" and by["us-east-1"]["status"] == "1 bucket no longer matches your rules"
    assert by["us-east-1"]["details"] == "Encryption key (KMS): none; log bucket: logs-us"
    assert by["eu-west-1"]["line"] == "Can make: public, internal, confidential, restricted"
    assert by["eu-west-1"]["details"] == f"Encryption key (KMS): {key('eu-west-1')}; log bucket: none"
    assert by[ANY_REGION]["title"] == "Any other standard AWS region"
    assert by[ANY_REGION]["line"] == "Can make: public, internal" and by[ANY_REGION]["rich"]["figures"][0]["value"] == "0" and by[ANY_REGION]["status"] == "Ready"


def test_regions_page_existing_only_and_nothing_to_make(sample):
    doc = page(sample, regions=("us-east-1",), kms_everywhere=True, kms_keys={"eu-west-1": key("eu-west-1")},
               access_log_buckets={})
    by = {r["key"]: r for r in doc["rows"]}
    assert by["eu-west-1"]["status"] == "In sync" and "(existing buckets only)" in by["eu-west-1"]["line"]
    # A region open to new buckets where nothing can be made asks for attention, not a green tick.
    assert by["us-east-1"]["tone"] == "attention"
    assert "Can make: nothing yet: every sensitivity level needs your own encryption key there" in by["us-east-1"]["line"]
    assert "(default)" in by["us-east-1"]["line"]


def test_regions_page_lists_a_doubled_region_once(sample):
    doc = page(sample, regions=("eu-west-1", "eu-west-1"), kms_keys={}, access_log_buckets={})
    assert [r["key"] for r in doc["rows"]] == ["eu-west-1"]


def test_sample_regions_page_has_keys_and_log_buckets(sample):
    doc = page(sample)
    assert [r["key"] for r in doc["rows"]] == ["us-east-1", "eu-west-1"]
    assert [r["status"] for r in doc["rows"]] == ["1 bucket no longer matches your rules", "In sync"]
    assert all("Encryption key (KMS): arn:aws:kms:" in r["details"] for r in doc["rows"])
    assert all("log bucket: none" not in r["details"] for r in doc["rows"])


# ------------------------------------------------------------ tw-s3 regions

def test_cli_regions_text_and_json(no_aws, tmp_path):
    text = ('regions = ["us-east-1", "*"]\nkms_everywhere = true\n'
            '[access_log_buckets]\n"us-east-1" = "logs-us"\n')
    code, out = cli(text, tmp_path)
    assert code == EXIT_OK
    assert out.splitlines()[:5] == [
        "us-east-1 (default)", "  KMS key: none", "  access logs: logs-us",
        "  can make: nothing yet (every sensitivity needs a KMS key here, and none is set up)",
        "any other commercial region"]
    assert "  access logs: off (no log bucket named)" in out
    code, out = cli(text, tmp_path, "--json")
    doc = json.loads(out)["regions"]
    assert code == EXIT_OK and [r["region"] for r in doc] == ["us-east-1", ANY_REGION]
    assert doc[0]["sensitivities"] == [] and doc[0]["access_log_bucket"] == "logs-us"


def test_cli_refuses_bad_region_settings(no_aws, tmp_path):
    code, out = cli('regions = ["us-east-1"]\n[access_log_buckets]\n"us-east-1" = "logs..x"\n', tmp_path)
    assert code != EXIT_OK


# ------------------------------------------------------------ Settings > S3 > Regions

class St:
    def __init__(self):
        self.d = {}

    def _read(self, name):
        return self.d.get(name)

    def _write(self, name, value):
        self.d[name] = value


def test_settings_save_regions_refusals(tmp_path):
    s = from_dict({"state_dir": str(tmp_path)})
    for values, words in (({"regions": ["us-east-1", "us-east-1"]}, "each item once"),
                          ({"regions": ["*", "us-east-1"]}, "first"),
                          ({"regions": ["Mars-1"]}, "standard AWS region")):
        with pytest.raises(PlanRefused) as e:
            CS.save(s, St(), {"section": "regions", "values": values}, PERSON)
        assert words in json.dumps(e.value.problems), values


def test_settings_regions_line_names_each_region_without_a_log_bucket_once():
    s = from_dict({"regions": ["us-east-1", "eu-west-1", "us-east-1", "*"],
                   "access_log_buckets": {"eu-west-1": "logs-eu"}})
    by = {line["label"]: line for line in CS.status_lines(s, St(), sample=True)}
    assert by["Regions"]["tone"] == "attention"
    assert "for us-east-1. To make one, run tw-s3 setup --log-buckets" in by["Regions"]["line"]
    s = from_dict({"regions": ["us-east-1", "*"], "access_log_buckets": {"us-east-1": "logs-us"}})
    assert "Regions" not in {line["label"] for line in CS.status_lines(s, St(), sample=True)}
