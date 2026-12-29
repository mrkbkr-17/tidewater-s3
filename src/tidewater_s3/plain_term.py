"""tw-s3 in a plain terminal: a locale that is not UTF-8 (LANG=C, Latin-1), output sent to a file or a pipe, a reader
that goes away, a full disk.

Two things, both only for the command's own standard output and error (a stream a caller passes to cli.main is left
as it is):

- A character the terminal's encoding cannot show is written as a plain one that reads the same ("·" as "-", "…" as
  "...", "é" as "e"), or "?" when there is none. Python would stop the command with an internal error
  (UnicodeEncodeError) at such a character, in the tool's own words or in a name from AWS. --json is plain ASCII and is
  not touched.
- Output that cannot be written never stops the command. A reader that went away (tw-s3 files NAME | head -1) is
  not an error: nothing more is written, nothing is said, the work goes on to its end and the exit code is the
  work's own. Any other reason (a full disk, say) is said in one line on standard error, and a command that would
  have ended 0 ends 1. Left to Python, a closed pipe would look like AWS being out of reach, and an apply could stop
  between two steps.

The tool prints no colours or cursor codes, so NO_COLOR and TERM have nothing to turn off.
"""

from __future__ import annotations

import errno
import os
from typing import Any

UNKNOWN = "?"

# What NFKD does not take apart. Everything else goes by its Unicode decomposition (é: e, ²: 2, …: ..., a wide ５: 5).
PLAIN = {
    "·": "-", "•": "*", "−": "-", "‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-", "×": "x", "÷": "/",
    "‘": "'", "’": "'", "‚": "'", "“": '"', "”": '"', "„": '"', "«": '"', "»": '"',
    "→": "->", "←": "<-", "↔": "<->", "≤": "<=", "≥": ">=", "≠": "!=", "≈": "~", "✓": "ok", "✗": "x",
    "ß": "ss", "æ": "ae", "Æ": "AE", "ø": "o", "Ø": "O", "ł": "l", "Ł": "L", "đ": "d", "Đ": "D",
}


def _fits(text: str, encoding: str) -> bool:
    try:
        text.encode(encoding)
    except (UnicodeError, LookupError):
        return False
    return True


def stand_in(char: str, encoding: str = "ascii") -> str:
    """One character as the encoding can write it: itself, a plain character that reads the same, or "?"."""
    if _fits(char, encoding):
        return char
    import unicodedata          # only when a line has such a character: not part of every start
    for candidate in (PLAIN.get(char, ""),
                      "".join(PLAIN.get(c, c) for c in unicodedata.normalize("NFKD", char) if not unicodedata.combining(c))):
        if candidate and _fits(candidate, encoding):
            return candidate
    return UNKNOWN


def shown(text: str, encoding: str | None) -> str:
    """The text as the encoding can write it: unchanged when it can write all of it."""
    if not encoding or text.isascii() or _fits(text, encoding):
        return text
    return "".join(stand_in(c, encoding) for c in text)


def gone(error: BaseException | None) -> bool:
    """The reader went away (a closed pipe), which is not an error of the command."""
    return isinstance(error, BrokenPipeError) or getattr(error, "errno", None) == errno.EPIPE


class Kept:
    """The command's own standard output or error. A write that fails is remembered in lost and never raised; from
    then on nothing is written. Everything else is the stream's own."""

    def __init__(self, stream: Any) -> None:
        self._stream = stream
        self.lost: BaseException | None = None
        self._encoding: str | None = None
        if stream is None:                 # the shell closed it (>&-): there is nowhere to write
            self.lost = BrokenPipeError(errno.EPIPE, "closed")
            return
        try:
            # For what does not come through write below (argparse's own help and usage lines, which can repeat a
            # word the person typed): "?" in place of stopping.
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError, OSError, LookupError):
            pass                           # not a terminal's text stream (a test's, a wrapper's): as it is
        self._encoding = getattr(stream, "encoding", None)

    def write(self, text: str) -> int:
        """Write what the terminal can show. After a failed write nothing more is sent, and the caller is told all of it was
        taken, so the work goes on."""
        if self.lost is None:
            try:
                self._stream.write(shown(text, self._encoding))
            except (OSError, ValueError) as e:
                self._lose(e)
        return len(text)

    def flush(self) -> None:
        """Send what waits; a failure is kept (lost), never raised."""
        if self.lost is None:
            try:
                self._stream.flush()
            except (OSError, ValueError) as e:
                self._lose(e)

    def _lose(self, error: BaseException) -> None:
        self.lost = error
        # What the stream still holds would be tried again when Python ends ("Exception ignored on flushing", exit
        # 120): it goes nowhere instead (the way Python's own documentation gives for a closed pipe).
        try:
            fd = self._stream.fileno()
            null = os.open(os.devnull, os.O_WRONLY)
            try:
                os.dup2(null, fd)
            finally:
                os.close(null)
            self._stream.flush()
        except (OSError, ValueError, AttributeError):
            pass                           # no file behind it, or it is closed: nothing is left to try again

    def isatty(self) -> bool:
        """Whether a person's terminal is at the other end; False for a closed stream."""
        try:
            return bool(self._stream.isatty())
        except (OSError, ValueError, AttributeError):
            return False                   # closed, or not a real stream: nobody is at a terminal there

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)


def why_lost(error: BaseException) -> str:
    """Why output could not be written, in a few plain words for the line on standard error."""
    code = getattr(error, "errno", None)
    return ("no space is left where it goes" if code in (errno.ENOSPC, errno.EDQUOT, errno.EFBIG) else
            "it is closed" if isinstance(error, ValueError) or code == errno.EBADF else
            (getattr(error, "strerror", "") or type(error).__name__).lower())


def finish(code: int, out: Any, err: Any, failed: int = 1) -> int:
    """At the end of a command: what is still held is written, and output that was lost for another reason than a
    reader going away is said in one line. Returns the exit code."""
    for stream in (out, err):
        if isinstance(stream, Kept):
            stream.flush()
    lost = out.lost if isinstance(out, Kept) else None
    if lost is None or gone(lost):
        return code
    err.write(f"Error (file): Could not write this command's output: {why_lost(lost)}. The command itself ran to its "
              "end; only what it printed is missing.\n")
    if isinstance(err, Kept):
        err.flush()
    return code or failed
