"""Install, registration and the install block.

tw-s3 install in a temp home (conftest gives every test a fresh HOME) against a made-up console on 127.0.0.1:
the first install, running it again, a missing or changed token, a console in a container, a console that has
to be started, and every refusal; then the release's install block writer (scripts/install_block.py).
No AWS calls; nothing leaves 127.0.0.1.
"""

from __future__ import annotations

import io
import json
import os
import runpy
import socket
import stat
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from tidewater_s3 import cli, image
from tidewater_s3.cli import EXIT_FAILED, EXIT_OK
from tidewater_toolkit import console as kit_console

ROOT = Path(__file__).resolve().parents[1]
CONTAINER_DIR = "/tidewater-test-console-settings/plugins.d"   # a path only the console's container has


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(argv, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def steps(doc):
    return {s["what"]: s["state"] for s in doc["steps"]}


def detail(doc, what):
    return next(s["detail"] for s in doc["steps"] if s["what"] == what)


@pytest.fixture(autouse=True)
def no_machine_console_settings(monkeypatch):
    """The machine's own console address, plug-ins folder and tool settings never reach these tests."""
    for key in list(os.environ):
        if key.startswith("TW_S3_") or key in (kit_console.CONSOLE_URL_ENV, kit_console.PLUGINS_DIR_ENV):
            monkeypatch.delenv(key)


@pytest.fixture
def home():
    return Path(os.environ["HOME"])


@pytest.fixture
def token(home):
    return home / ".config" / "tidewater-console" / "tokens" / "buckets.token"


@pytest.fixture
def local_plugins(home):
    return home / ".config" / "tidewater-console" / "plugins.d"


@pytest.fixture
def rules():
    return Path(os.environ["TIDEWATER_TAGS_FILE"])


class Console:
    """A made-up free console: answers GET /v1/console.json (once ready exists, when set)."""

    def __init__(self, plugins_dir: str) -> None:
        self.plugins_dir = plugins_dir
        self.contract = "v1"
        self.status = 200
        self.body: bytes | None = None
        self.ready: Path | None = None
        self.url = ""

    def answer(self) -> bytes:
        if self.body is not None:
            return self.body
        return json.dumps({"contract": self.contract, "version": "9.9.9", "plugins_dir": self.plugins_dir}).encode()


@pytest.fixture
def console(local_plugins):
    c = Console(str(local_plugins))

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            ok = self.path == "/v1/console.json" and (c.ready is None or c.ready.exists())
            self.send_response(c.status if ok else 404)
            self.end_headers()
            if ok:
                self.wfile.write(c.answer())

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    c.url = f"http://127.0.0.1:{server.server_address[1]}"
    yield c
    server.shutdown()
    server.server_close()


@pytest.fixture
def closed_url():
    """A 127.0.0.1 address where nothing answers."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    return f"http://127.0.0.1:{port}"


def settings_file(tmp_path, text=""):
    path = tmp_path / "s.toml"
    path.write_text(text)
    return str(path)


def install(url, *extra):
    code, out, _ = run(["install", "--console-url", url, "--json", *extra])
    return code, json.loads(out), out


def files_under(folder: Path):
    return sorted(str(p.relative_to(folder)) for p in folder.rglob("*"))


# ------------------------------------------------------------ the first install, in an empty home

def test_first_install_dry_run_changes_nothing_in_an_empty_home(home, console, rules):
    before = files_under(home)
    code, doc, _ = install(console.url)
    assert code == EXIT_OK and doc["status"] == "planned"
    assert doc["message"] == "Dry run: nothing changed. Add --apply to do this."
    assert steps(doc) == {"token file": "would", "console": "ok", "plug-in file": "would"}
    assert "version 9.9.9 answers" in detail(doc, "console")
    assert detail(doc, "plug-in file") == f"write {home}/.config/tidewater-console/plugins.d/buckets.json"
    assert doc["tag_rules"] == {"file": str(rules), "started": False, "would_start": True}
    assert doc["written"] == [] and doc["service_install"] == [
        "mkdir -p ~/.config/systemd/user", "cp buckets-serve.service ~/.config/systemd/user/",
        "systemctl --user daemon-reload", "systemctl --user enable --now buckets-serve.service"]
    assert files_under(home) == before and not rules.exists()


def test_first_install_apply_makes_the_token_plug_in_file_unit_and_tag_rules(home, console, token, local_plugins,
                                                                              rules, tmp_path):
    units = tmp_path / "units"
    code, doc, out = install(console.url, "--apply", "--dir", str(units))
    assert code == EXIT_OK and doc["status"] == "done" and doc["message"] == "Done."
    assert steps(doc) == {"token file": "done", "console": "ok", "plug-in file": "done"}
    # The token: owner-only, in an owner-only folder, random, and never in the answer.
    assert stat.S_IMODE(token.stat().st_mode) == 0o600 and stat.S_IMODE(token.parent.stat().st_mode) == 0o700
    secret = token.read_text().strip()
    assert len(secret) >= 40 and secret not in out
    # The plug-in file the console reads: owner-only, the tool's address, the token by path only.
    plug = local_plugins / "buckets.json"
    assert doc["plug_in_file"] == str(plug) and stat.S_IMODE(plug.stat().st_mode) == 0o600
    assert json.loads(plug.read_text()) == {"id": "buckets", "base_url": "http://127.0.0.1:21101",
                                            "manifest": "/v1/plugin.json",
                                            "token_file": "~/.config/tidewater-console/tokens/buckets.token"}
    assert sorted(p.name for p in local_plugins.iterdir()) == ["buckets.json"]   # no half-written file left
    # The unit keeps tw-s3 serve running; the shared tag rules start with Owner required.
    assert doc["written"] == [str(units / n) for n in ("buckets-serve.service", "buckets-check.service",
                                                       "buckets-check.timer")]
    unit = (units / "buckets-serve.service").read_text()
    assert "ExecStart=/usr/bin/env tw-s3 serve\n" in unit and "Restart=on-failure" in unit
    assert doc["tag_rules"] == {"file": str(rules), "started": True, "would_start": False}
    assert "Owner" in rules.read_text()


def test_install_text_says_each_step_in_plain_words(console, rules, tmp_path):
    code, out, _ = run(["install", "--console-url", console.url])
    assert code == EXIT_OK
    assert f"Console: {console.url}" in out and "token file (dry run): make" in out
    assert f"Tag rules: would start {rules} with Owner required" in out
    assert "keep \x60tw-s3 serve\x60 running" in out
    assert "Add --dir DIR to write a systemd unit (buckets-serve.service) that keeps it running, and the " \
           "nightly check's timer (buckets-check.timer)." in out
    code, out, _ = run(["install", "--console-url", console.url, "--apply", "--dir", str(tmp_path / "u")])
    assert code == EXIT_OK and "token file (done): made" in out and "plug-in file (done): wrote" in out
    assert f"Tag rules: started {rules}" in out
    assert f"Units written: {tmp_path / 'u' / 'buckets-serve.service'}, " in out
    assert ". To install them, in that folder:" in out
    assert "  systemctl --user enable --now buckets-serve.service" in out
    assert "  cp buckets-check.service buckets-check.timer ~/.config/systemd/user/" in out
    assert out.rstrip().endswith("  systemctl --user enable --now buckets-check.timer")


# ------------------------------------------------------------ running it again

def test_running_install_again_changes_nothing(console, token, local_plugins, rules, tmp_path):
    assert install(console.url, "--apply")[1]["status"] == "done"
    secret, plug = token.read_bytes(), (local_plugins / "buckets.json").read_bytes()
    rules_text, token_time = rules.read_text(), token.stat().st_mtime_ns
    code, doc, _ = install(console.url, "--apply")
    assert code == EXIT_OK and doc["status"] == "unchanged" and doc["message"] == "Already set up: nothing changed."
    assert steps(doc) == {"token file": "ok", "console": "ok", "plug-in file": "ok"}
    assert doc["tag_rules"] == {"file": str(rules), "started": False, "would_start": False}
    assert token.read_bytes() == secret and token.stat().st_mtime_ns == token_time
    assert (local_plugins / "buckets.json").read_bytes() == plug and rules.read_text() == rules_text
    code, doc, _ = install(console.url)                     # the dry run agrees
    assert code == EXIT_OK and doc["status"] == "unchanged" and doc["message"] == "Already set up: nothing to do."
    code, out, _ = run(["install", "--console-url", console.url])
    assert "token file (already so)" in out and f"Tag rules: {rules} is there already; left as it is." in out


def test_a_missing_token_is_made_again_and_the_plug_in_file_kept(console, token, local_plugins):
    install(console.url, "--apply")
    old, plug = token.read_text(), (local_plugins / "buckets.json").read_bytes()
    token.unlink()
    code, doc, _ = install(console.url)
    assert code == EXIT_OK and doc["status"] == "planned" and not token.exists()
    assert steps(doc) == {"token file": "would", "console": "ok", "plug-in file": "ok"}
    code, doc, _ = install(console.url, "--apply")
    assert code == EXIT_OK and doc["status"] == "done" and steps(doc)["token file"] == "done"
    assert token.read_text() != old and stat.S_IMODE(token.stat().st_mode) == 0o600
    assert (local_plugins / "buckets.json").read_bytes() == plug


def test_a_missing_token_folder_is_made_owner_only(console, token):
    install(console.url, "--apply")
    token.unlink()
    token.parent.rmdir()
    assert install(console.url, "--apply")[1]["status"] == "done"
    assert stat.S_IMODE(token.parent.stat().st_mode) == 0o700 and token.is_file()


def test_an_old_plug_in_file_is_replaced(console, local_plugins, tmp_path):
    install(console.url, "--apply")
    moved = settings_file(tmp_path, "serve_port = 21109\n")
    code, doc, _ = install(console.url, "--settings", moved)
    assert code == EXIT_OK and doc["status"] == "planned" and detail(doc, "plug-in file").startswith("replace ")
    code, doc, _ = install(console.url, "--settings", moved, "--apply")
    assert code == EXIT_OK and doc["status"] == "done" and detail(doc, "plug-in file").startswith("replaced ")
    assert json.loads((local_plugins / "buckets.json").read_text())["base_url"] == "http://127.0.0.1:21109"


def test_a_plug_in_file_someone_broke_is_written_again(console, local_plugins):
    install(console.url, "--apply")
    (local_plugins / "buckets.json").write_text("{half")
    code, doc, _ = install(console.url, "--apply")
    assert code == EXIT_OK and doc["status"] == "done"
    assert json.loads((local_plugins / "buckets.json").read_text())["id"] == "buckets"


def test_a_tag_rules_file_already_there_is_never_changed(console, rules, tmp_path):
    rules.write_text("# my own rules\n")
    code, doc, _ = install(console.url, "--apply")
    assert code == EXIT_OK and doc["tag_rules"] == {"file": str(rules), "started": False, "would_start": False}
    assert rules.read_text() == "# my own rules\n"
    own = tmp_path / "rules" / "tags.toml"
    code, doc, _ = install(console.url, "--settings", settings_file(tmp_path, f'tag_rules_file = "{own}"\n'),
                           "--apply")
    assert doc["tag_rules"]["file"] == str(own) and doc["tag_rules"]["started"] and "Owner" in own.read_text()


def test_the_sample_install_runs_again_without_change(console, local_plugins, token, tmp_path):
    code, doc, _ = install(console.url, "--sample", "--apply", "--dir", str(tmp_path / "u"))
    assert code == EXIT_OK and doc["status"] == "done"
    assert json.loads((local_plugins / "s3-sample.json").read_text())["id"] == "s3-sample"
    assert "tw-s3 serve --sample" in (tmp_path / "u" / "s3-sample-serve.service").read_text()
    code, doc, _ = install(console.url, "--sample", "--apply")
    assert code == EXIT_OK and doc["status"] == "unchanged" and not (local_plugins / "buckets.json").exists()
    token.unlink()                                          # the sample shares the tool's token file
    assert steps(install(console.url, "--sample")[1])["token file"] == "would"


# ------------------------------------------------------------ a console in a container

def test_a_console_in_a_container_without_its_folder_here_needs_the_setting(console, token, home):
    console.plugins_dir = CONTAINER_DIR
    code, doc, _ = install(console.url)
    assert code == EXIT_OK and doc["status"] == "needs-console"        # a dry run only reports
    assert kit_console.PLUGINS_DIR_ENV in doc["message"] and doc["plug_in_file"] is None
    assert not token.exists()
    code, doc, _ = install(console.url, "--apply")
    assert code == EXIT_FAILED and doc["status"] == "needs-console"
    assert steps(doc)["plug-in file"] == "needs" and CONTAINER_DIR in detail(doc, "plug-in file")
    assert not (home / ".config" / "tidewater-console" / "plugins.d").exists()


def test_a_console_in_a_container_gets_its_own_copy_of_the_token(console, token, local_plugins):
    console.plugins_dir = CONTAINER_DIR
    local_plugins.mkdir(parents=True)                       # its settings folder, mounted from here
    code, doc, _ = install(console.url)
    assert code == EXIT_OK and steps(doc)["token for the console"] == "would"
    assert f"the console reads it as {CONTAINER_DIR}/tokens/buckets.token" in detail(doc, "token for the console")
    code, doc, out = install(console.url, "--apply")
    copy = local_plugins / "tokens" / "buckets.token"
    assert code == EXIT_OK and doc["status"] == "done" and detail(doc, "token for the console").startswith("copied")
    assert copy.read_bytes() == token.read_bytes() and token.read_text().strip() not in out
    assert stat.S_IMODE(copy.stat().st_mode) == 0o600 and stat.S_IMODE(copy.parent.stat().st_mode) == 0o700
    assert json.loads((local_plugins / "buckets.json").read_text())["token_file"] == \
        f"{CONTAINER_DIR}/tokens/buckets.token"
    code, doc, _ = install(console.url, "--apply")          # again: in step, nothing changed
    assert doc["status"] == "unchanged" and steps(doc)["token for the console"] == "ok"
    token.unlink()                                          # a new token: the copy is renewed
    code, doc, _ = install(console.url, "--apply")
    assert code == EXIT_OK and detail(doc, "token for the console").startswith("renewed")
    assert copy.read_bytes() == token.read_bytes()


def test_the_plug_ins_folder_setting_wins(console, tmp_path, monkeypatch):
    console.plugins_dir = CONTAINER_DIR
    mounted = tmp_path / "mounted"
    monkeypatch.setenv(kit_console.PLUGINS_DIR_ENV, str(mounted))
    code, doc, _ = install(console.url, "--apply")
    assert code == EXIT_OK and doc["plug_in_file"] == str(mounted / "buckets.json")
    assert (mounted / "tokens" / "buckets.token").is_file()


def test_a_console_on_this_machine_whose_folder_is_not_made_yet(console, home, local_plugins):
    console.plugins_dir = "~/.config/tidewater-console/plugins.d"     # as the console says it, not made yet
    code, doc, _ = install(console.url, "--apply")
    assert code == EXIT_OK and doc["status"] == "done" and "token for the console" not in steps(doc)
    assert (local_plugins / "buckets.json").is_file()


# ------------------------------------------------------------ no console yet: start it, or say what is needed

def test_no_console_dry_run_says_how_to_start_it(closed_url):
    code, doc, _ = install(closed_url)
    assert code == EXIT_OK and doc["status"] == "planned"
    assert detail(doc, "console") == f"no console answers at {closed_url}; start it with: tidewater-console start"
    assert detail(doc, "plug-in file") == "write it once the console answers"


def test_no_console_and_no_start_command(closed_url, tmp_path):
    none = settings_file(tmp_path, "console_start = []\n")
    code, doc, _ = install(closed_url, "--settings", none)
    assert code == EXIT_OK and detail(doc, "console") == f"no console answers at {closed_url}"
    code, doc, _ = install(closed_url, "--settings", none, "--apply")
    assert code == EXIT_FAILED and doc["status"] == "needs-console" and detail(doc, "console") == "no start command is set"
    assert "Install the free console (package tidewater-console)" in doc["message"]


def test_a_console_that_answers_with_an_error_counts_as_none(console):
    console.status = 500
    code, doc, _ = install(console.url)
    assert code == EXIT_OK and detail(doc, "console").startswith("no console answers")


def write_command(tmp_path, body):
    script = tmp_path / "start-console"
    script.write_text("#!/bin/sh\n" + body + "\n")
    script.chmod(0o700)
    return script


def test_the_start_command_starts_the_console_then_install_plugs_in(console, local_plugins, tmp_path):
    flag = tmp_path / "started"
    console.ready = flag                                    # answers only once started
    start = write_command(tmp_path, 'touch "$1"')
    s = settings_file(tmp_path, f'console_start = ["{start}", "{flag}"]\n')
    code, doc, _ = install(console.url, "--settings", s, "--apply")
    assert code == EXIT_OK and doc["status"] == "done", doc
    assert steps(doc)["console"] == "done" and detail(doc, "console") == f"started; it answers at {console.url}"
    assert flag.exists() and (local_plugins / "buckets.json").is_file()
    code, doc, _ = install(console.url, "--settings", s, "--apply")    # running: not started again
    assert doc["status"] == "unchanged" and steps(doc)["console"] == "ok"


def test_a_start_command_that_fails_is_named(closed_url, tmp_path):
    start = write_command(tmp_path, "exit 3")
    code, doc, _ = install(closed_url, "--settings", settings_file(tmp_path, f'console_start = ["{start}"]\n'), "--apply")
    assert code == EXIT_FAILED and doc["status"] == "needs-console"
    assert detail(doc, "console") == "the console's start command ended with exit 3"


def test_a_start_command_that_hangs_is_named(closed_url, tmp_path, monkeypatch):
    start = write_command(tmp_path, "exit 0")

    def hangs(*a, **k):
        raise subprocess.TimeoutExpired(str(start), 120)
    monkeypatch.setattr(kit_console.subprocess, "run", hangs)
    code, doc, _ = install(closed_url, "--settings", settings_file(tmp_path, f'console_start = ["{start}"]\n'), "--apply")
    assert code == EXIT_FAILED and detail(doc, "console") == "the console's start command did not finish (TimeoutExpired)"


def test_a_console_started_that_never_answers(closed_url, tmp_path, monkeypatch):
    start = write_command(tmp_path, "exit 0")
    real, naps = kit_console.ensure, []

    def ensure(plug_in, url, **kw):
        return real(plug_in, url, wait_seconds=3, sleep=naps.append, **kw)
    monkeypatch.setattr(kit_console, "ensure", ensure)
    code, doc, _ = install(closed_url, "--settings", settings_file(tmp_path, f'console_start = ["{start}"]\n'), "--apply")
    assert code == EXIT_FAILED and naps == [1.0, 1.0, 1.0]
    assert detail(doc, "console") == f"the console was started but does not answer at {closed_url} yet"


# ------------------------------------------------------------ refusals

@pytest.mark.parametrize("url", ["ftp://127.0.0.1:21090", "http://", "not an address"])
def test_a_console_address_that_is_not_http_is_refused(url):
    code, out, _ = run(["install", "--console-url", url, "--json"])
    doc = json.loads(out)
    assert code == EXIT_FAILED and doc["error"] == "console" and "must be http:// or https://" in doc["message"]


def test_a_console_address_setting_that_is_not_http_is_refused(tmp_path):
    code, out, _ = run(["install", "--settings", settings_file(tmp_path, 'console_url = "ftp://x"\n'), "--json"])
    doc = json.loads(out)
    assert code == EXIT_FAILED and doc["error"] == "settings" and "console_url" in doc["message"]


def test_the_console_address_from_the_environment_is_used(console, monkeypatch):
    monkeypatch.setenv(kit_console.CONSOLE_URL_ENV, console.url + "/")
    code, out, _ = run(["install", "--json"])
    assert code == EXIT_OK and json.loads(out)["console_url"] == console.url


def test_a_console_speaking_another_contract_is_refused(console, token):
    console.contract = "v2"
    code, doc, _ = install(console.url, "--apply")
    assert code == EXIT_FAILED and doc["error"] == "console"
    assert doc["message"] == f"the console at {console.url} speaks contract 'v2'; this tool speaks 'v1'"
    console.body = b"[1, 2]"
    code, doc, _ = install(console.url)
    assert code == EXIT_FAILED and "speaks contract None" in doc["message"]


def test_something_that_is_not_a_console_is_refused(console, local_plugins):
    console.body = b"<html>a router page</html>"
    code, doc, _ = install(console.url, "--apply")
    assert code == EXIT_FAILED and doc["error"] == "console"
    assert doc["message"] == f"something answers at {console.url}/v1/console.json, but not with JSON"
    code, _, err = run(["install", "--console-url", console.url])
    assert code == EXIT_FAILED and "not with JSON" in err
    assert not local_plugins.exists()


def test_a_console_on_another_machine_is_left_to_its_own_page(monkeypatch, token):
    real = kit_console.ensure

    def ensure(plug_in, url, **kw):
        return real(plug_in, url, fetch=lambda u: {"contract": "v1", "version": "9.9.9"}, **kw)
    monkeypatch.setattr(kit_console, "ensure", ensure)
    code, doc, _ = install("http://192.0.2.10:21090", "--apply")     # a documentation-only address
    assert code == EXIT_FAILED and doc["status"] == "needs-console"
    assert detail(doc, "plug-in file") == "the console is on another machine: add the tool on its Operate > Services page"
    assert doc["plug_in_file"] is None


def test_a_bad_plug_in_id_setting_is_refused(tmp_path):
    code, out, _ = run(["install", "--settings", settings_file(tmp_path, 'plugin_id = "Bad_Id"\n'), "--json"])
    assert code == EXIT_FAILED and json.loads(out)["error"] == "settings"


def test_the_kit_reads_an_unreachable_console_and_its_folders_plainly(tmp_path):
    from urllib.error import HTTPError

    def refuses(url):
        raise HTTPError(url, 403, "Forbidden", {}, None)
    assert kit_console.find_console("http://127.0.0.1:9", refuses) is None
    locked = tmp_path / "locked"
    locked.mkdir(mode=0o500)
    try:
        assert kit_console.plug_in_folders({"plugins_dir": str(locked / "plugins.d")}) is None or os.geteuid() == 0
    finally:
        locked.chmod(0o700)
    assert kit_console.start_console([]) == "no start command is set"
    assert kit_console.start_console(["no-such-console-command-here"]).endswith("is not installed on this machine")


# ------------------------------------------------------------ the container's entry point

def test_the_image_entry_point_runs_as_a_module(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["tidewater_s3.image", "--version"])
    sys.modules.pop("tidewater_s3.image", None)
    try:
        with pytest.raises(SystemExit) as done:
            runpy.run_module("tidewater_s3.image", run_name="__main__")
    finally:
        sys.modules["tidewater_s3.image"] = image
    assert done.value.code == 0 and "(install contract v1)" in capsys.readouterr().out


# ------------------------------------------------------------ the release's install block

@pytest.fixture
def block_writer():
    return runpy.run_path(str(ROOT / "scripts" / "install_block.py"))


SHA = "0" * 63 + "f"


def good_args(out):
    return [str(out), "an-owner/tidewater-s3", "v0.6.0", "tw-s3-0.6.0-image.tar", SHA, "tw-s3:0.6.0", "21102"]


def test_the_install_block_is_what_the_console_accepts(block_writer, tmp_path):
    out = tmp_path / "install-block.json"
    assert block_writer["main"](good_args(out)) == 0
    assert out.read_text().endswith("}\n")
    block = json.loads(out.read_text())["install"]
    assert block == {"repo": "an-owner/tidewater-s3", "tag": "v0.6.0", "asset": "tw-s3-0.6.0-image.tar",
                     "sha256": SHA, "image": "tw-s3:0.6.0", "port": 21102, "cloud": "aws", "plugin_id": "s3",
                     "undo": block["undo"]}
    assert isinstance(block["port"], int) and len(block["undo"]) <= 200


def test_the_install_block_matches_the_container_and_the_default_names(block_writer, tmp_path):
    from tidewater_s3.settings import Settings
    out = tmp_path / "b.json"
    block_writer["main"](good_args(out))
    block = json.loads(out.read_text())["install"]
    assert block["plugin_id"] == image.container_env(tmp_path)["TW_S3_PLUGIN_ID"]
    assert Settings().role_name in block["undo"] and Settings().runner_user_name in block["undo"]


@pytest.mark.parametrize("index, value, words", [
    (1, "no-slash", "owner/name"),
    (2, "0.6.0", "release tag"),
    (2, "v0.6.0 rc", "release tag"),
    (3, "../tw-s3-0.6.0-image.tar", "plain file name"),
    (4, "ABC", "64 lowercase hex"),
    (4, "F" * 64, "64 lowercase hex"),
    (5, "Tw-S3", "name:tag"),
    (5, "tw-s3:0.5.0", "are not the release"),
    (3, "tw-s3-image.tar", "are not the release"),
    (6, "eighty", "whole number"),
    (6, "80", "1024 to 65535"),
    (6, "70000", "1024 to 65535"),
])
def test_an_install_block_the_console_would_refuse_is_never_written(block_writer, tmp_path, capsys, index, value,
                                                                     words):
    out = tmp_path / "install-block.json"
    args = good_args(out)
    args[index] = value
    assert block_writer["main"](args) == 1
    assert words in capsys.readouterr().err and not out.exists()


def test_the_install_block_writer_needs_every_part(block_writer, tmp_path, capsys):
    assert block_writer["main"]([str(tmp_path / "b.json")]) == 2
    assert capsys.readouterr().err.startswith("usage: install_block.py")
    with pytest.raises(block_writer["BlockRefused"], match="whole number"):
        block_writer["block"]("a/b", "v1.0", "x-1.0-image.tar", SHA, "x:1.0", True)


def test_the_install_block_writer_runs_as_a_script(tmp_path):
    out = tmp_path / "install-block.json"
    script = str(ROOT / "scripts" / "install_block.py")
    done = subprocess.run([sys.executable, "-I", script, *good_args(out)],
                          capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0 and done.stderr == "" and json.loads(out.read_text())["install"]["port"] == 21102
    bad = good_args(out)
    bad[4] = "x"
    done = subprocess.run([sys.executable, "-I", script, *bad], capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 1 and "install block not written" in done.stderr


def test_the_release_build_writes_the_block_with_the_writer():
    build = (ROOT / "scripts" / "build-image.sh").read_text()
    assert ('python3 scripts/install_block.py "$out/install-block.json" "$repo" "v$version" "$asset" "$sum" '
            '"$image" "$port"') in build
    assert 'python3 scripts/install_block.py --check "$out/install-block.json" "$version"' in build
    assert "<<'EOF'" not in build


# ------------------------------------------------------------ a token file serve and the console would refuse

def test_a_token_file_others_can_read_is_made_owner_only(console, token):
    install(console.url, "--apply")
    secret = token.read_bytes()
    token.chmod(0o644)
    code, doc, out = install(console.url)
    assert code == EXIT_OK and doc["status"] == "planned" and steps(doc)["token file"] == "would"
    assert steps(doc)["console"] == "would" and doc["message"] == "Dry run: nothing changed. Add --apply to do this."
    assert detail(doc, "token file") == f"make {token} readable by its owner only (others can read it)"
    assert stat.S_IMODE(token.stat().st_mode) == 0o644
    code, doc, out = install(console.url, "--apply")
    assert code == EXIT_OK and doc["status"] == "done" and doc["message"] == "Done."
    assert steps(doc)["token file"] == "done" and stat.S_IMODE(token.stat().st_mode) == 0o600
    assert token.read_bytes() == secret and secret.decode().strip() not in out
    from tidewater_toolkit.serve import read_token
    assert read_token(token) == secret.decode().strip()       # serve accepts it now
    assert install(console.url, "--apply")[1]["status"] == "unchanged"


def test_a_token_too_short_is_refused_plainly(console, token):
    install(console.url, "--apply")
    token.write_text("short\n")
    code, doc, out = install(console.url, "--apply")
    assert code == EXIT_FAILED and doc["status"] == "failed" and steps(doc)["token file"] == "needs"
    assert "too short" in detail(doc, "token file") and "delete the file and run install again" in doc["message"]
    assert "short\n" not in out.replace("too short", "")
    code, doc, _ = install(console.url)
    assert code == EXIT_OK and doc["status"] == "failed"                # a dry run only reports


def test_a_token_file_that_cannot_be_read_is_refused_plainly(console, token):
    install(console.url, "--apply")
    token.chmod(0o000)
    try:
        if os.access(token, os.R_OK):
            pytest.skip("running as a user who reads every file")
        code, doc, _ = install(console.url, "--apply")
    finally:
        token.chmod(0o600)
    assert code == EXIT_FAILED and steps(doc)["token file"] == "needs"
    assert detail(doc, "token file").startswith(f"{token} cannot be read")


def test_a_token_file_that_is_not_text_is_refused_plainly(console, token):
    install(console.url, "--apply")
    token.write_bytes(b"\xff\xfe" * 40)
    code, doc, _ = install(console.url, "--apply")
    assert code == EXIT_FAILED and detail(doc, "token file") == (
        f"{token} cannot be read (UnicodeDecodeError): delete the file and run install again")
