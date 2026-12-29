"""Two faults of the walk of press every button, part b: request numbers offered on
an S3 Express One Zone bucket, where the yes always ended in a refusal; and network-only access on a bucket that gives
access to an account the settings do not name, refused only at the yes and as "changed" though nothing had. The install
is the walk's: the sample's buckets with a normal install's settings and the setup file's role enforced. Offline."""

from __future__ import annotations

import json
from dataclasses import replace

import enforced_role as ER
import pytest
from tidewater_s3 import network as NET
from tidewater_s3 import overview as OV
from tidewater_s3 import stats as ST
from tidewater_s3 import tips as TIPS
from tidewater_s3.apply import apply_plan
from tidewater_s3.change import plan_metrics
from tidewater_s3.page_refusals import OUTSIDE_HERE
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.settings import Settings
from tidewater_s3.web import openapi_doc

import test_overview as T1
import test_overview_d as TD
from test_enforced_role import S3Service

OUTSIDE = "crm-prod-use1-k3x9"                  # gives access to an account the settings do not name
EXPRESS = "example-cache--use1-az4--x-s3"
VPCE, VPC = "vpce-0123456789abcdef0", "vpc-0123456789abcdef0"
CHANGED = "changed after the plan was made"


@pytest.fixture
def install():
    made, tool, judge = ER.build()
    service = S3Service(tool, None, open=True, tool_id=tool.s.plugin_id, openapi_doc=openapi_doc())

    def call(method: str, path: str, body: dict | None = None):
        status, doc = service.handle(method, path, {}, json.dumps(body).encode() if body is not None else b"")
        return status, (json.loads(doc) if isinstance(doc, (str, bytes)) else doc)
    yield call, tool
    judge.on = False
    made.close()


def network(call, **fields):
    return call("POST", "/v1/plan", {"type": "s3_bucket", "action": "network", "bucket": OUTSIDE, "refusal": "plain", "fields": fields})


def apply(tool, plan, settings):
    return apply_plan(plan, tool.aws.s3(plan.region), ER.ACCOUNT, confirm=plan.bucket, settings=settings, target_for=tool.aws.client,
                      kms_for=lambda r: tool.aws.client("kms", r))


def named(settings):
    """The settings with the outside account on the list."""
    return replace(settings, grant_accounts=("444455556666",))


# ------------------------------------------------------------ network-only access

@pytest.mark.parametrize("kind, ids", [("vpce", VPCE), ("vpc", VPC)])
def test_the_outside_account_is_said_when_the_plan_is_made(install, kind, ids):
    call, _ = install
    status, answer = network(call, choice="only", kind=kind, ids=ids)
    assert status == 422 and answer["message"] == OUTSIDE_HERE and "grant_accounts" not in json.dumps(answer)


def test_taking_the_outside_access_away_first_is_a_way_out_on_the_pages(install):
    """The refusal's own first step, pressed: Remove on the Access page, then the same form goes through to the end."""
    call, _ = install
    page = call("GET", f"/v1/pages/buckets/{OUTSIDE}/who")[1]
    remove = next(a for a in page["actions"] if a["key"].startswith("remove-"))     # the card's Remove (access-words' labels)
    planned = call("POST", "/v1/plan", remove["plan"])[1]
    assert call("POST", "/v1/apply", {"plan": planned["plan"], "confirm": OUTSIDE})[1]["status"] == "done"
    status, planned = network(call, choice="only", kind="vpce", ids=VPCE)
    assert status == 200 and planned["status"] == "planned", planned
    status, done = call("POST", "/v1/apply", {"plan": planned["plan"], "confirm": OUTSIDE})
    assert status == 200 and done["status"] == "done", done


def test_any_network_with_no_rule_on_is_still_nothing_to_do(install):
    status, answer = network(install[0], choice="any")
    assert status == 200 and answer["status"] == "nothing to do"


def test_with_the_account_on_the_list_it_is_planned_and_made(install):
    _, tool = install
    s = named(tool.s)
    plan = NET.plan_network(tool.aws, ER.ACCOUNT, s, OUTSIDE, "only", vpce=VPCE)
    assert apply(tool, plan, s).status == "done"


def test_a_plan_whose_account_left_the_list_is_refused_with_that_reason_and_nothing_is_written(install):
    """The bucket is as it was: the answer says what stands in the way, never that the bucket changed."""
    _, tool = install
    plan = NET.plan_network(tool.aws, ER.ACCOUNT, named(tool.s), OUTSIDE, "only", vpce=VPCE)
    result = apply(tool, plan, tool.s)
    assert result.status == "refused" and result.calls == []
    assert CHANGED not in result.message and "Nothing was changed" in result.message
    assert "gives access to an AWS account that is not in the setting grant_accounts" in result.message
    assert "TwNetwork" not in json.dumps(tool.aws.world.buckets[OUTSIDE]["config"]["tagging"])


def test_taking_the_rule_off_says_the_same(install):
    _, tool = install
    s = named(tool.s)
    assert apply(tool, NET.plan_network(tool.aws, ER.ACCOUNT, s, OUTSIDE, "only", vpc=VPC), s).status == "done"
    with pytest.raises(PlanRefused, match="Remove that access first"):
        NET.plan_network(tool.aws, ER.ACCOUNT, tool.s, OUTSIDE, "any")
    assert apply(tool, NET.plan_network(tool.aws, ER.ACCOUNT, s, OUTSIDE, "any"), s).status == "done"


def test_a_bucket_that_did_change_is_still_said_to_have_changed(install):
    _, tool = install
    s = named(tool.s)
    plan = NET.plan_network(tool.aws, ER.ACCOUNT, s, OUTSIDE, "only", vpce=VPCE)
    tool.aws.world.buckets[OUTSIDE]["config"]["tagging"]["TagSet"].append({"Key": "Extra", "Value": "1"})
    result = apply(tool, plan, s)
    assert result.status == "refused" and CHANGED in result.message


# ------------------------------------------------------------ request numbers on S3 Express One Zone

def test_the_card_offers_every_bucket_but_the_express_one_and_every_offer_works(install):
    call, tool = install
    form = call("GET", "/v1/forms/s3_bucket_metrics")[1]
    field = form["fields"][0]
    on = set(tool.state.metrics_on())
    offered = {c["value"] for c in field["choices"] if c["value"] not in on}
    everything = {b["bucket"] for b in tool.state.last_check()["result"]["buckets"]}
    assert EXPRESS in everything and {c["value"] for c in field["choices"]} == everything - {EXPRESS}
    assert field["help"].startswith("S3 Express One Zone buckets are not in the list")
    page = call("GET", "/v1/pages/request-metrics")[1]
    assert page["facts"][0]["value"] == f"1 of {len(everything) - 1} buckets" and page["status"] == f"On for 1 of {len(everything) - 1}"
    for name in sorted(offered):
        planned = call("POST", "/v1/plan", {**form["submit"]["plan"], "fields": {"bucket": name}})[1]
        assert call("POST", "/v1/apply", {"plan": planned["plan"]})[1]["status"] == "done", name
    page = call("GET", "/v1/pages/request-metrics")[1]
    assert page["status"] == "On for every bucket" and not page.get("actions")


def test_the_express_buckets_own_page_does_not_offer_them(install):
    page = install[0]("GET", f"/v1/pages/buckets/{EXPRESS}")[1]
    assert [a["key"] for a in page["actions"]] == ["delete"]


@pytest.mark.parametrize("on", [True, False])
def test_a_plan_asked_for_directly_is_refused_before_a_price_is_shown(install, on):
    call, tool = install
    status, answer = call("POST", "/v1/plan", {"type": "s3_bucket", "action": "metrics", "bucket": EXPRESS, "refusal": "plain", "on": on})
    assert status == 422 and answer["message"] == "Request numbers are not offered for S3 Express One Zone buckets. Pick another bucket."
    with pytest.raises(PlanRefused):
        plan_metrics(tool.aws.s3, ER.ACCOUNT, tool.s, EXPRESS, on)


def test_no_tip_names_request_numbers_on_an_express_bucket():
    found = TIPS.tips(None, {"buckets": [{"bucket": "b-1"}, {"bucket": EXPRESS}]}, Settings(), ["b-1", EXPRESS])
    assert [t["bucket"] for t in found if t["kind"] == "request-metrics"] == ["b-1"]
    assert ST.has_request_numbers("b-1") and not ST.has_request_numbers(EXPRESS)


def traffic(names, on=()):
    h = TD.hist({n: (10.0, 0.1, 0.023) for n in names})
    return TD.panel(OV.build(TD.inputs(h, list(names), metrics_on=list(on), metrics_price=4.8))["board"], "requests")


def test_the_overview_counts_and_offers_without_the_express_bucket():
    t = traffic(["b-0", "b-1", EXPRESS], on=["b-0"])
    assert t["pill"] == "on for 1 of 2" and t["paid"]["button"]["label"] == "Turn on for another bucket"
    t = traffic(["b-0", EXPRESS], on=["b-0"])            # nothing left to turn on: no button to an empty card
    assert t["pill"] == "on for 1 of 1" and "button" not in t.get("paid", {})
    t = traffic(["b-0", EXPRESS])
    assert t["pill"] == "on for 0 of 1" and "button" in t["paid"]


def test_the_overview_with_only_an_express_bucket_offers_nothing():
    t = traffic([EXPRESS])
    assert "button" not in t.get("paid", {})


def test_the_earlier_board_counts_the_same(tmp_path):
    i = T1.inputs(tmp_path, metrics_on=["demo-logs", "demo-raw"])
    i.result["buckets"].append({**i.result["buckets"][0], "bucket": EXPRESS, "kind": "express"})
    from tidewater_s3 import overview as OV
    trend = T1.panel(OV.build(i), "requests")
    assert trend["pill"] == "on for 2 of 2" and "button" not in trend["paid"]
