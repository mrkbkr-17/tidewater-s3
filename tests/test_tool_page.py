"""S3's page before it is installed (page/): the build of the package accepts it, and its pictures can be made again."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest
from tidewater_toolkit import tool_page

ROOT = Path(__file__).resolve().parent.parent
PAGE = json.loads((ROOT / "page/page.json").read_text(encoding="utf-8"))
RECIPE = json.loads((ROOT / "page/shots.json").read_text(encoding="utf-8"))


def test_the_package_build_accepts_the_page_and_its_pictures():
    line, pictures = tool_page.from_folder(ROOT, "tidewater-s3", "1.0.0-1")
    assert len(tool_page.read(line, "tidewater-s3", "1.0.0-1")["shots"]) == len(pictures) == 3


def test_every_picture_of_the_page_is_one_the_script_makes():
    assert [s["name"] for s in PAGE["shots"]] == [s["name"] for s in RECIPE["shots"]]


def test_the_levels_are_the_two_s3_can_be_connected_with():
    assert [level["title"] for level in PAGE["levels"]] == ["View", "Manage"]


def the_script():
    spec = importlib.util.spec_from_file_location("page_shots", ROOT / "scripts/page_shots.py")
    page_shots = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(page_shots)
    return page_shots


def test_a_program_that_never_answers_did_not_start(monkeypatch, tmp_path):
    page_shots = the_script()
    monkeypatch.setattr(page_shots.time, "sleep", lambda seconds: None)
    silent = [sys.executable, "-c", "import signal; signal.pause()"]
    with pytest.raises(SystemExit, match="tool did not start"):
        with page_shots.server("tool", silent, tmp_path, f"http://127.0.0.1:{page_shots.free_port()}/", tmp_path):
            pytest.fail("the block ran without a program that answers")


def test_the_picture_check_finds_a_network_address_at_the_end_of_a_sentence():
    page_shots = the_script()
    address = page_shots.PRIVATE["a network address"]
    assert address.search("It answers at 203.0.113.25.") and address.search("203.0.113.25, open")
    assert not address.search("version 1.2.3.4.5")
