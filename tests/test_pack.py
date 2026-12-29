"""B4: what ships with the package: licence files, the check before each save, CI, release off."""

import hashlib
import re
import tomllib
from pathlib import Path

from tidewater_toolkit import deb, precheck, release
from conftest import governance_word_problems

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
LICENCE_ID = "FSL-1.1-ALv2"
# The text of https://fsl.software as fetched on 2026-12-28, with its own places for the year and the owner.
PUBLISHED = "36b6082235c0a2105174927fc57cc6ae9c41f45a08af2bdcaee18a8dace56177"


def test_the_licence_is_the_published_text_but_for_year_and_owner():
    text = (ROOT / "LICENSE").read_text(encoding="utf-8")
    template = re.sub(r"^Copyright 2026 .+$", "Copyright ${year} ${licensor name}", text, count=1, flags=re.M)
    assert hashlib.sha256(template.encode()).hexdigest() == PUBLISHED


def test_the_package_the_image_and_the_notice_say_the_same_licence():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert project["license"] == LICENCE_ID and project["license-files"] == ["LICENSE", "NOTICE"]
    assert f'image.licenses="{LICENCE_ID}"' in (ROOT / "Dockerfile").read_text()
    owner = deb.OWNER_LINE.search((ROOT / "LICENSE").read_text(encoding="utf-8"))[0]
    notice = (ROOT / "NOTICE").read_text(encoding="utf-8")
    assert deb.NO_OWNER not in owner and owner in notice.splitlines() and LICENCE_ID in notice


def test_every_file_git_would_save_is_free_of_private_details_and_secrets():
    files = precheck.files_in(ROOT)
    assert len(files) >= 30
    assert precheck.problems(files) == []


def test_docs_name_no_governance_concept(tmp_path):
    docs = [ROOT / "README.md", ROOT / "DEMO.md", ROOT / "CHANGELOG.md", *sorted((ROOT / "examples").rglob("*.sh")),
            *sorted(WORKFLOWS.glob("*.yml")), ROOT / "scripts" / "check.sh"]
    assert all(d.exists() for d in docs)
    assert governance_word_problems(docs, tmp_path) == []


def test_ci_runs_the_check_and_pins_its_actions():
    ci = (WORKFLOWS / "ci.yml").read_text()
    assert "scripts/check.sh" in ci and "persist-credentials: false" in ci
    for wf in WORKFLOWS.glob("*.yml"):
        for use in re.findall(r"uses: (\S+)", wf.read_text()):
            assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", use), f"{wf.name}: pin {use} by its commit"


def test_release_stays_off():
    rel = (WORKFLOWS / "release.yml").read_text()
    on = rel.split("\non:", 1)[1].split("\npermissions:", 1)[0]
    assert on.strip() == 'push:\n    tags: ["v*"]'
    assert 'test "v$version" = "$GITHUB_REF_NAME"' in rel
    assert rel.index("uv tool install dist/*.whl") < rel.index("uv publish")
    assert "if: ${{ vars.RELEASE_ENABLED == 'true' }}" in rel
    assert "scripts/check.sh" in rel


def test_check_script_and_hook_are_executable():
    for p in (ROOT / "scripts" / "check.sh", ROOT / "hooks" / "pre-commit"):
        assert p.stat().st_mode & 0o111


def test_a_save_runs_the_quick_check_and_ci_and_releases_the_full_one():
    """All tests run before a release, not at every change, so a save takes seconds. The private-details check is in both."""
    assert "scripts/check.sh\" --quick" in (ROOT / "hooks" / "pre-commit").read_text()
    for wf in WORKFLOWS.glob("*.yml"):
        assert "--quick" not in wf.read_text(), wf.name
    script = (ROOT / "scripts" / "check.sh").read_text()
    assert "uv run --group dev pytest -q" in script
    assert script.rstrip().endswith("esac\nuv run python -m tidewater_toolkit.precheck .")


KIT = "tidewater-toolkit"


def test_the_toolkit_is_pinned_by_a_version_range():
    """Release plan section 2.2: a range with both ends, the same one everywhere, and no commit in pyproject.toml."""
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    [need] = [d for d in project["project"]["dependencies"] if d.startswith(KIT)]
    assert re.fullmatch(KIT + r">=\d+\.\d+(\.\d+)?,<\d+\.\d+(\.\d+)?", need)
    source = project["tool"]["uv"]["sources"][KIT]
    assert source["git"].startswith("https://") and set(source) == {"git"}
    lines = (ROOT / "constraints.txt").read_text().splitlines()
    assert [x for x in lines if x and not x.startswith("#")] == [need]


def test_the_locked_toolkit_is_in_the_range_and_named_by_commit():
    """uv does not check the range on a Git source, so this does. The image is built from the locked commit."""
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    [need] = [d for d in project["dependencies"] if d.startswith(KIT)]
    kit = next(p for p in tomllib.loads((ROOT / "uv.lock").read_text())["package"] if p["name"] == KIT)
    assert re.fullmatch("[0-9a-f]{40}", kit["source"]["git"].partition("#")[2])
    candidate = {"contract": "v1", "parts": {"tidewater-console": "0.1.0", KIT: kit["version"],
                                              project["name"]: project["version"]},
                 "requires": {"tidewater-console": {"contracts": ["v1"]},
                              project["name"]: {"contract": "v1", "toolkit": need.removeprefix(KIT)}}}
    release.check_set(candidate)


def test_the_changelog_is_written_for_users(capsys, monkeypatch):
    """What tw-release takes: Breaking, Added or Fixed, a bullet per change, no job names or test counts."""
    log = (ROOT / "CHANGELOG.md").read_text()
    assert "in" "let" not in log.lower()
    notes = log.split("\n## Unreleased\n", 1)[1].split("\n## ", 1)[0]
    if not notes.strip():   # just after a release
        return
    monkeypatch.chdir(ROOT)
    release.main(["plan"])
    assert "Dry run. No changes." in capsys.readouterr().out


def test_desktop_ci_installs_and_replays_the_offline_demo():
    ci = (WORKFLOWS / "ci.yml").read_text()
    for runner in ("macos-latest", "windows-latest"):
        assert runner in ci
    # The wheel just built, with the toolkit commit uv.lock names (`uv tool install .` reads no lock).
    assert "uv tool install -c constraints.txt --with" in ci and "dist/*.whl" in ci and "tw-s3 --version" in ci
    assert "tidewater-toolkit.git@$rev" in ci and "uv.lock" in ci
    assert "test_demo_prints_what_demo_md_shows" in ci and "test_sample_wheel.py" in ci


# ------------------------------------------------------------------ the README that goes into the package

# pyproject's readme becomes the package's own description (METADATA), read where there is no repository around it. So it
# has no link to a file beside it and no github.com address of a repository people outside cannot open. Only the README
# is read here: the update addresses in the code are not its business. PUBLIC_REPOS: "owner/name", in small letters, of a
# repository anyone can open; none today.
PUBLIC_REPOS: frozenset[str] = frozenset()
_FENCE = re.compile(r"^(```|~~~).*?^\1", re.M | re.S)
_LINK = re.compile(r"!?\[[^\]]*\]\(\s*<?([^)\s>]+)")
_REF = re.compile(r"^\s*\[[^\]]+\]:\s*(\S+)", re.M)
_TAG = re.compile(r"<(?:img|a)\b[^>]*\b(?:src|href)=[\"']([^\"']+)", re.I)
_ELSEWHERE = re.compile(r"^(?:[a-z][a-z0-9+.-]*:|//)", re.I)
_REPO = re.compile(r"github\.com[/:]([\w.-]+/[\w.-]+)", re.I)


def _slug(heading: str) -> str:
    text = re.sub(r"`|\*|_(?=\w)|(?<=\w)_", "", heading.strip().lower())
    return re.sub(r"[^\w\- ]", "", text).replace(" ", "-")


def packaged_readme_problems(text: str, public: frozenset[str] = PUBLIC_REPOS) -> list[str]:
    """Links in the prose (a fenced block or inline code only shows link syntax); repository addresses anywhere."""
    no_fences = _FENCE.sub("", text)
    prose = re.sub(r"`[^`\n]+`", "", no_fences)
    parts = set()
    for line in no_fences.splitlines():
        if m := re.match(r"#{1,6}\s+(.*?)\s*#*\s*$", line):
            parts.add(_slug(m.group(1)))
    out = []
    for target in _LINK.findall(prose) + _REF.findall(prose) + _TAG.findall(prose):
        if target.startswith("#"):
            if target[1:].lower() not in parts:
                out.append(f"a link to a part that is not there: {target}")
        elif not _ELSEWHERE.match(target):
            out.append(f"a relative link: {target}")
    for repo in _REPO.findall(text):
        if repo.lower().removesuffix(".git").rstrip(".") not in public:
            out.append(f"a repository people outside cannot open: {repo}")
    return out


def test_the_packaged_readme_has_no_relative_link_and_no_private_repository():
    readme = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["readme"]
    assert readme == "README.md"
    # The README's own picture is a file of the repository. The Debian package has a short text in place of the README
    # (the toolkit's clean-up), so nobody meets that link there; any other relative link is a fault.
    picture = "a relative link: docs/images/readme/overview.png"
    assert [p for p in packaged_readme_problems((ROOT / readme).read_text(encoding="utf-8")) if p != picture] == []


def test_the_packaged_readme_check_would_catch_each_kind():
    bad = ("# One part\n\n[guide](docs/guide.md) ![picture](docs/pictures/a.png) [up](../README.md#one-part) [gone](#no-such-part)\n"
           "[fine](#one-part) [web](https://example.com/docs/guide.md) `[syntax](docs/only-shown.md)`\n"
           "[later]: scripts/check.sh\n<img src=\"docs/b.png\">\n"
           "```\ngit clone https://github.com/someone/closed-thing.git\n[in a block](docs/c.md)\n```\n"
           "Releases: https://github.com/someone/open-thing/releases\n")
    assert packaged_readme_problems(bad, frozenset({"someone/open-thing"})) == [
        "a relative link: docs/guide.md", "a relative link: docs/pictures/a.png", "a relative link: ../README.md#one-part",
        "a link to a part that is not there: #no-such-part", "a relative link: scripts/check.sh", "a relative link: docs/b.png",
        "a repository people outside cannot open: someone/closed-thing.git"]
    assert len(packaged_readme_problems(bad)) == 8
