"""What keeps S3 from copying a bucket's files, named on the bucket page with what to do: the role is gone or S3 may not use
it, versioning is off at either end, the destination is gone, the key for the copies is in another region or does not
work. And how many copies failed, where S3 counts them.

Runs on the made-up account of sample mode, and on Moto in the extra run (TW_S3_TEST_MOTO=1). Offline either way. Moto
copies nothing, so failed copies are put in its CloudWatch by hand.
"""

import json
from datetime import datetime, timedelta, timezone

import pytest
from tidewater_toolkit.testing import ACCOUNT

from tidewater_s3 import metric_shapes as SHAPES
from tidewater_s3 import replication_health as H
from tidewater_s3.recipe import BucketRequest, build_plan
from tidewater_s3.apply import apply_plan
from tidewater_s3.check import CheckStopped, check
from tidewater_s3.cli import _check_text
from tidewater_s3.replication import RULE_ID
from tidewater_s3.settings import Settings
from tidewater_s3.setup import replication_trust, role_policy

from test_page_api import get, service  # noqa: F401  (the fixture: the service over Moto or the sample account)
from test_s3_round_trip import backend  # noqa: F401  (the fixture: Moto, or the sample with no network)

REGION, AWAY, OTHER = "us-east-1", "eu-west-1", "444455556666"
NAME, DEST = "copies-dev-use1-a7f3", "copies-dr-use1-b8g4"
ROLE_NAME = "tidewater-s3-replication"
ROLE = f"arn:aws:iam::{ACCOUNT}:role/{ROLE_NAME}"
KEY = f"arn:aws:kms:{REGION}:{ACCOUNT}:key/00000000-1111-2222-3333-44444444abc0"
KMS_ON = {"SourceSelectionCriteria": {"SseKmsEncryptedObjects": {"Status": "Enabled"}}}


# The key policy KMS gives a new key: the account decides with IAM.
OPEN = {"Statement": [{"Effect": "Allow", "Principal": {"AWS": f"arn:aws:iam::{ACCOUNT}:root"}, "Action": "kms:*", "Resource": "*"}]}


class Refused(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code, "Message": "AWS's own words, never shown"}}


def rule(dest=DEST, ident=RULE_ID, status="Enabled", key=None, metrics=False, account=None):
    return {"ID": ident, "Priority": 1, "Status": status, "Filter": {"Prefix": ""},
            "DeleteMarkerReplication": {"Status": "Disabled"}, **(KMS_ON if key else {}),
            "Destination": {"Bucket": f"arn:aws:s3:::{dest}", **({"Account": account} if account else {}),
                            **({"EncryptionConfiguration": {"ReplicaKmsKeyID": key}} if key else {}),
                            **({"Metrics": {"Status": "Enabled"}} if metrics else {})}}


def config(*rules, role=ROLE):
    return {"Role": role, "Rules": list(rules) or [rule()]}


class Aws:
    """Every client in one, each answer settable; an exception is raised. Keeps what was asked."""

    def __init__(self, **answers):
        self.answers = {"role": {"AssumeRolePolicyDocument": replication_trust(ACCOUNT)}, "location": None,
                        "versioning": "Enabled", "key": {"KeyState": "Enabled"}, "policy": OPEN, "grants": [],
                        "lock_here": None, "lock_there": None, **answers}
        self.asked = []

    def __call__(self, service, region):
        self.asked.append((service, region))
        return self

    def _give(self, what):
        answer = self.answers[what]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def get_role(self, RoleName):
        return {"Role": self._give("role")}

    def get_bucket_location(self, Bucket, ExpectedBucketOwner):
        return {"LocationConstraint": self._give("location")}

    def get_bucket_versioning(self, Bucket, ExpectedBucketOwner):
        state = self._give("versioning")
        return {"Status": state} if state else {}

    def get_object_lock_configuration(self, Bucket, ExpectedBucketOwner):
        lock = self._give("lock_here" if Bucket == NAME else "lock_there")
        if not lock:
            raise Refused("ObjectLockConfigurationNotFoundError")
        return {"ObjectLockConfiguration": {"ObjectLockEnabled": "Enabled"}}

    def describe_key(self, KeyId):
        return {"KeyMetadata": {"Arn": KeyId, **self._give("key")}}

    def get_key_policy(self, KeyId, PolicyName):
        return {"Policy": json.dumps(self._give("policy"))}

    def list_grants(self, KeyId, **kw):
        return {"Grants": self._give("grants"), "Truncated": False}


def look(conf=None, **answers):
    aws = Aws(**answers)
    return H.look(aws, conf or config(), "Enabled", NAME, REGION, ACCOUNT, ROLE_NAME), aws


# ------------------------------------------------------------ each cause

NO_TRUST = {"Statement": [{"Effect": "Allow", "Principal": {"Service": "ec2.amazonaws.com"}, "Action": "sts:AssumeRole"}]}
CAUSES = {
    "role gone": ({}, {"role": Refused("NoSuchEntity")}, f"role S3 copies with is gone ({ROLE_NAME})", "tw-s3 setup --replication"),
    "role shut": ({}, {"role": {"AssumeRolePolicyDocument": NO_TRUST}}, "trust does not name S3", "puts the trust back"),
    "off here": ({"versioning": None}, {}, "Versioning is off in this bucket", "repair plan"),
    "paused here": ({"versioning": "Suspended"}, {}, "Versioning is off in this bucket", "repair plan"),
    "off there": ({}, {"versioning": None}, f"Versioning is off at the destination ({DEST})", "Turn it on there"),
    "paused there": ({}, {"versioning": "Suspended"}, f"Versioning is off at the destination ({DEST})", "Turn it on there"),
    "gone": ({}, {"location": Refused("NoSuchBucket")}, f"there is no bucket {DEST}", "DEST|off"),
    "key elsewhere": ({"conf": config(rule(key=KEY))}, {"location": AWAY},
                      f"in another region ({REGION}) than the destination ({AWAY})", f"tw-s3 replicate {NAME} {DEST}"),
    "key off": ({"conf": config(rule(key=KEY))}, {"key": {"KeyState": "Disabled"}}, "copies is disabled", "aws kms enable-key"),
    "key gone": ({"conf": config(rule(key=KEY))}, {"key": Refused("NotFoundException")}, "not there (deleted?)",
                 f"tw-s3 replicate {NAME} {DEST}"),
    "key cut off": ({"conf": config(rule(key=KEY))}, {"key": {"KeyState": "Unavailable"}}, "cut off from its key store",
                    "in AWS KMS."),
}


@pytest.mark.parametrize("case", CAUSES)
def test_each_cause_is_named_with_its_fix(case):
    kw, answers, says, fix = CAUSES[case]
    found = H.look(Aws(**answers), kw.get("conf") or config(), kw.get("versioning", "Enabled"), NAME, REGION, ACCOUNT, ROLE_NAME)
    problem, = found.problems
    assert says in problem.says and fix in problem.fix and not found.unread
    assert not problem.says.endswith(".") and ".." not in problem.fix and "own words" not in problem.says


def test_a_replication_that_works_says_nothing():
    found, aws = look(config(rule(key=KEY)))
    assert not found.problems and not found.unread
    assert {s for s, _ in aws.asked} == {"iam", "s3", "kms"}


def test_several_causes_are_all_named():
    aws = Aws(role=Refused("NoSuchEntity"), versioning=None, key={"KeyState": "Disabled"})
    found = H.look(aws, config(rule(key=KEY)), "Suspended", NAME, REGION, ACCOUNT, ROLE_NAME)
    assert len(found.problems) == 4


@pytest.mark.parametrize("conf", [None, {}, {"Role": ROLE, "Rules": []}, config(rule(status="Disabled"))])
def test_no_rule_switched_on_asks_nothing(conf):
    aws = Aws()
    found = H.look(aws, conf, None, NAME, REGION, ACCOUNT, ROLE_NAME)
    assert not found.problems and not found.unread and not aws.asked


def test_a_key_is_looked_at_only_where_the_rule_uses_it():
    """A rule that leaves KMS files out never uses its key."""
    unused = rule(key=KEY)
    del unused["SourceSelectionCriteria"]
    found, aws = look(config(unused), key={"KeyState": "Disabled"})
    assert not found.problems and "kms" not in {s for s, _ in aws.asked}


def test_another_accounts_key_that_works_is_somebodys_choice():
    found, _ = look(config(rule(key=KEY.replace(ACCOUNT, OTHER))))
    assert not found.problems and not found.unread


def test_each_destination_is_looked_at_once_and_no_more_than_ten():
    _, aws = look(config(rule(), rule(ident="b")))
    assert aws.asked.count(("s3", REGION)) == 3                         # the bucket's own lock, the other's region, its versioning
    found, aws = look(config(*[rule(f"copies-{i}", f"r{i}") for i in range(12)]))
    assert aws.asked.count(("s3", REGION)) == 21 and "first 10 of 12" in found.unread[0]


@pytest.mark.parametrize("answers, conf, words", [
    ({"role": Refused("AccessDenied")}, config(), "tw-s3 setup gives the tool's role that permission"),
    ({"role": Refused("AccessDenied")}, config(role=ROLE + "-by-hand"), f"only at its own, {ROLE_NAME}"),
    ({"role": Refused("Throttling")}, config(), "just now"),
    ({}, config(role=ROLE.replace(ACCOUNT, OTHER)), "another account"),
    ({"location": Refused("AccessDenied")}, config(), "belongs to another account, or"),
    ({"location": Refused("SlowDown")}, config(), "just now"),
    ({}, config(rule(account=OTHER)), "in another account"),
    ({"key": Refused("AccessDeniedException")}, config(rule(key=KEY)), "may not read it"),
    ({"key": Refused("ThrottlingException")}, config(rule(key=KEY)), "just now"),
])
def test_what_could_not_be_looked_at_is_said_not_called_a_problem(answers, conf, words):
    found, _ = look(conf, **answers)
    note, = found.unread
    assert not found.problems and words in note and "own words" not in note and OTHER not in note


@pytest.mark.parametrize("there, part", [("cn-north-1", "AWS China"), ("us-gov-west-1", "AWS GovCloud (US)")])
def test_a_destination_outside_the_standard_regions_is_said_and_never_asked(there, part):
    found, aws = look(config(rule(key=KEY)), location=there, versioning=Refused("InvalidToken"))
    note, = found.unread
    assert not found.problems and note.startswith(f"{DEST} is not looked at: {there} is in {part}, ") and note.endswith("us-east-1.")
    assert there not in [region for _, region in aws.asked] and not found.regions


def test_a_destination_in_a_region_that_is_off_is_said_and_asked_once():
    off, aws = {}, Aws(location="me-south-1", versioning=Refused("InvalidToken"))
    for asked in (1, 1):        # the second look knows, and does not ask there again
        found = H.look(aws, config(rule(key=KEY)), "Enabled", NAME, REGION, ACCOUNT, ROLE_NAME, off=off)
        note, = found.unread
        assert not found.problems and note.startswith(f"{DEST} is not looked at: The region me-south-1 looks turned off")
        assert off == {"me-south-1": "InvalidToken"} and [r for _, r in aws.asked].count("me-south-1") == asked
    found, _ = look(location="me-south-1", versioning=Refused("SlowDown"))      # any other answer from there is not "off"
    assert "just now" in found.unread[0]
    found, _ = look(location=AWAY, versioning=Refused("InvalidToken"))          # nor is that answer from a region always on
    assert "just now" in found.unread[0]


def test_a_role_made_by_hand_that_is_gone_has_its_own_way_out():
    found, _ = look(config(role=ROLE + "-by-hand"), role=Refused("NoSuchEntity"))
    assert "in IAM" in found.problems[0].fix and "setup" not in found.problems[0].fix


@pytest.mark.parametrize("trust, may", [
    (replication_trust(ACCOUNT), True), (json.dumps(replication_trust(ACCOUNT)), True), (NO_TRUST, False),
    ({"Statement": {"Effect": "Allow", "Principal": "*", "Action": ["sts:*"]}}, True), ({"Statement": []}, False),
    ({"Statement": [{"Effect": "Deny", "Principal": {"Service": "s3.amazonaws.com"}, "Action": "sts:AssumeRole"}]}, False),
    ("not json", True), (None, True)])
def test_who_a_trust_lets_in(trust, may):
    assert H.s3_may_use(trust) is may


def test_the_role_may_look_at_the_replication_role_only():
    st, = [s for s in role_policy(Settings())["Statement"] if "iam:GetRole" in s["Action"]]
    assert st["Action"] == ["iam:GetRole"] and st["Resource"] == f"arn:aws:iam::*:role/{ROLE_NAME}"


# ------------------------------------------------------------ failed copies

NOW = datetime(2026, 12, 19, 10, 30, tzinfo=timezone.utc)


class CloudWatch:
    def __init__(self, *values):
        self.values, self.asked = values, {}

    def get_metric_data(self, **kw):
        self.asked = kw
        return {"MetricDataResults": [{"Id": q["Id"], "Timestamps": [NOW.replace(hour=0, minute=0)], "Values": [v],
                                       "StatusCode": "Complete"} for q, v in zip(kw["MetricDataQueries"], self.values)]}


def test_failed_copies_are_counted_for_rules_with_metrics():
    conf = config(rule(metrics=True), rule("copies-eu", "eu", metrics=True), rule(ident="plain"))
    cw = CloudWatch(1200.0, 3.0)
    got = H.failed(cw, conf, NAME, NOW)
    assert got == {DEST: 1200, "copies-eu": 3}
    assert H.failed_words(got) == f"1,203 in the last 7 days (1,200 to {DEST}, 3 to copies-eu)"
    assert "Counted for 2 of 3 rules" in H.failed_details(conf, NAME, 1203)
    assert all(SHAPES.problem(q) is None for q in cw.asked["MetricDataQueries"]) and len(cw.asked["MetricDataQueries"]) == 2
    assert cw.asked["StartTime"] == datetime(2026, 12, 13, tzinfo=timezone.utc) and cw.asked["EndTime"] > NOW


def test_no_failures_reads_as_none_counted():
    conf = config(rule(metrics=True))
    got = H.failed(CloudWatch(), conf, NAME, NOW)
    assert H.failed_words(got) == "none counted in the last 7 days"
    assert "--existing" not in H.failed_details(conf, NAME, 0)


# ------------------------------------------------------------ the bucket page

class Tool:
    """A managed bucket and its destination, over Moto or the made-up account."""

    def __init__(self, service, backend):  # noqa: F811
        self.service, self.world, self.aws = service, backend, service.tool.aws
        self.account = self.aws.account_id()
        self.role = ROLE.replace(ACCOUNT, self.account)
        self.s3 = self.raw("s3")
        if backend is None:
            self.raw("iam").create_role(RoleName=ROLE_NAME, AssumeRolePolicyDocument=json.dumps(replication_trust(self.account)))
        for name in (NAME, DEST):
            made = apply_plan(build_plan(BucketRequest(owner="sam", purpose="copies", environment="dev", region=REGION,
                                                       sensitivity="internal", retention_days=90), service.tool.s, self.account,
                                         name=name),
                              self.aws.s3(REGION), self.account, settings=service.tool.s, sleep=lambda s: None)
            assert made.status == "done", made.message
        self.replicate(rule())

    def raw(self, service):
        client = self.aws.client(service, REGION)
        return getattr(client, "_client", client)

    def replicate(self, *rules):
        self.s3.put_bucket_replication(Bucket=NAME, ReplicationConfiguration=config(*rules, role=self.role))

    def drop_role(self):
        if self.world is None:
            self.raw("iam").delete_role(RoleName=ROLE_NAME)
        else:
            self.world.roles[ROLE_NAME] = "NoSuchEntity"

    def fail(self, n):
        when = datetime.now(timezone.utc) - timedelta(days=1)
        if self.world is None:
            import boto3
            boto3.client("cloudwatch", region_name=REGION).put_metric_data(Namespace="AWS/S3", MetricData=[{
                "MetricName": "OperationsFailedReplication", "Timestamp": when, "Value": n, "Unit": "Count",
                "Dimensions": [{"Name": "SourceBucket", "Value": NAME}, {"Name": "DestinationBucket", "Value": DEST},
                               {"Name": "RuleId", "Value": RULE_ID}]}])
        else:
            self.world.failed_copies[(NAME, DEST, RULE_ID)] = n

    def page(self):
        doc = get(self.service, f"buckets/{NAME}", 200)
        return doc, {f["label"]: f for f in doc["facts"]}

    def check(self, **kw):
        return check(self.aws.s3, self.account, self.service.tool.s, kms_for=lambda r: self.aws.client("kms", r),
                     copies_for=self.aws.client, **kw)

    def rows(self, result):
        """The Buckets list after that check was kept, as the nightly check keeps it: name -> its row."""
        self.service.tool.state.save_check({"status": "clean" if result.clean else "differences", **result.to_dict()})
        return {r["key"]: r for r in get(self.service, "buckets", 200)["rows"]}


@pytest.fixture
def tool(service, backend):  # noqa: F811
    return Tool(service, backend)


def test_a_replication_that_works_adds_no_line(tool):
    doc, facts = tool.page()
    assert H.PROBLEM not in facts and H.FAILED not in facts and doc["status"] == "As set up"
    assert "Failed copies are not counted here" in facts["Replication"]["details"]


def test_a_missing_role_is_named_on_the_page(tool):
    tool.drop_role()
    doc, facts = tool.page()
    assert facts[H.PROBLEM]["value"] == f"The role S3 copies with is gone ({ROLE_NAME}), so every copy fails."
    assert "tw-s3 setup --replication" in facts[H.PROBLEM]["details"]
    assert doc["status"] == "Its replication needs a look" and doc["tone"] == "attention"
    assert "repair" not in {a["key"] for a in doc["actions"]}       # this bucket's repair would change nothing


def test_versioning_paused_at_the_destination_is_named(tool):
    tool.s3.put_bucket_versioning(Bucket=DEST, VersioningConfiguration={"Status": "Suspended"})
    doc, facts = tool.page()
    assert f"off at the destination ({DEST})" in facts[H.PROBLEM]["value"] and doc["status"] == "Its replication needs a look"


def test_versioning_paused_here_keeps_the_repair(tool):
    tool.s3.put_bucket_versioning(Bucket=NAME, VersioningConfiguration={"Status": "Suspended"})
    doc, facts = tool.page()
    assert "off in this bucket" in facts[H.PROBLEM]["value"] and "Differs: versioning" in facts
    assert "repair" in {a["key"] for a in doc["actions"]}


def test_a_key_in_another_region_is_named(tool, monkeypatch):
    """Moto gives a rule back without its KMS part, so the rule is handed to the page as S3 gives it."""
    monkeypatch.setattr("tidewater_s3.web.replication", lambda *a: config(rule(key=KEY.replace(REGION, AWAY)), role=tool.role))
    _, facts = tool.page()
    assert f"in another region ({AWAY}) than the destination ({REGION})" in facts[H.PROBLEM]["value"]


def test_a_destination_that_is_gone_is_named(tool):
    tool.replicate(rule("copies-gone-use1-c9h5"))
    _, facts = tool.page()
    assert "there is no bucket copies-gone-use1-c9h5" in facts[H.PROBLEM]["value"]


def test_failed_copies_are_counted_on_the_page(tool):
    tool.replicate(rule(metrics=True))
    _, facts = tool.page()
    assert facts[H.FAILED]["value"] == "none counted in the last 7 days"
    tool.fail(4)
    doc, facts = tool.page()
    assert facts[H.FAILED]["value"] == "4 in the last 7 days"
    assert f"tw-s3 files {NAME} --replication" in facts[H.FAILED]["details"] and "not counted" not in facts["Replication"]["details"]
    assert doc["status"] == "As set up"        # they may have been copied since


def test_the_page_shows_when_cloudwatch_does_not_answer(tool, monkeypatch):
    tool.replicate(rule(metrics=True))

    def refuse(*a, **kw):
        raise Refused("Throttling")
    monkeypatch.setattr(H, "failed", refuse)
    _, facts = tool.page()
    assert facts[H.FAILED]["value"] and "Throttling" not in facts[H.FAILED]["value"] and "Versioning" in str(facts)


# ------------------------------------------------------------ the check, and so the Buckets list

def by_name(result):
    return {b["bucket"]: b for b in result.buckets}


def test_a_replication_that_works_leaves_the_check_clean(tool):
    result = tool.check()
    assert result.clean and by_name(result)[NAME]["message"] == "As the recipe says."
    assert "In sync" in json.dumps(tool.rows(result)[NAME])


def test_a_missing_role_is_a_difference_in_the_check_and_the_list(tool):
    tool.drop_role()
    result = tool.check(fix_plans=True)
    entry = by_name(result)[NAME]
    assert not result.clean and entry["status"] == "differs" and not result.plans       # no repair plan would mend it
    assert entry["differences"] == [{"setting": "Replication", "expected": "rules S3 can copy with",
                                     "found": "1 cause that stops copies"}]
    assert entry["message"].startswith("Its settings are as the recipe says, but its replication needs a look. Replication: "
                                       f"The role S3 copies with is gone ({ROLE_NAME}), so every copy fails. ")
    assert "tw-s3 setup --replication" in entry["message"]
    assert by_name(result)[DEST]["status"] == "ok"                                      # the other end is as it should be
    text = _check_text({"status": "differences", **result.to_dict()})
    assert "Replication: expected" in text and "1 cause that stops copies" in text and "Differences found" in text
    row = json.dumps(tool.rows(result)[NAME])
    assert "In sync" not in row and "Its replication needs a look" in row and '"fix"' not in row     # no repair plan makes the role


def test_two_causes_are_one_difference_with_both_named(tool):
    tool.drop_role()
    tool.s3.put_bucket_versioning(Bucket=DEST, VersioningConfiguration={"Status": "Suspended"})
    entry = by_name(tool.check())[NAME]
    assert [d["found"] for d in entry["differences"] if d["setting"] == "Replication"] == ["2 causes that stop copies"]
    assert entry["message"].count(" Replication: ") == 2 and f"off at the destination ({DEST})" in entry["message"]


def test_the_check_does_not_look_unless_asked_to(tool):
    tool.drop_role()
    result = check(tool.aws.s3, tool.account, tool.service.tool.s)
    assert result.clean


class NoCopies:
    """The bucket's client, but for one answer about its replication."""

    def __init__(self, client, answer):
        self.client, self.answer = client, answer

    def __getattr__(self, name):
        return getattr(self.client, name)

    def get_bucket_replication(self, **kw):
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def checked(tool, answer, **found):
    entry = {"status": "ok", "message": "As the recipe says.", "differences": []}
    aws = Aws(**found)
    H.check_entry(entry, aws, NoCopies(None, answer), NAME, REGION, ACCOUNT, ROLE_NAME, {"versioning": "Enabled"},
                  lambda e: "ExpiredToken" in str(e))
    return entry, aws


@pytest.mark.parametrize("answer", [Refused("ReplicationConfigurationNotFoundError"), {"ReplicationConfiguration": {}},
                                    {"ReplicationConfiguration": config(rule(status="Disabled"))}])
def test_a_bucket_without_rules_switched_on_costs_one_request(answer):
    entry, aws = checked(None, answer)
    assert entry == {"status": "ok", "message": "As the recipe says.", "differences": []} and not aws.asked


@pytest.mark.parametrize("error, words", [(Refused("AccessDenied"), "the tool's role may not read it."), (Refused("SlowDown"), "just now.")])
def test_rules_that_cannot_be_read_are_said_and_are_no_difference(error, words):
    entry, _ = checked(None, error)
    assert entry["status"] == "ok" and not entry["differences"]
    assert entry["message"] == "As the recipe says. Its replication could not be looked at" + (": " if "role" in words else " ") + words


def test_what_could_not_be_looked_at_is_said_and_is_no_difference():
    entry, _ = checked(None, {"ReplicationConfiguration": config()}, role=Refused("AccessDenied"))
    assert entry["status"] == "ok" and not entry["differences"]
    assert entry["message"] == f"As the recipe says. Part of its replication could not be looked at: tw-s3 copy-jobs {NAME} says what."


def test_a_sign_in_that_ran_out_stops_the_check():
    with pytest.raises(Refused):
        checked(None, Refused("ExpiredToken"))


def test_a_bucket_that_differs_already_keeps_its_count_and_gains_the_cause():
    entry = {"status": "differs", "message": "1 setting differs from the recipe.", "differences": [{"setting": "versioning"}]}
    H.check_entry(entry, Aws(role=Refused("NoSuchEntity")), NoCopies(None, {"ReplicationConfiguration": config()}), NAME, REGION,
                  ACCOUNT, ROLE_NAME, {"versioning": "Enabled"}, lambda e: False)
    assert len(entry["differences"]) == 2 and entry["message"].startswith("1 setting differs from the recipe. Replication: The role")


class Call:
    def __init__(self, operation):
        self.operation = operation


class APlan:
    def __init__(self, *operations):
        self.calls = [Call(o) for o in operations]


def test_an_applied_plan_keeps_the_cause_until_the_next_check_unless_it_touched_it():
    mine = {"setting": "Replication", "expected": "rules S3 can copy with", "found": "1 cause that stops copies"}
    before = {"differences": [mine, {"setting": "KMS key"}]}
    assert H.kept(before, APlan("PutBucketTagging")) == [mine]
    assert H.kept(before, APlan("PutBucketVersioning")) == [] and H.kept(before, APlan("PutBucketReplication")) == []
    assert H.kept({}, APlan()) == []
    named = {"setting": "Replication key", "expected": H.BY_ARN, "found": H.BY_ALIAS}       # versioning does not mend this one
    both = {"differences": [mine, named]}
    assert H.kept(both, APlan("PutBucketTagging")) == [mine, named] and H.kept(both, APlan("PutBucketVersioning")) == [named]
    assert H.kept(both, APlan("PutBucketReplication")) == []
