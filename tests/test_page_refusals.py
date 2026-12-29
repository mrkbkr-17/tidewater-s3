"""A refusal as the pages say it (src/tidewater_s3/page_refusals.py): no name
from the code in front, the names apart for scripts, and no step the console does not have. Offline, made-up account.
"""

from __future__ import annotations

import ast
import json
import re
from dataclasses import replace

import enforced_role as ER
import pytest
import test_refusals_plain as RP
from tidewater_s3 import console_settings as CS
from tidewater_s3 import page_refusals as PR
from tidewater_s3.web import S3Service, openapi_doc

OUTSIDE = "crm-prod-use1-k3x9"          # gives access to an account the settings do not name
NO_KEY_REGION = "ledger-prod-euw1-r6d3"  # confidential, in a region this install has no key for
STANDARD_THERE = "models-prod-euw1-t8n5"  # standard encryption, the same region
OWN_KEY = "ledger-prod-use1-f2a8"        # confidential, with the install's key
ROLE = f"arn:aws:iam::{ER.ACCOUNT}:role/partner-analysts"
# A name from the code in front of a sentence: "bucket: ...", "backup_role_arn: ...".
CODE_NAME = re.compile(r"^[a-z][a-z0-9_]*: ")


@pytest.fixture(scope="module")
def install():
    """An install connected with the setup file, its role enforced: (plan a press, the service)."""
    made, tool, judge = ER.build()
    service = S3Service(tool, None, open=True, tool_id=tool.s.plugin_id, openapi_doc=openapi_doc())

    def plan(action: str, bucket: str, fields: dict, **more):
        body = {"type": "s3_bucket", "action": action, "bucket": bucket, "fields": fields, **more}
        return service.handle("POST", "/v1/plan", {}, json.dumps(body).encode())
    yield plan, service
    judge.on = False
    made.close()


def fields_the_planners_name() -> set[str]:
    """Every field name a refusal in the source is keyed by."""
    names = set()
    for path in RP.SRC.glob("*.py"):
        for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(n, ast.Call) and getattr(n.func, "id", getattr(n.func, "attr", "")) == "PlanRefused":
                for arg in n.args:
                    if isinstance(arg, ast.Dict):
                        names |= {k.value for k in arg.keys if isinstance(k, ast.Constant)}
    return names


def test_no_field_of_any_planner_reaches_the_message_as_a_name_from_the_code():
    names = fields_the_planners_name()
    assert {"bucket", "kms", "who", "principal", "sensitivity", "backup_role_arn"} <= names
    for name in sorted(names):
        for words in ("pick one of a, b", "is not a region in service", "Pick another name", "versioning is off"):
            said = PR.line({name: words})
            assert not CODE_NAME.match(said) and not said.startswith(name + ":") and said.endswith("."), (name, said)


@pytest.mark.parametrize("problems, said", [
    ({"bucket": "S3 is emptying it; stop emptying first (tw-s3 empty NAME --stop)"},
     "S3 is emptying it; stop emptying first (tw-s3 empty NAME --stop)."),
    ({"environment": "pick one of dev, prod"}, "Environment: pick one of dev, prod."),
    ({"region": "is not a region in service"}, "Region: this is not a region in service."),
    ({"bucket": "is not an S3 bucket name"}, "This is not an S3 bucket name."),
    ({"destination": "crm-prod-1 is a bucket in this account"}, "Copy to: crm-prod-1 is a bucket in this account."),
    ({"bucket": "crm-prod-1 encrypts with a key"}, "crm-prod-1 encrypts with a key."),      # a name keeps its letters
    ({"who": "Name someone.", "kms": "name someone"}, "Name someone."),                       # the same words once
    ({}, "This plan cannot be made."),
])
def test_the_message_is_the_sentence_alone_or_the_label_and_the_words(problems, said):
    assert PR.line(problems) == said


def test_an_answer_with_words_of_its_own_is_left_as_it_is():
    doc = {"message": "That is another AWS account.", "problems": {"account": "pick it again"}}
    PR.on_page(doc)
    assert doc == {"message": "That is another AWS account.", "problems": {"account": "pick it again"}}


@pytest.mark.parametrize("sent", ["plan: this plan is being applied right now", "This cannot go ahead yet: one thing needs changing first."])
def test_the_reason_is_said_with_either_toolkit_s_message(sent):
    doc = {"message": sent, "problems": {"plan": "this plan is being applied right now"}}
    PR.on_page(doc)
    assert doc["message"] == "This plan is being applied right now."


def test_the_names_stay_in_a_part_of_their_own_for_scripts(install):
    plan, _ = install
    status, answer = plan("change", STANDARD_THERE, {"sensitivity": "confidential"})
    assert status == 422 and answer["status"] == "refused" and set(answer["problems"]) == {"sensitivity"}
    assert answer["message"] == answer["problems"]["sensitivity"] and "sensitivity" not in answer["message"]


def test_a_settings_card_is_answered_with_the_cards_label(install):
    _, service = install
    label = CS._all_fields(service.tool.s)["size_warn_percent"][1].label
    status, answer = service.handle("PUT", "/v1/settings", {}, json.dumps(
        {"section": "metrics", "values": {"size_warn_percent": "80"}}).encode())
    assert status == 422 and set(answer["problems"]) == {"size_warn_percent"}, answer
    assert answer["message"].startswith(f"{label}: ") and "size_warn_percent" not in answer["message"]


# ------------------------------------------------------------ no step the console does not have

@pytest.mark.parametrize("action, fields", [
    ("change", {"sensitivity": "internal"}), ("change", {"sensitivity": "confidential"}), ("change", {"description": "new words"}),
    ("fix", {}), ("grant", {"who": ROLE, "level": "read"})])
def test_a_bucket_whose_region_has_no_key_is_told_so_plainly_and_sent_round_no_circle(install, action, fields):
    plan, _ = install
    for more in ({}, {"refusal": "plain"}):
        status, answer = plan(action, NO_KEY_REGION, fields, **more)
        assert status == 422 and answer["message"] == PR.NO_KEY.format(region="eu-west-1"), answer


def test_object_lock_on_such_a_bucket_is_told_the_same(install):
    status, answer = install[0]("lock", "prod-support-attachments-111122223333-eu-west-1", {"object_lock": "governance"})
    assert status == 422 and answer["message"] == PR.NO_KEY.format(region="eu-west-1"), answer
    again = install[0]("lock", NO_KEY_REGION, {"object_lock": "governance"})[1]["message"]
    assert again.startswith("Object lock is already on (")       # not "Object lock: object lock is ..."


def test_your_own_key_in_a_region_without_one_points_to_the_answer_that_works(install):
    plan, _ = install
    answer = plan("change", STANDARD_THERE, {"sensitivity": "confidential"})[1]
    assert answer["message"].endswith("this version cannot set it up from the console. Pick Standard encryption for now.")
    assert plan("change", STANDARD_THERE, {"sensitivity": "internal"})[0] == 200


def test_the_way_back_to_standard_encryption_says_what_still_works(install):
    plan, _ = install
    assert plan("change", OWN_KEY, {"sensitivity": "internal"})[1]["message"] == PR.STAYS_ON_KEY
    assert plan("change", OWN_KEY, {"description": "new words"})[1]["status"] == "planned"


@pytest.mark.parametrize("action, fields", [
    ("change", {"description": "new words"}), ("fix", {}), ("lock", {"object_lock": "governance"}),
    ("grant", {"who": ROLE, "level": "read"})])
def test_a_bucket_shared_with_an_outside_account_names_the_way_on_the_page_and_it_works(install, action, fields):
    plan, service = install
    status, answer = plan(action, OUTSIDE, fields)
    assert status == 422 and answer["message"] == PR.OUTSIDE_HERE and "grant_accounts" not in json.dumps(answer), answer
    page = service.handle("GET", f"/v1/pages/buckets/{OUTSIDE}/who", {}, b"")[1]
    remove = next(a for a in page["actions"] if a["key"].startswith("remove-"))     # access-words labels the button by name
    status, planned = service.handle("POST", "/v1/plan", {}, json.dumps(remove["plan"]).encode())
    assert status == 200 and planned["status"] == "planned"


def test_network_only_access_says_the_same(install):
    for fields in ({"choice": "only", "kind": "vpce", "ids": "vpce-0123456789abcdef0"}, {"choice": "only", "kind": "vpc", "ids": "vpc-0123456789abcdef0"}):
        status, answer = install[0]("network", OUTSIDE, fields)
        assert status == 422 and answer["message"] == PR.OUTSIDE_HERE and "grant_accounts" not in json.dumps(answer), answer


def test_where_the_page_has_a_button_the_refusal_names_the_button(install):
    plan, service = install
    being = next(r["key"] for r in service.handle("GET", "/v1/pages/buckets", {}, b"")[1]["rows"] if r["key"].startswith("campaigns-"))
    labels = lambda b: [a["label"] for a in service.handle("GET", f"/v1/pages/buckets/{b}", {}, b"")[1]["actions"]]  # noqa: E731
    if "Stop emptying" not in labels(being):
        planned = plan("empty", being, {})[1]
        assert service.handle("POST", "/v1/apply", {}, json.dumps({"plan": planned["plan"], "confirm": being}).encode())[1]["status"] == "done"
    assert "Stop emptying" in labels(being)
    for action, fields in (("change", {"description": "new words"}), ("storage", {"storage": "smart"})):
        status, answer = plan(action, being, fields)
        assert status == 422 and answer["message"] == PR.BEING_EMPTIED and "tw-s3" not in json.dumps(answer), answer
    full = "shop-prod-use1-w7c2"
    assert any(label.startswith("Empty") for label in labels(full))
    status, answer = plan("delete", full, {})
    assert status == 422 and "the Empty button on the bucket's page has S3 remove them" in answer["message"], answer
    assert "tw-s3 empty" not in json.dumps(answer)


# ------------------------------------------------------------ no key in the region: what needs none works

@pytest.mark.parametrize("bucket", [NO_KEY_REGION, "prod-support-attachments-111122223333-eu-west-1"])
def test_empty_and_the_size_limit_need_no_key_and_leave_the_encryption_alone(bucket):
    made, tool, judge = ER.build()
    try:
        service = S3Service(tool, None, open=True, tool_id=tool.s.plugin_id, openapi_doc=openapi_doc())
        assert not tool.s.kms_keys.get("eu-west-1")

        def press(action, fields):
            body = {"type": "s3_bucket", "action": action, "bucket": bucket, "fields": fields}
            status, answer = service.handle("POST", "/v1/plan", {}, json.dumps(body).encode())
            assert status == 200 and answer["status"] == "planned", answer
            calls = {c["operation"] for c in answer["plan"]["calls"]}
            done = service.handle("POST", "/v1/apply", {}, json.dumps({"plan": answer["plan"], "confirm": bucket}).encode())[1]
            assert done["status"] == "done", done
            return calls
        config = tool.aws.world.buckets[bucket]["config"]
        before = json.dumps(config["encryption"], sort_keys=True, default=str)
        assert press("limit", {"limit_gb": "500"}) == {"PutBucketTagging"}
        assert press("empty", {}) == {"PutBucketLifecycleConfiguration", "PutBucketTagging"}
        assert press("empty", {"stop": "yes"}) == {"PutBucketLifecycleConfiguration", "PutBucketTagging"}
        assert json.dumps(config["encryption"], sort_keys=True, default=str) == before
    finally:
        judge.on = False
        made.close()


def test_a_role_of_another_account_is_told_apart_from_a_bucket_already_shared(install):
    plan, _ = install
    for who in ("arn:aws:iam::444455556666:role/reporting-reader", "444455556666"):
        answer = plan("grant", "shop-prod-use1-w7c2", {"principal": who, "mode": "read"})[1]
        assert answer["message"] == PR.OUTSIDE_TYPED and set(answer["problems"]) == {"principal"}, answer


def test_scanning_that_the_page_cannot_turn_off_is_not_given_as_the_step(install):
    plan, service = install
    fields = {"choice": "only", "kind": "vpce", "ids": "vpce-0123456789abcdef0"}
    names = [r["key"] for r in service.handle("GET", "/v1/pages/buckets", {}, b"")[1]["rows"]]
    said = [a["message"] for _, a in (plan("network", n, fields) for n in names) if "scanning" in a.get("message", "")]
    assert said == [PR.SCAN_BLOCKS]
    words = {"bucket": "the network rule would block upload scanning. Turn scanning off first (tw-s3 scan NAME off), or keep any network."}
    assert PR.words(words, "network") == words     # with the button there, the step is kept
    events = {"bucket": "upload scanning needs the bucket's event delivery; turn scanning off first"}
    assert PR.words(events, "notify", held=["malware-scanning"]) == {"bucket": PR.SCAN_NEEDS_EVENTS} and PR.words(events) == events


def test_delete_never_ends_in_a_command_this_install_cannot_run(install):
    plan, _ = install
    bucket = "prod-support-attachments-111122223333-eu-west-1"       # scanned
    status, answer = plan("delete", bucket, {}, refusal="plain")
    assert status == 422 and "GuardDuty scans its uploads (this version cannot turn that off here)" in answer["message"], answer
    said = ("AWS Backup backs it up (tw-s3 backup b-1 off; backups already made stay); a-1 copies new files to it (tw-s3 "
            "replicate a-1 off, or to another bucket)")
    assert PR.words({"bucket": said}, "delete") == {"bucket": said}
    now = PR.words({"bucket": said}, "delete", held=["backups", "replication"])["bucket"]
    assert "tw-s3" not in now and "AWS Backup console; backups already made stay" in now and "in the S3 console" in now


@pytest.mark.parametrize("action, setting, said", [("backup", {"schedule": "daily"}, PR.BACKUPS_NOT_SET_UP),
                                                   ("replicate", {"destination": OWN_KEY}, PR.REPLICATION_NOT_SET_UP)])
def test_an_install_made_with_setup_says_who_sets_the_role_up(install, monkeypatch, action, setting, said):
    from tidewater_s3 import offered as O
    monkeypatch.setattr(O, "by_setup_file", lambda s: False)
    status, answer = install[0](action, "shop-prod-use1-w7c2", setting)
    assert status == 422 and answer["message"] == said and set(answer["problems"]) == {f"{'backup' if action == 'backup' else 'replication'}_role_arn"}


def test_every_page_sentence_is_plain_and_names_no_setting_or_placeholder():
    said = {k: v for k, v in vars(PR).items() if k.isupper() and isinstance(v, str)}
    assert len(said) >= 13
    for name, words in said.items():
        assert not re.search(r"\b[a-z]+_[a-z_]+\b|\bNAME\b", words) and words.endswith("."), name


def test_every_planners_wording_the_page_replaces_is_still_in_the_source():
    source = " ".join(re.sub(r'"\s*\n\s*f?"', "", p.read_text(encoding="utf-8")) for p in RP.SRC.glob("*.py") if p.name != "page_refusals.py")
    for start in [s for s, _ in PR.INSTEAD] + [*PR.OUTSIDE_SAID, *(c for c, _ in PR.BUTTONS), "the network rule would block upload scanning"]:
        assert start in source, start


def test_a_member_accounts_own_list_counts(install):
    _, service = install
    tool = service.tool
    before = tool.s
    try:
        tool.s = replace(before, grant_accounts=("444455556666",))
        fields = {"who": "arn:aws:iam::444455556666:role/reporting-reader"}
        problems = {"principal": "external account is not in grant_accounts"}
        assert tool._for_the_page(problems, "grant", fields) == {"who": PR.OUTSIDE_HERE}
    finally:
        tool.s = before
