"""New access point in the console: the form's fields and the page that checks it before it is made.

Words and hints only, in the calm look of New bucket (new_form.py, new_words.py): what the form sends, the plan and the calls to
AWS are access_points.py's, and an older console draws the same fields and the plan's steps and notes.
"""

from __future__ import annotations

from typing import Any

from tidewater_toolkit import pages as P

from . import access_points as AP
from .plan import Plan

TITLE = "New access point"
ANY_NETWORK = "any"
WORKS_ANYWHERE = "Works from any network"
ROW = {"key": "advanced", "label": "Advanced settings", "untouched": WORKS_ANYWHERE}
FROM_BUCKET = " The project and environment come from the bucket."
MODES = ({"value": "read", "label": "Read only"}, {"value": "read-write", "label": "Read and write"})
VPC_HELP_ANY = "Pick a private AWS network (VPC) if only that one should reach it. This can't be changed later."
VPC_HELP_ONE = "Only requests from this private AWS network work. This can't be changed later."
# The typed box, when the networks can't be listed.
VPC_HELP_TYPED = "Leave empty unless only one private AWS network should reach it. This can't be changed later."
VPC_EXAMPLE = "vpc-0a1b2c3d4e5f60718"


def line(bucket: str) -> str:
    """The sentence at the top of the New access point form: what a point is for."""
    return (f"An access point is a second address for the bucket {bucket}, with its own rules. Use one to give an app or team "
            "access to just one folder.")


def name_help(template: str, by_project: bool) -> dict[str, str]:
    """The line under the short name with the full name in it. `help_typed` follows what is typed ({answer}); a console that does
    not know it shows `help`, with dots there."""
    said = f"Its full name will be {template}.{FROM_BUCKET if by_project else ''}"
    return {"help": said.replace("{answer}", "..."), "help_typed": said}


def fields(shape: tuple[str, bool] | None, vpcs: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """shape: access_points.name_template, None when the bucket's tags could not be read. vpcs: the region's, as AWS lists them."""
    return [
        P.field("point", "Who or what is it for?", required=True, pattern=AP.SHORT_PATTERN)
        | {"placeholder": "like loader", "missing": AP.SHORT_MISSING, "wrong": AP.SHORT_WRONG,
           **(name_help(*shape) if shape else {})},
        P.field("folder", "Folder", help="Leave it empty for the whole bucket.", pattern="^[^*?]*$")
        | {"placeholder": "like exports/daily", "wrong": AP.FOLDER_WRONG},
        P.field("mode", "What it allows", "choice", required=True, default="read", choices=[dict(m) for m in MODES],
                help="No one gets access yet. You choose who after it is made."),
        network(vpcs) | {"group": "Advanced settings", "more": True},
    ]


def vpc_name(vpc: dict[str, Any]) -> str:
    """The VPC's Name tag, or nothing."""
    return next((t.get("Value", "") for t in vpc.get("Tags") or [] if t.get("Key") == "Name"), "")


def vpc_label(vpc: dict[str, Any]) -> str:
    """A VPC as the form offers it: its name with the ID, or the ID alone."""
    name = vpc_name(vpc)
    return f"{name} ({vpc['VpcId']})" if name else str(vpc["VpcId"])


def network(vpcs: list[dict[str, Any]] | None) -> dict[str, Any]:
    """A pull-down with Any network first and Other… for an id, or a box for the id when the list could not be read."""
    listed = [v for v in vpcs or () if AP.VPC_RE.fullmatch(str(v.get("VpcId", "")))]
    if not listed:
        return P.field("vpc", "Network", help=VPC_HELP_TYPED) | {
            "placeholder": VPC_EXAMPLE, "row": {**ROW, "says": {"values": {}, "other": "Only from {answer}"}}}
    says = {ANY_NETWORK: WORKS_ANYWHERE, **{v["VpcId"]: f"Only from {vpc_name(v) or v['VpcId']}" for v in listed}}
    return P.field("vpc", "Network", "choice", default=ANY_NETWORK, allow_other=True, help=VPC_HELP_ONE, choices=[
        {"value": ANY_NETWORK, "label": "Any network"}, *({"value": v["VpcId"], "label": vpc_label(v)} for v in listed)]) | {
            "vary": {"field": "vpc", "values": {ANY_NETWORK: {"label": "Network", "placeholder": "", "default": ANY_NETWORK,
                                                               "required": False, "help": VPC_HELP_ANY}}},
            "row": {**ROW, "says": {"values": says, "other": "Only from {answer}"}}}


# ------------------------------------------------------------ the page that checks it

CHECK_TITLE = "Check the new access point"
LEAD = "Nothing has been made yet. Check this, then create the access point."
COST = "An access point costs nothing. Requests through it cost the same as requests to the bucket."
NOBODY_YET = "No one can use it until you give access on its page. Your AWS account's administrators already can."
NEVER_OPEN = "It is never open to the internet."
FIXED = "Its name, folder, network and what it allows can't be changed later. To change them, make a new access point."
# Notes this page says in its own lines: they go under Technical details. Every other note stays in view.
SAID = ("Access point ", "Block Public Access is on for the point", "Only requests from ", "The bucket's policy gains one statement",
        "This is for the bucket ")


def plan_page(plan: Plan, notes: list[str], vpc: str = "") -> tuple[dict[str, Any], list[str]]:
    """What the plan page of a new access point shows beside the steps, and the notes left to the technical details. vpc: the
    network as the form names it. A point an earlier apply left half made has no such page: ({}, [])."""
    if plan.request.get("do") != "add" or not any(c.operation == "CreateAccessPoint" for c in plan.calls):
        return {}, []
    req = plan.request
    folder, network_ = req.get("folder") or "", vpc or req.get("vpc") or ""
    how = "only to read them" if req["mode"] == "read" else "to read and write them"
    own_key = any(AP.NOBODY in n for n in plan.notes)
    good = [f"{AP.NOBODY} {AP.OWN_KEY_POINT}" if own_key else NOBODY_YET,
            f"It only reaches files in {folder}, {'and ' if req['mode'] == 'read' else ''}{how}." if folder else
            f"It reaches every file in the bucket, {how}.",
            *([f"It only works from the network {network_}. The AWS console and people at home can't use it."] if network_ else []),
            NEVER_OPEN, FIXED, *(n for n in notes if not n.startswith(SAID))]
    chosen = [("Bucket", plan.bucket), ("Folder", folder or "The whole bucket"),
              ("What it allows", next(m["label"] for m in MODES if m["value"] == req["mode"])), ("Network", network_ or "Any network")]
    return {"title": CHECK_TITLE, "lead": LEAD, "cost": COST, "good_title": "Good to know before you create it", "good_to_know": good,
            "chosen": [{"label": "Access point name", "value": req["point"], "name": True},
                       *({"label": k, "value": v} for k, v in chosen)]}, [n for n in notes if n.startswith(SAID)]


__all__ = ["fields", "line", "name_help", "network", "plan_page", "vpc_label"]
