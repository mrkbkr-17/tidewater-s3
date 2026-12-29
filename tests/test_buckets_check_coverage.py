"""S3 nightly buckets check coverage: the summary counts, the errors
list, an account with no buckets, drift found and kept across checks, and the AWS sign-in running out before, at
and part-way through the check (on the made-up sample account and made-up saved checks). Made-up readings only;
boto3 and the network fail the tests."""

from __future__ import annotations

import json
from importlib import import_module

import pytest

from test_change_coverage import no_aws  # noqa: F401
from test_verify_coverage import (DRIFTED, EU, MANAGED, PERSON, SIMPLE, UNMANAGED, ByBucket, account,  # noqa: F401
                                  aws, by_name, repaired, run, run_check, sample, S)
from tidewater_s3.check import SIGNED_OUT_CODES, CheckStopped, check, signed_out
from tidewater_s3.cli import EXIT_DIFFERS, EXIT_OK
from tidewater_s3.sample import SampleError
from tidewater_s3.state import UNTIL_NEXT_CHECK, State
from tidewater_s3.web import BucketsTool
from tidewater_toolkit.aws import RoleSwitchFailed

CHECK = import_module("tidewater_s3.check")
LISTED = MANAGED + UNMANAGED - 1   # general buckets listed before regional directory reads


def _plain(rows):
    """Error rows without the request ID and time AWS's answer gave them (test_request_id_errors.py checks those)."""
    return [{k: v for k, v in row.items() if k not in ("details", "support")} for row in rows]



def saved(S):
    return State(S.state_dir)


def ordered(aws):
    """The sample account's buckets in the order the check reads them."""
    return [b["Name"] for b in aws.client("s3", "us-east-1").list_buckets()["Buckets"]]


class Expiring(ByBucket):
    """The sign-in runs out after `after` S3 reads (every call after that fails with `code`); counts calls."""

    def __init__(self, inner, after: int, code: str = "ExpiredToken"):
        super().__init__(inner)
        self.after, self.code, self.calls = after, code, 0

    def client(self, service, region):
        inner, me = super().client(service, region), self

        class Counted:
            def __getattr__(self, name):
                fn = getattr(inner, name)
                if not callable(fn) or name.startswith("_"):
                    return fn

                def call(*a, **k):
                    me.calls += 1
                    if me.calls > me.after:
                        raise SampleError(me.code)
                    return fn(*a, **k)
                return call
        return Counted()


def tool(S, clock=None):
    t = BucketsTool(S, None, saved(S), clock=clock or saved(S).clock)
    t.timer_dir = None
    return t


# ------------------------------------------------------------ summary counts

def test_the_counts_add_up_to_the_managed_buckets(aws, account, S):
    doc = run_check(aws, account, S).to_dict()
    assert doc["managed"] == MANAGED == sum(doc["counts"].values()) == len(doc["buckets"])
    assert doc["counts"] == {"ok": MANAGED - 1, "differs": 1}
    assert doc["unmanaged_skipped"] == UNMANAGED and doc["errors"] == [] and doc["clean"] is False


def test_every_kind_is_counted_once(aws, account, S):
    aws.fail_for[("get_public_access_block", SIMPLE)] = "NoSuchBucket"       # gone between listing and reading
    aws.fail_for[("get_bucket_policy", EU)] = "InternalError"                # could not be read
    doc = run_check(aws, account, S).to_dict()
    assert doc["counts"] == {"ok": MANAGED - 3, "differs": 1, "missing": 1}
    assert doc["managed"] == MANAGED - 1 and len(doc["errors"]) == 1
    assert doc["managed"] + doc["unmanaged_skipped"] + len(doc["errors"]) == LISTED + 1


def test_cli_first_line_is_the_counts(aws):
    code, out = run(["check"], aws)
    assert code == EXIT_DIFFERS
    assert out.splitlines()[0] == f"Managed buckets: {MANAGED} (ok {MANAGED - 1}, differs 1)"


def test_cli_json_counts_match_the_text(aws):
    code, out = run(["check", "--json"], aws)
    doc = json.loads(out)
    assert code == EXIT_DIFFERS and doc["status"] == "differences" and doc["managed"] == MANAGED
    assert doc["counts"] == {"ok": MANAGED - 1, "differs": 1} and doc["unmanaged_skipped"] == UNMANAGED


def test_a_saved_check_records_the_counts(aws, S):
    run(["check", "--save"], aws)
    last = saved(S).last_check()
    assert last["error"] is None and last["result"]["managed"] == MANAGED
    assert saved(S).activity()[-1]["what"] == f"Check: 1 of {MANAGED} buckets no longer matches your rules"


def test_status_numbers_after_a_check(aws, S):
    run(["check", "--save"], aws)
    numbers = {n["label"]: n["value"] for n in tool(S).status()["numbers"]}
    assert numbers["Buckets"] == MANAGED and numbers["Differ"] == 1 and numbers["Could not check"] == 0


# ------------------------------------------------------------ the errors list

def test_errors_are_listed_in_the_order_read_with_bucket_region_and_code(aws, account, S):
    aws.fail_for[("get_bucket_versioning", EU)] = "InternalError"
    aws.fail_for[("get_bucket_versioning", SIMPLE)] = "SlowDown"
    r = run_check(aws, account, S)
    order = ordered(aws)
    assert _plain(r.errors) == sorted([{"bucket": SIMPLE, "region": "us-east-1", "error": "SlowDown"},
                               {"bucket": EU, "region": "eu-west-1", "error": "InternalError"}],
                              key=lambda e: order.index(e["bucket"]))
    assert {SIMPLE, EU}.isdisjoint(by_name(r)) and not r.clean


def test_cli_lists_each_error_with_its_region(aws):
    aws.fail_for[("get_bucket_versioning", EU)] = "InternalError"
    code, out = run(["check"], aws)
    assert code == EXIT_DIFFERS and f"  {EU} (eu-west-1): could not check" in out


def test_errors_alone_say_how_many_could_not_be_checked(aws):
    repaired(aws).fail_for[("get_bucket_versioning", EU)] = "InternalError"
    aws.fail_for[("get_bucket_versioning", SIMPLE)] = "InternalError"
    code, out = run(["check"], aws)
    assert code == EXIT_DIFFERS and out.rstrip().endswith("2 buckets could not be checked. Nothing was changed.")


def test_a_saved_error_list_shows_on_the_now_line_and_numbers(aws, S):
    repaired(aws).fail_for[("get_bucket_versioning", EU)] = "InternalError"
    run(["check", "--save"], aws)
    t = tool(S)
    status = t.status()
    numbers = {n["label"]: n["value"] for n in status["numbers"]}
    assert status["tone"] == "attention" and "1 could not be checked (in eu-west-1)" in status["line"]
    assert numbers["Could not check"] == 1


@pytest.mark.parametrize("code", ["InvalidToken", "InvalidClientTokenId", "EndpointConnectionError",
                                  "AccessDenied", "InternalError"])
def test_one_region_refusing_is_an_error_the_others_are_read(aws, account, S, code):
    # An opt-in region turned off, or no network to one region's address, is not the sign-in running out.
    aws.fail_for[("get_bucket_tagging", EU)] = code
    r = run_check(aws, account, S)
    if code == "AccessDenied":         # a bucket not ours (another account's name) is skipped
        assert r.errors == [] and r.skipped == UNMANAGED + 1
    else:
        assert _plain(r.errors) == [{"bucket": EU, "region": "eu-west-1", "error": code}]
    assert len(r.buckets) == MANAGED - 1


# ------------------------------------------------------------ no buckets

@pytest.fixture
def emptied(aws):
    aws.world.buckets.clear()
    return aws


def test_an_account_with_no_buckets_is_clean_and_counts_nothing(emptied, account, S):
    doc = run_check(emptied, account, S).to_dict()
    assert doc == {"clean": True, "managed": 0, "counts": {}, "unmanaged_skipped": 0, "unmanaged": [], "buckets": [],
                   "errors": []}


def test_cli_with_no_buckets_says_so(emptied):
    code, out = run(["check"], emptied)
    assert code == EXIT_OK
    assert out.splitlines() == ["Managed buckets: 0 (none)", "No managed buckets; nothing to check."]


def test_cli_with_only_unmanaged_buckets_says_so(aws, account, S):
    for name in [n for n, b in aws.world.buckets.items() if n in {e["bucket"] for e in run_check(aws, account, S).buckets}]:
        del aws.world.buckets[name]
    code, out = run(["check", "--json"], aws)
    doc = json.loads(out)
    assert code == EXIT_OK and doc["managed"] == 0 and doc["unmanaged_skipped"] == UNMANAGED and doc["clean"]
    assert run(["check"], aws)[1].splitlines()[-1] == "No managed buckets; nothing to check."


def test_a_saved_check_of_no_buckets(emptied, S):
    run(["check", "--save"], emptied)
    st = saved(S)
    assert st.activity()[-1]["what"] == "Check: no buckets to check yet" and st.drift_since() == {}
    t = tool(S)
    assert t.status()["line"] == "No buckets to check yet." and t.status()["tone"] == "ok"
    page = t.page("buckets", {}, PERSON)
    assert page["rows"] == [] and page["line"].startswith("As of the check at ")


def test_the_last_bucket_gone_empties_the_list(aws, S):
    run(["check", "--save"], aws)
    aws.world.buckets.clear()
    run(["check", "--save"], aws)
    assert saved(S).last_check()["result"]["buckets"] == [] and saved(S).drift_since() == {}


# ------------------------------------------------------------ drift found

def test_drift_is_named_setting_by_setting(aws, account, S):
    b = by_name(run_check(aws, account, S))[DRIFTED]
    assert b["status"] == "differs" and b["message"] == f"{len(b['differences'])} settings differ from the recipe."
    assert len(b["differences"]) >= 2
    assert all(set(d) >= {"setting", "expected", "found"} for d in b["differences"])


def test_cli_drift_text_lists_each_difference_and_changes_nothing(aws):
    before = json.dumps(aws.world.buckets[DRIFTED]["config"], sort_keys=True, default=str)
    code, out = run(["check"], aws)
    assert code == EXIT_DIFFERS and out.rstrip().endswith("Differences found. Nothing was changed.")
    assert f"  {DRIFTED} (us-east-1): differs." in out and "expected" in out
    assert json.dumps(aws.world.buckets[DRIFTED]["config"], sort_keys=True, default=str) == before


def test_drift_found_is_dated_once_and_kept_across_checks(aws, S):
    run(["check", "--save"], aws)
    first = saved(S).drift_since()
    assert list(first) == [DRIFTED]
    run(["check", "--save"], aws)
    assert saved(S).drift_since() == first          # still drifted: the first date stays


def test_drift_put_right_clears_its_date(aws, S):
    run(["check", "--save"], aws)
    del aws.world.buckets[DRIFTED]
    run(["check", "--save"], aws)
    assert saved(S).drift_since() == {}


def test_drift_found_asks_on_needs_you(aws, S):
    run(["check", "--save"], aws)
    items = tool(S).needs(PERSON, "someone")
    assert any(DRIFTED in json.dumps(i) for i in items)


# ------------------------------------------------------------ the sign-in running out

@pytest.mark.parametrize("code", sorted(SIGNED_OUT_CODES - {"RoleSwitchFailed"}))
def test_every_run_out_sign_in_code_is_named(code):
    words = signed_out(SampleError(code))
    assert words and "sign" in words.lower()


def test_a_run_out_sign_in_by_exception_name_is_named():
    class TokenRetrievalError(Exception):
        pass
    assert signed_out(TokenRetrievalError("x"))


def test_a_role_switch_refused_is_named():
    assert signed_out(RoleSwitchFailed("tool-role", "made-up words"))


@pytest.mark.parametrize("code", ["InvalidToken", "InvalidClientTokenId", "AccessDenied", "InternalError",
                                  "EndpointConnectionError", "NoSuchBucket"])
def test_other_codes_are_not_a_run_out_sign_in(code):
    assert signed_out(SampleError(code)) is None


@pytest.mark.parametrize("after", [1, 2, 5, 20, 60])
def test_the_check_stops_where_the_sign_in_runs_out(sample, account, S, after):
    aws = Expiring(sample.aws, after)
    with pytest.raises(CheckStopped) as stopped:
        run_check(aws, account, S)
    assert stopped.value.listed == LISTED and 0 <= stopped.value.looked < LISTED
    assert aws.calls == after + 1                   # one refused call, then nothing more is asked
    assert stopped.value.record().startswith(f"it stopped after {stopped.value.looked} of {LISTED} buckets. ")
    assert "sign" in stopped.value.words.lower() and "ExpiredToken" not in stopped.value.record()


def test_no_bucket_is_listed_as_could_not_check_when_the_sign_in_runs_out(sample, account, S):
    with pytest.raises(CheckStopped):
        run_check(Expiring(sample.aws, 3), account, S)


def test_the_sign_in_running_out_in_the_last_bucket_still_stops(aws, account, S):
    last = ordered(aws)[-1]
    aws.fail_for[("get_bucket_tagging", last)] = "ExpiredToken"
    with pytest.raises(CheckStopped) as stopped:
        run_check(aws, account, S)
    assert stopped.value.looked == LISTED - 1


def test_the_sign_in_running_out_while_asking_where_a_bucket_is_stops(aws, account, S):
    class NoRegions(ByBucket):
        def client(self, service, region):
            inner = super().client(service, region)

            class C:
                def __getattr__(self, name):
                    fn = getattr(inner, name)
                    if name == "list_buckets":
                        return lambda **k: {**fn(**k), "Buckets": [{"Name": b["Name"]} for b in fn(**k)["Buckets"]]}
                    if name == "get_bucket_location":
                        def refuse(**k):
                            raise SampleError("ExpiredTokenException")
                        return refuse
                    return fn
            return C()
    with pytest.raises(CheckStopped) as stopped:
        run_check(NoRegions(aws), account, S)
    assert stopped.value.looked == 0


def test_the_sign_in_running_out_while_planning_a_repair_stops(aws, account, S, monkeypatch):
    def run_out(*a, **k):
        raise SampleError("ExpiredToken")
    monkeypatch.setattr(CHECK, "plan_fix", run_out)
    with pytest.raises(CheckStopped):
        run_check(aws, account, S, fix_plans=True)


def test_a_repair_plan_refused_on_its_merits_keeps_the_drift(aws, account, S, monkeypatch):
    def refused(*a, **k):
        raise SampleError("AccessDenied")
    monkeypatch.setattr(CHECK, "plan_fix", refused)
    b = by_name(run_check(aws, account, S, fix_plans=True))[DRIFTED]
    assert b["status"] == "differs" and "missing a permission" in b["fix_plan_error"]


def test_the_sign_in_running_out_in_a_key_read_stops(aws, account, S):
    aws.fail["describe_key"] = "ExpiredToken"
    aws.fail["get_key_policy"] = "ExpiredToken"
    try:
        r = run_check(aws, account, S)
    except CheckStopped as e:
        assert e.listed == LISTED
    else:                                    # no KMS bucket in the sample: nothing read a key
        assert not r.errors


def test_cli_stopped_part_way_says_sign_in_again_in_one_line(sample, S):
    code, out = run(["check"], Expiring(sample.aws, 4))
    assert code not in (EXIT_OK, EXIT_DIFFERS)
    lines = out.strip().splitlines()
    assert lines[0].startswith("Error (aws): ") and "aws sso login" in lines[0]
    # one line of words; AWS's request ID and time only under it, for a support case (tidewater-s3-request-id-errors)
    assert len(lines) == 2 and lines[1].startswith("  For a support case: AWS request ID ")
    assert "could not check" not in out and "Traceback" not in out


def test_cli_stopped_part_way_json_is_one_error_document(sample):
    code, out = run(["check", "--json"], Expiring(sample.aws, 4))
    doc = json.loads(out)
    assert code not in (EXIT_OK, EXIT_DIFFERS) and doc["status"] == "error" and doc["error"] == "aws"


def test_a_saved_check_stopped_part_way_keeps_the_last_full_check(aws, sample, S):
    run(["check", "--save"], aws)
    good = saved(S).last_check()
    snoozed_item = f"repair:{DRIFTED}"
    saved(S).snooze(snoozed_item, UNTIL_NEXT_CHECK)
    drifted = saved(S).drift_since()
    code, _ = run(["check", "--save"], Expiring(sample.aws, 6))
    last = saved(S).last_check()
    assert code != EXIT_OK
    assert last["result"] == good["result"] and last["at"] == good["at"]
    assert last["error"].startswith(f"it stopped after ") and f"of {LISTED} buckets. " in last["error"]
    assert "ExpiredToken" not in last["error"] and isinstance(last["failed_at"], str)
    assert saved(S).drift_since() == drifted and DRIFTED in drifted  # the drift date is not lost
    assert saved(S).snoozed(snoozed_item)                          # nothing was read: the snooze waits
    a = saved(S).activity()[-1]
    assert (a["what"], a["tone"], a["details"]) == ("The check could not run", "broken", last["error"])


def test_the_pages_after_a_stopped_check(aws, sample, S):
    run(["check", "--save"], aws)
    run(["check", "--save"], Expiring(sample.aws, 6))
    t = tool(S)
    status = t.status()
    assert status["tone"] == "broken" and status["line"].startswith("The last check could not run: it stopped after")
    page = t.page("buckets", {}, PERSON)
    assert len(page["rows"]) == MANAGED                           # not "No managed buckets yet"
    assert "The latest check could not run: it stopped after" in page["line"]
    overview = t.page("overview", {}, PERSON)
    assert all(c["line"] != "Waiting for the first check" for c in overview.get("checks", []))


def test_a_good_check_after_a_stopped_one_clears_the_failure(aws, sample, S):
    run(["check", "--save"], aws)
    run(["check", "--save"], Expiring(sample.aws, 6))
    run(["check", "--save"], aws)
    last = saved(S).last_check()
    assert last["error"] is None and "failed_at" not in last and last["result"]["managed"] == MANAGED
    assert tool(S).status()["tone"] == "attention"                # the drift, not the failure


def test_a_stopped_check_with_no_check_before_keeps_nothing(sample, S):
    code, _ = run(["check", "--save"], Expiring(sample.aws, 2))
    last = saved(S).last_check()
    assert code != EXIT_OK and "it stopped after" in last["error"]
    # The sample seeds a check; one that never had a full check keeps none.
    fresh = State(S.state_dir + "-fresh")
    fresh.save_check(None, error="made-up")
    assert fresh.last_check()["result"] is None


def test_the_sign_in_run_out_before_listing_is_recorded_in_words(aws, S):
    run(["check", "--save"], aws)
    aws.fail["list_buckets"] = "ExpiredToken"
    code, out = run(["check", "--save"], aws)
    last = saved(S).last_check()
    assert code != EXIT_OK and "aws sso login" in out
    assert last["error"].startswith("could not list the buckets. ") and "sign" in last["error"]
    assert last["result"]["managed"] == MANAGED


def test_the_sign_in_run_out_before_anything_is_recorded_in_words(aws, S, monkeypatch):
    def run_out():
        raise SampleError("ExpiredToken")
    monkeypatch.setattr(aws, "account_id", run_out)
    code, out = run(["check", "--save"], aws)
    last = saved(S).last_check()
    assert code != EXIT_OK and "Traceback" not in out
    assert last["error"].startswith("could not reach AWS: ") and "sign" in last["error"].lower()


def test_a_refresh_after_a_stopped_check_keeps_the_failure(aws, sample, S):
    run(["check", "--save"], aws)
    run(["check", "--save"], Expiring(sample.aws, 6))
    st = saved(S)
    entry = st.entry(SIMPLE)
    st.refresh(SIMPLE, entry)
    assert "it stopped after" in st.last_check()["error"] and st.last_check()["result"]["managed"] == MANAGED
