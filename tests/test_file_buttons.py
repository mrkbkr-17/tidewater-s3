"""The Files card's Upload and Download buttons (file_buttons.py).

Offline: sample mode's made-up files stand in for S3, and for a real person's sign-in a hook hands the service the
same stand-in. Every key, token and name here is made up.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import shlex
import threading
from dataclasses import replace
from datetime import datetime, timezone
from urllib.parse import quote

import pytest
from schema_check import against

from tidewater_s3 import file_buttons as B
from tidewater_s3 import files as F
from tidewater_s3 import versions_card as C
from tidewater_s3.grants import Grant
from tidewater_s3.recipe import TAG_OWNER
from tidewater_s3.sample import Sample, SampleError
from tidewater_s3.settings import Settings
from tidewater_s3.web import BucketsTool, S3Service, make_server, openapi_doc

pytestmark = pytest.mark.usefixtures("end_user_services")       # off in the first release

NOW = datetime(2026, 12, 23, 20, 0, tzinfo=timezone.utc)
ACCOUNT = "111122223333"
BUCKET = "crm-prod-use1-k3x9"
DRAWS = {B.DRAWS_HEADER: "files"}
# Two made-up stand-in values, long enough to be found if one ever showed in an answer. Put together here: never real.
SECRET = "-".join(["made", "up", "first", "value"] * 2)
TOKEN = "-".join(["made", "up", "second", "value"] * 3)
DANA = f"arn:aws:sts::{ACCOUNT}:assumed-role/AWSReservedSSO_Work_0123456789abcdef/dana"


SHORT_LIVED = "ASIA" + "EXAMPLE" * 2 + "00"      # the shape of a temporary key's ID; put together here, never a real one
PERMANENT = "AKIA" + "EXAMPLE" * 2 + "00"


def header(key: str = SHORT_LIVED, secret: str = SECRET, token: str = TOKEN, **more) -> dict[str, str]:
    doc = {"access_key_id": key, "secret_access_key": secret, "session_token": token, **more}
    return {**DRAWS, B.SIGN_IN_HEADER: "v1." + base64.urlsafe_b64encode(json.dumps(doc).encode()).decode().rstrip("=")}


@pytest.fixture
def sample(tmp_path):
    B.forget()
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path / "state")
    tool = BucketsTool(sm.settings, sm.aws, sm.state, clock=lambda: NOW.timestamp())
    yield S3Service(tool, open=True, tool_id=sm.settings.plugin_id, openapi_doc=openapi_doc())
    sm.close()


@pytest.fixture
def real(sample):
    """The service as with real AWS, the person's sign-in answered by made-up files."""
    tool = sample.tool
    tool.sample = False
    files = F.SampleFilesAccess(ACCOUNT, [BUCKET], NOW)
    files.arn = DANA
    files.who = lambda: {"arn": files.arn, "account": files.account}
    tool.asked = []

    def person_files(sign_in, region, settings):
        tool.asked.append((sign_in, region))
        return files
    tool.person_files = person_files
    tool._account = lambda: ACCOUNT
    tool.tags = {"ManagedBy": tool.s.managed_by}
    tool._file_tags = lambda name, region: tool.tags
    tool.answers = None         # what the reading behind User self-service says of this sign-in; None: not known
    tool._sign_in_answers = lambda arn, name, ask: tool.answers
    tool.files = files
    return sample


def call(service, method, path, doc=None, headers=None, expected=200, raw=None):
    body = raw if raw is not None else (json.dumps(doc).encode() if doc is not None else b"")
    status, answer = service.handle(method, path, headers or {}, body)
    assert status == expected, (status, answer)
    return answer


def page(service, headers=None, bucket=BUCKET, query="", expected=200):
    return call(service, "GET", f"/v1/pages/buckets/{bucket}/files{query}", headers=headers, expected=expected)


def upload(service, key, data, headers=None, expected="done", **start):
    began = call(service, "POST", B.START, {"bucket": BUCKET, "key": key, "size": len(data), **start}, headers)
    if began["status"] != "started":
        return began
    step = began["part_bytes"]
    for n in range(began["parts"]):
        piece = data[n * step:(n + 1) * step]
        sent = call(service, "PUT", f"{B.PART}?bucket={BUCKET}&key={quote(began['key'])}&upload={quote(began['upload'])}"
                                    f"&part={n + 1}", headers=headers, raw=piece)
        assert sent == {"status": "sent", "part": n + 1, "bytes": len(piece),
                        "sha256": base64.b64encode(hashlib.sha256(piece).digest()).decode()}
    done = call(service, "POST", B.FINISH, {"bucket": BUCKET, "key": began["key"], "upload": began["upload"],
                                            "size": len(data), "replace": began["replace"]}, headers)
    assert done["status"] == expected, done
    return done


def names(doc):
    return [r["key"] for r in doc["rows"] if r.get("file")]


# ------------------------------------------------------------------ an older console sees what it saw

def test_a_console_that_does_not_say_it_draws_files_gets_the_old_card(sample, real):
    assert page(sample)["kind"] == "detail"                       # commands, as before
    assert page(sample, {B.DRAWS_HEADER: "boards, charts"})["kind"] == "detail"
    assert page(sample, header() | {B.DRAWS_HEADER: ""})["kind"] == "detail"   # a sign-in alone turns nothing on


def test_sample_mode_without_the_header_is_the_old_list(sample):
    doc = page(sample)
    assert doc["kind"] == "list" and doc["example"] is True and not any("file" in r for r in doc["rows"])


# ------------------------------------------------------------------ one file's versions

def follow(service, row, headers=DRAWS, expected=200):
    return page(service, headers, query="?" + row["open"].partition("?")[2], expected=expected)


def row(doc, key):
    return next(r for r in doc["rows"] if r["key"] == key)


def restore_box(doc):
    (box,) = doc["commands"]["facts"]
    assert box["copy"] is True and box["label"] == "Bring back the newest earlier version"
    return shlex.split(box["value"])


def test_a_files_row_opens_its_versions_with_the_command_that_brings_one_back(sample):
    upload(sample, "reports/a b.csv", b"one")
    upload(sample, "reports/a b.csv", b"three", if_exists="replace")
    folder = page(sample, DRAWS, query="?prefix=reports/")
    doc = follow(sample, row(folder, "reports/a b.csv"))
    assert against(json.loads(json.dumps(doc)), "pages/bucket-files.json") == []
    assert doc["title"] == "Versions of a b.csv" and doc["example"] is True and "upload" not in doc and "download" not in doc
    newest, before = [r for r in doc["rows"] if r.get("file")]
    assert newest["status"] == F.size_words(5) and "the file as it is now" in newest["details"] and before["status"] == F.size_words(3)
    assert restore_box(doc) == ["tw-s3", "restore", "--profile", "tidewater", BUCKET, "reports/a b.csv", before["key"][2:]]
    back = follow(sample, row(doc, "folder"))
    assert back["prefix"] == "reports/" and names(back) == names(folder)


def test_a_folder_in_the_files_place_is_that_folder(sample):
    # What a console's line above the list does: it changes prefix and leaves the rest of the address.
    assert page(sample, DRAWS, query="?prefix=reports/&versions=1")["prefix"] == "reports/"
    assert "README.txt" in names(page(sample, DRAWS, query="?prefix=&versions=1"))


def test_the_sample_has_a_file_with_an_earlier_version(sample):
    doc = follow(sample, row(page(sample, DRAWS, query="?prefix=reports/"), F.SAMPLE_CHANGED))
    assert len([r for r in doc["rows"] if r.get("file")]) == 2 and restore_box(doc)[-2:] == [F.SAMPLE_CHANGED, "c0a"]


def test_versions_come_a_page_at_a_time(sample, monkeypatch):
    monkeypatch.setattr(C, "PAGE", 2)
    for n in range(5):
        upload(sample, "many.txt", b"x" * (n + 1), if_exists="replace")
    doc, seen, pages = follow(sample, row(page(sample, DRAWS), "many.txt")), [], 0
    while True:
        pages += 1
        seen += [r["key"] for r in doc["rows"] if r.get("file")]
        assert bool(doc["commands"]["facts"]) == (pages == 1)
        nxt = [r for r in doc["rows"] if r["key"] == "next"]
        if not nxt:
            break
        doc = follow(sample, nxt[0])
    assert pages == 3 and len(seen) == len(set(seen)) == 5
    assert "no earlier version" not in doc["line"]


def test_a_deleted_file_and_one_with_no_earlier_version(sample):
    upload(sample, "once.txt", b"x")
    doc = follow(sample, row(page(sample, DRAWS), "once.txt"))
    assert doc["commands"]["facts"] == [] and doc["line"].endswith("There is no earlier version to bring back.")
    sample.tool._sample_files[BUCKET].files.delete_object(Bucket=BUCKET, Key="once.txt")
    gone = page(sample, DRAWS, query="?prefix=once.txt&versions=1")
    assert gone["rows"][0]["status"] == "delete marker" and "deleted now" in gone["rows"][0]["details"]
    assert F.MARKER_LISTED in gone["line"] and restore_box(gone)[-1] == doc["rows"][0]["key"][2:]


def test_versions_are_read_on_the_persons_own_sign_in_only(real):
    ask = "?prefix=README.txt&versions=1"
    need = page(real, DRAWS, query=ask)
    assert need["sign_in"]["state"] == "needed" and need["rows"] == [] and real.tool.asked == []
    doc = page(real, header(), query=ask)
    assert doc["sign_in"]["state"] == "signed-in" and "example" not in doc and SECRET not in json.dumps(doc)

    def refused(**kw):
        raise SampleError("AccessDenied", "not authorized to perform: s3:ListBucketVersions")
    real.tool.files.files.list_object_versions = refused
    assert "may not list this file's versions" in page(real, header(), query=ask, expected=403)["message"]


def test_no_versions_where_s3_keeps_none():
    assert not C.opens("data--use1-az4--x-s3", "a.txt") and not C.opens(BUCKET, "reports/") and C.opens(BUCKET, "a.txt")


# ------------------------------------------------------------------ sample mode: the whole card with made-up files

def test_the_sample_page_has_the_buttons(sample):
    doc = page(sample, DRAWS)
    assert doc["kind"] == "files" and doc["example"] is True and doc["sign_in"]["state"] == "example"
    assert "README.txt" in names(doc) and doc["upload"]["on"] is True
    assert doc["upload"]["part_bytes"] == B.PART_BYTES and doc["download"]["address"] == B.DOWNLOAD
    assert doc["commands"]["label"] == "Use commands instead" and all(f["copy"] for f in doc["commands"]["facts"])
    assert [c["name"] for c in doc["drive"]["computers"]] == ["Windows", "Mac", "Linux"] and "url" not in json.dumps(doc["drive"])
    assert "pass through" in doc["note"]                 # never a claim that files do not pass through the service
    folder = page(sample, DRAWS, query="?prefix=reports/")
    assert folder["prefix"] == "reports/" and "reports/2026-11.csv" in names(folder)


def test_a_file_says_when_it_was_changed_in_a_field_of_its_own(sample):
    doc = page(sample, DRAWS)
    assert against(json.loads(json.dumps(doc)), "pages/bucket-files.json") == []
    row = next(r for r in doc["rows"] if r["key"] == "README.txt")
    assert datetime.fromisoformat(row["changed"].replace("Z", "+00:00")) <= NOW and "details" not in row
    assert not any("changed" in r for r in doc["rows"] if not r.get("file"))        # folders, first and next page
    upload(sample, "new.txt", b"hello")
    assert next(r for r in page(sample, DRAWS)["rows"] if r["key"] == "new.txt")["changed"] == "2026-12-23T20:00:00Z"
    old = next(r for r in page(sample)["rows"] if r["key"] == "README.txt")          # an older console: as it was
    assert "changed" not in old and old["details"].startswith("Standard; modified ")


def test_under_a_name_stands_only_what_is_out_of_the_ordinary(sample, monkeypatch):
    real_list = F.list_files

    def odd(*a, **k):
        doc = real_list(*a, **k)
        one = doc["files"][0]
        doc["files"] = [{**one, "key": "cold", "storage_class": "GLACIER", "archive": {"state": "archived"}},
                        {**one, "key": "undated", "storage_class": "STANDARD", "modified": ""},
                        {**one, "key": "plain", "storage_class": None}]
        return doc
    monkeypatch.setattr(F, "list_files", odd)
    rows = {r["key"]: r for r in page(sample, DRAWS)["rows"]}
    assert rows["cold"]["details"] == "Glacier Flexible Retrieval; archived, must be restored before it can be read"
    assert rows["cold"]["changed"] and rows["plain"]["changed"] and "details" not in rows["plain"]
    assert rows["undated"]["details"] == "no date given" and "changed" not in rows["undated"]


def test_a_sample_upload_shows_in_the_list_and_a_download_says_example(sample):
    done = upload(sample, "notes/new.txt", b"hello", content_type="text/plain")
    assert done["bytes"] == 5 and done["replaced"] is False and done["message"] == "Uploaded"
    assert "notes/new.txt" in names(page(sample, DRAWS, query="?prefix=notes/"))
    got = call(sample, "POST", B.DOWNLOAD, {"bucket": BUCKET, "key": "notes/new.txt"})
    assert got["status"] == "example" and got["bytes"] == 5 and "url" not in got


def test_a_name_that_is_there_is_asked_about(sample):
    asked = call(sample, "POST", B.START, {"bucket": BUCKET, "key": "README.txt", "size": 3})
    assert asked["status"] == "exists" and asked["message"] == "README.txt is already in this bucket"
    assert [c["key"] for c in asked["choices"]] == ["replace", "keep-both", "skip"]
    assert asked["choices"][0]["what"] == "Replacing it keeps the old one as an earlier version, so you can go back."
    assert [c["label"] for c in asked["choices"]] == ["Replace it", "Keep both", "Skip"]
    assert asked["choices"][2]["after"] == "Skipped. Nothing was uploaded."
    deeper = call(sample, "POST", B.START, {"bucket": BUCKET, "key": "reports/2026-11.csv", "size": 3})
    assert deeper["message"] == "2026-11.csv is already in reports/"
    assert "README (2).txt" in asked["choices"][1]["what"]
    both = upload(sample, "README.txt", b"new", if_exists="keep-both")
    assert both["key"] == "README (2).txt" and both["replaced"] is False and both["message"] == "Uploaded as README (2).txt"
    again = call(sample, "POST", B.START, {"bucket": BUCKET, "key": "README.txt", "size": 3})
    assert "README (3).txt" in again["choices"][1]["what"]
    over = upload(sample, "README.txt", b"new", if_exists="replace")
    assert over["key"] == "README.txt" and over["replaced"] is True and over["version_id"]
    assert over["message"] == "Replaced. The earlier version is kept."
    new = upload(sample, "was-not-there.txt", b"new", if_exists="replace")
    assert new["replaced"] is False and new["message"] == "Uploaded"


@pytest.mark.parametrize("status,words", [("Suspended", "for good"), ("", "for good"), ("Enabled", "earlier version")])
def test_replace_says_what_happens_to_the_old_file(sample, status, words):
    B._sample_access(sample.tool, BUCKET).files.versioning[BUCKET] = status
    asked = call(sample, "POST", B.START, {"bucket": BUCKET, "key": "README.txt", "size": 3})
    assert words in asked["choices"][0]["what"]


def test_other_name():
    assert B.other_name("a/b.tar.gz", 2) == "a/b.tar (2).gz"
    assert B.other_name("notes", 3) == "notes (3)" and B.other_name(".env", 2) == ".env (2)"


def test_a_file_in_several_pieces(sample, monkeypatch):
    monkeypatch.setattr(B, "PART_BYTES", 4)
    monkeypatch.setattr(F.SampleFiles, "PART_FLOOR", 1)
    data = b"0123456789"
    assert upload(sample, "big.bin", data)["bytes"] == 10
    files = B._sample_access(sample.tool, BUCKET).files
    assert files.get_object(Bucket=BUCKET, Key="big.bin")["Body"].read() == data


def test_a_file_that_did_not_all_arrive_is_not_saved_and_its_pieces_are_cleared(sample, monkeypatch):
    monkeypatch.setattr(B, "PART_BYTES", 4)
    monkeypatch.setattr(F.SampleFiles, "PART_FLOOR", 1)
    began = call(sample, "POST", B.START, {"bucket": BUCKET, "key": "cut.bin", "size": 10})
    at = f"{B.PART}?bucket={BUCKET}&key=cut.bin&upload={quote(began['upload'])}"
    call(sample, "PUT", at + "&part=1", raw=b"0123")
    call(sample, "PUT", at + "&part=3", raw=b"89")           # the second piece never came
    body = {"bucket": BUCKET, "key": "cut.bin", "upload": began["upload"], "size": 10}
    refused = call(sample, "POST", B.FINISH, body, expected=409)
    assert "6 of 10 bytes" in refused["message"] and "nothing was saved" in refused["message"]
    files = B._sample_access(sample.tool, BUCKET).files
    assert began["upload"] not in files._started and "cut.bin" not in names(page(sample, DRAWS))
    call(sample, "POST", B.FINISH, body, expected=409)       # the upload is gone: said plainly, not a failure


def test_a_piece_that_arrived_changed_is_refused(sample):
    began = call(sample, "POST", B.START, {"bucket": BUCKET, "key": "x.bin", "size": 3})
    at = f"{B.PART}?bucket={BUCKET}&key=x.bin&upload={quote(began['upload'])}&part=1"
    refused = call(sample, "PUT", at, headers={B.PART_SUM_HEADER: "AAAA"}, raw=b"abc", expected=400)
    assert "did not arrive as it was sent" in refused["message"]
    good = base64.b64encode(hashlib.sha256(b"abc").digest()).decode()
    call(sample, "PUT", at, headers={B.PART_SUM_HEADER: good}, raw=b"abc")
    call(sample, "PUT", at, raw=b"", expected=400)
    call(sample, "PUT", at.replace("part=1", "part=0"), raw=b"abc", expected=400)
    call(sample, "POST", at, raw=b"abc", expected=405)


def test_stop_clears_the_pieces(sample):
    began = call(sample, "POST", B.START, {"bucket": BUCKET, "key": "stopped.bin", "size": 3})
    files = B._sample_access(sample.tool, BUCKET).files
    assert began["upload"] in files._started
    stopped = call(sample, "POST", B.STOP, {"bucket": BUCKET, "key": "stopped.bin", "upload": began["upload"]})
    assert stopped["cleared"] is True and stopped["message"] == "Stopped. Nothing of that file is left in the bucket."
    assert began["upload"] not in files._started
    assert call(sample, "POST", B.STOP, {"bucket": BUCKET, "key": "stopped.bin", "upload": began["upload"]})["cleared"]


def test_a_file_that_appears_while_the_pieces_travel_is_not_written_over(sample):
    began = call(sample, "POST", B.START, {"bucket": BUCKET, "key": "race.txt", "size": 3})
    at = f"{B.PART}?bucket={BUCKET}&key=race.txt&upload={quote(began['upload'])}&part=1"
    call(sample, "PUT", at, raw=b"abc")
    B._sample_access(sample.tool, BUCKET).files.put_object(Bucket=BUCKET, Key="race.txt", Body=b"someone else's")
    body = {"bucket": BUCKET, "key": "race.txt", "upload": began["upload"], "size": 3}
    asked = call(sample, "POST", B.FINISH, body)
    assert asked["status"] == "exists" and asked["upload"] == began["upload"]
    assert [c["key"] for c in asked["choices"]] == ["replace", "skip"]
    assert call(sample, "POST", B.FINISH, {**body, "replace": True})["status"] == "done"


def test_an_empty_file(sample):
    done = call(sample, "POST", B.START, {"bucket": BUCKET, "key": "empty.txt", "size": 0})
    assert done["status"] == "done" and done["bytes"] == 0
    assert call(sample, "POST", B.START, {"bucket": BUCKET, "key": "empty.txt", "size": 0})["status"] == "exists"


@pytest.mark.parametrize("doc", [
    {"bucket": BUCKET, "key": "", "size": 1}, {"bucket": BUCKET, "key": "folder/", "size": 1},
    {"bucket": BUCKET, "key": "/a", "size": 1}, {"bucket": BUCKET, "key": "a", "size": -1},
    {"bucket": BUCKET, "key": "a", "size": True}, {"bucket": BUCKET, "key": "a", "size": B.MAX_BYTES + 1},
    {"bucket": BUCKET, "key": "a", "size": 1, "if_exists": "skip"}, {"bucket": BUCKET, "key": "k" * 1025, "size": 1},
    {"bucket": BUCKET, "key": 7, "size": 1}, {"bucket": "Not A Bucket", "key": "a", "size": 1}])
def test_what_start_refuses(sample, doc):
    call(sample, "POST", B.START, doc, expected=400)


def test_unknown_addresses_and_methods(sample):
    call(sample, "GET", B.DOWNLOAD, expected=405)
    call(sample, "POST", "/v1/files/delete", {}, expected=404)
    call(sample, "POST", B.DOWNLOAD, raw=b"not json", expected=400)
    call(sample, "POST", B.DOWNLOAD, {"bucket": BUCKET, "key": "no/such.txt"}, expected=404)


# ------------------------------------------------------------------ a real person's sign-in

def test_no_sign_in_yet(real):
    doc = page(real, DRAWS)
    assert doc["kind"] == "files" and doc["sign_in"] == {"state": "needed", "title": "One press in AWS opens your files",
                                                        "label": "Go to AWS", "line": B.FIRST_WORDS}
    assert doc["rows"] == [] and doc["upload"]["on"] is False and "example" not in doc
    assert doc["commands"]["facts"]                    # the commands stay
    refused = call(real, "POST", B.DOWNLOAD, {"bucket": BUCKET, "key": "README.txt"}, DRAWS, expected=403)
    assert refused["error"] == "aws-sign-in" and not real.tool.asked


def test_signed_in_lists_downloads_and_uploads(real):
    doc = page(real, header(), query="?region=us-east-1")
    assert doc["sign_in"] == {"state": "signed-in", "line": "Signed in to AWS as dana"}
    assert "README.txt" in names(doc) and doc["upload"]["on"] is True
    sign_in, region = real.tool.asked[0]
    assert (sign_in.secret_access_key, sign_in.session_token, region) == (SECRET, TOKEN, "us-east-1")
    assert SECRET not in repr(sign_in) and TOKEN not in repr(sign_in)
    got = call(real, "POST", B.DOWNLOAD, {"bucket": BUCKET, "key": "README.txt", "region": "us-east-1"}, header())
    assert got["status"] == "ready" and got["url"].startswith("https://") and got["seconds"] == 60
    assert got["message"] == "README.txt downloads to your computer, straight from S3"
    assert upload(real, "notes/up.txt", b"abc", header())["status"] == "done"
    assert "notes/up.txt" in names(page(real, header(), query="?prefix=notes/"))


def test_a_real_link_saves_the_file_and_lasts_a_minute():
    import boto3
    from botocore.config import Config
    raw = boto3.client("s3", region_name="eu-west-1", aws_access_key_id=SHORT_LIVED,
                       aws_secret_access_key="made-up", aws_session_token="made-up",
                       config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}))
    from tidewater_toolkit.aws import allow_list
    client = F.FilesClient(raw, "s3", allow_list(F.FILES_ALLOWED)["s3"])
    url = client.presigned_get(BUCKET, "reports/été 1.csv", B.LINK_SECONDS, ACCOUNT, attachment="été 1.csv")
    assert f"https://{BUCKET}.s3.eu-west-1.amazonaws.com/reports/" in url and "X-Amz-Expires=60" in url
    assert "response-content-disposition=attachment%3B%20filename%2A%3DUTF-8%27%27%25C3%25A9t%25C3%25A9%25201.csv" in url


@pytest.mark.parametrize("value,status", [
    ("v1.!!!", 400), ("v2.abcd", 400), ("v1." + base64.urlsafe_b64encode(b"[1]").decode(), 400), ("x" * 20000, 400)])
def test_a_sign_in_that_cannot_be_read(real, value, status):
    refused = page(real, {**DRAWS, B.SIGN_IN_HEADER: value}, expected=status)
    assert value[:40] not in json.dumps(refused) and not real.tool.asked


def test_a_permanent_key_is_never_taken(real):
    for sent in (header(key=PERMANENT), header(token="")):
        refused = call(real, "POST", B.DOWNLOAD, {"bucket": BUCKET, "key": "README.txt"}, sent, expected=403)
        assert "never a permanent access key" in refused["message"] and not real.tool.asked


def test_a_sign_in_that_has_ended(real):
    old = header(expires="2026-12-23T19:00:00Z")
    doc = page(real, old)
    assert doc["sign_in"]["state"] == "needed" and doc["sign_in"]["line"] == B.ENDED_WORDS and doc["rows"] == []
    assert doc["sign_in"]["title"] == "Sign in to AWS to see your files" and "region" not in doc
    refused = call(real, "POST", B.START, {"bucket": BUCKET, "key": "a.txt", "size": 1}, old, expected=403)
    assert refused["error"] == "aws-sign-in" and not real.tool.asked
    assert page(real, header(expires="2026-12-23T21:00:00+00:00"))["sign_in"]["state"] == "signed-in"

    def ended(**kw):
        from tidewater_s3.sample import SampleError
        raise SampleError("ExpiredToken", "The provided token has expired.")
    real.tool.files.files.head_object = ended           # AWS says so in the middle of a call
    refused = call(real, "POST", B.DOWNLOAD, {"bucket": BUCKET, "key": "README.txt"}, header(), expected=403)
    assert refused["error"] == "aws-sign-in" and refused["message"] == B.ENDED_WORDS


def test_the_tools_own_role_and_another_account_are_refused(real):
    real.tool.files.arn = f"arn:aws:sts::{ACCOUNT}:assumed-role/{real.tool.s.role_name}/session"
    refused = call(real, "POST", B.DOWNLOAD, {"bucket": BUCKET, "key": "README.txt"}, header(), expected=403)
    assert "Tidewater's own roles" in refused["message"]
    B.forget()
    real.tool.files.arn, real.tool.files.account = DANA.replace(ACCOUNT, "444455556666"), "444455556666"
    refused = call(real, "POST", B.DOWNLOAD, {"bucket": BUCKET, "key": "README.txt"}, header(), expected=403)
    assert "another AWS account" in refused["message"]


def test_a_sign_in_of_another_person_is_never_used(real, monkeypatch):
    """Whose it is counts on every call, also when who the sign-in is was kept from the call before."""
    doc = {"bucket": BUCKET, "key": "README.txt"}
    assert call(real, "POST", B.DOWNLOAD, doc, header())["status"] == "ready"
    says = ["Dana"]
    monkeypatch.setattr(type(real), "_files_person", lambda self, headers: B.signed(says[0], True))
    assert call(real, "POST", B.DOWNLOAD, doc, header())["status"] == "ready"         # capitals aside
    says[0] = "sam"
    for path in (B.START, B.FINISH, B.STOP, B.DOWNLOAD):
        sent = {**doc, "size": 3, "upload": "u"} if path in (B.FINISH, B.STOP) else {**doc, "size": 3}
        assert call(real, "POST", path, sent, header(), expected=403)["message"] == B.SOMEBODY_ELSE
    assert call(real, "PUT", f"{B.PART}?bucket={BUCKET}&key=a&upload=u&part=1", headers=header(), raw=b"a", expected=403)["message"] == B.SOMEBODY_ELSE
    assert page(real, header(), expected=403)["message"] == B.SOMEBODY_ELSE


def test_who_signed_in_is_asked_once_per_sign_in_not_per_call(real):
    asked = []
    who = real.tool.files.who
    real.tool.files.who = lambda: asked.append(1) or who()
    for _ in range(3):
        page(real, header())
    assert len(asked) == 1
    page(real, header(token=TOKEN + "-another"))
    assert len(asked) == 2
    assert all(SECRET not in k and TOKEN not in k for k in B._WHO)          # kept under a checksum, never the key


def test_one_persons_sign_in_is_not_used_for_the_next_request(real):
    page(real, header())
    assert page(real, DRAWS)["sign_in"]["state"] == "needed"
    call(real, "POST", B.DOWNLOAD, {"bucket": BUCKET, "key": "README.txt"}, DRAWS, expected=403)


def test_no_answer_holds_the_sign_in(real):
    def loud(sign_in, region, settings):
        raise B.HttpError(400, f"trouble with {sign_in.secret_access_key} and {sign_in.session_token}")
    real.tool.person_files = loud
    sent = header()
    refused = call(real, "POST", B.DOWNLOAD, {"bucket": BUCKET, "key": "README.txt"}, sent, expected=400)
    text = json.dumps(refused)
    assert SECRET not in text and TOKEN not in text and sent[B.SIGN_IN_HEADER] not in text


def test_access_denied_is_said_plainly_and_never_as_the_tools_sign_in(real):
    def denied(**kw):
        from tidewater_s3.sample import SampleError
        raise SampleError("AccessDenied", "Access Denied")
    real.tool.files.files.create_multipart_upload = denied
    refused = call(real, "POST", B.START, {"bucket": BUCKET, "key": "a.txt", "size": 1}, header(), expected=403)
    assert refused["message"].startswith(f"Your AWS sign-in may not upload files in {BUCKET}.")


def test_a_bucket_the_tool_does_not_manage_opens_too(real):
    real.tool.tags = {}
    assert "README.txt" in names(page(real, header()))
    assert upload(real, "a.txt", b"a", header())["status"] == "done"
    assert call(real, "POST", B.DOWNLOAD, {"bucket": BUCKET, "key": "README.txt"}, header())["status"] == "ready"


# ------------------------------------------------------------------ what AWS does not open

def refusing(code, *calls, only=lambda kw: True):
    """These calls of the made-up S3 answer code, as AWS does for a sign-in that may not."""
    from tidewater_s3.sample import SampleError

    def patch(real):
        for name in calls:
            was = getattr(real.tool.files.files, name)

            def answer(was=was, **kw):
                if only(kw):
                    raise SampleError(code, code)
                return was(**kw)
            setattr(real.tool.files.files, name, answer)
    return patch


def test_no_such_bucket_and_one_they_cannot_reach_are_the_same_answer(real, sample):
    real.tool.tags = {"ManagedBy": "x", TAG_OWNER: "sam"}
    refusing("AccessDenied", "list_objects_v2", "head_object", "create_multipart_upload")(real)
    calls = ((B.START, {"key": "a.txt", "size": 1}), (B.DOWNLOAD, {"key": "README.txt"}))

    def said():
        docs = [page(real, header(), query=q) for q in ("", "?prefix=", "?prefix=reports/")]
        docs += [call(real, "POST", p, {"bucket": BUCKET, **d, **r}, header(), expected=403) for p, d in calls for r in ({}, {"region": "us-east-1"})]
        for d in docs:          # the numbers of AWS's own answers, for a support case
            d.pop("support", None), d.pop("details", None)
        return json.dumps(docs)
    cannot = said()
    refusing("NoSuchBucket", "head_bucket", "list_objects_v2", "create_multipart_upload")(real)
    refusing("404", "head_object")(real)
    assert said() == cannot
    assert "sam" not in cannot and "region" not in cannot and "us-east-1" not in cannot
    doc = page(real, header())
    assert doc["closed"] == {"reason": "bucket", "title": "This bucket didn't open", "line": B.NO_BUCKET_WORDS}
    assert doc["sign_in"]["state"] == "signed-in" and doc["rows"] == [] and "upload" not in doc and "download" not in doc
    assert against(json.loads(json.dumps(doc)), "pages/bucket-files.json") == []


def test_the_sample_says_a_bucket_did_not_open(sample):
    doc = page(sample, DRAWS, bucket="no-such-bucket-here")
    assert doc["closed"]["reason"] == "bucket" and doc["example"] is True
    assert against(json.loads(json.dumps(doc)), "pages/bucket-files.json") == []


def in_reports(kw):
    return not kw.get("Prefix", "").startswith("reports/")


def test_a_bucket_limited_to_one_folder_opens_there(real):
    real.tool.tags = {TAG_OWNER: "sam", **grant_tags(Grant.parse(f"person:{ACCOUNT}:dana", "read-write", "reports"))}
    refusing("AccessDenied", "list_objects_v2", only=in_reports)(real)
    doc = page(real, header())
    assert doc["prefix"] == "reports/" and doc["upload"]["on"] is True and "closed" not in doc
    for query in ("?prefix=", "?prefix=other/"):        # a folder that is named is taken as it is, also the first level
        doc = page(real, header(), query=query)
        assert doc["closed"] == {"reason": "folder", "title": "Your AWS access doesn't reach this folder", "folder": "reports/", "label": "Open reports/",
                                 "line": "You can use the folder reports/ in this bucket. For more, ask the owner, sam."}
        assert "region" not in doc and against(json.loads(json.dumps(doc)), "pages/bucket-files.json") == []


def test_a_closed_folder_in_a_bucket_that_opens(real):
    refusing("AccessDenied", "list_objects_v2", only=lambda kw: kw.get("Prefix"))(real)
    doc = page(real, header(), query="?prefix=reports/")
    assert doc["closed"] == {"reason": "folder", "title": B.NO_FOLDER_TITLE, "line": "For access to it, ask the bucket's owner."}


def said_of(**caps):
    """The reading's answers: yes, no or unsure for each, with a folder."""
    none = {"answer": "no", "folder": None, "pattern": None}
    return {c: {**none, **caps.get(c, {})} for c in ("list", "read", "add", "delete", "settings")}


YES = {"answer": "yes"}


def test_the_reading_says_where_they_may_add(real):
    real.tool.answers = said_of(list=YES, read=YES)
    off = page(real, header())["upload"]
    assert (off["on"], off["reason"], off["line"], off["badge"]) == (False, "aws-access", "Your role can't add files here.", "You can read, not add")
    real.tool.answers = said_of(list=YES, read=YES, add={**YES, "folder": "uploads/"})
    off = page(real, header())["upload"]
    assert (off["reason"], off["folders"], off["badge"]) == ("folder", ["uploads/"], "You can read, not add here")
    assert page(real, header(), query="?prefix=uploads/x/")["upload"]["on"] is True
    for add in ({"answer": "unsure"}, {**YES, "pattern": "a*"}):          # unknown stays on
        real.tool.answers = said_of(list=YES, read=YES, add=add)
        assert page(real, header())["upload"]["on"] is True
    # Either of the two saying yes is enough.
    real.tool.answers = said_of(list=YES, read=YES, add=YES)
    real.tool.tags = grant_tags(Grant.parse(f"person:{ACCOUNT}:dana", "read"))
    assert page(real, header())["upload"]["on"] is True
    real.tool.answers = said_of(list=YES, read=YES)
    real.tool.tags = grant_tags(Grant.parse(f"person:{ACCOUNT}:dana", "write"))
    assert page(real, header())["upload"]["on"] is True


# ------------------------------------------------------------------ someone who may only read

def grant_tags(*grants):
    return {g.sid: g.value for g in grants}


def test_someone_who_may_only_read_sees_upload_off_and_whom_to_ask(real):
    real.tool.tags = {**real.tool.tags, TAG_OWNER: "sam", **grant_tags(Grant.parse(f"person:{ACCOUNT}:dana", "read"))}
    doc = page(real, header())
    assert doc["upload"]["on"] is False
    assert doc["upload"]["line"] == "To upload here, ask the owner, sam, for Read/write."
    assert doc["upload"]["badge"] == "You can read, not add"
    assert "README.txt" in names(doc)                       # reading and Download stay


def test_write_access_in_one_folder_only(real):
    real.tool.tags = {**real.tool.tags, **grant_tags(Grant.parse(f"person:{ACCOUNT}:dana", "read"),
                                                     Grant.parse(f"person:{ACCOUNT}:dana", "write", "reports"))}
    top = page(real, header())
    assert top["upload"]["on"] is False and top["upload"]["line"] == "You can add files only in reports/."
    assert (top["upload"]["reason"], top["upload"]["folders"], top["upload"]["badge"]) == ("folder", ["reports/"], B.NOT_HERE_BADGE)
    assert page(real, header(), query="?prefix=reports/archive/")["upload"]["on"] is True


@pytest.mark.parametrize("principal,mode,want", [
    (f"person:{ACCOUNT}:dana", "read-write", True), (f"person:{ACCOUNT}:dana", "admin", True),
    (f"person:{ACCOUNT}:someone-else", "read", None),
    (f"arn:aws:iam::{ACCOUNT}:role/aws-reserved/sso.amazonaws.com/AWSReservedSSO_Work_0123456789abcdef", "read", False),
    (f"arn:aws:iam::{ACCOUNT}:role/Other", "read", None), (ACCOUNT, "write", True),
    (f"group:{ACCOUNT}:0123456789-abcdef01:Work", "read", False), (f"group:{ACCOUNT}:0123456789-abcdef01:Other", "write", None)])
def test_write_access(principal, mode, want):
    assert B.write_access([Grant.parse(principal, mode)], DANA, "")[0] is want


def test_no_grant_names_the_person_so_aws_decides(real):
    upload = page(real, header())["upload"]
    assert upload["on"] is True and "reason" not in upload


# ------------------------------------------------------------------ why Upload is off, for the console (upload.reason)

ROLE = f"arn:aws:iam::{ACCOUNT}:role/aws-reserved/sso.amazonaws.com/AWSReservedSSO_Work_0123456789abcdef"
WORK, OTHER = (f"group:{ACCOUNT}:0123456789-abcdef01:{name}" for name in ("Work", "Other"))
PERSON = f"person:{ACCOUNT}:dana"


@pytest.mark.parametrize("grants,want", [
    ([(ROLE, "read")], "aws-access"),                                       # the role signed in with is named
    ([(WORK, "read")], "aws-access"),                                       # or its group
    ([(ROLE, "write", "reports")], "folder"),                               # it may write, in another folder only
    ([(PERSON, "read")], "bucket"),                                         # the person is named: the same in every role
    ([(ACCOUNT, "read")], "bucket"),                                        # the whole account too
    ([(PERSON, "read"), (OTHER, "read")], "bucket"),                        # another role gives no more
    ([(PERSON, "read"), (OTHER, "write", "reports")], "bucket"),            # or only in another folder
    ([(PERSON, "read"), (f"arn:aws:iam::{ACCOUNT}:role/Job", "write")], "bucket"),      # no role a person signs in with
    ([(PERSON, "read"), (OTHER, "write")], "aws-access")])                  # another role may write here
def test_the_reason_upload_is_off_by_the_buckets_access_list(real, grants, want):
    real.tool.tags = {**real.tool.tags, **grant_tags(*(Grant.parse(*g) for g in grants))}
    doc = page(real, header(), query="?prefix=")
    assert doc["upload"]["on"] is False and doc["upload"]["reason"] == want
    assert (doc["upload"]["badge"] == B.READ_ONLY_BADGE) is (want != "folder")
    assert against(json.loads(json.dumps(doc)), "pages/bucket-files.json") == []


def test_the_reason_is_not_known_before_signing_in_to_aws(real):
    doc = page(real, DRAWS)
    assert doc["sign_in"]["state"] == "needed" and doc["upload"]["reason"] == "unknown"
    assert against(json.loads(json.dumps(doc)), "pages/bucket-files.json") == []


def test_the_reasons_are_the_same_in_the_schema_and_the_guide(sample):
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    schema = (root / "tests/later_schemas/pages/bucket-files.json").read_text(encoding="utf-8")
    listed = json.loads(schema)["anyOf"][2]["properties"]["upload"]["properties"]["reason"]["enum"]
    assert tuple(listed) == B.OFF_REASONS
    assert "reason" not in page(sample, DRAWS)["upload"]


# ------------------------------------------------------------------ how many run at once

def begin(service, key, headers=None, expected=200):
    return call(service, "POST", B.START, {"bucket": BUCKET, "key": key, "size": 3}, headers, expected)


def piece(service, key, began, headers=None, expected=200):
    return call(service, "PUT", f"{B.PART}?bucket={BUCKET}&key={key}&upload={quote(began['upload'])}&part=1", headers=headers,
                raw=b"abc", expected=expected)


def test_a_person_has_so_many_uploads_at_once_and_the_next_waits(sample):
    assert page(sample, DRAWS)["upload"]["at_once"] == B.AT_ONCE == 3
    began = [begin(sample, f"{n}.bin") for n in range(3)]
    full = begin(sample, "next.bin", expected=429)
    assert full["error"] == "uploads-full" and full["message"].startswith("3 of your files are uploading already.")
    assert not any(u["key"] == "next.bin" for u in B._sample_access(sample.tool, BUCKET).files._started.values())   # nothing begun at S3
    piece(sample, "0.bin", began[0])                                                # those that run go on
    call(sample, "POST", B.FINISH, {"bucket": BUCKET, "key": "0.bin", "upload": began[0]["upload"], "size": 3})
    begin(sample, "next.bin")                                                       # one done: one more
    begin(sample, "last.bin", expected=429)
    call(sample, "POST", B.STOP, {"bucket": BUCKET, "key": "1.bin", "upload": began[1]["upload"]})
    begin(sample, "last.bin")                                                       # one stopped: one more
    call(sample, "POST", B.START, {"bucket": BUCKET, "key": "empty.bin", "size": 0})     # an empty file has no pieces


def test_everybody_together_and_each_person_apart(real, monkeypatch):
    monkeypatch.setattr(B, "AT_ONCE_ALL", 4)
    for n in range(3):
        begin(real, f"{n}.bin", header())
    begin(real, "more.bin", header(), expected=429)
    B._WHO.clear()
    real.tool.files.arn = DANA.replace("/dana", "/sam")
    begin(real, "sam.bin", header(token=TOKEN + "-sam"))
    full = begin(real, "sam-2.bin", header(token=TOKEN + "-sam"), expected=429)
    assert full["message"].startswith("Many files are uploading through Tidewater")


def test_an_upload_left_alone_stops_counting_and_a_failed_start_never_did(sample, monkeypatch):
    now = [NOW.timestamp()]
    sample.tool.clock = lambda: now[0]
    began = [begin(sample, f"{n}.bin") for n in range(3)]
    now[0] += B.IDLE_SECONDS + 1
    piece(sample, "0.bin", began[0])            # not cut off: it counts again
    begin(sample, "a.bin")
    begin(sample, "b.bin")
    piece(sample, "1.bin", began[1], expected=429)
    B.forget()
    files = B._sample_access(sample.tool, BUCKET).files

    def denied(**kw):
        from tidewater_s3.sample import SampleError
        raise SampleError("AccessDenied", "Access Denied")
    monkeypatch.setattr(files, "create_multipart_upload", denied)
    for _ in range(4):
        begin(sample, "no.bin", expected=403)
    assert not B._RUNNING


# ------------------------------------------------------------------ carrying on an upload that was cut

def ask_on(service, key, began, size, headers=None, expected=200, **more):
    return call(service, "POST", B.START, {"bucket": BUCKET, "key": key, "size": size, "upload": began["upload"], **more}, headers, expected)


def test_an_upload_that_was_cut_goes_on_with_the_pieces_that_are_missing(real, monkeypatch):
    monkeypatch.setattr(B, "PART_BYTES", 4)
    monkeypatch.setattr(F.SampleFiles, "PART_FLOOR", 1)
    data = b"abcdefghij"
    began = call(real, "POST", B.START, {"bucket": BUCKET, "key": "big.bin", "size": 10}, header())
    at = f"{B.PART}?bucket={BUCKET}&key=big.bin&upload={quote(began['upload'])}&part="
    call(real, "PUT", at + "1", headers=header(), raw=data[:4])
    call(real, "PUT", at + "2", headers=header(expires="2026-12-23T19:00:00Z"), raw=data[4:8], expected=403)      # the sign-in ended
    call(real, "PUT", at + "3", headers=header(), raw=b"x")                         # not whole: it is sent again
    assert ask_on(real, "big.bin", began, 10, header(expires="2026-12-23T19:00:00Z"), 403)["error"] == "aws-sign-in"
    B.forget()                                                                      # as after a restart, or a long wait
    again = header(token=TOKEN + "-again")
    found = ask_on(real, "big.bin", began, 10, again)
    assert found == {**began, "sent": [1], "sent_bytes": 4}
    call(real, "PUT", at + "2", headers=again, raw=data[4:8])
    call(real, "PUT", at + "3", headers=again, raw=data[8:])
    assert ask_on(real, "big.bin", began, 10, again)["sent"] == [1, 2, 3]
    done = call(real, "POST", B.FINISH, {"bucket": BUCKET, "key": "big.bin", "upload": began["upload"], "size": 10}, again)
    assert done["status"] == "done"
    assert ask_on(real, "big.bin", began, 10, again, 409)["error"] == "upload-gone"


def test_an_upload_goes_on_only_for_who_began_it_in_the_same_role(real):
    began = begin(real, "a.bin", header())
    for arn in (DANA.replace("/dana", "/sam"), DANA.replace("Work", "Other")):
        real.tool.files.arn = arn
        with B._WHO_LOCK:
            B._WHO.clear()
        assert ask_on(real, "a.bin", began, 3, header(), 403)["error"] == "other-sign-in"
    B.forget()                      # nothing kept here any more: S3 says who began it
    parts = real.tool.files.files.list_parts
    real.tool.files.files.list_parts = lambda **kw: {**parts(**kw), "Initiator": {"ID": DANA}}
    assert ask_on(real, "a.bin", began, 3, header(), 403)["error"] == "other-sign-in"
    B.forget()
    real.tool.files.arn = DANA
    assert ask_on(real, "a.bin", began, 3, header())["sent"] == []


def test_the_pieces_wait_when_the_sign_in_ends_at_the_finish(real):
    from tidewater_s3.sample import SampleError
    began = begin(real, "a.bin", header())
    piece(real, "a.bin", began, header())
    files = real.tool.files.files
    finish = files.complete_multipart_upload

    def ended(**kw):
        raise SampleError("ExpiredToken", "The provided token has expired.")
    files.complete_multipart_upload = ended
    doc = {"bucket": BUCKET, "key": "a.bin", "upload": began["upload"], "size": 3}
    assert call(real, "POST", B.FINISH, doc, header(), 403)["error"] == "aws-sign-in"
    files.complete_multipart_upload = finish
    assert ask_on(real, "a.bin", began, 3, header())["sent"] == [1]
    assert call(real, "POST", B.FINISH, doc, header())["status"] == "done"


def test_off_for_now_sends_nothing(real):
    from tidewater_s3 import door
    real.tool.person_files = B._own_access        # a real client, stopped at the door before anything is sent
    door.off_when(lambda: True)
    try:
        refused = call(real, "POST", B.DOWNLOAD, {"bucket": BUCKET, "key": "README.txt"}, header(), expected=409)
    finally:
        door.off_when(None)
    assert refused["message"] == door.OFF


# ------------------------------------------------------------------ at the door, and what is written down

def test_a_piece_passes_the_door_and_nothing_else_grows(sample):
    server = make_server(sample, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        began = call(sample, "POST", B.START, {"bucket": BUCKET, "key": "door.bin", "size": 2_000_000})

        def send(method, path, body):
            conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=20)
            try:
                conn.request(method, path, body=body)
                answer = conn.getresponse()
                return answer.status, json.loads(answer.read())
            finally:
                conn.close()
        at = f"{B.PART}?bucket={BUCKET}&key=door.bin&upload={quote(began['upload'])}&part=1"
        status, doc = send("PUT", at, b"x" * 2_000_000)
        assert (status, doc["bytes"]) == (200, 2_000_000)

        def announce(method, path, length):      # the door refuses on the announced length, before any byte of it
            conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=20)
            try:
                conn.putrequest(method, path)
                conn.putheader("Content-Length", str(length))
                conn.endheaders()
                return conn.getresponse().status
            finally:
                conn.close()
        assert announce("PUT", at, B.PART_BYTES + 1) == 413
        assert announce("POST", at, 2_000_000) == 413            # only PUT of a piece
        assert announce("POST", B.START, 2_000_000) == 413
        assert announce("POST", "/v1/plan", 2_000_000) == 413
    finally:
        server.shutdown()
        server.server_close()


def test_the_openapi_document_names_the_calls():
    paths = openapi_doc()["paths"]
    assert all(p in paths for p in B.PATHS) and "put" in paths[B.PART]


def test_a_file_named_first_or_next_has_a_row_of_its_own(sample, monkeypatch):
    monkeypatch.setattr(type(sample.tool), "FILES_PAGE", 2)
    for key in ("first", "next"):
        upload(sample, key, b"x")
    seen, query, ways = [], "", set()
    while query is not None:
        doc = page(sample, DRAWS, query=query)
        keys = [r["key"] for r in doc["rows"]]
        assert len(keys) == len(set(keys))
        seen += names(doc)
        ways |= {r["title"] for r in doc["rows"] if r["key"] in (F.FIRST_ROW, F.NEXT_ROW)}
        query = next(("?" + r["open"].partition("?")[2] for r in doc["rows"] if r["key"] == F.NEXT_ROW), None)
    assert {"first", "next"} <= set(seen) and ways == {"First page", "Next page"}
    for key in (F.FIRST_ROW, F.NEXT_ROW):
        with pytest.raises(F.FilesRefused):
            F.check_key(key)              # no file can have it


# ------------------------------------------------------------------ whose upload it is, and what it may write over

SAM = DANA.replace("/dana", "/sam")


def as_person(service, arn):
    service.tool.files.arn = arn
    with B._WHO_LOCK:
        B._WHO.clear()


@pytest.mark.parametrize("forgotten", [False, True])
def test_nobody_else_sends_finishes_or_stops_an_upload(real, forgotten):
    began = begin(real, "a.bin", header())
    piece(real, "a.bin", began, header())
    doc = {"bucket": BUCKET, "key": "a.bin", "upload": began["upload"], "size": 3}
    if forgotten:
        B.forget()              # as after a restart: S3 says who began it
    as_person(real, SAM)
    assert piece(real, "a.bin", began, header(), 403)["error"] == "other-sign-in"
    for path in (B.FINISH, B.STOP):
        assert call(real, "POST", path, doc, header(), 403)["error"] == "other-sign-in"
    assert began["upload"] in real.tool.files.files._started
    as_person(real, DANA)
    assert call(real, "POST", B.FINISH, doc, header())["status"] == "done"


def test_an_upload_s3_names_nobody_for_is_nobodys(real):
    began = begin(real, "a.bin", header())
    B.forget()
    parts = real.tool.files.files.list_parts
    real.tool.files.files.list_parts = lambda **kw: {k: v for k, v in parts(**kw).items() if k != "Initiator"}
    assert ask_on(real, "a.bin", began, 3, header(), 403)["error"] == "other-sign-in"


@pytest.mark.parametrize("forgotten", [False, True])
def test_a_finish_writes_over_a_file_only_after_a_yes(real, forgotten):
    began = begin(real, "a.bin", header())
    piece(real, "a.bin", began, header())
    files = real.tool.files.files
    files.put_object(Bucket=BUCKET, Key="a.bin", Body=b"somebody else's")
    if forgotten:
        B.forget()
    doc = {"bucket": BUCKET, "key": "a.bin", "upload": began["upload"], "size": 3, "replace": True}
    assert call(real, "POST", B.FINISH, doc, header())["status"] == "exists"        # nobody was asked before
    done = call(real, "POST", B.FINISH, doc, header())
    assert done["status"] == "done" and done["replaced"] is True


@pytest.mark.parametrize("change, words", [
    (lambda tool: setattr(tool, "_account", lambda: "444455556666"), "another AWS account"),
    (lambda tool: setattr(tool, "s", replace(tool.s, role_name="Work")), "Tidewater's own roles")])
def test_a_kept_sign_in_is_compared_with_the_settings_of_now(real, change, words):
    real.tool.files.arn = f"arn:aws:sts::{ACCOUNT}:assumed-role/Work/dana"
    doc = {"bucket": BUCKET, "key": "README.txt"}
    call(real, "POST", B.DOWNLOAD, doc, header())
    change(real.tool)
    assert words in call(real, "POST", B.DOWNLOAD, doc, header(), 403)["message"]
