"""Run apart (python tests/hidden_imports.py FOLDER PACKAGE...): load every module of the packages as on Windows.

The modules Python has only on Linux and macOS are hidden, 'msvcrt' is an empty stand-in and os.name says "nt" while
our own modules are run, so an import of one of them that is not guarded fails here as it would there. Everything
else (the standard library, the dependencies) is loaded first, the ordinary way, and stays as it is.
Prints one line per module that does not load and exits 1; prints nothing and exits 0 when all load.
"""

from __future__ import annotations

import importlib
import os
import pathlib
import pkgutil
import sys
import types

# What Windows' Python does not have (the standard library's "Availability: Unix" modules).
HIDDEN = ("fcntl", "pwd", "grp", "termios", "tty", "pty", "resource", "syslog", "posix", "curses", "_curses",
          "readline", "crypt", "spwd", "nis", "ossaudiodev", "_posixsubprocess", "_posixshmem")


def modules(folder: str, packages: list[str]) -> list[str]:
    names = list(packages)
    for package in packages:
        names += [m.name for m in pkgutil.walk_packages([os.path.join(folder, *package.split("."))], package + ".")]
    return names


def main(folder: str, packages: list[str]) -> int:
    sys.path.insert(0, folder)
    names = modules(folder, packages)
    for name in names:                      # first the ordinary way: what our modules need is loaded and kept
        importlib.import_module(name)
    for name in [m for m in sys.modules if m.split(".")[0] in packages]:
        del sys.modules[name]
    for name in HIDDEN:
        sys.modules[name] = None            # type: ignore[assignment]  # an import of it now fails, as on Windows
    sys.modules["msvcrt"] = types.ModuleType("msvcrt")
    real = os.name
    # A path made while a module loads stays this system's kind (Path picks its kind by os.name).
    for holder in (pathlib, sys.modules.get("pathlib._local")):
        if holder is not None and real != "nt":
            holder.WindowsPath = pathlib.PosixPath      # type: ignore[misc,assignment]
    failed = []
    os.name = "nt"
    try:
        for name in names:
            try:
                importlib.import_module(name)
            except Exception as e:      # any failure to load is the finding
                failed.append(f"{name}: {type(e).__name__}: {e}")
    finally:
        os.name = real
    print("\n".join(failed), end="\n" if failed else "")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1], sys.argv[2:]))
