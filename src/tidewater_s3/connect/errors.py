"""What connect refuses, in plain words for the page."""
from __future__ import annotations


class ConnectError(ValueError):
    """One plain sentence for the person. Never holds the value that was refused: it may be a key.
    clear: the page empties its box (the value looked like an access key)."""

    def __init__(self, words: str, clear: bool = False) -> None:
        super().__init__(words)
        self.clear = clear
