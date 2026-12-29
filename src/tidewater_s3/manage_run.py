"""Managing many buckets, one after the other: each one's tags are read again right before they are written, and what was done is
noted as it goes.

The notes are a file with one line for each step (Journal), so a restart half-way loses nothing: what was finished stays finished, and
a bucket whose write had begun is looked at again before anything is written. One bucket is done exactly as when somebody manages it
alone: plan_adopt with only its tags, applied through the tool, with the same undo note and the same line in the record of changes.
"""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from tidewater_toolkit.serve import HttpError

from . import alive as ALIVE
from . import answer_words as ANSWER
from . import denies as DENY
from . import manage_list as L
from . import manage_tags as MT
from . import retries as RETRIES
from . import view_only as VIEW_ONLY
from .change import bucket_tags, locate, plan_adopt
from .check import error_code, search_fields, signed_out, tag_facts
from .choose import REFUSED_CODES
from .keep import write_whole
from .recipe import TAG_MANAGED_BY, PlanRefused
from .region_off import is_off, reached
from .state import State, iso
from .trouble import code_words

WORKERS = 6
WAITING, WRITING, DONE, FAILED = "waiting", "writing", "done", "failed"
RUNNING, STOPPED = "running", "stopped"

CUT = "S3 was restarted before all buckets were done. The ones that are done stay done."
TURNED_OFF = "S3 was turned off before it was finished. The buckets that are done stay done."
AT_VIEW = "Tidewater may only view your buckets now, so it stopped. The buckets that are done stay done."
SIGNED_OUT = "AWS no longer accepts Tidewater’s sign-in, so it stopped. The buckets that are done stay done."
SWITCHED = "It was turned off, so it stopped."

# (why, what to do, whether trying again can help)
NO_WRITE = ("Tidewater doesn’t have permission",
            "A rule on the bucket doesn’t let it save tags. Ask the person who made the bucket to change that rule.", False)
NO_READ = ("Tidewater doesn’t have permission",
           "A rule on the bucket doesn’t let it read the tags. Ask the person who made the bucket to change that rule.", False)
# The same words as one bucket's pages (answer_words.py), with the button this page has.
CHANGED = ("Something else just changed this bucket’s tags",
           "Tidewater left them alone. Try again: it reads the new tags first.", True)
LOST = ("Tidewater lost the connection to AWS", "The change may have been made. Try again: it looks at the bucket first.", True)
NO_ANSWER = ("AWS didn’t answer in time", "Try again.", True)
GONE = ("It isn’t in AWS any more", "Someone deleted the bucket. You don’t have to do anything.", False)
REGION = ("Its region is turned off in your AWS account", "Turn the region on in AWS, then try again.", True)
UNSURE = ("S3 was restarted while it was saving the tags", "Try again: it looks at the bucket first.", True)


class Stop(Exception):
    """Nothing more is to be written now. words: why, for the page."""

    def __init__(self, words: str) -> None:
        super().__init__(words)
        self.words = words


class Journal:
    """The file of one run: what it is, then one line for each step of a bucket. Only added to, so a run of thousands of buckets
    doesn't write the whole list each time; a line cut off by a power cut is left out when it is read."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def begin(self, head: dict[str, Any]) -> None:
        """Start a new file: head says which buckets the run is for ("buckets"). The notes of the run before go."""
        write_whole(self.path, json.dumps(head) + "\n")

    def note(self, **line: Any) -> None:
        """Add one line: a step of a bucket, or how the run ended."""
        with self._lock, open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(line) + "\n")
            f.flush()

    def read(self) -> dict[str, Any] | None:
        """The run: its head, with rows {bucket: its last step}, and how it ended (end: None while it goes on, or was cut short)."""
        try:
            lines = self.path.read_text(encoding="utf-8").split("\n")
            head = json.loads(lines[0])
            rows = {name: {"state": WAITING} for name in head["buckets"]}
        except (OSError, ValueError, KeyError, TypeError):     # no run yet, or its head is damaged: there is none to show
            return None
        end = None
        for text in lines[1:]:
            try:
                line = json.loads(text)
            except ValueError:
                continue
            if "bucket" in line:
                rows[line["bucket"]] = line
                end = None
            else:
                end = line.get("end")
        return {**head, "rows": rows, "end": end}


def trouble(e: BaseException, region: str, writing: bool = False) -> tuple[str, str, bool]:
    """What to say of a call to AWS that failed."""
    if isinstance(e, PlanRefused) and e.__cause__ is not None:      # change.py's own words for one bucket: the reason is below them
        e = e.__cause__
    code = error_code(e)
    if signed_out(e):
        raise Stop(SIGNED_OUT) from e
    return coded(code, region or reached(e), writing)


def coded(code: str | None, region: str, writing: bool) -> tuple[str, str, bool]:
    """trouble()'s answer for an AWS error code: why, what to do, and whether trying again can help."""
    if code in REFUSED_CODES:
        return NO_WRITE if writing else NO_READ
    if is_off(code, region):
        return REGION
    if code == "NoSuchBucket":
        return GONE
    if RETRIES.passing(code):
        return NO_ANSWER
    return "AWS refused it", L.curly(code_words(code, region)), True


def left(why: str) -> tuple[str, str, bool]:
    """A bucket that is left as it is for a reason of its own: the first sentence, then the rest."""
    first, _, rest = why.partition(". ")
    return first.rstrip("."), rest or "Tidewater left the bucket as it is.", False


def may_go_on(tool: Any) -> None:
    """Stop when S3 was turned off, disconnected or set to View since."""
    if not tool._is_on():
        raise Stop(TURNED_OFF)
    if VIEW_ONLY.on(tool):
        raise Stop(AT_VIEW)


class Work:
    """The buckets of one run. sealed: what Check showed for a bucket, {"before", "after"}; None: worked out from the tags it has now
    (Try again, and buckets made later). goes_on: raises Stop when it is to end."""

    def __init__(self, tool: Any, journal: Journal, answers: MT.Answers, person: Any,
                 sealed: Callable[[str], dict[str, Any] | None], goes_on: Callable[[], None] = lambda: None) -> None:
        self.tool, self.journal, self.answers, self.person = tool, journal, answers, person
        self.sealed, self.goes_on = sealed, goes_on
        self._stopped = ""

    def all(self, buckets: list[str], unsure: frozenset[str] = frozenset()) -> str:
        """Do them, a few at a time. "" when it got to the end, else why it stopped."""
        one = self.tool.with_request(self._guarded)
        with ThreadPoolExecutor(WORKERS, thread_name_prefix="tw-s3-many") as pool:
            for _ in pool.map(lambda b: one(b, b in unsure), buckets):
                pass
        return self._stopped

    def _guarded(self, bucket: str, unsure: bool) -> None:
        if self._stopped:
            return
        changes = self.tool.changes
        if changes is not None and not changes.begin():       # the service is stopping: the rest waits for the next start
            self._stopped = self._stopped or CUT
            return
        try:
            may_go_on(self.tool)
            self.goes_on()
            problem = self._one(bucket, unsure)
            if problem is None:
                self.journal.note(bucket=bucket, state=DONE)
            else:
                why, what, again = problem
                self.journal.note(bucket=bucket, state=FAILED, why=why, what=what, again=again,
                                  **({"unsure": True} if problem in (LOST, NO_ANSWER_WRITING) else {}))
        except Stop as e:
            self._stopped = self._stopped or e.words
        except HttpError:       # no sign-in any more, or the door was shut
            self._stopped = self._stopped or (SIGNED_OUT if self.tool._is_on() else TURNED_OFF)
        except Exception as e:      # noqa: BLE001 - one bucket's trouble never ends the others
            self.journal.note(bucket=bucket, state=FAILED, why="Something went wrong", what="Try again.", again=True,
                              kind=type(e).__name__)
        finally:
            if changes is not None:
                changes.end()

    def _one(self, bucket: str, unsure: bool) -> tuple[str, str, bool] | None:
        """Read the bucket's tags, write them with the new ones. None: done. Else why not."""
        tool, region = self.tool, ""
        account = tool._account()
        try:
            region, client = locate(tool.aws.s3, tool.s, bucket, account)
            now = bucket_tags(client, bucket, account)
        except Exception as e:      # noqa: BLE001 - nothing was written: said in plain words
            return trouble(e, region)
        if now.get(TAG_MANAGED_BY) in tool.s.marks:         # an earlier write that got no answer, or somebody else's meanwhile
            if unsure:
                self._note_done(bucket, region, now)
            return None
        judged = MT.judge(self.answers, now, tool.s, bucket, region, account)
        if judged.after is None:        # another tool's by now, or full
            return left(judged.why)
        shown = self.sealed(bucket)
        if shown is not None and (shown["before"] != now or not MT.same_but_the_day(judged.after, shown["after"])):
            return CHANGED
        req, own = MT.request_for(self.answers, now, region)
        try:
            plan = plan_adopt(tool.aws.s3, account, tool.s, bucket, req, tags_only=True, own_tags=own or None)
        except PlanRefused as e:
            if e.__cause__ is not None:
                return trouble(e, region)
            return left(L.curly(next(iter(e.problems.values()))))
        except Exception as e:      # noqa: BLE001 - as above
            return trouble(e, region)
        # The plan read the bucket once more: only what was judged just now is written, with every tag the bucket had.
        if plan.before["tags"] != now or not MT.same_but_the_day(plan.expected["tags"], judged.after):
            return CHANGED
        self.journal.note(bucket=bucket, state=WRITING)
        result = tool._make(plan, {"confirm": bucket}, self.person)["result"]
        return self._outcome(plan, result, region)

    def _outcome(self, plan: Any, result: dict[str, Any], region: str) -> tuple[str, str, bool] | None:
        if result["status"] in ("done", "differs"):
            return None
        calls = result.get("calls") or []
        if ANSWER.tags_changed(calls):
            return CHANGED
        if ANSWER.lost(calls):
            return LOST
        code = next((c["error"] for c in reversed(calls) if c.get("error")), None)
        if code is None:        # nothing was sent: a rule surely refuses it, or the bucket was not as the plan has it any more
            aws = self.tool.aws
            return NO_WRITE if DENY.stops(plan, self.tool.s, aws.s3(region), lambda r: aws.client("kms", r)) else CHANGED
        if RETRIES.unclear(code):
            return NO_ANSWER_WRITING
        return coded(code, region, True)

    def _note_done(self, bucket: str, region: str, tags: dict[str, str]) -> None:
        """A write that got no answer, or was cut short, was made after all: the record and the lists say so now."""
        state: State = self.tool.state
        state.add_activity(f"Now manages {bucket}", "ok", details=f"by {self.person.name or self.person.id}", kind="change",
                           bucket=bucket, apart=True)
        state.refresh(bucket, {"bucket": bucket, "region": region, "status": "ok", "message": "As the recipe says.", "differences": [],
                               "read_at": iso(state.clock()), **search_fields(tags), **tag_facts(tags, region)}, others=-1)


# The same words as NO_ANSWER, but the write had been sent: nobody knows yet whether it was made.
NO_ANSWER_WRITING = (NO_ANSWER[0], "Try again: it looks at the bucket first.", True)


def held(path: Path) -> bool:
    """Whether a run that holds this lock is going on, here or in another process."""
    found, lock = ALIVE.take(path)
    if lock is not None:
        lock.release()
    return found == ALIVE.HELD
