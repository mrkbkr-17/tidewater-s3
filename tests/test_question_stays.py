"""A bucket's question under Needs you stays until its repair is made: looking at the plan answers nothing. Made-up data only."""

from __future__ import annotations

from urllib.parse import quote

import pytest
from test_sample import get, sample, svc  # noqa: F401 - the fixtures
from tidewater_s3.sample import FakeS3, SampleError


def questions(svc) -> list[str]:  # noqa: F811
    return [i["id"] for i in get(svc, "/v1/needs")["items"] if i["id"].startswith("differs:")]


def look(svc, item: str) -> dict:  # noqa: F811
    status, answer = svc("POST", f"/v1/needs/{quote(item)}/answer", {"choice": "repair"})
    assert status == 200 and answer["status"] == "plan", answer
    return answer


@pytest.fixture
def item(svc) -> str:  # noqa: F811
    return questions(svc)[0]


def test_a_plan_only_looked_at_leaves_the_question(svc, item):  # noqa: F811
    count = get(svc, "/v1/pages/overview")["asks"]["count"]
    look(svc, item)
    assert item in questions(svc)
    assert get(svc, "/v1/pages/overview")["asks"]["count"] == count
    look(svc, item)         # and it can be looked at again


def test_a_refused_plan_leaves_the_question(svc, item):  # noqa: F811
    plan = look(svc, item)["plan"]
    assert svc("POST", "/v1/apply", {"plan": {**plan, "checksum": "0" * 64}})[0] == 422
    assert item in questions(svc)


@pytest.mark.parametrize("call", ["put_bucket_versioning", "put_bucket_policy"])     # the plan's first step, and its second
def test_a_repair_that_failed_leaves_the_question(svc, item, monkeypatch, call):  # noqa: F811
    plan = look(svc, item)["plan"]

    def denied(self, **kw):
        raise SampleError("AccessDenied", "Access Denied")
    monkeypatch.setattr(FakeS3, call, denied, raising=False)
    status, answer = svc("POST", "/v1/apply", {"plan": plan})
    assert answer.get("status") != "done", (status, answer)
    assert item in questions(svc)


def test_a_repair_that_was_made_takes_the_question_at_once(svc, item):  # noqa: F811
    status, done = svc("POST", "/v1/apply", {"plan": look(svc, item)["plan"]})
    assert status == 200 and done["status"] == "done", done
    assert item not in questions(svc)


def test_two_windows(svc, item):  # noqa: F811
    first, second = look(svc, item), look(svc, item)
    assert svc("POST", "/v1/apply", {"plan": first["plan"]})[1]["status"] == "done"
    assert item not in questions(svc)
    # The other window still shows the plan: it is not made twice, and the question doesn't come back.
    status, answer = svc("POST", "/v1/apply", {"plan": second["plan"]})
    assert status == 422 or answer["status"] == "refused", answer
    assert svc("POST", f"/v1/needs/{quote(item)}/answer", {"choice": "repair"})[0] == 404
    assert item not in questions(svc)


def test_a_bucket_put_right_elsewhere_has_nothing_left_to_repair(svc, sample, item):  # noqa: F811
    checked = sample.state.last_check()["result"]
    svc("POST", "/v1/apply", {"plan": look(svc, item)["plan"]})
    sample.state.save_check(checked)        # as if the bucket was put right in AWS after this check
    assert item in questions(svc)
    assert svc("POST", f"/v1/needs/{quote(item)}/answer", {"choice": "repair"})[1]["status"] == "nothing to do"
    assert item not in questions(svc)
