"""What an apply answered, in the words of the console's pages.

apply.py's own sentences speak to the command line (plan again, adopt, resume). A page has a form and a button instead, so the answers
named here are said another way there. What nothing here names keeps apply.py's sentence. The undo note always holds apply.py's.
"""

from __future__ import annotations

from typing import Any

from tidewater_toolkit.apply import NO_REPLY

from .retries import perhaps_made
from .trouble import ALIASES

# ApplyResult.kind: which answer it is, for the answers that no failed call tells.
NO_BEFORE, NOT_MANAGED, NAME_THERE, DELETED, STILL_THERE = "no-before", "not-managed", "name-there", "deleted", "still-there"

TAGS_CHANGED = "Something else just changed this bucket's tags, so Tidewater left them alone."
LOST = "Tidewater lost the connection to AWS. The change may have been made."
WORDS = {
    NO_BEFORE: "Tidewater can't tell how this bucket was before, so nothing was changed. Check the changes again, then confirm.",
    NOT_MANAGED: "Tidewater doesn't manage this bucket, so nothing was changed. Choose it in Settings > Amazon S3 first.",
    # No page has a button to go on with a bucket it began: the same plan sent again goes on by itself (web.py, _make).
    NAME_THERE: "A bucket with this name already exists. Choose another name.",
    DELETED: "The bucket is deleted.",
    STILL_THERE: "AWS accepted the delete, but still shows the bucket. Look again in a few minutes.",
}
# How apply.py and web.py begin what they add when a note on this machine could not be kept: a page says that too.
NOT_KEPT = (" The undo note could not", " The pages could not note this")


def tags_changed(calls: list[dict[str, Any]]) -> bool:
    """Whether the apply stopped as somebody changed the bucket's tags meanwhile (systemtags.py): they were not written."""
    return bool(calls) and calls[-1].get("error") == "TagsChanged"


def lost(calls: list[dict[str, Any]]) -> bool:
    """Whether the apply stopped at a call that no answer came back for, so it may have been made. An error inside AWS is an
    answer, and a call that surely never left is not in doubt: neither is this."""
    code = calls[-1].get("error") if calls else None
    return bool(code) and (code in NO_REPLY or ALIASES.get(code) in NO_REPLY) and perhaps_made(calls[-1])


def with_not_kept(words: str, message: str) -> str:
    """words, in place of an apply's message; what the message says of a note that could not be kept stays."""
    starts = [at for at in map(message.find, NOT_KEPT) if at >= 0]
    return words + (message[min(starts):] if starts else "")


def answer(result: Any) -> str:
    """What a page says of this apply (apply.ApplyResult), or "" when it has no words of its own for it."""
    if tags_changed(result.calls):
        words = f"{TAGS_CHANGED} Check the changes again, then confirm."
    elif lost(result.calls):
        words = f"{LOST} Look at the bucket before you try again."
    else:
        words = WORDS.get(result.kind, "")
    return with_not_kept(words, result.message) if words else ""
