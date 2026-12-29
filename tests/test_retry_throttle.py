"""Throttling and timeouts from AWS: reads are tried again, with a
growing wait, three times in all; a write that is not safe to make twice is never sent again unless AWS clearly did
not make it; and when nobody can say whether a write was made, the tool says so instead of "nothing was changed".
Real botocore clients with made-up keys, answered before anything is sent; the waits are noted, not waited."""

from __future__ import annotations

import io
import json

import boto3
import pytest
from botocore.awsrequest import AWSResponse
from botocore.exceptions import ClientError, ConnectionClosedError, ConnectTimeoutError, ReadTimeoutError
from botocore.session import Session as BotocoreSession
from test_partial_failure_replay import (CASES, CHEN, NEW, PERSON, apply, made, no_aws, notes,  # noqa: F401
                                         plan, run)

import tidewater_s3.cli as cli
from tidewater_s3 import files as FILES
from tidewater_s3 import image
from tidewater_s3 import retries as R
from tidewater_s3 import trouble as TR
from tidewater_s3.aws import ALLOWED, AwsAccess
from tidewater_s3.sample import SampleError
from tidewater_s3.settings import Settings
from tidewater_s3.setup import SETUP_ALLOWED, SetupAccess, SetupCall, SetupPlan, apply_setup

URL = "https://made-up.example.com"
ACCOUNT = "111122223333"
MAYBE = "may or may not"
# Every write that is not safe to make twice. A new call must be put here, or named safe in retries.py, on purpose.
ONCE = {
    "CreateBucket", "DeleteBucket", "CreateBackupPlan", "UpdateBackupPlan", "DeleteBackupPlan", "CreateBackupSelection",
    "DeleteBackupSelection", "CreateJob", "DeleteStorageLensConfiguration", "CreateAccessPoint", "DeleteAccessPoint",
    "CreateGrant", "RevokeGrant", "CreateTableBucket", "DeleteTableBucket", "CreateNamespace", "DeleteNamespace",
    "CreateCatalog", "DeleteCatalog", "CreateMalwareProtectionPlan", "UpdateMalwareProtectionPlan",
    "DeleteMalwareProtectionPlan", "CreateRole", "UpdateAssumeRolePolicy", "AttachRolePolicy", "CreateUser",
    "CreateAccessKey", "CreateBackupVault", "UpdateCostAllocationTagsStatus", "CreateKey", "CreateAlias",
    "EnableKeyRotation", "PutObject", "CreateMultipartUpload", "CompleteMultipartUpload", "DeleteObject", "DeleteObjects",
    "CopyObject",
    # Machine identity (setup): a repeat could make a second trust anchor or profile of the same name.
    "CreateTrustAnchor", "UpdateTrustAnchor", "DisableTrustAnchor", "DeleteTrustAnchor", "CreateProfile",
    "UpdateProfile", "DeleteProfile"}
# Of those, the ones AWS knows again by the request's own token.
TOKEN = {"CreateBackupPlan", "CreateBackupSelection", "CreateJob", "CreateMalwareProtectionPlan", "CreateBackupVault"}
LISTS = {"tool": ALLOWED, "setup": SETUP_ALLOWED, "files": FILES.FILES_ALLOWED}


class Raw:
    def __init__(self, body):
        self.body = body

    def stream(self, **_):
        yield self.body


def says(status, code):
    """The same refusal as S3 (XML) or a JSON service says it."""
    def answer(service):
        if service in ("s3", "s3control", "iam", "sts"):
            inner = f"<Error><Code>{code}</Code><Message>made up</Message></Error>"
            wrapped = inner if service == "s3" else f"<ErrorResponse>{inner}</ErrorResponse>"
            return AWSResponse(URL, status, {}, Raw(wrapped.encode()))
        return AWSResponse(URL, status, {"x-amzn-errortype": code}, Raw(json.dumps({"__type": code}).encode()))
    return answer


def raises(kind):
    def answer(_service):
        raise kind(endpoint_url=URL)
    return answer


# kind -> (the answer, whether AWS may have made the call all the same)
ANSWERS = {
    "throttled": (says(503, "SlowDown"), False), "too-many": (says(429, "TooManyRequestsException"), False),
    "throttling-400": (says(400, "ThrottlingException"), False), "never-reached": (raises(ConnectTimeoutError), False),
    "no-answer": (raises(ReadTimeoutError), True), "cut-off": (raises(ConnectionClosedError), True),
    "inside-aws": (says(500, "InternalError"), True), "unavailable": (says(503, "ServiceUnavailable"), True)}


@pytest.fixture
def wire(monkeypatch):
    """The wire: every request is noted and answered by wire.answer(service); the waits between tries are noted."""
    class Wire:
        def __init__(self):
            self.sent, self.bodies, self.waits, self.answer = [], [], [], None

        def on_send(self, request, event_name, **_):
            _before, service, operation = event_name.split(".")
            self.sent.append(operation)
            self.bodies.append(request.body)
            return self.answer({"s3-control": "s3control"}.get(service, service))
    w = Wire()
    for name, value in (("AWS_ACCESS_KEY_ID", "MADEUP"), ("AWS_SECRET_ACCESS_KEY", "made-up"),
                        ("AWS_EC2_METADATA_DISABLED", "true"), ("AWS_CONFIG_FILE", "/nonexistent"),
                        ("AWS_SHARED_CREDENTIALS_FILE", "/nonexistent")):
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.setattr("botocore.endpoint.time.sleep", w.waits.append)
    real = boto3.Session

    def hooked(*a, **k):
        session = real(*a, **k)
        session.events.register("before-send", w.on_send)
        return session
    monkeypatch.setattr(boto3, "Session", hooked)
    return w


CLIENTS = {
    "tool": lambda service: AwsAccess().client(service, "us-east-1"),
    "setup": lambda service: SetupAccess().client(service, "us-east-1"),
    "image": lambda service: image.access_from({"access_key_id": "MADEUP", "secret_access_key": "made-up",
                                                "session_token": "made-up", "region": "us-east-1"}
                                               ).client(service, "us-east-1"),
    "files": lambda service: FILES.FilesAccess(None, Settings()).client(service, "us-east-1"),
}
READ = {"tool": "list_buckets", "setup": "list_buckets", "image": "list_buckets",
        "files": "list_objects_v2"}
# One write that is not safe twice from every place that makes clients.
WRITE = {
    "tool": ("s3", "create_bucket", {"Bucket": "made-up"}),
    "setup": ("kms", "create_key", {}),
    "image": ("iam", "create_access_key", {"UserName": "made-up"}),
    "files": ("s3", "put_object", {"Bucket": "made-up", "Key": "a.txt", "Body": b"x"}),
}


# ------------------------------------------------------------ which calls may be repeated

def every_call():
    return sorted({(service, op) for allowed in LISTS.values() for service, ops in allowed.items() for op in ops})


def test_every_call_the_tool_may_make_is_sorted_on_purpose():
    ops = {op for _, op in every_call()}
    assert {op for op in ops if not R.repeatable(op)} == ONCE & ops
    assert ONCE <= ops, ONCE - ops                      # nothing stale in the list above


def test_aws_tokens_make_a_repeat_safe():
    session = BotocoreSession()
    found = {op for service, op in every_call() if op in ONCE
             and session.get_service_model(service).operation_model(op).idempotent_members}
    assert found == TOKEN


def test_a_call_nobody_sorted_is_taken_as_not_safe():
    assert not R.repeatable("StartSomethingNew") and not R.repeatable("DeleteSomethingNew")


# ------------------------------------------------------------ reads: tried again, with a wait and an end

@pytest.mark.parametrize("kind", ANSWERS)
@pytest.mark.parametrize("who", CLIENTS)
def test_a_read_is_tried_three_times_then_stops(wire, who, kind):
    wire.answer = ANSWERS[kind][0]
    args = {"Bucket": "made-up"} if who == "files" else {}
    client = CLIENTS[who]("s3")
    with pytest.raises(Exception) as e:
        getattr(client, READ[who])(**args)
    assert len(wire.sent) == 3 and len(wire.waits) == 2
    assert TR.words(e.value)                           # and why, in plain words


def test_a_read_that_works_the_second_time_is_just_an_answer(wire):
    answers = [says(503, "SlowDown")("s3"), AWSResponse(URL, 200, {}, Raw(
        b"<ListAllMyBucketsResult><Buckets/></ListAllMyBucketsResult>"))]
    wire.answer = lambda _service: answers.pop(0)
    assert CLIENTS["tool"]("s3").list_buckets()["Buckets"] == []
    assert wire.sent == ["ListBuckets"] * 2


def test_the_wait_grows_and_has_a_cap(monkeypatch):
    """botocore's own rule, pinned: a throttled call waits up to 1 s, 2 s, 4 s ... and never more than 20 s."""
    from botocore.retries.standard import ExponentialBackoff, RetryContext

    class Throttled:
        def is_throttling_error_from_context(self, _context):
            return True
    try:
        backoff = ExponentialBackoff(random=lambda: 1, throttling_detector=Throttled())
    except TypeError:                                  # older botocore: one scale for every error
        backoff = ExponentialBackoff(random=lambda: 1)
    waits = [backoff.delay_amount(RetryContext(attempt_number=n)) for n in range(1, 9)]
    assert waits == [1, 2, 4, 8, 16, 20, 20, 20]


# ------------------------------------------------------------ writes: never repeated blindly

@pytest.mark.parametrize("kind", ANSWERS)
@pytest.mark.parametrize("who", CLIENTS)
def test_a_write_not_safe_twice_is_repeated_only_when_aws_did_not_make_it(wire, who, kind):
    service, method, params = WRITE[who]
    wire.answer, may_be_made = ANSWERS[kind]
    client = CLIENTS[who](service)
    with pytest.raises((ClientError, ConnectTimeoutError, ReadTimeoutError, ConnectionClosedError)) as e:
        getattr(client, method)(**params)
    assert len(wire.sent) == (1 if may_be_made else 3)
    from tidewater_toolkit.apply import error_code
    assert R.unclear(error_code(e.value)) is may_be_made      # what the messages go by


@pytest.mark.parametrize("kind", ["no-answer", "inside-aws"])
def test_a_whole_setting_put_again_is_safe(wire, kind):
    wire.answer = ANSWERS[kind][0]
    with pytest.raises((ClientError, ReadTimeoutError)):
        CLIENTS["tool"]("s3").put_bucket_versioning(Bucket="made-up", VersioningConfiguration={"Status": "Enabled"})
    assert len(wire.sent) == 3


def test_a_call_with_a_token_is_repeated_with_the_same_token(wire):
    wire.answer = ANSWERS["no-answer"][0]
    with pytest.raises(ReadTimeoutError):
        CLIENTS["tool"]("guardduty").create_malware_protection_plan(
            Role="arn:aws:iam::111122223333:role/made-up", ProtectedResource={"S3Bucket": {"BucketName": "made-up"}})
    tokens = {json.loads(b)["clientToken"] for b in wire.bodies}
    assert len(wire.sent) == 3 and len(tokens) == 1 and tokens != {""}


def test_aws_own_answer_comes_through_whole(wire):
    wire.answer = ANSWERS["inside-aws"][0]
    with pytest.raises(ClientError) as e:
        CLIENTS["tool"]("s3").delete_bucket(Bucket="made-up")
    assert e.value.response["Error"]["Code"] == "InternalError" and e.value.operation_name == "DeleteBucket"
    assert e.value.response["ResponseMetadata"]["HTTPStatusCode"] == 500


# ------------------------------------------------------------ what the person is told

@pytest.mark.parametrize("code", sorted((R.THROTTLED | R.UNCLEAR | R.NOT_SENT) - {"LimitExceededException"}))
def test_every_wait_or_timeout_code_has_plain_words(code):
    """LimitExceededException is left out: it is also how a full quota is said, which waiting does not fix."""
    said = TR.trouble_words(code)
    assert said and code not in said and "again" in said, code


@pytest.mark.parametrize("code", ["ReadTimeoutError", "InternalError"])
@pytest.mark.parametrize("case", CASES)
def test_an_unclear_write_never_says_nothing_was_changed(made, case, code):  # noqa: F811
    """Every apply of more than one call, its last call given no clear answer."""
    setup, body, ops = CASES[case]
    sm, aws, tool = made()
    if setup:
        setup(tool)
        for p in notes(sm):
            p.unlink()
    doc = plan(tool, body)
    aws.seen.clear()
    aws.fail = (len(ops), code)
    result = apply(tool, doc)["result"]
    assert result["status"] == "failed" and MAYBE in result["message"], result["message"]
    for wrong in ("Nothing was changed", "Nothing else was changed", "No further changes", "turned this down",
                  "Nothing more was sent", "did not start"):
        assert wrong not in result["message"]
    [path] = notes(sm)
    note = json.loads(path.read_text())
    assert [c["made"] for c in note["calls"]] == ["yes"] * (len(ops) - 1) + ["unknown"]
    assert tool.page("overview", {}, PERSON)


def unclear_after(aws, method):
    """AWS makes the next call of this name, and its answer is lost."""
    real = aws.client

    def client(service, region):
        inner = real(service, region)

        class Lost:
            def __getattr__(self, name):
                fn = getattr(inner, name)
                if name != method:
                    return fn

                def call(*a, **k):
                    fn(*a, **k)
                    raise ReadTimeoutError(endpoint_url=URL)
                return call
        return Lost()
    aws.client = client
    return lambda: setattr(aws, "client", real)


def test_a_new_bucket_made_without_an_answer_is_finished_by_the_same_plan(made):  # noqa: F811
    """CreateBucket was made, its answer lost: applying the plan again must not stop at "already exists"."""
    sm, aws, tool = made()
    doc = plan(tool, {"action": "create", "fields": NEW})
    back = unclear_after(aws, "create_bucket")
    first = apply(tool, doc)
    back()
    assert first["status"] == "failed" and MAYBE in first["result"]["message"]
    assert "with resume" in first["result"]["message"] and "Calls before it" not in first["result"]["message"]
    [path] = notes(sm)
    note = json.loads(path.read_text())
    assert note["calls"][0]["made"] == "unknown" and f"tw-s3 delete {doc['bucket']}" in note["undo"][0]
    assert apply(tool, doc)["status"] == "done"
    assert aws.writes().count("create_bucket") == 1


def test_a_new_bucket_not_made_after_no_answer_is_made_by_the_same_plan(made):  # noqa: F811
    _sm, aws, tool = made()
    doc = plan(tool, {"action": "create", "fields": NEW})
    aws.fail = (1, "ReadTimeoutError")
    assert MAYBE in apply(tool, doc)["result"]["message"]
    aws.fail = None
    assert apply(tool, doc)["status"] == "done"


def test_a_new_bucket_made_without_an_answer_can_be_undone(made):  # noqa: F811
    sm, aws, tool = made()
    doc = plan(tool, {"action": "create", "fields": NEW})
    back = unclear_after(aws, "create_bucket")
    apply(tool, doc)
    back()
    code, text = run(["delete", doc["bucket"], "--confirm", doc["bucket"]], aws)
    assert code == 0 and doc["bucket"] not in sm.aws.world.buckets, text


def test_a_throttled_first_call_still_says_nothing_to_undo(made):  # noqa: F811
    sm, aws, tool = made()
    doc = plan(tool, {"action": "create", "fields": NEW})
    aws.fail = (1, "SlowDown")
    message = apply(tool, doc)["result"]["message"]
    assert "AWS was busy and turned this down. Try again in a minute." in message and MAYBE not in message
    [path] = notes(sm)
    assert json.loads(path.read_text())["undo"] == ["Nothing was changed, so there is nothing to undo."]


def test_a_delete_without_an_answer_does_not_say_nothing_was_changed(made):  # noqa: F811
    """Was "DeleteBucket failed (ReadTimeoutError). ... Nothing was changed", with the bucket gone."""
    sm, aws, tool = made()
    doc = plan(tool, {"action": "create", "fields": NEW})
    assert apply(tool, doc)["status"] == "done"
    back = unclear_after(aws, "delete_bucket")
    code, text = run(["delete", doc["bucket"], "--confirm", doc["bucket"]], aws)
    back()
    assert doc["bucket"] not in sm.aws.world.buckets
    assert code != 0 and MAYBE in text and "Nothing was changed" not in text


def test_the_copy_job_without_an_answer_says_to_look_first(made):  # noqa: F811
    _sm, aws, tool = made()
    doc = plan(tool, CASES["replicate"][1])
    back = unclear_after(aws, "create_job")
    message = apply(tool, doc)["result"]["message"]
    back()
    assert "one-time copy may or may not have started" in message and "S3 Batch Operations" in message
    assert "to retry" not in message


# ------------------------------------------------------------ files, setup and the image

class Lost:
    """A files client whose named call gets no answer."""

    def __init__(self, inner, method, error=None):
        self.inner, self.method, self.error, self.asked = inner, method, error, []

    def __getattr__(self, name):
        fn = getattr(self.inner, name)

        def call(*a, **k):
            self.asked.append(name)
            if name == self.method:
                raise self.error or ReadTimeoutError(endpoint_url=URL)
            return fn(*a, **k)
        return call


@pytest.mark.parametrize("argv, method, what", [
    (["put", CHEN, "FILE", "a.txt"], "put_object", "The upload of a.txt"),
    (["rm", CHEN, "README.txt", "--confirm", "README.txt"], "delete_object", "The delete of README.txt"),
    (["restore", CHEN, "notes/plan.md", "v5a"], "copy_object", "The restore of notes/plan.md")])
def test_a_file_change_without_an_answer_says_so(made, tmp_path, argv, method, what):  # noqa: F811
    from datetime import datetime, timezone
    source = tmp_path / "a.txt"
    source.write_text("made up")
    argv = [str(source) if a == "FILE" else a for a in argv]
    made()
    files = FILES.SampleFilesAccess(ACCOUNT, [CHEN], datetime(2026, 12, 15, tzinfo=timezone.utc), {})
    real = files.client
    lost = []

    def client(service, region):
        lost.append(Lost(real(service, region), method))
        return lost[-1]
    files.client = client
    out = io.StringIO()
    code = cli.main(argv, files=files, out=out, err=out, inp=io.StringIO(""))
    text = out.getvalue()
    assert code == cli.EXIT_FAILED and what in text and MAYBE in text and f"tw-s3 versions {CHEN}" in text, text
    assert "Nothing was changed" not in text and "Traceback" not in text
    assert sum(c.asked.count(method) for c in lost) == 1


def test_an_upload_in_parts_without_a_last_answer_says_so(tmp_path):
    source = tmp_path / "big.bin"
    source.write_bytes(b"x" * 100)

    class Parts:
        def create_multipart_upload(self, **_):
            return {"UploadId": "u"}

        def upload_part(self, **_):
            return {"ETag": "e"}

        def complete_multipart_upload(self, **_):
            return {}

        def abort_multipart_upload(self, **_):
            return {}
    client = Lost(Parts(), "complete_multipart_upload")
    with pytest.raises(FILES.FilesUnclear, match="The upload of big.bin may or may not have been made"):
        FILES.put_file(client, "made-up", ACCOUNT, str(source), threshold=10)
    assert client.asked.count("complete_multipart_upload") == 1


def test_a_refused_upload_is_still_a_refusal(tmp_path):
    source = tmp_path / "a.txt"
    source.write_text("x")
    client = Lost(type("C", (), {"put_object": lambda self, **_: {}})(), "put_object", SampleError("SlowDown"))
    with pytest.raises(SampleError):
        FILES.put_file(client, "made-up", ACCOUNT, str(source))


def lost_setup(operation, service, error):
    calls = [SetupCall(operation, {}, "made up", service, "us-east-1")]

    class Client:
        def __getattr__(self, _name):
            def call(**_):
                raise error
            return call
    return apply_setup(SetupPlan(ACCOUNT, calls), lambda *_: Client(), ACCOUNT)


def test_setup_without_an_answer_for_its_key_says_to_look_before_running_again():
    """Setup finds its key by its alias, made after the key: run again, it would make (and pay for) another."""
    timeout = ReadTimeoutError(endpoint_url=URL)
    message = lost_setup("CreateKey", "kms", timeout).message
    assert MAYBE in message and "no alias" in message and "picks up" not in message
    message = lost_setup("CreateRole", "iam", timeout).message
    assert MAYBE in message and "Run setup again: it goes on from what is there." in message
    assert MAYBE not in lost_setup("CreateKey", "kms", SampleError("ThrottlingException")).message


def test_the_images_access_key_without_an_answer_says_to_look(tmp_path, monkeypatch):
    call = SetupCall("CreateAccessKey", {"UserName": "made-up"}, "make one access key", "iam")
    fixed = SetupPlan(ACCOUNT, [call], settings_lines={"role_arn": f"arn:aws:iam::{ACCOUNT}:role/tidewater-buckets"})

    monkeypatch.setattr(image, "plan_install", lambda *_: fixed)
    monkeypatch.setattr(image.os, "environ", dict(image.os.environ))     # the image's setup sets its container's own

    class Access:
        def account_id(self):
            return ACCOUNT

        def client(self, *_):
            return Lost(type("C", (), {"create_access_key": lambda self, **_: {}})(), "create_access_key")
    with pytest.raises(image.SetupFailed, match="may or may not have been made. Look at the runner's access keys"):
        image.setup_apply({"cloud": {"region": "us-east-1"}, "plan": image.plan_doc(fixed, "us-east-1")}, tmp_path,
                          Access())
    assert not (tmp_path / "aws" / "credentials").exists()
