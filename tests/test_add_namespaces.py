"""Add namespaces, agreed 2026-12-27: the calm form, a sentence for each thing that can be wrong, the check page and its button; and
the pattern of access points in the manifest. Sample mode only: no AWS calls."""

from __future__ import annotations

from dataclasses import replace

import pytest
from schema_check import against
from test_new_form import PERSON, make, sample  # noqa: F401 (sample is a fixture)

from tidewater_s3.recipe import PlanRefused
from tidewater_s3.sample import SAMPLE_TABLE_BUCKET as LAKE

AT = {"bucket": LAKE, "region": "us-east-1"}


def drawn(tool):
    form = tool.form("s3_bucket_table_namespace", AT, PERSON)
    assert against(form, "pages/form.json") == []
    return form, form["fields"][0]


def plan(tool, names):
    return tool.plan({"type": "s3_bucket", "action": "tables", "bucket": LAKE,
                      "fields": {"do": "namespace", "region": "us-east-1", "namespaces": names}}, PERSON)


def there(tool):
    return drawn(tool)[1]["help"].partition("It has: ")[2].rstrip(".").split(", ")


def test_the_form_says_which_bucket_and_what_it_has(sample):
    tool = make(sample)
    form, field = drawn(tool)
    assert (form["title"], form["look"], field["label"]) == ("Add namespaces", "calm", "Names")
    assert form["line"] == f"{LAKE}. A namespace keeps related tables together, like a schema in a database."
    assert field["help"].startswith("Name each one after what its tables are about. Put a comma between them. It has: ")
    assert there(tool) == tool._namespaces_there(LAKE, "us-east-1") != []


def test_the_form_opens_when_the_namespaces_can_not_be_read(sample, monkeypatch):
    tool = make(sample)
    monkeypatch.setattr("tidewater_s3.web.TABLES.read_bucket", lambda *a: 1 / 0)
    assert drawn(tool)[1]["help"] == "Name each one after what its tables are about. Put a comma between them."


@pytest.mark.parametrize("names, words", [
    ("finance, Web Events", 'Change "Web Events". Use lowercase letters, digits and underscores, like web_events.'),
    ("aws_logs", 'Change "aws_logs". AWS keeps names that start with aws for itself.'),
    ("finance, hr, finance", "finance is there twice. Keep one."),
    (", ".join(f"n{i}" for i in range(23)), "Add 20 at a time. You have 23."),
    (" , ", "Enter at least one name, like sales."),
])
def test_each_mistake_has_its_own_sentence(sample, names, words):
    with pytest.raises(PlanRefused) as e:
        plan(make(sample), names)
    assert e.value.problems == {"namespaces": words}


def test_a_name_that_is_there_already_is_refused(sample):
    tool = make(sample)
    taken = there(tool)[0]
    with pytest.raises(PlanRefused) as e:
        plan(tool, f"finance, {taken}")
    assert e.value.problems == {"namespaces": f"This table bucket already has {taken}. Use another name."}


def test_the_check_page_and_its_button(sample):
    tool = make(sample)
    answer = plan(tool, "finance, hr")
    assert against(answer, "service/plan.json") == []
    assert (answer["title"], answer["confirm_label"]) == ("Check the new namespaces", "Add namespaces")
    assert answer["lead"] == "Nothing has been made yet. Check this, then add the namespaces."
    assert answer["good_to_know"] == ["A namespace costs nothing.", "Only a namespace without tables can be deleted."]
    assert [(c["label"], c["value"]) for c in answer["chosen"]] == [("Table bucket name", LAKE), ("Namespaces to add", "finance, hr")]
    assert [c["operation"] for c in answer["plan"]["calls"]] == ["CreateNamespace"] * 2
    assert plan(tool, "finance")["confirm_label"] == "Add namespace"


def test_the_manifest_says_how_access_points_are_named(sample):
    tool = make(sample)
    assert tool.manifest()["naming"] == {"access_point": "{project}-{environment}-{point}"}
    assert against(tool.manifest(), "service/plugin.json") == []
    tool.s = replace(tool.s, access_point_pattern="{owner}-{point}")
    assert tool.manifest()["naming"] == {"access_point": "{owner}-{point}"}
