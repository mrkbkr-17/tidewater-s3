"""Requester Pays in listings, downloads and replication plans: who pays is said, and nothing agrees to pay unasked.

Offline, on a stand-in for S3 that refuses as S3 does: another account's Requester Pays bucket answers only a request that
agrees to pay and names its real owner. Moto has no Requester Pays.
"""

import json
from datetime import datetime, timezone

import pytest
from tidewater_toolkit.testing import ACCOUNT

from tidewater_s3 import files as F
from tidewater_s3 import who_pays as W
from tidewater_s3.replication import plan_replication
from tidewater_s3.sample import SampleError
from tidewater_s3.settings import from_dict

from test_files import BUCKET, access, head_bucket, run
from test_replication import BUCKET as SOURCE, DEST, OTHER, ROLE, S, dest_reads, owner, src_reads

THEIRS = "their-open-data"
OWNER = OTHER


class Theirs(F.SampleFiles):
    """One bucket of another account next to the person's own. payer: who pays there; let_in: its owner gave access."""

    def __init__(self, payer="Requester", let_in=True):
        super().__init__([BUCKET, THEIRS], datetime(2026, 12, 20, tzinfo=timezone.utc))
        self.payer, self.let_in, self.agreed, self.asked = payer, let_in, [], []

    def _gate(self, name, bucket, kw):
        self.asked.append(name)
        if "RequestPayer" in kw:
            self.agreed.append((name, bucket))
        if kw.get("ExpectedBucketOwner") != (OWNER if bucket == THEIRS else ACCOUNT):
            raise SampleError("AccessDenied", "not the owner you expect")
        if bucket == THEIRS and name != "head_bucket" and (
                not self.let_in or (self.payer == "Requester" and kw.pop("RequestPayer", "") != "requester")):
            raise SampleError("AccessDenied", "no")
        kw.pop("RequestPayer", None)
        return {"RequestCharged": "requester"} if bucket == THEIRS and self.payer == "Requester" else {}


def _gated(name):
    def call(self, **kw):
        charged = self._gate(name, kw["Bucket"], kw)
        return {**getattr(F.SampleFiles, name)(self, **kw), **charged}
    return call


for _name in ("list_objects_v2", "list_object_versions", "head_object", "get_object", "get_bucket_request_payment"):
    setattr(Theirs, _name, _gated(_name))


class Person:
    """The person's own sign-in on the stand-in (not sample mode)."""

    def __init__(self, **kw):
        self.s3 = Theirs(**kw)

    def who(self):
        return {"arn": f"arn:aws:iam::{ACCOUNT}:user/dana", "account": ACCOUNT}

    def home_region(self):
        return "us-east-1"

    def client(self, service, region):
        return self.s3


@pytest.fixture(autouse=True)
def region_of_any_bucket(monkeypatch):
    """S3 names a bucket's region also when it refuses (tests/test_files.py covers that)."""
    real = F.bucket_region
    monkeypatch.setattr(F, "bucket_region", lambda client, bucket, owner: "us-east-1" if isinstance(client, Theirs)
                        else real(client, bucket, owner))
    monkeypatch.setattr(Theirs, "head_bucket", lambda self, **kw: self._gate("head_bucket", kw["Bucket"], kw))


# ------------------------------------------------------------ without agreeing

@pytest.mark.parametrize("argv", [["files", THEIRS], ["files", THEIRS, "--versions"], ["get", THEIRS, "README.txt", "{tmp}/a"]])
def test_without_the_option_it_is_refused_and_nothing_agrees(tmp_path, argv):
    me = Person()
    code, out, err = run([a.format(tmp=tmp_path) for a in argv], me)
    assert code == 1 and not out and not list(tmp_path.iterdir())
    assert "--agree-to-pay OWNER" in err and "your account is charged" in err and "--request-payer requester" in err
    assert me.s3.agreed == []


# ------------------------------------------------------------ agreeing

def test_a_listing_that_agrees_says_who_was_charged():
    me = Person()
    code, out, err = run(["files", THEIRS, "--agree-to-pay", OWNER], me)
    assert code == 0, err
    assert "README.txt" in out and "S3 charged your account for this listing, as you agreed" in out
    doc = json.loads(run(["files", THEIRS, "--agree-to-pay", OWNER, "--json"], me)[1])
    assert doc["agreed_to_pay"] is True and doc["requester_pays"] is True
    assert "get_bucket_request_payment" not in me.s3.asked      # another account's setting is not ours to read


def test_details_and_versions_agree_too():
    me = Person()
    code, out, err = run(["files", THEIRS, "--versions", "--encryption", "--agree-to-pay", OWNER], me)
    assert code == 0, err
    assert {n for n, _ in me.s3.agreed} == {"list_object_versions", "head_object"}


def test_a_download_that_agrees_says_who_was_charged(tmp_path):
    me = Person()
    code, out, err = run(["get", THEIRS, "README.txt", str(tmp_path / "a"), "--agree-to-pay", OWNER], me)
    assert code == 0, err
    assert (tmp_path / "a").read_bytes().startswith(b"made-up example file")
    assert "S3 charged your account for the request and the download, as you agreed" in out


def test_a_bucket_whose_owner_pays_is_not_said_to_charge_you(tmp_path):
    me = Person(payer="BucketOwner")
    assert "this bucket's owner pays for this listing" in run(["files", THEIRS, "--agree-to-pay", OWNER], me)[1]
    out = run(["get", THEIRS, "README.txt", str(tmp_path / "a"), "--json", "--agree-to-pay", OWNER], me)[1]
    assert json.loads(out)["requester_pays"] is False


@pytest.mark.parametrize("me, named", [(Person(let_in=False), OWNER), (Person(), "123456789012")])
def test_agreeing_does_not_replace_access_or_the_right_owner(me, named):
    code, out, err = run(["files", THEIRS, "--agree-to-pay", named], me)
    assert code == 1 and not out and "You agreed to pay, so that is not the reason" in err


def test_your_own_bucket_never_needs_to_agree():
    me = Person()
    me.s3.requester_pays = {BUCKET}
    code, out, err = run(["files", BUCKET, "--agree-to-pay", ACCOUNT], me)
    assert code == 0 and me.s3.agreed == [], err
    assert "Requester Pays is on: this listing is charged to this account" in out


@pytest.mark.parametrize("bucket, value, words", [(THEIRS, "1234", "give its twelve digits"), (THEIRS, "requester", "give its twelve digits"),
                                                  ("x--use1-az4--x-s3", OWNER, "directory bucket")])
def test_a_wrong_option_is_refused_before_any_call(bucket, value, words):
    me = Person()
    code, _, err = run(["files", bucket, "--agree-to-pay", value], me)
    assert code == 1 and words in err and me.s3.asked == []


def test_sample_mode_has_nobody_else_to_pay():
    code, _, err = run(["files", BUCKET, "--sample", "--agree-to-pay", OWNER], None)
    assert code == 1 and "leave out --agree-to-pay" in err


def test_agreeing_reaches_reads_only():
    agreed = F.Agreed(Theirs())
    for change in ("put_object", "delete_object", "delete_objects", "copy_object", "create_multipart_upload", "upload_part_copy"):
        assert hasattr(agreed._client, change) or change == "upload_part_copy"
        assert not hasattr(agreed, change)


def test_the_real_client_takes_the_parameters():
    """botocore checks each parameter's name against S3's own description."""
    files, stub, _ = access()
    theirs = {"Bucket": BUCKET, "ExpectedBucketOwner": OWNER}
    stub.add_response("head_bucket", {"BucketRegion": "us-east-1"}, theirs)
    stub.add_response("list_objects_v2", {"RequestCharged": "requester"}, {
        **theirs, "Prefix": "", "Delimiter": "/", "MaxKeys": 1000, "OptionalObjectAttributes": ["RestoreStatus"], "RequestPayer": "requester"})
    code, out, err = run(["files", BUCKET, "--agree-to-pay", OWNER], files)
    assert code == 0 and "S3 charged your account" in out, err
    stub.assert_no_pending_responses()


# ------------------------------------------------------------ your own bucket's listing

@pytest.mark.parametrize("answer, shown, kept", [({"Payer": "Requester"}, True, True), ({"Payer": "BucketOwner"}, False, False), (None, False, None)])
def test_your_own_listing_says_when_requester_pays_is_on(answer, shown, kept):
    for extra in ([], ["--json"]):
        files, stub, _ = access()
        head_bucket(stub)
        stub.add_response("list_objects_v2", {})
        if answer:
            stub.add_response("get_bucket_request_payment", answer, {"Bucket": BUCKET, "ExpectedBucketOwner": ACCOUNT})
        else:
            stub.add_client_error("get_bucket_request_payment", "AccessDenied", http_status_code=403)
        code, out, err = run(["files", BUCKET, *extra], files)
        assert code == 0, err
        if extra:
            doc = json.loads(out)
            assert doc["requester_pays"] is kept and doc["agreed_to_pay"] is False
        else:
            assert ("Requester Pays is on" in out) is shown
        stub.assert_no_pending_responses()


# ------------------------------------------------------------ replication plans

def who_pays(plan):
    [note] = [n for n in plan.notes if n.startswith("Who pays:")]
    return note


def payer(aws, dest, value):
    aws.stub(dest.region).add_response("get_bucket_request_payment", {"Payer": value}, owner(dest))


def test_a_copy_plan_says_this_account_pays(aws):
    from test_replication import SRC
    src_reads(aws)
    dest_reads(aws)
    payer(aws, SRC, "BucketOwner")
    payer(aws, DEST, "BucketOwner")
    note = who_pays(plan_replication(aws, ACCOUNT, S, SOURCE, DEST.bucket))
    assert note == f"Who pays: this account, for sending the copies and for storing them, as it owns {SOURCE} and {DEST.bucket}."


def test_a_copy_plan_names_requester_pays_buckets(aws):
    from test_replication import SRC
    src_reads(aws)
    dest_reads(aws)
    payer(aws, SRC, "Requester")
    payer(aws, DEST, "Requester")
    assert f"Requester Pays is on for {SOURCE} and {DEST.bucket}" in who_pays(plan_replication(aws, ACCOUNT, S, SOURCE, DEST.bucket))


def test_a_copy_plan_to_another_account_warns(aws):
    from test_replication import SRC
    src_reads(aws)
    payer(aws, SRC, "BucketOwner")
    s = from_dict({"replication_role_arn": ROLE, "replication_accounts": [OTHER]})
    note = who_pays(plan_replication(aws, ACCOUNT, s, SOURCE, "their-copies", dest_account=OTHER))
    assert f"account {OTHER} for storing them" in note and "make sure Requester Pays is off on their-copies" in note
    assert "could not be read" not in note


def test_a_copy_plan_is_still_made_when_the_setting_cannot_be_read(aws):
    from test_replication import SRC
    src_reads(aws)
    dest_reads(aws)
    for one in (SRC, DEST):
        aws.stub(one.region).add_client_error("get_bucket_request_payment", "AccessDenied", http_status_code=403)
    plan = plan_replication(aws, ACCOUNT, S, SOURCE, DEST.bucket)
    assert plan.calls and f"Whether {SOURCE} and {DEST.bucket} is Requester Pays could not be read" in who_pays(plan)


def test_an_unknown_answer_is_not_called_off():
    assert W.is_on(lambda **kw: {}, BUCKET, ACCOUNT) is None
    assert W.is_on(None, "x--use1-az4--x-s3", ACCOUNT) is False
