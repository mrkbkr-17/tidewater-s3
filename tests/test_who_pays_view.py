"""Requester Pays and transfer acceleration on the bucket page, and refused downloads that say when Requester Pays may be why.

Runs on the made-up account of sample mode, and on Moto in the extra run (TW_S3_TEST_MOTO=1). Offline either way. Moto has
no Requester Pays, so there S3's answer for it is put in by hand; refusals by another account's bucket are stubbed.
"""

import pytest

from tidewater_s3 import who_pays as W
from tidewater_s3.aws import CHANGES

from test_files import BUCKET as FILES_BUCKET, access, head_bucket
from test_notifications_view import BUCKET, Refused, bucket  # noqa: F401  (bucket: a fixture, one managed bucket)
from test_page_api import get, service  # noqa: F401  (the fixture: the service over Moto or the sample account)
from test_s3_round_trip import backend  # noqa: F401  (the fixture: Moto, or the sample with no network)
from test_versioned_objects import tw

PAYS, FAST = "Requester Pays", "Transfer acceleration"


def facts(service):  # noqa: F811
    return {f["label"]: f for f in get(service, f"buckets/{BUCKET}", 200)["facts"]}


def set_payer(raw, backend, payer):  # noqa: F811
    if backend is None:
        raw.meta.events.register("before-call.s3.GetBucketRequestPayment",
                                 lambda **kw: (type("Http", (), {"status_code": 200})(), {"Payer": payer}))
    else:
        raw.put_bucket_request_payment(Bucket=BUCKET, RequestPaymentConfiguration={"Payer": payer})


def test_the_bucket_page_shows_who_pays(service, bucket, backend):  # noqa: F811
    set_payer(bucket, backend, "BucketOwner")
    shown = facts(service)[PAYS]
    assert shown["value"] == "off" and "this account pays for every request" in shown["details"]


def test_the_bucket_page_shows_requester_pays(service, bucket, backend):  # noqa: F811
    set_payer(bucket, backend, "Requester")
    shown = facts(service)[PAYS]
    assert shown["value"].startswith("on: other accounts pay")
    assert "--request-payer requester" in shown["details"] and "share links" in shown["details"]


@pytest.mark.parametrize("status, value, words", [
    (None, "off", "straight to the bucket's region"),
    ("Enabled", "on", f"{BUCKET}.s3-accelerate.amazonaws.com"),
    ("Suspended", "off (suspended)", "accelerated address are refused")])
def test_the_bucket_page_shows_acceleration(service, bucket, status, value, words):  # noqa: F811
    for step in {"Enabled": ["Enabled"], "Suspended": ["Enabled", "Suspended"]}.get(status, []):   # only what was on is suspended
        bucket.put_bucket_accelerate_configuration(Bucket=BUCKET, AccelerateConfiguration={"Status": step})
    shown = facts(service)[FAST]
    assert shown["value"] == value and words in shown["details"]


def test_settings_that_cannot_be_read_do_not_stop_the_page(service, bucket, monkeypatch):  # noqa: F811
    from tidewater_s3 import web

    def refused(*a):
        raise Refused("AccessDenied")
    monkeypatch.setattr(web.PAYS, "requester_pays", refused)
    shown = facts(service)
    assert "permission" in shown[PAYS]["value"] and shown[FAST]["value"] == "off"


class Answers:
    def __init__(self, answer):
        self.answer = answer

    def __getattr__(self, name):
        return lambda **kw: self.answer


def test_an_answer_s3_does_not_give_today_is_not_called_off():
    assert W.requester_pays(Answers({}), BUCKET, "1")[0] == "not known"
    assert W.acceleration(Answers({"Status": "Paused"}), BUCKET, "1")[0] == "Paused"


def test_the_tool_changes_neither():
    assert not {"PutBucketRequestPayment", "PutBucketAccelerateConfiguration"} & set(CHANGES)


# ------------------------------------------------------------ refused downloads

def refused_head(stub):
    stub.add_client_error("head_bucket", "403", http_status_code=403,
                          response_meta={"HTTPHeaders": {"x-amz-bucket-region": "us-east-1"}})


@pytest.mark.parametrize("argv, operation, command", [
    (("get", "a b.csv", "{tmp}/a"), "get_object", "aws s3 cp 's3://{bucket}/a b.csv' {tmp}/a --request-payer requester"),
    (("get", "a.csv", "{tmp}/a", "--version", "v1"), "get_object",
     "aws s3api get-object --bucket {bucket} --key=a.csv --version-id=v1 {tmp}/a --request-payer requester"),
    (("files", "in/"), "list_objects_v2", "aws s3 ls s3://{bucket}/in/ --request-payer requester")])
def test_a_refusal_by_a_bucket_that_may_be_elsewhere_explains_requester_pays(tmp_path, argv, operation, command):
    files, stub, _ = access()
    refused_head(stub)
    stub.add_client_error(operation, "AccessDenied", http_status_code=403)
    refused_head(stub)      # the region again
    refused_head(stub)      # and whether the bucket is this account's
    command_name, *rest = (a.format(tmp=tmp_path) for a in argv)
    code, out, err = tw(files, command_name, FILES_BUCKET, *rest)
    assert code == 1 and not out and not list(tmp_path.iterdir())
    assert "Your own sign-in may not do that" in err and "belongs to another account and is Requester Pays" in err
    assert command.format(bucket=FILES_BUCKET, tmp=tmp_path) in err and "your account is charged" in err
    stub.assert_no_pending_responses()


def test_a_refusal_in_your_own_account_does_not_mention_it(tmp_path):
    files, stub, _ = access()
    head_bucket(stub)
    stub.add_client_error("get_object", "AccessDenied", http_status_code=403)
    head_bucket(stub)
    head_bucket(stub)
    code, _, err = tw(files, "get", FILES_BUCKET, "a.csv", str(tmp_path / "a"))
    assert code == 1 and "Your own sign-in may not do that" in err and "Requester Pays" not in err
    stub.assert_no_pending_responses()


def test_a_refused_change_does_not_mention_it():
    files, stub, _ = access()
    refused_head(stub)
    stub.add_client_error("head_object", "403", http_status_code=403)
    code, _, err = tw(files, "rm", FILES_BUCKET, "a.csv", "--confirm", "a.csv")
    assert code == 1 and "Requester Pays" not in err
    stub.assert_no_pending_responses()
