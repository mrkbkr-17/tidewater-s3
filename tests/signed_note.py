"""The console's signed note with one role for this tool, as its docs/console-plugins.md (note 2026-12-24) writes it. The
toolkit's own console_header sends no "team", which this tool refuses."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any, Iterable

from tidewater_toolkit.serve import PERSON_HEADER
from tidewater_toolkit.testing import SECRET

LEFT_OUT = object()


def signed(claims: dict[str, Any], secret: str = SECRET) -> dict[str, str]:
    """Any payload, signed right: a field set to LEFT_OUT is not sent."""
    sent = json.dumps({k: v for k, v in claims.items() if v is not LEFT_OUT}).encode()
    part = base64.urlsafe_b64encode(sent).rstrip(b"=").decode()
    sign = hmac.new(secret.encode(), f"v1.{part}".encode(), hashlib.sha256).digest()
    return {PERSON_HEADER: f"v1.{part}.{base64.urlsafe_b64encode(sign).rstrip(b'=').decode()}"}


def console_header(secret: str = SECRET, person: str = "pat", roles: Iterable[str] = ("admin",), audience: str = "",
                   seconds: int = 120, now: float | None = None) -> dict[str, str]:
    """The note for one person, as the toolkit's console_header but with "team" true for an admin."""
    roles, now = list(roles), time.time() if now is None else now
    return signed({"sub": person, "name": person.title(), "roles": roles, "team": roles == ["admin"], "aud": audience,
                   "iat": int(now), "exp": int(now) + seconds}, secret)
