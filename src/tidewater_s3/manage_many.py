"""Manage some or all of the buckets you already have, from Settings: Check, the run, and buckets made later (docs/manage-many.md).

Check reads the tags of every chosen bucket once and keeps a plan: for each bucket the tags it had and the whole set it gets. The run
writes that plan and nothing else (manage_run.py). Buckets made later are done by the nightly check, only when somebody turned it on.

Only tags are written, with the same calls as for one bucket, so the role needs no other permission. Kept in the state folder, under
manage-many: the plans of the last day, the last run, and the choice for buckets made later.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tidewater_toolkit.measure import and_words
from tidewater_toolkit.serve import HttpError, NotFound, Person

from . import alive as ALIVE
from . import choose as CHOOSE
from . import clean_up as CLEANUP
from . import kept_reads as READS
from . import manage_list as L
from . import manage_notes as NOTES
from . import manage_run as R
from . import manage_tags as MT
from . import mark as MARK
from . import new_form as NEW
from . import stats as STATS
from . import tags as TAGS
from . import view_only as VIEW_ONLY
from .change import bucket_tags, locate
from .check import bucket_pages, signed_out
from .keep import write_whole
from .recipe import TAG_MANAGED_BY, PlanRefused
from .state import iso, make_state_folder, parse_iso

BASE = "/v1/manage-many"
READERS = 8                 # buckets read at once by Check
WAIT = 3.0                  # seconds Check waits for the reading before it answers
PLAN_ROWS, NAMES_SHOWN = 8, 20
PLAN_HOURS, PLANS_KEPT = 24, 20
_ID = re.compile(r"[0-9a-f]{32}")

NO_PLAN = "This check isn’t there any more. Go back and check again."
NO_RUN = "Nothing was started yet. Go back and choose buckets first."
BUSY = "Tidewater is adding tags to other buckets now. Try again when it is done."
AT_VIEW = {"state": "view", "read_at": None, "managed": 0, "can_choose": 0, "cannot": 0, "check": {"may": False, "running": False}, "run": None, "later": None, "notes": 0}
LAST_ONE = "This is the last bucket. Go back to choose others."
NOT_THE_NUMBER = "This isn’t the number of buckets you checked. Go back and check again."
READ_CUT = "S3 was turned off or lost its sign-in while it read the tags. Check again."
NIGHTLY = Person("nightly", "the nightly check", ())

# The groups of what is left out, when they need other words than one bucket's.
TOOL_GROUP = "Another tool manages them: {by}. If two tools change one bucket, each undoes the other’s work."
GROUPS = {MT.FULL: "A bucket can have 50 tags, and these would get more. In AWS, remove tags you don’t need.",
          MT.TAG: "One of their tags has a value Tidewater can’t use. Choose the bucket on its own to change it."}
MINE, GONE, UNREAD = "mine", "gone", "unread"
WHY = {MINE: "You left it out.", GONE: "It isn’t in AWS any more.", UNREAD: "AWS gave no answer. You can check again later."}

ALONE = (MT.FULL, MT.TAG, UNREAD)      # left out at Check for one of these, a bucket can still be chosen on its own


def _seal(doc: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps({k: v for k, v in doc.items() if k != "seal"}, sort_keys=True).encode()).hexdigest()


class Reading:
    """A Check under way."""

    def __init__(self, of: int) -> None:
        self.of, self.done, self.stopped, self.ready = of, 0, "", threading.Event()
        self.lock = threading.Lock()


class Many:
    """Everything of these pages for one tool (web.BucketsTool)."""

    def __init__(self, tool: Any) -> None:
        self.tool = tool
        self._readings: dict[str, Reading] = {}
        self._threads: list[threading.Thread] = []
        self._later_lock = threading.RLock()
        self._run_lock = threading.Lock()

    # ------------------------------------------------------------ who may, and the files

    def allow(self) -> None:
        """Refused while S3 is off or not set up, and at View."""
        if VIEW_ONLY.on(self.tool):
            raise VIEW_ONLY.ViewOnly()
        self.tool._connected()
        if not self.tool._is_on():
            raise HttpError(409, "S3 is not connected to AWS yet. Finish the setup in the console, then try again.")

    @property
    def folder(self) -> Path:
        """Where the plans, the runs and the choice are kept."""
        return self.tool.state.folder / READS.MANY_FOLDER

    def _made(self) -> Path:
        make_state_folder(self.tool.state.folder)
        self.folder.mkdir(mode=0o700, exist_ok=True)
        return self.folder

    @property
    def journal(self) -> R.Journal:
        """The notes of the last run somebody started."""
        return R.Journal(self.folder / "run.jsonl")

    def buckets(self) -> L.Buckets:
        """The buckets Tidewater doesn't manage, from the kept check."""
        return L.Buckets(self.tool.state, self.tool.s)

    def _account(self) -> str:
        """The account signed in to, once the mark its role allows is known (mark.py)."""
        account = self.tool._account()
        self.tool.s = MARK.learn(self.tool.s, self.tool.aws, account)
        return account

    # ------------------------------------------------------------ the cards, the list, the form

    def cards(self, person: Person) -> dict[str, Any]:
        """What the cards in Settings show: the counts, the last run and the choice for later buckets."""
        b, run = self.buckets(), self.run_now()
        return {"state": b.state, "read_at": b.read_at, "managed": len(b.managed), "can_choose": len(b.of(L.OFF)), "cannot": len(b.of(L.CANT)),
                "check": {"may": CLEANUP._may_check(self.tool), "running": CLEANUP._checks_now(self.tool)},
                "run": {k: run[k] for k in ("state", "done", "of", "failed")} if run else None, "later": self.later(person),
                "notes": len(self._notes(b))}

    def _notes(self, buckets: L.Buckets) -> list[dict[str, Any]]:
        """Every row of "Buckets to know about" (manage_notes.py)."""
        run = self.journal.read()
        return NOTES.rows(buckets, self._chosen_but_left(run["plan"]) if run else [], ALONE)

    def notes(self, words: str, page: Any) -> dict[str, Any]:
        """One page of that table."""
        b = self.buckets()
        return NOTES.page(b.state, self._notes(b), words, page)

    def notes_file(self) -> dict[str, Any]:
        """That table as a file: every row, whatever is asked."""
        b = self.buckets()
        return NOTES.as_file(self._notes(b), b.read_at)

    def look_again(self, person: Person) -> dict[str, Any]:
        """The card's Look again: the nightly check, now. The cards, which say whether it runs."""
        if CLEANUP._may_check(self.tool):
            CLEANUP._check_again(self.tool)
        return self.cards(person)

    def form(self, body: dict[str, Any], person: Person) -> dict[str, Any]:
        """The form for what was chosen; for one bucket also the address of the form it has by itself."""
        pick = L.Pick(body.get("pick"), self.buckets())
        n = len(pick.go)
        name = pick.go[0]["bucket"]
        return {"count": n, "all": pick.all, "one": {"bucket": name, "form": f"/v1/forms/s3_bucket_adopt?bucket={name}"} if n == 1 else None,
                "form": {"kind": "form", "title": "Manage 1 bucket" if n == 1 else f"Manage {n:,} buckets", "fields": self._fields(person)}}

    def _fields(self, person: Person, saved: dict[str, Any] | None = None, as_kept: bool = False) -> list[dict[str, Any]]:
        """Owner, project, environment, and the other tags the settings ask for: the questions of one bucket, once for all.
        as_kept: people from the kept list only, as a page that opens asks AWS nothing."""
        from .web import PROJECT_OTHER, known_projects
        tool, saved = self.tool, saved or {}
        rules = TAGS.rules(tool.s, strict=False)
        owner = {**tool._owner_field(person, required=True, as_kept=as_kept), "help": "Who is responsible for them.", "missing": MT.MISSING["owner"]}
        if saved:
            owner["default"] = saved["owner"]
        fields = [owner,
                  CHOOSE.project_field(known_projects(tool.state.last_check()), {**PROJECT_OTHER, "help": "Lower-case letters, digits and dashes."},
                                       saved.get("project", ""), "What they are for."),
                  CHOOSE.environment_field(tool.s, saved.get("environment", ""), "Where they are used.")]
        if any(k not in TAGS.FROM_FIELD and k not in TAGS.tool_keys(tool.s) for k in rules.required):
            fields.append(NEW.ask_first(TAGS.tag_field(tool.s, label=NEW.TAGS_LABEL, current=saved.get("tags") or {},
                                                       help="Added where a bucket doesn’t have them."), rules))
        return fields

    # ------------------------------------------------------------ Check

    def check(self, body: dict[str, Any]) -> dict[str, Any]:
        """Read the tags of what was chosen and keep the plan. Answers after a few seconds, finished or not."""
        problems: dict[str, str] = {}
        pick = answers = None
        try:
            pick = L.Pick(body.get("pick"), self.buckets())
        except PlanRefused as e:
            problems.update(e.problems)
        try:
            answers = MT.read(body.get("fields"), self.tool.s)
        except PlanRefused as e:
            problems.update(e.problems)
        if problems or pick is None or answers is None:
            raise PlanRefused(problems)
        account = self._account()
        ident, reading = secrets.token_hex(16), Reading(len(pick.go))
        self._readings = {k: r for k, r in self._readings.items() if not r.ready.is_set() or r.stopped}
        self._readings[ident] = reading
        self._start(lambda: self._read(ident, reading, pick, answers, account))
        reading.ready.wait(WAIT)
        return self.plan(ident)

    def _start(self, work: Any) -> None:
        """work, in a thread of its own: it goes on when the page is closed."""
        self._threads = [t for t in self._threads if t.is_alive()]
        thread = threading.Thread(target=self.tool.with_request(work), daemon=True, name="tw-s3-manage-many")
        self._threads.append(thread)
        thread.start()

    def join(self, seconds: float = 30.0) -> None:
        """Wait for what is under way (tests)."""
        for t in self._threads:
            t.join(seconds)

    def _read(self, ident: str, reading: Reading, pick: L.Pick, answers: MT.Answers, account: str) -> None:
        def one(row: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
            if reading.stopped:
                return None, None
            try:
                return self._look(row, answers, account)
            finally:
                with reading.lock:
                    reading.done += 1
        try:
            with ThreadPoolExecutor(READERS, thread_name_prefix="tw-s3-check-many") as pool:
                found = list(pool.map(self.tool.with_request(one), pick.go))
            left = [{"bucket": r["bucket"], "region": r.get("region") or "", "reason": r["kind"], "why": L.why_not(r["kind"], r),
                     **({"by": r["managed_by"]} if r.get("managed_by") else {})} for r in pick.left]
            left += [out for _, out in found if out is not None]
            self._keep({"id": ident, "made_at": iso(self.tool.clock()), "answers": answers.to_dict(), "all": pick.all, "unticked": pick.unticked,
                        "read": len(pick.go), "rows": {row["bucket"]: row for row, _ in found if row is not None}, "left": left})
        except R.Stop:
            reading.stopped = READ_CUT
        except Exception:       # noqa: BLE001 - the page says it was cut short; nothing was written
            reading.stopped = READ_CUT
        finally:
            reading.ready.set()

    def _look(self, row: dict[str, Any], answers: MT.Answers, account: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """One bucket's tags -> (its part of the plan, None) or (None, why it is left out)."""
        name, region = row["bucket"], row.get("region") or ""

        def out(reason: str, why: str, by: str = "") -> tuple[None, dict[str, Any]]:
            # at_check: it was chosen and Check couldn't take it, so the run's result names it too (_left_at_check).
            return None, {"bucket": name, "region": region, "reason": reason, "why": why, "at_check": True, **({"by": by} if by else {})}
        R.may_go_on(self.tool)
        try:
            client = self.tool.aws.s3(region) if region else None
            if client is None:
                region, client = locate(self.tool.aws.s3, self.tool.s, name, account)
            tags = bucket_tags(client, name, account)
        except Exception as e:      # noqa: BLE001 - said beside the bucket
            if signed_out(e):
                raise R.Stop(R.SIGNED_OUT) from e
            why = R.trouble(e, region)
            kind = {R.NO_READ: L.NO, R.REGION: L.REGION, R.GONE: GONE}.get(why, UNREAD)
            return out(kind, WHY.get(kind) or L.why_not(kind, {**row, "reason": {L.NO: "refused", L.REGION: "region-off"}[kind]}))
        judged = MT.judge(answers, tags, self.tool.s, name, region, account)
        if judged.after is None:
            return out(judged.reason, judged.why, tags.get(TAG_MANAGED_BY, "") if judged.reason == L.TOOL else "")
        return {"bucket": name, "region": region, "before": tags, "after": judged.after}, None

    def _keep(self, doc: dict[str, Any]) -> None:
        """Keep a plan, sealed: one that was changed in the folder is not made."""
        folder = self._made()
        write_whole(folder / f"plan-{doc['id']}.json", json.dumps({**doc, "seal": _seal(doc)}, separators=(",", ":")))
        run = (self.journal.read() or {}).get("plan")
        old = sorted((p for p in folder.glob("plan-*.json") if p.stem != f"plan-{run}"), key=lambda p: p.stat().st_mtime, reverse=True)
        for path in old[PLANS_KEPT:]:
            path.unlink(missing_ok=True)

    def _kept(self, ident: str, any_age: bool = False) -> dict[str, Any]:
        """A kept plan, or 404: not there, changed since, or too old."""
        try:
            doc = json.loads((self.folder / f"plan-{ident}.json").read_text(encoding="utf-8")) if _ID.fullmatch(ident) else None
            fresh = doc is not None and doc["seal"] == _seal(doc) and doc["id"] == ident and (
                any_age or 0 <= self.tool.clock() - parse_iso(doc["made_at"]) + 1 < PLAN_HOURS * 3600)
        except (OSError, ValueError, KeyError, TypeError):     # not there or damaged: refused just below
            fresh = False
        if not fresh:
            raise NotFound(NO_PLAN)
        return doc

    def plan(self, ident: str, words: str = "", page: Any = 1) -> dict[str, Any]:
        """Check's page: how far the reading is, then the plan with one page of its buckets."""
        reading = self._readings.get(ident)
        if reading is not None and (reading.stopped or not reading.ready.is_set()):
            return {"plan": ident, "state": "stopped" if reading.stopped else "reading", "read": {"done": reading.done, "of": reading.of},
                    **({"message": reading.stopped} if reading.stopped else {})}
        doc = self._kept(ident)
        answers, rows = MT.Answers.from_dict(doc["answers"]), list(doc["rows"].values())
        wanted, asked = answers.wanted(), words.strip().casefold()
        n = len(rows)
        found = [r for r in rows if not asked or asked in f"{r['bucket']} {r['region']}".casefold()]
        part = L.paged(found, page, PLAN_ROWS)
        kept = {k: sum(k in r["before"] for r in rows) for k, _ in wanted}
        return {"plan": ident, "state": "ready", "read": {"done": doc["read"], "of": doc["read"]}, "all": doc["all"], "count": n,
                "tags": [{"key": k, "value": v, "added": n - kept[k], "kept": kept[k]} for k, v in wanted],
                "own_tags": self._own_tags(answers), "cost": self._cost(n),
                "buckets": {"q": words, **part, "rows": [
                    {"bucket": r["bucket"], "region": r["region"], "adds": [k for k, _ in wanted if k not in r["before"]],
                     "keeps": [{"key": k, "value": r["before"][k]} for k, _ in wanted if k in r["before"]]} for r in part["rows"]]},
                "left_out": self._summed(doc["left"])}

    def _own_tags(self, answers: MT.Answers) -> list[dict[str, str]]:
        """Tidewater's own tags, as on a bucket that has none."""
        asked = {k for k, _ in answers.wanted()}
        after = MT.judge(answers, {}, self.tool.s, "a-bucket", self.tool.s.default_region, "").after or {}
        return [{"key": k, "value": v} for k, v in after.items() if k not in asked]

    def _cost(self, n: int) -> dict[str, Any]:
        least, most = (round(x, 2) for x in STATS.month_dollars(n, self.tool.s.stats_refresh_hours))
        much = f"${least:,.2f}" if least == most else f"${least:,.2f} to ${most:,.2f}"
        return {"from": least, "to": most, "text": f"Cost: about {much} a month, for reading their sizes." if n else ""}

    def _summed(self, left: list[dict[str, Any]]) -> dict[str, Any]:
        """Buckets that are left out, as Check and the run's result show them."""
        return {"total": len(left), "groups": self._groups(left)}

    def _chosen_but_left(self, ident: str) -> list[dict[str, Any]]:
        """The chosen buckets that a plan's Check couldn't take, each with its own reason. None when the plan is gone or damaged."""
        try:
            left = self._kept(ident, any_age=True)["left"]
        except NotFound:
            return []
        return [r for r in left if r.get("at_check")]       # a plan of an older version has no such note

    def _left_at_check(self, ident: str) -> dict[str, Any]:
        """Those for the run's result, without the ones managed since."""
        now = self.buckets().managed
        return self._summed([r for r in self._chosen_but_left(ident) if r["bucket"] not in now])

    @staticmethod
    def _groups(left: list[dict[str, Any]]) -> list[dict[str, Any]]:
        one_tag = sum(r["reason"] == MT.TAG for r in left) == 1
        groups: dict[tuple[str, str], list[str]] = {}
        for r in left:
            if r["reason"] == L.TOOL and r.get("by"):
                why = TOOL_GROUP.format(by=r["by"])
            elif r["reason"] == MT.TAG and (one_tag or not r["why"].startswith(MT.CANNOT_USE)):
                why = r["why"]      # a single bucket's own words name the tag and its value
            else:
                why = GROUPS.get(r["reason"], r["why"])
            groups.setdefault((r["reason"], why), []).append(r["bucket"])
        return [{"reason": reason, "why": why, "count": len(names), "buckets": names[:NAMES_SHOWN]} for (reason, why), names in groups.items()]

    def left_out(self, ident: str, words: str, page: Any) -> dict[str, Any]:
        """One page of the buckets a plan leaves out, each with the reason."""
        asked = words.strip().casefold()
        left = [{k: r[k] for k in ("bucket", "region", "reason", "why")} for r in self._kept(ident)["left"]]
        return L.paged([r for r in left if asked in f"{r['bucket']} {r['region']}".casefold()], page, L.PAGE)

    def leave_out(self, ident: str, body: dict[str, Any]) -> dict[str, Any]:
        """The same plan without one bucket, as a new plan. Asks AWS nothing."""
        doc, name = self._kept(ident), body.get("bucket")
        row = doc["rows"].get(name) if isinstance(name, str) else None
        if row is None:
            raise PlanRefused({"bucket": "This bucket isn’t in the check."})
        if len(doc["rows"]) == 1:
            raise PlanRefused({"bucket": LAST_ONE})
        new = {k: v for k, v in doc.items() if k != "seal"} | {
            "id": secrets.token_hex(16), "rows": {k: v for k, v in doc["rows"].items() if k != name},
            "left": [{"bucket": name, "region": row["region"], "reason": MINE, "why": WHY[MINE]}, *doc["left"]]}
        self._keep(new)
        return self.plan(new["id"])

    # ------------------------------------------------------------ the run

    def run(self, body: dict[str, Any], person: Person) -> dict[str, Any]:
        """Start writing a plan. Sent twice, it starts once."""
        with self._run_lock:
            return self._run(body, person)

    def _run(self, body: dict[str, Any], person: Person) -> dict[str, Any]:
        ident = _named(body, "plan")
        last = self.journal.read()
        if last is not None and last["plan"] == ident:
            return self.run_page()
        doc = self._kept(ident)
        if body.get("count") != len(doc["rows"]) or isinstance(body.get("count"), bool):
            raise PlanRefused({"count": NOT_THE_NUMBER})
        if not doc["rows"]:
            raise PlanRefused({"count": L.NONE_LEFT})
        self._account()

        def begin() -> None:
            self.journal.begin({"plan": ident, "all": doc["all"], "at": iso(self.tool.clock()), "buckets": list(doc["rows"])})
            self._know([*doc["rows"], *doc["unticked"], *(r["bucket"] for r in doc["left"] if r["reason"] == MINE)])
        self._go(doc, list(doc["rows"]), person, begin, lambda name: doc["rows"][name])
        return self.run_page()

    def again(self, body: dict[str, Any], person: Person) -> dict[str, Any]:
        """The same run once more, for what is waiting or may work now. Their tags are read anew."""
        ident, last = _named(body, "run"), self.journal.read()
        if last is None or last["plan"] != ident:
            raise NotFound(NO_RUN)
        doc = self._kept(last["plan"], any_age=True)
        self._account()
        todo: list[str] = []
        unsure: set[str] = set()

        def begin() -> None:        # read again now that nothing else writes
            for name, r in (self.journal.read() or last)["rows"].items():
                if r["state"] in (R.WAITING, R.WRITING) or r.get("again"):
                    todo.append(name)
                    if r["state"] == R.WRITING or r.get("unsure"):
                        unsure.add(name)
                    else:
                        self.journal.note(bucket=name, state=R.WAITING)
        self._go(doc, todo, person, begin, lambda name: None, unsure)
        return self.run_page()

    def _go(self, doc: dict[str, Any], buckets: list[str], person: Person, begin: Any, sealed: Any, unsure: set[str] | None = None) -> None:
        folder = self._made()
        found, writing = ALIVE.claim(folder / ".writing")
        if found == ALIVE.HELD:
            raise HttpError(409, BUSY)
        mine = ALIVE.hold(folder / ".run", wait=1.0)
        try:
            begin()
        except BaseException:
            _release(mine, writing)
            raise
        work = R.Work(self.tool, self.journal, MT.Answers.from_dict(doc["answers"]), person, sealed)

        def go() -> None:
            try:
                stopped = work.all(buckets, frozenset(unsure or ()))
                self.journal.note(end=R.STOPPED if stopped else R.DONE, message=stopped)
            finally:
                _release(mine, writing)
        self._start(go)

    def run_now(self) -> dict[str, Any] | None:
        """The last run, counted. None when there was none."""
        going = R.held(self.folder / ".run")        # before the file: a run that ends in between then reads as going on, never as cut short
        run = self.journal.read()
        if run is None:
            return None
        state = R.RUNNING if going else run["end"] or R.STOPPED
        rows = {b: ({**r, "why": R.UNSURE[0], "what": R.UNSURE[1], "again": True, "unsure": True, "state": R.FAILED}
                    if r["state"] == R.WRITING and state != R.RUNNING else r) for b, r in run["rows"].items()}
        count = {s: sum(r["state"] == s for r in rows.values()) for s in (R.WAITING, R.DONE, R.FAILED)}
        return {"run": run["plan"], "state": state, "of": len(rows), "done": count[R.DONE], "failed": count[R.FAILED], "waiting": count[R.WAITING],
                "all": run["all"], "rows": rows}

    def run_page(self, page: Any = 1) -> dict[str, Any]:
        """How far the last run is; when it ended, its result with one page of the buckets that failed and those
        Check left out."""
        run = self.run_now()
        if run is None:
            raise NotFound(NO_RUN)
        rows = run.pop("rows")
        if run["state"] == R.RUNNING:
            return {k: run[k] for k in ("run", "state", "of", "done", "failed")} | {"message": None}
        bad = [{"bucket": b, **{k: r[k] for k in ("why", "what", "again")}} for b, r in rows.items() if r["state"] == R.FAILED]
        return {**run, "again": sum(r["again"] for r in bad) + run["waiting"], "unsure": any(r.get("unsure") for r in rows.values()),
                "message": self._why_stopped() if run["state"] == R.STOPPED else None, "later": self._choice()["mode"],
                "problems": L.paged(bad, page, L.PAGE), "left_out": self._left_at_check(run["run"])}

    def _why_stopped(self) -> str:
        """The words of the run's last line; without one it was cut short."""
        try:
            last = json.loads(self.journal.path.read_text(encoding="utf-8").rstrip("\n").rsplit("\n", 1)[-1])
        except (OSError, ValueError):       # no last line that can be read: the docstring
            return R.CUT
        return last.get("message") or R.CUT

    # ------------------------------------------------------------ buckets made later

    def _choice(self) -> dict[str, Any]:
        """The saved choice: as shipped, somebody chooses."""
        try:
            doc = json.loads((self.folder / "later.json").read_text(encoding="utf-8"))
            if doc["mode"] in ("choose", "manage"):
                return doc
        except (OSError, ValueError, KeyError, TypeError):     # none saved yet, or damaged: as shipped
            pass
        return {"mode": "choose"}

    def _save(self, **changed: Any) -> dict[str, Any]:
        with self._later_lock:
            doc = {**self._choice(), **changed}
            write_whole(self._made() / "later.json", json.dumps(doc, separators=(",", ":")))
            return doc

    def _know(self, names: Any) -> None:
        """Buckets that are not "made later" ever again: they were there, were managed once, or somebody left them out. AWS changes the
        day of a bucket when its rules are changed, so the day alone doesn't tell."""
        with self._later_lock:
            if (now := self._choice())["mode"] == "manage":
                self._save(known=sorted({*now.get("known", ()), *names}))

    def let_go(self, bucket: str) -> None:
        """Somebody stopped managing it: it stays that way."""
        self._know([bucket])

    def _may(self) -> str:
        """Why it can't be turned on here; "" when it can."""
        if self.tool.nightly is None and not self.tool.sample:
            return "This needs the nightly check of the installed service, and there is none here."
        if self.buckets().state != "ok":
            return "Tidewater checks your buckets first. Then you can turn this on."
        return ""

    def later(self, person: Person | None = None) -> dict[str, Any]:
        """The choice for buckets made later, whether it can be turned on here, and its form."""
        now, why = self._choice(), self._may()
        on = now["mode"] == "manage"
        saved = now.get("answers")
        return {"mode": now["mode"], "since": now.get("since") if on else None, "answers": saved if on else None, "may": not why, "why": why or None,
                "last": now.get("last"), "form": {"kind": "form", "fields": self._fields(person or Person("", "", ()), saved, as_kept=True)}}

    def save_later(self, body: dict[str, Any], person: Person) -> dict[str, Any]:
        """Save that choice. From the moment it is turned on, buckets made after it are managed by the nightly check."""
        mode = body.get("mode")
        if mode == "choose":
            self._save(mode=mode)       # the night's work looks at this before each bucket
        elif mode == "manage":
            if why := self._may():
                raise PlanRefused({"mode": why})
            answers = MT.read(body.get("fields"), self.tool.s)
            buckets, was = self.buckets(), self._choice()
            if was["mode"] == "manage":
                self._save(answers=answers.to_dict(), by=person.id)       # other answers: it counts from the same moment
            else:
                self._save(mode=mode, answers=answers.to_dict(), by=person.id, since=iso(self.tool.clock()),
                           known=sorted({*buckets.managed, *(r["bucket"] for r in buckets.rows)}))
        else:
            raise PlanRefused({"mode": "choose or manage"})
        return self.later(person)

    def tonight(self) -> None:
        """After the nightly check: manage the buckets made since it was turned on. Does nothing as shipped."""
        if self._choice()["mode"] != "manage" or VIEW_ONLY.on(self.tool) or not self.tool._is_on():
            return
        with self.tool.one_request():
            folder = self._made()
            found, writing = ALIVE.claim(folder / ".writing")
            if found == ALIVE.HELD:
                self._say("Buckets made later wait for the next night, as Tidewater was still adding tags to others.", "attention")
                return
            try:
                self._tonight(folder)
            except Exception:       # noqa: BLE001 - AWS gave no list: the next night looks again
                self._say("Couldn’t look for buckets made later. The next nightly check tries again.", "attention")
            finally:
                _release(writing)

    def _tonight(self, folder: Path) -> None:
        now = self._choice()
        self._account()
        since, known, buckets = parse_iso(now["since"]), set(now.get("known", ())), self.buckets()
        listed = {b["Name"]: b.get("CreationDate") for b in bucket_pages(self.tool.aws.s3(self.tool.s.default_region))}
        later = {n for n, made in listed.items() if n not in known and isinstance(made, datetime) and _seconds(made) > since}
        self._know([*(listed.keys() - later), *buckets.managed])
        new = [r["bucket"] for r in buckets.of(L.OFF) if r["bucket"] in later]
        if not new:
            self._save(last={"at": iso(self.tool.clock()), "text": "No new buckets to manage."})
            return
        journal = R.Journal(folder / "later.jsonl")
        journal.begin({"plan": "later", "all": False, "buckets": new})

        def still_on() -> None:
            if self._choice()["mode"] != "manage":
                raise R.Stop(R.SWITCHED)
        stopped = R.Work(self.tool, journal, MT.Answers.from_dict(now["answers"]), NIGHTLY, lambda name: None, still_on).all(new)
        rows = (journal.read() or {"rows": {}})["rows"]
        done = [b for b, r in rows.items() if r["state"] == R.DONE]
        self._know(done)
        self._say(_night_words(done, [(b, r["why"]) for b, r in rows.items() if r["state"] == R.FAILED], stopped),
                  "ok" if len(done) == len(new) else "attention")

    def _say(self, text: str, tone: str) -> None:
        """Where the nightly check's result shows, and on the card."""
        self.tool.state.add_activity(f"Check: {text}", tone, kind="check")
        self._save(last={"at": iso(self.tool.clock()), "text": text})


def _named(body: dict[str, Any], key: str) -> str:
    if not isinstance(body.get(key), str) or not body[key]:
        raise PlanRefused({key: "This page is out of date. Go back and check again."})
    return body[key]


def _seconds(made: datetime) -> float:
    return (made if made.tzinfo else made.replace(tzinfo=timezone.utc)).timestamp()


def _night_words(done: list[str], failed: list[tuple[str, str]], stopped: str) -> str:
    def names(all_: list[str]) -> str:
        return and_words(all_, most=3, commas_only=True)
    said = [f"Tidewater now manages {len(done)} new bucket{'' if len(done) == 1 else 's'}: {names(done)}."] if done else []
    if failed:
        said.append(f"{len(failed)} new bucket{' is' if len(failed) == 1 else 's are'} not managed yet: {names([b for b, _ in failed])}. "
                    f"{failed[0][1]}.")
    if stopped:
        said.append(stopped)
    return " ".join(said) or "No new buckets to manage."


def _release(*locks: Any) -> None:
    for lock in locks:
        if lock is not None:
            lock.release()


# ------------------------------------------------------------ the addresses

def answer(many: Many, method: str, path: str, query: dict[str, str], body: Any, person: Person) -> dict[str, Any]:
    """One request under BASE, or for the file of "Buckets to know about" (NOTES.FILE). The caller has checked that an admin asks. body: gives what was sent."""
    if method == "GET" and path == BASE and VIEW_ONLY.on(many.tool):
        return dict(AT_VIEW)        # the card is there and says what has to change first
    many.allow()
    rest = path.removeprefix(BASE).strip("/").split("/")
    words, page = query.get("q", ""), query.get("page", "1")

    def only(*methods: str) -> None:
        if method not in methods:
            raise HttpError(405, f"use {' or '.join(methods)}")
    if path == NOTES.FILE:
        only("GET")
        return many.notes_file()
    match rest:
        case [""]:
            only("GET")
            return many.cards(person)
        case ["check"]:
            only("POST")
            return many.look_again(person)
        case ["list"]:
            only("GET")
            return many.buckets().page(query.get("filter") or L.OFF, words, page)
        case ["notes"]:
            only("GET")
            return many.notes(words, page)
        case ["form"]:
            only("POST")
            return many.form(body(), person)
        case ["plan"]:
            only("POST")
            return many.check(body())
        case ["plan", ident]:
            only("GET")
            return many.plan(ident, words, page)
        case ["plan", ident, "left-out"]:
            only("GET")
            return many.left_out(ident, words, page)
        case ["plan", ident, "leave-out"]:
            only("POST")
            return many.leave_out(ident, body())
        case ["run"]:
            only("GET", "POST")
            return many.run_page(page) if method == "GET" else many.run(body(), person)
        case ["run", "again"]:
            only("POST")
            return many.again(body(), person)
        case ["later"]:
            only("PUT")
            return many.save_later(body(), person)
    raise NotFound()


def openapi_paths(ok: dict[str, Any], err: dict[str, Any]) -> dict[str, Any]:
    """These addresses for openapi.json. docs/manage-many.md has the answers."""
    word, many = {"type": "string"}, {"type": "object"}
    refusals = {"200": ok, "401": err, "403": err, "405": err, "409": err, "503": err}
    listed = [{"name": "q", "in": "query", "required": False, "schema": word, "description": "part of a name, a region or a tag"},
              {"name": "page", "in": "query", "required": False, "schema": word, "description": "from 1; past the end: the last one"}]
    plan = [{"name": "plan", "in": "path", "required": True, "schema": word, "description": "the plan's id"}]

    def get(what: str, *parameters: dict[str, Any], **more: Any) -> dict[str, Any]:
        return {"get": {"summary": what, "responses": {**refusals, **more}, **({"parameters": list(parameters)} if parameters else {})}}

    def send(method: str, what: str, properties: dict[str, Any], required: list[str], *parameters: dict[str, Any]) -> dict[str, Any]:
        return {method: {"summary": what, "responses": {**refusals, "400": err, "404": err, "422": err},
                         **({"parameters": list(parameters)} if parameters else {}), "requestBody": {"required": True, "content": {
                             "application/json": {"schema": {"type": "object", "required": required, "properties": properties}}}}}}
    which = {"name": "filter", "in": "query", "required": False, "schema": {"type": "string", "enum": [L.OFF, L.CANT]},
             "description": "off: can be chosen; cant: can't be, with the reason"}
    return {
        BASE: get("Settings, Amazon S3: how many buckets can be managed, the last run, and the choice for buckets made later. Asks AWS nothing"),
        f"{BASE}/check": send("post", "Look for buckets now: the nightly check, by hand. Answers the cards", {}, []),
        f"{BASE}/list": get("The buckets S3 doesn't manage, 20 a page, from the last check", which, *listed, **{"422": err}),
        f"{BASE}/notes": get("Buckets to know about, 20 a page: left out by the last run, managed with a name that doesn't follow the naming rule, "
                             "or not to be chosen. Asks AWS nothing", {**listed[0], "description": "part of a name, a region or a reason"}, listed[1]),
        NOTES.FILE: get("Buckets to know about as a CSV file: always every row"),
        f"{BASE}/form": send("post", "The form for the chosen buckets", {"pick": many}, ["pick"]),
        f"{BASE}/plan": send("post", "Read the chosen buckets' tags and make the plan. Changes nothing", {"pick": many, "fields": many}, ["pick", "fields"]),
        f"{BASE}/plan/{{plan}}": get("The plan, or how far the reading is", *plan, *listed, **{"404": err}),
        f"{BASE}/plan/{{plan}}/left-out": get("Every bucket the plan leaves out, and why", *plan, *listed, **{"404": err}),
        f"{BASE}/plan/{{plan}}/leave-out": send("post", "The same plan without one bucket, as a new plan", {"bucket": word}, ["bucket"], *plan),
        f"{BASE}/run": {**get("How far the run is, then its result", listed[1], **{"404": err}),
                        **send("post", "Add the plan's tags to its buckets", {"plan": word, "count": {"type": "integer"}}, ["plan", "count"])},
        f"{BASE}/run/again": send("post", "Try the buckets again that are not done", {"run": word}, ["run"]),
        f"{BASE}/later": send("put", "Buckets made later: choose them yourself, or the nightly check manages them",
                              {"mode": {"type": "string", "enum": ["choose", "manage"]}, "fields": many}, ["mode"])}
