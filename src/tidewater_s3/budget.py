"""The optional monthly budget, read only: what AWS Budgets says about the budget named tidewater-budget.

The person makes that budget with their own AWS sign-in (a stack of its own, tidewater-budget; the console writes its
file), and changes or deletes it in AWS. This tool can do neither. For older connections only: the setup files of
2026-12-25 and 26 let their role read budgets whose names start with tidewater- (budgets:ViewBudget; setup._read_budget).
A setup file made now does not, and everybody else gets "refused".

    read(client, account) -> None (there is no such budget) or {amount, spent, points, emails, read_at}
    Kept().ask(fetch, fresh) -> the same, kept for KEEP_SECONDS; fresh: AWS is asked now, at most once in AGAIN_SECONDS

CantRead when it can't be read, with one of three reasons: AWS refuses (refused: the role has no
such permission), does not answer in time (no_answer), or has a budget this tool cannot show as a monthly amount in dollars
(other_kind). Never taken for "there is no budget". Nothing else depends on this answer, so everything else goes on as before.

The email addresses are the ones AWS warns. They are held in memory only: never written, never logged.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Callable

from tidewater_toolkit.apply import error_code

NAME = "tidewater-budget"
REGION = "us-east-1"            # AWS Budgets has one address for the whole account; the client still wants a region
KEEP_SECONDS = 300.0            # AWS itself brings a budget's numbers up to date a few times a day
AGAIN_SECONDS = 10.0            # "Check again" asks AWS at most this often; sooner, it gets the last answer
WAIT_SECONDS = 4.0              # the console gives a tool five seconds; a later answer is kept for the next ask

# What each reason says. The route gives the reason beside the sentence, so a page can tell them apart. The page puts its own
# title above. The second sends nobody to the setup file: it no longer gives this permission.
NOT_NOW = "AWS didn’t answer. Try again in a few minutes."
REFUSED = "S3 no longer reads your budget. You can see it in AWS, under Budgets."
OTHER_KIND = "It was changed in AWS to a kind that Tidewater can’t show. You can see it in AWS, under Budgets."

_DENIED = frozenset({"AccessDeniedException", "AccessDenied", "UnauthorizedOperation", "403"})
_GONE = "NotFoundException"


class CantRead(Exception):
    """One plain sentence. reason: no_answer, refused or other_kind. keep: how long it holds before an ordinary ask goes to
    AWS again."""

    def __init__(self, words: str, reason: str, keep: float = KEEP_SECONDS) -> None:
        super().__init__(words)
        self.reason, self.keep = reason, keep


def _number(value: Any) -> float | int:
    try:
        n = Decimal(str(value))
        n = n.quantize(Decimal("0.01"), ROUND_HALF_UP)      # not a number, or endless: refused here too
    except InvalidOperation:
        raise CantRead(OTHER_KIND, "other_kind") from None
    if not n.is_finite():
        raise CantRead(OTHER_KIND, "other_kind")
    return int(n) if n == n.to_integral_value() else float(n)


# Not the toolkit's money.dollars: this reads a number out of AWS's answer, that one writes one for a person.
def _dollars(spend: Any) -> float | int:
    if not isinstance(spend, dict) or spend.get("Unit") != "USD":
        raise CantRead(OTHER_KIND, "other_kind")
    return _number(spend.get("Amount"))


def _warns(n: Any) -> bool:
    """A warning at a percentage of what was really spent: the only kind the console's file makes."""
    return (isinstance(n, dict) and n.get("NotificationType") == "ACTUAL"
            and n.get("ThresholdType", "PERCENTAGE") == "PERCENTAGE")      # AWS: a percentage when it is not named


def read(client: Any, account: str, now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> dict[str, Any] | None:
    """What AWS says now, in at most two calls and one for each warning point. Any error of AWS's is raised as it is."""
    which = {"AccountId": account, "BudgetName": NAME}
    try:
        budget = client.describe_budget(**which).get("Budget") or {}
    except Exception as e:
        if error_code(e) == _GONE:
            return None
        raise
    # Changed in AWS to something else than a monthly cost budget: its number would be shown as what it is not.
    if budget.get("BudgetType") != "COST" or budget.get("TimeUnit") != "MONTHLY":
        raise CantRead(OTHER_KIND, "other_kind")
    actual = (budget.get("CalculatedSpend") or {}).get("ActualSpend")
    points: set[float | int] = set()
    emails: list[str] = []
    # A budget has at most 10 warnings and a warning at most 11 addresses, so one page of each is all of them.
    for n in filter(_warns, client.describe_notifications_for_budget(**which, MaxResults=100).get("Notifications") or []):
        points.add(_number(n.get("Threshold")))
        asked = {k: n[k] for k in ("NotificationType", "ComparisonOperator", "Threshold", "ThresholdType") if k in n}
        found = client.describe_subscribers_for_notification(**which, Notification=asked, MaxResults=100)
        emails += [s["Address"] for s in found.get("Subscribers") or [] if s.get("SubscriptionType") == "EMAIL"]
    return {"amount": _dollars(budget.get("BudgetLimit")),
            "spent": None if actual is None else _dollars(actual),      # None: AWS has not worked it out yet
            "points": sorted(points), "emails": list(dict.fromkeys(emails)),
            "read_at": now().strftime("%Y-%m-%dT%H:%M:%SZ")}


def _problem(error: Exception) -> CantRead:
    """AWS's or the network's error as the refusal to give."""
    if error_code(error) in _DENIED:
        return CantRead(REFUSED, "refused")
    return CantRead(NOT_NOW, "no_answer", AGAIN_SECONDS)


class _Asking:
    """One reading under way. answer: (what was read, None) or (None, the CantRead), once done is set."""

    def __init__(self, began: float) -> None:
        self.began, self.ended = began, began
        self.done = threading.Event()
        self.answer: tuple[dict[str, Any] | None, CantRead | None] = (None, None)

    def give(self) -> dict[str, Any] | None:
        found, problem = self.answer
        if problem is not None:
            raise CantRead(str(problem), problem.reason, problem.keep)
        return found


class Kept:
    """The last answer for one connection, in memory only. A new connection, or a disconnect, gets a new one
    (setup_steps), so nothing read for one account is ever given for another. One reading at a time, whoever asks."""

    def __init__(self, clock: Callable[[], float] = time.monotonic, wait: float = WAIT_SECONDS) -> None:
        self._clock, self._wait = clock, wait
        self._lock = threading.Lock()
        self._last: _Asking | None = None

    def ask(self, fetch: Callable[[], dict[str, Any] | None], fresh: bool = False) -> dict[str, Any] | None:
        """The kept answer, or a new one when it is old or fresh is asked for. One question to AWS at a time: who comes meanwhile
        waits for the same answer, and is told to try again when it takes too long."""
        with self._lock:
            last, now = self._last, self._clock()
            if last is None or (last.done.is_set() and self._old(last, now, fresh)):
                last = self._last = _Asking(now)
                threading.Thread(target=self._run, args=(last, fetch), name="tw-s3-budget", daemon=True).start()
        if not last.done.wait(self._wait):
            raise CantRead(NOT_NOW, "no_answer", AGAIN_SECONDS)
        return last.give()

    @staticmethod
    def _old(last: _Asking, now: float, fresh: bool) -> bool:
        if fresh:
            return now - last.began >= AGAIN_SECONDS
        problem = last.answer[1]
        return now - last.ended >= (KEEP_SECONDS if problem is None else problem.keep)

    def _run(self, asking: _Asking, fetch: Callable[[], dict[str, Any] | None]) -> None:
        try:
            asking.answer = (fetch(), None)
        except CantRead as e:
            asking.answer = (None, e)
        except Exception as e:  # noqa: BLE001 - whatever AWS or the network said, the budget is what cannot be read
            asking.answer = (None, _problem(e))
        asking.ended = self._clock()
        asking.done.set()
