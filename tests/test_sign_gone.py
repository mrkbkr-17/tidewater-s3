"""When Tidewater's own way into AWS is gone (the stack or the role deleted), the answer says so with the next step, and
the status Home reads is not "ok" with nothing to do (fault F4 of the first-hour walk).

Offline: a computer that Connect AWS connected (made-up ids, the real openssl on files in a temporary folder), its
sign-in command answered by a stand-in, and every request to AWS answered before it is sent."""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

import boto3
import pytest
from botocore.awsrequest import AWSResponse
from botocore.credentials import ProcessProvider
from botocore.exceptions import CredentialRetrievalError
from test_connect_leave import ACCOUNT, REGION, saved
from test_signin_refresh import EMPTY_LIST, Raw
from tidewater_s3 import gone as GONE
from tidewater_s3 import identity as ID
from tidewater_s3 import settings as S
from tidewater_s3.aws import AwsAccess
from tidewater_s3.connect import leave as LEAVE
from tidewater_s3.settings import load_settings
from tidewater_s3.state import State
from tidewater_s3.trouble import NO_PERMISSION, code_words, why
from tidewater_s3.web import LOST_TITLE, REQUEST_TYPE, BucketsTool, S3Service, openapi_doc
from tidewater_toolkit.serve import Person

pytestmark = pytest.mark.skipif(not ID.shutil.which("openssl"), reason="needs the openssl command")

ME = Person("owner", "Owner", ("admin",))
REFUSED = "tw-s3 machine identity: IAM Roles Anywhere refused the sign-in: Untrusted certificate. Insufficient certificate"
KIT_WORDS = ("aws sso login", "--profile")


class Aws:
    """AWS as this computer meets it. stack: the stack is there. says: what the sign-in command prints when it is not.
    old: keys of a role that was deleted. deny: codes for operations refused on their merits."""

    def __init__(self) -> None:
        self.stack, self.says, self.signed_in, self.asked = True, REFUSED, 0, []
        self.old: set[str] = set()
        self.deny: dict[str, str] = {}

    def command(self, _provider, _line):
        if not self.stack:
            raise CredentialRetrievalError(provider="custom-process", error_msg=self.says)
        self.signed_in += 1
        end = (datetime.now(timezone.utc) + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {"access_key": f"KEY{self.signed_in}", "secret_key": "made-up", "token": "made-up", "expiry_time": end,
                "account_id": None}

    def answer(self, request, event_name, **_):
        key = re.search(r"Credential=([^/]+)/", request.headers["Authorization"].decode()).group(1)
        operation = event_name.rsplit(".", 1)[-1]
        self.asked.append(operation)
        code = "InvalidClientTokenId" if key in self.old else self.deny.get(operation)
        if code:
            wrap = "<Error><Code>{0}</Code><Message>x</Message></Error>"
            if operation == "GetCallerIdentity":
                wrap = f"<ErrorResponse>{wrap}<RequestId>1</RequestId></ErrorResponse>"
            return AWSResponse(request.url, 403, {}, Raw(wrap.format(code).encode()))
        if operation == "GetCallerIdentity":
            arn = f"arn:aws:sts::{ACCOUNT}:assumed-role/tidewater-buckets/x"
            return AWSResponse(request.url, 200, {}, Raw((
                '<GetCallerIdentityResponse xmlns="https://sts.amazonaws.com/doc/2011-06-15/"><GetCallerIdentityResult>'
                f"<Arn>{arn}</Arn><UserId>X</UserId><Account>{ACCOUNT}</Account></GetCallerIdentityResult>"
                "<ResponseMetadata><RequestId>1</RequestId></ResponseMetadata></GetCallerIdentityResponse>").encode()))
        return AWSResponse(request.url, 200, {}, Raw(EMPTY_LIST))


@pytest.fixture
def aws(monkeypatch):
    fake = Aws()
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_PROFILE", "AWS_DEFAULT_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    monkeypatch.setattr(ProcessProvider, "_retrieve_credentials_using", lambda self, line: fake.command(self, line))
    real = boto3.Session

    def hooked(*args, **kwargs):
        session = real(*args, **kwargs)
        session.events.register("before-send", fake.answer)
        return session
    monkeypatch.setattr(boto3, "Session", hooked)
    return fake


@pytest.fixture
def pc(tmp_path, monkeypatch, aws):
    """The service of a connected computer, after a check that found all well."""
    _, _, path, config = saved(tmp_path)
    monkeypatch.setenv("AWS_CONFIG_FILE", str(config))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "none"))
    monkeypatch.setattr(S, "SERVICE_STATE", tmp_path / "state")
    settings = load_settings(path)
    tool = BucketsTool(settings, AwsAccess(None, settings.role_arn), State(settings.state_dir))
    tool.state.save_check({"managed": 0, "buckets": [], "errors": [], "counts": {}})
    return tool


def an_hour_passes(tool) -> None:
    tool.aws.session().get_credentials()._expiry_time = datetime.now(timezone.utc) + timedelta(minutes=5)


def ask(tool, method, path, body=None):
    service = S3Service(tool, open=True, tool_id=tool.s.plugin_id, openapi_doc=openapi_doc())
    return service.handle(method, path, {}, json.dumps(body).encode() if body is not None else b"")


def new_bucket(tool):
    return ask(tool, "POST", "/v1/plan", {"type": REQUEST_TYPE, "action": "create", "fields": {
        "owner": "finance", "purpose": "invoices", "environment": "dev", "sensitivity": "internal", "retention": "never",
        "region": REGION, "scope": "personal", "project": "invoices"}})


def says_gone(tool, words=GONE.GONE) -> dict:
    status = tool.status()
    assert status["tone"] == "broken" and status["line"] == words
    needs = tool.needs(ME, ME.id)
    assert needs[0]["title"] == LOST_TITLE and needs[0]["why"] == words
    asks = tool._asks(ME)
    assert asks["count"] == 1 and asks["line"] == f"{LOST_TITLE}." and asks["tone"] == "attention"
    page = ask(tool, "GET", "/v1/pages/overview")[1]
    assert page["hero"]["tone"] == "broken" and page["hero"]["line"] == words
    assert page["head"]["check"]["text"] == "Not connected to AWS" and page["head"]["needs"] == 1
    return needs[0]


def says_well(tool) -> None:
    assert tool.aws.connection_lost() is None and tool.status()["tone"] == "ok"
    assert tool.needs(ME, ME.id) == [] and tool._asks(ME)["line"] == "Nothing needs you."


def test_the_stack_is_deleted_and_new_bucket_and_home_say_so(pc, aws):
    says_well(pc)
    aws.stack = False
    status, doc = new_bucket(pc)
    assert status == 503 and doc["message"] == GONE.GONE
    assert all(w in doc["message"] for w in ("Settings, AWS connection", "S3 settings", "Connect it again"))
    assert "Settings, Connect AWS" not in doc["message"] and not any(w in json.dumps(doc) for w in KIT_WORDS)
    says_gone(pc)


def test_keys_in_use_when_the_role_is_deleted(pc, aws):
    pc.aws.s3(REGION).list_buckets()
    aws.old.add("KEY1")
    aws.stack = False
    with pytest.raises(GONE.ConnectionGone) as e:
        pc.aws.s3(REGION).list_buckets()
    assert why(e.value) == GONE.GONE
    says_gone(pc)


def test_it_clears_at_the_next_call_that_works(pc, aws):
    aws.stack = False
    new_bucket(pc)
    says_gone(pc)
    aws.stack = True
    pc.aws.s3(REGION).list_buckets()
    says_well(pc)


def test_the_pages_ask_aws_nothing_for_it(pc, aws):
    aws.stack = False
    new_bucket(pc)
    asked, tries = list(aws.asked), aws.signed_in
    pc.status(), pc.needs(ME, ME.id), pc._asks(ME), pc.agents()
    assert aws.asked == asked and aws.signed_in == tries


def test_keys_that_still_work_keep_the_status_as_it_was(pc, aws):
    """The stack is gone but the keys got before still work: AWS answers, so nothing is broken yet."""
    pc.aws.s3(REGION).list_buckets()
    aws.stack = False
    pc.aws.session().get_credentials()._expiry_time = datetime.now(timezone.utc) + timedelta(minutes=12)
    pc.aws.s3(REGION).list_buckets()
    says_well(pc)


def no_network(*_):
    raise OSError("made up")


@pytest.mark.parametrize("post, words", [
    (no_network, "Could not reach AWS"),
    (lambda *_: (403, b"{}", "Wed, 01 Jan 2020 00:00:00 GMT"), "clock is wrong"),
    (lambda *_: (429, b"{}"), "AWS was busy"), (lambda *_: (503, b"{}"), "AWS was busy")],
    ids=["no network", "clock", "too many", "AWS down"])
def test_trouble_that_passes_is_not_a_lost_connection(pc, aws, post, words):
    """In the words the sign-in command itself prints for it."""
    arns = ID.config_arns(ID.folder_of(pc.s))
    with pytest.raises(ID.IdentityError) as said:
        ID.credentials(ID.folder_of(pc.s), REGION, arns["trust_anchor_arn"], arns["profile_arn"], arns["role_arn"], post=post)
    aws.stack, aws.says = False, f"tw-s3 machine identity: {said.value}"
    status, doc = new_bucket(pc)
    assert status == 503 and words in doc["message"] and not any(w in doc["message"] for w in KIT_WORDS)
    says_well(pc)


def test_a_missing_permission_is_not_a_lost_connection(pc, aws):
    aws.deny["ListBuckets"] = "AccessDenied"
    with pytest.raises(Exception) as e:
        pc.aws.s3(REGION).list_buckets()
    assert why(e.value) == NO_PERMISSION
    says_well(pc)


def test_a_region_that_is_off_is_not_a_lost_connection(pc, aws):
    aws.deny["ListBuckets"] = "InvalidAccessKeyId"
    with pytest.raises(Exception) as e:
        pc.aws.s3("ap-east-1").list_buckets()
    assert "looks turned off for this account" in why(e.value)
    says_well(pc)


def test_check_again_asks_aws_once(pc, aws):
    aws.stack = False
    new_bucket(pc)
    item = says_gone(pc)
    path = f"/v1/needs/{item['id']}/answer"
    status, doc = ask(pc, "POST", path, {"choice": "again"})
    assert status == 409 and doc["message"] == GONE.GONE
    aws.stack, before = True, len(aws.asked)
    status, doc = ask(pc, "POST", path, {"choice": "again"})
    assert status == 200 and doc["status"] == "done"
    assert set(aws.asked[before:]) == {"GetCallerIdentity"}
    says_well(pc)


def test_not_now_hides_the_item_but_not_the_status(pc, aws):
    aws.stack = False
    new_bucket(pc)
    item = says_gone(pc)
    assert pc.answer(item["id"], {"choice": "later"}, ME)["status"] == "snoozed"
    assert pc.needs(ME, ME.id) == [] and pc.status()["tone"] == "broken"


def test_a_computer_that_tw_s3_setup_connected_has_its_own_step(pc, aws, monkeypatch):
    monkeypatch.setattr(LEAVE, "_saved", lambda folder, *a: (None, True))
    aws.stack = False
    assert new_bucket(pc)[1]["message"] == GONE.MACHINE_GONE
    says_gone(pc, GONE.MACHINE_GONE)


def test_a_profile_keeps_its_own_words_and_the_status_has_them_too(pc, aws, tmp_path, monkeypatch):
    """Someone's own SSO profile: there the sign-in did run out, and aws sso login is the step."""
    (tmp_path / "sso").write_text("[profile me]\nregion = us-east-1\ncredential_process = someone-elses-tool\n")
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "sso"))
    pc.aws = AwsAccess("me", pc.s.role_arn)
    aws.stack = False
    status, doc = new_bucket(pc)
    assert status == 503 and "aws sso login" in doc["message"]
    assert pc.status()["tone"] == "broken" and "aws sso login" in pc.status()["line"]
    assert pc.needs(ME, ME.id)[0]["title"] == LOST_TITLE


def test_the_kept_codes_have_the_same_words():
    assert {code: code_words(code) for code in GONE.CODES} == GONE.CODES
