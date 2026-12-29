"""Managing some or all of the buckets you already have (manage_many.py, manage_run.py), against sample mode's second made-up account.
The rule held here: a tag that is on a bucket is never replaced or dropped, and nothing is written that Check didn't show."""

from __future__ import annotations

import csv
import io
import json
from datetime import timedelta

import pytest
from test_choose import got
from test_nightly import Night
from test_who_may_change import ADMIN, NOW, VIEWER, ask, svc  # noqa: F401

from tidewater_toolkit.serve import NotFound

from tidewater_s3 import manage_many as M
from tidewater_s3 import manage_notes as NOTES
from tidewater_s3 import manage_run as R
from tidewater_s3 import stats as STATS
from tidewater_s3 import view_only as VIEW_ONLY
from tidewater_s3.check import check
from tidewater_s3.many_sample import FULL, NO_WRITES, SETUP_FILES, SLOW
from tidewater_s3.sample import SampleError, _set_tags, _tags
from tidewater_s3.settings import Settings
from tidewater_s3.stopping import Changes
from tidewater_s3.web import openapi_doc

FIELDS = {"owner": "alex-rivera", "project": "older-buckets", "environment": "prod"}
THREE = ["crm-logs-2021", "crm-logs-2022", "crm-logs-2023"]


class Many:
    def __init__(self, svc) -> None:  # noqa: F811
        self.svc = svc
        self.tool = svc.tool.many_tool()
        self.world, self.many = self.tool.aws.world, self.tool.many

    def ask(self, method, path="", doc=None, who=ADMIN):
        return ask(self.svc, who, method, M.BASE + path, doc)

    def tags(self, name):
        return _tags(self.world, name) if "tagging" in self.world.buckets[name]["config"] else {}

    def check(self, *names, **fields):
        return got(self.ask("POST", "/plan", {"pick": {"ids": list(names)} if names else {"all": {"q": ""}}, "fields": {**FIELDS, **fields}}))

    def run(self, plan, path="/run"):
        self.start(plan, path)
        self.many.join()
        return got(self.ask("GET", "/run"))

    def start(self, plan, path="/run"):
        return got(self.ask("POST", path, {"plan": plan["plan"], "count": plan["count"]} if path == "/run" else {"run": plan["plan"]}))

    def problem(self, page, name):
        return next(r for r in page["problems"]["rows"] if r["bucket"] == name)


@pytest.fixture
def many(svc):  # noqa: F811
    return Many(svc)


# ------------------------------------------------------------ Check, then the run

def test_every_tag_a_bucket_has_stays_and_only_missing_ones_are_added(many):
    before = {n: many.tags(n) for n in many.world.buckets}
    plan = many.check()
    assert plan["state"] == "ready" and plan["count"] == 278 and plan["all"] and {n: many.tags(n) for n in before} == before
    begun = many.start(plan)
    assert begun["state"] == "running" and "left_out" not in begun and many.start(plan)["run"] == plan["plan"]       # sent twice, started once
    many.many.join()
    done = got(many.ask("GET", "/run"))
    assert (done["done"], done["failed"], done["waiting"], done["again"], done["later"]) == (276, 2, 0, 1, "choose")
    for name, had in before.items():
        now = many.tags(name)
        assert had.items() <= now.items(), name
        assert name in (FULL, NO_WRITES, SLOW) or had.get("ManagedBy") or name.startswith("cf-templates-") or (
            now["ManagedBy"], now["Owner"]) == ("tidewater-s3", had.get("Owner", "alex-rivera")), name
    said = [a["what"] for a in many.tool.state.activity() if a["kind"] == "change"]
    assert any(w.startswith("Now manages ") for w in said) and f"Could not apply to {SLOW}" in said
    assert len([w for w in said if w.startswith("Now manages ")]) == 276 and len(list((many.tool.state.folder / "undo").glob("*.json"))) >= 276       # an undo note for each, as when done alone


def test_a_bucket_that_fails_says_why_and_trying_again_finishes_the_run(many):
    plan = many.check(NO_WRITES, SLOW, *THREE)
    done = many.run(plan)
    assert many.problem(done, NO_WRITES)["why"] == "Tidewater doesn’t have permission" and not many.problem(done, NO_WRITES)["again"]
    assert many.problem(done, SLOW)["why"] == "Tidewater lost the connection to AWS" and done["unsure"] and done["again"] == 1
    then = many.run(plan, "/run/again")
    assert (then["done"], then["failed"], then["again"], then["unsure"]) == (4, 1, 0, False) and many.tags(SLOW)["ManagedBy"] == "tidewater-s3"


def test_a_write_that_got_no_answer_but_was_made_is_not_made_again(many):
    client, real = many.tool.aws.s3("us-east-1"), many.world.refuse_denied
    plan = many.check(*THREE)
    many.start(plan)
    many.many.join()
    made = many.tags(THREE[0])
    many.many.journal.note(bucket=THREE[0], state=R.WRITING)         # as if S3 was restarted right after the call
    assert client and got(many.ask("GET", "/run"))["unsure"]

    def no_write(service, region, name, kw):
        assert name != "put_bucket_tagging"
        real(service, region, name, kw)
    many.world.refuse_denied = no_write
    done = many.run(plan, "/run/again")
    assert done["done"] == 3 and many.tags(THREE[0]) == made


@pytest.mark.parametrize("now, why, again", [
    ({"Team": "blue"}, "Something else just changed this bucket’s tags", True),
    ({"ManagedBy": "terraform"}, "Another tool manages it: terraform", False),
    ({f"t{n}": "x" for n in range(48)}, "A bucket can have 50 tags", False)])
def test_a_bucket_whose_tags_changed_since_check_is_left_as_it_is(many, now, why, again):
    plan = many.check(*THREE)
    _set_tags(many.world, THREE[1], now)
    done = many.run(plan)
    row = many.problem(done, THREE[1])
    assert (done["done"], row["why"], row["again"]) == (2, why, again) and many.tags(THREE[1]) == now
    if again:
        assert many.run(plan, "/run/again")["done"] == 3 and many.tags(THREE[1])["Team"] == "blue"


def test_a_region_that_is_off_and_a_bucket_that_is_gone(many):
    plan = many.check(*THREE)
    del many.world.buckets[THREE[0]]
    real = many.world.refuse_denied

    def off(service, region, name, kw):
        if kw.get("Bucket") == THREE[1]:
            raise SampleError("InvalidToken", "The provided token is malformed or otherwise invalid.")
        real(service, region, name, kw)
    many.world.refuse_denied, many.world.buckets[THREE[1]]["region"] = off, "af-south-1"
    done = many.run(plan)
    assert done["done"] == 1 and many.problem(done, THREE[0])["why"] == "It isn’t in AWS any more"
    assert THREE[1] in [r["bucket"] for r in done["problems"]["rows"]]


def test_fifty_tags_and_a_tag_tidewater_cannot_use_are_left_out_at_check(many):
    _set_tags(many.world, THREE[0], {"Owner": "Someone Else!"})
    plan = many.check(FULL, *THREE)
    left = {g["reason"]: g for g in plan["left_out"]["groups"]}
    assert plan["count"] == 2 and left["full"]["buckets"] == [FULL] and left["tag"]["buckets"] == [THREE[0]]
    rows = got(many.ask("GET", f"/plan/{plan['plan']}/left-out"))["rows"]
    assert "Someone Else!" in next(r["why"] for r in rows if r["reason"] == "tag")


def test_an_owner_or_project_a_bucket_has_stays_though_nobody_may_pick_it(many):
    had = {THREE[0]: {"Owner": "Data team", "Team": "blue"}, THREE[1]: {"Project": "Example project"}, THREE[2]: {"Owner": ""}}
    for name, tags in had.items():
        _set_tags(many.world, name, tags)
    plan = many.check(*THREE)
    assert plan["count"] == 2 and [g["buckets"] for g in plan["left_out"]["groups"]] == [[THREE[2]]]       # an empty tag, as before
    assert many.run(plan)["done"] == 2
    for name in THREE[:2]:
        assert had[name].items() <= many.tags(name).items() and many.tags(name)["ManagedBy"] == "tidewater-s3"
    for _ in range(2):         # the nightly check
        found = {b["bucket"]: b for b in check(many.tool.aws.s3, many.tool.aws.account_id(), many.tool.s).buckets}
        assert [(found[n]["status"], found[n]["differences"]) for n in THREE[:2]] == [("ok", [])] * 2
    for field in ("owner", "project"):
        status, doc = many.ask("POST", "/plan", {"pick": {"ids": [THREE[2]]}, "fields": {**FIELDS, field: "Data team"}})[:2]
        assert status == 422 and field in json.dumps(doc)


def test_leaving_one_out_makes_a_new_plan_without_asking_aws(many):
    plan = many.check(*THREE)
    many.world.refuse_denied = lambda *a: pytest.fail("AWS was asked")
    new = got(many.ask("POST", f"/plan/{plan['plan']}/leave-out", {"bucket": THREE[0]}))
    assert new["plan"] != plan["plan"] and new["count"] == 2 and new["left_out"]["groups"][0]["reason"] == "mine"
    one = got(many.ask("POST", f"/plan/{new['plan']}/leave-out", {"bucket": THREE[1]}))
    assert many.ask("POST", f"/plan/{one['plan']}/leave-out", {"bucket": THREE[2]})[0] == 422


def test_a_plan_that_was_changed_or_is_old_and_a_wrong_number_write_nothing(many):
    plan = many.check(*THREE)
    assert many.ask("POST", "/run", {"plan": plan["plan"], "count": 2})[0] == 422
    path = many.many.folder / f"plan-{plan['plan']}.json"
    kept = path.read_text()
    path.write_text(kept.replace("alex-rivera", "chen-li"))
    assert many.ask("POST", "/run", {"plan": plan["plan"], "count": 3})[0] == 404
    path.write_text(kept)
    many.tool.clock = lambda: NOW.timestamp() + 25 * 3600
    assert many.ask("POST", "/run", {"plan": plan["plan"], "count": 3})[0] == 404
    assert many.ask("GET", "/run")[0] == 404 and many.tags(THREE[0]).get("ManagedBy") is None


# ------------------------------------------------------------ the result names what Check left out

WRONG_TAG = {"Environment": "production"}       # not on the list of environments
# One bucket: its own words, with the tag and its value. Several with the same reason share M.GROUPS["tag"].
ONE_TAG = "One of its tags has a value Tidewater can’t use. Its Environment tag says “production”. Choose the bucket on its own to change it."


def test_the_result_names_the_bucket_check_left_out_beside_done_and_failed(many):
    _set_tags(many.world, THREE[0], WRONG_TAG)
    plan = many.check(NO_WRITES, *THREE)
    done = many.run(plan)
    assert (plan["count"], done["of"], done["done"], done["failed"], done["waiting"]) == (3, 3, 2, 1, 0)
    assert [r["bucket"] for r in done["problems"]["rows"]] == [NO_WRITES]
    assert done["left_out"] == plan["left_out"] and done["left_out"]["total"] == 1
    group, = done["left_out"]["groups"]
    assert (group["reason"], group["count"], group["buckets"]) == ("tag", 1, [THREE[0]]) and group["why"] == ONE_TAG
    assert many.tags(THREE[0]) == WRONG_TAG and all(many.tags(n)["ManagedBy"] == "tidewater-s3" for n in THREE[1:])
    assert many.run(plan, "/run/again")["left_out"] == done["left_out"]


def test_all_of_two_buckets_with_one_left_out_at_check(many):
    result = many.tool.state.last_check()["result"]
    many.tool.state.save_check({**result, "unmanaged": [r for r in result["unmanaged"] if r["bucket"] in THREE[:2]]})
    _set_tags(many.world, THREE[0], WRONG_TAG)
    done = many.run(many.check())
    assert done["all"] and (done["of"], done["done"], done["failed"]) == (1, 1, 0) and many.tags(THREE[1])["ManagedBy"] == "tidewater-s3"
    assert done["left_out"]["total"] == 1 and done["left_out"]["groups"][0]["buckets"] == [THREE[0]]
    assert done["left_out"]["groups"][0]["why"] == ONE_TAG


def test_what_somebody_left_out_or_could_never_choose_is_not_in_the_result(many):
    _set_tags(many.world, THREE[0], WRONG_TAG)
    plan = many.check(SETUP_FILES, *THREE)
    new = got(many.ask("POST", f"/plan/{plan['plan']}/leave-out", {"bucket": THREE[1]}))
    assert {g["reason"] for g in new["left_out"]["groups"]} == {"mine", "aws", "tag"}
    done = many.run(new)
    assert done["done"] == 1 and [(g["reason"], g["buckets"]) for g in done["left_out"]["groups"]] == [("tag", [THREE[0]])]


def test_buckets_with_the_same_reason_share_one_line(many):
    for name in THREE[:2]:
        _set_tags(many.world, name, WRONG_TAG)
    group, = many.check(*THREE)["left_out"]["groups"]
    assert (group["count"], group["why"]) == (2, M.GROUPS["tag"])


def test_a_bucket_managed_on_its_own_afterwards_leaves_the_result(many):
    _set_tags(many.world, THREE[0], WRONG_TAG)
    assert many.run(many.check(*THREE))["left_out"]["total"] == 1
    result = many.tool.state.last_check()["result"]
    many.tool.state.save_check({**result, "buckets": [*result["buckets"], {**result["buckets"][0], "bucket": THREE[0]}]})
    assert got(many.ask("GET", "/run"))["left_out"] == {"total": 0, "groups": []}


def test_the_result_still_shows_when_its_plan_is_gone_damaged_or_of_an_older_version(many):
    _set_tags(many.world, THREE[0], WRONG_TAG)
    plan = many.check(*THREE)
    done = many.run(plan)
    path = many.many.folder / f"plan-{plan['plan']}.json"
    doc = json.loads(path.read_text())
    many.tool.clock = lambda: NOW.timestamp() + 25 * 3600       # the plan is too old to start, not to be read
    assert got(many.ask("GET", "/run")) == done and done["left_out"]["total"] == 1
    old = {**doc, "left": [{k: v for k, v in r.items() if k != "at_check"} for r in doc["left"]]}
    none = {**done, "left_out": {"total": 0, "groups": []}}
    for text in (json.dumps({**old, "seal": M._seal(old)}), path.read_text()[:-9]):
        path.write_text(text)
        assert got(many.ask("GET", "/run")) == none
    path.unlink()
    assert got(many.ask("GET", "/run")) == none


# ------------------------------------------------------------ Buckets to know about

def notes(many, query=""):
    return got(many.ask("GET", f"/notes{query}"))


def notes_file(many):
    """(the answer, its lines as a spreadsheet reads them)"""
    doc = got(ask(many.svc, ADMIN, "GET", NOTES.FILE))
    assert doc["text"].startswith(chr(0xFEFF))
    return doc, list(csv.reader(io.StringIO(doc["text"][1:])))


def keep_entry(many, name, tags, **more):
    """The kept check lists this bucket as managed, with these tags."""
    result = many.tool.state.last_check()["result"]
    rest = [b for b in result["buckets"] if b["bucket"] != name]
    many.tool.state.save_check({**result, "buckets": [*rest, {**result["buckets"][0], "bucket": name, "tags": tags, **more}]})


def keep_other(many, name, by):
    """The kept check lists this bucket as another tool's."""
    result = many.tool.state.last_check()["result"]
    row = next(r for r in result["unmanaged"] if r["reason"] == "other-tool")
    many.tool.state.save_check({**result, "unmanaged": [*result["unmanaged"], {**row, "bucket": name, "managed_by": by}]})


def test_buckets_to_know_about_has_one_of_each_kind_in_order(many):
    _set_tags(many.world, THREE[2], WRONG_TAG)
    many.run(many.check(*THREE))
    keep_entry(many, "app-names", {"Owner": "Data team", "Project": "Old Things"})
    keep_entry(many, "zoo-names", {"Owner": "data-team", "Project": "Old Things"})
    keep_entry(many, "not-ours", {"Owner": "Data team"}, theirs=True)
    many.world.refuse_denied = lambda *a: pytest.fail("AWS was asked")
    page = notes(many)
    assert page["rows"][0] == {"bucket": THREE[2], "region": "us-east-1", "managed": False, "reason": ONE_TAG, "alone": True}
    assert [(r["bucket"], r["managed"], r["reason"]) for r in page["rows"][1:3]] == [
        ("app-names", True, "Owner doesn’t follow the naming rule. Project doesn’t follow the naming rule"),
        ("zoo-names", True, "Project doesn’t follow the naming rule")]
    cannot = got(many.ask("GET", "/list?filter=cant"))["rows"]
    assert [(r["bucket"], r["reason"]) for r in page["rows"][3:]] == [(r["bucket"], r["why"]) for r in cannot]
    assert page["all"] == page["total"] == got(many.ask("GET"))["notes"] == 3 + len(cannot)
    assert page["file"] == {"source": NOTES.FILE, "name": "tidewater-buckets", "whole": True}


def test_a_row_goes_away_once_there_is_nothing_more_to_know(many):
    before = notes(many)["all"]
    _set_tags(many.world, THREE[0], WRONG_TAG)
    many.run(many.check(*THREE))
    keep_entry(many, "app-names", {"Owner": "Data team", "Project": "web"})
    assert notes(many)["all"] == before + 2
    keep_entry(many, "app-names", {"Owner": "data-team", "Project": "web"})
    keep_entry(many, THREE[0], {"Owner": "data-team", "Project": "web"})
    assert notes(many)["all"] == before and not notes(many, f"?q={THREE[0]}")["rows"]


def test_the_file_has_every_row_while_the_page_is_searched_and_paged(many):
    names = [f"crm-logs-{n}" for n in range(30)]
    for name in names:
        keep_entry(many, name, {"Owner": "Data team", "Project": "web"})
    second, found = notes(many, "?page=2"), notes(many, "?q=TERRAFORM")
    assert (second["page"], second["from"], len(second["rows"])) == (2, 21, second["to"] - 20) and second["all"] > 30
    assert 0 < found["total"] < found["all"] == second["all"] and all("terraform" in r["reason"] for r in found["rows"])
    doc, lines = notes_file(many)
    assert got(ask(many.svc, ADMIN, "GET", NOTES.FILE + "?q=terraform&page=2")) == doc
    assert lines[0] == ["Bucket", "Region", "Managed", "Reason"] and len(lines) - 1 == doc["rows"] == doc["total"] == second["all"]
    assert doc["after"] is None and doc["read_at"] == got(many.ask("GET"))["read_at"]
    assert [line[0] for line in lines if line[2] == "Yes"] == sorted(names)


@pytest.mark.parametrize("text", ["=cmd()", "+1", "-x", "@x"])
def test_no_cell_of_the_file_runs_as_a_formula(many, text):
    keep_entry(many, text, {"Owner": text, "Project": text}, region=text)
    keep_other(many, f"{text}-other", text)
    lines = notes_file(many)[1]
    assert [f"'{text}", f"'{text}", "Yes", "Owner doesn’t follow the naming rule. Project doesn’t follow the naming rule"] in lines
    other = next(line for line in lines if line[0] == f"'{text}-other")
    assert text in other[3] and not any(cell[:1] in tuple("=+-@") for line in lines for cell in line)


def test_no_rows_without_a_kept_check_and_the_file_is_no_page_of_the_tool(many):
    with pytest.raises(NotFound):
        many.svc.tool.page("manage-many/notes", {}, None)
    (many.tool.state.folder / "last-check.json").unlink()
    page = notes(many)
    assert (page["state"], page["all"], page["rows"], notes_file(many)[0]["rows"]) == ("never", 0, [], 0)


# ------------------------------------------------------------ stopped half-way

def test_a_restart_half_way_keeps_what_was_done_and_goes_on_later(many, monkeypatch):
    monkeypatch.setattr(R, "WORKERS", 1)
    changes = many.tool.changes = Changes()
    real, seen = changes.begin, []

    def begin():
        seen.append(1)
        if len(seen) == 3:
            changes.stop()
        return real()
    changes.begin = begin
    plan = many.check(*THREE, "app-logs-2021")
    half = many.run(plan)
    assert (half["state"], half["done"], half["waiting"], half["again"], half["message"]) == ("stopped", 2, 2, 2, R.CUT)
    many.tool.changes, many.tool.many = None, M.Many(many.tool)       # the service started again
    many.many = many.tool.many
    text = many.many.journal.path.read_text().rsplit("\n", 2)[0]      # and with no word of how it ended, as after a power cut
    many.many.journal.path.write_text(text + '\n{"bucket": "app-lo')
    assert got(many.ask("GET", "/run"))["message"] == R.CUT and got(many.ask("GET"))["run"]["state"] == "stopped"
    assert many.run(plan, "/run/again")["done"] == 4


def test_two_runs_never_go_at_once(many):
    plan = many.check(*THREE)
    found, lock = M.ALIVE.claim(many.many._made() / ".writing")
    assert many.ask("POST", "/run", {"plan": plan["plan"], "count": 3})[0] == 409
    lock.release()
    assert many.run(plan)["done"] == 3


# ------------------------------------------------------------ buckets made later

def test_only_buckets_made_after_it_was_turned_on_and_only_while_it_is_on(many):
    from tidewater_s3.unmanaged import by_tags

    def made(name, hours):
        many.world.add(name, "us-east-1", NOW + timedelta(hours=hours))
        last = many.tool.state.last_check()["result"]
        many.tool.state.save_check({**last, "unmanaged": [*last["unmanaged"], by_tags(name, "us-east-1", "2026-12-15", {})]})
    assert got(many.ask("GET"))["later"]["mode"] == "choose"
    made("made-the-day-before", -20)
    many.many.tonight()
    assert not many.tags("made-the-day-before")                   # off, as shipped
    on = got(many.ask("PUT", "/later", {"mode": "manage", "fields": FIELDS}))
    assert on["since"] and on["answers"]["project"] == "older-buckets"
    made("made-later", 2)
    made("made-just-before", -1)
    many.world.buckets[THREE[0]]["created"] = NOW + timedelta(hours=3)       # AWS gives a new day when a bucket's rules change
    many.many.tonight()
    assert many.tags("made-later")["Owner"] == "alex-rivera"
    assert not any(many.tags(n).get("ManagedBy") for n in ("made-the-day-before", "made-just-before", THREE[0]))
    text = "Tidewater now manages 1 new bucket: made-later."
    assert got(many.ask("GET"))["later"]["last"]["text"] == text
    assert [a["what"] for a in many.tool.state.activity() if a["kind"] == "check" and "now manages" in a["what"]] == [f"Check: {text}"]
    made("one-more", 4)
    assert got(many.ask("PUT", "/later", {"mode": "choose"}))["since"] is None
    many.many.tonight()
    assert not many.tags("one-more")


def test_turning_it_off_stops_it_before_the_next_bucket(many, monkeypatch):
    monkeypatch.setattr(R, "WORKERS", 1)
    got(many.ask("PUT", "/later", {"mode": "manage", "fields": FIELDS}))
    new = [f"made-later-{n}" for n in range(3)]
    last = many.tool.state.last_check()["result"]
    for n in new:
        many.world.add(n, "us-east-1", NOW + timedelta(hours=1))
    many.tool.state.save_check({**last, "unmanaged": [{"bucket": n, "region": "us-east-1", "created": None, "reason": "none"} for n in new]})
    real = many.tool._make

    def make(*args):
        many.many._save(mode="choose")
        return real(*args)
    monkeypatch.setattr(many.tool, "_make", make)
    many.many.tonight()
    assert [bool(many.tags(n)) for n in new] == [True, False, False]


def test_the_nightly_check_goes_on_with_it_but_not_a_check_by_hand(tmp_path, monkeypatch):
    night, ran = Night(tmp_path), []
    monkeypatch.setattr(night.tool.many, "tonight", lambda: ran.append(1))
    night.nightly.now()
    assert night.nightly.look() and not ran
    night.until("2026-12-23T12:00:00")
    assert ran == [1]


def test_look_again_asks_for_the_nightly_check_once(tmp_path, monkeypatch):
    night = Night(tmp_path)
    monkeypatch.setattr(night.tool.many, "later", lambda person: None)
    assert night.tool.many.cards(ADMIN)["check"] == {"may": True, "running": False}
    assert night.tool.many.look_again(ADMIN)["check"]["running"] and night.nightly.look()
    after = night.tool.many.look_again(ADMIN)       # within the minute: AWS isn't asked again
    assert not after["check"]["running"] and after["state"] == "old" and len(night.runs) == 1
    night.ready = False
    assert night.tool.many.look_again(ADMIN)["check"] == {"may": False, "running": False}


# ------------------------------------------------------------ who may, the numbers, the search

def test_refused_at_view_while_off_and_for_anybody_but_an_admin(many, monkeypatch):
    calls = [("GET", ""), ("POST", "/check"), ("GET", "/list"), ("GET", "/notes"), ("GET", "/run"), ("GET", "/plan/x"), ("GET", "/plan/x/left-out"), ("POST", "/form"), ("POST", "/plan"),
             ("POST", "/plan/x/leave-out"), ("POST", "/run"), ("POST", "/run/again"), ("PUT", "/later")]
    assert {f"{M.BASE}{p}".replace("/x", "/{plan}") for _, p in calls} == {p for p in openapi_doc()["paths"] if p.startswith(M.BASE)}
    for method, path in calls:
        assert many.ask(method, path, None if method == "GET" else {}, who=VIEWER)[0] == 403
    assert ask(many.svc, VIEWER, "GET", NOTES.FILE)[0] == 403
    with monkeypatch.context() as m:
        m.setattr(VIEW_ONLY, "on", lambda tool: True)
        assert got(many.ask("GET"))["state"] == "view"       # the card that says what has to change first
        assert {many.ask(method, path, None if method == "GET" else {})[0] for method, path in calls[1:]} == {403}
        assert ask(many.svc, ADMIN, "GET", NOTES.FILE)[0] == 403
    many.tool.sample = False
    monkeypatch.setattr(M.R.VIEW_ONLY, "on", lambda tool: False)
    from tidewater_s3 import door as DOOR
    monkeypatch.setattr(DOOR, "check", lambda: (_ for _ in ()).throw(DOOR.OffForNow()))
    assert {many.ask(method, path, None if method == "GET" else {})[0] for method, path in calls} == {409}
    assert ask(many.svc, ADMIN, "GET", NOTES.FILE)[0] == 409


def test_pages_ask_aws_nothing_and_the_search_looks_in_the_tags(many):
    form = got(many.ask("POST", "/form", {"pick": {"all": {"q": "crm"}, "except": ["crm-logs-2021"]}}))
    many.world.refuse_denied = lambda *a: pytest.fail("AWS was asked")
    cards, page = got(many.ask("GET")), got(many.ask("GET", "/list?q=chen-li&page=99"))
    assert (cards["managed"], cards["can_choose"], cards["cannot"]) == (12, 279, 9)
    assert page["total"] and page["page"] == page["pages"] and all("chen-li" in many.tags(r["bucket"]).values() for r in page["rows"])
    assert {r["reason"] for r in got(many.ask("GET", "/list?filter=cant"))["rows"]} == {"aws", "own", "tool", "no", "region"}
    assert form["count"] == 19 and not form["all"] and [f["key"] for f in form["form"]["fields"]] == ["owner", "project", "environment"]
    status, doc = many.ask("POST", "/plan", {"pick": {"ids": []}, "fields": {}})
    assert status == 422 and set(doc["problems"]) == {"pick", "owner", "project", "environment"}


def test_the_cost_is_what_the_readings_ask_for(many):
    class Counting:
        asked = 0

        def get_metric_data(self, MetricDataQueries, **kw):
            Counting.asked += len(MetricDataQueries)
            return {"MetricDataResults": []}
    STATS.collect(lambda region: Counting(), [{"bucket": "b", "region": "us-east-1"}], NOW, prices=Settings().storage_prices)
    least, most = STATS.month_dollars(1, 1)
    assert least == pytest.approx(30 * Counting.asked * STATS.NUMBER_DOLLARS) and most == pytest.approx(24 * least)
    assert STATS.month_dollars(1, 48)[1] == pytest.approx(least / 2)


def test_one_bucket_of_the_large_sample_opens_todays_form(many):
    one = got(many.ask("POST", "/form", {"pick": {"ids": THREE[:1]}}))["one"]
    assert got(ask(many.svc, ADMIN, "GET", one["form"]))["submit"]["plan"]["bucket"] == THREE[0]
    assert THREE[0] not in json.dumps(got(ask(many.svc, ADMIN, "GET", "/v1/pages/buckets")))
