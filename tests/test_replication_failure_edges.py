"""Replication that fails or lags, said plainly with the next step: a KMS key
whose policy refuses the role S3 copies with, object lock on one side only, copies that are late, and tw-s3 copy-jobs, which
says on the command line what the bucket page says.

Runs on the made-up account of sample mode, and on Moto in the extra run (TW_S3_TEST_MOTO=1). Offline either way."""

import io
import json
from datetime import datetime, timedelta, timezone

import pytest
from tidewater_toolkit.testing import ACCOUNT

from tidewater_s3 import cli
from tidewater_s3 import copy_status as C
from tidewater_s3 import metric_shapes as SHAPES
from tidewater_s3 import replication_health as H
from tidewater_s3.replication import RULE_ID

from test_page_api import service  # noqa: F401  (the fixture: the service over Moto or the sample account)
from test_partial_failure_replay import no_aws  # noqa: F401
from test_replication_health import (AWAY, DEST, KEY, NAME, OPEN, OTHER, REGION, ROLE, ROLE_NAME, Aws, Refused, Tool, config, look,
                                     rule, tool)  # noqa: F401
from test_replication_view import BUCKET, store, tw  # noqa: F401
from test_s3_round_trip import backend  # noqa: F401

OWN_KEY = {"algorithm": "aws:kms", "kms_key": KEY.replace("abc0", "abc1")}
ROOT = f"arn:aws:iam::{ACCOUNT}:root"


def policy(*statements):
    return {"Statement": [{"Resource": "*", **s} for s in statements]}


def allow(who, *actions, **more):
    return {"Effect": "Allow", "Principal": {"AWS": who}, "Action": list(actions), **more}


def deny(who, *actions, **more):
    return {**allow(who, *actions, **more), "Effect": "Deny"}


SOMEONE = allow(f"arn:aws:iam::{ACCOUNT}:role/admin", "kms:*")


# ------------------------------------------------------------ a key that refuses the role

@pytest.mark.parametrize("doc", [
    policy(SOMEONE), policy(SOMEONE, allow(ROLE, "kms:Decrypt")), policy(allow(ROOT, "kms:Describe*")),
    policy(allow(ROOT, "kms:*"), deny(ROLE, "kms:Encrypt")), policy(allow(ROLE, "kms:*"), deny("*", "kms:Enc*")),
    # The role was deleted and made again: KMS keeps the old one's ID, which is nobody now.
    policy(SOMEONE, allow("AROAEXAMPLEEXAMPLE", "kms:Encrypt"))])
def test_a_key_that_refuses_the_role_is_named_with_the_way_out(doc):
    found, _ = look(config(rule(key=KEY)), policy=doc)
    problem, = found.problems
    assert f"refuses the role S3 copies with ({ROLE_NAME})" in problem.says and f"not copied to {DEST}" in problem.says
    assert ROLE in problem.fix and "kms:Encrypt" in problem.fix and KEY in problem.fix and not found.unread


@pytest.mark.parametrize("doc", [
    OPEN, policy(allow(ROLE, "kms:Encrypt")), policy(allow(ACCOUNT, "KMS:*")), policy(allow("*", "*")),
    policy(allow(ROLE, "kms:Encrypt", Condition={"StringLike": {"kms:ViaService": "s3.*.amazonaws.com"}})),
    policy(allow(ROOT, "kms:*"), deny(ROLE, "kms:Encrypt", Condition={"Bool": {"aws:SecureTransport": "false"}})),
    policy(allow(ROOT, "kms:*"), deny(ROLE, "kms:ScheduleKeyDeletion")),
    policy({"Effect": "Allow", "NotPrincipal": {"AWS": f"arn:aws:iam::{ACCOUNT}:user/x"}, "Action": "kms:*"}),
    policy({"Effect": "Allow", "Principal": {"AWS": ROLE}, "NotAction": "kms:Delete*"})])
def test_a_key_that_may_let_the_role_in_is_never_a_problem(doc):
    found, _ = look(config(rule(key=KEY)), policy=doc)
    assert not found.problems and not found.unread


def test_a_grant_lets_the_role_in_where_the_policy_does_not():
    grant = {"GranteePrincipal": ROLE, "Operations": ["Encrypt"]}
    assert not look(config(rule(key=KEY)), policy=policy(SOMEONE), grants=[grant])[0].problems
    assert look(config(rule(key=KEY)), policy=policy(SOMEONE), grants=[{**grant, "Operations": ["Decrypt"]}])[0].problems
    assert look(config(rule(key=KEY)), policy=policy(allow(ROOT, "kms:*"), deny(ROLE, "kms:*")), grants=[grant])[0].problems


@pytest.mark.parametrize("code, words", [("AccessDeniedException", "may not read its policy"), ("ThrottlingException", "just now")])
def test_a_key_policy_that_cannot_be_read_is_said_not_called_a_problem(code, words):
    found, _ = look(config(rule(key=KEY)), policy=Refused(code))
    note, = found.unread
    assert not found.problems and words in note and "is not known" in note and "own words" not in note


def test_another_accounts_key_or_role_is_not_judged_by_a_policy():
    shut = {"policy": policy(SOMEONE)}
    assert not look(config(rule(key=KEY.replace(ACCOUNT, OTHER))), **shut)[0].problems
    assert not look(config(rule(key=KEY), role=ROLE.replace(ACCOUNT, OTHER)), **shut)[0].problems


@pytest.mark.parametrize("answers, says", [
    ({"key": {"KeyState": "Disabled"}}, "The bucket's own KMS key is disabled"),
    ({"policy": policy(SOMEONE)}, "The bucket's own KMS key refuses the role")])
def test_the_buckets_own_key_must_let_the_role_read(answers, says):
    kms = {**rule(), "SourceSelectionCriteria": {"SseKmsEncryptedObjects": {"Status": "Enabled"}}}
    found = H.look(Aws(**answers), config(kms), "Enabled", NAME, REGION, ACCOUNT, ROLE_NAME, OWN_KEY)
    problem, = found.problems
    assert says in problem.says and "files encrypted with it are not copied" in problem.says
    assert "kms:Decrypt" in problem.fix or "enable-key" in problem.fix
    # A rule that leaves KMS files out does not need the key.
    aws = Aws(**answers)
    assert not H.look(aws, config(), "Enabled", NAME, REGION, ACCOUNT, ROLE_NAME, OWN_KEY).problems
    assert "kms" not in {s for s, _ in aws.asked}


# ------------------------------------------------------------ object lock on one side

def test_object_lock_here_and_not_there_is_named():
    found, _ = look(lock_here=True)
    problem, = found.problems
    assert f"off at the destination ({DEST})" in problem.says and f"tw-s3 lock {DEST}" in problem.fix
    assert not look(lock_here=True, lock_there=True)[0].problems and not look(lock_there=True)[0].problems


def test_a_lock_that_cannot_be_read_is_said():
    for answers in ({"lock_here": Refused("AccessDenied")}, {"lock_here": True, "lock_there": Refused("AccessDenied")}):
        found, _ = look(**answers)
        assert not found.problems and len(found.unread) == 1 and "object lock" in found.unread[0]


# ------------------------------------------------------------ how far behind

NOW = datetime(2026, 12, 22, 10, 30, tzinfo=timezone.utc)


class CloudWatch:
    """values: metric -> {day of December: value}, for every rule."""

    def __init__(self, **values):
        self.values, self.regions, self.queries = values, [], []

    def __call__(self, region):
        self.regions.append(region)
        return self

    def get_metric_data(self, MetricDataQueries, StartTime, EndTime):
        self.queries += MetricDataQueries
        out = []
        for q in MetricDataQueries:
            days = self.values.get(q["MetricStat"]["Metric"]["MetricName"], {})
            out.append({"Id": q["Id"], "Timestamps": [datetime(2026, 12, d, tzinfo=timezone.utc) for d in days],
                        "Values": [float(v) for v in days.values()], "StatusCode": "Complete"})
        return {"MetricDataResults": out}


def test_how_far_behind_is_read_in_the_destinations_region():
    cw = CloudWatch(OperationsPendingReplication={21: 9000, 22: 1200}, ReplicationLatency={21: 10, 22: 26 * 3600})
    conf = config(rule(metrics=True), rule(ident="plain"), rule("unseen", "u", metrics=True), rule(ident="off", status="Disabled",
                                                                                                 metrics=True))
    found = H.behind(cw, conf, NAME, {DEST: AWAY}, NOW)
    assert cw.regions == [AWAY] and len(cw.queries) == 2 and all(SHAPES.problem(q) is None for q in cw.queries)
    assert found == [H.Behind(DEST, "2026-12-22", 1200, 26 * 3600)] and H.is_late(found)
    assert H.behind_words(found) == f"up to 1,200 to {DEST} on 2026-12-22, the copies up to 26 hours behind (LATE)"
    assert "Fix any Replication problem first" in H.behind_details(found, NAME)


@pytest.mark.parametrize("values, words", [
    ({}, "no numbers from S3 yet"),
    ({"OperationsPendingReplication": {21: 0}, "ReplicationLatency": {21: 0}}, f"none to {DEST} on 2026-12-21"),
    ({"OperationsPendingReplication": {22: 3}, "ReplicationLatency": {22: 90}}, "up to 1 minute behind"),
    ({"OperationsPendingReplication": {22: 3}, "ReplicationLatency": {22: 5}}, "less than a minute behind"),
    ({"OperationsPendingReplication": {22: 3}, "ReplicationLatency": {22: 5 * 86400}}, "up to 5 days behind (LATE)")])
def test_the_words_for_how_far_behind(values, words):
    found = H.behind(CloudWatch(**values), config(rule(metrics=True)), NAME, {DEST: REGION}, NOW)
    assert words in H.behind_words(found) and ("LATE" in words) == H.is_late(found)
    assert ("is late" in H.behind_details(found, NAME)) == ("LATE" in words)


# ------------------------------------------------------------ tw-s3 copy-jobs, and the page says the same

def copy_jobs(aws, *more):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(["copy-jobs", NAME, *more], aws=aws, out=out, err=err, inp=io.StringIO(""))
    assert (code, err.getvalue()) == (0, ""), err.getvalue()
    return out.getvalue()


def test_a_replication_that_works_reads_so(tool):  # noqa: F811
    text = copy_jobs(tool.aws)
    assert text.startswith(f"Replication of {NAME}: to {DEST}") and "Nothing found that keeps S3 from copying" in text
    assert "Failed copies are not counted here" in text and "One-time copies of" in text
    doc = json.loads(copy_jobs(tool.aws, "--json"))["copying"]
    assert doc["on"] is True and doc["causes"] == [] and doc["numbers"] == []


def drop_role(t):
    t.drop_role()


def pause_there(t):
    t.s3.put_bucket_versioning(Bucket=DEST, VersioningConfiguration={"Status": "Suspended"})


def lose_destination(t):
    t.replicate(rule("copies-gone-use1-c9h5"))


@pytest.mark.parametrize("break_it, says, todo", [
    (drop_role, "is gone", "tw-s3 setup --replication"), (pause_there, "Versioning is off at the destination", "Turn it on there"),
    (lose_destination, "The destination is gone", "DEST|off")])
def test_each_cause_reads_the_same_on_the_command_line_and_the_page(tool, break_it, says, todo):  # noqa: F811
    break_it(tool)
    text = copy_jobs(tool.aws)
    assert "REPLICATION PROBLEM: " in text and says in text and todo in text and "Nothing found" not in text
    assert "does not try failed files again" in text and f"tw-s3 replicate {NAME} DEST --existing" in text
    [cause] = json.loads(copy_jobs(tool.aws, "--json"))["copying"]["causes"]
    fact = tool.page()[1][H.PROBLEM]
    assert (cause["says"], cause["fix"]) == (fact["value"], fact["details"])


def test_off_and_paused_rules_read_so(tool):  # noqa: F811
    tool.replicate(rule(status="Disabled"))
    assert "Every rule is paused, so S3 copies nothing new" in copy_jobs(tool.aws)
    tool.s3.delete_bucket_replication(Bucket=NAME)
    text = copy_jobs(tool.aws)
    assert text.startswith(f"Replication of {NAME}: off\n") and "Nothing found" not in text


def test_the_one_time_copies_show_when_the_rule_cannot_be_read(tool, monkeypatch):  # noqa: F811
    def refuse(*a):
        raise Refused("AccessDenied")
    monkeypatch.setattr(H, "replication", refuse)
    text = copy_jobs(tool.aws)
    assert "not known" in text and "could not be looked at" in text and "One-time copies of" in text and "own words" not in text
    assert json.loads(copy_jobs(tool.aws, "--json"))["copying"]["on"] is None


def test_copies_that_wait_too_long_are_late_in_both_places(tool):  # noqa: F811
    if tool.world is None:
        pytest.skip("Moto counts no waiting copies")
    tool.replicate(rule(metrics=True))
    tool.world.waiting_copies[(NAME, DEST, RULE_ID)] = (40, 3 * 86400)
    text, (_, facts) = copy_jobs(tool.aws), tool.page()
    assert "3 days behind (LATE)" in facts[H.WAITING]["value"] and facts[H.WAITING]["value"] in text
    assert "Failed copies: none counted" in text


def test_numbers_cloudwatch_does_not_give_leave_the_rest(tool, monkeypatch):  # noqa: F811
    tool.replicate(rule(metrics=True))

    def refuse(*a):
        raise Refused("Throttling")
    monkeypatch.setattr(H, "behind", refuse)
    _, facts = tool.page()
    assert facts[H.WAITING]["value"] and "Throttling" not in facts[H.WAITING]["value"] and facts[H.FAILED]["value"]


# ------------------------------------------------------------ each file that waits

@pytest.mark.parametrize("modified, late", [
    ("2026-12-21T10:29:59Z", True), ("2026-12-21T10:30:00Z", False), ("2026-12-22T10:00:00Z", False), ("2027-01-01T00:00:00Z", False),
    ("", False), ("earlier", False)])
def test_a_file_is_late_after_a_day(modified, late):
    assert C.is_late(modified, NOW) is late


def test_a_late_file_says_so_and_names_the_next_step(store, monkeypatch):  # noqa: F811
    text = tw(store.files, "--replication")
    assert "LATE" not in text and "Waiting to be copied:" in text and f"tw-s3 copy-jobs {BUCKET}" in text      # for the failed one
    monkeypatch.setattr(C, "LATE_HOURS", -1)      # everything waiting is late
    text = tw(store.files, "--replication")
    assert "LATE (over" in text and "Late (1 here)" in text and "Waiting to be copied:" not in text
    rows = {f["key"]: f.get("replication_late") for f in json.loads(tw(store.files, "--replication", "--json"))["files"]}
    assert rows.pop("wait.txt") is True and set(rows.values()) == {None}
    assert "LATE" in tw(store.files, "--versions", "--replication")


def test_another_accounts_files_name_no_command_that_reads_its_settings():
    entries = [{"replication": C.FAILED}, {"replication": C.PENDING, "replication_late": True}]
    assert "copy-jobs" not in " ".join(C.explained(entries, BUCKET, own=False))
    assert " ".join(C.explained(entries, BUCKET)).count(f"tw-s3 copy-jobs {BUCKET}") == 2
