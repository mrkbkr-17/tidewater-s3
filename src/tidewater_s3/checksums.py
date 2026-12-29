"""The checksums S3 keeps for a file, in any of its ten algorithms: reading one from S3's answer, working out a file's own, and
saying both in plain words.

A checksum is of the whole file or of its parts (S3's FULL_OBJECT and COMPOSITE). One of parts is worked out from the parts' own
checksums, so the same bytes sent in other parts have another one; only the size of the parts makes the two comparable.

Python itself works out SHA, MD5 and CRC32 fast. CRC32C and CRC64NVME (what S3 adds by itself to a file sent without one) are
worked out here byte by byte, so only for files up to SLOW_MAX. The XXHash ones are shown and kept, never compared.
"""

from __future__ import annotations

import base64
import hashlib
import zlib
from functools import lru_cache
from typing import Any, BinaryIO, Callable, NamedTuple

NAMES = {"SHA256": "SHA-256", "SHA512": "SHA-512", "SHA1": "SHA-1", "MD5": "MD5", "CRC32": "CRC32", "CRC32C": "CRC32C",
         "CRC64NVME": "CRC64NVME", "XXHASH64": "XXHash64", "XXHASH3": "XXHash3", "XXHASH128": "XXHash128"}
WHOLE_CRCS = ("CRC32", "CRC32C", "CRC64NVME")       # a file sent in parts can have one of these of the whole file
SLOW = {"CRC32C": (0x82F63B78, 4), "CRC64NVME": (0x9A6C9329AC4BC9B5, 8)}     # polynomial (reflected) and bytes
SLOW_MAX = 16 * 1024 * 1024         # a second or two of work
CHUNK = 1024 * 1024
NOT_READ = "ChecksumNotRead"        # put in a HeadObject answer when S3 refused to tell the checksum only


class Kept(NamedTuple):
    """A checksum S3 keeps. parts: it is of the file's parts, not of the whole file."""
    algorithm: str
    value: str
    parts: bool

    @property
    def name(self) -> str:
        """The algorithm as people write it."""
        return NAMES.get(self.algorithm, self.algorithm)


def field(algorithm: str) -> str:
    """The name S3's answers have for this algorithm's checksum."""
    return "Checksum" + algorithm


def kept(answer: dict[str, Any]) -> Kept | None:
    """The checksum in S3's answer; None when it has none. SHA-256 first, should there ever be two."""
    for algorithm in NAMES:
        if value := answer.get(field(algorithm)):
            return Kept(algorithm, value, _of_parts(answer, algorithm, value))
    return None


def _of_parts(answer: dict[str, Any], algorithm: str, value: str) -> bool:
    if algorithm == "CRC64NVME":        # always of the whole file
        return False
    if "-" in value or answer.get("ChecksumType"):
        return "-" in value or answer["ChecksumType"] == "COMPOSITE"
    return "-" in (answer.get("ETag") or "")


class _Crc32:
    def __init__(self) -> None:
        self._value = 0

    def update(self, data: bytes) -> None:
        self._value = zlib.crc32(data, self._value)

    def digest(self) -> bytes:
        return self._value.to_bytes(4, "big")


@lru_cache
def _table(polynomial: int) -> tuple[int, ...]:
    out = []
    for value in range(256):
        for _ in range(8):
            value = value >> 1 ^ (polynomial if value & 1 else 0)
        out.append(value)
    return tuple(out)


class _SlowCrc:
    def __init__(self, algorithm: str) -> None:
        polynomial, self._size = SLOW[algorithm]
        self._table, self._all = _table(polynomial), (1 << 8 * self._size) - 1
        self._value = self._all

    def update(self, data: bytes) -> None:
        value, table = self._value, self._table
        for byte in data:
            value = table[(value ^ byte) & 255] ^ value >> 8
        self._value = value

    def digest(self) -> bytes:
        return (self._value ^ self._all).to_bytes(self._size, "big")


_FAST: dict[str, Callable[[], Any]] = {
    "SHA256": hashlib.sha256, "SHA512": hashlib.sha512, "SHA1": lambda: hashlib.sha1(usedforsecurity=False),
    "MD5": lambda: hashlib.md5(usedforsecurity=False), "CRC32": _Crc32}


def works_out(algorithm: str, length: int) -> bool:
    """Whether the checksum of a file this long can be worked out here."""
    return algorithm in _FAST or algorithm in SLOW and length <= SLOW_MAX


def _new(algorithm: str) -> Any:
    return _FAST[algorithm]() if algorithm in _FAST else _SlowCrc(algorithm)


def digest(algorithm: str, data: bytes) -> bytes:
    """The checksum of these bytes."""
    made = _new(algorithm)
    made.update(data)
    return made.digest()


def read(algorithm: str, f: BinaryIO, length: int) -> bytes:
    """The checksum of the next length bytes of an open file."""
    made = _new(algorithm)
    while length and (chunk := f.read(min(CHUNK, length))):
        made.update(chunk)
        length -= len(chunk)
    return made.digest()


def text(made: bytes) -> str:
    """A checksum as S3 writes it, in base64."""
    return base64.b64encode(made).decode()


def of_parts(algorithm: str, digests: list[bytes]) -> str:
    """What S3 keeps for a file in parts (its "composite" checksum): that of the parts' own, and how many."""
    return f"{text(digest(algorithm, b''.join(digests)))}-{len(digests)}"


def differs_from_parts(algorithm: str, value: str, parts: list[str]) -> bool:
    """Whether a checksum S3 keeps for a file in parts is known not to be that of these parts' checksums."""
    if "-" not in value or not works_out(algorithm, 0):
        return False
    try:
        digests = [base64.b64decode(p, validate=True) for p in parts]
    except ValueError:
        return False
    size = len(_new(algorithm).digest())
    return all(len(d) == size for d in digests) and value != of_parts(algorithm, digests)


def same_copy(source: Kept | None, made: Kept | None, parts: list[str]) -> bool:
    """Whether a file is surely the copy of source put together from parts with these checksums. False when it cannot be told."""
    if made is None:
        return False
    if made.parts:
        try:
            digests = [base64.b64decode(p, validate=True) for p in parts]
        except ValueError:
            return False
        return works_out(made.algorithm, 0) and all(digests) and made.value == of_parts(made.algorithm, digests)
    return source is not None and not source.parts and (source.algorithm, source.value) == (made.algorithm, made.value)


def for_copy(source: Kept | None) -> dict[str, str]:
    """What to ask of S3 so that a copy in parts keeps its source's algorithm, and one of the whole file where the source has
    that and S3 can. A source without a checksum gets a SHA-256."""
    if source is None:
        return {"ChecksumAlgorithm": "SHA256"}
    if source.algorithm in WHOLE_CRCS:
        return {"ChecksumAlgorithm": source.algorithm, "ChecksumType": "COMPOSITE" if source.parts else "FULL_OBJECT"}
    return {"ChecksumAlgorithm": source.algorithm}


def copy_differs(source: Kept | None, made: Kept | None, parts: list[str]) -> str:
    """Why a finished copy is known not to be its source, or "". parts: the checksums S3 gave for the parts it copied, none for
    a copy in one go. In parts only the CRC ones can be of the whole file, also where S3's answer does not say which it is."""
    if made is None:
        return ""
    if made.parts or parts and made.algorithm not in WHOLE_CRCS:
        return (f"the {made.name} it keeps is not that of the parts it copied"
                if differs_from_parts(made.algorithm, made.value, parts) else "")
    if source and not source.parts and source.algorithm == made.algorithm and source.value != made.value:
        return f"the {made.name} it keeps is not the one of the version it copied"
    return ""


# ---------------------------------------------------------------------------------------------------- shown

def shown(answer: dict[str, Any]) -> dict[str, Any] | None:
    """For --json: {algorithm, value, of}, all null when S3 keeps no checksum; None when S3 would not tell."""
    if answer.get(NOT_READ):
        return None
    return as_doc(kept(answer)) or {"algorithm": None, "value": None, "of": None}


def as_doc(found: Kept | None) -> dict[str, Any] | None:
    """A checksum for --json; None when there is none."""
    return found and {"algorithm": found.algorithm, "value": found.value, "of": "parts" if found.parts else "whole"}


def words(doc: dict[str, Any] | None, ssec: bool = False) -> str:
    """One file's checksum in a listing. ssec: the file is encrypted with its uploader's key, so S3 did not describe it."""
    if doc is None:
        return ("checksum not read (S3 describes the file only with its uploader's key)" if ssec else
                "checksum not read (your sign-in may not read this file, its KMS key cannot be used, or the file is gone)")
    if not doc["algorithm"]:
        return "no checksum in S3"
    of = "of its parts" if doc["of"] == "parts" else "of the whole file"
    return f"{NAMES.get(doc['algorithm'], doc['algorithm'])} {doc['value']} {of}"


def explained(docs: list[dict[str, Any] | None]) -> list[str]:
    """Lines under a listing: what the checksums in it can be compared with."""
    if not any(d and d["of"] == "parts" for d in docs):
        return []
    return ["A checksum of parts is worked out from the parts' own checksums, not from the whole file: the same file sent or copied "
            "in other parts has another one, so two that differ do not mean that the files do."]


def not_compared(doc: dict[str, Any] | None) -> str:
    """Why a download was checked by its length only."""
    if doc is None:
        return "S3 gave no checksum to compare"
    name = NAMES.get(doc["algorithm"], doc["algorithm"])
    if doc["algorithm"] in SLOW and doc["of"] == "whole":
        return (f"S3 keeps a {name}, which tw-s3 works out only for files up to {SLOW_MAX // 1024 ** 2} MB, so the content was "
                "not compared")
    if not works_out(doc["algorithm"], 0):
        return f"S3 keeps an {name}, which tw-s3 cannot work out, so the content was not compared"
    return f"the {name} S3 keeps is of the file's parts, and S3 did not say how large they are, so the content was not compared"
