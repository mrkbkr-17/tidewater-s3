"""G11 table buckets, S3 Tables (plan user-gaps.md, section G11). Offline: sample
mode's made-up account answers S3 Tables, Glue and KMS from memory (sample.FakeService). No boto3 session, no network."""

from __future__ import annotations

import io
import json
from dataclasses import replace

import pytest
from tidewater_toolkit.serve import NotFound, Person

from tidewater_s3 import cli
from tidewater_s3 import sample as SM
from tidewater_s3 import tables as T
from tidewater_s3.apply import apply_plan, needs_name
from tidewater_s3.aws import ALLOWED
from tidewater_s3.plan import Call, Plan, meaning
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.sample import Sample
from tidewater_s3.search_words import tab_words
from tidewater_s3.settings import Settings, SettingsError, from_dict
from tidewater_s3.setup import TABLES_IAM_ACTION, TABLES_NEVER, role_policy
from tidewater_s3.web import REQUEST_TYPE, BucketsTool

ME = Person("sam-rivera", "Sam", ("admin",))
LAKE = SM.SAMPLE_TABLE_BUCKET          # managed, us-east-1, four made-up tables, analytics on
HAND = SM.SAMPLE_HAND_TABLE_BUCKET     # made by hand, eu-west-1


@pytest.fixture
def sm(tmp_path, monkeypatch):
    import boto3

    def no_session(*a, **k):
        raise AssertionError("sample mode made a boto3 session")
    monkeypatch.setattr(boto3, "Session", no_session)
    monkeypatch.setattr(boto3, "client", no_session)
    s = Sample(Settings(), folder=tmp_path / "state")
    assert s.aws.world.seed_errors == []
    yield s
    s.close()


def acct(sm):
    return sm.aws.account_id()


def plan(sm, do, name="", region="", **kw):
    return T.plan_tables(sm.aws, acct(sm), sm.settings, do, name, region, **kw)


def run(sm, p, confirm=None):
    p = Plan.from_dict(json.loads(json.dumps(p.to_dict())), check_sum=False)     # through a plan file's shape
    return apply_plan(p, sm.aws.s3(p.region), acct(sm), confirm=confirm, settings=sm.settings,
                      target_for=lambda service, r: sm.aws.client(service, r))


def new(sm, name="web-lake", **kw):
    args = dict(owner="web", environment="dev", sensitivity="internal")
    args.update(kw)
    return plan(sm, "new", name, **args)


def bucket(sm, name, region="us-east-1"):
    return sm.aws.world.table_buckets[region, name]


def tool(sm):
    t = BucketsTool(sm.settings, sm.aws, sm.state)
    t.sample = True
    return t


def cli_run(sm, argv, monkeypatch):
    monkeypatch.setattr(cli.LAST_GOOD, "load", lambda path=None, **k: (sm.settings, "", []))
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(argv, aws=sm.aws, out=out, err=err, inp=io.StringIO(""))
    return code, out.getvalue(), err.getvalue()


# ------------------------------------------------------------ never table data

def test_the_allowed_calls_and_the_role_never_reach_table_data():
    assert set(ALLOWED["glue"]) == {"GetCatalog", "CreateCatalog", "DeleteCatalog"}
    assert {"CreateTableBucket", "DeleteTableBucket", "CreateNamespace", "ListTables"} <= set(ALLOWED["s3tables"])
    assert set(T.DATA_OPS).isdisjoint(ALLOWED["s3tables"])
    policy = role_policy(managed=["b-one"])
    allowed = {a for st in policy["Statement"] if st["Effect"] == "Allow" for a in st["Action"]}
    assert {f"s3tables:{op}" for op in T.DATA_OPS}.isdisjoint(allowed)
    never = next(st for st in policy["Statement"] if st.get("Sid") == "NeverTableData")
    assert never["Effect"] == "Deny" and set(never["Action"]) == set(TABLES_NEVER)
    assert {f"s3tables:{op}" for op in T.DATA_OPS} <= set(TABLES_NEVER)
    assert set(TABLES_IAM_ACTION) == set(ALLOWED["s3tables"]) | set(ALLOWED["glue"])


def test_sample_mode_refuses_a_data_call_before_it_is_sent(sm):
    with pytest.raises(Exception) as e:
        sm.aws.client("s3tables", "us-east-1").get_table_data(tableARN="x")
    assert "get_table_data" in str(e.value).lower() or "GetTableData" in str(e.value)


# ------------------------------------------------------------ the request

@pytest.mark.parametrize("name,why", [
    ("ab", "3 to 63"), ("Sales", "3 to 63"), ("-sales", "3 to 63"), ("sales_lake", "3 to 63"), ("x" * 64, "3 to 63"),
    ("aws-lake", "may not start"), ("xn--lake", "may not start"), ("lake--table-s3", "may not end"),
    ("lake-s3alias", "may not end")])
def test_bad_names_are_refused_before_aws(name, why):
    with pytest.raises(PlanRefused) as e:
        T.check_request("delete", Settings(), name)
    assert why in e.value.problems["name"]


def test_new_needs_owner_environment_sensitivity_and_known_storage():
    with pytest.raises(PlanRefused) as e:
        T.check_request("new", Settings(), "lake-one", owner="Bad Owner", environment="x", sensitivity="y", storage="glacier")
    assert set(e.value.problems) == {"owner", "environment", "sensitivity", "storage"}


@pytest.mark.parametrize("days", [0, 3651, "ten", True, "  "])
def test_days_must_be_whole_and_in_range(days):
    with pytest.raises(PlanRefused):
        T.check_request("maintenance", Settings(), "lake-one", unreferenced_days=days if days != "  " else "x")


def test_namespaces_are_checked_counted_and_kept_once():
    assert T.check_request("namespace", Settings(), "lake-one", namespaces="sales, web sales")["namespaces"] == ["sales", "web"]
    for bad in ("Sales", "aws_x", "_x", "x_", "a-b"):
        with pytest.raises(PlanRefused):
            T.check_request("namespace", Settings(), "lake-one", namespaces=[bad])
    with pytest.raises(PlanRefused):
        T.check_request("namespace", Settings(), "lake-one", namespaces=[])
    with pytest.raises(PlanRefused):
        T.check_request("namespace", Settings(), "lake-one", namespaces=[f"n{i}" for i in range(21)])


def test_other_request_refusals():
    s = Settings()
    for kw in ({"do": "rename"}, {"do": "analytics", "choice": "maybe"}, {"do": "maintenance", "choice": "maybe"}):
        do = kw.pop("do")
        with pytest.raises(PlanRefused):
            T.check_request(do, s, "lake-one", **kw)
    with pytest.raises(PlanRefused) as e:
        T.check_request("delete", s, "lake-one", "mars-1")
    assert "not a region in service" in e.value.problems["region"]
    assert T.check_request("analytics", s, choice="off") == {"do": "analytics", "choice": "off", "region": "us-east-1"}
    assert T.check_request("new", s, "lake-one", owner="a", environment="dev", sensitivity="internal",
                           choice="off")["removal"] == {"status": "disabled"}


# ------------------------------------------------------------ new

def test_new_plan_makes_the_bucket_with_tags_file_removal_and_namespaces(sm):
    p = new(sm, namespaces=["clicks"], unreferenced_days=5, noncurrent_days=20, storage="intelligent-tiering")
    assert [c.operation for c in p.calls] == ["CreateTableBucket", "PutTableBucketMaintenanceConfiguration",
                                              "CreateNamespace"]
    create = p.calls[0].parameters
    assert create["encryptionConfiguration"] == {"sseAlgorithm": "AES256"}
    assert create["storageClassConfiguration"] == {"storageClass": "INTELLIGENT_TIERING"}
    assert create["tags"] == {"ManagedBy": sm.settings.managed_by, "Owner": "web", "Environment": "dev",
                              "DataSensitivity": "internal", "TwFileRemoval": "5/20"}
    assert p.calls[1].parameters["value"] == {"status": "enabled", "settings": {
        "icebergUnreferencedFileRemoval": {"unreferencedDays": 5, "nonCurrentDays": 20}}}
    assert p.action == "tables" and not needs_name(p) and p.region == "us-east-1"
    assert any("never reads or writes table data" in n for n in p.notes)
    assert any("$0.0265" in n for n in p.notes)
    r = run(sm, p)
    assert r.status == "done", r.message
    b = bucket(sm, "web-lake")
    assert b["namespaces"] == {"clicks": []} and b["storage_class"] == "INTELLIGENT_TIERING"


def test_new_with_file_removal_off_records_off(sm):
    p = new(sm, choice="off")
    assert p.calls[1].parameters["value"] == {"status": "disabled"}
    assert run(sm, p).status == "done"
    assert bucket(sm, "web-lake")["tags"]["TwFileRemoval"] == "off"
    assert T.show(sm.aws, acct(sm), sm.settings, "web-lake")["status"] == "ok"


def test_a_name_already_used_in_the_region_is_refused(sm):
    with pytest.raises(PlanRefused) as e:
        new(sm, LAKE)
    assert "already" in e.value.problems["name"]


def test_kms_sensitivity_uses_the_region_key_and_opens_it_to_maintenance_once(sm):
    p = new(sm, "ledger-lake", owner="finance", sensitivity="confidential")
    assert [c.operation for c in p.calls][:2] == ["PutKeyPolicy", "CreateTableBucket"]
    assert p.calls[0].service == "kms"
    doc = json.loads(p.calls[0].parameters["Policy"])
    st = next(s for s in doc["Statement"] if s.get("Sid") == T.KEY_SID)
    assert st["Principal"] == {"Service": T.MAINTENANCE_PRINCIPAL}
    assert st["Condition"]["StringEquals"]["aws:SourceAccount"] == acct(sm)
    key = p.calls[1].parameters["encryptionConfiguration"]
    assert key["sseAlgorithm"] == "aws:kms" and ":key/" in key["kmsKeyArn"]
    assert any(T.KEY_SID in n for n in p.notes)
    r = run(sm, p)
    assert r.status == "done", r.message
    # The key now lets maintenance in: a second KMS table bucket asks nothing of the key.
    again = new(sm, "ledger-lake-two", owner="finance", sensitivity="confidential")
    assert [c.operation for c in again.calls][0] == "CreateTableBucket"
    assert run(sm, again).status == "done"
    assert T.show(sm.aws, acct(sm), sm.settings, "ledger-lake")["encryption"]["algorithm"] == "aws:kms"


def test_kms_sensitivity_without_a_key_for_the_region_is_refused(sm):
    sm.settings = replace(sm.settings, kms_keys={})
    with pytest.raises(PlanRefused) as e:
        new(sm, "ledger-lake", sensitivity="confidential")
    assert "needs a KMS key" in e.value.problems["sensitivity"]


def test_new_with_analytics_turns_it_on_and_needs_no_name(sm):
    p = new(sm, "eu-lake", region="eu-west-1", analytics=True)
    assert p.calls[-1].operation == "CreateCatalog" and p.calls[-1].service == "glue"
    cat = p.calls[-1].parameters["CatalogInput"]
    assert cat["FederatedCatalog"] == {"Identifier": f"arn:aws:s3tables:eu-west-1:{acct(sm)}:bucket/*",
                                       "ConnectionName": "aws:s3tables"}
    assert cat["CreateTableDefaultPermissions"][0]["Principal"]["DataLakePrincipalIdentifier"] == "IAM_ALLOWED_PRINCIPALS"
    assert not needs_name(p) and any("Lake Formation" in n for n in p.notes)
    assert run(sm, p).status == "done"
    assert "eu-west-1" in sm.aws.world.catalogs
    # Already on where the sample's lake is: a note, no call.
    p = new(sm, "more-lake", analytics=True)
    assert "CreateCatalog" not in [c.operation for c in p.calls] and not needs_name(p)
    assert any("already on (made by this tool)" in n for n in p.notes)


# ------------------------------------------------------------ namespace, maintenance, delete

def test_namespace_add_skips_those_there(sm):
    p = plan(sm, "namespace", LAKE, namespaces=["sales", "finance"])
    assert [c.parameters["namespace"] for c in p.calls] == [["finance"]]
    assert any("sales is already there" in n for n in p.notes)
    assert run(sm, p).status == "done"
    p = plan(sm, "namespace", LAKE, namespaces=["sales"])
    assert p.calls == () and p.notes[0].startswith("Nothing to do")


def test_maintenance_changes_and_records_file_removal(sm):
    p = plan(sm, "maintenance", LAKE, choice="on", unreferenced_days=7, noncurrent_days=30)
    assert [c.operation for c in p.calls] == ["PutTableBucketMaintenanceConfiguration", "TagResource"]
    assert run(sm, p).status == "done"
    assert bucket(sm, LAKE)["tags"]["TwFileRemoval"] == "7/30"
    p = plan(sm, "maintenance", LAKE, choice="off")
    assert any("billed" in n for n in p.notes)
    assert run(sm, p).status == "done"
    assert plan(sm, "maintenance", LAKE, choice="off").calls == ()


def test_a_plan_is_refused_when_the_bucket_changed_since(sm):
    p = plan(sm, "maintenance", LAKE, choice="off")
    bucket(sm, LAKE)["maintenance"] = {"status": "enabled", "settings": {
        "icebergUnreferencedFileRemoval": {"unreferencedDays": 9, "nonCurrentDays": 9}}}
    r = run(sm, p)
    assert r.status == "refused" and "changed after the plan" in r.message and r.calls == []


def test_show_reports_hand_changes_against_the_record(sm):
    b = bucket(sm, LAKE)
    b["maintenance"] = {"status": "disabled"}
    del b["tags"]["Owner"]
    doc = T.show(sm.aws, acct(sm), sm.settings, LAKE)
    assert doc["status"] == "differs"
    assert {d["setting"] for d in doc["differences"]} == {"tag Owner", "file removal"}
    b["tags"]["TwFileRemoval"] = "soon"
    assert any(d["setting"] == "tag TwFileRemoval" for d in T.show(sm.aws, acct(sm), sm.settings, LAKE)["differences"])
    assert "Differs:" in T.show_text(T.show(sm.aws, acct(sm), sm.settings, LAKE))


def test_show_says_a_confidential_bucket_without_kms_differs(sm):
    bucket(sm, LAKE)["tags"]["DataSensitivity"] = "confidential"
    doc = T.show(sm.aws, acct(sm), sm.settings, LAKE)
    assert any(d["setting"] == "encryption" for d in doc["differences"])


def test_delete_refuses_a_bucket_with_tables(sm):
    with pytest.raises(PlanRefused) as e:
        plan(sm, "delete", LAKE)
    assert "still holds 4 tables" in e.value.problems["name"]


def test_delete_an_empty_bucket_removes_its_namespaces_then_it_with_the_name_typed(sm):
    assert run(sm, new(sm, namespaces=["a", "b"])).status == "done"
    p = plan(sm, "delete", "web-lake")
    assert [c.operation for c in p.calls] == ["DeleteNamespace", "DeleteNamespace", "DeleteTableBucket"]
    assert needs_name(p)
    r = run(sm, p, confirm="wrong")
    assert r.status == "refused" and ("us-east-1", "web-lake") in sm.aws.world.table_buckets
    assert run(sm, p, confirm="web-lake").status == "done"
    assert ("us-east-1", "web-lake") not in sm.aws.world.table_buckets


def test_a_bucket_made_by_hand_is_listed_only(sm):
    for do, kw in (("namespace", {"namespaces": ["x"]}), ("maintenance", {}), ("delete", {})):
        with pytest.raises(PlanRefused) as e:
            plan(sm, do, HAND, **kw)
        assert "not made by this tool" in e.value.problems["name"]
    doc = T.show(sm.aws, acct(sm), sm.settings, HAND)
    assert doc["status"] == "by hand" and doc["region"] == "eu-west-1" and doc["differences"] == []


def test_a_missing_bucket_is_refused(sm):
    with pytest.raises(PlanRefused):
        plan(sm, "maintenance", "no-such-lake")
    with pytest.raises(PlanRefused):
        plan(sm, "maintenance", "no-such-lake", "us-east-1")
    with pytest.raises(PlanRefused):
        T.show(sm.aws, acct(sm), sm.settings, "no-such-lake", "us-east-1")


# ------------------------------------------------------------ analytics

def test_analytics_off_removes_only_the_tools_catalog(sm):
    p = plan(sm, "analytics", choice="off")
    assert p.bucket == T.CATALOG and [c.operation for c in p.calls] == ["DeleteCatalog"] and not needs_name(p)
    assert run(sm, p, confirm=T.CATALOG).status == "done"
    assert plan(sm, "analytics", choice="off").calls == ()
    sm.aws.world.catalogs["us-east-1"] = {"Name": T.CATALOG, "Parameters": {}}      # turned on in the AWS console
    with pytest.raises(PlanRefused) as e:
        plan(sm, "analytics", choice="off")
    assert "outside this tool" in e.value.problems["choice"]
    p = plan(sm, "analytics", choice="on")
    assert p.calls == () and "made outside this tool" in p.notes[0]


# ------------------------------------------------------------ apply's guards

def test_a_tables_plan_makes_only_tables_calls_and_no_other_plan_makes_them(sm):
    p = new(sm)
    bad = replace(p, calls=p.calls + (Call("PutBucketPolicy", {"Bucket": "x", "Policy": "{}"}, "a policy"),))
    assert run(sm, bad).status == "refused"
    sneaky = replace(p, action="change")
    r = run(sm, sneaky)
    assert r.status == "refused" and "tables plan" in r.message


def test_no_target_access_refuses(sm):
    r = apply_plan(new(sm), sm.aws.s3("us-east-1"), acct(sm), settings=sm.settings, target_for=None)
    assert r.status == "refused"


def test_a_failed_call_stops_and_says_so(sm, monkeypatch):
    p = new(sm, namespaces=["a"])

    def broken(**kw):
        raise SM.SampleError("ServiceUnavailableException", "made-up")
    real = sm.aws.client

    def client(service, region):
        c = real(service, region)
        if service == "s3tables":
            class Wrap:
                def __getattr__(self, name):
                    return broken if name == "create_namespace" else getattr(c, name)
            return Wrap()
        return c
    r = apply_plan(p, sm.aws.s3("us-east-1"), acct(sm), settings=sm.settings, target_for=client)
    assert r.status == "failed" and "Adding the namespace failed" in r.message
    assert [c["ok"] for c in r.calls] == [True, True, False]


# ------------------------------------------------------------ list

def test_listing_covers_every_region_and_names_the_integration(sm):
    doc = T.listing(sm.aws, acct(sm), sm.settings)
    assert [(b["name"], b["region"], b["managed"]) for b in doc["buckets"]] == [(LAKE, "us-east-1", True),
                                                                                (HAND, "eu-west-1", False)]
    assert doc["analytics"] == {"us-east-1": "on (made by this tool)", "eu-west-1": "off"}
    assert "by hand (listed only)" in T.list_text(doc)
    one = T.listing(sm.aws, acct(sm), sm.settings, "eu-west-1")
    assert [b["name"] for b in one["buckets"]] == [HAND]


def test_listing_says_which_region_could_not_be_read(sm, monkeypatch):
    real = sm.aws.client

    def client(service, region):
        if service == "s3tables" and region == "eu-west-1":
            class Down:
                def list_table_buckets(self, **kw):
                    raise SM.SampleError("AccessDeniedException", "no")
            return Down()
        return real(service, region)
    monkeypatch.setattr(sm.aws, "client", client)
    doc = T.listing(sm.aws, acct(sm), sm.settings)
    assert doc["errors"] == {"eu-west-1": "AccessDeniedException"}
    assert "could not be read" in T.list_text(doc)
    assert T.list_text({"buckets": [], "analytics": {}, "errors": {}}).startswith("No table buckets")


# ------------------------------------------------------------ command line

def test_cli_list_show_plan_and_apply(sm, monkeypatch, tmp_path):
    code, out, _ = cli_run(sm, ["tables", "list", "--json"], monkeypatch)
    assert code == 0 and json.loads(out)["buckets"][0]["name"] == LAKE
    code, out, _ = cli_run(sm, ["tables", "show", LAKE], monkeypatch)
    assert code == 0 and "4 tables" in out and "never reads table data" in out
    plan_file = tmp_path / "lake.json"
    code, out, _ = cli_run(sm, ["tables", "new", "cli-lake", "--owner", "web", "--environment", "dev",
                                "--sensitivity", "internal", "--namespace", "a", "--plan-file", str(plan_file)],
                           monkeypatch)
    assert code == 0 and out.startswith("New table bucket cli-lake in us-east-1") and "Dry run" in out
    code, out, _ = cli_run(sm, ["apply", str(plan_file)], monkeypatch)
    assert code == 0 and "made and read back" in out
    code, out, _ = cli_run(sm, ["tables", "delete", "cli-lake", "--apply"], monkeypatch)
    assert code == 1 and "--confirm cli-lake" in out + _
    code, out, _ = cli_run(sm, ["tables", "delete", "cli-lake", "--apply", "--confirm", "cli-lake"], monkeypatch)
    assert code == 0 and "deleted" in out


@pytest.mark.parametrize("argv", [["tables", "list", "x"], ["tables", "show"], ["tables", "namespace", LAKE, "remove", "x"],
                                  ["tables", "maintenance", LAKE, "maybe"], ["tables", "analytics", "maybe"],
                                  ["tables", "delete"]])
def test_cli_wrong_words_say_the_usage(sm, monkeypatch, argv):
    code, out, err = cli_run(sm, argv, monkeypatch)
    assert code == 1 and "tw-s3 tables" in out + err


def test_cli_namespace_maintenance_and_analytics(sm, monkeypatch):
    code, out, _ = cli_run(sm, ["tables", "namespace", LAKE, "add", "finance", "--apply"], monkeypatch)
    assert code == 0 and out.startswith(f"Namespaces in {LAKE}")
    code, out, _ = cli_run(sm, ["tables", "maintenance", LAKE, "on", "--unreferenced-days", "4", "--apply"], monkeypatch)
    assert code == 0 and bucket(sm, LAKE)["tags"]["TwFileRemoval"] == "4/10"
    code, out, _ = cli_run(sm, ["tables", "analytics", "on", "--region", "eu-west-1"], monkeypatch)
    assert code == 0 and out.startswith(f"Analytics catalog {T.CATALOG} in eu-west-1")


# ------------------------------------------------------------ console

def test_the_tables_tab_lists_buckets_with_filters_and_analytics_actions(sm):
    t = tool(sm)
    assert {"key": f"{sm.settings.plugin_id}-tables", "label": "Tables", "who": ["everyone"],
            "page": {"kind": "list", "source": "/v1/pages/tables"},
            "words": tab_words(sm.settings.plugin_id, f"{sm.settings.plugin_id}-tables")} in t.manifest()["tabs"]
    page = t.page("tables", {}, ME)
    assert page["example"] is True and [r["title"] for r in page["rows"]] == [LAKE, HAND]
    assert page["rows"][0]["open"] == f"/v1/pages/tables/{LAKE}?region=us-east-1"
    assert {f["key"] for f in page["filters"]} == {"region", "made", "sensitivity", "owner", "environment"}
    labels = [a["label"] for a in page["actions"]]
    assert labels == ["New table bucket", "Turn off analytics in us-east-1", "Turn on analytics in eu-west-1"]
    assert not any("confirm_name" in a for a in page["actions"])      # on or off, no name is typed
    assert [r["title"] for r in t.page("tables", {"q": "eu-west"}, ME)["rows"]] == [HAND]


def test_the_tables_list_pages_a_thousand_buckets(sm):
    for i in range(130):
        SM.FakeService(sm.aws.world, "s3tables", "us-east-1").create_table_bucket(name=f"lake-{i:04d}")
    t = tool(sm)
    page = t.page("tables", {}, ME)
    assert len(page["rows"]) == 101 and page["rows"][-1]["key"] == "next"
    rest = t.page("tables", {"after": "100"}, ME)
    assert len(rest["rows"]) == 32 and t.page("tables", {"after": "x"}, ME)["rows"][0]["title"] == LAKE


def test_a_table_bucket_page_shows_its_settings_and_actions(sm):
    t = tool(sm)
    page = t.page(f"tables/{LAKE}", {"region": "us-east-1"}, ME)
    facts = {f["label"]: f["value"] for f in page["facts"]}
    assert facts["Tables"] == "4 tables" and facts["Namespaces"] == "2 namespaces"
    assert facts["Compaction and snapshot expiry"] == "Per table, on by default"
    assert [a["label"] for a in page["actions"]] == ["Add namespaces", "Change file removal"]     # not empty: no Delete
    hand = t.page(f"tables/{HAND}", {}, ME)
    assert hand["actions"] == [] and hand["status"].startswith("Made by hand")
    with pytest.raises(NotFound):
        t.page("tables/no-such-lake", {}, ME)
    with pytest.raises(NotFound):
        t.page(f"tables/{LAKE}", {"region": "mars-1"}, ME)


def test_forms_plan_and_apply_through_the_console(sm):
    t = tool(sm)
    form = t.form(f"{REQUEST_TYPE}_table_bucket", {}, ME)
    assert [f["key"] for f in form["fields"]][:6] == ["name", "project", "environment", "region", "sensitivity", "tags"]
    assert form["submit"]["plan"]["action"] == "tables"
    answer = t.plan({"action": "tables", "fields": {"do": "new", "name": "web-lake", "region": "us-east-1",
                                                    "owner": "web", "environment": "dev", "sensitivity": "internal",
                                                    "namespaces": "a, b", "file_removal": "on",
                                                    "unreferenced_days": "4", "noncurrent_days": "8"}}, ME)
    assert answer["status"] == "planned" and answer["confirm_name"] is None
    assert t.apply({"plan": answer["plan"]}, ME)["status"] == "done"
    assert bucket(sm, "web-lake")["tags"]["TwFileRemoval"] == "4/8"
    page = t.page("tables/web-lake", {"region": "us-east-1"}, ME)
    delete = next(a for a in page["actions"] if a["key"] == "delete-table-bucket")
    assert delete["confirm_name"] == "web-lake"
    for key in ("table_namespace", "table_maintenance"):
        f = t.form(f"{REQUEST_TYPE}_{key}", {"bucket": "web-lake", "region": "us-east-1"}, ME)
        assert f["submit"]["plan"]["bucket"] == "web-lake"
    with pytest.raises(PlanRefused):
        t.form(f"{REQUEST_TYPE}_table_namespace", {}, ME)
    answer = t.plan({"action": "tables", "bucket": "web-lake", "fields": {"do": "maintenance", "choice": "off",
                                                                         "region": "us-east-1"}}, ME)
    assert t.apply({"plan": answer["plan"]}, ME)["status"] == "done"
    answer = t.plan({**delete["plan"]}, ME)
    with pytest.raises(PlanRefused):
        t.apply({"plan": answer["plan"]}, ME)
    assert t.apply({"plan": answer["plan"], "confirm": "web-lake"}, ME)["status"] == "done"
    assert sm.state.entry("web-lake") is None          # a table bucket never becomes a bucket entry
    with pytest.raises(Exception):
        t.plan({"action": "tables", "fields": {"do": "rename"}}, ME)
    for do in ("namespace", "maintenance", "delete"):
        with pytest.raises(PlanRefused) as e:
            t.plan({"action": "tables", "fields": {"do": do}}, ME)
        assert "bucket" in e.value.problems


# ------------------------------------------------------------ settings

def test_settings_are_checked():
    s = from_dict({"tables_unreferenced_days": 5, "tables_storage_class": "intelligent-tiering"})
    assert s.tables_unreferenced_days == 5
    for bad in ({"tables_unreferenced_days": 0}, {"tables_noncurrent_days": 4000}, {"tables_storage_class": "glacier"},
                {"tables_cents_per_hundred_gb_month": -1}, {"tables_noncurrent_days": True}):
        with pytest.raises(SettingsError):
            from_dict(bad)


def console_submit(form, answers):
    """What the console sends for a form (contract: {...submit.plan, fields}): every field's default, the typed
    answers over them, and submit.plan's own fields dropped."""
    fields = {f["key"]: f.get("default", "") for f in form["fields"]}
    fields.update(answers)
    return {**form["submit"]["plan"], "fields": fields}


def test_the_forms_plan_exactly_as_the_console_sends_them(sm):
    # The form was refused once with "do: pick one of new, namespace, ...": the fixed do: new sat in
    # submit.plan.fields, which the console replaces with the form's answers. It is a hidden field now.
    t = tool(sm)
    form = t.form(f"{REQUEST_TYPE}_table_bucket", {}, ME)
    assert {"key": "do", "label": "do", "kind": "hidden", "default": "new"} in form["fields"]
    answer = t.plan(console_submit(form, {"name": "web-lake", "owner": "web", "environment": "dev",
                                          "sensitivity": "internal"}), ME)
    assert answer["status"] == "planned", answer
    assert t.apply({"plan": answer["plan"]}, ME)["status"] == "done"
    ns = t.form(f"{REQUEST_TYPE}_table_namespace", {"bucket": "web-lake", "region": "us-east-1"}, ME)
    answer = t.plan(console_submit(ns, {"namespaces": "sales"}), ME)
    assert answer["status"] == "planned", answer
    mt = t.form(f"{REQUEST_TYPE}_table_maintenance", {"bucket": "web-lake", "region": "us-east-1"}, ME)
    answer = t.plan(console_submit(mt, {}), ME)
    assert answer["status"] in ("planned", "nothing to do"), answer


def test_a_fixed_value_already_asked_by_the_form_is_not_added_twice():
    from tidewater_s3.web import carry_fixed_fields
    form = {"fields": [{"key": "region", "kind": "choice"}], "submit": {"plan": {"fields": {"do": "x", "region": "r",
                                                                                          "odd": {"a": 1}}}}}
    keys = [f["key"] for f in carry_fixed_fields(form)["fields"]]
    assert keys == ["region", "do"]
    assert carry_fixed_fields({"fields": [], "submit": {"plan": {}}})["fields"] == []


def test_a_new_table_bucket_plan_applies_after_the_trip_through_the_console(sm):
    # Apply on New table bucket was refused once with "changed after the plan was made" although nothing had.
    t = tool(sm)
    f = t.form(f"{REQUEST_TYPE}_table_bucket", {}, ME)
    a = t.plan(console_submit(f, {"name": "test-table-s3", "owner": "mark", "environment": "dev",
                                  "sensitivity": "internal"}), ME)
    assert a["status"] == "planned"
    r = t.apply({"plan": json.loads(json.dumps(a["plan"]))}, ME)
    assert r["status"] == "done", r


def test_a_key_policy_read_back_in_another_key_order_is_not_a_change(sm):
    # Seen live 2026-12-18: KMS returns the same key policy with its keys in a different order from one read to the
    # next, so Apply was refused "changed after the plan was made" although nothing had.
    region = "us-east-1"
    doc = {"Version": "2012-10-17", "Id": "key-default-1", "Statement": [
        {"Sid": "Enable IAM User Permissions", "Effect": "Allow", "Principal": {"AWS": f"arn:aws:iam::{acct(sm)}:root"},
         "Action": "kms:*", "Resource": "*"},
        {"Sid": "Other", "Effect": "Allow", "Principal": {"AWS": "*"}, "Action": "kms:Decrypt", "Resource": "*",
         "Condition": {"StringEquals": {"kms:ViaService": "s3.us-east-1.amazonaws.com", "aws:PrincipalAccount": acct(sm)}}}]}
    sm.aws.world.key_policies[region] = json.dumps(doc)
    p = new(sm, "ledger-lake", owner="finance", sensitivity="confidential")
    flipped = dict(doc, Statement=[doc["Statement"][0], {**doc["Statement"][1], "Condition": {"StringEquals": dict(
        reversed(list(doc["Statement"][1]["Condition"]["StringEquals"].items())))}}])
    sm.aws.world.key_policies[region] = json.dumps(dict(reversed(list(flipped.items()))))
    assert run(sm, p).status == "done"


def test_a_real_change_to_the_key_policy_still_stops_the_apply(sm):
    p = new(sm, "ledger-lake", owner="finance", sensitivity="confidential")
    doc = json.loads(p.calls[0].parameters["Policy"])
    doc["Statement"] = [s for s in doc["Statement"] if s.get("Sid") != T.KEY_SID] + [
        {"Sid": "Added", "Effect": "Allow", "Principal": {"AWS": "*"}, "Action": "kms:Decrypt", "Resource": "*"}]
    sm.aws.world.key_policies["us-east-1"] = json.dumps(doc)
    r = run(sm, p)
    assert r.status == "refused" and "changed after the plan" in r.message


def test_meaning_reads_policy_text_by_content():
    a = meaning({"Policy": '{"a": 1, "b": {"c": 2, "d": 3}}', "x": "{not json"})
    b = meaning({"Policy": '{"b": {"d": 3, "c": 2}, "a": 1}', "x": "{not json"})
    assert a == b and meaning('[1]') == '[1]'
    assert meaning({"Policy": '{"s": [1, 2]}'}) != meaning({"Policy": '{"s": [2, 1]}'})
