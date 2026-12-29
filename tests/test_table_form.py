"""New table bucket's calm form, agreed 2026-12-27: New bucket's parts and tags, a suggested name, its own sentences and its plan page.
Sample mode only: no AWS calls."""

from __future__ import annotations

import pytest
from schema_check import against
from test_new_form import KEY, ONE, PERSON, make, sample, start  # noqa: F401 (sample is a fixture)
from test_tables import cli_run, run, sm  # noqa: F401 (sm is a fixture)

from tidewater_s3 import tables as T
from tidewater_s3.plan import Plan
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.sample import SAMPLE_TABLE_BUCKET as LAKE


def drawn(tool):
    form = tool.form("s3_bucket_table_bucket", {}, PERSON)
    assert against(form, "pages/form.json") == []
    return form, {f["key"]: f for f in form["fields"]}


def plan(tool, **answers):
    fields = {**start(drawn(tool)[1]), "owner": "sales", "project": "crm", "do": "new", **answers}
    if "name" not in answers:       # as the console fills it in
        fields["name"] = ""
    return tool.plan({"type": "s3_bucket", "action": "tables", "fields": fields}, PERSON)


def refused(tool, **answers):
    with pytest.raises(PlanRefused) as e:
        plan(tool, **answers)
    return e.value.problems


def made(answer):
    return next(c["parameters"] for c in answer["plan"]["calls"] if c["operation"] == "CreateTableBucket")


def test_the_form_has_new_buckets_parts_and_the_very_same_tags(sample):
    tool = make(sample, required_tags=("Owner", "cost-center"), **ONE)
    form, fields = drawn(tool)
    theirs = {f["key"]: f for f in tool.form("s3_bucket", {}, PERSON)["fields"]}
    same = {k: v for k, v in theirs["tags"].items() if k != "group"}
    assert fields["tags"] == same and fields["tags"]["ask_first"] is True
    assert form["look"] == "calm" and form["foot"] == "Region: us-east-1, the only one turned on in Settings."
    assert form["intro"].startswith("A table bucket holds tables instead of files.")
    assert fields["name"]["suggest"].startswith("{project}-{environment}-use1-") and fields["owner"]["row"]["key"] == "owner"
    assert {k for k, f in fields.items() if f.get("row", {}).get("key") == "more"} == {
        "storage", "file_removal", "unreferenced_days", "noncurrent_days", "namespaces", "analytics"}


def test_already_connected_greys_both_answers_and_says_so(sample):
    _, fields = drawn(make(sample, **ONE))
    connect = fields["analytics"]
    assert all(c["disabled"] for c in connect["choices"])
    assert connect["help"] == "Already connected for every table bucket in us-east-1."
    assert connect["row"]["untouched"] == "Standard storage · unused files cleaned up · no namespaces · Athena connected"


def test_with_two_regions_the_connection_and_the_own_key_follow_the_region(sample):
    tool = make(sample, regions=("us-east-1", "eu-west-1"), kms_keys=KEY)
    form, fields = drawn(tool)
    assert "foot" not in form and [k for k in fields].index("region") == [k for k in fields].index("environment") + 1
    assert fields["analytics-us-east-1"]["choices"][0]["disabled"] is True
    eu = fields["analytics-eu-west-1"]
    assert eu["only_when"] == {"field": "region", "values": ["eu-west-1"]}
    assert "every table bucket in eu-west-1" in eu["vary"]["values"]["yes"]["help"]
    assert fields["sensitivity"]["vary"]["values"]["eu-west-1"]["hide"] == ["confidential"]
    answer = plan(tool, region="eu-west-1", **{"analytics-eu-west-1": "yes"})
    assert answer["plan"]["calls"][-1]["operation"] == "CreateCatalog" and "-euw1-" in answer["bucket"]
    # The answer of a region that was not picked counts for nothing.
    assert "CreateCatalog" not in str(plan(tool, region="us-east-1", **{"analytics-eu-west-1": "yes"})["plan"]["calls"])


def test_the_suggested_name_and_the_tags_reach_aws_and_are_read_back(sm):
    from tidewater_s3.web import BucketsTool
    tool = BucketsTool(sm.settings, sm.aws, sm.state)
    answer = plan(tool, tags=[{"key": "team", "value": "data"}], namespaces="sales, web_events")
    assert answer["bucket"].startswith("crm-dev-use1-") and len(answer["bucket"]) == len("crm-dev-use1-a7f3")
    tags = made(answer)["tags"]
    assert (tags["Project"], tags["Scope"], tags["team"], tags["Owner"]) == ("crm", "project", "data", "sales")
    assert run(sm, Plan.from_dict(answer["plan"])).status == "done"
    shown = T.show(sm.aws, sm.aws.account_id(), sm.settings, answer["bucket"])
    assert shown["tags"]["Project"] == "crm" and shown["differences"] == []
    # One made before there was a Project tag has nothing wrong.
    assert "Project" not in T.show(sm.aws, sm.aws.account_id(), sm.settings, LAKE)["tags"]
    assert T.show(sm.aws, sm.aws.account_id(), sm.settings, LAKE)["differences"] == []


def test_a_name_of_ones_own_stays_and_a_personal_one_has_no_project_tag(sample):
    tool = make(sample, **ONE)
    assert plan(tool, name="my-lake", project="finance", environment="prod")["bucket"] == "my-lake"
    mine = drawn(tool)[1]["personal"]["default"]
    answer = plan(tool, project=mine, personal=mine)
    assert answer["bucket"].startswith(f"{mine}-dev-") and made(answer)["tags"]["Scope"] == "personal"
    assert "Project" not in made(answer)["tags"]


@pytest.mark.parametrize("answers, field, words", [
    ({"name": LAKE}, "name", f"You already have a table bucket named {LAKE} in us-east-1. Use another name."),
    ({"name": "x" * 70}, "name", "The name has 70 characters. AWS allows 63. Edit it to make it shorter."),
    ({"name": "Sales Lake"}, "name", "Use 3 to 63 lowercase letters, digits and dashes for the name, like crm-dev-use1-a7f3."),
    ({"project": "aws-tools"}, "name", "AWS keeps names that start with aws for itself. Edit the name."),
    ({"name": "lake--table-s3"}, "name", "AWS keeps names that end with --table-s3 for itself. Edit the name."),
    ({"project": "CRM"}, "project", "Use lowercase letters, digits and dashes, starting with a letter, like crm."),
    ({"unreferenced_days": "0"}, "unreferenced_days", "Enter after how many days unused files are set aside, from 1 to 3650."),
    ({"noncurrent_days": "ten"}, "noncurrent_days", "Enter after how many days unused files are deleted, from 1 to 3650."),
    ({"namespaces": "sales, Web Events"}, "namespaces",
     'Change "Web Events". Use lowercase letters, digits and underscores, like web_events.'),
    ({"namespaces": "aws_logs"}, "namespaces", 'Change "aws_logs". AWS keeps names that start with aws for itself.'),
    ({"namespaces": "sales, sales"}, "namespaces", "sales is there twice. Keep one."),
    ({"namespaces": ",".join(f"n{i}" for i in range(23))}, "namespaces", "Add 20 at a time. You have 23.")])
def test_what_is_wrong_is_said_in_the_agreed_words(sample, answers, field, words):
    assert refused(make(sample, **ONE), **answers) == {field: words}


def test_every_problem_is_said_at_once_and_required_tags_count(sample):
    tool = make(sample, required_tags=("Owner", "cost-center"), **ONE)
    problems = refused(tool, unreferenced_days="0", noncurrent_days="0", namespaces="A", name="ab")
    assert set(problems) == {"unreferenced_days", "noncurrent_days", "namespaces", "name", "tags"}
    assert problems["tags"] == "Enter a cost-center."


def test_the_check_page(sample):
    tool = make(sample, **ONE)
    page = plan(tool, sensitivity="confidential", tags="team=data")
    assert against(page, "service/plan.json") == []
    assert (page["title"], page["confirm_label"]) == ("Check the new table bucket", "Create table bucket")
    assert page["cost"] == ("An empty table bucket costs nothing. Tables cost about $0.0265 per GB a month, plus reading, writing and "
                            "upkeep by S3.")
    assert page["good_to_know"] == [
        "The name and region can't be changed later.",
        "Files no table uses any more are set aside after 3 days and deleted 10 days later. They can't be brought back.",
        "S3 tidies every new table by itself: it joins small files and removes old versions of the table.",
        "If your encryption key is ever deleted, the tables can't be opened again."]
    assert any("TwS3TablesMaintenance" in line for line in page["details"])
    said = {c["label"]: c["value"] for c in page["chosen"]}
    assert said["Project"] == "crm" and said["Other tags"] == "team=data" and said["Athena, Redshift and EMR"] == "Already connected"


def test_the_check_page_says_when_athena_is_connected_and_when_not(sample):
    tool = make(sample, regions=("eu-west-1",), kms_keys={})
    assert any("until you connect them" in line for line in plan(tool)["good_to_know"])
    page = plan(tool, analytics="yes", file_removal="off")
    assert any(line.startswith("Every table bucket in eu-west-1 is connected") for line in page["good_to_know"])
    assert "Files no table uses any more are never deleted, and you pay for them." in page["good_to_know"]
    assert not any("Lake Formation" in line for line in page["good_to_know"])
    assert any("Lake Formation" in line for line in page["details"])


def test_the_command_takes_a_name_or_a_project(sm, monkeypatch):
    base = ["--owner", "sales", "--environment", "dev", "--sensitivity", "internal"]
    code, out, _ = cli_run(sm, ["tables", "new", "own-lake", *base], monkeypatch)
    assert code == 0 and "own-lake" in out
    code, out, err = cli_run(sm, ["tables", "new", "--project", "crm", "--code", "a7f3", "--tag", "team=data", *base, "--apply"], monkeypatch)
    assert code == 0, err
    assert sm.aws.world.table_buckets["us-east-1", "crm-dev-use1-a7f3"]["tags"]["team"] == "data"
    assert cli_run(sm, ["tables", "new", *base], monkeypatch)[0] != 0
