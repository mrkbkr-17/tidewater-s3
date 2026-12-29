"""A sample service stopped by a plain stop signal removes its made-up folder.

`tw-s3 serve --sample` keeps its made-up state in a new temporary folder and removes it when it stops. It did on
Ctrl-C only: a plain stop signal (SIGTERM, what kill, a container and systemd send) ended the process at once and the
folder stayed in the temp folder, one more for every start. Now the sample takes that signal as Ctrl-C.

The first tests start a real process, with a temp folder of its own. No AWS: sample mode reads nothing.
"""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from tidewater_s3 import cli

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start(tmp_path: Path) -> tuple[subprocess.Popen, Path]:
    """A sample service of its own, answering; and the temp folder it was given."""
    temp, home, port = tmp_path / "temp", tmp_path / "home", free_port()
    temp.mkdir()
    home.mkdir()
    keep = {k: v for k, v in os.environ.items() if not k.startswith(("AWS_", "TW_S3_", "TIDEWATER_", "BUCKETS_"))}
    env = {**keep, "HOME": str(home), "TMPDIR": str(temp), "AWS_EC2_METADATA_DISABLED": "true",
           "AWS_CONFIG_FILE": str(home / "none"), "AWS_SHARED_CREDENTIALS_FILE": str(home / "none"),
           "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}
    p = subprocess.Popen([sys.executable, "-m", "tidewater_s3.cli", "serve", "--sample", "--open", "--port", str(port)],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, cwd=home, stdin=subprocess.DEVNULL)
    try:
        for _ in range(240):
            if p.poll() is not None:
                break
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/v1/health", timeout=30):
                    return p, temp
            except (urllib.error.URLError, OSError):
                time.sleep(0.25)
        pytest.fail(f"the sample service did not start: {p.stdout.read().decode(errors='replace')[-3000:]}")
    except BaseException:
        p.kill()
        p.wait()
        raise


def stop(p: subprocess.Popen, sig: int) -> int:
    try:
        p.send_signal(sig)
        return p.wait(30)
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()
        p.stdout.close()


def folders(temp: Path) -> list[str]:
    return sorted(f.name for f in temp.glob("tw-s3-sample-*"))


def test_a_plain_stop_signal_removes_the_samples_folder(tmp_path):
    p, temp = start(tmp_path)
    assert len(folders(temp)) == 1          # the made-up state is there while it serves
    code = stop(p, signal.SIGTERM)
    assert folders(temp) == []
    assert code == 0                        # stopped in order, as on Ctrl-C; not ended by the signal (-15)


def test_ctrl_c_still_removes_it(tmp_path):
    p, temp = start(tmp_path)
    assert len(folders(temp)) == 1
    assert stop(p, signal.SIGINT) == 0
    assert folders(temp) == []


class Quiet:
    """A server that does nothing; what run_server is given."""
    closed = False

    def __init__(self, during=lambda: None):
        self.during = during

    def serve_forever(self):
        self.during()

    def server_close(self):
        self.closed = True


@pytest.fixture
def main_thread():
    if threading.current_thread() is not threading.main_thread():
        pytest.skip("signals are set in the main thread only")
    before = signal.getsignal(signal.SIGTERM)
    yield
    signal.signal(signal.SIGTERM, before)


def test_the_signal_is_taken_only_while_the_sample_serves(main_thread):
    before, seen = signal.getsignal(signal.SIGTERM), []
    server = Quiet(lambda: seen.append(signal.getsignal(signal.SIGTERM)))
    cli.run_sample_server(server)
    assert seen == [cli._stop_as_ctrl_c]
    assert signal.getsignal(signal.SIGTERM) is before       # put back as it was
    assert server.closed


def test_the_signal_ends_the_serving_and_closes_the_socket(main_thread):
    server = Quiet(lambda: (os.kill(os.getpid(), signal.SIGTERM), time.sleep(5)))
    started = time.monotonic()
    cli.run_sample_server(server)           # returns: no KeyboardInterrupt gets out, nothing is ended
    assert time.monotonic() - started < 4
    assert server.closed


def test_a_second_signal_ends_it_at_once_as_before(main_thread):
    signal.signal(signal.SIGTERM, cli._stop_as_ctrl_c)
    with pytest.raises(KeyboardInterrupt):
        cli._stop_as_ctrl_c(signal.SIGTERM, None)
    assert signal.getsignal(signal.SIGTERM) is signal.SIG_DFL


def test_outside_the_main_thread_nothing_is_set():
    before, seen = signal.getsignal(signal.SIGTERM), []
    server = Quiet(lambda: seen.append(signal.getsignal(signal.SIGTERM)))
    t = threading.Thread(target=cli.run_sample_server, args=(server,))
    t.start()
    t.join(10)
    assert seen == [before] and server.closed


@pytest.mark.parametrize("more, taken", [(["--sample"], True), ([], False)], ids=["sample", "real"])
def test_only_the_sample_takes_the_signal(main_thread, tmp_path, monkeypatch, more, taken):
    """tw-s3 serve itself: with made-up data the signal is taken while it serves; the real service leaves it alone."""
    import io

    from tidewater_s3.web import BucketsTool
    before, seen = signal.getsignal(signal.SIGTERM), []

    def fake_run(server):
        seen.append(signal.getsignal(signal.SIGTERM))
        server.server_close()

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(cli, "run_server", fake_run)
    monkeypatch.setattr(BucketsTool, "keep_stats_fresh", lambda self, stop, at_once=False: None)
    monkeypatch.setattr(BucketsTool, "recover", lambda self: [])
    settings = tmp_path / "settings.toml"
    settings.write_text(f'state_dir = "{tmp_path / "state"}"\nregions = ["us-east-1"]\n')
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(["serve", "--open", "--port", "0", "--settings", str(settings), *more], out=out, err=err)
    assert code == 0, err.getvalue()
    assert seen == [cli._stop_as_ctrl_c if taken else before]
    assert signal.getsignal(signal.SIGTERM) is before
