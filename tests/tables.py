"""Each table is one test. A test with rows (@pytest.mark.parametrize, or a fixture with params) is gathered into one test
that goes over every row, also after a row has failed, and then names each row that failed with what it said.

A row is run by pytest's own steps, so nothing about it changes: its own fixtures and tmp_path, and every autouse fixture
of conftest.py before and after it. Rows of a fixture that is made once for a whole file or run stay apart, one test for
each of its values, as gathering them would make that fixture again and again.

    pytest "tests/test_cors.py::test_x[row]"    one row alone, by the name it always had
    pytest --rows                               every row a test of its own, as before
"""

from __future__ import annotations

import pytest
from _pytest.runner import runtestprotocol

TALLY = pytest.StashKey[dict]()


def table_key(item):
    """What the rows of one table share; None for a test that has no rows."""
    spec = getattr(item, "callspec", None)
    if spec is None:
        return None
    in_marks = set()
    for mark in item.iter_markers("parametrize"):
        names = mark.args[0] if mark.args else mark.kwargs["argnames"]
        in_marks.update(n.strip() for n in names.split(",")) if isinstance(names, str) else in_marks.update(names)
    made = item._fixtureinfo.name2fixturedefs
    apart = tuple((name, at) for name, at in sorted(spec.indices.items())
                  if name not in in_marks and any(d.scope != "function" for d in made.get(name, ())))
    return item.parent.nodeid, item.originalname, apart


class Table(pytest.Item):
    """The rows of one table, as one test."""

    def __init__(self, *, rows, **kw):
        super().__init__(**kw)
        self.rows = rows
        self.own_markers = list(rows[0].own_markers)

    def reportinfo(self):
        path, line, _ = self.rows[0].reportinfo()
        return path, line, self.name

    def runtest(self):
        raise RuntimeError("a table is run row by row, by tables.run")


def gather(items):
    """The same tests in the same order, the rows of each table gathered where its first row stood."""
    rows = {}
    for item in items:
        rows.setdefault(table_key(item) or item, []).append(item)
    out = []
    for key, own in rows.items():
        if len(own) == 1:                   # a plain test, or one row asked for by name
            out += own
            continue
        _, name, apart = key
        name += "".join(f"[{fixture}{at}]" for fixture, at in apart)
        out.append(Table.from_parent(own[0].parent, name=name, rows=own))
    return out


def _story(row, report):
    head = f"_____ {row.name}{'' if report.when == 'call' else f' ({report.when})'} _____"
    return "\n".join([head, report.longreprtext, *(f"--- {title} ---\n{text}" for title, text in report.sections)])


def run(table, nextitem):
    """Every row, set-up to take-down, then one answer: failed if any row failed, skipped if every row was."""
    hook = table.ihook
    hook.pytest_runtest_logstart(nodeid=table.nodeid, location=table.location)
    reports = []
    for row, after in zip(table.rows, [*table.rows[1:], nextitem]):
        reports += [(row, r) for r in runtestprotocol(row, log=False, nextitem=after)]
    bad = [(row, r) for row, r in reports if r.failed]
    skipped = [r for _, r in reports if r.skipped]
    tally = table.config.stash.setdefault(TALLY, {"tables": 0, "rows": 0, "skipped": 0})
    tally["tables"] += 1
    tally["rows"] += len(table.rows)
    tally["skipped"] += len(skipped)
    outcome, story = "passed", None
    if bad:
        names = list(dict.fromkeys(row.name for row, _ in bad))
        outcome = "failed"
        story = "\n".join([f"{len(names)} of {len(table.rows)} rows failed:", *(f"  {n}" for n in names), "",
                           *(_story(row, r) for row, r in bad)])
    elif len(skipped) == len(table.rows):
        outcome, story = "skipped", skipped[0].longrepr
    for when in ("setup", "call", "teardown"):
        mine = when == "call"
        hook.pytest_runtest_logreport(report=pytest.TestReport(
            nodeid=table.nodeid, location=table.location, keywords={table.name: 1}, when=when,
            outcome=outcome if mine else "passed", longrepr=story if mine else None,
            duration=sum(r.duration for _, r in reports) if mine else 0,
            start=min(r.start for _, r in reports), stop=max(r.stop for _, r in reports)))
    hook.pytest_runtest_logfinish(nodeid=table.nodeid, location=table.location)
