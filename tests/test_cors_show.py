"""`tw-s3 cors NAME` with no choice shows the bucket's CORS rules and plans nothing.

Offline, on the made-up account of sample mode: no rules, the tool's own rule, rules made by hand with wildcards,
many rules (none cut), --json, and that nothing is written or planned.
"""

import io
import json

import pytest

from tidewater_s3 import cli
from tidewater_s3.cors import RISKS_END, RULE_ID, cors_risks, cors_warning, describe_cors, rule, show_doc, show_text
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings

B = "crm-prod-use1-k3x9"
APP = "https://app.example.com"


@pytest.fixture
def sm(tmp_path):
    s = Sample(Settings(), folder=tmp_path / "state")
    yield s
    s.close()


def put(sm, *rules):
    region = sm.aws.world.buckets[B]["region"]
    if rules:
        sm.aws.s3(region).put_bucket_cors(Bucket=B, CORSConfiguration={"CORSRules": list(rules)})
    else:
        sm.aws.s3(region).delete_bucket_cors(Bucket=B)


def show(sm, *argv, bucket=B):
    out, err = io.StringIO(), io.StringIO()
    old = cli.LAST_GOOD.load
    cli.LAST_GOOD.load = lambda path=None, **k: (sm.settings, "", [])
    try:
        code = cli.main(["cors", bucket, *argv], aws=sm.aws, out=out, err=err)
    finally:
        cli.LAST_GOOD.load = old
    return code, out.getvalue(), err.getvalue()


def hand(*origins, methods=("GET",), **more):
    return {"AllowedOrigins": list(origins), "AllowedMethods": list(methods), **more}


def test_no_rules_says_off(sm):
    put(sm)
    code, out, err = show(sm)
    assert code == 0 and not err
    assert out.startswith(f"{B} (us-east-1): CORS is off") and "plan" not in out.lower()
    code, out, _ = show(sm, "--json")
    assert code == 0 and json.loads(out) == {"bucket": B, "region": "us-east-1", "cors_rules": [], "words": "off",
                                            "warning": "", "risks": []}


def test_the_tools_own_rule(sm):
    assert show(sm, "read-upload", APP, "--apply")[0] == 0
    code, out, err = show(sm)
    assert code == 0 and not err
    assert f"{B} (us-east-1): 1 CORS rule\n" in out
    assert f"Rule 1 {RULE_ID} (made by this tool)" in out
    assert "Methods: GET, PUT, HEAD" in out and f"Websites: {APP}" in out
    assert "Headers a website may send: Authorization, Content-Type, Content-MD5, x-amz-*" in out
    assert "Headers a website may read: ETag" in out and "Browsers keep the answer for 3600 seconds" in out
    assert "Wildcard" not in out and "Too wide" not in out
    assert out.rstrip().endswith("Nothing was planned or changed.")
    doc = json.loads(show(sm, "--json")[1])
    assert doc["cors_rules"] == [rule([APP], "read-upload", 3600)] and doc["words"] == f"read-upload from {APP}"
    assert "plan" not in doc and "status" not in doc


def test_rules_made_by_hand_are_shown_whole_with_what_is_too_wide(sm):
    rules = [hand("*", methods=("GET", "DELETE"), AllowedHeaders=["*"]),
             hand("https://*.example.com", "https://a.example", methods=("POST",), ID="by-hand", MaxAgeSeconds=0)]
    put(sm, *rules)
    code, out, _ = show(sm)
    assert code == 0
    assert "2 CORS rules" in out and "Rule 1 (not made by this tool)" in out and "Rule 2 by-hand (not made by this tool)" in out
    assert "Methods: GET, DELETE" in out and "Websites: * (any website)" in out
    assert "Websites: 2\n      https://*.example.com (any website under example.com)\n      https://a.example\n" in out
    assert "Browsers keep the answer for 0 seconds" in out
    assert cors_warning(rules) in out
    risks = cors_risks(rules, sm.settings)
    assert risks and all(f"Too wide: {r}" in out for r in risks) and RISKS_END in out
    doc = json.loads(show(sm, "--json")[1])
    assert doc["cors_rules"] == rules and doc["risks"] == risks and doc["warning"] == cors_warning(rules)
    assert doc["words"] == describe_cors(rules)


def test_the_tools_rule_changed_by_hand_is_said(sm):
    changed = rule([APP], "read", 3600) | {"AllowedMethods": ["GET", "HEAD", "DELETE"]}
    put(sm, changed)
    assert f"Rule 1 {RULE_ID} (changed by hand)" in show(sm)[1]


def test_many_rules_and_websites_are_not_cut(sm):
    rules = [hand(*[f"https://w{w}.r{r}.example" for w in range(30)], ID=f"r{r}") for r in range(100)]
    put(sm, *rules)
    code, out, _ = show(sm)
    assert code == 0 and "100 CORS rules" in out and "more" not in out
    assert out.count("  Rule ") == 100 and out.count("https://") == 3000 and "Websites: 30" in out
    assert json.loads(show(sm, "--json")[1])["cors_rules"] == rules


def test_showing_changes_and_plans_nothing(sm, tmp_path):
    rules = [hand("*", methods=("PUT",))]
    put(sm, *rules)
    before = json.dumps(sm.aws.world.buckets[B]["config"], sort_keys=True, default=str)
    for argv in ([], ["--json"], ["--details"]):
        assert show(sm, *argv)[0] == 0
    assert json.dumps(sm.aws.world.buckets[B]["config"], sort_keys=True, default=str) == before


@pytest.mark.parametrize("argv", [["--apply"], ["--plan-file", "p.json"], ["--confirm", B]])
def test_a_change_without_a_choice_is_refused_before_any_read(sm, argv, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    put(sm, hand("*"))
    code, out, err = show(sm, *argv)
    assert code == 1 and "say what to plan" in out + err and "read|upload|read-upload|off" in out + err
    assert not (tmp_path / "p.json").exists()
    assert sm.aws.world.buckets[B]["config"]["cors"]["CORSRules"] == [hand("*")]


def test_a_website_without_a_choice_is_wrong_usage(sm):
    with pytest.raises(SystemExit) as stopped:
        show(sm, APP)
    assert stopped.value.code == 2


def test_a_bucket_that_is_not_there_is_refused_plainly(sm):
    code, out, err = show(sm, bucket="no-such-bucket-here")
    assert code == 1 and (out + err).startswith("Refused: bucket: there is no bucket of this name")


def test_a_bucket_made_some_other_way_is_shown_too(sm):
    code, out, _ = show(sm, bucket="old-website-backup-2019")       # a plan is refused there; reading is not
    assert code == 0 and out.startswith("old-website-backup-2019 (")
    assert show(sm, "read", APP, bucket="old-website-backup-2019")[0] == 1


def test_a_plan_still_plans(sm):
    code, out, _ = show(sm, "read", APP, "--json")
    assert code == 0 and json.loads(out)["plan"]["request"] == {"shape": "read", "origins": [APP]}


def test_odd_values_read_back_do_not_stop_the_view():
    rules = [{"AllowedOrigins": [], "AllowedMethods": ["PATCH"], "AllowedHeaders": [""]}, {}]
    text = show_text(show_doc(B, "us-east-1", rules, Settings()))
    assert "Websites: none" in text and "Methods: PATCH" in text and "Methods: none" in text and "(empty)" in text
    assert "S3 does not take PATCH as a method" in text
