"""The package takes only a console where only admins open the tools: it says so by tidewater-console-tools 5 or higher
(3 was the first that signs a role, 4 the first that takes a tool with a user of its own).
Tiny made-up packages and the real apt, which only simulates, with lists of its own in a temporary folder. Nothing is installed; offline."""
import importlib.util
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from tidewater_toolkit import deb as kit_deb
from tidewater_toolkit.serve import HttpError

from tidewater_s3 import web

ROOT = Path(__file__).resolve().parent.parent
NEEDS = kit_deb.load(ROOT).all_depends
_spec = importlib.util.spec_from_file_location("s3_deb_console", ROOT / "scripts/deb.py")
deb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(deb)
A_TRY = ("--revision", "1+try1")   # a real build is refused while LICENSE names no owner (tests/test_pack.py)


def package(folder, name, version, depends="", provides=""):
    root = folder / f"{name}_{version}"
    (root / "DEBIAN").mkdir(parents=True)
    fields = {"Package": name, "Version": version, "Architecture": "all", "Maintainer": "Made up <made-up@example.com>",
              "Depends": depends, "Provides": provides, "Description": "made up"}
    (root / "DEBIAN" / "control").write_text("".join(f"{k}: {v}\n" for k, v in fields.items() if v))
    file = folder / f"{name}_{version}_all.deb"
    subprocess.run(["dpkg-deb", "--root-owner-group", "--build", str(root), str(file)], check=True, capture_output=True)
    return str(file)


def apt_would_install(folder, console_version, provides):
    """apt's own answer, S3 and one console together, on a machine that has everything but Tidewater."""
    files = [package(folder, "tidewater-s3", "9.9-1", depends=", ".join(NEEDS)),
             package(folder, "tidewater-console", console_version, provides=provides)]
    for sub in ("state/lists/partial", "cache/archives/partial", "etc"):
        (folder / sub).mkdir(parents=True, exist_ok=True)
    others = [d.split(" ")[0] for d in NEEDS if not d.startswith("tidewater-")]
    (folder / "status").write_text("".join(
        f"Package: {name}\nStatus: install ok installed\nVersion: 99\nArchitecture: all\nMaintainer: x\nDescription: x\n\n" for name in others))
    options = {"Dir::State": folder / "state", "Dir::State::status": folder / "status", "Dir::Cache": folder / "cache", "Dir::Etc": folder / "etc"}
    return subprocess.run(["apt-get", "--simulate", *(f"-o{k}={v}" for k, v in options.items()), "install", *files],
                          capture_output=True, text=True, env={**os.environ, "LC_ALL": "C", "APT_CONFIG": "/dev/null"})


def test_the_package_asks_for_what_a_console_can_carry_and_for_the_one_with_the_roles():
    assert "tidewater-console-tools (>= 5)" in NEEDS
    assert [d for d in NEEDS if d.split(" ")[0] == "tidewater-console"] == ["tidewater-console (>= 0.3.0-18)"]


needs_apt = pytest.mark.skipif(not all(map(shutil.which, ("dpkg-deb", "apt-get"))), reason="needs Debian's own tools")


@needs_apt
@pytest.mark.parametrize("provides", ["", "tidewater-console-tools", "tidewater-console-tools (= 3)", "tidewater-console-tools (= 4)"])
def test_a_console_that_does_not_say_it_is_only_for_admins_is_refused(tmp_path, provides):
    done = apt_would_install(tmp_path, "0.3.0-19", provides)
    assert done.returncode and "tidewater-console-tools" in done.stdout + done.stderr and "Inst " not in done.stdout


@needs_apt
def test_a_console_from_before_the_roles_is_refused_also_when_it_carries_tools(tmp_path):
    done = apt_would_install(tmp_path, "0.3.0-17+tools5", CARRIES)
    assert done.returncode and "0.3.0-18" in done.stdout + done.stderr and "Inst " not in done.stdout


@needs_apt
@pytest.mark.parametrize("provides", ["tidewater-console-tools (= 5)", "tidewater-console-tools (= 6)"])
def test_a_console_with_both_is_taken(tmp_path, provides):
    done = apt_would_install(tmp_path, "0.4.0~try5-1", provides)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "Inst tidewater-s3 " in done.stdout and "Inst tidewater-console (0.4.0~try5-1" in done.stdout


@pytest.mark.parametrize("roles, team, taken", [
    (["admin"], True, True), (["viewer"], False, False), (["editor"], False, False),      # what a console with 3 signs
    (["edw_admin"], True, False), (["tidewater_admin"], True, False), (["data-team", "edw_admin"], True, False)])   # one with 1 or 2
def test_why_it_was_three_only_the_admin_of_such_a_console_opens_s3(roles, team, taken):
    claims = {"roles": roles, "team": team}
    if taken:
        assert web.signed_role(claims) == roles[0]
    else:
        with pytest.raises(HttpError) as refused:
            web.signed_role(claims)
        assert refused.value.status == 403


# ------------------------------------------------------------ what the build says at its end (scripts/deb.py console)

CARRIES = "tidewater-console-tools (= 5)"


def apt_offers(folder, monkeypatch, text):
    """A stand-in for apt-cache, first on the PATH; dpkg stays the real one."""
    (folder / "bin").mkdir()
    (folder / "offered").write_text(text)
    script = folder / "bin" / "apt-cache"
    script.write_text(f'#!/bin/sh\n[ "$*" = "show tidewater-console" ] && cat "{folder}/offered"\n')
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder / 'bin'}{os.pathsep}{os.environ['PATH']}")


@needs_apt
@pytest.mark.parametrize("provides, code", [
    (CARRIES, 0), ("something-else, tidewater-console-tools (= 6)", 0), ("", 1), ("tidewater-console-tools", 1),
    ("tidewater-console-tools (= 4)", 1), ("tidewater-console-tools-extra (= 5)", 1)])
def test_the_console_files_are_read_as_apt_reads_them(tmp_path, capsys, provides, code):
    assert deb.main(["console", package(tmp_path, "tidewater-console", "0.3.0-18", provides=provides)]) == code
    said = capsys.readouterr().out
    assert "tidewater-console 0.3.0-18" in said and ("cannot be installed yet" in said) == bool(code)


@needs_apt
def test_a_console_file_from_before_the_roles_does_not_do(tmp_path, capsys):
    assert deb.main(["console", package(tmp_path, "tidewater-console", "0.3.0-17", provides=CARRIES)]) == 1
    assert "0.3.0-18 or higher" in capsys.readouterr().out


@needs_apt
def test_one_good_console_among_the_files_is_enough_and_another_package_is_none(tmp_path, capsys):
    old, new = (package(tmp_path, "tidewater-console", v, provides=p) for v, p in (("0.3.0-16", ""), ("0.3.0-18", CARRIES)))
    assert deb.main(["console", old, new]) == 0 and "0.3.0-16" not in capsys.readouterr().out
    assert deb.main(["console", package(tmp_path, "made-up", "1", provides=CARRIES)]) == 1
    broken = tmp_path / "broken.deb"
    broken.write_text("not a package")
    assert deb.main(["console", str(broken)]) == 2


@needs_apt
@pytest.mark.parametrize("offered, code", [
    ("", 1), ("Package: tidewater-console\nVersion: 0.3.0-16\nDescription: x\n Provides: tidewater-console-tools (= 4)\n", 1),
    (f"Package: tidewater-console\nVersion: 0.3.0-16\n\nPackage: tidewater-console\nVersion: 0.3.0-18\nProvides: {CARRIES}\n", 0)])
def test_without_a_file_it_is_what_apt_offers(tmp_path, monkeypatch, offered, code):
    apt_offers(tmp_path, monkeypatch, offered)
    assert deb.main(["console"]) == code


@needs_apt
def test_the_build_says_it_last_and_never_fails_for_it(tmp_path, monkeypatch, capsys):
    apt_offers(tmp_path, monkeypatch, "")
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setattr(kit_deb, "main", lambda argv: print("built") or 0)
    assert deb.main(["build", *A_TRY, "--out", str(out)]) == 0
    said = capsys.readouterr().out
    assert said.startswith("built\n") and "offered by apt on this computer" in said
    package(out, "tidewater-console", "0.3.0-18", provides=CARRIES)
    assert deb.main(["build", *A_TRY, f"--out={out}"]) == 0
    assert "is there: tidewater-console 0.3.0-18." in capsys.readouterr().out
    monkeypatch.setattr(kit_deb, "main", lambda argv: 1)            # no package: nothing to say about a console
    assert deb.main(["build", *A_TRY, "--out", str(out)]) == 1 and deb.main(["plan"]) == 1 and not capsys.readouterr().out
