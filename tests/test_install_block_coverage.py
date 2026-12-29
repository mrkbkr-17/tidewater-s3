"""The release's install block and the plug-in manifest.

scripts/install_block.py in temp folders: every field against the console's tools list rules (tidewater-console
catalog.py), the versions in the tag, image and asset, the output folder missing or a folder or read-only, a
block read back with --check (missing file, not UTF-8, bad JSON, wrong shape, missing, extra or wrong parts,
another release); then the manifest the console reads (/v1/plugin.json): its fields and its version against
pyproject.toml, openapi.json and the image's --version. No AWS calls, nothing installed.
"""

from __future__ import annotations

import json
import os
import runpy
import subprocess
import sys
import tomllib
from datetime import datetime, timezone
from pathlib import Path

import pytest
from conftest import ACCOUNT
from tidewater_s3 import __version__, image
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings
from tidewater_s3.web import BucketsTool, S3Service, openapi_doc
from tidewater_toolkit import serve
from signed_note import console_header
from tidewater_toolkit.testing import SECRET

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "install_block.py"
SHA = "0123456789abcdef" * 4                       # made up
NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
GOOD = ["an-owner/tidewater-s3", "v0.6.0", "tw-s3-0.6.0-image.tar", SHA, "tw-s3:0.6.0", "21102"]
ARABIC_DIGITS = "".join(map(chr, (0x662, 0x661, 0x661, 0x660, 0x662)))


@pytest.fixture(scope="module")
def ib():
    return runpy.run_path(str(SCRIPT))


def refused(ib, *parts):
    with pytest.raises(ib["BlockRefused"]) as e:
        ib["block"](*parts)
    return str(e.value)


def with_part(index, value):
    parts = list(GOOD)
    parts[index] = value
    return parts


def good_doc(ib, **changes):
    doc = ib["block"](*GOOD)
    doc.update(changes)
    return doc


def put(path, doc):
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


# ------------------------------------------------------------ fields, as the console's tools list takes them

@pytest.mark.parametrize("repo", ["an-owner/.", "an-owner/..", "-owner/tool", "owner/", "/tool", "a/b/c", "owner tool",
                                  "o" * 40 + "/tool", "owner/" + "t" * 101, "owner_x/tool", "", None, 5])
def test_a_repository_the_tools_list_refuses_is_refused(ib, repo):
    assert "owner/name" in refused(ib, *with_part(0, repo))


@pytest.mark.parametrize("repo", ["o/t", "o" * 39 + "/tool", "owner/" + "t" * 100, "Owner-1/tool.name_x-2", "a/.b"])
def test_every_repository_the_tools_list_takes_is_taken(ib, repo):
    assert ib["block"](*with_part(0, repo))["repo"] == repo


@pytest.mark.parametrize("tag", ["v", "0.6.0", "V0.6.0", "v0.6.0 ", "v0.6/0", "", None, "v" + "1" * 100])
def test_a_tag_that_is_not_a_release_tag_is_refused(ib, tag):
    assert "release tag" in refused(ib, *with_part(1, tag))


@pytest.mark.parametrize("asset", ["../tw-s3-0.6.0-image.tar", "dir/tw-s3-0.6.0-image.tar", ".tw-s3-0.6.0-image.tar",
                                   "tw s3-0.6.0-image.tar", "", None])
def test_an_asset_that_is_not_a_plain_file_name_is_refused(ib, asset):
    assert "plain file name" in refused(ib, *with_part(2, asset))


@pytest.mark.parametrize("sha", ["0" * 63, "0" * 65, "G" * 64, SHA.upper(), " " + SHA[1:], None, 0])
def test_a_checksum_that_is_not_64_lowercase_hex_is_refused(ib, sha):
    assert "64 lowercase hex" in refused(ib, *with_part(3, sha))


@pytest.mark.parametrize("img", ["Tw-S3:0.6.0", "tw-s3", "tw-s3:", ":0.6.0", "/tw-s3:0.6.0", "team//tw-s3:0.6.0",
                                 "team/tw-s3/:0.6.0", "tw-s3:0.6.0:x", "tw-s3:" + "1" * 61, None])
def test_an_image_the_tools_list_refuses_is_refused(ib, img):
    assert "name:tag" in refused(ib, *with_part(4, img))


def test_an_image_from_a_registry_path_names_the_asset_by_its_last_part(ib):
    doc = ib["block"](*with_part(4, "registry.example/team/tw-s3:0.6.0"))
    assert doc["image"] == "registry.example/team/tw-s3:0.6.0" and doc["asset"] == "tw-s3-0.6.0-image.tar"


@pytest.mark.parametrize("port, number", [("21102", 21102), (21102, 21102), ("1024", 1024), ("65535", 65535),
                                          ("01024", 1024)])
def test_a_port_is_written_as_a_whole_number(ib, port, number):
    doc = ib["block"](*with_part(5, port))
    assert doc["port"] == number and type(doc["port"]) is int


@pytest.mark.parametrize("port, words", [
    ("1023", "1024 to 65535"), ("65536", "1024 to 65535"), ("0", "1024 to 65535"), (80, "1024 to 65535"),
    ("eighty", "whole number"), (" 21102", "whole number"), ("+21102", "whole number"), ("-21102", "whole number"),
    ("2_1102", "whole number"), ("21102.0", "whole number"), (ARABIC_DIGITS, "whole number"),
    ("", "whole number"), ("1" * 6, "whole number"), (21102.0, "whole number"), (True, "whole number"),
    (None, "whole number"),
])
def test_a_port_that_is_not_a_plain_whole_number_in_range_is_refused(ib, port, words):
    assert words in refused(ib, *with_part(5, port))


def test_the_block_has_exactly_the_parts_the_tools_list_reads(ib):
    doc = ib["block"](*GOOD)
    assert tuple(doc) == ib["KEYS"]
    assert doc["cloud"] == "aws" and doc["plugin_id"] == "s3"
    assert 0 < len(doc["undo"]) <= 200 and doc["undo"] == doc["undo"].strip() and "\n" not in doc["undo"]


# ------------------------------------------------------------ versions: the tag, the image and the asset are one release

@pytest.mark.parametrize("tag, asset, img", [
    ("v0.6", "tw-s3-0.6.0-image.tar", "tw-s3:0.6"),          # "0.6" is in the asset's name but is not its release
    ("v0.6.0", "tw-s3-0.6.0-image.tar.gz", "tw-s3:0.6.0"),
    ("v0.6.0", "other-0.6.0-image.tar", "tw-s3:0.6.0"),
    ("v0.6.0", "tw-s3-0.6.0-image.tar", "tw-s3:0.6.1"),
    ("v0.6.0", "tw-s3-0.6.1-image.tar", "tw-s3:0.6.0"),
    ("v0.6.0", "tw-s3-v0.6.0-image.tar", "tw-s3:0.6.0"),
    ("v0.6.0", "tw-s3-0.6.0-image.tar", "tw-s3:v0.6.0"),
    ("v0.6.0", "tw-s3-0.6.0-image.tar", "tw-s3:latest"),
])
def test_a_tag_image_and_asset_of_different_releases_are_refused(ib, tag, asset, img):
    assert "are not the release" in refused(ib, GOOD[0], tag, asset, SHA, img, "21102")


def test_a_pre_release_tag_is_one_release_with_its_image_and_asset(ib):
    doc = ib["block"](GOOD[0], "v0.7.0-rc1", "tw-s3-0.7.0-rc1-image.tar", SHA, "tw-s3:0.7.0-rc1", 21102)
    assert doc["tag"] == "v0.7.0-rc1"


def test_the_versions_in_the_package_agree():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    assert __version__ == project
    assert json.loads((ROOT / "openapi.json").read_text())["info"]["version"] == project == openapi_doc()["info"]["version"]


def test_the_release_build_writes_the_block_the_writer_takes_for_this_version(ib, tmp_path):
    # build-image.sh: image tw-s3:$version, asset tw-s3-$version-image.tar, tag v$version
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    build = (ROOT / "scripts" / "build-image.sh").read_text()
    assert 'image="tw-s3:$version"' in build and 'asset="tw-s3-$version-image.tar"' in build
    out = tmp_path / "install-block.json"
    assert ib["main"]([str(out), GOOD[0], f"v{version}", f"tw-s3-{version}-image.tar", SHA, f"tw-s3:{version}",
                       "21102"]) == 0
    assert ib["main"](["--check", str(out), version]) == 0


def test_the_image_version_line_names_the_package_version(capsys):
    assert image.main(["--version"]) == 0
    assert capsys.readouterr().out == f"tw-s3 {__version__} (install contract v1)\n"


# ------------------------------------------------------------ writing: folders missing, a folder, read only

def test_a_missing_output_folder_is_said_plainly_and_nothing_is_made(ib, tmp_path, capsys):
    out = tmp_path / "no-such-folder" / "install-block.json"
    assert ib["main"]([str(out), *GOOD]) == 1
    err = capsys.readouterr().err
    assert err.startswith("install block not written: the folder") and "does not exist" in err
    assert not out.parent.exists()


def test_an_output_that_is_a_folder_is_refused(ib, tmp_path, capsys):
    out = tmp_path / "install-block.json"
    out.mkdir()
    assert ib["main"]([str(out), *GOOD]) == 1
    assert "is a folder" in capsys.readouterr().err and out.is_dir()


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes anywhere")
def test_a_read_only_folder_is_said_plainly_and_the_old_block_stays(ib, tmp_path, capsys):
    out = tmp_path / "install-block.json"
    out.write_text("old\n")
    tmp_path.chmod(0o500)
    try:
        assert ib["main"]([str(out), *GOOD]) == 1
    finally:
        tmp_path.chmod(0o700)
    assert "cannot write in" in capsys.readouterr().err
    assert out.read_text() == "old\n" and sorted(p.name for p in tmp_path.iterdir()) == ["install-block.json"]


def test_a_failed_write_leaves_the_old_block_and_no_temporary_file(ib, tmp_path, capsys, monkeypatch):
    out = tmp_path / "install-block.json"
    out.write_text("old\n")

    def broken(*a, **k):
        raise OSError(28, "No space left on device")
    monkeypatch.setitem(ib["write_block"].__globals__, "os", type("os", (), {
        "fdopen": staticmethod(os.fdopen), "chmod": staticmethod(os.chmod), "replace": staticmethod(broken)}))
    assert ib["main"]([str(out), *GOOD]) == 1
    assert "No space left on device" in capsys.readouterr().err
    assert out.read_text() == "old\n" and [p.name for p in tmp_path.iterdir()] == ["install-block.json"]


def test_an_old_block_is_replaced_whole_readable_by_others(ib, tmp_path):
    out = tmp_path / "install-block.json"
    out.write_text('{"install": {"tag": "v0.5.0"}, "x": ' + "1" * 5000 + "}")
    assert ib["main"]([str(out), *GOOD]) == 0
    assert json.loads(out.read_text())["install"]["tag"] == "v0.6.0" and out.read_text().endswith("}\n")
    assert out.stat().st_mode & 0o777 == 0o644
    assert [p.name for p in tmp_path.iterdir()] == ["install-block.json"]


def test_a_refused_block_never_touches_an_old_one(ib, tmp_path):
    out = tmp_path / "install-block.json"
    out.write_text("old\n")
    assert ib["main"]([str(out), *with_part(3, "x")]) == 1
    assert out.read_text() == "old\n"


@pytest.mark.parametrize("argv", [[], ["--check"], ["--check", "a", "b", "c"], ["--help"],
                                  ["--out", *GOOD], ["a", *GOOD, "extra"]])
def test_the_wrong_arguments_show_the_usage(ib, capsys, argv):
    assert ib["main"](argv) == 2
    err = capsys.readouterr().err
    assert err.startswith("usage: install_block.py OUT_FILE") and "--check FILE [VERSION]" in err


# ------------------------------------------------------------ reading a block back (--check)

def test_a_written_block_reads_back_good(ib, tmp_path, capsys):
    out = tmp_path / "install-block.json"
    assert ib["main"]([str(out), *GOOD]) == 0
    assert ib["main"](["--check", str(out)]) == 0
    assert ib["main"](["--check", str(out), "0.6.0"]) == 0
    assert ib["main"](["--check", str(out), "v0.6.0"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "install block good: tw-s3:0.6.0 from an-owner/tidewater-s3 v0.6.0, port 21102"] * 3
    assert ib["read_block"](out) == ib["block"](*GOOD)


def test_a_block_of_another_release_is_refused_with_the_version(ib, tmp_path, capsys):
    out = put(tmp_path / "b.json", {"install": good_doc(ib)})
    assert ib["main"](["--check", str(out), "0.7.0"]) == 1
    assert "is the release 'v0.6.0', not v0.7.0" in capsys.readouterr().err


def test_a_missing_file_is_said_plainly(ib, tmp_path, capsys):
    assert ib["main"](["--check", str(tmp_path / "install-block.json")]) == 1
    err = capsys.readouterr().err
    assert err.startswith("install block not good: ") and err.rstrip().endswith("does not exist")


def test_a_folder_is_not_a_block(ib, tmp_path, capsys):
    assert ib["main"](["--check", str(tmp_path)]) == 1
    assert "is a folder, not a file" in capsys.readouterr().err


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads anything")
def test_an_unreadable_file_is_said_plainly(ib, tmp_path, capsys):
    out = put(tmp_path / "b.json", {"install": good_doc(ib)})
    out.chmod(0)
    try:
        assert ib["main"](["--check", str(out)]) == 1
    finally:
        out.chmod(0o600)
    assert "cannot read" in capsys.readouterr().err


def test_a_file_that_is_not_utf8_is_said_plainly(ib, tmp_path, capsys):
    out = tmp_path / "b.json"
    out.write_bytes(b'{"install": {"undo": "' + bytes([0xFF, 0xFE]) + b'"}}')
    assert ib["main"](["--check", str(out)]) == 1
    assert "is not UTF-8 text" in capsys.readouterr().err


@pytest.mark.parametrize("text, line", [("", 1), ("{", 1), ('{"install": {"port": 21102,}}', 1),
                                        ('{"install":\n  {"tag": v0.6.0}}', 2), ("NaN-ish", 1),
                                        ('{"install": {}}\n{"install": {}}', 2)])
def test_text_that_is_not_json_is_said_with_its_line(ib, tmp_path, capsys, text, line):
    out = tmp_path / "b.json"
    out.write_text(text, encoding="utf-8")
    assert ib["main"](["--check", str(out)]) == 1
    err = capsys.readouterr().err
    assert f"is not JSON (line {line})" in err and "Traceback" not in err


@pytest.mark.parametrize("doc", [[], "install", 5, None, {}, {"install": []}, {"install": "x"}, {"install": None},
                                 {"block": {}}, {"install": {}, "other": 1}])
def test_a_block_of_the_wrong_shape_is_refused(ib, tmp_path, capsys, doc):
    out = put(tmp_path / "b.json", doc)
    assert ib["main"](["--check", str(out)]) == 1
    assert 'must hold one object, {"install": {...}}' in capsys.readouterr().err


@pytest.mark.parametrize("key", ["repo", "tag", "asset", "sha256", "image", "port", "cloud", "plugin_id", "undo"])
def test_a_block_missing_a_part_names_it(ib, tmp_path, capsys, key):
    doc = good_doc(ib)
    del doc[key]
    assert ib["main"](["--check", str(put(tmp_path / "b.json", {"install": doc}))]) == 1
    assert f"the block has no {key}" in capsys.readouterr().err


def test_a_block_missing_several_parts_names_them_in_order(ib, tmp_path):
    with pytest.raises(ib["BlockRefused"], match="the block has no repo, port, undo"):
        ib["read_block"](put(tmp_path / "b.json", {"install": {k: v for k, v in good_doc(ib).items()
                                                               if k not in ("repo", "port", "undo")}}))


def test_a_block_with_parts_the_tools_list_does_not_take_names_them(ib, tmp_path):
    with pytest.raises(ib["BlockRefused"], match="does not take: 1, extra"):
        ib["read_block"](put(tmp_path / "b.json", {"install": good_doc(ib, extra=True, **{"1": 2})}))


@pytest.mark.parametrize("changes, words", [
    ({"port": "21102"}, "whole number"), ({"port": 21102.0}, "whole number"), ({"port": True}, "whole number"),
    ({"port": None}, "whole number"), ({"port": 80}, "1024 to 65535"),
    ({"cloud": "none"}, "the cloud must be 'aws'"), ({"cloud": "gcp"}, "the cloud must be 'aws'"),
    ({"cloud": None}, "the cloud must be 'aws'"),
    ({"plugin_id": "s3-sample"}, "the plug-in id must be 's3'"), ({"plugin_id": None}, "the plug-in id must be 's3'"),
    ({"undo": "x" * 201}, "1 to 200 characters"), ({"undo": "   "}, "1 to 200 characters"),
    ({"undo": None}, "1 to 200 characters"), ({"undo": ["a"]}, "1 to 200 characters"),
    ({"sha256": SHA.upper()}, "64 lowercase hex"), ({"sha256": 7}, "64 lowercase hex"),
    ({"repo": "a/.."}, "owner/name"), ({"repo": ["a/b"]}, "owner/name"),
    ({"tag": "v0.6.1"}, "are not the release"), ({"tag": 6}, "release tag"),
    ({"image": "a//tw-s3:0.6.0"}, "name:tag"), ({"image": {"name": "tw-s3"}}, "name:tag"),
    ({"asset": "tw-s3-0.6.0-image.tar.gz"}, "are not the release"), ({"asset": None}, "plain file name"),
])
def test_a_block_with_a_wrong_part_names_it(ib, tmp_path, capsys, changes, words):
    out = put(tmp_path / "b.json", {"install": good_doc(ib, **changes)})
    assert ib["main"](["--check", str(out)]) == 1
    err = capsys.readouterr().err
    assert words in err and "Traceback" not in err


def test_an_undo_of_its_own_words_reads_back_as_written(ib, tmp_path):
    doc = ib["read_block"](put(tmp_path / "b.json", {"install": good_doc(ib, undo="Run tw-s3 uninstall.")}))
    assert doc["undo"] == "Run tw-s3 uninstall."


def test_the_checker_runs_as_a_script_outside_the_project(tmp_path):
    out = tmp_path / "install-block.json"

    def run(*a):
        return subprocess.run([sys.executable, "-I", str(SCRIPT), *a], capture_output=True, text=True, timeout=60,
                              check=False, cwd=tmp_path)
    assert run(str(out), *GOOD).returncode == 0
    done = run("--check", str(out), "0.6.0")
    assert done.returncode == 0 and done.stdout.startswith("install block good:") and done.stderr == ""
    out.write_text("{")
    done = run("--check", str(out))
    assert done.returncode == 1 and done.stderr.startswith("install block not good:") and "Traceback" not in done.stderr
    done = run(str(tmp_path / "gone" / "b.json"), *GOOD)
    assert done.returncode == 1 and "does not exist" in done.stderr and "Traceback" not in done.stderr


# ------------------------------------------------------------ the plug-in manifest (/v1/plugin.json)

@pytest.fixture
def sample(tmp_path, monkeypatch):
    import boto3

    def no_session(*a, **k):
        raise AssertionError("the test made a boto3 session")
    monkeypatch.setattr(boto3, "Session", no_session)
    monkeypatch.setattr(boto3, "client", no_session)
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path / "state")
    yield sm
    sm.close()


def service(sample, settings=None):
    s = settings or sample.settings
    tool = BucketsTool(s, sample.aws, sample.state, clock=lambda: NOW.timestamp())
    return S3Service(tool, SECRET, tool_id=s.plugin_id, openapi_doc=openapi_doc(), clock=lambda: NOW.timestamp())


def test_the_manifest_has_the_fields_the_console_reads(sample):
    status, m = service(sample).handle("GET", "/v1/plugin.json")
    assert status == 200 and serve.check_manifest(m) == []
    assert {"contract", "id", "name", "version", "base_url", "section", "openapi", "tabs", "request_types", "agents",
            "now_checks", "settings"} <= set(m)
    assert m["contract"] == serve.CONTRACT == "v1" and m["version"] == __version__
    assert json.loads(json.dumps(m)) == m      # plain JSON all the way down


def test_the_manifest_keys_are_unique_and_belong_to_the_plugin_id(sample):
    s = Settings(plugin_id="s3-team", org_accounts={"lab": ACCOUNT})
    m = service(sample, s).handle("GET", "/v1/plugin.json")[1]
    keys = [t["key"] for t in m["tabs"]]
    assert m["id"] == "s3-team" and len(keys) == len(set(keys)) == 6
    assert all(k == "s3-team" or k.startswith("s3-team-") for k in keys)
    assert [a["key"] for a in m["agents"]] == ["s3-team-check"] and m["now_checks"][0]["key"] == "s3-team"


def test_every_page_and_form_the_manifest_names_is_served(sample):
    svc = service(sample)
    m = svc.handle("GET", "/v1/plugin.json")[1]
    header = console_header(SECRET, "sam-rivera", ("admin",), sample.settings.plugin_id, seconds=120,
                            now=NOW.timestamp())
    paths = [t["page"]["source"] for t in m["tabs"]] + [r["form"] for r in m["request_types"]] + [m["openapi"]]
    for path in paths:
        status, doc = svc.handle("GET", path, headers=header)
        assert status == 200, (path, doc)


def test_the_sample_manifest_says_so_and_the_live_one_does_not(sample):
    tool = service(sample).tool
    assert tool.manifest()["name"] == "S3 buckets (sample data)"
    tool.sample = False
    assert tool.manifest()["name"] == "S3 buckets" and tool.manifest()["version"] == __version__


def test_home_lead_is_only_in_the_manifest_when_set(sample):
    on = service(sample, Settings(home_lead=True)).tool.manifest()
    off = service(sample, Settings(home_lead=False)).tool.manifest()
    assert on["home"] == {"lead": f"{on['id']}-overview"} and "home" not in off


def test_the_container_answers_as_the_plugin_id_in_the_install_block(ib, tmp_path):
    assert image.container_env(tmp_path)["TW_S3_PLUGIN_ID"] == ib["block"](*GOOD)["plugin_id"]
