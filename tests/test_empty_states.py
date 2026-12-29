"""Offline page responses for empty and unread listings."""
from types import SimpleNamespace

import pytest
from test_directory_coverage import AT, NOBODY, check, world
from tidewater_s3.sample import SampleError
from tidewater_toolkit.serve import HttpError


@pytest.mark.parametrize("result, title", [
    (check(), "No buckets yet"),
    (check(skipped=1), "Tidewater doesn't manage any buckets yet"),
    ({"at": AT, "error": "Access denied. Check the role."}, "Could not list buckets"),
    ({"at": AT, "result": {"errors": [{"error": "SlowDown"}]}}, "Could not check all buckets"),
    ({"at": AT, "result": {"errors": [{"error": "AccessDenied"}]}}, "Access denied"),
    ({"at": AT, "result": {"refused": [{"bucket": "example-bucket"}], "unmanaged_skipped": 1}}, "Access denied"),
])
def test_empty_pages(tmp_path, result, title):
    tool = world(tmp_path, result)
    hero = tool.page("overview", {}, NOBODY)["board"][0]["panels"][0]["empty"]
    page = tool.page("buckets", {}, NOBODY)
    assert hero["title"] == title
    assert not page["rows"]
    if title == "No buckets yet" or title.endswith("any buckets yet"):
        assert hero["button"]["label"] == "New bucket"
        assert "New bucket" in page["empty"]
    else:
        assert "button" not in hero
        assert title in page["empty"] and hero["line"] in page["empty"]
        assert "not managed" not in page["line"]


@pytest.mark.parametrize("prefix, query, response, words", [
    ("", {}, {}, "This bucket is empty."),
    ("logs/", {}, {"Contents": [{"Key": "logs/"}]}, "This folder is empty."),
    ("", {"q": "absent"}, {}, "No names match"),
    ("", {"after": "more"}, {}, "on this page"),
    ("", {}, {"IsTruncated": True, "NextContinuationToken": "more"}, "on this page"),
])
def test_files_card(tmp_path, prefix, query, response, words):
    client = SimpleNamespace(list_objects_v2=lambda **kwargs: response)
    page = world(tmp_path)._files_list("example-bucket", client, "", prefix, query, example=True)
    assert words in page["empty"]
    if page["rows"]:
        assert words in page["details"] and page["links"]
    else:
        assert words in page["facts"][0]["value"]


def test_files_access_denied(tmp_path):
    def denied(**kwargs):
        raise SampleError("AccessDenied", "Access denied")

    with pytest.raises(HttpError) as exc:
        world(tmp_path)._files_list("example-bucket", SimpleNamespace(list_objects_v2=denied),
                                    "", "", {}, example=True)
    assert exc.value.status == 403 and "ask the bucket's owner" in str(exc.value)
