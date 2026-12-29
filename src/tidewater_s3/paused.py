"""Turn off for now: the mark that says S3 does not use AWS until someone chooses Connect again. No AWS call.

One empty-looking file in the state folder. Being there is all it says, so a mark that is damaged or not readable means off
as well, and so does a folder that may not be looked in (fails closed). The computer's key, its certificates and the settings
stay as they are; nothing about them is in the mark. door.py asks is_off() before anything is sent, in every process: the
service, a command, a timer, a check that is under way.
"""
from __future__ import annotations

import contextlib
import os
from pathlib import Path
from typing import Any

MARK = "off-for-now"


# Not the toolkit's setup.record: loading it brings the sign-in and AWS's library, and this is asked at every start.
def marked(folder: Any) -> bool:
    """Whether the mark is in this state folder, or cannot be ruled out."""
    try:
        os.lstat(Path(folder).expanduser() / MARK)
    except (FileNotFoundError, NotADirectoryError):     # no mark, or no such folder: on
        return False
    except OSError:             # it cannot be told: off
        return True
    return True


def is_off(settings: Any) -> bool:
    """Off by this command's own state folder, or by the installed service's: a person's command keeps its notes in a
    folder of its own, and off counts for the whole computer."""
    from . import settings as SETTINGS
    return marked(settings.state_dir) or marked(SETTINGS.SERVICE_STATE)


def _to_disk(path: Path) -> None:
    handle = os.open(path, os.O_RDONLY)
    try:
        os.fsync(handle)
    finally:
        os.close(handle)


def mark(settings: Any) -> None:
    """Turn off. On the disk before this returns, so it holds after a power cut. OSError when it cannot be kept; then there
    is no mark."""
    from . import settings as SETTINGS
    from .keep import write_whole
    path = Path(settings.state_dir).expanduser() / MARK
    SETTINGS.make_state_folder(path.parent)
    write_whole(path, "S3 is off for now. Connect again in the console takes this file away.\n")
    try:
        _to_disk(path)
        _to_disk(path.parent)
    except OSError:
        path.unlink(missing_ok=True)
        raise


def clear(settings: Any) -> None:
    """Take the mark away; nothing happens without one. OSError when it cannot be: S3 stays off."""
    path = Path(settings.state_dir).expanduser() / MARK
    path.unlink(missing_ok=True)
    with contextlib.suppress(OSError):      # the mark is gone; after a power cut it may be back, which is off
        _to_disk(path.parent)
