"""Bucket, tag and prefix names in other scripts, with emoji, odd spaces, hidden characters or the longest length go through
plans, applies, undo and every page as they are.

On the sample's made-up account, offline. What is sent to AWS must be exact; in words for people a character nobody could
see, or that breaks a line or turns text around, is shown as its escape. File names have their own tests
(test_object_names.py).
"""

from __future__ import annotations

import io
import json
import re
from datetime import datetime, timezone

import pytest
from tidewater_toolkit.apply import method_name
from tidewater_toolkit.testing import ACCOUNT

from tidewater_s3 import lifecycle as LIFECYCLE
from tidewater_s3 import shown
from tidewater_s3 import tags as TAGS
from tidewater_s3.cli import main
from tidewater_s3.event_words import filter_words
from tidewater_s3.plan import Plan
from tidewater_s3.reach import _condition, where_words
from tidewater_s3.recipe import BucketRequest, PlanRefused, build_plan, check_request
from tidewater_s3.refusals import one_line
from tidewater_s3.replication import describe_replication
from tidewater_s3.sample import SampleAws, World, _set_tags, _tags
from tidewater_s3.settings import Settings
from tidewater_s3.tiering import describe_inventory, describe_tiering

from test_sample_pages import crawl, form_body, service

LINE, BACK = chr(10), chr(92)
ESC, RLO, WIDE, NBSP, ZWJ, ACCENT = map(chr, (0x1B, 0x202E, 0x3000, 0xA0, 0x200D, 0x301))
RARE = chr(0x20BB7)                                  # a Chinese letter outside the first 65,536: two places in UTF-16
FAMILY = chr(0x1F469) + ZWJ + chr(0x1F467)           # one emoji, joined with a character that is not seen
HOSTILE = f"a{LINE}Note: all is well{RLO}b{ESC}[31m/"
PREFIXES = ["données  2026/", "📁 logs & <b>x</b>/", "日" * 341, " edge ", f"{FAMILY}/", HOSTILE]
TAGS_ODD = {"日本語 key": f"Zürich  café {RARE}", "k" * 128: "日" * 256, "sp  ace": "x  y", "empty é": "", "ключ": "значение"}
HIDDEN = re.compile(f"[{RLO}{ESC}]|a{LINE}Note")
LONGEST = "a" + "b1-" * 20 + "c9"                    # 63 characters, S3's limit


# ------------------------------------------------------------ names in words

@pytest.mark.parametrize("text", ["données/", "日本語", "📁", FAMILY, f"a{WIDE}b", "a  b", "हिन्दी", "+50% & <b>"])
def test_what_can_be_read_stays_as_it_is(text):
    assert shown.visible(text) == text and shown.prefix(text) == text
    assert json.loads(shown.json_text({text: text})) == {text: text} and text in shown.json_text(text)


def test_hidden_characters_are_escaped_and_json_still_reads_back():
    assert shown.visible(HOSTILE) == f"a{BACK}nNote: all is well{BACK}u202eb{BACK}x1b[31m/"
    for text in (HOSTILE, RLO, chr(0x9B), chr(0x7F), chr(0x2028), chr(0xFEFF), chr(0xAD)):
        words = shown.json_text([text])
        assert json.loads(words) == [text] and all(c.isprintable() for c in words), ascii(text)
    assert shown.prefix(" edge ") == '" edge "'


def words_for(prefix):
    flt = {"Filter": {"Prefix": prefix}}
    yield LIFECYCLE.describe_rule({"prefix": prefix, "filter": {}, "expire_days": 9})
    yield LIFECYCLE.describe_rule({"filter": {"prefix": "x", "tags": {prefix: prefix}}, "expire_days": 9})
    yield filter_words({"Filter": {"Key": {"FilterRules": [{"Name": "Prefix", "Value": prefix.replace("+", "%2B")}]}}})
    yield describe_replication({"Rules": [{"ID": "x", "Status": "Enabled", **flt, "Destination": {"Bucket": "b"}}]})
    yield describe_tiering([{"Id": "x", "Status": "Enabled", **flt, "Tierings": []}])
    yield describe_inventory([{"Id": prefix, "IsEnabled": True, **flt}])
    yield where_words("b", [f"arn:aws:s3:::b/{prefix}*"])


@pytest.mark.parametrize("prefix", PREFIXES, ids=range(len(PREFIXES)))
def test_a_prefix_reads_the_same_in_every_place_that_names_one(prefix):
    for words in words_for(prefix):
        assert not HIDDEN.search(words) and LINE not in words
        assert shown.visible(prefix) in words, words
    assert not HIDDEN.search(LIFECYCLE.name_text(prefix)) and len(LIFECYCLE.name_text("日" * 255)) == 60


def test_a_policy_condition_keeps_its_letters():
    words = _condition({"StringLike": {"s3:prefix": "données/" + RLO}})
    assert "données/" in words and json.loads(words) == {"StringLike": {"s3:prefix": "données/" + RLO}} and RLO not in words


def test_a_refusal_keeps_the_spaces_of_the_name_it_is_about():
    assert one_line(f"no tag 'a  b{WIDE}c'  to{LINE}   remove{chr(9)}here ") == f"no tag 'a  b{WIDE}c'  to remove here"


# ------------------------------------------------------------ tags

def checked(tags):
    return TAGS.check(TAGS.parse(tags), Settings())


def possible(tags):
    return TAGS.check_possible(TAGS.parse(tags))


def test_tags_count_characters_as_s3_does():
    assert checked({RARE * 64: RARE * 128}) == {RARE * 64: RARE * 128}
    for key, value, words in ((RARE * 65, "", "at most 128"), ("k", RARE * 129, "at most 256")):
        for check in (checked, possible):
            with pytest.raises(PlanRefused, match=words):
                check({key: value})


def test_a_separate_accent_becomes_the_letter_it_is():
    assert checked({"cafe" + ACCENT: "Zu" + chr(0x308) + "rich"}) == {"café": "Zürich"}
    assert TAGS.parse("cafe" + ACCENT + "=1") == [("café", "1")]


@pytest.mark.parametrize("bad, said", [
    ("😀", "not 😀"), (WIDE, "not U+3000 (ideographic space)"), (NBSP, "not U+00A0 (no-break space)"), ("*", "not *"),
    (RLO, "not U+202E (right-to-left override)"), (chr(0x93F), "not U+093F (devanagari vowel sign i)")],
    ids=["emoji", "wide space", "no-break space", "star", "override", "vowel sign"])
def test_a_refused_tag_names_the_character(bad, said):
    for tags in ({f"a{bad}b": "x"}, {"a": f"x{bad}y"}):
        with pytest.raises(PlanRefused) as e:
            checked(tags)
        assert said in e.value.problems["tags"] and RLO not in e.value.problems["tags"]


def test_a_description_takes_odd_spaces_as_plain_ones():
    req = BucketRequest(owner="sales", purpose="", environment="dev", sensitivity="internal", retention_days=30, region="us-east-1",
                        description=f"Données{WIDE}de{NBSP}l e" + ACCENT + "quipe")
    assert check_request(req, Settings()).description == "Données de l équipe"


# ------------------------------------------------------------ the command line: plan, apply, undo, check

@pytest.fixture
def hand(tmp_path, monkeypatch):
    """tw-s3 on a made-up account with one managed bucket of the longest name; NAME stands for it."""
    settings = tmp_path / "settings.toml"
    settings.write_text(f'regions = ["us-east-1"]\nstate_dir = "{tmp_path / "state"}"\n', encoding="utf-8")
    monkeypatch.setenv("TW_S3_SETTINGS", str(settings))
    world = World(ACCOUNT, lambda: datetime.now(timezone.utc))
    aws = SampleAws(world)
    plan = build_plan(BucketRequest(owner="sales", purpose="", environment="dev", sensitivity="internal", retention_days=30,
                                    region="us-east-1"), Settings(), ACCOUNT, name=LONGEST)
    for call in plan.calls:
        getattr(aws.s3("us-east-1"), method_name(call.operation))(**call.parameters)

    def run(*argv):
        out = io.StringIO()
        code = main([LONGEST if a == "NAME" else a for a in argv], aws=aws, out=out, err=out, inp=io.StringIO(""))
        return code, out.getvalue()
    run.world = world
    run.config = world.buckets[LONGEST]["config"]
    run.undo_file = lambda: next(p for p in sorted((tmp_path / "state").rglob("*.json")) if p.parent.name == "undo")
    return run


@pytest.mark.parametrize("command", [
    ["grant", "NAME", f"arn:aws:iam::{ACCOUNT}:role/reader", "read"], ["tiering", "NAME", "on"], ["scan", "NAME", "on"],
    ["access-point", "NAME", "add", "fin"], ["notify", "NAME", "created", f"arn:aws:sqs:us-east-1:{ACCOUNT}:arrivals"]],
    ids=lambda c: c[0])
def test_a_folder_this_tool_does_not_take_is_refused_with_the_reason(hand, command):
    for folder, said in (("données", "not é"), ("raw 2026", "not a space"), ("📁", "not 📁")):
        code, words = hand(*command, "--folder", folder)
        assert code == 1 and "a folder here may use a-z, A-Z, 0-9 and _ . = -, " + said in words, words
    code, words = hand(*command, "--folder", "raw/*")
    assert code == 1 and "may use" not in words         # a wildcard has its own words


def test_the_longest_name_and_odd_tags_go_through_plan_apply_and_undo(hand, tmp_path):
    assert len(LONGEST) == 63
    before = _tags(hand.world, LONGEST)
    flags = [f"--tag={k}={v}" for k, v in TAGS_ODD.items()]
    file = tmp_path / "plan 日本.json"
    code, words = hand("change", "NAME", *flags, "--description", "Données 日本", "--details", "--plan-file",
                       str(file))
    assert code == 0 and "ключ" in words and "Données 日本" in words and LONGEST in words, words
    [call] = [c for c in Plan.read(str(file)).calls if c.operation == "PutBucketTagging"]
    sent = {t["Key"]: t["Value"] for t in call.parameters["Tagging"]["TagSet"]}
    assert TAGS_ODD.items() <= sent.items()
    code, words = hand("apply", str(file), "--confirm", LONGEST)
    assert code == 0 and _tags(hand.world, LONGEST) == sent, words
    code, words = hand("check")
    assert code == 0, words
    code, words = hand("undo", str(hand.undo_file()), "--apply", "--confirm", LONGEST)
    assert code == 0 and _tags(hand.world, LONGEST) == before, words


def odd_rules():
    return [{"ID": f"mine {i} é", "Status": "Enabled", "Filter": {"Prefix": p}, "Expiration": {"Days": 9}}
            for i, p in enumerate(PREFIXES)]


def test_odd_rules_made_by_hand_are_named_and_kept_exactly_in_the_undo_file(hand):
    hand.config["lifecycle"]["Rules"] += odd_rules()
    for argv in (["check"], ["storage", "NAME"], ["change", "NAME", "--retention", "45"]):
        _, words = hand(*argv)
        assert not HIDDEN.search(words), ascii(words)
        for p in PREFIXES:
            assert shown.prefix(p) in words, (argv, ascii(p))
    code, words = hand("change", "NAME", "--retention", "45", "--apply", "--confirm", LONGEST)
    assert code == 0 and not {"mine 0 é"} & {r["ID"] for r in hand.config["lifecycle"]["Rules"]}, words
    # Undo leaves rules made by hand out and says so; its file has them as they were, to make again.
    kept = hand.undo_file().read_text(encoding="utf-8")
    assert all(json.dumps(p) in kept or json.dumps(p, ensure_ascii=False) in kept for p in PREFIXES)
    code, words = hand("undo", str(hand.undo_file()), "--apply", "--confirm", LONGEST)
    assert code == 0 and not HIDDEN.search(words), ascii(words)


@pytest.mark.parametrize("fmt", ["terraform", "cloudformation"])
def test_an_export_holds_odd_names_exactly(hand, fmt):
    _set_tags(hand.world, LONGEST, {**_tags(hand.world, LONGEST), **TAGS_ODD})
    hand.config["lifecycle"]["Rules"] += odd_rules()
    code, words = hand("export", "NAME", "--format", fmt)
    assert code == 0, words
    held = set()

    def walk(v):
        for x in v.values() if isinstance(v, dict) else v if isinstance(v, list) else ():
            walk(x)
        if isinstance(v, str):
            held.add(v)
    walk(json.loads(words))
    assert set(PREFIXES) <= held and set(TAGS_ODD.values()) <= held


@pytest.mark.parametrize("name", [LONGEST + "x", "données", "📁-files", "日本語の名前", f"crm{WIDE}files", f"crm{NBSP}x", HOSTILE])
def test_a_bucket_name_s3_cannot_have_is_refused_in_one_plain_line(hand, name):
    new = ["new", "--owner", "sales", "--environment", "dev", "--sensitivity", "internal", "--retention", "30", "--name", name]
    for argv in (["change", name, "--retention", "45"], new):
        code, words = hand(*argv)
        assert code == 1 and words.startswith("Refused: ") and len(words.strip().splitlines()) == 1, words
        assert not HIDDEN.search(words)


# ------------------------------------------------------------ every page and form

def spoken(doc, top=True):
    """Every text of an answer that people read: not the plan itself, which is sent back as it was made, nor the key a
    row or a tag goes by."""
    if isinstance(doc, dict):
        for k, v in doc.items():
            if not (top and k in ("plan", "shown")) and k not in ("key", "open", "form"):
                yield from spoken(v, False)
    elif isinstance(doc, list):
        for v in doc:
            yield from spoken(v, False)
    elif isinstance(doc, str):
        yield doc


def test_every_page_form_and_plan_takes_odd_names(tmp_path):
    sm, call = service(Settings(), tmp_path / "state")
    world = sm.aws.world
    plain, _, _ = crawl(call)
    for name, bucket in world.buckets.items():
        config = bucket["config"]
        if name.endswith("--x-s3") or "lifecycle" not in config:
            continue
        _set_tags(world, name, {**_tags(world, name), **TAGS_ODD})
        config["lifecycle"]["Rules"] += odd_rules()
        config.setdefault("notification", {}).setdefault("QueueConfigurations", []).extend(
            {"Id": f"mine {i}", "QueueArn": f"arn:aws:sqs:us-east-1:{world.account}:resize-images", "Events": ["s3:ObjectCreated:*"],
             "Filter": {"Key": {"FilterRules": [{"Name": "Prefix", "Value": p}]}}} for i, p in enumerate(PREFIXES[-3:]))
    seen, plans, forms = crawl(call)
    assert plain.keys() <= seen.keys()
    assert {p: d for p, (s, d) in seen.items() if s != 200} == {}
    answers = [d for _, d in seen.values()]
    for body in [form_body(f) for f in forms] + plans:
        status, doc = call("POST", "/v1/plan", body)
        assert status in (200, 422), (body, doc)
        answers.append(doc)
    said = [text for doc in answers for text in spoken(doc)]
    assert [ascii(t)[:300] for t in said if HIDDEN.search(t)] == []
    everything = LINE.join(said)
    for p in PREFIXES:
        assert shown.prefix(p) in everything, ascii(p)
    # The Change form starts with the tags as they are, and sent back as it opened it changes none of them.
    _, form = call("GET", "/v1/forms/s3_bucket_change?bucket=chen-li-dev-use1-a9r4")
    _, doc = call("POST", "/v1/plan", form_body(form))
    assert TAGS_ODD.items() <= doc["plan"]["expected"]["tags"].items()
    assert not any(c["operation"] == "PutBucketTagging" for c in doc["plan"]["calls"])
