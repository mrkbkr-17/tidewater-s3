"""How the files that must stay the owner's alone are written: the sign-in's key and certificate (identity.py), the container's
sign-in (image.py) and what the state folder keeps (keep.py). The writing itself is the toolkit's files.write_private;
these hold what each of the three needs of it."""

from __future__ import annotations

import os
import stat

import pytest

from tidewater_s3 import identity, image, keep

WRITERS = {
    "identity": lambda path, text: identity._write_private(path, text.encode("utf-8")),
    "image": image.write_private,
    "keep": keep.write_whole,
}


@pytest.fixture(params=sorted(WRITERS))
def writer(request):
    return WRITERS[request.param]


@pytest.mark.skipif(os.name == "nt", reason="Windows files have no such permissions")
@pytest.mark.parametrize("umask", [0o000, 0o022, 0o077])
def test_only_the_owner_may_read_it_under_any_umask(writer, umask, tmp_path):
    path = tmp_path / "machine.key"
    before = os.umask(umask)
    try:
        writer(path, "one\n")
        writer(path, "two\r\nü\n")
    finally:
        os.umask(before)
    assert path.read_bytes() == "two\r\nü\n".encode() and stat.S_IMODE(path.stat().st_mode) == 0o600
    assert os.listdir(tmp_path) == ["machine.key"]


@pytest.mark.skipif(os.name == "nt", reason="a link needs special permission on Windows")
def test_a_link_in_its_place_is_replaced_and_never_followed(writer, tmp_path):
    other, path = tmp_path / "other", tmp_path / "machine.key"
    other.write_text("theirs")
    path.symlink_to(other)
    writer(path, "mine")
    assert other.read_text() == "theirs" and path.read_text() == "mine" and not path.is_symlink()


def test_a_failed_save_keeps_the_good_file_and_leaves_nothing_beside_it(writer, tmp_path, monkeypatch):
    path = tmp_path / "machine.key"
    writer(path, "good")

    def full(*_a, **_k):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(os, "replace", full)
    with pytest.raises(OSError) as e:
        writer(path, "half")
    assert e.value.errno == 28 and path.read_text() == "good" and os.listdir(tmp_path) == ["machine.key"]


@pytest.mark.skipif(os.name == "nt", reason="machine identity is not on Windows")
def test_what_a_stopped_write_leaves_is_found_again(tmp_path, monkeypatch):
    """Such a file can hold a key: identity.py clears it by its name on the next run, and State.tidy clears the state's."""
    names = []
    real = os.replace

    def seen(a, b, **k):
        names.append(os.path.basename(a))
        identity_left = identity._leftovers(tmp_path)
        assert [p.name for p in identity_left] == [names[-1]]
        return real(a, b, **k)
    monkeypatch.setattr(os, "replace", seen)
    identity._write_private(tmp_path / identity.MACHINE_KEY, b"x")
    monkeypatch.setattr(os, "replace", lambda a, b, **k: (names.append(os.path.basename(a)), real(a, b, **k))[1])
    keep.write_whole(tmp_path / "checked.json", "{}")
    assert names[1].startswith(".checked.json.") and names[1].endswith(".tmp")
