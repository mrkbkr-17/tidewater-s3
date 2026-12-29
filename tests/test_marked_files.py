"""A threat found by a malware scan: its item under Needs you, and the one plan that blocks marked files in every scanned bucket.
Made-up buckets and answers; nothing asks AWS. tests/conftest.py holds every answer here against its schema."""

from __future__ import annotations

import copy
import json

import pytest
from test_who_may_change import ADMIN, EDITOR, VIEWER, ask, svc  # noqa: F401
from tidewater_toolkit.plan import checksum

from tidewater_s3 import malware as SCAN
from tidewater_s3 import marked_files as MARKED
from tidewater_s3 import need_kinds as KINDS
from tidewater_s3.apply import apply_plan
from tidewater_s3.check import check as run_check
from tidewater_s3.sample import SampleError
from tidewater_s3.settings import from_dict, read_console_file
from tidewater_s3.web import UNKNOWN_ROLE


def world(svc):  # noqa: F811
    return svc.tool.aws.world


def bucket_of(detail):
    return detail["ProtectedResource"]["S3Bucket"]["BucketName"]


def scanned_now(svc):  # noqa: F811
    return sorted(bucket_of(d) for _, d in world(svc).scans.values())


def check(svc):  # noqa: F811
    """The nightly check, kept."""
    tool = svc.tool
    found = run_check(tool.aws.s3, tool._account(), tool.s, scan_for=tool.aws.client, kms_for=lambda r: tool.aws.client("kms", r))
    tool.state.save_check(found.to_dict())


def scan(svc, *more):  # noqa: F811
    """Scanning turned on for these buckets too, then a check."""
    tool = svc.tool
    for name in more:
        p = SCAN.plan_scan(tool.aws, tool._account(), tool.s, name, "on")
        done = apply_plan(p, tool.aws.s3(p.region), tool._account(), confirm=name, settings=tool.s, target_for=tool.aws.client)
        assert done.status == "done", done.message
    check(svc)


def others(svc, n):  # noqa: F811
    """n sound buckets without scanning."""
    on = scanned_now(svc)
    return [b["bucket"] for b in svc.tool.state.last_check()["result"]["buckets"]
            if b["status"] == "ok" and b["bucket"] not in on and b.get("kind") != "express"][:n]


def threats(svc, who=ADMIN):  # noqa: F811
    status, doc = ask(svc, who, "GET", "/v1/needs")
    assert status == 200
    return [i for i in doc["items"] if i["id"].startswith(MARKED.ITEM)]


def answer(svc, item, choice, who=ADMIN):  # noqa: F811
    return ask(svc, who, "POST", f"/v1/needs/{item['id']}/answer", {"choice": choice})


def block_plan(svc):  # noqa: F811
    status, doc = answer(svc, threats(svc)[0], "block")
    assert status == 200, doc
    return doc


def apply(svc, plan, who=ADMIN):  # noqa: F811
    return ask(svc, who, "POST", "/v1/apply", {"plan": plan})


def policies(svc):  # noqa: F811
    return {name: b["config"].get("policy") for name, b in world(svc).buckets.items()}


def statements(svc, name):  # noqa: F811
    return json.loads(policies(svc)[name])["Statement"]


def test_the_item_has_the_agreed_words(svc):  # noqa: F811
    check(svc)
    [item], [name] = threats(svc), scanned_now(svc)
    every = len(svc.tool.state.last_check()["result"]["buckets"])
    assert (item["title"], item["why"], item["button"], item["tone"], item["kind"]) == (
        f"A malware scan found a threat in the bucket {name}", "1 of 84 new files in the last 24 hours.", "See what to do", "broken", KINDS.THREAT)
    assert item["choices"][0] == {"key": "block", "label": "Block in all scanned buckets", "suggested": True, "what": (
        "People can still open the file, because blocking marked files is off. Block marked files in all your buckets that have malware "
        f"scanning on. That is 1 of {every} buckets today. While a file is marked, no one can open or download it, not even you. "
        "Anyone who can change its tags can remove the mark. This costs less than a cent, for the few requests that set it.")}
    assert item["undo"] == "You can turn it off again, and the files can then be opened as before."
    lines = item["details"].splitlines()
    assert lines[0] == "The scan marked one new file as a threat. AWS keeps the result as a tag on the file."
    assert lines[-1] == "To find the file, open GuardDuty in the AWS console. Tidewater reads only the numbers."


def test_numbers_that_were_not_read_or_hold_no_threat_make_no_item(svc):  # noqa: F811
    check(svc)
    last = copy.deepcopy(svc.tool.state.last_check())
    [one] = MARKED.scanned(last)
    for numbers in ({}, {"scans": 84}, {"scans": 84, "threats": 0}, {"scans": 1, "threats": True}, {"threats": "1"}):
        one["scan"] = numbers
        assert MARKED.found(last) == {}, numbers
    for numbers, why in (({"scans": 84, "threats": 3}, "3 of 84 new files in the last 24 hours."),
                         ({"scans": 1, "threats": 1}, "1 of 1 new file in the last 24 hours."),
                         ({"threats": 1}, "1 new file in the last 24 hours.")):
        one["scan"] = numbers
        assert MARKED.need(*MARKED.found(last).values(), last, svc.tool.s)["why"] == why


def test_one_item_a_bucket_not_now_hides_it_and_no_scanning_shows_none(svc):  # noqa: F811
    check(svc)
    scan(svc, *others(svc, 1))
    first, second = threats(svc)
    assert answer(svc, first, "later")[1]["status"] == "snoozed"
    assert ask(svc, ADMIN, "POST", f"/v1/needs/{first['id']}/answer", {"snooze_until": "2099-01-01T00:00:00Z"})[0] == 200
    assert [i["id"] for i in threats(svc)] == [second["id"]]
    world(svc).scans.clear()
    for b in world(svc).buckets.values():
        if "tagging" in b["config"]:
            b["config"]["tagging"]["TagSet"] = [t for t in b["config"]["tagging"]["TagSet"] if t["Key"] != SCAN.TAG]
    check(svc)
    assert threats(svc) == []
    status, plan = ask(svc, ADMIN, "POST", "/v1/plan", {"action": "scan", "fields": {"choice": MARKED.BLOCK}})
    assert status == 200 and plan["steps"] == ["Turn on blocking marked files"] and plan["plan"]["calls"] == []


@pytest.mark.parametrize("more", [0, 2])
def test_one_plan_blocks_every_scanned_bucket_and_one_opens_them_again(svc, more):  # noqa: F811
    check(svc)
    scan(svc, *others(svc, more))
    names, before = scanned_now(svc), policies(svc)
    assert len(names) == 1 + more
    plan = block_plan(svc)
    assert plan["status"] == "plan" and plan["confirm_name"] is None
    assert plan["steps"] == ["Turn on blocking marked files", *(f"Block marked files in the bucket {n}" for n in names)]
    assert {c["operation"] for c in plan["plan"]["calls"]} == {"PutBucketPolicy", "PutBucketTagging"}
    assert policies(svc) == before and svc.tool.s.scan_deny_threats is False        # nothing before the confirm
    status, made = apply(svc, plan["plan"])
    assert status == 200 and made["status"] == "done" and made["result"]["message"] == MARKED.ALL_BLOCKED, made
    assert svc.tool.s.scan_deny_threats is True and read_console_file(svc.tool.s.state_dir)[MARKED.SETTING] is True
    for name, was in before.items():
        if name in names:       # the other rules, word for word
            assert statements(svc, name) == [*json.loads(was)["Statement"], SCAN.deny_statement(name)]
        else:
            assert policies(svc)[name] == was
    assert threats(svc) == []        # dealt with, until the next check
    assert apply(svc, plan["plan"])[0] == 422       # made once
    check(svc)
    assert all(b["status"] == "ok" for b in MARKED.scanned(svc.tool.state.last_check()))
    item = threats(svc)[0]
    assert [c["key"] for c in item["choices"]] == ["wait", "later", "open"] and MARKED.ALL_BLOCKED in item["details"]
    back = answer(svc, item, "open")[1]
    assert back["warn"] is True and back["steps"] == ["Turn off blocking marked files",
                                                      *(f"Let marked files be opened again in the bucket {n}" for n in names)]
    assert apply(svc, back["plan"])[1]["result"]["message"] == MARKED.OPENED
    assert svc.tool.s.scan_deny_threats is False
    assert {n: p and json.loads(p) for n, p in policies(svc).items()} == {n: p and json.loads(p) for n, p in before.items()}


def failing(svc, monkeypatch, bad):  # noqa: F811
    real = svc.tool.aws.s3

    class Client:
        def __init__(self, client):
            self._client = client

        def __getattr__(self, name):
            return getattr(self._client, name)

        def put_bucket_policy(self, **kw):
            if kw["Bucket"] in bad:
                raise SampleError("AccessDenied")
            return self._client.put_bucket_policy(**kw)
    monkeypatch.setattr(svc.tool.aws, "s3", lambda region: Client(real(region)))


def test_one_that_fails_is_named_and_the_next_plan_holds_only_the_rest(svc, monkeypatch):  # noqa: F811
    check(svc)
    scan(svc, *others(svc, 2))
    a, b, c = scanned_now(svc)
    plan = block_plan(svc)["plan"]
    with monkeypatch.context() as m:
        failing(svc, m, {b})
        made = apply(svc, plan)[1]
    said = made["result"]["message"].replace("[redacted]", svc.tool._account())      # an account number in a bucket's name
    assert made["status"] == "failed" and said.startswith(f"Done: {a}, {c}. Not done: {b}. "), said
    assert said.endswith("Make a new plan for the rest.") and svc.tool.s.scan_deny_threats is True
    again = block_plan(svc)
    assert again["steps"] == [f"Block marked files in the bucket {b}"]
    assert apply(svc, again["plan"])[1]["status"] == "done"
    assert all(SCAN.deny_statement(n) in statements(svc, n) for n in (a, b, c))


def test_when_nothing_could_be_changed_the_setting_is_put_back(svc, monkeypatch):  # noqa: F811
    check(svc)
    before, plan = policies(svc), block_plan(svc)["plan"]
    failing(svc, monkeypatch, set(scanned_now(svc)))
    made = apply(svc, plan)[1]
    said = made["result"]["message"].replace("[redacted]", svc.tool._account())
    names = scanned_now(svc)
    assert made["status"] == "refused" and said.startswith(f"Not done: {', '.join(names)}. "), made
    assert said.endswith(" Make a new plan.") and (len(names) == 1 or all(f" {n}: " in said for n in names)), said
    assert svc.tool.s.scan_deny_threats is False and policies(svc) == before
    assert read_console_file(svc.tool.s.state_dir)[MARKED.SETTING] is False


def test_a_bucket_whose_scanning_is_not_as_recorded_is_left_out_and_named(svc):  # noqa: F811
    check(svc)
    scan(svc, *others(svc, 1))
    a, b = scanned_now(svc)
    next(d for _, d in world(svc).scans.values() if bucket_of(d) == b)["Role"] = "other-role"
    plan = block_plan(svc)
    assert plan["steps"][1:] == [f"Block marked files in the bucket {a}"] and any(n.startswith(f"Left out: {b}. ") for n in plan["notes"])
    assert not any(c["service"] == "guardduty" for c in plan["plan"]["calls"])
    assert apply(svc, plan["plan"])[1]["result"]["message"] == f"Blocked in: {a}. Left out: {b}."


def test_only_an_admin_may_start_or_make_it(svc):  # noqa: F811
    check(svc)
    [item] = threats(svc)
    plan, before = block_plan(svc)["plan"], policies(svc)
    for who in (VIEWER, EDITOR):
        for path, body in ((f"/v1/needs/{item['id']}/answer", {"choice": "block"}), ("/v1/apply", {"plan": plan}),
                           ("/v1/plan", {"action": "scan", "fields": {"choice": MARKED.BLOCK}}),
                           ("/v1/plan", {"action": "scan", "fields": {"choice": MARKED.OPEN}})):
            status, doc = ask(svc, who, "POST", path, body)
            assert status == 403 and doc["message"] == UNKNOWN_ROLE, (path, doc)
    assert policies(svc) == before and svc.tool.s.scan_deny_threats is False


def test_a_changed_plan_and_one_never_shown_are_refused(svc):  # noqa: F811
    check(svc)
    plan = block_plan(svc)["plan"]
    for change in (lambda d: d["expected"].update(scan_deny_threats=False), lambda d: d["calls"].pop(),
                   lambda d: d["expected"]["plans"][0]["request"].update(choice="off"), lambda d: d.update(account_id="123456789012")):
        for sealed in (False, True):
            doc = copy.deepcopy(plan)
            change(doc)
            if sealed:
                doc["checksum"] = checksum({k: v for k, v in doc.items() if k != "checksum"})
            assert apply(svc, doc)[0] == 422
    one = plan["expected"]["plans"][0]       # a bucket's own plan was not shown by itself
    assert ask(svc, ADMIN, "POST", "/v1/apply", {"plan": one, "confirm": one["bucket"]})[0] == 422
    assert svc.tool.s.scan_deny_threats is False


def test_a_setting_fixed_on_the_machine_is_not_planned(svc, monkeypatch):  # noqa: F811
    check(svc)
    monkeypatch.setenv("TW_S3_SCAN_DENY_THREATS", "false")
    status, doc = answer(svc, threats(svc)[0], "block")
    assert status == 422 and "TW_S3_SCAN_DENY_THREATS" in json.dumps(doc)


def test_the_page_of_a_blocked_bucket_offers_the_way_back(svc):  # noqa: F811
    check(svc)
    [name] = scanned_now(svc)

    def button(who):
        status, page = ask(svc, who, "GET", f"/v1/pages/buckets/{name}")
        assert status == 200
        return [a for a in page.get("actions", []) if a["key"] == "open-marked"]
    assert button(ADMIN) == []
    apply(svc, block_plan(svc)["plan"])
    [stop] = button(ADMIN)
    assert stop["label"] == "Stop blocking marked files"
    assert ask(svc, ADMIN, "POST", "/v1/plan", stop["plan"])[1]["status"] == "planned"


def test_the_requests_of_a_bucket_are_no_more_than_the_price_counts(svc, monkeypatch):  # noqa: F811
    check(svc)
    made, real = [], svc.tool.aws.s3

    class Count:
        def __init__(self, client):
            self._client = client

        def __getattr__(self, name):
            made.append(name)
            return getattr(self._client, name)
    monkeypatch.setattr(svc.tool.aws, "s3", lambda region: Count(real(region)))
    apply(svc, block_plan(svc)["plan"])
    calls = [m for m in made if m.startswith(("get_", "put_", "list_", "head_"))]
    writes = [m for m in calls if m.startswith("put_")]
    assert len(writes) == MARKED.WRITES and len(calls) - len(writes) <= MARKED.READS, (len(calls), calls)
    assert MARKED.cost_line(1).startswith("This costs less than a cent,") and MARKED.cost_line(2000).startswith("This costs about $0.0")


# ------------------------------------------------------------ what may not go wrong

def set_policy(svc, name, change):  # noqa: F811
    doc = json.loads(policies(svc)[name])
    change(doc["Statement"])
    world(svc).buckets[name]["config"]["policy"] = json.dumps(doc)
    return doc


def open_plan(svc):  # noqa: F811
    status, doc = ask(svc, ADMIN, "POST", "/v1/plan", {"action": "scan", "fields": {"choice": MARKED.OPEN}})
    assert status == 200, doc
    return doc


def test_a_rule_taken_out_by_hand_is_not_called_blocked(svc):  # noqa: F811
    check(svc)
    [name] = scanned_now(svc)
    apply(svc, block_plan(svc)["plan"])
    set_policy(svc, name, lambda rules: rules.remove(SCAN.deny_statement(name)))
    check(svc)
    [item] = threats(svc)
    assert item["choices"][0]["key"] == "block" and MARKED.ALL_BLOCKED not in item["details"]
    again = block_plan(svc)
    assert again["steps"] == [f"Block marked files in the bucket {name}"]
    assert apply(svc, again["plan"])[1]["status"] == "done" and SCAN.deny_statement(name) in statements(svc, name)


def test_opening_again_that_failed_half_way_can_be_planned_again_from_the_page(svc, monkeypatch):  # noqa: F811
    check(svc)
    scan(svc, *others(svc, 1))
    a, b = scanned_now(svc)
    apply(svc, block_plan(svc)["plan"])
    with monkeypatch.context() as m:
        failing(svc, m, {b})
        assert apply(svc, open_plan(svc)["plan"])[1]["status"] == "failed"
    assert svc.tool.s.scan_deny_threats is False and SCAN.deny_statement(b) in statements(svc, b)

    def button(name):
        return [x for x in ask(svc, ADMIN, "GET", f"/v1/pages/buckets/{name}")[1]["actions"] if x["key"] == "open-marked"]
    assert button(a) == []
    [stop] = button(b)
    plan = ask(svc, ADMIN, "POST", "/v1/plan", stop["plan"])[1]
    assert plan["steps"] == [f"Let marked files be opened again in the bucket {b}"]
    assert apply(svc, plan["plan"])[1]["status"] == "done" and SCAN.deny_statement(b) not in statements(svc, b)


def test_the_plan_to_open_says_before_the_confirm_that_it_opens_one_blocked_by_itself(svc):  # noqa: F811
    check(svc)
    apply(svc, block_plan(svc)["plan"])
    assert MARKED.ALSO_ALONE in open_plan(svc)["notes"]


def test_one_bucket_that_refuses_to_be_read_does_not_keep_the_others_open(svc, monkeypatch):  # noqa: F811
    check(svc)
    scan(svc, *others(svc, 1))
    a, b = scanned_now(svc)
    real = svc.tool.aws.s3

    class Closed:
        def __init__(self, client):
            self._client = client

        def __getattr__(self, name):
            return getattr(self._client, name)

        def get_bucket_policy(self, **kw):
            if kw["Bucket"] == b:
                raise SampleError("AccessDenied")
            return self._client.get_bucket_policy(**kw)
    monkeypatch.setattr(svc.tool.aws, "s3", lambda region: Closed(real(region)))
    plan = block_plan(svc)
    assert plan["steps"][1:] == [f"Block marked files in the bucket {a}"] and any(n.startswith(f"Left out: {b}. ") for n in plan["notes"])


def test_no_way_to_aws_at_the_confirm_puts_the_setting_back(svc, monkeypatch):  # noqa: F811
    check(svc)
    before, plan = policies(svc), block_plan(svc)["plan"]

    def shut(region):
        raise RuntimeError("no client")
    monkeypatch.setattr(svc.tool.aws, "s3", shut)
    status, made = apply(svc, plan)
    assert status == 200 and made["status"] == "refused" and "Nothing was changed" in made["result"]["message"], made
    assert svc.tool.s.scan_deny_threats is False and policies(svc) == before


def test_somebody_elses_rules_stay_as_they_are(svc):  # noqa: F811
    check(svc)
    scan(svc, *others(svc, 1))
    a, b = scanned_now(svc)
    theirs = {"Sid": "Mine", "Effect": "Deny", "Principal": "*", "Action": "s3:PutObject", "Resource": f"arn:aws:s3:::{b}/x"}
    same_name = {**SCAN.deny_statement(a), "Principal": {"AWS": "arn:aws:iam::123456789012:role/x"}}
    was_a = set_policy(svc, a, lambda rules: rules.insert(0, same_name))
    plan = block_plan(svc)
    assert plan["steps"][1:] == [f"Block marked files in the bucket {b}"] and any(n.startswith(f"Left out: {a}. ") for n in plan["notes"])
    was_b = set_policy(svc, b, lambda rules: (rules.reverse(), rules.append(theirs)))       # changed between the plan and its confirm
    assert apply(svc, plan["plan"])[1]["status"] == "refused"
    assert statements(svc, b) == was_b["Statement"] and svc.tool.s.scan_deny_threats is False
    assert apply(svc, block_plan(svc)["plan"])[1]["status"] == "done"
    assert statements(svc, a) == was_a["Statement"] and statements(svc, b) == [*was_b["Statement"], SCAN.deny_statement(b)]


def test_a_policy_with_no_room_is_left_out_as_it_is(svc):  # noqa: F811
    check(svc)
    [name] = scanned_now(svc)
    was = set_policy(svc, name, lambda rules: rules.append({
        "Sid": "Mine", "Effect": "Deny", "Principal": "*", "Action": "s3:PutObject",
        "Resource": [f"arn:aws:s3:::{name}/{'x' * 200}{i}" for i in range(78)]}))
    plan = block_plan(svc)
    assert plan["plan"]["calls"] == [] and any(n.startswith(f"Left out: {name}. ") for n in plan["notes"])
    apply(svc, plan["plan"])
    assert statements(svc, name) == was["Statement"]


def test_an_odd_name_or_folder_from_guardduty_reaches_no_call(svc):  # noqa: F811
    check(svc)
    [name] = scanned_now(svc)
    key, (region, detail) = next(iter(world(svc).scans.items()))
    for odd in ("<b>x</b>", "a$(date)", "\x1b[31mx", "../x"):
        other = copy.deepcopy(detail)
        other["ProtectedResource"]["S3Bucket"]["BucketName"] = odd
        world(svc).scans["other"] = (region, other)
        plan = block_plan(svc)
        assert plan["steps"][1:] == [f"Block marked files in the bucket {name}"] and odd not in json.dumps(plan, ensure_ascii=False)
    del world(svc).scans["other"]
    detail["ProtectedResource"]["S3Bucket"]["ObjectPrefixes"] = ["<b>x</b>"]
    plan = block_plan(svc)
    assert plan["plan"]["calls"] == [] and "<b>" not in json.dumps(plan)


# ------------------------------------------------------------ the scanning of a bucket where marked files are blocked

CHANGES = ({"choice": "off"}, {"choice": "on"}, {"choice": "on", "folder": "incoming"})


def scan_plan(svc, who, name, fields):  # noqa: F811
    return ask(svc, who, "POST", "/v1/plan", {"action": "scan", "bucket": name, "fields": fields})


def make(svc, who, name, plan):  # noqa: F811
    return ask(svc, who, "POST", "/v1/apply", {"plan": plan, "confirm": name})


def offers_scan(svc, who, name):  # noqa: F811
    status, page = ask(svc, who, "GET", f"/v1/pages/buckets/{name}")
    assert status == 200
    return "scan" in [a["key"] for a in page.get("actions", [])]


@pytest.mark.parametrize("setting_on", [True, False])
@pytest.mark.parametrize("fields", CHANGES)
def test_an_admin_changes_the_scanning_of_a_blocked_bucket(svc, fields, setting_on):  # noqa: F811
    check(svc)
    [name] = scanned_now(svc)
    apply(svc, block_plan(svc)["plan"])
    if not setting_on:      # the setting off and this bucket still blocked: scanning set again would open it
        svc.tool.s = from_dict({MARKED.SETTING: False}, svc.tool.s)
    assert offers_scan(svc, ADMIN, name)
    status, planned = scan_plan(svc, ADMIN, name, fields)
    assert status == 200, planned
    if planned["status"] == "planned":
        assert make(svc, ADMIN, name, planned["plan"])[1]["status"] == "done"
        assert (SCAN.deny_statement(name) in statements(svc, name)) is (setting_on and fields["choice"] == "on")


@pytest.mark.parametrize("fields", (CHANGES[0], CHANGES[2]))
def test_a_plan_made_before_the_block_is_not_made_after_it(svc, fields):  # noqa: F811
    check(svc)
    [name] = scanned_now(svc)
    status, early = scan_plan(svc, ADMIN, name, fields)
    assert status == 200 and early["status"] == "planned"
    apply(svc, block_plan(svc)["plan"])
    before, scans = policies(svc), copy.deepcopy(world(svc).scans)
    status, made = make(svc, ADMIN, name, early["plan"])
    assert status == 200 and made["status"] == "refused" and made["result"]["calls"] == [], made
    assert policies(svc) == before and world(svc).scans == scans


def test_an_admin_changes_the_scanning_of_a_bucket_that_is_not_blocked(svc):  # noqa: F811
    check(svc)
    [name] = scanned_now(svc)
    assert offers_scan(svc, ADMIN, name)
    for fields in (CHANGES[2], CHANGES[0], CHANGES[1]):
        status, planned = scan_plan(svc, ADMIN, name, fields)
        assert status == 200 and planned["status"] == "planned", planned
        assert make(svc, ADMIN, name, planned["plan"])[1]["status"] == "done"


def test_a_blocked_bucket_of_another_account_works_the_same(svc, monkeypatch):  # noqa: F811
    check(svc)
    [name] = scanned_now(svc)
    apply(svc, block_plan(svc)["plan"])
    monkeypatch.setattr(svc.tool, "_member", lambda label, number=None: svc.tool)       # that account's own tool, here the same one

    def keys(who):
        status, page = ask(svc, who, "GET", f"/v1/pages/buckets/{name}?account=team-001")
        assert status == 200, page
        return [a["key"] for a in page["actions"]]
    assert "scan" in keys(ADMIN)
    body = {"action": "scan", "bucket": name, "account": "team-001", "fields": {"choice": "off"}}
    assert ask(svc, ADMIN, "POST", "/v1/plan", body)[1]["status"] == "planned"
