"""Tidewater S3: safe S3 buckets, previewed, created, read back and checked.

A small, standalone tool.
One recipe, three seams:

- build_plan(request, settings, account_id) -> Plan   (the exact AWS calls)
- apply_plan(plan, clients) -> ApplyResult           (make them, read back, prove it)
- check(clients, settings) -> CheckResult            (find managed buckets by tag, list differences)

and plans for buckets that exist: plan_change, plan_adopt, plan_fix, plan_delete (change.py).

These names are loaded when they are first used, not when the package is: `tw-s3 --version` and `tw-s3 --help` need
none of them, and loading them all took most of the time the command needed to start.
`from tidewater_s3 import build_plan` and `tidewater_s3.build_plan` work as before.
"""

from __future__ import annotations

import sys
from importlib import import_module
from types import ModuleType
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:   # for editors and type checkers; at run time each name is loaded on first use (below)
    from .apply import ApplyResult, apply_plan
    from .change import plan_adopt, plan_change, plan_delete, plan_fix
    from .check import CheckResult, check
    from .plan import Call, Plan, PlanError
    from .recipe import BucketRequest, PlanRefused, build_plan
    from .settings import Settings, load_settings

__all__ = [
    "ApplyResult", "BucketRequest", "Call", "CheckResult", "Plan", "PlanError", "PlanRefused", "Settings",
    "apply_plan", "build_plan", "check", "load_settings", "plan_adopt", "plan_change", "plan_delete", "plan_fix",
]
__version__ = "0.8.0"

# name -> the module it comes from
_FROM = {
    "ApplyResult": "apply", "apply_plan": "apply",
    "plan_adopt": "change", "plan_change": "change", "plan_delete": "change", "plan_fix": "change",
    "CheckResult": "check", "check": "check",
    "Call": "plan", "Plan": "plan", "PlanError": "plan",
    "BucketRequest": "recipe", "PlanRefused": "recipe", "build_plan": "recipe",
    "Settings": "settings", "load_settings": "settings",
}


def __getattr__(name: str) -> Any:
    if name in _FROM:
        value = getattr(import_module(f".{_FROM[name]}", __name__), name)
        globals()[name] = value     # asked once
        return value
    if not name.startswith("_"):
        # tidewater_s3.apply, tidewater_s3.files: a module of the package, which was here before as soon as the
        # package was loaded. Python keeps it here itself once it is loaded.
        try:
            return import_module(f".{name}", __name__)
        except ModuleNotFoundError as e:
            if e.name != f"{__name__}.{name}":    # the module is there; something it needs is not
                raise
    raise AttributeError(name)


def __dir__() -> list[str]:
    return sorted({*globals(), *_FROM})


class _Package(ModuleType):
    """tidewater_s3.check is the function, as it always was, though the module check.py has the same name: Python puts a
    module here under its own name when it is loaded, and that must not take the function's place."""

    @property
    def check(self) -> Any:
        own = self.__dict__.get("_check")
        return own if own is not None else getattr(import_module(".check", __name__), "check")

    @check.setter
    def check(self, value: Any) -> None:
        if not isinstance(value, ModuleType):   # Python's own "here is the module check.py" is left out
            self.__dict__["_check"] = value

    @check.deleter
    def check(self) -> None:
        self.__dict__.pop("_check", None)


sys.modules[__name__].__class__ = _Package
