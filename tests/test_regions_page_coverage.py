"""Regions page data coverage: the Regions page and
`tw-s3 regions` with one region, many, the opt-in regions (the ones an account turns on before use), and a region
that refused the nightly check; and what a refused region does to the kept check, the Buckets list, the Now line
and the Overview. Made-up settings, a made-up account and made-up check results; boto3 and the network fail the
tests."""

from __future__ import annotations

import dataclasses
import io
import json
import re
from datetime import datetime, timezone

import pytest

import tidewater_s3.cli as cli
from tidewater_s3.trouble import trouble_words
from test_b3 import check_doc
from test_change_coverage import no_aws  # noqa: F401 (fixture)
from tidewater_s3.cli import EXIT_DIFFERS, main
from tidewater_s3.recipe import BucketRequest, build_plan, region_short
from tidewater_s3.sample import Sample, SampleError
from tidewater_s3.settings import ANY_REGION, Settings, SettingsError, from_dict, region_table
from tidewater_s3.setup import log_bucket_name
from tidewater_s3.state import UNCHECKED, State, carry_unchecked, check_line, managed_count, problem_parts
from tidewater_s3.web import STATUS_TEXT, BucketsTool
from tidewater_toolkit.serve import Person

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
PERSON = Person("sam-rivera", "admin")
DOC = "111122223333"
# AWS's opt-in regions (turned on per account before use), from the public list of regions.
OPT_IN = ["af-south-1", "ap-east-1", "ap-east-2", "ap-south-2", "ap-southeast-3", "ap-southeast-4", "ap-southeast-5",
          "ap-southeast-6", "ap-southeast-7", "ca-west-1", "eu-central-2", "eu-south-1", "eu-south-2", "il-central-1",
          "me-central-1", "me-south-1", "mx-central-1"]
STANDARD = ["us-east-1", "us-east-2", "us-west-1", "us-west-2", "eu-west-1", "eu-west-2", "eu-west-3", "eu-central-1",
            "eu-north-1", "ap-south-1", "ap-northeast-1", "ap-northeast-2", "ap-northeast-3", "ap-southeast-1",
            "ap-southeast-2", "ca-central-1", "sa-east-1"]


def key(region, name="data"):
    return f"arn:aws:kms:{region}:{DOC}:alias/{name}"


@pytest.fixture
def sample(tmp_path, no_aws, monkeypatch):  # noqa: F811
    sm = Sample(Settings(token_file=str(tmp_path / "console.token"), tag_rules_file=str(tmp_path / "tags.toml")),
                now=lambda: NOW, folder=tmp_path / "state")
    monkeypatch.setattr(cli.LAST_GOOD, "load", lambda path=None, **k: (sm.settings, "", []))
    yield sm
    sm.close()


def tool(sample, state=None, **changes):
    s = from_dict(changes, sample.settings) if changes else sample.settings
    return BucketsTool(s, sample.aws, state or sample.state, clock=lambda: NOW.timestamp())


def regions_page(sample, state=None, **changes):
    return tool(sample, state, **changes).page("regions", {}, PERSON)


def rows(page):
    return {r["key"]: r for r in page["rows"]}


def plain(**values):
    return {"kms_keys": {}, "access_log_buckets": {}, **values}


def ent(name, region="us-east-1", status="ok", **more):
    return {"bucket": name, "region": region, "status": status, "message": "m", "differences": [], **more}


def err(name, region="af-south-1", code="InvalidToken"):
    return {"bucket": name, "region": region, "error": code}


def kept(tmp_path, *docs, at=NOW):
    """A State with each check doc saved in turn, an hour apart, the last at `at`."""
    clock = [at.timestamp() - 3600 * (len(docs) - 1)]
    st = State(tmp_path / "kept", clock=lambda: clock[0])
    for d in docs:
        st.save_check(d)
        clock[0] += 3600
    return st


def doc(*entries, errors=()):
    d = check_doc(*entries)
    clean = d["clean"] and not errors
    return {**d, "errors": list(errors), "clean": clean, "status": "clean" if clean else "differences"}


# ------------------------------------------------------------ one region

def test_one_region_is_one_row_the_default(sample):
    page = regions_page(sample, **plain(regions=["eu-west-1"]))
    assert [r["key"] for r in page["rows"]] == ["eu-west-1"]
    row = page["rows"][0]
    assert row["title"] == "eu-west-1" and row["tone"] == "ok"
    assert row["status"] == "In sync" and row["line"] == "Can make: public, internal (default)"
    assert row["details"] == "Encryption key (KMS): none; log bucket: none"
    assert page["line"] == ("Where you can make buckets, and how sensitive their files may be. "
                            "7 buckets in regions not in the settings: us-east-1.")


def test_one_opt_in_region_alone_is_the_default(sample):
    page = regions_page(sample, **plain(regions=["af-south-1"], kms_keys={"af-south-1": key("af-south-1")}))
    row = rows(page)["af-south-1"]
    assert row["line"].endswith("(default)") and row["tone"] == "ok"
    assert row["details"] == f"Encryption key (KMS): {key('af-south-1')}; log bucket: none"


def test_one_region_and_any_other_is_two_rows_the_star_last(sample):
    page = regions_page(sample, **plain(regions=["us-east-1", "*"]))
    assert [r["key"] for r in page["rows"]] == ["us-east-1", ANY_REGION]
    star = page["rows"][-1]
    assert star["title"] == "Any other standard AWS region" and "default" not in star["line"]


# ------------------------------------------------------------ many regions

def test_every_commercial_region_at_once_one_row_each_in_order(sample):
    every = STANDARD + OPT_IN
    page = regions_page(sample, **plain(regions=every))
    assert [r["key"] for r in page["rows"]] == every
    assert [r["key"] for r in page["rows"] if "(default)" in r["line"]] == ["us-east-1"]
    assert [(r["key"], r["status"]) for r in page["rows"] if r["tone"] != "ok"] == [("us-east-1", ("1 bucket no longer matches your rules"))]


def test_many_regions_with_keys_and_logs_in_some(sample):
    every = STANDARD + OPT_IN
    keys = {r: key(r) for r in every[::2]}
    logs = {r: f"logs-{region_short(r)}-{DOC}" for r in every[1::3]}
    page = regions_page(sample, regions=every, kms_keys=keys, access_log_buckets=logs)
    by = rows(page)
    for r in every:
        assert by[r]["details"] == f"Encryption key (KMS): {keys.get(r, 'none')}; log bucket: {logs.get(r, 'none')}"
        made = by[r]["line"].split("Can make: ", 1)[1].split(" (")[0].split(", ")
        assert ("confidential" in made) == (r in keys)


def test_keys_in_regions_not_offered_follow_the_offered_ones(sample):
    page = regions_page(sample, regions=["us-east-1"], kms_keys={"me-south-1": key("me-south-1")},
                        access_log_buckets={"ap-east-1": "logs-ape1"})
    assert [r["key"] for r in page["rows"]] == ["us-east-1", "me-south-1", "ap-east-1"]
    for r in ("me-south-1", "ap-east-1"):
        assert rows(page)[r]["tone"] == "idle" and "existing buckets only" in rows(page)[r]["line"]


def test_cli_regions_lists_every_region_once(no_aws, tmp_path):  # noqa: F811
    every = STANDARD + OPT_IN
    toml = tmp_path / "s.toml"
    toml.write_text("regions = " + json.dumps(every + every[:3]) + "\n")
    out = io.StringIO()
    assert main(["regions", "--settings", str(toml), "--json"], out=out, err=io.StringIO(), inp=io.StringIO("")) == 0
    assert [r["region"] for r in json.loads(out.getvalue())["regions"]] == every
    out = io.StringIO()
    main(["regions", "--settings", str(toml)], out=out, err=io.StringIO(), inp=io.StringIO(""))
    heads = [line for line in out.getvalue().splitlines() if not line.startswith(" ")]
    assert heads == ["us-east-1 (default)", *every[1:]]


# ------------------------------------------------------------ opt-in regions

@pytest.mark.parametrize("region", OPT_IN)
def test_an_opt_in_region_is_taken_and_named_apart(region):
    s = from_dict({"regions": ["us-east-1", region], "kms_keys": {region: key(region)}})
    assert s.allows_region(region)
    row = {r["region"]: r for r in region_table(s)}[region]
    assert row["new_buckets"] and row["kms_key"] == key(region)
    plan = build_plan(BucketRequest("sales", "exports", "dev", "confidential", 90, region), s, DOC)
    assert plan.region == region and region_short(region) in plan.bucket
    assert plan.expected["encryption"]["kms_key"] == key(region)


def test_opt_in_short_names_are_all_different_from_each_other_and_the_rest():
    shorts = [region_short(r) for r in STANDARD + OPT_IN]
    assert len(set(shorts)) == len(shorts)


@pytest.mark.parametrize("region", OPT_IN)
def test_an_opt_in_region_is_offered_under_any_other(region):
    s = from_dict({"regions": ["us-east-1", "*"]})
    assert s.allows_region(region)
    plan = build_plan(BucketRequest("sales", "exports", "dev", "internal", 90, region), s, DOC)
    assert plan.region == region


@pytest.mark.parametrize("region", ["af-south-1", "il-central-1", "mx-central-1"])
def test_opt_in_log_bucket_names(region):
    s = from_dict({"regions": [region]})
    name = log_bucket_name(s, DOC, region)
    assert region in name and len(name) <= 63


@pytest.mark.parametrize("bad", ["cn-north-1", "us-gov-west-1", "af-south", "AF-SOUTH-1", "af_south_1"])
def test_names_that_are_not_commercial_regions_are_refused(bad):
    # AWS China and GovCloud are said as that (test_partition_edges.py).
    with pytest.raises(SettingsError, match="standard AWS region|tw-s3 works in the standard regions only"):
        from_dict({"regions": ["us-east-1", bad]})


# ------------------------------------------------------------ a refused region: the kept check

def test_a_bucket_read_before_and_refused_now_stays_as_last_read(tmp_path):
    first = doc(ent("a", "us-east-1"), ent("b", "af-south-1"), ent("c", "af-south-1", "differs"))
    second = doc(ent("a", "us-east-1"), errors=[err("b"), err("c")])
    st = kept(tmp_path, first, second)
    r = st.last_check()["result"]
    by = {b["bucket"]: b for b in r["buckets"]}
    assert set(by) == {"a", "b", "c"}
    assert by["b"]["status"] == by["c"]["status"] == UNCHECKED
    assert by["b"]["error"] == "InvalidToken" and by["b"]["region"] == "af-south-1"
    assert by["b"]["read_at"] == "2026-12-15T14:00:00Z"
    assert r["managed"] == 3 and r["counts"] == {"ok": 1, UNCHECKED: 2}
    assert r["errors"] == [err("b"), err("c")] and not r["clean"]


def test_unchecked_twice_keeps_when_it_was_last_read(tmp_path):
    first = doc(ent("b", "af-south-1"))
    refused = doc(errors=[err("b")])
    st = kept(tmp_path, first, refused, refused)
    b = st.last_check()["result"]["buckets"][0]
    assert b["status"] == UNCHECKED and b["read_at"] == "2026-12-15T13:00:00Z"


def test_read_again_once_the_region_answers(tmp_path):
    st = kept(tmp_path, doc(ent("b", "af-south-1")), doc(errors=[err("b")]), doc(ent("b", "af-south-1")))
    b = st.last_check()["result"]["buckets"][0]
    assert b["status"] == "ok" and "error" not in b and "read_at" not in b


def test_a_bucket_never_read_or_gone_is_only_an_error(tmp_path):
    st = kept(tmp_path, doc(ent("gone", status="missing")), doc(errors=[err("new"), err("gone")]))
    r = st.last_check()["result"]
    assert r["buckets"] == [] and len(r["errors"]) == 2 and r["managed"] == 0


def test_no_earlier_check_or_a_failed_one_keeps_only_the_errors(tmp_path):
    assert carry_unchecked(doc(errors=[err("b")]), None)["buckets"] == []
    assert carry_unchecked(doc(errors=[err("b")]), {"at": "x", "result": None, "error": "boom"})["buckets"] == []


def test_damaged_errors_are_left_alone():
    before = {"at": "t", "result": doc(ent("b", "af-south-1"))}
    for errors in ("x", [5, None, {"region": "af-south-1"}, {"bucket": 7}]):
        out = carry_unchecked({**doc(), "errors": errors}, before)
        assert out["buckets"] == []
    out = carry_unchecked(doc(errors=[{"bucket": "b"}]), before)
    assert out["buckets"][0]["region"] == "af-south-1" and out["buckets"][0]["error"] == "no answer"


def test_a_bucket_both_read_and_erred_is_one_entry_the_read_one():
    before = {"at": "t", "result": doc(ent("b"))}
    out = carry_unchecked(doc(ent("b"), errors=[err("b", "us-east-1")]), before)
    assert [b["status"] for b in out["buckets"]] == ["ok"]


def test_the_drift_date_of_an_unread_bucket_is_kept(tmp_path):
    clock = [NOW.timestamp()]
    st = State(tmp_path / "kept", clock=lambda: clock[0])
    st.save_check(doc(ent("c", "af-south-1", "differs")))
    since = st.drift_since()["c"]
    clock[0] += 86400
    st.save_check(doc(errors=[err("c")]))
    assert st.drift_since() == {"c": since}
    clock[0] += 86400
    st.save_check(doc(ent("c", "af-south-1", "differs")))
    assert st.drift_since() == {"c": since}


def test_an_unread_bucket_is_not_counted_as_differing():
    r = carry_unchecked(doc(ent("a"), errors=[err("b")]), {"at": "t", "result": doc(ent("a"), ent("b", "af-south-1"))})
    assert problem_parts(r) == []
    assert check_line(r) == ("Check: 1 bucket could not be read", "attention")
    assert managed_count(r) == 2


# ------------------------------------------------------------ a refused region on the pages

def refused_world(sample, tmp_path, *, refused="af-south-1", n=2, code="InvalidToken"):
    names = [f"r{i}" for i in range(n)]
    first = doc(ent("a"), *(ent(x, refused) for x in names))
    second = doc(ent("a"), errors=[err(x, refused, code) for x in names])
    return kept(tmp_path, first, second)


def test_buckets_list_keeps_the_refused_regions_buckets(sample, tmp_path):
    st = refused_world(sample, tmp_path)
    page = tool(sample, st).page("buckets", {}, PERSON)
    by = rows(page)
    assert set(by) == {"a", "r0", "r1"}
    assert by["r0"]["status"] == STATUS_TEXT[UNCHECKED] == "Could not be read at the last check"
    assert by["r0"]["tone"] == "attention" and "action" not in by["r0"]
    assert by["r0"]["details"] == ("af-south-1; not read at the last check; "
                                   "this is how it was on 2026-12-15T14:00:00Z. " + trouble_words("InvalidToken", "af-south-1"))
    assert "line" not in by["a"] and by["a"]["rich"]["facets"] == ["region"] and "details" not in by["a"]
    assert STATUS_TEXT[UNCHECKED] in page["filters"][0]["values"]


def test_now_line_and_numbers_name_the_refused_region(sample, tmp_path):
    t = tool(sample, refused_world(sample, tmp_path))
    tone, line = t._check_tone()
    assert (tone, line) == ("attention", "2 could not be checked (in af-south-1).")
    numbers = {n["label"]: n["value"] for n in t.status()["numbers"]}
    assert numbers["Buckets"] == 3 and numbers["Differ"] == 0 and numbers["Could not check"] == 2


@pytest.mark.parametrize("regions,words", [
    (["af-south-1"], "af-south-1"),
    (["af-south-1", "me-south-1"], "af-south-1 and me-south-1"),
    (["af-south-1", "me-south-1", "ap-east-1"], "af-south-1, ap-east-1 and me-south-1"),
    (["af-south-1", "me-south-1", "ap-east-1", "il-central-1"], "af-south-1, ap-east-1, il-central-1 and 1 more region"),
    (OPT_IN, "af-south-1, ap-east-1, ap-east-2 and 14 more regions"),
])
def test_now_line_names_at_most_three_refused_regions(sample, tmp_path, regions, words):
    st = kept(tmp_path, doc(errors=[err(f"b{i}", r) for i, r in enumerate(regions)]))
    assert tool(sample, st)._check_tone()[1] == f"{len(regions)} could not be checked (in {words})."


def test_an_error_without_a_region_names_none(sample, tmp_path):
    st = kept(tmp_path, doc(errors=[{"bucket": "x", "region": "", "error": "AccessDenied"}]))
    assert tool(sample, st)._check_tone()[1] == "1 could not be checked."


def test_regions_page_marks_the_refused_region(sample, tmp_path):
    st = refused_world(sample, tmp_path)
    page = regions_page(sample, st, **plain(regions=["us-east-1", "af-south-1"]))
    by = rows(page)
    assert by["us-east-1"]["tone"] == "ok" and by["us-east-1"]["details"] == "Encryption key (KMS): none; log bucket: none"
    assert by["af-south-1"]["tone"] == "attention"
    assert by["af-south-1"]["details"] == ("Encryption key (KMS): none; log bucket: none; "
                                           "the last check could not read 2 buckets. " +
                                           trouble_words("InvalidToken", "af-south-1").rstrip("."))
    assert page["line"] == "Where you can make buckets, and how sensitive their files may be."


def test_regions_page_one_bucket_and_mixed_errors(sample, tmp_path):
    st = kept(tmp_path, doc(errors=[err("x", "me-south-1", "InvalidToken"), err("y", "me-south-1", "AccessDenied"),
                                    err("z", "eu-west-1", "SlowDown")]))
    by = rows(regions_page(sample, st, **plain(regions=["eu-west-1", "me-south-1"])))
    assert "could not read 2 buckets. " in by["me-south-1"]["details"]
    assert "permission" in by["me-south-1"]["details"] and "turned off" in by["me-south-1"]["details"]
    assert "AWS was busy" in by["eu-west-1"]["details"]


def test_a_refused_region_the_settings_do_not_name_goes_on_the_line(sample, tmp_path):
    st = refused_world(sample, tmp_path, refused="ap-east-1", n=1)
    page = regions_page(sample, st, **plain(regions=["us-east-1"]))
    assert [r["key"] for r in page["rows"]] == ["us-east-1"]
    assert page["line"] == ("Where you can make buckets, and how sensitive their files may be. "
                            "ap-east-1: the last check could not read 1 bucket. " + trouble_words("InvalidToken", "ap-east-1"))


def test_a_refused_region_under_any_other_goes_on_the_line(sample, tmp_path):
    st = refused_world(sample, tmp_path, refused="il-central-1", n=3)
    page = regions_page(sample, st, **plain(regions=["us-east-1", "*"]))
    assert rows(page)[ANY_REGION]["tone"] == "attention" and rows(page)[ANY_REGION]["status"] == "Not all read"
    assert page["line"].endswith("il-central-1: the last check could not read 3 buckets. " + trouble_words("InvalidToken", "il-central-1"))


def test_regions_page_with_no_check_or_a_failed_one(sample, tmp_path):
    empty = State(tmp_path / "none", clock=lambda: NOW.timestamp())
    assert all(r["tone"] == "ok" for r in regions_page(sample, empty, **plain(regions=["us-east-1", "af-south-1"]))["rows"])
    failed = State(tmp_path / "failed", clock=lambda: NOW.timestamp())
    failed.save_check(None, error="could not reach AWS (sign-in?)")
    page = regions_page(sample, failed, **plain(regions=["us-east-1"]))
    assert page["rows"][0]["tone"] == "ok" and page["line"] == ("Where you can make buckets, and how sensitive their files "
                                                                "may be.")


def test_overview_counts_the_unread_bucket_and_not_as_read(sample, tmp_path):
    t = tool(sample, refused_world(sample, tmp_path, n=1))
    doc_ = t.page("overview", {}, PERSON)
    checks = {c["label"]: c for c in doc_.get("checks", [])}
    guard = next(c for c in checks.values() if c["label"] not in ("Savings tips", "Size limits"))
    assert guard["tone"] == "ok" and guard["line"] == "1 bucket checked, as set up; 1 not read"


# ------------------------------------------------------------ end to end: a region refusing the check

class RegionRefused:
    """The sample account, with every S3 call in the refused regions failing with code (as an opt-in region turned
    off, or one the sign-in's token is not good for, answers)."""

    def __init__(self, inner, refused, code="InvalidToken"):
        self.inner, self.refused, self.code = inner, set(refused), code

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def s3(self, region):
        return self.client("s3", region)

    def client(self, service, region):
        real = self.inner.client(service, region)
        if region not in self.refused:
            return real
        code = self.code

        class Refused:
            def __getattr__(self, name):
                def call(*a, **k):
                    raise SampleError(code)
                return call
        return Refused()


def run(argv, aws):
    out, err_ = io.StringIO(), io.StringIO()
    code = main(argv, aws=aws, out=out, err=err_, inp=io.StringIO(""))
    return code, out.getvalue() + err_.getvalue()


def test_cli_check_save_with_a_region_refusing(sample):
    eu = sorted(n for n, b in sample.aws.world.buckets.items() if b["region"] == "eu-west-1")
    code, _ = run(["check", "--save"], sample.aws)
    before = {b["bucket"] for b in sample.state.last_check()["result"]["buckets"]}
    managed_eu = [n for n in eu if n in before]
    assert managed_eu
    code, out = run(["check", "--save"], RegionRefused(sample.aws, {"eu-west-1"}))
    assert code == EXIT_DIFFERS
    for n in managed_eu:
        shown = re.sub(r"[0-9]{12}", "[redacted]", n)
        assert f"  {shown} (eu-west-1): could not check" in out
    assert not re.search(r"[0-9]{12}", out)
    r = sample.state.last_check()["result"]
    assert {b["bucket"] for b in r["buckets"]} == before
    unread = {b["bucket"] for b in r["buckets"] if b["status"] == UNCHECKED}
    assert unread == set(managed_eu)
    page = regions_page(sample)
    assert rows(page)["eu-west-1"]["tone"] == "attention"
    assert "could not read" in rows(page)["eu-west-1"]["details"]
    assert "could not read" not in rows(page)["us-east-1"].get("details", "")
    code, _ = run(["check", "--save"], sample.aws)
    r = sample.state.last_check()["result"]
    assert not any(b["status"] == UNCHECKED for b in r["buckets"]) and not r["errors"]


def test_the_home_region_refusing_stops_the_check(sample):
    code, out = run(["check", "--save"], RegionRefused(sample.aws, {"us-east-1"}))
    assert code != 0
    last = sample.state.last_check()
    # The sample's last full check stays on the pages.
    assert last["result"]["managed"] == 10 and "could not list the buckets" in last["error"]


def test_a_dataclass_copy_of_settings_keeps_regions(sample):
    s = dataclasses.replace(sample.settings, regions=("eu-west-1", "af-south-1"))
    assert [r["region"] for r in region_table(s)][:2] == ["eu-west-1", "af-south-1"]
