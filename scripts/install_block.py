#!/usr/bin/env python3
"""Writes and checks install-block.json: the `install` block of the console's tools list for one release.

    scripts/install_block.py OUT_FILE REPO TAG ASSET SHA256 IMAGE PORT
    scripts/install_block.py --check FILE [VERSION]

Called by scripts/build-image.sh after the image is saved (it writes, then checks what it wrote). Standard
library only (it runs outside the project's environment). Refuses, in plain words and before writing
anything, a block the console's tools list would refuse (tidewater-console, catalog.py and docs/install.md,
"The tools list's install block"): repo owner/name (the name not . or ..), tag and asset plain names,
sha256 64 lowercase hex characters, image name:tag with no empty part, port a whole number 1024-65535,
undo at most 200 characters. The tag, the image's tag and the asset (IMAGE_NAME-VERSION-image.tar, as
build-image.sh names it) must all be one release. The plug-in id is s3, the id the container answers as
(image.py, container_env).

--check reads a written block back (a release's install-block.json, before it goes in the tools list):
a missing or unreadable file, text that is not JSON, a block of the wrong shape, a missing, extra or
wrong part, or (with VERSION) another release is named in plain words and exits 1.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any, Sequence

PLUGIN_ID = "s3"
CLOUD = "aws"
UNDO = ("Unplug stops the tool. Its setup left the role tidewater-buckets and the user "
        "tidewater-s3-runner (with one key) in IAM: delete them there to remove them.")
REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
SHA256 = re.compile(r"[0-9a-f]{64}")
IMAGE = re.compile(r"[a-z0-9][a-z0-9._/-]{0,99}:[A-Za-z0-9._-]{1,60}")
PORT = re.compile(r"[0-9]{1,5}")
KEYS = ("repo", "tag", "asset", "sha256", "image", "port", "cloud", "plugin_id", "undo")
USAGE = ("usage: install_block.py OUT_FILE REPO TAG ASSET SHA256 IMAGE PORT\n"
         "       install_block.py --check FILE [VERSION]")


class BlockRefused(ValueError):
    """What is wrong with the block, in plain words."""


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def block(repo: str, tag: str, asset: str, sha256: str, image: str, port: str | int) -> dict[str, Any]:
    """The install block, checked as the console's tools list checks it."""
    if not REPO.fullmatch(_text(repo)) or repo.split("/")[1] in (".", ".."):
        raise BlockRefused(f"the repository must be owner/name, not {repo!r}")
    if not NAME.fullmatch(_text(tag)) or not tag.startswith("v") or len(tag) < 2:
        raise BlockRefused(f"the tag must be the release tag, like v0.6.0, not {tag!r}")
    if not NAME.fullmatch(_text(asset)):
        raise BlockRefused(f"the asset must be a plain file name, not {asset!r}")
    if not SHA256.fullmatch(_text(sha256)):
        raise BlockRefused("the sha256 must be 64 lowercase hex characters")
    if not IMAGE.fullmatch(_text(image)) or any(not part for part in image.split(":")[0].split("/")):
        raise BlockRefused(f"the image must be name:tag, not {image!r}")
    version = tag.removeprefix("v")
    name, _, image_tag = image.rpartition(":")
    if image_tag != version or asset != f"{name.rsplit('/', 1)[-1]}-{version}-image.tar":
        raise BlockRefused(f"the image {image!r} and asset {asset!r} are not the release {tag!r}")
    if isinstance(port, bool) or not (isinstance(port, int) or PORT.fullmatch(_text(port))):
        raise BlockRefused(f"the port must be a whole number, not {port!r}")
    number = int(port)
    if not 1024 <= number <= 65535:
        raise BlockRefused(f"the port must be 1024 to 65535, not {port}")
    return {"repo": repo, "tag": tag, "asset": asset, "sha256": sha256, "image": image, "port": number,
            "cloud": CLOUD, "plugin_id": PLUGIN_ID, "undo": UNDO}


def write_block(path: str | Path, doc: dict[str, Any]) -> Path:
    """Writes the block whole or not at all (a temporary file in the same folder, then renamed over)."""
    out = Path(path)
    if out.is_dir():
        raise BlockRefused(f"{out} is a folder, not a file")
    if not out.parent.is_dir():
        raise BlockRefused(f"the folder {out.parent} does not exist")
    try:
        fd, tmp = tempfile.mkstemp(dir=out.parent, prefix=".install-block-", suffix=".tmp")
    except OSError as e:
        raise BlockRefused(f"cannot write in {out.parent} ({e.strerror or e})") from None
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps({"install": doc}, indent=2) + "\n")
        os.chmod(tmp, 0o644)
        os.replace(tmp, out)
    except OSError as e:
        Path(tmp).unlink(missing_ok=True)
        raise BlockRefused(f"cannot write {out} ({e.strerror or e})") from None
    return out


def read_block(path: str | Path, version: str | None = None) -> dict[str, Any]:
    """A written install-block.json, read back and checked; BlockRefused names the first thing wrong."""
    src = Path(path)
    if not src.exists():
        raise BlockRefused(f"{src} does not exist")
    if src.is_dir():
        raise BlockRefused(f"{src} is a folder, not a file")
    try:
        text = src.read_bytes().decode("utf-8")
    except OSError as e:
        raise BlockRefused(f"cannot read {src} ({e.strerror or e})") from None
    except UnicodeDecodeError:
        raise BlockRefused(f"{src} is not UTF-8 text") from None
    try:
        doc = json.loads(text)
    except ValueError as e:
        raise BlockRefused(f"{src} is not JSON (line {getattr(e, 'lineno', '?')})") from None
    if not isinstance(doc, dict) or set(doc) != {"install"} or not isinstance(doc["install"], dict):
        raise BlockRefused(f'{src} must hold one object, {{"install": {{...}}}}')
    raw = doc["install"]
    missing = [k for k in KEYS if k not in raw]
    extra = sorted(str(k) for k in raw if k not in KEYS)
    if missing:
        raise BlockRefused(f"the block has no {', '.join(missing)}")
    if extra:
        raise BlockRefused(f"the block has parts the tools list does not take: {', '.join(extra)}")
    if not isinstance(raw["port"], int) or isinstance(raw["port"], bool):
        raise BlockRefused(f"the port must be a whole number, not {raw['port']!r}")
    good = block(raw["repo"], raw["tag"], raw["asset"], raw["sha256"], raw["image"], raw["port"])
    if raw["cloud"] != CLOUD:
        raise BlockRefused(f"the cloud must be {CLOUD!r}, not {raw['cloud']!r}")
    if raw["plugin_id"] != PLUGIN_ID:
        raise BlockRefused(f"the plug-in id must be {PLUGIN_ID!r}, not {raw['plugin_id']!r}")
    if not isinstance(raw["undo"], str) or not raw["undo"].strip() or len(raw["undo"]) > 200:
        raise BlockRefused("the undo must be text of 1 to 200 characters")
    if version is not None and raw["tag"] != f"v{version.removeprefix('v')}":
        raise BlockRefused(f"the block is the release {raw['tag']!r}, not v{version.removeprefix('v')}")
    return {**good, "undo": raw["undo"]}


def main(argv: Sequence[str] | None = None) -> int:
    """Write an install block from its six values, or with --check say whether one is good. Exit 0, 1 (refused) or 2 (usage)."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["--check"] and len(args) in (2, 3):
        try:
            doc = read_block(args[1], args[2] if len(args) == 3 else None)
        except BlockRefused as e:
            print(f"install block not good: {e}", file=sys.stderr)
            return 1
        print(f"install block good: {doc['image']} from {doc['repo']} {doc['tag']}, port {doc['port']}")
        return 0
    if len(args) != 7 or args[0].startswith("-"):
        print(USAGE, file=sys.stderr)
        return 2
    try:
        write_block(args[0], block(*args[1:]))
    except BlockRefused as e:
        print(f"install block not written: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
