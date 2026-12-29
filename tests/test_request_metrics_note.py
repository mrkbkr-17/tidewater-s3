"""How many buckets have request metrics on, said on the Overview and on the
Request numbers page, and the card that turns them on: one search field for the bucket, then its plan, never applied from
a tap. Made-up buckets only; nothing reaches AWS."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest
from tidewater_s3 import metrics_card as CARD
from tidewater_s3 import overview as OV
from tidewater_s3.change import request_metrics_on
from tidewater_s3.sample import ACCOUNT, FakeS3, Sample
from tidewater_s3.settings import Settings
from tidewater_s3.web import BucketsTool, openapi_doc
from tidewater_toolkit import serve

import test_overview as T1
import test_overview_d as TD

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
PAGE = "/v1/pages/request-metrics"
FORM = "/v1/forms/s3_bucket_metrics"
OPENS = {"key": "metrics-on", "label": "Turn on request numbers", "form": FORM, "ask_first": True}


def traffic(names, on=(), **kw):
    h = TD.hist({n: (10.0, 0.1, 0.023) for n in names})
    return TD.panel(OV.build(TD.inputs(h, list(names), metrics_on=list(on), metrics_price=4.8, **kw))["board"], "requests")


# ------------------------------------------------------------ the Overview's Requests panel

def test_none_on_says_zero_of_all_and_offers_the_card():
    t = traffic(["b-0", "b-1", "b-2"])
    assert t["pill"] == "on for 0 of 3" and t["items"] == []
    assert t["paid"]["button"] == {"label": "Turn on for a bucket", "action": OPENS}     # opens the card, never a plan or apply
    assert t["paid"]["price"] == "$4.80"


def test_offer_turned_off_keeps_the_count_but_no_button():
    t = traffic(["b-0", "b-1"], metrics_offer=False)
    assert t["pill"] == "on for 0 of 2" and "button" not in json.dumps(t)


def test_some_on_counts_them_and_prices_the_rest():
    t = traffic(["b-0", "b-1", "b-2"], on=["b-0", "gone-bucket"])
    assert t["pill"] == "on for 1 of 3" and t["paid"]["price"] == "$4.80"
    assert t["paid"]["button"] == {"label": "Turn on for another bucket", "action": OPENS}


def test_some_on_without_the_offer_has_no_button_or_price():
    t = traffic(["b-0", "b-1"], on=["b-0"], metrics_offer=False)
    assert t["pill"] == "on for 1 of 2" and "button" not in json.dumps(t)


def test_all_on_has_nothing_to_offer():
    t = traffic(["b-0", "b-1"], on=["b-0", "b-1"])
    assert t["pill"] == "on for 2 of 2" and "button" not in json.dumps(t)


# ------------------------------------------------------------ the size of the request panel by bucket

def test_earlier_board_says_zero_of_all(tmp_path):
    trend = T1.panel(OV.build(T1.inputs(tmp_path)), "requests")
    assert trend["pill"] == "on for 0 of 2" and trend["paid"]["button"]["label"] == "Turn on for a bucket"


def test_earlier_board_some_on_offers_another(tmp_path):
    trend = T1.panel(OV.build(T1.inputs(tmp_path, metrics_on=["demo-logs"])), "requests")
    assert trend["pill"] == "on for 1 of 2"
    assert trend["paid"]["button"] == {"label": "Turn on for another bucket", "action": OPENS}


def test_earlier_board_all_on_has_no_button(tmp_path):
    trend = T1.panel(OV.build(T1.inputs(tmp_path, metrics_on=["demo-logs", "demo-raw"])), "requests")
    assert trend["pill"] == "on for 2 of 2" and "button" not in trend["paid"]


# ------------------------------------------------------------ sample mode: the card, the plan, nothing applied

@pytest.fixture
def sample(tmp_path, monkeypatch):
    import boto3

    def no_session(*a, **k):
        raise AssertionError("sample mode made a boto3 session")
    monkeypatch.setattr(boto3, "Session", no_session)
    monkeypatch.setattr(boto3, "client", no_session)
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path / "state")
    yield sm
    sm.close()


def service(sample, settings=None):
    tool = BucketsTool(settings or sample.settings, sample.aws, sample.state, clock=lambda: NOW.timestamp())
    s = serve.Service(tool, open=True, tool_id=sample.settings.plugin_id, openapi_doc=openapi_doc())

    def call(method: str, path: str, body: dict | None = None):
        status, doc = s.handle(method, path, {}, json.dumps(body).encode() if body is not None else b"")
        return status, (json.loads(doc) if isinstance(doc, (str, bytes)) else doc)
    return call


def on_in_s3(sample) -> set[str]:
    return {n for n in sample.aws.world.buckets if request_metrics_on(FakeS3(sample.aws.world, "us-east-1"), n, ACCOUNT)}


def test_overview_and_card_say_the_same_count(sample):
    call = service(sample)
    status, ov = call("GET", "/v1/pages/overview")
    assert status == 200
    t = next(p for r in ov["board"] for p in r["panels"] if p.get("key") == "requests")
    status, page = call("GET", PAGE)
    assert status == 200
    facts = {f["label"]: f for f in page["facts"]}
    on = sample.state.metrics_on()
    total = int(t["pill"].rsplit(" ", 1)[1])
    assert len(on) == 1 and t["pill"] == f"on for 1 of {total}"
    assert facts["On now"]["value"] == f"1 of {total} buckets" and facts["On now"]["details"] == on[0]
    assert page["status"] == f"On for 1 of {total}"
    assert set(facts) == {"On now"} and not page.get("details") and page["actions"] == [OPENS]     # no price table


def the_field(form: dict) -> dict:
    assert len(form["fields"]) == 1
    return form["fields"][0]


def test_the_card_asks_for_the_bucket_in_one_search_field(sample):
    status, form = service(sample)("GET", FORM)
    assert status == 200 and form["title"] == "Turn on request numbers" and form["submit"]["label"] == "Turn on"
    assert form["line"] == ("See how many requests a bucket gets and how many fail. AWS charges about $4.80 a month for each bucket "
                            "while this is on. You see the plan and confirm before anything changes.")
    f = the_field(form)
    assert (f["key"], f["label"], f["kind"], f["search"], f["required"]) == ("bucket", "Bucket", "choice", True, True)
    assert "default" not in f                                 # several to pick from: none is picked for the person
    on = sample.state.metrics_on()
    labels = {c["value"]: c["label"] for c in f["choices"]}
    assert len(on) == 1 and labels[on[0]] == f"{on[0]} · already on" and f["choices"][-1]["value"] == on[0]
    assert all(label == name for name, label in labels.items() if name not in on)
    assert [c["value"] for c in f["choices"] if c.get("disabled") is True] == on      # grey in the list, not to be picked


def test_the_price_on_the_card_is_the_settings_one(sample):
    form = service(sample, Settings(request_metrics_cents_per_month=725))("GET", FORM)[1]
    assert "$7.25 a month" in form["line"] and "4.80" not in json.dumps(form)


def test_a_pick_makes_the_plan_and_changes_nothing(sample):
    call = service(sample)
    before_state, before_s3 = sample.state.metrics_on(), on_in_s3(sample)
    for path in ("/v1/pages/overview", PAGE, FORM):
        assert call("GET", path)[0] == 200
    form = call("GET", FORM)[1]
    assert form["submit"]["plan"] == {"type": "s3_bucket", "action": "metrics", "on": True}
    names = [c["value"] for c in the_field(form)["choices"] if c["value"] not in before_state]
    assert len(names) > 3
    for name in names:
        status, planned = call("POST", "/v1/plan", {**form["submit"]["plan"], "fields": {"bucket": name}})
        assert status == 200 and planned["plan"]["bucket"] == name and "$4.80" in json.dumps(planned)
    assert sample.state.metrics_on() == before_state and on_in_s3(sample) == before_s3


def test_one_that_is_on_already_is_refused_beside_the_field(sample):
    call = service(sample)
    form = call("GET", FORM)[1]
    status, said = call("POST", "/v1/plan", {**form["submit"]["plan"], "fields": {"bucket": sample.state.metrics_on()[0]}})
    assert status == 422 and said["problems"] == {"bucket": "Request numbers are already on for this bucket. Pick another one."}


def test_nothing_picked_asks_for_the_bucket(sample):
    call = service(sample)
    status, said = call("POST", "/v1/plan", {**call("GET", FORM)[1]["submit"]["plan"], "fields": {}})
    assert status == 422 and list(said["problems"]) == ["bucket"]


def card(buckets, on=(), express=False):
    return CARD.form(list(buckets), set(on), "$4.80", express=express, plan={"type": "s3_bucket", "action": "metrics", "on": True})


def test_the_only_bucket_left_is_picked_already():
    assert the_field(card(["b-1"]))["default"] == "b-1"
    assert the_field(card(["b-1", "b-2"], on=["b-1"]))["default"] == "b-2"
    assert "default" not in the_field(card(["b-1", "b-2"])) and "default" not in the_field(card(["b-1"], on=["b-1"]))


def test_hundreds_of_buckets_are_all_in_the_list():
    names = [f"team-{n:03}-prod" for n in range(700)]
    f = the_field(card(names, on=names[:5]))
    assert [c["value"] for c in f["choices"]] == names[5:] + names[:5]
    assert sum(c["label"].endswith(" · already on") for c in f["choices"]) == 5


def test_before_the_first_check_a_name_can_be_typed():
    f = the_field(card([]))
    assert f["kind"] == "text" and f["required"] is True and "choices" not in f


def test_without_the_offer_there_is_no_button_and_no_card_and_it_says_why(sample):
    call = service(sample, Settings(request_metrics_offer=False))
    status, page = call("GET", PAGE)
    assert status == 200 and not page.get("actions") and page["details"] == "Offering them is turned off in Settings > S3."
    status, said = call("GET", FORM)
    assert status == 422 and "Settings > S3" in json.dumps(said)
