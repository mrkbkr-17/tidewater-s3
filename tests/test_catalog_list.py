"""GET /v1/catalog: every bucket S3 manages, for the Catalog tool. Made-up data; an AWS access that fails the test when used."""

from __future__ import annotations

import json
import sys
import unicodedata
from types import SimpleNamespace

import pytest
from schema_check import against
from tidewater_toolkit.plan import shows_plainly

from test_not_in_use import NOW, NoAws, day, service
from test_who_may_change import ADMIN, EDITOR, REFUSED, VIEWER
from tidewater_s3.web import UNKNOWN_ROLE
from tidewater_s3 import catalog_list as C
from tidewater_s3 import door as DOOR
from tidewater_s3 import encryption as ENC
from tidewater_s3.history import History
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings
from tidewater_s3.web import BucketsTool, S3Service, openapi_doc

AT = "2026-12-15T07:10:00Z"
CRM, LOGS = "crm-prod-use1-k3x9", "logs-dev-euw1-q2w8"
TAGS = {"Owner": "sales", "Description": "Nightly CRM exports", "Project": "crm", "Environment": "prod"}
S3_KEY = {"encryption": "AES256", "kms_expected": False}
OWN = {"encryption": "aws:kms", "kms_expected": True}


def bucket(name=CRM, **more):
    return {"bucket": name, "region": "us-east-1", "status": "ok", "tags": TAGS, "differences": [], "exposure": S3_KEY, **more}


def hist(**buckets):
    return {"buckets": {k.replace("_", "-"): {"days": v} for k, v in buckets.items()}}


SIZES = hist(crm_prod_use1_k3x9={day(2): [1.0, 5, 0.1], day(1): [2.5, 1234, 0.1]})


def listed(*buckets, sizes=SIZES, after=None, error=None, at=AT):
    doc = C.listed("buckets", {"at": at, "result": {"buckets": list(buckets)}, "error": error}, sizes, after)
    assert against(doc, "service/catalog.json") == []
    return doc


def one(**more):
    return listed(bucket(**more))["things"][0]


def encrypted(**more):
    return dict(one(**more)["facts"]).get("Encryption")


def test_one_bucket_with_every_field():
    doc = listed(bucket())
    assert {k: v for k, v in doc.items() if k != "things"} == {"from": "s3", "state": "ok", "words": "", "read_at": AT, "next": None}
    assert doc["things"] == [{
        "id": f"s3:{CRM}", "kind": "bucket", "name": CRM, "place": "us-east-1", "description": "Nightly CRM exports", "owner": "sales",
        "rows": None, "bytes": 2_684_354_560,
        "facts": [["Files", "1,234"], ["Project", "crm"], ["Environment", "prod"], ["Encryption", "Standard encryption"]],
        "columns": [], "use": None, "url": f"/p/buckets/buckets?open={CRM}"}]


def test_what_is_not_known_is_null_or_left_out_never_zero():
    thing = listed(bucket(tags={}, exposure=None), sizes={"buckets": {}})["things"][0]
    assert (thing["description"], thing["owner"], thing["bytes"], thing["facts"]) == (None, None, None, [])
    unread = listed(bucket(), sizes=hist(crm_prod_use1_k3x9={day(1): [None, None, None]}))["things"][0]
    assert unread["bytes"] is None and "Files" not in dict(unread["facts"])
    empty = listed(bucket(), sizes=hist(crm_prod_use1_k3x9={day(1): [0.0, 0, 0.0]}))["things"][0]
    assert empty["bytes"] == 0 and dict(empty["facts"])["Files"] == "0"


def test_every_bucket_is_listed_but_one_that_is_gone():
    kept = [bucket("a-keep", tags={"Keep": "yes"}), bucket("b-unread", status="unchecked"), bucket("c-tags", status="unreadable"),
            bucket("d-express", kind="express"), bucket("e-gone", status="missing")]
    assert [t["name"] for t in listed(*reversed(kept))["things"]] == ["a-keep", "b-unread", "c-tags", "d-express"]


@pytest.mark.parametrize("more, says", [
    ({"exposure": OWN}, ENC.OWN_KEY),
    ({"exposure": {"encryption": "aws:kms", "kms_expected": False}}, "KMS key"),
    ({"exposure": {"encryption": "aws:kms:dsse", "kms_expected": True}}, "Dual-layer KMS"),
    ({"exposure": {"encryption": None, "kms_expected": False}}, "No default set"),
    ({"exposure": OWN, "differences": [{"setting": "encryption", "found": {"algorithm": "AES256", "kms_key": None}}]}, ENC.STANDARD),
    ({"exposure": OWN, "differences": [{"setting": "encryption", "found": {"algorithm": "aws:kms", "kms_key": "alias/aws/s3"}}]}, "KMS key"),
    ({"exposure": OWN, "differences": [{"setting": "encryption", "found": {"algorithm": "aws:kms", "kms_key": "a-key"}}]}, ENC.OWN_KEY),
    ({"exposure": OWN, "differences": [{"setting": "encryption", "found": {
        "ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}}]}, ENC.STANDARD),
    ({"exposure": None, "encryption": ENC.OWN_KEY}, ENC.OWN_KEY),
    ({"exposure": None}, None)])
def test_encryption_in_the_words_of_the_form(more, says):
    assert encrypted(**more) == says


def test_what_a_change_wrote_is_newer_than_the_entry():
    assert C.encryption(bucket(), {"algorithm": "aws:kms", "kms_key": "a-key"}) == ENC.OWN_KEY
    assert C.encryption(bucket(exposure=OWN), None) == ENC.OWN_KEY and C.encryption({}, None) is None


def test_no_account_number_and_no_arn_from_a_tag():
    tags = {"Owner": "arn:aws:iam::111122223333:user/sam", "Description": "Exports of\n111122223333, see arn:aws:s3:::other",
            "Project": "111122223333"}
    thing = one(tags=tags)
    assert thing["owner"] is None and thing["description"] == "Exports of [redacted], see [redacted]"
    assert "Project" not in dict(thing["facts"])


TURNS, NO_WIDTH = chr(0x202E), chr(0x200B)        # turns the text after it round; takes no room


def test_a_hidden_character_in_a_tag_does_not_stop_the_list():
    tags = {"Owner": f"Sam{TURNS} O.", "Description": f"Nightly{chr(0x2066)} exports{chr(0xFEFF)}", "Project": TURNS + NO_WIDTH,
            "Environment": f"pr{chr(0xAD)}od"}
    doc = listed(bucket("a-first"), bucket(tags=tags))
    assert [t["name"] for t in doc["things"]] == ["a-first", CRM]
    thing = doc["things"][1]
    assert (thing["owner"], thing["description"]) == ("Sam O.", "Nightly exports")
    assert dict(thing["facts"])["Environment"] == "prod" and "Project" not in dict(thing["facts"])


def test_every_hidden_character_is_dropped_and_none_the_catalog_refuses_is_left():
    for c in map(chr, range(sys.maxunicode + 1)):
        kind = unicodedata.category(c)
        if kind == "Cf":
            assert C.text(f"a{c}b") == "ab", hex(ord(c))
        elif kind in ("Cc", "Cs", "Zl", "Zp"):
            assert C.text(f"a{c}b") == "a b", hex(ord(c))
        assert kind[0] not in "CZ" or shows_plainly(C.text(f"a{c}b")), hex(ord(c))


def test_a_hidden_character_does_not_carry_an_account_number_or_an_arn_past():
    thing = one(tags={"Owner": f"a{NO_WIDTH}rn:aws:iam::111122223333:user/sam", "Description": f"Exports of 1111{NO_WIDTH}22223333"})
    assert thing["owner"] is None and thing["description"] == "Exports of [redacted]"


@pytest.mark.parametrize("n, says", [(0, "0"), (820, "820"), (3410, "3,410"), (1_200_000, "1.2 million"), (51_000_000, "51 million"),
                                     (None, None), (True, None), (-1, None), (float("nan"), None)])
def test_files_for_people(n, says):
    assert C.count(n) == says


def test_nothing_known_says_why_and_an_old_list_says_so():
    def said(last):
        doc = C.listed("buckets", last, SIZES)
        assert against(doc, "service/catalog.json") == [] and doc["things"] == [] and doc["read_at"] is None
        return doc["state"], doc["words"]
    assert said(None) == ("never", C.NO_CHECK)
    assert said({"at": AT, "result": None, "error": "refused"}) == ("failed", C.NOT_CHECKED)
    assert said({"at": "yesterday", "result": {"buckets": []}, "error": None}) == ("never", C.NO_CHECK)
    old = listed(bucket(), error="refused for 111122223333")
    assert (old["state"], old["words"], old["read_at"], len(old["things"])) == ("failed", C.OLD_CHECK, AT, 1)
    assert listed()["state"] == "ok"        # looked, and there is no bucket


# ------------------------------------------------------------------ the parts

def walk(ask):
    out, after = [], None
    while True:
        doc = ask(after)
        out.append(doc)
        after = doc["next"]
        if after is None:
            return out


def test_the_parts_hold_every_bucket_once():
    names = [f"made-up-{n:04d}" for n in range(450)]
    parts = walk(lambda after: listed(*(bucket(n) for n in names), after=after))
    assert [len(p["things"]) for p in parts] == [200, 200, 50] and {p["read_at"] for p in parts} == {AT}
    assert [t["name"] for p in parts for t in p["things"]] == names
    assert len(walk(lambda after: listed(*(bucket(n) for n in names[:200]), after=after))) == 1


def test_a_part_stays_under_a_million_bytes_with_the_longest_tags():
    long = {k: "\U0001f600" * 256 for k in TAGS}
    names = [f"made-up-{n:04d}" for n in range(300)]
    parts = walk(lambda after: listed(*(bucket(n, tags=long) for n in names), after=after))
    assert all(p["things"] and len(json.dumps(p).encode()) < 1_000_000 for p in parts)
    assert [t["name"] for p in parts for t in p["things"]] == names


def test_a_new_check_in_between_starts_over_and_a_made_up_next_is_refused():
    names = [bucket(f"made-up-{n:04d}") for n in range(201)]
    after = listed(*names)["next"]
    with pytest.raises(C.AnotherCheck):
        listed(*names, after=after, at="2026-12-16T07:10:00Z")
    with pytest.raises(C.AnotherCheck):         # turned off, or disconnected, in between
        C.nothing("never", C.OFF, after)
    for made_up in ("", "2", f"{AT}~", f"{AT}~a/b", after + "\n"):
        with pytest.raises(C.NotAPart):
            listed(*names, after=made_up)


# ------------------------------------------------------------------ the address

def ask(svc, who, after=None, method="GET"):
    return svc.handle(method, "/v1/catalog" + ("" if after is None else f"?after={after}"), who, b"")


def filled(tmp_path, count=1):
    svc = service(tmp_path)
    svc.tool.state.save_check({"buckets": [bucket(), *(bucket(f"made-up-{n:04d}") for n in range(count - 1))]})
    History(svc.tool.state.folder).merge({CRM: {day(1): [2.5, 1234, 0.1]}}, {CRM: "us-east-1"})
    return svc


def test_the_address_answers_from_what_is_kept_without_aws(tmp_path):
    svc = filled(tmp_path, 201)
    status, first = ask(svc, ADMIN)
    assert status == 200 and against(first, "service/catalog.json") == []
    assert first["things"][0]["name"] == CRM and first["things"][0]["bytes"] == 2_684_354_560
    status, rest = ask(svc, ADMIN, first["next"])
    assert status == 200 and len(first["things"]) + len(rest["things"]) == 201 and rest["next"] is None
    assert ask(svc, ADMIN, "2")[0] == 400
    assert ask(svc, ADMIN, first["next"].replace("2026", "2025"))[0] == 409


def test_only_the_console_and_its_admins_get_the_list(tmp_path):
    svc = filled(tmp_path)
    assert ask(svc, ADMIN)[0] == 200
    for who in (VIEWER, EDITOR):
        status, doc = ask(svc, who)
        assert status == 403 and doc["message"] == UNKNOWN_ROLE and CRM not in json.dumps(doc)
    assert {ask(svc, who)[0] for who in REFUSED.values()} <= {401, 403}
    assert ask(svc, {})[0] == 401 and ask(svc, ADMIN, method="POST")[0] in (400, 405)


def test_off_for_now_or_disconnected_hands_over_nothing(tmp_path, monkeypatch):
    svc = filled(tmp_path)
    svc.tool.setup = SimpleNamespace(ready=lambda: False)
    doc = ask(svc, ADMIN)[1]
    assert (doc["state"], doc["words"], doc["things"], doc["read_at"]) == ("never", C.NOT_SET_UP, [], None)
    svc.tool.setup = SimpleNamespace(ready=lambda: True)
    assert ask(svc, ADMIN)[1]["things"]
    monkeypatch.setattr(DOOR, "is_off", lambda: True)
    doc = ask(svc, ADMIN)[1]
    assert (doc["state"], doc["words"], doc["things"], doc["read_at"]) == ("never", C.OFF, [], None)


@pytest.fixture
def sample(tmp_path):
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path / "state")
    sm.state.clock = lambda: NOW.timestamp()
    yield sm, BucketsTool(sm.settings, sm.aws, sm.state, clock=lambda: NOW.timestamp())
    sm.close()


def opened(sm, tool):
    return S3Service(tool, open=True, tool_id=sm.settings.plugin_id, openapi_doc=openapi_doc(), clock=lambda: NOW.timestamp())


def test_the_sample_hands_over_the_mockups_three_buckets(sample):
    sm, tool = sample
    doc = tool.catalog(None)
    assert against(doc, "service/catalog.json") == [] and doc["state"] == "ok" and doc["next"] is None
    assert [(t["name"], t["owner"], t["bytes"], dict(t["facts"])["Files"]) for t in doc["things"]] == [
        ("crm-prod-use1-a7f3", "Sam O.", 640 * C.GB, "1.2 million"), ("finance-prod-use1-c1d8", "Lena K.", 12 * C.GB, "3,410"),
        ("shop-dev-use1-e5b2", "Sam O.", 3 * C.GB, "820")]
    assert doc["things"][2]["description"] is None


def test_the_kept_check_agrees_with_the_bucket_pages(sample):
    """The real list, on the sample's own nine buckets: each one's encryption reads as on its page."""
    sm, tool = sample
    last = sm.state.last_check()
    doc = C.listed(sm.settings.plugin_id, last, History(sm.state.folder).read())
    assert against(doc, "service/catalog.json") == [] and len(doc["things"]) == len(last["result"]["buckets"])
    rows, svc = {r["key"] for r in tool._list()["rows"]}, opened(sm, tool)
    for thing in doc["things"]:
        status, page = svc.handle("GET", f"/v1/pages/buckets/{thing['name']}", {}, b"")
        facts = {f["label"]: f["value"] for f in page["facts"]}
        encrypted_as = dict(thing["facts"])["Encryption"]       # a directory bucket's page does not say it
        assert status == 200 and facts.get("Encryption", encrypted_as) == encrypted_as
        assert thing["url"].partition("?open=")[2] in rows


def test_a_change_keeps_the_encryption_until_the_next_check(sample):
    sm, tool = sample
    svc = opened(sm, tool)
    entry = next(b for b in sm.state.last_check()["result"]["buckets"] if (b.get("exposure") or {}).get("kms_expected")
                 and b["status"] == "ok")
    name, before = entry["bucket"], C.encryption(entry)
    sent = {"action": "change", "bucket": name, "fields": {"description": "Other words"}}
    status, plan = svc.handle("POST", "/v1/plan", {}, json.dumps(sent).encode())
    assert status == 200, plan
    status, done = svc.handle("POST", "/v1/apply", {}, json.dumps({"plan": plan["plan"]}).encode())
    assert status == 200, done
    after = sm.state.entry(name)
    assert after["description"] == "Other words" and "exposure" not in after
    assert C.encryption(after) == before == ENC.OWN_KEY
