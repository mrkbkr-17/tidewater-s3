"""Speed checks that mean the same on any machine.

Two kinds of check keep the pages fast:

* Budgets in seconds (`within`): the time a page may take on the reference machine, where the suite
  runs. They catch a page that became slow everywhere. On a shared machine whose speed nobody controls (GitHub's
  runners, which took 3.9 s for a page the reference machine answers in under 1 s) they say nothing about the code, so CI turns them
  off with TW_S3_SPEED_BUDGETS=off and they are not loosened to fit.
* Scaling (`scales`): the same page in a small and a big made-up account on the same machine, in the same run. A page
  that does the same work per bucket grows about as the account does (10 times the buckets, about 10 times the time);
  one that does work per bucket for every bucket (a call, a search or a sort per row) grows about 100 times. This
  holds on a fast or a slow machine, so it runs everywhere, CI included.
"""

from __future__ import annotations

import gc
import os
import time
from typing import Any, Callable

BUDGETS = os.environ.get("TW_S3_SPEED_BUDGETS", "on").strip().lower() != "off"

# How much more time a page may take when the account is `ratio` times bigger: twice the straight-line growth, plus a
# quarter second so a page that takes a few milliseconds is not judged on the machine's jitter.
GROWTH, JITTER = 2.0, 0.25


def within(took: float, seconds: float, what: Any = None) -> None:
    """The reference machine's budget, when budgets are on (they are, unless TW_S3_SPEED_BUDGETS=off)."""
    if BUDGETS:
        assert took < seconds, (what, took) if what is not None else took


def best_of(fn: Callable[[], Any], tries: int = 2) -> float:
    """The fastest of a few runs: the time the work takes, not the time another program on the machine took.

    What the test process already holds (the made-up accounts, every module the suite imported) is set aside from
    Python's garbage collector while timing. Otherwise each full collection walks all of it, and the bigger account
    looks slower than its own work: on Python 3.11 the charts of 2,000 buckets took 22 to 30 times those of 200, and
    11 to 14 times with that set aside, as on 3.12 and 3.13."""
    best = float("inf")
    gc.collect()
    gc.freeze()
    try:
        for _ in range(tries):
            started = time.perf_counter()
            fn()
            best = min(best, time.perf_counter() - started)
    finally:
        gc.unfreeze()
    return best


def scales(small: float, big: float, ratio: float, what: Any = None) -> None:
    """`big` (an account `ratio` times the size of `small`'s) grew no faster than the account did."""
    limit = GROWTH * ratio * small + JITTER
    assert big <= limit, (what, f"{small:.3f} s for the small account, {big:.3f} s for the big one, "
                                f"at most {limit:.3f} s allowed for {ratio:g} times the buckets")
