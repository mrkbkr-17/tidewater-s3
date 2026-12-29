"""A table is one test that still goes over every row (tests/tables.py). Each test here runs a small test file of its own."""

from __future__ import annotations

import pytest

pytest_plugins = ["pytester"]

HOOKS = """
import pytest
import tables

@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(items):
    items[:] = tables.gather(items)

@pytest.hookimpl(tryfirst=True)
def pytest_runtest_protocol(item, nextitem):
    if isinstance(item, tables.Table):
        tables.run(item, nextitem)
        return True
"""


@pytest.fixture
def small(pytester):
    pytester.makeconftest(HOOKS)

    def run(text, *words):
        path = pytester.makepyfile("import pytest\n" + text)
        return pytester.runpytest_inprocess("-p", "no:cacheprovider", *(w.replace("FILE", str(path)) for w in words))
    return run


ROWS = """
@pytest.mark.parametrize("n", range(5))
def test_row(n, tmp_path):
    assert not list(tmp_path.iterdir())
    (tmp_path / "mine").touch()
    print(f"row {n} was here")
    assert n not in (1, 3), f"no {n}"

def test_plain():
    pass
"""


def test_a_failing_row_is_named_and_the_rows_after_it_still_run(small):
    done = small(ROWS)
    done.assert_outcomes(failed=1, passed=1)
    said = done.stdout.str()
    assert "2 of 5 rows failed:" in said
    for n in range(5):
        assert (f"row {n} was here" in said) == (f"no {n}" in said) == (f"  test_row[{n}]" in said) == (n in (1, 3))


def test_one_row_runs_by_the_name_it_always_had(small):
    small(ROWS, "FILE::test_row[2]").assert_outcomes(passed=1)
    small(ROWS, "FILE::test_row[3]").assert_outcomes(failed=1)


def test_a_fixture_that_fails_before_or_after_a_row_fails_the_table(small):
    done = small("""
@pytest.fixture
def shaky(n):
    assert n != 0, "at the start"
    yield
    assert n != 2, "at the end"

@pytest.mark.parametrize("n", range(3))
def test_row(n, shaky):
    pass
""")
    done.assert_outcomes(failed=1)
    done.stdout.fnmatch_lines(["2 of 3 rows failed:", "*test_row?0? (setup)*", "*at the start*", "*test_row?2? (teardown)*",
                               "*at the end*"])


def test_a_table_counts_as_skipped_only_when_every_row_is(small):
    small("""
@pytest.mark.parametrize("n", range(3))
def test_one_skipped(n):
    if n == 1:
        pytest.skip("not this one")

@pytest.mark.skipif(True, reason="none")
@pytest.mark.parametrize("n", range(3))
def test_all_skipped(n):
    pass
""").assert_outcomes(passed=1, skipped=1)


def test_a_fixture_with_values_is_a_table_and_one_made_for_the_file_is_made_once_for_each(small):
    small("""
made = []

@pytest.fixture(scope="module", params=["a", "b"])
def whole(request):
    made.append(request.param)
    return request.param

@pytest.fixture(params=[1, 2, 3])
def each(request):
    return request.param

@pytest.mark.parametrize("n", range(2))
def test_one(whole, n):
    pass

@pytest.mark.parametrize("n", range(2))
def test_two(whole, n):
    pass

def test_each(each):
    pass

def test_made():
    assert made == ["a", "b"]
""").assert_outcomes(passed=6)


def test_every_row_of_this_run_is_in_its_table(request):
    """No row is lost between what pytest collected and what runs."""
    from tables import Table
    for item in request.session.items:
        if isinstance(item, Table):
            assert len({r.nodeid for r in item.rows}) == len(item.rows) > 1
            assert {r.originalname for r in item.rows} == {item.rows[0].originalname}
