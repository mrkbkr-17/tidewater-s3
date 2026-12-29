"""Buckets name their KMS key by its own ARN, never by the alias the settings hold: deleting the stack deletes the alias and keeps
the key, and AWS looks an alias up at each upload. Offline: sample mode's made-up account."""

from __future__ import annotations

import copy
import json
from dataclasses import replace

import pytest
from tidewater_s3 import region_keys as RK
from tidewater_s3 import setup
from tidewater_s3.aws import ALLOWED
from tidewater_s3.change import plan_adopt, plan_change, plan_fix
from tidewater_s3.check import check
from tidewater_s3.connect import tpl
from tidewater_s3.empty import plan_empty
from tidewater_s3.grants import plan_access
from tidewater_s3.key_health import standin_arn
from tidewater_s3.limits import plan_limit
from tidewater_s3.lock import plan_lock
from tidewater_s3.plan import Plan
from tidewater_s3.recipe import BucketRequest, PlanRefused, build_plan
from tidewater_s3.replication import plan_replication
from tidewater_s3.sample import SampleError
from tidewater_s3.settings import from_dict
from tidewater_s3.verify import describe

from test_partial_failure_replay import PERSON, apply, made, no_aws, plan, run  # noqa: F401

ACCOUNT, REGION = "111122223333", "us-east-1"
ALIAS = f"arn:aws:kms:{REGION}:{ACCOUNT}:alias/tidewater-buckets"
KEY = standin_arn(REGION, ACCOUNT)
LEDGER = "ledger-prod-use1-f2a8"
SECRET = BucketRequest("sales", "exports", "dev", "confidential", 90, REGION)
PLAIN = replace(SECRET, sensitivity="internal")


class Kms:
    """KMS with one key; asked counts the looks."""

    def __init__(self, arn=KEY, error=None):
        self.arn, self.error, self.asked = arn, error, []

    def describe_key(self, KeyId):
        self.asked.append(KeyId)
        if self.error:
            raise SampleError(self.error)
        return {"KeyMetadata": {"Arn": self.arn}}


def asking(kms, **kw):
    return RK.naming(from_dict({"regions": [REGION], "kms_keys": {REGION: ALIAS}, **kw}), lambda region: kms)


def key_of(p):
    rule = next(c for c in p.calls if c.operation == "PutBucketEncryption").parameters
    return rule["ServerSideEncryptionConfiguration"]["Rules"][0]["ApplyServerSideEncryptionByDefault"].get("KMSMasterKeyID")


def config(sm, name):
    return sm.aws.world.buckets[name]["config"]


def default(sm, name):
    return config(sm, name)["encryption"]["Rules"][0]["ApplyServerSideEncryptionByDefault"]


def by_alias(sm, name=LEDGER):
    """The bucket as an earlier version made it."""
    assert default(sm, name)["KMSMasterKeyID"] == KEY
    default(sm, name)["KMSMasterKeyID"] = ALIAS


def checked(sm, aws, **kw):
    result = check(aws.s3, ACCOUNT, sm.settings, kms_for=lambda r: aws.client("kms", r), fix_plans=True, **kw)
    return next(b for b in result.buckets if b["bucket"] == LEDGER), result.plans.get(LEDGER)


def words(p):
    return json.dumps(p.to_dict())


# ------------------------------------------------------------ what is set on a bucket

def test_a_new_bucket_is_given_the_keys_own_arn():
    kms = Kms()
    p = build_plan(SECRET, asking(kms), ACCOUNT)
    assert key_of(p) == KEY == p.expected["encryption"]["kms_key"] and "alias/" not in words(p)
    assert kms.asked == [ALIAS]


def test_a_bucket_without_the_key_asks_kms_nothing():
    kms = Kms(error="AccessDeniedException")
    assert key_of(build_plan(PLAIN, asking(kms), ACCOUNT)) is None and kms.asked == []


def test_a_key_named_by_arn_in_the_settings_is_used_as_it_is():
    kms = Kms(error="AccessDeniedException")
    s = RK.naming(from_dict({"regions": [REGION], "kms_keys": {REGION: KEY}}), lambda region: kms)
    assert key_of(build_plan(SECRET, s, ACCOUNT)) == KEY and kms.asked == []


def test_every_made_up_bucket_with_the_key_names_it_by_arn(made):
    sm, *_ = made()
    keys = [d["KMSMasterKeyID"] for b in sm.aws.world.buckets.values() for r in (b["config"].get("encryption") or {}).get("Rules", [])
            if (d := r["ApplyServerSideEncryptionByDefault"]).get("KMSMasterKeyID")]
    assert keys and all(":key/" in k for k in keys)


def test_adopt_and_change_set_the_arn(made):
    sm, aws, tool = made()
    adopted = plan_adopt(aws.s3, ACCOUNT, tool.s, "old-website-backup-2019", replace(SECRET, region=""))
    changed = plan_change(aws.s3, ACCOUNT, tool.s, "chen-li-dev-use1-a9r4", sensitivity="confidential")
    assert key_of(adopted) == key_of(changed) == KEY
    assert "alias/" not in json.dumps([c.parameters for p in (adopted, changed) for c in p.calls])


def test_a_new_bucket_from_the_page_and_from_the_terminal(made):
    sm, aws, tool = made()
    doc = plan(tool, {"action": "create", "fields": {"scope": "personal", "owner": "chen-li", "environment": "dev",
                                                       "sensitivity": "confidential", "retention": "30", "region": REGION}})
    assert key_of(Plan.from_dict(doc["plan"])) == KEY
    code, text = run(["new", "--owner", "chen-li", "--environment", "dev", "--sensitivity", "confidential", "--region", REGION,
                      "--name", "a-secret-bucket", "--apply", "--confirm", "a-secret-bucket"], aws)
    assert code == 0, text
    assert default(sm, "a-secret-bucket")["KMSMasterKeyID"] == KEY


def test_the_copies_key_is_named_by_arn_too(made):
    sm, aws, tool = made()
    copies = next(n for n in sm.aws.world.buckets if n != LEDGER and n.startswith("ledger-"))
    region = sm.aws.world.buckets[copies]["region"]
    alias = ALIAS.replace(REGION, region)
    default(sm, copies)["KMSMasterKeyID"] = alias        # the destination is an earlier version's
    config(sm, LEDGER).pop("replication", None)
    p = plan_replication(aws, ACCOUNT, tool.s, LEDGER, copies)
    put = next(c for c in p.calls if c.operation == "PutBucketReplication")
    [rule] = put.parameters["ReplicationConfiguration"]["Rules"]
    assert rule["Destination"]["EncryptionConfiguration"] == {"ReplicaKmsKeyID": standin_arn(region, ACCOUNT)}


# ------------------------------------------------------------ a bucket an earlier version named by the alias

def test_the_check_calls_it_a_difference_and_changes_nothing(made):
    sm, aws, _ = made()
    assert checked(sm, aws)[0]["status"] == "ok"
    by_alias(sm)
    was, aws.seen[:] = copy.deepcopy(config(sm, LEDGER)), []
    entry, repair = checked(sm, aws)
    assert entry["status"] == "differs" and [d["setting"] for d in entry["differences"]] == ["encryption"]
    assert entry["message"].startswith("1 setting differs from the recipe." + RK.BY_ALIAS)
    assert aws.writes() == [] and config(sm, LEDGER) == was
    assert [c.operation for c in repair.calls] == ["PutBucketEncryption"] and key_of(repair) == KEY
    assert RK.RENAMED in repair.notes


def test_the_repair_a_person_confirms_puts_it_right(made):
    sm, aws, tool = made()
    by_alias(sm)
    assert apply(tool, plan(tool, {"action": "fix", "bucket": LEDGER}))["status"] == "done"
    assert default(sm, LEDGER) == {"SSEAlgorithm": "aws:kms", "KMSMasterKeyID": KEY}
    assert checked(sm, aws)[0]["status"] == "ok"


def test_the_bucket_page_says_the_same(made):
    sm, _, tool = made()
    by_alias(sm)
    found = describe(sm.aws.s3(REGION), LEDGER, ACCOUNT)
    [d] = tool._live_differences(LEDGER, REGION, found["tags"], ACCOUNT, found)
    assert d["setting"] == "encryption" and d["expected"]["kms_key"] == KEY


def test_access_already_given_does_not_stop_the_repair(made):
    """Grants hang on the key itself; "revoke access before changing encryption" is for a change of key."""
    sm, aws, tool = made()
    kms_for = lambda r: aws.client("kms", r)  # noqa: E731
    role = f"arn:aws:iam::{ACCOUNT}:role/reader"
    by_alias(sm)
    given = plan_access(aws.s3, ACCOUNT, tool.s, LEDGER, role, "read", kms_for=kms_for)      # still offered on such a bucket
    assert tool.apply({"plan": tool._planned(given)["plan"]}, PERSON)["status"] == "done"
    grants = copy.deepcopy(sm.aws.world.grants)
    assert grants
    assert apply(tool, plan(tool, {"action": "fix", "bucket": LEDGER}))["status"] == "done"
    assert default(sm, LEDGER)["KMSMasterKeyID"] == KEY and sm.aws.world.grants == grants
    assert checked(sm, aws)[0]["status"] == "ok"
    default(sm, LEDGER)["KMSMasterKeyID"] = KEY[:-1] + "9"       # another key: access must go first, as before
    with pytest.raises(PlanRefused, match="revoke access before changing encryption"):
        plan_fix(aws.s3(REGION), ACCOUNT, tool.s, LEDGER, REGION)


def test_a_limit_a_lock_and_emptying_leave_the_encryption_alone(made):
    sm, aws, tool = made()
    by_alias(sm)
    config(sm, LEDGER).pop("replication", None)
    plans = [plan_limit(aws.s3, ACCOUNT, tool.s, LEDGER, 5), plan_empty(aws.s3, ACCOUNT, tool.s, LEDGER)]
    if "object_lock" not in config(sm, LEDGER):
        plans.append(plan_lock(aws.s3, ACCOUNT, tool.s, LEDGER, "governance"))
    assert "PutBucketEncryption" not in {c.operation for p in plans for c in p.calls}


# ------------------------------------------------------------ a replication rule an earlier version made

def copying(sm, tool, aws, **asked):
    """LEDGER copies to the other ledger bucket; its rule and the alias of the key there."""
    copies = next(n for n in sm.aws.world.buckets if n != LEDGER and n.startswith("ledger-"))
    config(sm, LEDGER).pop("replication", None)
    p = plan_replication(aws, ACCOUNT, tool.s, LEDGER, copies, **asked)
    assert tool.apply({"plan": tool._planned(p)["plan"], "confirm": LEDGER}, PERSON)["status"] == "done"
    [rule] = config(sm, LEDGER)["replication"]["Rules"]
    return copies, rule, ALIAS.replace(REGION, sm.aws.world.buckets[copies]["region"])


def test_the_check_says_when_a_rule_names_the_copies_key_by_its_alias(made):
    sm, aws, tool = made()
    asked = {"folder": "raw/", "storage_class": "STANDARD_IA", "deletes": True}
    copies, rule, alias = copying(sm, tool, aws, **asked)
    look = lambda: checked(sm, aws, copies_for=aws.client)  # noqa: E731
    assert look()[0]["status"] == "ok"
    key = rule["Destination"]["EncryptionConfiguration"]
    arn, key["ReplicaKmsKeyID"] = key["ReplicaKmsKeyID"], alias          # as an earlier version made it
    aws.seen[:] = []
    entry, repair = look()
    assert entry["status"] == "differs" and repair is None and aws.writes() == []
    assert entry["differences"] == [{"setting": "Replication key", "expected": "the key's own ARN", "found": "the key's alias"}]
    command = f"tw-s3 replicate {LEDGER} {copies} --folder raw/ --storage-class STANDARD_IA --deletes"
    assert entry["message"].startswith("Its settings are as the recipe says, but its replication needs a look. Replication: The rule")
    assert f"{command} (it shows the plan" in entry["message"] and entry["message"].count("Replication: ") == 1
    page = tool._detail(LEDGER)
    [line] = [f for f in page["facts"] if f["label"] == "Replication key"]
    code, text = run(["copy-jobs", LEDGER], aws)
    assert code == 0 and f"  REPLICATION KEY: {line['value']}\n    What to do: {line['details']}\n" in text
    assert "Nothing found that keeps S3 from copying new files." in text and "REPLICATION PROBLEM" not in text
    copying_now = json.loads(run(["copy-jobs", LEDGER, "--json"], aws)[1])["copying"]
    assert copying_now["causes"] == [] and copying_now["key_by_alias"] == [{"says": line["value"], "fix": line["details"]}]
    assert command in line["details"] and page["status"] == "Its replication needs a look"
    code, text = run([*command.split()[1:], "--apply", "--confirm", LEDGER], aws)       # the command as it is given
    assert code == 0, text
    assert "REPLICATION KEY" not in run(["copy-jobs", LEDGER], aws)[1]
    [now] = config(sm, LEDGER)["replication"]["Rules"]
    assert now["Destination"]["EncryptionConfiguration"]["ReplicaKmsKeyID"] == arn and look()[0]["status"] == "ok"
    assert (now["Filter"], now["Destination"]["StorageClass"], now["DeleteMarkerReplication"]) == (
        {"Prefix": "raw/"}, "STANDARD_IA", {"Status": "Enabled"})


def test_a_rule_whose_alias_is_gone_is_said_once_as_a_cause(made):
    sm, aws, tool = made()
    _, rule, alias = copying(sm, tool, aws)
    rule["Destination"]["EncryptionConfiguration"]["ReplicaKmsKeyID"] = alias
    sm.aws.world.key_states[alias] = "NotFoundException"
    entry, _ = checked(sm, aws, copies_for=aws.client)
    assert [d["setting"] for d in entry["differences"] if d["setting"].startswith("Replication")] == ["Replication"]
    assert "names the copies' encryption key by the key's alias" not in entry["message"]
    text = run(["copy-jobs", LEDGER], aws)[1]
    assert "REPLICATION PROBLEM: " in text and "REPLICATION KEY" not in text


def test_a_rule_made_by_hand_or_another_alias_is_left_alone(made):
    """Setting replication again names only the settings' key by its ARN, and replaces rules somebody else made."""
    sm, aws, tool = made()
    _, rule, alias = copying(sm, tool, aws)
    for ident, key in ((rule["ID"], alias + "-of-theirs"), ("by-hand", alias)):
        rule["ID"], rule["Destination"]["EncryptionConfiguration"]["ReplicaKmsKeyID"] = ident, key
        entry, _ = checked(sm, aws, copies_for=aws.client)
        assert "Replication key" not in [d["setting"] for d in entry["differences"]]
        assert json.loads(run(["copy-jobs", LEDGER, "--json"], aws)[1])["copying"]["key_by_alias"] == []


# ------------------------------------------------------------ the alias gone, or KMS refusing

@pytest.mark.parametrize("code, says", [("NotFoundException", "AWS has no key named alias/tidewater-buckets in us-east-1 any more"),
                                        ("AccessDeniedException", "this tool may not look up the encryption key in us-east-1")])
def test_a_key_that_cannot_be_looked_up_refuses_the_plan(code, says):
    with pytest.raises(PlanRefused, match=says):
        build_plan(SECRET, asking(Kms(error=code)), ACCOUNT)


def test_an_answer_that_is_none_is_raised_as_it_is():
    with pytest.raises(SampleError):
        build_plan(SECRET, asking(Kms(error="ThrottlingException")), ACCOUNT)


@pytest.mark.parametrize("code", ["NotFoundException", "AccessDeniedException"])
def test_a_bucket_by_arn_is_no_difference_once_the_alias_is_gone(made, code):
    sm, aws, tool = made()
    sm.aws.world.key_states[ALIAS] = code
    entry, repair = checked(sm, aws)
    assert "encryption" not in [d["setting"] for d in entry["differences"]] and repair is None
    assert entry["message"].startswith("As the recipe says." + RK.NOT_COMPARED)
    assert plan_limit(aws.s3, ACCOUNT, tool.s, LEDGER, 5).calls


# ------------------------------------------------------------ plans made without AWS, or by an earlier version

def test_an_offline_plan_says_so_and_apply_fills_the_arn_in(made, tmp_path):
    sm, aws, _ = made()
    file = tmp_path / "plan.json"
    code, text = run(["new", "--owner", "chen-li", "--environment", "dev", "--sensitivity", "confidential", "--region", REGION,
                      "--name", "a-secret-bucket", "--offline", "--plan-file", str(file), "--details"], aws)
    assert code == 0 and "The key's own ARN is filled in when the plan is applied." in text, text
    assert key_of(Plan.read(file)) == ALIAS
    code, text = run(["apply", str(file), "--confirm", "a-secret-bucket"], aws)
    assert code == 0, text
    assert default(sm, "a-secret-bucket")["KMSMasterKeyID"] == KEY


def test_nothing_is_made_when_apply_cannot_look_the_key_up(made, tmp_path):
    sm, aws, _ = made()
    file = tmp_path / "plan.json"
    run(["new", "--owner", "chen-li", "--environment", "dev", "--sensitivity", "confidential", "--region", REGION,
         "--name", "a-secret-bucket", "--offline", "--plan-file", str(file)], aws)
    sm.aws.world.key_states[ALIAS] = "NotFoundException"
    code, text = run(["apply", str(file), "--confirm", "a-secret-bucket"], aws)
    assert code == 1 and "Could not look up the encryption key, so nothing was changed: AWS has no key named" in text
    assert "a-secret-bucket" not in sm.aws.world.buckets


def test_settings_that_cannot_ask_never_write_the_alias_over_an_arn(made):
    """A program of one's own may give plain settings."""
    sm, aws, tool = made()
    plain = RK.as_written(tool.s)
    assert plan_fix(aws.s3(REGION), ACCOUNT, plain, LEDGER, REGION).calls == ()


# ------------------------------------------------------------ asking KMS, and the settings

def test_the_answer_is_kept_a_while_then_asked_again(monkeypatch):
    now, kms = [1000.0], Kms()
    monkeypatch.setattr(RK.time, "monotonic", lambda: now[0])
    s = asking(kms)
    assert [RK.arn_for(s, REGION) for _ in range(3)] == [KEY] * 3 and len(kms.asked) == 1
    kms.arn = KEY[:-1] + "9"        # the alias was pointed at another key
    now[0] += RK.KEPT_SECONDS + 1
    assert RK.arn_for(s, REGION) == kms.arn


def test_the_settings_read_as_before():
    plain = from_dict({"regions": [REGION], "kms_keys": {REGION: ALIAS}})
    s = RK.naming(plain, lambda region: Kms())
    assert s == plain and s.to_dict() == plain.to_dict() and s.kms_keys[REGION] == ALIAS
    assert setup.role_policy(s) == setup.role_policy(plain)


# ------------------------------------------------------------ the role's rights, on both kinds of install

def may(role, action, key, aliases):
    """Whether the role may do this on a key with these aliases: every Allow, with the alias condition read."""
    def holds(st):
        cond = (st.get("Condition") or {}).get("ForAnyValue:StringEquals", {}).get("kms:ResourceAliases")
        resource = st["Resource"]
        there = key.startswith(resource[:-1]) if resource.endswith("*") else key == resource
        return there and (cond is None or cond in aliases)
    kms = [st for st in role["Statement"] if action in st["Action"] and str(st.get("Resource", "")).startswith("arn:aws:kms:")]
    return any(st["Effect"] == "Allow" and holds(st) for st in kms)


OPTIONS = [{}, {"owner_directory": "identity-center"}, {"owner_directory": "identity-center", "group_grants": True},
           {"scan_buckets": ["example-uploads"]}, {"access_log_buckets": {REGION: "example-logs"}}, {"kms_everywhere": True}]


@pytest.mark.parametrize("option", OPTIONS, ids=lambda o: "+".join(o) or "plain")
@pytest.mark.parametrize("install", ["setup file", "tw-s3 setup"])
def test_the_role_may_do_all_the_tool_asks_of_the_key_by_its_arn(install, option):
    base = from_dict({"regions": [REGION], **option})
    if install == "setup file":
        s = tpl.settings_for(ACCOUNT, REGION, base)
    else:
        found = setup.plan_setup(base, None, ACCOUNT, kms=True)
        s = replace(base, kms_keys=found.settings_lines["kms_keys"])
    assert s.kms_keys == {REGION: ALIAS}           # where the ARN comes from: this alias, asked with DescribeKey
    role = setup.role_policy(s)
    asked = {"kms:" + op for op in ALLOWED["kms"]}
    assert "kms:DescribeKey" in asked
    for action in asked:
        assert may(role, action, KEY, ["alias/tidewater-buckets"]), action
        assert not may(role, action, KEY, ["alias/somebody-elses"]), action
