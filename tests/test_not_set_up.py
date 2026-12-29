"""Before AWS is connected, Tables and New bucket say so, not "something went wrong". The
console shows a 409's words and puts its own in place of a 503's. Offline: no sign-in, made-up answers."""

from __future__ import annotations

import argparse

import pytest
from test_b3 import new_body
from tidewater_toolkit import serve
from tidewater_toolkit.serve import HttpError, Person

from tidewater_s3 import nightly as N
from tidewater_s3 import web
from tidewater_s3.settings import Settings
from tidewater_s3.state import State

ANYONE = Person("p", "P", ())


@pytest.fixture
def tool(tmp_path, monkeypatch):
    """A packaged install nobody has connected yet: AWS has no sign-in to give."""
    def none(*_, **__):
        raise web.NoAws("No AWS sign-in found. Run aws sso login")
    monkeypatch.setattr(web.GUARD, "signed_in", none)
    tool = web.BucketsTool(Settings(state_dir=str(tmp_path)), None, State(tmp_path))
    tool.setup = argparse.Namespace(ready=lambda: False, manifest=lambda: [])
    return tool


def test_tables_is_an_empty_page_that_says_aws_is_not_set_up(tool):
    page = tool.page("tables", {}, ANYONE)
    assert page["rows"] == [] and page["empty"] == f"{N.NOT_SET_UP['title']}. {web.TABLES_NOT_SET_UP}"
    assert [a["label"] for a in page["actions"]] == ["New table bucket"]


def searched(tool):
    """What the console's search has of S3: the manifest's tasks and forms, and the buttons of the Buckets list."""
    m = tool.manifest()
    assert serve.check_manifest(m) == []
    return m["tasks"], m["request_types"], tool.page("buckets", {}, ANYONE).get("actions") or []


def test_new_bucket_in_the_search_leads_to_the_setup_until_s3_is_connected(tool):
    (task,), forms, buttons = searched(tool)
    assert (task["label"], task["line"], task["who"]) == ("New bucket", "Make a bucket that follows your rules.", ["admin"])
    assert task["opens"] == {"page": "/v1/pages/buckets"} and forms == buttons == []
    assert task["opens"]["page"] in [t["page"]["source"] for t in tool.manifest()["tabs"]]
    tool.setup.ready = lambda: True         # connected: the form is back, with no restart
    tasks, forms, buttons = searched(tool)
    assert tasks[0]["opens"] == {"form": "/v1/forms/s3_bucket"} and tasks[0]["who"] == ["admin"] and len(tasks) > 1
    assert [f["form"] for f in forms] == [b["form"] for b in buttons] == ["/v1/forms/s3_bucket"]


@pytest.mark.parametrize("body", [
    new_body(), {"type": "s3_bucket", "action": "tables", "bucket": "s3tablescatalog",
                 "fields": {"do": "analytics", "choice": "on", "region": "us-east-1"}}], ids=["new bucket", "tables"])
def test_a_plan_says_aws_is_not_set_up(tool, body):
    with pytest.raises(HttpError) as e:
        tool.plan(body, ANYONE)
    assert (e.value.status, str(e.value)) == (
        409, "S3 is not connected to AWS yet. Finish the setup in the console, then try again.")
    assert str(e.value).startswith(N.NOT_SET_UP["title"])


@pytest.mark.parametrize("setup", [None, argparse.Namespace(ready=lambda: True)], ids=["no web setup", "set up"])
def test_a_sign_in_that_fails_later_is_still_a_failure(tool, setup):
    tool.setup = setup
    for ask in (lambda: tool.page("tables", {}, ANYONE), lambda: tool.plan(new_body(), ANYONE)):
        with pytest.raises(HttpError) as e:
            ask()
        assert e.value.status == 503 and "No AWS sign-in found" in str(e.value)
