"""S3 verify and check reports coverage: the check run on sample mode's
made-up account (every kind of drift, gone buckets, buckets whose tags no longer say their recipe, buckets that
cannot be read, clean runs, region filters, listing without regions, paging, repair plans), the tw-s3 check report
(text, JSON, exit codes, plan files, --save), and how the saved report reads on the pages (Now line, status
numbers, Needs you, Buckets list, the Overview's guardrail checks), including damaged saved reports. Made-up
readings only; boto3 and the network fail the tests."""

from __future__ import annotations

import io
import json
from datetime import datetime, timezone
from importlib import import_module

import pytest

import tidewater_s3.cli as cli
from conftest import FakeAws
from test_b3 import NOW as B3_NOW
from test_b3 import S as B3_S
from test_b3 import check_doc, entry
from test_change_coverage import Faulty, no_aws, set_tags, tags_of  # noqa: F401
from tidewater_s3.check import NOT_OURS, CheckResult, check, list_buckets
from tidewater_s3.cli import EXIT_DIFFERS, EXIT_OK, main
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.sample import Sample, SampleError
from tidewater_s3.settings import Settings
from tidewater_s3.state import (State, all_as_recipe, check_line, managed_count, problem_parts)
from tidewater_s3.web import BucketsTool
from tidewater_toolkit.serve import Person

CHECK = import_module("tidewater_s3.check")      # the module: the package exports a function of the same name
NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
PERSON = Person("someone", "admin")
SIMPLE = "chen-li-dev-use1-a9r4"           # personal, internal, 30 days, nothing else
GRANTED = "crm-prod-use1-k3x9"
EMPTYING = "campaigns-qa-use1-m4q1"
DRIFTED = "dana-kowal-dev-use1-s5p2"       # the sample's one drifted bucket: versioning suspended, policy emptied
EU = "models-prod-euw1-t8n5"
MANAGED = 10
UNMANAGED = 4


def _plain(rows):
    """Error rows without the request ID and time AWS's answer gave them (test_request_id_errors.py checks those)."""
    return [{k: v for k, v in row.items() if k not in ("details", "support")} for row in rows]



class ByBucket(Faulty):
    """Faulty, and fail_for[(method, bucket)] = code makes one call fail for one bucket only."""

    def __init__(self, inner):
        super().__init__(inner)
        self.fail_for: dict[tuple[str, str], str] = {}

    def client(self, service, region):
        inner, me = super().client(service, region), self

        class One:
            def __getattr__(self, name):
                fn = getattr(inner, name)

                def call(*a, **k):
                    code = me.fail_for.get((name, k.get("Bucket")))
                    if code:
                        raise SampleError(code)
                    return fn(*a, **k)
                return call
        return One()


@pytest.fixture
def sample(no_aws, tmp_path, monkeypatch):  # noqa: F811
    sm = Sample(Settings(token_file=str(tmp_path / "console.token"), tag_rules_file=str(tmp_path / "tags.toml")),
                now=lambda: NOW, folder=tmp_path / "state")
    monkeypatch.setattr(cli.LAST_GOOD, "load", lambda path=None, **k: (sm.settings, "", []))
    yield sm
    sm.close()


@pytest.fixture
def aws(sample):
    return ByBucket(sample.aws)


@pytest.fixture
def account(sample):
    return sample.aws.account_id()


@pytest.fixture
def S(sample):
    return sample.settings


def run_check(aws, account, S, **kw):
    return check(aws.s3, account, S, control_for=lambda r: aws.client("s3control", r), kms_for=lambda r: aws.client("kms", r), **kw)


def by_name(result):
    return {b["bucket"]: b for b in result.buckets}


def config(aws, bucket):
    return aws.world.buckets[bucket]["config"]


def run(argv, aws):
    out, err = io.StringIO(), io.StringIO()
    code = main(argv, aws=aws, out=out, err=err, inp=io.StringIO(""))
    return code, out.getvalue() + err.getvalue()


def repaired(aws):
    """The sample account with its one drifted bucket gone: every managed bucket as the recipe says."""
    del aws.world.buckets[DRIFTED]
    return aws


# ------------------------------------------------------------ the check on the made-up account

def test_the_sample_account_has_one_drifted_bucket_and_the_rest_as_the_recipe_says(aws, account, S):
    r = run_check(aws, account, S)
    doc = r.to_dict()
    assert not r.clean and doc["clean"] is False
    assert doc["managed"] == MANAGED and doc["unmanaged_skipped"] == UNMANAGED and doc["errors"] == []
    assert doc["counts"] == {"ok": MANAGED - 1, "differs": 1}
    bad = by_name(r)[DRIFTED]
    assert bad["status"] == "differs" and bad["message"] == "2 settings differ from the recipe."
    assert [d["setting"] for d in bad["differences"]] == ["versioning", "policy"]
    assert bad["differences"][0] == {"setting": "versioning", "expected": "Enabled", "found": "Suspended"}
    assert [b["bucket"] for b in r.buckets] == sorted(b["bucket"] for b in r.buckets)
    assert r.plans == {} and "fix_plan" not in bad      # no repair plan unless asked


def test_a_clean_run_says_so_for_every_bucket(aws, account, S):
    r = run_check(repaired(aws), account, S)
    assert r.clean and r.to_dict()["counts"] == {"ok": MANAGED - 1}
    for b in r.buckets:
        assert b["status"] == "ok" and b["differences"] == []
        assert b["message"].startswith("As the recipe says.")


def test_the_check_only_reads(aws, account, S):
    run_check(aws, account, S, fix_plans=True)
    assert aws.writes() == []


def test_an_account_with_nothing_managed_is_clean(aws, account, S):
    for name in list(aws.world.buckets):
        if tags_of(aws, name).get("ManagedBy") == S.managed_by:
            del aws.world.buckets[name]
    r = run_check(aws, account, S)
    doc = r.to_dict()
    assert len(doc.pop("unmanaged")) == UNMANAGED
    assert r.clean and doc == {"clean": True, "managed": 0, "counts": {}, "unmanaged_skipped": UNMANAGED,
                               "buckets": [], "errors": []}


def test_an_empty_account_is_clean(aws, account, S):
    aws.world.buckets.clear()
    assert run_check(aws, account, S).to_dict()["managed"] == 0


@pytest.mark.parametrize("change,settings", [
    (lambda c: c["versioning"].update(Status="Suspended"), ["versioning"]),
    (lambda c: c.pop("versioning"), ["versioning"]),
    (lambda c: c["pab"].update(BlockPublicPolicy=False), ["public_access_block"]),
    (lambda c: c.pop("pab"), ["public_access_block"]),
    (lambda c: c.update(ownership={"Rules": [{"ObjectOwnership": "ObjectWriter"}]}), ["object_ownership"]),
    (lambda c: c.pop("encryption"), ["encryption"]),
    (lambda c: c.pop("policy"), ["policy"]),
    (lambda c: c.pop("lifecycle"), ["lifecycle"]),
    (lambda c: c["lifecycle"]["Rules"].clear(), ["lifecycle"]),
    (lambda c: c.pop("logging"), ["logging"]),
    (lambda c: c.update(logging={"LoggingEnabled": {"TargetBucket": "someone-elses-logs", "TargetPrefix": "x/"}}),
     ["logging"]),
    (lambda c: (c.pop("versioning"), c.pop("policy"), c.pop("pab")), ["public_access_block", "versioning", "policy"]),
])
def test_each_kind_of_drift_is_named(aws, account, S, change, settings):
    change(config(aws, SIMPLE))
    b = by_name(run_check(aws, account, S))[SIMPLE]
    assert b["status"] == "differs" and [d["setting"] for d in b["differences"]] == settings
    n = len(settings)
    assert b["message"] == ("1 setting differs from the recipe." if n == 1 else f"{n} settings differ from the recipe.")


def test_a_grant_tag_written_by_hand_that_is_no_grant_is_unreadable_not_a_crash(aws, account, S):
    set_tags(aws, SIMPLE, {**tags_of(aws, SIMPLE), "TwGrant9": "not a grant"})
    r = run_check(aws, account, S, fix_plans=True)
    b = by_name(r)[SIMPLE]
    assert b["status"] == "unreadable" and "principal" in b["message"] and b["grants"] == ["not a grant"]
    assert r.errors == [] and SIMPLE not in r.plans


def test_tags_people_added_are_not_drift(aws, account, S):
    set_tags(aws, SIMPLE, {**tags_of(aws, SIMPLE), "cost-center": "cc-1", "team": "made-up"})
    b = by_name(run_check(aws, account, S))[SIMPLE]
    assert b["status"] == "ok" and b["tags"]["cost-center"] == "cc-1"


def test_a_bucket_gone_between_listing_and_reading_reads_gone_not_an_error(aws, account, S):
    aws.fail_for[("get_public_access_block", SIMPLE)] = "NoSuchBucket"
    r = run_check(aws, account, S)
    b = by_name(r)[SIMPLE]
    assert b["status"] == "missing" and b["message"] == "The bucket is gone." and b["differences"] == []
    assert r.errors == [] and not r.clean and r.to_dict()["counts"]["missing"] == 1
    assert "retention_days" not in b and b["owner"] if "owner" in b else True


def test_a_gone_bucket_gets_no_repair_plan(aws, account, S):
    aws.fail_for[("get_public_access_block", DRIFTED)] = "NoSuchBucket"
    r = run_check(aws, account, S, fix_plans=True)
    assert by_name(r)[DRIFTED]["status"] == "missing" and r.plans == {}


def test_a_bucket_whose_recipe_tags_were_removed_is_unreadable(aws, account, S):
    set_tags(aws, SIMPLE, {"ManagedBy": S.managed_by, "Owner": "chen-li"})
    r = run_check(aws, account, S, fix_plans=True)
    b = by_name(r)[SIMPLE]
    assert b["status"] == "unreadable" and "tags no longer say" in b["message"] and b["differences"] == []
    assert b["owner"] == "chen-li"           # still searchable by its owner
    assert SIMPLE not in r.plans and r.errors == []


def test_a_recipe_todays_settings_cannot_rebuild_is_unreadable(aws, account, S, monkeypatch):
    real = CHECK.build_plan

    def refuse(req, settings, account_id, name=None, **kw):
        if name == SIMPLE:
            raise PlanRefused({"region": "no KMS key set up here"})
        return real(req, settings, account_id, name=name, **kw)
    monkeypatch.setattr(CHECK, "build_plan", refuse)
    b = by_name(run_check(aws, account, S))[SIMPLE]
    assert b["status"] == "unreadable" and b["message"].startswith("Today's settings cannot rebuild its recipe (")
    assert "no KMS key set up here" in b["message"]


@pytest.mark.parametrize("code", NOT_OURS)
def test_buckets_that_are_not_ours_are_skipped_not_errors(aws, account, S, code):
    aws.fail_for[("get_bucket_tagging", SIMPLE)] = code
    r = run_check(aws, account, S)
    assert SIMPLE not in by_name(r) and r.errors == []
    assert r.skipped == UNMANAGED + 1 and len(r.buckets) == MANAGED - 1


@pytest.mark.parametrize("method", ["get_bucket_tagging", "get_bucket_policy", "get_bucket_encryption",
                                    "get_bucket_versioning", "get_bucket_logging"])
def test_a_bucket_that_cannot_be_read_is_an_error_and_the_rest_are_checked(aws, account, S, method):
    aws.fail_for[(method, SIMPLE)] = "InternalError"
    r = run_check(aws, account, S)
    assert _plain(r.errors) == [{"bucket": SIMPLE, "region": "us-east-1", "error": "InternalError"}]
    assert SIMPLE not in by_name(r) and len(r.buckets) == MANAGED - 1 and not r.clean
    assert r.to_dict()["managed"] == MANAGED - 1


def test_an_error_alone_makes_a_run_not_clean(aws, account, S):
    repaired(aws).fail_for[("get_bucket_policy", SIMPLE)] = "SlowDown"
    r = run_check(aws, account, S)
    assert all(b["status"] == "ok" for b in r.buckets) and not r.clean


def test_listing_the_buckets_failing_is_raised(aws, account, S):
    aws.fail["list_buckets"] = "AccessDenied"
    with pytest.raises(SampleError):
        run_check(aws, account, S)


def test_a_region_filter_checks_only_those_regions(aws, account, S):
    r = run_check(aws, account, S, regions=("eu-west-1",))
    assert {b["region"] for b in r.buckets} == {"eu-west-1"} and EU in by_name(r)
    assert not any(m == "get_bucket_tagging" and k["Bucket"] == SIMPLE for _, m, k in aws.seen)


class Listing:
    """An S3 client whose listing has no regions and comes in pages; everything else from the made-up account."""

    def __init__(self, inner, locations, page=2):
        self.inner, self.locations, self.page, self.pages = inner, locations, page, 0

    def list_buckets(self, MaxBuckets=None, ContinuationToken=None):
        self.pages += 1
        names = [b["Name"] for b in self.inner.list_buckets()["Buckets"]]
        start = int(ContinuationToken or 0)
        size = min(MaxBuckets or self.page, self.page)      # S3 may answer with fewer than asked for
        more = start + size < len(names)
        return {"Buckets": [{"Name": n} for n in names[start:start + size]],
                **({"ContinuationToken": str(start + size)} if more else {})}

    def get_bucket_location(self, Bucket, **kw):
        if Bucket in self.locations:
            answer = self.locations[Bucket]
            if isinstance(answer, Exception):
                raise answer
            return answer
        return self.inner.get_bucket_location(Bucket=Bucket, **kw)

    def __getattr__(self, name):
        return getattr(self.inner, name)


def test_a_listing_without_regions_asks_each_bucket_where_it_is(aws, account, S):
    home = Listing(aws.s3("us-east-1"), {})
    r = check(lambda region: home if region == S.default_region else aws.s3(region), account, S,
              kms_for=lambda r: aws.client("kms", r))
    assert home.pages > 1 and len(r.buckets) == MANAGED - 1 and by_name(r)[EU]["region"] == "eu-west-1"
    assert by_name(r)[SIMPLE]["region"] == "us-east-1"     # S3 answers no LocationConstraint for us-east-1


def test_a_legacy_location_reads_as_its_region(aws, account, S):
    home = Listing(aws.s3("us-east-1"), {EU: {"LocationConstraint": "EU"}})
    r = check(lambda region: home if region == S.default_region else aws.s3(region), account, S,
              kms_for=lambda r: aws.client("kms", r))
    assert by_name(r)[EU]["region"] == "eu-west-1"


def test_a_location_that_cannot_be_read_is_an_error_without_a_region(aws, account, S):
    home = Listing(aws.s3("us-east-1"), {SIMPLE: SampleError("AccessDenied")})
    r = check(lambda region: home if region == S.default_region else aws.s3(region), account, S,
              kms_for=lambda r: aws.client("kms", r))
    assert _plain(r.errors) == [{"bucket": SIMPLE, "region": "", "error": "AccessDenied"}]


def test_list_buckets_follows_every_page():
    home = Listing(type("Inner", (), {"list_buckets": lambda self: {"Buckets": [{"Name": f"b{i}"} for i in range(5)]}})(),
                   {})
    assert [b["name"] for b in list_buckets(home, page_size=2)] == ["b0", "b1", "b2", "b3", "b4"]
    assert home.pages == 3 and all(b["region"] == "" for b in list_buckets(home, page_size=10))


def test_a_drifted_bucket_gets_its_repair_plan_when_asked(aws, account, S):
    r = run_check(aws, account, S, fix_plans=True)
    assert list(r.plans) == [DRIFTED]
    shown = by_name(r)[DRIFTED]["fix_plan"]
    assert [c["operation"] for c in shown["calls"]] == ["PutBucketVersioning", "PutBucketPolicy"]
    assert all("fix_plan" not in b for b in r.buckets if b["bucket"] != DRIFTED)


def test_a_repair_plan_that_cannot_be_made_keeps_the_drift(aws, account, S, monkeypatch):
    def refuse(*a, **k):
        raise PlanRefused({"bucket": "made-up refusal"})
    monkeypatch.setattr(CHECK, "plan_fix", refuse)
    r = run_check(aws, account, S, fix_plans=True)
    b = by_name(r)[DRIFTED]
    assert b["status"] == "differs" and len(b["differences"]) == 2 and "made-up refusal" in b["fix_plan_error"]
    assert r.errors == [] and r.plans == {}


def test_a_repair_plan_failing_on_aws_keeps_the_drift(aws, account, S, monkeypatch):
    def boom(*a, **k):
        raise SampleError("SlowDown")
    monkeypatch.setattr(CHECK, "plan_fix", boom)
    b = by_name(run_check(aws, account, S, fix_plans=True))[DRIFTED]
    assert b["status"] == "differs" and "AWS was busy" in b["fix_plan_error"]


def test_a_bucket_being_emptied_expects_its_empty_rules(aws, account, S):
    b = by_name(run_check(aws, account, S))[EMPTYING]
    assert b["status"] == "ok" and b["emptying"] and "S3 is emptying it (since " in b["message"]
    config(aws, EMPTYING).pop("versioning")
    b = by_name(run_check(aws, account, S))[EMPTYING]
    assert b["status"] == "differs" and b["message"].startswith("1 setting differs from the recipe. S3 is emptying it")


def test_an_entry_carries_what_the_other_pages_read(aws, account, S):
    b = by_name(run_check(aws, account, S))[SIMPLE]
    assert b["retention_days"] == 30 and b["owner"] == "chen-li" and b["environment"] == "dev"
    assert b["tags"]["Scope"] == "personal" and isinstance(b["transitions"], list)


def test_a_check_result_counts_every_status():
    r = CheckResult(buckets=[{"status": s} for s in ("ok", "differs", "missing", "unreadable", "ok")], skipped=3)
    assert r.to_dict()["counts"] == {"ok": 2, "differs": 1, "missing": 1, "unreadable": 1}
    assert not r.clean and CheckResult().clean and not CheckResult(errors=[{"bucket": "x"}]).clean


# ------------------------------------------------------------ tw-s3 check

def test_cli_check_of_a_clean_account_exits_ok(aws):
    code, out = run(["check"], repaired(aws))
    assert code == EXIT_OK
    assert out.splitlines()[0] == f"Managed buckets: {MANAGED - 1} (ok {MANAGED - 1})"
    assert out.rstrip().endswith("All as the recipe says.")


def test_cli_check_lists_the_drift_and_exits_differs(aws):
    code, out = run(["check"], aws)
    assert code == EXIT_DIFFERS
    assert f"  {DRIFTED} (us-east-1): differs. 2 settings differ from the recipe." in out
    assert '      versioning: expected "Enabled", found "Suspended"' in out
    assert out.rstrip().endswith("Differences found. Nothing was changed.")
    assert "To repair" not in out


def test_cli_check_names_gone_and_unreadable_buckets(aws, S):
    aws.fail_for[("get_public_access_block", SIMPLE)] = "NoSuchBucket"
    set_tags(aws, GRANTED, {"ManagedBy": S.managed_by})
    code, out = run(["check"], aws)
    assert code == EXIT_DIFFERS
    assert f"  {SIMPLE} (us-east-1): missing. The bucket is gone." in out
    assert f"  {GRANTED} (us-east-1): unreadable. Its tags no longer say what it was made from" in out
    assert "differs 1" in out.splitlines()[0] and "missing 1" in out and "unreadable 1" in out


def test_cli_check_with_only_unreadable_buckets_says_how_many(aws):
    repaired(aws).fail_for[("get_bucket_policy", SIMPLE)] = "InternalError"
    aws.fail_for[("get_bucket_policy", EU)] = "InternalError"
    code, out = run(["check"], aws)
    assert code == EXIT_DIFFERS
    assert f"  {SIMPLE} (us-east-1): could not check" in out
    assert out.rstrip().endswith("2 buckets could not be checked. Nothing was changed.")
    assert "Differences found" not in out


def test_cli_check_json_is_the_report(aws):
    code, out = run(["check", "--json"], aws)
    doc = json.loads(out)
    assert code == EXIT_DIFFERS and doc["status"] == "differences" and doc["managed"] == MANAGED
    assert doc["counts"] == {"ok": MANAGED - 1, "differs": 1} and "plan_files" not in doc
    code, out = run(["check", "--json"], repaired(aws))
    assert code == EXIT_OK and json.loads(out)["status"] == "clean"


def test_cli_check_fix_plan_shows_and_saves_the_repair(aws, tmp_path):
    folder = tmp_path / "plans"
    code, out = run(["check", "--fix-plan", "--details", "--plan-dir", str(folder)], aws)
    assert code == EXIT_DIFFERS
    assert f"To repair {DRIFTED}:" in out and "  1. PutBucketVersioning: " in out
    saved = folder / f"fix-{DRIFTED}.json"
    assert saved.is_file() and f"Saved to {saved}. Apply it with: tw-s3 apply {saved}" in out
    assert [p.name for p in folder.iterdir()] == [saved.name]
    code, out = run(["check", "--fix-plan", "--json"], aws)
    doc = json.loads(out)
    assert doc["plan_files"] == {} and doc["buckets"][[b["bucket"] for b in doc["buckets"]].index(DRIFTED)]["fix_plan"]


def test_cli_check_names_a_repair_plan_it_could_not_make(aws, monkeypatch):
    monkeypatch.setattr(CHECK, "plan_fix", lambda *a, **k: (_ for _ in ()).throw(PlanRefused({"bucket": "made-up"})))
    code, out = run(["check", "--fix-plan"], aws)
    assert code == EXIT_DIFFERS and f"No repair plan for {DRIFTED}: " in out and "made-up" in out


def test_cli_check_refuses_odd_flags_before_reading_aws(aws):
    code, out = run(["check", "--plan-dir", "x"], aws)
    assert code != EXIT_OK and "--plan-dir goes with --fix-plan" in out
    code, out = run(["check", "--save", "--region", "us-east-1"], aws)
    assert code != EXIT_OK and "leave out --region" in out
    assert aws.seen == []


def test_cli_check_save_keeps_the_report_without_plans(aws, S, tmp_path):
    code, _ = run(["check", "--save", "--fix-plan"], aws)
    assert code == EXIT_DIFFERS
    st = State(S.state_dir)
    last = st.last_check()
    assert last["error"] is None and last["result"]["managed"] == MANAGED
    assert all("fix_plan" not in b for b in last["result"]["buckets"])
    assert list(st.drift_since()) == [DRIFTED]
    assert st.activity()[-1]["what"] == f"Check: 1 of {MANAGED} buckets no longer matches your rules"


def test_cli_check_save_with_a_gone_bucket_records_it_by_kind(aws, S):
    aws.fail_for[("get_public_access_block", SIMPLE)] = "NoSuchBucket"
    run(["check", "--save"], aws)
    st = State(S.state_dir)
    assert st.activity()[-1]["what"] == f"Check: 1 of {MANAGED} buckets no longer matches your rules, 1 bucket gone"
    assert SIMPLE not in st.drift_since()          # a gone bucket has not drifted


def test_cli_check_save_when_the_listing_fails_keeps_the_failure(aws, S):
    aws.fail["list_buckets"] = "AccessDenied"
    code, out = run(["check", "--save"], aws)
    assert code != EXIT_OK and "Could not list the buckets" in out
    last = State(S.state_dir).last_check()
    assert last["result"]["managed"] == MANAGED and last["error"].startswith("could not list the buckets. ")
    assert "permission" in last["error"]


def test_cli_check_save_of_a_clean_account(aws, S):
    code, _ = run(["check", "--save"], repaired(aws))
    st = State(S.state_dir)
    assert code == EXIT_OK and st.drift_since() == {}
    assert st.activity()[-1]["what"] == f"Check: {MANAGED - 1} buckets, all as set up"


# ------------------------------------------------------------ the record's words

def ent(name, status="ok", **extra):
    return {"bucket": name, "region": "us-east-1", "status": status, **extra}


@pytest.mark.parametrize("buckets,errors,words", [
    ([], [], "Check: no buckets to check yet"),
    ([ent("a")], [], "Check: 1 bucket, as set up"),
    ([ent("a"), ent("b")], [], "Check: 2 buckets, all as set up"),
    ([ent("a", "missing")], [], "Check: 1 bucket gone"),
    ([ent("a", "missing"), ent("b", "missing"), ent("c")], [], "Check: 2 buckets gone"),
    ([ent("a", "unreadable"), ent("b", "unreadable")], [], "Check: 2 buckets whose tags no longer say how they were set up"),
    ([ent("a", "differs"), ent("b", "differs"), ent("c", "missing"), ent("d", "unreadable")], [{"bucket": "e"}],
     "Check: 2 of 4 buckets no longer match your rules, 1 bucket gone, 1 bucket whose tags no longer say how it was set up, 1 bucket could not be read"),
    ([ent("a", "something-new")], [], "Check: 1 bucket no longer matches your rules"),
    ([ent("a")], [{"bucket": "b"}, {"bucket": "c"}], "Check: 2 buckets could not be read"),
])
def test_the_check_record_names_each_kind(buckets, errors, words):
    what, tone = check_line({"buckets": buckets, "managed": len(buckets), "errors": errors})
    assert what == words and tone == ("ok" if words.endswith((", as set up", "all as set up", "no buckets to check yet")) else "attention")


@pytest.mark.parametrize("result,n", [
    ({"managed": 3, "buckets": []}, 3),
    ({"managed": "x", "buckets": [ent("a")]}, 1),
    ({"managed": -2, "buckets": [ent("a")]}, 1),
    ({"managed": True, "buckets": []}, 0),
    ({"managed": 0, "buckets": [ent("a"), ent("b")]}, 2),
    ({"buckets": "junk"}, 0),
    ({}, 0),
])
def test_the_managed_count_is_never_damaged_or_below_the_list(result, n):
    assert managed_count(result) == n


def test_problem_parts_and_all_as_recipe_words():
    assert problem_parts({"buckets": [ent("a", "differs"), ent("b")]}) == ["1 of 2 buckets no longer matches your rules"]
    assert problem_parts({"buckets": [ent("a", "differs"), ent("b")]}, plain=True) == ["2 buckets checked, 1 no longer matches your rules"]
    assert problem_parts({"buckets": "junk"}) == [] and problem_parts({"buckets": [ent("a")]}) == []
    assert [all_as_recipe(n) for n in (0, 1, 2)] == ["No buckets to check yet", "1 bucket checked, as set up",
                                                     "2 buckets checked, all as set up"]


# ------------------------------------------------------------ a saved report, damaged

def kept(tmp_path, result, t=B3_NOW):
    st = State(tmp_path / "state", clock=lambda: t)
    st._write("last-check.json", {"at": "2027-01-15T08:00:00Z", "result": result, "error": None})
    return st


def test_a_damaged_report_reads_as_its_bucket_list(tmp_path):
    st = kept(tmp_path, {"managed": "lots", "errors": "boom", "unmanaged_skipped": -1, "buckets": [
        {"bucket": "a", "status": ["differs"], "differences": "junk"},
        {"bucket": "b", "status": "differs", "differences": [{"setting": "versioning", "expected": "Enabled",
                                                               "found": None}, "junk", {"setting": 3}]},
        {"bucket": "c", "status": "ok"},
        {"status": "ok"}, "junk"]})
    r = st.last_check()["result"]
    assert r["managed"] == 3 and r["errors"] == [] and r["unmanaged_skipped"] == 0
    assert [b["status"] for b in r["buckets"]] == ["unknown", "differs", "ok"]
    assert r["buckets"][0]["differences"] == [] and [d["setting"] for d in r["buckets"][1]["differences"]] == \
        ["versioning"]
    assert "differences" not in r["buckets"][2]      # nothing added that was not there


def test_a_report_keeps_only_error_entries_that_are_records(tmp_path):
    st = kept(tmp_path, {"managed": 1, "buckets": [ent("a")], "errors": [{"bucket": "x", "error": "E"}, "junk", 3]})
    assert st.last_check()["result"]["errors"] == [{"bucket": "x", "error": "E"}]


# ------------------------------------------------------------ the pages

@pytest.fixture
def make_tool(tmp_path):
    def make(doc, sample=False):
        folder = tmp_path / f"state-{make.n}"
        make.n += 1
        st = State(folder, clock=lambda: B3_NOW)
        if doc is not None:
            st.save_check(doc)
        tool = BucketsTool(B3_S, FakeAws(), st, clock=lambda: B3_NOW + 60)
        tool.timer_dir = tmp_path / "no-systemd"
        return tool
    make.n = 0
    return make


def diff(setting="versioning"):
    return {"setting": setting, "expected": "Enabled", "found": "Suspended"}


@pytest.mark.parametrize("entries,errors,tone,line", [
    ((), (), "ok", "No buckets to check yet."),
    ((entry(),), (), "ok", "1 bucket checked, as set up."),
    ((entry(), entry(name="b2")), (), "ok", "2 buckets checked, all as set up."),
    ((entry("differs", diffs=[diff()]),), (), "attention", "1 bucket checked, it no longer matches your rules."),
    ((entry(), entry("missing", name="b2")), (), "attention", "1 bucket gone."),
    ((entry(), entry("unreadable", name="b2")), (), "attention", "1 bucket whose tags no longer say how it was set up."),
    ((entry("differs", diffs=[diff()]), entry("missing", name="b2"), entry(name="b3")), (), "attention",
     "3 buckets checked, 1 no longer matches your rules; 1 bucket gone."),
    ((entry(),), ({"bucket": "x", "region": "us-east-1", "error": "InternalError"},), "attention",
     "1 could not be checked (in us-east-1)."),
])
def test_the_now_line_names_each_kind(make_tool, entries, errors, tone, line):
    doc = {**check_doc(*entries), "errors": list(errors)}
    assert make_tool(doc)._check_tone() == (tone, line)


def test_the_now_line_before_any_check_and_after_a_failed_one(make_tool, tmp_path):
    assert make_tool(None)._check_tone()[1].startswith("No check has run yet.")
    tool = make_tool(None)
    tool.state.save_check(None, error="could not reach AWS (sign-in?)")
    assert tool._check_tone() == ("attention", "The last check could not run: could not reach AWS (sign-in?)")


def test_status_numbers_from_a_damaged_report(make_tool, tmp_path):
    tool = make_tool(None)
    tool.state._write("last-check.json", {"at": "2027-01-15T08:00:00Z", "error": None, "result": {
        "managed": "x", "errors": "boom", "buckets": [{"bucket": "a", "status": None, "differences": 5}]}})
    st = tool.status()
    assert st["tone"] == "attention" and st["line"] == "1 bucket checked, it no longer matches your rules."
    assert {n["label"]: n["value"] for n in st["numbers"]}["Could not check"] == 0
    assert {n["label"]: n["value"] for n in st["numbers"]}["Buckets"] == 1
    for page in ("overview", "buckets"):
        tool.page(page, {}, PERSON)          # no crash
    assert tool.needs(PERSON, "someone") == [] or all("a" not in n["title"] for n in tool.needs(PERSON, "someone"))


def test_needs_you_asks_only_about_drift(make_tool):
    tool = make_tool(check_doc(entry("differs", diffs=[diff(), diff("policy")]), entry("missing", name="b2"),
                               entry("unreadable", name="b3")))
    needs = [n for n in tool.needs(PERSON, "someone") if n["id"].startswith("differs:")]
    assert [n["id"] for n in needs] == [f"differs:{entry()['bucket']}"]
    assert "versioning, policy" in json.dumps(needs[0])


def test_needs_you_reads_a_damaged_difference_list(make_tool):
    tool = make_tool(None)
    tool.state._write("last-check.json", {"at": "2027-01-15T08:00:00Z", "error": None, "result": {
        "managed": 1, "buckets": [{"bucket": "a", "status": "differs", "differences": ["junk", {"x": 1}]}]}})
    needs = [n for n in tool.needs(PERSON, "someone") if n["id"] == "differs:a"]
    assert len(needs) == 1 and "see details" in json.dumps(needs[0])


@pytest.mark.parametrize("skipped,words", [
    (0, "no other buckets in the account."),
    (1, "Tidewater doesn't manage 1 other bucket in this account, so it doesn't check it."),
    (2, "Tidewater doesn't manage 2 other buckets in this account, so it doesn't check them."),
])
def test_the_buckets_list_counts_other_buckets(make_tool, skipped, words):
    tool = make_tool({**check_doc(entry()), "unmanaged_skipped": skipped})
    assert tool.page("buckets", {}, PERSON)["line"].endswith(words)


def test_the_buckets_list_shows_each_kind(make_tool):
    tool = make_tool(check_doc(entry("differs", diffs=[diff()]), entry("missing", name="b2"),
                               entry("unreadable", name="b3"), entry(name="b4")))
    rows = {r["title"] if "title" in r else r["id"]: r for r in tool.page("buckets", {}, PERSON)["rows"]}
    text = json.dumps(rows)
    for words in ("No longer matches your rules", "Gone", "Its tags no longer say how it was set up", "In sync"):
        assert words in text


def guard(tool):
    found = {}

    def walk(x):
        if isinstance(x, dict):
            if x.get("label") == "Earlier versions kept" and "line" in x:
                found["v"] = x
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(tool.page("overview", {}, PERSON))
    return found.get("v")


@pytest.mark.parametrize("doc,tone,line", [
    (None, "idle", "Waiting for the first check"),
    (check_doc(), "idle", "No buckets made or adopted here to check"),
    (check_doc(entry()), "ok", "1 bucket checked, as set up"),
    (check_doc(entry(), entry(name="b2")), "ok", "2 buckets checked, all as set up"),
    (check_doc(entry(), entry("missing", name="b2")), "ok", "1 bucket checked, as set up; 1 not read"),
    (check_doc(entry("missing"), entry("unreadable", name="b2")), "idle", "No bucket could be read"),
    (check_doc(entry("differs", diffs=[diff()])), "attention", "1 of 1 bucket differs"),
    (check_doc(entry("differs", diffs=[diff()]), entry("differs", name="b2", diffs=[diff()]), entry(name="b3")),
     "attention", "2 of 3 buckets differ"),
    (check_doc(entry("differs", diffs=[diff()]), entry("missing", name="b2")), "attention", "1 of 1 bucket differs"),
])
def test_the_overview_guardrail_checks_count_only_buckets_read(make_tool, doc, tone, line):
    g = guard(make_tool(doc))
    assert g is not None and (g["tone"], g["line"]) == (tone, line)


def test_a_guardrail_names_the_buckets_off(make_tool):
    g = guard(make_tool(check_doc(entry("differs", diffs=[diff()]), entry(name="b2"))))
    assert g["details"] == entry()["bucket"]
