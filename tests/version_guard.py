"""Stops the tests when boto3, botocore or Moto is another version than the pinned one, naming both versions.

boto3 and botocore are pinned by uv.lock, Moto by tests/requirements-moto.txt (it is only there for TW_S3_TEST_MOTO=1).
`uv run --with` gives a run its own copy of boto3, so a run can use another version than the lock without saying so;
what fails then looks like a fault in the tool. conftest.py asks here before any test runs. Nothing uses the network."""

from __future__ import annotations

import re
import tomllib
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "uv.lock"
MOTO_FILE = ROOT / "tests" / "requirements-moto.txt"
LOCKED = ("boto3", "botocore")


def locked(name: str, text: str) -> str:
    """The one version uv.lock has for a package."""
    found = [p["version"] for p in tomllib.loads(text)["package"] if p["name"] == name]
    if len(found) != 1:
        raise ValueError(f"uv.lock has {len(found)} versions of {name}; the version check needs exactly one")
    return found[0]


def moto_pin(text: str) -> str:
    """The exact version in requirements-moto.txt: one line, moto[s3]==X.Y.Z."""
    lines = [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith("#")]
    pin = re.fullmatch(r"moto\[s3\]==(\d+(?:\.\d+)+)", lines[0]) if len(lines) == 1 else None
    if not pin:
        raise ValueError("tests/requirements-moto.txt must hold one line, moto[s3]==X.Y.Z (an exact version, not a range)")
    return pin[1]


def pins(moto: bool) -> dict[str, tuple[str, str]]:
    """Each checked package: its pinned version and the file that pins it."""
    lock = LOCK.read_text(encoding="utf-8")
    out = {name: (locked(name, lock), "uv.lock") for name in LOCKED}
    if moto:
        out["moto"] = (moto_pin(MOTO_FILE.read_text(encoding="utf-8")), "tests/requirements-moto.txt")
    return out


def installed(name: str) -> str | None:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


def drift(moto: bool) -> list[str]:
    """One line for each package whose installed version is not the pinned one; empty when all match."""
    out = []
    for name, (pinned, where) in pins(moto).items():
        have = installed(name)
        if have != pinned:
            out.append(f"{name}: installed {have or 'none'}, pinned {pinned} ({where})")
    return out


def message(lines: list[str]) -> str:
    return "\n".join([
        "Wrong package versions, so no test was run:", *(f"  {line}" for line in lines),
        "To use the pinned ones: uv run --locked pytest (with Moto, add --with-requirements tests/requirements-moto.txt).",
        "To move a pin on purpose: uv lock --upgrade-package boto3 --upgrade-package botocore, or edit "
        "tests/requirements-moto.txt; then run the tests, with Moto too."])
