"""Choosing a bucket you already have: the list, the reason pages, the form, the Check page and what is said after. Made-up data."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from test_as_found import NAME, OUT, PUBLIC, shop  # noqa: F401
from test_who_may_change import ADMIN, VIEWER, ask, svc  # noqa: F401
from tidewater_s3 import choose as C
from tidewater_s3 import unmanaged as U
from tidewater_s3.mark import setup_marks
from tidewater_s3.web import UNKNOWN_ROLE

PLAIN = "old-website-backup-2019"
FORM = f"/v1/forms/{C.FORM}?bucket={PLAIN}"
ANSWERS = {"owner": "alex-rivera", "project": "web-shop", "environment": "prod", "personal": "personal"}


def got(answer):
    status, doc = answer[:2]
    assert status == 200, doc
    return json.loads(json.dumps(doc))


def planned(svc, **fields):  # noqa: F811
    return got(ask(svc, ADMIN, "POST", "/v1/plan", {"type": "s3_bucket", "action": "adopt", "bucket": PLAIN,
                                                     "fields": {**ANSWERS, **fields}}))


def rows(svc, query=""):  # noqa: F811
    return {r["key"]: r for r in got(ask(svc, ADMIN, "GET", C.PAGE + query))["rows"]}


def test_the_list_says_why_a_bucket_cannot_be_managed_and_leaves_out_tidewaters_own(svc):  # noqa: F811
    page = got(ask(svc, ADMIN, "GET", C.PAGE))
    found = rows(svc)
    assert page["title"] == "Which bucket?" and page["line"] == "Choosing one changes nothing yet."
    assert {n: r.get("line") for n, r in found.items()} == {
        PLAIN: None, "cf-templates-made-up-us-east-1": "Another tool manages it: terraform",
        "hr-letters": "Tidewater doesn't have permission", "photos-hong-kong": "Its region is turned off",
        "partner-uploads": "It has old access tags from Tidewater"}
    assert found[PLAIN]["action"]["form"] == FORM and found["hr-letters"]["status"] == "us-east-1, made in April 2021"
    kept = svc.tool.state.last_check()["result"]["unmanaged"]
    logs = U.log_buckets(kept, setup_marks(svc.tool.s))
    assert logs and not logs & set(found) and page["paged"]["total"] == len(kept) - len(logs)


def test_the_list_goes_on_and_back_and_searches(svc):  # noqa: F811
    svc.tool.state.keep_unmanaged(U.row("zz-last", "eu-west-1", None, U.NONE))
    first = got(ask(svc, ADMIN, "GET", C.PAGE))
    assert len(first["rows"]) == U.FIRST and (first["paged"]["from"], first["paged"]["to"]) == (1, 5) and "previous" not in first["paged"]
    then = got(ask(svc, ADMIN, "GET", first["paged"]["next"]))
    assert [r["key"] for r in then["rows"]] == ["zz-last"] and then["rows"][0]["status"] == "eu-west-1"
    assert (then["paged"]["from"], then["paged"]["to"]) == (6, 6) and "next" not in then["paged"] and then["paged"]["previous"] == C.PAGE
    assert set(rows(svc, "?q=hong")) == {"photos-hong-kong"}
    assert got(ask(svc, ADMIN, "GET", C.PAGE + "?q=nope"))["empty"] == 'No bucket has "nope" in its name or region.'


@pytest.mark.parametrize("mode", [C.ONLY_TAGS, C.SETTINGS_TOO])
def test_a_personal_bucket_needs_no_project_where_project_is_a_required_tag(svc, mode):  # noqa: F811
    """"Personal: just for you" was refused with "Please fill in Project"."""
    svc.tool.s = replace(svc.tool.s, required_tags=("Project",))
    fields = {"mode": mode, "project": ANSWERS["personal"], **({"retention": "never"} if mode == C.SETTINGS_TOO else {})}
    assert planned(svc, **fields)["bucket"] == PLAIN


@pytest.mark.parametrize("name, title", [
    ("cf-templates-made-up-us-east-1", "Another tool manages this bucket"), ("hr-letters", "Tidewater doesn't have permission"),
    ("photos-hong-kong", "This bucket's region is turned off"), ("partner-uploads", "This bucket has old access tags from Tidewater")])
def test_each_reason_has_its_page(svc, name, title):  # noqa: F811
    for again in ("", "?again=1"):
        page = got(ask(svc, ADMIN, "GET", f"{C.PAGE}/{name}{again}"))
        assert (page["title"], page["status"], page["actions"]) == (title, title, []) and page["facts"][-1]["value"] == "Nothing was changed."
        assert [x["label"] for x in page["links"]] == ["Look again", "Choose another bucket"]


def test_look_again_finds_the_other_tools_tag_gone(svc):  # noqa: F811
    name = "cf-templates-made-up-us-east-1"
    svc.tool.aws.world.buckets[name]["config"]["tagging"] = {"TagSet": []}
    assert got(ask(svc, ADMIN, "GET", f"{C.PAGE}/{name}"))["title"] == "Another tool manages this bucket"      # as kept
    assert got(ask(svc, ADMIN, "GET", f"{C.PAGE}/{name}?again=1"))["actions"][0]["label"] == "Continue"
    assert "line" not in rows(svc)[name]


def test_who_may_only_look_gets_no_way_in(svc):  # noqa: F811
    for path in (C.PAGE, f"{C.PAGE}/{PLAIN}", FORM):
        status, doc = ask(svc, VIEWER, "GET", path)[:2]
        assert status == 403 and UNKNOWN_ROLE in json.dumps(doc)
    assert got(ask(svc, ADMIN, "GET", "/v1/pages/buckets"))["links"] == [C.link()]


def test_no_way_to_choose_where_no_bucket_can_be_chosen(svc):  # noqa: F811
    state = svc.tool.state
    last = state.last_check()["result"]
    state.save_check({**last, "buckets": [], "unmanaged": [r for r in last["unmanaged"] if r["reason"] != U.NONE]})
    page = got(ask(svc, ADMIN, "GET", "/v1/pages/buckets"))
    assert "links" not in page and "choose buckets you already have" not in json.dumps(page)


def test_with_nothing_managed_one_box_says_how_to_start_and_goes_away_with_the_first_bucket(svc):  # noqa: F811
    state = svc.tool.state
    for b in list(state.last_check()["result"]["buckets"]):
        state.refresh(b["bucket"], None)
    page = got(ask(svc, ADMIN, "GET", "/v1/pages/buckets"))
    assert page["empty"] == "Tidewater doesn't manage any buckets yet"
    assert page["empty_next"] == {"text": "Make one with New bucket, or choose buckets you already have in Settings > Amazon S3.",
                                  "link": "Settings > Amazon S3"}
    assert [a["label"] for a in page["actions"]] == ["New bucket"] and "links" not in page
    assert "not managed by Tidewater yet" not in json.dumps(page) and "Choose a bucket" not in json.dumps(page)
    # The first one is managed: at once, with no check in between, only the list is left.
    plan = planned(svc, mode="tags", retention="30")
    assert got(ask(svc, ADMIN, "POST", "/v1/apply", {"plan": plan["plan"]}))["status"] == "done"
    page = got(ask(svc, ADMIN, "GET", "/v1/pages/buckets"))
    assert [r["key"] for r in page["rows"]] == [PLAIN] and "empty_next" not in page


def test_the_form_starts_from_the_buckets_own_tags(svc):  # noqa: F811
    svc.tool.aws.world.buckets[PLAIN]["config"]["tagging"] = {"TagSet": [
        {"Key": k, "Value": v} for k, v in {"env": "prod", "Project": "web-shop", "Owner": "data-team", "Team": "web"}.items()]}
    form = got(ask(svc, ADMIN, "GET", FORM))
    f = {x["key"]: x for x in form["fields"]}
    assert form["title"] == "Manage a bucket you already have" and PLAIN in form["promise"]["line"]
    assert (f["environment"]["default"], f["environment"]["help"]) == ("prod", "From its env tag.")
    assert (f["project"]["default"], f["owner"]["default"]) == ("web-shop", "data-team")
    assert "Tags it has now stay as they are: " in f["tags"]["hint"] and "Team" in f["tags"]["hint"] and "Project" not in f["tags"]["hint"].split("stay as")[1]
    assert [c["label"] for c in f["mode"]["choices"]] == ["Only its tags", "Its settings too"] and f["mode"]["default"] == "tags"
    assert f["retention"]["only_when"] == {"field": "mode", "values": ["settings"]}
    svc.tool.aws.world.buckets[PLAIN]["config"]["tagging"] = {"TagSet": [{"Key": "Environment", "Value": "Production"}]}
    env = next(x for x in got(ask(svc, ADMIN, "GET", FORM))["fields"] if x["key"] == "environment")
    assert "default" not in env and env["help"] == "Its tag says Production, which is not on your list."


@pytest.mark.parametrize("mode", [C.ONLY_TAGS, C.SETTINGS_TOO])
def test_the_form_keeps_an_owner_and_project_the_bucket_has_though_nobody_may_pick_them(svc, mode):  # noqa: F811
    svc.tool.aws.world.buckets[PLAIN]["config"]["tagging"] = {"TagSet": [
        {"Key": k, "Value": v} for k, v in {"Owner": "Data team", "Project": "Example project"}.items()]}
    f = {x["key"]: x for x in got(ask(svc, ADMIN, "GET", FORM))["fields"]}
    for field, value in (("owner", "Data team"), ("project", "Example project")):
        assert f[field]["default"] == value and {"value": value, "label": value} in f[field]["choices"]
    fields = {"mode": mode, "owner": "Data team", "project": "Example project", **({"retention": "never"} if mode == C.SETTINGS_TOO else {})}
    tags = planned(svc, **fields)["plan"]["expected"]["tags"]
    assert (tags["Owner"], tags["Project"]) == ("Data team", "Example project")
    for field in ("owner", "project"):         # another one like it is a new pick
        status, doc = ask(svc, ADMIN, "POST", "/v1/plan", {"type": "s3_bucket", "action": "adopt", "bucket": PLAIN,
                                                            "fields": {**ANSWERS, **fields, field: "Other team"}})[:2]
        assert status == 422 and field in json.dumps(doc)


def test_only_its_tags_from_the_form_to_done_and_back(svc):  # noqa: F811
    plan = planned(svc, mode="tags", retention="30")
    assert [c["operation"] for c in plan["plan"]["calls"]] == ["PutBucketTagging"]
    assert (plan["title"], plan["confirm_label"], plan["cost"]) == ("Check before Tidewater manages it", "Manage bucket",
                                                                    "This costs nothing extra.")
    assert plan["confirm_name"] is None and "Only the bucket's tags change." in plan["lead"]
    after = plan["plan"]["expected"]["tags"]
    assert (after["Project"], after["Scope"], after["RetentionDays"]) == ("web-shop", "project", "never") and "TwAsFound" in after
    result = got(ask(svc, ADMIN, "POST", "/v1/apply", {"plan": plan["plan"]}))
    assert result["status"] == "done" and result["message"] == result["result"]["message"] and result["message"].startswith(
        "Tidewater now manages this bucket. Its tags are saved. Nothing else changed.")
    assert PLAIN not in rows(svc)
    stop = got(ask(svc, ADMIN, "POST", "/v1/plan", {"type": "s3_bucket", "action": "stop-managing", "bucket": PLAIN}))
    assert stop["title"] == "Stop managing this bucket?" and stop["lead"] not in stop["good_to_know"]
    result = got(ask(svc, ADMIN, "POST", "/v1/apply", {"plan": stop["plan"]}))
    assert result["message"] == "Tidewater no longer manages this bucket. The bucket and its files are still in AWS."
    assert rows(svc)[PLAIN]["action"]["label"] == "Continue"        # at once, not after the next check


def test_its_settings_too_says_each_thing_that_happens(svc):  # noqa: F811
    plan = planned(svc, mode="settings", retention="30")
    said, ops = plan["good_to_know"], {c["operation"] for c in plan["plan"]["calls"]}
    for op, start in {"PutPublicAccessBlock": "Public access is blocked.", "PutBucketVersioning": "Old copies are kept for ",
                      "PutBucketEncryption": "New files are encrypted", "PutBucketLogging": "A log of who opens files",
                      "PutBucketOwnershipControls": "Old-style permissions (ACLs) are switched off.",
                      "PutBucketPolicy": "Only secure connections (HTTPS) work."}.items():
        assert any(x.startswith(start) for x in said) == (op in ops), op
    assert any(x.startswith("Files are deleted after 30 days.") for x in said) and plan["confirm_name"] == PLAIN
    for note in plan["notes"]:
        assert note in said or note in plan["details"], note        # nothing is left out silently


def test_a_mode_nobody_knows_is_refused(svc):  # noqa: F811
    assert ask(svc, ADMIN, "POST", "/v1/plan", {"type": "s3_bucket", "action": "adopt", "bucket": PLAIN,
                                                 "fields": {**ANSWERS, "mode": "all"}})[0] == 422


def test_what_does_not_match_is_said_in_the_agreed_words(shop):  # noqa: F811
    aws, s, _ = shop
    row, found = C.look(aws, s, aws.account_id(), U.row(NAME, "us-east-1", None, U.NONE))
    assert row["reason"] == U.NONE
    said = C.differ(C._target(s, aws.account_id(), NAME, "us-east-1"), found)
    assert sum(x.startswith("It has an access rule of its own: ") for x in said) == 1
    assert {"It is open to the public.", "It has a cleanup rule of its own: clean-tmp.",
            "Replaced and deleted files are gone at once.", "Unfinished uploads are never removed.",
            "It also accepts connections that aren't secure."} <= set(said)


@pytest.mark.parametrize("change, is_open", [
    ({}, True), ({"Principal": {"AWS": ["*"]}}, True),
    ({"Condition": {"StringLike": {"aws:PrincipalArn": "*"}}}, True),           # a condition that keeps nobody out
    ({"Condition": {"IpAddress": {"aws:SourceIp": "192.0.2.0/24"}}}, False),
    ({"Principal": {"AWS": "arn:aws:iam::444455556666:root"}}, False)])
def test_open_to_the_public_is_told_as_everywhere_else_in_the_tool(shop, change, is_open):  # noqa: F811
    aws, s, _ = shop
    found = {**C.look(aws, s, aws.account_id(), U.row(NAME, "us-east-1", None, U.NONE))[1],
             "policy": {**PUBLIC, "Statement": [{**PUBLIC["Statement"][0], **change}]}}
    said = C.differ(C._target(s, aws.account_id(), NAME, "us-east-1"), found)
    assert ("It is open to the public." in said, "Public access isn't blocked." in said) == (is_open, not is_open)


def test_a_bucket_with_only_its_tags_managed_is_never_offered_a_repair(svc):  # noqa: F811
    got(ask(svc, ADMIN, "POST", "/v1/apply", {"plan": planned(svc, mode="tags")["plan"]}))
    state = svc.tool.state
    entry = next(b for b in state.last_check()["result"]["buckets"] if b["bucket"] == PLAIN)
    state.refresh(PLAIN, {**entry, "status": "differs", "differences": [{"setting": "lifecycle", "expected": {"a": 1}, "found": None}]})

    def offers(x):
        if isinstance(x, dict):
            if x.get("action") == "fix":
                yield x.get("bucket")
            x = list(x.values())
        for v in x if isinstance(x, list) else ():
            yield from offers(v)

    for page in ("buckets", "overview", "clean-up", f"buckets/{PLAIN}"):
        assert PLAIN not in set(offers(got(ask(svc, ADMIN, "GET", f"/v1/pages/{page}")))), page
