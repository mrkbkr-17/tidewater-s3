"""The optional monthly budget, read only (src/tidewater_s3/budget.py, POST /v1/setup/connect/budget): what the answer holds,
what it says when the budget can't be read, how long an answer is kept and how often "Check again" may ask AWS, and that
the one permission is in the setup file's role only.

Offline: the packaged computer of tests/test_setup_steps.py and a made-up AWS Budgets, checked against botocore's own
description of the calls. Nothing here was run in AWS."""
from __future__ import annotations

import json
import threading
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError, ReadTimeoutError
from schema_check import against
from standin_aws import Account
from test_setup_steps import Computer
from tidewater_toolkit import testing as kit
from tidewater_toolkit.serve import Person

from tidewater_s3 import budget as B
from tidewater_s3 import door as DOOR
from tidewater_s3 import setup
from tidewater_s3.aws import ALLOWED
from tidewater_s3.connect import routes as ROUTES
from tidewater_s3.connect import tpl
from tidewater_s3.settings import Settings

ACCOUNT = kit.ACCOUNT
AT = "/v1/setup/connect/budget"
EMAILS = ["owner@example.com", "books@example.com"]
WARNING = {"NotificationType": "ACTUAL", "ComparisonOperator": "GREATER_THAN", "ThresholdType": "PERCENTAGE"}
GOOD = {"amount": 50, "spent": 12.35, "points": [50, 80, 100], "emails": EMAILS}


def denied(code: str = "AccessDeniedException") -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": f"User arn:aws:sts::{ACCOUNT}:assumed-role/x is not authorized"}}, "DescribeBudget")


class Budgets:
    """AWS Budgets with one budget, or none. fails: raised by the first call. Each call is held against botocore's model."""

    def __init__(self, **changes):
        self.budget = {"BudgetName": "tidewater-budget", "BudgetType": "COST", "TimeUnit": "MONTHLY",
                       "BudgetLimit": {"Amount": "50.0", "Unit": "USD"},
                       "CalculatedSpend": {"ActualSpend": {"Amount": "12.345", "Unit": "USD"}}, **changes}
        self.warnings = [{**WARNING, "Threshold": t, "NotificationState": "OK"} for t in (100.0, 50.0, 80.0)]
        self.fails: Exception | None = None
        self.calls: list[str] = []

    def client(self, service, region):
        assert (service, region) == ("budgets", "us-east-1")
        return self

    def account_id(self):
        return ACCOUNT

    def _asked(self, op, given):
        import botocore.session
        from botocore.validate import validate_parameters
        self.calls.append(op)
        validate_parameters(given, botocore.session.get_session().get_service_model("budgets").operation_model(op).input_shape)
        assert (given["AccountId"], given["BudgetName"]) == (ACCOUNT, "tidewater-budget")
        if self.fails is not None:
            raise self.fails

    def describe_budget(self, **given):
        self._asked("DescribeBudget", given)
        if self.budget["BudgetName"] is None:
            raise denied("NotFoundException")
        return {"Budget": self.budget}

    def describe_notifications_for_budget(self, **given):
        self._asked("DescribeNotificationsForBudget", given)
        return {"Notifications": self.warnings}

    def describe_subscribers_for_notification(self, **given):
        self._asked("DescribeSubscribersForNotification", given)
        assert "NotificationState" not in given["Notification"]
        return {"Subscribers": [{"SubscriptionType": "EMAIL", "Address": a} for a in EMAILS]
                + [{"SubscriptionType": "SNS", "Address": f"arn:aws:sns:us-east-1:{ACCOUNT}:x"}]}


def read(aws: Budgets):
    return B.read(aws, ACCOUNT)


# ------------------------------------------------------------ what is read

def test_the_budget_its_points_and_whom_it_writes_to():
    aws = Budgets()
    found = read(aws)
    assert found.pop("read_at").endswith("Z") and found == GOOD
    assert aws.calls == ["DescribeBudget", "DescribeNotificationsForBudget"] + ["DescribeSubscribersForNotification"] * 3


def test_no_budget_is_none_and_nothing_more_is_asked():
    aws = Budgets(BudgetName=None)
    assert read(aws) is None and aws.calls == ["DescribeBudget"]


def test_only_warnings_on_a_percentage_of_what_was_spent_are_points():
    aws = Budgets()
    aws.warnings += [{**WARNING, "NotificationType": "FORECASTED", "Threshold": 90.0},
                     {**WARNING, "ThresholdType": "ABSOLUTE_VALUE", "Threshold": 40.0}]
    assert read(aws)["points"] == [50, 80, 100]


def test_spent_is_none_until_aws_has_worked_it_out():
    assert read(Budgets(CalculatedSpend=None))["spent"] is None


@pytest.mark.parametrize("change", [{"TimeUnit": "QUARTERLY"}, {"BudgetType": "USAGE"}, {"BudgetLimit": None},
                                    {"BudgetLimit": {"Amount": "50", "Unit": "EUR"}}, {"BudgetLimit": {"Amount": "NaN", "Unit": "USD"}}])
def test_what_is_not_a_monthly_amount_in_dollars_is_not_shown_as_one(change):
    with pytest.raises(B.CantRead) as e:
        read(Budgets(**change))
    assert (str(e.value), e.value.reason) == (B.OTHER_KIND, "other_kind")


# ------------------------------------------------------------ how long it is kept, and how often AWS is asked

class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


def test_an_answer_is_kept_five_minutes_and_fresh_asks_at_most_every_ten_seconds():
    clock, asked = Clock(), []
    kept = B.Kept(clock)

    def ask(fresh=False):
        return kept.ask(lambda: asked.append(1) or {"n": len(asked)}, fresh)["n"]
    assert ask() == 1 and ask(True) == 1        # asked a moment ago: the same answer
    clock.now += 10
    assert ask() == 1 and ask(True) == 2 and [ask(True) for _ in range(50)] == [2] * 50
    clock.now += 299
    assert ask() == 2
    clock.now += 1
    assert ask() == 3


@pytest.mark.parametrize("error, words, reason, keep", [
    (denied(), B.REFUSED, "refused", 300), (denied("ThrottlingException"), B.NOT_NOW, "no_answer", 10),
    (ReadTimeoutError(endpoint_url="https://budgets.amazonaws.com"), B.NOT_NOW, "no_answer", 10)])
def test_a_refusal_is_kept_as_long_and_trouble_only_for_a_moment(error, words, reason, keep):
    clock, asked = Clock(), []
    kept = B.Kept(clock)

    def fetch():
        asked.append(1)
        raise error
    for later, times in ((0, 1), (keep - 1, 1), (1, 2)):
        clock.now += later
        with pytest.raises(B.CantRead) as e:
            kept.ask(fetch)
        assert (str(e.value), e.value.reason) == (words, reason) and len(asked) == times


def test_a_silent_aws_does_not_hold_the_page_and_is_not_asked_twice_at_once():
    clock, go, asked = Clock(), threading.Event(), []
    kept = B.Kept(clock, wait=0.05)

    def fetch():
        asked.append(1)
        go.wait(10)
        return {"n": 1}
    for _ in range(3):
        clock.now += 1000
        with pytest.raises(B.CantRead) as e:
            kept.ask(fetch, fresh=True)
        assert (str(e.value), e.value.reason) == (B.NOT_NOW, "no_answer")
    assert asked == [1]
    go.set()
    kept._last.done.wait(10)
    assert kept.ask(fetch) == {"n": 1} and asked == [1]         # the late answer is there for the next ask


# ------------------------------------------------------------ the route

@pytest.fixture
def pc(tmp_path, monkeypatch) -> Computer:
    return Computer(tmp_path / "one", Account(), monkeypatch)


def using(pc: Computer, aws: Budgets) -> Budgets:
    pc.tool.aws = aws
    return aws


def test_the_route_gives_the_budget_and_none(pc):
    aws = using(pc, Budgets())
    status, doc = pc.ask("POST", AT, {})
    assert status == 200 and against(doc, "service/setup-connect.json") == []
    assert {k: v for k, v in doc["budget"].items() if k != "read_at"} == GOOD
    assert pc.ask("POST", AT, {"fresh": True}) == (200, doc) and aws.calls.count("DescribeBudget") == 1
    pc.steps.budget = B.Kept()
    using(pc, Budgets(BudgetName=None))
    assert pc.ask("POST", AT, {}) == (200, {"budget": None}) and against({"budget": None}, "service/setup-connect.json") == []


@pytest.mark.parametrize("error, change, words, reason", [
    (denied(), {}, B.REFUSED, "refused"), (denied("InternalErrorException"), {}, B.NOT_NOW, "no_answer"),
    (None, {"TimeUnit": "QUARTERLY"}, B.OTHER_KIND, "other_kind")])
def test_a_budget_that_cannot_be_read_is_a_plain_refusal_with_its_reason_and_never_none(pc, error, change, words, reason):
    using(pc, Budgets(**change)).fails = error
    status, doc = pc.ask("POST", AT, {})
    assert status == 422 and doc["error"] == doc["message"] == words and doc["reason"] == reason and "budget" not in doc
    assert pc.ask("POST", AT, {})[1]["reason"] == reason        # the kept answer gives it too
    assert against(doc, "service/setup-connect-refused.json") == []
    assert ACCOUNT not in json.dumps(doc) and "update its stack" not in words
    assert pc.ask("POST", "/v1/setup/connect/where", {})[0] == 200      # everything else goes on


def test_only_an_admin_may_ask_and_fresh_is_true_or_false(pc):
    aws = using(pc, Budgets())
    assert pc.ask("POST", AT, {}, person=Person("x", "X", ("editor",)))[0] == 403
    assert pc.ask("POST", AT, {"fresh": "yes"})[0] == 400 and pc.ask("GET", AT)[0] == 405
    assert aws.calls == []


def test_after_a_disconnect_nothing_is_asked_and_a_new_connection_starts_with_nothing_kept(pc):
    aws = using(pc, Budgets())
    assert pc.ask("POST", AT, {})[0] == 200
    before, asked = pc.steps.budget, len(aws.calls)
    pc.steps.let_go()
    assert pc.steps.budget is not before
    using(pc, aws)
    try:
        DOOR.shut()
        status, doc = pc.ask("POST", AT, {"fresh": True})
        assert (status, doc["error"]) == (409, DOOR.WORDS) and len(aws.calls) == asked
    finally:
        DOOR.open_again()


def test_while_s3_is_off_for_now_nothing_is_asked_also_not_from_a_kept_answer(pc):
    aws = using(pc, Budgets())
    assert pc.ask("POST", AT, {})[0] == 200
    asked = len(aws.calls)
    DOOR.off_when(lambda: True)
    try:
        for sent in ({}, {"fresh": True}):
            status, doc = pc.ask("POST", AT, sent)
            assert (status, doc["error"]) == (409, DOOR.OFF) and len(aws.calls) == asked
    finally:
        DOOR.off_when(None)


def spent(doc) -> float:
    return doc["budget"]["spent"]


def test_an_answer_read_while_another_account_is_connected_is_not_kept_for_it(pc):
    """The connection changes right after the route took its first thing of the setup, whichever that is."""
    old = Budgets()
    new = Budgets(CalculatedSpend={"ActualSpend": {"Amount": "7", "Unit": "USD"}})
    using(pc, old)
    pc.steps.service_access = lambda aws, settings: new

    class Changing:
        changed = False

        def __getattr__(self, name):
            value = getattr(pc.steps, name)
            value = value.aws if name == "tool" else value
            if name in ("tool", "budget") and not self.changed:
                self.changed = True
                pc.steps._pick_up()
            return SimpleNamespace(aws=value) if name == "tool" else value
    ROUTES._budget(Changing(), {})
    assert pc.tool.aws is new and spent(ROUTES._budget(pc.steps, {})) == 7


def test_an_answer_read_just_before_the_new_access_is_in_place_is_not_kept_for_it(pc):
    """Asked in the middle of _pick_up, while the old access is still there: why the kept answers are emptied last."""
    old = Budgets()
    new = Budgets(CalculatedSpend={"ActualSpend": {"Amount": "7", "Unit": "USD"}})
    using(pc, old)
    seen = []

    def access(aws, settings):
        seen.append(spent(ROUTES._budget(pc.steps, {})))
        return new
    pc.steps.service_access = access
    pc.steps._pick_up()
    assert seen == [12.35] and spent(ROUTES._budget(pc.steps, {})) == 7


def test_the_addresses_and_amounts_are_never_logged_or_written(pc, capfd, caplog):
    using(pc, Budgets())
    assert pc.ask("POST", AT, {})[0] == 200
    out, err = capfd.readouterr()
    assert not any(a in text for a in EMAILS for text in (out, err, caplog.text, pc.everything_on_disk()))


# ------------------------------------------------------------ the one permission

def test_no_role_made_now_may_read_a_budget():
    assert "budget" not in tpl.template().lower() and "budget" not in json.dumps(tpl.document()).lower()
    assert "budgets" not in json.dumps(setup.role_policy(Settings(), setup_file=True, account=ACCOUNT))
    assert "budgets" not in json.dumps(setup.role_policy(Settings(), ["example-data"]))
    assert all(op.startswith("Describe") for op in ALLOWED["budgets"]) and len(ALLOWED["budgets"]) == 3


def test_an_older_files_role_with_the_permission_is_still_known_as_the_files():
    """It has only this permission more: tw-s3 setup must not take it for a role it cannot tell."""
    role = setup.role_policy(Settings(), setup_file=True, account=ACCOUNT)
    older = setup.role_policy(Settings(), setup_file=True, account=ACCOUNT, budget=True)
    assert [st for st in older["Statement"] if st not in role["Statement"]] == [
        {"Sid": "ReadTidewaterBudget", "Effect": "Allow", "Action": ["budgets:ViewBudget"],
         "Resource": f"arn:aws:budgets::{ACCOUNT}:budget/tidewater-*"}]
    assert setup.setup_file_statements(older, ACCOUNT).the_files and setup.setup_file_statements(role, ACCOUNT).the_files
