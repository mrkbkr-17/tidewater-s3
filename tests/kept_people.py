"""Made-up people of an Identity Center list for the tests, made by the product's own code. No test in here."""

from __future__ import annotations

from typing import Any

from tidewater_s3 import directory as D


def who(sign_in: str) -> str:
    """What a person's row in Who on Give access stands for."""
    return f"user/{D.fingerprint(sign_in)}"


def kept(*people: tuple[str, str], groups: dict[str, str] | None = None, **more: Any) -> dict[str, Any]:
    """The kept list for (display name, sign-in name) pairs, in the order given."""
    class Ids:
        def get_paginator(self, name: str) -> Any:
            users = [{"DisplayName": n, "UserName": u, "UserId": f"id-of-{u}"} for n, u in people]
            pages = [{"Users": users}] if name == "list_users" else [{"Groups": []}]
            return type("Pages", (), {"paginate": lambda self, **kw: pages})()
    return {**D.read_identity_center(lambda service: Ids(), "d-1234567890"), "groups": groups or {}, **more}
