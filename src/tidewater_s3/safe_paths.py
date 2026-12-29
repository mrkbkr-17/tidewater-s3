"""Downloads never write outside the folder asked for.

A file's name in S3 is any text up to 1,024 bytes, written by whoever could upload to the bucket: it can end in `..`,
hold backslashes, a drive letter or a device's name, or be longer than this computer takes. `tw-s3 get` uses only the
part after the last slash as the file's name here, and this module says no, before anything is downloaded, to a name
that would not stay one plain file in the folder asked for. With DEST as a file, the name is the person's own.

The hidden folder where a big download's bytes wait (`.tw-s3-parts`) sits in the folder asked for, which others may
write in too (a shared folder). It is used only as a real folder of this user's, open to nobody else; its files are
opened without following a link, and are this user's only.
"""

from __future__ import annotations

import errno
import os
import stat
from pathlib import Path

__all__ = ["NAME_MAX", "check_target", "name_trouble", "open_plain", "own_folder", "is_own_folder"]

NAME_MAX = 255      # bytes in one file name where the computer does not say (Linux, macOS and Windows agree on 255)
OWNER_ONLY = 0o600
FOLDER_OWNER_ONLY = 0o700
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_BINARY = getattr(os, "O_BINARY", 0)
# Names Windows keeps for devices, with or without an ending (con, con.txt), in any case.
DEVICES = frozenset({"con", "prn", "aux", "nul", "conin$", "conout$", *(f"com{i}" for i in "0123456789¹²³"),
                     *(f"lpt{i}" for i in "0123456789¹²³")})
WINDOWS_NEVER = '<>:"|?*'

# The three refusals of a name below end with the same step, written out in each: the test that reads every refusal
# out of the source (tests/test_refusals_plain.py) sees only the words in the line itself, not a name's.


def _shown(value: object) -> str:
    return "".join(c if c.isprintable() else ascii(c)[1:-1] for c in str(value))


def name_trouble(name: str, windows: bool | None = None) -> str:
    """Why the end of a file's name in S3 cannot be a file's name on this computer; "" when it can."""
    windows = os.name == "nt" if windows is None else windows
    if name in (".", ".."):
        return "it stands for a folder, not a file"
    if "\x00" in name:
        return "it holds a zero byte"
    if "/" in name:
        return "it holds a slash"
    if windows:
        if "\\" in name:
            return "it holds a backslash, which Windows reads as a folder"
        if any(c in WINDOWS_NEVER for c in name):
            return ('it holds a colon, which Windows reads as a drive or a hidden stream' if ":" in name else
                    f"it holds one of {WINDOWS_NEVER}, which Windows does not take")
        if any(ord(c) < 32 for c in name):
            return "it holds a control character, which Windows does not take"
        if name.rstrip(" .").partition(".")[0].rstrip(" ").lower() in DEVICES:
            return "Windows keeps that name for a device"
        if name != name.rstrip(" ."):
            return "Windows drops a dot or space at the end of a name"
    return ""


def _limit(folder: Path) -> int:
    try:
        return int(os.pathconf(folder, "PC_NAME_MAX"))
    except (AttributeError, OSError, ValueError):
        # This machine or folder does not say: the usual limit is taken.
        return NAME_MAX


def _name_bytes(name: str) -> int:
    try:
        return len(os.fsencode(name))
    except (UnicodeError, ValueError):
        return len(name.encode("utf-8", "surrogatepass"))


def _too_long(path: Path) -> bool:
    try:
        os.lstat(path)
    except OSError as e:
        return e.errno == errno.ENAMETOOLONG
    except ValueError:
        return False
    return False


def check_target(path: Path, key: str, dest: str | None, overwrite: bool = False, *,
                 windows: bool | None = None) -> list[str]:
    """Refuse, before anything is asked of S3, a download that would not be one plain file where it was asked for.
    path: where get_file is about to write. Returns the lines to say after the download."""
    from .files import FilesRefused     # files.py imports this module
    notes: list[str] = []
    name = key.rpartition("/")[2]
    folder = Path(dest).expanduser() if dest else Path()
    if "\x00" in str(path):
        raise FilesRefused("A file's name on this computer cannot hold a zero byte. Nothing was downloaded. Give DEST without "
                           "one: the file to write it to.")
    from_key = bool(name) and (not dest or folder.is_dir())
    if from_key:
        why = name_trouble(name, windows)
        if why:
            raise FilesRefused(f"No file on this computer can be named {_shown(name)}, the end of its name in S3: {why}. "
                               "Nothing was downloaded. Add DEST: the file to write it to, with a name of your own.")
        size, limit = _name_bytes(name), _limit(folder)
        if size > limit or _too_long(path):
            raise FilesRefused(f"The end of its name in S3 is {size:,} bytes, longer than a file's name on this computer can "
                               f"be ({limit}). Nothing was downloaded. Add DEST: the file to write it to, with a name of your own.")
        # The name has no slash, so it stays in the folder; said again by the paths themselves, whatever the name.
        if os.path.dirname(os.path.abspath(path)) != os.path.abspath(folder):
            raise FilesRefused(f"{_shown(name)}, the end of its name in S3, would be written outside {_shown(folder)}. "
                               "Nothing was downloaded. Add DEST: the file to write it to, with a name of your own.")
        if "\\" in name:
            notes.append("The name has a backslash: on this computer it is part of the file's name, not a folder.")
    elif _too_long(path):
        raise FilesRefused(f"{_shown(path)} is longer than a file's name or path on this computer can be. Nothing was "
                           "downloaded. Give a shorter DEST.")
    try:
        there = os.lstat(path)
    except (OSError, ValueError):
        # Nothing is there yet, or it cannot be looked at: nothing to refuse here, and the write itself says the rest.
        return notes
    if stat.S_ISDIR(there.st_mode):
        raise FilesRefused(f"{_shown(path)} is a folder, not a file. Nothing was downloaded. Give DEST as a file's name.")
    if not stat.S_ISREG(there.st_mode) and not stat.S_ISLNK(there.st_mode):
        raise FilesRefused(f"{_shown(path)} is a device or another special file, not a plain file. Nothing was downloaded. "
                           "Give another DEST.")
    if stat.S_ISLNK(there.st_mode) and overwrite:
        notes.append(f"{_shown(path)} was a link: the file took its place, and what it pointed to was left as it was.")
    return notes


def is_own_folder(folder: Path) -> bool:
    """Whether the folder is a real folder (no link) of this user's."""
    try:
        there = os.lstat(folder)
    except OSError:
        # Not there, or it cannot be looked at: not a folder of this user's, and the caller refuses it.
        return False
    if not stat.S_ISDIR(there.st_mode):
        return False
    return not hasattr(os, "geteuid") or there.st_uid == os.geteuid()


def own_folder(folder: Path) -> Path:
    """Make the hidden folder for a download's bytes, or take the one there when it is a real folder of this user's;
    then only this user can look or write in it. Refused in plain words when it is a link or someone else's."""
    folder.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.mkdir(folder, FOLDER_OWNER_ONLY)
    except FileExistsError:
        pass
    if not is_own_folder(folder):
        from .files import FilesRefused
        what = "a link" if os.path.islink(folder) else "not a folder of yours"
        raise FilesRefused(f"{_shown(folder)} is {what}, so the download's bytes cannot wait there safely. Nothing was "
                           "downloaded. Remove it, or download into another folder.")
    try:
        if stat.S_IMODE(os.lstat(folder).st_mode) & 0o077:
            os.chmod(folder, FOLDER_OWNER_ONLY)
    except OSError:
        # Its mode cannot be set (a file system without modes): it is this user's own real folder all the same, as checked above.
        pass
    return folder


def open_plain(path: Path, flags: int, mode: int = OWNER_ONLY) -> int:
    """Open a file of the hidden folder without following a link, for this user only: a file descriptor of a plain
    file, or OSError."""
    fd = os.open(path, flags | _NOFOLLOW | _BINARY | getattr(os, "O_CLOEXEC", 0), mode)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(errno.EINVAL, os.strerror(errno.EINVAL), str(path))
    except BaseException:
        os.close(fd)
        raise
    return fd
