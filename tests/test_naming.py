"""Bucket names: scope-environment-regionshort-code, Project or Personal, optional
Description, Owner/Scope/Project tags. Offline, made-up names only."""

from __future__ import annotations

import json

import pytest
from conftest import ACCOUNT, REAL_NEW_CODE
from tidewater_s3.recipe import (CODE_RE, BucketRequest, PlanRefused, build_plan, region_short,
                                 request_from_tags, tags_for, check_request)
from tidewater_s3.settings import SettingsError, from_dict

S = from_dict({"regions": ["us-east-1", "eu-west-1", "*"]})


def req(**kw):
    base = dict(owner="ana-ruiz", purpose="", environment="dev", sensitivity="internal", retention_days=90,
                region="us-east-1")
    return BucketRequest(**{**base, **kw})


@pytest.mark.parametrize("region, short", [("us-east-1", "use1"), ("eu-west-1", "euw1"), ("ap-southeast-2", "apse2"),
                                           ("eu-central-1", "euc1"), ("ca-central-1", "cac1"), ("us-west-2", "usw2"),
                                           ("ap-northeast-1", "apne1"), ("sa-east-1", "sae1"), ("il-central-1", "ilc1")])
def test_region_short(region, short):
    assert region_short(region) == short


def test_the_code_is_four_random_letters_or_digits():
    codes = {REAL_NEW_CODE() for _ in range(50)}
    assert all(CODE_RE.fullmatch(c) for c in codes) and len(codes) > 40


def test_project_bucket_name_and_tags():
    plan = build_plan(req(scope="project", project="crm", description="Nightly CRM exports"), S, ACCOUNT, code="a7f3")
    assert plan.bucket == "crm-dev-use1-a7f3"
    tags = plan.expected["tags"]
    assert tags["Owner"] == "ana-ruiz" and tags["Scope"] == "project" and tags["Project"] == "crm"
    assert tags["Description"] == "Nightly CRM exports" and "Purpose" not in tags
    assert ACCOUNT not in plan.bucket   # the account number left the name
    assert any("random code" in n for n in plan.notes)


def test_personal_bucket_is_named_for_the_owner_and_has_no_project():
    plan = build_plan(req(scope="personal", project="ignored", region="eu-west-1"), S, ACCOUNT, code="zz99")
    assert plan.bucket == "ana-ruiz-dev-euw1-zz99"
    tags = plan.expected["tags"]
    assert tags["Scope"] == "personal" and "Project" not in tags and "Description" not in tags


def test_a_new_bucket_that_says_nothing_is_personal():
    assert check_request(req(), S).scope == "personal"
    assert check_request(req(), S, existing=True).scope == ""   # an older bucket stays as it was


def test_refusals_in_plain_words():
    with pytest.raises(PlanRefused) as e:
        build_plan(req(scope="project"), S, ACCOUNT)
    assert "name the project" in e.value.problems["project"]
    with pytest.raises(PlanRefused) as e:
        build_plan(req(scope="project", project="CRM!"), S, ACCOUNT)
    assert "lowercase" in e.value.problems["project"]
    with pytest.raises(PlanRefused) as e:
        build_plan(req(scope="team"), S, ACCOUNT)
    assert "Project or Personal" in e.value.problems["scope"]
    with pytest.raises(PlanRefused) as e:
        build_plan(req(description="bad <script>"), S, ACCOUNT)
    assert "description" in e.value.problems
    with pytest.raises(PlanRefused) as e:
        build_plan(req(), S, ACCOUNT, code="NOPE")
    assert "code" in e.value.problems


def test_description_is_optional_and_tidied():
    assert check_request(req(description="  two   words "), S).description == "two words"
    assert build_plan(req(), S, ACCOUNT, code="ab12").expected["tags"].get("Description") is None


def test_tags_round_trip_for_new_and_older_buckets():
    new = check_request(req(scope="project", project="crm", description="CRM exports"), S)
    assert request_from_tags(tags_for(new, S), "us-east-1") == new
    older = check_request(req(purpose="exports"), S, existing=True)   # made before: Purpose, no Scope
    tags = tags_for(older, S)
    assert tags["Purpose"] == "exports" and "Scope" not in tags
    assert request_from_tags(tags, "us-east-1") == older


def test_an_older_bucket_keeps_its_name_and_tags():
    older = req(purpose="exports")
    plan = build_plan(older, S, ACCOUNT, name="dev-sales-exports-old-name")
    assert plan.bucket == "dev-sales-exports-old-name" and "Scope" not in plan.expected["tags"]


def test_an_older_pattern_still_works_and_needs_its_purpose():
    s = from_dict({"name_pattern": "{environment}-{owner}-{purpose}-{account}-{region}"})
    assert build_plan(req(purpose="exports"), s, ACCOUNT).bucket == f"dev-ana-ruiz-exports-{ACCOUNT}-us-east-1"
    with pytest.raises(PlanRefused, match="purpose"):
        build_plan(req(), s, ACCOUNT)
    assert build_plan(req(), s, ACCOUNT, chosen_name="my-own-name").bucket == "my-own-name"


@pytest.mark.parametrize("pattern, words", [("{environment}-{region}-{code}", "{scope}"),
                                            ("{scope}-{environment}", "{code} or {account}")])
def test_the_pattern_needs_who_and_something_unique(pattern, words):
    with pytest.raises(SettingsError, match=words.replace("{", r"\{").replace("}", r"\}")):
        from_dict({"name_pattern": pattern})


def test_extra_tag_project_from_settings_does_not_clash():
    s = from_dict({"extra_tags": {"Project": "lab"}})
    personal = build_plan(req(), s, ACCOUNT, code="ab12")
    assert personal.expected["tags"]["Project"] == "lab"
    project = build_plan(req(scope="project", project="crm"), s, ACCOUNT, code="ab12")
    assert project.expected["tags"]["Project"] == "crm"
    back = request_from_tags(personal.expected["tags"], "us-east-1")
    assert build_plan(back, s, ACCOUNT, name=personal.bucket).expected == personal.expected


def test_plan_files_of_older_buckets_read_as_before():
    d = check_request(req(purpose="exports"), S, existing=True).to_dict()
    assert "scope" not in d and "project" not in d and "description" not in d
    assert BucketRequest.from_dict(json.loads(json.dumps(d))) == check_request(req(purpose="exports"), S, existing=True)


# ------------------------------------------------------------ the New bucket form and the command line

@pytest.fixture
def svc(tmp_path):
    from tidewater_s3.sample import Sample
    from tidewater_s3.web import BucketsTool, openapi_doc
    from tidewater_toolkit import serve
    sm = Sample(from_dict({}), folder=tmp_path / "state")
    tool = BucketsTool(sm.settings, sm.aws, sm.state)
    service = serve.Service(tool, open=True, tool_id=sm.settings.plugin_id, openapi_doc=openapi_doc())

    def call(method, path, body=None):
        status, doc = service.handle(method, path, {}, json.dumps(body).encode() if body is not None else b"")
        return status, json.loads(doc) if isinstance(doc, (bytes, str)) else doc
    yield call
    sm.close()


def plan(svc, **fields):
    base = {"owner": "ana-ruiz", "environment": "dev", "sensitivity": "internal", "retention": "short",
            "region": "us-east-1", "code": "q7w2"}
    return svc("POST", "/v1/plan", {"type": "s3_bucket", "action": "create", "fields": {**base, **fields}})


def console_fill(template, fields):
    import re
    return re.sub(r"{([a-z_]+)}", lambda m: str(fields.get(m.group(1), "")), template)


def test_form_suggestion_is_used_with_the_right_region_and_scope(svc):
    form = svc("GET", "/v1/forms/s3_bucket")[1]
    template = next(f for f in form["fields"] if f["key"] == "name")["suggest"]
    code = next(f for f in form["fields"] if f["key"] == "code")["default"]
    # Project: the console fills the name from the Project field.
    fields = {"scope": "project", "project": "crm", "environment": "dev", "code": code}
    status, doc = plan(svc, **fields, name=console_fill(template, fields))
    assert status == 200 and doc["plan"]["bucket"] == f"crm-dev-use1-{code}"
    # Personal, in another region: the name the console showed was for the default region; the plan fixes it.
    fields = {"scope": "personal", "project": "ana-ruiz", "environment": "dev", "code": code, "region": "eu-west-1"}
    status, doc = plan(svc, **fields, name=console_fill(template, fields))
    assert status == 200 and doc["plan"]["bucket"] == f"ana-ruiz-dev-euw1-{code}"
    tags = doc["plan"]["expected"]["tags"]
    assert tags["Scope"] == "personal" and "Project" not in tags


def test_a_typed_name_is_kept_and_description_is_optional(svc):
    status, doc = plan(svc, scope="project", project="crm", name="my-made-up-bucket-name", description="CRM exports")
    assert status == 200 and doc["plan"]["bucket"] == "my-made-up-bucket-name"
    assert doc["plan"]["expected"]["tags"]["Description"] == "CRM exports"
    status, doc = plan(svc, scope="project")
    assert status == 422 and "name the project" in doc["problems"]["project"]


def test_bucket_page_shows_who_it_is_for(svc):
    status, doc = plan(svc, scope="project", project="crm", description="CRM exports")
    assert svc("POST", "/v1/apply", {"plan": doc["plan"]})[1]["status"] == "done"
    facts = {f["label"]: f["value"] for f in svc("GET", "/v1/pages/buckets/crm-dev-use1-q7w2")[1]["facts"]}
    assert facts["For"] == "project crm" and facts["Description"] == "CRM exports" and "Purpose" not in facts


def run_cli(*argv):
    import io
    from conftest import FakeAws
    from tidewater_s3 import cli
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(list(argv), aws=FakeAws(), out=out, err=err)
    return code, out.getvalue()


NEW = ["new", "--owner", "ana-ruiz", "--environment", "dev", "--sensitivity", "internal", "--retention", "30",
       "--offline", "--json"]


def test_cli_project_personal_description_and_code():
    code, out = run_cli(*NEW, "--project", "crm", "--description", "CRM exports", "--code", "k3x9")
    doc = json.loads(out)
    assert code == 0 and doc["plan"]["bucket"] == "crm-dev-use1-k3x9"
    assert doc["plan"]["request"]["scope"] == "project" and doc["plan"]["request"]["project"] == "crm"
    code, out = run_cli(*NEW, "--personal", "--code", "k3x9")
    assert json.loads(out)["plan"]["bucket"] == "ana-ruiz-dev-use1-k3x9"
    code, out = run_cli(*NEW)   # neither: personal
    assert json.loads(out)["plan"]["request"]["scope"] == "personal"
    with pytest.raises(SystemExit):
        run_cli(*NEW, "--project", "crm", "--personal")


# ------------------------------------------------------------ the shared naming rule

from tidewater_toolkit import naming as SHARED  # noqa: E402
from tidewater_s3.recipe import name_pattern  # noqa: E402


def test_golden_names_unchanged_under_the_shared_rule():
    """Every sample bucket's name, made by S3's own recipe and by the toolkit's S3 adapter, is the same."""
    cases = [
        (req(scope="project", project="crm"), "us-east-1", "a7f3", "crm-dev-use1-a7f3"),
        (req(scope="personal", region="eu-west-1"), "eu-west-1", "zz99", "ana-ruiz-dev-euw1-zz99"),
        (req(scope="project", project="ledger", environment="prod", region="ap-southeast-2"), "ap-southeast-2", "f2a8",
         "ledger-prod-apse2-f2a8"),
    ]
    for r, region, code, name in cases:
        assert build_plan(r, S, ACCOUNT, code=code).bucket == name
        assert SHARED.S3.suggest(scope=r.scope, project=r.project, person=r.owner, environment=r.environment,
                                 region=region, code=code) == name


def test_no_naming_file_means_the_tools_own_pattern(no_shared_naming):
    assert not no_shared_naming.exists()
    assert name_pattern(S) == S.name_pattern == SHARED.S3.default_pattern
    older = from_dict({"name_pattern": "{environment}-{owner}-{purpose}-{account}-{region}"})
    assert name_pattern(older) == older.name_pattern


def test_the_shared_file_wins(no_shared_naming):
    SHARED.save_naming({"s3": "{scope}-{environment}-{code}"}, no_shared_naming)
    assert name_pattern(S) == "{scope}-{environment}-{code}"
    assert build_plan(req(scope="project", project="crm"), S, ACCOUNT, code="a7f3").bucket == "crm-dev-a7f3"


def test_a_naming_file_with_only_redshift_leaves_s3_alone(no_shared_naming):
    SHARED.save_naming({"redshift_schema": "{scope}_{environment}"}, no_shared_naming)
    assert build_plan(req(scope="project", project="crm"), S, ACCOUNT, code="a7f3").bucket == "crm-dev-use1-a7f3"


def test_a_naming_file_with_ec2_servers_in_it_does_not_stop_s3(no_shared_naming):
    """The toolkit before 0.9 refused the whole file for a table it did not know, so S3 made no plan."""
    servers = '[ec2_server]\npattern = "srv-{scope}-{environment}-{code}"\n'
    no_shared_naming.write_text(servers, encoding="utf-8")      # S3 not named: its own pattern
    assert build_plan(req(scope="project", project="crm"), S, ACCOUNT, code="a7f3").bucket == "crm-dev-use1-a7f3"
    no_shared_naming.write_text(servers + '\n[s3]\npattern = "{scope}-{environment}-{code}"\n', encoding="utf-8")
    assert build_plan(req(scope="project", project="crm"), S, ACCOUNT, code="a7f3").bucket == "crm-dev-a7f3"
    code, out = run_cli(*NEW, "--project", "crm")
    assert code == 0 and json.loads(out)["plan"]["bucket"].startswith("crm-dev-")


@pytest.mark.parametrize("own, name", [("", "crm-dev-use1-{code}"),     # S3 not named: its own pattern
                                       ('\n[s3]\npattern = "{scope}-{environment}-{code}"\n', "crm-dev-{code}")])
def test_a_naming_file_with_ec2_servers_in_it_does_not_stop_a_new_bucket(no_shared_naming, svc, own, name):
    """The toolkit before 0.8.4 refused the whole file for a table it did not know, so S3 made no plan."""
    no_shared_naming.write_text('[ec2_server]\npattern = "srv-{scope}-{environment}-{code}"\n' + own, encoding="utf-8")
    form = {f["key"]: f for f in svc("GET", "/v1/forms/s3_bucket")[1]["fields"]}
    fields = {"scope": "project", "project": "crm", "environment": "dev", "code": form["code"]["default"]}
    suggested = console_fill(form["name"]["suggest"], fields)
    assert suggested == name.format(code=fields["code"])
    status, doc = plan(svc, **fields, name=suggested)
    assert status == 200, doc
    assert doc["plan"]["bucket"] == suggested
    code, out = run_cli(*NEW, "--project", "crm", "--code", "k3x9")
    assert code == 0 and json.loads(out)["plan"]["bucket"] == name.format(code="k3x9")


def test_a_broken_naming_file_refuses_the_plan_in_plain_words(no_shared_naming):
    no_shared_naming.write_text('[s3]\npattern = "{scope}-{environment}"\n', encoding="utf-8")
    with pytest.raises(PlanRefused) as e:
        build_plan(req(scope="project", project="crm"), S, ACCOUNT, code="a7f3")
    assert "names stay apart" in e.value.problems["name"] and "Settings > Naming" in e.value.problems["name"]
    assert name_pattern(S, strict=False) == S.name_pattern   # forms still draw


def test_a_typed_name_is_still_allowed_with_a_shared_pattern(no_shared_naming):
    SHARED.save_naming({"s3": "{scope}-{environment}-{code}"}, no_shared_naming)
    plan = build_plan(req(scope="project", project="crm"), S, ACCOUNT, chosen_name="my-own-name-1", code="a7f3")
    assert plan.bucket == "my-own-name-1"
