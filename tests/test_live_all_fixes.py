"""Fixes from the sandbox live test. Offline, made-up data."""

import json

from tidewater_s3 import apply as AP
from tidewater_s3 import network as NET
from tidewater_s3 import plan_words as PW
from tidewater_s3.plan import Call
from tidewater_s3.settings import Settings

OLD = {"lifecycle": {"rules": ["old"]}, "tags": {"Owner": "sales"}}
NEW = {"lifecycle": {"rules": ["new"]}, "tags": {"Owner": "sales"}}


def reads(*answers):
    """A read-back that answers in turn, then keeps giving the last answer; counts its reads."""
    seen = []

    def read():
        seen.append(1)
        return answers[min(len(seen), len(answers)) - 1]
    return read, seen


def test_a_lifecycle_s3_shows_late_is_read_again_until_it_matches():
    read, seen = reads(OLD, OLD, NEW)
    waits = []
    found, diffs = AP._settled(read, NEW, waits.append)
    assert diffs == [] and found == NEW and len(seen) == 3 and waits == [1.5, 1.5]


def test_a_lifecycle_that_never_arrives_still_differs_after_a_few_reads():
    read, seen = reads(OLD)
    found, diffs = AP._settled(read, NEW, lambda _s: None)
    assert [d["setting"] for d in diffs] == ["lifecycle"] and len(seen) == AP.RETRIES


def test_other_differences_are_not_waited_for():
    read, seen = reads({**NEW, "encryption": "aws:kms"})
    found, diffs = AP._settled(read, {**NEW, "encryption": "AES256"}, lambda _s: (_ for _ in ()).throw(AssertionError))
    assert [d["setting"] for d in diffs] == ["encryption"] and len(seen) == 1


def test_a_failed_re_read_keeps_the_first_answer():
    calls = []

    def read():
        calls.append(1)
        if len(calls) > 1:
            raise RuntimeError("no more answers")
        return OLD
    found, diffs = AP._settled(read, NEW, lambda _s: None)
    assert found == OLD and [d["setting"] for d in diffs] == ["lifecycle"]


def test_one_network_id_is_written_as_s3_keeps_it_and_more_stay_a_list():
    one = NET.statement("b1", NET.Rule("vpc", ("vpc-0123456789abcdef0",)), "111122223333", Settings())
    assert one["Condition"]["StringNotEquals"] == {"aws:SourceVpc": "vpc-0123456789abcdef0"}
    two = NET.statement("b1", NET.Rule("vpce", ("vpce-0a1b2c3d4e5f60718", "vpce-0a1b2c3d4e5f60719")), "111122223333",
                        Settings())
    assert two["Condition"]["StringNotEquals"] == {
        "aws:SourceVpce": ["vpce-0a1b2c3d4e5f60718", "vpce-0a1b2c3d4e5f60719"]}
    assert isinstance(two["Condition"]["ArnNotLike"]["aws:PrincipalArn"], list)


def test_a_trust_whose_services_iam_gives_back_swapped_is_the_same():
    from tidewater_s3 import setup as SU
    want = SU.replication_trust("111122223333")
    swapped = json.loads(json.dumps(want))
    swapped["Statement"][0]["Principal"]["Service"].reverse()
    assert swapped != want and SU._same_trust(swapped, want)
    other = json.loads(json.dumps(want))
    other["Statement"][0]["Principal"]["Service"] = ["s3.amazonaws.com", "lambda.amazonaws.com"]
    assert not SU._same_trust(other, want)


def words(op, purpose):
    return PW.step(Call(service="s3", operation=op, parameters={}, purpose=purpose))


def test_the_log_bucket_s3_managed_encryption_is_not_called_kms():
    assert words("PutBucketEncryption", "encrypt (S3-managed keys: S3 logging cannot write with a KMS key)") == \
        "Encrypt new objects by default with keys S3 manages"
    assert "(KMS)" in words("PutBucketEncryption", "Default encryption with the KMS key")


