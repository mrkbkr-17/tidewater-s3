"""Docs stay whole: links and images resolve, and every tw-s3 command shown exists.

Offline: reads README.md, DEMO.md and docs/**/*.md, and asks the CLI for its own help (no AWS).
Links to the web are not fetched. A file that stayed in another repo is named in plain text, not linked.
"""

import contextlib
import io
import re
from pathlib import Path

import pytest

from tidewater_s3.cli import main

ROOT = Path(__file__).resolve().parents[1]
DOCS = [ROOT / "README.md", ROOT / "DEMO.md", *sorted((ROOT / "docs").rglob("*.md"))]
FENCE = re.compile(r"^(\x60\x60\x60|~~~).*?^\1", re.M | re.S)
LINK = re.compile(r"!?\[[^\]]*\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
REF = re.compile(r"^\s*\[[^\]]+\]:\s*(\S+)", re.M)
IMG = re.compile(r"<img\b[^>]*\bsrc=[\"']([^\"']+)", re.I)
EXTERNAL = re.compile(r"^(?:[a-z][a-z0-9+.-]*:|//)", re.I)


def _prose(text: str) -> str:
    """Text without fenced code blocks or inline code, where link syntax is only an example."""
    return re.sub(r"\x60[^\x60\n]+\x60", "", FENCE.sub("", text))


def _slug(heading: str) -> str:
    """GitHub's anchor for a heading."""
    text = re.sub(r"\x60|\*|_(?=\w)|(?<=\w)_", "", heading.strip().lower())
    return re.sub(r"[^\w\- ]", "", text).replace(" ", "-")


def _anchors(path: Path) -> set[str]:
    seen: dict[str, int] = {}
    out = set()
    for line in FENCE.sub("", path.read_text()).splitlines():
        if m := re.match(r"#{1,6}\s+(.*?)\s*#*\s*$", line):
            slug = _slug(m.group(1))
            n = seen.get(slug, 0)
            seen[slug] = n + 1
            out.add(slug if n == 0 else f"{slug}-{n}")
    out |= set(re.findall(r"<a\s+(?:name|id)=[\"']([^\"']+)", path.read_text()))
    return out


def broken_links(path: Path) -> list[str]:
    text = _prose(path.read_text())
    targets = LINK.findall(text) + REF.findall(text) + IMG.findall(text)
    problems = []
    for target in targets:
        if EXTERNAL.match(target):
            continue
        name, _, fragment = target.partition("#")
        dest = (path.parent / name).resolve() if name else path
        if not dest.exists():
            problems.append(f"{path.relative_to(ROOT)}: {target} (no such file)")
        elif not dest.is_relative_to(ROOT):
            problems.append(f"{path.relative_to(ROOT)}: {target} (outside this repo)")
        elif fragment and dest.suffix == ".md" and fragment.lower() not in _anchors(dest):
            problems.append(f"{path.relative_to(ROOT)}: {target} (no such heading)")
    return problems


def test_links_and_images_resolve():
    problems = [p for doc in DOCS for p in broken_links(doc)]
    assert not problems, "\n".join(problems)


def test_checker_catches_breakage(tmp_path, monkeypatch):
    monkeypatch.setattr(__import__(__name__), "ROOT", tmp_path)
    (tmp_path / "there.md").write_text("# A heading\n")
    doc = tmp_path / "doc.md"
    doc.write_text(
        "[ok](there.md#a-heading) [web](https://example.com) \x60[code](nowhere.md)\x60\n"
        "[gone](missing.md) ![pic](images/none.png) [bad](there.md#nope)\n"
        "\x60\x60\x60\n[in a fence](nowhere.md)\n\x60\x60\x60\n"
    )
    found = broken_links(doc)
    assert [p.split(": ")[1] for p in found] == [
        "missing.md (no such file)",
        "images/none.png (no such file)",
        "there.md#nope (no such heading)",
    ]


def _help(*args: str) -> str:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), pytest.raises(SystemExit):
        main([*args, "--help"])
    return out.getvalue()


def _shown_commands(text: str) -> list[str]:
    """tw-s3 command lines in code blocks and inline code."""
    chunks = [m.group(0) for m in FENCE.finditer(text)] + re.findall(r"\x60(tw-s3 [^\x60]+)\x60", text)
    lines = []
    for chunk in chunks:
        for line in chunk.replace("\\\n", " ").splitlines():
            for part in re.split(r"&&|\|\||;|\|", line):
                if m := re.search(r"(?:^|[\s(])(tw-s3\s+[a-z].*)", part):
                    lines.append(m.group(1).strip())
    return lines


def test_shown_commands_exist(monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    names = set(re.findall(r"^    (\S+)\s{2,}\S", _help().split("COMMAND\n", 1)[1], re.M))
    assert "new" in names and "check" in names
    problems, helps = [], {}
    for doc in (ROOT / "README.md", ROOT / "DEMO.md"):
        for line in _shown_commands(doc.read_text()):
            name, *rest = line.split()[1:]
            if name not in names:
                problems.append(f"{doc.name}: {line} (no command {name})")
                continue
            helps.setdefault(name, _help(name))
            for flag in re.findall(r"(?<![\w-])--[a-z][\w-]*", " ".join(rest)):
                if not re.search(rf"(?<![\w-]){re.escape(flag)}(?![\w-])", helps[name]):
                    problems.append(f"{doc.name}: {line} (tw-s3 {name} has no {flag})")
    assert not problems, "\n".join(problems)
