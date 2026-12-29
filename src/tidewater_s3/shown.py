"""Names in words: tags, prefixes and rule names as they are, whatever they hold.

S3 takes nearly any character in a prefix or a rule's name. One that breaks a line, sends a terminal a code or turns text
around is shown as its escape, so a name can never pass for other words of a plan or a page. Letters of every script, emoji
(joined ones too) and wide spaces stay as they are. Only words go through here: what is sent to AWS or kept in a plan never does.
"""

from __future__ import annotations

import json
import re
import unicodedata
from typing import Any

# Invisible characters that belong to how a word or an emoji is written: the two joiners and the tags of some flags.
JOINERS = frozenset(map(chr, (0x200C, 0x200D, *range(0xE0020, 0xE0080))))
HIDDEN = ("Cc", "Cf", "Cs", "Zl", "Zp")


def visible(text: Any) -> str:
    """The text with every character nobody could see, or that changes how the rest reads, as its escape."""
    return "".join(c if c in JOINERS or unicodedata.category(c) not in HIDDEN else
                   ascii(c)[1:-1] if c < " " else json.dumps(c)[1:-1] for c in str(text))


def prefix(text: Any) -> str:
    """The start of a name: visible, and in quotes when a space at an end would be lost in the sentence."""
    text = str(text)
    return f'"{visible(text)}"' if text != text.strip() else visible(text)


def json_text(value: Any) -> str:
    """JSON for people to read: every script as it is, hidden characters as JSON escapes (it still reads back the same)."""
    return visible(json.dumps(value, ensure_ascii=False))


def composed(text: str) -> str:
    """An accented letter sent as a letter and a separate accent (as macOS writes file names) as the one letter it is: S3
    takes no separate accents in tags. Text without any is not touched."""
    return unicodedata.normalize("NFC", text) if any(unicodedata.category(c)[0] == "M" for c in text) else text


def plain_spaces(text: str) -> str:
    """Wide, narrow and no-break spaces (pasted from a page, or typed on a Japanese keyboard) as plain ones."""
    return "".join(" " if unicodedata.category(c) == "Zs" else c for c in text)


def length(text: str) -> int:
    """Characters as S3 counts them in a tag: in UTF-16, where rare letters (some Chinese names) count as two."""
    return len(text) + sum(c > chr(0xFFFF) for c in text)


def not_taken(text: str, allowed: str) -> str:
    """", not X" for the first character outside allowed (a regular expression for one character), by name when it cannot be
    seen or told apart from one that is; "" when every one is allowed."""
    bad = next((c for c in text if not re.fullmatch(allowed, c)), None)
    if bad is None:
        return ""
    if bad == " ":
        return ", not a space"
    if unicodedata.category(bad)[0] in "CZM":
        return f", not U+{ord(bad):04X}" + (f" ({name.lower()})" if (name := unicodedata.name(bad, "")) else "")
    return f", not {bad}"


def folder_not_taken(folder: str) -> str:
    """What to add to a refused folder: the letter or space this tool does not take in one, though S3 does. "" for a
    folder refused for another reason (a wildcard, a .. or a slash too many)."""
    found = not_taken(folder, r"[A-Za-z0-9_.=/*?-]")
    return f"; a folder here may use a-z, A-Z, 0-9 and _ . = -{found}" if found else ""


__all__ = ["composed", "folder_not_taken", "json_text", "length", "not_taken", "plain_spaces", "prefix", "visible"]
