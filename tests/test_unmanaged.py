"""The buckets S3 does not manage: what the check keeps of each, and the search in them (GET /v1/unmanaged). Made-up data."""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone

from schema_check import against

from test_change_coverage import no_aws  # noqa: F401
from test_verify_coverage import UNMANAGED, ByBucket, account, aws, run_check, sample, S  # noqa: F401
from test_who_may_change import ADMIN, EDITOR, VIEWER, ask, svc  # noqa: F401
from tidewater_s3 import unmanaged as U
from tidewater_s3.state import State
from tidewater_s3.web import UNKNOWN_ROLE

PLAIN, OTHERS = "old-website-backup-2019", "cf-templates-made-up-us-east-1"
AT = "2026-12-26T02:30:00Z"


def reasons(result):
    return {r["bucket"]: r["reason"] for r in result.unmanaged}


def tag(aws, name, **tags):  # noqa: F811
    aws.world.buckets[name]["config"]["tagging"] = {"TagSet": [{"Key": k, "Value": v} for k, v in tags.items()]}


def last(*rows, buckets=(), errors=(), at=AT):
    return {"at": at, "result": {"buckets": [{"bucket": b} for b in buckets], "errors": list(errors), "unmanaged": list(rows)}}


def searched(*a, **kw):
    doc = U.search(*a, **kw)
    assert against(doc, "service/unmanaged.json") == []
    return doc


# ------------------------------------------------------------ what the check keeps

def test_the_sample_keeps_each_bucket_it_skips_with_its_reason(aws, account, S):  # noqa: F811
    r = run_check(aws, account, S)
    kept = {x["bucket"]: x for x in r.unmanaged}
    assert len(kept) == r.skipped == UNMANAGED
    assert (kept[PLAIN]["reason"], kept[OTHERS]["reason"], kept[OTHERS]["managed_by"]) == ("none", "other-tool", "terraform")
    made = aws.world.buckets[PLAIN]["created"].astimezone(timezone.utc).date().isoformat()
    assert kept[PLAIN] == {"bucket": PLAIN, "region": "us-east-1", "created": made, "reason": "none"}
    logs = set(S.access_log_buckets.values())
    assert logs and all(kept[n]["managed_by"] == f"{S.managed_by}/setup" for n in logs)    # its own, but not to choose


def test_a_bucket_aws_refuses_and_one_with_old_access(aws, account, S):  # noqa: F811
    aws.fail_for[("get_bucket_tagging", PLAIN)] = "AccessDenied"
    tag(aws, OTHERS, ManagedBy="terraform", TwGrantMadeUp="read r / made up")
    r = run_check(aws, account, S)
    assert reasons(r)[PLAIN] == "refused" and reasons(r)[OTHERS] == "old-access"
    assert [x["bucket"] for x in r.refused] == [PLAIN]
    assert "managed_by" not in next(x for x in r.unmanaged if x["bucket"] == OTHERS)


def test_no_tags_at_all_is_free_to_choose_and_a_bucket_gone_meanwhile_is_not_kept(aws, account, S):  # noqa: F811
    aws.fail_for[("get_bucket_tagging", PLAIN)] = "NoSuchTagSet"
    aws.fail_for[("get_bucket_tagging", OTHERS)] = "NoSuchBucket"
    found = reasons(run_check(aws, account, S))
    assert found[PLAIN] == "none" and OTHERS not in found


def test_every_bucket_in_a_region_that_is_off_is_kept_so(aws, account, S):  # noqa: F811
    for name in ("far-one", "far-two"):
        aws.world.add(name, "ap-east-1", created=datetime(2024, 1, 5, tzinfo=timezone.utc))
        aws.fail_for[("get_bucket_tagging", name)] = "InvalidToken"
    r = run_check(aws, account, S)
    assert [x for x in r.unmanaged if x["region"] == "ap-east-1"] == [
        {"bucket": n, "region": "ap-east-1", "created": "2024-01-05", "reason": "region-off"} for n in ("far-one", "far-two")]
    assert r.skipped == UNMANAGED and {e["bucket"] for e in r.errors} == {"far-one", "far-two"}


def test_a_buckets_own_tags_never_come_into_the_report(aws, account, S):  # noqa: F811
    tag(aws, PLAIN, Team="web", Note="made-up-tag-value")
    text = json.dumps(run_check(aws, account, S).to_dict()["unmanaged"])
    assert "made-up-tag-value" not in text and "Team" not in text


# ------------------------------------------------------------ the search

ROWS = [U.row(f"files-{i:03}", "eu-west-1" if i % 2 else "us-east-1", "2023-05-01", U.NONE) for i in range(120)]


def test_five_rows_then_fifty_more_until_the_end():
    doc, names, sizes = searched(last(*ROWS)), [], []
    while True:
        names += [r["bucket"] for r in doc["rows"]]
        sizes.append(len(doc["rows"]))
        assert doc["found"] == doc["unmanaged"] == 120 and doc["more"] == 120 - len(names)
        if not doc["next"]:
            break
        doc = searched(last(*ROWS), after=doc["next"])
    assert sizes == [5, 50, 50, 15] and names == [r["bucket"] for r in ROWS]


def test_a_search_finds_part_of_a_name_or_a_region_in_any_case():
    assert [r["bucket"] for r in searched(last(*ROWS), " FILES-11 ")["rows"]] == [f"files-{i}" for i in range(110, 115)]
    assert searched(last(*ROWS), "eu-west")["found"] == 60
    none = searched(last(*ROWS), "nothing-like-it")
    assert (none["state"], none["found"], none["unmanaged"], none["rows"], none["next"]) == ("ok", 0, 120, [], None)


def test_a_report_without_the_list_and_no_report_say_so():
    old = {"at": AT, "result": {"buckets": [], "errors": [], "unmanaged_skipped": 7}}
    assert (searched(old)["state"], searched(old)["read_at"]) == ("old", AT)
    assert searched(None)["state"] == searched({"at": AT, "result": None})["state"] == "never"
    assert searched(last())["state"] == "ok"


def test_a_managed_bucket_is_never_offered_and_an_unread_one_is_counted():
    doc = searched(last(U.row("mine", "us-east-1", None, U.REFUSED), U.row("free", "us-east-1", None, U.NONE), buckets=["mine"],
                        errors=[{"bucket": "slow", "error": "no answer"}, {"bucket": "free", "error": "InvalidToken"}]))
    assert [r["bucket"] for r in doc["rows"]] == ["free"]
    assert (doc["managed"], doc["unmanaged"], doc["not_read"]) == (1, 1, 1)


def test_damaged_rows_are_left_out():
    doc = searched(last("text", {"bucket": 5, "reason": "none"}, {"bucket": "a", "reason": "made up"},
                        {"bucket": "b", "reason": "none", "created": 7, "region": None}))
    assert doc["rows"] == [{"bucket": "b", "region": "", "created": None, "reason": "none"}]


# ------------------------------------------------------------ kept, and asked through the service

def test_the_service_answers_from_the_kept_check_and_not_to_a_viewer(svc):  # noqa: F811
    assert [ask(svc, who, "GET", U.PATH)[0] for who in (VIEWER, EDITOR, ADMIN)] == [403, 403, 200]
    assert ask(svc, VIEWER, "GET", U.PATH)[1]["message"] == UNKNOWN_ROLE
    doc = ask(svc, ADMIN, "GET", f"{U.PATH}?q=cf-templates")[1]
    assert against(doc, "service/unmanaged.json") == []
    assert [(r["bucket"], r["reason"], r["managed_by"]) for r in doc["rows"]] == [(OTHERS, "other-tool", "terraform")]
    assert ask(svc, ADMIN, "POST", U.PATH)[0] == 405


def test_a_bucket_that_is_managed_from_now_on_leaves_the_kept_list(tmp_path):
    state = State(tmp_path)
    state.save_check(last(*ROWS[:3])["result"])
    state.refresh("files-001", {"bucket": "files-001", "status": "ok"})
    assert [r["bucket"] for r in state.last_check()["result"]["unmanaged"]] == ["files-000", "files-002"]
    state.refresh("files-001", None)        # and deleted: it does not come back
    assert searched(state.last_check())["found"] == 2


def test_a_damaged_list_reads_as_an_old_report(tmp_path):
    state = State(tmp_path)
    state.save_check({**last()["result"], "unmanaged": "lots"})
    assert searched(state.last_check())["state"] == "old"


def test_five_thousand_names_answer_at_once(tmp_path):
    state = State(tmp_path)
    state.save_check(last(*(U.row(f"made-up-{i:05}", "us-east-1", "2023-05-01", U.NONE) for i in range(5000)))["result"])
    began = time.perf_counter()
    doc = searched(state.last_check(), "up-0499")
    assert time.perf_counter() - began < 1 and doc["found"] == 10 and len(doc["rows"]) == 5
