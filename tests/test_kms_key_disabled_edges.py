"""A bucket whose KMS key is disabled, pending deletion or in another AWS account: uploads, reads and plans say why
plainly (and what to do), the stand-in files refuse as S3 does, and a delete still works without the key. Offline
only, on the sample's made-up account; no network."""

from __future__ import annotations

import io
import json
from datetime import datetime, timezone

import pytest
from tidewater_toolkit.testing import ACCOUNT

from tidewater_s3 import files as F
from tidewater_s3 import key_health as K
from tidewater_s3.cli import main
from tidewater_s3.sample import FakeService, Sample, SampleError
from tidewater_s3.settings import Settings
from tidewater_s3.verify import default_encryption

NOW = datetime(2026, 12, 22, 9, 0, tzinfo=timezone.utc)
WHEN = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
KEY = f"arn:aws:kms:us-east-1:{ACCOUNT}:alias/tidewater-buckets"
THEIRS = "arn:aws:kms:us-east-1:444455556666:key/00000000-1111-2222-3333-44444444abc1"
BUCKET = "made-up-kms-files"
RAW = ("KMS.DisabledException", "KMSInvalidStateException", "AWS's own words", "Traceback", "Another AWS account")


@pytest.fixture
def no_aws(monkeypatch):
    import boto3
    import socket

    def refused(*a, **k):
        raise AssertionError("reached for AWS or the network")
    monkeypatch.setattr(boto3, "Session", refused)
    monkeypatch.setattr(boto3, "client", refused)
    monkeypatch.setattr(socket.socket, "connect", refused)
    monkeypatch.setattr(socket, "create_connection", refused)


@pytest.fixture
def sample(no_aws, monkeypatch, tmp_path):
    import tidewater_s3.cli as cli
    sm = Sample(Settings(token_file=str(tmp_path / "console.token"), tag_rules_file=str(tmp_path / "tags.toml")),
                now=lambda: NOW, folder=tmp_path / "state")
    monkeypatch.setattr(cli.LAST_GOOD, "load", lambda path=None, **k: (sm.settings, "", []))
    yield sm
    sm.close()


def kms_bucket(sm) -> str:
    return next(n for n in sorted(sm.aws.world.buckets) if n.startswith("ledger-prod-use1-"))


def access(sm):
    """The files stand-in over the same made-up account and its KMS key states."""
    w = sm.aws.world
    return F.SampleFilesAccess(w.account, list(w.buckets), NOW,
                               {n: p["files"] for n, p in w.profiles.items() if p.get("files")},
                               {n: default_encryption(b["config"].get("encryption")) for n, b in w.buckets.items()},
                               key_states=w.key_states)


def run(sm, *argv, files=None):
    out, err = io.StringIO(), io.StringIO()
    code = main(list(argv), aws=sm.aws, out=out, err=err, inp=io.StringIO(""), files=files)
    return code, out.getvalue(), err.getvalue()


def refused(sm, *argv, files=None) -> str:
    code, out, err = run(sm, *argv, files=files)
    assert code == 1, (argv, code, out, err)
    assert not any(word in err for word in RAW), err
    return err


# ------------------------------------------------------------------ the stand-in files answer as S3 does

def made_files(key_states, encryption=None):
    enc = encryption or {BUCKET: {"algorithm": "aws:kms", "kms_key": KEY}}
    return F.SampleFilesAccess(ACCOUNT, [BUCKET], NOW, encryption=enc, key_states=key_states).files


def test_sample_files_refuses_put_get_head_and_copy_on_a_disabled_key():
    sf = made_files({KEY: {"KeyState": "Disabled"}})
    for call in (lambda: sf.put_object(Bucket=BUCKET, Key="new.txt", Body=b"x"),
                 lambda: sf.get_object(Bucket=BUCKET, Key="README.txt"),
                 lambda: sf.copy_object(Bucket=BUCKET, Key="copy.txt", CopySource={"Bucket": BUCKET, "Key": "README.txt"}),
                 lambda: sf.create_multipart_upload(Bucket=BUCKET, Key="big.txt")):
        with pytest.raises(SampleError) as e:
            call()
        assert e.value.response["Error"]["Code"] == "KMS.DisabledException"


@pytest.mark.parametrize("state, code", [
    ({"KeyState": "PendingDeletion", "DeletionDate": WHEN}, "KMSInvalidStateException"),
    ({"KeyState": "PendingImport"}, "KMSInvalidStateException"),
    ("NotFoundException", "KMS.NotFoundException"),
])
def test_sample_files_names_other_key_states_as_s3_does(state, code):
    sf = made_files({KEY: state})
    with pytest.raises(SampleError) as e:
        sf.put_object(Bucket=BUCKET, Key="new.txt", Body=b"x")
    assert e.value.response["Error"]["Code"] == code


def test_sample_files_refuses_another_accounts_key_unless_it_is_said_to_work():
    sf = made_files({}, encryption={BUCKET: {"algorithm": "aws:kms", "kms_key": THEIRS}})
    with pytest.raises(SampleError) as e:
        sf.get_object(Bucket=BUCKET, Key="README.txt")
    assert e.value.response["Error"]["Code"] == "AccessDenied"      # as S3: only the message names KMS
    assert "kms:Decrypt" in e.value.response["Error"]["Message"]
    works = made_files({THEIRS: {"KeyState": "Enabled"}},
                       encryption={BUCKET: {"algorithm": "aws:kms", "kms_key": THEIRS}})
    assert works.get_object(Bucket=BUCKET, Key="README.txt")["Body"].read()


def test_a_delete_needs_no_key_even_when_it_is_disabled():
    sf = made_files({KEY: {"KeyState": "Disabled"}})
    answer = sf.delete_object(Bucket=BUCKET, Key="README.txt")
    assert answer.get("DeleteMarker") and sf.files[(BUCKET, "README.txt")][-1].body is None


def test_a_bucket_with_s3_managed_encryption_is_never_refused_for_a_key():
    sf = made_files({}, encryption={BUCKET: {"algorithm": "AES256", "kms_key": None}})
    assert sf.put_object(Bucket=BUCKET, Key="new.txt", Body=b"x")["ChecksumSHA256"]


# ------------------------------------------------------------------ uploads and reads say why plainly

def test_get_on_a_disabled_key_says_so_and_how_to_turn_it_on(sample, tmp_path):
    name, key = kms_bucket(sample), sample.settings.kms_keys["us-east-1"]
    sample.aws.world.key_states[key] = {"KeyState": "Disabled"}
    err = refused(sample, "get", name, "README.txt", str(tmp_path / "x"), files=access(sample))
    assert f"Could not download README.txt from {name}, and nothing was downloaded" in err
    assert "KMS key is disabled" in err and "aws kms enable-key" in err
    assert not (tmp_path / "x").exists()


def test_put_on_a_disabled_key_says_so_and_puts_no_file(sample, tmp_path):
    name, key = kms_bucket(sample), sample.settings.kms_keys["us-east-1"]
    sample.aws.world.key_states[key] = {"KeyState": "Disabled"}
    source = tmp_path / "upload.txt"
    source.write_text("hello")
    files = access(sample)
    code, out, err = run(sample, "put", name, str(source), "--json", files=files)
    assert code == 1
    doc = json.loads(out)
    assert doc["error"] == "aws" and "nothing was uploaded" in doc["message"]
    assert "KMS key is disabled" in doc["message"] and "aws kms enable-key" in doc["message"]
    assert (name, "upload.txt") not in files.files.files


def test_a_key_pending_deletion_gives_the_day_and_the_cancel_command(sample, tmp_path):
    name, key = kms_bucket(sample), sample.settings.kms_keys["us-east-1"]
    sample.aws.world.key_states[key] = {"KeyState": "PendingDeletion", "DeletionDate": WHEN}
    files = access(sample)
    for argv in (("get", name, "README.txt", str(tmp_path / "x")),
                 ("restore", name, "README.txt", "v0a"),
                 ("class", name, "README.txt", "glacier_ir", "--apply"),
                 ("link", name, "README.txt")):
        err = refused(sample, *argv, files=files)
        assert "KMS key is being deleted" in err and "2026-12-30" in err
        assert "aws kms cancel-key-deletion" in err and "aws kms enable-key" in err
    assert not (tmp_path / "x").exists()


def test_a_key_in_another_account_is_named_as_that(sample, tmp_path):
    name = kms_bucket(sample)
    sample.aws.world.buckets[name]["config"]["encryption"] = {"Rules": [{
        "ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "aws:kms", "KMSMasterKeyID": THEIRS}}]}
    files = access(sample)
    source = tmp_path / "src"
    source.write_text("hello")
    for argv in (("get", name, "README.txt", str(tmp_path / "x")),
                 ("put", name, str(source), "src.txt")):
        err = refused(sample, *argv, files=files)
        assert "belongs to another AWS account" in err and THEIRS not in err
        assert "444455556666" not in err


def test_head_needs_the_key_only_for_the_checksum_and_its_refusal_has_no_words():
    sf = made_files({KEY: {"KeyState": "Disabled"}})
    assert sf.head_object(Bucket=BUCKET, Key="README.txt")["SSEKMSKeyId"] == KEY
    with pytest.raises(SampleError) as e:
        sf.head_object(Bucket=BUCKET, Key="README.txt", ChecksumMode="ENABLED")
    assert e.value.response["Error"]["Code"] == "400"


def test_files_encryption_still_reads_on_a_disabled_key(sample):
    name, key = kms_bucket(sample), sample.settings.kms_keys["us-east-1"]
    sample.aws.world.key_states[key] = {"KeyState": "Disabled"}
    code, out, err = run(sample, "files", name, "--encryption", "--json", files=access(sample))
    assert code == 0, (out, err)
    files = json.loads(out)["files"]
    assert files and all(f["encrypted_with"]["kind"] != "not-read" for f in files)


def test_rm_still_deletes_a_file_whose_bucket_key_is_disabled(sample):
    name, key = kms_bucket(sample), sample.settings.kms_keys["us-east-1"]
    sample.aws.world.key_states[key] = {"KeyState": "Disabled"}
    files = access(sample)
    code, out, err = run(sample, "rm", name, "README.txt", "--confirm", "README.txt", files=files)
    assert code == 0, (out, err)
    assert files.files.files[(name, "README.txt")][-1].body is None


def test_a_link_on_another_accounts_key_is_made_with_a_note(sample):
    name = kms_bucket(sample)
    sample.aws.world.buckets[name]["config"]["encryption"] = {"Rules": [{
        "ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "aws:kms", "KMSMasterKeyID": THEIRS}}]}
    code, out, err = run(sample, "link", name, "README.txt", files=access(sample))
    assert code == 0, (out, err)
    assert "another AWS account's KMS key" in out and "444455556666" not in out
    assert out.count("KMS key") == 1       # that note says it; the general one on KMS files is left out


def test_a_link_with_a_working_key_says_only_what_could_stop_it_later(sample):
    code, out, err = run(sample, "link", kms_bucket(sample), "README.txt", files=access(sample))
    assert code == 0 and "encrypted with a KMS key. The link works only while" in out, (out, err)
    assert "another AWS account" not in out and "disabled" not in out


@pytest.mark.parametrize("state, words", [({"KeyState": "Disabled"}, "The key may be why: The bucket's KMS key is disabled"),
                                          ({}, "")])
def test_a_refusal_without_a_reason_names_the_key_only_as_a_possible_one(sample, monkeypatch, tmp_path, state, words):
    name, key = kms_bucket(sample), sample.settings.kms_keys["us-east-1"]
    sample.aws.world.key_states[key] = state

    def denied(*a, **k):
        raise SampleError("AccessDenied", "Access Denied")
    monkeypatch.setattr(F.SampleFiles, "get_object", denied)
    err = refused(sample, "get", name, "README.txt", str(tmp_path / "x"), files=access(sample))
    assert "Your own sign-in may not do that" in err
    assert words in err and ("KMS" in err) is bool(words)


# ------------------------------------------------------------------ plans say why plainly

def test_a_change_plan_says_the_bucket_key_does_not_work(sample):
    name, key = kms_bucket(sample), sample.settings.kms_keys["us-east-1"]
    sample.aws.world.key_states[key] = {"KeyState": "Disabled"}
    code, out, err = run(sample, "change", name, "--owner", "sales")
    assert code == 0, (out, err)
    assert "This plan does not fix the bucket's KMS key" in out
    assert "Disabled" in out and "aws kms enable-key" in out


def test_an_empty_plan_says_a_pending_deletion_key_needs_cancelling(sample):
    name, key = kms_bucket(sample), sample.settings.kms_keys["us-east-1"]
    sample.aws.world.key_states[key] = {"KeyState": "PendingDeletion", "DeletionDate": WHEN}
    code, out, err = run(sample, "empty", name)
    assert code == 0, (out, err)
    assert "Being deleted" in out and "2026-12-30" in out and "aws kms cancel-key-deletion" in out


def test_a_grant_plan_says_the_key_does_not_work(sample):
    name, key = kms_bucket(sample), sample.settings.kms_keys["us-east-1"]
    sample.aws.world.key_states[key] = {"KeyState": "Disabled"}
    code, out, err = run(sample, "grant", name, f"arn:aws:iam::{ACCOUNT}:role/reader", "read")
    assert code == 0, (out, err)
    assert "This plan does not fix the bucket's KMS key" in out and "Disabled" in out


def test_a_grant_plan_refused_by_kms_names_the_key_state(monkeypatch, sample):
    name, key = kms_bucket(sample), sample.settings.kms_keys["us-east-1"]
    sample.aws.world.key_states[key] = {"KeyState": "PendingDeletion", "DeletionDate": WHEN}

    def refused(*a, **k):
        raise SampleError("KMSInvalidStateException", "AWS's own words")
    monkeypatch.setattr(FakeService, "list_grants", refused)
    code, out, err = run(sample, "grant", name, f"arn:aws:iam::{ACCOUNT}:role/reader", "read")
    assert code == 1 and out == ""
    assert "KMS key is being deleted" in err and "2026-12-30" in err
    assert "aws kms cancel-key-deletion" in err and "No access was changed" in err
    assert "AWS's own words" not in err


def test_plan_note_is_added_once_and_a_key_that_works_adds_none(sample):
    from tidewater_s3.key_health import Key, with_note
    # A plan's note is written once; a key that works writes none.
    plan = K.note_plan(_plan(sample), lambda r: sample.aws.client("kms", r))
    assert sum(n.startswith("This plan does not fix") for n in plan.notes) == 0
    sample.aws.world.key_states[KEY] = {"KeyState": "Disabled"}
    found = Key(KEY, "disabled", "Disabled: off", "Turn it on", False)
    once = with_note(with_note(plan, found), found)
    assert sum(n.startswith("This plan does not fix") for n in once.notes) == 1


def _plan(sample):
    """A small plan on the KMS bucket, to test note_plan."""
    from tidewater_s3.change import plan_change
    return plan_change(sample.aws.s3, ACCOUNT, sample.settings, kms_bucket(sample))


def test_key_words_never_show_another_accounts_number_or_keep_aws_words():
    from tidewater_s3.key_health import Key
    found = Key(THEIRS, "another AWS account's, disabled",
                "Another AWS account's key. Disabled: S3 cannot read files encrypted with it or take new ones until it is "
                "turned on", "Ask that account's admin to turn it on: aws kms enable-key --region us-east-1 --key-id x", True)
    words = found.words()
    assert words.startswith("The bucket's KMS key belongs to another AWS account and is disabled:")
    assert "Ask that account's admin to turn it on" in words and "aws kms enable-key" in words
    assert "444455556666" not in words
