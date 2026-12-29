"""Steps a person does on AWS's own pages, in the one format every tool sends (console contract section 4, "Steps on AWS"): a
detail page with `aws_steps`. The console draws the account on top, the steps with their buttons, and how it goes on.

    GET /v1/pages/zone-id?region=R                       find the zone ID, for the New bucket form's Data center
    GET /v1/pages/buckets/NAME/mfa-delete[?check=1]      turn off MFA delete, for a bucket that has it on

A console that does not know `aws_steps` draws the page's facts, which say the same. Nothing here calls AWS or changes anything:
the caller passes what it already read.
"""

from __future__ import annotations

import shlex
from typing import Any
from urllib.parse import quote

from tidewater_toolkit import pages as P

from . import express
from .new_form import REGION_NAMES, zone_codes
from .partitions import region_partition
from .settings import ANY_REGION, Settings

VERSION = 1
ZONE_KEY, MFA_PART = "zone-id", "mfa-delete"
ZONE_PAGE = f"/v1/pages/{ZONE_KEY}"
ZONE_TITLE, MFA_TITLE = "Find the zone ID in AWS", "Turn off MFA delete"
NOT_YET = "Not there yet. AWS can take a minute."
YOUR_NUMBER = "ACCOUNT_NUMBER"      # in the command, for somebody who is not told the account's number
# The star's whole prompt: fixed text, with nothing of the person's in it. The frame is the first setup's own.
PROMPT = """I'm using Tidewater, a console that I run on my own computer to manage things in my AWS account. You may not know it, so go by what I tell you here.

What I'm doing now: {task}.

My goal: {goal}.

The steps I was given:
{steps}

Please help me like this:
- Help only with this task. Give me one step at a time, in plain words, and wait until I say it's done.
- AWS changes its pages. If my screen looks different, ask me what I see. Don't guess.
- Tell me before any step that costs money, deletes something or changes who can sign in.
- Never ask me for passwords, sign-in codes, access keys or account numbers. If I'm about to share one, tell me to leave it out."""


def prompt(task: str, goal: str, steps: tuple[str, ...]) -> str:
    """The text a person can give an assistant of their own: the task, its goal and the numbered steps."""
    return PROMPT.format(task=task, goal=goal, steps="\n".join(f"{n}. {s}" for n, s in enumerate(steps, 1)))


ZONE_PROMPT = prompt(ZONE_TITLE, "find the ID of the AWS zone my app runs in, so I can type it into Tidewater myself", (
    "Open the EC2 Dashboard in AWS, in the bucket's region.",
    "Find the panel “Service health”. It lists the zones of this region, each with its ID.",
    "Copy the ID of the zone my app runs in. A name like us-east-1a isn't the ID.",
    "Type the ID in Tidewater."))
MFA_PROMPT = prompt(MFA_TITLE, "turn off MFA delete on one S3 bucket. Only the root user can do that, and only with a command", (
    "Sign in to AWS as the root user.",
    "Open CloudShell in AWS.",
    "Paste the command Tidewater gave me (aws s3api put-bucket-versioning), and change the last six digits to my code.",
    "Press Enter. No answer means it worked.",
    "Sign out as the root user."))


def _plain(text: str) -> str:
    return text.replace("`", "").replace("The button", "The address")


def facts(steps: list[dict[str, Any]], account: str, undo: str = "") -> list[dict[str, Any]]:
    """The same steps for a console that draws no `aws_steps`: each address in words, each command as a copy box."""
    out = [P.fact("Use this AWS account", " ".join((account[:4], account[4:8], account[8:])))] if account else []
    for n, step in enumerate(steps, 1):
        button = step.get("button")
        more = " ".join(filter(None, (_plain(step.get("line", "")), button and button["url"])))
        out.append(P.fact(f"Step {n}", step["title"], details=more or None))
        out += [{**P.fact(c.get("label") or "Command", c["text"]), "copy": True} for c in step.get("copy", ())]
    return out + ([P.fact("After that", undo)] if undo else [])


def page(title: str, steps: list[dict[str, Any]], *, line: str, number: str = "", undo: str = "", **more: Any) -> dict[str, Any]:
    """number: the account's, only for a person who may see it (an admin)."""
    given = {"version": VERSION, "account": "managed", "number": number, "line": line, "steps": steps, "undo": undo, **more}
    return {**P.detail(title, facts(steps, number, undo), details=line), "aws_steps": {k: v for k, v in given.items() if v}}


# ------------------------------------------------------------ the zone ID, for a high-speed bucket

def zone_page(s: Settings, region: str = "", number: str = "") -> dict[str, Any] | None:
    """region: the one picked on the form, else the one it starts with; None for one this form does not offer."""
    region = region or s.default_region
    if region not in s.regions and not (ANY_REGION in s.regions and region_partition(region) == "aws") or region == ANY_REGION:
        return None
    zones = express.ZONES.get(region)
    works = f"High-speed buckets work in {zone_codes(zones)}. " if zones else ""
    steps = [
        {"title": "Open the EC2 Dashboard in AWS", "line": f"The button opens the bucket's region, {REGION_NAMES.get(region, region)}.",
         "button": {"label": "Open the EC2 Dashboard in AWS",
                    "url": f"https://{region}.{s.aws_console_domain}/ec2/home?region={region}#Home:"}},
        {"title": "Find the panel “Service health”", "line": "It lists the zones of this region, each with its ID."},
        {"title": "Copy the ID of the zone your app runs in", "line": f"{works}A name like `{region}a` isn't the ID."},
        {"title": "Type the ID in Tidewater"}]
    return page(ZONE_TITLE, steps, number=number, task=ZONE_TITLE, prompt=ZONE_PROMPT,
                line="A high-speed bucket is kept in one data center. AWS calls that a zone. The bucket is fastest in the same zone as "
                     "the app that uses it.")


def zone_help(regions: list[str], any_region: bool) -> dict[str, str]:
    """What the "?" beside Data center carries for a console that opens the page above in place of the card's own words. With
    more than one region on the form, the answer of that field goes along in the query (`open_with`). Others ignore both."""
    if len(regions) == 1 and not any_region:
        return {"open": f"{ZONE_PAGE}?region={regions[0]}"}
    return {"open": ZONE_PAGE, "open_with": "region"}


# ------------------------------------------------------------ MFA delete

def mfa_command(bucket: str, region: str, account: str, versioning: str) -> str:
    """The root user's command. Versioning stays as it is now: a paused bucket is not turned on by the way."""
    device = f"arn:{region_partition(region) or 'aws'}:iam::{account}:mfa/root-account-mfa-device 123456"
    return (f"aws s3api put-bucket-versioning --bucket {shlex.quote(bucket)} --versioning-configuration "
            f"Status={'Suspended' if versioning == 'Suspended' else 'Enabled'},MFADelete=Disabled --mfa '{device}'")


def mfa_address(bucket: str, label: str = "", check: bool = False) -> str:
    """The address of the page with the steps for MFA delete. check: it looks at the bucket again."""
    query = "&".join([*(["check=1"] if check else []), *([f"account={quote(label, safe='')}"] if label else [])])
    return f"/v1/pages/buckets/{quote(bucket, safe='')}/{MFA_PART}" + (f"?{query}" if query else "")


def mfa_page(s: Settings, bucket: str, region: str, found: dict[str, Any], *, number: str = "", label: str = "",
             checked: bool = False) -> dict[str, Any]:
    """number: "" for a person who is not told it; the command then has a word in its place. label: the bucket is in another
    account of the organization. The console names its own account on top, which would be the wrong one, so that page has facts only."""
    device = "The code comes from the root user's MFA device."
    steps = [
        {"title": "Sign in to AWS as the root user", "line": "With the email address and password the account was made with.",
         "button": {"label": "Open the sign-in page in AWS", "url": f"https://{s.aws_console_domain}/", "direct": True}},
        {"title": "Open CloudShell in AWS", "line": "It's a page where you can type commands.",
         "button": {"label": "Open CloudShell in AWS", "url": f"https://{s.aws_console_domain}/cloudshell/home", "direct": True}},
        {"title": "Paste this command, and change the last six digits to your code",
         "line": device if number else f"{device} Put the number of your AWS account in place of `{YOUR_NUMBER}`.",
         "copy": [{"text": mfa_command(bucket, region, number or YOUR_NUMBER, str(found.get("versioning") or ""))}]},
        {"title": "Press Enter", "line": "No answer means it worked."},
        {"title": "Sign out as the root user, and come back here",
         "check": {"label": "Check it now", "open": mfa_address(bucket, label, check=True), **({"said": NOT_YET} if checked else {})}}]
    doc = page(MFA_TITLE, steps, number=number, task=MFA_TITLE, prompt=MFA_PROMPT,
               line="With MFA delete on, AWS asks for a one-time code before old versions are deleted for good. Only the root user can "
                    "turn it off, and only with a command.",
               account_line="Sign in as the root user. AWS shows the number at the top right.",
               undo="Old versions stay. From now on they can be deleted without a code.")
    if label:
        del doc["aws_steps"]
        doc["facts"].insert(0, P.fact("Account", label))
    return doc


__all__ = ["MFA_PART", "MFA_TITLE", "ZONE_KEY", "ZONE_PAGE", "facts", "mfa_address", "mfa_command", "mfa_page", "zone_help", "zone_page"]
