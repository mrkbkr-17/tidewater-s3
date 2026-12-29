"""The card that turns request numbers on for a bucket: one field to search or open, one button that opens the plan.
All of the card's words are here, together, so that they are easy to change. Nothing here reads AWS or changes anything."""

from __future__ import annotations

from typing import Any

from tidewater_toolkit import pages as P

FORM = "/v1/forms/s3_bucket_metrics"
TITLE = "Turn on request numbers"
WHAT = "See how many requests a bucket gets and how many fail."
COST = "AWS charges about {price} a month for each bucket while this is on."      # the price comes from the settings
SAFE = "You see the plan and confirm before anything changes."
FIELD = "Bucket"
PLACEHOLDER = "Search buckets"
BUTTON = "Turn on"
ON = "already on"                                                                 # after the name, in the list
NOT_EXPRESS = "S3 Express One Zone buckets are not in the list: AWS has no request numbers for them."
NOT_OFFERED = "Offering them is turned off in Settings > S3."


def open_action() -> dict[str, Any]:
    """What the buttons that lead here do: they open the card, never a plan."""
    return P.action("metrics-on", TITLE, form=FORM)


def form(buckets: list[str], on: set[str], price: str, *, express: bool, plan: dict[str, Any]) -> dict[str, Any]:
    """buckets: those request numbers can be on for. The ones to pick come first, then those already on, marked and
    grey (`disabled`); a console that cannot grey them out lets them be picked, and the plan refuses them."""
    off = [b for b in buckets if b not in on]
    choices = [*({"value": b, "label": b} for b in off),
               *({"value": b, "label": f"{b} · {ON}", "disabled": True} for b in buckets if b in on)]
    help = NOT_EXPRESS if express else None
    if choices:
        field = P.field("bucket", FIELD, "choice", choices=choices, required=True, help=help,
                        default=off[0] if len(off) == 1 else None)
        field["search"], field["width"] = True, "full"
        field["placeholder"] = PLACEHOLDER
    else:       # nothing checked yet: a name can still be typed, and the plan checks it
        field = P.field("bucket", FIELD, required=True, help=help)
    return P.form(TITLE, [field], submit_label=BUTTON, plan=plan, line=" ".join((WHAT, COST.format(price=price), SAFE)))
