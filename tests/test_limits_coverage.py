"""Size limits, the state lock and kept state: probes on made-up values in temp state folders. Offline."""

import io
import json
import math
import os

import pytest

from conftest import ACCOUNT, FakeAws, owner, stub_describe
from tidewater_s3 import cli
from tidewater_s3 import limits as L
from tidewater_s3 import state as STATE
from tidewater_s3.recipe import BucketRequest, PlanRefused, build_plan
from tidewater_s3.settings import Settings, from_dict
from tidewater_s3.state import State
from tidewater_s3.web import BucketsTool, openapi_doc
from tidewater_toolkit import serve
from tidewater_toolkit.testing import SECRET, console_header

REGION = "us-east-1"
NOW = 1_800_000_000.0
S = Settings()
BASE = build_plan(BucketRequest("sales", "reports", "dev", "internal", 90, REGION), S, ACCOUNT)
BUCKET = BASE.bucket


def stats(**sizes):
    return {"per_bucket": {b: {"size_gb": gb, "objects": 10, "region": REGION} for b, gb in sizes.items()},
            "metrics_on": [], "days": [], "objects": [], "cost": [], "size_gb": {}, "requests": {}, "errors": []}


def check_doc(*entries):
    return {"clean": True, "managed": len(entries), "counts": {"ok": len(entries)}, "unmanaged_skipped": 0,
            "buckets": [{"region": REGION, "status": "ok", "message": "m", "differences": [], **e} for e in entries],
            "errors": []}


@pytest.mark.parametrize("bad", ["²", "٣٣", "５００", "0x10", "1e3", "+5", " ", 500.0, -3, 0, [], {}])
def test_parse_limit_refuses_what_is_not_ascii_whole_gb(bad):
    assert L.parse_limit(bad) is None


def test_parse_limit_trims_and_keeps_the_edges():
    assert L.parse_limit(" 500 ") == 500 and L.parse_limit("1") == 1
    assert L.parse_limit(str(L.MAX_LIMIT_GB)) == L.MAX_LIMIT_GB and L.parse_limit(L.MAX_LIMIT_GB + 1) is None


@pytest.mark.parametrize("bad", ["abc", -5, 0, True, 2.5, [], {"x": 1}, "²", 10**12])
def test_a_bad_kept_limit_is_ignored(bad):
    s = from_dict({"size_limit_gb": 1000})
    assert L.limit_for("a", {"size_limit_gb": bad}, s) == (1000, "settings (size_limit_gb)")
    assert L.limit_for("a", {"size_limit_gb": bad}, S) == (None, "")


def test_a_kept_limit_as_text_still_counts():
    assert L.limit_for("a", {"size_limit_gb": "250"}, S) == (250, "bucket tag")


@pytest.mark.parametrize("size", ["12", None, True, -1.0, math.nan, math.inf, [], {}])
def test_sizes_leave_out_a_bad_storage_number(size):
    s = from_dict({"size_limit_gb": 100})
    assert L.sizes({"per_bucket": {"a": {"size_gb": size}, "b": {"size_gb": 50.0}}},
                   check_doc({"bucket": "a"}, {"bucket": "b"}), s) == [
        {"bucket": "b", "size_gb": 50.0, "limit_gb": 100, "source": "settings (size_limit_gb)", "percent": 50.0,
         "state": "ok"}]


@pytest.mark.parametrize("doc", [[], "x", {"per_bucket": []}, {"per_bucket": "x"}, {"per_bucket": {"a": "x"}},
                                 {"per_bucket": {"a": None}}, {"per_bucket": None}])
def test_sizes_survive_damaged_storage_numbers(doc):
    assert L.sizes(doc, check_doc({"bucket": "a"}), from_dict({"size_limit_gb": 100})) == []


@pytest.mark.parametrize("doc", [[], "x", {"buckets": "x"}, {"buckets": ["x", None, {"no": 1}, {"bucket": 5}]}])
def test_sizes_survive_a_damaged_check(doc):
    found = L.sizes(stats(a=150.0), doc, from_dict({"size_limit_gb": 100}))
    assert [a["bucket"] for a in found] == ["a"]


def test_without_a_check_the_settings_limits_cover_the_measured_buckets():
    s = from_dict({"size_limits": {"aaa": 10}})
    assert [(a["bucket"], a["state"]) for a in L.sizes(stats(aaa=11.0, b=99.0), None, s)] == [("aaa", "over")]
    assert [a["bucket"] for a in L.sizes(stats(aaa=11.0, b=99.0), check_doc({"bucket": "b"}), s)] == []


def test_exactly_at_the_limit_is_near_not_over():
    s = from_dict({"size_limit_gb": 100, "size_warn_percent": 100})
    (a,) = L.sizes(stats(a=100.0), None, s)
    assert a["state"] == "near" and a["percent"] == 100.0


def test_warn_percent_edge():
    s = from_dict({"size_limit_gb": 100, "size_warn_percent": 80})
    assert [a["state"] for a in L.sizes(stats(a=80.0, b=79.99), None, s)] == ["near", "ok"]


def test_order_over_then_near_then_ok_by_percent_then_name():
    s = from_dict({"size_limit_gb": 100})
    found = L.sizes(stats(z=50.0, y=50.0, x=101.0, w=200.0, v=95.0), None, s)
    assert [a["bucket"] for a in found] == ["w", "x", "v", "y", "z"]


def test_line_never_says_100_percent_when_under_or_over():
    s = from_dict({"size_limit_gb": 1000})
    under, = L.sizes(stats(a=999.6), None, s)
    over, = L.sizes(stats(a=1000.4), None, s)
    assert under["state"] == "near" and "(100%)" not in L.line(under)
    assert over["state"] == "over" and "(100%)" not in L.line(over)
    exact, = L.sizes(stats(a=1000.0), None, s)
    assert L.line(exact).endswith("(100%)")


def test_line_sizes():
    s = from_dict({"size_limit_gb": 1000})
    tiny, = L.sizes(stats(a=0.004), None, s)
    zero, = L.sizes(stats(a=0.0), None, s)
    big, = L.sizes(stats(a=12345.0), None, s)
    assert L.line(tiny).startswith("under 0.1 GB of 1,000 GB") and L.line(zero).startswith("0.0 GB")
    assert L.line(big) == "12,345.0 GB of 1,000 GB (1234%)"


def test_text_heads():
    s = from_dict({"size_limit_gb": 100})
    assert L.text(L.sizes(stats(a=10.0), None, s), None).startswith("No bucket over its size limit:")
    assert L.text(L.sizes(stats(a=95.0), None, s), "T").startswith("No bucket over its size limit, 1 near it "
                                                                    "(storage numbers from T):")
    assert L.text([], None).startswith("No size limits set")


# ------------------------------------------------------------ the plan


def tagset(**extra):
    tags = {**BASE.expected["tags"], **extra}
    return {"get_bucket_tagging": {"TagSet": [{"Key": k, "Value": v} for k, v in tags.items()]}}


def at(stub):
    stub.add_response("get_bucket_location", {}, owner(BASE))


def test_a_limit_tag_set_by_hand_to_nonsense_is_replaced_or_removed_in_plain_words(aws):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, BASE, change=tagset(**{L.TAG_SIZE_LIMIT: "lots"}))
    plan = L.plan_limit(aws.s3, ACCOUNT, S, BUCKET, None)
    assert any("not a valid limit" in n for n in plan.notes), plan.notes
    assert not any("lots GB" in n for n in plan.notes)


def test_the_50_tag_limit(aws):
    stub = aws.stub()
    at(stub)
    many = {f"k{i}": "v" for i in range(50 - len(BASE.expected["tags"]))}
    stub_describe(stub, BASE, change=tagset(**many))
    with pytest.raises(PlanRefused, match="50 tags"):
        L.plan_limit(aws.s3, ACCOUNT, S, BUCKET, 10)


def test_removing_with_no_fallback_says_no_limit_applies(aws):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, BASE, change=tagset(**{L.TAG_SIZE_LIMIT: "5"}))
    plan = L.plan_limit(aws.s3, ACCOUNT, S, BUCKET, None)
    assert any("no limit applies then" in n for n in plan.notes)


def test_unmanaged_and_unrebuildable_buckets_are_refused(aws):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, BASE, change={"get_bucket_tagging": {"TagSet": [{"Key": "Owner", "Value": "x"}]}})
    with pytest.raises(PlanRefused, match="only on buckets made or adopted with it"):
        L.plan_limit(aws.s3, ACCOUNT, S, BUCKET, 10)


# ------------------------------------------------------------ the state folder and its lock


def test_a_stale_lock_file_left_behind_does_not_stop_a_save(tmp_path):
    folder = tmp_path / "state"
    folder.mkdir()
    (folder / STATE.LOCK_FILE).write_text("12345")    # left by a process that died
    State(folder, clock=lambda: NOW).save_check(check_doc({"bucket": "a"}))
    assert State(folder).entry("a")["status"] == "ok"


def test_a_read_only_lock_file_does_not_stop_a_save(tmp_path):
    folder = tmp_path / "state"
    folder.mkdir()
    (folder / STATE.LOCK_FILE).write_text("")
    os.chmod(folder / STATE.LOCK_FILE, 0o400)
    State(folder, clock=lambda: NOW).save_check(check_doc({"bucket": "a"}))
    assert State(folder).entry("a") is not None


def test_a_lock_that_is_a_folder_does_not_stop_a_save(tmp_path):
    folder = tmp_path / "state"
    (folder / STATE.LOCK_FILE).mkdir(parents=True)
    st = State(folder, clock=lambda: NOW)
    st.save_check(check_doc({"bucket": "a"}))
    st.refresh("a", {"bucket": "a", "status": "ok", "size_limit_gb": 5})
    assert st.entry("a")["size_limit_gb"] == 5


def test_missing_state_reads_as_nothing_and_writes_create_it(tmp_path):
    st = State(tmp_path / "no" / "such", clock=lambda: NOW)
    assert st.last_check() is None and st.stats() is None and st.entry("a") is None
    st.refresh("a", {"bucket": "a", "status": "ok", "size_limit_gb": 7})
    assert st.entry("a")["size_limit_gb"] == 7
    assert (tmp_path / "no" / "such").stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize("doc", [{"at": "T", "stats": []}, {"at": "T", "stats": "x"}, {"at": "T", "stats": None},
                                 {"at": "T", "stats": {"per_bucket": []}},
                                 {"at": "T", "stats": {"per_bucket": {"a": "x", "b": {"size_gb": "lots"}}}}])
def test_damaged_stats_read_as_no_numbers(tmp_path, doc):
    folder = tmp_path / "state"
    folder.mkdir()
    (folder / STATE.STATS_FILE).write_text(json.dumps(doc))
    kept = State(folder).stats()
    per = ((kept or {}).get("stats") or {}).get("per_bucket", {})
    assert isinstance(per, dict) and all(isinstance(v, dict) for v in per.values())
    assert all(v.get("size_gb") is None or isinstance(v["size_gb"], (int, float)) for v in per.values())


# ------------------------------------------------------------ the service and the command line on damaged state


def service(tmp_path, settings=None):
    aws = FakeAws()
    state = State(tmp_path / "state", clock=lambda: NOW)
    tool = BucketsTool(settings or from_dict({"size_limit_gb": 100}), aws, state, clock=lambda: NOW)
    svc = serve.Service(tool, SECRET, tool_id="buckets", openapi_doc=openapi_doc(), clock=lambda: NOW)

    def call(method, path, body=None):
        data = json.dumps(body).encode() if body is not None else b""
        return svc.handle(method, path, console_header(SECRET, "pat", (), "buckets", now=NOW), data)
    return state, call


@pytest.mark.parametrize("stats_doc", [{"at": "T", "stats": []}, {"at": "T", "stats": {**stats(), "per_bucket": []}},
                                       {"at": "T", "stats": {**stats(), "per_bucket": {"a": {"size_gb": "lots"}}}},
                                       {"at": "T", "stats": {**stats(), "per_bucket": {"a": "x"}}}])
def test_pages_and_needs_survive_damaged_numbers_and_kept_limits(tmp_path, stats_doc):
    state, call = service(tmp_path)
    state.save_check(check_doc({"bucket": "a", "size_limit_gb": "lots"}))
    (tmp_path / "state" / STATE.STATS_FILE).write_text(json.dumps(stats_doc))
    assert call("GET", "/v1/pages/overview")[0] == 200
    assert call("GET", "/v1/needs")[0] == 200
    assert call("GET", "/v1/pages/overview")[1]["checks"]   # drawn, with no size check from damaged numbers


def test_needs_and_overview_use_the_settings_when_a_kept_limit_is_bad(tmp_path):
    state, call = service(tmp_path)
    state.save_check(check_doc({"bucket": "a", "size_limit_gb": -1}))
    state.save_stats(stats(a=150.0))
    assert [i["id"] for i in call("GET", "/v1/needs")[1]["items"]] == ["size:a"]


def test_cli_sizes_with_no_state_folder(tmp_path):
    settings = tmp_path / "s.toml"
    settings.write_text(f'state_dir = "{tmp_path / "none"}"\nsize_limit_gb = 10\n')
    out = io.StringIO()
    assert cli.main(["sizes", "--settings", str(settings)], out=out) == 0
    assert out.getvalue().startswith("No size limits set")
    assert not (tmp_path / "none").exists()


def test_cli_sizes_with_damaged_state(tmp_path):
    folder = tmp_path / "state"
    folder.mkdir()
    (folder / STATE.STATS_FILE).write_text('{"at": "T", "stats": {"per_bucket": {"a": {"size_gb": "x"}}}}')
    (folder / STATE.CHECK_FILE).write_text("{not json")
    settings = tmp_path / "s.toml"
    settings.write_text(f'state_dir = "{folder}"\nsize_limit_gb = 10\n')
    out = io.StringIO()
    assert cli.main(["sizes", "--json", "--settings", str(settings)], out=out) == 0
    assert json.loads(out.getvalue())["buckets"] == []


# ------------------------------------------------------------ odd digits on the form and the command line (were a crash)


def test_the_form_refuses_odd_digits_plainly(tmp_path):
    _, call = service(tmp_path)
    for raw in ("²", "５００", "1e3"):
        code, doc = call("POST", "/v1/plan", {"type": "s3_bucket", "action": "limit", "bucket": BUCKET,
                                              "fields": {"limit_gb": raw}})
        assert code == 422, (raw, doc)


def test_the_command_line_refuses_odd_digits_plainly(aws):
    err = io.StringIO()
    assert cli.main(["limit", BUCKET, "²"], aws=aws, out=io.StringIO(), err=err) != 0
    assert "Traceback" not in err.getvalue() and "whole GB" in err.getvalue()


def test_off_in_any_case_on_the_command_line(aws):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, BASE, change=tagset(**{L.TAG_SIZE_LIMIT: "5"}))
    out = io.StringIO()
    assert cli.main(["limit", BUCKET, " OFF "], aws=aws, out=out) == 0
    assert "Dry run" in out.getvalue() and "own limit of 5 GB goes" in out.getvalue()


# ------------------------------------------------------------ another process holding the lock


def test_a_save_waits_for_another_process_holding_the_lock(tmp_path):
    import subprocess
    import sys
    import time
    folder = tmp_path / "state"
    folder.mkdir()
    holder = subprocess.Popen([sys.executable, "-c", (
        "import fcntl, os, sys, time\n"
        f"fd = os.open({str(folder / STATE.LOCK_FILE)!r}, os.O_WRONLY | os.O_CREAT, 0o600)\n"
        "fcntl.flock(fd, fcntl.LOCK_EX)\nprint('held', flush=True)\ntime.sleep(0.6)\n")], stdout=subprocess.PIPE)
    try:
        assert holder.stdout.readline().strip() == b"held"
        started = time.monotonic()
        State(folder, clock=lambda: NOW).refresh("a", {"bucket": "a", "status": "ok"})
        assert time.monotonic() - started > 0.2      # waited for the other writer, then wrote
        assert State(folder).entry("a") is not None
    finally:
        holder.wait(timeout=10)


def test_a_lock_left_by_a_killed_process_is_free(tmp_path):
    import subprocess
    import sys
    folder = tmp_path / "state"
    folder.mkdir()
    subprocess.run([sys.executable, "-c", (
        "import fcntl, os\n"
        f"fd = os.open({str(folder / STATE.LOCK_FILE)!r}, os.O_WRONLY | os.O_CREAT, 0o600)\n"
        "fcntl.flock(fd, fcntl.LOCK_EX)\nos._exit(9)\n")], check=False, timeout=10)
    State(folder, clock=lambda: NOW).refresh("a", {"bucket": "a", "status": "ok"})
    assert State(folder).entry("a") is not None


def test_a_managed_bucket_whose_tags_no_longer_rebuild_it_is_refused(aws):
    stub = aws.stub()
    at(stub)
    stub_describe(stub, BASE, change={"get_bucket_tagging": {"TagSet": [{"Key": "ManagedBy", "Value": S.managed_by}]}})
    with pytest.raises(PlanRefused, match="adopt it again"):
        L.plan_limit(aws.s3, ACCOUNT, S, BUCKET, 10)


def test_a_limit_on_a_bucket_s3_is_emptying_keeps_it_emptying(aws):
    from tidewater_s3.recipe import TAG_EMPTYING
    stub = aws.stub()
    at(stub)
    stub_describe(stub, BASE, change=tagset(**{TAG_EMPTYING: "2026-12-01"}))
    plan = L.plan_limit(aws.s3, ACCOUNT, S, BUCKET, 10)
    assert plan.expected["tags"][TAG_EMPTYING] == "2026-12-01" and plan.expected["tags"][L.TAG_SIZE_LIMIT] == "10"
    assert [c.operation for c in plan.calls] == ["PutBucketTagging"]
