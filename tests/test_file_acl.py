"""tw-s3 files --acl: each listed file's own ACL on request, with the files open to anyone flagged.

Runs on the made-up files of sample mode, and on Moto in the extra run (TW_S3_TEST_MOTO=1). Offline either way: no real
AWS. What needs S3 to refuse or lose a file is stubbed on the made-up files only.
"""

import io
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from tidewater_toolkit.testing import ACCOUNT

from conftest import typed_in
from tidewater_s3 import acl as ACL
from tidewater_s3 import file_acl as A
from tidewater_s3 import files as F
from tidewater_s3.cli import main
from tidewater_s3.sample import SampleError
from tidewater_s3.settings import Settings

from test_files import BUCKET
from test_large_copy import MOTO
from test_s3_round_trip import backend  # noqa: F401  (the fixture: Moto, or the sample with no network)

NOW = datetime(2026, 12, 22, 12, tzinfo=timezone.utc)
ANYONE = "http://acs.amazonaws.com/groups/global/AllUsers"
OTHER = "9f" * 32           # a made-up canonical ID of another account
sample_only = pytest.mark.skipif(MOTO, reason="S3's refusal is stubbed on the made-up files")


def make(backend, *, acls=True, versioned=False, blocked=False):  # noqa: F811
    """One bucket: ACLs on or off, and its Block Public Access ignoring public ACLs or not."""
    if backend is None:
        import boto3
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET, ObjectOwnership="ObjectWriter" if acls else "BucketOwnerEnforced")
        if blocked:
            client.put_public_access_block(Bucket=BUCKET, PublicAccessBlockConfiguration={
                "BlockPublicAcls": False, "IgnorePublicAcls": True, "BlockPublicPolicy": True, "RestrictPublicBuckets": True})
        files = F.FilesAccess(None, Settings())
    else:
        files = F.SampleFilesAccess(ACCOUNT, [BUCKET], NOW)
        client = files.client("s3", "us-east-1")
        client.files.clear()
        if acls:
            client.acls_on.add(BUCKET)
        if not blocked:
            client.public_acls_let_in.add(BUCKET)
    if versioned:
        client.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})

    def put(key, acl=""):
        answer = client.put_object(Bucket=BUCKET, Key=key, Body=b"x")
        if acl:
            client.put_object_acl(Bucket=BUCKET, Key=key, ACL=acl)
        return answer.get("VersionId")
    return SimpleNamespace(files=files, client=client, put=put)


@pytest.fixture
def store(backend):  # noqa: F811
    return make(backend)


def tw(store, *argv):
    out, err = io.StringIO(), io.StringIO()
    code = main(["files", BUCKET, *argv], out=out, err=err, inp=typed_in(""), files=store.files)
    return code, out.getvalue(), err.getvalue()


def text(store, *argv) -> str:
    code, out, err = tw(store, *argv)
    assert code == 0 and not err, (argv, out, err)
    return out


def page(store, *argv) -> dict:
    return json.loads(text(store, "--json", *argv))


def by_name(found: dict) -> dict:
    return {f["name"]: f for f in found["files"]}


def line_of(said: str, name: str) -> str:
    [line] = [x for x in said.splitlines() if x.strip().startswith(name)]
    return line


def stub(monkeypatch, store, code: str, *keys: str) -> list[str]:
    """S3 answers the ACL read of these files (of every file when none is named) with code; returns the keys asked for."""
    real, asked = store.client.get_object_acl, []

    def read(**kw):
        asked.append(kw["Key"])
        if not keys or kw["Key"] in keys:
            raise SampleError(code, "made-up refusal")
        return real(**kw)
    monkeypatch.setattr(store.client, "get_object_acl", read)
    return asked


# ------------------------------------------------------------------------------------------- open to anyone

@pytest.mark.parametrize("canned, who", [("public-read", "anyone"),
                                         ("authenticated-read", "anyone with an AWS account (any account, not only yours)")])
def test_a_file_open_to_anyone_is_flagged_in_its_row_and_under_the_listing(store, canned, who):
    store.put("a.csv", canned)
    store.put("b.csv")
    found = page(store, "--acl")
    rows = by_name(found)
    assert rows["a.csv"]["acl"] == {"grants": [{"who": who, "can": ["read"], "public": True}], "public": True}
    assert rows["b.csv"]["acl"] == {"grants": [], "public": False}
    assert found["acl_view"] == {"read": True, "looked_at": 2, "shared": 1, "open_to_anyone": ["a.csv"], "blocked": False,
                                 "not_read": [], "gone": 0, "folders_left_out": 0}
    said = text(store, "--acl")
    assert line_of(said, "a.csv").endswith(f"{A.FLAG}, ACL: {who} can read")
    assert line_of(said, "b.csv").endswith(A.OWNER_ONLY) and A.FLAG not in line_of(said, "b.csv")
    assert (f"{A.FLAG}: 1 file on this page, by an ACL of its own: a.csv. This bucket's Block Public Access does not stop "
            f"it; the account's own may. {A.CLOSE}") in said


def test_a_public_acl_the_bucket_ignores_is_named_and_not_flagged(backend):  # noqa: F811
    store = make(backend, blocked=True)
    store.put("a.csv", "public-read")
    found = page(store, "--acl")
    assert by_name(found)["a.csv"]["acl"]["public"] is True and found["acl_view"]["blocked"] is True
    assert found["acl_view"]["open_to_anyone"] == ["a.csv"]
    said = text(store, "--acl")
    assert A.FLAG not in said
    assert line_of(said, "a.csv").endswith("ACL: anyone can read (stopped by Block Public Access)")
    assert ("1 file on this page has an ACL of its own that lets anyone in: a.csv. This bucket's Block Public Access ignores "
            "public ACLs, so no one gets in that way while it stays on.") in said


def test_no_open_file_is_said_in_one_line(store):
    store.put("a.csv")
    store.put("b.csv", "private")
    found = page(store, "--acl")
    assert found["acl_view"]["open_to_anyone"] == [] and found["acl_view"]["blocked"] is None
    said = text(store, "--acl")
    assert "No file on this page is open to anyone by an ACL of its own (2 files looked at)." in said
    assert A.FLAG not in said


def test_a_grant_to_a_named_account_is_shown_and_is_not_open(store):
    store.put("a.csv")
    owner = store.client.get_object_acl(Bucket=BUCKET, Key="a.csv")["Owner"]
    # As the request's grant headers: this Moto keeps those, and drops grants sent in the request's body.
    store.client.put_object_acl(Bucket=BUCKET, Key="a.csv", GrantRead=f'id="{OTHER}"', GrantWriteACP=f'id="{OTHER}"',
                                GrantFullControl=f'id="{owner["ID"]}"')
    out = text(store, "--acl", "--json")
    found = json.loads(out)
    [grant] = by_name(found)["a.csv"]["acl"]["grants"]
    assert grant == {"who": f"another AWS account (canonical ID {OTHER[:8]}…)", "can": ["read", "change the ACL"],
                     "public": False}
    assert found["acl_view"]["shared"] == 1 and found["acl_view"]["open_to_anyone"] == []
    assert OTHER not in out and owner["ID"] not in out          # a whole canonical ID is never put out
    said = text(store, "--acl")
    assert line_of(said, "a.csv").endswith(f"ACL: another AWS account (canonical ID {OTHER[:8]}…) can read, change the ACL")
    assert "(1 file looked at, 1 shared with someone named)" in said and OTHER not in said


def test_full_control_is_spelled_out_for_a_file(store):
    store.put("a.csv")
    store.client.put_object_acl(Bucket=BUCKET, Key="a.csv", GrantFullControl=f'uri="{ANYONE}"')
    [grant] = by_name(page(store, "--acl"))["a.csv"]["acl"]["grants"]
    assert grant == {"who": "anyone", "can": ["read", "read the ACL", "change the ACL"], "public": True}


# ------------------------------------------------------------------------------------------- only on request

def test_without_the_option_nothing_is_added(store):
    store.put("a.csv", "public-read")
    found = page(store)
    assert "acl_view" not in found and all("acl" not in f for f in found["files"])
    assert "ACL" not in text(store).replace("ACLs", "")


@sample_only
def test_without_the_option_no_acl_is_asked_for(store, monkeypatch):
    store.put("a.csv", "public-read")
    asked = stub(monkeypatch, store, "AccessDenied")
    page(store)
    page(store, "--encryption", "--metadata")
    assert not asked


def test_where_acls_are_off_none_is_read_and_that_is_said(backend, monkeypatch):  # noqa: F811
    store = make(backend, acls=False)
    store.put("a.csv")
    asked = [] if MOTO else stub(monkeypatch, store, "AccessDenied")
    found = page(store, "--acl")
    assert found["acls_on"] is False and by_name(found)["a.csv"]["acl"] is None
    assert found["acl_view"] == {"read": False, "looked_at": 0, "shared": 0, "open_to_anyone": [], "blocked": None, "not_read": [],
                                 "gone": 0, "folders_left_out": 0}
    said = text(store, "--acl")
    assert A.OFF in said and A.NOT_READ not in said and not asked


# ------------------------------------------------------------------------------------------- versions, folders, searches

def test_each_version_has_its_own_acl(backend):  # noqa: F811
    store = make(backend, versioned=True)
    old = store.put("notes/a.txt", "public-read")
    new = store.put("notes/a.txt")
    found = page(store, "notes/", "--versions", "--acl")
    [f] = found["files"]
    acls = {v["version_id"]: v["acl"]["public"] for v in f["versions"]}
    assert acls == {old: True, new: False} and "acl" not in f
    assert found["acl_view"]["open_to_anyone"] == ["notes/a.txt"] and found["acl_view"]["looked_at"] == 1
    said = text(store, "notes/", "--versions", "--acl")
    assert f"{A.FLAG}, ACL: anyone can read" in line_of(said, old) and A.OWNER_ONLY in line_of(said, new)
    assert "An older version keeps its own ACL" in said
    assert by_name(page(store, "notes/", "--acl"))["a.txt"]["acl"]["public"] is False      # the current one only


def test_a_delete_marker_has_none(backend):  # noqa: F811
    store = make(backend, versioned=True)
    store.put("a.txt", "public-read")
    marker = store.client.delete_object(Bucket=BUCKET, Key="a.txt")["VersionId"]
    [f] = page(store, "--versions", "--acl")["files"]
    assert {v["version_id"]: v["acl"] for v in f["versions"] if v["deleted"]} == {marker: None}
    assert "ACL" not in line_of(text(store, "--versions", "--acl"), marker)


def test_files_inside_folders_are_not_looked_at_and_that_is_said(store):
    store.put("a.csv")
    store.put("sub/open.csv", "public-read")
    found = page(store, "--acl")
    assert found["acl_view"]["open_to_anyone"] == [] and found["acl_view"]["folders_left_out"] == 1
    assert "Files inside the 1 folder here were not looked at; name the folder to look in it." in text(store, "--acl")
    assert page(store, "sub/", "--acl")["acl_view"]["open_to_anyone"] == ["sub/open.csv"]


def test_a_search_asks_only_about_what_it_found(store):
    store.put("a.csv", "public-read")
    store.put("b.csv", "public-read")
    found = page(store, "--acl", "--search", "b.")
    assert found["acl_view"]["looked_at"] == 1 and found["acl_view"]["open_to_anyone"] == ["b.csv"]


def test_an_empty_page_says_there_is_nothing_to_read(store):
    assert "There is no file on this page to read an ACL of." in text(store, "--acl")


def test_many_open_files_are_counted_after_the_first_few(store):
    for i in range(7):
        store.put(f"f{i}.csv", "public-read")
    said = text(store, "--acl")
    assert f"{A.FLAG}: 7 files on this page, by an ACL of their own: f0.csv, f1.csv, f2.csv, f3.csv, f4.csv and 2 more." in said


# ------------------------------------------------------------------------------------------- what could not be read

@sample_only
def test_an_acl_that_may_not_be_read_is_never_taken_for_a_closed_one(store, monkeypatch):
    store.put("a.csv")
    store.put("b.csv")
    stub(monkeypatch, store, "AccessDenied", "b.csv")
    found = page(store, "--acl")
    assert by_name(found)["b.csv"]["acl"] is None and found["acl_view"]["not_read"] == ["b.csv"]
    said = text(store, "--acl")
    assert line_of(said, "b.csv").endswith(A.NOT_READ)
    assert "No file whose ACL could be read is open to anyone by an ACL of its own (2 files looked at)." in said
    assert ("Your sign-in may not read the ACL of 1 file, so it may be open too: b.csv. Reading one takes s3:GetObjectAcl, "
            "which no tw-s3 grant gives") in said


@sample_only
def test_when_no_acl_may_be_read_nothing_is_called_closed(store, monkeypatch):
    store.put("a.csv")
    stub(monkeypatch, store, "AccessDenied")
    said = text(store, "--acl")
    assert "is open to anyone" not in said and "may be open too: a.csv" in said
    assert "s3:GetObjectVersionAcl" in text(store, "--acl", "--versions")


@sample_only
def test_another_accounts_file_keeps_its_acl_to_itself(store):
    store.put("theirs.csv")
    store.client.files[(BUCKET, "theirs.csv")][-1].owner = OTHER
    found = page(store, "--acl")
    assert by_name(found)["theirs.csv"]["acl"] is None and found["acl_view"]["not_read"] == ["theirs.csv"]
    assert by_name(found)["theirs.csv"]["other_owner"] is True


@sample_only
def test_a_file_that_goes_away_meanwhile_is_counted(store, monkeypatch):
    store.put("a.csv")
    store.put("b.csv", "public-read")
    stub(monkeypatch, store, "NoSuchKey", "a.csv")
    found = page(store, "--acl")
    assert found["acl_view"]["gone"] == 1 and found["acl_view"]["open_to_anyone"] == ["b.csv"]
    assert "1 file went away while the ACLs were read." in text(store, "--acl")


@sample_only
def test_another_error_is_not_swallowed(store, monkeypatch):
    store.put("a.csv")
    stub(monkeypatch, store, "InternalError")
    code, out, err = tw(store, "--acl")
    assert code != 0 and err and A.FLAG not in out


@sample_only
@pytest.mark.parametrize("code, blocked", [("AccessDenied", None), ("NoSuchPublicAccessBlockConfiguration", False)])
def test_a_block_that_cannot_be_read_is_not_taken_for_one_that_stops_it(store, monkeypatch, code, blocked):
    store.put("a.csv", "public-read")

    def refuse(**kw):
        raise SampleError(code, "made-up refusal")
    monkeypatch.setattr(store.client, "get_public_access_block", refuse)
    assert page(store, "--acl")["acl_view"]["blocked"] is blocked
    said = text(store, "--acl")
    assert f"{A.FLAG}, ACL: anyone can read" in said
    assert ("Whether Block Public Access stops it could not be read." in said) is (blocked is None)


@sample_only
def test_the_block_is_asked_only_when_a_file_is_open(store, monkeypatch):
    store.put("a.csv")
    asked = []
    monkeypatch.setattr(store.client, "get_public_access_block", lambda **kw: asked.append(kw) or {})
    page(store, "--acl")
    assert not asked


# ------------------------------------------------------------------------------------------- the sign-in and the lists

def test_the_file_commands_may_read_an_acl_and_never_change_one():
    allowed = F.FILES_ALLOWED["s3"]
    assert "GetObjectAcl" in allowed and "GetPublicAccessBlock" in allowed
    assert not [op for op in allowed if op.startswith("Put") and ("Acl" in op or "PublicAccessBlock" in op)]


def test_another_accounts_requester_pays_bucket_is_asked_with_the_agreement_and_not_for_its_block():
    calls = []

    class Raw:
        def get_object_acl(self, **kw):
            calls.append(kw)
            return {"Owner": {"ID": "aa" * 32}, "RequestCharged": "requester", "Grants": [
                {"Grantee": {"Type": "Group", "URI": ANYONE}, "Permission": "READ"}]}

        def get_public_access_block(self, **kw):
            raise AssertionError("another account's setting is not ours to read")
    client = F.Agreed(Raw())
    doc = {"files": [{"key": "a.csv", "name": "a.csv"}], "folders": [], "versions": False, "acls_on": None}
    A.add(client, BUCKET, "444455556666", doc, own=False)
    assert calls == [{"Bucket": BUCKET, "Key": "a.csv", "ExpectedBucketOwner": "444455556666", "RequestPayer": "requester"}]
    assert client.charged and doc["acl_view"]["open_to_anyone"] == ["a.csv"] and doc["acl_view"]["blocked"] is None
    assert "Whether Block Public Access stops it could not be read." in "\n".join(A.lines(doc))


def test_a_buckets_own_acl_reads_as_before():
    answer = {"Owner": {"ID": "aa" * 32}, "Grants": [{"Grantee": {"Type": "Group", "URI": ANYONE}, "Permission": "READ"},
                                                     {"Grantee": {"Type": "Group", "URI": ANYONE}, "Permission": "WRITE"}]}
    assert ACL.grants_of(answer)[0]["can"] == ["list", "write"]
    assert ACL.grants_of(answer, A.CAN)[0]["can"] == ["read", "WRITE"]      # a permission a file's ACL does not have, as S3 names it


def test_a_long_acl_names_three_grants_and_counts_the_rest():
    grants = [{"who": f"account {i}", "can": ["read"], "public": False} for i in range(5)]
    assert A.row_words({"grants": grants, "public": False}, None) == (
        "ACL: account 0 can read; account 1 can read; account 2 can read; and 2 more")
