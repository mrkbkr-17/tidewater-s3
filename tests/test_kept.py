"""What is made once in a run (tests/kept.py) is the same as made for real, each test's copy is its own, and an account is
made for real wherever a copy could differ."""

from __future__ import annotations

import io
import json
import re
import subprocess
import sys
from datetime import datetime, timezone

import kept
import pytest
from tidewater_s3 import apply, cli, cli_parser, sample
from tidewater_s3.settings import Settings
from tidewater_s3.web import BucketsTool
from tidewater_toolkit import settings as kit

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
MADE_AT = re.compile(rb"\d{8}T\d{9}Z|\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")      # undo notes carry the real time


@pytest.fixture
def make(tmp_path, monkeypatch):
    monkeypatch.setattr(kept, "_accounts", {})
    monkeypatch.setattr(kept, "replaced", lambda real=kept.replaced: {r for r in real() if r[0] != "kept"})
    made = []

    def one(now=lambda: NOW, **kw):
        folder = tmp_path / str(len(made))
        folder.mkdir()
        before = kept.why_made["kept"]
        made.append(sample.Sample(Settings(token_file=str(folder / "token"), tag_rules_file=str(folder / "tags.toml")),
                                  now=now, folder=folder / "state", **kw))
        return made[-1], kept.why_made["kept"] > before
    return one


def held(sm):
    """All an account holds, and its state folder, but for the moment the undo notes were made."""
    worlds = [{k: v for k, v in vars(w).items() if k not in ("now", "one_call")}
              for w in (sm.aws.world, *sm.aws.members.values())]
    return worlds, [(MADE_AT.sub(b"", name.encode()), mode, data and MADE_AT.sub(b"", data))
                    for name, mode, data in kept._files(sm.folder)]


@pytest.mark.parametrize("people", [False, True])
def test_a_copy_is_the_account_as_made_for_real(make, people):
    (real, first), (copy, second) = make(people=people), make(people=people)
    assert (first, second) == (False, True)
    assert held(real) == held(copy)
    pages = [BucketsTool(s.settings, s.aws, s.state, clock=lambda: NOW.timestamp()).page("overview", {}, None) for s in (real, copy)]
    assert json.dumps(pages[0], default=str) == json.dumps(pages[1], default=str)


def test_on_the_real_clock_an_account_is_kept_for_its_second_only(make):
    one, _ = make(now=None)
    kept_key = next(iter(kept._accounts))
    assert abs((one.now() - datetime.now(timezone.utc)).total_seconds()) < 60 and kept_key[1] is True
    copies = [make(now=None) for _ in range(4)]
    assert any(was_kept for _, was_kept in copies)
    for sm, _ in copies:
        assert sm.aws.world.now is sm.now       # each goes by its own clock from here on
        checked = datetime.fromisoformat(json.loads((sm.folder / "access-reads.json").read_text())["at"])
        assert (sm.now() - checked).total_seconds() < 3600 + 60


def test_a_copy_is_its_own(make):
    make()
    (one, _), (two, _) = make(), make()
    name = next(iter(one.aws.world.buckets))
    one.aws.world.buckets[name]["config"].clear()
    one.state.add_activity("only here", "ok", "")
    assert two.aws.world.buckets[name]["config"] and "only here" not in (two.folder / "activity.json").read_text()
    assert one.aws.world.one_call is not two.aws.world.one_call
    assert held(make()[0]) == held(two)
    moved = datetime(2026, 12, 16, tzinfo=timezone.utc)
    two.aws.world.now = lambda: moved
    assert one.aws.world.now() == NOW


def test_an_account_is_made_for_real_where_a_copy_could_differ(make, monkeypatch, tmp_path):
    make()
    assert make()[1]
    assert not make(now=lambda: datetime(2026, 12, 15, 16, 0, tzinfo=timezone.utc))[1]       # another time
    ticks = iter(range(10**6))
    assert not make(now=lambda: datetime.fromtimestamp(next(ticks), timezone.utc))[1]        # a clock that moves
    assert not make(buckets=3)[1]
    monkeypatch.setenv("TIDEWATER_NAMING_FILE", str(tmp_path / "naming.toml"))
    assert make()[1]                                                                         # no such file, as before
    (tmp_path / "naming.toml").write_text("")
    assert not make()[1]
    monkeypatch.delenv("TIDEWATER_NAMING_FILE")
    with monkeypatch.context() as mp:
        mp.setattr(apply, "apply_plan", apply.apply_plan)                                    # the tool's code replaced
        assert not make()[1]


def test_making_an_account_loads_nothing_that_is_said_not_to_matter():
    code = ("import sys\nfrom tidewater_s3 import sample\nfrom tidewater_s3.settings import Settings\n"
            "sample.Sample(Settings(), people=True).close()\nprint(*sys.modules)")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120, check=True)
    loaded = done.stdout.split()
    assert "tidewater_s3.sample" in loaded and not set(kept.NOT_USED) & set(loaded)


def test_the_parser_and_the_kinds_are_the_real_ones(monkeypatch):
    assert cli._parser() is cli._parser()
    assert cli._parser().format_help() == cli._parser.__wrapped__().format_help()
    assert kit.kinds(Settings) == kit.kinds.__wrapped__(Settings)
    kit.kinds(Settings).clear()
    assert kit.kinds(Settings)
    once = cli._parser().parse_args(["change", "a-bucket", "--tag", "a=1"])
    again = cli._parser().parse_args(["change", "a-bucket", "--tag", "b=2"])
    assert (once.tag, again.tag) == (["a=1"], ["b=2"])
    out = io.StringIO()
    assert cli.main(["regions", "--json"], out=out, err=out) == 0
    monkeypatch.setattr(cli_parser, "PLAN_FILE_HELP", "another")
    assert cli._parser() is not cli._parser()
