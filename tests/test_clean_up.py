"""The Clean up tab (clean_up.py): its list and the rule under it, their search and pages, the form, and the plans an answer stands for.
Made-up buckets only; nothing reaches AWS."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from urllib.parse import parse_qsl

import pytest
from test_who_may_change import note
from tidewater_s3 import clean_up as C
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings
from tidewater_s3.state import UNCHECKED
from tidewater_s3.web import BucketsTool, S3Service
from tidewater_toolkit.serve import Person
from tidewater_toolkit.testing import SECRET

NOW = datetime(2026, 12, 25, 9, 0, tzinfo=timezone.utc)
ME = Person(id="mark")


def make(tmp_path, extra=0, **changes):
    from dataclasses import replace
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path, buckets=extra)
    return BucketsTool(replace(sm.settings, **changes), sm.aws, sm.state, clock=lambda: NOW.timestamp())


@pytest.fixture
def tool(tmp_path):
    return make(tmp_path)


def rows(tool, **query):
    return {r["key"]: r for r in tool.page("clean-up", {k: str(v) for k, v in query.items()}, ME)["rows"]}


def pick(tool, row, answer=None):
    """The plan behind a row's button: its form filled in, or its plan as it is."""
    a = row["action"]
    if "plan" in a:
        return tool.plan(a["plan"], ME)
    q = dict(x.split("=") for x in a["form"].split("?")[1].split("&"))
    form = tool.form("s3_bucket_clean_up", q, ME)
    fields = {f["key"]: f.get("default") for f in form["fields"]}
    fields["pick"] = answer or fields["pick"]
    return tool.plan({**form["submit"]["plan"], "fields": {**form["submit"]["plan"].get("fields", {}), **fields}}, ME)


def apply(tool, plan, confirm=None):
    return tool.apply({"plan": plan["plan"], "confirm": confirm if confirm is not None else plan["confirm_name"]}, ME)


def under(page):
    """{key: panel} of what stands under the list."""
    return {p["key"]: p for r in page["board"] if r.get("under") for p in r["panels"]}


def the_rule(tool, who=ME, at="clean-up", **query):
    return under(tool.page(at, {k: str(v) for k, v in query.items()}, who))


def named(panel):
    return {r["label"]: r for r in panel["rows"]}


def follow(tool, button, who=ME):
    """The page an in-place button of the card asks for."""
    assert button["in_place"] is True
    path, _, asked = button["open"].partition("?")
    return tool.page(path.removeprefix("/v1/pages/"), dict(parse_qsl(asked)), who)


def one(tool, kind, **query):
    return next(r for k, r in rows(tool, show=kind, **query).items() if k.startswith(kind + ":"))


def refresh_with(tool, name, **changes):
    entry = tool.state.entry(name)
    tool.state.refresh(name, {**entry, **changes})


# ------------------------------------------------------------ the list

def test_the_tab_is_in_the_menu_between_buckets_and_regions(tool):
    tabs = [t["label"] for t in tool.manifest()["tabs"]]
    assert tabs.index("Buckets") < tabs.index("Clean up") < tabs.index("Regions")


def test_the_dearest_first_and_each_says_what_would_happen(tool):
    page = tool.page("clean-up", {}, ME)
    costs = [r["cells"]["cost"]["sort"] for r in page["rows"]]
    assert costs and costs == sorted(costs, reverse=True)
    assert all(r["cells"]["what"] and r["action"]["label"] == "Plan it" for r in page["rows"])
    old = one(tool, "old")
    assert "Now they are kept 90 days" in old["cells"]["what"]["text"] and old["cells"]["what"]["warn"] == "What is removed cannot be brought back."


def test_one_page_with_the_rule_as_a_card_under_the_list(tool):
    page = tool.page("clean-up", {}, ME)
    assert "views" not in page and "links" not in page
    assert [bool(r.get("under")) for r in page["board"]] == [False, True, True]       # the numbers, then the cards
    card = under(page)["rule"]
    assert card["title"] == "Rule to keep it clean" and list(under(page)) == ["grew", "rule"]
    assert [(r["label"], r["figure"]) for r in card["rows"][:3]] == [
        ("Earlier versions go after", "7 days"), ("Unfinished uploads go after", "7 days"), ("“Unused” means", "90 days")]
    off, every = len(C._rule_buckets(tool)["off"]), len(C._ruled(tool))
    assert card["rows"][3]["label"] == f"{off} of {every} buckets do not have this rule."
    assert card["rows"][3]["button"]["label"] == f"See the {off} buckets" and len(card["rows"]) == 4


def test_the_rules_buckets_open_in_place_and_leave_the_list_as_it_was(tmp_path):
    tool = make(tmp_path, extra=600)
    asked = {"q": "prod", "page": "2"}
    closed = tool.page("clean-up", asked, ME)
    page = follow(tool, under(closed)["rule"]["rows"][3]["button"])
    assert page["rows"] == closed["rows"] and page["long"] == closed["long"]
    card, buckets = under(page)["rule"], under(page)["rule-buckets"]
    assert [r["label"] for r in card["rows"][4:]] == ["Not the same", "No rule", "Other days", "The same"]
    assert named(card)["Not the same"]["note"] == "Shown" and "button" not in named(card)["Not the same"]
    assert len(buckets["rows"]) == C.ROWS and buckets["pager"]["ask"] == "rule_page" and buckets["search"]["key"] == "rule_q"
    # The search and the pages of the card are its own.
    name = buckets["rows"][0]["label"]
    assert [r["label"] for r in the_rule(tool, show="off", rule_q=name.upper())["rule-buckets"]["rows"]] == [name]
    second = tool.page("clean-up", {**asked, "show": "off", "rule_page": "2"}, ME)
    assert second["rows"] == closed["rows"] and not {r["label"] for r in under(second)["rule-buckets"]["rows"]} & {r["label"] for r in buckets["rows"]}
    assert the_rule(tool, show="off", rule_q="no-such-bucket")["rule-buckets"]["empty"] == "Nothing matches this search."
    # Another filter keeps the card's search, and Hide the buckets keeps what is asked of the list.
    same = follow(tool, named(the_rule(tool, show="off", rule_q="prod")["rule"])["The same"]["button"])
    assert under(same)["rule-buckets"]["search"]["value"] == "prod"
    assert all(r["tone"] == "ok" and "button" not in r for r in under(same)["rule-buckets"]["rows"])
    hide = card["rows"][3]["button"]
    assert hide["label"] == "Hide the buckets" and follow(tool, hide) == closed
    # From a filter of the list: the list is on All again, from its first page, with the same search.
    other = under(tool.page("clean-up", {"q": "prod", "show": "idle", "page": "2"}, ME))["rule"]["rows"][3]["button"]
    assert other["open"] == "/v1/pages/clean-up?q=prod&show=off"


def test_the_old_address_of_the_rule_opens_the_card(tool):
    page = tool.page("clean-up-rule", {}, ME)
    assert page["title"] == "Clean up" and page["rows"] == tool.page("clean-up", {}, ME)["rows"]
    assert set(under(page)) == {"grew", "rule", "rule-buckets"} and page["long"]["source"] == "/v1/pages/clean-up-rule"
    assert named(under(tool.page("clean-up-rule", {"show": "same"}, ME))["rule"])["The same"]["note"] == "Shown"
    assert named(under(page)["rule"])["No rule"]["button"]["open"] == "/v1/pages/clean-up-rule?show=none"
    # A filter of the list keeps the card open there.
    assert "rule-buckets" in under(tool.page("clean-up-rule", {"show": "old"}, ME))


def test_a_bucket_of_the_rule_leads_to_its_page(tool):
    row = the_rule(tool, show="off")["rule-buckets"]["rows"][0]
    assert row["go"] == {"tab": tool.s.plugin_id, "ask": {"open": row["label"]}}
    assert row["label"] in {r["key"] for r in tool.page("buckets", {}, ME)["rows"]}


@pytest.mark.parametrize("kind", ["old", "uploads", "idle", "empty"])
def test_the_answers_are_cards_and_the_plan_leads_back_to_the_picked_one(tmp_path, kind):
    tool = make(tmp_path, extra=600)
    row = one(tool, kind)
    field = tool.form("s3_bucket_clean_up", {"bucket": row["title"], "kind": kind}, ME)["fields"][0]
    assert field["drawn"] == "cards" and all(c["line"] for c in field["choices"])
    assert [c.get("suggested", False) for c in field["choices"]] == [True] + [False] * (len(field["choices"]) - 1)
    assert field["default"] == field["choices"][0]["value"]
    assert {v: x["help"] for v, x in field["vary"]["values"].items()} == {c["value"]: c["line"] for c in field["choices"]}      # older console
    for c in field["choices"]:
        back = pick(tool, row, c["value"])["back"]
        assert back == {"label": "Back", "form": row["action"]["form"], "fields": {"pick": c["value"]}}


def test_a_button_that_opens_straight_on_its_plan_has_no_back(tool):
    assert "back" not in pick(tool, next(iter(rows(tool, show="going").values())))
    assert "back" not in pick(tool, the_rule(tool, show="off")["rule-buckets"]["rows"][0]["button"])


def test_a_bucket_with_the_rule_for_every_bucket_has_no_old_versions_row(tool):
    names = {r["title"] for r in rows(tool, show="old").values()}
    assert names == {b["bucket"] for b in C._buckets(tool) if C.rule_days(b, tool.s)[0] != tool.s.old_version_days and not b.get("emptying")}


def test_old_versions_are_taken_off_a_bucket_nobody_opened(tool):
    r = next(x for x in C.things(tool)["rows"] if x["kind"] == "idle" and x["state"] == "")
    from tidewater_s3 import forgotten as F
    from tidewater_s3 import history as H
    whole = F.sizes_from(H.History(tool.state.folder).read())[r["bucket"]][0]
    hidden = tool.aws.hidden_cost([r["bucket"]])
    assert r["gb"] == pytest.approx(whole - hidden["old_versions"]["gb"] - hidden["unfinished_uploads"]["gb"])


def test_a_bucket_being_emptied_is_under_way_and_counted_nowhere_else(tool):
    going = rows(tool, show="going")
    assert len(going) == 1
    r = next(iter(going.values()))
    assert r["action"]["label"] == "Stop" and "S3 is emptying it" in r["cells"]["what"]
    assert r["title"] not in {x["title"] for x in rows(tool).values()}
    assert pick(tool, r)["confirm_label"] == "Stop emptying"


def test_search_pages_and_chips_over_many_buckets(tmp_path):
    tool = make(tmp_path, extra=600)
    page = tool.page("clean-up", {}, ME)
    long = page["long"]
    assert len(page["rows"]) == C.ROWS and long["pager"]["pages"] > 5 and long["pager"]["next"] and not long["pager"]["previous"]
    second = tool.page("clean-up", {"page": "2"}, ME)
    assert not {r["key"] for r in second["rows"]} & {r["key"] for r in page["rows"]}
    last = tool.page("clean-up", {"page": "9999999"}, ME)["long"]["pager"]
    assert last["page"] == last["pages"] and not last["next"] and last["to"] == long["matched"]
    counts = {c["value"]: c["count"] for c in long["pick"]["choices"]}
    assert counts["all"] == counts["old"] + counts["uploads"] + counts["idle"] + counts["empty"] and counts["empty"] > 0
    name = page["rows"][0]["title"]
    assert {r["title"] for r in tool.page("clean-up", {"q": name.upper()}, ME)["rows"]} == {name}
    assert tool.page("clean-up", {"q": "no-such-bucket"}, ME)["empty"] == "Nothing matches this search. Try other words."
    for odd in ({"page": "x"}, {"page": "-1"}, {"show": "nonsense"}, {"page": "0"}):
        assert tool.page("clean-up", odd, ME)["long"]["pager"]["page"] == 1


# ------------------------------------------------------------ what a press does

def test_old_versions_go_only_with_the_name_typed_and_are_then_under_way(tool):
    row = one(tool, "old")
    plan = pick(tool, row)
    assert plan["confirm_name"] == row["title"] and plan["confirm_label"] == "Delete earlier versions"
    assert plan["notes"][0].startswith("It could save up to $")
    with pytest.raises(PlanRefused, match="type the bucket name back"):
        apply(tool, plan, confirm="wrong")
    assert not rows(tool, show="going").get(row["key"])
    assert apply(tool, plan)["status"] == "done"
    assert row["key"] not in rows(tool)
    going = rows(tool, show="going")[row["key"]]
    assert "S3 is clearing it. It started on 2026-12-25" in going["cells"]["what"]
    stop = pick(tool, going)
    assert stop["confirm_label"] == "Stop"
    assert apply(tool, stop)["status"] == "done"
    assert rows(tool, show="old")[row["key"]]["cells"]["what"] == row["cells"]["what"]      # as before


def test_thirty_days_is_the_other_choice(tool):
    plan = pick(tool, one(tool, "old"), "longer")
    assert plan["status"] == "planned" and "30 days" in json.dumps(plan["notes"])


def test_unfinished_uploads_get_the_rule(tool):
    row = one(tool, "uploads")
    plan = pick(tool, row)
    assert plan["status"] == "planned" and plan["confirm_label"] == "Save and clear uploads" and plan["confirm_name"] == row["title"]
    for typed in ("", "wrong"):
        with pytest.raises(PlanRefused, match="type the bucket name back"):
            apply(tool, plan, confirm=typed)
    assert not rows(tool, show="going").get(row["key"])
    assert apply(tool, plan)["status"] == "done"
    assert row["key"] in rows(tool, show="going")


def test_a_bucket_nobody_opened_can_be_moved_kept_and_shown_again(tool):
    row = one(tool, "idle")
    answers = {c["value"] for c in tool.form("s3_bucket_clean_up", {"bucket": row["title"], "kind": "idle"}, ME)["fields"][0]["choices"]}
    assert {"empty", "keep"} <= answers
    keep = pick(tool, row, "keep")
    assert keep["confirm_name"] is None and keep["confirm_label"] == "Keep it"
    assert apply(tool, keep)["status"] == "done"
    assert row["key"] not in rows(tool)
    kept = rows(tool, show="kept")[row["key"]]
    assert kept["action"]["label"] == "Show again"
    assert apply(tool, pick(tool, kept))["status"] == "done"
    assert row["key"] in rows(tool)
    if "move" in answers:
        move = pick(tool, row, "move")
        assert move["confirm_label"] == "Move the files" and apply(tool, move)["status"] == "done"
        assert "S3 is moving the files" in rows(tool, show="going")[row["key"]]["cells"]["what"]
        assert apply(tool, pick(tool, rows(tool, show="going")[row["key"]]))["status"] == "done"
        assert row["key"] in rows(tool)


def test_removing_everything_needs_the_name(tool):
    row = one(tool, "idle")
    plan = pick(tool, row, "empty")
    assert plan["confirm_label"] == "Empty bucket" and plan["confirm_name"] == row["title"]


def test_an_answer_that_is_no_longer_true_is_refused(tool):
    row = one(tool, "old")
    status, doc = S3Service(tool, open=True).handle("POST", "/v1/plan", {}, json.dumps(C.body_for(row["title"], "empty", "delete")).encode())
    assert status == 422 and "Open Clean up again" in json.dumps(doc)


# ------------------------------------------------------------ empty, and something wrong

def test_nothing_to_clean_up(tool):
    result = tool.state.last_check()["result"]
    reads = tool.state.access_reads()
    today = NOW.date().isoformat()
    tool.state.save_access_reads({**reads, "buckets": {n: {**e, "last_read": today} for n, e in reads["buckets"].items()}})
    tool.state.save_check({**result, "buckets": [{k: v for k, v in b.items() if k not in ("old_version_days", "upload_days", "emptying")}
                                                 for b in result["buckets"]]})
    page = tool.page("clean-up", {}, ME)
    assert page["kind"] == "summary" and page["head"]["check"] == {"text": "Nothing to clean up", "tone": "ok"}
    card = page["board"][0]["panels"][0]
    assert card["card"] is True and card["title"] == "Nothing to clean up" and card["line"].startswith("No earlier versions kept too long")
    last = under(page)["rule"]["rows"][-1]
    assert last["label"] == "Every bucket has this rule." and last["tone"] == "ok" and list(under(page)) == ["grew", "rule"]
    opened = follow(tool, last["button"])       # who has the rule can still be looked up
    assert opened["kind"] == "list" and opened["rows"] == [] and opened["empty"].startswith("Nothing to clean up. No earlier versions")
    assert len(under(opened)["rule-buckets"]["rows"]) == min(C.ROWS, len(C._ruled(tool)))
    assert under(tool.page("clean-up-rule", {}, ME))["rule-buckets"]["empty"] == "No bucket here."


@pytest.mark.parametrize("report, reads, title, said", [
    ({"gone": True}, False, "Two checks are off", [C.REPORT_OFF, C.READS_OFF]),
    ({"off": "Needs a log bucket. Setup makes it."}, True, "One check is off", [
        (C.REPORT_OFF[0], "Turn on S3’s free daily report to see them. Needs a log bucket. Setup makes it.")]),
    ({}, False, "One check is off", [C.READS_OFF]),
    ({}, True, None, []),
])
def test_the_checks_that_are_off_are_counted(tmp_path, monkeypatch, report, reads, title, said):
    tool = make(tmp_path, access_log_reads=reads)
    monkeypatch.setattr(tool, "_hidden", lambda buckets: report)
    box = next((p for r in tool.page("clean-up", {}, ME)["board"] for p in r["panels"] if p["key"] == "off"), None)
    assert (box and box["title"]) == title
    assert [(r["label"], r["line"]) for r in (box or {"rows": []})["rows"]] == said
    assert not any("button" in r for r in (box or {"rows": []})["rows"])      # there is no page to turn them on: no dead button


def panels(tool):
    return {p["key"]: p for r in tool.page("clean-up", {}, ME)["board"] for p in r["panels"]}


@pytest.mark.parametrize("problem, more", [(None, ""), ("access denied", " Last try: access denied.")])
def test_a_report_that_is_on_its_way_has_its_own_box(tool, monkeypatch, problem, more):
    monkeypatch.setattr(tool, "_hidden", lambda buckets: {"waiting": "S3 writes it."})
    monkeypatch.setattr(tool.state, "lens", lambda: {"problem": problem})
    box = panels(tool)
    assert box["waiting"]["title"] == "Still waiting for S3" and "missing" not in box and "no-logs" not in box
    assert box["waiting"]["line"] == ("Old versions and unfinished uploads show after S3’s first daily report, within 48 hours of setup."
                                      + more)


@pytest.mark.parametrize("report", [{"off": "Needs a log bucket. Setup makes it."}, {"gone": True}, {"waiting": "S3 writes it."}])
@pytest.mark.parametrize("reads", [True, False])
def test_without_a_log_bucket_one_plain_line_stands_there(tmp_path, monkeypatch, report, reads):
    tool = make(tmp_path, access_log_buckets={}, access_log_reads=reads)
    monkeypatch.setattr(tool, "_hidden", lambda buckets: report)
    monkeypatch.setattr(tool, "forgotten", lambda *a: {"value": None, "line": "There is no log bucket yet.", "rows": []} if reads else None)
    box = panels(tool)
    assert box["no-logs"] == {"kind": "note", "key": "no-logs",
                              "title": "Tidewater can’t look for old versions, unfinished uploads or unused buckets yet."}
    assert not {"off", "waiting", "missing"} & set(box)


def test_before_the_first_daily_check_and_after_it(tmp_path, monkeypatch):
    tool = make(tmp_path)
    nothing = {"rows": [], "buckets": 2, "no_logs": False, "off": [{"label": "x", "line": "y"}], "waiting": "", "missing": [], "history": {}}
    assert C._empty_words(tool, nothing, [], "") == "Nothing to clean up in what Tidewater can check. It looks again tonight."
    assert C._head(tool, ME, None)["head"]["fresh"]["text"] != C.FIRST
    monkeypatch.setattr(tool.state, "stats", lambda: None)
    assert C._empty_words(tool, nothing, [], "") == "Nothing to clean up yet. This list fills in after the first daily check."
    assert C._head(tool, ME, None)["head"]["fresh"]["text"] == "Waiting for the first daily check"


def test_old_numbers_are_said_and_can_be_read_again(tool, monkeypatch):
    from tidewater_s3.sample import SampleAws
    hidden = {b["bucket"]: tool.aws.hidden_cost([b["bucket"]]) for b in C._buckets(tool)}
    monkeypatch.delattr(SampleAws, "hidden_cost")
    monkeypatch.setattr(tool.s.__class__, "storage_lens_report", True, raising=False)
    per = {n: {k: {"bytes": v["gb"] * 1024 ** 3, "dollars": v["dollars"]} for k, v in h.items()} for n, h in hidden.items()}
    day = (NOW.date() - timedelta(days=5)).isoformat()
    tool.state.save_lens_report({"day": day, "per_bucket": per, "buckets": sorted(per), "empty": []})
    asked = []
    monkeypatch.setattr(tool, "_read_lens", lambda: asked.append(1))
    page = tool.page("clean-up", {}, ME)
    note = page["board"][0]["panels"][0]
    assert note["tone"] == "broken" and note["title"] == "These sizes and prices are 5 days old" and page["rows"]
    assert page["head"]["check"]["text"] == "The numbers are old" and asked == []
    for _ in range(3):
        tool.page("clean-up", {"again": "1"}, ME)
    assert asked == [1]                     # at most once a minute


def test_a_check_that_did_not_finish_is_said_over_the_rule(tool):
    name = next(b["bucket"] for b in C._buckets(tool) if not b.get("emptying"))
    refresh_with(tool, name, status=UNCHECKED)
    page = tool.page("clean-up", {}, ME)
    assert page["head"]["check"]["text"] == "The check did not finish" and list(under(page)) == ["grew", "unread", "rule"]
    note = under(page)["unread"]
    assert "1 show what was known before" in note["line"]
    assert "button" not in note and note["line"].endswith("The next nightly check reads them again.")      # this service runs none itself


class Nightly:
    """The packaged service's own check: here it only counts who asked."""
    def __init__(self):
        self.asks, self.asked = 0, False

    def ready(self):
        return True

    def now(self):
        self.asks, self.asked = self.asks + 1, True


def test_check_again_starts_the_services_own_check_once(tool):
    refresh_with(tool, next(b["bucket"] for b in C._buckets(tool) if not b.get("emptying")), status=UNCHECKED)
    night = tool.nightly = Nightly()

    def unread(who=ME, **query):
        return the_rule(tool, who, **query)["unread"]
    button = unread()["button"]
    assert button["label"] == "Check again" and button["open"] == "/v1/pages/clean-up?again=rule" and night.asks == 0
    unread(again="1")                       # the list's Try again, which starts no check
    assert night.asks == 0
    for asked in ({"again": "rule"}, {"again": "rule"}, {"at": "clean-up-rule", "again": "1"}):     # the last: the rule's old address
        note = unread(**asked)
    assert night.asks == 1 and "button" not in note and "checking again now" in note["line"]
    night.asked = False                     # it ended, and still could not read them all
    assert unread(again="rule")["button"] and night.asks == 1      # at most once a minute


# ------------------------------------------------------------ the rule's card

def test_the_card_puts_the_rule_back_with_the_name_typed(tool):
    name = one(tool, "old")["title"]
    refresh_with(tool, name, differences=[{"setting": "lifecycle", "expected": {}, "found": {}}], status="differs")
    none = the_rule(tool, show="none")["rule-buckets"]["rows"]
    assert [r["label"] for r in none] == [name] and none[0]["tone"] == "attention"
    assert " · No rule. " in none[0]["line"] and none[0]["line"].endswith("cost money, forever.")
    plan = pick(tool, none[0]["button"])
    assert plan["confirm_name"] == name and apply(tool, plan)["status"] == "done"
    same = {r["label"] for r in the_rule(tool, show="same")["rule-buckets"]["rows"]}
    assert name in same


def test_days_are_read_from_the_rules_that_cover_the_whole_bucket():
    on = {"status": "Enabled", "old_version_days": 30, "unfinished_upload_days": 7}
    assert C.days_of({"a": on}) == (30, 7)
    assert C.days_of({"a": {**on, "status": "Disabled"}}) == (None, None)
    assert C.days_of({"a": {**on, "filter": {"prefix": "logs/"}}}) == (None, None)
    assert C.days_of(None) == C.days_of({}) == (None, None)


# ------------------------------------------------------------ who may, and what is kept

def test_an_admin_plans_from_both_addresses(tool):
    svc = S3Service(tool, SECRET, tool_id="s3", clock=lambda: NOW.timestamp())
    at = int(NOW.timestamp())
    who = note(iat=at, exp=at + 120)

    def ask(method, path, body=None):
        return svc.handle(method, path, who, b"" if body is None else json.dumps(body).encode())
    for path in ("/v1/pages/clean-up", "/v1/pages/clean-up-rule"):
        status, page = ask("GET", path)
        assert status == 200 and page["rows"]
        assert any("action" in r for r in page["rows"])
        card = under(page)["rule"]
        assert card["rows"][3]["button"]["in_place"]
        assert any("button" in r for r in under(ask("GET", path + "?show=off")[1])["rule-buckets"]["rows"])
    body = C.body_for(one(tool, "old")["title"], "old", "default")
    assert ask("GET", f"/v1/forms/s3_bucket_clean_up?bucket={body['bucket']}&kind=old")[0] == 200
    assert ask("POST", "/v1/plan", body)[0] == 200


def test_what_is_kept_as_under_way_ends_by_itself_and_survives_damage(tool):
    path = tool.state.folder / C.FILE
    name = one(tool, "old")["title"]
    path.write_text(json.dumps({name: {"old": {"since": "2026-12-01", "was": 90}}, "x": 3, "y": {"old": {"since": "never"}}}))
    assert list(C.started(tool.state)) == [name]
    assert f"old:{name}" in rows(tool)              # over 14 days ago: on the list again
    path.write_text("{")
    assert C.started(tool.state) == {} and rows(tool)
    assert C._going({"since": "2026-12-25"}, date(2026, 12, 25)) and not C._going({"since": "2027-01-01"}, date(2026, 12, 25))
