"""A long apply, restore or copy that is stopped (Ctrl-C, the process killed, the machine off) is picked up by the next run:
it says where the last one was, repeats no finished step and does the rest.

Applies run on sample mode's made-up account, copies and restores on its made-up files. A kill is a call that never comes back
with nothing tidied up after it, as a dead process tidies nothing, or a real SIGKILL. No AWS and no network.
"""

import io
import json
import multiprocessing
import os
import signal
import threading
import time
from datetime import datetime, timezone

import pytest
from botocore.exceptions import EndpointConnectionError
from tidewater_toolkit.testing import ACCOUNT

from conftest import typed_in
from test_apply_safety import SIMPLE, WRITES, Faulty, S, account, aws, no_aws, note, notes, sample  # noqa: F401  (fixtures)
from test_restart import Killed, fork_only
from tidewater_s3 import alive as ALIVE
from tidewater_s3 import carry_on as CARRY
from tidewater_s3 import files as F
from tidewater_s3 import many as M
from tidewater_s3 import undo as UNDO
from tidewater_s3.cli import EXIT_INTERRUPTED, main
from tidewater_s3.sample import SampleError

NEW = ["new", "--owner", "sales", "--purpose", "exports", "--environment", "dev", "--sensitivity", "internal", "--retention", "90"]
CHANGES = {
    "change": ["change", SIMPLE, "--sensitivity", "confidential", "--retention", "60"],
    "storage": ["storage", SIMPLE, "smart"],
    "empty": ["empty", SIMPLE, "--confirm", SIMPLE],
    "grant": ["grant", SIMPLE, "arn:aws:iam::111122223333:role/example-reader", "read"],
}


# ------------------------------------------------------------------------------------------------ an apply

class Stops:
    """Stops the n-th write: "ctrl-c" before it reaches AWS, "killed" before, "landed" killed once AWS had made it."""

    def __init__(self, aws, monkeypatch):
        self.aws, self.monkeypatch = aws, monkeypatch

    def run(self, argv, n=None, how="ctrl-c"):
        self.aws.seen.clear()
        out, err = io.StringIO(), io.StringIO()
        with self.monkeypatch.context() as m:
            if n is not None and how == "ctrl-c":
                m.setattr(self.aws, "stop_at_write", n)
            elif n is not None:
                self._deadly(m, n, how == "landed")
            try:
                code = main(argv, aws=self.aws, out=out, err=err, inp=io.StringIO())
            except Killed:
                code = None
        return code, out.getvalue() + err.getvalue()

    def _deadly(self, m, n, landed):
        real_client = Faulty.client

        def client(me, service, region):
            real = real_client(me, service, region)

            class Dying:
                def __getattr__(self, name):
                    fn = getattr(real, name)
                    if not callable(fn) or name.startswith("_"):
                        return fn

                    def call(*a, **k):
                        if name.startswith(WRITES) and len(me.writes()) == n - 1:
                            if landed:
                                fn(*a, **k)
                            raise Killed
                        return fn(*a, **k)
                    return call
            return Dying()

        def gone(me, *a, **k):          # a dead process writes no outcome; the system drops its lock
            if me._held is not None:
                os.close(me._held.fd)
                me._held = None
            raise Killed
        m.setattr(Faulty, "client", client)
        m.setattr(Faulty, "s3", lambda me, region: me.client("s3", region))
        m.setattr(UNDO.UndoNote, "finish", gone)


@pytest.fixture
def cli(aws, monkeypatch):  # noqa: F811
    return Stops(aws, monkeypatch)


def world(sample):  # noqa: F811
    """The made-up account as it is, to compare two ways of getting there."""
    return json.dumps(sample.aws.world.__dict__, sort_keys=True, default=lambda o: getattr(o, "__dict__", str(o)))


def saved(cli, argv, tmp_path):
    f = tmp_path / "p.json"
    extra = [a for a in argv if a not in ("--confirm",)] if "--confirm" not in argv else argv[:argv.index("--confirm")]
    code, said = cli.run([*extra, "--plan-file", str(f)])
    assert code == 0, said
    return f, [c["operation"] for c in json.loads(f.read_text())["calls"]]


@pytest.mark.parametrize("how", ["ctrl-c", "killed", "landed"])
@pytest.mark.parametrize("n", [1, 2, 4, 7])
def test_a_new_bucket_goes_on_from_its_plan_file(cli, S, tmp_path, n, how):  # noqa: F811
    f, ops = saved(cli, NEW, tmp_path)
    assert len(ops) >= 7
    code, said = cli.run(["apply", str(f)], n, how)
    if how == "ctrl-c":
        assert code == EXIT_INTERRUPTED and f"{n - 1} of {len(ops)} steps were made" in said and "Run the same command again" in said
        assert "Traceback" not in said
    code, said = cli.run(["apply", str(f)])
    assert code == 0, said
    there = n > 1 or how == "landed"
    assert "An earlier run of this, begun " in said
    if n > 1:
        assert f"was stopped after {n - 1} of {len(ops)} steps" in said and "Going on from there." in said
        assert "this run went on from there" in said
    # made before: not again; the one under way: again, but for a bucket that is there; then the rest
    first = n - 1 if n > 1 or not there else 1
    assert len(cli.aws.writes()) == len(ops) - first and cli.aws.writes().count("create_bucket") == (0 if there else 1)
    last = note(notes(S)[-1])
    assert last["status"] == "done" and all(c["made"] in ("yes", "skipped") for c in last["calls"])
    code, said = cli.run(["apply", str(f)])
    assert code == 1 and "already applied" in said and cli.aws.writes() == []


@pytest.mark.parametrize("how", ["ctrl-c", "killed", "landed"])
@pytest.mark.parametrize("case", ["change", "storage", "empty"])
def test_a_change_goes_on_from_its_plan_file_at_every_step(cli, S, sample, tmp_path, case, how):  # noqa: F811
    argv = CHANGES[case]
    name = argv[argv.index("--confirm"):] if "--confirm" in argv else []
    f, ops = saved(cli, argv, tmp_path)
    for n in range(1, len(ops) + 1):       # stopped again at each step in turn, by one run after the other
        code, said = cli.run(["apply", str(f), *name], 1, how)
        assert code in (None, EXIT_INTERRUPTED), said
        if n < len(ops):
            code, said = cli.run(["apply", str(f), *name], 2, how)
            assert code in (None, EXIT_INTERRUPTED) and f"after {n - 1} of {len(ops)} steps" in said or n == 1, said
            assert len(cli.aws.writes()) <= 2
    code, said = cli.run(["apply", str(f), *name])
    assert code == 0 and "went on from there" in said, said
    assert len(cli.aws.writes()) == 1       # only the last step was left
    assert note(notes(S)[-1])["status"] == "done"
    assert "already applied" in cli.run(["apply", str(f), *name])[1]


def test_what_was_changed_since_is_not_written_over(cli, S, tmp_path):  # noqa: F811
    f, ops = saved(cli, CHANGES["change"], tmp_path)
    assert len(ops) >= 2
    cli.run(["apply", str(f)], 2)
    cli.aws.s3("us-east-1").put_bucket_versioning(Bucket=SIMPLE, VersioningConfiguration={"Status": "Suspended"})
    code, said = cli.run(["apply", str(f)])
    assert code == 1 and "were changed since that run was stopped" in said and "after 1 of" in said and cli.aws.writes() == []


def test_a_change_taken_back_is_not_gone_on_with(cli, S, tmp_path):  # noqa: F811
    f, ops = saved(cli, CHANGES["storage"], tmp_path)
    cli.run(["apply", str(f)], len(ops))
    code, said = cli.run(["undo", notes(S)[0].name, "--apply"])
    assert code == 0, said
    code, said = cli.run(["apply", str(f)])
    assert code == 1 and "already applied" in said and cli.aws.writes() == []


def test_an_apply_still_running_is_not_gone_on_with(cli, S, account, tmp_path):  # noqa: F811
    f, _ = saved(cli, CHANGES["change"], tmp_path)
    from tidewater_s3.plan import Plan
    n = UNDO.UndoNote(UNDO.folder_for(S.state_dir), Plan.read(f))
    n.start()
    n.call({"operation": n.plan.calls[0].operation, "ok": True})
    folder = UNDO.folder_for(S.state_dir)
    assert UNDO.stopped_before(folder, n.plan) is None and UNDO.stopped_request(folder, n.plan) is None
    n.finish("failed", "x")
    assert UNDO.stopped_before(folder, n.plan) is None        # refused by AWS, not stopped


@pytest.mark.parametrize("case", list(CHANGES))
def test_the_command_run_again_says_where_it_was_and_makes_the_rest(cli, S, sample, tmp_path, case):  # noqa: F811
    argv = [*CHANGES[case], "--apply"]
    _, ops = saved(cli, CHANGES[case], tmp_path)
    if len(ops) < 2:
        pytest.skip("one step")
    assert cli.run(argv, 2)[0] == EXIT_INTERRUPTED
    code, said = cli.run([a for a in argv if a != "--apply"][:2 if case in ("empty",) else None] if case == "empty" else argv[:-1])
    assert code == 0 and f"was stopped after 1 of {len(ops)} steps" in said and cli.aws.writes() == [], said
    code, said = cli.run(argv)
    assert code == 0 and "this one made what was left" in said, said
    assert len(cli.aws.writes()) == len(ops) - 1
    assert "An earlier run" not in cli.run(argv)[1]


def test_a_plan_that_must_be_planned_again_says_where_it_was(cli, tmp_path):
    f, ops = saved(cli, CHANGES["grant"], tmp_path)
    assert len(ops) == 2
    cli.run(["apply", str(f)], 2)
    code, said = cli.run(["apply", str(f)])
    assert code == 1 and "stopped after 1 of 2 steps" in said and "with --apply, which makes only what is left" in said
    assert cli.aws.writes() == []


@pytest.mark.parametrize("n", [1, 3])
def test_new_run_again_finishes_the_same_bucket(cli, S, monkeypatch, n):  # noqa: F811
    """The suggested name has a new code each run, so the second run would otherwise make a second bucket."""
    codes = iter(["aa11", "bb22", "cc33"])
    monkeypatch.setattr("tidewater_s3.cli.new_code", lambda: next(codes))
    assert cli.run([*NEW, "--apply"], n)[0] == EXIT_INTERRUPTED
    code, said = cli.run([*NEW, "--apply"])
    assert code == 0 and "An earlier run of this" in said, said
    made = {note(p)["bucket"] for p in notes(S)}
    assert len(made) == 1 and "aa11" in made.pop()
    code, said = cli.run([*NEW, "--apply"])         # finished: the next one is another bucket
    assert code == 0 and "An earlier run" not in said and "cc33" in said


def test_json_stays_one_document_and_says_it(cli, tmp_path):
    f, _ = saved(cli, NEW, tmp_path)
    code, said = cli.run(["apply", "--json", str(f)], 3)
    assert code == EXIT_INTERRUPTED and "2 of" in json.loads(said)["message"]
    code, said = cli.run(["apply", "--json", str(f)])
    assert code == 0 and "went on from there" in json.loads(said)["result"]["message"]


def test_the_way_back_after_going_on_is_whole(cli, S, tmp_path):  # noqa: F811
    """The last run's own note takes back what both made."""
    f, _ = saved(cli, CHANGES["change"], tmp_path)
    before = cli.aws.s3("us-east-1").get_bucket_tagging(Bucket=SIMPLE)
    cli.run(["apply", str(f)], 2)
    assert cli.run(["apply", str(f)])[0] == 0
    code, said = cli.run(["undo", notes(S)[-1].name])
    assert "changed nothing" not in said and "out of date" not in said, said
    assert before


def test_a_look_that_fails_on_the_second_run_does_not_lose_the_place(cli, S, tmp_path, monkeypatch):  # noqa: F811
    f, ops = saved(cli, CHANGES["change"], tmp_path)
    cli.run(["apply", str(f)], 2)
    with monkeypatch.context() as m:
        m.setattr("tidewater_s3.apply.describe", lambda *a, **k: (_ for _ in ()).throw(NO_LINE))
        code, said = cli.run(["apply", str(f)])
    assert code == 1 and cli.aws.writes() == [], said
    code, said = cli.run(["apply", str(f)])
    assert code == 0 and "went on from there" in said and len(cli.aws.writes()) == len(ops) - 1


def test_a_directory_bucket_goes_on_too(cli, S, tmp_path):  # noqa: F811
    f, ops = saved(cli, [*NEW[:-2], "--kind", "express", "--zone", "use1-az4"], tmp_path)
    assert len(ops) >= 3
    cli.run(["apply", str(f)], 3)
    code, said = cli.run(["apply", str(f)])
    assert code == 0 and f"after 2 of {len(ops)} steps" in said and len(cli.aws.writes()) == len(ops) - 2, said


# ------------------------------------------------------------------------------------------------ a big copy

BUCKET, KEY = "example-long-runs", "big files/a+b é.bin"
BODY = bytes(range(22))          # parts of 4: 4, 4, 4, 4, 4 and 2
NO_LINE = EndpointConnectionError(endpoint_url="https://made-up.example.com")


class Files:
    def __init__(self, state):
        self.files = F.SampleFilesAccess(ACCOUNT, [BUCKET], datetime(2026, 12, 22, tzinfo=timezone.utc))
        self.raw, self.state, self.calls, self.stop = self.files.files, state, [], {}
        self.raw._started.clear()
        me, real = self, self.files.client

        class Watched:
            def __init__(self, inner):
                self.inner = inner

            def __getattr__(self, name):
                fn = getattr(self.inner, name)
                if not callable(fn):
                    return fn

                def call(**kw):
                    me.calls.append((name, kw))
                    at, error, landed = me.stop.get(name, (0, None, False))
                    hit = error is not None and sum(n == name for n, _ in me.calls) == at
                    if hit and not landed:
                        raise error
                    answer = fn(**kw)
                    if hit:
                        raise error
                    return answer
                return call
        self.files.client = lambda service, region: Watched(real(service, region)) if service == "s3" else real(service, region)

    def put(self, *keys, body=BODY, **kw):
        return [self.raw.put_object(Bucket=BUCKET, Key=k, Body=body, **kw)["VersionId"] for k in keys]

    def run(self, *argv, stop=None, typed=""):
        """stop: {call: (which one, the error, whether S3 had made it)}"""
        self.calls.clear()
        self.stop = stop or {}
        out, err = io.StringIO(), io.StringIO()
        try:
            code = main(list(argv), out=out, err=err, inp=typed_in(typed), files=self.files)
        except Killed:
            code = None
        self.stop = {}
        return code, out.getvalue() + err.getvalue()

    def made(self, name):
        return [kw for n, kw in self.calls if n == name]

    def parts(self):
        return sorted(kw["PartNumber"] for kw in self.made("upload_part_copy"))

    def versions(self, key=KEY):
        return [v.version_id for v in self.raw.files[(BUCKET, key)]]

    def body(self, key=KEY):
        return self.raw.files[(BUCKET, key)][-1].body

    def places(self):
        folder = self.state / CARRY.FOLDER
        return sorted(p.name for p in folder.iterdir()) if folder.exists() else []


@pytest.fixture
def place(no_aws, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setenv("TW_S3_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(F, "COPY_MAX_BYTES", 10)
    monkeypatch.setattr(F, "COPY_PART_SIZE", 4)
    monkeypatch.setattr(F, "COPY_AT_ONCE", 1)       # so it is known which parts were copied
    monkeypatch.setattr(M, "BATCH", 3)
    return Files(tmp_path / "state")


def the_copy(place, what):
    """What to run, and the versions before it."""
    [old] = place.put(KEY)
    if what == "restore":
        place.put(KEY, body=b"newer")
        return ["restore", BUCKET, KEY, old]
    return ["class", "--apply", BUCKET, KEY, "STANDARD_IA"]


@pytest.mark.parametrize("error", [KeyboardInterrupt(), Killed(), NO_LINE, SampleError("SlowDown"), SampleError("ExpiredToken")],
                         ids=["ctrl-c", "killed", "no-network", "busy", "sign-in"])
@pytest.mark.parametrize("at", [2, 4, 6])
@pytest.mark.parametrize("what", ["restore", "class"])
def test_a_big_copy_goes_on_with_the_parts_that_are_left(place, monkeypatch, what, at, error):
    argv = the_copy(place, what)
    before, was = place.versions(), place.body()
    if isinstance(error, Killed):       # a dead process clears nothing
        monkeypatch.setattr(F, "_clear_parts", lambda *a: (_ for _ in ()).throw(Killed()))
    if isinstance(error, Killed):
        with monkeypatch.context() as m:
            m.setattr(F, "_cut", lambda e: (_ for _ in ()).throw(Killed()))
            m.setattr(F, "error_code", lambda e: (_ for _ in ()).throw(Killed()) if isinstance(e, Killed) else "x")
            code, said = place.run(*argv, stop={"upload_part_copy": (at, error, False)})
        assert code is None
    else:
        code, said = place.run(*argv, stop={"upload_part_copy": (at, error, False)})
        assert code == 1 and f"at part {at} of 6. " in said and "The file is as it was." in said, said
        assert f"S3 keeps the {at - 1} part" in said and "to carry on from there: tw-s3 " + argv[0] in said
    assert (place.versions(), place.body()) == (before, was) and len(place.raw._started) == 1
    code, said = place.run(*argv)
    assert code == 0 and place.body() == BODY and len(place.versions()) == len(before) + 1, said
    assert place.parts() == list(range(at, 7)) and not place.made("create_multipart_upload")
    assert f"S3 has {at - 1} of its 6 parts" in said and f"stopped with {at - 1} of the 6 parts copied" in said
    assert not place.raw._started and place.places() == []
    if what == "class":
        assert place.raw.files[(BUCKET, KEY)][-1].storage_class == "STANDARD_IA"


def test_stopped_again_and_again(place):
    argv = the_copy(place, "restore")
    for n in range(1, 6):
        code, said = place.run(*argv, stop={"upload_part_copy": (2, KeyboardInterrupt(), False)})
        assert code == 1 and place.parts() == [n, n + 1] and f"S3 keeps the {n} part" in said
    assert place.run(*argv)[0] == 0 and place.parts() == [6] and place.body() == BODY


def test_stopped_before_any_part_leaves_nothing(place):
    argv = the_copy(place, "restore")
    code, said = place.run(*argv, stop={"upload_part_copy": (1, KeyboardInterrupt(), False)})
    assert code == EXIT_INTERRUPTED and "You stopped it (Ctrl-C). The file is as it was." in said, said
    assert "Error (stopped): " in said and "Error (aws)" not in said and "sign-in" not in said, said
    assert not place.raw._started and place.places() == []


@pytest.mark.parametrize("landed", [False, True])
@pytest.mark.parametrize("error", [KeyboardInterrupt(), NO_LINE, SampleError("InternalError")], ids=["ctrl-c", "no-network", "no-answer"])
def test_stopped_as_the_parts_are_put_together(place, error, landed):
    """Nobody knows whether S3 had made the version: the next run looks, and never makes a second one."""
    argv = the_copy(place, "restore")
    code, said = place.run(*argv, stop={"complete_multipart_upload": (1, error, landed)})
    assert code == 1 and "again" in said, said
    if not (landed and error is NO_LINE):       # that one is known not to have been sent
        assert "may or may not have been made" in said or error is NO_LINE
    code, said = place.run(*argv)
    assert code == 0 and place.parts() == [] and len(place.versions()) == 3 and place.body() == BODY, said
    assert ("had finished it as it was stopped. Nothing was copied again." in said) is landed, said
    assert len(place.made("complete_multipart_upload")) == (0 if landed else 1)
    if landed:
        assert "To undo this, restore the version that was the newest before it: tw-s3 versions" in said
    assert not place.raw._started and place.places() == []


@pytest.mark.parametrize("algorithm", ["CRC32", "CRC64NVME", "SHA1"])
def test_a_finished_copy_is_known_by_its_checksum_whatever_the_kind(place, algorithm):
    [old] = place.put(KEY, ChecksumAlgorithm=algorithm)
    place.put(KEY, body=b"newer")
    argv = ["restore", BUCKET, KEY, old]
    place.run(*argv, stop={"complete_multipart_upload": (1, KeyboardInterrupt(), True)})
    code, said = place.run(*argv)
    assert code == 0 and "Nothing was copied again." in said and len(place.versions()) == 3, said


def test_another_file_of_the_same_size_is_not_taken_for_the_copy(place):
    argv = the_copy(place, "restore")
    place.run(*argv, stop={"upload_part_copy": (6, KeyboardInterrupt(), False)})
    place.run(*argv, stop={"complete_multipart_upload": (1, KeyboardInterrupt(), False)})
    place.raw._started.clear()
    place.put(KEY, body=BODY[::-1])
    place.raw.files[(BUCKET, KEY)][-1].part_sizes = (4, 4, 4, 4, 4, 2)
    code, said = place.run(*argv)
    assert code == 0 and "starts from the beginning" in said and place.body() == BODY


def test_parts_a_rule_cleared_meanwhile_are_copied_again(place):
    argv = the_copy(place, "restore")
    place.run(*argv, stop={"upload_part_copy": (4, KeyboardInterrupt(), False)})
    place.raw._started.clear()
    code, said = place.run(*argv)
    assert code == 0 and "S3 no longer has its parts, so it starts from the beginning." in said and place.parts() == [1, 2, 3, 4, 5, 6]


def test_parts_of_other_bytes_are_never_used(place):
    """Without versioning the file itself is copied, and it can be written over between the two runs."""
    place.raw.versioning[BUCKET] = ""
    place.raw.put_object(Bucket=BUCKET, Key=KEY, Body=BODY)
    argv = ["class", "--apply", BUCKET, KEY, "STANDARD_IA"]
    place.run(*argv, stop={"upload_part_copy": (4, KeyboardInterrupt(), False)})
    place.raw.put_object(Bucket=BUCKET, Key=KEY, Body=BODY[::-1])
    code, said = place.run(*argv)
    assert code == 0 and "cannot be used now, so it starts from the beginning" in said and place.parts() == [1, 2, 3, 4, 5, 6]
    assert place.body() == BODY[::-1] and not place.raw._started


def test_a_refusal_on_the_first_run_still_clears_and_on_a_later_one_keeps(place):
    argv = the_copy(place, "restore")
    code, said = place.run(*argv, stop={"upload_part_copy": (3, SampleError("AccessDenied"), False)})
    assert code == 1 and "were cleared" in said and not place.raw._started and place.places() == []
    place.run(*argv, stop={"upload_part_copy": (3, KeyboardInterrupt(), False)})
    code, said = place.run(*argv, stop={"upload_part_copy": (2, SampleError("AccessDenied"), False)})
    assert code == 1 and "S3 keeps the 3 parts it has" in said and len(place.raw._started) == 1
    assert place.run(*argv)[0] == 0 and place.parts() == [4, 5, 6]


def test_two_at_once_do_not_share_the_parts(place):
    argv = the_copy(place, "restore")
    held = CARRY.Place(place.state, ACCOUNT, BUCKET, KEY, argv[-1], "restore", "")
    code, said = place.run(*argv)
    assert code == 1 and "is being made right now by another tw-s3" in said and not place.made("create_multipart_upload")
    held.close()
    assert place.run(*argv)[0] == 0


@pytest.mark.parametrize("text", ["", "{", "[]", '{"kind": "tidewater-s3/copy-under-way", "version": 1}'])
def test_a_damaged_place_starts_over(place, text):
    argv = the_copy(place, "restore")
    place.run(*argv, stop={"upload_part_copy": (3, KeyboardInterrupt(), False)})
    [name] = [n for n in place.places() if n.endswith(".json")]
    (place.state / CARRY.FOLDER / name).write_text(text)
    assert place.run(*argv)[0] == 0 and place.parts() == [1, 2, 3, 4, 5, 6] and place.body() == BODY


def test_no_room_for_its_place_clears_the_parts_as_before(place, monkeypatch):
    argv = the_copy(place, "restore")

    def full(*a, **k):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(CARRY, "write_whole", full)
    code, said = place.run(*argv, stop={"upload_part_copy": (3, SampleError("SlowDown"), False)})
    assert code == 1 and "were cleared. Run the same command again to start over" in said and not place.raw._started


def _copy_until_killed(state, ready):
    os.environ["TW_S3_STATE_DIR"] = state
    place = Files(state)
    old = place.put(KEY)[0]
    real, n = place.raw.upload_part_copy, []

    def slow(**kw):
        n.append(1)
        if len(n) == 3:
            ready.set()
            time.sleep(60)
        return real(**kw)
    place.raw.upload_part_copy = slow
    main(["restore", BUCKET, KEY, old], out=io.StringIO(), err=io.StringIO(), inp=io.StringIO(), files=place.files)


@fork_only
def test_a_process_really_killed_leaves_its_place(place):
    ctx = multiprocessing.get_context("fork")
    ready = ctx.Event()
    p = ctx.Process(target=_copy_until_killed, args=(str(place.state), ready))
    p.start()
    try:
        assert ready.wait(20)
        [running] = [n for n in place.places() if n.endswith(".running")]
        assert ALIVE.take(place.state / CARRY.FOLDER / running)[0] == ALIVE.HELD
    finally:
        os.kill(p.pid, signal.SIGKILL)
        p.join(20)
    [kept] = [n for n in place.places() if n.endswith(".json")]
    doc = json.loads((place.state / CARRY.FOLDER / kept).read_text())
    assert doc["key"] == KEY and doc["upload_id"] and doc["step"] == 4
    state, held = ALIVE.take(place.state / CARRY.FOLDER / running)
    assert state == ALIVE.LEFT
    held.release()


# ------------------------------------------------------------------------------------------------ many files brought back

NAMES = [f"in/{i:04d}.txt" for i in range(8)]


def deleted(place, big=()):
    for k in NAMES:
        place.put(k, body=BODY if k in big else b"x")
    code, said = place.run("rm", "--json", "--folder", "--confirm", "in/", BUCKET, "in/")
    assert code == 0, said
    return ["restore", "--deleted", os.path.basename(json.loads(said)["undo_note"]), BUCKET]


@pytest.mark.parametrize("error", [Killed(), NO_LINE, SampleError("ExpiredToken")], ids=["killed", "no-network", "sign-in"])
@pytest.mark.parametrize("at", [2, 5, 8])
def test_restore_deleted_goes_on_with_the_files_that_are_left(place, at, error):
    argv = deleted(place)
    code, said = place.run(*argv, stop={"copy_object": (at, error, False)})
    assert code == (None if isinstance(error, Killed) else 1)
    code, said = place.run(*argv)
    assert code == 0, said
    left = 8 - (at - 1)
    if isinstance(error, Killed):      # a kill ends its other threads too; here they go on, so some more may be back
        left = len(place.made("copy_object"))
        assert left <= 8 - (at - 1)
    assert len(place.made("copy_object")) == left and all(len(place.versions(k)) == 3 for k in NAMES)
    if left < 8:
        assert f"had brought back {8 - left} of 8 files; they were not copied again." in said, said
        assert "Going on with a restore begun " in said
    assert place.places() == []


def test_a_file_put_there_by_someone_else_is_not_said_to_be_brought_back(place):
    argv = deleted(place)
    place.run(*argv, stop={"copy_object": (4, NO_LINE, False)})
    place.put(NAMES[0], body=b"someone else's")
    code, said = place.run(*argv)
    assert code == 0 and "had brought back 2 of 8 files" in said and "because a file is there now: 3 files" in said, said
    assert place.body(NAMES[0]) == b"someone else's"


def test_a_line_cut_short_is_passed_over(place):
    argv = deleted(place)
    place.run(*argv, stop={"copy_object": (4, NO_LINE, False)})
    [name] = [n for n in place.places() if n.endswith(".restored")]
    path = place.state / CARRY.FOLDER / name
    path.write_bytes(path.read_bytes()[:-9])
    place.run(*argv, stop={"copy_object": (2, NO_LINE, False)})
    code, said = place.run(*argv)
    assert code == 0 and "had brought back 3 of 8 files" in said, said       # 1, 2 and the 4th; the 3rd is only "there"


def test_a_big_file_among_them_goes_on_in_its_parts(place):
    argv = deleted(place, big=NAMES[3:4])
    code, said = place.run(*argv, stop={"upload_part_copy": (4, NO_LINE, False)})
    assert code == 1 and "Stopped early." in said
    code, said = place.run(*argv)
    assert code == 0 and place.parts() == [4, 5, 6] and place.body(NAMES[3]) == BODY and len(place.made("copy_object")) == 4, said


def test_ctrl_c_stops_a_big_file_at_its_next_part(place, monkeypatch):
    """Ctrl-C reaches the command, not the thread that copies."""
    argv = deleted(place, big=NAMES[:1])
    real, main_thread = place.raw.upload_part_copy, threading.main_thread().ident

    def copied(**kw):
        if kw["PartNumber"] == 2:
            signal.pthread_kill(main_thread, signal.SIGINT)
            time.sleep(0.3)
        return real(**kw)
    monkeypatch.setattr(place.raw, "upload_part_copy", copied)
    code, said = place.run(*argv)
    assert code == 1 and "You stopped it (Ctrl-C)." in said and place.parts() == [1, 2], said
