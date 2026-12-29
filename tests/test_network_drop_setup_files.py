"""The network going at every call of tw-s3 setup, the image's setup and the file commands
(the apply and undo paths are in test_network_drop.py). Each command is run once to
count its calls, reads and the sign-in too. Then, for every one of them and in four ways (the call was made and its answer
lost, it was not made and nobody can tell, AWS was never reached, or it was answered and the network went right after),
it is run with every call from there on failing. It must end in plain words that are true of what was made. Then the network
is back and the same command is run again: it finishes, or says in plain words that it is done already, and a third run
makes nothing. Offline: an AWS in memory for setup, the sample's made-up files for the file commands; no boto3 session, no
network."""

from __future__ import annotations

import copy
import io
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
from botocore.exceptions import ConnectionClosedError, EndpointConnectionError, ReadTimeoutError
from tidewater_toolkit.aws import GuardedClient

import test_setup_coverage as SC
from test_partial_failure_replay import no_aws  # noqa: F401
from tidewater_s3 import cli, image
from tidewater_s3 import files as FILES
from tidewater_s3.setup import apply_setup, plan_setup

URL = "https://s3.us-east-1.amazonaws.com"
ACCOUNT = SC.ACCOUNT
SHAPES = ("lost", "silent", "unsent", "after")
# What counts as a call to AWS on a stand-in client; anything else (a link signed on this machine, a value) passes.
CALLS = ("get_", "list_", "head_", "describe_", "put_", "create_", "delete_", "update_", "upload_", "complete_", "abort_",
         "copy_", "attach_", "enable_", "tag_", "untag_")
NETWORK = ("check the network", "Check the network", "Could not reach AWS", "may or may not have been made",
           "could not switch to the role yet")


class Drop:
    """Between a command and the made-up AWS. From call number at on, the network is gone.
    shape: lost (that call is made, its answer never comes), silent (it is not made, and nobody can tell),
    unsent (AWS was never reached), after (that call is answered, and the network goes right after it)."""

    def __init__(self, at: int = 10 ** 9, shape: str = "after") -> None:
        self.at, self.shape, self.down, self.calls, self.last = at, shape, False, 0, ""

    def call(self, name: str, fn: Any, *a: Any, **k: Any) -> Any:
        if self.down:
            raise EndpointConnectionError(endpoint_url=URL)
        self.calls += 1
        self.last = name
        if self.calls < self.at:
            return fn(*a, **k)
        self.down = True
        if self.shape == "unsent":
            raise EndpointConnectionError(endpoint_url=URL)
        if self.shape == "silent":
            raise ReadTimeoutError(endpoint_url=URL)
        try:
            answer = fn(*a, **k)
        except Exception:
            if self.shape == "lost":        # AWS's refusal is an answer too, and it never came
                raise ConnectionClosedError(endpoint_url=URL) from None
            raise
        if self.shape == "lost":
            raise ConnectionClosedError(endpoint_url=URL)
        return answer

    def wire(self, inner: Any) -> Any:
        net = self

        class Wire:
            def __getattr__(self, name: str) -> Any:
                fn = getattr(inner, name)
                if not callable(fn) or not name.startswith(CALLS):
                    return fn
                return lambda *a, **k: net.call(name, fn, *a, **k)
        return Wire()


def plain(text: str, where: str) -> None:
    assert "Traceback" not in text and "Error:" not in text and "botocore" not in text, f"{where}: {text}"


def said_why(text: str, where: str) -> None:
    assert any(w in text for w in NETWORK), f"{where}: {text}"


# ------------------------------------------------------------------------------------------------ tw-s3 setup

class Access:
    """The person's sign-in for setup, on the AWS in memory; asking who is signed in is a call too."""

    def __init__(self, aws: Any, net: Drop | None = None) -> None:
        self.aws, self.net = aws, net or Drop()

    def account_id(self) -> str:
        return self.net.call("get_caller_identity", lambda: self.aws.account)

    def client(self, service: str, region: str) -> Any:
        return self.net.wire(self.aws.client(service, region))


SETUPS = {"role": [], "kms": ["--kms"], "log-buckets": ["--log-buckets"], "block-public-access": ["--block-public-access"],
          "backups": ["--backups"], "replication": ["--replication"], "cost-tags": ["--cost-tags"]}
SETUPS["all"] = [f for flags in SETUPS.values() for f in flags]
KEY_WARNING = ("look at the new key in AWS (KMS)", "Look in KMS for a new key with no alias")


def setup(aws: Any, flags: list[str], net: Drop | None = None) -> tuple[int, str]:
    out = io.StringIO()
    code = cli.main(["setup", *flags, "--apply"], aws=Access(aws, net), out=out, err=out)
    return code, out.getvalue()


def account(aws: Any) -> dict[str, Any]:
    """What is in the made-up account, but for its KMS keys (a key made twice is told apart below)."""
    return copy.deepcopy({k: getattr(aws, k) for k in ("roles", "buckets", "public_block", "lens", "aliases", "vaults",
                                                         "cost_tags")})


def named_keys(aws: Any) -> dict[str, Any]:
    """The account with each alias as "there" in place of its key's ID."""
    found = account(aws)
    found["aliases"] = {region: sorted(names) for region, names in found["aliases"].items()}
    return found


@pytest.mark.usefixtures("role_named")
@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("case", list(SETUPS))
def test_setup_cut_off_at_any_call_is_finished_by_running_it_again(no_aws, case, shape):  # noqa: F811
    flags = SETUPS[case]
    clean, count = SC.FakeAws(), Drop()
    assert setup(clean, flags, count)[0] == 0
    assert count.calls >= 6
    for at in range(1, count.calls + 1):
        aws, net = SC.FakeAws(), Drop(at, shape)
        code, text = setup(aws, flags, net)
        where = f"setup {case}, {shape} at call {at} ({net.last})"
        plain(text, where)
        assert (code == 0) is (shape == "after" and at == count.calls), f"{where}: {text}"
        if code:
            said_why(text, where)
        one_tag_short = [n for n, b in aws.buckets.items() if not b["tags"]]
        code, again = setup(aws, flags)
        plain(again, where)
        if one_tag_short:
            # Cut between making the access-log bucket and its tag, the very next call: nothing says whose it is, so
            # setup leaves it alone and says how to go on. Doing as it says finishes it.
            [name] = one_tag_short
            assert code != 0 and "There is already a bucket named" in again, f"{where}: {again}"      # its account number is hidden
            assert f"give it the tag ManagedBy={SC.S.managed_by}/setup in S3 and run setup again" in again
            aws.buckets[name]["tags"] = {"ManagedBy": f"{SC.S.managed_by}/setup"}
            code, again = setup(aws, flags)
            aws.buckets[name]["tags"]["Purpose"] = "access-logs"        # the one thing finishing does not put back
        assert code == 0 and "Result: failed" not in again, f"{where}: {again}"
        made = list(aws.made)
        code, third = setup(aws, flags)
        assert code == 0 and aws.made == made and "Nothing to make: everything is there." in third, f"{where}: {third}"
        assert named_keys(aws) == named_keys(clean), where
        for region, keys in aws.keys.items():
            # Setup finds its key by the alias made after it: cut between the two, the next run makes another, and
            # the first run said to look for it.
            assert aws.aliases[region][SC.S.kms_alias] == keys[-1] and len(keys) <= 2, where
            assert len(keys) == 1 or any(w in text for w in KEY_WARNING), f"{where}: {text}"


def cut_log_bucket(method: str) -> Any:
    """An account where setup --log-buckets met a dead network at this call."""
    aws = SC.FakeAws()
    plan = plan_setup(SC.S, aws.client, ACCOUNT, log_buckets=True)
    real = aws.client

    def client(service: str, region: str) -> Any:
        net = Drop()
        if service == "s3" and region == "us-east-1":
            net = stop
        return net.wire(real(service, region))

    class Stop(Drop):
        def call(self, name: str, fn: Any, *a: Any, **k: Any) -> Any:
            if name == method or self.down:
                self.down = True
                raise EndpointConnectionError(endpoint_url=URL)
            return fn(*a, **k)
    stop = Stop()
    result = apply_setup(plan, client, ACCOUNT)
    assert result.status == "failed" and "Run setup again: it goes on from what is there." in result.message
    return aws


def test_the_log_bucket_is_tagged_first_and_gets_its_policy_last():
    plan = plan_setup(SC.S, None, ACCOUNT, log_buckets=True)
    ops = [c.operation for c in plan.calls if c.service == "s3" and c.region == "us-east-1"]
    assert ops == ["CreateBucket", "PutBucketTagging", "PutPublicAccessBlock", "PutBucketEncryption",
                   "PutBucketLifecycleConfiguration", "PutBucketPolicy"]


@pytest.mark.parametrize("method, left", [("put_public_access_block", 4), ("put_bucket_encryption", 4),
                                          ("put_bucket_lifecycle_configuration", 4), ("put_bucket_policy", 4)])
def test_a_log_bucket_a_cut_off_setup_left_unfinished_is_finished(method, left):
    """Was refused for good: "There is already a bucket named ...", as its tag was the last call."""
    aws = cut_log_bucket(method)
    name = f"s3-access-logs-{ACCOUNT}-us-east-1"
    plan = plan_setup(SC.S, aws.client, ACCOUNT, log_buckets=True)
    assert plan.refused == []
    assert f"{name}: a setup that was cut off left it unfinished; this run finishes it" in plan.already
    mine = [c.operation for c in plan.calls if c.parameters.get("Bucket") == name]
    assert mine == ["PutPublicAccessBlock", "PutBucketEncryption", "PutBucketLifecycleConfiguration", "PutBucketPolicy"][-left:]
    assert apply_setup(plan, aws.client, ACCOUNT).status == "done"
    again = plan_setup(SC.S, aws.client, ACCOUNT, log_buckets=True)
    assert (again.calls, again.refused) == ([], [])
    whole = SC.FakeAws()
    apply_setup(plan_setup(SC.S, whole.client, ACCOUNT, log_buckets=True), whole.client, ACCOUNT)
    assert aws.buckets == whole.buckets and aws.lens == whole.lens


def test_a_log_bucket_made_but_never_tagged_is_left_alone_with_the_way_on():
    aws = cut_log_bucket("put_bucket_tagging")
    name = f"s3-access-logs-{ACCOUNT}-us-east-1"
    plan = plan_setup(SC.S, aws.client, ACCOUNT, log_buckets=True)
    [refused] = [r for r in plan.refused if name in r]
    assert "no tag says this setup made it. To use it for logs, name it in the setting access_log_buckets for us-east-1." in refused
    assert f"give it the tag ManagedBy={SC.S.managed_by}/setup in S3 and run setup again to finish it" in refused
    assert not [c for c in plan.calls if c.parameters.get("Bucket") == name]


def test_a_finished_log_bucket_of_an_earlier_version_is_not_touched():
    """One made before this job has its tag and its policy; the order they were put in makes no difference."""
    aws = SC.FakeAws()
    apply_setup(plan_setup(SC.S, aws.client, ACCOUNT, log_buckets=True), aws.client, ACCOUNT)
    before = copy.deepcopy(aws.buckets)
    plan = plan_setup(SC.S, aws.client, ACCOUNT, log_buckets=True)
    assert plan.calls == [] and not any("unfinished" in a for a in plan.already)
    assert aws.buckets == before


# ------------------------------------------------------------------------------------------------ the image's setup

class _ImageClient(SC._Client):
    """The in-memory AWS with the runner's IAM user, its one permission and its access keys."""

    def _user(self, name: str) -> dict[str, Any]:
        if name not in self.aws.users:
            raise SC.err("NoSuchEntity")
        return self.aws.users[name]

    def _iam_get_user(self, UserName: str) -> dict[str, Any]:
        self._user(UserName)
        return {"User": {"UserName": UserName}}

    def _iam_create_user(self, UserName: str, **_: Any) -> dict[str, Any]:
        if UserName in self.aws.users:
            raise SC.err("EntityAlreadyExists")
        self.aws.users[UserName] = {"policies": {}, "keys": []}
        return {"User": {"UserName": UserName}}

    def _iam_get_user_policy(self, UserName: str, PolicyName: str) -> dict[str, Any]:
        user = self._user(UserName)
        if PolicyName not in user["policies"]:
            raise SC.err("NoSuchEntity")
        return {"PolicyDocument": json.loads(user["policies"][PolicyName])}

    def _iam_put_user_policy(self, UserName: str, PolicyName: str, PolicyDocument: str) -> dict[str, Any]:
        self._user(UserName)["policies"][PolicyName] = PolicyDocument
        return {}

    def _iam_list_access_keys(self, UserName: str) -> dict[str, Any]:
        return {"AccessKeyMetadata": [{"AccessKeyId": k} for k in self._user(UserName)["keys"]]}

    def _iam_create_access_key(self, UserName: str) -> dict[str, Any]:
        keys = self._user(UserName)["keys"]
        if len(keys) >= 2:
            raise SC.err("LimitExceeded")
        keys.append(f"TESTKEYID000000000{len(keys) + 1}")      # made up
        return {"AccessKey": {"AccessKeyId": keys[-1], "SecretAccessKey": KEY_TEXT}}


class ImageAws(SC.FakeAws):
    def __init__(self) -> None:
        super().__init__()
        self.users: dict[str, dict[str, Any]] = {}

    def client(self, service: str, region: str) -> Any:
        return GuardedClient(_ImageClient(self, service, region), service, self.allowed[service])


KEY_TEXT = "made-up-text-for-tests-only"
RUNNER = "tidewater-s3-runner"
CLOUD = {"access_key_id": "made-up", "secret_access_key": "made-up", "session_token": "made-up", "region": "us-east-1",
         "account_id": ACCOUNT}
NOT_YET = "the runner's key could not switch to the role yet"


def install(aws: Any, data: Path, net: Drop | None = None) -> tuple[int, dict[str, Any]]:
    """The image's setup as the console runs it: the plan, then the apply of that plan. The last call is the new key
    switching to the role."""
    access = Access(aws, net)

    def check(*_: Any) -> str:
        try:
            access.net.call("assume_role", lambda: None)
        except Exception:
            return NOT_YET
        return ""

    def step(word: str, more: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        out = io.StringIO()
        doc = {"contract": "v1", "step": word, "cloud": CLOUD, **more}
        code = image.main(["setup", word], io.StringIO(json.dumps(doc)), out, data, lambda _cloud: access, check)
        return code, json.loads(out.getvalue())
    code, answer = step("plan", {})
    if code:
        return code, answer
    return step("apply", {"plan": answer["plan"]})


@pytest.mark.parametrize("shape", SHAPES)
def test_the_images_setup_cut_off_at_any_call_is_finished_by_running_it_again(no_aws, tmp_path, monkeypatch, shape):  # noqa: F811
    monkeypatch.setattr(image.os, "environ", dict(os.environ))      # the image's setup sets its container's own
    count = Drop()
    (tmp_path / "count").mkdir()
    assert install(ImageAws(), tmp_path / "count", count) == (0, {"status": "done", "read_back": count_done()})
    assert count.calls == 14
    for at in range(1, count.calls + 1):
        aws, net, data = ImageAws(), Drop(at, shape), tmp_path / f"at{at}"
        data.mkdir()
        code, answer = install(aws, data, net)
        where = f"the image's setup, {shape} at call {at} ({net.last})"
        said = json.dumps(answer)
        plain(said, where)
        assert KEY_TEXT not in said
        if code:
            said_why(answer["message"], where)
        elif shape == "after" and at == count.calls:
            assert answer["status"] == "done", where
        else:       # everything is made; only the new key's first switch to the role met the dead network
            assert answer["status"] == "differs" and NOT_YET in answer["read_back"], f"{where}: {answer}"
        code, again = install(aws, data)
        assert (code, again.get("status")) == (0, "done"), f"{where}: {again}"
        made = list(aws.made)
        assert install(aws, data)[1]["status"] == "done" and aws.made == made, where
        # The key in the data folder is the runner's newest, and it is whole.
        keys = aws.users[RUNNER]["keys"]
        assert image.saved_key_id(data) == keys[-1] and KEY_TEXT in (data / "aws" / "credentials").read_text(), where
        # A second key only where the first was made and its secret never came: the first run said to delete it.
        assert len(keys) == 1 or "Look at the runner's access keys in IAM and delete a new one" in answer["message"], where
        assert set(aws.roles) == {SC.S.role_name} and list(aws.users) == [RUNNER], where


def count_done() -> str:
    return ("The role and the runner are there; the runner's key switches to the role in account "
            f"{ACCOUNT}. Settings: /data/settings.toml.")


# ------------------------------------------------------------------------------------------------ the file commands

BUCKET = "chen-li-dev-use1-a9r4"
NOW = datetime(2026, 12, 15, tzinfo=timezone.utc)
BIG = 11 * 1024 * 1024      # three parts of 5 MB, the smallest S3 takes


class Person:
    """The person's own sign-in on the sample's made-up files; asking who is signed in is a call too."""

    sample = True

    def __init__(self, inner: Any, net: Drop | None = None) -> None:
        self.inner, self.net = inner, net or Drop()

    def who(self) -> dict[str, str]:
        return self.net.call("get_caller_identity", self.inner.who)

    def client(self, service: str, region: str) -> Any:
        return self.net.wire(self.inner.client(service, region))

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)


def run(person: Any, argv: list[str], net: Drop | None = None) -> tuple[int, str]:
    out = io.StringIO()
    code = cli.main(argv, files=Person(person, net), out=out, err=out, inp=io.StringIO(""))
    return code, out.getvalue()


def kept(person: Any) -> dict[str, list[tuple[bool, int, str]]]:
    """Every made-up file's versions, oldest first: (a delete marker, its size, its storage class)."""
    return {key: [(v.body is None, len(v.body or b""), v.storage_class) for v in versions]
            for (_bucket, key), versions in person.files.files.items()}


def unfinished(person: Any, key: str, parts: bool = False) -> int:
    """How many unfinished uploads of the file S3 keeps; with parts, how many parts they hold (what costs storage)."""
    found = [u for u in person.files.list_multipart_uploads(Bucket=BUCKET).get("Uploads") or [] if u["Key"] == key]
    if not parts:
        return len(found)
    return sum(len(person.files.list_parts(Bucket=BUCKET, Key=key, UploadId=u["UploadId"]).get("Parts") or []) for u in found)


# Commands that only read: (the command, whether a second run prints what an undisturbed one does).
READS = {
    "files": (["files", BUCKET], True),
    "files-folder": (["files", BUCKET, "reports/"], True),
    "files-versions": (["files", BUCKET, "--versions"], True),
    "files-details": (["files", BUCKET, "--encryption", "--metadata", "--checksums", "--object-lock", "--replication", "--acl"],
                      True),
    "uploads": (["uploads", BUCKET], True),
    "versions": (["versions", BUCKET, "notes/plan.md"], True),
    "old-versions": (["old-versions", BUCKET], True),
    "link": (["link", BUCKET, "README.txt"], False),        # the link holds the time it was signed
}


def person() -> Any:
    return FILES.SampleFilesAccess(ACCOUNT, [BUCKET], NOW, {})


@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("case", list(READS))
def test_a_reading_file_command_cut_off_at_any_call_changes_nothing_and_runs_again(no_aws, case, shape):  # noqa: F811
    argv, same = READS[case]
    count = Drop()
    code, whole = run(person(), argv, count)
    assert code == 0 and count.calls >= 3
    for at in range(1, count.calls + 1):
        p, net = person(), Drop(at, shape)
        before = kept(p)
        code, text = run(p, argv, net)
        where = f"{case}, {shape} at call {at} ({net.last})"
        plain(text.replace("Error (aws):", ""), where)
        if code:
            said_why(text, where)
            assert "Nothing was changed" in text or case == "link", f"{where}: {text}"
        code, again = run(p, argv)
        assert code == 0 and (again == whole or not same), f"{where}: {again}"
        assert kept(p) == before, where


def test_a_download_cut_off_at_any_call_keeps_nothing_and_runs_again(no_aws, tmp_path):  # noqa: F811
    count = Drop()
    assert run(person(), ["get", BUCKET, "README.txt", str(tmp_path / "whole.txt")], count)[0] == 0
    for shape in SHAPES:
        for at in range(1, count.calls + 1):
            p, net, dest = person(), Drop(at, shape), tmp_path / f"{shape}-{at}.txt"
            argv = ["get", BUCKET, "README.txt", str(dest)]
            code, text = run(p, argv, net)
            where = f"get, {shape} at call {at} ({net.last})"
            plain(text.replace("Error (aws):", ""), where)
            if code:
                said_why(text, where)
                assert "Nothing was downloaded." in text and not dest.exists(), f"{where}: {text}"
                assert run(p, argv)[0] == 0, where
            assert dest.read_bytes() == (tmp_path / "whole.txt").read_bytes(), where


# Commands that change a file: the command, the file it changes, and the words of a second run that finds it done.
NOT_MADE = ("Nothing was uploaded.", "Nothing was deleted.", "Nothing was changed.", "Nothing more was sent, and S3 keeps",
            "The file in the bucket is as it was.")
IN_DOUBT = ("may or may not have been made", "May or may not be deleted")
WRITES = {
    "put": (["put", BUCKET, "SMALL", "new.txt"], "new.txt", ""),
    "put-parts": (["put", BUCKET, "LARGE", "big.bin", "--part-size", "5"], "big.bin", ""),
    "put-parts-resume": (["put", BUCKET, "LARGE", "big.bin", "--part-size", "5"], "big.bin", ""),
    "rm": (["rm", BUCKET, "README.txt", "--confirm", "README.txt"], "README.txt", "its newest version is a delete marker"),
    "rm-folder": (["rm", BUCKET, "reports/", "--folder", "--confirm", "reports/"], "reports/", "are deleted already"),
    "restore": (["restore", BUCKET, "notes/plan.md", "v5a"], "notes/plan.md", ""),
    "class": (["class", BUCKET, "README.txt", "STANDARD_IA", "--apply"], "README.txt",
              "has the storage class Infrequent Access already"),
}


@pytest.fixture
def sources(tmp_path, monkeypatch):
    """A small file and one large enough for three parts, with uploads going in parts from 1 MB."""
    monkeypatch.setattr(FILES, "PART_THRESHOLD", 1024 * 1024)
    small, large = tmp_path / "a.txt", tmp_path / "big.bin"
    small.write_text("made up")
    large.write_bytes(bytes(range(256)) * (BIG // 256))
    return {"SMALL": str(small), "LARGE": str(large)}


@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("case", list(WRITES))
def test_a_changing_file_command_cut_off_at_any_call_says_what_is_true_and_runs_again(no_aws, sources, case, shape):  # noqa: F811
    argv, key, done_already = WRITES[case]
    argv = [sources.get(a, a) for a in argv]
    # An upload that is carried on keeps the size of its parts, so --resume goes without --part-size.
    second = [argv[0], "--resume", *argv[1:-2]] if case == "put-parts-resume" else argv
    clean, count = person(), Drop()
    start = kept(clean)
    assert run(clean, argv, count)[0] == 0
    end = kept(clean)
    assert end != start and count.calls >= 3
    for at in range(1, count.calls + 1):
        p, net = person(), Drop(at, shape)
        code, text = run(p, argv, net)
        where = f"{case}, {shape} at call {at} ({net.last})"
        plain(text.replace("Error (aws):", ""), where)
        now = kept(p)
        assert now in (start, end), f"{where}: neither as it was nor as asked"      # never half a change
        assert (code == 0) is (shape == "after" and at == count.calls) or (code == 0 and now == end), f"{where}: {text}"
        if code:
            said_why(text, where)
            # What it says is true: "nothing was ..." only when nothing was, and a change in doubt is named as one.
            assert any(w in text for w in NOT_MADE) is not any(w in text for w in IN_DOUBT), f"{where}: {text}"
            if now == end:
                assert any(w in text for w in IN_DOUBT), f"{where}: {text}"
                assert f"tw-s3 versions {BUCKET}" in text or "To bring them back: tw-s3 restore --deleted" in text, f"{where}: {text}"
            if key == "big.bin" and unfinished(p, key) and net.last != "create_multipart_upload":
                # Parts that may be left to pay for are named, with where to see them or how to carry on. (An upload
                # begun whose answer was lost has no part yet, and costs nothing.)
                assert f"tw-s3 uploads {BUCKET}" in text or "--resume" in text, f"{where}: {text}"
        code, again = run(p, second)
        plain(again.replace("Error (refused):", ""), where)
        if now == start:
            assert code == 0 and kept(p) == end, f"{where}: {again}"
        elif done_already:      # made the first time: the second run says so, and changes nothing more
            assert code != 0 and done_already in again and kept(p) == end, f"{where}: {again}"
        else:                   # an upload or a restore made the first time: once more is one more version, nothing lost
            assert code == 0, f"{where}: {again}"
            after = kept(p)
            assert after[key][:len(end[key])] == end[key] and after[key][-1] == end[key][-1], where
            assert len(after[key]) == len(end[key]) + 1 and {k: v for k, v in after.items() if k != key} == \
                {k: v for k, v in end.items() if k != key}, where
        if case == "put-parts-resume":
            # An upload begun before its first part arrived may stay (nothing to compare with the file): it holds nothing.
            assert unfinished(p, key, parts=True) == 0, f"{where}: parts left behind after --resume"
