"""The sample hands out no setup file and no part of the one setup file for all tools: it has no setup at all.

So there is no made-up file somebody could upload to AWS by mistake, and nothing to mark as made up. If the sample ever gets a
setup, this test fails: its file and its part must then be ones AWS refuses. Started as the package starts it, by the user the
service runs as, where the real tool does give both. Offline, with the stand-ins of tests/test_setup_steps.py."""
from __future__ import annotations

import argparse
import io
import json
import time
from dataclasses import replace

import pytest
from signed_note import console_header
from test_setup_page import ASKED, pc  # noqa: F401 (pc is the fixture)
from test_setup_steps import TOKEN, Machine

from tidewater_s3 import cli
from tidewater_s3 import identity as ID
from tidewater_s3.connect import page as PAGE
from tidewater_s3.connect import routes as ROUTES

pytestmark = pytest.mark.skipif(not ID.shutil.which("openssl"), reason="needs the openssl command")
EVERY = (*PAGE.PATHS, *ROUTES.PATHS)


@pytest.fixture
def started(pc, tmp_path, monkeypatch):  # noqa: F811
    """Starts the service as the package does and gives what it answers an admin: the manifest, and each setup address."""
    token = tmp_path / "token"
    token.write_text(TOKEN)
    token.chmod(0o600)

    def start(flag, setting):
        said = {}

        def ask(service, host, port):       # in place of listening; the sample's folder is still there
            for path in ("/v1/plugin.json", *EVERY):
                headers = console_header(TOKEN, "owner", ("admin",), service.tool_id, now=time.time())
                get = path in ("/v1/plugin.json", PAGE.PREFIX)
                said[path] = service.handle("GET" if get else "POST", path, headers, b"" if get else json.dumps(ASKED).encode())
            raise ValueError("stop here")
        monkeypatch.setattr("tidewater_s3.web.make_server", ask)
        args = argparse.Namespace(sample=flag, sample_buckets=0, host=None, port=None, open=False, settings=str(pc.etc), json=False,
                                  command="serve")
        settings = replace(pc.settings(), sample=setting, token_file=str(token))
        cli._serve(args, settings, Machine(pc.w), io.StringIO(), io.StringIO())
        return said
    return start


@pytest.mark.parametrize("flag, setting", [(True, False), (False, True)], ids=["--sample", "the setting sample"])
def test_the_sample_gives_no_setup_file_and_no_part(started, flag, setting):
    said = started(flag, setting)
    status, manifest = said.pop("/v1/plugin.json")
    assert status == 200 and "sample data" in manifest["name"] and not {"setup_page", "setup_steps"} & set(manifest)
    assert {path: status for path, (status, _) in said.items()} == dict.fromkeys(EVERY, 404)
    assert "AWS::" not in json.dumps([doc for _, doc in said.values()])


def test_the_real_tool_started_the_same_way_gives_both(started):
    said = started(False, False)
    assert said["/v1/plugin.json"][1]["setup_page"] is True
    (file_status, file), (part_status, part) = said[PAGE.PREFIX + "/file"], said[PAGE.PREFIX + "/part"]
    assert (file_status, part_status) == (200, 200)
    assert "AWS::IAM::Role" in file["text"] and part["resources"]["S3Role"]["Type"] == "AWS::IAM::Role"
