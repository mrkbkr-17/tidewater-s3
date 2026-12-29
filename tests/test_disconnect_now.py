"""Settings, AWS connection, Disconnect for S3, as the running service does it (connect/routes.py: where and disconnect; door.py): the
AWS access held in memory ends at once, a plan and an apply after it are refused, what is under way stops at its next
call, and connecting again works.

Offline: the packaged computer of tests/test_setup_steps.py with the service's real AWS access (boto3 and botocore, the
role's keys in memory for an hour), every request answered by a hook before it is sent. Nothing here was run in AWS."""
from __future__ import annotations

import dataclasses
import json
import re
from datetime import datetime, timedelta, timezone

import boto3
import pytest
from botocore.awsrequest import AWSResponse
from test_connect import ACCOUNT, REGION, VALUE_TEXT
from test_connect_routes import AT, call, good, pc  # noqa: F401 (pc is the fixture)
from test_signin_refresh import EMPTY_LIST, Raw
from tidewater_toolkit.serve import Person

from tidewater_s3 import connect as C
from tidewater_s3 import door as DOOR
from tidewater_s3 import identity as ID
from tidewater_s3 import nightly as NIGHTLY
from tidewater_s3 import setup_steps as STEPS
from tidewater_s3.aws import AwsAccess
from tidewater_s3.connect import leave as LEAVE
from tidewater_s3.connect import routes as ROUTES
from tidewater_s3.files import FilesAccess
from tidewater_s3.settings import Settings

pytestmark = pytest.mark.skipif(not ID.shutil.which("openssl"), reason="needs the openssl command")
BUCKET = {"owner": "chen-li", "environment": "dev", "sensitivity": "internal", "purpose": "photos", "retention": "never",
          "region": REGION}
ALL = {"type": "s3_bucket", "action": "create", "refusal": "plain"}


class Wire:
    """AWS at the end of the wire: notes every request that would leave this computer, and answers it."""

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.at: dict[str, object] = {}         # operation -> what to do as AWS gets it
        self.fail_first: dict[str, int] = {}    # operation -> how many times AWS is too busy
        self.refuse = ""                        # a code AWS answers every request with (the role deleted in AWS)

    def answer(self, request, event_name, **_):
        operation = event_name.rsplit(".", 1)[-1]
        self.sent.append(operation)
        if operation in self.at:
            self.at[operation]()
        if self.refuse:
            return AWSResponse(request.url, 403, {}, Raw(f"<Error><Code>{self.refuse}</Code><Message>x</Message></Error>".encode()))
        if self.fail_first.get(operation, 0) > 0:
            self.fail_first[operation] -= 1
            return AWSResponse(request.url, 503, {}, Raw(b"<Error><Code>SlowDown</Code><Message>busy</Message></Error>"))
        end = (datetime.now(timezone.utc) + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        arn = f"arn:aws:sts::{ACCOUNT}:assumed-role/tidewater-buckets/tidewater-buckets"
        if operation == "AssumeRole":
            body = (f'<AssumeRoleResponse xmlns="https://sts.amazonaws.com/doc/2011-06-15/"><AssumeRoleResult><Credentials>'
                    "<AccessKeyId>ROLEKEY</AccessKeyId><SecretAccessKey>made-up</SecretAccessKey><SessionToken>made-up"
                    f"</SessionToken><Expiration>{end}</Expiration></Credentials></AssumeRoleResult></AssumeRoleResponse>")
        elif operation == "GetCallerIdentity":
            body = (f'<GetCallerIdentityResponse xmlns="https://sts.amazonaws.com/doc/2011-06-15/"><GetCallerIdentityResult>'
                    f"<Arn>{arn}</Arn><Account>{ACCOUNT}</Account></GetCallerIdentityResult></GetCallerIdentityResponse>")
        elif operation == "ListBuckets":
            body = EMPTY_LIST.decode()
        elif operation == "HeadBucket":
            return AWSResponse(request.url, 404, {}, Raw(b""))
        elif request.method == "GET":
            return AWSResponse(request.url, 404, {}, Raw(b"<Error><Code>NoSuchBucket</Code><Message>none</Message></Error>"))
        else:
            body = ""
        return AWSResponse(request.url, 200, {}, Raw(body.encode()))


@pytest.fixture
def wire(tmp_path, monkeypatch) -> Wire:
    found, real = Wire(), boto3.Session

    def hooked(*args, **kwargs):
        session = real(*args, **kwargs)
        session.events.register("before-send", found.answer)
        return session
    monkeypatch.setattr(boto3, "Session", hooked)
    monkeypatch.setattr("time.sleep", lambda _: None)
    return found


@pytest.fixture
def on(pc, wire, tmp_path, monkeypatch):  # noqa: F811
    """A connected computer whose service signs in for real, as far as the wire."""
    credentials = tmp_path / "own-sign-in"
    credentials.write_text("[default]\naws_access_key_id = OWNKEY\naws_secret_access_key = made-up\n", encoding="utf-8")
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(credentials))
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "none"))
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    pc.steps.service_access = STEPS._service_access
    connect(pc)
    return pc


def connect(pc) -> None:  # noqa: F811
    good(pc, "certificate")
    good(pc, "save", {"value": VALUE_TEXT})


def plan(pc):  # noqa: F811
    return pc.ask("POST", "/v1/plan", {**ALL, "fields": BUCKET})


def apply(pc, made):  # noqa: F811
    return pc.ask("POST", "/v1/apply", {"plan": made["plan"]})


# ------------------------------------------------------------ the two routes

def test_where_says_what_is_connected_where_the_stack_is_and_what_stays(on):
    doc = good(on, "where")
    assert {k: doc[k] for k in ("connected", "account", "region", "stack", "role")} == {
        "connected": True, "account": ACCOUNT, "region": REGION, "stack": "tidewater", "role": "tidewater-buckets"}
    assert doc["link"] == C.stack_link(REGION, "tidewater")
    assert [i["title"] for i in doc["stays"]["items"]] == [
        "Access you gave", "Request numbers", "Notifications", "Archive tiers", "Access points",
        "Copies, backups and reports", "Locks"]        # no Malware scanning: this install cannot turn it on
    assert "Turn off what you don’t want first" in doc["stays"]["text"]
    assert "about $4.80 a month for each bucket" in json.dumps(doc["stays"])


def test_where_before_any_connection_and_with_another_sign_in(pc):  # noqa: F811
    assert good(pc, "where") == {"state": "off", "connected": False, "stack": "tidewater-s3", "another_way": ""}
    good(pc, "certificate")
    connection = C.parse(VALUE_TEXT)
    folder = ID.folder_of(pc.tool.s)
    # A sign-in tw-s3 setup made: this computer has an id of its own, so there is no stack to delete.
    assert ID.machine_id(folder) != connection.computer_id
    ID.write_aws_config(folder, REGION, connection.trust_anchor_arn, connection.profile_arn, connection.role_arn)
    assert good(pc, "where") == {"state": "off", "connected": False, "stack": "tidewater-s3", "another_way": LEAVE.ANOTHER_WAY_STATE}
    status, doc = call(pc, "disconnect")
    assert (status, doc["error"]) == (409, LEAVE.ANOTHER_WAY) and not DOOR.is_shut()
    assert ID.config_arns(folder) is not None


def test_disconnect_answers_with_what_it_was_and_takes_the_files_away(on):
    was = {"account": ACCOUNT, "region": REGION, "stack": "tidewater", "link": C.stack_link(REGION, "tidewater")}
    before = good(on, "where")["stays"]
    doc = good(on, "disconnect")
    assert (doc["connected"], doc["was"]) == (False, was)
    assert doc["stays"] == before and "canning" not in json.dumps(before)   # the same list, with the sign-in gone
    assert not on.settings().role_arn and not (on.data / "aws" / "config").exists()
    assert ID.config_arns(ID.folder_of(on.settings())) is None
    # The nightly check has nothing to run with, once the keys that stand in for the saved sign-in (on) are gone too.
    (on.folder.parent / "own-sign-in").unlink()
    assert not on.steps.ready()
    assert good(on, "where") == {"state": "left", "connected": False, "stack": "tidewater", "another_way": ""}
    again = good(on, "disconnect")
    assert again["was"] is None and again["connected"] is False and again["stays"] == before


def test_scanning_is_listed_where_scan_buckets_names_buckets(on):
    on.tool.s = dataclasses.replace(on.tool.s, scan_buckets=("crm-dev-use1-ab12",))
    for name in ("where", "disconnect"):        # the console looks for this title
        assert "Malware scanning" in [i["title"] for i in good(on, name)["stays"]["items"]]


def test_nothing_connected_disconnects_nothing_and_shuts_nothing(pc):  # noqa: F811
    doc = good(pc, "disconnect")
    assert doc["was"] is None and not DOOR.is_shut()


def test_only_those_who_may_run_setup_may_disconnect(on):
    for name in ROUTES.LEAVING:
        assert call(on, name, person=None)[0] == 401
        assert call(on, name, person=Person("x", "X", ("editor",)))[0] == 403
        assert on.ask("GET", AT + name)[0] == 405
    assert good(on, "where")["connected"] is True and not DOOR.is_shut()


# ------------------------------------------------------------ the running service

def test_a_plan_and_an_apply_after_the_disconnect_are_refused(on, wire):
    status, made = plan(on)
    assert status == 200, made
    assert "AssumeRole" in wire.sent                # the role's keys are in memory now, good for an hour
    held, client = on.tool.aws, on.tool.aws.s3(REGION)
    good(on, "disconnect")
    wire.sent.clear()
    for status, doc in (plan(on), apply(on, made)):
        assert (status, doc["message"]) == (409, DOOR.WORDS)
    # The keys themselves: the old access, a client someone still has, a new one, and the person-files access.
    for ask in (client.list_buckets, held.s3("us-east-2").list_buckets, lambda: on.tool.aws.s3(REGION).list_buckets(),
                lambda: AwsAccess(None, "arn:aws:iam::111122223333:role/other").s3(REGION).list_buckets(),
                lambda: FilesAccess(None, Settings()).client("sts", REGION).get_caller_identity()):
        with pytest.raises(Exception) as e:
            ask()
        assert DOOR.WORDS in str(e.value)
    assert wire.sent == [] and on.tool.aws is not held


def test_an_apply_under_way_stops_at_its_next_call_and_says_so(on, wire):
    made = plan(on)[1]
    wire.sent.clear()
    answers = []
    # The button is pressed while AWS is making the bucket: that call is AWS's already, and is not called back.
    wire.at["CreateBucket"] = lambda: answers.append(good(on, "disconnect"))
    status, doc = apply(on, made)
    assert status == 200 and doc["status"] == "failed" and answers[0]["was"]
    assert DOOR.WORDS in doc["result"]["message"] and "Calls before it were made" in doc["result"]["message"]
    assert wire.sent[-1] == "CreateBucket" and doc["result"]["undo_file"]


def test_a_call_that_waits_to_be_tried_again_is_not_sent_again(on, wire):
    client = on.tool.aws.s3(REGION)
    wire.fail_first["ListBuckets"] = 1
    wire.sent.clear()
    client.list_buckets()
    assert wire.sent.count("ListBuckets") == 2      # AWS was busy: tried again
    wire.fail_first["ListBuckets"], wire.at["ListBuckets"] = 1, DOOR.shut
    wire.sent.clear()
    with pytest.raises(DOOR.Disconnected):
        client.list_buckets()
    assert wire.sent == ["ListBuckets"]


def test_with_the_role_refused_by_aws_disconnect_asks_aws_nothing_and_setup_is_offered_again(on, wire, tmp_path, monkeypatch):
    """Another way back when "Tidewater's connection to AWS is gone" (sign-gone), beside "Connect it again": a saved connection whose role AWS no longer accepts disconnects without one call to AWS, and then setup
    is not done, so Connect AWS is offered again."""
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "none"))
    wire.refuse = "InvalidClientTokenId"
    before = len(wire.sent)
    doc = good(on, "disconnect")
    assert doc["connected"] is False and doc["was"]
    assert wire.sent[before:] == []                             # nothing went to AWS
    assert not on.settings().role_arn and ID.config_arns(ID.folder_of(on.settings())) is None
    assert not on.steps.ready() and good(on, "where")["connected"] is False
    wire.refuse = ""
    connect(on)
    assert on.steps.ready() and good(on, "where")["connected"] is True


def test_connecting_again_works_and_the_old_access_stays_shut(on, wire):
    old = on.tool.aws.s3(REGION)
    good(on, "disconnect")
    assert plan(on)[0] == 409
    connect(on)
    assert good(on, "where")["connected"] is True and on.steps.ready()
    status, made = plan(on)
    assert status == 200, made
    with pytest.raises(DOOR.Disconnected):
        old.list_buckets()


def test_a_file_that_cannot_be_taken_away_still_ends_the_access(on, wire, monkeypatch):
    real = ID.remove
    monkeypatch.setattr(ID, "remove", lambda folder: (_ for _ in ()).throw(PermissionError("no")))
    status, doc = call(on, "disconnect")
    assert (status, doc["error"]) == (500, ROUTES.NOT_GONE)
    assert plan(on)[0] == 409 and good(on, "where")["connected"] is True     # the page goes on offering the button
    monkeypatch.setattr(ID, "remove", real)
    assert good(on, "disconnect")["was"] and good(on, "where")["connected"] is False


# A new stack in the same account: AWS gives its trust anchor and its profile new ids.
NEW_ANCHOR, NEW_PROFILE = "5c1e7d20-3b4a-4f8e-9d11-7a6b5c4d3e2f", "c92e15df-8b34-4a7f-9da1-3e6f2a74bac8"
NEW_VALUE = f"tidewater-connect:2:{ACCOUNT}:{REGION}:{NEW_ANCHOR}:{NEW_PROFILE}:tidewater"


def test_connect_it_again_while_connected_takes_the_new_stack(on, monkeypatch):
    """The card's "Connect it again": the stack was deleted in AWS and made anew, with nothing disconnected first."""
    old, new = C.parse(VALUE_TEXT), C.parse(NEW_VALUE)
    folder = ID.folder_of(on.tool.s)
    ca = ID.ca_pem(folder)
    assert good(on, "certificate")["certificate"] == ca         # the new stack is made for the same computer
    monkeypatch.setattr(ID, "_post", lambda url, headers, body: (403, b"{}", ""))
    assert [c["ok"] for c in good(on, "test", {"value": NEW_VALUE})["checks"]] == [False, False, False]
    # Not taken, so the connection there was is whole: it can still be used, and be disconnected.
    assert C.connected(on.tool.s) == old and ID.cert_info(folder / ID.MACHINE_CERT).subject_cn == old.computer_name
    good(on, "save", {"value": NEW_VALUE})
    assert C.connected(on.tool.s) == new and ID.ca_pem(folder) == ca and good(on, "where")["connected"] is True
    assert good(on, "disconnect")["was"]["stack"] == "tidewater" and good(on, "where")["connected"] is False


def test_another_accounts_stack_is_not_taken_over_a_connection(on):
    other = NEW_VALUE.replace(ACCOUNT, "444455556666")
    for name in ("test", "save"):
        status, doc = call(on, name, {"value": other})
        assert status == 422 and "Disconnect it in Settings first" in doc["error"]
    assert C.connected(on.tool.s) == C.parse(VALUE_TEXT)


def test_the_status_says_not_connected_and_names_the_setup_step_until_it_is(pc, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "none"))
    not_yet = {"contract": "v1", "tone": "idle", "numbers": [], "setup_step": "aws-connect",
               "line": f"{NIGHTLY.NOT_SET_UP['title']}. {NIGHTLY.NOT_SET_UP['line']}"}
    status = lambda: pc.ask("GET", "/v1/status")[1]         # noqa: E731
    assert status() == not_yet
    connect(pc)
    assert "setup_step" not in status()
    good(pc, "disconnect")
    assert status() == not_yet and pc.ask("GET", "/v1/pages/overview")[0] == 200


def test_no_sentence_on_the_page_holds_a_code_or_a_number_of_the_account():
    text = json.dumps(ROUTES.STAYS.stays(Settings(), True), ensure_ascii=False) + DOOR.WORDS + ROUTES.NOT_GONE
    assert not re.search(r"[0-9]{12}|arn:|{price}", text)
