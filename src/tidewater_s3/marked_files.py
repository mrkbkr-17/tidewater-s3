"""A malware scan found a threat: its item under Needs you, and the one plan that blocks marked files in every bucket with scanning on
(and the one that opens them again).

The item comes from the numbers the nightly check keeps (malware.counts); AWS is not asked. A number that was not read makes no item.

The plan holds one ordinary scan plan (malware.build) for each bucket, so each bucket is planned, checked again, applied, read back and
noted for undo as by itself, and the setting scan_deny_threats, which is saved only when the plan is applied. It changes a
bucket's policy and tags, never its scanning: a bucket whose scanning is not as recorded is left out and named. When one
bucket fails the others still go on, the answer names both, and the next plan holds only the rest."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from tidewater_toolkit import pages as P
from tidewater_toolkit import plan as kit
from tidewater_toolkit.plan import PlanError

from . import malware as SCAN
from . import need_kinds as KINDS
from . import plan_words as WORDS
from . import trouble as TR
from . import undo as UNDO
from .apply import ApplyResult, apply_plan
from .plan import Plan
from .recipe import PlanRefused
from .settings import Settings, from_dict
from .verify import error_code

ITEM = "threat:"                    # its Needs you id: one for each bucket
SETTING = "scan_deny_threats"
BLOCK, OPEN = "block-all", "open-all"           # the choices of a scan plan that are for every scanned bucket
KIND, VERSION = "tidewater-s3/plan-marked-files", 1
MARK = "scan_blocks"                # in a bucket's check entry: its policy keeps marked files closed

BLOCK_LABEL, OPEN_LABEL = "Block in all scanned buckets", "Stop blocking marked files"
STOP_LABEL = OPEN_LABEL         # on a bucket's page, as the item goes a day after the last threat
ALL_BLOCKED = "Marked files are blocked in all buckets that have malware scanning on."
UNDO_LINE = "You can turn it off again, and the files can then be opened as before."
OPENED = "Marked files are no longer blocked. They can be opened as before."
ALSO_ALONE = "This also stops the blocking in buckets where you turned it on one by one."
NOBODY = ("While a file is marked, no one can open or download it, not even you. Anyone who can change its tags can remove "
          "the mark.")
FIND_IT = "To find the file, open GuardDuty in the AWS console. Tidewater reads only the numbers."
NOT_AS_RECORDED = "its malware scanning doesn’t match its settings in Tidewater. Check that first"

# S3's list prices in dollars for one request, and how many a bucket takes at most: its policy and tags written, and its settings
# read when the plan is made, before the change and after it (tests/test_marked_files.py counts them).
WRITE, READ = 0.005 / 1000, 0.0004 / 1000
WRITES, READS = 2, 60


# ------------------------------------------------------------ what the last check kept

def _entries(last: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    return ((last or {}).get("result") or {}).get("buckets") or []


def scanned(last: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """The buckets with malware scanning on, as the last check found them."""
    return [b for b in _entries(last) if isinstance(b.get("scan"), dict)]


def _number(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def found(last: Mapping[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Needs you id -> the bucket's entry, for each bucket whose numbers hold a threat."""
    return {ITEM + b["bucket"]: b for b in scanned(last) if _number(b["scan"].get("threats"))}


def all_blocked(last: Mapping[str, Any] | None, settings: Settings) -> bool:
    """Whether marked files are blocked everywhere: by the setting, and in every scanned bucket as the last check found it."""
    return settings.scan_deny_threats and all(b.get(MARK) is True for b in scanned(last))


def cost_line(buckets: int) -> str:
    """What the plan costs for this many buckets, in a sentence."""
    dollars = buckets * (WRITES * WRITE + READS * READ)
    much = "less than a cent" if dollars < 0.01 else f"about ${dollars:.2f}"
    return f"This costs {much}, for the few requests that set it."


def need(entry: dict[str, Any], last: Mapping[str, Any], settings: Settings) -> dict[str, Any]:
    """The item under Needs you for one bucket with a threat, with the choices that fit what is blocked now."""
    name, threats, scans = entry["bucket"], entry["scan"]["threats"], _number(entry["scan"].get("scans"))
    of = f"{threats:,}" if scans is None else f"{threats:,} of {scans:,}"
    files = "file" if (threats if scans is None else scans) == 1 else "files"
    marked = "one new file as a threat" if threats == 1 else f"{threats:,} new files as threats"
    the_file = "the file" if threats == 1 else "the files"
    later = P.choice("later", "Not now", "Hides this for a day.")
    wait = P.choice("wait", "Hide until the next check", "It comes back if the next check still finds a threat.")
    if all_blocked(last, settings):
        now = ALL_BLOCKED
        choices = [wait, later, P.choice("open", OPEN_LABEL, "The files can then be opened as before.")]
        undo = "Nothing changes until you confirm a plan."
    else:
        now = "" if entry.get(MARK) is True else f"People can still open {the_file}, because blocking marked files is off."
        many, every = len(scanned(last)), len(_entries(last))
        what = (f"Block marked files in all your buckets that have malware scanning on. That is {many:,} of {every:,} "
                f"{'bucket' if every == 1 else 'buckets'} today. {NOBODY} {cost_line(many)}")
        choices = [P.choice("block", BLOCK_LABEL, f"{now} {what}".strip()), later]
        undo = UNDO_LINE
    return KINDS.row(P.need(
        ITEM + name, f"A malware scan found a threat in the bucket {name}", f"{of} new {files} in the last 24 hours.",
        choices=choices, own_words=False, snooze=True, undo=undo,
        details="\n".join(x for x in (f"The scan marked {marked}. AWS keeps the result as a tag on {the_file}.", now, FIND_IT) if x),
        kind=KINDS.THREAT), "See what to do", broken=True)


# ------------------------------------------------------------ the plan

class _ReadOnce:
    """GuardDuty with its list of protection plans read once: each bucket's plan asks for the whole list, and none here changes
    it. Nothing but those two reads goes through."""

    def __init__(self, client: Any) -> None:
        self._client, self._kept = client, {}

    def _once(self, method: str, args: dict[str, Any]) -> Any:
        key = (method, tuple(sorted(args.items())))
        if key not in self._kept:
            self._kept[key] = getattr(self._client, method)(**args)
        return self._kept[key]

    def list_malware_protection_plans(self, **args: Any) -> Any:
        """GuardDuty's call of this name, each page asked once."""
        return self._once("list_malware_protection_plans", args)

    def get_malware_protection_plan(self, **args: Any) -> Any:
        """GuardDuty's call of this name, each plan asked once."""
        return self._once("get_malware_protection_plan", args)


class _Clients:
    def __init__(self, aws: Any) -> None:
        self._aws, self._guard = aws, {}

    def __call__(self, service: str, region: str) -> Any:
        if service != "guardduty":
            return self._aws.client(service, region)
        if region not in self._guard:
            self._guard[region] = _ReadOnce(self._aws.client(service, region))
        return self._guard[region]


def make(aws: Any, account: str, settings: Settings, last: Mapping[str, Any] | None, block: bool) -> tuple[dict[str, Any], list[Plan]]:
    """The sealed plan document and the buckets' plans in it. Which buckets: those GuardDuty scans now for this tool, in the regions of the
    last check, so one turned on since then is in it too."""
    wanted = from_dict({SETTING: block}, settings)
    clients, plans, left = _Clients(aws), [], []
    recorded = {b["bucket"]: b["region"] for b in scanned(last)}
    for region in sorted({str(b["region"]) for b in _entries(last) if b.get("region")}):
        now = SCAN.inventory(clients("guardduty", region))
        ours = {name for name, p in now.items() if p["owner"] in settings.marks}
        for name in sorted(ours | {n for n, r in recorded.items() if r == region}):
            folder = ((now.get(name) or {}).get("prefixes") or [""])[0]
            try:
                plan = SCAN.build(aws.s3(region), clients("guardduty", region), account, wanted, name, region, "on", folder)
            except PlanRefused as e:
                left.append({"bucket": name, "why": "; ".join(map(str, e.problems.values()))})
                continue
            except Exception as e:
                if error_code(e) == "NoSuchBucket":
                    continue
                if error_code(e) == "AccessDenied" and (why := TR.words(e)):     # one closed bucket must not keep the others open
                    left.append({"bucket": name, "why": why})
                    continue
                raise
            had = plan.before["tags"].get(SCAN.TAG)
            if had is None and name not in now:
                continue        # its scanning was turned off since the check
            if had != plan.expected["tags"][SCAN.TAG] or any(c.service != "s3" for c in plan.calls):
                left.append({"bucket": name, "why": NOT_AS_RECORDED})
            elif plan.calls:
                plans.append(plan)
    plans.sort(key=lambda p: p.bucket)
    left.sort(key=lambda x: x["bucket"])
    body = {"kind": KIND, "version": VERSION, "created_by": "tidewater-s3", "bucket": "", "region": "", "account_id": account,
            "request": {"choice": BLOCK if block else OPEN, "left_out": left},
            "calls": [c.to_dict() for p in plans for c in p.calls],
            "expected": {SETTING: block, "plans": [p.to_dict() for p in plans]},
            "notes": _notes(block, len(plans), left), "action": "scan", "before": {SETTING: settings.scan_deny_threats}}
    return kit.seal(body), plans


def _notes(block: bool, buckets: int, left: list[dict[str, str]]) -> list[str]:
    said = [NOBODY, cost_line(buckets), UNDO_LINE] if block else ["The files can then be opened as before.", ALSO_ALONE, cost_line(buckets)]
    return said + [f"Left out: {x['bucket']}. {x['why'][:1].upper()}{x['why'][1:].rstrip('.')}." for x in left]


def shown(doc: dict[str, Any], plans: list[Plan]) -> dict[str, Any]:
    """The plan as /v1/plan answers it: one step for the setting and one for each bucket, by name."""
    block = doc["expected"][SETTING]
    change = doc["before"][SETTING] != block
    steps = ([f"Turn {'on' if block else 'off'} blocking marked files"] if change else []) + [
        f"Block marked files in the bucket {p.bucket}" if block else f"Let marked files be opened again in the bucket {p.bucket}"
        for p in plans]
    calls = [c for p in plans for c in p.calls]
    readable = {**doc, "calls": [c.shown() for c in calls],
                "expected": {**doc["expected"], "plans": [p.shown() for p in plans]}}
    answer = {"status": "planned" if steps else "nothing to do", "plan": doc, "shown": readable,
              "summary": [WORDS.STEPS_HEAD, *[f"  - {s}" for s in steps]] if steps else [WORDS.NONE_LINE],
              "steps": steps, "details": WORDS.details(calls), "notes": doc["notes"], "bucket": "", "region": "",
              "action": "scan", "confirm_name": None, "apply": "/v1/apply"}
    if steps:
        answer["confirm_label"] = BLOCK_LABEL if block else OPEN_LABEL
        if not block:
            answer["warn"] = True
    return answer


def is_one(doc: Any) -> bool:
    """Whether this is the plan document for all scanned buckets, not one bucket's plan."""
    return isinstance(doc, dict) and doc.get("kind") == KIND


def read(doc: dict[str, Any], account: str) -> tuple[bool, list[Plan]]:
    """Whether it blocks, and its buckets' plans; PlanError for one that is not whole or is of another account."""
    kit.check_header(doc, KIND, VERSION, "Tidewater S3")
    kit.check_checksum(doc, kit.checksum({k: v for k, v in doc.items() if k != "checksum"}))
    try:
        block, plans = doc["expected"][SETTING], [Plan.from_dict(p) for p in doc["expected"]["plans"]]
        sound = isinstance(block, bool) and doc["request"]["choice"] == (BLOCK if block else OPEN) and \
            json.dumps(doc["calls"]) == json.dumps([c.to_dict() for p in plans for c in p.calls])
    except (KeyError, TypeError) as e:
        raise PlanError("the plan is malformed; make it again") from e
    if not sound or any(p.action != "scan" or p.request.get("choice") != "on" or any(c.service != "s3" for c in p.calls) for p in plans):
        raise PlanError("the plan's parts do not belong together; make it again")
    if any(a != account for a in (doc["account_id"], *(p.account_id for p in plans))):
        raise PlanError("this plan was made for a different AWS account than the one signed in")
    return block, plans


def apply(aws: Any, account: str, settings: Settings, plans: list[Plan]) -> list[tuple[Plan, Any]]:
    """Each bucket's plan made, one after the other; one that fails does not stop the rest. settings: with the setting as the plan wants it."""
    clients, out = _Clients(aws), []
    for plan in plans:
        try:
            client = aws.s3(plan.region)
        except Exception as e:      # no sign-in, say: the rest of the answer, and putting the setting back, still have to happen
            out.append((plan, ApplyResult(plan.bucket, plan.region, "refused", TR.recheck(e, SCAN.CHANGED), plan_checksum=plan.checksum)))
            continue
        # The one confirmation is for every bucket the plan names, so no name is typed back for each.
        out.append((plan, apply_plan(plan, client, account, confirm=plan.bucket, settings=settings, target_for=clients,
                                     kms_for=lambda r: aws.client("kms", r))))
    return out


def touched(results: list[tuple[Plan, Any]]) -> bool:
    """Whether anything may have changed in AWS."""
    return any(r.status in ("done", "differs") or UNDO._made(r.calls) for _, r in results)


def result(doc: dict[str, Any], block: bool, results: list[tuple[Plan, Any]], saved: bool) -> dict[str, Any]:
    """The answer of /v1/apply: which buckets are done and which are not."""
    done = [p.bucket for p, r in results if r.status == "done"]
    not_done = [(p.bucket, r.message.replace("; plan again.", ".")) for p, r in results if r.status != "done"]
    if not_done:
        words = (f"Done: {', '.join(done)}. " if done else "") + f"Not done: {', '.join(b for b, _ in not_done)}. "
        words += not_done[0][1] if len(not_done) == 1 else " ".join(f"{b}: {why}" for b, why in not_done)
        words += " Make a new plan for the rest." if done or saved else " Make a new plan."
        status = "failed" if touched(results) else "refused"
    else:
        left = [x["bucket"] for x in doc["request"]["left_out"]]
        words, status = (ALL_BLOCKED if block else OPENED), "done"
        if left:
            words = (f"{'Blocked' if block else 'Opened again'} in: {', '.join(done)}. " if done else "") + f"Left out: {', '.join(left)}."
    calls = [c for _, r in results for c in r.calls]
    return {"status": status, "result": TR.with_support({
        "bucket": "", "region": "", "status": status, "message": words, "calls": calls,
        "differences": [d for _, r in results for d in r.differences], "plan_checksum": doc["checksum"]},
        next((r.support for _, r in results if r.support), None))}
