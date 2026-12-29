"""After an upload the SHA-256 S3 says it keeps is compared with the file's; one that differs, or bytes damaged on their way, is
named plainly and never counted as sent.

The parts are made a few bytes, so the files are too. Runs on the made-up files of sample mode, and on Moto in the extra
run (TW_S3_TEST_MOTO=1), where real boto3 requests are encoded and parsed. Offline either way.
"""

import hashlib
import json
import os
import shlex

import pytest

from tidewater_s3 import files as F
from tidewater_s3.sample import SampleError

from test_multipart_resume import BODY, BUCKET, KEY, place  # noqa: F401  (place: a bucket, a file of 18 bytes, parts of 4)
from test_s3_round_trip import backend  # noqa: F401  (the fixture: Moto, or no network)

WRONG = F.b64_sha256(hashlib.sha256(b"something else").digest())
DAMAGED = ["BadDigest", "XAmzContentChecksumMismatch", "XAmzContentSHA256Mismatch"]


def composite(*parts):
    return F.b64_sha256(hashlib.sha256(b"".join(hashlib.sha256(p).digest() for p in parts)).digest()) + f"-{len(parts)}"


PARTS = [BODY[i:i + 4] for i in range(0, len(BODY), 4)]


@pytest.fixture
def says(place, monkeypatch):  # noqa: F811
    """says[method] = (the call it starts at, the checksum S3 answers; None: it names none)."""
    answers, real = {}, place.files.client

    def client(service, region):
        made = real(service, region)
        if service != "s3":
            return made

        class Says:
            def __getattr__(self, name):
                fn = getattr(made, name)
                if name not in answers:
                    return fn

                def call(**kw):
                    answer = dict(fn(**kw))
                    at, value = answers[name]
                    if sum(n == name for n, _ in made.calls) >= at:
                        answer.pop("ChecksumSHA256", None)
                        if value:
                            answer["ChecksumSHA256"] = value
                    return answer
                return call
        return Says()
    monkeypatch.setattr(place.files, "client", client)
    return answers


def versions(place):  # noqa: F811
    return [v for v in place.raw.list_object_versions(Bucket=BUCKET).get("Versions", []) if v["Key"] == KEY]


# ---------------------------------------------------------------------------------------------------- it matches

@pytest.mark.parametrize("body, method, kept, checked, words", [
    (b"abc", "put_object", F.b64_sha256(hashlib.sha256(b"abc").digest()), "sha256", "the SHA-256 S3 keeps is your file's"),
    (b"", "put_object", F.b64_sha256(hashlib.sha256(b"").digest()), "sha256", "the SHA-256 S3 keeps is your file's"),
    (BODY, "complete_multipart_upload", composite(*PARTS), "parts", "the SHA-256 S3 keeps for its parts is your file's"),
    (b"abc", "put_object", None, "arrival", "did not say which one it keeps"),
    (BODY, "complete_multipart_upload", None, "arrival", "did not say which one it keeps")])
def test_what_was_compared_is_said(place, says, body, method, kept, checked, words):  # noqa: F811
    place.source.write_bytes(body)
    says[method] = (1, kept)
    code, out, err = place.put()
    assert code == 0 and words in out, err
    code, out, _ = place.put("--json")
    doc = json.loads(out)
    assert code == 0 and doc["checked"] == checked and doc["sha256"] == F.b64_sha256(hashlib.sha256(body).digest())
    assert place.body() == body


# --------------------------------------------------------------------------------------- S3 keeps another checksum

@pytest.mark.parametrize("body, method, kept", [
    (b"abc", "put_object", WRONG),
    (BODY, "complete_multipart_upload", WRONG + "-5"),
    (BODY, "complete_multipart_upload", composite(*PARTS)[:-1] + "4")])      # a part fewer than was sent
def test_a_file_that_differs_is_not_counted_as_sent(place, says, body, method, kept):  # noqa: F811
    place.raw.put_object(Bucket=BUCKET, Key=KEY, Body=b"before")
    place.source.write_bytes(body)
    says[method] = (1, kept)
    code, out, err = place.put()
    assert code == 1 and not out and "Uploaded" not in err
    assert "does not count as sent" in err and "do not use that file" in err
    newest = next(v for v in versions(place) if v["IsLatest"])
    assert f"It is version {newest['VersionId']}; a file there before is kept as an older version" in err
    # Nothing is deleted, and the command it gives to look with works as it is.
    assert len(versions(place)) == 2 and not place.last.named("delete_object")
    look = shlex.split(err.strip().split("then look with ")[1].rstrip("."))
    code, out, _ = place.run(*look[1:])
    assert code == 0 and newest["VersionId"] in out
    # The same command again puts the right file on top.
    says.clear()
    code, _, err = place.put()
    assert code == 0 and place.body() == body, err


def test_with_json_it_is_an_error_document(place, says):  # noqa: F811
    place.source.write_bytes(b"abc")
    says["put_object"] = (1, WRONG)
    code, out, _ = place.put("--json")
    assert code == 1 and "sha256" not in json.loads(out) and "does not count as sent" in out


@pytest.mark.parametrize("version_id", [None, "null"])
def test_without_versioning_the_file_before_may_be_gone(version_id):
    with pytest.raises(F.FilesMismatch, match="may have been replaced for good") as caught:
        F._refuse_wrong_file(BUCKET, KEY, version_id)
    assert "older version" not in str(caught.value)


def test_a_part_that_differs_stops_the_upload(place, says):  # noqa: F811
    place.raw.put_object(Bucket=BUCKET, Key=KEY, Body=b"before")
    says["upload_part"] = (3, WRONG)
    code, out, err = place.put()
    assert code == 1 and not out
    assert "does not count as sent: part 3 of 5 did not arrive as it was sent (S3 keeps another SHA-256" in err
    assert "as it was. Run the same command again." in err
    assert place.body() == b"before" and not place.unfinished() and not place.last.named("complete_multipart_upload")


def test_going_on_keeps_the_parts_and_sends_the_wrong_one_again(place, says):  # noqa: F811
    place.cut(3)
    says["upload_part"] = (1, WRONG)
    code, _, err = place.put("--resume")
    assert code == 1 and "part 3 of 5 did not arrive" in err and "S3 keeps the parts it has" in err
    assert len(place.unfinished()) == 1
    says.clear()
    argv = shlex.split(err.strip().split("Carry on with: ")[1])
    code, _, err = place.run(*argv[1:])
    assert code == 0 and place.body() == BODY and not place.unfinished(), err


# ------------------------------------------------------------------------------------------ damaged on the way

@pytest.mark.parametrize("error", DAMAGED)
def test_a_small_file_damaged_on_its_way(place, error):  # noqa: F811
    place.raw.put_object(Bucket=BUCKET, Key=KEY, Body=b"before")
    place.source.write_bytes(b"abc")
    place.fail["put_object"] = (1, SampleError(error))
    code, out, err = place.put()
    assert code == 1 and not out and "what arrived at S3 was not what was sent" in err and error not in err
    assert "as it was" in err and "read from AWS failed" not in err and place.body() == b"before"


@pytest.mark.parametrize("method, at, where", [
    ("upload_part", 2, "part 2 of 5"), ("upload_part", 1, "part 1 of 5"),
    ("complete_multipart_upload", 1, "the whole file put together")])
def test_a_large_file_damaged_on_its_way(place, method, at, where):  # noqa: F811
    place.fail[method] = (at, SampleError("BadDigest"))
    code, out, err = place.put()
    assert code == 1 and not out
    assert f"{where} did not arrive as it was sent (S3 found it damaged)" in err
    assert "as it was" in err and not place.unfinished() and not versions(place)


def test_parts_that_could_not_be_cleared_are_still_said(place):  # noqa: F811
    place.fail.update(upload_part=(2, SampleError("BadDigest")), abort_multipart_upload=(1, SampleError("AccessDenied")))
    code, _, err = place.put()
    assert code == 1 and "could not be cleared" in err and "part 2 of 5 did not arrive" in err


def test_another_refusal_stays_what_it_was(place):  # noqa: F811
    place.source.write_bytes(b"abc")
    place.fail["put_object"] = (1, SampleError("AccessDenied"))
    code, _, err = place.put()
    assert code == 1 and "Your own sign-in may not do that" in err and "does not count as sent" not in err


# ----------------------------------------------------------------- the file changes on the computer while it is sent

@pytest.fixture
def meanwhile(place, monkeypatch):  # noqa: F811
    """meanwhile[n] = what is done to the file on the computer just as part n is sent (it was read already)."""
    todo, real = {}, place.files.client

    def client(service, region):
        made = real(service, region)
        if service != "s3":
            return made

        class Meanwhile:
            def __getattr__(self, name):
                return getattr(made, name)

            def upload_part(self, **kw):
                if kw["PartNumber"] in todo:
                    todo.pop(kw["PartNumber"])()
                return made.upload_part(**kw)
        return Meanwhile()
    monkeypatch.setattr(place.files, "client", client)
    return todo


def write(place, body):  # noqa: F811
    """Write the file, as another program would; its time moves on, also where the clock is coarse."""
    def do():
        at = os.stat(place.source).st_mtime_ns + 1_000_000_000
        place.source.write_bytes(body)
        os.utime(place.source, ns=(at, at))
    return do


CHANGED = BODY[:4] + b"WXYZ" + BODY[8:]       # as long as before; part 2 is another


@pytest.mark.parametrize("at, body", [
    (3, CHANGED),                       # a part already sent is another now: S3 has the old one
    (1, BODY[:12] + b"WXYZ" + BODY[16:]),       # a part not sent yet
    (5, CHANGED),                       # as the last part goes
    (2, BODY[:10]),                     # cut shorter
    (2, b""),                           # emptied
    (2, CHANGED + b"and more")])        # longer, and not only at its end
def test_a_file_that_changes_meanwhile_is_not_put_together(place, meanwhile, at, body):  # noqa: F811
    """A file this small is read whole at once, so S3 gets the old parts here; a real part is read as it is sent."""
    place.raw.put_object(Bucket=BUCKET, Key=KEY, Body=b"before")
    meanwhile[at] = write(place, body)
    code, out, err = place.put()
    assert code == 1 and not out, out
    assert "does not count as sent: the file on this computer changed while it was being sent" in err
    assert "as it was" in err and "Run the same command again, once nothing writes to the file." in err
    assert not place.last.named("complete_multipart_upload")
    assert place.body() == b"before" and not place.unfinished()        # nothing made, and no parts left to pay for
    code, out, err = place.put()        # the file is still now
    assert code == 0 and place.body() == body, err


def test_it_is_an_error_in_json_too(place, meanwhile):  # noqa: F811
    meanwhile[3] = write(place, CHANGED)
    code, out, _ = place.put("--json")
    doc = json.loads(out)
    assert code == 1 and "changed while it was being sent" in json.dumps(doc) and "bytes" not in doc and "sha256" not in doc


def test_a_file_only_added_to_at_its_end_is_sent_as_it_began(place, meanwhile):  # noqa: F811
    meanwhile[2] = write(place, BODY + b"one more line")
    code, out, err = place.put()
    assert code == 0 and "grew while it was sent" in err + out and "first 18 bytes" in err + out, err
    assert place.body() == BODY and not place.unfinished()


def test_a_file_only_touched_or_written_again_the_same_counts_as_sent(place, meanwhile):  # noqa: F811
    meanwhile[2] = write(place, BODY)
    code, out, err = place.put()
    assert code == 0 and "changed" not in err + out and "grew" not in err + out, err
    assert place.body() == BODY


def test_a_file_left_alone_is_read_once(place, monkeypatch):  # noqa: F811
    monkeypatch.setattr(F, "_still_as_sent", lambda f, size, sent, before: F._file_mark(f) == before or 1 / 0)
    code, _, err = place.put()
    assert code == 0 and place.body() == BODY, err


def test_a_change_while_it_is_read_again_is_not_counted_either(place, meanwhile, monkeypatch):  # noqa: F811
    """The second reading finds the same bytes, but the file moved once more under it: it cannot be called the same."""
    meanwhile[2] = write(place, BODY)
    marks, real = [], F._file_mark

    def mark(f):
        marks.append(real(f))
        if len(marks) == 3:             # 1: as it is opened, 2: before it is read again, 3: after
            return (*marks[-1][:1], marks[-1][1] + 1, marks[-1][2])
        return marks[-1]
    monkeypatch.setattr(F, "_file_mark", mark)
    code, _, err = place.put()
    assert code == 1 and "changed while it was being sent" in err and not place.unfinished()


def test_carried_on_its_parts_are_kept_and_the_next_run_sends_what_changed(place, meanwhile):  # noqa: F811
    code, _, err = place.cut(4)
    assert code == 1 and "--resume" in err
    meanwhile[5] = write(place, CHANGED)       # parts 1 to 3 are at S3; part 2 changes as the last one goes
    code, out, err = place.put("--resume")
    assert code == 1 and not out
    assert "does not count as sent: the file on this computer changed while it was being sent" in err
    assert "S3 keeps the parts it has, which cost storage" in err and "Once nothing writes to the file, carry on with: " in err
    again = shlex.split(err.split("carry on with: ", 1)[1].strip())
    assert again[0] == "tw-s3" and "--resume" in again
    assert len(place.unfinished()) == 1 and not versions(place)
    code, out, err = place.run(*again[1:])
    assert code == 0 and place.sent() == [2] and place.body() == CHANGED, err       # only the part that is another now
    assert not place.unfinished()
