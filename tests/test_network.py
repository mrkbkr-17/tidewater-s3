"""G8 Network-only access: offline, on the made-up account (sample mode's stand-in AWS behind the tool's allow-list)."""

import io
import json
from dataclasses import replace

import pytest

from tidewater_s3 import access_points as AP
from tidewater_s3 import cli
from tidewater_s3 import network as NET
from tidewater_s3.apply import apply_plan, needs_name
from tidewater_s3.change import plan_change
from tidewater_s3.check import check
from tidewater_s3.exposure import facts as exposure_facts
from tidewater_s3.grants import plan_access
from tidewater_s3.plan import Call, Plan
from tidewater_s3.reach import who_can_reach
from tidewater_s3.recipe import BucketRequest, PlanRefused, build_plan
from tidewater_s3.sample import SAMPLE_VPCE, Sample
from tidewater_s3.settings import Settings, SettingsError, from_dict
from tidewater_s3.verify import describe
from tidewater_s3.web import REQUEST_TYPE, BucketsTool
from tidewater_toolkit.serve import Person

SALES = "crm-prod-use1-k3x9"
ME = Person("sam-rivera", "Sam", ("admin",))
VPCE = "vpce-0a1b2c3d4e5f60718"
VPCE2 = "vpce-11112222333344445"
VPC = "vpc-0a1b2c3d4e5f60718"


@pytest.fixture
def sm(tmp_path):
    s = Sample(Settings(), folder=tmp_path / "state")
    yield s
    s.close()


def bucket(sm, start):
    return next(n for n in sm.aws.world.buckets if n.startswith(start))


def ledgers(sm):
    return bucket(sm, "ledger-prod-use1")


def acct(sm):
    return sm.aws.account_id()


def plan(sm, name, choice, vpce=(), vpc=()):
    return NET.plan_network(sm.aws, acct(sm), sm.settings, name, choice, vpce, vpc)


def run(sm, p, confirm=None):
    p = Plan.from_dict(json.loads(json.dumps(p.to_dict())), check_sum=False)
    return apply_plan(p, sm.aws.s3(p.region), acct(sm), confirm=confirm, settings=sm.settings,
                      target_for=lambda service, r: sm.aws.client(service, r),
                      kms_for=lambda r: sm.aws.client("kms", r))


def policy_of(sm, name):
    return json.loads(sm.aws.world.buckets[name]["config"]["policy"])


def sids(sm, name):
    return [s.get("Sid") for s in policy_of(sm, name)["Statement"]]


def tags_of(sm, name):
    return {t["Key"]: t["Value"] for t in sm.aws.world.buckets[name]["config"]["tagging"]["TagSet"]}


def entry(sm, name):
    result = check(sm.aws.s3, acct(sm), sm.settings, kms_for=lambda r: sm.aws.client("kms", r))
    return next(b for b in result.buckets if b["bucket"] == name)


def cli_run(sm, *argv):
    out, err = io.StringIO(), io.StringIO()
    import tidewater_s3.cli as c
    old = c.LAST_GOOD.load
    c.LAST_GOOD.load = lambda path=None, **k: (sm.settings, "", [])
    try:
        code = cli.main(list(argv), aws=sm.aws, out=out, err=err)
    finally:
        c.LAST_GOOD.load = old
    return code, out.getvalue() + err.getvalue()


def tool(sm):
    t = BucketsTool(sm.settings, sm.aws, sm.state)
    t.sample = True
    return t


# ------------------------------------------------------------ the rule and its statement

def test_ids_are_checked_lowered_sorted_and_kept_once():
    rule = NET.Rule.parse("vpce", [f"{VPCE2}, {VPCE.upper()}", VPCE])
    assert rule == NET.Rule("vpce", (VPCE, VPCE2))
    assert rule.tag == f"vpce:{VPCE} {VPCE2}" and NET.Rule.from_tag(rule.tag) == rule
    assert rule.words == f"only from VPC endpoints {VPCE}, {VPCE2}"
    assert NET.Rule.parse("vpc", VPC).words == f"only from VPC {VPC}"


@pytest.mark.parametrize("kind, ids, field, words", [
    ("vpce", "", "vpce", "name at least one"),
    ("vpce", VPC, "vpce", "not a VPC endpoint id"),
    ("vpc", VPCE, "vpc", "not a VPC id"),
    ("vpce", "vpce-*", "vpce", "not a VPC endpoint id"),
    ("vpce", [f"vpce-{i:017x}" for i in range(11)], "vpce", "at most 10"),
    ("subnet", "subnet-0a1b2c3d", "kind", "vpce (VPC endpoints) or vpc"),
])
def test_bad_ids_are_refused_in_plain_words(kind, ids, field, words):
    with pytest.raises(PlanRefused) as e:
        NET.Rule.parse(kind, ids)
    assert words in e.value.problems[field]


def test_ten_ids_fit_in_one_tag_value():
    rule = NET.Rule.parse("vpce", [f"vpce-{i:017x}" for i in range(10)])
    assert len(rule.tag) <= 256


@pytest.mark.parametrize("value", ["vpce:", "vpce", f"vpce:{VPCE2} {VPCE}", f"VPCE:{VPCE}", f"vpce:{VPCE},{VPCE2}",
                                   f"vpce:{VPCE} ", "other:x"])
def test_a_tag_changed_by_hand_is_refused(value):
    with pytest.raises(PlanRefused, match="changed by hand"):
        NET.rule_of({NET.TAG_NETWORK: value})


def test_the_statement_denies_other_networks_but_never_the_tools_roles_or_aws_services():
    s = Settings()
    st = NET.statement("b1", NET.Rule("vpce", (VPCE,)), "111122223333", s)
    assert st["Effect"] == "Deny" and st["Principal"] == "*" and st["Action"] == "s3:*"
    assert st["Resource"] == ["arn:aws:s3:::b1", "arn:aws:s3:::b1/*"]
    assert st["Condition"]["StringNotEquals"] == {"aws:SourceVpce": VPCE}   # one id: a plain string, as S3 keeps it
    assert st["Condition"]["ArnNotLike"]["aws:PrincipalArn"] == [
        "arn:aws:iam::111122223333:role/tidewater-buckets",
        "arn:aws:iam::111122223333:role/tidewater-buckets-backup",
        "arn:aws:iam::111122223333:role/tidewater-s3-replication"]
    assert st["Condition"]["BoolIfExists"] == {"aws:PrincipalIsAWSService": "false"}
    vpc = NET.statement("b1", NET.Rule("vpc", (VPC,)), "111122223333", s)
    assert vpc["Condition"]["StringNotEquals"] == {"aws:SourceVpc": VPC}


def test_role_arns_from_the_settings_are_the_exceptions():
    s = from_dict({"backup_role_arn": "arn:aws:iam::111122223333:role/path/my-backup",
                   "replication_role_arn": "arn:aws:iam::111122223333:role/my-copier"})
    arns = NET.exempt_arns("111122223333", s)
    assert "arn:aws:iam::111122223333:role/path/my-backup" in arns
    assert "arn:aws:iam::111122223333:role/my-copier" in arns and len(arns) == 3


# ------------------------------------------------------------ the sample's own rule

def test_the_sample_ledgers_are_reachable_only_from_a_made_up_endpoint_and_the_check_is_clean(sm):
    assert sm.aws.world.seed_errors == []
    name = ledgers(sm)
    assert tags_of(sm, name)[NET.TAG_NETWORK] == f"vpce:{SAMPLE_VPCE}"
    assert sids(sm, name)[-1] == NET.SID
    assert entry(sm, name)["status"] == "ok"
    found = describe(sm.aws.s3("us-east-1"), name, acct(sm))
    assert NET.describe_rule(found["tags"], found["policy"]) == f"only from VPC endpoint {SAMPLE_VPCE}"
    # A Deny for anyone is never public, and the exposure score does not count it against the bucket.
    assert exposure_facts(found, acct(sm), found["tags"])["public_policy"] is False


# ------------------------------------------------------------ only, any, and apply

def test_only_records_the_rule_then_writes_the_policy_and_says_what_stops_working(sm):
    p = plan(sm, SALES, "only", vpce=VPCE)
    assert [c.operation for c in p.calls] == ["PutBucketTagging", "PutBucketPolicy"]
    assert p.action == "network" and p.request == {"choice": "only", "kind": "vpce", "ids": [VPCE]}
    notes = " ".join(p.notes)
    assert "AWS console" in notes and "share links" in notes and "working from home" in notes
    assert "Never refused" in notes and "tw-s3 network NAME any" in notes
    assert needs_name(p)
    policy = json.loads(p.calls[1].parameters["Policy"])
    assert policy["Statement"][-1]["Sid"] == NET.SID
    # The grants and the access point delegation already on the bucket are kept.
    before = [s.get("Sid") for s in policy_of(sm, SALES)["Statement"]]
    assert [s["Sid"] for s in policy["Statement"]][:-1] == before


def test_only_needs_the_name_typed_back_then_applies_and_reads_back(sm):
    p = plan(sm, SALES, "only", vpce=VPCE)
    refused = run(sm, p)
    assert refused.status == "refused" and "typed back" in refused.message
    assert NET.TAG_NETWORK not in tags_of(sm, SALES)
    done = run(sm, p, confirm=SALES)
    assert done.status == "done" and done.message == "Network rule read back and as planned."
    assert tags_of(sm, SALES)[NET.TAG_NETWORK] == f"vpce:{VPCE}" and NET.SID in sids(sm, SALES)
    assert entry(sm, SALES)["status"] == "ok"
    again = plan(sm, SALES, "only", vpce=VPCE)
    assert again.calls == () and again.notes[0].startswith("Nothing to do: the bucket is already reachable")
    assert not needs_name(again)


def test_changing_the_endpoints_replaces_the_rule_and_needs_the_name_again(sm):
    name = ledgers(sm)
    p = plan(sm, name, "only", vpce=f"{SAMPLE_VPCE},{VPCE}")
    assert p.notes[0] == f"Replaces the rule only from VPC endpoint {SAMPLE_VPCE}."
    assert needs_name(p) and run(sm, p, confirm=name).status == "done"
    assert tags_of(sm, name)[NET.TAG_NETWORK] == f"vpce:{VPCE} {SAMPLE_VPCE}"   # sorted


def test_vpcs_say_that_s3_sees_them_only_through_an_endpoint(sm):
    p = plan(sm, SALES, "only", vpc=VPC)
    assert any("a VPC without one reaches S3 over the internet" in n for n in p.notes)
    assert json.loads(p.calls[1].parameters["Policy"])["Statement"][-1]["Condition"]["StringNotEquals"] == {
        "aws:SourceVpc": VPC}


def test_any_takes_the_policy_statement_out_first_then_the_record_with_no_name(sm):
    name = ledgers(sm)
    p = plan(sm, name, "any")
    assert [c.operation for c in p.calls] == ["PutBucketPolicy", "PutBucketTagging"]
    assert not needs_name(p) and "any network again" in p.notes[0]
    assert run(sm, p).status == "done"
    assert NET.TAG_NETWORK not in tags_of(sm, name) and NET.SID not in sids(sm, name)
    assert entry(sm, name)["status"] == "ok"
    nothing = plan(sm, name, "any")
    assert nothing.calls == () and nothing.notes == ("Nothing to do: the bucket can already be reached from any network.",)


@pytest.mark.parametrize("choice, vpce, vpc, field, words", [
    ("only", "", "", "vpce", "name the VPC endpoints"),
    ("only", VPCE, VPC, "vpce", "not both"),
    ("any", VPCE, "", "choice", "any takes no"),
    ("some", "", "", "choice", "only (with --vpce or --vpc) or any"),
])
def test_requests_are_refused_before_aws_is_read(sm, choice, vpce, vpc, field, words):
    class NoAws:
        def s3(self, region):
            raise AssertionError("AWS was reached")
    with pytest.raises(PlanRefused) as e:
        NET.plan_network(NoAws(), acct(sm), sm.settings, SALES, choice, vpce, vpc)
    assert words in e.value.problems[field]


def test_an_unmanaged_bucket_is_refused(sm):
    with pytest.raises(PlanRefused, match="only on a managed bucket"):
        plan(sm, "old-website-backup-2019", "only", vpce=VPCE)


def test_a_plan_is_refused_when_the_bucket_changed_after_it_was_made(sm):
    p = plan(sm, SALES, "only", vpce=VPCE)
    plan_access(sm.aws.s3, acct(sm), sm.settings, SALES, "arn:aws:iam::111122223333:role/x", "read")
    t = tags_of(sm, SALES)
    t["Extra"] = "1"
    sm.aws.world.buckets[SALES]["config"]["tagging"] = {"TagSet": [{"Key": k, "Value": v} for k, v in t.items()]}
    result = run(sm, p, confirm=SALES)
    assert result.status == "refused" and "changed after the plan was made" in result.message
    assert NET.TAG_NETWORK not in tags_of(sm, SALES)


def test_a_network_plan_makes_only_policy_and_tag_calls(sm):
    p = plan(sm, SALES, "only", vpce=VPCE)
    sneaky = replace(p, calls=(*p.calls, Call("PutBucketVersioning", {
        "Bucket": SALES, "VersioningConfiguration": {"Status": "Suspended"}}, "sneaked in")))
    result = run(sm, sneaky, confirm=SALES)
    assert result.status == "refused" and "only the bucket's policy and tag calls" in result.message


# ------------------------------------------------------------ every other plan keeps the rule

def test_a_grant_keeps_the_network_statement(sm):
    name = ledgers(sm)
    p = plan_access(sm.aws.s3, acct(sm), sm.settings, name, f"person:{acct(sm)}:ana.ruiz", "read", "",
                    False, lambda r: sm.aws.client("kms", r))
    assert p.expected["policy"]["Statement"][-1]["Sid"] == NET.SID
    assert run(sm, p).status == "done" and sids(sm, name)[-1] == NET.SID
    assert entry(sm, name)["status"] == "ok"


def test_an_access_point_keeps_the_network_statement(sm):
    assert run(sm, plan(sm, SALES, "only", vpce=VPCE), confirm=SALES).status == "done"
    p = AP.plan_access_point(sm.aws, acct(sm), sm.settings, SALES, "add", "web", folder="raw")
    assert run(sm, p).status == "done"
    assert NET.SID in sids(sm, SALES) and entry(sm, SALES)["status"] == "ok"


def test_a_change_plan_keeps_the_rule_and_its_record(sm):
    name = ledgers(sm)
    p = plan_change(sm.aws.s3, acct(sm), sm.settings, name, description="Month-end ledgers kept")
    assert p.expected["tags"][NET.TAG_NETWORK] == f"vpce:{SAMPLE_VPCE}"
    assert p.expected["policy"]["Statement"][-1]["Sid"] == NET.SID
    with pytest.raises(PlanRefused, match="set by the tool"):
        plan_change(sm.aws.s3, acct(sm), sm.settings, name, remove_tags=[NET.TAG_NETWORK])


# ------------------------------------------------------------ the check

def test_the_check_reports_the_statement_taken_out_by_hand_and_the_repair_puts_it_back(sm):
    name = ledgers(sm)
    doc = policy_of(sm, name)
    doc["Statement"] = [s for s in doc["Statement"] if s.get("Sid") != NET.SID]
    sm.aws.world.buckets[name]["config"]["policy"] = json.dumps(doc)
    found = entry(sm, name)
    assert found["status"] == "differs" and [d["setting"] for d in found["differences"]] == ["policy"]
    fix = plan_change(sm.aws.s3, acct(sm), sm.settings, name)
    assert run(sm, fix).status == "done" and NET.SID in sids(sm, name)
    assert entry(sm, name)["status"] == "ok"


def test_the_check_reports_the_record_changed_by_hand_and_any_or_only_clears_it(sm):
    name = ledgers(sm)
    t = {**tags_of(sm, name), NET.TAG_NETWORK: "vpce:everything"}
    sm.aws.world.buckets[name]["config"]["tagging"] = {"TagSet": [{"Key": k, "Value": v} for k, v in t.items()]}
    found = entry(sm, name)
    assert found["status"] == "unreadable" and "TwNetwork" in found["message"]
    p = plan(sm, name, "only", vpce=SAMPLE_VPCE)
    assert any("changed by hand" in n and "replaced" in n for n in p.notes)
    assert run(sm, p, confirm=name).status == "done" and entry(sm, name)["status"] == "ok"


def test_a_statement_added_by_hand_without_the_record_is_named_on_the_bucket_page():
    assert "without its record" in NET.describe_rule({}, {"Statement": [{"Sid": NET.SID}]})
    assert "missing from the policy" in NET.describe_rule({NET.TAG_NETWORK: f"vpce:{VPCE}"}, {"Statement": []})
    assert NET.describe_rule({NET.TAG_NETWORK: "x"}).startswith("changed by hand")
    assert NET.describe_rule({}, None) == "any network"


# ------------------------------------------------------------ who can reach it

def test_who_can_reach_it_lists_the_network_rule_as_a_deny_made_by_the_tool(sm):
    doc = who_can_reach(sm.aws, acct(sm), sm.settings, ledgers(sm))
    e = next(e for e in doc["entries"] if e.get("sid") == NET.SID)
    assert e["source"] == "network" and e["effect"] == "Deny" and e["public"] is False
    assert e["who"] == f"anyone not from VPC endpoint {SAMPLE_VPCE}"
    assert "never refused" in e["note"]
    from tidewater_s3.reach import text
    assert "network rule made by tw-s3" in text(doc)


# ------------------------------------------------------------ new buckets: network_default

def test_network_default_is_checked():
    assert from_dict({"network_default": {"restricted": f"vpce:{VPCE}, {VPCE2}"}}).network_default
    for bad, words in (({"secret": f"vpce:{VPCE}"}, "not one of the sensitivities"),
                       ({"restricted": "vpce:"}, "must be"), ({"restricted": VPCE}, "must be"),
                       ({"restricted": 5}, "must be"), ("restricted", "must be a table")):
        with pytest.raises(SettingsError, match=words):
            from_dict({"network_default": bad})
    with pytest.raises(SettingsError):
        from_dict({"extra_tags": {"TwNetwork": "x"}})


def _new(settings, sensitivity):
    req = BucketRequest(owner="sales", purpose="", environment="dev", sensitivity=sensitivity, retention_days=90,
                        region="us-east-1", scope="project", project="crm")
    return build_plan(req, settings, "111122223333", code="ab12")


def test_a_new_bucket_of_a_named_sensitivity_gets_the_rule():
    s = from_dict({"network_default": {"internal": f"vpce:{VPCE}"}})
    p = _new(s, "internal")
    assert p.expected["tags"][NET.TAG_NETWORK] == f"vpce:{VPCE}"
    assert p.expected["policy"]["Statement"][-1]["Sid"] == NET.SID
    put = next(c for c in p.calls if c.operation == "PutBucketPolicy")
    assert json.loads(put.parameters["Policy"]) == p.expected["policy"] and "other networks" in put.purpose
    assert any(n.startswith("Network: internal buckets are reachable only from") for n in p.notes)
    plain = _new(s, "public")
    assert NET.TAG_NETWORK not in plain.expected["tags"] and len(plain.expected["policy"]["Statement"]) == 2
    assert NET.TAG_NETWORK not in _new(Settings(), "internal").expected["tags"]


def test_a_new_bucket_with_the_rule_is_made_and_checks_clean(tmp_path):
    s = from_dict({"network_default": {"internal": f"vpce:{VPCE}"}, "state_dir": str(tmp_path / "s")})
    sm = Sample(s, folder=tmp_path / "state")
    try:
        s = sm.settings
        assert s.network_default == {"internal": f"vpce:{VPCE}"}
        p = build_plan(BucketRequest.from_dict(_new(s, "internal").request), s, acct(sm), code="ab12")
        result = apply_plan(p, sm.aws.s3(p.region), acct(sm), settings=s)
        assert result.status == "done", result.message
        found = entry(sm, p.bucket)
        assert found["status"] == "ok", found["differences"]
    finally:
        sm.close()


# ------------------------------------------------------------ command line

def test_cli_shows_plans_and_applies(sm):
    code, said = cli_run(sm, "network", ledgers(sm))
    assert code == 0 and said.strip().endswith(f"only from VPC endpoint {SAMPLE_VPCE}")
    code, said = cli_run(sm, "network", ledgers(sm), "--json")
    doc = json.loads(said)
    assert doc["rule"] == {"kind": "vpce", "ids": [SAMPLE_VPCE]} and doc["in_policy"] is True
    code, said = cli_run(sm, "network", SALES, "only", "--vpce", VPCE)
    assert code == 0 and said.startswith(f"Network rule for {SALES} in us-east-1")
    assert "Note: What stops working from outside that network" in said
    code, said = cli_run(sm, "network", SALES, "only", "--vpce", VPCE, "--apply")
    assert code != 0 and f"--confirm {SALES}" in said
    code, said = cli_run(sm, "network", SALES, "only", "--vpce", VPCE, "--apply", "--confirm", SALES)
    assert code == 0 and "Network rule read back and as planned." in said
    code, said = cli_run(sm, "network", SALES, "any", "--apply", "--json")
    assert code == 0 and json.loads(said)["result"]["status"] == "done"
    code, said = cli_run(sm, "network", SALES, "--vpce", VPCE)
    assert code != 0 and "say only" in said


# ------------------------------------------------------------ console

def test_console_bucket_page_form_plan_and_apply(sm):
    t = tool(sm)
    page = t.page(f"buckets/{ledgers(sm)}", {}, ME)
    facts = {f["label"]: f["value"] for f in page["facts"]}
    assert facts["Network"] == f"only from VPC endpoint {SAMPLE_VPCE}"
    assert "network" in [a["key"] for a in page["actions"]]
    form = t.form(f"{REQUEST_TYPE}_network", {"bucket": SALES}, ME)
    assert [f["key"] for f in form["fields"]] == ["choice", "kind", "ids"]
    body = {"type": REQUEST_TYPE, "action": "network", "bucket": SALES,
            "fields": {"choice": "only", "kind": "vpc", "ids": f"{VPC}\n"}}
    planned = t.plan(body, ME)
    with pytest.raises(PlanRefused, match="type the bucket name back"):
        t.apply({"plan": planned["plan"]}, ME)
    assert t.apply({"plan": planned["plan"], "confirm": SALES}, ME)["status"] == "done"
    assert tags_of(sm, SALES)[NET.TAG_NETWORK] == f"vpc:{VPC}"
    planned = t.plan({**body, "fields": {"choice": "any", "kind": "vpc", "ids": VPC}}, ME)
    assert t.apply({"plan": planned["plan"]}, ME)["status"] == "done"
    assert NET.TAG_NETWORK not in tags_of(sm, SALES)
    with pytest.raises(PlanRefused):
        t.plan({**body, "fields": {"choice": "only", "kind": "subnet", "ids": VPC}}, ME)


@pytest.mark.parametrize("kind,source", [("vpc", "aws:SourceVpc"), ("vpce", "aws:SourceVpce")])
@pytest.mark.parametrize("count", [1, 2, 10])
def test_network_round_trip_and_repeat(sm, kind, source, count):
    ids = [f"{kind}-{i:017x}" for i in range(count)]
    p = plan(sm, SALES, "only", **{kind: [*reversed(ids), ids[0].upper()]})
    assert run(sm, p, SALES).status == "done"
    rules = [s for s in policy_of(sm, SALES)["Statement"] if s["Sid"] == NET.SID]
    assert len(rules) == 1
    assert rules[0]["Condition"]["StringNotEquals"] == {source: ids[0] if count == 1 else ids}
    assert rules[0]["Effect"] == "Deny"
    assert tags_of(sm, SALES)[NET.TAG_NETWORK] == kind + ":" + " ".join(ids)
    assert not plan(sm, SALES, "only", **{kind: ids}).calls
    assert run(sm, plan(sm, SALES, "any")).status == "done"
    assert not plan(sm, SALES, "any").calls


@pytest.mark.parametrize("kind", ["vpc", "vpce"])
@pytest.mark.parametrize("ids", ["", "wrong", "*", "invalid,another", "a\nb"])
def test_console_refuses_on_visible_ids_field(sm, kind, ids):
    body = {"type": REQUEST_TYPE, "action": "network", "bucket": SALES,
            "fields": {"choice": "only", "kind": kind, "ids": ids}}
    with pytest.raises(PlanRefused) as exc:
        tool(sm).plan(body, ME)
    assert set(exc.value.problems) == {"ids"}


@pytest.mark.parametrize("value", [False, [], "vpc", None])
def test_network_defaults_need_a_table(value):
    with pytest.raises(ValueError, match="must be a table"):
        NET.check_default(value, ("restricted",))


@pytest.mark.parametrize("kind", ["vpce", "vpc"])
def test_network_refuses_scan_and_full_tag_set(sm, kind):
    tags = sm.aws.world.buckets[SALES]["config"]["tagging"]["TagSet"]
    tags.append({"Key": "TwScan", "Value": "on"})
    with pytest.raises(PlanRefused, match="upload scanning"):
        plan(sm, SALES, "only", **{kind: NET.EXAMPLE[kind]})
    tags.pop()
    tags.extend({"Key": f"extra{i}", "Value": "x"} for i in range(49 - len(tags)))
    assert len(plan(sm, SALES, "only", **{kind: NET.EXAMPLE[kind]}).expected["tags"]) == 50
    tags.append({"Key": "last", "Value": "x"})
    with pytest.raises(PlanRefused, match="the network rule is kept in a tag"):
        plan(sm, SALES, "only", **{kind: NET.EXAMPLE[kind]})


@pytest.mark.parametrize("value", ["", "vpce:*", "vpc:" + VPCE])
def test_show_then_remove_damaged_record(sm, value):
    config = sm.aws.world.buckets[SALES]["config"]
    config["tagging"]["TagSet"].append({"Key": NET.TAG_NETWORK, "Value": value})
    code, said = cli_run(sm, "network", SALES, "--json")
    assert code == 0 and json.loads(said)["rule"] == {"changed_by_hand": value}
    p = plan(sm, SALES, "any")
    assert [c.operation for c in p.calls] == ["PutBucketTagging"]
    assert run(sm, p).status == "done"
    assert NET.TAG_NETWORK not in tags_of(sm, SALES)


@pytest.mark.parametrize("kind", ["vpce", "vpc"])
def test_single_statement_policy_is_visible(kind):
    rule = NET.Rule.parse(kind, NET.EXAMPLE[kind])
    statement = NET.statement(SALES, rule, "example", Settings())
    found = {"tags": {NET.TAG_NETWORK: rule.tag}, "policy": {"Statement": statement}}
    shown = NET.doc(SALES, "us-east-1", found)
    assert shown["in_policy"] and shown["words"] == rule.words


@pytest.mark.parametrize("kind", ["vpce", "vpc"])
@pytest.mark.parametrize("drift", ["missing", "other source", "allow"])
def test_reinstating_a_restriction_warns_and_requires_confirmation(sm, kind, drift):
    args = {kind: NET.EXAMPLE[kind]}
    p = plan(sm, SALES, "only", **args)
    config = sm.aws.world.buckets[SALES]["config"]
    # Interrupted after the tag write, or a later edit retaining the same Sid.
    config["tagging"] = p.calls[0].parameters["Tagging"]
    if drift != "missing":
        policy = json.loads(p.calls[1].parameters["Policy"])
        statement = policy["Statement"][-1]
        if drift == "allow":
            statement["Effect"] = "Allow"
        else:
            statement["Condition"]["StringNotEquals"] = {NET.KINDS[kind]: [kind + "-abcdef12"]}
        config["policy"] = json.dumps(policy)
    code, said = cli_run(sm, "network", SALES)
    assert code == 0
    assert ("missing from the policy" if drift == "missing" else "policy differs") in said
    retry = plan(sm, SALES, "only", **args)
    assert [c.operation for c in retry.calls] == ["PutBucketPolicy"]
    assert needs_name(retry)
    assert any("share links" in note for note in retry.notes)
    assert run(sm, retry).status == "refused"
    assert run(sm, retry, SALES).status == "done"
    assert not plan(sm, SALES, "only", **args).calls
