"""Stop managing a bucket (stop_managing.py): Tidewater's own tags go, nothing else changes, and it can be chosen again.
Offline: the made-up account of sample mode."""

import io
import json
from dataclasses import replace

import pytest

from tidewater_s3 import as_found as A
from tidewater_s3 import stop_managing as STOP
from tidewater_s3.change import bucket_tags
from tidewater_s3.check import check
from tidewater_s3.cli import main
from tidewater_s3.plan import Plan
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.state import State
from tidewater_s3.web import BucketsTool, HttpError, SignedPerson

from conftest import ACCOUNT
from test_as_found import NAME, R, config, make, shop, take_on, taken  # noqa: F401 (two are fixtures)

ADMIN = type("P", (), {"id": "local", "name": "alex", "roles": ("admin",), "role": "admin"})()
VIEWER = SignedPerson(id="v", name="vic", role="viewer")
ASK = {"action": "stop-managing", "bucket": NAME, "refusal": "plain"}
CHOOSE = {"owner": "alex-rivera", "scope": "project", "project": "web-shop", "environment": "prod", "only_tags": True}


def stop(aws, s):
    return STOP.plan_stop(aws.s3, ACCOUNT, s, NAME, aws.client)


def add_tags(aws, **more):
    tags = {**bucket_tags(aws.s3(R), NAME, ACCOUNT), **more}
    aws.s3(R).put_bucket_tagging(Bucket=NAME, Tagging={"TagSet": [{"Key": k, "Value": v} for k, v in tags.items()]})


def test_one_call_takes_only_tidewaters_own_tags_off(taken):
    aws, s, w = taken
    add_tags(aws, TwSizeLimitGB="50", Twitter="ours", Description="pictures")
    was, plan = config(w), stop(aws, s)
    assert [c.operation for c in plan.calls] == ["PutBucketTagging"]
    said = " ".join(plan.notes)
    assert STOP.NOTHING_ELSE in said and "TwAsFound" in said and STOP.AGAIN in said
    assert "files in tmp/ after 3 days" in said          # its own cleanup rule goes on, with its days
    result = make(aws, s, plan)
    assert result.status == "done" and result.message == \
        "Tidewater no longer manages this bucket. The bucket and its files are still in AWS."
    assert config(w) == was
    assert bucket_tags(aws.s3(R), NAME, ACCOUNT) == {"env": "prod", "Owner": "alex-rivera", "Project": "web-shop",
                                                     "Environment": "prod", "Twitter": "ours", "Description": "pictures"}
    assert not A._file(s, NAME).exists()
    assert NAME not in [b["bucket"] for b in check(aws.s3, ACCOUNT, s).buckets]
    with pytest.raises(PlanRefused, match="doesn't manage"):
        stop(aws, s)


def test_access_given_with_tidewater_comes_off_first(taken):
    aws, s, w = taken
    plan = stop(aws, s)
    from tidewater_s3.grants import Grant
    one, two = (Grant.parse(f"arn:aws:iam::{ACCOUNT}:role/{r}", "r") for r in ("reader", "writer"))
    add_tags(aws, **{one.sid: one.value})
    with pytest.raises(PlanRefused) as e:
        stop(aws, s)
    assert "First remove the access given with Tidewater. 1 person can open this bucket" in str(e.value)
    assert make(aws, s, plan).status == "refused"       # given after the plan was made
    add_tags(aws, **{two.sid: two.value})
    with pytest.raises(PlanRefused, match="2 people can open this bucket because of a rule Tidewater wrote"):
        stop(aws, s)


def test_what_stays_on_is_named(taken):
    aws, s, w = taken
    aws.s3(R).put_bucket_notification_configuration(Bucket=NAME, NotificationConfiguration={
        "QueueConfigurations": [{"Id": "q", "QueueArn": f"arn:aws:sqs:{R}:{ACCOUNT}:q", "Events": ["s3:ObjectCreated:*"]}]})
    add_tags(aws, TwScan="/")
    assert ("These stay on and can still cost money: notifications, malware scanning. Turn them off first if you don't need them."
            in stop(aws, s).notes)

    def broken(service, region):
        raise OSError("no network")
    said = " ".join(STOP.plan_stop(aws.s3, ACCOUNT, s, NAME, broken).notes)
    assert "Tidewater could not look at: backups, access points." in said


def test_an_emptied_bucket_says_that_aws_goes_on(taken):
    aws, s, _ = taken
    add_tags(aws, TwEmptying="2026-12-26")
    assert "goes on until every file is gone" in " ".join(stop(aws, s).notes)


def test_a_plan_that_does_more_is_not_made(taken):
    aws, s, w = taken
    plan, was = stop(aws, s), bucket_tags(aws.s3(R), NAME, ACCOUNT)
    fewer = {k: v for k, v in plan.expected["tags"].items() if k != "env"}
    call = replace(plan.calls[0], parameters={**plan.calls[0].parameters, "Tagging": {
        "TagSet": [{"Key": k, "Value": v} for k, v in fewer.items()]}})
    result = make(aws, s, replace(plan, calls=(call,), expected={"tags": fewer}))
    assert result.status == "refused" and bucket_tags(aws.s3(R), NAME, ACCOUNT) == was


def test_a_high_speed_bucket_is_refused(shop):
    aws, s, _ = shop
    with pytest.raises(PlanRefused, match="high-speed"):
        STOP.plan_stop(aws.s3, ACCOUNT, s, "fast--use1-az4--x-s3", aws.client)


def test_choose_stop_and_choose_again_in_the_console(shop, tmp_path):
    aws, s, w = shop
    tool, was = BucketsTool(s, aws, State(tmp_path)), config(w)
    tool.state.save_check(check(aws.s3, ACCOUNT, s).to_dict())
    others = tool.state.last_check()["result"]["unmanaged_skipped"]

    def do(body):
        doc = tool.plan(body, ADMIN)
        assert tool.apply({"plan": doc["plan"]}, ADMIN)["status"] == "done"
        return doc

    for _ in range(2):
        do({"action": "adopt", "bucket": NAME, "fields": CHOOSE})
        assert tool.state.entry(NAME) and tool.state.last_check()["result"]["unmanaged_skipped"] == others - 1
        buttons = {a["key"]: a for a in tool.page("buckets/" + NAME, {}, ADMIN)["actions"]}
        assert buttons["stop-managing"]["label"] == "Stop managing" and buttons["adopt"]["label"] == "See the changes"
        assert tool.plan(buttons["adopt"]["plan"], ADMIN)["confirm_label"] == "Change settings"
        doc = do(buttons["stop-managing"]["plan"])
        assert doc["confirm_label"] == "Stop managing" and doc["confirm_name"] is None
        assert tool.state.entry(NAME) is None and tool.state.last_check()["result"]["unmanaged_skipped"] == others
        with pytest.raises(HttpError) as e:
            tool.page("buckets/" + NAME, {}, ADMIN)
        assert str(e.value) == f"Tidewater doesn't manage {NAME}. To start, open Settings > Amazon S3."
    assert config(w) == was
    said = [a["what"] for a in tool.state.local_activity() if a.get("kind") == "change"]
    assert said == [f"Now manages {NAME}", f"Stopped managing {NAME}"] * 2


def test_who_may_only_look_can_not_stop_it(taken, tmp_path):
    aws, s, _ = taken
    tool = BucketsTool(s, aws, State(tmp_path))
    plan = tool.plan(ASK, ADMIN)["plan"]
    with pytest.raises(HttpError) as e:
        tool.apply({"plan": plan}, VIEWER)
    assert e.value.status == 403


def test_the_command_is_a_dry_run_until_apply(taken, tmp_path):
    aws, s, _ = taken
    file = tmp_path / "s.toml"
    file.write_text(f'state_dir = "{s.state_dir}"\nregions = ["{R}"]\n')

    def run(*more):
        out = io.StringIO()
        assert main(["stop-managing", NAME, "--json", "--settings", str(file), *more], aws=aws, out=out) == 0
        return json.loads(out.getvalue())
    assert run()["status"] == "planned" and "ManagedBy" in bucket_tags(aws.s3(R), NAME, ACCOUNT)
    assert run("--apply")["result"]["status"] == "done"
    assert "ManagedBy" not in bucket_tags(aws.s3(R), NAME, ACCOUNT)


def test_too_many_tags_when_choosing(shop):
    aws, s, _ = shop
    add_tags(aws, **{f"t{i}": "x" for i in range(45)})
    with pytest.raises(PlanRefused) as e:
        take_on(aws, s)
    said = e.value.problems["tags"]
    assert said.startswith("A bucket can have 50 tags. This one would have ") and said.endswith("then choose the bucket again.")
