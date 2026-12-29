"""Downloads and exports never write outside the folder asked for.

A file's name in S3 can end in `..`, hold backslashes, a drive letter or a device's name, or be longer than this
computer takes; the folder asked for can hold links someone else put there. Each is refused or made safe with one plain
line, and what is written is the owner's only. Offline: the made-up files of the stand-in AWS (`SampleFiles`).
"""

from __future__ import annotations

import io
import json
import os
import stat
from datetime import datetime, timezone
from pathlib import Path

import pytest
from tidewater_toolkit.testing import ACCOUNT

from tidewater_s3 import cli
from tidewater_s3 import export as X
from tidewater_s3 import files as F
from tidewater_s3 import safe_paths as SAFE

PlanRefused = X.PlanRefused
BUCKET = "example-safe-paths"
BODY = b"0123456789abcdefgh"
POSIX = os.name == "posix"
needs_posix = pytest.mark.skipif(not POSIX, reason="links, modes and devices as on Linux")


@pytest.fixture
def box(tmp_path, monkeypatch):
    """A bucket on the stand-in AWS, a folder to download into, and a folder beside it that must stay as it is."""
    files = F.SampleFilesAccess(ACCOUNT, [BUCKET], datetime.now(timezone.utc))
    here = tmp_path / "asked"
    here.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    (other / "keep.txt").write_text("mine")
    monkeypatch.chdir(here)

    class Box:
        raw = files.files

        def put(self, key, body=BODY):
            self.raw.put_object(Bucket=BUCKET, Key=key, Body=body)

        def get(self, key, *more):
            out, err = io.StringIO(), io.StringIO()
            code = cli.main(["get", BUCKET, key, *more], out=out, err=err, inp=io.StringIO(), files=files)
            return code, out.getvalue(), err.getvalue()

        def untouched(self):
            return sorted(p.name for p in other.iterdir()) == ["keep.txt"] and (other / "keep.txt").read_text() == "mine"

        def tree(self):
            return sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*"))

    b = Box()
    b.here, b.other, b.tmp = here, other, tmp_path
    return b


def mode(path) -> int:
    return stat.S_IMODE(os.lstat(path).st_mode)


# ------------------------------------------------------------------------------------- the name comes from the key

@pytest.mark.parametrize("key", ["a/../../../other/keep.txt", "/other/keep.txt", "../other/keep.txt", "//keep.txt"])
def test_only_the_part_after_the_last_slash_names_the_file(box, key):
    """Dot-dot parts and a slash in front never choose the folder: the file lands in the folder asked for."""
    box.put(key)
    code, out, err = box.get(key)
    assert code == 0, err
    assert (box.here / "keep.txt").read_bytes() == BODY
    assert box.untouched()
    assert box.tree() == ["asked", "asked/keep.txt", "other", "other/keep.txt"]


@pytest.mark.parametrize("key", ["a/..", "a/.", "..", "b/c/.."])
@pytest.mark.parametrize("dest", [None, "sub"])
def test_a_name_that_is_a_folder_here_is_refused_before_the_download(box, key, dest):
    if key != "..":     # S3 itself takes no file named only ..
        box.put(key)
    if dest:
        (box.here / dest).mkdir()
    before = box.tree()
    code, out, err = box.get(key, *([dest] if dest else []), "--overwrite")
    assert code != 0
    assert "No file on this computer can be named" in err and "Add DEST" in err
    assert len(err.strip().splitlines()) == 1
    assert box.tree() == before and box.untouched()


def test_dest_as_a_file_takes_any_key(box):
    box.put("a/..")
    code, out, err = box.get("a/..", "mine.bin")
    assert code == 0, err
    assert (box.here / "mine.bin").read_bytes() == BODY


def test_a_backslash_stays_part_of_one_file_name_and_is_said(box):
    key = "docs/..\\..\\other\\keep.txt"
    box.put(key)
    code, out, err = box.get(key)
    if POSIX:
        assert code == 0, err
        assert (box.here / "..\\..\\other\\keep.txt").read_bytes() == BODY
        assert "backslash" in out and "not a folder" in out
    else:
        assert code != 0 and "backslash" in err
    assert box.untouched()


@pytest.mark.parametrize("name,why", [
    ("..\\..\\x.txt", "backslash"), ("C:x.txt", "colon"), ("x.txt:hidden", "colon"), ("CON", "device"),
    ("nul.txt", "device"), ("com1", "device"), ("LPT9.tar.gz", "device"), ("aux .txt", "device"), ("x.", "dot or space"),
    ("x ", "dot or space"), ("a?b", "does not take"), ("a\tb", "control character"), ("..", "folder"), ("a\x00b", "zero byte"),
])
def test_names_windows_reads_as_something_else_are_refused_there(name, why, tmp_path):
    assert why in SAFE.name_trouble(name, windows=True)
    with pytest.raises(F.FilesRefused) as e:
        SAFE.check_target(tmp_path / name if "\x00" not in name and name != ".." else tmp_path / "x", "k/" + name,
                          str(tmp_path), windows=True)
    assert "Add DEST" in str(e.value) and "\n" not in str(e.value)


@pytest.mark.parametrize("name", ["report.csv", "con-notes.txt", "console", "a b é.bin", ".hidden", "x..y"])
def test_plain_names_pass_everywhere(name):
    assert SAFE.name_trouble(name, windows=True) == "" == SAFE.name_trouble(name, windows=False)


def test_a_zero_byte_in_the_name_is_refused_in_plain_words(box, tmp_path):
    for dest in (None, str(tmp_path)):
        with pytest.raises(F.FilesRefused, match="zero byte"):
            F.get_file(box.raw, BUCKET, ACCOUNT, "a\x00b", dest)
    with pytest.raises(F.FilesRefused, match="zero byte"):
        F.get_file(box.raw, BUCKET, ACCOUNT, "a", "de\x00st")


def test_a_very_long_name_is_refused_before_the_download(box):
    key = "folder/" + "n" * 300
    box.put(key)
    code, out, err = box.get(key)
    assert code != 0
    assert "300 bytes" in err and "Add DEST" in err and len(err.strip().splitlines()) == 1
    assert box.tree() == ["asked", "other", "other/keep.txt"]
    code, out, err = box.get(key, "short.bin")
    assert code == 0 and (box.here / "short.bin").read_bytes() == BODY


def test_a_very_long_dest_is_refused_in_plain_words(box):
    box.put("a.bin")
    code, out, err = box.get("a.bin", "d" * 300)
    assert code != 0
    # One plain line either way: Python up to 3.13 stops at the name itself, later ones leave it to the tool's own words.
    assert "file name too long" in err or ("longer than a file's name or path" in err and "shorter DEST" in err)
    assert len(err.strip().splitlines()) == 1 and "Traceback" not in err
    assert box.tree() == ["asked", "other", "other/keep.txt"]


# ------------------------------------------------------------------------------------------ what is there already

@needs_posix
def test_a_link_at_the_file_s_place_is_never_followed(box):
    box.put("d/keep.txt")
    os.symlink(box.other / "keep.txt", box.here / "keep.txt")
    code, out, err = box.get("d/keep.txt")
    assert code != 0 and "is there already" in err and box.untouched()
    code, out, err = box.get("d/keep.txt", "--overwrite")
    assert code == 0, err
    assert box.untouched()
    assert not os.path.islink(box.here / "keep.txt") and (box.here / "keep.txt").read_bytes() == BODY
    assert "was a link" in out and "left as it was" in out


@needs_posix
def test_a_dangling_link_is_not_written_through(box):
    box.put("new.txt")
    os.symlink(box.other / "new.txt", box.here / "new.txt")
    code, out, err = box.get("new.txt")
    assert code != 0 and "is there already" in err
    assert box.untouched()


@needs_posix
def test_a_device_or_pipe_is_never_replaced_or_written(box):
    box.put("a.bin")
    os.mkfifo(box.here / "pipe")
    code, out, err = box.get("a.bin", "pipe", "--overwrite")
    assert code != 0 and "special file" in err
    assert stat.S_ISFIFO(os.lstat(box.here / "pipe").st_mode)
    code, out, err = box.get("a.bin", "/dev/null", "--overwrite")
    assert code != 0 and "special file" in err
    assert stat.S_ISCHR(os.lstat("/dev/null").st_mode)


def test_a_folder_of_the_file_s_name_is_said_as_one(box):
    box.put("d/keep.txt")
    (box.here / "keep.txt").mkdir()
    code, out, err = box.get("d/keep.txt", "--overwrite")
    assert code != 0 and "is a folder, not a file" in err and "Traceback" not in err


# ------------------------------------------------------------------------------------- the hidden folder of parts

@pytest.fixture
def big(box, monkeypatch):
    monkeypatch.setattr(F, "GET_PART_SIZE", 4)
    box.put("big.bin")
    return box


@needs_posix
def test_a_link_as_the_hidden_folder_is_refused_and_nothing_goes_through_it(big):
    os.symlink(big.other, big.here / F.PARTIAL_DIR)
    code, out, err = big.get("big.bin")
    assert code != 0
    assert "is a link" in err and "Nothing was downloaded" in err and len(err.strip().splitlines()) == 1
    assert big.untouched()
    assert not (big.here / "big.bin").exists()


@needs_posix
def test_a_planted_record_behind_a_link_is_neither_used_nor_removed(big):
    data, meta = F._partial_paths(Path("big.bin"))
    planted = big.other / "parts"
    planted.mkdir()
    (planted / data.name).write_bytes(b"EVIL")
    (planted / meta.name).write_text(json.dumps({"bucket": BUCKET, "key": "big.bin", "asked_version": "", "size": 18}))
    os.symlink(planted, big.here / F.PARTIAL_DIR)
    code, out, err = big.get("big.bin")
    assert code != 0 and "is a link" in err
    assert (planted / data.name).read_bytes() == b"EVIL" and (planted / meta.name).exists()


@needs_posix
def test_links_inside_the_hidden_folder_are_not_followed(big):
    data, meta = F._partial_paths(Path("big.bin"))
    (big.here / F.PARTIAL_DIR).mkdir()
    os.symlink(big.other / "keep.txt", big.here / data)
    code, out, err = big.get("big.bin")
    assert big.untouched()
    assert "Traceback" not in err
    if code == 0:
        assert (big.here / "big.bin").read_bytes() == BODY and not os.path.islink(big.here / "big.bin")


@needs_posix
def test_someone_else_s_hidden_folder_is_refused(big, monkeypatch):
    (big.here / F.PARTIAL_DIR).mkdir()
    monkeypatch.setattr(os, "geteuid", lambda: os.getuid() + 1)
    code, out, err = big.get("big.bin")
    assert code != 0 and "not a folder of yours" in err
    assert list((big.here / F.PARTIAL_DIR).iterdir()) == []


@needs_posix
def test_the_hidden_folder_and_its_files_are_the_owner_s_only(big, monkeypatch):
    old = os.umask(0)       # the widest a person can set
    try:
        seen = {}
        real = F._fetch_ranges

        def watch(*a, **kw):
            folder = big.here / F.PARTIAL_DIR
            seen.update({p.name.rpartition(".")[2]: mode(p) for p in folder.iterdir()}, folder=mode(folder))
            return real(*a, **kw)
        monkeypatch.setattr(F, "_fetch_ranges", watch)
        code, out, err = big.get("big.bin")
    finally:
        os.umask(old)
    assert code == 0, err
    assert seen == {"folder": 0o700, "part": 0o600, "json": 0o600}
    assert mode(big.here / "big.bin") == 0o600
    assert not (big.here / F.PARTIAL_DIR).exists()


@needs_posix
def test_a_hidden_folder_left_open_to_others_is_closed(big):
    folder = big.here / F.PARTIAL_DIR
    folder.mkdir()
    os.chmod(folder, 0o777)
    SAFE.own_folder(folder)
    assert mode(folder) == 0o700


@needs_posix
def test_a_small_download_is_the_owner_s_only_whatever_the_umask(box):
    box.put("small.bin")
    old = os.umask(0)
    try:
        code, out, err = box.get("small.bin")
    finally:
        os.umask(old)
    assert code == 0, err
    assert mode(box.here / "small.bin") == 0o600


def test_a_cut_big_download_still_carries_on(big, monkeypatch):
    """The hardened folder does not get in the way of going on after a cut."""
    real, calls = F._fetch_ranges, []

    def cut_once(client, bucket, owner, key, version_id, f, sha, count, *rest):
        calls.append(count)
        if len(calls) == 1:
            f.write(BODY[:4])
            sha.update(BODY[:4])
            raise F._DownloadCut(4, False, OSError("line dropped"))
        return real(client, bucket, owner, key, version_id, f, sha, count, *rest)
    monkeypatch.setattr(F, "_fetch_ranges", cut_once)
    code, out, err = big.get("big.bin")
    assert code != 0 and "carry on" in err
    code, out, err = big.get("big.bin")
    assert code == 0, err
    assert calls == [0, 4] and (big.here / "big.bin").read_bytes() == BODY


# ------------------------------------------------------------------------------------------------------- export

DOC = {"example-one": "{}", "example-two": "{}"}


@needs_posix
def test_export_writes_owner_only_and_never_through_a_link(tmp_path):
    out = tmp_path / "all"
    old = os.umask(0)
    try:
        X.save(str(out), DOC, "cloudformation", True)
        X.save(str(tmp_path / "one.json"), {"example-one": "{}"}, "cloudformation", False)
    finally:
        os.umask(old)
    assert mode(out) == 0o700 and mode(out / "example-one") == 0o700
    assert mode(out / "example-one" / "template.json") == 0o600 and mode(tmp_path / "one.json") == 0o600
    target = tmp_path / "elsewhere"
    for link_to in (target, tmp_path):      # a dangling link and a link to a folder
        link = tmp_path / f"link-{link_to.name}"
        os.symlink(link_to, link)
        for many in (True, False):
            with pytest.raises(PlanRefused):
                X.save(str(link), DOC if many else {"example-one": "{}"}, "cloudformation", many)
    assert not target.exists()
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".partial")]


@pytest.mark.parametrize("name", ["../up", "a/b", "..", "/abs", "a\\b", "CON:"])
def test_export_takes_no_bucket_name_that_is_a_path(tmp_path, name):
    out = tmp_path / "all"
    with pytest.raises(PlanRefused):
        X.save(str(out), {"example-one": "{}", name: "{}"}, "terraform", True)
    assert sorted(p.name for p in tmp_path.iterdir()) == []


@pytest.mark.parametrize("in_ranges", [False, True])
def test_a_download_works_where_the_file_system_has_no_hard_links(box, tmp_path, monkeypatch, in_ranges):
    """A USB stick (exFAT) and many shared folders refuse a hard link: the file still arrives, and never over one there."""
    def refused(*a, **k):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(F.os, "link", refused)
    if in_ranges:
        monkeypatch.setattr(F, "GET_PART_SIZE", 5)
    box.put("a.txt")
    assert box.get("a.txt")[0] == 0
    asked = tmp_path / "asked"
    assert (asked / "a.txt").read_bytes() == BODY and [p.name for p in asked.iterdir()] == ["a.txt"]

    part = tmp_path / "part"
    part.write_bytes(b"new")
    with pytest.raises(F.FilesRefused, match="is there already"):      # one that appeared while the bytes came
        F._place_new(part, asked / "a.txt")
    assert (asked / "a.txt").read_bytes() == BODY and part.read_bytes() == b"new"


def test_a_place_taken_for_a_download_is_given_back_when_the_move_fails(tmp_path, monkeypatch):
    def refused(*a, **k):
        raise PermissionError(1, "Operation not permitted")

    part = tmp_path / "part"
    part.write_bytes(b"new")
    monkeypatch.setattr(F.os, "link", refused)
    monkeypatch.setattr(F.os, "replace", refused)
    with pytest.raises(PermissionError):
        F._place_new(part, tmp_path / "a.txt")
    assert [p.name for p in tmp_path.iterdir()] == ["part"]
