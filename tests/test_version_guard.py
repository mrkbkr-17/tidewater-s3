"""The version check before the tests (version_guard.py): another boto3, botocore or Moto than the pinned one stops the
run and names both versions. The drifted runs are real pytest runs that find a made-up package record first."""

import os
import re
import subprocess
import sys

import pytest
import version_guard as guard

ROOT = guard.ROOT


def pytest_with(tmp_path, moto_run=False, **versions):
    """Runs one small test file with these versions recorded as installed."""
    for name, version in versions.items():
        record = tmp_path / f"{name}-{version}.dist-info"
        record.mkdir()
        (record / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k != "TW_S3_TEST_MOTO"}
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(tmp_path), env.get("PYTHONPATH")]))
    if moto_run:
        env["TW_S3_TEST_MOTO"] = "1"
    done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_ci_skip.py"],
                          cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
    return done.returncode, done.stdout + done.stderr


@pytest.mark.parametrize("name", ["boto3", "botocore"])
def test_a_drifted_version_stops_the_run_and_names_both(tmp_path, name):
    code, said = pytest_with(tmp_path, **{name: "9.9.9"})
    pinned = guard.pins(moto=False)[name][0]
    assert code == pytest.ExitCode.USAGE_ERROR, said
    assert f"{name}: installed 9.9.9, pinned {pinned} (uv.lock)" in said
    assert "no test was run" in said and "passed" not in said and "Traceback" not in said


def test_a_drifted_moto_stops_the_moto_run_only(tmp_path):
    code, said = pytest_with(tmp_path, moto_run=True, moto="9.9.9")
    pinned = guard.pins(moto=True)["moto"][0]
    assert code == pytest.ExitCode.USAGE_ERROR, said
    assert f"moto: installed 9.9.9, pinned {pinned} (tests/requirements-moto.txt)" in said
    other = tmp_path / "without"
    other.mkdir()
    code, said = pytest_with(other, moto="9.9.9")
    assert code == 0, said


def test_every_drifted_package_is_named_at_once_and_a_missing_one_says_none(monkeypatch):
    monkeypatch.setattr(guard, "installed", {"boto3": "1.0.0", "botocore": "2.0.0"}.get)
    lines = guard.drift(moto=True)
    assert [line.split(", pinned")[0] for line in lines] == [
        "boto3: installed 1.0.0", "botocore: installed 2.0.0", "moto: installed none"]
    assert all(line in guard.message(lines) for line in lines)


def test_the_pinned_versions_pass(monkeypatch):
    monkeypatch.setattr(guard, "installed", lambda name: guard.pins(moto=True)[name][0])
    assert guard.drift(moto=True) == []


@pytest.mark.parametrize("text", ["", "moto[s3]>=5,<6\n", "moto[s3]==5.*\n", "moto==5.2.7\n", "moto[s3]==5.2.7\nboto3\n"])
def test_the_moto_pin_is_one_exact_version(text):
    with pytest.raises(ValueError, match="an exact version, not a range"):
        guard.moto_pin(text)


@pytest.mark.parametrize("count", [0, 2])
def test_the_lock_must_have_one_version(count):
    with pytest.raises(ValueError, match=f"uv.lock has {count} versions of boto3"):
        guard.locked("boto3", "package = []" if not count else '[[package]]\nname = "boto3"\nversion = "1"\n' * count)


def test_ci_and_the_readme_take_moto_from_the_pin():
    """A version or range written anywhere else would be a second pin."""
    for path in (ROOT / ".github" / "workflows" / "ci.yml", ROOT / "README.md"):
        text = path.read_text(encoding="utf-8")
        assert "--with-requirements tests/requirements-moto.txt" in text, path.name
        assert not re.search(r"moto(\[s3\])?\s*[=<>~]=?\s*\d", text), path.name
