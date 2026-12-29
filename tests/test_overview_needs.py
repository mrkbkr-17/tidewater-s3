"""The S3 Overview in the needs-you look (overview_needs.py): the rows in the mockup's order, the six cards, the pop-ups,
each hidden cost row's own plan, and unknown numbers said in words. Made-up buckets only; nothing reaches AWS."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from test_empty_buckets import report, tool_with, zero
from test_overview_d import NOW, days_back, entry, hist, inputs, panel
from tidewater_s3 import exposure as EXPOSURE
from tidewater_s3 import months as MONTHS
from tidewater_s3 import overview as OV
from tidewater_s3 import overview_d as D
from tidewater_s3 import overview_needs as N
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings
from tidewater_s3.web import BucketsTool, S3Service

TWO = hist({"a-1": (100.0, 1.0, 0.023), "b-2": (50.0, 0.5, 0.023)})


def build(i: OV.Inputs, **buttons) -> dict:
    base = OV.build(i)
    return N.build(i, base["board"], lambda m, s: MONTHS.card(i.history, m, s), base["counts"], **buttons)


def card(i: OV.Inputs, key: str, **buttons) -> dict:
    return panel(build(i, **buttons)["board"], key)


def serve(tmp_path, **settings):
    sm = Sample(Settings(**settings), now=lambda: NOW, folder=tmp_path)
    service = S3Service(BucketsTool(sm.settings, sm.aws, sm.state, clock=lambda: NOW.timestamp()), open=True,
                        tool_id=sm.settings.plugin_id)

    def call(method: str, path: str, body: dict | None = None):
        status, doc = service.handle(method, path, {}, b"" if body is None else json.dumps(body).encode())
        assert status == 200, doc
        return doc
    return call


# ------------------------------------------------------------ the sample's page

def test_the_page_follows_the_mockup_top_to_bottom(tmp_path):
    ov = serve(tmp_path)("GET", "/v1/pages/overview")
    assert [[p["kind"] + ":" + p["key"] for p in r["panels"]] for r in ov["board"]] == [
        ["stat:total", "stat:cost", "stat:saving", "tile:access"],
        ["note:size-and-cost"], ["hero:size", "ranked:top"], ["split:classes", "figures:hidden"], ["bars:history"],
        ["kpis:health-use"], ["trend:requests"], ["figures:also"],
        ["note:checks-and-activity"], ["stat:changes", "tile:drifted"], ["kpis:health-storage"], ["timeline:day"]]
    hero = panel(ov["board"], "size")
    assert [(r["key"], r["label"]) for r in hero["ranges"]] == [("7d", "7 days"), ("30d", "30 days"), ("90d", "90 days")]
    assert "status" not in hero and ov["needs_first"] == {}, "something is wrong: never all clear"
    total, shared = panel(ov["board"], "total"), panel(ov["board"], "access")
    assert (total["value"], total["unit"]) == ("1.47", "TB") and total["line"].startswith("6.2 million files, up 16")
    assert (shared["value"], shared["unit"]) == ("1", "role") and shared["line"].startswith("It may read one folder of `crm-prod-")
    assert ov["head"]["check"]["text"] == "1 bucket no longer matches your rules"
    assert ov["line"].startswith("10 buckets in this AWS account. Checked ")
    assert panel(ov["board"], "health-use")["title"] == "Requests" and "Downloaded" not in json.dumps(ov)
    assert ov["activity"], "recent activity is drawn below the board"


def test_every_plan_on_the_page_can_be_made(tmp_path):
    call = serve(tmp_path)
    plans = []

    def walk(x):
        if isinstance(x, dict):
            if isinstance(x.get("plan"), dict):
                plans.append(x["plan"])
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(call("GET", "/v1/pages/overview")["board"])
    assert len(plans) >= 2
    for body in plans:
        assert call("POST", "/v1/plan", body)["status"] == "planned", body


# ------------------------------------------------------------ the hero

def test_no_word_the_owner_took_off_the_page_is_left(tmp_path):
    ov = serve(tmp_path)("GET", "/v1/pages/overview")
    kept = [r for r in ov["board"] if r["panels"][0]["key"] != "day"]       # the last 24 hours quote what was written then
    text = json.dumps([kept, ov["checks"], ov["head"], ov["line"]]).replace('"objects"', "")      # the key of History's switch
    for old in ("not as set up", "Not as set up", "old version", "Objects", "objects", "Est. cost", "Time to first answer", "Abandoned", "Old versions", "TLS",
                "Lifecycle", "Savings tips"):
        assert old not in text, old


def test_the_total_stands_once():
    """The console draws the size chart without its big number; an older one ignores that name and draws the value."""
    ov = build(inputs(TWO, ["a-1", "b-2"]))
    size, total = panel(ov["board"], "size"), panel(ov["board"], "total")
    assert size["number"] is False and "number" not in total and (size["value"], size["unit"]) == (total["value"], total["unit"])


def test_total_size_says_the_files_and_the_growth():
    got = card(inputs(TWO, ["a-1", "b-2"]), "total")
    assert (got["value"], got["unit"]) == OV.size(OV.counts({"buckets": [entry("a-1"), entry("b-2")]}, TWO).total_gb)
    assert " files, up " in got["line"] and got["line"].endswith(" in 30 days")
    young = card(inputs(hist({"a-1": (1.0, 0.0, 0.023)}, n=3), ["a-1"]), "total")
    assert young["line"].endswith("+0% in the 3 days measured")


def test_a_thousand_buckets_stay_small():
    names = [f"bkt-{k:04d}" for k in range(1000)]
    h = hist({n: (1.0, 0.0, 0.023) for n in names}, n=2)
    assert len(json.dumps(build(inputs(h, names, drifted=tuple(names[:500])))["board"])) < 200_000


@pytest.mark.parametrize("n", [0, 1, 200])
def test_an_empty_account_one_bucket_and_two_hundred_draw(tmp_path, n):
    names = [f"demo-{k:03d}" for k in range(n)]
    doc = tool_with(tmp_path, names, lens=report(*(zero(x) for x in names)))._overview()
    keys = [p["key"] for r in doc["board"] for p in r["panels"]]
    assert "needs_first" in doc and len(json.dumps(doc)) < 300_000
    assert keys == ["size"] if n == 0 else keys[:4] == ["total", "cost", "saving", "access"]
    assert "clear" not in doc["needs_first"] if n == 0 else doc["line"].startswith(f"{n} bucket{'s' if n > 1 else ''} in this AWS account.")


# ------------------------------------------------------------ nothing needs you: only when it is true

def test_all_clear_is_said_only_when_every_check_passed():
    ok = [{"label": "A", "tone": "ok"}, {"label": "B", "tone": "ok"}]
    i = inputs(TWO, ["a-1", "b-2"])
    c = OV.counts(i.result, i.history)
    said = N.clear(i, c, ok, True)
    assert said.startswith("All 2 health checks passed at ") and len(said) <= 200
    assert N.clear(i, c, ok, False) is None and N.clear(i, c, [], True) is None
    for tone in ("attention", "broken", "idle"):
        assert N.clear(i, c, [*ok, {"label": "C", "tone": tone}], True) is None, tone
    off = inputs(TWO, ["a-1", "b-2"], drifted=("a-1",))
    assert N.clear(off, OV.counts(off.result, off.history), ok, True) is None
    old = inputs(TWO, ["a-1", "b-2"], check_at=NOW - timedelta(hours=OV.STALE_HOURS + 1))
    assert N.clear(old, c, ok, True) is None


def test_the_page_says_all_clear_and_stops_when_the_check_could_not_read_a_bucket(tmp_path):
    tool = tool_with(tmp_path, ["demo-a"], lens=report(zero("demo-a")))
    doc = tool._overview()
    assert all(c["tone"] == "ok" for c in doc["checks"]), doc["checks"]
    assert doc["needs_first"]["clear"].startswith(f"All {len(doc['checks'])} health checks passed at ")
    last = tool.state.last_check()
    tool.state.save_check({**last["result"], "errors": [{"bucket": "demo-b", "error": "AccessDenied"}]})
    assert tool._overview()["needs_first"] == {}


# ------------------------------------------------------------ the numbers

def test_the_cost_card_is_the_forecast_against_the_budget():
    got = card(inputs(TWO, ["a-1", "b-2"]), "cost")
    f = D.month_cost(TWO, OV.counts({"buckets": [entry("a-1"), entry("b-2")]}, TWO))
    assert got["value"] == OV.money(f["forecast"]) and got["of"] == "$60"
    assert got["meter"] == {"value": f["forecast"], "of": 60.0} and "tone" not in got
    assert got["line"] == f"{OV.money(f['spent'])} so far · storage only, at list price"
    assert got["change"]["direction"] == "up" and got["change"]["label"].endswith("on last month")


def test_the_cost_card_is_amber_over_the_budget_and_has_no_meter_without_one():
    over = card(inputs(TWO, ["a-1", "b-2"], budget=2.0), "cost")
    assert over["tone"] == over["meter"]["tone"] == "attention" and "over the budget by month end" in over["line"]
    none = card(inputs(TWO, ["a-1", "b-2"], budget=0.0), "cost")
    assert "meter" not in none and "of" not in none and none["value"].startswith("$")


def test_changes_count_one_day_and_split_those_made_outside():
    def at(hours):
        return (NOW - timedelta(hours=hours)).isoformat()
    act = [{"at": at(30), "what": "Made a-1", "kind": "change"}, {"at": at(2), "what": "Changed a-1", "kind": "change"},
           {"at": at(1), "what": "Outside Tidewater", "kind": "change", "outside": True},
           {"at": at(1), "what": "Check: all", "kind": "check"}, {"at": "soon", "what": "No time", "kind": "change"}]
    got = card(inputs(TWO, ["a-1", "b-2"], activity=act), "changes")
    assert (got["value"], got["line"]) == ("2", "1 through Tidewater · 1 outside it")
    assert card(inputs(TWO, ["a-1", "b-2"]), "changes")["line"] == "None"


HERE, THERE = "111122223333", "444455556666"


def _shared_with(grants: list[str], others: int, by_grant: int, account: str = HERE, **facts) -> dict:
    i = inputs(TWO, ["a-1", "b-2"], account=account)
    base = {"public_off": [], "public_policy": False, "other_accounts": 0, "other_by_grant": 0, "tls_only": True,
            "encryption": "AES256", "kms_expected": False}
    a, b = i.result["buckets"]
    a.update(exposure={**base, "other_accounts": others, "other_by_grant": by_grant, **facts}, grants=grants)
    b.update(exposure=dict(base), grants=[])
    i.exposure = EXPOSURE.summary(i.result["buckets"])
    return card(i, "access", exposure_button=lambda x: {"label": "Review", "open": "/v1/pages/x"})


def test_shared_outside_counts_only_those_of_other_accounts():
    role = f"arn:aws:iam::{THERE}:role/reader"
    got = _shared_with([f"{role} read reports/", f"arn:aws:iam::{HERE}:role/own read /", "person:x read /"], 1, 1)
    assert (got["value"], got["unit"], got["line"]) == ("1", "role", "It may read one folder of `a-1`")
    assert got["pop"]["title"] == "Safety score", "the score left the tile, not the card behind it"
    got = _shared_with([f"{role} read-write /"], 1, 1)
    assert (got["value"], got["unit"], got["line"]) == ("1", "role", "`a-1`")
    got = _shared_with([f"{role} read /", f"arn:aws:iam::{THERE}:root read /"], 1, 1)
    assert (got["value"], got["unit"]) == ("2", "roles or accounts")


def test_shared_outside_counts_buckets_where_who_is_not_known():
    role = f"arn:aws:iam::{THERE}:role/reader read /"
    for got in (_shared_with([], 2, 0), _shared_with([role], 2, 1), _shared_with([role], 1, 1, public_policy=True),
                _shared_with([role, f"arn:aws:iam::{HERE}:role/own read /"], 1, 1, account="")):
        assert (got["value"], got["unit"], got["line"]) == ("1", "bucket", "`a-1`")


@pytest.mark.parametrize("hours, want", [(0, "today at 14:20 UTC"), (17, "yesterday at 21:20 UTC"), (24 * 5, "on Dec 10 at 14:20 UTC")])
def test_checked_says_the_day_and_the_time(hours, want):
    now = NOW.replace(year=2026, month=12, day=15, hour=14, minute=20)
    assert OV.checked(now - timedelta(hours=hours), now) == f"Checked {want}"


def test_shared_outside_says_nobody_and_not_known():
    none = _shared_with(["person:x read /"], 0, 0)
    assert (none["value"], none["line"]) == ("0", "Only this AWS account has access.") and "unit" not in none
    i = inputs(TWO, ["a-1", "b-2"])
    i.exposure = {**EXPOSURE.summary([]), "rows": [{"bucket": "a-1", "checks": []}], "unknown": ["b-2"]}
    assert N._shared(i, None)["line"] == "Only this AWS account has access. Tidewater couldn’t read 1 bucket."
    unknown = card(inputs(TWO, ["a-1", "b-2"]), "access")
    assert "pop" not in unknown and "value" not in unknown and unknown["line"] == "Worked out at the first nightly check"


def test_drifted_opens_each_repair_plan_and_the_forgotten_buckets():
    fo = {"value": 1, "unit": "bucket", "line": "No reads in 90+ days · $2 a month", "after_days": 90, "forgotten": ["b-2"],
          "rows": [{"bucket": "b-2", "days": 120, "gb": 5.0, "dollars": 2.0, "covered": 150, "state": "forgotten", "line": ""}]}
    i = inputs(TWO, ["a-1", "b-2"], drifted=("a-1",), forgotten=fo)
    i.result["buckets"][0]["differences"] = [{"setting": "encryption"}, {"setting": "policy"}]
    got = card(i, "drifted", forgotten_button=lambda n: {"label": "Plan it", "open": f"/v1/pages/buckets/{n}/storage"})
    assert got["value"] == "1" and got["tone"] == "attention" and got["line"].endswith("· 1 forgotten")
    repairs, lanes, cards = (r["panels"][0] for r in got["pop"]["rows"])
    assert repairs["rows"][0]["figure"] == "2 settings" and repairs["rows"][0]["button"]["action"]["plan"]["bucket"] == "a-1"
    assert lanes["kind"] == "lanes" and cards["items"][0]["button"]["label"] == "Plan it"


def test_many_drifted_buckets_are_cut_and_counted():
    names = [f"b-{k:02d}" for k in range(20)]
    got = card(inputs(hist({n: (1.0, 0.0, 0.023) for n in names}), names, drifted=tuple(names)), "drifted")
    panel_ = got["pop"]["rows"][0]["panels"][0]
    assert len(panel_["rows"]) == N.DRIFTED_SHOWN and panel_["line"].startswith("8 more on the Buckets tab.")


def test_nothing_drifted_and_access_logs_off_say_so():
    got = card(inputs(TWO, ["a-1", "b-2"]), "drifted")
    assert got["value"] == "0" and "tone" not in got and got["line"] == "None at the last check"
    assert "turned off" in got["pop"]["aside"]["title"] and got["pop"]["rows"][0]["panels"][0]["rows"] == []


# ------------------------------------------------------------ hidden cost, top buckets, requests

def test_each_hidden_cost_row_opens_its_own_plan():
    tips = [{"bucket": "b-2", "kind": "old-versions", "title": "Keep old versions a day less", "saving": 1.0}]
    i = inputs(TWO, ["a-1", "b-2"], drifted=("a-1",), tips=tips)
    i.result["buckets"][0]["differences"] = [{"setting": "lifecycle.old-versions"}]
    got = card(i, "hidden", tip_button=lambda t: {"label": "Plan it", "open": f"/v1/pages/{t['bucket']}"})
    by = {r["label"]: r for r in got["rows"]}
    assert by["Earlier versions"]["button"]["open"] == "/v1/pages/b-2"
    assert by["Buckets with a missing or changed clean-up rule"]["button"]["action"]["plan"]["bucket"] == "a-1"
    assert got["button"] == {"label": "See the clean-up plan", "open": "/v1/pages/cleanup"}
    plain = card(inputs(TWO, ["a-1", "b-2"]), "hidden")
    assert not any("button" in r for r in plain["rows"])


def test_the_old_versions_tip_without_its_row_leaves_the_page_whole():
    """No daily report on offer: the row the tip's button goes on is not there, and the page opens all the same."""
    tips = [{"bucket": "b-2", "kind": "old-versions", "title": "Keep old versions a day less", "saving": 1.0}]
    got = card(inputs(TWO, ["a-1", "b-2"], tips=tips, hidden={"gone": True}), "hidden",
               tip_button=lambda t: {"label": "Plan it", "open": f"/v1/pages/{t['bucket']}"})
    assert [r["label"] for r in got["rows"]] == ["Buckets with a missing or changed clean-up rule"]


def test_top_buckets_keep_their_colour_in_every_ranking():
    top = card(inputs(TWO, ["a-1", "b-2"]), "top")
    assert [s["key"] for s in top["switch"]] == ["size", "grow", "cost"]
    assert {(r["label"], r["ink"]) for s in top["switch"] for r in s["rows"]} == {("a-1", "c1"), ("b-2", "c2")}


def test_requests_show_errors_and_count_the_buckets_not_drawn():
    names = [f"b-{k}" for k in range(5)]
    h = hist({n: (1.0, 0.0, 0.023) for n in names})
    st = {"days": days_back(3), "per_bucket": {}, "requests": {
        "Requests": {n: [1000.0] * 3 for n in names}, "Refused requests": {n: [2.0] * 3 for n in names},
        "S3 errors": {"b-0": [5.0] * 3, "b-1": [0.1] * 3}}, "latency": {}}
    got = card(inputs(h, names, stats=st, metrics_on=names), "requests")
    lines = [x.get("line") for x in got["items"]]
    assert len(lines) == OV.REQUESTS_SHOWN + 1 and got["items"][-1]["title"] == "2 more"
    assert lines[0].endswith("0.2% refused · 0.5% S3 errors") and lines[1].endswith("under 0.1% S3 errors") and "error" not in lines[2]
    assert "turned off" not in got["paid"]["line"] and "button" not in got["paid"]      # on everywhere: nothing to offer


# ------------------------------------------------------------ nothing known, and empty buckets

def test_unknown_numbers_say_why_never_zero():
    b = build(inputs({"buckets": {}}, ["a-1"], stats_problem="CloudWatch refused"))["board"]
    for key in ("size", "total", "cost", "top", "classes"):
        assert panel(b, key)["missing"]["line"].startswith("CloudWatch refused"), key
    new = build(inputs({"buckets": {}}, ["a-1"]))["board"]
    assert panel(new, "cost")["line"] == "Estimated once S3 reports sizes" and "value" not in panel(new, "cost")
    assert panel(new, "size")["value"] is None and panel(new, "total")["line"] == "Measured once S3 reports sizes (daily)"


def test_empty_buckets_read_zero(tmp_path):
    doc = tool_with(tmp_path, ["demo-a"], lens=report(zero("demo-a")))._overview()
    size, cost = panel(doc["board"], "size"), panel(doc["board"], "cost")
    assert (size["value"], size["unit"], cost["value"]) == ("0", "B", "$0") and "change" not in cost
    assert panel(doc["board"], "total")["value"] == "0"


# ------------------------------------------------------------ a bucket whose only trouble is its KMS key:
# its settings are as the recipe says, so no repair plan is offered.

KEY_DIFF = {"setting": "KMS key", "expected": "a key S3 can use", "found": "disabled"}


def _key_only(i: OV.Inputs, *names: str) -> OV.Inputs:
    for b in i.result["buckets"]:
        if b["bucket"] in names:
            b["differences"] = [dict(KEY_DIFF)]
    return i


def test_a_key_only_bucket_has_no_repair_plan_in_the_pop_up_pill_or_hero():
    i = _key_only(inputs(TWO, ["a-1", "b-2"], drifted=("a-1",)), "a-1")
    got = card(i, "drifted")
    assert got["value"] == "1" and got["tone"] == "attention", "still counted as drifted"
    panel_ = got["pop"]["rows"][0]["panels"][0]
    row, = panel_["rows"]
    assert row == {"label": D.code("a-1"), "line": "Its KMS key needs a look", "figure": "KMS key", "tone": "attention"}
    assert panel_["line"] == "No repair plan fixes a KMS key: the bucket's page says what to do."
    built = build(i)
    assert built["check"] == {"text": "1 bucket: KMS key needs a look", "tone": "attention",
                              "details": "a-1; its settings are as set up. " + D.KEY_NO_PLAN}
    assert '"fix"' not in json.dumps(built), "no repair plan anywhere on the page"


def test_several_key_only_buckets_are_said_in_the_plural():
    built = build(_key_only(inputs(TWO, ["a-1", "b-2"], drifted=("a-1", "b-2")), "a-1", "b-2"))
    assert built["check"]["text"] == "2 buckets: KMS keys need a look" and "action" not in built["check"]
    assert built["check"]["details"].startswith("a-1, b-2; their settings are as set up.")


def test_beside_a_key_only_bucket_the_repair_plan_is_of_the_bucket_that_has_one():
    i = _key_only(inputs(TWO, ["a-1", "b-2"], drifted=("a-1", "b-2")), "a-1")
    i.result["buckets"][1]["differences"] = [{"setting": "versioning"}, dict(KEY_DIFF)]
    built = build(i)
    assert built["check"]["text"] == "2 buckets no longer match your rules" and built["check"]["action"]["plan"]["bucket"] == "b-2"
    panel_ = card(i, "drifted")["pop"]["rows"][0]["panels"][0]
    first, second = panel_["rows"]
    assert "button" not in first and first["figure"] == "KMS key"
    assert second["figure"] == "2 settings" and second["button"]["action"]["plan"]["bucket"] == "b-2"
    assert panel_["line"] == "Each plan shows what changes and asks first. " + D.KEY_NO_PLAN


# ------------------------------------------------------------ and any other trouble a repair plan has no steps for

@pytest.mark.parametrize("found, figure, label, more", [
    (["Replication"], "Replication", "See what is wrong", ""), (["Replication", "Replication key"], "2 settings", "See what is wrong", ""),
    (["Replication key"], "Replication key", "See what is wrong", ""), (["Replication", "KMS key"], "2 settings", "See what is wrong", ""),
    (["Inventory reports"], "Inventory reports", "See what is wrong", ""), (["Access point a"], "Access point a", "See what is wrong", ""),
    (["Malware scanning"], "Malware scanning", "See what is wrong", ""), (["Old key permission"], "Old key permission", "Remove the old permission", "/access")])
def test_where_a_repair_plan_has_no_steps_the_overview_offers_what_needs_you_does(found, figure, label, more):
    i = inputs(TWO, ["a-1", "b-2"], drifted=("a-1",))
    i.result["buckets"][0]["differences"] = [{"setting": s} for s in found]
    button = {"label": label, "open": f"/v1/pages/buckets/a-1{more}"}
    panel_ = card(i, "drifted")["pop"]["rows"][0]["panels"][0]
    assert panel_["rows"] == [{"label": D.code("a-1"), "figure": figure, "tone": "attention", "button": button}]
    assert "plan" not in panel_["line"]
    built = build(i)
    assert built["check"] == {"text": "1 bucket no longer matches your rules", "tone": "attention", "details": "a-1."}
    assert '"fix"' not in json.dumps(built), "no repair plan anywhere on the page"
    # With a setting beside it the plan has steps, and is offered as before.
    i.result["buckets"][0]["differences"].append({"setting": "versioning"})
    built = build(i)
    assert built["check"]["action"]["plan"]["bucket"] == "a-1" and built["check"]["details"] == "a-1. Tap to see the repair plan."
    assert card(i, "drifted")["pop"]["rows"][0]["panels"][0]["rows"][0]["button"]["label"] == "Repair plan"
