"""S3 Express One Zone directory buckets at the edges: zone IDs and their
regions, names and the 63-character limit, the KMS key, lifecycle words, sessions never opened, apply refusals,
the regional check and deletion. Offline, made-up account and stand-ins only."""
from dataclasses import replace
import io
import json
from pathlib import Path
import re

import pytest
from botocore.session import get_session
from botocore.validate import validate_parameters
from tidewater_toolkit.serve import NotFound, Person

from tidewater_s3 import cli, express
from tidewater_s3.apply import apply_plan
from tidewater_s3.aws import ALLOWED
from tidewater_s3.check import check
from tidewater_s3.plan import Call, Plan
from tidewater_s3.recipe import BucketRequest, PlanRefused, build_plan
from tidewater_s3.sample import Sample, SampleError
from tidewater_s3.settings import Settings
from tidewater_s3.setup import role_policy
from tidewater_s3.web import BucketsTool

ME = Person("sam-rivera", "Sam", ("admin",))
REQ = BucketRequest("example", "cache", "dev", "internal", 30, "us-east-1")
KEY = "arn:aws:kms:us-east-1:111122223333:key/1234abcd-12ab-34cd-56ef-1234567890ab"
SAMPLE = "example-cache--use1-az4--x-s3"
STILL_HELD = ("The bucket still holds files or unfinished uploads, so it was not deleted. Nothing was changed. This version "
              "cannot empty a high-speed bucket: remove its files first, then plan the delete again.")
MODEL = get_session().get_service_model("s3")


def _plain(rows):
    """Error rows without the request ID and time AWS's answer gave them (test_request_id_errors.py checks those)."""
    return [{k: v for k, v in row.items() if k not in ("details", "support")} for row in rows]



@pytest.fixture
def sm(tmp_path, monkeypatch):
    import boto3

    def no_session(*a, **k):
        raise AssertionError("sample mode made a boto3 session")
    monkeypatch.setattr(boto3, "Session", no_session)
    monkeypatch.setattr(boto3, "client", no_session)
    s = Sample(Settings(), folder=tmp_path / "state")
    yield s
    s.close()


def plan(req=REQ, settings=None, **kw):
    settings = settings or Settings(regions=("us-east-1", "eu-west-1", "ap-northeast-1", "us-west-2", "eu-central-1",
                                             "ap-south-1", "ap-southeast-2", "ca-central-1"))
    return build_plan(req, settings, **{"chosen_name": "example-test", "kind": "express", "zone": "use1-az4", **kw})


def refused(match="", **kw):
    with pytest.raises(PlanRefused, match=match or None) as e:
        plan(**kw)
    return str(e.value)


def acct(sm):
    return sm.aws.account_id()


def run(sm, p, confirm=None, target_for="default", settings="default"):
    p = Plan.from_dict(json.loads(json.dumps(p.to_dict())), check_sum=False)
    return apply_plan(p, sm.aws.s3(p.region), acct(sm), confirm=confirm,
                      settings=sm.settings if settings == "default" else settings,
                      target_for=sm.aws.client if target_for == "default" else target_for)


def made(sm, **kw):
    p = plan(settings=sm.settings, **kw)
    assert run(sm, p).ok
    return p


def entries(sm, **kw):
    aws = sm.aws
    found = check(aws.s3, acct(sm), sm.settings, control_for=lambda r: aws.client("s3control", r), **kw)
    return {b["bucket"]: b for b in found.buckets if b.get("kind") == "express"}, found


# ------------------------------------------------------------ zones


@pytest.mark.parametrize("region,zone", [
    ("us-east-1", "use1-az4"), ("us-east-1", "use1-az6"), ("us-west-2", "usw2-az1"), ("eu-west-1", "euw1-az3"),
    ("eu-central-1", "euc1-az2"), ("ap-northeast-1", "apne1-az4"), ("ap-south-1", "aps1-az1"),
    ("ap-southeast-2", "apse2-az1"), ("ca-central-1", "cac1-az1"), ("us-east-1", "use1-az12")])
def test_zone_ids_of_the_bucket_region_are_taken(region, zone):
    p = plan(replace(REQ, region=region), zone=zone)
    assert p.bucket == f"example-test--{zone}--x-s3" and p.request["zone"] == zone and p.region == region
    config = p.calls[0].parameters["CreateBucketConfiguration"]
    assert config["Location"] == {"Type": "AvailabilityZone", "Name": zone}
    assert config["Bucket"] == {"Type": "Directory", "DataRedundancy": "SingleAvailabilityZone"}
    assert f"arn:aws:s3express:{region}:" in p.calls[1].parameters["Policy"]


@pytest.mark.parametrize("region,prefix", [("us-east-1", "use1"), ("ap-northeast-3", "apne3"),
                                           ("us-gov-west-1", "usgw1"), ("eu-south-2", "eus2"), ("il-central-1", "ilc1"),
                                           ("us-iso-east-1", None), ("local", None), ("us-east-x", None)])
def test_zone_prefix_of_a_region(region, prefix):
    assert express.zone_prefix(region) == prefix
    if prefix is None:   # a region whose words are not known: any well-formed zone ID is taken
        assert express.zone_problem("usie1-az1", region) == ""


@pytest.mark.parametrize("zone", ["", "USE1-AZ4", " use1-az4", "use1-az4 ", "use1-az4\n", "use1-az0", "use1-az",
                                  "use1az4", "us-east-1a", "use1-az04", "u1-az4", "use-az4", "use1-az4--x-s3",
                                  "use1-az4/../x", "ｕse1-az4", "use1-az٤"])
def test_bad_zone_ids_are_refused_in_words(zone):
    words = refused(zone=zone)
    assert "zone ID, such as use1-az4." in words
    assert ("Enter the data center's zone ID" in words) is (zone == "")
    assert ("A name like us-east-1a is not the ID." in words) is (zone == "us-east-1a")


# AWS's own list, "S3 Express One Zone Availability Zones and Regions", read 2026-12-25.
LISTED = """use1-az4 use1-az5 use1-az6 use2-az1 use2-az2 usw1-az1 usw2-az1 usw2-az3 usw2-az4 ape1-az1 aps2-az2 apse3-az1 apse4-az2
aps1-az1 aps1-az3 apne3-az3 apne2-az3 apse1-az1 apse2-az1 apse7-az1 apne1-az1 apne1-az4 euc1-az1 euc1-az2 euw1-az1 euw1-az3
euw2-az1 eus1-az3 euw3-az1 eun1-az1 eun1-az2 eun1-az3 ilc1-az1 cac1-az1 sae1-az1 afs1-az1""".split()


@pytest.mark.parametrize("region", sorted(express.ZONES))
def test_the_example_in_the_words_is_a_zone_aws_lists(region):
    example = express.zone_example(region)
    assert example in LISTED and set(express.ZONES[region]) <= set(LISTED)
    assert example.split("-")[0] == express.zone_prefix(region)
    assert all(express.zone_problem(zone, region) == "" for zone in express.ZONES[region])
    other = "euw1-az1" if region != "eu-west-1" else "use1-az4"
    assert express.zone_problem(other, region) == (
        f"{other} is not a zone of {region}. Enter one of its zone IDs, such as {example}.")
    assert express.zone_problem("", region) == f"Enter the data center's zone ID, such as {example}."


def test_the_zone_table_is_all_of_awss_list_and_refuses_nothing():
    assert sorted(z for zones in express.ZONES.values() for z in zones) == sorted(LISTED)
    assert express.zone_example("us-east-1") == "use1-az4"
    assert express.zone_problem("use1-az1", "us-east-1") == ""      # AWS adds zones: one that is not listed is not refused
    assert express.zone_problem("", "eu-south-2") == "Enter the data center's zone ID."
    assert express.zone_problem("x", "eu-south-2") == "Enter a zone ID."
    assert express.zone_problem("use1-az4", "eu-south-2") == "use1-az4 is not a zone of eu-south-2. Enter one of its zone IDs."


def test_no_text_suggests_a_zone_without_high_speed_buckets():
    root = Path(express.__file__).parent
    for path in [*root.rglob("*.py"), root.parents[1] / "docs" / "errors.md"]:
        assert "use1-az1" not in path.read_text(encoding="utf-8"), path


@pytest.mark.parametrize("zone", [None, 4, ["use1-az4"], {"Name": "use1-az4"}])
def test_a_zone_that_is_not_text_is_refused_not_a_crash(zone):
    assert "zone ID, such as use1-az4." in refused(zone=zone)


@pytest.mark.parametrize("region,zone", [("us-east-1", "euw1-az1"), ("us-east-1", "use2-az1"),
                                         ("us-west-2", "usw1-az1"), ("ap-northeast-1", "apse1-az1"),
                                         ("eu-west-1", "euc1-az1")])
def test_a_zone_of_another_region_is_refused_naming_both(region, zone):
    words = refused(req=replace(REQ, region=region), zone=zone)
    assert zone in words and region in words and f"such as {express.zone_example(region)}." in words


def test_a_zone_needs_express_and_express_needs_a_zone():
    assert "Choose express for a zone" in refused(kind="general")
    assert "Choose express for a zone" in refused(kind="Express")
    assert "Enter the data center's zone ID" in refused(zone="")


# ------------------------------------------------------------ names


def test_the_zone_suffix_counts_toward_63_characters():
    longest = 63 - len("--use1-az4--x-s3")
    assert len(plan(chosen_name="a" * longest).bucket) == 63
    words = refused(chosen_name="a" * (longest + 1))
    assert "--use1-az4--x-s3 counts toward 63" in words
    # a longer zone ID leaves less room for the name
    assert refused(req=replace(REQ, region="ap-northeast-1"), zone="apne1-az4", chosen_name="a" * longest)


@pytest.mark.parametrize("name,why", [("my.cache", "lowercase letters, digits and hyphens"),
                                      ("my--cache", "two hyphens"), ("xn--cache", "two hyphens"),
                                      ("Cache", "lowercase"), ("cache-", "lowercase"), ("-cache", "lowercase"),
                                      ("sthree-cache", "S3 keeps for itself"),
                                      ("cache--use1-az4--x-s3", "two hyphens"), ("ab", "3 to 63 characters")])
def test_bad_base_names_are_refused(name, why):
    assert why in refused(chosen_name=name)


def test_reserved_names_are_refused_with_their_own_reason():
    s = Settings(reserved_names=("example-test--use1-az4--x-s3",))
    words = refused(settings=s)
    assert "kept back in the settings" in words and "shorter" not in words
    assert "kept back" in refused(settings=Settings(reserved_names=("example-test",)))


def test_suggested_names_get_the_zone_suffix_and_never_the_regional_one():
    p = plan(chosen_name="", code="ab12")
    assert p.bucket == "example-dev-use1-ab12--use1-az4--x-s3"
    regional = plan(settings=Settings(account_regional_names=True), chosen_name="example-test")
    assert regional.bucket == "example-test--use1-az4--x-s3"
    account = plan(account_id="111122223333", settings=Settings(account_regional_names=True))
    assert "-an" not in account.bucket and "111122223333" in account.calls[1].parameters["Policy"]


# ------------------------------------------------------------ the KMS key


@pytest.mark.parametrize("key", ["alias/cache", "arn:aws:kms:us-east-1:111122223333:alias/cache",
                                 "1234abcd-12ab-34cd-56ef-1234567890ab", "arn:aws:kms:us-east-1:1111:key/x",
                                 "arn:aws:kms:us-east-1:111122223333:key/", "arn:aws:s3:::cache"])
def test_a_kms_key_must_be_a_key_arn(key):
    s = Settings(kms_keys={"us-east-1": key})
    assert "This version cannot make a high-speed bucket with your own encryption key." in refused(req=replace(REQ, sensitivity="restricted"), settings=s)


def test_a_kms_key_in_another_region_is_refused():
    s = Settings(kms_keys={"us-east-1": KEY.replace("us-east-1", "eu-west-1")})
    words = refused(req=replace(REQ, sensitivity="restricted"), settings=s)
    assert "key in us-east-1" in words


def test_a_kms_key_arn_is_written_with_bucket_keys_on():
    p = plan(replace(REQ, sensitivity="restricted"), Settings(kms_keys={"us-east-1": KEY}))
    rule = p.calls[2].parameters["ServerSideEncryptionConfiguration"]["Rules"][0]
    assert rule == {"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "aws:kms", "KMSMasterKeyID": KEY},
                    "BucketKeyEnabled": True}
    assert p.calls[2].purpose == "Set aws:kms encryption"
    assert plan().calls[2].purpose == "Set AES256 encryption"


# ------------------------------------------------------------ lifecycle and words


def test_lifecycle_has_no_version_rules_and_reads_in_plain_days():
    p = plan(replace(REQ, retention_days=1, upload_days=1, folders=("temp=1",)))
    assert p.calls[3].purpose == "Expire objects after 1 day and abort unfinished uploads after 1 day, temp/ expires after 1 day"
    p = plan(replace(REQ, retention_days=10, upload_days=1, folders=("temp=1", "logs/x=7")))
    rules = p.calls[3].parameters["LifecycleConfiguration"]["Rules"]
    assert [r["ID"] for r in rules] == ["expire-objects", "abort-unfinished-uploads", "expire-folder:temp/",
                                       "expire-folder:logs/x/"]
    assert not any("Noncurrent" in json.dumps(r) or "ExpiredObjectDeleteMarker" in json.dumps(r) for r in rules)
    assert p.calls[3].purpose == ("Expire objects after 10 days and abort unfinished uploads after 1 day, "
                                  "temp/ expires after 1 day, logs/x/ expires after 7 days")
    assert "1 days" not in json.dumps(p.to_dict())


@pytest.mark.parametrize("change", [{"old_version_days": 5}, {"object_lock": "governance", "lock_days": 1},
                                    {"transitions": ("standard-ia=30",)}])
def test_versions_lock_and_moves_are_refused(change):
    with pytest.raises(PlanRefused):
        plan(replace(REQ, **change))


def test_the_storage_price_note_follows_the_setting():
    assert plan().notes[-1] == "Storing 100 GB costs about $11 a month, plus requests and transfer."


@pytest.mark.parametrize("cents,shown", [(0, "$0.00"), (7, "$0.07"), (999, "$9.99"), (1000, "$10"), (1049, "$10"), (1050, "$11"),
                                         (1150, "$12"), (100_000, "$1,000")])
def test_the_storage_price_is_whole_dollars_from_ten_up(cents, shown):
    note = plan(settings=Settings(express_cents_per_hundred_gb=cents)).notes[-1]
    assert note == f"Storing 100 GB costs about {shown} a month, plus requests and transfer."


@pytest.mark.parametrize("region,zone,shown", [("us-east-1", "use1-az4", "$11"), ("ap-northeast-1", "apne1-az1", "$12"),
                                               ("us-west-1", "usw1-az1", "$13"), ("eu-west-2", "euw2-az1", "$12"),
                                               ("sa-east-1", "sae1-az1", "$19"), ("mx-central-1", "mxc1-az1", "$11")])
def test_the_storage_price_is_the_regions_unless_the_setting_was_changed(region, zone, shown):
    def note(**own):
        return plan(replace(REQ, region=region), Settings(regions=(region,), **own), zone=zone).notes[-1]
    assert note() == f"Storing 100 GB costs about {shown} a month, plus requests and transfer."
    assert "about $9.00 a month" in note(express_cents_per_hundred_gb=900)


def test_express_needs_its_region_listed_not_star():
    assert "List the region explicitly" in refused(settings=Settings(regions=("*",)))


def test_network_only_sensitivities_cannot_be_express():
    assert "network-only" in refused(settings=Settings(network_default={"internal": "vpce:vpce-01234567"}))


@pytest.mark.parametrize("zone,region,sensitivity", [("use1-az4", "us-east-1", "internal"),
                                                     ("euw1-az2", "eu-west-1", "restricted")])
def test_every_call_is_allowed_and_valid_for_the_sdk(zone, region, sensitivity):
    s = Settings(regions=(region,), kms_keys={region: KEY.replace("us-east-1", region)})
    p = plan(replace(REQ, region=region, sensitivity=sensitivity, folders=("temp=2",)), s, zone=zone,
             own_tags={"Team": "cache"}, account_id="111122223333")
    assert [c.operation for c in p.calls] == ["CreateBucket", "PutBucketPolicy", "PutBucketEncryption",
                                              "PutBucketLifecycleConfiguration"]
    for call in p.calls:
        assert call.service == "s3" and call.operation in ALLOWED["s3"]
        assert "ExpectedBucketOwner" not in call.parameters
        validate_parameters(call.parameters, MODEL.operation_model(call.operation).input_shape)
    tags = p.calls[0].parameters["CreateBucketConfiguration"]["Tags"]
    assert {"Key": "Team", "Value": "cache"} in tags and tags == sorted(tags, key=lambda t: t["Key"])


# ------------------------------------------------------------ sessions: never opened


def test_no_session_or_object_call_is_allowed_or_granted():
    assert "CreateSession" not in ALLOWED["s3"]
    rules = role_policy()["Statement"]
    allowed = json.dumps([st for st in rules if st["Effect"] == "Allow"])
    for action in ("s3express:CreateSession", "s3express:*\"", "s3express:PutObject", "s3express:GetObject"):
        assert action not in allowed
    assert not any(op in ALLOWED["s3"] for op in ("GetObject", "PutObject", "DeleteObject", "DeleteObjects"))


@pytest.mark.parametrize("settings", [None, Settings(access_log_buckets={"us-east-1": "example-logs"})])
def test_the_role_is_refused_a_session_on_every_bucket(settings):
    never = next(st for st in role_policy(settings)["Statement"] if st.get("Sid") == "NeverObjectsOrAcls")
    assert never["Effect"] == "Deny" and never["Resource"] == "*" and "s3express:CreateSession" in never["Action"]


# Every S3 call the tool's role makes for a directory bucket (express.py, apply._express).
CONTROL_CALLS = ("ListDirectoryBuckets", "CreateBucket", "DeleteBucket", "GetBucketPolicy", "PutBucketPolicy",
                 "GetBucketEncryption", "PutBucketEncryption", "GetBucketLifecycleConfiguration",
                 "PutBucketLifecycleConfiguration")


def test_no_call_on_a_directory_bucket_needs_a_session():
    # AWS's own model marks the calls that go to the regional control address; every other one opens a session first.
    for name in CONTROL_CALLS:
        marks = {p.name: p.value for p in MODEL.operation_model(name).static_context_parameters}
        assert marks.get("UseS3ExpressControlEndpoint") is True, name
    source = Path(express.__file__).read_text()
    made = set(re.findall(r"client\.([a-z_]+)\(", source))
    assert made == {"list_directory_buckets", "get_bucket_encryption", "get_bucket_policy", "get_bucket_lifecycle_configuration"}
    assert set(re.findall(r'Call\("([A-Za-z]+)"', source)) <= set(CONTROL_CALLS)


def test_a_plan_with_a_session_call_is_refused_before_any_call(sm):
    p = plan(settings=sm.settings)
    session = Call("CreateSession", {"Bucket": p.bucket, "SessionMode": "ReadWrite"}, "open a session")
    assert run(sm, replace(p, calls=(*p.calls, session))).status == "refused"
    general = build_plan(REQ, sm.settings, chosen_name="example-general")
    result = run(sm, replace(general, calls=(*general.calls, session)))
    assert result.status == "refused" and "own Express plan" in result.message
    assert p.bucket not in sm.aws.world.buckets and "example-general" not in sm.aws.world.buckets
    delete = express.delete_plan(sm.aws, acct(sm), sm.settings, SAMPLE)
    assert run(sm, replace(delete, calls=(session,)), SAMPLE).status == "refused"
    assert SAMPLE in sm.aws.world.buckets


# ------------------------------------------------------------ apply refusals


def test_apply_needs_the_control_client_and_settings(sm):
    p = plan(settings=sm.settings)
    assert run(sm, p, target_for=None).status == "refused"
    assert run(sm, p, settings=None).status == "refused"
    assert run(sm, replace(p, request={**p.request, "kind": "general"})).status == "refused"
    assert run(sm, replace(p, action="change")).status == "refused"
    assert p.bucket not in sm.aws.world.buckets


@pytest.mark.parametrize("tamper", [
    lambda p: replace(p, expected={**p.expected, "tags": {}}),
    lambda p: replace(p, calls=p.calls[:-1]),
    lambda p: replace(p, calls=(*p.calls, p.calls[-1])),
    lambda p: replace(p, calls=(replace(p.calls[0], service="s3control"), *p.calls[1:])),
    lambda p: replace(p, calls=(p.calls[0], replace(p.calls[1], parameters={**p.calls[1].parameters, "Policy": "{}"}),
                                *p.calls[2:])),
    lambda p: replace(p, region="eu-west-1"),
    lambda p: replace(p, bucket="other--use1-az4--x-s3"),
    lambda p: replace(p, request={**p.request, "zone": "use1-az6"}),
    lambda p: replace(p, request={**p.request, "zone": None}),
    lambda p: replace(p, request={**p.request, "zone": "euw1-az1"}),
])
def test_a_changed_create_plan_is_refused(sm, tamper):
    p = plan(settings=sm.settings)
    result = run(sm, tamper(p))
    assert result.status == "refused" and not result.calls
    assert not any(n.startswith("example-test") or n.startswith("other") for n in sm.aws.world.buckets)


def test_an_existing_name_is_refused_with_no_calls(sm):
    p = made(sm)
    result = run(sm, p)
    assert result.status == "refused" and "already exists" in result.message and not result.calls


def test_a_failed_call_stops_and_says_which(sm):
    p = plan(settings=sm.settings)

    def no(self, **kw):
        raise SampleError("AccessDenied")
    real = sm.aws.s3

    class Denies:
        def __init__(self, c):
            self.c = c

        def __getattr__(self, name):
            if name == "put_bucket_encryption":
                return no.__get__(self)
            return getattr(self.c, name)
    result = apply_plan(Plan.from_dict(p.to_dict()), Denies(real(p.region)), acct(sm), settings=sm.settings,
                        target_for=sm.aws.client)
    assert result.status == "failed" and "missing a permission" in result.message and "No further changes" in result.message
    assert [c["operation"] for c in result.calls][-1] == "PutBucketEncryption"


def test_a_read_back_failure_is_said_not_raised(sm):
    p = plan(settings=sm.settings)

    def target(service, region):
        c = sm.aws.client(service, region)
        if service != "s3control":
            return c

        class Broken:
            calls = 0

            def list_tags_for_resource(self, **kw):
                raise SampleError("ThrottlingException")
        return Broken()
    result = run(sm, p, target_for=target)
    assert result.status == "failed" and "Could not verify the directory bucket" in result.message


def test_drift_right_after_create_reads_differs(sm):
    p = plan(settings=sm.settings)
    real = sm.aws.s3

    class Loses:
        def __init__(self, c):
            self.c = c

        def __getattr__(self, name):
            if name == "put_bucket_lifecycle_configuration":
                return lambda **kw: {}
            return getattr(self.c, name)
    result = apply_plan(Plan.from_dict(p.to_dict()), Loses(real(p.region)), acct(sm), settings=sm.settings,
                        target_for=sm.aws.client)
    assert result.status == "differs" and "differs from plan" in result.message
    assert any(d["setting"] == "lifecycle" for d in result.differences)


# ------------------------------------------------------------ the regional check


def test_the_sample_directory_bucket_reads_as_the_recipe_says(sm):
    found, result = entries(sm)
    entry = found[SAMPLE]
    assert entry["status"] == "ok" and entry["zone"] == "use1-az4" and entry["region"] == "us-east-1"
    assert entry["exposure"]["tls_only"] and entry["exposure"]["public_off"] == []
    assert entry["owner"] == "example" and not result.errors


def tag(sm, name, tags):
    sm.aws.world.buckets[name]["config"]["tagging"] = {"TagSet": [{"Key": k, "Value": v} for k, v in tags.items()]}


def sample_tags(sm):
    return {t["Key"]: t["Value"] for t in sm.aws.world.buckets[SAMPLE]["config"]["tagging"]["TagSet"]}


def hand_made(sm, name, region="us-east-1", tags=None):
    sm.aws.world.add(name, region)
    tag(sm, name, tags if tags is not None else sample_tags(sm))


def test_unmanaged_directory_buckets_are_skipped_and_counted(sm):
    _, before = entries(sm)
    hand_made(sm, "hand--use1-az4--x-s3", tags={"Team": "x"})
    found, after = entries(sm)
    assert "hand--use1-az4--x-s3" not in found and after.skipped == before.skipped + 1


@pytest.mark.parametrize("name", ["odd--x-s3", "--use1-az4--x-s3"])
def test_a_managed_name_without_base_and_zone_is_unreadable_not_an_error(sm, name):
    hand_made(sm, name)
    found, result = entries(sm)
    assert found[name]["status"] == "unreadable" and "BASE--ZONE--x-s3" in found[name]["message"]
    assert not result.errors


def test_a_managed_bucket_whose_zone_is_not_of_its_region_is_unreadable(sm):
    hand_made(sm, "example-cache--euw1-az1--x-s3")
    found, _ = entries(sm)
    assert found["example-cache--euw1-az1--x-s3"]["status"] == "unreadable"
    assert "not a zone of us-east-1" in found["example-cache--euw1-az1--x-s3"]["message"]


def test_incomplete_tags_are_unreadable(sm):
    tags = sample_tags(sm)
    del tags["RetentionDays"]
    tag(sm, SAMPLE, tags)
    found, _ = entries(sm)
    assert found[SAMPLE]["status"] == "unreadable"


def test_own_tags_do_not_count_as_drift(sm):
    tag(sm, SAMPLE, {**sample_tags(sm), "Team": "cache"})
    found, _ = entries(sm)
    assert found[SAMPLE]["status"] == "ok"


def test_a_missing_policy_or_lifecycle_differs_and_is_not_tls_only(sm):
    cfg = sm.aws.world.buckets[SAMPLE]["config"]
    cfg.pop("policy")
    found, _ = entries(sm)
    assert found[SAMPLE]["status"] == "differs" and not found[SAMPLE]["exposure"]["tls_only"]
    assert "policy" in {d["setting"] for d in found[SAMPLE]["differences"]}
    cfg.pop("lifecycle")
    found, _ = entries(sm)
    assert {"policy", "lifecycle"} <= {d["setting"] for d in found[SAMPLE]["differences"]}


def test_encryption_without_a_default_differs_not_a_crash(sm):
    sm.aws.world.buckets[SAMPLE]["config"]["encryption"] = {"Rules": [{"BucketKeyEnabled": True}]}
    found, result = entries(sm)
    assert found[SAMPLE]["status"] == "differs" and not result.errors
    assert "encryption" in {d["setting"] for d in found[SAMPLE]["differences"]}


def test_a_tag_read_failure_is_one_error_for_that_bucket(sm):
    aws = sm.aws

    class Denied:
        def list_tags_for_resource(self, **kw):
            raise SampleError("AccessDenied")
    result = check(aws.s3, acct(sm), sm.settings, control_for=lambda r: Denied())
    assert {"bucket": SAMPLE, "region": "us-east-1", "error": "AccessDenied"} in _plain(result.errors)


@pytest.mark.parametrize("method", ["get_bucket_policy", "get_bucket_lifecycle_configuration"])
def test_a_policy_or_lifecycle_read_refused_is_an_error_not_a_difference(sm, method):
    aws = sm.aws

    class Denies:
        def __init__(self, c):
            self.c = c

        def __getattr__(self, name):
            if name == method:
                def no(**kw):
                    raise SampleError("AccessDenied")
                return no
            return getattr(self.c, name)
    result = check(lambda r: Denies(aws.s3(r)), acct(sm), sm.settings,
                   control_for=lambda r: aws.client("s3control", r))
    assert {"bucket": SAMPLE, "region": "us-east-1", "error": "AccessDenied"} in _plain(result.errors)
    assert SAMPLE not in {b["bucket"] for b in result.buckets}


def test_a_repeated_listing_page_stops_with_an_error():
    class Loop:
        def list_directory_buckets(self, **kw):
            return {"Buckets": [{"Name": "a--use1-az4--x-s3"}], "ContinuationToken": "same"}
    with pytest.raises(ValueError, match="Repeated"):
        list(express.names(Loop()))


def test_many_listing_pages_are_all_read():
    class Pages:
        def list_directory_buckets(self, **kw):
            n = int(kw.get("ContinuationToken", "0"))
            more = {"ContinuationToken": str(n + 1)} if n < 9 else {}
            return {"Buckets": [{"Name": f"b{n}-{i}--use1-az4--x-s3"} for i in range(3)], **more}
    assert len(list(express.names(Pages()))) == 30


def test_an_empty_listing_page_has_no_buckets():
    class Empty:
        def list_directory_buckets(self, **kw):
            return {}
    assert list(express.names(Empty())) == []


def test_only_listed_regions_are_read_never_star():
    assert list(express.regions_of(Settings(regions=("*",)))) == []
    assert list(express.regions_of(Settings(regions=("us-east-1", "*", "us-east-1", "eu-west-1")))) == [
        "us-east-1", "eu-west-1"]
    assert list(express.regions_of(Settings(), ("eu-west-1",))) == ["eu-west-1"]


def test_without_the_control_client_directory_buckets_are_not_read(sm):
    result = check(sm.aws.s3, acct(sm), sm.settings)
    assert not any(b.get("kind") == "express" for b in result.buckets)


# ------------------------------------------------------------ deletion


def test_delete_plans_only_the_tools_own_bucket(sm):
    hand_made(sm, "hand--use1-az4--x-s3", tags={"Team": "x"})
    with pytest.raises(PlanRefused, match="not managed by this tool. Delete it in the AWS console"):
        express.delete_plan(sm.aws, acct(sm), sm.settings, "hand--use1-az4--x-s3")
    with pytest.raises(PlanRefused, match="No managed directory bucket"):
        express.delete_plan(sm.aws, acct(sm), sm.settings, "missing--use1-az4--x-s3")


def test_delete_finds_a_bucket_in_the_second_region(sm):
    p = made(sm, req=replace(REQ, region="eu-west-1"), zone="euw1-az1")
    delete = express.delete_plan(sm.aws, acct(sm), sm.settings, p.bucket)
    assert delete.region == "eu-west-1" and delete.action == "delete"
    assert delete.calls == (Call("DeleteBucket", {"Bucket": p.bucket}, delete.calls[0].purpose),)
    assert run(sm, delete, p.bucket).ok and p.bucket not in sm.aws.world.buckets


@pytest.mark.parametrize("confirm", [None, "", "example-cache", SAMPLE.upper(), SAMPLE + " "])
def test_delete_needs_the_full_name_typed_back(sm, confirm):
    delete = express.delete_plan(sm.aws, acct(sm), sm.settings, SAMPLE)
    assert run(sm, delete, confirm).status == "refused" and SAMPLE in sm.aws.world.buckets


@pytest.mark.parametrize("tamper", [
    lambda p: replace(p, calls=(replace(p.calls[0], parameters={"Bucket": p.bucket, "ExpectedBucketOwner": "1"}),)),
    lambda p: replace(p, calls=(replace(p.calls[0], operation="DeleteBucketPolicy"),)),
    lambda p: replace(p, calls=(*p.calls, p.calls[0])),
    lambda p: replace(p, calls=(replace(p.calls[0], service="s3control"),)),
    lambda p: replace(p, before={"tags": {}}),
    lambda p: replace(p, before=None),
])
def test_a_changed_delete_plan_is_refused(sm, tamper):
    delete = express.delete_plan(sm.aws, acct(sm), sm.settings, SAMPLE)
    assert run(sm, tamper(delete), SAMPLE).status == "refused" and SAMPLE in sm.aws.world.buckets


def test_delete_of_a_bucket_with_objects_says_why_and_keeps_it(sm):
    delete = express.delete_plan(sm.aws, acct(sm), sm.settings, SAMPLE)
    sm.aws.world.profiles[SAMPLE]["objects"] = 3
    result = run(sm, delete, SAMPLE)
    assert result.status == "refused" and result.message == STILL_HELD and SAMPLE in sm.aws.world.buckets


# ------------------------------------------------------------ the plan says when S3 last counted files in it

class NoCloudWatch:
    """sm.aws, with a CloudWatch that refuses."""

    def __init__(self, aws):
        self.aws = aws

    def __getattr__(self, name):
        return getattr(self.aws, name)

    def cloudwatch(self, region):
        raise SampleError("AccessDenied", "not allowed")


@pytest.mark.parametrize("files, words", [(3, "3 files on "), (1, "1 file on "), (41250, "41,250 files on ")])
def test_the_delete_plan_says_a_directory_bucket_is_not_empty(sm, files, words):
    sm.aws.world.profiles[SAMPLE]["objects"] = files
    delete = express.delete_plan(sm.aws, acct(sm), sm.settings, SAMPLE)
    assert delete.notes[0].startswith("It is not empty, by S3's last daily count: " + words)
    assert "remove the files first" in delete.notes[0] and "a day or two old" in delete.notes[0]
    assert delete.notes[-1] == "Deletion cannot be undone. Type the full name to confirm."
    # A warning, not a refusal: the count is a day old, and S3 decides at the delete, as before.
    result = run(sm, delete, SAMPLE)
    assert result.status == "refused" and result.message == STILL_HELD and SAMPLE in sm.aws.world.buckets


def test_the_delete_plan_of_an_empty_directory_bucket_says_nothing_of_files(sm):
    p = made(sm)                                   # made today: S3 has no count yet
    for name in (SAMPLE, p.bucket):
        sm.aws.world.profiles.get(name, {}).pop("objects", None)
        delete = express.delete_plan(sm.aws, acct(sm), sm.settings, name)
        assert delete.notes == ("Deletion cannot be undone. Type the full name to confirm.",)
    sm.aws.world.profiles[SAMPLE]["objects"] = 0   # S3 counted none
    assert len(express.delete_plan(sm.aws, acct(sm), sm.settings, SAMPLE).notes) == 1


def test_a_count_that_cannot_be_read_is_said_and_the_plan_stands(sm):
    sm.aws.world.profiles[SAMPLE].pop("objects", None)
    delete = express.delete_plan(NoCloudWatch(sm.aws), acct(sm), sm.settings, SAMPLE)
    assert delete.notes[0] == express.COUNT_UNREAD and len(delete.notes) == 2
    assert run(sm, delete, SAMPLE).ok and SAMPLE not in sm.aws.world.buckets


def test_the_count_is_one_cloudwatch_read_and_opens_no_session(sm, monkeypatch):
    from tidewater_s3 import sample
    asked = []
    real = sample.FakeCloudWatch.get_metric_data

    def counted(self, MetricDataQueries, **kw):
        asked.append(MetricDataQueries)
        return real(self, MetricDataQueries, **kw)
    monkeypatch.setattr(sample.FakeCloudWatch, "get_metric_data", counted)
    sm.aws.world.profiles[SAMPLE]["objects"] = 3
    express.delete_plan(sm.aws, acct(sm), sm.settings, SAMPLE)
    assert len(asked) == 1 and len(asked[0]) == 1
    metric = asked[0][0]["MetricStat"]["Metric"]
    assert metric["MetricName"] == "NumberOfObjects" and {"Name": "BucketName", "Value": SAMPLE} in metric["Dimensions"]


def test_the_command_line_shows_the_count_before_the_name_is_asked(sm, monkeypatch, tmp_path):
    sm.aws.world.profiles[SAMPLE]["objects"] = 3
    code, out, err = cli_run(sm, ["delete", SAMPLE, "--plan-file", str(tmp_path / "plan.json")], monkeypatch)
    assert code == 0 and "It is not empty, by S3's last daily count: 3 files on " in out
    code, out, err = cli_run(sm, ["delete", SAMPLE, "--plan-file", str(tmp_path / "p.json"), "--json"], monkeypatch)
    assert any(n.startswith("It is not empty") for n in json.loads(out)["plan"]["notes"])


# ------------------------------------------------------------ command line and console


def cli_run(sm, argv, monkeypatch):
    monkeypatch.setattr(cli.LAST_GOOD, "load", lambda path=None, **k: (sm.settings, "", []))
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(argv, aws=sm.aws, out=out, err=err, inp=io.StringIO(""))
    return code, out.getvalue(), err.getvalue()


NEW = ["new", "--kind", "express", "--owner", "example", "--retention", "30", "--environment", "dev",
       "--sensitivity", "internal", "--name", "example-cli"]


def test_cli_refuses_a_zone_of_another_region_in_one_line(sm, monkeypatch):
    code, out, err = cli_run(sm, [*NEW, "--zone", "euw1-az1"], monkeypatch)
    assert code != 0 and "not a zone of us-east-1" in out + err and "Traceback" not in out + err


def test_cli_makes_and_deletes_a_directory_bucket(sm, monkeypatch):
    code, out, err = cli_run(sm, [*NEW, "--zone", "use1-az6", "--apply"], monkeypatch)
    name = "example-cli--use1-az6--x-s3"
    assert code == 0 and "verified" in out and name in sm.aws.world.buckets
    code, out, err = cli_run(sm, ["delete", name, "--confirm", name], monkeypatch)
    assert code == 0 and name not in sm.aws.world.buckets
    code, out, err = cli_run(sm, ["delete", name, "--confirm", name], monkeypatch)
    assert code != 0 and "No managed directory bucket" in out + err


def tool(sm):
    t = BucketsTool(sm.settings, sm.aws, sm.state)
    t.sample = True
    return t


def test_the_console_card_of_a_directory_bucket(sm):
    page = tool(sm).page(f"buckets/{SAMPLE}", {}, ME)
    text = json.dumps(page)
    assert "S3 Express One Zone" in text and "use1-az4" in text and "Delete (empty buckets only)" in text
    assert page["details"].endswith(express.NO_EMPTY)          # said before the button is pressed
    with pytest.raises(NotFound):
        tool(sm).page("buckets/nothing--use1-az4--x-s3", {}, ME)


def test_a_refused_delete_of_a_full_bucket_gives_the_console_its_reason(sm):
    # The console shows a refusal's own words; of a failure it shows only "The change did not go through."
    t = tool(sm)
    sm.aws.world.profiles[SAMPLE]["objects"] = 3
    planned = t.plan({"type": "s3_bucket", "action": "delete", "bucket": SAMPLE}, ME)
    assert any("this version cannot empty a high-speed bucket" in n for n in planned["plan"]["notes"])
    answer = t.apply({"plan": planned["plan"], "confirm": SAMPLE}, ME)
    assert answer["status"] == "refused" and answer["result"]["message"].startswith(STILL_HELD)
    assert SAMPLE in sm.aws.world.buckets


def test_another_refusal_of_the_delete_is_still_a_failure(sm, monkeypatch):
    from tidewater_s3 import sample

    def denied(self, **kw):
        raise SampleError("AccessDenied", "not allowed")
    delete = express.delete_plan(sm.aws, acct(sm), sm.settings, SAMPLE)
    monkeypatch.setattr(sample.FakeS3, "delete_bucket", denied)
    assert run(sm, delete, SAMPLE).status == "failed"
