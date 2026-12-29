"""No private name in what ships and in what a public copy would hold: the toolkit's search with this repository's own settings
(pyproject.toml). How the search finds a name has its tests in the toolkit. Offline."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from tidewater_toolkit import private_names as names

ROOT = Path(__file__).resolve().parent.parent
HOME = Path.home()      # read before conftest gives each test a home folder of its own, whose name is only a number


@pytest.fixture(autouse=True)
def here(monkeypatch):
    monkeypatch.setattr(names, "ROOT", ROOT)


def test_nothing_a_public_copy_would_hold_has_a_private_name_or_detail(monkeypatch):
    monkeypatch.delenv("TIDEWATER_PRIVATE_NAMES", raising=False)
    monkeypatch.setenv("HOME", str(HOME))       # this computer's own user is one of the words looked for
    files = names.public()
    held = {p.relative_to(ROOT).as_posix() for p in files}
    assert {"README.md", "src/tidewater_s3/web.py", "scripts/deb.py", "docs/settings.md", ".github/workflows/ci.yml"} <= held
    assert not [f for f in held if f.startswith(("docs/handoff", "docs/plans", "docs/live", "docs/review")) or f in ("docs/status.md", "CLAUDE.md")]
    assert names.places(files) == []


def test_the_owners_line_passes_whole_and_only_where_it_belongs(tmp_path, monkeypatch):
    line = names.OWNER_LINE.search((ROOT / "LICENSE").read_text(encoding="utf-8"))[0]     # never written here: a test is searched too
    listed = tmp_path / "list.txt"
    listed.write_text(re.fullmatch(r"Copyright [0-9]{4} (.+) \(.+\)", line)[1] + "\n", encoding="utf-8")
    monkeypatch.setenv("TIDEWATER_PRIVATE_NAMES", str(listed))
    for name, text, found in [("LICENSE", line, False), ("NOTICE", line, False), ("copyright", f" {line}", False),
                              ("LICENSE", f"{line} too", True), ("NOTICE", f"The {line}", True), ("README.md", line, True)]:
        (tmp_path / name).write_text(f"Made up\n{text}\n", encoding="utf-8")
        assert ((names.NAME, f"{name}:2") in names.places([tmp_path / name], tmp_path)) == found, (name, found)


def test_what_ships_points_to_no_plan_of_ours():
    ours = re.compile(r"docs/(?:handoff|plans|design)/|docs/(?:status|decisions)\.md")
    assert not [f"{p}:{n}" for p in (ROOT / "src").rglob("*.py")
                for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1) if ours.search(line)]


def test_the_check_runs_in_the_quick_check_and_the_full_one():
    script = (ROOT / "scripts" / "check.sh").read_text()
    before, cases = script.split('case "$#:${1:-}" in', 1)
    assert before.rstrip().splitlines()[-1] == "uv run python -m tidewater_toolkit.private_names" and "set -euo pipefail" in before
    assert "private_names" not in cases   # before the choice of quick or full, so in both
