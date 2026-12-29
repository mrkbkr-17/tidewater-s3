"""CI skips a push only when it changes nothing but the status page, the decisions or handoff notes."""

import re
from pathlib import Path

import pytest

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
NOTES = ["docs/status.md", "docs/decisions.md", "docs/handoff/**"]


def triggers(text):
    """{event: its lines} of a workflow's `on:` block. No YAML reader is installed, so any other layout is refused."""
    found = re.search(r"^on:\n((?:[ #].*\n|\n)+)", text, re.M)
    assert found, "write `on:` as a block, one event a line"
    events, now = {}, None
    for line in found[1].splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        event = re.fullmatch(r"  (\w+):", line)
        if event:
            now = events.setdefault(event[1], [])
        else:
            assert now is not None and re.match(r"    \S", line), f"not read: {line}"
            now.append(line.strip())
    return events


def skipped(lines):
    """The paths an event ignores. Only `paths-ignore: [a, b]` on one line is read; other filters are refused."""
    paths = []
    for line in lines:
        key, _, value = line.partition(":")
        assert key in ("branches", "tags", "paths-ignore", "- cron"), f"a filter this test does not know: {line}"
        if key == "paths-ignore":
            listed = re.fullmatch(r"\[(.+)\]", value.strip())
            assert listed, f"write the list on one line: {line}"
            paths += [path.strip().strip("'\"") for path in listed[1].split(",")]
    return paths


def test_ci_skips_the_three_notes_paths_and_nothing_else():
    events = triggers((WORKFLOWS / "ci.yml").read_text(encoding="utf-8"))
    assert set(events) == {"push", "schedule", "workflow_dispatch"}      # a pull request starts no run
    assert skipped(events["push"]) == NOTES


def test_the_full_checks_run_on_releases_and_weekly_not_on_each_change():
    """GitHub charges for each minute. A release still waits for every check, on its own branch."""
    events = triggers((WORKFLOWS / "ci.yml").read_text(encoding="utf-8"))
    assert "branches: ['release/**']" in events["push"]
    [weekly] = events["schedule"]
    assert re.match(r'- cron: "\d+ \d+ \* \* [0-6]"', weekly), weekly


def test_the_opening_comment_says_that_a_pull_request_starts_no_run():
    text = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
    comment = " ".join(line.lstrip("# ") for line in text.split("\non:\n")[0].splitlines())
    assert "A pull request starts no run" in comment and "on pull requests" not in comment


def test_no_other_workflow_skips_more():
    for path in sorted([*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")]):
        for event, lines in triggers(path.read_text(encoding="utf-8")).items():
            assert set(skipped(lines)) <= set(NOTES), f"{path.name}: {event}"


@pytest.mark.parametrize("line", ["paths-ignore: [docs/status.md, README.md]", "paths-ignore: ['docs/**']"])
def test_a_wider_list_is_seen(line):
    [lines] = triggers(f"on:\n  push:\n    {line}\njobs:\n").values()
    assert not set(skipped(lines)) <= set(NOTES)


@pytest.mark.parametrize("line", ["paths: [src/**]", "paths-ignore:", "branches-ignore: [main]"])
def test_a_filter_it_cannot_read_is_refused(line):
    with pytest.raises(AssertionError):
        skipped([line])
