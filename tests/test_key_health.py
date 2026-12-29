"""A bucket whose KMS key is turned off, being deleted, gone, in another region or another AWS account's: named on the bucket
page and in the check, with what to do.

Runs on the made-up account of sample mode, and on Moto in the extra run (TW_S3_TEST_MOTO=1). Offline either way. Moto turns
keys off and deletes them as KMS does; states it does not have, and refusals, are stubbed.
"""

import json
from dataclasses import replace
from datetime import datetime, timezone

import pytest
from tidewater_toolkit.testing import ACCOUNT

from tidewater_s3 import key_health as K
from tidewater_s3.apply import apply_plan
from tidewater_s3.check import CheckStopped, check
from tidewater_s3.cli import _check_text
from tidewater_s3.grants import plan_access
from tidewater_s3.recipe import BucketRequest, build_plan

from test_page_api import get, service  # noqa: F401  (the fixture: the service over Moto or the sample account)
from test_s3_round_trip import backend  # noqa: F401  (the fixture: Moto, or the sample with no network)

REGION, NAME, OTHER = "us-east-1", "keys-dev-use1-a7f3", "444455556666"
GONE = f"arn:aws:kms:{REGION}:{ACCOUNT}:key/00000000-1111-2222-3333-44444444abc0"
THEIRS = f"arn:aws:kms:{REGION}:{OTHER}:key/00000000-1111-2222-3333-44444444abc1"
AWAY = f"arn:aws:kms:eu-west-1:{ACCOUNT}:key/00000000-1111-2222-3333-44444444abc2"


class Refused(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code, "Message": "AWS's own words, never shown"}}


class Kms:
    """describe_key with one answer: a state, the rest of the answer, or an error."""

    def __init__(self, answer):
        self.answer, self.asked = answer, []

    def describe_key(self, KeyId):
        self.asked.append(KeyId)
        if isinstance(self.answer, Exception):
            raise self.answer
        return {"KeyMetadata": {"Arn": KeyId, **self.answer}}


def look(key, answer, algorithm="aws:kms"):
    kms = Kms(answer)
    return K.look(lambda region: kms, {"algorithm": algorithm, "kms_key": key}, REGION, ACCOUNT), kms


# ------------------------------------------------------------ every answer KMS can give

WHEN = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
STATES = {
    "off": (GONE, {"KeyState": "Disabled"}, "disabled", "until it is turned on", "aws kms enable-key"),
    "going": (GONE, {"KeyState": "PendingDeletion", "DeletionDate": WHEN}, "being deleted on 2026-12-30",
              "lost for good", "aws kms cancel-key-deletion"),
    "copies first": (GONE, {"KeyState": "PendingReplicaDeletion"}, "being deleted", "copies in other regions",
                     "aws kms cancel-key-deletion"),
    "no material": (GONE, {"KeyState": "PendingImport"}, "without its key material", "imported", "Import the same"),
    "store": (GONE, {"KeyState": "Unavailable"}, "cut off from its key store", "CloudHSM", "Connect the key store"),
    "gone": (GONE, Refused("NotFoundException"), "not there (deleted?)", "deleted or never was", "kms_keys"),
    "other account": (THEIRS, {"KeyState": "Enabled"}, "another AWS account's", "it works now", None),
    "other account, hidden": (THEIRS, Refused("AccessDeniedException"), "another AWS account's", "may not see", None),
    "other account, off": (THEIRS, {"KeyState": "Disabled"}, "another AWS account's, disabled", "until it is turned on",
                           "Ask that account's admin to turn it on"),
    "other account, gone": (THEIRS, Refused("NotFoundException"), "another AWS account's, and not there", "no such key",
                            "Ask that account's admin"),
}


@pytest.mark.parametrize("case", STATES)
def test_each_trouble_is_named_with_its_fix(case):
    key, answer, short, says, fix = STATES[case]
    found, _ = look(key, answer)
    assert found.short == short and says in found.says and K.counts(found, None)
    assert found.fix is None if fix is None else fix in found.fix
    assert "AWS's own words" not in found.sentence and OTHER not in found.says and ".." not in found.sentence


@pytest.mark.parametrize("state", ["Enabled", "Updating"])
def test_a_key_that_works_says_nothing(state):
    found, _ = look(GONE, {"KeyState": state})
    assert found.short is None and found.says is None


def test_a_state_this_tool_does_not_know_is_said_not_called_a_problem():
    found, _ = look(GONE, {"KeyState": "Resting"})
    assert found.says == "KMS says its state is Resting" and not K.counts(found, None)


def test_a_key_in_another_region_is_not_asked_for():
    """KMS would say it is not there, which reads as deleted."""
    found, kms = look(AWAY, {"KeyState": "Enabled"})
    assert found.short == "in another region (eu-west-1)" and "refuses new files" in found.says and not kms.asked


def test_buckets_without_a_key_of_their_own_ask_nothing():
    alias = f"arn:aws:kms:{REGION}:{ACCOUNT}:alias/aws/s3"
    for key, algorithm in ((None, "AES256"), (None, None), (None, "aws:kms"), (alias, "aws:kms"), ("alias/aws/s3", "aws:kms")):
        found, kms = look(key, {"KeyState": "Enabled"}, algorithm)
        assert found is None and not kms.asked


def test_a_refused_look_is_unread_not_a_problem():
    found, _ = look(GONE, Refused("AccessDeniedException"))
    assert found.unread and "kms:DescribeKey" in found.says and not K.counts(found, None)


def test_no_answer_is_not_an_answer_about_the_key():
    with pytest.raises(Refused):
        look(GONE, Refused("ThrottlingException"))


def test_another_accounts_key_the_settings_name_is_no_difference():
    """Somebody chose it. One that is off is still a problem."""
    works, _ = look(THEIRS, {"KeyState": "Enabled"})
    off, _ = look(THEIRS, {"KeyState": "Disabled"})
    assert not K.counts(works, THEIRS) and K.counts(works, GONE) and K.counts(off, THEIRS)


# ------------------------------------------------------------ the bucket page and the check

class Tool:
    """One managed bucket encrypted with a key of its own, over Moto or the made-up account."""

    def __init__(self, service, backend):  # noqa: F811
        self.service, self.world, self.aws = service, backend, service.tool.aws
        self.account = self.aws.account_id()        # Moto has its own
        self.gone, self.away = (k.replace(ACCOUNT, self.account) for k in (GONE, AWAY))
        self.kms = self.aws.client("kms", REGION)
        self.raw = getattr(self.kms, "_client", self.kms)
        self.key = self.raw.create_key()["KeyMetadata"]["Arn"] if backend is None else \
            self.raw.describe_key(KeyId="x")["KeyMetadata"]["Arn"]
        service.tool._settings = service.tool.s = replace(service.tool.s, kms_keys={REGION: self.key})
        self.make(NAME)

    @property
    def s(self):
        return self.service.tool.s

    def make(self, name):
        plan = build_plan(BucketRequest(owner="sam", purpose="keys", environment="dev", region=REGION,
                                        sensitivity="confidential", retention_days=90), self.s, self.account, name=name)
        result = apply_plan(plan, self.aws.s3(REGION), self.account, settings=self.s, sleep=lambda s: None)
        assert result.status == "done", result.message

    def off(self):
        if self.world is None:
            self.raw.disable_key(KeyId=self.key)
        else:
            self.world.key_states[self.key] = {"KeyState": "Disabled"}

    def going(self):
        if self.world is None:
            self.raw.schedule_key_deletion(KeyId=self.key, PendingWindowInDays=7)
        else:
            self.world.key_states[self.key] = {"KeyState": "PendingDeletion", "DeletionDate": WHEN}

    def encrypt_with(self, key):
        s3 = self.aws.s3(REGION)
        getattr(s3, "_client", s3).put_bucket_encryption(Bucket=NAME, ServerSideEncryptionConfiguration={"Rules": [{
            "ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "aws:kms", "KMSMasterKeyID": key}, "BucketKeyEnabled": True}]})

    def page(self):
        doc = get(self.service, f"buckets/{NAME}", 200)
        return doc, {f["label"]: f for f in doc["facts"]}

    def check(self, kms=None, **kw):
        return check(self.aws.s3, self.account, self.s, kms_for=(lambda r: kms) if kms else lambda r: self.aws.client("kms", r), **kw)


@pytest.fixture
def tool(service, backend):  # noqa: F811
    return Tool(service, backend)


def test_a_key_that_works_adds_no_line(tool):
    doc, facts = tool.page()
    assert K.SETTING not in facts and doc["status"] == "As set up"
    assert tool.check().clean


def test_a_key_turned_off_is_named_on_the_page_and_in_the_check(tool):
    tool.off()
    doc, facts = tool.page()
    assert facts[K.SETTING]["value"].startswith("Disabled: S3 cannot read files encrypted with it")
    assert f"enable-key --region {REGION} --key-id {tool.key}" in facts[K.SETTING]["details"]
    assert doc["status"] == "Its KMS key needs a look" and doc["tone"] == "attention"
    assert "repair" not in {a["key"] for a in doc["actions"]}       # it would change nothing
    result = tool.check(fix_plans=True)
    entry, = result.buckets
    assert not result.clean and entry["status"] == "differs" and not result.plans
    assert entry["differences"] == [{"setting": "KMS key", "expected": "a key S3 can use", "found": "disabled"}]
    assert entry["message"].startswith("Its settings are as the recipe says, but its KMS key needs a look. KMS key: Disabled: ")
    text = _check_text({"status": "differences", **result.to_dict()})
    assert "KMS key: expected" in text and "disabled" in text and "enable-key" in text


def _kept(tool):
    """The check kept, as the nightly check keeps it: what the Buckets list and Needs you read."""
    result = tool.check()
    tool.service.tool.state.save_check(result.to_dict())
    return result


def _answer(tool, item, body):
    head = {"X-Tidewater-Person": '{"id": "sam", "roles": ["admin"]}'}
    return tool.service.handle("POST", f"/v1/needs/{item}/answer", head, json.dumps(body).encode())


def test_the_list_says_the_key_and_offers_no_repair_when_it_is_the_only_trouble(tool):
    tool.off()
    _kept(tool)
    doc = get(tool.service, "buckets", 200)
    row, = doc["rows"]
    assert row["status"] == "Its KMS key needs a look" and row["tone"] == "attention" and "action" not in row
    status, = (f for f in doc["filters"] if f["key"] == "status")
    assert "Its KMS key needs a look" in status["values"]


def test_needs_you_has_words_of_its_own_and_no_repair_plan_for_a_key(tool):
    tool.off()
    _kept(tool)
    status, listed = tool.service.handle("GET", "/v1/needs")
    assert status == 200, listed
    item, = (i for i in listed["items"] if i["id"] == f"differs:{NAME}")
    assert item["title"] == f"Bucket {NAME}: its encryption key needs a look"
    assert "the bucket's settings as set up, but its encryption key does not work. Disabled: " in item["why"]
    assert "enable-key" in item["why"] and "repair" not in str(item).lower().replace("no plan here fixes", "")
    assert [c["key"] for c in item["choices"]] == ["wait", "later"]
    status, doc = _answer(tool, item["id"], {"choice": "repair"})
    assert status == 422 and "no repair plan fixes an encryption key" in str(doc)
    status, doc = _answer(tool, item["id"], {"choice": "wait"})
    assert status == 200 and doc["status"] == "snoozed", doc
    assert not [i for i in tool.service.tool.needs(None, "") if i["id"] == f"differs:{NAME}"]


def test_a_key_and_a_setting_keep_the_repair_button_and_the_old_words(tool):
    tool.off()
    s3 = tool.aws.s3(REGION)
    getattr(s3, "_client", s3).put_bucket_versioning(Bucket=NAME, VersioningConfiguration={"Status": "Suspended"})
    result = _kept(tool)
    assert len(result.buckets[0]["differences"]) > 1 and not K.only(result.buckets[0])
    row, = get(tool.service, "buckets", 200)["rows"]
    assert row["status"] != "Its KMS key needs a look" and row["action"]["key"] == "repair"
    item, = (i for i in tool.service.tool.needs(None, "") if i["id"] == f"differs:{NAME}")
    assert item["title"].endswith("no longer matches your rules") and item["choices"][0]["key"] == "repair"


def test_only_and_said_read_a_kept_entry():
    diff = {"setting": "KMS key", "expected": K.WANTED, "found": "disabled"}
    assert K.only({"status": "differs", "differences": [diff], "message": "x"})
    assert not K.only({"status": "differs", "differences": []}) and not K.only({"status": "ok", "differences": [diff]})
    assert not K.only({"status": "differs", "differences": [diff, {"setting": "versioning"}]})
    assert K.said({"differences": [diff], "message": "Its settings are fine. KMS key: Disabled: off. Turn it on."}) == \
        "Disabled: off. Turn it on."
    assert K.said({"differences": [diff]}) == "It is disabled." and K.said({}) == ""


def test_the_overview_offers_no_repair_plan_when_the_key_is_the_only_trouble(tool):
    """The page as the console gets it."""
    tool.off()
    _kept(tool)
    doc = get(tool.service, "overview", 200)
    assert doc["head"]["check"]["text"].startswith("1 bucket: KMS key needs a look") and "action" not in doc["head"]["check"]
    hero = next(p for r in doc["board"] for p in r["panels"] if p.get("key") == "size")
    assert "status" not in hero
    assert '"action": "fix"' not in json.dumps(doc["board"]) + json.dumps(doc["head"])


def test_a_key_being_deleted_gives_the_day_and_the_way_back(tool):
    tool.going()
    _, facts = tool.page()
    assert facts[K.SETTING]["value"].startswith("Being deleted: KMS deletes it on 20")
    assert "cancel-key-deletion" in facts[K.SETTING]["details"]
    assert tool.check().buckets[0]["differences"][0]["found"].startswith("being deleted on 20")


@pytest.mark.parametrize("key, words", [("gone", "Not there"), (THEIRS, "Another AWS account's key"), ("away", "In another region")])
def test_a_key_set_by_hand_is_named_beside_the_recipes_difference(tool, key, words):
    if tool.world is not None:
        tool.world.key_states.update({GONE: "NotFoundException", THEIRS: "AccessDeniedException"})
    tool.encrypt_with(getattr(tool, key, key))
    doc, facts = tool.page()
    assert facts[K.SETTING]["value"].startswith(words) and "Differs: encryption" in facts
    assert "repair" in {a["key"] for a in doc["actions"]}           # the recipe's key comes back with it
    result = tool.check(fix_plans=True)
    entry, = result.buckets
    assert [d["setting"] for d in entry["differences"]] == ["encryption", "KMS key"] and words in entry["message"]
    assert [c.operation for c in result.plans[NAME].calls] == ["PutBucketEncryption"]
    assert not any("KMS key" in n for n in result.plans[NAME].notes)    # the recipe's key works


def test_a_repair_that_leads_to_a_key_that_does_not_work_says_so(tool):
    tool.off()
    if tool.world is not None:
        tool.world.key_states[GONE] = "NotFoundException"
    tool.encrypt_with(tool.gone)
    plan = tool.check(fix_plans=True).plans[NAME]
    assert any(n.startswith("This plan does not fix the bucket's KMS key. Disabled: ") for n in plan.notes)
    body = json.dumps({"type": "s3_bucket", "action": "fix", "bucket": NAME}).encode()
    status, doc = tool.service.handle("POST", "/v1/plan", {"X-Tidewater-Person": '{"id": "sam", "roles": ["admin"]}'}, body)
    assert status == 200, doc
    assert "does not fix the bucket's KMS key" in str(doc)


def test_a_bucket_with_grants_on_a_key_being_deleted_is_still_read(tool):
    """KMS refuses to list the grants of such a key: the bucket was "could not check (KMSInvalidStateException)"."""
    def kms_for(region):
        return tool.aws.client("kms", region)
    plan = plan_access(tool.aws.s3, tool.account, tool.s, NAME, f"arn:aws:iam::{tool.account}:role/reader", "read", kms_for=kms_for)
    assert apply_plan(plan, tool.aws.s3(REGION), tool.account, kms_for=kms_for, settings=tool.s, sleep=lambda s: None).status == "done"

    class Going(Kms):
        def list_grants(self, **kw):
            raise Refused("KMSInvalidStateException")
    result = tool.check(Going({"KeyState": "PendingDeletion", "DeletionDate": WHEN}))
    assert not result.errors and [d["setting"] for d in result.buckets[0]["differences"]] == ["KMS key"]


def test_each_key_is_asked_for_once(tool):
    tool.make("keys-dev-use1-b7f3")
    kms = Kms({"KeyState": "Disabled"})
    assert [b["status"] for b in tool.check(kms).buckets] == ["differs", "differs"] and kms.asked == [tool.key]


@pytest.mark.parametrize("code, words", [("AccessDeniedException", "role may not read it"), ("ThrottlingException", "just now")])
def test_a_key_that_could_not_be_looked_at_is_said_and_the_rest_still_counts(tool, code, words):
    result = tool.check(Kms(Refused(code)))
    assert result.clean and words in result.buckets[0]["message"] and not result.errors


def test_a_sign_in_that_runs_out_on_the_key_stops_the_check(tool):
    with pytest.raises(CheckStopped):
        tool.check(Kms(Refused("ExpiredTokenException")))


def test_the_page_shows_when_kms_does_not_answer(tool, monkeypatch):
    monkeypatch.setattr(tool.service.tool, "_kms", lambda region: Kms(Refused("ThrottlingException")))
    doc, facts = tool.page()
    assert facts[K.SETTING]["value"] and "ThrottlingException" not in facts[K.SETTING]["value"]
    assert doc["status"] == "As set up" and "Versioning" in str(facts)


def test_a_change_of_something_else_keeps_the_keys_trouble_in_the_list(tool):
    tool.off()
    entry = tool.check().buckets[0]
    plan = build_plan(BucketRequest(owner="sam", purpose="keys", environment="dev", region=REGION,
                                    sensitivity="confidential", retention_days=90), tool.s, ACCOUNT, name=NAME)
    assert K.kept(entry, replace(plan, calls=())) == entry["differences"] and K.kept(entry, plan) == []
