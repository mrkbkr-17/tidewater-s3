"""What the package ships never names the owner's own work queue: that tool isn't public, so its name stays out of
published packages. Leave the reference out, and a job's name too. Notes in docs/ do not ship."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NAMES = re.compile(f"{'inl' 'et'}|{'ll' 'q'}".encode(), re.IGNORECASE)   # anywhere in a word, as the scan of the built packages looks
# Besides src/: what the wheel, the source archive and the Debian package take from this repository.
ALSO_SHIPPED = ("README.md", "CHANGELOG.md", "LICENSE", "NOTICE", "pyproject.toml", "packaging")


def _shipped() -> list[Path]:
    tops = [ROOT / "src", *(ROOT / name for name in ALSO_SHIPPED)]
    assert [t.name for t in tops if not t.exists()] == []
    found = [p for t in tops for p in ([t] if t.is_file() else sorted(t.rglob("*"))) if p.is_file()]
    # Compiled copies here may be older than their source; a build makes its own.
    return [p for p in found if "__pycache__" not in p.parts]


def test_nothing_that_ships_names_the_work_queue():
    files = _shipped()
    assert len(files) > 60
    hits = [str(p.relative_to(ROOT)) for p in files if NAMES.search(str(p.relative_to(ROOT)).encode())]
    for p in files:
        for number, line in enumerate(p.read_bytes().splitlines(), 1):
            if NAMES.search(line):
                hits.append(f"{p.relative_to(ROOT)}:{number}")
    assert hits == [], "leave the reference out: " + ", ".join(hits[:20])
