"""The Debian package of S3 (scripts/deb.py): built with the toolkit's clean-up, with the unit's stop time, and the tool runs without the
toolkit's helpers: every module loads, and the service answers every route. "list" asks the toolkit's search, and fails on a relative link
and a file list that is not true. The clean-up and the search have their own tests in the toolkit. Offline; no release package is built."""

from __future__ import annotations

import base64
import compileall
import gzip
import hashlib
import importlib.util
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import tidewater_toolkit
from test_sample_wheel import UV, _environment, _exe, _wheel, serve_and_call_every_route
from tidewater_toolkit import deb as kit_deb
from tidewater_toolkit.deb import tidy

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("s3_deb", ROOT / "scripts/deb.py")
deb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(deb)
SITE = Path(tidewater_toolkit.__file__).parent.parent
INSIDE = "opt/tidewater/s3/python/lib/python3.13/site-packages"


def package_folder(tmp: Path) -> Path:
    """The kit as tw-deb lays it out in the package folder: its files, the old name's aliases, its own list of files
    and commands, and the compiled copies."""
    site = tmp / "root" / INSIDE
    site.mkdir(parents=True)
    for name in ("tidewater_toolkit", "tidewater_kit", *(p.name for p in SITE.glob("tidewater_toolkit-*.dist-info"))):
        shutil.copytree(SITE / name, site / name, ignore=shutil.ignore_patterns("__pycache__"))
    assert compileall.compile_dir(site, quiet=2, force=True)
    return tmp / "root"


def files(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


def without_helpers(tmp: Path) -> Path:
    """The toolkit's modules as the package has them; its folder."""
    site = package_folder(tmp) / INSIDE
    for path in tidy.helpers(site):
        path.unlink()
    return site


@pytest.mark.parametrize("mode", [None, "hardlink"])
def test_the_build_cleans_up_and_gives_the_unit_its_stop_time(tmp_path, monkeypatch, mode):
    unit, asked = tmp_path / "root/usr/lib/systemd/system/tidewater-s3.service", []

    def last_step(tool, work):   # stands in for tw-deb's own: what does it find in the folder?
        asked.append(unit.read_text(encoding="utf-8"))

    def tw_deb(argv):            # stands in for tw-deb build: the folder is laid out, then its last step runs
        asked.append((argv, os.environ.get("UV_LINK_MODE")))
        kit_deb._finish(SimpleNamespace(), tmp_path)
        return 1                 # so that no console is looked for

    monkeypatch.delenv("UV_LINK_MODE", raising=False)
    if mode:
        monkeypatch.setenv("UV_LINK_MODE", mode)
    monkeypatch.setattr(kit_deb, "_finish", last_step)
    monkeypatch.setattr(kit_deb, "main", tw_deb)
    with pytest.raises(kit_deb.DebError, match="no systemd unit"):
        deb.main(["build"])
    kit_deb.stage(kit_deb.load(ROOT), ROOT, tmp_path / "root", 0, "1+try1")
    asked.clear()
    assert deb.main(["build", "--arch", "amd64"]) == 1
    assert asked[0] == (["build", "--arch", "amd64", "--tidy"], "copy") and "\nKillMode=mixed\nTimeoutStopSec=120\n" in asked[1]
    assert kit_deb._finish is last_step and os.environ.get("UV_LINK_MODE") == mode      # both put back afterwards
    docs = tmp_path / "root/usr/share/doc/tidewater-s3"
    logs = {p.name: gzip.decompress(p.read_bytes()).decode("utf-8") for p in docs.glob("changelog*")}
    assert set(logs) == {"changelog.Debian.gz", "changelog.gz"}
    for text in logs.values():      # the version, the one line and the date: no older entry
        head, line, signed = [row for row in text.splitlines() if row]
        assert head.startswith("tidewater-s3 (") and line == "  * First release." and signed.startswith(" -- ")


def test_tw_deb_still_has_the_step_the_rule_follows():
    """The locked kit: build() ends its layout with _finish(tool, work), and work/root is the package folder."""
    import inspect
    source = inspect.getsource(kit_deb.build)
    assert "_finish(tool, work)" in source and source.index("tidy.clean(") < source.index("_finish(tool, work)") < source.index('"package"')
    assert 'work / "root"' in source


def test_nothing_the_tool_runs_imports_the_helpers(tmp_path):
    """Every module of the tool loads from a kit without them, and none asks for them."""
    asks = re.compile(rf"tidewater_toolkit(?:\.| import .*\b)(?:{'|'.join(tidy.HELPERS)})\b")      # also inside a function
    assert not [p.name for p in (ROOT / "src").rglob("*.py") if asks.search(p.read_text(encoding="utf-8"))]
    kit = without_helpers(tmp_path)
    code = (
        "import importlib, pkgutil, sys\n"
        f"sys.path.insert(0, {str(kit)!r})\n"
        "import tidewater_toolkit, tidewater_s3\n"
        f"assert tidewater_toolkit.__file__.startswith({str(kit)!r}), tidewater_toolkit.__file__\n"
        "for m in pkgutil.walk_packages(tidewater_s3.__path__, 'tidewater_s3.'):\n"
        "    importlib.import_module(m.name)\n"
        "assert not [m for m in sys.modules if m.endswith(('.testing', '.release', '.precheck', '.private_names')) and m.startswith('tidewater')]\n"
        "for helper in ('testing', 'release', 'precheck', 'private_names'):\n"
        "    try:\n"
        "        importlib.import_module('tidewater_toolkit.' + helper)\n"
        "    except ModuleNotFoundError:\n"
        "        continue\n"
        "    raise SystemExit(helper + ' is still there')\n"
        "print(len([m for m in sys.modules if m.startswith('tidewater_s3')]))\n")
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, cwd=tmp_path)
    assert done.returncode == 0, done.stderr
    assert int(done.stdout) > 50


@pytest.mark.skipif(UV is None, reason="uv is needed to build the wheel")
def test_the_service_answers_every_route_without_the_helpers(tmp_path):
    """The pages, the forms, a plan, an apply and an answer, served by the installed wheel over a kit without them."""
    kit = without_helpers(tmp_path)
    env = _environment(tmp_path, _wheel(tmp_path), kit)
    probe = "import tidewater_toolkit as k, importlib.util as u; print(k.__file__); print(u.find_spec('tidewater_toolkit.testing'))"
    where, helper = subprocess.run([_exe(env, "python"), "-c", probe], check=True, capture_output=True, text=True,
                                   cwd=tmp_path).stdout.splitlines()
    assert where.startswith(str(kit)) and helper == "None"
    serve_and_call_every_route(env, tmp_path)


def record_sum(data: bytes) -> str:
    return "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode() + f",{len(data)}"


@pytest.fixture
def package(tmp_path, monkeypatch):
    """A small package file that list calls clean, and its folder: change that, then listed() packs and lists it again."""
    names = tmp_path / "names-kept-outside.txt"
    names.write_text("Kite Ledger\n", encoding="utf-8")
    monkeypatch.setenv("TIDEWATER_PRIVATE_NAMES", str(names))
    root = tmp_path / "root"
    site = root / f"opt/tidewater/s3/python/lib/python{sys.version_info[0]}.{sys.version_info[1]}/site-packages"
    texts = {"tidewater_toolkit/__init__.py": "", "tidewater_toolkit/plan.py": "X = 1\n",
             "tidewater_s3/__init__.py": "", "tidewater_s3/web.py": "from tidewater_toolkit import plan\n",
             "tidewater_s3-1.dist-info/METADATA": "Name: tidewater-s3\n\nSee [Install](#install) and [AWS's page](https://docs.aws.amazon.com/s3/).\n"}
    for name, text in texts.items():
        (site / name).parent.mkdir(parents=True, exist_ok=True)
        (site / name).write_text(text, encoding="utf-8")
    (site / "tidewater_toolkit-1.dist-info").mkdir()
    (site / "tidewater_toolkit-1.dist-info/RECORD").write_text(
        f"tidewater_toolkit/plan.py,{record_sum(b'X = 1' + bytes([10]))}\ntidewater_toolkit-1.dist-info/RECORD,,\n", encoding="utf-8")
    (root / "DEBIAN").mkdir()
    (root / "DEBIAN/control").write_text("Package: tidewater-s3\nVersion: 1\nArchitecture: all\nMaintainer: Tidewater <packages@example.com>\n"
                                         "Description: made up, for a test\n", encoding="utf-8")
    return site


def listed(site: Path, capsys) -> list[str]:
    root = site.parents[6]
    file = root.parent / "p.deb"
    subprocess.run(["dpkg-deb", "--root-owner-group", "--build", str(root), str(file)], check=True, capture_output=True)
    code, said = deb.main(["list", str(file)]), capsys.readouterr().out
    lines = [line.removeprefix(f"{file}: ") for line in said.splitlines()]
    assert code == (lines != ["clean"])
    return lines


@pytest.mark.skipif(shutil.which("dpkg-deb") is None, reason="dpkg-deb is needed to pack the made-up package")
def test_list_fails_on_what_the_toolkits_search_finds_a_relative_link_and_a_file_list_that_is_not_true(package, capsys):
    assert listed(package, capsys) == ["clean"]
    plan, metadata = package / "tidewater_toolkit/plan.py", package / "tidewater_s3-1.dist-info/METADATA"
    record = package / "tidewater_toolkit-1.dist-info/RECORD"
    for path, text, said in [
        (package / "tidewater_s3/web.py", "# for the kite ledger\n", "a private name: "),
        (package / "tidewater_s3/web.py", "import tidewater_s3.not_there\n", "a module that does not load: "),
        (metadata, "See [the guide](docs/guide.md).\n", "tidewater_s3-1.dist-info/METADATA line 4: a relative link (docs/guide.md)"),
        (metadata, '<a href="docs/guide.html">the guide</a>\n', "tidewater_s3-1.dist-info/METADATA line 4: a relative link (docs/guide.html)"),
        (plan, "# one line more\n", "tidewater_toolkit/plan.py does not match its checksum in the toolkit's file list"),
        (record, "tidewater_toolkit/gone.py,sha256=x,1\n", "tidewater_toolkit/gone.py is in the toolkit's file list but not in the package"),
    ]:
        kept = path.read_text(encoding="utf-8")
        path.write_text(kept + text, encoding="utf-8")
        (line, *more) = listed(package, capsys)
        assert line.startswith(said), line
        assert more == [] or "does not load" in said      # that one goes on with Python's own words
        path.write_text(kept, encoding="utf-8")
    kept = record.read_text(encoding="utf-8")
    record.write_text(kept.replace(",6\n", ",60\n"), encoding="utf-8")
    assert listed(package, capsys) == ["tidewater_toolkit/plan.py does not match its size in the toolkit's file list"]
    record.unlink()
    assert listed(package, capsys) == ["tidewater_toolkit-1.dist-info has no list of files (RECORD)"]


@pytest.mark.skipif(shutil.which("dpkg-deb") is None, reason="dpkg-deb is needed to pack the made-up package")
def test_no_package_passes_without_the_list_of_names(package, monkeypatch, capsys):
    monkeypatch.setenv("TIDEWATER_PRIVATE_NAMES", "")
    assert "no list of private names" in listed(package, capsys)[0]
    assert deb.main(["list"]) == 2 and deb.main(["list", str(package / "none.deb")]) == 2
