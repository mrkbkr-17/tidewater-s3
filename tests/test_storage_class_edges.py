"""What restoring an archived file costs is said wherever it is refused: opening it by a link, downloading it, and copying it
(restore, class), beside the time it takes. Offline: the made-up files of sample mode and a stubbed S3."""

import pytest

from tidewater_s3 import archive as ARCH

from test_files import BUCKET, access, head_bucket
from test_s3_round_trip import backend  # noqa: F401  (a fixture)
from test_storage_class_view import ASKED, put
from test_versioned_objects import ok, store, tw  # noqa: F401  (store: a fixture)

GB = 1024 ** 3
WAIT = {"GLACIER": "takes 3 to 5 hours.", "DEEP_ARCHIVE": "takes up to 12 hours."}


@pytest.mark.parametrize("cls", WAIT)
@pytest.mark.parametrize("command", ["get", "link", "restore", "class", "class --apply"])
def test_open_download_and_copy_say_the_time_and_the_cost(store, tmp_path, command, cls):  # noqa: F811
    version = put(store, "a.txt", cls)
    name, *options = command.split()
    last = {"get": [str(tmp_path / "a")], "link": [], "restore": [version], "class": ["STANDARD"]}[name]
    code, out, err = tw(store.files, name, *options, BUCKET, "a.txt", *last)
    assert code == 1 and not out and not list(tmp_path.iterdir())
    for words in (WAIT[cls], "The restore costs less than a cent (list price)", "charged as Standard storage for the days you ask for",
                  "aws s3api restore-object", "Days=7"):
        assert words in err, err
    assert len(ok(store.files, "files", BUCKET, "--versions")["files"][0]["versions"]) == 1


@pytest.mark.parametrize("head, words", [
    ({"StorageClass": "GLACIER", "ContentLength": 500 * GB}, "costs about $5.00 (list price)"),
    ({"StorageClass": "DEEP_ARCHIVE", "ContentLength": 500 * GB}, "costs about $10.00 (list price)"),
    ({"StorageClass": "DEEP_ARCHIVE", "ContentLength": 0}, "costs less than a cent (list price)"),
    ({"StorageClass": "INTELLIGENT_TIERING", "ArchiveStatus": "ARCHIVE_ACCESS", "ContentLength": 500 * GB}, "S3 charges no fee"),
])
def test_the_cost_is_worked_out_for_the_file(head, words):
    files, stub, _ = access()
    head_bucket(stub)
    stub.add_response("head_object", head, ASKED)
    code, out, err = tw(files, "link", BUCKET, "a.csv")
    assert code == 1 and not out and words in err, err
    assert ("$" in err) is ("$" in words)
    stub.assert_no_pending_responses()


def test_a_size_that_cannot_be_read_gives_the_price_per_gb(tmp_path):
    files, stub, _ = access()
    head_bucket(stub)
    stub.add_client_error("get_object", "InvalidObjectState", http_status_code=403, modeled_fields={"StorageClass": "DEEP_ARCHIVE"})
    stub.add_client_error("head_object", "403", http_status_code=403)
    code, _, err = tw(files, "get", BUCKET, "a.csv", str(tmp_path / "a"))
    assert code == 1 and "costs about $0.02 per GB (list price)" in err


@pytest.mark.parametrize("cls", ARCH.COLD)
def test_archiving_a_file_says_what_getting_it_back_costs(store, cls):  # noqa: F811
    put(store, "a.txt", "STANDARD")
    words = " ".join(ok(store.files, "class", BUCKET, "a.txt", cls)["notes"])
    assert "The restore costs less than a cent (list price)" in words and "7 in the command" not in words
