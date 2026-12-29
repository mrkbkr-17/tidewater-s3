"""Owner tags and the tag rules on Owner: a missing, empty or
hand-changed Owner tag, two owners for one slug or one bucket, and the order the rules are read in. Made-up
readings only; no AWS calls."""

from __future__ import annotations

import importlib
import io
import json

import pytest
from kept_people import kept as kept_list
from tidewater_s3 import cli
from tidewater_s3 import owners as O
from tidewater_s3 import tags as T
from tidewater_s3.goback import plan_undo, read_note
from tidewater_s3.recipe import (BucketRequest, PlanRefused, check_request, is_normal_name, may_keep_name, picked_name_problems,
                                 request_from_tags)
from tidewater_s3.sample import _set_tags
from tidewater_s3.settings import Settings, SettingsError, from_dict
from tidewater_s3.state import State
from tidewater_s3.web import BucketsTool
from tidewater_toolkit.serve import Person

from test_tags import ask, bucket, live_tags, make_sample, service_for, tagging  # noqa: F401

CK = importlib.import_module("tidewater_s3.check")   # the package also has a function named check
ACCOUNT = "111122223333"
TAGS = {"Owner": "sales", "Environment": "dev", "DataSensitivity": "internal", "RetentionDays": "30",
        "ManagedBy": "tidewater-buckets"}
NEW = {"owner": "sales", "scope": "project", "project": "crm", "environment": "dev", "sensitivity": "internal",
       "retention": "long"}


@pytest.fixture
def sample(tmp_path, monkeypatch):
    sm = make_sample(tmp_path, monkeypatch)
    yield sm
    sm.close()


@pytest.fixture
def svc(sample):
    service = service_for(sample)

    def call(method, path, body=None, want=200):
        status, doc = ask(service, method, path, body)
        assert status == want, (path, doc)
        return doc
    return call


def rules_file(path, *rules):
    """A shared tag rules file of [[tag]] entries, in the order given."""
    out = ["version = 1"]
    for r in rules:
        out += ["[[tag]]"] + [f"{k} = {json.dumps(v)}" for k, v in r.items()]
    path.write_text("\n".join(out) + "\n")
    return path


def owner_field(form):
    return next(f for f in form["fields"] if f["key"] == "owner")


def entry(tags, settings=None):
    """One bucket's check entry when its tags alone decide it (unreadable before any AWS read)."""
    doc, found = CK._one(None, "made-up-bucket", "us-east-1", tags, ACCOUNT, settings or Settings())
    assert found is None
    return doc


def recheck(sample):
    return {b["bucket"]: b for b in CK.check(sample.aws.s3, sample.aws.account_id(), sample.settings).buckets}


# ------------------------------------------------------------ a missing owner

def test_a_request_without_owner_asks_for_one():
    req = BucketRequest(owner="", purpose="", environment="dev", sensitivity="internal", retention_days=30,
                        region="us-east-1", scope="personal", short_name="ana")
    with pytest.raises(PlanRefused) as e:
        check_request(req, Settings())
    assert e.value.problems["owner"] == "Please pick an Owner (who is responsible for this bucket)."


@pytest.mark.parametrize("owner", ["Sales", " sales", "a", "x" * 21, "1sales", "sales--x", "sales_x"])
def test_a_request_with_an_owner_that_is_not_a_slug_is_refused(owner):
    req = BucketRequest(owner=owner, purpose="", environment="dev", sensitivity="internal", retention_days=30,
                        region="us-east-1", scope="personal", short_name="ana")
    with pytest.raises(PlanRefused) as e:
        check_request(req, Settings())
    assert "lowercase letters" in e.value.problems["owner"]


def test_tags_without_owner_read_back_as_nothing_and_the_check_names_the_tag():
    tags = {k: v for k, v in TAGS.items() if k != "Owner"}
    assert request_from_tags(tags, "us-east-1") is None
    doc = entry(tags)
    assert doc["status"] == "unreadable" and "owner" not in doc
    assert doc["message"] == ("Its tags no longer say what it was made from: its Owner tag is missing. "
                              "Adopt it again to repair them (tw-s3 adopt made-up-bucket).")


def test_several_missing_tags_are_named_together():
    tags = {k: v for k, v in TAGS.items() if k not in ("Owner", "Environment")}
    assert ": its Owner and Environment tags are missing." in entry(tags)["message"]
    bad_days = {**TAGS, "RetentionDays": "thirty"}          # all there, one not readable
    assert ": its RetentionDays tag is 'thirty', not a number of days or never." in entry(bad_days)["message"]


def test_an_empty_owner_tag_is_named_not_blamed_on_the_settings():
    doc = entry({**TAGS, "Owner": ""})
    assert doc["status"] == "unreadable" and "owner" not in doc
    assert doc["message"].startswith("Its Owner tag is empty, not an owner name this tool takes")
    assert "Today's settings" not in doc["message"] and "--owner NAME" in doc["message"]
    assert "is empty" in entry({**TAGS, "Owner": "   "})["message"]


@pytest.mark.parametrize("name", ["Data team", "SALES", "x", "sales_team", "a" * 256, "Équipe 1"])
def test_a_bucket_that_is_there_may_keep_a_name_nobody_may_pick(name):
    req = BucketRequest(owner=name, purpose="", environment="dev", sensitivity="internal", retention_days=30,
                        region="us-east-1", scope="project", project=name)
    kept = check_request(req, Settings(), existing=True)
    assert (kept.owner, kept.project) == (name, name) and may_keep_name(name) and not is_normal_name(name)
    with pytest.raises(PlanRefused) as e:
        check_request(req, Settings())
    assert set(e.value.problems) == {"owner", "project"}
    # Given for a bucket: refused when it is new to it, not when its tag says so already.
    assert set(picked_name_problems(req, {"Owner": "sales"})) == {"owner", "project"}
    assert picked_name_problems(req, {"Owner": name, "Project": name}) == {}


@pytest.mark.parametrize("name", ["", "   ", None, 7, "Data" + chr(9) + "team", "Data" + chr(0x200B) + "team", "a" * 257, "Someone Else!"])
def test_a_value_aws_does_not_take_or_that_says_nothing_is_not_kept(name):
    assert not may_keep_name(name) and not is_normal_name(name)


def test_a_hand_changed_owner_is_counted_nowhere():
    last = {"result": {"buckets": [{"bucket": "a", "owner": "Sales Team"}, {"bucket": "b", "owner": ""},
                                   {"bucket": "c"}, {"bucket": "d", "owner": None}, {"bucket": "e", "owner": 7},
                                   {"bucket": "f", "owner": "sales"}, "junk", None]}}
    assert O.owner_counts(last) == {"sales": 1}
    for damaged in (None, {}, {"result": None}, {"result": {"buckets": {"a": 1}}}, {"result": []}, "text"):
        assert O.owner_counts(damaged) == {}


def test_search_fields_leave_out_a_missing_or_empty_owner():
    assert "owner" not in CK.search_fields({"Environment": "dev"})
    assert "owner" not in CK.search_fields({"Owner": ""})
    assert CK.search_fields({"Owner": "sales"})["owner"] == "sales"


def test_an_owner_that_is_no_normal_name_checks_clean_and_can_be_changed_and_undone(sample, svc):
    name = bucket(sample, "crm-prod-use1")
    _set_tags(sample.aws.world, name, {**live_tags(sample, name), "Owner": "Sales Team"})
    for _ in range(2):
        found = recheck(sample)[name]
        assert (found["status"], found["owner"], found["differences"]) == ("ok", "Sales Team", [])
    plan = svc("POST", "/v1/plan", {"type": "s3_bucket", "action": "change", "bucket": name,
                                    "fields": {"owner": "sales"}})["plan"]
    assert tagging(plan)["Owner"] == "sales" and plan["bucket"] == name
    assert any("Owner changes from Sales Team to Sales team. The Owner tag will say sales." in n for n in plan["notes"])
    assert svc("POST", "/v1/apply", {"plan": plan})["status"] == "done"
    assert live_tags(sample, name)["Owner"] == "sales"
    assert recheck(sample)[name]["status"] == "ok"
    # Undo brings back the owner it had, though nobody may pick it.
    note = max((sample.state.folder / "undo").glob(f"*{name}*.json"), key=lambda p: p.stat().st_mtime_ns)
    doc, done = read_note(note, sample.settings.state_dir)[:2]
    back = plan_undo(sample.aws, sample.aws.account_id(), sample.settings, doc, done)
    assert back.expected["tags"]["Owner"] == "Sales Team"


def test_a_change_of_something_else_keeps_the_owner_and_a_new_one_follows_the_rule(sample, svc):
    name = bucket(sample, "crm-prod-use1")
    had = {**live_tags(sample, name), "Owner": "Sales Team", "Scope": "project", "Project": "Example project"}
    _set_tags(sample.aws.world, name, had)
    body = {"type": "s3_bucket", "action": "change", "bucket": name}
    status, doc = ask(service_for(sample), "POST", "/v1/plan", {**body, "fields": {"owner": "Data team"}})
    assert status == 422 and "lowercase letters" in json.dumps(doc) and '"owner"' in json.dumps(doc)
    plan = svc("POST", "/v1/plan", {**body, "fields": {"description": "x"}})["plan"]
    assert svc("POST", "/v1/apply", {"plan": plan})["status"] == "done"
    assert live_tags(sample, name) == {**had, "Description": "x"} and recheck(sample)[name]["status"] == "ok"


def test_a_new_bucket_takes_no_owner_or_project_like_data_team(sample):
    for field in ("owner", "project"):
        status, doc = ask(service_for(sample), "POST", "/v1/plan", {"type": "s3_bucket", "action": "create", "fields": {**NEW, field: "Data team"}})
        assert status == 422 and f'"{field}"' in json.dumps(doc), field


def test_a_bucket_without_its_owner_tag_cannot_be_changed_only_adopted(sample):
    name = bucket(sample, "crm-prod-use1")
    _set_tags(sample.aws.world, name, {k: v for k, v in live_tags(sample, name).items() if k != "Owner"})
    status, doc = ask(service_for(sample), "POST", "/v1/plan", {"type": "s3_bucket", "action": "change",
                                                                "bucket": name, "fields": {"owner": "sales"}})
    assert status == 422 and "adopt it again" in json.dumps(doc)
    assert "its Owner tag is missing" in recheck(sample)[name]["message"]


def test_owner_rules_never_ask_people_for_an_owner_tag(no_shared_tag_rules):
    s = Settings()
    assert T.required_keys(s) == ["Owner"] and T.missing_required({}, s) == []
    rules_file(no_shared_tag_rules, {"key": "Owner"}, {"key": "team"})
    assert T.missing_required({}, s) == ["team"]               # Owner is written from the Owner field
    rows = T.tag_field(s)["rows"]
    assert rows[0] == {"key": "Owner", "value": "", "locked": True, "from": "owner"}


def test_owner_only_suggested_still_writes_the_tag(svc, no_shared_tag_rules):
    rules_file(no_shared_tag_rules, {"key": "Owner", "rule": "suggested"})
    f = next(x for x in svc("GET", "/v1/forms/s3_bucket")["fields"] if x["key"] == "tags")
    assert all(r["key"] != "Owner" for r in f["rows"])
    plan = svc("POST", "/v1/plan", {"type": "s3_bucket", "action": "create", "fields": NEW})["plan"]
    assert tagging(plan)["Owner"] == "sales"


def test_an_owner_row_sent_with_the_form_never_overrides_the_owner_field(svc):
    fields = {**NEW, "tags": [{"key": "Owner", "value": "web", "locked": True, "from": "owner"},
                              {"key": "cost-center", "value": "cc-1"}]}
    plan = svc("POST", "/v1/plan", {"type": "s3_bucket", "action": "create", "fields": fields})["plan"]
    assert tagging(plan)["Owner"] == "sales" and tagging(plan)["cost-center"] == "cc-1"


def test_an_owner_tag_typed_on_the_command_line_names_the_owner_field():
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(["new", "--owner", "sales", "--project", "crm", "--environment", "dev", "--sensitivity",
                     "internal", "--retention", "365", "--offline", "--json", "--tag", "Owner=web"], out=out, err=err)
    assert code != 0
    assert "Owner is set by the tool from the Owner field; pick another key" in out.getvalue() + err.getvalue()


# ------------------------------------------------------------ two owners

def test_people_and_groups_in_the_settings_may_not_share_a_slug():
    with pytest.raises(SettingsError, match="must not share a slug"):
        from_dict({"owner_people": {"sales": "Sam Sales"}, "owner_groups": {"sales": "Sales team"}})
    for bad in ({"owner_people": {"Sales": "x"}}, {"owner_groups": {"a": "x"}}, {"owner_people": {"x" * 21: "x"}}):
        with pytest.raises(SettingsError, match="owner slug"):
            from_dict(bad)


def test_a_tag_that_is_a_person_and_a_group_is_two_rows_and_no_guess():
    d = kept_list(("Ana Person", "ana"), groups={"ana": "Ana group"})
    assert O.owner_names(Settings(), d) == {}
    rows = O.known_owners(Settings(), None, directory=d)
    assert [(r["value"], r["label"]) for r in rows] == [("ana", "Ana group · group · ana"), ("ana", "Ana Person (ana) · person")]


def test_the_settings_win_over_the_directory_for_one_slug():
    d = kept_list(("Ana (directory)", "ana"), groups={"data": "Data (directory)"})
    s = Settings(owner_people={"ana": "Ana Person"}, owner_groups={"data": "Data team"})
    assert O.owner_names(s, d) == {"ana": "Ana Person (ana)", "data": "Data team"}
    kinds = {r["value"]: (r["kind"], r["label"]) for r in O.known_owners(s, None, directory=d)}
    assert kinds == {"ana": ("person", "Ana Person (ana) · person"), "data": ("group", "Data team · group · data")}


def test_a_blank_name_does_not_hide_the_one_before_it():
    d = kept_list(("Ana Ruiz", "ana"))
    s = Settings(owner_people={"ana": "   "})
    assert O.owner_names(s, d) == {"ana": "Ana Ruiz (ana)"}         # a blank settings name keeps the directory's
    assert O.known_owners(s, None, directory=d)[0]["label"] == "Ana Ruiz (ana) · person"


def test_the_signed_in_person_is_one_row_even_with_a_namesake():
    s = Settings(owner_people={"ana-r": "Ana Ruiz", "ana-ruiz2": "Ana Ruiz"})
    rows = O.known_owners(s, None, "Ana Ruiz", "u1")
    assert [r["value"] for r in rows if r["you"]] == ["ana-r"]   # the first one listed, not a third made-up slug
    assert len(rows) == 2 and rows[0]["you"]


def test_a_local_person_is_never_you():
    rows = O.known_owners(Settings(owner_people={"ana": "Ana Ruiz"}), None, "Ana Ruiz", "local")
    assert not any(r["you"] for r in rows)


def test_a_bucket_with_a_second_lowercase_owner_tag_keeps_the_tool_one_as_its_owner(sample):
    name = bucket(sample, "crm-prod-use1")
    _set_tags(sample.aws.world, name, {**live_tags(sample, name), "owner": "someone-else"})
    found = recheck(sample)[name]
    assert found["owner"] == "sales" and found["tags"]["owner"] == "someone-else"
    assert found["status"] == "ok"                           # a tag of the person's own; nothing drifts
    last = {"result": {"buckets": [found]}}
    assert O.owner_counts(last) == {"sales": 1}


def test_a_lowercase_owner_tag_is_a_tag_of_your_own_today(svc):
    # Decision 2026-12-15 (friendly tags, for review): lowercase owner/project are allowed; S3 keys are
    # case-sensitive. Kept as it is; it is still an open question for the owner.
    assert T.check([("owner", "ana")], Settings()) == {"owner": "ana"}
    plan = svc("POST", "/v1/plan", {"type": "s3_bucket", "action": "create",
                                    "fields": {**NEW, "tags": "owner=ana"}})["plan"]
    assert tagging(plan)["Owner"] == "sales" and tagging(plan)["owner"] == "ana"


def test_changing_the_owner_twice_names_each_step(svc, sample):
    name = bucket(sample, "crm-prod-use1")
    for old, new, words in (("sales", "web", "Sales team to Web team"), ("web", "finance", "Web team to Finance")):
        plan = svc("POST", "/v1/plan", {"type": "s3_bucket", "action": "change", "bucket": name,
                                        "fields": {"owner": new}})["plan"]
        assert any(f"Owner changes from {words}. The Owner tag will say {new}." in n for n in plan["notes"])
        assert svc("POST", "/v1/apply", {"plan": plan})["status"] == "done"
    assert live_tags(sample, name)["Owner"] == "finance" and sample.state.entry(name)["owner"] == "finance"


def test_the_same_owner_again_is_no_owner_note(svc, sample):
    name = bucket(sample, "crm-prod-use1")
    plan = svc("POST", "/v1/plan", {"type": "s3_bucket", "action": "change", "bucket": name,
                                    "fields": {"owner": " sales "}})["plan"]
    assert not any("Owner changes from" in n for n in plan["notes"])


# ------------------------------------------------------------ the order rules are read in

def test_required_keys_rows_and_words_follow_the_file_order(no_shared_tag_rules):
    s = Settings()
    rules_file(no_shared_tag_rules, {"key": "team"}, {"key": "Environment", "values": ["dev", "prod"]},
               {"key": "Owner"}, {"key": "cost-center"}, {"key": "env", "rule": "suggested"})
    assert T.required_keys(s) == ["team", "Environment", "Owner", "cost-center"]
    assert [r["key"] for r in T.tag_field(s)["rows"]] == ["team", "Environment", "Owner", "cost-center"]
    assert T.missing_required({}, s) == ["team", "cost-center"]
    assert T.required_words(["team", "cost-center"], s).startswith(
        "Please fill in team and cost-center: they are required tags")
    assert T.quick_keys(s) == ["env"]
    rules_file(no_shared_tag_rules, {"key": "cost-center"}, {"key": "Owner"}, {"key": "team"})
    assert T.missing_required({}, s) == ["cost-center", "team"]


def test_value_problems_follow_the_file_order_on_their_fields(no_shared_tag_rules):
    s = Settings()
    rules_file(no_shared_tag_rules, {"key": "Owner", "values": ["sales", "web"]},
               {"key": "Environment", "values": ["dev"]}, {"key": "team", "values": ["a", "b"]},
               {"key": "zone", "values": ["x"]})
    found = T.value_problems({"zone": "y", "team": "c", "Environment": "prod", "Owner": "hr"}, s)
    assert list(found) == ["owner", "environment", "tags"]
    assert found["owner"].startswith("Owner may be sales or web, not hr")
    assert found["tags"].startswith("team may be a or b, not c") and "; zone may be x, not y" in found["tags"]


def test_the_fallback_keeps_the_settings_order_and_drops_repeats():
    s = from_dict({"required_tags": ["cost-center", "Owner", "team"], "tag_suggestions": ["team", "env", "env"]})
    r = T.rules(s)
    assert r.source == "tool" and r.required == ["cost-center", "Owner", "team"] and r.suggested == ["env"]
    assert [row["key"] for row in T.tag_field(s)["rows"]] == ["cost-center", "Owner", "team"]


def test_the_shared_file_replaces_the_settings_whatever_they_say(no_shared_tag_rules):
    s = from_dict({"required_tags": ["cost-center", "Owner"]})
    rules_file(no_shared_tag_rules, {"key": "team"})
    assert T.required_keys(s) == ["team"]                       # no merging: Owner and cost-center not asked
    assert T.missing_required({}, s) == ["team"]


def test_owner_listed_twice_in_the_file_is_refused_plainly(svc, no_shared_tag_rules):
    rules_file(no_shared_tag_rules, {"key": "Owner"}, {"key": "team"}, {"key": "Owner", "values": ["sales"]})
    with pytest.raises(PlanRefused) as e:
        T.required_keys(Settings())
    assert "tag 3: Owner is there twice; keep one" in e.value.problems["tags"]
    # The form still draws (from the tool's own settings); the plan refuses in the same words.
    assert any(f["key"] == "owner" for f in svc("GET", "/v1/forms/s3_bucket")["fields"])
    doc = svc("POST", "/v1/plan", {"type": "s3_bucket", "action": "create", "fields": NEW}, want=422)
    assert "Owner is there twice" in json.dumps(doc)


def test_an_owner_rule_with_values_limits_the_picker(svc, tool_for, no_shared_tag_rules):
    rules_file(no_shared_tag_rules, {"key": "Owner", "values": ["finance", "sales", "zz-new", "x", "Sales Team"]})
    f = owner_field(svc("GET", "/v1/forms/s3_bucket"))
    values = [c["value"] for c in f["choices"]]
    assert values == ["finance", "sales", "zz-new"]             # known ones, then an allowed slug no one has yet
    assert not f.get("allow_other")                              # nothing else may be typed
    labels = {c["value"]: c["label"] for c in f["choices"]}
    assert labels["zz-new"] == "zz-new" and labels["sales"].startswith("Sales team")


def test_an_owner_rule_picks_you_only_when_allowed(tool_for, no_shared_tag_rules):
    tool = tool_for(Settings(owner_people={"dana-kowal": "Dana Kowal"}))
    rules_file(no_shared_tag_rules, {"key": "Owner", "values": ["sales"]})
    f = owner_field(tool.form("s3_bucket", {}, Person("u1", "Dana Kowal", ())))
    assert [c["value"] for c in f["choices"]] == ["sales"] and f.get("default") is None
    rules_file(no_shared_tag_rules, {"key": "Owner", "values": ["sales", "dana-kowal"]})
    f = owner_field(tool.form("s3_bucket", {}, Person("u1", "Dana Kowal", ())))
    assert f["choices"][0]["value"] == "dana-kowal" and f["default"] == "dana-kowal"


def test_an_owner_rule_without_any_usable_value_leaves_a_plain_field(tmp_path, no_shared_tag_rules):
    rules_file(no_shared_tag_rules, {"key": "Owner", "values": ["x", "Not A Slug"]})
    tool = BucketsTool(Settings(state_dir=str(tmp_path), owner_people={"ana": "Ana"}), None, State(str(tmp_path)))
    f = owner_field(tool.form("s3_bucket", {}, Person("u", "Ana Ruiz", ())))
    assert f["kind"] == "text" and "default" not in f


def test_no_owner_rule_values_keeps_typing_open(svc, no_shared_tag_rules):
    rules_file(no_shared_tag_rules, {"key": "Owner"}, {"key": "Environment", "values": ["dev"]})
    f = owner_field(svc("GET", "/v1/forms/s3_bucket"))
    assert f["allow_other"] is True and "eli-moreau" in [c["value"] for c in f["choices"]]


def test_an_owner_outside_the_rule_is_refused_on_new_and_on_change(svc, sample, no_shared_tag_rules):
    rules_file(no_shared_tag_rules, {"key": "Owner", "values": ["web", "finance"]})
    doc = svc("POST", "/v1/plan", {"type": "s3_bucket", "action": "create", "fields": NEW}, want=422)
    assert doc["problems"]["owner"] == '"sales" is not a value for Owner. Pick one from the list.'
    out, err = io.StringIO(), io.StringIO()
    assert cli.main(["new", "--owner", "sales", "--project", "crm", "--environment", "dev", "--sensitivity",
                     "internal", "--retention", "365", "--offline", "--json"], out=out, err=err) != 0
    assert "is not a value for Owner" in out.getvalue() + err.getvalue()
    name = bucket(sample, "crm-prod-use1")                      # its owner, sales, came before the rule
    doc = svc("POST", "/v1/plan", {"type": "s3_bucket", "action": "change", "bucket": name,
                                   "fields": {"owner": "hr"}}, want=422)
    assert "is not a value for Owner" in doc["problems"]["owner"]
    plan = svc("POST", "/v1/plan", {"type": "s3_bucket", "action": "change", "bucket": name,
                                    "fields": {"description": "Kept as it was"}})["plan"]
    assert tagging(plan)["Owner"] == "sales"                   # a change that keeps the owner is not blocked
    plan = svc("POST", "/v1/plan", {"type": "s3_bucket", "action": "change", "bucket": name,
                                    "fields": {"owner": "web"}})["plan"]
    assert tagging(plan)["Owner"] == "web"


def test_the_rules_follow_a_file_edited_between_two_forms(svc, no_shared_tag_rules):
    rules_file(no_shared_tag_rules, {"key": "Owner", "values": ["sales"]})
    assert [c["value"] for c in owner_field(svc("GET", "/v1/forms/s3_bucket"))["choices"]] == ["sales"]
    rules_file(no_shared_tag_rules, {"key": "Owner", "values": ["web"]})
    assert [c["value"] for c in owner_field(svc("GET", "/v1/forms/s3_bucket"))["choices"]] == ["web"]
    no_shared_tag_rules.unlink()
    assert owner_field(svc("GET", "/v1/forms/s3_bucket"))["allow_other"] is True


def test_the_picker_sorts_you_first_then_by_name_ignoring_case():
    s = Settings(owner_people={"zed": "zed", "amy": "Amy", "emile": "Émile", "bob": "bob"})
    rows = O.known_owners(s, None, "Zed", "u9")
    assert [r["value"] for r in rows] == ["zed", "amy", "bob", "emile"]


@pytest.fixture
def tool_for(tmp_path):
    def make(settings):
        from dataclasses import replace
        s = replace(settings, state_dir=str(tmp_path))
        return BucketsTool(s, None, State(str(tmp_path)))
    return make
