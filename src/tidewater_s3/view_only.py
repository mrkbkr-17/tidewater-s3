"""The level View (connect/level.py) in the service: S3 connected with a role that only reads.

Everything is here, and web.S3Service asks it for every request (refuse, then clean on the answer), so a page or a route added later
is covered without a word of its own:

- refuse(): only what is named here goes through; every other request that is not a GET, and every form, is refused with one
  sentence. What goes through changes this computer only: the settings, S3's setup, and hiding a question.
- clean(): a page's answer without its buttons and forms that change something. A button is known by what it carries: a plan or
  the address of a form.

Not here: the files in End user services, which go with the person's own AWS sign-in and never with S3's role. AWS refuses the role
itself any change, whatever is asked of it (the command line too).
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import unquote

from tidewater_toolkit import pages as P
from tidewater_toolkit.serve import HttpError

from . import choose as CHOOSE
from .connect import leave as LEAVE
from .connect.level import LOOK
from .state import UNTIL_NEXT_CHECK, iso

WORDS = "Tidewater may only view your buckets. To change that, choose “Change what it may do” in Settings > Amazon S3."
OTHERS = "Your other buckets"
NO_BUCKETS = "No buckets yet."
NUMBERS_HOURS = 24      # CloudWatch bills each number, so View reads a bucket's once a day, whatever the setting says
EMPTY = {"Tidewater doesn't manage any buckets yet. Make one with New bucket.": NO_BUCKETS,
         "No buckets yet. Make one with New bucket. It gets this rule from the start.": NO_BUCKETS,
         "No table buckets yet. Make one for Apache Iceberg tables.": "No table buckets yet."}      # today's words -> View's
NOTHING_CHANGES = "Nothing in AWS changes from here."
FORMS = "/v1/forms/"
GOES_ON = ("/v1/settings", "/v1/setup/page", "/v1/setup/connect")
ANSWER = re.compile(r"/v1/needs/([^/]+)/answer")
HERE_ONLY = frozenset({"again", "dealt"})       # answers that change nothing in AWS: check the sign-in, it is dealt with
HIDE = {"wait": P.choice("wait", "Hide until the next check", "The next check looks at it again."),
        "later": P.choice("later", "Not now", "Hides this for a day.")}
TASKS = frozenset({"who-can-open"})             # what the console's search still offers
_GONE: Any = object()


class ViewOnly(HttpError):
    """The refusal of anything that would change something while S3 is connected at the level View."""
    def __init__(self) -> None:
        super().__init__(403, WORDS)

    def doc(self) -> dict[str, Any]:
        """The refusal as JSON, with its sentence under error too, where S3's setup pages look for it."""
        return {**super().doc(), "error": WORDS}


def at_view(settings: Any) -> bool:
    """Whether this computer is connected at View: every bucket is then read, not only those with Tidewater's tag."""
    found = LEAVE.connected(settings)
    return found is not None and found.level == LOOK


def on(tool: Any) -> bool:
    """Whether S3 is connected at the level View. Read from this computer, never from AWS."""
    steps = getattr(tool, "setup", None)
    settings = getattr(steps, "s", None)
    return settings is not None and at_view(settings)       # None: sample mode, or no console setup, so no level was picked


def refuse(tool: Any, method: str, path: str, body: Any, person: Any) -> dict[str, Any] | None:
    """ViewOnly for a request that would change something. An answer: a question was hidden here. None: it goes on. The caller has checked
    who is asking. body: gives what was sent."""
    if not on(tool):
        return None
    if method in ("GET", "HEAD"):
        if path.startswith(FORMS):
            raise ViewOnly()
        return None
    if any(path == p or path.startswith(p + "/") for p in GOES_ON):
        return None
    if method == "POST" and (asked := ANSWER.fullmatch(path)):
        need, sent = unquote(asked[1]), body()
        pick = sent.get("choice")
        if need.startswith("setting:") or "snooze_until" in sent or pick in HERE_ONLY:
            return None
        if pick in HIDE:
            if not any(n["id"] == need for n in tool.needs(person, "")):
                return None         # gone: the tool says so
            until = UNTIL_NEXT_CHECK if pick == "wait" else iso(tool.clock() + 86400)
            tool.state.snooze(need, until)
            return {"status": "snoozed", "until": until}
    raise ViewOnly()


# ------------------------------------------------------------ the answers

def clean(tool: Any, path: str, doc: Any) -> Any:
    """The answer to a GET as View shows it."""
    if not isinstance(doc, dict) or not on(tool):
        return doc
    if path == "/v1/plugin.json":
        doc = {**doc, "tasks": [t for t in doc.get("tasks") or [] if t.get("key") in TASKS]}
    elif path == "/v1/needs":
        return {**doc, "items": [_need(n) for n in doc.get("items") or []]}
    elif not path.startswith("/v1/pages/"):
        return doc
    doc = _without(doc)
    if path == CHOOSE.PAGE:
        doc["title"] = OTHERS
        doc.pop("line", None)
    if (empty := EMPTY.get(str(doc.get("empty")))) is not None:
        doc["empty"] = empty
    return doc


def _changes(v: dict[str, Any]) -> bool:
    return isinstance(v.get("plan"), dict) or str(v.get("form") or "").startswith(FORMS)


def _without(v: Any) -> Any:
    if isinstance(v, list):
        return [x for x in map(_without, v) if x is not _GONE]
    if not isinstance(v, dict):
        return v
    if _changes(v):
        return _GONE
    out = {k: x for k, x in ((k, _without(x)) for k, x in v.items()) if x is not _GONE}
    for k in ("add", "remove"):         # the Who has access card says null for "may not change access"
        if k in v and k not in out:
            out[k] = None
    if "action" in v and "action" not in out:
        if set(out) <= {"label", "value"}:      # it was only a button, or one level of a list to pick from
            return _GONE
        if isinstance(out.get("details"), str):
            out["details"] = out["details"].replace(" Tap to see the repair plan.", "")
    if isinstance(v.get("levels"), list) and out["levels"] != v["levels"] and not any("action" in x for x in out["levels"] if isinstance(x, dict)):
        has = out.pop("levels")         # nothing left to pick: the level in words, as the card's contract says
        out["level"] = next((x["label"] for x in has if x.get("value") == out.get("level")), out.get("level"))
    if out.get("open") == CHOOSE.PAGE and out.get("label") == CHOOSE.CHOOSE:
        out["label"] = OTHERS
        out.pop("settings", None)       # at View, Settings has nothing to choose
    return out


def _need(item: dict[str, Any]) -> dict[str, Any]:
    """A question with only the answers that change nothing in AWS; one about S3's own settings stays as it is."""
    if str(item.get("id")).startswith("setting:"):
        return item
    choices = item.get("choices") or []
    left = [c for c in choices if c.get("key") in HERE_ONLY or c.get("key") in HIDE]
    if len(left) == len(choices) and not item.get("action"):
        return item
    if len(left) < 2:
        left = list(HIDE.values())
    left = [{**c, "suggested": n == 0} for n, c in enumerate(left)]
    return {**{k: x for k, x in item.items() if k != "action"}, "choices": left, "undo": NOTHING_CHANGES, "button": "See what is wrong"}
