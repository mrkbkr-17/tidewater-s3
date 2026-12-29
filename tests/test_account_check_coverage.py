"""All accounts (org_accounts): the live inventory across member accounts and the pages, forms, plans and applies
routed to a member's tool role, with a fake AWS per account. One account
refused, none reachable, the role answering for another account, listings in pages and in mixed regions, damaged
listings, many accounts at once. Made-up accounts and names only; no AWS calls."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest
from botocore.exceptions import ClientError
from conftest import ACCOUNT, FakeAws, owner, stub_describe
from tidewater_s3.recipe import BucketRequest, build_plan
from tidewater_s3.sample import MEMBERS, Sample
from tidewater_s3.settings import Settings, from_dict
from tidewater_s3.state import State
from tidewater_s3.trouble import UNKNOWN
from tidewater_s3.web import BucketsTool, _account_words, openapi_doc
from tidewater_toolkit import serve
from tidewater_toolkit.aws import NO_PERMISSION, RoleSwitchFailed
from tidewater_toolkit.testing import SECRET, console_header

NOW = 1_800_000_000.0
EAST, WEST, NORTH = "1" * 12, "2" * 12, "3" * 12
HIDDEN = "made-up-aws-detail-never-shown"   # AWS's own message: never in a page or answer
S = from_dict({"regions": ["us-east-1", "eu-west-1"], "role_name": "example-role",
               "org_accounts": {"east": EAST, "west": WEST, "north": NORTH}})
REQ = BucketRequest("sales", "exports", "dev", "internal", 90, "us-east-1")


def aws_error(code, operation="ListBuckets"):
    return ClientError({"Error": {"Code": code, "Message": HIDDEN}}, operation)


class RefusedRole(FakeAws):
    """A member account whose tool role cannot be switched to (missing, not trusting this machine, run-out sign-in)."""

    def __init__(self, cause=None):
        super().__init__(None)
        self.cause = cause or aws_error("AccessDenied", "AssumeRole")
        self.calls = 0

    def account_id(self):
        raise RoleSwitchFailed(f"arn:aws:iam::{'0' * 12}:role/example-role", self.cause)

    def client(self, service, region):
        self.calls += 1
        raise AssertionError("a refused account was asked for a client")


class World:
    def __init__(self, tmp_path, monkeypatch, members, settings=S):
        self.aws = FakeAws()
        self.aws.profile = "example-profile"
        self.state = State(tmp_path / "state", clock=lambda: NOW)
        self.tool = BucketsTool(settings, self.aws, self.state, clock=lambda: NOW)
        self.service = serve.Service(self.tool, SECRET, tool_id="buckets", openapi_doc=openapi_doc(), clock=lambda: NOW)
        self.members = members
        self.switched: list[str] = []
        roles = {f"arn:aws:iam::{n}:role/{settings.role_name}": label for label, n in settings.org_accounts.items()}

        def assume(profile, role):
            assert profile == "example-profile"
            self.switched.append(roles[role])
            return members[roles[role]]
        monkeypatch.setattr("tidewater_s3.web.AwsAccess", assume)

    def call(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else b""
        return self.service.handle(method, path, console_header(SECRET, "pat", (), "buckets", now=NOW), data)

    def page(self):
        code, doc = self.call("GET", "/v1/pages/accounts")
        assert code == 200, doc
        assert HIDDEN not in json.dumps(doc)
        return doc


def listing(aws, *pages, region="us-east-1"):
    """Queue S3 ListBuckets answers: each page a list of (name, region or None); pages chain by token."""
    stub = aws.stub(region)
    for i, page in enumerate(pages):
        answer = {"Buckets": [{"Name": n, **({"BucketRegion": r} if r else {})} for n, r in page]}
        if i + 1 < len(pages):
            answer["ContinuationToken"] = f"page-{i + 1}"
        expected = {"MaxBuckets": 1000, **({"ContinuationToken": f"page-{i}"} if i else {})}
        stub.add_response("list_buckets", answer, expected)
    return stub


def ok(account, *pages):
    aws = FakeAws(account)
    listing(aws, *(pages or ([],)))
    return aws


# ------------------------------------------------------------------ the manifest

def test_all_accounts_tab_only_with_accounts_set_up(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {})
    assert any(t["label"] == "All accounts" for t in w.tool.manifest()["tabs"])
    none = World(tmp_path / "b", monkeypatch, {}, settings=replace(S, org_accounts={}))
    assert all(t["label"] != "All accounts" for t in none.tool.manifest()["tabs"])
    # Without accounts the page is not there (the console never links it), and nothing switches roles.
    assert none.call("GET", "/v1/pages/accounts")[0] == 404 and none.switched == []


# ------------------------------------------------------------------ every account read

def test_every_account_read_lists_buckets_by_name_with_regions(tmp_path, monkeypatch):
    members = {"east": ok(EAST, [("zeta-logs", "eu-west-1"), ("alpha-data", "us-east-1")]),
               "west": ok(WEST, [("mid-west", "ap-southeast-2")]),
               "north": ok(NORTH, [])}
    w = World(tmp_path, monkeypatch, members)
    doc = w.page()
    assert doc["line"] == ("The buckets in 3 accounts, read from AWS just now. Open a bucket made or adopted with "
                           "Tidewater to see its settings and plan changes.")
    assert [r["key"] for r in doc["rows"]] == ["east/alpha-data", "east/zeta-logs", "west/mid-west", "north"]
    assert [r.get("details") for r in doc["rows"]] == ["us-east-1", "eu-west-1", "ap-southeast-2", None]
    assert doc["rows"][3] == {"key": "north", "title": "north", "status": "No buckets", "tone": "idle"}
    assert all(r["status"] == r["key"].split("/")[0] for r in doc["rows"][:3])
    assert doc["rows"][0]["open"] == "/v1/pages/buckets/alpha-data?account=east"
    assert sorted(w.switched) == ["east", "north", "west"]
    for aws in members.values():
        aws.stub().assert_no_pending_responses()


def test_one_account_line_in_words(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {"east": ok(EAST)}, settings=replace(S, org_accounts={"east": EAST}))
    assert w.page()["line"].startswith("The buckets in 1 account, read from AWS just now. ")


def test_listing_in_pages_across_regions(tmp_path, monkeypatch):
    east = FakeAws(EAST)
    stub = listing(east, [("b-two", "eu-west-1"), ("a-one", "us-east-1")], [("d-four", "eu-central-1")],
                   [("c-three", "us-west-2")])
    w = World(tmp_path, monkeypatch, {"east": east, "west": ok(WEST), "north": ok(NORTH)})
    rows = w.page()["rows"]
    east_rows = [r for r in rows if r["key"].startswith("east/")]
    assert [r["title"] for r in east_rows] == ["a-one", "b-two", "c-three", "d-four"]
    assert [r["details"] for r in east_rows] == ["us-east-1", "eu-west-1", "us-west-2", "eu-central-1"]
    stub.assert_no_pending_responses()


def test_a_listing_without_regions_shows_none(tmp_path, monkeypatch):
    # Older answers (or another partition) may leave BucketRegion out: no empty region shown; opening finds it.
    w = World(tmp_path, monkeypatch, {"east": ok(EAST, [("old-one", None), ("new-one", "eu-west-1")]),
                                      "west": ok(WEST), "north": ok(NORTH)})
    rows = {r["title"]: r for r in w.page()["rows"] if "/" in r["key"]}
    assert "details" not in rows["old-one"] and rows["new-one"]["details"] == "eu-west-1"


def test_a_label_is_safe_in_the_link(tmp_path, monkeypatch):
    s = replace(S, org_accounts={"team-a.b_c": EAST})
    w = World(tmp_path, monkeypatch, {"team-a.b_c": ok(EAST, [("x-bucket", "us-east-1")])}, settings=s)
    assert w.page()["rows"][0]["open"] == "/v1/pages/buckets/x-bucket?account=team-a.b_c"


# ------------------------------------------------------------------ one account refused

@pytest.mark.parametrize("refused", ["east", "west", "north"])
def test_one_account_refused_keeps_the_others(tmp_path, monkeypatch, refused):
    numbers = {"east": EAST, "west": WEST, "north": NORTH}
    members = {label: RefusedRole() if label == refused else ok(n, [(f"{label}-bucket", "us-east-1")])
               for label, n in numbers.items()}
    w = World(tmp_path, monkeypatch, members)
    doc = w.page()
    assert doc["line"] == ("The buckets in 3 accounts, read from AWS just now; 1 account could not be read. Open a "
                           "bucket made or adopted with Tidewater to see its settings and plan changes.")
    assert [r["key"] for r in doc["rows"]] == [refused if label == refused else f"{label}/{label}-bucket"
                                               for label in numbers]
    row = next(r for r in doc["rows"] if r["key"] == refused)
    assert row["tone"] == "broken" and row["status"] == ("The buckets could not be listed. Check that the tool's role "
                                                         "works in this account.")
    assert row["details"] == "Could not switch to the tool's role example-role: AWS said AccessDenied."
    assert "open" not in row and members[refused].calls == 0


@pytest.mark.parametrize("code, words", [
    ("AccessDenied", NO_PERMISSION),
    ("SlowDown", None),
    ("ExpiredToken", None),
])
def test_a_listing_refused_after_the_switch_says_why(tmp_path, monkeypatch, code, words):
    east = FakeAws(EAST)
    east.stub().add_client_error("list_buckets", service_error_code=code, service_message=HIDDEN)
    w = World(tmp_path, monkeypatch, {"east": east, "west": ok(WEST), "north": ok(NORTH)})
    row = w.page()["rows"][0]
    assert row["key"] == "east" and row["tone"] == "broken"
    assert row["details"] and HIDDEN not in row["details"] and code not in row["details"]
    if words:
        assert row["details"] == words


@pytest.mark.parametrize("answer", [
    {"Buckets": [{"BucketRegion": "us-east-1"}]},     # no name
    {"Buckets": ["not-a-bucket"]},
])
def test_a_damaged_listing_marks_only_that_account(tmp_path, monkeypatch, answer):
    east = FakeAws(EAST)
    east.stub().add_response("list_buckets", {"Buckets": []}, {"MaxBuckets": 1000})
    # The stubber checks answers against S3's shapes, so a damaged one goes in past it.
    east.s3("us-east-1").list_buckets = lambda **kw: answer
    w = World(tmp_path, monkeypatch, {"east": east, "west": ok(WEST, [("w-one", "us-east-1")]), "north": ok(NORTH)})
    doc = w.page()
    assert doc["rows"][0]["key"] == "east" and doc["rows"][0]["details"] == f"S3's list of buckets could not be read. {UNKNOWN}"
    assert [r["key"] for r in doc["rows"][1:]] == ["west/w-one", "north"]
    assert "1 account could not be read" in doc["line"]


def test_the_role_answering_for_another_account_is_named(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {"east": FakeAws(WEST), "west": ok(WEST), "north": ok(NORTH)})
    row = w.page()["rows"][0]
    assert row["details"] == "The tool's role turned out to be in another account. Check org_accounts and role_name in the settings."
    assert w.members["east"].clients == {}       # nothing listed through the wrong account


def test_an_odd_failure_while_switching_is_named_not_shown(tmp_path, monkeypatch):
    class Odd(FakeAws):
        def account_id(self):
            raise ValueError(HIDDEN)
    w = World(tmp_path, monkeypatch, {"east": Odd(), "west": ok(WEST), "north": ok(NORTH)})
    row = w.page()["rows"][0]
    assert row["details"] == ("Could not switch to the tool role. "
                              "Check the role and that it trusts this machine's sign-in.")


# ------------------------------------------------------------------ none reachable

def test_none_reachable_says_so(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {"east": RefusedRole(), "west": RefusedRole(aws_error("ExpiredToken", "AssumeRole")),
                                      "north": FakeAws(EAST)})
    doc = w.page()
    assert doc["line"] == ("None of the 3 accounts could be read. "
                           "Check this computer's sign-in to AWS, and the tool's role in each account.")
    assert [r["key"] for r in doc["rows"]] == ["east", "west", "north"]
    assert all(r["tone"] == "broken" for r in doc["rows"])
    assert "sign-in has run out" in doc["rows"][1]["details"]
    assert "Live inventory" not in doc["line"] and "Open a managed bucket" not in doc["line"]


def test_the_only_account_unreachable(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {"east": RefusedRole()}, settings=replace(S, org_accounts={"east": EAST}))
    assert w.page()["line"] == ("The account could not be read. Check this computer's sign-in to AWS, and the tool's "
                                "role in the account.")


def test_no_network_for_every_account(tmp_path, monkeypatch):
    from botocore.exceptions import EndpointConnectionError
    cause = EndpointConnectionError(endpoint_url="https://sts.example.invalid")
    w = World(tmp_path, monkeypatch, {k: RefusedRole(cause) for k in ("east", "west", "north")})
    doc = w.page()
    assert doc["line"].startswith("None of the 3 accounts could be read.")
    assert all("Could not reach AWS" in r["details"] for r in doc["rows"])


def test_many_accounts_at_once_keep_their_order(tmp_path, monkeypatch):
    labels = [f"acct-{i:02d}" for i in range(20)]
    numbers = {label: f"{i + 100:012d}" for i, label in enumerate(labels)}
    members = {label: RefusedRole() if i % 3 == 0 else ok(numbers[label], [(f"b-{label}", "eu-west-1" if i % 2 else "us-east-1")])
               for i, label in enumerate(labels)}
    w = World(tmp_path, monkeypatch, members, settings=replace(S, org_accounts=numbers))
    doc = w.page()
    assert [r["key"].split("/")[0] for r in doc["rows"]] == labels
    assert "7 accounts could not be read" in doc["line"]


# ------------------------------------------------------------------ pages, forms, plans and applies routed to a member

@pytest.mark.parametrize("path", [
    "/v1/pages/buckets/some-bucket?account=east",
    "/v1/pages/buckets/some-bucket/who?account=east",
    "/v1/pages/buckets/some-bucket/storage?account=east",
    "/v1/pages/buckets/some-bucket/access?account=east",
    "/v1/forms/s3_bucket?account=east",
])
def test_a_refused_member_page_names_the_account(tmp_path, monkeypatch, path):
    w = World(tmp_path, monkeypatch, {"east": RefusedRole()})
    code, doc = w.call("GET", path)
    assert code == 503
    assert doc["message"] == "Account east: Could not switch to the tool's role example-role: AWS said AccessDenied."
    assert w.aws.clients == {}     # nothing read in this machine's own account instead


# A form that could be planned: one with a bad or missing field is refused before any account is asked (asked.py).
NEW_BUCKET = {"owner": "sales", "environment": "dev", "sensitivity": "internal", "retention": "90"}


def test_a_refused_member_plan_names_the_account(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {"west": RefusedRole()})
    code, doc = w.call("POST", "/v1/plan", {"account": "west", "action": "create", "fields": NEW_BUCKET})
    assert code == 503 and doc["message"].startswith("Account west: ")
    assert w.aws.clients == {}


def test_a_member_answering_for_another_account_is_refused(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {"east": FakeAws(WEST)})
    for method, path, body in [("GET", "/v1/pages/buckets/some-bucket?account=east", None),
                               ("POST", "/v1/plan", {"account": "east", "action": "create", "fields": NEW_BUCKET})]:
        code, doc = w.call(method, path, body)
        assert code == 502 and doc["message"].startswith("Account east: The tool's role turned out to be in another account")
    assert w.members["east"].clients == {}


@pytest.mark.parametrize("label", ["nope", "", "EAST", "east/x"])
def test_an_account_not_set_up_is_refused_before_any_switch(tmp_path, monkeypatch, label):
    w = World(tmp_path, monkeypatch, {})
    code, doc = w.call("GET", f"/v1/pages/buckets/some-bucket?account={label}")
    # An empty account= is no account at all (the query drops it): this machine's own Buckets page answers.
    assert (code, doc.get("problems")) == ((200, None) if not label else (422, {"account": "Choose a configured account"}))
    for account in (label, ["east"]):
        code, doc = w.call("POST", "/v1/plan", {"account": account, "fields": NEW_BUCKET})
        assert (code, doc["problems"]) == (422, {"account": "Choose a configured account"})
    assert w.switched == []


def test_an_apply_for_a_refused_member_stops_before_any_call(tmp_path, monkeypatch):
    west = RefusedRole()
    w = World(tmp_path, monkeypatch, {"west": west})
    plan = build_plan(REQ, S, WEST).to_dict()
    code, doc = w.call("POST", "/v1/apply", {"plan": plan})
    assert code == 503 and doc["message"].startswith("Account west: ")
    assert w.aws.clients == {} and west.calls == 0 and w.switched == ["west"]


def test_an_apply_routes_by_the_plans_account_not_a_label(tmp_path, monkeypatch):
    # A label naming a refused account is ignored: the verified plan's account (north) picks the role.
    north = FakeAws(NORTH)
    w = World(tmp_path, monkeypatch, {"east": RefusedRole(), "north": north})
    plan = build_plan(REQ, S, NORTH)
    stub = north.stub()
    stub.add_client_error("get_bucket_location", service_error_code="NoSuchBucket", http_status_code=404,
                          expected_params=owner(plan, NORTH))
    from conftest import stub_calls
    stub_calls(stub, plan)
    stub_describe(stub, plan, account=NORTH)
    # The member's service showed this plan (only a shown plan is applied).
    State(w.state.folder / "accounts" / NORTH, clock=lambda: NOW).remember_preview(plan.checksum)
    code, doc = w.call("POST", "/v1/apply", {"plan": plan.to_dict(), "account": "east"})
    assert code == 200 and doc["status"] == "done"
    assert w.switched == ["north"]
    stub.assert_no_pending_responses()
    # A member's apply keeps its facts in its own state folder, never the primary's.
    assert w.state.entry(plan.bucket) is None
    assert State(w.state.folder / "accounts" / NORTH).entry(plan.bucket) is not None


def test_an_apply_for_an_account_not_set_up_uses_the_primary(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {})
    plan = build_plan(REQ, S, "9" * 12).to_dict()
    code, doc = w.call("POST", "/v1/apply", {"plan": plan})
    assert w.switched == []
    assert code != 200     # the primary's own account differs from the plan's: refused, nothing made


def test_a_member_bucket_in_another_region_opens(tmp_path, monkeypatch):
    plan = build_plan(BucketRequest("sales", "exports", "dev", "internal", 90, "eu-west-1"), S, EAST)
    east = FakeAws(EAST)
    east.stub("us-east-1").add_response("get_bucket_location", {"LocationConstraint": "eu-west-1"}, owner(plan, EAST))
    stub_describe(east.stub("eu-west-1"), plan, account=EAST)
    w = World(tmp_path, monkeypatch, {"east": east})
    code, doc = w.call("GET", f"/v1/pages/buckets/{plan.bucket}?account=east")
    assert code == 200, doc
    facts = {f["label"]: f["value"] for f in doc["facts"]}
    assert facts.get("Region") == "eu-west-1"
    for region in ("us-east-1", "eu-west-1"):
        east.stub(region).assert_no_pending_responses()


# ------------------------------------------------------------------ plain words

def test_account_words_end_with_a_full_stop():
    assert _account_words(aws_error("AccessDenied")) == NO_PERMISSION
    assert _account_words(RoleSwitchFailed("arn:aws:iam::0:role/r", aws_error("AccessDenied"))).endswith("AccessDenied.")
    assert _account_words(KeyError("x")).startswith("could not switch to the tool role")


# ------------------------------------------------------------------ sample mode's made-up members

@pytest.fixture
def sample(tmp_path, monkeypatch):
    import boto3

    def no_session(*a, **k):
        raise AssertionError("sample mode made a boto3 session")
    monkeypatch.setattr(boto3, "Session", no_session)
    from datetime import datetime, timezone
    sm = Sample(Settings(), now=lambda: datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc), folder=tmp_path / "state")
    yield sm
    sm.close()


def test_sample_members_in_mixed_regions_and_one_not_reachable(sample):
    s = replace(sample.settings, org_accounts={**sample.settings.org_accounts, "retired": "1234" * 3})
    tool = BucketsTool(s, sample.aws, sample.state)
    doc = tool.page("accounts", {}, None)
    assert doc["example"] is True
    # The made-up organization (G9) adds the home account: four read, one of them refused.
    assert doc["line"].startswith("The buckets in 4 accounts, read from AWS just now; 1 account could not be read.")
    rows = {r["key"]: r for r in doc["rows"]}
    assert rows["retired"]["tone"] == "broken" and rows["retired"]["details"] == NO_PERMISSION
    regions = {r.get("details") for k, r in rows.items() if k.startswith("analytics/")}
    assert regions == {"us-east-1", "eu-west-1"}
    analytics = [r["title"] for r in doc["rows"] if r["key"].startswith("analytics/")]
    assert analytics == sorted(analytics)
    sandbox = next(k for k in rows if k.startswith("analytics/dev-analytics-sandbox"))
    page = tool.page("buckets/dev-analytics-sandbox", {"account": "analytics"}, None)
    assert page["status"] == "Unmanaged" and {"label": "Region", "value": "eu-west-1"} in page["facts"]
    assert sandbox


def test_sample_member_numbers_are_made_up():
    assert all(n not in (EAST, WEST, NORTH, ACCOUNT) for n in MEMBERS.values())
