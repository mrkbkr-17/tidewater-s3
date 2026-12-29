"""AWS's own aws: tags are shown to people and never planned for change, and a tag over S3's limits is refused with the
limit and its own length.

Runs on the sample's made-up account, and on Moto in the extra run (TW_S3_TEST_MOTO=1). Offline either way. Moto refuses
every write that carries an aws: tag, also one the bucket has, so there the tag is put straight into Moto's own store and
only what is read and planned is tested.
"""

import json

import pytest

from tidewater_s3 import systemtags as SYS
from tidewater_s3 import tags as T
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.settings import SettingsError, from_dict

from test_large_copy import MOTO
from test_s3_round_trip import backend  # noqa: F401  (the fixture: Moto, or the sample with no network)
from test_tags import ask, bucket, make_sample, service_for
from test_tags_roundtrip import ADOPT, BUCKET, fill, hand  # noqa: F401

STACK, SCAN = "aws:cloudformation:stack-name", "aws:guardduty:malware-protection-enabled"
AWS_OWN = {STACK: "made-up-stack", SCAN: ""}
SHOWN = f"{STACK} = made-up-stack, {SCAN}"
NOTE = "Tags AWS keeps on this bucket itself stay as they are: "
RARE = chr(0x20BB7)         # a rare Chinese letter: one letter, two as S3 counts
sample_only = pytest.mark.skipif(MOTO, reason="Moto refuses every write that carries an aws: tag")


def managed(hand, **tags):  # noqa: F811
    hand.set({"Team": "web", **tags})
    hand.tw(*ADOPT, "--apply")


def add_aws_tags(hand):  # noqa: F811
    """As AWS does: its tags appear on the bucket without the tool."""
    if hand.aws:
        hand.aws.world.buckets[BUCKET]["config"]["tagging"]["TagSet"] += [{"Key": k, "Value": v} for k, v in AWS_OWN.items()]
        return
    from moto.s3.models import s3_backends
    store = s3_backends["123456789012"]["aws"]
    store.tagger.tag_resource(store.get_bucket(BUCKET).arn, [{"Key": k, "Value": v} for k, v in AWS_OWN.items()])


def planned_tags(plan):
    return [t["Key"] for c in plan["calls"] if c["operation"] == "PutBucketTagging" for t in c["parameters"]["Tagging"]["TagSet"]]


def aws_notes(plan):
    return [n for n in plan["notes"] if n.startswith(NOTE)]


# ------------------------------------------------------------ plans on the command line

@pytest.mark.parametrize("argv", [
    ["change", BUCKET, "--tag", "new=1"], ["change", BUCKET, "--remove-tag", "Team"], ["limit", BUCKET, "5"],
    ["grant", BUCKET, "ROLE", "read"], ["network", BUCKET, "only", "--vpce", "vpce-0123456789abcdef0"],
    ["access-point", BUCKET, "add", "reports"], ["lock", BUCKET]],
    ids=["tag", "remove-tag", "limit", "grant", "network", "access-point", "lock"])
def test_a_plan_names_the_tags_aws_keeps_and_plans_none_of_them(hand, argv):  # noqa: F811
    managed(hand)
    add_aws_tags(hand)
    role = f"arn:aws:iam::{'111122223333' if hand.aws else '123456789012'}:role/reports"
    plan = hand.tw(*[role if a == "ROLE" else a for a in argv])["plan"]
    keys = planned_tags(plan)
    assert keys and not any(SYS.is_system(k) for k in keys)
    assert aws_notes(plan) == [f"{NOTE}{SHOWN}. No one else can change them, and they take none of the 50 tags."]
    for part in ("calls", "expected", "before"):
        assert STACK not in json.dumps(plan.get(part)), part


def test_adopting_names_them_too(hand):  # noqa: F811
    hand.set({"Team": "web"})
    add_aws_tags(hand)
    plan = hand.tw(*ADOPT)["plan"]
    assert aws_notes(plan) and not any(SYS.is_system(k) for k in planned_tags(plan))


def test_no_note_without_such_tags_or_when_the_plan_writes_no_tags(hand):  # noqa: F811
    managed(hand)
    assert not aws_notes(hand.tw("change", BUCKET, "--tag", "new=1")["plan"])
    add_aws_tags(hand)
    plan = hand.tw("cors", BUCKET, "read", "https://app.example.com")["plan"]
    assert plan["calls"] and not aws_notes(plan)


def test_fifty_tags_of_ones_own_fit_beside_awss(hand):  # noqa: F811
    managed(hand)
    fill(hand, 49)
    add_aws_tags(hand)
    plan = hand.tw("change", BUCKET, "--tag", "last=1")["plan"]
    assert len(planned_tags(plan)) == 50 and aws_notes(plan)
    assert "this would make 51" in hand.refused("change", BUCKET, "--tag", "last=1", "--tag", "more=1")


@sample_only
def test_they_are_still_there_after_the_apply(hand):  # noqa: F811
    managed(hand)
    add_aws_tags(hand)
    hand.tw("change", BUCKET, "--tag", "new=1", "--apply")
    now = hand.tags()
    assert now["new"] == "1" and {k: now[k] for k in AWS_OWN} == AWS_OWN


# ------------------------------------------------------------ the console

@pytest.fixture
def console(tmp_path, monkeypatch):
    if MOTO:
        pytest.skip("the console's sample account")
    sm = make_sample(tmp_path, monkeypatch)
    name = bucket(sm, "crm")
    service = service_for(sm)

    def call(method, path, body=None):
        status, doc = ask(service, method, path, body)
        assert status == 200, (path, doc)
        return doc

    def add():
        sm.aws.world.buckets[name]["config"]["tagging"]["TagSet"] += [{"Key": k, "Value": v} for k, v in AWS_OWN.items()]
    yield name, call, add
    sm.close()


def test_the_buckets_page_shows_them_as_awss(console):
    name, call, add = console
    assert "Tags kept by AWS" not in json.dumps(call("GET", f"/v1/pages/buckets/{name}"))
    add()
    page = json.dumps(call("GET", f"/v1/pages/buckets/{name}"))
    assert "Tags kept by AWS" in page and SHOWN in page
    assert "Differs: tag aws:" not in page


def test_the_change_form_names_them_but_has_no_row_for_them(console):
    name, call, add = console
    add()
    form = call("GET", f"/v1/forms/s3_bucket_change?bucket={name}")
    field = next(f for f in form["fields"] if f["key"] == "own_tags")
    assert f"AWS keeps these itself, and they stay: {SHOWN}." in field["help"]
    assert not any(SYS.is_system(r["key"]) for r in field["rows"]) and "aws:" not in field["default"]
    plan = call("POST", "/v1/plan", {"type": "s3_bucket", "action": "change", "bucket": name, "fields": {
        "own_tags": [*field["rows"], {"key": "new", "value": "1"}]}})
    assert not any(SYS.is_system(k) for k in planned_tags(plan["plan"]))
    assert [n for n in plan["notes"] if n.startswith(NOTE)]


# ------------------------------------------------------------ too long, with the limit and the length

@pytest.mark.parametrize("tag, words", [
    ("k" * 129 + "=1", "a key is at most 128 characters and this one has 129"),
    ("ż" * 200 + "=1", "a key is at most 128 characters and this one has 200"),
    ("k=" + "v" * 257, "k: a value is at most 256 characters and this one has 257"),
    ("k=" + RARE * 129, "k: a value is at most 256 characters and this one has 258 (S3 counts a rare letter as two)")],
    ids=["key", "accents", "value", "rare letters"])
def test_a_tag_too_long_is_refused_with_both_numbers(hand, tag, words):  # noqa: F811
    managed(hand)
    assert words in hand.refused("change", BUCKET, "--tag", tag)


def test_the_longest_tags_in_other_scripts_are_taken(hand):  # noqa: F811
    managed(hand)
    long = {"ż" * 128: "ś" * 256, RARE * 64: "日" * 256}
    hand.tw("change", BUCKET, *[a for k, v in long.items() for a in ("--tag", f"{k}={v}")], "--apply")
    now = hand.tags()
    assert {k: now.get(k) for k in long} == long


def test_every_way_in_gives_the_same_words():
    key, value = "k" * 130, "v" * 300
    for wrong, said in (((key, "1"), "has 130"), (("k", value), "has 300")):
        assert said in T.pair_problem(*wrong) and said in T.object_tags_problem([wrong])
        with pytest.raises(PlanRefused, match=said):
            T.check_possible([wrong])


@pytest.mark.parametrize("setting, words", [
    ({"extra_tags": {"k" * 129: "1"}}, "a key is at most 128 characters and this one has 129"),
    ({"extra_tags": {"k": "v" * 257}}, "a value is at most 256 characters and this one has 257"),
    ({"required_tags": ["k" * 140]}, "this one has 140"), ({"cost_tags": ["k" * 129]}, "this one has 129"),
    ({"tag_suggestions": ["k" * 129]}, "this one has 129")], ids=["key", "value", "required", "cost", "suggested"])
def test_settings_give_both_numbers_too(setting, words):
    with pytest.raises(SettingsError, match=words):
        from_dict(setting)
