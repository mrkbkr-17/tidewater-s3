"""Tags at S3's limit of 50, keys other tools wrote in odd ways, and AWS's own aws: tags:
a plan is refused before any call, with the count and what to do, or every tag is kept.

Runs on the sample's made-up account, and on Moto in the extra run (TW_S3_TEST_MOTO=1). Offline either way. The sample
refuses a 51st tag as S3 does; Moto does not, and keeps no aws: tags.
"""

import pytest

from tidewater_s3 import tags as T
from tidewater_s3.recipe import BucketRequest, PlanRefused, build_plan
from tidewater_s3.sample import ACCOUNT, FakeS3, SampleError, World
from tidewater_s3.settings import Settings, SettingsError, from_dict

from test_large_copy import MOTO
from test_s3_round_trip import backend  # noqa: F401  (the fixture: Moto, or the sample with no network)
from test_tags_roundtrip import ADOPT, BUCKET, fill, hand  # noqa: F401

SYSTEM = "aws:cloudformation:stack-name"
ACCENT = "cafe" + chr(0x301)        # an e and a separate accent, as macOS writes it
sample_only = pytest.mark.skipif(MOTO, reason="Moto keeps no aws: tags")


def managed(hand, **tags):  # noqa: F811
    hand.set({"Team": "web", **tags})
    hand.tw(*ADOPT, "--apply")


def add_system_tag(hand):  # noqa: F811
    hand.aws.world.buckets[BUCKET]["config"]["tagging"]["TagSet"].append({"Key": SYSTEM, "Value": "made-up"})


# ------------------------------------------------------------ 50 tags

@pytest.mark.parametrize("argv, record", [
    (["grant", BUCKET, "ROLE", "read"], "each grant"), (["limit", BUCKET, "5"], "the size limit"),
    (["network", BUCKET, "only", "--vpce", "vpce-0123456789abcdef0"], "the network rule"),
    (["scan", BUCKET, "on"], "the scan setting"), (["change", BUCKET, "--description", "weekly figures"], "")],
    ids=["grant", "limit", "network", "scan", "description"])
def test_a_plan_that_needs_a_51st_tag_says_how_many_to_remove(hand, argv, record):  # noqa: F811
    if MOTO and argv[0] == "scan":
        pytest.skip("Moto has no GuardDuty plans")
    managed(hand)
    fill(hand, 50)
    account = ACCOUNT if hand.aws else "123456789012"
    words = hand.refused(*[f"arn:aws:iam::{account}:role/reports" if a == "ROLE" else a for a in argv])
    assert "S3 allows 50 tags on a bucket and this would make 51" in words
    assert "remove 1 of the bucket's own tags first (tw-s3 change NAME --remove-tag KEY)" in words
    assert not record or f"({record} is kept in a tag)" in words


def test_the_50th_tag_is_taken_and_a_full_bucket_can_still_change(hand):  # noqa: F811
    managed(hand)
    fill(hand, 49)
    hand.tw("change", BUCKET, "--tag", "last=1", "--apply")
    assert len(hand.tags()) == 50
    hand.tw("change", BUCKET, "--retention", "90", "--apply")
    assert len(hand.tags()) == 50 and hand.tags()["RetentionDays"] == "90"


@sample_only
def test_awss_own_tags_take_no_room(hand):  # noqa: F811
    managed(hand)
    fill(hand, 49)
    add_system_tag(hand)
    hand.tw("change", BUCKET, "--tag", "last=1", "--apply")
    assert len(hand.tags()) == 51 and hand.tags()[SYSTEM] == "made-up"
    assert "would make 51" in hand.refused("change", BUCKET, "--tag", "more=1")


def test_the_stand_in_refuses_a_51st_tag_as_s3_does():
    world = World(ACCOUNT, lambda: None)
    world.add(BUCKET, "us-east-1", created=1)
    s3 = FakeS3(world, "us-east-1")

    def put(n):
        s3.put_bucket_tagging(Bucket=BUCKET, Tagging={"TagSet": [{"Key": f"k{i}", "Value": ""} for i in range(n)]})
    put(50)
    with pytest.raises(SampleError, match="cannot be greater than 50"):
        put(51)


def test_a_new_bucket_whose_settings_alone_pass_50_names_the_setting():
    settings = Settings(extra_tags={f"x{i}": "v" for i in range(50)})
    req = BucketRequest(owner="sales", purpose="crm", environment="dev", sensitivity="internal", retention_days=30,
                        region="us-east-1")
    with pytest.raises(PlanRefused) as e:
        build_plan(req, settings, ACCOUNT, code="a7f3")
    assert "take some out of extra_tags first" in e.value.problems["tags"]


# ------------------------------------------------------------ odd keys

@pytest.mark.parametrize("key", ["Team", "TwMadeUp", ACCENT, " spaces "])
def test_a_tag_another_tool_wrote_can_be_removed_and_undone_exactly(hand, tmp_path, key):  # noqa: F811
    """Undo used to write " spaces " back as "spaces", and to refuse a key it had let go."""
    if MOTO and key == " spaces ":
        pytest.skip("Moto takes the spaces at the ends off")
    managed(hand, **{key: "a b"})
    had = hand.tags()
    assert key in had
    hand.tw("change", BUCKET, "--remove-tag", key, "--apply")
    assert hand.tags() == {k: v for k, v in had.items() if k != key}
    [note] = (tmp_path / "state" / "undo").glob("*-change-*.json")
    hand.tw("undo", str(note), "--apply")
    assert hand.tags() == had


def test_a_key_is_found_as_a_person_types_it():
    assert T.find_key("a", {" a ": ""}) == " a "
    assert T.find_key(T.NAMES.composed(ACCENT), {ACCENT: ""}) == ACCENT
    assert T.find_key("a", {"a": "", " a ": ""}) == "a"
    assert T.find_key("a", {" a": "", "a ": ""}) is None       # two look alike: neither is guessed
    assert T.find_key("A", {"a": ""}) is None


# ------------------------------------------------------------ aws: tags

@pytest.mark.parametrize("key", [SYSTEM, "AWS:made-up", " aws:made-up"])
def test_removing_an_aws_tag_is_refused_with_the_reason(hand, key):  # noqa: F811
    managed(hand)
    assert "cannot be removed: keys starting with aws: are kept by AWS" in hand.refused("change", BUCKET, "--remove-tag", key)


@sample_only
def test_an_aws_tag_stays_through_a_change_and_its_undo(hand, tmp_path):  # noqa: F811
    managed(hand)
    add_system_tag(hand)
    had = hand.tags()
    hand.tw("change", BUCKET, "--remove-tag", "Team", "--tag", "new=1", "--apply")
    assert hand.tags()[SYSTEM] == "made-up"
    [note] = (tmp_path / "state" / "undo").glob("*-change-*.json")
    hand.tw("undo", str(note), "--apply")
    assert hand.tags() == had


@pytest.mark.parametrize("setting", [{"extra_tags": {"aws:x": "1"}}, {"cost_tags": ["AWS:x"]}, {"required_tags": ["aws:x"]},
                                     {"tag_suggestions": ["aws:x"]}], ids=lambda s: next(iter(s)))
def test_settings_say_why_an_aws_key_is_refused(setting):
    with pytest.raises(SettingsError, match="keys starting with aws: are kept by AWS"):
        from_dict(setting)


# ------------------------------------------------------------ the S3-compatible engine
