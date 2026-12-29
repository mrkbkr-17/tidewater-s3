"""How the name of a high-speed bucket (S3 Express One Zone, a "directory bucket") is told from any other.

AWS ends the name of every one of them with the same letters and lets no other bucket end so. A module of its own that
loads nothing, so that every part can ask here.
"""

from __future__ import annotations

EXPRESS_END = "--x-s3"


def is_express(name: str) -> bool:
    """Whether this is the name of a high-speed bucket."""
    return name.endswith(EXPRESS_END)
