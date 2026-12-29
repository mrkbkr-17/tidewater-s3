"""A new bucket's preview in a few plain lines, the one that decides something first: when its files are deleted. The full list of steps, notes
and calls stays under --details and in --json. The terminal and the setup pages show the same lines.
"""

from __future__ import annotations

from typing import Any

from .plan import Plan
from .protection import LOCK_MEANS
from .recipe import day_words, folder_note

# The calls these lines speak for. A plan with any other call is shown step by step instead, so nothing is left out.
KNOWN = {"CreateBucket", "PutPublicAccessBlock", "PutBucketOwnershipControls", "PutBucketEncryption",
         "PutBucketVersioning", "PutBucketLifecycleConfiguration", "PutBucketPolicy", "PutBucketTagging",
         "PutBucketLogging"}
# Notes these lines already say, or that change nothing for the person deciding. Any other note is shown.
SAID = ("The name ends in a random code", "The account ID is filled in", "Folders are prefixes",
        "Only this account can create this name", "Access logging is left out", "Your own name")
# Said by "move to cheaper storage by themselves", for the usual storage choice only.
SMART_SAID = ("Storage: ", "Objects under 128 KB", "Intelligent-Tiering", "Earlier versions stay in the class")
SMART = ["INTELLIGENT_TIERING:0"]


# The console's plan page of a new bucket (plan_page): its fixed sentences.
TITLE = "Check the new bucket"
LEAD = "Nothing has been made yet. Check this, then create the bucket."
COST = "An empty bucket costs nothing. You pay for what you store in it."
GOOD_TITLE = "Good to know before you create it"
FAST = ("Files are kept in one data center only. If that data center is lost, the files are lost too.",
        "A deleted or replaced file can't be brought back: this kind of bucket keeps no earlier versions.",
        "S3 keeps no access logs for this kind of bucket.")
NO_LOG = "No record of who used it is kept: no log bucket is set up in this region."
RESTORED = ("GLACIER", "DEEP_ARCHIVE")
RESTORE = "Reading archived files back costs a fee and can take hours."
COMPLIANCE = {"title": "Compliance mode can't be undone.",
              "line": "No one can delete a locked file before its lock runs out, not even the root user. You keep paying for it until "
                      "then."}
LOCK_COST = "You pay for a locked file until its lock runs out. The bucket can’t be deleted before then."
# Notes this page says in its own lines, whatever the storage choice: the tags stand under Everything you chose. Every other note,
# also one nobody has thought of, stays in view.
PAGE_SAID = (*SAID, "Your own tags: ", "One zone only. ", "COMPLIANCE MODE CANNOT BE UNDONE", "Governance mode: ",
             "Object lock stays on this bucket", "Object lock keeps each version", "Earlier versions are kept ")
NOTES_HEAD = "Other notes:"


def _rules(plan: Plan) -> list[dict[str, Any]]:
    return next(c.parameters["LifecycleConfiguration"]["Rules"] for c in plan.calls
                if c.operation == "PutBucketLifecycleConfiguration")


def _age(days: int) -> str:
    years = {365: "1 year", 730: "2 years", 1095: "3 years", 1825: "5 years", 2555: "7 years", 3650: "10 years"}
    return years.get(days, day_words(days))


def _days(rules: list[dict[str, Any]]) -> tuple[dict[str, int], int | None]:
    """({folder: days a file is kept}, days an old copy is kept or None), as the rules S3 gets have them; "" is the whole bucket."""
    expiry = {r["Filter"].get("Prefix", ""): r["Expiration"]["Days"] for r in rules if "Days" in r.get("Expiration", {})}
    old = next((r["NoncurrentVersionExpiration"]["NoncurrentDays"] for r in rules if "NoncurrentVersionExpiration" in r), None)
    return expiry, old


def new_lines(plan: Plan) -> list[str] | None:
    """The plan of a new bucket in plain lines, or None when it holds more than these lines can say (object lock, an
    express bucket): the step-by-step text is then the one to show."""
    if plan.action != "create" or {c.operation for c in plan.calls} - KNOWN or \
            not {"PutBucketLifecycleConfiguration", "PutBucketVersioning"} <= {c.operation for c in plan.calls}:
        return None
    rules = _rules(plan)
    expiry, old = _days(rules)
    if old is None:
        return None
    out = [f"New bucket: {plan.bucket} (region {plan.region})", "",
           f"  Files are deleted {_age(expiry.pop(''))} after you add them. S3 does this by itself." if "" in expiry else
           "  Files are kept until you delete them."]
    out += [f"  In the folder {folder} they are deleted after {_age(days)}." for folder, days in sorted(expiry.items())]
    out += [f"  If you replace or delete a file, the old copy is kept for {day_words(old)}, so you can get it back.",
            "  Private: it can't be made public, and only encrypted connections are accepted."]
    kms = plan.expected["encryption"]["algorithm"] != "AES256"
    out.append("  Files are encrypted " + ("with your account's own key." if kms else "by S3."))
    moves = [f"{m['StorageClass']}:{m['Days']}" for r in rules for m in r.get("Transitions", [])]
    if moves == SMART:
        out.append("  Files no one opens move to cheaper storage by themselves.")
    log = plan.expected.get("logging")
    out.append(f"  S3 notes who used it, in the bucket {log['bucket']}." if log else
               "  No record of who used it is kept: no log bucket is set up in this region.")
    out.append("  An empty bucket costs nothing. You pay for what you store in it.")
    # A storage choice of the person's own keeps every note about it: its fees and least days are theirs to weigh.
    folders = {folder_note(folder, days) for folder, days in expiry.items()}     # said above, a line for each folder
    notes = [n for n in plan.notes if not n.startswith(SAID) and n not in folders]
    if moves == SMART:
        notes = [n for n in notes if not n.startswith(SMART_SAID)]
    return out + (["", *(f"Note: {n}" for n in notes)] if notes else [])


def _call(plan: Plan, operation: str) -> dict[str, Any]:
    return next((c.parameters for c in plan.calls if c.operation == operation), {})


def _moves(rules: list[dict[str, Any]]) -> list[tuple[str, list[tuple[str, int]]]]:
    """(folder, steps) of each rule that moves files, "" for the whole bucket."""
    return [(r["Filter"].get("Prefix", ""), [(m["StorageClass"], m["Days"]) for m in r["Transitions"]])
            for r in rules if r.get("Transitions")]


def _tiering(moves: list[tuple[str, list[tuple[str, int]]]]) -> str:
    from .storage_card import short_label
    return "; ".join(f"{folder + ': ' if folder else ''}{short_label(steps)}" for folder, steps in moves) or "Standard only"


def _chosen(plan: Plan, rules: list[dict[str, Any]], lock: dict[str, Any], settings: Any, owners: dict[str, str]) -> list[dict[str, Any]]:
    """Everything you chose, from the plan's own request and calls. owners: the name shown for an owner tag."""
    from . import tags as TAGS
    asked, fast = plan.request, plan.request.get("kind") == "express"
    mine = asked.get("short_name") or asked.get("owner")
    rule = _call(plan, "PutBucketEncryption")["ServerSideEncryptionConfiguration"]["Rules"][0]
    set_ = (_call(plan, "CreateBucket").get("CreateBucketConfiguration", {}).get("Tags", []) if fast else
            _call(plan, "PutBucketTagging").get("Tagging", {}).get("TagSet", []))
    tool = TAGS.tool_keys(settings)
    own = [f"{t['Key']}={t['Value']}" if t["Value"] else t["Key"] for t in set_ if t["Key"] not in tool and not TAGS.hidden_tag(t["Key"])]
    rows = [("Project", asked.get("project") or f"Personal: just for you ({mine})"),
            ("Purpose", asked.get("purpose")), ("Environment", asked.get("environment")), ("Owner", owners.get(asked.get("owner"), asked.get("owner"))),
            ("Region", plan.region),
            ("Encryption", "Standard encryption" if rule["ApplyServerSideEncryptionByDefault"]["SSEAlgorithm"] == "AES256" else
             "Your own encryption key"),
            ("Storage tiering", _tiering(_moves(rules))), ("Tags", ", ".join(own)),
            ("Object lock", f"{lock['Mode'].capitalize()} mode" if lock else "Off"),
            ("Bucket kind", "High-speed bucket" if fast else "Standard bucket"), ("Data center", asked.get("zone")),
            ("Description", asked.get("description")), ("Folders", ", ".join(asked.get("folders") or ()))]
    return [{"label": "Bucket name", "value": plan.bucket, "name": True}, *({"label": k, "value": v} for k, v in rows if v)]


def plan_page(plan: Plan, notes: list[str], settings: Any, owners: dict[str, str]) -> tuple[dict[str, Any], list[str]]:
    """What the console's plan page of a new bucket shows beside the steps, and the notes it leaves to the technical details.

    Read from the plan's calls, never from the form, so the days are the ones S3 gets. notes: the plan's notes as the page has them.
    A plan without the calls these lines read (one cut short, finished by hand) has no such page: ({}, []).
    """
    if not {"PutBucketLifecycleConfiguration", "PutBucketEncryption"} <= {c.operation for c in plan.calls}:
        return {}, []
    rules = _rules(plan)
    fast = plan.request.get("kind") == "express"
    lock = _call(plan, "PutObjectLockConfiguration").get("ObjectLockConfiguration", {}).get("Rule", {}).get("DefaultRetention", {})
    expiry, old = _days(rules)
    good = []
    if lock:
        good.append(f"Object lock can never be turned off again. Each file version is locked for {day_words(lock['Days'])}.")
        good += [LOCK_MEANS["governance"]] if lock["Mode"] == "GOVERNANCE" else []
        good.append(LOCK_COST)
    good.append(f"Files are deleted {day_words(expiry.pop(''))} after you add them. S3 does this by itself." if "" in expiry else
                "Files are kept until you delete them.")
    good += [folder_note(folder, days) for folder, days in sorted(expiry.items())]
    if fast:
        good += FAST
    else:
        good += [] if old is None else [
            f"If you replace or delete a file, the old copy is kept for {day_words(max(old, lock.get('Days', 0)))}, so you can "
            "get it back."]
        good += [] if _call(plan, "PutBucketLogging") else [NO_LOG]
    moves = _moves(rules)
    if any(tier in RESTORED for _, steps in moves for tier, _ in steps):
        good.append(RESTORE)
    said = (*PAGE_SAID, *SMART_SAID) if [f"{t}:{d}" for _, steps in moves for t, d in steps] == SMART else PAGE_SAID
    good += [n for n in notes if not n.startswith(said) and n not in good]        # a folder's days are said above
    return {"title": TITLE, "lead": LEAD, "cost": COST, "good_title": GOOD_TITLE, "good_to_know": good,
            "chosen": _chosen(plan, rules, lock, settings, owners),
            **({"confirm_warning": dict(COMPLIANCE)} if lock.get("Mode") == "COMPLIANCE" else {})}, [n for n in notes if n.startswith(said)]
