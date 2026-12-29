"""New access point: named by the bucket's project and environment, with points made earlier known everywhere, and the page that
checks it. Offline, on the made-up account."""

import json
from dataclasses import replace

import pytest

from tidewater_s3 import access_points as AP
from tidewater_s3 import point_form as POINT
from tidewater_s3.goback import plan_undo, read_note
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.settings import Settings, from_dict
from tidewater_s3.web import REQUEST_TYPE

from test_access_points import ME, SALES, SCRATCH, plan, points, run, sm, tool  # noqa: F401  (sm: the fixture)

PROJECT = {"Owner": "alex-rivera", "Scope": "project", "Project": "crm", "Environment": "dev"}
OWN = replace(Settings(), access_point_pattern="{environment}-{bucket}-{point}")


def named(tags, short="loader", settings=None):
    return AP.point_name(settings or Settings(), "b1", tags, short)


def ask(t, bucket, do, **fields):
    return t.plan({"type": REQUEST_TYPE, "action": "access-point", "bucket": bucket, "fields": {"do": do, **fields}}, ME)


def go_back(sm, result):
    """The plan of tw-s3 undo for an apply, from its undo note."""
    doc, done = read_note(result.undo_file, sm.settings.state_dir)[:2]
    return plan_undo(sm.aws, sm.aws.account_id(), sm.settings, doc, done)


# ------------------------------------------------------------ the name

def test_a_new_point_is_named_by_project_and_environment():
    assert Settings().access_point_pattern == AP.NEW_PATTERN == "{project}-{environment}-{point}"
    assert named(PROJECT) == "crm-dev-loader"
    assert named({**PROJECT, "Owner": "sam-chen"}) == "crm-dev-loader"          # another owner changes nothing
    assert named({"Owner": "dana-kowal", "Scope": "personal", "Environment": "Dev"}) == "dana-kowal-dev-loader"
    assert named({"Project": "crm", "Environment": "dev"}) == "crm-dev-loader"      # a bucket managed with only its tags


@pytest.mark.parametrize("tags,name", [
    ({"Owner": "alex-rivera"}, "alex-rivera-loader"),
    ({"Owner": "alex-rivera", "Scope": "project", "Project": "crm"}, "alex-rivera-loader"),
    ({"Owner": "alex-rivera", "Environment": "dev"}, "alex-rivera-loader"),
    ({**PROJECT, "Project": "Sales team"}, "alex-rivera-loader"),       # tags that can't stand in a name
    ({**PROJECT, "Project": "p" * 60}, "alex-rivera-loader"),           # no room left for a short name
    ({**PROJECT, "Owner": "Data team"}, "crm-dev-loader"),              # an owner a bucket may keep
    ({**PROJECT, "Owner": "Data team", "Project": "Example project"}, "loader"),
    ({"Owner": "Data team", "Scope": "personal", "Environment": "dev"}, "loader"),
    ({}, "loader")])
def test_a_bucket_without_project_or_environment_is_never_refused(tags, name):
    assert named(tags) == name and AP.short_of(Settings(), "b1", tags, name) == "loader"


def test_a_persons_own_pattern_stays_and_may_use_the_project():
    assert named(PROJECT, settings=OWN) == "dev-b1-loader"
    assert named(PROJECT, settings=from_dict({"access_point_pattern": "{owner}-{point}"})) == "alex-rivera-loader"
    assert named(PROJECT, settings=from_dict({"access_point_pattern": "{project}-{point}"})) == "crm-loader"
    with pytest.raises(PlanRefused, match="uses {project}, which this bucket has no value for"):
        named({"Owner": "alex-rivera"}, settings=from_dict({"access_point_pattern": "{project}-{point}"}))


def test_the_short_name_is_found_in_a_name_of_any_age():
    s = Settings()
    assert AP.short_of(s, "b1", PROJECT, "crm-dev-loader") == "loader"
    assert AP.short_of(s, "b1", PROJECT, "alex-rivera-loader") == "loader"       # made before today's names
    assert AP.short_of(OWN, "b1", PROJECT, "dev-b1-loader") == "loader"
    assert AP.short_of(OWN, "b1", PROJECT, "alex-rivera-loader") == "loader"     # made before the person set a pattern
    assert AP.short_of(s, "b1", PROJECT, "somebody-else-loader") is None


@pytest.mark.parametrize("short,words", [
    ("", "Enter a short name, like loader."), ("Up", "Use up to 30 lowercase letters, digits and single dashes, like loader."),
    ("a--b", "Use up to 30 lowercase letters, digits and single dashes, like loader."),
    ("a" * 30, "The full name has 53 characters. AWS allows 50. Use a shorter one."),
    ("x-s3alias", "AWS keeps names that end with -s3alias for itself. Use another one.")])
def test_what_is_wrong_with_a_name_is_said_in_the_agreed_words(short, words):
    with pytest.raises(PlanRefused) as e:
        named({**PROJECT, "Project": "customer-relations"}, short)
    assert e.value.problems == {"point": words}


# ------------------------------------------------------------ points of every kind, everywhere

def through_everything(sm, bucket, name):
    """List, page, give access, take it away, delete, and go back: the point keeps its name throughout."""
    t = tool(sm)
    assert name in [r["key"] for r in t.page(f"buckets/{bucket}/access-points", {}, ME)["rows"]]
    page = t.page(f"buckets/{bucket}/access-points/{name}", {}, ME)
    assert page["status"] == "ok" or not page.get("status", "").startswith("Made by hand")
    assert "remove-point" in [a["key"] for a in page["actions"]]
    for do in ("grant", "revoke"):
        assert run(sm, plan(sm, bucket, do, name, principal="user:ana.ruiz", grant_mode="read")).status == "done"
    was = json.dumps(points(sm)[name], sort_keys=True)
    removing = plan(sm, bucket, "remove", name)
    assert removing.request["short"]
    gone = run(sm, removing, confirm=bucket)
    assert gone.status == "done" and name not in points(sm)
    back = go_back(sm, gone)
    assert back.request["do"] == "add" and back.request["point"] == name
    assert run(sm, back).status == "done"
    now = points(sm)[name]
    assert json.loads(was)["Bucket"] == now["Bucket"] and json.loads(was)["Tags"]["TwFolder"] == now["Tags"]["TwFolder"]


def test_an_old_point_is_known_everywhere(sm):
    earlier = replace(sm.settings, access_point_pattern=AP.OLD_PATTERN)
    p = AP.plan_access_point(sm.aws, sm.aws.account_id(), earlier, SALES, "add", "loader", folder="raw")
    # A plan saved before the update is still made after it, under the name it says.
    assert p.request["point"] == "sales-loader" and run(sm, p).status == "done"
    through_everything(sm, SALES, "sales-loader")


def test_a_new_point_is_known_everywhere(sm):
    p = plan(sm, SALES, "add", "loader", folder="raw")
    assert p.request["point"] == "crm-prod-loader" and run(sm, p).status == "done"
    through_everything(sm, SALES, "crm-prod-loader")


def test_a_point_of_a_persons_own_pattern_is_known_everywhere(sm):
    sm.settings = replace(sm.settings, access_point_pattern="{environment}-{project}-{point}")
    p = plan(sm, SALES, "add", "loader", folder="raw")
    assert p.request["point"] == "prod-crm-loader" and run(sm, p).status == "done"
    through_everything(sm, SALES, "prod-crm-loader")


def test_a_bucket_without_project_or_environment_tags_works_as_before(sm):
    tagging = sm.aws.world.buckets[SCRATCH]["config"]["tagging"]
    tagging["TagSet"] = [t for t in tagging["TagSet"] if t["Key"] not in ("Project", "Environment", "Scope")]
    form = tool(sm).form(f"{REQUEST_TYPE}_access_point", {"bucket": SCRATCH}, ME)
    assert form["fields"][0]["help_typed"] == "Its full name will be dana-kowal-{answer}."      # nothing about a project
    p = plan(sm, SCRATCH, "add", "loader", folder="raw")
    assert p.request["point"] == "dana-kowal-loader" and run(sm, p).status == "done"
    through_everything(sm, SCRATCH, "dana-kowal-loader")


def test_a_name_the_short_name_does_not_make_is_not_taken(sm):
    client, control = sm.aws.s3("us-east-1"), sm.aws.client("s3control", "us-east-1")
    for given, name in (("somebody-else-loader", "crm-prod-loader"), ("sales-loader", "sales-loader")):
        p = AP.access_point_plan(control, client, sm.aws.account_id(), sm.settings, SALES, "us-east-1",
                                 {"do": "add", "short": "loader", "point": given})
        assert p.request["point"] == name


# ------------------------------------------------------------ the page that checks it

def test_the_check_page_says_what_the_new_point_does(sm):
    doc = ask(tool(sm), SALES, "add", point="loader", folder="exports/daily", mode="read", vpc="vpc-0a1b2c3d4e5f60718")
    assert (doc["title"], doc["lead"], doc["cost"]) == (POINT.CHECK_TITLE, POINT.LEAD, POINT.COST)
    assert doc["confirm_label"] == "Create access point" and doc["good_to_know"] == [
        "No one can use it until you give access on its page. Your AWS account's administrators already can.",
        "It only reaches files in exports/daily/, and only to read them.",
        "It only works from the network main (vpc-0a1b2c3d4e5f60718). The AWS console and people at home can't use it.",
        "It is never open to the internet.",
        "Its name, folder, network and what it allows can't be changed later. To change them, make a new access point."]
    assert doc["chosen"][0] == {"label": "Access point name", "value": "crm-prod-loader", "name": True}
    # Every note stands somewhere: among the points or under the technical details.
    assert all(n in doc["good_to_know"] or n in doc["details"] for n in doc["notes"])
    for folder, mode, said in (("", "read", "It reaches every file in the bucket, only to read them."),
                               ("", "read-write", "It reaches every file in the bucket, to read and write them."),
                               ("raw", "read-write", "It only reaches files in raw/, to read and write them.")):
        doc = ask(tool(sm), SALES, "add", point="loader", folder=folder, mode=mode, vpc="any")
        assert doc["good_to_know"][1] == said and doc["chosen"][-1] == {"label": "Network", "value": "Any network"}


def test_the_check_page_never_promises_access_where_a_point_cannot_give_it(sm):
    ledger = next(n for n in sm.aws.world.buckets if n.startswith("ledger-prod-use1"))
    doc = ask(tool(sm), ledger, "add", point="audit", mode="read")
    assert doc["good_to_know"][0] == f"{AP.NOBODY} {AP.OWN_KEY_POINT}"


def test_other_access_point_plans_keep_their_card(sm):
    assert "good_to_know" not in ask(tool(sm), SALES, "remove", point="sales-finance")


def test_the_undo_note_of_an_old_point_says_how_to_keep_its_name(sm):
    from tidewater_s3.undo import steps
    said = " ".join(steps(plan(sm, SALES, "remove", "sales-finance"), True))
    assert "To keep the name sales-finance, use tw-s3 undo with this file instead." in said
