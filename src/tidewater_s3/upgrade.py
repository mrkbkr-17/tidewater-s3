"""Settings files from earlier versions.

A settings file that still holds a setting this version no longer has (settings.RETIRED) loads without it, and every
command says so on standard error. `tw-s3 settings --upgrade` shows which lines those are; with --apply it turns them into
comments, after a copy of the file is made beside it. Nothing else in the file changes, no value is lost, and no
command rewrites the file by itself: it is the person's own, with their comments.
"""

from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .keep import keep_owner
from .settings import (RETIRED, UTF8_BOM, SettingsError, _parse_toml, backup_file, read_toml, retired_keys,
                       setting_line, settings_path, without_retired)

__all__ = ["Upgrade", "notes", "plan_upgrade", "text"]

_LINES = re.compile(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+$")
_UNREADABLE = (ValueError, RecursionError, SettingsError)


@dataclass
class Upgrade:
    """What would change in one settings file, worked out from the bytes it held then."""
    path: Path                      # as named; written through a link, so the link stays
    retired: list[dict[str, Any]]   # setting, line, why
    before: bytes
    after: bytes
    backup: Path | None = None

    def apply(self) -> None:
        """Copy the file, then put the new text in its place in one step."""
        if not self.retired:
            return
        real = self.path.resolve()
        was = real.stat()
        backup = backup_file(real)
        try:
            fd, tmp = tempfile.mkstemp(dir=real.parent, prefix=f".{real.name}.", suffix=".tmp")
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(self.after)
                    f.flush()
                    keep_owner(f.fileno(), was)
                    os.fsync(f.fileno())
                os.chmod(tmp, was.st_mode & 0o777)
                if backup.read_bytes() != self.before or real.read_bytes() != self.before:
                    raise SettingsError(f"the settings file changed while it was being upgraded: {self.path}")
                os.replace(tmp, real)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise
        except BaseException:
            backup.unlink(missing_ok=True)      # the file itself is as it was
            raise
        self.backup = backup

    def to_dict(self, applied: bool) -> dict[str, Any]:
        """What was done, or would be, as --json gives it. applied: whether the file was written."""
        status = "nothing to do" if not self.retired else "done" if applied else "planned"
        return {"status": status, "settings_file": str(self.path), "retired": self.retired,
                "backup": str(self.backup) if self.backup else None}


def _no_empty_groups(data: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in data.items() if v != {}}


def plan_upgrade(path: str | os.PathLike[str]) -> Upgrade:
    """The upgrade of one settings file. The new text is read back here and must hold exactly the settings the old one
    held, less the retired ones; a file written in a way that does not allow that is refused and left alone."""
    p = Path(path).expanduser()
    data = read_toml(p)
    before = p.read_bytes()
    gone = retired_keys(data)
    if not gone:
        return Upgrade(p, [], before, before)
    bom = UTF8_BOM if before.startswith(UTF8_BOM) else b""
    lines = _LINES.findall(before[len(bom):].decode("utf-8"))
    plain = [x.rstrip("\r\n") for x in lines]
    retired: list[dict[str, Any]] = []
    starts: dict[int, tuple[str, int]] = {}
    for key, group in gone:
        start = setting_line("\n".join(plain), key, group=group)
        end = _last_line(plain, start) if start else None
        if start is None or end is None:
            raise _by_hand(p, key)
        starts[start] = (key, end)
        retired.append({"setting": key, "line": start, "why": RETIRED[key]})
    out, commented_to = [], 0
    for n, line in enumerate(lines, 1):
        if n in starts:
            key, commented_to = starts[n]
            ending = line[len(plain[n - 1]):] or "\n"
            out.append(f"# No longer used by tw-s3 ({key}): {RETIRED[key].rstrip('.')}.{ending}")
        out.append(f"# {line}" if n <= commented_to else line)
    new = "".join(out)
    try:
        left = _parse_toml(new.replace("\r\n", "\n").replace("\r", "\n"))
    except _UNREADABLE as e:
        raise _by_hand(p, gone[0][0]) from e
    if _no_empty_groups(left) != _no_empty_groups(without_retired(data)):
        raise _by_hand(p, gone[0][0])
    return Upgrade(p, sorted(retired, key=lambda r: r["line"]), before, bom + new.encode("utf-8"))


def _last_line(lines: list[str], start: int) -> int | None:
    """The last line of the setting that starts on line start (a list may go over several)."""
    for end in range(start, len(lines) + 1):
        try:
            _parse_toml("\n".join(lines[start - 1:end]))
            return end
        except _UNREADABLE:
            continue
    return None


def _by_hand(path: Path, key: str) -> SettingsError:
    return SettingsError(f"{key} cannot be taken out of {path} without touching another setting. Nothing was changed; "
                         "remove it by hand")


def notes(path: str | os.PathLike[str] | None = None) -> str:
    """One line on the retired settings in the file in use, for standard error; "" when there are none."""
    chosen = settings_path(path)
    if not chosen:
        return ""
    try:
        names = list(dict.fromkeys(k for k, _ in retired_keys(read_toml(chosen))))
    except SettingsError:
        return ""
    if not names:
        return ""
    return (f"Note: {Path(chosen).expanduser()} has settings this version no longer uses ({', '.join(names)}); they "
            "were left out. tw-s3 settings --upgrade shows how to tidy the file.\n")


def text(u: Upgrade, applied: bool) -> str:
    """What was done, or would be, as the terminal prints it."""
    if not u.retired:
        return f"Nothing to do: every setting in {u.path} is one this version uses."
    lines = [f"{u.path}: no longer used by tw-s3:"]
    lines += [f"  line {r['line']}: {r['setting']} ({r['why']})" for r in u.retired]
    if applied:
        return "\n".join([*lines, "Those lines are comments now. Every other line is as it was.",
                          f"The file as it was: {u.backup}"])
    return "\n".join([*lines, "Dry run: nothing changed. Add --apply to turn these lines into comments; a copy of the "
                      "file is kept beside it."])
