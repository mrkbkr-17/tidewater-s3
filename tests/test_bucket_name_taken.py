"""A new bucket's name already taken (this account's, another account's, deleted a moment ago) or one S3 never takes is
refused before any call that makes something, with a plain reason: on the command line (dry run and --apply), in a
saved plan's apply and on the console's New bucket form. All on the stand-in AWS (the sample's made-up account, which
now holds other accounts' names and deleted names as S3 does); no AWS, no network."""

from __future__ import annotations

import io
import json
import socket
import time
from datetime import timedelta

import pytest
import tidewater_s3.cli as cli
from tidewater_s3 import name_free as NF
from tidewater_s3 import undo as UNDO
from tidewater_s3.apply import apply_plan
from tidewater_s3.cli import EXIT_FAILED, EXIT_OK, main
from tidewater_s3.recipe import BucketRequest, PlanRefused, build_plan
from tidewater_s3.sample import MEMBERS, Sample, SampleError
from tidewater_s3.settings import Settings
from tidewater_s3.web import BucketsTool
from tidewater_toolkit.serve import Person

OTHER = "made-up-taken-elsewhere-7q2w"           # a bucket of another (made-up) account
FREE = "made-up-free-name-4k8d"
PERSON = Person("sam-rivera", "admin")
NEW = ["new", "--owner", "sales", "--project", "crm", "--environment", "dev", "--sensitivity", "internal",
       "--retention", "365", "--storage", "standard"]


AWS = []      # the sample's made-up AWS of the test running


def run(argv, aws=None):
    out, err = io.StringIO(), io.StringIO()
    try:
        code = main(argv, aws=aws or AWS[-1], out=out, err=err, inp=io.StringIO(""))
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else EXIT_FAILED
    return code, out.getvalue(), err.getvalue()


@pytest.fixture
def no_aws(monkeypatch):
    import boto3

    def refused(*a, **k):
        raise AssertionError("reached for AWS or the network")
    monkeypatch.setattr(boto3, "Session", refused)
    monkeypatch.setattr(boto3, "client", refused)
    monkeypatch.setattr(socket.socket, "connect", refused)
    monkeypatch.setattr(socket, "create_connection", refused)


class Calls:
    """Every S3 call the stand-in is asked, by method name, in order."""

    def __init__(self, monkeypatch, sm):
        self.made: list[tuple[str, str]] = []
        real = sm.aws.client
        made = self.made

        def client(service, region):
            inner = real(service, region)

            class Spy:
                def __getattr__(self, name):
                    fn = getattr(inner, name)
                    if not callable(fn):
                        return fn

                    def call(*a, **k):
                        made.append((name, k.get("Bucket", "")))
                        return fn(*a, **k)
                    return call
            return Spy()
        monkeypatch.setattr(sm.aws, "client", client)

    def writes(self):
        return [m for m, _ in self.made if not m.startswith(("get_", "list_", "head_"))]


@pytest.fixture
def sample(no_aws, monkeypatch, tmp_path):
    sm = Sample(Settings(token_file=str(tmp_path / "console.token"), tag_rules_file=str(tmp_path / "tags.toml")),
                folder=tmp_path / "state")
    sm.aws.world.others[OTHER] = {"account": MEMBERS["sandbox"], "region": "us-east-1"}
    monkeypatch.setattr(cli.LAST_GOOD, "load", lambda path=None, **k: (sm.settings, "", []))
    AWS.append(sm.aws)
    yield sm
    AWS.pop()
    sm.close()


@pytest.fixture
def calls(sample, monkeypatch):
    return Calls(monkeypatch, sample)


def mine(sample) -> str:
    return next(n for n in sorted(sample.aws.world.buckets) if n.startswith("chen-li-"))


def new(name, *more, apply=False, region=None):
    return run([*NEW, "--name", name, *(["--region", region] if region else []), *more, "--json",
                *(["--apply"] if apply else [])])


def refusal(out) -> dict:
    doc = json.loads(out)
    assert doc["error"] == "refused", doc
    return doc["problems"]


def result(out) -> dict:
    return json.loads(out)["result"]


# ------------------------------------------------------------ the stand-in answers as S3 does

def test_the_stand_in_refuses_another_accounts_bucket_as_s3_does(sample):
    s3 = sample.aws.s3("us-east-1")
    for read in (lambda: s3.get_bucket_location(Bucket=OTHER, ExpectedBucketOwner=sample.aws.account_id()),
                 lambda: s3.get_bucket_location(Bucket=OTHER), lambda: s3.get_bucket_tagging(Bucket=OTHER)):
        with pytest.raises(SampleError) as e:
            read()
        assert e.value.response["Error"]["Code"] == "AccessDenied"
    with pytest.raises(SampleError) as e:
        s3.create_bucket(Bucket=OTHER)
    assert e.value.response["Error"]["Code"] == "BucketAlreadyExists"
    assert OTHER not in sample.aws.world.buckets


def test_the_stand_in_holds_a_deleted_name_for_another_region_only(sample):
    w = sample.aws.world
    w.deleted["made-up-gone-1"] = ("us-east-1", w.now() - timedelta(minutes=5))
    with pytest.raises(SampleError) as e:
        sample.aws.s3("eu-west-1").create_bucket(Bucket="made-up-gone-1",
                                                 CreateBucketConfiguration={"LocationConstraint": "eu-west-1"})
    assert e.value.response["Error"]["Code"] == "OperationAborted"
    sample.aws.s3("us-east-1").create_bucket(Bucket="made-up-gone-1")        # its own region takes it back at once
    w.deleted["made-up-gone-2"] = ("us-east-1", w.now() - timedelta(minutes=61))
    sample.aws.s3("eu-west-1").create_bucket(Bucket="made-up-gone-2",
                                             CreateBucketConfiguration={"LocationConstraint": "eu-west-1"})


def test_the_stand_in_keeps_where_and_when_a_bucket_was_deleted(sample):
    name = "made-up-short-lived-1"
    s3 = sample.aws.s3("eu-west-1")
    s3.create_bucket(Bucket=name, CreateBucketConfiguration={"LocationConstraint": "eu-west-1"})
    s3.delete_bucket(Bucket=name)
    was, at = sample.aws.world.deleted[name]
    assert was == "eu-west-1" and abs((sample.aws.world.now() - at).total_seconds()) < 60


# ------------------------------------------------------------ whose: free, this account's, another's

def test_whose_tells_free_mine_and_another_accounts(sample):
    s3, me = sample.aws.s3("us-east-1"), sample.aws.account_id()
    assert NF.whose(s3, FREE, me) == NF.FREE
    assert NF.whose(s3, mine(sample), me) == NF.MINE
    assert NF.whose(s3, OTHER, me) == NF.OTHER


class Answers:
    """An S3 client with set answers to the two reads whose() makes."""

    def __init__(self, location, names=(), listing=None):
        self.location, self.names, self.listing = location, names, listing

    def get_bucket_location(self, **kw):
        if isinstance(self.location, Exception):
            raise self.location
        return {"LocationConstraint": self.location}

    def list_buckets(self, **kw):
        if self.listing is not None:
            raise self.listing
        return {"Buckets": [{"Name": n} for n in self.names]}


def test_a_bucket_of_this_account_the_role_may_not_locate_is_still_this_accounts():
    denied = SampleError("AccessDenied", "Access Denied")
    assert NF.whose(Answers(denied, names=["made-up-mine-1"]), "made-up-mine-1", "111122223333") == NF.MINE
    assert NF.whose(Answers(denied, names=["made-up-mine-1"]), "made-up-else-1", "111122223333") == NF.OTHER


@pytest.mark.parametrize("code", ["403", "Forbidden", "AccessDenied"])
def test_every_way_s3_says_forbidden_reads_as_another_accounts(code):
    assert NF.whose(Answers(SampleError(code)), "made-up-else-1", "111122223333") == NF.OTHER


@pytest.mark.parametrize("code", ["NoSuchBucket", "404", "NotFound"])
def test_every_way_s3_says_not_there_reads_as_free(code):
    assert NF.whose(Answers(SampleError(code)), "made-up-free-1", "111122223333") == NF.FREE


@pytest.mark.parametrize("code", ["SlowDown", "ExpiredToken", "InternalError", "InvalidToken"])
def test_an_answer_not_about_the_name_is_raised_as_it_came(code):
    with pytest.raises(SampleError) as e:
        NF.whose(Answers(SampleError(code)), "made-up-x-1", "111122223333")
    assert e.value.response["Error"]["Code"] == code


def test_forbidden_with_no_list_to_tell_is_raised_as_it_came():
    with pytest.raises(SampleError) as e:
        NF.whose(Answers(SampleError("AccessDenied"), listing=SampleError("AccessDenied")), "made-up-x-1", "111122223333")
    assert e.value.response["Error"]["Code"] == "AccessDenied"


# ------------------------------------------------------------ tw-s3 new: dry run

def test_a_dry_run_refuses_another_accounts_name_and_makes_nothing(sample, calls):
    code, out, _ = new(OTHER)
    assert code == EXIT_FAILED
    assert refusal(out) == {"name": NF.OTHER_TAKEN}
    assert "another AWS account" in NF.OTHER_TAKEN and "pick another" in NF.OTHER_TAKEN
    assert calls.writes() == [] and OTHER not in sample.aws.world.buckets


def test_a_dry_run_refuses_a_name_this_account_has(sample, calls):
    code, out, _ = new(mine(sample))
    assert code == EXIT_FAILED and refusal(out) == {"name": NF.MINE_TAKEN}
    assert calls.writes() == []


def test_a_dry_run_of_a_free_name_plans_it(sample):
    code, out, err = new(FREE)
    assert code == EXIT_OK, err
    assert json.loads(out)["plan"]["bucket"] == FREE


def test_a_dry_run_in_words_says_why(sample):
    code, _, err = run([*NEW, "--name", OTHER])
    assert code == EXIT_FAILED and "taken by another AWS account" in err and "pick another" in err
    assert "AccessDenied" not in err and "403" not in err


def test_a_dry_run_where_s3_cannot_say_just_now_stops_with_plain_words(sample, monkeypatch):
    """For a typed name a busy S3 is said as for any read, never taken as a free name; the console's form goes on (its
    apply asks again)."""
    def busy(self, name):
        raise SampleError("SlowDown", "Please reduce your request rate.")
    monkeypatch.setattr(type(sample.aws.world), "bucket", busy)
    code, out, err = new(FREE)
    doc = json.loads(out)
    assert code == EXIT_FAILED and doc["status"] == "error" and "SlowDown" not in doc["message"], out + err
    t = tool(sample)
    assert t.plan({"type": "s3_bucket", "action": "create", "fields": form_fields(t, name=FREE)}, PERSON)["bucket"] == FREE


def test_a_suggested_name_is_checked_too(sample, monkeypatch):
    monkeypatch.setattr(cli, "build_plan", lambda *a, **k: build_plan(*a, **{**k, "chosen_name": OTHER}))
    code, out, _ = run([*NEW, "--json"])
    assert code == EXIT_FAILED and refusal(out) == {"name": NF.OTHER_TAKEN}


# ------------------------------------------------------------ tw-s3 new --apply and tw-s3 apply

def test_apply_refuses_another_accounts_name_before_any_write(sample, calls):
    code, out, _ = new(OTHER, apply=True)
    r = result(out)
    assert code == EXIT_FAILED and r["status"] == "refused"
    assert r["message"].startswith("That bucket name is taken by another AWS account.") and "Nothing was changed" in r["message"]
    assert r["calls"] == [] and calls.writes() == []
    assert "Could not confirm" not in r["message"] and "AccessDenied" not in r["message"]


def test_apply_refuses_a_name_this_account_has_before_any_write(sample, calls):
    code, out, _ = new(mine(sample), apply=True)
    r = result(out)
    assert code == EXIT_FAILED and r["status"] == "refused" and "already exists in this account" in r["message"]
    assert r["calls"] == [] and calls.writes() == []


def test_a_saved_plan_for_a_name_taken_since_is_refused(sample, tmp_path, calls):
    path = tmp_path / "plan.json"
    code, _, err = new(FREE, "--plan-file", str(path))
    assert code == EXIT_OK, err
    sample.aws.world.others[FREE] = {"account": MEMBERS["sandbox"], "region": "us-east-1"}      # someone took it since
    code, out, _ = run(["apply", str(path), "--json"])
    r = result(out)
    assert code == EXIT_FAILED and r["status"] == "refused" and "taken by another AWS account" in r["message"]
    assert calls.writes() == []
    del sample.aws.world.others[FREE]       # and the same file goes through once the name is free again
    code, out, err = run(["apply", str(path), "--json"])
    assert code == EXIT_OK and result(out)["status"] == "done", out + err


def test_a_name_taken_between_the_check_and_the_create_gets_plain_words(sample, monkeypatch):
    """S3 answered "no such bucket" a moment before another account made it: CreateBucket is refused, nothing is
    made, and the words say why."""
    sample.aws.world.others[FREE] = {"account": MEMBERS["sandbox"], "region": "us-east-1"}
    real = type(sample.aws.world).bucket

    def not_yet(self, name):
        if name == FREE:
            raise SampleError("NoSuchBucket", "The specified bucket does not exist")
        return real(self, name)
    monkeypatch.setattr(type(sample.aws.world), "bucket", not_yet)
    code, out, _ = new(FREE, apply=True)
    r = result(out)
    assert code == EXIT_FAILED and r["status"] == "failed"
    assert "Making the bucket failed. That bucket name is taken by another AWS account." in r["message"]
    assert "Nothing was changed" in r["message"] and "with resume" not in r["message"]
    assert [c["operation"] for c in r["calls"]] == ["CreateBucket"] and FREE not in sample.aws.world.buckets


def test_a_bucket_this_account_made_a_moment_ago_gets_plain_words(sample, monkeypatch):
    name = mine(sample)
    real = type(sample.aws.world).bucket
    first = [True]

    def not_yet(self, n):
        if n == name and first[0]:
            first[0] = False
            raise SampleError("NoSuchBucket", "The specified bucket does not exist")
        return real(self, n)
    monkeypatch.setattr(type(sample.aws.world), "bucket", not_yet)
    code, out, _ = new(name, apply=True)
    r = result(out)
    assert code == EXIT_FAILED and "This account already has a bucket of that name" in r["message"]
    assert "BucketAlreadyOwnedByYou" not in r["message"]


def test_apply_where_s3_cannot_say_whose_the_name_is_still_refuses(sample, monkeypatch, calls):
    from tidewater_s3 import sample as S

    def denied(self, *a, **kw):
        raise SampleError("AccessDenied", "Access Denied")
    monkeypatch.setattr(S.World, "bucket", denied)
    monkeypatch.setattr(S.FakeS3, "list_buckets", denied)
    plan = build_plan(BucketRequest("sales", "exports", "dev", "internal", 365), sample.settings, sample.aws.account_id(),
                      chosen_name=FREE)
    r = apply_plan(plan, sample.aws.s3(plan.region), sample.aws.account_id(), settings=sample.settings, sleep=lambda s: None)
    assert r.status == "refused" and r.message.startswith("Could not confirm who owns a bucket of this name.")
    assert r.calls == [] and calls.writes() == []


# ------------------------------------------------------------ a name deleted a moment ago

def make_and_delete(sample, name, region="us-east-1"):
    code, out, err = new(name, apply=True, region=region)
    assert code == EXIT_OK and result(out)["status"] == "done", out + err
    code, out, err = run(["delete", name, "--confirm", name, "--json"])
    assert code == EXIT_OK, out + err
    assert name not in sample.aws.world.buckets


def test_a_name_this_tool_deleted_lately_is_held_back_from_another_region(sample, calls):
    name = "made-up-moving-1"
    make_and_delete(sample, name)
    before = len(calls.made)
    code, out, _ = new(name, region="eu-west-1")
    words = refusal(out)["name"]
    assert code == EXIT_FAILED
    assert words.startswith("a bucket of that name was deleted from us-east-1 ") and "minute" in words
    assert "make it in us-east-1, wait until " in words and " UTC, or pick another name" in words
    assert calls.made[before:] == []        # the tool's own records tell: S3 is not even asked


def test_apply_holds_back_a_name_deleted_lately_before_any_call(sample, calls):
    name = "made-up-moving-2"
    make_and_delete(sample, name)
    before = len(calls.made)
    code, out, _ = new(name, apply=True, region="eu-west-1")
    assert code == EXIT_FAILED and refusal(out)["name"].startswith("a bucket of that name was deleted from us-east-1")
    plan = build_plan(BucketRequest("sales", "exports", "dev", "internal", 365, region="eu-west-1"), sample.settings,
                      sample.aws.account_id(), chosen_name=name)
    r = apply_plan(plan, sample.aws.s3("eu-west-1"), sample.aws.account_id(), settings=sample.settings)
    assert r.status == "refused"
    assert r.message.startswith("That name cannot be used here yet: a bucket of that name was deleted from us-east-1")
    assert r.message.endswith("Nothing was changed.") and r.calls == [] and not r.undo_file
    assert calls.made[before:] == []
    assert name not in sample.aws.world.buckets


def test_a_saved_plan_for_another_region_is_held_back_too(sample, tmp_path):
    name = "made-up-moving-3"
    path = tmp_path / "plan.json"
    code, _, err = new(name, "--plan-file", str(path), region="eu-west-1")
    assert code == EXIT_OK, err
    make_and_delete(sample, name)            # made and deleted in us-east-1 after the plan was saved
    code, out, _ = run(["apply", str(path), "--json"])
    r = result(out)
    assert code == EXIT_FAILED and r["status"] == "refused" and "deleted from us-east-1" in r["message"]


def test_a_name_deleted_lately_can_be_made_again_in_its_own_region(sample):
    name = "made-up-again-1"
    make_and_delete(sample, name)
    code, out, err = new(name, apply=True)
    assert code == EXIT_OK and result(out)["status"] == "done", out + err


def test_the_hold_ends_after_an_hour(sample):
    name = "made-up-moving-4"
    make_and_delete(sample, name)
    folder = UNDO.folder_for(sample.settings.state_dir)
    old = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - NF.HOLD_SECONDS - 60))
    for path in folder.glob("*.json"):
        doc = json.loads(path.read_text(encoding="utf-8"))
        if doc.get("action") == "delete":
            doc["started"] = doc["finished"] = old
            path.write_text(json.dumps(doc), encoding="utf-8")
    sample.aws.world.deleted.clear()           # and S3 has freed it by then
    code, out, err = new(name, apply=True, region="eu-west-1")
    assert code == EXIT_OK and result(out)["status"] == "done", out + err


def note(folder, **doc):
    folder.mkdir(exist_ok=True)
    (folder / f"{len(list(folder.iterdir()))}.json").write_text(json.dumps({
        "kind": UNDO.KIND, "action": "delete", "region": "us-east-1", "status": "done",
        "finished": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "calls": [{"operation": "DeleteBucket", "made": "yes"}], **doc}), encoding="utf-8")


def test_a_failed_delete_holds_nothing_back(tmp_path):
    folder = tmp_path / "undo"
    note(folder, bucket="made-up-kept-1", account_id="111122223333", status="failed",
         calls=[{"operation": "DeleteBucket", "made": "failed"}])
    assert NF.held_back(folder, "made-up-kept-1", "111122223333", "eu-west-1") is None


def test_another_accounts_delete_holds_nothing_back_unless_the_account_is_not_known(tmp_path):
    folder = tmp_path / "undo"
    note(folder, bucket="made-up-gone-9", account_id=MEMBERS["analytics"])
    assert NF.held_back(folder, "made-up-gone-9", MEMBERS["sandbox"], "eu-west-1") is None
    assert NF.held_back(folder, "made-up-gone-9", None, "eu-west-1").startswith("a bucket of that name was deleted")
    assert NF.held_back(folder, "made-up-gone-9", None, "us-east-1") is None


def test_the_newest_delete_is_the_one_that_counts(tmp_path):
    folder = tmp_path / "undo"
    t = time.time()
    note(folder, bucket="made-up-gone-7", account_id="111122223333", region="us-east-1",
         finished=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t - 1800)))
    note(folder, bucket="made-up-gone-7", account_id="111122223333", region="eu-west-1",
         finished=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t - 300)))
    assert NF.held_back(folder, "made-up-gone-7", "111122223333", "eu-west-1") is None
    assert "deleted from eu-west-1 5 minutes ago" in NF.held_back(folder, "made-up-gone-7", "111122223333", "us-east-1")


@pytest.mark.parametrize("finished", ["", "not a time", "2026-13-45T99:00:00Z", None, 5])
def test_a_damaged_note_time_holds_nothing_back(tmp_path, finished):
    folder = tmp_path / "undo"
    note(folder, bucket="made-up-gone-8", account_id="111122223333", finished=finished)
    assert NF.held_back(folder, "made-up-gone-8", "111122223333", "eu-west-1") is None


def test_a_note_from_the_future_holds_nothing_back(tmp_path):
    """A clock set back after the delete: the time cannot be trusted, so nothing is held back (S3 still says)."""
    folder = tmp_path / "undo"
    note(folder, bucket="made-up-gone-6", account_id="111122223333",
         finished=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 7200)))
    assert NF.held_back(folder, "made-up-gone-6", "111122223333", "eu-west-1") is None


def test_no_undo_folder_holds_nothing_back(tmp_path):
    assert NF.held_back(tmp_path / "none", "made-up-x-1", "111122223333", "eu-west-1") is None


def test_an_offline_plan_is_held_back_by_the_records_alone(sample, calls):
    name = "made-up-moving-5"
    make_and_delete(sample, name)
    before = len(calls.made)
    code, out, _ = run([*NEW, "--name", name, "--region", "eu-west-1", "--offline", "--json"])
    assert code == EXIT_FAILED and refusal(out)["name"].startswith("a bucket of that name was deleted from us-east-1")
    assert calls.made[before:] == []


def test_a_name_deleted_some_other_way_gets_plain_words_from_create_bucket(sample, calls):
    """No record of this tool says so: S3 refuses CreateBucket, nothing is made, and the words say what to do."""
    name = "made-up-gone-elsewhere-1"
    sample.aws.world.deleted[name] = ("us-east-1", sample.aws.world.now() - timedelta(minutes=3))
    code, out, err = new(name, region="eu-west-1")
    assert code == EXIT_OK, err             # nothing tells yet: S3 says the name is free
    code, out, _ = new(name, apply=True, region="eu-west-1")
    r = result(out)
    assert code == EXIT_FAILED and r["status"] == "failed"
    assert "Making the bucket failed. S3 has not freed that name yet" in r["message"]
    assert "Wait an hour and apply again, or pick another name." in r["message"]
    assert "busy" not in r["message"] and "may or may not" not in r["message"]
    assert "Nothing was changed" in r["message"] and "with resume" not in r["message"]
    assert calls.writes() == ["create_bucket"] and name not in sample.aws.world.buckets


# ------------------------------------------------------------ names S3 never takes: refused before AWS is asked

class Untouchable:
    """Any use of AWS fails the test."""

    def __getattr__(self, name):
        raise AssertionError(f"AWS was asked: {name}")


@pytest.mark.parametrize("name", ["My-Bucket", "ab", "a" * 64, "abc..def", "198.51.100.7", "-abc", "abc-", "abc_def",
                                  "xn--abc", "abc-s3alias", "abc--ol-s3", "sthree-abc", "abc def",
                                  "abc\N{ZERO WIDTH SPACE}def"])
def test_a_name_s3_never_takes_is_refused_before_aws_is_asked(sample, name):
    code, out, err = run([*NEW, f"--name={name}", "--json"], aws=Untouchable())
    assert code == EXIT_FAILED and "name" in json.loads(out)["problems"], out + err


def test_a_saved_plan_whose_name_was_changed_by_hand_is_refused_before_any_call(sample, tmp_path):
    path = tmp_path / "plan.json"
    code, _, err = new(FREE, "--plan-file", str(path))
    assert code == EXIT_OK, err
    path.write_text(path.read_text(encoding="utf-8").replace(FREE, "Made_Up_Bad_Name"), encoding="utf-8")
    code, out, err = run(["apply", str(path), "--json"], aws=Untouchable())
    assert code == EXIT_FAILED, out + err
    assert "AWS was asked" not in out + err


# ------------------------------------------------------------ the console's New bucket form

def tool(sample):
    return BucketsTool(sample.settings, sample.aws, sample.state)


def form_fields(t, **change):
    form = t.form("s3_bucket", {}, PERSON)
    fields = {f["key"]: f["default"] for f in form["fields"] if f.get("default") not in (None, "")}
    return {**fields, "sensitivity": "internal", **change}


def form_refused(t, fields):
    with pytest.raises(PlanRefused) as e:
        t.plan({"type": "s3_bucket", "action": "create", "fields": fields}, PERSON)
    return e.value.problems


def test_the_form_refuses_another_accounts_name_on_the_name_field(sample, calls):
    t = tool(sample)
    assert form_refused(t, form_fields(t, name=OTHER)) == {"name": NF.OTHER_TAKEN}
    assert calls.writes() == []


def test_the_form_refuses_a_name_this_account_has(sample):
    t = tool(sample)
    assert form_refused(t, form_fields(t, name=mine(sample))) == {"name": NF.MINE_TAKEN}


def test_the_form_refuses_a_name_deleted_lately_from_another_region(sample):
    name = "made-up-moving-6"
    make_and_delete(sample, name)
    t = tool(sample)
    words = form_refused(t, form_fields(t, name=name, region="eu-west-1"))["name"]
    assert words.startswith("a bucket of that name was deleted from us-east-1")


def test_the_form_plans_a_free_name(sample):
    t = tool(sample)
    plan = t.plan({"type": "s3_bucket", "action": "create", "fields": form_fields(t, name=FREE)}, PERSON)
    assert plan["bucket"] == FREE
