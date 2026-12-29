"""Plan files: the seal and its checksum, apply refusing a changed plan or a changed bucket, and dry runs that
change nothing. Made-up plans on sample mode's made-up account (boto3 and the network fail the tests), with a
recorder on every call, so a test can say exactly what was written. No AWS calls."""

from __future__ import annotations

import copy
import io
import json
import socket
from dataclasses import replace
from datetime import datetime, timezone

import pytest

import tidewater_s3.cli as cli
from tidewater_s3.apply import apply_plan, needs_name
from tidewater_s3.apply import ALL_MADE
from tidewater_s3.change import plan_change, plan_delete
from tidewater_s3.cli import EXIT_OK, main
from tidewater_s3.plan import ACCOUNT_PLACEHOLDER, LEGACY_PLAN_KIND, PLAN_KIND, Call, Plan, PlanError
from tidewater_s3.recipe import BucketRequest, PlanRefused, build_plan
from tidewater_s3.sample import Sample, SampleAws
from tidewater_s3.settings import Settings
from tidewater_s3.web import BucketsTool
from tidewater_toolkit import plan as kit
from tidewater_toolkit.apply import method_name
from tidewater_toolkit.serve import Person

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
PERSON = Person("someone", "admin")
OTHER = "777788889999"                       # a made-up account: not the sample's, not one of its members
WRITES = ("put_", "create_", "delete_", "update_", "revoke_", "start_")
REQ = BucketRequest("sales", "exports", "dev", "internal", 90)
COLD = BucketRequest("sales", "exports", "dev", "internal", 365, transitions=("GLACIER:90",))


class Recorder(SampleAws):
    """Sample mode's made-up AWS, keeping every call made through it as (service, method)."""

    def __init__(self, inner: SampleAws) -> None:
        super().__init__(inner.world, inner.members)
        self.seen: list[tuple[str, str]] = []

    def client(self, service, region):
        real, seen = super().client(service, region), self.seen

        class Watched:
            def __getattr__(self, name):
                fn = getattr(real, name)
                if not callable(fn) or name.startswith("_"):
                    return fn

                def call(*a, **k):
                    seen.append((service, name))
                    return fn(*a, **k)
                return call
        return Watched()

    def writes(self) -> list[str]:
        return [m for _, m in self.seen if m.startswith(WRITES)]


@pytest.fixture
def no_aws(monkeypatch):
    import boto3

    def refused(*a, **k):
        raise AssertionError("reached for AWS or the network")
    monkeypatch.setattr(boto3, "Session", refused)
    monkeypatch.setattr(boto3, "client", refused)
    monkeypatch.setattr(socket.socket, "connect", refused)
    monkeypatch.setattr(socket, "create_connection", refused)


@pytest.fixture
def sample(no_aws, tmp_path, monkeypatch):
    sm = Sample(Settings(token_file=str(tmp_path / "console.token"), tag_rules_file=str(tmp_path / "tags.toml")),
                now=lambda: NOW, folder=tmp_path / "state")
    monkeypatch.setattr(cli.LAST_GOOD, "load", lambda path=None, **k: (sm.settings, "", []))
    yield sm
    sm.close()


@pytest.fixture
def aws(sample):
    return Recorder(sample.aws)


@pytest.fixture
def account(sample):
    return sample.aws.account_id()


def run(argv, aws):
    out, err = io.StringIO(), io.StringIO()
    code = main(argv, aws=aws, out=out, err=err, inp=io.StringIO(""))
    return code, out.getvalue() + err.getvalue()


def managed(sample, prefix="crm-prod-use1-"):
    return next(n for n in sample.aws.world.buckets if n.startswith(prefix))


def change_plan(sample, aws, account):
    return plan_change(aws.s3, account, sample.settings, managed(sample), description="Made-up exports renamed")


def ops(plan):
    return [method_name(c.operation) for c in plan.calls]


# ------------------------------------------------------------ the seal

def test_the_checksum_is_over_the_canonical_body(account):
    plan = build_plan(REQ, Settings(), account)
    d = plan.to_dict()
    body = {k: v for k, v in d.items() if k != "checksum"}
    assert d["checksum"] == plan.checksum == kit.checksum(body)
    assert d["checksum"].startswith("sha256:") and len(d["checksum"]) == len("sha256:") + 64
    assert "action" not in d and "before" not in d          # a create plan reads as in the first version
    assert list(d)[-1] == "checksum"


def test_layout_of_the_file_does_not_matter(tmp_path, account):
    plan = build_plan(REQ, Settings(), account)
    d = plan.to_dict()
    f = tmp_path / "p.json"
    for text in (json.dumps(d), json.dumps(dict(reversed(list(d.items())))), json.dumps(d, indent=8),
                 json.dumps(d, sort_keys=True, ensure_ascii=False, separators=(",", ":"))):
        f.write_text(text)
        assert Plan.read(f) == plan


def test_text_beyond_ascii_seals_and_reads_back(tmp_path, account):
    plan = Plan(bucket="sales-dev-use1-ab12", region="eu-west-1", account_id=account,
                request={"description": "Café – exports ✓"},
                calls=(Call("PutBucketTagging", {"Bucket": "sales-dev-use1-ab12", "Tagging": {"TagSet": []}}, "tags"),),
                expected={}, notes=("Zoë's note",), action="change", before={})
    f = plan.write(tmp_path / "p.json")
    assert f.read_text().isascii()                           # written as ASCII
    assert Plan.read(f) == plan
    f.write_text(json.dumps(plan.to_dict(), ensure_ascii=False), encoding="utf-8")
    assert Plan.read(f).checksum == plan.checksum


def test_two_plans_never_share_a_checksum(account):
    a = build_plan(REQ, Settings(), account)
    b = build_plan(BucketRequest("sales", "exports", "dev", "internal", 91), Settings(), account)
    c = build_plan(REQ, Settings(), None)
    assert len({a.checksum, b.checksum, c.checksum}) == 3 and c.with_account(account).checksum == a.checksum


CREATE_EDITS = {
    "bucket": "sales-dev-use1-zz99", "region": "eu-west-1", "account_id": OTHER, "request": {"owner": "finance"},
    "expected": {}, "notes": [], "created_by": "someone-else",
}


@pytest.mark.parametrize("key", sorted(CREATE_EDITS))
def test_every_field_of_a_create_plan_is_sealed(key, account, tmp_path):
    d = build_plan(REQ, Settings(), account).to_dict()
    d[key] = CREATE_EDITS[key]
    (tmp_path / "p.json").write_text(json.dumps(d))
    with pytest.raises(PlanError, match="changed after it was made"):
        Plan.read(tmp_path / "p.json")


@pytest.mark.parametrize("edit", [
    lambda d: d["calls"].pop(),                                              # a call left out
    lambda d: d["calls"].reverse(),                                          # the order changed
    lambda d: d["calls"].append(copy.deepcopy(d["calls"][0])),               # a call added
    lambda d: d["calls"][0].update(purpose="something else"),                # only the words for people
    lambda d: d["calls"][0].update(service="s3control"),
    lambda d: d["calls"][2]["parameters"].update(ExpectedBucketOwner=OTHER),
    lambda d: d["notes"].append("a note added by hand"),
    lambda d: d.update(checksum=d["checksum"].upper()),
    lambda d: d.update(checksum=""),
    lambda d: d.pop("checksum"),
])
def test_calls_notes_and_the_checksum_itself_are_sealed(edit, account):
    d = build_plan(REQ, Settings(), account).to_dict()
    edit(d)
    with pytest.raises(PlanError, match="changed after it was made"):
        Plan.from_dict(d)


def test_another_plans_checksum_does_not_fit(account):
    d = build_plan(REQ, Settings(), account).to_dict()
    d["checksum"] = build_plan(REQ, Settings(), None).checksum
    with pytest.raises(PlanError, match="changed after it was made"):
        Plan.from_dict(d)


def test_every_field_of_a_plan_on_an_existing_bucket_is_sealed(sample, aws, account):
    plan = change_plan(sample, aws, account)
    assert plan.action == "change" and plan.before
    for key, value in {"action": "fix", "before": {}, "kind": LEGACY_PLAN_KIND, "expected": {}, "request": {}}.items():
        d = plan.to_dict()
        d[key] = value
        with pytest.raises(PlanError, match="changed after it was made"):
            Plan.from_dict(d)
    d = plan.to_dict()
    d["before"]["tags"]["Owner"] = "someone-else"
    with pytest.raises(PlanError, match="changed after it was made"):
        Plan.from_dict(d)


@pytest.mark.parametrize("added", [
    {"before": {"lifecycle": {}}},     # outside a create plan's checksum
    {"action": "create"},              # the tool never writes it on a create plan
    {"resume": True},
    {"approved": True},
])
def test_a_field_added_by_hand_is_refused(added, account):
    d = {**build_plan(REQ, Settings(), account).to_dict(), **added}
    with pytest.raises(PlanError, match="changed after it was made.*never has"):
        Plan.from_dict(d)
    # Read without the checksum check (the tool's own read-backs), the plan still loads.
    assert Plan.from_dict(d, check_sum=False).bucket == d["bucket"]


def test_an_added_before_cannot_switch_off_the_typed_name(account):
    """Found by this job: a create plan's file has no "before", so one added by hand was outside the checksum, and
    a "before" naming the planned storage moves made them look already there: no typed name was asked for."""
    plan = build_plan(COLD, Settings(), account)
    assert needs_name(plan)
    rules = next(c for c in plan.calls if c.operation == "PutBucketLifecycleConfiguration"
                 ).parameters["LifecycleConfiguration"]["Rules"]
    had = {str(i): {"prefix": (r.get("Filter") or {}).get("Prefix"), "transitions": r["Transitions"]}
           for i, r in enumerate(rules) if r.get("Transitions")}
    assert not needs_name(replace(plan, before={"lifecycle": had}))    # what the edit would have done
    with pytest.raises(PlanError, match="changed after it was made"):
        Plan.from_dict({**plan.to_dict(), "before": {"lifecycle": had}})


@pytest.mark.parametrize("doc, words", [
    ([], "not a Tidewater S3 plan"),
    ("text", "not a Tidewater S3 plan"),
    ({"kind": "tidewater-s3/setup", "version": 1}, "not a Tidewater S3 plan"),
    ({"kind": PLAN_KIND, "version": "1"}, "not supported"),
    ({"kind": PLAN_KIND, "version": 2}, "made by a newer tw-s3"),
    ({"kind": PLAN_KIND}, "not supported"),
])
def test_not_a_plan_of_this_tool(doc, words):
    with pytest.raises(PlanError, match=words):
        Plan.from_dict(doc)


@pytest.mark.parametrize("edit, words", [
    (lambda d: d.pop("bucket"), "malformed"),
    (lambda d: d.pop("calls"), "malformed"),
    (lambda d: d.update(calls=5), "malformed"),
    (lambda d: d.update(request=[1, 2]), "malformed"),
    (lambda d: d.update(expected=None), "malformed"),
    (lambda d: d["calls"][0].pop("operation"), "a call in the plan is malformed"),
    (lambda d: d["calls"][0].update(parameters="Bucket=x"), "a call in the plan is malformed"),
    (lambda d: d.update(calls=["CreateBucket"]), "a call in the plan is malformed"),
    (lambda d: d.update(action="explode"), "does not make this kind of plan .explode."),
])
def test_malformed_plans_say_what_is_wrong(edit, words, account):
    d = build_plan(REQ, Settings(), account).to_dict()
    edit(d)
    with pytest.raises(PlanError, match=words):
        Plan.from_dict(d)


def test_an_unknown_action_is_refused_even_when_sealed(account):
    body = {k: v for k, v in build_plan(REQ, Settings(), account).to_dict().items() if k != "checksum"}
    with pytest.raises(PlanError, match="does not make this kind of plan"):
        Plan.from_dict(kit.seal({**body, "action": "explode", "before": None}))


def test_a_call_with_no_service_named_is_an_s3_call():
    call = Call.from_dict({"operation": "PutBucketTagging", "parameters": {"Bucket": "b"}})
    assert call.service == "s3" and call.purpose == ""
    assert Call.from_dict({"operation": "CreateGrant", "parameters": {}, "service": "kms"}).service == "kms"


def test_a_policy_that_is_not_json_is_shown_as_it_is(account):
    plan = Plan(bucket="b-dev-use1-ab12", region="us-east-1", account_id=account, request={}, expected={},
                calls=(Call("PutBucketPolicy", {"Bucket": "b-dev-use1-ab12", "Policy": "{not json"}, "policy"),),
                action="change", before={})
    assert plan.shown()["calls"][0]["parameters"]["Policy"] == "{not json"
    assert plan.shown()["checksum"] == plan.checksum


def test_the_preview_is_the_file_with_policies_as_json(account):
    plan = build_plan(REQ, Settings(), account)
    shown, d = plan.shown(), plan.to_dict()
    assert {k: v for k, v in shown.items() if k != "calls"} == {k: v for k, v in d.items() if k != "calls"}
    for a, b in zip(shown["calls"], d["calls"]):
        if b["operation"] == "PutBucketPolicy":
            assert a["parameters"]["Policy"] == json.loads(b["parameters"]["Policy"])
        else:
            assert a == b


def test_a_legacy_plan_file_keeps_its_own_kind(tmp_path, account):
    plan = build_plan(REQ, Settings(), account)
    old = replace(plan, kind=LEGACY_PLAN_KIND, created_by="tidewater-buckets")
    f = old.write(tmp_path / "old.json")
    again = Plan.read(f)
    assert again.kind == LEGACY_PLAN_KIND and again.checksum == old.checksum != plan.checksum
    d = json.loads(f.read_text())
    d["kind"] = PLAN_KIND                                    # renamed by hand: the checksum no longer fits
    with pytest.raises(PlanError, match="changed after it was made"):
        Plan.from_dict(d)
    offline = replace(build_plan(REQ, Settings(), None), kind=LEGACY_PLAN_KIND)
    assert offline.with_account(account).kind == LEGACY_PLAN_KIND


# ------------------------------------------------------------ the account placeholder

def test_a_plan_made_offline_is_filled_in_at_apply(sample, aws, account, tmp_path):
    f = tmp_path / "p.json"
    code, text = run(["new", "--owner", "sales", "--environment", "dev", "--sensitivity", "internal", "--retention",
                      "90", "--offline", "--plan-file", str(f)], aws)
    assert code == EXIT_OK and aws.seen == [], text           # offline: not even a read
    saved = Plan.read(f)
    assert saved.account_id == ACCOUNT_PLACEHOLDER and ACCOUNT_PLACEHOLDER in f.read_text()
    code, text = run(["apply", str(f), "--json"], aws)
    doc = json.loads(text)
    assert code == EXIT_OK and doc["status"] == "done", doc
    bound = saved.with_account(account)
    assert doc["result"]["plan_checksum"] == bound.checksum != saved.checksum
    assert ACCOUNT_PLACEHOLDER not in json.dumps(bound.to_dict())
    assert aws.writes() == ops(bound)


def test_a_plan_for_another_account_is_refused_everywhere(sample, aws, account, tmp_path):
    plan = build_plan(REQ, Settings(), OTHER)
    with pytest.raises(PlanError, match="different AWS account"):
        apply_plan(plan, aws.s3(plan.region), account)
    f = plan.write(tmp_path / "p.json")
    code, text = run(["apply", str(f)], aws)
    assert code != EXIT_OK and "different AWS account" in text
    tool = BucketsTool(sample.settings, aws, sample.state, clock=lambda: NOW.timestamp())
    with pytest.raises(PlanRefused) as e:
        tool.apply({"plan": plan.to_dict()}, PERSON)
    assert "different AWS account" in e.value.problems["plan"]
    assert aws.writes() == []


def test_a_bad_account_id_is_refused_before_anything(aws):
    plan = build_plan(REQ, Settings(), None)
    for bad in ("123", "12345678901a", "", "1234567890123"):
        with pytest.raises(PlanError, match="12 digits"):
            apply_plan(plan, aws.s3(plan.region), bad)
    assert aws.seen == []


# ------------------------------------------------------------ apply refuses a changed plan

def edited_file(plan, tmp_path, edit):
    d = plan.to_dict()
    edit(d)
    f = tmp_path / "edited.json"
    f.write_text(json.dumps(d))
    return f


@pytest.mark.parametrize("maker", ["create", "change"])
def test_the_command_line_refuses_an_edited_file_and_writes_nothing(maker, sample, aws, account, tmp_path):
    p = build_plan(REQ, Settings(), account) if maker == "create" else change_plan(sample, aws, account)
    before = copy.deepcopy(sample.aws.world.buckets)
    aws.seen.clear()
    f = edited_file(p, tmp_path, lambda d: d["notes"].append("approved by hand"))
    code, text = run(["apply", str(f), "--confirm", p.bucket], aws)
    assert code != EXIT_OK and "changed after it was made" in text
    assert aws.seen == [] and sample.aws.world.buckets == before


def test_the_service_refuses_an_edited_plan_and_writes_nothing(sample, aws, account):
    tool = BucketsTool(sample.settings, aws, sample.state, clock=lambda: NOW.timestamp())
    planned = tool.plan({"action": "change", "bucket": managed(sample), "fields": {"description": "Made-up exports"}},
                        PERSON)
    assert planned["status"] == "planned", planned
    for edit in (lambda d: d["calls"].pop(), lambda d: d.update(before={}),
                 lambda d: d.update(region="eu-west-1"), lambda d: d.update(extra=1)):
        d = copy.deepcopy(planned["plan"])
        edit(d)
        aws.seen.clear()
        with pytest.raises(PlanRefused) as e:
            tool.apply({"plan": d, "confirm": d.get("bucket")}, PERSON)
        assert "changed after it was made" in e.value.problems["plan"] and aws.seen == []
    done = tool.apply({"plan": planned["plan"]}, PERSON)
    assert done["status"] == "done", done


def test_a_bucket_changed_after_the_plan_is_refused(sample, aws, account):
    plan = change_plan(sample, aws, account)
    tags = sample.aws.world.buckets[plan.bucket]["config"]["tagging"]["TagSet"]
    next(t for t in tags if t["Key"] == "Owner")["Value"] = "someone-else"     # changed outside the tool
    aws.seen.clear()
    result = apply_plan(plan, aws.s3(plan.region), account, settings=sample.settings)
    assert result.status == "refused" and "changed after the plan was made" in result.message
    assert aws.writes() == [] and result.calls == []


def test_a_bucket_gone_or_moved_since_the_plan_is_refused(sample, aws, account):
    plan = change_plan(sample, aws, account)
    world = sample.aws.world.buckets
    world[plan.bucket]["region"] = "eu-west-1"
    result = apply_plan(plan, aws.s3(plan.region), account, settings=sample.settings)
    assert result.status == "refused" and "is in eu-west-1, not in" in result.message
    del world[plan.bucket]
    result = apply_plan(plan, aws.s3(plan.region), account, settings=sample.settings)
    assert result.status == "refused" and "not there any more" in result.message
    assert aws.writes() == []


def test_the_same_plan_applied_twice_is_refused_the_second_time(sample, aws, account):
    plan = change_plan(sample, aws, account)
    assert apply_plan(plan, aws.s3(plan.region), account, settings=sample.settings).status == "done"
    aws.seen.clear()
    again = apply_plan(plan, aws.s3(plan.region), account, settings=sample.settings)
    assert again.status == "refused" and "changed after the plan was made" in again.message
    assert aws.writes() == []


def test_a_new_bucket_plan_applied_twice_is_refused(sample, aws, account):
    plan = build_plan(REQ, Settings(), account)
    assert apply_plan(plan, aws.s3(plan.region), account).status == "done"
    aws.seen.clear()
    again = apply_plan(plan, aws.s3(plan.region), account)
    assert again.status == "refused" and "already exists" in again.message and aws.writes() == []


def test_a_saved_plan_with_colder_moves_needs_the_name_typed_back(sample, aws, account, tmp_path):
    """Found by this job: tw-s3 new --apply and the console asked for the name, but tw-s3 apply of the same plan
    saved to a file made the bucket without it, though the dry run said to apply with --confirm."""
    f = tmp_path / "cold.json"
    code, text = run(["new", "--owner", "sales", "--environment", "dev", "--sensitivity", "internal", "--retention",
                      "365", "--storage", "GLACIER:90", "--plan-file", str(f)], aws)
    plan = Plan.read(f)
    assert code == EXIT_OK and f"To make it: tw-s3 apply {f} --confirm {plan.bucket}\n" in text, text
    assert needs_name(plan) and aws.writes() == []
    for typed, words in (([], "Glacier cost more to read or need a restore: type the bucket name back"),
                         (["--confirm", "wrong-name"], f"is for the bucket {plan.bucket}, not wrong-name")):
        code, text = run(["apply", str(f), *typed], aws)
        assert code != EXIT_OK and words in text, text
        assert aws.writes() == [] and plan.bucket not in sample.aws.world.buckets
    result = apply_plan(plan, aws.s3(plan.region), account)
    assert result.status == "refused" and aws.writes() == []
    code, text = run(["apply", str(f), "--confirm", plan.bucket], aws)
    assert code == EXIT_OK, text
    assert aws.writes() == ops(plan) and plan.bucket in sample.aws.world.buckets


def test_a_plain_new_bucket_plan_needs_no_typed_name(sample, aws, account):
    plan = build_plan(REQ, Settings(), account)
    assert not needs_name(plan)
    assert apply_plan(plan, aws.s3(plan.region), account).status == "done"


# ------------------------------------------------------------ apply makes exactly the plan

def test_apply_makes_exactly_the_saved_calls_in_order(sample, aws, account, tmp_path):
    plan = change_plan(sample, aws, account)
    f = plan.write(tmp_path / "p.json")
    aws.seen.clear()
    code, text = run(["apply", str(f), "--json"], aws)
    assert code == EXIT_OK, text
    doc = json.loads(text)
    assert [c["operation"] for c in doc["result"]["calls"]] == [c.operation for c in plan.calls]
    assert aws.writes() == ops(plan)
    assert doc["result"]["plan_checksum"] == plan.checksum


# ------------------------------------------------------------ dry runs

def test_new_without_apply_writes_only_the_plan_file(sample, aws, tmp_path):
    f = tmp_path / "p.json"
    before = copy.deepcopy(sample.aws.world.buckets)
    code, text = run(["new", "--owner", "sales", "--environment", "dev", "--sensitivity", "internal",
                      "--retention", "90", "--details", "--plan-file", str(f)], aws)
    assert code == EXIT_OK and "Dry run: nothing was changed in AWS." in text
    assert f"Saved to {f}. Apply it with: tw-s3 apply {f}" in text
    plan = Plan.read(f)
    assert f"Plan {plan.checksum}" in text
    assert aws.writes() == [] and sample.aws.world.buckets == before


def test_new_dry_run_json_is_the_plan_file(sample, aws, tmp_path):
    f = tmp_path / "p.json"
    code, text = run(["new", "--owner", "sales", "--environment", "dev", "--sensitivity", "internal",
                      "--retention", "90", "--plan-file", str(f), "--json"], aws)
    doc = json.loads(text)
    assert code == EXIT_OK and doc["status"] == "planned" and doc["plan_file"] == str(f)
    assert doc["plan"] == Plan.read(f).shown() and aws.writes() == []


def test_change_without_apply_writes_nothing(sample, aws, tmp_path):
    name = managed(sample)
    f = tmp_path / "c.json"
    before = copy.deepcopy(sample.aws.world.buckets)
    code, text = run(["change", name, "--description", "Made-up exports", "--plan-file", str(f)], aws)
    assert code == EXIT_OK and "Dry run: nothing was changed in AWS." in text, text
    assert aws.writes() == [] and sample.aws.world.buckets == before
    plan = Plan.read(f)
    assert plan.action == "change" and plan.before and f"Plan {plan.checksum}" in text


def test_delete_with_a_plan_file_only_saves_it(sample, aws, tmp_path):
    name = managed(sample)
    f = tmp_path / "d.json"
    code, text = run(["delete", name, "--plan-file", str(f)], aws)
    assert aws.writes() == [] and name in sample.aws.world.buckets
    if code == EXIT_OK:   # a sample bucket that holds objects is refused at plan time; either way nothing is written
        assert "Apply with --confirm and the bucket name." in text and Plan.read(f).action == "delete"
        code, text = run(["apply", str(f)], aws)
        assert code != EXIT_OK and "needs --confirm" in text and aws.writes() == []


def test_the_service_plan_is_a_dry_run(sample, aws):
    tool = BucketsTool(sample.settings, aws, sample.state, clock=lambda: NOW.timestamp())
    before = copy.deepcopy(sample.aws.world.buckets)
    planned = tool.plan({"type": "s3_bucket", "action": "create", "fields": {
        "owner": "sales", "purpose": "exports", "environment": "dev", "sensitivity": "internal", "retention": 90,
        "region": "us-east-1"}}, PERSON)
    assert planned["status"] == "planned" and Plan.from_dict(planned["plan"]).checksum == planned["plan"]["checksum"]
    planned = tool.plan({"action": "change", "bucket": managed(sample), "fields": {"description": "x"}}, PERSON)
    assert planned["status"] == "planned"
    assert aws.writes() == [] and sample.aws.world.buckets == before


# ------------------------------------------------------------ apply when AWS fails part-way (no wrong writes)

from botocore.exceptions import ClientError  # noqa: E402

from tidewater_s3 import lens as LENS  # noqa: E402
from tidewater_s3.change import plan_metrics  # noqa: E402
from tidewater_s3.cors import plan_cors  # noqa: E402
from tidewater_s3.tiering import plan_inventory, plan_tiering  # noqa: E402


class Flaky(Recorder):
    """The recorder, with chosen calls failing (from their nth time) or answered another way."""

    def __init__(self, inner: SampleAws) -> None:
        super().__init__(inner)
        self.rules: dict[str, tuple[int, str | None, object]] = {}
        self.count: dict[str, int] = {}

    def fail(self, method, nth=1, code="InternalError", answer=None):
        self.rules[method] = (nth, code, answer)
        self.count[method] = 0
        return self

    def client(self, service, region):
        inner, flaky = super().client(service, region), self

        class Maybe:
            def __getattr__(self, name):
                fn = getattr(inner, name)
                if name not in flaky.rules:
                    return fn

                def call(*a, **k):
                    nth, code, answer = flaky.rules[name]
                    flaky.count[name] += 1
                    if flaky.count[name] >= nth:
                        if answer is not None:
                            fn(*a, **k)
                            return answer
                        raise ClientError({"Error": {"Code": code, "Message": "made up"}}, name)
                    return fn(*a, **k)
                return call
        return Maybe()


@pytest.fixture
def flaky(sample):
    return Flaky(sample.aws)


def go(plan, aws, account, sample, **kw):
    kw.setdefault("confirm", plan.bucket)
    return apply_plan(plan, aws.s3(plan.region), account, settings=sample.settings, sleep=lambda s: None,
                      target_for=lambda service, r: aws.client(service, r), kms_for=lambda r: aws.client("kms", r), **kw)


def test_a_new_bucket_that_cannot_be_read_back_says_so(sample, flaky, account):
    plan = build_plan(REQ, Settings(), account)
    flaky.fail("get_bucket_tagging")
    result = go(plan, flaky, account, sample)
    assert result.status == "failed" and "made but could not be read back" in result.message
    assert flaky.writes() == ops(plan)        # every call made once, none twice


def empty_managed(sample, flaky, account):
    """A managed sample bucket with nothing in it (the sample keeps object counts, not objects)."""
    for name in sorted(sample.aws.world.buckets):
        sample.aws.world.profiles.setdefault(name, {})["objects"] = 0
        try:
            return plan_delete(flaky.s3, account, sample.settings, name)
        except Exception:
            continue
    pytest.skip("no managed sample bucket to delete")


def test_delete_that_cannot_confirm_empty_writes_nothing(sample, flaky, account):
    plan = empty_managed(sample, flaky, account)
    flaky.fail("list_object_versions")
    result = go(plan, flaky, account, sample, confirm=plan.bucket)
    assert result.status == "failed" and "Could not confirm the bucket is empty" in result.message
    assert flaky.writes() == [] and plan.bucket in sample.aws.world.buckets


def test_delete_that_cannot_confirm_the_bucket_is_gone(sample, flaky, account):
    plan = empty_managed(sample, flaky, account)
    flaky.fail("get_bucket_location", nth=2, code="SlowDown")
    result = go(plan, flaky, account, sample, confirm=plan.bucket)
    assert result.status == "failed" and "could not confirm it is gone" in result.message
    assert flaky.writes() == ["delete_bucket"]


def test_delete_accepted_but_still_shown(sample, flaky, account):
    plan = empty_managed(sample, flaky, account)
    flaky.fail("delete_bucket", answer={})          # S3 says yes, and keeps showing the bucket

    class Stays(dict):
        def __delitem__(self, key):
            pass
    sample.aws.world.buckets = Stays(sample.aws.world.buckets)
    result = go(plan, flaky, account, sample)
    assert result.status == "failed" and "S3 still shows the bucket; check again shortly" in result.message
    assert flaky.count["delete_bucket"] == 1


def cors(sample, flaky, account):
    name = managed(sample, "shop-prod-use1-")
    return plan_cors(flaky, account, sample.settings, name, "read-upload", ["https://shop.example.com"])


def test_cors_changed_after_the_plan_is_refused(sample, flaky, account):
    plan = cors(sample, flaky, account)
    sample.aws.world.buckets[plan.bucket]["config"].pop("cors", None)
    result = go(plan, flaky, account, sample)
    assert result.status == "refused" and "CORS rules or settings changed" in result.message and flaky.writes() == []


@pytest.mark.parametrize("method, words", [("put_bucket_cors", "Setting which websites may use the bucket (CORS) failed. AWS gave no clear answer"),
                                           ("get_bucket_cors", "CORS could not be read back")])
def test_cors_failing_part_way(method, words, sample, flaky, account):
    plan = cors(sample, flaky, account)
    flaky.fail(method, nth=2 if method == "get_bucket_cors" else 1)   # the first read is apply's own check
    result = go(plan, flaky, account, sample)
    assert result.status == "failed" and words in result.message


def lens(sample, flaky, account):
    region = LENS.lens_region(sample.settings)
    on = not sample.aws.world.lens_configs
    plan = LENS.plan_lens(flaky.client("s3control", region), flaky.s3(region), account, sample.settings, on)
    if not plan.calls:
        plan = LENS.plan_lens(flaky.client("s3control", region), flaky.s3(region), account, sample.settings, not on)
    assert plan.calls
    flaky.seen.clear()
    return plan


def test_lens_needs_its_access_and_an_unchanged_report(sample, flaky, account):
    plan = lens(sample, flaky, account)
    result = apply_plan(plan, flaky.s3(plan.region), account, settings=sample.settings)
    assert result.status == "refused" and "No access to S3 Storage Lens" in result.message
    saved = dict(sample.aws.world.lens_configs)
    if saved:
        sample.aws.world.lens_configs.clear()
    else:
        sample.aws.world.lens_configs[(plan.region, "tw-s3-free")] = {"Id": "tw-s3-free", "IsEnabled": True}
    result = go(plan, flaky, account, sample)
    assert result.status == "refused" and "changed after the plan was made" in result.message
    assert flaky.writes() == []


def test_lens_failing_part_way(sample, flaky, account):
    plan = lens(sample, flaky, account)
    method = method_name(plan.calls[0].operation)
    flaky.fail(method, code="SlowDown")
    result = go(plan, flaky, account, sample)
    assert result.status == "failed" and "failed. AWS was busy and turned this down. Try again in a minute. Nothing was changed." in result.message
    plan = lens(sample, flaky, account)
    flaky.rules.clear()
    flaky.fail("get_storage_lens_configuration", nth=2)
    result = go(plan, flaky, account, sample)
    assert result.status == "failed" and "Could not read Storage Lens back" in result.message


def tiering(sample, flaky, account):
    name = managed(sample, "crm-prod-use1-")
    return plan_tiering(flaky, account, sample.settings, name, "on", "exports")


@pytest.mark.parametrize("which", ["tiering", "inventory"])
def test_tiering_and_inventory_failing_part_way(which, sample, flaky, account):
    def make():
        name = managed(sample, "crm-prod-use1-")
        return (tiering(sample, flaky, account) if which == "tiering" else
                plan_inventory(flaky, account, sample.settings, name, "weekly"))
    plan = make()
    put = method_name(plan.calls[0].operation)
    flaky.fail(put, code="SlowDown")
    result = go(plan, flaky, account, sample)
    assert result.status == "failed" and "failed. AWS was busy and turned this down. Try again in a minute. Nothing was changed." in result.message
    flaky.rules.clear()
    get = put.replace("put_", "get_")
    flaky.fail(get, nth=1)
    flaky.fail("list_" + put[len("put_"):].replace("_configuration", "_configurations"), nth=2)
    result = go(plan, flaky, account, sample)
    what = "archive tiers" if which == "tiering" else "inventory report"
    assert result.status == "failed" and result.message == (
        f"The call was made but the {what} could not be read back. "
        "AWS was busy and turned this down. Try again in a minute." + ALL_MADE)


def metrics(sample, flaky, account):
    name = managed(sample)
    plan = plan_metrics(flaky.s3, account, sample.settings, name, on=True)
    if not plan.calls:
        plan = plan_metrics(flaky.s3, account, sample.settings, name, on=False)
    assert plan.calls
    flaky.seen.clear()
    return plan


def test_metrics_changed_after_the_plan_or_unreadable(sample, flaky, account):
    plan = metrics(sample, flaky, account)
    flaky.fail("get_bucket_metrics_configuration")
    result = go(plan, flaky, account, sample)
    assert result.status == "failed" and "Could not read the bucket's request metrics" in result.message
    assert flaky.writes() == []
    flaky.rules.clear()
    assert go(plan, flaky, account, sample).status == "done"
    flaky.seen.clear()
    result = go(plan, flaky, account, sample)
    assert result.status == "refused" and "changed after the plan was made" in result.message
    assert flaky.writes() == []


@pytest.mark.parametrize("code, words", [("AccessDenied", "An admin runs the tool's setup again"),
                                         ("SlowDown", "failed. AWS was busy and turned this down. Try again in a minute. "
                                                           "Nothing was changed.")])
def test_metrics_call_refused(code, words, sample, flaky, account):
    plan = metrics(sample, flaky, account)
    flaky.fail(method_name(plan.calls[0].operation), code=code)
    result = go(plan, flaky, account, sample)
    assert result.status == "failed" and words in result.message


def test_metrics_read_back_failing(sample, flaky, account):
    plan = metrics(sample, flaky, account)
    flaky.fail("get_bucket_metrics_configuration", nth=2)
    result = go(plan, flaky, account, sample)
    assert result.status == "failed" and "could not be read back" in result.message


def test_metrics_read_back_not_as_planned(sample, flaky, account):
    plan = metrics(sample, flaky, account)
    want = bool(plan.expected.get("request_metrics"))
    by_id = sample.aws.world.buckets[plan.bucket]["by_id"]
    keep = copy.deepcopy(by_id)
    # S3 answers yes, but the configuration ends as it was (put back straight after the call).
    original = flaky.client

    def client(service, region):
        c = original(service, region)

        class PutBack:
            def __getattr__(self, name):
                fn = getattr(c, name)
                if name != method_name(plan.calls[0].operation):
                    return fn

                def call(*a, **k):
                    out = fn(*a, **k)
                    by_id.clear()
                    by_id.update(copy.deepcopy(keep))
                    return out
                return call
        return PutBack()
    flaky.client = client
    result = go(plan, flaky, account, sample)
    assert result.status == "differs" and result.differences == [
        {"setting": "request_metrics", "expected": want, "found": not want}]
