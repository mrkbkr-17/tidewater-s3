"""What many tests need and what comes out the same each time is made once in a run; each test gets a copy of its own.

- The made-up account of sample mode (sample.Sample): 0.1 s to make, and thousands of tests start from one.
  On the real clock a copy serves only the second it was made in; making one takes a tenth of that anyway.
- The command line's parser: every tw-s3 command a test runs made all the commands' options again.
- The kinds of the settings' fields, worked out from the type hints at every reading of a settings file.

An account is made for real, as before, whenever a copy could differ: a clock that moves, a folder that holds something, or
code replaced by the test (monkeypatch) before the account is made. tests/test_kept.py holds the copies to the real ones."""

from __future__ import annotations

import io
import os
import pickle
import socketserver
import threading
import weakref
from collections import Counter
from dataclasses import fields
from datetime import datetime, timezone
from pathlib import Path

import pytest

MOST = 24                       # accounts kept at once
why_made = Counter()            # why an account was made for real, or "kept" (read by test_kept.py)
_accounts: dict = {}
_now = threading.local()        # .kept: the account being copied, while Sample.__init__ runs in this thread
_patches: "weakref.WeakSet[pytest.MonkeyPatch]" = weakref.WeakSet()
_RLOCK = type(threading.RLock())
# Replaced by many tests before they make an account, and never used by the making.
HARMLESS = {("boto3", "Session"), ("boto3", "client"), ("socket", "create_connection"), ("socket", "getaddrinfo"),
            ("socket", "connect"), ("socket", "connect_ex"), ("tidewater_s3.last_good", "load"), ("time", "sleep")}
# Making an account loads none of these, so what a test replaces there cannot change it (test_kept.py checks that).
NOT_USED = ("tidewater_s3.cli", "tidewater_s3.web", "tidewater_toolkit.console")
PARSER = ("argparse", "tidewater_s3.cli_parser", "tidewater_s3.help_examples", "tidewater_toolkit.cli")
PATHS = ("state_dir", "token_file", "tag_rules_file")
SHARED = ("TIDEWATER_TAGS_FILE", "TIDEWATER_NAMING_FILE")


def _watch_monkeypatch():
    made = pytest.MonkeyPatch.__init__

    def init(self, *a, **k):
        made(self, *a, **k)
        _patches.add(self)
    pytest.MonkeyPatch.__init__ = init


def replaced():
    """The names tests have replaced just now, but for the harmless ones."""
    out = set()
    for mp in list(_patches):
        for target, name, _ in mp._setattr:
            where = getattr(target, "__name__", None) if not isinstance(target, type) else target.__module__
            where = str(where or type(target).__module__)
            if (where, name) not in HARMLESS and not where.startswith("_pytest."):      # pytest's own, for the whole run
                out.add((where, name))
    return out


def _text(path):
    try:
        return Path(path).expanduser().read_bytes() if path else None
    except OSError:
        return None


def _key(base, now, folder, buckets, people):
    """What an account comes from, or None with the reason counted when it must be made for real."""
    if now is None:
        at = datetime.now(timezone.utc).replace(microsecond=0)
    elif (at := now()) != now():
        return _real("a clock that moves")
    if folder is not None and Path(folder).exists() and (any(Path(folder).iterdir()) or not os.access(folder, os.W_OK)):
        return _real("a folder with something in it")
    if buckets:
        return _real("many buckets")
    if found := sorted(f"{where}.{name}" for where, name in replaced() if where not in NOT_USED):
        return _real("replaced: " + ", ".join(found))
    settings = tuple((f.name, repr(getattr(base, f.name))) for f in fields(base) if f.name not in PATHS)
    env = tuple(sorted((k, v) for k, v in os.environ.items()
                       if k == "TZ" or k.startswith(("TW_", "TIDEWATER_")) and k not in SHARED))
    return settings, now is None, repr(at), people, _text(base.tag_rules_file), env, *(_text(os.environ.get(k)) for k in SHARED)


def _real(why):
    why_made[why] += 1


class _Out(pickle.Pickler):
    def __init__(self, to, now):
        super().__init__(to, pickle.HIGHEST_PROTOCOL)
        self.now = now

    def persistent_id(self, obj):
        return "now" if obj is self.now else "lock" if isinstance(obj, _RLOCK) else None


class _In(pickle.Unpickler):
    def __init__(self, data, now):
        super().__init__(io.BytesIO(data))
        self.now = now

    def persistent_load(self, pid):
        return self.now if pid == "now" else threading.RLock()


def _files(folder):
    """Every folder and file under the state folder: (path in it, mode, what is in it; None for a folder)."""
    return [(str(p.relative_to(folder)), p.stat().st_mode & 0o7777, None if p.is_dir() else p.read_bytes())
            for p in sorted(folder.rglob("*"))]


def _keep(sm, base):
    """The account as it was just made; None when something of this test's own folder is in it."""
    out = io.BytesIO()
    _Out(out, sm.now).dump((sm.aws.world, sm.aws.members))
    files = _files(sm.folder)
    own = {str(sm.folder), str(sm.folder.parent), *(str(getattr(base, p)) for p in PATHS if getattr(base, p))}
    for text in (out.getvalue(), *(b for _, _, b in files if b)):
        if any(o.encode() in text for o in own):
            return None
    return out.getvalue(), sm.folder.stat().st_mode & 0o7777, files


def install():
    """Before any test file is imported (conftest.py)."""
    from tidewater_s3 import cli, sample
    from tidewater_s3.state import State
    from tidewater_toolkit import settings as kit

    _watch_monkeypatch()
    make, world, people_in, state_of = sample.Sample.__init__, sample.build_world, sample._seed_people, sample.seed_state

    def init(self, base, now=None, folder=None, buckets=0, people=False):
        key = _key(base, now, folder, buckets, people)
        if key is None:
            return make(self, base, now, folder, buckets, people)
        found = _accounts.get(key)
        if found is not None:
            why_made["kept"] += 1
            _now.kept = found
            try:
                return make(self, base, now, folder, buckets, people)
            finally:
                _now.kept = None
        why_made["the first"] += 1
        make(self, base, now, folder, buckets, people)
        if len(_accounts) >= MOST:
            _accounts.pop(next(iter(_accounts)))
        if (new := _keep(self, base)) is not None:
            _accounts[key] = new
        else:
            why_made["holds its own folder"] += 1

    def build_world(settings, now, extra=0):
        found = getattr(_now, "kept", None)
        return world(settings, now, extra) if found is None else _In(found[0], now).load()

    def seed_people(*a):
        return people_in(*a) if getattr(_now, "kept", None) is None else None     # already in the copy

    def seed_state(folder, settings, aws, now):
        found = getattr(_now, "kept", None)
        if found is None:
            return state_of(folder, settings, aws, now)
        folder.mkdir(parents=True, exist_ok=True)
        folder.chmod(found[1])
        for name, mode, data in found[2]:
            path = folder / name
            path.mkdir() if data is None else path.write_bytes(data)
            path.chmod(mode)
        return State(folder)

    for made, ours in ((make, init), (world, build_world), (people_in, seed_people), (state_of, seed_state)):
        ours.__wrapped__ = made
    sample.Sample.__init__, sample.build_world, sample._seed_people, sample.seed_state = init, build_world, seed_people, seed_state

    real_parser, parsers = cli._parser, threading.local()

    def parser():
        """One for each thread, as reading a command line with mixed options sets a mark on it for a moment."""
        if any(where in PARSER for where, _ in replaced()):
            return real_parser()
        if not hasattr(parsers, "one"):
            parsers.one = real_parser()
        return parsers.one
    parser.__wrapped__ = real_parser
    cli._parser = parser

    # A test's own service took up to half a second to stop: it looks for the stop only that often.
    socketserver.BaseServer.serve_forever.__defaults__ = (0.01,)

    real_kinds, known = kit.kinds, {}

    def kinds(cls):
        if cls not in known:
            known[cls] = real_kinds(cls)
        return dict(known[cls])
    kinds.__wrapped__ = real_kinds
    kit.kinds = kinds
