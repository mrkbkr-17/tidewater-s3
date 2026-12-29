"""The name of an undo file: made here, and told apart here from any other name.

redact.py hides 12 digits in a row, as they may be an AWS account number. An undo file's name ends in 12 signs of its
plan's checksum, which are all digits about once in 280; hidden, the name could not be given to tw-s3 undo. So the name
and the pattern that finds it stand side by side: whoever changes one sees the other.
"""

from __future__ import annotations

import re
import time

from .sealed import ACTIONS

_SAFE = "A-Za-z0-9._-"        # the signs a bucket's name keeps in a file's name
_LONGEST = 80


def _safe(name: str) -> str:
    return re.sub(rf"[^{_SAFE}]+", "-", name)[:_LONGEST] or "plan"


def stem(started: float, bucket: str, action: str, checksum: str) -> str:
    """The name without its ending: when the apply began (UTC, to the millisecond), the bucket, the kind of plan and the
    start of the plan's checksum."""
    stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime(started)) + f"{int(started * 1000) % 1000:03d}Z"
    return f"{stamp}-{_safe(bucket)}-{_safe(action)}-{checksum.split(':')[-1][:12]}"


def file_name(stem: str, n: int = 1) -> str:
    """The whole name; n tells apart two files that would have the same one."""
    return f"{stem}.json" if n == 1 else f"{stem}-{n}.json"


def pattern(hidden: str) -> str:
    """A regular expression for exactly such a name. Its group "checksum" is the only part that is surely no account number:
    the bucket's name before it can hold one. hidden: what stands there when that was hidden already."""
    kinds = "|".join(map(re.escape, ACTIONS))
    return (rf"(?<![\w.-])[0-9]{{8}}T[0-9]{{9}}Z-(?:[{_SAFE}]|{re.escape(hidden)}){{1,{_LONGEST}}}-(?:{kinds})-"
            r"(?P<checksum>[0-9a-f]{12})(?:-[0-9]{1,3}){0,2}\.json(?![\w-])")
