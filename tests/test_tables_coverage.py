"""Table buckets coverage: names, namespaces, days, regions, encryption and
the region key's policy, file removal, reading, read-back, refusals, list and show words. Offline: sample mode's made-up
account answers S3 Tables, Glue and KMS from memory. No boto3 session, no network."""

from __future__ import annotations

import io
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest
from tidewater_toolkit.serve import NotFound, Person

from tidewater_s3 import cli
from tidewater_s3 import sample as SM
from tidewater_s3 import tables as T
from tidewater_s3.apply import apply_plan
from tidewater_s3.plan import Plan
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings, from_dict
from tidewater_s3.web import BucketsTool

ME = Person("sam-rivera", "Sam", ("admin",))
LAKE = SM.SAMPLE_TABLE_BUCKET          # managed, us-east-1, four made-up tables, analytics on
HAND = SM.SAMPLE_HAND_TABLE_BUCKET     # made by hand, eu-west-1
OTHER_THREE = "\N{ARABIC-INDIC DIGIT THREE}"
SUPER_TWO = "\N{SUPERSCRIPT TWO}"


@pytest.fixture
def sm(tmp_path, monkeypatch):
    import boto3

    def no_session(*a, **k):
        raise AssertionError("sample mode made a boto3 session")
    monkeypatch.setattr(boto3, "Session", no_session)
    monkeypatch.setattr(boto3, "client", no_session)
    s = Sample(Settings(), folder=tmp_path / "state")
    yield s
    s.close()


def acct(sm):
    return sm.aws.account_id()


def plan(sm, do, name="", region="", **kw):
    return T.plan_tables(sm.aws, acct(sm), sm.settings, do, name, region, **kw)


def run(sm, p, confirm=None, target_for=None):
    p = Plan.from_dict(json.loads(json.dumps(p.to_dict())))
    return apply_plan(p, sm.aws.s3(p.region), acct(sm), confirm=confirm, settings=sm.settings,
                      target_for=target_for or (lambda service, r: sm.aws.client(service, r)))


def new(sm, name="web-lake", **kw):
    args = dict(owner="web", environment="dev", sensitivity="internal")
    args.update(kw)
    return plan(sm, "new", name, **args)


def bucket(sm, name, region="us-east-1"):
    return sm.aws.world.table_buckets[region, name]


def wrapped(sm, service_name, **methods):
    """target_for whose service_name client answers the given methods itself and passes the rest on."""
    real = sm.aws.client

    def target(service, region):
        c = real(service, region)
        if service != service_name:
            return c

        class Wrap:
            def __getattr__(self, name):
                return methods[name] if name in methods else getattr(c, name)
        return Wrap()
    return target


def cli_run(sm, argv, monkeypatch):
    monkeypatch.setattr(cli.LAST_GOOD, "load", lambda path=None, **k: (sm.settings, "", []))
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(argv, aws=sm.aws, out=out, err=err, inp=io.StringIO(""))
    return code, out.getvalue(), err.getvalue()


ROOT = {"Sid": "Root", "Effect": "Allow", "Principal": {"AWS": "ROOT"}, "Action": "kms:*", "Resource": "*"}


def root(sm):
    return {**ROOT, "Principal": {"AWS": f"arn:aws:iam::{acct(sm)}:root"}}


# ------------------------------------------------------------ names

@pytest.mark.parametrize("name", ["abc", "a" * 63, "1-2", "lake-2026", "awe-lake", "table-s3-lake", "a-s3alias-b"])
def test_good_names_pass(name):
    assert T.name_problem(name) is None


@pytest.mark.parametrize("name,why", [
    ("", "3 to 63"), ("a", "3 to 63"), ("lake-", "3 to 63"), ("la.ke", "3 to 63"), ("la ke", "3 to 63"),
    ("lake\n", "3 to 63"), ("laké", "3 to 63"), ("ｌａｋｅ", "3 to 63"), ("LAKE", "3 to 63"),
    ("sthree-lake", "may not start"), ("amzn-s3-demo-lake", "may not start"), ("awslake", "may not start"),
    ("lake--ol-s3", "may not end"), ("lake--x-s3", "may not end")])
def test_bad_names_say_why(name, why):
    assert why in T.name_problem(name)


def test_a_name_is_trimmed_and_an_empty_one_asked_for():
    assert T.check_request("delete", Settings(), "  lake-one  ")["name"] == "lake-one"
    with pytest.raises(PlanRefused) as e:
        T.check_request("delete", Settings(), "   ")
    assert e.value.problems["name"] == "name the table bucket"
    with pytest.raises(PlanRefused) as e:
        T.check_request("delete", Settings(), "Bad")
    assert e.value.problems["name"].startswith("'Bad': ")


# ------------------------------------------------------------ days

@pytest.mark.parametrize("days,n", [(1, 1), (3650, 3650), ("7", 7), (" 7 ", 7), ("0005", 5)])
def test_days_taken(days, n):
    req = T.check_request("maintenance", Settings(), "lake-one", unreferenced_days=days, noncurrent_days=days)
    assert req["removal"] == {"status": "enabled", "unreferenced_days": n, "noncurrent_days": n}


@pytest.mark.parametrize("days", ["1_0", "+5", "-1", OTHER_THREE, SUPER_TWO, "3.0", 3.0, 2.5, "1e2", "12345",
                                  "99999999", [3], {"d": 3}, False])
def test_days_refused_unless_whole_ascii_and_in_range(days):
    with pytest.raises(PlanRefused) as e:
        T.check_request("maintenance", Settings(), "lake-one", unreferenced_days=days)
    assert list(e.value.problems) == ["unreferenced_days"]
    assert e.value.problems["unreferenced_days"].endswith("whole days, 1 to 3650")


def test_days_left_out_come_from_the_settings():
    s = from_dict({"tables_unreferenced_days": 6, "tables_noncurrent_days": 12})
    for missing in (None, ""):
        req = T.check_request("maintenance", s, "lake-one", unreferenced_days=missing, noncurrent_days=missing)
        assert req["removal"] == {"status": "enabled", "unreferenced_days": 6, "noncurrent_days": 12}
    off = T.check_request("maintenance", s, "lake-one", choice="off", unreferenced_days="junk")
    assert off["removal"] == {"status": "disabled"}       # days are not asked for when it is off


# ------------------------------------------------------------ regions

def test_star_is_never_a_region_itself():
    s = from_dict({"regions": ["us-east-1", "*"]})
    for bad in ("*", "Us-East-1", "../x", "us-east-1 x", "cn-north-1", "us-east"):
        with pytest.raises(PlanRefused) as e:
            T.check_request("delete", s, "lake-one", bad)
        assert "not a region in service" in e.value.problems["region"]
    assert T.check_request("delete", s, "lake-one", "ap-south-2")["region"] == "ap-south-2"
    assert T.check_request("new", s, "lake-one", owner="a", environment="dev",
                           sensitivity="internal")["region"] == "us-east-1"      # the first region, not "*"
    assert T.regions(s) == ["us-east-1"]


def test_show_and_list_refuse_a_region_not_in_service(sm):
    with pytest.raises(PlanRefused) as e:
        T.show(sm.aws, acct(sm), sm.settings, LAKE, "mars-1")
    assert "not a region in service" in e.value.problems["region"]
    with pytest.raises(PlanRefused):
        T.listing(sm.aws, acct(sm), sm.settings, "*")
    with pytest.raises(PlanRefused):
        T.show(sm.aws, acct(sm), sm.settings, "Bad Name")


def test_the_console_page_refuses_star_as_a_region(sm):
    t = BucketsTool(sm.settings, sm.aws, sm.state)
    t.sample = True
    with pytest.raises(NotFound):
        t.page(f"tables/{LAKE}", {"region": "*"}, ME)


def test_cli_show_with_a_region_not_in_service_is_one_plain_line(sm, monkeypatch):
    code, out, err = cli_run(sm, ["tables", "show", LAKE, "--region", "mars-1"], monkeypatch)
    assert code == 1 and "not a region in service" in out + err and "Traceback" not in out + err


def test_cli_days_in_other_digits_are_refused(sm, monkeypatch):
    code, out, err = cli_run(sm, ["tables", "maintenance", LAKE, "on", "--unreferenced-days", OTHER_THREE], monkeypatch)
    assert code == 1 and "whole days" in out + err


# ------------------------------------------------------------ namespaces

def test_namespaces_in_every_shape():
    s = Settings()
    ns = lambda v: T.check_request("namespace", s, "lake-one", namespaces=v)["namespaces"]   # noqa: E731
    assert ns("a\nb\tc,,d") == ["a", "b", "c", "d"]
    assert ns(("x", "x", " y ")) == ["x", "y"]
    assert ns([1, 22]) == ["1", "22"]
    assert ns(["a" * 255]) == ["a" * 255]
    assert ns([f"n{i}" for i in range(20)] + ["n0"]) == [f"n{i}" for i in range(20)]   # 20 after doubles go
    for bad in ("a" * 256, "aws", "awsdata", "sales-eu", "sales.eu", "ünits", "ab_", "_"):
        with pytest.raises(PlanRefused) as e:
            T.check_request("namespace", s, "lake-one", namespaces=[bad])
        assert "lower case letters, digits and underscores" in e.value.problems["namespaces"]
    with pytest.raises(PlanRefused):
        T.check_request("namespace", s, "lake-one", namespaces=" , ")


def test_new_with_namespaces_lists_them_in_order_and_expects_them_sorted(sm):
    p = new(sm, namespaces="zeta, alpha")
    assert [c.parameters["namespace"] for c in p.calls if c.operation == "CreateNamespace"] == [["zeta"], ["alpha"]]
    assert p.expected["bucket"]["namespaces"] == ["alpha", "zeta"]
    assert run(sm, p).status == "done"


# ------------------------------------------------------------ file removal words and its tag

@pytest.mark.parametrize("tag,want", [
    ("off", {"status": "disabled"}), ("3/10", {"status": "enabled", "unreferenced_days": 3, "noncurrent_days": 10}),
    ("3650/3650", {"status": "enabled", "unreferenced_days": 3650, "noncurrent_days": 3650}),
    ("", None), (None, None), ("OFF", None), ("3/10 ", None), ("12345/1", None), ("3-10", None), ("on", None)])
def test_file_removal_tag_read_back(tag, want):
    assert T.removal_from_tag(tag) == want


def test_file_removal_tag_round_trips():
    for removal in ({"status": "disabled"}, {"status": "enabled", "unreferenced_days": 4, "noncurrent_days": 9}):
        assert T.removal_from_tag(T.removal_tag(removal)) == removal


def test_file_removal_words():
    assert T.removal_words(None).startswith("not set")
    assert T.removal_words({"status": "disabled"}) == "off"
    assert "after 4 days" in T.removal_words({"status": "enabled", "unreferenced_days": 4, "noncurrent_days": 9})
    assert T.removal_words({"status": "enabled", "unreferenced_days": None, "noncurrent_days": None}) == \
        "on (its days could not be read)"


# ------------------------------------------------------------ encryption and the region key

def test_a_key_policy_written_as_one_statement_keeps_it_and_adds_ours(sm):
    sm.aws.world.key_policies["us-east-1"] = json.dumps({"Version": "2012-10-17", "Statement": root(sm)})
    p = new(sm, "ledger-lake", sensitivity="confidential")
    doc = json.loads(p.calls[0].parameters["Policy"])
    assert doc["Statement"][0] == root(sm) and doc["Statement"][1]["Sid"] == T.KEY_SID and len(doc["Statement"]) == 2
    assert run(sm, p).status == "done"


def test_an_older_statement_of_ours_is_replaced_not_doubled(sm):
    old = {**T.key_statement("us-east-1", acct(sm)), "Action": ["kms:Decrypt"]}         # edited by hand
    sm.aws.world.key_policies["us-east-1"] = json.dumps({"Statement": [root(sm), old]})
    p = new(sm, "ledger-lake", sensitivity="confidential")
    statements = json.loads(p.calls[0].parameters["Policy"])["Statement"]
    assert [s.get("Sid") for s in statements] == ["Root", T.KEY_SID]
    assert statements[1] == T.key_statement("us-east-1", acct(sm))
    assert run(sm, p).status == "done"
    assert new(sm, "ledger-lake-2", sensitivity="confidential").calls[0].operation == "CreateTableBucket"


def test_ours_read_back_in_kms_shape_counts_as_there(sm):
    st = T.key_statement("us-east-1", acct(sm))
    kms_shape = {**st, "Action": list(reversed(st["Action"])),
                 "Condition": {"StringLike": st["Condition"]["StringLike"], "StringEquals": st["Condition"]["StringEquals"]}}
    sm.aws.world.key_policies["us-east-1"] = json.dumps({"Statement": [root(sm), kms_shape]})
    p = new(sm, "ledger-lake", sensitivity="confidential")
    assert p.calls[0].operation == "CreateTableBucket" and p.before["key_has_statement"] is True


def test_a_key_named_by_alias_is_used_by_its_arn(sm):
    alias = f"arn:aws:kms:us-east-1:{acct(sm)}:alias/lake-key"
    sm.settings = replace(sm.settings, kms_keys={**sm.settings.kms_keys, "us-east-1": alias})
    p = new(sm, "ledger-lake", sensitivity="confidential")
    key = next(c for c in p.calls if c.operation == "CreateTableBucket").parameters["encryptionConfiguration"]["kmsKeyArn"]
    assert ":key/" in key and ":alias/" not in key
    assert p.calls[0].parameters["KeyId"] == key


def test_key_state_looks_up_a_bare_key_id():
    calls = []

    class Kms:
        def describe_key(self, KeyId):
            calls.append(KeyId)
            return {"KeyMetadata": {"Arn": "arn:aws:kms:us-east-1:111122223333:key/" + KeyId}}

        def get_key_policy(self, KeyId, PolicyName):
            return {"Policy": json.dumps({"Statement": []})}
    state = T.key_state(Kms(), "abcd-1234", "us-east-1", "111122223333")
    assert calls == ["abcd-1234"] and state["key"].endswith(":key/abcd-1234") and state["has"] is False


def test_internal_data_gets_s3_managed_encryption_and_no_key_call(sm):
    p = new(sm)
    assert "kms" not in {c.service for c in p.calls}
    assert p.expected["bucket"]["encryption"] == {"algorithm": "AES256", "key": ""}


@pytest.mark.parametrize("enc,words", [({"algorithm": "aws:kms", "key": "arn:k"}, "KMS key arn:k"),
                                       ({"algorithm": "aws:kms", "key": ""}, "KMS key "),
                                       ({"algorithm": "AES256", "key": ""}, "S3-managed (SSE-S3)"),
                                       ({"algorithm": "", "key": ""}, "not read"), ({}, "not read")])
def test_encryption_words(enc, words):
    assert T.encryption_words(enc) == words


# ------------------------------------------------------------ reading

def test_paging_follows_tokens_and_stops_on_a_repeated_one():
    pages = {None: {"items": [1, 2], "continuationToken": "a"}, "a": {"items": [3], "continuationToken": "b"},
             "b": {"items": [4]}}
    call = lambda continuationToken=None: pages[continuationToken]       # noqa: E731
    assert T._pages(call, "items") == ([1, 2, 3, 4], False)
    assert T._pages(call, "items", 3) == ([1, 2, 3], True)
    assert T._pages(call, "items", 4) == ([1, 2, 3, 4], False)
    assert T._pages(call, "items", 2) == ([1, 2], True)
    stuck = lambda continuationToken=None: {"items": [1], "continuationToken": "same"}    # noqa: E731
    out, more = T._pages(stuck, "items")
    assert more is True and len(out) == 2
    assert T._pages(lambda **kw: None, "items") == ([], False)


def test_a_bucket_with_more_than_ten_thousand_tables_says_or_more(sm):
    bucket(sm, LAKE)["namespaces"]["bulk"] = [f"t{i:05d}" for i in range(T.MAX_TABLES_COUNTED + 5)]
    doc = T.show(sm.aws, acct(sm), sm.settings, LAKE)
    assert doc["tables"] == T.MAX_TABLES_COUNTED and doc["tables_more"] is True
    assert T.tables_words(doc) == "10,000 or more tables"
    with pytest.raises(PlanRefused) as e:
        plan(sm, "delete", LAKE)
    assert "still holds 10,000 or more tables" in e.value.problems["name"]


def test_one_table_is_said_once(sm):
    assert run(sm, new(sm, namespaces=["a"])).status == "done"
    bucket(sm, "web-lake")["namespaces"]["a"] = ["only"]
    with pytest.raises(PlanRefused) as e:
        plan(sm, "delete", "web-lake")
    assert "still holds 1 table;" in e.value.problems["name"]
    doc = T.show(sm.aws, acct(sm), sm.settings, "web-lake")
    assert T.tables_words(doc) == "1 table" and doc["tables_by_namespace"] == {"a": 1}


def test_maintenance_and_storage_class_not_found_read_as_not_set(sm):
    def missing(**kw):
        raise SM.SampleError("NotFoundException", "made-up")
    target = wrapped(sm, "s3tables", get_table_bucket_maintenance_configuration=missing,
                     get_table_bucket_storage_class=missing)
    found = T.read_bucket(target("s3tables", "us-east-1"), T.bucket_arn("us-east-1", acct(sm), LAKE))
    assert found["removal"] is None and found["storage_class"] == ""


def test_any_other_read_error_is_not_hidden(sm):
    def denied(**kw):
        raise SM.SampleError("AccessDeniedException", "made-up")
    target = wrapped(sm, "s3tables", get_table_bucket_maintenance_configuration=denied)
    with pytest.raises(SM.SampleError):
        T.read_bucket(target("s3tables", "us-east-1"), T.bucket_arn("us-east-1", acct(sm), LAKE))


def test_maintenance_on_without_days_reads_as_days_not_read(sm):
    bucket(sm, LAKE)["maintenance"] = {"status": "enabled"}
    doc = T.show(sm.aws, acct(sm), sm.settings, LAKE)
    assert doc["file_removal"] == {"status": "enabled", "unreferenced_days": None, "noncurrent_days": None}
    assert "on (its days could not be read)" in T.show_text(doc)
    assert any(d["setting"] == "file removal" for d in doc["differences"])


# ------------------------------------------------------------ maintenance

def test_maintenance_only_records_the_tag_when_the_setting_already_matches(sm):
    b = bucket(sm, LAKE)
    del b["tags"]["TwFileRemoval"]
    current = T.show(sm.aws, acct(sm), sm.settings, LAKE)["file_removal"]
    assert current["status"] == "enabled"
    p = plan(sm, "maintenance", LAKE, choice="on", unreferenced_days=current["unreferenced_days"],
             noncurrent_days=current["noncurrent_days"])
    assert [c.operation for c in p.calls] == ["TagResource"]
    assert run(sm, p).status == "done"
    assert T.show(sm.aws, acct(sm), sm.settings, LAKE)["status"] == "ok"


def test_maintenance_on_says_deleted_files_cannot_come_back(sm):
    p = plan(sm, "maintenance", LAKE, choice="on", unreferenced_days=2, noncurrent_days=2)
    assert any("cannot be brought back" in n for n in p.notes)
    assert p.calls[0].parameters["value"]["settings"][T.MAINTENANCE_TYPE] == {"unreferencedDays": 2, "nonCurrentDays": 2}


# ------------------------------------------------------------ apply and read-back

def _result():
    return SimpleNamespace(calls=[], status="failed", message="", differences=[])


def test_apply_reports_each_call_to_on_call(sm):
    p = new(sm, namespaces=["a"])
    seen = []
    r = T.apply_tables(p, lambda service, region: sm.aws.client(service, region), acct(sm), sm.settings, _result(),
                       seen.append)
    assert r.status == "done" and [c["operation"] for c in seen] == [c.operation for c in p.calls]


def test_a_setting_that_does_not_stick_reads_back_as_differs(sm):
    p = plan(sm, "maintenance", LAKE, choice="off")
    target = wrapped(sm, "s3tables", put_table_bucket_maintenance_configuration=lambda **kw: {})
    r = T.apply_tables(p, target, acct(sm), sm.settings, _result())
    assert r.status == "differs" and "removal" in r.message
    assert r.differences[0]["setting"] == "removal"


def test_tags_that_do_not_stick_read_back_as_differs(sm):
    p = new(sm)
    real = sm.aws.client("s3tables", "us-east-1")

    def create(**kw):
        return real.create_table_bucket(**{**kw, "tags": {}})
    r = T.apply_tables(p, wrapped(sm, "s3tables", create_table_bucket=create), acct(sm), sm.settings, _result())
    assert r.status == "differs" and {d["setting"] for d in r.differences} >= {"tag Owner", "tag ManagedBy"}


def test_a_bucket_still_there_after_delete_reads_back_as_differs(sm):
    assert run(sm, new(sm)).status == "done"
    p = plan(sm, "delete", "web-lake")
    r = T.apply_tables(p, wrapped(sm, "s3tables", delete_table_bucket=lambda **kw: {}), acct(sm), sm.settings,
                       _result())
    assert r.status == "differs" and r.differences == [{"setting": "table bucket", "expected": "gone", "found": "there"}]


def test_a_new_bucket_that_never_appears_reads_back_as_differs(sm):
    p = new(sm)
    noop = lambda **kw: {}     # noqa: E731
    target = wrapped(sm, "s3tables", create_table_bucket=noop, put_table_bucket_maintenance_configuration=noop,
                     tag_resource=noop)
    r = T.apply_tables(p, target, acct(sm), sm.settings, _result())
    assert r.status == "differs" and r.differences[0] == {"setting": "table bucket", "expected": "there",
                                                          "found": "gone"}


def test_an_analytics_catalog_that_does_not_appear_reads_back_as_differs(sm):
    p = plan(sm, "analytics", "", "eu-west-1", choice="on")
    r = T.apply_tables(p, wrapped(sm, "glue", create_catalog=lambda **kw: {}), acct(sm), sm.settings, _result())
    assert r.status == "differs" and r.differences == [{"setting": "analytics integration", "expected": "on",
                                                         "found": "off"}]


def test_a_read_back_that_fails_says_the_calls_were_made(sm):
    p = plan(sm, "maintenance", LAKE, choice="off")
    state = {"reads": 0}
    real = sm.aws.client("s3tables", "us-east-1")

    def get(**kw):
        state["reads"] += 1
        if state["reads"] > 1:          # the first read rebuilds the plan; the read-back fails
            raise SM.SampleError("ThrottlingException", "made-up")
        return real.get_table_bucket(**kw)
    r = T.apply_tables(p, wrapped(sm, "s3tables", get_table_bucket=get), acct(sm), sm.settings, _result())
    assert r.status == "failed" and "could not be read back" in r.message
    assert [c["ok"] for c in r.calls] == [True, True]


def test_a_plan_that_cannot_be_rebuilt_changes_nothing(sm):
    p = plan(sm, "maintenance", LAKE, choice="off")

    def down(**kw):
        raise SM.SampleError("ServiceUnavailableException", "made-up")
    r = T.apply_tables(p, wrapped(sm, "s3tables", get_table_bucket=down), acct(sm), sm.settings, _result())
    assert r.status == "refused" and r.calls == [] and "Nothing was changed" in r.message


def test_a_bucket_deleted_after_the_plan_is_refused_on_apply(sm):
    assert run(sm, new(sm)).status == "done"
    p = plan(sm, "maintenance", "web-lake", choice="off")
    del sm.aws.world.table_buckets["us-east-1", "web-lake"]
    assert run(sm, p).status == "refused"


def test_a_bucket_made_by_someone_else_after_a_new_plan_is_refused_on_apply(sm):
    p = new(sm)
    SM.FakeService(sm.aws.world, "s3tables", "us-east-1").create_table_bucket(name="web-lake")
    r = run(sm, p)
    assert r.status == "refused" and "changed after the plan" in r.message


def test_the_key_policy_changed_after_the_plan_is_refused_on_apply(sm):
    p = new(sm, "ledger-lake", sensitivity="confidential")
    assert p.calls[0].operation == "PutKeyPolicy"
    sm.aws.world.key_policies["us-east-1"] = json.dumps({"Statement": [root(sm), {**root(sm), "Sid": "Other"}]})
    assert run(sm, p).status == "refused"


def test_done_messages_name_what_was_done(sm):
    r = run(sm, plan(sm, "namespace", LAKE, namespaces=["fresh"]))
    assert r.message == "Namespaces added and read back."
    r = run(sm, plan(sm, "maintenance", LAKE, choice="off"))
    assert r.message == "File removal set and read back."
    r = run(sm, plan(sm, "analytics", "", "eu-west-1", choice="on"), confirm=T.CATALOG)
    assert r.message == "Analytics services integration on in eu-west-1, read back."


def test_nothing_to_do_plans_apply_as_done(sm):
    p = plan(sm, "maintenance", LAKE, choice="on", unreferenced_days=3, noncurrent_days=10)
    if p.calls:
        assert run(sm, p).status == "done"
        p = plan(sm, "maintenance", LAKE, choice="on", unreferenced_days=3, noncurrent_days=10)
    assert p.calls == () and p.notes[0].startswith("Nothing to do")
    assert run(sm, p).status == "done"


# ------------------------------------------------------------ analytics

def test_analytics_on_where_it_is_off_names_the_region_and_lake_formation(sm):
    p = plan(sm, "analytics", "", "eu-west-1", choice="on")
    assert p.bucket == T.CATALOG and p.region == "eu-west-1" and p.expected == {"catalog": "on"}
    assert any("eu-west-1" in n and "now and later" in n for n in p.notes)
    assert any("IAM_ALLOWED_PRINCIPALS" in n for n in p.notes)
    assert p.calls[0].parameters["CatalogInput"]["Parameters"] == {"ManagedBy": sm.settings.managed_by}


def test_analytics_off_where_it_is_off_is_nothing_to_do(sm):
    p = plan(sm, "analytics", "", "eu-west-1", choice="off")
    assert p.calls == () and "already off" in p.notes[0] and p.expected == {"catalog": "off"}


@pytest.mark.parametrize("cat,words", [(None, "off"), ({"managed_by": "tidewater-s3"}, "on (made by this tool)"),
                                       ({"managed_by": ""}, "on (made outside this tool)"),
                                       ({"managed_by": "someone-else"}, "on (made outside this tool)")])
def test_catalog_words(cat, words):
    assert T.catalog_words(cat, replace(Settings(), managed_by="tidewater-s3")) == words


# ------------------------------------------------------------ list and show

def test_listing_keeps_a_bucket_whose_tags_cannot_be_read_as_by_hand(sm, monkeypatch):
    real = sm.aws.client

    def denied(**kw):
        raise SM.SampleError("AccessDeniedException", "made-up")

    def client(service, region):
        c = real(service, region)
        if service == "s3tables":
            class Wrap:
                def __getattr__(self, name):
                    return denied if name == "list_tags_for_resource" else getattr(c, name)
            return Wrap()
        if service == "glue":
            class Down:
                def get_catalog(self, **kw):
                    return denied()
            return Down()
        return c
    monkeypatch.setattr(sm.aws, "client", client)
    doc = T.listing(sm.aws, acct(sm), sm.settings)
    assert {b["name"]: b["managed"] for b in doc["buckets"]} == {LAKE: False, HAND: False}
    assert doc["analytics"] == {"us-east-1": "not read", "eu-west-1": "not read"}


def test_show_says_analytics_not_read_when_glue_cannot_be_read(sm, monkeypatch):
    real = sm.aws.client

    class Down:
        def get_catalog(self, **kw):
            raise SM.SampleError("AccessDeniedException", "made-up")
    monkeypatch.setattr(sm.aws, "client", lambda service, region: Down() if service == "glue" else real(service, region))
    assert T.show(sm.aws, acct(sm), sm.settings, HAND)["analytics"] == "not read"


def test_listing_sorts_by_name_and_reads_dates(sm):
    for name in ("zz-lake", "aa-lake"):
        SM.FakeService(sm.aws.world, "s3tables", "us-east-1").create_table_bucket(name=name)
    doc = T.listing(sm.aws, acct(sm), sm.settings, "us-east-1")
    names = [b["name"] for b in doc["buckets"]]
    assert names == sorted(names) and doc["buckets"][0]["created"][:4].isdigit()
    assert "aa-lake  us-east-1  by hand (listed only)" in T.list_text(doc)
    assert f"{LAKE}  us-east-1  this tool  owner " in T.list_text(doc)


def test_an_empty_listing_names_where_it_looked():
    assert T.list_text({"buckets": [], "analytics": {"eu-west-1": "off"}, "errors": {}}).startswith(
        "No table buckets in eu-west-1.")


def test_show_text_for_a_bucket_by_hand_with_nothing_in_it(sm):
    SM.FakeService(sm.aws.world, "s3tables", "us-east-1").create_table_bucket(name="bare-lake")
    doc = T.show(sm.aws, acct(sm), sm.settings, "bare-lake")
    text = T.show_text(doc)
    assert doc["status"] == "by hand" and doc["differences"] == []
    assert "Owner: not tagged; environment -; sensitivity -" in text
    assert "Namespaces: none" in text and "Tables: 0 tables" in text


def test_show_finds_the_region_on_its_own(sm):
    assert T.show(sm.aws, acct(sm), sm.settings, HAND)["region"] == "eu-west-1"
    with pytest.raises(PlanRefused) as e:
        T.show(sm.aws, acct(sm), sm.settings, HAND, "us-east-1")
    assert "no table bucket" in e.value.problems["name"]


def test_differences_name_every_missing_tag_and_a_bad_record(sm):
    found = {"tags": {}, "encryption": {"algorithm": "AES256", "key": ""}, "removal": {"status": "disabled"}}
    diffs = T.differences(found, sm.settings)
    assert [d["setting"] for d in diffs] == ["tag Owner", "tag Environment", "tag DataSensitivity", "tag TwFileRemoval"]
    found["tags"] = {"Owner": "a", "Environment": "dev", "DataSensitivity": "internal", "TwFileRemoval": "off"}
    assert T.differences(found, sm.settings) == []
    found["encryption"] = {"algorithm": "", "key": ""}
    found["tags"]["DataSensitivity"] = "confidential"
    assert T.differences(found, sm.settings)[0]["found"] == "not read"


def test_cost_note_reads_the_price_setting():
    assert "$0.0265 per GB" in T.cost_note(Settings())
    assert "$0.0000 per GB" in T.cost_note(replace(Settings(), tables_cents_per_hundred_gb_month=0))
    assert "$0.0300 per GB" in T.cost_note(replace(Settings(), tables_cents_per_hundred_gb_month=300))


def test_only_tables_and_glue_calls_belong_to_a_tables_plan(sm):
    p = new(sm, "ledger-lake", sensitivity="confidential", analytics=True, region="eu-west-1")
    assert T.only_tables_calls(p)
    assert [T.tables_call(c) for c in p.calls] == [c.service in ("s3tables", "glue") for c in p.calls]
    assert not T.tables_call(p.calls[0])          # the key policy call is KMS
