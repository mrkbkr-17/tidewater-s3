"""The command loads on Windows: nothing it loads imports a module Python has only on Linux and macOS without a guard
(GitHub's Windows run, 2026-12-23: identity.py imported fcntl, so tw-s3 could not start there at all). Checked here on
any system, two ways: every module loaded with those modules hidden (hidden_imports.py), and every import read. And
machine identity, which needs them, says in plain words that it is not available on Windows."""

from __future__ import annotations

import ast
import io
import os
import subprocess
import sys
from pathlib import Path

import pytest
from hidden_imports import HIDDEN

import tidewater_s3
from tidewater_s3 import cli
from tidewater_s3 import identity as ID

SRC = Path(tidewater_s3.__file__).resolve().parent.parent
PACKAGES = ("tidewater_s3",)
SCRIPT = Path(__file__).with_name("hidden_imports.py")


def load_hidden(folder: Path, *packages: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(SCRIPT), str(folder), *packages], capture_output=True, text=True,
                          timeout=300)


def test_every_module_loads_with_the_linux_only_modules_hidden():
    done = load_hidden(SRC, *PACKAGES)
    assert done.returncode == 0 and not done.stdout, done.stdout + done.stderr[-2000:]


@pytest.mark.parametrize("line", ["import fcntl", "import pwd, json", "from grp import getgrnam",
                                  "import os\nif os.name == 'nt':\n    import msvcrt\nimport termios"])
def test_the_hidden_load_catches_an_unguarded_import(tmp_path, line):
    package = tmp_path / "probe_pkg"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "fine.py").write_text("import os\nif os.name == 'nt':\n    import msvcrt\nelse:\n    import fcntl\n")
    assert load_hidden(tmp_path, "probe_pkg").returncode == 0
    (package / "bad.py").write_text(line + "\n")
    done = load_hidden(tmp_path, "probe_pkg")
    assert done.returncode == 1 and done.stdout.startswith("probe_pkg.bad: ")
    assert "fine" not in done.stdout


def _unguarded(tree: ast.AST) -> list[tuple[int, str]]:
    """Imports of a hidden module that are not under an 'if' that asks which system this is, nor in a 'try' that
    takes ImportError: also those inside a function, which loading alone does not run."""
    found: list[tuple[int, str]] = []

    def asks(test: ast.expr) -> bool:
        text = ast.unparse(test)
        return "os.name" in text or "sys.platform" in text or "WINDOWS" in text

    def takes(node: ast.Try) -> bool:
        return any(h.type is None or any(n in ast.unparse(h.type) for n in ("ImportError", "ModuleNotFoundError"))
                   for h in node.handlers)

    def walk(node: ast.AST, guarded: bool) -> None:
        if isinstance(node, (ast.Import, ast.ImportFrom)) and not guarded:
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""]
            found.extend((node.lineno, n) for n in names if not getattr(node, "level", 0) and n.split(".")[0] in HIDDEN)
        if isinstance(node, ast.If):
            for child in node.body + node.orelse:
                walk(child, guarded or asks(node.test))
        elif isinstance(node, ast.Try):
            for child in node.body:
                walk(child, guarded or takes(node))
            for child in [c for h in node.handlers for c in h.body] + node.orelse + node.finalbody:
                walk(child, guarded)
        else:
            for child in ast.iter_child_nodes(node):
                walk(child, guarded)

    walk(tree, False)
    return found


def test_no_import_of_a_linux_only_module_without_a_guard_anywhere():
    files = sorted(p for name in PACKAGES for p in (SRC / name).rglob("*.py"))
    assert len(files) > 100
    bad = [f"{p.relative_to(SRC)}:{line} {name}" for p in files
           for line, name in _unguarded(ast.parse(p.read_text(encoding="utf-8")))]
    assert bad == []


def test_the_reading_of_imports_tells_guarded_from_not():
    def names(text: str) -> list[str]:
        return [n for _, n in _unguarded(ast.parse(text))]
    assert names("import fcntl\nimport os, pwd\nfrom grp import getgrnam\n") == ["fcntl", "pwd", "grp"]
    assert names("def f():\n    import termios\n") == ["termios"]
    assert names("import os\nif os.name == 'nt':\n    import msvcrt\nelse:\n    import fcntl\n") == []
    assert names("WINDOWS = True\nif not WINDOWS:\n    import fcntl\n") == []
    assert names("try:\n    import resource\nexcept ImportError:\n    resource = None\n") == []
    assert names("try:\n    import resource\nexcept ValueError:\n    pass\n") == ["resource"]
    assert names("from . import resource\nimport json\n") == []


# ---------------------------------------------------------------- machine identity on Windows

@pytest.mark.skipif(os.name == "nt", reason="Linux and macOS")
def test_identity_still_takes_its_lock_here():
    """Linux and macOS: the guard changed nothing: fcntl is there and the lock is the same call."""
    assert not ID.WINDOWS and ID.fcntl.flock and ID.fcntl.LOCK_EX


def test_machine_identity_says_it_is_not_available_on_windows(tmp_path, monkeypatch):
    monkeypatch.setattr(ID, "WINDOWS", True)
    monkeypatch.delattr(ID, "fcntl")            # as there: the name does not exist
    folder = tmp_path / "state" / ID.FOLDER_NAME
    with pytest.raises(ID.IdentityError, match="not available on Windows"):
        ID.make(folder, "this-computer")
    assert not (tmp_path / "state").exists()        # nothing made, not even the folder
    folder.mkdir(parents=True)
    for call in (lambda: ID.renew(folder, force=True), lambda: ID.remove(folder),
                 lambda: ID.write_aws_config(folder, "us-east-1", "a", "b", "c"),
                 lambda: ID.credentials(folder, "us-east-1", "a", "b", "c")):
        with pytest.raises(ID.IdentityError, match="not available on Windows"):
            call()
    assert list(folder.iterdir()) == []             # no lock file left
    assert ID.status(folder) == {"folder": str(folder), "exists": False} and ID.machine_id(folder) == ""
    out, err = io.StringIO(), io.StringIO()
    assert ID.main(["renew", "--folder", str(folder), "--force"], out, err) == 1
    assert err.getvalue() == ("tw-s3 machine identity: Machine identity (this computer's own AWS sign-in) is not available "
                              "on Windows: it keeps its keys safe with file rights that Windows does not have. Use it on "
                              "Linux or macOS\n") and not out.getvalue()


@pytest.mark.parametrize("flags", [["--machine-identity"], ["--machine-identity", "--offline"],
                                   ["--machine-identity", "--apply"], ["--remove-machine-identity"]])
def test_setup_says_it_in_one_line_and_asks_aws_nothing(tmp_path, monkeypatch, flags):
    monkeypatch.setattr(ID, "WINDOWS", True)
    settings = tmp_path / "settings.toml"
    settings.write_text(f'state_dir = "{(tmp_path / "state").as_posix()}"\nregions = ["us-east-1"]\n')

    class NoAwsAtAll:
        def __getattr__(self, name):
            raise AssertionError(f"AWS was asked: {name}")

    out, err = io.StringIO(), io.StringIO()
    code = cli.main(["setup", "--settings", str(settings), *flags], NoAwsAtAll(), out, err)
    text = out.getvalue() + err.getvalue()
    assert code != 0 and "not available on Windows" in text and "Traceback" not in text
    assert len(text.strip().splitlines()) == 1
    assert not (tmp_path / "state" / ID.FOLDER_NAME).exists()
