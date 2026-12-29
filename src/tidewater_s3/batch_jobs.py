"""S3 Batch Operations jobs of this tool: the one-time copies `tw-s3 replicate --existing` starts, read back and said in
plain words. Read only: ListJobs and DescribeJob.

S3 keeps a job's record for 90 days. ListJobs says nothing of the bucket a job copies, so this tool's jobs are known by the
description it gives them ("tw-s3: copy what is already in BUCKET to DEST"); jobs made another way are not looked at.

A job is one of:
- running: New, Preparing (S3 lists the files first), Ready, Active, Completing, Pausing, Paused (S3 lets a job of a
  higher priority go first and goes on by itself);
- waiting for a yes: Suspended. S3 does not start it until someone confirms it (the S3 console, Batch Operations);
- stopped: Failed or Failing (S3 stops a job once over half of the files it tried failed, or when it could not list
  them), Cancelled or Cancelling;
- finished: Complete, with or without files that failed.
The jobs this tool starts ask S3 for no completion report: which files failed shows on the files themselves, marked
FAILED (tw-s3 files BUCKET --replication). A job made with a report may still have none: S3 writes it only at the end,
and not when the job failed before it copied anything.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable

from tidewater_toolkit.measure import counted

from . import trouble as TR
from .recipe import PlanRefused
from .verify import error_code

PREFIX = "tw-s3: copy what is already in "
SETTING = "One-time copy"           # its line on the bucket page
RUNNING = ("New", "Preparing", "Ready", "Active", "Completing", "Pausing", "Paused")
WAITING = ("Suspended",)
STOPPED = ("Failed", "Failing", "Cancelled", "Cancelling")
FINISHED = ("Complete",)
BLOCKS = RUNNING + WAITING          # a second copy to the same place is refused while one of these is there
PAGES = 100                         # ListJobs pages read at most (up to 1,000 jobs each)
DESCRIBED = 10                      # jobs of one bucket read in full at most, besides those still running or waiting
STATE = {**{s: "running" for s in RUNNING}, **{s: "waiting" for s in WAITING},
         **{s: "stopped" for s in STOPPED}, **{s: "finished" for s in FINISHED}}


def description(bucket: str, destination: str) -> str:
    """What this tool calls its job: the job's own description, as S3 keeps it (at most 256 characters)."""
    return f"{PREFIX}{bucket} to {destination}"[:256]


def _parts(text: str) -> tuple[str, str] | None:
    if not text.startswith(PREFIX) or " to " not in text[len(PREFIX):]:
        return None
    bucket, dest = text[len(PREFIX):].split(" to ", 1)
    return bucket, dest


def _when(value: Any) -> str:
    if isinstance(value, datetime):
        return (value.astimezone(timezone.utc) if value.tzinfo else value).strftime("%Y-%m-%d %H:%M UTC")
    return str(value or "")


def _n(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _made(j: dict[str, Any]) -> float:
    at = j.get("CreationTime")
    return (at if at.tzinfo else at.replace(tzinfo=timezone.utc)).timestamp() if isinstance(at, datetime) else 0.0


def jobs(control: Any, account: str, bucket: str, destination: str = "") -> list[dict[str, Any]]:
    """This tool's copy jobs of bucket (to destination, when given), newest first, each read in full. Raises the
    first AWS error (the caller says it could not be looked at)."""
    found: list[dict[str, Any]] = []
    token = None
    for _ in range(PAGES):
        page = control.list_jobs(AccountId=account, MaxResults=1000, **({"NextToken": token} if token else {}))
        for j in page.get("Jobs") or []:
            parts = _parts(str(j.get("Description") or ""))
            if parts and parts[0] == bucket and (not destination or parts[1] == destination):
                found.append(j)
        token = page.get("NextToken")
        if not token:
            break
    found.sort(key=_made, reverse=True)
    out = []
    for j in [j for i, j in enumerate(found) if i < DESCRIBED or j.get("Status") in BLOCKS]:
        try:
            full = control.describe_job(AccountId=account, JobId=j["JobId"]).get("Job") or {}
        except Exception as e:
            if error_code(e) not in ("NotFoundException", "NoSuchJob"):
                raise
            continue        # gone between the list and the read: S3 keeps a job 90 days
        out.append({**j, **full})
    return out


def read(control_for: Callable[[], Any] | None, account: str, bucket: str, destination: str = "") -> dict[str, Any]:
    """{"jobs": [...as job_doc], "unread": words or None}. Never raises: what could not be read is in unread."""
    if control_for is None:
        return {"jobs": [], "unread": None}
    try:
        found = jobs(control_for(), account, bucket, destination)
    except Exception as e:
        code = error_code(e)
        why = ("the tool's role may not read S3 Batch Operations jobs yet (it was set up before it could): run "
               "tw-s3 setup again" if code in ("AccessDenied", "AccessDeniedException") else TR.why(e))
        return {"jobs": [], "unread": f"Earlier one-time copies could not be looked at: {why}"}
    return {"jobs": [job_doc(j) for j in found], "unread": None}


def job_doc(j: dict[str, Any]) -> dict[str, Any]:
    """One S3 Batch Operations job as the pages and --json have it: its state, counts, reason and report."""
    p = j.get("ProgressSummary") or {}
    total, done, failed = _n(p.get("TotalNumberOfTasks")), _n(p.get("NumberOfTasksSucceeded")), _n(p.get("NumberOfTasksFailed"))
    status = str(j.get("Status") or "")
    parts = _parts(str(j.get("Description") or "")) or ("", "")
    report = j.get("Report") or {}
    reasons = [str(r.get("FailureReason") or r.get("FailureCode") or "").strip() for r in j.get("FailureReasons") or []]
    doc = {"job_id": str(j.get("JobId") or ""), "status": status, "state": STATE.get(status, "unknown"),
           "bucket": parts[0], "destination": parts[1], "made": _when(j.get("CreationTime")),
           "ended": _when(j.get("TerminationDate")), "file_count": total, "copied_count": done, "failed_count": failed,
           "left_count": max(total - done - failed, 0), "why": "; ".join(r for r in reasons if r) or str(j.get("StatusUpdateReason") or j.get("SuspendedCause") or ""),
           "report": bool(report.get("Enabled"))}
    if doc["report"]:
        doc["report_at"] = f"s3://{str(report.get('Bucket') or '').removeprefix('arn:aws:s3:::')}/" + \
            "/".join(x for x in (str(report.get("Prefix") or "").strip("/"), f"job-{doc['job_id']}/results/") if x)
    doc["words"] = words(doc)
    return doc


def _counts(d: dict[str, Any]) -> str:
    if not d["file_count"]:
        return "no files counted yet"
    out = f"{d['copied_count']:,} of {counted(d['file_count'], 'file')} copied"
    if d["failed_count"]:
        out += f", {d['failed_count']:,} failed"
    return out


def words(d: dict[str, Any]) -> str:
    """One line for a job, ending with a full stop."""
    to = f" to {d['destination']}" if d["destination"] else ""
    when = f" (started {d['made']})" if d["made"] else ""
    s, state = d["status"], d["state"]
    if s in ("New", "Preparing"):
        line = f"One-time copy{to}{when}: S3 is still listing the files to copy."
    elif s in ("Pausing", "Paused"):
        line = (f"One-time copy{to}{when}: paused by S3 while a job that goes first runs; it goes on by itself. "
                f"So far {_counts(d)}.")
    elif state == "running":
        line = f"One-time copy{to}{when}: running, {_counts(d)}."
    elif state == "waiting":
        line = (f"One-time copy{to}{when}: waiting for a yes. S3 does not start it until someone confirms it in the S3 "
                "console (Batch Operations, the job, Run job), or cancels it there.")
    elif s in ("Failed", "Failing"):
        why = d["why"]
        line = (f"One-time copy{to}{when}: stopped part way, {_counts(d)}" if d["copied_count"] or d["failed_count"] else
                f"One-time copy{to}{when}: stopped before it copied anything") + \
               (f". S3 says: {why.rstrip('.')}." if why else ".") + \
               (" S3 stops a copy once over half of the files it tried failed." if d["failed_count"] and d["failed_count"] * 2 > d["copied_count"] + d["failed_count"] else "")
    elif s in ("Cancelled", "Cancelling"):
        line = f"One-time copy{to}{when}: cancelled, {_counts(d)}."
    elif s == "Complete" and not d["file_count"]:
        line = f"One-time copy{to}{when}: finished, there was nothing to copy."
    elif s == "Complete":
        line = (f"One-time copy{to}{when}: finished, {_counts(d)}." if d["failed_count"] or d["left_count"] else
                f"One-time copy{to}{when}: finished, all {counted(d['file_count'], 'file')} copied.")
    else:
        line = f"One-time copy{to}{when}: S3 says {s or 'nothing'} about it, a state this tool does not know."
    if d["failed_count"] or (state == "stopped" and d["left_count"]):
        line += " " + report_words(d)
    return line


def report_words(d: dict[str, Any]) -> str:
    """Where S3's report of the files is, or how to find the failed files without one."""
    bucket = d["bucket"] or "BUCKET"
    names = f"tw-s3 files {bucket} --replication marks each file that failed as COPY FAILED"
    if not d["report"]:
        return f"S3 was asked for no report of the files, so they are not listed here: {names}."
    if d["state"] in ("running", "waiting"):
        return f"S3 writes its report at the end, under {d['report_at']}."
    if not (d["copied_count"] or d["failed_count"]):
        return f"S3 wrote no report, as it stopped before copying anything: {names}."
    return f"S3's report should be under {d['report_at']}; if it is not there (deleted, or never written), {names}."


def again_words(d: dict[str, Any]) -> str:
    """For a plan that copies again after a job that did not copy everything."""
    if d["state"] == "stopped" or d["failed_count"]:
        return (f"The last one-time copy (job {d['job_id']}) did not copy everything: {_counts(d)}. This copy takes only "
                "the files not copied yet and those that failed, and is charged again per job and per file. Fix what "
                "made them fail first, or they fail again.")
    if d["state"] == "finished":
        return (f"A one-time copy already finished (job {d['job_id']}, {_counts(d)}). This one takes only files not copied "
                "since, and is charged again per job.")
    return ""


def blocking(found: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The first job that is still under way, so that no second one starts beside it; None when there is none."""
    return next((d for d in found if d["status"] in BLOCKS), None)


def refuse_second(found: list[dict[str, Any]]) -> None:
    """A second copy to the same place is refused while one is still running or waits for a yes."""
    d = blocking(found)
    if d is None:
        return
    if d["state"] == "waiting":
        raise PlanRefused({"existing": f"a one-time copy to {d['destination']} is already waiting for a yes (job {d['job_id']}): "
                                       "confirm it or cancel it in the S3 console (Batch Operations) first, as a second one is "
                                       "charged again; plan without --existing to change only the rule"})
    raise PlanRefused({"existing": f"a one-time copy to {d['destination']} is still running (job {d['job_id']}, {_counts(d)}): "
                                   f"wait for it to end (tw-s3 copy-jobs {d['bucket']} shows it), as a second one is charged "
                                   "again; plan without --existing to change only the rule"})


def listing(control_for: Callable[[], Any] | None, account: str, bucket: str) -> dict[str, Any]:
    """tw-s3 copy-jobs BUCKET: this tool's one-time copies of the bucket, newest first."""
    found = read(control_for, account, bucket)
    return {"bucket": bucket, "jobs": found["jobs"], "unread": found["unread"],
            "notes": [f"Only one-time copies this tool started are shown: the newest {DESCRIBED}, and any older one still running or "
                      "waiting for a yes. S3 keeps a job's record for 90 days."]}


def text(doc: dict[str, Any]) -> str:
    """listing() as tw-s3 copy-jobs prints it."""
    lines = [f"One-time copies of {doc['bucket']}:"]
    if doc["unread"]:
        lines.append(f"  {doc['unread']}.")
    elif not doc["jobs"]:
        lines.append("  None in the last 90 days.")
    for d in doc["jobs"]:
        lines.append(f"  {d['words']}")
        lines.append(f"    job {d['job_id']}, S3 status {d['status']}" + (f", ended {d['ended']}" if d["ended"] else ""))
    lines += doc["notes"]
    return "\n".join(lines) + "\n"
