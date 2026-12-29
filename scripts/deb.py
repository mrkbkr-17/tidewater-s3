#!/usr/bin/env python3
"""The Debian package of Tidewater S3: the toolkit's tw-deb with its clean-up, and what is this package's own.

    uv run python scripts/deb.py plan
    uv run python scripts/deb.py build --arch amd64 --arch arm64    every word goes to tw-deb as it is
    uv run python scripts/deb.py list dist/deb/*.deb                fails when a package breaks one of the rules below
    uv run python scripts/deb.py console [FILE.deb ...]             is a console there that can carry S3? without a file: what apt offers

build is "tw-deb build --tidy" (tidewater_toolkit/deb/tidy.py says what the clean-up takes out), and the service's systemd unit gets the
lines that let a running change finish before the service is stopped (tidewater_s3/stopping.py). It stops when the toolkit's unit is not
as those lines expect. The changelog in the package says only "First release.": CHANGELOG.md, with every change before it, stays in the
repository. After it, the console's packages beside the new one are read, or else what apt offers here: a missing console is
said and does not fail the build, as the package itself is good.

list unpacks each package into a temporary folder and installs nothing. It asks what "tw-deb search" asks (no helper for tests, no
private name or detail, no repository address, every module loads), and two things more:
- no METADATA of Tidewater's own holds a relative link, which leads nowhere in a package;
- every file with a checksum in the toolkit's list of files (RECORD) is there, with that checksum and size.

Build the package with this script, not with tw-deb alone.
"""

from __future__ import annotations

import argparse
import base64
import csv
import gzip
import hashlib
import os
import re
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

LINK = re.compile(r"""\]\(\s*<?([^)\s>]*)|^\s{0,3}\[[^\]]+\]:\s*<?(\S+)|\b(?:href|src)\s*=\s*["']([^"']*)""", re.M)
ELSEWHERE = re.compile(r"(?i)^(https?:|mailto:|#)")


class Refused(Exception):
    """pyproject.toml does not say what the check of the console needs."""


# --- the build ------------------------------------------------------------------------------------------------------

def stop_time(root: Path) -> list[str]:
    """Give the units in a package folder the time a running change needs; the units changed, from the folder."""
    from tidewater_s3 import stopping
    units = sorted((root / "usr/lib/systemd/system").glob("*.service"))
    if not units:
        raise ValueError("scripts/deb.py found no systemd unit in the package: look at where the toolkit puts it")
    for path in units:
        path.write_text(stopping.unit(path.read_text(encoding="utf-8")), encoding="utf-8")
    return [p.relative_to(root).as_posix() for p in units]


def first_release(root: Path) -> None:
    """Both changelogs in a package folder say the version, "First release." and the date, and nothing older."""
    found = list((root / "usr/share/doc").glob("*/changelog.Debian.gz"))
    if len(found) != 1:
        raise ValueError("scripts/deb.py found no Debian changelog in the package: look at where the toolkit puts it")
    head, *_, signed = gzip.decompress(found[0].read_bytes()).decode("utf-8").strip().splitlines()
    data = gzip.compress(f"{head}\n\n  * First release.\n\n{signed}\n".encode(), 9, mtime=0)
    for name in ("changelog.Debian.gz", "changelog.gz"):       # the second is CHANGELOG.md when the toolkit lays it out
        (found[0].parent / name).write_bytes(data)


# --- what list checks beyond the toolkit's search ---------------------------------------------------------------------

def linked(site: Path) -> list[str]:
    """Relative links in Tidewater's own METADATA files."""
    out = []
    for metadata in sorted(site.glob("tidewater*.dist-info/METADATA")):
        for n, line in enumerate(metadata.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            targets = (next(t for t in found.groups() if t is not None) for found in LINK.finditer(line))
            out += [f"{metadata.relative_to(site)} line {n}: a relative link ({t or 'empty'})" for t in targets if not ELSEWHERE.match(t)]
    return out


def unlike(site: Path) -> list[str]:
    """What in the toolkit's list of files is not as listed."""
    out = []
    for info in sorted(site.glob("tidewater_toolkit-*.dist-info")):
        if not (info / "RECORD").is_file():
            out.append(f"{info.name} has no list of files (RECORD)")
            continue
        with (info / "RECORD").open(encoding="utf-8", newline="") as text:
            rows = [row for row in csv.reader(text) if len(row) > 1 and row[1]]   # RECORD's own line has no checksum
        for name, listed_sum, *size in rows:
            if not (site / name).is_file():
                out.append(f"{name} is in the toolkit's file list but not in the package")
                continue
            data = (site / name).read_bytes()
            if "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode() != listed_sum:
                out.append(f"{name} does not match its checksum in the toolkit's file list")
            elif size and size[0] and size[0] != str(len(data)):
                out.append(f"{name} does not match its size in the toolkit's file list")
    return out


def listed(packages: list[str]) -> int:
    """Check each .deb (unpacked into a temporary folder; nothing is installed); 1 when one breaks a rule."""
    from tidewater_toolkit.deb import tidy

    if not packages:
        print("scripts/deb.py list: name the .deb files", file=sys.stderr)
        return 2
    bad = False
    for package in packages:
        with tempfile.TemporaryDirectory(prefix="tw-s3-list-") as tmp:
            root = Path(tmp) / "root"
            done = subprocess.run(["dpkg-deb", "--raw-extract", package, str(root)], capture_output=True, text=True)
            if done.returncode:
                print(f"{package}: could not be unpacked: {done.stderr.strip()}", file=sys.stderr)
                return 2
            try:
                site = tidy.site_of(root)
                found = [*tidy.problems(root), *linked(site), *unlike(site)]
            except tidy.TidyError as error:
                found = [str(error)]
        for line in found or ["clean"]:
            print(f"{package}: {line}")
        bad = bad or bool(found)
    return int(bad)


# --- is a console there that can carry S3? ------------------------------------------------------------------------------

def wanted() -> tuple[str, str]:
    """What this package asks of a console: the name and the lowest number, from its own list in pyproject.toml."""
    tool = tomllib.loads((Path(__file__).resolve().parent.parent / "pyproject.toml").read_text(encoding="utf-8"))["tool"]
    for need in tool["tidewater"]["deb"]["depends"]:
        if match := re.fullmatch(r"(tidewater-console-\S+) \(>= (\S+)\)", need):
            return match[1], match[2]
    raise Refused("pyproject.toml asks for no console that can carry tools")


def lowest() -> str:
    """The lowest number of the console itself, from the same list; "" when it asks for none."""
    tool = tomllib.loads((Path(__file__).resolve().parent.parent / "pyproject.toml").read_text(encoding="utf-8"))["tool"]
    found = [re.fullmatch(r"tidewater-console \(>= (\S+)\)", need) for need in tool["tidewater"]["deb"]["depends"]]
    return next((m[1] for m in found if m), "")


def _fields(text: str) -> list[dict[str, str]]:
    """The packages in what dpkg-deb or apt-cache printed, each as its fields; a folded field's other lines are not read."""
    return [dict(line.split(": ", 1) for line in block.splitlines() if re.match(r"[A-Za-z-]+: ", line))
            for block in re.split(r"\n\s*\n", text) if block.strip()]


def carries(console: dict[str, str]) -> bool:
    """As apt sees it: the console's own number is high enough, and the name is in Provides with a number that is too. A name
    without a number does not count."""
    name, least = wanted()
    if lowest() and subprocess.run(["dpkg", "--compare-versions", console.get("Version", "0"), "ge", lowest()]).returncode:
        return False
    for given in console.get("Provides", "").split(","):
        match = re.fullmatch(r"(\S+) \(= (\S+)\)", given.strip())
        if match and match[1] == name:
            return subprocess.run(["dpkg", "--compare-versions", match[2], "ge", least]).returncode == 0
    return False


def console(files: list[str]) -> int:
    """Say whether a console that can carry S3 is there: 0 yes, 1 no, 2 it could not be told. Reads only."""
    looks = [["dpkg-deb", "--field", f] for f in files] or [["apt-cache", "show", "tidewater-console"]]
    there: list[dict[str, str]] = []
    for look in looks:
        try:
            done = subprocess.run(look, capture_output=True, text=True, env={**os.environ, "LC_ALL": "C"})
        except OSError:
            print(f"Not known whether a console for Amazon S3 is there: {look[0]} is not on this computer.")
            return 2
        if files and done.returncode:
            print(f"Not known whether a console for Amazon S3 is there: {look[-1]} could not be read.")
            return 2
        there += [p for p in _fields(done.stdout) if p.get("Package") == "tidewater-console"]   # apt knows none: nothing printed
    fit = sorted({p.get("Version", "") for p in there if carries(p)})
    if fit:
        print(f"A console that can carry Amazon S3 is there: tidewater-console {', '.join(fit)}.")
        return 0
    print(f"No console that can carry Amazon S3 is {'among these files' if files else 'offered by apt on this computer'}, "
          "so this package cannot be installed yet.")
    if there:
        print(f"There is only tidewater-console {', '.join(sorted({p.get('Version', '') for p in there}))}, "
              "which is too old or does not say that it can carry tools.")
    print("Install it together with a console package of version {} or higher that has \"Provides: {} (= {})\", or a higher number "
          "there.".format(lowest() or "0", *wanted()))
    return 1


def _beside(argv: list[str]) -> list[str]:
    """The console's packages in the folder the build wrote to."""
    words = argparse.ArgumentParser(add_help=False)
    words.add_argument("--out", type=Path, default=Path("dist/deb"))     # tw-deb's own default
    return sorted(map(str, words.parse_known_args(argv)[0].out.glob("tidewater-console_*.deb")))


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["list"]:
        return listed(argv[1:])
    if argv[:1] == ["console"]:
        return console(argv[1:])
    from tidewater_toolkit import deb

    if argv[:1] != ["build"]:
        return deb.main(argv)
    finish = deb._finish

    def with_our_own(tool, work):
        try:
            stop_time(Path(work) / "root")
            first_release(Path(work) / "root")
        except ValueError as error:
            raise deb.DebError(str(error)) from None
        finish(tool, work)

    deb._finish = with_our_own   # tw-deb's last step before the package is put together: the folder is whole, nothing is packed yet
    link_mode = os.environ.get("UV_LINK_MODE")
    os.environ["UV_LINK_MODE"] = "copy"   # the clean-up changes files, and uv's own way would share them with every working copy
    try:
        code = deb.main([*argv, "--tidy"])
        if not code:
            console(_beside(argv))      # said, never a failed build
        return code
    finally:
        deb._finish = finish
        if link_mode is None:
            del os.environ["UV_LINK_MODE"]
        else:
            os.environ["UV_LINK_MODE"] = link_mode


if __name__ == "__main__":
    sys.exit(main())
