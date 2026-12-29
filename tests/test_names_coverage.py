"""Bucket name suggestions and checks: scope, environment, the short
region, the random code, length and every refusal, on made-up settings and names. Offline; no AWS calls."""

from __future__ import annotations

import io
import json
import re

import pytest
from conftest import ACCOUNT, CODE, REAL_NEW_CODE, FakeAws
from tidewater_toolkit import naming as SHARED

from tidewater_s3 import cli
from tidewater_s3 import refusals as REFUSALS
from tidewater_s3.plan import ACCOUNT_PLACEHOLDER
from tidewater_s3.recipe import (CODE_CHARS, MAX_BUCKET_LEN, MAX_SLUG, MIN_SLUG, BucketRequest, PlanRefused,
                                 bucket_name, build_plan, chosen_name_problem, name_pattern, name_problem,
                                 region_short)
from tidewater_s3.settings import SettingsError, from_dict, pattern_hyphen_problem

S = from_dict({"regions": ["us-east-1", "eu-west-1", "*"]})

# Every commercial region AWS lists today and its short form in a name.
REGIONS = {
    "us-east-1": "use1", "us-east-2": "use2", "us-west-1": "usw1", "us-west-2": "usw2", "af-south-1": "afs1",
    "ap-east-1": "ape1", "ap-east-2": "ape2", "ap-south-1": "aps1", "ap-south-2": "aps2",
    "ap-southeast-1": "apse1", "ap-southeast-2": "apse2", "ap-southeast-3": "apse3", "ap-southeast-4": "apse4",
    "ap-southeast-5": "apse5", "ap-southeast-6": "apse6", "ap-southeast-7": "apse7", "ap-northeast-1": "apne1",
    "ap-northeast-2": "apne2", "ap-northeast-3": "apne3", "ca-central-1": "cac1", "ca-west-1": "caw1",
    "eu-central-1": "euc1", "eu-central-2": "euc2", "eu-west-1": "euw1", "eu-west-2": "euw2", "eu-west-3": "euw3",
    "eu-south-1": "eus1", "eu-south-2": "eus2", "eu-north-1": "eun1", "il-central-1": "ilc1",
    "me-south-1": "mes1", "me-central-1": "mec1", "mx-central-1": "mxc1", "sa-east-1": "sae1",
}


def req(**kw):
    base = dict(owner="ana-ruiz", purpose="", environment="dev", sensitivity="internal", retention_days=90,
                region="us-east-1")
    return BucketRequest(**{**base, **kw})


def refused(r, settings=S, **kw):
    with pytest.raises(PlanRefused) as e:
        build_plan(r, settings, ACCOUNT, **kw)
    return e.value.problems


# ------------------------------------------------------------ the short region


@pytest.mark.parametrize("region, short", sorted(REGIONS.items()))
def test_every_region_has_its_short_form_in_the_name(region, short):
    assert region_short(region) == short
    plan = build_plan(req(scope="project", project="crm", region=region), S, ACCOUNT, code="k3x9")
    assert plan.bucket == f"crm-dev-{short}-k3x9" and plan.region == region


def test_no_two_regions_share_a_short_form():
    assert len(set(REGIONS.values())) == len(REGIONS)


def test_odd_region_words_take_their_first_letter_and_short_text_is_kept_as_is():
    assert region_short("xx-upper-12") == "xxu12"           # a word the list does not know: its first letter
    assert region_short("ap-northwest-1") == "apnw1"
    assert region_short("local") == "local"                  # not a region shape: letters and digits only
    assert region_short("us_east") == "useast"


def test_a_name_uses_the_default_region_when_none_is_given():
    s = from_dict({"regions": ["eu-west-1", "us-east-1"]})
    plan = build_plan(req(scope="project", project="crm", region=""), s, ACCOUNT, code="k3x9")
    assert plan.bucket == "crm-dev-euw1-k3x9" and plan.region == "eu-west-1"


def test_a_region_out_of_service_is_refused_before_any_name_is_made():
    s = from_dict({"regions": ["us-east-1"]})
    problems = refused(req(scope="project", project="crm", region="eu-west-1"), s, code="k3x9")
    assert problems == {"region": "is not a region in service; pick us-east-1"}
    assert "cn-north-1 is in AWS China" in refused(req(region="cn-north-1"))["region"]
    assert "not an AWS region" in refused(req(region="nowhere"))["region"]


# ------------------------------------------------------------ the code


def test_the_code_given_is_the_code_in_the_name_and_a_new_one_otherwise():
    assert build_plan(req(scope="project", project="crm"), S, ACCOUNT, code="z9z9").bucket == "crm-dev-use1-z9z9"
    assert build_plan(req(scope="project", project="crm"), S, ACCOUNT).bucket == f"crm-dev-use1-{CODE}"


def test_real_codes_use_only_lowercase_letters_and_digits():
    codes = [REAL_NEW_CODE() for _ in range(200)]
    assert all(len(c) == 4 and set(c) <= set(CODE_CHARS) for c in codes)
    assert set("".join(codes)) & set("0123456789") and set("".join(codes)) & set("abcdefghijklmnopqrstuvwxyz")


@pytest.mark.parametrize("code", ["AB12", "ab1", "ab123", "ab-1", "ab 1", "ab_1", "éb12"])
def test_a_bad_code_is_refused(code):
    assert refused(req(scope="project", project="crm"), code=code) == {"code": "give 4 lowercase letters or digits"}


def test_a_pattern_with_the_account_and_no_code_uses_no_code():
    s = from_dict({"name_pattern": "{scope}-{environment}-{account}"})
    plan = build_plan(req(scope="project", project="crm"), s, ACCOUNT, code="k3x9")
    assert plan.bucket == f"crm-dev-{ACCOUNT}" and "k3x9" not in plan.bucket
    assert not any("random code" in n for n in plan.notes)


def test_the_plan_says_why_the_code_is_there():
    plan = build_plan(req(scope="project", project="crm"), S, ACCOUNT, code="k3x9")
    assert any("ends in a random code" in n for n in plan.notes)


# ------------------------------------------------------------ the scope


def test_project_scope_names_the_project_and_personal_the_short_name_or_owner():
    assert build_plan(req(scope="project", project="crm", short_name="dana"), S, ACCOUNT,
                      code="k3x9").bucket == "crm-dev-use1-k3x9"
    assert build_plan(req(scope="personal", project="crm", short_name="dana"), S, ACCOUNT,
                      code="k3x9").bucket == "dana-dev-use1-k3x9"
    assert build_plan(req(scope="personal"), S, ACCOUNT, code="k3x9").bucket == "ana-ruiz-dev-use1-k3x9"
    assert build_plan(req(), S, ACCOUNT, code="k3x9").bucket == "ana-ruiz-dev-use1-k3x9"   # says nothing: personal


@pytest.mark.parametrize("project", ["c", "a" * (MAX_SLUG + 1), "Crm", "9crm", "crm-", "-crm", "cr--m", "cr_m", "cr m"])
def test_a_project_name_that_cannot_start_a_bucket_name_is_refused(project):
    words = refused(req(scope="project", project=project), code="k3x9")["project"]
    assert words == f"use {MIN_SLUG} to {MAX_SLUG} lowercase letters, digits and single hyphens, starting with a letter"


def test_a_short_name_is_checked_like_a_project():
    assert "lowercase letters" in refused(req(scope="personal", short_name="Ana Ruiz"), code="k3x9")["project"]


def test_a_project_bucket_with_no_project_and_an_unknown_scope_are_refused():
    assert refused(req(scope="project"), code="k3x9") == {
        "project": "Please name the project, like crm (it starts the bucket's name)."}
    assert refused(req(scope="team", project="crm"), code="k3x9")["scope"] == "pick Project or Personal"


def test_no_owner_is_asked_for_in_plain_words():
    assert refused(req(owner="", scope="project", project="crm"))["owner"] == (
        "Please pick an Owner (who is responsible for this bucket).")


@pytest.mark.parametrize("scope", ["sthree", "amzn"])
def test_a_scope_that_makes_a_name_s3_keeps_for_itself_is_refused(scope):
    s = from_dict({"name_pattern": "{scope}-{code}"}) if scope == "sthree" else from_dict(
        {"name_pattern": "{scope}-s3-demo-{code}"})
    assert refused(req(scope="project", project=scope), s, code="k3x9") == {
        "name": "the bucket name starts or ends with text S3 keeps for itself. Pick another name."}


def test_short_text_that_only_looks_reserved_is_allowed():
    assert build_plan(req(scope="project", project="xn"), S, ACCOUNT, code="k3x9").bucket == "xn-dev-use1-k3x9"


# ------------------------------------------------------------ the environment


def test_the_environment_is_one_of_the_settings_list_and_goes_in_the_name():
    s = from_dict({"environments": ["sandbox", "live"]})
    assert build_plan(req(scope="project", project="crm", environment="live"), s, ACCOUNT,
                      code="k3x9").bucket == "crm-live-use1-k3x9"
    assert refused(req(scope="project", project="crm", environment="dev"), s, code="k3x9") == {
        "environment": "pick one of sandbox, live"}


@pytest.mark.parametrize("env", ["Dev", "qa_1", "", "pre prod", "1dev"])
def test_an_environment_that_cannot_go_in_a_name_is_refused_in_the_settings(env):
    with pytest.raises(SettingsError):
        from_dict({"environments": ["dev", env]})


# ------------------------------------------------------------ length


@pytest.mark.parametrize("env", S.environments)
@pytest.mark.parametrize("region", sorted(REGIONS))
def test_the_longest_project_with_the_default_pattern_always_fits(env, region):
    plan = build_plan(req(scope="project", project="a" * MAX_SLUG, environment=env, region=region), S, ACCOUNT,
                      code="k3x9")
    assert len(plan.bucket) <= MAX_BUCKET_LEN and chosen_name_problem(plan.bucket) is None
    assert SHARED.S3.problem(plan.bucket) is None


def test_the_shortest_names_are_fine():
    s = from_dict({"name_pattern": "{scope}{code}"})
    assert build_plan(req(scope="project", project="ab"), s, ACCOUNT, code="k3x9").bucket == "abk3x9"


def test_a_name_over_the_limit_says_by_how_much():
    s = from_dict({"name_pattern": "{project}-{owner}-{environment}-{region}-{code}",
                   "regions": ["us-east-1", "ap-southeast-2"]})
    # 20 + 1 + 20 + 1 + 3 + 1 + 14 + 1 + 4 = 65: two over
    words = refused(req(scope="project", project="p" * 20, owner="o" * 20, environment="dev",
                        region="ap-southeast-2"), s, code="k3x9")["name"]
    assert words == ("the bucket name would be 2 characters over S3's 63-character limit; use a shorter project or "
                     "owner name")
    words = refused(req(scope="project", project="p" * 19, owner="o" * 20, environment="dev",
                        region="ap-southeast-2"), s, code="k3x9")["name"]
    assert "would be 1 character over" in words
    assert len(build_plan(req(scope="project", project="p" * 18, owner="o" * 20, environment="dev",
                              region="ap-southeast-2"), s, ACCOUNT, code="k3x9").bucket) == 63


def test_with_no_account_yet_a_name_is_measured_at_twelve_digits():
    # 20 + 1 + 20 + 1 + 3 + 1 + 12 + 1 + 4 = 63 fits; one more character in the project does not
    s = from_dict({"name_pattern": "{project}-{owner}-{environment}-{account}-{code}"})
    plan = build_plan(req(scope="project", project="p" * 20, owner="o" * 20), s, None, code="k3x9")
    assert ACCOUNT_PLACEHOLDER in plan.bucket and len(plan.bucket.replace(ACCOUNT_PLACEHOLDER, "0" * 12)) == 63
    with pytest.raises(PlanRefused) as e:
        build_plan(req(scope="project", project="p" * 20, owner="o" * 20, environment="prod"), s, None, code="k3x9")
    assert "1 character over" in e.value.problems["name"]


def test_account_regional_names_count_their_suffix():
    s = from_dict({"regions": ["us-east-1", "ap-southeast-2"], "account_regional_names": True})
    plan = build_plan(req(scope="project", project="crm"), s, ACCOUNT, code="k3x9")
    assert plan.bucket == f"crm-dev-use1-k3x9-{ACCOUNT}-us-east-1-an"
    words = refused(req(scope="project", project="p" * 20, region="ap-southeast-2"), s, code="k3x9")["name"]
    # 20 + 4 (-dev) + 6 (-apse2) + 5 (-k3x9) + 13 (-account) + 15 (-ap-southeast-2) + 3 (-an) = 66
    assert "3 characters over" in words


@pytest.mark.parametrize("name, words", [
    ("ab", "a bucket name is 3 to 63 characters"),
    ("a" * 64, "a bucket name is 3 to 63 characters"),
    ("My-bucket", "use lowercase letters, digits and hyphens, starting and ending with a letter or digit"),
    ("-bucket", "use lowercase letters, digits and hyphens, starting and ending with a letter or digit"),
    ("bucket-", "use lowercase letters, digits and hyphens, starting and ending with a letter or digit"),
    ("my.bucket", "use lowercase letters, digits and hyphens, starting and ending with a letter or digit"),
    ("my--bucket", "no two hyphens in a row"),
    ("sthree-bucket", "the name starts or ends with text S3 keeps for itself"),
    ("amzn-s3-demo-x", "the name starts or ends with text S3 keeps for itself"),
    ("bucket-s3alias", "the name starts or ends with text S3 keeps for itself"),
])
def test_a_typed_name_s3_would_refuse_is_refused_in_plain_words(name, words):
    assert refused(req(scope="project", project="crm"), chosen_name=name, code="k3x9") == {"name": REFUSALS.plain(words)}


def test_a_typed_name_at_the_limits_is_kept():
    for name in ("abc", "a" * 63):
        assert build_plan(req(scope="project", project="crm"), S, ACCOUNT, chosen_name=name).bucket == name


def test_name_problem_and_the_shared_adapter_agree_on_suggested_names():
    for name in ("crm-dev-use1-k3x9", "a" * 63, "a" * 64, "Crm-dev", "crm--dev", "sthree-x", "x-s3alias", "ab"):
        assert (name_problem(name, True) is None) == (SHARED.S3.problem(name) is None), name


# ------------------------------------------------------------ reserved names and the pattern


def test_a_reserved_name_is_refused_suggested_or_typed():
    s = from_dict({"reserved_names": ["crm-dev-use1-k3x9", "my-kept-name"]})
    assert refused(req(scope="project", project="crm"), s, code="k3x9") == {
        "name": "that name is reserved in the settings; type another name"}
    assert refused(req(scope="project", project="crm"), s, chosen_name="my-kept-name") == {
        "name": "that name is kept back in the settings; pick another"}


@pytest.mark.parametrize("pattern", ["{scope}--{code}", "-{scope}-{code}", "{scope}-{code}-",
                                     "{scope}-{environment}---{code}"])
def test_a_pattern_that_could_never_make_a_name_is_refused_in_the_settings(pattern):
    with pytest.raises(SettingsError) as e:
        from_dict({"name_pattern": pattern})
    assert "hyphen" in str(e.value) and "every name made from it would be refused" in str(e.value)
    assert pattern_hyphen_problem(pattern)


@pytest.mark.parametrize("pattern", ["{scope}{environment}{code}", "x{scope}-{code}", "{scope}-{region}-{code}"])
def test_patterns_without_stray_hyphens_are_fine(pattern):
    assert pattern_hyphen_problem(pattern) is None
    from_dict({"name_pattern": pattern})


def test_a_shared_pattern_that_could_never_make_a_name_refuses_plans_and_forms_still_draw(no_shared_naming):
    SHARED.save_naming({"s3": "{scope}--{environment}-{code}"}, no_shared_naming)   # the shared rule lets it in
    problems = refused(req(scope="project", project="crm"), code="k3x9")
    assert "hold two in a row" in problems["name"] and "Settings > Naming" in problems["name"]
    assert name_pattern(S, strict=False) == S.name_pattern
    # A typed name still works (the pattern only makes suggestions).
    assert build_plan(req(scope="project", project="crm"), S, ACCOUNT, chosen_name="my-own-name-1").bucket == (
        "my-own-name-1")


def test_a_pattern_field_the_request_leaves_empty_is_named():
    s = from_dict({"name_pattern": "{environment}-{owner}-{purpose}-{account}-{region}"})
    with pytest.raises(PlanRefused) as e:
        bucket_name(req(), s, ACCOUNT)
    assert e.value.problems == {"name": "the settings' name_pattern uses {purpose}: give a Purpose word (--purpose), "
                                        "or type a name yourself"}
    s = from_dict({"name_pattern": "{project}-{code}"})
    with pytest.raises(PlanRefused) as e:
        bucket_name(req(scope="personal"), s, ACCOUNT)
    assert "give a project (--project)" in e.value.problems["name"]


def test_the_suggestion_matches_the_shared_adapter_for_every_region_and_scope():
    for region, short in REGIONS.items():
        for scope, who in (("project", "ledger"), ("personal", "dana-kowal")):
            r = req(scope=scope, project=who if scope == "project" else "",
                    short_name=who if scope == "personal" else "", region=region, environment="prod")
            name = build_plan(r, from_dict({"regions": [region]}), ACCOUNT, code="f2a8").bucket
            assert name == f"{who}-prod-{short}-f2a8"
            assert SHARED.S3.suggest(scope=scope, project=who, person=who, environment="prod", region=region,
                                     code="f2a8") == name


# ------------------------------------------------------------ the CLI and the New bucket form


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(list(argv), aws=FakeAws(), out=out, err=err)
    return code, out.getvalue() + err.getvalue()


NEW = ["new", "--owner", "ana-ruiz", "--environment", "dev", "--sensitivity", "internal", "--retention", "30",
       "--offline"]


def test_cli_names_in_the_region_and_says_how_to_keep_the_code():
    code, out = run(*NEW, "--project", "crm", "--json")
    assert code == 0 and json.loads(out)["plan"]["bucket"] == f"crm-dev-use1-{CODE}"
    code, out = run(*NEW, "--project", "crm", "--region", "eu-west-1", "--json")   # the default settings: one region
    assert code == 1 and json.loads(out)["problems"] == {"region": "is not a region in service; pick us-east-1"}
    code, out = run(*NEW, "--project", "crm")
    assert code == 0 and f"add --code {CODE} with --apply" in out
    code, out = run(*NEW, "--project", "crm", "--code", "k3x9")
    assert code == 0 and "crm-dev-use1-k3x9" in out and "is new each run" not in out


@pytest.mark.parametrize("extra, words", [
    (["--project", "crm", "--code", "K3X9"], "give 4 lowercase letters or digits"),
    (["--project", "Crm"], "lowercase letters"),
    (["--project", "crm", "--name", "my--bucket"], "no two hyphens in a row"),
    (["--project", "crm", "--region", "mars-east-1"], "not an AWS region"),
])
def test_cli_refuses_bad_names_in_plain_words(extra, words):
    code, out = run(*NEW, *extra)
    assert code != 0 and words in out


@pytest.fixture
def svc(tmp_path):
    from tidewater_toolkit import serve

    from tidewater_s3.sample import Sample
    from tidewater_s3.web import BucketsTool, openapi_doc
    sm = Sample(from_dict({}), folder=tmp_path / "state")
    tool = BucketsTool(sm.settings, sm.aws, sm.state)
    service = serve.Service(tool, open=True, tool_id=sm.settings.plugin_id, openapi_doc=openapi_doc())

    def call(method, path, body=None):
        status, doc = service.handle(method, path, {}, json.dumps(body).encode() if body is not None else b"")
        return status, json.loads(doc) if isinstance(doc, (bytes, str)) else doc
    yield call
    sm.close()


def form_parts(svc):
    form = svc("GET", "/v1/forms/s3_bucket")[1]
    fields = {f["key"]: f for f in form["fields"]}
    return fields["name"]["suggest"], fields["code"]["default"], fields["name"]


def fill(template, fields):
    return re.sub(r"{([a-z_]+)}", lambda m: str(fields.get(m.group(1), "")), template)


def plan(svc, **fields):
    base = {"owner": "ana-ruiz", "environment": "dev", "sensitivity": "internal", "retention": "short",
            "region": "us-east-1"}
    return svc("POST", "/v1/plan", {"type": "s3_bucket", "action": "create", "fields": {**base, **fields}})


def test_the_form_template_holds_the_default_region_and_code_and_leaves_the_rest_to_the_console(svc):
    template, code, field = form_parts(svc)
    assert template == f"{{project}}-{{environment}}-use1-{code}" and re.fullmatch(r"[a-z0-9]{4}", code)
    assert re.fullmatch(field["pattern"], fill(template, {"project": "crm", "environment": "prod"}))


def test_an_untouched_name_follows_environment_region_and_scope(svc):
    template, code, _ = form_parts(svc)
    assert fill(template, {"project": "crm", "environment": "dev"}) == f"crm-dev-use1-{code}"
    # The person changed the environment and region after the console filled the name.
    fields = {"scope": "project", "project": "crm", "environment": "prod", "region": "eu-west-1", "code": code}
    status, doc = plan(svc, **fields, name=fill(template, fields))
    assert status == 200 and doc["plan"]["bucket"] == f"crm-prod-euw1-{code}"
    # The person typed over it: the typed name is kept, with a note naming the suggestion.
    status, doc = plan(svc, scope="project", project="crm", code=code, name="crm-exports-2027")
    assert status == 200 and doc["plan"]["bucket"] == "crm-exports-2027"
    assert any(f"the suggested one was crm-dev-use1-{code}" in n for n in doc["plan"]["notes"])


def test_a_bad_code_from_the_form_is_not_used(svc):
    status, doc = plan(svc, scope="project", project="crm", code="K3X9")
    assert status == 200 and doc["plan"]["bucket"] == f"crm-dev-use1-{CODE}"


def test_the_form_refuses_a_bad_typed_name_and_a_bad_short_name_on_their_fields(svc):
    status, doc = plan(svc, scope="project", project="crm", name="My Bucket")
    assert status == 422 and "Use 3 to 63 lower-case letters" in doc["problems"]["name"]
    status, doc = plan(svc, scope="personal", project="Ana Ruiz")
    assert status == 422 and "Use lower-case letters" in doc["problems"]["project"]
