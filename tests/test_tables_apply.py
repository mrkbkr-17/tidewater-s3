"""Table bucket plan, then apply, as the console sends them. Offline: sample
mode's made-up account answers S3 Tables, Glue and KMS from memory. Each test plans through /v1/plan with the body
the console sends ({...submit.plan, fields: answers} for a form, the action's plan for a Tables tab action), sends
the plan back through JSON to /v1/apply, and changes the made-up account in between where a test says so."""

from __future__ import annotations

import copy
import json
from dataclasses import replace

import pytest

from tidewater_s3 import sample as SM
from tidewater_s3 import tables as T
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.web import REQUEST_TYPE

from test_tables import LAKE, ME, acct, console_submit, sm, tool  # noqa: F401  (sm is a fixture)

US, EU = "us-east-1", "eu-west-1"
CHANGED = "changed after the plan was made"


def new_form(t, answers):
    form = t.form(f"{REQUEST_TYPE}_table_bucket", {}, ME)
    return console_submit(form, {"owner": "finance", "environment": "dev", "sensitivity": "internal", **answers})


def planned(t, body):
    answer = t.plan(body, ME)
    assert answer["status"] == "planned", answer
    return answer


def apply(t, answer, confirm=None):
    body = {"plan": json.loads(json.dumps(answer["plan"]))}          # the console holds the plan as JSON
    if confirm is not None:
        body["confirm"] = confirm
    return t.apply(body, ME)


def ops(answer):
    return [c["operation"] for c in answer["plan"]["calls"]]


def world(sm):
    w = sm.aws.world
    return copy.deepcopy((w.table_buckets, w.catalogs, w.key_policies))


def refused(sm, t, answer, confirm=None):
    before = world(sm)
    r = apply(t, answer, confirm)
    assert r["status"] == "refused" and CHANGED in r["result"]["message"], r
    assert world(sm) == before                                        # nothing was changed
    return r


def key_policy(sm, region=US):
    return json.loads(sm.aws.client("kms", region).get_key_policy(KeyId="k", PolicyName="default")["Policy"])


def set_key_policy(sm, doc, region=US):
    sm.aws.world.key_policies[region] = json.dumps(doc)


def kms_bucket(t, name="ledger-lake", **answers):
    answer = planned(t, new_form(t, {"name": name, "sensitivity": "confidential", **answers}))
    assert ops(answer)[0] == "PutKeyPolicy"
    return answer


def flip(value):
    """The same JSON meaning with every object's keys in the other order."""
    if isinstance(value, dict):
        return {k: flip(v) for k, v in reversed(list(value.items()))}
    if isinstance(value, list):
        return [flip(v) for v in value]
    return value


# ------------------------------------------------------------ the KMS key policy read again at Apply

def test_a_kms_bucket_applies_when_kms_hands_the_policy_back_with_its_keys_in_another_order(sm):
    t = tool(sm)
    answer = kms_bucket(t)
    set_key_policy(sm, flip(key_policy(sm)))
    r = apply(t, answer)
    assert r["status"] == "done", r
    doc = key_policy(sm)
    assert any(s.get("Sid") == T.KEY_SID for s in doc["Statement"])
    b = sm.aws.world.table_buckets[US, "ledger-lake"]
    assert b["encryption"]["sseAlgorithm"] == "aws:kms"


def test_a_kms_bucket_applies_when_kms_hands_lists_back_in_another_order_or_shape(sm):
    # KMS may hand a policy back with a list's values in another order and a one-value list as a plain value
    # (sample._as_kms_keeps); the meaning is the same, so Apply goes ahead.
    t = tool(sm)
    doc = key_policy(sm)
    doc["Statement"].append({"Sid": "Admins", "Effect": "Allow", "Principal": {"AWS": [
        f"arn:aws:iam::{acct(sm)}:role/admin-a", f"arn:aws:iam::{acct(sm)}:role/admin-b"]},
        "Action": ["kms:Describe*", "kms:Get*", "kms:List*"], "Resource": ["*"]})
    set_key_policy(sm, doc)
    answer = kms_bucket(t)
    set_key_policy(sm, SM._as_kms_keeps(doc))
    r = apply(t, answer)
    assert r["status"] == "done", r


def test_a_kms_bucket_applies_when_kms_hands_the_statements_back_in_another_order(sm):
    t = tool(sm)
    doc = key_policy(sm)
    doc["Statement"].append({"Sid": "Readers", "Effect": "Allow", "Principal": {"AWS": f"arn:aws:iam::{acct(sm)}:root"},
                             "Action": "kms:DescribeKey", "Resource": "*"})
    set_key_policy(sm, doc)
    answer = kms_bucket(t)
    set_key_policy(sm, dict(doc, Statement=list(reversed(doc["Statement"]))))
    assert apply(t, answer)["status"] == "done"


def test_a_second_kms_bucket_does_not_touch_the_key_again_and_applies(sm):
    t = tool(sm)
    assert apply(t, kms_bucket(t))["status"] == "done"
    # KMS now keeps the policy in its own shape (sample put_key_policy); a second bucket finds the statement there.
    answer = planned(t, new_form(t, {"name": "second-lake", "sensitivity": "confidential"}))
    assert ops(answer)[0] == "CreateTableBucket"
    set_key_policy(sm, flip(key_policy(sm)))
    assert apply(t, answer)["status"] == "done"


def test_a_key_policy_compares_by_meaning_but_a_real_change_still_counts():
    a = {"Version": "2012-10-17", "Statement": [{"Sid": "A", "Action": ["kms:Decrypt", "kms:Encrypt"], "Resource": "*"},
                                               {"Sid": "B", "Action": "kms:*", "Resource": ["*"]}]}
    b = {"Statement": [{"Resource": "*", "Action": "kms:*", "Sid": "B"},
                       {"Resource": "*", "Action": ["kms:Encrypt", "kms:Decrypt"], "Sid": "A"}], "Version": "2012-10-17"}
    assert T._policy_meaning(json.dumps(a)) == T._policy_meaning(json.dumps(b))
    c = json.loads(json.dumps(a))
    c["Statement"][0]["Action"] = ["kms:Decrypt"]
    assert T._policy_meaning(json.dumps(a)) != T._policy_meaning(json.dumps(c))
    assert T._policy_meaning("{not json") == "{not json" and T._policy_meaning("[1]") == "[1]"


def test_a_statement_added_to_the_key_by_hand_after_the_plan_stops_the_apply(sm):
    t = tool(sm)
    answer = kms_bucket(t)
    doc = key_policy(sm)
    doc["Statement"].append({"Sid": "Added", "Effect": "Allow", "Principal": {"AWS": "*"}, "Action": "kms:Decrypt",
                             "Resource": "*"})
    set_key_policy(sm, doc)
    refused(sm, t, answer)


def test_the_tools_statement_added_by_someone_else_after_the_plan_stops_the_apply(sm):
    t = tool(sm)
    answer = kms_bucket(t)
    doc = key_policy(sm)
    doc["Statement"].append(T.key_statement(US, acct(sm)))
    set_key_policy(sm, doc)
    refused(sm, t, answer)


def test_another_region_key_set_after_the_plan_stops_the_apply(sm):
    t = tool(sm)
    answer = kms_bucket(t)
    other = f"arn:aws:kms:{US}:{acct(sm)}:key/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    t.s = sm.settings = replace(sm.settings, kms_keys={**sm.settings.kms_keys, US: other})
    refused(sm, t, answer)


def test_a_key_that_cannot_be_read_at_apply_stops_it(sm, monkeypatch):
    t = tool(sm)
    answer = kms_bucket(t)

    def denied(*a, **k):
        raise SM.SampleError("AccessDeniedException", "not allowed")
    monkeypatch.setattr(SM.FakeService, "get_key_policy", denied)
    before = world(sm)
    r = apply(t, answer)
    assert r["status"] == "refused" and world(sm) == before
    assert "could not be read" in r["result"]["message"]
    assert "missing a permission" in r["result"]["message"] and CHANGED not in r["result"]["message"]


# ------------------------------------------------------------ analytics on and off

def test_new_with_analytics_through_the_console_needs_no_name_and_turns_it_on(sm):
    t = tool(sm)
    answer = planned(t, new_form(t, {"name": "eu-lake", "region": EU, "analytics": "yes"}))
    assert ops(answer)[-1] == "CreateCatalog" and answer["confirm_name"] is None
    assert (EU, "eu-lake") not in sm.aws.world.table_buckets
    r = apply(t, answer)
    assert r["status"] == "done", r
    assert sm.aws.world.catalogs[EU]["Parameters"][T.TAG_MANAGED_BY] == sm.settings.managed_by


def test_new_with_analytics_where_it_is_already_on_needs_no_name(sm):
    t = tool(sm)
    answer = planned(t, new_form(t, {"name": "more-lake", "analytics": "yes"}))
    assert "CreateCatalog" not in ops(answer) and answer["confirm_name"] is None
    assert apply(t, answer)["status"] == "done"


def test_new_with_analytics_no_never_reads_or_touches_the_catalog(sm):
    t = tool(sm)
    answer = planned(t, new_form(t, {"name": "eu-lake", "region": EU, "analytics": "no"}))
    assert "CreateCatalog" not in ops(answer)
    sm.aws.world.catalogs[EU] = {"Name": T.CATALOG, "Parameters": {}}       # turned on by hand meanwhile
    assert apply(t, answer)["status"] == "done"
    assert sm.aws.world.catalogs[EU] == {"Name": T.CATALOG, "Parameters": {}}


def test_new_with_analytics_when_it_was_turned_on_by_hand_after_the_plan_stops_the_apply(sm):
    t = tool(sm)
    answer = planned(t, new_form(t, {"name": "eu-lake", "region": EU, "analytics": "yes"}))
    sm.aws.world.catalogs[EU] = {"Name": T.CATALOG, "Parameters": {}}
    refused(sm, t, answer, confirm="eu-lake")


def test_new_with_analytics_when_it_was_turned_off_after_the_plan_stops_the_apply(sm):
    t = tool(sm)
    answer = planned(t, new_form(t, {"name": "more-lake", "analytics": "yes"}))      # already on: no call
    del sm.aws.world.catalogs[US]
    refused(sm, t, answer)


def tab_action(t, label):
    page = t.page("tables", {}, ME)
    return next(a for a in page["actions"] if a["label"] == label)


def test_analytics_off_then_on_from_the_tables_tab(sm):
    t = tool(sm)
    off = tab_action(t, f"Turn off analytics in {US}")
    answer = planned(t, off["plan"])
    assert ops(answer) == ["DeleteCatalog"] and answer["confirm_name"] is None and "confirm_name" not in off and "undo" not in off
    assert off["warn"] is True and answer["warn"] is True       # the button and the plan in red
    assert not any(T.CATALOG in line for line in answer["steps"] + answer["notes"])
    assert off["warn"] is True and answer["warn"] is True       # the button and the plan in red
    r = apply(t, answer)
    assert r["status"] == "done", r
    assert US not in sm.aws.world.catalogs
    on = tab_action(t, f"Turn on analytics in {US}")
    answer = planned(t, on["plan"])
    assert ops(answer) == ["CreateCatalog"] and "warn" not in on and "warn" not in answer
    r = apply(t, answer, confirm=T.CATALOG)      # an older page or script still sends the name: taken, not needed
    assert r["status"] == "done", r
    assert sm.aws.world.catalogs[US]["FederatedCatalog"]["Identifier"] == f"arn:aws:s3tables:{US}:{acct(sm)}:bucket/*"


def test_analytics_on_applies_when_glue_hands_the_catalog_back_in_another_order(sm):
    t = tool(sm)
    answer = planned(t, tab_action(t, f"Turn on analytics in {EU}")["plan"])
    assert apply(t, answer, confirm=T.CATALOG)["status"] == "done"
    sm.aws.world.catalogs[EU] = flip(sm.aws.world.catalogs[EU])
    answer = planned(t, {"type": REQUEST_TYPE, "action": "tables", "bucket": T.CATALOG,
                         "fields": {"do": "analytics", "choice": "off", "region": EU}})
    assert apply(t, answer, confirm=T.CATALOG)["status"] == "done"


def test_analytics_on_when_turned_on_by_hand_after_the_plan_stops_the_apply(sm):
    t = tool(sm)
    answer = planned(t, tab_action(t, f"Turn on analytics in {EU}")["plan"])
    sm.aws.world.catalogs[EU] = {"Name": T.CATALOG, "Parameters": {}}
    refused(sm, t, answer, confirm=T.CATALOG)


def test_analytics_off_when_already_removed_after_the_plan_stops_the_apply(sm):
    t = tool(sm)
    answer = planned(t, tab_action(t, f"Turn off analytics in {US}")["plan"])
    del sm.aws.world.catalogs[US]
    refused(sm, t, answer, confirm=T.CATALOG)


def test_analytics_off_when_the_catalog_was_remade_outside_the_tool_after_the_plan_stops_the_apply(sm):
    t = tool(sm)
    answer = planned(t, tab_action(t, f"Turn off analytics in {US}")["plan"])
    sm.aws.world.catalogs[US] = {**sm.aws.world.catalogs[US], "Parameters": {}}
    refused(sm, t, answer, confirm=T.CATALOG)


# ------------------------------------------------------------ the bucket changed between plan and apply

def test_a_bucket_of_the_same_name_made_by_hand_after_the_plan_stops_the_apply(sm):
    t = tool(sm)
    answer = planned(t, new_form(t, {"name": "web-lake"}))
    SM.FakeService(sm.aws.world, "s3tables", US).create_table_bucket(name="web-lake")
    refused(sm, t, answer)


def test_a_new_bucket_planned_twice_applies_once(sm):
    t = tool(sm)
    answer = planned(t, new_form(t, {"name": "web-lake", "namespaces": "sales"}))
    assert apply(t, answer)["status"] == "done"
    before = world(sm)
    with pytest.raises(PlanRefused, match="this plan was already applied"):
        apply(t, answer)
    assert world(sm) == before


def bucket_form(t, key, answers, name=LAKE):
    form = t.form(f"{REQUEST_TYPE}_{key}", {"bucket": name, "region": US}, ME)
    return console_submit(form, answers)


def test_a_namespace_added_by_hand_after_the_plan_stops_the_apply(sm):
    t = tool(sm)
    answer = planned(t, bucket_form(t, "table_namespace", {"namespaces": "finance"}))
    assert ops(answer) == ["CreateNamespace"]
    sm.aws.world.table_buckets[US, LAKE]["namespaces"]["finance"] = []
    refused(sm, t, answer)


def test_a_namespace_plan_on_a_bucket_deleted_after_the_plan_stops_the_apply(sm):
    t = tool(sm)
    answer = planned(t, bucket_form(t, "table_namespace", {"namespaces": "finance"}))
    del sm.aws.world.table_buckets[US, LAKE]
    refused(sm, t, answer)


def test_file_removal_changed_by_hand_after_the_plan_stops_the_apply(sm):
    t = tool(sm)
    answer = planned(t, bucket_form(t, "table_maintenance", {"unreferenced_days": "5", "noncurrent_days": "20"}))
    assert "PutTableBucketMaintenanceConfiguration" in ops(answer)
    sm.aws.world.table_buckets[US, LAKE]["maintenance"] = {"status": "disabled"}
    refused(sm, t, answer)


def test_tags_changed_by_hand_after_the_plan_stop_the_apply(sm):
    t = tool(sm)
    answer = planned(t, bucket_form(t, "table_namespace", {"namespaces": "finance"}))
    sm.aws.world.table_buckets[US, LAKE]["tags"]["Owner"] = "someone-else"
    refused(sm, t, answer)


def test_a_namespace_plan_applies_when_the_bucket_is_read_back_in_another_order(sm):
    t = tool(sm)
    answer = planned(t, bucket_form(t, "table_namespace", {"namespaces": "finance"}))
    b = sm.aws.world.table_buckets[US, LAKE]
    sm.aws.world.table_buckets[US, LAKE] = {**flip({k: v for k, v in b.items() if k != "namespaces"}),
                                             "namespaces": dict(reversed(list(b["namespaces"].items())))}
    r = apply(t, answer)
    assert r["status"] == "done", r


def test_delete_when_a_table_appeared_after_the_plan_stops_the_apply(sm):
    t = tool(sm)
    assert apply(t, planned(t, new_form(t, {"name": "web-lake", "namespaces": "sales"})))["status"] == "done"
    page = t.page("tables/web-lake", {"region": US}, ME)
    delete = next(a for a in page["actions"] if a["key"] == "delete-table-bucket")
    answer = planned(t, delete["plan"])
    sm.aws.world.table_buckets[US, "web-lake"]["namespaces"]["sales"] = ["orders"]
    refused(sm, t, answer, confirm="web-lake")
