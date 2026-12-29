"""The last good settings.

Each time the settings load, a copy of the files they came from (the settings file and the console's own) is kept. When
one of them is later empty, half written, of the wrong types or has a key that is no setting, tw-s3 and its service
start with that file's copy and say so in one line: which file, which key, and where the copy is. The damaged file is
never written over.

Not covered, and refused as before: a file that is gone or may not be read (somebody's own act, or a wrong path), a
TW_S3_ variable (it is in no file), and a file that never worked here, as there is nothing to go back to. Going on with
the defaults then could be the wrong regions, role or account.

The copies are not kept by the settings file's own state_dir, as a damaged file cannot say where that is.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
from pathlib import Path

from . import settings as S
from .keep import write_whole

__all__ = ["FOLDER", "load", "is_blank"]

FOLDER = "last-good-settings"
KEEP = 20                 # settings files copies are kept of, the newest ones (a --settings file may be a temporary one)
_LETTERS = str.maketrans("0123456789", "ghijklmnop")      # beside a to f, the other digits of a hexadecimal number
NAMES = {"settings": "settings.toml", "console": S.CONSOLE_FILE}


def is_blank(raw: bytes) -> bool:
    """Nothing in it at all. A file of comments only is not blank: somebody wrote it."""
    return not raw.removeprefix(S.UTF8_BOM).strip()


def _folder(chosen: str | os.PathLike[str] | None, environ: dict[str, str] | None) -> Path | None:
    """Where the copies for this settings file (or for none) are; None when there can be no such folder. The folder's name is
    16 letters: with digits in it, 12 of them in a row would be hidden as an account number where the copy is named."""
    env = S._environ(environ)
    me = getattr(os, "getuid", None)        # Windows has no user numbers (and no packaged service to be the user of)
    if me is not None and S._owner(str(S.SERVICE_STATE)) == me():
        root = str(S.SERVICE_STATE)
    elif S.is_packaged(chosen):
        root = S.own_state(str(S.SERVICE_STATE))
    else:
        root = env.get(S.ENV_PREFIX + "STATE_DIR") or S.Settings().state_dir
    if S.path_problem(root, own_home=True):
        return None
    name = os.path.abspath(Path(chosen).expanduser()) if chosen else ""
    return Path(root).expanduser() / FOLDER / _code(name).translate(_LETTERS)


def _code(name: str) -> str:
    return hashlib.sha256(os.fsencode(name)).hexdigest()[:16]


def _earlier(folder: Path, chosen: str | os.PathLike[str] | None) -> Path:
    """The copies' folder as earlier builds named it, with digits."""
    return folder.with_name(_code(os.path.abspath(Path(chosen).expanduser()) if chosen else ""))


def _read(folder: Path | None) -> dict[str, bytes]:
    out = {}
    for name, file in NAMES.items():
        with contextlib.suppress(OSError):
            # No copy of this file: load() then refuses a damaged one as before.
            if folder is not None:
                out[name] = (folder / file).read_bytes()
    return out


def _keep(folder: Path, good: dict[str, bytes], kept: dict[str, bytes]) -> None:
    """Keep the files that just loaded; written only when they differ. A folder that takes no files is no reason to
    stop: then there is no newer copy."""
    if good == kept:
        return
    with contextlib.suppress(OSError, UnicodeDecodeError):
        # The docstring: a folder that takes no files is no reason to stop; there is then no newer copy.
        S.make_state_folder(folder.parent.parent)
        folder.parent.mkdir(exist_ok=True, mode=0o700)
        folder.mkdir(exist_ok=True, mode=0o700)
        for name, file in NAMES.items():
            if name not in good:
                (folder / file).unlink(missing_ok=True)
            elif good[name] != kept.get(name):
                write_whole(folder / file, good[name].decode("utf-8"))
        os.utime(folder)
        others = sorted((p for p in folder.parent.iterdir() if p != folder), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in others[KEEP - 1:]:
            for file in NAMES.values():
                (old / file).unlink(missing_ok=True)
            old.rmdir()


def load(path: str | os.PathLike[str] | None = None, environ: dict[str, str] | None = None,
         keep: bool = True) -> tuple[S.Settings, str, list[Path]]:
    """(the settings, what is wrong with a file, the copies used in its place). The last two are empty when all is well.
    SettingsError, as from load_settings, when there is no good copy to go on with. keep: False for a command that
    leaves no trace; the sample never does."""
    chosen = S.settings_path(path, environ)
    try:
        folder = _folder(chosen, environ)
    except (OSError, ValueError, S.SettingsError):
        # No place for copies on this machine: the settings load as they are, or are refused as before.
        folder = None
    kept_in = folder
    if folder is not None and not folder.is_dir() and (earlier := _earlier(folder, chosen)).is_dir():
        kept_in = earlier       # read until the settings load well once; then the copies are kept under today's name
    kept = _read(kept_in)
    use: dict[str, bytes] = {}
    first: S.SettingsError | None = None
    files: dict[str, tuple[Path, bytes]] = {}         # each file as it is on the disk now
    while True:
        error = None
        try:
            found = S._load_settings(path, environ, use, files)
        except S.SettingsError as e:
            error = e
        empty = next((n for n, (_, raw) in files.items()
                      if n not in use and is_blank(raw) and not is_blank(kept.get(n, b""))), None)
        if empty:
            first = first or S.SettingsError(f"settings file is empty: {files[empty][0]}")
            use[empty] = kept[empty]
            continue
        if error is None:
            break
        first = first or error
        # The file the error names, else the other one: a value in one can stop fitting when the other changes.
        named = [n for n in ("console", "settings") if n in files and str(files[n][0]) in str(error)]
        swap = next((n for n in (*named, *files) if named and n not in use and kept.get(n, files[n][1]) != files[n][1]),
                    None)
        if swap is None:
            words = S._shorter(str(first))
            raise first if words == str(first) else S.SettingsError(words)
        use[swap] = kept[swap]
    if first is None:
        if keep and not found.sample and folder is not None and (files or kept):
            _keep(folder, {n: raw for n, (_, raw) in files.items()}, kept if kept_in == folder else {})
        return found, "", []
    return found, S._shorter(str(first)), [kept_in / NAMES[n] for n in use]
